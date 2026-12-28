"""Three review queues: must review, spot check, low risk (#474).

Risk has one authority: #471's :func:`folith.segment_risk.segment_is_low_risk`
(R4-10 export).  A segment that is flagged by that score is *must review*; only
an unflagged, unprotected segment can enter the spot-check / low-risk queues.
Review coverage (missing/stale/failed) and malformed/protocol-failure rows stay
must-review as well; they are coverage facts, not a second risk score.

Spot checking is a reproducible sample of **every** segment that lands in the
low-risk queue (including gate-skipped low-risk batches and tasks where review
is not required): ``ceil(10% of n)``, at least one when ``n > 0``, seeded from
``job id + rule version``.  Must-review segments (risk-flagged, uncovered,
malformed, failed, excluded) never enter the sample pool.  The sample set is
sorted by a stable segment key before drawing, so the same task and rule
version reproduce the same sample.
"""
from __future__ import annotations

import hashlib
from math import ceil
from random import Random
from typing import Any, Dict, Mapping, Optional, Sequence

from . import segment_risk

MUST_REVIEW = "must_review"
SPOT_CHECK = "spot_check"
LOW_RISK = "low_risk"
QUEUE_ORDER = (MUST_REVIEW, SPOT_CHECK, LOW_RISK)
QUEUE_RANK = {MUST_REVIEW: 0, SPOT_CHECK: 1, LOW_RISK: 2}

#: Monitor ruling for PR #926 round 1 (Z-5 B1): 10% of the current queue, at
#: least one segment when the pool is non-empty.  The seed binds this sampling
#: rule to the job so two runs of the same task reproduce the same sample.
RULE_VERSION = "review-queues-v2"
SPOT_SAMPLE_RATE = 0.10

#: Machine tokens returned in ``reasons``.  The Qt page localizes the queue
#: labels; these tokens stay stable for audit, tests and the manifest.
REASON_LABELS = {
    "review_missing": "尚未独立审校",
    "review_stale": "译文已变化，审校已过期",
    "review_failed": "上次独立审校失败",
    "malformed_output": "译文为空或结构异常",
    "protocol_failure": "翻译批次失败",
    "spot_sample": "按固定比例抽查",
    "review_current": "当前审校完整",
    "review_not_required": "任务未要求独立审校",
    "segment_risk": "段级风险分标记",
    "human_edited": "人工改过译文",
    "readonly": "只读段",
    "locked": "锁定段",
}


def _indexes(value) -> list[int]:
    if isinstance(value, int) and not isinstance(value, bool):
        return [value]
    return [int(item) for item in value or ()
            if isinstance(item, int) and not isinstance(item, bool)]


def _as_index(value) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _index_by_segment_id(pairs) -> dict[int, int]:
    """Map persisted segment ids to the canonical pair index."""
    result: dict[int, int] = {}
    for index, pair in enumerate(pairs or ()):
        if not isinstance(pair, Mapping):
            continue
        segment_id = _as_index(pair.get("segment_id"))
        if segment_id is not None:
            result.setdefault(segment_id, index)
    return result


def _canonical_indexes(finding: Mapping[str, Any], pairs,
                       by_segment_id: Mapping[int, int]) -> list[int]:
    """Resolve one finding to canonical pair indexes (#471/#474).

    Mirrors ``segment_risk._finding_key`` exactly: both explicit multi-segment
    lists (``segment_indexes`` and ``affected_segment_ids``) are index keys;
    only the scalar ``segment_id`` field is mapped through ``by_segment_id``.
    """
    keys: list[int] = []

    def add(value) -> None:
        number = _as_index(value)
        if number is not None and number not in keys:
            keys.append(number)

    for field in ("segment_indexes", "affected_segment_ids"):
        for value in finding.get(field) or ():
            add(value)
    if keys:
        return keys
    add(finding.get("segment_index"))
    if keys:
        return keys
    mapped = by_segment_id.get(_as_index(finding.get("segment_id")))
    if mapped is not None:
        add(mapped)
        return keys
    number = _as_index(finding.get("segment_id"))
    if number is not None and 0 <= number < len(pairs or ()):
        pair = pairs[number]
        # #924 treats a missing pair.segment_id as its index; mirror that
        # legacy default so a segment-id-only finding is not lost.
        if isinstance(pair, Mapping) and _as_index(pair.get("segment_id")) is None:
            add(number)
    return keys


