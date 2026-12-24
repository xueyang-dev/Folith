"""Combined capability item scorer: deterministic assertions + rubric judges."""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from .contract import (
    CAPABILITY_KEYS, FAILURE_ATTRIBUTION_KEYS, FAILURE_ATTRIBUTIONS,
    CapabilityItemError,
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
               group: str = "",
               run_index: Any = 0) -> Dict[str, Any]:
    """Score one candidate translation run.

    Deterministic assertions always run.  When ``judge_specs`` or
    ``transport`` is supplied, both independent rubric judges also run; a
    failing or malformed judge is recorded as ``judge_failed`` and never
    becomes a pass.  An empty/missing translation is a separate
    ``missing_translation`` outcome; neither is counted in the pass-rate
    denominator or the four failure-attribution buckets.  If judges are not
    requested the result is explicitly marked ``rubric.ran == False`` /
    ``status == 'deterministic_only_pass'`` for offline evaluation; such a
    result is not a full two-judge pass.
    """
    hypothesis_text = "" if hypothesis is None else str(hypothesis)
    if not hypothesis_text.strip():
        rubric = {
            "required": bool(item.get("rubric") or []), "ran": False,
            "status": "not_run", "passed": None, "judges": [],
            "judge_errors": [], "failure_attribution": "",
            "agreement": False, "skip_reason": "missing_translation",
        }
        return {
            "item_id": str(item.get("id") or ""),
            "capability": str(item.get("capability") or ""),
            "group": str(group or item.get("group") or ""),
            "run_index": run_index,
            "passed": False,
            "status": "missing_translation",
            "failure_attribution": "",
            "deterministic": {
                "passed": False, "status": "not_run",
                "assertions": [], "failed_assertion_ids": [],
            },
            "rubric": rubric,
            "errors": [],
            "missing_translation": True,
        }

    deterministic = score_deterministic(item, hypothesis_text)
    rubric_items = item.get("rubric") or []
    use_judges = judge_specs is not None or transport is not None
    if rubric_items and use_judges:
        rubric = score_rubric(item, hypothesis_text,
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
    if not passed and status not in ("judge_failed", "missing_translation"):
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
        "run_index": run_index,
        "passed": bool(passed),
        "status": status,
        "failure_attribution": attribution,
        "deterministic": deterministic,
        "rubric": rubric,
        "errors": errors,
    }
    return result


def _empty_bucket() -> Dict[str, Any]:
    return {
        "total": 0, "passed": 0, "failed": 0, "pass_rate": 0.0,
        "failure_attributions": {attr: 0 for attr in FAILURE_ATTRIBUTION_KEYS},
    }


def _rate(passed: int, total: int) -> float:
    return round(passed / total, 4) if total else 0.0


def _empty_capability() -> Dict[str, Any]:
    return {
        "total": 0, "passed": 0, "failed": 0, "pass_rate": 0.0,
        "evaluated": 0,
        "two_judge": _empty_bucket(),
        "deterministic_only": _empty_bucket(),
        "judge_failures": 0,
        "missing_translations": 0,
        "failure_attributions": {attr: 0 for attr in FAILURE_ATTRIBUTION_KEYS},
    }


def _is_missing_translation(row: Mapping[str, Any]) -> bool:
    return (str(row.get("status") or "") == "missing_translation"
            or bool(row.get("missing_translation")))


def _is_judge_failed(row: Mapping[str, Any]) -> bool:
    return (str(row.get("status") or "") == "judge_failed"
            or str((row.get("rubric") or {}).get("status") or "") == "judge_failed")


def _is_two_judge(row: Mapping[str, Any]) -> bool:
    return bool((row.get("rubric") or {}).get("ran"))


def _add_bucket_row(bucket: Dict[str, Any], row: Mapping[str, Any]) -> None:
    bucket["total"] += 1
    if row.get("passed"):
        bucket["passed"] += 1
    else:
        bucket["failed"] += 1
        attribution = str(row.get("failure_attribution") or "")
        if attribution in bucket["failure_attributions"]:
            bucket["failure_attributions"][attribution] += 1


def _finish_bucket(bucket: Dict[str, Any]) -> Dict[str, Any]:
    bucket["pass_rate"] = _rate(bucket["passed"], bucket["total"])
    return bucket


