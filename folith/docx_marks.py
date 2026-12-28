"""Deterministic superscript note-mark placement for DOCX exports.

PDF ingestion strips raised footnote/endnote reference marks from translatable
text and stores them in ``marks`` (``block['marks']`` -> ``segment_source_marks``
-> ``pair['marks']``).  When a book uses chapter endnotes (the common academic
layout), fabricating Word page-bottom footnotes would invent mismatched footer
notes and break per-chapter numbering.  This module therefore restores marks as
inline Word superscript runs (``w:vertAlign w:val="superscript"``) while:

* deduplicating marks that a translator or reviewer already wrote into the
  target as ``〔n〕``, ``<sup>n</sup>`` or standalone Unicode superscript digits;
* never confusing normal baseline body digits (years, amounts, section numbers,
  page numbers) or math/SI exponents (``m²``, ``x²``, ``10⁶``) with note marks;
* anchoring mid-sentence, after-quote, parenthetical, multi-mark, cross-page,
  and word-order-shifted marks using deterministic structural signals;
* leaving documents without marks untouched.
"""
from __future__ import annotations

from difflib import SequenceMatcher
import re
from typing import Any, Mapping, Sequence

_SUPERSCRIPT_TO_ASCII = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹", "0123456789")
_UNICODE_SUP_RE = re.compile(r"[⁰¹²³⁴⁵⁶⁷⁸⁹]{1,3}")
_BRACKET_MARK_RE = re.compile(r"〔\s*(\d{1,3})\s*〕")
_HTML_SUP_RE = re.compile(r"<sup\b[^>]*>\s*(\d{1,3})\s*</sup>", re.IGNORECASE)

# Short math/SI bases immediately before a Unicode superscript digit indicate an
# exponent (e.g. ``m²``, ``km²``, ``cm³``, ``x²``, ``10⁶``), not a note mark.
_EXPONENT_BASES = frozenset({
    "m", "cm", "mm", "km", "dm", "um", "nm", "ft", "in", "yd", "mi", "sq",
    "kg", "g", "mg", "s", "ms", "h", "hz", "khz", "mhz", "ghz",
    "a", "b", "c", "d", "e", "f", "i", "j", "k", "n", "p", "q", "r", "t",
    "u", "v", "w", "x", "y", "z",
})

# Opening/closing quote pairs for matching quoted spans across languages.
_QUOTE_OPEN_TO_CLOSE = {
    "“": "”",
    "‘": "’",
    "「": "」",
    "『": "』",
    "«": "»",
}
_CLOSING_QUOTES = frozenset({"”", "’", "」", "』", "»", '"', "'"})
_SENTENCE_END_CHARS = frozenset({".", "!", "?", "。", "！", "？"})
_CLAUSE_BOUNDARY_CHARS = frozenset({
    ",", ";", ":", ".", "!", "?", "，", "；", "：", "。", "！", "？",
    "”", "’", "」", "』", "»", ")", "）", "]", "】", "—", "–",
})
_CLOSING_PUNCT_TRAIL = frozenset({
    ".", "!", "?", ",", ";", ":", "。", "！", "？", "，", "；", "：",
    "”", "’", "」", "』", "»", ")", "）", "]", "】", '"', "'",
})
_NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)*")
_ASCII_TOKEN_RE = re.compile(r"[A-Za-zÀ-ÖØ-öø-ÿ][A-Za-zÀ-ÖØ-öø-ÿ'-]{2,}")


def _mark_text(mark: Mapping[str, Any]) -> str:
    return str(mark.get("text") or "").strip()