def _risk_findings(state: Mapping[str, Any], pairs) -> list[Mapping[str, Any]]:
    """Active findings for the one risk score, canonicalized by pair index.

    Resolved/dismissed findings are not obligations.  Every located finding is
    copied with a canonical ``segment_indexes`` list so the risk authority and
    the queue projection agree on the same segment (R7-5 B1).
    """
    by_segment_id = _index_by_segment_id(pairs)
    findings: list[Mapping[str, Any]] = []
    for item in state.get("findings") or []:
        if not isinstance(item, Mapping) or not segment_risk._is_active(item):
            continue
        canonical = _canonical_indexes(item, pairs, by_segment_id)
        if not canonical:
            findings.append(item)
            continue
        finding = dict(item)
        finding.pop("affected_segment_ids", None)
        finding["segment_indexes"] = canonical
        findings.append(finding)
    for flag in (state.get("source_quality_gate") or {}).get("flags") or []:
        if not isinstance(flag, Mapping) or flag.get("confirmed") \
                or flag.get("resolved"):
            continue
        index = flag.get("segment_index")
        if isinstance(index, int) and not isinstance(index, bool):
            findings.append({"type": "source_quality_gate",
                             "severity": "actionable", "segment_index": index,
                             "segment_indexes": [index],
                             "reason": str(flag.get("text") or "")})
    return findings


def _glossary(state: Mapping[str, Any]) -> list[Any]:
    frozen = state.get("glossary_frozen") or {}
    entries = frozen.get("entries") if isinstance(frozen, Mapping) else None
    return list(entries or state.get("glossary") or [])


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


def _stable_key(pair: Mapping[str, Any], index: int) -> tuple:
    uid = str(pair.get("segment_uid") or pair.get("segment_id") or "").strip()
    if uid:
        return (uid, index)
    return (f"{pair.get('source') or ''}\x00{pair.get('target') or ''}", index)


def _sample_indexes(pairs: Mapping[int, Mapping[str, Any]], candidates,
                    job_id: str, *, spot_rate: float = SPOT_SAMPLE_RATE) -> set[int]:
    ordered = sorted(candidates, key=lambda index: _stable_key(pairs[index], index))
    total = len(ordered)
    if not total:
        return set()
    rate = max(0.0, min(1.0, float(spot_rate)))
    if rate <= 0:
        return set()
    count = max(1, ceil(total * rate))
    seed = hashlib.sha256(f"{job_id}|{RULE_VERSION}".encode("utf-8")).digest()
    rng = Random(int.from_bytes(seed[:8], "big"))
    return set(rng.sample(ordered, count))


