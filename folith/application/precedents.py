"""新任务查找并沿用项目里的翻译判断（#979 C3）。

只读查找按词形对照任务原文，语言方向须与项目一致；不点“沿用”什么都不写、
提示词没有任何变化。沿用是一次人工决定：复制进本任务的 ``concept_decisions``
并记下来源，之后项目里的修改不影响这个任务。按段号写的依据不带过来。
"""
from __future__ import annotations

from collections.abc import Mapping
from contextlib import nullcontext
from datetime import datetime, timezone
import hashlib
import threading

import core
from folith import concept_cards as cc
from folith import models, project_precedents, terminology
from folith import project as project_core
from folith.engine import projects
from folith.engine.locks import job_state_mutation_lock, project_mutation_lock
from folith.engine.segments import is_excluded
from folith.entity_registry import EntityRegistry


class AdoptError(ValueError):
    """一条选中的判断不能沿用；``key`` 指明是哪张卡片，``code`` 供界面写原因。"""

    def __init__(self, message, *, key: str = "", code: str = "",
                 params: dict | None = None) -> None:
        super().__init__(message)
        self.key = str(key or "")
        self.code = str(code or "")
        self.params = dict(params or {})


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


# Per-process cache of extracted source paragraphs keyed by source file signature.
# Language/project switches only re-run matching, never re-extraction.
_SOURCE_TEXT_CACHE: dict[tuple, tuple[str, ...]] = {}
_SOURCE_TEXT_CACHE_LOCK = threading.Lock()
_SOURCE_TEXT_CACHE_LIMIT = 16


def _clear_source_text_cache() -> None:
    with _SOURCE_TEXT_CACHE_LOCK:
        _SOURCE_TEXT_CACHE.clear()


def _source_signature(job_id: str, filename: str):
    try:
        path = core.job_dir(job_id) / "source.bin"
        info = path.stat()
        return (job_id, filename, info.st_size, info.st_mtime_ns, info.st_ino), None
    except OSError:
        pass
    data = core.load_source(job_id)
    if not data:
        return None, None
    return (job_id, filename, len(data), hashlib.sha1(data).digest()), data


def _extract_source_paragraphs(job_id: str, state) -> list[str]:
    filename = str(state.get("filename") or "")
    signature, data = _source_signature(job_id, filename)
    if signature is None:
        return []
    with _SOURCE_TEXT_CACHE_LOCK:
        cached = _SOURCE_TEXT_CACHE.get(signature)
    if cached is not None:
        return list(cached)
    if data is None:
        data = core.load_source(job_id)
    if not data:
        return []
    try:
        result = core.extract_document_paragraphs_with_report(
            filename, data, ocr_mode="off")
        paragraphs = result[0] if isinstance(result, tuple) and result else []
        texts = tuple(str(paragraph or "") for paragraph in (paragraphs or []))
    except Exception:  # noqa: BLE001 - unreadable/scanned source simply lists nothing
        texts = ()
    with _SOURCE_TEXT_CACHE_LOCK:
        if len(_SOURCE_TEXT_CACHE) >= _SOURCE_TEXT_CACHE_LIMIT:
            _SOURCE_TEXT_CACHE.pop(next(iter(_SOURCE_TEXT_CACHE)))
        _SOURCE_TEXT_CACHE[signature] = texts
    return list(texts)


def _task_texts(job_id, state, *, allow_extract=True) -> list[tuple[int, str]]:
    pairs = state.get("pairs") or []
    if pairs:
        return [(i, str(pair.get("source") or ""))
                for i, pair in enumerate(pairs)
                if isinstance(pair, dict) and not is_excluded(pair)]
    source_paras = state.get("source_paras") or []
    if source_paras:
        texts = []
        for i, item in enumerate(source_paras):
            if isinstance(item, Mapping):
                if is_excluded(item):
                    continue
                text = str(item.get("source") or item.get("text") or "")
            else:
                text = str(item or "")
            texts.append((i, text))
        return texts
    if not allow_extract:
        return []
    return [(i, text)
            for i, text in enumerate(_extract_source_paragraphs(job_id, state))]