def _is_exponent_context(text: str, start: int) -> bool:
    """True when the Unicode superscript at ``start`` follows a digit or unit/variable."""
    if start <= 0:
        return False
    prev = text[start - 1]
    if prev.isdigit() or prev in {"°", "℃", "%", "％", ")", "]"}:
        # ``10⁶`` or ``(a+b)²`` is mathematical; ``(see note)¹`` in prose uses
        # a multi-letter word before ``)`` so only treat ``)`` as math when a
        # digit or single-letter variable precedes it.
        if prev in {")", "]"}:
            inner = text[:start - 1].rstrip()
            if not inner or (not inner[-1].isdigit() and len(re.findall(r"[A-Za-z]+$", inner)) == 1
                             and re.findall(r"[A-Za-z]+$", inner)[0].casefold() not in _EXPONENT_BASES):
                return False
        else:
            return True
    if "α" <= prev <= "ω" or "Α" <= prev <= "Ω":
        return True
    if prev.isascii() and prev.isalpha():
        left = start - 1
        while left > 0 and text[left - 1].isascii() and text[left - 1].isalpha():
            left -= 1
        word = text[left:start]
        return word.casefold() in _EXPONENT_BASES
    return False


def _existing_mark_candidates(text: str, source: str) -> dict[str, list[tuple[int, int, str]]]:
    """Locate unambiguous note-mark notations already written in ``text``.

    Only notations absent from ``source`` qualify, so a literal ``〔1〕`` or
    ``<sup>2</sup>`` or ``m²`` belonging to the original prose is left alone.
    Baseline digits (years, amounts, section numbers, page numbers) are never
    returned.
    """
    candidates: dict[str, list[tuple[int, int, str]]] = {}

    def record(label: str, start: int, end: int, raw: str, *, check_source_literal: bool = True) -> None:
        if check_source_literal and raw in source:
            return
        candidates.setdefault(label, []).append((start, end, raw))

    for match in _BRACKET_MARK_RE.finditer(text):
        record(match.group(1), match.start(), match.end(), match.group(0))
    for match in _HTML_SUP_RE.finditer(text):
        record(match.group(1), match.start(), match.end(), match.group(0))
    for match in _UNICODE_SUP_RE.finditer(text):
        if _is_exponent_context(text, match.start()):
            continue
        raw = match.group(0)
        label = raw.translate(_SUPERSCRIPT_TO_ASCII)
        # Skip if the exact same superscript run sits in the same non-note
        # context in source (e.g. a genuine math/chemical symbol copied through).
        if raw in source:
            continue
        record(label, match.start(), match.end(), raw, check_source_literal=False)

    for items in candidates.values():
        items.sort(key=lambda item: item[0])
    return candidates


def _resolve_raw_block_offset(
    mark: Mapping[str, Any],
    source: str,
    source_spans: Sequence[Mapping[str, Any]] | None,
    blocks_by_id: Mapping[str, Mapping[str, Any]] | None,
) -> int | None:
    """Resolve a mark's character offset inside ``source``."""
    explicit = mark.get("source_offset")
    if isinstance(explicit, int) and not isinstance(explicit, bool):
        return max(0, min(explicit, len(source)))

    text_offset = mark.get("text_offset")
    if not isinstance(text_offset, int) or isinstance(text_offset, bool):
        return None

    block_id = mark.get("block_id")
    if source_spans and block_id:
        matching_spans = [
            sp for sp in source_spans
            if isinstance(sp, Mapping) and sp.get("block_id") == block_id
            and isinstance(sp.get("char_start"), int)
            and isinstance(sp.get("char_end"), int)
        ]
        if matching_spans:
            chosen = matching_spans[0]
            for sp in matching_spans:
                if sp["char_start"] <= text_offset <= sp["char_end"]:
                    chosen = sp
                    break
            c_start, c_end = chosen["char_start"], chosen["char_end"]
            rel = max(0, min(text_offset - c_start, c_end - c_start))
            if len(source_spans) == 1 and c_end - c_start == len(source):
                return rel
            if blocks_by_id:
                chunk_parts = []
                owner_slice = None
                cursor = 0
                for sp in source_spans:
                    bid = sp.get("block_id")
                    blk = blocks_by_id.get(bid) or {}
                    btxt = str(blk.get("text") or "")
                    cs, ce = sp.get("char_start"), sp.get("char_end")
                    if btxt and isinstance(cs, int) and isinstance(ce, int) and 0 <= cs <= ce <= len(btxt):
                        part = btxt[cs:ce]
                    else:
                        part = ""
                    if chunk_parts and part:
                        cursor += 1
                    start_pos = cursor
                    if part:
                        chunk_parts.append(part)
                        cursor += len(part)
                    if sp is chosen and part:
                        owner_slice = (start_pos, cursor)
                if owner_slice is not None:
                    joined = " ".join(chunk_parts)
                    target_pos = owner_slice[0] + rel
                    if joined == source:
                        return max(0, min(target_pos, len(source)))
                    matches = SequenceMatcher(
                        None, joined, source, autojunk=False).get_matching_blocks()
                    mapped = _map_offset(matches, target_pos, len(source))
                    if mapped is not None:
                        return mapped

    # Simulated/legacy mark with a bare text_offset directly on the segment.
    if 0 <= text_offset <= len(source) and not (
        source_spans and any(
            isinstance(sp.get("char_start"), int) and sp.get("char_start") > 0
            for sp in source_spans if isinstance(sp, Mapping)
        )
    ):
        return text_offset
    return None


