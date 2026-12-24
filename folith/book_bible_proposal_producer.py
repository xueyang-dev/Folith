"""Model-free Book Bible proposal producer (#944 §2, OC-323).

Runs after terminology extraction and before automatic glossary freeze.  When
the default-off approval feature is enabled (global default or the task's
``pipeline_config`` switch), it turns already extracted evidence into pending
Book Bible proposals and submits one work order through the typed operation
layer.  It never calls a model, writes no new persisted fields, and does not
invent translations, relations or time points: candidates without an existing
proposed target keep an empty target and are marked for verification.

When the feature is off the entry point returns without reading candidates,
touching state, calling operations or writing anything.
"""
from __future__ import annotations

import copy
import hashlib
import json
from typing import Any, Mapping, MutableMapping, Optional, Sequence

from . import book_bible_approval_state as _approval_state

__all__ = [
    "MAX_PROPOSALS",
    "MAX_QUOTE_CHARS",
    "MAX_WORK_ORDER_PROPOSALS",
    "apply_pipeline_config",
    "book_prompt_context",
    "build_proposals",
    "enabled",
    "is_enabled",
    "produce",
    "produce_if_enabled",
    "produce_proposals",
]

MAX_PROPOSALS = _approval_state.MAX_PROPOSALS
MAX_WORK_ORDER_PROPOSALS = _approval_state.MAX_WORK_ORDER_PROPOSALS
MAX_QUOTE_CHARS = _approval_state.MAX_QUOTE_CHARS
_ORIGIN = "model_extraction"
_ADDRESS_KEYS = (
    "address_rule_candidates", "address_candidates",
    "book_bible_address_candidates", "appellation_candidates",
    "vocative_candidates", "relation_candidates",
)
_ROW_FIELDS = (
    "kind", "source", "source_form", "target", "preferred", "rendering",
    "proposed_target", "aliases", "source_aliases", "entity_type",
    "speaker", "from_speaker", "addressee", "object", "relation",
    "relation_key", "usage", "use", "scope", "exceptions", "evidence",
    "segment_index", "segment_uid", "source_segment", "quote",
)


def _clean(value: Any, limit: int = 320) -> str:
    text = " ".join(str(value or "").strip().split())
    return text[:limit].rstrip() if limit else text


def _core():
    import core  # noqa: PLC0415

    return core


def enabled(state: Any) -> bool:
    """Whether the default-off approval feature is on for this task."""
    return _approval_state.approval_feature_enabled(state)


is_enabled = enabled


def _explicit_approval_enabled(config: Any) -> bool:
    if not isinstance(config, Mapping):
        return False
    if "book_bible_approval_enabled" in config:
        return _approval_state._as_bool(
            config.get("book_bible_approval_enabled"), False)
    nested = config.get("book_bible_approval")
    if isinstance(nested, Mapping) and "enabled" in nested:
        return _approval_state._as_bool(nested.get("enabled"), False)
    return False


def apply_pipeline_config(state: Any, saved_runtime_config: Any,
                          pipeline_config: Any) -> Any:
    """Preserve the task approval switch only when the user explicitly enabled it.

    The default-off path leaves ``pipeline_config`` (and therefore the task's
    serialized state) untouched: no new approval keys are introduced.
    """
    if not isinstance(pipeline_config, MutableMapping):
        return pipeline_config
    config = saved_runtime_config if isinstance(
        saved_runtime_config, Mapping) else {}
    explicit = _explicit_approval_enabled(config)
    if not explicit and isinstance(state, Mapping):
        explicit = _explicit_approval_enabled(state)
    if not explicit:
        return pipeline_config
    pipeline_config["book_bible_approval_enabled"] = True
    nested = config.get("book_bible_approval")
    if isinstance(nested, Mapping):
        pipeline_config["book_bible_approval"] = copy.deepcopy(dict(nested))
    return pipeline_config


