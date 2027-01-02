"""One transactional entry point for every translation candidate.

Split out of ``core.py`` following the existing ``folith.engine`` layout: the
public names are re-exported by ``core`` and whatever still lives in ``core`` is
read late-bound through ``_c`` so tests patching ``core.X`` keep working.

What this module owns
---------------------
* committing generated text as a **candidate** (never as the working text),
* adopting a candidate -- the only path that turns a suggestion into
  CURRENT_TRANSLATION, idempotent and re-validated under the task lock,
* discarding a candidate,
* the read projection the workbench and the CLI print.

What it deliberately does not own
---------------------------------
It does not call a model.  Generation happens outside the state lock (a network
call must never hold a task transaction open); this module only re-reads the
authoritative state afterwards and decides whether the late result is still
valid for the segment it was generated for.

Staleness is decided by the pair itself
---------------------------------------
``folith.translation_candidates.baseline_conflict`` compares the baseline the
candidate was generated from with the pair as it is now.  A candidate generated
for a human-edited, human-accepted or reviewed segment is *not* invalidated by
being generated; it is invalidated only when that segment moved underneath it.
"""
from __future__ import annotations

import copy
import re
from collections import Counter
from typing import Any, Dict, List, Mapping, Optional, Sequence

from folith import translation_candidates as _cand
from folith.engine._link import core as _c
from folith.engine.locks import _serialized_job_mutation


def _loaded(job_id: str) -> Dict[str, Any]:
    state = _c.load_job_state(job_id)
    if state is None:
        raise ValueError(f"找不到任务 {job_id}")
    return state


def _resolve_record_index(state: Mapping[str, Any],
                         record: Mapping[str, Any]) -> Optional[int]:
    """Fast UID resolution when the recorded index still points at that UID."""
    pairs = state.get("pairs") or []
    uid = str(record.get("segment_uid") or "")
    index = record.get("segment_index")
    if (isinstance(index, int) and not isinstance(index, bool)
            and 0 <= index < len(pairs)
            and isinstance(pairs[index], Mapping)
            and uid
            and str(pairs[index].get(_cand.SEGMENT_UID_FIELD) or "") == uid):
        return index
    return _cand.resolve_segment_index(state, record)


def _view_with_pair(state: Mapping[str, Any], record: Mapping[str, Any]) -> Dict[str, Any]:
    pairs = state.get("pairs") or []
    index = _resolve_record_index(state, record)
    pair = pairs[index] if isinstance(index, int) and 0 <= index < len(pairs) else None
    return _cand.public_view(record, pair=pair)


# ================= 读取 =================


def _load_state_safe(job_id: str) -> Optional[Dict[str, Any]]:
    """Read-only state for projections; a missing task returns ``None``."""
    try:
        return _c.load_job_state(job_id)
    except Exception:  # noqa: BLE001 - a projection must not raise on I/O
        return None


def candidate_view(job_id: str, segment_uid: str = "",
                   state: Mapping[str, Any] | None = None) -> List[Dict[str, Any]]:
    """Pending candidates, all of them or just one segment's (newest first)."""
    state = state if state is not None else (_load_state_safe(job_id) or {})
    records = _cand.pending_records(state)
    wanted = str(segment_uid or "")
    if wanted:
        records = [record for record in records
                   if str(record.get("segment_uid") or "") == wanted]
    records = list(reversed(records))
    return [_view_with_pair(state, record) for record in records]


def pending_candidate_count(job_id: str, state: Mapping[str, Any] | None = None) -> int:
    state = state if state is not None else (_load_state_safe(job_id) or {})
    return len(_cand.pending_records(state))


# ================= 生成结果落库 =================


