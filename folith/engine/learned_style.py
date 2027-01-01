"""学到的文风接进翻译：新任务的风格规则和请求里的旧译参考（#1223）。

读不出资料时当作没有，不拦住翻译；页面上会另外提示资料有问题。
"""
from __future__ import annotations

import logging
from typing import Any, List, Mapping, Tuple

from folith import project as project_core
from folith.learned_style import prompt

log = logging.getLogger(__name__)


def _active(project: Mapping[str, Any]) -> Tuple[Any, List[Mapping[str, Any]]]:
    import core
    from . import projects

    directory = project_core.project_dir(core.OUTPUT_DIR, project["project_id"])
    return directory, prompt.active_rows(directory, projects.project_direction(project)["target_lang"])


def injection_text(project: Mapping[str, Any]) -> str:
    """新任务要带上的翻译要求。"""
    try:
        return prompt.requirements_block(_active(project)[1])
    except Exception as exc:  # noqa: BLE001 - 文风读不出来不应阻断翻译
        log.warning("学到的文风没有用上：%s", type(exc).__name__)
        return ""


def reference_text(state: Mapping[str, Any], style_rules: str) -> str:
    """翻译请求附带的旧译参考。

    任务开始时没有带上文风，或者后来关掉了开关、删掉了资料，就不再附带。
    """
    if not prompt.split(style_rules)[1]:
        return ""
    from . import projects

    try:
        project = projects.load_project(projects.resolved_project_id(state))
        return prompt.reference_block(*_active(project)) if project else ""
    except Exception as exc:  # noqa: BLE001 - 同上
        log.warning("旧译参考没有用上：%s", type(exc).__name__)
        return ""
