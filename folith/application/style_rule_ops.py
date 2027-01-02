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


def _found_candidates(job_id):
    state, owner = _task_and_project(job_id)
    seen = set(owner.get(DISMISSED_KEY) or [])
    seen.update(str(rule.get("candidate_key") or "") for rule in owner["style_rules"])
    terms = [str(entry.get(field) or "")
             for entry in projects._task_terms(state) if isinstance(entry, dict)
             for field in ("source", "target", "preferred")]
    found = find_style_candidates(state.get("pairs") or [], terms)
    return state, owner, [(candidate_key(c), c) for c in found
                          if candidate_key(c) not in seen]


def candidates_for_task(job_id):
    """``[(键, 候选)]``；已确认或忽略过的不再列出。纯读取。"""
    _state, _owner, rows = _found_candidates(job_id)
    return rows


def candidate_rows(job_id):
    """界面用：``[{key, candidate, previews}]``，附带每条例句的原文与改前译文。

    纯读取；扫描由调用方放到后台线程。``previews`` 只取前 3 条例句。
    """
    state, _owner, rows = _found_candidates(job_id)
    pairs = state.get("pairs") or []
    result = []
    for key, candidate in rows:
        previews = []
        for index, before, after in candidate.examples[:3]:
            pair = pairs[index] if 0 <= index < len(pairs) and isinstance(pairs[index], dict) else {}
            restore = pair.get("_translation_edit_restore")
            old_target = (str(restore.get("target") or "")
                          if isinstance(restore, dict) else "")
            previews.append({
                "index": int(index), "before": str(before or ""),
                "after": str(after or ""), "target": str(pair.get("target") or ""),
                "old_target": old_target,
            })
        result.append({"key": key, "candidate": candidate, "previews": previews})
    return result


def _check_direction(direction, state) -> None:
    """确认进项目的风格规则须与项目语言方向兼容，防止跨语种串入提示词。"""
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


def _check_project_direction(state, owner) -> None:
    _check_direction(projects.project_direction(owner), state)


def _build_rule(state, job_id, candidate, text, actor) -> dict:
    pairs = state.get("pairs") or []
    return {
        "rule_id": models.stable_id(text.casefold(), prefix="s"),
        "rule": text, "status": "confirmed", "confirmed_by": actor,
        "confirmed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "candidate_key": candidate_key(candidate), "source_job_id": job_id,
        "source_job_name": str(state.get("filename") or ""),
        "source_segments": [{"index": i, "uid": segment_uid(pairs[i])}
                            for i in candidate.segments if 0 <= i < len(pairs)],
    }


def _enabled(project) -> list:
    return [rule for rule in project["style_rules"] if not rule.get("disabled")]


def _evaluate(current, state, job_id, candidate, text, actor, *,
              check_duplicate: bool = True) -> dict:
    """与 confirm_candidate 完全同一套判断；只算不写。"""
    current = project_core.normalize_project(current)
    rule = _build_rule(state, job_id, candidate, text, actor)
    if check_duplicate and any(
            r.get("rule_id") == rule["rule_id"] for r in current["style_rules"]):
        return {"ok": True, "duplicate": True, "rule": rule, "merged": current}
    merged = project_core.merge_confirmed_knowledge(
        current, style_rules=[rule], source_job_id=job_id,
        source_job_name=str(state.get("filename") or ""), actor=actor)
    in_limit = any(
        r.get("rule_id") == rule["rule_id"]
        for r in _enabled(merged)[:project_core.DEFAULT_STYLE_RULE_LIMIT]
    )
    if not in_limit:
        return {"ok": False, "reason": "rule_limit", "rule": rule,
                "rule_limit": project_core.DEFAULT_STYLE_RULE_LIMIT}
    confirmed_text = project_core.confirmed_style_rules_text(merged)
    guide = project_core.active_style_guide(merged)
    full_length = project_style.full_prompt_length(confirmed_text, guide)
    injected = project_core.injection_for(merged)["style_rules"]
    if full_length > project_style.MAX_PROMPT_CHARS or text not in injected:
        return {
            "ok": False, "reason": "budget", "rule": rule,
            "limit": project_style.MAX_PROMPT_CHARS,
            "full_length": full_length,
            "has_guide": bool(project_style.prompt_block(guide)),
        }
    return {"ok": True, "rule": rule, "merged": merged}


