"""Explicit online connection test for the CLI (#1057).

``doctor`` stays read-only and offline.  ``connections test`` performs one
minimal provider request (never manuscript content), blocks before network I/O
when Privacy Mode forbids the target, and returns only public connection
fields plus a scrubbed diagnostic message.
"""
from __future__ import annotations

import math
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional

from folith.application.cli_run import _fail, _resolve_connection
from folith.application.inspection import (
    _collect_secret_values, _raw_provider_config, _scrub, pin_data_dir,
)
from folith.cli.schema import SCHEMA_VERSION
from folith.command_line import connections_command, doctor_command, schema_command

DEFAULT_TIMEOUT_SECONDS = 10.0


def _status_from_failure(message: str) -> str:
    lower = str(message or "").lower()
    if "timeout" in lower or "timed out" in lower or "超时" in lower:
        return "timeout"
    if ("401" in lower or "api key" in lower or "unauthorized" in lower
            or "invalid_api_key" in lower or "无效或已过期" in lower):
        return "invalid_api_key"
    if "403" in lower or "forbidden" in lower:
        return "forbidden"
    if "429" in lower or "rate limit" in lower or "频繁" in lower or "限流" in lower:
        return "rate_limited"
    if "余额不足" in lower or "insufficient" in lower or "quota" in lower:
        return "insufficient_balance"
    if "暂时不可用" in lower or "provider_unavailable" in lower or any(
            code in lower for code in ("500", "502", "503", "504")):
        return "provider_unavailable"
    if "无法连接" in lower or "network_error" in lower or "connection" in lower:
        return "network_error"
    return "failed"


def _probe(core: Any, provider: str, api_key: str, model: str,
           base_url: str, timeout: float) -> Optional[Dict[str, Any]]:
    box: Dict[str, Any] = {}

    def run() -> None:
        try:
            ok, message = core.test_provider(
                provider, api_key, model, base_url or None)
            box["ok"] = bool(ok)
            box["message"] = str(message or "")
        except BaseException as exc:  # noqa: BLE001 - report a stable diagnostic
            box["ok"] = False
            box["message"] = f"{type(exc).__name__}: {exc}"

    worker = threading.Thread(target=run, name="folith-connection-test", daemon=True)
    worker.start()
    worker.join(timeout)
    if worker.is_alive():
        return None
    return box


def test_connection(data_dir: Path, *, connection: Optional[str] = None,
                    timeout: Optional[float] = None) -> Dict[str, Any]:
    """Test one saved connection without sending book content or leaking keys."""
    resolved = pin_data_dir(data_dir)
    try:
        timeout_value = (DEFAULT_TIMEOUT_SECONDS if timeout is None
                         else float(timeout))
    except (TypeError, ValueError):
        timeout_value = float("nan")
    if not math.isfinite(timeout_value) or timeout_value <= 0:
        raise _fail(
            "invalid_arguments", "--timeout 必须是大于 0 的有限秒数。",
            hint="例如 --timeout 10；省略则使用 10 秒。",
            next_command=schema_command("connections", resolved))
    conn = _resolve_connection(connection, data_dir=resolved)
    values = dict(conn.get("values") or {})
    provider = str(conn.get("provider") or "")
    model = str(conn.get("model") or "")
    base_url = str(values.get("translator_base_url") or "")
    api_key = str(values.get("api_key") or "")
    public_connection = {
        "id": str(conn.get("id") or ""),
        "name": str(conn.get("name") or conn.get("label") or ""),
        "provider": provider,
        "model": model,
    }
    public_row = {
        "id": public_connection["id"],
        "name": public_connection["name"],
        "model": model,
        "reasoning_effort": str(conn.get("reasoning_effort") or ""),
    }
    if conn.get("may_forward"):
        public_row["may_forward"] = True
    try:
        from folith import privacy_mode  # noqa: PLC0415

        reason = str(privacy_mode.privacy_mode_blocks(
            "translation", provider=provider, base_url=base_url,
            may_forward=bool(conn.get("may_forward"))) or "")
    except Exception:  # noqa: BLE001 - privacy check failure must fail closed
        reason = "隐私模式状态不可用，已停止连接测试（未发送任何网络请求）。"
    started = time.monotonic()
    if reason:
        status, ok, message = "privacy_blocked", False, reason
    else:
        import core  # noqa: PLC0415

        result = _probe(core, provider, api_key, model, base_url, timeout_value)
        if result is None:
            status, ok, message = (
                "timeout", False,
                f"连接测试超时（{timeout_value:g} 秒）；请检查地址、网络或增大 --timeout。")
        else:
            ok = bool(result.get("ok"))
            message = str(result.get("message") or "")
            status = "ok" if ok else _status_from_failure(message)
    elapsed = round(max(0.0, time.monotonic() - started), 3)
    raw_profile = {}
    try:
        raw_profile = _raw_provider_config() or {}
    except Exception:  # noqa: BLE001 - secret scrubbing remains best effort
        raw_profile = {}
    secrets = _collect_secret_values(
        raw_profile, {"api_key": api_key, "base_url": base_url})
    if api_key:
        secrets.add(api_key)
    payload: Dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "command": "connections",
        "action": "test",
        "data_dir": str(resolved),
        "count": 1,
        "connections": [public_row],
        "connection": public_connection,
        "ok": bool(ok),
        "status": status,
        "message": message,
        "latency_seconds": elapsed,
    }
    if not ok:
        hint = (
            "关闭隐私模式或改用本机连接后重试。" if status == "privacy_blocked"
            else "检查连接配置后重试；不要反复重跑翻译任务。")
        next_command = (
            doctor_command(resolved) if status == "privacy_blocked"
            else connections_command(resolved))
        payload["error"] = {
            "code": status,
            "message": message,
            "hint": hint,
            "next_command": next_command,
        }
    return _scrub(payload, secrets)


__all__ = ["DEFAULT_TIMEOUT_SECONDS", "test_connection"]
