"""CLI task-library query, watch and runtime-log commands (#1059).

* ``jobs`` adds keyword search (filename / job id), stable sorting and a limit
  on top of the existing status/project filters.
* ``watch`` polls the shared status view and emits only changed snapshots until
  a terminal or human-handoff state; leaving it never stops the translation.
* ``logs --tail`` reads the task's runtime technical log (not the #487
  operation audit) with a bounded tail and redacts known credentials, paths,
  source text and translated text before output.
"""
from __future__ import annotations

import contextlib
import math
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional

from folith.application.cli_ops import _wait_match
from folith.application.cli_run import _fail
from folith.application.cli_state import worker_alive
from folith.application.inspection import (
    _collect_secret_values,
    _load_state,
    _raw_provider_config,
    job_status_view,
    list_jobs_view,
    pin_data_dir,
)

try:  # #1055 lightweight polling context when that branch is present
    from folith.application.inspection import wait_poll_context  # noqa: PLC0415
except ImportError:  # pragma: no cover - the branch is being merged separately
    wait_poll_context = None
from folith.application.read_models import get_job
from folith.job_ids import require_job_id

_JOB_SORTS = frozenset({"updated", "filename", "job_id", "status", "project"})
_ORDERS = frozenset({"asc", "desc"})
_DEFAULT_LOG_TAIL = 50


def _core():
    import core  # noqa: PLC0415

    return core


def list_jobs_query(
    data_dir: Path,
    *,
    status: Optional[str] = None,
    project: Optional[str] = None,
    search: Optional[str] = None,
    sort: str = "updated",
    order: Optional[str] = None,
    limit: Optional[int] = None,
) -> Dict[str, Any]:
    """Filtered, searched, stable-sorted and limited job rows."""
    sort_key = str(sort or "updated").strip()
    if sort_key not in _JOB_SORTS:
        raise _fail(
            "invalid_arguments",
            f"未知的排序字段：{sort!r}（可选 updated / filename / job_id / status / project）。",
            hint="例如 --sort updated --order desc。",
            next_command="folith schema jobs --json")
    order_key = str(order or ("desc" if sort_key == "updated" else "asc")).strip()
    if order_key not in _ORDERS:
        raise _fail("invalid_arguments", f"未知的排序方向：{order!r}（可选 asc / desc）。",
                    hint="例如 --order asc。", next_command="folith schema jobs --json")
    if limit is not None:
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
            raise _fail("invalid_arguments", "--limit 必须是非负整数。",
                        hint="例如 --limit 10。",
                        next_command="folith schema jobs --json")
    resolved = pin_data_dir(data_dir)
    rows = list_jobs_view(resolved, status=status, project=project)
    needle = str(search or "").strip().casefold()
    if needle:
        rows = [
            row for row in rows
            if needle in str(row.get("filename") or "").casefold()
            or needle in str(row.get("job_id") or "").casefold()
        ]
    total = len(rows)

    def key_value(row: Mapping[str, Any]) -> Any:
        if sort_key == "updated":
            return str(row.get("updated_at") or "")
        if sort_key == "filename":
            return str(row.get("filename") or "").casefold()
        if sort_key == "status":
            return str(row.get("status") or "")
        if sort_key == "project":
            return str(row.get("project_id") or "")
        return str(row.get("job_id") or "")

    # Two stable passes: job_id is the deterministic tie-break and `reverse`
    # applies to the requested field only.
    rows.sort(key=lambda row: str(row.get("job_id") or ""))
    rows.sort(key=key_value, reverse=(order_key == "desc"))
    if limit is not None:
        rows = rows[:limit]
    return {"jobs": rows, "count": len(rows), "total": total}


def _watch_signature(payload: Mapping[str, Any], live: bool) -> tuple:
    progress = payload.get("progress") or {}
    return (
        str(payload.get("status") or ""),
        str(payload.get("status_label") or ""),
        str(payload.get("stage") or ""),
        progress.get("done") if isinstance(progress, Mapping) else None,
        progress.get("total") if isinstance(progress, Mapping) else None,
        progress.get("percent") if isinstance(progress, Mapping) else None,
        bool(payload.get("active")),
        bool(live),
        str(payload.get("error") or ""),
        str(payload.get("next_action") or ""),
        int(payload.get("blocking_count") or 0),
        bool(payload.get("can_deliver")),
    )


