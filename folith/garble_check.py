"""Detect garbled Latin fragments mixed into a Chinese translation.

The translator can occasionally return a Chinese sentence with fragments of
unrelated Latin text glued on or inserted between words (``强烈了oment``,
``一处arithm宅子``).  Those fragments are not source words, so the existing
source-residual and script-leak checks deliberately let them through: Latin is
allowed in Chinese text for names, brands and abbreviations, and the word was
not in the source segment.

This module adds a narrow, deterministic companion check.  The premise is
always "the source does not contain this token":

* Only Chinese targets are inspected.  Other target languages (Latin-script
  languages, Japanese, Korean, ...) are not judged because the same Latin run
  can be a normal target-language word.
* Only all-lowercase Latin tokens (letters, optionally followed by digits) are
  candidates.  Tokens with uppercase letters are treated as proper names or
  abbreviations and are never reported, even when they are absent from the
  source.  Tokens shorter than three characters are ignored as well.
* Anything already present in the source is allowed, as are preserve-glossary
  forms, URLs/emails/DOIs/placeholders/citations, HTML/XML tags and entities,
  quoted or bracketed originals, fenced/inline code, math spans and formula
  neighbours, and common unit/math-function tokens.

The result is an ``informational`` finding: it appears in the normal finding
list for the segment, never calls a model, never rewrites the target and never
blocks delivery or enters the automatic deterministic repair pass.
"""
from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

from . import script_leak

_CHINESE_SCRIPTS = frozenset({"han", "bopomofo", "latin"})
_MIN_TOKEN_LENGTH = 3

_LATIN_TOKEN_RE = re.compile(
    r"[A-Za-z][A-Za-z0-9]*(?:[_'’\-][A-Za-z0-9]+)*")

_TAG_RE = re.compile(r"</?[A-Za-z][^<>]{0,200}>")
_ENTITY_RE = re.compile(
    r"&(?:[A-Za-z][A-Za-z0-9]{1,15}|#\d{1,7}|#x[0-9A-Fa-f]{1,6});")
_PROTECTED_RE = re.compile(
    r"https?://[^\s<>\"'，。；、）】」』]+"
    r"|www\.[^\s<>\"'，。；、）】」』]+"
    r"|[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"
    r"|(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,}(?:/[^\s<>\"'，。；、）】」』]*)?"
    r"|(?:doi:\s*)?10\.\d{4,9}/[^\s<>\"']+"
    r"|%1\$[sd]|%[sd]"
    r"|\{\{[A-Za-z_][A-Za-z0-9_]*\}\}"
    r"|\{[A-Za-z_][A-Za-z0-9_]*\}"
    r"|\[\d+(?:[-,]\s*\d+)*\]",
    re.IGNORECASE)
_FENCED_CODE_RE = re.compile(r"```.*?```|~~~.*?~~~", re.DOTALL)
_CODE_ELEMENT_RE = re.compile(
    r"<(?:code|pre)\b[^>]*>.*?</(?:code|pre)>", re.DOTALL | re.IGNORECASE)
_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
_MATH_RE = re.compile(
    r"\$\$.*?\$\$|\$[^$\n]+\$|\\\[.*?\\\]|\\\(.*?\\\)", re.DOTALL)
_SINGLE_QUOTED_RE = re.compile(r"(?<![A-Za-z])'[^'\n]{1,200}'(?![A-Za-z])")
_LATEX_COMMAND_RE = re.compile(r"\\[A-Za-z]+")
_CALL_RE = re.compile(r"\b[A-Za-z_][A-Za-z0-9_.]*\s*\([^()\n]{0,200}\)")
_PATH_RE = re.compile(
    r"(?:[A-Za-z]:\\|\.{0,2}/)[A-Za-z0-9_.~%+\-/\\]+")

