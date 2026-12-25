"""Runtime-state read/write for a translation run (moved out of ``core.py``, #356).

**纯搬移**：逻辑与原版逐行一致，唯一的形式变化是对 `core` 上名字的引用改成
``core.<name>``（调用时解析）。共享的模块级状态（`_RUNTIME_STATUS_WRITERS` 等）仍是
同一个对象，测试对 ``core.<name>`` 的 monkeypatch 仍然生效；`core.py` 用
``X as X`` 把这些名字再导出，调用点与测试一行未改。
"""
from __future__ import annotations

import json
import os
import time


def _core():
    """The ``core`` module, resolved per call (never a snapshot)."""
    import core
    return core


def runtime_state_path(job_id):
    core = _core()
    return core.job_dir(job_id) / core.RUNTIME_STATE_FILE

def runtime_events_path(job_id):
    core = _core()
    return core.job_dir(job_id) / core.RUNTIME_EVENTS_FILE

def runtime_technical_log_path(job_id):
    core = _core()
    return core.job_dir(job_id) / core.RUNTIME_TECHNICAL_LOG

def _runtime_defaults():
    core = _core()
    return {
        "schema_version": core.RUNTIME_SCHEMA_VERSION,
        "status": "idle",
        "pipeline": "document_pipeline",
        "stage": "",
        "stage_id": "",
        "stage_index": None,
        "stage_total": None,
        "operation": "",
        "operation_id": "",
        "operation_label": "",
        "stage_progress": {},
        "section_id": None,
        "phase": "",
        "phase_label": "",
        "started_at": None,
        "operation_started_at": None,
        "last_heartbeat_at": None,
        "last_progress_at": None,
        "completed_units": 0,
        "total_units": 0,
        "overall_progress": None,
        "last_event": "",
        "events": [],
        "last_technical_event": "",
        "cancel_requested": False,
        "pause_requested": False,
        "exit_requested": False,
        "attempt": 0,
        "resume_request_id": None,
        "error": None,
        "worker": {
            "owner_pid": None,
            "worker_id": None,
            "lease_expires_at": None,
        },
    }

def load_runtime_state(job_id):
    """Read the durable worker status without changing the workflow state."""
    core = _core()
    if not job_id:
        return core._runtime_defaults()
    try:
        raw = json.loads(core._atomic_file.read_shared_text(core.runtime_state_path(job_id)))
    except (OSError, TypeError, ValueError):
        return core._runtime_defaults()
    if not isinstance(raw, dict):
        return core._runtime_defaults()
    result = core._runtime_defaults()
    result.update(raw)
    result["schema_version"] = core.RUNTIME_SCHEMA_VERSION
    if result.get("status") == "cancel_requested":
        result["status"] = "cancelling"
    worker = result.get("worker")
    result["worker"] = {**core._runtime_defaults()["worker"], **worker} \
        if isinstance(worker, dict) else dict(core._runtime_defaults()["worker"])
    result["events"] = [item for item in result.get("events") or []
                         if isinstance(item, dict)
                         and item.get("visibility") == "user"][-24:]
    return result

def _runtime_event_code(message):
    core = _core()
    value = core.re.sub(r"[^a-z0-9]+", "_", str(message or "").lower()).strip("_")
    return value[:80] or "runtime_event"

def _runtime_event_meta(event_name, visibility=None, category=None):
    core = _core()
    default_visibility, default_category = core._RUNTIME_EVENT_META.get(
        str(event_name or ""), ("technical", "debug"))
    return visibility or default_visibility, category or default_category