def _task_has_concept_cards(state) -> bool:
    decisions = cc.normalize_concept_decisions(state.get("concept_decisions"))
    if decisions.get("disabled"):
        return False
    if decisions.get("cards"):
        return True
    if not state.get("entity_registry"):
        return False
    try:
        return bool(cc.build_concept_cards(
            state.get("entity_registry") or [], state.get("pairs") or [],
            state.get("concept_decisions")))
    except Exception:  # noqa: BLE001 - a malformed registry must not break prep
        return False


def _matches(job_id, state, *, target_lang=None, source_lang=None,
             project_id=None, allow_extract=True):
    owner_state = (state if project_id is None
                   else {**state, "project_id": project_id})
    owner = projects.project_for_job(job_id, owner_state)
    eff_source, eff_target = _task_direction(
        state, target_lang=target_lang, source_lang=source_lang)
    if owner is None or not projects._injection_allowed(
            owner, eff_target, eff_source):
        return []
    # 任务还没有术语表时，开跑会注入项目术语，按那一份查冲突。
    terms = projects._task_terms(state) or project_core.injection_for(owner)["glossary"]
    texts = _task_texts(job_id, state, allow_extract=allow_extract)
    decisions = state.get("concept_decisions")
    task_has_cards = _task_has_concept_cards(state)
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
                          "term_conflicts": _locked_elsewhere(entry, terms),
                          "task_has_cards": task_has_cards})
    return found


def _load(job_id):
    state = core.load_job_state(job_id)
    if state is None:
        raise ValueError("找不到任务")
    return state


def matches_for_task(job_id, *, target_lang=None, source_lang=None,
                     project_id=None):
    """``[{key, precedent, segments, term_conflicts}]``；决定过的概念不列。纯读取。"""
    return _matches(job_id, _load(job_id),
                    target_lang=target_lang, source_lang=source_lang,
                    project_id=project_id)


def _term_conflict_message(entry, source, target) -> str:
    if entry.get("keep_variants"):
        return f"术语表已把 {source} 锁定为 {target}，与分译判断冲突，请先改术语。"
    return f"术语表已把 {source} 锁定为 {target}，请先改术语。"


def _record_match(decisions, registry, entry) -> None:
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


def _save_decisions(state, job_id, decisions, registry) -> None:
    state["concept_decisions"] = decisions
    state["entity_registry"] = registry.to_list()
    from folith.engine.glossary_ops import _refresh_entity_consistency
    _refresh_entity_consistency(state, actor="user")
    core._invalidate_final_delivery_state(state)
    core.save_job_state(job_id, state)


def _adopt_candidate(job_id, state, key, *, target_lang=None, source_lang=None,
                     project_id=None):
    """Adoption-time validation without reading or matching task text."""
    owner_state = (state if project_id is None
                   else {**state, "project_id": project_id})
    owner = projects.project_for_job(job_id, owner_state)
    eff_source, eff_target = _task_direction(
        state, target_lang=target_lang, source_lang=source_lang)
    if owner is None or not projects._injection_allowed(
            owner, eff_target, eff_source):
        return None
    entry = next((item for item in owner.get(project_precedents.KEY) or []
                  if precedent_key(item) == key), None)
    if entry is None or entry["source_job_id"] == job_id:
        return None
    if not _same_direction(entry, state,
                           target_lang=target_lang, source_lang=source_lang):
        return None
    if cc.decision_for_keys(state.get("concept_decisions"), entry["member_keys"]):
        return None
    terms = projects._task_terms(state) or project_core.injection_for(owner)["glossary"]
    return entry, _locked_elsewhere(entry, terms)


def _adopt_locked(job_id, state, key, *, target_lang=None, source_lang=None,
                  project_id=None):
    candidate = _adopt_candidate(
        job_id, state, key, target_lang=target_lang, source_lang=source_lang,
        project_id=project_id)
    if candidate is None:
        raise AdoptError("这条判断已经不适用，请重新打开。", key=key, code="missing")
    entry, conflicts = candidate
    if conflicts:
        source, target = conflicts[0]
        raise AdoptError(_term_conflict_message(entry, source, target),
                         key=key, code="term_conflict",
                         params={"source": source, "target": target})
    decisions = cc.normalize_concept_decisions(state.get("concept_decisions"))
    registry = EntityRegistry(state.get("entity_registry") or [])
    _record_match(decisions, registry, entry)
    _save_decisions(state, job_id, decisions, registry)
    return cc.decision_for_keys(decisions, entry["member_keys"])


