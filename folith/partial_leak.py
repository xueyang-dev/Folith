"""Detect partial line/sentence leaks inside a translated segment (#572 D2/D3).

The whole-segment ``translation_completion`` check already catches a target that
is exactly the source.  This module covers the narrower case: a multi-line or
multi-sentence segment where only some lines/sentences are still source text,
and the case where source-script letters make up an unusually large share of a
target that also contains target text.

It is deterministic only.  It does not call a model, rewrite targets or change
the review scheduler.  Every hit is an ``actionable`` ``translation_completion``
finding, so the existing risk-selective review gate includes the batch.

Proper-name and code exemptions mirror ``folith/copy_through.py`` from #904 /
#883 (that branch is not merged yet).  When the two land together, move the
shared helpers into one module instead of keeping two copies.
"""
from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

from . import script_leak
from .engine.glossary_checks import is_no_translation_needed

#: Source-script letters in the target, as a share of all known letters.
#: Latin is allowed in every target, so for a non-Latin target this counts Latin
#: only when target text also exists.  Calibrated conservatively: normal brand
#: names stay below it, a surviving clause does not.
PARTIAL_LEAK_RATIO = 0.55
MIN_RATIO_LETTERS = 12
MIN_LINE_LETTERS = 4

_NORMALIZE = re.compile(r"\s+")
_DOT_LEADER = re.compile(r"(?:…|‥|⋯){2,}|[.．]{3,}")
_WORD = re.compile(r"[A-Za-z][A-Za-z'’\-]*")
_QUOTE = re.compile(r"“([^”]+)”|「([^」]+)」|『([^』]+)』|"
                    r'"([^"\n]+)"|‘([^’]+)’|`([^`\n]+)`')
