"""Repeated-source propagation for #151 (C3), built on the candidate transactions.

The operation is deliberately *not* a second text writer: it computes a preview,
stages the replaceable segments as ordinary candidates, and adopts those
candidates through the same core transaction as every other suggestion. Protected
(human-edited / accepted / reviewed), excluded and imported read-only segments are
listed but never staged. Zero model calls.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, Sequence

from . import translation_candidates as _cand

__all__ = [
    "preview_source_propagation", "stage_source_propagation",
    "apply_source_propagation", "REPLACEABLE_ROW", "ALREADY_CORRECT",
    "PROTECTED", "EXCLUDED",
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
    """Classify identical-source segments without mutating anything.

    ``draft_indexes`` are target segments with an uncommitted human draft; they
    are protected rather than replaceable so propagation cannot invalidate the
    draft's baseline.
    """
    source = _clean(source_text)
    target = str(target_text or "")
    excluded = set(exclusions or ())
    drafts = set(draft_indexes or ())
    result: Dict[str, Any] = {
        "source": source, "target": target, "current_index": current_index,
        "rows": [], "protected": [], "already_correct": [], "excluded": [],
        "source_occurrences": 0, "reason": "",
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


def stage_source_propagation(
    job_id: str, source_text: str, target_text: str, *,
    current_index: int | None = None,
    exclusions: Sequence[int] = (),
    indexes: Sequence[int] | None = None,
    draft_indexes: Sequence[int] = (),
    load_state_fn=None,
    commit_candidates_fn=None,
) -> Dict[str, Any]:
    """Stage the replaceable rows as candidates; the working text is unchanged."""
    from folith.qt import adapter

    load_state = load_state_fn or adapter.load_state
    commit = commit_candidates_fn or adapter.core.commit_candidates
    state = load_state(job_id)
    drafts = adapter.core.load_translation_drafts(job_id) or {}
    pairs = state.get("pairs") or []
    preview = preview_source_propagation(
        source_text, target_text, pairs,
        current_index=current_index, exclusions=exclusions,
        draft_indexes=draft_indexes)
    wanted = set(indexes) if indexes is not None else None
    drafts = []
    for row in preview["rows"]:
        index = row["segment_index"]
        if wanted is not None and index not in wanted:
            continue
        pair = pairs[index]
        if pair.get("excluded") or _protection(pair):
            continue
        uid = str(pair.get(_cand.SEGMENT_UID_FIELD) or "")
        if uid in drafts or str(index) in drafts:
            continue
        drafts.append({
            "segment_index": index,
            "segment_uid": str(pair.get(_cand.SEGMENT_UID_FIELD) or ""),
            "source": str(pair.get("source") or ""),
            "candidate_target": target_text,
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
    draft_indexes: Sequence[int] = (),
    allow_protected: bool = False,
    load_state_fn=None,
    commit_candidates_fn=None,
    adopt_candidates_fn=None,
) -> Dict[str, Any]:
    """Stage then adopt the propagation candidates in the core transaction.

    The undo record is attached by ``commit_hook`` inside the *same* serialized
    adoption mutation, immediately before its one snapshot write.  A worker
    starting between adoption and bookkeeping therefore cannot leave adopted
    text without a matching undo record.
    """
    from folith.qt import adapter

    adopt = adopt_candidates_fn or adapter.core.adopt_translation_candidates
    staged = stage_source_propagation(
        job_id, source_text, target_text,
        current_index=current_index, exclusions=exclusions, indexes=indexes,
        draft_indexes=draft_indexes,
        load_state_fn=load_state_fn, commit_candidates_fn=commit_candidates_fn)
    ids = [str(item.get("candidate_id") or "") for item in staged["created"]]
    ids = [candidate_id for candidate_id in ids if candidate_id]
    if not ids:
        return {"staged": 0, "changed": 0, "committed": [], "skipped": [],
                "rejected": staged["rejected"], "preview": staged["preview"],
                "transaction_id": ""}

    transaction_id = f"propagation-{uuid.uuid4().hex}"
    state_box = {"recorded": False}

    def record(state, results, before):
        rows = []
        for result in results:
            if not (result.get("committed") and result.get("changed_text")):
                continue
            candidate_id = str(result.get("candidate_id") or "")
            info = before.get(candidate_id)
            if not isinstance(info, Mapping):
                continue
            pair = None
            pairs = state.get("pairs") or []
            index = info.get("segment_index")
            if isinstance(index, int) and 0 <= index < len(pairs):
                pair = pairs[index]
            if not isinstance(pair, Mapping):
                continue
            rows.append({
                "candidate_id": candidate_id,
                **{key: info.get(key) for key in (
                    "segment_index", "segment_uid", "target", "reviewed",
                    "review_status", "target_provenance", "from_tm",
                    "human_edited")},
                "after_target": str(pair.get("target") or ""),
            })
        if not rows:
            return
        batches = state.setdefault(UNDO_KEY, {})
        batches[transaction_id] = {
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "rows": rows,
        }
        for stale in sorted(batches)[:-8]:
            batches.pop(stale, None)
        state_box["recorded"] = True

    adopted = adopt(job_id, ids, allow_protected=allow_protected,
                    commit_hook=record)
    return {
        "staged": len(ids),
        "changed": int(adopted.get("changed") or 0),
        "committed": list(adopted.get("committed") or []),
        "skipped": list(adopted.get("skipped") or []),
        "rejected": staged["rejected"],
        "preview": staged["preview"],
        "transaction_id": transaction_id if state_box["recorded"] else "",
    }


#: Job-state key holding propagation batches for the "undo last propagation" action.
UNDO_KEY = "propagation_batches"


def undo_source_propagation(job_id: str, transaction_id: str) -> Dict[str, Any]:
    """Restore only the segments this batch actually adopted.

    A row is skipped when the current target no longer carries this batch's
    ``adopted_candidate_id`` (a later human edit or another write owns it), or
    when the segment has since been reviewed.  Restores go through
    ``core.restore_translation_edit`` so the version and downstream invalidation
    follow the normal translation-change path.
    """
    import core

    target = str(transaction_id or "")
    if not target:
        return {"restored": 0, "skipped": []}
    state = core.load_job_state(job_id) or {}
    record = (state.get(UNDO_KEY) or {}).get(target)
    if not isinstance(record, dict):
        return {"restored": 0, "skipped": []}
    pairs = state.get("pairs") or []
    indexes: list[int] = []
    skipped: list[dict] = []
    for row in record.get("rows") or []:
        index = int(row.get("segment_index") or -1)
        pair = pairs[index] if 0 <= index < len(pairs) else None
        if not isinstance(pair, Mapping):
            skipped.append({"segment_index": index, "reason": "missing"})
            continue
        if pair.get("human_edited") or pair.get("reviewed"):
            skipped.append({"segment_index": index, "reason": "edited"})
            continue
        if str(pair.get("adopted_candidate_id") or "") != str(row.get("candidate_id") or ""):
            skipped.append({"segment_index": index, "reason": "replaced"})
            continue
        if str(pair.get("target") or "") != str(row.get("after_target") or ""):
            skipped.append({"segment_index": index, "reason": "edited"})
            continue
        indexes.append(index)
    for index in indexes:
        core.restore_translation_edit(job_id, index)

    def clear(value):
        value.get(UNDO_KEY, {}).pop(target, None)
        return value

    core.mutate_job_state(job_id, clear)
    return {"restored": len(indexes), "skipped": skipped}
