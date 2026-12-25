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

import hashlib
import re
from typing import Any, Sequence

EMPHASIS_TAGS = frozenset({"em", "i", "strong", "b"})

_MARKER_OPEN_CHAR = "⟦"
_MARKER_CLOSE_CHAR = "⟧"
_VALID_MARKER_RE = re.compile(r"⟦(/?)(em|i|strong|b)(\d+)⟧")
_ANY_MARKER_RE = re.compile(r"⟦/?[A-Za-z0-9_:-]{0,24}⟧")

EMPHASIS_SYSTEM_RULE = (
    "仅当待翻译段落中出现成对样式标记（如 ⟦em1⟧…⟦/em1⟧、⟦strong1⟧…⟦/strong1⟧）时，"
    "请在译文对应词句外原样成对保留相同标记；不要增删、改名、交叉嵌套或拆散标记。"
)


def target_text_hash(text: Any) -> str:
    """Short stable fingerprint used to detect manual edits after emphasis extraction."""
    raw = str(text or "").encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def has_emphasis_markers(text: Any) -> bool:
    """Whether *text* carries any injected inline emphasis marker."""
    raw = str(text or "")
    return _MARKER_OPEN_CHAR in raw and bool(_VALID_MARKER_RE.search(raw))


def strip_emphasis_markers(text: Any) -> str:
    """Remove all well-formed and malformed inline emphasis markers without losing prose."""
    raw = str(text or "")
    if _MARKER_OPEN_CHAR not in raw and _MARKER_CLOSE_CHAR not in raw:
        return raw
    cleaned = _ANY_MARKER_RE.sub("", raw)
    return cleaned.replace(_MARKER_OPEN_CHAR, "").replace(_MARKER_CLOSE_CHAR, "")


def extract_marker_ids(text: Any) -> list[str]:
    """Return distinct injected emphasis marker ids (e.g. ``['em1', 'strong2']``) present in *text*."""
    raw = str(text or "")
    if _MARKER_OPEN_CHAR not in raw:
        return []
    return list(dict.fromkeys(f"{m.group(2)}{m.group(3)}" for m in _VALID_MARKER_RE.finditer(raw)))


def strip_injected_markers(
    text: Any,
    marker_ids: Sequence[str] = (),
    *,
    source: Any = "",
) -> str:
    """Strip injected emphasis markers from *text*, leaving sources with literal ⟦ ⟧ untouched."""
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
    return _VALID_MARKER_RE.sub("", cleaned)


def normalize_styled_chunks(chunks: Sequence[tuple[str, tuple[tuple[int, str], ...]]]) -> tuple[str, list[dict]]:
    """Collapse whitespace identically to ``_html_paragraphs`` and emit clean emphasis spans.

    Each item in *chunks* is ``(raw_text, active_stack)`` where ``active_stack``
    is a tuple of ``(span_id, tag)`` pairs from outermost to innermost.
    """
    out_chars: list[str] = []
    span_bounds: dict[tuple[int, str], list[int]] = {}
    in_space = True  # strips leading whitespace automatically

    for raw_text, stack in chunks:
        if not raw_text:
            continue
        for ch in raw_text:
            if ch.isspace():
                if not in_space:
                    out_chars.append(" ")
                    in_space = True
            else:
                pos = len(out_chars)
                out_chars.append(ch)
                in_space = False
                for entry in stack:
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
    for (_span_id, tag), (start, end) in ordered:
        if tag not in EMPHASIS_TAGS:
            continue
        s = max(0, min(start, total_len))
        e = max(0, min(end, total_len))
        while s < e and normalized[s].isspace():
            s += 1
        while e > s and normalized[e - 1].isspace():
            e -= 1
        if s < e:
            spans.append({"tag": tag, "start": s, "end": e})
    return normalized, _drop_crossing_spans(spans)