_QUOTE_PAIRS = (
    ("「", "」"), ("『", "』"), ("«", "»"), ("“", "”"), ("‘", "’"),
    ("《", "》"), ("〈", "〉"), ("【", "】"), ("(", ")"), ("（", "）"),
    ("[", "]"), ("〔", "〕"),
)
_QUOTE_CLOSES = dict(_QUOTE_PAIRS)

_FORMULA_CHARS = frozenset(
    "=+−-×÷^*/≈≠≤≥<>±∑∏√∫∞∂∇"
    "⁰¹²³⁴⁵⁶⁷⁸⁹₀₁₂₃₄₅₆₇₈₉")

#: Common units, scientific abbreviations and short math function words.
_UNIT_TOKENS = frozenset("""
km cm mm um nm pm kg mg ug ng ml cl dl l ml s ms us ns min hr sec hour day
hz khz mhz ghz thz w kw mw gw v kv mv a ma kwh mwh wh
pa kpa mpa gpa n kn j kj mj cal kcal btu mol mmol umol ppm ppb ppq
kib mib gib tib kb mb gb tb pb bps kbps mbps gbps tbps
px pt em rem vw vh mph kph kmh kmph rpm lb lbs oz ft yd mi acre ha
bar mbar atm psi deg
sin cos tan cot sec csc log ln exp lim max sup inf abs mod gcd lcm
alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu nu xi
omicron pi rho sigma tau upsilon phi chi psi omega
""".split())

#: Standard title/editorial abbreviations when they survive as lowercase.
_TITLE_TOKENS = frozenset({
    "mr", "mrs", "ms", "dr", "prof", "sr", "jr", "st", "vs", "etc",
    "eg", "ie", "cf", "no", "vol", "fig", "eq", "ref", "ch", "sec",
    "pp", "ed", "eds", "approx", "al", "univ", "dept",
})


def _mask_bracketed(text: str) -> str:
    """Blank out quoted/bracketed originals without changing string length."""
    value = str(text or "")
    paired_double = value.count('"') % 2 == 0
    stack: List[str] = []
    output: List[str] = []
    for character in value:
        if stack:
            if character == stack[-1]:
                stack.pop()
            output.append(" ")
            continue
        if character == '"' and paired_double:
            stack.append('"')
            output.append(" ")
            continue
        closer = _QUOTE_CLOSES.get(character)
        if closer is not None:
            stack.append(closer)
            output.append(" ")
            continue
        output.append(character)
    return "".join(output)


def _blank(match: re.Match) -> str:
    return " " * len(match.group(0))


def _masked_target(target: str) -> str:
    value = str(target or "")
    for pattern in (
            _FENCED_CODE_RE, _CODE_ELEMENT_RE, _INLINE_CODE_RE, _MATH_RE,
            _SINGLE_QUOTED_RE, _TAG_RE, _ENTITY_RE, _PROTECTED_RE, _PATH_RE,
            _LATEX_COMMAND_RE, _CALL_RE):
        value = pattern.sub(_blank, value)
    return _mask_bracketed(value)


def _source_tokens(source: str) -> set[str]:
    tokens: set[str] = set()
    for match in _LATIN_TOKEN_RE.finditer(str(source or "")):
        token = match.group(0).casefold()
        tokens.add(token)
        if token.endswith("'s") or token.endswith("’s"):
            tokens.add(token[:-2])
    return tokens


def _in_source(token: str, tokens: set[str]) -> bool:
    key = token.casefold()
    if key in tokens:
        return True
    if key.endswith(("'s", "’s")) and key[:-2] in tokens:
        return True
    if key + "s" in tokens or key + "'s" in tokens or key + "’s" in tokens:
        return True
    if key.endswith("s") and key[:-1] in tokens:
        return True
    parts = [part for part in re.split(r"[-_'’]", key) if part]
    return len(parts) > 1 and all(part in tokens for part in parts)


