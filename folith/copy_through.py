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
#: Oxford", "Ludwig van Beethoven").
_PROPER_CONNECTORS = frozenset({
    "of", "the", "and", "for", "de", "del", "der", "la", "le", "el", "y",
    "von", "van", "da", "di", "du", "des", "dos", "das",
})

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

#: Bare assignment (``x = 1``) is code, but a prose comparison (``x = y`` in
#: a sentence) is still rare enough to classify as code-shaped here.
_CODE_ASSIGN = re.compile(r"(?<![=!<>])=(?!=)")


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
    """True when the whole segment is a proper-name phrase.

    Every content word must be capitalized (sentence connectors are allowed),
    and the phrase must stay short.  This intentionally rejects a copied
    sentence that merely starts with a name: ``European Space Agency
    coordinates ...`` has lower-case content words and is not a proper name.
    """
    words = re.findall(r"[A-Za-z][A-Za-z'’\-]*", str(text or ""))
    if not words or len(words) > 6:
        return False
    content = [word for word in words if word.casefold() not in _PROPER_CONNECTORS]
    if not content:
        return False
    return all(word[0].isupper() or word.isupper() for word in content)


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


def is_copy_through_pair(pair: Mapping[str, Any], target_lang: str) -> bool:
    """True when a pair is verbatim source with no target-language letters."""
    source = _normalized(pair.get("source"))
    target = _normalized(pair.get("target"))
    if not source or not target:
        return False
    if source.casefold() != target.casefold():
        return False
    # A proper-name phrase or a code/identifier segment is explicitly kept;
    # this is not a missed translation.  Only a sentence-like copied segment
    # reaches the script check below.
    if _looks_like_proper_noun(source) or _looks_like_code(source):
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
    if not is_copy_through_pair(pair, str(state.get("target_lang") or "")):
        return False
    return not _preserve_covered(state, _normalized(pair.get("target")))