def _budget_allows(current, state, job_id, candidate, text, actor) -> bool:
    result = _evaluate(current, state, job_id, candidate, text, actor,
                       check_duplicate=False)
    return bool(result.get("ok"))


def _max_fitting_length(current, state, job_id, candidate, text, actor) -> int:
    """仍能通过 confirm 判断的最长规则字符数（按当前项目快照计算）。"""
    low, high = 0, len(text)
    while low < high:
        mid = (low + high + 1) // 2
        if _budget_allows(current, state, job_id, candidate, "x" * mid, actor):
            low = mid
        else:
            high = mid - 1
    return low


def candidate_fit(style_rules, style_guide, *, project_id: str, candidate,
                  rule_text, source_job_id: str = "", source_job_name: str = "",
                  style_guide_disabled=(),
                  project_direction: dict | None = None,
                  task_direction: tuple[str, str] | None = None,
                  actor: str = "user") -> dict:
    """界面用的纯内存预检：confirm_candidate 会拒绝的输入这里同样判否。

    返回的 ``remaining`` 是这条规则最多还能保留多少字符（与 confirm_candidate
    的预算判断同源），用于在界面上写出差多少字符。
    """
    text = str(rule_text or "").strip()
    direction = dict(project_direction or {})
    task_source, task_target = tuple(task_direction or ("", ""))[:2]
    state = {"filename": str(source_job_name or ""),
             "source_lang": str(task_source or ""),
             "target_lang": str(task_target or ""), "pairs": []}
    current = project_core.normalize_project({
        "project_id": str(project_id or "project"), "name": "",
        "source_lang": str(direction.get("source_lang") or ""),
        "target_lang": str(direction.get("target_lang") or ""),
        "style_rules": list(style_rules or []), "style_guide": style_guide or {},
        "style_guide_disabled": list(style_guide_disabled),
    })
    base = {"rule_chars": len(text), "remaining": len(text), "shortfall": 0,
            "limit": project_style.MAX_PROMPT_CHARS,
            "rules_count": len(_enabled(current)),
            "rule_limit": project_core.DEFAULT_STYLE_RULE_LIMIT}
    if not text:
        return {**base, "ok": False, "reason": "empty"}
    try:
        _check_direction({"source_lang": str(direction.get("source_lang") or ""),
                          "target_lang": str(direction.get("target_lang") or "")},
                         state)
    except ValueError as exc:
        return {**base, "ok": False, "reason": "direction", "message": str(exc)}
    result = _evaluate(current, state, str(source_job_id or ""), candidate, text, actor)
    if result.get("ok"):
        return {**base, "ok": True, "reason": ""}
    if result.get("reason") == "rule_limit":
        return {**base, "ok": False, "reason": "rule_limit", "remaining": 0,
                "shortfall": len(text)}
    remaining = _max_fitting_length(
        current, state, str(source_job_id or ""), candidate, text, actor)
    return {**base, "ok": False, "reason": "budget", "remaining": remaining,
            "shortfall": max(0, len(text) - remaining)}


def style_budget(project: dict | None = None, *, style_rules=None,
                 style_guide=None, style_guide_disabled=()) -> dict:
    """规则与风格指南合计占用的提示词字符数（与 confirm_candidate 同源）。"""
    if project is None:
        project = {"project_id": "project", "style_rules": list(style_rules or []),
                   "style_guide": style_guide or {}, "style_guide_disabled": list(style_guide_disabled)}
    current = project_core.normalize_project(project)
    confirmed = project_core.confirmed_style_rules_text(current)
    guide = project_core.active_style_guide(current)
    guide_text = project_style.prompt_block(guide)
    used = project_style.full_prompt_length(confirmed, guide)
    limit = project_style.MAX_PROMPT_CHARS
    return {
        "used": used, "limit": limit, "rules_chars": len(confirmed),
        "guide_chars": len(guide_text), "rules_count": len(current["style_rules"]),
        "rule_limit": project_core.DEFAULT_STYLE_RULE_LIMIT,
        "over": used > limit,
        "guide_crowded_out": bool(confirmed and guide_text and used > limit),
    }


