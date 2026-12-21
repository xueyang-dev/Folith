"""Whole-book entity/term setting summary (Book Bible prototype, #676/#273).

The view is derived on demand from state that already exists:

* locked glossary entries (terms and titles);
* confirmed entity-registry records (locked / human_accepted / human-reviewed);
* human concept-card decisions;
* ``section_digests`` key entities/terms and the deterministic proper-noun
  scan as **pending** candidates, never as confirmed translations.

It is pure, deterministic and makes no model calls.  No new state field is
written, so old tasks load and render unchanged.  Explicit acceptance of a
pending candidate lives in ``folith.engine.book_bible_ops`` and uses the
existing glossary/entity-registry schemas.  Consumers (``consistency_repair``
and ``retrospective``) read only the confirmed authorities through the helper
functions below.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from . import character_relations
from . import concept_cards
from . import models
from . import terminology
from . import terminology_variants as _tv
from .entity_registry import (
    USAGE_PLAIN,
    USAGE_WORK_TITLE,
    EntityRegistry,
    record_usage,
)

__all__ = [
    "BIBLE_VERSION",
    "CANDIDATE_LIMIT",
    "build_book_bible",
    "book_bible_view",
    "confirmed_entries",
    "candidate_entries",
    "confirmed_glossary_entries",
    "confirmed_entity_records",
    "glossary_authorities",
    "known_target_forms",
    "render_markdown",
    "render_json",
    "export_book_bible",
]

BIBLE_VERSION = 1
CANDIDATE_LIMIT = terminology.DOCUMENT_CANDIDATE_LIMIT
_CONFIRMED_ENTITY_STATUSES = frozenset({"locked", "human_accepted", "reviewed"})
_MERGE_STOPWORDS = frozenset({
    "the", "a", "an", "of", "and", "or", "in", "on", "at", "to", "for",
    "chapter", "part", "book", "volume", "section", "prologue", "epilogue",
})
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _clean(value: Any, limit: int = 320) -> str:
    text = re.sub(r"\s+", " ", str(value or "").strip())
    return text[:limit].rstrip()


def _digest(*parts: Any, size: int = 12) -> str:
    payload = "\u241f".join(str(part or "") for part in parts)
    return hashlib.blake2s(payload.encode("utf-8"), digest_size=size).hexdigest()


def _pair_list(state: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    return [pair for pair in (state.get("pairs") or []) if isinstance(pair, Mapping)]


def _paragraphs(state: Mapping[str, Any],
                paragraphs: Optional[Sequence[Any]] = None) -> list[str]:
    if paragraphs is not None:
        return [str(item or "") for item in paragraphs]
    raw = state.get("paras")
    if isinstance(raw, (list, tuple)) and raw:
        return [str(item or "") for item in raw]
    return [str(pair.get("source") or "") for pair in _pair_list(state)]


def _glossary_entries(state: Mapping[str, Any]) -> list[dict[str, Any]]:
    raw = state.get("glossary") or (state.get("glossary_frozen") or {}).get("entries") or []
    try:
        return [dict(entry) for entry in models.normalize_glossary(raw)]
    except Exception:  # noqa: BLE001 - malformed old tasks must still render
        return [dict(entry) for entry in raw if isinstance(entry, Mapping)]


def _is_title_term_entry(entry: Mapping[str, Any]) -> bool:
    preferred = str(entry.get("preferred") or entry.get("target") or "")
    if terminology.has_title_marks(preferred):
        return True
    note = str(entry.get("note") or "")
    origin = str(entry.get("origin") or "").strip()
    return "书名" in note or "副标题" in note or origin in {"book_title", "book_title_core"}


def _entry_usage(entry: Mapping[str, Any]) -> str:
    return USAGE_WORK_TITLE if _is_title_term_entry(entry) else USAGE_PLAIN


def _form_keys(form: Any) -> set[str]:
    text = _clean(form)
    keys = {_tv.casefold_key(text), _tv.punct_key(text)} - {""}
    return keys


def _unit_keys(unit: Mapping[str, Any]) -> set[str]:
    keys: set[str] = set()
    for form in [unit.get("source"), *(unit.get("aliases") or [])]:
        keys.update(_form_keys(form))
    return keys


def _unit_forms(unit: Mapping[str, Any]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for form in [unit.get("source"), *(unit.get("aliases") or [])]:
        text = _clean(form)
        if text and text.casefold() not in seen:
            seen.add(text.casefold())
            out.append(text)
    return out


def _matching_forms(unit: Mapping[str, Any]) -> list[str]:
    pseudo = {"source": unit.get("source"),
              "source_aliases": list(unit.get("aliases") or [])}
    return terminology.matching_source_forms(pseudo)


def _unit_id(unit: Mapping[str, Any]) -> str:
    current = str(unit.get("id") or "").strip()
    if current:
        return current
    kind = str(unit.get("kind") or "term")
    return f"{kind}:" + _digest(kind, unit.get("source"))


def _add_unique(values: list, additions: Any) -> None:
    seen = {str(item).casefold() for item in values if str(item or "").strip()}
    for item in additions or []:
        text = _clean(item)
        if text and text.casefold() not in seen:
            seen.add(text.casefold())
            values.append(text)


def _target_forms(unit: Mapping[str, Any]) -> list[str]:
    return [str(unit.get("preferred_target") or "").strip()]


def _merge_units(primary: Mapping[str, Any],
                 others: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    merged = dict(primary)
    aliases = list(merged.get("aliases") or [])
    members = list(merged.get("members") or [])
    origins = list(merged.get("origins") or [])
    forbidden = list(merged.get("forbidden") or [])
    conflicts = list(merged.get("conflicts") or [])
    hints = list(merged.get("_hints") or [])
    member_targets = dict(merged.get("alias_targets") or {})
    for other in others:
        source = _clean(other.get("source"))
        if source and source.casefold() != str(merged.get("source") or "").casefold():
            _add_unique(aliases, [source])
        _add_unique(aliases, other.get("aliases") or [])
        _add_unique(forbidden, other.get("forbidden") or [])
        _add_unique(origins, other.get("origins") or [])
        for member in other.get("members") or []:
            if isinstance(member, Mapping):
                members.append(dict(member))
        hints.extend(other.get("_hints") or [])
        other_target = str(other.get("preferred_target") or "").strip()
        if source and other_target:
            member_targets[source] = other_target
        if (other_target and merged.get("preferred_target")
                and other_target.casefold()
                != str(merged.get("preferred_target") or "").casefold()):
            conflicts.append({
                "source": source,
                "preferred_target": str(merged.get("preferred_target") or ""),
                "other_target": other_target,
                "origin": str(other.get("kind") or ""),
            })
    if not merged.get("preferred_target"):
        for other in others:
            target = str(other.get("preferred_target") or "").strip()
            if target:
                merged["preferred_target"] = target
                break
    merged["aliases"] = aliases
    merged["members"] = members
    merged["origins"] = origins
    merged["forbidden"] = forbidden
    merged["conflicts"] = conflicts
    merged["_hints"] = hints
    if member_targets:
        merged["alias_targets"] = member_targets
    return merged


def _entity_unit(record: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    source = _clean(record.get("source_form"))
    if not source:
        return None
    target = _clean(record.get("preferred_target") or record.get("observed_target"))
    observations = []
    hints: list[int] = []
    for item in record.get("observations") or []:
        if not isinstance(item, Mapping):
            continue
        segment = item.get("segment_id")
        if isinstance(segment, int) and not isinstance(segment, bool) and segment >= 0:
            hints.append(segment)
        observations.append({
            "segment_id": segment if isinstance(segment, int) else None,
            "target": _clean(item.get("target") or item.get("observed_target")),
            "provenance": _clean(item.get("provenance"), 80),
        })
    for segment in record.get("occurrences") or []:
        if isinstance(segment, int) and not isinstance(segment, bool) and segment >= 0:
            hints.append(segment)
    return {
        "id": _clean(record.get("id") or ""),
        "kind": "entity",
        "source": source,
        "aliases": [_clean(item) for item in record.get("aliases") or []
                    if _clean(item)],
        "preferred_target": target,
        "forbidden": [],
        "scope": _clean(record.get("scope"), 80) or "document",
        "behavior": _clean(record.get("behavior"), 40) or "translate",
        "usage": record_usage(dict(record)),
        "entity_type": _clean(record.get("entity_type"), 80) or "other_proper_noun",
        "domain": "",
        "note": _clean(record.get("notes") or record.get("note"), 1000),
        "origins": ["entity_registry"],
        "source_status": _clean(record.get("status"), 80),
        "provenance": _clean(record.get("provenance"), 80),
        "members": [{
            "id": _clean(record.get("id")),
            "source": source,
            "preferred_target": target,
            "status": _clean(record.get("status"), 80),
            "origin": "entity_registry",
            "entity_type": _clean(record.get("entity_type"), 80),
            "usage": record_usage(dict(record)),
        }],
        "evidence": observations,
        "_hints": hints,
        "_record": dict(record),
        "_glossary_id": "",
    }


def _term_unit(entry: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    source = _clean(entry.get("source"))
    if not source:
        return None
    target = _clean(entry.get("preferred") or entry.get("target"))
    hints = [int(value) for value in entry.get("occurrences") or []
             if isinstance(value, int) and not isinstance(value, bool) and value >= 0]
    evidence = [dict(item) for item in entry.get("evidence") or []
                if isinstance(item, Mapping)]
    return {
        "id": _clean(entry.get("id") or ""),
        "kind": "term",
        "source": source,
        "aliases": [_clean(item) for item in entry.get("source_aliases") or []
                    if _clean(item)],
        "preferred_target": target,
        "forbidden": [_clean(item) for item in entry.get("forbidden") or []
                      if _clean(item)],
        "scope": _clean(entry.get("scope"), 80) or "document",
        "behavior": _clean(entry.get("behavior"), 40) or "translate",
        "usage": _entry_usage(entry),
        "entity_type": "",
        "domain": _clean(entry.get("domain"), 80),
        "note": _clean(entry.get("note"), 1000),
        "origins": ["glossary"],
        "source_status": _clean(entry.get("status"), 80),
        "provenance": _clean(entry.get("origin"), 80),
        "members": [{
            "id": _clean(entry.get("id")),
            "source": source,
            "preferred_target": target,
            "status": _clean(entry.get("status"), 80),
            "origin": "glossary",
            "usage": _entry_usage(entry),
        }],
        "evidence": evidence,
        "_hints": hints,
        "_entry": dict(entry),
        "_glossary_id": _clean(entry.get("id") or ""),
    }


def _dedupe_units(units: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}
    order: list[tuple[str, str]] = []
    for unit in units:
        key = (str(unit.get("source") or "").casefold(), str(unit.get("usage") or ""))
        if key not in grouped:
            grouped[key] = []
            order.append(key)
        grouped[key].append(unit)
    output: list[dict[str, Any]] = []
    for key in order:
        items = grouped[key]
        if len(items) == 1:
            output.append(items[0])
        else:
            # Preserve an entity record as primary when it shares a form with
            # a glossary entry; the merged entry still carries both origins
            # and any target conflict instead of silently dropping one.
            primary = next((item for item in items if item.get("kind") == "entity"), items[0])
            others = [item for item in items if item is not primary]
            output.append(_merge_units(primary, others))
    return output


def _merge_full_names(units: list[dict[str, Any]]) -> list[dict[str, Any]]:
    eligible = [unit for unit in units
                if str(unit.get("usage") or "") != USAGE_WORK_TITLE]
    multiword = [
        unit for unit in eligible
        if 1 < len(str(unit.get("source") or "").split()) <= 4
    ]
    if not multiword:
        return units
    owners: dict[str, list[dict[str, Any]]] = {}
    for unit in multiword:
        tokens = {token.casefold() for token in str(unit.get("source") or "").split()
                  if len(token) >= 2 and token.casefold() not in _MERGE_STOPWORDS}
        for token in tokens:
            owners.setdefault(token, []).append(unit)
    singles = {
        str(unit.get("source") or "").casefold(): unit
        for unit in eligible
        if len(str(unit.get("source") or "").split()) == 1
        and len(str(unit.get("source") or "")) >= 2
        and str(unit.get("source") or "").casefold() not in _MERGE_STOPWORDS
    }
    consumed: set[int] = set()
    for token, owned in owners.items():
        if len(owned) != 1:
            continue
        owner = owned[0]
        if id(owner) in consumed:
            continue
        single = singles.get(token)
        if single is None or single is owner or id(single) in consumed:
            continue
        if str(single.get("usage") or "") != str(owner.get("usage") or ""):
            continue
        if str(single.get("source") or "").casefold() in {
                alias.casefold() for alias in owner.get("aliases") or []}:
            continue
        merged = _merge_units(owner, [single])
        owner.clear()
        owner.update(merged)
        consumed.add(id(single))
    return [unit for unit in units if id(unit) not in consumed]


def _recover_source_form(keys: Sequence[str],
                         records: Sequence[Mapping[str, Any]],
                         glossary: Sequence[Mapping[str, Any]],
                         paragraphs: Sequence[str]) -> str:
    wanted = set(keys)
    for entry in glossary:
        for form in [entry.get("source"), *(entry.get("source_aliases") or [])]:
            if _form_keys(form) & wanted:
                return _clean(form)
    for record in records:
        for form in [record.get("source_form"), *(record.get("aliases") or [])]:
            if _form_keys(form) & wanted:
                return _clean(form)
    for key in keys:
        if not key:
            continue
        pattern = re.compile(re.escape(key), re.IGNORECASE)
        for text in paragraphs:
            match = pattern.search(str(text or ""))
            if match:
                return _clean(match.group(0))
    return _clean(keys[0]) if keys else ""


def _apply_concept_cards(units: list[dict[str, Any]],
                         state: Mapping[str, Any],
                         paragraphs: Sequence[str]) -> list[dict[str, Any]]:
    decisions = concept_cards.normalize_concept_decisions(
        state.get("concept_decisions"))
    if decisions.get("disabled") or not decisions.get("cards"):
        return units
    records = [dict(item) for item in state.get("entity_registry") or []
               if isinstance(item, Mapping)]
    glossary = _glossary_entries(state)
    output = list(units)
    for card_id, card in sorted(decisions["cards"].items()):
        member_keys = set(card.get("member_keys") or [])
        if not member_keys:
            continue
        matched = [
            unit for unit in output
            if str(unit.get("usage") or "") != USAGE_WORK_TITLE
            and not terminology.has_title_marks(unit.get("preferred_target"))
            and (_unit_keys(unit) & member_keys)
        ]
        card_target = _clean(card.get("preferred_target"))
        if matched:
            matched.sort(key=lambda unit: (
                0 if str(unit.get("preferred_target") or "").casefold()
                == card_target.casefold() and card_target else 1,
                0 if unit.get("kind") == "entity" else 1,
                -len(str(unit.get("source") or "").split()),
                -len(unit.get("_hints") or []),
                str(unit.get("source") or "").casefold(),
            ))
            primary = matched[0]
            merged = _merge_units(primary, matched[1:])
            matched_ids = {id(unit) for unit in matched}
            output = [unit for unit in output if id(unit) not in matched_ids]
            merged["kind"] = "concept"
            merged["origins"] = sorted(set(merged.get("origins") or [])
                                       | {"concept_decision"})
            if card_target:
                merged["preferred_target"] = card_target
            merged["keep_variants"] = bool(card.get("keep_variants"))
            merged["exceptions"] = [dict(item) for item in card.get("exceptions") or []
                                    if isinstance(item, Mapping)]
            merged["concept_card_id"] = card_id
            merged["decided_at"] = _clean(card.get("decided_at"), 80)
            if card.get("note"):
                merged["note"] = _clean(card.get("note"), 1000)
            merged["member_keys"] = sorted(member_keys)
            output.append(merged)
            continue
        source = _recover_source_form(sorted(member_keys), records, glossary,
                                      paragraphs)
        if not source:
            continue
        aliases: list[str] = []
        forbidden: list[str] = []
        for entry in glossary:
            if _form_keys(entry.get("source")) & member_keys:
                _add_unique(aliases, [entry.get("source")])
                _add_unique(forbidden, entry.get("forbidden") or [])
        output.append({
            "id": card_id,
            "kind": "concept",
            "source": source,
            "aliases": [form for form in aliases
                        if form.casefold() != source.casefold()],
            "preferred_target": card_target,
            "forbidden": forbidden,
            "scope": "document",
            "behavior": "translate",
            "usage": USAGE_PLAIN,
            "entity_type": "named_concept",
            "domain": "",
            "note": _clean(card.get("note"), 1000),
            "origins": ["concept_decision"],
            "source_status": "confirmed",
            "provenance": "human_decision",
            "members": [{
                "id": card_id,
                "source": source,
                "preferred_target": card_target,
                "status": "confirmed",
                "origin": "concept_decision",
                "usage": USAGE_PLAIN,
            }],
            "evidence": [],
            "_hints": [],
            "keep_variants": bool(card.get("keep_variants")),
            "exceptions": [dict(item) for item in card.get("exceptions") or []
                           if isinstance(item, Mapping)],
            "concept_card_id": card_id,
            "decided_at": _clean(card.get("decided_at"), 80),
            "member_keys": sorted(member_keys),
        })
    return output


def _authority_units(state: Mapping[str, Any],
                     paragraphs: Sequence[str] = ()) -> list[dict[str, Any]]:
    units: list[dict[str, Any]] = []
    registry = EntityRegistry(state.get("entity_registry") or [])
    for record in registry.records:
        if str(record.get("status") or "") not in _CONFIRMED_ENTITY_STATUSES:
            continue
        unit = _entity_unit(record)
        if unit is not None:
            units.append(unit)
    for entry in _glossary_entries(state):
        if str(entry.get("status") or "") != "locked":
            continue
        if str(entry.get("behavior") or "translate") != "translate":
            continue
        unit = _term_unit(entry)
        if unit is not None:
            units.append(unit)
    units = _dedupe_units(units)
    units = _merge_full_names(units)
    units = _apply_concept_cards(units, state, paragraphs)
    return _dedupe_units(units)


def _occurrence_indexes(unit: Mapping[str, Any],
                         paragraphs: Sequence[str]) -> list[int]:
    forms = _matching_forms(unit)
    if not forms:
        return []
    if paragraphs:
        return [
            index for index, text in enumerate(paragraphs)
            if text and any(terminology.term_matches(form, text) for form in forms)
        ]
    return sorted({int(value) for value in unit.get("_hints") or []
                   if isinstance(value, int) and not isinstance(value, bool)
                   and value >= 0})


def _entry_id(unit: Mapping[str, Any]) -> str:
    if unit.get("kind") == "concept" and unit.get("concept_card_id"):
        return str(unit.get("id") or unit.get("concept_card_id"))
    return _unit_id(unit)


def _public_entry(unit: Mapping[str, Any], paragraphs: Sequence[str]) -> dict[str, Any]:
    segments = _occurrence_indexes(unit, paragraphs)
    if not segments and unit.get("_hints"):
        segments = sorted({int(value) for value in unit.get("_hints") or []
                           if isinstance(value, int) and not isinstance(value, bool)
                           and value >= 0})
    target = _clean(unit.get("preferred_target"))
    kind = str(unit.get("kind") or "term")
    aliases = list(unit.get("aliases") or [])
    members = [dict(member) for member in unit.get("members") or []
               if isinstance(member, Mapping)]
    entry = {
        "id": _entry_id(unit),
        "kind": kind,
        "category": (
            "concept" if kind == "concept"
            else str(unit.get("entity_type") or (unit.get("domain") or kind))
            or kind),
        "source": str(unit.get("source") or ""),
        "aliases": aliases,
        "source_aliases": list(aliases),
        "preferred_target": target,
        "target": target,
        "proposed_target": "",
        "status": "confirmed",
        "confirmed": True,
        "needs_verification": False,
        "locked": True,
        "source_status": str(unit.get("source_status") or "locked"),
        "occurrence_count": len(segments),
        "occurrences": len(segments),
        "segments": segments,
        "segment_indexes": list(segments),
        "scope": str(unit.get("scope") or "document"),
        "behavior": str(unit.get("behavior") or "translate"),
        "usage": str(unit.get("usage") or USAGE_PLAIN),
        "entity_type": str(unit.get("entity_type") or ""),
        "domain": str(unit.get("domain") or ""),
        "note": str(unit.get("note") or ""),
        "forbidden": list(unit.get("forbidden") or []),
        "origins": sorted(set(unit.get("origins") or [])),
        "evidence": list(unit.get("evidence") or []),
        "members": members,
        "conflicts": list(unit.get("conflicts") or []),
        "keep_variants": bool(unit.get("keep_variants")),
        "exceptions": list(unit.get("exceptions") or []),
        "member_keys": list(unit.get("member_keys") or []),
        "provenance": str(unit.get("provenance") or ""),
    }
    if unit.get("alias_targets"):
        entry["alias_targets"] = dict(unit.get("alias_targets") or {})
    if unit.get("concept_card_id"):
        entry["concept_card_id"] = str(unit.get("concept_card_id"))
    if unit.get("decided_at"):
        entry["decided_at"] = str(unit.get("decided_at"))
    return entry


def _candidate_pool(state: Mapping[str, Any], paragraphs: Sequence[str],
                    limit: int) -> list[dict[str, Any]]:
    section_digests = state.get("section_digests")
    if not isinstance(section_digests, (list, tuple)):
        section_digests = None
    raw: list[dict[str, Any]] = []
    if paragraphs:
        try:
            raw = list(terminology.build_document_term_candidates(
                list(paragraphs), section_digests, limit=0))
        except Exception:  # noqa: BLE001 - candidate aggregation must not break the view
            raw = []
    pool: dict[str, dict[str, Any]] = {}
    for item in raw:
        source = _clean(item.get("source"))
        if not source:
            continue
        key = source.casefold()
        pool[key] = {
            "source": source,
            "aliases": [_clean(alias) for alias in item.get("source_aliases") or []
                        if _clean(alias)],
            "segments": sorted({int(value) for value in item.get("occurrences") or []
                                if isinstance(value, int) and not isinstance(value, bool)
                                and value >= 0}),
            "digest_support": int(item.get("digest_support") or 0),
            "origins": set(item.get("origins") or []),
            "proposed_target": "",
            "entity_type": "",
            "scope": "document",
            "behavior": "translate",
            "domain": "",
            "forbidden": [],
            "note": "",
            "id": "",
            "member_keys": [],
        }
    for entry in _glossary_entries(state):
        status = str(entry.get("status") or "")
        if status in {"locked", "rejected"}:
            continue
        if str(entry.get("behavior") or "translate") != "translate":
            continue
        source = _clean(entry.get("source"))
        if not source:
            continue
        key = source.casefold()
        existing = pool.get(key)
        proposed = _clean(entry.get("preferred") or entry.get("target"))
        if existing is None:
            forms = terminology.matching_source_forms(entry)
            segments = [
                index for index, text in enumerate(paragraphs)
                if text and any(terminology.term_matches(form, text) for form in forms)
            ] if paragraphs else sorted({
                int(value) for value in entry.get("occurrences") or []
                if isinstance(value, int) and not isinstance(value, bool) and value >= 0
            })
            pool[key] = {
                "source": source,
                "aliases": [_clean(alias) for alias in entry.get("source_aliases") or []
                            if _clean(alias)],
                "segments": segments,
                "digest_support": 0,
                "origins": {"glossary_candidate"},
                "proposed_target": proposed,
                "entity_type": "",
                "scope": str(entry.get("scope") or "document"),
                "behavior": str(entry.get("behavior") or "translate"),
                "domain": _clean(entry.get("domain"), 80),
                "forbidden": [_clean(value) for value in entry.get("forbidden") or []
                              if _clean(value)],
                "note": _clean(entry.get("note"), 1000),
                "id": _clean(entry.get("id") or ""),
                "member_keys": [],
            }
        else:
            _add_unique(existing["aliases"], entry.get("source_aliases") or [])
            _add_unique(existing["forbidden"], entry.get("forbidden") or [])
            existing["origins"].add("glossary_candidate")
            if proposed and not existing.get("proposed_target"):
                existing["proposed_target"] = proposed
            if entry.get("id"):
                existing["id"] = _clean(entry.get("id"))
            if entry.get("domain") and not existing.get("domain"):
                existing["domain"] = _clean(entry.get("domain"), 80)
            if entry.get("note"):
                existing["note"] = _clean(entry.get("note"), 1000)
    for record in EntityRegistry(state.get("entity_registry") or []).records:
        status = str(record.get("status") or "")
        if status in _CONFIRMED_ENTITY_STATUSES or status == "rejected":
            continue
        source = _clean(record.get("source_form"))
        if not source:
            continue
        key = source.casefold()
        existing = pool.get(key)
        aliases = [_clean(alias) for alias in record.get("aliases") or []
                   if _clean(alias)]
        proposed = _clean(record.get("preferred_target")
                          or record.get("observed_target"))
        if existing is None:
            forms = terminology.matching_source_forms({
                "source": source, "source_aliases": aliases})
            segments = [
                index for index, text in enumerate(paragraphs)
                if text and any(terminology.term_matches(form, text)
                                for form in forms)
            ] if paragraphs else sorted({
                int(value) for value in record.get("occurrences") or []
                if isinstance(value, int) and not isinstance(value, bool)
                and value >= 0
            })
            pool[key] = {
                "source": source,
                "aliases": aliases,
                "segments": segments,
                "digest_support": 0,
                "origins": {"entity_observation"},
                "proposed_target": proposed,
                "entity_type": str(record.get("entity_type") or "other_proper_noun"),
                "scope": str(record.get("scope") or "document"),
                "behavior": str(record.get("behavior") or "translate"),
                "domain": "",
                "forbidden": [],
                "note": _clean(record.get("notes") or record.get("note"), 1000),
                "id": _clean(record.get("id") or ""),
                "member_keys": [],
            }
        else:
            _add_unique(existing["aliases"], aliases)
            existing["origins"].add("entity_observation")
            if proposed and not existing.get("proposed_target"):
                existing["proposed_target"] = proposed
            if record.get("entity_type") and not existing.get("entity_type"):
                existing["entity_type"] = str(record.get("entity_type"))
            if record.get("id") and not existing.get("id"):
                existing["id"] = _clean(record.get("id"))
            if not existing.get("note"):
                existing["note"] = _clean(
                    record.get("notes") or record.get("note"), 1000)
    ordered = sorted(
        pool.values(),
        key=lambda item: (
            -len(item.get("segments") or []),
            -int(item.get("digest_support") or 0),
            str(item.get("source") or "").casefold(),
            str(item.get("source") or ""),
        ),
    )
    cap = max(0, int(limit or 0))
    return ordered[:cap] if cap else ordered


def _candidate_entry(candidate: Mapping[str, Any]) -> dict[str, Any]:
    source = str(candidate.get("source") or "")
    segments = [int(value) for value in candidate.get("segments") or []]
    origins = sorted(set(candidate.get("origins") or []))
    proposed = _clean(candidate.get("proposed_target"))
    if "section_term" in origins or origins == ["glossary_candidate"]:
        kind = "term"
    elif "section_entity" in origins or "proper_noun_scan" in origins \
            or "book_title" in origins or "entity_observation" in origins:
        kind = "entity"
    else:
        kind = "term"
    entity_type = str(candidate.get("entity_type") or "")
    if kind == "entity" and not entity_type:
        entity_type = "other_proper_noun"
    note = _clean(candidate.get("note"), 1000)
    if proposed:
        note = ("待核实：候选译名尚未经人工确认" if not note
                else note if "待核实" in note else f"{note}；待核实")
    else:
        note = ("待核实：尚无依据译名" if not note
                else note if "待核实" in note else f"{note}；待核实")
    return {
        "id": str(candidate.get("id") or "") or f"candidate:{_digest(source.casefold())}",
        "kind": kind,
        "category": (entity_type if kind == "entity" else kind) or kind,
        "source": source,
        "aliases": list(candidate.get("aliases") or []),
        "source_aliases": list(candidate.get("aliases") or []),
        "preferred_target": "",
        "target": "",
        "proposed_target": proposed,
        "status": "candidate",
        "confirmed": False,
        "needs_verification": True,
        "locked": False,
        "source_status": "candidate",
        "occurrence_count": len(segments),
        "occurrences": len(segments),
        "segments": segments,
        "segment_indexes": list(segments),
        "scope": str(candidate.get("scope") or "document"),
        "behavior": str(candidate.get("behavior") or "translate"),
        "usage": USAGE_PLAIN,
        "entity_type": entity_type,
        "domain": str(candidate.get("domain") or ""),
        "note": note,
        "forbidden": list(candidate.get("forbidden") or []),
        "origins": origins,
        "evidence": [],
        "members": [],
        "conflicts": [],
        "keep_variants": False,
        "exceptions": [],
        "member_keys": list(candidate.get("member_keys") or []),
        "provenance": "pending_candidate",
        "digest_support": int(candidate.get("digest_support") or 0),
    }


def _relations_for(paragraphs: Sequence[str]) -> list[dict[str, Any]]:
    if not paragraphs:
        return []
    try:
        extracted = character_relations.extract_character_relations(list(paragraphs))
    except Exception:  # noqa: BLE001 - relation extraction must not break the view
        return []
    relations = []
    for item in extracted:
        row = dict(item)
        segment = row.get("segment")
        row["evidence_segment"] = segment
        row["evidence_quote"] = str(row.get("quote") or "")
        relations.append(row)
    return relations


def _confirmed_overlap(confirmed: Sequence[Mapping[str, Any]],
                       candidate: Mapping[str, Any]) -> Optional[Mapping[str, Any]]:
    keys = _form_keys(candidate.get("source"))
    for alias in candidate.get("aliases") or []:
        keys.update(_form_keys(alias))
    if not keys:
        return None
    for entry in confirmed:
        entry_keys = _form_keys(entry.get("source"))
        for alias in entry.get("aliases") or []:
            entry_keys.update(_form_keys(alias))
        if keys & entry_keys:
            return entry
    return None


def build_book_bible(state: Optional[Mapping[str, Any]], *,
                     paragraphs: Optional[Sequence[Any]] = None,
                     section_digests: Optional[Sequence[Any]] = None,
                     limit: int = CANDIDATE_LIMIT,
                     include_candidates: bool = True,
                     include_relations: bool = True) -> dict[str, Any]:
    """Build a deterministic, read-only Book Bible view from *state*."""
    state = state if isinstance(state, Mapping) else {}
    texts = _paragraphs(state, paragraphs)
    if section_digests is not None:
        state = dict(state)
        state["section_digests"] = list(section_digests)
    units = _authority_units(state, texts)
    confirmed: list[dict[str, Any]] = []
    for unit in units:
        entry = _public_entry(unit, texts)
        if not entry.get("confirmed"):
            continue
        confirmed.append(entry)
    candidates: list[dict[str, Any]] = []
    candidate_limit = max(0, int(CANDIDATE_LIMIT if limit is None else limit))
    if include_candidates and candidate_limit:
        for candidate in _candidate_pool(state, texts, 0):
            overlap = _confirmed_overlap(confirmed, candidate)
            if overlap is not None:
                continue
            candidates.append(_candidate_entry(candidate))
            if len(candidates) >= candidate_limit:
                break
    confirmed.sort(key=lambda item: (
        -int(item.get("occurrence_count") or 0),
        str(item.get("source") or "").casefold(),
        str(item.get("kind") or ""),
        str(item.get("id") or ""),
    ))
    candidates.sort(key=lambda item: (
        -int(item.get("occurrence_count") or 0),
        -int(item.get("digest_support") or 0),
        str(item.get("source") or "").casefold(),
        str(item.get("source") or ""),
    ))
    entries = sorted(
        [*confirmed, *candidates],
        key=lambda item: (
            -int(item.get("occurrence_count") or 0),
            0 if item.get("confirmed") else 1,
            str(item.get("source") or "").casefold(),
            str(item.get("kind") or ""),
            str(item.get("id") or ""),
        ),
    )
    relations = _relations_for(texts) if include_relations else []
    return {
        "version": BIBLE_VERSION,
        "document_type": "book_bible",
        "entries": entries,
        "confirmed": confirmed,
        "candidates": candidates,
        "relations": relations,
        "stats": {
            "entries": len(entries),
            "confirmed": len(confirmed),
            "candidates": len(candidates),
            "relations": len(relations),
            "candidate_limit": candidate_limit,
        },
    }


def book_bible_view(state: Optional[Mapping[str, Any]], **kwargs: Any) -> dict[str, Any]:
    return build_book_bible(state, **kwargs)


def confirmed_entries(state: Optional[Mapping[str, Any]], **kwargs: Any) -> list[dict[str, Any]]:
    kwargs.setdefault("include_candidates", False)
    kwargs.setdefault("include_relations", False)
    return list(build_book_bible(state, **kwargs).get("confirmed") or [])


def candidate_entries(state: Optional[Mapping[str, Any]], **kwargs: Any) -> list[dict[str, Any]]:
    kwargs.setdefault("include_candidates", True)
    kwargs.setdefault("include_relations", False)
    return list(build_book_bible(state, **kwargs).get("candidates") or [])


def _authority_glossary_entry(unit: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    if unit.get("kind") == "entity":
        return None
    original = unit.get("_entry")
    if isinstance(original, Mapping):
        entry = dict(original)
        entry["status"] = "locked"
        entry["source_aliases"] = list(unit.get("aliases") or [])
        entry["preferred"] = str(unit.get("preferred_target") or "")
        entry["target"] = entry["preferred"]
        if unit.get("forbidden"):
            entry["forbidden"] = list(unit.get("forbidden") or [])
        if unit.get("kind") == "concept":
            entry["origin"] = "concept_decision"
            if unit.get("keep_variants"):
                entry["keep_variants"] = True
            if unit.get("exceptions"):
                entry["exceptions"] = list(unit.get("exceptions") or [])
            if unit.get("note"):
                entry["note"] = str(unit.get("note") or "")
        return entry
    if unit.get("kind") != "concept":
        return None
    if any(isinstance(member, Mapping)
           and member.get("origin") == "entity_registry"
           for member in unit.get("members") or []):
        return None
    source = _clean(unit.get("source"))
    if not source:
        return None
    entry = {
        "id": str(unit.get("id") or "") or f"concept:{_digest(source)}",
        "source": source,
        "source_aliases": list(unit.get("aliases") or []),
        "preferred": str(unit.get("preferred_target") or ""),
        "target": str(unit.get("preferred_target") or ""),
        "status": "locked",
        "behavior": str(unit.get("behavior") or "translate"),
        "scope": str(unit.get("scope") or "document"),
        "forbidden": list(unit.get("forbidden") or []),
        "note": str(unit.get("note") or ""),
        "origin": "concept_decision",
        "usage": str(unit.get("usage") or USAGE_PLAIN),
    }
    if unit.get("keep_variants"):
        entry["keep_variants"] = True
    if unit.get("exceptions"):
        entry["exceptions"] = list(unit.get("exceptions") or [])
    return entry


def confirmed_glossary_entries(state: Optional[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Locked glossary-like entries for repair/retrospective consumers.

    Contains the original locked terms plus concept-only human decisions that
    have no glossary/entity record.  Pending candidates are never included.
    """
    state = state if isinstance(state, Mapping) else {}
    output: list[dict[str, Any]] = []
    positions: dict[str, int] = {}
    for entry in _glossary_entries(state):
        if str(entry.get("status") or "") != "locked":
            continue
        if str(entry.get("behavior") or "translate") != "translate":
            continue
        item = dict(entry)
        item["status"] = "locked"
        identifier = str(item.get("id") or item.get("source") or "")
        if identifier and identifier not in positions:
            positions[identifier] = len(output)
            output.append(item)
    for unit in _authority_units(state):
        entry = _authority_glossary_entry(unit)
        if entry is None:
            continue
        identifier = str(entry.get("id") or entry.get("source") or "")
        if not identifier:
            continue
        if identifier in positions:
            output[positions[identifier]] = entry
        else:
            positions[identifier] = len(output)
            output.append(entry)
    return output


