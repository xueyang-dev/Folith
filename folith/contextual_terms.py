"""Pure contextual-variant matching for concept decisions (#976).

``match(decision, source)`` answers which recorded contextual translation
variant a single source segment points to.  It is deliberately side-effect
free: no state/files, no model calls, and no neighbouring segments.

Word boundaries, case folding, controlled inflections and CJK matching come
from :mod:`folith.terminology` so contextual cues follow the same rules as the
existing glossary matcher.
"""
from __future__ import annotations

from typing import Any, Dict, List, Mapping, Tuple

from . import terminology

__all__ = ["match"]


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
