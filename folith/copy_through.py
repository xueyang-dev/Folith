"""Detect whole-segment copy-through at the delivery boundary (#883).

The Run 002 evaluation found a batch of English reference segments returned
verbatim by the translator.  Deterministic QA recorded
``translation_completion`` / ``source_language_residue``, but because those
findings are *actionable* (not *blocking*), the copied source text could still
become a final delivery.  This module answers one narrow question for the
delivery overlay: is this finding reporting a whole segment that is still the
source, and does the target contain none of the target language's own script?

It deliberately does **not** re-run QA, call a model or change detection:

* the deterministic repair pass already sees the finding and may fix it;
* if repair did not fix it, the delivery overlay promotes that same finding to
  ``blocking`` so the existing "必须处理" queue stops ``final``;
* a human "preserved" decision (finding resolved via ``delivery.mark_findings``)
  or a frozen glossary ``preserve`` entry (which suppresses the finding at
  creation) is the explicit keep-the-original marker and therefore never blocks.

Same-script copy-through (French left in English, say) is not claimed here: the
deterministic finding still records it, but this guard only blocks when the
target has zero letters of a target-specific script, matching the reported
"目标语字符为 0" failure.
"""
from __future__ import annotations

import re
from typing import Any, Mapping, Optional

from . import script_leak
from .engine.glossary_checks import is_no_translation_needed

#: Finding categories that report source text still sitting in the target.
COPY_THROUGH_CATEGORIES = frozenset({
    "translation_completion",
    "source_language_residue",
})

#: Marker put on the delivery-time copy so the UI/export can explain the block.
DELIVERY_BLOCKER = "copy_through"

_NORMALIZE = re.compile(r"\s+")

#: Lowercase connectors that may appear inside a proper name.  They are ignored
#: when deciding whether every content word is capitalized ("University of
#: Oxford", "Ludwig van Beethoven").  Sentence words such as ``the``/``and``
#: are deliberately *not* connectors: they turn a short capitalized sentence
#: into a "name" under the old heuristic.
_PROPER_CONNECTORS = frozenset({
    "of", "de", "del", "der", "la", "le", "el", "y",
    "von", "van", "da", "di", "du", "des", "dos", "das",
})

#: Common function words that make a short capitalized phrase a sentence, not
#: a proper name (``This Study Has Limitations``, ``The Cat Sat``).  A leading
#: ``The`` is allowed because names such as "The European Space Agency" start
#: with it; the rest of the phrase still has to pass the checks below.
_COMMON_FUNCTION_WORDS = frozenset({
    "a", "an", "the", "this", "that", "these", "those",
    "is", "are", "was", "were", "be", "been", "being", "am",
    "has", "have", "had", "do", "does", "did",
    "will", "would", "shall", "should", "can", "could", "may", "might",
    "must", "not", "no", "and", "or", "but", "if", "then", "than",
    "as", "at", "by", "for", "from", "in", "into", "on", "onto", "to",
    "with", "without", "it", "its", "he", "she", "they", "we", "you", "i",
    "my", "your", "our", "their", "his", "her", "there", "here",
    "who", "what", "when", "where", "why", "how",
})

#: Common verbs that make a capitalized phrase read as a sentence.  This is
#: intentionally a safety net, not a parser: ``The Cat Sat`` must block.
_COMMON_VERBS = frozenset({
    "am", "is", "are", "was", "were", "be", "been", "being",
    "has", "have", "had", "do", "does", "did",
    "can", "could", "will", "would", "shall", "should", "may", "might", "must",
    "say", "says", "said", "go", "goes", "went", "come", "comes", "came",
    "make", "makes", "made", "take", "takes", "took", "see", "sees", "saw",
    "know", "knows", "knew", "think", "thinks", "thought", "get", "gets", "got",
    "give", "gives", "gave", "find", "finds", "found", "tell", "tells", "told",
    "become", "becomes", "became", "show", "shows", "showed", "leave", "leaves",
    "left", "feel", "feels", "felt", "put", "puts", "bring", "brings", "brought",
    "begin", "begins", "began", "keep", "keeps", "kept", "hold", "holds", "held",
    "write", "writes", "wrote", "stand", "stands", "stood", "hear", "hears",
    "heard", "let", "lets", "mean", "means", "meant", "set", "sets", "meet",
    "meets", "met", "run", "runs", "ran", "pay", "pays", "paid", "sit", "sits",
    "sat", "speak", "speaks", "spoke", "lie", "lies", "lay", "lead", "leads",
    "led", "read", "reads", "grow", "grows", "grew", "lose", "loses", "lost",
    "fall", "falls", "fell", "send", "sends", "sent", "build", "builds",
    "built", "understand", "understands", "understood", "draw", "draws",
    "drew", "break", "breaks", "broke", "spend", "spends", "spent", "cut",
    "cuts", "rise", "rises", "rose", "drive", "drives", "drove", "buy", "buys",
    "bought", "wear", "wears", "wore", "choose", "chooses", "chose",
})

