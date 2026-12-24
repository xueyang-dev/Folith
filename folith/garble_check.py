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
  candidates.  Tokens with uppercase letters (mixed-case fragments such as
  ``NPs`` or ``NIH``, and abbreviations such as ``NASA``) are treated as proper
  names or abbreviations and are never reported, even when they are absent from
  the source; this is a deliberate limitation.  Tokens shorter than three
  characters are ignored as well.
* Token recognition covers all Unicode Latin letters, including accented and
  extended letters, rather than only ASCII.  Both sides are compared after
  NFKC, curly-quote folding and diacritic stripping, so ``ﬁnal`` matches
  ``final``, ``o’clock`` matches ``o'clock`` and NFC/NFD spellings agree;
  German umlauts are also compared with their ``ae``/``oe``/``ue`` spelling.
  The fragment returned is always the original substring of the target, so
  ``target_span`` can locate it.
* Nobiliary/name particles (``van``, ``von``, ``de`` ...) are ignored when they
  sit directly next to a capitalised Latin word, but standalone they remain
  ordinary candidates.
* Quoted passages are masked only when the whole passage is foreign (contains
  no Han characters).  A dialogue quote containing Chinese text is inspected
  like ordinary prose, while parentheses, square brackets and book-title marks
  keep their unconditional masking.
* Anything already present in the source is allowed, as are preserve-glossary
  forms, a small whitelist of Latin-script loanwords routinely written in
  Chinese prose, URLs/emails/DOIs/placeholders/citations, HTML/XML tags and
  entities, fenced/inline code, math spans and formula neighbours, and common
  unit/math-function tokens.

The result is an ``informational`` finding: it appears in the normal finding
list for the segment, never calls a model, never rewrites the target and never
blocks delivery or enters the automatic deterministic repair pass.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from . import script_leak

_CHINESE_SCRIPTS = frozenset({"han", "bopomofo", "latin"})
_MIN_TOKEN_LENGTH = 3

#: Every Unicode Latin letter (Basic Latin, Latin-1 Supplement, Latin Extended
#: A/B/C/D/E, IPA/phonetic extensions, ligatures and fullwidth Latin) plus
#: combining marks so decomposed (NFD) accented words stay one token.
_LATIN_LETTERS = (
    "A-Za-z"
    "\u00c0-\u00d6\u00d8-\u00f6\u00f8-\u02af"
    "\u0300-\u036f"
    "\u1d00-\u1d25\u1d62-\u1d65\u1d6b-\u1d77\u1d79-\u1d9a"
    "\u1e00-\u1eff"
    "\u2071\u207f\u2090-\u209c"
    "\u2c60-\u2c7c\u2c7e-\u2c7f"
    "\ua722-\ua787\ua78b-\ua7ca\ua7d0-\ua7d1\ua7d3"
    "\ua7d5-\ua7d9\ua7f5-\ua7ff"
    "\uab30-\uab5a\uab60-\uab68"
    "\ufb00-\ufb06"
    "\uff21-\uff3a\uff41-\uff5a"
    "\U0001df00-\U0001df1e"
)

_LATIN_TOKEN_RE = re.compile(
    rf"[{_LATIN_LETTERS}][{_LATIN_LETTERS}0-9]*"
    rf"(?:[_'’\-][{_LATIN_LETTERS}0-9]+)*")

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

#: Brackets whose contents are always treated as deliberately kept original
#: text: parentheses, square brackets and book-title marks.
_ALWAYS_MASK_PAIRS = (
    ("《", "》"), ("〈", "〉"), ("【", "】"),
    ("(", ")"), ("（", "）"), ("[", "]"), ("〔", "〕"),
)
#: Quotation marks: masked only when their content contains no Han character.
_QUOTE_PAIRS = (
    ("「", "」"), ("『", "』"), ("«", "»"), ("‹", "›"),
    ("“", "”"), ("‘", "’"),
)
_BRACKET_OPENERS = {
    opener: (closer, "always") for opener, closer in _ALWAYS_MASK_PAIRS}
_BRACKET_OPENERS.update({
    opener: (closer, "quote") for opener, closer in _QUOTE_PAIRS})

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

