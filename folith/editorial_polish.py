"""Difficulty routing for the publication / editorial-polish tier (#675).

This is the first, self-contained slice of the adaptive editorial mode: it
scores how hard each segment is likely to be and decides which segments are
worth sending to the expensive polish review.  It deliberately does **not**
call a model, rewrite targets, mutate task state, or change the existing
``review_gate`` policy.

The switch is off by default.  Callers opt in with::

    config = config_from_pipeline(state.get("pipeline_config"))
    route = route_editorial_polish(pairs, config=config, glossary=glossary)

``route.selected`` is then the only slice a later slice should hand to the
cross-family polish reviewer.  The score is deterministic so the same task
always routes the same segments, and every selected segment carries the
reasons that pushed it over the threshold.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

# Provisional until the #675 bench calibration lands.
DEFAULT_THRESHOLD = 0.28
DEFAULT_MAX_FRACTION = 0.35
DEFAULT_CONFIG_KEY = "editorial_polish"

_PLACEHOLDER_RE = re.compile(r"⟦/?\d+⟧")
_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]")
_WORD_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9'’\-]*")
_CLAUSE_RE = re.compile(r"[,;:，；：、—–]|--")
_SENTENCE_RE = re.compile(r"[.!?。！？]+")
_DIALOGUE_RE = re.compile(r"[\"“”「」『』]")

#: Feature weights.  They sum to 1.0 so the raw score is already in [0, 1].
_WEIGHTS = {
    "long_sentence": 0.24,
    "clause_count": 0.18,
    "inline_density": 0.12,
    "term_density": 0.18,
    "dialogue": 0.06,
    "low_confidence": 0.12,
}
_MAX_RISK = 0.24


@dataclass(frozen=True)
class EditorialPolishConfig:
    """Resolved switch and thresholds for one run."""

    enabled: bool = False
    threshold: float = DEFAULT_THRESHOLD
    max_fraction: float = DEFAULT_MAX_FRACTION
    skip_human_edited: bool = True


@dataclass(frozen=True)
class SegmentDifficulty:
    """One segment's deterministic difficulty result."""

    index: int
    segment_id: Any
    score: float
    reasons: Tuple[str, ...] = ()
    skipped: str = ""


@dataclass(frozen=True)
class EditorialRoute:
    """The routing decision for one batch, serialisable for provenance."""

    enabled: bool
    threshold: float
    selected: Tuple[int, ...]
    scores: Tuple[SegmentDifficulty, ...]
    skipped_reason: str = ""

    def to_dict(self) -> Dict[str, Any]:
        selected = set(self.selected)
        return {
            "enabled": self.enabled,
            "threshold": self.threshold,
            "selected": list(self.selected),
            "selected_segment_ids": [
                item.segment_id for item in self.scores if item.index in selected
            ],
            "skipped_reason": self.skipped_reason,
            "scores": [
                {
                    "index": item.index,
                    "segment_id": item.segment_id,
                    "score": item.score,
                    "reasons": list(item.reasons),
                    "skipped": item.skipped,
                }
                for item in self.scores
            ],
        }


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


def _as_float(value: Any) -> Optional[float]:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def config_from_pipeline(
    pipeline_config: Optional[Mapping[str, Any]] = None,
    *,
    enabled: Optional[bool] = None,
    threshold: Optional[float] = None,
    max_fraction: Optional[float] = None,
    skip_human_edited: Optional[bool] = None,
) -> EditorialPolishConfig:
    """Resolve the polish switch from a task's ``pipeline_config``.

    Both nested (``{"editorial_polish": {...}}``) and flat
    (``editorial_polish_enabled`` / ``_threshold`` / ``_max_fraction``) forms
    are accepted.  Explicit keyword arguments win.  Anything invalid falls
    back to the safe default, which is **off**.
    """
    raw: Any = None
    if isinstance(pipeline_config, Mapping):
        raw = pipeline_config.get(DEFAULT_CONFIG_KEY)
        if raw is None:
            raw = pipeline_config.get("editorial_polish_enabled")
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

    resolved_enabled = enabled
    if resolved_enabled is None:
        resolved_enabled = _as_bool(pick("enabled", "editorial_polish_enabled"))
    resolved_threshold = threshold
    if resolved_threshold is None:
        resolved_threshold = _as_float(
            pick("threshold", "editorial_polish_threshold"))
    resolved_fraction = max_fraction
    if resolved_fraction is None:
        resolved_fraction = _as_float(
            pick("max_fraction", "editorial_polish_max_fraction"))
    resolved_skip = skip_human_edited
    if resolved_skip is None:
        resolved_skip = _as_bool(
            pick("skip_human_edited", "editorial_polish_skip_human_edited"))

    return EditorialPolishConfig(
        enabled=bool(resolved_enabled) if resolved_enabled is not None else False,
        threshold=(_clamp(resolved_threshold, 0.0, 1.0)
                   if resolved_threshold is not None else DEFAULT_THRESHOLD),
        max_fraction=(_clamp(resolved_fraction, 0.0, 1.0)
                      if resolved_fraction is not None else DEFAULT_MAX_FRACTION),
        skip_human_edited=(bool(resolved_skip)
                           if resolved_skip is not None else True),
    )