def _append_runtime_event(job_id, event, *, stage=None, operation=None, metadata=None,
                          visibility=None, category=None, sync=True, event_name=None):
    """Append one record to the job's runtime event log.

    ``sync=False`` skips the ``fsync``: the record is still handed to the OS
    immediately (any reader sees it), it is only not forced all the way to the
    platter.  The event log is an activity/diagnostic trail -- the business
    truth lives in ``state.json`` and the journal -- so paying a disk flush per
    record bought nothing but latency.
    """
    core = _core()
    event_name = event_name or (event.get("event") if isinstance(event, dict) else None)
    if not event_name:
        event_name = core._runtime_event_code(event.get("message") if isinstance(event, dict)
                                         else event)
    visibility, category = core._runtime_event_meta(event_name, visibility, category)
    record = {
        "timestamp": core._utc_now_iso(),
        "job_id": job_id,
        "pipeline": event.get("pipeline") if isinstance(event, dict) else None,
        "stage": stage or "",
        "operation": operation or "",
        "event": event_name,
        "message": event.get("message") if isinstance(event, dict) else str(event),
        "visibility": visibility,
        "category": category,
    }
    if record["pipeline"] is None:
        record["pipeline"] = "document_pipeline"
    if metadata:
        record["metadata"] = metadata
    path = core.runtime_events_path(job_id)
    # A diagnostic notice must never resurrect a task directory that another
    # operation (or the user) already deleted.
    if not path.parent.is_dir():
        return record
    path.parent.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    try:
        with path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
            stream.flush()
            if sync:
                os.fsync(stream.fileno())
    except OSError as exc:
        core._workflow_errors.raise_if_fatal(exc, job_id)
        raise
    with core._RUNTIME_PERSIST_LOCK:
        core._RUNTIME_PERSIST_STATS["event_appends"] += 1
        if sync:
            core._RUNTIME_PERSIST_STATS["fsyncs"] += 1
        core._RUNTIME_PERSIST_STATS["event_append_seconds"] += (
            time.perf_counter() - started)
    return record

def _runtime_event_lines_reverse(path):
    """Yield raw JSONL lines from the tail without loading the whole log.

    Bytes, not text: a reader can meet a line that is still being appended and
    ends inside a multi-byte character. The caller's JSON parse skips it.
    """
    with path.open("rb") as handle:
        position = handle.seek(0, os.SEEK_END)
        pending = b""
        while position:
            size = min(position, 8192)
            position -= size
            handle.seek(position)
            lines = (handle.read(size) + pending).split(b"\n")
            pending = lines[0]
            for line in reversed(lines[1:]):
                if line:
                    yield line
        if pending:
            yield pending

def read_runtime_events(job_id, limit=None, *, visibility=None, category=None):
    core = _core()
    path = core.runtime_events_path(job_id)
    if not path.is_file():
        return []
    events = []
    try:
        newest_first = bool(limit and limit > 0)
        lines = (core._runtime_event_lines_reverse(path) if newest_first else
                 path.read_bytes().split(b"\n"))
        for line in lines:
            try:
                value = json.loads(line)
            except (TypeError, ValueError):
                continue
            if isinstance(value, dict):
                event_visibility, event_category = core._runtime_event_meta(
                    value.get("event"), value.get("visibility"), value.get("category"))
                normalized = {**value, "visibility": event_visibility,
                              "category": event_category}
                if visibility and event_visibility != visibility:
                    continue
                if category and event_category != category:
                    continue
                events.append(normalized)
                if newest_first and len(events) >= limit:
                    break
    except OSError:
        return []
    if newest_first:
        return list(reversed(events))
    return events[-limit:] if limit else events

def _runtime_status_writer(job_id):
    """The per-job status writer; ``None`` when there is no job id."""
    core = _core()
    if not job_id:
        return None
    with core._RUNTIME_STATUS_LOCK:
        writer = core._RUNTIME_STATUS_WRITERS.get(job_id)
        if writer is None:
            writer = core._RuntimeStatusWriter(job_id)
            core._RUNTIME_STATUS_WRITERS[job_id] = writer
        return writer

