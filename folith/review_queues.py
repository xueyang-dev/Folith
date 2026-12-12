"""Three review queues: must review, spot check, low risk (#474).

The existing review gate already answers "does this batch need independent
review?" with deterministic signals.  This module turns the same signals into a
segment-level routing decision for the review page, without changing the gate or
that decision:

``must_review``
    Review coverage is missing/stale/failed, or the segment carries a blocking /
    actionable finding, an entity conflict, a source-quality flag, a TM context
    conflict, malformed output, or a translation failure.
``spot_check``
    A current review has only soft signals (informational finding, human edit,
    low confidence), or the segment is a deterministic 10% sample of otherwise
    clean current reviews.
``low_risk``
    The gate explicitly skipped the segment as low risk, or the current review is
    clean and not sampled.

``auto_confirm_low_risk`` defaults to **off** and stays disabled until the Bench
records a miss rate at or below :data:`AUTO_CONFIRM_MAX_MISS_RATE` on at least
:data:`AUTO_CONFIRM_MIN_SAMPLE` low-risk segments.  This PR ships the switch and
the guard; it does not turn the feature on.
"""
from __future__ import annotations

from typing import Any, Dict, Mapping, Optional

MUST_REVIEW = "must_review"
SPOT_CHECK = "spot_check"
LOW_RISK = "low_risk"
QUEUE_ORDER = (MUST_REVIEW, SPOT_CHECK, LOW_RISK)
QUEUE_RANK = {MUST_REVIEW: 0, SPOT_CHECK: 1, LOW_RISK: 2}

AUTO_CONFIRM_KEY = "auto_confirm_low_risk"
BENCH_KEY = "review_bench"
AUTO_CONFIRM_MAX_MISS_RATE = 0.01
AUTO_CONFIRM_MIN_SAMPLE = 200
SPOT_SAMPLE_EVERY = 10

#: Machine tokens returned in ``reasons``.  The Qt page localizes the queue
#: labels; these tokens stay stable for audit, tests and the manifest.
REASON_LABELS = {
    "review_missing": "尚未独立审校",
    "review_stale": "译文已变化，审校已过期",
    "review_failed": "上次独立审校失败",
    "blocking_findings": "有阻断级发现项",
    "actionable_findings": "有建议级发现项",
    "entity_conflict": "译名不一致",
    "source_quality_flag": "原文质量门禁标记",
    "context_conflict": "翻译记忆上下文冲突",
    "malformed_output": "译文为空或结构异常",
    "protocol_failure": "翻译批次失败",
    "informational_finding": "有仅供参照的发现项",
    "human_edited": "人工改过译文",
    "low_confidence": "生成置信度偏低",
    "spot_sample": "按固定比例抽查",
    "review_current": "当前审校完整",
    "review_not_required": "任务未要求独立审校",
    "clean_deterministic": "无确定性风险信号",
    "already_reviewed_tm": "复用已审校翻译记忆",
}


def _rate(value) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number < 0 or number > 1:
        return None
    return number


