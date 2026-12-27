"""Safe EPUB inline emphasis preservation across repair, review, retranslation, and manual edits (#796).

Invariants:
- Never guess offsets by character ratio; only keep a span when it sits
  completely inside a single unchanged ``difflib.SequenceMatcher`` equal block.
- Any error while processing emphasis metadata MUST NEVER block saving or
  updating ``pair["target"]``: styles are dropped cleanly and the plain
  translation is written normally.
- Model marker corruption never leaves residual ``⟦...⟧`` markers and never
  drops prose characters.
"""
from __future__ import annotations

import difflib
from typing import Any, Mapping, Sequence

from . import epub_emphasis as _emp


def reproject_target_spans(
    old_target: str,
    new_target: str,
    spans: Sequence[dict],
) -> tuple[list[dict], int]:
    """Re-project *spans* from *old_target* onto *new_target* using unchanged equal blocks only.

    Returns ``(kept_spans, dropped_count)``.  A span is kept ONLY if its entire
    ``[start, end]`` range lies inside a single unchanged ``equal`` block.
    """
    old_text = str(old_target or "")
    new_text = str(new_target or "")
    valid = _emp._drop_crossing_spans(
        s for s in (spans or ())
        if isinstance(s, dict)
        and isinstance(s.get("start"), int)
        and isinstance(s.get("end"), int)
        and not isinstance(s.get("start"), bool)
        and not isinstance(s.get("end"), bool)
        and 0 <= s["start"] < s["end"] <= len(old_text)
    )
    if not valid:
        return [], 0
    if old_text == new_text:
        return list(valid), 0
    if not new_text:
        return [], len(valid)

    matcher = difflib.SequenceMatcher(None, old_text, new_text, autojunk=False)
    blocks = [blk for blk in matcher.get_matching_blocks() if blk.size > 0]
    kept: list[dict] = []
    dropped = 0
    for sp in valid:
        s, e = int(sp["start"]), int(sp["end"])
        mapped = None
        for blk in blocks:
            if blk.a <= s and e <= blk.a + blk.size:
                ns = blk.b + (s - blk.a)
                ne = blk.b + (e - blk.a)
                if 0 <= ns < ne <= len(new_text):
                    item: dict[str, Any] = {"tag": sp["tag"], "start": ns, "end": ne}
                    if sp.get("source"):
                        item["source"] = sp["source"]
                    mapped = item
                break
        if mapped is not None:
            kept.append(mapped)
        else:
            dropped += 1
    return _emp._drop_crossing_spans(kept), dropped


def _clean_leaked_markers(text: str, source: str = "") -> str:
    """Strip residual emphasis markers unless *source* literally contained ⟦ or ⟧."""
    raw = str(text or "")
    src = str(source or "")
    if ("⟦" not in raw and "⟧" not in raw) or ("⟦" in src or "⟧" in src):
        return raw
    return _emp.strip_emphasis_markers(raw)


def update_pair_emphasis_for_edit(
    pair: dict[str, Any],
    old_target: str,
    new_target: str,
) -> None:
    """Re-project existing validated emphasis spans on *pair* from *old_target* to *new_target*."""
    raw_spans = pair.get("inline_styles")
    if not isinstance(raw_spans, list) or not raw_spans:
        return
    valid, fb_reason = _emp.valid_pair_spans(pair, old_target)
    if not valid:
        pair.pop("inline_styles", None)
        pair.pop("inline_styles_hash", None)
        if fb_reason:
            pair["inline_styles_fallback"] = {"reason": fb_reason}
        return
    kept, dropped = reproject_target_spans(old_target, new_target, valid)
    if kept:
        pair["inline_styles"] = kept
        pair["inline_styles_hash"] = _emp.target_text_hash(new_target)
        pair.pop("inline_styles_fallback", None)
    else:
        pair.pop("inline_styles", None)
        pair.pop("inline_styles_hash", None)
        pair["inline_styles_fallback"] = {
            "reason": "edited_after_translation",
            "dropped_count": max(1, dropped),
        }


def apply_manual_target_edit(pair: dict[str, Any], new_target: str) -> None:
    """Apply a manual translation edit while safely re-projecting inline emphasis.

    Safety invariant: if emphasis re-projection raises ANY exception, styles are
    dropped cleanly and ``pair["target"]`` is still updated normally.
    """
    old_target = str(pair.get("target") or "")
    target_text = str(new_target or "")
    try:
        update_pair_emphasis_for_edit(pair, old_target, target_text)
    except Exception:  # noqa: BLE001 - emphasis errors must never block saving edits
        pair.pop("inline_styles", None)
        pair.pop("inline_styles_hash", None)
        pair.pop("inline_styles_fallback", None)
    pair["target"] = target_text


