"""Split out of core.py.

Moved verbatim out of ``core.py``; ``core`` re-exports every public and private
name defined here.  Anything still owned by ``core`` is read late-bound through
``_c`` so that tests (and callers) that patch ``core.X`` keep working.
"""

import hashlib
import json
from datetime import datetime
from datetime import timezone
from folith import entity_exceptions as _entity_exceptions
from folith import entity_registry as _entity_registry
from folith import finalization as _finalization
from folith.glossary_human_edits import (
    glossary_entry_changes,
    human_modified_glossary_ids,
    is_human_action,
    legacy_modified_glossary_ids,
)
from folith import knowledge as _knowledge
from folith import models as _models
from folith import script_leak as _script_leak
from folith.engine.glossary_checks import normalize_glossary
from folith.engine.locks import _serialized_job_mutation
from folith.engine.tm_store import state_target_lang
from folith.engine.tm_store import tm_project_id
from folith.engine._link import core as _c


def load_context_artifacts(job_id, state=None):
    """Load persisted context artifacts, tolerating older or partial jobs."""
    state = state if state is not None else _c.load_job_state(job_id)
    state = state or {}

    def read_json(name, default):
        path = _c.job_dir(job_id) / name
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, TypeError, ValueError):
            return default

    units = state.get("semantic_units") or read_json("semantic_units.json", [])
    digests = state.get("section_digests") or read_json("section_digests.json", [])
    synopsis = state.get("document_synopsis")
    stored_synopsis = read_json("document_synopsis.json", None)
    if not isinstance(synopsis, dict):
        synopsis = {}
    if not synopsis or (synopsis.get("status") == "pending"
                        and isinstance(stored_synopsis, dict)
                        and stored_synopsis.get("status") != "pending"):
        synopsis = stored_synopsis or {}
    return {
        "semantic_units": units if isinstance(units, list) else [],
        "section_digests": digests if isinstance(digests, list) else [],
        "document_synopsis": synopsis if isinstance(synopsis, dict) else {},
        "warnings": list(state.get("understanding_warnings") or []),
    }


# ================= 术语审核状态（草稿 / 锁定 / 拒绝 / 冻结）=================
@_serialized_job_mutation
def save_glossary_draft(job_id, entries):
    """保存术语审核草稿（不冻结）。刷新/重启后从 TERMS_PREPARED 恢复。"""
    state = _c.load_job_state(job_id)
    if state is None:
        return None
    norm = normalize_glossary(entries)
    before = normalize_glossary(state.get("glossary") or [])
    _record_glossary_entry_changes(state, before, norm, actor="user")
    state["glossary_draft"] = norm
    state["glossary"] = norm
    state["stage"] = "TERMS_PREPARED"
    _refresh_source_term_conflicts(state)
    _refresh_duplicate_term_conflicts(state)
    _c.save_job_state(job_id, state)
    return state


def _glossary_mutation_note(action, detail, actor):
    return {
        "action": action,
        "finding_id": detail.get("finding_id") or "glossary",
        "note": detail.get("note") or "",
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "actor": str(actor or "user"),
        "actor_type": "human",
        "previous_status": detail.get("previous_status"),
        "new_status": detail.get("new_status"),
    }


def _record_glossary_entry_changes(state, before, after, *, actor="user"):
    if not is_human_action({"actor": actor, "actor_type": "human"}):
        return
    for change in glossary_entry_changes(before, after):
        state.setdefault("human_actions", []).append(_glossary_mutation_note(
            change["action"],
            {"finding_id": change["finding_id"],
             "note": change["note"],
             "previous_status": change.get("previous_status"),
             "new_status": change.get("new_status")},
            actor))


@_serialized_job_mutation
def update_glossary_entry(job_id, entry_id, *, preferred=None, domain=None,
                          status=None, note=None, forbidden=None, actor="user"):
    """原地修改一条术语条目并生成新的术语版本。返回 (state, ok, message)。

    与 `save_glossary_draft` 的区别：后者是「翻译前准备术语」，会把任务阶段改回
    TERMS_PREPARED。语言资产管理中心对**已完成任务**做一次术语修订，不应该把
    任务打回准备阶段，因此这里直接改条目、记录人工动作，然后走既有的
    `freeze_glossary` —— 术语决策变化必须产生新版本并失效受影响段落，这条
    不变量不能被绕过。
    """
    state = _c.load_job_state(job_id)
    if state is None:
        return None, False, "任务不存在"
    entries = normalize_glossary(state.get("glossary") or [])
    target = next((item for item in entries
                   if str(item.get("id")) == str(entry_id)), None)
    if target is None:
        return state, False, "找不到该术语"
    before = {key: (list(target.get(key) or []) if key == "forbidden" else target.get(key))
              for key in ("preferred", "target", "domain", "status", "note", "forbidden")}
    if preferred is not None:
        text = str(preferred or "").strip()
        if not text:
            return state, False, "推荐译法不能为空"
        target["preferred"] = text
        target["target"] = text
        target["proposed_target"] = text
    if domain is not None:
        target["domain"] = str(domain or "").strip()
    if status is not None:
        if status not in _models.STATUSES:
            return state, False, f"非法术语状态：{status}"
        target["status"] = status
    if note is not None:
        target["note"] = str(note or "").strip()
    if forbidden is not None:
        # 禁用译名：译文里出现就报术语问题（见 terminology.check_glossary_compliance）。
        target["forbidden"] = [text for text in dict.fromkeys(
            str(item or "").strip() for item in forbidden) if text]
    after = {key: (list(target.get(key) or []) if key == "forbidden" else target.get(key))
             for key in before}
    if before == after:
        return state, True, "没有需要保存的改动"
    entries = normalize_glossary(entries)
    state["glossary"] = entries
    state["glossary_draft"] = entries
    state.setdefault("human_actions", []).append(_glossary_mutation_note(
        "glossary_entry_updated",
        {"finding_id": f"glossary:{entry_id}",
         "note": "在语言资产管理中心修改术语条目",
         "previous_status": before.get("status"),
         "new_status": after.get("status")}, actor))
    frozen = _freeze_glossary_state(job_id, state, entries, frozen_by=actor)
    _c.save_job_state(job_id, frozen)
    version = (frozen or {}).get("glossary_frozen", {}).get("version") \
        if isinstance(frozen, dict) else None
    suffix = f"，术语版本已更新为 v{version}" if version else ""
    return frozen or state, True, f"已更新术语并生成新的术语版本{suffix}"


@_serialized_job_mutation
def delete_glossary_entry(job_id, entry_id, actor="user"):
    """删除一条术语条目并生成新的术语版本。返回 (state, ok, message)。"""
    state = _c.load_job_state(job_id)
    if state is None:
        return None, False, "任务不存在"
    entries = normalize_glossary(state.get("glossary") or [])
    kept = [item for item in entries if str(item.get("id")) != str(entry_id)]
    if len(kept) == len(entries):
        return state, False, "找不到该术语"
    state["glossary"] = kept
    state["glossary_draft"] = kept
    state.setdefault("human_actions", []).append(_glossary_mutation_note(
        "glossary_entry_deleted",
        {"finding_id": f"glossary:{entry_id}",
         "note": "在语言资产管理中心删除术语条目"}, actor))
    frozen = _freeze_glossary_state(job_id, state, kept, frozen_by=actor)
    _c.save_job_state(job_id, frozen)
    return frozen or state, True, "已删除该术语并生成新的术语版本"


@_serialized_job_mutation
def add_glossary_entry(job_id, source, target, *, domain="", scope="document",
                       status="locked", actor="user"):
    """在指定任务中新增一条术语并生成新的术语版本。

    返回 (state, ok, message, entry_id)。长期保存位置只有「项目术语」——
    术语写在任务的术语表里并通过冻结版本生效；当前没有独立的全局术语库。
    """
    source = str(source or "").strip()
    target = str(target or "").strip()
    if not source:
        return None, False, "原术语不能为空", ""
    if not target:
        return None, False, "推荐译法不能为空", ""
    if status not in _models.STATUSES:
        return None, False, f"非法术语状态：{status}", ""
    state = _c.load_job_state(job_id)
    if state is None:
        return None, False, "任务不存在", ""
    entries = normalize_glossary(state.get("glossary") or [])
    existing = next((item for item in entries
                     if str(item.get("source") or "").casefold()
                     == source.casefold()), None)
    if existing is not None:
        current = str(existing.get("preferred") or existing.get("target") or "").strip()
        if current.casefold() != target.casefold():
            return state, False, f"该术语已存在，推荐译法为「{current}」；请先编辑原条目", \
                str(existing.get("id") or "")
        return state, False, "该术语已存在", str(existing.get("id") or "")
    entry = _models.normalize_glossary_entry({
        "source": source, "target": target, "preferred": target,
        "behavior": "translate", "status": status, "scope": scope,
        "domain": str(domain or "").strip(),
        "note": "由人工在语言资产管理中心新增",
        "evidence": [{
            "evidence_type": "user", "source_name": "语言资产管理中心",
            "note": "人工新增术语", "quote": "", "url": "",
        }],
    })
    if entry is None:
        return state, False, "术语内容无效", ""
    entries.append(entry)
    entries = normalize_glossary(entries)
    state["glossary"] = entries
    state["glossary_draft"] = entries
    state.setdefault("human_actions", []).append(_glossary_mutation_note(
        "glossary_entry_added",
        {"finding_id": f"glossary:{entry.get('id')}",
         "note": f"在语言资产管理中心新增术语「{source}」"}, actor))
    frozen = _freeze_glossary_state(job_id, state, entries, frozen_by=actor)
    _c.save_job_state(job_id, frozen)
    return frozen or state, True, "已新增术语并生成新的术语版本", str(entry.get("id") or "")