def _map_offset(matches, pos: int, limit: int) -> int | None:
    best_before = None
    best_after = None
    for a, b, size in matches:
        if size <= 0:
            continue
        if a <= pos <= a + size:
            return max(0, min(b + (pos - a), limit))
        if a + size < pos:
            best_before = b + size
        elif a > pos and best_after is None:
            best_after = b
    if best_before is not None:
        return max(0, min(best_before, limit))
    if best_after is not None:
        return max(0, min(best_after, limit))
    return None


def _quote_closings(text: str) -> list[int]:
    """End offsets (exclusive) right after top-level closing quotes in ``text``."""
    closings: list[int] = []
    stack: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        # Handle doubled straight/curly quotes used as nested inner quotes (e.g. ‘‘deviant’’).
        if ch in {"‘", "’"} and i + 1 < n and text[i + 1] == ch:
            i += 2
            continue
        if ch in _QUOTE_OPEN_TO_CLOSE:
            stack.append(_QUOTE_OPEN_TO_CLOSE[ch])
            i += 1
            continue
        if ch in _CLOSING_QUOTES:
            # Skip ASCII apostrophe inside a contraction or possessive (don't, Weber's, citizens').
            if ch in {"'", "’"}:
                prev_alpha = i > 0 and text[i - 1].isalpha()
                next_alpha = i + 1 < n and text[i + 1].isalpha()
                if prev_alpha and next_alpha:
                    i += 1
                    continue
                if ch == "’" and prev_alpha and not stack:
                    i += 1
                    continue
            if stack and ch == stack[-1]:
                stack.pop()
                if not stack:
                    closings.append(i + 1)
            elif not stack and ch in {'"', "'"}:
                # Straight quotes toggle open/close.
                stack.append(ch)
            elif ch == "”" or ch == "’":
                # Stray closing quote (e.g. continuation from previous segment).
                closings.append(i + 1)
        i += 1
    return closings


def _close_offsets(text: str, chars: frozenset[str] | set[str]) -> list[int]:
    return [idx + 1 for idx, ch in enumerate(text) if ch in chars]


def _nearest_boundary(text: str, approx: int, *, min_pos: int = 0) -> int:
    """Snap ``approx`` to the nearest safe punctuation boundary without splitting words."""
    n = len(text)
    approx = max(min_pos, min(approx, n))
    if approx >= n:
        return n
    candidates = [idx + 1 for idx, ch in enumerate(text) if ch in _CLAUSE_BOUNDARY_CHARS and idx + 1 >= min_pos]
    if candidates:
        # Advance past trailing closing quotes/brackets paired with punctuation.
        snapped = []
        for pos in candidates:
            end = pos
            while end < n and text[end] in _CLOSING_PUNCT_TRAIL:
                end += 1
            snapped.append(end)
        best = min(snapped, key=lambda pos: (abs(pos - approx), -pos))
        # Use the punctuation boundary when reasonably close; otherwise stay at a word edge.
        if abs(best - approx) <= max(18, round(n * 0.22)):
            return best
    # Do not split inside an ASCII word or digit sequence.
    pos = approx
    if 0 < pos < n and text[pos - 1].isascii() and text[pos].isascii() and text[pos - 1].isalnum() and text[pos].isalnum():
        while pos < n and text[pos].isascii() and text[pos].isalnum():
            pos += 1
    return max(min_pos, min(pos, n))