def _saturate(value: float) -> float:
    if value <= 0.0:
        return 0.0
    if value >= 1.0:
        return 1.0
    return value


def _segment_units(text: str) -> int:
    """Length in reading units: CJK characters plus Latin/alphanumeric words."""
    return len(_CJK_RE.findall(text)) + len(_WORD_RE.findall(text))


def _term_hits(source: str, terms: Iterable[Any]) -> int:
    folded = source.casefold()
    hits = 0
    for term in terms:
        if isinstance(term, Mapping):
            candidate = term.get("source") or term.get("term") or term.get("text")
        else:
            candidate = term
        text = str(candidate or "").strip().casefold()
        if len(text) < 2:
            continue
        hits += folded.count(text)
    return hits


def _human_edited(pair: Mapping[str, Any]) -> bool:
    if pair.get("human_accepted") or pair.get("reviewed"):
        return True
    status = str(pair.get("review_status") or "").strip().lower()
    return status in {"human_accepted", "approved", "reviewed", "reviewed_human"}


def _same_id(left: Any, right: Any) -> bool:
    if left == right:
        return True
    if isinstance(left, (int, float)) and not isinstance(left, bool) \
            and isinstance(right, (int, float)) and not isinstance(right, bool):
        return float(left) == float(right)
    return str(left) == str(right)


def _finding_risk(pair_index: int, pair: Mapping[str, Any],
                  findings: Sequence[Mapping[str, Any]]) -> Tuple[float, List[str]]:
    segment_id = pair.get("segment_id", pair_index)
    blocking = 0
    actionable = 0
    for finding in findings:
        if not isinstance(finding, Mapping):
            continue
        belongs = (
            _same_id(finding.get("segment_index"), pair_index)
            or _same_id(finding.get("segment_id"), segment_id)
        )
        if not belongs:
            continue
        severity = str(finding.get("severity") or "").strip().lower()
        if severity == "blocking":
            blocking += 1
        elif severity == "actionable":
            actionable += 1
    risk = min(_MAX_RISK, 0.18 * blocking + 0.06 * actionable)
    reasons = []
    if blocking:
        reasons.append("blocking_finding")
    if actionable:
        reasons.append("actionable_finding")
    return risk, reasons


def _confidence_penalty(pair: Mapping[str, Any]) -> Tuple[float, List[str]]:
    for key in ("qe_score", "quality_score", "confidence"):
        value = pair.get(key)
        number = _as_float(value)
        if number is None:
            continue
        if number > 1.0 and number <= 100.0:
            number /= 100.0
        number = _clamp(number, 0.0, 1.0)
        penalty = _WEIGHTS["low_confidence"] * (1.0 - number)
        return penalty, (["low_confidence"] if penalty >= 0.04 else [])
    return 0.0, []


def score_segment_difficulty(
    pair: Mapping[str, Any],
    *,
    index: int = 0,
    glossary: Iterable[Any] = (),
    findings: Sequence[Mapping[str, Any]] = (),
) -> SegmentDifficulty:
    """Return a deterministic difficulty score in ``[0, 1]``.

    The signals are the ones already available before review: sentence length,
    clause density, inline placeholder density, terminology density, dialogue,
    an optional model confidence/QE field, and deterministic findings.  No
    network or model call is made.
    """
    source = str(pair.get("source") or "")
    visible = _PLACEHOLDER_RE.sub(" ", source)
    units = max(1, _segment_units(visible))
    sentences = [part for part in _SENTENCE_RE.split(visible) if part.strip()]
    longest = max((_segment_units(part) for part in sentences), default=0)
    clauses = len(_CLAUSE_RE.findall(visible))
    placeholders = len(_PLACEHOLDER_RE.findall(source))
    dialogue_marks = len(_DIALOGUE_RE.findall(visible))
    terms = _term_hits(visible, glossary)

    features = {
        "long_sentence": _saturate((longest - 18.0) / 42.0),
        # Absolute clause count, not per-character density: a 60-word sentence
        # with eight clauses is harder than a 20-word sentence with four.
        "clause_count": _saturate((clauses - 2.0) / 10.0),
        "inline_density": _saturate(((placeholders / units) - 0.04) / 0.30),
        "term_density": _saturate(((terms / units) * 10.0 - 0.2) / 1.8),
        "dialogue": 1.0 if dialogue_marks >= 2 and units >= 12 else 0.0,
    }
    confidence, extra_reasons = _confidence_penalty(pair)
    risk, finding_reasons = _finding_risk(index, pair, findings)
    quality_flag = pair.get("source_quality_flag")
    if _as_bool(quality_flag) or (
            isinstance(quality_flag, (int, float))
            and not isinstance(quality_flag, bool) and quality_flag > 0):
        risk = min(_MAX_RISK, risk + 0.12)
        finding_reasons.append("source_quality_flag")

    contributions: List[Tuple[str, float]] = [
        (name, _WEIGHTS[name] * value) for name, value in features.items()
        if value > 0.0
    ]
    score = min(1.0, sum(value for _name, value in contributions) + confidence + risk)
    reasons = [name for name, value in contributions if value >= 0.04]
    reasons.extend(extra_reasons)
    reasons.extend(finding_reasons)
    # Stable, de-duplicated order; "long_sentence" is the most common reason.
    order = list(_WEIGHTS) + ["source_quality_flag", "blocking_finding",
                              "actionable_finding"]
    reasons = sorted(dict.fromkeys(reasons),
                     key=lambda name: (order.index(name) if name in order else 99, name))
    return SegmentDifficulty(
        index=int(index),
        segment_id=pair.get("segment_id", index),
        score=round(score, 6),
        reasons=tuple(reasons),
    )