def _apply_glossary_staleness(state, job_id=None):
    """把受冻结术语表变更影响的段落标记 stale，并清除其 TM 信任。

    权威集合：每次调用都重新计算（先清旧标记/旧 stale finding，
    再标记当前受影响段）。stale 段：
    - stale_due_to_glossary = True，reviewed = False，from_tm = False；
    - 追加 blocking finding（type=glossary_stale），交付回到 review_required；
    - 保留翻译记忆原文与译文，但取消审校资格，防止后续任务命中旧译文。
    """
    from folith import delivery as _delivery
    from folith.terminology import (glossary_stale_details, glossary_changes_since,
                                    glossary_changes_affect_segments)
    from folith.translation_evidence import _review_dependency_segment_ids

    details = glossary_stale_details(state)
    stale = sorted({int(item["index"]) for item in details})
    pairs = state.get("pairs") or []
    current_glossary = normalize_glossary(
        (state.get("glossary_frozen") or {}).get("entries")
        or state.get("glossary") or [])
    current_glossary_hash = _models.glossary_hash(current_glossary)
    stale_event_ids = []
    changes_by_hash = {}
    for event in state.get("review_evidence") or []:
        if not isinstance(event, dict) or not (
                event.get("review_scope") == "current_translation"
                or event.get("phase") == "formal_review"):
            continue
        event_hash = str((event.get("translation_core") or {}).get(
            "glossary_hash") or event.get("glossary_hash") or "")
        if event_hash and event_hash != current_glossary_hash \
                and event.get("review_event_id"):
            if event_hash not in changes_by_hash:
                changes_by_hash[event_hash] = glossary_changes_since(state, event_hash)
            if not glossary_changes_affect_segments(
                    state, changes_by_hash[event_hash], _review_dependency_segment_ids(event)):
                continue
            stale_event_ids.append(str(event["review_event_id"]))
    if stale or stale_event_ids:
        _c._invalidate_translation_reviews(
            state, stale,
            "canonical glossary changed; independent review must be refreshed",
            review_event_ids=stale_event_ids, preserve_tm=True)
    for p in pairs:
        p.pop("stale_due_to_glossary", None)
    state["findings"] = [f for f in state.get("findings") or []
                         if f.get("type") != "glossary_stale"]
    if not stale:
        return state, []

    state["knowledge_candidates"] = _knowledge.discard_candidates_for_segments(
        state.get("knowledge_candidates") or [], stale)
    state["translation_continuity"] = list(state["knowledge_candidates"])

    for i in stale:
        p = pairs[i]
        p["stale_due_to_glossary"] = True
        p["reviewed"] = False
        p["from_tm"] = False
        p["review_status"] = "not_reviewed"
        for key in ("accepted_target", "human_accepted", "accepted_by_human",
                    "target_provenance"):
            p.pop(key, None)
    fg = state.get("glossary_frozen") or {}
    for detail in details:
        i = int(detail["index"])
        if not 0 <= i < len(pairs):
            continue
        source = str(detail.get("source") or "").strip()
        previous = str(detail.get("previous_target") or "").strip()
        preferred = str(detail.get("preferred_target") or "").strip()
        entry_id = str(detail.get("entry_id") or "").strip() or None
        if source and previous and preferred and previous != preferred:
            change = f"术语「{source}」的首选译名由「{previous}」改为「{preferred}」"
            summary = f"术语「{source}」译名已变更，本段需要重新确认"
            explanation = (
                f"冻结术语表已更新：{change}，但本段译文仍可能使用旧译名或尚未"
                "采用新译名，需要确认或重译。")
            reason = f"术语「{source}」译名已变更：{previous} -> {preferred}"
        elif source:
            change = f"术语「{source}」已变更为「{preferred or '（未定）'}」"
            summary = f"术语「{source}」已变更，本段需要重新确认"
            explanation = (
                f"冻结术语表已更新：{change}，本段原有译文可能不再符合最新术语规则。")
            reason = f"术语「{source}」已变更（当前 v{fg.get('version')}），本段需复核或重译"
        else:
            summary = "冻结术语表已变更，本段需要重新确认"
            explanation = (
                f"冻结术语表已从当前版本变更为 v{fg.get('version')}，"
                "本段原有译文可能不再符合最新术语规则。")
            reason = f"冻结术语表已变更（当前 v{fg.get('version')}），本段需复核或重译"
        state["findings"].append({
            "segment_id": i, "segment_index": i,
            "severity": "blocking",
            "type": "glossary_stale",
            "entry_id": entry_id,
            "source": source,
            "preferred_target": preferred,
            "previous_target": previous,
            "category": "terminology_consistency",
            "summary": summary,
            "source_span": source or None,
            "target_span": previous or None,
            "explanation": explanation,
            "recommendation": "用最新首选译名核对或重译本段，再运行审校；确认无误后解除阻断。",
            "confidence": None, "detector": "Terminology QA",
            "diagnostic_version": 1,
            "reason": reason,
        })

    # 受影响段不得继续作为可信翻译记忆
    tm = _c.load_tm(tm_project_id(state))
    dirty = False
    job_lang = state_target_lang(state)
    for i in stale:
        src = pairs[i]["source"]
        if _c.tm_withdraw(tm, src, job_lang, reason="术语版本变化，需要重新审校"):
            dirty = True
    if dirty:
        _c.save_tm(tm, tm_project_id(state))
    state["delivery_approved_by_human"] = False
    state["delivery_approval"] = None

    stats = state.setdefault("review_stats", {})
    unresolved = [f for f in state["findings"] if not f.get("resolved")]
    stats["blocking"] = sum(1 for f in unresolved
                            if f["severity"] == "blocking")
    stats["actionable"] = sum(1 for f in unresolved
                              if f["severity"] == "actionable")
    stats["informational"] = sum(1 for f in unresolved
                                 if f["severity"] == "informational")
    state["has_blocking"] = stats["blocking"] > 0
    state["delivery_status"] = _delivery.compute_delivery_status(state)
    if job_id:
        from folith import academic_writer
        segment_ids = [
            _finalization.segment_id(job_id, index, pairs[index])
            for index in stale if 0 <= index < len(pairs)
        ]
        propagated = academic_writer.propagate_artifact_staleness(
            state, input_segment_ids=segment_ids)
        enriched = dict(state)
        enriched["_finalization_artifacts"] = _c._finalization_artifacts(job_id)
        state["dependency_impact"] = _finalization.build_dependency_impact(
            enriched, job_id, stale, "冻结术语表变化")
        affected_cases = [name.split(":", 1)[1] for name in propagated
                          if str(name).startswith("case:")]
        _finalization.mark_case_reviews_stale(
            state, affected_cases, "冻结术语表变化影响了本案例绑定段落")
        if propagated:
            academic = state.setdefault("academic_state", {})
            if any(name in propagated for name in {"sections", "report", "validation", "review"}):
                state["p3_done"] = False
                state["p3_md"] = ""
                state["p3_sections"] = []
                academic["status"] = "stale"
            _c._reset_final_qa(state, "冻结术语表变化；相关案例与学术下游需重新检查")
            _c._invalidate_final_delivery_state(state)
    return state, stale


def _clear_reviewed_glossary_staleness(state):
    """A review pass on a now-compliant segment clears its stale gate.

    The stale flag/finding is removed only when the current translation no
    longer has an uncovered old rendering for any renamed term.  Old-target
    segments stay blocked even if a reviewer erroneously says clean.
    """
    pairs = state.get("pairs") or []
    candidates = {
        i for i, pair in enumerate(pairs)
        if isinstance(pair, dict)
        and pair.get("stale_due_to_glossary")
        and pair.get("reviewed") is True
    }
    if not candidates:
        return state
    from folith.terminology import (compiled_glossary, entry_source_hit,
                                    glossary_stale_details,
                                    target_satisfies_entry)

    blocking_by_index = {}
    for item in glossary_stale_details(state, indexes=sorted(candidates)):
        blocking_by_index.setdefault(int(item["index"]), []).append(item)
    current = normalize_glossary(
        (state.get("glossary_frozen") or {}).get("entries")
        or state.get("glossary") or [])
    current_hash = _models.glossary_hash(current)
    matcher = compiled_glossary(current)
    cur_by_id = {str(entry.get("id") or ""): entry for entry in current}
    cur_by_source = {entry["source"].casefold(): entry for entry in current}
    clear = []
    for index in sorted(candidates):
        pending = blocking_by_index.get(index, [])
        blocked = False
        for detail in pending:
            old_pref = str(detail.get("previous_target") or "").strip()
            new_pref = str(detail.get("preferred_target") or "").strip()
            entry_id = str(detail.get("entry_id") or "").strip()
            source = str(detail.get("source") or "").strip()
            entry = (cur_by_id.get(entry_id)
                     or cur_by_source.get(source.casefold()))
            if old_pref and new_pref \
                    and old_pref.casefold() != new_pref.casefold():
                blocked = True  # rename still has an uncovered old form
                break
            if entry is None or not target_satisfies_entry(
                    entry, str(pairs[index].get("target") or "")):
                blocked = True
                break
        if not blocked:
            clear.append(index)
    if not clear:
        return state
    for index in clear:
        pair = pairs[index]
        pair.pop("stale_due_to_glossary", None)
        pair["glossary_hash_used"] = current_hash
        source = str(pair.get("source") or "")
        pair["glossary_entry_ids"] = [
            str(entry.get("id") or "") for entry in current
            if str(entry.get("status") or "") != "rejected"
            and entry.get("id")
            and entry_source_hit(entry, source, matcher, entries=current)
        ]
        for finding in state.get("findings") or []:
            if not isinstance(finding, dict):
                continue
            if finding.get("type") != "glossary_stale":
                continue
            if finding.get("segment_index") != index \
                    or finding.get("resolved"):
                continue
            finding["resolved"] = True
            finding["status"] = "resolved"
            finding["resolution"] = {
                "action": "glossary_review_passed",
                "note": "审校通过，译文已符合当前术语表",
                "timestamp": datetime.now(timezone.utc).isoformat(
                    timespec="seconds"),
                "actor": "system",
            }
    unresolved = [item for item in state.get("findings") or []
                  if isinstance(item, dict) and not item.get("resolved")]
    stats = state.setdefault("review_stats", {})
    for severity in ("blocking", "actionable", "informational"):
        stats[severity] = sum(item.get("severity") == severity
                              for item in unresolved)
    from folith import delivery as _delivery
    state["has_blocking"] = bool(_delivery.unresolved_blocking(state))
    state["delivery_status"] = _delivery.compute_delivery_status(state)
    return state


