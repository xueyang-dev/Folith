"""Occurrence identity and evidence for the Living Book Bible (#944 §1).

Pure, deterministic, in-memory logic: no UI, persistence, network or model
calls.  Each mention of a known surface form becomes an :class:`Occurrence`
with its own segment UID, source span, candidates and decision status, so the
same surface may recall several entities and two mentions in one segment can
be judged independently.

Recall is deliberately only recall: short names, case folding and controlled
morphological forms produce candidates, never a confirmed identity.  Longer
known forms keep the existing terminology longest-match protection (for
example ``大模型`` wins over ``模型`` when both are known), and source changes
are revalidated by segment UID plus the original text so stale offsets are
dropped rather than reused.

External disambiguation (model, human or fixture) is accepted only through
:func:`apply_disambiguation`, which checks the candidate ID, the quote and its
position against the segment source.  A valid model-style suggestion becomes
``proposed``; only an explicitly confirmed decision becomes ``confirmed``.
A rejected suggestion never changes the occurrence.
"""
from __future__ import annotations

import dataclasses
import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Iterator, Mapping, Optional, Sequence

from . import terminology

__all__ = [
    "STATUS_CONFIRMED",
    "STATUS_NEEDS_REVIEW",
    "STATUS_PROPOSED",
    "USAGE_PLAIN",
    "USAGE_UNKNOWN",
    "USAGE_WORK_TITLE",
    "DisambiguationProposal",
    "DisambiguationResult",
    "Entity",
    "Occurrence",
    "VALID_STATUSES",
    "apply_disambiguation",
    "disambiguate_occurrences",
    "recall_occurrences",
    "revalidate_occurrences",
]

STATUS_CONFIRMED = "confirmed"
STATUS_PROPOSED = "proposed"
STATUS_NEEDS_REVIEW = "needs_review"
VALID_STATUSES = frozenset({STATUS_CONFIRMED, STATUS_PROPOSED, STATUS_NEEDS_REVIEW})

USAGE_WORK_TITLE = terminology.USAGE_WORK_TITLE
USAGE_PLAIN = terminology.USAGE_PLAIN
USAGE_UNKNOWN = "unknown"

# Entity types whose mentions are work-title usages (existing #866 vocabulary).
_WORK_TITLE_ENTITY_TYPES = frozenset({
    "article", "artwork", "book", "film", "periodical", "publication",
    "work", "work_title",
})

# Short context kept in deterministic evidence records.
_CONTEXT_CHARS = 80


def _clean(value: Any, limit: int = 320) -> str:
    text = re.sub(r"\s+", " ", str(value or "").strip())
    return text[:limit].rstrip()


def _entity_usage(entity_type: str) -> str:
    return (USAGE_WORK_TITLE if str(entity_type or "").strip().lower()
            in _WORK_TITLE_ENTITY_TYPES else USAGE_PLAIN)


@dataclass(frozen=True, init=False)
class Entity:
    """An entity has an independent ID, a type and aliases for recall.

    ``aliases`` are the surface forms used for matching; a separately supplied
    canonical ``source``/``name`` is matched too.  The ID is authoritative and
    is never derived from a surface, so two entities sharing a surface (for
    example a work titled ``Poetry`` and the ordinary concept ``poetry``) stay
    distinct.
    """

    id: str
    entity_type: str
    aliases: tuple[str, ...]
    source: str = ""

    def __init__(
        self,
        id: str,
        entity_type: str = "other_proper_noun",
        aliases: Sequence[str] | str = (),
        source: str = "",
        *,
        type: Optional[str] = None,
        kind: Optional[str] = None,
        name: Optional[str] = None,
        source_form: Optional[str] = None,
    ) -> None:
        chosen_type = entity_type
        if type is not None:
            chosen_type = type
        elif kind is not None and chosen_type == "other_proper_noun":
            chosen_type = kind
        chosen_source = source or name or source_form or ""
        if isinstance(aliases, str):
            raw_aliases: Sequence[str] = (aliases,)
        else:
            raw_aliases = aliases or ()
        seen: set[str] = set()
        cleaned_aliases: list[str] = []
        for item in raw_aliases:
            text = _clean(item)
            key = text.casefold()
            if text and key not in seen:
                seen.add(key)
                cleaned_aliases.append(text)
        object.__setattr__(self, "id", str(id or "").strip())
        object.__setattr__(
            self, "entity_type",
            str(chosen_type or "other_proper_noun").strip().lower()
            or "other_proper_noun")
        object.__setattr__(self, "aliases", tuple(cleaned_aliases))
        object.__setattr__(self, "source", _clean(chosen_source))

    @property
    def type(self) -> str:
        return self.entity_type

    @property
    def usage(self) -> str:
        return _entity_usage(self.entity_type)

    def match_forms(self) -> tuple[str, ...]:
        """All base forms used for recall (aliases and canonical source)."""
        forms: list[str] = []
        seen: set[str] = set()
        candidates = list(self.aliases)
        if self.source:
            candidates.append(self.source)
        for form in candidates:
            text = _clean(form)
            key = text.casefold()
            if text and key not in seen:
                seen.add(key)
                forms.append(text)
        return tuple(forms)


