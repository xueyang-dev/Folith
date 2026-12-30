"""术语候选提取与相关术语选择。

- 分布式采样提取（覆盖首/中/尾），不再只截取前 10000 字符；
- 合并重复候选，记录术语出现的【所有】segment_id；
- 自动术语默认 status=candidate（不得自动 locked），证据标记为
  model_knowledge 且不允许伪造 URL；
- 根据 DocumentProfile / SectionProfile 附加 domain 与 scope；
- 解析失败可重试并保留 warning，绝不静默生成空术语并宣称成功。
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import unicodedata
import sys
import threading
from collections import Counter, OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Callable, Dict, Iterable, List, Optional, Protocol, Sequence, Tuple

from . import models
from . import script_leak
from . import terminology_variants as _terminology_variants
from .document_profile import _is_title_like_phrase, distributed_sample
from .request_control import get_request_controller as _get_request_controller


# ---------------- 匹配（词边界 + 大小写 + 短词防误命中）----------------

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")

# PDF 文字层常见的连字呈现形式（ﬀ/ﬁ/ﬂ/ﬃ/ﬄ/ﬅ/ﬆ）以及与 ASCII `-` 等价的
# Unicode 连字符/不换行连字符（‐/‑）。只在匹配时归一化，并保留回到原文字符下标的映射，
# 绝不改写持久化源文或用户数据。
_LIGATURE_MAP = {
    "\ufb00": "ff",
    "\ufb01": "fi",
    "\ufb02": "fl",
    "\ufb03": "ffi",
    "\ufb04": "ffl",
    "\ufb05": "st",
    "\ufb06": "st",
    "\u2010": "-",
    "\u2011": "-",
}
_LIGATURE_RE = re.compile("[\ufb00-\ufb06\u2010\u2011]")


def normalize_match_text(text: str) -> str:
    """展开 PDF 连字呈现形式与 Unicode 连字符，供术语匹配使用（不改写原文）。"""
    if not text or not _LIGATURE_RE.search(text):
        return text
    return _LIGATURE_RE.sub(lambda m: _LIGATURE_MAP[m.group(0)], text)


def _normalize_match_text_with_map(
        text: str) -> Tuple[str, Optional[List[int]], Optional[List[int]]]:
    """返回 ``(归一化文本, 原文起点表, 原文终点表)``；无需变换时返回 ``(text, None, None)``。"""
    if not text or not _LIGATURE_RE.search(text):
        return text, None, None
    out: List[str] = []
    starts: List[int] = []
    ends: List[int] = []
    for index, ch in enumerate(text):
        repl = _LIGATURE_MAP.get(ch)
        if repl is None:
            out.append(ch)
            starts.append(index)
            ends.append(index + 1)
        else:
            out.append(repl)
            for _ in repl:
                starts.append(index)
                ends.append(index + 1)
    return "".join(out), starts, ends


def _map_spans(spans: List[Tuple[int, int]],
               starts: Optional[List[int]],
               ends: Optional[List[int]]) -> List[Tuple[int, int]]:
    if not spans or starts is None or ends is None:
        return spans
    return [(starts[s], ends[e - 1]) for s, e in spans if s < e]

# ---------------- CJK 最长匹配优先（#676 / OC-281） ----------------
#
# 中文没有空格；通用前后缀表会误伤正常句子（如「在霍格沃茨学习」「哈利家」
# 「伦敦市中心」）。这里只在「更长的那个词本身也是术语表里的术语」时跳过较短
# 术语：术语表有「大模型」时，「大模型」处不再算「模型」命中；术语表没有
# 「大模型」时「模型」照旧按子串命中。英文单词边界逻辑完全不变。

def _raw_cjk_spans(term: str, text: str) -> List[Tuple[int, int]]:
    """CJK 字面出现的非重叠区间（无术语表上下文时的基础匹配）。"""
    if not term or not text:
        return []
    spans: List[Tuple[int, int]] = []
    start = 0
    step = max(1, len(term))
    while True:
        index = text.find(term, start)
        if index < 0:
            return spans
        spans.append((index, index + len(term)))
        start = index + step


def _cjk_span_covered(span: Tuple[int, int],
                      outer_spans: Sequence[Tuple[int, int]]) -> bool:
    start, end = span
    for outer_start, outer_end in outer_spans:
        if outer_start <= start and outer_end >= end \
                and (outer_start < start or outer_end > end):
            return True
    return False


def _cjk_spans(term: str, text: str, *,
               known_terms: Optional[Iterable[str]] = None,
               matcher: Optional["CompiledGlossary"] = None) -> List[Tuple[int, int]]:
    """CJK 术语出现区间；known_terms/matcher 存在时按最长匹配优先过滤。"""
    if not term or not text:
        return []
    if matcher is not None and hasattr(matcher, "cjk_spans"):
        return matcher.cjk_spans(term, text)
    spans = _raw_cjk_spans(term, text)
    if not spans or not known_terms:
        return spans
    longer = [other for other in known_terms
              if other and other != term and len(other) > len(term)
              and term in other]
    if not longer:
        return spans
    outer_spans: List[Tuple[int, int]] = []
    for other in longer:
        if other in text:
            outer_spans.extend(_raw_cjk_spans(other, text))
    if not outer_spans:
        return spans
    return [span for span in spans
            if not _cjk_span_covered(span, outer_spans)]


def _cjk_matches(term: str, text: str, *,
                 known_terms: Optional[Iterable[str]] = None,
                 matcher: Optional["CompiledGlossary"] = None) -> bool:
    if not term or not text:
        return False
    return bool(_cjk_spans(term, text, known_terms=known_terms, matcher=matcher))


# ---------------- 概念决策解析（#676 / OC-278） ----------------
#
# concept_cards.decision_for_form() 是概念决策的唯一语义入口；翻译注入与术语 QA
# 复用同一份决策（含 segment/section 例外与 keep_variants），而不是另建真相。
# 这里缓存一次归一化后的 member_keys 索引，避免在万段任务的每段/每条术语上
# 重复归一化整张决策表。concept_cards 在函数内延迟导入以避开
# terminology -> concept_cards -> consistency -> terminology 的循环导入。

def _concept_keys(entry: Mapping[str, Any]) -> set:
    from . import terminology_variants as _tv
    keys = set()
    for form in [entry.get("source"), *(entry.get("source_aliases") or [])]:
        text = str(form or "").strip()
        if not text:
            continue
        keys.add(_tv.casefold_key(text))
        keys.add(_tv.punct_key(text))
    keys.discard("")
    return keys


class _ConceptDecisions:
    """归一化概念决策 + member_key 索引（纯只读）。"""

    def __init__(self, raw: Any):
        from . import concept_cards as _cc
        if isinstance(raw, Mapping) and "concept_decisions" in raw \
                and "cards" not in raw:
            raw = raw.get("concept_decisions")
        self.decisions = _cc.normalize_concept_decisions(raw)
        self.disabled = bool(self.decisions.get("disabled"))
        self.by_key: Dict[str, List[str]] = {}
        self._order: Dict[str, int] = {}
        self._entry_keys_cache: Dict[tuple, set] = {}
        if not self.disabled:
            for order, (entry_id, entry) in enumerate(self.decisions["cards"].items()):
                self._order[entry_id] = order
                for key in entry.get("member_keys") or []:
                    self.by_key.setdefault(key, []).append(entry_id)

    def for_keys(self, keys: Iterable[str], *, segment_id: Any = None,
                 section_id: Any = None) -> Optional[Dict[str, Any]]:
        if self.disabled:
            return None
        probe = {str(key) for key in keys or () if str(key or "").strip()}
        if not probe:
            return None
        candidate_ids = set()
        for key in probe:
            candidate_ids.update(self.by_key.get(key, ()))
        if not candidate_ids:
            return None
        best = None
        best_id = None
        best_overlap = 0
        for entry_id in sorted(candidate_ids, key=lambda item: self._order.get(item, 0)):
            entry = self.decisions["cards"].get(entry_id)
            if entry is None:
                continue
            overlap = len(probe & set(entry.get("member_keys") or []))
            if overlap > best_overlap:
                best, best_id, best_overlap = entry, entry_id, overlap
        if best is None:
            return None
        scopes = []
        if segment_id is not None:
            scopes.append(f"segment:{segment_id}")
        if section_id not in (None, ""):
            scopes.append(f"section:{section_id}")
        for scope in scopes:
            for exception in best.get("exceptions") or []:
                if exception.get("scope") == scope:
                    return {**best, "card_id": best_id,
                            "preferred_target": exception.get("target") or "",
                            "exception": True, "exception_scope": scope,
                            "exception_note": exception.get("note") or ""}
        return {**best, "card_id": best_id, "exception": False}

    def for_entry(self, entry: Mapping[str, Any], *, segment_id: Any = None,
                  section_id: Any = None) -> Optional[Dict[str, Any]]:
        cache_key = (entry.get("id"), entry.get("source"),
                     tuple(entry.get("source_aliases") or ()))
        keys = self._entry_keys_cache.get(cache_key)
        if keys is None:
            keys = _concept_keys(entry)
            self._entry_keys_cache[cache_key] = keys
        return self.for_keys(keys, segment_id=segment_id, section_id=section_id)


def _concept_input(concept_decisions: Any = None, state: Any = None
                   ) -> Optional[_ConceptDecisions]:
    if concept_decisions is None and isinstance(state, Mapping):
        concept_decisions = state.get("concept_decisions")
    if concept_decisions is None:
        return None
    if isinstance(concept_decisions, _ConceptDecisions):
        return concept_decisions
    return _ConceptDecisions(concept_decisions)


def _section_id_for_segment(document_profile: Any, section_profile: Any,
                            segment_id: Any) -> str:
    """返回全局段号所属的 section_id（画像优先，其次批次 section_profile）。"""
    try:
        position = int(segment_id)
    except (TypeError, ValueError):
        position = None
    if isinstance(document_profile, Mapping):
        for section in document_profile.get("sections") or []:
            if not isinstance(section, Mapping):
                continue
            try:
                start = int(section.get("start_segment"))
                end = int(section.get("end_segment"))
            except (TypeError, ValueError):
                continue
            if position is not None and start <= position <= end:
                return str(section.get("section_id") or section.get("topic") or "")
    if isinstance(section_profile, Mapping):
        sec_id = str(section_profile.get("section_id") or "")
        if not sec_id:
            return ""
        try:
            start = section_profile.get("start_segment")
            end = section_profile.get("end_segment")
            if start is not None and end is not None and position is not None \
                    and not (int(start) <= position <= int(end)):
                return ""
        except (TypeError, ValueError):
            pass
        return sec_id
    return ""


def _form_spans(form: str, text: str,
                matcher: Optional["CompiledGlossary"] = None) -> List[Tuple[int, int]]:
    form = str(form or "").strip()
    if not form or not text:
        return []
    if _CJK_RE.search(form):
        return _cjk_spans(form, text, matcher=matcher)
    if matcher is not None:
        return matcher.spans(form, text)
    return _term_morph_spans(form, text)


def _count_union_spans(forms: Iterable[str], text: str,
                       matcher: Optional["CompiledGlossary"] = None) -> int:
    intervals: List[Tuple[int, int]] = []
    for form in forms:
        intervals.extend(_form_spans(form, text, matcher))
    if not intervals:
        return 0
    intervals.sort()
    count = 0
    current_end = intervals[0][1]
    for start, end in intervals[1:]:
        if start < current_end:          # 重叠（同一词形的不同形态），合并
            if end > current_end:
                current_end = end
        else:
            count += 1
            current_end = end
    return count + 1


def _count_entry_source(entry: Mapping[str, Any], text: str,
                        matcher: Optional["CompiledGlossary"] = None) -> int:
    if not text:
        return 0
    return _count_union_spans(source_forms(entry), text, matcher)


def _count_preferred(term: str, text: str,
                     matcher: Optional["CompiledGlossary"] = None) -> int:
    if not term or not text:
        return 0
    if _CJK_RE.search(term):
        return len(_cjk_spans(term, text, matcher=matcher))
    return _count_union_spans([term], text, matcher)


def _apply_concept_decision(entry: Mapping[str, Any],
                            concept: _ConceptDecisions,
                            local_segments: Iterable[int],
                            segment_ids: Optional[Sequence[int]],
                            document_profile: Any,
                            section_profile: Any,
                            segments: Sequence[str] = ()) -> Dict[str, Any]:
    """给选中的条目附上概念决策（首选译名 / 例外 / keep_variants）。"""
    keys = _concept_keys(entry)
    document_decision = concept.for_keys(keys)
    if document_decision is None:
        return dict(entry)
    item = dict(entry)
    card_id = str(document_decision.get("card_id") or "")
    note = str(document_decision.get("note") or "").strip()
    if document_decision.get("keep_variants"):
        item["concept_keep_variants"] = True
        if document_decision.get("contextual_variants"):
            from . import concept_prompt
            item["concept_contextual"] = document_decision["contextual_variants"]
            item["concept_matches"] = concept_prompt.matches(document_decision, [
                (segment_ids[i] if segment_ids is not None else i, segments[i])
                for i in local_segments if i < len(segments)])
        if card_id:
            item["concept_card_id"] = card_id
        if note:
            item["concept_note"] = note
        return item
    preferred = str(document_decision.get("preferred_target") or "").strip()
    if preferred:
        item["preferred"] = preferred
        item["target"] = preferred
    exceptions = []
    quoted: Dict[int, str] = {}
    for local_index in local_segments:
        global_id = (segment_ids[local_index]
                     if segment_ids is not None and local_index < len(segment_ids)
                     else local_index)
        section_id = _section_id_for_segment(
            document_profile, section_profile, global_id)
        decision = concept.for_keys(keys, segment_id=global_id,
                                    section_id=section_id)
        if decision and decision.get("exception"):
            target = str(decision.get("preferred_target") or "").strip()
            if target:
                if local_index < len(segments):
                    quoted[global_id] = segments[local_index]
                exceptions.append({
                    "segment_id": global_id,
                    "scope": str(decision.get("exception_scope") or ""),
                    "target": target,
                    "note": str(decision.get("exception_note")
                                or decision.get("note") or "").strip(),
                })
    if exceptions:
        item["concept_exceptions"] = exceptions
        item["concept_exception_sources"] = quoted
        item["concept_hit_count"] = len(local_segments)
    if preferred or exceptions:
        if card_id:
            item["concept_card_id"] = card_id
        if note:
            item["concept_note"] = note
    return item

#: 已编译的词边界模式。条目身份 = 术语原文，模式完全由它决定，因此缓存是纯函数
#: 备忘录，不改变任何语义。
#:
#: 为什么需要它：`re` 模块自带的模式缓存只有 512 条，而一次任务里同一个术语会被
#: 反复匹配（术语表 × 每个段落 × 每个检查点）。超过 512 个不同术语之后，**每次调用
#: 都重新编译**——实测 1000 条术语时单次匹配 ~68µs、100 条时 ~15µs（见
#: `docs/translation-setup-hotpath-audit.md`）。
#: 上限固定，不随文档或术语表增长，因此不会引入新的无界内存。
#:
#: ⚠️ **Phase 8 起它是 fallback，不再是主路径的性能保证。** 它是「按 term 键控 +
#: 固定容量」的缓存，而真实工作集是**整张术语表**（无上界）。一旦
#: `unique_patterns > _TERM_PATTERN_CACHE_MAX`，每次 glossary 扫描都会把它冲干净、
#: 每个 pattern 每轮重编译一次（实测 G=4096 → 1.00 compiles/pattern，G=4097 → 3.00，
#: 一个 term 之差 CPU +178%，见 `docs/terminology-pattern-scaling.md` §2）。
#: 主 translation / review 路径请用 `CompiledGlossary`：它是**按 glossary 内容修订号
#: 键控**的，容量与术语表同阶（O(G)），因此「每个 revision 每个 unique pattern 只编译
#: 一次」。本缓存继续服务 ad-hoc / 单发调用与向后兼容路径。
_TERM_PATTERN_CACHE: "OrderedDict[tuple, re.Pattern[str]]" = OrderedDict()
_TERM_PATTERN_CACHE_MAX = 4096
_TERM_PATTERN_LOCK = threading.Lock()


def _cache_term_pattern(key: tuple, pattern: "re.Pattern[str]") -> "re.Pattern[str]":
    with _TERM_PATTERN_LOCK:
        _TERM_PATTERN_CACHE[key] = pattern
        while len(_TERM_PATTERN_CACHE) > _TERM_PATTERN_CACHE_MAX:
            _TERM_PATTERN_CACHE.popitem(last=False)
    return pattern


def _term_pattern(term: str) -> "re.Pattern[str]":
    """返回术语的精确词边界模式（大小写不敏感 + 字母数字边界）。"""
    cache_key = ("exact", term)
    cached = _TERM_PATTERN_CACHE.get(cache_key)
    if cached is not None:
        return cached
    pattern = re.compile(
        r"(?<![A-Za-z0-9_])" + re.escape(term) + r"(?![A-Za-z0-9_])",
        re.IGNORECASE)
    return _cache_term_pattern(cache_key, pattern)


def _proper_case_term(term: str) -> bool:
    """术语源词是否以大写字母开头（专名/首字母大写）。

    这类术语的受控屈折/所有格变体只按生成时的大小写形态命中，避免
    ``Violet`` 误命中普通小写 ``violets``；基形本身保持历史大小写不敏感。
    """
    stripped = str(term or "").strip()
    return bool(stripped) and stripped[0].isupper()


def _morph_pattern_source(term: str, forms: Iterable[str]) -> str:
    """构造受控词形 alternation：基形保持原词界，屈折变体额外排除连字符粘连。

    对以大写字母开头的术语，非基形变体分支关闭 IGNORECASE：``Violets`` /
    ``Violet's`` 可命中，但小写 ``violets`` / ``violet's`` 不命中。
    """
    term_key = str(term or "").strip().casefold()
    form_list = sorted(dict.fromkeys(str(f or "") for f in forms if str(f or "")),
                       key=lambda value: (-len(value), value))
    proper_case = _proper_case_term(term)
    has_possessive = any(form.endswith(("'s", "’s")) for form in form_list)
    branches: List[str] = []
    for form in form_list:
        escaped = re.escape(form)
        if form.casefold() == term_key:
            branch = (r"(?<![A-Za-z0-9_])" + escaped
                      + r"(?![A-Za-z0-9_])")
            if has_possessive:
                # Don't let the case-insensitive base branch claim the prefix
                # of a possessive whose capitalisation must match a variant.
                branch += r"(?![’']s(?![A-Za-z0-9_]))"
            branches.append(branch)
        else:
            branch = (r"(?<![A-Za-z0-9_-])" + escaped
                      + r"(?![A-Za-z0-9_-])")
            if proper_case:
                branch = r"(?-i:" + branch + r")"
            branches.append(branch)
    if not branches:
        return r"(?![\s\S])"
    if len(branches) == 1:
        return branches[0]
    return "(?:" + "|".join(branches) + ")"


def _term_morph_pattern_source(term: str) -> str:
    """非 CJK 术语的受控词形 alternation 模式（最长词形优先）。"""
    norm = normalize_match_text(term)
    if _CJK_RE.search(norm):
        return r"(?<![A-Za-z0-9_])" + re.escape(norm) + r"(?![A-Za-z0-9_])"
    return _morph_pattern_source(norm, morphological_source_forms(norm))


def _term_morph_pattern(term: str) -> "re.Pattern[str]":
    """返回术语的受控词形模式（含复数/所有格/-ed/-ing，大小写不敏感）。"""
    norm = normalize_match_text(term)
    cache_key = ("morph", norm)
    cached = _TERM_PATTERN_CACHE.get(cache_key)
    if cached is not None:
        return cached
    pattern = re.compile(_term_morph_pattern_source(norm), re.IGNORECASE)
    return _cache_term_pattern(cache_key, pattern)


def _name_instead_of_acronym(term, text, start, end):
    # Ai Weiwei vs AI. Preserve normal case-insensitive matching elsewhere.
    return (term.isascii() and term.isalpha() and term.isupper() and len(term) >= 2
            and text[start:end].istitle() and _NAME_PART.match(text, end))


_NAME_PART = re.compile(r"[ \t]+[A-Z][a-z]+\b")


def _pattern_morph_spans(pattern: "re.Pattern[str]", term: str, text: str,
                         exact_forms: Optional[Iterable[str]] = None
                         ) -> List[Tuple[int, int]]:
    """按最长/精确优先过滤：变体命中若正是其他术语的精确词形则跳过。"""
    norm_term = normalize_match_text(str(term or "").strip())
    term_key = norm_term.casefold()
    norm_text, starts, ends = _normalize_match_text_with_map(text)
    exact = None
    spans: List[Tuple[int, int]] = []
    for match in pattern.finditer(norm_text):
        if _name_instead_of_acronym(norm_term, norm_text, match.start(), match.end()):
            continue
        matched_key = match.group(0).casefold()
        if matched_key != term_key:
            if exact is None:
                exact = ({normalize_match_text(str(form).strip()).casefold()
                          for form in exact_forms or ()
                          if str(form or "").strip()} if exact_forms else set())
            if matched_key in exact:
                continue
        spans.append((match.start(), match.end()))
    return _map_spans(spans, starts, ends)


def _term_morph_spans(term: str, text: str,
                      exact_forms: Optional[Iterable[str]] = None
                      ) -> List[Tuple[int, int]]:
    if not term or not text:
        return []
    return _pattern_morph_spans(_term_morph_pattern(term), term, text, exact_forms)


def term_pattern_cache_info() -> Dict[str, int]:
    """缓存规模（测试与审计用；不参与匹配逻辑）。"""
    return {"size": len(_TERM_PATTERN_CACHE), "max": _TERM_PATTERN_CACHE_MAX}


def reset_term_pattern_cache() -> None:
    """清空模式缓存（测试用；匹配结果与缓存无关）。"""
    with _TERM_PATTERN_LOCK:
        _TERM_PATTERN_CACHE.clear()


#: 指称类型（用法）维度。同一源文形态可能既是作品名（译名带书名号），又是
#: 普通概念/普通词（译名不带书名号）；匹配原文时必须按用法区分，不能把所有
#: 大小写/带号形态合并成同一处命中（issue #866）。
USAGE_WORK_TITLE = "work_title"
USAGE_PLAIN = "plain"
_WORK_TITLE_USAGES = frozenset({USAGE_WORK_TITLE, "title", "work", "book"})
_PLAIN_USAGES = frozenset({USAGE_PLAIN, "plain", "concept", "ordinary", "non_title"})

_WORK_TITLE_TARGET_RE = re.compile(r"[《》〈〉『』]")
_TITLE_MARK_PAIRS = {"《": "》", "〈": "〉", "『": "』"}
_QUOTE_MARK_PAIRS = {
    "《": "》", "〈": "〉", "『": "』", "「": "」", "“": "”", "‘": "’",
    "\"": "\"", "'": "'",
}


def has_title_marks(value: Any) -> bool:
    """译名/文本是否带书名号（作品名级形态）。"""
    return bool(_WORK_TITLE_TARGET_RE.search(str(value or "")))


def title_marked_span(text: str, start: int, end: int) -> bool:
    """``text[start:end]`` 是否被书名号直接包裹（允许内部/外部空白）。"""
    text = text or ""
    left = text[:max(0, int(start))].rstrip()
    right = text[min(len(text), int(end)):].lstrip()
    if not left or not right:
        return False
    return _TITLE_MARK_PAIRS.get(left[-1]) == right[0]


def _quoted_span(text: str, start: int, end: int) -> bool:
    text = text or ""
    left = text[:max(0, int(start))].rstrip()
    right = text[min(len(text), int(end)):].lstrip()
    if not left or not right:
        return False
    return _QUOTE_MARK_PAIRS.get(left[-1]) == right[0]


def _usage_kind(usage: Optional[str]) -> Optional[str]:
    if usage is None:
        return None
    value = str(usage).strip().lower()
    if value in _WORK_TITLE_USAGES:
        return USAGE_WORK_TITLE
    if value in _PLAIN_USAGES:
        return USAGE_PLAIN
    return None


def _title_usage_match(form: str, matched: str, text: str,
                       start: int, end: int) -> bool:
    if _CJK_RE.search(form):
        return title_marked_span(text, start, end) or _quoted_span(text, start, end)
    if _title_case_surface(form, matched):
        return True
    return title_marked_span(text, start, end) or _quoted_span(text, start, end)


def _plain_usage_match(form: str, matched: str, text: str,
                       start: int, end: int) -> bool:
    if title_marked_span(text, start, end):
        return False
    if _CJK_RE.search(form):
        return True
    if any(ch.isupper() for ch in form):
        return not _title_case_surface(form, matched)
    return not (matched != form and any(ch.isupper() for ch in matched))


def _usage_match_spans(term: str, text: str, usage: str, *,
                       known_terms: Optional[Iterable[str]] = None,
                       matcher: Optional["CompiledGlossary"] = None):
    if _CJK_RE.search(term):
        for start, end in _cjk_spans(term, text, known_terms=known_terms,
                                     matcher=matcher):
            yield start, end, term
        return
    if matcher is not None:
        spans = matcher.spans(term, text)
    else:
        spans = _term_morph_spans(term, text, exact_forms=known_terms)
    for start, end in spans:
        yield start, end, text[start:end]


def term_matches(term: str, text: str, *, usage: Optional[str] = None,
                 known_terms: Optional[Iterable[str]] = None,
                 matcher: Optional["CompiledGlossary"] = None) -> bool:
    """术语是否出现在文本中。

    - CJK 术语：字面出现；传入 ``known_terms`` / ``matcher`` 时按最长匹配优先
      跳过落在更长术语词内的短术语（如术语表含「大模型」时「模型」不命中「大模型」）；
    - ASCII/混合术语：大小写不敏感 + 字母数字边界（"AI" 不会误命中
      "MAIN" / "MTI" 中的 "MT"）。

    ``usage`` 可选区分同形异指（issue #866）：``"work_title"`` 只认作品名
    用法（标题大小写变体或书名号/引号包裹，排除普通小写 ``poetry``）；
    ``"plain"`` 只认概念/普通用法（排除作品名形态）。不传时保持历史的
    大小写不敏感语义。
    """
    term = (term or "").strip()
    text = text or ""
    if not term or not text:
        return False
    kind = _usage_kind(usage)
    if kind is None:
        if _CJK_RE.search(term):
            return _cjk_matches(term, text, known_terms=known_terms,
                                matcher=matcher)
        if matcher is not None:
            return bool(matcher.spans(term, text))
        return bool(_term_morph_spans(term, text, exact_forms=known_terms))
    check = _title_usage_match if kind == USAGE_WORK_TITLE else _plain_usage_match
    return any(check(term, matched, text, start, end)
               for start, end, matched in _usage_match_spans(
                   term, text, kind, known_terms=known_terms, matcher=matcher))


#: 英文代词、限定词与助动词。它们的译法取决于每一句的指代对象（例如 He 指上帝时译
#: 「祂」，指普通男性时译「他」），绝不能作为跨批次一致性的“术语”或“实体”传播：
#: term_matches 不区分大小写，一个 He→祂 的观察会命中全书每个 he。
_FUNCTION_WORDS = frozenset("""
i me my mine myself we us our ours ourselves you your yours yourself yourselves
he him his himself she her hers herself it its itself they them their theirs
themselves one oneself thee thou thy thine ye who whom whose which what that
this these those a an the s d ll m re ve t am is are was were be been being
have has had do does did will would shall should can could may might must
""".split())

_FUNCTION_WORD_SPLIT_RE = re.compile(r"[\s'’‘`\-]+")


def is_function_word_expression(text: str) -> bool:
    """True when ``text`` consists only of pronouns/determiners/auxiliaries.

    Covers contractions such as ``He’d`` or ``she's``.  Phrases containing any
    content word (``His seed``, ``the Lord``) are not function-word expressions.
    """
    value = str(text or "").strip().strip("\"“”‘’'.,;:!?()[]")
    if not value or _CJK_RE.search(value):
        return False
    tokens = [token for token in _FUNCTION_WORD_SPLIT_RE.split(value.casefold())
              if token]
    return bool(tokens) and all(token in _FUNCTION_WORDS for token in tokens)


def term_spans(term: str, text: str, *, usage: Optional[str] = None,
               known_terms: Optional[Iterable[str]] = None,
               matcher: Optional["CompiledGlossary"] = None) -> List[Tuple[int, int]]:
    """Return display spans using exactly the same boundaries as term_matches."""
    term = (term or '').strip()
    text = text or ''
    if not term or not text:
        return []
    kind = _usage_kind(usage)
    if kind is not None:
        check = _title_usage_match if kind == USAGE_WORK_TITLE else _plain_usage_match
        return [(start, end)
                for start, end, matched in _usage_match_spans(
                    term, text, kind, known_terms=known_terms, matcher=matcher)
                if check(term, matched, text, start, end)]
    if _CJK_RE.search(term):
        return _cjk_spans(term, text, known_terms=known_terms, matcher=matcher)
    if matcher is not None:
        return matcher.spans(term, text)
    return _term_forward_morph_spans(term, text, exact_forms=known_terms)


_MORPH_STOPWORDS = _FUNCTION_WORDS | frozenset("""
of in on to for at by from with and or but nor not so yet if as than then
too very just also here there out up down off over into onto about after before
all any both each few more most much some such other only when where why how
""".split())

_ARTICLE_PREFIX_RE = re.compile(r"^(?:the|an|a)\s+(.+)$", re.IGNORECASE)
_TRAILING_LATIN_WORD_RE = re.compile(r"^(.*[\s\-]|)([A-Za-z]+)$")
_TRAILING_POSSESSIVE_RE = re.compile(r"^(.*[\s\-]|)([A-Za-z]+)['’]s$", re.IGNORECASE)
_OF_HEAD_PHRASE_RE = re.compile(r"^([A-Za-z]{3,})\s+(of\s+.+)$", re.IGNORECASE)
_SEP_TOGGLE_RE = re.compile(r"([A-Za-z]+)([ \t]+|-)([A-Za-z]+)")


def _hyphen_space_variants(form: str) -> List[str]:
    """为多词拉丁复合术语生成受控的空格 <-> 连字符变体（绝不删除连字符）。

    仅在分隔符两侧都是符合词形规则的实义词（长度 >= 3、非停用词、非短全大写缩写）
    时切换（如 ``means test`` <-> ``means-test``、``means-testing`` <-> ``means testing``）；
    ``the AI``、``re-cover``、``a-b`` 均不被改写。最多切换 2 处分隔符以防组合膨胀。
    """
    if not form or _CJK_RE.search(form):
        return []
    matches = []
    pos = 0
    while True:
        m = _SEP_TOGGLE_RE.search(form, pos)
        if not m:
            break
        left, sep, right = m.group(1), m.group(2), m.group(3)
        if _eligible_latin_word(left) and _eligible_latin_word(right):
            matches.append((m.start(2), m.end(2), sep))
        pos = m.start(3)
    if not matches or len(matches) > 2:
        return []
    variants = [""]
    cursor = 0
    for start, end, sep in matches:
        prefix = form[cursor:start]
        alt = "-" if sep != "-" else " "
        variants = [v + prefix + s for v in variants for s in (sep, alt)]
        cursor = end
    suffix = form[cursor:]
    return [v + suffix for v in variants if v + suffix != form]


def _latin_noun_number_variants(word: str) -> List[str]:
    """仅做规则名词单复数互推（供 ``<head> of <tail>`` 使用，不生成 -ed/-ing）。"""
    if not _eligible_latin_word(word):
        return []
    lw = word.lower()
    if lw.endswith("s"):
        if lw.endswith(("ss", "us", "is")):
            return [f"{word}{'ES' if word.isupper() else 'es'}"] if lw.endswith("ss") else []
        if lw.endswith("ies") and len(word) >= 4 and lw[-4] not in "aeiou":
            singular = word[:-3] + ("Y" if word.isupper() else "y")
        elif lw.endswith(("shes", "ches", "xes", "zes", "sses")) and len(word) - 2 >= 3:
            singular = word[:-2]
        elif len(word) - 1 >= 3:
            singular = word[:-1]
        else:
            return []
        return [singular] if singular and _eligible_latin_word(singular) else []
    if lw.endswith("y") and len(word) >= 3 and lw[-2] not in "aeiou":
        return [word[:-1] + ("IES" if word.isupper() else "ies")]
    if lw.endswith(("sh", "ch", "x", "z")):
        return [word + ("ES" if word.isupper() else "es")]
    return [word + ("S" if word.isupper() else "s")]


def _is_morph_stopword_phrase(text: str) -> bool:
    value = str(text or "").strip().strip("\"“”‘’'.,;:!?()[]")
    if not value or _CJK_RE.search(value):
        return False
    tokens = [token for token in _FUNCTION_WORD_SPLIT_RE.split(value.casefold())
              if token]
    return bool(tokens) and all(token in _MORPH_STOPWORDS for token in tokens)


def _eligible_latin_word(word: str) -> bool:
    """允许生成规则复数/所有格变体的拉丁词：长度 >= 3，非短全大写缩写，非停用词。"""
    if len(word) < 3:
        return False
    if word.isupper() and len(word) <= 3:
        return False
    return word.casefold() not in _MORPH_STOPWORDS


def _surface_variant_case(word: str, variant_key: str) -> str:
    if word.isupper():
        return variant_key.upper()
    if word[:1].isupper() and word[1:].islower():
        return variant_key.capitalize()
    return variant_key


#: 词根以这些辅音组合收尾时，-ing/-ed 前没有脱落 e（testing -> test，不是 teste）。
_NO_DROPPED_E_ENDINGS = (
    "ll", "ss", "nk", "rk", "sk", "ld", "lt", "rt", "nt", "nd", "rn", "rm",
    "lk", "ck", "ff", "rd", "rl", "sh", "est")


def _inflection_word_variants(prefix: str, word: str) -> List[str]:
    """受控 -ed/-ing 词形（复用 terminology_variants 的封闭规则，不做词干猜测）。"""
    if not _eligible_latin_word(word):
        return []
    key = word.casefold()
    already_inflected = False
    bases: set = set()
    e_bases: List[str] = []
    for suffix, cut in (("ing", 3), ("ed", 2)):
        if key.endswith(suffix) and len(key) > cut + 1:
            stem = key[:-cut]
            if len(stem) >= 3 and _eligible_latin_word(stem) \
                    and key in _terminology_variants.inflection_variants(stem):
                bases.add(stem)
                already_inflected = True
            # e 脱落（making -> make、consuming -> consume）。例外见
            # _NO_DROPPED_E_ENDINGS。
            e_stem = stem + "e"
            if (_eligible_latin_word(e_stem)
                    and not stem.endswith(_NO_DROPPED_E_ENDINGS)):
                e_bases.append(e_stem)
    if not bases:
        bases.add(key)
    variants: List[str] = []
    for base_key in bases:
        for variant_key in _terminology_variants.inflection_variants(base_key):
            if variant_key == key:
                continue
            variants.append(prefix + _surface_variant_case(word, variant_key))
        if already_inflected and base_key != key:
            variants.append(prefix + _surface_variant_case(word, base_key))
            # 当输入本身是动名词/过去分词（如 means testing）时，同步给出基形的规则复数（means tests）。
            for num_var in _latin_noun_number_variants(base_key):
                variants.append(prefix + _surface_variant_case(word, num_var))
    for base_key in e_bases:
        for variant_key in (base_key, base_key + "s", base_key + "d", base_key[:-1] + "ing"):
            if variant_key != key:
                variants.append(prefix + _surface_variant_case(word, variant_key))
    return variants


def _is_inflected_word(key: str) -> bool:
    """词尾 -ing/-ed 是否真是屈折（sing、bring、need 不是）。"""
    for suffix in ("ing", "ed"):
        stem = key[:-len(suffix)]
        if key.endswith(suffix) and len(stem) >= 3 and re.search(r"[aeiouy]", stem):
            return True
    return False


def _forward_morph_forms(term: str) -> List[str]:
    """仅由术语正向生成的受控词形（供展示高亮/兼容路径，不做逆向词干剥离）。"""
    base = normalize_match_text(str(term or "").strip())
    if not base or _CJK_RE.search(base):
        return [base] if base else []
    forms: List[str] = [base]
    word_match = _TRAILING_LATIN_WORD_RE.match(base)
    if word_match:
        prefix, word = word_match.group(1), word_match.group(2)
        if _eligible_latin_word(word):
            lw = word.lower()
            if lw.endswith("y") and len(word) >= 3 and lw[-2] not in "aeiou":
                plural = word[:-1] + ("IES" if word.isupper() else "ies")
            elif lw.endswith(("s", "sh", "ch", "x", "z")):
                plural = word + ("ES" if word.isupper() else "es")
            else:
                plural = word + ("S" if word.isupper() else "s")
            forms.append(f"{prefix}{plural}")
            forms.append(f"{prefix}{word}'s")
            forms.append(f"{prefix}{word}’s")
            key = word.casefold()
            if not _is_inflected_word(key):
                for variant_key in _terminology_variants.inflection_variants(key):
                    forms.append(prefix + _surface_variant_case(word, variant_key))
    of_match = _OF_HEAD_PHRASE_RE.match(base)
    if of_match:
        head, tail = of_match.group(1), of_match.group(2)
        for num_var in _latin_noun_number_variants(head):
            forms.append(f"{num_var} {tail}")
    for form in list(forms):
        forms.extend(_hyphen_space_variants(form))
    return list(dict.fromkeys(forms))


def _term_forward_morph_pattern_source(term: str) -> str:
    return _morph_pattern_source(normalize_match_text(term), _forward_morph_forms(term))


def _term_forward_morph_spans(term: str, text: str,
                              exact_forms: Optional[Iterable[str]] = None
                              ) -> List[Tuple[int, int]]:
    norm_term = normalize_match_text(term)
    cache_key = ("forward", norm_term)
    pattern = _TERM_PATTERN_CACHE.get(cache_key)
    if pattern is None:
        pattern = _cache_term_pattern(
            cache_key,
            re.compile(_term_forward_morph_pattern_source(norm_term), re.IGNORECASE))
    return _pattern_morph_spans(pattern, norm_term, text, exact_forms)


def _latin_word_variants(prefix: str, word: str) -> List[str]:
    if not _eligible_latin_word(word):
        return []
    lw = word.lower()
    variants: List[str] = []
    if lw.endswith("s"):
        if lw.endswith(("ss", "us", "is")):
            variants.append(f"{prefix}{word}'s")
            variants.append(f"{prefix}{word}’s")
            if lw.endswith("ss"):
                variants.append(f"{prefix}{word}{'ES' if word.isupper() else 'es'}")
        else:
            singular = ""
            if lw.endswith("ies") and len(word) >= 4 and lw[-4] not in "aeiou":
                singular = word[:-3] + ("Y" if word.isupper() else "y")
            elif lw.endswith(("shes", "ches", "xes", "zes", "sses")) and len(word) - 2 >= 3:
                singular = word[:-2]
            elif len(word) - 1 >= 3:
                singular = word[:-1]
            if singular and _eligible_latin_word(singular):
                variants.append(f"{prefix}{singular}")
                variants.append(f"{prefix}{singular}'s")
                variants.append(f"{prefix}{singular}’s")
    else:
        if lw.endswith("y") and len(word) >= 3 and lw[-2] not in "aeiou":
            plural = word[:-1] + ("IES" if word.isupper() else "ies")
        elif lw.endswith(("sh", "ch", "x", "z")):
            plural = word + ("ES" if word.isupper() else "es")
        else:
            plural = word + ("S" if word.isupper() else "s")
        variants.append(f"{prefix}{plural}")
        variants.append(f"{prefix}{word}'s")
        variants.append(f"{prefix}{word}’s")
    variants.extend(_inflection_word_variants(prefix, word))
    return variants


def morphological_source_forms(term: str) -> List[str]:
    """为拉丁语术语生成受控词形变体（冠词剥离、规则单复数、所有格）。

    - 保留原始词形在首位，不改写原始显示名；
    - CJK 术语、纯符号、短词（< 3 字符）及短全大写缩写（如 AI/US/IT/WHO）不扩展；
    - 冠词剥离仅在剩余核心短语 >= 3 字符且非纯停用词时生效（如 ``the Strip`` -> ``Strip``）。
    """
    base = str(term or "").strip()
    if not base:
        return []
    if _CJK_RE.search(base):
        return [base]

    seeds: List[str] = [base]
    article_match = _ARTICLE_PREFIX_RE.match(base)
    if article_match:
        core = article_match.group(1).strip()
        if (len(core) >= 3 and re.search(r"[A-Za-z]", core)
                and not _is_morph_stopword_phrase(core)):
            seeds.append(core)

    for seed in list(seeds):
        possessive_match = _TRAILING_POSSESSIVE_RE.match(seed)
        if possessive_match:
            prefix, stem = possessive_match.group(1), possessive_match.group(2)
            if _eligible_latin_word(stem):
                seeds.append(f"{prefix}{stem}")

    forms: List[str] = []
    seen: set = set()

    def _add(value: str) -> None:
        key = value.casefold()
        if value and key not in seen:
            seen.add(key)
            forms.append(value)

    for seed in seeds:
        _add(seed)
        norm_seed = normalize_match_text(seed)
        if norm_seed != seed:
            _add(norm_seed)
        word_match = _TRAILING_LATIN_WORD_RE.match(norm_seed)
        if word_match:
            for variant in _latin_word_variants(word_match.group(1), word_match.group(2)):
                _add(variant)
        of_match = _OF_HEAD_PHRASE_RE.match(norm_seed)
        if of_match:
            head, tail = of_match.group(1), of_match.group(2)
            for num_var in _latin_noun_number_variants(head):
                _add(f"{num_var} {tail}")
    # 受控的空格 <-> 连字符切换（仅在长度 >= 2 的 ASCII 词间，绝不删除连字符）。
    for existing in list(forms):
        for toggled in _hyphen_space_variants(existing):
            _add(toggled)
    return forms


def source_forms(entry: Mapping[str, Any], *,
                 include_morphological: bool = False) -> List[str]:
    explicit = list(dict.fromkeys(str(value).strip() for value in
                                  [entry.get('source'), *(entry.get('source_aliases') or [])]
                                  if value and str(value).strip()))
    if not include_morphological:
        return explicit
    forms: List[str] = []
    seen: set = set()
    for base in explicit:
        for form in morphological_source_forms(base):
            key = form.casefold()
            if key not in seen:
                seen.add(key)
                forms.append(form)
    return forms


def matching_source_forms(entry: Mapping[str, Any]) -> List[str]:
    """返回参与匹配的完整源词形列表（含显式别名与受控拉丁词形变体）。"""
    return source_forms(entry, include_morphological=True)


def _match_form(form: str, text: str,
                matcher: Optional['CompiledGlossary']) -> bool:
    if not text:
        return False
    if matcher is not None:
        return bool(matcher.spans(form, text))
    return term_matches(form, text)


def _search_form(form: str, text: str,
                 matcher: Optional['CompiledGlossary'], *,
                 title_case: bool = False) -> Optional[str]:
    if not form or not text:
        return None
    if _CJK_RE.search(form):
        return form if _cjk_matches(form, text, matcher=matcher) else None
    if title_case:
        norm_form = normalize_match_text(form)
        norm_text, starts, ends = _normalize_match_text_with_map(text)
        for match in _term_pattern(norm_form).finditer(norm_text):
            if _title_case_surface(norm_form, match.group(0)):
                orig_s, orig_e = _map_spans(
                    [(match.start(), match.end())], starts, ends)[0]
                return text[orig_s:orig_e]
        return None
    spans = _form_spans(form, text, matcher)
    if not spans:
        return None
    start, end = max(spans, key=lambda span: span[1] - span[0])
    return text[start:end]


def _alias_has_uncovered_occurrence(
        entry: Mapping[str, Any], alias: str, text: str,
        matcher: Optional['CompiledGlossary'],
        entries: Optional[Iterable[Mapping[str, Any]]]) -> bool:
    """Whether *alias* still occurs outside a longer entry's source span.

    ``Miss Bennet`` may carry the standalone alias ``Bennet``.  When the
    glossary also has ``Mr. Bennet`` / ``Mrs. Bennet``, every occurrence of
    the shorter alias inside those longer, more specific entries belongs to
    them, not to ``Miss Bennet``.  A standalone ``Bennet`` remains covered by
    the alias (unless another longer entry fully contains that occurrence).
    """
    alias = str(alias or "").strip()
    if not alias or not text:
        return False
    alias_spans = _form_spans(alias, text, matcher)
    if not alias_spans:
        return False
    alias_cf = alias.casefold()
    covers: List[Tuple[int, int]] = []
    if entries:
        entry_id = str(entry.get("id") or "").strip()
        for other in entries:
            if other is entry or not isinstance(other, Mapping):
                continue
            if entry_id and str(other.get("id") or "").strip() == entry_id:
                continue
            if str(other.get("status") or "").lower() == "rejected":
                continue
            for form in matching_source_forms(other):
                form_cf = form.casefold()
                if (len(form) <= len(alias) or alias_cf not in form_cf):
                    continue
                covers.extend(_form_spans(form, text, matcher))
    if not covers:
        return True
    return any(not any(cs <= start and end <= ce for cs, ce in covers)
               for start, end in alias_spans)


def entry_matches(entry: Mapping[str, Any], text: str,
                  matcher: Optional['CompiledGlossary'] = None,
                  *, entries: Optional[Iterable[Mapping[str, Any]]] = None
                  ) -> bool:
    if not text:
        return False
    source = str(entry.get("source") or "").strip()
    if source and _match_form(source, text, matcher):
        return True
    aliases = [str(alias or "").strip()
               for alias in entry.get("source_aliases") or []
               if str(alias or "").strip() and str(alias).strip() != source]
    if not aliases:
        return False
    if entries is None:
        return any(_match_form(alias, text, matcher) for alias in aliases)
    return any(_alias_has_uncovered_occurrence(
        entry, alias, text, matcher, entries) for alias in aliases)


def _entry_hits_fully_covered(
        entry: Mapping[str, Any], text: str,
        matcher: Optional['CompiledGlossary'],
        entries: Optional[Iterable[Mapping[str, Any]]]) -> bool:
    """Whether every raw source/alias hit of *entry* is inside a longer enabled entry."""
    if not text or not entries:
        return False
    raw_spans = {
        span for form in matching_source_forms(entry)
        for span in _form_spans(form, text, matcher)
    }
    if not raw_spans:
        return False
    entry_id = str(entry.get("id") or "").strip()
    other_spans: List[Tuple[int, int]] = []
    for other in entries:
        if other is entry or not isinstance(other, Mapping):
            continue
        if entry_id and str(other.get("id") or "").strip() == entry_id:
            continue
        if str(other.get("status") or "").lower() == "rejected":
            continue
        for form in matching_source_forms(other):
            other_spans.extend(_form_spans(form, text, matcher))
    return all(
        any(cs <= start and end <= ce and (ce - cs) > (end - start)
            for cs, ce in other_spans)
        for start, end in raw_spans
    )


# ---------------- 作品名级术语（书名号译法）与大小写变体匹配 ----------------
# 译名带书名号（《》/〈〉/『』）的词条按作品名对待。这类词条常与普通名词同形
# （刊物名 ``Poetry`` 与普通词 ``poetry``），大小写折叠匹配会把作品名译法强加
# 给同形普通词，产生大量 actionable/blocking 误报并触发自动修订。故作品名级
# 词条的原文命中接受标题大小写变体（``Poetry`` / ``POETRY`` / ``PoEtRy``），
# 但排除普通小写的 ``poetry``；普通词条保持历史的大小写不敏感语义。
#
# 自动冻结路径（``has_ordinary_case_usage``）仍用严格逐字节口径：只要正文出现
# 非原样大小写就交给人工，用户/模型把作品名写成全大写也不会触发自动锁定。
# 注：``_WORK_TITLE_TARGET_RE`` 在 term_matches 的用法区分处定义。


def is_work_title_entry(entry: Mapping[str, Any]) -> bool:
    """译名是否被书名号包裹（作品名级术语）。"""
    preferred = str(entry.get("preferred") or entry.get("target") or "").strip()
    return bool(preferred and _WORK_TITLE_TARGET_RE.search(preferred))


def _form_case_usage(form: str, text: str) -> Tuple[bool, bool]:
    """返回 ``(任意大小写命中, 是否存在非原样大小写命中)``。

    自动冻结用严格逐字节口径：同一段既有 ``Poetry`` 又有 ``poetry`` 时，
    第二个（非原样）命中也要让调用方看到，不能提前判定为纯专名证据。
    """
    norm_form = normalize_match_text(form)
    norm_text = normalize_match_text(text)
    has_any = False
    has_non_exact = False
    for match in _term_pattern(norm_form).finditer(norm_text):
        has_any = True
        if match.group(0) != norm_form:
            has_non_exact = True
            break
    return has_any, has_non_exact


def _title_case_surface(form: str, matched: str) -> bool:
    """命中的表面形式是否仍是同一作品名（允许标题大小写变体）。

    ``Poetry`` / ``POETRY`` / ``PoEtRy`` 都指同一部作品；``poetry`` 是普通词。
    对多词标题（如 ``Le Monde``），要求源词中首字母大写的词在命中文本中不得退化为
    全小写（避免把法语书名 ``Le monde morcelé`` 中的 ``Le monde`` 误认作刊名 ``Le Monde``）。
    源词形本身不含大写字母（CJK 或全小写书名）时保持原样匹配，不做大小写折叠。
    """
    norm_form = normalize_match_text(form)
    norm_matched = normalize_match_text(matched)
    if norm_matched == norm_form:
        return True
    if not any(ch.isupper() for ch in norm_form):
        return False
    if norm_matched.casefold() != norm_form.casefold() or norm_matched.islower():
        return False
    form_words = norm_form.split()
    matched_words = norm_matched.split()
    if len(form_words) >= 2 and len(form_words) == len(matched_words):
        for fw, mw in zip(form_words, matched_words):
            if fw[:1].isupper() and mw.islower():
                return False
    return True


def _title_case_form_hit(form: str, text: str,
                         matcher: Optional['CompiledGlossary'] = None) -> bool:
    if not form or not text:
        return False
    if _CJK_RE.search(form):
        return _cjk_matches(form, text, matcher=matcher)
    norm_form = normalize_match_text(form)
    norm_text = normalize_match_text(text)
    return any(_title_case_surface(norm_form, match.group(0))
               for match in _term_pattern(norm_form).finditer(norm_text))


def entry_source_hit(entry: Mapping[str, Any], text: str,
                     matcher: Optional['CompiledGlossary'] = None,
                     *, entries: Optional[Iterable[Mapping[str, Any]]] = None
                     ) -> bool:
    """术语原文是否命中文本；作品名级词条接受标题大小写变体，排除普通小写。

    本书自身书名/副标题核心概念（#863）按概念词处理，大小写/单复数/冠词
    变体统一归并匹配；引用作品名的普通书名号词条仍排除普通小写用法。
    """
    if not text:
        return False
    if entries is not None and not (
            is_work_title_entry(entry) and not is_core_concept_entry(entry)):
        return entry_matches(entry, text, matcher, entries=entries)
    if is_work_title_entry(entry) and not is_core_concept_entry(entry):
        return any(_title_case_form_hit(form, text, matcher)
                   for form in matching_source_forms(entry))
    return entry_matches(entry, text, matcher, entries=entries)


def preferred_owner_index(
        entries: Iterable[Mapping[str, Any]],
    ) -> Dict[str, List[Mapping[str, Any]]]:
    """Map preferred/target translations to the entries that propose them."""
    owners: Dict[str, List[Mapping[str, Any]]] = {}
    for owner in entries or ():
        if not isinstance(owner, Mapping):
            continue
        seen = set()
        for field in ("preferred", "target"):
            term = str(owner.get(field) or "").strip()
            if term and term not in seen:
                seen.add(term)
                owners.setdefault(term, []).append(owner)
    return owners


def _source_contains_entry(owner: Mapping[str, Any],
                           entry: Mapping[str, Any]) -> bool:
    entry_forms = [str(form or "").strip() for form in source_forms(entry)]
    for owner_form in source_forms(owner):
        owner_form = str(owner_form or "").strip()
        for entry_form in entry_forms:
            if entry_form and len(owner_form) > len(entry_form) \
                    and term_matches(entry_form, owner_form):
                return True
    return False


def _owner_covers_entry(owner: Mapping[str, Any], entry: Mapping[str, Any],
                        source: str,
                        matcher: Optional["CompiledGlossary"]) -> bool:
    if not isinstance(owner, Mapping) or owner is entry:
        return False
    if not _source_contains_entry(owner, entry):
        return False
    return entry_source_hit(owner, source, matcher)


def _preferred_spans(entry: Mapping[str, Any], preferred: str, source: str,
                     target: str,
                     matcher: Optional["CompiledGlossary"],
                     owners: Optional[Mapping[str, List[Mapping[str, Any]]]]
                     ) -> List[Tuple[int, int]]:
    preferred = str(preferred or "").strip()
    target = target or ""
    if not preferred or not target:
        return []
    if not _CJK_RE.search(preferred):
        return _form_spans(preferred, target, matcher)
    raw = _raw_cjk_spans(preferred, target)
    if not raw or matcher is None:
        return raw
    if not owners:
        return matcher.cjk_spans(preferred, target)
    longer_fn = getattr(matcher, "_longer_cjk_terms", None)
    longer = longer_fn(preferred) if callable(longer_fn) else ()
    if not longer:
        return raw
    covering: List[Tuple[str, Tuple[int, int]]] = []
    for other in longer:
        if other in target:
            for outer_span in _raw_cjk_spans(other, target):
                covering.append((other, outer_span))
    if not covering:
        return raw
    outer_spans = [span for _other, span in covering]
    accepted: List[Tuple[int, int]] = []
    checked: Dict[str, bool] = {}
    for span in raw:
        if not _cjk_span_covered(span, outer_spans):
            accepted.append(span)
            continue
        for other, outer_span in covering:
            if not _cjk_span_covered(span, (outer_span,)):
                continue
            covered = checked.get(other)
            if covered is None:
                covered = any(
                    _owner_covers_entry(owner, entry, source, matcher)
                    for owner in (owners.get(other) or ()))
                checked[other] = covered
            if covered:
                accepted.append(span)
                break
    return accepted


def preferred_present(entry: Mapping[str, Any], preferred: str, source: str,
                      target: str,
                      matcher: Optional["CompiledGlossary"] = None,
                      owners: Optional[Mapping[str, List[Mapping[str, Any]]]] = None
                      ) -> bool:
    """Whether ``preferred`` is used in ``target`` for this entry and source.

    A shorter CJK preferred translation covered by a longer preferred of
    another entry still counts when that entry's source contains this entry's
    source and is hit in ``source`` (e.g. ``Mr. Bingley`` -> 彬格莱先生 covers
    ``Bingley`` -> 彬格莱). Unrelated longer translations still suppress it.
    """
    return bool(_preferred_spans(entry, preferred, source, target,
                                 matcher, owners))


def count_preferred_for_entry(entry: Mapping[str, Any], preferred: str,
                              source: str, target: str,
                              matcher: Optional["CompiledGlossary"] = None,
                              owners: Optional[Mapping[str, List[Mapping[str, Any]]]] = None
                              ) -> int:
    """Count preferred usages in ``target`` using the same coverage rule."""
    preferred = str(preferred or "").strip()
    if not preferred or not target:
        return 0
    if not _CJK_RE.search(preferred):
        return _count_preferred(preferred, target, matcher)
    return len(_preferred_spans(entry, preferred, source, target,
                                matcher, owners))


def has_ordinary_case_usage(entry: Mapping[str, Any],
                            paragraphs: Sequence[str]) -> bool:
    """正文是否出现了术语的非原样大小写用法（专名与普通名词同形）。

    例如词条 ``Poetry`` 在正文里既有刊物名 ``Poetry`` 又有普通词 ``poetry``：
    任一段出现非原样大小写（包括 ``POETRY`` 或同段混排）就返回 True。冠词
    开头的词形（``the Strip``）不参与判断，避免句首 ``The Strip`` 被误当成
    普通用法；仅对有大小写区分的拉丁词形生效，CJK 与全小写词条返回 False。
    """
    forms = [form for form in matching_source_forms(entry)
             if not _CJK_RE.search(form)
             and not _ARTICLE_PREFIX_RE.match(form)
             and any(ch.isupper() for ch in form)]
    if not forms:
        return False
    for text in paragraphs or []:
        text = str(text or "")
        if not text:
            continue
        for form in forms:
            has_any, has_non_exact = _form_case_usage(form, text)
            if has_any and has_non_exact:
                return True
    return False


def has_proper_noun_evidence(entry: Mapping[str, Any]) -> bool:
    """源词是否具备专名证据：CJK、含大写字母，或非冠词开头的多词短语。

    单词全小写的普通名词（``city`` / ``poetry``）与冠词开头的普通短语
    （``the city``）没有专名证据，自动冻结这类词条会把普通用法误锁成术语，
    因此一律留给人工确认。
    """
    source = str(entry.get("source") or "").strip()
    if not source:
        return False
    if _CJK_RE.search(source):
        return True
    if any(ch.isupper() for ch in source):
        return True
    tokens = [token for token in _FUNCTION_WORD_SPLIT_RE.split(source) if token]
    return len(tokens) >= 2 and not _ARTICLE_PREFIX_RE.match(source)


# ---------------- 已编译术语视图（Performance Phase 8）----------------
#
# 问题：`_term_pattern` 是「按 term 键控 + 4096 固定容量」的 LRU，而真实工作集是
# **整张术语表**。容量 < 工作集时命中率为 0，每轮扫描都重编译全部 pattern。
#
# 修法不是把容量调大（那只是把边界从 4096 挪到下一个数字，术语表超过它照样 thrash），
# 而是**换工作单元**：从「每次调用一次编译」变成「每个 glossary revision 每个 unique
# pattern 一次编译」。匹配模式是术语原文的纯函数，因此这件事可以一次做完并复用。


def _sources_revision(sources: Iterable[str]) -> str:
    """由「参与匹配的字符串序列」派生的内容修订号。

    为什么不用现成的 token：

    - `models.glossary_hash(entries)` 是 O(G log G)（canonical JSON + 排序），
      每次查询都算一遍会把 regex 问题换成 hash 问题；
    - `glossary_frozen.version` **不是**可靠的内容修订号——它只在 re-freeze 时 +1，
      而 `state["glossary"]` 存在绕过 re-freeze 的写入点（Phase 7 §6.4 已记录），
      拿它当缓存键会返回**过期 pattern**，属于静默语义错误；
    - `id(obj)` / 对象地址与列表身份同理，随时可能被就地更新而键不变。

    这里直接对**决定 pattern 的那个投影**做内容哈希：匹配结果只取决于被匹配的字符串
    本身（默认字段是 source/preferred/target），与 status/scope 等元数据无关——因此改
    状态不会白白让编译视图失效。条目顺序不影响匹配结果，但进入哈希是为了让键与输入
    一一对应。

    成本是 O(Σ|s|)，**不是**可以忽略的量级（实测中位数，`tmp/phase8/key_cost_probe.py`，
    真实 EN->ZH 形态）：G=1,000 → 0.54 ms，G=10,000 → 6.54 ms，G=20,000 → 11.73 ms。
    之所以仍然可接受：每个 translation batch 只派生常数次（`core.check_translation_batch`
    已把 matcher 预派生一次并向下透传），而它替代掉的是 G×S 量级的全表扫描。
    若未来 G 再上一个数量级、且 key 派生开始主导耗时，正确做法是**减少调用次数**
    （把 matcher 继续向下透传），而不是把键削弱成子集投影。
    """
    digest = hashlib.sha1()
    for value in sources:
        digest.update(str(value or "").strip().encode("utf-8"))
        digest.update(b"\x00")
    return digest.hexdigest()


@dataclass(frozen=True)
class CompiledGlossary:
    """一个 glossary revision 的**派生**运行时加速结构（不是权威状态）。

    只持有编译产物，**不持有 entries**：条目元数据（target/status/behavior…）由调用方
    自己那份 freshly-normalized 条目提供。这样「改译名但 pattern 不变」这类变更不会
    让本对象带出过期元数据——它只回答「这个字符串出没出现在这段文本里」。

    - `patterns`：非 CJK 字符串 -> 已编译词边界模式（每个 unique 字符串恰好编译一次）
    - `plain`：CJK 字符串集合（最长匹配优先，不需要正则）
    - 两者之外的字符串 -> 回落 `term_matches`，语义与历史完全一致
    """

    revision: str
    patterns: "Mapping[str, re.Pattern[str]]"
    plain: "frozenset[str]"

    def __post_init__(self) -> None:
        # 懒计算的「包含本术语的更长术语」索引（仅 CJK 最长匹配用；纯派生缓存）。
        # 用私有实例属性而不是 dataclass 字段，保持既有字段契约不变。
        object.__setattr__(self, "_longer_terms", {})
        object.__setattr__(self, "_cjk_lock", threading.Lock())
        object.__setattr__(self, "_exact_forms", frozenset())

    @property
    def pattern_count(self) -> int:
        return len(self.patterns)

    @property
    def plain_count(self) -> int:
        return len(self.plain)

    def pattern(self, source: str) -> "Optional[re.Pattern[str]]":
        """该字符串在本 revision 里的模式；CJK / 未知字符串返回 None。"""
        return self.patterns.get(str(source or "").strip())

    def _longer_cjk_terms(self, term: str) -> Tuple[str, ...]:
        cached = self._longer_terms.get(term)
        if cached is not None:
            return cached
        longer = tuple(other for other in self.plain
                       if other != term and len(other) > len(term)
                       and term in other)
        with self._cjk_lock:
            existing = self._longer_terms.get(term)
            if existing is None:
                self._longer_terms[term] = longer
                return longer
            return existing

    def cjk_spans(self, source: str, text: str) -> List[Tuple[int, int]]:
        """CJK 出现区间：落在更长术语表术语内的出现按最长匹配优先跳过。"""
        term = (source or "").strip()
        text = text or ""
        if not term or not text:
            return []
        spans = _raw_cjk_spans(term, text)
        if not spans:
            return []
        longer = self._longer_cjk_terms(term)
        if not longer:
            return spans
        outer_spans: List[Tuple[int, int]] = []
        for other in longer:
            if other in text:
                outer_spans.extend(_raw_cjk_spans(other, text))
        if not outer_spans:
            return spans
        return [span for span in spans
                if not _cjk_span_covered(span, outer_spans)]

    def spans(self, source: str, text: str) -> List[Tuple[int, int]]:
        """术语在文本中的命中区间（CJK 最长匹配；非 CJK 受控词形 + 精确优先）。"""
        term = (source or "").strip()
        text = text or ""
        if not term or not text:
            return []
        if _CJK_RE.search(term):
            return self.cjk_spans(term, text)
        pattern = self.patterns.get(term)
        if pattern is not None:
            return _pattern_morph_spans(pattern, term, text, self._exact_forms)
        # 不在本 revision 内（例如被匹配的是译名/禁止译名这类非 source 字符串）：
        # 走通用实现，同样遵守本术语表的精确词形优先。
        return _term_morph_spans(term, text, exact_forms=self._exact_forms)

    def matches(self, source: str, text: str) -> bool:
        """与 `term_matches(source, text)` 等价；CJK/英文词形按本术语表最长优先。"""
        return bool(self.spans(source, text))

    def retained_bytes(self) -> int:
        """近似 retained size（审计用；RSS 实测在 benchmark 里）。"""
        total = sys.getsizeof(self) + sys.getsizeof(self.patterns)
        total += sum(sys.getsizeof(k) + sys.getsizeof(v)
                     for k, v in self.patterns.items())
        total += sum(sys.getsizeof(t) for t in self.plain)
        return total


#: 按 revision 键控的有界缓存。生命周期是「translation stage / glossary revision」：
#: 命中即复用，超出修订数或超出 pattern 总预算就按 LRU 淘汰，因此是
#: O(G) 且有硬上界，不会退化成 process-global 无界 dict。
_COMPILED_CACHE: "OrderedDict[str, CompiledGlossary]" = OrderedDict()
_MORPH_PATTERN_CACHE: "OrderedDict[str, Dict[str, re.Pattern[str]]]" = OrderedDict()
_COMPILED_CACHE_MAX_REVISIONS = 8
_COMPILED_CACHE_MAX_PATTERNS = 60000
_COMPILED_CACHE_LOCK = threading.Lock()
_COMPILED_STATS: Dict[str, int] = {"builds": 0, "hits": 0, "evictions": 0}


def _compiled_morph_pattern(revision: str, term: str) -> "re.Pattern[str]":
    """按 glossary revision 缓存词形变体模式，与 CompiledGlossary 同生命周期。"""
    bucket = _MORPH_PATTERN_CACHE.get(revision)
    if bucket is not None:
        cached = bucket.get(term)
        if cached is not None:
            return cached
    pattern = re.compile(
        r"(?<![A-Za-z0-9_])" + re.escape(term) + r"(?![A-Za-z0-9_])",
        re.IGNORECASE)
    with _COMPILED_CACHE_LOCK:
        bucket = _MORPH_PATTERN_CACHE.get(revision)
        if bucket is None:
            bucket = {}
            _MORPH_PATTERN_CACHE[revision] = bucket
            while len(_MORPH_PATTERN_CACHE) > _COMPILED_CACHE_MAX_REVISIONS:
                _MORPH_PATTERN_CACHE.popitem(last=False)
        else:
            _MORPH_PATTERN_CACHE.move_to_end(revision)
        return bucket.setdefault(term, pattern)


def _compiled_revision(sources: Iterable[str],
                       exact_forms: Iterable[str]) -> str:
    payload = [str(value or "") for value in sources]
    exact = sorted({str(value or "").strip().casefold()
                    for value in exact_forms or () if str(value or "").strip()})
    if exact:
        payload.append("\x00exact\x00")
        payload.extend(exact)
    return _sources_revision(payload)


def compile_glossary(sources: Iterable[str], *,
                     revision: Optional[str] = None,
                     exact_forms: Optional[Iterable[str]] = None
                     ) -> CompiledGlossary:
    """编译给定的字符串集合（不做缓存，纯构造）。"""
    source_list = [str(raw or "").strip() for raw in sources]
    exact_list = ([str(value or "").strip() for value in exact_forms]
                  if exact_forms is not None else list(source_list))
    patterns: Dict[str, "re.Pattern[str]"] = {}
    plain: set = set()
    for term in source_list:
        if not term or term in patterns or term in plain:
            continue
        if _CJK_RE.search(term):
            plain.add(term)
        else:
            patterns[term] = re.compile(
                _term_morph_pattern_source(term), re.IGNORECASE)
    compiled = CompiledGlossary(
        revision=(revision if revision is not None
                  else _compiled_revision(source_list, exact_list)),
        patterns=MappingProxyType(patterns),
        plain=frozenset(plain),
    )
    object.__setattr__(compiled, "_exact_forms", frozenset(
        value.casefold() for value in exact_list if value))
    return compiled


def _compiled_total_patterns() -> int:
    return sum(item.pattern_count for item in _COMPILED_CACHE.values())


#: 默认纳入已编译视图的条目字段。`preferred` / `target` 也会被 `term_matches` 匹配
#: （`check_glossary_compliance` 检查译名是否出现、`translation_planner` 检查 expected
#: 译名），因此一并编译。对「中文为目标语」的术语表这些串走 plain 集合（最长匹配优先）、**不产生
#: 额外正则**；对反向（英文为目标语）术语表则是 +2G 个 pattern，仍与 G 同阶。
_DEFAULT_MATCH_FIELDS = ("source", "preferred", "target")


def compiled_glossary(entries: Iterable[Any], *,
                      fields: Iterable[str] = _DEFAULT_MATCH_FIELDS,
                      extra_sources: Iterable[str] = ()) -> CompiledGlossary:
    """取（必要时构造）该 glossary 内容对应的已编译视图。

    `entries` 可以是 normalized 条目 dict，也可以是裸字符串序列。
    `fields` 选择要纳入的条目字段（默认 source/preferred/target），`extra_sources`
    用于补充任何其他会被 `term_matches` 匹配的字符串。

    同一张术语表在所有调用点得到**同一个键**（键只看这些被匹配字符串的内容），
    因此 batch 之间、setup 与 review 之间复用同一份编译产物。
    """
    sources: List[str] = []
    exact_forms: List[str] = []
    field_names = tuple(fields)
    for entry in entries:
        if isinstance(entry, Mapping):
            for name in field_names:
                sources.append(str(entry.get(name) or ""))
            if 'source' in field_names:
                explicit = source_forms(entry)
                sources.extend(explicit[1:])
                exact_forms.extend(explicit)
        else:
            value = str(entry or "")
            sources.append(value)
            exact_forms.append(value)
    sources.extend(str(value or "") for value in extra_sources)

    # 键 = **全部**被匹配字符串的内容哈希（即 `revision` 是真正的内容修订号）。
    #
    # 曾评估过的替代方案：键只取 `fields` 的第一个字段（默认 source），把键的字节数
    # 降到 1/3。实测（`tmp/phase8/key_cost_probe.py`，真实 EN->ZH 形态，中位数）：
    #
    #     G       全字段键    只取首字段
    #     1,000   0.540 ms   0.146 ms
    #     4,096   2.408 ms   0.833 ms
    #    10,000   6.540 ms   3.025 ms
    #    20,000  11.729 ms   4.112 ms
    #
    # 它**是安全的**（已编译视图是「字符串 -> pattern」的纯函数；某字符串没进视图时
    # `matches()` 回落 `term_matches`，CJK 串只进 plain 集合（最长匹配优先），因此最坏情况是少编译
    # 几个字符串，永远不会命中过期 pattern）——但安全论证依赖一条未被强制的调用方不变式
    # （「查询的字符串必须来自调用方自己的 entries」），且收益只在 G > 4096 时兑现，
    # 而那正是本轮已经拿到 3.00x -> 1.00x（编译数）与 18.4x（工作负载）的场景。
    # 为 G=10,000 时约 9% 的收益去换一个有附加条件的缓存身份不划算，故取全字段键：
    # `revision` 无条件等于「这份编译视图的内容」，任何调用方都能直接依赖。
    key = _compiled_revision(sources, exact_forms)
    with _COMPILED_CACHE_LOCK:
        cached = _COMPILED_CACHE.get(key)
        if cached is not None:
            _COMPILED_CACHE.move_to_end(key)
            _COMPILED_STATS["hits"] += 1
            return cached

    compiled = compile_glossary(sources, revision=key, exact_forms=exact_forms)
    with _COMPILED_CACHE_LOCK:
        cached = _COMPILED_CACHE.get(key)
        if cached is not None:                    # 并发下别人先建好了
            _COMPILED_CACHE.move_to_end(key)
            _COMPILED_STATS["hits"] += 1
            return cached
        _COMPILED_CACHE[key] = compiled
        _COMPILED_STATS["builds"] += 1
        while len(_COMPILED_CACHE) > 1 and (
                len(_COMPILED_CACHE) > _COMPILED_CACHE_MAX_REVISIONS
                or _compiled_total_patterns() > _COMPILED_CACHE_MAX_PATTERNS):
            _COMPILED_CACHE.popitem(last=False)
            _COMPILED_STATS["evictions"] += 1
    return compiled


def compiled_glossary_cache_info() -> Dict[str, int]:
    """已编译视图缓存规模（测试与审计用；不参与匹配逻辑）。"""
    with _COMPILED_CACHE_LOCK:
        return {
            "revisions": len(_COMPILED_CACHE),
            "max_revisions": _COMPILED_CACHE_MAX_REVISIONS,
            "patterns": _compiled_total_patterns(),
            "max_patterns": _COMPILED_CACHE_MAX_PATTERNS,
            **{f"stat_{k}": v for k, v in _COMPILED_STATS.items()},
        }


def reset_compiled_glossary_cache() -> None:
    """清空已编译视图缓存（测试用；匹配结果与缓存无关）。"""
    with _COMPILED_CACHE_LOCK:
        _COMPILED_CACHE.clear()
        _MORPH_PATTERN_CACHE.clear()
        for key in _COMPILED_STATS:
            _COMPILED_STATS[key] = 0


def find_occurrences(term: str, paragraphs: List[str]) -> List[int]:
    """返回术语（含受控拉丁词形变体）在全部段落中的 segment_id 列表。"""
    if not str(term or "").strip():
        return []
    return [i for i, p in enumerate(paragraphs)
            if term_matches(term, p)]


# ---------------- 外部证据 provider 接口（预留，默认不接入网络）----------------

class TermEvidenceProvider(Protocol):
    """真实外部证据 provider 接口（预留）。

    当前版本不要求接入真实搜索服务，默认在无网络/无搜索 API 下正常工作
    （NoopEvidenceProvider）。接入真实 provider 时：
    - fetch_evidence 必须返回带真实 url 的 external 证据（url 由来源返回，
      绝不允许模型自行编造）；
    - 无法获取来源时返回 []（normalize_evidence 会把无 url 的 external
      自动降级为 model_knowledge）。
    """

    name: str

    def fetch_evidence(self, term: str,
                       domain: str = "") -> List[models.TermEvidence]:
        ...


class NoopEvidenceProvider:
    """默认空 provider：不发起任何网络/API 调用。"""

    name = "noop"

    def fetch_evidence(self, term: str,
                       domain: str = "") -> List[models.TermEvidence]:
        return []


def get_provider(name: str = "noop") -> TermEvidenceProvider:
    """按名称获取 provider（未注册/未知名称一律回退到 noop，保证离线可用）。"""
    providers = {"noop": NoopEvidenceProvider()}
    return providers.get(name, providers["noop"])


# ---------------- 自动抽取 ----------------

def _example_translation(target_lang: str) -> str:
    """示例译名跟随目标语言；写死中文会让别的目标语言也返回中文。"""
    if script_leak.is_chinese_target(target_lang):
        return "中文专业译名1"
    return f"<{target_lang} 译名 1>"


def _extract_system_prompt(target_lang: str, n_windows: int) -> str:
    return f"""你是长文翻译的术语编辑。
    用户会提供同一文档的多个分布样本。仅提取原文中确实出现、且对后文翻译一致性有帮助的
    专名或固定概念；按文档类型选择，不要为了达到指定数量而补造条目，允许返回空数组。

    给每个 source 提供一个适合样本语境的首选译名。不要用斜杠罗列备选译法；
    无法确定时省略该项。书名、人物、地点、组织和有名称的设定可作为候选；
    书名/副标题中的核心短语，以及全书反复出现的同一核心概念，必须优先列为候选，
    但不要把普通主题词或文学评论概念伪装成原文术语。
    译名使用{target_lang}，并按原文逐字核对 source。

    请严格输出合法的 JSON 数组格式，绝对不要包含任何其他多余的解释文字，格式如下：
    [
        {{"Source": "英文专业术语1", "Target": "{_example_translation(target_lang)}",
          "domain": "可选：所属领域"}}
    ]"""


def _parse_term_array(text: str) -> Optional[List[Dict[str, Any]]]:
    """宽容解析术语数组（沿用 core.parse_json_array 的策略，独立实现避免循环依赖）。"""
    if not isinstance(text, str) or not text.strip():
        return None
    candidate = text.strip()
    candidate = re.sub(r"^```(?:json)?\s*", "", candidate, flags=re.DOTALL)
    candidate = re.sub(r"\s*```$", "", candidate, flags=re.DOTALL).strip()
    try:
        obj = json.loads(candidate)
        if isinstance(obj, list):
            return obj
    except Exception:
        pass
    decoder = json.JSONDecoder()
    for m in re.finditer(r"\[", candidate):
        try:
            obj, _ = decoder.raw_decode(candidate[m.start():])
        except Exception:
            continue
        if isinstance(obj, list):
            return obj
    return None


def _assign_scope(entry: models.GlossaryEntry, sections: List[Dict[str, Any]]) -> str:
    """按出现位置分配 scope：全部落在同一 section 内 -> section:<id>；否则 document。"""
    occ = entry.get("occurrences") or []
    if not occ:
        return "document"
    for sec in sections or []:
        start = sec.get("start_segment")
        end = sec.get("end_segment")
        sid = sec.get("section_id")
        if start is None or end is None or not sid:
            continue
        if all(start <= i <= end for i in occ):
            return f"section:{sid}"
    return "document"


# ---------------- 全书章节摘要 / 专名扫描候选（#795 Slice 2）----------------
#
# #795 的实证：给 distributed_sample 加窗口只把覆盖从 7 提到 8/25；真正已
# 经在全文理解里抽出来的 ``section_digests.key_entities / key_terms`` 能覆盖
# 20/25，再加一次不调用模型的全文专名扫描能到 23/25。这里把这些已有信息
# 汇总成无「译名证据」的待核实候选：绝不编造译名，交由人工补全/接受。

SECTION_DIGEST_MIN_SUPPORT = 4
PROPER_NOUN_MIN_SEGMENTS = 3
DOCUMENT_CANDIDATE_LIMIT = 30

_PROPER_TOKEN_RE = re.compile(r"[A-Za-zÀ-ÖØ-öø-ÿ][A-Za-zÀ-ÖØ-öø-ÿ'’\-]*")
_PROPER_JOIN_GAP_RE = re.compile(r"^[ \t]+$")
_SENTENCE_BOUNDARY = frozenset(".!?。！？\n")
_PROPER_STOPWORDS = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "been", "being", "but", "by",
    "can", "could", "did", "do", "does", "for", "from", "had", "has", "have",
    "he", "her", "here", "hers", "him", "his", "how", "i", "if", "in", "into",
    "is", "it", "its", "may", "me", "might", "more", "most", "must", "my",
    "no", "not", "now", "of", "on", "once", "only", "or", "other", "our",
    "out", "over", "own", "same", "she", "should", "so", "some", "such",
    "than", "that", "the", "their", "theirs", "them", "then", "there", "these",
    "they", "this", "those", "through", "to", "too", "under", "until", "up",
    "very", "was", "we", "were", "what", "when", "where", "which", "while",
    "who", "whom", "whose", "why", "will", "with", "would", "you", "your",
    "yours", "after", "before", "again", "against", "all", "also", "any",
    "because", "between", "both", "during", "each", "even", "ever", "every",
    "few", "first", "last", "less", "many", "much", "never", "next", "off",
    "often", "on", "one", "still", "though", "three", "two", "well", "yet",
    "along", "across", "beyond", "behind", "near", "down", "back", "way",
    "segment", "segments", "chapter", "chapters", "part", "parts", "volume",
    "book", "section", "sections", "figure", "table", "page", "pages",
    "appendix", "note", "notes", "copyright", "isbn", "press", "edition",
    "rights", "reserved", "title", "contents", "prologue", "epilogue",
    # Common honorifics are not standalone glossary candidates; names such as
    # "Mr. Bennet" must not surface a second empty-target "Mr" row.
    "mr", "mrs", "ms", "miss", "dr", "prof", "sir", "madam", "lady", "lord",
    "rev", "hon", "capt", "col", "gen", "lt", "sgt", "st",
})


def _clean_candidate(value: Any) -> str:
    text = re.sub(r"\s+", " ", str(value or "").strip())
    return text.strip(" ,;；。、")


_POSSESSIVE_SURFACE_RE = re.compile(r"^(?P<base>.+?)['’][sS]$")


def _without_possessive(value: str) -> str:
    """Drop an English possessive suffix so Kestrel's and Kestrel share one candidate."""
    text = str(value or "").strip()
    match = _POSSESSIVE_SURFACE_RE.match(text)
    if match:
        base = match.group("base").strip()
        if len(base) >= 2 and any(ch.isalpha() for ch in base):
            return base
    return text


