"""Structured rubric judging by two independent, different-vendor models.

The evaluator never calls a provider on import or during offline tests.  A
caller supplies a transport callable (the E3 runner does so for live runs);
without one each judge records a structured failure rather than silently
passing.  Judges see only the source, optional context, candidate hypothesis
and rubric criterion text: experiment group / provenance metadata is never
placed in the prompt, and every citation they return must occur verbatim in
the cited text.
"""
from __future__ import annotations

import inspect
import json
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from .contract import FAILURE_ATTRIBUTION_KEYS

#: Default per-judge configuration for E3.  Vendor names must differ; no
#: credentials or endpoints live in source control.
DEFAULT_JUDGE_SPECS: Tuple[Dict[str, str], ...] = (
    {"judge_id": "judge-deepseek", "vendor": "DeepSeek",
     "provider": "DeepSeek", "model": "deepseek-v4-flash"},
    {"judge_id": "judge-openai", "vendor": "OpenAI",
     "provider": "OpenAI", "model": "gpt-5"},
)

_JUDGE_REQUIRED_KEYS = ("vendor", "provider", "model")


class JudgeConfigurationError(ValueError):
    """The two-judge configuration is missing a field or reuses one vendor."""


def validate_judge_specs(specs: Any) -> List[Dict[str, str]]:
    """Validate exactly two judges from distinct vendors; strip credentials."""
    if not isinstance(specs, (list, tuple)):
        raise JudgeConfigurationError("judge specs must be a list of two objects")
    if len(specs) != 2:
        raise JudgeConfigurationError("exactly two model judges are required")
    cleaned: List[Dict[str, str]] = []
    vendors: set[str] = set()
    ids: set[str] = set()
    for index, spec in enumerate(specs):
        if not isinstance(spec, Mapping):
            raise JudgeConfigurationError(f"judge[{index}] must be an object")
        for key in _JUDGE_REQUIRED_KEYS:
            value = spec.get(key)
            if not isinstance(value, str) or not value.strip():
                raise JudgeConfigurationError(
                    f"judge[{index}].{key} must be a non-empty string")
        vendor_key = str(spec["vendor"]).strip().casefold()
        if vendor_key in vendors:
            raise JudgeConfigurationError(
                "the two judges must come from different vendors "
                f"(both are {spec['vendor']!r})")
        vendors.add(vendor_key)
        judge_id = str(spec.get("judge_id") or spec["vendor"]).strip()
        if judge_id in ids:
            raise JudgeConfigurationError(f"duplicate judge_id {judge_id!r}")
        ids.add(judge_id)
        cleaned.append({
            "judge_id": judge_id,
            "vendor": str(spec["vendor"]).strip(),
            "provider": str(spec["provider"]).strip(),
            "model": str(spec["model"]).strip(),
        })
    return cleaned


def build_judge_prompt(item: Mapping[str, Any], hypothesis: str) -> Tuple[str, str]:
    """Build the blind judge prompts; group/provenance fields are omitted."""
    rubric = []
    for criterion in item.get("rubric") or []:
        if not isinstance(criterion, Mapping):
            continue
        rubric.append({
            "criterion_id": str(criterion.get("criterion_id") or ""),
            "description": str(criterion.get("description") or ""),
            "required": bool(criterion.get("required", True)),
        })
    context = item.get("context") if isinstance(item.get("context"), Mapping) else {}
    payload = {
        "source": str(item.get("source") or ""),
        "context": dict(context),
        "hypothesis": str(hypothesis or ""),
        "rubric": rubric,
    }
    system = (
        "You are an independent translation-quality judge. Evaluate the "
        "hypothesis only against the source, optional context and rubric. "
        "Do not infer or mention any experiment group or system identity. "
        "Return one JSON object with keys: verdict ('pass' or 'fail'), "
        "criteria (one entry per rubric criterion: criterion_id, verdict, "
        "quote, quote_source ('target' or 'source'), reason, optional "
        "failure_attribution), and optional failure_attribution. Every "
        "criterion must cite an exact substring from the hypothesis or source "
        "in quote; a verdict without a real citation is invalid. "
        "failure_attribution must be one of: "
        + ", ".join(FAILURE_ATTRIBUTION_KEYS) + ". "
        "Accept any translation that satisfies the rubric; do not require a "
        "single wording."
    )
    return system, json.dumps(payload, ensure_ascii=False, sort_keys=True)


def _validate_attribution(value: Any, path: str, errors: List[str]) -> str:
    if value in (None, ""):
        return ""
    text = str(value)
    if text not in FAILURE_ATTRIBUTION_KEYS:
        errors.append(f"{path}: unknown failure_attribution {text!r}")
        return ""
    return text


