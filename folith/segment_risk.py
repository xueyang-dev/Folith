"""Segment-level review risk score with explicit reasons (#471).

The review gate in :mod:`folith.review_gate` answers a *batch* yes/no: should
this batch be independently reviewed?  This module answers the per-segment
question the review page needs: **which segment should a human look at first,
and which signals put it there?**  It is deliberately deterministic and
read-only; it never calls a model, rewrites a target, mutates task state or
changes the delivery gate.

Signals are reused, not re-invented:

* deterministic findings (the same severities and codes ``review_gate`` uses);
* terminology and entity conflicts from the existing deterministic checks;
* TM match level (``exact`` / ``normalized`` / ``fuzzy`` / ``context_conflict``);
* an optional QE / confidence score when the pipeline already recorded one;
* the independent reviewer's own findings (``type == "review"``);
* source-quality flags.

The difficulty score from the editorial-polish slice (#675 / PR #903) is used
when that module is available: it is imported optionally, so this PR works on
``main`` today and starts including the signal automatically after #903 merges
without a second scoring implementation.  Callers may also pass an explicit
difficulty score (for tests or for future provenance).

Every flagged segment carries ``reasons`` with a stable machine code and a
weight.  :func:`describe_signal` renders the Chinese "why look at this" line;
the Qt review page localizes the label and the weight template instead of
rewriting arbitrary text.
"""
from __future__ import annotations

import hashlib
import json
import math
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

try:
    from .editorial_polish import (
        score_segment_difficulty as _DEFAULT_DIFFICULTY_SCORER,
    )
except ImportError:  # pragma: no cover - optional dependency at review time
    _DEFAULT_DIFFICULTY_SCORER = None

#: Per-source difficulty memo used by the saved-edit review projection.  The
#: score only reads the segment's source text (no findings are passed from the
#: risk scorer), so a one-segment save changes one entry instead of rescoring
#: every paragraph in the book.  Bounded to keep memory flat on huge tasks.
_DIFFICULTY_CACHE: "OrderedDict[Tuple[str, str], Dict[str, Any]]" = OrderedDict()
_DIFFICULTY_CACHE_LIMIT = 16384

#: Flag a segment at this score.  Each individual signal is at least this
#: heavy, so one real problem is enough; combining signals raises the score.
RISK_THRESHOLD = 0.25

#: Stable code -> weight.  Deterministic severities mirror ``review_gate``;
#: ``tm_fuzzy`` / ``low_qe`` / ``difficulty`` are the graded levels.
SIGNAL_WEIGHTS: Dict[str, float] = {
    "blocking_findings": 0.48,
    "actionable_findings": 0.28,
    "term_violation": 0.34,
    "entity_conflict": 0.36,
    "tm_context_conflict": 0.32,
    "tm_fuzzy": 0.26,
    "low_qe": 0.36,
    "reviewer_finding": 0.32,
    "source_quality_flag": 0.28,
    "difficulty": 0.30,
}

#: Most actionable first; also the deterministic tie-break for equal weights.
SIGNAL_ORDER: Tuple[str, ...] = (
    "blocking_findings",
    "entity_conflict",
    "term_violation",
    "reviewer_finding",
    "tm_context_conflict",
    "low_qe",
    "difficulty",
    "actionable_findings",
    "source_quality_flag",
    "tm_fuzzy",
)

#: Chinese labels are also the Qt i18n keys (see ``qt-*.json``).
SIGNAL_LABELS: Dict[str, str] = {
    "blocking_findings": "确定性检查：存在阻断问题",
    "actionable_findings": "确定性检查：存在可修正问题",
    "term_violation": "术语违例",
    "entity_conflict": "实体冲突",
    "tm_context_conflict": "翻译记忆：上下文冲突",
    "tm_fuzzy": "翻译记忆：模糊匹配",
    "low_qe": "质量评估分偏低",
    "reviewer_finding": "审校模型提出问题",
    "source_quality_flag": "原文质量标记",
    "difficulty": "文本难度偏高",
}