def _candidate_key(value: Any) -> str:
    return _clean_candidate(value).casefold()


def _is_capitalized_token(token: str) -> bool:
    return bool(token) and token[0].isupper()


def _candidate_is_usable(source: str) -> bool:
    text = _clean_candidate(source)
    if len(text) < 2 or len(text) > 120:
        return False
    tokens = [part for part in text.split() if part]
    if not tokens:
        return False
    keys = [part.casefold() for part in tokens]
    if all(key in _PROPER_STOPWORDS for key in keys):
        return False
    if len(tokens) == 1 and keys[0] in _PROPER_STOPWORDS:
        return False
    if keys[0] in {"segment", "segments", "chapter", "chapters", "part", "parts",
                   "figure", "table", "page", "pages", "appendix"}:
        return False
    return True


def _contains_candidate_word(haystack: str, needle: str) -> bool:
    if not haystack or not needle or haystack.casefold() == needle.casefold():
        return False
    pattern = r"(?<![A-Za-z0-9_])" + re.escape(needle) + r"(?![A-Za-z0-9_])"
    return re.search(pattern, haystack, re.IGNORECASE) is not None


def _raw_candidate(source: str, *, origin: str, unit: str = "") -> Dict[str, Any]:
    return {
        "source": source,
        "source_aliases": [],
        "origins": {origin},
        "digest_units": {unit} if unit else set(),
        "occurrences": set(),
    }