def confirm_candidate(job_id, candidate, rule_text, actor, *, actor_type):
    """把候选写成项目风格规则；放不进提示词预算时抛错、什么都不写。"""
    actor, text = str(actor or "").strip(), str(rule_text or "").strip()
    if actor_type != "human" or not actor:
        raise ValueError("only an identified human may confirm style knowledge")
    if not text:
        raise ValueError("风格规则不能为空。")
    state, owner = _task_and_project(job_id)
    with projects.project_mutation_lock(owner["project_id"]):
        current = projects.load_project(owner["project_id"])
        if current is None:
            raise ValueError("读不到项目记录，规则没有保存。")
        _check_project_direction(state, current)
        result = _evaluate(current, state, job_id, candidate, text, actor)
        if result.get("duplicate"):
            return current
        if not result.get("ok"):
            if result.get("reason") == "rule_limit":
                raise ValueError(
                    f"项目风格规则已经放满（提示词里最多 {project_core.DEFAULT_STYLE_RULE_LIMIT} 条），"
                    "这条没有保存。请先删掉不用的规则。")
            if result.get("has_guide"):
                raise ValueError(
                    f"已确认风格规则与项目风格指南合计超过提示词上限"
                    f"（最多 {project_style.MAX_PROMPT_CHARS:,} 字符），这条没有保存。"
                    "请先精简风格指南、删掉不用的规则或缩短措辞。")
            raise ValueError(
                f"项目风格规则已经放满（提示词里最多 {project_style.MAX_PROMPT_CHARS:,} 字符），"
                "这条没有保存。请先删掉不用的规则或缩短措辞。")
        return projects.save_project(result["merged"])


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
    """删除一条规则：从项目里删掉，之后新建的任务不再带上。"""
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


# ---------------- 手写、改写与停用 ----------------

def _require_fits(project) -> None:
    """启用的规则超出提示词上限时不保存：多出来的部分不会真的发给模型。"""
    budget = style_budget(project)
    limit = project_core.DEFAULT_STYLE_RULE_LIMIT
    if len(_enabled(project)) > limit:
        raise ValueError(f"启用的规则最多 {limit} 条。请先停用或删掉不用的规则。")
    if budget["over"]:
        raise ValueError(
            f"启用的规则和风格指南合计超过 {budget['limit']:,} 字符，这次没有保存。"
            "请缩短措辞，或先停用不用的规则。")


def _change(project_id, change):
    with projects.project_mutation_lock(project_id):
        current = project_core.normalize_project(projects.require_project(project_id))
        if project_core.is_system_project(current):
            raise ValueError("「未分类」没有风格规则；请先新建一个项目。")
        change(current)
        return projects.save_project(current)


def _rule_of(project, rule_id):
    found = next((r for r in project["style_rules"] if rule_id and r.get("rule_id") == rule_id), None)
    if found is None:
        raise ValueError("这条规则已经不在项目里。")
    return found


def _clean_rule(rule_text, project, *, besides="") -> str:
    text = " ".join(str(rule_text or "").split())
    if not text:
        raise ValueError("风格规则不能为空。")
    if any(r["rule"].casefold() == text.casefold() and r.get("rule_id") != besides
           for r in project["style_rules"]):
        raise ValueError("项目里已经有这条规则。")
    return text


def add_rule(project_id, rule_text, actor="user"):
    """手写一条规则。"""
    def change(project):
        text = _clean_rule(rule_text, project)
        project["style_rules"].append({
            "rule_id": models.stable_id(text.casefold(), prefix="s"), "rule": text,
            "status": "confirmed", "confirmed_by": actor,
            "confirmed_at": datetime.now(timezone.utc).isoformat(timespec="seconds")})
        _require_fits(project)
    return _change(project_id, change)


def edit_rule(project_id, rule_id, rule_text):
    """改措辞；来源、停用状态都不变。"""
    def change(project):
        rule = _rule_of(project, rule_id)
        longer = len(str(rule_text or "")) > len(rule["rule"])
        rule["rule"] = _clean_rule(rule_text, project, besides=rule_id)
        if longer and not rule.get("disabled"):
            _require_fits(project)
    return _change(project_id, change)


def set_rule_enabled(project_id, rule_id, enabled):
    def change(project):
        rule = _rule_of(project, rule_id)
        if enabled:
            rule.pop("disabled", None)
            _require_fits(project)
        else:
            rule["disabled"] = True
    return _change(project_id, change)


def set_guide_field_enabled(project_id, field, enabled):
    """停用或启用风格指南的一栏；内容留着。"""
    if field not in project_style.STYLE_GUIDE_LABELS:
        raise ValueError("风格指南里没有这一栏。")

    def change(project):
        off = set(project["style_guide_disabled"])
        project["style_guide_disabled"] = sorted(off - {field} if enabled else off | {field})
    return _change(project_id, change)
