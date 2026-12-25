"""新任务查找并沿用项目里的翻译判断（#979 C3）。

只读查找按词形对照任务原文，语言方向须与项目一致；不点“沿用”什么都不写、
提示词没有任何变化。沿用是一次人工决定：复制进本任务的 ``concept_decisions``
并记下来源，之后项目里的修改不影响这个任务。按段号写的依据不带过来。
"""
from __future__ import annotations

import core
from folith import concept_cards as cc
from folith import models, project_precedents, terminology
from folith import project as project_core
from folith.engine import projects
from folith.engine.locks import _serialized_job_mutation
from folith.engine.segments import is_excluded
from folith.entity_registry import EntityRegistry


def precedent_key(entry) -> str:
    return models.stable_id(entry["source_job_id"], *entry["member_keys"], prefix="pj")


def _same_direction(entry, state) -> bool:
    """双方都记了语言且不同就不算同一方向；旧记录没有语言的照旧。"""
    mine = project_core.direction_key(entry.get("source_lang"), entry.get("target_lang"))
    theirs = project_core.direction_key(
        state.get("source_lang"), projects.state_target_lang(state))
    return all(not a or not b or a == b for a, b in zip(mine, theirs))


def _locked_elsewhere(entry, terms):
    """判断与任务生效术语表里锁定的译名冲突时，列出 ``(原词, 术语译名)``。"""
    if not entry["keep_variants"] and not entry["preferred_target"]:
        return []
    members = {str(key).casefold() for key in entry["member_keys"]}
    found = []
    for term in models.normalize_glossary(terms):
        if term["status"] != "locked":
            continue
        if not (members & {form.casefold() for form in terminology.source_forms(term)}):
            continue
        if term["behavior"] == "preserve":
            found.append((term["source"], "保留原文"))
            continue
        target = str(term.get("preferred") or term.get("target") or "").strip()
        if term["behavior"] != "translate" or not target:
            continue
        if entry["keep_variants"] or target != entry["preferred_target"]:
            found.append((term["source"], target))
    return found


def _matches(job_id, state):
    owner = projects.project_for_job(job_id, state)
    if owner is None or not projects._injection_allowed(
            owner, projects.state_target_lang(state), state.get("source_lang")):
        return []
    # 任务还没有术语表时，开跑会注入项目术语，按那一份查冲突。
    terms = projects._task_terms(state) or project_core.injection_for(owner)["glossary"]
    texts = [(i, str(pair.get("source") or ""))
             for i, pair in enumerate(state.get("pairs") or [])
             if isinstance(pair, dict) and not is_excluded(pair)]
    decisions = state.get("concept_decisions")
    found = []
    for entry in owner.get(project_precedents.KEY) or []:
        if entry["source_job_id"] == job_id or not _same_direction(entry, state) \
                or cc.decision_for_keys(decisions, entry["member_keys"]):
            continue
        hits = [i for i, text in texts
                if any(terminology.term_matches(key, text) for key in entry["member_keys"])]
        if hits:
            found.append({"key": precedent_key(entry), "precedent": entry, "segments": hits,
                          "term_conflicts": _locked_elsewhere(entry, terms)})
    return found


def _load(job_id):
    state = core.load_job_state(job_id)
    if state is None:
        raise ValueError("找不到任务")
    return state


def matches_for_task(job_id):
    """``[{key, precedent, segments, term_conflicts}]``；决定过的概念不列。纯读取。"""
    return _matches(job_id, _load(job_id))


@_serialized_job_mutation
def adopt(job_id, key):
    """把一条判断写成本任务的概念决策。"""
    if core._job_execution_alive(job_id):
        raise ValueError("任务仍在执行，请等待后台处理结束")
    state = _load(job_id)
    match = next((m for m in _matches(job_id, state) if m["key"] == key), None)
    if match is None:
        raise ValueError("这条判断已经不适用，请重新打开。")
    if match["term_conflicts"]:
        source, target = match["term_conflicts"][0]
        if match["precedent"].get("keep_variants"):
            raise ValueError(
                f"术语表已把 {source} 锁定为 {target}，与分译判断冲突，请先改术语。")
        raise ValueError(f"术语表已把 {source} 锁定为 {target}，请先改术语。")
    entry = match["precedent"]
    decisions = cc.normalize_concept_decisions(state.get("concept_decisions"))
    registry = EntityRegistry(state.get("entity_registry") or [])
    optional = {name: entry[name] for name in (
        "rejected_alternatives", "related_terms", "scope_note") if name in entry}
    if entry.get("contextual_variants"):
        optional["contextual_variants"] = [
            {k: v for k, v in variant.items() if k != "evidence_segments"}
            for variant in entry["contextual_variants"]]
    cc.record_concept_decision(
        decisions, member_keys=entry["member_keys"], registry=registry,
        preferred_target=entry["preferred_target"], keep_variants=entry["keep_variants"],
        note=entry["note"], status="confirmed",
        adopted_from={name: entry[name] for name in (
            "source_job_id", "source_title", "confirmed_at")}, **optional)
    state["concept_decisions"] = decisions
    state["entity_registry"] = registry.to_list()
    from folith.engine.glossary_ops import _refresh_entity_consistency
    _refresh_entity_consistency(state, actor="user")
    core._invalidate_final_delivery_state(state)
    core.save_job_state(job_id, state)
    return cc.decision_for_keys(decisions, entry["member_keys"])
