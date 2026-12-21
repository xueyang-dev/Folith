"""Transactional Book Bible ripple commit coordinator (#944 §5 PR-C).

``preview_ripple_changes`` is a read-only preview built from the authoritative
task state (approved rules, occurrence records and candidate baselines).
``apply_book_bible_ripple`` re-reads everything under the task lock, rejects
stale global previews, skips protected/changed rows item by item, reuses the
candidate copy transaction with deferred downstream propagation, verifies the
changed rows, writes one atomic snapshot and only then performs TM/annotation
cleanup.  No new persisted field is introduced.
"""
from __future__ import annotations

import copy
from dataclasses import is_dataclass, replace as _dc_replace
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import pickle
import re
import time
from typing import Any, Callable, Mapping, Optional, Sequence

from folith import annotation_staging as _annotation_staging
from folith import book_bible_batch_plan as _batch_plan
from folith import book_bible_guard as _guard
from folith import book_bible_occurrences as _occurrences
from folith import book_bible_ripple as _ripple
from folith import book_bible_rules as _rules
from folith import book_bible_runtime as _runtime
from folith import operation_log as _operation_log
from folith import translation_candidates as _cand
from folith.engine import candidates as _engine_candidates
from folith.engine import glossary_ops as _glossary_ops
from folith.engine._link import core as _c
from folith.engine.locks import _serialized_job_mutation

__all__ = [
    "OPERATION_APPLY_BOOK_BIBLE_RIPPLE",
    "apply_book_bible_ripple",
    "compensate_book_bible_ripple_cleanup",
    "compensate_post_save_cleanup",
    "preview_ripple_changes",
    "recover_book_bible_ripple_cleanup",
    "retry_book_bible_ripple_cleanup",
    "retry_post_save_cleanup",
]

OPERATION_APPLY_BOOK_BIBLE_RIPPLE = "apply_book_bible_ripple"
_REASON_STALE = "规则或证据已变化，请重新查看涟漪预览（含审批版本）"


# ---------------------------------------------------------------------------
# small pure helpers
# ---------------------------------------------------------------------------

def _canonical(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Mapping):
        return {str(key): _canonical(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_canonical(item) for item in value]
    if isinstance(value, (set, frozenset)):
        items = [_canonical(item) for item in value]
        return sorted(items, key=_stable)
    if is_dataclass(value) and not isinstance(value, type):
        return {
            name: _canonical(getattr(value, name, None))
            for name in sorted(value.__dataclass_fields__)
        }
    if hasattr(value, "to_dict") and callable(value.to_dict):
        try:
            return _canonical(value.to_dict())
        except Exception:  # noqa: BLE001
            pass
    return str(value)


def _stable(value: Any) -> str:
    return json.dumps(_canonical(value), ensure_ascii=False,
                      sort_keys=True, separators=(",", ":"))


def _digest(value: Any) -> str:
    return hashlib.sha256(_stable(value).encode("utf-8")).hexdigest()


def _normalize_scope(value: Any) -> Any:
    if isinstance(value, str):
        text = value.strip()
        match = re.fullmatch(r"from_chapter\s*[:=]\s*(\d+)", text, re.I)
        if match:
            return _rules.RuleScope(from_chapter=int(match.group(1)))
        match = re.fullmatch(r"through_chapter\s*[:=]\s*(\d+)", text, re.I)
        if match:
            return _rules.RuleScope(through_chapter=int(match.group(1)))
    return value


def _normalize_rule_input(value: Any) -> Any:
    if isinstance(value, Mapping):
        normalized = dict(value)
        if "id" not in normalized and normalized.get("rule_id") is not None:
            normalized["id"] = normalized.get("rule_id")
        if "scope" in normalized:
            normalized["scope"] = _normalize_scope(normalized["scope"])
        if isinstance(normalized.get("exceptions"), (list, tuple)):
            exceptions = []
            for item in normalized["exceptions"]:
                if isinstance(item, Mapping):
                    entry = dict(item)
                    if "scope" in entry:
                        entry["scope"] = _normalize_scope(entry["scope"])
                    exceptions.append(entry)
                else:
                    exceptions.append(item)
            normalized["exceptions"] = exceptions
        for key in ("rules", "address_rules", "relations", "relation_facts",
                    "hard_constraints", "constraints"):
            if isinstance(normalized.get(key), (list, tuple)):
                normalized[key] = [_normalize_rule_input(item)
                                   for item in normalized[key]]
        return normalized
    if isinstance(value, (list, tuple)):
        return [_normalize_rule_input(item) for item in value]
    return value


def _coerce_rules(value: Any) -> Any:
    if isinstance(value, (_rules.RuleSet, _rules.AddressRule,
                          _rules.RelationFact, _rules.HardConstraint)):
        return _rules._coerce_rule_set(value)
    try:
        return _rules._coerce_rule_set(_normalize_rule_input(value))
    except (TypeError, ValueError):
        return _rules._coerce_rule_set(value)


def _rule_set_fingerprint(rules: Any) -> str:
    rule_set = _coerce_rules(rules)
    payload = {
        "rules": sorted([_canonical(item.to_dict()) for item in rule_set.rules],
                        key=_stable),
        "relations": sorted([_canonical(item.to_dict())
                             for item in rule_set.relations], key=_stable),
        "hard_constraints": sorted([_canonical(item.to_dict())
                                    for item in rule_set.hard_constraints],
                                   key=_stable),
    }
    return _digest(payload)


def _occurrence_view(item: Any) -> Any:
    if isinstance(item, Mapping):
        return _canonical(dict(item))
    if is_dataclass(item) and not isinstance(item, type):
        view = {
            name: getattr(item, name, None)
            for name in sorted(item.__dataclass_fields__)
        }
        return _canonical(view)
    fields = {}
    for name in ("segment_uid", "start", "end", "surface", "candidate_ids",
                 "entity_id", "usage", "status", "evidence", "speaker",
                 "addressee", "chapter", "paragraph", "occurrence_index",
                 "id", "occurrence_id"):
        if hasattr(item, name):
            fields[name] = getattr(item, name)
    return _canonical(fields or item)


def _occurrences_fingerprint(occurrences: Any) -> str:
    if occurrences is None:
        raw: list[Any] = []
    elif isinstance(occurrences, (Mapping, str, bytes)):
        raw = [occurrences]
    else:
        raw = list(occurrences)
    views = sorted([_occurrence_view(item) for item in raw], key=_stable)
    return _digest({"occurrences": views})


def _approval_fingerprint(approval: Any) -> str:
    if approval is None:
        return ""
    return _digest(approval)


def _approval_binding(approval: Mapping[str, Any]) -> tuple[
        bool, str, set[str], dict[str, str]]:
    proposal_status: dict[str, str] = {}
    proposals = approval.get("proposals")
    if isinstance(proposals, Sequence) and not isinstance(
            proposals, (str, bytes)):
        for row in proposals:
            if not isinstance(row, Mapping):
                continue
            pid = str(row.get("proposal_id") or row.get("id") or "").strip()
            if pid:
                proposal_status[pid] = str(
                    row.get("status") or "proposed").strip().casefold()
    work_order = approval.get("work_order")
    if not isinstance(work_order, Mapping):
        return False, "", set(), proposal_status
    order_id = str(work_order.get("order_id")
                   or work_order.get("id") or "").strip()
    status = str(work_order.get("status") or "").strip().casefold()
    versions: set[str] = set()

    def add_version(value: Any) -> None:
        if value is None or isinstance(value, bool):
            return
        text = str(value).strip()
        if not text:
            return
        try:
            versions.add(str(int(text)))
        except (TypeError, ValueError):
            versions.add(text)

    approved_version = work_order.get("approved_version")
    if status == "approved":
        add_version(approved_version if approved_version is not None
                    else work_order.get("version", 1))
    elif approved_version is not None and status != "rejected":
        add_version(approved_version)
    return True, order_id, versions, proposal_status


def _approved_rule_rows(state: Mapping[str, Any]) -> list[dict[str, Any]]:
    payload = state.get("book_bible_approval")
    if not isinstance(payload, Mapping):
        return []
    schema = payload.get("schema_version")
    if schema is not None and not isinstance(schema, bool):
        try:
            if int(schema) > 1:
                return []
        except (TypeError, ValueError):
            pass
    has_work_order, order_id, versions, proposal_status = \
        _approval_binding(payload)
    if has_work_order and not versions:
        return []
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()

    def allowed(row: Mapping[str, Any]) -> bool:
        if str(row.get("status") or "").strip().casefold() != "approved":
            return False
        if has_work_order and not versions:
            return False
        rule_order = str(row.get("order_id")
                         or row.get("work_order_id") or "").strip()
        if has_work_order and rule_order and order_id \
                and rule_order != order_id:
            return False
        rule_version = row.get("order_version")
        if versions and rule_version is not None \
                and not isinstance(rule_version, bool):
            token = str(rule_version).strip()
            try:
                token = str(int(token))
            except (TypeError, ValueError):
                pass
            if token not in versions:
                return False
        source_pid = str(row.get("source_proposal_id")
                         or row.get("proposal_id") or "").strip()
        if source_pid:
            status = proposal_status.get(source_pid)
            if status is not None and status != "approved":
                return False
        return True

    raw_rows = payload.get("approved_rules") or []
    if isinstance(raw_rows, Mapping):
        raw_rows = [raw_rows]
    if isinstance(raw_rows, Sequence) and not isinstance(
            raw_rows, (str, bytes)):
        for raw in raw_rows:
            if not isinstance(raw, Mapping) or not allowed(raw):
                continue
            row = copy.deepcopy(dict(raw))
            rule_id = str(row.get("rule_id") or row.get("id") or "").strip()
            if rule_id:
                if rule_id in seen:
                    continue
                seen.add(rule_id)
            rows.append(row)

    represented = {
        str(row.get("source_proposal_id") or row.get("proposal_id")
            or row.get("rule_id") or row.get("id") or "").strip()
        for row in rows
    }
    proposals = payload.get("proposals")
    if isinstance(proposals, Sequence) and not isinstance(
            proposals, (str, bytes)):
        for proposal in proposals:
            if not isinstance(proposal, Mapping):
                continue
            pid = str(proposal.get("proposal_id")
                      or proposal.get("id") or "").strip()
            if not pid or pid in represented:
                continue
            if str(proposal.get("status") or "").strip().casefold() != "approved":
                continue
            if has_work_order and not allowed(proposal):
                continue
            kind = str(proposal.get("kind")
                       or proposal.get("proposal_kind") or "").strip().casefold()
            base = {
                "rule_id": pid,
                "status": "approved",
                "version": proposal.get("version", 1),
                "source": proposal.get("source"),
                "aliases": list(proposal.get("aliases") or ()),
                "speaker": proposal.get("speaker"),
                "addressee": (proposal.get("addressee")
                              or proposal.get("object")),
                "relation": (proposal.get("relation")
                             or proposal.get("relation_key")),
                "usage": proposal.get("usage"),
                "scope": proposal.get("scope"),
                "exceptions": list(proposal.get("exceptions") or ()),
                "source_proposal_id": pid,
                "source_segment": proposal.get("source_segment"),
                "evidence": copy.deepcopy(list(proposal.get("evidence") or ())),
                "order_id": proposal.get("order_id", ""),
                "order_version": proposal.get("order_version"),
            }
            if kind == "address_rule":
                base["kind"] = "address_rule"
                base["rendering"] = (proposal.get("target")
                                     or proposal.get("rendering"))
                rows.append(base)
                represented.add(pid)
            elif kind == "relation":
                base["kind"] = "relation"
                base["subject"] = proposal.get("source")
                base["object"] = (proposal.get("addressee")
                                  or proposal.get("object")
                                  or proposal.get("target"))
                base["quote"] = ""
                rows.append(base)
                represented.add(pid)
    return rows


def _rule_from_record(record: Mapping[str, Any], state: Mapping[str, Any]) -> Any:
    if str(record.get("status") or "").strip().casefold() != "approved":
        return None
    scope_raw = record.get("scope")
    try:
        scope = _runtime._coerce_scope(scope_raw, state)
    except Exception:  # noqa: BLE001
        try:
            scope = _rules.RuleScope.coerce(scope_raw)
        except Exception:  # noqa: BLE001
            scope = None
    if scope is None:
        return None
    rule_id = str(record.get("rule_id") or record.get("id") or "").strip()
    version = record.get("version", 1)
    source_segment = (record.get("source_segment")
                      if record.get("source_segment") is not None
                      else record.get("segment"))
    kind = str(record.get("kind") or "").strip().casefold()
    rendering = str(record.get("rendering") or record.get("target")
                    or record.get("preferred_target") or "").strip()
    has_relation = (("subject" in record or "person_a" in record)
                    and ("object" in record or "person_b" in record)
                    and not rendering)
    if kind in {"relation", "relation_fact", "relationfact", "fact"} \
            or has_relation:
        subject = str(record.get("subject") or record.get("person_a")
                      or "").strip()
        obj = str(record.get("object") or record.get("person_b") or "").strip()
        relation = str(record.get("relation") or record.get("relation_key")
                       or "").strip()
        if not subject or not obj or not relation:
            return None
        quote = str(record.get("quote") or "").strip()
        if not quote:
            for ev in record.get("evidence") or ():
                if isinstance(ev, Mapping) and ev.get("quote"):
                    quote = str(ev.get("quote") or "")[:500]
                    break
        try:
            return _rules.RelationFact(
                subject=subject, object=obj, relation=relation,
                relation_key=record.get("relation_key"), status="approved",
                version=version, scope=scope, segment=source_segment,
                quote=quote, hard=bool(record.get("hard", False)),
                id=rule_id or None)
        except Exception:  # noqa: BLE001
            return None
    forbidden = record.get("forbidden")
    if kind in {"hard_constraint", "hardconstraint", "constraint"} or (
            forbidden and not rendering):
        try:
            return _rules.HardConstraint(
                id=rule_id or None, status="approved", version=version,
                speaker=record.get("speaker"),
                addressee=(record.get("addressee") or record.get("object")),
                usage=record.get("usage"), relation=record.get("relation"),
                scope=scope, rendering=rendering or None,
                forbidden=forbidden,
                exceptions=record.get("exceptions") or (),
                source_segment=source_segment,
                reason=str(record.get("reason") or "")[:500])
        except Exception:  # noqa: BLE001
            return None
    if not rendering:
        return None
    try:
        return _rules.AddressRule(
            id=rule_id or None, status="approved", version=version,
            addressee=(record.get("addressee") or record.get("object")),
            speaker=record.get("speaker"), usage=record.get("usage"),
            relation=record.get("relation"),
            relation_key=record.get("relation_key"), scope=scope,
            rendering=rendering,
            exceptions=record.get("exceptions") or (),
            source_segment=source_segment)
    except Exception:  # noqa: BLE001
        return None


def _state_rule_set(state: Mapping[str, Any]) -> Any:
    rules: list[Any] = []
    relations: list[Any] = []
    hard: list[Any] = []
    seen: set[tuple[str, str]] = set()
    try:
        runtime_set = _runtime.derive_runtime(state).rule_set
    except Exception:  # noqa: BLE001
        runtime_set = _rules.RuleSet()
    for bucket, target in (
            (runtime_set.rules, rules),
            (runtime_set.relations, relations),
            (runtime_set.hard_constraints, hard)):
        for item in bucket:
            key = (type(item).__name__, str(getattr(item, "id", "")))
            if key in seen:
                continue
            seen.add(key)
            target.append(item)
    for record in _approved_rule_rows(state):
        rule = _rule_from_record(record, state)
        if rule is None:
            continue
        key = (type(rule).__name__, str(getattr(rule, "id", "")))
        if key in seen:
            continue
        seen.add(key)
        if isinstance(rule, _rules.AddressRule):
            rules.append(rule)
        elif isinstance(rule, _rules.RelationFact):
            relations.append(rule)
        elif isinstance(rule, _rules.HardConstraint):
            hard.append(rule)
    return _rules.RuleSet(
        rules=tuple(rules), relations=tuple(relations),
        hard_constraints=tuple(hard))


def _chapter_for_segment(state: Mapping[str, Any], index: int) -> Any:
    try:
        return _runtime._chapter_for_segment(state, index)
    except Exception:  # noqa: BLE001
        return None


def _state_segments(
    state: Mapping[str, Any],
    *,
    job_id: str = "",
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]],
           dict[str, dict[str, Any]], dict[str, int]]:
    pairs = state.get("pairs") if isinstance(state.get("pairs"), list) else []
    paras = state.get("paras") if isinstance(state.get("paras"), list) else []
    segments: dict[str, dict[str, Any]] = {}
    translations: dict[str, dict[str, Any]] = {}
    baselines: dict[str, dict[str, Any]] = {}
    index_by_uid: dict[str, int] = {}
    profile = state.get("document_profile")
    has_chapters = bool(
        (isinstance(profile, Mapping) and profile.get("sections"))
        or state.get("section_digests") or state.get("sections"))
    if pairs:
        for index, pair in enumerate(pairs):
            if not isinstance(pair, Mapping):
                continue
            uid = str(pair.get("segment_uid") or pair.get("uid")
                      or pair.get("segment_id") or "").strip()
            if not uid:
                uid = (f"seg-{job_id}-{index:04d}" if job_id
                       else str(index))
            source = str(pair.get("source") or "")
            if not source and index < len(paras):
                source = str(paras[index] or "")
            chapter = (_chapter_for_segment(state, index)
                       if has_chapters else None)
            segment = {
                "segment_uid": uid, "source": source,
                "paragraph": index, "segment_index": index,
            }
            if chapter is not None:
                segment["chapter"] = chapter
            segments[uid] = segment
            pair_map = dict(pair)
            pair_map["segment_uid"] = uid
            pair_map.setdefault("source", source)
            pair_map["paragraph"] = index
            pair_map["segment_index"] = index
            if chapter is not None:
                pair_map["chapter"] = chapter
            translations[uid] = pair_map
            baselines[uid] = _cand.pair_signature(pair)
            index_by_uid[uid] = index
    elif paras:
        for index, source in enumerate(paras):
            uid = str(index)
            chapter = (_chapter_for_segment(state, index)
                       if has_chapters else None)
            segment = {
                "segment_uid": uid, "source": str(source or ""),
                "paragraph": index, "segment_index": index,
            }
            if chapter is not None:
                segment["chapter"] = chapter
            segments[uid] = segment
            translations[uid] = {
                "segment_uid": uid, "source": str(source or ""),
                "target": "", "paragraph": index, "segment_index": index,
            }
            index_by_uid[uid] = index
    return segments, translations, baselines, index_by_uid