def _drop_crossing_spans(spans: Sequence[dict]) -> list[dict]:
    """Keep only valid, properly-nested emphasis spans (outer before inner)."""
    ordered = sorted(
        (
            {"tag": str(s["tag"]), "start": int(s["start"]), "end": int(s["end"])}
            for s in spans
            if isinstance(s, dict)
            and str(s.get("tag") or "") in EMPHASIS_TAGS
            and isinstance(s.get("start"), int)
            and isinstance(s.get("end"), int)
            and not isinstance(s.get("start"), bool)
            and not isinstance(s.get("end"), bool)
            and int(s["start"]) >= 0
            and int(s["end"]) > int(s["start"])
        ),
        key=lambda item: (item["start"], -item["end"]),
    )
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

    # Map cleaned paragraph index -> emphasis spans only when 1:1 and text matches.
    styles_by_cleaned: dict[int, list[dict]] = {}
    for cleaned_idx, refs in enumerate(origins):
        if not isinstance(refs, list) or len(refs) != 1:
            continue
        raw_idx = refs[0]
        if raw_idx not in styles_by_raw:
            continue
        if (0 <= raw_idx < len(raw_paras)
                and 0 <= cleaned_idx < len(cleaned_paras)
                and str(raw_paras[raw_idx]) == str(cleaned_paras[cleaned_idx])):
            styles_by_cleaned[cleaned_idx] = styles_by_raw[raw_idx]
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
                if str(paras[start]) == p_text:
                    result[start] = list(p_spans)
                continue
            # Sentence segmentation: project paragraph spans onto each sentence slice.
            separators = row.get("separators")
            cursor = 0
            valid_alignment = True
            slices: list[tuple[int, int, int]] = []
            for local_pos, seg_idx in enumerate(range(start, min(end, len(paras)))):
                seg_text = str(paras[seg_idx])
                if p_text[cursor:cursor + len(seg_text)] != seg_text:
                    valid_alignment = False
                    break
                slices.append((seg_idx, cursor, cursor + len(seg_text)))
                cursor += len(seg_text)
                if isinstance(separators, list) and local_pos < len(separators) and isinstance(separators[local_pos], str):
                    cursor += len(separators[local_pos])
                elif local_pos + 1 < (end - start) and cursor < len(p_text) and p_text[cursor] == " ":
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
                        seg_spans.append({"tag": sp["tag"], "start": ov_s, "end": ov_e})
                if seg_spans:
                    result[seg_idx] = _drop_crossing_spans(seg_spans)
        return result

    # Fallback when paragraph_ranges is absent and paras == cleaned_paras 1:1.
    if len(paras) == len(cleaned_paras):
        for idx, spans in styles_by_cleaned.items():
            if 0 <= idx < len(paras) and str(paras[idx]) == str(cleaned_paras[idx]):
                result[idx] = list(spans)
    return result


def inject_source_markers(text: str, spans: Sequence[dict]) -> tuple[str, list[dict]]:
    """Inject numbered paired emphasis markers into *text* for model input only."""
    if not text or not spans:
        return text, []
    if _MARKER_OPEN_CHAR in text or _MARKER_CLOSE_CHAR in text:
        return text, []
    valid = _drop_crossing_spans(
        s for s in spans if 0 <= int(s["start"]) < int(s["end"]) <= len(text)
    )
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


