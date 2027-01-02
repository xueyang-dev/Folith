"""EPUB inline emphasis (<em>/<i>/<strong>/<b>) extraction, prompt markers and safe XHTML render (#796).

Design invariants:
- Persisted ``source`` and ``target`` text stay plain text (never polluted with
  pseudo-markers or raw HTML tags).
- Batches with no inline emphasis produce byte-for-byte identical prompts.
- Model marker omission, duplication, unknown ids, or crossed nesting NEVER
  drop translated text and NEVER leave residual ``⟦...⟧`` markers: they fall
  back cleanly to plain text and report the fallback in the export report.
"""
from __future__ import annotations

import difflib
import hashlib
import re
from typing import Any, Sequence

EMPHASIS_TAGS = frozenset({"em", "i", "strong", "b"})

_MARKER_OPEN_CHAR = "⟦"
_MARKER_CLOSE_CHAR = "⟧"
_VALID_MARKER_RE = re.compile(r"⟦(/?)(em|i|strong|b)(\d+)⟧")
_VALID_NOTEREF_RE = re.compile(r"⟦fn(\d+)⟧")
_ANY_MARKER_RE = re.compile(r"⟦/?[A-Za-z0-9_:-]{0,24}⟧")

EMPHASIS_SYSTEM_RULE = (
    "仅当待翻译段落中出现成对样式标记（如 ⟦em1⟧…⟦/em1⟧、⟦strong1⟧…⟦/strong1⟧）时，"
    "请在译文对应词句外原样成对保留相同标记；不要增删、改名、交叉嵌套或拆散标记。"
)
NOTEREF_SYSTEM_RULE = (
    "仅当待翻译段落中出现脚注角标占位（如 ⟦fn1⟧、⟦fn2⟧）时，"
    "请在译文对应位置原样保留相同占位符，不要改写、删掉、重复或移动位置。"
)


def marker_system_rules(source_text: Any) -> list[str]:
    """Prompt rules for the markers *source_text* really carries (usually none)."""
    rules = []
    if has_emphasis_markers(source_text):
        rules.append(EMPHASIS_SYSTEM_RULE)
    if has_noteref_markers(source_text):
        rules.append(NOTEREF_SYSTEM_RULE)
    return rules


def target_text_hash(text: Any) -> str:
    """Short stable fingerprint used to detect manual edits after emphasis extraction."""
    raw = str(text or "").encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def has_emphasis_markers(text: Any) -> bool:
    """Whether *text* carries any injected inline emphasis marker."""
    raw = str(text or "")
    return _MARKER_OPEN_CHAR in raw and bool(_VALID_MARKER_RE.search(raw))


def has_noteref_markers(text: Any) -> bool:
    """Whether *text* carries any injected single-point footnote marker (``⟦fnK⟧``)."""
    raw = str(text or "")
    return _MARKER_OPEN_CHAR in raw and bool(_VALID_NOTEREF_RE.search(raw))


def strip_emphasis_markers(text: Any) -> str:
    """Remove all well-formed and malformed inline emphasis/noteref markers without losing prose."""
    raw = str(text or "")
    if _MARKER_OPEN_CHAR not in raw and _MARKER_CLOSE_CHAR not in raw:
        return raw
    cleaned = _ANY_MARKER_RE.sub("", raw)
    return cleaned.replace(_MARKER_OPEN_CHAR, "").replace(_MARKER_CLOSE_CHAR, "")


def extract_marker_ids(text: Any) -> list[str]:
    """Return distinct injected emphasis/noteref marker ids present in *text*."""
    raw = str(text or "")
    if _MARKER_OPEN_CHAR not in raw:
        return []
    ids = [f"{m.group(2)}{m.group(3)}" for m in _VALID_MARKER_RE.finditer(raw)]
    ids.extend(f"fn{m.group(1)}" for m in _VALID_NOTEREF_RE.finditer(raw))
    return list(dict.fromkeys(ids))


def strip_injected_markers(
    text: Any,
    marker_ids: Sequence[str] = (),
    *,
    source: Any = "",
) -> str:
    """Strip injected emphasis/noteref markers from *text*, leaving sources with literal ⟦ ⟧ untouched."""
    raw = str(text or "")
    if _MARKER_OPEN_CHAR not in raw:
        return raw
    src = str(source or "")
    if _MARKER_OPEN_CHAR in src or _MARKER_CLOSE_CHAR in src:
        return raw
    cleaned = raw
    if marker_ids:
        pattern = re.compile(
            r"⟦/?(?:" + "|".join(re.escape(str(mid)) for mid in marker_ids if mid) + r")⟧"
        )
        cleaned = pattern.sub("", cleaned)
    cleaned = _VALID_MARKER_RE.sub("", cleaned)
    return _VALID_NOTEREF_RE.sub("", cleaned)


def normalize_styled_chunks(chunks: Sequence[tuple[str, tuple[tuple, ...]]]) -> tuple[str, list[dict]]:
    """Collapse whitespace identically to ``_html_paragraphs`` and emit clean emphasis spans.

    Each item in *chunks* is ``(raw_text, active_stack)`` where ``active_stack``
    is a tuple of ``(span_id, tag)`` or ``(span_id, tag, source)`` tuples from
    outermost to innermost.
    """
    out_chars: list[str] = []
    span_bounds: dict[tuple[int, str, str], list[int]] = {}
    in_space = True  # strips leading whitespace automatically

    for raw_text, stack in chunks:
        if not raw_text:
            continue
        norm_stack = tuple(
            (int(entry[0]), str(entry[1]), str(entry[2]) if len(entry) >= 3 else "")
            for entry in stack
        )
        for ch in raw_text:
            if ch.isspace():
                if not in_space:
                    out_chars.append(" ")
                    in_space = True
            else:
                pos = len(out_chars)
                out_chars.append(ch)
                in_space = False
                for entry in norm_stack:
                    bounds = span_bounds.get(entry)
                    if bounds is None:
                        span_bounds[entry] = [pos, pos + 1]
                    else:
                        bounds[1] = pos + 1

    if out_chars and out_chars[-1] == " ":
        out_chars.pop()
    normalized = "".join(out_chars)
    total_len = len(normalized)
    if not normalized or not span_bounds:
        return normalized, []

    ordered = sorted(
        span_bounds.items(),
        key=lambda item: (item[1][0], -item[1][1], item[0][0]),
    )
    spans: list[dict] = []
    for (_span_id, tag, src), (start, end) in ordered:
        if tag not in EMPHASIS_TAGS:
            continue
        s = max(0, min(start, total_len))
        e = max(0, min(end, total_len))
        while s < e and normalized[s].isspace():
            s += 1
        while e > s and normalized[e - 1].isspace():
            e -= 1
        if s < e:
            item: dict[str, Any] = {"tag": tag, "start": s, "end": e}
            if src:
                item["source"] = src
            spans.append(item)
    return normalized, _drop_crossing_spans(spans)


