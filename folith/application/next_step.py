"""One task's next step, shared by the CLI and the Qt surfaces.

The descriptors are deliberately small and language-neutral: ``target`` is a
workspace/CLI page key, while each surface renders its own label.  Keeping the
decision here prevents the task library, workbench, task overview and CLI from
deriving different answers for the same persisted state.
"""
from __future__ import annotations

from typing import Any, Mapping

ACTIVE_STATUSES = frozenset({
    "running", "pausing", "cancelling", "resume_requested", "starting",
    "queued", "waiting", "waiting_external", "waiting_manual", "retrying",
})


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _flag(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() not in {"", "0", "false", "no", "none"}
    return bool(value)


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def translation_complete(state: Mapping[str, Any]) -> bool:
    """Whether every source segment has a non-empty translation."""
    state = _mapping(state)
    pairs = [pair for pair in state.get("pairs") or [] if isinstance(pair, Mapping)]
    total = len(state.get("paras") or []) or len(pairs)
    translated = sum(1 for pair in pairs if _text(pair.get("target")))
    return bool(_flag(state.get("p2_done"))) and total > 0 and translated >= total


def _readiness(state: Mapping[str, Any], review: Any) -> Mapping[str, Any]:
    provided = _mapping(_mapping(review).get("readiness"))
    if provided:
        return provided
    from folith import translation_evidence

    return _mapping(translation_evidence.translation_review_readiness(dict(state)))


def _unresolved_blocking(state: Mapping[str, Any]) -> list[Any]:
    try:
        from folith import delivery

        return list(delivery.unresolved_blocking(dict(state)))
    except Exception:  # noqa: BLE001 - a read model must not fail on malformed state
        return []


def _review_blocking(review: Any, readiness: Mapping[str, Any]) -> int:
    counts = _mapping(_mapping(review).get("queue_counts"))
    try:
        return max(0, int(counts.get("blocking") or 0),
                   len(readiness.get("blocking_finding_ids") or []))
    except (TypeError, ValueError):
        return 0


_VERSION_SAMPLE_FIELDS = (
    "finding_id", "id", "type", "severity", "resolved", "status",
    "segment_index", "segment_id", "superseded_by_review_event_id",
    "excluded", "source", "target",
)


def _version_sample(item: Any) -> tuple:
    if not isinstance(item, Mapping):
        return (type(item).__name__,)
    return tuple(
        "" if item.get(name) is None else str(item.get(name))
        for name in _VERSION_SAMPLE_FIELDS
    )


def blocking_state_version(state: Any) -> tuple:
    """Cheap O(1) version marker for the inputs ``unresolved_blocking`` reads.

    Uses the persisted revision, list lengths and the first/last records of
    ``pairs``/``findings`` instead of rescanning the whole document.  Any
    mutation of the lists (append/remove/reorder/replace an edge record), a
    save revision bump or a ``p2_done`` change invalidates the marker.
    """
    state = _mapping(state)
    findings = state.get("findings")
    pairs = state.get("pairs")
    findings_list = findings if isinstance(findings, (list, tuple)) else ()
    pairs_list = pairs if isinstance(pairs, (list, tuple)) else ()
    return (
        state.get("snapshot_revision"),
        bool(state.get("p2_done")),
        len(findings_list),
        len(pairs_list),
        _version_sample(findings_list[0]) if findings_list else None,
        _version_sample(findings_list[-1]) if findings_list else None,
        _version_sample(pairs_list[0]) if pairs_list else None,
        _version_sample(pairs_list[-1]) if pairs_list else None,
    )


def next_step(state: Any, *, review: Any = None, delivery: Any = None,
              facts: Any = None, runtime_status: str = "") -> dict:
    """Return the canonical target for a persisted task.

    Review readiness and unresolved blockers come before delivery readiness:
    a finished run is not a finished task, and an old-style blocking finding
    still needs review even when independent review is not enabled.
    """
    state = _mapping(state)
    facts = _mapping(facts)
    delivery = _mapping(delivery)
    status = _text(runtime_status) or _text(facts.get("runtime_status"))
    if status in ACTIVE_STATUSES:
        return {"kind": "workbench", "target": "workbench", "reason": "active"}
    if not translation_complete(state):
        return {"kind": "translate", "target": "translation",
                "reason": "translation_incomplete"}
    readiness = _readiness(state, review)
    review_required = bool(readiness.get("required"))
    if review_required and not bool(readiness.get("ready")):
        return {"kind": "review", "target": "review", "reason": "review_pending"}
    provided = facts.get("blocking_count")
    provided_valid = (
        isinstance(provided, (int, float)) and not isinstance(provided, bool))
    facts_blocking = max(0, int(provided)) if provided_valid else 0
    provided_version = facts.get("blocking_state_version")
    if (provided_valid and provided_version is not None
            and provided_version == blocking_state_version(state)):
        state_blocking = 0
    else:
        state_blocking = len(_unresolved_blocking(state))
    blocking = max(
        _review_blocking(review, readiness),
        state_blocking,
        int(delivery.get("blocking_count") or 0),
        facts_blocking,
    )
    if blocking > 0:
        return {"kind": "review", "target": "review", "reason": "blocking"}
    if (delivery.get("review_gate_required")
            and not delivery.get("review_gate_ready")):
        return {"kind": "review", "target": "review",
                "reason": "review_gate"}
    return {"kind": "deliver", "target": "delivery", "reason": "delivery"}


def next_step_for_row(row: Any) -> dict:
    """The same decision from a lightweight job-library row (summary only)."""
    label = _text(getattr(row, "status_label", ""))
    runtime = _text(getattr(row, "runtime_status", ""))
    if runtime in ACTIVE_STATUSES:
        return {"kind": "workbench", "target": "workbench", "reason": "active"}
    if "待审校" in label or "待学术复核" in label or "暂不满足交付条件" in label:
        return {"kind": "review", "target": "review",
                "reason": "review_pending"}
    if any(part in label for part in (
            "可以冻结交付", "已冻结交付", "工作版本已偏离冻结交付")):
        return {"kind": "deliver", "target": "delivery", "reason": "delivery"}
    return {"kind": "workbench", "target": "workbench", "reason": "workbench"}