@_serialized_job_mutation
def set_glossary_entry_status(job_id, entry_ids, status):
    """批量修改术语状态（candidate/provisional/locked/rejected）。"""
    if status not in ("candidate", "provisional", "locked", "rejected"):
        raise ValueError(f"非法状态：{status}")
    state = _c.load_job_state(job_id)
    if state is None:
        return None
    ids = set(entry_ids or [])
    existing_ids = {e.get('id') for e in state.get('glossary') or []}
    if not ids or not ids.issubset(existing_ids):
        raise ValueError('术语已变化，请刷新后重试')
    changed = []
    for e in state.get("glossary") or []:
        if e.get("id") in ids:
            old = e.get('status')
            if old != status:
                e["status"] = status
                changed.append(str(e.get('id')))
                state.setdefault('human_actions', []).append(_glossary_mutation_note(
                    'glossary_status_updated', {'finding_id': f"glossary:{e.get('id')}",
                    'previous_status': old, 'new_status': status}, 'user'))
    if changed and state.get('p2_done'):
        state = _freeze_glossary_state(job_id, state, state.get('glossary') or [], frozen_by='user')
        state['glossary_draft'] = list(state.get('glossary') or [])
    elif changed:
        _refresh_source_term_conflicts(state)
        _refresh_duplicate_term_conflicts(state)
    _c.save_job_state(job_id, state)
    return state


def review_knowledge_candidate(job_id, candidate_id, decision, actor="user"):
    """Apply an explicit human decision to one persisted knowledge candidate.

    This preserves the existing task-level mutation contract: ``project_term``
    locks the candidate in the task glossary and freezes its version. Callers
    that need cross-task reuse must then explicitly pass that confirmed state
    through ``promote_job_to_project`` (the Memory gate). There is intentionally
    no global glossary store.
    """
    allowed = {"project_term", "task_only", "rejected"}
    if decision not in allowed:
        raise ValueError(f"非法知识候选决策：{decision}")
    state = _c.load_job_state(job_id)
    if state is None:
        return None, False, "任务不存在"
    actor = str(actor or "").strip()
    if not actor:
        return state, False, "人工确认必须记录 actor"
    candidate = next((item for item in state.get("knowledge_candidates") or []
                      if _knowledge.candidate_id(item) == str(candidate_id)), None)
    if candidate is None:
        return state, False, "找不到待确认词条"
    if candidate.get("decision"):
        return state, False, "该词条已经处理过"

    context = _knowledge.candidate_context(candidate, state)
    timestamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    previous_status = str(candidate.get("status") or "emergent_candidate")

    def record(action, note, event):
        candidate["decision"] = decision
        candidate["decision_at"] = timestamp
        candidate["decision_by"] = actor
        candidate["decision_note"] = note
        candidate["status"] = {
            "project_term": "promoted_project_term",
            "task_only": "accepted_task",
            "rejected": "rejected",
        }[decision]
        state["translation_continuity"] = [
            dict(item) for item in state.get("knowledge_candidates") or []
            if isinstance(item, dict)
        ]
        state.setdefault("knowledge_events", []).append({
            "type": "human_candidate_decision",
            "candidate_id": context["candidate_id"],
            "source": context["source"],
            "observed_target": context["proposed_target"],
            "decision": decision,
            "scope": "document" if decision == "project_term" else "task",
            "timestamp": timestamp,
            "actor": actor,
            "actor_type": "human",
            "note": note,
            "previous_status": previous_status,
            "new_status": candidate["status"],
            **event,
        })
        state.setdefault("human_actions", []).append({
            "action": action,
            "finding_id": f"knowledge:{context['candidate_id']}",
            "note": note,
            "timestamp": timestamp,
            "actor": actor,
            "actor_type": "human",
            "previous_status": previous_status,
            "new_status": candidate["status"],
        })

    if decision == "project_term":
        if context["conflicts"]:
            return state, False, "与现有项目术语冲突，未覆盖现有术语"
        entries = normalize_glossary(
            state.get("glossary") or (state.get("glossary_frozen") or {}).get("entries") or [])
        matching = [entry for entry in entries
                    if entry.get("source", "").casefold() == context["source"].casefold()]
        target = context["proposed_target"]
        changed = False
        if matching:
            entry = matching[0]
            current = str(entry.get("preferred") or entry.get("target") or "").strip()
            if current.casefold() != target.casefold():
                return state, False, "与现有术语译名冲突，未覆盖现有术语"
            if entry.get("status") != "locked":
                entry["status"] = "locked"
                entry["preferred"] = target
                entry["target"] = target
                changed = True
            entry_id = entry.get("id")
        else:
            entry = _models.normalize_glossary_entry({
                "source": context["source"],
                "proposed_target": target,
                "target": target,
                "preferred": target,
                "behavior": "translate",
                "status": "locked",
                "scope": "document",
                "occurrences": context["occurrences"],
                "note": "由人工从翻译流知识候选提升为项目术语",
                "evidence": [{
                    "evidence_type": "user",
                    "source_name": "译页知识候选",
                    "note": f"来自第 {(context['first_observed_segment'] + 1) if context['first_observed_segment'] is not None else '?'} 段的人工确认",
                    "quote": context["source_context"],
                    "url": "",
                }],
            })
            if entry is None:
                return state, False, "词条内容无效，未加入项目术语"
            entries.append(entry)
            entry_id = entry.get("id")
            changed = True
        candidate["promotion_entry_id"] = entry_id
        record("knowledge_project_term", "人工确认并加入项目术语；术语版本将更新", {
            "entry_id": entry_id,
        })
        state["glossary"] = entries
        _c.save_job_state(job_id, state)
        if changed or not state.get("glossary_frozen"):
            state = freeze_glossary(job_id, entries=entries, frozen_by=actor,
                                    _record_changes=False)
        return state, True, "已加入项目术语，并通过术语版本冻结流程保存"

    if decision == "task_only":
        record("knowledge_task_only", "人工确认仅在本任务采用，不加入项目术语", {})
        _c.save_job_state(job_id, state)
        return state, True, "已记录为仅本任务采用"

    record("knowledge_rejected", "人工拒绝该知识候选", {})
    _c.save_job_state(job_id, state)
    return state, True, "已拒绝该知识候选"


@_serialized_job_mutation
def confirm_translation_style_rule(
    job_id, rule, actor, *, actor_type, note="", source_finding_id="",
):
    """Explicitly promote one human-confirmed style rule into Project Memory."""
    actor = str(actor or "").strip()
    text = str(rule or "").strip()
    if actor_type != "human" or not actor:
        raise ValueError("only an identified human may confirm style knowledge")
    if not text:
        raise ValueError("confirmed style rule must not be empty")
    state = _c.load_job_state(job_id)
    if state is None:
        raise ValueError(f"找不到任务 {job_id}")
    rule_id = _models.stable_id(text.casefold(), prefix="s")
    existing = next((item for item in state.get("confirmed_style_rules") or []
                     if isinstance(item, dict) and item.get("rule_id") == rule_id), None)
    if existing is not None:
        return state, existing
    timestamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    record = {
        "rule_id": rule_id,
        "rule": text,
        "status": "confirmed",
        "confirmed_by": actor,
        "confirmed_at": timestamp,
        "note": str(note or "").strip(),
        "source_finding_id": str(source_finding_id or "").strip(),
    }
    state.setdefault("confirmed_style_rules", []).append(record)
    state.setdefault("human_actions", []).append({
        "finding_id": record["source_finding_id"] or f"style:{rule_id}",
        "action": "confirm_style_rule",
        "actor": actor,
        "actor_type": "human",
        "timestamp": timestamp,
        "note": record["note"] or text,
        "previous_status": "candidate",
        "new_status": "confirmed",
        "rule_id": rule_id,
    })
    excluded = _c._translation_review_finding(state, record["source_finding_id"])
    excluded_segment = excluded.get("segment_id") if excluded else None
    indexes = [index for index in range(len(state.get("pairs") or []))
               if index != excluded_segment]
    _c._invalidate_translation_reviews(
        state, indexes, "confirmed style knowledge changed review dependencies")
    if indexes:
        _c._invalidate_final_delivery_state(state)
    _c.save_job_state(job_id, state)
    return state, record


@_serialized_job_mutation
def freeze_glossary(job_id, entries=None, frozen_by="user", *,
                    _record_changes=True):
    """冻结术语表：生成新版本 + 确定性 glossary_hash。

    修改后再次冻结 -> 新版本追加到 glossary_versions，不悄悄覆盖旧冻结状态。
    相同 canonical 内容再次冻结 -> 不创建新版本（幂等）。
    冻结新版本后立即对已翻译段落执行术语依赖失效（stale 标记 + TM 清除）。
    """
    state = _c.load_job_state(job_id)
    if state is None:
        return None
    norm = normalize_glossary(
        entries if entries is not None else state.get("glossary") or [])
    if _record_changes:
        before = normalize_glossary(state.get("glossary") or [])
        _record_glossary_entry_changes(state, before, norm, actor=frozen_by)
    state = _freeze_glossary_state(job_id, state, norm, frozen_by=frozen_by)
    _c.save_job_state(job_id, state)
    return state


