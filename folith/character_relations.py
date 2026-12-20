"""Deterministic character-relationship evidence extracted from source text.

#795 / #676 follow-up: kinship terms drift when a later chapter forgets an
explicit earlier statement (for example "Mara is Kestrel's younger sister"
later becoming "older sister").  This module only records relations that the
source states explicitly with a name and an evidence segment; it never infers
a relation from proximity, gender, or a missing statement.  The result is
read-only prompt context, not persisted state.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

_EN_NAME = r"[A-Z][A-Za-zÀ-ÖØ-öø-ÿ'’\-]+(?:\s+[A-Z][A-Za-zÀ-ÖØ-öø-ÿ'’\-]+){0,2}"
_EN_REL = (
    r"(?i:older\s+sister|elder\s+sister|big\s+sister|younger\s+sister|"
    r"little\s+sister|baby\s+sister|sister|older\s+brother|elder\s+brother|"
    r"big\s+brother|younger\s+brother|little\s+brother|brother|mother|mom|"
    r"mum|father|dad|wife|husband|daughter|son|grandmother|grandfather|"
    r"granddaughter|grandson|aunt|uncle|niece|nephew|cousin)"
)
_CJK_NAME = r"[\u4e00-\u9fff]{2,4}"
_CJK_REL = (
    r"(?:妹妹|姐姐|哥哥|弟弟|母亲|妈妈|父亲|爸爸|妻子|丈夫|女儿|儿子|"
    r"祖母|奶奶|外婆|祖父|爷爷|外公|姑姑|姑妈|阿姨|姨妈|叔叔|舅舅|"
    r"伯父|婶婶|表姐|表妹|表哥|表弟|侄女|侄子)"
)
_ZH_START = r"(?<![\u4e00-\u9fff])"

_RELATION_TABLE = {
    "older sister": ("姐姐", "older_sister"),
    "elder sister": ("姐姐", "older_sister"),
    "big sister": ("姐姐", "older_sister"),
    "younger sister": ("妹妹", "younger_sister"),
    "little sister": ("妹妹", "younger_sister"),
    "baby sister": ("妹妹", "younger_sister"),
    "sister": ("姐妹", "sister"),
    "older brother": ("哥哥", "older_brother"),
    "elder brother": ("哥哥", "older_brother"),
    "big brother": ("哥哥", "older_brother"),
    "younger brother": ("弟弟", "younger_brother"),
    "little brother": ("弟弟", "younger_brother"),
    "brother": ("兄弟", "brother"),
    "mother": ("母亲", "mother"),
    "mom": ("母亲", "mother"),
    "mum": ("母亲", "mother"),
    "father": ("父亲", "father"),
    "dad": ("父亲", "father"),
    "wife": ("妻子", "wife"),
    "husband": ("丈夫", "husband"),
    "daughter": ("女儿", "daughter"),
    "son": ("儿子", "son"),
    "grandmother": ("祖母", "grandmother"),
    "grandfather": ("祖父", "grandfather"),
    "granddaughter": ("孙女", "granddaughter"),
    "grandson": ("孙子", "grandson"),
    "aunt": ("姑母", "aunt"),
    "uncle": ("叔父", "uncle"),
    "niece": ("侄女", "niece"),
    "nephew": ("侄子", "nephew"),
    "cousin": ("表亲", "cousin"),
}

_ZH_RELATION_KEYS = {
    "妹妹": "younger_sister", "姐姐": "older_sister",
    "哥哥": "older_brother", "弟弟": "younger_brother",
    "母亲": "mother", "妈妈": "mother",
    "父亲": "father", "爸爸": "father",
    "妻子": "wife", "丈夫": "husband",
    "女儿": "daughter", "儿子": "son",
    "祖母": "grandmother", "奶奶": "grandmother", "外婆": "grandmother",
    "祖父": "grandfather", "爷爷": "grandfather", "外公": "grandfather",
    "姑姑": "aunt", "姑妈": "aunt", "阿姨": "aunt", "姨妈": "aunt",
    "叔叔": "uncle", "舅舅": "uncle", "伯父": "uncle",
    "婶婶": "aunt", "表姐": "cousin", "表妹": "cousin",
    "表哥": "cousin", "表弟": "cousin",
    "侄女": "niece", "侄子": "nephew",
}

_EN_NAME_STOPWORDS = {
    "the", "a", "an", "he", "she", "it", "they", "we", "i", "you",
    "his", "her", "its", "their", "our", "my", "your",
    "this", "that", "these", "those", "there", "here",
    "when", "while", "after", "before", "if", "but", "and", "or", "so",
    "then", "chapter", "part", "book", "volume", "section",
    "mr", "mrs", "ms", "miss", "dr", "sir", "lady", "lord",
}

_ZH_NAME_STOPWORDS = {
    "他们", "她们", "我们", "你们", "大家", "有人", "这人", "那人",
    "老人", "女人", "男人", "孩子", "母亲", "父亲", "妹妹", "姐姐",
    "哥哥", "弟弟", "妻子", "丈夫", "女儿", "儿子",
}

_EN_PATTERNS = (
    re.compile(
        rf"(?P<a>{_EN_NAME})\s+(?:is|was)\s+(?P<b>{_EN_NAME})"
        rf"(?:['’]s|s['’])\s+(?:the\s+)?(?P<rel>{_EN_REL})\b"),
    re.compile(
        rf"(?P<a>{_EN_NAME})\s+(?:is|was)\s+(?:the\s+)?"
        rf"(?P<rel>{_EN_REL})\s+of\s+(?P<b>{_EN_NAME})\b"),
    re.compile(
        rf"(?P<b>{_EN_NAME})(?:['’]s|s['’])\s+(?P<rel>{_EN_REL})"
        rf"\s*,?\s+(?P<a>{_EN_NAME})\b"),
)
_EN_SIBLING_SET_RE = re.compile(
    rf"(?P<a>{_EN_NAME})\s+and\s+(?P<b>{_EN_NAME})\s+(?:are|were)\s+"
    rf"(?P<rel>(?i:sisters|brothers))\b")
_ZH_PATTERNS = (
    re.compile(
        rf"(?P<a>{_ZH_START}{_CJK_NAME})\s*是\s*(?P<b>{_CJK_NAME})\s*的\s*"
        rf"(?P<rel>{_CJK_REL})"),
    re.compile(
        rf"(?P<b>{_ZH_START}{_CJK_NAME})\s*的\s*(?P<rel>{_CJK_REL})"
        rf"\s*是\s*(?P<a>{_CJK_NAME})"),
)

_SENTENCE_BOUNDARY = "。！？.!?\n"


def _clean_name(value: str) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip()).strip(" ,;:，；：。")


def _clean_relation_key(value: str) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip()).casefold()


def _valid_name(name: str, *, cjk: bool = False) -> bool:
    text = _clean_name(name)
    if len(text) < 2 or len(text) > 80:
        return False
    if cjk:
        if text in _ZH_NAME_STOPWORDS:
            return False
        if any(ch in text for ch in "的是在和与"):
            return False
    elif text.casefold() in _EN_NAME_STOPWORDS:
        return False
    return True


def _quote_for(text: str, start: int, end: int) -> str:
    left = -1
    for ch in _SENTENCE_BOUNDARY:
        left = max(left, text.rfind(ch, 0, start))
    left += 1
    right = len(text)
    for ch in _SENTENCE_BOUNDARY:
        pos = text.find(ch, end)
        if pos != -1:
            right = min(right, pos + 1)
    quote = re.sub(r"\s+", " ", text[left:right]).strip()
    if len(quote) > 160:
        quote = quote[:159].rstrip() + "…"
    return quote


def _relation_info(raw: str) -> Optional[Tuple[str, str]]:
    key = _clean_relation_key(raw)
    if key in _RELATION_TABLE:
        return _RELATION_TABLE[key]
    label = _clean_name(raw)
    if label in _ZH_RELATION_KEYS:
        return label, _ZH_RELATION_KEYS[label]
    return None


def extract_character_relations(
    paragraphs: Sequence[str],
    *,
    max_relations: int = 0,
) -> List[Dict[str, Any]]:
    """Return explicit, evidence-backed character relations from *paragraphs*.

    Each item has ``subject``, ``object``, ``relation`` (canonical label),
    ``relation_key``, ``segment`` (0-based paragraph index) and ``quote``.
    Only patterns that explicitly name both characters and the relation are
    returned; ambiguous/textual proximity is never turned into a fact.
    """
    facts: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
    for segment, raw_text in enumerate(paragraphs or []):
        text = str(raw_text or "")
        if not text:
            continue
        candidates: List[Tuple[str, str, str, int]] = []
        for pattern in _EN_PATTERNS:
            for match in pattern.finditer(text):
                candidates.append((
                    match.group("a"), match.group("b"), match.group("rel"),
                    match.start()))
        for match in _EN_SIBLING_SET_RE.finditer(text):
            rel = match.group("rel").rstrip("s") if match.group("rel").casefold().endswith("s") else match.group("rel")
            candidates.append((
                match.group("a"), match.group("b"), rel, match.start()))
            candidates.append((
                match.group("b"), match.group("a"), rel, match.start()))
        for pattern in _ZH_PATTERNS:
            for match in pattern.finditer(text):
                candidates.append((
                    match.group("a"), match.group("b"), match.group("rel"),
                    match.start()))
        for subject_raw, object_raw, rel_raw, position in candidates:
            subject = _clean_name(subject_raw)
            obj = _clean_name(object_raw)
            is_cjk = bool(re.search(r"[\u4e00-\u9fff]", subject + obj))
            if not (_valid_name(subject, cjk=is_cjk)
                    and _valid_name(obj, cjk=is_cjk)):
                continue
            if subject.casefold() == obj.casefold():
                continue
            info = _relation_info(rel_raw)
            if info is None:
                continue
            label, relation_key = info
            key = (subject.casefold(), obj.casefold(), relation_key)
            if key in facts:
                continue
            facts[key] = {
                "subject": subject,
                "object": obj,
                "relation": label,
                "relation_key": relation_key,
                "segment": segment,
                "quote": _quote_for(text, position, position + len(subject_raw)),
            }
    result = sorted(
        facts.values(),
        key=lambda item: (item["segment"], item["subject"].casefold(),
                          item["object"].casefold(), item["relation_key"]))
    if max_relations and max_relations > 0:
        result = result[:max_relations]
    return result