def validate_judge_response(raw: Any, item: Mapping[str, Any],
                            hypothesis: str) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    """Parse one judge response and verify JSON shape + exact citations."""
    errors: List[str] = []
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError as exc:
            return None, [f"invalid_json: {exc}"]
    if not isinstance(raw, Mapping):
        return None, ["invalid_response: judge must return a JSON object"]
    verdict = str(raw.get("verdict") or "").strip().lower()
    if verdict not in ("pass", "fail"):
        errors.append("invalid_verdict: expected pass or fail")
    overall_attr = _validate_attribution(raw.get("failure_attribution"),
                                         "failure_attribution", errors)
    criteria_rows = raw.get("criteria")
    if not isinstance(criteria_rows, list) or not criteria_rows:
        errors.append("missing_criteria: criteria must be a non-empty list")
        criteria_rows = []
    expected = {str(row.get("criterion_id")): row
                for row in (item.get("rubric") or [])
                if isinstance(row, Mapping) and row.get("criterion_id")}
    seen: set[str] = set()
    criteria: List[Dict[str, Any]] = []
    source = str(item.get("source") or "")
    target = str(hypothesis or "")
    for index, row in enumerate(criteria_rows):
        path = f"criteria[{index}]"
        if not isinstance(row, Mapping):
            errors.append(f"{path}: must be an object")
            continue
        cid = str(row.get("criterion_id") or "").strip()
        if not cid:
            errors.append(f"{path}: missing criterion_id")
            continue
        if cid in seen:
            errors.append(f"{path}: duplicate criterion_id {cid!r}")
            continue
        seen.add(cid)
        if cid not in expected:
            errors.append(f"{path}: unknown criterion_id {cid!r}")
            continue
        cverdict = str(row.get("verdict") or "").strip().lower()
        if cverdict not in ("pass", "fail"):
            errors.append(f"{path}: invalid verdict {row.get('verdict')!r}")
        side = str(row.get("quote_source") or "target").strip().lower()
        if side not in ("target", "source"):
            errors.append(f"{path}: quote_source must be target or source")
            side = "target"
        quote = row.get("quote")
        if not isinstance(quote, str) or not quote.strip():
            errors.append(f"{path}: cite an exact non-empty quote")
            quote = ""
        elif quote not in (target if side == "target" else source):
            errors.append(
                f"{path}: citation_not_found ({side}): {quote[:80]!r}")
        reason = row.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            errors.append(f"{path}: missing reason")
            reason = ""
        attr = _validate_attribution(row.get("failure_attribution"),
                                     f"{path}.failure_attribution", errors)
        criteria.append({
            "criterion_id": cid,
            "verdict": cverdict,
            "quote": quote,
            "quote_source": side,
            "reason": reason,
            "failure_attribution": attr,
        })
    required_ids = {
        str(row.get("criterion_id")) for row in (item.get("rubric") or [])
        if isinstance(row, Mapping) and row.get("required", True)
        and row.get("criterion_id")
    }
    missing = sorted(required_ids - seen)
    if missing:
        errors.append("missing_required_criteria: " + ", ".join(missing))
    governing_ids = required_ids or {
        str(row.get("criterion_id")) for row in (item.get("rubric") or [])
        if isinstance(row, Mapping) and row.get("criterion_id")
    }
    failed_governing = sorted({
        row["criterion_id"] for row in criteria
        if row["verdict"] == "fail" and row["criterion_id"] in governing_ids
    })
    if verdict == "pass" and failed_governing:
        errors.append(
            "inconsistent_verdict: overall pass contradicts failed required "
            "criteria: " + ", ".join(failed_governing))
    elif verdict == "fail" and not failed_governing:
        errors.append(
            "inconsistent_verdict: overall fail contradicts required criteria "
            "passing (and all criteria when there are no required criteria)")
    score = _optional_score(raw.get("score"), errors)
    if errors:
        return None, errors
    attr = overall_attr
    if not attr:
        for row in criteria:
            if row["verdict"] == "fail" and row.get("failure_attribution"):
                attr = row["failure_attribution"]
                break
    if not attr and verdict == "fail":
        criterion_attr = next(
            (str(row.get("failure_attribution") or "")
             for row in (item.get("rubric") or [])
             if isinstance(row, Mapping)
             and row.get("criterion_id") in {
                 item_row["criterion_id"] for item_row in criteria
                 if item_row["verdict"] == "fail"}
             and row.get("failure_attribution")), "")
        attr = criterion_attr or str(item.get("failure_attribution") or "")
        if not attr:
            attr = "needs_deep_semantic_review"
    return {
        "verdict": verdict,
        "criteria": criteria,
        "failure_attribution": attr,
        "score": score,
    }, []