def _freeze_glossary_state(job_id, state, entries=None, *, frozen_by='user'):
    """Apply the version change to a loaded state; the caller commits it once."""
    was_final = state.get("delivery_status") == "final"
    norm = normalize_glossary(entries if entries is not None
                              else state.get("glossary") or [])
    from folith import terminology as _terminology

    # Older extraction prompts allowed sample ranges as section identifiers.
    sections = (state.get("document_profile") or {}).get("sections") or []
    valid = {sec.get("section_id") for sec in sections if isinstance(sec, dict)}
    edited = human_modified_glossary_ids(state)
    for entry in norm:
        scope = entry.get("scope", "")
        if (scope.startswith("section:") and scope[8:] not in valid
                and entry.get("id") not in edited
                and (entry.get("origin") == "auto_frozen"
                     or entry.get("source_status") == "auto")
                and entry.get("occurrences")):
            entry["scope"] = _terminology._assign_scope(entry, sections)
    versions = state.get("glossary_versions") or []
    if versions and isinstance(versions[-1], dict) \
            and _models.entries_equal(versions[-1].get("entries") or [], norm):
        # 相同内容：不创建新版本（决策 A），保持原 frozen 快照
        state["glossary"] = norm
        state["glossary_frozen"] = versions[-1]
        state["stage"] = "GLOSSARY_FROZEN"
        _refresh_source_term_conflicts(state)
        _refresh_duplicate_term_conflicts(state)
        _refresh_ai_term_conflicts(state)
        if state.get("p2_done"):
            _refresh_segment_term_conflicts(state)
            _apply_triage_after_freeze(state)
        return state
    source_hash = ""
    src = _c.job_dir(job_id) / "source.bin"
    if src.is_file():
        source_hash = hashlib.sha256(src.read_bytes()).hexdigest()
    version = len(versions) + 1
    frozen = {
        "version": version,
        "source_hash": source_hash,
        "entries": norm,
        "frozen_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "glossary_hash": _models.glossary_hash(norm),
        "frozen_by": frozen_by,
    }
    state["glossary"] = norm
    state["glossary_frozen"] = frozen
    versions.append(frozen)
    state["glossary_versions"] = versions
    state["stage"] = "GLOSSARY_FROZEN"
    if state.get("delivery_status") not in ("approved", "final"):
        state["delivery_status"] = "draft"
    # 术语决策变化 -> 立即失效受影响段落
    state, stale = _apply_glossary_staleness(state, job_id)
    if was_final and not stale:
        _c._invalidate_final_delivery_state(state)
    _refresh_source_term_conflicts(state)
    _refresh_duplicate_term_conflicts(state)
    _refresh_ai_term_conflicts(state)
    if state.get('p2_done'):
        _refresh_segment_term_conflicts(state)
        _apply_triage_after_freeze(state)
    return state


def _apply_triage_after_freeze(state):
    """A frozen ``preserve`` entry is evidence, so re-read the open findings."""
    from folith import finding_triage
    finding_triage.apply_deterministic(state)


def refresh_entity_consistency(state, *, actor="system"):
    """Public re-sync used by edit/undo hooks after a segment changes."""
    _refresh_entity_consistency(state, actor=actor)


@_serialized_job_mutation
def unfreeze_glossary(job_id):
    """返回修改：解除冻结（翻译开始前），回到 TERMS_PREPARED；旧冻结版本保留。"""
    state = _c.load_job_state(job_id)
    if state is None:
        return None
    if state.get("p2_done"):
        # 翻译已开始：不允许解除冻结，只能生成新版本（见 freeze_glossary）
        return state
    state["glossary_frozen"] = None
    state["stage"] = "TERMS_PREPARED"
    if state.get("delivery_status") not in ("approved", "final"):
        state["delivery_status"] = "draft"
    _c.save_job_state(job_id, state)
    return state


AUTO_FREEZE_MIN_OCCURRENCES = 3
_USER_EVIDENCE_TYPES = frozenset({"user", "local_termbase", "project_override"})


def _locked_entity_name_keys(state):
    """Normalized source/alias keys already decided by a human-locked entity."""
    keys = set()
    for record in _entity_registry.EntityRegistry(
            (state or {}).get("entity_registry") or []).records:
        if str(record.get("status") or "") != "locked":
            continue
        if not str(record.get("preferred_target") or "").strip():
            continue
        for value in [record.get("source_form"), *(record.get("aliases") or [])]:
            key = _entity_registry._name_key(value)
            if key:
                keys.add(key)
    return keys


def _matches_locked_entity(entry, locked_keys):
    """True when the entry's source/aliases collide with a human-locked entity."""
    if not locked_keys or not isinstance(entry, dict):
        return False
    forms = [entry.get("source"), *(entry.get("source_aliases") or [])]
    for form in forms:
        if not str(form or "").strip():
            continue
        if _entity_registry._name_key(form) in locked_keys:
            return True
    return False


def _has_user_evidence(entry):
    return any(
        isinstance(ev, dict) and ev.get("evidence_type") in _USER_EVIDENCE_TYPES
        for ev in (entry.get("evidence") or [])
    )


def _is_generated_entry(entry, *, from_auto=False, human_modified_ids=None):
    """Only model/auto-sourced terms may be filtered by a locked entity.

    Human-keyed entries (legacy ``locked`` entries or entries carrying
    ``user`` / ``local_termbase`` / ``project_override`` evidence) are kept
    even when they collide; they are merely hidden from the current batch.
    """
    if human_modified_ids and str(entry.get("id") or "") in human_modified_ids:
        return False
    if from_auto:
        return True
    if str(entry.get("origin") or "") == "auto_frozen":
        return True
    if str(entry.get("status") or "") == "locked":
        return False
    return not _has_user_evidence(entry)


def _conflicts_with_locked_entity(entry, locked_keys, *, from_auto=False,
                                  human_modified_ids=None):
    """True only for a generated/auto term competing with a locked entity."""
    return bool(locked_keys and _matches_locked_entity(entry, locked_keys)
                and _is_generated_entry(entry, from_auto=from_auto,
                                        human_modified_ids=human_modified_ids))


def auto_freeze_core_glossary(
    job_id,
    state,
    working,
    paras,
    *,
    strict_terminology_governance=False,
    min_occurrences=AUTO_FREEZE_MIN_OCCURRENCES,
    preserved_entries=(),
):
    """非严格术语治理模式下，将高频自动抽取的核心术语预冻结为 locked。

    触发条件全部满足才执行（保守防回归）：
    1. 非严格术语治理模式（``not strict_terminology_governance``）；
    2. 任务尚未冻结、未绕过冻结、未完成翻译且尚无已译段落（防老任务重开被虚假冻结）；
    3. 当前工作术语表中不存在人工/用户锁定词条（已有用户锁定词条时保持 ``glossary_frozen`` 原样）；
    4. 存在满足门槛的 ``provisional`` 自动翻译术语：单一明确译名（无 ``/`` 歧义、不与原文同形、
       非同源歧义）、具备专名证据（CJK、含大写字母或多词短语，排除小写普通名词）、
       正文中没有小写/非原样大小写的同名用法（专名与普通词同形时留给人工）、
       译名不带书名号（作品名级术语不自动冻结），
       且按词形变体在 ``paras`` 中命中段数 ``>= min_occurrences``（默认 3）。
       例外：#863 识别为本书书名/副标题的多词核心概念，即使带书名号译名或缺少
       专名大小写证据也可自动预冻结（它属于本书自身概念，不是引用作品名）；
       单字/单词的小写普通名词护栏与正文普通小写同形护栏仍生效。
    """
    from folith import terminology as _terminology

    raw_entries = normalize_glossary(working or [])
    locked_entity_keys = _locked_entity_name_keys(state)
    human_modified_ids = human_modified_glossary_ids(state)
    protected_ids = human_modified_ids | legacy_modified_glossary_ids(
        state, raw_entries)
    entries = []
    persisted_entries = []
    if locked_entity_keys:
        for entry in raw_entries:
            if _matches_locked_entity(entry, locked_entity_keys):
                if _is_generated_entry(
                        entry, human_modified_ids=protected_ids):
                    continue
                # Human conflict: keep the audit row in state, hide it from
                # this batch's prompt/QA selection.
                persisted_entries.append(entry)
            else:
                entries.append(entry)
                persisted_entries.append(entry)
    else:
        entries = list(raw_entries)
        persisted_entries = list(raw_entries)
    for extra in normalize_glossary(preserved_entries or []):
        persisted_entries.append(extra)
    if isinstance(state, dict):
        state["glossary"] = normalize_glossary(persisted_entries)
    if strict_terminology_governance or not entries or not paras:
        return entries
    if state.get("glossary_frozen") or state.get("p2_done") or state.get("quality_bypass"):
        return entries
    if any(str((p or {}).get("target") or "").strip() for p in state.get("pairs") or []):
        return entries
    if any(e.get("status") == "locked" and e.get("origin") != "auto_frozen"
           for e in entries):
        return entries

    targets_by_source = {}
    for e in entries:
        if e.get("status") == "rejected" or e.get("behavior") != "translate":
            continue
        pref = str(e.get("preferred") or e.get("target") or "").strip()
        if pref:
            targets_by_source.setdefault(e["source"].casefold(), set()).add(pref.casefold())
    ambiguous_sources = {src for src, tgts in targets_by_source.items() if len(tgts) > 1}

    matcher = _terminology.segment_matcher(entries)
    seg_hits = [matcher.matching_terms(str(p or "")) for p in paras]
    threshold = max(1, int(min_occurrences))
    title_keys = set()
    for phrase in _terminology.book_title_phrases(paras):
        for form in _terminology.morphological_source_forms(phrase):
            title_keys.add(form.casefold())
    promoted = False
    for e in entries:
        if e.get("status") != "provisional" or e.get("behavior") != "translate":
            continue
        if any(ev.get("evidence_type") in _USER_EVIDENCE_TYPES
               for ev in e.get("evidence") or []):
            continue
        source = str(e.get("source") or "").strip()
        preferred = str(e.get("preferred") or e.get("target") or "").strip()
        if (e.get("source_status") == "auto"
                and str(e.get("id") or "") not in protected_ids
                and _script_leak.target_off_script(
                    source, preferred, state_target_lang(state))):
            # 译名文字不属于目标语言：不锁定、不注入，留待人工确认。
            e["source_status"] = "unapproved"
            continue
        if not source or not preferred:
            continue
        forms = set(_terminology.matching_source_forms(e))
        is_book_title = any(form.casefold() in title_keys for form in forms)
        words = [word for word in source.split() if word]
        multiword_title = is_book_title and len(words) >= 2
        # 多词且含大写的核心短语（例如书名概念 The Long Now）即使缺少
        # 「非冠词开头」的专名证据，也按概念词处理；单字小写普通名词护栏
        # （city / poetry / the city）不受影响。
        core_phrase = multiword_title or (
            len(words) >= 2 and any(ch.isupper() for ch in source)
            and not _terminology.is_function_word_expression(source))
        work_title = _terminology.is_work_title_entry(e)
        # 作品名级译名（书名号包裹）不自动冻结：刊物名/书名与普通词同形时，
        # 冻结会把作品名译法强加给普通用法（PR #851 返修回归）。本书自身
        # 书名/副标题或高频多词核心概念除外（#863）。
        if work_title and not (is_book_title or core_phrase):
            continue
        if "/" in preferred or "／" in preferred:
            continue
        if source.casefold() == preferred.casefold():
            continue
        if source.casefold() in ambiguous_sources:
            continue
        # 专名证据：小写普通名词（city/poetry 之类）不自动冻结，留给人工确认。
        # 书名/副标题或高频多词核心概念不依赖大小写证据。
        if not _terminology.has_proper_noun_evidence(e) and not core_phrase:
            continue
        occ = [idx for idx, hits in enumerate(seg_hits) if hits & forms]
        if len(occ) < threshold:
            continue
        # 专名与普通词同形：正文出现非原样大小写用法时不自动冻结。
        # 只需检查已命中段（大小写不敏感的命中是必要条件）。多词核心短语
        # 按概念词处理，允许正文大小写变化。
        if _terminology.has_ordinary_case_usage(e, [paras[i] for i in occ]) \
                and not core_phrase:
            continue
        e["status"] = "locked"
        e["preferred"] = preferred
        e["target"] = preferred
        if str(e.get("id") or "") not in human_modified_ids:
            e["origin"] = "auto_frozen"
        e["occurrences"] = sorted(set(e.get("occurrences") or []) | set(occ))
        promoted = True

    if not promoted:
        return entries
    _freeze_glossary_state(job_id, state, persisted_entries, frozen_by="auto")
    return entries


