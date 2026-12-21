"""Guarded automatic-rewrite wiring for deterministic QA triage (#944).

The pure protection / one-time rewrite primitives live in
``folith.book_bible_guard``.  This module is the narrow bridge that makes the
deterministic auto-resolution transaction use them:

* every finding may claim at most one automatic rewrite (an existing candidate
  or triage record also counts, so no new persisted field is needed);
* findings on the same segment and translation baseline are aggregated into one
  group and every finding ID in the group is carried by the candidate;
* an uncommitted candidate is routed to the human queue.

The existing QA triage switch (``finding_triage.enabled``) is the feature
switch.  It defaults off; callers in ``triage_resolution`` return before this
module is consulted when it is off, so the switch-off behaviour and persisted
bytes remain identical to main.
"""
from __future__ import annotations

from typing import Any, Callable, Mapping, Sequence

from folith import book_bible_guard as _guard
from folith import delivery as _delivery
from folith import finding_triage as _triage

__all__ = [
    "actor_forbidden",
    "canonical_findings",
    "enabled",
    "finding_key",
    "plan_stage_group",
    "route_candidate",
    "routed_fields",
]


def enabled(state: Mapping[str, Any] | None = None) -> bool:
    """Feature switch: reuse the existing per-task QA triage switch."""
    return _triage.enabled(state)


def finding_key(finding: Mapping[str, Any]) -> str:
    """Stable triage key for a finding, matching ``triage_resolution``."""
    finding = finding or {}
    explicit = str(finding.get("finding_id") or "").strip()
    if explicit:
        return explicit
    return str(_delivery.finding_id(dict(finding)))


def actor_forbidden(actor: Any, actor_type: Any = "") -> bool:
    """Whether a model actor may not drive this automatic rewrite path."""
    text = str(actor or "").strip()
    if _guard.is_model_actor(text, actor_type):
        return True
    if text.casefold().startswith("agent:") \
            and _guard.is_model_actor(text[6:], actor_type):
        return True
    return False


def _segment_index(finding: Mapping[str, Any]) -> int | None:
    value = finding.get("segment_index", finding.get("segment_id"))
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def _pair_for(state: Mapping[str, Any],
              finding: Mapping[str, Any]) -> Mapping[str, Any]:
    index = _segment_index(finding)
    pairs = state.get("pairs") or []
    if isinstance(index, int) and 0 <= index < len(pairs) \
            and isinstance(pairs[index], Mapping):
        return pairs[index]
    return {}


def _canonical(state: Mapping[str, Any], finding: Mapping[str, Any],
               key: str) -> dict[str, Any]:
    item = dict(finding)
    item["finding_id"] = key
    index = _segment_index(finding)
    if index is not None:
        item["segment_index"] = index
    pair = _pair_for(state, finding)
    uid = str(finding.get("segment_uid")
              or pair.get("segment_uid") or "").strip()
    if uid:
        item["segment_uid"] = uid
    else:
        item.pop("segment_uid", None)
    return item


def _identity(item: Mapping[str, Any]) -> tuple[Any, Any]:
    uid = item.get("segment_uid")
    if uid is None:
        uid = item.get("uid")
    if uid is None:
        uid = item.get("segment_id")
    index = item.get("segment_index")
    if index is None:
        index = item.get("index")
    return uid, index


def _segment_key(item: Mapping[str, Any]) -> tuple[str, Any]:
    uid, index = _identity(item)
    if uid is not None:
        return ("uid", str(uid))
    return ("index", index)


def _is_closed(finding: Mapping[str, Any]) -> bool:
    return finding.get("resolved") is True or str(
        finding.get("status") or "").strip().casefold() in {
            "resolved", "dismissed"}


def canonical_findings(state: Mapping[str, Any], *,
                       key_of: Callable[[Mapping[str, Any]], str] = finding_key,
                       include_closed: bool = False) -> list[dict[str, Any]]:
    """Keyed copies of the task findings, with segment identity filled in."""
    result: list[dict[str, Any]] = []
    for raw in state.get("findings") or []:
        if not isinstance(raw, Mapping):
            continue
        key = str(key_of(raw) or "").strip()
        if not key:
            continue
        if not include_closed and _is_closed(raw):
            continue
        result.append(_canonical(state, raw, key))
    return result


