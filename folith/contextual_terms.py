"""Pure contextual-variant matching for concept decisions (#976).

``match(decision, source)`` answers which recorded contextual translation
variant a single source segment points to.  It is deliberately side-effect
free: no state/files, no model calls, and no neighbouring segments.

Word boundaries, case folding, controlled inflections and CJK matching come
from :mod:`folith.terminology` so contextual cues follow the same rules as the
existing glossary matcher.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Mapping, Tuple

from . import terminology

__all__ = [
    "match", "check_segment", "check_segments", "summarize_segment_checks",
    "UNREGISTERED_HINT", "STATUS_CONFORMS", "STATUS_CONFLICTS",
    "STATUS_UNCLEAR", "STATUS_LABELS",
]

STATUS_CONFORMS = "conforms"
STATUS_CONFLICTS = "conflicts"
STATUS_UNCLEAR = "unclear"
STATUS_LABELS = {
    STATUS_CONFORMS: "符合",
    STATUS_CONFLICTS: "不符合",
    STATUS_UNCLEAR: "条件不明",
}
UNREGISTERED_HINT = "没有找到已登记的译名，可能用了其他译名或作了省略"
_CJK_TARGET_RE = re.compile(
    r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uac00-\ud7af]")


def _normalized_variants(decision: Any) -> List[Tuple[str, List[str]]]:
    if isinstance(decision, Mapping):
        raw = decision.get("contextual_variants")
        if raw is None and isinstance(decision.get("decision"), Mapping):
            raw = decision["decision"].get("contextual_variants")
    elif isinstance(decision, (list, tuple)):
        raw = decision
    else:
        raw = None
    if not isinstance(raw, (list, tuple)):
        return []
    variants: List[Tuple[str, List[str]]] = []
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        target = str(item.get("target") or "").strip()
        if not target:
            continue
        raw_cues = item.get("context_cues")
        if isinstance(raw_cues, str):
            raw_cues = [raw_cues]
        if not isinstance(raw_cues, (list, tuple)):
            raw_cues = []
        cues = [
            cue.strip() for cue in raw_cues
            if isinstance(cue, str) and cue.strip()
        ]
        variants.append((target, cues))
    return variants


def _unique(values: List[str]) -> List[str]:
    seen = set()
    result: List[str] = []
    for value in values:
        if value not in seen:
            seen.add(value)
            result.append(value)
    return result


def match(decision: Any, source: Any) -> Dict[str, Any]:
    """Match one source segment against a decision's contextual variants.

    ``status`` is ``matched`` (exactly one target variant), ``multiple`` (after
    longer cues cover the shorter cues they contain, two or more distinct
    target variants remain) or ``none``.  ``variant`` is the matched target
    string or ``None``; ``cues`` lists the surviving matched cue strings in
    source order.
    """
    text = source if isinstance(source, str) else (
        "" if source is None else str(source))
    variants = _normalized_variants(decision)
    if not text or not variants:
        return {"status": "none", "variant": None, "cues": []}

    matches: List[Tuple[int, int, str, str, int]] = []
    order = 0
    for target, cues in variants:
        for cue in cues:
            for start, end in terminology.term_spans(cue, text):
                matches.append((start, end, target, cue, order))
                order += 1
    if not matches:
        return {"status": "none", "variant": None, "cues": []}

    survivors: List[Tuple[int, int, str, str, int]] = []
    for index, (start, end, target, cue, seq) in enumerate(matches):
        covered = False
        for other_index, (other_start, other_end, _other_target, _other_cue,
                          _other_seq) in enumerate(matches):
            if other_index == index:
                continue
            if (other_start <= start and end <= other_end
                    and (other_end - other_start) > (end - start)):
                covered = True
                break
        if not covered:
            survivors.append((start, end, target, cue, seq))

    by_target: Dict[str, List[Tuple[int, int, str, str, int]]] = {}
    for item in survivors:
        by_target.setdefault(item[2], []).append(item)

    ordered = sorted(survivors, key=lambda item: (item[0], item[1], item[4]))
    matched_cues = _unique([item[3] for item in ordered])
    if len(by_target) == 1:
        target = next(iter(by_target))
        return {"status": "matched", "variant": target, "cues": matched_cues}
    if len(by_target) > 1:
        return {"status": "multiple", "variant": None, "cues": matched_cues}
    return {"status": "none", "variant": None, "cues": []}


def _decision_card(decision: Any) -> Mapping[str, Any]:
    if not isinstance(decision, Mapping):
        return {}
    nested = decision.get("decision")
    if (not decision.get("contextual_variants")
            and isinstance(nested, Mapping)):
        return nested
    return decision


def _target_spans(variant: str, target: str) -> List[Tuple[int, int]]:
    variant = str(variant or "").strip()
    target_text = "" if target is None else str(target)
    if not variant or not target_text.strip():
        return []
    try:
        spans = terminology.term_spans(variant, target_text)
    except Exception:  # noqa: BLE001 - read-only checker never raises on odd text
        spans = []
    if not spans and _CJK_TARGET_RE.search(variant):
        spans = []
        start = 0
        while True:
            index = target_text.find(variant, start)
            if index < 0:
                break
            spans.append((index, index + len(variant)))
            start = index + max(1, len(variant))
    return list(spans)


def _registered_target_hits(targets: List[str], target: str) -> List[str]:
    raw: List[Tuple[int, int, str]] = []
    for candidate in targets:
        for start, end in _target_spans(candidate, target):
            raw.append((start, end, candidate))
    hits: List[str] = []
    for start, end, candidate in raw:
        covered = any(
            len(other) > len(candidate)
            and outer_start <= start and end <= outer_end
            and (outer_start < start or outer_end > end)
            for outer_start, outer_end, other in raw
        )
        if not covered and candidate not in hits:
            hits.append(candidate)
    return hits


def _unique_targets(variants: List[Tuple[str, List[str]]]) -> List[str]:
    seen: set = set()
    targets: List[str] = []
    for target, _cues in variants:
        key = target.casefold()
        if key and key not in seen:
            seen.add(key)
            targets.append(target)
    return targets


def _check_result(*, status: str, match_result: Mapping[str, Any] | None = None,
                  variant: str | None = None, matched_targets: List[str] | None = None,
                  registered_targets: List[str] | None = None,
                  unregistered: bool = False, source: Any = "",
                  target: Any = "", segment_id: Any = None) -> Dict[str, Any]:
    label = STATUS_LABELS[status]
    severity = ""
    if status == STATUS_CONFLICTS:
        severity = "informational" if unregistered else "actionable"
    elif status == STATUS_UNCLEAR and unregistered:
        severity = "informational"
    if unregistered:
        hint = UNREGISTERED_HINT
        reason = UNREGISTERED_HINT
    else:
        hint = ""
        reason = {
            STATUS_CONFORMS: "译文符合当前语境下的登记译名",
            STATUS_CONFLICTS: "译文使用了其他登记译名，与当前语境不符",
            STATUS_UNCLEAR: "本段语境无法唯一确定译名",
        }[status]
    return {
        "status": status,
        "label": label,
        "match": dict(match_result or {"status": "none", "variant": None, "cues": []}),
        "variant": variant,
        "cues": list((match_result or {}).get("cues") or []),
        "registered_targets": list(registered_targets or []),
        "matched_targets": list(matched_targets or []),
        "unregistered": bool(unregistered),
        "severity": severity,
        "hint": hint,
        "reason": reason,
        "source": "" if source is None else str(source),
        "target": "" if target is None else str(target),
        "segment_id": segment_id,
    }


def check_segment(decision: Any, source: Any, target: Any, *,
                  segment_id: Any = None) -> Dict[str, Any]:
    """Read-only status of one segment against a contextual decision.

    Exactly one matched variant plus a conforming target is ``conforms``; a
    single matched variant with a different registered target is ``conflicts``;
    no/multiple matches are ``unclear``.  A target containing none of the
    registered variants is flagged ``unregistered`` and only gets an
    informational hint.  Latin target matching uses terminology.term_spans
    only (no substring fallback); CJK literal fallback is kept for CJK text.
    """
    card = _decision_card(decision)
    variants = _normalized_variants(decision)
    target_text = "" if target is None else str(target)
    source_text = "" if source is None else str(source)
    if not variants:
        return _check_result(
            status=STATUS_UNCLEAR, source=source_text, target=target_text,
            segment_id=segment_id)
    matched = match(decision, source_text)
    targets = _unique_targets(variants)
    exception_target = (str(card.get("preferred_target") or "").strip()
                        if card.get("exception") else "")
    allowed_targets = list(targets)
    if exception_target and exception_target not in allowed_targets:
        allowed_targets.append(exception_target)
    hits = _registered_target_hits(allowed_targets, target_text)
    expected = matched["variant"] if matched["status"] == "matched" else None
    if exception_target:
        expected = exception_target
        matched = {"status": "matched", "variant": exception_target,
                   "cues": list(matched.get("cues") or [])}
    unregistered = bool(target_text.strip()) and not hits
    if matched["status"] == "matched" and expected:
        expected_key = expected.casefold()
        if any(hit.casefold() == expected_key for hit in hits):
            status = STATUS_CONFORMS
        else:
            status = STATUS_CONFLICTS
    else:
        status = STATUS_UNCLEAR
    return _check_result(
        status=status, match_result=matched, variant=expected,
        matched_targets=hits, registered_targets=allowed_targets,
        unregistered=unregistered, source=source_text, target=target_text,
        segment_id=segment_id)


def check_segments(decision: Any, pairs: Any, *,
                   indexes: Any = None) -> List[Dict[str, Any]]:
    """Evaluate each pair ``{source, target}`` and return per-segment checks."""
    if not isinstance(pairs, (list, tuple)):
        return []
    wanted = None if indexes is None else {int(index) for index in indexes}
    checks: List[Dict[str, Any]] = []
    for position, pair in enumerate(pairs):
        if wanted is not None and position not in wanted:
            continue
        if isinstance(pair, Mapping):
            source = pair.get("source") or ""
            target = pair.get("target") or ""
        elif isinstance(pair, (list, tuple)) and len(pair) >= 2:
            source, target = pair[0], pair[1]
        else:
            continue
        check = check_segment(decision, source, target, segment_id=position)
        check["index"] = position
        check["segment_index"] = position
        checks.append(check)
    return checks


def summarize_segment_checks(checks: Any) -> Dict[str, int]:
    counts = {STATUS_CONFORMS: 0, STATUS_CONFLICTS: 0, STATUS_UNCLEAR: 0}
    for check in checks or ():
        if isinstance(check, Mapping):
            status = str(check.get("status") or "")
            if status in counts:
                counts[status] += 1
    return counts
