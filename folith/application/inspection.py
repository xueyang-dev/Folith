"""Read-only inspection queries for frontend-neutral command surfaces.

This module is the missing read capability behind the read-only CLI commands
(``jobs``, ``show``, ``status``, ``usage``).  It follows the same rules as the
rest of ``folith.application``:

* it composes existing core/read-model calls and owns no storage or domain
  algorithm;
* it never creates, migrates or rewrites a data directory or job directory;
* every path returned is absolute and every secret value is redacted.

The data directory is always explicit: an unusable directory raises
:class:`DataDirUnusableError` instead of silently falling back to another
library.
"""
from __future__ import annotations

import contextlib
import contextvars
import copy
import os
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional
from urllib.parse import unquote, urlsplit

from folith import model_roles
from folith.application.commands import ApplicationError, JobNotFoundError
from folith.application.read_models import get_job, get_job_runtime, list_jobs
from folith.job_ids import require_job_id
from folith.application.settings import (
    SECRET_FIELDS,
    SettingsSources,
    resolve_effective_settings,
)
from folith.page_scope import add_scope_fields, page_scope_for_state

__all__ = [
    "DataDirUnusableError",
    "job_show_view",
    "job_status_view",
    "job_usage_view",
    "list_jobs_view",
    "pin_data_dir",
    "resolve_data_dir",
    "wait_poll_context",
]

#: Runtime statuses that mean an engine is currently working on the task.
_ACTIVE_STATUSES = frozenset({
    "resume_requested", "queued", "starting", "running", "waiting_external",
    "pausing", "cancelling",
})

_SECRET_KEY_MARKERS = ("api_key", "apikey", "token", "secret")

#: Wait/run polling context: while set, a running job answers from the
#: lightweight runtime view and only a completed job runs the delivery gate.
_POLL_TARGET: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "folith_wait_poll_target", default=None)

#: Bounded read cache for terminal delivery-gate views, keyed by job root and
#: invalidated whenever any file (state/journal/runtime/snapshot/config)
#: changes.  It is process memory only: read paths never write cache files.
_FULL_STATUS_CACHE: Dict[tuple, tuple] = {}
_FULL_STATUS_CACHE_LIMIT = 32


@contextlib.contextmanager
def wait_poll_context(target: str = "any"):
    """Mark calls made by ``wait``/``run`` polling loops."""
    token = _POLL_TARGET.set(str(target or "any"))
    try:
        yield
    finally:
        _POLL_TARGET.reset(token)


class DataDirUnusableError(ApplicationError):
    """The requested data directory cannot be used (and must not be replaced)."""

    def __init__(self, data_dir: Path, reason: str) -> None:
        self.data_dir = Path(data_dir)
        self.reason = reason
        super().__init__(f"数据目录不可用：{self.data_dir}（{reason}）")


def _unusable_reason(candidate: Path) -> str:
    try:
        if not candidate.exists():
            return "目录不存在"
        if not candidate.is_dir():
            return "不是目录"
        if not os.access(candidate, os.R_OK | os.X_OK):
            return "不可读取"
        with os.scandir(candidate) as entries:
            next(entries, None)
        if not os.access(candidate, os.W_OK):
            return "不可写入"
    except OSError as exc:
        return f"无法访问（{type(exc).__name__}）"
    return ""


def resolve_data_dir(path: Optional[str | os.PathLike[str]] = None) -> Path:
    """Validate and return the absolute data directory to use.

    ``None`` means the desktop default data directory (honouring the same
    environment override as the desktop entry).  The directory is never created
    here: read-only commands must not write anything.
    """
    if path is not None:
        text = str(path).strip()
        if not text:
            candidate = Path(path).expanduser()
            raise DataDirUnusableError(candidate, "路径为空")
        candidate = Path(text).expanduser()
    else:
        from folith.desktop import paths as desktop_paths

        desktop_override = os.environ.get(desktop_paths.DATA_DIR_ENV)
        output_override = os.environ.get("FOLITH_OUTPUT_DIR")
        if output_override and not desktop_override:
            # A caller that pinned the core directory (FOLITH_OUTPUT_DIR) gets
            # the same job directory from the CLI default.
            candidate = Path(output_override)
        else:
            candidate = desktop_paths.resolve_paths().data_dir
    try:
        candidate = candidate.resolve()
    except OSError:
        candidate = candidate.absolute()
    reason = _unusable_reason(candidate)
    if reason:
        raise DataDirUnusableError(candidate, reason)
    return candidate


def pin_data_dir(data_dir: Path) -> Path:
    """Point the core at ``data_dir`` without creating or touching any file."""
    resolved = Path(data_dir).expanduser().resolve()
    from folith.desktop.paths import DATA_DIR_ENV, LOG_DIR_ENV  # noqa: PLC0415

    os.environ["FOLITH_OUTPUT_DIR"] = str(resolved)
    os.environ[DATA_DIR_ENV] = str(resolved)
    # The CLI does not write log files, but pin the variable so an imported core
    # helper can never fall back to a real per-user log location.
    os.environ.setdefault(LOG_DIR_ENV, str(resolved.parent))
    core_module = sys.modules.get("core")
    if core_module is not None:
        try:
            core_module.OUTPUT_DIR = resolved
        except Exception:  # noqa: BLE001 - pinning is best effort for an already-imported module
            pass
    return resolved


