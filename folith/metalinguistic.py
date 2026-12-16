"""Deterministic metalinguistic-span protection (#867).

Some source segments are *language evidence*: a quoted example, a discussed
word, an intentional misspelling, a hashtag, or a case contrast.  Translating
or naturalising those spans destroys the author's argument.  This module
detects them deterministically and offers three small, explicit pieces:

* :func:`extract_candidates` — high-precision detection for one text;
* :func:`preserve_entries` — ephemeral ``behavior: preserve`` glossary entries
  for the translator prompt (only when the document profile opts in);
* :func:`check_metalinguistic_preservation` — a deterministic QA check that
  reports a protected span missing from the target.

Detection is deliberately conservative: a quoted phrase is only a candidate
when a metalinguistic frame (``the word “X”``, ``“X” means``, ``X 一词`` …) or
an explicit marker (``[sic]``, ``deliberately misspelled``, a capitalisation
comment) names it.  Ordinary dialogue and ordinary book-title quotations are
not candidates.
"""
from __future__ import annotations

import hashlib
import re
from typing import Any, Dict, Iterable, List, Optional, Sequence

DETECTOR_NAME = "Metalinguistic QA"
SCHEMA_VERSION = 1

#: Kinds are stable identifiers for reports and tests.
KINDS = (
    "hashtag",
    "quoted_term",
    "foreign_word",
    "misspelling",
    "case_contrast",
)

#: Confidence is used only as evidence in reports; it does not tune behaviour.
_KIND_CONFIDENCE = {
    "hashtag": 0.95,
    "quoted_term": 0.85,
    "foreign_word": 0.85,
    "misspelling": 0.9,
    "case_contrast": 0.8,
}

_KIND_REASON = {
    "hashtag": "话题标签是可追溯的原文标识，翻译或改写后无法回溯。",
    "quoted_term": "引号内是被讨论的词或短语，属于原文语言证据。",
    "foreign_word": "作者讨论的外来词本身是论述对象，不应直接换成目标语词。",
    "misspelling": "刻意错拼/原文拼写是论证证据，改写会抹掉作者意图。",
    "case_contrast": "大小写对比本身承载意义，译文须保留两种形式。",
}

_KIND_RECOMMENDATION = {
    "hashtag": "保留原话题标签；如需说明，在标签后用括号加注译义。",
    "quoted_term": "保留引号内的原文词形；必要时在后面用括号加注译义。",
    "foreign_word": "保留外来词原形；必要时用括号或同位语补充中文释义。",
    "misspelling": "保留原文错拼/拼写形式；可在括号中说明其正确拼写或含义。",
    "case_contrast": "保留原文的大小写形式，不要统一为同一写法。",
}

# ---------------------------------------------------------------------------
# Patterns
# ---------------------------------------------------------------------------

# A hashtag starts with # and a letter/Han character, not a Markdown heading
# (``# Heading``) and not a URL fragment (``/page#section``) or a C preprocessor
# directive (``#include``).
_HASHTAG_RE = re.compile(
    r"(?<![\w/])(?<![.&?=#])#"
    r"(?P<tag>[A-Za-z][A-Za-z0-9_]{1,40}|[\u4e00-\u9fff]{2,20})"
    r"(?!\w)"
)
_CODE_HASHTAGS = frozenset({
    "include", "define", "undef", "if", "ifdef", "ifndef", "endif", "else",
    "elif", "pragma", "import", "error", "line",
})

# ``the word “X”``, ``the term ‘X’``, ``the phrase "X"``.  Quoted only: the
# unquoted English ``the word count`` is ordinary prose, not a discussed word.
_WORD_FRAME_RE = re.compile(
    r"(?i)\b(?:the\s+)?"
    r"(?:word|term|phrase|expression|neologism|coinage|spelling)\s+"
    r"(?:is\s+|was\s+)?"
    r"[“\"‘'](?P<text>[^”\"’'\n]{1,60})[”\"’']"
)

# ``the word X means …`` (unquoted).  The follow-up predicate is required so
# ordinary phrases such as ``the word count is 500`` stay out.
_WORD_FRAME_UNQUOTED_RE = re.compile(
    r"(?i)\b(?:the\s+)?(?:word|term|phrase|expression)\s+"
    r"(?!(?:count|order|limit|length|choice|processing|list|cloud|search|"
    r"frequency|boundary|break|wrap|game)\b)"
    r"(?P<text>[A-Za-z][A-Za-z'’-]{1,40})\s*"
    r"(?=means|refers\s+to|denotes|comes\s+from|derives\s+from|"
    r"is\s+defined\s+as)"
)