def extract_target_emphasis(
    raw_target: str,
    expected_markers: Sequence[dict],
) -> tuple[str, list[dict], str | None]:
    """Validate and strip emphasis markers from *raw_target*.

    Returns ``(plain_target, spans, fallback_reason)``.
    - ``plain_target`` NEVER drops prose characters and NEVER retains ``⟦...⟧``.
    - ``spans`` is non-empty only when every expected marker is properly paired,
      validly nested, and wraps non-empty translated text.
    """
    raw = str(raw_target or "")
    if not expected_markers:
        return raw, [], None

    expected_map = {item["id"]: item["tag"] for item in expected_markers}
    plain_parts: list[str] = []
    plain_len = 0
    stack: list[tuple[str, str, int, int]] = []
    seen_ids: set[str] = set()
    spans: list[tuple[int, dict]] = []
    open_seq = 0
    reason: str | None = None

    cursor = 0
    for match in _ANY_MARKER_RE.finditer(raw):
        start, end = match.span()
        if start > cursor:
            chunk = raw[cursor:start]
            if _MARKER_OPEN_CHAR in chunk or _MARKER_CLOSE_CHAR in chunk:
                reason = reason or "malformed_marker"
                chunk = chunk.replace(_MARKER_OPEN_CHAR, "").replace(_MARKER_CLOSE_CHAR, "")
            plain_parts.append(chunk)
            plain_len += len(chunk)
        cursor = end

        token = match.group(0)
        valid_match = _VALID_MARKER_RE.fullmatch(token)
        if valid_match is None:
            reason = reason or "unknown_marker"
            continue
        closing = bool(valid_match.group(1))
        tag = valid_match.group(2)
        marker_id = f"{tag}{valid_match.group(3)}"
        if marker_id not in expected_map or expected_map[marker_id] != tag:
            reason = reason or "unknown_marker"
            continue
        if not closing:
            if marker_id in seen_ids:
                reason = reason or "duplicate_marker"
                continue
            seen_ids.add(marker_id)
            open_seq += 1
            stack.append((marker_id, tag, plain_len, open_seq))
        else:
            if not stack or stack[-1][0] != marker_id:
                reason = reason or "mismatched_or_crossed_marker"
                continue
            _mid, _tag, span_start, seq = stack.pop()
            spans.append((seq, {"tag": _tag, "start": span_start, "end": plain_len}))

    if cursor < len(raw):
        tail = raw[cursor:]
        if _MARKER_OPEN_CHAR in tail or _MARKER_CLOSE_CHAR in tail:
            reason = reason or "malformed_marker"
            tail = tail.replace(_MARKER_OPEN_CHAR, "").replace(_MARKER_CLOSE_CHAR, "")
        plain_parts.append(tail)

    plain_target = "".join(plain_parts)
    if reason is not None:
        return plain_target, [], reason
    if stack:
        return plain_target, [], "unclosed_marker"
    if seen_ids != set(expected_map):
        return plain_target, [], "missing_marker"

    cleaned_spans: list[dict] = []
    for _seq, sp in sorted(spans, key=lambda item: item[0]):
        s, e = sp["start"], sp["end"]
        while s < e and plain_target[s].isspace():
            s += 1
        while e > s and plain_target[e - 1].isspace():
            e -= 1
        if s >= e:
            return plain_target, [], "empty_marker_span"
        cleaned_spans.append({"tag": sp["tag"], "start": s, "end": e})

    return plain_target, _drop_crossing_spans(cleaned_spans), None


def prepare_batch_sources(
    state: dict,
    to_translate: Sequence[tuple[int, str]],
    offset: int,
) -> tuple[list[str], dict[int, list[dict]]]:
    """Return ``(prompt_texts, expected_by_local_index)`` for one translation batch.

    When no segment in *to_translate* carries inline emphasis, ``prompt_texts``
    equals the original plain texts and ``expected_by_local_index`` is empty.
    """
    seg_map = segment_emphasis_map(state)
    if not seg_map:
        return [src for _i, src in to_translate], {}
    prompt_texts: list[str] = []
    expected_by_local: dict[int, list[dict]] = {}
    for local_i, src in to_translate:
        spans = seg_map.get(offset + local_i)
        if spans:
            marked, expected = inject_source_markers(src, spans)
            if expected:
                prompt_texts.append(marked)
                expected_by_local[local_i] = expected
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
    """Populate *batch_pairs* from model targets, extracting & stripping inline emphasis."""
    batch_marker_ids = sorted({
        item["id"]
        for items in (expected_by_local or {}).values()
        for item in (items or ())
        if isinstance(item, dict) and item.get("id")
    })
    for (i, src), raw_tgt in zip(to_translate, targets):
        cleaned_raw = clean_xml_fn(raw_tgt)
        expected = expected_by_local.get(i) or []
        if expected:
            plain_tgt, spans, fallback_reason = extract_target_emphasis(cleaned_raw, expected)
        elif batch_marker_ids:
            plain_tgt = strip_injected_markers(cleaned_raw, batch_marker_ids, source=src)
            spans, fallback_reason = [], None
        else:
            plain_tgt, spans, fallback_reason = cleaned_raw, [], None
        pair = generated_pair_fn(src, plain_tgt, preserve_lines=preserve_lines)
        if spans:
            pair["inline_styles"] = spans
            pair["inline_styles_hash"] = target_text_hash(pair.get("target") or "")
        elif fallback_reason:
            pair["inline_styles_fallback"] = {
                "reason": fallback_reason,
                "expected_count": len(expected),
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
    for il in inline_links or ():
        href_raw = str(il.get("href") or "").strip()
        if not href_raw:
            continue
        href = escape(href_raw, quote=True)
        link_text = str(il.get("text") or "").strip()
        raw_title = str(il.get("title") or "").strip()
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