def plan_stage_group(
    state: Mapping[str, Any],
    finding_id: Any,
    *,
    key_of: Callable[[Mapping[str, Any]], str] = finding_key,
) -> dict[str, Any]:
    """Plan and claim one guarded auto-rewrite group for ``finding_id``.

    Read-only: it returns the group that may be staged and never writes state.
    The caller persists the claim by attaching the group's finding IDs to the
    staged candidate record (existing field) and writing its triage record.
    """
    key = str(finding_id or "").strip()
    empty: dict[str, Any] = {
        "allowed": False,
        "reason": "finding_missing",
        "detail": "",
        "protection": [],
        "finding_ids": [],
        "skipped_finding_ids": [],
        "issues": [],
    }
    if not key:
        return empty
    if _guard.already_auto_rewritten(key, state=state):
        return {**empty, "reason": "already_rewritten",
                "detail": "该问题已参与过一次自动改写",
                "finding_ids": [key]}

    items: list[dict[str, Any]] = []
    target_segment: tuple[str, Any] | None = None
    for raw in state.get("findings") or []:
        if not isinstance(raw, Mapping):
            continue
        item_key = str(key_of(raw) or "").strip()
        if not item_key:
            continue
        if _is_closed(raw) and item_key != key:
            continue
        item = _canonical(state, raw, item_key)
        if item_key == key:
            target_segment = _segment_key(item)
        items.append(item)
    if not any(str(item.get("finding_id") or "") == key for item in items):
        return {**empty, "finding_ids": [key]}
    if target_segment is not None:
        items = [item for item in items
                 if _segment_key(item) == target_segment]

    ledger = _guard.RewriteLedger()
    plans = _guard.plan_auto_rewrites(items, state=state, ledger=ledger)
    plan = next((
        item for item in plans
        if key in [str(value) for value in item.get("finding_ids") or ()]
        or any(str(_guard.issue_id_of(issue)) == key
               for issue in item.get("issues") or ())
    ), None)
    if plan is None:
        return {**empty, "finding_ids": [key]}
    group_ids = [str(value) for value in plan.get("finding_ids") or ()
                 if str(value)]
    if not plan.get("allowed") or str(plan.get("status") or "") != "planned":
        return {
            "allowed": False,
            "reason": str(plan.get("reason") or "rejected"),
            "detail": str(plan.get("detail") or ""),
            "protection": list(plan.get("protection") or ()),
            "finding_ids": group_ids or [key],
            "skipped_finding_ids": [
                str(value) for value in plan.get("skipped_finding_ids") or ()
                if str(value)],
            "issues": list(plan.get("issues") or ()),
        }

    claims = _guard.RewriteLedger()
    claimed = [issue_id for issue_id in group_ids
               if _guard.claim_auto_rewrite(
                   issue_id, ledger=claims, state=state)]
    if key not in claimed:
        return {**empty, "reason": "already_rewritten",
                "detail": "该问题已参与过一次自动改写",
                "finding_ids": claimed or [key],
                "skipped_finding_ids": [
                    str(value) for value in
                    plan.get("skipped_finding_ids") or () if str(value)]}
    return {
        "allowed": True,
        "reason": "",
        "detail": "",
        "protection": [],
        "finding_ids": claimed,
        "skipped_finding_ids": [
            str(value) for value in plan.get("skipped_finding_ids") or ()
            if str(value)],
        "issues": list(plan.get("issues") or ()),
        "tier": str(plan.get("tier") or ""),
    }


def route_candidate(committed: Any, *, finding_ids: Sequence[str] = (),
                    segment_uid: str = "", candidate_id: str = "",
                    reason: str = "") -> dict[str, Any]:
    """Route a candidate result via the guard's disposition helpers."""
    disposition = _guard.candidate_disposition(
        bool(committed), finding_ids=finding_ids, segment_uid=segment_uid,
        candidate_id=candidate_id, reason=reason)
    if not committed:
        disposition = _guard.manual_queue_entry(
            disposition, finding_ids=finding_ids, segment_uid=segment_uid,
            candidate_id=candidate_id, reason=reason)
    return disposition


def routed_fields(committed: Any, *, finding_ids: Sequence[str] = (),
                  segment_uid: str = "", candidate_id: str = "",
                  reason: str = "") -> dict[str, Any]:
    """Flattened routing fields for a transaction result (not persisted)."""
    disposition = route_candidate(
        committed, finding_ids=finding_ids, segment_uid=segment_uid,
        candidate_id=candidate_id, reason=reason)
    return {
        "queue": disposition["queue"],
        "committed": disposition["committed"],
        "manual_queue": disposition["manual_queue"],
        "requires_human": disposition["requires_human"],
        "finding_ids": list(disposition["finding_ids"]),
        "disposition": disposition,
    }