#: Findings in these categories are no longer a live risk.
#: ``stale`` is handled separately in ``_is_active``: only a finding superseded
#: by a newer review event stops counting as live risk.
_INACTIVE_STATUSES = frozenset({
    "resolved", "dismissed", "superseded", "ignored", "closed",
})
_PROTECTED_REVIEW_STATUSES = frozenset({"human_accepted", "approved"})
_CAP = 1.0


def _as_float(value: Any) -> Optional[float]:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _normalized_score(value: Any) -> Optional[float]:
    number = _as_float(value)
    if number is None:
        return None
    if 1.0 < number <= 100.0:
        number /= 100.0
    return max(0.0, min(1.0, number))


def _weight(code: str) -> float:
    return SIGNAL_WEIGHTS.get(code, 0.0)


def signal_label(code: str) -> str:
    """Chinese label for one signal code (also the Qt translation key)."""
    return SIGNAL_LABELS.get(str(code or ""), str(code or ""))


@dataclass(frozen=True)
class RiskSignal:
    """One fired signal and its contribution to the segment score."""

    code: str
    weight: float
    detail: str = ""

    def reason_text(self) -> str:
        """Chinese one-line reason, e.g. ``「术语违例」触发审校风险（权重 0.34）``."""
        return f"「{signal_label(self.code)}」触发审校风险（权重 {self.weight:.2f}）"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "code": self.code,
            "label": signal_label(self.code),
            "weight": round(float(self.weight), 3),
            "detail": self.detail,
            "reason": self.reason_text(),
        }


@dataclass(frozen=True)
class SegmentRisk:
    """One segment's score, reasons and protection state."""

    index: int
    segment_id: Any
    score: float
    flagged: bool
    reasons: Tuple[RiskSignal, ...] = ()
    skipped: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "segment_index": self.index,
            "segment_id": self.segment_id,
            "score": round(float(self.score), 3),
            "flagged": bool(self.flagged),
            "skipped": self.skipped,
            "reasons": [reason.to_dict() for reason in self.reasons],
        }


@dataclass(frozen=True)
class SegmentRiskReport:
    """Flagged segments for one task, in stable segment order."""

    threshold: float
    flagged: Tuple[SegmentRisk, ...] = ()
    scored: int = 0
    skipped: int = 0
    all_risks: Tuple[SegmentRisk, ...] = ()
    input_signature: str = ""

    def by_segment(self) -> Dict[int, SegmentRisk]:
        """Canonical lookup by pair index only (#471 R7-6).

        ``segment_id`` is not mixed into this dict: an index can legitimately
        equal another segment's id, and the workbench keys queue items by
        index.  Use :meth:`by_segment_id` for an explicit id lookup.
        """
        return {item.index: item for item in self.flagged}

    def by_segment_id(self) -> Dict[Any, SegmentRisk]:
        """Lookup by persisted ``segment_id``, kept separate from the index map."""
        result: Dict[Any, SegmentRisk] = {}
        for item in self.flagged:
            try:
                result[item.segment_id] = item
            except TypeError:
                continue
        return result

    def to_dict(self) -> Dict[str, Any]:
        return {
            "threshold": round(float(self.threshold), 3),
            "flagged_count": len(self.flagged),
            "scored_count": self.scored,
            "skipped_count": self.skipped,
            "flagged": [item.to_dict() for item in self.flagged],
        }


def _is_active(finding: Mapping[str, Any]) -> bool:
    if finding.get("resolved") or finding.get("dismissed"):
        return False
    status = str(finding.get("status") or "").strip().lower()
    if status == "stale":
        return not bool(finding.get("superseded_by_review_event_id"))
    return status not in _INACTIVE_STATUSES


def _is_term_finding(finding: Mapping[str, Any]) -> bool:
    if finding.get("type") == "entity_conflict":
        return False
    if finding.get("type") == "glossary":
        return True
    if str(finding.get("detector") or "").strip() == "Terminology QA":
        return True
    return str(finding.get("category") or "") == "terminology_consistency" \
        and "entity" not in str(finding.get("type") or "").lower()