#: Sentence-ending punctuation: a copied sentence is not a proper-name phrase.
_SENTENCE_END = ".?!。！？;；:："

#: Optional leading note/list index followed by 2..4 dotted uppercase initials
#: (e.g. ``14 J.S.``, ``6 R.M.``, ``T.H.``). Single-letter tokens (``A.``) are
#: excluded because they are too ambiguous (answer keys, section labels).
_AUTHOR_INITIALS_RE = re.compile(
    r"^\s*(?:\d{1,4}[.)]?\s+)?((?:[A-ZÀ-ÖØ-Þ]\.(?:-\s*|\s*)){1,3}[A-ZÀ-ÖØ-Þ]\.)\s*$")
#: Dotted uppercase initialisms that are common times, eras, places, or Latin
#: abbreviations rather than author given-name initials.
_NON_AUTHOR_INITIALISMS = frozenset({
    "AM", "PM", "AD", "BC", "CE", "US", "UK", "UN", "EU", "DC", "LA", "NY",
    "ID", "TV", "PC", "OK", "EG", "IE",
})
#: Capitalized surname start (optionally preceded by a nobiliary particle) used
#: to confirm a split author-initial segment against the immediately following one.
_SURNAME_START_RE = re.compile(
    r"^\s*(?:(?:de|del|der|van|von|la|le|da|di|du)\s+){0,2}"
    r"([A-ZÀ-ÖØ-Þ][A-Za-zÀ-ÖØ-öø-ÿ'’-]{1,})")
#: Structured bibliographic entry: optional note index, author initial(s)/name,
#: parenthesized publication year (or ``n.d.``), and a capitalized title start.
_BIBLIOGRAPHY_ENTRY_RE = re.compile(
    r"^\s*(?:\d{1,4}[.)]?\s+)?"
    r"(?:(?:[A-ZÀ-ÖØ-Þ]\.\s*){1,3}|[A-ZÀ-ÖØ-Þ][A-Za-zÀ-ÖØ-öø-ÿ'’-]+,\s*(?:[A-ZÀ-ÖØ-Þ]\.\s*){1,3})"
    r"[A-ZÀ-ÖØ-Þ][A-Za-zÀ-ÖØ-öø-ÿ'’-]+"
    r"(?:\s+(?:and|&|und|et)\s+(?:[A-ZÀ-ÖØ-Þ]\.\s*){0,3}[A-ZÀ-ÖØ-Þ][A-Za-zÀ-ÖØ-öø-ÿ'’-]+)*"
    r",?\s*\(\[?\d{4}\]?[a-z]?(?:\s+\d{4}[a-z]?)?\)|"
    r"^\s*(?:\d{1,4}[.)]?\s+)?"
    r"(?:[A-ZÀ-ÖØ-Þ]\.\s*){1,3}[A-ZÀ-ÖØ-Þ][A-Za-zÀ-ÖØ-öø-ÿ'’-]+"
    r"(?:\s+(?:and|&|und|et)\s+(?:[A-ZÀ-ÖØ-Þ]\.\s*){0,3}[A-ZÀ-ÖØ-Þ][A-Za-zÀ-ÖØ-öø-ÿ'’-]+)*"
    r",?\s*\(n\.d\.\)"
)
_BIB_TITLE_START_RE = re.compile(r"^\s*[,.:;]?\s*[A-ZÀ-ÖØ-Þ]")

#: A single call/identifier with no prose around it: ``print(x)``,
#: ``getValue()``, ``obj.method()``.  A prose sentence containing parentheses
#: does not match because it has words outside the call.
_CODE_CALL = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*\s*\([^()]*\)$")

#: Operators/punctuation that are code-shaped rather than prose-shaped.
_CODE_TOKEN = re.compile(
    r"(?:=>|->|::|:=|==|!=|<=|>=|&&|\|\||\+\+|--|#include|</|/>|[{}])")

#: Statement keywords at the start of a segment.
_CODE_KEYWORD = re.compile(
    r"^\s*(?:def|function|SELECT|INSERT|UPDATE|DELETE|CREATE|ALTER|"
    r"DROP|public|private|protected|static|void|int|float|string|bool)\b")