def watch_row(job_id: str, payload: Mapping[str, Any], *, live: bool,
              terminal: bool, reached: str) -> Dict[str, Any]:
    """Compact changed snapshot for ``watch --jsonl`` and human rendering."""
    progress = payload.get("progress") or {}
    return {
        "schema_version": 1,
        "command": "watch",
        "job_id": str(job_id),
        "status": str(payload.get("status") or ""),
        "status_label": str(payload.get("status_label") or ""),
        "stage": str(payload.get("stage") or ""),
        "progress": {
            "done": progress.get("done"),
            "total": progress.get("total"),
            "percent": progress.get("percent"),
        },
        "active": bool(payload.get("active")),
        "worker_alive": bool(live),
        "error": str(payload.get("error") or ""),
        "next_action": str(payload.get("next_action") or ""),
        "blocking_count": int(payload.get("blocking_count") or 0),
        "can_deliver": bool(payload.get("can_deliver")),
        "terminal": bool(terminal),
        "reached": str(reached or ""),
    }


def watch_job(
    job_id: str,
    data_dir: Path,
    *,
    until: str = "any",
    interval: float = 0.5,
    timeout: Optional[float] = None,
    on_change: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> Dict[str, Any]:
    """Observe status changes until a terminal/human state; never stops the job."""
    if until not in {"done", "human", "any"}:
        raise _fail("invalid_arguments",
                    f"未知的 --until：{until!r}（可选 done / human / any）。",
                    hint="例如 --until any。",
                    next_command="folith schema watch --json")
    try:
        interval_value = float(interval)
    except (TypeError, ValueError):
        interval_value = float("nan")
    if not math.isfinite(interval_value) or interval_value < 0:
        raise _fail("invalid_arguments", "--interval 必须是非负的有限秒数。",
                    hint="例如 --interval 0.5。",
                    next_command="folith schema watch --json")
    if timeout is not None:
        try:
            timeout_value = float(timeout)
        except (TypeError, ValueError):
            timeout_value = float("nan")
        if not math.isfinite(timeout_value) or timeout_value < 0:
            raise _fail("invalid_arguments", "--timeout 必须是非负的有限秒数。",
                        hint="例如 --timeout 30；省略则一直观察。",
                        next_command="folith schema watch --json")
    else:
        timeout_value = None
    job_id = require_job_id(job_id)
    resolved = pin_data_dir(data_dir)
    if get_job(job_id, output_dir=resolved) is None:
        raise _fail("job_not_found", f"任务 {job_id} 不存在。",
                    hint="用 folith jobs --json 找回任务 ID。",
                    next_command="folith jobs --json", exit_code=2)
    deadline = None if timeout_value is None else time.monotonic() + timeout_value
    last_signature: Optional[tuple] = None
    last_payload: Optional[Dict[str, Any]] = None
    reached_final = ""
    try:
        while True:
            context = (wait_poll_context(until) if wait_poll_context is not None
                       else contextlib.nullcontext())
            with context:
                payload = job_status_view(job_id, resolved)
            live = worker_alive(job_id)
            reached = _wait_match(payload, until)
            status = str(payload.get("status") or "")
            if reached and live and not (reached == "human" and status == "paused"):
                reached = ""
            terminal = bool(reached)
            signature = _watch_signature(payload, live)
            if signature != last_signature:
                last_signature = signature
                last_payload = payload
                row = watch_row(job_id, payload, live=live,
                                terminal=terminal, reached=reached)
                if on_change is not None:
                    on_change(row)
            if terminal:
                reached_final = reached
                break
            now = time.monotonic()
            if deadline is not None and now >= deadline:
                status_text = str(payload.get("status") or "unknown")
                raise _fail(
                    "interrupted",
                    f"观察任务 {job_id} 超时（当前状态：{status_text}）；任务未被停止。",
                    hint="任务继续运行或保持原状；可用 folith status 或重新 watch。",
                    next_command=f"folith status {job_id} --json", exit_code=4)
            delay = interval_value
            if deadline is not None:
                delay = max(0.0, min(delay, deadline - now))
            time.sleep(delay)
    except KeyboardInterrupt:
        raise _fail(
            "interrupted", f"已停止观察任务 {job_id}；任务未被停止。",
            hint="翻译仍在后台继续；可用 folith status 或重新 watch。",
            next_command=f"folith status {job_id} --json", exit_code=4) from None
    payload = last_payload or job_status_view(job_id, resolved)
    return {**payload, "worker_alive": worker_alive(job_id),
            "until": until, "reached": reached_final,
            "interval": interval_value}


def _source_target_pairs(state: Any) -> List[tuple[str, str]]:
    """Exact source/target strings from the task state, longest first."""
    if not isinstance(state, Mapping):
        return []
    sources: set[str] = set()
    targets: set[str] = set()

    def add(values: Iterable[Any], bucket: set[str]) -> None:
        for value in values:
            text = str(value or "")
            if len(text.strip()) >= 2:
                bucket.add(text)

    add(state.get("paras") or [], sources)
    add(state.get("source_paras") or [], sources)
    for pair in state.get("pairs") or []:
        if not isinstance(pair, Mapping):
            continue
        add([pair.get("source")], sources)
        add([pair.get("target"), pair.get("initial_target")], targets)
    pairs = [(text, "<source>") for text in sources]
    pairs.extend((text, "<target>") for text in targets)
    pairs.sort(key=lambda item: len(item[0]), reverse=True)
    return pairs


def _redact_log_line(
    line: str,
    *,
    secrets: Iterable[str],
    literals: Iterable[tuple[str, str]],
) -> str:
    text = line
    for value, marker in literals:
        if value and value in text:
            text = text.replace(value, marker)
    try:
        from folith.engine.redaction import redact_error_text  # noqa: PLC0415

        text = redact_error_text(text, known_secrets=tuple(secrets))
    except Exception:  # noqa: BLE001 - redaction must not break log reading
        for secret in secrets:
            if secret and secret in text:
                text = text.replace(secret, "***")
    return text


def _tail_text_lines(text: str, tail: int) -> tuple[list[str], int]:
    lines = text.splitlines()
    total = len(lines)
    if tail <= 0:
        return [], total
    return lines[-tail:], total


def logs_view(job_id: str, data_dir: Path, *,
              tail: int = _DEFAULT_LOG_TAIL) -> Dict[str, Any]:
    """Read the tail of a task's runtime technical log with redaction."""
    if isinstance(tail, bool) or not isinstance(tail, int) or tail < 0:
        raise _fail("invalid_arguments", "--tail 必须是非负整数。",
                    hint="例如 --tail 20；--tail 0 只显示统计。",
                    next_command="folith schema logs --json")
    job_id = require_job_id(job_id)
    resolved = pin_data_dir(data_dir)
    if get_job(job_id, output_dir=resolved) is None:
        raise _fail("job_not_found", f"任务 {job_id} 不存在。",
                    hint="用 folith jobs --json 找回任务 ID。",
                    next_command="folith jobs --json", exit_code=2)
    core = _core()
    path = Path(core.runtime_technical_log_path(job_id))
    payload: Dict[str, Any] = {
        "job_id": job_id,
        "available": False,
        "path": str(path),
        "message": "",
        "tail": int(tail),
        "total": 0,
        "truncated": False,
        "count": 0,
        "entries": [],
    }
    if not path.is_file():
        payload["message"] = "没有运行日志：该任务尚未运行，或日志文件不存在。"
        return payload
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        payload["message"] = f"运行日志不可读取（{type(exc).__name__}）。"
        return payload
    lines, total = _tail_text_lines(raw, int(tail))
    state = _load_state(job_id, resolved)
    secrets = _collect_secret_values(_raw_provider_config(), state or {})
    literals = _source_target_pairs(state)
    entries = []
    start_line = max(1, total - len(lines) + 1)
    for offset, line in enumerate(lines):
        cleaned = _redact_log_line(line, secrets=secrets, literals=literals)
        entries.append({"line": start_line + offset, "text": cleaned})
    payload.update({
        "available": True,
        "message": "",
        "total": total,
        "truncated": total > len(entries),
        "count": len(entries),
        "entries": entries,
    })
    return payload


__all__ = [
    "list_jobs_query",
    "logs_view",
    "watch_job",
    "watch_row",
]