def auto_confirm_guard(state: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
    """Whether the low-risk auto-confirm switch may be turned on.

    The switch itself (``state["auto_confirm_low_risk"]``) defaults to false.
    ``proven`` only becomes true when the Bench evidence records both a large
    enough sample and a low enough miss rate; a missing or malformed evidence
    object fails closed.
    """
    state = state or {}
    bench = state.get(BENCH_KEY)
    evidence = bench.get("low_risk") if isinstance(bench, Mapping) else None
    evidence = evidence if isinstance(evidence, Mapping) else {}
    miss_rate = _rate(evidence.get("miss_rate"))
    try:
        sample = int(evidence.get("sample_size")
                     or evidence.get("samples") or evidence.get("n") or 0)
    except (TypeError, ValueError):
        sample = 0
    proven = (
        miss_rate is not None
        and miss_rate <= AUTO_CONFIRM_MAX_MISS_RATE
        and sample >= AUTO_CONFIRM_MIN_SAMPLE
    )
    requested = state.get(AUTO_CONFIRM_KEY) is True
    if miss_rate is None:
        reason = "bench_missing"
    elif sample < AUTO_CONFIRM_MIN_SAMPLE:
        reason = "sample_too_small"
    elif miss_rate > AUTO_CONFIRM_MAX_MISS_RATE:
        reason = "miss_rate_too_high"
    elif not requested:
        reason = "default_off"
    else:
        reason = "enabled"
    return {
        "requested": requested,
        "proven": bool(proven),
        "enabled": bool(requested and proven),
        "miss_rate": miss_rate,
        "sample_size": sample,
        "threshold": AUTO_CONFIRM_MAX_MISS_RATE,
        "min_sample": AUTO_CONFIRM_MIN_SAMPLE,
        "reason": reason,
    }


def set_enabled(job_id: str, enabled: bool) -> Dict[str, Any]:
    """Persist the switch; enabling is refused until the Bench proves the rate."""
    import core as _c

    def apply(state):
        if enabled and not auto_confirm_guard(
                {**state, AUTO_CONFIRM_KEY: True})["proven"]:
            raise ValueError(
                "低风险自动确认尚未获得 Bench 证据：漏检率需不超过 1%，"
                "且样本不少于 200 段。")
        state[AUTO_CONFIRM_KEY] = bool(enabled)
        return {"enabled": bool(enabled)}

    return _c.mutate_job_state(job_id, apply)


def _indexes(value) -> list[int]:
    if isinstance(value, int) and not isinstance(value, bool):
        return [value]
    return [int(item) for item in value or ()
            if isinstance(item, int) and not isinstance(item, bool)]


def _findings_by_segment(state: Mapping[str, Any]) -> Dict[str, set[int]]:
    from . import delivery

    buckets: Dict[str, set[int]] = {
        "blocking": set(), "actionable": set(), "informational": set(),
        "entity": set(),
    }
    try:
        findings = delivery.review_queue_findings(dict(state))
    except Exception:  # noqa: BLE001 - projection must never break the page
        findings = [item for item in state.get("findings") or []
                    if isinstance(item, Mapping) and not item.get("resolved")]
    for finding in findings:
        if not isinstance(finding, Mapping):
            continue
        indexes = set(_indexes(finding.get("segment_indexes")))
        indexes.update(_indexes(finding.get("segment_index")))
        if finding.get("type") == "entity_conflict":
            buckets["entity"].update(indexes)
        severity = str(finding.get("severity") or "")
        if severity in ("blocking", "actionable", "informational"):
            buckets[severity].update(indexes)
    return buckets


def _source_quality_flags(state: Mapping[str, Any]) -> set[int]:
    flags = (state.get("source_quality_gate") or {}).get("flags") or []
    return {
        int(flag["segment_index"]) for flag in flags
        if isinstance(flag, Mapping)
        and isinstance(flag.get("segment_index"), int)
        and not isinstance(flag.get("segment_index"), bool)
        and not flag.get("confirmed") and not flag.get("resolved")
    }


def _failed_segments(state: Mapping[str, Any]) -> set[int]:
    indexes = set()
    for failure in state.get("translation_failures") or []:
        if not isinstance(failure, Mapping) or failure.get("recovered"):
            continue
        offset = failure.get("offset")
        count = failure.get("segment_count")
        if isinstance(offset, int) and not isinstance(offset, bool) \
                and isinstance(count, int) and not isinstance(count, bool) \
                and count > 0:
            indexes.update(range(offset, offset + count))
    return indexes


def classify(state: Mapping[str, Any],
             readiness: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """Return one routing row per reviewable segment.
    """
    from . import translation_evidence

    state = state or {}
    readiness = (readiness if readiness is not None
                 else translation_evidence.translation_review_readiness(state))
    pairs = state.get("pairs") or []
    current = set(_indexes(readiness.get("current_segment_ids")))
    skipped = set(_indexes(readiness.get("skipped_segment_ids")))
    missing = set(_indexes(readiness.get("missing_segment_ids")))
    stale = set(_indexes(readiness.get("stale_segment_ids")))
    failed = set(_indexes(readiness.get("failed_segment_ids")))
    skipped_reasons = readiness.get("skipped_segment_reasons") or {}
    expected = set(_indexes(readiness.get("expected_segment_ids")))
    if not expected:
        expected = {index for index, pair in enumerate(pairs)
                    if isinstance(pair, Mapping) and not pair.get("excluded")
                    and str(pair.get("target") or "").strip()}
    findings = _findings_by_segment(state)
    source_flags = _source_quality_flags(state)
    failed_segments = _failed_segments(state)
    expected.update(findings["blocking"])
    expected.update(findings["actionable"])
    expected.update(findings["entity"])
    expected.update(source_flags)
    expected.update(failed_segments)
    expected = {index for index in expected if 0 <= index < len(pairs)}

    segments: Dict[str, Dict[str, Any]] = {}
    for index in sorted(expected):
        pair = pairs[index] if isinstance(pairs[index], Mapping) else {}
        reasons: list[str] = []
        if index in failed:
            reasons.append("review_failed")
        if index in stale:
            reasons.append("review_stale")
        if index in missing:
            reasons.append("review_missing")
        if index in findings["entity"]:
            reasons.append("entity_conflict")
        if index in findings["blocking"]:
            reasons.append("blocking_findings")
        if index in findings["actionable"]:
            reasons.append("actionable_findings")
        if index in source_flags:
            reasons.append("source_quality_flag")
        if pair.get("tm_context_conflict"):
            reasons.append("context_conflict")
        if not str(pair.get("target") or "").strip():
            reasons.append("malformed_output")
        if index in failed_segments:
            reasons.append("protocol_failure")
        queue = MUST_REVIEW if reasons else ""
        if not queue:
            if index in findings["informational"]:
                reasons.append("informational_finding")
            if pair.get("human_edited"):
                reasons.append("human_edited")
            try:
                confidence = float(pair.get("confidence"))
            except (TypeError, ValueError):
                confidence = None
            if confidence is not None and confidence < 0.6:
                reasons.append("low_confidence")
            if index in current and not reasons and index % SPOT_SAMPLE_EVERY == 0:
                reasons.append("spot_sample")
            queue = SPOT_CHECK if reasons else ""
        if not queue:
            if index in skipped:
                reasons.append(str(skipped_reasons.get(str(index))
                                    or "clean_deterministic"))
            elif index in current:
                reasons.append("review_current")
            elif not readiness.get("required"):
                reasons.append("review_not_required")
            queue = LOW_RISK
        segments[str(index)] = {
            "segment_index": index,
            "queue": queue,
            "reasons": reasons,
            "reviewed": index in current,
            "skipped": index in skipped,
        }

    guard = auto_confirm_guard(state)
    auto_confirmed = [
        {"segment_index": row["segment_index"],
         "reasons": list(row["reasons"])}
        for row in segments.values()
        if guard["enabled"] and row["queue"] == LOW_RISK
    ]
    counts = {queue: sum(row["queue"] == queue for row in segments.values())
              for queue in QUEUE_ORDER}
    counts["all"] = len(segments)
    return {
        "counts": counts,
        "segments": segments,
        "auto_confirm": guard,
        "auto_confirmed_segments": auto_confirmed,
    }


def summary(state: Mapping[str, Any],
            readiness: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """The review workbench / delivery manifest view of the three queues."""
    result = classify(state, readiness)
    by_segment = {int(key): row for key, row in result["segments"].items()}
    result["by_segment"] = by_segment
    return result


def attach(view: Dict[str, Any], state: Mapping[str, Any],
           readiness: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """Add the three-queue projection to an already-built review view.

    Kept outside ``review_workbench_view`` so the QA-triage golden projection
    (which pins the switch-off shape) stays unchanged; the Qt adapter calls this
    for the review page.
    """
    routes = summary(state, readiness)
    for row in [*(view.get("queue_items") or []),
                *(view.get("auto_handled_items") or [])]:
        row["review_queue"] = queue_for_item(row, routes["by_segment"])
    view["review_queues"] = {
        "counts": dict(routes["counts"]),
        "auto_confirm": dict(routes["auto_confirm"]),
        "auto_confirmed_segments": list(routes["auto_confirmed_segments"]),
        "spot_sample_every": SPOT_SAMPLE_EVERY,
    }
    return view


def queue_for_item(item: Mapping[str, Any],
                   by_segment: Mapping[int, Mapping[str, Any]]) -> str:
    """Worst queue among the segments an item points at."""
    indexes = _indexes(item.get("segment_indexes"))
    indexes.extend(_indexes(item.get("segment_index")))
    queues = [str(by_segment[index].get("queue") or "")
              for index in indexes if index in by_segment]
    queues = [queue for queue in queues if queue]
    if not queues:
        return ""
    return min(queues, key=lambda queue: QUEUE_RANK.get(queue, 9))