def classify(state: Mapping[str, Any],
             readiness: Optional[Mapping[str, Any]] = None,
             *, job_id: str = "", risk_report: Any = None,
             threshold: Optional[float] = None,
             spot_rate: Optional[float] = None) -> Dict[str, Any]:
    """Return one routing row per reviewable segment.

    ``threshold`` / ``spot_rate`` override the production constants only for
    calibration and read-only measurement (#475); omitting them keeps the
    shipped #471/#474 behaviour byte-for-byte.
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
    failed_segments = _failed_segments(state)
    findings = _risk_findings(state, pairs)
    # Risk findings (including source-quality flags) are review obligations even
    # when readiness excluded the segment (e.g. a source-quality blocked row).
    # _risk_findings canonicalizes segment_id/affected_segment_ids to pair
    # indexes, so the all-queue invariant is "every displayed segment appears
    # exactly once" and a located risk segment cannot fall out (R7-5 B1).
    for finding in findings:
        if not isinstance(finding, Mapping):
            continue
        expected.update(_indexes(finding.get("segment_indexes")))
    expected.update(failed_segments)
    # A source paragraph with no target is always a must-review item, even
    # when review is not required or an old task has no persisted finding.
    if state.get("p2_done"):
        expected.update(
            index for index, pair in enumerate(pairs)
            if isinstance(pair, Mapping) and not pair.get("excluded")
            and str(pair.get("source") or "").strip()
            and not str(pair.get("target") or "").strip())
    if readiness.get("required"):
        expected.update(index for index, pair in enumerate(pairs)
                        if isinstance(pair, Mapping) and not pair.get("excluded")
                        and not str(pair.get("target") or "").strip())
    expected = {index for index in expected if 0 <= index < len(pairs)}
    glossary = _glossary(state)
    difficulty = state.get("editorial_difficulty")
    term_index = None
    if glossary:
        from .editorial_polish import TermHitsIndex
        term_index = TermHitsIndex(glossary)
    seed_job = str(job_id or state.get("job_id") or state.get("filename") or "")
    risk_threshold = (segment_risk.RISK_THRESHOLD if threshold is None
                      else float(threshold))
    effective_spot_rate = (SPOT_SAMPLE_RATE if spot_rate is None
                           else max(0.0, min(1.0, float(spot_rate))))
    keyed = segment_risk._findings_by_key(findings)
    signature = segment_risk.risk_input_signature(
        pairs, findings, glossary, difficulty=difficulty,
        threshold=risk_threshold)
    precomputed = None
    if (risk_report is not None and signature
            and getattr(risk_report, "input_signature", "") == signature
            and len(getattr(risk_report, "all_risks", ())) == len(pairs)):
        precomputed = {item.index: item for item in risk_report.all_risks}

    segments: Dict[str, Dict[str, Any]] = {}
    sample_pool: Dict[int, Mapping[str, Any]] = {}
    for index in sorted(expected):
        pair = pairs[index] if isinstance(pairs[index], Mapping) else {}
        explicit = difficulty
        if isinstance(difficulty, Mapping):
            explicit = difficulty.get(index)
        elif isinstance(difficulty, Sequence) and not isinstance(
                difficulty, (str, bytes)):
            explicit = difficulty[index] if index < len(difficulty) else None
        reasons: list[str] = []
        if index in failed:
            reasons.append("review_failed")
        if index in stale:
            reasons.append("review_stale")
        if index in missing or (index in skipped and state.get("review_mode") == "always"):
            reasons.append("review_missing")
        if not str(pair.get("target") or "").strip():
            reasons.append("malformed_output")
        if index in failed_segments:
            reasons.append("protocol_failure")
        risk = precomputed.get(index) if precomputed is not None else None
        if risk is None:
            own = list(keyed["index"].get(index, ()))
            segment_id = pair.get("segment_id", index)
            sid = segment_risk._as_index(segment_id)
            if sid is not None:
                for finding in keyed["segment_id"].get(sid, ()):
                    if finding not in own:
                        own.append(finding)
            risk = segment_risk.assess_segment(
                pair, index=index, findings=own, glossary=glossary,
                glossary_index=term_index, difficulty=explicit,
                threshold=risk_threshold)
        low = not risk.flagged and not risk.skipped
        if not low and not reasons:
            if risk.flagged:
                reasons.extend(signal.code for signal in risk.reasons)
            elif risk.skipped:
                reasons.append(risk.skipped)
            else:
                reasons.append("segment_risk")
        if reasons:
            queue = MUST_REVIEW
        else:
            queue = LOW_RISK
            sample_pool[index] = pair
        segments[str(index)] = {
            "segment_index": index,
            "queue": queue,
            "reasons": reasons,
            "reviewed": index in current,
            "skipped": index in skipped,
        }

    for index in _sample_indexes(
            pairs, sample_pool, seed_job, spot_rate=effective_spot_rate):
        row = segments[str(index)]
        row["queue"] = SPOT_CHECK
        row["reasons"] = ["spot_sample"]

    for row in segments.values():
        if row["queue"] != LOW_RISK:
            continue
        index = row["segment_index"]
        if index in skipped:
            row["reasons"] = [str(skipped_reasons.get(str(index))
                                   or "clean_deterministic")]
        elif index in current:
            row["reasons"] = ["review_current"]
        elif not readiness.get("required"):
            row["reasons"] = ["review_not_required"]

    counts = {queue: sum(row["queue"] == queue for row in segments.values())
              for queue in QUEUE_ORDER}
    counts["all"] = len(segments)
    # Invariant: all is exactly the union of the three disjoint queues.  A
    # finding-only segment must never disappear from the projection (R3-17 B2).
    assert counts["all"] == len(expected)
    assert counts["all"] == sum(counts[queue] for queue in QUEUE_ORDER)
    return {"counts": counts, "segments": segments, "rule_version": RULE_VERSION,
            "spot_rate": effective_spot_rate}


def summary(state: Mapping[str, Any],
            readiness: Optional[Mapping[str, Any]] = None,
            *, job_id: str = "", risk_report: Any = None,
            threshold: Optional[float] = None,
            spot_rate: Optional[float] = None) -> Dict[str, Any]:
    """The review workbench / delivery manifest view of the three queues."""
    result = classify(state, readiness, job_id=job_id, risk_report=risk_report,
                      threshold=threshold, spot_rate=spot_rate)
    result["by_segment"] = {int(key): row for key, row in result["segments"].items()}
    return result


def attach(view: Dict[str, Any], state: Mapping[str, Any],
           readiness: Optional[Mapping[str, Any]] = None, *,
           job_id: str = "", threshold: Optional[float] = None,
           spot_rate: Optional[float] = None) -> Dict[str, Any]:
    """Add the three-queue projection to an already-built review view."""
    routes = summary(state, readiness, job_id=job_id,
                     risk_report=view.pop("_risk_report", None),
                     threshold=threshold, spot_rate=spot_rate)
    for row in [*(view.get("queue_items") or []),
                *(view.get("auto_handled_items") or [])]:
        row["review_queue"] = queue_for_item(row, routes["by_segment"])
    view["review_queues"] = {
        "counts": dict(routes["counts"]),
        "rule_version": routes["rule_version"],
        "spot_rate": routes["spot_rate"],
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