def _core():
    import core  # noqa: PLC0415 - lazy, exactly like the other application modules

    return core


def _load_state(job_id: str, data_dir: Path) -> Optional[Dict[str, Any]]:
    """Read-only projection of a job state; never migrates or writes."""
    from folith.storage import cold_state, job_repository  # noqa: PLC0415

    try:
        return job_repository.load_job_state_view(
            job_id, output_dir=data_dir, include_layout=True)
    except (cold_state.ColdStateError, OSError):
        return None


def _summary_payload(row) -> Dict[str, Any]:
    return {
        "job_id": row.job_id,
        "filename": row.filename,
        "project_id": row.project_id,
        "target_lang": row.target_lang,
        "status": row.status,
        "status_label": row.status_label,
        "progress_label": row.progress_label,
        "stage": row.stage,
        "segment_count": row.segment_count,
        "updated_at": row.updated_at,
        "active": row.active,
        "available_actions": list(row.available_actions),
        "primary_action": row.primary_action,
        "snapshot_version": row.snapshot_version,
        "diverged": row.diverged,
        "unreadable": row.unreadable,
        "error": row.error,
        "progress_percent": row.progress_percent,
        "attention_count": row.attention_count,
        "attention_tone": row.attention_tone,
    }


def _progress_view(done: Optional[int], total: Optional[int]) -> Dict[str, Any]:
    if done is None or total is None:
        return {"done": None, "total": None, "percent": None}
    percent = round(100 * int(done) / int(total)) if int(total) else None
    return {"done": int(done), "total": int(total), "percent": percent}


def _runtime_progress(runtime, summary) -> Dict[str, Any]:
    """Overall progress when the engine tracks it, else the current stage's units (#1016)."""
    count = int(getattr(summary, "segment_count", 0) or 0)
    if runtime.status == "completed" and count:
        return _progress_view(count, count)
    if runtime.progress_done is not None and runtime.progress_total is not None:
        return _progress_view(runtime.progress_done, runtime.progress_total)
    stage = (runtime.payload or {}).get("stage_progress")
    total = stage.get("total") if isinstance(stage, Mapping) else None
    if isinstance(total, int) and total > 0:
        return _progress_view(int(stage.get("completed") or 0), total)
    return _progress_view(None, None)


def _last_model_error(runtime) -> Optional[str]:
    """The provider diagnostic of the latest failed model request, cleared by the next success."""
    raw = (runtime.payload or {}).get("runtime")
    text = str(raw.get("last_model_error") or "").strip() if isinstance(raw, Mapping) else ""
    return text or None


def _active_connection(runtime) -> Optional[str]:
    """The connection the job last ran on (its own pipeline_config), not today's default."""
    view = (runtime.payload or {}).get("active_connection")
    return str(view.get("label") or "") or None if isinstance(view, Mapping) else None


def _url_credential_values(value: Any) -> set[str]:
    """Extract userinfo passwords and credential query values from one URL."""
    text = str(value or "").strip()
    if not text or "://" not in text:
        return set()
    try:
        parts = urlsplit(text)
    except ValueError:
        return set()
    if not parts.scheme or not parts.netloc:
        return set()
    found: set[str] = set()

    def add(raw: Any) -> None:
        raw_text = str(raw or "")
        if not raw_text:
            return
        for candidate in (raw_text, unquote(raw_text)):
            if candidate and len(candidate) >= 3:
                found.add(candidate)

    if "@" in parts.netloc:
        userinfo = parts.netloc.rsplit("@", 1)[0]
        if userinfo:
            add(userinfo)
            if ":" in userinfo:
                add(userinfo.split(":", 1)[1])
    for chunk in (parts.query or "").split("&"):
        if not chunk:
            continue
        raw_name, separator, raw_value = chunk.partition("=")
        key = unquote(raw_name).strip().lower()
        if separator and key in model_roles.CREDENTIAL_QUERY_KEYS:
            add(raw_value)
    return found


def _collect_secret_values(*mappings: Any) -> set[str]:
    """Collect credential strings that must never appear in command output."""
    secrets: set[str] = set()

    def visit(value: Any, depth: int) -> None:
        if depth > 3:
            return
        if isinstance(value, str):
            secrets.update(_url_credential_values(value))
            return
        if isinstance(value, Mapping):
            for key, item in value.items():
                name = str(key).lower()
                if isinstance(item, str) and len(item) >= 4 and (
                        name in SECRET_FIELDS or any(marker in name for marker in _SECRET_KEY_MARKERS)):
                    secrets.add(item)
                elif isinstance(item, Mapping):
                    visit(item, depth + 1)
                elif isinstance(item, (list, tuple)) and len(item) <= 50:
                    visit(item, depth + 1)
                else:
                    visit(item, depth + 1)
        elif isinstance(value, (list, tuple)) and len(value) <= 50:
            for item in value:
                visit(item, depth + 1)

    for mapping in mappings:
        visit(mapping, 0)
    return secrets


