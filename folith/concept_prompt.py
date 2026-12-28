"""分译条件怎样写进提示词（#976）。只进提示词：不写术语表，不算锁定术语。

只对带 ``contextual_variants`` 的概念决策生效；没有时调用方拿到的文字与以前相同。
"""
from __future__ import annotations

import logging
from typing import Any, Callable, Dict, List, Sequence

from . import contextual_terms, terminology

#: 每个概念最多这么多字符；放不下就整条省略，不截半句。
MAX_CONCEPT_CHARS = 240

_LOG = logging.getLogger(__name__)


def matches(decision: Any, segments: Sequence[tuple]) -> List[Dict[str, Any]]:
    """``segments`` 是命中本概念的 ``(全局段号, 原文)``。"""
    return [{"segment_id": segment_id, **contextual_terms.match(decision, source)}
            for segment_id, source in segments]


def line(entry: Dict[str, Any]) -> str:
    """一个概念的提示词行，不含 ``- 词形`` 前缀。

    段落靠原文里的线索指认，不靠序号：拆批、缺段补译和修复时序号会变。
    """
    single: Dict[str, List[str]] = {}
    unclear = False
    for hit in entry.get("concept_matches") or []:
        if hit.get("status") == "matched":
            cues = single.setdefault(hit["variant"], [])
            cues.extend(cue for cue in hit.get("cues") or [] if cue not in cues)
        else:
            unclear = True
    parts = [f"只含「{'、'.join(cues)}」这类线索的段落倾向用「{target}」"
             for target, cues in single.items()]
    if unclear or not parts:
        choices = []
        for variant in entry.get("concept_contextual") or []:
            cues = "、".join(variant.get("context_cues") or [])
            choices.append(variant["target"] + (f"（线索：{cues}）" if cues else ""))
        parts.append(("其余" if parts else "") + "按语境选择：" + "／".join(choices))
    return "；".join(parts)


def render(entries: Sequence[Dict[str, Any]], *, include_ids: bool,
           room: int) -> List[str]:
    """按顺序写出放得下的概念行；``room`` 是术语段还剩的字符数。"""
    lines: List[str] = []
    for entry in entries:
        text = f"- {' / '.join(terminology.source_forms(entry))}：{line(entry)}"
        if include_ids:
            text += f"（ID: {entry['id']}）"
        if len(text) > MAX_CONCEPT_CHARS or len(text) + 1 > room:
            _LOG.warning("contextual variants omitted from prompt: concept %s (%d chars)",
                         entry.get("concept_card_id") or entry.get("id"), len(text))
            continue
        lines.append(text)
        room -= len(text) + 1
    return lines


def prompt_only_entries(cards: Dict[str, Any], segments: Sequence[str],
                        segment_ids: Sequence[int], covered: set) -> List[Dict[str, Any]]:
    """术语表里没有的概念：命中本批原文时补一条只进提示词的条目。"""
    added = []
    for card_id, decision in cards.items():
        keys = decision.get("member_keys") or []
        variants = decision.get("contextual_variants")
        adopted = "" if variants else (
            decision.get("adopted_from") and decision.get("preferred_target"))
        if not (variants or adopted) or covered.intersection(keys):
            continue
        matched_keys: List[str] = []
        hit_indexes: Dict[int, tuple] = {}
        for key in keys:
            key_hits = [(i, segment_ids[i], text) for i, text in enumerate(segments)
                        if terminology.term_matches(key, text)]
            if not key_hits:
                continue
            if key not in matched_keys:
                matched_keys.append(key)
            for local_index, seg_id, text in key_hits:
                hit_indexes.setdefault(local_index, (seg_id, text))
        if not matched_keys:
            continue
        hits = [hit_indexes[i] for i in sorted(hit_indexes)]
        source, aliases = matched_keys[0], matched_keys[1:]
        if adopted:
            # 沿用来的统一译名：术语表里没有这个词，也要让本任务用上。
            added.append({
                "id": f"concept:{card_id}", "source": source,
                "source_aliases": aliases,
                "target": adopted, "preferred": adopted, "forbidden": [], "note": "",
                "status": "locked", "behavior": "translate", "scope": "document"})
        else:
            added.append({
                "id": f"concept:{card_id}", "source": source,
                "source_aliases": aliases,
                "target": "", "preferred": "", "forbidden": [], "note": "",
                "status": "locked", "behavior": "translate", "scope": "document",
                "concept_card_id": card_id, "concept_keep_variants": True,
                "concept_contextual": decision["contextual_variants"],
                "concept_matches": matches(decision, hits)})
    return added


def retranslate_block(render_plain: Callable, glossary: list, decisions: Any,
                      source: str, index: int) -> str:
    """定点重译的术语段：有分译条件的概念改用与批量翻译相同的写法。"""
    concept = terminology._concept_input(decisions)
    if concept is None or concept.disabled:
        return render_plain(glossary)
    selected, _ids = terminology.select_glossary_for_segments(
        [source], glossary, segment_ids=[index], concept_decisions=concept)
    contextual = [e for e in selected if e.get("concept_contextual")
                  or str(e.get("id") or "").startswith("concept:")]
    if not contextual:
        return render_plain(glossary)
    keys = set().union(*(terminology._concept_keys(e) for e in contextual))
    plain = render_plain(
        [e for e in glossary if not keys & terminology._concept_keys(e)])
    block = terminology.glossary_block(contextual, include_ids=False)
    return "\n".join(part for part in (plain, block) if part)
