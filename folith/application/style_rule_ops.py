"""风格规则候选的确认与存储（#478 D2）。

候选由 ``style_rule_candidates`` 在任务里找出，只有人确认后才写进项目的
``style_rules``，对之后新建的任务生效；未确认前提示词没有任何变化。
忽略过的候选记在项目里，不再反复出现。
"""
from __future__ import annotations

from datetime import datetime, timezone

import core
from folith import models
from folith import project as project_core
from folith import project_style
from folith.engine import projects
from folith.engine.segments import segment_uid
from folith.style_rule_candidates import find_style_candidates

DISMISSED_KEY = project_core.DISMISSED_STYLE_KEY


def candidate_key(candidate) -> str:
    return models.stable_id(candidate.kind, candidate.before, candidate.after, prefix="sc")


def _task_and_project(job_id):
    state = core.load_job_state(job_id)
    if state is None:
        raise ValueError(f"找不到任务 {job_id}")
    owner = projects.project_for_job(job_id, state)
    if owner is None or project_core.is_system_project(owner):
        raise ValueError("这个任务在「未分类」里；请先把它移入一个项目。")
    return state, owner


def candidates_for_task(job_id):
    """``[(键, 候选)]``；已确认或忽略过的不再列出。纯读取。"""
    state, owner = _task_and_project(job_id)
    seen = set(owner.get(DISMISSED_KEY) or [])
    seen.update(str(rule.get("candidate_key") or "") for rule in owner["style_rules"])
    terms = [str(entry.get(field) or "")
             for entry in projects._task_terms(state) if isinstance(entry, dict)
             for field in ("source", "target", "preferred")]
    found = find_style_candidates(state.get("pairs") or [], terms)
    return [(candidate_key(c), c) for c in found if candidate_key(c) not in seen]


def _check_project_direction(state, owner) -> None:
    """确认进项目的风格规则须与项目语言方向兼容，防止跨语种串入提示词。"""
    direction = projects.project_direction(owner)
    if not direction["target_lang"]:
        return
    task_source = str(state.get("source_lang") or "").strip()
    task_target = projects.state_target_lang(state)
    if not project_core.directions_compatible(
            direction["source_lang"], direction["target_lang"],
            task_source, task_target):
        raise ValueError(
            "这个任务的语言方向与项目不一致（或尚未确定目标语言），"
            "这条风格规则没有保存；请核对项目与任务的语言方向。")


def confirm_candidate(job_id, candidate, rule_text, actor, *, actor_type):
    """把候选写成项目风格规则；放不进提示词预算时抛错、什么都不写。"""
    actor, text = str(actor or "").strip(), str(rule_text or "").strip()
    if actor_type != "human" or not actor:
        raise ValueError("only an identified human may confirm style knowledge")
    if not text:
        raise ValueError("风格规则不能为空。")
    state, owner = _task_and_project(job_id)
    pairs = state.get("pairs") or []
    rule = {
        "rule_id": models.stable_id(text.casefold(), prefix="s"),
        "rule": text, "status": "confirmed", "confirmed_by": actor,
        "confirmed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "candidate_key": candidate_key(candidate), "source_job_id": job_id,
        "source_segments": [{"index": i, "uid": segment_uid(pairs[i])}
                            for i in candidate.segments if 0 <= i < len(pairs)],
    }
    with projects.project_mutation_lock(owner["project_id"]):
        current = projects.load_project(owner["project_id"])
        if current is None:
            raise ValueError("读不到项目记录，规则没有保存。")
        _check_project_direction(state, current)
        if any(r.get("rule_id") == rule["rule_id"] for r in current["style_rules"]):
            return current
        merged = project_core.merge_confirmed_knowledge(
            current, style_rules=[rule], source_job_id=job_id,
            source_job_name=str(state.get("filename") or ""), actor=actor)
        in_limit = any(
            r.get("rule_id") == rule["rule_id"]
            for r in merged["style_rules"][:project_core.DEFAULT_STYLE_RULE_LIMIT]
        )
        if not in_limit:
            raise ValueError(
                f"项目风格规则已经放满（提示词里最多 {project_core.DEFAULT_STYLE_RULE_LIMIT} 条），"
                "这条没有保存。请先删掉不用的规则。")
        confirmed_text = project_core.confirmed_style_rules_text(merged)
        guide = merged.get("style_guide")
        has_guide = bool(project_style.prompt_block(guide))
        over_chars = (
            project_style.full_prompt_length(confirmed_text, guide)
            > project_style.MAX_PROMPT_CHARS
            or text not in project_core.injection_for(merged)["style_rules"]
        )
        if over_chars:
            if has_guide:
                raise ValueError(
                    f"已确认风格规则与项目风格指南合计超过提示词上限"
                    f"（最多 {project_style.MAX_PROMPT_CHARS:,} 字符），这条没有保存。"
                    "请先精简风格指南、删掉不用的规则或缩短措辞。")
            raise ValueError(
                f"项目风格规则已经放满（提示词里最多 {project_style.MAX_PROMPT_CHARS:,} 字符），"
                "这条没有保存。请先删掉不用的规则或缩短措辞。")
        return projects.save_project(merged)


def dismiss_candidate(job_id, candidate):
    _state, owner = _task_and_project(job_id)
    with projects.project_mutation_lock(owner["project_id"]):
        current = projects.load_project(owner["project_id"])
        if current is None:
            raise ValueError("读不到项目记录，没有保存。")
        current[DISMISSED_KEY] = sorted(
            {*(current.get(DISMISSED_KEY) or []), candidate_key(candidate)})
        return projects.save_project(current)


def remove_rule(project_id, rule_id):
    """停用一条规则：从项目里删掉，之后新建的任务不再带上。"""
    with projects.project_mutation_lock(project_id):
        current = projects.require_project(project_id)
        gone = [r for r in current["style_rules"] if r.get("rule_id") == rule_id]
        if not gone:
            return current
        current["style_rules"] = [r for r in current["style_rules"] if r not in gone]
        keys = {r.get("candidate_key") for r in gone if r.get("candidate_key")}
        if keys:
            current[DISMISSED_KEY] = sorted({*(current.get(DISMISSED_KEY) or []), *keys})
        return projects.save_project(current)
