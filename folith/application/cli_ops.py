"""Read-only CLI operations: wait for a job and doctor diagnostics.

``wait`` polls the canonical ``JobRuntimeView`` + delivery pre-check; ``doctor``
composes shared pre-start checks without printing any key or using the network.
"""
from __future__ import annotations

import math
import os
import time
from pathlib import Path
from typing import Any, Callable, Dict, Mapping, Optional

from folith.application.cli_run import (CliCommandError, _contract,
                                        _resolve_connection, list_connections)
from folith.application.inspection import (_collect_secret_values, _raw_provider_config,
                                            _scrub, job_status_view, pin_data_dir,
                                            wait_poll_context)
from folith.application.read_models import job_has_live_worker
from folith.application.settings import SettingsSources
from folith.command_line import schema_command, status_command
from folith.job_ids import require_job_id

_HUMAN_STATUSES = frozenset({"paused", "waiting_manual", "idle_incomplete"})
_DONE_STATUSES = frozenset({"completed", "failed", "cancelled", "interrupted", "stalled"})
_WAIT_UNTIL = frozenset({"done", "human", "any", "translated", "reviewed",
                         "deliverable"})
_WAIT_POLL_SECONDS = 0.05
_FAILED_OR_STOPPED = frozenset({"failed", "cancelled", "interrupted", "stalled"})


def _wait_match(payload: Mapping[str, Any], until: str) -> str:
    status = str(payload.get("status") or "")
    human = status in _HUMAN_STATUSES or (
        status == "completed" and int(payload.get("blocking_count") or 0) > 0)
    done = status in _DONE_STATUSES
    if until in {"translated", "reviewed", "deliverable"}:
        # Business-goal waits: running tasks keep waiting; terminal failures
        # stop with the existing failure exit (not a timeout); a completed task
        # that cannot satisfy the goal returns ``human`` with the shared
        # reason codes and GUI next_action instead of pretending success.
        if status in _HUMAN_STATUSES:
            return "human"
        if status in _FAILED_OR_STOPPED:
            return "done" if done else ""
        if status != "completed":
            return ""
        if bool(payload.get(until)):
            return until
        return "human"
    if until == "human":
        return "human" if human else ""
    if until == "done":
        if not done:
            return ""
        return "human" if human else "done"
    if human:
        return "human"
    return "done" if done else ""


def wait_job(job_id: str, data_dir: Path, *, until: str = "any",
             timeout: Optional[float] = None,
             on_progress: Optional[Callable[[Dict[str, Any]], None]] = None) -> Dict[str, Any]:
    """Wait read-only until done / human / any or a business goal; timeout is exit 4."""
    schema_recovery = schema_command("wait", Path(data_dir).expanduser())
    if until not in _WAIT_UNTIL:
        raise CliCommandError(
            "invalid_arguments",
            f"未知的 --until：{until!r}（可选 done / human / any / translated / reviewed / deliverable）。",
            hint="例如 --until deliverable。", next_command=schema_recovery,
            exit_code=2)
    if timeout is not None:
        try:
            timeout_value = float(timeout)
        except (TypeError, ValueError):
            timeout_value = float("nan")
        if not math.isfinite(timeout_value) or timeout_value < 0:
            raise CliCommandError(
                "invalid_arguments", "--timeout 必须是非负的有限秒数。",
                hint="例如 --timeout 30；省略则一直等待。",
                next_command=schema_recovery, exit_code=2)
    else:
        timeout_value = None
    job_id = require_job_id(job_id)
    resolved = pin_data_dir(data_dir)
    deadline = None if timeout_value is None else time.monotonic() + timeout_value
    last_seen = None
    try:
        while True:
            with wait_poll_context(until):
                payload = job_status_view(job_id, resolved)
            if on_progress is not None and payload != last_seen:
                on_progress(payload)
                last_seen = payload
            live = job_has_live_worker(job_id)
            reached = _wait_match(payload, until)
            if reached and live and not (
                    reached == "human" and str(payload.get("status") or "") == "paused"):
                reached = ""
            if reached:
                return {**payload, "until": until, "reached": reached}
            now = time.monotonic()
            if deadline is not None and now >= deadline:
                status = str(payload.get("status") or "unknown")
                raise CliCommandError(
                    "interrupted", f"等待任务 {job_id} 超时（当前状态：{status}）。",
                    hint="任务仍在运行或等待处理；可继续查询状态或重新 wait。",
                    next_command=status_command(job_id, resolved), exit_code=4)
            delay = _WAIT_POLL_SECONDS
            if deadline is not None:
                delay = max(0.0, min(delay, deadline - now))
            time.sleep(delay)
    except KeyboardInterrupt:
        raise CliCommandError(
            "interrupted", f"等待任务 {job_id} 已中断（任务未被停止）。",
            hint="用 folith status 查看任务；继续等待请重新运行 wait。",
            next_command=status_command(job_id, resolved), exit_code=4) from None


