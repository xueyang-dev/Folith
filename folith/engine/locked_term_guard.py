"""#881 — a locked glossary term outranks stale translation memory and review.

A translation-memory hit records a decision made in the *past*; a locked term
records the decision this project made *now*.  Reusing a hit whose target does
not use the locked preferred translation (or does use a forbidden form)
resurrects a stale term and marks the segment ``from_tm`` / ``tm_approved``, so
neither the operator nor the reviewer can repair it.  Symmetrically, a reviewer
suggestion must not be able to replace a locked term through the repair overlay.

The batch pipeline in ``core.py`` only asks this module, so the four oversized
files stay at their line budget:

* :meth:`LockedTermGuard.allows_tm_hit` — a hit that breaks a locked term is
  treated as a miss (the segment is translated again, never ``from_tm``);
* :meth:`LockedTermGuard.merge_injected_ids` — compliance also feeds the
  ``glossary_injection_log`` for segments that came from TM;
* :meth:`LockedTermGuard.rejected_suggestion_records` — an overlay that would
  break a locked term is rejected and surfaced as a finding;
* :func:`glossary_injection_record` / :func:`apply_reviewer_target` — the two
  projections the pipeline needs around those decisions.

Work stays bounded: one guard per batch normalizes the glossary once and reuses
the compiled matcher, so walking a batch's TM hits does not re-normalize the
whole glossary for every segment.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Sequence

from folith import models
from folith.terminology import (
    check_glossary_compliance,
    compiled_glossary,
    select_glossary_for_segments,
)


class LockedTermGuard:
    """The locked entries of one batch, with their matcher derived once."""

    def __init__(self, glossary: Optional[Sequence[Dict[str, Any]]],
                 *, concept_decisions: Any = None, state: Any = None) -> None:
        self.entries: List[Dict[str, Any]] = models.normalize_glossary(glossary or [])
        self.matcher = compiled_glossary(self.entries)
        self.concept_decisions = concept_decisions
        self.state = state
        self.locked_ids = frozenset(
            entry["id"] for entry in self.entries if entry["status"] == "locked")

    def tm_hit_conflict(self, source: str, target: str, segment_id: Optional[int] = None,
                        section_profile: Optional[Dict[str, Any]] = None
                        ) -> List[Dict[str, Any]]:
        """Locked-term findings a target would introduce (empty == reusable).

        The check is the same deterministic one the batch QA runs on model
        output, so a TM hit and a fresh translation are held to one standard.
        """
        if not self.locked_ids or not str(target or "").strip():
            return []
        return [finding for finding in check_glossary_compliance(
                    source, target, self.entries, segment_id=segment_id,
                    section_profile=section_profile, entries=self.entries,
                    matcher=self.matcher,
                    concept_decisions=self.concept_decisions,
                    state=self.state)
                if finding.get("type") == "glossary"]

    def allows_tm_hit(self, source: str, target: str, segment_id: Optional[int] = None,
                      section_profile: Optional[Dict[str, Any]] = None) -> bool:
        """Whether a hit may be reused as-is; a locked-term conflict may not."""
        return not self.tm_hit_conflict(source, target, segment_id, section_profile)

    def merge_injected_ids(self, injected_ids: Iterable[str],
                           batch_pairs: Optional[Sequence[Dict[str, Any]]],
                           offset: int = 0,
                           section_profile: Optional[Dict[str, Any]] = None
                           ) -> List[str]:
        """Add the locked entries that applied to this batch's TM hits.

        Which entries "applied" is decided by the same selector that picks the
        prompt glossary for translated segments, so scope and word-boundary
        rules cannot drift between the two paths.
        """
        sources: List[str] = []
        segment_ids: List[int] = []
        for index, pair in enumerate(batch_pairs or []):
            if isinstance(pair, dict) and pair.get("from_tm"):
                sources.append(str(pair.get("source") or ""))
                segment_ids.append(offset + index)
        if not sources:
            return sorted(set(injected_ids or ()))
        _selected, hit_ids = select_glossary_for_segments(
            sources, self.entries, section_profile=section_profile,
            segment_ids=segment_ids,
            concept_decisions=self.concept_decisions, state=self.state)
        return sorted(set(injected_ids or ()) | (set(hit_ids) & self.locked_ids))

    def rejected_suggestion_records(
            self, record: Optional[Dict[str, Any]], source: str, suggested: str,
            segment_id: Optional[int],
            review_event_id: Optional[str] = None,
            section_profile: Optional[Dict[str, Any]] = None
    ) -> List[Dict[str, Any]]:
        """Findings for an actionable reviewer suggestion that breaks a term.

        Returns an empty list for a compliant (or absent) suggestion, so the
        caller keeps the untouched reviewer finding in that case.
        """
        text = str(suggested or "").strip()
        if not text or (record or {}).get("severity") != "actionable":
            return []
        conflicts = self.tm_hit_conflict(source, text, segment_id, section_profile)
        if not conflicts:
            return []
        records = []
        for conflict in conflicts:
            item = dict(record or {})
            item.update({
                "type": "review",
                "severity": "actionable",
                "detector": "Terminology QA",
                "diagnostic_version": 1,
                "summary": "审校建议违反锁定术语，已拒绝采纳："
                           + str(conflict.get("summary") or "锁定术语冲突"),
                "reason": str(conflict.get("reason") or conflict.get("summary")
                              or "锁定术语冲突"),
                "explanation": conflict.get("explanation") or "",
                "recommendation": "该建议未写入译文；请按项目术语表的首选译名修改后重新审校。",
                "suggested_target": text,
                "preferred_target": conflict.get("preferred_target"),
                "source_span": conflict.get("source_span"),
                "entry_id": conflict.get("entry_id"),
                "locked_term_rejection": True,
                "review_event_id": review_event_id,
            })
            records.append(item)
        return records


def glossary_injection_record(injected_ids: Iterable[str],
                              bundle: Optional[Dict[str, Any]],
                              state: Dict[str, Any],
                              batch: int, offset: int) -> Dict[str, Any]:
    """One ``glossary_injection_log`` row, including TM-hit locked entries."""
    payload = bundle or {}
    frozen = state.get("glossary_frozen") or {}
    synopsis = state.get("document_synopsis") or {}
    section_digest = payload.get("section_digest") or {}
    record = {
        "batch": batch,
        "offset": offset,
        "entry_ids": list(injected_ids or ()),
        "glossary_version": frozen.get("version"),
        "glossary_hash": frozen.get("glossary_hash"),
        "entity_hint_count": len(payload.get("entity_hints") or ()),
        "document_synopsis_summary": (synopsis or {}).get("summary", ""),
        "section_digest_summary": (section_digest or {}).get("summary", ""),
    }
    if "prompt_entry_ids" in payload:
        record["prompt_entry_ids"] = list(payload.get("prompt_entry_ids") or ())
    if payload.get("dropped_entry_ids"):
        record["dropped_entry_ids"] = list(payload.get("dropped_entry_ids") or ())
    return record


def apply_reviewer_target(pair: Dict[str, Any], target: str) -> None:
    """Adopt an accepted reviewer overlay, and stop calling it a TM hit.

    A reviewed target is a new decision: keeping ``from_tm`` would report the
    correction as untouched memory and skip the review-status bookkeeping in
    the commit phase.
    """
    if not isinstance(pair, dict):
        return
    from folith import epub_emphasis_keep as _emp_keep
    _emp_keep.apply_target_update_preserving_emphasis(pair, str(target))
    if pair.get("from_tm"):
        pair["from_tm"] = False
        pair["target_provenance"] = "reviewed"
        pair["review_status"] = "reviewed_clean"
        pair["accepted_target"] = pair["target"]
