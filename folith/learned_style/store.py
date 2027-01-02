"""风格资料的磁盘存储：``<项目目录>/style_sources/``。

* ``index.json``   开关、资料清单、统计结果、用户对特点的停用与改写；不含资料正文；
* ``<id>.json``    一份资料的段落。

单独成目录而不写进 ``project.json``：旧版本保存项目时会丢掉不认识的字段，
项目记忆导出也会带上 ``project.json`` 的内容。删除项目时整个目录一起删除。

这里只做读写，加锁由 ``application.learned_style_ops`` 负责。
"""
from __future__ import annotations

import json
import re
import uuid
from pathlib import Path
from typing import Any, Dict, List, Mapping

from folith.storage import atomic_file, persistence_guard

SCHEMA = "folith-learned-style-v1"
DIRECTORY = "style_sources"
_ID = re.compile(r"^src-[0-9a-f]{32}$")


class StoreUnreadable(RuntimeError):
    """索引存在但读不出来。此时拒绝写入，避免盖掉用户的资料清单。"""


def new_id() -> str:
    return "src-" + uuid.uuid4().hex


def empty() -> Dict[str, Any]:
    return {"schema": SCHEMA, "enabled": True, "sources": [], "traits": {}}


def _valid(value: Any) -> bool:
    return (isinstance(value, dict) and value.get("schema") == SCHEMA
            and isinstance(value.get("sources"), list) and isinstance(value.get("traits"), dict)
            and all(isinstance(s, dict) and _ID.match(str(s.get("id"))) for s in value["sources"]))


def load(project_dir: Path) -> Dict[str, Any]:
    """读索引；没有文件就是空的。读不出来时抛错，不当成空的。"""
    path = Path(project_dir) / DIRECTORY / "index.json"
    try:
        value = persistence_guard.read_existing_json_for_write(path, validate=_valid)
    except (OSError, persistence_guard.ContentCorrupt) as exc:
        raise StoreUnreadable("风格资料的清单读不出来，没有做任何改动。") from exc
    return empty() if value is persistence_guard.MISSING else {**empty(), **value}


def _write(path: Path, value: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        temporary.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        atomic_file.replace_file(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def save(project_dir: Path, index: Mapping[str, Any]) -> None:
    """写索引，并清掉清单里没有的资料正文（上次写到一半时可能留下）。"""
    directory = Path(project_dir) / DIRECTORY
    _write(directory / "index.json", index)
    known = {source["id"] for source in index["sources"]}
    for path in [*directory.glob("src-*.json"), *directory.glob(".src-*.tmp")]:
        if path.stem not in known:
            atomic_file.unlink_file(path)


def write_text(project_dir: Path, source_id: str, passages: List[List[str]]) -> None:
    _write(Path(project_dir) / DIRECTORY / f"{source_id}.json", {"schema": SCHEMA, "passages": passages})


def read_text(project_dir: Path, source_id: str) -> List[List[str]]:
    """``[[译文, 原文, 章节], …]``；文件不在或损坏时返回空列表，例句就不显示。"""
    if not _ID.match(str(source_id)):
        return []
    path = Path(project_dir) / DIRECTORY / f"{source_id}.json"
    try:
        value = persistence_guard.read_existing_json_for_write(path)
        return [] if value is persistence_guard.MISSING else [
            [str(part) for part in (list(row) + ["", "", ""])[:3]] for row in value["passages"]]
    except (OSError, ValueError, TypeError, KeyError):
        return []


def delete_text(project_dir: Path, source_id: str) -> None:
    if _ID.match(str(source_id)):
        atomic_file.unlink_file(Path(project_dir) / DIRECTORY / f"{source_id}.json")