def prepare_working_glossary(job_id, state, user_glossary, *,
                             strict_terminology_governance=False):
    """装配本轮工作术语表，并在非严格模式下按需预冻结高频自动抽取核心术语。"""
    legacy_auto = [
        {"source": k, "target": v, "behavior": "translate", "status": "provisional"}
        for k, v in (state.get("auto_terms") or {}).items()
    ]
    auto_entries = normalize_glossary(state.get("auto_term_entries") or legacy_auto)
    locked_entity_keys = _locked_entity_name_keys(state)
    if locked_entity_keys:
        auto_entries = [
            entry for entry in auto_entries
            if not _conflicts_with_locked_entity(entry, locked_entity_keys,
                                                 from_auto=True)]
    user_entries = normalize_glossary(list(user_glossary or []))
    if not strict_terminology_governance:
        for e in auto_entries:
            if e["status"] == "candidate":
                e["status"] = "provisional"
    working = normalize_glossary(state.get("glossary") or [])
    if locked_entity_keys:
        protected_ids = human_modified_glossary_ids(state) | \
            legacy_modified_glossary_ids(state, working)
        working = [
            entry for entry in working
            if not _conflicts_with_locked_entity(
                entry, locked_entity_keys,
                human_modified_ids=protected_ids)]
    if not working:
        # 项目记忆已在本函数开头注入到 user_glossary/style_rules，这里只做合并。
        working = normalize_glossary(user_entries + auto_entries)
    else:
        # 新上传/新抽取的术语若不在已保存审核表中，追加（不覆盖人工审核结果）
        known = {e["source"].casefold() for e in working}
        for e in user_entries + auto_entries:
            if e["source"].casefold() not in known:
                working.append(e)
    if not strict_terminology_governance:
        for e in working:
            if e["status"] == "candidate":
                e["status"] = "provisional"
    persisted = normalize_glossary(working)
    if locked_entity_keys:
        protected_human = [
            entry for entry in persisted
            if _matches_locked_entity(entry, locked_entity_keys)]
        visible = [
            entry for entry in persisted
            if not _matches_locked_entity(entry, locked_entity_keys)]
    else:
        protected_human = []
        visible = persisted
    # Persist the complete glossary (including conflicting human rows) so no
    # human-authored entry is silently deleted; only the batch-visible list
    # omits the locked-entity conflicts.
    state["glossary"] = persisted
    if not strict_terminology_governance:
        working = auto_freeze_core_glossary(
            job_id, state, visible, state.get("paras") or [],
            strict_terminology_governance=False,
            preserved_entries=protected_human)
    else:
        working = visible
    return working


@_serialized_job_mutation
def save_document_profile(job_id, profile):
    """人工填写/修改文档画像后保存。"""
    state = _c.load_job_state(job_id)
    if state is None:
        return None
    normalized = _models.normalize_document_profile(profile)
    changed = normalized != _models.normalize_document_profile(
        state.get("document_profile"))
    state["document_profile"] = normalized
    state["profile_done"] = True
    if changed and state.get("p2_done"):
        _c._invalidate_translation_reviews(
            state, list(range(len(state.get("pairs") or []))),
            "document profile changed; review context must be refreshed")
        _c._invalidate_final_delivery_state(state)
    _c.save_job_state(job_id, state)
    return state


@_serialized_job_mutation
def set_entity_translation(job_id, source_form, target, *, entity_type="other_proper_noun",
                           locked=True, actor="user", note=""):
    """Persist a human entity choice; it outranks generated continuity hints."""
    state = _c.load_job_state(job_id)
    if state is None:
        return None
    registry = _entity_registry.EntityRegistry(state.get("entity_registry") or [])
    record = (registry.lock if locked else registry.accept)(
        source_form, target, entity_type=entity_type, note=note)
    state["entity_registry"] = registry.to_list()
    state.setdefault("human_actions", []).append({
        "finding_id": f"entity:{record.get('id') or source_form}",
        "action": "entity_locked" if locked else "entity_accepted",
        "note": note or f"人工确认实体译名：{source_form} -> {target}",
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "actor": actor,
    })
    if state.get("p2_done"):
        state["targeted_final_review"] = {
            "status": "not_run", "segment_ids": [],
            "reviewed_segment_ids": [], "failed_segment_ids": [],
        }
    if (state.get("delivery_status") in ("approved", "final")
            or state.get("delivery_approved_by_human")):
        _c._invalidate_final_delivery_state(state)
    _c.save_job_state(job_id, state)
    return state


def entity_consistency_queue(state):
    from folith import consistency
    return _entity_registry.EntityRegistry(
        state.get("entity_registry") or []).consistency_findings(
            state.get("pairs") or [], state.get("concept_decisions"),
            known_forms=consistency.collect_known_forms(state),
            known_source_forms=consistency.collect_known_source_forms({
                "glossary": state.get("glossary"), "document_profile": state.get("document_profile")}),
            document_profile=state.get("document_profile"))


def preview_entity_repair(state, source_form, target, *, usage=None):
    from folith import consistency
    from folith import terminology
    if usage is None and terminology.has_title_marks(target):
        usage = terminology.USAGE_WORK_TITLE
    record = _entity_registry.EntityRegistry(
        state.get("entity_registry") or [])._find(source_form, usage=usage)
    if record is None:
        raise ValueError("找不到该实体")
    known_forms = consistency.collect_known_forms(state)
    return consistency.preview(
        record, state.get("pairs") or [], target, known_forms=known_forms,
        known_source_forms=consistency.collect_known_source_forms(state), usage=usage)


@_serialized_job_mutation
def apply_entity_repair(job_id, source_form, target, preview, *, actor="user",
                        usage=None):
    """Apply only the exact before/after edits the operator reviewed."""
    from folith import consistency
    if _c._job_execution_alive(job_id):
        raise RuntimeError("任务仍在执行，请等待后台处理结束")
    state = _c.load_job_state(job_id)
    if state is None:
        raise ValueError("找不到任务")
    from folith import terminology
    if usage is None and terminology.has_title_marks(target):
        usage = terminology.USAGE_WORK_TITLE
    current = preview_entity_repair(state, source_form, target, usage=usage)
    if current != preview:
        raise ValueError("译文已变化，请重新查看修改预览")
    registry = _entity_registry.EntityRegistry(state.get("entity_registry") or [])
    record = registry._find(source_form, usage=usage)
    reviewed = {row["index"] for row in consistency.current_occurrences(
        record, state.get("pairs") or [], include_exceptions=False,
        full_scan=record.get("status") == "locked", usage=usage)}
    record["accepted_variants"] = []
    registry.lock(source_form, consistency.spelling(target),
                  entity_type=record["entity_type"], usage=usage)
    state["entity_registry"] = registry.to_list()
    indexes = []
    for change in current:
        index = change["index"]
        pair = state["pairs"][index]
        if _c.is_excluded(pair):
            raise ValueError("预览包含已排除的段落，请重新查看预览")
        pair.setdefault("_translation_edit_restore", {
            key: pair.get(key) for key in ("target", "reviewed", "review_status", "target_provenance", "from_tm")})
        pair.update(target=change["after"], human_edited=True, reviewed=False,
                    review_status="not_reviewed", target_provenance="human_edit", from_tm=False)
        for key in ("accepted_target", "human_accepted", "accepted_by_human"):
            pair.pop(key, None)
        indexes.append(index)
    if indexes:
        _c._recount_reviewed_segments(state)
        _c._mark_translation_truth_changed(job_id, state, indexes,
            f"人工统一实体译名：{source_form} → {target}", actor=actor, action="entity_consistency_repair")
    else:
        _c._invalidate_final_delivery_state(state)
    _refresh_entity_consistency(state, actor=actor, unified=source_form,
                                unified_reviewed=reviewed, unified_usage=usage)
    _c._recheck_delivery_invariants_for_segments(
        state, indexes, actor=actor, job_id=job_id)
    _c.save_job_state(job_id, state)
    return state, indexes


