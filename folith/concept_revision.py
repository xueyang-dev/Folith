"""概念决策之后的逐段预览与受控批量修订（issue #97）。

一次概念决策（#96）只回答"这个概念统一译成什么"；本模块回答"哪些段落
受影响、每段改成什么、哪些段落绝不碰"：

- **逐段 diff**：预览行携带 before/after 与命中的竞争译法，可追溯；
- **排除与例外**：调用方排除的段只标记不暂存；segment/section 例外段
  用例外译名；
- **人工保护**：``locked_protection`` 命中的段（人工确认/人工改写）只
  列入 ``protected``，绝不进批量；
- **禁止无上下文替换**：只有原文里出现该概念 surface form 的段落才进
  预览——不存在整书正则替换的入口；
- **写入走 #92 候选事务**：暂存（``core.stage_concept_revision``）只在
  一个事务里创建候选、不改正文；采用复用既有批量采用入口（基线门禁、
  每项可追溯、重复点击幂等）。

预览是纯函数，零模型调用。
"""
from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional, Sequence

from . import consistency
from . import concept_cards as cc
from . import contextual_terms
from . import terminology as _terminology
from . import translation_candidates as _cand

__all__ = ["preview_concept_revision"]


def _spelling(value: Any) -> str:
    return consistency.spelling(value)