def _glossary_tokens(glossary: Optional[Iterable[Any]]) -> set[str]:
    tokens: set[str] = set()
    for entry in glossary or ():
        if not isinstance(entry, Mapping):
            continue
        if str(entry.get("behavior") or "") != "preserve":
            continue
        for key in ("source", "target", "preferred", "proposed_target"):
            value = entry.get(key)
            if isinstance(value, str):
                tokens.update(
                    match.group(0).casefold()
                    for match in _LATIN_TOKEN_RE.finditer(value))
        for key in ("forms", "source_forms", "aliases"):
            values = entry.get(key)
            if isinstance(values, (list, tuple, set)):
                for value in values:
                    if isinstance(value, str):
                        tokens.update(
                            match.group(0).casefold()
                            for match in _LATIN_TOKEN_RE.finditer(value))
    return tokens


def _adjacent_to_formula(text: str, start: int, end: int) -> bool:
    left = start - 1
    while left >= 0 and text[left].isspace():
        left -= 1
    right = end
    while right < len(text) and text[right].isspace():
        right += 1
    if left >= 0 and text[left] in _FORMULA_CHARS:
        return True
    return right < len(text) and text[right] in _FORMULA_CHARS


def chinese_target(target_lang: str) -> bool:
    """True only for a target language whose scripts are Han (+ Latin)."""
    allowed = script_leak.allowed_scripts(str(target_lang or ""))
    return allowed == _CHINESE_SCRIPTS


def foreign_fragments(
    source: str,
    target: str,
    target_lang: str,
    *,
    glossary: Optional[Sequence[Mapping[str, Any]]] = None,
) -> List[str]:
    """Return all-lowercase Latin tokens in *target* that *source* lacks.

    Returns ``[]`` for non-Chinese targets, for empty text and for targets
    whose tokens are all protected or traceable to the source/glossary.
    """
    if not chinese_target(target_lang):
        return []
    src = "" if source is None else str(source)
    tgt = "" if target is None else str(target)
    if not src.strip() or not tgt.strip() or src == tgt:
        return []
    source_tokens = _source_tokens(src)
    allowed = _glossary_tokens(glossary)
    masked = _masked_target(tgt)
    found: List[str] = []
    seen: set[str] = set()
    for match in _LATIN_TOKEN_RE.finditer(masked):
        token = match.group(0)
        key = token.casefold()
        if key in seen:
            continue
        if len(token) < _MIN_TOKEN_LENGTH:
            continue
        # Proper names, abbreviations and brands keep at least one uppercase
        # letter; only lowercase fragments are treated as garble candidates.
        if token != token.lower():
            continue
        if "_" in token:
            continue
        if key in _UNIT_TOKENS or key in _TITLE_TOKENS or key in allowed:
            continue
        if _in_source(token, source_tokens):
            continue
        if _adjacent_to_formula(masked, match.start(), match.end()):
            continue
        seen.add(key)
        found.append(token)
    return found


def check_garbled_output(
    source: str,
    target: str,
    target_lang: str,
    segment_index: int,
    *,
    glossary: Optional[Sequence[Mapping[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """Build the report-only informational finding for garbled Latin fragments."""
    fragments = foreign_fragments(
        source, target, target_lang, glossary=glossary)
    if not fragments:
        return []
    from .engine.glossary_checks import _deterministic_finding

    shown = "、".join(f"「{item}」" for item in fragments)
    return [_deterministic_finding(
        segment_index, "informational", "translation_completion",
        "译文里出现疑似乱码的外文片段",
        f"译文中有原文没有的拉丁字母片段（{shown}），"
        "疑似模型输出混入的乱码或未完成的残片。",
        "对照原文检查这一段，删除或改写这些片段；"
        "若确属需要保留的专名、缩写、代码或术语，可保留并确认。",
        source_span=None,
        target_span=fragments[0],
        reason=f"译文含原文没有的外文片段：{shown}",
        kind="garbled_output",
        detected_text="、".join(fragments),
    )]
