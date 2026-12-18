"""Role events for the workbench (issue #943, UI-framework neutral).

An event says which role worked on which batch (or segment range), what it
produced, and where it handed off or stopped.  The projection is strictly
read-only: it only reads the existing task snapshot, state journal, runtime
state and runtime event log, and never creates or rewrites a file.

Missing fields stay missing.  Old tasks with no historical log therefore expose
only what their current snapshot proves; we do not invent timestamps, batches,
attempts, roles or artifacts.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple


ROLE_TRANSLATOR = "translator"
ROLE_REPAIRER = "repairer"
ROLE_REVIEWER = "reviewer"
ROLE_HUMAN = "human"
ROLE_DELIVERER = "deliverer"
ROLES = (ROLE_TRANSLATOR, ROLE_REPAIRER, ROLE_REVIEWER, ROLE_HUMAN, ROLE_DELIVERER)

STAGE_PREPARE = "prepare"
STAGE_TRANSLATE = "translate"
STAGE_REVIEW = "review"
STAGE_DELIVER = "deliver"
STAGES = (STAGE_PREPARE, STAGE_TRANSLATE, STAGE_REVIEW, STAGE_DELIVER)

STATUS_RUNNING = "running"
STATUS_COMPLETED = "completed"
STATUS_FAILED = "failed"
STATUS_PAUSED = "paused"
STATUS_CANCELLED = "cancelled"
STATUS_INTERRUPTED = "interrupted"
STATUS_STALLED = "stalled"
STATUS_NEEDS_REVIEW = "needs_review"
STATUS_REJECTED = "rejected"
STATUS_SKIPPED = "skipped"

_STAGE_BY_ROLE = {
    ROLE_TRANSLATOR: STAGE_TRANSLATE,
    ROLE_REPAIRER: STAGE_REVIEW,
    ROLE_REVIEWER: STAGE_REVIEW,
    ROLE_DELIVERER: STAGE_DELIVER,
}

#: Raw structured operation/phase ids (never translated UI copy) -> role.
_ROLE_BY_OPERATION = {
    "translation": ROLE_TRANSLATOR,
    "translation_generation": ROLE_TRANSLATOR,
    "translation_retry": ROLE_TRANSLATOR,
    "context_build": ROLE_TRANSLATOR,
    "state_commit": ROLE_TRANSLATOR,
    "state_commit_done": ROLE_TRANSLATOR,
    "generation": ROLE_TRANSLATOR,
    "generation_started": ROLE_TRANSLATOR,
    "generation_done": ROLE_TRANSLATOR,
    "repair": ROLE_REPAIRER,
    "translation_repair": ROLE_REPAIRER,
    "quality_repair": ROLE_REPAIRER,
    "shadow_repair": ROLE_REPAIRER,
    "review": ROLE_REVIEWER,
    "translation_review": ROLE_REVIEWER,
    "translation_semantic_review": ROLE_REVIEWER,
    "translation_qa": ROLE_REVIEWER,
    "translation_deterministic_qa": ROLE_REVIEWER,
    "final_review": ROLE_REVIEWER,
    "semantic_review": ROLE_REVIEWER,
    "semantic_review_done": ROLE_REVIEWER,
    "semantic_review_skipped": ROLE_REVIEWER,
    "semantic_review_skipped_low_risk": ROLE_REVIEWER,
    "deterministic_qa": ROLE_REVIEWER,
    "deterministic_qa_done": ROLE_REVIEWER,
    "suggested_shadow_review": ROLE_REVIEWER,
    "translation_review_complete": ROLE_REVIEWER,
    "delivery": ROLE_DELIVERER,
    "delivery_snapshot": ROLE_DELIVERER,
    "freeze": ROLE_DELIVERER,
}

_STAGE_ALIASES = {
    "prepare": STAGE_PREPARE,
    "preparation": STAGE_PREPARE,
    "terms": STAGE_PREPARE,
    "terminology": STAGE_PREPARE,
    "translate": STAGE_TRANSLATE,
    "translation": STAGE_TRANSLATE,
    "translation_generation": STAGE_TRANSLATE,
    "review": STAGE_REVIEW,
    "translation_review": STAGE_REVIEW,
    "translation_qa": STAGE_REVIEW,
    "translation_repair": STAGE_REVIEW,
    "final_review": STAGE_REVIEW,
    "deliver": STAGE_DELIVER,
    "delivery": STAGE_DELIVER,
}

_ACTIVE_RUNTIME_STATUSES = frozenset({
    "running", "waiting_external", "pausing", "cancelling",
})
_SNAPSHOT_RUNTIME_STATUSES = _ACTIVE_RUNTIME_STATUSES | frozenset({
    "paused", "failed", "interrupted", "stalled", "cancelled",
    "starting", "queued", "resume_requested",
})

_LIFECYCLE_EVENT_STATUS = {
    "job_failed": STATUS_FAILED,
    "stalled": STATUS_STALLED,
    "interrupted": STATUS_INTERRUPTED,
    "job_cancelled": STATUS_CANCELLED,
    "cancel_requested": "cancelling",
    "pause_requested": "pausing",
    "job_paused": STATUS_PAUSED,
    "job_paused_privacy_mode": STATUS_PAUSED,
    "job_continued": STATUS_RUNNING,
    "continue_requested": STATUS_RUNNING,
    "connection_changed_restart": STATUS_RUNNING,
    "job_stopped_for_exit": STATUS_INTERRUPTED,
    "resume_requested": STATUS_RUNNING,
    "pipeline_resumed": STATUS_RUNNING,
    "retry_requested": STATUS_RUNNING,
    "job_completed": STATUS_COMPLETED,
}

#: Pause/continue/exit events are historical facts even when a stop happened
#: before an operation id was published; do not drop their timeline record.
_BARE_LIFECYCLE_EVENTS = frozenset({
    "job_paused", "job_paused_privacy_mode", "job_continued",
    "continue_requested", "job_stopped_for_exit", "pause_requested",
})

#: Internal writers that append audit rows to ``state["human_actions"]`` but are
#: not human decisions.  They must not be relabelled as a human role event.
_NON_HUMAN_ACTORS = frozenset({
    "pipeline", "source_update", "system", "worker", "auto", "auto_repair",
    "deterministic", "scheduler",
})
_NON_HUMAN_ACTION_NAMES = frozenset({
    "translation_batch", "translation_checkpoint_truncate",
})

_OVERLAY_STATUS = {
    "accepted": STATUS_COMPLETED,
    "needs_review": STATUS_NEEDS_REVIEW,
    "rejected": STATUS_REJECTED,
    "pending": STATUS_RUNNING,
}

_PANEL_STATUS = {
    STATUS_COMPLETED: "completed",
    STATUS_RUNNING: "running",
    STATUS_FAILED: "failed",
    STATUS_INTERRUPTED: "failed",
    STATUS_STALLED: "failed",
    STATUS_PAUSED: "warning",
    STATUS_CANCELLED: "warning",
    "cancelling": "warning",
    STATUS_NEEDS_REVIEW: "warning",
    STATUS_REJECTED: "warning",
    STATUS_SKIPPED: "warning",
}

_HUMAN_STAGE = (
    ("deliver", STAGE_DELIVER),
    ("delivery", STAGE_DELIVER),
    ("snapshot", STAGE_DELIVER),
    ("freeze", STAGE_DELIVER),
    ("case_", STAGE_REVIEW),
    ("finding", STAGE_REVIEW),
    ("review", STAGE_REVIEW),
    ("human", STAGE_REVIEW),
    ("translation", STAGE_TRANSLATE),
    ("retry", STAGE_TRANSLATE),
    ("glossary", STAGE_PREPARE),
    ("term", STAGE_PREPARE),
    ("style", STAGE_PREPARE),
    ("source", STAGE_PREPARE),
)


@dataclass(frozen=True)
class RoleEvent:
    """One role handoff/operation fact recovered from existing task records."""

    event_id: str
    job_id: str
    attempt: Optional[int] = None
    operation: Optional[str] = None
    role: Optional[str] = None
    stage: Optional[str] = None
    section_id: Optional[str] = None
    batch: Optional[int] = None
    segment_ids: Tuple[int, ...] = ()
    status: str = STATUS_COMPLETED
    reason: Optional[str] = None
    artifacts: Tuple[Dict[str, Any], ...] = ()
    handoff_from: Optional[str] = None
    handoff_to: Optional[str] = None
    timestamp: Optional[str] = None
    call_id: Optional[str] = None

    def as_dict(self) -> Dict[str, Any]:
        return {
            "event_id": self.event_id,
            "job_id": self.job_id,
            "attempt": self.attempt,
            "operation": self.operation,
            "role": self.role,
            "stage": self.stage,
            "section_id": self.section_id,
            "batch": self.batch,
            "segment_ids": list(self.segment_ids),
            "status": self.status,
            "reason": self.reason,
            "artifacts": [dict(item) for item in self.artifacts],
            "handoff_from": self.handoff_from,
            "handoff_to": self.handoff_to,
            "timestamp": self.timestamp,
            "call_id": self.call_id,
        }


def _field(event: Any, key: str, default: Any = None) -> Any:
    if isinstance(event, Mapping):
        return event.get(key, default)
    return getattr(event, key, default)


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _sequence(value: Any) -> Tuple[Any, ...]:
    return tuple(value) if isinstance(value, (list, tuple)) else ()


def _text(value: Any) -> Optional[str]:
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text or None


def _integer(value: Any) -> Optional[int]:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _attempt(mapping: Mapping[str, Any]) -> Optional[int]:
    value = _integer(mapping.get("attempt"))
    return value if value is not None and value > 0 else None


def _segment_ids(value: Any) -> Tuple[int, ...]:
    if not isinstance(value, (list, tuple)):
        return ()
    result: List[int] = []
    for item in value:
        number = _integer(item)
        if number is not None and number >= 0 and number not in result:
            result.append(number)
    return tuple(result)


def _first_text(*values: Any) -> Optional[str]:
    for value in values:
        text = _text(value)
        if text:
            return text
    return None


def _reason_text(value: Any) -> Optional[str]:
    """Read a reason from a string or the structured runtime error dict."""
    if isinstance(value, Mapping):
        return _first_text(value.get("message"), value.get("reason"),
                           value.get("detail"), value.get("type"))
    return _text(value)


def _first_reason(*values: Any) -> Optional[str]:
    for value in values:
        text = _reason_text(value)
        if text:
            return text
    return None


def _first_int(*values: Any) -> Optional[int]:
    for value in values:
        number = _integer(value)
        if number is not None:
            return number
    return None


def _event_id(*parts: Any) -> str:
    payload = json.dumps(parts, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _artifact(kind: str, ref: str, *, job_dir: Optional[Path] = None,
              path: Optional[Path] = None, **extra: Any) -> Dict[str, Any]:
    item: Dict[str, Any] = {"kind": kind, "ref": str(ref)}
    item.update(extra)
    if path is not None:
        candidate = Path(path)
        if not candidate.is_absolute() and job_dir is not None:
            candidate = Path(job_dir) / candidate
        try:
            exists = candidate.is_file()
        except OSError:
            exists = False
        if exists:
            item["path"] = str(candidate)
    return item


def _role_for_text(value: Any) -> Optional[str]:
    text = str(value or "").strip().lower()
    if not text:
        return None
    if text in ROLES:
        return text
    return _ROLE_BY_OPERATION.get(text)


def _stage_for_text(value: Any) -> Optional[str]:
    text = str(value or "").strip().lower()
    return _STAGE_ALIASES.get(text) if text else None


def _structured_context(source: Mapping[str, Any], *,
                        metadata: Optional[Mapping[str, Any]] = None
                        ) -> Tuple[Optional[str], Optional[str], Optional[str], Optional[str]]:
    """Return ``(role, operation, stage, explicit_stage_text)`` from raw ids."""
    meta = _mapping(metadata)
    operation = _first_text(
        meta.get("operation_id"), source.get("operation_id"),
        meta.get("operation"), source.get("operation"),
        meta.get("phase"), source.get("phase"),
    )
    stage_text = _first_text(
        meta.get("stage"), source.get("stage"),
        meta.get("stage_id"), source.get("stage_id"),
        meta.get("phase"), source.get("phase"),
    )
    explicit_role = _first_text(meta.get("role"), source.get("role"))
    role = explicit_role
    if role is None:
        for value in (
            operation,
            meta.get("operation_id"), source.get("operation_id"),
            meta.get("phase"), source.get("phase"),
            meta.get("operation"), source.get("operation"),
            stage_text,
        ):
            role = _role_for_text(value)
            if role:
                break
    if role is not None and explicit_role is None and role not in ROLES:
        role = None
    stage = _stage_for_text(stage_text)
    if stage is None and role is not None:
        stage = _STAGE_BY_ROLE.get(role)
    return role, operation, stage, stage_text


def _runtime_core(runtime: Any) -> Mapping[str, Any]:
    if not isinstance(runtime, Mapping):
        return {}
    runtime = dict(runtime)
    nested = runtime.get("runtime")
    if isinstance(nested, Mapping):
        merged = dict(nested)
        for key, value in runtime.items():
            if key == "runtime":
                continue
            if value not in (None, "", {}, []):
                merged[key] = value
        return merged
    return runtime


def _human_stage(action: Optional[str]) -> Optional[str]:
    key = str(action or "").strip().lower()
    if not key:
        return None
    for needle, stage in _HUMAN_STAGE:
        if needle in key:
            return stage
    return None


def _review_status(item: Mapping[str, Any]) -> Tuple[str, Optional[str]]:
    decision = str(item.get("decision") or "").strip().lower()
    receipt = _mapping(item.get("completion_receipt"))
    receipt_status = str(receipt.get("status") or "").strip().lower()
    if decision == "failed" or receipt_status == "failed":
        return STATUS_FAILED, _first_text(item.get("error"), receipt.get("error"))
    if decision == "skipped_low_risk" or receipt_status == "skipped_low_risk":
        return STATUS_SKIPPED, None
    return STATUS_COMPLETED, None


def recover_role_events(job_id: str, *,
                        state: Optional[Mapping[str, Any]] = None,
                        journal_records: Optional[Iterable[Mapping[str, Any]]] = None,
                        runtime_state: Optional[Mapping[str, Any]] = None,
                        runtime_events: Optional[Iterable[Mapping[str, Any]]] = None,
                        job_dir: Optional[Path] = None) -> Tuple[RoleEvent, ...]:
    """Recover role events from a snapshot, journal records and runtime logs.

    Pure and deterministic: repeating it over the same inputs returns the same
    events (and the same call counts), without touching the filesystem.  Fields
    absent from the source stay ``None``/empty; nothing is filled with the
    current time or with translated UI text.
    """
    state = _mapping(state)
    job_root = Path(job_dir) if job_dir is not None else None
    journal_records = tuple(journal_records or ())
    runtime_events = tuple(runtime_events or ())
    events: List[RoleEvent] = []
    state_path = job_root / "state.json" if job_root is not None else None
    journal_path = job_root / "state_journal.jsonl" if job_root is not None else None

    # --- translation / repair / review batches recorded in the journal -----
    for order, record in enumerate(journal_records):
        if not isinstance(record, Mapping):
            continue
        mutation = _text(record.get("mutation"))
        if mutation not in (None, "translation_batch_committed"):
            continue
        seq = _integer(record.get("seq"))
        batch = _integer(record.get("batch"))
        segment_ids = _segment_ids(record.get("segment_ids"))
        attempt = _attempt(record)
        timestamp = _text(record.get("ts"))
        section_id = _first_text(record.get("section_id"))
        record_call = _first_text(record.get("call_id"))
        extend = _mapping(record.get("extend"))
        overlays = [item for item in _sequence(extend.get("repair_overlays"))
                    if isinstance(item, Mapping)]
        reviews = [item for item in _sequence(extend.get("review_evidence"))
                   if isinstance(item, Mapping)]
        journal_ref = (
            f"state_journal.jsonl#seq={seq}" if seq is not None
            else f"state_journal.jsonl#record={order}"
        )
        journal_artifact = _artifact(
            "journal_record", journal_ref, job_dir=job_root,
            path=journal_path, batch=batch)
        if mutation is None and batch is None and not segment_ids and not overlays and not reviews:
            continue
        next_role = (ROLE_REPAIRER if overlays else
                     ROLE_REVIEWER if reviews else None)
        events.append(RoleEvent(
            event_id=_event_id("journal", job_id, seq if seq is not None else order,
                               "translation"),
            job_id=job_id, attempt=attempt, operation="translation_batch",
            role=ROLE_TRANSLATOR, stage=STAGE_TRANSLATE,
            section_id=section_id, batch=batch, segment_ids=segment_ids,
            status=STATUS_COMPLETED, artifacts=(journal_artifact,),
            handoff_to=next_role, timestamp=timestamp, call_id=record_call,
        ))
        for position, overlay in enumerate(overlays):
            overlay_batch = _first_int(overlay.get("batch"), batch)
            if _integer(overlay.get("segment_id")) is not None:
                overlay_segments = (_integer(overlay.get("segment_id")),)
            else:
                overlay_segments = _segment_ids(overlay.get("segment_ids"))
            if not overlay_segments:
                decisions = [item for item in _sequence(overlay.get("decisions"))
                             if isinstance(item, Mapping)]
                overlay_segments = _segment_ids(
                    [item.get("segment_index") for item in decisions])
            raw_status = str(overlay.get("status") or "").strip().lower()
            status = _OVERLAY_STATUS.get(raw_status, raw_status or STATUS_COMPLETED)
            reason = _first_text(overlay.get("rejection"), overlay.get("error"))
            events.append(RoleEvent(
                event_id=_event_id("journal", job_id,
                                   seq if seq is not None else order,
                                   "repair", position),
                job_id=job_id, attempt=attempt, operation="repair_overlay",
                role=ROLE_REPAIRER, stage=STAGE_REVIEW,
                section_id=section_id, batch=overlay_batch,
                segment_ids=overlay_segments, status=status, reason=reason,
                artifacts=(journal_artifact,),
                handoff_from=ROLE_TRANSLATOR,
                handoff_to=ROLE_REVIEWER if reviews else None,
                timestamp=timestamp,
                call_id=_first_text(overlay.get("call_id"), record_call),
            ))
        for position, review in enumerate(reviews):
            review_batch = _first_int(review.get("batch"), batch)
            receipt = _mapping(review.get("completion_receipt"))
            review_segments = _segment_ids(
                review.get("segment_ids") or receipt.get("reviewed_segment_ids"))
            status, reason = _review_status(review)
            events.append(RoleEvent(
                event_id=_event_id("journal", job_id,
                                   seq if seq is not None else order,
                                   "review", position),
                job_id=job_id, attempt=attempt, operation="review",
                role=ROLE_REVIEWER, stage=STAGE_REVIEW,
                section_id=section_id, batch=review_batch,
                segment_ids=review_segments, status=status, reason=reason,
                artifacts=(journal_artifact,),
                handoff_from=(ROLE_REPAIRER if overlays else ROLE_TRANSLATOR),
                timestamp=timestamp,
                call_id=_first_text(
                    review.get("review_event_id"), review.get("call_id"),
                    record_call),
            ))
        for position, action in enumerate(
                item for item in _sequence(extend.get("human_actions"))
                if isinstance(item, Mapping)):
            event = _human_action_event(
                job_id, action, job_root, state_path, order=position)
            if event is not None:
                events.append(event)

    # --- snapshot human actions and frozen delivery snapshots --------------
    for position, action in enumerate(
            item for item in _sequence(state.get("human_actions"))
            if isinstance(item, Mapping)):
        event = _human_action_event(
            job_id, action, job_root, state_path, order=position)
        if event is not None:
            events.append(event)
    for position, snapshot in enumerate(
            item for item in _sequence(state.get("delivery_snapshots"))
            if isinstance(item, Mapping)):
        version = _first_int(snapshot.get("version"), snapshot.get("snapshot_version"))
        if version is None:
            continue
        manifest_path = (job_root / "delivery_snapshots" / f"v{version}"
                         / "snapshot_manifest.json") if job_root is not None else None
        artifact = _artifact(
            "delivery_snapshot", f"v{version}", job_dir=job_root,
            path=manifest_path, version=version)
        events.append(RoleEvent(
            event_id=_event_id("delivery", job_id, version,
                               _text(snapshot.get("created_at"))),
            job_id=job_id,
            attempt=_attempt(snapshot),
            operation="delivery_snapshot",
            role=ROLE_DELIVERER, stage=STAGE_DELIVER,
            status=STATUS_COMPLETED, artifacts=(artifact,),
            timestamp=_first_text(snapshot.get("created_at"),
                                  snapshot.get("frozen_at")),
            call_id=_first_text(snapshot.get("call_id")),
        ))

    # --- runtime snapshot / lifecycle log ----------------------------------
    snapshot_runtime = _runtime_core(runtime_state)
    snapshot_event = _runtime_snapshot_event(
        job_id, snapshot_runtime, job_root)
    runtime_role_events: List[RoleEvent] = []
    for index, raw in enumerate(runtime_events or ()):
        if not isinstance(raw, Mapping):
            continue
        converted, _ = _runtime_event_to_role_event(
            job_id, raw, index, job_root)
        if converted is not None:
            runtime_role_events.append(converted)

    consumed: set = set()
    if snapshot_event is not None:
        merged = snapshot_event
        matching: List[Tuple[Optional[RoleEvent], Optional[str], Optional[str]]] = []
        for index, raw in enumerate(runtime_events or ()):
            if not isinstance(raw, Mapping):
                continue
            name = str(raw.get("event") or "").strip()
            mapped = _LIFECYCLE_EVENT_STATUS.get(name)
            if mapped != merged.status:
                continue
            meta = _mapping(raw.get("metadata"))
            event_attempt = _first_int(meta.get("attempt"), raw.get("attempt"))
            if event_attempt is not None and merged.attempt is not None \
                    and event_attempt != merged.attempt:
                continue
            converted, _ = _runtime_event_to_role_event(
                job_id, raw, index, job_root)
            if converted is None:
                # Bare lifecycle record: still enrich timestamp/reason only
                # from explicit structured metadata keys (never from message).
                timestamp = _text(raw.get("timestamp") or raw.get("at"))
                reason = _first_reason(meta.get("reason"), meta.get("error"),
                                       raw.get("reason"), raw.get("error"))
            else:
                timestamp = converted.timestamp
                reason = converted.reason
            matching.append((converted, timestamp, reason))
        if matching:
            # Merge only the latest matching transition into the current
            # snapshot; older transitions (pause -> continue -> pause, ...)
            # are history and must stay as their own events.
            converted, timestamp, reason = matching[-1]
            if converted is not None:
                consumed.add(converted.event_id)
                merged = replace(
                    merged,
                    role=merged.role or converted.role,
                    operation=merged.operation or converted.operation,
                    stage=merged.stage or converted.stage,
                    section_id=merged.section_id or converted.section_id,
                    batch=merged.batch if merged.batch is not None else converted.batch,
                    segment_ids=merged.segment_ids or converted.segment_ids,
                    attempt=(merged.attempt if merged.attempt is not None
                             else converted.attempt),
                    reason=merged.reason or converted.reason,
                    handoff_from=merged.handoff_from or converted.handoff_from,
                    handoff_to=merged.handoff_to or converted.handoff_to,
                    call_id=merged.call_id or converted.call_id,
                )
            merged = replace(
                merged,
                timestamp=_later_timestamp(merged.timestamp, timestamp),
                reason=merged.reason or reason,
            )
        events.append(merged)
    for event in runtime_role_events:
        if event.event_id not in consumed:
            events.append(event)

    # --- deterministic dedupe and chronological order ----------------------
    unique: List[RoleEvent] = []
    seen: set = set()
    for event in events:
        if event.event_id not in seen:
            seen.add(event.event_id)
            unique.append(event)
    ordered = sorted(
        enumerate(unique),
        key=lambda pair: (
            pair[1].timestamp is None,
            pair[1].timestamp or "",
            pair[0],
        ),
    )
    return tuple(event for _order, event in ordered)


def _human_action_is_human(action: Mapping[str, Any]) -> bool:
    actor = (_first_text(action.get("actor")) or "").casefold()
    actor_type = (_first_text(action.get("actor_type")) or "").casefold()
    if actor_type and actor_type not in {"human", "user"}:
        return False
    if actor in _NON_HUMAN_ACTORS or actor.startswith(
            ("agent:", "model:", "mcp:", "worker:")):
        return False
    name = (_first_text(action.get("action"), action.get("kind")) or "").casefold()
    return name not in _NON_HUMAN_ACTION_NAMES


def _human_action_event(job_id: str, action: Mapping[str, Any],
                        job_root: Optional[Path], state_path: Optional[Path],
                        *, order: int) -> Optional[RoleEvent]:
    if not _human_action_is_human(action):
        return None
    name = _first_text(action.get("action"), action.get("kind")) or "human_action"
    timestamp = _first_text(action.get("timestamp"), action.get("at"))
    finding = _first_text(action.get("finding_id"))
    actor = _first_text(action.get("actor"))
    note = _first_text(action.get("note"))
    artifact = _artifact(
        "state_snapshot", "state.json",
        job_dir=job_root, path=state_path,
        action=name, finding_id=finding, actor=actor)
    return RoleEvent(
        event_id=_event_id(
            "human", job_id, name, finding, timestamp, actor, note),
        job_id=job_id,
        attempt=_attempt(action),
        operation=name,
        role=ROLE_HUMAN,
        stage=_human_stage(name),
        status=STATUS_COMPLETED,
        reason=None,
        artifacts=(artifact,),
        timestamp=timestamp,
        call_id=_first_text(action.get("call_id")),
    )


def _runtime_snapshot_event(job_id: str, runtime: Mapping[str, Any],
                            job_root: Optional[Path]) -> Optional[RoleEvent]:
    if not isinstance(runtime, Mapping):
        return None
    raw_status = str(runtime.get("status") or "").strip()
    if not raw_status:
        return None
    status = "cancelling" if raw_status == "cancel_requested" else raw_status
    if status not in _SNAPSHOT_RUNTIME_STATUSES:
        return None
    role, operation, stage, _ = _structured_context(runtime)
    if status in {"queued", "starting", "resume_requested"}:
        # These transition labels inherit the previous run's operation_id; the
        # operation is not executing yet, so do not attribute the stale workstation.
        role = operation = stage = None
    attempt = _attempt(runtime)
    timestamp = _first_text(
        runtime.get("updated_at"), runtime.get("last_progress_at"),
        runtime.get("operation_started_at"), runtime.get("started_at"))
    reason = None
    if status in (STATUS_FAILED, STATUS_PAUSED, STATUS_CANCELLED,
                  STATUS_INTERRUPTED, STATUS_STALLED, "cancelling"):
        reason = _first_reason(runtime.get("error"), runtime.get("reason"))
    return RoleEvent(
        event_id=_event_id(
            "snapshot", job_id, attempt, status, operation, timestamp or ""),
        job_id=job_id,
        attempt=attempt,
        operation=operation,
        role=role,
        stage=stage,
        section_id=_text(runtime.get("section_id")),
        batch=_integer(runtime.get("batch")),
        segment_ids=_segment_ids(
            runtime.get("segment_ids") or _mapping(runtime.get("stage_progress")).get("segment_ids")),
        status=status,
        reason=reason,
        artifacts=(),
        handoff_from=_first_text(runtime.get("handoff_from")),
        handoff_to=_first_text(runtime.get("handoff_to")),
        timestamp=timestamp,
        call_id=_first_text(runtime.get("call_id")),
    )


def _runtime_event_to_role_event(job_id: str, raw: Mapping[str, Any],
                                 index: int, job_root: Optional[Path]
                                 ) -> Tuple[Optional[RoleEvent], bool]:
    """Convert one lifecycle record; return ``(event, has_structured_fields)``."""
    name = str(raw.get("event") or "").strip()
    status = _LIFECYCLE_EVENT_STATUS.get(name)
    if status is None:
        return None, False
    meta = _mapping(raw.get("metadata"))
    role, operation, stage, _ = _structured_context(raw, metadata=meta)
    attempt = _first_int(meta.get("attempt"), raw.get("attempt"))
    timestamp = _text(raw.get("timestamp") or raw.get("at"))
    reason = _first_reason(meta.get("reason"), meta.get("error"),
                           raw.get("reason"), raw.get("error"))
    batch = _first_int(meta.get("batch"), raw.get("batch"))
    segment_ids = _segment_ids(
        meta.get("segment_ids") or raw.get("segment_ids"))
    section_id = _first_text(meta.get("section_id"), raw.get("section_id"))
    call_id = _first_text(
        meta.get("call_id"), raw.get("call_id"),
        meta.get("logical_request_id"))
    handoff_from = _first_text(
        meta.get("handoff_from"), raw.get("handoff_from"),
        meta.get("from_role"))
    handoff_to = _first_text(
        meta.get("handoff_to"), raw.get("handoff_to"),
        meta.get("to_role"))
    structured = any(value not in (None, "", (), [])
                     for value in (role, operation, stage, reason, batch,
                                   segment_ids, section_id, call_id,
                                   handoff_from, handoff_to, attempt))
    if not structured and name not in _BARE_LIFECYCLE_EVENTS:
        return None, False
    event = RoleEvent(
        event_id=_event_id(
            "runtime-event", job_id, name, timestamp or "", attempt, raw),
        job_id=job_id,
        attempt=attempt,
        operation=operation,
        role=role,
        stage=stage,
        section_id=section_id,
        batch=batch,
        segment_ids=segment_ids,
        status=status,
        reason=reason,
        artifacts=(),
        handoff_from=handoff_from,
        handoff_to=handoff_to,
        timestamp=timestamp,
        call_id=call_id,
    )
    return event, True


def _later_timestamp(left: Optional[str], right: Optional[str]) -> Optional[str]:
    if not left:
        return right
    if not right:
        return left
    try:
        left_dt = datetime.fromisoformat(str(left).replace("Z", "+00:00"))
        right_dt = datetime.fromisoformat(str(right).replace("Z", "+00:00"))
        if left_dt.tzinfo is None:
            left_dt = left_dt.replace(tzinfo=timezone.utc)
        if right_dt.tzinfo is None:
            right_dt = right_dt.replace(tzinfo=timezone.utc)
        return right if right_dt > left_dt else left
    except (TypeError, ValueError):
        return max(str(left), str(right))


def _job_root(job_id: str, output_dir: Optional[Path] = None) -> Path:
    if output_dir is not None:
        return Path(output_dir) / str(job_id)
    import core
    return Path(core.OUTPUT_DIR) / str(job_id)


def _read_json(path: Path, default: Any) -> Any:
    try:
        from folith.storage.atomic_file import read_shared_bytes  # noqa: PLC0415

        value = json.loads(read_shared_bytes(path).decode("utf-8"))
    except (OSError, TypeError, ValueError, UnicodeDecodeError):
        return default
    return value if isinstance(value, type(default)) else default


def _read_jsonl_tail(path: Path, limit: int) -> List[Dict[str, Any]]:
    """Last ``limit`` valid JSON objects, oldest-first; read-only."""
    if limit <= 0:
        return []
    try:
        from folith.storage.atomic_file import shared_binary_reader  # noqa: PLC0415

        with shared_binary_reader(path) as stream:
            stream.seek(0, 2)
            position = stream.tell()
            data = b""
            while position > 0:
                step = min(256 * 1024, position)
                position -= step
                stream.seek(position)
                data = stream.read(step) + data
                if data.count(b"\n") > limit or position == 0:
                    break
    except OSError:
        return []
    lines = data.split(b"\n")
    if position > 0:
        lines = lines[1:]  # leading chunk may be a partial line
    if lines and lines[-1] == b"":
        lines.pop()
    found: List[Dict[str, Any]] = []
    for raw in reversed(lines):
        if not raw.strip():
            continue
        try:
            value = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            continue
        if isinstance(value, dict):
            found.append(value)
            if len(found) >= limit:
                break
    return list(reversed(found))


def load_role_events(job_id: str, *, state: Optional[Mapping[str, Any]] = None,
                     output_dir: Optional[Path] = None,
                     max_journal_records: int = 256,
                     max_runtime_events: int = 400) -> Tuple[RoleEvent, ...]:
    """Read-only loader for one task's role events.

    ``state`` may be supplied by the caller's existing snapshot; otherwise this
    reads ``state.json`` without replaying or rewriting it.  Nothing in this
    path creates, locks or modifies a file.
    """
    root = _job_root(job_id, output_dir)
    if state is None:
        state_data = _read_json(root / "state.json", {})
    else:
        state_data = state if isinstance(state, Mapping) else {}
    runtime_state = _read_json(root / "runtime_state.json", {})
    journal_records = _read_jsonl_tail(
        root / "state_journal.jsonl", max(1, int(max_journal_records)))
    runtime_events = _read_jsonl_tail(
        root / "runtime_events.jsonl", max(1, int(max_runtime_events)))
    return recover_role_events(
        job_id, state=state_data, journal_records=journal_records,
        runtime_state=runtime_state, runtime_events=runtime_events,
        job_dir=root)


def active_roles(runtime: Optional[Mapping[str, Any]],
                 state: Optional[Mapping[str, Any]] = None) -> List[Dict[str, Any]]:
    """Roles actually executing according to the structured runtime snapshot.

    A paused/failed/cancelled/queued state has no active workstation; historical
    events never make a role active.
    """
    core_runtime = _runtime_core(runtime)
    status = str(core_runtime.get("status") or "").strip()
    if status not in _ACTIVE_RUNTIME_STATUSES:
        return []
    role, operation, stage, _ = _structured_context(core_runtime)
    if not role:
        return []
    return [{
        "role": role,
        "stage": stage,
        "operation": operation,
        "status": STATUS_RUNNING,
        "attempt": _attempt(core_runtime),
    }]


def stage_role_summary(events: Iterable[Any], *,
                       runtime: Optional[Mapping[str, Any]] = None,
                       state: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """Project role events onto the four StageBar steps (pure data)."""
    ordered = list(events or ())
    if runtime is not None:
        active = active_roles(runtime, state)
    else:
        last = ordered[-1] if ordered else None
        active = []
        if last is not None and _field(last, "status") == STATUS_RUNNING \
                and _field(last, "role"):
            role = _field(last, "role")
            active = [{
                "role": role,
                "stage": _field(last, "stage") or _STAGE_BY_ROLE.get(role),
                "operation": _field(last, "operation"),
                "status": STATUS_RUNNING,
                "attempt": _field(last, "attempt"),
            }]
    steps: Dict[str, Dict[str, Any]] = {}
    for step in STAGES:
        matching = [
            event for event in ordered
            if (_field(event, "stage") or _STAGE_BY_ROLE.get(_field(event, "role"))) == step
        ]
        latest = matching[-1] if matching else None
        active_for_step = next(
            (item for item in active if item.get("stage") == step), None)
        artifact_event = next(
            (event for event in reversed(matching)
             if tuple(_field(event, "artifacts") or ())),
            None,
        )
        info: Dict[str, Any] = {
            "step": step,
            "event_id": None,
            "role": None,
            "status": None,
            "operation": None,
            "attempt": None,
            "batch": None,
            "section_id": None,
            "segment_ids": [],
            "artifact": None,
            "artifacts": [],
            "handoff_from": None,
            "handoff_to": None,
            "reason": None,
            "timestamp": None,
            "active": False,
        }
        if latest is not None:
            artifacts = [dict(item) for item in (
                _field(latest, "artifacts") or
                (_field(artifact_event, "artifacts") if artifact_event is not None else ())
            )
                         if isinstance(item, Mapping)]
            info.update({
                "event_id": _field(latest, "event_id"),
                "role": _field(latest, "role"),
                "status": _field(latest, "status"),
                "operation": _field(latest, "operation"),
                "attempt": _field(latest, "attempt"),
                "batch": _field(latest, "batch"),
                "section_id": _field(latest, "section_id"),
                "segment_ids": list(_field(latest, "segment_ids") or ()),
                "artifact": dict(artifacts[0]) if artifacts else None,
                "artifacts": artifacts,
                "handoff_from": _field(latest, "handoff_from"),
                "handoff_to": _field(latest, "handoff_to"),
                "reason": _field(latest, "reason"),
                "timestamp": _field(latest, "timestamp"),
            })
        if active_for_step is not None:
            info.update({
                "active": True,
                "role": active_for_step.get("role"),
                "status": STATUS_RUNNING,
                "operation": active_for_step.get("operation"),
            })
            if active_for_step.get("attempt") is not None:
                info["attempt"] = active_for_step.get("attempt")
        steps[step] = info
    return {"active_roles": active, "steps": steps}


def call_counts(events: Iterable[Any]) -> Dict[str, int]:
    """Count linked calls once per unique ``call_id`` (safe on reread)."""
    seen: Dict[str, Optional[str]] = {}
    for event in events or ():
        call_id = _text(_field(event, "call_id"))
        if call_id and call_id not in seen:
            seen[call_id] = _field(event, "role")
    counts: Dict[str, int] = {}
    for role in seen.values():
        key = str(role or "unknown")
        counts[key] = counts.get(key, 0) + 1
    return counts


def _display_clock(value: Any) -> str:
    if not value:
        return "—"
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone().strftime("%H:%M:%S")
    except (TypeError, ValueError):
        return str(value)[:19]


_ROLE_TEXT = {
    ROLE_TRANSLATOR: "翻译",
    ROLE_REPAIRER: "修复",
    ROLE_REVIEWER: "审校",
    ROLE_HUMAN: "人工",
    ROLE_DELIVERER: "交付",
}
_STATUS_TEXT = {
    STATUS_COMPLETED: "已完成",
    STATUS_RUNNING: "运行中",
    STATUS_FAILED: "失败",
    STATUS_PAUSED: "已暂停",
    STATUS_CANCELLED: "已取消",
    STATUS_INTERRUPTED: "已中断",
    STATUS_STALLED: "已停滞",
    STATUS_NEEDS_REVIEW: "待审校",
    STATUS_REJECTED: "已拒绝",
    STATUS_SKIPPED: "已跳过",
    "cancelling": "正在取消",
}


def _clip(value: Any, limit: int = 160) -> str:
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text
    return text[:limit - 1].rstrip() + "…"


def _role_text(role: Optional[str]) -> str:
    if not role:
        return "任务"
    return _ROLE_TEXT.get(role, role)


def role_activity_rows(events: Iterable[Any]) -> List[Dict[str, Any]]:
    """ActivityPanel-compatible rows for recovered role events."""
    rows: List[Dict[str, Any]] = []
    for event in events or ():
        role = _field(event, "role")
        status = str(_field(event, "status") or STATUS_COMPLETED)
        operation = _field(event, "operation")
        batch = _field(event, "batch")
        attempt = _field(event, "attempt")
        segment_ids = list(_field(event, "segment_ids") or ())
        artifacts = [dict(item) for item in (_field(event, "artifacts") or ())
                     if isinstance(item, Mapping)]
        reason = _field(event, "reason")
        handoff_from = _field(event, "handoff_from")
        handoff_to = _field(event, "handoff_to")
        call_id = _field(event, "call_id")
        role_text = _role_text(role)
        status_text = _STATUS_TEXT.get(status, status)
        if status in (STATUS_FAILED, STATUS_INTERRUPTED, STATUS_STALLED):
            label = f"{role_text} · 失败"
        elif status == STATUS_PAUSED:
            label = f"{role_text} · 已暂停"
        elif status in (STATUS_CANCELLED, "cancelling"):
            label = f"{role_text} · {status_text}"
        elif status in (STATUS_NEEDS_REVIEW, STATUS_REJECTED, STATUS_SKIPPED):
            label = f"{role_text} · {status_text}"
        elif role == ROLE_TRANSLATOR and batch is not None:
            label = f"翻译 · 批次 {batch}"
            if segment_ids:
                label += f"（{len(segment_ids)} 段）"
        elif role in (ROLE_REVIEWER, ROLE_REPAIRER) and batch is not None:
            label = f"{role_text} · 批次 {batch}"
        elif role == ROLE_HUMAN and operation:
            label = f"人工 · {operation}"
        elif role == ROLE_DELIVERER:
            ref = (artifacts[0].get("ref") if artifacts else "") or ""
            label = f"交付 · {ref}".strip(" ·")
        elif status == STATUS_RUNNING:
            label = f"{role_text} · 运行中"
            if operation:
                label += f" · {operation}"
        else:
            label = f"{role_text} · {status_text}"
        if reason:
            label += f"：{_clip(reason, 60)}"
        detail_lines: List[str] = []
        if operation:
            detail_lines.append(f"操作：{operation}")
        if attempt is not None:
            detail_lines.append(f"运行尝试：{attempt}")
        if batch is not None:
            detail_lines.append(f"批次：{batch}")
        section_id = _field(event, "section_id")
        if section_id:
            detail_lines.append(f"章节：{section_id}")
        if segment_ids:
            detail_lines.append("段落：" + "、".join(str(item) for item in segment_ids))
        if handoff_from and handoff_to:
            source_text = _ROLE_TEXT.get(handoff_from, handoff_from)
            target_text = _ROLE_TEXT.get(handoff_to, handoff_to)
            detail_lines.append(f"交接：{source_text} → {target_text}")
        elif handoff_from:
            detail_lines.append(
                f"交接：来自 {_ROLE_TEXT.get(handoff_from, handoff_from)}")
        elif handoff_to:
            detail_lines.append(
                f"交接：交给 {_ROLE_TEXT.get(handoff_to, handoff_to)}")
        if reason:
            detail_lines.append(f"原因：{reason}")
        for artifact in artifacts:
            target = artifact.get("path") or artifact.get("ref") or ""
            if target:
                detail_lines.append(f"产物：{target}")
        if call_id:
            detail_lines.append(f"调用：{call_id}")
        rows.append({
            "status": _PANEL_STATUS.get(status, "completed"),
            "role_event": True,
            "label": label,
            "detail": "\n".join(detail_lines),
            "timestamp": _display_clock(_field(event, "timestamp")),
            "event_id": _field(event, "event_id"),
            "role": role,
            "role_status": status,
            "operation": operation,
            "stage": _field(event, "stage"),
            "attempt": attempt,
            "batch": batch,
            "section_id": section_id,
            "segment_ids": segment_ids,
            "artifacts": artifacts,
            "handoff_from": handoff_from,
            "handoff_to": handoff_to,
            "call_id": call_id,
            "reason": reason,
        })
    return rows


def merge_activity_rows(base_rows: Iterable[Mapping[str, Any]],
                        extra_rows: Iterable[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """Merge existing activity rows with role rows, oldest-first."""
    combined: List[Dict[str, Any]] = []
    for order, row in enumerate((*base_rows, *extra_rows)):
        if isinstance(row, Mapping):
            combined.append({"__order": order, **dict(row)})
    combined.sort(key=lambda row: (
        str(row.get("timestamp") or "99:99:99"), int(row.get("__order", 0))))
    return [{key: value for key, value in row.items() if key != "__order"}
            for row in combined]


def activity_signature(job_id: str, *, output_dir: Optional[Path] = None) -> str:
    """Cheap change signature over the read-only role-event inputs."""
    from folith.storage.atomic_file import stat_shared  # noqa: PLC0415

    root = _job_root(job_id, output_dir)
    parts: List[str] = []
    for name in ("runtime_events.jsonl", "state_journal.jsonl",
                 "runtime_state.json", "state.json"):
        try:
            stat = stat_shared(root / name)
        except OSError:
            continue
        if name != "state.json" or parts:
            parts.append(f"{name}:{stat.st_mtime_ns}:{stat.st_size}")
    return "|".join(parts) if parts else "missing"


def _runtime_activity_events(job_root: Path, limit: int) -> List[Dict[str, Any]]:
    raw = _read_jsonl_tail(job_root / "runtime_events.jsonl",
                           max(int(limit or 200) * 4, 400))
    normalized: List[Dict[str, Any]] = []
    try:
        import core
        meta_fn = core._runtime_event_meta
    except Exception:  # noqa: BLE001 - read-only projection; fallback below
        meta_fn = None
    for value in raw:
        if meta_fn is not None:
            visibility, category = meta_fn(
                value.get("event"), value.get("visibility"),
                value.get("category"))
        else:
            visibility = value.get("visibility")
            category = value.get("category")
        if visibility != "user":
            continue
        normalized.append({**value, "visibility": visibility,
                           "category": category})
    return normalized[-limit:] if limit else normalized


def activity_events(job_id: str, limit: int = 200, *,
                    state: Optional[Mapping[str, Any]] = None,
                    output_dir: Optional[Path] = None) -> List[Dict[str, Any]]:
    """Merged runtime activity + role-event rows, oldest-first."""
    from . import runtime_events_view as _events_view
    root = _job_root(job_id, output_dir)
    base = _events_view.activity_rows(
        _runtime_activity_events(root, int(limit or 200)))
    events = load_role_events(job_id, state=state, output_dir=output_dir)
    return merge_activity_rows(base, role_activity_rows(events))