_PRESERVED_FRAGMENT = re.compile(
    r"⟦/?\d+⟧|https?://\S+|www\.\S+|"
    r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", re.IGNORECASE)

_SCRIPT_PREFERENCE = (
    "han", "kana", "hangul", "cyrillic", "arabic", "hebrew",
    "devanagari", "thai", "greek", "bopomofo", "latin",
)

_PROPER_CONNECTORS = frozenset({
    "of", "the", "and", "for", "de", "del", "der", "la", "le", "el", "y",
    "von", "van", "da", "di", "du", "des", "dos", "das",
})

#: Title words that are headings, not proper names.  A title-case line that
#: contains one of them (e.g. "Chapter One") is real text and must be flagged.
_SECTION_WORDS = frozenset({
    "chapter", "section", "part", "introduction", "conclusion", "appendix",
    "table", "figure", "contents", "preface", "index", "summary", "abstract",
    "references", "bibliography", "notes", "glossary", "acknowledgements",
    "acknowledgments", "method", "methods", "results", "discussion",
    "background", "analysis", "overview", "foreword", "afterword",
})

_PROPER_SUFFIXES = frozenset({
    "agency", "association", "bank", "committee", "company", "corp",
    "corporation", "court", "department", "foundation", "institute",
    "institution", "ministry", "office", "organization", "organisation",
    "university", "college", "school", "council", "union", "group",
})

#: ``print(x)`` / ``obj.method()`` — a call, not a prose sentence.
_CODE_CALL = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*\s*\([^()]*\)$")
_CODE_TOKEN = re.compile(
    r"(?:=>|->|::|:=|==|!=|<=|>=|&&|\|\||\+\+|--|#include|</|/>|[{}])")
_CODE_KEYWORD = re.compile(
    r"^\s*(?:def|function|SELECT|INSERT|UPDATE|DELETE|CREATE|ALTER|"
    r"DROP|public|private|protected|static|void|int|float|string|bool)\b")
_CODE_ASSIGN = re.compile(r"(?<![=!<>])=(?!=)")


def _normal(value: Any) -> str:
    return _NORMALIZE.sub(" ", str(value or "")).strip()


def _letters(value: str) -> int:
    return sum(1 for char in value if char.isalpha())


def _looks_like_code(text: str) -> bool:
    raw = str(text or "").strip()
    if not raw:
        return False
    if _CODE_CALL.fullmatch(raw) or _CODE_KEYWORD.match(raw):
        return True
    if _CODE_TOKEN.search(raw):
        return True
    if "_" in raw and not any(char.isspace() for char in raw):
        return True
    return bool(_CODE_ASSIGN.search(raw) and len(raw.split()) <= 12)


def _looks_like_proper_noun(text: str) -> bool:
    """True for a name/acronym line, false for a heading such as ``Introduction``.

    A single title-case word is treated as a heading only when it is a common
    section word; otherwise it is a name (``Einstein``).  Multi-word title-case
    names are accepted unless a word is a section/title word; known organization
    suffixes and all-caps acronyms are always accepted.
    """
    raw = str(text or "").strip()
    words = _WORD.findall(raw)
    if not words or len(words) > 6:
        return False
    if len(words) == 1:
        word = words[0]
        if word.isupper() and 2 <= len(word) <= 6:
            return True
        if any(char.isupper() for char in word[1:]):
            return True  # camel-case brand / acronym
        return word.casefold() not in _SECTION_WORDS
    folded = [word.casefold() for word in words]
    if any(word in _SECTION_WORDS for word in folded):
        return False
    if words[-1].casefold() in _PROPER_SUFFIXES:
        return True
    if any(word.isupper() and 2 <= len(word) <= 6 for word in words):
        return True
    content = [word for word in words if word.casefold() not in _PROPER_CONNECTORS]
    return bool(content) and all(
        word[0].isupper() or word.isupper() for word in content)


def _primary_script(text: str) -> Optional[str]:
    counts = script_leak.script_counts(text or "")
    if not counts:
        return None
    return counts.most_common(1)[0][0]


def _target_primary_script(target_text: str, target_lang: str) -> Optional[str]:
    allowed = script_leak.allowed_scripts(target_lang)
    if allowed is None:
        return None
    counts = script_leak.script_counts(target_text)
    preferred = [(count, script) for script, count in counts.items()
                 if script != "latin" and script in allowed]
    if preferred:
        return max(preferred)[1]
    for script in _SCRIPT_PREFERENCE:
        if script in allowed:
            return script
    return None


def _strip_preserved(text: str) -> str:
    return _PRESERVED_FRAGMENT.sub(" ", text or "")


def _quoted_blocks(text: str) -> List[str]:
    blocks: List[str] = []
    for match in _QUOTE.finditer(text or ""):
        block = next((group for group in match.groups() if group), "")
        if block.strip():
            blocks.append(block)
    return blocks


def _contains_quoted_example(line: str) -> bool:
    return bool(_quoted_blocks(line))


def _preserve_forms(glossary: Iterable[Any]) -> List[str]:
    forms: List[str] = []
    for entry in glossary or ():
        if not isinstance(entry, Mapping):
            continue
        if str(entry.get("behavior") or "") != "preserve":
            continue
        for key in ("source", "target", "preferred"):
            value = _normal(entry.get(key))
            if value:
                forms.append(value.casefold())
    return forms


def _is_exempt(line: str, preserve_forms: Sequence[str]) -> bool:
    if is_no_translation_needed(line):
        return True
    if _looks_like_code(line) or _looks_like_proper_noun(line):
        return True
    if _contains_quoted_example(line):
        return True
    folded = line.casefold()
    return any(form in folded for form in preserve_forms)


def _line_has_text(line: str) -> bool:
    if _letters(line) < MIN_LINE_LETTERS:
        return False
    # A lone short word ("The", "A") is not a heading/sentence worth a finding.
    words = _WORD.findall(line)
    if len(words) == 1 and len(words[0]) < MIN_LINE_LETTERS:
        return False
    return True


def _ratio_finding(source: str, target: str, target_lang: str,
                   exempt_lines: Sequence[str]) -> Optional[str]:
    allowed = script_leak.allowed_scripts(target_lang)
    if allowed is None:
        return None
    source_counts = script_leak.script_counts(_strip_preserved(source))
    if sum(source_counts.values()) < MIN_LINE_LETTERS:
        return None
    residual = _strip_preserved(_normal(target))
    for line in exempt_lines:
        folded = _normal(line)
        if folded:
            residual = residual.replace(folded, " ")
    for block in _quoted_blocks(residual):
        residual = residual.replace(block, " ")
    target_counts = script_leak.script_counts(residual)
    total = sum(target_counts.values())
    if total < MIN_RATIO_LETTERS:
        return None
    leaked = sum(
        count for script, count in target_counts.items()
        if script not in allowed and source_counts.get(script)
    )
    preferred = allowed - {"latin"}
    if preferred and source_counts.get("latin"):
        # Latin is nominally allowed for names, but a target that is entirely
        # Latin (no preferred target script at all) is untranslated, not a name.
        leaked += target_counts.get("latin", 0)
    ratio = leaked / total
    if ratio < PARTIAL_LEAK_RATIO:
        return None
    return f"source_script_ratio={ratio:.2f}"


def _finding(segment_index: int, source: str, target: str, *,
             summary: str, reason: str, detected_text: str,
             explanation: str, recommendation: str) -> Dict[str, Any]:
    return {
        "segment_index": segment_index,
        "segment_id": segment_index,
        "type": "check",
        "severity": "actionable",
        "category": "translation_completion",
        "summary": summary,
        "source_span": source,
        "target_span": target,
        "explanation": explanation,
        "recommendation": recommendation,
        "confidence": None,
        "detector": "Deterministic QA",
        "diagnostic_version": 1,
        "reason": reason,
        "kind": "partial_leak",
        "detected_text": detected_text,
    }


def findings_for_segment(
    segment_index: int,
    source: Any,
    target: Any,
    target_lang: str,
    *,
    glossary: Iterable[Any] = (),
) -> List[Dict[str, Any]]:
    """Return actionable findings for partial source leaks in one segment."""
    src = "" if source is None else str(source)
    tgt = "" if target is None else str(target)
    if not src.strip() or not tgt.strip():
        return []
    source_norm = _normal(src)
    target_norm = _normal(tgt)
    if not source_norm or source_norm.casefold() == target_norm.casefold():
        # Whole-segment copy-through is the existing check's job.
        return []

    preserve_forms = _preserve_forms(glossary)
    target_primary = _target_primary_script(tgt, target_lang)
    leaked_lines: List[str] = []
    exempt_lines: List[str] = []
    target_folded = target_norm.casefold()
    for raw_line in re.split(r"\r\n|\r|\n", src):
        line = _normal(raw_line)
        if not line or not _line_has_text(line):
            continue
        if _is_exempt(line, preserve_forms):
            exempt_lines.append(line)
            continue
        # Same-script source and target (e.g. zh->zh smoke fixtures, or a
        # same-language copy) is not a partial leak this check can prove.
        if _primary_script(line) == target_primary:
            continue
        if line.casefold() in target_folded:
            leaked_lines.append(line)

    if leaked_lines:
        shown = " / ".join(leaked_lines[:3])
        return [_finding(
            segment_index, src, tgt,
            summary="译文中有整行/整句仍是原文",
            reason=f"段内 {len(leaked_lines)} 行/句与原文相同：{shown}",
            detected_text="\n".join(leaked_lines[:3]),
            explanation=(
                "该段不是整段照抄，但其中若干行/句仍与原文完全相同；"
                "这些内容没有翻译，下一段解释的语言例证也可能因此对不上。"),
            recommendation=(
                "把仍是原文的行/句翻成目标语言；专有名词、代码、URL 与"
                "明确标记保留的内容可以保留。"),
        )]

    ratio_reason = _ratio_finding(src, tgt, target_lang, exempt_lines)
    if ratio_reason:
        return [_finding(
            segment_index, src, tgt,
            summary="译文里仍有较多源文片段",
            reason=ratio_reason,
            detected_text=target_norm[:160],
            explanation=(
                "译文同时含有目标语言文字和较大比例的源文文字；"
                "可能只翻译了部分句子，或把原文片段原样留在译文中。"),
            recommendation=(
                "对照原文补齐未翻译的片段；专有名词、代码与明确保留项可保留。"),
        )]
    return []
