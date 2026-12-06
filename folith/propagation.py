"""Read-only identical-source propagation preview for #151 (C3).

PR #784 is scoped to the read-only preview and protection contract:
- classifies identical-source segments into replaceable / already_correct /
  protected / excluded without mutating state or candidates;
- excludes segments without a stable ``segment_uid`` and reports ``no_uid``;
- provides ``fresh_rows`` and locked state+draft reading for eligibility checks.

Background batch adoption lives in a separate follow-up transaction PR.
"""
from __future__ import annotations

from contextlib import nullcontext
from typing import Any, Dict, List, Mapping, Sequence

from . import translation_candidates as _cand

__all__ = [
    "preview_source_propagation", "preview_job_source_propagation", "fresh_rows",
    "REPLACEABLE_ROW", "ALREADY_CORRECT", "PROTECTED", "EXCLUDED",
]

REPLACEABLE_ROW = "replaceable"
ALREADY_CORRECT = "already_correct"
PROTECTED = "protected"
EXCLUDED = "excluded"


def _clean(text: Any) -> str:
    return str(text or "").strip()


def _protection(pair: Mapping[str, Any]) -> List[str]:
    marks = list(_cand.locked_protection(pair))
    if pair.get("reviewed") or str(pair.get("review_status") or "") == "reviewed":
        marks.append("reviewed")
    if pair.get("readonly"):
        marks.append("readonly")
    if pair.get("locked"):
        marks.append("locked")
    return marks


def preview_source_propagation(
    source_text: str,
    target_text: str,
    pairs: Sequence[Mapping[str, Any]],
    *,
    current_index: int | None = None,
    exclusions: Sequence[int] = (),
    draft_indexes: Sequence[int] = (),
) -> Dict[str, Any]:
    """Classify identical-source segments without mutating anything."""
    source = _clean(source_text)
    target = str(target_text or "")
    excluded = set(exclusions or ())
    drafts = set(draft_indexes or ())
    result: Dict[str, Any] = {
        "source": source, "target": target, "current_index": current_index,
        "rows": [], "protected": [], "already_correct": [], "excluded": [],
        "excluded_reasons": {}, "source_occurrences": 0, "reason": "",
    }
    if not source:
        result["reason"] = "no_source"
        return result
    if not target.strip():
        result["reason"] = "no_target"
        return result

    for index, pair in enumerate(pairs or []):
        if not isinstance(pair, Mapping) or _clean(pair.get("source")) != source:
            continue
        result["source_occurrences"] += 1
        if current_index is not None and index == current_index:
            continue
        if pair.get("excluded") or index in excluded:
            result["excluded"].append(index)
            continue
        if not str(pair.get(_cand.SEGMENT_UID_FIELD) or ""):
            # Old tasks without a stable identity cannot be scoped safely by UID.
            # List them as excluded (with a reason) in the preview so the
            # disclosed count matches what the write path will actually allow.
            result["excluded"].append(index)
            result["excluded_reasons"][index] = "no_uid"
            continue
        protection = _protection(pair)
        if index in drafts:
            protection = [*protection, "draft"]
        if protection:
            result["protected"].append(
                {"segment_index": index, "protection": protection})
            continue
        if _clean(pair.get("target")) == _clean(target):
            result["already_correct"].append(index)
            continue
        result["rows"].append({
            "segment_index": index,
            "segment_uid": str(pair.get(_cand.SEGMENT_UID_FIELD) or ""),
            "source": pair.get("source") or "",
            "before": str(pair.get("target") or ""),
            "after": target,
            "excluded": False,
        })

    result["rows"].sort(key=lambda row: row["segment_index"])
    result["protected"].sort(key=lambda item: item["segment_index"])
    result["already_correct"].sort()
    result["excluded"].sort()
    return result


def fresh_rows(
    job_id: str,
    state: Mapping[str, Any],
    source: str,
    target: str,
    *,
    current_index: int | None = None,
    confirmed_uids: Sequence[str] | None = None,
    load_drafts_fn=None,
) -> List[Dict[str, Any]]:
    """Recheck the authoritative state and drafts under the caller's read/lock boundary.

    Only confirmed stable UIDs that are still eligible are returned. A segment
    that has a draft, is locked / human-edited / accepted / reviewed /
    read-only / excluded is skipped.
    """
    from folith.qt import adapter

    load_drafts = load_drafts_fn or adapter.core.load_translation_drafts
    drafts = load_drafts(job_id) or {}
    pairs = state.get("pairs") or []
    wanted = set(str(uid) for uid in confirmed_uids) if confirmed_uids is not None else None
    clean_source = _clean(source)
    clean_target = _clean(target)
    rows: List[Dict[str, Any]] = []
    for index, pair in enumerate(pairs):
        if not isinstance(pair, Mapping):
            continue
        if current_index is not None and index == current_index:
            continue
        uid = str(pair.get(_cand.SEGMENT_UID_FIELD) or "")
        if wanted is not None and uid not in wanted:
            continue
        if not uid or _clean(pair.get("source")) != clean_source:
            continue
        if uid in drafts or str(index) in drafts:
            continue
        if pair.get("excluded") or _protection(pair):
            continue
        if _clean(pair.get("target")) == clean_target:
            continue
        rows.append({
            "segment_index": index,
            "segment_uid": uid,
            "source": str(pair.get("source") or ""),
            "before": str(pair.get("target") or ""),
            "after": target,
            "excluded": False,
        })
    return rows


def preview_job_source_propagation(
    job_id: str,
    source_text: str,
    target_text: str,
    *,
    current_index: int | None = None,
    exclusions: Sequence[int] = (),
    load_state_fn=None,
    load_drafts_fn=None,
) -> Dict[str, Any]:
    """Read authoritative state and drafts under the state lock and build a preview."""
    from folith.engine.locks import job_state_mutation_lock
    from folith.qt import adapter

    load_state = load_state_fn or (lambda jid: adapter.core.load_job_state(jid) or {})
    load_drafts = load_drafts_fn or adapter.core.load_translation_drafts
    lock_ctx = job_state_mutation_lock(job_id) if load_state_fn is None else nullcontext()
    with lock_ctx:
        state = load_state(job_id) or {}
        drafts = load_drafts(job_id) or {}
    pairs = state.get("pairs") or []
    draft_indexes = [
        i for i, pair in enumerate(pairs)
        if isinstance(pair, Mapping)
        and (str(pair.get(_cand.SEGMENT_UID_FIELD) or "") in drafts
             or str(i) in drafts)
    ]
    return preview_source_propagation(
        source_text, target_text, pairs,
        current_index=current_index, exclusions=exclusions,
        draft_indexes=draft_indexes,
    )
