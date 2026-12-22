"""Whole-book entity/term setting summary (Book Bible prototype, #676/#273).

The view is derived on demand from state that already exists:

* locked glossary entries (terms and titles), distinguishing human-confirmed
  entries from automatically frozen terms (``provenance=auto_frozen``);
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

import copy
import hashlib
import json
import re
from dataclasses import replace as _dc_replace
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
    "is_auto_locked_entry",
    "candidate_entries",
    "confirmed_glossary_entries",
    "confirmed_entity_records",
    "approval_snapshot",
    "approved_rule_records",
    "approved_rule_set",
    "approved_rules",
    "bible_entities",
    "bible_occurrence_records",
    "bible_occurrences",
    "bible_rule_set",
    "bible_rules",
    "occurrence_records",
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


def _is_auto_frozen_provenance(value: Any) -> bool:
    return str(value or "").strip() == "auto_frozen"


def is_auto_locked_entry(entry: Mapping[str, Any]) -> bool:
    """Whether a Book Bible entry is locked automatically, not by a human."""
    if entry.get("confirmed") is True:
        return False
    if entry.get("auto_locked") is True:
        return True
    if entry.get("auto_locked") is False:
        return False
    if _is_auto_frozen_provenance(entry.get("provenance")):
        return True
    if _is_auto_frozen_provenance(entry.get("origin")):
        return True
    return str(entry.get("status") or "").strip() == "auto_locked"


_HUMAN_GLOSSARY_ACTION_NAMES = frozenset({
    "glossary_entry_updated",
    "glossary_status_updated",
})
_NON_HUMAN_ACTOR_TOKENS = frozenset({
    "pipeline", "source_update", "system", "worker", "auto", "auto_repair",
    "deterministic", "scheduler", "model", "llm", "ai", "assistant", "bot",
    "gpt", "claude", "deepseek", "agent", "rule", "mcp",
    "系统", "自动", "自动流程", "模型", "规则",
})


def _is_human_action(action: Mapping[str, Any]) -> bool:
    actor_type = str(action.get("actor_type") or "").strip().casefold()
    if actor_type and actor_type not in {"human", "user"}:
        return False
    actor = str(action.get("actor") or "").strip().casefold()
    if not actor:
        return False
    if actor in _NON_HUMAN_ACTOR_TOKENS:
        return False
    for token in _NON_HUMAN_ACTOR_TOKENS:
        if actor.startswith(f"{token}:") or actor.startswith(f"{token}_") \
                or actor.startswith(f"{token}-"):
            return False
    return True


def _human_modified_glossary_ids(state: Mapping[str, Any]) -> set[str]:
    modified: set[str] = set()
    for action in state.get("human_actions") or ():
        if not isinstance(action, Mapping):
            continue
        if str(action.get("action") or "").strip() \
                not in _HUMAN_GLOSSARY_ACTION_NAMES:
            continue
        finding_id = str(action.get("finding_id") or "").strip()
        if not finding_id.startswith("glossary:"):
            continue
        entry_id = finding_id[len("glossary:"):]
        if entry_id and _is_human_action(action):
            modified.add(entry_id)
    return modified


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


def _public_entry(unit: Mapping[str, Any], paragraphs: Sequence[str],
                  *, human_modified_ids: Optional[set[str]] = None
                  ) -> dict[str, Any]:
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
    entry_id = _entry_id(unit)
    provenance = str(unit.get("provenance") or "")
    human_modified = bool(entry_id and human_modified_ids
                          and entry_id in human_modified_ids)
    auto_locked = _is_auto_frozen_provenance(provenance) and not human_modified
    entry = {
        "id": entry_id,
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
        "status": "auto_locked" if auto_locked else "confirmed",
        "confirmed": not auto_locked,
        "auto_locked": auto_locked,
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
        "provenance": provenance,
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
            segments = [
                index for index, text in enumerate(paragraphs)
                if text and terminology.entry_matches(entry, text)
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
            segments = [
                index for index, text in enumerate(paragraphs)
                if text and terminology.entry_matches(
                    {"source": source, "source_aliases": aliases}, text)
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
        "auto_locked": False,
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
    human_modified_ids = _human_modified_glossary_ids(state)
    confirmed: list[dict[str, Any]] = []
    auto_locked: list[dict[str, Any]] = []
    for unit in units:
        entry = _public_entry(unit, texts,
                              human_modified_ids=human_modified_ids)
        if entry.get("confirmed"):
            confirmed.append(entry)
        elif is_auto_locked_entry(entry):
            auto_locked.append(entry)
    authorities = [*confirmed, *auto_locked]
    candidates: list[dict[str, Any]] = []
    candidate_limit = max(0, int(CANDIDATE_LIMIT if limit is None else limit))
    if include_candidates and candidate_limit:
        for candidate in _candidate_pool(state, texts, 0):
            overlap = _confirmed_overlap(authorities, candidate)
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
    auto_locked.sort(key=lambda item: (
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
        [*confirmed, *auto_locked, *candidates],
        key=lambda item: (
            -int(item.get("occurrence_count") or 0),
            (0 if item.get("confirmed")
             else 1 if is_auto_locked_entry(item) else 2),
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
        "auto_locked": auto_locked,
        "candidates": candidates,
        "relations": relations,
        "stats": {
            "entries": len(entries),
            "confirmed": len(confirmed),
            "auto_locked": len(auto_locked),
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


APPROVAL_STATE_KEY = "book_bible_approval"


def approval_snapshot(state: Optional[Mapping[str, Any]]) -> Any:
    """Read-only copy of the approval payload (``None`` when absent)."""
    if not isinstance(state, Mapping):
        return None
    raw = state.get(APPROVAL_STATE_KEY)
    if raw is None:
        return None
    try:
        return copy.deepcopy(raw)
    except Exception:  # noqa: BLE001 - malformed old state must not crash
        return None


def _approval_binding(approval: Mapping[str, Any]) -> tuple[
        bool, str, set[str], dict[str, str]]:
    """Return (has_work_order, order_id, approved_versions, proposal_status)."""
    proposals = approval.get("proposals")
    proposal_status: dict[str, str] = {}
    if isinstance(proposals, Sequence) and not isinstance(
            proposals, (str, bytes)):
        for row in proposals:
            if not isinstance(row, Mapping):
                continue
            pid = _clean(row.get("proposal_id") or row.get("id"), 120)
            if pid:
                proposal_status[pid] = _clean(
                    row.get("status"), 40).casefold() or "proposed"
    work_order = approval.get("work_order")
    if not isinstance(work_order, Mapping):
        return False, "", set(), proposal_status
    order_id = _clean(work_order.get("order_id")
                      or work_order.get("id"), 120)
    status = _clean(work_order.get("status"), 40).casefold()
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
        if approved_version is not None:
            add_version(approved_version)
        else:
            add_version(work_order.get("version", 1))
    elif approved_version is not None and status != "rejected":
        add_version(approved_version)
    return True, order_id, versions, proposal_status


def _approval_row_allowed(row: Mapping[str, Any], *, has_work_order: bool,
                          order_id: str, approved_versions: set[str],
                          proposal_status: Mapping[str, str]) -> bool:
    if _clean(row.get("status"), 40).casefold() != "approved":
        return False
    if has_work_order and not approved_versions:
        return False
    rule_order_id = _clean(row.get("order_id")
                           or row.get("work_order_id"), 120)
    if has_work_order and rule_order_id and order_id \
            and rule_order_id != order_id:
        return False
    rule_version = row.get("order_version")
    if approved_versions and rule_version is not None \
            and not isinstance(rule_version, bool):
        token = str(rule_version).strip()
        try:
            token = str(int(token))
        except (TypeError, ValueError):
            pass
        if token not in approved_versions:
            return False
    source_pid = _clean(row.get("source_proposal_id")
                        or row.get("proposal_id"), 120)
    if source_pid:
        status = proposal_status.get(source_pid)
        if status is not None and status != "approved":
            return False
    return True


def approved_rule_records(state: Optional[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Approved rule rows from ``book_bible_approval`` (never pending ones).

    Only ``status=approved`` rows bound to an approved work-order version are
    returned.  Pending/rejected proposals and unapproved work orders never
    enter the production constraint projection.  The input state is untouched.
    """
    if not isinstance(state, Mapping):
        return []
    payload = state.get(APPROVAL_STATE_KEY)
    if not isinstance(payload, Mapping):
        return []
    schema_version = payload.get("schema_version")
    if schema_version is not None and not isinstance(schema_version, bool):
        try:
            if int(schema_version) > 1:
                # Future read-only payload: never interpret unknown rules.
                return []
        except (TypeError, ValueError):
            pass
    has_work_order, order_id, approved_versions, proposal_status = \
        _approval_binding(payload)
    if has_work_order and not approved_versions:
        return []

    rows: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    raw_rows = payload.get("approved_rules") or []
    if isinstance(raw_rows, Mapping):
        raw_rows = [raw_rows]
    if isinstance(raw_rows, Sequence) and not isinstance(
            raw_rows, (str, bytes)):
        for raw in raw_rows:
            if not isinstance(raw, Mapping):
                continue
            if not _approval_row_allowed(
                    raw, has_work_order=has_work_order, order_id=order_id,
                    approved_versions=approved_versions,
                    proposal_status=proposal_status):
                continue
            row = copy.deepcopy(dict(raw))
            rule_id = _clean(row.get("rule_id") or row.get("id"), 120)
            if rule_id:
                if rule_id in seen_ids:
                    continue
                seen_ids.add(rule_id)
            rows.append(row)

    # Approved address-rule/relation proposals are the approval transaction's
    # source projection; accept them only when explicitly approved and bound
    # to the approved work order, and only if no approved_rules row already
    # covers the same proposal.
    proposals = payload.get("proposals")
    represented = {
        _clean(row.get("source_proposal_id") or row.get("proposal_id")
               or row.get("rule_id") or row.get("id"), 120)
        for row in rows
    }
    if isinstance(proposals, Sequence) and not isinstance(
            proposals, (str, bytes)):
        for proposal in proposals:
            if not isinstance(proposal, Mapping):
                continue
            pid = _clean(proposal.get("proposal_id")
                         or proposal.get("id"), 120)
            if not pid or pid in represented:
                continue
            status = _clean(proposal.get("status"), 40).casefold()
            if status != "approved":
                continue
            if has_work_order and not _approval_row_allowed(
                    proposal, has_work_order=True, order_id=order_id,
                    approved_versions=approved_versions,
                    proposal_status=proposal_status):
                continue
            kind = _clean(proposal.get("kind")
                          or proposal.get("proposal_kind"), 40).casefold()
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
                base["subject"] = (proposal.get("source")
                                   or proposal.get("subject"))
                base["object"] = (proposal.get("addressee")
                                  or proposal.get("object")
                                  or proposal.get("target"))
                base["relation"] = (proposal.get("relation")
                                    or proposal.get("relation_key"))
                base["quote"] = ""
                rows.append(base)
                represented.add(pid)
    return rows