def adopt(job_id, key, *, target_lang=None, source_lang=None, project_id=None):
    """把一条判断写成本任务的概念决策。

    加锁顺序与全仓一致：项目锁（project_mutation_lock）→ 任务锁（job_state_mutation_lock），
    使读取项目术语/判断与写入任务概念决策在同一事务窗口内完成，避免与并发锁定项目术语竞态。
    """
    for _ in range(2):
        hint = _load(job_id)
        lookup = hint if project_id is None else {**hint, "project_id": project_id}
        owner_id = projects.resolved_project_id(lookup)
        project_lock = (
            nullcontext()
            if not owner_id or project_core.is_system_project_id(owner_id)
            else project_mutation_lock(owner_id)
        )
        with project_lock, job_state_mutation_lock(job_id):
            if core._job_execution_alive(job_id):
                raise AdoptError("任务仍在执行，请等待后台处理结束",
                                 key=key, code="running")
            state = _load(job_id)
            current_owner = projects.resolved_project_id(
                state if project_id is None else {**state, "project_id": project_id})
            if current_owner != owner_id:
                continue
            return _adopt_locked(
                job_id, state, key, target_lang=target_lang,
                source_lang=source_lang, project_id=project_id)
    raise AdoptError("任务所属项目刚发生变化，请重新打开后再沿用。",
                     key=key, code="project_changed")


def adopt_many(job_id, keys, *, target_lang=None, source_lang=None,
               project_id=None):
    """一次锁内沿用全部选中的判断；任何一条不行就一条都不写。

    返回实际写入的 ``[key, ...]``。全部校验（仍适用、无锁定术语冲突、
    同一词形只选一条）都在修改状态之前完成；状态只保存一次。
    """
    wanted = list(dict.fromkeys(str(key) for key in (keys or ()) if str(key)))
    if not wanted:
        return []
    for _ in range(2):
        hint = _load(job_id)
        lookup = hint if project_id is None else {**hint, "project_id": project_id}
        owner_id = projects.resolved_project_id(lookup)
        project_lock = (
            nullcontext()
            if not owner_id or project_core.is_system_project_id(owner_id)
            else project_mutation_lock(owner_id)
        )
        with project_lock, job_state_mutation_lock(job_id):
            if core._job_execution_alive(job_id):
                raise AdoptError("任务仍在执行，请等待后台处理结束",
                                 key=wanted[0], code="running")
            state = _load(job_id)
            current_owner = projects.resolved_project_id(
                state if project_id is None else {**state, "project_id": project_id})
            if current_owner != owner_id:
                continue
            chosen = []
            for key in wanted:
                candidate = _adopt_candidate(
                    job_id, state, key, target_lang=target_lang,
                    source_lang=source_lang, project_id=project_id)
                if candidate is None:
                    raise AdoptError("这条判断已经不适用，请重新打开。",
                                     key=key, code="missing")
                entry, conflicts = candidate
                if conflicts:
                    source, target = conflicts[0]
                    raise AdoptError(
                        _term_conflict_message(entry, source, target),
                        key=key, code="term_conflict",
                        params={"source": source, "target": target})
                chosen.append((key, {"precedent": entry,
                                     "term_conflicts": conflicts}))
            claimed: dict[str, set[str]] = {}
            for key, match in chosen:
                forms = {str(form).casefold()
                         for form in match["precedent"].get("member_keys") or []
                         if str(form).strip()}
                for other_key, other_forms in claimed.items():
                    if forms & other_forms:
                        raise AdoptError(
                            "同一个词只能沿用一条判断，请取消其中一条。",
                            key=key, code="duplicate_word",
                            params={"other_key": other_key})
                claimed[key] = forms
            decisions = cc.normalize_concept_decisions(state.get("concept_decisions"))
            registry = EntityRegistry(state.get("entity_registry") or [])
            for key, match in chosen:
                try:
                    _record_match(decisions, registry, match["precedent"])
                except Exception as exc:  # noqa: BLE001 - 标明是哪张卡片不合法
                    raise AdoptError(str(exc) or "unable to adopt precedent",
                                     key=key, code="invalid") from exc
            try:
                _save_decisions(state, job_id, decisions, registry)
            except Exception as exc:  # noqa: BLE001 - 写盘失败交回界面显示原因
                raise AdoptError(f"沿用判断保存失败：{exc}", key=wanted[0],
                                 code="save_failed",
                                 params={"detail": str(exc)}) from exc
            return wanted
    raise AdoptError("任务所属项目刚发生变化，请重新打开后再沿用。",
                     key=wanted[0], code="project_changed")