@_serialized_job_mutation
def accept_entity_variants(job_id, source_form, *, actor="user"):
    from folith import consistency
    if _c._job_execution_alive(job_id):
        raise RuntimeError("任务仍在执行，请等待后台处理结束")
    state = _c.load_job_state(job_id)
    registry = _entity_registry.EntityRegistry(state.get("entity_registry") or [])
    record = registry._find(source_form)
    if record is None:
        raise ValueError("找不到该实体")
    record["accepted_variants"] = sorted({
        value for row in consistency.current_occurrences(record, state.get("pairs") or [])
        for value in row["variants"]})
    record["status"] = "human_accepted"
    record["segment_exceptions"] = []
    state["entity_registry"] = registry.to_list()
    state.setdefault("human_actions", []).append({
        "action": "entity_variants_accepted", "finding_id": f"entity:{record['id']}",
        "note": f"确认语境允许这些译名：{record['accepted_variants']}",
        "timestamp": _finalization.now_iso(), "actor": actor})
    _refresh_entity_consistency(state, actor=actor)
    _c._recheck_delivery_invariants_for_segments(
        state, [], actor=actor, job_id=job_id)
    _c.save_job_state(job_id, state)
    return state


def _refresh_entity_consistency(state, *, actor="system", unified=None,
                                unified_reviewed=None, unified_skipped=(), findings=None,
                                unified_usage=None):
    if unified:
        from folith import consistency
        registry = _entity_registry.EntityRegistry(state.get("entity_registry") or [])
        record = registry._find(unified, usage=unified_usage)
        if record is not None:
            _entity_exceptions.record_residual_exceptions(
                record, state.get("pairs") or [],
                reviewed_indexes=unified_reviewed, skip_indexes=unified_skipped,
                known_forms=consistency.collect_known_forms(state))
            state["entity_registry"] = registry.to_list()
    live_by_source = {}
    for item in (findings if findings is not None else entity_consistency_queue(state)):
        live_by_source.setdefault(str(item.get("source") or ""), []).append(item)
    for finding in state.get("findings") or []:
        if finding.get("type") != "entity_conflict":
            continue
        candidates = live_by_source.get(str(finding.get("source") or ""), [])
        preferred = finding.get("preferred_target")
        matches = [item for item in candidates
                   if preferred and item.get("preferred_target") == preferred]
        if not matches and (preferred is None or len(candidates) == 1):
            matches = candidates[:1]
        current = matches[0] if matches else None
        if current is None:
            if not finding.get("resolved"):
                finding["resolved"] = True
                finding["resolution"] = {"action": "entity_consistency_rechecked",
                    "note": "当前译文已统一或语境变体已人工确认", "actor": actor,
                    "timestamp": _finalization.now_iso()}
            continue
        if finding.get("resolved"):
            # A restored edit or a new bare variant can reopen a closed card.
            finding.pop("resolved", None)
            finding.pop("resolution", None)
        # A card that stays open must describe the current queue, never the
        # decision-time snapshot (#522), including a decision that skipped a
        # read-only segment.
        for key in ("preferred_target", "observed_targets", "occurrences",
                    "segment_indexes", "segment_index", "segment_id", "reason",
                    "detector", "inherited_preferred", "concept_card_id"):
            if key in current:
                finding[key] = current[key]
            else:
                finding.pop(key, None)
    # A concept decision or an accepted variant may settle what is still open.
    from folith import finding_triage
    finding_triage.apply_deterministic(state)


def write_profile_artifacts(job_id, document_profile, style_profile):
    """把 Step 01 的画像产物落盘为版本化 artifact：
    document_profile.json / style_profile.json（含 style_profile_id 哈希）。
    返回写入的 style_profile_id，失败返回 None。
    """
    try:
        from folith.style_profile import style_profile_id
        job_root = _c.job_dir(job_id)
        job_root.mkdir(parents=True, exist_ok=True)
        (job_root / "document_profile.json").write_text(
            json.dumps(_models.normalize_document_profile(document_profile),
                       ensure_ascii=False, indent=2), encoding="utf-8")
        profile_id = style_profile_id(style_profile or {})
        artifact = dict(style_profile or {})
        artifact["style_profile_id"] = profile_id
        (job_root / "style_profile.json").write_text(
            json.dumps(artifact, ensure_ascii=False, indent=2), encoding="utf-8")
        return profile_id
    except Exception:  # noqa: BLE001 - artifact 落盘失败不影响主流程
        return None


@_serialized_job_mutation
def bypass_freeze(job_id, frozen_by="user"):
    """快速模式跳过人工冻结：允许以 provisional 术语直接翻译（记录审计标记）。"""
    state = _c.load_job_state(job_id)
    if state is None:
        return None
    state["quality_bypass"] = True
    state.setdefault("human_actions", []).append({
        "action": "bypass_freeze",
        "note": "快速模式：跳过人工术语冻结，以 provisional 术语直接翻译",
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "actor": frozen_by,
    })
    _c.save_job_state(job_id, state)
    return state


def preview_terminology_replacement(state, entry_id, old_translation, indexes=None):
    """Build exact, reviewable replacements only in segments matching the term.

    The operator supplies the existing spelling: absence of a preferred term is
    not enough evidence to guess what text should be replaced.  Matching and
    replacement reuse the #866/#794 guards: a same-source title/concept pair
    keeps each sense separate, longer known forms and metalinguistic evidence
    are not rewritten.
    """
    from folith import consistency_repair as _repair
    from folith import terminology
    old = str(old_translation or '').strip()
    if not old:
        raise ValueError('请输入需要替换的原有译名')
    entries = normalize_glossary(state.get('glossary') or [])
    entry = next((e for e in entries
                  if str(e.get('id') or '') == str(entry_id)), None)
    if entry is None or entry.get('status') == 'rejected':
        raise ValueError('找不到可用的术语')
    source = str(entry.get('source') or '').strip()
    preferred = str(entry.get('preferred') or entry.get('target') or '').strip()
    if not source or not preferred or old == preferred:
        raise ValueError('源术语和首选译名必须有效，且替换前后不能相同')
    selected = None if indexes is None else {int(i) for i in indexes}
    usage = _repair._entry_usage(entry, entries)
    matcher = terminology.compiled_glossary(entries)
    known_forms = _repair.consistency.collect_known_forms(state)
    changes = []
    for index, pair in enumerate(state.get('pairs') or []):
        if selected is not None and index not in selected:
            continue
        before = str(pair.get('target') or '')
        source_text = str(pair.get('source') or '')
        if (_c.is_excluded(pair)
                or not _repair._source_hit(entry, source_text, usage, matcher)
                or not terminology.term_spans(old, before)):
            continue
        if _repair._protected_segment(state, index, source_text, before)                 == _repair._PROTECT_METALINGUISTIC:
            continue
        after, matched = _repair._rewrite_target(
            before, [old], preferred, usage=usage, known_forms=known_forms)
        if not matched or after == before:
            continue
        changes.append({'index': index, 'uid': _c.segment_uid(pair),
                        'source': source_text, 'before': before,
                        'after': after})
    return {'entry_id': str(entry_id), 'source': source, 'old': old,
            'preferred': preferred, 'changes': changes}


def _terminology_edit_guard(job_id, state, changes, expected_key):
    if _c._job_execution_alive(job_id):
        raise RuntimeError('任务仍在执行，请等待后台处理结束')
    drafts = _c.load_translation_drafts(job_id)
    pairs = state.get('pairs') or []
    for change in changes:
        index = change['index']
        if not 0 <= index < len(pairs):
            raise ValueError('段落已变化，请重新预览')
        pair = pairs[index]
        uid = _c.segment_uid(pair)
        if (_c.is_excluded(pair) or str(pair.get('source') or '') != change['source']
                or str(pair.get('target') or '') != change[expected_key]
                or (change.get('uid') and change['uid'] != uid)):
            raise ValueError('段落或译文已变化，请重新预览')
        if (uid or str(index)) in drafts:
            raise ValueError('相关段落存在未保存草稿，请先保存或放弃草稿')


def _apply_terminology_changes(job_id, state, changes, key, *, actor, action):
    indexes = []
    for change in changes:
        index = change['index']
        pair = state['pairs'][index]
        if not pair.get('human_edited'):
            pair['_translation_edit_restore'] = {
                'target': pair.get('target') or '', 'reviewed': bool(pair.get('reviewed')),
                'review_status': pair.get('review_status', 'not_reviewed'),
                'target_provenance': pair.get('target_provenance', 'generated'),
                'from_tm': bool(pair.get('from_tm'))}
        pair.update(target=change[key], human_edited=True, reviewed=False,
                    review_status='not_reviewed', target_provenance='human_edit', from_tm=False)
        for field in ('accepted_target', 'human_accepted', 'accepted_by_human'):
            pair.pop(field, None)
        indexes.append(index)
    _c._recount_reviewed_segments(state)
    _c._mark_translation_truth_changed(job_id, state, indexes, '人工修改术语译名',
                                       actor=actor, action=action, preserve_tm=True)
    # Legacy reviewed segments may have no review event; their memory still
    # must not be reused after changing the current translation.
    tm = _c.load_tm(tm_project_id(state))
    changed_tm = False
    for index in indexes:
        changed_tm |= _c.tm_withdraw(tm, state['pairs'][index].get('source'),
                                     state_target_lang(state), reason='术语译文已修改，需要重新审校')
    if changed_tm:
        _c.save_tm(tm, tm_project_id(state))
    _c._recheck_delivery_invariants_for_segments(
        state, indexes, actor=actor, job_id=job_id)
    _refresh_segment_term_conflicts(state, indexes=indexes)


@_serialized_job_mutation
def apply_terminology_replacement(job_id, preview, *, actor='user'):
    """Atomically apply exactly the previewed changes and keep an undo record."""
    state = _c.load_job_state(job_id)
    if state is None:
        raise ValueError('找不到任务')
    changes = preview.get('changes') or []
    if not changes:
        raise ValueError('没有可应用的段落')
    current = preview_terminology_replacement(state, preview.get('entry_id'),
                                              preview.get('old'),
                                              [c['index'] for c in changes])
    if current != preview:
        raise ValueError('术语或译文已变化，请重新预览')
    _terminology_edit_guard(job_id, state, changes, 'before')
    _c.assign_missing_segment_uids(state, job_id=job_id)
    changes = [{**c, 'uid': _c.segment_uid(state['pairs'][c['index']])} for c in changes]
    _apply_terminology_changes(job_id, state, changes, 'after', actor=actor,
                               action='terminology_replacement')
    history = state.setdefault('terminology_replacement_history', [])
    history.append({'entry_id': preview['entry_id'], 'source': preview['source'],
                    'old': preview['old'], 'preferred': preview['preferred'],
                    'changes': changes, 'at': _finalization.now_iso(), 'actor': actor,
                    'undone': False})
    del history[:-20]
    _c.save_job_state(job_id, state)
    return len(changes)