def _drop_crossing_spans(spans: Sequence[dict]) -> list[dict]:
    """Keep only valid, properly-nested emphasis spans (outer before inner)."""
    raw_items: list[dict] = []
    for s in spans:
        if (
            isinstance(s, dict)
            and str(s.get("tag") or "") in EMPHASIS_TAGS
            and isinstance(s.get("start"), int)
            and isinstance(s.get("end"), int)
            and not isinstance(s.get("start"), bool)
            and not isinstance(s.get("end"), bool)
            and int(s["start"]) >= 0
            and int(s["end"]) > int(s["start"])
        ):
            item: dict[str, Any] = {"tag": str(s["tag"]), "start": int(s["start"]), "end": int(s["end"])}
            if s.get("source"):
                item["source"] = str(s["source"])
            raw_items.append(item)
    ordered = sorted(raw_items, key=lambda item: (item["start"], -item["end"]))
    kept: list[dict] = []
    for cand in ordered:
        s, e = cand["start"], cand["end"]
        crosses = any(
            (existing["start"] < s < existing["end"] < e)
            or (s < existing["start"] < e < existing["end"])
            or (existing["start"] == s and existing["end"] == e and existing["tag"] == cand["tag"])
            for existing in kept
        )
        if not crosses:
            kept.append(cand)
    return kept


def split_whole_and_partial_spans(text: str, spans: Sequence[dict]) -> tuple[list[str], list[dict]]:
    """Split *spans* on *text* into whole-paragraph style tags and partial intra-paragraph spans."""
    if not text or not spans:
        return [], []
    text_len = len(text)
    lead = text_len - len(text.lstrip())
    trail = len(text.rstrip())
    valid = _drop_crossing_spans(
        s for s in spans if 0 <= int(s["start"]) < int(s["end"]) <= text_len
    )
    whole_tags: list[str] = []
    partial: list[dict] = []
    for sp in valid:
        if sp["start"] <= lead and sp["end"] >= trail and lead < trail:
            if sp["tag"] not in whole_tags:
                whole_tags.append(sp["tag"])
        else:
            partial.append(sp)
    return whole_tags, partial


def _project_spans_via_difflib(
    old_text: str,
    new_text: str,
    spans: Sequence[dict],
) -> list[dict]:
    """Conservatively project *spans* from *old_text* onto *new_text* using equal blocks only."""
    if not old_text or not new_text or not spans:
        return []
    if old_text == new_text:
        return _drop_crossing_spans(spans)
    whole_tags, partial_spans = split_whole_and_partial_spans(old_text, spans)
    projected: list[dict] = []
    # Whole-paragraph emphasis stays whole-paragraph when the paragraph text is cleaned in place.
    if whole_tags and new_text.strip():
        s = len(new_text) - len(new_text.lstrip())
        e = len(new_text.rstrip())
        for tag in whole_tags:
            projected.append({"tag": tag, "start": s, "end": e})
    if not partial_spans:
        return _drop_crossing_spans(projected)
    matcher = difflib.SequenceMatcher(None, old_text, new_text, autojunk=False)
    blocks = [b for b in matcher.get_matching_blocks() if b.size > 0]
    for sp in partial_spans:
        s, e = int(sp["start"]), int(sp["end"])
        for blk in blocks:
            if blk.a <= s and e <= blk.a + blk.size:
                ns = blk.b + (s - blk.a)
                ne = blk.b + (e - blk.a)
                if 0 <= ns < ne <= len(new_text):
                    item: dict[str, Any] = {"tag": sp["tag"], "start": ns, "end": ne}
                    if sp.get("source"):
                        item["source"] = sp["source"]
                    projected.append(item)
                break
    return _drop_crossing_spans(projected)


def _project_noterefs_via_difflib(
    old_text: str, new_text: str, refs: Sequence[dict],
) -> list[dict]:
    """Carry note marks over a small text cleanup, only where their context also survived.

    A mark is often a single digit, so a match counts only with the characters before it.
    """
    if not old_text or not new_text or not refs:
        return []
    blocks = difflib.SequenceMatcher(None, old_text, new_text, autojunk=False).get_matching_blocks()
    projected = []
    for nr in refs:
        start, end = nr["start"], nr["end"]
        for blk in blocks:
            if blk.a <= max(0, start - 3) and end <= blk.a + blk.size:
                shift = blk.b - blk.a
                projected.append({**nr, "start": start + shift, "end": end + shift})
                break
    return projected


def _merge_adjacent_same_tag_spans(text: str, spans: Sequence[dict]) -> list[dict]:
    """Merge consecutive spans of the same tag separated only by whitespace (e.g. merged italic lines)."""
    valid = _drop_crossing_spans(spans)
    if len(valid) < 2:
        return valid
    by_tag: dict[str, list[dict]] = {}
    order: list[str] = []
    for sp in valid:
        t = sp["tag"]
        if t not in by_tag:
            by_tag[t] = []
            order.append(t)
        by_tag[t].append(sp)
    merged_all: list[dict] = []
    for t in order:
        items = sorted(by_tag[t], key=lambda item: (item["start"], -item["end"]))
        acc: list[dict] = [dict(items[0])]
        for cur in items[1:]:
            prev = acc[-1]
            if prev["end"] <= cur["start"] and not text[prev["end"] : cur["start"]].strip():
                prev["end"] = max(prev["end"], cur["end"])
            else:
                acc.append(dict(cur))
        merged_all.extend(acc)
    return _drop_crossing_spans(merged_all)


def _project_refs_onto_cleaned(
    refs: Sequence[int],
    raw_paras: Sequence[str],
    cleaned_text: str,
    styles_by_raw: dict[int, list[dict]],
) -> list[dict]:
    """Project emphasis spans from 1 or more raw paragraphs onto one cleaned paragraph."""
    if not cleaned_text or not refs:
        return []
    if len(refs) == 1:
        raw_idx = refs[0]
        if raw_idx not in styles_by_raw or not (0 <= raw_idx < len(raw_paras)):
            return []
        raw_text = str(raw_paras[raw_idx])
        if raw_text == cleaned_text:
            return list(styles_by_raw[raw_idx])
        return _project_spans_via_difflib(raw_text, cleaned_text, styles_by_raw[raw_idx])

    if not any(r in styles_by_raw for r in refs):
        return []
    projected: list[dict] = []
    cursor = 0
    for raw_idx in refs:
        if not (0 <= raw_idx < len(raw_paras)):
            continue
        raw_text = str(raw_paras[raw_idx])
        if not raw_text:
            continue
        raw_spans = styles_by_raw.get(raw_idx) or []
        pos = cleaned_text.find(raw_text, cursor)
        if pos >= 0:
            for sp in raw_spans:
                ns = pos + int(sp["start"])
                ne = pos + int(sp["end"])
                if 0 <= ns < ne <= len(cleaned_text):
                    item: dict[str, Any] = {"tag": sp["tag"], "start": ns, "end": ne}
                    if sp.get("source"):
                        item["source"] = sp["source"]
                    projected.append(item)
            cursor = pos + len(raw_text)
        else:
            # Fallback for minor cleanup edits (e.g. hyphen join or whitespace normalization).
            tail = cleaned_text[cursor:]
            sub_spans = _project_spans_via_difflib(raw_text, tail, raw_spans) if raw_spans else []
            for sp in sub_spans:
                projected.append({
                    **sp,
                    "start": cursor + sp["start"],
                    "end": cursor + sp["end"],
                })
            # Advance cursor conservatively if raw_text prefix/suffix matched
            probe = raw_text.rstrip("-").strip()
            if probe:
                p2 = cleaned_text.find(probe, cursor)
                if p2 >= 0:
                    cursor = p2 + len(probe)
    return _merge_adjacent_same_tag_spans(cleaned_text, projected)


def _normal(value: Any) -> str:
    return " ".join(str(value or "").split())