def _is_entity_finding(finding: Mapping[str, Any]) -> bool:
    return str(finding.get("type") or "") == "entity_conflict" \
        or str(finding.get("category") or "") == "entity_conflict"


def _is_reviewer_finding(finding: Mapping[str, Any]) -> bool:
    return str(finding.get("type") or "") == "review"


def _is_source_quality_finding(finding: Mapping[str, Any]) -> bool:
    return str(finding.get("type") or "") == "source_quality_gate"


def _as_index(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _same_number(value: Any, keys: Sequence[int]) -> bool:
    number = _as_index(value)
    return number is not None and number in keys


def _finding_key(finding: Mapping[str, Any]) -> Tuple[str, List[int]]:
    """Return ``(kind, keys)`` for one finding's canonical location.

    Explicit multi-segment lists are index keys.  A scalar ``segment_index`` is
    an index key; only findings without one fall back to a ``segment_id`` key.
    The two scalar fields are never both emitted (#471 R4-10).
    """
    keys: List[int] = []

    def add(value: Any) -> None:
        if isinstance(value, bool):
            return
        if isinstance(value, int):
            if value not in keys:
                keys.append(value)
            return
        try:
            number = int(value)
        except (TypeError, ValueError):
            return
        if number not in keys:
            keys.append(number)

    for field in ("segment_indexes", "affected_segment_ids"):
        values = finding.get(field)
        if isinstance(values, (list, tuple)):
            for value in values:
                add(value)
    if keys:
        return "index", keys
    add(finding.get("segment_index"))
    if keys:
        return "index", keys
    add(finding.get("segment_id"))
    if keys:
        return "segment_id", keys
    return "", []


def _finding_indexes(finding: Mapping[str, Any]) -> List[int]:
    """Compatibility view: every canonical key for a finding."""
    return list(_finding_key(finding)[1])


def _findings_by_key(
    findings: Iterable[Mapping[str, Any]],
) -> Dict[str, Dict[int, List[Mapping[str, Any]]]]:
    result: Dict[str, Dict[int, List[Mapping[str, Any]]]] = {
        "index": {}, "segment_id": {}}
    for finding in findings:
        if not isinstance(finding, Mapping) or not _is_active(finding):
            continue
        kind, keys = _finding_key(finding)
        if kind not in result:
            continue
        for key in keys:
            result[kind].setdefault(key, []).append(finding)
    return result


def _severity(finding: Mapping[str, Any]) -> str:
    return str(finding.get("severity") or "").strip().lower()


def _count_signal(code: str, count: int, noun: str) -> RiskSignal:
    detail = f"{count} {noun}" if count else ""
    return RiskSignal(code, _weight(code), detail)


def _tm_signal(pair: Mapping[str, Any]) -> Optional[RiskSignal]:
    match = str(pair.get("tm_match") or "").strip().lower()
    if bool(pair.get("tm_context_conflict")) or match == "context_conflict":
        reason = str(pair.get("tm_review_reason") or "").strip()
        return RiskSignal("tm_context_conflict", _weight("tm_context_conflict"), reason)
    if match == "fuzzy":
        score = _normalized_score(pair.get("tm_score") or pair.get("tm_similarity"))
        detail = f"相似度 {score:.2f}" if score is not None else ""
        return RiskSignal("tm_fuzzy", _weight("tm_fuzzy"), detail)
    return None


def _qe_signal(pair: Mapping[str, Any]) -> Optional[RiskSignal]:
    for key in ("qe_score", "quality_score", "confidence"):
        if key not in pair:
            continue
        score = _normalized_score(pair.get(key))
        if score is None:
            continue
        weight = (1.0 - score) * 0.50
        if weight < RISK_THRESHOLD:
            return None
        return RiskSignal("low_qe", round(min(weight, 0.60), 3), f"{key}={score:.2f}")
    return None


def _reviewer_signal(
    pair: Mapping[str, Any], reviewer_findings: Sequence[Mapping[str, Any]],
) -> Optional[RiskSignal]:
    actionable = [item for item in reviewer_findings
                  if _severity(item) in {"blocking", "actionable", "critical"}]
    opinion = pair.get("reviewer_opinion") or pair.get("review_opinion")
    if isinstance(opinion, Mapping):
        level = str(opinion.get("severity") or opinion.get("verdict") or "").lower()
        if level in {"blocking", "actionable", "critical", "needs_review"}:
            actionable.append(opinion)
    elif isinstance(opinion, str) and opinion.strip().lower() in {
            "blocking", "actionable", "critical", "needs_review"}:
        actionable.append({"severity": opinion})
    if not actionable:
        return None
    return RiskSignal("reviewer_finding", _weight("reviewer_finding"),
                      f"{len(actionable)} finding(s)")


def _difficulty_value(
    pair: Mapping[str, Any], explicit: Any, *,
    index: int, glossary: Sequence[Any],
    glossary_index: Any = None,
) -> Any:
    if explicit is not None:
        return explicit
    for key in ("editorial_difficulty", "difficulty"):
        if key in pair:
            return pair.get(key)
    # Reuse editorial scoring (#675): no second feature extractor.
    try:
        from .editorial_polish import score_segment_difficulty
    except ImportError:
        return None
    text_pair = {
        key: value for key, value in pair.items()
        if key not in {"qe_score", "quality_score", "confidence"}
    }
    cacheable = (not glossary
                 and score_segment_difficulty is _DEFAULT_DIFFICULTY_SCORER)
    key = None
    if cacheable:
        key = (str(text_pair.get("source") or ""),
               repr(text_pair.get("source_quality_flag")))
        cached = _DIFFICULTY_CACHE.get(key)
        if cached is not None:
            _DIFFICULTY_CACHE.move_to_end(key)
            return cached
    try:
        result = score_segment_difficulty(
            text_pair, index=index, glossary=glossary, findings=(),
            glossary_index=glossary_index)
    except Exception:  # noqa: BLE001 - optional dependency must never break QA
        return None
    if key is not None:
        value = {"score": getattr(result, "score", None),
                 "reasons": tuple(getattr(result, "reasons", ()) or ())}
        _DIFFICULTY_CACHE[key] = value
        while len(_DIFFICULTY_CACHE) > _DIFFICULTY_CACHE_LIMIT:
            _DIFFICULTY_CACHE.popitem(last=False)
        return value
    return result


def _difficulty_signal(value: Any) -> Optional[RiskSignal]:
    if value is None:
        return None
    score: Optional[float] = None
    reasons: Sequence[Any] = ()
    if isinstance(value, Mapping):
        score = _normalized_score(value.get("score"))
        reasons = value.get("reasons") or ()
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        score = _normalized_score(value)
    else:
        score = _normalized_score(getattr(value, "score", None))
        reasons = getattr(value, "reasons", ()) or ()
    if score is None or score < RISK_THRESHOLD:
        return None
    detail = ", ".join(str(reason) for reason in list(reasons)[:6])
    return RiskSignal("difficulty", round(score, 3), detail)


def _segment_signals(
    pair: Mapping[str, Any],
    *,
    index: int,
    findings: Sequence[Mapping[str, Any]],
    glossary: Sequence[Any],
    difficulty: Any,
    glossary_index: Any = None,
) -> List[RiskSignal]:
    signals: List[RiskSignal] = []
    blocking = actionable = 0
    terms = entities = source_quality = 0
    reviewer_findings: List[Mapping[str, Any]] = []
    for finding in findings:
        if _is_source_quality_finding(finding):
            source_quality += 1
        elif _is_entity_finding(finding):
            entities += 1
        elif _is_term_finding(finding):
            terms += 1
        elif _is_reviewer_finding(finding):
            reviewer_findings.append(finding)
        else:
            severity = _severity(finding)
            if severity == "blocking":
                blocking += 1
            elif severity == "actionable":
                actionable += 1
    if blocking:
        signals.append(_count_signal("blocking_findings", blocking, "finding(s)"))
    if actionable:
        signals.append(_count_signal("actionable_findings", actionable, "finding(s)"))
    if terms:
        signals.append(_count_signal("term_violation", terms, "finding(s)"))
    if entities:
        signals.append(_count_signal("entity_conflict", entities, "finding(s)"))
    if source_quality:
        signals.append(_count_signal(
            "source_quality_flag", source_quality, "segment flag(s)"))
    tm = _tm_signal(pair)
    if tm is not None:
        signals.append(tm)
    qe = _qe_signal(pair)
    if qe is not None:
        signals.append(qe)
    reviewer = _reviewer_signal(pair, reviewer_findings)
    if reviewer is not None:
        signals.append(reviewer)
    difficulty_signal = _difficulty_signal(_difficulty_value(
        pair, difficulty, index=index, glossary=glossary,
        glossary_index=glossary_index))
    if difficulty_signal is not None:
        signals.append(difficulty_signal)
    return signals


def _skip_reason(pair: Mapping[str, Any], *, skip_protected: bool) -> str:
    if not skip_protected:
        return ""
    if pair.get("readonly"):
        return "readonly"
    if pair.get("locked"):
        return "locked"
    if pair.get("excluded"):
        return "excluded"
    status = str(pair.get("review_status") or "").strip().lower()
    if pair.get("human_accepted") or pair.get("human_edited") \
            or pair.get("target_provenance") == "human_edit" \
            or status in _PROTECTED_REVIEW_STATUSES:
        return "human_edited"
    return ""


def _ordered(signals: Sequence[RiskSignal]) -> Tuple[RiskSignal, ...]:
    def key(signal: RiskSignal) -> Tuple[float, int, str]:
        try:
            order = SIGNAL_ORDER.index(signal.code)
        except ValueError:
            order = len(SIGNAL_ORDER)
        return (-float(signal.weight), order, signal.code)

    return tuple(sorted(signals, key=key))


def assess_segment(
    pair: Mapping[str, Any],
    *,
    index: int = 0,
    findings: Sequence[Mapping[str, Any]] = (),
    glossary: Iterable[Any] = (),
    glossary_index: Any = None,
    difficulty: Any = None,
    threshold: float = RISK_THRESHOLD,
    skip_protected: bool = True,
) -> SegmentRisk:
    """Score one segment and list every fired signal; never calls a model."""
    segment_id = pair.get("segment_id", index) if isinstance(pair, Mapping) else index
    if not isinstance(pair, Mapping):
        return SegmentRisk(index=index, segment_id=segment_id, score=0.0,
                           flagged=False, skipped="not_a_pair")
    skipped = _skip_reason(pair, skip_protected=skip_protected)
    if skipped:
        return SegmentRisk(index=index, segment_id=segment_id, score=0.0,
                           flagged=False, skipped=skipped)
    own_findings = []
    for finding in findings:
        if not isinstance(finding, Mapping) or not _is_active(finding):
            continue
        kind, keys = _finding_key(finding)
        if (kind == "index" and index in keys) or (
                kind == "segment_id" and _same_number(segment_id, keys)):
            own_findings.append(finding)
    signals = _segment_signals(
        pair, index=index, findings=own_findings,
        glossary=glossary, difficulty=difficulty,
        glossary_index=glossary_index)
    score = min(_CAP, sum(signal.weight for signal in signals))
    return SegmentRisk(
        index=index, segment_id=segment_id,
        score=round(score, 3),
        flagged=score >= float(threshold),
        reasons=_ordered(signals),
    )


def risk_input_signature(
    pairs: Sequence[Mapping[str, Any]],
    findings: Iterable[Mapping[str, Any]] = (),
    glossary: Iterable[Any] = (),
    *,
    difficulty: Optional[Any] = None,
    threshold: float = RISK_THRESHOLD,
    skip_protected: bool = True,
) -> str:
    """Fingerprint every input that can change a risk report (cache binding)."""
    payload = {
        "pairs": list(pairs or ()), "findings": list(findings or ()),
        "glossary": list(glossary or ()), "difficulty": difficulty,
        "threshold": float(threshold), "skip_protected": bool(skip_protected),
    }
    try:
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), default=repr)
    except (TypeError, ValueError):
        return ""
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def assess_segments(
    pairs: Sequence[Mapping[str, Any]],
    *,
    findings: Iterable[Mapping[str, Any]] = (),
    glossary: Iterable[Any] = (),
    difficulty: Optional[Any] = None,
    threshold: float = RISK_THRESHOLD,
    skip_protected: bool = True,
) -> SegmentRiskReport:
    """Score every pair once, returning only flagged segments.

    ``difficulty`` may be a mapping keyed by segment index, a sequence in pair
    order, or a single value applied to all pairs (tests and future provenance).
    """
    findings = list(findings or ())
    glossary = list(glossary or ())
    term_index = None
    if glossary:
        from .editorial_polish import TermHitsIndex
        term_index = TermHitsIndex(glossary)
    signature = risk_input_signature(
        pairs, findings, glossary, difficulty=difficulty,
        threshold=threshold, skip_protected=skip_protected)
    keyed = _findings_by_key(findings)
    by_index: Dict[int, List[Mapping[str, Any]]] = {}
    for index, pair in enumerate(pairs):
        own = list(keyed["index"].get(index, ()))
        if isinstance(pair, Mapping):
            segment_id = pair.get("segment_id")
            sid = _as_index(segment_id)
            if sid is not None:
                for finding in keyed["segment_id"].get(sid, ()):
                    if finding not in own:
                        own.append(finding)
        by_index[index] = own
    terms = glossary
    flagged: List[SegmentRisk] = []
    all_risks: List[SegmentRisk] = []
    skipped = 0
    for index, pair in enumerate(pairs):
        if not isinstance(pair, Mapping):
            skipped += 1
            continue
        explicit = difficulty
        if isinstance(difficulty, Mapping):
            explicit = difficulty.get(index)
        elif isinstance(difficulty, Sequence) and not isinstance(
                difficulty, (str, bytes)):
            explicit = difficulty[index] if index < len(difficulty) else None
        risk = assess_segment(
            pair, index=index, findings=by_index.get(index, ()),
            glossary=terms, glossary_index=term_index,
            difficulty=explicit, threshold=threshold,
            skip_protected=skip_protected)
        all_risks.append(risk)
        if risk.skipped:
            skipped += 1
        elif risk.flagged:
            flagged.append(risk)
    return SegmentRiskReport(
        threshold=float(threshold), flagged=tuple(flagged),
        scored=len(pairs), skipped=skipped, all_risks=tuple(all_risks),
        input_signature=signature)


def segment_is_low_risk(
    pair: Mapping[str, Any],
    findings: Sequence[Mapping[str, Any]] = (),
    *,
    index: int = 0,
    glossary: Iterable[Any] = (),
    difficulty: Any = None,
    threshold: float = RISK_THRESHOLD,
    skip_protected: bool = True,
) -> bool:
    """Public pure predicate for the #474 three-queue routing (#471).

    The risk score is the single risk authority: a segment is low-risk only
    when it is neither ``flagged`` (any signal reaches ``threshold``) nor
    ``skipped`` (readonly/locked/excluded/human-protected).  PR #926 must be
    merged after #924 and call this function instead of keeping a second
    signal list; its low-risk auto-confirm path must use the same answer.
    """
    risk = assess_segment(
        pair, index=index, findings=findings, glossary=glossary,
        difficulty=difficulty, threshold=threshold,
        skip_protected=skip_protected)
    return not risk.flagged and not risk.skipped


def describe_signal(signal: RiskSignal) -> str:
    """Public helper for logs/reports: the Chinese reason line."""
    return signal.reason_text()


def describe_risk(risk: SegmentRisk) -> str:
    """Join a segment's reasons into one human-readable line."""
    return "；".join(signal.reason_text() for signal in risk.reasons)