def _clause_end_after(text: str, start: int) -> int:
    """Advance from ``start`` to the end of its immediate phrase/clause if punctuation is close."""
    n = len(text)
    end = max(0, min(start, n))
    # Skip any immediately attached trailing punctuation/quotes.
    if end < n and text[end] in _CLOSING_PUNCT_TRAIL:
        while end < n and text[end] in _CLOSING_PUNCT_TRAIL:
            end += 1
        return end
    return end


def _glossary_pairs(glossary: Sequence[Mapping[str, Any]] | None) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for entry in glossary or ():
        if not isinstance(entry, Mapping):
            continue
        src = str(entry.get("source") or "").strip()
        tgt = str(entry.get("preferred") or entry.get("target") or "").strip()
        if src and tgt:
            pairs.append((src, tgt))
    return pairs


def _anchor_token_position(
    source: str,
    target: str,
    src_offset: int,
    glossary: Sequence[Mapping[str, Any]] | None,
    min_pos: int,
) -> int | None:
    """Anchor a mark to a unique token immediately preceding ``src_offset`` in ``target``.

    Handles word-order shifts across translation (e.g. ``In 1998, Smith¹ argued...``
    -> ``史密斯¹在1998年认为……`` when ``Smith -> 史密斯`` is in the glossary or
    ``Smith`` / a unique number / acronym stays in the target).
    """
    before = source[:src_offset].rstrip()
    before_stripped = before.rstrip(".,;:!?\"'”’)]}» ")
    if not before_stripped:
        return None
    tail_window = before_stripped[max(0, len(before_stripped) - 36):]

    # 1. Unique glossary term right at the end before the mark.
    for g_src, g_tgt in _glossary_pairs(glossary):
        if tail_window.casefold().endswith(g_src.casefold()):
            if source.casefold().count(g_src.casefold()) == 1 and target.count(g_tgt) == 1:
                pos = target.find(g_tgt)
                if pos >= 0 and pos + len(g_tgt) >= min_pos:
                    return _clause_end_after(target, pos + len(g_tgt))

    # 2. Unique ASCII name/word right before the mark that survived verbatim in target.
    ascii_matches = list(_ASCII_TOKEN_RE.finditer(tail_window))
    if ascii_matches:
        last = ascii_matches[-1]
        if last.end() == len(tail_window):
            token = last.group(0)
            if (len(re.findall(rf"\b{re.escape(token)}\b", source, re.I)) == 1
                    and len(re.findall(rf"(?<![A-Za-z]){re.escape(token)}(?![A-Za-z])", target, re.I)) == 1):
                m = re.search(rf"(?<![A-Za-z]){re.escape(token)}(?![A-Za-z])", target, re.I)
                if m and m.end() >= min_pos:
                    return _clause_end_after(target, m.end())

    # 3. Unique number immediately before the mark (matching plain or comma-stripped digits).
    num_matches = list(_NUMBER_RE.finditer(tail_window))
    if num_matches:
        last = num_matches[-1]
        if tail_window[last.end():].strip(" )]}\"'”’年%％") == "":
            raw_num = last.group(0)
            norm_num = raw_num.replace(",", "")
            src_nums = [m.group(0).replace(",", "") for m in _NUMBER_RE.finditer(source)]
            tgt_hits = [m for m in _NUMBER_RE.finditer(target) if m.group(0).replace(",", "") == norm_num]
            if src_nums.count(norm_num) == 1 and len(tgt_hits) == 1:
                end = tgt_hits[0].end()
                # If the source mark followed a closing parenthesis containing the number, advance to `）`.
                if before.endswith((")", "]")):
                    close_pos = next((i + 1 for i in range(end, min(len(target), end + 16))
                                      if target[i] in {")", "）", "]", "】"}), None)
                    if close_pos is not None:
                        end = close_pos
                if end >= min_pos:
                    return _clause_end_after(target, end)
    return None