def _merge_raw_candidate(target: Dict[str, Any], source: Dict[str, Any]) -> None:
    target["origins"].update(source["origins"])
    target["digest_units"].update(source["digest_units"])
    target["occurrences"].update(source["occurrences"])
    for alias in source.get("source_aliases") or []:
        if _candidate_key(alias) != _candidate_key(target["source"]) \
                and alias not in target["source_aliases"]:
            target["source_aliases"].append(alias)


# ---------------- 书名/副标题与核心概念候选（#863）----------------
#
# 书名及其副标题常是全书反复出现的核心概念。它们可能只出现一次（书名页），
# 也可能贯穿正文且大小写/单复数/冠词变化。这里只做确定性识别并产出**待确认**
# 候选（不编造译名）；是否锁定仍由人工确认或显式冻结决定。

CORE_CONCEPT_NOTE_MARKER = "核心概念"
CORE_CONCEPT_MIN_OCCURRENCES = 3
_BOOK_TITLE_FRONT_LIMIT = 12
_BOOK_TITLE_MAX_CHARS = 120
_BOOK_TITLE_MAX_WORDS = 12
_BOOK_TITLE_SPLIT_RE = re.compile(r"\s*[:：—–]\s*|\s+--\s+")
_BOOK_TITLE_METADATA_RE = re.compile(
    r"(?:copyright|isbn|all rights reserved|https?://|www\.|©)", re.IGNORECASE)
