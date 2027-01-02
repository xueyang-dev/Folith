"""Explicit provenance-tiered translation-memory promotion (#677).

Promotion now records *who* vouched for the target instead of every clean
output looking alike:

* ``human_edited``   — a saved human rewrite (trusted, auto-reusable);
* ``human_accepted`` — a human review decision accepted the segment;
* ``reviewed_clean`` — independent review passed the batch;
* ``generated``      — deterministic-clean model output when review was off or
  skipped.  It is stored as an explicit untrusted observation (``reviewed`` is
  false) so it can never be mixed into the trusted exact-reuse pool (#109).

The caller always saves job state first and writes TM afterwards, preserving
the #109 transaction ordering: a failed state save never leaves a decision in
the project memory ahead of the task.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Mapping, Sequence

from .review_gate import SKIPPED_LOW_RISK
from .translation_memory import (
    TM_PROVENANCE_GENERATED,
    TM_PROVENANCE_HUMAN_ACCEPTED,
    TM_PROVENANCE_HUMAN_EDITED,
    TM_PROVENANCE_REVIEWED_CLEAN,
    tm_provenance_fields,
)


def write_tm_promotions(promotions: Iterable[Sequence[Any]]) -> None:
    """Write promotion tuples after the task state has been saved.

    Tuple shape: ``(project_id, source, target, target_lang,
    ctx_prev, ctx_next[, tier])``.  The optional 7th item keeps legacy callers
    working and defaults to ``reviewed_clean``.
    """
    import core

    grouped = {}
    for promotion in promotions:
        grouped.setdefault(promotion[0], []).append(promotion)

    for project_id, group in grouped.items():
        tm = core.load_tm(project_id)
        changed = False
        for promotion in group:
            source, target, target_lang = promotion[1:4]
            ctx_prev = promotion[4] if len(promotion) > 4 else ""
            ctx_next = promotion[5] if len(promotion) > 5 else ""
            tier = promotion[6] if len(promotion) > 6 else TM_PROVENANCE_REVIEWED_CLEAN
            fields = tm_provenance_fields(tier)
            if ctx_prev:
                fields[core.TM_CONTEXT_PREV] = ctx_prev
            if ctx_next:
                fields[core.TM_CONTEXT_NEXT] = ctx_next
            if core.tm_put(tm, source, target, target_lang, **fields):
                changed = True
        if changed:
            core.save_tm(tm, project_id)


def apply_entries_to_tm(tm, entries: Iterable[Mapping[str, Any]],
                        target_lang: str) -> None:
    """Put pending promotion entries into the in-memory TM before the flush."""
    import core

    for entry in entries or ():
        if not isinstance(entry, Mapping):
            continue
        fields = {key: value for key, value in entry.items()
                  if key not in {"source", "target"}}
        core.tm_put(tm, entry.get("source"), entry.get("target"),
                    target_lang, **fields)


def promote_human_reviewed_segment(state, segment_id, actor):
    """Promote one currently clean human-confirmed pair in ``state``.

    Returns the TM promotion tuple (tier ``human_accepted``) or ``None``.  The
    caller saves the job state first and calls :func:`write_tm_promotions`
    afterwards, so a failed save never leaves TM ahead of the task (#109).
    """
    import core
    from folith import delivery as _delivery

    pairs = state.get("pairs") or []
    if not isinstance(segment_id, int) or not 0 <= segment_id < len(pairs):
        return None
    if any(_delivery._segment_index(item) == segment_id
           for item in _delivery.unresolved_findings(state)):
        return None
    pair = pairs[segment_id]
    deterministic = core.check_translation_batch(
        [str(pair.get("source") or "")], [str(pair.get("target") or "")],
        state.get("glossary") or [], state.get("target_lang") or "简体中文",
        document_profile=state.get("document_profile"),
        source_links=core._link_integrity.source_links_from_state(state) or None,
        concept_decisions=state.get("concept_decisions"))
    if any(item.get("severity") in {"blocking", "actionable"}
           for item in deterministic):
        return None
    pair["reviewed"] = True
    pair["review_status"] = "reviewed_human"
    pair["accepted_target"] = pair.get("target") or ""
    pair["target_provenance"] = "human_accepted"
    pair["human_accepted"] = True
    pair["accepted_by_human"] = actor
    if state.get("use_tm", True) and core._tm_eligible(
            pair.get("source"), pair.get("target")):
        _prev = (pairs[segment_id - 1].get("source")
                 if segment_id > 0 and isinstance(pairs[segment_id - 1], dict) else None)
        _next = (pairs[segment_id + 1].get("source")
                 if segment_id + 1 < len(pairs)
                 and isinstance(pairs[segment_id + 1], dict) else None)
        _ctx = core.tm_context_fields(_prev, _next)
        return (core.tm_project_id(state), str(pair.get("source") or ""),
                str(pair.get("target") or ""), core.state_target_lang(state),
                str(_ctx.get(core.TM_CONTEXT_PREV) or ""),
                str(_ctx.get(core.TM_CONTEXT_NEXT) or ""),
                TM_PROVENANCE_HUMAN_ACCEPTED)
    return None


def promote_human_edit(state, job_id, index, actor="user") -> bool:
    """Immediately enrich project TM with one saved human edit (#677).

    Run *after* ``save_job_state`` so a failed state save cannot leak the edit
    into TM ahead of the task (#109).  The record carries explicit
    ``human_edited`` provenance and stays trusted for exact reuse.
    """
    import core

    if not state.get("use_tm", True):
        return False
    pairs = state.get("pairs") or []
    if not isinstance(index, int) or not 0 <= index < len(pairs):
        return False
    pair = pairs[index]
    source = str(pair.get("source") or "")
    target = str(pair.get("target") or "")
    if not core._tm_eligible(source, target):
        return False
    _prev = (pairs[index - 1].get("source")
             if index > 0 and isinstance(pairs[index - 1], dict) else None)
    _next = (pairs[index + 1].get("source")
             if index + 1 < len(pairs)
             and isinstance(pairs[index + 1], dict) else None)
    _ctx = core.tm_context_fields(_prev, _next)
    write_tm_promotions([(
        core.tm_project_id(state), source, target, core.state_target_lang(state),
        str(_ctx.get(core.TM_CONTEXT_PREV) or ""),
        str(_ctx.get(core.TM_CONTEXT_NEXT) or ""),
        TM_PROVENANCE_HUMAN_EDITED,
    )])
    return True


def batch_promotion_entries(
    batch_pairs: Sequence[Mapping[str, Any]] | None,
    *,
    offset: int,
    paras: Sequence[Any],
    enable_review: bool,
    use_tm: bool,
    review_succeeded: bool,
    review_failed: bool,
    review_skipped: bool,
    blocked_local_indexes: Iterable[int] = (),
    findings: Iterable[Mapping[str, Any]] = (),
) -> List[Dict[str, Any]]:
    """Build pending TM event entries for one batch with explicit tiers.

    reviewed-clean batches promote with ``reviewed_clean``.  When review was
    disabled or skipped, deterministic-clean generated pairs are still recorded
    as explicit untrusted ``generated`` observations (``reviewed`` false); a
    failed review promotes nothing.
    """
    import core

    if not use_tm or review_failed:
        return []
    blocked = {int(index) for index in blocked_local_indexes or ()}
    risky = {
        finding.get("segment_index")
        for finding in findings or ()
        if str(finding.get("severity") or "") in {"blocking", "actionable"}
    }
    entries: List[Dict[str, Any]] = []
    for local_index, pair in enumerate(batch_pairs or ()):
        if local_index in blocked or pair.get("from_tm"):
            continue
        tier = ""
        if enable_review and review_succeeded and not review_skipped \
                and pair.get("review_status") == "reviewed_clean":
            tier = TM_PROVENANCE_REVIEWED_CLEAN
        elif not _is_conflict(pair) and local_index not in risky:
            status = str(pair.get("review_status") or "not_reviewed")
            if not enable_review and status in {"not_reviewed", ""}:
                tier = TM_PROVENANCE_GENERATED
            elif enable_review and review_skipped and status == SKIPPED_LOW_RISK:
                tier = TM_PROVENANCE_GENERATED
        if not tier:
            continue
        source = str(pair.get("source") or "")
        target = str(pair.get("target") or "")
        if not core._tm_eligible(source, target):
            continue
        segment_index = offset + local_index
        prev_src = (paras[segment_index - 1].replace("\n", " ")
                    if segment_index > 0 else None)
        next_src = (paras[segment_index + 1].replace("\n", " ")
                    if segment_index + 1 < len(paras) else None)
        entry: Dict[str, Any] = {"source": source, "target": target}
        entry.update(core.tm_context_fields(prev_src, next_src))
        entry.update(tm_provenance_fields(tier))
        entries.append(entry)
    return entries


def _is_conflict(pair: Mapping[str, Any]) -> bool:
    return bool(pair.get("tm_context_conflict"))
