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
from typing import Any, Mapping, Optional, Sequence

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


# ---------------------------------------------------------------------------
# Read-only Book Bible ripple preview API (#944 §5 PR-D)
# ---------------------------------------------------------------------------

def approved_rules(state: Optional[Mapping[str, Any]] = None) -> list[Any]:
    """Read approved production rules (never pending proposals)."""
    from folith import book_bible

    return book_bible.approved_rules(state)


def approved_rule_set(state: Optional[Mapping[str, Any]] = None) -> Any:
    from folith import book_bible

    return book_bible.approved_rule_set(state)


def bible_rule_set(state: Optional[Mapping[str, Any]] = None) -> Any:
    from folith import book_bible

    return book_bible.bible_rule_set(state)


def bible_occurrence_records(
    state: Optional[Mapping[str, Any]] = None,
    *,
    occurrences: Any = None,
    segments: Any = None,
) -> list[Any]:
    """Read approved occurrence records / recall from confirmed entities."""
    from folith import book_bible

    return book_bible.bible_occurrence_records(
        state, occurrences=occurrences, segments=segments)


occurrence_records = bible_occurrence_records


def _preview_chapter(state: Mapping[str, Any], index: int) -> Any:
    try:
        from folith import book_bible_runtime as _runtime

        if hasattr(_runtime, "_chapter_for_segment"):
            return _runtime._chapter_for_segment(state, index)
    except Exception:  # noqa: BLE001 - position metadata is best-effort
        pass
    return None


def _preview_segments_from_state(
    state: Mapping[str, Any],
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]],
           dict[str, dict[str, Any]]]:
    from folith import translation_candidates as _tc

    segments: dict[str, dict[str, Any]] = {}
    translations: dict[str, dict[str, Any]] = {}
    baselines: dict[str, dict[str, Any]] = {}
    pairs = state.get("pairs")
    paras = state.get("paras")
    pairs = pairs if isinstance(pairs, Sequence) and not isinstance(
        pairs, (str, bytes)) else ()
    paras = paras if isinstance(paras, Sequence) and not isinstance(
        paras, (str, bytes)) else ()
    if pairs:
        for index, pair in enumerate(pairs):
            if not isinstance(pair, Mapping):
                continue
            uid = _clean(pair.get("segment_uid") or pair.get("uid")
                         or pair.get("segment_id")) or str(index)
            source = str(pair.get("source") or "")
            if not source and index < len(paras):
                source = str(paras[index] or "")
            chapter = _preview_chapter(state, index)
            segment = {
                "segment_uid": uid,
                "source": source,
                "paragraph": index,
                "segment_index": index,
            }
            if chapter is not None:
                segment["chapter"] = chapter
            segments[uid] = segment
            translation = dict(pair)
            translation["segment_uid"] = uid
            translation.setdefault("source", source)
            translation["paragraph"] = index
            translation["segment_index"] = index
            if chapter is not None:
                translation["chapter"] = chapter
            translations[uid] = translation
            baselines[uid] = _tc.pair_signature(pair)
    elif paras:
        for index, source in enumerate(paras):
            uid = str(index)
            chapter = _preview_chapter(state, index)
            segment = {
                "segment_uid": uid, "source": str(source or ""),
                "paragraph": index, "segment_index": index,
            }
            if chapter is not None:
                segment["chapter"] = chapter
            segments[uid] = segment
            translations[uid] = {
                "segment_uid": uid, "source": str(source or ""),
                "target": "", "paragraph": index,
                "segment_index": index,
            }
    return segments, translations, baselines


def preview_book_bible_ripple(
    state: Optional[Mapping[str, Any]] = None,
    *,
    job_id: Optional[str] = None,
    old_rules: Any = None,
    new_rules: Any = None,
    rule_input: Any = None,
    occurrences: Any = None,
    segments: Any = None,
    translations: Any = None,
    baseline: Any = None,
    baselines: Any = None,
    findings: Any = None,
    finding_ids: Any = None,
    approval: Any = None,
    actor: str = "user",
) -> Any:
    """Pure read-only ripple preview backed by real rules/evidence/approval.

    No task state is written, no candidate is created and no model is called.
    ``state`` may be a state mapping or a job id (in which case it is loaded
    read-only).  Approved production rules come from confirmed glossary/
    entity/concept authorities plus ``book_bible_approval.approved_rules``
    (pending proposals are never read as constraints).  Occurrences come from
    explicit ``occurrences``, existing occurrence records on ``state``, or
    deterministic recall from confirmed entities; callers may also pass
    mappings for baseline/finding IDs.
    """
    from folith import book_bible
    from folith import book_bible_ripple as _ripple

    if isinstance(state, str):
        if job_id is None:
            job_id = state
        state = None
    if state is None and job_id:
        loaded = _c.load_job_state(job_id)
        if loaded is None:
            raise ValueError(f"找不到任务 {job_id}")
        state = loaded
    state = state if isinstance(state, Mapping) else {}

    derived_segments, derived_translations, derived_baselines = \
        _preview_segments_from_state(state)
    segments_arg = segments if segments is not None else derived_segments
    translations_arg = (translations if translations is not None
                        else derived_translations)
    baselines_arg = baselines
    if baselines_arg is None and baseline is None and derived_baselines:
        baselines_arg = derived_baselines

    current_rules = book_bible.bible_rule_set(state)
    old_rule_arg = old_rules if old_rules is not None else current_rules
    if new_rules is not None:
        new_rule_arg = new_rules
    elif rule_input is not None:
        new_rule_arg = rule_input
    elif old_rules is not None:
        # Caller supplied the pre-change rule set: the state's approved rules
        # are the proposed post-change production rules.
        new_rule_arg = current_rules
    else:
        new_rule_arg = old_rule_arg

    if occurrences is None:
        occurrences = book_bible.bible_occurrence_records(
            state, segments=segments if segments is not None else None)
    if findings is None and finding_ids is None:
        findings = state.get("findings") or []
    approval_payload = (approval if approval is not None
                        else book_bible.approval_snapshot(state))

    return _ripple.preview_ripple(
        segments_arg,
        old_rule_arg,
        new_rule_arg,
        occurrences,
        translations_arg,
        baseline=baseline,
        baselines=baselines_arg,
        findings=findings,
        finding_ids=finding_ids,
        approval=approval_payload,
        state=state,
        current_rules=current_rules,
    )


def build_book_bible_ripple_preview(
    state: Optional[Mapping[str, Any]] = None, **kwargs: Any,
) -> Any:
    return preview_book_bible_ripple(state, **kwargs)


def preview_ripple_changes(
    job_id: Any = None,
    *,
    state: Optional[Mapping[str, Any]] = None,
    rule_input: Any = None,
    occurrences: Any = None,
    old_rules: Any = None,
    new_rules: Any = None,
    actor: str = "user",
    **kwargs: Any,
) -> Any:
    """Read-only preview alias matching the planned batch-commit input names."""
    if isinstance(job_id, Mapping) and state is None:
        state, job_id = job_id, None
    return preview_book_bible_ripple(
        state,
        job_id=job_id if isinstance(job_id, str) else None,
        rule_input=rule_input,
        occurrences=occurrences,
        old_rules=old_rules,
        new_rules=new_rules,
        actor=actor,
        **kwargs,
    )


__all__ = [
    "accept_candidates",
    "approved_rule_set",
    "approved_rules",
    "bible_occurrence_records",
    "bible_rule_set",
    "build_book_bible_ripple_preview",
    "occurrence_records",
    "preview_book_bible_ripple",
    "preview_ripple_changes",
]