_BOOK_TITLE_SENTENCE_END_RE = re.compile(r"[.!?。！？;；]\s*$")
_BOOK_TITLE_BODY_PREFIX_RE = re.compile(
    r"^(?:第\s*[0-9一二三四五六七八九十百千]+\s*[段章节部卷篇])")
_BOOK_TITLE_CHAPTER_RE = re.compile(
    r"^(?:chapter|part|section|prologue|epilogue|contents|acknowledg(?:e)?ments?)\b",
    re.IGNORECASE)
_BOOK_TITLE_EDGE_CHARS = " \t\r\n\"'“”‘’「」『』（）()[]【】《》"


def _book_title_clean(value: Any) -> str:
    text = re.sub(r"\s+", " ", str(value or "").strip())
    text = text.strip(_BOOK_TITLE_EDGE_CHARS)
    return re.sub(r"\s*[—–-]+\s*$", "", text).strip()


def _is_book_title_line(value: str) -> bool:
    text = _book_title_clean(value)
    if not text or len(text) > _BOOK_TITLE_MAX_CHARS:
        return False
    if _BOOK_TITLE_METADATA_RE.search(text):
        return False
    if _BOOK_TITLE_CHAPTER_RE.match(text) or _BOOK_TITLE_BODY_PREFIX_RE.match(text):
        return False
    if _BOOK_TITLE_SENTENCE_END_RE.search(text):
        return False
    words = [word for word in text.split() if word]
    if not (1 <= len(words) <= _BOOK_TITLE_MAX_WORDS):
        return False
    if _is_morph_stopword_phrase(text):
        return False
    if _CJK_RE.search(text):
        return not any(ch in text for ch in "。，；")
    letters = [ch for ch in text if ch.isalpha()]
    if not letters or not any(ch.isupper() for ch in letters):
        return False
    first_alpha = next((ch for ch in text if ch.isalpha()), "")
    if first_alpha.islower():
        return False
    if not _is_title_like_phrase(text):
        return False
    return _candidate_is_usable(text)


def book_title_phrases(paragraphs: Sequence[str]) -> List[str]:
    """Recognise the book title/subtitle phrases from front matter.

    Deterministic and model-free.  Only the leading paragraphs before the first
    narrative body block are considered, so chapter headings and ordinary
    sentences later in the book are never promoted to the book title.
    """
    phrases: List[str] = []
    seen: set = set()

    def add(value: str) -> None:
        text = _book_title_clean(value)
        key = text.casefold()
        if not text or key in seen or not _is_book_title_line(text):
            return
        if not _candidate_is_usable(text):
            return
        seen.add(key)
        phrases.append(text)

    for raw in list(paragraphs or [])[:_BOOK_TITLE_FRONT_LIMIT]:
        text = re.sub(r"\s+", " ", str(raw or "").strip())
        if not text:
            continue
        if _BOOK_TITLE_METADATA_RE.search(text):
            continue
        if _BOOK_TITLE_BODY_PREFIX_RE.match(text):
            break
        if not _is_book_title_line(text):
            if phrases:
                break
            if _BOOK_TITLE_SENTENCE_END_RE.search(text) or len(text) > _BOOK_TITLE_MAX_CHARS:
                break
            continue
        parts = [_book_title_clean(part)
                 for part in _BOOK_TITLE_SPLIT_RE.split(text)]
        parts = [part for part in parts if part and _is_book_title_line(part)]
        if len(parts) > 1:
            for part in parts:
                add(part)
        else:
            add(text)
        if len(phrases) >= 2:
            break
    if len(phrases) == 1 and not any(
            "a" <= ch.lower() <= "z" for ch in phrases[0]):
        # 单行纯 CJK 标题与普通短标题/章节名无法可靠区分；留待人工术语。
        return []
    return phrases[:2]


def _book_title_candidate_records(
    paragraphs: Sequence[str],
) -> List[Dict[str, Any]]:
    records: List[Dict[str, Any]] = []
    for phrase in book_title_phrases(paragraphs):
        occurrences = find_occurrences(phrase, list(paragraphs or []))
        record = _raw_candidate(phrase, origin="book_title")
        record["occurrences"].update(occurrences)
        records.append(record)
    return records


def _section_digest_candidates(
    sections: Sequence[Any],
    paragraphs: Sequence[str],
    *,
    min_support: int,
) -> List[Dict[str, Any]]:
    grouped: Dict[str, Dict[str, Any]] = {}
    valid_units: set[str] = set()
    for position, digest in enumerate(sections or []):
        if not isinstance(digest, Mapping):
            continue
        if str(digest.get("status") or "") == "deterministic_fallback":
            continue
        unit = str(digest.get("unit_id") or f"digest-{position}")
        valid_units.add(unit)
        for field, origin in (("key_entities", "section_entity"),
                              ("key_terms", "section_term")):
            values = digest.get(field) or []
            if isinstance(values, str):
                values = [values]
            for value in values:
                source = _clean_candidate(_without_possessive(_clean_candidate(value)))
                if not _candidate_is_usable(source):
                    continue
                key = source.casefold()
                record = grouped.get(key)
                if record is None:
                    record = _raw_candidate(source, origin=origin, unit=unit)
                    grouped[key] = record
                else:
                    record["origins"].add(origin)
                    record["digest_units"].add(unit)
    requested = max(1, int(min_support or 0))
    threshold = min(requested, max(1, len(valid_units)))
    out: List[Dict[str, Any]] = []
    for record in grouped.values():
        if len(record["digest_units"]) < threshold:
            continue
        occurrences = find_occurrences(record["source"], list(paragraphs))
        if not occurrences:
            continue
        record["occurrences"].update(occurrences)
        out.append(record)
    return out


def _proper_group_surfaces(text: str) -> List[Tuple[str, int]]:
    tokens = list(_PROPER_TOKEN_RE.finditer(text))
    out: List[Tuple[str, int]] = []
    index = 0
    while index < len(tokens):
        match = tokens[index]
        token = _without_possessive(match.group(0))
        if not _is_capitalized_token(token):
            index += 1
            continue
        group = [token]
        cursor = index
        while cursor + 1 < len(tokens):
            gap = text[tokens[cursor].end():tokens[cursor + 1].start()]
            nxt = _without_possessive(tokens[cursor + 1].group(0))
            if _PROPER_JOIN_GAP_RE.match(gap) and _is_capitalized_token(nxt):
                group.append(nxt)
                cursor += 1
            else:
                break
        if 1 < len(group) <= 4:
            out.append((" ".join(group), match.start()))
        for part_match in tokens[index:cursor + 1]:
            part = _without_possessive(part_match.group(0))
            if _is_capitalized_token(part):
                out.append((part, part_match.start()))
        index = cursor + 1
    return out


def _is_sentence_start(text: str, position: int) -> bool:
    cursor = position - 1
    while cursor >= 0 and text[cursor] in " \t\r":
        cursor -= 1
    if cursor < 0:
        return True
    return text[cursor] in _SENTENCE_BOUNDARY


def _scan_proper_noun_records(
    paragraphs: Sequence[str],
    *,
    min_segments: int = PROPER_NOUN_MIN_SEGMENTS,
) -> List[Dict[str, Any]]:
    grouped: Dict[str, Dict[str, Any]] = {}
    for index, raw_text in enumerate(paragraphs or []):
        text = str(raw_text or "")
        if not text:
            continue
        for surface, position in _proper_group_surfaces(text):
            if not _candidate_is_usable(surface):
                continue
            key = surface.casefold()
            record = grouped.get(key)
            if record is None:
                record = _raw_candidate(surface, origin="proper_noun_scan")
                grouped[key] = record
            record["occurrences"].add(index)
            if not _is_sentence_start(text, position):
                record["non_initial"] = True
    threshold = max(1, int(min_segments or 0))
    out: List[Dict[str, Any]] = []
    for record in grouped.values():
        if len(record["occurrences"]) < threshold:
            continue
        if not record.get("non_initial") and len(record["source"].split()) == 1:
            continue
        out.append(record)
    return out


def _public_candidate(candidate: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "source": candidate["source"],
        "source_aliases": list(dict.fromkeys(candidate.get("source_aliases") or [])),
        "occurrences": sorted(candidate.get("occurrences") or []),
        "digest_support": len(candidate.get("digest_units") or []),
        "origins": sorted(candidate.get("origins") or []),
    }


def scan_proper_nouns(
    paragraphs: Sequence[str],
    *,
    min_segments: int = PROPER_NOUN_MIN_SEGMENTS,
) -> List[Dict[str, Any]]:
    """Deterministic full-text proper-noun scan (no model call).

    Returns repeated capitalized names/phrases appearing in at least
    ``min_segments`` distinct source segments.  A candidate must occur at
    least once away from a sentence boundary (so ordinary sentence-initial
    words are not promoted); all occurrences are still recorded.
    """
    return [
        _public_candidate(record)
        for record in _scan_proper_noun_records(
            paragraphs, min_segments=min_segments)
    ]


def build_document_term_candidates(
    paragraphs: Sequence[str],
    section_digests: Optional[Sequence[Any]] = None,
    *,
    min_digest_support: int = SECTION_DIGEST_MIN_SUPPORT,
    min_proper_noun_segments: int = PROPER_NOUN_MIN_SEGMENTS,
    limit: int = DOCUMENT_CANDIDATE_LIMIT,
    include_proper_nouns: bool = True,
) -> List[Dict[str, Any]]:
    """Aggregate title, digest entities/terms and full-text proper nouns.

    The result is deterministic, sorted by occurrence count, capped to
    ``limit`` (default 30), and carries no invented translation.  Candidate
    fields: ``source``, ``source_aliases``, ``occurrences``,
    ``digest_support``, ``origins``.
    """
    raw = _book_title_candidate_records(paragraphs)
    raw.extend(_section_digest_candidates(
        section_digests or [], paragraphs, min_support=min_digest_support))
    if include_proper_nouns:
        raw.extend(_scan_proper_noun_records(
            paragraphs, min_segments=min_proper_noun_segments))
    merged: Dict[str, Dict[str, Any]] = {}
    for candidate in raw:
        key = _candidate_key(candidate["source"])
        existing = merged.get(key)
        if existing is None:
            merged[key] = candidate
        else:
            _merge_raw_candidate(existing, candidate)
    # A scanned short form ("Strip", "Mara") belongs to the digest/summary
    # phrase that already contains it ("the Strip", "Mara Kestrel").
    for key, candidate in list(merged.items()):
        if candidate is not merged.get(key):
            continue
        for other_key, other in merged.items():
            if other_key == key or other is candidate:
                continue
            if not _contains_candidate_word(other["source"], candidate["source"]):
                continue
            if len(candidate["source"].split()) == 1 \
                    and len(other["source"].split()) > 1 \
                    and candidate["source"] not in other["source_aliases"]:
                other["source_aliases"].append(candidate["source"])
            _merge_raw_candidate(other, candidate)
            merged.pop(key, None)
            break
    # Full name + given name/surname: merge unambiguously owned single-token
    # forms into the multi-word full name, preserving them as source_aliases.
    multiword = [
        (key, candidate) for key, candidate in merged.items()
        if 1 < len(candidate["source"].split()) <= 4
        and str(candidate["source"].split()[0]).casefold() not in {"the", "a", "an"}
    ]
    for full_key, full in multiword:
        if full_key not in merged:
            continue
        for token in full["source"].split():
            token_key = token.casefold()
            if len(token_key) < 2 or token_key in _PROPER_STOPWORDS:
                continue
            single_owners = [
                key for key, candidate in merged.items()
                if key != full_key and len(candidate["source"].split()) == 1
                and candidate["source"].casefold() == token_key
            ]
            if len(single_owners) != 1:
                continue
            if any(
                    key != full_key and len(other["source"].split()) > 1
                    and token_key in [part.casefold() for part in other["source"].split()]
                    for key, other in merged.items()):
                continue
            short = merged.get(single_owners[0])
            if short is None:
                continue
            if short["source"] not in full["source_aliases"]:
                full["source_aliases"].append(short["source"])
            _merge_raw_candidate(full, short)
            merged.pop(single_owners[0], None)
    result: List[Dict[str, Any]] = []
    for candidate in merged.values():
        result.append(_public_candidate(candidate))
    result.sort(key=lambda item: (
        -len(item["occurrences"]), -item["digest_support"],
        item["source"].casefold(), item["source"]))
    cap = max(0, int(limit or 0))
    return result[:cap] if cap else result


def _frequent_phrases(paragraphs):
    """Surface recurring noun-like compounds missed by the sampled windows."""
    counts = Counter()
    stop = _PROPER_STOPWORDS | {"were", "have", "been", "would", "could", "should",
                                "will", "their", "there", "which", "other", "than",
                                "such", "that", "these", "those", "from", "with"}
    for text in paragraphs:
        words = re.findall(r"[a-zÀ-ÿ]{4,}|[^\s]", unicodedata.normalize("NFKC", str(text or "")).lower())
        counts.update({a + " " + b for a, b in zip(words, words[1:])
                       if min(len(a), len(b)) >= 4 and a not in stop and b not in stop})
    return [word for word, n in sorted(counts.items(), key=lambda x: (-x[1], x[0]))[:30]
            if n >= 5]