def segment_emphasis_map(state: dict) -> dict[int, list[dict]]:
    """Map current translation-unit segment indexes to their source emphasis spans."""
    if not isinstance(state, dict):
        return {}
    report = state.get("extraction_report") or {}
    raw_styles = report.get("inline_styles")
    if not isinstance(raw_styles, dict) or not raw_styles:
        return {}

    styles_by_raw: dict[int, list[dict]] = {}
    for key, value in raw_styles.items():
        try:
            idx = int(key)
        except (TypeError, ValueError):
            continue
        if isinstance(value, list) and value:
            cleaned = _drop_crossing_spans(value)
            if cleaned:
                styles_by_raw[idx] = cleaned
    if not styles_by_raw:
        return {}

    raw_paras = state.get("source_paras") or []
    cleaned_paras = state.get("source_paragraphs") or raw_paras
    paras = state.get("paras") or []
    cleanup = state.get("source_cleanup") or {}
    origins = cleanup.get("output_input_indices")
    if origins is None:
        origins = [[i] for i in range(len(cleaned_paras))]

    # Map cleaned paragraph index -> emphasis spans (supports 1:1, cleanup edits, and multi-para merges).
    styles_by_cleaned: dict[int, list[dict]] = {}
    for cleaned_idx, refs in enumerate(origins):
        if not isinstance(refs, list) or not refs:
            continue
        if not (0 <= cleaned_idx < len(cleaned_paras)):
            continue
        projected = _project_refs_onto_cleaned(
            refs, raw_paras, str(cleaned_paras[cleaned_idx]), styles_by_raw
        )
        if projected:
            styles_by_cleaned[cleaned_idx] = projected
    if not styles_by_cleaned:
        return {}

    meta = state.get("segmentation") or {}
    ranges = meta.get("paragraph_ranges") or []
    result: dict[int, list[dict]] = {}
    if isinstance(ranges, list) and ranges:
        for row in ranges:
            if not isinstance(row, dict):
                continue
            p_idx = row.get("paragraph_index")
            start = row.get("start")
            end = row.get("end")
            if p_idx not in styles_by_cleaned:
                continue
            if not isinstance(start, int) or not isinstance(end, int) or start >= end:
                continue
            p_spans = styles_by_cleaned[p_idx]
            p_text = str(cleaned_paras[p_idx])
            if end - start == 1 and 0 <= start < len(paras):
                seg_text = str(paras[start])
                if seg_text == p_text:
                    result[start] = list(p_spans)
                else:
                    proj = _project_spans_via_difflib(p_text, seg_text, p_spans)
                    if proj:
                        result[start] = proj
                continue
            # Sentence segmentation (or manual split): project paragraph spans onto each slice.
            separators = row.get("separators")
            cursor = 0
            valid_alignment = True
            slices: list[tuple[int, int, int]] = []
            for local_pos, seg_idx in enumerate(range(start, min(end, len(paras)))):
                seg_text = str(paras[seg_idx])
                if p_text[cursor:cursor + len(seg_text)] == seg_text:
                    slices.append((seg_idx, cursor, cursor + len(seg_text)))
                    cursor += len(seg_text)
                else:
                    found = p_text.find(seg_text, cursor)
                    if found >= 0 and not p_text[cursor:found].strip():
                        slices.append((seg_idx, found, found + len(seg_text)))
                        cursor = found + len(seg_text)
                    else:
                        valid_alignment = False
                        break
                if isinstance(separators, list) and local_pos < len(separators) and isinstance(separators[local_pos], str):
                    sep = separators[local_pos]
                    if p_text[cursor:cursor + len(sep)] == sep:
                        cursor += len(sep)
                elif local_pos + 1 < (end - start) and cursor < len(p_text) and p_text[cursor].isspace():
                    while cursor < len(p_text) and p_text[cursor].isspace():
                        cursor += 1
            if not valid_alignment:
                continue
            for seg_idx, seg_start, seg_end in slices:
                seg_text = str(paras[seg_idx])
                seg_spans: list[dict] = []
                for sp in p_spans:
                    ov_s = max(sp["start"], seg_start) - seg_start
                    ov_e = min(sp["end"], seg_end) - seg_start
                    while ov_s < ov_e and seg_text[ov_s].isspace():
                        ov_s += 1
                    while ov_e > ov_s and seg_text[ov_e - 1].isspace():
                        ov_e -= 1
                    if ov_s < ov_e:
                        item: dict[str, Any] = {"tag": sp["tag"], "start": ov_s, "end": ov_e}
                        if sp.get("source"):
                            item["source"] = sp["source"]
                        seg_spans.append(item)
                if seg_spans:
                    result[seg_idx] = _drop_crossing_spans(seg_spans)
        return result

    # Fallback when paragraph_ranges is absent and paras == cleaned_paras 1:1.
    if len(paras) == len(cleaned_paras):
        for idx, spans in styles_by_cleaned.items():
            if 0 <= idx < len(paras) and str(paras[idx]) == str(cleaned_paras[idx]):
                result[idx] = list(spans)
    return result


