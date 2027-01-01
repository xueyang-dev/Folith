"""What a working draft may contain while the formal delivery stays blocked.

A paragraph without a translation blocks the formal delivery, but it must not
keep the user from a working draft of everything else (#1020, #1229).  The
export check (:mod:`folith.application.working_export`) and the packaging step
(``core._delivery_asset_bundle``) both ask this module, so they cannot disagree.
"""
from __future__ import annotations

from typing import Any, Dict, List, Mapping, Sequence, Tuple

from folith import delivery

#: Label in front of a source paragraph that has no translation in the draft.
_LABELS = (
    (("简体", "zh-cn", "zh-hans"), "【未译】"),
    (("繁", "zh-tw", "zh-hant", "zh-hk"), "【未譯】"),
)
_DEFAULT_LABEL = "[Untranslated] "


def remaining_blockers(state: Dict[str, Any], validation: Mapping[str, Any],
                       ) -> Tuple[List[Any], List[Any]]:
    """Blocking ``(issues, findings)`` that a working draft still has to stop for."""
    def keep(items: Any, default: str) -> List[Any]:
        return [
            item for item in items or []
            if (item.get("severity") or default) == "blocking"
            and not delivery.is_untranslated_target_blocker(state, item)
        ]
    return (keep(validation.get("issues"), ""),
            keep(validation.get("blocking_findings"), ""))


def untranslated_segments(state: Mapping[str, Any]) -> List[int]:
    """1-based numbers of source paragraphs that have no translation."""
    return [
        index for index, pair in enumerate(state.get("pairs") or [], 1)
        if _is_untranslated(pair)
    ]


def format_segments(numbers: Sequence[int], limit: int = 12) -> str:
    """``[3, 4, 5, 9]`` as ``3–5、9``; long lists end with ``等``."""
    runs: List[List[int]] = []
    for number in numbers:
        if runs and number == runs[-1][1] + 1:
            runs[-1][1] = number
        else:
            runs.append([number, number])
    text = "、".join(str(a) if a == b else f"{a}–{b}" for a, b in runs[:limit])
    return text + (" 等" if len(runs) > limit else "")


def reader_state(state: Dict[str, Any], target_lang: str = "") -> Dict[str, Any]:
    """State for the reading formats: untranslated paragraphs show their source.

    Only documents that people read use this copy.  Translation memory, JSONL
    and evidence files keep the empty target, so a source sentence can never
    enter them as if it were a translation.  ``untranslated`` lets the export
    reports count these paragraphs although their target is filled in.
    """
    if not untranslated_segments(state):
        return state
    label = _label(str(state.get("target_lang") or target_lang or "简体中文"))
    return dict(state, pairs=[
        dict(pair, target=f"{label}{str(pair.get('source')).strip()}", untranslated=True)
        if _is_untranslated(pair) else pair
        for pair in state.get("pairs") or []
    ])


def _is_untranslated(pair: Any) -> bool:
    return (isinstance(pair, Mapping) and not pair.get("excluded")
            and bool(str(pair.get("source") or "").strip())
            and not str(pair.get("target") or "").strip())


def _label(target_lang: str) -> str:
    folded = target_lang.casefold()
    return next((label for keys, label in _LABELS
                 if any(key in folded for key in keys)), _DEFAULT_LABEL)
