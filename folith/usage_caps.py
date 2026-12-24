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

import contextvars
import functools
import json
import logging
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Optional

from folith import store_lock
from folith import usage as _usage
from folith.storage import atomic_file
from folith.workflow_errors import WorkflowStopped


logger = logging.getLogger(__name__)
COUNTER_FILE = "usage_caps.json"
LOCK_FILE = ".usage_caps.lock"
REASON = "usage_cap_reached"
WARN_AT = 0.8
_CORRUPT = "用量上限记录已损坏；请重新设置上限后继续。"
_CAP_MESSAGE = (
    "已到本任务的用量上限，不再发新请求；调高上限后可继续。"
    "调高上限会增加费用，AI Agent 应先征得用户同意。"
)
_ACTIVE_RESERVATIONS: contextvars.ContextVar = contextvars.ContextVar(
    "folith_usage_reservations", default=())


class UsageCapReachedError(WorkflowStopped):
    def __init__(self, message: str) -> None:
        super().__init__(message, reason=REASON)


def is_cap_stop(error: BaseException) -> bool:
    return isinstance(error, UsageCapReachedError) or getattr(error, "reason", None) == REASON


def cap_error(message: Optional[str] = None) -> UsageCapReachedError:
    return UsageCapReachedError(str(message or _CAP_MESSAGE))


class _Reservation:
    """One granted request slot; protects it from the cap latch until sent."""

    __slots__ = ("job_id", "estimate", "dispatched", "settled")

    def __init__(self, job_id: str, estimate: Optional[int]) -> None:
        self.job_id = str(job_id)
        self.estimate = estimate
        self.dispatched = False
        self.settled = False

    def mark_settled(self) -> None:
        self.settled = True

    def refund_if_unsent(self) -> None:
        if self.dispatched or self.settled or self.estimate is None:
            return
        self.settled = True
        refund(self.job_id, self.estimate)


@contextmanager
def reservation(job_id: Optional[str], estimate: Optional[int]):
    if not job_id:
        yield _Reservation("", estimate)
        return
    handle = _Reservation(job_id, estimate)
    active = _ACTIVE_RESERVATIONS.get()
    token = _ACTIVE_RESERVATIONS.set(active + (handle,))
    try:
        yield handle
    finally:
        _ACTIVE_RESERVATIONS.reset(token)


def has_active_reservation(job_id: str) -> bool:
    wanted = str(job_id)
    return any(item.estimate is not None and not item.settled
               and item.job_id == wanted for item in _ACTIVE_RESERVATIONS.get())


def mark_dispatched() -> None:
    for item in _ACTIVE_RESERVATIONS.get():
        if not item.settled:
            item.dispatched = True


def refund(job_id: str, estimate: int) -> None:
    """Return a granted slot whose request provably never left this process."""
    if not job_id or not _has_counter(job_id):
        return
    try:
        with _locked(job_id):
            data = _read(job_id)
            if data is None:
                return
            data["calls"] = max(0, int(data.get("calls") or 0) - 1)
            data["tokens"] = max(0, int(data.get("tokens") or 0) - int(estimate or 0))
            _write(job_id, data)
    except UsageCapReachedError:
        return


def _path(job_id: str):
    import core
    return core.job_dir(job_id) / COUNTER_FILE


def _has_counter(job_id: str) -> bool:
    """Whether the task has a counter file, without trusting one absent glance.

    A replacement on Windows can hide the file for a moment.  The lock file
    beside it is created with the first counter and never replaced or deleted,
    so it tells every process, also one that never set a cap itself, that the
    absence has to be confirmed under the lock.
    """
    path = _path(job_id)
    try:
        atomic_file.stat_shared(path)
        return True
    except FileNotFoundError:
        if not path.with_name(LOCK_FILE).exists():
            return False  # never capped: no lock, no state read, no wait
    import core

    with _locked(job_id):
        if _read(job_id) is not None:
            return True
        state = core.load_job_state(job_id) or {}
        saved = state.get("usage_caps")
        if not isinstance(saved, dict):
            return False
        _write(job_id, _counter(state, {}, _limit(saved.get("max_calls")),
                                _limit(saved.get("max_tokens"))))
    return True


def _locked(job_id: str):
    """The counter's own lock, across processes (engine child and desktop).

    Deliberately not the job state lock: a long state transaction must not
    hold up requests, and the other way round.
    """
    return store_lock.mutation_lock(
        _path(job_id).with_name(LOCK_FILE), purpose="本任务的用量记录")


def _read(job_id: str) -> Optional[Dict[str, Any]]:
    """The counter file, or ``None`` when there is none."""
    try:
        # Polls read this without the lock while workers replace it; on Windows
        # a plain open() then fails with PermissionError.
        data = json.loads(atomic_file.read_shared_text(_path(job_id)))
    except FileNotFoundError:
        return None
    except ValueError as exc:
        # An unreadable counter must not silently lift the cap.
        raise UsageCapReachedError(_CORRUPT) from exc
    if not isinstance(data, dict) or "max_calls" not in data:
        raise UsageCapReachedError(_CORRUPT)
    return data