def segment_noteref_map(state: dict) -> dict[int, list[dict]]:
    """Map current translation-unit segment indexes to their confirmed source noteref spans."""
    if not isinstance(state, dict):
        return {}
    report = state.get("extraction_report") or {}
    raw_noterefs = report.get("inline_noterefs")
    if not isinstance(raw_noterefs, dict) or not raw_noterefs:
        return {}

    refs_by_raw: dict[int, list[dict]] = {}
    for key, value in raw_noterefs.items():
        try:
            idx = int(key)
        except (TypeError, ValueError):
            continue
        if not isinstance(value, list) or not value:
            continue
        valid = [
            {
                "label": str(item.get("label") or "*"),
                "start": int(item["start"]),
                "end": int(item["end"]),
                "in_sup": bool(item.get("in_sup")),
                "ref_key": str(item.get("ref_key") or ""),
            }
            for item in value
            if isinstance(item, dict)
            and isinstance(item.get("start"), int)
            and isinstance(item.get("end"), int)
            and not isinstance(item.get("start"), bool)
            and not isinstance(item.get("end"), bool)
            and 0 <= int(item["start"]) < int(item["end"])
        ]
        if valid:
            valid.sort(key=lambda item: item["start"])
            refs_by_raw[idx] = valid
    if not refs_by_raw:
        return {}

    raw_paras = state.get("source_paras") or []
    cleaned_paras = state.get("source_paragraphs") or raw_paras
    paras = state.get("paras") or []
    cleanup = state.get("source_cleanup") or {}
    origins = cleanup.get("output_input_indices")
    if origins is None:
        origins = [[i] for i in range(len(cleaned_paras))]

    refs_by_cleaned: dict[int, list[dict]] = {}
    for cleaned_idx, refs in enumerate(origins):
        if not isinstance(refs, list) or not refs or not (0 <= cleaned_idx < len(cleaned_paras)):
            continue
        cleaned_text = str(cleaned_paras[cleaned_idx])
        if len(refs) == 1:
            raw_idx = refs[0]
            if raw_idx in refs_by_raw and 0 <= raw_idx < len(raw_paras):
                raw_text = str(raw_paras[raw_idx])
                kept = (list(refs_by_raw[raw_idx]) if raw_text == cleaned_text else
                        _project_noterefs_via_difflib(raw_text, cleaned_text, refs_by_raw[raw_idx]))
                if kept:
                    refs_by_cleaned[cleaned_idx] = kept
            continue
        if not any(r in refs_by_raw for r in refs):
            continue
        projected: list[dict] = []
        cursor = 0
        for raw_idx in refs:
            if not (0 <= raw_idx < len(raw_paras)):
                continue
            raw_text = str(raw_paras[raw_idx])
            pos = cleaned_text.find(raw_text, cursor)
            if pos >= 0:
                for nr in refs_by_raw.get(raw_idx) or ():
                    ns = pos + nr["start"]
                    ne = pos + nr["end"]
                    if 0 <= ns < ne <= len(cleaned_text):
                        projected.append({**nr, "start": ns, "end": ne})
                cursor = pos + len(raw_text)
                continue
            # The cleanup that merged the paragraphs also changed this one a little.
            moved = _project_noterefs_via_difflib(
                raw_text, cleaned_text[cursor:], refs_by_raw.get(raw_idx) or ())
            moved = [{**nr, "start": cursor + nr["start"], "end": cursor + nr["end"]}
                     for nr in moved]
            projected.extend(moved)
            if moved:
                cursor = max(nr["end"] for nr in moved)
        if projected:
            projected.sort(key=lambda item: item["start"])
            refs_by_cleaned[cleaned_idx] = projected
    if not refs_by_cleaned:
        return {}

    meta = state.get("segmentation") or {}
    ranges = meta.get("paragraph_ranges") or []
    result: dict[int, list[dict]] = {}
    if isinstance(ranges, list) and ranges:
        for row in ranges:
            if not isinstance(row, dict):
                continue
            p_idx = row.get("paragraph_index")
            start = row.get("start")
            end = row.get("end")
            if p_idx not in refs_by_cleaned:
                continue
            if not isinstance(start, int) or not isinstance(end, int) or start >= end:
                continue
            p_refs = refs_by_cleaned[p_idx]
            p_text = str(cleaned_paras[p_idx])
            if end - start == 1 and 0 <= start < len(paras):
                if str(paras[start]) == p_text:
                    result[start] = list(p_refs)
                continue
            separators = row.get("separators")
            cursor = 0
            valid_alignment = True
            slices: list[tuple[int, int, int]] = []
            for local_pos, seg_idx in enumerate(range(start, min(end, len(paras)))):
                seg_text = str(paras[seg_idx])
                if p_text[cursor:cursor + len(seg_text)] == seg_text:
                    slices.append((seg_idx, cursor, cursor + len(seg_text)))
                    cursor += len(seg_text)
                else:
                    found = p_text.find(seg_text, cursor)
                    if found >= 0 and not p_text[cursor:found].strip():
                        slices.append((seg_idx, found, found + len(seg_text)))
                        cursor = found + len(seg_text)
                    else:
                        valid_alignment = False
                        break
                if isinstance(separators, list) and local_pos < len(separators) and isinstance(separators[local_pos], str):
                    sep = separators[local_pos]
                    if p_text[cursor:cursor + len(sep)] == sep:
                        cursor += len(sep)
                elif local_pos + 1 < (end - start) and cursor < len(p_text) and p_text[cursor].isspace():
                    while cursor < len(p_text) and p_text[cursor].isspace():
                        cursor += 1
            if not valid_alignment:
                continue
            for seg_idx, seg_start, seg_end in slices:
                seg_refs = [
                    {**nr, "start": nr["start"] - seg_start, "end": nr["end"] - seg_start}
                    for nr in p_refs
                    if nr["start"] >= seg_start and nr["end"] <= seg_end
                ]
                if seg_refs:
                    result[seg_idx] = seg_refs
        return result

    if len(paras) == len(cleaned_paras):
        for idx, items in refs_by_cleaned.items():
            if 0 <= idx < len(paras) and str(paras[idx]) == str(cleaned_paras[idx]):
                result[idx] = list(items)
    return result


def inject_source_markers_and_noterefs(
    text: str,
    emphasis_spans: Sequence[dict] = (),
    noteref_spans: Sequence[dict] = (),
) -> tuple[str, list[dict]]:
    """Inject partial emphasis markers (``⟦emK⟧…⟦/emK⟧``) and single-point noteref
    placeholders (``⟦fnK⟧``) into *text* for model input only.

    Whole-paragraph emphasis spans are NOT wrapped in markers.
    """
    if not text or (_MARKER_OPEN_CHAR in text or _MARKER_CLOSE_CHAR in text):
        return text, []
    _whole_tags, valid_em = split_whole_and_partial_spans(text, emphasis_spans)
    valid_fn: list[dict] = []
    used_fn: list[tuple[int, int]] = []
    for nr in sorted(
        (
            item for item in (noteref_spans or ())
            if isinstance(item, dict)
            and isinstance(item.get("start"), int)
            and isinstance(item.get("end"), int)
            and 0 <= int(item["start"]) < int(item["end"]) <= len(text)
        ),
        key=lambda item: int(item["start"]),
    ):
        s, e = int(nr["start"]), int(nr["end"])
        if any(not (e <= us or s >= ue) for us, ue in used_fn):
            continue
        # Skip emphasis spans that cross half-way across a noteref token
        used_fn.append((s, e))
        valid_fn.append(nr)

    if not valid_em and not valid_fn:
        return text, []

    safe_em = [
        sp for sp in valid_em
        if not any(
            (fs < sp["start"] < fe < sp["end"]) or (sp["start"] < fs < sp["end"] < fe)
            for fs, fe in used_fn
        )
    ]

    expected: list[dict] = []
    opens: dict[int, list[str]] = {}
    closes: dict[int, list[str]] = {}
    for ordinal, sp in enumerate(safe_em, 1):
        marker_id = f"{sp['tag']}{ordinal}"
        expected.append({"id": marker_id, "tag": sp["tag"]})
        opens.setdefault(sp["start"], []).append(marker_id)
        closes.setdefault(sp["end"], []).insert(0, marker_id)

    fn_repl: dict[int, tuple[int, str]] = {}
    for ordinal, nr in enumerate(valid_fn, 1):
        fn_id = f"fn{ordinal}"
        expected.append({
            "id": fn_id,
            "kind": "noteref",
            "label": str(nr.get("label") or "*"),
            "in_sup": bool(nr.get("in_sup")),
            "ref_key": str(nr.get("ref_key") or ""),
        })
        fn_repl[int(nr["start"])] = (int(nr["end"]), f"{_MARKER_OPEN_CHAR}{fn_id}{_MARKER_CLOSE_CHAR}")

    pieces: list[str] = []
    pos = 0
    while pos <= len(text):
        for mid in closes.get(pos, ()):
            pieces.append(f"{_MARKER_OPEN_CHAR}/{mid}{_MARKER_CLOSE_CHAR}")
        for mid in opens.get(pos, ()):
            pieces.append(f"{_MARKER_OPEN_CHAR}{mid}{_MARKER_CLOSE_CHAR}")
        if pos in fn_repl:
            end_pos, token = fn_repl[pos]
            pieces.append(token)
            pos = end_pos
            continue
        if pos < len(text):
            pieces.append(text[pos])
        pos += 1
    return "".join(pieces), expected