def _coerce_rule_scope(raw: Any, state: Mapping[str, Any]) -> Any:
    from . import book_bible_rules as _rules

    try:
        from . import book_bible_runtime as _runtime

        if hasattr(_runtime, "_coerce_scope"):
            return _runtime._coerce_scope(raw, state)
    except Exception:  # noqa: BLE001 - fall back to plain coercion
        pass
    try:
        return _rules.RuleScope.coerce(raw)
    except Exception:  # noqa: BLE001 - unknown scope must not leak globally
        return None


def _rule_from_record(record: Mapping[str, Any],
                      state: Mapping[str, Any]) -> Optional[Any]:
    from . import book_bible_rules as _rules

    if not isinstance(record, Mapping):
        return None
    if _clean(record.get("status"), 40).casefold() != "approved":
        return None
    scope = _coerce_rule_scope(record.get("scope"), state)
    if scope is None:
        return None
    rule_id = _clean(record.get("rule_id") or record.get("id"), 120)
    version = record.get("version", 1)
    source_segment = (record.get("source_segment")
                      if record.get("source_segment") is not None
                      else record.get("segment"))
    kind = _clean(record.get("kind"), 40).casefold()
    rendering = _clean(record.get("rendering")
                       or record.get("target")
                       or record.get("preferred_target"), 320)
    has_relation = (
        ("subject" in record or "person_a" in record)
        and ("object" in record or "person_b" in record)
        and not rendering)
    if kind in {"relation", "relation_fact", "relationfact", "fact"} \
            or has_relation:
        subject = _clean(record.get("subject")
                         or record.get("person_a")
                         or record.get("a"), 320)
        obj = _clean(record.get("object")
                     or record.get("person_b")
                     or record.get("b"), 320)
        relation = _clean(record.get("relation")
                          or record.get("relation_key")
                          or record.get("relation_type"), 120)
        if not subject or not obj or not relation:
            return None
        quote = _clean(record.get("quote"), 500)
        if not quote:
            for ev in record.get("evidence") or ():
                if isinstance(ev, Mapping) and _clean(ev.get("quote")):
                    quote = _clean(ev.get("quote"), 500)
                    break
        try:
            return _rules.RelationFact(
                subject=subject, object=obj, relation=relation,
                relation_key=record.get("relation_key"),
                status="approved", version=version, scope=scope,
                segment=source_segment, quote=quote,
                hard=bool(record.get("hard", False)),
                id=rule_id or None)
        except Exception:  # noqa: BLE001 - drop malformed approved rows
            return None
    forbidden = record.get("forbidden")
    if kind in {"hard_constraint", "hardconstraint", "constraint"} or (
            forbidden and not rendering):
        try:
            return _rules.HardConstraint(
                id=rule_id or None, status="approved", version=version,
                speaker=record.get("speaker") or record.get("from_speaker"),
                addressee=(record.get("addressee")
                           or record.get("object")
                           or record.get("person")),
                usage=record.get("usage") or record.get("use"),
                relation=record.get("relation"),
                scope=scope, rendering=rendering or None,
                forbidden=forbidden,
                exceptions=record.get("exceptions")
                or record.get("exception") or (),
                source_segment=source_segment,
                reason=_clean(record.get("reason"), 500))
        except Exception:  # noqa: BLE001
            return None
    if not rendering:
        return None
    addressee = (record.get("addressee") or record.get("object")
                 or record.get("person") or record.get("target_person"))
    speaker = record.get("speaker") or record.get("from_speaker")
    usage = record.get("usage") or record.get("use")
    relation = record.get("relation") or record.get("relation_type")
    try:
        return _rules.AddressRule(
            id=rule_id or None, status="approved", version=version,
            addressee=addressee, speaker=speaker, usage=usage,
            relation=relation, relation_key=record.get("relation_key"),
            scope=scope, rendering=rendering,
            exceptions=record.get("exceptions")
            or record.get("exception") or (),
            source_segment=source_segment)
    except Exception:  # noqa: BLE001 - malformed row never crashes preview
        return None