def flush_runtime_status(job_id=None):
    """Write every pending status update now (terminal boundaries, shutdown)."""
    core = _core()
    with core._RUNTIME_STATUS_LOCK:
        if job_id:
            writers = [core._RUNTIME_STATUS_WRITERS[job_id]] if job_id in core._RUNTIME_STATUS_WRITERS else []
        else:
            writers = list(core._RUNTIME_STATUS_WRITERS.values())
    for writer in writers:
        writer.flush()

def reset_runtime_status(job_id=None):
    """Drop the pending status writers (a task reached a terminal boundary)."""
    core = _core()
    with core._RUNTIME_STATUS_LOCK:
        if job_id is None:
            writers = list(core._RUNTIME_STATUS_WRITERS.values())
            core._RUNTIME_STATUS_WRITERS.clear()
        else:
            writer = core._RUNTIME_STATUS_WRITERS.pop(job_id, None)
            writers = [writer] if writer is not None else []
    for writer in writers:
        writer.close()

def runtime_status_stats():
    core = _core()
    with core._RUNTIME_STATUS_LOCK:
        return {
            "writers": len(core._RUNTIME_STATUS_WRITERS),
            "submits": core._RUNTIME_STATUS_STATS["submits"],
            "flushes": core._RUNTIME_STATUS_STATS["flushes"],
            "coalesced": core._RUNTIME_STATUS_STATS["coalesced"],
            "dropped_terminal": core._RUNTIME_STATUS_STATS["dropped_terminal"],
        }

def _submit_runtime_status(job_id, **changes):
    """Hand a batch-progress status update to the merged status writer.

    Falls back to the synchronous path when there is no writer (no job id,
    or the writer was closed), so the behaviour never depends on whether the
    writer exists.
    """
    core = _core()
    writer = core._runtime_status_writer(job_id)
    if writer is None:
        return {}
    return writer.submit(**changes)

def _runtime_telemetry_request_started(job_id, *, purpose=None, operation_id=None):
    core = _core()
    coalescer = core._runtime_telemetry_coalescer(job_id)
    if coalescer is not None:
        coalescer.request_started(purpose=purpose, operation_id=operation_id)

def _runtime_telemetry_request_finished(job_id, *, purpose=None, operation_id=None,
                                        reasoning_level=None):
    core = _core()
    coalescer = core._runtime_telemetry_coalescer(job_id)
    if coalescer is not None:
        coalescer.request_finished(purpose=purpose, operation_id=operation_id,
                                   reasoning_level=reasoning_level)


# --- 0.8.5 runtime state machine: shared names and the B1 skeleton -----------
#
# B1 of `docs/design/0.8.5-runtime-state-machine.md`.  This section only adds
# shared names, the receipt type and the semantic table; **no production caller
# is switched over yet** (B2–B4 do that).  The existing ``core`` sets and every
# current call site keep their exact members and receipts, so behaviour is
# unchanged — that is B1's whole acceptance criterion.

#: Statuses that mean "a run is expected to be alive".
#: Same eight members as ``core.RUNTIME_ACTIVE_STATUSES``; ``idle`` is NOT here
#: (``resume_job`` refuses a task whose status is in that set, so adding it would
#: change resume legality).
STATE_ACTIVE = frozenset({
    "resume_requested", "queued", "starting", "running",
    "waiting_external", "cancelling", "pausing", "paused",
})

#: Active statuses that only record a user's request, written while an engine
#: child is still cold-starting (mirrors ``core.REQUEST_ONLY_STATUSES``).
STATE_REQUEST_ONLY = frozenset({"pausing", "cancelling"})

#: Statuses a run cannot come back from without an explicit transition.
STATE_TERMINAL = frozenset({
    "completed", "failed", "cancelled", "interrupted", "idle_incomplete",
})

#: Persisted idle: neither active nor terminal.
STATE_IDLE = frozenset({"idle"})