def extract_auto_terms_v2(
    paragraphs: List[str],
    target_lang: str,
    provider: str,
    api_key: str,
    model: str,
    document_profile: Optional[models.DocumentProfile] = None,
    sections: Optional[List[Dict[str, Any]]] = None,
    call_llm: Optional[Callable] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
    section_digests: Optional[Sequence[Any]] = None,
    reserved_sources: Optional[Iterable[str]] = None,
    min_digest_support: int = SECTION_DIGEST_MIN_SUPPORT,
    min_proper_noun_segments: int = PROPER_NOUN_MIN_SEGMENTS,
    candidate_limit: int = DOCUMENT_CANDIDATE_LIMIT,
) -> Tuple[List[models.GlossaryEntry], List[str]]:
    """分布式术语候选提取。返回 (entries, warnings)。

    entries：status=candidate，occurrences 为全部 segment_id，evidence 为
    model_knowledge（无 URL），domain/scope 来自画像或按出现位置推断。
    失败：返回 ([] , [warning])，绝不静默宣称成功。
    """
    def _is_cancelled() -> bool:
        return bool(cancel_check and cancel_check())

    if _is_cancelled():
        raise RuntimeError("任务已请求取消")

    warnings: List[str] = []
    rejected_zero_occurrence: List[str] = []
    rejected_ambiguous: List[str] = []
    samples = distributed_sample(paragraphs)
    if not samples:
        return [], ["术语抽取失败：无文本样本"]

    sample_text = "\n\n".join(
        f"【样本 {w['window'] + 1}，段落 {w['start_segment']}-{w['end_segment']}】\n{w['text']}"
        for w in samples
    )
    sys_prompt = _extract_system_prompt(target_lang, len(samples))
    frequent = _frequent_phrases(paragraphs)
    if frequent:
        sample_text += "\n【全文高频短语】" + " / ".join(frequent)
        sys_prompt += ("\n逐项核查全文高频短语。反复出现的学术概念和隐喻即使未出现在样本窗口也要单独收录，"
                       "与近义表达或语序不同的概念分别建条。普通搭配不收录。")
    if call_llm is None:
        import core
        call_llm = core.call_llm

    parsed = None
    last_err = "模型未返回内容"
    # 限流走全进程共享的 provider 闸门；这条路径以前是自己循环 `sleep(1)` 15 次，
    # 是同一限流问题的第二套实现（而且 15 秒固定、与真实退避无关）。
    controller = _get_request_controller(provider, model)
    for _attempt in range(3):
        if _is_cancelled():
            raise RuntimeError("任务已请求取消")
        try:
            controller.acquire(_is_cancelled)
            res = call_llm(provider, api_key, model, sys_prompt, sample_text, temperature=0.1)
            controller.note_success()
            parsed = _parse_term_array(res)
            if parsed is None:
                raise ValueError("返回内容不是合法 JSON 数组")
            break
        except Exception as e:
            from .workflow_errors import raise_if_fatal
            raise_if_fatal(e)
            if "任务已请求取消" in str(e) or "请求取消" in str(e) or _is_cancelled():
                raise RuntimeError("任务已请求取消") from e
            last_err = str(e)
            if "429" in last_err or "RESOURCE_EXHAUSTED" in last_err \
                    or "rate limit" in last_err.lower():
                controller.note_rate_limited()
                continue
            break
    extraction_failed = parsed is None
    if extraction_failed:
        warnings.append("术语抽取失败（限流或返回格式异常），已跳过该步骤；"
                        "可稍后点击“继续处理”重试。")
        parsed = []

    reserved = {
        _candidate_key(value) for value in (reserved_sources or [])
        if _candidate_key(value)
    }
    profile_domain = (document_profile or {}).get("domain") or ""
    sections = sections or (document_profile or {}).get("sections") or []
    merged: Dict[str, models.GlossaryEntry] = {}
    for item in parsed:
        if not isinstance(item, dict):
            continue
        src = str(item.get("Source") or item.get("source") or "").strip()
        tgt = str(item.get("Target") or item.get("target") or "").strip()
        if len(src) <= 1 or not tgt:
            continue
        occurrences = find_occurrences(src, paragraphs)
        if not occurrences:
            rejected_zero_occurrence.append(src)
            continue
        if src.casefold() in reserved:
            continue
        if re.search(r"\s/\s", tgt):
            rejected_ambiguous.append(src)
            continue
        key = src.casefold()
        existing = merged.get(key)
        if existing is None:
            entry = models.normalize_glossary_entry({
                "source": src, "target": tgt,
                "domain": str(item.get("domain") or "").strip() or profile_domain,
                "scope": _assign_scope({"occurrences": occurrences}, sections),
                "status": "candidate",
                "source_status": (
                    "unapproved"
                    if script_leak.target_off_script(src, tgt, target_lang)
                    else "auto"),
                "occurrences": occurrences,
                "evidence": [{
                    "evidence_type": "model_knowledge",
                    "source_name": "",
                    "note": "自动抽取（模型知识，未经人工核实）",
                    "quote": "",
                    "url": "",
                    "confidence": 0.5,
                }],
            })
            if entry is not None:
                merged[key] = entry
        else:
            # 合并重复候选：并集 occurrences；保留首次译名
            occ = set(existing["occurrences"]) | set(occurrences)
            existing["occurrences"] = sorted(occ)

    if rejected_zero_occurrence:
        sample = "、".join(rejected_zero_occurrence[:5])
        warnings.append(
            f"已跳过 {len(rejected_zero_occurrence)} 个原文无命中的自动术语候选"
            + (f"（如：{sample}）" if sample else ""))
    if rejected_ambiguous:
        sample = "、".join(rejected_ambiguous[:5])
        warnings.append(
            f"已跳过 {len(rejected_ambiguous)} 个带多选译名的自动术语候选"
            + (f"（如：{sample}）" if sample else ""))

    entries = list(merged.values())
    digest_has_content = any(
        isinstance(item, Mapping)
        and str(item.get("status") or "") != "deterministic_fallback"
        and (item.get("key_entities") or item.get("key_terms"))
        for item in section_digests or [])
    title_phrases = book_title_phrases(paragraphs)
    if digest_has_content or title_phrases:
        existing = {str(entry.get("source") or "").casefold() for entry in entries}
        for candidate in build_document_term_candidates(
                paragraphs, section_digests,
                min_digest_support=min_digest_support,
                min_proper_noun_segments=min_proper_noun_segments,
                limit=candidate_limit,
                include_proper_nouns=digest_has_content):
            key = str(candidate["source"] or "").casefold()
            keys = {key} | {
                str(alias or "").casefold()
                for alias in candidate.get("source_aliases") or []}
            if not key or key in existing or keys & reserved:
                continue
            origins = candidate.get("origins") or []
            if "book_title" in origins:
                source_kind = "书名/副标题核心概念"
                note = (
                    "译名待核实：核心概念（书名/副标题），"
                    "未编造译名；请人工填写译名后锁定。")
            else:
                source_kind = "章节摘要" if any(
                    str(origin).startswith("section_") for origin in origins) else "全文专名扫描"
                note = (
                    "译名待核实：来自" + source_kind
                    + "，未编造译名；请人工填写译名后锁定。")
            entry = models.normalize_glossary_entry({
                "source": candidate["source"],
                "source_aliases": candidate.get("source_aliases") or [],
                "target": "",
                "preferred": "",
                "proposed_target": "",
                "behavior": "translate",
                "status": "candidate",
                "source_status": "auto",
                "domain": profile_domain,
                "scope": _assign_scope(
                    {"occurrences": candidate["occurrences"]}, sections),
                "note": note,
                "confidence": 0.3,
                "occurrences": candidate["occurrences"],
                "evidence": [{
                    "evidence_type": "model_knowledge",
                    "source_name": "",
                    "note": note,
                    "quote": "",
                    "url": "",
                    "confidence": 0.3,
                }],
            })
            if entry is None:
                continue
            entries.append(entry)
            existing.add(key)
    if extraction_failed and not entries:
        return [], warnings
    for e in entries:
        if not e.get("scope"):
            e["scope"] = _assign_scope(e, sections)
        if not str(e.get("note") or "").startswith("译名待核实"):
            e["confidence"] = 0.5
    title_keys = {_candidate_key(phrase) for phrase in title_phrases}
    for e in entries:
        if e.get("behavior") != "translate" or e.get("status") == "rejected":
            continue
        source_key = _candidate_key(e.get("source"))
        aliases = {_candidate_key(alias) for alias in e.get("source_aliases") or []}
        is_title = bool(({source_key} | aliases) & title_keys)
        high_frequency = len(e.get("occurrences") or []) >= CORE_CONCEPT_MIN_OCCURRENCES
        if not (is_title or high_frequency):
            continue
        kind = "书名/副标题核心概念" if is_title else "高频核心概念"
        note = str(e.get("note") or "")
        if CORE_CONCEPT_NOTE_MARKER not in note:
            prefix = f"{CORE_CONCEPT_NOTE_MARKER}（{kind}）：请确认译名后锁定"
            e["note"] = prefix + (f"；{note}" if note else "")
    return entries, warnings


# ---------------- 整段多模式匹配器（相关术语选择热路径）----------------
#
# `select_glossary_for_segments` 的旧形状是 G×S 次 `entry_matches()`：每条术语对每个
# 段落各编译/查找一次模式。这里改成**按术语表 revision 缓存的前缀树匹配器**：
# 一次扫描一个段落，同时找出该段出现的所有术语；编译成本按 revision 摊薄。
#
# 等价性由构造保证，而不是靠近似：
# - CJK / 字面词（含 CJK 字符的术语）：前缀树逐字符精确走，`re.IGNORECASE` 不参与，
#   与 `term_matches` 的「子串即命中」完全一致；
# - ASCII / 混合词：前缀树节点按 term 字符存储，文本字符到 term 字符的跳转表由
#   `re.compile(re.escape(term_char), re.IGNORECASE).fullmatch(text_char)` 逐字符判定，
#   因此 IGNORECASE 的 Unicode 特例（İ/ı、ſ、µ、K…）也逐一复现；
#   命中后再按 `[A-Za-z0-9_]` 做词边界校验，与 `_term_pattern` 的 lookaround 相同。


# IGNORECASE 下 `[A-Za-z0-9_]` 还会匹配 İ/ı/ſ/K 等 Unicode 特例，直接用
# re.fullmatch 判定才能与 `_term_pattern` 的 lookaround 逐字符一致。
_WORD_BOUNDARY_CHAR = re.compile(r"[A-Za-z0-9_]", re.IGNORECASE)


def _is_word_char(ch: str) -> bool:
    """与 `_term_pattern` 的 `[A-Za-z0-9_]`（IGNORECASE）完全一致。"""
    if not ch:
        return False
    if ch.isascii():
        return ch.isalnum() or ch == "_"
    return _WORD_BOUNDARY_CHAR.fullmatch(ch) is not None


#: 前缀树节点：字符边与终止词形分开存，术语里的字面 `#`（如 C#）不会与终止标记冲突。
#: 构造完成后**冻结**（`ends` 变 frozenset、children 不再写入），运行期只读，
#: 因此多线程共享同一个 matcher 不会写同一份节点数据（#101/#102）。
class _TrieNode:
    __slots__ = ("children", "ends")

    def __init__(self) -> None:
        self.children: Dict[str, "_TrieNode"] = {}
        self.ends: set = set()


class _SegmentMatcher:
    """一张术语表的多模式前缀树：每个段落扫一遍即可得到全部命中的词形。

    只缓存**词形**到节点的映射，不缓存 entry 下标：调用方用自己的当前条目把
    命中的词形解释成 entry，因此下标/行位置/条目结构变化都不会串用结果。
    """

    __slots__ = ("revision", "_word_root", "_plain_root",
                 "_word_chars", "_patterns", "_local", "_morph_forms",
                 "_exact_terms", "_case_sensitive_terms")

    #: Per-thread memo caps: the memo is a pure cache, so dropping it never
    #: changes results; the cap only keeps a long session from growing it without
    #: bound (the old shared `_transitions` grew with every distinct char).
    _MEMO_LIMIT = 50_000

    def __init__(self, revision: str, terms: Iterable[str],
                 exact_terms: Optional[Iterable[str]] = None,
                 case_sensitive_terms: Optional[Iterable[str]] = None):
        self.revision = revision
        self._exact_terms = frozenset(
            str(term or "").strip().casefold() for term in exact_terms or ()
            if str(term or "").strip())
        self._case_sensitive_terms = frozenset(
            str(term or "").strip() for term in case_sensitive_terms or ()
            if str(term or "").strip())
        self._word_root = _TrieNode()
        self._plain_root = _TrieNode()
        word_chars: set = set()
        nodes: List[_TrieNode] = []
        for term in terms:
            root = self._plain_root if _CJK_RE.search(term) else self._word_root
            scan_term = term if root is self._plain_root else normalize_match_text(term)
            node = root
            for ch in scan_term:
                if root is self._word_root:
                    word_chars.add(ch)
                node = node.children.setdefault(ch, _TrieNode())
                nodes.append(node)
            node.ends.add(term)
        # Freeze the trie: runtime never writes a node again, so any number of
        # threads may share one matcher without touching the same mutable state.
        for node in nodes:
            if node.ends:
                node.ends = frozenset(node.ends)
        self._word_chars = tuple(word_chars)
        # Compiled per term char once; `re.Pattern` objects are thread-safe for
        # matching, and the table itself is never mutated after construction.
        self._patterns: Dict[str, "re.Pattern[str]"] = {
            term_ch: re.compile(re.escape(term_ch), re.IGNORECASE)
            for term_ch in self._word_chars}
        # Per-thread memo: (transitions, aliases).  A private dict per thread is
        # what keeps the hot path lock-free and still amortises alias lookups.
        self._local = threading.local()
        # 受控词形关系表：仅在长词形包住短词形时用于判断两者是否同一词形族。
        self._morph_forms = {
            term: frozenset(form.casefold()
                            for form in morphological_source_forms(term))
            for term in terms}

    def _memo(self) -> Tuple[dict, dict]:
        memo = getattr(self._local, "memo", None)
        if memo is None:
            memo = self._local.memo = ({}, {})
        return memo

    def _step(self, node: _TrieNode, ch: str, *, word: bool,
              transitions: dict):
        key = (id(node), ch, word)
        cached = transitions.get(key)
        if cached is not None:
            return cached
        children: List[_TrieNode] = []
        ends: frozenset = frozenset()
        if word:
            for term_ch in self._alias_chars(ch):
                child = node.children.get(term_ch)
                if child is not None:
                    children.append(child)
                    ends = ends | child.ends
        else:
            child = node.children.get(ch)
            if child is not None:
                children.append(child)
                ends = child.ends
        result = (tuple(children), ends)
        if len(transitions) >= self._MEMO_LIMIT:
            transitions.clear()
        transitions[key] = result
        return result

    def _alias_chars(self, ch: str) -> Tuple[str, ...]:
        """此文本字符在 IGNORECASE 下可对应哪些 term 字符（逐字符精确判定）。"""
        _, aliases = self._memo()
        cached = aliases.get(ch)
        if cached is None:
            cached = tuple(
                term_ch for term_ch, pattern in self._patterns.items()
                if term_ch == ch or pattern.fullmatch(ch))
            if len(aliases) >= self._MEMO_LIMIT:
                aliases.clear()
            aliases[ch] = cached
        return cached

    def matching_terms(self, text: str) -> frozenset:
        """返回该段命中的**词形**集合（与 entry 下标/条目结构无关）。

        返回不可变集合，且运行期只读这份 matcher——多线程并发调用安全
        （每个线程用自己的 memo，构建期数据已冻结）。
        """
        hits: set = set()
        cjk_hits: List[Tuple[int, int, str]] = []
        word_hits: List[Tuple[int, int, str]] = []
        rejected_sensitive: List[Tuple[int, int, str]] = []
        if not text:
            return frozenset()
        norm_text, _starts, _ends = _normalize_match_text_with_map(text)
        n = len(text)
        nn = len(norm_text)
        plain_root = self._plain_root
        word_root = self._word_root
        has_plain = bool(plain_root.children)
        has_word = bool(word_root.children)
        transitions, _ = self._memo()
        if has_plain:
            for i in range(n):
                # CJK / 字面词：精确字符逐字走，无大小写折叠；命中先收集区间，
                # 扫描结束后按最长匹配优先去掉落在更长术语词内的短术语。
                active = [plain_root]
                for j in range(i, n):
                    next_active = []
                    for node in active:
                        children, ends = self._step(node, text[j], word=False,
                                                    transitions=transitions)
                        if ends:
                            end = j + 1
                            for hit_term in ends:
                                cjk_hits.append((i, end, hit_term))
                        next_active.extend(children)
                    if not next_active:
                        break
                    active = next_active
        if has_word:
            for i in range(nn):
                # ASCII / 混合词：IGNORECASE 别名跳转 + ASCII 词边界（在连字归一化文本上扫描）。
                if (norm_text[i].isspace()
                        or (i > 0 and _is_word_char(norm_text[i - 1]))):
                    continue
                active = [word_root]
                left_hyphen = i > 0 and norm_text[i - 1] == "-"
                for j in range(i, nn):
                    next_active = []
                    for node in active:
                        children, ends = self._step(node, norm_text[j], word=True,
                                                    transitions=transitions)
                        if ends and (j + 1 >= nn or not _is_word_char(norm_text[j + 1])):
                            end = j + 1
                            right_hyphen = end < nn and norm_text[end] == "-"
                            for hit_term in ends:
                                if (hit_term.casefold() not in self._exact_terms
                                        and normalize_match_text(hit_term).casefold()
                                        not in self._exact_terms
                                        and (left_hyphen or right_hyphen)):
                                    continue
                                if (hit_term in self._case_sensitive_terms
                                        and norm_text[i:end] != normalize_match_text(hit_term)):
                                    rejected_sensitive.append((i, end, hit_term))
                                    continue
                                if not _name_instead_of_acronym(
                                        normalize_match_text(hit_term), norm_text, i, end):
                                    word_hits.append((i, end, hit_term))
                        next_active.extend(children)
                    if not next_active:
                        break
                    active = next_active
        if cjk_hits:
            # 起点升序、同起点长者优先：若当前区间终点不超过此前最长区间终点，
            # 它就被某个更长的术语出现完全包住，按最长匹配优先跳过。
            cjk_hits.sort(key=lambda item: (item[0], -(item[1] - item[0])))
            max_end = -1
            for _start, end, hit_term in cjk_hits:
                if end > max_end:
                    hits.add(hit_term)
                    max_end = end
        if word_hits:
            if rejected_sensitive:
                # A base hit may be only the prefix of a rejected case-sensitive
                # possessive (e.g. ``Violet`` inside lowercase ``violet's``).
                word_hits = [
                    item for item in word_hits
                    if not any(start <= item[0] and item[1] <= end
                               and (start < item[0] or end > item[1])
                               and term.startswith(item[2])
                               for start, end, term in rejected_sensitive)
                ]
            # 英文词形：仅当短词形被更长词形完全包住、且两者受控词形相关时
            # 才跳过短词形（如 Smith's 内的 Smith），不影响 C/C# 等既有行为。
            word_hits.sort(key=lambda item: (item[0], -(item[1] - item[0])))
            kept_word: List[Tuple[int, int, str]] = []
            morph_forms = self._morph_forms
            for start, end, hit_term in word_hits:
                contained = False
                for kept_start, kept_end, kept_term in kept_word:
                    if kept_start <= start and kept_end >= end \
                            and (kept_start < start or kept_end > end) \
                            and len(kept_term) > len(hit_term):
                        if (kept_term.casefold() in morph_forms.get(hit_term, ())
                                or hit_term.casefold() in morph_forms.get(kept_term, ())):
                            contained = True
                            break
                if not contained:
                    kept_word.append((start, end, hit_term))
            hits.update(hit_term for _start, _end, hit_term in kept_word)
        return frozenset(hits)

    def raw_matching_terms(self, text: str) -> frozenset:
        """返回该段出现的全部词形（不做最长/大小写/连字符过滤的候选超集）。"""
        hits: set = set()
        if not text:
            return frozenset()
        norm_text = normalize_match_text(text)
        n = len(text)
        nn = len(norm_text)
        plain_root = self._plain_root
        word_root = self._word_root
        has_plain = bool(plain_root.children)
        has_word = bool(word_root.children)
        transitions, _ = self._memo()
        if has_plain:
            for i in range(n):
                active = [plain_root]
                for j in range(i, n):
                    next_active = []
                    for node in active:
                        children, ends = self._step(node, text[j], word=False,
                                                    transitions=transitions)
                        if ends:
                            hits.update(ends)
                        next_active.extend(children)
                    if not next_active:
                        break
                    active = next_active
        if has_word:
            for i in range(nn):
                if (norm_text[i].isspace()
                        or (i > 0 and _is_word_char(norm_text[i - 1]))):
                    continue
                active = [word_root]
                for j in range(i, nn):
                    next_active = []
                    for node in active:
                        children, ends = self._step(node, norm_text[j], word=True,
                                                    transitions=transitions)
                        if ends and (j + 1 >= nn or not _is_word_char(norm_text[j + 1])):
                            hits.update(ends)
                        next_active.extend(children)
                    if not next_active:
                        break
                    active = next_active
        return frozenset(hits)


#: 与 `compiled_glossary` 一样按内容修订号键控；只缓存派生结构，不缓存条目。
_MATCHER_CACHE: "OrderedDict[str, _SegmentMatcher]" = OrderedDict()
_MATCHER_CACHE_MAX_REVISIONS = 8
_MATCHER_CACHE_LOCK = threading.Lock()
_MATCHER_STATS: Dict[str, int] = {"builds": 0, "hits": 0, "evictions": 0}


def _matcher_terms(entries: Sequence[Mapping[str, Any]]) -> Tuple[str, ...]:
    """进树的词形集合：所有条目的 matching_source_forms，按内容排序去重。

    status/行位置/条目归属不进词形集合——调用方自己按当前条目解释命中词形，
    所以 rejected 条目只影响调用方的筛选，不会让匹配器缓存串用。
    """
    terms: set = set()
    for entry in entries:
        terms.update(matching_source_forms(entry))
    return tuple(sorted(terms))


def _matcher_exact_terms(entries: Sequence[Mapping[str, Any]]) -> Tuple[str, ...]:
    """术语表的显式源词/别名（基形），用于区分基形与屈折变体的连字符边界。"""
    exact: set = set()
    for entry in entries:
        exact.update(source_forms(entry))
    return tuple(sorted(exact))


def _matcher_case_sensitive_terms(entries: Sequence[Mapping[str, Any]]
                                  ) -> Tuple[str, ...]:
    """由大写开头术语生成的屈折/所有格变体（必须按生成的大小写精确命中）。"""
    explicit: set = set()
    sensitive: set = set()
    for entry in entries:
        bases = source_forms(entry)
        explicit.update(bases)
        for base in bases:
            if not _proper_case_term(base):
                continue
            forms = morphological_source_forms(base)
            for form in forms[1:]:
                if form.casefold() != base.casefold():
                    sensitive.add(form)
    # 显式基形/别名永远保持历史大小写不敏感语义。
    return tuple(sorted(sensitive - explicit))


def _matcher_revision(terms: Iterable[str]) -> str:
    """词形集合修订号：带长度前缀与排序，避免 "A"+"BC" 与 "AB"+"C" 撞键。"""
    digest = hashlib.sha1()
    for term in terms:
        payload = term.encode("utf-8")
        digest.update(str(len(payload)).encode("ascii"))
        digest.update(b":")
        digest.update(payload)
        digest.update(b"\x00")
    return digest.hexdigest()


def segment_matcher(entries: Sequence[Mapping[str, Any]],
                    revision: Optional[str] = None) -> _SegmentMatcher:
    """取（必要时构造）整段匹配器；键为词形集合的内容修订号。"""
    terms = _matcher_terms(entries)
    exact_terms = _matcher_exact_terms(entries)
    sensitive_terms = _matcher_case_sensitive_terms(entries)
    if revision is None:
        revision = _matcher_revision(
            tuple(terms) + ("\x00exact\x00",) + exact_terms
            + ("\x00case\x00",) + sensitive_terms)
    with _MATCHER_CACHE_LOCK:
        cached = _MATCHER_CACHE.get(revision)
        if cached is not None:
            _MATCHER_CACHE.move_to_end(revision)
            _MATCHER_STATS["hits"] += 1
            return cached
    built = _SegmentMatcher(revision, terms, exact_terms, sensitive_terms)
    with _MATCHER_CACHE_LOCK:
        cached = _MATCHER_CACHE.get(revision)
        if cached is not None:
            _MATCHER_CACHE.move_to_end(revision)
            _MATCHER_STATS["hits"] += 1
            return cached
        _MATCHER_CACHE[revision] = built
        _MATCHER_STATS["builds"] += 1
        while len(_MATCHER_CACHE) > _MATCHER_CACHE_MAX_REVISIONS:
            _MATCHER_CACHE.popitem(last=False)
            _MATCHER_STATS["evictions"] += 1
    return built


def segment_matcher_cache_info() -> Dict[str, int]:
    """匹配器缓存规模（测试与审计用；不参与匹配逻辑）。"""
    with _MATCHER_CACHE_LOCK:
        return {
            "revisions": len(_MATCHER_CACHE),
            "max_revisions": _MATCHER_CACHE_MAX_REVISIONS,
            **{f"stat_{k}": v for k, v in _MATCHER_STATS.items()},
        }


def reset_segment_matcher_cache() -> None:
    """清空匹配器缓存（测试用；匹配结果与缓存无关）。"""
    with _MATCHER_CACHE_LOCK:
        _MATCHER_CACHE.clear()
        _MATCHER_STATS.update(builds=0, hits=0, evictions=0)


def source_hit_entry_indexes(
        entries: Sequence[Mapping[str, Any]],
        texts: Sequence[str],
        matcher: Optional["CompiledGlossary"] = None,
        *,
        coverage_entries: Optional[Sequence[Mapping[str, Any]]] = None,
) -> List[frozenset]:
    """逐段返回命中的条目下标集合；候选由一次合并扫描找出后再精确核验。"""
    entry_list = list(entries)
    compiled = matcher if matcher is not None \
        else compiled_glossary(entry_list)
    scan = segment_matcher(entry_list)
    owners: Dict[str, List[int]] = {}
    for index, entry in enumerate(entry_list):
        for form in matching_source_forms(entry):
            owners.setdefault(form, []).append(index)
    results: List[frozenset] = []
    for text in texts:
        value = str(text or "")
        candidates: set = set()
        for form in scan.raw_matching_terms(value):
            candidates.update(owners.get(form, ()))
        results.append(frozenset(
            index for index in candidates
            if entry_source_hit(entry_list[index], value, compiled,
                                entries=coverage_entries)))
    return results


# ---------------- 相关术语选择 ----------------