def _target_insert_offset(
    source: str,
    target: str,
    src_offset: int | None,
    *,
    glossary: Sequence[Mapping[str, Any]] | None = None,
    min_pos: int = 0,
) -> int:
    """Compute a deterministic target offset for a mark missing from ``target``."""
    n_tgt = len(target)
    end_pos = len(target.rstrip())
    if src_offset is None or not source:
        return max(min_pos, end_pos)

    src_trimmed_len = len(source.rstrip())
    # End-of-sentence / end-of-segment mark.
    if src_offset >= src_trimmed_len or not source[src_offset:].strip():
        return max(min_pos, end_pos)

    before = source[:src_offset].rstrip()
    last_ch = before[-1:] if before else ""
    src_ratio = src_offset / max(1, src_trimmed_len)
    approx = round(src_ratio * end_pos)

    # 1. Immediately after a closing quote (possibly followed by sentence punctuation).
    quote_core = before.rstrip(".,;:!? ")
    after_quote = (last_ch in _CLOSING_QUOTES) or (
        last_ch in {".", ",", ";", ":", "!", "?"} and bool(quote_core) and quote_core[-1] in _CLOSING_QUOTES
    )
    if after_quote:
        src_closings = _quote_closings(source)
        tgt_closings = _quote_closings(target)
        if src_closings and len(src_closings) == len(tgt_closings):
            quote_end = len(quote_core)
            ordinal = min(range(len(src_closings)), key=lambda i: abs(src_closings[i] - quote_end))
            pos = tgt_closings[ordinal]
            # Include sentence-ending punctuation immediately following the quote.
            if last_ch in {".", ",", ";", ":", "!", "?"}:
                while pos < end_pos and target[pos] in {"。", "，", "；", "：", "！", "？", ".", ",", ";", ":", "!", "?"}:
                    pos += 1
            if pos >= min_pos:
                return pos

    # 2. Immediately after a closing parenthesis/bracket (optionally followed by punctuation).
    paren_core = before.rstrip(".,;:!? ")
    if paren_core.endswith((")", "]")):
        src_parens = _close_offsets(source, {")", "]"})
        tgt_parens = _close_offsets(target, {")", "）", "]", "】"})
        if src_parens and len(src_parens) == len(tgt_parens):
            ordinal = min(range(len(src_parens)), key=lambda i: abs(src_parens[i] - len(paren_core)))
            pos = tgt_parens[ordinal]
            if last_ch in {".", ",", ";", ":", "!", "?"}:
                while pos < end_pos and target[pos] in {"。", "，", "；", "：", "！", "？", ".", ",", ";", ":", "!", "?"}:
                    pos += 1
            if pos >= min_pos:
                return pos

    # 3. Direct anchor on a unique preceding glossary term / verbatim name / number
    # (survives translation word-order reordering).
    anchored = _anchor_token_position(source, target, src_offset, glossary, min_pos)
    if anchored is not None:
        return anchored

    # 4. Matching sentence/question/exclamation/colon/semicolon boundary ordinal.
    punct_groups = (
        ({".", "。"}, {".", "。"}),
        ({"?", "？"}, {"?", "？"}),
        ({"!", "！"}, {"!", "！"}),
        ({":", "："}, {":", "："}),
        ({";", "；"}, {";", "；"}),
    )
    for src_chars, tgt_chars in punct_groups:
        if last_ch in src_chars:
            src_bounds = _close_offsets(source, src_chars)
            tgt_bounds = _close_offsets(target, tgt_chars)
            if src_bounds and len(src_bounds) == len(tgt_bounds):
                ordinal = min(range(len(src_bounds)), key=lambda i: abs(src_bounds[i] - len(before)))
                pos = tgt_bounds[ordinal]
                while pos < end_pos and target[pos] in _CLOSING_PUNCT_TRAIL:
                    pos += 1
                if pos >= min_pos:
                    return pos

    # 5. Nearest clause boundary closest to the source relative position.
    return _nearest_boundary(target[:end_pos], approx, min_pos=min_pos)


