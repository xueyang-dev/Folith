"""学到的文风：添加资料、查看特点、停用与改写（#1223）。

界面和命令行都从这里进。统计全部在本机完成，不调用模型。
解析大文件要几秒，调用方应放到后台线程。
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

import core
from folith import project as project_core
from folith.engine import projects
from folith.learned_style import measures, reader, store, traits

MAX_REQUIREMENT = 400


@dataclass
class Candidate:
    """一份检查过的资料。``problem`` 非空时不能添加。"""

    name: str
    format: str
    problem: str = ""
    facts: Optional[Dict[str, Any]] = None
    language: str = ""
    source_language: str = ""
    units: int = 0
    genre: str = ""
    notes: Optional[Dict[str, Any]] = None
    preview: Sequence[str] = ()
    passages: Sequence[Sequence[str]] = ()
    digest: str = ""
    analysis: Optional[Dict[str, Any]] = None


def _project(project_id: str) -> Dict[str, Any]:
    project = projects.require_project(project_id)
    if project_core.is_system_project(project):
        raise ValueError("「未分类」不能学习文风；请先新建一个项目。")
    return project


def _directory(project: Dict[str, Any]) -> Path:
    return project_core.project_dir(core.OUTPUT_DIR, project["project_id"])


def _target(project: Dict[str, Any]) -> str:
    target = projects.project_direction(project)["target_lang"]
    if not target:
        raise ValueError("请先设置项目的目标语言，再添加资料。")
    return target


def inspect_file(project_id: str, path: str) -> Candidate:
    """读一份文件并统计，不写盘。文件有问题时返回 ``problem``，不抛错。"""
    project = _project(project_id)
    target = _target(project)
    source = Path(path)
    candidate = Candidate(name=source.stem, format=source.suffix.lower().lstrip("."))
    try:
        if source.stat().st_size > reader.MAX_FILE_BYTES:
            raise reader.SourceProblem("too_large")
        reading = reader.read(source.name, source.read_bytes(), target)
    except OSError:
        candidate.problem = "unreadable"
        return candidate
    except reader.SourceProblem as problem:
        candidate.problem, candidate.facts = problem.code, dict(problem.facts)
        candidate.language = str(problem.facts.get("language") or "")
        candidate.units = int(problem.facts.get("units") or 0)
        return candidate
    texts = [passage.text for passage in reading.passages]
    candidate.digest = hashlib.sha256("\n".join(texts).encode("utf-8")).hexdigest()
    candidate.language, candidate.source_language = reading.language, reading.source_language
    candidate.notes = reader.notes_of(reading)
    candidate.preview = [text[:200] for text in texts[:6]]
    candidate.passages = [[p.text, p.source, p.where] for p in reading.passages]
    candidate.analysis = measures.analyse(texts, target)
    candidate.units, candidate.genre = candidate.analysis["units"], candidate.analysis["genre"]
    if any(item.get("digest") == candidate.digest for item in store.load(_directory(project))["sources"]):
        candidate.problem = "duplicate"
    return candidate


def add_sources(project_id: str, candidates: Sequence[Candidate]) -> List[str]:
    """把检查过的资料存进项目，返回新资料的编号。已有的停用和改写都保留。"""
    with core.project_mutation_lock(project_id):
        project = _project(project_id)
        directory = _directory(project)
        index = store.load(directory)
        known = {item.get("digest") for item in index["sources"]}
        added = []
        try:
            for candidate in candidates:
                if candidate.problem or not candidate.passages or candidate.digest in known:
                    continue
                source_id = store.new_id()
                added.append(source_id)
                store.write_text(directory, source_id, [list(row) for row in candidate.passages])
                known.add(candidate.digest)
                index["sources"].append({
                    "id": source_id, "name": candidate.name, "format": candidate.format, "enabled": True,
                    "language": candidate.language, "source_language": candidate.source_language,
                    "digest": candidate.digest, "notes": dict(candidate.notes or {}),
                    "added_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    "analysis": candidate.analysis})
            if added:
                store.save(directory, index)
        except BaseException:
            for source_id in added:      # 清单没写成，就不留下没人管的正文
                store.delete_text(directory, source_id)
            raise
    return added


def _current(directory: Path, index: Dict[str, Any], target: str) -> bool:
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


def _trait_rows(index: Dict[str, Any], target: str, sources: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    rows = traits.derive([{"id": s["id"], "analysis": s["analysis"]} for s in sources], target)
    for row in rows:
        choice = index["traits"].get(row["key"]) or {}
        row["enabled"] = choice.get("enabled", True)
        row["learned_requirement"] = row["requirement"]
        row["rewritten"] = bool(choice.get("requirement"))
        row["requirement"] = choice.get("requirement") or row["requirement"]
    return rows


def _mutate(project_id: str, change) -> Any:
    with core.project_mutation_lock(project_id):
        directory = _directory(_project(project_id))
        index = store.load(directory)
        result = change(directory, index)
        store.save(directory, index)
        return result


def view(project_id: str) -> Dict[str, Any]:
    """页面要的全部数据，不含资料正文。"""
    project = _project(project_id)
    directory = _directory(project)
    index = store.load(directory)
    target = projects.project_direction(project)["target_lang"]
    if index["sources"] and target and _current(directory, index, target):
        _mutate(project_id, lambda where, fresh: _current(where, fresh, target))
        index = store.load(directory)
    sources = [{"id": s["id"], "name": s["name"], "format": s["format"], "enabled": bool(s["enabled"]),
                "language": s["language"], "source_language": s["source_language"], "notes": s["notes"],
                "genre": s["analysis"]["genre"], "units": s["analysis"]["units"]} for s in index["sources"]]
    rows = _trait_rows(index, target, [s for s in index["sources"] if s["enabled"]]) if target else []
    return {"enabled": bool(index["enabled"]), "sources": sources, "traits": rows, "target_lang": target}


def examples(project_id: str, trait_key: str, limit: int = 0) -> List[Dict[str, Any]]:
    """一个特点的例句，几份资料轮流取：``{source_id, text, source, where, start, end}``。"""
    directory = _directory(_project(project_id))
    row = next((t for t in view(project_id)["traits"] if t["key"] == trait_key), None)
    if row is None:
        return []
    texts, queues = {}, {}
    for source_id, segment, start, end in row["examples"]:
        queues.setdefault(source_id, []).append((segment, start, end))
    spots = [(sid, *queue[i]) for i in range(max(map(len, queues.values()), default=0))
             for sid, queue in queues.items() if i < len(queue)]
    found = []
    for source_id, segment, start, end in spots[:limit or None]:
        rows = texts.setdefault(source_id, store.read_text(directory, source_id))
        if segment < len(rows):
            text, original, where = rows[segment]
            found.append({"source_id": source_id, "text": text, "source": original, "where": where,
                          "start": start, "end": end})
    return found


def set_enabled(project_id: str, enabled: bool) -> None:
    """「使用学到的文风」总开关；自定规则不受影响。"""
    _mutate(project_id, lambda _directory, index: index.update(enabled=bool(enabled)))


def _source(index: Dict[str, Any], source_id: str) -> Dict[str, Any]:
    found = next((s for s in index["sources"] if s["id"] == source_id), None)
    if found is None:
        raise ValueError("这份资料已经不在项目里。")
    return found


def set_source_enabled(project_id: str, source_id: str, enabled: bool) -> None:
    """是否参考这份资料；取消只是不参考，不删除。"""
    _mutate(project_id, lambda _directory, index: _source(index, source_id).update(enabled=bool(enabled)))


def set_source_genre(project_id: str, source_id: str, genre: str) -> None:
    """改正自动判断的文本类型，并按新类型重新统计。"""
    if genre not in measures.GENRES:
        raise ValueError("不支持的文本类型。")
    target = _target(_project(project_id))

    def change(directory, index):
        source = _source(index, source_id)
        rows = store.read_text(directory, source_id)
        source["analysis"] = measures.analyse([row[0] for row in rows], target, genre)
    _mutate(project_id, change)


def set_trait(project_id: str, trait_key: str, *, enabled: Optional[bool] = None,
              requirement: Optional[str] = None) -> None:
    """停用、启用或改写一个特点。``requirement`` 传空串恢复学到的写法。"""
    if not traits.is_known(trait_key):
        raise ValueError("没有这个特点。")
    text = None if requirement is None else str(requirement).strip()
    if text and len(text) > MAX_REQUIREMENT:
        raise ValueError(f"翻译要求不能超过 {MAX_REQUIREMENT} 字。")

    def change(_directory, index):
        choice = dict(index["traits"].get(trait_key) or {})
        if enabled is not None:
            choice["enabled"] = bool(enabled)
        if text is not None:
            choice["requirement"] = text
        index["traits"][trait_key] = choice
    _mutate(project_id, change)


def removal_impact(project_id: str, source_id: str) -> List[str]:
    """删除这份资料后会消失的特点（标题），供确认窗口列出。"""
    project = _project(project_id)
    index = store.load(_directory(project))
    _source(index, source_id)
    target = _target(project)
    used = [s for s in index["sources"] if s["enabled"]]
    left = {t["key"] for t in _trait_rows(index, target, [s for s in used if s["id"] != source_id])}
    return [t["title"] for t in _trait_rows(index, target, used) if t["key"] not in left]


def remove_source(project_id: str, source_id: str) -> None:
    """删除资料正文和由它得出的统计、例句。改写过的要求是用户自己写的，保留。"""
    def change(directory, index):
        _source(index, source_id)
        store.delete_text(directory, source_id)
        index["sources"] = [s for s in index["sources"] if s["id"] != source_id]
    _mutate(project_id, change)
