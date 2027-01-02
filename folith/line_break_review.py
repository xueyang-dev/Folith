"""TXT line-structure policy shared by translation, review, repair and TM (#876).

The automatic segmenter is deliberately conservative; the explicit TXT
``lines`` import mode carries line structure through the pipeline.  A model or
TM suggestion that collapses a multi-line source to one line is never reflowed
by guessing.  It is kept as the candidate text but marked ``review_required``
with a stable reason, so a human decides how to redistribute the lines.
"""
from __future__ import annotations

from typing import Any, Dict

from . import segmentation as _seg


def preserve_lines(state: Any) -> bool:
    """Whether the task preserves explicit line breaks (TXT lines mode, EPUB <pre>, or tabular)."""
    if isinstance((state or {}).get("tabular"), dict):
        return True
    if str((state or {}).get("segmentation", {}).get("mode") or "") == "lines":
        return True
    report = (state or {}).get("extraction_report") or {}
    return bool(isinstance(report, dict) and report.get("pre_quote_paragraphs"))


def is_mismatch(source: Any, target: Any) -> bool:
    return _seg.line_structure_mismatch(source, target)


def _clear_required(pair: Dict[str, Any]) -> None:
    pair.pop("line_break_review_required", None)
    if pair.get("review_status") == "review_required" \
            and pair.get("review_reason") == "换行结构与原文不一致":
        pair["review_status"] = "not_reviewed"
        pair.pop("review_reason", None)


def mark_if_mismatch(pair: Dict[str, Any], source: Any, target: Any) -> bool:
    """Mark a collapsed multi-line target; clear a stale marker once fixed."""
    if is_mismatch(source, target):
        _seg.mark_line_break_review(pair)
        return True
    _clear_required(pair)
    return False


def status_guard(pair: Dict[str, Any], source: Any = "",
                 target: Any = "") -> bool:
    """Keep a collapsed target review-required; release it once lines match."""
    if not pair.get("line_break_review_required"):
        return False
    if source and target and not is_mismatch(source, target):
        _clear_required(pair)
        return False
    _seg.mark_line_break_review(pair)
    return True


def tm_approved_pair(source: str, target: str, match: str, *,
                     preserve_lines: bool = False) -> Dict[str, Any]:
    cleaned = _seg.target_line_text(
        source, target, preserve_lines=preserve_lines)
    pair = {
        "source": source, "target": cleaned,
        "initial_target": cleaned, "accepted_target": cleaned,
        "target_provenance": "tm_approved",
        "reviewed": True, "review_status": "tm_approved",
        "from_tm": True, "tm_match": match,
    }
    if is_mismatch(source, cleaned):
        _seg.mark_line_break_review(pair)
        pair["target_provenance"] = "tm_suggested"
    return pair


def tm_context_pair(source: str, target: str, *,
                    preserve_lines: bool = False) -> Dict[str, Any]:
    cleaned = _seg.target_line_text(
        source, target, preserve_lines=preserve_lines)
    pair = {
        "source": source, "target": cleaned, "initial_target": cleaned,
        "target_provenance": "tm_suggested", "reviewed": False,
        "review_status": "tm_context_conflict", "from_tm": False,
        "tm_match": "context_conflict", "tm_context_conflict": True,
        "tm_review_reason": "same_source_different_context",
    }
    if is_mismatch(source, cleaned):
        _seg.mark_line_break_review(pair)
        pair["tm_context_conflict"] = True
    return pair


def generated_pair(source: str, target: str, *,
                   preserve_lines: bool = False) -> Dict[str, Any]:
    cleaned = _seg.target_line_text(
        source, target, preserve_lines=preserve_lines)
    pair = {
        "source": source, "target": cleaned, "initial_target": cleaned,
        "target_provenance": "generated", "reviewed": False,
        "review_status": "not_reviewed", "from_tm": False,
    }
    mark_if_mismatch(pair, source, cleaned)
    return pair
