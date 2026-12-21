"""Persist explicit human acceptance of pending Book Bible candidates (#676).

The Book Bible view itself is derived read-only.  This module contains the only
write path: explicitly accepting candidates locks them for the whole document.
Existing candidate glossary entries are updated in place, other term
candidates are added as locked glossary entries, and entity candidates lock an
EntityRegistry record.  The whole batch is one state save and one glossary
version.  No new persisted fields are introduced.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

from folith import entity_registry as _entity_registry
from folith import models as _models
from folith.engine._link import core as _c
from folith.engine.glossary_checks import normalize_glossary
from folith.engine.glossary_ops import (
    _freeze_glossary_state,
    _glossary_mutation_note,
)
from folith.engine.locks import _serialized_job_mutation


def _clean(value: Any) -> str:
    return str(value or "").strip()


def _merged_aliases(existing: Any, additions: Any, source: Any) -> list[str]:
    seen = {_clean(source).casefold()}
    output: list[str] = []
    for item in [*(existing or []), *(additions or [])]:
        text = _clean(item)
        key = text.casefold()
        if text and key not in seen:
            seen.add(key)
            output.append(text)
    return output


@_serialized_job_mutation
def accept_candidates(
    job_id: str,
    rows: Sequence[Mapping[str, Any]],
    *,
    actor: str = "user",
) -> tuple[dict[str, Any] | None, bool, str]:
    """Accept pending Book Bible candidates as document-wide locked authorities.

    Each row carries ``source``, ``target`` and optionally ``id``, ``kind``
    (``entity`` or ``term``), ``aliases``, ``entity_type`` and ``domain``.
    Rows without a source or a human-provided target are skipped; no
    translation is invented.  Every accepted authority is locked at document
    scope so all chapters share it.
    """
    state = _c.load_job_state(job_id)
    if state is None:
        return None, False, "任务不存在"
    entries = normalize_glossary(state.get("glossary") or [])
    registry = _entity_registry.EntityRegistry(state.get("entity_registry") or [])
    accepted = 0
    skipped = 0
    failed: list[str] = []
    glossary_changed = False
    entity_changed = False
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")

    for raw in rows or []:
        if not isinstance(raw, Mapping):
            skipped += 1
            continue
        source = _clean(raw.get("source"))
        target = _clean(raw.get("target") or raw.get("preferred_target"))
        if not source or not target:
            skipped += 1
            continue
        entry_id = _clean(raw.get("id"))
        kind = _clean(raw.get("kind"))
        aliases = list(raw.get("aliases") or raw.get("source_aliases") or [])
        existing = None
        if entry_id and not entry_id.startswith("candidate:"):
            existing = next(
                (entry for entry in entries
                 if _clean(entry.get("id")) == entry_id), None)
        if existing is None:
            existing = next(
                (entry for entry in entries
                 if _clean(entry.get("source")).casefold()
                 == source.casefold()), None)
        if existing is not None:
            previous_status = _clean(existing.get("status"))
            existing["preferred"] = target
            existing["target"] = target
            existing["proposed_target"] = target
            existing["status"] = "locked"
            # Accepted Book Bible entries apply to every chapter.
            existing["scope"] = "document"
            merged = _merged_aliases(
                existing.get("source_aliases"), aliases,
                existing.get("source") or source)
            if merged:
                existing["source_aliases"] = merged
            state.setdefault("human_actions", []).append(_glossary_mutation_note(
                "glossary_entry_updated",
                {"finding_id": f"glossary:{existing.get('id')}",
                 "note": f"在全书设定集中确认候选「{source}」",
                 "previous_status": previous_status,
                 "new_status": "locked"}, actor))
            glossary_changed = True
            accepted += 1
            continue
        if kind == "entity":
            entity_type = _clean(raw.get("entity_type")) or "other_proper_noun"
            note = _clean(raw.get("note")) or f"人工在全书设定集中确认：{source} -> {target}"
            record = registry.lock(
                source, target, entity_type=entity_type, note=note)
            if not record:
                failed.append(f"{source}：无法写入实体记录")
                continue
            record["scope"] = "document"
            merged = _merged_aliases(
                record.get("aliases"), aliases, record.get("source_form") or source)
            if merged:
                record["aliases"] = merged
            state.setdefault("human_actions", []).append({
                "finding_id": f"entity:{record.get('id') or source}",
                "action": "entity_locked",
                "note": note,
                "timestamp": now,
                "actor": actor,
            })
            entity_changed = True
            accepted += 1
            continue
        entry = _models.normalize_glossary_entry({
            "source": source,
            "target": target,
            "preferred": target,
            "proposed_target": target,
            "behavior": "translate",
            "status": "locked",
            "scope": "document",
            "domain": _clean(raw.get("domain")),
            "source_aliases": aliases,
            "note": "由人工在全书设定集中确认",
            "evidence": [{
                "evidence_type": "user",
                "source_name": "全书设定集",
                "note": "人工确认候选译名",
                "quote": "",
                "url": "",
            }],
        })
        if entry is None:
            failed.append(f"{source}：术语内容无效")
            continue
        entries.append(entry)
        state.setdefault("human_actions", []).append(_glossary_mutation_note(
            "glossary_entry_added",
            {"finding_id": f"glossary:{entry.get('id')}",
             "note": f"在全书设定集中确认候选「{source}」"}, actor))
        glossary_changed = True
        accepted += 1

    if glossary_changed:
        entries = normalize_glossary(entries)
        state["glossary"] = entries
        state["glossary_draft"] = entries
        state = _freeze_glossary_state(
            job_id, state, entries, frozen_by=actor)
    if entity_changed:
        state["entity_registry"] = registry.to_list()
        if state.get("p2_done"):
            state["targeted_final_review"] = {
                "status": "not_run", "segment_ids": [],
                "reviewed_segment_ids": [], "failed_segment_ids": [],
            }
        if (state.get("delivery_status") in ("approved", "final")
                or state.get("delivery_approved_by_human")):
            _c._invalidate_final_delivery_state(state)
    if glossary_changed or entity_changed:
        _c.save_job_state(job_id, state)

    parts = []
    if accepted:
        parts.append(f"已接受 {accepted} 条候选译名")
    if skipped:
        parts.append(f"已跳过 {skipped} 条未填译名的候选")
    if failed:
        parts.append(f"{len(failed)} 条失败（{failed[0]}）")
    if not parts:
        return state, False, "没有可接受的候选译名"
    message = "；".join(parts)
    if accepted == 0:
        return state, False, message
    return state, True, message