class TransitionResult:
    """The receipt of one attempted state transition (design §4.1).

    ``WRITE_FAILED`` is deliberately distinct from ``SATISFIED``: a write that
    never reached disk must never be reported as success (CX-42 §3).
    """

    COMMITTED = "committed"          # this call wrote the new state
    SATISFIED = "satisfied"          # in-lock proof the generation already got there
    SUPERSEDED = "superseded"        # a newer generation owns the run; zero writes
    INDETERMINATE = "indeterminate"  # evidence/read unavailable; retryable, not success
    WRITE_FAILED = "write_failed"    # the replace did not land; retryable

    __slots__ = ("outcome", "status", "reason", "in_memory_only")

    def __init__(self, outcome, *, status="", reason="", in_memory_only=False):
        self.outcome = outcome
        self.status = status
        self.reason = reason
        self.in_memory_only = in_memory_only

    @property
    def ok(self):
        """True only for a state that actually reached disk (or was proven there)."""
        return self.outcome in (self.COMMITTED, self.SATISFIED)

    def __repr__(self):  # pragma: no cover - diagnostics
        return (f"TransitionResult({self.outcome!r}, status={self.status!r}, "
                f"reason={self.reason!r}, in_memory_only={self.in_memory_only!r})")


#: Intent -> (allowed `from` states, whether the write must land, result kind).
#: The table is data so later boundaries can consume it without re-deriving the
#: rules; B1 wires none of it into production.
TRANSITIONS = {
    "launch": (STATE_IDLE | STATE_TERMINAL | frozenset(), True, "queued"),
    "resume": (STATE_TERMINAL | STATE_IDLE, True, "resume_requested"),
    "adopt": (frozenset({"launch_prepared", "queued", "starting"}), True, "running"),
    "retry": (frozenset({"failed", "cancelled", "interrupted"}), True, "idle_incomplete"),
    "rescan_start": (frozenset({"idle_incomplete", "failed", "idle"}), True, "running"),
    "rescan_end": (frozenset({"running"}), True, None),
    "pause": (frozenset({"running", "waiting_external"}), True, "pausing"),
    "pause_reached": (frozenset({"pausing"}), True, "paused"),
    "continue": (frozenset({"paused"}), True, "running"),
    "stop_cancel": (STATE_ACTIVE, True, "cancelling"),
    "stop_exit": (STATE_ACTIVE, True, "cancelling"),
    "abort_launch": (frozenset({"queued", "starting"}), True, None),
    "worker_end": (STATE_ACTIVE, True, None),
    "worker_failed": (STATE_ACTIVE, True, "failed"),
    "monitor_end": (STATE_ACTIVE, True, None),
    "lost": (STATE_ACTIVE, True, "interrupted"),
    "owner_clear": (STATE_TERMINAL, False, None),
    "heartbeat": (STATE_ACTIVE, False, None),
    "progress": (STATE_ACTIVE, False, None),
}


def _inlock_owner_evidence(current):
    """Owner evidence derived from the locked read alone (no other locks).

    A live pid in the worker block means somebody is executing; an active status
    without one is indistinguishable from a crash left-over, which the takeover
    path already handles — so it is reported as released rather than blocking a
    legitimate recovery.
    """
    if not isinstance(current, dict):
        return OWNER_RELEASED
    worker = current.get("worker") or {}
    pid = worker.get("owner_pid")
    if pid:
        try:
            if _core()._runtime_pid_alive(pid):
                return OWNER_ALIVE
        except Exception:  # noqa: BLE001 - a failed probe is not "released"
            return OWNER_UNKNOWN
    return OWNER_RELEASED


def _write_reached_disk(job_id, written) -> bool:
    """True when the state on disk already shows what `written` claims."""
    try:
        on_disk = _core().load_runtime_state(job_id) or {}
    except Exception:  # noqa: BLE001 - a failed check must not claim success
        return False
    for key in ("status", "worker"):
        if key in written and on_disk.get(key) != written.get(key):
            return False
    return True


#: Transitions whose decision this boundary implements.  Everything else still
#: raises, so a caller cannot depend on semantics that are not settled yet.
WIRED_TRANSITIONS = frozenset({"launch", "adopt", "owner_clear"})