def _scrub(value: Any, secrets: Iterable[str]) -> Any:
    if not secrets:
        return value
    if isinstance(value, str):
        text = value
        for secret in secrets:
            if secret and secret in text:
                text = text.replace(secret, "***")
        return text
    if isinstance(value, Mapping):
        return {str(key): _scrub(item, secrets) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_scrub(item, secrets) for item in value]
    return value


def _public_url(value: Any, default: Any = None) -> Any:
    text = str(value or "").strip()
    if not text:
        return default
    return model_roles.public_base_url(text) or default


def _provider_profile() -> Dict[str, Any]:
    core = _core()
    profile = core.load_provider_config() or {}
    profile = profile if isinstance(profile, Mapping) else {}
    reviewer = profile.get("reviewer")
    reviewer = reviewer if isinstance(reviewer, Mapping) else {}
    return {
        "provider": profile.get("provider") or "",
        "model": profile.get("model") or "",
        "api_key": profile.get("api_key") or "",
        "translator_base_url": _public_url(profile.get("base_url"), None),
        "reasoning_effort": profile.get("reasoning_effort") or "",
        "reviewer_mode": "separate" if reviewer.get("provider") else "same",
        "reviewer_provider": reviewer.get("provider") or "",
        "reviewer_model": reviewer.get("model") or "",
        "reviewer_api_key": reviewer.get("api_key") or "",
        "reviewer_base_url": _public_url(reviewer.get("base_url"), ""),
    }


def _raw_provider_config() -> Mapping[str, Any]:
    """Raw provider config for secret collection only (never serialized)."""
    path = _core().provider_config_path()
    try:
        import json  # noqa: PLC0415

        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, Mapping) else {}
    except (OSError, ValueError):
        return {}


def _effective_settings(state: Mapping[str, Any]) -> Dict[str, Any]:
    profile = _provider_profile()
    effective = resolve_effective_settings(SettingsSources(
        explicit={}, provider_profile=profile, job_state=dict(state or {})))
    described = effective.describe(redact=True)
    for name, entry in list(described.items()):
        if not isinstance(entry, Mapping):
            continue
        lower = str(name).lower()
        if not (lower.endswith("base_url") or lower.endswith("_url") or lower == "url"):
            continue
        value = entry.get("value")
        if not isinstance(value, str) or not value:
            continue
        cleaned = model_roles.public_base_url(value)
        if cleaned != value:
            described[name] = {**entry, "value": cleaned}
    secrets = _collect_secret_values(profile, _raw_provider_config(), state or {},
                                     effective.values)
    return _scrub(described, secrets)


def _delivery_facts(job_id: str, state: Mapping[str, Any]) -> Dict[str, Any]:
    """Read-only projection of the delivery gate (no preview repair writes)."""
    from folith.application.delivery_precheck import delivery_precheck  # noqa: PLC0415

    precheck = delivery_precheck(job_id, state, project_gate=True)
    return {
        "blockers": precheck["blockers"],
        "blocking_count": precheck["blocking_count"],
        "can_deliver": precheck["can_deliver"],
        "delivery": precheck["delivery"],
        "precheck": precheck,
    }


def _business_fields(job_id: str, state: Mapping[str, Any],
                     precheck: Mapping[str, Any], *, status: str,
                     active: bool, blocking_count: int) -> Dict[str, Any]:
    """Execution + translation + review + export/freeze business goals (#1054)."""
    from folith.application.working_export import business_status

    business = business_status(job_id, state, precheck=precheck)
    if status in {"failed", "cancelled", "interrupted", "stalled"}:
        # A failed/stopped run cannot be reported as deliverable even if its
        # last persisted state happened to pass validation before the failure.
        business["deliverable"] = False
        business["can_freeze"] = False
        prior_codes = list((business.get("deliverable_status") or {}).get(
            "reason_codes") or [])
        prior_codes.append(
            "execution_failed" if status == "failed" else "execution_stopped")
        business["deliverable_status"] = {
            **dict(business.get("deliverable_status") or {}),
            "ready": False, "can_freeze": False,
            "reason_codes": list(dict.fromkeys(prior_codes)),
        }
    terminal = status in {"completed", "failed", "cancelled", "interrupted", "stalled"}
    human = status in {"paused", "waiting_manual", "idle_incomplete"} or (
        status == "completed" and int(blocking_count or 0) > 0)
    execution = {
        "status": str(status or ""),
        "active": bool(active),
        "terminal": bool(terminal),
        "failed": status == "failed",
        "human_required": bool(human),
    }
    unreviewed: Dict[str, Any] = {}
    if business.get("review_required"):
        from folith.workspace_view import project_workspace_state  # noqa: PLC0415

        missing = project_workspace_state(state)["missing_review_segments"]
        unreviewed["missing_review_segments"] = missing
        if missing:
            unreviewed["review_hint"] = (
                f"还有 {missing} 段未审校；下一步是审校（在桌面端打开 gui:{job_id}/review），"
                "续跑完成不代表已全部审完。")
    return {
        **unreviewed,
        "translated": bool(business.get("translated")),
        "reviewed": bool(business.get("reviewed")),
        "deliverable": bool(business.get("deliverable")),
        "working_exportable": bool(business.get("working_exportable")),
        "can_freeze": bool(business.get("can_freeze")),
        "review_status": str(business.get("review_status") or ""),
        "review_required": bool(business.get("review_required")),
        "review_ready": bool(business.get("review_ready")),
        "snapshot_current": bool(business.get("snapshot_current")),
        "snapshot_diverged": bool(business.get("snapshot_diverged")),
        "execution": execution,
        "translation": dict(business.get("translation") or {}),
        "review": dict(business.get("review") or {}),
        "working_export": dict(business.get("working_export") or {}),
        "deliverable_status": dict(business.get("deliverable_status") or {}),
    }


