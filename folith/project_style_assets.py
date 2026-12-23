"""Persistence and import/export for the project style-guide asset (#477).

The Qt project page calls this module for the small read → mutate → write
window.  It uses the same project lock and the same ``project.json`` as the
termbase, so a style-guide edit can never race a glossary edit.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

from . import project_style


def _core():
    import core
    return core


def load(project_id: str) -> Dict[str, Any]:
    project = _core().load_project(project_id)
    if project is None:
        raise ValueError("找不到这个项目。")
    return project_style.normalize_style_guide(project.get("style_guide") or {})


def save(project_id: str, value: Any) -> Dict[str, Any]:
    core = _core()
    guide = project_style.normalize_style_guide(value)
    with core.project_mutation_lock(project_id):
        project = core.load_project(project_id)
        if project is None:
            raise ValueError("找不到这个项目。")
        project["style_guide"] = guide
        core.save_project(project)
    return guide


def import_from_path(project_id: str, path: str, *, kind: str = "") -> Dict[str, Any]:
    result = project_style.import_file(path, kind=kind)
    guide = save(project_id, result.guide)
    return {**result.to_dict(), "guide": guide}


def export_markdown_path(project_id: str, path: str) -> str:
    target = Path(path)
    if target.exists():
        raise FileExistsError(f"目标文件已存在，未覆盖：{target.name}。请另选保存位置。")
    text = project_style.export_markdown(load(project_id))
    target.write_text(text, encoding="utf-8")
    return text
