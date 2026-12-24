"""Deterministic rubric assertions: terms, determiners, quotes, entities.

Assertions deliberately accept a list of valid renderings per concept so a
different but equally valid translation is not penalised.  They check only
explicit, verifiable surface constraints; semantic rubric criteria are left to
the independent model judges.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any, Dict, List, Mapping, Sequence


def _norm(text: Any) -> str:
    value = unicodedata.normalize("NFKC", str(text or "")).casefold()
    return re.sub(r"\s+", " ", value).strip()


def _is_latin_letter(ch: str) -> bool:
    if not ch.isalpha():
        return False
    return ch.isascii() or unicodedata.name(ch, "").startswith("LATIN")


def _is_word_char(ch: str) -> bool:
    return ch == "_" or ch.isdigit() or _is_latin_letter(ch)


def _uses_word_boundary(needle: str) -> bool:
    return any(_is_latin_letter(ch) for ch in needle)


def _find_spans(text: Any, needle: Any) -> List[tuple[int, int]]:
    """Return matching spans after normalization.

    Latin-letter needles match only at word boundaries, so an abbreviation such
    as ``Ann`` does not fire inside ``annual``; CJK needles remain substring
    matches.  Boundaries treat only Latin letters and digits as word
    characters, so ``Ann写道`` still matches ``Ann`` next to CJK text.
    """
    target = _norm(text)
    wanted = _norm(needle)
    if not wanted:
        return []
    boundary = _uses_word_boundary(wanted)
    spans: List[tuple[int, int]] = []
    start = 0
    while True:
        index = target.find(wanted, start)
        if index < 0:
            break
        end = index + len(wanted)
        if (not boundary
                or ((index == 0 or not _is_word_char(target[index - 1]))
                    and (end == len(target) or not _is_word_char(target[end])))):
            spans.append((index, end))
        start = index + 1
    return spans


def _contains(text: Any, needle: Any) -> bool:
    return bool(_find_spans(text, needle))


def _matches_term(term: Mapping[str, Any], hypothesis: str) -> Dict[str, Any]:
    allowed = [str(item) for item in (term.get("allowed") or []) if str(item).strip()]
    forbidden = [str(item) for item in (term.get("forbidden") or []) if str(item).strip()]
    required = term.get("required", True)
    hits: List[str] = []
    allowed_spans: List[tuple[int, int]] = []
    for item in allowed:
        spans = _find_spans(hypothesis, item)
        if spans:
            hits.append(item)
            allowed_spans.extend(spans)
    merged: List[tuple[int, int]] = []
    for start, end in sorted(allowed_spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    bad: List[str] = []
    for item in forbidden:
        spans = _find_spans(hypothesis, item)
        outside = [
            span for span in spans
            if not any(start <= span[0] and span[1] <= end
                       for start, end in merged)
        ]
        if outside:
            bad.append(item)
    ok = not bad and (bool(hits) or not required)
    if bad:
        reason = "forbidden rendering present: " + ", ".join(bad)
    elif not hits and required:
        reason = "none of the allowed renderings present: " + ", ".join(allowed)
    else:
        reason = "allowed rendering present" if hits else "optional rendering absent"
    return {
        "name": str(term.get("name") or ""),
        "passed": ok,
        "required": bool(required),
        "matched": hits,
        "forbidden_matched": bad,
        "allowed": allowed,
        "reason": reason,
    }


def _check_terms(assertion: Mapping[str, Any], hypothesis: str,
                 *, single: bool = False) -> List[Dict[str, Any]]:
    terms: Sequence[Mapping[str, Any]]
    if single or "terms" not in assertion:
        terms = [assertion]
    else:
        terms = [term for term in assertion.get("terms") or [] if isinstance(term, Mapping)]
    return [_matches_term(term, hypothesis) for term in terms]


def _check_quotes(assertion: Mapping[str, Any], hypothesis: str) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    forbidden = assertion.get("forbidden_pairs") or []
    for index, pair in enumerate(forbidden):
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            continue
        opening, closing = str(pair[0]), str(pair[1])
        if not opening or not closing:
            continue
        pattern = re.compile(re.escape(opening) + r"[^\n]{0,200}?" + re.escape(closing))
        match = pattern.search(hypothesis)
        results.append({
            "name": f"forbidden_quote_pair_{index}",
            "passed": match is None,
            "forbidden_matched": [match.group(0)] if match else [],
            "reason": (f"forbidden quote pair present: {match.group(0)}"
                       if match else "forbidden quote pair absent"),
        })
    default_pairs = [(str(pair[0]), str(pair[1]))
                     for pair in (assertion.get("allowed_pairs") or [])
                     if isinstance(pair, (list, tuple)) and len(pair) == 2]
    required_quoted = assertion.get("required_quoted") or []
    if not required_quoted:
        results.append({
            "name": "quote_style",
            "passed": not any(not item["passed"] for item in results),
            "reason": "quote style check completed",
        })
        return results
    for index, entry in enumerate(required_quoted):
        if not isinstance(entry, Mapping):
            results.append({"name": f"quoted_{index}", "passed": False,
                            "reason": "invalid required_quoted entry"})
            continue
        pairs = [(str(pair[0]), str(pair[1]))
                 for pair in (entry.get("allowed_pairs") or default_pairs)
                 if isinstance(pair, (list, tuple)) and len(pair) == 2]
        contents = [str(value) for value in entry.get("allowed_contents") or []
                    if str(value).strip()]
        matched = ""
        for content in contents:
            for opening, closing in pairs:
                pattern = (re.escape(opening) + re.escape(content)
                           + re.escape(closing))
                if re.search(pattern, hypothesis):
                    matched = opening + content + closing
                    break
            if matched:
                break
        results.append({
            "name": f"quoted_{index}",
            "passed": bool(matched),
            "matched": [matched] if matched else [],
            "allowed_contents": contents,
            "allowed_pairs": [list(pair) for pair in pairs],
            "reason": ("required quoted rendering present" if matched else
                       "no allowed content inside an allowed quote pair: "
                       + ", ".join(contents)),
        })
    return results


def score_assertion(assertion: Mapping[str, Any], hypothesis: str,
                    *, index: int = 0) -> Dict[str, Any]:
    """Evaluate one deterministic assertion against a candidate translation."""
    kind = str(assertion.get("type") or "")
    checks: List[Dict[str, Any]]
    if kind == "term_set":
        checks = _check_terms(assertion, hypothesis)
    elif kind == "entity":
        checks = _check_terms(assertion, hypothesis, single=True)
    elif kind == "determiner":
        checks = _check_terms(assertion, hypothesis, single=True)
    elif kind == "quotes":
        checks = _check_quotes(assertion, hypothesis)
    else:
        checks = [{"name": kind or f"assertion_{index}", "passed": False,
                   "reason": f"unsupported assertion type {kind!r}"}]
    passed = bool(checks) and all(check.get("passed") is True for check in checks)
    return {
        "id": str(assertion.get("id") or f"assertion_{index}"),
        "type": kind,
        "passed": passed,
        "checks": checks,
        "reason": "passed" if passed else "failed deterministic assertion",
    }


def score_deterministic(item: Mapping[str, Any], hypothesis: str) -> Dict[str, Any]:
    """Run every deterministic assertion on one candidate translation."""
    assertions = [item for item in (item.get("deterministic") or [])
                  if isinstance(item, Mapping)]
    if not assertions:
        return {"passed": True, "status": "not_applicable", "assertions": [],
                "failed_assertion_ids": []}
    results = [score_assertion(assertion, hypothesis, index=index)
               for index, assertion in enumerate(assertions)]
    failed = [str(result["id"]) for result in results
              if not result.get("passed")]
    return {
        "passed": not failed,
        "status": "pass" if not failed else "fail",
        "assertions": results,
        "failed_assertion_ids": failed,
    }