def _run_sort_key(value: Any) -> Tuple[int, Any]:
    return (0, value) if isinstance(value, int) and not isinstance(value, bool) else (1, str(value))


def summarize_results(results: Iterable[Mapping[str, Any]]) -> Dict[str, Any]:
    """Aggregate results with separate two-judge and deterministic-only rates.

    ``total`` counts every result row (including missing translations and
    judge failures).  The top-level ``pass_rate`` covers only completed
    two-judge evaluations; deterministic-only rows are summarized separately
    under ``deterministic_only``.  Missing translations and judge failures are
    counted in their own columns and excluded from the pass-rate denominator
    and the four failure-attribution buckets.
    """
    rows = [dict(result) for result in results]
    attribution_counts = {key: 0 for key in FAILURE_ATTRIBUTION_KEYS}
    capabilities: Dict[str, Dict[str, Any]] = {
        key: _empty_capability() for key in CAPABILITY_KEYS
    }
    two_judge = _empty_bucket()
    deterministic_only = _empty_bucket()
    missing_count = 0
    judge_failure_count = 0

    for row in rows:
        capability = str(row.get("capability") or "")
        if capability not in capabilities:
            capabilities[capability] = _empty_capability()
        bucket = capabilities[capability]
        bucket["total"] += 1
        if _is_missing_translation(row):
            missing_count += 1
            bucket["missing_translations"] += 1
            continue
        if _is_judge_failed(row):
            judge_failure_count += 1
            bucket["judge_failures"] += 1
            continue
        two_judge_row = _is_two_judge(row)
        target = two_judge if two_judge_row else deterministic_only
        _add_bucket_row(target, row)
        _add_bucket_row(bucket["two_judge" if two_judge_row else "deterministic_only"],
                        row)
        if not row.get("passed"):
            attribution = str(row.get("failure_attribution") or "")
            if attribution in attribution_counts:
                attribution_counts[attribution] += 1
                bucket["failure_attributions"][attribution] += 1

    _finish_bucket(two_judge)
    _finish_bucket(deterministic_only)
    for bucket in capabilities.values():
        _finish_bucket(bucket["two_judge"])
        _finish_bucket(bucket["deterministic_only"])
        bucket["passed"] = bucket["two_judge"]["passed"]
        bucket["failed"] = bucket["two_judge"]["failed"]
        bucket["evaluated"] = bucket["two_judge"]["total"]
        bucket["pass_rate"] = bucket["two_judge"]["pass_rate"]

    by_item: Dict[str, List[Mapping[str, Any]]] = {}
    for row in rows:
        item_id = str(row.get("item_id") or "")
        by_item.setdefault(item_id, []).append(row)
    item_consistency: Dict[str, Dict[str, Any]] = {}
    for item_id, item_rows in by_item.items():
        ordered = sorted(item_rows, key=lambda r: _run_sort_key(r.get("run_index", 0)))
        passed_runs = sum(1 for row in ordered if row.get("passed"))
        failed_runs = len(ordered) - passed_runs
        verdicts = [bool(row.get("passed")) for row in ordered]
        consistent = len(set(verdicts)) <= 1
        item_consistency[item_id] = {
            "run_count": len(ordered),
            "complete": len(ordered) == 3,
            "passed_runs": passed_runs,
            "failed_runs": failed_runs,
            "consistent": consistent,
            "runs": [{
                "run_index": row.get("run_index", 0),
                "passed": bool(row.get("passed")),
                "status": str(row.get("status") or ""),
                "failure_attribution": str(row.get("failure_attribution") or ""),
            } for row in ordered],
        }
    inconsistent_items = [
        item_id for item_id, entry in item_consistency.items()
        if not entry["consistent"]
    ]

    total = len(rows)
    summary: Dict[str, Any] = {
        "total": total,
        "passed": two_judge["passed"],
        "failed": two_judge["failed"],
        "pass_rate": two_judge["pass_rate"],
        "evaluated": two_judge["total"],
        "two_judge": dict(two_judge),
        "judged": dict(two_judge),
        "deterministic_only": dict(deterministic_only),
        "deterministic_only_pass_rate": deterministic_only["pass_rate"],
        "judge_failures": judge_failure_count,
        "missing_translations": missing_count,
        "excluded_from_pass_rate": judge_failure_count + missing_count,
        "capabilities": capabilities,
        "failure_attributions": attribution_counts,
        "failure_attribution_labels": dict(FAILURE_ATTRIBUTIONS),
        "item_consistency": item_consistency,
        "per_item": item_consistency,
        "items": item_consistency,
        "inconsistent_items": inconsistent_items,
    }
    return summary