def _state_explicit_occurrences(state: Mapping[str, Any]) -> Optional[list[Any]]:
    for key in ("book_bible_occurrences", "occurrences"):
        raw = state.get(key)
        if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
            return copy.deepcopy(list(raw))
    return None


def _derive_occurrences(state: Mapping[str, Any], *,
                        job_id: str = "") -> list[Any]:
    segments, _, _, _ = _state_segments(state, job_id=job_id)
    if not segments:
        return []
    source_map = {uid: str(item.get("source") or "")
                  for uid, item in segments.items()}
    entities: list[Any] = []
    try:
        entities.extend(_runtime.derive_runtime(state).entities)
    except Exception:  # noqa: BLE001
        pass
    existing_forms = {
        form.casefold() for entity in entities
        for form in getattr(entity, "match_forms", lambda: ())()
    }
    role_by_form: dict[str, list[tuple[str, str, str]]] = {}
    for record in _approved_rule_rows(state):
        kind = str(record.get("kind") or "").strip().casefold()
        if kind in {"relation", "relation_fact", "hard_constraint"}:
            continue
        addressee = str(record.get("addressee") or record.get("object")
                        or record.get("person") or "").strip()
        if not addressee:
            continue
        speaker = str(record.get("speaker") or "").strip()
        usage = str(record.get("usage") or "").strip()
        role = (speaker, addressee, usage)
        forms = [addressee, record.get("source"),
                 *(record.get("aliases") or ())]
        for form in forms:
            text = str(form or "").strip().casefold()
            if text:
                bucket = role_by_form.setdefault(text, [])
                if role not in bucket:
                    bucket.append(role)
        if addressee.casefold() not in existing_forms:
            entities.append(_occurrences.Entity(
                id=addressee, entity_type="person",
                aliases=tuple(dict.fromkeys(
                    str(form).strip() for form in forms
                    if str(form or "").strip())), source=addressee))
            existing_forms.add(addressee.casefold())
    if not entities:
        return []
    recalled = _occurrences.recall_occurrences(source_map, entities)
    output: list[Any] = []
    for occurrence in recalled:
        roles: list[tuple[str, str, str]] = []
        lookup = {occurrence.surface.casefold(),
                  *(str(cid).casefold() for cid in occurrence.candidate_ids)}
        for entity in entities:
            if str(getattr(entity, "id", "")) in occurrence.candidate_ids:
                lookup.update(form.casefold()
                              for form in entity.match_forms())
        for form in lookup:
            for role in role_by_form.get(form, ()):
                if role not in roles:
                    roles.append(role)
        if len(roles) == 1:
            speaker, addressee, usage = roles[0]
            uid = occurrence.segment_uid
            meta = segments.get(uid) or {}
            index = meta.get("segment_index")
            role_evidence = {
                "kind": "approved_book_bible_rule",
                "segment_uid": uid,
                "segment_index": index,
                "speaker": speaker,
                "addressee": addressee,
                "usage": usage,
                "chapter": meta.get("chapter"),
                "paragraph": index,
            }
            output.append(_dc_replace(
                occurrence, usage=usage or occurrence.usage,
                status="confirmed",
                evidence=tuple(occurrence.evidence) + (role_evidence,)))
        else:
            output.append(occurrence)
    return output


def _findings_by_uid(
    state: Mapping[str, Any],
    index_by_uid: Mapping[str, int],
    baselines: Mapping[str, Any],
    findings: Any = None,
) -> dict[str, list[str]]:
    result: dict[str, list[str]] = {uid: [] for uid in index_by_uid}
    reverse_index = {index: uid for uid, index in index_by_uid.items()}
    raw = findings if findings is not None else state.get("findings") or []
    if isinstance(raw, Mapping):
        for key, values in raw.items():
            uid = str(key)
            if uid not in result:
                continue
            items = values if isinstance(values, (list, tuple, set)) \
                and not isinstance(values, (str, bytes)) else [values]
            for item in items:
                fid = str(item.get("finding_id") if isinstance(item, Mapping)
                          else item or "").strip()
                if fid and fid not in result[uid]:
                    result[uid].append(fid)
        return result
    for item in raw or ():
        if not isinstance(item, Mapping):
            continue
        fid = str(item.get("finding_id") or item.get("issue_id")
                  or item.get("id") or item.get("triage_key") or "").strip()
        if not fid:
            continue
        uid = str(item.get("segment_uid") or item.get("uid") or "").strip()
        if not uid:
            idx = item.get("segment_index", item.get("index"))
            if isinstance(idx, int) and not isinstance(idx, bool):
                uid = reverse_index.get(idx, "")
        if not uid or uid not in result:
            continue
        expected_baseline = (item.get("baseline") or item.get("pair_signature")
                             or item.get("current_baseline"))
        if isinstance(expected_baseline, Mapping) and uid in baselines:
            expected = _canonical(expected_baseline)
            current = _canonical(baselines[uid])
            if any(key in expected and expected[key] != current.get(key)
                   for key in expected):
                continue
        if fid not in result[uid]:
            result[uid].append(fid)
    return result