def _candidate_indexes(pairs: Sequence[Mapping[str, Any]],
                       segment_ids: Optional[Sequence[int]]) -> List[int]:
    if segment_ids is None:
        return list(range(len(pairs)))
    result: List[int] = []
    seen = set()
    for value in segment_ids:
        if isinstance(value, bool):
            continue
        try:
            index = int(value)
        except (TypeError, ValueError):
            continue
        if index in seen or not 0 <= index < len(pairs):
            continue
        seen.add(index)
        result.append(index)
    return result


def route_editorial_polish(
    pairs: Sequence[Mapping[str, Any]],
    *,
    config: Optional[EditorialPolishConfig] = None,
    glossary: Iterable[Any] = (),
    findings: Sequence[Mapping[str, Any]] = (),
    segment_ids: Optional[Sequence[int]] = None,
) -> EditorialRoute:
    """Select only the high-difficulty segments for polish review.

    Returns an empty selection with ``skipped_reason == "disabled"`` unless the
    switch is explicitly enabled.  Human-edited, locked and read-only pairs are
    preserved and never routed.
    """
    resolved = config or EditorialPolishConfig()
    if not resolved.enabled:
        return EditorialRoute(
            enabled=False,
            threshold=resolved.threshold,
            selected=(),
            scores=(),
            skipped_reason="disabled",
        )

    indexes = _candidate_indexes(pairs, segment_ids)
    terms = list(glossary)[:200]
    scored: List[SegmentDifficulty] = []
    for index in indexes:
        pair = pairs[index]
        if not isinstance(pair, Mapping):
            scored.append(SegmentDifficulty(
                index=index, segment_id=index, score=0.0, skipped="not_a_pair"))
            continue
        if pair.get("readonly") or pair.get("locked"):
            scored.append(SegmentDifficulty(
                index=index, segment_id=pair.get("segment_id", index),
                score=0.0, skipped="readonly"))
            continue
        if resolved.skip_human_edited and _human_edited(pair):
            scored.append(SegmentDifficulty(
                index=index, segment_id=pair.get("segment_id", index),
                score=0.0, skipped="human_edited"))
            continue
        scored.append(score_segment_difficulty(
            pair, index=index, glossary=terms, findings=findings))

    eligible = [item for item in scored if not item.skipped]
    if not eligible:
        return EditorialRoute(
            enabled=True, threshold=resolved.threshold, selected=(),
            scores=tuple(scored), skipped_reason="no_candidates")
    above = [item for item in eligible if item.score >= resolved.threshold]
    if not above:
        return EditorialRoute(
            enabled=True, threshold=resolved.threshold, selected=(),
            scores=tuple(scored), skipped_reason="below_threshold")
    cap = int(math.ceil(len(eligible) * resolved.max_fraction))
    if resolved.max_fraction > 0.0:
        cap = max(1, cap)
    ranked = sorted(above, key=lambda item: (-item.score, item.index))[:cap]
    selected = tuple(sorted(item.index for item in ranked))
    return EditorialRoute(
        enabled=True, threshold=resolved.threshold, selected=selected,
        scores=tuple(scored),
        skipped_reason="" if selected else "max_fraction_zero",
    )


def selected_segment_ids(route: EditorialRoute) -> Tuple[Any, ...]:
    """Convenience for callers that only need the stable segment ids."""
    by_index = {item.index: item.segment_id for item in route.scores}
    return tuple(by_index[index] for index in route.selected)