def _degraded_business(status: str, active: bool, blocking_count: int) -> Dict[str, Any]:
    return {
        "translated": False, "reviewed": False, "deliverable": False,
        "working_exportable": False, "can_freeze": False,
        "review_status": "unavailable", "review_required": False,
        "review_ready": False, "snapshot_current": False,
        "snapshot_diverged": False,
        "execution": {"status": str(status or ""), "active": bool(active),
                      "terminal": False, "failed": status == "failed",
                      "human_required": False},
        "translation": {"complete": False, "status": "unavailable"},
        "review": {"required": False, "ready": False, "status": "unavailable",
                   "complete": False},
        "working_export": {"exportable": False,
                           "blockers": [], "reason_codes": ["state_unavailable"],
                           "validation_status": ""},
        "deliverable_status": {
            "ready": False, "can_freeze": False, "snapshot_current": False,
            "snapshot_diverged": False, "reason_codes": ["state_unavailable"],
            "blockers": [],
        },
    }


def _next_action(job_id: str, status: str, delivery: Mapping[str, Any],
                 *, state: Mapping[str, Any] | None = None) -> str:
    """Executable hand-off target (a GUI place; prose is never the contract)."""
    if status in _ACTIVE_STATUSES:
        return f"gui:{job_id}/workbench"
    if state is not None:
        from folith.application.next_step import next_step

        step = next_step(state, delivery=delivery, runtime_status=status)
        if step["target"] == "review":
            return f"gui:{job_id}/review"
        if step["target"] == "delivery" and (
                delivery.get("can_deliver") or status == "completed"):
            return f"gui:{job_id}/delivery"
        if step["target"] == "delivery":
            return f"gui:{job_id}/workbench"
    if delivery.get("blocking_count") or (
            delivery.get("review_gate_required") and not delivery.get("review_gate_ready")):
        return f"gui:{job_id}/review"
    if delivery.get("can_deliver") or status == "completed":
        return f"gui:{job_id}/delivery"
    return f"gui:{job_id}/workbench"


def _usage_payload(ledger: Any, *, job_id: Optional[str] = None) -> Dict[str, Any]:
    """Split provider-reported usage from character estimates; unknown is null."""
    from folith import task_usage  # noqa: PLC0415

    ledger = ledger if isinstance(ledger, dict) else {}
    view = task_usage.usage_view(ledger)
    calls = int(view.get("calls") or 0)
    exact_calls = int(view.get("exact_calls") or 0)
    estimated_calls = max(0, calls - exact_calls)

    def _int(value: Any) -> int:
        try:
            return max(0, int(value or 0))
        except (TypeError, ValueError):
            return 0

    reported_prompt = (_int(ledger.get("prompt_tokens"))
                       - _int(ledger.get("estimated_prompt_tokens"))
                       if exact_calls > 0 else None)
    reported_completion = (_int(ledger.get("completion_tokens"))
                           - _int(ledger.get("estimated_completion_tokens"))
                           if exact_calls > 0 else None)
    reported_total = (_int(ledger.get("total_tokens"))
                      - _int(ledger.get("estimated_total_tokens"))
                      if exact_calls > 0 else None)
    cached_reported = _int(ledger.get("cached_token_calls")) > 0
    reasoning_reported = _int(ledger.get("reasoning_token_calls")) > 0
    reported = {
        "calls": exact_calls,
        "prompt_tokens": reported_prompt,
        "completion_tokens": reported_completion,
        "total_tokens": reported_total,
        "cached_tokens": _int(ledger.get("cached_tokens")) if cached_reported else None,
        "reasoning_tokens": _int(ledger.get("reasoning_tokens")) if reasoning_reported else None,
    }
    if estimated_calls > 0:
        # Legacy ledgers written before #878 did not carry the per-kind
        # estimated breakdown; when no provider-reported call exists the whole
        # recorded total is a character estimate (never reported usage).
        if exact_calls == 0:
            estimated_prompt = (ledger.get("estimated_prompt_tokens")
                                if ledger.get("estimated_prompt_tokens") is not None
                                else ledger.get("prompt_tokens"))
            estimated_completion = (ledger.get("estimated_completion_tokens")
                                    if ledger.get("estimated_completion_tokens") is not None
                                    else ledger.get("completion_tokens"))
            estimated_total = (ledger.get("estimated_total_tokens")
                               if ledger.get("estimated_total_tokens") is not None
                               else ledger.get("total_tokens"))
        else:
            estimated_prompt = ledger.get("estimated_prompt_tokens")
            estimated_completion = ledger.get("estimated_completion_tokens")
            estimated_total = ledger.get("estimated_total_tokens")
        estimated = {
            "calls": estimated_calls,
            "prompt_tokens": _int(estimated_prompt),
            "completion_tokens": _int(estimated_completion),
            "total_tokens": _int(estimated_total),
        }
    else:
        estimated = {
            "calls": 0,
            "prompt_tokens": None,
            "completion_tokens": None,
            "total_tokens": None,
        }
    payload = {
        "available": bool(view.get("available")),
        "calls": calls,
        "failures": int(view.get("failures") or 0),
        "latency_seconds": float(view.get("seconds") or 0.0),
        "reported": reported,
        "estimated": estimated,
        "roles": list(view.get("roles") or []),
        "models": list(view.get("models") or []),
    }
    payload["caps"] = _usage_caps_payload(job_id, ledger, payload)
    return payload