@dataclass(frozen=True)
class Occurrence:
    """One source mention with its independent span and decision state."""

    segment_uid: str
    start: int
    end: int
    surface: str
    candidate_ids: tuple[str, ...] = ()
    usage: str = USAGE_UNKNOWN
    evidence: tuple[Mapping[str, Any], ...] = ()
    status: str = STATUS_PROPOSED
    entity_id: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "segment_uid", str(self.segment_uid or ""))
        object.__setattr__(self, "start", int(self.start))
        object.__setattr__(self, "end", int(self.end))
        object.__setattr__(self, "surface", str(self.surface or ""))
        if self.start < 0 or self.end < self.start:
            raise ValueError("Occurrence span must be non-negative and ordered")
        if isinstance(self.candidate_ids, str):
            raw_candidates: Sequence[str] = (self.candidate_ids,)
        else:
            raw_candidates = self.candidate_ids or ()
        candidates: list[str] = []
        seen_candidates: set[str] = set()
        for candidate in raw_candidates:
            text = str(candidate or "").strip()
            if text and text not in seen_candidates:
                seen_candidates.add(text)
                candidates.append(text)
        object.__setattr__(self, "candidate_ids", tuple(candidates))
        status = str(self.status or STATUS_PROPOSED).strip().lower()
        if status not in VALID_STATUSES:
            raise ValueError(
                f"Unknown occurrence status {status!r}; expected one of "
                f"{sorted(VALID_STATUSES)}")
        object.__setattr__(self, "status", status)
        object.__setattr__(self, "entity_id", str(self.entity_id or "").strip())
        if not isinstance(self.evidence, tuple):
            object.__setattr__(self, "evidence", tuple(self.evidence or ()))
        usage = str(self.usage or "").strip() or USAGE_UNKNOWN
        object.__setattr__(self, "usage", usage)

    @property
    def span(self) -> tuple[int, int]:
        return (self.start, self.end)

    @property
    def source_span(self) -> tuple[int, int]:
        return (self.start, self.end)

    @property
    def quote(self) -> str:
        return self.surface

    @property
    def text(self) -> str:
        return self.surface

    @property
    def decision_status(self) -> str:
        return self.status

    @property
    def candidates(self) -> tuple[str, ...]:
        return self.candidate_ids

    @property
    def candidate_entity_ids(self) -> tuple[str, ...]:
        return self.candidate_ids

    @property
    def selected_entity_id(self) -> str:
        return self.entity_id

    @property
    def resolved_entity_id(self) -> str:
        return self.entity_id


@dataclass(frozen=True)
class DisambiguationProposal:
    """An external judgement to validate against one occurrence.

    ``quote`` must occur in the segment source and cover/align with the
    occurrence span; ``entity_id`` must be one of the occurrence's candidates.
    ``confirmed`` is true only for an explicitly confirmed (human) decision;
    ordinary model-style proposals stay ``proposed`` after validation.
    """

    entity_id: str
    quote: str
    segment_uid: str = ""
    start: Optional[int] = None
    end: Optional[int] = None
    occurrence_index: Optional[int] = None
    usage: str = ""
    confirmed: bool = False


@dataclass
class DisambiguationResult:
    occurrences: list[Occurrence]
    accepted: list[dict[str, Any]] = field(default_factory=list)
    rejected: list[dict[str, Any]] = field(default_factory=list)

    @property
    def accepted_count(self) -> int:
        return len(self.accepted)

    @property
    def rejected_count(self) -> int:
        return len(self.rejected)


