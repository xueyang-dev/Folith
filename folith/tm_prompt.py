"""Bounded fuzzy-TM reference injection for the production translation prompt (#677).

Production translation (`context_mode="fixed"`) only used exact/normalized TM
prefill.  This module asks the #148 fuzzy candidate read path for high-similarity
segments and turns the top hits into **reference examples** in the dynamic part
of the context packet.  It never writes a target, never marks a pair reviewed,
and never overrides a locked term.

The default is **off**: injecting references changes every prompt and therefore
every result-cache key, and #677's quality/cost trade-off has not been calibrated
on Folith Bench yet.  Enable it per task with::

    pipeline_config["fuzzy_tm_prompt"] = {
        "enabled": True,
        "threshold": 75,
        "max_refs": 2,
        "budget_tokens": 180,
    }

Budget rule: refs are considered in segment order and score order; a reference
is clipped to ``max_source_chars`` / ``max_target_chars`` and added only while
the estimated total stays within ``budget_tokens``.  A candidate that does not
fit is skipped (the next, smaller candidate may still fit).  This keeps the
section deterministic and never lets it crowd out the locked glossary or the
current batch.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

from . import usage
from .engine import tm_store
from .textual import normalize_language

DEFAULT_THRESHOLD = 75
DEFAULT_MAX_REFS = 2
DEFAULT_BUDGET_TOKENS = 180
MAX_SOURCE_CHARS = 240
MAX_TARGET_CHARS = 240


@dataclass(frozen=True)
class FuzzyTMPromptConfig:
    enabled: bool = False
    threshold: int = DEFAULT_THRESHOLD
    max_refs: int = DEFAULT_MAX_REFS
    budget_tokens: int = DEFAULT_BUDGET_TOKENS


def _as_bool(value: Any) -> Optional[bool]:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in {"true", "yes", "on", "1"}:
            return True
        if text in {"false", "no", "off", "0"}:
            return False
    return None


def _as_int(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number


def resolve_config(
    pipeline_config: Optional[Mapping[str, Any]] = None,
) -> FuzzyTMPromptConfig:
    """Read the per-task switch; malformed values fall back to safe defaults."""
    raw: Any = None
    if isinstance(pipeline_config, Mapping):
        raw = pipeline_config.get("fuzzy_tm_prompt")
        if raw is None:
            raw = pipeline_config.get("fuzzy_tm_prompt_enabled")
    values: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
    flat = pipeline_config if isinstance(pipeline_config, Mapping) else {}

    def pick(key: str, flat_key: str) -> Any:
        if key in values:
            return values.get(key)
        if raw is not None and not isinstance(raw, Mapping) and key == "enabled":
            return raw
        if flat_key in flat:
            return flat.get(flat_key)
        return None

    enabled = _as_bool(pick("enabled", "fuzzy_tm_prompt_enabled"))
    threshold = _as_int(pick("threshold", "fuzzy_tm_prompt_threshold"))
    max_refs = _as_int(pick("max_refs", "fuzzy_tm_prompt_max_refs"))
    budget = _as_int(pick("budget_tokens", "fuzzy_tm_prompt_budget_tokens"))
    return FuzzyTMPromptConfig(
        enabled=bool(enabled) if enabled is not None else False,
        threshold=min(100, max(0, threshold)) if threshold is not None
        else DEFAULT_THRESHOLD,
        max_refs=min(5, max(0, max_refs)) if max_refs is not None
        else DEFAULT_MAX_REFS,
        budget_tokens=max(0, budget) if budget is not None
        else DEFAULT_BUDGET_TOKENS,
    )


def build_index(tm: Mapping[str, Any], target_lang: str,
                pipeline_config: Optional[Mapping[str, Any]] = None) -> Any:
    """Build the #148 candidate index once per run, or ``None`` when disabled."""
    config = resolve_config(pipeline_config)
    if not config.enabled or not tm or not normalize_language(target_lang):
        return None
    return tm_store.tm_candidate_index(tm, target_lang)


def _normal(value: Any) -> str:
    return " ".join(str(value or "").split())


def _clip(value: Any, limit: int) -> str:
    text = _normal(value)
    if len(text) <= limit:
        return text
    return text[:max(0, limit - 1)].rstrip() + "…"