# Italic markup is equivalent to quotation when a metalinguistic frame names it.
_ITALIC_FRAME_RE = re.compile(
    r"(?i)(?:(?:the\s+)?(?:word|term|phrase|expression)\s+"
    r"<(?:i|em)>(?P<text1>[^<\n]{1,60})</(?:i|em)>"
    r"|<(?:i|em)>(?P<text2>[^<\n]{1,60})</(?:i|em)>\s*"
    r"(?:means|refers\s+to|denotes|comes\s+from|derives\s+from)|"
    r"(?:所谓|称为)\s*<(?:i|em)>(?P<text3>[^<\n]{1,60})</(?:i|em)>)"
)
_MD_ITALIC_FRAME_RE = re.compile(
    r"(?i)(?:(?:the\s+)?(?:word|term|phrase|expression)\s+"
    r"\*(?P<text1>[^*\n]{1,60})\*"
    r"|\*(?P<text2>[^*\n]{1,60})\*\s*"
    r"(?:means|refers\s+to|denotes|comes\s+from|derives\s+from))"
)

# ``“X” means …``, ``“X” refers to …``; the predicate is what makes it
# metalinguistic rather than an ordinary quoted sentence.
_MEANING_FRAME_RE = re.compile(
    r"[“\"‘'](?P<text>[^”\"’'\n]{1,60})[”\"’']\s*"
    r"(?:,|—|–|:)?\s*(?:which\s+|that\s+)?"
    r"(?:means|refers\s+to|denotes|is\s+defined\s+as|literally\s+means|"
    r"translates\s+as|comes\s+from|derives\s+from)\b",
    re.IGNORECASE,
)

# Chinese metalinguistic frames: ``“X”这个词`` / ``所谓“X”``.
_ZH_WORD_FRAME_RE = re.compile(
    r"[“「](?P<text>[^”」\n]{1,30})[”」]\s*"
    r"(?:这个词|一词|这一词|这个说法|这个词组|二字|这几个字)"
)
_ZH_CALLED_RE = re.compile(
    r"(?:所谓|称为|叫做|称作)\s*[“「](?P<text>[^”」\n]{1,30})[”」]"
)

_LANGUAGE_NAMES = (
    "French", "German", "Spanish", "Italian", "Latin", "Greek", "Russian",
    "Japanese", "Chinese", "Arabic", "Hebrew", "Yiddish", "Portuguese",
    "Dutch", "Korean", "Sanskrit", "Persian", "Turkish", "Polish", "Swedish",
    "Norwegian", "Danish", "Finnish", "Hungarian", "Czech", "Welsh", "Irish",
    "Gaelic", "Hindi", "Urdu", "Bengali", "Swahili", "Zulu", "Maori",
    "Hawaiian", "Tagalog", "Vietnamese", "Thai",
)
_FOREIGN_WORD_RE = re.compile(
    r"(?i)\b(?:the\s+)?(?:"
    + "|".join(_LANGUAGE_NAMES)
    + r")\s+(?:word|term|phrase|expression)\s+"
    r"[“\"‘'](?P<text>[^”\"’'\n]{1,40})[”\"’']"
)

# ``“teh” (sic)`` / ``teh [sic]`` / ``deliberately misspelled “Amerika”``.
_SIC_QUOTED_RE = re.compile(
    r"[“\"‘'](?P<text>[^”\"’'\n]{1,40})[”\"’']\s*"
    r"\((?:sic|sic\.|misspelled|misspelt|错拼|误拼)\)",
    re.IGNORECASE,
)
_SIC_BARE_RE = re.compile(
    r"\b(?P<text>[A-Za-z][A-Za-z'’-]{1,40})\s*\[sic\]",
    re.IGNORECASE,
)
_MISSPELLED_RE = re.compile(
    r"(?i)\b(?:deliberately|intentionally|purposely|故意|刻意)\s+"
    r"(?:misspell(?:ed|t)?|misspelling)\s+(?:as\s+)?"
    r"[“\"‘']?(?P<text>[A-Za-z][A-Za-z'’-]{1,40})"
)