def _row_finding_ids(row: Mapping[str, Any]) -> list[str]:
    raw = row.get("finding_ids") or row.get("issue_ids") or []
    if isinstance(raw, str):
        return [raw] if raw else []
    output: list[str] = []
    for item in raw:
        text = str(item or "").strip()
        if text and text not in output:
            output.append(text)
    return output


# ---------------------------------------------------------------------------
# read-only preview
# ---------------------------------------------------------------------------

def preview_ripple_changes(
    job_id: str,
    *,
    rule_input: Any = None,
    occurrences: Any = None,
    old_rules: Any = None,
    new_rules: Any = None,
    actor: str = "user",
    state: Optional[Mapping[str, Any]] = None,
    findings: Any = None,
    segments: Any = None,
    translations: Any = None,
) -> dict[str, Any]:
    """Build the deterministic read-only preview row contract.

    Never writes the task or creates candidates.  Rules and occurrence records
    are read from the state when not supplied; approval rules are read only
    when approved and bound to the approved work-order version.
    """
    if state is None:
        state = _c.load_job_state(job_id)
    if not isinstance(state, Mapping):
        raise ValueError(f"找不到任务 {job_id}")
    segments_map, translations_map, baselines, index_by_uid = \
        _state_segments(state, job_id=job_id)
    segments_arg = segments if segments is not None else segments_map
    translations_arg = translations if translations is not None else translations_map
    current_rules = _state_rule_set(state)
    old = _coerce_rules(old_rules) if old_rules is not None else current_rules
    if new_rules is not None:
        new = _coerce_rules(new_rules)
    elif rule_input is not None:
        new = _coerce_rules(rule_input)
    elif old_rules is not None:
        new = current_rules
    else:
        new = old
    if occurrences is None:
        occurrences = _state_explicit_occurrences(state)
        if occurrences is None:
            occurrences = _derive_occurrences(state, job_id=job_id)
    occurrence_list = (list(occurrences) if not isinstance(
        occurrences, (Mapping, str, bytes)) else [occurrences])
    # Old tasks have no stored UID yet; map index-style occurrence UIDs to the
    # deterministic UID convention apply will assign (`seg-<job>-<index>`).
    reverse_index_by_uid = {index: uid for uid, index in index_by_uid.items()}
    normalized_occurrences: list[Any] = []
    for raw in occurrence_list:
        if isinstance(raw, Mapping):
            item = dict(raw)
            occ_uid = str(item.get("segment_uid") or item.get("uid")
                          or item.get("segment_id") or "").strip()
            occ_index = item.get("segment_index", item.get("paragraph"))
            if (not occ_uid or occ_uid not in segments_map) and len(segments_map) == 1:
                item["segment_uid"] = next(iter(segments_map))
            elif occ_uid and occ_uid not in segments_map and occ_uid.isdigit() \
                    and int(occ_uid) in reverse_index_by_uid:
                item["segment_uid"] = reverse_index_by_uid[int(occ_uid)]
            elif not occ_uid and isinstance(occ_index, int) \
                    and not isinstance(occ_index, bool) \
                    and occ_index in reverse_index_by_uid:
                item["segment_uid"] = reverse_index_by_uid[occ_index]
            normalized_occurrences.append(item)
        else:
            normalized_occurrences.append(raw)
    occurrence_list = normalized_occurrences
    finding_map = _findings_by_uid(
        state, index_by_uid, baselines, findings)
    preview = _ripple.preview_ripple(
        segments_arg, old, new, occurrence_list, translations_arg)
    baseline_by_uid = dict(baselines)
    segment_index_by_uid = dict(index_by_uid)
    pair_by_uid: dict[str, Mapping[str, Any]] = {}
    pairs = state.get("pairs") if isinstance(state.get("pairs"), list) else []
    for uid, index in index_by_uid.items():
        if 0 <= index < len(pairs) and isinstance(pairs[index], Mapping):
            pair_by_uid[uid] = pairs[index]
    diffs_by_uid = {diff.segment_uid: diff for diff in preview.diffs}
    items_by_uid: dict[str, list[Any]] = {}
    for item in preview.applicable:
        items_by_uid.setdefault(item.segment_uid, []).append(item)
    rows: list[dict[str, Any]] = []
    for uid, items in items_by_uid.items():
        diff = diffs_by_uid.get(uid)
        if diff is None and items:
            continue
        first = items[0]
        pair = pair_by_uid.get(uid) or {}
        index = segment_index_by_uid.get(uid)
        if index is None:
            # Synthetic segment input: derive an index from the available map.
            index = len(rows)
        chapter = None
        try:
            chapter = _runtime._chapter_for_segment(state, index) \
                if isinstance(index, int) else None
        except Exception:  # noqa: BLE001
            chapter = None
        baseline = baseline_by_uid.get(uid)
        if baseline is None and pair:
            baseline = _cand.pair_signature(pair)
        findings_ids = list(finding_map.get(uid, ()))
        occurrences_view = [item.to_dict() for item in items]
        row: dict[str, Any] = {
            "category": "applicable",
            "segment_uid": uid,
            "segment_index": index,
            "baseline": dict(baseline) if isinstance(baseline, Mapping) else None,
            "before": diff.before if diff is not None else str(
                pair.get("target") or ""),
            "after": diff.after if diff is not None else (
                first.new_target_text or ""),
            "changed": (diff.before != diff.after) if diff is not None else True,
            "edits": [edit.to_dict() for edit in (diff.edits if diff else [])],
            "target_spans": sorted(
                [[edit.target_start, edit.target_end]
                 for edit in (diff.edits if diff else [])]),
            "occurrences": occurrences_view,
            "count": len(items),
            "surface": first.surface,
            "start": first.start,
            "end": first.end,
            "speaker": first.speaker,
            "addressee": first.addressee,
            "usage": first.usage,
            "chapter": chapter,
            "paragraph": index,
            "occurrence_index": first.occurrence_index,
            "old_decision": first.old_decision,
            "new_decision": first.new_decision,
            "old_rule_id": first.old_rule_id,
            "new_rule_id": first.new_rule_id,
            "old_scope_level": first.old_scope_level,
            "new_scope_level": first.new_scope_level,
            "reason": first.reason,
            "detail": first.detail,
            "finding_ids": findings_ids,
            "issue_ids": list(findings_ids),
            "status": "applicable",
            "selected": True,
        }
        rows.append(row)
    rows.sort(key=lambda item: (
        item.get("segment_index") if isinstance(item.get("segment_index"), int)
        else 10**9,
        str(item.get("segment_uid") or "")))

    categories = {
        name: [item.to_dict() for item in getattr(preview, name)]
        for name in _ripple.CATEGORIES
    }
    current_rules_fp = _rule_set_fingerprint(current_rules)
    old_rules_fp = _rule_set_fingerprint(old)
    new_rules_fp = _rule_set_fingerprint(new)
    evidence_fp = _occurrences_fingerprint(occurrence_list)
    approval_fp = _approval_fingerprint(state.get("book_bible_approval"))
    tier = _guard.TIER_SEGMENT
    try:
        tier = _guard.assess_impact(
            rows, state=state,
            document_profile=state.get("document_profile") or None).tier
    except Exception:  # noqa: BLE001
        pass
    payload = {
        "old_rules_fingerprint": old_rules_fp,
        "new_rules_fingerprint": new_rules_fp,
        "current_rules_fingerprint": current_rules_fp,
        "rules_fingerprint": new_rules_fp,
        "rule_fingerprint": new_rules_fp,
        "evidence_fingerprint": evidence_fp,
        "approval_fingerprint": approval_fp,
        "rows": rows,
        "categories": categories,
    }
    preview_id = "rb-" + _digest(payload)[:16]
    return {
        "preview_id": preview_id,
        "schema_version": 1,
        "document_type": "book_bible_ripple_preview",
        "tier": tier,
        "rules_fingerprint": new_rules_fp,
        "rule_fingerprint": new_rules_fp,
        "old_rules_fingerprint": old_rules_fp,
        "new_rules_fingerprint": new_rules_fp,
        "current_rules_fingerprint": current_rules_fp,
        "evidence_fingerprint": evidence_fp,
        "approval_fingerprint": approval_fp,
        "baselines": {uid: dict(value) for uid, value in baselines.items()},
        "rows": rows,
        "applicable": rows,
        "categories": categories,
        "diffs": [diff.to_dict() for diff in preview.diffs],
        "occurrences": copy.deepcopy(occurrence_list),
    }


# ---------------------------------------------------------------------------
# apply transaction
# ---------------------------------------------------------------------------

def _normalize_preview(preview: Any) -> dict[str, Any]:
    if isinstance(preview, Mapping):
        data = dict(preview)
    elif hasattr(preview, "to_dict") and callable(preview.to_dict):
        data = dict(preview.to_dict())
    elif hasattr(preview, "rows") or hasattr(preview, "applicable"):
        data = {
            "rows": copy.deepcopy(list(getattr(preview, "rows", None)
                                       or getattr(preview, "applicable", ()))),
            "tier": getattr(preview, "tier", _guard.TIER_SEGMENT),
        }
    else:
        raise ValueError("无效的全书涟漪预览")
    rows = data.get("rows")
    if rows is None:
        rows = data.get("applicable")
    if rows is None:
        rows = data.get("changes")
    if rows is None:
        rows = []
    data["rows"] = [dict(row) if isinstance(row, Mapping) else row
                    for row in rows or ()]
    data["preview_id"] = str(data.get("preview_id")
                             or data.get("id") or "").strip() or (
        "rb-" + _digest(data)[:16])
    return data


def _check_global_freshness(preview: Mapping[str, Any],
                            state: Mapping[str, Any], *,
                            current_rules: Any = None,
                            current_rules_fp: str = "") -> None:
    if current_rules is None:
        current_rules = _state_rule_set(state)
    if not current_rules_fp:
        current_rules_fp = _rule_set_fingerprint(current_rules)
    preview_rules_fp = (preview.get("rules_fingerprint")
                        or preview.get("rule_fingerprint"))
    if "current_rules_fingerprint" in preview:
        expected = preview.get("current_rules_fingerprint")
        if expected is not None and str(expected) != current_rules_fp:
            raise ValueError(_REASON_STALE)
    elif preview_rules_fp and (
            current_rules.rules or current_rules.relations
            or current_rules.hard_constraints
            or state.get("book_bible_approval")):
        if str(preview_rules_fp) != current_rules_fp:
            raise ValueError(_REASON_STALE)
    if "approval_fingerprint" in preview:
        expected = preview.get("approval_fingerprint")
        if expected is not None \
                and str(expected) != _approval_fingerprint(
                    state.get("book_bible_approval")):
            raise ValueError(_REASON_STALE)
    if "evidence_fingerprint" in preview:
        state_occ = _state_explicit_occurrences(state)
        if state_occ is not None:
            expected = preview.get("evidence_fingerprint")
            if expected is not None \
                    and str(expected) != _occurrences_fingerprint(state_occ):
                raise ValueError(_REASON_STALE)