#: Assignment with an identifier-like left side (``x = 1``).  A prose line such
#: as ``The ratio a/b = 2.`` must not qualify just because it contains ``=``.
_CODE_ASSIGN = re.compile(r"^\s*[A-Za-z_][A-Za-z0-9_.\[\]]*\s*=\s*[^=].*$")


def _normalized(value: Any) -> str:
    return _NORMALIZE.sub(" ", str(value or "")).strip()


def _looks_like_code(text: str) -> bool:
    """True for a code/identifier segment, not a prose sentence.

    The guard is deliberately narrow: a whole segment must look like a call,
    start with a statement keyword, contain code-only punctuation, or be a
    bare identifier with an underscore.  A normal sentence containing a
    parenthetical (``The result (see above) ...``) is not code-shaped.
    """
    raw = str(text or "").strip()
    if not raw:
        return False
    if _CODE_CALL.fullmatch(raw):
        return True
    if _CODE_KEYWORD.match(raw):
        return True
    if _CODE_TOKEN.search(raw):
        return True
    if "_" in raw and not any(ch.isspace() for ch in raw):
        return True
    return bool(_CODE_ASSIGN.search(raw) and len(raw.split()) <= 12)


def _looks_like_proper_noun(text: str) -> bool:
    """True only for a short, name-shaped phrase.

    The old rule ("<=6 capitalized words") also accepted short Title Case or
    all-caps *sentences* (``This Study Has Limitations.``, ``IMPORTANT
    NOTICE``), so the delivery block could be bypassed.  This narrower rule
    requires: no sentence-ending punctuation, at most four words, no leading
    function word/verb (a leading ``The`` is allowed for "The European Space
    Agency"), no non-first function word/verb (name connectors such as ``of``
    are allowed), no all-caps multi-word phrase, and capitalized/name-shaped
    content words (``iPhone`` is name-shaped).
    """
    raw = str(text or "").strip()
    if not raw or raw[-1] in _SENTENCE_END:
        return False
    words = re.findall(r"[A-Za-z][A-Za-z'’\-]*", raw)
    if not words or len(words) > 4:
        return False
    # An all-caps multi-word phrase is a heading/sentence, not a proper name.
    # A single acronym ("NASA") is still allowed.
    if len(words) > 1 and all(word.isupper() and len(word) > 1 for word in words):
        return False
    first = words[0].casefold()
    if first in _COMMON_VERBS:
        return False
    if first in _COMMON_FUNCTION_WORDS and first != "the":
        return False
    # A leading "The" is allowed for a multi-word name ("The European Space
    # Agency"), but not for a two-word phrase such as "The Study"/"The Cat".
    if first == "the" and len(words) < 3:
        return False
    if len(words) == 1 and first in _COMMON_FUNCTION_WORDS:
        return False
    content = []
    for position, word in enumerate(words):
        folded = word.casefold()
        if position > 0 and folded in _PROPER_CONNECTORS:
            continue
        if position > 0 and (folded in _COMMON_FUNCTION_WORDS
                            or folded in _COMMON_VERBS):
            return False
        content.append(word)
    if not content:
        return False
    return all(
        word[0].isupper() or word.isupper()
        or any(char.isupper() for char in word[1:])
        for word in content
    )


def _segment_index(finding: Mapping[str, Any]) -> Optional[int]:
    value = finding.get("segment_index")
    if isinstance(value, bool) or not isinstance(value, int):
        value = finding.get("segment_id")
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _has_target_script(text: str, target_lang: str) -> Optional[bool]:
    """True/False when the target language's script is known, else ``None``."""
    allowed = script_leak.allowed_scripts(target_lang)
    if allowed is None:
        return None
    # Latin is allowed in every target; for a non-Latin target it cannot prove
    # that any translation happened, so require a target-specific script.
    preferred = allowed - {"latin"}
    if not preferred:
        preferred = allowed
    return any(script_leak.script_of(char) in preferred for char in text)


def _glossary_covers(entries: Optional[Any], text: str) -> bool:
    """True when a whole normalized glossary form equals *text*.

    A frozen glossary entry is an explicit "this is a term" marker; it lets an
    all-caps phrase such as ``IMPORTANT NOTICE`` stay, but only on an exact
    whole-segment match.  A sentence merely containing a glossary word does not
    qualify.
    """
    folded = _normalized(text).casefold()
    if not folded:
        return False
    for entry in entries or ():
        if not isinstance(entry, Mapping):
            continue
        for field in ("source", "preferred", "target"):
            form = _normalized(entry.get(field))
            if form and form.casefold() == folded:
                return True
    return False


def _state_glossary_entries(state: Mapping[str, Any]) -> Any:
    frozen = state.get("glossary_frozen")
    if not isinstance(frozen, Mapping):
        return ()
    entries = frozen.get("entries")
    return entries if isinstance(entries, (list, tuple)) else ()