def _doctor_connections(resolved: Path) -> tuple[Dict[str, Any], Any]:
    try:
        saved = list_connections(resolved)
    except Exception:  # noqa: BLE001 - diagnostics keep going on malformed saved config
        saved = []
    check: Dict[str, Any] = {
        "ok": False, "configured": False, "default": None,
        "saved_count": len(saved), "saved": saved, "problem": "", "code": "",
    }
    try:
        conn = _resolve_connection(None)
    except CliCommandError as exc:
        check.update(problem=str(exc), code=exc.code)
        return check, None
    except Exception as exc:  # noqa: BLE001
        check.update(problem=type(exc).__name__, code="internal_error")
        return check, None
    check["configured"] = True
    check["default"] = {
        "label": str(conn.get("label") or ""), "provider": str(conn.get("provider") or ""),
        "model": str(conn.get("model") or ""),
    }
    try:
        contract = _contract(SettingsSources(provider_profile=dict(conn.get("values") or {})))
    except CliCommandError as exc:
        check.update(problem=str(exc), code=exc.code)
        return check, None
    except Exception as exc:  # noqa: BLE001
        check.update(problem=type(exc).__name__, code="internal_error")
        return check, None
    problem = str(contract.connection_problem() or "")
    if problem:
        check.update(problem=problem, code="connection_missing")
    else:
        check["ok"] = True
    return check, contract