def inject_source_markers(text: str, spans: Sequence[dict]) -> tuple[str, list[dict]]:
    """Inject numbered paired emphasis markers into *text* for partial emphasis only.

    Whole-paragraph italic/bold spans are intentionally NOT wrapped in prompt
    markers — they are recorded in the side table and applied at export time.
    """
    if not text or not spans:
        return text, []
    if _MARKER_OPEN_CHAR in text or _MARKER_CLOSE_CHAR in text:
        return text, []
    _whole_tags, valid = split_whole_and_partial_spans(text, spans)
    if not valid:
        return text, []

    expected: list[dict] = []
    opens: dict[int, list[str]] = {}
    closes: dict[int, list[str]] = {}
    for ordinal, sp in enumerate(valid, 1):
        marker_id = f"{sp['tag']}{ordinal}"
        expected.append({"id": marker_id, "tag": sp["tag"]})
        opens.setdefault(sp["start"], []).append(marker_id)
        # Inner tags (higher ordinal) close before outer tags.
        closes.setdefault(sp["end"], []).insert(0, marker_id)

    pieces: list[str] = []
    for pos in range(len(text) + 1):
        for mid in closes.get(pos, ()):
            pieces.append(f"{_MARKER_OPEN_CHAR}/{mid}{_MARKER_CLOSE_CHAR}")
        for mid in opens.get(pos, ()):
            pieces.append(f"{_MARKER_OPEN_CHAR}{mid}{_MARKER_CLOSE_CHAR}")
        if pos < len(text):
            pieces.append(text[pos])
    return "".join(pieces), expected


def extract_target_markers(
    raw_target: str,
    expected_markers: Sequence[dict],
) -> tuple[str, list[dict], str | None, list[dict], str | None]:
    """Validate and strip both emphasis (``⟦emK⟧…⟦/emK⟧``) and noteref (``⟦fnK⟧``) markers.

    Returns ``(plain_target, emphasis_spans, emphasis_fallback, noteref_offsets, noteref_fallback)``.
    NEVER drops prose characters and NEVER leaves residual ``⟦...⟧`` markers.
    """
    raw = str(raw_target or "")
    if not expected_markers:
        return raw, [], None, [], None

    expected_em = {
        item["id"]: item["tag"]
        for item in expected_markers
        if isinstance(item, dict) and item.get("id") and item.get("kind") != "noteref"
    }
    expected_fn = {
        item["id"]: item
        for item in expected_markers
        if isinstance(item, dict) and item.get("id") and item.get("kind") == "noteref"
    }
    plain_parts: list[str] = []
    plain_len = 0
    stack: list[tuple[str, str, int, int]] = []
    seen_em_ids: set[str] = set()
    seen_fn_ids: set[str] = set()
    em_spans: list[tuple[int, dict]] = []
    fn_offsets: list[dict] = []
    open_seq = 0
    em_reason: str | None = None
    fn_reason: str | None = None

    cursor = 0
    for match in _ANY_MARKER_RE.finditer(raw):
        start, end = match.span()
        if start > cursor:
            chunk = raw[cursor:start]
            if _MARKER_OPEN_CHAR in chunk or _MARKER_CLOSE_CHAR in chunk:
                if expected_em:
                    em_reason = em_reason or "malformed_marker"
                if expected_fn:
                    fn_reason = fn_reason or "malformed_noteref_marker"
                chunk = chunk.replace(_MARKER_OPEN_CHAR, "").replace(_MARKER_CLOSE_CHAR, "")
            plain_parts.append(chunk)
            plain_len += len(chunk)
        cursor = end

        token = match.group(0)
        fn_match = _VALID_NOTEREF_RE.fullmatch(token)
        if fn_match is not None:
            fn_id = f"fn{fn_match.group(1)}"
            if fn_id not in expected_fn:
                if expected_fn:
                    fn_reason = fn_reason or "unknown_noteref_marker"
                continue
            if fn_id in seen_fn_ids:
                fn_reason = fn_reason or "duplicate_noteref_marker"
                continue
            seen_fn_ids.add(fn_id)
            meta = expected_fn[fn_id]
            fn_offsets.append({
                "id": fn_id,
                "offset": plain_len,
                "label": str(meta.get("label") or "*"),
                "in_sup": bool(meta.get("in_sup")),
                "ref_key": str(meta.get("ref_key") or ""),
            })
            continue

        valid_match = _VALID_MARKER_RE.fullmatch(token)
        if valid_match is None:
            if expected_em:
                em_reason = em_reason or "unknown_marker"
            if expected_fn:
                fn_reason = fn_reason or "unknown_noteref_marker"
            continue
        closing = bool(valid_match.group(1))
        tag = valid_match.group(2)
        marker_id = f"{tag}{valid_match.group(3)}"
        if marker_id not in expected_em or expected_em[marker_id] != tag:
            if expected_em:
                em_reason = em_reason or "unknown_marker"
            continue
        if not closing:
            if marker_id in seen_em_ids:
                em_reason = em_reason or "duplicate_marker"
                continue
            seen_em_ids.add(marker_id)
            open_seq += 1
            stack.append((marker_id, tag, plain_len, open_seq))
        else:
            if not stack or stack[-1][0] != marker_id:
                em_reason = em_reason or "mismatched_or_crossed_marker"
                continue
            _mid, _tag, span_start, seq = stack.pop()
            em_spans.append((seq, {"tag": _tag, "start": span_start, "end": plain_len}))

    if cursor < len(raw):
        tail = raw[cursor:]
        if _MARKER_OPEN_CHAR in tail or _MARKER_CLOSE_CHAR in tail:
            if expected_em:
                em_reason = em_reason or "malformed_marker"
            if expected_fn:
                fn_reason = fn_reason or "malformed_noteref_marker"
            tail = tail.replace(_MARKER_OPEN_CHAR, "").replace(_MARKER_CLOSE_CHAR, "")
        plain_parts.append(tail)

    plain_target = "".join(plain_parts)

    # Finalize emphasis spans
    out_em_spans: list[dict] = []
    if expected_em:
        if em_reason is None:
            if stack:
                em_reason = "unclosed_marker"
            elif seen_em_ids != set(expected_em):
                em_reason = "missing_marker"
        if em_reason is None:
            cleaned_spans: list[dict] = []
            for _seq, sp in sorted(em_spans, key=lambda item: item[0]):
                s, e = sp["start"], sp["end"]
                while s < e and plain_target[s].isspace():
                    s += 1
                while e > s and plain_target[e - 1].isspace():
                    e -= 1
                if s >= e:
                    em_reason = "empty_marker_span"
                    cleaned_spans = []
                    break
                cleaned_spans.append({"tag": sp["tag"], "start": s, "end": e})
            if em_reason is None:
                out_em_spans = _drop_crossing_spans(cleaned_spans)

    # Finalize noteref offsets
    out_fn_offsets: list[dict] = []
    if expected_fn:
        if fn_reason is None and seen_fn_ids != set(expected_fn):
            fn_reason = "missing_noteref_marker"
        if fn_reason is None:
            out_fn_offsets = [
                item for item in fn_offsets
                if 0 <= int(item["offset"]) <= len(plain_target)
            ]
        else:
            out_fn_offsets = []

    return plain_target, out_em_spans, em_reason, out_fn_offsets, fn_reason


def extract_target_emphasis(
    raw_target: str,
    expected_markers: Sequence[dict],
) -> tuple[str, list[dict], str | None]:
    """Validate and strip emphasis markers from *raw_target* (backwards-compatible wrapper)."""
    plain, spans, reason, _fn, _fn_reason = extract_target_markers(raw_target, expected_markers)
    return plain, spans, reason