# ---------------- input normalization -------------------------------------
def _segment_text(raw: Any) -> str:
    if isinstance(raw, str):
        return raw
    if isinstance(raw, Mapping):
        for key in ("source", "text", "para", "source_text"):
            value = raw.get(key)
            if value is not None:
                return str(value)
        return ""
    if isinstance(raw, (tuple, list)) and len(raw) >= 2:
        return str(raw[1] or "")
    return str(raw or "")


def _is_sequence(value: Any) -> bool:
    return isinstance(value, Sequence) and not isinstance(value, (str, bytes))


def _iter_segments(segments: Any) -> Iterator[tuple[str, str]]:
    """Yield ``(segment_uid, source_text)`` from common segment containers.

    Accepted shapes: ``{uid: text}``, ``[(uid, text), ...]``, a sequence of
    ``{"segment_uid"/"uid"/"segment_id": ..., "source"/"text": ...}`` rows, or
    a state-like mapping carrying ``pairs``/``paras``.  Plain string lists use
    their positional index as UID (callers needing stable identity should pass
    explicit UIDs).
    """
    if segments is None:
        return
    if isinstance(segments, Mapping):
        pairs = segments.get("pairs")
        paras = segments.get("paras")
        if _is_sequence(pairs):
            for index, pair in enumerate(pairs or []):
                uid = ""
                source = ""
                if isinstance(pair, Mapping):
                    uid = str(pair.get("segment_uid") or pair.get("uid")
                              or pair.get("segment_id") or "")
                    source = str(pair.get("source") or pair.get("text") or "")
                if not source and _is_sequence(paras) and index < len(paras):
                    source = str(paras[index] or "")
                yield (uid or str(index)), source
            return
        if _is_sequence(paras):
            for index, para in enumerate(paras or []):
                yield str(index), str(para or "")
            return
        for uid, raw in segments.items():
            yield str(uid), _segment_text(raw)
        return
    if isinstance(segments, (str, bytes)):
        yield "0", str(segments)
        return
    for index, item in enumerate(segments):
        if isinstance(item, Mapping):
            uid = str(item.get("segment_uid") or item.get("uid")
                      or item.get("segment_id") or "")
            yield (uid or str(index)), _segment_text(item)
        elif isinstance(item, (tuple, list)) and len(item) >= 2:
            yield str(item[0]), str(item[1] or "")
        else:
            yield str(index), _segment_text(item)


def _segment_text_map(segments: Any) -> dict[str, str]:
    output: dict[str, str] = {}
    for uid, text in _iter_segments(segments):
        output[uid] = text
    return output


def _coerce_entity(raw: Any) -> Optional[Entity]:
    if isinstance(raw, Entity):
        return raw if raw.id else None
    if isinstance(raw, str):
        text = _clean(raw)
        return Entity(text, "other_proper_noun", (text,)) if text else None
    if isinstance(raw, Mapping):
        entity_id = (raw.get("id") or raw.get("entity_id") or raw.get("uid")
                     or raw.get("source") or raw.get("source_form") or "")
        if not str(entity_id or "").strip():
            return None
        entity_type = (raw.get("entity_type") or raw.get("type")
                       or raw.get("kind") or "other_proper_noun")
        aliases = raw.get("aliases")
        if aliases is None:
            aliases = raw.get("source_aliases")
        source = (raw.get("source") or raw.get("source_form")
                  or raw.get("name") or "")
        return Entity(str(entity_id), str(entity_type), aliases or (),
                      str(source))
    return None


def _coerce_entities(entities: Any) -> list[Entity]:
    if isinstance(entities, (Entity, Mapping, str)):
        raw_iter: Iterable[Any] = (entities,)
    else:
        raw_iter = entities or ()
    by_id: dict[str, Entity] = {}
    order: list[str] = []
    for raw in raw_iter:
        entity = _coerce_entity(raw)
        if entity is None:
            continue
        existing = by_id.get(entity.id)
        if existing is None:
            by_id[entity.id] = entity
            order.append(entity.id)
        else:
            merged = Entity(
                entity.id, existing.entity_type,
                tuple(existing.aliases) + tuple(entity.aliases),
                existing.source or entity.source)
            by_id[entity.id] = merged
    return [by_id[entity_id] for entity_id in order]


