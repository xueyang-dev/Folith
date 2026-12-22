"""Offline small-sample Bench metrics (#466): adherence, consistency, format, cost.

These helpers are deterministic and offline: they read only the replay state
already built by ``benchmark/small_sample/run.py``, never import a model, and
never make a network call.  They complement the existing terminology / QA /
workflow metrics without changing those evaluators.

Scope / limits:
* term adherence is per locked glossary occurrence (translate + preserve);
* cross-chapter consistency compares observed target forms of glossary terms
  across the sample's optional ``chapter`` groups, not an external NER model;
* entity consistency measures preferred-target adherence for ``EntityRegistry``
  records across the sample's segments/chapters, reusing the existing registry
  normalisation, ``term_matches`` boundary and live consistency findings;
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
from typing import Any, Dict, List, Mapping, Optional, Sequence

from folith import consistency
from folith import models
from folith import terminology
from folith import usage
from folith.entity_registry import EntityRegistry, record_usage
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


def _entity_source_forms(record: Mapping[str, Any]) -> List[str]:
    forms = [str(record.get("source_form") or "").strip()]
    forms.extend(str(alias or "").strip() for alias in record.get("aliases") or [])
    return [form for form in forms if form]


def _entity_usage(record: Mapping[str, Any],
                  records: Sequence[Mapping[str, Any]]) -> tuple:
    """Return (match_usage, ambiguous) for one entity record.

    This mirrors the existing consistency detector: a work title is always
    matched as work-title usage; a plain concept only needs usage-aware
    matching when the same surface form also has a work-title record.  No
    matching semantics are changed here.
    """
    usage = record_usage(record)
    forms = {consistency.spelling(form).casefold()
             for form in _entity_source_forms(record)}
    forms.discard("")
    usages = {usage}
    for other in records:
        if other is record or other.get("status") == "rejected":
            continue
        other_forms = {consistency.spelling(form).casefold()
                       for form in _entity_source_forms(other)}
        other_forms.discard("")
        if forms & other_forms:
            usages.add(record_usage(other))
    ambiguous = len(usages) > 1
    if usage == terminology.USAGE_WORK_TITLE:
        return terminology.USAGE_WORK_TITLE, ambiguous
    if ambiguous:
        return terminology.USAGE_PLAIN, True
    return None, False


def _entity_observed_form(record: Mapping[str, Any], target: str,
                          variants: Sequence[str], usage: Any) -> tuple:
    preferred = consistency.spelling(record.get("preferred_target"))
    preferred_cf = preferred.casefold()
    preferred_present = bool(preferred) and term_matches(
        preferred, target, usage=usage)
    nonpreferred: List[str] = []
    for variant in variants:
        text = consistency.spelling(variant)
        if not text or text.casefold() == preferred_cf:
            continue
        if text not in nonpreferred:
            nonpreferred.append(text)
    if preferred_present and not nonpreferred:
        return f"preferred:{preferred}", True
    if preferred_present:
        forms = sorted({f"preferred:{preferred}",
                        *(f"variant:{item}" for item in nonpreferred)})
        return "mixed:" + "|".join(forms), False
    if nonpreferred:
        return "variant:" + "|".join(sorted(nonpreferred)), False
    return f"other:{target}", False


def compute_entity_consistency(
        state: Mapping[str, Any],
        registry_entries: Optional[Sequence[Mapping[str, Any]]] = None,
) -> Dict[str, Any]:
    """Entity preferred-target adherence and cross-chapter consistency (#479).

    The metric is deterministic and read-only.  It normalizes the supplied
    ``entity_registry`` records through the existing ``EntityRegistry`` (or
    reads ``state["entity_registry"]`` when omitted), scans every source-
    matching segment with the existing ``term_matches`` boundary, and treats
    an occurrence as adhering only when the locked/preferred target appears
    and no other known variant appears in the same target.  Unknown and mixed
    forms are counted as failures and never collapsed into one shared form.

    Cross-chapter consistency counts only entities that occur in at least two
    distinct segment ``chapter`` labels; an entity is consistent when every
    chapter uses only its preferred target.  ``conflicting_entities`` uses the
    existing live ``consistency.findings`` detector, so the metric reports both
    adherence and the detector's conflict count without inventing a new matcher.
    """
    pairs = [pair if isinstance(pair, Mapping) else {}
             for pair in (state.get("pairs") or [])]
    raw_records = (registry_entries if registry_entries is not None
                   else state.get("entity_registry") or [])
    records = EntityRegistry(raw_records or []).records
    known_state = dict(state)
    known_state["entity_registry"] = records
    known_forms = consistency.collect_known_forms(known_state)
    decisions = state.get("concept_decisions")

    chapters_seen = sorted({
        str(pair.get("chapter") or "default") for pair in pairs
    })
    rows: List[Dict[str, Any]] = []
    total_occurrences = total_preferred = total_failed = 0
    conflict_entities = 0
    multi_chapter_checked = consistent_entities = 0

    for record in records:
        if record.get("status") == "rejected":
            continue
        preferred = consistency.spelling(record.get("preferred_target"))
        if not preferred:
            continue
        forms = _entity_source_forms(record)
        if not forms:
            continue
        usage, ambiguous = _entity_usage(record, records)
        variants_by_index = {
            int(row["index"]): list(row.get("variants") or [])
            for row in consistency.current_occurrences(
                record, pairs, known_forms=known_forms, usage=usage)
            if isinstance(row.get("index"), int)
        }
        live = consistency.findings(
            [dict(record)], pairs, decisions, known_forms=known_forms,
            usage=(usage if ambiguous else None))
        occurrences = passed = failed = 0
        by_chapter: Dict[str, set] = {}
        for index, pair in enumerate(pairs):
            if pair.get("excluded"):
                continue
            source_text = str(pair.get("source") or "")
            if not any(term_matches(form, source_text, usage=usage)
                       for form in forms):
                continue
            occurrences += 1
            target = str(pair.get("target") or "")
            form, ok = _entity_observed_form(
                record, target, variants_by_index.get(index, ()), usage)
            if ok:
                passed += 1
            else:
                failed += 1
            chapter = str(pair.get("chapter") or "default")
            by_chapter.setdefault(chapter, set()).add(form)
        if occurrences == 0:
            continue
        chapter_forms = {
            chapter: sorted(values)
            for chapter, values in sorted(by_chapter.items())
        }
        multi_chapter = len(by_chapter) >= 2
        consistent = False
        if multi_chapter:
            multi_chapter_checked += 1
            chapter_values = [tuple(values)
                              for values in chapter_forms.values()]
            recognized_preferred = all(
                len(values) == 1 and values[0].startswith("preferred:")
                for values in chapter_forms.values()
            )
            consistent = recognized_preferred and len(set(chapter_values)) == 1
            if consistent:
                consistent_entities += 1
        is_conflict = bool(live)
        if is_conflict:
            conflict_entities += 1
        total_occurrences += occurrences
        total_preferred += passed
        total_failed += failed
        rows.append({
            "source": str(record.get("source_form") or ""),
            "preferred_target": preferred,
            "entity_type": str(record.get("entity_type") or ""),
            "behavior": str(record.get("behavior") or "translate"),
            "status": str(record.get("status") or ""),
            "usage": record_usage(record),
            "occurrences": occurrences,
            "preferred_occurrences": passed,
            "failed": failed,
            "rate": round(passed / occurrences, 4) if occurrences else None,
            "chapters": chapter_forms,
            "multi_chapter": multi_chapter,
            "consistent": consistent if multi_chapter else None,
            "conflict": is_conflict,
        })

    rows.sort(key=lambda row: (
        row["source"].casefold(),
        row["usage"],
        row["preferred_target"].casefold(),
    ))
    return {
        "chapters_seen": chapters_seen,
        "entities_checked": len(rows),
        "occurrences": total_occurrences,
        "preferred_occurrences": total_preferred,
        "failed": total_failed,
        "adherence_rate": (
            round(total_preferred / total_occurrences, 4)
            if total_occurrences else None
        ),
        "conflicting_entities": conflict_entities,
        "multi_chapter_entities": multi_chapter_checked,
        "consistent_entities": consistent_entities,
        "inconsistent_entities": multi_chapter_checked - consistent_entities,
        "consistency_rate": (
            round(consistent_entities / multi_chapter_checked, 4)
            if multi_chapter_checked else None
        ),
        "per_entity": rows,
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
