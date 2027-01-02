"""Whole-book consistency report for terminology and entity-name conflicts (#479).

The report is a deterministic, read-only projection derived on demand from the
current task state:

* conflicts come from the existing #794 repair suggestions (one card per term
  or entity, never one row per segment) and from any remaining unresolved
  terminology/entity findings;
* entries are ordered by severity and occurrence count;
* every entry carries paragraph locations (with optional section ids/topics),
  the observed forms and the evidence/reason behind the conflict;
* entries that have a suggestion expose ``repair_id`` so the GUI and CLI can
  open the existing per-segment preview + explicit confirmation path
  (``consistency_repair`` / ``engine.consistency_repair``).  Nothing here
  mutates the task state or rewrites translations;
* Markdown/JSON export writes only the explicit target path supplied by the
  caller.

The module makes no model calls and adds no persisted fields.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

from . import consistency_repair as _repair
from . import delivery as _delivery
from . import finalization as _finalization

__all__ = [
    "REPORT_VERSION",
    "REPORT_DOCUMENT_TYPE",
    "SEVERITY_LABELS",
    "CATEGORY_LABELS",
    "build_report",
    "render_markdown",
    "render_json",
    "export_report",
]

REPORT_VERSION = 1
REPORT_DOCUMENT_TYPE = "consistency_report"

SEVERITY_ORDER = {"blocking": 0, "actionable": 1, "informational": 2}
SEVERITY_LABELS = {
    "blocking": "必须处理",
    "actionable": "建议处理",
    "informational": "仅供参考",
}
CATEGORY_LABELS = {"terminology": "术语", "entity": "实体名"}
KIND_LABELS = {
    "glossary_consistency": "术语一致性",
    "entity_conflict": "实体名一致性",
}
ACTION_LABELS = {
    "rewrite": "可统一",
    "protected": "受保护，不自动修改",
    "manual": "需人工确认",
    "finding": "已记录冲突",
}
_UNKNOWN_SPAN = "未使用首选译名"
_TERMINOLOGY_FINDING_TYPES = frozenset({
    "glossary", "glossary_stale", "glossary_source_conflict",
    "glossary_duplicate_conflict", "glossary_ai_conflict",
    "knowledge_conflict",
})
DRIFT_KIND_LABELS = {
    "rule_conflict": "规则冲突",
    "valid_variant": "合理变体",
    "injected_not_followed": "注入后未遵守",
    "not_injected": "未注入提示词",
    "unknown": "未证实（缺少注入记录）",
}
_RULE_CONFLICT_FINDING_TYPES = frozenset({
    "glossary_source_conflict", "glossary_duplicate_conflict",
    "glossary_ai_conflict",
})
_MAX_LOCATION_DISPLAY = 200


def _digest(*parts: Any) -> str:
    payload = "\u241f".join(str(part or "") for part in parts)
    return hashlib.blake2s(payload.encode("utf-8"), digest_size=12).hexdigest()


def _text(value: Any) -> str:
    return str(value or "").strip()


def _index(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    return None


def _pair_list(state: Mapping[str, Any]) -> List[Mapping[str, Any]]:
    return [pair if isinstance(pair, Mapping) else {}
            for pair in (state.get("pairs") or [])]


def _sections(state: Mapping[str, Any]) -> List[dict]:
    profile = state.get("document_profile")
    if not isinstance(profile, Mapping):
        return []
    sections = []
    for item in profile.get("sections") or []:
        if not isinstance(item, Mapping):
            continue
        start = _index(item.get("start_segment"))
        end = _index(item.get("end_segment"))
        if start is None or end is None or end < start:
            continue
        sections.append({
            "section_id": _text(item.get("section_id")) or f"section-{len(sections) + 1}",
            "start_segment": start,
            "end_segment": end,
            "topic": _text(item.get("topic")),
        })
    sections.sort(key=lambda item: (item["start_segment"], item["end_segment"],
                                    item["section_id"]))
    return sections


def _section_for(sections: Sequence[Mapping[str, Any]],
                 index: int) -> Optional[Mapping[str, Any]]:
    for section in sections:
        if section["start_segment"] <= index <= section["end_segment"]:
            return section
    return None


def _finding_indexes(finding: Mapping[str, Any]) -> List[int]:
    indexes = set()
    for value in finding.get("segment_indexes") or []:
        index = _index(value)
        if index is not None:
            indexes.add(index)
    for row in finding.get("occurrences") or []:
        if not isinstance(row, Mapping):
            continue
        index = _index(row.get("index"))
        if index is None:
            index = _index(row.get("segment_index"))
        if index is not None:
            indexes.add(index)
    for key in ("segment_index", "segment_id"):
        index = _index(finding.get(key))
        if index is not None:
            indexes.add(index)
    return sorted(indexes)


def _finding_id(finding: Mapping[str, Any], position: int) -> str:
    existing = _text(finding.get("finding_id") or finding.get("id"))
    if existing:
        return existing
    try:
        return str(_delivery.finding_id(dict(finding), position))
    except Exception:  # noqa: BLE001 - malformed legacy finding still gets a stable key
        return "finding-" + _digest(*[
            finding.get(key) for key in
            ("type", "entry_id", "segment_index", "reason", "summary")])


def _collect_findings(state: Mapping[str, Any]) -> List[dict]:
    output: List[dict] = []
    for position, raw in enumerate(state.get("findings") or []):
        if not isinstance(raw, Mapping) or raw.get("resolved"):
            continue
        finding = dict(raw)
        finding_type = _text(finding.get("type")).lower()
        category = _text(finding.get("category")).lower()
        if finding_type == "entity_conflict":
            kind = "entity"
        elif (finding_type in _TERMINOLOGY_FINDING_TYPES
              or category == "terminology_consistency"):
            kind = "terminology"
        else:
            continue
        output.append({
            "raw": finding,
            "kind": kind,
            "id": _finding_id(finding, position),
            "position": position,
            "severity": _severity(finding.get("severity")),
            "indexes": _finding_indexes(finding),
        })
    return output


def _severity(value: Any) -> str:
    text = _text(value).lower()
    return text if text in SEVERITY_ORDER else "actionable"


def _worst_severity(values: Iterable[str]) -> str:
    items = list(values)
    if not items:
        return "actionable"
    return min(items, key=lambda item: SEVERITY_ORDER.get(item, 9))


def _source_form(finding: Mapping[str, Any]) -> str:
    finding_type = _text(finding.get("type")).lower()
    # knowledge_conflict / glossary findings store the matched term in
    # source_span (CLI/export may populate `source` with the whole sentence).
    if finding_type in _TERMINOLOGY_FINDING_TYPES:
        keys = ("source_span", "term", "source_form", "source")
    else:
        keys = ("source", "source_form", "source_span", "term")
    for key in keys:
        value = _text(finding.get(key))
        if value:
            return value
    return ""


def _preferred_target(finding: Mapping[str, Any]) -> str:
    for key in ("preferred_target", "suggested_target"):
        value = _text(finding.get(key))
        if value:
            return value
    return ""


def _observed_forms(finding: Mapping[str, Any], preferred: str = "") -> List[str]:
    forms = []
    for key in ("target_span", "observed_target", "observed_targets"):
        value = finding.get(key)
        values = value if isinstance(value, (list, tuple)) else [value]
        for item in values:
            text = _text(item)
            if not text or text == _UNKNOWN_SPAN:
                continue
            if preferred and text.casefold() == preferred.casefold():
                continue
            if text not in forms:
                forms.append(text)
    return forms


def _finding_reason(finding: Mapping[str, Any]) -> str:
    return (_text(finding.get("reason")) or _text(finding.get("summary"))
            or _text(finding.get("explanation")))


def _finding_basis(finding: Mapping[str, Any]) -> str:
    return (_text(finding.get("explanation"))
            or _text(finding.get("reason"))
            or _text(finding.get("summary"))
            or _text(finding.get("recommendation")))


def _match_findings_for_suggestion(item: Mapping[str, Any],
                                   findings: Sequence[Mapping[str, Any]],
                                   used: set) -> List[Mapping[str, Any]]:
    kind = "entity" if item.get("kind") == _repair.KIND_ENTITY else "terminology"
    source = _text(item.get("source")).casefold()
    preferred = _text(item.get("preferred_target")).casefold()
    entry_id = _text(item.get("entry_id"))
    matched = []
    for finding in findings:
        if finding["id"] in used or finding["kind"] != kind:
            continue
        raw = finding["raw"]
        raw_source = _source_form(raw).casefold()
        if source and raw_source and raw_source != source:
            continue
        raw_preferred = _preferred_target(raw).casefold()
        if preferred and raw_preferred and raw_preferred != preferred:
            continue
        if kind == "terminology":
            raw_entry = _text(raw.get("entry_id"))
            if entry_id and raw_entry and raw_entry != entry_id:
                continue
            if entry_id and not raw_entry and raw_source != source:
                continue
        matched.append(finding)
    matched.sort(key=lambda row: (
        SEVERITY_ORDER.get(row["severity"], 9), row["position"], row["id"]))
    return matched


def _segment_id(job_id: str, index: int, pair: Mapping[str, Any]) -> str:
    if not job_id:
        for key in ("segment_id", "segment_uid", "seg_id"):
            if pair.get(key) is not None:
                return str(pair[key])
        return ""
    return _finalization.segment_id(job_id, index, pair)


def _location(index: int, pair: Mapping[str, Any], *,
              job_id: str, section: Optional[Mapping[str, Any]],
              action: str, before: str = "", after: str = "",
              reason: str = "", reason_code: str = "",
              variants: Optional[Sequence[str]] = None,
              finding_ids: Optional[Sequence[str]] = None) -> dict:
    section_id = _text((section or {}).get("section_id"))
    section_topic = _text((section or {}).get("topic"))
    if not section_id and not section_topic:
        section_id = _text(pair.get("chapter"))
    return {
        "segment_index": index,
        "segment_number": index + 1,
        "segment_id": _segment_id(job_id, index, pair),
        "section_id": section_id,
        "section_topic": section_topic,
        "source": _text(pair.get("source")),
        "target": _text(pair.get("target")),
        "before": _text(before),
        "after": _text(after),
        "action": action,
        "reason": _text(reason),
        "reason_code": _text(reason_code),
        "variants": list(variants or ()),
        "finding_ids": sorted(set(finding_ids or ())),
    }


def _forms_in_text(forms: Sequence[str], text: str) -> List[str]:
    folded = _text(text).casefold()
    return [form for form in forms if form and form.casefold() in folded]


def _finding_by_index(findings: Sequence[Mapping[str, Any]]) -> Dict[int, Mapping[str, Any]]:
    mapping: Dict[int, Mapping[str, Any]] = {}
    for finding in findings:
        for index in finding["indexes"]:
            mapping.setdefault(index, finding)
    return mapping


def _term_status_for_conflict(state: Mapping[str, Any], *,
                             is_entity: bool,
                             entry_id: str = "",
                             source: str = "",
                             matched_findings: Sequence[Mapping[str, Any]] = ()) -> str:
    if is_entity:
        for rec in state.get("entity_registry") or []:
            if not isinstance(rec, Mapping):
                continue
            if _text(rec.get("source_form")).casefold() == source.casefold():
                return _text(rec.get("status")) or _text(rec.get("provenance")) or "observed"
        return "observed"
    entries = (state.get("glossary")
               or (state.get("glossary_frozen") or {}).get("entries") or [])
    if entry_id:
        for entry in entries:
            if isinstance(entry, Mapping) and _text(entry.get("id")) == entry_id:
                status = _text(entry.get("status")) or "provisional"
                if status == "locked" and _text(entry.get("origin")) == "auto_frozen":
                    return "auto_frozen"
                return status
    if source:
        for entry in entries:
            if isinstance(entry, Mapping) \
                    and _text(entry.get("source")).casefold() == source.casefold():
                status = _text(entry.get("status")) or "provisional"
                if status == "locked" and _text(entry.get("origin")) == "auto_frozen":
                    return "auto_frozen"
                return status
    for finding in matched_findings:
        status = _text((finding.get("raw") or {}).get("term_status"))
        if status:
            return status
    return ""


def _rule_conflict_sources(state: Mapping[str, Any]) -> set:
    entries = (state.get("glossary")
               or (state.get("glossary_frozen") or {}).get("entries") or [])
    grouped: Dict[tuple, set] = {}
    for entry in entries:
        if not isinstance(entry, Mapping):
            continue
        if _text(entry.get("status")).lower() == "rejected":
            continue
        if _text(entry.get("behavior") or "translate").lower() != "translate":
            continue
        src = _text(entry.get("source")).casefold()
        pref = _text(entry.get("preferred") or entry.get("target")).casefold()
        if not src or not pref:
            continue
        scope = _text(entry.get("scope"))
        scope_key = "document" if scope.casefold() in ("", "global", "document", "project") else scope
        grouped.setdefault((src, scope_key), set()).add(pref)
    return {src for (src, _scope), prefs in grouped.items() if len(prefs) > 1}


def _classify_drift_kind(state: Mapping[str, Any], *,
                         is_entity: bool,
                         entry_id: str,
                         source: str,
                         locations: Sequence[Mapping[str, Any]],
                         matched_findings: Sequence[Mapping[str, Any]],
                         conflict_sources: set) -> str:
    types = {_text((f.get("raw") or {}).get("type")).lower() for f in matched_findings}
    kinds = {_text((f.get("raw") or {}).get("kind")).lower() for f in matched_findings}
    if types & _RULE_CONFLICT_FINDING_TYPES or (not is_entity and source.casefold() in conflict_sources):
        return "rule_conflict"
    if any(k.startswith("contextual_variant") for k in kinds):
        return "valid_variant"
    if any((f.get("raw") or {}).get("accepted_variant") for f in matched_findings):
        return "valid_variant"
    if is_entity or not entry_id:
        return "unknown"
    pairs = _pair_list(state)
    logs = [row for row in state.get("glossary_injection_log") or []
            if isinstance(row, Mapping)]
    divergent_indexes = [
        int(loc["segment_index"]) for loc in locations
        if _index(loc.get("segment_index")) is not None
        and loc.get("reason_code") != "matches_preferred"
    ]
    if not divergent_indexes:
        divergent_indexes = [
            int(loc["segment_index"]) for loc in locations
            if _index(loc.get("segment_index")) is not None
        ]
    saw_injected = False
    saw_not_injected = False
    saw_evidence = False
    for index in divergent_indexes:
        if not 0 <= index < len(pairs):
            continue
        pair = pairs[index]
        evidence = pair.get("glossary_evidence")
        if isinstance(evidence, Mapping):
            saw_evidence = True
            prompt_ids = {str(x) for x in evidence.get("prompt_entry_ids") or ()}
            if entry_id in prompt_ids:
                saw_injected = True
            else:
                saw_not_injected = True
            continue
        # Fall back to batch injection log when per-segment evidence is absent.
        batch_row = None
        for row in logs:
            off = _index(row.get("offset"))
            if off is None:
                continue
            batch_ids = row.get("prompt_entry_ids")
            if batch_ids is None:
                batch_ids = row.get("entry_ids")
            if off <= index < off + 64:
                if batch_row is None or off >= (_index(batch_row.get("offset")) or 0):
                    batch_row = row
        if batch_row is not None:
            saw_evidence = True
            ids = batch_row.get("prompt_entry_ids")
            if ids is None:
                ids = batch_row.get("entry_ids") or ()
            if entry_id in {str(x) for x in ids}:
                saw_injected = True
            else:
                saw_not_injected = True
    if saw_injected:
        return "injected_not_followed"
    if saw_not_injected and saw_evidence:
        return "not_injected"
    return "unknown"


def _section_breakdown(locations: Sequence[Mapping[str, Any]]) -> tuple:
    sections_involved: List[str] = []
    section_variants: Dict[str, List[str]] = {}
    for loc in locations:
        sec = _text(loc.get("section_id")) or "unassigned"
        if sec not in sections_involved:
            sections_involved.append(sec)
        bucket = section_variants.setdefault(sec, [])
        for variant in loc.get("variants") or ():
            text = _text(variant)
            if text and text not in bucket:
                bucket.append(text)
    return sections_involved, len(sections_involved) > 1, {
        sec: sorted(vals, key=lambda v: (v.casefold(), v))
        for sec, vals in section_variants.items()
    }


def _enrich_conflict(conflict: dict, *, state: Mapping[str, Any],
                     is_entity: bool, entry_id: str,
                     matched_findings: Sequence[Mapping[str, Any]],
                     conflict_sources: set) -> dict:
    preferred = _text(conflict.get("preferred_target")).casefold()
    locations = conflict.get("locations") or []
    for loc in locations:
        if (loc.get("action") == "finding"
                and not loc.get("reason_code")
                and not loc.get("variants")
                and preferred
                and preferred in _text(loc.get("target")).casefold()):
            loc["reason_code"] = "matches_preferred"
    sections_involved, cross_section, section_variants = _section_breakdown(locations)
    conflict["sections_involved"] = sections_involved
    conflict["cross_section"] = cross_section
    conflict["section_variants"] = section_variants
    conflict["term_status"] = _term_status_for_conflict(
        state, is_entity=is_entity, entry_id=entry_id,
        source=_text(conflict.get("source")), matched_findings=matched_findings)
    conflict["drift_kind"] = _classify_drift_kind(
        state, is_entity=is_entity, entry_id=entry_id,
        source=_text(conflict.get("source")), locations=locations,
        matched_findings=matched_findings, conflict_sources=conflict_sources)
    return conflict


def _suggestion_conflict(item: Mapping[str, Any], *,
                         state: Mapping[str, Any], findings: Sequence[Mapping[str, Any]],
                         used: set, job_id: str,
                         sections: Sequence[Mapping[str, Any]],
                         conflict_sources: Optional[set] = None) -> dict:
    kind = _text(item.get("kind")) or _repair.KIND_GLOSSARY
    is_entity = kind == _repair.KIND_ENTITY
    category = "entity" if is_entity else "terminology"
    source = _text(item.get("source"))
    preferred = _text(item.get("preferred_target"))
    observed = []
    for value in item.get("observed_targets") or []:
        text = _text(value)
        if not text or text == _UNKNOWN_SPAN:
            continue
        if preferred and text.casefold() == preferred.casefold():
            continue
        if text not in observed:
            observed.append(text)
    matched = _match_findings_for_suggestion(item, findings, used)
    for finding in matched:
        used.add(finding["id"])
        for form in _observed_forms(finding["raw"], preferred):
            if form not in observed:
                observed.append(form)
    severity = _worst_severity([finding["severity"] for finding in matched]) \
        if matched else "actionable"
    pairs = _pair_list(state)
    changes = {int(row["index"]): row for row in item.get("changes") or []
               if isinstance(row, Mapping) and _index(row.get("index")) is not None}
    protected = {int(row["index"]): row for row in item.get("protected") or []
                 if isinstance(row, Mapping) and _index(row.get("index")) is not None}
    manual = {int(row["index"]): row for row in item.get("manual") or []
              if isinstance(row, Mapping) and _index(row.get("index")) is not None}
    indexes = set(changes) | set(protected) | set(manual)
    for finding in matched:
        indexes.update(finding["indexes"])
    finding_at = _finding_by_index(matched)
    locations = []
    for index in sorted(indexes):
        if not 0 <= index < len(pairs):
            continue
        pair = pairs[index]
        finding = finding_at.get(index)
        finding_reason = _finding_reason(finding["raw"]) if finding else ""
        finding_ids = ([finding["id"]] if finding else [])
        section = _section_for(sections, index)
        if index in changes:
            row = changes[index]
            variants = list(row.get("observed") or ())
            if not variants:
                variants = _forms_in_text(observed, _text(row.get("before")))
            locations.append(_location(
                index, pair, job_id=job_id, section=section, action="rewrite",
                before=_text(row.get("before")), after=_text(row.get("after")),
                reason=finding_reason, reason_code="preview_rewrite",
                variants=variants, finding_ids=finding_ids))
        elif index in protected:
            row = protected[index]
            locations.append(_location(
                index, pair, job_id=job_id, section=section, action="protected",
                before=_text(row.get("before") or pair.get("target")),
                reason=_text(row.get("label")) or _text(row.get("reason")),
                reason_code=_text(row.get("reason")),
                variants=_forms_in_text(observed, _text(pair.get("target"))),
                finding_ids=finding_ids))
        elif index in manual:
            row = manual[index]
            code = _text(row.get("reason"))
            manual_reasons = {
                "missing_preferred": "缺少可确定的旧译法，需人工确认",
                "untranslated_segment": "整段尚为源文或未译书目，不宜局部替换为中文",
                "inside_foreign_citation": "命中位于较长外文引文/书目内部，不宜局部替换",
                "malformed_preferred_target": "候选首选译名含异常/未闭合引号，或替换会导致引号嵌套",
            }
            reason = manual_reasons.get(code, code)
            locations.append(_location(
                index, pair, job_id=job_id, section=section, action="manual",
                before=_text(row.get("before") or pair.get("target")),
                reason=reason, reason_code=code,
                variants=_forms_in_text(observed, _text(pair.get("target"))),
                finding_ids=finding_ids))
        else:
            locations.append(_location(
                index, pair, job_id=job_id, section=section, action="finding",
                before=_text(pair.get("target")), reason=finding_reason,
                variants=_forms_in_text(observed, _text(pair.get("target"))),
                finding_ids=finding_ids))
    seen_indexes = {loc["segment_index"] for loc in locations}
    for row in item.get("occurrences") or []:
        if not isinstance(row, Mapping):
            continue
        index = _index(row.get("index"))
        if index is None or index in seen_indexes or not 0 <= index < len(pairs):
            continue
        seen_indexes.add(index)
        pair = pairs[index]
        variants = [str(value) for value in row.get("variants") or []
                    if _text(value)]
        if not variants:
            variants = _forms_in_text(observed, _text(pair.get("target")))
        finding = finding_at.get(index)
        locations.append(_location(
            index, pair, job_id=job_id, section=_section_for(sections, index),
            action="finding", before=_text(pair.get("target")),
            variants=variants,
            finding_ids=[finding["id"]] if finding else []))
    locations.sort(key=lambda loc: loc["segment_index"])

    if observed:
        observed.sort(key=lambda value: (value.casefold(), value))
    reason = ""
    for finding in matched:
        reason = _finding_reason(finding["raw"])
        if reason:
            break
    if not reason:
        reason = (
            f"实体「{source}」的已确认译名是「{preferred}」，"
            f"但 {len(locations)} 段存在其他写法"
            if is_entity else
            f"术语「{source}」的首选译名是「{preferred}」，"
            f"但 {len(locations)} 段未采用或使用了禁止译名")
    basis = ""
    for finding in matched:
        basis = _finding_basis(finding["raw"])
        if basis:
            break
    basis = basis or reason
    for location in locations:
        if not location["reason"]:
            location["reason"] = reason
    usage = _text(item.get("usage"))
    identity = (_text(item.get("entry_id")) or _text(item.get("entity_id"))
                or source.casefold())
    conflict = {
        "conflict_id": "cf-" + _digest(category, identity, preferred.casefold(),
                                        usage, _text(item.get("repair_id"))),
        "kind": kind,
        "category": category,
        "severity": severity,
        "source": source,
        "preferred_target": preferred,
        "observed_targets": observed,
        "usage": usage,
        "occurrence_count": len(locations),
        "repair_available": True,
        "repair_id": _text(item.get("repair_id")),
        "changes_count": len(changes),
        "protected_count": len(protected),
        "manual_count": len(manual),
        "reason": reason,
        "basis": basis,
        "finding_ids": sorted(set(item.get("finding_ids") or [])
                              | {finding["id"] for finding in matched}),
        "locations": locations,
    }
    return _enrich_conflict(
        conflict, state=state, is_entity=is_entity,
        entry_id=_text(item.get("entry_id")), matched_findings=matched,
        conflict_sources=conflict_sources or set())


def _extra_finding_conflicts(findings: Sequence[Mapping[str, Any]], *,
                             used: set, state: Mapping[str, Any], job_id: str,
                             sections: Sequence[Mapping[str, Any]],
                             conflict_sources: Optional[set] = None) -> List[dict]:
    groups: Dict[tuple, dict] = {}
    for finding in findings:
        if finding["id"] in used:
            continue
        raw = finding["raw"]
        source = _source_form(raw)
        preferred = _preferred_target(raw)
        entry_id = _text(raw.get("entry_id"))
        if (not source or not preferred) and entry_id:
            entries = ((state.get("glossary_frozen") or {}).get("entries")
                       or state.get("glossary") or [])
            entry = next((item for item in entries
                          if isinstance(item, Mapping)
                          and _text(item.get("id")) == entry_id), {})
            if not source:
                source = _text(entry.get("source"))
            if not preferred:
                preferred = _text(entry.get("preferred")
                                  or entry.get("target"))
        if finding["kind"] == "entity":
            identity = source.casefold()
        else:
            identity = entry_id or source.casefold()
        key = (finding["kind"], identity, preferred.casefold())
        group = groups.get(key)
        if group is None:
            group = {
                "kind": "entity_conflict" if finding["kind"] == "entity"
                else "glossary_consistency",
                "category": finding["kind"],
                "source": source,
                "preferred_target": preferred,
                "observed_targets": [],
                "usage": _text(raw.get("usage")),
                "identity": identity,
                "finding_items": [],
                "severity": finding["severity"],
                "indexes": set(),
            }
            groups[key] = group
        group["finding_items"].append(finding)
        if not group["source"] and source:
            group["source"] = source
        if not group["preferred_target"] and preferred:
            group["preferred_target"] = preferred
        group["severity"] = _worst_severity(
            [group["severity"], finding["severity"]])
        group["indexes"].update(finding["indexes"])
        for form in _observed_forms(raw, group["preferred_target"]):
            if form not in group["observed_targets"]:
                group["observed_targets"].append(form)

    pairs = _pair_list(state)
    conflicts = []
    for group in groups.values():
        items = sorted(group["finding_items"], key=lambda row: (
            SEVERITY_ORDER.get(row["severity"], 9), row["position"], row["id"]))
        finding_at = _finding_by_index(items)
        locations = []
        for index in sorted(group["indexes"]):
            if not 0 <= index < len(pairs):
                continue
            pair = pairs[index]
            finding = finding_at.get(index)
            locations.append(_location(
                index, pair, job_id=job_id,
                section=_section_for(sections, index), action="finding",
                before=_text(pair.get("target")),
                reason=_finding_reason(finding["raw"]) if finding else "",
                variants=_forms_in_text(group["observed_targets"],
                                        _text(pair.get("target"))),
                finding_ids=[finding["id"]] if finding else []))
        reason = next((_finding_reason(item["raw"]) for item in items
                       if _finding_reason(item["raw"])), "")
        if not reason:
            reason = (
                f"术语「{group['source']}」存在未解决的译名冲突"
                if group["category"] == "terminology" else
                f"实体「{group['source']}」存在未解决的译名冲突")
        basis = next((_finding_basis(item["raw"]) for item in items
                      if _finding_basis(item["raw"])), reason)
        observed = sorted({form for form in group["observed_targets"] if form},
                          key=lambda value: (value.casefold(), value))
        conflict = {
            "conflict_id": "cf-" + _digest(
                group["category"], group["identity"],
                group["preferred_target"].casefold(), group["usage"],
                "findings"),
            "kind": group["kind"],
            "category": group["category"],
            "severity": group["severity"],
            "source": group["source"],
            "preferred_target": group["preferred_target"],
            "observed_targets": observed,
            "usage": group["usage"],
            "occurrence_count": len(locations),
            "repair_available": False,
            "repair_id": "",
            "changes_count": 0,
            "protected_count": 0,
            "manual_count": 0,
            "reason": reason,
            "basis": basis,
            "finding_ids": sorted({item["id"] for item in items}),
            "locations": locations,
        }
        conflicts.append(_enrich_conflict(
            conflict, state=state,
            is_entity=(group["category"] == "entity"),
            entry_id=(group["identity"] if group["category"] == "terminology"
                      and group["identity"].startswith("t-") else
                      _text((items[0]["raw"] if items else {}).get("entry_id"))),
            matched_findings=items,
            conflict_sources=conflict_sources or set()))
    return conflicts


def _summary(conflicts: Sequence[Mapping[str, Any]], segment_count: int) -> dict:
    by_severity = {key: 0 for key in SEVERITY_ORDER}
    by_category = {"terminology": 0, "entity": 0}
    by_kind: Dict[str, int] = {}
    by_drift_kind: Dict[str, int] = {}
    cross_section_count = 0
    segments = set()
    for conflict in conflicts:
        severity = _text(conflict.get("severity")) or "actionable"
        by_severity[severity] = by_severity.get(severity, 0) + 1
        category = _text(conflict.get("category")) or "terminology"
        by_category[category] = by_category.get(category, 0) + 1
        kind = _text(conflict.get("kind")) or "glossary_consistency"
        by_kind[kind] = by_kind.get(kind, 0) + 1
        drift_kind = _text(conflict.get("drift_kind")) or "unknown"
        by_drift_kind[drift_kind] = by_drift_kind.get(drift_kind, 0) + 1
        if conflict.get("cross_section"):
            cross_section_count += 1
        for location in conflict.get("locations") or []:
            index = _index(location.get("segment_index"))
            if index is not None:
                segments.add(index)
    return {
        "total_conflicts": len(conflicts),
        "total_occurrences": sum(int(item.get("occurrence_count") or 0)
                                 for item in conflicts),
        "total_segments": len(segments),
        "repairable_conflicts": sum(1 for item in conflicts
                                    if item.get("repair_available")),
        "unrepairable_conflicts": sum(1 for item in conflicts
                                      if not item.get("repair_available")),
        "cross_section_conflicts": cross_section_count,
        "segment_count": int(segment_count),
        "by_severity": by_severity,
        "by_category": by_category,
        "by_kind": dict(sorted(by_kind.items())),
        "by_drift_kind": dict(sorted(by_drift_kind.items())),
    }


def build_report(state: Optional[Mapping[str, Any]], *,
                 job_id: str = "") -> dict:
    """Build the deterministic whole-book consistency report from *state*."""
    data = state if isinstance(state, Mapping) else {}
    pair_count = len(data.get("pairs") or [])
    sections = _sections(data)
    findings = _collect_findings(data)
    conflict_sources = _rule_conflict_sources(data)
    used: set = set()
    conflicts: List[dict] = []
    for item in _repair.suggestions(data):
        if not isinstance(item, Mapping):
            continue
        conflicts.append(_suggestion_conflict(
            item, state=data, findings=findings, used=used,
            job_id=str(job_id or ""), sections=sections,
            conflict_sources=conflict_sources))
    conflicts.extend(_extra_finding_conflicts(
        findings, used=used, state=data, job_id=str(job_id or ""),
        sections=sections, conflict_sources=conflict_sources))
    conflicts.sort(key=lambda item: (
        SEVERITY_ORDER.get(_text(item.get("severity")), 9),
        -int(item.get("occurrence_count") or 0),
        _text(item.get("source")).casefold(),
        _text(item.get("kind")),
        _text(item.get("preferred_target")).casefold(),
        _text(item.get("conflict_id")),
    ))
    return {
        "version": REPORT_VERSION,
        "document_type": REPORT_DOCUMENT_TYPE,
        "job_id": str(job_id or ""),
        "summary": _summary(conflicts, pair_count),
        "conflicts": conflicts,
    }


def _md_cell(value: Any) -> str:
    return " ".join(str(value or "").split()).replace("|", "\\|").strip()


def _clip(value: Any, limit: int = 240) -> str:
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text
    return text[:limit - 1].rstrip() + "…"


def _location_line(location: Mapping[str, Any]) -> List[str]:
    index = location.get("segment_index")
    number = location.get("segment_number")
    if not isinstance(number, int):
        number = (index + 1) if isinstance(index, int) else 0
    section = _text(location.get("section_id"))
    topic = _text(location.get("section_topic"))
    where = f"第 {number} 段"
    if section:
        where += f" · {section}"
        if topic:
            where += f"（{topic}）"
    action = ACTION_LABELS.get(_text(location.get("action")), _text(location.get("action")))
    lines = [f"  - {where} [{action}]"]
    source = _clip(location.get("source"))
    target = _clip(location.get("target"))
    before = _clip(location.get("before"))
    after = _clip(location.get("after"))
    reason = _clip(location.get("reason"), 400)
    if source:
        lines.append(f"    - 原文：{source}")
    if target:
        lines.append(f"    - 译文：{target}")
    if before and before != target:
        lines.append(f"    - 修改前：{before}")
    if after:
        lines.append(f"    - 修改后：{after}")
    if location.get("variants"):
        lines.append("    - 观察到的写法：" + " / ".join(
            str(value) for value in location.get("variants") or []))
    if reason:
        lines.append(f"    - 依据：{reason}")
    return lines


def render_markdown(report: Mapping[str, Any]) -> str:
    """Render a report dict as deterministic Markdown."""
    data = report if isinstance(report, Mapping) and "conflicts" in report \
        else build_report(report if isinstance(report, Mapping) else {})
    summary = data.get("summary") or {}
    by_severity = summary.get("by_severity") or {}
    by_category = summary.get("by_category") or {}
    lines = ["# 全书一致性报告", ""]
    lines.append(
        f"冲突 {int(summary.get('total_conflicts') or 0)} 项 · "
        f"涉及段落 {int(summary.get('total_segments') or 0)} 段 · "
        f"可预览并统一 {int(summary.get('repairable_conflicts') or 0)} 项")
    lines.append(
        "严重度：" + " · ".join(
            f"{SEVERITY_LABELS[key]} {int(by_severity.get(key) or 0)}"
            for key in SEVERITY_ORDER))
    lines.append(
        "类别：" + " · ".join(
            f"{CATEGORY_LABELS[key]} {int(by_category.get(key) or 0)}"
            for key in ("terminology", "entity")))
    lines.append("")
    lines.append("## 冲突（按严重度、出现次数排序）")
    lines.append("")
    conflicts = [item for item in data.get("conflicts") or []
                 if isinstance(item, Mapping)]
    if not conflicts:
        lines.append("（未发现跨章节的术语或实体名冲突）")
        lines.append("")
        return "\n".join(lines)
    for position, conflict in enumerate(conflicts, start=1):
        severity = _text(conflict.get("severity"))
        category = _text(conflict.get("category"))
        source = _md_cell(conflict.get("source"))
        preferred = _md_cell(conflict.get("preferred_target"))
        kind_label = KIND_LABELS.get(_text(conflict.get("kind")),
                                     _text(conflict.get("kind")))
        count = int(conflict.get("occurrence_count") or 0)
        repair = ("可预览并统一"
                  if conflict.get("repair_available") else "需人工处理")
        lines.append(
            f"### {position}. [{SEVERITY_LABELS.get(severity, severity)}] "
            f"{CATEGORY_LABELS.get(category, category)}「{source}」→ "
            f"{preferred or '（未定）'}（{count} 段，{repair}）")
        lines.append("")
        lines.append(f"- 冲突编号：{_md_cell(conflict.get('conflict_id'))}")
        lines.append(f"- 冲突类型：{kind_label}")
        drift_kind = _text(conflict.get("drift_kind"))
        if drift_kind:
            lines.append(f"- 偏差归因：{DRIFT_KIND_LABELS.get(drift_kind, drift_kind)}")
        term_status = _text(conflict.get("term_status"))
        if term_status:
            lines.append(f"- 词条状态：{term_status}")
        if conflict.get("cross_section"):
            secs = [str(s) for s in conflict.get("sections_involved") or () if s]
            lines.append("- 跨章节分布：" + " / ".join(secs))
        observed = [str(value) for value in conflict.get("observed_targets") or []
                    if str(value or "").strip()]
        if observed:
            lines.append("- 观察到的写法：" + " / ".join(
                _md_cell(value) for value in observed))
        if conflict.get("repair_id"):
            lines.append(
                f"- 回修建议：{_md_cell(conflict.get('repair_id'))}"
                f"（可统一 {int(conflict.get('changes_count') or 0)} 段；"
                f"保留 {int(conflict.get('protected_count') or 0)} 段；"
                f"需人工确认 {int(conflict.get('manual_count') or 0)} 段）")
        if conflict.get("basis"):
            lines.append(f"- 依据：{_md_cell(conflict.get('basis'))}")
        locations = [item for item in conflict.get("locations") or []
                     if isinstance(item, Mapping)]
        lines.append("- 段落定位与依据：")
        if locations:
            for location in locations:
                lines.extend(_location_line(location))
        else:
            lines.append("  - （未定位到段落）")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def render_json(report: Mapping[str, Any]) -> str:
    """Render a report dict as deterministic JSON."""
    data = report if isinstance(report, Mapping) and "conflicts" in report \
        else build_report(report if isinstance(report, Mapping) else {})
    return json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def export_report(source: Mapping[str, Any], path: str | Path, *,
                  format: Optional[str] = None) -> str:
    """Export a report (or derive one from state) as Markdown or JSON.

    Only the exact target path supplied by the user is written.
    """
    data = (source if isinstance(source, Mapping) and "conflicts" in source
            else build_report(source if isinstance(source, Mapping) else {}))
    fmt = str(format or "").strip().lower()
    if not fmt:
        suffix = Path(path).suffix.lower()
        fmt = "json" if suffix == ".json" else "md"
    if fmt in {"md", "markdown"}:
        text = render_markdown(data)
    elif fmt == "json":
        text = render_json(data)
    else:
        raise ValueError(f"不支持的导出格式：{format}")
    target = Path(path)
    target.write_text(text, encoding="utf-8", newline="\n")
    return str(target)