def _decision_resolver(
    state: Mapping[str, Any],
    rules: Any,
    preview: Mapping[str, Any],
    index_by_uid: Mapping[str, int],
) -> Optional[Callable[[Mapping[str, Any], Mapping[str, Any]], Any]]:
    if not rules.rules and not rules.relations and not rules.hard_constraints:
        return None
    occurrence_by_uid: dict[str, list[Mapping[str, Any]]] = {}
    for item in preview.get("occurrences") or ():
        if isinstance(item, Mapping):
            uid = str(item.get("segment_uid") or item.get("uid") or "")
            if uid:
                occurrence_by_uid.setdefault(uid, []).append(item)

    def row_context(row: Mapping[str, Any]) -> Optional[dict[str, Any]]:
        uid = str(row.get("segment_uid") or row.get("uid") or "")
        index = row.get("segment_index", row.get("index"))
        if not isinstance(index, int) or isinstance(index, bool):
            index = index_by_uid.get(uid)
        speaker = row.get("speaker")
        addressee = row.get("addressee")
        usage = row.get("usage")
        start = row.get("start", row.get("source_start"))
        chapter = row.get("chapter")
        paragraph = row.get("paragraph")
        occurrence_index = row.get("occurrence_index")
        occurrences = row.get("occurrences") or []
        if isinstance(occurrences, Sequence) and occurrences \
                and isinstance(occurrences[0], Mapping):
            first_occ = occurrences[0]
            speaker = speaker or first_occ.get("speaker")
            addressee = addressee or first_occ.get("addressee")
            usage = usage or first_occ.get("usage")
            start = start if start is not None else first_occ.get("start")
            chapter = chapter if chapter is not None else first_occ.get("chapter")
            paragraph = paragraph if paragraph is not None else first_occ.get("paragraph")
            occurrence_index = (occurrence_index
                                if occurrence_index is not None
                                else first_occ.get("occurrence_index"))
        if (speaker is None or addressee is None or usage is None) \
                and uid in occurrence_by_uid:
            for occ in occurrence_by_uid[uid]:
                if row.get("surface") and occ.get("surface") \
                        and str(occ.get("surface")) != str(row.get("surface")):
                    continue
                speaker = speaker or occ.get("speaker")
                addressee = addressee or occ.get("addressee")
                usage = usage or occ.get("usage")
                start = start if start is not None else occ.get("start")
                chapter = chapter if chapter is not None else occ.get("chapter")
                paragraph = paragraph if paragraph is not None else occ.get("paragraph")
                occurrence_index = (occurrence_index
                                    if occurrence_index is not None
                                    else occ.get("occurrence_index"))
                break
        if speaker is None or addressee is None or usage is None:
            # Only attempt when the row explicitly carries decision/role
            # metadata; synthetic previews without role fields stay compatible.
            if not any(key in row for key in ("speaker", "addressee", "usage",
                                               "new_decision", "old_decision")):
                return None
            return None
        if paragraph is None:
            paragraph = index
        return {
            "speaker": speaker, "addressee": addressee, "usage": usage,
            "chapter": chapter, "paragraph": paragraph,
            "occurrence": occurrence_index if occurrence_index is not None else 0,
            "offset": start if isinstance(start, int) else 0,
        }

    def resolve(row: Mapping[str, Any], pair: Mapping[str, Any]) -> Any:
        info = row_context(row)
        if info is None:
            return None
        try:
            position = _rules.SegmentPos(
                chapter=info["chapter"], paragraph=info["paragraph"],
                occurrence=info["occurrence"], offset=info["offset"])
            resolution = _rules.resolve(
                rules, info["speaker"], info["addressee"],
                info["usage"], position)
        except Exception:  # noqa: BLE001
            return None
        if resolution.status == "resolved":
            return resolution.rendering
        return ""

    return resolve


def _finding_key(finding: Mapping[str, Any]) -> Any:
    try:
        issue_id = _guard.issue_id_of(finding)
    except Exception:  # noqa: BLE001
        issue_id = str(finding.get("finding_id") or finding.get("id") or "")
    return (
        str(issue_id or ""),
        str(finding.get("type") or ""),
        finding.get("segment_index"),
        str(finding.get("invariant_code") or ""),
        str(finding.get("reason") or ""),
    )


def _unresolved_finding_keys(state: Mapping[str, Any]) -> set[Any]:
    return {
        _finding_key(finding) for finding in state.get("findings") or []
        if isinstance(finding, Mapping) and not finding.get("resolved")
    }


def _remove_human_action(state: dict[str, Any], finding_id: str,
                         action: str = "candidate_adopted") -> None:
    actions = state.get("human_actions")
    if not isinstance(actions, list):
        return
    state["human_actions"] = [
        item for item in actions
        if not (isinstance(item, Mapping)
                and str(item.get("finding_id") or "") == finding_id
                and str(item.get("action") or "") in {
                    action, "candidate_adopted_unchanged"})
    ]


def _rollback_row(
    working: dict[str, Any],
    uid: str,
    index: int,
    pair_before: Mapping[str, Any],
    candidate_id: str,
    before_findings: Sequence[Mapping[str, Any]],
    actor: str,
) -> None:
    pairs = working.get("pairs") or []
    if 0 <= index < len(pairs):
        pair = pairs[index]
        if isinstance(pair, dict):
            pair.clear()
            pair.update(copy.deepcopy(dict(pair_before)))
        else:
            pairs[index] = copy.deepcopy(dict(pair_before))
    if candidate_id:
        record = _cand.by_id(working, candidate_id)
        if record is not None:
            record["status"] = _cand.STATUS_STALE
            record["conflict"] = "verification_failed"
            record["resolved_at"] = _cand.now_iso()
            record["resolved_by"] = actor
            record["note"] = "应用后复验未通过，已回滚该段"
            record["adopted_revision"] = None
            record["adopted_truth_version"] = None
        _remove_human_action(working, f"candidate:{candidate_id}")
    # Restore findings for this segment to the pre-apply snapshot.  Newly
    # discovered findings from the failed candidate disappear; unrelated
    # segments keep their refreshed findings.
    findings = working.get("findings")
    if isinstance(findings, list):
        restored = [_clone_state(dict(item)) for item in before_findings
                    if isinstance(item, Mapping)
                    and item.get("segment_index") == index]
        findings[:] = [
            item for item in findings
            if not (isinstance(item, Mapping)
                    and item.get("segment_index") == index)
        ] + restored


def _result_row(
    row: Mapping[str, Any],
    *,
    uid: str,
    index: Optional[int],
    candidate_id: str,
    decision_id: str,
    working: Mapping[str, Any],
) -> dict[str, Any]:
    finding_ids = _row_finding_ids(row)
    by_id: dict[str, Mapping[str, Any]] = {}
    for finding in working.get("findings") or []:
        if not isinstance(finding, Mapping):
            continue
        key = _finding_key(finding)
        if key[0]:
            by_id[key[0]] = finding
        for alias in (finding.get("id"), finding.get("finding_id"),
                      finding.get("issue_id")):
            if alias:
                by_id[str(alias)] = finding
    resolved: list[str] = []
    remaining: list[str] = []
    for fid in finding_ids:
        finding = by_id.get(fid)
        if finding is None or finding.get("resolved"):
            resolved.append(fid)
        else:
            remaining.append(fid)
    return {
        "segment_uid": uid,
        "segment_index": index,
        "before": row.get("before", ""),
        "after": row.get("after", ""),
        "candidate_id": candidate_id,
        "decision_id": decision_id,
        "finding_ids": finding_ids,
        "verification": {
            "resolved_finding_ids": resolved,
            "remaining_finding_ids": remaining,
        },
    }


def _normalize_skip_reason(reason: str, detail: str = "") -> tuple[str, str]:
    if reason == "baseline_changed":
        if "target_changed" in detail:
            return "target_changed", detail
        if "source_changed" in detail:
            return "source_changed", detail
        if "review_state_changed" in detail:
            return "review_state_changed", detail
    return reason, detail


def _skip_row(row: Mapping[str, Any], reason: str, detail: str = "",
              protection: Sequence[str] = ()) -> dict[str, Any]:
    uid = str(row.get("segment_uid") or row.get("uid") or "")
    index = row.get("segment_index", row.get("index"))
    reason, detail = _normalize_skip_reason(str(reason or ""), str(detail or ""))
    return {
        "segment_uid": uid,
        "segment_index": index,
        "reason": reason,
        "detail": detail or str(row.get("detail") or ""),
        "before": row.get("before", ""),
        "candidate_target": row.get("after", row.get("candidate_target", "")),
        "finding_ids": _row_finding_ids(row),
        "protection": list(protection or row.get("protection") or ()),
    }


def _staged_annotation_path(job_id: str, offset: int) -> Path:
    return (Path(_c.job_dir(job_id)) / _annotation_staging.STAGING_DIR_NAME
            / f"{int(offset)}.json")


def _annotation_offsets_for_indexes(
    state: Mapping[str, Any],
    indexes: Sequence[int],
) -> list[int]:
    """Recompute the staged-annotation batch offsets touched by *indexes*."""
    affected = {int(value) for value in indexes}
    if not affected:
        return []
    pairs = state.get("pairs") or []
    sources = [str(pair.get("source") or "")
               for pair in pairs if isinstance(pair, Mapping)]
    try:
        batches = list(_c.make_batches(
            sources, batch_size=_c.ANNOT_BATCH_SIZE, max_chars=2600))
    except Exception:  # noqa: BLE001 - diagnostics/cleanup must be best-effort
        return []
    offsets: list[int] = []
    offset = 0
    for batch in batches:
        if affected.intersection(range(offset, offset + len(batch))):
            offsets.append(offset)
        offset += len(batch)
    return sorted(set(offsets))


def _tm_has_entries_for_indexes(
    state: Mapping[str, Any],
    indexes: Sequence[int],
) -> bool:
    try:
        from folith.engine.tm_store import state_target_lang, tm_project_id

        tm = _c.load_tm(tm_project_id(state))
        if not tm:
            return False
        lang = state_target_lang(state)
        pairs = state.get("pairs") or []
        for index in indexes:
            if not isinstance(index, int) or not 0 <= index < len(pairs):
                continue
            source = str((pairs[index] or {}).get("source") or "")
            if not source:
                continue
            hit, _reason = _c.tm_lookup(tm, source, target_lang=lang)
            if hit is not None:
                return True
    except Exception:  # noqa: BLE001
        return False
    return False


