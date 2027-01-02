"""Deterministic source segmentation for the CAT workbench.

Source extraction and OCR cleanup intentionally remain paragraph-oriented: the
cleanup model needs the surrounding physical layout to repair broken lines and
paragraph boundaries.  Translation, however, works better with sentence-sized
units.  This module is the small, deterministic boundary between those two
contracts.

The splitter is deliberately conservative.  It never joins neighbouring
paragraphs, does not split on commas/colons/semicolons, and keeps headings,
list items, table-like rows, URLs, e-mail addresses, abbreviations and decimal
numbers intact.  Ambiguous material remains one CAT unit and can still be
edited or split manually in the workbench.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Sequence, Tuple


RULES_VERSION = 10
MIGRATION_VERSION = 1
DEFAULT_MODE = "sentence"
SUPPORTED_MODES = ("sentence", "paragraph", "lines")

_CJK_RE = re.compile(r"[\u3400-\u9fff]")
_LIST_RE = re.compile(
    r"^\s*(?:[-*+•◦▪·‣]\s+|\(?\d+[.)]\s+|[A-Za-z][.)]\s+|"
    r"[一二三四五六七八九十百千万]+[、.)]\s*)"
)
_HEADING_RE = re.compile(
    r"^\s*(?:chapter|part|section|appendix|volume|book|contents|"
    r"figure|table|preface|introduction|conclusion)\b",
    re.IGNORECASE,
)
_URL_EMAIL_RE = re.compile(r"(?:https?://|www\.)\S+|\S+@\S+\.\S+", re.IGNORECASE)
_REFERENCE_ABBREVIATIONS = {
    "al", "art", "ca", "cf", "ch", "cit", "ed", "eds", "est", "fn",
    "op", "p", "pp", "rev", "sec", "ser", "trans", "vol", "vols",
}
_ABBREVIATIONS = _REFERENCE_ABBREVIATIONS | {
    "asap", "approx", "dept", "dr", "e.g", "etc", "fig", "i.e", "inc", "jan",
    "feb", "mar", "apr", "jun", "jul", "aug", "sep", "sept", "oct",
    "nov", "dec", "jr", "misc", "mr", "mrs", "ms", "prof", "sr", "st",
    "vs", "no", "pvt", "co", "corp", "bros", "ibid", "u.s", "u.k",
}
_NON_TERMINAL_ABBREVIATIONS = _REFERENCE_ABBREVIATIONS | {
    "approx", "dept", "dr", "e.g", "fig", "i.e", "inc", "jan", "feb", "mar",
    "apr", "jun", "jul", "aug", "sep", "sept", "oct", "nov", "dec", "jr",
    "misc", "mr", "mrs", "ms", "prof", "sr", "st", "vs", "no",
    # 公司名中段：``Replika Press Pvt. Ltd.`` / ``Smith & Co. Ltd.`` 后面跟的大写
    # 是公司名的下半截，不是新句子。
    "pvt", "co", "corp", "bros",
}
_CLOSING_CHARS = set('"\'”’»)]}】》」』〉〕）］〗〙〛')
# Arabic ``؟`` and Urdu ``۔`` are sentence terminals; the Arabic comma ``،``
# and semicolon ``؛`` are not (they never split a sentence).
_SENTENCE_CHARS = set(".!?。！？؟۔")
_SENTENCE_END_RE = re.compile(r"[.!?。！？؟۔][\"'”’»)\]}】》」』〉〕）］]*$")
# 坏掉的 PDF 文本层会在句中留下孤立句点（``…finds herself in the. Midnight
# Library…``），把一句话切成 ``…in the.`` + ``Midnight Library…``。冠词在英文里
# **不可能**结束句子，所以只拒绝这三个词。
#
# 刻意不扩到 of / to / in / by / from / that / with / is / was 一类：英文介词
# 悬空和省略极常见，实测在这本书的 6897 个真实单元里，``{the,a,an,of}`` 命中 3 处
# 全部是合法句（``This is the life you dreamed of.``），扩到介词/系动词后命中
# 30–95 处且绝大多数是合法句（``Apart from that.`` / ``Time slipped by.``）。
# 白名单越长越会误杀，所以这里只留最窄的一种。
_NON_TERMINAL_ARTICLES = {"the", "a", "an"}

# 序数句点守卫（#890）。德文把序数写成「数字 + 句点」：
# ``21. Jahrhundert``、``am 3. Mai``、``der 2. Weltkrieg``。这个句点属于同一个
# 名词短语，切开会把 ``Jahrhundert`` 单独送进模型，译文丢掉「世纪」（2026-12-11
# Run 002 的 Critical）。真正的句末数字（``in 2021.``）是 3–4 位年份，仍按原规则
# 切分；因此这里只压制 1–2 位数字后的边界。
#
# 判据只对德语启用，且只接受两种高精度上下文：数字前是德语限定词/介词
# （``die 3. Etage`` / ``im 3. Stock`` / ``das 21. Jahrhundert``），或数字后是
# 德语月份（``am 3. Mai``）。不再使用语言无关的序数名词词表：``dauerte 2.
# Kinder`` 这类真句末，以及 English ``3. April`` / French ``3. mai`` 都按 main
# 的规则切分。
_DOT_ORDINAL_MAX_DIGITS = 2
#: German language identifiers: ``de``/``de-*``/``de_*``/``ger*``/``German*``.
#: Only German gets the ordinal-period guard; other languages keep their main
#: behaviour byte for byte.
_GERMAN_LANGUAGE_TOKENS = frozenset({"德语", "德文", "de", "deu", "ger", "deutsch", "german"})
#: German determiners/contracted prepositions that reliably introduce an
#: ordinal noun phrase (``die 3. Etage``, ``im 3. Stock``, ``das 21. Jahrhundert``).
#: A number after a verb (``dauerte 2. Kinder``) is not in this set, so the
#: sentence still splits.
_GERMAN_ORDINAL_PREV = frozenset({
    "der", "die", "das", "dem", "den", "des",
    "ein", "eine", "einer", "eines", "einem", "einen",
    "am", "im", "zum", "zur", "vom", "beim", "seit", "bis", "ab", "um",
    # Citation abbreviations whose following number is a structural ordinal
    # (``Vgl. 3. Auflage``); they do not end a sentence either.
    "vgl", "cf",
})
_GERMAN_MONTHS = frozenset({
    "januar", "februar", "märz", "april", "mai", "juni", "juli",
    "august", "september", "oktober", "november", "dezember",
})
_OPENING_PAIRS = {"‘": "’", "“": "”", "«": "»", "「": "」", "『": "』"}
_PERSONAL_INITIALS_RE = re.compile(r"^[A-Z]\.[A-Z]$")
_SENTENCE_STARTER_WORDS = frozenset({
    "It", "The", "This", "That", "These", "Those", "He", "She", "They", "We",
    "You", "However", "Therefore", "Thus", "But", "And", "Yet", "In", "On",
    "At", "For", "To", "Of", "With", "By", "From", "As", "A", "An",
})
_PAREN_MAX_DISTANCE = 260


def _find_close_paren(text: str, start: int,
                      max_distance: int = _PAREN_MAX_DISTANCE) -> int:
    """Return the index of the balanced ``)`` matching ``text[start - 1] == '('``."""
    limit = min(len(text), start + max_distance)
    depth = 1
    for pos in range(start, limit):
        ch = text[pos]
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return pos
    return -1


def _find_close_quote(text: str, start: int, open_char: str, close_char: str,
                      max_distance: int = 250) -> int:
    sub = text[start:start + max_distance]
    next_open = sub.find(open_char)
    search_limit = next_open if next_open != -1 else len(sub)
    if close_char in ("’", "'"):
        m = re.search(r"[’'](?![A-Za-z])", sub[:search_limit])
        return start + m.start() if m else -1
    pos = sub[:search_limit].find(close_char)
    return start + pos if pos != -1 else -1



def resolve_mode(value: Any = None, fallback: Any = None,
                 environment: Any = None, default: Any = DEFAULT_MODE) -> str:
    """Resolve a user/configured mode without allowing an unknown value."""
    for candidate in (value, fallback, environment, default, DEFAULT_MODE):
        mode = str(candidate or "").strip().lower()
        if mode in SUPPORTED_MODES:
            return mode
    return DEFAULT_MODE


def _has_cjk(value: str) -> bool:
    return bool(_CJK_RE.search(value or ""))


def _starts_sentence(value: str) -> bool:
    """Whether ``value`` plausibly starts a new sentence.

    Case is English-specific: an uppercase letter, a CJK character or a digit
    all start a sentence.  Arabic, Hebrew and other uncased scripts have no
    uppercase form, so requiring ``isupper()`` silently suppressed every
    sentence boundary after a period in an RTL document.  Any uncased letter is
    treated as a valid sentence start, while a lowercase Latin continuation is
    still rejected (preserving the English behaviour).
    """
    if not value:
        return False
    if value.isupper() or value.isdigit() or _has_cjk(value):
        return True
    if value.isalpha():
        # Arabic / Hebrew / CJK etc. are neither upper nor lower cased.
        return not value.islower()
    return value in '"\'“‘（([{'


def _normalise_spaces(value: Any) -> str:
    text = str(value or "").replace("\u00a0", " ")
    return re.sub(r"\s+", " ", text).strip()


def normalise_line_breaks(value: Any) -> str:
    """Normalise CRLF/CR to LF, keep indentation and trim trailing blanks per line."""
    text = str(value or "").replace("\r\n", "\n").replace("\r", "\n")
    return "\n".join(line.rstrip() for line in text.split("\n"))


#: Median line length above which a paragraph is treated as prose layout.  A
#: single long line in a poem is allowed; a paragraph where most lines fill a
#: text column is prose (see :func:`structured_line_text`).
STRUCTURED_LINE_MEDIAN_CHARS = 48

#: Function words that commonly end a wrapped prose line.  A break after one of
#: them is evidence of layout wrapping, not a verse line boundary.
_CONTINUATION_WORDS = frozenset({
    "a", "an", "the", "of", "to", "in", "on", "at", "by", "for", "from",
    "and", "or", "but", "as", "that", "which", "who", "whom", "whose",
    "where", "when", "while", "because", "although", "if", "so", "than",
    "into", "over", "under", "between", "through", "during", "without",
    "within", "with",
})


def _visible_lines(text: str) -> list[str]:
    return [line for line in text.split("\n") if line.strip()]


def _last_word(line: str) -> str:
    words = re.findall(r"[A-Za-z\u00c0-\u024f']+", line)
    return words[-1].lower() if words else ""


def _looks_like_prose_wrap(lines: list[str]) -> bool:
    """Evidence that short lines are a wrapped prose column, not verse.

    Lower-case continuation lines ("and ...", "which ...") and hyphenated
    splits are the strongest signals.  A line ending on a function word is
    weaker, but still counts.  A two-line paragraph is never split this way:
    one enjambed lowercase line is not enough evidence.
    """
    if len(lines) < 3:
        return False
    lower_starts = sum(
        1 for line in lines[1:] if line.lstrip()[:1].islower())
    hyphen_splits = sum(
        2 for line in lines[:-1] if line.rstrip().endswith(("-", "‐", "–")))
    function_endings = sum(
        1 for line in lines[:-1] if _last_word(line) in _CONTINUATION_WORDS)
    return lower_starts + hyphen_splits + function_endings >= 2


def _paragraph_text(value: Any) -> str:
    """Paragraph text with edge newlines removed, indentation of the first line kept."""
    text = normalise_line_breaks(value).strip("\n")
    return text if text.strip() else ""


def _trim_edge_blank_lines(text: str) -> str:
    lines = text.split("\n")
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    return "\n".join(lines)


def structured_line_text(value: Any) -> str | None:
    """Return the paragraph with its line breaks when they are structural.

    Verse, song lyrics and address blocks are recognised by layout evidence,
    not by one length cap: the median line is short, the paragraph is not a
    list/heading, and there is no wrapped-prose evidence (lower-case
    continuation, hyphenated split, or a line ending on a function word).  A
    minority of long lines is allowed, so free verse with one long line is not
    rejected.  ``None`` means ordinary text.
    """
    text = normalise_line_breaks(value)
    if "\n" not in text:
        return None
    lines = _visible_lines(text)
    if len(lines) < 2:
        return None
    visible = [line.strip() for line in lines]
    lengths = sorted(len(line) for line in visible)
    if lengths[len(lengths) // 2] > STRUCTURED_LINE_MEDIAN_CHARS:
        return None
    if _looks_like_heading(visible[0]):
        return None
    if sum(1 for line in visible if _LIST_RE.match(line)) >= 2:
        return None
    if all(_SENTENCE_END_RE.search(line) for line in visible):
        # A complete sentence on every line is the ordinary prose contract,
        # including a narrow column of short sentences.  Period-terminated
        # poems use the explicit ``lines`` import option instead: the automatic
        # heuristic is deliberately conservative so prose is never turned into
        # hard-broken poem lines by accident (R5-6 B1/B2 ruling).
        return None
    if _looks_like_prose_wrap(visible):
        return None
    return "\n".join(lines)


def source_line_text(value: Any, *, preserve_lines: bool = False) -> str:
    """Source text for one translation unit: structural lines stay, prose reflows.

    ``preserve_lines`` carries the explicit TXT import option through the
    pipeline: the caller already decided this is verse/lyrics/stage text, so do
    not let the conservative auto detector fold it back into prose.
    """
    if preserve_lines:
        return _trim_edge_blank_lines(normalise_line_breaks(value))
    structured = structured_line_text(value)
    if structured is not None:
        return structured
    return normalise_line_breaks(value).replace("\n", " ")


def target_line_text(source: Any, value: Any, *,
                     preserve_lines: bool = False) -> str:
    """Target cleanup matching :func:`source_line_text` (no prose hard breaks)."""
    raw = str(value or "")
    if "⟦" in raw and "⟦" not in str(source or "") and "⟧" not in str(source or ""):
        from .epub_emphasis import strip_injected_markers
        raw = strip_injected_markers(raw, source=source)
    if preserve_lines or structured_line_text(source) is not None:
        return _trim_edge_blank_lines(normalise_line_breaks(raw))
    return normalise_line_breaks(raw).replace("\n", " ")


def line_structure_mismatch(source: Any, target: Any) -> bool:
    """A multi-line source whose target collapsed to one visible line.

    The pipeline never guesses how to redistribute a single-line translation
    over poem lines; callers use this to keep the segment review-required.
    """
    source_lines = _visible_lines(normalise_line_breaks(source))
    if len(source_lines) < 2:
        return False
    target_lines = _visible_lines(normalise_line_breaks(target))
    return len(target_lines) == 1


def mark_line_break_review(pair: Dict[str, Any],
                           reason: str = "换行结构与原文不一致") -> None:
    """Mark a pair review-required without reflowing its single-line target."""
    if not isinstance(pair, dict):
        return
    pair["reviewed"] = False
    pair["review_status"] = "review_required"
    pair["review_reason"] = reason
    pair["line_break_review_required"] = True
    pair.pop("accepted_target", None)


def _preserved_list_or_table_parts(raw: str, text: str) -> List[str] | None:
    lines = [_normalise_spaces(line) for line in str(raw or "").splitlines()]
    lines = [line for line in lines if line]
    if len(lines) > 1 and all(_LIST_RE.match(line) for line in lines):
        # List items are already structural units.  Keep each item together,
        # but do not make two neighbouring bullets one CAT segment.
        return lines
    if _LIST_RE.match(text):
        return [text]
    # A tab or multiple pipe separators are strong evidence that this is a
    # table row.  Keep it together; splitting a row would destroy columns.
    if "\t" in str(raw or "") or text.count("|") >= 2:
        return [text]
    return None


def _looks_like_heading(text: str) -> bool:
    if not text or len(text) > 180:
        return False
    if _HEADING_RE.match(text):
        return True
    if text.isupper() and len(text.split()) <= 18:
        return True
    # Short title-case lines without a terminal mark are usually headings.  Do
    # not classify a normal long prose paragraph this way.
    words = re.findall(r"[A-Za-z][A-Za-z'’-]*", text)
    if (words and len(words) <= 12 and not re.search(r"[.!?。！？؟]$", text)
            and sum(1 for word in words if word[:1].isupper()) >= max(2, len(words) // 2)):
        return True
    return False


def _token_before(text: str, index: int) -> str:
    """Return the word/dotted abbreviation ending immediately before ``index``."""
    prefix = text[:index]
    match = re.search(r"([^\W\d_](?:[^\W\d_]|\.)*)$", prefix)
    return match.group(1) if match else ""


def _word_before_number(text: str, index: int) -> str:
    """Return the word before the digit run ending at ``index`` (casefolded).

    OCR sometimes puts a space between the digits and the period (``3 . Mai``);
    skip that space before looking for the digit run.  The prefix is bounded so
    a paragraph with thousands of numbered lines does not scan O(n²).
    """
    end = index
    while end > 0 and text[end - 1].isspace():
        end -= 1
    digit_end = end
    while end > 0 and text[end - 1].isdigit():
        end -= 1
    if end == digit_end:
        return ""
    prefix = text[max(0, end - 64):end].rstrip()
    # Keep the word even when abbreviation punctuation follows it (``Vgl. 3.``).
    match = re.search(r"([^\W\d_]+)[^\w]*$", prefix)
    return match.group(1).casefold() if match else ""


def _word_after(text: str, index: int) -> str:
    """Return the word after the period at ``index`` (original case)."""
    pos = index + 1
    while pos < len(text) and text[pos].isspace():
        pos += 1
    match = re.match(r"[^\W\d_](?:[^\W\d_]|['’\-])*", text[pos:pos + 80])
    return match.group(0) if match else ""


def _dot_ordinal_language(language: Any) -> bool:
    """True only for German, including ``de-DE`` / ``de_DE`` / ``ger*`` / ``German*``."""
    key = str(language or "").strip().casefold().replace("_", "-")
    if not key:
        return False
    token = re.split(r"[\s()\[\]{},;\-_.]+", key, maxsplit=1)[0]
    return token in _GERMAN_LANGUAGE_TOKENS


def _dot_is_ordinal(text: str, index: int, language: Any = "") -> bool:
    """True when ``21.`` / ``3.`` is an ordinal, not a sentence end (#890).

    Only 1–2 digit numbers are considered: three/four digit tokens are much
    more likely to be years (``in 2021.``), which must keep their boundary.
    """
    end = index
    while end > 0 and text[end - 1].isspace():
        end -= 1
    start = end
    while start > 0 and text[start - 1].isdigit():
        start -= 1
    digits = text[start:end]
    if not digits or len(digits) > _DOT_ORDINAL_MAX_DIGITS:
        return False
    if index + 1 >= len(text) or not text[index + 1].isspace():
        return False
    next_word = _word_after(text, index)
    # German bibliography entries also occur in books tagged as English.
    if next_word == "Jahrhundert":
        return True
    if not _dot_ordinal_language(language):
        return False
    if not next_word:
        return False
    if next_word.casefold() in _GERMAN_MONTHS:
        return True
    before = _word_before_number(text, index)
    if not before:
        # A number at the very start of the text/line cannot be the end of a
        # previous sentence; ``3. Etage`` is an ordinal heading.
        return True
    return before in _GERMAN_ORDINAL_PREV


_MONTH_ABBR = r"(?:Jan|Feb|Mär|Mrz|Apr|Jun|Jul|Aug|Sept?|Okt|Nov|Dez)"


def _dot_is_boundary(text: str, index: int, language: Any = "") -> bool:
    """Decide whether a period is sentence punctuation rather than an inline dot."""
    if index + 1 < len(text) and text[index + 1] == ".":
        return False
    before = text[index - 1] if index else ""
    next_index = index + 1
    while next_index < len(text) and text[next_index] in _CLOSING_CHARS:
        next_index += 1
    after = text[next_index] if next_index < len(text) else ""
    if before.isdigit() and after.isdigit():
        return False
    if _dot_ordinal_language(language):
        if before.isdigit() and re.match(rf"\s+{_MONTH_ABBR}\.\s+\d{{4}}\b", text[index+1:]):
            return False
        if re.search(rf"\b\d{{1,2}}\.\s+{_MONTH_ABBR}$", text[max(0, index-12):index]) and re.match(
                r"\s+\d{4}\b", text[index+1:]):
            return False
        if re.search(r"\b(?:z\.\s*B|u\.\s*[aä]|[vn]\.\s*Chr)$", text[max(0, index-10):index]):
            return False
    # Dotted domains, e-mail addresses, and paths are never boundaries at an
    # inline dot.  A final period after a URL is still allowed below.
    line_start = max(text.rfind(" ", 0, index), text.rfind("\n", 0, index)) + 1
    token = text[line_start:index + 1]
    if ("@" in token or "://" in token or token.lower().startswith("www.")) \
            and after and not after.isspace():
        return False
    word = _token_before(text, index).casefold().rstrip(".")
    # German citation and honorific abbreviations stay scoped
    # to German so other languages keep main's exact behaviour.
    if word in {"vgl", "hr"} and _dot_ordinal_language(language):
        return False
    if (word == "engl" and _dot_ordinal_language(language)
            and re.match(r"\s+Meilen?\b", text[index + 1:])):
        return False
    if _dot_ordinal_language(language) and (
        (word == "organ" and re.match(r"\s+Welt\b", text[index + 1:]))
        or (word == "nat" and re.match(r"\s+[IVXL]+,\s*\d", text[index + 1:]))
    ):
        return False
    if word in _ABBREVIATIONS:
        if word in _NON_TERMINAL_ABBREVIATIONS:
            return False
        # Abbreviations such as ``etc.`` can also end a sentence.  Treat them
        # as a boundary only when the following token looks like a sentence
        # start; lowercase continuations remain atomic.
        while next_index < len(text) and text[next_index].isspace():
            next_index += 1
        if next_index >= len(text):
            return True
        next_char = text[next_index]
        # Ibid. can end a citation or continue into a locator (Ibid. 23).
        if word == "ibid" and (next_char.isdigit() or next_char in "(["):
            return False
        return _starts_sentence(next_char)
    if len(word) == 1 and word.isalpha():
        return False
    # 冠词守卫（见 `_NON_TERMINAL_ARTICLES`）：只在句点落在 the/a/an 之后时生效，
    # 用于挡住文本层错字造出的假句末。前面所有规则（缩写、数字、URL、首字母缩写）
    # 都先于它判断，因此不会改变任何既有行为。
    if word in _NON_TERMINAL_ARTICLES:
        return False
    # A following initial belongs to this same token, even when the
    # prefix is itself a dotted abbreviation (G.E. in G.E.S.).
    if after and after.isalpha() and text[index + 2:index + 3] == ".":
        return False
    # Keep personal initials paired with their surname (e.g. "S.M. Miller",
    # "J.S. Mill") while keeping country/time abbreviations (u.s., u.k., a.m.)
    # and sentence-starting words untouched.
    raw_token = _token_before(text, index).rstrip(".")
    if (word not in _ABBREVIATIONS
            and _PERSONAL_INITIALS_RE.fullmatch(raw_token)):
        next_word = _word_after(text, index)
        if next_word and next_word[:1].isupper() and next_word not in _SENTENCE_STARTER_WORDS:
            return False
    # Initials such as U.S.A. are covered even when the complete dotted token
    # is longer than the small abbreviation list.
    if re.search(r"(?:[a-z]\.){2,}[a-z]?\s*$",
                 text[max(0, index - 12):index + 1].casefold()):
        while next_index < len(text) and text[next_index].isspace():
            next_index += 1
        if next_index >= len(text):
            return True
        next_char = text[next_index]
        return _starts_sentence(next_char)
    if after and not after.isspace():
        # A period embedded in a word or URL cannot finish the sentence.
        return False
    # 序数句点守卫（#890）：``21. Jahrhundert`` / ``am 3. Mai`` 不在这里断句。
    if _dot_is_ordinal(text, index, language):
        return False
    if not after:
        return True
    while next_index < len(text) and text[next_index].isspace():
        next_index += 1
    if next_index >= len(text):
        return True
    next_char = text[next_index]
    # English sentence starts conventionally use an uppercase letter.  Uncased
    # scripts (Arabic / Hebrew) and CJK have no such distinction, so any letter
    # is a valid sentence start there; see ``_starts_sentence``.
    return _starts_sentence(next_char)


def _boundary_end(text: str, index: int) -> int:
    """Consume repeated terminal punctuation, closing quotes and whitespace."""
    end = index + 1
    while end < len(text) and text[end] in _SENTENCE_CHARS:
        end += 1
    while end < len(text) and text[end] in _CLOSING_CHARS:
        end += 1
    return end


def _lowercase_attribution_follows(text: str, end: int) -> bool:
    """Return whether a quoted terminal is followed by dialogue attribution.

    In prose, ``“Are we ready?” asks Sara.`` is one sentence.  Treating the
    question mark as a hard boundary would produce a stray ``asks Sara`` CAT
    unit.  An uppercase continuation still starts a new sentence, preserving
    the usual ``He said “Hello.” Next sentence.`` behaviour.
    """
    index = end
    while index < len(text) and text[index].isspace():
        index += 1
    if index >= len(text):
        return False
    return text[index].islower()


def _layout_coverage_key(value: str) -> str:
    """Strip all whitespace on both sides.

    The gate therefore certifies that no non-whitespace character was lost —
    it does **not** certify that whitespace was preserved.  Whitespace
    fidelity is reported separately by ``whitespace_exact`` and
    ``separators_recorded``.
    """
    return re.sub(r"\s+", "", str(value or ""))


def _characters_exact(parts: List[str], paragraph: str) -> bool:
    """Whether the emitted units keep every non-whitespace character.

    This is **measured**, not asserted: the gate normally guarantees it (it
    falls back to the whole paragraph when a candidate split would lose
    characters), but the fact is recomputed from the emitted units so that it
    can turn ``False`` if that guarantee is ever broken.  A blocked gate does
    *not* imply character loss — the blocked paragraph is kept atomic.
    """
    return _layout_coverage_key("".join(str(part or "") for part in parts)) \
        == _layout_coverage_key(paragraph)


def _locate_parts(paragraph: str, parts: List[str]) -> Tuple[List[str], bool]:
    """Return the exact whitespace between consecutive parts, plus an exactness flag.

    ``parts`` are substrings of the *normalised* paragraph, so they may not
    appear verbatim in the raw paragraph (when ``_normalise_spaces`` rewrote
    the text).  In that case the original whitespace is already gone: return
    no separators rather than a guess.
    """
    text = str(paragraph or "")
    seps: List[str] = []
    cursor = 0
    for index, part in enumerate(parts[:-1]):
        needle = str(part or "")
        found = text.find(needle, cursor)
        if found < 0:
            return [], False
        end = found + len(needle)
        nxt = text.find(str(parts[index + 1] or ""), end)
        if nxt < 0:
            return [], False
        seps.append(text[end:nxt])
        cursor = nxt
    return seps, True


def reconstruct_source_paragraph(parts: List[str], separators: List[str]) -> str:
    """Rebuild the split paragraph from its units using recorded separators.

    ``separators`` holds one entry per boundary, so a faithful rebuild needs
    ``len(separators) == len(parts) - 1``.  When the separators were not
    recorded (the normalised text no longer appears verbatim in the source)
    the units are joined with a single space, which is the same lossy fallback
    the callers used before the separators were recorded.
    """
    if not parts:
        return ""
    if not separators or len(separators) != len(parts) - 1:
        return " ".join(str(part or "") for part in parts)
    chunks = [str(parts[0] or "")]
    for index, separator in enumerate(separators):
        if index + 1 >= len(parts):
            break
        chunks.append(str(separator or ""))
        chunks.append(str(parts[index + 1] or ""))
    return "".join(chunks)


def _gate_sentence_parts(raw: str, parts: List[str]) -> Tuple[List[str], Dict[str, Any]]:
    """Admit only lossless, structurally safe sentence splits.

    The gate is deliberately deterministic and conservative.  It does not
    guess at a translation or silently discard punctuation: a split is allowed
    only when joining the emitted units reproduces the input text modulo
    layout whitespace.  This is the last line of defence for decimal points,
    abbreviations, URLs and malformed text layers that reach the splitter.
    """
    text = _normalise_spaces(raw)
    candidates = [str(part or "").strip() for part in parts if str(part or "").strip()]
    if len(candidates) <= 1:
        return candidates or ([text] if text else []), {
            "status": "passed", "reason": "no_boundary_or_atomic_unit",
        }
    if _layout_coverage_key("".join(candidates)) != _layout_coverage_key(text):
        return [text], {
            "status": "blocked", "reason": "lossless_coverage_failed",
        }
    # A lowercase fragment can be an attribution or a text-layer break.
    # Repair that boundary without discarding the other sentence boundaries.
    rejected = {index for index, part in enumerate(candidates[1:], 1)
                if "a" <= part[0] <= "z"}
    if not rejected:
        return candidates, {"status": "passed", "reason": "lossless_sentence_split"}
    separators, exact = _locate_parts(text, candidates)
    parts = [candidates[0]]
    for index, part in enumerate(candidates[1:], 1):
        if index in rejected:
            parts[-1] += (separators[index - 1] if exact else " ") + part
        else:
            parts.append(part)
    return parts, {
        "status": "passed" if len(parts) > 1 else "blocked",
        "reason": "lowercase_fragment",
    }


def _split_sentences(raw: str, *, language: Any = "") -> List[str]:
    text = _normalise_spaces(raw)
    if not text:
        return []
    preserved = _preserved_list_or_table_parts(raw, text)
    if preserved is not None or _looks_like_heading(text):
        return preserved or [text]
    # Keep short author–year references together, including initials and editors.
    if (_dot_ordinal_language(language) and len(text) <= 500
            and re.match(r"(?:[\w’-]+,\s*[A-ZÄÖÜ]\.|.{1,120}?\be\.\s*V\.)", text)
            and re.search(r"\(\d{4}[a-z]?\)\.\s+\S", text)):
        return [text]
    # A standalone URL/e-mail is an atomic unit even if it contains dots.
    if _URL_EMAIL_RE.fullmatch(text):
        return [text]

    result: List[str] = []
    start = 0
    index = 0
    active_quote_close = -1
    active_paren_close = -1

    while index < len(text):
        char = text[index]
        if char == "(" and index >= active_paren_close:
            close_pos = _find_close_paren(text, index + 1)
            if close_pos != -1:
                active_paren_close = close_pos
        if char in _OPENING_PAIRS and index >= active_quote_close:
            matching_close = _OPENING_PAIRS[char]
            close_pos = _find_close_quote(text, index + 1, char, matching_close)
            if close_pos != -1:
                active_quote_close = close_pos
        elif char == '"' and index >= active_quote_close:
            close_pos = text.find('"', index + 1)
            if close_pos != -1 and (close_pos - index) <= 250:
                active_quote_close = close_pos

        boundary = char in "!?。！？؟۔" or (
            char == "." and _dot_is_boundary(text, index, language))
        if boundary:
            end = _boundary_end(text, index)
            # Do not split inside a balanced short parenthetical citation
            # (e.g. "(see Author (1992) Title. City: Press, p.13.)").
            if active_paren_close != -1 and end <= active_paren_close:
                index = end
                continue
            # If we are inside an active quotation that closes LATER than this boundary,
            # do not split inside the quotation!
            if active_quote_close != -1 and end <= active_quote_close:
                index = end
                continue
            # A terminal quote followed by a lowercase attribution belongs to
            # the same sentence (``“...?” comes ...``).
            if active_quote_close != -1 and end > active_quote_close \
                    and _lowercase_attribution_follows(text, end):
                index = end
                continue

            candidate = text[start:end].strip()
            if candidate:
                result.append(candidate)
            start = end
            index = end
            active_quote_close = -1
            if index > active_paren_close:
                active_paren_close = -1
            continue
        index += 1
    tail = text[start:].strip()
    if tail:
        result.append(tail)
    return result or [text]


def segment_paragraphs(
    paragraphs: Sequence[Any], *, mode: Any = DEFAULT_MODE,
    source_lang: Any = None,
    preserve_line_indexes: Any = None,
) -> Tuple[List[str], Dict[str, Any]]:
    """Build ordered CAT units from cleaned source paragraphs.

    The returned metadata is intentionally compact: paragraph ranges let the
    UI/audit map each sentence back to its recovered paragraph without storing
    a second copy of every segment in ``state.json``.
    """
    resolved = resolve_mode(mode)
    values = [_paragraph_text(item) for item in paragraphs]
    if resolved in {"paragraph", "lines"}:
        segments = values
        ranges = [
            {"paragraph_index": index, "start": index, "end": index + 1}
            for index in range(len(values))
        ]
    else:
        segments = []
        ranges = []
        preserve_set = set(preserve_line_indexes or ())
        for paragraph_index, paragraph in enumerate(values):
            start = len(segments)
            structured = (
                _trim_edge_blank_lines(normalise_line_breaks(paragraph))
                if paragraph_index in preserve_set and "\n" in paragraph
                else structured_line_text(paragraph)
            )
            if structured is not None:
                # Verse / address block: the line breaks are the structure the
                # translator and the DOCX writer must reproduce.  Keeping the
                # paragraph atomic also avoids turning one stanza into prose
                # sentences joined by spaces.
                segments.append(structured)
                ranges.append({
                    "paragraph_index": paragraph_index,
                    "start": start,
                    "end": start + 1,
                    "gate": {
                        "status": "passed",
                        "reason": "structural_line_breaks",
                        "characters_exact": _characters_exact([structured], paragraph),
                        "whitespace_exact": structured == paragraph,
                        "separators_recorded": True,
                    },
                    "separators": [],
                })
                continue
            raw_parts = _split_sentences(paragraph, language=source_lang)
            parts, gate = _gate_sentence_parts(paragraph, raw_parts)
            separators, exact = _locate_parts(paragraph, parts)
            gate = {
                **gate,
                # Three checkable facts about the source paragraph the units
                # were cut from.  All three are **measured**, never asserted:
                # `characters_exact` = every non-whitespace character survived
                # (a blocked gate keeps the paragraph atomic, so it is still
                # True there — the "we refused to split" fact is carried by
                # `status`/`reason`); `whitespace_exact` = the units joined
                # reproduce the paragraph byte for byte; `separators_recorded`
                # = the exact boundary blanks could be located.  The
                # paragraph itself is already stripped, so leading/trailing
                # blanks are out of scope here (they live in `source_paras`).
                "characters_exact": _characters_exact(parts, paragraph),
                "whitespace_exact": "".join(parts) == paragraph,
                "separators_recorded": exact,
            }
            segments.extend(parts)
            ranges.append({
                "paragraph_index": paragraph_index,
                "start": start,
                "end": len(segments),
                "gate": gate,
                "separators": separators,
            })

    split_paragraphs = sum(
        1 for item in ranges if int(item["end"]) - int(item["start"]) > 1
    )
    metadata: Dict[str, Any] = {
        "rules_version": RULES_VERSION,
        "mode": resolved,
        "source_lang": str(source_lang or "").strip(),
        "input_paragraph_count": len(values),
        "output_segment_count": len(segments),
        "split_paragraph_count": split_paragraphs,
        "preserved_paragraph_count": len(values) - split_paragraphs,
        "paragraph_ranges": ranges,
    }
    blocked = [
        {
            "paragraph_index": item["paragraph_index"],
            "reason": (item.get("gate") or {}).get("reason", "unknown"),
        }
        for item in ranges
        if (item.get("gate") or {}).get("status") == "blocked"
    ]
    metadata["gate"] = {
        "version": MIGRATION_VERSION,
        "status": "blocked" if blocked else "passed",
        "checked_paragraph_count": len(values),
        "blocked_paragraphs": blocked,
    }
    return segments, metadata


def _split_text_field(value: Any, expected: int, *,
                      language: Any = "") -> List[str] | None:
    """Split a translated text field only when its sentence count is exact."""
    text = str(value or "")
    if not text.strip():
        return [""] * expected
    parts, gate = _gate_sentence_parts(
        text, _split_sentences(text, language=language))
    if gate.get("status") != "passed" or len(parts) != expected:
        return None
    return parts


def migrate_legacy_state(state: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Upgrade an explicitly paragraph-segmented task to sentence units.

    Existing translated paragraphs are changed only when source and target
    sentence counts match exactly.  Ambiguous paragraphs stay intact and are
    recorded in the migration gate, so a user can resolve them manually.
    The function is pure with respect to storage and is idempotent after the
    migration marker is written into the returned state.
    """
    if not isinstance(state, dict):
        return state, {"status": "skipped", "reason": "invalid_state"}
    if isinstance(state.get("tabular"), dict):
        return state, {"status": "skipped", "reason": "tabular_atomic"}
    segmentation = state.get("segmentation")
    if not isinstance(segmentation, dict):
        return state, {"status": "skipped", "reason": "no_segmentation_metadata"}
    # Tasks created before the segmentation metadata was introduced have a
    # completed source stage plus `source_paragraphs`, but no recorded mode.
    # They are the other legacy paragraph contract and should receive the same
    # gated upgrade.  A newly started task always writes `locked` before source
    # extraction, so an explicit paragraph choice cannot be mistaken for this
    # compatibility case.
    if (not segmentation.get("mode") and state.get("p1_done")
            and (state.get("source_paragraphs") or state.get("source_paras"))
            and not segmentation.get("locked")):
        segmentation["mode"] = "paragraph"
    if segmentation.get("mode") != "paragraph" or segmentation.get("locked"):
        return state, {"status": "skipped", "reason": "not_legacy_paragraph_mode"}
    if (segmentation.get("migration") or {}).get("version") == MIGRATION_VERSION:
        return state, dict(segmentation.get("migration") or {})

    source_paragraphs = [str(item or "").strip() for item in (
        state.get("source_paragraphs") or state.get("source_paras") or state.get("paras") or [])]
    pairs = state.get("pairs") or []
    paras = state.get("paras") or []
    if not source_paragraphs:
        segmentation["migration"] = {
            "version": MIGRATION_VERSION, "status": "skipped",
            "reason": "no_source_paragraphs",
        }
        segmentation["mode"] = DEFAULT_MODE
        segmentation["locked"] = True
        state["segmentation"] = segmentation
        return state, segmentation["migration"]
    if pairs and (len(pairs) != len(paras)
                  or len(source_paragraphs) != len(pairs)):
        report = {
            "version": MIGRATION_VERSION, "status": "blocked",
            "reason": "pair_paragraph_count_mismatch",
            "blocked_paragraphs": [],
        }
        segmentation["mode"] = DEFAULT_MODE
        segmentation["locked"] = True
        segmentation["migration"] = report
        state["segmentation"] = segmentation
        return state, report

    new_pairs: List[Dict[str, Any]] = []
    new_paras: List[str] = []
    new_ranges: List[Dict[str, Any]] = []
    blocked: List[Dict[str, Any]] = []
    split_count = 0
    for paragraph_index, source in enumerate(source_paragraphs):
        range_start = len(new_paras)
        pair = pairs[paragraph_index] if pairs and paragraph_index < len(pairs) else None
        if pair is not None and not isinstance(pair, dict):
            pair = None
        pair_source_mismatch = bool(
            pair is not None and str(pair.get("source") or "").strip() != source)
        if pair_source_mismatch:
            # A human may already have edited the source cell.  Never replace
            # that text with the old cleaned paragraph during migration.
            source = str(pair.get("source") or "").strip()
        source_parts, source_gate = _gate_sentence_parts(
            source, _split_sentences(source, language=state.get("source_lang")))
        target_parts = None
        if pair is not None and str(pair.get("target") or "").strip():
            target_parts = _split_text_field(
                pair.get("target"), len(source_parts),
                language=state.get("target_lang"))
        if pair_source_mismatch or source_gate.get("status") != "passed" or (
                pair is not None and str(pair.get("target") or "").strip()
                and target_parts is None):
            blocked.append({
                "paragraph_index": paragraph_index,
                "reason": "source_pair_mismatch" if pair_source_mismatch else
                source_gate.get("reason") if source_gate.get("status") != "passed"
                else "target_sentence_count_mismatch",
            })
            source_parts = [source]
            target_parts = [str(pair.get("target") or "")] if pair is not None else None
        else:
            if len(source_parts) > 1:
                split_count += 1

        for offset, source_part in enumerate(source_parts):
            new_paras.append(source_part)
            if pair is None:
                continue
            child = dict(pair)
            child["source"] = source_part
            if target_parts is not None:
                child["target"] = target_parts[offset]
            if offset > 0:
                uid = str(pair.get("segment_uid") or "")
                if uid:
                    child["segment_uid"] = f"{uid}-s{offset:03d}"
            # The old review evidence was paragraph-scoped.  Preserve the
            # translation text but require review again for every new unit.
            if len(source_parts) > 1:
                for key in ("reviewed", "review_status", "reviewed_at",
                            "human_accepted", "accepted_target"):
                    child.pop(key, None)
                child["target_provenance"] = "legacy_sentence_migration"
            new_pairs.append(child)
        separators, exact = _locate_parts(source, source_parts)
        new_ranges.append({
            "paragraph_index": paragraph_index,
            "start": range_start,
            "end": len(new_paras),
            "gate": {
                "status": "blocked" if any(
                    item.get("paragraph_index") == paragraph_index for item in blocked
                ) else "passed",
                "reason": next((item.get("reason") for item in blocked
                                if item.get("paragraph_index") == paragraph_index),
                               "lossless_sentence_split"),
                "characters_exact": _characters_exact(source_parts, source),
                "whitespace_exact": "".join(source_parts) == source,
                "separators_recorded": exact,
            },
            "separators": separators,
        })

    state["paras"] = new_paras
    if pairs:
        state["pairs"] = new_pairs
    segmentation["mode"] = DEFAULT_MODE
    segmentation["locked"] = True
    migration = {
        "version": MIGRATION_VERSION,
        "status": "partial" if blocked else "completed",
        "from_mode": "paragraph",
        "split_paragraph_count": split_count,
        "blocked_paragraphs": blocked,
        "gate": {
            "status": "blocked" if blocked else "passed",
            "blocked_count": len(blocked),
        },
    }
    segmentation["migration"] = migration
    segmentation["output_segment_count"] = len(new_paras)
    segmentation["split_paragraph_count"] = split_count
    segmentation["preserved_paragraph_count"] = len(source_paragraphs) - split_count
    segmentation["paragraph_ranges"] = new_ranges
    segmentation["gate"] = {
        "version": MIGRATION_VERSION,
        "status": "blocked" if blocked else "passed",
        "checked_paragraph_count": len(source_paragraphs),
        "blocked_paragraphs": blocked,
    }
    state["segmentation"] = segmentation
    return state, migration


__all__ = ["DEFAULT_MODE", "MIGRATION_VERSION", "RULES_VERSION", "SUPPORTED_MODES",
           "line_structure_mismatch", "mark_line_break_review",
           "migrate_legacy_state", "normalise_line_breaks",
           "reconstruct_source_paragraph", "resolve_mode", "segment_paragraphs",
           "source_line_text", "structured_line_text", "target_line_text"]
