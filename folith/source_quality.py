"""Deterministic source-admission checks for OCR output.

The PDF cleaner is allowed to repair text, but it must not turn an isolated
OCR fragment into a translation request.  This module is deliberately a
conservative quarantine gate: it never deletes source text and it never tries
to guess a replacement.  It only identifies short, structurally suspicious
items so the translation stage can keep them as source text and require a
human source check.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Sequence

from .textual import has_textual_content


VERSION = 4

_LETTER_RUN_RE = re.compile(r"[^\W\d_]+")
_WORD_RE = re.compile(r"[A-Za-z]+(?:['\u2019\u2013\u2014-][A-Za-z]+)?")
_TERMINAL_RE = re.compile(r"[.!?\u2026:;»\u201d\u2019\"'\-]+$")
_SPACED_DASH_RE = re.compile(
    r"\b[A-Za-z]{1,4}\s+-\s+[A-Za-z]{1,4}\b"
)
#: Mathematical notation.  Segments cut out of a displayed formula (a
#: subscript, a symbol run, the closing bracket of a vector) carry operators,
#: Greek letters, letterlike symbols or private-use glyphs used as fallback
#: math fonts.  Prose dashes/quotes are deliberately absent: they also occur in
#: ordinary OCR fragments, so they cannot prove a formula.  An ASCII hyphen is
#: only math when it indexes a variable (``l-1``), never as a spaced dash.
_FORMULA_SYMBOL_RE = re.compile(
    r"[=<>+*/^_·⋅×÷±≈≠≤≥"
    r"\u0370-\u03ff\u2070-\u209f\u2100-\u214f\u2200-\u22ff"
    r"\u27c0-\u27ef\u2a00-\u2aff\ue000-\uf8ff]"
)
_FORMULA_INDEX_RE = re.compile(r"[A-Za-z0-9]-\d")
#: A bare formula token: a short variable, subscript numeral or operator cell.
_BARE_FORMULA_TOKEN_RE = re.compile(
    r"(?:[\d.,;:()\[\]{}<>+\-*/=^_·⋅ℓ]{1,6}|[^\W\d_]{1,2}|\d{1,4})"
)
_OPEN_FORMULA_TAIL_RE = re.compile(r"(?:[=+\-*/^_<>≤≥·⋅×÷−])\s*$")
_IDENTIFIER_RE = re.compile(
    r"^(?:@\S+|(?:https?://|www\.)\S+|\S+@\S+|[A-Za-z0-9.-]+\.\w{2,})$",
    re.IGNORECASE,
)
_ALPHANUM_FRAGMENT_RE = re.compile(r"^(?:\d+[^\W\d_]+|[^\W\d_]+\d+)[^\W_]*$")
_MODEL_DESIGNATION_RE = re.compile(r"^[A-Za-z]{1,4}-\d{1,4}(?:-[A-Za-z0-9]+)?$")
_BROKEN_GLYPH_RE = re.compile(r"[�\ue000-\uf8ff]")
_ORPHAN_NOISE_RE = re.compile(r"(?<!\S)[|¦_~]{2,}(?!\S)")
_BRACKETS = ("()", "[]", "{}", "（）", "【】", "〔〕", "［］", "｛｝", "「」", "『』", "《》", "〈〉")
_TITLE_PARTICLES = {
    "a", "an", "the", "and", "but", "or", "for", "nor", "on", "at",
    "to", "from", "by", "of", "in", "with", "as", "is", "it", "its",
    "into", "over", "out", "up", "down", "off", "be", "are", "was",
    "were", "been", "being", "via", "than", "so", "no", "not", "only",
    "vs", "v",
}


def _normalise(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "").replace("\u00a0", " ")).strip()


def _has_unmatched_bracket(text: str) -> bool:
    return any(text.count(close) > text.count(open_) for open_, close in _BRACKETS)


def _is_title_case(words: Sequence[str]) -> bool:
    if not words or not words[0][:1].isupper():
        return False
    return all(w[:1].isupper() or w.lower() in _TITLE_PARTICLES for w in words)


def _reasons(text: str) -> List[str]:
    value = _normalise(text)
    if not value:
        return []
    # Several explicit decode artifacts can flag an OCR run at any length.
    # Keep long prose outside the heuristics calibrated for short fragments.
    if len(_BROKEN_GLYPH_RE.findall(value)) >= 3 or len(_ORPHAN_NOISE_RE.findall(value)) >= 3:
        return ["多处异常字形，疑似 OCR 乱码"]
    if not has_textual_content(value):
        return []
    # Handles page numbers/isolated OCR numerals without treating numbers in a
    # normal sentence as suspicious.
    if re.fullmatch(r"\d{1,4}", value):
        return ["孤立数字行，疑似页码或批注"]
    # Social handles, URLs and domains are legitimate short front/back-matter
    # items and should not be sent through this fragment gate.
    if _IDENTIFIER_RE.fullmatch(value):
        return []
    # A year between a name and a label is ordinary heading content, even
    # when a brand uses lowercase (e.g. flynas 2024 Network).
    if re.fullmatch(r"[A-Za-z]{4,}\s+(?:19|20)\d{2}\s+[A-Za-z]{4,}(?:\s+[A-Za-z]{4,}){0,2}", value):
        return []
    # Model designations and equipment/chapter codes (e.g. W-9, U-2, B-52, AK-47)
    # are legitimate headings/titles and not isolated OCR noise.
    if _MODEL_DESIGNATION_RE.fullmatch(value):
        return []
    if len(value) > 50:
        return []

    words = _WORD_RE.findall(value)
    reasons: List[str] = []

    # 1. Alphanumeric noise tokens like 5p, 2a
    if (len(value) <= 6 and _ALPHANUM_FRAGMENT_RE.fullmatch(value)
            and len(_LETTER_RUN_RE.findall(value)) == 1):
        reasons.append("孤立字母数字杂质")

    # 2. Unmatched closing brackets in short text (e.g. Otte.))
    if _has_unmatched_bracket(value):
        reasons.append("含未配对的闭合括号")

    if not words:
        pieces = value.split()
        # A one- or two-character title is ordinary in unspaced scripts.
        # Several single letters separated by spaces indicate a broken run.
        if len(pieces) >= 4 and all(len(piece) == 1 and piece.isalpha() for piece in pieces):
            reasons.append("非拉丁文字被异常空格打断")
        return reasons

    # 3. Lowercase start in Latin-based text (e.g. eth Se 5th, ie oy a oy ipennaa. aan in., stud with ber)
    if value[:1].islower() and len(words) <= 12:
        if not re.search(r"[.!?。！？]$", value) or len(words) <= 2:
            reasons.append("小写且未闭合的短片段")
        else:
            reasons.append("小写开头的疑似残片或 OCR 杂质")

    # 4. Ultra-short non-sentence token (len <= 3, 1 word) without terminal punctuation (e.g. TS, Mn, na, ve, rae)
    if len(value) <= 3 and len(words) == 1 and not re.search(r"[.!?。！？]$", value):
        reasons.append("孤立超短缩写或字母杂质")

    if (len(words) <= 4 and len(value) <= 25 and not _TERMINAL_RE.search(value)):
        if not _is_title_case(words) and any(
            len(w) <= 3 and w.islower() and w.lower() not in _TITLE_PARTICLES for w in words
        ):
            reasons.append("未闭合且非标题的短片段")

    # 6. Isolated single word in lowercase
    if len(words) == 1 and len(value) <= 12 and value.islower() and "孤立短词" not in reasons:
        reasons.append("孤立短词")

    # 7. Spaced dash: only ASCII hyphen with space, and only when not ending with terminal punctuation
    if len(value) <= 36 and _SPACED_DASH_RE.search(value) and not _TERMINAL_RE.search(value):
        reasons.append("短片段含异常空格连字符")

    return reasons


def is_integrated_numeric_fragment(fragment: str, segment: str) -> bool:
    """A retained number joined to valid text is no longer an isolated row."""
    number, text = _normalise(fragment), _normalise(segment)
    return bool(
        re.fullmatch(r"\d{1,4}", number)
        and any(char.isalpha() for char in text)
        and not _reasons(text)
        and re.search(r"(?<![\w.,])" + re.escape(number) + r"(?!\w|[.,]\d)", text)
    )


_LINE_WRAP_REASONS = {
    "小写且未闭合的短片段",
    "小写开头的疑似残片或 OCR 杂质",
    "与相邻可疑片段形成连续异常",
    "未闭合且非标题的短片段",
}

# The only reasons a sentence-final single lowercase word may carry.
_SENTENCE_TAIL_REASONS = frozenset({"小写且未闭合的短片段", "孤立短词"})


def is_integrated_line_continuation(fragment: str, preceding: str, segment: str) -> bool:
    """Recognize a short PDF wrap joined back to its preceding line or container.

    Require the actual neighboring words in the resulting segment/container. Single
    tokens, broken brackets and short noise runs retain their source flags.
    """
    tail, previous, text = map(_normalise, (fragment, preceding, segment))
    reasons = _reasons(tail)
    if not reasons:
        return True

    is_wrap = set(reasons) <= _LINE_WRAP_REASONS
    is_caps_wrap = (
        reasons == ["孤立超短缩写或字母杂质"]
        and tail.isupper() and previous.isupper()
    )
    # A single lowercase word that carries its own sentence-final punctuation
    # and reappears verbatim right after the preceding line inside the same
    # container is a PDF wrap tail, not isolated OCR noise.  Without the
    # terminal punctuation a bare token such as ``kati`` keeps its flags.
    is_sentence_tail = (
        set(reasons) <= _SENTENCE_TAIL_REASONS
        and bool(_TERMINAL_RE.search(tail))
    )
    if not (is_wrap or is_caps_wrap or is_sentence_tail):
        return False

    if re.search(r"[.!?。！？]$", previous):
        return False

    prev_reasons = _reasons(previous)
    if prev_reasons and not (set(prev_reasons) <= _LINE_WRAP_REASONS or (prev_reasons == ["孤立超短缩写或字母杂质"] and previous.isupper())):
        return False

    if _reasons(text):
        return False

    tokens = lambda value: re.findall(r"\w+|[^\w\s]", value.replace("–", "-").replace("—", "-"))
    tail_tokens, prev_tokens, actual = tokens(tail), tokens(previous), tokens(text)
    if not tail_tokens:
        return True

    joined = prev_tokens + tail_tokens
    if any(actual[index:index + len(joined)] == joined
           for index in range(len(actual) - len(joined) + 1)):
        return True

    tail_str, prev_str, text_str = " ".join(tail_tokens), " ".join(prev_tokens), " ".join(actual)
    return (prev_str + " " + tail_str) in text_str or (tail_str in text_str and prev_str in text_str)


def _has_formula_notation(value: str) -> bool:
    return bool(_FORMULA_SYMBOL_RE.search(value))


def _ends_sentence(value: str) -> bool:
    text = str(value or "").rstrip().rstrip("\"'”’»」』)]}】〕").rstrip()
    return bool(re.search(r"[.!?。！？…]$", text))


def _has_open_formula(value: str) -> bool:
    """Whether a line visibly opens a formula: an unclosed bracket or operator tail."""
    text = _normalise(value)
    if not text:
        return False
    if _OPEN_FORMULA_TAIL_RE.search(text):
        return True
    return any(text.count(open_) > text.count(close)
               for open_, close in _BRACKETS)


def is_integrated_numeric_row(fragment: str, container: str) -> bool:
    """A numeric cell of a table header row, not an isolated page number.

    The header row is its own grounded block: ``5 10 20 50``.  Each cell is a
    translation unit, but the row proves the numbers are column headings rather
    than page furniture.  A lone ``21`` has no such container and keeps its flag.
    """
    number, row = _normalise(fragment), _normalise(container)
    if not re.fullmatch(r"\d{1,4}", number) or not row or number == row:
        return False
    if not re.search(r"(?<![\w.,])" + re.escape(number) + r"(?!\w|[.,]\d)", row):
        return False
    tokens = row.split()
    numeric_cells = [token for token in tokens if re.fullmatch(r"\d{1,4}", token)]
    return len(numeric_cells) >= 2 and not _reasons(row)


def is_formula_continuation(text: str, container: str = "", preceding: str = "",
                            block_type: str = "") -> bool:
    """Whether a quarantined unit is a piece of a displayed formula.

    Formula fragments are cut out of one sentence by the PDF layout, so the
    short-fragment heuristics see a bare subscript, a symbol run or the closing
    bracket of a vector and quarantine the prose around the formula.  The
    evidence here is deterministic: the grounded block type is body text, the
    unit (or its container) carries mathematical notation, and either the unit
    is still open or the unit before it is an unfinished formula/sentence.
    """
    value = _normalise(text)
    container = _normalise(container) or value
    preceding = _normalise(preceding)
    kind = _normalise(block_type).lower()
    if kind and kind not in _FORMULA_CONTAINER_TYPES:
        return False
    if not value or not has_textual_content(value):
        return False
    previous_open = bool(
        preceding and not _ends_sentence(preceding)
        and (_has_open_formula(preceding) or _has_formula_notation(preceding)
             or _FORMULA_INDEX_RE.search(preceding))
    )
    value_math = _has_formula_notation(value)
    # Math notation in the container alone only proves a formula when the unit
    # itself is a bare cell (``1`` in ``1 , · · · , h``).  A word stays a word:
    # an ellipsis beside it is not evidence that the word is math.
    container_math = (
        container != value and _has_formula_notation(container)
        and (_BARE_FORMULA_TOKEN_RE.fullmatch(value)
             or not _WORD_RE.search(value))
    )
    if value_math or container_math:
        return (not _ends_sentence(value)) or previous_open
    # A vector's closing bracket may be the only formula punctuation left in
    # this unit; the open unit before it proves the bracketed run.
    if _has_unmatched_bracket(value) and previous_open:
        return True
    # A bare sub/superscript cell is a formula piece only when the line before
    # visibly opened one (``H = [h`` / ``(i.e., V = [v``).
    if (_BARE_FORMULA_TOKEN_RE.fullmatch(value) and preceding
            and not _ends_sentence(preceding) and _has_open_formula(preceding)):
        return True
    return False


_HARD_NOISE_REASONS = {
    "孤立数字行，疑似页码或批注",
    "孤立字母数字杂质",
    "含未配对的闭合括号",
    "孤立超短缩写或字母杂质",
    "未闭合且非标题的短片段",
    "孤立短词",
    "短片段含异常空格连字符",
}


def _is_verse_continuation(index: int, values: Sequence[str]) -> bool:
    if index <= 0 or index >= len(values):
        return False
    if not re.search(r"[,;:.!?。！？]$", values[index]):
        return False
    curr_reasons = set(_reasons(values[index]))
    if not curr_reasons or not (curr_reasons <= {"小写且未闭合的短片段", "小写开头的疑似残片或 OCR 杂质"}):
        return False
    prev = values[index - 1]
    if _TERMINAL_RE.search(prev):
        return False
    prev_reasons = set(_reasons(prev))
    if prev_reasons & _HARD_NOISE_REASONS:
        return False
    if prev_reasons and not _is_verse_continuation(index - 1, values):
        return False
    return True


def audit_source_segments(paragraphs: Sequence[str]) -> Dict[str, Any]:
    """Return a JSON-safe source-admission report.

    The report is intentionally independent of a language dictionary.  It is
    used as a safety gate for arbitrary source languages, so a token is never
    rejected merely because it is unfamiliar.  A flagged item remains in the
    source list and must be handled explicitly by the translation stage.
    """
    values = [_normalise(item) for item in (paragraphs or [])]
    candidates: List[Dict[str, Any]] = []
    for index, text in enumerate(values):
        reasons = _reasons(text)
        if reasons:
            if _is_verse_continuation(index, values):
                continue
            candidates.append({
                "segment_index": index,
                "text": text,
                "reasons": reasons,
                "severity": "blocking",
            })

    # Adjacent/nearby suspicious items are stronger evidence of a broken layout
    # or OCR layer than a single short heading.  Keep the fact in the report so
    # the UI/review log can explain why the gate fired.
    # We bridge across non-textual or ultra-short gaps (e.g. isolated symbols ':').
    clusters: List[List[int]] = []
    current: List[int] = []
    for item in candidates:
        index = int(item["segment_index"])
        if current:
            is_adjacent = (index == current[-1] + 1)
            is_near_symbol_gap = (
                index - current[-1] == 2
                and current[-1] + 1 < len(values)
                and (not has_textual_content(values[current[-1] + 1])
                     or len(values[current[-1] + 1]) <= 6)
            )
            if not is_adjacent and not is_near_symbol_gap:
                clusters.append(current)
                current = []
        current.append(index)
    if current:
        clusters.append(current)
    cluster_by_index = {
        index: cluster for cluster in clusters for index in cluster
    }
    for item in candidates:
        cluster = cluster_by_index.get(int(item["segment_index"]), [])
        item["adjacent_flagged_segments"] = len(cluster)
        if len(cluster) >= 2 and "与相邻可疑片段形成连续异常" not in item["reasons"]:
            item["reasons"].append("与相邻可疑片段形成连续异常")

    return {
        "version": VERSION,
        "status": "blocked" if candidates else "passed",
        "checked_count": len(values),
        "flagged_count": len(candidates),
        "flags": candidates,
        "clusters": clusters,
    }


# ---------------------------------------------------------------------------
# Quarantine disposition
# ---------------------------------------------------------------------------
# The gate above answers "is this a suspicious fragment?".  It deliberately
# does not answer what should happen next, which left the pipeline in a
# dead-end: the quarantined unit could neither be translated nor reviewed nor
# delivered.  The disposition below is the deterministic follow-up decision.
#
# ``non_translatable_structural`` — the unit is a structural artifact the
# document IR (or the page geometry) already proves is not body prose.  It is
# removed from the working set through the canonical exclusion contract, so it
# never reaches the translator, the reviewer, the TM or the metrics.
#
# ``integrated_admission`` — the unit is a verified wrap/number that the gate
# mis-read because segmentation cut it out of a longer, gate-passing container.
# The flag is withdrawn and the unit is translated as ordinary text.
#
# ``quarantined`` — everything else keeps today's behaviour: source-only,
# review and delivery blocked until a human confirms or excludes it.
NON_TRANSLATABLE_BLOCK_TYPES = frozenset({
    "equation", "page_number", "footer", "header",
})
_ORDINAL_RE = re.compile(r"\d{1,4}[.)]?")
_STRUCTURAL_CONTAINER_TYPES = frozenset({"heading", "title"})
#: Grounded body-text roles a formula can be split across.  Headings and page
#: furniture are excluded: their numbers are labels, not equation symbols.
_FORMULA_CONTAINER_TYPES = frozenset({
    "paragraph", "quote", "caption", "list_item", "table",
})
_MARGIN_GAP = 0.02


def _normalised_bbox(values) -> tuple:
    if not isinstance(values, (list, tuple)) or len(values) != 4:
        return ()
    try:
        x0, y0, x1, y1 = (float(item) for item in values)
    except (TypeError, ValueError):
        return ()
    return (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))


def is_outside_body_column(block_bbox, body_bbox, *, gap: float = _MARGIN_GAP) -> bool:
    """Whether a block sits entirely outside the body text column.

    Publisher stamps, running heads and rotated margin text are laid out
    outside the column every body paragraph shares, so geometry alone proves
    they are marginalia rather than a fragment of the text flow.
    """
    block = _normalised_bbox(block_bbox)
    body = _normalised_bbox(body_bbox)
    if not block or not body:
        return False
    bx0, by0, bx1, by1 = block
    px0, py0, px1, py1 = body
    left_of_column = bx1 <= px0 - gap
    right_of_column = bx0 >= px1 + gap
    above_column = by1 <= py0 - gap
    below_column = by0 >= py1 + gap
    return bool(left_of_column or right_of_column or above_column or below_column)


def classify_quarantined_segment(*, text, block_type="", container_text="",
                                 preceding_text="", block_bbox=None,
                                 body_bbox=None) -> Dict[str, Any]:
    """Decide what a source-quality flag means for one translation unit.

    Every input is existing per-unit metadata: the flagged text, the grounded
    IR block type/text/box it came from, the preceding unit's text, and the
    document's body column.  No model is involved and no text is rewritten.
    """
    value = _normalise(text)
    container = _normalise(container_text) or value
    kind = _normalise(block_type).lower()
    if not value:
        return {"disposition": "quarantined", "evidence": [], "block_type": kind}

    structural: List[str] = []
    if kind in NON_TRANSLATABLE_BLOCK_TYPES:
        structural.append(f"ir_block_type:{kind}")
    if (kind in _STRUCTURAL_CONTAINER_TYPES and container != value
            and _ORDINAL_RE.fullmatch(value)
            and is_integrated_numeric_fragment(value, container)):
        structural.append("heading_ordinal")
    if is_outside_body_column(block_bbox, body_bbox):
        structural.append("outside_body_column")
    if structural:
        return {"disposition": "non_translatable_structural",
                "evidence": structural, "block_type": kind}

    admitted: List[str] = []
    if is_integrated_numeric_fragment(value, container):
        admitted.append("integrated_numeric")
    if is_integrated_numeric_row(value, container):
        admitted.append("numeric_field_row")
    preceding = _normalise(preceding_text)
    if preceding and is_integrated_line_continuation(value, preceding, container):
        admitted.append("integrated_line_continuation")
    if is_formula_continuation(value, container, preceding, kind):
        admitted.append("formula_continuation")
    if admitted:
        return {"disposition": "integrated_admission",
                "evidence": admitted, "block_type": kind}

    return {"disposition": "quarantined", "evidence": [], "block_type": kind}



__all__ = [
    "VERSION",
    "audit_source_segments",
    "classify_quarantined_segment",
    "is_formula_continuation",
    "is_integrated_line_continuation",
    "is_integrated_numeric_fragment",
    "is_integrated_numeric_row",
    "is_outside_body_column",
    "NON_TRANSLATABLE_BLOCK_TYPES",
]