_CASE_MARKER_RE = re.compile(
    r"(?:capital|uppercase|lowercase|spelled|written|大小写|大写|小写)",
    re.IGNORECASE,
)
# ``all lowercase: “and the rain fell”`` — the typography itself is the point.
_CASE_EXAMPLE_RE = re.compile(
    r"(?i)(?:all\s+(?:lower|upper)case|entirely\s+(?:lower|upper)case|"
    r"全部(?:小|大)写|全(?:小|大)写)\s*[:：]?\s*"
    r"[“\"‘'](?P<text>[^”\"’'\n]{1,80})[”\"’']"
)
_LATIN_WORD_RE = re.compile(r"\b([A-Za-z][A-Za-z'’-]{1,24})\b")
_CASE_STOPWORDS = frozenset({
    "the", "a", "an", "this", "that", "these", "those", "and", "but", "or",
    "if", "in", "on", "at", "to", "of", "for", "with", "as", "is", "was",
    "were", "be", "been", "it", "he", "she", "they", "we", "you", "i", "my",
    "his", "her", "their", "our", "your", "not", "no", "so", "than", "then",
})

_QUOTE_PAIRS = (("“", "”"), ("‘", "’"), ('"', '"'), ("'", "'"), ("「", "」"))
_URL_RE = re.compile(r"^(?:https?://|www\.|[\w.+-]+@[\w-]+(?:\.[\w-]+)+)")
_PURE_MARKUP_RE = re.compile(r"^[\W_]+$")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def preserved_form_present(text: str, haystack: str, *, casefold: bool = False) -> bool:
    """Whether a protected form occurs in *haystack* on a word/token boundary.

    A plain ``text in target`` treats ``banker`` as keeping ``bank`` and
    ``Swinging`` as keeping ``Swing``.  The protected unit is a word/phrase, so
    require non-word boundaries around it; whitespace inside a multi-word span
    may vary.  Case is significant by default (case_contrast) and can be
    relaxed for source-residue checks.
    """
    protected = str(text or "").strip()
    target = str(haystack or "")
    if not protected or not target:
        return False
    parts = [re.escape(part) for part in re.split(r"\s+", protected) if part]
    if not parts:
        return False
    pattern = r"\s+".join(parts)
    flags = re.IGNORECASE if casefold else 0
    # A protected English/Latin term can sit directly beside Chinese text
    # (``话题标签#MeToo改变``), so CJK must not count as a word boundary.
    # Only block an adjacent Latin letter/digit/underscore (or a hashtag
    # embedded after a Latin word); Han-adjacent spans remain valid.
    protected_raw = str(text or "").strip()
    left = (r"(?<![A-Za-z0-9_])"
            if protected_raw[:1].isalnum() or protected_raw.startswith("#") else "")
    right = (r"(?![A-Za-z0-9_])" if protected_raw[-1:].isalnum() else "")
    return bool(re.search(left + pattern + right, target, flags))


def _strip_quotes(text: str) -> str:
    value = str(text or "").strip()
    changed = True
    while changed and len(value) >= 2:
        changed = False
        for opener, closer in _QUOTE_PAIRS:
            if value.startswith(opener) and value.endswith(closer):
                value = value[len(opener):-len(closer)].strip()
                changed = True
                break
    # ``“serendipity.”`` puts the sentence period inside the quotation; the
    # protected word is ``serendipity``.  Keep abbreviations such as ``e.g.``
    # and ``U.S.`` intact (they contain another dot).
    value = value.strip(",;:")
    if value.endswith(".") and "." not in value[:-1] and len(value) > 2:
        value = value[:-1].rstrip()
    return value


def _valid_span(text: str, kind: str) -> bool:
    if not text or len(text) > 80 or "\n" in text or "\r" in text:
        return False
    if _URL_RE.match(text) or _PURE_MARKUP_RE.match(text):
        return False
    if not re.search(r"[A-Za-z\u3400-\u9fff]", text):
        return False
    if any(ch in text for ch in "。！？!?"):
        return False
    if kind != "case_contrast" and len(text.split()) > 8:
        return False
    return True


