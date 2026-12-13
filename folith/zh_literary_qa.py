"""Deterministic Chinese literary style and translation-pollution QA rules (#793).

All checks in this module apply only when the target language is Chinese
(Simplified Chinese, Traditional Chinese, or ``zh*`` tags) and return standard
``_deterministic_finding`` dicts with ``detector="Chinese Literary QA"``.

Rules implemented:
1. ``duplicate_em_dash`` — repeated or space-split em-dashes (e.g. ``—— ——``,
   ``———``) unless the source itself contains a duplicate em-dash pattern.
2. ``heading_bilingual_gloss`` & ``untranslated_heading`` — literary heading
   lines that keep an English title alongside a Chinese parenthetical gloss
   (e.g. ``Tidelines（潮线）——``) or leave an English heading untranslated with
   only added punctuation/dashes (e.g. ``Easy jets ——``).  Technical/academic
   headings and locked ``preserve`` entries are exempt (#849).
3. ``literary_english_gloss`` — extraneous English parenthetical glosses after
   Chinese words/phrases in literary prose (including nested parentheses).
   Explicit nonfiction genres suppress the rule (memoir/essay/biography and
   nonfiction *about* literature); ambiguous literary profiles default to on.
   Proper names, person names, foreign terms, locked glossary entries, source
   parentheticals, work titles, quoted originals, acronyms, codes, units and
   citations are exempt so reader-facing apparatus is never auto-deleted (#849).
4. ``zh_curly_single_quote`` — outer-level English curly single quote pairs
   ``‘...’`` (U+2018…U+2019) not nested inside ``“...”``, ASCII ``"..."``, or
   ``「...」``/``『...』``, while exempting legitimate nested single quotes and
   English apostrophes.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

from folith import style_profile as _style_profile
from folith.engine.glossary_checks import (
    _deterministic_finding,
    is_no_translation_needed,
)
from folith.textual import language_tag, normalize_language

DETECTOR_NAME = "Chinese Literary QA"

# ---------------------------------------------------------------------------
# Language & genre gates
# ---------------------------------------------------------------------------

_CHINESE_TARGET_LABELS = frozenset({
    "简体中文", "繁体中文", "繁體中文", "中文", "汉语", "漢語", "普通话", "国语", "國語",
    "chinese", "simplified chinese", "traditional chinese",
    "chi_sim", "chi_tra", "zh", "zho", "cmn", "yue",
})
_ZH_TAG_RE = re.compile(r"^zh(?:[-_][a-z0-9]{2,8})*$")
_TRAD_ZH_LABELS = frozenset({
    "繁体中文", "繁體中文", "traditional chinese", "chi_tra",
})
_TRAD_ZH_TAG_RE = re.compile(r"^zh[-_](?:tw|hk|mo|hant)(?:[-_][a-z0-9]{2,8})*$")

_LITERARY_PROFILE_MARKERS = (
    "文学", "叙事", "随笔", "游记", "传记", "纪实文学", "非虚构文学", "自然文学",
    "小说", "诗", "散文", "戏剧", "剧本", "童话", "故事", "回忆录",
    "literary", "literature", "narrative", "fiction", "novel", "poetry", "poem",
    "memoir", "biography", "essay", "travelogue", "drama", "short story",
)
_NON_LITERARY_PROFILE_MARKERS = (
    "学术", "论文", "专著", "教材", "研究", "评论", "综述",
    "理论", "写作", "报道", "新闻",
    "技术", "手册", "文档", "指南", "教程", "规范", "api", "白皮书",
    "法律", "合同", "协议", "条例", "法规", "判例", "诉讼",
    "宣传", "营销", "广告", "推广", "公关", "新闻稿",
    "商业", "商务", "金融", "经济", "医学", "临床", "工程", "计算机", "软件", "报告", "财经",
    "academic", "thesis", "paper", "monograph", "textbook", "review",
    # Nonfiction *about* literature: "novel studies", "fiction writing",
    # "drama criticism" must not be read as fiction genres (#849).
    "studies", "criticism", "theory", "writing", "reportage", "journalism", "news",
    "technical", "manual", "documentation", "guide", "specification", "tutorial",
    "legal", "contract", "agreement", "statute", "regulation", "law",
    "marketing", "publicity", "advertising", "promotional", "press release",
    "business", "commercial", "finance", "economics", "medical", "clinical",
    "engineering", "computer", "software", "report", "scientific",
)
_NON_LITERARY_STYLE_IDS = frozenset({
    "academic", "technical", "legal", "professional", "publicity",
})
#: Nonfiction genres where an English parenthetical is useful reader-facing
#: apparatus (a first-occurrence name, a work's original title, a term the
#: author is discussing), not translation pollution (#849).
_NONFICTION_GLOSS_MARKERS = (
    "回忆录", "自传", "传记", "纪实", "非虚构", "散文", "随笔", "游记",
    "报告文学", "新闻特稿", "理论", "写作", "报道", "新闻", "研究", "评论", "综述",
    "memoir", "autobiography", "biography", "nonfiction", "non-fiction",
    "essay", "travelogue", "reportage", "literary journalism",
    # Nonfiction about literature and news/reportage are not fiction: their
    # English parentheticals are reader-facing apparatus (#849).
    "studies", "criticism", "theory", "writing", "journalism", "news",
)


def is_chinese_target(target_lang: str) -> bool:
    """Return True when *target_lang* refers to Simplified/Traditional Chinese."""
    norm = normalize_language(target_lang)
    if not norm:
        return False
    if norm in _CHINESE_TARGET_LABELS or _ZH_TAG_RE.match(norm):
        return True
    base_tag = language_tag(target_lang).split("-", 1)[0].casefold()
    return base_tag in {"zh", "zho", "cmn", "yue"}


def is_traditional_chinese_target(target_lang: str) -> bool:
    """Return True when *target_lang* explicitly targets Traditional Chinese."""
    norm = normalize_language(target_lang)
    if not norm:
        return False
    return norm in _TRAD_ZH_LABELS or bool(_TRAD_ZH_TAG_RE.match(norm))


def _profile_literary_verdict(profile: Any) -> Optional[bool]:
    """Classify a single document/section profile as literary (True/False/None)."""
    if not isinstance(profile, dict) or not profile:
        return None
    if isinstance(profile.get("literary"), bool):
        return profile["literary"]

    for key in ("selected", "recommended_style", "style_profile_id"):
        val = str(profile.get(key) or "").strip().casefold()
        if val == "literary":
            return True
        if val in _NON_LITERARY_STYLE_IDS:
            return False

    inferred = _style_profile.infer_style_profile_id(profile)
    if inferred == "literary":
        return True
    if inferred in _NON_LITERARY_STYLE_IDS:
        return False

    genre = str(profile.get("genre") or "").strip().casefold()
    style = str(profile.get("style") or "").strip().casefold()
    role = str(profile.get("role") or "").strip().casefold()
    domain = str(profile.get("domain") or "").strip().casefold()

    primary = " ".join(part for part in (genre, style, role) if part)
    if primary:
        if any(marker in primary for marker in _NON_LITERARY_PROFILE_MARKERS):
            return False
        if any(marker in primary for marker in _LITERARY_PROFILE_MARKERS):
            return True

    if domain:
        if any(marker in domain for marker in _NON_LITERARY_PROFILE_MARKERS):
            return False
        if any(marker in domain for marker in ("文学", "literature", "fiction", "叙事", "narrative")):
            return True
    return None


def is_literary_context(
    document_profile: Optional[Dict[str, Any]] = None,
    section_profile: Optional[Dict[str, Any]] = None,
    *,
    literary: Optional[bool] = None,
) -> bool:
    """Return True only when explicit flag or profile signals literary/narrative prose.

    When neither ``document_profile`` nor ``section_profile`` specifies a
    literary genre (or when either explicitly points to academic/technical/legal/
    business prose), returns ``False`` to prevent false positives.
    """
    if literary is not None:
        return bool(literary)
    sec_verdict = _profile_literary_verdict(section_profile)
    if sec_verdict is not None:
        return sec_verdict
    doc_verdict = _profile_literary_verdict(document_profile)
    if doc_verdict is not None:
        return doc_verdict
    return False


def _profile_nonfiction_verdict(profile: Any) -> Optional[bool]:
    """Classify a profile as nonfiction prose (memoir/essay/biography), if stated."""
    if not isinstance(profile, dict) or not profile:
        return None
    if isinstance(profile.get("nonfiction"), bool):
        return profile["nonfiction"]
    primary = " ".join(
        str(profile.get(key) or "").strip().casefold()
        for key in ("genre", "style", "role")
    )
    if primary.strip() and any(
            marker in primary for marker in _NONFICTION_GLOSS_MARKERS):
        return True
    domain = str(profile.get("domain") or "").strip().casefold()
    if domain and any(
            marker in domain for marker in ("非虚构", "nonfiction", "non-fiction")):
        return True
    return None


def _profile_fiction_verdict(profile: Any) -> Optional[bool]:
    """Classify a profile as an explicitly fictional genre, if stated.

    Genre-less literary profiles deliberately return ``None`` instead of
    guessing: the caller falls back to the conservative default (rule enabled,
    proper names and terminology exempted).  The genre markers themselves come
    from :mod:`folith.style_profile`, so this rule and the product's auto style
    switch share one contract.
    """
    if not isinstance(profile, dict) or not profile:
        return None
    if isinstance(profile.get("fiction"), bool):
        return profile["fiction"]
    genre = str(profile.get("genre") or "").strip()
    if not genre:
        return None
    return bool(_style_profile.is_fiction_profile(profile))


def is_english_gloss_context(
    document_profile: Optional[Dict[str, Any]] = None,
    section_profile: Optional[Dict[str, Any]] = None,
    *,
    literary: Optional[bool] = None,
) -> bool:
    """Return True when the English-gloss style rule should run.

    The rule is a literary-prose rule, so an explicit non-literary style keeps
    it off.  Explicit nonfiction genres (memoir, essay, biography, reportage,
    literary studies) keep it off too: there the glosses are reader-facing
    apparatus (#849).  Explicit fiction genres enable it.  When the profile is
    literary but its genre is missing or ambiguous (``domain=文学`` with no
    genre, a bare ``style=literary``, poetry), the conservative default is to
    **enable** the rule and rely on the content-level proper-name / term
    exemptions instead of silently turning the whole rule off.
    """
    if not is_literary_context(
            document_profile, section_profile, literary=literary):
        return False
    if _profile_nonfiction_verdict(section_profile):
        return False
    if _profile_fiction_verdict(section_profile):
        return True
    if _profile_nonfiction_verdict(document_profile):
        return False
    if _profile_fiction_verdict(document_profile):
        return True
    if literary is not None:
        return bool(literary)
    # Literary signal with no reliable fiction/nonfiction genre: conservative
    # default is on; _is_reader_facing_gloss filters names and foreign terms.
    return True


# ---------------------------------------------------------------------------
# Shared lexical patterns & exemption helpers
# ---------------------------------------------------------------------------

_HAN_RE = re.compile(
    r"[\u3400-\u4DBF\u4E00-\u9FFF\U00020000-\U0002A6DF"
    r"\U0002A700-\U0002CEAF\U0002CEB0-\U0002EBEF]"
)
_LATIN_WORD_RE = re.compile(r"[A-Za-z][A-Za-z'’-]*")
_FALLBACK_PRESERVE_RE = re.compile(
    r"https?://\S+|www\.\S+|[\w.+-]+@[\w-]+(?:\.[\w-]+)+|10\.\d{4,9}/\S+|\{\{?\w+\}\}?"
)
_ROMAN_UPPER_RE = re.compile(
    r"^M{0,3}(?:CM|CD|D?C{0,3})(?:XC|XL|L?X{0,3})(?:IX|IV|V?I{0,3})$"
)
_ROMAN_LOWER_SMALL = frozenset({
    "i", "ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x", "xi", "xii",
})

# Rule 1: duplicate / space-split em-dashes
_DUPLICATE_EM_DASH_RE = re.compile(r"[—―]+(?:[ \t\u00a0\u3000]+[—―]+)+|[—―]{3,}")
_SRC_DASH_RE = re.compile(r"[—―–]|--+")
#: English manuscripts write em dashes as ``--``: a source that already has
#: ``-- --`` or ``---`` is not evidence of Chinese punctuation pollution.
_SRC_DUPLICATE_ASCII_DASH_RE = re.compile(r"-{3,}|-{2,}(?:[ \t\u00a0\u3000]+-{2,})+")

# Rule 2: heading classification & patterns
_HEADING_ROLE_MARKERS = (
    "heading", "title", "subtitle", "chapter", "section_title", "part_title",
    "h1", "h2", "h3", "h4", "h5", "h6", "标题", "章节标题", "小标题", "章题",
)
_BODY_ROLE_MARKERS = frozenset({
    "body", "paragraph", "prose", "body_text", "footnote", "正文", "脚注",
})
_ZH_HEADING_PREFIX_RE = re.compile(
    r"^(?:"
    r"第\s*[一二三四五六七八九十百千万零〇兩两0-9]+\s*"
    r"(?:部分|章|节|節|回|篇|卷|幕|辑|輯|册|冊|编|編|部)"
    r"|"
    r"(?:序言|前言|引言|导言|绪论|尾声|后记|跋|附录|目录|致谢|楔子|引子)"
    r")(?:\s*[:：—―\-、.]\s*|\s+|$)"
)
_EN_HEADING_PREFIX_RE = re.compile(
    r"^(?:part|chapter|section|book|act|scene|volume|vol\.|appendix|"
    r"prologue|epilogue|preface|introduction|foreword|afterword|conclusion)"
    r"(?:\s+(?:[IVXLCDM]+|\d+|one|two|three|four|five|six|seven|eight|nine|ten|"
    r"eleven|twelve|first|second|third))?"
    r"(?:\s*[:.\-—―]\s*|\s+|$)",
    re.IGNORECASE,
)
_TRAILING_DASH_RE = re.compile(r"[—―]{1,2}\s*$")
_SRC_TERMINAL_SENTENCE_RE = re.compile(r"[.!?][\"”’)\]]*$")
_HEADING_BILINGUAL_GLOSS_RE = re.compile(
    r"(?<![A-Za-z0-9])"
    r"(?P<latin>[A-Za-z][A-Za-z0-9'’\-]*(?:[\s:,&/\-]+[A-Za-z0-9'’\-]+){0,11})"
    r"\s*(?P<open>[（(])\s*(?P<gloss>[^()（）]+?)\s*(?P<close>[）)])"
)

# Rule 3: literary parenthetical English glosses & exemptions
_INNERMOST_PAREN_RE = re.compile(r"(?P<open>[（(])\s*(?P<inner>[^()（）]+?)\s*(?P<close>[）)])")
_ALLCAPS_ACRONYM_RE = re.compile(
    r"^(?:[A-Z]{2,6}s?|[A-Z]{2,}(?:[0-9/\-&.]+[A-Z0-9]*)+s?)$"
)
_LONG_ACRONYMS = frozenset({"INTERPOL", "UNFCCC", "UNCLOS", "EURATOM"})
_DOTTED_ABBREV_RE = re.compile(r"^(?:[A-Za-z]\.){2,}$")
_STANDARD_CODE_RE = re.compile(r"^[A-Z]{2,8}(?:[/\-][A-Z]{1,4})?[\s\-/]+\d[\w.\-/]*$")
_DECADE_RE = re.compile(r"^['’]?\d{2,4}s(?:\s*[-–—]\s*['’]?\d{2,4}s)?$")
_NUMBER_UNIT_RE = re.compile(
    r"^[+-]?\d+(?:[.,]\d+)?(?:\s*[-–—~]\s*[+-]?\d+(?:[.,]\d+)?)?\s*"
    r"(?:°[CF]|℃|℉|[A-Za-zµμ/%]{1,6}(?:/[A-Za-z]{1,4})?)$"
)
_COMPOUND_UNIT_RE = re.compile(
    r"^(?:km|m|cm|mm|mg|g|kg|ml|mL|L|µg|ug|mol|kcal|kW|MW|KB|MB|GB|TB)/"
    r"(?:h|hr|s|min|L|mL|dL|kg|g|m[23²³]|cm[23²³]|day|yr)$"
)
_CHEM_FORMULA_RE = re.compile(r"^(?:[A-Z][a-z]?\d+)+(?:[A-Z][a-z]?\d*)*$")
_CITATION_REF_RE = re.compile(
    r"^(?:figs?\.?|figures?|tabs?\.?|tables?|eqs?\.?|equations?|"
    r"pp?\.?|pages?|vols?\.?|nos?\.?|chs?\.?|chapters?|secs?\.?|sections?|"
    r"arts?\.?|lines?|ll?\.?|§§?|c\.|ca\.|circa|b\.|d\.|r\.|fl\.)\s*"
    r"[\dIVXLCDMivxlcdm][\w.\-–—,\s]*$",
    re.IGNORECASE,
)
_AUTHOR_YEAR_RE = re.compile(r"(?:,|et\s+al\.?|p\.)\s*(?:1[5-9]\d{2}|20\d{2})[a-z]?\b", re.IGNORECASE)
_SCHOLARLY_ABBREVS = frozenset({
    "et al.", "et al", "vs.", "vs", "v.", "e.g.", "e.g", "i.e.", "i.e",
    "etc.", "etc", "ibid.", "ibid", "op. cit.", "loc. cit.", "sic", "sic.",
    "viz.", "viz", "cf.", "cf", "n.d.", "ed.", "eds.", "trans.", "passim",
    "circa", "ca.", "c.", "n.b.", "p.s.", "a.m.", "p.m.",
})
_MIXED_CASE_TECH_TOKENS = frozenset({
    "PhD", "Ph.D.", "mRNA", "tRNA", "rRNA", "cDNA", "iOS", "macOS", "iPadOS",
    "kWh", "MWh", "GWh", "mAh", "dB", "pH", "mL", "dL", "μL", "uL", "Hz",
    "kHz", "MHz", "GHz", "kW", "MW", "GW", "kPa", "MPa", "mV", "kV", "mA",
    "km", "kg", "cm", "mm", "nm", "mg", "ms", "ns", "mph", "kph", "psi",
    "rpm", "fps", "dpi", "px", "oz", "lb", "lbs", "ft", "yd", "mi", "mol",
    "kcal", "cal", "bar", "atm",
})

# Rule 4: source single-quote match helper
_SRC_SINGLE_QUOTE_RE = re.compile(r"‘[^’]+’|'[^']+'")


def _strip_preserved(text: str, preserve_re: Optional[re.Pattern] = None) -> str:
    pattern = preserve_re if preserve_re is not None else _FALLBACK_PRESERVE_RE
    return pattern.sub(" ", text)


def _ascii_letter_count(text: str) -> int:
    return sum(1 for ch in text if ch.isascii() and ch.isalpha())


def _is_roman_numeral(token: str) -> bool:
    s = token.strip()
    if not s:
        return False
    if _ROMAN_UPPER_RE.match(s):
        return True
    return s in _ROMAN_LOWER_SMALL


def _is_exempt_english_token(text: str) -> bool:
    """Return True for acronyms, standard codes, units, citations, decades, or IDs."""
    s = text.strip()
    if not s:
        return True
    if _is_roman_numeral(s) or is_no_translation_needed(s):
        return True
    if _FALLBACK_PRESERVE_RE.fullmatch(s):
        return True
    low = s.casefold()
    if low in _SCHOLARLY_ABBREVS:
        return True
    if s in _MIXED_CASE_TECH_TOKENS or s in _LONG_ACRONYMS:
        return True
    if (
        _ALLCAPS_ACRONYM_RE.match(s)
        or _DOTTED_ABBREV_RE.match(s)
        or _STANDARD_CODE_RE.match(s)
        or _DECADE_RE.match(s)
        or _NUMBER_UNIT_RE.match(s)
        or _COMPOUND_UNIT_RE.match(s)
        or _CHEM_FORMULA_RE.match(s)
        or _CITATION_REF_RE.match(s)
        or _AUTHOR_YEAR_RE.search(s)
    ):
        return True
    # Common scholarly/citation prefixes like "e.g., foo" or "cf. Smith"
    if re.match(r"^(?:e\.g\.|i\.e\.|cf\.|vs\.)(?:,|\s)", low):
        return True
    return False


def _norm_ws_punct(text: str) -> str:
    cleaned = re.sub(r"^[\s'\"‘’“”`]+|[\s'\"‘’“”`.,;:!?]+$", "", text)
    return re.sub(r"\s+", " ", cleaned).strip()


def _extract_parentheticals(text: str) -> List[Tuple[int, int, int, str]]:
    """Return balanced ``(depth, start, end, inner_text)`` spans for parens/brackets."""
    pairs = {"(": ")", "（": "）", "[": "]"}
    closing = {")": "(", "）": "（", "]": "["}
    stack: List[Tuple[str, int, int]] = []
    results: List[Tuple[int, int, int, str]] = []
    for idx, ch in enumerate(text):
        if ch in pairs:
            depth = len(stack) + 1
            stack.append((ch, idx, depth))
        elif ch in closing:
            # Pop matching opener (also tolerate mixed ASCII/fullwidth parens).
            for pos in range(len(stack) - 1, -1, -1):
                opener, start, depth = stack[pos]
                if opener == closing[ch] or (opener in ("(", "（") and ch in (")", "）")):
                    results.append((depth, start, idx + 1, text[start + 1:idx]))
                    del stack[pos:]
                    break
    return results


def _contains_phrase(haystack: str, needle: str) -> bool:
    needle_norm = re.sub(r"\s+", " ", needle).strip()
    if not needle_norm:
        return False
    pattern = r"(?<![A-Za-z0-9])" + re.escape(needle_norm) + r"(?![A-Za-z0-9])"
    return bool(re.search(pattern, re.sub(r"\s+", " ", haystack), re.IGNORECASE))


def _find_case_insensitive_span(text: str, needle: str) -> str:
    needle_s = needle.strip()
    if not text or not needle_s:
        return needle_s
    match = re.search(re.escape(needle_s), text, re.IGNORECASE)
    return match.group(0) if match else needle_s


def _is_whole_source_preserved(
    src: str,
    glossary: Optional[Sequence[Dict[str, Any]]] = None,
) -> bool:
    if not glossary:
        return False
    src_norm = re.sub(r"\s+", " ", str(src or "")).strip().casefold()
    if not src_norm:
        return False
    return any(
        isinstance(entry, dict)
        and str(entry.get("behavior") or "") == "preserve"
        and str(entry.get("status") or "") == "locked"
        and re.sub(r"\s+", " ", str(entry.get("source") or "")).strip().casefold() == src_norm
        for entry in glossary
    )


def _is_locked_preserve_term(
    text: str,
    glossary: Optional[Sequence[Dict[str, Any]]] = None,
) -> bool:
    """Return True when *text* is a locked ``preserve`` glossary source term."""
    if not glossary:
        return False
    text_norm = re.sub(r"\s+", " ", str(text or "")).strip().casefold()
    if not text_norm:
        return False
    return any(
        isinstance(entry, dict)
        and str(entry.get("behavior") or "") == "preserve"
        and str(entry.get("status") or "") == "locked"
        and re.sub(r"\s+", " ", str(entry.get("source") or "")).strip().casefold() == text_norm
        for entry in glossary
    )


#: Lowercase particles allowed inside otherwise capitalized proper names.
_NAME_PARTICLES = frozenset({
    "de", "del", "della", "der", "di", "da", "van", "von", "le", "la", "du",
    "bin", "ibn", "al", "the", "of", "and", "y",
})
#: Short discourse/interjection-only source lines are body dialogue, not headings.
_DIALOGUE_ONLY_TOKENS = frozenset({
    "okay", "ok", "yes", "yeah", "yep", "no", "nope", "hey", "hi", "hello",
    "oh", "ah", "hmm", "well", "right", "sure", "wait", "stop", "please",
    "thanks", "thank", "sorry", "good", "fine", "maybe", "perhaps", "indeed",
    "wow", "ha", "haha", "huh", "um", "uh", "yo", "alright",
})
_EMPHASIS_MARKUP_RE = re.compile(
    r"(?:<i>|<em>|\*|_)(?P<term>[^<*_]+?)(?:</i>|</em>|\*|_)",
    re.IGNORECASE,
)


def _strip_emphasis_markup(text: str) -> str:
    return re.sub(r"</?(?:i|em|b|strong)>", "", str(text or "")).strip(" *_")


def _is_emphasized_in(text: str, term: str) -> bool:
    """Return True when *term* is wrapped in italics/emphasis markup in *text*."""
    term_s = str(term or "").strip()
    if not term_s:
        return False
    for match in _EMPHASIS_MARKUP_RE.finditer(str(text or "")):
        if match.group("term").strip().casefold() == term_s.casefold():
            return True
    return False


def _looks_like_proper_phrase(text: str) -> bool:
    """Return True for ``David Dao`` / ``the Beast`` / ``New Sincerity`` shapes."""
    words = re.findall(r"[A-Za-z][A-Za-z'’\-]*", str(text or ""))
    if len(words) < 2:
        return False
    capitalized = [w for w in words if w[0].isupper()]
    if len(capitalized) < 2:
        # ``de Chirico`` / ``the Beast``: one leading lowercase particle/name.
        if len(capitalized) == 1 and words[0].casefold() in _NAME_PARTICLES:
            return all(
                w[0].isupper() or w.casefold() in _NAME_PARTICLES
                for w in words
            )
        return False
    return all(
        w[0].isupper() or w.casefold() in _NAME_PARTICLES
        for w in words
    )


def _is_reader_facing_gloss(
    inner: str,
    src: str,
    glossary: Optional[Sequence[Dict[str, Any]]],
    tgt_depth: int,
) -> bool:
    """Return True for proper-name / foreign-term glosses that readers expect.

    The #793 rule targets translator-added English after a Chinese phrase, e.g.
    ``条带区（Strip）``.  Proper names, person names, work titles and terms the
    author already uses (``David Dao``, ``New Sincerity``, ``Dasein``, ``camp``)
    are legitimate reader apparatus and must not be auto-deleted (#849).  A
    top-level capitalized multi-word gloss is a name/title; a nested gloss
    inside an existing parenthetical (the #793 ``‘醋雨’（Vinegar Rain）`` sample)
    is still translator pollution.
    """
    term = _strip_emphasis_markup(inner)
    if not term:
        return False
    if _is_locked_preserve_term(term, glossary):
        return True
    if _is_emphasized_in(src, term) or _is_emphasized_in(inner, term):
        return True
    if tgt_depth <= 1 and re.search(
            r"[‘’“”\"']\s*" + re.escape(term) + r"\s*[‘’“”\"']", src):
        # A top-level term the source itself sets off in quotation marks is an
        # authorial title/nickname, not the translator's ad-hoc gloss.  A nested
        # gloss inside an existing parenthetical stays actionable (#793 sample).
        return True
    if _looks_like_proper_phrase(term) and tgt_depth <= 1:
        return True
    words = re.findall(r"[A-Za-z][A-Za-z'’\-]*", term)
    if len(words) != 1:
        return False
    word = words[0]
    if "-" in word or "’" in word or "'" in word:
        # ``not-yet`` and similar hyphenated theory terms.
        return True
    if word.isupper():
        return True
    # A bare capitalized single word (``Dasein``) is a proper/foreign term;
    # an appellative the source introduces with a determiner (``The Strip``)
    # is the common-noun case this rule is meant to catch.
    determiner = re.search(
        r"(?i)\b(?:the|a|an|this|that|these|those)\s+" + re.escape(word) + r"\b",
        src,
    )
    if word[0].isupper():
        return not determiner
    # Lowercase singular words are usually borrowed terms (``camp``); an
    # inflected plural concrete noun (``benders``) is a translator gloss.
    if word.endswith("s") and not word.endswith("ss"):
        return False
    return not determiner


def _looks_like_dialogue_only(src: str) -> bool:
    """Return True for short body/dialogue lines like ``Okay —`` / ``Wait —``."""
    words = [w.casefold() for w in _LATIN_WORD_RE.findall(str(src or ""))]
    return bool(words) and all(word in _DIALOGUE_ONLY_TOKENS for word in words)


def _is_heading_segment(
    src: str,
    tgt: str,
    section_profile: Optional[Dict[str, Any]] = None,
) -> bool:
    """Return True when the segment is explicitly or heuristically a heading/title."""
    if isinstance(section_profile, dict):
        if section_profile.get("is_heading") is True or section_profile.get("is_title") is True:
            return True
        for key in ("role", "kind", "type", "block_type", "element_type", "style"):
            val = str(section_profile.get(key) or "").strip().casefold()
            if not val:
                continue
            if val in _BODY_ROLE_MARKERS:
                return False
            if any(marker in val for marker in _HEADING_ROLE_MARKERS):
                return True

    src_s = str(src or "").strip()
    tgt_s = str(tgt or "").strip()
    if not tgt_s or "\n" in tgt_s or len(tgt_s) > 120 or len(src_s) > 120:
        return False
    if "。" in tgt_s or tgt_s.endswith(("。", "！", "？")):
        return False
    if src_s and _SRC_TERMINAL_SENTENCE_RE.search(src_s):
        return False
    # A trailing em dash alone also ends short dialogue lines.  Without an
    # explicit heading profile, an interjection-only line (``Okay —``) is body
    # dialogue, not a chapter title (#849 B3b).
    if _looks_like_dialogue_only(src_s):
        return False

    if _ZH_HEADING_PREFIX_RE.match(tgt_s):
        return True
    if src_s and _EN_HEADING_PREFIX_RE.match(src_s):
        return True
    if _TRAILING_DASH_RE.search(tgt_s) and len(tgt_s) <= 80 and "，" not in tgt_s and "；" not in tgt_s:
        return True
    if (
        src_s
        and len(src_s) <= 80
        and len(tgt_s) <= 80
        and "，" not in tgt_s
        and "；" not in tgt_s
        and ";" not in src_s
        and len(src_s.split()) <= 10
        and bool(re.match(r"^[(\[“\"‘']*[A-Z0-9]", src_s))
    ):
        return True
    return False


# ---------------------------------------------------------------------------
# Rule 1: duplicate em-dash pollution
# ---------------------------------------------------------------------------

def check_duplicate_em_dash(
    src: str,
    tgt: str,
    target_lang: str,
    segment_index: int = 0,
    *,
    preserve_re: Optional[re.Pattern] = None,
) -> List[Dict[str, Any]]:
    """Detect repeated or space-split em-dashes in Chinese targets (e.g. ``—— ——``)."""
    if not is_chinese_target(target_lang):
        return []
    src_s = str(src or "").strip()
    tgt_s = str(tgt or "").strip()
    if not tgt_s:
        return []

    src_clean = _strip_preserved(src_s, preserve_re)
    tgt_clean = _strip_preserved(tgt_s, preserve_re)
    if _DUPLICATE_EM_DASH_RE.search(src_clean) \
            or _SRC_DUPLICATE_ASCII_DASH_RE.search(src_clean):
        return []

    match = _DUPLICATE_EM_DASH_RE.search(tgt_clean)
    if not match:
        return []
    span = match.group(0)
    src_dash = _SRC_DASH_RE.search(src_s)
    source_span = src_dash.group(0) if src_dash else src_s[:120]
    return [_deterministic_finding(
        segment_index,
        "actionable",
        "style_and_formatting",
        "译文包含重复或断开的破折号污染",
        f"中文译文中出现异常破折号串「{span}」，不符合中文双破折号「——」体例，疑似译文标点污染。",
        "将重复或被空格隔开的破折号整理为规范的单个中文破折号「——」。",
        source_span=source_span,
        target_span=span,
        reason=f"译文包含重复破折号污染「{span}」",
        kind="duplicate_em_dash",
        detected_text=span,
        detector=DETECTOR_NAME,
    )]


# ---------------------------------------------------------------------------
# Rule 2: heading bilingual gloss & untranslated Latin heading
# ---------------------------------------------------------------------------

def _src_has_corresponding_heading_gloss(src: str, tgt: str, latin: str, gloss: str) -> bool:
    if not src:
        return False
    gloss_norm = _norm_ws_punct(gloss).casefold()
    src_parens = _extract_parentheticals(src)
    for _depth, _s, _e, content in src_parens:
        if _norm_ws_punct(content).casefold() == gloss_norm:
            return True
    # Also allow when the source itself has a textual parenthetical right after
    # the same Latin title and the target did not add an extra parenthetical.
    after_re = re.compile(
        re.escape(latin) + r"\s*[（(]\s*([^()（）]+?)\s*[）)]",
        re.IGNORECASE,
    )
    src_after = after_re.search(src)
    if src_after and (_ascii_letter_count(src_after.group(1)) > 0 or _HAN_RE.search(src_after.group(1))):
        src_text_parens = sum(
            1 for _d, _s, _e, c in src_parens
            if _ascii_letter_count(c) > 0 or _HAN_RE.search(c)
        )
        tgt_text_parens = sum(
            1 for _d, _s, _e, c in _extract_parentheticals(tgt)
            if _ascii_letter_count(c) > 0 or _HAN_RE.search(c)
        )
        if tgt_text_parens <= src_text_parens:
            return True
    return False


def check_heading_bilingual_gloss(
    src: str,
    tgt: str,
    target_lang: str,
    segment_index: int = 0,
    *,
    section_profile: Optional[Dict[str, Any]] = None,
    document_profile: Optional[Dict[str, Any]] = None,
    whole_source_preserved: Optional[bool] = None,
    glossary: Optional[Sequence[Dict[str, Any]]] = None,
    preserve_re: Optional[re.Pattern] = None,
) -> List[Dict[str, Any]]:
    """Detect headings keeping an English title alongside a Chinese parenthetical gloss.

    This is a literary-heading rule.  Technical/academic/legal/business headings
    commonly use ``English name（中文说明）`` (``Kubernetes（容器编排）``), so an
    explicit non-literary profile keeps the rule off.  A locked ``preserve``
    heading is also exempt (#849 B3a/B3e).
    """
    if not is_chinese_target(target_lang):
        return []
    src_s = str(src or "").strip()
    tgt_s = str(tgt or "").strip()
    if not tgt_s or not _is_heading_segment(src_s, tgt_s, section_profile=section_profile):
        return []
    if not is_literary_context(document_profile, section_profile):
        return []
    preserved = (
        whole_source_preserved
        if whole_source_preserved is not None
        else _is_whole_source_preserved(src_s, glossary)
    )
    if preserved or _is_locked_preserve_term(src_s, glossary):
        return []

    tgt_clean = _strip_preserved(tgt_s, preserve_re)
    findings: List[Dict[str, Any]] = []
    seen_spans: set[str] = set()
    for match in _HEADING_BILINGUAL_GLOSS_RE.finditer(tgt_clean):
        latin = match.group("latin").strip()
        gloss = match.group("gloss").strip()
        if not _HAN_RE.search(gloss):
            continue
        if _ascii_letter_count(latin) < 2:
            continue
        if _is_roman_numeral(latin) or _is_exempt_english_token(latin):
            continue
        if _is_locked_preserve_term(latin, glossary):
            continue
        if _src_has_corresponding_heading_gloss(src_s, tgt_s, latin, gloss):
            continue
        full_span = match.group(0).strip()
        if full_span in seen_spans:
            continue
        seen_spans.add(full_span)
        source_span = _find_case_insensitive_span(src_s, latin)
        findings.append(_deterministic_finding(
            segment_index,
            "actionable",
            "style_and_formatting",
            "章节标题同时保留英文原文与中文括号译文",
            f"标题中同时保留了英文「{latin}」和中文括号译文「{match.group('open')}{gloss}{match.group('close')}」，不符合中文标题体例。",
            "章节标题应直接保留自然准确的中文译名，删除多余的英文原文与括号夹注。",
            source_span=source_span,
            target_span=full_span,
            reason=f"章节标题存在双语括号注「{full_span}」",
            kind="heading_bilingual_gloss",
            detected_text=full_span,
            detector=DETECTOR_NAME,
        ))
    return findings


def check_untranslated_heading(
    src: str,
    tgt: str,
    target_lang: str,
    segment_index: int = 0,
    *,
    section_profile: Optional[Dict[str, Any]] = None,
    whole_source_preserved: Optional[bool] = None,
    glossary: Optional[Sequence[Dict[str, Any]]] = None,
    preserve_re: Optional[re.Pattern] = None,
) -> List[Dict[str, Any]]:
    """Detect short English headings left essentially untranslated in Chinese targets."""
    if not is_chinese_target(target_lang):
        return []
    src_s = str(src or "").strip()
    tgt_s = str(tgt or "").strip()
    if not src_s or not tgt_s:
        return []
    if not _is_heading_segment(src_s, tgt_s, section_profile=section_profile):
        return []

    preserved = (
        whole_source_preserved
        if whole_source_preserved is not None
        else _is_whole_source_preserved(src_s, glossary)
    )
    if preserved or is_no_translation_needed(src_s):
        return []

    # Exact (whitespace- and case-insensitive) equality is already covered by
    # core's whole-segment copy-through check; skip here to avoid duplicates.
    src_norm = re.sub(r"\s+", " ", src_s).casefold()
    tgt_norm = re.sub(r"\s+", " ", tgt_s).casefold()
    if src_norm == tgt_norm:
        return []

    src_clean = _strip_preserved(src_s, preserve_re).strip()
    tgt_clean = _strip_preserved(tgt_s, preserve_re).strip()
    if not src_clean or not tgt_clean:
        return []

    zh_prefix = _ZH_HEADING_PREFIX_RE.match(tgt_clean)
    if zh_prefix:
        tgt_body = tgt_clean[zh_prefix.end():].strip()
        en_prefix = _EN_HEADING_PREFIX_RE.match(src_clean)
        src_body = src_clean[en_prefix.end():].strip() if en_prefix else src_clean
    else:
        tgt_body = tgt_clean
        src_body = src_clean

    if not tgt_body or not src_body or _HAN_RE.search(tgt_body):
        return []

    tgt_core = re.sub(r"^[\s—―\-–:：·•«»《》<>\"'‘’“”()（）]+|[\s—―\-–:：·•«»《》<>\"'‘’“”()（）]+$", "", tgt_body)
    if not tgt_core or is_no_translation_needed(tgt_core) or _is_exempt_english_token(tgt_core):
        return []

    src_words = [w for w in _LATIN_WORD_RE.findall(src_body) if not _is_roman_numeral(w)]
    tgt_words = [w for w in _LATIN_WORD_RE.findall(tgt_body) if not _is_roman_numeral(w)]
    if not src_words or not tgt_words:
        return []
    if sum(_ascii_letter_count(w) for w in tgt_words) < 2:
        return []
    if len(tgt_words) == 1:
        sole = tgt_words[0]
        if _is_exempt_english_token(sole) or re.search(r"[a-z][A-Z]", sole):
            return []

    src_word_set = {w.casefold() for w in src_words}
    matched_words = [w for w in tgt_words if w.casefold() in src_word_set]
    if len(matched_words) < max(1, (len(tgt_words) + 1) // 2):
        return []

    snippet = " ".join(tgt_words)[:120]
    return [_deterministic_finding(
        segment_index,
        "actionable",
        "translation_completion",
        "章节标题疑似未翻译成中文",
        f"短标题原文「{src_s[:80]}」在中文译文「{tgt_s[:80]}」中仍保留拉丁词组且缺少中文译文，疑似漏译。",
        "将英文标题译为自然准确的中文；若确属需原样保留的专名或编号，请在术语表中锁定保留。",
        source_span=src_s[:120],
        target_span=tgt_s[:120],
        reason=f"标题未译为中文，仍保留原文「{snippet[:80]}」",
        kind="untranslated_heading",
        detected_text=snippet,
        detector=DETECTOR_NAME,
    )]


# ---------------------------------------------------------------------------
# Rule 3: extraneous English parenthetical glosses in literary Chinese prose
# ---------------------------------------------------------------------------

def _is_quoted_original(text: str) -> bool:
    """Return True when a parenthetical repeats the original in quotation marks."""
    s = text.strip()
    for opener, closer in (("“", "”"), ("‘", "’"), ('"', '"'), ("'", "'")):
        if len(s) >= 2 and s.startswith(opener) and s.endswith(closer):
            inner = s[len(opener):-len(closer)].strip()
            if inner and _ascii_letter_count(inner) > 0:
                return True
    return False


def _preceded_by_work_title(tgt: str, index: int) -> bool:
    """Return True for ``《译名》（Original Title）`` style work-title glosses."""
    return tgt[:index].rstrip().endswith(("》", "」", "』"))


def _paren_depth_before(text: str, index: int) -> int:
    depth = 0
    for ch in text[:index]:
        if ch in ("(", "（"):
            depth += 1
        elif ch in (")", "）") and depth > 0:
            depth -= 1
    return depth


def _src_has_parenthetical_gloss(src: str, inner: str, tgt_depth: int) -> bool:
    if not src:
        return False
    inner_norm = _norm_ws_punct(inner).casefold()
    inner_words = len(inner.split())
    for s_depth, s_start, s_end, content in _extract_parentheticals(src):
        if _norm_ws_punct(content).casefold() == inner_norm:
            return True
        if s_depth >= tgt_depth and _contains_phrase(content, inner):
            span_len = s_end - s_start
            if len(content.split()) <= inner_words + 3 and span_len < max(len(src) * 0.6, len(inner) + 16):
                return True
    return False


def check_literary_english_gloss(
    src: str,
    tgt: str,
    target_lang: str,
    segment_index: int = 0,
    *,
    section_profile: Optional[Dict[str, Any]] = None,
    document_profile: Optional[Dict[str, Any]] = None,
    whole_source_preserved: Optional[bool] = None,
    glossary: Optional[Sequence[Dict[str, Any]]] = None,
    literary: Optional[bool] = None,
    preserve_re: Optional[re.Pattern] = None,
) -> List[Dict[str, Any]]:
    """Detect extraneous English parenthetical glosses in literary Chinese prose."""
    if not is_chinese_target(target_lang):
        return []
    if not is_english_gloss_context(
            document_profile, section_profile, literary=literary):
        return []
    src_s = str(src or "").strip()
    tgt_s = str(tgt or "").strip()
    if not tgt_s or not _HAN_RE.search(tgt_s):
        return []
    preserved = (
        whole_source_preserved
        if whole_source_preserved is not None
        else _is_whole_source_preserved(src_s, glossary)
    )
    if preserved:
        return []

    findings: List[Dict[str, Any]] = []
    seen_spans: set[str] = set()
    for match in _INNERMOST_PAREN_RE.finditer(tgt_s):
        prefix = re.sub(r"[\s”’」』》〉】\"']+$", "", tgt_s[:match.start()])
        if not prefix or not _HAN_RE.match(prefix[-1]):
            continue

        inner = match.group("inner").strip()
        if not inner or len(inner) > 80 or len(inner.split()) > 10:
            continue
        if _HAN_RE.search(inner) or _ascii_letter_count(inner) < 2:
            continue
        if preserve_re is not None and preserve_re.fullmatch(inner):
            continue
        if _is_exempt_english_token(inner):
            continue

        if _is_quoted_original(match.group("inner")):
            # （“Original Title”） is a citation of the original wording.
            continue
        if _preceded_by_work_title(tgt_s, match.start()):
            # 《译名》（Original Title） is standard bilingual work-title apparatus.
            continue

        tgt_depth = _paren_depth_before(tgt_s, match.start()) + 1
        if _src_has_parenthetical_gloss(src_s, inner, tgt_depth):
            continue
        if _is_reader_facing_gloss(inner, src_s, glossary, tgt_depth):
            continue

        full_span = match.group(0)
        if full_span in seen_spans:
            continue
        seen_spans.add(full_span)
        source_span = _find_case_insensitive_span(src_s, inner)
        findings.append(_deterministic_finding(
            segment_index,
            "actionable",
            "style_and_formatting",
            f"文学译文中存在多余的英文括号夹注「{full_span}」",
            f"当前为文学/叙事体裁，译文在中文词语后附加了原文未带括号的英文夹注「{full_span}」，容易打断阅读节奏。",
            "文学正文请直接采用自然准确的中文表达，删除不必要的英文括号夹注。",
            source_span=source_span,
            target_span=full_span,
            reason=f"文学正文附加多余英文括号夹注「{full_span}」",
            kind="literary_english_gloss",
            detected_text=full_span,
            detector=DETECTOR_NAME,
        ))
    return findings


# ---------------------------------------------------------------------------
# Rule 4: outer curly single quotes in Chinese targets
# ---------------------------------------------------------------------------

def _starts_inside_quote(text: str, opener: str, closer: str) -> bool:
    for ch in text:
        if ch == opener:
            return False
        if ch == closer:
            return True
    return False


def _matching_source_single_quote(src: str, inner: str) -> str:
    if not src:
        return ""
    if inner and inner in src:
        exact = re.search(r"[‘']" + re.escape(inner) + r"[’']", src)
        if exact:
            return exact.group(0)
    first = _SRC_SINGLE_QUOTE_RE.search(src)
    return first.group(0) if first else src[:120]


def check_zh_curly_single_quote(
    src: str,
    tgt: str,
    target_lang: str,
    segment_index: int = 0,
) -> List[Dict[str, Any]]:
    """Detect outer-level English curly single quote pairs ``‘...’`` in Chinese targets.

    Exempts:
    - Single quotes properly nested inside ``“...”`` or ``「...」``/``『...』``.
    - English apostrophes/possessives (``don’t``, ``it’s``, ``O’Brien``, ``students’``).
    - Non-Chinese target languages (e.g. British English using ``‘...’``).
    """
    if not is_chinese_target(target_lang):
        return []
    src_s = str(src or "").strip()
    tgt_s = str(tgt or "").strip()
    if "‘" not in tgt_s or "’" not in tgt_s:
        return []

    double_depth = 1 if (
        _starts_inside_quote(src_s, "“", "”") and _starts_inside_quote(tgt_s, "“", "”")
    ) else 0
    corner_depth = 1 if (
        _starts_inside_quote(src_s, "「", "」") and _starts_inside_quote(tgt_s, "「", "」")
    ) else 0
    # ASCII straight double quotes are also a valid outer level: a single quote
    # nested inside ``"..."`` is not an outer quote mistake (#849 B3c).
    ascii_double_depth = 0

    open_single_idx: Optional[int] = None
    outer_spans: List[Tuple[int, int]] = []
    length = len(tgt_s)
    for idx, ch in enumerate(tgt_s):
        if ch == "“":
            double_depth += 1
            open_single_idx = None
        elif ch == "”":
            double_depth = max(0, double_depth - 1)
        elif ch == '"':
            ascii_double_depth = 1 - ascii_double_depth
            open_single_idx = None
        elif ch in ("「", "『"):
            corner_depth += 1
            open_single_idx = None
        elif ch in ("」", "』"):
            corner_depth = max(0, corner_depth - 1)
        elif ch == "‘":
            if double_depth == 0 and ascii_double_depth == 0 and corner_depth == 0:
                open_single_idx = idx
        elif ch == "’":
            if open_single_idx is not None and double_depth == 0 \
                    and ascii_double_depth == 0 and corner_depth == 0:
                prev_ch = tgt_s[idx - 1] if idx > 0 else ""
                next_ch = tgt_s[idx + 1] if idx + 1 < length else ""
                if (
                    prev_ch.isascii() and prev_ch.isalpha()
                    and next_ch.isascii() and next_ch.isalpha()
                ):
                    continue
                if tgt_s[open_single_idx + 1:idx].strip():
                    outer_spans.append((open_single_idx, idx + 1))
                open_single_idx = None

    if not outer_spans:
        return []

    traditional = is_traditional_chinese_target(target_lang)
    recommendation = (
        "繁体中文外层引号应使用直角引号「……」（或双引号“……”），避免直接使用英文弯单引号‘……’。"
        if traditional
        else "简体中文外层引号应使用双引号“……”，仅在双引号内部嵌套时使用单引号‘……’。"
    )
    findings: List[Dict[str, Any]] = []
    seen_spans: set[str] = set()
    for start, end in outer_spans:
        span = tgt_s[start:end]
        if span in seen_spans:
            continue
        seen_spans.add(span)
        inner = tgt_s[start + 1:end - 1].strip()
        findings.append(_deterministic_finding(
            segment_index,
            "actionable",
            "style_and_formatting",
            f"中文译文误用英文弯单引号作为外层引号「{span}」",
            f"译文在未嵌套于双引号内部时直接使用了弯单引号对「{span}」，不符合中文引号层级规范。",
            recommendation,
            source_span=_matching_source_single_quote(src_s, inner),
            target_span=span,
            reason=f"外层误用英文弯单引号「{span}」",
            kind="zh_curly_single_quote",
            detected_text=span,
            detector=DETECTOR_NAME,
        ))
    return findings


# ---------------------------------------------------------------------------
# Unified entrypoint
# ---------------------------------------------------------------------------

def check_zh_literary_qa(
    src: str,
    tgt: str,
    target_lang: str,
    segment_index: int = 0,
    *,
    section_profile: Optional[Dict[str, Any]] = None,
    document_profile: Optional[Dict[str, Any]] = None,
    whole_source_preserved: Optional[bool] = None,
    glossary: Optional[Sequence[Dict[str, Any]]] = None,
    preserve_re: Optional[re.Pattern] = None,
    literary: Optional[bool] = None,
) -> List[Dict[str, Any]]:
    """Run all deterministic Chinese literary style & pollution checks for one segment."""
    if not is_chinese_target(target_lang):
        return []
    findings: List[Dict[str, Any]] = []
    findings.extend(check_duplicate_em_dash(
        src, tgt, target_lang, segment_index, preserve_re=preserve_re))
    findings.extend(check_heading_bilingual_gloss(
        src, tgt, target_lang, segment_index,
        section_profile=section_profile,
        document_profile=document_profile,
        whole_source_preserved=whole_source_preserved,
        glossary=glossary,
        preserve_re=preserve_re))
    findings.extend(check_untranslated_heading(
        src, tgt, target_lang, segment_index,
        section_profile=section_profile,
        whole_source_preserved=whole_source_preserved,
        glossary=glossary,
        preserve_re=preserve_re))
    findings.extend(check_literary_english_gloss(
        src, tgt, target_lang, segment_index,
        section_profile=section_profile,
        document_profile=document_profile,
        whole_source_preserved=whole_source_preserved,
        glossary=glossary,
        literary=literary,
        preserve_re=preserve_re))
    findings.extend(check_zh_curly_single_quote(
        src, tgt, target_lang, segment_index))
    return findings
