"""新任务查找并沿用项目里的翻译判断（#979 C3）。

只读查找按词形对照任务原文，语言方向须与项目一致；不点“沿用”什么都不写、
提示词没有任何变化。沿用是一次人工决定：复制进本任务的 ``concept_decisions``
并记下来源，之后项目里的修改不影响这个任务。按段号写的依据不带过来。
"""
from __future__ import annotations

from contextlib import nullcontext

import core
from folith import concept_cards as cc
from folith import models, project_precedents, terminology
from folith import project as project_core
from folith.engine import projects
from folith.engine.locks import job_state_mutation_lock, project_mutation_lock
from folith.engine.segments import is_excluded
from folith.entity_registry import EntityRegistry


def precedent_key(entry) -> str:
    return models.stable_id(entry["source_job_id"], *entry["member_keys"], prefix="pj")


def _task_direction(state, *, target_lang=None, source_lang=None) -> tuple[str, str]:
    """任务当前生效的语言方向：准备页显式选定的语言优先，否则读任务状态。"""
    raw_src = (source_lang if str(source_lang or "").strip()
               else state.get("source_lang"))
    raw_tgt = (target_lang if str(target_lang or "").strip()
               else projects.state_target_lang(state))
    return str(raw_src or "").strip(), str(raw_tgt or "").strip()


def _same_direction(entry, state, *, target_lang=None, source_lang=None) -> bool:
    """判断与任务方向是否一致。

    判断记了目标语言时，任务目标语言必须已知且相同（未知不得沿用，防止串语种）；
    旧记录没有记语言的照旧兼容；源语言双方都已知时必须相同。
    """
    mine_src, mine_tgt = project_core.direction_key(
        entry.get("source_lang"), entry.get("target_lang"))
    raw_src, raw_tgt = _task_direction(
        state, target_lang=target_lang, source_lang=source_lang)
    theirs_src, theirs_tgt = project_core.direction_key(raw_src, raw_tgt)
    if mine_tgt and (not theirs_tgt or mine_tgt != theirs_tgt):
        return False
    if mine_src and theirs_src and mine_src != theirs_src:
        return False
    return True


def _locked_elsewhere(entry, terms):
    """判断与任务生效术语表里锁定的译名冲突时，列出 ``(原词, 术语译名)``。"""
    if not entry["keep_variants"] and not entry["preferred_target"]:
        return []
    members = {str(key).casefold() for key in entry["member_keys"]}
    found = []
    for term in models.normalize_glossary(terms):
        if term["status"] != "locked":
            continue
        forms = terminology.source_forms(term)
        if not (members & {form.casefold() for form in forms}):
            continue
        if term["behavior"] == "preserve":
            if (not entry["keep_variants"]
                    and str(entry["preferred_target"]).strip() in forms):
                continue
            found.append((term["source"], "保留原文"))
            continue
        target = str(term.get("preferred") or term.get("target") or "").strip()
        if term["behavior"] != "translate" or not target:
            continue
        if entry["keep_variants"] or target != entry["preferred_target"]:
            found.append((term["source"], target))
    return found


def _matches(job_id, state, *, target_lang=None, source_lang=None):
    owner = projects.project_for_job(job_id, state)
    eff_source, eff_target = _task_direction(
        state, target_lang=target_lang, source_lang=source_lang)
    if owner is None or not projects._injection_allowed(
            owner, eff_target, eff_source):
        return []
    # 任务还没有术语表时，开跑会注入项目术语，按那一份查冲突。
    terms = projects._task_terms(state) or project_core.injection_for(owner)["glossary"]
    texts = [(i, str(pair.get("source") or ""))
             for i, pair in enumerate(state.get("pairs") or [])
             if isinstance(pair, dict) and not is_excluded(pair)]
    decisions = state.get("concept_decisions")
    found = []
    for entry in owner.get(project_precedents.KEY) or []:
        if entry["source_job_id"] == job_id \
                or not _same_direction(entry, state,
                                       target_lang=target_lang,
                                       source_lang=source_lang) \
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


def matches_for_task(job_id, *, target_lang=None, source_lang=None):
    """``[{key, precedent, segments, term_conflicts}]``；决定过的概念不列。纯读取。"""
    return _matches(job_id, _load(job_id),
                    target_lang=target_lang, source_lang=source_lang)


def _adopt_locked(job_id, state, key, *, target_lang=None, source_lang=None):
    match = next(
        (m for m in _matches(job_id, state,
                             target_lang=target_lang, source_lang=source_lang)
         if m["key"] == key),
        None,
    )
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


def adopt(job_id, key, *, target_lang=None, source_lang=None):
    """把一条判断写成本任务的概念决策。

    加锁顺序与全仓一致：项目锁（project_mutation_lock）→ 任务锁（job_state_mutation_lock），
    使读取项目术语/判断与写入任务概念决策在同一事务窗口内完成，避免与并发锁定项目术语竞态。
    """
    for _ in range(2):
        hint = _load(job_id)
        owner_id = projects.resolved_project_id(hint)
        project_lock = (
            nullcontext()
            if not owner_id or project_core.is_system_project_id(owner_id)
            else project_mutation_lock(owner_id)
        )
        with project_lock, job_state_mutation_lock(job_id):
            if core._job_execution_alive(job_id):
                raise ValueError("任务仍在执行，请等待后台处理结束")
            state = _load(job_id)
            if projects.resolved_project_id(state) != owner_id:
                continue
            return _adopt_locked(
                job_id, state, key,
                target_lang=target_lang, source_lang=source_lang)
    raise ValueError("任务所属项目刚发生变化，请重新打开后再沿用。")
