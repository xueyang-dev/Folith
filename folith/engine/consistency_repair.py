"""Apply a human-confirmed consistency repair suggestion (#794).

The pure suggestion/preview lives in :mod:`folith.consistency_repair`.  This
module is the only write path: it re-derives the live suggestion under the task
lock, rejects any preview the operator did not see verbatim, and applies only
the selected rows through the existing translation-truth / review invalidation
machinery.  No automatic caller invokes it; the user confirms a preview first.
"""
from __future__ import annotations

from typing import Any, Mapping, Optional, Sequence

from folith import consistency
from folith import consistency_repair as _repair
from folith import entity_registry as _entity_registry
from folith import finalization as _finalization
from folith import retrospective as _retrospective
from folith.engine import glossary_ops as _glossary_ops
from folith.engine._link import core as _c
from folith.engine.locks import _serialized_job_mutation

__all__ = [
    "apply_consistency_repair",
    "consistency_repair_suggestions",
    "preview_consistency_repair",
]


def consistency_repair_suggestions(state: Optional[Mapping[str, Any]]) -> list:
    """Read-only projection of targeted consistency repair suggestions."""
    return _repair.suggestions(state)


def preview_consistency_repair(state: Optional[Mapping[str, Any]],
                               repair_id: str) -> dict:
    """Return the live preview for one suggestion (raises when it moved)."""
    return _repair.preview(state, repair_id)


def _selected_changes(preview: Mapping[str, Any], selected: Optional[Sequence[int]]) -> list:
    rows = {int(change["index"]): change
            for change in preview.get("changes") or []
            if isinstance(change, Mapping) and "index" in change}
    if selected is None:
        wanted = set(rows)
    else:
        wanted = set()
        for index in selected:
            if isinstance(index, bool):
                raise ValueError("请选择预览中的可修改段落。")
            try:
                wanted.add(int(index))
            except (TypeError, ValueError) as exc:
                raise ValueError("请选择预览中的可修改段落。") from exc
    if not wanted or not wanted <= set(rows):
        raise ValueError("请选择预览中的可修改段落。")
    return [dict(rows[index]) for index in sorted(wanted)]


def _apply_glossary(job_id: str, state: dict, preview: Mapping[str, Any],
                    changes: Sequence[Mapping[str, Any]], actor: str) -> list:
    pending = [dict(change) for change in changes]
    _glossary_ops._terminology_edit_guard(job_id, state, pending, "before")
    _c.assign_missing_segment_uids(state, job_id=job_id)
    pairs = state.get("pairs") or []
    stored = []
    indexes = []
    for change in pending:
        index = int(change["index"])
        pair = pairs[index]
        item = {
            "index": index,
            "uid": _c.segment_uid(pair),
            "source": str(pair.get("source") or ""),
            "before": str(change.get("before") or ""),
            "after": str(change.get("after") or ""),
        }
        stored.append(item)
        indexes.append(index)
    _glossary_ops._apply_terminology_changes(
        job_id, state, stored, "after", actor=actor,
        action="consistency_repair")
    history = state.setdefault("terminology_replacement_history", [])
    history.append({
        "entry_id": str(preview.get("entry_id") or ""),
        "source": str(preview.get("source") or ""),
        "old": " / ".join(str(item) for item in preview.get("observed_targets") or []
                          if str(item or "").strip()),
        "preferred": str(preview.get("preferred_target") or ""),
        "changes": [{key: item[key] for key in ("index", "uid", "source", "before", "after")}
                    for item in stored],
        "at": _finalization.now_iso(),
        "actor": actor,
        "undone": False,
    })
    del history[:-20]
    applied = set(indexes)
    for record in state.get(_retrospective.SUGGESTIONS_KEY) or []:
        if not isinstance(record, dict):
            continue
        if str(record.get("status") or "") != _retrospective.STATUS_PENDING:
            continue
        if record.get("segment_index") not in applied:
            continue
        record["status"] = _retrospective.STATUS_STALE
        record["resolved_at"] = _finalization.now_iso()
        record["resolved_by"] = "consistency_repair"
    return indexes