_EDITABLE_FIELDS = (
    "preferred_target", "keep_variants", "note",
    "contextual_variants", "rejected_alternatives", "related_terms",
    "scope_note", "evidence_anchors",
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _snapshot(value):
    """把调用方手里的条目快照归一成与项目记录可比较的形式。"""
    if not isinstance(value, Mapping):
        return None
    item = dict(value)
    item.setdefault("status", "confirmed")
    normalized = project_precedents.normalize_precedents([item])
    return normalized[0] if normalized else None


def _find_precedent(entries, expected):
    snapshot = _snapshot(expected)
    if snapshot is None:
        raise ValueError("这条判断的内容不完整，请重新打开。")
    key = precedent_key(snapshot)
    matches = [entry for entry in entries if precedent_key(entry) == key]
    if not matches:
        raise ValueError("这条判断已经不在了，请重新打开。")
    if snapshot not in matches:
        raise ValueError("这条判断已经被别处改动或删除，请重新打开后再试。")
    return matches[0] if len(matches) == 1 else next(
        entry for entry in matches if entry == snapshot)


def _edited_entry(current, changes):
    merged = dict(current)
    for field in _EDITABLE_FIELDS:
        if field in changes:
            merged[field] = changes[field]
    merged["status"] = "confirmed"
    merged[project_precedents.EDITED_FLAG] = True
    merged[project_precedents.EDITED_AT] = _now_iso()
    normalized = project_precedents.normalize_precedents([merged])
    if not normalized:
        raise ValueError("这条判断的内容不完整，没有保存。")
    return normalized[0]


def edit_precedent(project_id, expected, changes):
    """编辑项目里的一条翻译判断。

    ``expected`` 是调用方看到的条目快照，必填；在 ``project_mutation_lock`` 内
    重新读取项目后与当前记录比对，不一致或条目已不存在时拒绝且不写。来源任务
    与书名保留，并记下项目里改过的标记和时间；词形 ``member_keys`` 不可编辑。
    返回保存后的项目记录。
    """
    if not isinstance(changes, Mapping):
        raise TypeError("changes 必须是字段字典")
    with project_mutation_lock(project_id):
        project = projects.require_project(project_id)
        entries = project_precedents.normalize_precedents(
            project.get(project_precedents.KEY))
        current = _find_precedent(entries, expected)
        if "member_keys" in changes:
            candidate = _snapshot({**current,
                                   "member_keys": changes["member_keys"]})
            if candidate is None or candidate["member_keys"] != current["member_keys"]:
                raise ValueError("判断的词形不能编辑。")
        index = entries.index(current)
        entries[index] = _edited_entry(current, changes)
        project[project_precedents.KEY] = entries
        return projects.save_project(project)


def delete_precedent(project_id, expected):
    """删除项目里的一条翻译判断，并留下最小删除记录。

    ``expected`` 是调用方看到的条目快照，必填；在 ``project_mutation_lock`` 内
    重新读取项目后与当前记录比对，不一致或条目已不存在时拒绝且不写。返回保存
    后的项目记录。
    """
    with project_mutation_lock(project_id):
        project = projects.require_project(project_id)
        entries = project_precedents.normalize_precedents(
            project.get(project_precedents.KEY))
        current = _find_precedent(entries, expected)
        remaining = [entry for entry in entries if entry != current]
        record = project_precedents.deletion_record(current, _now_iso())
        deletions = project_precedents.normalize_deletions(
            project.get(project_precedents.DELETIONS_KEY))
        deletions = [
            item for item in deletions
            if any(item[name] != record[name] for name in record if name != "deleted_at")]
        deletions.append(record)
        project[project_precedents.KEY] = remaining
        project[project_precedents.DELETIONS_KEY] = deletions
        return projects.save_project(project)