def book_prompt_context(paras: Any, section_digests: Any = None):
    """Build read-only whole-book prompt hints from existing state.

    Returns ``(document_entities, character_relations)``.  No new persisted
    fields: entities come from the existing ``section_digests`` aggregation +
    deterministic proper-noun scan (#795 Slice 2), and relations only from
    explicit source statements with an evidence segment.
    """
    paragraphs = [str(item or "") for item in (paras or [])]
    relations = []
    try:
        from folith.character_relations import extract_character_relations
        relations = extract_character_relations(paragraphs, max_relations=16)
    except Exception:  # prompt enrichment must never break a job
        relations = []
    entities = []
    if len(paragraphs) >= 120:
        try:
            from folith.terminology import build_document_term_candidates
            candidates = build_document_term_candidates(
                paragraphs, section_digests or [])
            entities = [{
                "source": candidate["source"],
                "aliases": candidate.get("source_aliases") or [],
                "occurrence_count": len(candidate.get("occurrences") or []),
            } for candidate in candidates]
        except Exception:  # prompt enrichment must never break a job
            entities = []
    return entities, relations


def _paragraph_rows(state: Mapping[str, Any],
                    paragraphs: Optional[Sequence[Any]] = None
                    ) -> list[tuple[str, str]]:
    paras = list(paragraphs) if paragraphs is not None else state.get("paras")
    if not isinstance(paras, (list, tuple)):
        paras = []
    pairs = state.get("pairs")
    if not isinstance(pairs, (list, tuple)):
        pairs = []
    count = max(len(paras), len(pairs))
    rows: list[tuple[str, str]] = []
    for index in range(count):
        pair = pairs[index] if index < len(pairs) and isinstance(
            pairs[index], Mapping) else {}
        text = paras[index] if index < len(paras) and paras[index] is not None \
            else pair.get("source")
        uid = str(pair.get("segment_uid") or pair.get("uid")
                  or pair.get("segment_id") or index)
        rows.append((uid, str(text or "")))
    return rows


def _quote_window(text: str, start: int, end: int) -> str:
    if len(text) <= MAX_QUOTE_CHARS:
        return text.strip()[:MAX_QUOTE_CHARS]
    span_len = max(1, end - start)
    if span_len >= MAX_QUOTE_CHARS:
        return text[start:start + MAX_QUOTE_CHARS]
    left = max(0, min(start - 80, len(text) - MAX_QUOTE_CHARS))
    if end > left + MAX_QUOTE_CHARS:
        left = max(0, end - MAX_QUOTE_CHARS)
    return text[left:left + MAX_QUOTE_CHARS].strip()[:MAX_QUOTE_CHARS]


def _locate(text: str, forms: Sequence[str]) -> Optional[tuple[int, int, str]]:
    for form in forms:
        if not form:
            continue
        pos = text.find(form)
        if pos < 0:
            pos = text.casefold().find(form.casefold())
        if pos >= 0:
            return pos, min(len(text), pos + len(form)), form
    return None