def _apply_entity(job_id: str, state: dict, preview: Mapping[str, Any],
                  changes: Sequence[Mapping[str, Any]], actor: str) -> tuple:
    registry = _entity_registry.EntityRegistry(state.get("entity_registry") or [])
    usage = str(preview.get("usage") or "") or None
    source_form = str(preview.get("source") or "")
    record = registry._find(source_form, usage=usage)
    if record is None:
        record = registry.lock(
            source_form, consistency.spelling(preview.get("preferred_target")),
            entity_type="person", usage=usage)
    else:
        registry.lock(source_form, consistency.spelling(preview.get("preferred_target")),
                      entity_type=record.get("entity_type") or "other_proper_noun",
                      usage=usage)
    state["entity_registry"] = registry.to_list()
    pairs = state.get("pairs") or []
    indexes = []
    skipped = set()
    for change in changes:
        index = int(change["index"])
        pair = pairs[index]
        if _c.is_excluded(pair):
            raise ValueError("预览包含已排除的段落，请重新查看预览")
        if pair.get("readonly"):
            skipped.add(index)
            continue
        pair.setdefault("_translation_edit_restore", {
            key: pair.get(key) for key in (
                "target", "reviewed", "review_status", "target_provenance", "from_tm")})
        pair.update(target=str(change.get("after") or ""), human_edited=True,
                    reviewed=False, review_status="not_reviewed",
                    target_provenance="human_edit", from_tm=False)
        for key in ("accepted_target", "human_accepted", "accepted_by_human"):
            pair.pop(key, None)
        indexes.append(index)
    if indexes:
        _c._recount_reviewed_segments(state)
        _c._mark_translation_truth_changed(
            job_id, state, indexes,
            f"人工统一实体译名：{source_form} → {preview.get('preferred_target')}",
            actor=actor, action="entity_consistency_repair")
    else:
        _c._invalidate_final_delivery_state(state)
    _glossary_ops._refresh_entity_consistency(
        state, actor=actor, unified=source_form,
        unified_reviewed=set(indexes), unified_skipped=skipped,
        unified_usage=usage)
    _c._recheck_delivery_invariants_for_segments(
        state, indexes, actor=actor, job_id=job_id)
    return indexes, len(skipped)


@_serialized_job_mutation
def apply_consistency_repair(job_id: str, preview: Mapping[str, Any],
                             selected: Optional[Sequence[int]] = None, *,
                             actor: str = "user",
                             operation: Optional[Mapping[str, Any]] = None) -> dict:
    """Apply only the reviewed rows of one consistency repair suggestion.

    The complete preview is re-derived and compared under the state lock; a
    changed translation, new term rule or stale selection is refused instead of
    overwriting anything.  Unselected rows are not touched.
    """
    if _c._job_execution_alive(job_id):
        raise RuntimeError("任务仍在执行，请等待后台处理结束")
    state = _c.load_job_state(job_id)
    if state is None:
        raise ValueError("找不到任务")
    repair_id = str((preview or {}).get("repair_id") or "")
    live = _repair.find(state, repair_id)
    if live is None or live != dict(preview):
        raise ValueError("译文已变化，请重新查看修改预览")
    changes = _selected_changes(live, selected)
    if live.get("kind") == _repair.KIND_ENTITY:
        indexes, skipped = _apply_entity(job_id, state, live, changes, actor)
    else:
        indexes = _apply_glossary(job_id, state, live, changes, actor)
        skipped = 0
    if operation is not None:
        from folith import operation_log as _operation_log  # noqa: PLC0415
        from folith.application import operations as _operations  # noqa: PLC0415

        metadata = dict(operation)
        _operations.record_candidate_operation(
            state,
            operation=str(metadata.get("operation") or "consistency_repair"),
            permission=str(metadata.get("permission")
                           or _operation_log.PERMISSION_NEEDS_CONFIRMATION),
            source=str(metadata.get("source") or _operation_log.SOURCE_CLI),
            actor=str(metadata.get("author") or actor or ""),
            job_id=job_id,
            created=(),
            rejected_count=int(metadata.get("rejected_count") or 0),
            duplicate_count=int(metadata.get("duplicate_count") or 0),
            origin=str(metadata.get("origin") or repair_id),
            segment_ids=metadata.get("segment_ids") or {},
        )
    _c.save_job_state(job_id, state)
    return {
        "repair_id": repair_id,
        "kind": str(live.get("kind") or ""),
        "changed": len(indexes),
        "indexes": list(indexes),
        "skipped": skipped,
        "state": state,
    }