def apply_runtime_transition(transition, *, job_id, actor=None, evidence=None,
                             incoming_token=None, worker_id=None, **changes):
    """The single locked entry point for runtime-state writes (design §4).

    The decision runs **inside** ``update_runtime_state``'s write lock via its
    ``decide`` callback, so the token compare, the owner evidence and the result
    all come from one read — the whole point of the exercise.

    Only :data:`WIRED_TRANSITIONS` are implemented in this boundary; B3 wires the
    terminal transitions.  Anything else raises rather than guessing.
    """
    core = _core()
    if transition not in WIRED_TRANSITIONS:
        raise NotImplementedError(
            f"apply_runtime_transition({transition!r}): wired in a later "
            "boundary (see docs/design/0.8.5-runtime-state-machine.md)")

    # `update_runtime_state` answers "nothing written" with None, which would
    # flatten SATISFIED / SUPERSEDED / INDETERMINATE into one result (CX-53 §2).
    # The callback records the precise answer instead.
    declined = {"verdict": None}

    def decide(current):
        if transition == "launch":
            # CX-53 §2: legality and the owner evidence are decided **in the lock**,
            # from this read.  A caller-supplied `OWNER_RELEASED` used to let a new
            # launch overwrite a running task.
            recorded_token = ""
            if isinstance(current, dict):
                recorded_token = str((current.get("launch") or {}).get("token") or "")
            if recorded_token and incoming_token and recorded_token == str(incoming_token):
                # Same generation: a replay is satisfied by definition, whatever
                # state that generation has already reached.
                declined["verdict"] = TransitionResult(
                    TransitionResult.SATISFIED, reason="same_generation")
                return core._RUNTIME_SKIP
            status = str((current or {}).get("status") or "")
            inlock = _inlock_owner_evidence(current) if evidence is None else evidence
            if status in STATE_ACTIVE and status != "resume_requested" \
                    and inlock == OWNER_ALIVE:
                # A live executor owns this run: never replace it, whatever the
                # caller believes (CX-53 §2's reproduced overwrite).
                declined["verdict"] = TransitionResult(
                    TransitionResult.SUPERSEDED, reason="owner_alive")
                return core._RUNTIME_SKIP
            if status and status not in QUEUEABLE_FROM and status not in STATE_ACTIVE:
                # `completed`/`waiting_manual`: re-running needs the explicit
                # resume path, not a bare launch.
                declined["verdict"] = TransitionResult(
                    TransitionResult.SUPERSEDED, reason="state_not_queueable")
                return core._RUNTIME_SKIP
            verdict = qualify_generation(current, incoming_token=incoming_token,
                                         evidence=inlock)
            if verdict != TransitionResult.COMMITTED:
                declined["verdict"] = TransitionResult(verdict, reason="launch_declined")
                return core._RUNTIME_SKIP
            return {"launch": {"token": incoming_token}}
        if transition == "adopt":
            bound = str((current.get("worker") or {}).get("worker_id") or "")
            recorded = ""
            if isinstance(current, dict):
                recorded = str((current.get("launch") or {}).get("token") or "")
            same_generation = bool(incoming_token) and recorded == str(incoming_token)
            if bound and bound != str(worker_id or "") and same_generation:
                # Another executor already owns *this* generation: refuse, zero
                # writes.  (CX-43: "same token" alone must not let a different
                # worker in as a first takeover.)  A worker id left behind by an
                # *older* generation — the in-process restart case, which has no
                # token — is residue and the new worker takes over.
                declined["verdict"] = TransitionResult(
                    TransitionResult.SUPERSEDED, reason="foreign_worker")
                return core._RUNTIME_SKIP
            kept = preserve_cold_start_stops(current, incoming_token=incoming_token)
            # Unbound -> first binding.  Already bound to *me* -> a replay that
            # still advances a not-yet-`running` status; writing it again is
            # idempotent, and refusing would leave the child's own `queued`
            # uncommitted (the exact CX-42 failure).
            return {"worker": {**(current.get("worker") or {}),
                               "worker_id": worker_id}, **kept}
        # owner_clear: an old generation must not clear a newer block, and that
        # refusal is SUPERSEDED — not SATISFIED (CX-55 §3).  The check lives here,
        # in the lock, so the receipt is the decision's own.
        if transition == "owner_clear" and incoming_token:
            recorded_launch = ""
            if isinstance(current, dict):
                recorded_launch = str((current.get("launch") or {}).get("token") or "")
            if recorded_launch and recorded_launch != str(incoming_token):
                declined["verdict"] = TransitionResult(
                    TransitionResult.SUPERSEDED, reason="stale_generation")
                return core._RUNTIME_SKIP
        # owner_clear: only an already-clean block is a no-op
        receipt = owner_clear_receipt(current)
        if receipt.outcome == TransitionResult.SATISFIED:
            declined["verdict"] = receipt
            return core._RUNTIME_SKIP
        return {"worker": {"owner_pid": None, "worker_id": None,
                           "lease_expires_at": None}}

    # Receipt class per design §7: owner cleanup is best-effort (a contended lock
    # drops this attempt, like the code it replaces); launch/adopt must land.
    best_effort = transition == "owner_clear"
    # `launch` must NOT guard on the recorded token: replacing the previous
    # generation is its whole purpose, and `qualify_generation` already decided
    # that replacement is legal.  Every write made *by* a generation — the
    # takeover and the monitor's cleanup — is guarded (CX-53 §1: an old token
    # must not clear a newer generation's worker block).
    # `owner_clear` does its generation check inside `decide` (CX-55 §3): the
    # cheaper `expect_launch_token` guard answers None before the callback runs,
    # which would report a refusal as "nothing to do" (SATISFIED) instead of
    # SUPERSEDED.
    guard = incoming_token if transition == "adopt" else None
    written = core.update_runtime_state(
        job_id, on_timeout="skip" if best_effort else "retry",
        require_replace=not best_effort,
        expect_launch_token=guard,
        decide=decide, **changes)
    # Three non-success outcomes must stay distinguishable (CX-53 §1):
    #   * the lock was contended and this best-effort tick was dropped;
    #   * a Windows sharing violation returned the in-memory state (nothing
    #     landed on disk);
    #   * the decision itself declined to write.
    if written is core.RUNTIME_WRITE_SKIPPED:
        return TransitionResult(TransitionResult.WRITE_FAILED,
                                reason="lock_contended")
    if written is None:
        if declined["verdict"] is not None:
            return declined["verdict"]
        return TransitionResult(
            TransitionResult.SATISFIED if transition == "owner_clear"
            else TransitionResult.SUPERSEDED,
            reason="no_write")
    if (best_effort and isinstance(written, dict)
            and not _write_reached_disk(job_id, written)):
        # The in-memory dict a sharing violation hands back is not a write.
        return TransitionResult(TransitionResult.WRITE_FAILED,
                                in_memory_only=True, reason="replace_degraded")
    return TransitionResult(TransitionResult.COMMITTED,
                            status=(written or {}).get("status", ""))