def _raw_evidence(state: Mapping[str, Any], source: str,
                  aliases: Sequence[str], raw: Mapping[str, Any],
                  paragraphs: Optional[Sequence[Any]] = None
                  ) -> Optional[dict[str, Any]]:
    raw_items = raw.get("evidence")
    if isinstance(raw_items, Mapping):
        raw_items = [raw_items]
    if isinstance(raw_items, Sequence) and not isinstance(
            raw_items, (str, bytes)):
        for item in raw_items:
            if not isinstance(item, Mapping):
                continue
            uid = str(item.get("segment_uid") or item.get("uid") or "").strip()
            quote = str(item.get("quote") or item.get("text") or "")[:MAX_QUOTE_CHARS]
            if uid and quote:
                start = item.get("start")
                end = item.get("end")
                try:
                    start_i = int(start) if start is not None else None
                    end_i = int(end) if end is not None else None
                except (TypeError, ValueError):
                    start_i = end_i = None
                return {
                    "segment_uid": uid,
                    "quote": quote,
                    "start": start_i,
                    "end": end_i,
                    "source_segment": item.get("source_segment"),
                }
    rows = _paragraph_rows(state, paragraphs)
    by_uid = {uid: (index, text) for index, (uid, text) in enumerate(rows)}
    forms = [source, *aliases]
    segment_index = raw.get("segment_index", raw.get("source_segment"))
    raw_uid = str(raw.get("segment_uid") or "").strip()
    quote = str(raw.get("quote") or "").strip()[:MAX_QUOTE_CHARS]
    if raw_uid and quote:
        pos = by_uid.get(raw_uid)
        return {
            "segment_uid": raw_uid, "quote": quote,
            "start": None, "end": None,
            "source_segment": pos[0] if pos else segment_index,
        }
    preferred: list[int] = []
    if isinstance(segment_index, int) and not isinstance(segment_index, bool):
        preferred.append(segment_index)
    occurrences = raw.get("occurrences")
    if isinstance(occurrences, (list, tuple)):
        preferred.extend(index for index in occurrences
                         if isinstance(index, int) and not isinstance(index, bool))
    order = []
    for index in [*preferred, *range(len(rows))]:
        if 0 <= index < len(rows) and index not in order:
            order.append(index)
    for index in order:
        uid, text = rows[index]
        if not text:
            continue
        if raw_uid and uid != raw_uid:
            continue
        found = _locate(text, forms)
        if found is None:
            continue
        start, end, _form = found
        return {
            "segment_uid": uid,
            "quote": _quote_window(text, start, end),
            "start": start,
            "end": end,
            "source_segment": index,
        }
    return None


def _evidence_for(state: Mapping[str, Any], source: str,
                  aliases: Sequence[str], *,
                  segments: Optional[Sequence[Any]] = None,
                  raw: Optional[Mapping[str, Any]] = None,
                  paragraphs: Optional[Sequence[Any]] = None
                  ) -> Optional[dict[str, Any]]:
    if isinstance(raw, Mapping):
        found = _raw_evidence(state, source, aliases, raw, paragraphs)
        if found is not None:
            return found
    rows = _paragraph_rows(state, paragraphs)
    preferred: list[int] = []
    if isinstance(segments, (list, tuple)):
        preferred.extend(index for index in segments
                         if isinstance(index, int) and not isinstance(index, bool))
    order = []
    for index in [*preferred, *range(len(rows))]:
        if 0 <= index < len(rows) and index not in order:
            order.append(index)
    forms = [source, *aliases]
    for index in order:
        uid, text = rows[index]
        if not text:
            continue
        found = _locate(text, forms)
        if found is None:
            continue
        start, end, _form = found
        return {
            "segment_uid": uid,
            "quote": _quote_window(text, start, end),
            "start": start,
            "end": end,
            "source_segment": index,
        }
    return None


def _aliases_for(raw: Mapping[str, Any], source: str,
                 extra: Any = ()) -> list[str]:
    raw_aliases = raw.get("source_aliases")
    if raw_aliases is None:
        raw_aliases = raw.get("aliases")
    values: list[Any] = []
    for group in (raw_aliases, extra):
        if isinstance(group, str):
            values.append(group)
        elif isinstance(group, Sequence) and not isinstance(group, (str, bytes)):
            values.extend(group)
    output: list[str] = []
    seen = {source.casefold()} if source else set()
    for value in values:
        text = _clean(value)
        if text and text.casefold() not in seen:
            seen.add(text.casefold())
            output.append(text)
    return output


def _target_for(raw: Mapping[str, Any]) -> str:
    return _clean(raw.get("target") or raw.get("preferred")
                  or raw.get("rendering") or raw.get("proposed_target"))