def _run_post_save_cleanup(
    job_id: str,
    state: Mapping[str, Any],
    changed_indexes: Sequence[int],
    deferred_offsets: Sequence[int],
    reason: str,
) -> tuple[list[str], dict[str, Any]]:
    """Fixed post-save order: TM invalidation first, staged cleanup second.

    Failures never raise and never roll back saved text; each stage is
    independently retryable because TM discard and staged-file removal are
    idempotent.  The returned details feed the response diagnostics and the
    compensation retry helper.
    """
    warnings: list[str] = []
    indexes = sorted(set(int(value) for value in changed_indexes))
    offsets = sorted(set(int(value) for value in deferred_offsets))
    tm_pending_before = _tm_has_entries_for_indexes(state, indexes)
    staged_existed_before = {
        offset for offset in offsets
        if _staged_annotation_path(job_id, offset).is_file()
    }
    staged_pending_before = sorted(staged_existed_before)
    tm_ok = True
    tm_changed = False
    try:
        tm_changed = bool(_c.invalidate_tm_for_segments(state, indexes, reason))
    except Exception as exc:  # noqa: BLE001 - post-save cleanup is best effort
        tm_ok = False
        warnings.append(f"保存后撤销 TM 失败（可重试补偿）：{exc}")
    if tm_pending_before and tm_ok and not tm_changed:
        warnings.append("保存后 TM 条目仍存在（可重试补偿）")
    staged_cleared: list[int] = []
    staged_failed: list[int] = []
    for offset in offsets:
        try:
            _annotation_staging.clear_staged_annotation(job_id, offset)
            if offset in staged_existed_before:
                staged_cleared.append(offset)
        except Exception as exc:  # noqa: BLE001
            staged_failed.append(offset)
            warnings.append(f"保存后清理临时批注 {offset} 失败（可重试补偿）：{exc}")
    details = {
        "order": ["invalidate_tm_for_segments",
                  "clear_staged_annotation"],
        "tm_ok": tm_ok,
        "tm_invalidated": bool(tm_ok and tm_changed),
        "tm_pending_before": bool(tm_pending_before),
        "staged_offsets": offsets,
        "staged_pending_before": staged_pending_before,
        "staged_offsets_cleared": staged_cleared,
        "staged_failed": staged_failed,
        "cleanup_pending": bool(
            (not tm_ok) or bool(staged_failed)
            or (tm_pending_before and tm_ok and not tm_changed)),
        "retryable": bool(warnings),
        "retry_api": "retry_book_bible_ripple_cleanup",
        "warnings": list(warnings),
    }
    return warnings, details


def _cleanup_after_save(
    job_id: str,
    working: Mapping[str, Any],
    changed_indexes: Sequence[int],
    deferred_offsets: Sequence[int],
    reason: str,
) -> list[str]:
    warnings, _details = _run_post_save_cleanup(
        job_id, working, changed_indexes, deferred_offsets, reason)
    return warnings


def _changed_indexes_for_operation(
    state: Mapping[str, Any],
    entry: Mapping[str, Any],
) -> list[int]:
    pairs = state.get("pairs") or []
    uid_to_index: dict[str, int] = {}
    for index, pair in enumerate(pairs):
        if isinstance(pair, Mapping):
            uid = str(pair.get("segment_uid") or pair.get("uid") or "").strip()
            if uid:
                uid_to_index[uid] = index
    indexes: set[int] = set()
    candidates = {str(record.get("candidate_id") or ""): record
                  for record in _cand.candidate_records(state)}
    for cid in entry.get("candidate_ids") or ():
        record = candidates.get(str(cid or ""))
        if record is None:
            continue
        uid = str(record.get("segment_uid") or "").strip()
        if uid in uid_to_index:
            indexes.add(uid_to_index[uid])
            continue
        rec_index = record.get("segment_index")
        if (isinstance(rec_index, int) and not isinstance(rec_index, bool)
                and 0 <= rec_index < len(pairs)):
            indexes.add(rec_index)
    for change in entry.get("changes") or ():
        if not isinstance(change, Mapping):
            continue
        uid = str(change.get("segment_uid") or "").strip()
        if uid in uid_to_index:
            indexes.add(uid_to_index[uid])
            continue
        cid = str(change.get("candidate_id") or "").strip()
        record = candidates.get(cid)
        if record is not None:
            uid = str(record.get("segment_uid") or "").strip()
            if uid in uid_to_index:
                indexes.add(uid_to_index[uid])
    if not indexes:
        truth = state.get("translation_truth") or {}
        last = truth.get("last_change") or {}
        if str(last.get("action") or "") == "book_bible_ripple":
            for index in last.get("segment_indexes") or ():
                if (isinstance(index, int) and not isinstance(index, bool)
                        and 0 <= index < len(pairs)):
                    indexes.add(index)
    return sorted(indexes)


def _cleanup_targets_for_state(
    state: Mapping[str, Any],
    job_id: str,
    *,
    preview_id: Optional[str] = None,
    allow_truth_fallback: bool = True,
) -> tuple[list[Mapping[str, Any]], list[str], list[int]]:
    entries = _operation_log.operation_entries(
        state, operation=OPERATION_APPLY_BOOK_BIBLE_RIPPLE, job_id=job_id)
    if preview_id:
        matched = [entry for entry in entries
                   if str(entry.get("origin") or "") == str(preview_id)]
    else:
        matched = [entries[-1]] if entries else []
    used: list[Mapping[str, Any]] = []
    indexes: set[int] = set()
    for entry in matched:
        target_indexes = _changed_indexes_for_operation(state, entry)
        if target_indexes:
            used.append(entry)
            indexes.update(target_indexes)
    if not indexes and allow_truth_fallback \
            and not (preview_id and entries):
        truth = state.get("translation_truth") or {}
        last = truth.get("last_change") or {}
        if str(last.get("action") or "") == "book_bible_ripple":
            pairs = state.get("pairs") or []
            for index in last.get("segment_indexes") or ():
                if (isinstance(index, int) and not isinstance(index, bool)
                        and 0 <= index < len(pairs)):
                    indexes.add(index)
    return used, sorted(indexes), _annotation_offsets_for_indexes(
        state, sorted(indexes))


@_serialized_job_mutation
def retry_book_bible_ripple_cleanup(
    job_id: str,
    preview_id: Optional[str] = None,
    *,
    actor: str = "user",
) -> dict[str, Any]:
    """Idempotently retry post-save TM/staged cleanup for applied ripples.

    Works from existing operation_log/human_actions/candidate/state data, so a
    process restart can finish a cleanup window left by a warning.  No state
    field is written and no new persisted marker is introduced.
    """
    loaded = _c.load_job_state(job_id)
    if loaded is None:
        raise ValueError(f"找不到任务 {job_id}")
    entries, indexes, offsets = _cleanup_targets_for_state(
        loaded, job_id, preview_id=preview_id)
    resolved_preview = str(preview_id or (
        entries[-1].get("origin") if entries else "") or "")
    if not indexes:
        return {
            "preview_id": resolved_preview,
            "status": "nothing_to_compensate",
            "ok": True,
            "changed": False,
            "compensated": False,
            "already_clean": True,
            "idempotent": True,
            "operation_ids": [
                str(entry.get("operation_id") or "") for entry in entries
                if entry.get("operation_id")],
            "changed_indexes": [],
            "deferred_staged_offsets": [],
            "tm_invalidated": False,
            "staged_offsets_cleared": [],
            "warnings": [],
            "cleanup": {},
        }
    reason = f"全书涟漪补偿清理：{resolved_preview}"
    warnings, details = _run_post_save_cleanup(
        job_id, loaded, indexes, offsets, reason)
    changed = bool(
        details.get("tm_invalidated")
        or details.get("staged_offsets_cleared"))
    return {
        "preview_id": resolved_preview,
        "status": ("compensated" if changed else "clean") if not warnings
        else "incomplete",
        "ok": not warnings,
        "changed": changed,
        "compensated": bool(changed and not warnings),
        "already_clean": not changed,
        "idempotent": True,
        "operation_ids": [
            str(entry.get("operation_id") or "") for entry in entries
            if entry.get("operation_id")],
        "changed_indexes": indexes,
        "deferred_staged_offsets": offsets,
        "tm_invalidated": bool(details.get("tm_invalidated")),
        "staged_offsets_cleared": list(details.get("staged_offsets_cleared") or []),
        "warnings": warnings,
        "cleanup": details,
    }


def _maybe_compensate_prior_cleanup(
    job_id: str,
    loaded: Mapping[str, Any],
    preview_id: str,
) -> list[str]:
    if not preview_id:
        return []
    entries, indexes, offsets = _cleanup_targets_for_state(
        loaded, job_id, preview_id=preview_id,
        allow_truth_fallback=False)
    if not indexes:
        return []
    staged_pending = any(
        _staged_annotation_path(job_id, offset).is_file()
        for offset in offsets)
    tm_pending = _tm_has_entries_for_indexes(loaded, indexes)
    if not staged_pending and not tm_pending:
        return []
    warnings, _details = _run_post_save_cleanup(
        job_id, loaded, indexes, offsets,
        f"全书涟漪补偿清理：{preview_id}")
    return warnings


compensate_book_bible_ripple_cleanup = retry_book_bible_ripple_cleanup
compensate_post_save_cleanup = retry_book_bible_ripple_cleanup
recover_book_bible_ripple_cleanup = retry_book_bible_ripple_cleanup
retry_post_save_cleanup = retry_book_bible_ripple_cleanup


def _clone_state(value: Any) -> Any:
    """Fast deep clone for JSON-shaped state with a safe fallback."""
    try:
        return pickle.loads(pickle.dumps(value, protocol=5))
    except Exception:  # noqa: BLE001 - exotic objects keep full deepcopy
        return copy.deepcopy(value)


def _apply_correctness(
    *,
    preview_map: Mapping[str, Any],
    working: Mapping[str, Any],
    applied_rows: Sequence[Mapping[str, Any]],
    allowed_rows: Sequence[Mapping[str, Any]],
    skipped: Sequence[Mapping[str, Any]],
    pair_before: Mapping[str, Mapping[str, Any]],
    selected: Any,
    context: Mapping[str, Any],
) -> dict[str, int]:
    pairs = working.get("pairs") or []
    wrong = 0
    locked_overwrite = 0
    for row in applied_rows:
        index = row.get("segment_index")
        if isinstance(index, int) and 0 <= index < len(pairs):
            if str((pairs[index] or {}).get("target") or "") \
                    != str(row.get("after") or ""):
                wrong += 1
        before = pair_before.get(str(row.get("segment_uid") or "")) or {}
        if any(before.get(key) for key in (
                "locked", "user_locked", "human_locked", "imported_locked",
                "readonly", "human_edited", "human_accepted",
                "accepted_target", "human_confirmed", "confirmed",
                "reviewed", "protected", "is_locked")):
            locked_overwrite += 1
    applied_uids = {str(row.get("segment_uid") or "")
                    for row in applied_rows}
    skipped_uids = {str(row.get("segment_uid") or "")
                    for row in skipped}
    missed = 0
    for row in allowed_rows:
        uid = str(row.get("segment_uid") or row.get("uid") or "")
        if uid and uid not in applied_uids and uid not in skipped_uids:
            missed += 1
    unapproved = 0
    if selected is not None:
        try:
            positions = _batch_plan._selected_indexes(
                list(preview_map.get("rows") or []), preview_map, context)
            if positions is not None:
                raw_rows = preview_map.get("rows") or []
                selected_uids = {
                    str(raw_rows[position].get("segment_uid") or "")
                    for position in positions
                    if 0 <= position < len(raw_rows)
                    and isinstance(raw_rows[position], Mapping)
                }
                unapproved = sum(
                    1 for row in applied_rows
                    if str(row.get("segment_uid") or "") not in selected_uids)
        except Exception:  # noqa: BLE001 - diagnostics must not fail apply
            unapproved = 0
    preview_needs_review = 0
    categories = preview_map.get("categories")
    if isinstance(categories, Mapping):
        preview_needs_review += len(categories.get("needs_review") or ())
    preview_needs_review += len(preview_map.get("needs_review") or ())
    needs_review = preview_needs_review + sum(
        1 for row in skipped
        if str(row.get("reason") or "") in {"needs_review", "name_exception"})
    return {
        "wrong_edit": int(wrong),
        "missed_edit": int(missed),
        "needs_review": int(needs_review),
        "unapproved_applied": int(unapproved),
        "locked_overwrite": int(locked_overwrite),
    }