def _run_index_from_mapping(row: Mapping[str, Any]) -> Any:
    for key in ("run_index", "run", "run_id", "run_number", "repeat", "attempt"):
        if key in row and row[key] not in (None, ""):
            value = row[key]
            if isinstance(value, bool):
                raise CapabilityItemError(
                    "run_index must be a non-negative number or non-empty string")
            return value
    return 0


def _normalise_runs(entry: Any, item_id: str) -> List[Dict[str, Any]]:
    if entry is None:
        return []
    raw: List[Any]
    default_group = ""
    if isinstance(entry, str):
        raw = [entry]
    elif isinstance(entry, Mapping):
        if "runs" in entry and isinstance(entry["runs"], list):
            raw = list(entry["runs"])
            default_group = str(entry.get("group") or "")
        else:
            raw = [entry]
    elif isinstance(entry, (list, tuple)):
        raw = list(entry)
    else:
        raise CapabilityItemError(
            f"hypothesis entry for item {item_id!r} must be an object, string, or list")
    runs: List[Dict[str, Any]] = []
    for position, item in enumerate(raw):
        if isinstance(item, str):
            candidate: Mapping[str, Any] = {"hypothesis": item}
        elif isinstance(item, Mapping):
            candidate = item
        else:
            raise CapabilityItemError(
                f"hypothesis run {position} for item {item_id!r} must be an object or string")
        hypothesis = candidate.get("hypothesis")
        if hypothesis is None:
            hypothesis = ""
        if not isinstance(hypothesis, str):
            raise CapabilityItemError(
                f"hypothesis for item {item_id!r} must be a string")
        runs.append({
            "hypothesis": hypothesis,
            "run_index": _run_index_from_mapping(candidate),
            "group": str(candidate.get("group") or default_group or ""),
        })
    seen: set[str] = set()
    for run in runs:
        key = str(run["run_index"])
        if key in seen:
            raise CapabilityItemError(
                f"duplicate hypothesis for item {item_id!r} run {run['run_index']!r}")
        seen.add(key)
    runs.sort(key=lambda run: _run_sort_key(run["run_index"]))
    return runs


def _hypotheses_lookup(hypotheses: Any) -> Mapping[str, Any]:
    if isinstance(hypotheses, Mapping):
        return hypotheses
    if isinstance(hypotheses, (list, tuple)):
        grouped: Dict[str, List[Any]] = {}
        for position, row in enumerate(hypotheses):
            if not isinstance(row, Mapping):
                raise CapabilityItemError(
                    f"hypothesis row {position} must be an object")
            item_id = str(row.get("item_id") or "").strip()
            if not item_id:
                raise CapabilityItemError(
                    f"hypothesis row {position} is missing item_id")
            grouped.setdefault(item_id, []).append(row)
        return {
            item_id: entries[0] if len(entries) == 1 else entries
            for item_id, entries in grouped.items()
        }
    return {}


def score_items(items: Sequence[Mapping[str, Any]],
                hypotheses: Mapping[str, Any], *,
                judge_specs: Optional[Sequence[Mapping[str, str]]] = None,
                transport: Any = None) -> Dict[str, Any]:
    """Score every item/run and return per-run rows plus the summary."""
    rows: List[Dict[str, Any]] = []
    lookup = _hypotheses_lookup(hypotheses)
    for item in items:
        item_id = str(item.get("id") or "")
        entry = lookup.get(item_id)
        runs = _normalise_runs(entry, item_id)
        if not runs:
            runs = [{"hypothesis": "", "run_index": 0, "group": ""}]
        for run in runs:
            rows.append(score_item(
                item, str(run.get("hypothesis") or ""),
                judge_specs=judge_specs, transport=transport,
                group=str(run.get("group") or ""),
                run_index=run.get("run_index", 0)))
    return {"results": rows, "summary": summarize_results(rows)}