def approved_rules(state: Optional[Mapping[str, Any]]) -> list[Any]:
    """Approved production rules derived from ``book_bible_approval``."""
    state = state if isinstance(state, Mapping) else {}
    output: list[Any] = []
    seen: set[tuple[str, str]] = set()
    for record in approved_rule_records(state):
        rule = _rule_from_record(record, state)
        if rule is None:
            continue
        key = (type(rule).__name__, str(getattr(rule, "id", "")))
        if key in seen:
            continue
        seen.add(key)
        output.append(rule)
    return output


def approved_rule_set(state: Optional[Mapping[str, Any]]) -> Any:
    from . import book_bible_rules as _rules

    rules = approved_rules(state)
    return _rules.RuleSet(
        rules=tuple(rule for rule in rules
                    if isinstance(rule, _rules.AddressRule)),
        relations=tuple(rule for rule in rules
                        if isinstance(rule, _rules.RelationFact)),
        hard_constraints=tuple(rule for rule in rules
                               if isinstance(rule, _rules.HardConstraint)),
    )


def bible_rule_set(state: Optional[Mapping[str, Any]]) -> Any:
    """Confirmed runtime rules combined with approved Book Bible rules."""
    from . import book_bible_rules as _rules

    state = state if isinstance(state, Mapping) else {}
    approved = approved_rule_set(state)
    runtime_rule_set = _rules.RuleSet()
    try:
        from . import book_bible_runtime as _runtime

        runtime_rule_set = _runtime.derive_runtime(state).rule_set
    except Exception:  # noqa: BLE001 - runtime derivation is best-effort
        runtime_rule_set = _rules.RuleSet()
    rules: list[Any] = []
    relations: list[Any] = []
    hard: list[Any] = []
    seen: set[tuple[str, str]] = set()
    for rule_set in (runtime_rule_set, approved):
        for bucket, target in (
                (rule_set.rules, rules),
                (rule_set.relations, relations),
                (rule_set.hard_constraints, hard)):
            for item in bucket:
                key = (type(item).__name__, str(getattr(item, "id", "")))
                if key in seen:
                    continue
                seen.add(key)
                target.append(item)
    return _rules.RuleSet(
        rules=tuple(rules), relations=tuple(relations),
        hard_constraints=tuple(hard))