def _authorize_apply(actor: str, confirmed: bool) -> None:
    decision = _guard.authorize_operation(
        OPERATION_APPLY_BOOK_BIBLE_RIPPLE, actor=actor,
        confirmed=confirmed)
    if not decision.allowed:
        raise PermissionError(decision.reason or decision.code
                              or "无权执行全书涟漪应用")


def _apply_settings_only(
    job_id: str,
    preview: Mapping[str, Any],
    working: dict[str, Any],
    *,
    actor: str,
    operation: Optional[Mapping[str, Any]],
) -> Optional[dict[str, Any]]:
    settings = (preview.get("settings") or preview.get("setting_changes")
                or preview.get("setting_updates") or preview.get("updates"))
    is_settings_preview = (
        preview.get("kind") == "settings"
        or preview.get("mode") == "settings"
        or preview.get("document_type") == "book_bible_settings_preview")
    top_level_keys = (
        "glossary", "terms", "aliases", "entities", "entity_registry",
        "rules", "approved_rules", "approval", "book_bible_approval")
    if settings is None:
        top_level = {key: preview.get(key) for key in top_level_keys
                     if preview.get(key) is not None}
        if top_level or is_settings_preview:
            settings = top_level
    if not isinstance(settings, Mapping):
        return None
    changed = False
    from folith import entity_registry as _entity_registry
    from folith import models as _models
    from folith.engine.glossary_checks import normalize_glossary
    from folith.engine.glossary_ops import _glossary_mutation_note

    term_rows = (settings.get("glossary") or settings.get("terms")
                 or settings.get("aliases") or ())
    if isinstance(term_rows, Mapping):
        term_rows = [term_rows]
    entries = normalize_glossary(working.get("glossary") or [])
    for raw in term_rows or ():
        if not isinstance(raw, Mapping):
            continue
        source = str(raw.get("source") or "").strip()
        target = str(raw.get("target") or raw.get("preferred_target")
                     or raw.get("preferred") or "").strip()
        if not source or not target:
            continue
        entry_id = str(raw.get("id") or "").strip()
        existing = next((entry for entry in entries
                         if (entry_id and str(entry.get("id") or "") == entry_id)
                         or (not entry_id and str(entry.get("source") or "")
                             .casefold() == source.casefold())), None)
        aliases = list(raw.get("aliases") or raw.get("source_aliases") or ())
        if existing is not None:
            existing["preferred"] = target
            existing["target"] = target
            existing["proposed_target"] = target
            existing["status"] = str(raw.get("status") or "locked")
            existing["scope"] = str(raw.get("scope") or "document")
            if aliases:
                merged = list(dict.fromkeys([
                    str(item) for item in existing.get("source_aliases") or ()
                    if str(item or "").strip()] + [
                    str(item) for item in aliases if str(item or "").strip()]))
                existing["source_aliases"] = merged
        else:
            entry = _models.normalize_glossary_entry({
                "source": source, "target": target, "preferred": target,
                "proposed_target": target, "behavior": "translate",
                "status": str(raw.get("status") or "locked"),
                "scope": str(raw.get("scope") or "document"),
                "source_aliases": aliases,
                "note": str(raw.get("note") or "全书设定集人工更新"),
                "evidence": [{
                    "evidence_type": "user", "source_name": "全书设定集",
                    "note": "人工设定更新", "quote": "", "url": "",
                }],
            })
            if entry:
                entries.append(entry)
        changed = True
    if changed:
        entries = normalize_glossary(entries)
        working["glossary"] = entries
        versions = list(working.get("glossary_versions") or [])
        source_hash = ""
        source_path = _c.job_dir(job_id) / "source.bin"
        if source_path.is_file():
            source_hash = hashlib.sha256(source_path.read_bytes()).hexdigest()
        frozen = {
            "version": len(versions) + 1,
            "source_hash": source_hash,
            "entries": entries,
            "frozen_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "glossary_hash": _models.glossary_hash(entries),
            "frozen_by": actor,
        }
        working["glossary_frozen"] = frozen
        versions.append(frozen)
        working["glossary_versions"] = versions
        working.setdefault("human_actions", []).append(
            _glossary_mutation_note(
                "glossary_entry_updated",
                {"finding_id": f"glossary:{preview.get('preview_id') or 'settings'}",
                 "note": "全书涟漪批量应用：仅更新设定"},
                actor))

    entity_rows = settings.get("entities") or settings.get("entity_registry")
    if isinstance(entity_rows, Mapping):
        entity_rows = [entity_rows]
    if entity_rows:
        registry = _entity_registry.EntityRegistry(
            working.get("entity_registry") or [])
        for raw in entity_rows or ():
            if not isinstance(raw, Mapping):
                continue
            source = str(raw.get("source_form") or raw.get("source") or "").strip()
            target = str(raw.get("preferred_target") or raw.get("target")
                         or "").strip()
            if not source or not target:
                continue
            record = registry.lock(
                source, target,
                entity_type=str(raw.get("entity_type")
                                or "other_proper_noun"),
                note=str(raw.get("note") or "全书设定集人工更新"))
            if record:
                record["scope"] = str(raw.get("scope") or "document")
                aliases = [str(item) for item in
                           (raw.get("aliases") or ()) if str(item or "").strip()]
                if aliases:
                    merged = list(dict.fromkeys([
                        str(item) for item in record.get("aliases") or ()
                        if str(item or "").strip()] + aliases))
                    record["aliases"] = merged
                changed = True
        working["entity_registry"] = registry.to_list()

    approval = working.get("book_bible_approval")
    rules = settings.get("rules") or settings.get("approved_rules")
    if isinstance(rules, Mapping):
        rules = [rules]
    if rules and isinstance(approval, Mapping):
        existing_rules = list(approval.get("approved_rules") or [])
        by_id = {str(row.get("rule_id") or row.get("id") or ""): index
                 for index, row in enumerate(existing_rules)
                 if isinstance(row, Mapping)}
        for raw in rules:
            if not isinstance(raw, Mapping):
                continue
            row = copy.deepcopy(dict(raw))
            row["status"] = "approved"
            rule_id = str(row.get("rule_id") or row.get("id") or "").strip()
            if rule_id and rule_id in by_id:
                existing_rules[by_id[rule_id]] = row
            else:
                if rule_id:
                    by_id[rule_id] = len(existing_rules)
                existing_rules.append(row)
            changed = True
        approval["approved_rules"] = existing_rules
    if not changed:
        return {
            "preview_id": str(preview.get("preview_id") or ""),
            "tier": _guard.TIER_SEGMENT,
            "status": "nothing_applicable",
            "reason": "nothing_applicable",
            "applied": [],
            "skipped": [],
            "changed_indexes": [],
            "saved": False,
            "operation_id": "",
            "decision_log_ids": [],
            "warnings": [],
        }
    # Refresh settings-derived findings without touching truth version/review/TM.
    try:
        _glossary_ops._refresh_source_term_conflicts(working)
    except Exception:  # noqa: BLE001
        pass
    try:
        _glossary_ops._refresh_duplicate_term_conflicts(working)
    except Exception:  # noqa: BLE001
        pass
    try:
        _glossary_ops._refresh_ai_term_conflicts(working)
    except Exception:  # noqa: BLE001
        pass
    try:
        _glossary_ops._refresh_segment_term_conflicts(working)
    except Exception:  # noqa: BLE001
        pass
    try:
        _glossary_ops._refresh_entity_consistency(working, actor=actor)
    except Exception:  # noqa: BLE001
        pass
    from folith.application import operations as _operations
    metadata = dict(operation or {})
    preview_id = str(preview.get("preview_id") or "")
    op_entry = _operations.record_candidate_operation(
        working, job_id=job_id,
        operation=str(metadata.get("operation")
                      or OPERATION_APPLY_BOOK_BIBLE_RIPPLE),
        permission=str(metadata.get("permission")
                       or _operation_log.PERMISSION_NEEDS_CONFIRMATION),
        source=str(metadata.get("source") or _operation_log.SOURCE_GUI),
        actor=str(metadata.get("author") or actor or ""),
        created=(), rejected_count=0,
        duplicate_count=int(metadata.get("duplicate_count") or 0),
        origin=str(metadata.get("origin") or preview_id), segment_ids={},
    )
    _c.save_job_state(job_id, working)
    return {
        "preview_id": preview_id,
        "tier": _guard.TIER_SEGMENT,
        "status": "applied",
        "settings_changed": True,
        "applied": [],
        "skipped": [],
        "changed_indexes": [],
        "saved": True,
        "operation_id": str(op_entry.get("operation_id") or ""),
        "decision_log_ids": [str(op_entry.get("operation_id") or "")],
        "warnings": [],
    }