def _usage_caps_payload(job_id: Optional[str], ledger: Any,
                        usage: Mapping[str, Any]) -> Dict[str, Any]:
    """Task usage limits, counted usage, the 80% reminder and whether it is hit.

    The ``used`` counts are the gate's counter (a task without a counter has no
    cap); its split between provider-reported and estimated tokens follows
    :func:`_usage_payload`: missing values are ``None``, never 0.
    """
    reported = usage.get("reported") if isinstance(usage.get("reported"), Mapping) else {}
    estimated = usage.get("estimated") if isinstance(usage.get("estimated"), Mapping) else {}
    ledger_dict = ledger if isinstance(ledger, Mapping) else {}
    used_calls = int(usage.get("calls") or 0)
    used_tokens = int(ledger_dict.get("total_tokens") or 0) if ledger_dict else 0
    max_calls: Optional[int] = None
    max_tokens: Optional[int] = None
    configured = warning = warned = exceeded = corrupt = False
    if job_id:
        from folith import usage_caps  # noqa: PLC0415

        try:
            data = usage_caps.status(job_id)
        except usage_caps.UsageCapReachedError:
            data = None
            corrupt = configured = warning = exceeded = True
        if data is not None:
            configured = True
            max_calls = data.get("max_calls")
            max_tokens = data.get("max_tokens")
            used_calls = int(data.get("calls") or 0)
            used_tokens = int(data.get("tokens") or 0)
            fractions = []
            if max_calls:
                fractions.append(used_calls / float(max_calls))
            if max_tokens:
                fractions.append(used_tokens / float(max_tokens))
            fraction = max(fractions or [0.0])
            warning = fraction >= usage_caps.WARN_AT
            warned = bool(data.get("warned"))
            exceeded = fraction >= 1.0
    return {
        "configured": bool(configured),
        "max_calls": max_calls,
        "max_tokens": max_tokens,
        "used": {
            "calls": used_calls,
            "tokens": used_tokens,
            "reported": {
                "calls": int(reported.get("calls") or 0),
                "tokens": reported.get("total_tokens"),
            },
            "estimated": {
                "calls": int(estimated.get("calls") or 0),
                "tokens": estimated.get("total_tokens"),
            },
        },
        "warning": bool(warning),
        "warned": bool(warned),
        "exceeded": bool(exceeded),
        "corrupt": bool(corrupt),
    }


def _runtime_payload(view) -> Dict[str, Any]:
    return {
        "status": view.status,
        "status_label": view.status_label,
        "stage": view.stage,
        "progress_done": view.progress_done,
        "progress_total": view.progress_total,
        "message": view.message,
        "detail": view.detail,
        "available_actions": list(view.available_actions),
        "primary_action": view.primary_action,
        "error": view.error,
        "retryable": bool(view.retryable),
        "updated_at": view.updated_at,
    }


def _degraded_runtime_payload() -> Dict[str, Any]:
    """Runtime shape for a job whose state is unreadable or missing.

    All runtime facts are explicitly unknown rather than derived from the
    summary or reported as a successful state.
    """
    return {
        "status": "",
        "status_label": "",
        "stage": "",
        "progress_done": None,
        "progress_total": None,
        "message": "",
        "detail": "",
        "available_actions": [],
        "primary_action": None,
        "error": "",
        "retryable": False,
        "updated_at": None,
    }


def _degraded_delivery(summary: Any) -> Dict[str, Any]:
    label = str(summary.status_label or "")
    if label == "可以冻结交付":
        label = "暂不满足交付条件"
    return {
        "status_label": label,
        "delivery_status": "draft",
        "blocking_count": 0,
        "can_deliver": False,
        "validation_status": "",
        "review_required": False,
        "review_gate_required": False,
        "review_gate_ready": False,
        "issues": [],
        "reason_codes": ["state_unavailable"],
        "snapshot": {"latest_version": None, "current": False,
                     "diverged": False, "integrity": False},
    }


def _secrets_for(state: Mapping[str, Any], profile: Mapping[str, Any]) -> set[str]:
    return _collect_secret_values(profile, _raw_provider_config(), state or {})


