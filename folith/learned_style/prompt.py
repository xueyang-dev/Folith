"""学到的文风写进提示词的形式（#1223）。

分两段：``requirements_block`` 是启用特点的翻译要求，随任务的风格规则保存，翻译和
审校都看得到；``reference_block`` 是几句旧译文，只在发请求时现取，不写进任务记录，
所以导出任务和诊断包里没有资料原文。两段都有长度上限。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Mapping, Sequence, Tuple

from . import measures, store, traits

HEADER = "【译者文风】"
NOTICE = ("以下习惯从译者以前的译文里归纳。不得因此改变、增减原意；与术语表、项目规则或项目风格指南"
          "冲突时以它们为准，与通用文体要求冲突时以这里为准。")
MAX_REQUIREMENT_CHARS = 1000
REFERENCE_HEADER = "【译者旧译参考】"
REFERENCE_NOTICE = "以下句子只用来体会句法、用词和标点习惯，与本次原文无关，不要照搬其中的内容、人名或译名。"
MAX_REFERENCE_CHARS = 600
MAX_REFERENCES = 6
_SENTENCE = (12, 110)        # 太短看不出习惯，太长占地方
_ENDS = "。！？!?\n"


def refresh(directory: Path, index: Dict[str, Any], target: str) -> bool:
    """统计口径更新后用保存的正文重算；返回是否有变化。"""
    changed = False
    for source in index["sources"]:
        analysis = source.get("analysis") or {}
        if analysis.get("version") == measures.VERSION and analysis.get("lang") == measures.family(target):
            continue
        rows = store.read_text(directory, source["id"])
        source["analysis"] = measures.analyse([row[0] for row in rows], target, analysis.get("genre", ""))
        changed = True
    return changed


def trait_rows(index: Mapping[str, Any], target: str, sources: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """由给定资料得出的特点，带上用户的停用和改写。"""
    rows = traits.derive([{"id": s["id"], "analysis": s["analysis"]} for s in sources], target)
    for row in rows:
        choice = index["traits"].get(row["key"]) or {}
        row["enabled"] = choice.get("enabled", True)
        row["learned_requirement"] = row["requirement"]
        row["rewritten"] = bool(choice.get("requirement"))
        row["requirement"] = choice.get("requirement") or row["requirement"]
    return rows


def active_rows(directory: Path, target: str) -> List[Dict[str, Any]]:
    """现在起作用的特点；总开关关着就是空的。"""
    index = store.load(directory)
    if not index["enabled"] or not target:
        return []
    refresh(directory, index, target)
    rows = trait_rows(index, target, [s for s in index["sources"] if s["enabled"]])
    return [row for row in rows if row["enabled"]]


def requirements_block(rows: Sequence[Mapping[str, Any]]) -> str:
    """写给模型的要求，一行一条。放不下时用户改写过的优先，只整条舍去。"""
    if not rows:
        return ""
    used = len(HEADER) + len(NOTICE) + 2
    kept = set()
    for row in sorted(rows, key=lambda item: not item["rewritten"]):
        size = len(row["requirement"]) + 3
        if used + size <= MAX_REQUIREMENT_CHARS:
            used += size
            kept.add(row["key"])
    lines = ["- " + " ".join(str(row["requirement"]).split()) for row in rows if row["key"] in kept]
    return "\n".join([HEADER, NOTICE, *lines]) if lines else ""


def split(style_rules: Any) -> Tuple[str, str]:
    """``(其他风格规则, 译者文风)``。译者文风总是排在最后。"""
    text = str(style_rules or "")
    at = text.find(HEADER)
    return (text, "") if at < 0 else (text[:at].rstrip(), text[at:].strip())


def _sentence(text: str, start: int, end: int) -> str:
    """``start:end`` 所在的那句话。"""
    left = max((text.rfind(mark, 0, start) for mark in _ENDS), default=-1) + 1
    stops = [at for at in (text.find(mark, max(end - 1, start)) for mark in _ENDS) if at >= 0]
    right = min(stops) + 1 if stops else len(text)
    while right < len(text) and text[right] in "”’」』\"":
        right += 1
    return text[left:right].strip().lstrip("”’」』")


def reference_block(directory: Path, rows: Sequence[Mapping[str, Any]]) -> str:
    """几句能体现这些特点的旧译文；特点和资料都轮流取，同一批输入结果不变。"""
    queues = [list(row["examples"]) for row in rows if not row["examples_are_exceptions"]]
    texts: Dict[str, List[List[str]]] = {}
    picked: List[str] = []
    used = len(REFERENCE_HEADER) + len(REFERENCE_NOTICE) + 2
    for turn in range(max(map(len, queues), default=0)):
        for queue in queues:
            if turn >= len(queue) or len(picked) >= MAX_REFERENCES:
                continue
            source_id, segment, start, end = queue[turn]
            passages = texts.setdefault(source_id, store.read_text(directory, source_id))
            if segment >= len(passages):
                continue
            line = _sentence(passages[segment][0], start, end)
            if (_SENTENCE[0] <= len(line) <= _SENTENCE[1] and line not in picked
                    and used + len(line) + 3 <= MAX_REFERENCE_CHARS):
                picked.append(line)
                used += len(line) + 3
    return "\n".join([REFERENCE_HEADER, REFERENCE_NOTICE, *("- " + line for line in picked)]) if picked else ""
