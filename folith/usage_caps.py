"""Per-task caps on model requests and tokens (#468).

``state["usage_caps"]`` is the stored setting; a small counter file beside
``state.json`` is what the gate reads.  A request is counted, with an estimate
of its prompt, *before* it is sent and corrected when it returns, so a crash can
only over-count.  No counter file means no cap: nothing is read or written.

At the cap no further request is sent.  Requests already in flight finish and
are counted, so the totals may end above the cap; the transport's own automatic
retry is inside one request and is not counted separately.
"""
from __future__ import annotations

import json
import os
import threading
from contextlib import contextmanager
from typing import Any, Dict, Optional

from folith import usage as _usage
from folith.workflow_errors import WorkflowStopped


COUNTER_FILE = "usage_caps.json"
REASON = "usage_cap_reached"
WARN_AT = 0.8
_LOCK = threading.RLock()


class UsageCapReachedError(WorkflowStopped):
    def __init__(self, message: str) -> None:
        super().__init__(message, reason=REASON)


def _path(job_id: str):
    import core
    return core.job_dir(job_id) / COUNTER_FILE


def _read(job_id: str) -> Optional[Dict[str, Any]]:
    try:
        with open(_path(job_id), encoding="utf-8") as stream:
            data = json.load(stream)
    except FileNotFoundError:
        return None
    except ValueError as exc:
        # An unreadable counter must not silently lift the cap.
        raise UsageCapReachedError("用量上限记录已损坏；请重新设置上限后继续。") from exc
    return data if isinstance(data, dict) else None


def _write(job_id: str, data: Dict[str, Any]) -> None:
    path = _path(job_id)
    temporary = f"{path}.tmp"
    with open(temporary, "w", encoding="utf-8") as stream:
        json.dump(data, stream)
    os.replace(temporary, path)


def _limit(value: Any) -> Optional[int]:
    if value in (None, "", 0):
        return None
    number = int(value)
    if number < 0:
        raise ValueError("用量上限不能为负数。")
    return number or None


def status(job_id: str) -> Optional[Dict[str, Any]]:
    """Caps and counted usage of a task, or ``None`` when it has no cap."""
    with _LOCK:
        return _read(job_id)


def set_caps(job_id: str, *, max_calls: Any = None, max_tokens: Any = None) -> None:
    """Set, change or (both empty) remove the caps of one task."""
    import core
    from folith import workflow_errors

    max_calls, max_tokens = _limit(max_calls), _limit(max_tokens)
    state = core.load_job_state(job_id)
    if state is None:
        raise ValueError(f"找不到任务 {job_id}")
    with _LOCK:
        if max_calls is None and max_tokens is None:
            _path(job_id).unlink(missing_ok=True)
        else:
            previous = _read(job_id) or {}
            ledger = state.get("llm_usage") or {}
            data = {"max_calls": max_calls, "max_tokens": max_tokens,
                    "calls": max(int(previous.get("calls") or 0),
                                 int(ledger.get("calls") or 0)),
                    "tokens": max(int(previous.get("tokens") or 0),
                                  int(ledger.get("total_tokens") or 0))}
            data["warned"] = _fraction(data) >= WARN_AT and bool(previous.get("warned"))
            _write(job_id, data)
        workflow_errors.reset(job_id)

    def store(current):
        if max_calls is None and max_tokens is None:
            current.pop("usage_caps", None)
        else:
            current["usage_caps"] = {"max_calls": max_calls, "max_tokens": max_tokens}

    _mutate_state(job_id, store)


def _mutate_state(job_id: str, change) -> bool:
    """Best-effort short transaction; a busy task keeps its own copy."""
    import core

    @core._serialized_job_mutation
    def apply(target_job_id):
        current = core.load_job_state(target_job_id)
        if current is None:
            return False
        change(current)
        core.save_job_state(target_job_id, current)
        return True

    try:
        return apply(job_id)
    except Exception:  # noqa: BLE001 - the counter file already holds the limit
        return False