def list_jobs_view(
    data_dir: Path,
    *,
    status: Optional[str] = None,
    project: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """All canonical job rows, optionally filtered, as plain serializable dicts."""
    resolved = pin_data_dir(data_dir)
    rows = list_jobs(output_dir=resolved)
    if status is not None:
        wanted = str(status)
        rows = [row for row in rows if row.status == wanted]
    if project is not None:
        wanted = str(project)
        rows = [row for row in rows if str(row.project_id or "") == wanted]
    secrets = _collect_secret_values(_raw_provider_config())
    return _scrub([_summary_payload(row) for row in rows], secrets)


def _status_inputs_signature(job_id: str, resolved: Path) -> tuple:
    """Cheap file-state stamp for the terminal delivery-gate cache."""
    root = resolved / job_id
    parts: List[Any] = []
    try:
        for path in sorted(root.rglob("*")):
            rel = path.relative_to(root).as_posix()
            try:
                stat = path.stat()
            except OSError:
                parts.append((rel, "stat_error"))
                continue
            if not path.is_file():
                parts.append((rel, "dir"))
                continue
            parts.append((rel, stat.st_size, stat.st_mtime_ns,
                          stat.st_ctime_ns, getattr(stat, "st_ino", 0)))
    except OSError:
        parts.append(("unreadable",))
    try:
        config_path = Path(_core().provider_config_path())
        stat = config_path.stat()
        parts.append(("provider_config", stat.st_size, stat.st_mtime_ns,
                      stat.st_ctime_ns))
    except Exception:  # noqa: BLE001 - config absence just changes nothing
        parts.append(("provider_config", "missing"))
    parts.append(("ui_language", os.environ.get("FOLITH_UI_LANGUAGE", "")))
    return tuple(parts)


def _cached_full_status(job_id: str, resolved: Path) -> Optional[Dict[str, Any]]:
    key = (str(resolved), job_id)
    entry = _FULL_STATUS_CACHE.get(key)
    if entry is None:
        return None
    signature, payload = entry
    if signature != _status_inputs_signature(job_id, resolved):
        _FULL_STATUS_CACHE.pop(key, None)
        return None
    return copy.deepcopy(payload)


def _remember_full_status(job_id: str, resolved: Path,
                          payload: Dict[str, Any]) -> None:
    key = (str(resolved), job_id)
    if key not in _FULL_STATUS_CACHE \
            and len(_FULL_STATUS_CACHE) >= _FULL_STATUS_CACHE_LIMIT:
        _FULL_STATUS_CACHE.pop(next(iter(_FULL_STATUS_CACHE)), None)
    _FULL_STATUS_CACHE[key] = (
        _status_inputs_signature(job_id, resolved), copy.deepcopy(payload))


def _idle_incomplete_ready(job_id: str, resolved: Path) -> bool:
    """True when the summary's incomplete verdict is still current."""
    from folith.storage import job_repository, state_journal  # noqa: PLC0415

    root = resolved / job_id
    try:
        state = (root / "state.json").stat()
        summary = (root / "summary.json").stat()
        if summary.st_mtime_ns < state.st_mtime_ns:
            return False
        journal = state_journal.journal_path(job_id, output_dir=resolved)
        if journal.is_file() and journal.stat().st_size > 0:
            return False
    except OSError:
        return False
    return job_repository.state_signature(job_id, output_dir=resolved) is not None


def _lightweight_runtime(job_id: str, summary: Any,
                         resolved: Path) -> Optional[Any]:
    """Runtime view when a lightweight answer is safe; ``None`` means full read.

    An idle/absent runtime file cannot distinguish ``completed`` from
    ``idle_incomplete`` without the document state, so unless a fresh summary
    proves a non-completed terminal result it falls through to full read.
    Active statuses, and in wait/run polling every non-completed status, need
    no whole-book delivery validation.
    """
    try:
        raw = _core().load_runtime_state(job_id) or {}
    except Exception:  # noqa: BLE001 - corrupt runtime -> full path decides
        return None
    raw_status = str(raw.get("status") or "")
    if not raw_status or raw_status == "idle":
        if (_POLL_TARGET.get() is None
                or str(getattr(summary, "status", "") or "") != "idle_incomplete"
                or str(getattr(summary, "status_label", "") or "") == "待术语确认"):
            return None
        if not _idle_incomplete_ready(job_id, resolved):
            return None
        runtime = get_job_runtime(job_id, {})
        if str(runtime.status or "") != "idle_incomplete":
            return None
        return runtime
    runtime = get_job_runtime(job_id, {})
    status = str(runtime.status or raw_status)
    if status == "completed":
        return None
    if raw_status in _ACTIVE_STATUSES or status in _ACTIVE_STATUSES:
        return runtime
    if _POLL_TARGET.get() is not None:
        return runtime
    return None


def _summary_page_scope(job_id: str, resolved: Path) -> Optional[Dict[str, Any]]:
    from folith.storage import job_repository  # noqa: PLC0415

    raw = job_repository.load_job_summary(job_id, output_dir=resolved)
    scope = raw.get("page_scope") if isinstance(raw, Mapping) else None
    return dict(scope) if isinstance(scope, Mapping) else None


def _lightweight_status_payload(job_id: str, resolved: Path, summary: Any,
                                runtime: Any) -> Dict[str, Any]:
    """Schema-complete active/intermediate status without state validation."""
    delivery_label = str(summary.status_label or "")
    if delivery_label == "可以冻结交付":
        delivery_label = "暂不满足交付条件"
    delivery = {
        "status_label": delivery_label,
        "delivery_status": "draft",
        "blocking_count": 0,
        "can_deliver": False,
        "validation_status": "",
        "review_required": False,
        "review_gate_required": False,
        "review_gate_ready": False,
        "issues": [],
        "reason_codes": [],
        "snapshot": {
            "latest_version": summary.snapshot_version,
            "current": False,
            "diverged": bool(summary.diverged),
            "integrity": False,
        },
    }
    payload = {
        "job_id": job_id,
        "status": str(runtime.status or summary.status),
        "status_label": runtime.status_label or summary.status_label,
        "stage": runtime.stage or summary.stage,
        "progress": _runtime_progress(runtime, summary),
        "active": bool(runtime.active),
        "blocking_count": 0,
        "can_deliver": False,
        "reason_codes": [],
        "next_action": _next_action(
            job_id, str(runtime.status or summary.status), delivery),
        "error": runtime.error or summary.error,
        "last_model_error": _last_model_error(runtime),
        "usage": _usage_payload({}, job_id=job_id),
        "runtime": _runtime_payload(runtime),
        "delivery": delivery,
        "summary": _summary_payload(summary),
        **_degraded_business(
            str(runtime.status or summary.status), bool(runtime.active), 0),
    }
    scope = _summary_page_scope(job_id, resolved)
    if scope:
        add_scope_fields(payload, scope)
        delivery.update({
            "page_range": str(scope.get("page_range") or ""),
            "source_total_pages": scope.get("source_total_pages"),
            "omitted_page_ranges": list(scope.get("omitted_page_ranges") or []),
            "partial_page_range": bool(scope.get("partial")),
            "page_scope": dict(scope),
            **({"warnings": [scope["note"]]} if scope.get("partial") else {}),
        })
    return _scrub(payload, _secrets_for({}, _provider_profile()))


def _full_job_status_view(job_id: str, resolved: Path, summary: Any) -> Dict[str, Any]:
    cached = _cached_full_status(job_id, resolved)
    if cached is not None:
        return cached
    state = _load_state(job_id, resolved)
    if state is None:
        payload = {
            "job_id": job_id,
            "status": summary.status,
            "status_label": summary.status_label,
            "stage": summary.stage,
            "progress": _progress_view(None, None),
            "active": bool(summary.active),
            "blocking_count": 0,
            "can_deliver": False,
            "reason_codes": ["state_unavailable"],
            "next_action": f"gui:{job_id}/workbench",
            "error": summary.error,
            "last_model_error": None,
            "usage": _usage_payload({}, job_id=job_id),
            "runtime": _degraded_runtime_payload(),
            "delivery": _degraded_delivery(summary),
            "summary": _summary_payload(summary),
            **_degraded_business(summary.status, bool(summary.active),
                                 int(getattr(summary, "blocking_count", 0) or 0)),
        }
        return _scrub(payload, _secrets_for({}, _provider_profile()))
    runtime = get_job_runtime(job_id, state)
    delivery = _delivery_facts(job_id, state)
    progress = _runtime_progress(runtime, summary)
    payload = {
        "job_id": job_id,
        "status": runtime.status,
        "status_label": runtime.status_label or summary.status_label,
        "stage": runtime.stage or summary.stage,
        "progress": progress,
        "active": bool(runtime.active),
        "blocking_count": delivery["blocking_count"],
        "can_deliver": delivery["can_deliver"],
        "reason_codes": list(delivery["delivery"].get("reason_codes") or []),
        "next_action": _next_action(job_id, runtime.status, delivery["delivery"],
                                    state=state),
        "error": runtime.error or summary.error,
        "last_model_error": _last_model_error(runtime),
        "usage": _usage_payload(state.get("llm_usage"), job_id=job_id),
        "runtime": _runtime_payload(runtime),
        "delivery": delivery["delivery"],
        "summary": _summary_payload(summary),
        **_business_fields(job_id, state, delivery.get("precheck") or {},
                           status=runtime.status, active=bool(runtime.active),
                           blocking_count=delivery["blocking_count"]),
    }
    add_scope_fields(payload, page_scope_for_state(state))
    _attach_usage_review(payload, state)
    scrubbed = _scrub(payload, _secrets_for(state, _provider_profile()))
    _remember_full_status(job_id, resolved, scrubbed)
    return scrubbed


def job_status_view(job_id: str, data_dir: Path) -> Dict[str, Any]:
    """Compact job status, routed through the typed operation layer (#484)."""
    from folith.application import operations as _operations  # noqa: PLC0415

    return _operations.read_status(job_id, data_dir,
                                   source=_operations.SOURCE_CLI)


def _job_status_view_impl(job_id: str, data_dir: Path) -> Dict[str, Any]:
    """Compact job status: runtime view, delivery pre-check and usage.

    Active/intermediate polling uses the lightweight runtime view without a
    whole-book validation.  Completed delivery judgments stay authoritative
    and are cached until any task/input file changes.
    """
    job_id = require_job_id(job_id)
    resolved = pin_data_dir(data_dir)
    summary = get_job(job_id, output_dir=resolved)
    if summary is None:
        raise JobNotFoundError(f"任务 {job_id} 不存在。")
    if (resolved / job_id / "state.json").is_file():
        runtime = _lightweight_runtime(job_id, summary, resolved)
        if runtime is not None:
            return _lightweight_status_payload(job_id, resolved, summary, runtime)
    return _full_job_status_view(job_id, resolved, summary)


def _page_range_value(state: Any) -> str:
    if not isinstance(state, Mapping):
        return ""
    return str(state.get("page_range") or state.get("source_page_range") or "").strip()


def job_show_view(job_id: str, data_dir: Path) -> Dict[str, Any]:
    """Full read-only view: summary, runtime, blockers, actions and settings."""
    job_id = require_job_id(job_id)
    resolved = pin_data_dir(data_dir)
    summary = get_job(job_id, output_dir=resolved)
    if summary is None:
        raise JobNotFoundError(f"任务 {job_id} 不存在。")
    state = _load_state(job_id, resolved)
    if state is None:
        payload = {
            "job_id": job_id,
            "status": summary.status,
            "status_label": summary.status_label,
            "stage": summary.stage,
            "progress": _progress_view(None, None),
            "active": bool(summary.active),
            "blocking_count": 0,
            "can_deliver": False,
            "reason_codes": ["state_unavailable"],
            "next_action": f"gui:{job_id}/workbench",
            "summary": _summary_payload(summary),
            "runtime": _degraded_runtime_payload(),
            "delivery": _degraded_delivery(summary),
            "blockers": [],
            "available_actions": list(summary.available_actions),
            "effective_settings": _effective_settings({}),
            "usage": _usage_payload({}, job_id=job_id),
            "error": summary.error,
            "last_model_error": None,
            "active_connection": None,
            **_degraded_business(summary.status, bool(summary.active),
                                 int(getattr(summary, "blocking_count", 0) or 0)),
        }
        return _scrub(payload, _secrets_for({}, _provider_profile()))
    runtime = get_job_runtime(job_id, state)
    delivery = _delivery_facts(job_id, state)
    delivery_payload = dict(delivery["delivery"])
    payload = {
        "job_id": job_id,
        "status": runtime.status,
        "status_label": runtime.status_label or summary.status_label,
        "stage": runtime.stage or summary.stage,
        "progress": _runtime_progress(runtime, summary),
        "active": bool(runtime.active),
        "blocking_count": delivery["blocking_count"],
        "can_deliver": delivery["can_deliver"],
        "reason_codes": list(delivery_payload.get("reason_codes") or []),
        "next_action": _next_action(job_id, runtime.status, delivery_payload,
                                    state=state),
        "summary": _summary_payload(summary),
        "runtime": _runtime_payload(runtime),
        "blockers": delivery["blockers"],
        "delivery": delivery_payload,
        "available_actions": list(runtime.available_actions),
        "effective_settings": _effective_settings(state),
        "usage": _usage_payload(state.get("llm_usage"), job_id=job_id),
        "error": runtime.error or summary.error,
        "last_model_error": _last_model_error(runtime),
        "active_connection": _active_connection(runtime),
        **_business_fields(job_id, state, delivery.get("precheck") or {},
                           status=runtime.status, active=bool(runtime.active),
                           blocking_count=delivery["blocking_count"]),
    }
    scope = page_scope_for_state(state)
    if scope:
        add_scope_fields(payload, scope)
    else:
        page_range = _page_range_value(state)
        if page_range:
            payload["page_range"] = page_range
    _attach_usage_review(payload, state)
    return _scrub(payload, _secrets_for(state, _provider_profile()))


def _attach_usage_review(payload: Dict[str, Any], state: Any) -> None:
    if not isinstance(state, Mapping):
        return
    from folith import task_usage as _task_usage  # noqa: PLC0415

    review = _task_usage.review_view(state.get("review_stats") or {})
    if review["available"]:
        payload["usage"] = {**dict(payload.get("usage") or {}), "review": review}


def job_usage_view(job_id: str, data_dir: Path) -> Dict[str, Any]:
    """Usage separated into provider-reported and estimated numbers."""
    job_id = require_job_id(job_id)
    resolved = pin_data_dir(data_dir)
    summary = get_job(job_id, output_dir=resolved)
    if summary is None:
        raise JobNotFoundError(f"任务 {job_id} 不存在。")
    state = _load_state(job_id, resolved)
    ledger = state.get("llm_usage") if isinstance(state, Mapping) else {}
    payload = {"job_id": job_id, **_usage_payload(ledger, job_id=job_id)}
    if isinstance(state, Mapping):
        from folith import task_usage as _task_usage  # noqa: PLC0415

        review = _task_usage.review_view(state.get("review_stats") or {})
        if review["available"]:
            payload["review"] = review
    return _scrub(payload, _secrets_for(state or {}, _provider_profile()))