# ---------------- recall ---------------------------------------------------
def _spans_covered_by_longer(span: tuple[int, int],
                             all_spans: Sequence[tuple[int, int]]) -> bool:
    start, end = span
    for outer_start, outer_end in all_spans:
        if (outer_start <= start and outer_end >= end
                and (outer_start < start or outer_end > end)):
            return True
    return False


def _infer_occurrence_usage(text: str, start: int, end: int, surface: str,
                            candidate_entities: Sequence[Entity]) -> str:
    candidate_usages = {entity.usage for entity in candidate_entities}
    if len(candidate_usages) == 1:
        return next(iter(candidate_usages))
    if terminology.title_marked_span(text, start, end):
        return USAGE_WORK_TITLE
    left = text[:max(0, start)].rstrip()
    right = text[min(len(text), end):].lstrip()
    if left and right and (
            (left[-1], right[0]) in (("《", "》"), ("〈", "〉"), ("『", "』"),
                                     ("「", "」"), ("“", "”"), ("‘", "’"),
                                     ("\"", "\""), ("'", "'"))):
        return USAGE_WORK_TITLE
    if any(ch.isupper() for ch in surface):
        return USAGE_WORK_TITLE
    if surface and surface.islower():
        return USAGE_PLAIN
    return USAGE_UNKNOWN


def _all_match_forms(entity: Entity) -> tuple[str, ...]:
    forms: list[str] = []
    seen: set[str] = set()
    for base in entity.match_forms():
        for form in terminology.morphological_source_forms(base):
            text = _clean(form)
            key = text.casefold()
            if text and key not in seen:
                seen.add(key)
                forms.append(text)
    return tuple(forms)


def _protection_forms(values: Iterable[str]) -> set[str]:
    output: set[str] = set()
    for raw in values or ():
        base = _clean(raw)
        if not base:
            continue
        for form in terminology.morphological_source_forms(base):
            text = _clean(form)
            if text:
                output.add(text)
    return output


def recall_occurrences(
    segments: Any,
    entities: Any,
    known_terms: Optional[Iterable[str]] = None,
    *,
    protected_terms: Optional[Iterable[str]] = None,
) -> list[Occurrence]:
    """Recall entity mentions in ``segments`` without resolving ambiguity.

    ``segments`` accepts a UID->text mapping or segment rows (see
    :func:`_iter_segments`).  ``entities`` accepts :class:`Entity` objects (or
    equivalent mappings).  Matching is case-insensitive and includes the
    controlled morphological forms from :mod:`folith.terminology`; those
    variants, short names and aliases only add candidates.  A longer known
    form suppresses a shorter span it covers (existing longest-match
    protection, e.g. ``大模型`` over ``模型`` when both are known).

    ``known_terms``/``protected_terms`` add extra protected longer forms that
    are not themselves entities.  No model is called.  The result is ordered
    by segment input order, span start/end and stable candidate order.
    """
    entity_list = _coerce_entities(entities)
    if not entity_list:
        return []
    entity_by_id = {entity.id: entity for entity in entity_list}
    entity_order = [entity.id for entity in entity_list]

    # form (casefold-insensitive surface) -> entity IDs that match that form
    form_entities: dict[str, list[str]] = {}
    entity_forms: dict[str, set[str]] = {entity.id: set() for entity in entity_list}
    for entity in entity_list:
        for form in _all_match_forms(entity):
            bucket = form_entities.setdefault(form, [])
            if entity.id not in bucket:
                bucket.append(entity.id)
            entity_forms[entity.id].add(form)

    protection_forms = set(form_entities)
    extra_terms = list(known_terms or ()) + list(protected_terms or ())
    protection_forms.update(_protection_forms(extra_terms))
    if not protection_forms:
        return []

    occurrences: list[Occurrence] = []
    for segment_uid, text in _iter_segments(segments):
        if not text:
            continue
        candidate_spans: dict[tuple[int, int], dict[str, set[str]]] = {}
        all_spans: set[tuple[int, int]] = set()
        for form in sorted(protection_forms):
            for start, end in terminology.term_spans(form, text):
                if start < 0 or end > len(text) or start >= end:
                    continue
                span = (int(start), int(end))
                all_spans.add(span)
                matched_entities = form_entities.get(form)
                if not matched_entities:
                    continue
                bucket = candidate_spans.setdefault(span, {})
                for entity_id in matched_entities:
                    bucket.setdefault(entity_id, set()).add(form)
        if not candidate_spans:
            continue
        ordered_spans = sorted(all_spans)
        for span in sorted(candidate_spans):
            if _spans_covered_by_longer(span, ordered_spans):
                continue
            start, end = span
            matched = candidate_spans[span]
            candidate_ids = tuple(
                entity_id for entity_id in entity_order if entity_id in matched)
            if not candidate_ids:
                continue
            surface = text[start:end]
            candidate_entities = [entity_by_id[eid] for eid in candidate_ids]
            usage = _infer_occurrence_usage(
                text, start, end, surface, candidate_entities)
            status = (STATUS_PROPOSED if len(candidate_ids) == 1
                      else STATUS_NEEDS_REVIEW)
            evidence = ({
                "kind": "surface_match",
                "segment_uid": segment_uid,
                "quote": surface,
                "start": start,
                "end": end,
                "matched_forms": {
                    entity_id: tuple(sorted(matched[entity_id]))
                    for entity_id in candidate_ids
                },
                "context": text[
                    max(0, start - _CONTEXT_CHARS):
                    min(len(text), end + _CONTEXT_CHARS)
                ],
            },)
            occurrences.append(Occurrence(
                segment_uid=segment_uid,
                start=start,
                end=end,
                surface=surface,
                candidate_ids=candidate_ids,
                usage=usage,
                evidence=evidence,
                status=status,
            ))
    return occurrences