def _optional_score(value: Any, errors: List[str]) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        errors.append("invalid_score: must be a number between 0 and 1")
        return None
    score = float(value)
    if not 0.0 <= score <= 1.0:
        errors.append("invalid_score: must be between 0 and 1")
        return None
    return score


Transport = Callable[[Mapping[str, str], str, str], Any]


def _call_transport(transport: Transport, spec: Mapping[str, str],
                    system_prompt: str, user_prompt: str, run_index: Any) -> Any:
    """Pass run_index explicitly when the transport accepts it."""
    try:
        params = inspect.signature(transport).parameters
    except (TypeError, ValueError):
        params = {}
    if "run_index" in params or any(
            param.kind == inspect.Parameter.VAR_KEYWORD
            for param in params.values()):
        return transport(spec, system_prompt, user_prompt, run_index=run_index)
    return transport(spec, system_prompt, user_prompt)


def score_judge(spec: Mapping[str, str], item: Mapping[str, Any], hypothesis: str,
                transport: Optional[Transport], *,
                run_index: Any = 0) -> Dict[str, Any]:
    """Call one judge and validate its structured response; never raise."""
    base = {
        "judge_id": spec["judge_id"],
        "vendor": spec["vendor"],
        "provider": spec["provider"],
        "model": spec["model"],
    }
    if transport is None:
        return {**base, "status": "error", "verdict": "",
                "errors": ["judge_transport_unavailable"], "criteria": [],
                "failure_attribution": ""}
    system_prompt, user_prompt = build_judge_prompt(item, hypothesis)
    try:
        raw = _call_transport(transport, spec, system_prompt, user_prompt,
                              run_index)
    except Exception as exc:  # noqa: BLE001 - a failed judge is recorded, not fatal
        return {**base, "status": "error", "verdict": "",
                "errors": [f"judge_call_failed: {type(exc).__name__}: {exc}"],
                "criteria": [], "failure_attribution": ""}
    parsed, errors = validate_judge_response(raw, item, hypothesis)
    if errors or parsed is None:
        return {**base, "status": "error", "verdict": "",
                "errors": errors, "criteria": [],
                "failure_attribution": ""}
    status = "pass" if parsed["verdict"] == "pass" else "fail"
    return {**base, "status": status, "verdict": parsed["verdict"],
            "score": parsed.get("score"),
            "criteria": parsed.get("criteria") or [],
            "failure_attribution": parsed.get("failure_attribution") or "",
            "errors": []}


def score_rubric(item: Mapping[str, Any], hypothesis: str, *,
                 judge_specs: Optional[Sequence[Mapping[str, str]]] = None,
                 transport: Optional[Transport] = None,
                 run_index: Any = 0) -> Dict[str, Any]:
    """Run both different-vendor judges and aggregate conservatively."""
    specs = validate_judge_specs(DEFAULT_JUDGE_SPECS if judge_specs is None
                                 else judge_specs)
    judges = [score_judge(spec, item, hypothesis, transport,
                          run_index=run_index) for spec in specs]
    errors = [judge for judge in judges if judge["status"] == "error"]
    if any(judge["status"] == "error" for judge in judges):
        passed = False
        status = "judge_failed"
    elif all(judge["status"] == "pass" for judge in judges):
        passed = True
        status = "pass"
    elif all(judge["status"] == "fail" for judge in judges):
        passed = False
        status = "fail"
    else:
        passed = False
        status = "disagreement"
    attributions = [
        str(judge.get("failure_attribution") or "") for judge in judges
        if judge["status"] == "fail" and judge.get("failure_attribution")
    ]
    attribution = attributions[0] if attributions else ""
    if not passed and not attribution:
        for judge in judges:
            for criterion in judge.get("criteria") or []:
                if criterion.get("verdict") == "fail" and criterion.get("failure_attribution"):
                    attribution = str(criterion["failure_attribution"])
                    break
            if attribution:
                break
    if not passed and not attribution:
        attribution = str(item.get("failure_attribution") or "")
    return {
        "required": True,
        "ran": True,
        "status": status,
        "passed": bool(passed),
        "judges": judges,
        "judge_errors": [judge["judge_id"] + ": " + "; ".join(judge["errors"])
                         for judge in errors],
        "failure_attribution": attribution,
        "agreement": status in ("pass", "fail"),
    }