@_serialized_job_mutation
def undo_terminology_replacement(job_id, *, actor='user'):
    """Undo the latest batch only if none of its translations changed later."""
    state = _c.load_job_state(job_id)
    if state is None:
        raise ValueError('找不到任务')
    history = state.get('terminology_replacement_history') or []
    record = next((item for item in reversed(history) if not item.get('undone')), None)
    if record is None:
        raise ValueError('没有可撤销的术语替换')
    changes = record.get('changes') or []
    _terminology_edit_guard(job_id, state, changes, 'after')
    _apply_terminology_changes(job_id, state, changes, 'before', actor=actor,
                               action='terminology_replacement_undo')
    record['undone'] = True
    record['undone_at'] = _finalization.now_iso()
    record['undone_by'] = actor
    _c.save_job_state(job_id, state)
    return len(changes)


@_serialized_job_mutation
def merge_glossary_entries(job_id, keep_id, remove_id, expected, *, actor='user'):
    """Merge two explicitly confirmed entries, retaining forms and full audit evidence."""
    state = _c.load_job_state(job_id)
    if state is None:
        raise ValueError('找不到任务')
    entries = normalize_glossary(state.get('glossary') or [])
    keep = next((e for e in entries if e['id'] == keep_id), None)
    remove = next((e for e in entries if e['id'] == remove_id), None)
    if keep is None or remove is None or keep is remove:
        raise ValueError('术语已变化，请重新检查重复候选')
    fields = ('id', 'source', 'source_aliases', 'preferred', 'status', 'domain', 'scope', 'behavior', 'forbidden')
    def projection(e):
        return {key: (e.get(key) or [] if key == 'source_aliases' else e.get(key)) for key in fields}
    if expected != [projection(keep), projection(remove)]:
        raise ValueError('术语已变化，请重新检查重复候选')
    if keep['behavior'] != 'translate' or remove['behavior'] != 'translate':
        raise ValueError('保留原文的术语不能与翻译术语合并')
    if (keep.get('scope') or '') != (remove.get('scope') or ''):
        raise ValueError('术语范围不同，请先统一范围再合并')
    if sorted(keep.get('forbidden') or []) != sorted(remove.get('forbidden') or []):
        raise ValueError('禁用译名规则不同，请先统一规则再合并')
    if keep['status'] == 'rejected' or remove['status'] == 'rejected':
        raise ValueError('已拒绝的术语不能合并')
    originals = [dict(keep), dict(remove)]
    aliases = [*(keep.get('source_aliases') or []), remove['source'],
               *(remove.get('source_aliases') or [])]
    keep['source_aliases'] = list(dict.fromkeys(form for form in aliases if form != keep['source']))
    keep['occurrences'] = sorted(set(keep.get('occurrences') or []) | set(remove.get('occurrences') or []))
    # Evidence from both records remains accessible on the canonical entry.
    keep['evidence'] = list(keep.get('evidence') or []) + list(remove.get('evidence') or [])
    entries = [e for e in entries if e is not remove]
    state['glossary'] = entries
    state['glossary_draft'] = entries
    state.setdefault('human_actions', []).append({
        **_glossary_mutation_note('glossary_entries_merged',
                                  {'finding_id': f'glossary:{keep_id}',
                                   'note': f'人工合并术语：{remove["source"]} → {keep["source"]}'}, actor),
        'merged_originals': originals,
    })
    if state.get('p2_done') or state.get('glossary_frozen'):
        state = _freeze_glossary_state(job_id, state, entries, frozen_by=actor)
    else:
        _refresh_source_term_conflicts(state)
        _refresh_duplicate_term_conflicts(state)
    _c.save_job_state(job_id, state)
    return state


def _refresh_source_term_conflicts(state, *, reopen=False):
    """Reconcile exact-source conflicts into the authoritative finding list."""
    from folith.terminology import entry_matches
    groups = {}
    for entry in normalize_glossary(state.get('glossary') or []):
        if entry['status'] == 'rejected' or entry['behavior'] != 'translate':
            continue
        target = str(entry.get('preferred') or entry.get('target') or '').strip()
        if not target:
            continue
        scope = str(entry.get('scope') or '')
        key = (entry['source'].casefold(), 'document' if _models.is_book_wide_scope(scope) else scope)
        groups.setdefault(key, []).append(entry)
    detected = {}
    for entries in groups.values():
        if len({e['preferred'].casefold() for e in entries}) < 2:
            continue
        ids = sorted({str(e['id']) for e in entries})
        identity = json.dumps(sorted((e['id'], e['preferred']) for e in entries), ensure_ascii=False)
        fid = 'term-source-conflict:' + identity
        forms = ' / '.join(dict.fromkeys(e['preferred'] for e in entries))
        source = entries[0]['source']
        first_segment = next((i for i, pair in enumerate(state.get('pairs') or [])
                              if not _c.is_excluded(pair) and entry_matches(entries[0], str(pair.get('source') or ''))), None)
        detected[fid] = {
            'finding_id': fid, 'type': 'glossary_source_conflict',
            'category': 'terminology_consistency', 'severity': 'actionable',
            'entry_id': ids[0], 'entry_ids': ids, 'source_span': source,
            'preferred_target': forms,
            'segment_index': first_segment,
            'summary': f'术语「{source}」存在多个首选译名',
            'explanation': f'同一范围的术语条目分别指定了：{forms}。',
            'recommendation': '核对语境后修改或合并条目，再重新验证。',
            'reason': f'术语「{source}」存在多个首选译名：{forms}',
            'detector': 'Terminology QA', 'diagnostic_version': 1,
        }
    findings = state.setdefault('findings', [])
    existing = {f.get('finding_id'): f for f in findings
                if isinstance(f, dict) and f.get('type') == 'glossary_source_conflict'}
    changed = False
    for fid, old in existing.items():
        if fid not in detected and not old.get('resolved'):
            old['resolved'] = True
            old['resolution'] = {'action': 'terminology_revalidated', 'actor': 'system',
                                 'note': '当前术语表不再存在该冲突', 'timestamp': _finalization.now_iso()}
            changed = True
    for fid, finding in detected.items():
        old = existing.get(fid)
        if old is None:
            findings.append(finding)
            changed = True
        else:
            if old.get('segment_index') != finding['segment_index']:
                old['segment_index'] = finding['segment_index']
                changed = True
            if reopen and old.get('resolved'):
                # Keep the prior decision in human_actions; the current conflicting
                # entries still require attention after an explicit recheck.
                old.pop('resolved', None)
                old.pop('resolution', None)
                changed = True
    if changed:
        from folith import delivery
        if detected and (state.get('delivery_approved_by_human') or state.get('delivery_status') in ('approved', 'final')):
            _c._invalidate_final_delivery_state(state)
        state['delivery_status'] = delivery.compute_delivery_status(state)
    return changed


@_serialized_job_mutation
def revalidate_terminology_conflicts(job_id, *, actor='user'):
    if _c._job_execution_alive(job_id):
        raise RuntimeError('任务仍在执行，请等待后台处理结束')
    state = _c.load_job_state(job_id)
    if state is None:
        raise ValueError('找不到任务')
    _refresh_source_term_conflicts(state, reopen=True)
    _refresh_duplicate_term_conflicts(state, reopen=True)
    _refresh_ai_term_conflicts(state, reopen=True)
    _refresh_segment_term_conflicts(state, reopen=True)
    _c.save_job_state(job_id, state)
    return state