def _stage_drafts_in_state(
    state: Dict[str, Any],
    job_id: str,
    drafts: Sequence[Mapping[str, Any]],
    *,
    preserve_uids: Sequence[str] = (),
    preserve_indexes: Sequence[int] = (),
    ensure_uids: bool = True,
    include_views: bool = True,
) -> tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Stage ``drafts`` onto ``state`` in memory without persisting to disk."""
    created: List[Dict[str, Any]] = []
    rejected: List[Dict[str, Any]] = []
    clean_drafts = [draft for draft in drafts or [] if isinstance(draft, Mapping)]
    if not clean_drafts:
        return created, rejected
    from folith import book_bible_guard as _guard
    clean_drafts = _guard.merge_drafts(clean_drafts, state=state)

    # Old tasks gain their stable identities on first candidate write, the same
    # way the first structural edit gives them one.
    if ensure_uids:
        _c.assign_missing_segment_uids(state, job_id=job_id)
    pairs = state.get("pairs") or []
    truth_version = int((state.get("translation_truth") or {}).get("version") or 0)
    records = state.get(_cand.CANDIDATES_KEY)
    if not isinstance(records, list):
        records = []
        state[_cand.CANDIDATES_KEY] = records
    pending_by_uid: dict[str, list[Dict[str, Any]]] = {}
    for existing in records:
        if isinstance(existing, dict) and \
                str(existing.get("status") or "") == _cand.STATUS_PENDING:
            pending_by_uid.setdefault(
                str(existing.get("segment_uid") or ""), []).append(existing)

    for draft in clean_drafts:
        text = str(draft.get("candidate_target") or "")
        if not text.strip():
            rejected.append({"reason": "empty_candidate",
                             "segment_index": draft.get("segment_index")})
            continue
        index = _resolve_draft_index(state, draft)
        if index is None:
            rejected.append({"reason": _cand.CONFLICT_SEGMENT_MISSING,
                             "segment_index": draft.get("segment_index")})
            continue
        pair = pairs[index]
        uid = str(pair.get(_cand.SEGMENT_UID_FIELD) or "")
        if not uid:
            rejected.append({"reason": _cand.CONFLICT_UID_MISMATCH,
                             "segment_index": index})
            continue
        baseline = draft.get("baseline")
        if not isinstance(baseline, Mapping):
            baseline = _cand.pair_signature(pair)
        record = _cand.make_record(
            candidate_id=_cand.next_candidate_id(state, job_id),
            segment_uid=uid,
            segment_index=index,
            pair=pair,
            baseline=baseline,
            candidate_target=text,
            origin=str(draft.get("origin") or _cand.ORIGIN_TARGETED),
            provider=str(draft.get("provider") or ""),
            model=str(draft.get("model") or ""),
            instruction=str(draft.get("instruction") or ""),
            author=str(draft.get("author") or ""),
            candidate_source=str(draft.get("candidate_source") or ""),
            rationale=str(draft.get("rationale") or ""),
            base_hash=str(draft.get("base_hash") or ""),
            change_hash=str(draft.get("change_hash") or ""),
            usage=draft.get("usage"),
            finding_ids=draft.get("finding_ids") or (),
            truth_version=draft.get("truth_version", truth_version),
            checks=draft.get("checks"),
        )
        for style_key in ("inline_styles", "whole_paragraph_styles", "inline_styles_fallback"):
            if style_key in draft:
                record[style_key] = draft[style_key]
        conflict = _cand.baseline_conflict(record, pair)
        if conflict is not None:
            # A late result never becomes the working text: it stays visible as
            # "已过期" so the user can see that the segment moved, and the
            # reason is recorded verbatim.
            record["status"] = _cand.STATUS_STALE
            record["resolved_at"] = _cand.now_iso()
            record["note"] = _cand.CONFLICT_REASONS.get(conflict, "候选已过期")
            record["conflict"] = conflict
        preserve_pending = False
        for existing in pending_by_uid.get(uid, ()):
            if not isinstance(existing, dict):
                continue
            if str(existing.get("status") or "") != _cand.STATUS_PENDING:
                continue
            if _guard.preserve_pending_candidate(existing, record):
                preserve_pending = True
                continue
            if str(record.get("status") or "") != _cand.STATUS_PENDING:
                # A candidate that is already stale (baseline conflict) did
                # not actually supersede the pending candidate under review.
                continue
            existing["status"] = _cand.STATUS_STALE
            existing["resolved_at"] = _cand.now_iso()
            existing["note"] = "同一段新生成了候选，旧候选不再可采用"
        if preserve_pending and str(record.get("status") or "") == _cand.STATUS_PENDING:
            record["status"] = _cand.STATUS_STALE
            record["resolved_at"] = _cand.now_iso()
            record["note"] = "已有在审候选受保护，后台结果不覆盖"
            record["conflict"] = "pending_candidate_protected"
        records.append(record)
        pending_by_uid.setdefault(uid, []).append(record)
        if include_views:
            created.append(_cand.public_view(record, pair=pair))
        else:
            created.append({"candidate_id": record.get("candidate_id"),
                            "segment_uid": record.get("segment_uid")})
    if created:
        _cand._prune(records, preserve_uids=preserve_uids,
                     preserve_indexes=preserve_indexes)
    return created, rejected


@_serialized_job_mutation
def commit_candidates(job_id: str, drafts: Sequence[Mapping[str, Any]], *,
                      actor: str = "user",
                      audit_candidates: bool = False,
                      audit_source: str = "",
                      operation: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """Persist generated texts as candidates; the working translation is untouched.

    ``drafts`` carries what the model call produced, together with the baseline
    it was produced from.  Each draft is resolved against the *authoritative*
    state read inside the lock, so a draft whose segment moved, was excluded or
    no longer exists is recorded as stale (or rejected) instead of being written
    over the newer text.  Exactly one snapshot is written for the whole batch.
    """
    state = _loaded(job_id)
    draft_list = [draft for draft in drafts or [] if isinstance(draft, Mapping)]
    if not draft_list:
        return {"created": [], "rejected": [], "state": state}
    created, rejected = _stage_drafts_in_state(state, job_id, draft_list)
    if audit_candidates and created:
        from folith import delivery as _delivery

        for view in created:
            _delivery.add_human_action(
                state, f"candidate:{view.get('candidate_id')}",
                "candidate_proposed",
                str(view.get("rationale") or ""),
                str(view.get("author") or actor),
                record_type="changeset", source=audit_source)
    if operation is not None and created:
        from folith import operation_log as _operation_log  # noqa: PLC0415
        from folith.application import operations as _operations  # noqa: PLC0415

        metadata = dict(operation)
        _operations.record_candidate_operation(
            state,
            operation=str(metadata.get("operation") or _operation_log.PROPOSE_OPERATION),
            permission=str(metadata.get("permission")
                           or _operation_log.PERMISSION_WRITE_CANDIDATE),
            source=str(metadata.get("source") or _operation_log.SOURCE_CLI),
            actor=str(metadata.get("author") or ""),
            job_id=job_id,
            created=created,
            rejected_count=int(metadata.get("rejected_count") or 0),
            duplicate_count=int(metadata.get("duplicate_count") or 0),
            origin=str(metadata.get("origin") or ""),
            segment_ids=metadata.get("segment_ids") or {},
        )
    _c.save_job_state(job_id, state)
    return {"created": created, "rejected": rejected, "state": state}


def stage_concept_revision(job_id: str, card: Mapping[str, Any], *,
                           exclusions: Sequence[int] = (), note: str = "",
                           actor: str = "user") -> Dict[str, Any]:
    """把一次概念决策（#96/#97）的逐段修订暂存为候选，一个事务提交。

    预览在锁内对权威状态**重新计算**——客户端带来的过期预览永远不会被照抄；
    每个未排除的预览行成为一条 ``concept_revision`` 候选，基线取自当前状态，
    因此"预览之后段落又被编辑/重译"的情形由 ``commit_candidates`` 的基线门禁
    判为过期而不是写错段。暂存不改正文；采用是独立的、带版本检查的另一步。

    ``exclusions`` 是 UI 逐段排除的 segment 索引；这些段留在返回的预览里
    （``excluded: true``）但不产生候选。人工保护段（``locked_protection``）
    只出现在 ``preview.protected``，绝不进批量——覆盖人工工作必须走单段
    的显式覆盖路径，不存在批量入口。
    """
    from folith import concept_revision as _cr
    from folith import consistency as _consistency

    state = _loaded(job_id)
    pairs = state.get("pairs") or []
    preview = _cr.preview_concept_revision(
        card, state.get("entity_registry") or [], pairs,
        state.get("concept_decisions"), exclusions=exclusions,
        known_forms=_consistency.collect_known_forms(state),
        document_profile=state.get("document_profile"))
    card = dict(card) if isinstance(card, Mapping) else {}
    card_id = str(card.get("card_id") or "")
    member_forms = {str(form or "").strip().casefold()
                    for form in card.get("members") or [] if str(form or "").strip()}
    drafts: List[Dict[str, Any]] = []
    for row in preview["rows"]:
        if row.get("excluded"):
            continue
        index = row.get("segment_index")
        if not isinstance(index, int) or not 0 <= index < len(pairs):
            continue
        pair = pairs[index]
        finding_ids = []
        for finding in state.get("findings") or []:
            if not isinstance(finding, Mapping):
                continue
            if finding.get("segment_index") != index:
                continue
            finding_card = str(finding.get("concept_card_id") or "")
            if finding_card and card_id and finding_card != card_id:
                continue
            source = str(finding.get("source") or "")
            if finding_card != card_id and source and member_forms \
                    and source.casefold() not in member_forms:
                continue
            finding_id = str(finding.get("id") or finding.get("finding_id") or "")
            if finding_id:
                finding_ids.append(finding_id)
        drafts.append({
            "segment_index": index,
            "segment_uid": str(row.get("segment_uid") or ""),
            "source": str(pair.get("source") or ""),
            "candidate_target": str(row.get("after") or ""),
            "origin": _cand.ORIGIN_CONCEPT,
            "instruction": str(note or ""),
            "finding_ids": finding_ids,
            "baseline": _cand.pair_signature(pair),
            "usage": {"unknown": True},
        })
    from folith.application import operations as _operations  # noqa: PLC0415

    result = _operations.submit_candidates(
        job_id, drafts, actor=actor, source=_operations.SOURCE_GUI,
        operation="stage_concept_revision", origin=_cand.ORIGIN_CONCEPT)
    result["preview"] = preview
    return result


def stage_term_revision(job_id: str, source_term: str, old_target: str,
                        new_target: str, *, forbidden: Sequence[str] = (),
                        exclusions: Sequence[int] = (), note: str = "",
                        actor: str = "user") -> Dict[str, Any]:
    """把一次术语修订（#124/#126）的逐段替换暂存为候选，一个事务提交。

    与 :func:`stage_concept_revision` 同一契约：预览在锁内对权威状态**重新
    计算**，客户端带来的过期预览永远不会被照抄；每个未排除的预览行成为一条
    ``term_revision`` 候选（基线取自当前状态）。暂存不改正文；采用是独立的、
    带版本检查的另一步。原文不含该术语的段落绝不进批量，没有全文档替换入口。

    ``exclusions`` 是 UI 逐段排除的 segment 索引；这些段留在返回的预览里
    （``excluded: true``）但不产生候选。
    """
    from folith import term_revision as _tr
    from folith import consistency as _consistency

    state = _loaded(job_id)
    pairs = state.get("pairs") or []
    preview = _tr.preview_term_revision(
        source_term, old_target, new_target, pairs,
        forbidden=forbidden, exclusions=exclusions,
        known_forms=_consistency.collect_known_forms(state))
    source_key = _tr.consistency.spelling(source_term).casefold()
    drafts: List[Dict[str, Any]] = []
    for row in preview["rows"]:
        if row.get("excluded"):
            continue
        index = row.get("segment_index")
        if not isinstance(index, int) or not 0 <= index < len(pairs):
            continue
        pair = pairs[index]
        finding_ids = []
        for finding in state.get("findings") or []:
            if not isinstance(finding, Mapping):
                continue
            if finding.get("type") != "entity_conflict":
                continue
            if finding.get("segment_index") != index:
                continue
            if str(finding.get("source") or "").strip().casefold() != source_key:
                continue
            finding_id = str(finding.get("id") or finding.get("finding_id") or "")
            if finding_id:
                finding_ids.append(finding_id)
        drafts.append({
            "segment_index": index,
            "segment_uid": str(row.get("segment_uid") or ""),
            "source": str(pair.get("source") or ""),
            "candidate_target": str(row.get("after") or ""),
            "origin": _cand.ORIGIN_TERM,
            "instruction": str(note or f"{old_target} → {new_target}"),
            "finding_ids": finding_ids,
            "baseline": _cand.pair_signature(pair),
            "usage": {"unknown": True},
        })
    from folith.application import operations as _operations  # noqa: PLC0415

    result = _operations.submit_candidates(
        job_id, drafts, actor=actor, source=_operations.SOURCE_GUI,
        operation="stage_term_revision", origin=_cand.ORIGIN_TERM)
    result["preview"] = preview
    return result


def _resolve_draft_index(state: Mapping[str, Any], draft: Mapping[str, Any]) -> Optional[int]:
    """Find the segment a draft belongs to: uid first, index+source as fallback."""
    pairs = state.get("pairs") or []
    uid = str(draft.get("segment_uid") or "")
    if uid:
        record_index = draft.get("segment_index")
        if (isinstance(record_index, int) and not isinstance(record_index, bool)
                and 0 <= record_index < len(pairs)
                and isinstance(pairs[record_index], dict)
                and str(pairs[record_index].get(_cand.SEGMENT_UID_FIELD) or "")
                == uid):
            return record_index
        for index, pair in enumerate(pairs):
            if isinstance(pair, dict) and str(pair.get(_cand.SEGMENT_UID_FIELD) or "") == uid:
                return index
        return None
    index = draft.get("segment_index")
    if not isinstance(index, int) or not 0 <= index < len(pairs):
        return None
    pair = pairs[index]
    if not isinstance(pair, dict):
        return None
    if str(pair.get("source") or "") != str(draft.get("source") or ""):
        return None
    return index


# ================= 采用 / 丢弃 =================


def _conflict_reason(code: str, record: Mapping[str, Any]) -> str:
    reason = _cand.CONFLICT_REASONS.get(code, "")
    if code == _cand.CONFLICT_NOT_PENDING:
        reason = (f"这个候选已经是「{_cand.STATUS_LABELS.get(str(record.get('status')), '')}」，"
                  "不能再次采用。")
    return reason


def _candidate_regression(state, index, before, after):
    """Reject newly introduced losses, not unrelated pre-existing findings."""
    from folith import terminology
    from folith.engine.glossary_checks import check_number_structure, check_unit_structure

    pairs = state["pairs"]
    source = pairs[index].get("source") or ""
    lang = state.get("target_lang") or ""
    marks = r"〔\d+〕|\[\d+\]|[⁰¹²³⁴⁵⁶⁷⁸⁹]+"
    if Counter(re.findall(marks, before)) - Counter(re.findall(marks, after)):
        return "候选删除了注号，请逐项核对"
    if len(after.strip()) >= 16:
        for n in (index - 1, index + 1):
            if (0 <= n < len(pairs) and pairs[n].get("source") != source
                    and after.strip() == str(pairs[n].get("target") or "").strip()):
                return "候选与相邻异文段译文重复，请核对段落对齐"
    frozen = state.get("glossary_frozen")
    glossary = frozen.get("entries") if isinstance(frozen, Mapping) else None
    if glossary is None:
        glossary = state.get("glossary") or []
    section = _c._batch_section_profile(state.get("document_profile") or {}, index, 1)

    def issues(text):
        result = Counter()
        if glossary:
            for finding in terminology.check_glossary_compliance(
                    source, text, glossary, segment_id=index, section_profile=section,
                    target_lang=lang, concept_decisions=state.get("concept_decisions"), state=state):
                if (finding.get("type") == "glossary"
                        and finding.get("severity") in {"blocking", "actionable"}):
                    term = finding.get("source_span") or finding.get("entry_id") or ""
                    result["锁定术语 " + str(term)] += 1
        # The number check deliberately delegates quantities to the unit check.
        # Repeated missing numbers are grouped into one finding with a count.
        for check in (check_number_structure, check_unit_structure):
            for finding in check(source, text, lang, index):
                label = str(finding.get("summary") or finding.get("source_span"))
                result[label] += finding.get("occurrence") or 1
        return result

    new = issues(after) - issues(before)
    return "候选引入新的冲突，请核对" + "、".join(sorted(new)) if new else ""


def apply_candidate_in_state(
    state: Dict[str, Any],
    job_id: str,
    candidate_id: str,
    *,
    actor: str = "user",
    note: str = "",
    allow_protected: bool = False,
    record_type: str = "",
    defer_downstream: bool = False,
    recount_reviewed: bool = True,
    deferred_staged_offsets: Optional[List[int]] = None,
    record_override: Optional[Dict[str, Any]] = None,
    include_candidate_view: bool = True,
) -> tuple[Dict[str, Any], bool]:
    """Adopt one candidate against ``state``; return ``(result, state_changed)``.

    Callers own the lock and the save.  Splitting this out is what lets a batch
    adopt several candidates in **one** snapshot write instead of one write per
    segment: a crash between two writes would otherwise leave half a batch
    adopted with no record of the intent.

    ``defer_downstream=True`` applies only the candidate/pair/decision changes;
    it does not call ``_mark_translation_truth_changed`` or
    ``_recheck_delivery_invariants_for_segments``.  The caller then runs those
    once for the merged result (with ``deferred_staged_offsets``) before saving.
    Deferred changed-text candidates record the prospective unified revision
    (current revision + 1); same-text adoption keeps the current revision.
    """
    record = (record_override if isinstance(record_override, dict)
              else _cand.by_id(state, candidate_id))
    if record is None:
        raise ValueError(f"找不到候选 {candidate_id}")
    def _view(rec, pair_ref=None):
        if not include_candidate_view:
            return {}
        if pair_ref is None:
            return _view_with_pair(state, rec)
        return _cand.public_view(rec, pair=pair_ref)

    status = str(record.get("status") or "")
    if status == _cand.STATUS_ADOPTED:
        return {"committed": True, "already_adopted": True,
                "candidate": _view(record),
                "conflict": None, "reason": ""}, False
    if status != _cand.STATUS_PENDING:
        code = _cand.CONFLICT_NOT_PENDING
        return {"committed": False, "already_adopted": False,
                "candidate": _view(record),
                "conflict": code,
                "reason": _conflict_reason(code, record)}, False

    pairs = state.get("pairs") or []
    index = _resolve_record_index(state, record)
    pair = pairs[index] if isinstance(index, int) and 0 <= index < len(pairs) else None
    if isinstance(pair, Mapping) and pair.get("readonly"):
        code = _cand.CONFLICT_READONLY
        return {"committed": False, "already_adopted": False,
                "candidate": _view(record, pair),
                "conflict": code, "reason": _conflict_reason(code, record)}, False
    conflict = _cand.baseline_conflict(record, pair)
    if conflict is None:
        if pairs[index].get("excluded"):
            conflict = _cand.CONFLICT_EXCLUDED
        else:
            gate = _c._audit_source_quality_for_state(state)
            blocked = {item.get("segment_index") for item in gate.get("flags") or []
                       if isinstance(item, dict) and not item.get("confirmed")
                       and not item.get("resolved")}
            if index in blocked:
                conflict = _cand.CONFLICT_SOURCE_UNCONFIRMED
    if conflict is not None:
        record["status"] = _cand.STATUS_STALE
        record["resolved_at"] = _cand.now_iso()
        record["conflict"] = conflict
        record["note"] = _cand.CONFLICT_REASONS.get(conflict, "候选已过期")
        return {"committed": False, "already_adopted": False,
                "candidate": _view(record, pair),
                "conflict": conflict,
                "reason": _cand.CONFLICT_REASONS.get(conflict, "候选已过期")}, True

    # Protection is checked against the state *now*, not against the baseline:
    # a candidate generated before the human confirmed the text must not
    # overwrite that confirmation through a batch.
    if pair.get("locked"):
        return {"committed": False, "already_adopted": False,
                "candidate": _view(record, pair),
                "conflict": _cand.CONFLICT_PROTECTED_HUMAN,
                "reason": "请先解锁段落再采用候选", "protection": ["locked"]}, False
    locked = _cand.locked_protection(pair)
    if locked and not allow_protected:
        return {"committed": False, "already_adopted": False,
                "candidate": _view(record, pair),
                "conflict": _cand.CONFLICT_PROTECTED_HUMAN,
                "reason": _cand.CONFLICT_REASONS[_cand.CONFLICT_PROTECTED_HUMAN],
                "protection": list(locked)}, False

    candidate_target = str(record.get("candidate_target") or "")
    current_target = str(pair.get("target") or "")
    origin = str(record.get("origin") or "")
    # Explicit human-driven replacement/ripple/revert workflows intentionally
    # update translations (often before the frozen glossary is re-frozen).
    # Keep the regression guard on model-generated/review candidates.
    skip_regression_guard = origin in {
        "propagation",
        _cand.ORIGIN_TERM,
        _cand.ORIGIN_CONCEPT,
        _cand.ORIGIN_BOOK_BIBLE_RIPPLE,
        _cand.ORIGIN_BATCH,
        _cand.ORIGIN_DETERMINISTIC_FIX,
        "auto_revert",
    }
    if candidate_target != current_target and not skip_regression_guard:
        reason = _candidate_regression(state, index, current_target, candidate_target)
        if reason:
            return {"committed": False, "already_adopted": False,
                    "candidate": _view(record, pair), "conflict": "candidate_regression",
                    "reason": reason}, False
    truth = dict(state.get("translation_truth") or {})
    revision = int(truth.get("version") or 0)
    resolved_at = _cand.now_iso()

    if candidate_target == current_target:
        from folith.source_update.retranslation import mark_segment_resolved
        mark_segment_resolved(state, pair)
        # Same text: the human made a choice, the working translation did not
        # change.  No text version is invented and no review evidence is
        # revoked; the decision is recorded once, on the candidate.
        record["status"] = _cand.STATUS_ADOPTED
        record["resolved_at"] = resolved_at
        record["resolved_by"] = actor
        record["adopted_revision"] = revision
        record["adopted_truth_version"] = revision
        record["previous_target"] = current_target
        record["note"] = note or "同文采用：记录人工选择，正文没有变化"
        from folith import delivery as _delivery

        _delivery.add_human_action(
            state, f"candidate:{record.get('candidate_id')}", "candidate_adopted_unchanged",
            record["note"], actor, record_type=record_type)
        return {"committed": True, "already_adopted": False, "changed_text": False,
                "candidate": _view(record, pair),
                "conflict": None, "reason": ""}, True

    if locked:
        # Recorded on the candidate, not implied: adopting a suggestion over an
        # accepted translation is a deliberate override, and the decision log
        # has to say so.
        record["overrode_protection"] = list(locked)
        record["overrode_note"] = "采用候选覆盖了" + "、".join(
            _cand.PROTECTION_LABELS.get(mark, mark) for mark in locked)

    # Keep one restore point, like a manual edit does, so an adoption can be
    # undone as a *new* change instead of being irreversible.  Captured before
    # the mutation, and ``setdefault`` keeps the earliest one: undo returns to
    # the text before the first edit of this segment.
    from folith import epub_emphasis_keep as _emp_keep
    first_edit = "_translation_edit_restore" not in pair
    _emp_keep.capture_translation_edit_restore(pair)
    if first_edit:      # undo puts the glossary evidence back together with the text
        pair["_translation_edit_restore"]["glossary_evidence"] = pair.get("glossary_evidence")
    _emp_keep.apply_candidate_emphasis(pair, candidate_target, record)
    if pair.get("glossary_evidence"):
        from folith import terminology
        old_ev = pair["glossary_evidence"]
        frozen = state.get("glossary_frozen")
        if not isinstance(frozen, Mapping):
            frozen = {}
        frozen_entries = frozen.get("entries")
        entries = (state.get("glossary") or []) if frozen_entries is None else frozen_entries
        evidence = terminology.build_segment_glossary_evidence(
            pair.get("source") or "", pair.get("target") or "",
            entries,
            segment_id=index, document_profile=state.get("document_profile"),
            prompt_entry_ids=old_ev.get("prompt_entry_ids") or (),
            concept_decisions=state.get("concept_decisions"),
            glossary_hash=frozen.get("glossary_hash") or "", checked=True)
        reasons = old_ev.get("uninjected_reasons") or {}
        if evidence["uninjected_matched_entry_ids"]:
            evidence["uninjected_reasons"] = {
                eid: reasons.get(eid, "not_in_original_prompt")
                for eid in evidence["uninjected_matched_entry_ids"]}
        pair["glossary_evidence"] = evidence
    from folith.source_update.retranslation import mark_segment_resolved
    mark_segment_resolved(state, pair)
    # Provenance says what this text is: model output a human chose.  Calling it
    # a human edit would relabel model text as hand-written work.
    pair["target_provenance"] = "candidate_adopted"
    pair["adopted_candidate_id"] = str(record.get("candidate_id") or "")
    pair["human_edited"] = False
    pair["from_tm"] = False
    # The acceptance and review markers described the text that was just
    # replaced.  Clearing them here is explicit on purpose: the staleness helper
    # below only touches segments that have a *runtime review event*, and an
    # old human acceptance without one would otherwise survive onto new text.
    for key in ("accepted_target", "human_accepted", "accepted_by_human"):
        pair.pop(key, None)
    pair["reviewed"] = False
    pair["review_status"] = "not_reviewed"
    if recount_reviewed:
        _c._recount_reviewed_segments(state)
    # Provisional observations mined from the text that was just replaced no
    # longer describe the current translation.
    if state.get("knowledge_candidates"):
        try:
            from folith import knowledge

            state["knowledge_candidates"] = knowledge.discard_candidates_for_segments(
                state.get("knowledge_candidates") or [], [index])
        except Exception:  # noqa: BLE001 - knowledge mining must not fail an adoption
            pass

    if defer_downstream:
        # Downstream propagation is deliberately handled once by the caller so
        # an in-memory batch gets one truth bump and one delivery recheck.  All
        # changed rows record the same prospective revision.
        new_revision = revision + 1
    else:
        # One canonical CURRENT_TRANSLATION mutation: the existing entry point
        # revokes stale review/TM trust, propagates dependency staleness and
        # resets the mutable delivery approval.  Adoption does not invent a
        # second path.
        truth_kwargs: Dict[str, Any] = {
            "actor": actor,
            "action": "translation_candidate_adopted",
        }
        if deferred_staged_offsets is not None:
            truth_kwargs["deferred_staged_offsets"] = deferred_staged_offsets
        _c._mark_translation_truth_changed(
            job_id, state, [index],
            "采用翻译候选改变 CURRENT_TRANSLATION；相关案例与学术下游需要重建",
            # The truth-change log names the document-level change; the
            # candidate's own decision entry below names the suggestion that
            # was chosen.  Two subjects, two actions -- never one record
            # pretending to be both.
            **truth_kwargs)
        _c._recheck_delivery_invariants_for_segments(
                state, [index], actor=actor, job_id=job_id)
        new_revision = int((state.get("translation_truth") or {}).get("version")
                           or revision + 1)
    record["status"] = _cand.STATUS_ADOPTED
    record["resolved_at"] = resolved_at
    record["resolved_by"] = actor
    record["adopted_revision"] = new_revision
    record["adopted_truth_version"] = new_revision
    record["previous_target"] = current_target
    record["adopted_segment_index"] = index
    record["note"] = note
    from folith import delivery as _delivery

    _delivery.add_human_action(
        state, f"candidate:{record.get('candidate_id')}", "candidate_adopted",
        note or "采用翻译候选", actor, record_type=record_type)
    return {"committed": True, "already_adopted": False, "changed_text": True,
            "candidate": _view(record, pair),
            "conflict": None, "reason": ""}, True


def _adopt_one(state: Dict[str, Any], job_id: str, candidate_id: str, *,
               actor: str, note: str, allow_protected: bool,
               record_type: str = "",
               deferred_staged_offsets: Optional[List[int]] = None,
               defer_downstream: bool = False) -> tuple[Dict[str, Any], bool]:
    """Compatibility wrapper around :func:`apply_candidate_in_state`."""
    return apply_candidate_in_state(
        state, job_id, candidate_id,
        actor=actor, note=note, allow_protected=allow_protected,
        record_type=record_type, defer_downstream=defer_downstream,
        deferred_staged_offsets=deferred_staged_offsets,
    )


@_serialized_job_mutation
def adopt_translation_candidate(job_id: str, candidate_id: str, *,
                                actor: str = "user", note: str = "",
                                allow_protected: bool = True,
                                record_type: str = "") -> Dict[str, Any]:
    """Adopt one candidate as the working translation, or explain why not.

    The whole decision runs under the task's state lock, against freshly loaded
    state: the segment is resolved by uid, the baseline is re-checked, the
    existing source-quality gate is honoured, and the text change, the candidate
    status and the audit record are saved in the same snapshot.

    Adoption is idempotent.  Re-adopting an adopted candidate returns its
    original result and does not write the text again, does not bump the
    translation-truth version and does not append a second change record.

    ``allow_protected`` defaults to true because adopting *this one segment* is
    the user pointing at it; a batch is the case where protection has to be
    honoured first, and it defaults the other way.
    """
    state = _loaded(job_id)
    result, dirty = _adopt_one(state, job_id, candidate_id, actor=actor,
                               note=note, allow_protected=allow_protected,
                               record_type=record_type)
    if dirty:
        _c.save_job_state(job_id, state)
    result["state"] = state
    return result


def _adopt_batch_in_state(
    state: Dict[str, Any],
    job_id: str,
    candidate_ids: Sequence[str],
    *,
    actor: str = "user",
    note: str = "",
    allow_protected: bool = False,
    record_type: str = "",
    deferred_staged_offsets: Optional[List[int]] = None,
    defer_downstream: bool = False,
    include_candidate_views: bool = True,
) -> tuple[Dict[str, Any], bool]:
    """Apply ``adopt_translation_candidates`` in memory; return ``(result, dirty)``.

    With ``defer_downstream=True`` each candidate goes through
    :func:`apply_candidate_in_state` without its per-row truth/delivery
    propagation.  The summary carries ``changed_indexes``,
    ``deferred_staged_offsets`` (a mutable list to hand to the unified
    ``_mark_translation_truth_changed`` call), and ``adopted_decisions``.
    """
    results: List[Dict[str, Any]] = []
    committed: List[str] = []
    skipped: List[Dict[str, Any]] = []
    already: List[str] = []
    seen: set = set()
    changed = 0
    dirty = False
    changed_indexes: set[int] = set()
    adopted_decisions: List[Dict[str, Any]] = []
    offsets_collector = (deferred_staged_offsets if deferred_staged_offsets is not None
                         else ([] if defer_downstream else None))
    records_by_id = {
        str(record.get("candidate_id") or ""): record
        for record in _cand.candidate_records(state)
        if isinstance(record, dict)
    }

    for raw in candidate_ids or []:
        candidate_id = str(raw or "").strip()
        if not candidate_id or candidate_id in seen:
            continue
        seen.add(candidate_id)
        if records_by_id.get(candidate_id) is None:
            skipped.append({"candidate_id": candidate_id,
                            "conflict": _cand.CONFLICT_SEGMENT_MISSING,
                            "reason": "找不到候选"})
            continue
        human_action_count = len(state.get("human_actions") or [])
        record_ref = records_by_id.get(candidate_id)
        result, item_dirty = apply_candidate_in_state(
            state, job_id, candidate_id,
            actor=actor, note=note,
            allow_protected=allow_protected,
            record_type=record_type,
            defer_downstream=defer_downstream,
            recount_reviewed=not defer_downstream,
            deferred_staged_offsets=offsets_collector,
            record_override=record_ref,
            include_candidate_view=include_candidate_views,
        )
        dirty = dirty or item_dirty
        results.append({"candidate_id": candidate_id,
                        "committed": bool(result.get("committed")),
                        "changed_text": bool(result.get("changed_text")),
                        "conflict": result.get("conflict") or "",
                        "reason": result.get("reason") or "",
                        "candidate": result.get("candidate")})
        if result.get("committed"):
            committed.append(candidate_id)
            if result.get("changed_text"):
                changed += 1
            if result.get("already_adopted"):
                already.append(candidate_id)
            else:
                record = (record_ref if isinstance(record_ref, dict)
                          else _cand.by_id(state, candidate_id)) or {}
                actual_index = _resolve_record_index(state, record)
                if not isinstance(actual_index, int):
                    actual_index = (result.get("candidate") or {}).get("segment_index")
                if result.get("changed_text") and isinstance(actual_index, int):
                    changed_indexes.add(actual_index)
                actions = state.get("human_actions") or []
                if len(actions) > human_action_count:
                    # Exact existing human-action shape (no new decision keys).
                    adopted_decisions.append(dict(actions[-1]))
        else:
            skipped.append({"candidate_id": candidate_id,
                            "conflict": result.get("conflict") or "",
                            "reason": result.get("reason") or ""})

    if defer_downstream and committed:
        # One O(n) recount for the whole batch instead of one per adopted row.
        _c._recount_reviewed_segments(state)
    return {
        "committed": committed,
        "skipped": skipped,
        "changed": changed,
        "results": results,
        "state": state,
        "already_adopted": already,
        "changed_indexes": sorted(changed_indexes),
        "deferred_staged_offsets": offsets_collector if offsets_collector is not None else [],
        "adopted_decisions": adopted_decisions,
    }, dirty


@_serialized_job_mutation
def adopt_translation_candidates(job_id: str, candidate_ids: Sequence[str], *,
                                 actor: str = "user", note: str = "",
                                 allow_protected: bool = False,
                                 record_type: str = "") -> Dict[str, Any]:
    """Adopt several candidates in one transaction, reporting every item.

    Policy (documented here because #92 asks for one stated batch semantic):
    results are **per item** -- a stale or protected item is skipped with its
    reason and does not block the others -- while the persisted state is a
    single atomic snapshot.  A caller therefore never sees "the first three
    were adopted" on disk without the rest of the batch: either the whole
    snapshot lands or none of it does, and the returned per-item results always
    describe what actually landed.

    Duplicate ids in one call are adopted once: a double click is not a second
    change.
    """
    state = _loaded(job_id)
    summary, dirty = _adopt_batch_in_state(
        state, job_id, candidate_ids,
        actor=actor, note=note, allow_protected=allow_protected,
        record_type=record_type,
    )
    if dirty:
        # 注：术语修订候选（ORIGIN_TERM）落地后，实体一致性已随
        # _adopt_one → _recheck_delivery_invariants_for_segments →
        # _record_delivery_validation_findings 里的 _refresh_entity_consistency
        # 重算——冲突已消失的 finding 就地解决，仍然成立的保留（#124/#128）。
        _c.save_job_state(job_id, state)
    return summary


def commit_and_adopt_in_state(
    job_id: str,
    state: Mapping[str, Any],
    drafts: Sequence[Mapping[str, Any]],
    *,
    actor: str = "user",
    allow_protected: bool = False,
    preserve_uids: Sequence[str] = (),
    preserve_indexes: Sequence[int] = (),
    operation: Optional[Mapping[str, Any]] = None,
    defer_downstream: bool = False,
) -> Dict[str, Any]:
    """Stage drafts and adopt them against a snapshot copy, writing disk once.

    Caller holds ``job_state_mutation_lock(job_id)``. Because all mutations
    apply to a deep copy of ``state`` and ``save_job_state`` is called once at
    the end, an ``OSError`` during save leaves disk untouched (CX-123).

    ``defer_downstream=True`` returns the modified working copy without
    saving or clearing staged annotations; the caller performs the unified
    truth propagation (passing the returned ``deferred_staged_offsets`` list),
    saves once, and then clears the deferred staged annotations.
    """
    working = copy.deepcopy(dict(state))
    deferred_offsets: List[int] = []
    created, rejected = _stage_drafts_in_state(
        working, job_id, drafts,
        preserve_uids=preserve_uids, preserve_indexes=preserve_indexes,
    )
    created_ids = [
        str(item.get("candidate_id") or "")
        for item in created
        if str(item.get("candidate_id") or "")
    ]
    if not created_ids:
        return {
            "staged": 0,
            "changed": 0,
            "committed": [],
            "skipped": [],
            "rejected": rejected,
            "state": state,
            "changed_indexes": [],
            "deferred_staged_offsets": deferred_offsets,
            "adopted_decisions": [],
        }
    if operation is not None:
        from folith import operation_log as _operation_log  # noqa: PLC0415
        from folith.application import operations as _operations  # noqa: PLC0415

        metadata = dict(operation)
        _operations.record_candidate_operation(
            working,
            operation=str(metadata.get("operation") or _operation_log.PROPOSE_OPERATION),
            permission=str(metadata.get("permission")
                           or _operation_log.PERMISSION_WRITE_CANDIDATE),
            source=str(metadata.get("source") or _operation_log.SOURCE_CLI),
            actor=str(metadata.get("author") or actor or ""),
            job_id=job_id,
            created=created,
            rejected_count=int(metadata.get("rejected_count") or 0),
            duplicate_count=int(metadata.get("duplicate_count") or 0),
            origin=str(metadata.get("origin") or ""),
            segment_ids=metadata.get("segment_ids") or {},
        )
    adopted, dirty = _adopt_batch_in_state(
        working, job_id, created_ids,
        actor=actor, allow_protected=allow_protected,
        deferred_staged_offsets=deferred_offsets,
        defer_downstream=defer_downstream,
    )
    if dirty:
        if not defer_downstream:
            _c.save_job_state(job_id, working)
            if deferred_offsets:
                from folith.annotation_staging import clear_staged_annotation

                for offset in sorted(set(deferred_offsets)):
                    clear_staged_annotation(job_id, offset)
    elif not adopted["committed"]:
        return {
            "staged": 0,
            "changed": 0,
            "committed": [],
            "skipped": list(adopted["skipped"]),
            "rejected": rejected,
            "state": state,
            "changed_indexes": [],
            "deferred_staged_offsets": deferred_offsets,
            "adopted_decisions": [],
        }
    return {
        "staged": len(created_ids),
        "changed": int(adopted.get("changed") or 0),
        "committed": list(adopted.get("committed") or []),
        "skipped": list(adopted.get("skipped") or []),
        "rejected": rejected,
        "state": working,
        "changed_indexes": list(adopted.get("changed_indexes") or []),
        "deferred_staged_offsets": deferred_offsets,
        "adopted_decisions": list(adopted.get("adopted_decisions") or []),
    }



@_serialized_job_mutation
def discard_translation_candidate(job_id: str, candidate_id: str, *,
                                  actor: str = "user", note: str = "") -> Dict[str, Any]:
    """Close a candidate as discarded.  The working translation is not touched.

    Discarding is not a review decision: the finding the candidate was generated
    for stays exactly as it was, and no text change is recorded.
    """
    state = _loaded(job_id)
    record = _cand.by_id(state, candidate_id)
    if record is None:
        raise ValueError(f"找不到候选 {candidate_id}")
    view = _view_with_pair(state, record)
    status = str(record.get("status") or "")
    if status == _cand.STATUS_DISCARDED:
        return {"discarded": True, "already_discarded": True, "candidate": view,
                "state": state}
    if status != _cand.STATUS_PENDING:
        code = _cand.CONFLICT_NOT_PENDING
        return {"discarded": False, "already_discarded": False, "candidate": view,
                "state": state, "conflict": code,
                "reason": _conflict_reason(code, record)}
    record["status"] = _cand.STATUS_DISCARDED
    record["resolved_at"] = _cand.now_iso()
    record["resolved_by"] = actor
    record["note"] = note or "丢弃候选；当前译文保持不变"
    from folith import delivery as _delivery

    _delivery.add_human_action(
        state, f"candidate:{record.get('candidate_id')}", "candidate_discarded",
        record["note"], actor)
    _c.save_job_state(job_id, state)
    return {"discarded": True, "already_discarded": False,
            "candidate": _cand.public_view(record), "state": state,
            "conflict": None, "reason": ""}


def candidate_status(job_id: str, candidate_id: str,
                     state: Mapping[str, Any] | None = None) -> Dict[str, Any]:
    state = state if state is not None else (_c.load_job_state(job_id) or {})
    record = _cand.by_id(state, candidate_id)
    if record is None:
        raise ValueError(f"找不到候选 {candidate_id}")
    return _view_with_pair(state, record)


__all__ = [
    "adopt_translation_candidate",
    "adopt_translation_candidates",
    "apply_candidate_in_state",
    "candidate_status",
    "candidate_view",
    "commit_candidates",
    "discard_translation_candidate",
    "pending_candidate_count",
    "stage_concept_revision",
]
