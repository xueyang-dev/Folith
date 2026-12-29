"""Budget-bounded whole-book consistency selection for the final review pass.

The post-translation targeted review used to select at most eight global-risk
segments.  This module keeps the whole-book candidate scan (all unresolved
consistency findings, ordered by severity) while replacing the hard-coded cap
with an explicit, bounded model budget:

* deterministic glossary findings are handled by the deterministic repair
  suggestions (#794) and do not consume model budget;
* the default budget equals the historical cap (8 segments), so an ordinary run
  makes no additional paid model calls;
* a caller may raise the segment budget up to a hard upper bound (32 segments)
  through state/pipeline config or the environment; doing so emits a visible
  warning;
* a second budget bounds estimated token use for the pass (configurable via
  ``FOLITH_TARGETED_FINAL_REVIEW_TOKEN_BUDGET``; default conservative);
* remaining risk segments after either budget is exhausted stay in the
  existing record's ``segment_ids`` and are reported as uncovered with the
  existing ``reason`` key (no new persisted keys);
* a budget of 0 performs only the deterministic sweep.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Mapping, Optional, Set, Tuple

from . import models
from . import terminology as _terminology
from . import usage as _usage

DEFAULT_BUDGET = 8
MAX_BUDGET = 32
BUDGET_ENV = "FOLITH_TARGETED_FINAL_REVIEW_BUDGET"
BUDGET_STATE_KEY = "targeted_final_review_budget"
TOKEN_BUDGET_ENV = "FOLITH_TARGETED_FINAL_REVIEW_TOKEN_BUDGET"
DEFAULT_TOKEN_BUDGET = 32_000
MAX_TOKEN_BUDGET = 128_000
REVIEW_SEGMENT_OVERHEAD_TOKENS = 2_500

_UNKNOWN_SPAN = "未使用首选译名"


@dataclass
class FinalReviewSelection:
    segment_ids: List[int]
    candidate_segment_ids: List[int]
    deterministic_segment_ids: List[int]
    budget: int
    default_budget: int = DEFAULT_BUDGET
    max_budget: int = MAX_BUDGET
    token_budget: int = DEFAULT_TOKEN_BUDGET
    estimated_tokens: int = 0
    uncovered_segment_ids: List[int] = field(default_factory=list)
    uncovered_reason: str = ""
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


def targeted_final_review_token_budget(
    state: Optional[Mapping[str, Any]] = None,
) -> Tuple[int, List[str]]:
    """Resolve the token ceiling for the final review (environment only).

    A new persisted state field is deliberately not introduced: the token
    ceiling is process configuration and uses the same environment mechanism
    as the segment budget.
    """
    raw = os.environ.get(TOKEN_BUDGET_ENV)
    if raw is None or not str(raw).strip():
        return DEFAULT_TOKEN_BUDGET, []
    warnings: List[str] = []
    try:
        value = int(raw)
    except (TypeError, ValueError):
        warnings.append(
            f"全书一致性定向复核 token 预算配置无效（{TOKEN_BUDGET_ENV}：{raw!r}），"
            f"使用默认 {DEFAULT_TOKEN_BUDGET}。")
        return DEFAULT_TOKEN_BUDGET, warnings
    if value < 0:
        warnings.append(
            f"全书一致性定向复核 token 预算为负数（{TOKEN_BUDGET_ENV}：{value}），按 0 处理。")
        value = 0
    if value > MAX_TOKEN_BUDGET:
        warnings.append(
            f"全书一致性定向复核 token 预算 {value} 超过上限 {MAX_TOKEN_BUDGET}，"
            f"已按上限 {MAX_TOKEN_BUDGET} 执行。")
        value = MAX_TOKEN_BUDGET
    if value > DEFAULT_TOKEN_BUDGET:
        warnings.append(
            f"全书一致性定向复核 token 预算已设为 {value}"
            f"（默认 {DEFAULT_TOKEN_BUDGET}，上限 {MAX_TOKEN_BUDGET}）；"
            "模型复核调用量会相应增加。")
    return value, warnings


def estimate_targeted_review_tokens(
    state: Mapping[str, Any], segment_ids: Iterable[int],
) -> int:
    """Conservative token estimate for reviewing ``segment_ids``.

    Uses the shared usage ledger's character/4 estimator plus the measured
    per-segment reviewer prompt share.  It only runs when cross-book risk
    segments exist (no-risk tasks pay nothing).
    """
    pairs = state.get("pairs") or []
    total = 0
    for index in segment_ids:
        if isinstance(index, bool) or not isinstance(index, int) \
                or not 0 <= index < len(pairs):
            continue
        pair = pairs[index]
        chars = 0
        if isinstance(pair, Mapping):
            chars = len(str(pair.get("source") or "")) + len(str(pair.get("target") or ""))
        total += REVIEW_SEGMENT_OVERHEAD_TOKENS + _usage.estimate_tokens(chars)
    return total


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


def cross_segment_quotes(pairs):
    """Flag a missing Chinese close only where the source closes its quote."""
    start = None
    depth = 0
    for index, pair in enumerate(pairs):
        if pair.get("excluded"):
            start, depth = None, 0
            continue
        # Some books use doubled single marks for nested quotations.
        source = str(pair.get("source") or "").strip().replace("‘‘", "").replace("’’", "")
        target = str(pair.get("target") or "").strip()
        if start is None:
            if ("“" not in target or not re.search(r"[‘“]", source)
                    or re.search(r"[’”][.!?]?$", source)):
                continue
            start = index
        depth += target.count("“") - target.count("”")
        if depth <= 0:
            start, depth = None, 0
        elif index > start and re.search(r"(?:[.!?][’”]|[’”][.!?])$", source):
            if not re.search(r'["」』][.。！？!?]?$', target):
                yield {"segment_id": index, "type": "check", "category": "quote_balance",
                       "severity": "actionable",
                       "reason": f"第 {start + 1} 段起的跨段引文在本段原文结束，译文疑缺右引号，请核对引文范围。"}
            start, depth = None, 0


def build_focus_findings(state: Mapping[str, Any], segment_ids: Iterable[int]) -> List[Dict[str, Any]]:
    """Collect unresolved findings and cross-segment quote alerts for selected segments."""
    selected = set(segment_ids)
    focus_findings = [
        f for f in cross_segment_quotes(state.get("pairs") or [])
        if f["segment_id"] in selected
    ]
    for finding in state.get("findings") or []:
        if not isinstance(finding, dict) or finding.get("resolved"):
            continue
        raw_index = finding.get("segment_id", finding.get("segment_index"))
        try:
            segment_id = int(raw_index)
        except (TypeError, ValueError):
            continue
        if isinstance(raw_index, bool) or segment_id not in selected:
            continue
        item = {
            key: finding.get(key)
            for key in (
                "segment_id", "type", "category", "severity", "reason",
                "source", "preferred_target", "observed_target", "observed_targets",
            ) if finding.get(key) is not None
        }
        item["segment_id"] = segment_id
        focus_findings.append(item)
    return focus_findings


def _risk_findings(state: Mapping[str, Any],
                   blocked_source_indexes: Set[int]) -> List[Tuple[int, int, bool]]:
    pairs = state.get("pairs") or []
    if not pairs:
        return []
    entries = _entries_by_id(state)
    severity_rank = {"blocking": 0, "actionable": 1, "informational": 2}
    selected: Dict[int, Dict[str, Any]] = {}
    for finding in cross_segment_quotes(pairs):
        index = finding["segment_id"]
        if index not in blocked_source_indexes:
            selected[index] = {"score": 1, "deterministic": False}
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
    token_budget: Optional[int] = None,
) -> FinalReviewSelection:
    """Select risk segments within segment and token budgets from all findings."""
    blocked = {int(index) for index in blocked_source_indexes or ()
               if isinstance(index, int) and not isinstance(index, bool)}
    risks = _risk_findings(state, blocked)
    deterministic = sorted(segment_id for segment_id, _score, det in risks if det)
    candidates = sorted(((segment_id, score) for segment_id, score, det in risks if not det),
                        key=lambda item: (item[1], item[0]))
    candidate_ids = [segment_id for segment_id, _score in candidates]
    budget, warnings = targeted_final_review_budget(state)
    token_cap, token_warnings = targeted_final_review_token_budget(state)
    warnings.extend(token_warnings)
    if limit is not None:
        try:
            budget = max(0, int(limit))
        except (TypeError, ValueError):
            budget = DEFAULT_BUDGET
        if budget > MAX_BUDGET:
            budget = MAX_BUDGET
    if token_budget is not None:
        try:
            token_cap = max(0, min(MAX_TOKEN_BUDGET, int(token_budget)))
        except (TypeError, ValueError):
            pass
    if state.get("review_mode") == "always":
        # Full review includes the consistency pass. Respect explicit cost caps.
        if limit is None and _configured_budget(state)[0] is None:
            budget = len(candidate_ids)
        if token_budget is None and not os.environ.get(TOKEN_BUDGET_ENV, "").strip():
            token_cap = sum(estimate_targeted_review_tokens(state, [i]) for i in candidate_ids)
    selected: List[int] = []
    used_tokens = 0
    token_blocked = False
    for segment_id in candidate_ids:
        if len(selected) >= budget:
            break
        cost = estimate_targeted_review_tokens(state, [segment_id])
        if used_tokens + cost > token_cap:
            token_blocked = True
            break
        selected.append(segment_id)
        used_tokens += cost
    uncovered = candidate_ids[len(selected):]
    if uncovered:
        reasons = []
        if len(selected) >= budget:
            reasons.append("segment_budget")
        if token_blocked or used_tokens >= token_cap:
            reasons.append("token_budget")
        uncovered_reason = "budget_exhausted:" + "+".join(reasons or ["token_budget"])
    else:
        uncovered_reason = ""
    if candidate_ids and len(candidate_ids) > budget:
        warnings.append(
            f"全书一致性定向复核候选 {len(candidate_ids)} 段，本次模型复核预算 "
            f"{budget} 段（默认 {DEFAULT_BUDGET} 段，上限 {MAX_BUDGET} 段）；"
            f"未覆盖 {len(uncovered)} 段，其余冲突保留为确定性回修或人工确认。")
    if uncovered and (token_blocked or token_cap < DEFAULT_TOKEN_BUDGET
                      or used_tokens >= token_cap):
        warnings.append(
            f"全书一致性定向复核 token 预算 {token_cap}（默认 {DEFAULT_TOKEN_BUDGET}）"
            f"已耗尽，{len(uncovered)} 段未覆盖；可调整 {TOKEN_BUDGET_ENV}。")
    return FinalReviewSelection(
        segment_ids=selected,
        candidate_segment_ids=candidate_ids,
        deterministic_segment_ids=deterministic,
        budget=budget,
        token_budget=token_cap,
        estimated_tokens=used_tokens,
        uncovered_segment_ids=uncovered,
        uncovered_reason=uncovered_reason,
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


def skipped_targeted_final_review_record(
    selection: FinalReviewSelection,
) -> Dict[str, Any]:
    """Skipped record: no-risk/deterministic unchanged, budget keeps risks listed."""
    if selection.candidate_segment_ids and not selection.segment_ids:
        return targeted_final_review_record(selection, status="skipped")
    return {
        "status": "skipped",
        "reason": ("deterministic_only" if selection.deterministic_segment_ids
                   else "no_cross_book_risk"),
        "segment_ids": [],
        "reviewed_segment_ids": [],
        "failed_segment_ids": [],
    }


def targeted_final_review_record(
    selection: FinalReviewSelection,
    *,
    status: str = "completed",
    reviewed_segment_ids: Iterable[int] = (),
    failed_segment_ids: Iterable[int] = (),
    error: str = "",
) -> Dict[str, Any]:
    """Build a record using only the existing targeted_final_review keys.

    ``segment_ids`` lists every cross-book risk target; an entry absent from
    both ``reviewed_segment_ids`` and ``failed_segment_ids`` is uncovered and
    the existing ``reason`` key explains why (budget exhausted or review
    disabled).  No new persisted keys are introduced.
    """
    reviewed = [int(item) for item in reviewed_segment_ids or ()]
    failed = [int(item) for item in failed_segment_ids or ()]
    covered = set(reviewed) | set(failed)
    uncovered = [segment_id for segment_id in selection.candidate_segment_ids
                 if segment_id not in covered]
    record: Dict[str, Any] = {
        "status": status,
        "segment_ids": list(selection.candidate_segment_ids),
        "reviewed_segment_ids": reviewed,
        "failed_segment_ids": failed,
    }
    if uncovered:
        listed = ",".join(str(item) for item in uncovered)
        record["reason"] = (
            f"{selection.uncovered_reason or 'budget_exhausted'};uncovered={listed}")
    if error:
        record["error"] = error
    return record


def uncovered_segment_ids(record: Mapping[str, Any]) -> List[int]:
    """Return target segment IDs not covered by reviewed/failed outcomes."""
    covered = set(record.get("reviewed_segment_ids") or []) | set(
        record.get("failed_segment_ids") or [])
    return [int(item) for item in record.get("segment_ids") or []
            if item not in covered]
