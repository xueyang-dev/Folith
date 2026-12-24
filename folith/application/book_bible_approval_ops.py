"""Book Bible approval write operations (#944 §4, OC-314).

The typed ``submit`` / ``approve`` / ``reject`` operations execute one
serialized state transaction each: re-read under the task state lock, validate
version / proposal hash / source signature / strict-term draft hash, apply the
approval state machine and materialize approved authorities, then save once.
Only the approval payload schema from ``book_bible_approval_state`` is written;
the save hot path is untouched.
"""
from __future__ import annotations

import copy
import hashlib
import json
import uuid
from datetime import datetime, timezone
from typing import Any, Mapping, MutableMapping, Optional, Sequence

from folith import book_bible_approval as _approval
from folith import book_bible_approval_state as _approval_state
from folith import book_bible_guard as _guard
from folith import concept_cards as _concept_cards
from folith import entity_registry as _entity_registry
from folith import models as _models
from folith.engine import glossary_ops as _glossary_ops
from folith.operation_log import (
    PERMISSION_NEEDS_CONFIRMATION,
    PERMISSION_WRITE_CANDIDATE,
    append_operation,
)

__all__ = [
    "approve_book_bible_approval",
    "glossary_draft_hash",
    "proposal_hash",
    "reject_book_bible_approval",
    "source_signature",
    "submit_book_bible_approval",
]

_APPROVAL_FIELDS = (
    "proposal_id", "version", "kind", "source", "aliases", "target",
    "entity_type", "speaker", "addressee", "relation", "usage", "scope",
    "exceptions", "evidence", "inferred", "needs_verification", "origin",
)
_TERM_PROPOSAL_KINDS = frozenset({
    "term", "entity", "work_title", "concept",
})
_ACTION_APPROVED = "book_bible_work_order_approved"
_ACTION_REJECTED = "book_bible_work_order_rejected"


def _core():
    import core  # noqa: PLC0415

    return core


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _canonical(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Mapping):
        return {str(key): _canonical(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_canonical(item) for item in value]
    if isinstance(value, (set, frozenset)):
        return sorted((_canonical(item) for item in value), key=_stable)
    return str(value)


def _stable(value: Any) -> str:
    return json.dumps(_canonical(value), ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))


def _digest(value: Any) -> str:
    return hashlib.sha256(_stable(value).encode("utf-8")).hexdigest()


def _source_payload(state: Mapping[str, Any]) -> dict[str, Any]:
    pairs = []
    for pair in state.get("pairs") or ():
        if not isinstance(pair, Mapping):
            continue
        pairs.append([str(pair.get("segment_uid") or ""),
                      str(pair.get("source") or "")])
    return {
        "paras": state.get("paras") or [],
        "source_paras": state.get("source_paras") or [],
        "source_paragraphs": state.get("source_paragraphs") or [],
        "pairs": pairs,
        "segmentation": state.get("segmentation") or {},
    }


def source_signature(state: Mapping[str, Any]) -> str:
    """Stable hash of source text + segmentation shape (not translations)."""
    return _digest(_source_payload(state if isinstance(state, Mapping) else {}))


def _proposal_content(row: Mapping[str, Any]) -> dict[str, Any]:
    content = {}
    for field in _APPROVAL_FIELDS:
        if field in row:
            content[field] = copy.deepcopy(row[field])
    return content


def proposal_hash(rows: Sequence[Mapping[str, Any]]) -> str:
    """Stable content hash for a set of proposals (decision fields excluded)."""
    normalized = [row for row in (rows or ()) if isinstance(row, Mapping)]
    normalized.sort(key=lambda row: str(row.get("proposal_id") or row.get("id") or ""))
    return _digest([_proposal_content(row) for row in normalized])


def glossary_draft_hash(state_or_draft: Any) -> str:
    """Canonical hash of the normalized strict-term draft (existing glossary_hash)."""
    if isinstance(state_or_draft, Mapping) and (
            "glossary_draft" in state_or_draft or "glossary" in state_or_draft):
        draft = (state_or_draft.get("glossary_draft")
                 or state_or_draft.get("glossary") or [])
    elif isinstance(state_or_draft, Mapping):
        draft = state_or_draft
    else:
        draft = state_or_draft or []
    return _models.glossary_hash(_models.normalize_glossary(draft))


