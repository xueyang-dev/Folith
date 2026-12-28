"""从人工修改里找反复出现的同类改法（#478 D1）。

纯函数：只读传入的段落，不写盘，不调用模型。对照的是人工第一次改动前的
译文（``_translation_edit_restore.target``）和现在的译文。只提机械可描述
的改法（用词与称谓、标点、数字写法），候选必须由人确认后才能成为规则。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Any, Iterable, List, Mapping, Sequence

from folith.engine.segments import is_excluded

MIN_SEGMENTS = 3
MAX_COUNTER_RATIO = 0.2
MAX_FRAGMENT = 12       # 超过这个长度的替换按改写句子处理，不归纳
MIN_SIMILARITY = 0.5    # 整段相似度低于此值视为重译，整段不归纳

_TOKEN_RE = re.compile(
    r"\d+(?:[.,]\d+)*[%％]?"
    r"|[^\W\d_\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]+"
    r"|\s+|.", re.S)
_PUNCT_RE = re.compile(r"^(?:[^\w\s]|_)+$")
_DIGIT_RE = re.compile(r"\d")
_CN_NUMBER_RE = re.compile(r"[〇零一二两三四五六七八九十百千万亿]|百分之")


@dataclass(frozen=True)
class StyleCandidate:
    kind: str                  # "wording" | "punctuation" | "number"
    before: str                # number 类为写法代号，例如 "arabic"
    after: str
    examples: tuple            # ((段落下标, 旧片段, 新片段), ...)
    counter_segments: tuple    # 人工确认过、仍保留旧写法的段落下标

    @property
    def segments(self) -> tuple:
        return tuple(sorted({e[0] for e in self.examples}))


def _number_key(before: str, after: str):
    """数字写法的改法归类；数值本身不参与归类。"""
    old_digit, new_digit = bool(_DIGIT_RE.search(before)), bool(_DIGIT_RE.search(after))
    if old_digit and not new_digit and _CN_NUMBER_RE.search(after):
        return "arabic", "chinese"
    if new_digit and not old_digit and _CN_NUMBER_RE.search(before):
        return "chinese", "arabic"
    if old_digit and new_digit:
        if re.sub(r"[,\s]", "", before) == re.sub(r"[,\s]", "", after):
            return ("grouped", "ungrouped") if "," in before else ("ungrouped", "grouped")
    return None


def _classify(before: str, after: str, terms: Sequence[str]):
    """一处改动 → ``(类别, 旧, 新)``；术语、专名、纯数值改动返回 None。"""
    before, after = before.strip(), after.strip()
    if before == after or max(len(before), len(after)) > MAX_FRAGMENT:
        return None
    number = _number_key(before, after)
    if number:
        return ("number", *number)
    if _DIGIT_RE.search(before + after):
        return None
    if all(not side or _PUNCT_RE.match(side) for side in (before, after)):
        return "punctuation", before, after
    if not before:
        return None
    # 专名：任一侧出现首字母大写的拉丁词，或与术语互相包含。
    if any(w[:1].isupper() for w in re.findall(r"[A-Za-zÀ-ɏ]+", f"{before} {after}")):
        return None
    for side in (before, after):
        if not side:
            continue
        if any(term in side or (len(side) > 1 and side in term) for term in terms):
            return None
    return "wording", before, after


def _changes(old: str, new: str):
    a, b = _TOKEN_RE.findall(old), _TOKEN_RE.findall(new)
    matcher = SequenceMatcher(None, a, b, autojunk=False)
    if SequenceMatcher(None, old, new, autojunk=False).ratio() < MIN_SIMILARITY:
        return
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag != "equal":
            yield "".join(a[i1:i2]), "".join(b[j1:j2])


def _keeps_old(kind: str, before: str, after: str, text: str) -> bool:
    if kind == "number":
        if before == "arabic":
            return bool(_DIGIT_RE.search(text))
        if before == "grouped":
            return bool(re.search(r"\d,\d{3}", text))
        if before == "ungrouped":
            return bool(re.search(r"\d{5,}", text))
        return False          # 汉字数字常是成语或量词，无法可靠认反例
    if not before:
        return False          # 纯插入的标点没有“旧写法”可查
    if after and before in after:
        text = text.replace(after, "")
    if before.isascii() and before.isalpha():
        return re.search(rf"\b{re.escape(before)}\b", text) is not None
    return before in text


def find_style_candidates(pairs: Sequence[Mapping[str, Any]],
                          terms: Iterable[str] = ()) -> List[StyleCandidate]:
    """按支持段落数从多到少返回候选；``terms`` 是术语表里的原文与译名。"""
    terms = tuple({str(t).strip() for t in terms or () if str(t).strip()})
    grouped: dict = {}
    confirmed = []
    for index, pair in enumerate(pairs or ()):
        if not isinstance(pair, Mapping) or is_excluded(pair):
            continue
        current = str(pair.get("target") or "")
        if pair.get("human_edited") or pair.get("human_accepted"):
            confirmed.append((index, current))
        if not pair.get("human_edited"):
            continue
        restore = pair.get("_translation_edit_restore")
        old = str(restore.get("target") or "") if isinstance(restore, Mapping) else ""
        if not old or old == current:
            continue
        for before, after in _changes(old, current):
            key = _classify(before, after, terms)
            if key:
                grouped.setdefault(key, []).append((index, before.strip(), after.strip()))
    result = []
    for (kind, before, after), examples in grouped.items():
        support = {e[0] for e in examples}
        if len(support) < MIN_SEGMENTS:
            continue
        counters = tuple(i for i, text in confirmed
                         if i not in support and _keeps_old(kind, before, after, text))
        if len(counters) / (len(counters) + len(support)) > MAX_COUNTER_RATIO:
            continue
        result.append(StyleCandidate(kind, before, after, tuple(examples), counters))
    result.sort(key=lambda c: (-len(c.segments), c.kind, c.before, c.after))
    return result