def _proposal_id(*, kind: str, source: str, target: str,
                 speaker: Optional[str], addressee: Optional[str],
                 relation: Optional[str], usage: str, scope: Any) -> str:
    payload = json.dumps(
        [kind, source.casefold(), target, speaker or "", addressee or "",
         relation or "", usage, scope],
        ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return "bp-" + hashlib.sha256(payload.encode("utf-8")).hexdigest()[:20]


def _make_proposal(state: Mapping[str, Any], *, kind: str, source: str,
                   target: str, aliases: Sequence[str],
                   evidence: Optional[Mapping[str, Any]],
                   entity_type: str = "", speaker: Optional[str] = None,
                   addressee: Optional[str] = None,
                   relation: Optional[str] = None, usage: str = "",
                   scope: Any = "document", exceptions: Any = (),
                   origin: str = _ORIGIN) -> Optional[dict[str, Any]]:
    source = _clean(source)
    if not source or evidence is None:
        return None
    target = _clean(target)
    scope_value = scope if isinstance(scope, str) and scope.strip() \
        else scope if isinstance(scope, Mapping) else "document"
    usage_text = _clean(usage)
    relation_text = _clean(relation) or None
    speaker_text = _clean(speaker) or None
    addressee_text = _clean(addressee) or None
    entity_text = _clean(entity_type).lower()
    proposal = {
        "proposal_id": _proposal_id(
            kind=kind, source=source, target=target, speaker=speaker_text,
            addressee=addressee_text, relation=relation_text,
            usage=usage_text, scope=scope_value),
        "version": 1,
        "kind": kind,
        "source": source,
        "aliases": list(aliases),
        "target": target,
        "entity_type": entity_text,
        "speaker": speaker_text,
        "addressee": addressee_text,
        "relation": relation_text,
        "usage": usage_text,
        "scope": scope_value,
        "exceptions": copy.deepcopy(
            list(exceptions) if isinstance(exceptions, (list, tuple))
            else ([] if exceptions in (None, "") else [exceptions])),
        "evidence": [dict(evidence)],
        "inferred": True,
        "needs_verification": True,
        "status": "proposed",
        "order_id": "",
        "order_version": None,
        "decided_at": None,
        "decided_by": "",
        "decision_reason": "",
        "origin": origin,
    }
    return proposal


def _raw_rows(state: Mapping[str, Any]) -> list[tuple[Mapping[str, Any], str]]:
    rows: list[tuple[Mapping[str, Any], str]] = []
    for key in ("glossary", "glossary_draft", "auto_term_entries",
                "entity_registry"):
        raw = state.get(key)
        if not isinstance(raw, (list, tuple)):
            continue
        for item in raw:
            if isinstance(item, Mapping):
                rows.append((item, key))
    return rows


def _address_proposals(state: Mapping[str, Any], paragraphs=None
                       ) -> list[dict[str, Any]]:
    proposals: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()

    def add(raw: Any, *, default_kind: str = "address_rule") -> None:
        if not isinstance(raw, Mapping):
            return
        if _clean(raw.get("status")).lower() in (
                "locked", "rejected", "human_accepted", "reviewed",
                "confirmed"):
            return
        source = _clean(raw.get("source") or raw.get("source_form")
                        or raw.get("subject") or raw.get("term"))
        if not source:
            return
        raw_kind = _clean(raw.get("kind") or raw.get("proposal_kind")).lower()
        usage = _clean(raw.get("usage") or raw.get("use")).lower()
        if default_kind == "relation" or raw_kind == "relation":
            kind = "relation"
        elif raw_kind in ("address_rule", "work_title", "concept", "entity",
                          "term"):
            kind = raw_kind
        else:
            kind = default_kind
        if kind not in ("address_rule", "relation") and not (
                usage == "address" and (raw.get("speaker")
                                        or raw.get("from_speaker"))):
            return
        if raw_kind not in ("address_rule", "relation") \
                and usage != "address" \
                and not (raw.get("speaker") or raw.get("from_speaker")) \
                and kind != "address_rule":
            return
        target = _target_for(raw)
        if kind == "relation" and not target:
            target = _clean(raw.get("object") or raw.get("target"))
        speaker = raw.get("speaker") or raw.get("from_speaker")
        addressee = (raw.get("addressee") if raw.get("addressee") is not None
                     else raw.get("object") if raw.get("object") is not None
                     else raw.get("person"))
        relation = raw.get("relation") or raw.get("relation_key")
        aliases = _aliases_for(raw, source)
        evidence = _evidence_for(
            state, source, aliases, raw=raw, paragraphs=paragraphs)
        proposal = _make_proposal(
            state, kind=kind, source=source, target=target, aliases=aliases,
            evidence=evidence, entity_type=_clean(raw.get("entity_type")),
            speaker=speaker, addressee=addressee, relation=relation,
            usage=usage or "address", scope=raw.get("scope") or "document",
            exceptions=raw.get("exceptions") or ())
        if proposal is None:
            return
        key = (str(proposal["kind"]), str(proposal["source"]).casefold())
        if key in seen:
            return
        seen.add(key)
        proposals.append(proposal)

    for key in _ADDRESS_KEYS:
        raw = state.get(key)
        default_kind = "relation" if key == "relation_candidates" else "address_rule"
        if isinstance(raw, Mapping):
            nested = raw.get("candidates") or raw.get("proposals")
            if isinstance(nested, (list, tuple)):
                for item in nested:
                    add(item, default_kind=default_kind)
            elif any(field in raw for field in ("source", "source_form")):
                add(raw, default_kind=default_kind)
            else:
                for item in raw.values():
                    add(item, default_kind=default_kind)
        elif isinstance(raw, (list, tuple)):
            for item in raw:
                add(item, default_kind=default_kind)
    for raw, _store in _raw_rows(state):
        raw_kind = _clean(raw.get("kind") or raw.get("proposal_kind")).lower()
        usage = _clean(raw.get("usage") or raw.get("use")).lower()
        if raw_kind in ("address_rule", "relation") or usage == "address" \
                or raw.get("speaker") or raw.get("addressee"):
            add(raw)
    return proposals


def _book_bible_candidates(state: Mapping[str, Any]) -> list[dict[str, Any]]:
    try:
        from . import book_bible  # noqa: PLC0415
        from . import models  # noqa: PLC0415
    except Exception:  # noqa: BLE001 - disabled/broken aggregation never breaks a job
        return []
    merged: list[Any] = []
    for key in ("glossary", "glossary_draft", "auto_term_entries"):
        raw = state.get(key)
        if isinstance(raw, (list, tuple)):
            merged.extend(raw)
    if not state.get("auto_term_entries"):
        legacy = state.get("auto_terms")
        if isinstance(legacy, Mapping):
            merged.extend({"source": key, "target": value,
                           "status": "provisional"}
                          for key, value in legacy.items())
    augmented = dict(state)
    augmented["glossary"] = models.normalize_glossary(merged)
    try:
        return list(book_bible.candidate_entries(
            augmented, limit=MAX_PROPOSALS + 1, include_relations=False))
    except Exception:  # noqa: BLE001 - candidate aggregation is best-effort
        return []


def _collect_proposals(state: Mapping[str, Any], *,
                       paragraphs: Optional[Sequence[Any]] = None
                       ) -> list[dict[str, Any]]:
    if not isinstance(state, Mapping):
        return []
    raw_meta: dict[str, Mapping[str, Any]] = {}
    for raw, _store in _raw_rows(state):
        source = _clean(raw.get("source") or raw.get("source_form"))
        key = source.casefold()
        if key and key not in raw_meta:
            raw_meta[key] = raw
    address = _address_proposals(state, paragraphs)
    address_keys = {str(item["source"]).casefold() for item in address}
    proposals: list[dict[str, Any]] = list(address)
    seen: set[str] = set(address_keys)
    try:
        from . import terminology  # noqa: PLC0415
    except Exception:  # noqa: BLE001
        terminology = None

    for candidate in _book_bible_candidates(state):
        if not isinstance(candidate, Mapping):
            continue
        source = _clean(candidate.get("source"))
        key = source.casefold()
        if not source or key in seen:
            continue
        raw = raw_meta.get(key, {})
        kind = _clean(candidate.get("kind")).lower()
        raw_kind = _clean(raw.get("kind") or raw.get("proposal_kind")).lower()
        if raw_kind in ("address_rule", "relation", "concept", "work_title",
                        "entity", "term"):
            kind = raw_kind
        note = _clean(candidate.get("note"), 1000)
        origins = set(candidate.get("origins") or ())
        target = _clean(candidate.get("proposed_target")) or _target_for(raw)
        if kind == "entity":
            if "book_title" in origins or "书名" in note or "副标题" in note \
                    or (terminology is not None and target
                        and terminology.has_title_marks(target)):
                kind = "work_title"
        elif kind == "term":
            if "核心概念" in note or "概念" in note:
                kind = "concept"
        elif kind not in ("work_title", "concept", "entity", "term"):
            kind = "term"
        aliases = _aliases_for(raw, source, candidate.get("aliases") or ())
        evidence = _evidence_for(
            state, source, aliases,
            segments=candidate.get("segments") or (),
            raw=raw, paragraphs=paragraphs)
        entity_type = _clean(candidate.get("entity_type")
                             or raw.get("entity_type")).lower()
        if kind == "work_title" and not entity_type:
            entity_type = "book"
        proposal = _make_proposal(
            state, kind=kind, source=source, target=target, aliases=aliases,
            evidence=evidence, entity_type=entity_type,
            speaker=raw.get("speaker") or raw.get("from_speaker"),
            addressee=raw.get("addressee") or raw.get("object"),
            relation=raw.get("relation") or raw.get("relation_key"),
            usage=_clean(raw.get("usage") or raw.get("use")),
            scope=candidate.get("scope") or raw.get("scope") or "document",
            exceptions=raw.get("exceptions") or (),
            origin="model_extraction")
        if proposal is None:
            continue
        seen.add(key)
        proposals.append(proposal)
    # Book Bible candidate aggregation hides candidates that overlap a
    # confirmed authority.  Existing extraction candidates with the same
    # source are still proposed so approval can report a human-lock conflict
    # instead of silently dropping them.  Already-seen sources are skipped.
    for raw, store in _raw_rows(state):
        source = _clean(raw.get("source") or raw.get("source_form"))
        key = source.casefold()
        if not source or key in seen:
            continue
        status = _clean(raw.get("status")).lower()
        if status in ("locked", "rejected", "human_accepted", "reviewed",
                      "confirmed"):
            continue
        raw_kind = _clean(raw.get("kind") or raw.get("proposal_kind")).lower()
        kind = raw_kind if raw_kind in (
            "term", "entity", "work_title", "concept") else (
            "entity" if store == "entity_registry" else "term")
        target = _target_for(raw)
        aliases = _aliases_for(raw, source)
        evidence = _evidence_for(
            state, source, aliases, raw=raw, paragraphs=paragraphs)
        proposal = _make_proposal(
            state, kind=kind, source=source, target=target, aliases=aliases,
            evidence=evidence,
            entity_type=_clean(raw.get("entity_type")).lower(),
            speaker=raw.get("speaker") or raw.get("from_speaker"),
            addressee=raw.get("addressee") or raw.get("object"),
            relation=raw.get("relation") or raw.get("relation_key"),
            usage=_clean(raw.get("usage") or raw.get("use")),
            scope=raw.get("scope") or "document",
            exceptions=raw.get("exceptions") or (),
            origin="model_extraction")
        if proposal is None:
            continue
        seen.add(key)
        proposals.append(proposal)
    kind_rank = {
        "address_rule": 0, "entity": 1, "work_title": 2,
        "term": 3, "concept": 4, "relation": 5,
    }
    proposals.sort(key=lambda item: (
        0 if item.get("target") else 1,
        kind_rank.get(str(item.get("kind") or ""), 9),
        str(item.get("source") or "").casefold(),
        str(item.get("proposal_id") or ""),
    ))
    return proposals


def build_proposals(state: Mapping[str, Any], *,
                    paragraphs: Optional[Sequence[Any]] = None,
                    max_proposals: int = MAX_PROPOSALS
                    ) -> list[dict[str, Any]]:
    """Pure: turn existing extraction candidates into pending proposals."""
    proposals = _collect_proposals(state, paragraphs=paragraphs)
    cap = max(0, int(max_proposals or 0))
    return proposals[:cap] if cap else []


def proposals_for_state(state: Mapping[str, Any], **kwargs: Any
                        ) -> list[dict[str, Any]]:
    return build_proposals(state, **kwargs)


def _content_key(row: Mapping[str, Any]) -> str:
    fields = (
        "proposal_id", "version", "kind", "source", "aliases", "target",
        "entity_type", "speaker", "addressee", "relation", "usage", "scope",
        "exceptions", "evidence", "inferred", "needs_verification", "origin",
    )
    payload = {field: copy.deepcopy(row.get(field)) for field in fields}
    return json.dumps(payload, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))