def author_initials_context(source: str, next_source: str | None = None) -> str | None:
    """Return the matched following surname when ``source`` is split author initials.

    Requires 2..4 dotted uppercase initials (excluding time/era/place codes like
    ``A.M.`` / ``U.S.``) AND explicit surname context in the next segment so an
    isolated ambiguous token still goes to human review.
    """
    match = _AUTHOR_INITIALS_RE.match(str(source or ""))
    if not match:
        return None
    letters = "".join(ch for ch in match.group(1) if ch.isalpha()).upper()
    if len(letters) < 2 or letters in _NON_AUTHOR_INITIALISMS:
        return None
    if next_source is None:
        return None
    surname = _SURNAME_START_RE.match(str(next_source or ""))
    if not surname or surname.group(1).casefold() in _COMMON_FUNCTION_WORDS:
        return None
    return surname.group(1)


def looks_like_bibliography_entry(text: str) -> bool:
    """True when ``text`` matches a structured author-(year)-title reference line.

    Used only to surface a clearer confirmation basis — never to exempt an
    unconfirmed verbatim entry from the copy-through delivery gate.
    """
    raw = _normalized(text)
    if not raw:
        return False
    match = _BIBLIOGRAPHY_ENTRY_RE.match(raw)
    if not match:
        return False
    tail = raw[match.end():]
    if not _BIB_TITLE_START_RE.match(tail):
        return False
    # Require at least one substantial title/publication token after the year.
    return bool(re.search(r"[A-Za-zÀ-ÖØ-öø-ÿ]{3,}", tail))


def is_copy_through_pair(pair: Mapping[str, Any], target_lang: str, *,
                         glossary_entries: Optional[Any] = None,
                         next_source: str | None = None) -> bool:
    """True when a pair is verbatim source with no target-language letters."""
    source = _normalized(pair.get("source"))
    target = _normalized(pair.get("target"))
    if not source or not target:
        return False
    if source.casefold() != target.casefold():
        return False
    # A proper-name phrase or a code/identifier segment is explicitly kept;
    # this is not a missed translation.  Only a sentence-like copied segment
    # reaches the script check below.  A glossary term is an explicit marker
    # too, mainly for all-caps phrases that the name heuristic rejects.
    if _looks_like_proper_noun(source) or _looks_like_code(source):
        return False
    if author_initials_context(source, next_source) is not None:
        return False
    if _glossary_covers(glossary_entries, source):
        return False
    if is_no_translation_needed(source):
        return False
    return _has_target_script(target, target_lang) is False


def _preserve_covered(state: Mapping[str, Any], target: str) -> bool:
    """True when a frozen ``preserve`` entry marks text inside this segment.

    That entry is the explicit "keep the original" decision; the copied
    reference/instrument sentence in the terminology scenario is exactly this
    case and must not be presented as a missed translation.
    """
    frozen = state.get("glossary_frozen")
    if not isinstance(frozen, Mapping):
        return False
    entries = frozen.get("entries")
    if not isinstance(entries, (list, tuple)):
        return False
    folded = target.casefold()
    for entry in entries:
        if not isinstance(entry, Mapping):
            continue
        if str(entry.get("behavior") or "") != "preserve":
            continue
        for form in (entry.get("source"), entry.get("target"),
                     entry.get("preferred")):
            value = _normalized(form)
            if value and value.casefold() in folded:
                return True
    return False


def is_unresolved_copy_through(state: Mapping[str, Any],
                               finding: Mapping[str, Any]) -> bool:
    """True when this unresolved finding reports an unmarked copied segment."""
    if not isinstance(finding, Mapping):
        return False
    if finding.get("resolved") or finding.get("status") == "stale":
        return False
    if str(finding.get("severity") or "") not in {"actionable", "blocking"}:
        return False
    if str(finding.get("category") or "") not in COPY_THROUGH_CATEGORIES:
        return False
    index = _segment_index(finding)
    pairs = state.get("pairs") or []
    if index is None or not 0 <= index < len(pairs):
        return False
    pair = pairs[index]
    if not isinstance(pair, Mapping):
        return False
    next_pair = pairs[index + 1] if index + 1 < len(pairs) else None
    next_source = str(next_pair.get("source") or "") if isinstance(next_pair, Mapping) else ""
    if not is_copy_through_pair(
            pair, str(state.get("target_lang") or ""),
            glossary_entries=_state_glossary_entries(state),
            next_source=next_source):
        return False
    return not _preserve_covered(state, _normalized(pair.get("target")))
