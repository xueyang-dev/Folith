"""Budget-bounded whole-book consistency selection for the final review pass.

The post-translation targeted review used to select at most eight global-risk
segments.  This module keeps the whole-book candidate scan (all unresolved
consistency findings, ordered by severity) while replacing the hard-coded cap
with an explicit, bounded model budget:

* deterministic glossary findings are handled by the deterministic repair
  suggestions (#794) and do not consume model budget;
* the default budget equals the historical cap (8 segments), so an ordinary run
  makes no additional paid model calls;
* a caller may raise the budget up to a hard upper bound (32 segments) through
  state/pipeline config or the environment; doing so emits a visible warning;
* a budget of 0 performs only the deterministic sweep.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Mapping, Optional, Set, Tuple

from . import models
from . import terminology as _terminology

DEFAULT_BUDGET = 8
MAX_BUDGET = 32
BUDGET_ENV = "FOLITH_TARGETED_FINAL_REVIEW_BUDGET"
BUDGET_STATE_KEY = "targeted_final_review_budget"

_UNKNOWN_SPAN = "未使用首选译名"


@dataclass
class FinalReviewSelection:
    segment_ids: List[int]
    candidate_segment_ids: List[int]
    deterministic_segment_ids: List[int]
    budget: int
    default_budget: int = DEFAULT_BUDGET
    max_budget: int = MAX_BUDGET
    warnings: List[str] = field(default_factory=list)


def _configured_budget(state: Mapping[str, Any]) -> Tuple[Any, str]:
    raw = os.environ.get(BUDGET_ENV)
    if raw is not None and str(raw).strip():
        return raw, "environment"
    if BUDGET_STATE_KEY in state:
        raw = state.get(BUDGET_STATE_KEY)
        if raw is not None and str(raw).strip():
            return raw, "state"
    pipeline = state.get("pipeline_config") or {}
    if isinstance(pipeline, Mapping):
        raw = pipeline.get(BUDGET_STATE_KEY)
        if raw is not None and str(raw).strip():
            return raw, "pipeline_config"
    return None, ""


def targeted_final_review_budget(state: Optional[Mapping[str, Any]]) -> Tuple[int, List[str]]:
    """Resolve the model-review segment budget and any disclosure warnings."""
    state = state if isinstance(state, Mapping) else {}
    raw, source = _configured_budget(state)
    if raw is None:
        return DEFAULT_BUDGET, []
    warnings: List[str] = []
    try:
        value = int(raw)
    except (TypeError, ValueError):
        warnings.append(
            f"全书一致性定向复核预算配置无效（{source}：{raw!r}），"
            f"使用默认 {DEFAULT_BUDGET} 段。")
        return DEFAULT_BUDGET, warnings
    if value < 0:
        warnings.append(
            f"全书一致性定向复核预算为负数（{source}：{value}），按 0 处理。")
        value = 0
    if value > MAX_BUDGET:
        warnings.append(
            f"全书一致性定向复核预算 {value} 段超过上限 {MAX_BUDGET} 段，"
            f"已按上限 {MAX_BUDGET} 段执行。")
        value = MAX_BUDGET
    if value > DEFAULT_BUDGET:
        warnings.append(
            f"全书一致性定向复核模型预算已设为 {value} 段"
            f"（默认 {DEFAULT_BUDGET} 段，上限 {MAX_BUDGET} 段）；"
            "模型复核调用量会相应增加。")
    return value, warnings


def _entries_by_id(state: Mapping[str, Any]) -> Dict[str, Mapping[str, Any]]:
    raw = state.get("glossary") or (state.get("glossary_frozen") or {}).get("entries") or []
    try:
        entries = models.normalize_glossary(raw)
    except Exception:  # noqa: BLE001 - malformed legacy state must not break review
        entries = []
    return {str(entry.get("id") or ""): entry for entry in entries
            if isinstance(entry, Mapping) and str(entry.get("id") or "")}


def _finding_handled_deterministically(finding: Mapping[str, Any],
                                       entries: Mapping[str, Mapping[str, Any]]) -> bool:
    """Whether a consistency finding needs no model judgement.

    A glossary conflict whose segment already uses the preferred rendering is
    correct; one whose observed rendering is a forbidden form or a leaked
    source form can be repaired through the deterministic preview/confirm path
    (#794).  "Other rendering" conflicts stay for the budgeted model review.
    """
    if str(finding.get("type") or "") != "glossary" or not finding.get("conflict"):
        return False
    entry = entries.get(str(finding.get("entry_id") or ""))
    if entry is None:
        return False
    if str(entry.get("behavior") or "translate") != "translate":
        return False
    if str(entry.get("status") or "") not in ("locked", "provisional"):
        return False
    preferred = str(entry.get("preferred") or entry.get("target") or "").strip()
    observed = str(finding.get("target_span") or "").strip()
    if not preferred or not observed or observed == _UNKNOWN_SPAN:
        return False
    if observed.casefold() == preferred.casefold():
        return True
    forbidden = {str(value).strip().casefold()
                 for value in entry.get("forbidden") or []
                 if str(value or "").strip()}
    if observed.casefold() in forbidden:
        return True
    source_forms = {str(value).strip().casefold()
                    for value in _terminology.matching_source_forms(entry)
                    if str(value or "").strip()}
    return (observed.casefold() in source_forms
            and observed.casefold() not in preferred.casefold())


def _risk_findings(state: Mapping[str, Any],
                   blocked_source_indexes: Set[int]) -> List[Tuple[int, int, bool]]:
    pairs = state.get("pairs") or []
    if not pairs:
        return []
    entries = _entries_by_id(state)
    severity_rank = {"blocking": 0, "actionable": 1, "informational": 2}
    selected: Dict[int, Dict[str, Any]] = {}
    for finding in state.get("findings") or []:
        if not isinstance(finding, Mapping) or finding.get("resolved"):
            continue
        finding_type = str(finding.get("type") or "").strip().lower()
        category = str(finding.get("category") or "").strip().lower()
        is_global_consistency_risk = (
            finding_type in {"knowledge_conflict", "entity_conflict"}
            or (finding_type == "glossary" and finding.get("conflict"))
            or (finding.get("conflict") and category == "terminology_consistency")
        )
        if not is_global_consistency_risk:
            continue
        raw_index = finding.get("segment_id", finding.get("segment_index"))
        try:
            segment_id = int(raw_index)
        except (TypeError, ValueError):
            continue
        if (isinstance(raw_index, bool) or not 0 <= segment_id < len(pairs)
                or segment_id in blocked_source_indexes):
            continue
        score = severity_rank.get(str(finding.get("severity") or ""), 3)
        deterministic = _finding_handled_deterministically(finding, entries)
        previous = selected.get(segment_id)
        if previous is None:
            selected[segment_id] = {"score": score, "deterministic": deterministic}
        else:
            previous["score"] = min(previous["score"], score)
            previous["deterministic"] = previous["deterministic"] and deterministic
    return [(segment_id, meta["score"], bool(meta["deterministic"]))
            for segment_id, meta in selected.items()]


def select_targeted_final_review(
    state: Mapping[str, Any],
    *,
    blocked_source_indexes: Iterable[int] = (),
    limit: Optional[int] = None,
) -> FinalReviewSelection:
    """Select the budgeted model-review segments from the whole-book findings."""
    blocked = {int(index) for index in blocked_source_indexes or ()
               if isinstance(index, int) and not isinstance(index, bool)}
    risks = _risk_findings(state, blocked)
    deterministic = sorted(segment_id for segment_id, _score, det in risks if det)
    candidates = sorted(((segment_id, score) for segment_id, score, det in risks if not det),
                        key=lambda item: (item[1], item[0]))
    candidate_ids = [segment_id for segment_id, _score in candidates]
    budget, warnings = targeted_final_review_budget(state)
    if limit is not None:
        try:
            budget = max(0, int(limit))
        except (TypeError, ValueError):
            budget = DEFAULT_BUDGET
        if budget > MAX_BUDGET:
            budget = MAX_BUDGET
    if candidate_ids and len(candidate_ids) > budget:
        warnings.append(
            f"全书一致性定向复核候选 {len(candidate_ids)} 段，本次模型复核预算 "
            f"{budget} 段（默认 {DEFAULT_BUDGET} 段，上限 {MAX_BUDGET} 段）；"
            "其余冲突保留为确定性回修或人工确认。")
    return FinalReviewSelection(
        segment_ids=candidate_ids[:budget],
        candidate_segment_ids=candidate_ids,
        deterministic_segment_ids=deterministic,
        budget=budget,
        warnings=warnings,
    )


def targeted_final_review_ids(
    state: Mapping[str, Any],
    *,
    blocked_source_indexes: Iterable[int] = (),
    limit: Optional[int] = None,
) -> List[int]:
    return select_targeted_final_review(
        state, blocked_source_indexes=blocked_source_indexes, limit=limit
    ).segment_ids