def confirmed_entity_records(state: Optional[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Confirmed entity-like records (including concept-only decisions).

    Full name and unambiguously owned surname/given-name records are merged
    into one record with the short forms as aliases; ambiguous ownership is
    never guessed.
    """
    state = state if isinstance(state, Mapping) else {}
    output: list[dict[str, Any]] = []
    for unit in _authority_units(state):
        members = [dict(member) for member in unit.get("members") or []
                   if isinstance(member, Mapping)]
        has_entity = any(str(member.get("origin") or "") == "entity_registry"
                         for member in members) or unit.get("kind") == "entity"
        if not has_entity:
            continue
        original = next((record for record in
                         (unit.get("members") or [])
                         if isinstance(record, Mapping)
                         and record.get("origin") == "entity_registry"), {})
        observations = [
            {"target": _clean(item.get("target") or item.get("observed_target")),
             "segment_id": item.get("segment_id"),
             "provenance": _clean(item.get("provenance"), 80) or "human_locked"}
            for item in unit.get("evidence") or []
            if isinstance(item, Mapping)
            and _clean(item.get("target") or item.get("observed_target"))
        ]
        if (unit.get("preferred_target") and not any(
                str(item.get("target") or "").casefold()
                == str(unit.get("preferred_target") or "").casefold()
                for item in observations)):
            observations.insert(0, {
                "target": _clean(unit.get("preferred_target")),
                "segment_id": None,
                "provenance": "human_locked",
            })
        record = {
            "id": str(unit.get("id") or original.get("id") or "")
            or f"entity-{_digest(unit.get('source'))}",
            "source_form": str(unit.get("source") or ""),
            "preferred_target": str(unit.get("preferred_target") or ""),
            "observed_target": str(unit.get("preferred_target") or ""),
            "entity_type": str(unit.get("entity_type") or "named_concept"),
            "behavior": str(unit.get("behavior") or "translate"),
            "aliases": list(unit.get("aliases") or []),
            "occurrences": sorted({
                int(value) for member in members
                for value in (member.get("occurrences") or [])
                if isinstance(value, int) and not isinstance(value, bool) and value >= 0
            } | {
                int(item.get("segment_id")) for item in observations
                if isinstance(item.get("segment_id"), int)
                and not isinstance(item.get("segment_id"), bool)
                and item.get("segment_id") >= 0
            }),
            "scope": str(unit.get("scope") or "document"),
            "provenance": "human_locked",
            "status": "locked",
            "confidence": 1.0,
            "notes": str(unit.get("note") or ""),
            "observations": observations,
            "conflicts": list(unit.get("conflicts") or []),
            "segment_exceptions": [],
        }
        output.append(record)
    return output


def glossary_authorities(state: Optional[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return confirmed_glossary_entries(state)


def known_target_forms(state: Optional[Mapping[str, Any]]) -> list[str]:
    forms: list[str] = []
    for unit in _authority_units(state if isinstance(state, Mapping) else {}):
        _add_unique(forms, _target_forms(unit))
        _add_unique(forms, (unit.get("alias_targets") or {}).values())
    return forms


def _merge_markdown_cell(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).replace("|", "\\|").strip()


def _markdown_entry_row(entry: Mapping[str, Any]) -> str:
    aliases = "、".join(entry.get("aliases") or [])
    target = str(entry.get("preferred_target") or "")
    if not target and entry.get("proposed_target"):
        target = f"（候选）{entry.get('proposed_target')}"
    if not target:
        target = "待核实"
    kind = str(entry.get("category") or entry.get("kind") or "")
    status = "已确认" if entry.get("confirmed") else "待确认"
    note = str(entry.get("note") or "")
    if aliases:
        note = f"{note}（别名：{aliases}）" if note else f"别名：{aliases}"
    return "| " + " | ".join(_merge_markdown_cell(value) for value in (
        entry.get("source"), target, kind, entry.get("occurrence_count"),
        status, note)) + " |"


def render_markdown(bible: Mapping[str, Any]) -> str:
    """Render a Book Bible dict as deterministic Markdown."""
    data = bible if isinstance(bible, Mapping) and "entries" in bible \
        else build_book_bible(bible if isinstance(bible, Mapping) else {})
    confirmed = [entry for entry in data.get("entries") or []
                 if isinstance(entry, Mapping) and entry.get("confirmed")]
    candidates = [entry for entry in data.get("entries") or []
                  if isinstance(entry, Mapping) and not entry.get("confirmed")]
    lines = ["# 全书设定集", ""]
    lines.append(f"已确认 {len(confirmed)} 条；待确认候选 {len(candidates)} 条。")
    lines.append("")
    lines.append("## 已确认条目（按出现次数排序）")
    lines.append("")
    if confirmed:
        lines.append("| 名称 | 译名 | 类别 | 出现 | 状态 | 说明 |")
        lines.append("| --- | --- | --- | --- | --- | --- |")
        lines.extend(_markdown_entry_row(entry) for entry in confirmed)
    else:
        lines.append("（暂无已确认条目）")
    lines.append("")
    lines.append("## 待确认候选（按出现次数排序）")
    lines.append("")
    if candidates:
        lines.append("| 名称 | 候选译名 | 类别 | 出现 | 状态 | 说明 |")
        lines.append("| --- | --- | --- | --- | --- | --- |")
        lines.extend(_markdown_entry_row(entry) for entry in candidates)
    else:
        lines.append("（暂无待确认候选）")
    lines.append("")
    lines.append("## 人物关系（仅原文明确表述）")
    lines.append("")
    relations = [item for item in data.get("relations") or []
                 if isinstance(item, Mapping)]
    if relations:
        for item in relations:
            segment = item.get("segment")
            segment_text = (f"第 {int(segment) + 1} 段"
                            if isinstance(segment, int) and not isinstance(segment, bool)
                            else "段未知")
            quote = _merge_markdown_cell(item.get("quote"))
            lines.append(
                f"- {item.get('subject')} → {item.get('object')}："
                f"{item.get('relation')}（{segment_text}：{quote}）")
    else:
        lines.append("（暂无有依据的人物关系）")
    lines.append("")
    return "\n".join(lines)


def render_json(bible: Mapping[str, Any]) -> str:
    data = bible if isinstance(bible, Mapping) and "entries" in bible \
        else build_book_bible(bible if isinstance(bible, Mapping) else {})
    return json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def export_book_bible(source: Mapping[str, Any], path: str | Path, *,
                      format: Optional[str] = None) -> str:
    """Export a Book Bible (or derive it from state) as Markdown or JSON."""
    data = (source if isinstance(source, Mapping) and "entries" in source
            else build_book_bible(source if isinstance(source, Mapping) else {}))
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
    target.write_text(text, encoding="utf-8")
    return str(target)