@_serialized_job_mutation
def apply_book_bible_ripple(
    job_id: str,
    preview: Mapping[str, Any],
    selected: Optional[Sequence[Any]] = None,
    *,
    actor: str = "user",
    confirmed: bool = False,
    operation: Optional[Mapping[str, Any]] = None,
) -> dict[str, Any]:
    """Apply the selected rows of a reviewed ripple preview in one transaction."""
    apply_started = time.perf_counter()
    timings_ms: dict[str, float] = {
        "validation": 0.0, "stage_adopt": 0.0, "verification": 0.0,
        "propagation": 0.0, "save": 0.0, "cleanup": 0.0,
    }
    refresh_metrics: dict[str, Any] = {"calls": 0, "cache": {}}
    profiler = None
    stage_handle = None
    _authorize_apply(actor, confirmed)
    if _c._job_execution_alive(job_id):
        raise RuntimeError("任务仍在执行，请等待后台处理结束")
    loaded = _c.load_job_state(job_id)
    if loaded is None:
        raise ValueError(f"找不到任务 {job_id}")
    preview_map = _normalize_preview(preview)
    preview_id = str(preview_map.get("preview_id") or "")
    prior_cleanup_warnings = _maybe_compensate_prior_cleanup(
        job_id, loaded, preview_id)
    try:
        from folith.performance import PipelineProfiler
        profiler = PipelineProfiler()
        stage_handle = profiler.start_stage(
            "book_bible_ripple_apply",
            item_count=len(preview_map.get("rows") or []),
            metadata={"preview_id": preview_id,
                      "engine": "book_bible_commit"})
    except Exception:  # noqa: BLE001 - diagnostics must never fail apply
        profiler = None
        stage_handle = None
    working = _clone_state(loaded)
    working_pairs = working.get("pairs") or []
    existing_uids = [
        str(pair.get("segment_uid") or "")
        for pair in working_pairs if isinstance(pair, Mapping)
    ]
    if len(existing_uids) != len(working_pairs) or any(not uid for uid in existing_uids) \
            or len(set(existing_uids)) != len(existing_uids):
        _c.assign_missing_segment_uids(working, job_id=job_id)
    before_findings = _clone_state(working.get("findings") or [])
    before_unresolved = _unresolved_finding_keys(working)
    if not preview_map.get("rows"):
        settings_result = _apply_settings_only(
            job_id, preview_map, working, actor=actor, operation=operation)
        if settings_result is not None:
            return settings_result
    validation_started = time.perf_counter()
    current_rules = _state_rule_set(loaded)
    current_rules_fp = _rule_set_fingerprint(current_rules)
    _check_global_freshness(
        preview_map, loaded, current_rules=current_rules,
        current_rules_fp=current_rules_fp)
    # Compact one-pass index of the working pairs (apply does not need full
    # segment/translation copies or baseline signatures here).
    working_pairs = working.get("pairs") or []
    index_by_uid: dict[str, int] = {}
    source_texts: dict[str, str] = {}
    pairs_by_uid: dict[Any, Mapping[str, Any]] = {}
    for pair_index, pair in enumerate(working_pairs):
        if not isinstance(pair, Mapping):
            continue
        pair_uid = str(pair.get("segment_uid") or pair.get("uid")
                       or pair_index)
        index_by_uid[pair_uid] = pair_index
        source_texts[pair_uid] = str(pair.get("source") or "")
        pairs_by_uid[pair_uid] = pair
        pairs_by_uid[str(pair_index)] = pair
    occurrences = (preview_map.get("occurrences")
                   or _state_explicit_occurrences(working) or [])
    drafts = {}
    try:
        drafts = _c.load_translation_drafts(job_id)
    except Exception:  # noqa: BLE001 - draft read failure must not block reads
        drafts = {}
    pending = _cand.pending_records(working)
    source_report: Mapping[str, Any] = {}
    try:
        source_report = _c._audit_source_quality_for_state(
            working, apply_admissions=False)
    except TypeError:
        try:
            source_report = _c._audit_source_quality_for_state(working)
        except Exception:  # noqa: BLE001
            source_report = {}
    except Exception:  # noqa: BLE001
        source_report = {}
    blocked_flags: list[dict[str, Any]] = []
    seen_blocked: set[tuple[Any, Any]] = set()
    report_flags = list(source_report.get("flags") or ())
    source_gate = source_report.get("source_quality_gate")
    if isinstance(source_gate, Mapping):
        report_flags.extend(source_gate.get("flags") or ())
    stored_gate = working.get("source_quality_gate")
    if isinstance(stored_gate, Mapping):
        report_flags.extend(stored_gate.get("flags") or ())
    for flag in report_flags:
        if not isinstance(flag, Mapping):
            continue
        if flag.get("confirmed") or flag.get("resolved"):
            continue
        key = (flag.get("segment_index"), flag.get("segment_id"))
        if key in seen_blocked:
            continue
        seen_blocked.add(key)
        blocked_flags.append(dict(flag))
    preview_rules_fp = (preview_map.get("rules_fingerprint")
                        or preview_map.get("rule_fingerprint"))
    resolver = None
    if not preview_rules_fp or str(preview_rules_fp) == current_rules_fp:
        resolver = _decision_resolver(
            working, current_rules, preview_map, index_by_uid)
    pairs = working_pairs
    # A compact validation-state shell: batch_plan only needs settings/gate
    # metadata and pair lookups by UID; guard protection must not rescan the
    # full 10k-pair list once per preview row.
    validation_state = {
        "document_profile": working.get("document_profile") or None,
        "source_quality_gate": {"flags": blocked_flags},
        "translation_drafts": drafts,
        "translation_candidates": pending,
    }
    context: dict[str, Any] = {
        "state": validation_state,
        "pairs": pairs_by_uid,
        "drafts": drafts,
        "pending_candidates": pending,
        "occurrences": occurrences,
        "source_texts": source_texts,
        "source_quality_gate": {"flags": blocked_flags},
        "source_quality_blocked_indexes": {
            flag.get("segment_index") for flag in blocked_flags
            if isinstance(flag.get("segment_index"), int)
            and not isinstance(flag.get("segment_index"), bool)
        },
        "selected": selected,
        "actor": actor,
        "confirmed": confirmed,
        "operation": OPERATION_APPLY_BOOK_BIBLE_RIPPLE,
        "document_profile": working.get("document_profile") or None,
    }
    if resolver is not None:
        context["resolve_decision"] = resolver
    plan = _batch_plan.revalidate_preview_rows(preview_map, context)
    timings_ms["validation"] = round(
        (time.perf_counter() - validation_started) * 1000.0, 3)
    if plan.status == "rejected":
        reason = str(plan.reason or plan.get("reason") or "rejected")
        if reason in {"rules_changed", "stale_preview", "evidence_changed"}:
            raise ValueError(_REASON_STALE)
        if reason == "model_forbidden":
            raise PermissionError("模型不得提交正文、批准开工或冻结交付")
        if reason in {"confirmation_required", "preview_required"}:
            raise PermissionError(plan.detail or "该操作需要人工确认")
        return {
            "preview_id": preview_id,
            "tier": plan.tier,
            "status": "rejected",
            "reason": reason,
            "detail": plan.detail or "",
            "applied": [],
            "skipped": [_skip_row(row, reason, plan.detail or "")
                        for row in plan.skipped or []],
            "changed_indexes": [],
            "saved": False,
            "operation_id": "",
            "decision_log_ids": [],
            "warnings": list(prior_cleanup_warnings),
        }

    allowed_rows = [dict(row) for row in plan.applied or []]
    skipped: list[dict[str, Any]] = []
    for row in plan.skipped or []:
        skipped.append(_skip_row(
            row, str(row.get("reason") or ""), str(row.get("detail") or ""),
            row.get("protection") or ()))
    for row in plan.unselected or []:
        skipped.append(_skip_row(
            row, "not_selected",
            str(row.get("detail") or "人工未选择该行，未应用。")))
    if not allowed_rows:
        status = "nothing_selected" if plan.status == "nothing_selected" \
            else "nothing_applicable"
        return {
            "preview_id": preview_id,
            "tier": plan.tier,
            "status": status,
            "reason": str(plan.reason or ""),
            "detail": str(plan.detail or ""),
            "applied": [],
            "skipped": skipped,
            "changed_indexes": [],
            "saved": False,
            "operation_id": "",
            "decision_log_ids": [],
            "warnings": list(prior_cleanup_warnings),
        }

    stage_started = time.perf_counter()
    pairs = working.get("pairs") or []
    pair_before: dict[str, dict[str, Any]] = {}
    draft_uid_order: list[str] = []
    draft_rows: dict[str, dict[str, Any]] = {}
    draft_list: list[dict[str, Any]] = []
    for row in allowed_rows:
        uid = str(row.get("segment_uid") or row.get("uid") or "")
        index = row.get("segment_index", row.get("index"))
        if not isinstance(index, int) or isinstance(index, bool):
            index = index_by_uid.get(uid)
        pair = pairs[index] if isinstance(index, int) and 0 <= index < len(pairs) else None
        if not isinstance(pair, Mapping):
            skipped.append(_skip_row(row, "segment_missing", "段落已不存在，跳过。"))
            continue
        after = row.get("after")
        if after is None:
            after = row.get("candidate_target")
        if after is None:
            skipped.append(_skip_row(row, "cannot_align", "预览缺少目标译文。"))
            continue
        uid = str(pair.get("segment_uid") or pair.get("uid") or uid)
        pair_before[uid] = _clone_state(dict(pair))
        draft_rows[uid] = row
        draft_uid_order.append(uid)
        draft_list.append({
            "segment_index": index,
            "source": str(pair.get("source") or ""),
            "candidate_target": str(after),
            "origin": _cand.ORIGIN_BOOK_BIBLE_RIPPLE,
            "baseline": _cand.pair_signature(pair),
            "author": actor,
            "finding_ids": _row_finding_ids(row),
            "rationale": f"全书涟漪预览 {preview_id}",
            "instruction": f"preview:{preview_id}",
            "usage": {"unknown": True},
            "note": f"全书涟漪批量应用 {preview_id}",
        })
    if not draft_list:
        return {
            "preview_id": preview_id,
            "tier": plan.tier,
            "status": "nothing_applicable",
            "reason": "nothing_applicable",
            "detail": "",
            "applied": [],
            "skipped": skipped,
            "changed_indexes": [],
            "saved": False,
            "operation_id": "",
            "decision_log_ids": [],
            "warnings": list(prior_cleanup_warnings),
        }

    preserve_uids = [
        str(row.get("segment_uid") or "")
        for row in skipped if row.get("segment_uid")
    ]
    preserve_indexes = [
        row.get("segment_index") for row in skipped
        if isinstance(row.get("segment_index"), int)
        and not isinstance(row.get("segment_index"), bool)
    ]
    created, rejected = _engine_candidates._stage_drafts_in_state(
        working, job_id, draft_list,
        preserve_uids=preserve_uids, preserve_indexes=preserve_indexes,
        ensure_uids=False, include_views=False)
    for item in rejected:
        skipped.append({
            "segment_uid": str(item.get("segment_uid") or ""),
            "segment_index": item.get("segment_index"),
            "reason": str(item.get("reason") or "rejected"),
            "detail": "候选暂存被拒绝。",
            "before": "",
            "candidate_target": "",
            "finding_ids": [],
        })
    created_by_uid: dict[str, str] = {}
    created_ids: list[str] = []
    for view in created:
        cid = str(view.get("candidate_id") or "")
        uid = str(view.get("segment_uid") or "")
        if not cid:
            continue
        created_ids.append(cid)
        if uid:
            created_by_uid.setdefault(uid, cid)
    if not created_ids:
        return {
            "preview_id": preview_id,
            "tier": plan.tier,
            "status": "nothing_applicable",
            "reason": "nothing_applicable",
            "detail": "",
            "applied": [],
            "skipped": skipped,
            "changed_indexes": [],
            "saved": False,
            "operation_id": "",
            "decision_log_ids": [],
            "warnings": list(prior_cleanup_warnings),
        }
    deferred_offsets: list[int] = []
    batch, dirty = _engine_candidates._adopt_batch_in_state(
        working, job_id, created_ids,
        actor=actor, note=f"全书涟漪预览 {preview_id}",
        allow_protected=False, record_type="book_bible_ripple",
        defer_downstream=True, deferred_staged_offsets=deferred_offsets,
        include_candidate_views=False)
    timings_ms["stage_adopt"] = round(
        (time.perf_counter() - stage_started) * 1000.0, 3)
    committed = set(str(item) for item in batch.get("committed") or ())
    for item in batch.get("skipped") or []:
        cid = str(item.get("candidate_id") or "")
        uid = next((u for u, c in created_by_uid.items() if c == cid), "")
        row = draft_rows.get(uid, {"segment_uid": uid, "finding_ids": []})
        skipped.append(_skip_row(
            row, str(item.get("conflict") or "skipped"),
            str(item.get("reason") or "候选未能采用。")))
    applied_uids = [
        uid for uid in draft_uid_order
        if uid in created_by_uid and created_by_uid[uid] in committed
    ]
    # Only actually changed text rows enter the unified propagation.
    changed_indexes = sorted({
        index_by_uid[uid] for uid in applied_uids
        if uid in index_by_uid and index_by_uid[uid] in (
            batch.get("changed_indexes") or [])
    })
    if not applied_uids or not changed_indexes:
        return {
            "preview_id": preview_id,
            "tier": plan.tier,
            "status": "nothing_applicable",
            "reason": "nothing_applicable",
            "detail": "",
            "applied": [],
            "skipped": skipped,
            "changed_indexes": [],
            "saved": False,
            "operation_id": "",
            "decision_log_ids": [],
            "warnings": list(prior_cleanup_warnings),
        }
    actor_id = actor

    def refresh(indexes: Sequence[int]) -> bool:
        refresh_metrics["calls"] = int(refresh_metrics.get("calls") or 0) + 1
        ok = True
        try:
            _c._recheck_delivery_invariants_for_segments(
                working, list(indexes), actor=actor_id, job_id=job_id)
        except Exception:  # noqa: BLE001 - fail closed: never save unverified text
            ok = False
        findings_present = bool(working.get("findings"))
        glossary_relevant = bool(
            working.get("glossary") or working.get("glossary_frozen")
            or findings_present)
        if glossary_relevant:
            try:
                _glossary_ops._refresh_segment_term_conflicts(
                    working, indexes=list(indexes))
            except Exception:  # noqa: BLE001
                ok = False
        concept_cards = (working.get("concept_decisions") or {}).get("cards") \
            if isinstance(working.get("concept_decisions"), Mapping) else None
        entity_relevant = bool(
            working.get("entity_registry") or concept_cards
            or findings_present or glossary_relevant)
        if entity_relevant:
            try:
                _glossary_ops._refresh_entity_consistency(
                    working, actor=actor_id)
            except Exception:  # noqa: BLE001
                ok = False
        try:
            from folith import incremental_delivery as _incremental
            refresh_metrics["cache"] = dict(
                _incremental.last_run_stats() or {})
        except Exception:  # noqa: BLE001
            pass
        return ok

    def failing(indexes: Sequence[int]) -> set[str]:
        failed: set[str] = set()
        unresolved = _unresolved_finding_keys(working)
        new_unresolved = unresolved - before_unresolved
        for uid in applied_uids:
            index = index_by_uid.get(uid)
            if index not in indexes:
                continue
            pair = (working.get("pairs") or [])
            pair = pair[index] if isinstance(index, int) and 0 <= index < len(pair) else {}
            report = {}
            try:
                report = _c.validate_translation_target(
                    pair.get("source"), pair.get("target"),
                    segment_index=index,
                    allow_json=bool(pair.get("target_is_json")))
            except Exception:  # noqa: BLE001
                report = {"ok": True}
            if report and not report.get("ok"):
                failed.add(uid)
                continue
            if new_unresolved:
                for finding in working.get("findings") or []:
                    if not isinstance(finding, Mapping) or finding.get("resolved"):
                        continue
                    if finding.get("segment_index") != index:
                        continue
                    if _finding_key(finding) in new_unresolved:
                        failed.add(uid)
                        break
        return failed

    verification_started = time.perf_counter()
    refresh_ok = refresh(changed_indexes)
    failed = set() if refresh_ok else set(applied_uids)
    if refresh_ok:
        failed = failing(changed_indexes)
    if failed:
        for uid in list(failed):
            index = index_by_uid.get(uid)
            _rollback_row(
                working, uid, index, pair_before.get(uid, {}),
                created_by_uid.get(uid, ""), before_findings, actor_id)
            row = draft_rows.get(uid, {"segment_uid": uid})
            skipped.append(_skip_row(
                row, "verification_failed", "应用后复验未通过，已回滚该段。"))
        applied_uids = [uid for uid in applied_uids if uid not in failed]
        changed_indexes = sorted({
            index_by_uid[uid] for uid in applied_uids
            if uid in index_by_uid
        })
        if changed_indexes:
            refresh_ok_again = refresh(changed_indexes)
            failed_again = (set() if refresh_ok_again else set(applied_uids))
            if refresh_ok_again:
                failed_again = failing(changed_indexes)
            if failed_again:
                for uid in list(failed_again):
                    index = index_by_uid.get(uid)
                    _rollback_row(
                        working, uid, index, pair_before.get(uid, {}),
                        created_by_uid.get(uid, ""), before_findings, actor_id)
                    row = draft_rows.get(uid, {"segment_uid": uid})
                    skipped.append(_skip_row(
                        row, "verification_failed",
                        "应用后复验未通过，已回滚该段。"))
                applied_uids = [uid for uid in applied_uids
                                if uid not in failed_again]
                changed_indexes = sorted({
                    index_by_uid[uid] for uid in applied_uids
                    if uid in index_by_uid
                })
    if not applied_uids or not changed_indexes:
        return {
            "preview_id": preview_id,
            "tier": plan.tier,
            "status": "nothing_applicable",
            "reason": "verification_failed",
            "detail": "所有候选行复验均未通过，未写入任务。",
            "applied": [],
            "skipped": skipped,
            "changed_indexes": [],
            "saved": False,
            "operation_id": "",
            "decision_log_ids": [],
            "warnings": list(prior_cleanup_warnings),
        }

    timings_ms["verification"] = round(
        (time.perf_counter() - verification_started) * 1000.0, 3)
    propagation_started = time.perf_counter()
    reason = f"全书涟漪批量应用：{preview_id}"
    annotation_scan = bool(
        working.get("annotations_done")
        or working.get("annotations_done_offset")
        or working.get("annotation_batches"))
    deferred_offsets = []
    _c._mark_translation_truth_changed(
        job_id, working, changed_indexes, reason,
        actor=actor, action="book_bible_ripple", defer_tm=True,
        deferred_staged_offsets=deferred_offsets)
    applied_rows: list[dict[str, Any]] = []
    created_views_for_log: list[dict[str, Any]] = []
    segment_ids: dict[str, str] = {}
    candidate_records_by_id = {
        str(record.get("candidate_id") or ""): record
        for record in _cand.candidate_records(working)
        if isinstance(record, dict)
    }
    for uid in applied_uids:
        index = index_by_uid[uid]
        cid = created_by_uid.get(uid, "")
        record = candidate_records_by_id.get(cid)
        pair = (working.get("pairs") or [])[index]
        view = _cand.public_view(record, pair=pair) if record else {
            "candidate_id": cid, "segment_uid": uid}
        created_views_for_log.append(view)
        segment_ids[uid] = uid
        row = draft_rows.get(uid, {})
        applied_rows.append(_result_row(
            row, uid=uid, index=index, candidate_id=cid,
            decision_id=f"book-bible:{preview_id}:{uid}",
            working=working))
    from folith.application import operations as _operations
    metadata = dict(operation or {})
    source = str(metadata.get("source") or _operation_log.SOURCE_GUI)
    op_entry = _operations.record_candidate_operation(
        working, job_id=job_id,
        operation=str(metadata.get("operation")
                      or OPERATION_APPLY_BOOK_BIBLE_RIPPLE),
        permission=str(metadata.get("permission")
                       or _operation_log.PERMISSION_NEEDS_CONFIRMATION),
        source=source,
        actor=str(metadata.get("author") or actor or ""),
        created=created_views_for_log,
        rejected_count=len(skipped),
        duplicate_count=int(metadata.get("duplicate_count") or 0),
        origin=str(metadata.get("origin") or preview_id),
        segment_ids=segment_ids,
    )
    timings_ms["propagation"] = round(
        (time.perf_counter() - propagation_started) * 1000.0, 3)
    save_started = time.perf_counter()
    _c.save_job_state(job_id, working)
    timings_ms["save"] = round(
        (time.perf_counter() - save_started) * 1000.0, 3)
    cleanup_started = time.perf_counter()
    cleanup_warnings, cleanup_details = _run_post_save_cleanup(
        job_id, working, changed_indexes, deferred_offsets, reason)
    timings_ms["cleanup"] = round(
        (time.perf_counter() - cleanup_started) * 1000.0, 3)
    timings_ms["total"] = round(
        (time.perf_counter() - apply_started) * 1000.0, 3)
    warnings = [*prior_cleanup_warnings, *cleanup_warnings]
    cache_stats = dict(refresh_metrics.get("cache") or {})
    cache_hit = bool(cache_stats.get("cache_hit"))
    cache_info = {
        "cache_hit": cache_hit,
        "incremental_cache_hit": cache_hit,
        "full_fallback": bool(cache_stats.get("full_fallback")),
        "segments_revalidated": int(
            cache_stats.get("segments_revalidated") or 0),
        "segments_reused": int(cache_stats.get("segments_reused") or 0),
        "entity_recomputed": bool(cache_stats.get("entity_recomputed")),
        "source_quality_recomputed": bool(
            cache_stats.get("source_quality_recomputed")),
        "cache_bytes": int(cache_stats.get("cache_bytes") or 0),
        "hits": 1 if cache_hit else 0,
        "misses": 0 if cache_hit else 1,
    }
    refresh_calls = int(refresh_metrics.get("calls") or 0)
    pairs_count = len(working.get("pairs") or [])
    scan_counts = {
        "pairs": pairs_count,
        "state_pairs_scan": 1,
        "state_segments_scan": 1,
        "source_quality_audit": 1,
        "incremental_validation_calls": refresh_calls,
        "glossary_segment_refresh_calls": refresh_calls,
        "entity_consistency_refresh_calls": refresh_calls,
        "annotation_batch_scan": 1 if annotation_scan else 0,
        "segments_revalidated": cache_info["segments_revalidated"],
        "segments_reused": cache_info["segments_reused"],
        "whole_book_scans": int(
            3 + refresh_calls * 2 + (1 if annotation_scan else 0)),
        "full_scan_segment_visits": int(
            (3 + refresh_calls * 2 + (1 if annotation_scan else 0))
            * pairs_count),
    }
    correctness = _apply_correctness(
        preview_map=preview_map, working=working,
        applied_rows=applied_rows, allowed_rows=allowed_rows,
        skipped=skipped, pair_before=pair_before, selected=selected,
        context=context)
    performance_report: dict[str, Any] = {}
    if profiler is not None and stage_handle is not None:
        try:
            stage_handle.metadata(
                preview_id=preview_id,
                applied=len(applied_rows),
                skipped=len(skipped),
                scan_counts=scan_counts,
                cache=cache_info,
                timings_ms=dict(timings_ms))
            stage_handle.finish(
                status="partial" if warnings else "completed",
                persist=False)
            performance_report = profiler.snapshot()
        except Exception:  # noqa: BLE001
            performance_report = {}
    diagnostics = {
        "schema_version": 1,
        "preview_id": preview_id,
        "requested_rows": len(preview_map.get("rows") or []),
        "selected_rows": len(allowed_rows),
        "applied_rows": len(applied_rows),
        "skipped_rows": len(skipped),
        "changed_indexes": list(changed_indexes),
        "candidates_created": len(created_ids),
        "scan_counts": scan_counts,
        "whole_book_scans": scan_counts["whole_book_scans"],
        "cache": cache_info,
        "cache_hits": cache_info["hits"],
        "cache_misses": cache_info["misses"],
        "incremental_cache_hit": cache_info["incremental_cache_hit"],
        "timings_ms": dict(timings_ms),
        "duration_ms": timings_ms["total"],
        "correctness": correctness,
        "cleanup": cleanup_details,
        "post_save_cleanup": cleanup_details,
        "performance_report": performance_report,
        "performance": performance_report,
        **correctness,
    }
    return {
        "preview_id": preview_id,
        "tier": plan.tier,
        "status": "partial" if skipped else "applied",
        "applied": applied_rows,
        "skipped": skipped,
        "changed_indexes": changed_indexes,
        "saved": True,
        "operation_id": str(op_entry.get("operation_id") or ""),
        "decision_log_ids": [str(op_entry.get("operation_id") or "")],
        "warnings": warnings,
        "cleanup": cleanup_details,
        "post_save_cleanup": cleanup_details,
        "cleanup_pending": bool(cleanup_details.get("cleanup_pending")),
        "cleanup_retryable": bool(cleanup_details.get("retryable")),
        "diagnostics": diagnostics,
    }