def _write(job_id: str, data: Dict[str, Any]) -> None:
    path = _path(job_id)
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=".usage_caps-", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(data, stream)
        atomic_file.replace_file(Path(temporary), path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _capped_by(data: Optional[Dict[str, Any]]) -> bool:
    return bool(data and (data.get("max_calls") or data.get("max_tokens")))


def _limit(value: Any) -> Optional[int]:
    if value in (None, "", 0):
        return None
    number = int(value)
    if number < 0:
        raise ValueError("用量上限不能为负数。")
    return number or None


def _counter(state: Dict[str, Any], previous: Dict[str, Any],
             max_calls: Optional[int], max_tokens: Optional[int]) -> Dict[str, Any]:
    ledger = state.get("llm_usage") or {}
    data = {"max_calls": max_calls, "max_tokens": max_tokens,
            "calls": max(int(previous.get("calls") or 0), int(ledger.get("calls") or 0)),
            "tokens": max(int(previous.get("tokens") or 0),
                          int(ledger.get("total_tokens") or 0))}
    data["warned"] = _fraction(data) >= WARN_AT and bool(previous.get("warned"))
    return data


def status(job_id: str) -> Optional[Dict[str, Any]]:
    """Caps and counted usage of a task, or ``None`` when it has no cap."""
    data = _read(job_id)
    return data if _capped_by(data) else None


def read_counter(job_id: str) -> Optional[Dict[str, Any]]:
    """The task's request counter, including an uncapped/cap-cleared counter.

    Batch accounting needs every request a book sent (including auxiliary
    calls that stay out of ``llm_usage``), even after a temporary cap has been
    restored and the counter no longer carries a max.
    """
    try:
        return _read(job_id)
    except UsageCapReachedError:
        return None


def set_caps(job_id: str, *, max_calls: Any = None, max_tokens: Any = None) -> bool:
    """Set, change or (both empty) remove the caps of one task.

    The counter file takes effect at once, in every process.  Returns ``False``
    when the task was busy and its saved state could not be updated: the file
    still rules, and the next start copies it into the state.
    """
    import core
    from folith import workflow_errors

    max_calls, max_tokens = _limit(max_calls), _limit(max_tokens)
    state = core.load_job_state(job_id)
    if state is None:
        raise ValueError(f"找不到任务 {job_id}")
    with _locked(job_id):
        try:
            previous = _read(job_id) or {}
        except UsageCapReachedError:
            previous = {}  # setting a cap again is how a damaged file is repaired
        # "No cap" is written too, so an older copy in the state cannot revive it.
        _write(job_id, _counter(state, previous, max_calls, max_tokens))
    workflow_errors.reset(job_id)
    return _mutate_state(job_id, lambda current: _store(current, max_calls, max_tokens))


def _store(state: Dict[str, Any], max_calls, max_tokens) -> None:
    if max_calls is None and max_tokens is None:
        state.pop("usage_caps", None)
    else:
        state["usage_caps"] = {"max_calls": max_calls, "max_tokens": max_tokens}


def align(job_id: Optional[str], state: Optional[Dict[str, Any]] = None) -> None:
    """Before work starts, make the counter file and the task state agree.

    A lost file is rebuilt from the state's caps and recorded usage; otherwise
    the file wins and is copied into the state.
    """
    import core

    if not job_id:
        return
    if state is None:
        state = core.load_job_state(job_id) or {}
    saved = state.get("usage_caps")
    exists = _has_counter(job_id)
    if not exists:
        if not isinstance(saved, dict):
            return
        with _locked(job_id):
            if _read(job_id) is None:
                _write(job_id, _counter(state, {}, _limit(saved.get("max_calls")),
                                        _limit(saved.get("max_tokens"))))
        return
    data = _read(job_id) or {}
    wanted: Dict[str, Any] = {}
    _store(wanted, data.get("max_calls"), data.get("max_tokens"))
    if wanted.get("usage_caps") != saved:
        # The caller's copy too, or its next save would undo the change.
        _store(state, data.get("max_calls"), data.get("max_tokens"))
        _mutate_state(job_id, lambda current: _store(
            current, data.get("max_calls"), data.get("max_tokens")))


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
    except Exception:  # noqa: BLE001 - reported to the caller as False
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
    if not job_id or not _has_counter(job_id):
        return None
    with _locked(job_id):
        data = _read(job_id)
        if not _capped_by(data):
            return None
        if _fraction(data) >= 1.0:
            raise cap_error()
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
    """Replace a reservation's estimate with what the request really used.

    Never raises: the reply is already paid for, so a counter that cannot be
    updated keeps the estimate instead of discarding the reply.
    """
    if estimate is None or tokens is None:
        return  # no cap, or no reply to measure: the estimate stays counted
    try:
        _settle(job_id, estimate, tokens)
    except Exception:  # noqa: BLE001
        logger.warning("usage cap settle failed for %s", job_id, exc_info=True)


def _settle(job_id: str, estimate: int, tokens: int) -> None:
    with _locked(job_id):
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


def capped(call_fn, job_id: Optional[str] = None, *, aligned: bool = False):
    """Hold ``call_fn`` to the task's cap where no usage ledger is kept.

    The cap is looked up on every request, so one set during a run applies.
    The task is bound here, on the owning thread, so the wrapper also holds on
    pool threads; without a task ``call_fn`` is returned unchanged.
    ``aligned``: the task start already reconciled the counter, so the task
    state is not read again (per-batch callers).
    """
    job_id = job_id or current_job_id()
    if not job_id:
        return call_fn
    if not aligned:
        align(job_id)

    @functools.wraps(call_fn)
    def call(provider, api_key, model, system_prompt, user_prompt, **kwargs):
        chars = len(str(system_prompt or "")) + len(str(user_prompt or ""))
        reserved = reserve(job_id, prompt_chars=chars)
        with reservation(job_id, reserved) as held:
            try:
                result = call_fn(provider, api_key, model, system_prompt, user_prompt, **kwargs)
            except BaseException:
                held.refund_if_unsent()
                raise
            settle(job_id, reserved, _usage._estimate_tokens(chars + len(str(result or ""))))
            held.mark_settled()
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
    align(job_id)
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
