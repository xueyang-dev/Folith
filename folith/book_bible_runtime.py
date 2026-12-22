"""Runtime address/identity constraints derived from confirmed Book Bible state.

Everything here is pure and in-memory.  Only *locked* authorities already in
the task state are converted to entity/address structures:

* locked glossary entries (``glossary`` / ``glossary_frozen.entries``),
  whether human-confirmed or auto-frozen;
* confirmed entity-registry records (``locked`` / ``human_accepted`` /
  excluding the model-review mark ``reviewed``);
* human concept-card decisions (``concept_decisions``).

Model candidates (``provisional`` / ``candidate`` / ``observed`` / proposed)
never enter the runtime.  No new persisted fields are written; the result is
only a bounded prompt block for the current translation batch, rendered per
occurrence and occurrence position (chapter/paragraph/occurrence).  Locked or
excluded segments are skipped so their prompt/translation is unaffected.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Optional, Sequence

from . import book_bible_occurrences as _occurrences
from . import book_bible_rules as _rules
from . import terminology as _terminology
from . import terminology_variants as _tv

__all__ = [
    "BOOK_BIBLE_CONSTRAINTS_TITLE",
    "BookBibleRuntime",
    "derive_runtime",
    "preview_runtime_ripple",
    "prompt_constraints",
    "prompt_glossary_text",
    "render_runtime_constraints",
]

BOOK_BIBLE_CONSTRAINTS_TITLE = (
    "【全书称谓/身份与设定约束（已锁定；仅当前批次）】")
_CONFIRMED_GLOSSARY_STATUSES = frozenset({"locked", "confirmed", "approved"})
_CONFIRMED_ENTITY_STATUSES = frozenset({
    # "reviewed" is deliberately absent: entity_registry sets it for segments
    # that passed the automated model review, not for human confirmation.
    "locked", "human_accepted", "confirmed", "human_confirmed",
})
_WORK_TITLE_TYPES = frozenset({
    "article", "artwork", "book", "film", "periodical", "publication",
    "work", "work_title",
})
_PROTECTED_PAIR_KEYS = (
    "readonly", "locked", "user_locked", "human_locked", "imported_locked",
    "excluded",
)
_MAX_LINES = 48
_MAX_CHARS = 2600


@dataclass(frozen=True)
class RuntimeRuleEvidence:
    rule_id: str
    version: Any
    source: str
    rendering: str
    scope: Any
    origin: str
    entry_id: str
    raw_speaker: Optional[str] = None
    raw_usage: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "version": self.version,
            "source": self.source,
            "rendering": self.rendering,
            "scope": self.scope.to_dict() if hasattr(self.scope, "to_dict")
            else self.scope,
            "origin": self.origin,
            "entry_id": self.entry_id,
            "speaker": self.raw_speaker,
            "usage": self.raw_usage,
        }


@dataclass(frozen=True)
class BookBibleRuntime:
    """Derived runtime authorities (entities + approved address rules)."""

    entities: tuple[Any, ...] = ()
    rule_set: _rules.RuleSet = _rules.RuleSet()
    rules: tuple[RuntimeRuleEvidence, ...] = ()

    @property
    def confirmed_count(self) -> int:
        return len(self.rules)


def _clean(value: Any, limit: int = 320) -> str:
    text = re.sub(r"\s+", " ", str(value or "").strip())
    return text[:limit].rstrip()


def _aliases(raw: Any, source: str = "") -> list[str]:
    if isinstance(raw, str):
        values: Iterable[Any] = (raw,)
    elif isinstance(raw, Iterable) and not isinstance(raw, Mapping):
        values = raw
    else:
        values = ()
    output: list[str] = []
    seen = {source.casefold()} if source else set()
    for value in values:
        text = _clean(value)
        key = text.casefold()
        if text and key not in seen:
            seen.add(key)
            output.append(text)
    return output


def _forms(entry: Mapping[str, Any]) -> list[str]:
    source = _clean(entry.get("source"))
    aliases = _aliases(entry.get("aliases"), source)
    return ([source] if source else []) + aliases


def _form_keys(values: Iterable[str]) -> set[str]:
    keys: set[str] = set()
    for value in values:
        text = _clean(value)
        if not text:
            continue
        keys.add(_tv.casefold_key(text))
        keys.add(_tv.punct_key(text))
    keys.discard("")
    return keys


def _entity_usage(entry: Mapping[str, Any]) -> str:
    entity_type = _clean(entry.get("entity_type")).lower()
    target = _clean(entry.get("target"))
    if entity_type in _WORK_TITLE_TYPES or _terminology.has_title_marks(target):
        return _terminology.USAGE_WORK_TITLE
    return _terminology.USAGE_PLAIN


def _entry_entity_type(entry: Mapping[str, Any], usage: str) -> str:
    etype = _clean(entry.get("entity_type")).lower()
    if usage == _terminology.USAGE_WORK_TITLE:
        return etype if etype in _WORK_TITLE_TYPES else "work_title"
    if etype:
        return etype
    return "term"


def _section_bounds(state: Mapping[str, Any],
                    section_id: str) -> Optional[tuple[int, int]]:
    wanted = str(section_id or "").strip()
    if not wanted:
        return None
    profile = state.get("document_profile") or {}
    sections = profile.get("sections") if isinstance(profile, Mapping) else None
    for collection in (sections or (),
                       state.get("section_digests") or ()):
        if not isinstance(collection, Sequence) or isinstance(
                collection, (str, bytes)):
            continue
        for index, section in enumerate(collection):
            if not isinstance(section, Mapping):
                continue
            sid = str(section.get("section_id")
                      or section.get("id")
                      or section.get("unit_id") or index)
            if sid != wanted:
                continue
            try:
                start = int(section.get("start_segment"))
                end = int(section.get("end_segment"))
            except (TypeError, ValueError):
                continue
            if start <= end:
                return start, end
    return None


def _coerce_scope(raw: Any, state: Mapping[str, Any]) -> Optional[_rules.RuleScope]:
    """Map existing persisted scope strings to an AddressRule scope.

    Unknown scopes return ``None`` (the runtime never leaks a scoped entry
    globally).  ``section:<id>`` is resolved to its paragraph range from the
    existing document profile/section digests.
    """
    if isinstance(raw, _rules.RuleScope):
        return raw
    if raw is None:
        return _rules.RuleScope()
    if isinstance(raw, Mapping):
        try:
            return _rules.RuleScope.coerce(raw)
        except (TypeError, ValueError):
            return None
    if isinstance(raw, int) and not isinstance(raw, bool):
        return _rules.RuleScope(paragraph=raw)
    text = _clean(raw)
    lower = text.casefold()
    if not text or lower in {
            "book", "document", "global", "default", "all", "全书", "全局",
            "默认", "全书默认"}:
        return _rules.RuleScope()
    if lower.startswith("section:"):
        bounds = _section_bounds(state, text.split(":", 1)[1].strip())
        if bounds is None:
            return None
        return _rules.RuleScope(paragraph_start=bounds[0],
                                paragraph_end=bounds[1])
    match = re.fullmatch(r"from_chapter\s*[:=]\s*(\d+)", text, re.I)
    if match:
        return _rules.RuleScope(from_chapter=int(match.group(1)))
    match = re.fullmatch(r"through_chapter\s*[:=]\s*(\d+)", text, re.I)
    if match:
        return _rules.RuleScope(through_chapter=int(match.group(1)))
    try:
        return _rules.RuleScope.coerce(text)
    except (TypeError, ValueError):
        return None


def _chapter_for_segment(state: Mapping[str, Any],
                         segment_index: Optional[int]) -> Optional[int]:
    if segment_index is None:
        return None
    profile = state.get("document_profile") or {}
    collections: list[Sequence[Any]] = []
    if isinstance(profile, Mapping):
        for key in ("sections", "chapters"):
            value = profile.get(key)
            if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
                collections.append(value)
    digests = state.get("section_digests")
    if isinstance(digests, Sequence) and not isinstance(digests, (str, bytes)):
        collections.append(digests)
    for collection in collections:
        for position, section in enumerate(collection):
            if not isinstance(section, Mapping):
                continue
            try:
                start = int(section.get("start_segment"))
                end = int(section.get("end_segment"))
            except (TypeError, ValueError):
                continue
            if not (start <= segment_index <= end):
                continue
            for key in ("chapter", "chapter_index", "chapter_number", "number"):
                value = section.get(key)
                if isinstance(value, int) and not isinstance(value, bool):
                    return value
                if isinstance(value, str) and re.fullmatch(r"-?\d+", value.strip()):
                    return int(value.strip())
            for key in ("chapter_id", "section_id", "unit_id", "id"):
                value = section.get(key)
                if value is None:
                    continue
                digits = re.search(r"\d+", str(value))
                if digits:
                    return int(digits.group(0))
            return position + 1
    return None


def _exceptions(raw: Any, state: Mapping[str, Any]) -> tuple[Any, ...]:
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        raw = [raw] if raw else []
    output = []
    for item in raw or ():
        if isinstance(item, _rules.AddressException):
            output.append(item)
            continue
        if not isinstance(item, Mapping):
            continue
        rendering = _clean(item.get("rendering")
                           or item.get("form")
                           or item.get("target")
                           or item.get("preferred_target"))
        if not rendering:
            continue
        scope_value = item.get("scope", item.get("range"))
        if scope_value is None:
            scope_value = item.get("position")
        if scope_value is None:
            segment_id = item.get("segment_id")
            section_id = item.get("section_id")
            if isinstance(segment_id, int) and not isinstance(segment_id, bool):
                scope_value = f"segment:{segment_id}"
            elif section_id:
                scope_value = f"section:{section_id}"
        scope = _coerce_scope(scope_value, state)
        if scope is None:
            continue
        output.append(_rules.AddressException(
            speaker=item.get("speaker", item.get("from_speaker")),
            addressee=(item.get("addressee") if item.get("addressee") is not None
                       else item.get("object")),
            usage=item.get("usage", item.get("use")),
            relation=item.get("relation", item.get("relation_key")),
            scope=scope,
            rendering=rendering,
            reason=_clean(item.get("reason") or item.get("note")),
            source_segment=item.get("source_segment", item.get("segment")),
            literal=item.get("literal") or "",
        ))
    return tuple(output)


def _raw_glossary_entries(state: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    raw = state.get("glossary")
    if not isinstance(raw, list) or not raw:
        frozen = state.get("glossary_frozen")
        raw = frozen.get("entries") if isinstance(frozen, Mapping) else None
    if not isinstance(raw, list):
        return []
    return [entry for entry in raw if isinstance(entry, Mapping)]


def _raw_entity_records(state: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    raw = state.get("entity_registry")
    if not isinstance(raw, list):
        return []
    return [record for record in raw if isinstance(record, Mapping)]


def _surface_forms_for_keys(state: Mapping[str, Any],
                            keys: Iterable[str]) -> list[str]:
    wanted = {str(key).casefold() for key in keys if str(key or "").strip()}
    if not wanted:
        return []
    forms: list[str] = []
    seen: set[str] = set()
    for raw in [*_raw_glossary_entries(state), *_raw_entity_records(state)]:
        source = _clean(raw.get("source") or raw.get("source_form"))
        aliases = raw.get("source_aliases")
        if aliases is None:
            aliases = raw.get("aliases")
        for form in [source, *_aliases(aliases, source)]:
            if not form or form.casefold() in seen:
                continue
            if _form_keys([form]) & wanted:
                seen.add(form.casefold())
                forms.append(form)
    return forms


def _concept_entries(state: Mapping[str, Any]) -> tuple[list[dict[str, Any]], set[str]]:
    raw = state.get("concept_decisions")
    if not isinstance(raw, Mapping) or raw.get("disabled"):
        return [], set()
    from . import concept_cards as _concept_cards
    normalized = _concept_cards.normalize_concept_decisions(raw)
    entries: list[dict[str, Any]] = []
    keys_all: set[str] = set()
    for card_id, card in sorted((normalized.get("cards") or {}).items()):
        member_keys = [str(key) for key in card.get("member_keys") or []
                       if str(key or "").strip()]
        if not member_keys:
            continue
        keys_all.update(member_keys)
        if card.get("keep_variants"):
            continue
        surface_forms = _surface_forms_for_keys(state, member_keys)
        forms = surface_forms or list(member_keys)
        source = forms[0]
        aliases = forms[1:]
        preferred = _clean(card.get("preferred_target"))
        if preferred:
            entries.append({
                "id": card_id, "source": source, "aliases": aliases,
                "target": preferred, "scope": "document",
                "entity_type": "named_concept", "behavior": "translate",
                "version": card.get("decided_at") or 1,
                "origin": "concept_decision", "entry_id": card_id,
            })
        for exception in card.get("exceptions") or []:
            if not isinstance(exception, Mapping):
                continue
            target = _clean(exception.get("target"))
            scope = _clean(exception.get("scope"))
            if not target or not scope:
                continue
            entries.append({
                "id": f"{card_id}@{scope}", "source": source,
                "aliases": aliases, "target": target, "scope": scope,
                "entity_type": "named_concept", "behavior": "translate",
                "version": card.get("decided_at") or 1,
                "origin": "concept_decision_exception", "entry_id": card_id,
                "exception_reason": _clean(exception.get("note")),
            })
    return entries, keys_all


def _authority_entries(state: Mapping[str, Any]) -> list[dict[str, Any]]:
    concept_entries, concept_keys = _concept_entries(state)
    output: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()

    def add(entry: dict[str, Any]) -> None:
        if not _clean(entry.get("source")) or not _clean(entry.get("target")):
            return
        key = (
            _clean(entry.get("source")).casefold(),
            _clean(entry.get("target")).casefold(),
            _clean(entry.get("scope"), 80).casefold(),
            _clean(entry.get("entity_type")).casefold(),
            _clean(entry.get("id"), 120),
            tuple(sorted((_clean(k), _clean(v)) for k, v in
                         (entry.get("exceptions") or {}).items()))
            if isinstance(entry.get("exceptions"), Mapping) else
            tuple(_clean(item.get("rendering") if isinstance(item, Mapping)
                         else item) for item in entry.get("exceptions") or ()),
        )
        if key in seen:
            return
        seen.add(key)
        output.append(entry)

    for raw in _raw_glossary_entries(state):
        status = _clean(raw.get("status")).casefold()
        if status not in _CONFIRMED_GLOSSARY_STATUSES:
            continue
        source = _clean(raw.get("source") or raw.get("Source"))
        if not source:
            continue
        forms = [source, *_aliases(
            raw.get("source_aliases")
            if raw.get("source_aliases") is not None else raw.get("aliases"),
            source)]
        if concept_keys and (_form_keys(forms) & concept_keys):
            continue
        target = _clean(raw.get("preferred") or raw.get("target"))
        behavior = _clean(raw.get("behavior") or "translate").casefold()
        if not target and behavior == "preserve":
            target = source
        if not target:
            continue
        entry = {
            "id": _clean(raw.get("id")),
            "source": source,
            "aliases": forms[1:],
            "target": target,
            "scope": _clean(raw.get("scope") or raw.get("Scope")),
            "entity_type": _clean(raw.get("entity_type")
                                  or raw.get("category")),
            "behavior": behavior,
            "version": raw.get("version", 1),
            "origin": "glossary_locked",
            "entry_id": _clean(raw.get("id")),
            "exceptions": raw.get("exceptions")
            or raw.get("concept_exceptions") or (),
            "raw_speaker": _clean(raw.get("speaker")
                                  or raw.get("from_speaker")) or None,
            "raw_usage": _clean(raw.get("usage") or raw.get("use")) or None,
            "source_segment": raw.get("source_segment",
                                      raw.get("evidence_segment")),
        }
        add(entry)

    for raw in _raw_entity_records(state):
        status = _clean(raw.get("status")).casefold()
        if status not in _CONFIRMED_ENTITY_STATUSES:
            continue
        source = _clean(raw.get("source_form") or raw.get("source"))
        if not source:
            continue
        forms = [source, *_aliases(raw.get("aliases"), source)]
        if concept_keys and (_form_keys(forms) & concept_keys):
            continue
        target = _clean(raw.get("preferred_target") or raw.get("target"))
        behavior = _clean(raw.get("behavior") or "translate").casefold()
        if not target and behavior == "preserve":
            target = source
        if not target:
            continue
        add({
            "id": _clean(raw.get("id")),
            "source": source,
            "aliases": forms[1:],
            "target": target,
            "scope": _clean(raw.get("scope")),
            "entity_type": _clean(raw.get("entity_type")),
            "behavior": behavior,
            "version": raw.get("version", 1),
            "origin": "entity_confirmed",
            "entry_id": _clean(raw.get("id")),
            "exceptions": raw.get("exceptions") or (),
            "raw_speaker": _clean(raw.get("speaker")
                                  or raw.get("from_speaker")) or None,
            "raw_usage": _clean(raw.get("usage") or raw.get("use")) or None,
            "source_segment": raw.get("source_segment",
                                      raw.get("first_seen_segment")),
        })

    for entry in concept_entries:
        add(entry)
    return output


def _rule_id(entry: Mapping[str, Any], entity_id: str, index: int,
             used: set[str]) -> str:
    base = _clean(entry.get("id") or entry.get("entry_id"))
    if not base:
        base = "rule-" + hashlib.sha1(
            f"{entity_id}|{entry.get('scope')}|{entry.get('target')}|{index}".encode(
                "utf-8")).hexdigest()[:12]
    candidate = base
    suffix = 2
    while candidate in used:
        candidate = f"{base}#{suffix}"
        suffix += 1
    used.add(candidate)
    return candidate


def derive_runtime(state: Any) -> BookBibleRuntime:
    """Convert confirmed state authorities into entities and approved rules."""
    if not isinstance(state, Mapping):
        return BookBibleRuntime()
    if not (state.get("glossary") or state.get("glossary_frozen")
            or state.get("entity_registry") or state.get("concept_decisions")):
        return BookBibleRuntime()
    entries = _authority_entries(state)
    if not entries:
        return BookBibleRuntime()

    grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}
    order: list[tuple[str, str]] = []
    for entry in entries:
        source = _clean(entry.get("source"))
        if not source:
            continue
        usage = _entity_usage(entry)
        key = (source.casefold(), usage)
        if key not in grouped:
            grouped[key] = []
            order.append(key)
        grouped[key].append(entry)

    entities = []
    rules = []
    evidence = []
    used_entity_ids: set[str] = set()
    used_rule_ids: set[str] = set()
    for key_index, key in enumerate(order):
        group = grouped[key]
        source = _clean(group[0].get("source"))
        usage = key[1]
        aliases: list[str] = []
        seen_aliases = {source.casefold()}
        for entry in group:
            for alias in entry.get("aliases") or ():
                text = _clean(alias)
                if text and text.casefold() not in seen_aliases:
                    seen_aliases.add(text.casefold())
                    aliases.append(text)
        entity_id = _clean(group[0].get("id") or group[0].get("entry_id"))
        if not entity_id or entity_id in used_entity_ids:
            entity_id = "book-bible-" + hashlib.sha1(
                f"{source}|{usage}|{key_index}".encode("utf-8")).hexdigest()[:12]
        used_entity_ids.add(entity_id)
        entity_type = _entry_entity_type(group[0], usage)
        entities.append(_occurrences.Entity(
            id=entity_id,
            entity_type=entity_type,
            aliases=tuple([source, *aliases]) if source else tuple(aliases),
            source=source,
        ))
        for entry in group:
            rendering = _clean(entry.get("target"))
            if not rendering:
                continue
            scope = _coerce_scope(entry.get("scope"), state)
            if scope is None:
                continue
            rule_id = _rule_id(entry, entity_id, len(rules), used_rule_ids)
            exceptions = _exceptions(entry.get("exceptions"), state)
            rule = _rules.AddressRule(
                id=rule_id,
                status="approved",
                version=entry.get("version", 1),
                addressee=entity_id,
                speaker="*",
                usage=usage,
                scope=scope,
                rendering=rendering,
                exceptions=exceptions,
                source_segment=entry.get("source_segment"),
            )
            rules.append(rule)
            evidence.append(RuntimeRuleEvidence(
                rule_id=rule_id,
                version=entry.get("version", 1),
                source=source,
                rendering=rendering,
                scope=scope,
                origin=str(entry.get("origin") or ""),
                entry_id=_clean(entry.get("entry_id")),
                raw_speaker=entry.get("raw_speaker"),
                raw_usage=entry.get("raw_usage"),
            ))
    return BookBibleRuntime(
        entities=tuple(entities),
        rule_set=_rules.RuleSet(rules=tuple(rules)),
        rules=tuple(evidence),
    )


def _protected_segment_indexes(state: Mapping[str, Any],
                               segment_ids: Sequence[int]) -> set[int]:
    pairs = state.get("pairs")
    protected: set[int] = set()
    if not isinstance(pairs, (list, Mapping)):
        return protected
    for segment_id in segment_ids:
        try:
            index = int(segment_id)
        except (TypeError, ValueError):
            continue
        if isinstance(pairs, Mapping):
            pair = pairs.get(index, pairs.get(str(index)))
        elif 0 <= index < len(pairs):
            pair = pairs[index]
        else:
            pair = None
        if not isinstance(pair, Mapping):
            continue
        if any(pair.get(key) for key in _PROTECTED_PAIR_KEYS):
            protected.add(index)
            continue
        external = pair.get("external_segment")
        if isinstance(external, Mapping) and external.get("locked"):
            protected.add(index)
    return protected


def _segment_id_list(segments: Sequence[Any],
                     segment_ids: Optional[Sequence[int]]) -> list[int]:
    if segment_ids is not None:
        values = []
        for index in range(len(segments)):
            value = segment_ids[index] if index < len(segment_ids) else index
            try:
                values.append(int(value))
            except (TypeError, ValueError):
                values.append(index)
        return values
    return list(range(len(segments)))


def _format_scope(scope: _rules.RuleScope) -> str:
    if scope.is_book():
        return "book"
    data = scope.to_dict()
    if data.get("chapter_start") is not None or data.get("chapter_end") is not None:
        return f"chapter:{data.get('chapter_start')}-{data.get('chapter_end')}"
    if data.get("paragraph_start") is not None or data.get("paragraph_end") is not None:
        return f"paragraph:{data.get('paragraph_start')}-{data.get('paragraph_end')}"
    if data.get("occurrence") is not None:
        return f"occurrence:{data.get('occurrence')}"
    return "scoped"


def _runtime_with_approved_rules(
    state: Mapping[str, Any], runtime: BookBibleRuntime,
) -> BookBibleRuntime:
    """Merge human-approved address rules into the prompt-only runtime view.

    ``derive_runtime`` stays a pure projection of confirmed glossary/entity/
    concept authorities (the same projection ``bible_rule_set`` and previews
    consume).  Approval writes confirmed address rules into
    ``book_bible_approval.approved_rules``; they enter translation prompts via
    this additive view only.  Pending/rejected proposals are filtered out by
    ``book_bible.approved_rule_records`` before they ever reach here.
    """
    try:
        from . import book_bible as _book_bible
        records = _book_bible.approved_rule_records(state)
    except Exception:  # noqa: BLE001 - malformed approval payload is ignored
        records = []
    if not records:
        return runtime
    entities = list(runtime.entities)
    rules = list(runtime.rule_set.rules)
    seen_ids = {str(getattr(rule, "id", "") or "") for rule in rules}

    def _find_entity(record: Mapping[str, Any], source: str,
                     aliases: Sequence[str]) -> Optional[int]:
        keys = {_clean(value).casefold() for value in
                (source, *aliases, record.get("addressee")) if _clean(value)}
        for index, entity in enumerate(entities):
            forms = {_clean(form).casefold() for form in entity.match_forms()}
            if keys & forms:
                return index
        return None

    for raw in records:
        if not isinstance(raw, Mapping):
            continue
        kind = _clean(raw.get("kind")).casefold()
        if kind in {"relation", "relation_fact", "relationfact", "fact",
                    "hard_constraint", "hardconstraint", "constraint"} \
                or raw.get("forbidden") or raw.get("subject"):
            continue
        source = _clean(raw.get("source") or raw.get("addressee")
                        or raw.get("object"))
        target = _clean(raw.get("rendering") or raw.get("target")
                        or raw.get("preferred_target"))
        if not source or not target:
            continue
        scope = _coerce_scope(raw.get("scope"), state)
        if scope is None:
            continue
        aliases = _aliases(
            raw.get("aliases") if raw.get("aliases") is not None
            else raw.get("source_aliases"), source)
        entity_index = _find_entity(raw, source, aliases)
        if entity_index is None:
            rule_id = _clean(raw.get("rule_id") or raw.get("id"), 120)
            entity = _occurrences.Entity(
                id="approval-" + (rule_id or hashlib.sha1(
                    f"{source}|{target}".encode("utf-8")).hexdigest()[:12]),
                entity_type=_clean(raw.get("entity_type")) or "term",
                aliases=tuple([source, *aliases]),
                source=source,
            )
            entities.append(entity)
        else:
            existing = entities[entity_index]
            merged = list(existing.aliases)
            seen_forms = {_clean(form).casefold()
                          for form in existing.match_forms()}
            for form in (source, *aliases, raw.get("addressee")):
                text_form = _clean(form)
                if text_form and text_form.casefold() not in seen_forms:
                    seen_forms.add(text_form.casefold())
                    merged.append(text_form)
            if len(merged) != len(existing.aliases):
                entity = _occurrences.Entity(
                    id=existing.id,
                    entity_type=existing.entity_type,
                    aliases=tuple(merged),
                    source=existing.source or source,
                )
                entities[entity_index] = entity
            else:
                entity = existing
        rule_id = _clean(raw.get("rule_id") or raw.get("id"), 120)
        if not rule_id:
            rule_id = "approval-rule-" + hashlib.sha1(
                f"{entity.id}|{source}|{target}|{scope.key()}".encode(
                    "utf-8")).hexdigest()[:12]
        if rule_id in seen_ids:
            continue
        seen_ids.add(rule_id)
        usage = _entity_usage({"target": target,
                               "entity_type": raw.get("entity_type")})
        rules.append(_rules.AddressRule(
            id=rule_id,
            status="approved",
            version=raw.get("version", 1),
            addressee=entity.id,
            speaker="*",
            usage=usage,
            scope=scope,
            rendering=target,
            exceptions=_exceptions(raw.get("exceptions"), state),
            source_segment=raw.get("source_segment"),
        ))
    if len(rules) == len(runtime.rule_set.rules) \
            and len(entities) == len(runtime.entities):
        return runtime
    return BookBibleRuntime(
        entities=tuple(entities),
        rule_set=_rules.RuleSet(
            rules=tuple(rules),
            relations=runtime.rule_set.relations,
            hard_constraints=runtime.rule_set.hard_constraints),
        rules=runtime.rules,
    )


def render_runtime_constraints(
    state: Any,
    segments: Sequence[str],
    *,
    segment_ids: Optional[Sequence[int]] = None,
) -> str:
    """Render the confirmed per-occurrence constraints for one batch."""
    if not isinstance(state, Mapping) or not segments:
        return ""
    runtime = _runtime_with_approved_rules(state, derive_runtime(state))
    if not runtime.entities or not runtime.rule_set.rules:
        return ""
    texts = [str(item or "") for item in segments]
    ids = _segment_id_list(texts, segment_ids)
    protected = _protected_segment_indexes(state, ids)
    mapping: dict[str, str] = {}
    for index, (segment_id, text) in enumerate(zip(ids, texts)):
        if segment_id in protected or not text:
            continue
        mapping[str(segment_id)] = text
    if not mapping:
        return ""
    found = _occurrences.recall_occurrences(mapping, runtime.entities)
    if not found:
        return ""
    by_segment: dict[str, list[Any]] = {}
    for occurrence in found:
        by_segment.setdefault(occurrence.segment_uid, []).append(occurrence)

    lines: list[str] = [BOOK_BIBLE_CONSTRAINTS_TITLE]
    char_count = len(lines[0])
    for segment_uid, occurrences in by_segment.items():
        try:
            segment_id = int(segment_uid)
        except (TypeError, ValueError):
            segment_id = 0
        chapter = _chapter_for_segment(state, segment_id)
        ordered = sorted(occurrences, key=lambda item: (item.start, item.end))
        for ordinal, occurrence in enumerate(ordered):
            position = _rules.SegmentPos(
                chapter=chapter, paragraph=segment_id,
                occurrence=ordinal, offset=occurrence.start)
            resolved = []
            for entity_id in occurrence.candidate_ids:
                resolution = _rules.resolve(
                    runtime.rule_set, "*", entity_id, occurrence.usage, position)
                if resolution.status != "resolved" or not resolution.rendering:
                    continue
                resolved.append((str(resolution.rendering),
                                 str(resolution.rule_id or ""),
                                 resolution.version,
                                 resolution.scope_level or "book"))
            if not resolved:
                continue
            renderings = sorted({item[0] for item in resolved})
            if len(renderings) == 1:
                rendering, rule_id, version, scope_level = sorted(resolved)[0]
            else:
                rendering = " / ".join(renderings)
                chosen = sorted(resolved)[0]
                rule_id, version, scope_level = chosen[1], chosen[2], chosen[3]
            chapter_text = (f"第 {chapter} 章，" if chapter is not None else "")
            line = (
                f"- 段 {segment_id + 1}（{chapter_text}出现 {ordinal + 1}，"
                f"原位置 {occurrence.start}-{occurrence.end}，"
                f"原词「{occurrence.surface}」）：使用「{rendering}」"
                f"（已锁定规则 {rule_id}，版本 {version}，范围 {scope_level}）"
            )
            if len(lines) >= _MAX_LINES or char_count + len(line) + 1 > _MAX_CHARS:
                lines.append("- ……其余已锁定约束因长度上限省略。")
                break
            lines.append(line)
            char_count += len(line) + 1
        if len(lines) >= _MAX_LINES or char_count >= _MAX_CHARS:
            break
    if len(lines) == 1:
        return ""
    return "\n".join(lines)


prompt_constraints = render_runtime_constraints


def prompt_glossary_text(
    state: Any,
    glossary_text: str,
    segments: Sequence[str],
    *,
    segment_ids: Optional[Sequence[int]] = None,
) -> str:
    """Append confirmed runtime constraints to the batch glossary prompt text.

    When there are no confirmed authorities (or no relevant occurrences), the
    input string is returned unchanged, keeping the prompt byte-identical.
    """
    constraints = render_runtime_constraints(
        state, segments, segment_ids=segment_ids)
    if not constraints:
        return glossary_text
    base = str(glossary_text or "").rstrip()
    return f"{base}\n{constraints}" if base else constraints


def preview_runtime_ripple(
    state: Any,
    segments: Any,
    old_rules: Any,
    new_rules: Any,
    occurrences: Any,
    translations: Any,
    **kwargs: Any,
) -> Any:
    """Optional bridge to :mod:`folith.book_bible_ripple` when it is available."""
    try:
        from . import book_bible_ripple as _ripple
    except ImportError as exc:  # pragma: no cover - dependency branch
        raise RuntimeError("folith.book_bible_ripple is not available") from exc
    return _ripple.preview_ripple(
        segments, old_rules, new_rules, occurrences, translations, **kwargs)