def prompt_glossary_entries(entries):
    entries = list(entries)
    locked = [e for e in entries if e.get("status") == "locked" and e.get("behavior") == "translate"]
    marked = any(e.get("source_status") for e in locked)
    kept = []
    for e in entries:
        if e.get("status") != "locked" and e.get("source_status") == "unapproved":
            continue
        if (e.get("status") != "locked" and e.get("behavior") == "translate"
                and (e.get("source_status") == "auto"
                     or (not e.get("source_status") and marked))):
            src, tgt = str(e.get("source") or ""), str(e.get("target") or e.get("preferred") or "")
            if any((target := str(t.get("preferred") or t.get("target") or "")) and not term_matches(target, tgt)
                   and entry_matches(t, src) for t in locked):
                continue
        kept.append(e)
    return kept


def select_glossary_for_segments(
    segments: List[str],
    glossary: List[models.GlossaryEntry],
    document_profile: Optional[models.DocumentProfile] = None,
    section_profile: Optional[Dict[str, Any]] = None,
    max_provisional: int = 5,
    segment_ids: Optional[Sequence[int]] = None,
    concept_decisions: Any = None,
    state: Any = None,
) -> Tuple[List[models.GlossaryEntry], List[str]]:
    """为当前批次筛选相关术语。返回 (selected_entries, injected_entry_ids)。

    规则：
    1. 只注入当前批次原文实际出现的 locked translate 条目；
    2. 只注入当前批次实际出现的 preserve 条目；
    3. provisional 条目只能作为建议，数量受限（max_provisional）；
    4. 支持 scope：global / document / section:<id> / segment:<id>；
    5. 大小写差异与词边界匹配（term_matches），避免短词 substring 误命中；
    6. rejected 条目永不注入。

    segment_ids 与 segments 逐段对齐，使用文档全局段号；省略时沿用批内下标。
    """
    if not segments:
        return [], []
    from folith import metalinguistic as _meta
    protection_on = _meta.protection_enabled(document_profile)
    concept = _concept_input(concept_decisions, state)
    contextual_cards = {} if concept is None or concept.disabled else {
        key: card for key, card in concept.decisions["cards"].items()
        if card.get("contextual_variants")
        or (card.get("adopted_from") and card.get("preferred_target"))}
    if not glossary and not protection_on and not contextual_cards:
        return [], []
    selected: List[models.GlossaryEntry] = []
    seen_ids = set()
    provisional_count = 0

    normalized = models.normalize_glossary(glossary)
    normalized = prompt_glossary_entries(normalized)
    # 一张术语表 -> 一份多模式匹配器（键为词形集合的内容修订号），逐段单遍扫描
    # 得到命中的**词形**；再由当前条目把词形解释成 entry。匹配器不存下标，
    # 因此删行、同词形不同结构、并发交替两张表都不会串用旧结果。
    matcher = segment_matcher(normalized)
    matched_terms = [matcher.matching_terms(s) for s in segments]
    term_owners: Dict[str, List[int]] = {}
    explicit_owners: Dict[str, set] = {}
    for index, e in enumerate(normalized):
        if e["status"] == "rejected":
            continue
        for term in matching_source_forms(e):
            term_owners.setdefault(term, []).append(index)
        for term in source_forms(e):
            explicit_owners.setdefault(term.casefold(), set()).add(index)
    hit_indexes: set = set()
    primary_form_sets: List[set] = []
    alias_form_sets: List[Dict[str, set]] = []
    for entry in normalized:
        primary_form_sets.append({
            form.casefold()
            for form in morphological_source_forms(str(entry.get("source") or ""))
        })
        aliases: Dict[str, set] = {}
        source_key = str(entry.get("source") or "").strip().casefold()
        for alias in entry.get("source_aliases") or []:
            text = str(alias or "").strip()
            if not text or text.casefold() == source_key:
                continue
            aliases[text.casefold()] = {
                form.casefold() for form in morphological_source_forms(text)
            }
        alias_form_sets.append(aliases)

    def _owner_hit(local_index: int, hits, owner: int,
                   owner_terms: List[str]) -> bool:
        if any(term.casefold() in primary_form_sets[owner]
               for term in owner_terms):
            return True
        aliases = alias_form_sets[owner]
        if not aliases:
            return False
        text = str(segments[local_index] or "")
        hit_set = [other for other in hits
                   if other.casefold() in explicit_owners
                   or other in term_owners]
        for term in owner_terms:
            term_cf = term.casefold()
            if not any(term_cf in forms for forms in aliases.values()):
                continue
            spans = _form_spans(term, text, None)
            if not spans:
                return True
            covers: List[Tuple[int, int]] = []
            for other in hit_set:
                other_cf = other.casefold()
                if other_cf == term_cf or len(other) <= len(term) \
                        or term_cf not in other_cf:
                    continue
                covers.extend(_form_spans(other, text, None))
            if not covers or any(
                    not any(cs <= start and end <= ce for cs, ce in covers)
                    for start, end in spans):
                return True
        return False

    entry_segments: Dict[int, List[int]] = {}
    for local_index, hits in enumerate(matched_terms):
        terms_by_owner: Dict[int, List[str]] = {}
        for term in hits:
            # 最长/精确优先：若命中的词形正是某些条目的显式源词/别名，则只归属
            # 这些条目；仅当没有任何条目显式拥有它时，才按受控词形变体归属。
            explicit = explicit_owners.get(term.casefold())
            owners = sorted(explicit) if explicit is not None \
                else term_owners.get(term, ())
            for owner in owners:
                terms_by_owner.setdefault(owner, []).append(term)
        for owner, owner_terms in terms_by_owner.items():
            if not _owner_hit(local_index, hits, owner, owner_terms):
                continue
            hit_indexes.add(owner)
            if concept is not None:
                bucket = entry_segments.setdefault(owner, [])
                if not bucket or bucket[-1] != local_index:
                    bucket.append(local_index)
    for index, e in enumerate(normalized):
        if e["status"] == "rejected" or index not in hit_indexes:
            continue
        # scope 过滤：当批次跨章节时，按命中段自身的 global_id / section_id 判断
        scope = (e.get("scope") or "").strip()
        if not models.is_book_wide_scope(scope):
            if scope.startswith("section:"):
                want_section = scope[8:]
                if section_profile and section_profile.get("section_id") == want_section:
                    pass
                elif document_profile:
                    ids = segment_ids if segment_ids is not None else range(len(segments))
                    matched_locals = entry_segments.get(index)
                    if matched_locals is None:
                        matched_locals = [
                            li for li, hits in enumerate(matched_terms)
                            if any(t in hits for t in matching_source_forms(e))
                        ]
                    if not any(
                            li < len(ids)
                            and _section_id_for_segment(
                                document_profile, section_profile, ids[li]) == want_section
                            for li in matched_locals):
                        continue
                else:
                    continue
            elif scope.startswith("segment:"):
                seg_id = scope[8:]
                ids = segment_ids if segment_ids is not None else range(len(segments))
                if not any(str(i) == seg_id for i in ids):
                    continue
            else:
                continue  # 未知 scope 不注入
        if e["status"] == "provisional":
            if provisional_count >= max_provisional:
                continue
            provisional_count += 1
        if e["id"] in seen_ids:
            continue
        seen_ids.add(e["id"])
        if concept is not None and e.get("behavior") == "translate":
            selected.append(_apply_concept_decision(
                e, concept, entry_segments.get(index, ()), segment_ids,
                document_profile, section_profile, segments))
        else:
            selected.append(e)
    if contextual_cards:
        from . import concept_prompt
        selected.extend(concept_prompt.prompt_only_entries(
            contextual_cards, segments,
            segment_ids if segment_ids is not None else range(len(segments)),
            set().union(*(_concept_keys(e) for e in normalized
                          if e["status"] != "rejected"))))
    # #867: opted-in metalinguistic spans are prompt-only preserve entries.
    # They are appended after normal selection, never persisted to the project
    # glossary, and never enter ``injected_ids`` (the durable-term guard).
    if protection_on:
        ids = (list(segment_ids) if segment_ids is not None
               else list(range(len(segments))))
        # Scope candidates to this batch's global segment ids.  A profile
        # candidate is attached to the segment where its metalinguistic frame
        # occurred; a normal same-word segment later in the batch must not
        # receive that preserve entry.
        candidates = [
            item for item in _meta.candidates_from_profile(document_profile)
            if int(item.get("segment_index", -1)) in (-1, *ids)
        ]
        batch_candidates = _meta.matching_candidates(candidates, segments)
        if not batch_candidates:
            fallback = []
            for item in _meta.candidates_for_paragraphs(segments):
                local = int(item.get("segment_index", -1))
                if 0 <= local < len(ids):
                    item = dict(item)
                    item["segment_index"] = ids[local]
                fallback.append(item)
            batch_candidates = [
                item for item in fallback
                if int(item.get("segment_index", -1)) in (-1, *ids)
            ]
            batch_candidates = _meta.matching_candidates(batch_candidates, segments)
        # If the same protected text also appears in a non-candidate segment
        # of this batch, a batch-wide preserve entry would leak onto that
        # ordinary occurrence.  Skip it here (the candidate QA still reports a
        # dropped protected span) rather than corrupting the normal sentence.
        filtered = []
        for item in batch_candidates:
            seg = int(item.get("segment_index", -1))
            if seg >= 0:
                occurrence_ids = [
                    ids[index] for index, segment in enumerate(segments)
                    if _meta.preserved_form_present(str(item.get("text") or ""), segment)
                ]
                if any(actual != seg for actual in occurrence_ids):
                    continue
            filtered.append(item)
        batch_candidates = filtered
        existing_sources = {str(e.get("source") or "") for e in selected}
        for entry in _meta.preserve_entries(batch_candidates):
            if entry["source"] in existing_sources:
                continue
            existing_sources.add(entry["source"])
            selected.append(entry)
    return selected, sorted(seen_ids)


#: 例外段落在提示词里引用的原文长度。
_EXCEPTION_QUOTE_CHARS = 60
_EXCEPTION_HEADER = "【概念例外（指定段落覆盖锁定术语，必须使用例外译名）】："


def _exception_label(source: Any) -> str:
    """用段落自己的文字指认例外段；没有原文可引时返回空串。

    请求里的序号是本批序号，拆批、缺段补译时还会变，全书段号对不上任何一行。
    """
    source = str(source or "").strip().split("\n")[0]
    if not source:
        return ""
    if len(source) <= _EXCEPTION_QUOTE_CHARS:
        return f"原文为「{source}」的段落"
    return f"原文开头为「{source[:_EXCEPTION_QUOTE_CHARS]}」的段落"


def _exception_group(entry: Mapping[str, Any], include_ids: bool
                     ) -> Tuple[List[str], bool]:
    """一个术语的例外行，以及是否覆盖了本批全部命中段。

    返回空列表表示这条例外写不出来（某段没有原文可引）。
    """
    exceptions = [x for x in entry.get("concept_exceptions") or []
                  if str(x.get("target") or "").strip()]
    targets = {str(x["target"]).strip() for x in exceptions}
    # 全部命中段同一个译名：一句话即可，拆批后的子批仍然成立。
    covers_all = (len(targets) == 1
                  and len(exceptions) == entry.get("concept_hit_count"))
    rows: List[Tuple[str, Any]] = []
    if covers_all:
        rows.append(("", exceptions[0]))
    else:
        sources = entry.get("concept_exception_sources") or {}
        for exception in exceptions:
            label = _exception_label(sources.get(exception.get("segment_id")))
            if not label:
                return [], False
            rows.append((label, exception))
    lines = []
    for label, exception in rows:
        name = " / ".join(source_forms(entry))
        target = str(exception["target"]).strip()
        line = (f"- {label}：{name} -> {target}" if label
                else f"- {name}：本批中该词一律用「{target}」")
        note = str(exception.get("note") or "").strip()
        if note:
            line += f"（{note}）"
        if include_ids:
            line += f"（ID: {entry['id']}）"
        lines.append(line)
    return lines, covers_all


_LOG = logging.getLogger(__name__)


def _append_exceptions(lines: List[str], groups: Sequence[tuple],
                       own_lines: Mapping[int, str]) -> None:
    """例外只用普通术语行剩下的篇幅，整条写入或整条省略，不截半句。

    例外覆盖全部命中段、或写不进去时，这个词自己的「首选译名」行也撤掉：
    对这些段落它是错的。
    """
    from .context import GLOSSARY_CHARS_LIMIT
    exception_lines: List[str] = []
    for entry, group, covers_all in groups:
        own = own_lines[id(entry)]
        cost = sum(len(line) + 1 for line in group)
        if not exception_lines:
            cost += len(_EXCEPTION_HEADER) + 1
        freed = len(own) + 1 if covers_all else 0
        used = len("\n".join([*lines, *exception_lines]))
        fits = bool(group) and used - freed + cost <= GLOSSARY_CHARS_LIMIT
        if fits:
            exception_lines.extend(group)
        else:
            _LOG.warning("concept exception omitted from prompt: entry %s", entry["id"])
        if covers_all or not fits:
            at = lines.index(own)
            del lines[at]
            # 小节里没有条目了，标题一并去掉。
            if lines[at - 1].startswith("【") and lines[at - 1].endswith("：") \
                    and (at == len(lines) or lines[at].startswith("【")):
                del lines[at - 1]
    if exception_lines:
        lines.extend([_EXCEPTION_HEADER, *exception_lines])


def glossary_block(entries: List[models.GlossaryEntry], *,
                   include_ids: bool = True, concept_decisions: Any = None,
                   state: Any = None) -> str:
    """把筛选后的条目渲染成注入翻译/审校 prompt 的文本块。

    默认带 entry ID（#234：便于在提示词审计里对上具体词条）。``include_ids=False``
    给「本来就没有 ID、也不该多出 ID」的调用点（定点重译）用：选择逻辑（scope、
    歧义过滤、别名）与批量路径一致，只是不往提示词里塞审计元数据。
    """
    entries = prompt_glossary_entries(entries)
    concept = _concept_input(concept_decisions, state)
    if concept is not None:
        entries = [
            _apply_concept_decision(e, concept, (), None, None, None)
            if e.get("behavior") == "translate"
            and not e.get("concept_keep_variants")
            and not e.get("concept_exceptions") else e
            for e in entries
        ]
    keep_variants = [e for e in entries if e.get("concept_keep_variants")
                     and not e.get("concept_contextual")]
    contextual = [e for e in entries if e.get("concept_contextual")]
    translate = [e for e in entries if e["behavior"] == "translate"
                 and not e.get("concept_keep_variants")
                 and str(e.get("preferred") or e.get("target") or "").strip()]
    translations_by_source = {}
    for entry in translate:
        scope = str(entry.get("scope") or "").strip()
        scope = "document" if models.is_book_wide_scope(scope) else scope
        key = (entry["source"].casefold(), scope)
        translations_by_source.setdefault(key, set()).add(
            str(entry.get("preferred") or entry.get("target") or "").casefold())
    # A prompt cannot resolve an ambiguous human decision. Keep affected terms
    # out of model input until the conflict is resolved; the delivery/review
    # projections still expose the conflict to the operator.
    ambiguous = {key for key, translations in translations_by_source.items()
                 if len(translations) > 1}

    def unambiguous(entry):
        scope = str(entry.get("scope") or "").strip()
        scope = "document" if models.is_book_wide_scope(scope) else scope
        return (entry["source"].casefold(), scope) not in ambiguous

    locked_translate = [e for e in translate
                        if e["status"] == "locked" and unambiguous(e)]
    preserve = [e for e in entries if e["behavior"] == "preserve"]
    # #867: opt-in metalinguistic spans keep their original form, but a short
    # parenthetical gloss is allowed and often needed for the reader.
    meta_preserve = [e for e in preserve
                     if str(e.get("note") or "").startswith("metalinguistic:")]
    preserve = [e for e in preserve if e not in meta_preserve]
    provisional = [e for e in translate
                   if e["status"] != "locked" and unambiguous(e)]
    lines: List[str] = []
    own_lines: Dict[int, str] = {}
    if locked_translate:
        lines.append("【锁定术语（必须使用首选译名，不得使用禁止译名）】：")
        for e in locked_translate:
            seg = f"- {' / '.join(source_forms(e))} -> {e['preferred']}"
            if include_ids:
                seg += f"（ID: {e['id']}）"
            if e["forbidden"]:
                seg += f"（禁止：{'、'.join(e['forbidden'])}）"
            lines.append(seg)
            own_lines[id(e)] = seg
    if preserve:
        ids = "、".join(
            f"{e['source']}（ID: {e['id']}）" if include_ids else e["source"]
            for e in preserve)
        lines.append("【必须保留原文的术语/名称】：" + ids)
    if meta_preserve:
        ids = "、".join(
            f"{e['source']}（ID: {e['id']}）" if include_ids else e["source"]
            for e in meta_preserve)
        lines.append("【必须保留原形的元语言片段（可在括号内补充译义）】：" + ids)
    if provisional:
        lines.append("【建议术语（仅供参考，请优先采用）】：")
        for e in provisional:
            seg = f"- {' / '.join(source_forms(e))} -> {e['target']}"
            if include_ids:
                seg += f"（ID: {e['id']}）"
            lines.append(seg)
            own_lines[id(e)] = seg
    if keep_variants:
        lines.append("【人工已允许保留多种译法（按语境选择，不必强行统一）】：")
        for e in keep_variants:
            seg = f"- {' / '.join(source_forms(e))}"
            note = str(e.get("concept_note") or e.get("note") or "").strip()
            if note:
                seg += f"（{note}）"
            if include_ids:
                seg += f"（ID: {e['id']}）"
            lines.append(seg)
    groups = [(e, *_exception_group(e, include_ids))
              for e in [*locked_translate, *provisional]
              if e.get("concept_exceptions")]
    if groups:
        _append_exceptions(lines, groups, own_lines)
    if contextual:
        # Locked terms keep their room: conditions only take what is left.
        from . import concept_prompt
        from .context import GLOSSARY_CHARS_LIMIT
        header = "【人工已允许保留多种译法（按语境选择，不必强行统一）】："
        has_header = header in lines
        room = (GLOSSARY_CHARS_LIMIT - len("\n".join(lines))
                - (0 if has_header else len(header) + 1))
        added = concept_prompt.render(contextual, include_ids=include_ids, room=room)
        if added:
            at = (lines.index(header) + 1 + len(keep_variants)) if has_header else len(lines)
            lines[at:at] = added if has_header else [header, *added]
    return "\n".join(lines)


_PROMPT_ENTRY_ID_RE = re.compile(r"（ID:\s*([^）\s]+)\s*）")
_USER_APPROVAL_EVIDENCE_TYPES = frozenset({"user", "local_termbase", "project_override"})


def surviving_glossary_entry_ids(
    rendered_glossary_text: str,
    selected_entries: Optional[Sequence[Mapping[str, Any]]] = None,
) -> List[str]:
    """提取实际保留在渲染后提示词术语块中的 entry ID（排除因预算截断丢失的条目）。"""
    text = str(rendered_glossary_text or "")
    if not text:
        return []
    found = set(_PROMPT_ENTRY_ID_RE.findall(text))
    if selected_entries is None:
        return sorted(found)
    allowed = {
        str(entry.get("id") or "")
        for entry in selected_entries
        if isinstance(entry, Mapping) and str(entry.get("id") or "")
    }
    return sorted(found & allowed)


def _entry_is_human_approved(entry: Mapping[str, Any]) -> bool:
    if str(entry.get("status") or "") == "locked" \
            and str(entry.get("origin") or "") != "auto_frozen":
        return True
    return any(
        isinstance(ev, Mapping)
        and str(ev.get("evidence_type") or "") in _USER_APPROVAL_EVIDENCE_TYPES
        for ev in entry.get("evidence") or ()
    )


def match_entry_ids_per_segment(
    segments: Sequence[str],
    entries: Sequence[Mapping[str, Any]],
    *,
    document_profile: Any = None,
    section_profile: Any = None,
    segment_ids: Optional[Sequence[int]] = None,
    allowed_ids: Optional[Iterable[str]] = None,
    matcher: Optional[CompiledGlossary] = None,
) -> List[List[str]]:
    """逐段返回实际命中源文且符合 scope 的术语 ID（不把整批术语误记到每段）。"""
    if not segments or not entries:
        return [[] for _ in segments]
    normalized = models.normalize_glossary(list(entries))
    compiled = matcher if matcher is not None else compiled_glossary(normalized)
    allowed = None if allowed_ids is None else {str(x) for x in allowed_ids if str(x or "")}
    hits_by_seg = source_hit_entry_indexes(
        normalized, [str(s or "") for s in segments], compiled,
        coverage_entries=normalized)
    out: List[List[str]] = []
    for local_i, hit_indices in enumerate(hits_by_seg):
        global_id = (segment_ids[local_i]
                     if segment_ids is not None and local_i < len(segment_ids)
                     else local_i)
        sec_id = _section_id_for_segment(document_profile, section_profile, global_id)
        seg_section = {"section_id": sec_id} if sec_id else section_profile
        ids: List[str] = []
        for entry_index in hit_indices:
            entry = normalized[entry_index]
            if str(entry.get("status") or "") == "rejected":
                continue
            eid = str(entry.get("id") or "")
            if not eid:
                continue
            if allowed is not None and eid not in allowed:
                continue
            if not _scope_applies(entry, global_id, seg_section):
                continue
            if eid not in ids:
                ids.append(eid)
        out.append(sorted(ids))
    return out


def build_segment_glossary_evidence(
    source: str,
    target: str,
    glossary: Sequence[Mapping[str, Any]],
    *,
    segment_id: Optional[int] = None,
    document_profile: Any = None,
    section_profile: Any = None,
    prompt_entry_ids: Iterable[str] = (),
    checked: bool = False,
    concept_decisions: Any = None,
    glossary_hash: str = "",
    entries: Optional[Sequence[Mapping[str, Any]]] = None,
    matcher: Optional[CompiledGlossary] = None,
) -> Dict[str, Any]:
    """区分单段的六类术语证据状态（项目库/命中源段/进入提示/实际采用/已检查/人工批准）。"""
    normalized = list(entries) if entries is not None else models.normalize_glossary(list(glossary or ()))
    compiled = matcher if matcher is not None else compiled_glossary(normalized)
    owners = preferred_owner_index(normalized)
    concept = _concept_input(concept_decisions)
    sec_id = _section_id_for_segment(document_profile, section_profile, segment_id)
    seg_section = {"section_id": sec_id} if sec_id else section_profile
    prompt_set = {str(x) for x in prompt_entry_ids or () if str(x or "")}

    in_glossary = [e for e in normalized if str(e.get("status") or "") != "rejected"]
    matched_ids: List[str] = []
    seg_prompt_ids: List[str] = []
    uninjected_ids: List[str] = []
    approved_ids: List[str] = []
    provisional_ids: List[str] = []
    used_preferred_ids: List[str] = []
    not_followed_ids: List[str] = []
    forbidden_hit_ids: List[str] = []

    tgt = str(target or "")
    for entry in in_glossary:
        eid = str(entry.get("id") or "")
        if not eid:
            continue
        if not _scope_applies(entry, segment_id, seg_section):
            continue
        if not entry_source_hit(entry, source, compiled, entries=normalized):
            continue
        matched_ids.append(eid)
        if eid in prompt_set:
            seg_prompt_ids.append(eid)
        else:
            uninjected_ids.append(eid)
        if _entry_is_human_approved(entry):
            approved_ids.append(eid)
        elif str(entry.get("status") or "") != "locked":
            provisional_ids.append(eid)
        if not tgt.strip():
            continue
        if str(entry.get("behavior") or "translate") == "preserve":
            forms = source_forms(entry)
            if any(compiled.matches(f, source) for f in forms) \
                    and all(compiled.matches(f, tgt) for f in forms if compiled.matches(f, source)):
                used_preferred_ids.append(eid)
            else:
                not_followed_ids.append(eid)
            continue
        preferred = str(entry.get("preferred") or entry.get("target") or "").strip()
        decision = concept.for_entry(entry, segment_id=segment_id, section_id=sec_id) \
            if concept is not None else None
        if decision is not None:
            if decision.get("keep_variants"):
                used_preferred_ids.append(eid)
                continue
            if decision.get("preferred_target"):
                preferred = str(decision.get("preferred_target")).strip()
        fb_hit = any(fb and fb != preferred and compiled.matches(fb, tgt)
                     for fb in entry.get("forbidden") or ())
        if fb_hit:
            forbidden_hit_ids.append(eid)
        if preferred and preferred_present(entry, preferred, source, tgt, compiled, owners) and not fb_hit:
            used_preferred_ids.append(eid)
        elif preferred:
            not_followed_ids.append(eid)

    return {
        "in_glossary_count": len(in_glossary),
        "glossary_hash": str(glossary_hash or ""),
        "matched_entry_ids": sorted(set(matched_ids)),
        "prompt_entry_ids": sorted(set(seg_prompt_ids)),
        "uninjected_matched_entry_ids": sorted(set(uninjected_ids)),
        "approved_entry_ids": sorted(set(approved_ids)),
        "provisional_entry_ids": sorted(set(provisional_ids)),
        "used_preferred_entry_ids": sorted(set(used_preferred_ids)),
        "not_followed_entry_ids": sorted(set(not_followed_ids)),
        "forbidden_hit_entry_ids": sorted(set(forbidden_hit_ids)),
        "checked": bool(checked),
    }