def bible_rules(state: Optional[Mapping[str, Any]]) -> list[Any]:
    rule_set = bible_rule_set(state)
    return [*rule_set.rules, *rule_set.relations, *rule_set.hard_constraints]


def bible_entities(state: Optional[Mapping[str, Any]]) -> list[Any]:
    """Entities recalled from confirmed state and approved address rules."""
    from . import book_bible_occurrences as _occurrences

    state = state if isinstance(state, Mapping) else {}
    entities: list[Any] = []
    existing_forms: set[str] = set()
    try:
        from . import book_bible_runtime as _runtime

        for entity in _runtime.derive_runtime(state).entities:
            entities.append(entity)
            existing_forms.update(form.casefold()
                                  for form in entity.match_forms())
    except Exception:  # noqa: BLE001
        pass
    by_id: dict[str, Any] = {
        str(entity.id): entity for entity in entities if getattr(entity, "id", "")
    }
    for record in approved_rule_records(state):
        kind = _clean(record.get("kind"), 40).casefold()
        if kind in {"relation", "relation_fact", "hard_constraint"}:
            continue
        addressee = _clean(record.get("addressee")
                           or record.get("object")
                           or record.get("person"), 320)
        if not addressee:
            continue
        forms = [addressee]
        for value in [record.get("source"),
                      *(record.get("aliases") or ())]:
            text = _clean(value, 320)
            if text and text.casefold() not in {
                    form.casefold() for form in forms}:
                forms.append(text)
        if all(form.casefold() in existing_forms
               or form.casefold() == addressee.casefold()
               for form in forms) and addressee.casefold() in existing_forms:
            continue
        if addressee.casefold() in existing_forms:
            continue
        entity = _occurrences.Entity(
            id=addressee, entity_type="person",
            aliases=tuple(forms), source=addressee)
        if entity.id in by_id:
            continue
        by_id[entity.id] = entity
        entities.append(entity)
        existing_forms.update(form.casefold() for form in entity.match_forms())
    return entities