#: Nobiliary/name particles.  They are ignored only when adjacent to a
#: capitalised Latin word; standalone they remain ordinary candidates.
_NAME_PARTICLES = frozenset("""
van von der den dem de del della di da du des la le bin ibn al el
dos das do ten ter vom zum zur zu op dei degli delle lo bint abd
""".split())

#: Common Latin-script loanwords and technical abbreviations that Chinese
#: written prose routinely keeps as-is.  Inclusion requires that the form is
#: lexicalised in Chinese writing (not an ordinary English word with a normal
#: Chinese rendering) and not merely a proper name or brand.  Ordinary English
#: words such as ``sometimes``, ``because`` or ``the`` never belong here.
_LATIN_LOANWORD_WHITELIST = frozenset("""
email app blog vlog wifi web logo emoji demo bug podcast café online offline
pdf html npm api url vip ppt cpu gpu gdp cpi kpi seo sms gps json xml sql css
http https jpg png gif mp3 mp4
""".split())

_QUOTE_FOLD = str.maketrans({
    "\u2018": "'", "\u2019": "'", "\u201a": "'", "\u201b": "'",
    "\u02bc": "'", "\uff07": "'",
    "\u201c": '"', "\u201d": '"', "\u201e": '"', "\u2033": '"',
})
_GERMAN_EXPANSION = str.maketrans({
    "ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss",
})
_LATIN_FOLD = str.maketrans({
    "ø": "o", "æ": "ae", "œ": "oe", "ß": "ss", "đ": "d", "ð": "d",
    "ł": "l", "Ŀ": "l", "þ": "th", "ħ": "h", "ŧ": "t", "ı": "i",
    "ĸ": "k", "ŋ": "ng", "ə": "e", "ɐ": "a", "ⱥ": "a", "ƀ": "b",
    "ɨ": "i", "ʉ": "u", "ɯ": "m", "ɵ": "o", "ɖ": "d", "ɗ": "d",
    "ɫ": "l", "ɬ": "l", "ɭ": "l", "ǝ": "e",
})


def _fold_latin(text: str, *, german: bool = False) -> str:
    """Normalise a Latin token for comparison, discarding accents."""
    value = unicodedata.normalize("NFKC", str(text or ""))
    value = value.translate(_QUOTE_FOLD).casefold()
    if german:
        value = value.translate(_GERMAN_EXPANSION)
    value = unicodedata.normalize("NFKD", value)
    value = "".join(
        character for character in value
        if not unicodedata.category(character).startswith("M"))
    return value.translate(_LATIN_FOLD)


def _token_keys(token: str) -> Tuple[str, ...]:
    """Comparison keys for a token: accent-folded form and German expansion."""
    base = _fold_latin(token)
    expanded = _fold_latin(token, german=True)
    if expanded == base:
        return (base,)
    return (base, expanded)


_WHITELIST_KEYS = frozenset(
    key for word in _LATIN_LOANWORD_WHITELIST
    for key in _token_keys(word))


def _contains_han(text: str) -> bool:
    return any(script_leak.script_of(character) == "han"
               for character in text)


def _mask_bracketed(text: str) -> str:
    """Blank out kept quoted/bracketed originals without changing length."""
    value = str(text or "")
    paired_double = value.count('"') % 2 == 0
    spans: List[Tuple[int, int, str]] = []
    stack: List[Tuple[str, str, int]] = []
    for index, character in enumerate(value):
        if stack and character == stack[-1][0]:
            _closer, kind, start = stack.pop()
            spans.append((start, index, kind))
            continue
        if character == '"' and paired_double:
            stack.append(('"', "quote", index))
            continue
        opener = _BRACKET_OPENERS.get(character)
        if opener is not None:
            closer, kind = opener
            stack.append((closer, kind, index))
            continue
    for _closer, kind, start in stack:
        spans.append((start, len(value), kind))
    if not spans:
        return value
    blank = [False] * len(value)
    for start, close, kind in spans:
        if kind == "always":
            should_mask = True
        else:
            should_mask = not _contains_han(value[start + 1:close])
        if should_mask:
            end = close + 1 if close < len(value) else len(value)
            for position in range(start, end):
                blank[position] = True
    return "".join(
        " " if blank[position] else character
        for position, character in enumerate(value))