def _doctor_privacy(contract: Any, raw_profile: Mapping[str, Any],
                    role_report: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    from folith import privacy_mode  # noqa: PLC0415
    from folith.model_connections import connection_may_forward  # noqa: PLC0415

    if role_report is not None:
        blocked = bool(role_report.get("privacy_blocked"))
        enabled = bool(privacy_mode.is_enabled())
        return {
            "ok": not blocked, "enabled": enabled,
            "online_required": bool(role_report.get("online")),
            "blocked": blocked,
            "reason": str(role_report.get("privacy_reason") or ""),
            "endpoint_local": bool(role_report.get("endpoint_local")),
            "may_forward": bool(role_report.get("may_forward")),
            "forwards_to_cloud": bool(role_report.get("forwards_to_cloud")),
            "egress": str(role_report.get("egress") or "unknown"),
            "egress_note": str(role_report.get("egress_note") or ""),
            "roles": dict(role_report.get("roles") or {}),
            "enabled_roles": list(role_report.get("enabled_roles") or []),
            "blocked_roles": list(role_report.get("blocked_roles") or []),
            "online_roles": list(role_report.get("online_roles") or []),
        }
    if contract is not None:
        try:
            selected = _resolve_connection(None)
            marked = bool(selected.get("may_forward"))
        except Exception:  # noqa: BLE001 - diagnostics keep going on malformed saved config
            marked = False
        detail = privacy_mode.egress_assessment(
            contract.provider, contract.translator_base_url or "",
            may_forward=marked)
        reason = privacy_mode.privacy_mode_blocks(
            "translation", provider=contract.provider,
            base_url=contract.translator_base_url or "", may_forward=marked)
        enabled = bool(privacy_mode.is_enabled())
    else:
        enabled = bool(privacy_mode.is_enabled())
        provider = str(raw_profile.get("provider") or "")
        base_url = str(raw_profile.get("base_url") or "")
        marked = connection_may_forward(raw_profile)
        detail = privacy_mode.egress_assessment(
            provider, base_url, may_forward=marked)
        reason = (privacy_mode.privacy_mode_blocks(
            "translation", provider=provider, base_url=base_url,
            may_forward=marked)
            if (provider or base_url) else "")
    blocked = bool(reason)
    return {
        "ok": not blocked, "enabled": bool(enabled),
        "online_required": bool(detail["online"]),
        "blocked": blocked, "reason": str(reason or ""),
        "endpoint_local": bool(detail["endpoint_local"]),
        "may_forward": bool(detail["may_forward"]),
        "forwards_to_cloud": bool(detail["forwards_to_cloud"]),
        "egress": str(detail["egress"]),
        "egress_note": str(detail["egress_note"]),
    }


def _doctor_ocr() -> Dict[str, Any]:
    backend_root = _core()
    try:
        report = backend_root.ocr_backend_report()
    except Exception as exc:  # noqa: BLE001 - report the probe failure, not a traceback
        return {"ok": False, "local_available": [], "remote_available": False,
                "backends": [{"backend": "probe", "available": False, "remote": False,
                              "state": "error", "reason": type(exc).__name__}]}
    backends: list[Dict[str, Any]] = []
    for item in report if isinstance(report, list) else []:
        if not isinstance(item, Mapping):
            continue
        available = bool(item.get("available"))
        backend, remote = str(item.get("backend") or ""), bool(item.get("remote"))
        backends.append({
            "backend": backend, "available": available, "remote": remote,
            "state": str(item.get("state") or ("available" if available else "unavailable")),
            "reason": str(item.get("unavailable_reason") or item.get("message") or ""),
        })
    local = sorted({row["backend"] for row in backends
                    if row["available"] and not row["remote"]})
    remote_ok = any(row["available"] and row["remote"] for row in backends)
    return {"ok": bool(local or remote_ok), "local_available": local,
            "remote_available": bool(remote_ok), "backends": backends}


def _core():
    import core  # noqa: PLC0415 - lazy, same seam as the other application modules
    return core


def doctor_report(data_dir: Path) -> Dict[str, Any]:
    """Data directory, connection, privacy and OCR resource diagnostics."""
    resolved = pin_data_dir(data_dir)
    raw_profile = _raw_provider_config()
    secrets = _collect_secret_values(raw_profile)
    try:
        secrets |= _collect_secret_values(_core().load_ocr_online_config() or {})
    except Exception:  # noqa: BLE001 - secret collection is best effort
        pass
    readable = os.access(resolved, os.R_OK | os.X_OK)
    writable = os.access(resolved, os.W_OK)
    data_check = {
        "ok": bool(resolved.is_dir() and readable and writable),
        "path": str(resolved), "readable": bool(readable), "writable": bool(writable),
    }
    connection_check, contract = _doctor_connections(resolved)
    role_report = None
    try:
        from folith import role_resolution  # noqa: PLC0415

        saved_profile = _core().load_provider_config() or raw_profile
        ocr_profile = _core().load_ocr_online_config() or {}
        targets = role_resolution.resolve_targets(
            saved_profile, ocr_profile=ocr_profile)
        role_report = role_resolution.build_role_report(
            targets,
            features={
                "enable_review": False,
                "auto_term": True,
                "enable_understanding": True,
                "knowledge_feedback": True,
                "strict_terminology_governance": False,
                "ocr_backend": "online",
                "ocr_mode": "auto",
            },
        )
    except Exception:  # noqa: BLE001 - diagnostics still report the basic check
        role_report = None
    checks = {
        "data_dir": data_check, "connections": connection_check,
        "privacy": _doctor_privacy(contract, raw_profile, role_report),
        "ocr": _doctor_ocr(),
    }
    checks = _scrub(checks, secrets)
    return {"ok": all(bool(item.get("ok")) for item in checks.values()), "checks": checks}