# --- B2: the three rules CX-43 required before wiring ------------------------
#
# CX-43 blocked B2 until three start/stop rules were "defined for real":
# generation qualification, cold-start stop bits, and the owner-cleanup receipt.
# They are pure decisions here — no I/O, no locking — so they can be tested
# exhaustively before any production caller is switched over.

#: The only states a launch may queue from (design §5.2-A).  ``completed`` and
#: ``waiting_manual`` are deliberately absent: ``RUNTIME_ACTIONS`` gives them
#: only "view", so re-running them needs the explicit resume path first.
#: The "no state file yet" case is represented by ``None``, not by a member.
QUEUEABLE_FROM = frozenset({
    "idle", "failed", "cancelled", "interrupted", "idle_incomplete",
})


def qualify_generation(current, *, incoming_token, evidence):
    """May a launch with ``incoming_token`` replace the recorded generation?

    ``evidence`` is what the caller can prove right now: one of
    :data:`OWNER_ALIVE`, :data:`OWNER_RELEASED`, :data:`OWNER_UNKNOWN`.
    A user's request (resume/retry) is **not** evidence that the old executor is
    gone: the persisted terminal can be written before the execution lock is
    released (CX-43 §2 rule 1).
    """
    if not isinstance(current, dict):
        return TransitionResult.COMMITTED  # nothing to replace
    recorded = (current.get("launch") or {}).get("token") or ""
    if recorded and str(recorded) == str(incoming_token or ""):
        # The same generation: a replay, not a replacement.
        return TransitionResult.SATISFIED
    if recorded and evidence == OWNER_ALIVE:
        # Somebody is still executing this run; a fresh token would orphan it.
        return TransitionResult.SUPERSEDED
    if evidence == OWNER_UNKNOWN:
        # Cannot prove the old executor is gone: retry later, never guess.
        return TransitionResult.INDETERMINATE
    return TransitionResult.COMMITTED  # no record, or provably released