def _blank(match: re.Match) -> str:
    return " " * len(match.group(0))


def _blank_foreign_single_quotes(match: re.Match) -> str:
    value = match.group(0)
    if _contains_han(value):
        return value
    return " " * len(value)


def _masked_target(target: str) -> str:
    value = str(target or "")
    for pattern in (
            _FENCED_CODE_RE, _CODE_ELEMENT_RE, _INLINE_CODE_RE, _MATH_RE):
        value = pattern.sub(_blank, value)
    value = _SINGLE_QUOTED_RE.sub(_blank_foreign_single_quotes, value)
    for pattern in (
            _TAG_RE, _ENTITY_RE, _PROTECTED_RE, _PATH_RE,
            _LATEX_COMMAND_RE, _CALL_RE):
        value = pattern.sub(_blank, value)
    return _mask_bracketed(value)


def _add_token_keys(tokens: set[str], token: str) -> None:
    for key in _token_keys(token):
        tokens.add(key)
        if key.endswith("'s"):
            tokens.add(key[:-2])


def _source_tokens(source: str) -> set[str]:
    tokens: set[str] = set()
    for match in _LATIN_TOKEN_RE.finditer(str(source or "")):
        _add_token_keys(tokens, match.group(0))
    return tokens


def _key_in_source(key: str, tokens: set[str]) -> bool:
    if key in tokens:
        return True
    if key.endswith("'s") and key[:-2] in tokens:
        return True
    if key + "s" in tokens or key + "'s" in tokens:
        return True
    if key.endswith("s") and key[:-1] in tokens:
        return True
    parts = [part for part in re.split(r"[-_']", key) if part]
    return len(parts) > 1 and all(part in tokens for part in parts)


def _in_source(keys: Tuple[str, ...], tokens: set[str]) -> bool:
    return any(_key_in_source(key, tokens) for key in keys)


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
                for match in _LATIN_TOKEN_RE.finditer(value):
                    _add_token_keys(tokens, match.group(0))
        for key in ("forms", "source_forms", "aliases"):
            values = entry.get(key)
            if isinstance(values, (list, tuple, set)):
                for value in values:
                    if isinstance(value, str):
                        for match in _LATIN_TOKEN_RE.finditer(value):
                            _add_token_keys(tokens, match.group(0))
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


def _adjacent_to_capitalized_latin(
        masked: str, matches: Sequence[re.Match], index: int) -> bool:
    """True when the token touches a capitalised Latin word, possibly across
    other lowercase name particles (``van``, ``der``)."""
    for step in (-1, 1):
        previous = index
        neighbour = index + step
        while 0 <= neighbour < len(matches):
            left, right = (
                (previous, neighbour) if previous < neighbour
                else (neighbour, previous))
            gap = masked[matches[left].end():matches[right].start()]
            if any(character.isalnum() for character in gap):
                break
            word = matches[neighbour].group(0)
            if word[:1].isupper():
                return True
            if word.casefold() not in _NAME_PARTICLES:
                break
            previous = neighbour
            neighbour += step
    return False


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
    matches = list(_LATIN_TOKEN_RE.finditer(masked))
    found: List[str] = []
    seen: set[str] = set()
    for index, match in enumerate(matches):
        token = match.group(0)
        if len(token) < _MIN_TOKEN_LENGTH:
            continue
        # Mixed-case tokens (proper names, abbreviations, NPs/NIH) are a
        # documented blind spot; only lowercase fragments are candidates.
        if token != token.lower():
            continue
        if "_" in token:
            continue
        keys = _token_keys(token)
        key = keys[0]
        if any(item in _WHITELIST_KEYS for item in keys):
            continue
        if (key in _UNIT_TOKENS or key in _TITLE_TOKENS
                or any(item in allowed for item in keys)):
            continue
        if (key in _NAME_PARTICLES
                and _adjacent_to_capitalized_latin(masked, matches, index)):
            continue
        if _in_source(keys, source_tokens):
            continue
        if _adjacent_to_formula(masked, match.start(), match.end()):
            continue
        if key in seen:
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