def _already_covered(proposals: Sequence[Mapping[str, Any]],
                     existing: Mapping[str, Any]) -> bool:
    rows = existing.get("proposals")
    if not isinstance(rows, (list, tuple)) or not rows:
        return False
    by_id = {str(row.get("proposal_id") or ""): row
             for row in rows if isinstance(row, Mapping)}
    if not proposals:
        return True
    for proposal in proposals:
        row = by_id.get(str(proposal.get("proposal_id") or ""))
        if row is None or _content_key(row) != _content_key(proposal):
            return False
    return True


def _sync_approval_state(state: MutableMapping[str, Any], job_id: str) -> bool:
    core = _core()
    try:
        fresh = core.load_job_state(job_id)
    except Exception:  # noqa: BLE001
        return False
    if not isinstance(fresh, Mapping):
        return False
    if _approval_state.APPROVAL_KEY in fresh:
        state[_approval_state.APPROVAL_KEY] = copy.deepcopy(
            fresh.get(_approval_state.APPROVAL_KEY))
        return True
    return False


def produce(job_id: str, state: MutableMapping[str, Any], *,
            actor: str = "system", source: str = "system",
            paragraphs: Optional[Sequence[Any]] = None) -> dict[str, Any]:
    """Generate proposals and submit one pending work order (enabled only)."""
    if not isinstance(state, MutableMapping):
        return {"changed": False, "reason": "invalid_state",
                "proposals": [], "warnings": [], "submitted": False}
    if not enabled(state):
        return {"changed": False, "reason": "feature_disabled",
                "proposals": [], "warnings": [], "submitted": False}
    core = _core()
    existing_view = _approval_state.read_book_bible_approval(state)
    disk_existing = None
    try:
        disk = core.load_job_state(job_id)
    except Exception:  # noqa: BLE001
        disk = None
    if isinstance(disk, Mapping):
        disk_existing = _approval_state.read_book_bible_approval(disk)
        if disk_existing.payload is not None and existing_view.payload is None:
            state[_approval_state.APPROVAL_KEY] = copy.deepcopy(
                disk.get(_approval_state.APPROVAL_KEY))
            existing_view = disk_existing
    if existing_view.read_only or existing_view.passthrough:
        return {"changed": False, "reason": "read_only_high_version",
                "proposals": [], "warnings": [], "submitted": False}
    existing_payload = existing_view.payload if isinstance(
        existing_view.payload, Mapping) else {}
    existing_wo = existing_payload.get("work_order") if isinstance(
        existing_payload, Mapping) else None
    existing_status = str((existing_wo or {}).get("status") or "").lower()
    if existing_status == "approved":
        _sync_approval_state(state, job_id)
        return {"changed": False, "reason": "already_approved",
                "proposals": [], "warnings": [], "submitted": False,
                "order_id": str((existing_wo or {}).get("order_id") or ""),
                "version": (existing_wo or {}).get("version")}
    if existing_status == "rejected":
        # Only the user asking to start again may send it back for approval
        # (:func:`resubmit_rejected`); a run or a recovery never does.
        _sync_approval_state(state, job_id)
        return {"changed": False, "reason": "rejected",
                "proposals": [], "warnings": [], "submitted": False,
                "order_id": str((existing_wo or {}).get("order_id") or ""),
                "version": (existing_wo or {}).get("version")}
    all_proposals = _collect_proposals(state, paragraphs=paragraphs)
    if existing_wo is not None and existing_status in {
            "pending_approval", "approved", "rejected", "proposed"} \
            and _already_covered(all_proposals, existing_payload):
        _sync_approval_state(state, job_id)
        return {"changed": False, "reason": "unchanged",
                "proposals": [], "warnings": [], "submitted": False,
                "order_id": str((existing_wo or {}).get("order_id") or ""),
                "version": (existing_wo or {}).get("version")}
    if not all_proposals:
        return {"changed": False, "reason": "no_proposals",
                "proposals": [], "warnings": [], "submitted": False}
    from .application import operations  # noqa: PLC0415

    result = operations.submit_book_bible_approval(
        job_id, all_proposals, actor=actor, source=source)
    if result.get("changed"):
        _sync_approval_state(state, job_id)
        warnings = list(result.get("warnings") or [])
        if warnings:
            current = state.get("warnings")
            if not isinstance(current, list):
                current = []
                state["warnings"] = current
            for warning in warnings:
                if warning not in current:
                    current.append(warning)
        return {
            "changed": True,
            "reason": str(result.get("reason") or "submitted"),
            "submitted": True,
            "proposal_ids": list(result.get("proposal_ids") or []),
            "order_id": str(result.get("order_id") or ""),
            "version": result.get("version"),
            "proposal_hash": str(result.get("proposal_hash") or ""),
            "source_signature": str(result.get("source_signature") or ""),
            "warnings": warnings,
            "proposals": [item.get("proposal_id") for item in all_proposals],
        }
    return {
        "changed": False,
        "reason": str(result.get("reason") or "not_submitted"),
        "submitted": False,
        "proposals": [item.get("proposal_id") for item in all_proposals],
        "warnings": list(result.get("warnings") or []),
        "order_id": str(result.get("order_id") or ""),
        "version": result.get("version"),
    }


