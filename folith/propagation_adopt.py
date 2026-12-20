"""Single-transaction identical-source propagation adoption (#151 C3).

Split from the read-only preview PR (#784) per CX-121:

1. Owns the task's execution lock (``.worker.lock``) via
   :func:`adopt_identical_source_exclusive` so a pipeline worker cannot start
   concurrently.
2. Holds ``job_state_mutation_lock(job_id)`` (shared with ``save_translation_drafts``
   and ``clear_translation_drafts``) across one atomic check → stage → adopt
   window.
3. Re-checks authoritative ``state`` and latest ``drafts`` for ``confirmed_uids``
   *before* creating any candidate records, so skipped segments never trigger
   candidate supersession, stale-record revival, or retention-limit pruning.
"""
from __future__ import annotations

from contextlib import nullcontext
from typing import Any, Dict, List, Mapping, Sequence

from . import translation_candidates as _cand

__all__ = [
    "adopt_identical_source_transaction",
    "adopt_identical_source_exclusive",
]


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


def _skip_reason(
    pair: Mapping[str, Any],
    index: int,
    uid: str,
    clean_source: str,
    clean_target: str,
    drafts: Mapping[str, Any],
    excluded: set[int],
) -> str:
    if not uid:
        return "no_uid"
    if _clean(pair.get("source")) != clean_source:
        return "source_changed"
    if pair.get("excluded") or index in excluded:
        return "excluded"
    if uid in drafts or str(index) in drafts:
        return "draft_added"
    if _protection(pair):
        return "protected"
    if _clean(pair.get("target")) == clean_target:
        return "already_correct"
    return ""


def adopt_identical_source_transaction(
    job_id: str,
    source_text: str,
    target_text: str,
    *,
    current_index: int | None = None,
    confirmed_uids: Sequence[str] | None = None,
    exclusions: Sequence[int] = (),
    allow_protected: bool = False,
    load_state_fn=None,
    load_drafts_fn=None,
    commit_candidates_fn=None,
    adopt_candidates_fn=None,
) -> Dict[str, Any]:
    """Re-verify confirmed UIDs under one state lock, then stage and adopt eligible rows.

    Segments that fail re-verification (draft added, protected, excluded,
    already matching target, source changed, or missing UID) are skipped *before*
    any candidate is staged, leaving all of their existing candidates untouched.
    """
    from folith.engine import candidates as _engine_candidates
    from folith.engine.locks import job_state_mutation_lock
    from folith.qt import adapter

    clean_source = _clean(source_text)
    target = str(target_text or "")
    clean_target = _clean(target)
    if not clean_source or not clean_target:
        return {"staged": 0, "changed": 0, "committed": [],
                "skipped": [], "rejected": []}

    load_state = load_state_fn or adapter.load_state
    load_drafts = load_drafts_fn or adapter.core.load_translation_drafts
    use_injected_commit_adopt = (commit_candidates_fn is not None
                                 or adopt_candidates_fn is not None)

    excluded = set(exclusions or ())
    wanted = (set(str(uid) for uid in confirmed_uids)
              if confirmed_uids is not None else None)
    use_real_lock = (load_state_fn is None and not use_injected_commit_adopt)
    lock_ctx = job_state_mutation_lock(job_id) if use_real_lock else nullcontext()

    with lock_ctx:
        state = load_state(job_id) or {}
        drafts = load_drafts(job_id) or {}
        pairs = state.get("pairs") or []

        eligible_drafts: List[Dict[str, Any]] = []
        skipped: List[Dict[str, Any]] = []
        seen_uids: set[str] = set()

        for index, pair in enumerate(pairs):
            if not isinstance(pair, Mapping):
                continue
            if current_index is not None and index == current_index:
                continue
            uid = str(pair.get(_cand.SEGMENT_UID_FIELD) or "")
            if wanted is not None:
                if not uid or uid not in wanted:
                    continue
                seen_uids.add(uid)
            elif _clean(pair.get("source")) != clean_source:
                continue

            reason = _skip_reason(
                pair, index, uid, clean_source, clean_target, drafts, excluded)
            if reason:
                skipped.append({
                    "segment_index": index,
                    "segment_uid": uid,
                    "reason": reason,
                })
                continue

            eligible_drafts.append({
                "segment_index": index,
                "segment_uid": uid,
                "source": str(pair.get("source") or ""),
                "candidate_target": target,
                "origin": "propagation",
                "instruction": (f"传播自第 {current_index + 1} 段"
                                if current_index is not None else "重复段传播"),
                "baseline": _cand.pair_signature(pair),
                "usage": {"unknown": True},
            })

        if wanted is not None:
            for uid in sorted(wanted - seen_uids):
                skipped.append({
                    "segment_index": -1,
                    "segment_uid": uid,
                    "reason": "segment_missing",
                })

        if not eligible_drafts:
            return {
                "staged": 0,
                "changed": 0,
                "committed": [],
                "skipped": skipped,
                "rejected": [],
            }

        if use_injected_commit_adopt:
            commit = commit_candidates_fn or adapter.core.commit_candidates
            adopt = adopt_candidates_fn or adapter.core.adopt_translation_candidates
            staged = commit(job_id, eligible_drafts, actor="user")
            created_ids = [
                str(item.get("candidate_id") or "")
                for item in (staged.get("created") or [])
                if str(item.get("candidate_id") or "")
            ]
            if not created_ids:
                return {
                    "staged": 0,
                    "changed": 0,
                    "committed": [],
                    "skipped": skipped,
                    "rejected": list(staged.get("rejected") or []),
                }
            adopted = adopt(job_id, created_ids, allow_protected=allow_protected)
            return {
                "staged": len(created_ids),
                "changed": int(adopted.get("changed") or 0),
                "committed": list(adopted.get("committed") or []),
                "skipped": [*skipped, *(adopted.get("skipped") or [])],
                "rejected": list(staged.get("rejected") or []),
            }

        skipped_uids = [
            str(item.get("segment_uid") or "")
            for item in skipped
            if item.get("segment_uid")
        ]
        skipped_indexes = [
            int(item["segment_index"])
            for item in skipped
            if isinstance(item.get("segment_index"), int) and item["segment_index"] >= 0
        ]
        from folith.application import operations as _operations  # noqa: PLC0415
        txn = _engine_candidates.commit_and_adopt_in_state(
            job_id, state, eligible_drafts,
            actor="user",
            allow_protected=allow_protected,
            preserve_uids=skipped_uids,
            preserve_indexes=skipped_indexes,
            operation={
                "operation": "propagate_translation",
                "permission": _operations.Permission.WRITE.value,
                "source": _operations.SOURCE_GUI,
                "author": "user",
                "origin": "propagation",
            },
        )
        return {
            "staged": int(txn["staged"]),
            "changed": int(txn["changed"]),
            "committed": list(txn["committed"]),
            "skipped": [*skipped, *(txn["skipped"] or [])],
            "rejected": list(txn["rejected"] or []),
        }


def adopt_identical_source_exclusive(
    job_id: str,
    *args: Any,
    **kwargs: Any,
) -> Dict[str, Any]:
    """Own ``.worker.lock`` and ``job_state_mutation_lock`` across check → stage → adopt."""
    from .engine.locks import _exclusive_job_execution

    @_exclusive_job_execution(0)
    def _guarded(job_id: str) -> Dict[str, Any]:
        return adopt_identical_source_transaction(job_id, *args, **kwargs)

    return _guarded(job_id)