def _chapter_for_segment_index(state: Mapping[str, Any],
                               index: Optional[int]) -> Optional[int]:
    if index is None:
        return None
    try:
        from . import book_bible_runtime as _runtime

        return _runtime._chapter_for_segment(state, index)
    except Exception:  # noqa: BLE001
        return None


def bible_occurrence_records(
    state: Optional[Mapping[str, Any]],
    *,
    occurrences: Any = None,
    segments: Any = None,
) -> list[Any]:
    """Occurrence records read from state or recalled from confirmed entities.

    Existing occurrence records on state are read verbatim (without adding any
    new state field).  When none are present, confirmed runtime entities and
    approved Book Bible rules are used to recall mentions; an occurrence whose
    role is uniquely determined by approved rules is marked confirmed.
    """
    from . import book_bible_occurrences as _occurrences

    if occurrences is not None:
        raw = [occurrences] if isinstance(
            occurrences, (Mapping, str, bytes)) else list(occurrences)
        return copy.deepcopy(raw)
    state = state if isinstance(state, Mapping) else {}
    for key in ("book_bible_occurrences", "occurrences"):
        stored = state.get(key)
        if isinstance(stored, Sequence) and not isinstance(
                stored, (str, bytes)) and stored:
            return copy.deepcopy(list(stored))

    source_map: dict[str, str] = {}
    segment_meta: dict[str, dict[str, Any]] = {}
    if segments is not None:
        if isinstance(segments, Mapping):
            pairs = segments.get("pairs")
            paras = segments.get("paras")
            if isinstance(pairs, Sequence) and not isinstance(
                    pairs, (str, bytes)):
                for index, pair in enumerate(pairs or ()):
                    if not isinstance(pair, Mapping):
                        continue
                    uid = _clean(pair.get("segment_uid")
                                 or pair.get("uid")
                                 or pair.get("segment_id"), 120) or str(index)
                    source_map[uid] = str(pair.get("source") or "")
                    segment_meta[uid] = dict(pair)
            elif isinstance(paras, Sequence) and not isinstance(
                    paras, (str, bytes)):
                for index, text in enumerate(paras or ()):
                    source_map[str(index)] = str(text or "")
            else:
                for uid, raw in segments.items():
                    if isinstance(raw, Mapping):
                        source_map[str(uid)] = str(
                            raw.get("source") or raw.get("text") or "")
                        segment_meta[str(uid)] = dict(raw)
                    else:
                        source_map[str(uid)] = str(raw or "")
        elif isinstance(segments, (str, bytes)):
            state_pairs = _pair_list(state)
            uid = "0" if not state_pairs else (
                _clean(state_pairs[0].get("segment_uid")
                       or state_pairs[0].get("uid"), 120) or "0")
            source_map[uid] = str(segments)
        else:
            for index, raw in enumerate(segments or ()):
                if isinstance(raw, Mapping):
                    uid = _clean(raw.get("segment_uid") or raw.get("uid")
                                 or raw.get("segment_id"), 120) or str(index)
                    source_map[uid] = str(raw.get("source")
                                          or raw.get("text") or "")
                    segment_meta[uid] = dict(raw)
                elif isinstance(raw, (tuple, list)) and len(raw) >= 2:
                    source_map[str(raw[0])] = str(raw[1] or "")
                else:
                    source_map[str(index)] = str(raw or "")
    else:
        pairs = _pair_list(state)
        paras = _paragraphs(state)
        for index, pair in enumerate(pairs):
            uid = _clean(pair.get("segment_uid") or pair.get("uid")
                         or pair.get("segment_id"), 120) or str(index)
            source = str(pair.get("source") or "")
            if not source and index < len(paras):
                source = str(paras[index] or "")
            source_map[uid] = source
            segment_meta[uid] = dict(pair)
        if not pairs:
            for index, text in enumerate(paras):
                source_map[str(index)] = str(text or "")
    if not source_map:
        return []

    entities = bible_entities(state)
    if not entities:
        return []
    recalled = _occurrences.recall_occurrences(source_map, entities)
    if not recalled:
        return []

    role_by_form: dict[str, list[tuple[str, str, str]]] = {}
    for record in approved_rule_records(state):
        kind = _clean(record.get("kind"), 40).casefold()
        if kind in {"relation", "hard_constraint", "constraint"}:
            continue
        addressee = _clean(record.get("addressee")
                           or record.get("object")
                           or record.get("person"), 120)
        speaker = _clean(record.get("speaker")
                         or record.get("from_speaker"), 120)
        usage = _clean(record.get("usage") or record.get("use"), 80)
        if not addressee:
            continue
        role = (speaker, addressee, usage)
        forms = [addressee, record.get("source"),
                 *(record.get("aliases") or ())]
        for form in forms:
            text = _clean(form, 120).casefold()
            if not text:
                continue
            bucket = role_by_form.setdefault(text, [])
            if role not in bucket:
                bucket.append(role)

    uid_order = {uid: index for index, uid in enumerate(source_map)}
    output: list[Any] = []
    for occurrence in recalled:
        roles: list[tuple[str, str, str]] = []
        lookup_forms = {
            occurrence.surface.casefold(),
            *(candidate.casefold()
              for candidate in occurrence.candidate_ids),
        }
        for candidate in occurrence.candidate_ids:
            for entity in entities:
                if str(getattr(entity, "id", "")) == candidate:
                    lookup_forms.update(
                        form.casefold() for form in entity.match_forms())
        for form in lookup_forms:
            for role in role_by_form.get(form, ()):
                if role not in roles:
                    roles.append(role)
        if len(roles) == 1:
            speaker, addressee, usage = roles[0]
            uid = occurrence.segment_uid
            meta = segment_meta.get(uid) or {}
            raw_index = meta.get("segment_index", meta.get("index"))
            try:
                segment_index = int(raw_index) if raw_index is not None \
                    else uid_order.get(uid)
            except (TypeError, ValueError):
                segment_index = uid_order.get(uid)
            chapter = (_chapter_for_segment_index(state, segment_index)
                       if isinstance(segment_index, int) else None)
            role_evidence = {
                "kind": "approved_book_bible_rule",
                "segment_uid": uid,
                "segment_index": segment_index,
                "speaker": speaker,
                "addressee": addressee,
                "usage": usage,
                "chapter": chapter,
                "paragraph": segment_index,
            }
            output.append(_dc_replace(
                occurrence,
                usage=usage or occurrence.usage,
                status="confirmed",
                evidence=tuple(occurrence.evidence) + (role_evidence,),
            ))
        else:
            output.append(occurrence)
    return output