# ---------------- source-change revalidation ------------------------------
def revalidate_occurrences(occurrences: Sequence[Occurrence],
                           segments: Any) -> list[Occurrence]:
    """Keep occurrences still valid by segment UID + original surface text.

    Anything whose UID is gone, whose span is out of range, or whose old span
    no longer holds the exact ``surface`` is dropped (stale offsets are never
    reused).  A fresh :func:`recall_occurrences` on the new source supplies the
    updated spans; this helper only filters an existing list.
    """
    source_map = _segment_text_map(segments)
    kept: list[Occurrence] = []
    for occurrence in occurrences or ():
        text = source_map.get(occurrence.segment_uid)
        if text is None:
            continue
        if not (0 <= occurrence.start < occurrence.end <= len(text)):
            continue
        if text[occurrence.start:occurrence.end] != occurrence.surface:
            continue
        kept.append(occurrence)
    return kept


# ---------------- external disambiguation interface -----------------------
def _proposal_mapping(raw: Any) -> dict[str, Any]:
    if isinstance(raw, Mapping):
        return dict(raw)
    if dataclasses.is_dataclass(raw):
        return {field_name: getattr(raw, field_name)
                for field_name in raw.__dataclass_fields__}
    if hasattr(raw, "__dict__"):
        return dict(vars(raw))
    return {}


def _proposal_span(proposal: Mapping[str, Any]) -> tuple[Any, Any]:
    raw_span = proposal.get("span")
    if raw_span is None:
        raw_span = proposal.get("position")
    if isinstance(raw_span, Mapping):
        return raw_span.get("start"), raw_span.get("end")
    if isinstance(raw_span, (tuple, list)) and len(raw_span) >= 2:
        return raw_span[0], raw_span[1]
    return (proposal.get("start", proposal.get("start_offset")),
            proposal.get("end", proposal.get("end_offset")))


def _proposal_entity_id(proposal: Mapping[str, Any]) -> str:
    return str(proposal.get("entity_id")
               or proposal.get("candidate_id")
               or proposal.get("candidate_entity_id")
               or proposal.get("id") or "").strip()


def _proposal_quote(proposal: Mapping[str, Any]) -> str:
    return str(proposal.get("quote")
               or proposal.get("evidence_quote")
               or proposal.get("citation")
               or proposal.get("text") or "")