def _refresh_segment_term_conflicts(state, *, reopen=False, indexes=None):
    """Reconcile locked-term QA against current, nonempty translations."""
    from folith import delivery, terminology
    from folith.dynamic_context import section_for_segment
    entries = normalize_glossary(state.get('glossary') or [])
    matcher = terminology.compiled_glossary(entries)
    profile = state.get('document_profile') or {}
    findings = state.setdefault('findings', [])
    detected = {}
    selected = None if indexes is None else set(indexes)
    pairs = list(state.get('pairs') or [])
    safe_sources = [
        "" if _c.is_excluded(pair) else str(pair.get('source') or '')
        for pair in pairs
    ]
    full_hits = None
    selected_hit_by_index = {}
    if selected is None:
        full_hits = terminology.source_hit_entry_indexes(
            entries, safe_sources, matcher, coverage_entries=entries)
    else:
        selected_indexes = [
            index for index, pair in enumerate(pairs)
            if index in selected
            and not _c.is_excluded(pair)
            and str(pair.get('target') or '').strip()
        ]
        if selected_indexes:
            selected_hits = terminology.source_hit_entry_indexes(
                entries, [safe_sources[index] for index in selected_indexes],
                matcher, coverage_entries=entries)
            selected_hit_by_index = dict(zip(selected_indexes, selected_hits))
    for index, pair in enumerate(pairs):
        if selected is not None and index not in selected:
            continue
        target = str(pair.get('target') or '')
        if _c.is_excluded(pair) or not target.strip():
            continue
        hit_indices = (full_hits[index] if full_hits is not None
                       else selected_hit_by_index[index])
        section = section_for_segment(profile, index)
        for item in terminology.check_glossary_compliance(
                str(pair.get('source') or ''), target, entries, segment_id=index,
                section_profile={'section_id': section} if section else None,
                document_profile=profile,
                entries=entries, matcher=matcher,
                target_lang=state_target_lang(state),
                concept_decisions=state.get("concept_decisions"),
                _source_hit_indices=hit_indices):
            item['segment_index'] = index
            detected[delivery.finding_id(item)] = item
    # #863：同一源术语多种译法也要在人工修订/重验后同步（不只在翻译阶段扫描）。
    safe_pairs = [
        {"source": "", "target": ""} if _c.is_excluded(pair)
        else {"source": str(pair.get('source') or ''),
              "target": str(pair.get('target') or '')}
        for pair in pairs
    ]
    conflict_entries = entries
    if selected is not None:
        selected_sources = [
            str(pairs[index].get('source') or '') for index in selected
            if 0 <= index < len(pairs)]
        if selected_sources:
            selection_hits = terminology.source_hit_entry_indexes(
                entries, selected_sources, matcher, coverage_entries=None)
            conflict_entries = [
                entry for entry_index, entry in enumerate(entries)
                if any(entry_index in hits for hits in selection_hits)]
        else:
            conflict_entries = []
    conflict_ids = {entry['id'] for entry in conflict_entries}
    sections = profile.get('sections') or []
    if full_hits is not None:
        detect_hits = full_hits
    elif conflict_entries:
        detect_hits = terminology.source_hit_entry_indexes(
            conflict_entries, safe_sources,
            terminology.compiled_glossary(conflict_entries),
            coverage_entries=conflict_entries)
    else:
        detect_hits = [frozenset() for _ in pairs]
    for item in terminology.detect_glossary_conflicts(
            safe_pairs, conflict_entries, sections=sections or None,
            concept_decisions=state.get("concept_decisions"),
            _source_hits=detect_hits):
        index = item.get('segment_id')
        item['segment_index'] = index
        detected[delivery.finding_id(item)] = item
    existing = {}
    existing_conflicts = {}
    for item in findings:
        if (isinstance(item, dict) and item.get('type') == 'glossary'
                and item.get('detector') == 'Terminology QA'
                and not item.get('review_event_id') and not item.get('input_fingerprint')):
            if item.get('conflict'):
                if selected is None or item.get('entry_id') in conflict_ids:
                    existing_conflicts[delivery.finding_id(item)] = item
            elif (selected is None
                  or item.get('segment_index', item.get('segment_id')) in selected):
                existing[delivery.finding_id(item)] = item
    changed = False
    for fid, old in {**existing, **existing_conflicts}.items():
        if fid not in detected and not old.get('resolved'):
            old['resolved'] = True
            old['resolution'] = {'action': 'terminology_revalidated', 'actor': 'system',
                                 'note': '当前译文不再触发该术语规则', 'timestamp': _finalization.now_iso()}
            changed = True
    for fid, item in detected.items():
        old = existing.get(fid) or existing_conflicts.get(fid)
        if old is None:
            findings.append(item)
            changed = True
        elif reopen and old.get('resolved'):
            old.pop('resolved', None)
            old.pop('resolution', None)
            changed = True
    if changed:
        if detected and (state.get('delivery_approved_by_human') or state.get('delivery_status') in ('approved', 'final')):
            _c._invalidate_final_delivery_state(state)
        state['delivery_status'] = delivery.compute_delivery_status(state)
    return changed


def _refresh_ai_term_conflicts(state, *, reopen=False):
    """Reconcile explicit AI extraction suggestions against locked terms."""
    from folith import delivery, terminology
    locked = [e for e in normalize_glossary(state.get('glossary') or [])
              if e['status'] == 'locked' and e['behavior'] == 'translate']
    proposals = normalize_glossary(state.get('auto_term_entries') or [])
    detected = {}
    for entry in locked:
        forms = {form.casefold() for form in terminology.source_forms(entry)}
        preferred = str(entry.get('preferred') or entry.get('target') or '')
        for proposal in proposals:
            source = str(proposal.get('source') or '')
            proposed = str(proposal.get('proposed_target') or proposal.get('target') or '').strip()
            if source.casefold() not in forms or not proposed or proposed.casefold() == preferred.casefold():
                continue
            identity = json.dumps([entry['id'], source, proposed, preferred], ensure_ascii=False)
            fid = 'term-ai-conflict:' + identity
            segment = next((i for i, pair in enumerate(state.get('pairs') or [])
                            if not _c.is_excluded(pair) and terminology.term_matches(source, str(pair.get('source') or ''))), None)
            detected[fid] = {
                'finding_id': fid, 'type': 'glossary_ai_conflict', 'severity': 'actionable',
                'category': 'terminology_consistency', 'entry_id': entry['id'],
                'segment_index': segment, 'source_span': source, 'target_span': proposed,
                'preferred_target': preferred,
                'summary': f'AI 候选译名与锁定术语「{entry["source"]}」不一致',
                'explanation': f'AI 抽取候选为「{proposed}」，当前锁定首选译名为「{preferred}」。',
                'recommendation': '保留已确认译名或核对证据后修改术语；不会自动覆盖。',
                'reason': f'AI 候选「{proposed}」与锁定译名「{preferred}」不一致',
                'detector': 'Terminology QA', 'diagnostic_version': 1,
            }
    findings = state.setdefault('findings', [])
    existing = {f.get('finding_id'): f for f in findings
                if isinstance(f, dict) and f.get('type') == 'glossary_ai_conflict'}
    changed = False
    for fid, old in existing.items():
        if fid not in detected and not old.get('resolved'):
            old['resolved'] = True
            old['resolution'] = {'action': 'terminology_revalidated', 'actor': 'system',
                                 'note': '当前 AI 候选与锁定术语不再冲突', 'timestamp': _finalization.now_iso()}
            changed = True
    for fid, item in detected.items():
        old = existing.get(fid)
        if old is None:
            findings.append(item)
            changed = True
        else:
            if old.get('segment_index') != item['segment_index']:
                old['segment_index'] = item['segment_index']
                changed = True
            if reopen and old.get('resolved'):
                old.pop('resolved', None)
                old.pop('resolution', None)
                changed = True
    if changed:
        if detected and (state.get('delivery_approved_by_human') or state.get('delivery_status') in ('approved', 'final')):
            _c._invalidate_final_delivery_state(state)
        state['delivery_status'] = delivery.compute_delivery_status(state)
    return changed


def _first_entry_match_segments(entries, pairs):
    """返回每个条目首次命中的非排除段下标（与 ``entry_matches`` 无 matcher 等价）。"""
    from folith import terminology
    scanner = terminology.segment_matcher(entries)
    owners = {}
    for entry in entries:
        for form in terminology.matching_source_forms(entry):
            owners.setdefault(form, []).append(entry)
    remaining = {id(entry): entry for entry in entries}
    first = {}
    for index, pair in enumerate(pairs):
        if not remaining:
            break
        if _c.is_excluded(pair):
            continue
        source = str(pair.get('source') or '')
        candidates = {
            id(entry) for form in scanner.raw_matching_terms(source)
            for entry in owners.get(form, ()) if id(entry) in remaining}
        for key in candidates:
            entry = remaining[key]
            if terminology.entry_matches(entry, source):
                first[entry['id']] = index
                del remaining[key]
    return first


def _refresh_duplicate_term_conflicts(state, *, reopen=False):
    """Record possible duplicate sources with different decisions as evidence, not proof."""
    from folith import delivery
    from folith.workspace_presentation import terminology_duplicates
    entries = normalize_glossary(state.get('glossary') or [])
    by_id = {e['id']: e for e in entries}
    pending = []
    for candidate in terminology_duplicates(entries):
        left = by_id.get(candidate['left_id'])
        right = by_id.get(candidate['right_id'])
        if not left or not right or left is right or left['behavior'] != 'translate' or right['behavior'] != 'translate':
            continue
        scope = lambda e: 'document' if _models.is_book_wide_scope(e.get('scope')) else e.get('scope')
        if scope(left) != scope(right) or left['source'].casefold() == right['source'].casefold():
            continue
        if not left['preferred'] or not right['preferred'] or left['preferred'].casefold() == right['preferred'].casefold():
            continue
        identity = json.dumps(sorted((e['id'], e['preferred']) for e in (left, right)), ensure_ascii=False)
        fid = 'term-duplicate-conflict:' + identity
        pending.append((candidate, left, right, fid))
    first_match = _first_entry_match_segments(
        list(by_id.values()), state.get('pairs') or []) if pending else {}
    detected = {}
    for candidate, left, right, fid in pending:
        left_segment = first_match.get(left['id'])
        right_segment = first_match.get(right['id'])
        if left_segment is None:
            segment = right_segment
        elif right_segment is None:
            segment = left_segment
        else:
            segment = min(left_segment, right_segment)
        classification = ('规范化后相同' if candidate['kind'] == 'normalized'
                          else '推测相似，仅供人工确认')
        detected[fid] = {
            'finding_id': fid, 'type': 'glossary_duplicate_conflict',
            'severity': 'informational', 'category': 'terminology_consistency',
            'entry_id': left['id'], 'entry_ids': [left['id'], right['id']],
            'segment_index': segment, 'source_span': left['source'],
            'preferred_target': f'{left["preferred"]} / {right["preferred"]}',
            'summary': f'潜在重复术语的译名不同：{left["source"]} / {right["source"]}',
            'explanation': f'源形式{classification}；首选译名分别为「{left["preferred"]}」和「{right["preferred"]}」。相似不代表含义相同。',
            'recommendation': '检查上下文；仅在确认含义相同时合并或统一译名。',
            'reason': f'潜在重复术语「{left["source"]}」和「{right["source"]}」的译名不同',
            'detector': 'Terminology QA', 'diagnostic_version': 1,
        }
    findings = state.setdefault('findings', [])
    existing = {f.get('finding_id'): f for f in findings
                if isinstance(f, dict) and f.get('type') == 'glossary_duplicate_conflict'}
    changed = False
    for fid, old in existing.items():
        if fid not in detected and not old.get('resolved'):
            old['resolved'] = True
            old['resolution'] = {'action': 'terminology_revalidated', 'actor': 'system',
                                 'note': '当前术语表不再出现该候选冲突', 'timestamp': _finalization.now_iso()}
            changed = True
    for fid, item in detected.items():
        old = existing.get(fid)
        if old is None:
            findings.append(item)
            changed = True
        else:
            if old.get('segment_index') != item['segment_index']:
                old['segment_index'] = item['segment_index']
                changed = True
            if reopen and old.get('resolved'):
                old.pop('resolved', None)
                old.pop('resolution', None)
                changed = True
    if changed:
        state['delivery_status'] = delivery.compute_delivery_status(state)
    return changed