produce_proposals = produce


#: Work orders the user rejected, kept when a newer one replaces them.
REJECTIONS_KEY = "book_bible_rejections"


def resubmit_rejected(job_id: str, *, actor: str = "user") -> bool:
    """The user pressed Start / Continue on a rejected task: ask again.

    Submits a new pending order (next version) even when nothing changed.  The
    check and the submit share one transaction, so two clicks make one order.
    """
    core = _core()
    with core.job_state_mutation_lock(job_id):
        state = core.load_job_state(job_id)
        if not state or not enabled(state):
            return False
        payload = _approval_state.read_book_bible_approval(state).payload
        order = (payload or {}).get("work_order") or {}
        if str(order.get("status") or "").lower() != "rejected":
            return False
        rejected_ids = set(order.get("proposal_ids") or ())
        proposals = _collect_proposals(state) or [
            dict(row) for row in payload.get("proposals") or []
            if row.get("proposal_id") in rejected_ids]
        # A retry after a failed submit must not record the same order twice.
        history = state.setdefault(REJECTIONS_KEY, [])
        key = (order.get("order_id"), order.get("version"))
        if all((row.get("order_id"), row.get("version")) != key
               for row in history):
            history.append(copy.deepcopy(dict(order)))
            core.save_job_state(job_id, state)
        from .application import operations  # noqa: PLC0415

        return bool(operations.submit_book_bible_approval(
            job_id, proposals, actor=actor).get("changed"))


def produce_if_enabled(job_id: str, state: MutableMapping[str, Any], *,
                       actor: str = "system", source: str = "system",
                       paragraphs: Optional[Sequence[Any]] = None
                       ) -> Any:
    """Pipeline hook: disabled -> None; enabled -> blocked gate view or None.

    Disabled returns before reading any candidate or touching state.  Enabled
    returns the recoverable blocked pipeline view when the resulting work order
    is pending approval; an allowed start returns ``None`` so the legacy
    pipeline continues unchanged.
    """
    if not enabled(state):
        return None
    produce(job_id, state, actor=actor, source=source, paragraphs=paragraphs)
    from . import book_bible_approval_gate as _gate  # noqa: PLC0415
    gate_result = _gate.gate_pipeline_state(job_id, state)
    return gate_result