def _find_target_index(
    proposal: Mapping[str, Any],
    occurrences: Sequence[Occurrence],
    source_map: Optional[dict[str, str]],
) -> tuple[Optional[int], str]:
    raw_index = proposal.get("occurrence_index", proposal.get("index"))
    if raw_index is not None and not isinstance(raw_index, bool):
        try:
            index = int(raw_index)
        except (TypeError, ValueError):
            return None, "invalid_occurrence_index"
        if 0 <= index < len(occurrences):
            return index, ""
        return None, "occurrence_not_found"
    uid = str(proposal.get("segment_uid") or proposal.get("uid")
              or proposal.get("segment_id") or "")
    start, end = _proposal_span(proposal)
    if uid and start is not None and end is not None:
        try:
            start_int, end_int = int(start), int(end)
        except (TypeError, ValueError):
            return None, "invalid_position"
        matches = [
            index for index, item in enumerate(occurrences)
            if item.segment_uid == uid and item.start == start_int
            and item.end == end_int
        ]
        if not matches:
            quote = _proposal_quote(proposal)
            if quote and any(
                    item.segment_uid == uid and item.surface == quote
                    for item in occurrences):
                return None, "position_mismatch"
            return None, "occurrence_not_found"
        if len(matches) > 1:
            return None, "occurrence_ambiguous"
        return matches[0], ""
    if uid:
        quote = _proposal_quote(proposal)
        if quote:
            text = source_map.get(uid) if source_map is not None else None
            matches: list[int] = []
            for index, item in enumerate(occurrences):
                if item.segment_uid != uid:
                    continue
                if item.surface == quote:
                    matches.append(index)
                    continue
                if text is None or quote not in text:
                    continue
                cursor = 0
                while True:
                    found = text.find(quote, cursor)
                    if found < 0:
                        break
                    if found <= item.start and found + len(quote) >= item.end:
                        matches.append(index)
                        break
                    cursor = found + 1
            if len(matches) == 1:
                target = occurrences[matches[0]]
                # Derive the occurrence position; the quote still has to pass
                # the normal source validation below.
                if source_map is not None:
                    text = source_map.get(uid)
                    if text is not None and text[target.start:target.end] != target.surface:
                        return None, "stale_occurrence"
                return matches[0], ""
            if len(matches) > 1:
                return None, "occurrence_ambiguous"
        return None, "occurrence_not_found"
    return None, "occurrence_not_found"


def _normalize_usage(value: Any) -> Optional[str]:
    text = str(value or "").strip().lower()
    if not text:
        return ""
    if text in (USAGE_WORK_TITLE, "title", "work"):
        return USAGE_WORK_TITLE
    if text in (USAGE_PLAIN, "concept", "ordinary"):
        return USAGE_PLAIN
    return None


def _validate_quote_position(
    occurrence: Occurrence,
    quote: str,
    text: str,
) -> Optional[str]:
    if not quote:
        return "missing_quote"
    if quote == occurrence.surface:
        return None
    if quote not in text:
        return "quote_not_in_source"
    start, end = occurrence.start, occurrence.end
    cursor = 0
    while True:
        found = text.find(quote, cursor)
        if found < 0:
            break
        quote_end = found + len(quote)
        if found <= start and quote_end >= end:
            return None
        cursor = found + 1
    return "quote_position_mismatch"


