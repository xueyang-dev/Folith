"""Cross-document proper-name/entity translation continuity.

Entities are intentionally separate from the professional glossary. Generated
observations can guide later batches, but only human decisions become binding.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any, Dict, List, Optional, Sequence

from . import entity_exceptions
from . import models
from . import terminology


ENTITY_TYPES = {
    "person", "place", "organization", "artwork", "book", "article", "film",
    "project", "named_concept", "named_object", "other_proper_noun",
}
PROVENANCE_RANK = {
    "provisional_model_suggestion": 0,
    # Both auto-observation channels are unverified machine evidence and share
    # one tier (below tm_approved/reviewed/human decisions).  Neither is more
    # authoritative than the other, so same-tier conflicts are resolved by
    # frequency instead of an arbitrary channel bias (#864).
    "generated_continuity": 1,
    "generated_observation": 1,
    "tm_approved": 2,
    "reviewed": 3,
    "human_accepted": 4,
    "human_locked": 5,
}
STATUS_BY_PROVENANCE = {
    "generated_continuity": "observed",
    "generated_observation": "observed",
    "tm_approved": "observed",
    "reviewed": "reviewed",
    "human_accepted": "human_accepted",
    "human_locked": "locked",
}
_HUMAN_ACCEPTED_RANK = PROVENANCE_RANK["human_accepted"]
_STATUS_RANK = {
    "reviewed": PROVENANCE_RANK["reviewed"],
    "human_accepted": PROVENANCE_RANK["human_accepted"],
    "locked": PROVENANCE_RANK["human_locked"],
}


def _clean(value: Any, limit: int = 600) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip())[:limit].rstrip()


def _key(value: Any) -> str:
    return _clean(value).casefold()


def _is_edge_punctuation(ch: str) -> bool:
    return ch.isspace() or unicodedata.category(ch).startswith("P")


def _strip_edge_punctuation(text: str) -> str:
    start, end = 0, len(text)
    while start < end and _is_edge_punctuation(text[start]):
        start += 1
    while end > start and _is_edge_punctuation(text[end - 1]):
        end -= 1
    return text[start:end]


_POSSESSIVE_RE = re.compile(r"'s$", re.IGNORECASE)


def _normalize_name(value: Any) -> str:
    """Normalize a name for lookups: edge punctuation and trailing possessive."""
    text = unicodedata.normalize("NFKC", _clean(value))
    text = text.replace("\u2019", "'").replace("\u2018", "'")
    text = _strip_edge_punctuation(text).strip()
    text = _POSSESSIVE_RE.sub("", text).rstrip()
    return _strip_edge_punctuation(text).strip()


def _name_key(value: Any) -> str:
    return _normalize_name(value).casefold()


def _section_id_at(profile: Any, index: Optional[int]) -> str:
    if not isinstance(profile, dict) or index is None:
        return ""
    for section in profile.get("sections") or []:
        if not isinstance(section, dict):
            continue
        try:
            start = int(section.get("start_segment"))
            end = int(section.get("end_segment"))
        except (TypeError, ValueError):
            continue
        if start <= index <= end:
            return _clean(section.get("section_id") or section.get("topic"), 80)
    return ""


def _scope_allows(record_scope: Any, section_id: Any,
                  segment_id: Any) -> bool:
    scope = _clean(record_scope, 80)
    if models.is_book_wide_scope(scope):
        return True
    lowered = scope.casefold()
    if lowered.startswith("section:"):
        wanted = scope[len("section:"):].strip()
        return bool(wanted) and section_id is not None \
            and _clean(section_id, 80) == wanted
    if lowered.startswith("segment:"):
        wanted = scope[len("segment:"):].strip()
        return (segment_id is not None and not isinstance(segment_id, bool)
                and str(segment_id).strip() == wanted)
    return False


def _entity_type(value: Any) -> str:
    value = _clean(value, 80).lower()
    return value if value in ENTITY_TYPES else "other_proper_noun"


def _rank(provenance: Any) -> int:
    return PROVENANCE_RANK.get(str(provenance or ""), 0)


def _status(provenance: str) -> str:
    return STATUS_BY_PROVENANCE.get(provenance, "observed")


def _behavior(value: Any) -> str:
    return "preserve" if str(value or "").strip().lower() == "preserve" else "translate"


def _effective_rank(record: Dict[str, Any]) -> int:
    return max(
        _rank(record.get("provenance")),
        _STATUS_RANK.get(_clean(record.get("status"), 80), 0),
    )


def _source_key(value: Any) -> str:
    """Case/punctuation-insensitive comparison key for source-equivalence."""
    text = unicodedata.normalize("NFKC", _clean(value))
    return "".join(ch for ch in text.casefold() if ch.isalnum())


def _same_as_source(source: str, target: str) -> bool:
    source_key = _source_key(source)
    return bool(source_key) and source_key == _source_key(target)


#: 作品名级实体类型：译名通常带书名号（《》），同形普通词不能共用同一形态。
_WORK_TITLE_ENTITY_TYPES = frozenset({"book", "artwork", "article", "film"})
USAGE_WORK_TITLE = terminology.USAGE_WORK_TITLE
USAGE_PLAIN = terminology.USAGE_PLAIN


def _record_targets(record: Dict[str, Any]) -> List[str]:
    values = [record.get("preferred_target"), record.get("observed_target")]
    values.extend(item.get("target")
                  for item in record.get("observations") or []
                  if isinstance(item, dict))
    return [_clean(value) for value in values if _clean(value)]


def _has_book_title_marks(value: Any) -> bool:
    text = str(value or "")
    return "《" in text or "》" in text


def record_usage(record: Dict[str, Any]) -> str:
    """指称类型：作品名（带书名号）或概念/普通用法（不带书名号）。

    不改持久化字段：由既有 ``entity_type`` 与译名是否带书名号派生，因此旧任务
    记录无需迁移即可沿用同一判断。
    """
    if _entity_type(record.get("entity_type")) in _WORK_TITLE_ENTITY_TYPES:
        return USAGE_WORK_TITLE
    if any(_has_book_title_marks(value) for value in _record_targets(record)):
        return USAGE_WORK_TITLE
    return USAGE_PLAIN


def _usage_for(entity_type: Any, target: Any) -> str:
    if _entity_type(entity_type) in _WORK_TITLE_ENTITY_TYPES:
        return USAGE_WORK_TITLE
    if _has_book_title_marks(target):
        return USAGE_WORK_TITLE
    return USAGE_PLAIN


def _title_mark_pair(record: Optional[Dict[str, Any]]) -> tuple:
    for value in _record_targets(record or {}):
        for left, right in terminology._TITLE_MARK_PAIRS.items():
            if left in value and right in value:
                return left, right
    return "《", "》"


def _wrap_title_target(target: str, record: Optional[Dict[str, Any]] = None) -> str:
    target = _clean(target)
    if not target or terminology.has_title_marks(target):
        return target
    left, right = _title_mark_pair(record)
    return f"{left}{target}{right}"


def _has_unbalanced_quotes(value: str) -> bool:
    """True when an auto-observed target carries truncated/unbalanced quotes."""
    text = str(value or "")
    for left, right in (("“", "”"), ("‘", "’"), ("「", "」"), ("『", "』"), ("《", "》")):
        if text.count(left) != text.count(right):
            return True
    return text.count('"') % 2 != 0


def _refresh_preferred(record: Dict[str, Any]) -> Dict[str, Any]:
    """Choose the preferred target from all eligible observations deterministically.

    - Human accepted/locked records are never recomputed here.
    - When behavior is not preserve, an auto-observed target equal to the source
      form (ignoring case and punctuation) is ineligible as preferred.
    - Higher provenance rank wins; within one rank, the most frequent target
      wins; ties go to the earliest segment_id, then casefolded/raw spelling.
      The key never depends on insertion order, so batch commit order cannot
      change the winner.
    """
    if _effective_rank(record) >= _HUMAN_ACCEPTED_RANK:
        return record
    source = _clean(record.get("source_form"))
    behavior = _behavior(record.get("behavior"))
    usage = record_usage(record)
    groups: Dict[str, Dict[str, Any]] = {}
    for item in record.get("observations") or []:
        if not isinstance(item, dict):
            continue
        target = _clean(item.get("target") or item.get("observed_target"))
        if not target:
            continue
        provenance = _clean(
            item.get("provenance") or record.get("provenance"), 80)
        rank = _rank(provenance)
        if rank < _HUMAN_ACCEPTED_RANK and behavior != "preserve" \
                and _same_as_source(source, target):
            continue
        group = groups.get(target.casefold())
        if group is None:
            group = groups[target.casefold()] = {
                "target": target, "by_rank": {}}
        elif (target.casefold(), target) < (
                group["target"].casefold(), group["target"]):
            group["target"] = target
        entry = group["by_rank"].setdefault(
            rank, {"count": 0, "min_segment": None, "provenances": set()})
        entry["count"] += 1
        entry["provenances"].add(provenance)
        segment = item.get("segment_id")
        if isinstance(segment, int) and not isinstance(segment, bool) and segment >= 0:
            if entry["min_segment"] is None or segment < entry["min_segment"]:
                entry["min_segment"] = segment
    candidates = []
    for group in groups.values():
        top_rank = max(group["by_rank"])
        entry = group["by_rank"][top_rank]
        candidates.append({
            "target": group["target"],
            "rank": top_rank,
            "count": entry["count"],
            "min_segment": entry["min_segment"],
            "provenances": entry["provenances"],
            "malformed_quotes": _has_unbalanced_quotes(group["target"]),
            "title_mismatch": (
                terminology.has_title_marks(group["target"])
                != (usage == USAGE_WORK_TITLE)),
        })
    if not candidates:
        record["preferred_target"] = ""
        record["observed_target"] = ""
        return record
    candidates.sort(key=lambda item: (
        -item["rank"],
        item["malformed_quotes"],
        item["title_mismatch"],
        -item["count"],
        (item["min_segment"] is None,
         item["min_segment"] if item["min_segment"] is not None else 0),
        item["target"].casefold(),
        item["target"],
    ))
    best = candidates[0]
    record["preferred_target"] = best["target"]
    record["observed_target"] = best["target"]
    current_provenance = _clean(record.get("provenance"), 80)
    if _effective_rank(record) <= best["rank"]:
        if current_provenance in best["provenances"]:
            chosen = current_provenance
        else:
            chosen = sorted(
                best["provenances"], key=lambda p: (-_rank(p), p))[0]
        record["provenance"] = chosen
        record["status"] = _status(chosen)
    return record


def _record_id(records: Sequence[Dict[str, Any]]) -> str:
    return f"entity-{len(records) + 1:04d}"


def normalize_entity_record(raw: Any, index: int = 0) -> Optional[Dict[str, Any]]:
    if not isinstance(raw, dict):
        return None
    source = _clean(raw.get("source_form") or raw.get("source"))
    target = _clean(raw.get("preferred_target") or raw.get("target")
                    or raw.get("observed_target"))
    if not source:
        return None
    provenance = _clean(raw.get("provenance"), 80) or "generated_observation"
    status = _clean(raw.get("status"), 80) or _status(provenance)
    aliases = []
    for alias in raw.get("aliases") or []:
        alias = _clean(alias)
        if alias and _key(alias) != _key(source) and alias not in aliases:
            aliases.append(alias)
    occurrences = sorted({
        int(item) for item in (raw.get("occurrences") or [])
        if isinstance(item, int) and not isinstance(item, bool) and item >= 0
    })
    observations = []
    for item in raw.get("observations") or []:
        if not isinstance(item, dict):
            continue
        observed_target = _clean(item.get("target") or item.get("observed_target"))
        if not observed_target:
            continue
        observation = {
            "target": observed_target,
            "segment_id": item.get("segment_id"),
            "provenance": _clean(item.get("provenance"), 80) or provenance,
        }
        if item_source := _clean(item.get("source"), 80):
            observation["source"] = item_source
        observations.append(observation)
    if target and not observations:
        observations = [{
            "target": target,
            "segment_id": raw.get("first_seen_segment"),
            "provenance": provenance,
        }]
    try:
        confidence = float(raw.get("confidence", 0.35) or 0.35)
    except (TypeError, ValueError):
        confidence = 0.35
    record = {
        "id": _clean(raw.get("id"), 80) or f"entity-{index + 1:04d}",
        "source_form": source,
        "preferred_target": target,
        "observed_target": _clean(raw.get("observed_target")) or target,
        "entity_type": _entity_type(raw.get("entity_type") or raw.get("kind")),
        "behavior": _behavior(raw.get("behavior")),
        "aliases": aliases,
        "first_seen_segment": raw.get("first_seen_segment"),
        "occurrences": occurrences,
        "scope": _clean(raw.get("scope"), 80) or "document",
        "provenance": provenance,
        "status": status,
        "confidence": max(0.0, min(1.0, confidence)),
        "notes": _clean(raw.get("notes") or raw.get("note"), 1000),
        "observations": observations,
        "conflicts": [dict(item) for item in raw.get("conflicts") or []
                      if isinstance(item, dict)],
        "accepted_variants": list(raw.get("accepted_variants") or []),
        "segment_exceptions": entity_exceptions.normalize(
            raw.get("segment_exceptions"), defer_legacy=True),
    }
    if lock_source := _clean(raw.get("lock_source"), 80):
        record["lock_source"] = lock_source
    return _refresh_preferred(record)


def normalize_registry(records: Any) -> List[Dict[str, Any]]:
    if not isinstance(records, list):
        return []
    output = []
    by_key = {}
    for index, raw in enumerate(records):
        record = normalize_entity_record(raw, index)
        if record is None:
            continue
        # Same source form in different referent types is not the same entity
        # (book title vs. concept/ordinary word, issue #866).
        key = (_key(record["source_form"]), record_usage(record))
        existing = by_key.get(key)
        if existing is None:
            by_key[key] = record
            output.append(record)
        else:
            existing["aliases"] = sorted(set(existing["aliases"]) | set(record["aliases"]))
            existing["occurrences"] = sorted(set(existing["occurrences"]) | set(record["occurrences"]))
            existing["observations"].extend(record["observations"])
            existing["conflicts"].extend(record["conflicts"])
            existing["segment_exceptions"] = entity_exceptions.normalize(
                existing["segment_exceptions"] + record["segment_exceptions"],
                defer_legacy=True)
            _refresh_preferred(existing)
    return output


class EntityRegistry:
    """Mutable in-memory view of the persisted entity_registry state field."""

    def __init__(self, records: Optional[Sequence[Dict[str, Any]]] = None):
        self.records = normalize_registry(list(records or []))

    def _find(self, source_form: str, *, usage: Optional[str] = None,
              target: Optional[str] = None,
              normalize: bool = True) -> Optional[Dict[str, Any]]:
        key = _name_key if normalize else _key
        wanted = key(source_form)
        wanted_raw = _clean(source_form)
        wanted_normalized = _normalize_name(source_form) if normalize else wanted_raw
        if not wanted:
            return None
        matches = [
            record for record in self.records
            if key(record.get("source_form")) == wanted or any(
                key(alias) == wanted for alias in record.get("aliases") or []
            )
        ]
        if not matches:
            return None
        wanted_usage = usage
        if wanted_usage is None and target is not None:
            wanted_usage = _usage_for(None, target)
        wanted_usage = terminology._usage_kind(wanted_usage)
        if wanted_usage is not None:
            filtered = [record for record in matches
                        if record_usage(record) == wanted_usage]
            if not filtered:
                return None
            matches = filtered
        # Prefer an exact-case / exact-source match before casefold fallback so
        # "Poetry" (title) and "poetry" (ordinary) stay distinguishable.
        matches.sort(key=lambda record: (
            0 if _clean(record.get("source_form")) == wanted_raw else 1,
            0 if normalize and _normalize_name(
                record.get("source_form")) == wanted_normalized else 1,
            -_effective_rank(record),
            0 if record_usage(record) == USAGE_WORK_TITLE else 1,
        ))
        return matches[0]

    def reviewed_indexes(self, record: Dict[str, Any], pairs) -> set[int]:
        """Occurrence rows a unify preview would have shown for *record*."""
        from .consistency import current_occurrences
        return {row["index"] for row in current_occurrences(
            record, pairs, include_exceptions=False)}

    def observe(
        self,
        source_form: str,
        observed_target: str,
        *,
        entity_type: str = "other_proper_noun",
        segment_id: Optional[int] = None,
        provenance: str = "generated_observation",
        confidence: float = 0.35,
        scope: str = "document",
        note: str = "",
        behavior: Optional[str] = None,
        usage: Optional[str] = None,
        origin: str = "",
    ) -> Dict[str, Any]:
        """Record an observation without allowing low-provenance drift."""
        source = _clean(source_form)
        target = _clean(observed_target)
        if not source or not target:
            return {}
        if _rank(provenance) < _rank("reviewed") \
                and terminology.is_function_word_expression(source):
            # A pronoun's rendering depends on its referent in each sentence.
            return {}
        wanted_usage = terminology._usage_kind(usage) or _usage_for(entity_type, target)
        # Observations keep surface forms distinct (e.g. "Violet" vs
        # "Violet’s") for variant review; normalization is for lookups.
        record = self._find(source, usage=wanted_usage, normalize=False)
        new_record = record is None
        if record is None:
            record = {
                "id": _record_id(self.records),
                "source_form": source,
                "preferred_target": "",
                "observed_target": "",
                "entity_type": _entity_type(entity_type),
                "behavior": _behavior(behavior),
                "aliases": [],
                "first_seen_segment": segment_id,
                "occurrences": [],
                "scope": _clean(scope, 80) or "document",
                "provenance": provenance,
                "status": _status(provenance),
                "confidence": max(0.0, min(1.0, float(confidence or 0.35))),
                "notes": _clean(note, 1000),
                "observations": [],
                "conflicts": [],
            }
            self.records.append(record)
        elif behavior is not None and _rank(provenance) >= _effective_rank(record):
            record["behavior"] = _behavior(behavior)
        if isinstance(segment_id, int) and not isinstance(segment_id, bool):
            record["occurrences"] = sorted(set(record.get("occurrences") or []) | {segment_id})
            if record.get("first_seen_segment") is None:
                record["first_seen_segment"] = segment_id
        observation = {
            "target": target, "segment_id": segment_id, "provenance": provenance,
        }
        if _clean(origin, 80):
            observation["source"] = _clean(origin, 80)
        if observation not in record.setdefault("observations", []):
            record["observations"].append(observation)
        current = _clean(record.get("preferred_target"))
        if current and current.casefold() != target.casefold():
            conflict = {
                "source_form": record["source_form"],
                "preferred_target": current,
                "observed_target": target,
                "segment_id": segment_id,
                "provenance": provenance,
            }
            if conflict not in record.setdefault("conflicts", []):
                record["conflicts"].append(conflict)
        incoming_rank = _rank(provenance)
        current_rank = _effective_rank(record)
        if current_rank >= _HUMAN_ACCEPTED_RANK:
            # Human accepted/locked decisions are final against observations.
            if new_record or incoming_rank > current_rank:
                record["preferred_target"] = target
                record["observed_target"] = target
                record["provenance"] = provenance
                record["status"] = _status(provenance)
                record["confidence"] = max(
                    float(record.get("confidence") or 0), float(confidence or 0))
        elif incoming_rank >= _HUMAN_ACCEPTED_RANK:
            record["preferred_target"] = target
            record["observed_target"] = target
            record["provenance"] = provenance
            record["status"] = _status(provenance)
            record["confidence"] = max(float(record.get("confidence") or 0), float(confidence or 0))
        else:
            _refresh_preferred(record)
            if _key(record.get("preferred_target")) == _key(target):
                record["confidence"] = max(
                    float(record.get("confidence") or 0), float(confidence or 0))
        # A note supplied later used to be dropped for existing records: only a
        # brand-new record stored it (#672 point 1).  A human decision replaces
        # whatever was there; a machine observation never overwrites a note a
        # human wrote.
        incoming_note = _clean(note, 1000)
        if incoming_note:
            current_note = _clean(record.get("notes") or record.get("note"))
            if not current_note or _rank(provenance) >= _rank("human_accepted"):
                record["notes"] = incoming_note
        return record

    def lock(
        self,
        source_form: str,
        target: str,
        *,
        entity_type: str = "other_proper_noun",
        scope: str = "document",
        note: str = "",
        behavior: Optional[str] = None,
        usage: Optional[str] = None,
        source: str = "",
    ) -> Dict[str, Any]:
        """Apply a human binding choice; it always outranks observations."""
        resolved = self._find(
            source_form, usage=terminology._usage_kind(usage))
        if resolved is not None:
            source_form = _clean(resolved.get("source_form")) or source_form
        inferred_usage = terminology._usage_kind(usage)
        if inferred_usage is None and not terminology.has_title_marks(target):
            same_source = [
                record for record in self.records
                if _key(record.get("source_form")) == _key(source_form)
            ]
            if len(same_source) == 1:
                inferred_usage = record_usage(same_source[0])
        record = self.observe(
            source_form, target, entity_type=entity_type,
            provenance="human_locked", confidence=1.0, scope=scope, note=note,
            behavior=behavior, usage=inferred_usage, origin=source,
        )
        if record:
            locked_target = _clean(target)
            if record_usage(record) == USAGE_WORK_TITLE:
                locked_target = _wrap_title_target(locked_target, record)
            record.update({
                "preferred_target": locked_target,
                "observed_target": locked_target,
                "provenance": "human_locked",
                "status": "locked",
                "confidence": 1.0,
                "lock_source": _clean(source, 80) or "manual",
                # A new lock supersedes the previous decision's segment exceptions;
                # the apply path records the reviewed ones again afterwards.
                "segment_exceptions": [],
            })
            if behavior is not None:
                record["behavior"] = _behavior(behavior)
        return record

    def accept(
        self,
        source_form: str,
        target: str,
        *,
        entity_type: str = "other_proper_noun",
        scope: str = "document",
        note: str = "",
        behavior: Optional[str] = None,
        usage: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Record a human-accepted choice that is strong but not immutable."""
        resolved = self._find(
            source_form, usage=terminology._usage_kind(usage))
        if resolved is not None:
            source_form = _clean(resolved.get("source_form")) or source_form
        return self.observe(
            source_form,
            target,
            entity_type=entity_type,
            provenance="human_accepted",
            confidence=0.95,
            scope=scope,
            note=note,
            behavior=behavior,
            usage=usage,
        )

    def hints_for(
        self,
        texts: Sequence[str],
        *,
        limit: int = 12,
        glossary_entries: Optional[Sequence[Dict[str, Any]]] = None,
        section_id: Optional[str] = None,
        segment_id: Optional[int] = None,
        scope: Any = None,
        document_profile: Optional[Dict[str, Any]] = None,
        section_profile: Optional[Dict[str, Any]] = None,
        segment_ids: Optional[Sequence[int]] = None,
        section: Optional[str] = None,
        segment: Optional[int] = None,
        current_scope: Any = None,
    ) -> List[Dict[str, Any]]:
        """Return bounded hints with explicit provenance and precedence.

        When a section/segment range is supplied, records whose persisted
        ``scope`` is ``section:<id>`` / ``segment:<id>`` are only returned for
        the matching range.  Without range information the historical behavior
        (all matching records) is preserved.
        """
        source_texts = [str(text or "") for text in texts or []]
        scope_arg = current_scope if current_scope is not None else scope
        section_value = section_id if section_id is not None else section
        segment_value = segment_id if segment_id is not None else segment
        raw_segment_ids = segment_ids
        if isinstance(scope_arg, dict):
            if section_value is None:
                section_value = scope_arg.get(
                    "section_id", scope_arg.get("section"))
            if segment_value is None:
                segment_value = scope_arg.get(
                    "segment_id", scope_arg.get("segment"))
            if raw_segment_ids is None:
                raw_segment_ids = scope_arg.get("segment_ids")
            if scope_arg.get("scope") is not None:
                scope_arg = scope_arg.get("scope")
            else:
                scope_arg = True
        if isinstance(scope_arg, str) and scope_arg.strip():
            scope_text = _clean(scope_arg, 80)
            lowered_scope = scope_text.casefold()
            if lowered_scope.startswith("section:"):
                if section_value is None:
                    section_value = scope_text[len("section:"):].strip()
            elif lowered_scope.startswith("segment:"):
                if segment_value is None:
                    raw_segment = scope_text[len("segment:"):].strip()
                    try:
                        segment_value = int(raw_segment)
                    except (TypeError, ValueError):
                        segment_value = raw_segment
            elif not models.is_book_wide_scope(lowered_scope) \
                    and section_value is None and segment_value is None:
                section_value = scope_text
        has_range = any(value is not None for value in (
            section_id, segment_id, scope, document_profile, section_profile,
            segment_ids, section, segment, current_scope))
        if raw_segment_ids is not None and not isinstance(
                raw_segment_ids, (list, tuple)):
            raw_segment_ids = [raw_segment_ids]
        global_segment_ids: Optional[List[Optional[int]]] = None
        if raw_segment_ids is not None:
            global_segment_ids = []
            for value in list(raw_segment_ids):
                if isinstance(value, bool):
                    global_segment_ids.append(None)
                elif isinstance(value, int):
                    global_segment_ids.append(value)
                else:
                    try:
                        global_segment_ids.append(int(value))
                    except (TypeError, ValueError):
                        global_segment_ids.append(None)
            if len(global_segment_ids) < len(source_texts):
                global_segment_ids.extend(
                    [None] * (len(source_texts) - len(global_segment_ids)))
        profile_section_id = ""
        if isinstance(section_profile, dict):
            profile_section_id = _clean(
                section_profile.get("section_id") or section_profile.get("id"), 80)
        explicit_section_id = (
            _clean(section_value, 80) if section_value is not None else "")
        if explicit_section_id.casefold().startswith("section:"):
            explicit_section_id = explicit_section_id[len("section:"):].strip()
        contexts = []
        for text_index in range(len(source_texts)):
            if global_segment_ids is not None:
                ctx_segment = global_segment_ids[text_index]
            else:
                ctx_segment = segment_value
            if ctx_segment is None and segment_value is not None \
                    and global_segment_ids is None:
                ctx_segment = segment_value
            ctx_section = explicit_section_id
            if not ctx_section and isinstance(document_profile, dict) \
                    and ctx_segment is not None:
                ctx_section = _section_id_at(document_profile, ctx_segment)
            if not ctx_section:
                ctx_section = profile_section_id
            contexts.append((ctx_section, ctx_segment))
        locked_terms = {
            _key(entry.get("source"))
            for entry in glossary_entries or []
            if isinstance(entry, dict)
            and entry.get("status") == "locked"
            and entry.get("behavior", "translate") == "translate"
        }
        selected = []
        for record in self.records:
            source = _key(record.get("source_form"))
            aliases = [str(item or "").strip()
                       for item in record.get("aliases") or [] if str(item or "").strip()]
            source_keys = ({source} | {_key(alias) for alias in aliases}) - {""}
            usage = record_usage(record)
            ambiguous_usage = any(
                record_usage(other) != usage
                and source_keys & ({_key(other.get("source_form"))}
                                   | {_key(a) for a in other.get("aliases") or []})
                for other in self.records if other is not record)
            hint_usage = (USAGE_WORK_TITLE if usage == USAGE_WORK_TITLE
                          else USAGE_PLAIN if ambiguous_usage else None)
            forms = [str(record.get("source_form") or "")] + aliases
            matched = False
            for text_index, text in enumerate(source_texts):
                if has_range:
                    ctx_section, ctx_segment = contexts[text_index]
                    if not _scope_allows(record.get("scope"),
                                         ctx_section, ctx_segment):
                        continue
                if any(
                    terminology.term_matches(form, text, usage=hint_usage)
                    for form in forms if form.strip()
                ):
                    matched = True
                    break
            if not source or not matched or record.get("status") == "rejected":
                continue
            if record.get("status") != "locked" \
                    and terminology.is_function_word_expression(source):
                continue
            if source in locked_terms and record.get("status") != "locked":
                # A project term is authoritative over a generated entity hint.
                continue
            target = _clean(record.get("preferred_target") or record.get("observed_target"))
            if not target:
                continue
            selected.append({
                "id": record.get("id"),
                "source_form": record.get("source_form"),
                "aliases": aliases,
                "preferred_target": target,
                "entity_type": record.get("entity_type"),
                # The record stores ``notes`` (plural, see normalize_entity_record
                # and observe); the legacy singular key is still honoured for
                # records written before that rename.  Reading only ``note`` made
                # every identity note invisible to the prompt (#672 point 1).
                "note": _clean(record.get("notes") or record.get("note"), 240),
                "scope": record.get("scope") or "document",
                "provenance": record.get("provenance"),
                "status": record.get("status"),
                "precedence": (
                    "human_locked_entity" if record.get("status") == "locked"
                    else "entity_continuity_hint"
                ),
                "confidence": record.get("confidence"),
                "conflicts": list(record.get("conflicts") or [])[-3:],
            })
        selected.sort(key=lambda item: (
            -_rank(item.get("provenance")),
            str(item.get("source_form") or "").casefold(),
        ))
        return selected[: max(0, int(limit or 0))]

    def consistency_findings(self, pairs=None, concept_decisions=None,
                             known_forms=(), *, document_profile=None,
                             sections=None, known_source_forms=()) -> List[Dict[str, Any]]:
        if pairs is not None:
            from .consistency import findings
            return findings(self.records, pairs, concept_decisions,
                            known_forms=known_forms, known_source_forms=known_source_forms,
                            document_profile=document_profile, sections=sections)
        """Report repeated entity forms as actionable, never as silent data."""
        findings = []
        for record in self.records:
            targets = {
                _clean(item.get("target")).casefold()
                for item in record.get("observations") or []
                if _clean(item.get("target"))
            }
            if len(targets) < 2 or record.get("status") == "rejected":
                continue
            findings.append({
                "type": "entity_conflict",
                "severity": "actionable",
                "category": "terminology_consistency",
                "source": record.get("source_form"),
                "reason": f"实体「{record.get('source_form')}」出现多个译法",
                "preferred_target": record.get("preferred_target"),
                "observed_targets": sorted(targets),
                "segment_index": record.get("first_seen_segment"),
                "segment_id": record.get("first_seen_segment"),
                "detector": "Entity Registry QA",
            })
        return findings

    def candidate_variant_clusters(self, decisions: Any = None) -> List[Dict[str, Any]]:
        """Issue #95：跨记录的变体候选簇（suggestion-only，只读）。

        证据留原地：成员携带原始 surface form、record id 与 occurrences。
        同一记录内部（source + alias）的形式差异不会成簇。零模型调用。
        """
        from . import terminology_variants
        return terminology_variants.build_candidate_clusters(
            terminology_variants.registry_members(self), decisions)

    def merge_variants(self, forms: Sequence[str], *, note: str = "") -> Dict[str, Any]:
        """人工断言多个 surface form 是同一概念：融合记录并返回可持久化的决策。

        目标记录取 provenance 更高的一条；其余记录的 aliases / occurrences /
        observations / conflicts 全部并入目标记录（证据不丢），记录本身移除。
        返回 ``{"merge": [casefold_keys...], "note": ...}`` 供调用方写入
        ``state["terminology_variant_decisions"]``。
        """
        from . import terminology_variants
        wanted = [str(form or "").strip() for form in forms or []]
        wanted = [form for form in wanted if form]
        if len(wanted) < 2:
            return {}
        resolved = []
        for form in wanted:
            record = self._find(form, normalize=False)
            if record is None:
                record = self.observe(form, form, provenance="human_accepted",
                                      note=note)
            if record not in resolved:
                resolved.append(record)
        if len(resolved) < 2:
            return {}
        resolved.sort(key=lambda r: (-_rank(r.get("provenance")),
                                     -len(r.get("occurrences") or [])))
        target, absorbed = resolved[0], resolved[1:]
        for other in absorbed:
            other_forms = {str(other.get("source_form") or "")}
            other_forms |= {str(a) for a in other.get("aliases") or []}
            other_forms.discard("")
            target["aliases"] = sorted(
                (set(target.get("aliases") or []) | other_forms)
                - {str(target.get("source_form") or "")})
            target["occurrences"] = sorted(
                set(target.get("occurrences") or []) | set(other.get("occurrences") or []))
            for observation in other.get("observations") or []:
                if observation not in target.setdefault("observations", []):
                    target["observations"].append(observation)
            target.setdefault("conflicts", []).extend(other.get("conflicts") or [])
            other_first = other.get("first_seen_segment")
            if isinstance(other_first, int) and (
                    target.get("first_seen_segment") is None
                    or other_first < target["first_seen_segment"]):
                target["first_seen_segment"] = other_first
            if note:
                target["notes"] = _clean(
                    f"{target.get('notes')} | merge: {note}", 1000)
        self.records = [r for r in self.records if r not in absorbed]
        return {
            "merge": sorted({terminology_variants.casefold_key(form)
                             for form in wanted}),
            "note": _clean(note, 240),
        }

    def split_variants(self, form_a: str, form_b: str, *, note: str = "") -> Dict[str, Any]:
        """人工断言两个 surface form 是不同概念：返回可持久化的拆分决策。

        若二者当前属于同一条记录（例如此前误合并），移除 alias 关联并为
        被拆出的形式建立独立记录。既有 observations 无法按出现形式回溯归属，
        保留在原记录上（限制记录于 docs/issue-95-terminology-variants.md）。
        """
        from . import terminology_variants
        a, b = str(form_a or "").strip(), str(form_b or "").strip()
        if not a or not b or terminology_variants.casefold_key(a) == \
                terminology_variants.casefold_key(b):
            return {}
        record_a = self._find(a, normalize=False)
        record_b = self._find(b, normalize=False)
        if record_a is not None and record_a is record_b:
            host, split_form = record_a, (a if _key(a) != _key(record_a["source_form"]) else b)
            host["aliases"] = [alias for alias in host.get("aliases") or []
                               if _key(alias) != _key(split_form)]
            self.records.append({
                "id": _record_id(self.records),
                "source_form": split_form,
                "preferred_target": "",
                "observed_target": "",
                "entity_type": host.get("entity_type") or "other_proper_noun",
                "aliases": [],
                "first_seen_segment": None,
                "occurrences": [],
                "scope": host.get("scope") or "document",
                "provenance": "human_accepted",
                "status": _status("human_accepted"),
                "confidence": 0.95,
                "notes": _clean(f"split from {host.get('source_form')}: {note}", 1000),
                "observations": [],
                "conflicts": [],
            })
        return {
            "split": sorted([terminology_variants.casefold_key(a),
                             terminology_variants.casefold_key(b)]),
            "note": _clean(note, 240),
        }

    def to_list(self) -> List[Dict[str, Any]]:
        return [dict(record) for record in self.records]


def entity_type_from_kind(kind: Any) -> str:
    value = _clean(kind, 80).lower()
    if value == "name":
        return "other_proper_noun"
    return _entity_type(value)