def _add_candidate(
    found: List[Dict[str, Any]],
    seen: set,
    text: str,
    kind: str,
    start: int,
    end: int,
    *,
    reason: str = "",
) -> None:
    cleaned = _strip_quotes(text)
    if not _valid_span(cleaned, kind):
        return
    # One protected form, one candidate: a foreign-word frame also matches the
    # generic ``word “X”`` frame, and duplicate prompt entries would only add
    # noise.
    if cleaned in seen:
        return
    seen.add(cleaned)
    found.append({
        "text": cleaned,
        "kind": kind,
        "start": int(start),
        "end": int(end),
        "confidence": _KIND_CONFIDENCE[kind],
        "reason": reason or _KIND_REASON[kind],
        "schema_version": SCHEMA_VERSION,
    })


def _find_case_contrasts(text: str, found: List[Dict[str, Any]], seen: set) -> None:
    """Find a capitalised/lowercase pair only next to a capitalisation comment."""
    for sentence in re.split(r"(?<=[.!?。！？])\s+", text):
        if not _CASE_MARKER_RE.search(sentence):
            continue
        words = list(_LATIN_WORD_RE.finditer(sentence))
        by_fold: Dict[str, List[Any]] = {}
        for match in words:
            word = match.group(1)
            if len(word) < 3 or word.casefold() in _CASE_STOPWORDS:
                continue
            # A sentence-initial capital is grammar, not a case contrast.
            if not sentence[:match.start()].strip(" “\"‘'(—–-"):
                continue
            by_fold.setdefault(word.casefold(), []).append(match)
        for matches in by_fold.values():
            forms = {match.group(1) for match in matches}
            if len(forms) != 2:
                continue
            if not any(form[0].isupper() and form[1:].islower() for form in forms):
                continue
            if not any(form.islower() for form in forms):
                continue
            ordered = sorted(matches, key=lambda item: item.start())
            if ordered[-1].start() - ordered[0].start() > 60:
                continue
            for match in ordered:
                _add_candidate(
                    found, seen, match.group(1), "case_contrast",
                    match.start(1), match.end(1),
                )


# ---------------------------------------------------------------------------
# Detection
# ---------------------------------------------------------------------------

def extract_candidates(text: str) -> List[Dict[str, Any]]:
    """Return deterministic metalinguistic spans found in *text*.

    Each candidate is a JSON-serialisable dict with ``text``, ``kind``,
    ``start``, ``end``, ``confidence`` and ``reason``.  The function is pure.
    """
    source = str(text or "")
    if not source.strip():
        return []
    found: List[Dict[str, Any]] = []
    seen: set = set()

    for match in _HASHTAG_RE.finditer(source):
        tag = match.group("tag")
        if tag.casefold() in _CODE_HASHTAGS:
            continue
        _add_candidate(found, seen, match.group(0), "hashtag",
                       match.start(), match.end())

    for pattern in (_WORD_FRAME_RE, _WORD_FRAME_UNQUOTED_RE, _MEANING_FRAME_RE):
        for match in pattern.finditer(source):
            _add_candidate(found, seen, match.group("text"), "quoted_term",
                           match.start("text"), match.end("text"))

    for pattern in (_ITALIC_FRAME_RE, _MD_ITALIC_FRAME_RE):
        for match in pattern.finditer(source):
            for group in ("text1", "text2", "text3"):
                try:
                    text = match.group(group)
                except IndexError:
                    continue
                if text:
                    _add_candidate(found, seen, text, "quoted_term",
                                   match.start(group), match.end(group))
                    break

    for pattern in (_ZH_WORD_FRAME_RE, _ZH_CALLED_RE):
        for match in pattern.finditer(source):
            _add_candidate(found, seen, match.group("text"), "quoted_term",
                           match.start("text"), match.end("text"))

    for match in _FOREIGN_WORD_RE.finditer(source):
        _add_candidate(found, seen, match.group("text"), "foreign_word",
                       match.start("text"), match.end("text"))

    for pattern in (_SIC_QUOTED_RE, _SIC_BARE_RE, _MISSPELLED_RE):
        for match in pattern.finditer(source):
            _add_candidate(found, seen, match.group("text"), "misspelling",
                           match.start("text"), match.end("text"))

    for match in _CASE_EXAMPLE_RE.finditer(source):
        _add_candidate(found, seen, match.group("text"), "case_contrast",
                       match.start("text"), match.end("text"))

    _find_case_contrasts(source, found, seen)

    found.sort(key=lambda item: (item["start"], item["end"], item["text"]))
    return found