approved_occurrences = bible_occurrence_records
occurrence_records = bible_occurrence_records
bible_occurrences = bible_occurrence_records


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
    if entry.get("confirmed"):
        status = "已确认"
    elif is_auto_locked_entry(entry):
        status = "自动锁定"
    else:
        status = "待确认"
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
    rows = [entry for entry in data.get("entries") or []
            if isinstance(entry, Mapping)]
    confirmed = [entry for entry in rows if entry.get("confirmed")]
    auto_locked = [entry for entry in rows
                   if not entry.get("confirmed")
                   and is_auto_locked_entry(entry)]
    candidates = [entry for entry in rows
                  if not entry.get("confirmed")
                  and not is_auto_locked_entry(entry)]
    lines = ["# 全书设定集", ""]
    lines.append(
        f"已确认 {len(confirmed)} 条；自动锁定 {len(auto_locked)} 条；"
        f"待确认候选 {len(candidates)} 条。")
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
    lines.append("## 自动锁定条目（按出现次数排序）")
    lines.append("")
    if auto_locked:
        lines.append("| 名称 | 译名 | 类别 | 出现 | 状态 | 说明 |")
        lines.append("| --- | --- | --- | --- | --- | --- |")
        lines.extend(_markdown_entry_row(entry) for entry in auto_locked)
    else:
        lines.append("（暂无自动锁定条目）")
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
