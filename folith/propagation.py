"""Identical-source propagation for #151 (C3), built on candidate transactions.

The operation is deliberately *not* a second text writer: it computes a preview,
stages the confirmed, still-eligible segments as ordinary candidates, and adopts
those candidates through the same core transaction as every other suggestion.
A batch cannot be undone as a whole; each target keeps the normal single-segment
restore semantics. Zero model calls.

``apply_source_propagation_exclusive`` owns the task's execution lock (the same
``.worker.lock`` the pipeline worker uses) for the whole check → stage → adopt
window, so a background run cannot start in the middle and leave side effects
behind.
"""
from __future__ import annotations

from contextlib import nullcontext
from typing import Any, Dict, List, Mapping, Sequence

from . import translation_candidates as _cand

__all__ = [
    "preview_source_propagation", "stage_source_propagation",
    "apply_source_propagation", "apply_source_propagation_exclusive",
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
            # confirmed count matches what the write path will actually do.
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
    """Recheck the authoritative state and drafts at the write point.

    Only confirmed stable UIDs that are still eligible are returned. A segment
    that gained a draft, was locked / human-edited / accepted / reviewed / made
    read-only / excluded after confirmation is skipped *before* staging, so no
    candidate is created for it and its existing candidates stay untouched.
    """
    from folith.qt import adapter

    load_drafts = load_drafts_fn or adapter.core.load_translation_drafts
    drafts = load_drafts(job_id) or {}
    pairs = state.get("pairs") or []
    wanted = set(str(uid) for uid in confirmed_uids) if confirmed_uids is not None else None
    rows: List[Dict[str, Any]] = []
    for index, pair in enumerate(pairs):
        if not isinstance(pair, Mapping):
            continue
        if current_index is not None and index == current_index:
            continue
        uid = str(pair.get(_cand.SEGMENT_UID_FIELD) or "")
        if wanted is not None and uid not in wanted:
            continue
        if not uid or _clean(pair.get("source")) != source:
            continue
        if uid in drafts or str(index) in drafts:
            continue
        if pair.get("excluded") or _protection(pair):
            continue
        if _clean(pair.get("target")) == _clean(target):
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


def stage_source_propagation(
    job_id: str, source_text: str, target_text: str, *,
    current_index: int | None = None,
    exclusions: Sequence[int] = (),
    indexes: Sequence[int] | None = None,
    confirmed_uids: Sequence[str] | None = None,
    load_state_fn=None,
    load_drafts_fn=None,
    commit_candidates_fn=None,
) -> Dict[str, Any]:
    """Stage only confirmed rows that are still eligible; the text is unchanged."""
    from folith.qt import adapter

    load_state = load_state_fn or adapter.load_state
    commit = commit_candidates_fn or adapter.core.commit_candidates
    state = load_state(job_id)
    pairs = state.get("pairs") or []
    preview = preview_source_propagation(
        source_text, target_text, pairs,
        current_index=current_index, exclusions=exclusions)
    rows = fresh_rows(
        job_id, state, _clean(source_text), str(target_text or ""),
        current_index=current_index, confirmed_uids=confirmed_uids,
        load_drafts_fn=load_drafts_fn)
    wanted = set(indexes) if indexes is not None else None
    drafts = []
    for row in rows:
        index = row["segment_index"]
        if wanted is not None and index not in wanted:
            continue
        pair = pairs[index]
        drafts.append({
            "segment_index": index,
            "segment_uid": row["segment_uid"],
            "source": str(pair.get("source") or ""),
            "candidate_target": str(target_text or ""),
            "origin": "propagation",
            "instruction": (f"传播自第 {current_index + 1} 段"
                            if current_index is not None else "重复段传播"),
            "baseline": _cand.pair_signature(pair),
            "usage": {"unknown": True},
        })
    if not drafts:
        return {"created": [], "rejected": [], "selected": 0, "preview": preview}
    committed = commit(job_id, drafts, actor="user")
    return {
        "created": list(committed.get("created") or []),
        "rejected": list(committed.get("rejected") or []),
        "selected": len(drafts),
        "preview": preview,
    }


def apply_source_propagation(
    job_id: str, source_text: str, target_text: str, *,
    current_index: int | None = None,
    exclusions: Sequence[int] = (),
    indexes: Sequence[int] | None = None,
    confirmed_uids: Sequence[str] | None = None,
    allow_protected: bool = False,
    load_state_fn=None,
    load_drafts_fn=None,
    commit_candidates_fn=None,
    adopt_candidates_fn=None,
    after_stage_fn=None,
) -> Dict[str, Any]:
    """Stage then adopt the confirmed candidates in the core transaction.

    There is deliberately no batch undo record: a propagation touches many
    segments and the existing single-segment restore is the only supported way
    back. Callers must hold the task's execution lock (see
    :func:`apply_source_propagation_exclusive`).
    """
    from folith.qt import adapter

    adopt = adopt_candidates_fn or adapter.core.adopt_translation_candidates
    staged = stage_source_propagation(
        job_id, source_text, target_text,
        current_index=current_index, exclusions=exclusions, indexes=indexes,
        confirmed_uids=confirmed_uids,
        load_state_fn=load_state_fn, load_drafts_fn=load_drafts_fn,
        commit_candidates_fn=commit_candidates_fn)
    if after_stage_fn is not None:
        after_stage_fn(staged)
    ids = [str(item.get("candidate_id") or "") for item in staged["created"]]
    ids = [candidate_id for candidate_id in ids if candidate_id]
    if not ids:
        return {"staged": 0, "changed": 0, "committed": [], "skipped": [],
                "rejected": staged["rejected"], "preview": staged["preview"]}

    # Hold the task's state mutation lock across the final draft re-read,
    # superseded candidate release, and adoption so concurrent draft writes
    # (which acquire the same lock in save_translation_drafts) cannot slip
    # between the draft check and the state commit.
    from folith.engine.locks import job_state_mutation_lock
    from folith.qt import adapter as _adapter

    load_drafts = load_drafts_fn or _adapter.core.load_translation_drafts
    lock_ctx = job_state_mutation_lock(job_id) if adopt_candidates_fn is None else nullcontext()
    with lock_ctx:
        drafts = load_drafts(job_id) or {}
        created = {str(item.get("candidate_id") or ""): item
                   for item in staged["created"]}
        skipped: List[dict] = []
        keep = []
        for candidate_id in ids:
            item = created.get(candidate_id) or {}
            uid = str(item.get("segment_uid") or "")
            raw_index = item.get("segment_index")
            index = int(raw_index) if raw_index is not None else -1
            if uid in drafts or str(index) in drafts:
                skipped.append({"segment_index": index, "segment_uid": uid,
                                "reason": "draft_added"})
                keep.append(candidate_id)
        if skipped:
            _release_superseded(job_id, keep, skipped, staged["created"])
            ids = [candidate_id for candidate_id in ids if candidate_id not in keep]
        if not ids:
            return {"staged": len(staged["created"]), "changed": 0, "committed": [],
                    "skipped": skipped, "rejected": staged["rejected"],
                    "preview": staged["preview"]}
        adopted = adopt(job_id, ids, allow_protected=allow_protected)
    return {
        "staged": len(staged["created"]),
        "changed": int(adopted.get("changed") or 0),
        "committed": list(adopted.get("committed") or []),
        "skipped": [*skipped, *(adopted.get("skipped") or [])],
        "rejected": staged["rejected"],
        "preview": staged["preview"],
    }


def _release_superseded(job_id: str, staged_ids: Sequence[str],
                        skipped: Sequence[Mapping[str, Any]],
                        created: Sequence[Mapping[str, Any]]) -> None:
    """Close staged candidates for skipped rows and revive their predecessors."""
    import core

    staged_set = set(str(candidate_id) for candidate_id in staged_ids)
    uids = set(str(row.get("segment_uid") or "") for row in skipped)

    def apply(state):
        records = state.get(_cand.CANDIDATES_KEY) or []
        for record in records:
            if not isinstance(record, dict):
                continue
            candidate_id = str(record.get("candidate_id") or "")
            uid = str(record.get("segment_uid") or "")
            if uid not in uids:
                continue
            if candidate_id in staged_set:
                record["status"] = _cand.STATUS_DISCARDED
                record["resolved_at"] = _cand.now_iso()
                record["note"] = "确认后目标出现草稿，跳过传播"
            elif str(record.get("status") or "") == _cand.STATUS_STALE \
                    and "同一段新生成了候选" in str(record.get("note") or ""):
                record["status"] = _cand.STATUS_PENDING
                record.pop("resolved_at", None)
                record.pop("note", None)
        return state

    core.mutate_job_state(job_id, apply)


def apply_source_propagation_exclusive(
        job_id: str, *args: Any, **kwargs: Any) -> Dict[str, Any]:
    """Own the task execution lock across the whole check → stage → adopt.

    Uses the same ``.worker.lock`` as the pipeline worker. If the worker (or a
    direct stage call) already owns it, the decorator raises ``RuntimeError``
    before any state read or file side effect, and the UI reports "任务忙".
    """
    from .engine.locks import _exclusive_job_execution

    @_exclusive_job_execution(0)
    def _guarded(job_id: str) -> Dict[str, Any]:
        return apply_source_propagation(job_id, *args, **kwargs)

    return _guarded(job_id)