def preserve_cold_start_stops(current, *, incoming_token):
    """The stop bits a same-generation takeover must carry over (CX-43 §2 rule 2).

    Between the parent's liveness check and the child's takeover the user can
    write ``pausing``/``cancelling`` for this very generation.  The child must
    keep those requests (it is the only one left to honour them) instead of
    clearing them together with the previous run's leftovers.
    """
    if not isinstance(current, dict):
        return {}
    recorded = (current.get("launch") or {}).get("token") or ""
    # No record at all (an in-process run, or a file written before tokens
    # existed) means "this generation" — the caller holding the execution lock is
    # the one taking over.  Only a *different* recorded token is another run.
    if recorded and str(recorded) != str(incoming_token or ""):
        return {}
    kept = {}
    for bit in ("pause_requested", "cancel_requested", "exit_requested"):
        if current.get(bit):
            kept[bit] = True
    return kept


def takeover_is_first_binding(current, *, incoming_token, worker_id):
    """True for a first takeover, False for a same-generation replay.

    CX-43 §2 rule 2: "same token" alone must not be treated as a replay — that
    leaves the child's own ``queued`` uncommitted.  Only a *different* bound
    worker may not sneak in as either a replay or a first takeover.
    """
    if not isinstance(current, dict):
        return True
    bound = str((current.get("worker") or {}).get("worker_id") or "")
    # Only an *unbound* generation can be bound for the first time.  A worker id
    # already recorded — mine (a replay) or another's (a foreign generation) —
    # is not a first binding either way.
    return not bound


def owner_clear_receipt(current):
    """Whether clearing the owner block is a real write or already satisfied.

    CX-43 §2 rule 3: when the block still carries a pid/id/lease, cleaning it is
    a genuine write and must be committed or reported failed — only an already
    clean block is ``SATISFIED``.
    """
    if not isinstance(current, dict):
        return TransitionResult(TransitionResult.COMMITTED, reason="no_state")
    worker = current.get("worker") or {}
    dirty = bool(worker.get("owner_pid") or worker.get("worker_id")
                 or worker.get("lease_expires_at"))
    outcome = (TransitionResult.COMMITTED if dirty else TransitionResult.SATISFIED)
    return TransitionResult(outcome, reason="owner_block_dirty" if dirty else "owner_block_clean")


#: Evidence strengths for :func:`qualify_generation`.
OWNER_ALIVE = "alive"        # a thread/child/pid proves someone is executing
OWNER_RELEASED = "released"  # the generation is provably finished
OWNER_UNKNOWN = "unknown"    # the probe failed; "unknown" is NOT "released"