def prepare_batch_sources(
    state: dict,
    to_translate: Sequence[tuple[int, str]],
    offset: int,
) -> tuple[list[str], dict[int, list[dict]]]:
    """Return ``(prompt_texts, expected_by_local_index)`` for one translation batch.

    Whole-paragraph italic/bold styles are NOT injected as prompt markers; they
    are passed in ``expected_by_local_index`` as ``{"tag": ..., "whole": True}``
    entries so ``apply_batch_targets`` records them on the pair side-table.
    Confirmed footnote references receive single-point ``⟦fnK⟧`` placeholders.
    """
    seg_map = segment_emphasis_map(state)
    noteref_map = segment_noteref_map(state)
    if not seg_map and not noteref_map:
        return [src for _i, src in to_translate], {}
    prompt_texts: list[str] = []
    expected_by_local: dict[int, list[dict]] = {}
    for local_i, src in to_translate:
        global_i = offset + local_i
        spans = seg_map.get(global_i) or ()
        fn_spans = noteref_map.get(global_i) or ()
        if spans or fn_spans:
            whole_tags, partial_spans = split_whole_and_partial_spans(src, spans)
            entries: list[dict] = [{"tag": t, "whole": True} for t in whole_tags]
            if partial_spans or fn_spans:
                marked, expected = inject_source_markers_and_noterefs(src, partial_spans, fn_spans)
                entries.extend(expected)
                prompt_texts.append(marked)
            else:
                prompt_texts.append(src)
            if entries:
                expected_by_local[local_i] = entries
            continue
        prompt_texts.append(src)
    return prompt_texts, expected_by_local


def apply_batch_targets(
    batch_pairs: list,
    to_translate: Sequence[tuple[int, str]],
    targets: Sequence[str],
    *,
    expected_by_local: dict[int, list[dict]],
    empty_target_local_indexes: set[int],
    tm_conflict_references: dict[int, dict],
    preserve_lines: bool,
    clean_xml_fn,
    generated_pair_fn,
) -> None:
    """Populate *batch_pairs* from model targets, extracting & stripping inline emphasis and noterefs."""
    batch_marker_ids = sorted({
        item["id"]
        for items in (expected_by_local or {}).values()
        for item in (items or ())
        if isinstance(item, dict) and item.get("id")
    })
    for (i, src), raw_tgt in zip(to_translate, targets):
        cleaned_raw = clean_xml_fn(raw_tgt)
        raw_expected = expected_by_local.get(i) or []
        whole_tags = [
            str(item["tag"])
            for item in raw_expected
            if isinstance(item, dict) and item.get("whole") and str(item.get("tag") or "") in EMPHASIS_TAGS
        ]
        marker_expected = [
            item for item in raw_expected
            if isinstance(item, dict) and item.get("id")
        ]
        em_expected = [item for item in marker_expected if item.get("kind") != "noteref"]
        fn_expected = [item for item in marker_expected if item.get("kind") == "noteref"]
        if marker_expected:
            plain_tgt, spans, fallback_reason, fn_offsets, fn_fallback = extract_target_markers(
                cleaned_raw, marker_expected
            )
        elif batch_marker_ids:
            plain_tgt = strip_injected_markers(cleaned_raw, batch_marker_ids, source=src)
            spans, fallback_reason, fn_offsets, fn_fallback = [], None, [], None
        else:
            plain_tgt, spans, fallback_reason, fn_offsets, fn_fallback = cleaned_raw, [], None, [], None
        pair = generated_pair_fn(src, plain_tgt, preserve_lines=preserve_lines)
        final_target = pair.get("target") or ""
        if whole_tags:
            pair["whole_paragraph_styles"] = whole_tags
        if spans:
            pair["inline_styles"] = spans
            pair["inline_styles_hash"] = target_text_hash(final_target)
        elif fallback_reason:
            pair["inline_styles_fallback"] = {
                "reason": fallback_reason,
                "expected_count": len(em_expected),
            }
        if fn_offsets:
            lead = len(plain_tgt) - len(plain_tgt.lstrip())
            adj_fn = [
                {
                    **item,
                    "offset": max(0, min(len(final_target), int(item["offset"]) - lead)),
                }
                for item in fn_offsets
            ]
            pair["inline_noterefs"] = adj_fn
            pair["inline_noterefs_hash"] = target_text_hash(final_target)
        elif fn_fallback:
            pair["inline_noterefs_fallback"] = {
                "reason": fn_fallback,
                "expected_count": len(fn_expected),
            }
        if i in empty_target_local_indexes:
            pair["empty_target_retry_exhausted"] = True
        if i in tm_conflict_references:
            pair.update(
                tm_context_conflict=True,
                tm_match="context_conflict",
                tm_review_reason="same_source_different_context",
            )
        batch_pairs[i] = pair


def valid_pair_noterefs(pair: dict, target_text: str) -> list[dict]:
    """Return validated noteref insertion offsets for *pair* if hash matches *target_text*."""
    raw = pair.get("inline_noterefs")
    if not isinstance(raw, list) or not raw:
        return []
    stored_hash = str(pair.get("inline_noterefs_hash") or "")
    if stored_hash and stored_hash != target_text_hash(target_text):
        return []
    out: list[dict] = []
    for item in raw:
        if (
            isinstance(item, dict)
            and isinstance(item.get("offset"), int)
            and not isinstance(item.get("offset"), bool)
            and 0 <= int(item["offset"]) <= len(target_text)
        ):
            out.append(dict(item))
    return out


def project_split_pair_styles(current: dict, left: dict, right: dict) -> None:
    """Re-project *current*'s validated target emphasis spans onto *left* and *right* split pairs."""
    for part in (left, right):
        part.pop("inline_styles", None)
        part.pop("inline_styles_hash", None)
        part.pop("inline_styles_fallback", None)
        part.pop("whole_paragraph_styles", None)

    whole_tags = [
        str(t) for t in (current.get("whole_paragraph_styles") or ())
        if str(t) in EMPHASIS_TAGS
    ]
    if whole_tags:
        left["whole_paragraph_styles"] = list(whole_tags)
        right["whole_paragraph_styles"] = list(whole_tags)

    old_target = str(current.get("target") or "")
    spans, _fb = valid_pair_spans(current, old_target)
    if not spans:
        return

    left_target = str(left.get("target") or "")
    right_target = str(right.get("target") or "")
    if not left_target and not right_target:
        return

    def _slice_spans(seg_text: str, seg_start: int, seg_end: int) -> list[dict]:
        out: list[dict] = []
        for sp in spans:
            ov_s = max(sp["start"], seg_start) - seg_start
            ov_e = min(sp["end"], seg_end) - seg_start
            while ov_s < ov_e and seg_text[ov_s].isspace():
                ov_s += 1
            while ov_e > ov_s and seg_text[ov_e - 1].isspace():
                ov_e -= 1
            if ov_s < ov_e:
                out.append({"tag": sp["tag"], "start": ov_s, "end": ov_e})
        return _drop_crossing_spans(out)

    # Exact substring partition fast path (handles normal splits cleanly, including boundary clipping)
    left_pos = old_target.find(left_target) if left_target else -1
    right_pos = (
        old_target.find(right_target, left_pos + len(left_target))
        if (left_pos >= 0 and right_target)
        else (old_target.rfind(right_target) if right_target else -1)
    )
    if left_target:
        if left_pos >= 0:
            left_spans = _slice_spans(left_target, left_pos, left_pos + len(left_target))
        else:
            left_spans = _project_spans_via_difflib(old_target, left_target, spans)
        if left_spans:
            left["inline_styles"] = left_spans
            left["inline_styles_hash"] = target_text_hash(left_target)
    if right_target:
        if right_pos >= 0:
            right_spans = _slice_spans(right_target, right_pos, right_pos + len(right_target))
        else:
            right_spans = _project_spans_via_difflib(old_target, right_target, spans)
        if right_spans:
            right["inline_styles"] = right_spans
            right["inline_styles_hash"] = target_text_hash(right_target)


