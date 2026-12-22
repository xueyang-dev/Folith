"""Combined capability item scorer: deterministic assertions + rubric judges."""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

from .contract import (
    CAPABILITY_KEYS, FAILURE_ATTRIBUTION_KEYS, FAILURE_ATTRIBUTIONS,
)
from .deterministic import score_deterministic
from .judges import score_rubric


def _attribution_from_deterministic(item: Mapping[str, Any],
                                    deterministic: Mapping[str, Any]) -> str:
    failed = set(deterministic.get("failed_assertion_ids") or [])
    for assertion in item.get("deterministic") or []:
        if not isinstance(assertion, Mapping):
            continue
        assertion_id = str(assertion.get("id") or "")
        if not assertion_id:
            continue
        if assertion_id in failed and assertion.get("failure_attribution"):
            return str(assertion["failure_attribution"])
    if failed:
        for index, assertion in enumerate(item.get("deterministic") or []):
            if not isinstance(assertion, Mapping):
                continue
            fallback_id = f"assertion_{index}"
            if fallback_id in failed and assertion.get("failure_attribution"):
                return str(assertion["failure_attribution"])
    return str(item.get("failure_attribution") or "")


def score_item(item: Mapping[str, Any], hypothesis: str, *,
               judge_specs: Optional[Sequence[Mapping[str, str]]] = None,
               transport: Any = None,
               group: str = "") -> Dict[str, Any]:
    """Score one candidate translation.

    Deterministic assertions always run.  When ``judge_specs`` or
    ``transport`` is supplied, both independent rubric judges also run; a
    failing or malformed judge is recorded as ``judge_failed`` and never
    becomes a pass.  If neither is supplied the result is explicitly marked
    ``rubric.ran == False`` / ``status == 'deterministic_only'`` for offline
    evaluation; such a result is not a full two-judge pass.
    """
    deterministic = score_deterministic(item, hypothesis)
    rubric_items = item.get("rubric") or []
    use_judges = judge_specs is not None or transport is not None
    if rubric_items and use_judges:
        rubric = score_rubric(item, hypothesis,
                              judge_specs=judge_specs, transport=transport)
    else:
        rubric = {
            "required": bool(rubric_items), "ran": False,
            "status": "not_run", "passed": None, "judges": [],
            "judge_errors": [], "failure_attribution": "",
            "agreement": False,
        }
    errors: List[str] = []
    if rubric["ran"]:
        if rubric["status"] == "judge_failed":
            passed = False
            status = "judge_failed"
            errors.extend(rubric.get("judge_errors") or [])
        elif not deterministic["passed"]:
            passed = False
            status = "fail"
        elif not rubric["passed"]:
            passed = False
            status = "fail"
        else:
            passed = True
            status = "pass"
    else:
        passed = bool(deterministic["passed"])
        status = ("deterministic_only_pass" if passed else "fail")
    attribution = ""
    if not passed:
        if not deterministic["passed"]:
            attribution = _attribution_from_deterministic(item, deterministic)
        if not attribution and rubric["ran"]:
            attribution = str(rubric.get("failure_attribution") or "")
        if not attribution:
            attribution = str(item.get("failure_attribution") or "")
        if not attribution:
            attribution = FAILURE_ATTRIBUTION_KEYS[-1]
    result: Dict[str, Any] = {
        "item_id": str(item.get("id") or ""),
        "capability": str(item.get("capability") or ""),
        "group": str(group or item.get("group") or ""),
        "passed": bool(passed),
        "status": status,
        "failure_attribution": attribution,
        "deterministic": deterministic,
        "rubric": rubric,
        "errors": errors,
    }
    return result


def summarize_results(results: Iterable[Mapping[str, Any]]) -> Dict[str, Any]:
    """Aggregate pass rates by capability and failure attribution (4 buckets)."""
    rows = [dict(result) for result in results]
    attribution_counts = {key: 0 for key in FAILURE_ATTRIBUTION_KEYS}
    capabilities = {
        key: {"total": 0, "passed": 0, "failed": 0, "pass_rate": 0.0,
              "failure_attributions": {attr: 0 for attr in FAILURE_ATTRIBUTION_KEYS}}
        for key in CAPABILITY_KEYS
    }
    for row in rows:
        capability = str(row.get("capability") or "")
        if capability not in capabilities:
            capabilities[capability] = {
                "total": 0, "passed": 0, "failed": 0, "pass_rate": 0.0,
                "failure_attributions": {attr: 0 for attr in FAILURE_ATTRIBUTION_KEYS},
            }
        bucket = capabilities[capability]
        bucket["total"] += 1
        if row.get("passed"):
            bucket["passed"] += 1
        else:
            bucket["failed"] += 1
            attribution = str(row.get("failure_attribution") or "")
            if attribution in attribution_counts:
                attribution_counts[attribution] += 1
                bucket["failure_attributions"][attribution] += 1
    for bucket in capabilities.values():
        total = bucket["total"]
        bucket["pass_rate"] = round(bucket["passed"] / total, 4) if total else 0.0
    total = len(rows)
    passed = sum(1 for row in rows if row.get("passed"))
    return {
        "total": total,
        "passed": passed,
        "failed": total - passed,
        "pass_rate": round(passed / total, 4) if total else 0.0,
        "judge_failures": sum(
            1 for row in rows
            if (row.get("rubric") or {}).get("status") == "judge_failed"),
        "capabilities": capabilities,
        "failure_attributions": attribution_counts,
        "failure_attribution_labels": dict(FAILURE_ATTRIBUTIONS),
    }


def score_items(items: Sequence[Mapping[str, Any]],
                hypotheses: Mapping[str, Any], *,
                judge_specs: Optional[Sequence[Mapping[str, str]]] = None,
                transport: Any = None) -> Dict[str, Any]:
    """Score every item and return both per-item rows and the summary."""
    rows: List[Dict[str, Any]] = []
    for item in items:
        item_id = str(item.get("id") or "")
        entry = hypotheses.get(item_id)
        if isinstance(entry, Mapping):
            hypothesis = str(entry.get("hypothesis") or "")
            group = str(entry.get("group") or "")
        else:
            hypothesis = str(entry or "")
            group = ""
        rows.append(score_item(item, hypothesis, judge_specs=judge_specs,
                               transport=transport, group=group))
    return {"results": rows, "summary": summarize_results(rows)}