def _acceptable_draft_hashes(state: Mapping[str, Any]) -> set[str]:
    draft = _models.normalize_glossary(
        state.get("glossary_draft") or state.get("glossary") or [])
    accepted = {_models.glossary_hash(draft)}
    # The design wrote this as sha256(normalize_glossary(glossary_draft));
    # accept the common deterministic JSON forms too so a client computing
    # that form is not rejected while any changed content still fails all.
    accepted.update({
        _digest(draft),
        hashlib.sha256(json.dumps(
            draft, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest(),
        hashlib.sha256(json.dumps(
            draft, ensure_ascii=False, sort_keys=True,
            separators=(",", ":")).encode("utf-8")).hexdigest(),
    })
    return accepted


def _append_warnings(state: MutableMapping[str, Any],
                     warnings: Sequence[str]) -> None:
    if not warnings:
        return
    current = state.get("warnings")
    if not isinstance(current, list):
        current = []
        state["warnings"] = current
    for message in warnings:
        if message not in current:
            current.append(message)


def _empty_result(operation: str, job_id: str, reason: str, *,
                  changed: bool = False, start_allowed: bool = False,
                  **extra: Any) -> dict[str, Any]:
    result = {
        "operation": operation,
        "job_id": str(job_id or ""),
        "changed": bool(changed),
        "start_allowed": bool(start_allowed),
        "reason": str(reason or ""),
        "ok": False,
        "warnings": [],
    }
    result.update(extra)
    return result


def _work_order_fields(work_order: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "order_id": str(work_order.get("order_id") or ""),
        "version": work_order.get("version", 1),
        "status": str(work_order.get("status") or ""),
        "approved_version": work_order.get("approved_version"),
        "started_version": work_order.get("started_version"),
        "start_attempt_id": work_order.get("start_attempt_id") or "",
    }


def _proposal_rows_by_id(payload: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    return {str(row.get("proposal_id") or ""): dict(row)
            for row in payload.get("proposals") or ()
            if isinstance(row, Mapping) and str(row.get("proposal_id") or "")}


def _order_rows(payload: Mapping[str, Any],
                work_order: Mapping[str, Any]) -> list[dict[str, Any]]:
    by_id = _proposal_rows_by_id(payload)
    rows = []
    for pid in work_order.get("proposal_ids") or ():
        row = by_id.get(str(pid))
        if row is not None:
            rows.append(row)
    return rows


def _update_payload_decision(
    payload: Mapping[str, Any],
    result_order: _approval.ApprovalWorkOrder,
    *,
    actor: str,
    note: str,
    at: str,
    status: str,
) -> dict[str, Any]:
    updated = copy.deepcopy(dict(payload))
    work_order = updated.get("work_order")
    if isinstance(work_order, Mapping):
        wo = dict(work_order)
        wo["status"] = status
        wo["decided_by"] = str(actor or result_order.decided_by)[:120]
        wo["decision_note"] = str(note or "")[:1000]
        wo["decided_at"] = at
        if result_order.approved_version is not None:
            wo["approved_version"] = result_order.approved_version
        if result_order.started_version is not None:
            wo["started_version"] = result_order.started_version
            if not wo.get("started_at"):
                wo["started_at"] = at
            if not wo.get("started_by"):
                wo["started_by"] = str(actor or "")[:120]
        updated["work_order"] = wo
    decisions = {item.id: item for item in result_order.proposals}
    proposal_rows = []
    for raw_row in updated.get("proposals") or ():
        if not isinstance(raw_row, Mapping):
            proposal_rows.append(raw_row)
            continue
        row = dict(raw_row)
        item = decisions.get(str(row.get("proposal_id") or ""))
        if item is not None:
            row["status"] = item.status
            row["order_id"] = item.order_id or row.get("order_id") or ""
            if item.order_version is not None:
                row["order_version"] = item.order_version
            row["decided_by"] = item.decided_by or actor
            row["decision_reason"] = item.decision_reason or note
            row["decided_at"] = at
        proposal_rows.append(row)
    updated["proposals"] = proposal_rows
    return updated


def _record_operation(state: MutableMapping[str, Any], *, job_id: str,
                      operation: str, permission: str, source: str,
                      actor: str, origin: str) -> None:
    append_operation(
        state, operation=operation, permission=permission, source=source,
        author=actor, job_id=job_id, created=(), rejected_count=0,
        duplicate_count=0, origin=origin, segment_ids={})


def _record_human_action(state: MutableMapping[str, Any], *, action: str,
                         order_id: str, order_version: int,
                         proposal: str, source: str, actor: str, at: str) -> None:
    actions = state.get("human_actions")
    if not isinstance(actions, list):
        actions = []
        state["human_actions"] = actions
    for item in actions:
        if (isinstance(item, Mapping)
                and str(item.get("action") or "") == action
                and str(item.get("order_id") or "") == str(order_id)
                and str(item.get("order_version") or "") == str(order_version)):
            return
    # Privacy: only IDs, the action, the actor and content hashes — never
    # proposal text, evidence quotes or the free-form note.
    actions.append({
        "finding_id": f"book_bible_approval:{order_id}:v{order_version}",
        "action": action,
        "order_id": str(order_id),
        "order_version": int(order_version),
        "proposal_hash": str(proposal),
        "source_signature": str(source),
        "actor": str(actor or "")[:120],
        "timestamp": at,
    })


def _normalize_proposals(values: Any) -> tuple[list[dict[str, Any]], list[str]]:
    warnings: list[str] = []
    raw = values
    if raw is None:
        return [], warnings
    if isinstance(raw, Mapping):
        raw = raw.get("proposals") if "proposals" in raw else [raw]
    if isinstance(raw, (str, bytes)) or not isinstance(raw, Sequence):
        raw = [raw]
    normalized = _approval_state.normalize_book_bible_approval({
        "schema_version": _approval_state.SCHEMA_VERSION,
        "seq": 0,
        "work_order": None,
        "proposals": list(raw),
        "approved_rules": [],
    }, warnings=warnings)
    rows = list((normalized or {}).get("proposals") or [])
    return rows, warnings


def _bound_proposal_rows(payload: Mapping[str, Any]) -> list[dict[str, Any]]:
    work_order = payload.get("work_order") or {}
    by_id = _proposal_rows_by_id(payload)
    return [by_id[pid] for pid in work_order.get("proposal_ids") or ()
            if pid in by_id]


def _strict_terms_for_submit(state: Mapping[str, Any], source_strict: Any,
                             proposal_rows: Sequence[Mapping[str, Any]],
                             warnings: list[str]) -> dict[str, Any]:
    supplied = dict(source_strict) if isinstance(source_strict, Mapping) else {}
    draft = _models.normalize_glossary(
        state.get("glossary_draft") or state.get("glossary") or [])
    draft_hash = _models.glossary_hash(draft)
    supplied_hash = str(supplied.get("glossary_draft_hash") or "").strip()
    if supplied_hash and supplied_hash != draft_hash \
            and supplied_hash not in _acceptable_draft_hashes(state):
        raise _ApprovalConflict("stale_strict_terms",
                                "严格术语草稿与提交的哈希不一致")
    entry_ids = [str(item.get("id") or "") for item in draft
                 if str(item.get("id") or "")]
    if isinstance(supplied.get("included_entry_ids"), list):
        provided_ids = [str(item) for item in supplied.get("included_entry_ids") or ()
                        if str(item or "").strip()]
        included_entries = provided_ids or entry_ids
    else:
        included_entries = entry_ids
    proposal_ids = [str(row.get("proposal_id") or "")
                    for row in proposal_rows if str(row.get("proposal_id") or "")]
    if isinstance(supplied.get("included_proposal_ids"), list):
        included_proposals = [str(item) for item in
                              supplied.get("included_proposal_ids") or ()
                              if str(item or "").strip()]
    else:
        included_proposals = proposal_ids
    normalized = _approval_state._normalize_strict_terms(
        {
            "glossary_draft_hash": draft_hash,
            "included_entry_ids": included_entries,
            "included_proposal_ids": included_proposals,
            "frozen_glossary_version": None,
            "frozen_glossary_hash": None,
        }, warnings, "strict_terms")
    return normalized


class _ApprovalConflict(Exception):
    def __init__(self, reason: str, message: str = "") -> None:
        super().__init__(message or reason)
        self.reason = reason
        self.message = message or reason


def _validate_signatures(
    state: Mapping[str, Any],
    payload: Mapping[str, Any],
    work_order: Mapping[str, Any],
    *,
    proposal_hash_value: str = "",
    source_signature_value: str = "",
) -> tuple[str, str, list[str]]:
    warnings: list[str] = []
    normalized = _approval_state.normalize_book_bible_approval(
        payload, warnings=warnings)
    if normalized is None or not isinstance(normalized, Mapping):
        raise _ApprovalConflict("no_work_order", "没有待审批工单")
    work_order = normalized.get("work_order") or {}
    rows = _bound_proposal_rows(normalized)
    computed_proposal = proposal_hash(rows)
    stored_proposal = str(work_order.get("proposal_hash") or "").strip()
    if not stored_proposal or stored_proposal != computed_proposal:
        raise _ApprovalConflict("stale_proposal_hash", "提议内容已变化，请重新提交审批单")
    supplied_proposal = str(proposal_hash_value or "").strip()
    if supplied_proposal and supplied_proposal != computed_proposal:
        raise _ApprovalConflict("stale_proposal_hash", "提议哈希与当前工单不一致")
    computed_source = source_signature(state)
    stored_source = str(work_order.get("source_signature") or "").strip()
    if not stored_source or stored_source != computed_source:
        raise _ApprovalConflict("stale_source", "源文或切分已变化，请重新提交审批单")
    supplied_source = str(source_signature_value or "").strip()
    if supplied_source and supplied_source != computed_source:
        raise _ApprovalConflict("stale_source", "源文签名与当前任务不一致")
    return computed_proposal, computed_source, warnings


def _conflict_result(operation: str, job_id: str, conflict: _ApprovalConflict,
                     order_id: str = "", version: Any = None) -> dict[str, Any]:
    result = _empty_result(operation, job_id, conflict.reason,
                           order_id=order_id, version=version)
    result["message"] = conflict.message
    return result


def _materialize_approved(
    job_id: str,
    state: MutableMapping[str, Any],
    payload: MutableMapping[str, Any],
    approved_rows: Sequence[Mapping[str, Any]],
    *,
    actor: str,
    at: str,
    order_id: str,
    order_version: int,
) -> dict[str, Any]:
    """Apply approved entity/term/concept proposals and freeze strict terms."""
    registry = _entity_registry.EntityRegistry(state.get("entity_registry") or [])
    entries = _models.normalize_glossary(
        state.get("glossary_draft") or state.get("glossary") or [])
    current_entries = _models.normalize_glossary(state.get("glossary") or [])
    entry_by_source = {}
    for index, item in enumerate(entries):
        key = str(item.get("source") or "").casefold()
        if key and key not in entry_by_source:
            entry_by_source[key] = index
    next_index = len(entries)
    for item in current_entries:
        key = str(item.get("source") or "").casefold()
        if item.get("status") != "locked" or not key:
            continue
        if key not in entry_by_source:
            entries.append(item)
            entry_by_source[key] = next_index
            next_index += 1
        elif str(entries[entry_by_source[key]].get("status") or "") != "locked":
            # A human-locked current glossary entry outranks a pending draft.
            entries[entry_by_source[key]] = item
    entities = 0
    terms = 0
    concepts = 0
    address_rules = 0
    conflicts: list[dict[str, Any]] = []

    def conflict_row(entry_type: str, source: str, existing_target: str,
                     proposed_target: str) -> dict[str, Any]:
        return {
            "entry_type": entry_type,
            "type": entry_type,
            "kind": entry_type,
            "source": source,
            "existing_target": existing_target,
            "old_target": existing_target,
            "proposed_target": proposed_target,
            "new_target": proposed_target,
        }

    def locked_conflicts_for(
            source: str, aliases: Sequence[str], target: str
    ) -> tuple[list[dict[str, Any]], bool]:
        wanted = {source.casefold(), *[alias.casefold() for alias in aliases]}
        wanted.discard("")
        found: list[dict[str, Any]] = []
        same_locked = False
        # Human-locked glossary entries are never overwritten by a different
        # approved term/entity proposal.
        for entry in entries:
            if str(entry.get("status") or "").casefold() != "locked":
                continue
            forms = [entry.get("source"), *(entry.get("source_aliases") or ())]
            if not wanted & {str(form or "").casefold()
                             for form in forms if str(form or "").strip()}:
                continue
            old = str(entry.get("preferred") or entry.get("target")
                      or entry.get("proposed_target") or "").strip()
            if old.casefold() != target.casefold():
                found.append(conflict_row("glossary", source, old, target))
                break
            same_locked = True
        # Likewise for a human-locked entity registry record.
        for record in registry.records:
            if str(record.get("status") or "").casefold() != "locked":
                continue
            forms = [record.get("source_form"),
                     *(record.get("aliases") or ())]
            if not wanted & {str(form or "").casefold()
                             for form in forms if str(form or "").strip()}:
                continue
            old = str(record.get("preferred_target") or "").strip()
            if old.casefold() != target.casefold():
                found.append(conflict_row("entity", source, old, target))
                break
            same_locked = True
        return found, same_locked

    for proposal in approved_rows:
        if not isinstance(proposal, Mapping):
            continue
        kind = str(proposal.get("kind") or "").strip().casefold()
        source = str(proposal.get("source") or "").strip()
        target = str(proposal.get("target") or "").strip()
        aliases = [str(alias) for alias in proposal.get("aliases") or ()
                   if str(alias or "").strip()]
        scope = proposal.get("scope")
        scope_text = scope if isinstance(scope, str) and scope.strip() \
            else "document"
        note = f"总编审批工单 {order_id} v{order_version} 确认"
        if kind in _TERM_PROPOSAL_KINDS and source and target:
            proposal_conflicts, same_locked = locked_conflicts_for(
                source, aliases, target)
            if proposal_conflicts:
                conflicts.extend(proposal_conflicts)
                continue
            if same_locked:
                # Same source + same target as a human lock is an idempotent
                # no-op; never rewrite the locked authority.
                continue
        if kind in {"entity", "work_title"} and source and target:
            entity_type = str(proposal.get("entity_type") or "").strip().lower()
            if not entity_type and kind == "work_title":
                entity_type = "book"
            entity_type = entity_type or "other_proper_noun"
            record = registry.lock(
                source, target, entity_type=entity_type, scope=scope_text,
                note=note)
            if record:
                merged = list(record.get("aliases") or [])
                seen = {str(record.get("source_form") or "").casefold()}
                for alias in aliases:
                    key = alias.casefold()
                    if key not in seen:
                        seen.add(key)
                        merged.append(alias)
                if merged:
                    record["aliases"] = merged
                record["status"] = "locked"
                record["provenance"] = "human_locked"
                record["confidence"] = 1.0
                entities += 1
            continue
        if kind == "term" and source and target:
            existing = next(
                (entry for entry in entries
                 if str(entry.get("source") or "").casefold() == source.casefold()),
                None)
            if existing is not None:
                existing["preferred"] = target
                existing["target"] = target
                existing["proposed_target"] = target
                existing["status"] = "locked"
                existing["scope"] = scope_text
                if aliases:
                    existing_aliases = list(existing.get("source_aliases") or [])
                    seen = {str(existing.get("source") or source).casefold()}
                    seen.update(alias.casefold() for alias in existing_aliases)
                    for alias in aliases:
                        if alias.casefold() not in seen:
                            seen.add(alias.casefold())
                            existing_aliases.append(alias)
                    existing["source_aliases"] = existing_aliases
                terms += 1
            else:
                entry = _models.normalize_glossary_entry({
                    "source": source,
                    "target": target,
                    "preferred": target,
                    "proposed_target": target,
                    "behavior": "translate",
                    "status": "locked",
                    "scope": scope_text,
                    "source_aliases": aliases,
                    "note": note,
                    "evidence": [{
                        "evidence_type": "user",
                        "source_name": "总编审批",
                        "note": "工单批准确认",
                        "quote": "",
                        "url": "",
                    }],
                })
                if entry is not None:
                    entries.append(entry)
                    terms += 1
            continue
        if kind == "concept" and source and target:
            decisions = _concept_cards.normalize_concept_decisions(
                state.get("concept_decisions") or {})
            keys = [source, *aliases]
            existing_decision = _concept_cards.decision_for_keys(decisions, keys)
            if existing_decision and existing_decision.get("contextual_variants"):
                raise ValueError(
                    "该概念已有分译条件（contextual_variants），审批单的统一译名"
                    "与之冲突；未保存，请人工处理。")
            exceptions = []
            for raw in proposal.get("exceptions") or ():
                if isinstance(raw, Mapping) and raw.get("scope") \
                        and raw.get("target"):
                    exceptions.append(dict(raw))
            decisions = _concept_cards.record_concept_decision(
                decisions, member_keys=keys, preferred_target=target,
                exceptions=exceptions, note=note, registry=registry)
            state["concept_decisions"] = decisions
            concepts += 1
            continue
        if kind == "address_rule" and target:
            rule_id = "br-" + hashlib.sha256(
                f"{order_id}:{order_version}:{proposal.get('proposal_id')}"
                .encode("utf-8")).hexdigest()[:16]
            evidence = copy.deepcopy(list(proposal.get("evidence") or ()))
            source_segment = None
            for ev in evidence:
                if isinstance(ev, Mapping) and ev.get("source_segment") \
                        is not None:
                    source_segment = ev.get("source_segment")
                    break
            row = {
                "rule_id": rule_id,
                "version": proposal.get("version", 1),
                "status": "approved",
                "source": source,
                "aliases": aliases,
                "speaker": proposal.get("speaker"),
                "addressee": proposal.get("addressee"),
                "relation": proposal.get("relation"),
                "usage": proposal.get("usage") or "",
                "scope": proposal.get("scope"),
                "rendering": target,
                "forbidden": [],
                "exceptions": copy.deepcopy(
                    list(proposal.get("exceptions") or ())),
                "source_proposal_id": proposal.get("proposal_id") or "",
                "source_segment": source_segment,
                "evidence": evidence,
                "order_id": order_id,
                "order_version": order_version,
            }
            rules = [dict(item) for item in payload.get("approved_rules") or ()
                     if isinstance(item, Mapping)
                     and str(item.get("rule_id") or "") != rule_id]
            rules.append(row)
            payload["approved_rules"] = rules
            address_rules += 1

    if entities or concepts:
        state["entity_registry"] = registry.to_list()
    entries = _models.normalize_glossary(entries)
    state["glossary"] = entries
    state["glossary_draft"] = entries
    _glossary_ops._freeze_glossary_state(
        job_id, state, entries, frozen_by=actor)
    frozen_info = state.get("glossary_frozen") or {}
    return {
        "glossary_entries": terms,
        "entity_records": entities,
        "concept_decisions": concepts,
        "address_rules": address_rules,
        "conflicts": conflicts,
        "frozen_glossary_version": frozen_info.get("version"),
        "frozen_glossary_hash": frozen_info.get("glossary_hash"),
    }


def submit_book_bible_approval(
    job_id: str,
    proposals: Any = None,
    *,
    payload: Optional[Mapping[str, Any]] = None,
    strict_terms: Optional[Mapping[str, Any]] = None,
    order_id: str = "",
    version: Optional[int] = None,
    expected_version: Optional[int] = None,
    proposal_hash_value: str = "",
    source_signature_value: str = "",
    actor: str = "user",
    source: str = "gui",
    note: str = "",
    actor_type: str = "",
) -> dict[str, Any]:
    """Create a pending approval work order from proposals (one save)."""
    if _guard.is_model_actor(actor, actor_type):
        raise ValueError("模型 actor 不得提交审批开工单")
    core = _core()
    operation = "submit_book_bible_approval"
    job_id = str(job_id or "")
    if payload is None and isinstance(proposals, Mapping) and any(
            key in proposals for key in
            ("proposals", "work_order", "strict_terms", "approved_rules")):
        payload = proposals
        proposals = payload.get("proposals")
    with core.job_state_mutation_lock(job_id):
        state = core.load_job_state(job_id)
        if state is None:
            return _empty_result(operation, job_id, "job_not_found")
        raw_approval = state.get(_approval_state.APPROVAL_KEY)
        if _approval_state.is_high_version(raw_approval):
            return _empty_result(operation, job_id, "read_only_high_version")
        view = _approval_state.read_book_bible_approval(state)
        existing = copy.deepcopy(view.payload) if isinstance(
            view.payload, Mapping) else None
        existing_wo = (existing or {}).get("work_order") if existing else None
        if expected_version is not None and existing_wo is not None:
            try:
                if int(expected_version) != int(existing_wo.get("version") or 1):
                    return _empty_result(
                        operation, job_id, "stale_version",
                        order_id=existing_wo.get("order_id") or "",
                        version=existing_wo.get("version"))
            except (TypeError, ValueError):
                return _empty_result(operation, job_id, "stale_version")
        raw_proposals = proposals
        raw_strict = dict(strict_terms or {})
        payload_wo = {}
        if isinstance(payload, Mapping):
            if raw_proposals is None:
                raw_proposals = payload.get("proposals")
            if not raw_strict and isinstance(payload.get("strict_terms"), Mapping):
                raw_strict = dict(payload.get("strict_terms"))
            if isinstance(payload.get("work_order"), Mapping):
                payload_wo = dict(payload.get("work_order"))
        rows, warnings = _normalize_proposals(raw_proposals)
        if not rows:
            return _empty_result(operation, job_id, "no_proposals")
        new_ids = [str(row.get("proposal_id") or "") for row in rows]
        new_id_set = set(new_ids)
        old_rows = list((existing or {}).get("proposals") or [])
        kept_old: list[dict[str, Any]] = []
        for raw_row in old_rows:
            if not isinstance(raw_row, Mapping):
                continue
            row = dict(raw_row)
            if str(row.get("proposal_id") or "") in new_id_set:
                continue
            if str(row.get("status") or "") in {"proposed", "pending_approval"}:
                row["status"] = _approval.STATUS_SUPERSEDED
            kept_old.append(row)
        combined = kept_old + rows
        seq = int((existing or {}).get("seq") or 0) + 1
        try:
            new_version = int(
                version if version is not None
                else payload_wo.get("version")
                if payload_wo.get("version") is not None
                else (int(existing_wo.get("version") or 0) + 1
                      if isinstance(existing_wo, Mapping) and existing_wo else 1))
        except (TypeError, ValueError):
            new_version = 1
        new_version = max(1, new_version)
        computed_source = source_signature(state)
        supplied_source = str(
            source_signature_value
            or payload_wo.get("source_signature") or "").strip()
        if supplied_source and supplied_source != computed_source:
            return _empty_result(operation, job_id, "stale_source")
        if not order_id:
            order_id = str(payload_wo.get("order_id") or "")
        if not order_id:
            order_id = "bo-" + hashlib.sha256(
                ("\u241f".join(new_ids) + f":{new_version}").encode("utf-8")
            ).hexdigest()[:20]
        # Bind all new proposals provisionally; the normalizer enforces the
        # 2000-proposal / 300-work-order caps and quote truncation.
        for row in combined:
            if str(row.get("proposal_id") or "") in new_id_set:
                row["status"] = _approval.STATUS_PENDING_APPROVAL
                row["order_id"] = order_id
                row["order_version"] = new_version
        try:
            strict = _strict_terms_for_submit(
                state, raw_strict, rows, warnings)
        except _ApprovalConflict as conflict:
            return _conflict_result(operation, job_id, conflict,
                                    order_id=order_id, version=new_version)
        candidate = {
            "schema_version": _approval_state.SCHEMA_VERSION,
            "seq": seq,
            "work_order": {
                "order_id": order_id,
                "version": new_version,
                "status": _approval.STATUS_PENDING_APPROVAL,
                "proposal_ids": new_ids,
                "proposal_hash": "",
                "source_signature": computed_source,
                "submitted_at": _now_iso(),
                "submitted_by": str(actor or "")[:120],
                "strict_terms": strict,
            },
            "proposals": combined,
            "approved_rules": copy.deepcopy(
                (existing or {}).get("approved_rules") or []),
        }
        normalized = _approval_state.normalize_book_bible_approval(
            candidate, warnings=warnings)
        if not isinstance(normalized, Mapping):
            return _empty_result(operation, job_id, "invalid_payload")
        wo = normalized.get("work_order") or {}
        bound_ids = list(wo.get("proposal_ids") or [])
        bound_set = set(bound_ids)
        # Proposals beyond the single-order cap stay proposed (not pending).
        for row in normalized.get("proposals") or []:
            pid = str(row.get("proposal_id") or "")
            if pid in new_id_set and pid not in bound_set:
                row["status"] = _approval.STATUS_PROPOSED
                row["order_id"] = ""
                row["order_version"] = None
        bound_rows = [row for row in normalized.get("proposals") or []
                      if str(row.get("proposal_id") or "") in bound_set]
        if not bound_rows:
            return _empty_result(operation, job_id, "no_proposals")
        computed_proposal = proposal_hash(bound_rows)
        if proposal_hash_value and str(proposal_hash_value).strip() \
                != computed_proposal:
            return _empty_result(operation, job_id, "stale_proposal_hash",
                                 order_id=order_id, version=new_version)
        normalized["work_order"]["proposal_hash"] = computed_proposal
        normalized["work_order"]["source_signature"] = computed_source
        if "included_proposal_ids" not in raw_strict:
            normalized["work_order"]["strict_terms"][
                "included_proposal_ids"] = list(bound_ids)
        normalized = _approval_state.normalize_book_bible_approval(
            normalized, warnings=warnings)
        _append_warnings(state, warnings)
        state[_approval_state.APPROVAL_KEY] = normalized
        _record_operation(
            state, job_id=job_id, operation=operation,
            permission=PERMISSION_WRITE_CANDIDATE, source=source,
            actor=str(actor or "user"), origin=f"{order_id}:v{new_version}")
        core.save_job_state(job_id, state)
        return {
            "operation": operation,
            "job_id": job_id,
            "changed": True,
            "start_allowed": False,
            "reason": "submitted",
            "ok": True,
            "order_id": order_id,
            "version": new_version,
            "status": _approval.STATUS_PENDING_APPROVAL,
            "proposal_ids": bound_ids,
            "proposal_hash": computed_proposal,
            "source_signature": computed_source,
            "strict_terms": copy.deepcopy(normalized["work_order"]["strict_terms"]),
            "warnings": list(warnings),
        }


def _decision_common(
    job_id: str,
    *,
    operation: str,
    approved: bool,
    order_id: str,
    expected_version: Optional[int],
    proposal_hash_value: str,
    source_signature_value: str,
    actor: str,
    note: str,
    source: str,
    actor_type: str,
) -> dict[str, Any]:
    if _guard.is_model_actor(actor, actor_type):
        raise ValueError("模型 actor 不得批准或拒绝对外开工单")
    core = _core()
    with core.job_state_mutation_lock(job_id):
        state = core.load_job_state(job_id)
        if state is None:
            return _empty_result(operation, job_id, "job_not_found")
        raw_approval = state.get(_approval_state.APPROVAL_KEY)
        if _approval_state.is_high_version(raw_approval):
            return _empty_result(operation, job_id, "read_only_high_version")
        view = _approval_state.read_book_bible_approval(state)
        if view.work_order is None or not isinstance(view.payload, Mapping):
            return _empty_result(operation, job_id, "no_work_order")
        current_wo = view.payload.get("work_order") or {}
        current_order_id = str(current_wo.get("order_id") or "")
        if order_id and str(order_id) != current_order_id:
            return _empty_result(operation, job_id, "stale_version",
                                 order_id=current_order_id,
                                 version=current_wo.get("version"))
        version = current_wo.get("version")
        if expected_version is not None:
            try:
                if int(expected_version) != int(version or 0):
                    return _empty_result(
                        operation, job_id, "stale_version",
                        order_id=current_order_id, version=version)
            except (TypeError, ValueError):
                return _empty_result(operation, job_id, "stale_version",
                                     order_id=current_order_id, version=version)
        status = str(current_wo.get("status") or "").casefold()
        # Idempotent outcomes are returned before any write.  Version, hashes
        # and source are still checked above; the state machine decides the
        # no-op reason.
        if status == _approval.STATUS_APPROVED:
            reason = ("already_started"
                      if current_wo.get("started_version") is not None
                      and str(current_wo.get("started_version")) == str(version)
                      else "already_approved")
            if approved:
                result = _empty_result(
                    operation, job_id, reason,
                    order_id=current_order_id, version=version,
                    approved_version=current_wo.get("approved_version"),
                    started_version=current_wo.get("started_version"),
                    start_attempt_id=current_wo.get("start_attempt_id") or "")
                result.update(_work_order_fields(current_wo))
                return result
            return _empty_result(operation, job_id, "already_approved",
                                 order_id=current_order_id, version=version)
        if status == _approval.STATUS_REJECTED:
            result = _empty_result(
                operation, job_id,
                "already_rejected" if not approved else "rejected",
                order_id=current_order_id, version=version)
            result.update(_work_order_fields(current_wo))
            return result
        if status != _approval.STATUS_PENDING_APPROVAL:
            result = _empty_result(operation, job_id, "not_pending_approval",
                                   order_id=current_order_id, version=version)
            result.update(_work_order_fields(current_wo))
            return result
        try:
            computed_proposal, computed_source, validation_warnings = \
                _validate_signatures(
                state, view.payload, current_wo,
                proposal_hash_value=proposal_hash_value,
                source_signature_value=source_signature_value)
        except _ApprovalConflict as conflict:
            return _conflict_result(operation, job_id, conflict,
                                    order_id=current_order_id, version=version)
        if approved:
            strict = dict(current_wo.get("strict_terms") or {})
            expected_draft = str(strict.get("glossary_draft_hash") or "").strip()
            current_hashes = _acceptable_draft_hashes(state)
            if expected_draft:
                if expected_draft not in current_hashes:
                    return _empty_result(
                        operation, job_id, "stale_strict_terms",
                        order_id=current_order_id, version=version)
            elif _models.normalize_glossary(
                    state.get("glossary_draft") or state.get("glossary") or []):
                return _empty_result(
                    operation, job_id, "stale_strict_terms",
                    order_id=current_order_id, version=version)
        at = _now_iso()
        try:
            result = _approval.approve_work_order(
                view.work_order, actor=actor, note=note,
                expected_version=int(version or 1)) if approved else \
                _approval.reject_work_order(
                    view.work_order, actor=actor, note=note,
                    expected_version=int(version or 1))
        except ValueError:
            return _empty_result(operation, job_id, "not_pending_approval",
                                 order_id=current_order_id, version=version)
        if not result.changed:
            return _empty_result(operation, job_id, result.reason,
                                 order_id=current_order_id, version=version)
        warnings: list[str] = list(validation_warnings)
        payload = _update_payload_decision(
            view.payload, result.work_order, actor=actor, note=note, at=at,
            status=(_approval.STATUS_APPROVED if approved
                    else _approval.STATUS_REJECTED))
        materialized: dict[str, Any] = {}
        if approved:
            try:
                materialized = _materialize_approved(
                    job_id, state, payload,
                    [row for row in _order_rows(payload,
                                                payload["work_order"])],
                    actor=actor, at=at, order_id=current_order_id,
                    order_version=int(version or 1))
            except Exception:
                # Materialization failures abort the transaction: nothing was
                # saved and no start claim is persisted.
                raise
            if materialized.get("frozen_glossary_version") is not None:
                wo = payload["work_order"]
                terms = dict(wo.get("strict_terms") or {})
                terms["frozen_glossary_version"] = materialized.get(
                    "frozen_glossary_version")
                terms["frozen_glossary_hash"] = materialized.get(
                    "frozen_glossary_hash")
                wo["strict_terms"] = terms
            attempt_id = "start-" + uuid.uuid4().hex
            payload["work_order"]["start_attempt_id"] = attempt_id
            payload["work_order"]["started_at"] = at
            payload["work_order"]["started_by"] = str(actor or "")[:120]
        else:
            # Reject does not touch strict terms, glossary or entity registry.
            payload["work_order"]["start_attempt_id"] = ""
            payload["work_order"]["started_version"] = None
            attempt_id = ""
        normalized = _approval_state.normalize_book_bible_approval(
            payload, warnings=warnings)
        if not isinstance(normalized, Mapping):
            return _empty_result(operation, job_id, "invalid_payload")
        _append_warnings(state, warnings)
        state[_approval_state.APPROVAL_KEY] = normalized
        # Save the approval decision and all materialized authorities exactly
        # once.  Any exception here leaves disk untouched and no claim starts.
        _record_human_action(
            state,
            action=_ACTION_APPROVED if approved else _ACTION_REJECTED,
            order_id=current_order_id, order_version=int(version or 1),
            proposal=computed_proposal, source=computed_source, actor=actor,
            at=at)
        _record_operation(
            state, job_id=job_id, operation=operation,
            permission=PERMISSION_NEEDS_CONFIRMATION, source=source,
            actor=str(actor or "user"),
            origin=f"{current_order_id}:v{version}")
        core.save_job_state(job_id, state)
        if approved:
            return {
                "operation": operation,
                "job_id": job_id,
                "changed": True,
                "start_allowed": True,
                "reason": "approved",
                "ok": True,
                "status": _approval.STATUS_APPROVED,
                "order_id": current_order_id,
                "version": version,
                "approved_version": version,
                "started_version": version,
                "start_attempt_id": attempt_id,
                "proposal_hash": computed_proposal,
                "source_signature": computed_source,
                "proposal_ids": list((normalized.get("work_order") or {}).get(
                    "proposal_ids") or []),
                "materialized": materialized,
                "frozen_glossary_version": materialized.get(
                    "frozen_glossary_version"),
                "frozen_glossary_hash": materialized.get(
                    "frozen_glossary_hash"),
                "conflicts": copy.deepcopy(
                    materialized.get("conflicts") or []),
                "work_order": copy.deepcopy(normalized.get("work_order") or {}),
                "warnings": list(warnings),
            }
        return {
            "operation": operation,
            "job_id": job_id,
            "changed": True,
            "start_allowed": False,
            "reason": "rejected",
            "ok": True,
            "status": _approval.STATUS_REJECTED,
            "order_id": current_order_id,
            "version": version,
            "proposal_hash": computed_proposal,
            "source_signature": computed_source,
            "proposal_ids": list((normalized.get("work_order") or {}).get(
                "proposal_ids") or []),
            "work_order": copy.deepcopy(normalized.get("work_order") or {}),
            "warnings": list(warnings),
        }


def approve_book_bible_approval(
    job_id: str,
    *,
    order_id: str = "",
    expected_version: Optional[int] = None,
    proposal_hash: str = "",
    source_signature: str = "",
    actor: str = "user",
    note: str = "",
    source: str = "gui",
    actor_type: str = "",
) -> dict[str, Any]:
    return _decision_common(
        str(job_id or ""), operation="approve_book_bible_approval",
        approved=True, order_id=order_id, expected_version=expected_version,
        proposal_hash_value=proposal_hash,
        source_signature_value=source_signature, actor=actor, note=note,
        source=source, actor_type=actor_type)


def reject_book_bible_approval(
    job_id: str,
    *,
    order_id: str = "",
    expected_version: Optional[int] = None,
    proposal_hash: str = "",
    source_signature: str = "",
    actor: str = "user",
    note: str = "",
    source: str = "gui",
    actor_type: str = "",
) -> dict[str, Any]:
    return _decision_common(
        str(job_id or ""), operation="reject_book_bible_approval",
        approved=False, order_id=order_id, expected_version=expected_version,
        proposal_hash_value=proposal_hash,
        source_signature_value=source_signature, actor=actor, note=note,
        source=source, actor_type=actor_type)