def preview_concept_revision(
    card: Mapping[str, Any],
    records: Sequence[Mapping[str, Any]],
    pairs: Sequence[Mapping[str, Any]],
    decisions: Any = None,
    *,
    preferred_target: str = "",
    exclusions: Sequence[int] = (),
    known_forms: Sequence[str] = (),
    document_profile: Optional[Mapping[str, Any]] = None,
    sections: Optional[Sequence[Mapping[str, Any]]] = None,
) -> Dict[str, Any]:
    """一次概念决策的受影响段落预览（纯函数，不写任何状态）。

    ``card`` 来自 :func:`folith.concept_cards.build_concept_cards`；``decisions``
    是 ``state["concept_decisions"]``。``exclusions`` 是调用方（UI 逐段勾选）
    决定不参与本次批量的 segment 索引——这些段仍出现在 ``rows`` 里（带
    ``excluded: true``）供确认，但 ``stage`` 会跳过它们。

    ``known_forms`` 是任务中所有实体和词汇的已知译名（通过
    :func:`folith.consistency.collect_known_forms` 一次性收集），保护包含
    某个替换形式作为真子串的较长译名不被误改。当 ``known_forms`` 未提供时，
    自动从 ``records``（实体登记表）回退收集，以保持向后兼容。

    返回 ``{"preferred_target", "rows", "protected", "unclear", "unchanged",
    "reason"}``；上下文分译时 ``rows`` 只含单一命中且译文用了另一登记译名的
    可替换段，条件不明的段放 ``unclear``（不可勾选）；``reason`` 非空表示没有
    可执行的修订（keep_variants / 未决策 / 无竞争译法）。
    """
    decisions = cc.normalize_concept_decisions(decisions)
    result: Dict[str, Any] = {"preferred_target": "", "rows": [],
                              "protected": [], "unclear": [], "unchanged": 0,
                              "reason": ""}
    if decisions.get("disabled"):
        result["reason"] = "disabled"
        return result
    card = dict(card) if isinstance(card, Mapping) else {}
    hit = cc.decision_for_keys(decisions, card.get("member_keys") or [])
    contextual = bool(
        hit and isinstance(hit.get("contextual_variants"), (list, tuple))
        and hit.get("contextual_variants"))
    if hit and hit.get("keep_variants") and not contextual:
        # 文字游戏 / 多义 / 各自符合语境：概念级"保持原样"，无批量可言。
        result["reason"] = "keep_variants"
        return result
    if contextual:
        preferred = ""
        variants = []
    else:
        preferred = _spelling(preferred_target) or _spelling(
            (hit or {}).get("preferred_target")
            or (card.get("decision") or {}).get("preferred_target"))
        if not preferred:
            result["reason"] = "no_decision"
            return result
        result["preferred_target"] = preferred
        variants = [_spelling(option.get("target"))
                    for option in card.get("options") or []]
        if not variants:
            result["reason"] = "nothing_to_replace"
            return result

    members = [_spelling(form) for form in card.get("members") or [] if _spelling(form)]
    excluded = set(exclusions or ())
    profile = document_profile
    if profile is None and sections is not None:
        profile = {"sections": list(sections)}
    resolver = _terminology._concept_input(decisions) if contextual else None

    # Use caller-supplied known_forms (collected once per operation from the
    # full state via consistency.collect_known_forms).  Fall back to collecting
    # from records (entity registry only) for backward compatibility with
    # callers that have not yet been updated.
    if known_forms:
        all_known_forms: List[str] = list(known_forms)
    else:
        all_known_forms = []
        for rec in (records or []):
            pref = _spelling(rec.get("preferred_target"))
            if pref:
                all_known_forms.append(pref)
            for obs in rec.get("observations") or []:
                obs_t = _spelling(obs.get("target"))
                if obs_t:
                    all_known_forms.append(obs_t)

    rows: List[Dict[str, Any]] = []
    for index, pair in enumerate(pairs or []):
        if not isinstance(pair, Mapping) or pair.get("excluded"):
            continue
        source = str(pair.get("source") or "")
        # 无上下文替换的硬护栏：原文不含该概念的段一律不进批量。
        if not any(_terminology.term_matches(form, source) for form in members if form):
            continue
        protection = _cand.locked_protection(pair)
        if protection:
            result["protected"].append({"segment_index": index,
                                        "protection": list(protection)})
            continue
        target = str(pair.get("target") or "")
        exception = None
        if contextual:
            section_id = str(pair.get("section_id") or "").strip()
            if not section_id:
                section_id = _terminology._section_id_for_segment(
                    profile, None, index)
            segment_decision = hit
            if resolver is not None:
                decision_entry = {
                    "id": card.get("card_id") or "",
                    "source": members[0] if members else "",
                    "source_aliases": members[1:],
                }
                resolved = resolver.for_entry(
                    decision_entry, segment_id=index, section_id=section_id)
                if resolved is not None:
                    segment_decision = resolved
            exception = True if segment_decision.get("exception") else None
            check = contextual_terms.check_segment(
                segment_decision, source, target, segment_id=index)
            status = str(check.get("status") or "")
            if status == "unclear":
                result["unclear"].append({
                    "segment_index": index,
                    "segment_uid": str(pair.get(_cand.SEGMENT_UID_FIELD) or ""),
                    "source": source,
                    "before": target,
                    "after": "",
                    "status": status,
                    "label": str(check.get("label") or ""),
                    "cues": list(check.get("cues") or []),
                    "reason": str(check.get("reason") or ""),
                    "selectable": False,
                    "excluded": index in excluded,
                })
                continue
            if status != "conflicts" or check.get("unregistered"):
                continue
            replacement = _spelling(check.get("variant"))
            matched_old = [_spelling(name)
                           for name in check.get("matched_targets") or []
                           if _spelling(name)]
            matched_old = [name for name in dict.fromkeys(matched_old)
                           if name.casefold() != replacement.casefold()]
            if not replacement or not matched_old:
                continue
            variants_in_segment = matched_old
            matched = list(dict.fromkeys(matched_old))
        else:
            exception = next((item for item in (hit or {}).get("exceptions") or []
                              if item.get("scope") == f"segment:{index}"), None)
            replacement = _spelling(exception.get("target")) if exception else preferred
        if not replacement:
            continue
        if not contextual:
            # An exception can also change a segment already using the document's
            # preferred form; exclude the per-segment destination, not the global one.
            variants_in_segment = [v for v in variants
                                    if v.casefold() != replacement.casefold()]
            pattern = consistency.variant_pattern(variants_in_segment)
            if pattern is None:
                continue
            matched = list(dict.fromkeys(match.group()
                                         for match in pattern.finditer(target)))
            if not matched:
                continue
        # Build protected set: replacement target + any known form from the full
        # entity registry that (a) contains a variant as a proper substring AND
        # (b) is not itself one of the variants being replaced.
        # Condition (b) prevents e.g. "弗朗茨·卡夫卡" (a form to replace that
        # contains "卡夫卡") from being incorrectly shielded from replacement.
        variants_cf = {v.casefold() for v in variants_in_segment}
        protected = {replacement}
        for form in all_known_forms:
            if (form
                    and form.casefold() not in variants_cf
                    and any(v in form and v != form for v in variants_in_segment)):
                protected.add(form)
        after = consistency.safe_replace(target, variants_in_segment, replacement,
                                         protected)
        if after == target:
            result["unchanged"] += 1
            continue
        rows.append({
            "segment_index": index,
            "segment_uid": str(pair.get(_cand.SEGMENT_UID_FIELD) or ""),
            "source": source,
            "before": target,
            "after": after,
            "variants": sorted(set(matched)),
            "exception": exception is not None,
            "excluded": index in excluded,
        })
    rows.sort(key=lambda row: row["segment_index"])
    result["rows"] = rows
    result["protected"].sort(key=lambda item: item["segment_index"])
    result["unclear"].sort(key=lambda item: item["segment_index"])
    return result
