"""Offline small-sample Bench metrics (#466): adherence, consistency, format, cost.

These helpers are deterministic and offline: they read only the replay state
already built by ``benchmark/small_sample/run.py``, never import a model, and
never make a network call.  They complement the existing terminology / QA /
workflow metrics without changing those evaluators.

Scope / limits:
* term adherence is per locked glossary occurrence (translate + preserve);
* cross-chapter consistency compares observed target forms of glossary terms
  across the sample's optional ``chapter`` groups, not an external NER model;
* format integrity compares explicit inline markup tags, template placeholders
  and hard line breaks between source and target;
* cost is the observed offline cost (zero provider calls) plus character-based
  token estimates from ``folith.usage.estimate_text_tokens``.  It is not a bill
  and no price table is invented;
* local elapsed time and the two-run noise range are measured by the runner
  only when ``--repeat-runs`` is requested, so the default report stays
  byte-deterministic.
"""
from __future__ import annotations

import re
from collections import Counter
from typing import Any, Dict, List, Mapping, Sequence

from folith import models
from folith import usage
from folith.terminology import term_matches

# Same markup shape as folith.engine.glossary_checks._TAG_TOKEN_RE.
_INLINE_TAG_RE = re.compile(r"</?[A-Za-z!][^<>]{0,158}>")
# Explicit placeholders only: do not guess arbitrary braces in prose.
_PLACEHOLDER_RE = re.compile(
    r"⟦/?\d+⟧|\{\{[^{}\n]+\}\}|\{[A-Za-z_][A-Za-z0-9_]*\}|"
    r"%\([A-Za-z_][A-Za-z0-9_]*\)[sdif]|%[sdif]"
)