def _fraction(data: Dict[str, Any]) -> float:
    return max((data.get(used) or 0) / data[cap] if data.get(cap) else 0.0
               for used, cap in (("calls", "max_calls"), ("tokens", "max_tokens")))


def _announce(job_id: str, event: str, name: str) -> None:
    import core
    try:
        core.update_runtime_state(
            job_id, on_timeout="skip", event=event, event_name=name,
            event_visibility="user", event_category="progress")
    except Exception:  # noqa: BLE001 - a notice must not fail the request
        pass


def reserve(job_id: Optional[str], *, prompt_chars: int = 0) -> Optional[int]:
    """Take one request slot; returns the token estimate to settle later.

    ``None`` means the task has no cap.
    """
    if not job_id:
        return None
    with _LOCK:
        data = _read(job_id)
        if data is None:
            return None
        if _fraction(data) >= 1.0:
            raise UsageCapReachedError(
                "已到本任务的用量上限，不再发新请求；调高上限后可继续。")
        estimate = _usage._estimate_tokens(prompt_chars)
        data["calls"] = int(data.get("calls") or 0) + 1
        data["tokens"] = int(data.get("tokens") or 0) + estimate
        warn = not data.get("warned") and _fraction(data) >= WARN_AT
        data["warned"] = bool(data.get("warned") or warn)
        _write(job_id, data)
    if warn:
        _announce(job_id, "本任务用量已达上限的 80%", "usage_cap_warning")
    return estimate


def settle(job_id: str, estimate: Optional[int], tokens: Optional[int]) -> None:
    """Replace a reservation's estimate with what the request really used."""
    if estimate is None or tokens is None:
        return  # no cap, or no reply to measure: the estimate stays counted
    with _LOCK:
        data = _read(job_id)
        if data is None:
            return
        data["tokens"] = max(0, int(data.get("tokens") or 0) - estimate + int(tokens))
        warn = not data.get("warned") and _fraction(data) >= WARN_AT
        data["warned"] = bool(data.get("warned") or warn)
        _write(job_id, data)
    if warn:
        _announce(job_id, "本任务用量已达上限的 80%", "usage_cap_warning")


def current_job_id() -> Optional[str]:
    import core
    return core._runtime_job_id()


def capped(call_fn, job_id: Optional[str] = None):
    """Hold ``call_fn`` to the task's cap where no usage ledger is kept.

    Returns ``call_fn`` itself when there is no cap.  The task is bound here,
    on the owning thread, so the wrapper also holds on pool threads.
    """
    job_id = job_id or current_job_id()
    if not job_id or status(job_id) is None:
        return call_fn

    def call(provider, api_key, model, system_prompt, user_prompt, **kwargs):
        chars = len(str(system_prompt or "")) + len(str(user_prompt or ""))
        reserved = reserve(job_id, prompt_chars=chars)
        result = call_fn(provider, api_key, model, system_prompt, user_prompt, **kwargs)
        settle(job_id, reserved, _usage._estimate_tokens(chars + len(str(result or ""))))
        return result

    return call


@contextmanager
def direct_calls(job_id: str, role: str, *, record: bool = True):
    """A counted and capped ``call_llm`` for requests made outside a run.

    Yields ``call`` with the signature of ``core.call_llm``; what it used is
    merged into the task's ``llm_usage`` on the way out, also on failure.
    ``record=False`` keeps the cap but leaves the task state untouched.
    """
    import core

    ledger = _usage.empty_usage()
    tracked = _usage.tracked_call(core.call_llm, ledger, role=role)

    def call(*args, **kwargs):
        previous = core._runtime_job_id()
        core._RUNTIME_CTX.job_id = job_id
        try:
            return tracked(*args, **kwargs)
        finally:
            core._RUNTIME_CTX.job_id = previous

    try:
        yield call
    finally:
        if record and ledger.get("calls"):
            _mutate_state(job_id, lambda state: _usage.merge_ledger(
                state.setdefault("llm_usage", _usage.empty_usage()), ledger))