def attach_batch_glossary_evidence(
    batch_pairs: Sequence[Dict[str, Any]],
    batch_sources: Sequence[str],
    glossary: Sequence[Mapping[str, Any]],
    *,
    offset: int,
    document_profile: Optional[Mapping[str, Any]],
    section_profile: Optional[Mapping[str, Any]],
    bundle: Mapping[str, Any],
    injected_ids: Sequence[str],
    blocked_local_indexes: Iterable[int],
    concept_decisions: Optional[Mapping[str, Any]],
    frozen_hash: str,
) -> None:
    """Attach segment glossary evidence and uninjected reasons to a batch."""
    norm = models.normalize_glossary(glossary)
    matcher = compiled_glossary(norm)
    prompt_ids = (
        bundle["prompt_entry_ids"] if "prompt_entry_ids" in bundle
        else injected_ids
    )
    dropped = set(bundle.get("dropped_entry_ids", ()) or ())
    blocked = set(blocked_local_indexes or ())
    for idx, pair in enumerate(batch_pairs):
        evidence = build_segment_glossary_evidence(
            batch_sources[idx], pair.get("target") or "", norm,
            segment_id=offset + idx,
            document_profile=document_profile,
            section_profile=section_profile,
            prompt_entry_ids=(() if idx in blocked or pair.get("from_tm")
                              else prompt_ids),
            checked=(idx not in blocked),
            concept_decisions=concept_decisions,
            glossary_hash=str(frozen_hash or ""),
            entries=norm,
            matcher=matcher,
        )
        missing = evidence["uninjected_matched_entry_ids"]
        if missing:
            evidence["uninjected_reasons"] = {
                eid: ("source_blocked" if idx in blocked else
                      "translation_memory" if pair.get("from_tm") else
                      "prompt_clipped" if eid in dropped else
                      "not_selected")
                for eid in missing
            }
        pair["glossary_evidence"] = evidence


def glossary_to_terms(entries: List[models.GlossaryEntry]) -> Dict[str, str]:
    """翻译行为术语 -> 扁平 dict（报告/旧接口兼容）。"""
    return {e["source"]: (e["preferred"] or e["target"])
            for e in models.normalize_glossary(entries)
            if e["behavior"] == "translate" and e["target"]}


# ---------------- 术语表依赖失效（glossary staleness）----------------

_SEMANTIC_FIELDS = ("source", "target", "preferred", "behavior", "status")


def glossary_changes_since(state: Dict[str, Any], old_hash: str) -> Optional[List[Dict[str, Any]]]:
    """Return old/new entries whose review inputs changed, or None if unknown."""
    versions = state.get('glossary_versions') or []
    previous = next((v for v in versions if isinstance(v, dict)
                     and v.get('glossary_hash') == old_hash), None)
    if previous is None:
        return None
    current = models.normalize_glossary((state.get('glossary_frozen') or {}).get('entries')
                                        or state.get('glossary') or [])
    old = models.normalize_glossary(previous.get('entries') or [])
    def grouped(entries):
        result = {}
        for entry in entries:
            result.setdefault(entry['source'].casefold(), []).append(entry)
        return result
    before, after = grouped(old), grouped(current)
    changed = []
    for key in before.keys() | after.keys():
        old_rows, new_rows = before.get(key, []), after.get(key, [])
        if sorted(models._canonical_entry_json(e) for e in old_rows) != \
                sorted(models._canonical_entry_json(e) for e in new_rows):
            changed.extend(old_rows + new_rows)
    return changed


def glossary_changes_affect_segments(state: Dict[str, Any], changes, indexes) -> bool:
    """Whether any of *changes* still affects the given segment indexes.

    Alias matches covered by a more specific current entry do not count, and a
    segment whose translation already satisfies a pure preferred-name rename is
    not invalidated.  Historical intermediate preferred names count as old
    renderings.  Recorded occurrences still block unless every raw source hit
    is covered by a more specific enabled entry.  Unknown history stays
    conservative.
    """
    if changes is None:
        return True
    pairs = state.get('pairs') or []
    paras = state.get('paras') or []
    if not indexes or any(i < 0 or i >= max(len(pairs), len(paras)) for i in indexes):
        return True
    current = models.normalize_glossary(
        (state.get('glossary_frozen') or {}).get('entries')
        or state.get('glossary') or [])
    context_entries = list(current)
    seen_entries = {models._canonical_entry_json(entry)
                    for entry in context_entries}
    for entry in changes or ():
        if not isinstance(entry, Mapping):
            continue
        canonical = models._canonical_entry_json(entry)
        if canonical not in seen_entries:
            seen_entries.add(canonical)
            context_entries.append(entry)
    matcher = compiled_glossary(context_entries)
    cur_by_id = {str(entry.get('id') or ''): entry for entry in current}
    cur_by_source = {entry['source'].casefold(): entry for entry in current}
    change_list = [entry for entry in changes or ()
                   if isinstance(entry, Mapping)]
    versions = [v for v in (state.get('glossary_versions') or [])
                if isinstance(v, Mapping)]
    version_entries = [models.normalize_glossary(v.get('entries') or [])
                       for v in versions]
    for i in indexes:
        source = str((pairs[i].get('source') if i < len(pairs) else '')
                     or (paras[i] if i < len(paras) else '') or '')
        target = str(pairs[i].get('target') or '') if i < len(pairs) else ''
        for entry in change_list:
            occurrences = entry.get('occurrences') or ()
            in_occurrences = i in occurrences
            source_hit = entry_source_hit(entry, source, matcher,
                                          entries=current)
            if in_occurrences:
                if source_hit:
                    return True
                if not _entry_hits_fully_covered(
                        entry, source, matcher, current):
                    return True
                continue
            if not source_hit:
                continue
            old_entry = entry
            new_entry = cur_by_id.get(str(entry.get('id') or '')) \
                or cur_by_source.get(entry['source'].casefold())
            if new_entry is not None and new_entry is not entry \
                    and _semantic_entry_key(new_entry) != _semantic_entry_key(entry):
                old_forms = _previous_preferred_forms(
                    old_entry, new_entry, version_entries, 0)
                if _target_conforms_to_rename(
                        old_entry, new_entry, target, old_forms=old_forms):
                    continue
                return True
            # The entry from *changes* may already be the current/new side.
            if new_entry is not None and _semantic_entry_key(new_entry) == \
                    _semantic_entry_key(entry):
                old_candidates = [
                    other for other in change_list
                    if other is not entry
                    and _semantic_entry_key(other) != _semantic_entry_key(entry)
                    and (str(other.get('id') or '') == str(entry.get('id') or '')
                         or (str(other.get('source') or '').casefold()
                             == str(entry.get('source') or '').casefold()))
                ]
                if old_candidates and any(_target_conforms_to_rename(
                        old, entry, target,
                        old_forms=_previous_preferred_forms(
                            old, entry, version_entries, 0))
                        for old in old_candidates):
                    continue
            return True
    return False

def _semantic_entry_key(e: models.GlossaryEntry) -> str:
    """术语决策的语义键：source/target/preferred/behavior/status + 排序后的 forbidden。"""
    e = models.normalize_glossary_entry(e) or {}
    payload = {k: e.get(k) for k in _SEMANTIC_FIELDS}
    payload["forbidden"] = sorted(e.get("forbidden") or [])
    if e.get('source_aliases'):
        payload['source_aliases'] = sorted(e['source_aliases'])
    return json.dumps(payload, ensure_ascii=False, sort_keys=True)


def _entry_preferred_target(entry: Any) -> str:
    if not isinstance(entry, Mapping):
        return ""
    return str(entry.get("preferred") or entry.get("target") or "").strip()


def _only_forbidden_added(old_entry: Any, new_entry: Any) -> bool:
    if not isinstance(old_entry, Mapping) or not isinstance(new_entry, Mapping):
        return False
    if _semantic_entry_key(dict(old_entry, forbidden=[])) \
            != _semantic_entry_key(dict(new_entry, forbidden=[])):
        return False
    old_forms = {str(value or "").strip().casefold()
                 for value in old_entry.get("forbidden") or []
                 if str(value or "").strip()}
    new_forms = {str(value or "").strip().casefold()
                 for value in new_entry.get("forbidden") or []
                 if str(value or "").strip()}
    return bool(new_forms - old_forms) and old_forms <= new_forms


def _target_uses_added_forbidden(old_entry: Mapping[str, Any],
                                 new_entry: Mapping[str, Any],
                                 target: str) -> bool:
    old_forms = {str(value or "").strip().casefold()
                 for value in old_entry.get("forbidden") or []
                 if str(value or "").strip()}
    added = [str(value or "").strip()
             for value in new_entry.get("forbidden") or []
             if str(value or "").strip()
             and str(value).strip().casefold() not in old_forms]
    preferred = _entry_preferred_target(new_entry)
    preferred_spans = _form_spans(preferred, target, None) if preferred else []
    for form in added:
        for start, end in _form_spans(form, target, None):
            if not any(ns <= start and end <= ne
                       for ns, ne in preferred_spans):
                return True
    return False


def _target_conforms_to_rename(old_entry: Any, new_entry: Any,
                               target: str, *,
                               old_forms: Optional[Iterable[str]] = None
                               ) -> bool:
    """True only when *target* is already compliant with a pure rename.

    Missing, ambiguous, non-translate and non-preferred changes stay stale.
    Old spellings covered by a longer new preferred spelling do not count as
    remnants (``卡`` inside ``卡夫卡``); the reverse (``卡夫卡`` with new
    ``卡``) still leaves an uncovered old span and stays stale.  ``old_forms``
    may include intermediate preferred spellings from glossary history.
    """
    if not isinstance(old_entry, Mapping) or not isinstance(new_entry, Mapping):
        return False
    if str(old_entry.get("behavior") or "translate") != "translate" \
            or str(new_entry.get("behavior") or "translate") != "translate":
        return False
    old_pref = _entry_preferred_target(old_entry)
    new_pref = _entry_preferred_target(new_entry)
    if not old_pref or not new_pref or old_pref.casefold() == new_pref.casefold():
        return False
    text = str(target or "")
    if not text.strip():
        return False
    new_spans = _form_spans(new_pref, text, None)
    if not new_spans:
        return False
    forms = ([str(form).strip() for form in old_forms
              if str(form or "").strip()]
             if old_forms is not None else [old_pref])
    if not forms:
        forms = [old_pref]
    for old_form in forms:
        if old_form.casefold() == new_pref.casefold():
            continue
        for start, end in _form_spans(old_form, text, None):
            if not any(ns <= start and end <= ne for ns, ne in new_spans):
                return False
    forbidden: List[str] = []
    for owner in (old_entry, new_entry):
        for value in owner.get("forbidden") or []:
            text_form = str(value or "").strip()
            if text_form and text_form.casefold() != new_pref.casefold() \
                    and text_form not in forbidden:
                forbidden.append(text_form)
    for form in forbidden:
        for start, end in _form_spans(form, text, None):
            if not any(ns <= start and end <= ne for ns, ne in new_spans):
                return False
    return True


def target_satisfies_entry(entry: Any, target: str) -> bool:
    """Conservative check that *target* uses this entry's current preferred form."""
    if not isinstance(entry, Mapping):
        return False
    if str(entry.get("behavior") or "translate") != "translate":
        return False
    preferred = _entry_preferred_target(entry)
    text = str(target or "")
    if not preferred or not text.strip():
        return False
    preferred_spans = _form_spans(preferred, text, None)
    if not preferred_spans:
        return False
    for value in entry.get("forbidden") or []:
        form = str(value or "").strip()
        if not form or form.casefold() == preferred.casefold():
            continue
        for start, end in _form_spans(form, text, None):
            if not any(ns <= start and end <= ne
                       for ns, ne in preferred_spans):
                return False
    return True


def _history_entry_matches(candidate: Any, new_entry: Mapping[str, Any]) -> bool:
    if not isinstance(candidate, Mapping):
        return False
    new_id = str(new_entry.get("id") or "").strip()
    cand_id = str(candidate.get("id") or "").strip()
    if new_id and cand_id and new_id == cand_id:
        return True
    new_forms = {form.casefold() for form in source_forms(new_entry)}
    return bool(new_forms & {form.casefold() for form in source_forms(candidate)})


def _previous_preferred_forms(old_entry: Optional[Mapping[str, Any]],
                              new_entry: Mapping[str, Any],
                              versions_entries: Sequence[Sequence[Any]],
                              start_index: int) -> List[str]:
    new_pref = _entry_preferred_target(new_entry)
    new_cf = new_pref.casefold()
    forms: List[str] = []
    seen: set = set()

    def add(entry: Any) -> None:
        pref = _entry_preferred_target(entry)
        key = pref.casefold()
        if pref and key != new_cf and key not in seen:
            seen.add(key)
            forms.append(pref)

    add(old_entry)
    for entries in versions_entries[max(0, int(start_index or 0)):]:
        for entry in entries:
            if _history_entry_matches(entry, new_entry):
                add(entry)
    return forms


def _current_counterpart(old_entry: Mapping[str, Any], *, current: Sequence[Any],
                         cur_by_id: Mapping[str, Any],
                         cur_by_source: Mapping[str, Any]
                         ) -> Optional[Mapping[str, Any]]:
    ce = cur_by_id.get(str(old_entry.get("id") or ""))
    if ce is not None:
        return ce
    ce = cur_by_source.get(old_entry["source"].casefold())
    if ce is not None:
        return ce
    old_forms = {form.casefold() for form in source_forms(old_entry)}
    return next((entry for entry in current
                 if old_forms & {form.casefold()
                                 for form in source_forms(entry)}), None)


def _compute_pair_glossary_stale_details(
        i: int, p: Mapping[str, Any], *, current: Sequence[Any],
        cur_by_id: Mapping[str, Any], cur_by_source: Mapping[str, Any],
        cur_matcher: CompiledGlossary,
        previous: Optional[Sequence[Any]],
        previous_by_source: Mapping[str, Any],
        previous_matcher: Optional[CompiledGlossary],
        legacy_changed: Sequence[Tuple[Any, Any]],
        ver_by_hash: Mapping[Any, Sequence[Any]],
        version_entries: Sequence[Sequence[Any]],
        version_hashes: Sequence[str],
        ver_matchers: Mapping[Any, CompiledGlossary],
        version_source_maps: Mapping[Any, Mapping[str, Any]],
        enforced_by_key: Mapping[Any, Sequence[Tuple[Any, Any]]]
        ) -> List[Dict[str, Any]]:
    used_hash = p.get("glossary_hash_used")
    used = ver_by_hash.get(used_hash) if used_hash else previous
    used_matcher = (ver_matchers.get(used_hash) if used_hash
                    else previous_matcher)
    src = str(p.get("source") or "")
    target = str(p.get("target") or "")
    pair_details: List[Dict[str, Any]] = []
    seen_keys: set = set()
    saw_source_candidate = False
    used_index = 0
    if used_hash:
        try:
            used_index = list(version_hashes).index(str(used_hash))
        except ValueError:
            used_index = 0

    def add_candidate(old_entry: Optional[Mapping[str, Any]],
                      new_entry: Optional[Mapping[str, Any]]) -> None:
        nonlocal saw_source_candidate
        if not isinstance(new_entry, Mapping):
            return
        if old_entry is not None and \
                _semantic_entry_key(old_entry) == _semantic_entry_key(new_entry):
            return
        saw_source_candidate = True
        old_forms = (_previous_preferred_forms(
            old_entry, new_entry, version_entries, used_index)
            if old_entry is not None else [])
        if old_entry is not None and _target_conforms_to_rename(
                old_entry, new_entry, target, old_forms=old_forms):
            return
        old_pref = " / ".join(old_forms) if old_forms else ""
        new_pref = _entry_preferred_target(new_entry)
        entry_id = str(new_entry.get("id") or
                       (old_entry.get("id") if old_entry else "") or "")
        source = str(new_entry.get("source") or
                     (old_entry.get("source") if old_entry else "") or "").strip()
        key = (entry_id, source, new_pref, old_pref)
        if key in seen_keys:
            return
        seen_keys.add(key)
        pair_details.append({
            "index": i,
            "entry_id": entry_id,
            "source": source,
            "preferred_target": new_pref,
            "previous_target": old_pref,
        })

    if not used_hash and used is not None:
        for old_entry, new_entry in legacy_changed:
            if (entry_source_hit(old_entry, src, previous_matcher,
                                 entries=current)
                    or entry_source_hit(new_entry, src, cur_matcher,
                                        entries=current)):
                add_candidate(old_entry, new_entry)
    if used is not None:
        used_id_map = {e["id"]: e for e in used}
        pair_ids = set(p.get("glossary_entry_ids") or [])
        for uid in pair_ids:
            ue = used_id_map.get(uid)
            if ue is None:
                continue
            if used_matcher is None or not entry_source_hit(
                    ue, src, used_matcher, entries=current):
                continue
            ce = _current_counterpart(ue, current=current,
                                      cur_by_id=cur_by_id,
                                      cur_by_source=cur_by_source)
            if ce is None:
                continue
            if _semantic_entry_key(ue) != _semantic_entry_key(ce):
                add_candidate(ue, ce)
        if not pair_ids:
            for old_entry in used:
                if not entry_source_hit(old_entry, src, used_matcher,
                                        entries=current):
                    continue
                ce = _current_counterpart(old_entry, current=current,
                                          cur_by_id=cur_by_id,
                                          cur_by_source=cur_by_source)
                if ce is not None and \
                        str(ce.get("status") or "") != "rejected" and \
                        _semantic_entry_key(old_entry) != _semantic_entry_key(ce):
                    enforced = (ce.get("behavior") == "preserve"
                                or ce.get("status") == "locked")
                    if not enforced:
                        continue
                    if ce.get("status") == "locked" \
                            and ce.get("behavior") != "preserve" \
                            and _only_forbidden_added(old_entry, ce) \
                            and not _target_uses_added_forbidden(
                                old_entry, ce, target):
                        continue
                    add_candidate(old_entry, ce)
    fallback_key = (used_hash if used_hash in enforced_by_key
                    else ("missing" if used_hash else None))
    for old, ce in enforced_by_key.get(fallback_key, ()):
        if entry_source_hit(ce, src, cur_matcher, entries=current):
            add_candidate(old, ce)
    if not pair_details and not saw_source_candidate and not used_hash \
            and p.get("stale_due_to_glossary"):
        pair_details.append({
            "index": i, "entry_id": "", "source": "",
            "preferred_target": "", "previous_target": "",
        })
    return pair_details


def glossary_stale_details(state: Dict[str, Any], *,
                           indexes: Optional[Iterable[int]] = None
                           ) -> List[Dict[str, Any]]:
    """Affected segments with the changed entry that still blocks them."""
    pairs = state.get("pairs") or []
    if indexes is None:
        wanted = list(range(len(pairs)))
    else:
        wanted = sorted({
            int(index) for index in indexes
            if isinstance(index, int) and not isinstance(index, bool)
            and 0 <= index < len(pairs)
        })
    if not wanted:
        return []
    frozen = state.get("glossary_frozen") or {}
    versions = [v for v in (state.get("glossary_versions") or [])
                if isinstance(v, dict)]
    current = models.normalize_glossary(frozen.get("entries") or [])
    cur_by_source = {e["source"].casefold(): e for e in current}
    cur_by_id = {str(e.get("id") or ""): e for e in current}
    version_entries: List[List[Any]] = []
    version_hashes: List[str] = []
    ver_by_hash: Dict[Any, Sequence[Any]] = {}
    for version in versions:
        entries = models.normalize_glossary(version.get("entries") or [])
        version_entries.append(entries)
        digest = str(version.get("glossary_hash")
                     or models.glossary_hash(entries))
        version_hashes.append(digest)
        ver_by_hash[digest] = entries
    previous = version_entries[-2] if len(version_entries) >= 2 else None
    previous_by_source = {e['source'].casefold(): e for e in previous or []}
    previous_matcher = compiled_glossary(previous) if previous is not None else None
    legacy_changed = [(old, cur_by_source[key])
                      for key, old in previous_by_source.items()
                      if key in cur_by_source and
                      _semantic_entry_key(old) != _semantic_entry_key(cur_by_source[key])]
    cur_matcher = compiled_glossary(current)
    ver_matchers = {
        digest: compiled_glossary(entries)
        for digest, entries in ver_by_hash.items()
    }
    version_source_maps = {digest: {e['source'].casefold(): e for e in entries}
                           for digest, entries in ver_by_hash.items()}

    def enforced_for(old_map: Mapping[str, Any]) -> List[Tuple[Any, Any]]:
        result: List[Tuple[Any, Any]] = []
        for key, ce in cur_by_source.items():
            old = old_map.get(key)
            old_enforced = bool(old and (old["behavior"] == "preserve"
                                         or old["status"] == "locked"))
            new_enforced = ce["behavior"] == "preserve" \
                or ce["status"] == "locked"
            if new_enforced and not old_enforced:
                result.append((old, ce))
        return result

    enforced_by_key: Dict[Any, List[Tuple[Any, Any]]] = {
        None: enforced_for(previous_by_source),
        "missing": enforced_for({}),
    }
    for digest, old_map in version_source_maps.items():
        enforced_by_key[digest] = enforced_for(old_map)
    details: List[Dict[str, Any]] = []
    for i in wanted:
        details.extend(_compute_pair_glossary_stale_details(
            i, pairs[i], current=current, cur_by_id=cur_by_id,
            cur_by_source=cur_by_source, cur_matcher=cur_matcher,
            previous=previous, previous_by_source=previous_by_source,
            previous_matcher=previous_matcher, legacy_changed=legacy_changed,
            ver_by_hash=ver_by_hash, version_entries=version_entries,
            version_hashes=version_hashes, ver_matchers=ver_matchers,
            version_source_maps=version_source_maps,
            enforced_by_key=enforced_by_key))
    return details


def stale_segments_for_glossary(state: Dict[str, Any]) -> List[int]:
    """返回受冻结术语表变更影响、且译文仍需复核的 segment indexes。"""
    return sorted({int(item["index"]) for item in glossary_stale_details(state)})

# ---------------- 术语 QA（entry_id / segment_id 级）----------------

_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]{1,}$")


def _preserve_severity(source: str) -> str:
    """保留项丢失严重度：结构标识类（型号/编号/纯标识符）-> blocking，其余 actionable。"""
    src = (source or "").strip()
    if _IDENTIFIER_RE.match(src):
        return "blocking"
    return "actionable"


def _scope_applies(e: models.GlossaryEntry,
                   segment_id: Optional[int],
                   section_profile: Optional[Dict[str, Any]]) -> bool:
    """条目 scope 是否适用于当前段落/批次。

    - global / document / 空 scope：适用；
    - section:<id>：需要 section_profile 匹配；
    - segment:<id>：需要段号匹配；
    - 未知 scope：保守不适用（避免跨范围误报）。
    """
    scope = (e.get("scope") or "").strip()
    if models.is_book_wide_scope(scope):
        return True
    if scope.startswith("section:"):
        return bool(section_profile) and \
            section_profile.get("section_id") == scope[8:]
    if scope.startswith("segment:"):
        return segment_id is not None and str(segment_id) == scope[8:]
    return False


def mask_preserved_terms(src, tgt, entries, matcher, segment_id, section_profile):
    """Hide only in-scope retained terms from language-leak detection.

    Use the same forms and boundaries as the glossary checker. Keep a
    non-word separator so words either side cannot become a single phrase.
    """
    masked = None
    for entry in entries:
        if (entry["behavior"] != "preserve" or entry["status"] != "locked"
                or not _scope_applies(entry, segment_id, section_profile)
                or not entry_source_hit(entry, src, matcher, entries=entries)):
            continue
        for form in source_forms(entry):
            if not matcher.matches(form, src):
                continue
            for start, end in _form_spans(form, tgt, matcher):
                if masked is None:
                    masked = list(tgt)
                masked[start:end] = "·" * (end - start)
    return "".join(masked) if masked is not None else tgt