def project_merge_pair_styles(current: dict, following: dict, merged: dict) -> None:
    """Re-project *current* and *following* validated emphasis spans onto *merged* pair."""
    merged.pop("inline_styles", None)
    merged.pop("inline_styles_hash", None)
    merged.pop("inline_styles_fallback", None)
    merged.pop("whole_paragraph_styles", None)

    merged_target = str(merged.get("target") or "")
    if not merged_target:
        return

    raw_left = str(current.get("target") or "")
    raw_right = str(following.get("target") or "")
    norm_left = raw_left.replace("\r\n", "\n").strip()
    norm_right = raw_right.replace("\r\n", "\n").strip()

    left_whole = [
        str(t) for t in (current.get("whole_paragraph_styles") or ())
        if str(t) in EMPHASIS_TAGS
    ]
    right_whole = [
        str(t) for t in (following.get("whole_paragraph_styles") or ())
        if str(t) in EMPHASIS_TAGS
    ]

    def _shifted_spans(pair: dict, raw_text: str, norm_text: str, base_offset: int) -> list[dict]:
        spans, _fb = valid_pair_spans(pair, raw_text)
        if not spans or not norm_text:
            return []
        clean_raw = raw_text.replace("\r\n", "\n")
        lead = len(clean_raw) - len(clean_raw.lstrip())
        out: list[dict] = []
        for sp in spans:
            s = base_offset + max(0, sp["start"] - lead)
            e = base_offset + min(len(norm_text), sp["end"] - lead)
            if 0 <= s < e <= len(merged_target):
                out.append({"tag": sp["tag"], "start": s, "end": e})
        return out

    combined: list[dict] = []
    if left_whole and left_whole == right_whole:
        merged["whole_paragraph_styles"] = list(left_whole)
    else:
        if left_whole and norm_left:
            for tag in left_whole:
                combined.append({"tag": tag, "start": 0, "end": len(norm_left)})
        if right_whole and norm_right:
            right_off = len(norm_left) + (1 if norm_left and norm_right else 0)
            for tag in right_whole:
                combined.append({"tag": tag, "start": right_off, "end": right_off + len(norm_right)})

    combined.extend(_shifted_spans(current, raw_left, norm_left, 0))
    right_offset = len(norm_left) + (1 if norm_left and norm_right else 0)
    combined.extend(_shifted_spans(following, raw_right, norm_right, right_offset))

    cleaned = _drop_crossing_spans(combined)
    if cleaned:
        merged["inline_styles"] = cleaned
        merged["inline_styles_hash"] = target_text_hash(merged_target)


def valid_pair_spans(pair: dict, target_text: str) -> tuple[list[dict], str | None]:
    """Return validated emphasis spans for *pair* or a fallback reason."""
    raw_spans = pair.get("inline_styles")
    if isinstance(raw_spans, list) and raw_spans:
        stored_hash = str(pair.get("inline_styles_hash") or "")
        if stored_hash and stored_hash != target_text_hash(target_text):
            return [], "edited_after_translation"
        valid = _drop_crossing_spans(
            s for s in raw_spans
            if isinstance(s, dict)
            and isinstance(s.get("start"), int)
            and isinstance(s.get("end"), int)
            and 0 <= s["start"] < s["end"] <= len(target_text)
        )
        if valid:
            return valid, None
        return [], "invalid_saved_spans"
    fb = pair.get("inline_styles_fallback")
    if isinstance(fb, dict) and fb.get("reason"):
        return [], str(fb["reason"])
    return [], None


_INDEX_LOCATOR_RE = re.compile(
    r"^(?:\d{1,5}(?:\s*[-–—]\s*\d{1,5})?(?:[a-z]|ff?\.?)?|"
    r"[ivxlcdm]{1,6}(?:\s*[-–—]\s*[ivxlcdm]{1,6})?|"
    r"\d+(?:\.\d+)+)$",
    re.IGNORECASE,
)


def _find_index_sequence_spans(
    text: str,
    locators: Sequence[str],
    occupied: list[tuple[int, int]],
) -> list[tuple[int, int]] | None:
    """Match an ordered sequence of index page/section locators (e.g. ``1, 2, 3``) in *text*.

    Returns the exact list of ``(start, end)`` spans only when EVERY locator in
    the sequence matches left-to-right on alphanumeric word boundaries without
    overlapping *occupied*.  Never guesses partial or out-of-order matches.
    """
    if not text or not locators:
        return None
    occupied_starts = {os_ for os_, _oe in occupied}
    occupied_ends = {oe_ for _os, oe_ in occupied}
    local_occ = list(occupied)
    matched: list[tuple[int, int]] = []
    cursor = 0
    for raw_loc in locators:
        needle = str(raw_loc or "").strip()
        if not needle:
            return None
        need_left = needle[0].isascii() and needle[0].isalnum()
        need_right = needle[-1].isascii() and needle[-1].isalnum()
        found_span: tuple[int, int] | None = None
        for m in re.finditer(re.escape(needle), text[cursor:]):
            s = cursor + m.start()
            e = cursor + m.end()
            if any(not (e <= os_ or s >= oe_) for os_, oe_ in local_occ):
                continue
            if need_left and s > 0 and s not in occupied_ends:
                prev_ch = text[s - 1]
                if prev_ch.isascii() and prev_ch.isalnum():
                    continue
            if need_right and e < len(text) and e not in occupied_starts:
                next_ch = text[e]
                if next_ch.isascii() and next_ch.isalnum():
                    continue
            found_span = (s, e)
            break
        if found_span is None:
            return None
        matched.append(found_span)
        local_occ.append(found_span)
        occupied_starts.add(found_span[0])
        occupied_ends.add(found_span[1])
        cursor = found_span[1]
    return matched


def _find_inline_link_span(
    text: str,
    link_text: str,
    occupied: list[tuple[int, int]],
) -> tuple[int, int] | None:
    """Return the unique non-overlapping match of *link_text* in *text*, or None.

    Enforces ASCII alphanumeric word boundaries (treating adjacent occupied
    footnote/link spans as valid boundaries) and refuses single-character
    matches so prose characters are never mis-linked.
    """
    needle = str(link_text or "").strip()
    if len(needle) <= 1:
        return None
    need_left = needle[0].isascii() and needle[0].isalnum()
    need_right = needle[-1].isascii() and needle[-1].isalnum()
    occupied_starts = {os_ for os_, _oe in occupied}
    occupied_ends = {oe_ for _os, oe_ in occupied}
    matches: list[tuple[int, int]] = []
    for m in re.finditer(re.escape(needle), text):
        s, e = m.span()
        if any(not (e <= os_ or s >= oe_) for os_, oe_ in occupied):
            continue
        if need_left and s > 0 and s not in occupied_ends:
            prev_ch = text[s - 1]
            if prev_ch.isascii() and prev_ch.isalnum():
                continue
        if need_right and e < len(text) and e not in occupied_starts:
            next_ch = text[e]
            if next_ch.isascii() and next_ch.isalnum():
                continue
        matches.append((s, e))
    return matches[0] if len(matches) == 1 else None