def _locked_entries(glossary_entries: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    entries = models.normalize_glossary(glossary_entries)
    return [entry for entry in entries if entry.get("status") == "locked"]


def compute_term_adherence(state: Mapping[str, Any],
                           glossary_entries: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """Per-occurrence adherence to every locked glossary entry (#466).

    A translate occurrence passes when the preferred target appears and none
    of the entry's forbidden target forms appears.  A preserve occurrence
    passes when the source form is retained in the target.  The result is
    disjoint from the existing ``terminology`` block (which remains unchanged),
    but uses the same glossary normalisation and ``term_matches`` boundary.
    """
    pairs = list(state.get("pairs") or [])
    per_term: List[Dict[str, Any]] = []
    total_occurrences = total_passed = 0
    forbidden_violations = preserve_failures = 0
    translate_occurrences = preserve_occurrences = 0

    for entry in _locked_entries(glossary_entries):
        source = str(entry.get("source") or "")
        behavior = str(entry.get("behavior") or "translate")
        preferred = str(entry.get("preferred") or entry.get("target") or "")
        forbidden = [str(item) for item in entry.get("forbidden") or [] if str(item)]
        occurrences = passed = failed = forbidden_hits = 0
        for pair in pairs:
            if not term_matches(source, str(pair.get("source") or "")):
                continue
            occurrences += 1
            target = str(pair.get("target") or "")
            if behavior == "preserve":
                ok = term_matches(source, target)
            else:
                bad = any(term_matches(form, target) for form in forbidden)
                if bad:
                    forbidden_hits += 1
                ok = bool(preferred) and term_matches(preferred, target) and not bad
            if ok:
                passed += 1
            else:
                failed += 1
        total_occurrences += occurrences
        total_passed += passed
        forbidden_violations += forbidden_hits
        if behavior == "preserve":
            preserve_occurrences += occurrences
            preserve_failures += failed
        else:
            translate_occurrences += occurrences
        per_term.append({
            "term": source,
            "behavior": behavior,
            "occurrences": occurrences,
            "passed": passed,
            "failed": failed,
            "rate": round(passed / occurrences, 4) if occurrences else None,
            "forbidden_violations": forbidden_hits,
        })

    return {
        "locked_occurrences": total_occurrences,
        "translate_occurrences": translate_occurrences,
        "preserve_occurrences": preserve_occurrences,
        "passed": total_passed,
        "failed": total_occurrences - total_passed,
        "adherence_rate": (
            round(total_passed / total_occurrences, 4) if total_occurrences else None
        ),
        "forbidden_violations": forbidden_violations,
        "preserve_failures": preserve_failures,
        "per_term": per_term,
    }


def _observed_form(entry: Mapping[str, Any], target: str) -> str:
    """Classify the target surface form seen for one glossary occurrence.

    Unknown forms keep their observed target text (``other:<target>``) instead
    of collapsing to one shared sentinel, and a target that mixes recognised
    forms (for example preferred + forbidden) gets its own ``mixed:`` form
    (#466 review B1).  Neither class is counted as a consistent term below.
    """
    source = str(entry.get("source") or "")
    preferred = str(entry.get("preferred") or entry.get("target") or "")
    declared = str(entry.get("target") or "")
    behavior = str(entry.get("behavior") or "translate")
    candidates: List[str] = []
    if behavior == "preserve":
        if source and term_matches(source, target):
            candidates.append(f"source:{source}")
        if preferred and term_matches(preferred, target):
            candidates.append(f"preferred:{preferred}")
    else:
        if preferred and term_matches(preferred, target):
            candidates.append(f"preferred:{preferred}")
        for form in entry.get("forbidden") or []:
            form = str(form or "")
            if form and term_matches(form, target):
                candidates.append(f"forbidden:{form}")
        if (declared and declared != preferred
                and term_matches(declared, target)):
            candidates.append(f"declared:{declared}")
    forms = sorted(dict.fromkeys(candidates))
    if not forms:
        return f"other:{target}"
    if len(forms) == 1:
        return forms[0]
    return "mixed:" + "|".join(forms)


def compute_cross_chapter_consistency(
        state: Mapping[str, Any],
        glossary_entries: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """Compare observed target forms of glossary terms across chapters (#466).

    Chapters come from each segment's optional ``chapter`` label; without one
    the whole sample is one chapter and no cross-chapter claim is made.  Only
    locked glossary terms that occur in at least two distinct chapters count.
    A term is consistent when every chapter uses exactly one form and all
    chapters use the same form.
    """
    pairs = list(state.get("pairs") or [])
    chapters_seen = sorted({
        str(pair.get("chapter") or "default") for pair in pairs
    })
    rows: List[Dict[str, Any]] = []
    consistent_count = 0

    for entry in _locked_entries(glossary_entries):
        source = str(entry.get("source") or "")
        by_chapter: Dict[str, set] = {}
        for pair in pairs:
            if not term_matches(source, str(pair.get("source") or "")):
                continue
            chapter = str(pair.get("chapter") or "default")
            form = _observed_form(entry, str(pair.get("target") or ""))
            by_chapter.setdefault(chapter, set()).add(form)
        if len(by_chapter) < 2:
            continue
        chapter_forms = {
            chapter: sorted(forms)
            for chapter, forms in sorted(by_chapter.items())
        }
        forms_per_chapter = [tuple(forms) for forms in chapter_forms.values()]
        recognized_single = all(
            len(forms) == 1 and not forms[0].startswith(("mixed:", "other:"))
            for forms in forms_per_chapter
        )
        consistent = (
            recognized_single
            and len(set(forms_per_chapter)) == 1
        )
        if consistent:
            consistent_count += 1
        rows.append({
            "term": source,
            "behavior": str(entry.get("behavior") or "translate"),
            "chapters": chapter_forms,
            "consistent": consistent,
        })

    checked = len(rows)
    return {
        "chapters_seen": chapters_seen,
        "multi_chapter_terms": checked,
        "consistent_terms": consistent_count,
        "inconsistent_terms": checked - consistent_count,
        "consistency_rate": round(consistent_count / checked, 4) if checked else None,
        "per_term": rows,
    }


def _tag_counts(text: str) -> Counter:
    return Counter(_INLINE_TAG_RE.findall(text))


def _placeholder_counts(text: str) -> Counter:
    return Counter(_PLACEHOLDER_RE.findall(text))


def compute_format_integrity(state: Mapping[str, Any]) -> Dict[str, Any]:
    """Check inline tags, template placeholders and hard line breaks (#466)."""
    pairs = list(state.get("pairs") or [])
    violations: List[Dict[str, Any]] = []
    tag_checks = placeholder_checks = linebreak_checks = 0
    tag_mismatches = placeholder_mismatches = linebreak_mismatches = 0

    for index, pair in enumerate(pairs):
        source = str(pair.get("source") or "")
        target = str(pair.get("target") or "")
        src_tags, tgt_tags = _tag_counts(source), _tag_counts(target)
        src_ph, tgt_ph = _placeholder_counts(source), _placeholder_counts(target)
        tag_checks += sum(src_tags.values())
        placeholder_checks += sum(src_ph.values())
        source_breaks, target_breaks = source.count("\n"), target.count("\n")
        linebreak_checks += source_breaks
        missing_tags = sorted((src_tags - tgt_tags).elements())
        extra_tags = sorted((tgt_tags - src_tags).elements())
        missing_ph = sorted((src_ph - tgt_ph).elements())
        extra_ph = sorted((tgt_ph - src_ph).elements())
        breaks_changed = source_breaks != target_breaks
        if missing_tags or extra_tags:
            tag_mismatches += 1
        if missing_ph or extra_ph:
            placeholder_mismatches += 1
        if breaks_changed:
            linebreak_mismatches += 1
        if missing_tags or extra_tags or missing_ph or extra_ph or breaks_changed:
            violations.append({
                "segment_index": index,
                "chapter": str(pair.get("chapter") or "default"),
                "missing_tags": missing_tags,
                "extra_tags": extra_tags,
                "missing_placeholders": missing_ph,
                "extra_placeholders": extra_ph,
                "line_break_mismatch": breaks_changed,
            })

    checked_segments = len(pairs)
    bad_segments = len(violations)
    return {
        "checked_segments": checked_segments,
        "tag_checks": tag_checks,
        "tag_mismatches": tag_mismatches,
        "placeholder_checks": placeholder_checks,
        "placeholder_mismatches": placeholder_mismatches,
        "linebreak_checks": linebreak_checks,
        "linebreak_mismatches": linebreak_mismatches,
        "violating_segments": bad_segments,
        "integrity_rate": (
            round(1.0 - bad_segments / checked_segments, 4) if checked_segments else None
        ),
        "violations": violations,
    }


def compute_cost_metrics(state: Mapping[str, Any]) -> Dict[str, Any]:
    """Observed offline replay cost + deterministic token estimates (#466).

    No provider is called, so observed billable cost is zero and no currency or
    price table is invented.  Token numbers are clearly labelled character-based
    estimates and must not be read as provider billing.
    """
    pairs = list(state.get("pairs") or [])
    source_chars = sum(len(str(pair.get("source") or "")) for pair in pairs)
    target_chars = sum(len(str(pair.get("target") or "")) for pair in pairs)
    prompt_tokens = sum(
        usage.estimate_text_tokens(str(pair.get("source") or "")) for pair in pairs
    )
    completion_tokens = sum(
        usage.estimate_text_tokens(str(pair.get("target") or "")) for pair in pairs
    )
    return {
        "mode": "offline-replay",
        "provider_calls": 0,
        "billable_calls": 0,
        "observed_cost": {"amount": 0.0, "currency": None},
        "pricing_available": False,
        "reason": "offline replay calls no provider; zero billable calls",
        "source_chars": source_chars,
        "target_chars": target_chars,
        "estimated_prompt_tokens": prompt_tokens,
        "estimated_completion_tokens": completion_tokens,
        "estimated_total_tokens": prompt_tokens + completion_tokens,
        "token_note": (
            "character-based estimates via folith.usage.estimate_text_tokens; "
            "not provider usage and not a bill"
        ),
    }


def compute_time_metrics() -> Dict[str, Any]:
    """Default deterministic time block; measured only in repeat-run mode."""
    return {
        "measured": False,
        "elapsed_ms": None,
        "reason": (
            "offline replay is deterministic; pass --repeat-runs N to measure "
            "local elapsed time and its noise range"
        ),
    }