def plan_mark_edits(
    source: str,
    target: str,
    marks: Sequence[Mapping[str, Any]] | None,
    *,
    is_source_column: bool = False,
    source_spans: Sequence[Mapping[str, Any]] | None = None,
    blocks_by_id: Mapping[str, Mapping[str, Any]] | None = None,
    glossary: Sequence[Mapping[str, Any]] | None = None,
) -> tuple[list[tuple[int, int, str]], dict[str, int]]:
    """Return sorted ``(start, end, mark_text)`` edits and placement statistics.

    Each edit has ``start == end`` for a fresh insertion, or ``start < end``
    when upgrading an existing ``〔n〕`` / ``<sup>n</sup>`` / Unicode superscript
    in place (preventing duplicates).
    """
    valid_marks = [
        mark for mark in (marks or ())
        if isinstance(mark, Mapping) and _mark_text(mark)
    ]
    stats = {"source_marks": len(valid_marks), "inserted": 0, "deduplicated": 0}
    if not valid_marks:
        return [], stats

    source_text = str(source or "")
    target_text = str(target or "")
    # Empty target must stay empty (never fabricate a floating superscript).
    if not is_source_column and not target_text.strip():
        return [], stats

    if is_source_column:
        edits: list[tuple[int, int, str]] = []
        existing = _existing_mark_candidates(target_text, source="")
        used: set[tuple[int, int]] = set()
        for mark in valid_marks:
            label = _mark_text(mark)
            # Only deduplicate explicit tags/brackets/unicode superscripts that
            # already sit inside the source string (rare legacy text).
            hit = None
            for cand in existing.get(label, ()):
                span = (cand[0], cand[1])
                if span not in used:
                    hit = cand
                    break
            if hit is not None:
                used.add((hit[0], hit[1]))
                edits.append((hit[0], hit[1], label))
                stats["deduplicated"] += 1
                continue
            offset = _resolve_raw_block_offset(mark, target_text, source_spans, blocks_by_id)
            if offset is None:
                offset = len(target_text.rstrip())
            edits.append((offset, offset, label))
            stats["inserted"] += 1
        edits.sort(key=lambda item: (item[0], item[1]))
        return edits, stats

    existing = _existing_mark_candidates(target_text, source_text)
    used_existing: set[tuple[int, int]] = set()
    edits = []
    pending: list[tuple[int, str, int | None]] = []

    for order, mark in enumerate(valid_marks):
        label = _mark_text(mark)
        hit = None
        for cand in existing.get(label, ()):
            span = (cand[0], cand[1])
            if span not in used_existing:
                hit = cand
                break
        if hit is not None:
            used_existing.add((hit[0], hit[1]))
            edits.append((hit[0], hit[1], label))
            stats["deduplicated"] += 1
            continue
        src_offset = _resolve_raw_block_offset(mark, source_text, source_spans, blocks_by_id)
        pending.append((order, label, src_offset))

    min_pos = 0
    for _order, label, src_offset in pending:
        pos = _target_insert_offset(
            source_text, target_text, src_offset,
            glossary=glossary, min_pos=min_pos,
        )
        # Never land inside an existing replacement span (would split 〔n〕).
        for s_pos, e_pos, _ in edits:
            if s_pos < pos < e_pos:
                pos = e_pos
        edits.append((pos, pos, label))
        min_pos = pos
        stats["inserted"] += 1

    # Preserve insertion order for ties at the same offset.
    indexed = list(enumerate(edits))
    indexed.sort(key=lambda pair: (pair[1][0], pair[1][1], pair[0]))
    return [item for _i, item in indexed], stats