def apply_target_update_preserving_emphasis(
    pair: dict[str, Any],
    new_target: str,
    *,
    strip_leaked_markers: bool = True,
) -> str:
    """Update ``pair['target']`` (repair / review overlay) while safely keeping untouched emphasis."""
    source = str(pair.get("source") or "")
    old_target = str(pair.get("target") or "")
    cleaned = _clean_leaked_markers(str(new_target or ""), source) if strip_leaked_markers else str(new_target or "")
    try:
        update_pair_emphasis_for_edit(pair, old_target, cleaned)
    except Exception:  # noqa: BLE001 - emphasis errors must never block target updates
        pair.pop("inline_styles", None)
        pair.pop("inline_styles_hash", None)
        pair.pop("inline_styles_fallback", None)
    pair["target"] = cleaned
    return cleaned


def prepare_retranslation_source(
    state: Mapping[str, Any] | None,
    segment_index: int,
    source: str,
) -> tuple[str, list[dict], list[str]]:
    """Return ``(prompt_source, expected_markers, whole_tags)`` for targeted retranslation.

    Whole-paragraph italic/bold styles are NOT injected as prompt markers.
    """
    if not isinstance(state, dict) or not source:
        return source, [], []
    seg_map = _emp.segment_emphasis_map(state)
    spans = seg_map.get(int(segment_index))
    if not spans:
        return source, [], []
    whole_tags, partial_spans = _emp.split_whole_and_partial_spans(source, spans)
    if not partial_spans:
        return source, [], whole_tags
    marked, expected = _emp.inject_source_markers(source, partial_spans)
    return marked, expected, whole_tags


def extract_retranslation_emphasis(
    raw_target: str,
    expected_markers: Sequence[dict],
    whole_tags: Sequence[str],
    *,
    source: str = "",
) -> tuple[str, list[dict], list[str], dict[str, Any] | None]:
    """Validate and strip emphasis markers returned by targeted retranslation."""
    cleaned_whole = [str(t) for t in (whole_tags or ()) if str(t) in _emp.EMPHASIS_TAGS]
    if expected_markers:
        plain_tgt, spans, fallback_reason = _emp.extract_target_emphasis(raw_target, expected_markers)
        fallback = (
            {"reason": fallback_reason, "expected_count": len(expected_markers)}
            if fallback_reason
            else None
        )
        return plain_tgt, spans, cleaned_whole, fallback
    plain_tgt = _clean_leaked_markers(raw_target, source)
    return plain_tgt, [], cleaned_whole, None


def apply_candidate_emphasis(
    pair: dict[str, Any],
    candidate_target: str,
    record: Mapping[str, Any] | None,
) -> str:
    """Adopt *candidate_target* onto *pair*, transferring or re-projecting emphasis safely."""
    source = str(pair.get("source") or "")
    old_target = str(pair.get("target") or "")
    cleaned = _clean_leaked_markers(str(candidate_target or ""), source)
    rec = record if isinstance(record, Mapping) else {}
    has_explicit_meta = any(
        key in rec
        for key in ("inline_styles", "whole_paragraph_styles", "inline_styles_fallback")
    )
    try:
        if has_explicit_meta:
            pair.pop("inline_styles", None)
            pair.pop("inline_styles_hash", None)
            pair.pop("inline_styles_fallback", None)
            explicit_whole = [
                str(t) for t in (rec.get("whole_paragraph_styles") or ())
                if str(t) in _emp.EMPHASIS_TAGS
            ]
            if explicit_whole:
                pair["whole_paragraph_styles"] = explicit_whole
            else:
                pair.pop("whole_paragraph_styles", None)
            explicit_spans = _emp._drop_crossing_spans(
                s for s in (rec.get("inline_styles") or ())
                if isinstance(s, dict)
                and isinstance(s.get("start"), int)
                and isinstance(s.get("end"), int)
                and 0 <= s["start"] < s["end"] <= len(cleaned)
            )
            if explicit_spans:
                pair["inline_styles"] = explicit_spans
                pair["inline_styles_hash"] = _emp.target_text_hash(cleaned)
            elif isinstance(rec.get("inline_styles_fallback"), Mapping):
                pair["inline_styles_fallback"] = dict(rec["inline_styles_fallback"])
        else:
            update_pair_emphasis_for_edit(pair, old_target, cleaned)
    except Exception:  # noqa: BLE001 - emphasis errors must never block candidate adoption
        pair.pop("inline_styles", None)
        pair.pop("inline_styles_hash", None)
        pair.pop("inline_styles_fallback", None)
    pair["target"] = cleaned
    return cleaned