def render_inline_markup(
    shown: str,
    *,
    emphasis_spans: Sequence[dict],
    noterefs: Sequence[dict],
    backlinks: Sequence[dict],
    markup_fn,
    stats_out: dict | None = None,
    inline_links: Sequence[dict] = (),
    inline_link_stats: dict | None = None,
) -> str:
    """Render *shown* with inline emphasis, inline hyperlinks, and footnote links as valid XHTML."""
    from .epub_footnotes import _BACKLINK_GLYPHS, _BARE_ALNUM_RE, _find_backlink_span, _find_noteref_span
    from html import escape

    replacements: list[tuple[int, int, str]] = []
    insertions: dict[int, list[str]] = {}
    occupied: list[tuple[int, int]] = []
    prepends: list[str] = []
    appends: list[str] = []
    appended_noterefs = 0

    for nr in noterefs:
        label = str(nr.get("label") or "*").strip() or "*"
        anchor_id = escape(str(nr["anchor_id"]), quote=True)
        href = escape(str(nr["href"]), quote=True)
        inner_label = escape(label)
        if nr.get("in_sup") or _BARE_ALNUM_RE.match(label) or label in {"*", "†", "‡"}:
            inner = f"<sup>{inner_label}</sup>"
        else:
            inner = inner_label
        insert_offset = nr.get("insert_offset")
        if (
            isinstance(insert_offset, int)
            and not isinstance(insert_offset, bool)
            and 0 <= insert_offset <= len(shown)
        ):
            tag = (
                f'<a id="{anchor_id}" class="noteref" epub:type="noteref" '
                f'role="doc-noteref" href="{href}">{inner}</a>'
            )
            insertions.setdefault(insert_offset, []).append(tag)
            continue
        span = _find_noteref_span(shown, label, occupied=occupied)
        if span is not None:
            tag = (
                f'<a id="{anchor_id}" class="noteref" epub:type="noteref" '
                f'role="doc-noteref" href="{href}">{inner}</a>'
            )
            occupied.append(span)
            replacements.append((span[0], span[1], tag))
        else:
            tag = (
                f'<a id="{anchor_id}" class="noteref noteref-appended" epub:type="noteref" '
                f'role="doc-noteref" href="{href}">{inner}</a>'
            )
            appends.append(tag)
            appended_noterefs += 1
    if stats_out is not None:
        stats_out["appended_noterefs"] = int(stats_out.get("appended_noterefs") or 0) + appended_noterefs

    for bl in backlinks:
        label = str(bl.get("label") or "↩").strip() or "↩"
        href = escape(str(bl["href"]), quote=True)
        tag = (
            f'<a class="footnote-backlink" epub:type="backlink" '
            f'role="doc-backlink" href="{href}">{escape(label)}</a>'
        )
        span = _find_backlink_span(
            shown,
            label,
            at_start=bool(bl.get("at_start")),
            at_end=bool(bl.get("at_end")),
            occupied=occupied,
        )
        if span is not None:
            occupied.append(span)
            replacements.append((span[0], span[1], tag))
        elif bl.get("at_start") and not bl.get("at_end") and label.lower() not in _BACKLINK_GLYPHS:
            prepends.append(tag + " ")
        else:
            appends.append(" " + tag)

    inline_in_place = 0
    inline_inferred = 0
    il_list = [
        il for il in (inline_links or ())
        if isinstance(il, dict) and str(il.get("href") or "").strip()
    ]
    index_matched_spans: dict[int, tuple[int, int]] = {}
    # Detect index-entry multi-page locator groups (e.g. "Alpha, 1, 2, 3")
    internal_locator_indices = [
        idx for idx, il in enumerate(il_list)
        if il.get("kind") == "internal"
        and _INDEX_LOCATOR_RE.match(str(il.get("text") or "").strip())
    ]
    if len(internal_locator_indices) >= 2:
        seq_spans = _find_index_sequence_spans(
            shown,
            [str(il_list[idx].get("text") or "").strip() for idx in internal_locator_indices],
            occupied,
        )
        if seq_spans is not None:
            for idx, sp in zip(internal_locator_indices, seq_spans):
                index_matched_spans[idx] = sp

    for idx, il in enumerate(il_list):
        href_raw = str(il.get("href") or "").strip()
        href = escape(href_raw, quote=True)
        link_text = str(il.get("text") or "").strip()
        raw_title = str(il.get("title") or "").strip()
        span = index_matched_spans.get(idx)
        if span is None:
            span = _find_inline_link_span(shown, link_text, occupied)
        if span is not None:
            title_attr = f' title="{escape(raw_title, quote=True)}"' if raw_title else ""
            tag = f'<a href="{href}"{title_attr}>{markup_fn(shown[span[0]:span[1]])}</a>'
            occupied.append(span)
            replacements.append((span[0], span[1], tag))
            inline_in_place += 1
        else:
            tooltip = raw_title or link_text
            title_attr = f' title="{escape(tooltip, quote=True)}"' if tooltip else ""
            tag = f'<a class="inline-link-appended" href="{href}"{title_attr}>↗</a>'
            appends.append(tag)
            inline_inferred += 1
            if inline_link_stats is not None:
                details = inline_link_stats.setdefault("inferred_details", [])
                details.append({
                    "href": href_raw,
                    "original_text": link_text,
                    "placement": "paragraph_end_inferred",
                })
    if inline_link_stats is not None:
        inline_link_stats["in_place"] = int(inline_link_stats.get("in_place") or 0) + inline_in_place
        inline_link_stats["inferred"] = int(inline_link_stats.get("inferred") or 0) + inline_inferred

    replacements.sort(key=lambda item: item[0])

    # Drop any emphasis span that crosses halfway across an atomic link replacement.
    safe_spans: list[dict] = []
    for sp in _drop_crossing_spans(emphasis_spans):
        s, e = sp["start"], sp["end"]
        if e > len(shown):
            continue
        if any((rs < s < re_ < e) or (s < rs < e < re_) for rs, re_, _ in replacements):
            continue
        safe_spans.append(sp)

    opens: dict[int, list[str]] = {}
    closes: dict[int, list[str]] = {}
    for sp in safe_spans:
        opens.setdefault(sp["start"], []).append(sp["tag"])
        closes.setdefault(sp["end"], []).insert(0, sp["tag"])

    repl_by_start = {rs: (re_, html_tag) for rs, re_, html_tag in replacements}
    boundaries = sorted(
        {0, len(shown)}
        | set(opens)
        | set(closes)
        | set(insertions)
        | {rs for rs, _re, _t in replacements}
        | {re_ for _rs, re_, _t in replacements}
    )

    pieces: list[str] = list(prepends)
    active_repl_end = -1
    for idx, pos in enumerate(boundaries):
        if pos < active_repl_end:
            continue
        for tag in closes.get(pos, ()):
            pieces.append(f"</{tag}>")
        for html_ins in insertions.get(pos, ()):
            pieces.append(html_ins)
        for tag in opens.get(pos, ()):
            pieces.append(f"<{tag}>")
        if pos in repl_by_start:
            re_, html_tag = repl_by_start[pos]
            pieces.append(html_tag)
            active_repl_end = re_
            continue
        if idx + 1 < len(boundaries):
            nxt = boundaries[idx + 1]
            if nxt > pos:
                pieces.append(markup_fn(shown[pos:nxt]))
    pieces.extend(appends)
    return "".join(pieces)