def document_blocks_by_id(state: Mapping[str, Any] | None) -> dict[str, Mapping[str, Any]]:
    if not isinstance(state, Mapping):
        return {}
    doc_ir = (state.get("extraction_report") or {}).get("document_ir") or {}
    return {
        b["block_id"]: b
        for b in (doc_ir.get("blocks") or ())
        if isinstance(b, Mapping) and b.get("block_id")
    }


def pair_marks_and_spans(
    pair: Mapping[str, Any],
    segment_index: int | None,
    state: Mapping[str, Any] | None,
) -> tuple[list[Mapping[str, Any]], list[Mapping[str, Any]]]:
    """Read marks and source spans for a pair, matching ``pdfrender/layout.py``."""
    raw_marks = pair.get("marks")
    if raw_marks is None and isinstance(state, Mapping) and segment_index is not None:
        marks_by_seg = state.get("segment_source_marks") or []
        raw_marks = marks_by_seg[segment_index] if 0 <= segment_index < len(marks_by_seg) else []
    marks = [m for m in (raw_marks or ()) if isinstance(m, Mapping)]

    raw_spans = pair.get("source_spans")
    if raw_spans is None and isinstance(state, Mapping) and segment_index is not None:
        spans_by_seg = state.get("segment_source_spans") or []
        raw_spans = spans_by_seg[segment_index] if 0 <= segment_index < len(spans_by_seg) else []
    spans = [s for s in (raw_spans or ()) if isinstance(s, Mapping)]
    return marks, spans


def render_segments_with_marks(
    text: str,
    edits: Sequence[tuple[int, int, str]],
    style_spans: Sequence[tuple[int, int, str]] | None = None,
) -> list[tuple[str, str | None, bool]]:
    """Build ordered ``(chunk_text, style_type, is_superscript)`` tuples.

    Composes cleanly with ``_colored_cell`` spans so annotation highlighting
    (rare/domain/hard) and superscript note marks never corrupt each other.
    """
    n = len(text)
    style_map: list[tuple[int, int, str]] = list(style_spans or ())

    def style_at(pos: int) -> str | None:
        for s, e, atype in style_map:
            if s <= pos < e:
                return atype
        return None

    # Separate in-place replacements (s < e) and zero-width insertions (s == e).
    replacements = sorted([e for e in edits if e[0] < e[1]], key=lambda item: (item[0], item[1]))
    inserts_by_pos: dict[int, list[str]] = {}
    for s, e, label in edits:
        if s == e:
            inserts_by_pos.setdefault(max(0, min(s, n)), []).append(label)

    # Collect every cut position in [0, n].
    cuts: set[int] = {0, n}
    for s, e, _ in replacements:
        cuts.add(max(0, min(s, n)))
        cuts.add(max(0, min(e, n)))
    for s, e, _ in style_map:
        cuts.add(max(0, min(s, n)))
        cuts.add(max(0, min(e, n)))
    for pos in inserts_by_pos:
        cuts.add(pos)

    ordered = sorted(cuts)
    rep_by_range: dict[tuple[int, int], list[str]] = {}
    covered: list[tuple[int, int]] = []
    for s, e, label in replacements:
        cs, ce = max(0, min(s, n)), max(0, min(e, n))
        rep_by_range.setdefault((cs, ce), []).append(label)
        covered.append((cs, ce))

    output: list[tuple[str, str | None, bool]] = []
    emitted_rep: set[tuple[int, int]] = set()
    for idx, pos in enumerate(ordered):
        for label in inserts_by_pos.get(pos, ()):
            output.append((label, None, True))
        if idx + 1 >= len(ordered):
            break
        nxt = ordered[idx + 1]
        if nxt <= pos:
            continue
        # Check if [pos, nxt) sits inside an in-place replacement range.
        owner = next(((cs, ce) for cs, ce in covered if cs <= pos and nxt <= ce), None)
        if owner is not None:
            if owner not in emitted_rep:
                emitted_rep.add(owner)
                for label in rep_by_range[owner]:
                    output.append((label, None, True))
            continue
        chunk = text[pos:nxt]
        if chunk:
            output.append((chunk, style_at(pos), False))
    return output