def candidates_for_paragraphs(
    paragraphs: Sequence[str], *, limit: int = 500,
) -> List[Dict[str, Any]]:
    """Scan a document once and return candidates annotated with paragraph index."""
    results: List[Dict[str, Any]] = []
    seen: set = set()
    for index, paragraph in enumerate(paragraphs or []):
        for candidate in extract_candidates(str(paragraph or "")):
            if candidate["text"] in seen:
                continue
            seen.add(candidate["text"])
            item = dict(candidate)
            item["segment_index"] = index
            results.append(item)
            if len(results) >= limit:
                return results
    return results


def normalize_candidates(raw: Any, *, limit: int = 500) -> List[Dict[str, Any]]:
    """Normalise persisted candidates (profile JSON) without trusting the input."""
    if not isinstance(raw, (list, tuple)):
        return []
    results: List[Dict[str, Any]] = []
    seen: set = set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        text = _strip_quotes(str(item.get("text") or ""))
        kind = str(item.get("kind") or "quoted_term").strip().casefold()
        if kind not in KINDS:
            kind = "quoted_term"
        if not _valid_span(text, kind):
            continue
        try:
            segment_index = int(item.get("segment_index", -1))
        except (TypeError, ValueError):
            segment_index = -1
        if text in seen:
            continue
        seen.add(text)
        results.append({
            "text": text,
            "kind": kind,
            "segment_index": segment_index,
            "confidence": _KIND_CONFIDENCE[kind],
            "schema_version": SCHEMA_VERSION,
        })
        if len(results) >= limit:
            break
    return results