def _find_leaked_source_form(
    entry: Mapping[str, Any],
    tgt: str,
    preferred: str,
    matcher: Optional[CompiledGlossary] = None,
) -> Optional[str]:
    """检测锁定翻译术语的原文词形是否直接残留在译文中。

    若首选译名本身包含该源词形（例如 ``BERT -> BERT模型``），不视为原文残留。
    优先返回匹配到的最长表层词形（如 ``iGhetti's`` 优先于 ``iGhetti``）；
    非作品名条目复用与源词命中相同的受控词形与最长/精确优先。
    """
    if not tgt or not preferred:
        return None
    if entry_source_hit(entry, preferred, matcher):
        return None
    title_case = is_work_title_entry(entry) and not is_core_concept_entry(entry)
    if title_case:
        forms = sorted(matching_source_forms(entry), key=len, reverse=True)
        for form in forms:
            found = _search_form(form, tgt, matcher, title_case=True)
            if found:
                return found
        return None
    spans: List[Tuple[int, int]] = []
    for form in source_forms(entry):
        spans.extend(_form_spans(form, tgt, matcher))
    if not spans:
        return None
    start, end = max(spans, key=lambda span: span[1] - span[0])
    return tgt[start:end]


def _contextual_terminology_findings(entry: Mapping[str, Any],
                                     decision: Mapping[str, Any],
                                     source: str, target: str,
                                     segment_id: Optional[int]) -> List[Dict[str, Any]]:
    """Read-only contextual check for one glossary entry in one segment."""
    from . import contextual_terms

    check = contextual_terms.check_segment(
        decision, source, target, segment_id=segment_id)
    if check["status"] == "conforms":
        return []
    if check.get("unregistered"):
        hint = contextual_terms.UNREGISTERED_HINT
        expected = str(check.get("variant") or "").strip()
        return [{
            "type": "glossary", "severity": "informational",
            "kind": "contextual_variant_unregistered",
            "entry_id": entry["id"], "segment_id": segment_id,
            "category": "terminology_consistency",
            "summary": hint,
            "source_span": entry["source"], "target_span": None,
            "observed_targets": [],
            "preferred_target": expected,
            "segment_index": segment_id,
            "segment_indexes": (
                [segment_id]
                if isinstance(segment_id, int)
                and not isinstance(segment_id, bool) else []),
            "explanation": hint,
            "recommendation": "如需采用该译法，请在概念卡中登记；否则可忽略此提示。",
            "confidence": None, "detector": "Terminology QA",
            "diagnostic_version": 1, "reason": hint,
            "contextual_status": check["status"],
            "unregistered": True,
        }]
    if check["status"] != "conflicts":
        return []
    expected = str(check.get("variant") or "").strip()
    matched = list(check.get("matched_targets") or [])
    rendered = "、".join(matched) or target
    return [{
        "type": "glossary", "severity": "actionable",
        "kind": "contextual_variant_mismatch",
        "entry_id": entry["id"], "segment_id": segment_id,
        "category": "terminology_consistency",
        "summary": f"术语「{entry['source']}」的译文与当前语境不符",
        "source_span": entry["source"], "target_span": rendered,
        "preferred_target": expected,
        "explanation": f"本段语境匹配译名「{expected}」，当前译文使用了其他登记译名。",
        "recommendation": f"检查是否应改为「{expected}」。",
        "confidence": None, "detector": "Terminology QA",
        "diagnostic_version": 1,
        "reason": f"语境匹配「{expected}」，译文使用「{rendered}」",
    }]


_VERBATIM_URL_RE = re.compile(
    r"(?:https?://|www\.)[^\s<>\"“”‘’「」《》（），。；、]+", re.IGNORECASE)


def _mask_verbatim_urls(src: str, tgt: str) -> Tuple[str, str]:
    """把原文和译文里逐字相同的网址换成等长空格，供术语检查使用。

    网址必须照抄，里面的人名、片名不是漏译（例：…/zizek-matrix.htm 里的作者名）。
    译文没有照抄的网址不处理，残留照旧报告。
    """
    if not src or not tgt:
        return src, tgt
    kept = set()
    for match in _VERBATIM_URL_RE.finditer(src):
        url = match.group(0).rstrip(".,;:!?)]'")
        if url and url in tgt:
            kept.add(url)
    for url in sorted(kept, key=len, reverse=True):
        blank = " " * len(url)
        src, tgt = src.replace(url, blank), tgt.replace(url, blank)
    return src, tgt


def check_glossary_compliance(
    src: str,
    tgt: str,
    glossary: List[models.GlossaryEntry],
    segment_id: Optional[int] = None,
    section_profile: Optional[Dict[str, Any]] = None,
    *,
    entries: Optional[List[models.GlossaryEntry]] = None,
    matcher: Optional[CompiledGlossary] = None,
    target_lang: str = "",
    concept_decisions: Any = None,
    state: Any = None,
    concept_section_id: Optional[str] = None,
    document_profile: Any = None,
    _source_hit_indices: Optional[Iterable[int]] = None,
) -> List[Dict[str, Any]]:
    """锁定术语的确定性合规检查（基于 entry_id + segment_id）。

    - locked translate：首选译名缺失且原文残留于译文 -> blocking（glossary_source_leak）；
      首选译名缺失（未残留原文）-> actionable；禁止译名出现 -> actionable；
      同段原文出现多次而首选译名次数不足 -> actionable（出现次数对齐）；
    - locked preserve：丢失 -> 按类型 actionable / blocking；出现次数不足同样报告；
    - 检查基于词边界与受控词形变体匹配，不依赖 reason 文本；
    - 概念决策（#676）：keep_variants 不再报错；segment/section 例外按该段例外译名
      检查，而不是强行要求文档级首选译名。

    `entries` / `matcher` 是**可选**的预派生视图：本函数按 segment 调用，批次内
    glossary 不变时调用方可以只派生一次（Phase 8 §9 的重复纯函数工作）。两个都不传
    时行为与历史完全一致。
    """
    _ = target_lang  # 保留语言上下文入参，供后续按目标语扩展且保持调用方兼容
    findings: List[Dict[str, Any]] = []
    normalized = entries if entries is not None \
        else models.normalize_glossary(glossary)
    # Phase 8：本函数按 segment 调用，内层扫整张术语表——正是会被 4096 容量 LRU
    # 放大的形状（每段都重编译 G 个 pattern）。改走 revision 键控的已编译视图。
    matcher = matcher if matcher is not None else compiled_glossary(normalized)
    preferred_owners = preferred_owner_index(normalized)
    concept = _concept_input(concept_decisions, state)
    section_id = concept_section_id
    if not section_id and document_profile is not None:
        section_id = _section_id_for_segment(document_profile, section_profile, segment_id)
    if not section_id and isinstance(section_profile, Mapping):
        section_id = str(section_profile.get("section_id") or "")
    effective_section_profile = (
        section_profile if section_profile is not None
        else ({"section_id": section_id} if section_id else None)
    )
    hit_indices = (None if _source_hit_indices is None
                   else frozenset(_source_hit_indices))
    masked_src, masked_tgt = _mask_verbatim_urls(src, tgt)
    if masked_src != src:
        # 预先算好的命中包含网址里的词，遮掉网址后要重新判断。
        src, tgt, hit_indices = masked_src, masked_tgt, None
    for entry_index, e in enumerate(normalized):
        if hit_indices is not None and entry_index not in hit_indices:
            continue
        if e["status"] != "locked":
            continue
        if not _scope_applies(e, segment_id, effective_section_profile):
            continue
        if hit_indices is not None:
            source_hit = True
        else:
            source_hit = entry_source_hit(e, src, matcher, entries=normalized)
        if e["behavior"] == "preserve":
            if not source_hit:
                continue
            forms = source_forms(e)
            matched_forms = [form for form in forms if matcher.matches(form, src)]
            if not matched_forms:
                continue
            source_count = _count_union_spans(forms, src, matcher)
            target_count = _count_union_spans(forms, tgt, matcher)
            missing_forms = [form for form in matched_forms
                             if not matcher.matches(form, tgt)]
            if missing_forms or target_count < source_count:
                if target_count < source_count:
                    reason = (f"锁定保留项「{e['source']}」在译文中出现 {target_count} 次，"
                              f"原文出现 {source_count} 次")
                else:
                    reason = f"锁定保留项「{e['source']}」在译文中丢失"
                findings.append({
                    "type": "glossary", "severity": _preserve_severity(e["source"]),
                    "entry_id": e["id"], "segment_id": segment_id,
                    "category": "terminology_consistency",
                    "summary": f"译文遗漏锁定保留项「{e['source']}」",
                    "source_span": e["source"], "target_span": None,
                    "preferred_target": e["source"],
                    "explanation": f"项目术语表要求保留项「{e['source']}」原样出现，但当前译文中没有找到它。",
                    "recommendation": "确认该词是否确实需要保留；若需要，请补回原文形式并重新检查格式。",
                    "confidence": None, "detector": "Terminology QA",
                    "diagnostic_version": 1,
                    "reason": reason,
                })
        else:
            preferred = e.get("preferred") or e.get("target")
            decision = concept.for_entry(
                e, segment_id=segment_id, section_id=section_id
            ) if concept is not None else None
            if decision is not None:
                if decision.get("keep_variants"):
                    if decision.get("contextual_variants") and source_hit \
                            and tgt.strip():
                        findings.extend(_contextual_terminology_findings(
                            e, decision, src, tgt, segment_id))
                    continue  # 人工已允许保留变体，不再当作术语违规
                if decision.get("preferred_target"):
                    preferred = decision.get("preferred_target")
            # 作品名级词条（书名号译名）按大小写精确匹配，避免把同形普通词
            # 当成作品名报违规（见 is_work_title_entry）。
            if source_hit and preferred \
                    and not preferred_present(e, preferred, src, tgt,
                                              matcher, preferred_owners):
                leaked_form = _find_leaked_source_form(e, tgt, preferred, matcher)
                if leaked_form:
                    findings.append({
                        "type": "glossary", "severity": "blocking",
                        "kind": "glossary_source_leak",
                        "entry_id": e["id"], "segment_id": segment_id,
                        "category": "terminology_consistency",
                        "summary": f"锁定术语「{e['source']}」残留原文，未使用首选译名「{preferred}」",
                        "source_span": e["source"], "target_span": leaked_form,
                        "preferred_target": preferred,
                        "explanation": (
                            f"项目术语表将「{e['source']}」锁定为首选译名「{preferred}」，"
                            f"但当前译文中直接残留了原文「{leaked_form}」。"
                        ),
                        "recommendation": (
                            f"将译文中残留的「{leaked_form}」替换为项目术语表中的首选译名「{preferred}」，"
                            "并复核上下文流畅度。"
                        ),
                        "confidence": None, "detector": "Terminology QA",
                        "diagnostic_version": 1,
                        "reason": (
                            f"锁定术语「{e['source']}」在译文中残留原文「{leaked_form}」，"
                            f"未使用首选译名「{preferred}」"
                        ),
                    })
                else:
                    findings.append({
                        "type": "glossary", "severity": "actionable",
                        "entry_id": e["id"], "segment_id": segment_id,
                        "category": "terminology_consistency",
                        "summary": f"术语「{e['source']}」未使用首选译名",
                        "source_span": e["source"], "target_span": None,
                        "preferred_target": preferred,
                        "explanation": f"项目术语表将「{e['source']}」锁定为首选译名「{preferred}」，但当前译文中未出现该译名。",
                        "recommendation": "检查当前语境是否有合理例外；如果没有，请统一为项目术语表中的首选译名。",
                        "confidence": None, "detector": "Terminology QA",
                        "diagnostic_version": 1,
                        "reason": f"锁定术语「{e['source']}」未使用首选译名「{preferred}」",
                    })
            elif source_hit and preferred:
                source_count = _count_entry_source(e, src, matcher)
                preferred_count = count_preferred_for_entry(
                    e, preferred, src, tgt, matcher, preferred_owners)
                if source_count > 1 and preferred_count < source_count:
                    findings.append({
                        "type": "glossary", "severity": "actionable",
                        "kind": "glossary_occurrence_mismatch",
                        "entry_id": e["id"], "segment_id": segment_id,
                        "category": "terminology_consistency",
                        "summary": f"术语「{e['source']}」译名出现次数不足",
                        "source_span": e["source"], "target_span": preferred,
                        "preferred_target": preferred,
                        "explanation": (
                            f"原文出现 {source_count} 次「{e['source']}」，"
                            f"译文仅出现 {preferred_count} 次首选译名「{preferred}」，"
                            "可能漏译或改写了其中一处。"
                        ),
                        "recommendation": "对照原文逐处核对，确保每处术语都使用首选译名。",
                        "confidence": None, "detector": "Terminology QA",
                        "diagnostic_version": 1,
                        "reason": (
                            f"原文出现 {source_count} 次「{e['source']}」，译文仅出现 "
                            f"{preferred_count} 次首选译名「{preferred}」"
                        ),
                    })
            for fb in e.get("forbidden") or []:
                if source_hit and fb and fb != preferred and matcher.matches(fb, tgt):
                    findings.append({
                        "type": "glossary", "severity": "actionable",
                        "entry_id": e["id"], "segment_id": segment_id,
                        "category": "terminology_consistency",
                        "summary": f"术语「{e['source']}」使用了禁止译名",
                        "source_span": e["source"], "target_span": fb,
                        "preferred_target": preferred,
                        "explanation": f"当前译文使用了术语「{e['source']}」的禁止译名「{fb}」，与已锁定术语规则冲突。",
                        "recommendation": "改用项目术语表中的首选译名，并检查同一术语在相邻段落中的译法。",
                        "confidence": None, "detector": "Terminology QA",
                        "diagnostic_version": 1,
                        "reason": f"术语「{e['source']}」使用了禁止译名「{fb}」",
                    })
    return findings

def is_core_concept_entry(entry: Mapping[str, Any]) -> bool:
    """Whether an entry was classified as a book-title / high-frequency core concept."""
    origin = str(entry.get("origin") or "").strip()
    if origin in {"auto_frozen", "book_title_core", "core_concept", "book_title"}:
        return True
    return CORE_CONCEPT_NOTE_MARKER in str(entry.get("note") or "")


def _entry_scope_allows(entry: Mapping[str, Any], index: int,
                        sections: Optional[Sequence[Mapping[str, Any]]]) -> bool:
    scope = (entry.get("scope") or "").strip()
    if models.is_book_wide_scope(scope):
        return True
    if scope.startswith("section:"):
        want_section = scope[8:]
        for sec in sections or []:
            start, end = sec.get("start_segment"), sec.get("end_segment")
            if start is not None and end is not None and start <= index <= end:
                return sec.get("section_id") == want_section
        return False
    if scope.startswith("segment:"):
        return str(index) == scope[8:]
    return False


def detect_glossary_conflicts(
    pairs: List[Dict[str, str]],
    glossary: List[models.GlossaryEntry],
    sections: Optional[List[Dict[str, Any]]] = None,
    *,
    concept_decisions: Any = None,
    state: Any = None,
    segment_offset: int = 0,
    _source_hits: Optional[Sequence[Iterable[int]]] = None,
) -> List[Dict[str, Any]]:
    """跨段扫描：同一术语在同一范围内出现多种译法时报告冲突。

    覆盖 locked 术语与（已注入但未被采用的）核心概念 provisional 条目；
    按术语在每段译文中的实际用法分组（首选 / 禁止译名 / 其他），
    出现多种用法（或核心概念 provisional 未采用首选译名）即报告 actionable。
    概念决策的 keep_variants 不再产出冲突；segment/section 例外按该段例外
    译名算作首选，不强行统一。
    """
    findings: List[Dict[str, Any]] = []
    normalized = models.normalize_glossary(glossary)
    matcher = compiled_glossary(normalized)
    preferred_owners = preferred_owner_index(normalized)
    concept = _concept_input(concept_decisions, state)
    section_doc = {"sections": sections} if sections else None
    hit_rows = None if _source_hits is None else _source_hits
    for entry_index, e in enumerate(normalized):
        status = e["status"]
        if e["behavior"] != "translate" or status not in ("locked", "provisional"):
            continue
        scope = (e.get("scope") or "").strip()
        if scope.startswith("segment:"):
            continue  # 单段条目不可能自身冲突
        preferred = e.get("preferred") or e.get("target")
        if not preferred:
            continue
        document_decision = concept.for_entry(e) if concept is not None else None
        if document_decision is not None:
            if document_decision.get("keep_variants"):
                if document_decision.get("contextual_variants"):
                    for i, p in enumerate(pairs):
                        if not isinstance(p, Mapping):
                            continue
                        global_i = segment_offset + i
                        src = str(p.get("source") or "")
                        tgt = str(p.get("target") or "")
                        if hit_rows is not None:
                            if i >= len(hit_rows) \
                                    or entry_index not in hit_rows[i]:
                                continue
                        elif not entry_source_hit(
                                e, src, matcher, entries=normalized):
                            continue
                        if not tgt.strip():
                            continue
                        if not _entry_scope_allows(e, global_i, sections):
                            continue
                        section_id = _section_id_for_segment(
                            section_doc, None, global_i)
                        decision = concept.for_entry(
                            e, segment_id=global_i, section_id=section_id)
                        if decision is None:
                            decision = document_decision
                        findings.extend(_contextual_terminology_findings(
                            e, decision, src, tgt, global_i))
                continue
            if document_decision.get("preferred_target"):
                preferred = document_decision.get("preferred_target")
        usages: Dict[str, List[int]] = {}
        labels: Dict[int, str] = {}
        matched = 0
        nonpreferred = 0
        for i, p in enumerate(pairs):
            if not isinstance(p, Mapping):
                continue
            global_i = segment_offset + i
            src, tgt = str(p.get("source") or ""), str(p.get("target") or "")
            if hit_rows is not None:
                if i >= len(hit_rows) or entry_index not in hit_rows[i]:
                    continue
            elif not entry_source_hit(e, src, matcher, entries=normalized):
                continue
            if not tgt.strip():
                continue
            if not _entry_scope_allows(e, global_i, sections):
                continue
            effective_preferred = preferred
            if concept is not None:
                section_id = _section_id_for_segment(section_doc, None, global_i)
                decision = concept.for_entry(e, segment_id=global_i,
                                             section_id=section_id)
                if decision is not None:
                    if decision.get("keep_variants"):
                        continue
                    if decision.get("preferred_target"):
                        effective_preferred = decision.get("preferred_target")
            # A suggested acronym expansion can be abbreviated after introduction.
            # Explicit locks retain their exact requirements.
            if (status == "provisional" and re.fullmatch(r"[A-Z]{2,}", e["source"])
                    and effective_preferred.startswith((e["source"] + "（", e["source"] + "("))
                    and matcher.matches(e["source"], tgt)):
                effective_preferred = e["source"]
            matched += 1
            if preferred_present(e, effective_preferred, src, tgt,
                                 matcher, preferred_owners):
                key = "preferred"
                label = effective_preferred
            else:
                nonpreferred += 1
                fb_hit = next((fb for fb in e.get("forbidden") or []
                               if fb and matcher.matches(fb, tgt)),
                              None)
                key = f"forbidden:{fb_hit}" if fb_hit else "other:未使用首选译名"
                label = fb_hit if fb_hit else "未使用首选译名"
            usages.setdefault(key, []).append(global_i)
            labels[global_i] = label
        if not usages:
            continue
        if status != "locked" and not is_core_concept_entry(e) \
                and matched < CORE_CONCEPT_MIN_OCCURRENCES:
            continue
        # Missing the locked form is already checked per segment. Absence
        # alone cannot establish two different translations.
        conflict = len(usages) > 1 or (nonpreferred and status != "locked")
        if not conflict:
            continue
        source_label = "锁定术语" if status == "locked" else "核心概念术语"
        for key, segs in sorted(usages.items()):
            kind = "首选" if key == "preferred" else (
                "禁止" if key.startswith("forbidden:") else "其他")
            for global_i in segs:
                label = labels.get(global_i, preferred)
                if len(usages) == 1:
                    summary = f"术语「{e['source']}」未使用首选译名「{preferred}」"
                else:
                    summary = f"术语「{e['source']}」在同一范围内出现多种译法"
                findings.append({
                    "type": "glossary", "severity": "actionable",
                    "entry_id": e["id"], "segment_id": global_i, "conflict": True,
                    "term_status": status,
                    "category": "terminology_consistency",
                    "summary": summary,
                    "source_span": e["source"], "target_span": label,
                    "preferred_target": preferred,
                    "explanation": summary,
                    "recommendation": "检查这些译法是否由语境差异造成；若无明确理由，请统一为项目术语表中的译法。",
                    "confidence": None, "detector": "Terminology QA",
                    "diagnostic_version": 1,
                    "reason": f"{source_label}：{summary}"
                              f"（段 {global_i} 为{kind}译法「{label}」），需人工统一",
                })
    return findings

def terminology_consistency_summary(
    pairs: Sequence[Mapping[str, Any]],
    glossary: Sequence[Mapping[str, Any]],
    sections: Optional[Sequence[Mapping[str, Any]]] = None,
    *,
    concept_decisions: Any = None,
    state: Any = None,
) -> Dict[str, Any]:
    """Read-only count of locked/core terms whose preferred translation is missing.

    Used by QA delivery summaries.  Empty targets are not counted as
    inconsistent (they are completeness findings), matching ``term_impact``.
    Concept decisions are honored: keep_variants entries are skipped and a
    segment exception expects its exception target instead of the document one.
    """
    normalized = models.normalize_glossary(glossary)
    matcher = compiled_glossary(normalized)
    preferred_owners = preferred_owner_index(normalized)
    concept = _concept_input(concept_decisions, state)
    section_doc = {"sections": sections} if sections else None
    inconsistent_segments: set = set()
    terms: List[Dict[str, Any]] = []
    for e in normalized:
        status = e["status"]
        if e["behavior"] != "translate" or status not in ("locked", "provisional"):
            continue
        preferred = e.get("preferred") or e.get("target")
        if not preferred:
            continue
        scope = (e.get("scope") or "").strip()
        if scope.startswith("segment:"):
            continue
        document_decision = concept.for_entry(e) if concept is not None else None
        if document_decision is not None:
            if document_decision.get("keep_variants"):
                if document_decision.get("contextual_variants"):
                    from . import contextual_terms
                    missing_contextual: List[int] = []
                    contextual_hits = 0
                    for i, p in enumerate(pairs):
                        if not isinstance(p, Mapping):
                            continue
                        src = str(p.get("source") or "")
                        tgt = str(p.get("target") or "")
                        if not entry_source_hit(
                                e, src, matcher, entries=normalized):
                            continue
                        if not _entry_scope_allows(e, int(i), sections):
                            continue
                        contextual_hits += 1
                        if not tgt.strip():
                            continue
                        section_id = _section_id_for_segment(
                            section_doc, None, i)
                        decision = concept.for_entry(
                            e, segment_id=i, section_id=section_id)
                        if decision is None:
                            decision = document_decision
                        check = contextual_terms.check_segment(
                            decision, src, tgt, segment_id=int(i))
                        if check["status"] == "conflicts" \
                                and not check.get("unregistered"):
                            missing_contextual.append(int(i))
                    if missing_contextual:
                        inconsistent_segments.update(missing_contextual)
                        terms.append({
                            "entry_id": e.get("id"),
                            "source": e.get("source"),
                            "preferred": "",
                            "status": status,
                            "segments": missing_contextual,
                            "contextual": True,
                        })
                continue
            if document_decision.get("preferred_target"):
                preferred = document_decision.get("preferred_target")
        hits = 0
        missing: List[int] = []
        for i, p in enumerate(pairs):
            if not isinstance(p, Mapping):
                continue
            src, tgt = str(p.get("source") or ""), str(p.get("target") or "")
            if not entry_source_hit(e, src, matcher, entries=normalized):
                continue
            if not _entry_scope_allows(e, int(i), sections):
                continue
            effective_preferred = preferred
            if concept is not None:
                section_id = _section_id_for_segment(section_doc, None, i)
                decision = concept.for_entry(e, segment_id=i,
                                             section_id=section_id)
                if decision is not None:
                    if decision.get("keep_variants"):
                        continue
                    if decision.get("preferred_target"):
                        effective_preferred = decision.get("preferred_target")
            hits += 1
            if tgt.strip() and not preferred_present(
                    e, effective_preferred, src, tgt,
                    matcher, preferred_owners):
                missing.append(int(i))
        if status != "locked" and not is_core_concept_entry(e) \
                and hits < CORE_CONCEPT_MIN_OCCURRENCES:
            continue
        if not missing:
            continue
        inconsistent_segments.update(missing)
        terms.append({
            "entry_id": e.get("id"),
            "source": e.get("source"),
            "preferred": preferred,
            "status": status,
            "segments": missing,
        })
    return {
        "inconsistent_segments": len(inconsistent_segments),
        "inconsistent_terms": len(terms),
        "terms": terms,
    }