def apply_disambiguation(
    occurrences: Sequence[Occurrence],
    entities: Any,
    proposals: Sequence[Any] | Mapping[str, Any] | Any,
    segments: Any = None,
) -> DisambiguationResult:
    """Validate external candidate-ID/quote/position proposals.

    Each proposal must name one occurrence (by ``segment_uid`` + ``start``/
    ``end`` or ``occurrence_index``), one of its candidate entity IDs and a
    quote that occurs in that segment's source and covers/aligns with the
    occurrence span.  Unknown IDs, non-candidates, missing quotes, quotes not
    in the source, mismatched positions and stale spans are rejected and
    recorded in ``result.rejected`` with a ``reason``; the occurrence is left
    unchanged.  A valid proposal becomes ``proposed`` unless it explicitly
    sets ``confirmed=True`` (human confirmation), in which case it becomes
    ``confirmed``.  No model is called.
    """
    items = list(occurrences or ())
    entity_by_id = {entity.id: entity for entity in _coerce_entities(entities)}
    source_map = _segment_text_map(segments) if segments is not None else None
    if isinstance(proposals, Mapping):
        raw_proposals: Iterable[Any] = (proposals,)
    else:
        raw_proposals = proposals or ()

    updated = list(items)
    accepted: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    decided: set[int] = set()

    for raw in raw_proposals:
        proposal = _proposal_mapping(raw)
        target_index, error = _find_target_index(proposal, items, source_map)
        if target_index is None:
            entry = dict(proposal)
            entry["reason"] = error
            rejected.append(entry)
            continue
        target = items[target_index]
        span_start, span_end = _proposal_span(proposal)
        if span_start is not None and span_end is not None:
            try:
                if (int(span_start), int(span_end)) != target.span:
                    entry = dict(proposal)
                    entry["reason"] = "position_mismatch"
                    rejected.append(entry)
                    continue
            except (TypeError, ValueError):
                entry = dict(proposal)
                entry["reason"] = "invalid_position"
                rejected.append(entry)
                continue
        entity_id = _proposal_entity_id(proposal)
        if not entity_id or entity_id not in entity_by_id:
            entry = dict(proposal)
            entry["reason"] = "unknown_entity"
            rejected.append(entry)
            continue
        if entity_id not in target.candidate_ids:
            entry = dict(proposal)
            entry["reason"] = "not_a_candidate"
            rejected.append(entry)
            continue
        if target_index in decided:
            entry = dict(proposal)
            entry["reason"] = "duplicate_decision"
            rejected.append(entry)
            continue
        raw_usage = proposal.get("usage", "")
        usage = _normalize_usage(raw_usage)
        if usage is None:
            entry = dict(proposal)
            entry["reason"] = "invalid_usage"
            rejected.append(entry)
            continue
        quote = _proposal_quote(proposal)
        if not quote:
            entry = dict(proposal)
            entry["reason"] = "missing_quote"
            rejected.append(entry)
            continue
        segment_text = None
        if source_map is not None:
            if target.segment_uid not in source_map:
                entry = dict(proposal)
                entry["reason"] = "segment_missing"
                rejected.append(entry)
                continue
            segment_text = source_map[target.segment_uid]
            if not (0 <= target.start < target.end <= len(segment_text)):
                entry = dict(proposal)
                entry["reason"] = "stale_occurrence"
                rejected.append(entry)
                continue
            if segment_text[target.start:target.end] != target.surface:
                entry = dict(proposal)
                entry["reason"] = "stale_occurrence"
                rejected.append(entry)
                continue
        else:
            # Without the segment source only an exact surface quote can be
            # verified; larger context quotes need ``segments``.
            segment_text = target.surface
        quote_error = _validate_quote_position(target, quote, segment_text)
        if quote_error:
            entry = dict(proposal)
            entry["reason"] = quote_error
            rejected.append(entry)
            continue
        confirmed = (
            bool(proposal.get("confirmed"))
            or str(proposal.get("status") or "").strip().lower()
            == STATUS_CONFIRMED
            or str(proposal.get("source")
                   or proposal.get("provenance") or "").strip().lower()
            in {"human", "human_confirmed", "reviewer", "user"}
        )
        new_status = STATUS_CONFIRMED if confirmed else STATUS_PROPOSED
        chosen_usage = usage or target.usage
        if chosen_usage == USAGE_UNKNOWN:
            chosen_usage = entity_by_id[entity_id].usage
        evidence = tuple(target.evidence) + ({
            "kind": "disambiguation",
            "segment_uid": target.segment_uid,
            "entity_id": entity_id,
            "quote": quote,
            "start": target.start,
            "end": target.end,
            "status": new_status,
        },)
        updated[target_index] = dataclasses.replace(
            target,
            entity_id=entity_id,
            usage=chosen_usage,
            status=new_status,
            evidence=evidence,
        )
        decided.add(target_index)
        entry = dict(proposal)
        entry.update({
            "segment_uid": target.segment_uid,
            "start": target.start,
            "end": target.end,
            "entity_id": entity_id,
            "quote": quote,
            "status": new_status,
            "usage": chosen_usage,
        })
        accepted.append(entry)

    return DisambiguationResult(
        occurrences=updated, accepted=accepted, rejected=rejected)


# Friendly alias for callers/tests that prefer the longer verb form.
disambiguate_occurrences = apply_disambiguation