def _locked_terms(glossary_entries: Iterable[Any]) -> List[Mapping[str, Any]]:
    locked: List[Mapping[str, Any]] = []
    for entry in glossary_entries or ():
        if not isinstance(entry, Mapping):
            continue
        if str(entry.get("status") or "") != "locked" and \
                str(entry.get("behavior") or "") != "preserve":
            continue
        locked.append(entry)
    return locked


def _term_conflict(source: str, candidate_target: str,
                   glossary_entries: Iterable[Any]) -> bool:
    """A locked term always wins over a TM reference."""
    folded_source = str(source or "").casefold()
    folded_target = str(candidate_target or "").casefold()
    for entry in _locked_terms(glossary_entries):
        forms = [str(entry.get("source") or "")] + list(
            entry.get("source_aliases") or ())
        present = [form for form in forms if form and form.casefold() in folded_source]
        for form in forms:
            for forbidden in entry.get("forbidden") or ():
                forbidden_text = str(forbidden or "").strip().casefold()
                if forbidden_text and forbidden_text in folded_target:
                    return True
        if not present:
            continue
        behavior = str(entry.get("behavior") or "").casefold()
        if behavior == "preserve":
            if not any(form.casefold() in folded_target for form in present):
                return True
            continue
        preferred = str(entry.get("preferred") or entry.get("target") or "").strip()
        if preferred and preferred.casefold() not in folded_target:
            return True
    return False


def _reference_text(reference: Mapping[str, Any]) -> str:
    return (f"- 段 {reference.get('segment_index', '?')}（相似度 "
            f"{reference.get('score', 0)}%）原文：{reference.get('source', '')}\n"
            f"  参考译文：{reference.get('target', '')}")


def _reference_cost(reference: Mapping[str, Any]) -> int:
    return usage.estimate_text_tokens(_reference_text(reference)) + 1


def references_for_batch(
    texts: Sequence[Any],
    tm: Mapping[str, Any],
    target_lang: str,
    *,
    index: Any = None,
    glossary_entries: Iterable[Any] = (),
    pipeline_config: Optional[Mapping[str, Any]] = None,
    config: Optional[FuzzyTMPromptConfig] = None,
    segment_indexes: Optional[Sequence[int]] = None,
) -> List[Dict[str, Any]]:
    """Return bounded, locked-term-safe fuzzy TM references for one batch."""
    resolved = config or resolve_config(pipeline_config)
    if not resolved.enabled or not tm or not normalize_language(target_lang):
        return []
    if index is None:
        index = tm_store.tm_candidate_index(tm, target_lang)
    indexes = list(segment_indexes) if segment_indexes is not None \
        else list(range(len(texts)))
    locked = _locked_terms(glossary_entries)
    references: List[Dict[str, Any]] = []
    used_tokens = 0
    seen = set()
    for position, text in enumerate(texts):
        source = str(text or "")
        if not _normal(source):
            continue
        segment_index = indexes[position] if position < len(indexes) else position
        candidates = tm_store.tm_candidates(
            tm, source, target_lang,
            threshold=resolved.threshold,
            limit=resolved.max_refs,
            fuzzy=True,
            index=index,
        )
        for candidate in candidates:
            if not isinstance(candidate, Mapping):
                continue
            if str(candidate.get("kind") or "") != "fuzzy" \
                    and not candidate.get("context_conflict"):
                continue
            key = (candidate.get("key"), segment_index)
            if key in seen:
                continue
            clipped_source = _clip(candidate.get("source"), MAX_SOURCE_CHARS)
            clipped_target = _clip(candidate.get("target"), MAX_TARGET_CHARS)
            if _term_conflict(source, clipped_target, locked):
                continue
            reference = {
                "segment_index": segment_index,
                "score": int(candidate.get("score") or 0),
                "similarity": round(float(candidate.get("score") or 0) / 100.0, 2),
                "source": clipped_source,
                "target": clipped_target,
                "context_status": candidate.get("context_status") or "unknown",
                "context_conflict": bool(candidate.get("context_conflict")),
                "kind": candidate.get("kind") or "fuzzy",
            }
            cost = _reference_cost(reference)
            if cost > resolved.budget_tokens - used_tokens:
                # Deterministic truncation rule: skip this candidate, keep the
                # remaining budget for later, smaller references.
                continue
            seen.add(key)
            references.append(reference)
            used_tokens += cost
    return references