def candidates_from_profile(
    document_profile: Optional[Dict[str, Any]], *, segment_index: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """Read persisted candidates, optionally filtered to one paragraph index."""
    if not isinstance(document_profile, dict):
        return []
    candidates = normalize_candidates(document_profile.get("metalinguistic"))
    if segment_index is None:
        return candidates
    return [
        item for item in candidates
        if item.get("segment_index") in (-1, segment_index)
    ]


def matching_candidates(
    candidates: Iterable[Dict[str, Any]], segments: Sequence[str],
) -> List[Dict[str, Any]]:
    """Keep candidates whose protected form actually occurs in *segments*."""
    texts = [str(segment or "") for segment in segments or []]
    results: List[Dict[str, Any]] = []
    seen: set = set()
    for candidate in candidates or []:
        text = str((candidate or {}).get("text") or "")
        if not text or text in seen:
            continue
        if any(preserved_form_present(text, segment) for segment in texts):
            seen.add(text)
            results.append(candidate)
    return results


def protection_enabled(document_profile: Optional[Dict[str, Any]]) -> bool:
    """Return True only when the document profile explicitly opts in.

    Candidate extraction is always available; applying ``preserve`` to the
    translator prompt needs the user's confirmation recorded on the profile.
    """
    return bool(
        isinstance(document_profile, dict)
        and document_profile.get("metalinguistic_protection")
    )


# ---------------------------------------------------------------------------
# Prompt plumbing: ephemeral preserve entries
# ---------------------------------------------------------------------------

def _entry_id(text: str) -> str:
    digest = hashlib.sha1(text.casefold().encode("utf-8")).hexdigest()[:12]
    return f"meta-{digest}"


def preserve_entries(
    candidates: Iterable[Dict[str, Any]], *, scope: str = "document",
) -> List[Dict[str, Any]]:
    """Build ephemeral ``behavior: preserve`` glossary entries for candidates.

    These entries are appended to the *selected* glossary for one batch only;
    they are never persisted to the project glossary, so the user keeps control
    of the durable termbase.
    """
    entries: List[Dict[str, Any]] = []
    seen: set = set()
    for candidate in candidates or []:
        if not isinstance(candidate, dict):
            continue
        text = _strip_quotes(str(candidate.get("text") or ""))
        kind = str(candidate.get("kind") or "quoted_term")
        if not _valid_span(text, kind) or text in seen:
            continue
        seen.add(text)
        entries.append({
            "id": _entry_id(text),
            "source": text,
            "target": text,
            "preferred": text,
            "forbidden": [],
            "behavior": "preserve",
            "status": "locked",
            "scope": scope,
            "note": f"metalinguistic:{kind} (#867)",
            "confidence": _KIND_CONFIDENCE.get(kind, 0.8),
            "occurrences": [int(candidate.get("segment_index", -1))],
            "evidence": [],
        })
    return entries


# ---------------------------------------------------------------------------
# QA
# ---------------------------------------------------------------------------

_TARGET_LATIN_RE = re.compile(r"[A-Za-z][A-Za-z'’\-]*")
_TARGET_PAREN_RE = re.compile(r"[（(][^（）()]{1,100}[)）]")


def _stem_related(left: str, right: str) -> bool:
    """Whether two Latin forms are the same word or a clear inflection."""
    a = re.sub(r"[^a-z]", "", str(left or "").casefold())
    b = re.sub(r"[^a-z]", "", str(right or "").casefold())
    if not a or not b:
        return False
    if a == b:
        return True
    prefix = 0
    for first, second in zip(a, b):
        if first != second:
            break
        prefix += 1
    return prefix >= max(4, min(len(a), len(b)) - 2)


def _locate_rewritten_span(source_text: str, target: str) -> str:
    """Locate the parenthetical/Latin token that rewrote a protected source span."""
    source_tokens = _TARGET_LATIN_RE.findall(str(source_text or ""))
    if not source_tokens:
        return ""
    for match in _TARGET_PAREN_RE.finditer(str(target or "")):
        inner = match.group(0)
        for token in _TARGET_LATIN_RE.findall(inner):
            if any(_stem_related(token, source) for source in source_tokens):
                return inner
    for match in _TARGET_LATIN_RE.finditer(str(target or "")):
        if any(_stem_related(match.group(0), source) for source in source_tokens):
            return match.group(0)
    return ""


def check_metalinguistic_preservation(
    src: str,
    tgt: str,
    target_lang: str,
    segment_index: int = 0,
    *,
    candidates: Optional[Iterable[Dict[str, Any]]] = None,
    document_profile: Optional[Dict[str, Any]] = None,
    enabled: Optional[bool] = None,
) -> List[Dict[str, Any]]:
    """Report protected metalinguistic spans that disappeared from *tgt*.

    Detection is deterministic and adds no model calls.  When ``enabled`` is
    omitted the document profile's ``metalinguistic_protection`` flag decides;
    passing explicit ``candidates`` without a profile implies enabled, which
    keeps the check usable from tools and tests.
    """
    if enabled is None:
        if document_profile is not None:
            enabled = protection_enabled(document_profile)
        else:
            enabled = candidates is not None
    if not enabled:
        return []
    source = str(src or "")
    target = str(tgt or "")
    if not source.strip() or not target.strip():
        return []
    if source.strip() == target.strip():
        # Whole-segment copy-through is already covered by the core check.
        return []

    spans = normalize_candidates(candidates) if candidates is not None else []
    if not spans:
        spans = candidates_from_profile(document_profile, segment_index=segment_index)
    if not spans:
        spans = extract_candidates(source)

    findings: List[Dict[str, Any]] = []
    seen: set = set()
    for candidate in spans:
        text = str(candidate.get("text") or "")
        if not text or text in seen or text not in source:
            continue
        seen.add(text)
        if preserved_form_present(text, target):
            continue
        kind = str(candidate.get("kind") or "quoted_term")
        target_span = _locate_rewritten_span(text, target) or None
        findings.append({
            "segment_index": segment_index,
            "segment_id": segment_index,
            "type": "check",
            "severity": "actionable",
            "category": "translation_completion",
            "summary": f"元语言片段「{text}」在译文中缺失或被改写",
            "source_span": text,
            "target_span": target_span,
            "explanation": (
                f"原文把「{text}」作为语言证据（{kind}）；"
                "译文必须保留原形，必要时可用括号补充译义。"
            ),
            "recommendation": _KIND_RECOMMENDATION.get(
                kind, "保留原文词形；必要时用括号补充译义。"),
            "confidence": None,
            "detector": DETECTOR_NAME,
            "diagnostic_version": 1,
            "reason": _KIND_REASON.get(kind, "元语言片段在译文中缺失。"),
            "kind": "metalinguistic_dropped",
            "detected_text": text,
            "metalinguistic_kind": kind,
        })
    return findings
