"""Read-only ripple preview for the Living Book Bible (#944 §4).

Pure, deterministic, in-memory logic: no UI, persistence, candidate creation,
task writes or model calls.  :func:`preview_ripple` compares the address
decision of ``old_rules`` and ``new_rules`` for each confirmed occurrence,
checks the current translation, and partitions the result into ``applicable``,
``protected``, ``exception``, ``changed``, ``needs_review`` and ``already_ok``.

Only safe, uniquely aligned and non-overlapping target spans are replaced.
Longer known forms are protected with :mod:`folith.consistency`'s replacement
engine (never a plain first-string replacement), and per-segment edits are
merged and applied from right to left into a ``before`` / ``after`` diff.
Anything whose target changed, is ambiguous, needs review or would require
rewriting syntax is left for a human (``needs_review`` / ``changed``).
"""
from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any, Iterable, Mapping, Optional, Sequence

from . import book_bible_rules as _rules
from . import consistency

__all__ = [
    "CATEGORIES",
    "CATEGORY_ALREADY_OK",
    "CATEGORY_APPLICABLE",
    "CATEGORY_CHANGED",
    "CATEGORY_EXCEPTION",
    "CATEGORY_NEEDS_REVIEW",
    "CATEGORY_PROTECTED",
    "RippleDiff",
    "RippleEdit",
    "RippleItem",
    "RipplePreview",
    "preview_ripple",
]

CATEGORY_APPLICABLE = "applicable"
CATEGORY_PROTECTED = "protected"
CATEGORY_EXCEPTION = "exception"
CATEGORY_CHANGED = "changed"
CATEGORY_NEEDS_REVIEW = "needs_review"
CATEGORY_ALREADY_OK = "already_ok"
CATEGORIES = (
    CATEGORY_APPLICABLE, CATEGORY_PROTECTED, CATEGORY_EXCEPTION,
    CATEGORY_CHANGED, CATEGORY_NEEDS_REVIEW, CATEGORY_ALREADY_OK,
)

_PROTECTION_LABELS = {
    "human_edited": "人工编辑",
    "human_accepted": "人工确认",
    "human_confirmed": "人工确认",
    "locked": "锁定",
    "readonly": "只读",
    "excluded": "排除",
    "reviewed": "已审校",
    "protected": "受保护",
}

_PROTECTION_ORDER = (
    "excluded", "readonly", "locked", "human_accepted", "human_confirmed",
    "human_edited", "reviewed", "protected",
)

@dataclass(frozen=True)
class RippleItem:
    """One occurrence classified in the ripple preview."""

    category: str
    segment_uid: str
    start: int
    end: int
    surface: str = ""
    old_decision: Optional[str] = None
    new_decision: Optional[str] = None
    reason: str = ""
    detail: str = ""
    old_status: str = ""
    new_status: str = ""
    old_rule_id: Optional[str] = None
    new_rule_id: Optional[str] = None
    old_scope_level: Optional[str] = None
    new_scope_level: Optional[str] = None
    speaker: Optional[str] = None
    addressee: Optional[str] = None
    usage: Optional[str] = None
    protection: tuple[str, ...] = ()
    target_span: Optional[tuple[int, int]] = None
    old_target_text: str = ""
    new_target_text: str = ""
    occurrence_index: Optional[int] = None

    @property
    def span(self) -> tuple[int, int]:
        return (self.start, self.end)

    @property
    def source_span(self) -> tuple[int, int]:
        return (self.start, self.end)

    @property
    def uid(self) -> str:
        return self.segment_uid

    @property
    def quote(self) -> str:
        return self.surface

    @property
    def old_rendering(self) -> Optional[str]:
        return self.old_decision

    @property
    def new_rendering(self) -> Optional[str]:
        return self.new_decision

    @property
    def old(self) -> Optional[str]:
        return self.old_decision

    @property
    def new(self) -> Optional[str]:
        return self.new_decision

    def to_dict(self) -> dict[str, Any]:
        return {
            "category": self.category,
            "segment_uid": self.segment_uid,
            "start": self.start,
            "end": self.end,
            "surface": self.surface,
            "old_decision": self.old_decision,
            "new_decision": self.new_decision,
            "reason": self.reason,
            "detail": self.detail,
            "old_status": self.old_status,
            "new_status": self.new_status,
            "old_rule_id": self.old_rule_id,
            "new_rule_id": self.new_rule_id,
            "old_scope_level": self.old_scope_level,
            "new_scope_level": self.new_scope_level,
            "speaker": self.speaker,
            "addressee": self.addressee,
            "usage": self.usage,
            "protection": list(self.protection),
            "target_span": list(self.target_span) if self.target_span else None,
            "old_target_text": self.old_target_text,
            "new_target_text": self.new_target_text,
        }


@dataclass(frozen=True)
class RippleEdit:
    """One safe target replacement (span in the original segment target)."""

    segment_uid: str
    target_start: int
    target_end: int
    old_text: str
    new_text: str
    source_start: int = 0
    source_end: int = 0
    occurrence_index: Optional[int] = None

    @property
    def start(self) -> int:
        return self.target_start

    @property
    def end(self) -> int:
        return self.target_end

    @property
    def span(self) -> tuple[int, int]:
        return (self.target_start, self.target_end)

    @property
    def before(self) -> str:
        return self.old_text

    @property
    def after(self) -> str:
        return self.new_text

    @property
    def source_span(self) -> tuple[int, int]:
        return (self.source_start, self.source_end)

    def to_dict(self) -> dict[str, Any]:
        return {
            "segment_uid": self.segment_uid,
            "target_start": self.target_start,
            "target_end": self.target_end,
            "old_text": self.old_text,
            "new_text": self.new_text,
            "source_start": self.source_start,
            "source_end": self.source_end,
        }


@dataclass(frozen=True)
class RippleDiff:
    """Merged per-segment target diff; edits are oriented right-to-left."""

    segment_uid: str
    before: str
    after: str
    edits: list[RippleEdit] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return self.before != self.after

    @property
    def replacements(self) -> list[RippleEdit]:
        return list(self.edits)

    @property
    def edits_left_to_right(self) -> list[RippleEdit]:
        return sorted(self.edits, key=lambda item: item.target_start)

    def to_dict(self) -> dict[str, Any]:
        return {
            "segment_uid": self.segment_uid,
            "before": self.before,
            "after": self.after,
            "changed": self.changed,
            "edits": [item.to_dict() for item in self.edits],
        }


@dataclass(frozen=True)
class RipplePreview:
    """Categorized preview result; supports both attribute and key access."""

    applicable: list[RippleItem] = field(default_factory=list)
    protected: list[RippleItem] = field(default_factory=list)
    exception: list[RippleItem] = field(default_factory=list)
    changed: list[RippleItem] = field(default_factory=list)
    needs_review: list[RippleItem] = field(default_factory=list)
    already_ok: list[RippleItem] = field(default_factory=list)
    diffs: list[RippleDiff] = field(default_factory=list)

    @property
    def edits(self) -> list[RippleEdit]:
        return [edit for diff in self.diffs for edit in diff.edits]

    @property
    def segments(self) -> dict[str, RippleDiff]:
        return {diff.segment_uid: diff for diff in self.diffs}

    def __getitem__(self, key: str) -> Any:
        if key in CATEGORIES:
            return getattr(self, key)
        if key in {"diffs", "diff"}:
            return self.diffs
        if key in {"edits", "replacements"}:
            return self.edits
        if key == "segments":
            return self.segments
        raise KeyError(key)

    def get(self, key: str, default: Any = None) -> Any:
        try:
            return self[key]
        except KeyError:
            return default

    def keys(self) -> tuple[str, ...]:
        return (*CATEGORIES, "diffs", "edits", "segments")

    def items(self):
        return [(key, self[key]) for key in self.keys()]

    def values(self):
        return [self[key] for key in self.keys()]

    def __contains__(self, key: object) -> bool:
        return key in self.keys()

    def to_dict(self) -> dict[str, Any]:
        return {
            **{name: [item.to_dict() for item in getattr(self, name)]
               for name in CATEGORIES},
            "diffs": [diff.to_dict() for diff in self.diffs],
        }


# ---------------- input normalization -------------------------------------
def _first(mapping: Optional[Mapping[str, Any]], *keys: str) -> Any:
    if not isinstance(mapping, Mapping):
        return None
    for key in keys:
        if key in mapping and mapping[key] is not None:
            return mapping[key]
    return None


def _clean(value: Any) -> str:
    return str(value or "").strip()


def _source_text(raw: Any) -> str:
    if isinstance(raw, str):
        return raw
    if isinstance(raw, Mapping):
        return str(_first(raw, "source", "text", "para", "source_text") or "")
    if isinstance(raw, (tuple, list)) and len(raw) >= 2:
        return str(raw[1] or "")
    return str(raw or "")


@dataclass
class _Segment:
    uid: str
    source: str
    order: int
    mapping: Optional[Mapping[str, Any]] = None


def _iter_segments(segments: Any) -> list[_Segment]:
    records: list[_Segment] = []
    if isinstance(segments, Mapping):
        pairs = segments.get("pairs")
        paras = segments.get("paras")
        if isinstance(pairs, Sequence) and not isinstance(pairs, (str, bytes)):
            for index, pair in enumerate(pairs or ()):
                pair_map = pair if isinstance(pair, Mapping) else {}
                uid = str(_first(pair_map, "segment_uid", "uid", "segment_id")
                          or index)
                source = str(_first(pair_map, "source", "text") or "")
                if not source and isinstance(paras, Sequence) \
                        and not isinstance(paras, (str, bytes)) \
                        and index < len(paras):
                    source = str(paras[index] or "")
                records.append(_Segment(uid, source, len(records), pair_map))
            return records
        for uid, raw in segments.items():
            mapping = raw if isinstance(raw, Mapping) else None
            records.append(_Segment(str(uid), _source_text(raw), len(records),
                                    mapping))
        return records
    if isinstance(segments, (str, bytes)):
        return [_Segment("0", str(segments), 0, None)]
    for index, raw in enumerate(segments or ()):
        if isinstance(raw, Mapping):
            uid = str(_first(raw, "segment_uid", "uid", "segment_id") or index)
            records.append(_Segment(uid, _source_text(raw), len(records), raw))
        elif isinstance(raw, (tuple, list)) and len(raw) >= 2:
            records.append(_Segment(str(raw[0]), str(raw[1] or ""),
                                    len(records), None))
        else:
            records.append(_Segment(str(index), str(raw or ""), len(records),
                                    None))
    return records


@dataclass
class _Translation:
    uid: str
    target: str
    mapping: Optional[Mapping[str, Any]] = None


def _translation_mapping(raw: Mapping[str, Any], key: str) -> tuple[str, Mapping]:
    uid = str(_first(raw, "segment_uid", "uid", "segment_id") or key)
    return uid, raw


def _iter_translations(translations: Any,
                       seg_uids: Sequence[str]) -> dict[str, _Translation]:
    output: dict[str, _Translation] = {}
    if translations is None:
        return output
    if isinstance(translations, Mapping):
        # A mapping of uid -> target string / target record.
        for uid, raw in translations.items():
            if isinstance(raw, Mapping):
                real_uid, mapping = _translation_mapping(raw, str(uid))
                target = str(_first(mapping, "target", "text", "translation",
                                    "target_text") or "")
                output[real_uid] = _Translation(real_uid, target, mapping)
            else:
                text = str(raw or "")
                output[str(uid)] = _Translation(str(uid), text, None)
        return output
    if isinstance(translations, (str, bytes)):
        if len(seg_uids) == 1:
            output[seg_uids[0]] = _Translation(seg_uids[0], str(translations), None)
        return output
    for index, raw in enumerate(translations or ()):
        fallback_uid = seg_uids[index] if index < len(seg_uids) else str(index)
        if isinstance(raw, Mapping):
            uid, mapping = _translation_mapping(raw, fallback_uid)
            target = str(_first(mapping, "target", "text", "translation",
                                "target_text") or "")
            output[uid] = _Translation(uid, target, mapping)
        elif isinstance(raw, (tuple, list)) and len(raw) >= 2:
            second = raw[1]
            if isinstance(second, Mapping):
                mapping = second
                uid = str(raw[0] if raw[0] is not None else fallback_uid)
                target = str(_first(mapping, "target", "text", "translation",
                                    "target_text") or "")
            else:
                uid = str(raw[0] if raw[0] is not None else fallback_uid)
                mapping = None
                target = str(second or "")
            output[uid] = _Translation(uid, target, mapping)
        else:
            output[fallback_uid] = _Translation(fallback_uid, str(raw or ""), None)
    return output


def _lookup(mapping: Optional[Mapping[str, Any]], obj: Any,
            keys: Sequence[str], *,
            skip_values: frozenset[str] = frozenset()) -> Any:
    def usable(value: Any) -> bool:
        if value is None:
            return False
        if isinstance(value, str) and (not value.strip()
                                       or value.strip().casefold() in skip_values):
            return False
        if isinstance(value, (list, tuple, dict)) and not value:
            return False
        return True

    if isinstance(mapping, Mapping):
        for key in keys:
            value = mapping.get(key)
            if usable(value):
                return value
        for container in ("metadata", "context", "meta", "extra"):
            nested = mapping.get(container)
            if isinstance(nested, Mapping):
                for key in keys:
                    value = nested.get(key)
                    if usable(value):
                        return value
    for key in keys:
        if hasattr(obj, key):
            value = getattr(obj, key)
            if usable(value):
                return value
    evidence = None
    if isinstance(mapping, Mapping):
        evidence = mapping.get("evidence")
    if evidence is None and obj is not None:
        evidence = getattr(obj, "evidence", None)
    for item in evidence or ():
        if isinstance(item, Mapping):
            for key in keys:
                value = item.get(key)
                if usable(value):
                    return value
    return None


def _protection_marks(*mappings: Optional[Mapping[str, Any]]) -> tuple[str, ...]:
    found: set[str] = set()

    def add(value: Any) -> None:
        if value is None or value is False:
            return
        if isinstance(value, str):
            text = value.strip().casefold().replace("-", "_").replace(" ", "_")
            aliases = {
                "human_edit": "human_edited", "humanedited": "human_edited",
                "humanaccepted": "human_accepted",
                "read_only": "readonly", "read_only_segment": "readonly",
                "exclude": "excluded", "excluded_segment": "excluded",
                "lock": "locked", "locked_segment": "locked",
                "confirmed": "human_confirmed", "human": "human_confirmed",
            }
            text = aliases.get(text, text)
            if text:
                found.add(text)
            return
        if isinstance(value, bool):
            if value:
                found.add("protected")
            return
        if isinstance(value, (list, tuple, set, frozenset)):
            for item in value:
                add(item)

    for mapping in mappings:
        if not isinstance(mapping, Mapping):
            continue
        for key in ("protected", "protection", "protection_marks",
                    "protected_marks", "protected_by"):
            if key in mapping:
                add(mapping.get(key))
        if mapping.get("human_edited") or mapping.get("human_edit") \
                or mapping.get("edited_by_human") \
                or str(mapping.get("target_provenance") or "") in {
                    "human_edit", "human_edited"}:
            found.add("human_edited")
        if mapping.get("human_accepted") or mapping.get("accepted_by_human") \
                or mapping.get("accepted_target") or mapping.get("human_confirmed") \
                or mapping.get("confirmed_by_human"):
            found.add("human_accepted")
        if mapping.get("locked") or mapping.get("is_locked") \
                or mapping.get("segment_locked") \
                or str(mapping.get("status") or "").casefold() == "locked":
            found.add("locked")
        if mapping.get("readonly") or mapping.get("read_only") \
                or mapping.get("is_readonly"):
            found.add("readonly")
        if mapping.get("excluded") or mapping.get("is_excluded") \
                or mapping.get("exclude"):
            found.add("excluded")
        if mapping.get("reviewed") or str(mapping.get("review_status") or "") \
                == "reviewed":
            found.add("reviewed")
    ordered = [name for name in _PROTECTION_ORDER if name in found]
    ordered.extend(sorted(found - set(ordered)))
    return tuple(ordered)


def _known_forms(*mappings: Optional[Mapping[str, Any]]) -> list[str]:
    values: list[str] = []
    seen: set[str] = set()

    def add(raw: Any) -> None:
        if isinstance(raw, str):
            text = _clean(raw)
            if text and text.casefold() not in seen:
                seen.add(text.casefold())
                values.append(text)
            return
        if isinstance(raw, Mapping):
            return
        if isinstance(raw, Iterable):
            for item in raw:
                add(item)

    for mapping in mappings:
        if not isinstance(mapping, Mapping):
            continue
        for key in ("known_forms", "protected_forms", "longer_forms",
                    "long_forms", "glossary_forms", "protected_long_forms"):
            if key in mapping:
                add(mapping.get(key))
    return values


def _rule_forms(rules: Any) -> list[str]:
    rule_set = _rules._coerce_rule_set(rules)
    values: list[str] = []
    seen: set[str] = set()

    def add(raw: Any) -> None:
        text = _clean(raw)
        if text and text.casefold() not in seen:
            seen.add(text.casefold())
            values.append(text)

    for rule in rule_set.rules:
        add(rule.rendering)
        for exception in rule.exceptions:
            add(exception.rendering)
    for constraint in rule_set.hard_constraints:
        add(constraint.rendering)
        for value in constraint.forbidden:
            add(value)
        for exception in constraint.exceptions:
            add(exception.rendering)
    return values


# ---------------- safe target alignment -----------------------------------
def _safe_spans(text: str, variant: str, replacement: str,
                protected_forms: Iterable[str]) -> list[tuple[int, int]]:
    if not text or not variant:
        return []
    protected = [form for form in protected_forms
                 if form and form.casefold() != variant.casefold()]
    if replacement and replacement.casefold() != variant.casefold() \
            and all(form.casefold() != replacement.casefold()
                    for form in protected):
        protected.append(replacement)
    _, spans = consistency._safe_replace_with_spans(
        text, [variant], replacement, protected)
    return [(int(start), int(end)) for start, end, _matched in spans]


def _boundary_safe(text: str, start: int, end: int, old: str) -> bool:
    if not old or start < 0 or end > len(text) or start >= end:
        return False
    if old[0].isascii() and old[0].isalnum():
        if start > 0 and text[start - 1].isascii() and text[start - 1].isalnum():
            return False
    if old[-1].isascii() and old[-1].isalnum():
        if end < len(text) and text[end].isascii() and text[end].isalnum():
            return False
    return True


def _protected_cover(text: str, start: int, end: int,
                     protected_forms: Iterable[str]) -> Optional[str]:
    for form in protected_forms:
        if not form or form.casefold() == text[start:end].casefold():
            continue
        for match in re.finditer(re.escape(form), text, re.IGNORECASE):
            if match.start() <= start and match.end() >= end \
                    and (match.end() - match.start()) > (end - start):
                return form
    return None


def _position(occ_map: Optional[Mapping[str, Any]], occ_obj: Any,
              segment: Optional[_Segment], translation: Optional[_Translation],
              ordinal: int) -> Any:
    raw = _lookup(occ_map, occ_obj, ("position", "segment_pos", "pos", "at"))
    try:
        base = _rules.SegmentPos.coerce(raw) if raw is not None else None
    except Exception:  # noqa: BLE001 - malformed position becomes missing
        base = None

    def value(keys: Sequence[str]) -> Any:
        return _lookup(occ_map, occ_obj, keys)

    direct_chapter = _lookup(
        occ_map, occ_obj, ("chapter", "chapter_index", "chapter_id"))
    if direct_chapter is None:
        direct_chapter = _first(segment.mapping if segment else None,
                                "chapter", "chapter_index", "chapter_id")
    if direct_chapter is None:
        direct_chapter = _first(translation.mapping if translation else None,
                                "chapter", "chapter_index", "chapter_id")
    direct_paragraph = _lookup(
        occ_map, occ_obj,
        ("paragraph", "paragraph_index", "segment", "segment_index"))
    if direct_paragraph is None:
        direct_paragraph = _first(segment.mapping if segment else None,
                                  "paragraph", "paragraph_index", "segment",
                                  "segment_index")
    if direct_paragraph is None:
        direct_paragraph = _first(translation.mapping if translation else None,
                                  "paragraph", "paragraph_index", "segment",
                                  "segment_index")
    explicit_occurrence = value(("occurrence", "occurrence_index", "occurrence_pos"))
    if explicit_occurrence is None:
        explicit_occurrence = _first(segment.mapping if segment else None,
                                     "occurrence", "occurrence_index")
    if explicit_occurrence is None:
        explicit_occurrence = ordinal
    offset = value(("offset", "char_offset"))
    if offset is None and segment and segment.mapping:
        offset = _first(segment.mapping, "offset", "char_offset")
    if offset is None and translation and translation.mapping:
        offset = _first(translation.mapping, "offset", "char_offset")
    return _rules.SegmentPos(
        chapter=(base.chapter if base and base.chapter is not None
                 else direct_chapter),
        paragraph=(base.paragraph if base and base.paragraph is not None
                   else (direct_paragraph if direct_paragraph is not None
                         else (segment.order if segment is not None else None))),
        occurrence=(base.occurrence if base and base.occurrence is not None
                    else explicit_occurrence),
        offset=(base.offset if base and base.offset is not None else offset),
    )


def _occurrence_status(occ_map: Optional[Mapping[str, Any]], occ_obj: Any) -> Optional[str]:
    raw = _lookup(occ_map, occ_obj, ("confirmed",), skip_values=frozenset())
    if raw is not None:
        return "confirmed" if bool(raw) else "proposed"
    status = _lookup(occ_map, occ_obj, ("status", "occurrence_status",
                                        "decision_status"))
    if isinstance(occ_map, Mapping) and "status" in occ_map \
            and str(occ_map.get("status") or "").casefold() in {
                "confirmed", "proposed", "needs_review"}:
        return str(occ_map.get("status")).strip().lower()
    if isinstance(status, str) and status.strip().casefold() in {
            "confirmed", "proposed", "needs_review"}:
        return status.strip().casefold()
    return None


def _occurrence_input(occurrence: Any) -> tuple[Optional[Mapping[str, Any]], Any, Mapping[str, Any]]:
    if isinstance(occurrence, Mapping):
        return occurrence, None, occurrence
    return None, occurrence, {}


def _occurrence_span(occ_map: Optional[Mapping[str, Any]], occ_obj: Any) -> tuple[int, int]:
    if isinstance(occ_map, Mapping):
        span = occ_map.get("span") or occ_map.get("source_span")
        if isinstance(span, (tuple, list)) and len(span) >= 2:
            return int(span[0]), int(span[1])
        start = _first(occ_map, "start", "source_start", "source_begin")
        end = _first(occ_map, "end", "source_end", "source_begin_end")
        if start is not None and end is not None:
            return int(start), int(end)
    if occ_obj is not None:
        if hasattr(occ_obj, "start") and hasattr(occ_obj, "end"):
            return int(occ_obj.start), int(occ_obj.end)
        if hasattr(occ_obj, "span"):
            span = occ_obj.span
            if isinstance(span, (tuple, list)) and len(span) >= 2:
                return int(span[0]), int(span[1])
    return 0, 0


def _occurrence_uid(occ_map: Optional[Mapping[str, Any]], occ_obj: Any,
                    segments: Sequence[_Segment]) -> str:
    uid = _lookup(occ_map, occ_obj, ("segment_uid", "uid", "segment_id"))
    if uid is not None:
        return str(uid)
    if len(segments) == 1:
        return segments[0].uid
    return ""


def _occurrence_addressee(occ_map: Optional[Mapping[str, Any]], occ_obj: Any) -> str:
    raw = _lookup(occ_map, occ_obj, (
        "addressee", "addressee_name", "object", "person", "target_person",
        "entity_id", "resolved_entity_id"))
    if raw is not None:
        return _clean(raw)
    for key in ("entity_id", "resolved_entity_id"):
        if occ_obj is not None and getattr(occ_obj, key, None):
            return _clean(getattr(occ_obj, key))
    candidates = None
    if isinstance(occ_map, Mapping):
        candidates = occ_map.get("candidate_ids")
    if candidates is None and occ_obj is not None:
        candidates = getattr(occ_obj, "candidate_ids", None)
    if candidates:
        values = list(candidates)
        if len(values) == 1:
            return _clean(values[0])
    return ""


def _occurrence_surface(occ_map: Optional[Mapping[str, Any]], occ_obj: Any,
                        source: str, start: int, end: int) -> str:
    raw = _lookup(occ_map, occ_obj, ("surface", "quote", "word"))
    if raw is not None:
        return str(raw)
    if 0 <= start <= end <= len(source):
        return source[start:end]
    return ""


def _decision_fields(resolution: Any) -> dict[str, Any]:
    return {
        "rendering": resolution.rendering if resolution.status == "resolved" else None,
        "status": resolution.status,
        "rule_id": resolution.rule_id,
        "scope_level": resolution.scope_level,
        "reason": resolution.reason,
        "message": resolution.message,
        "exception": resolution.exception,
    }


@dataclass
class _Draft:
    item: RippleItem
    category: Optional[str] = None
    reason: str = ""
    detail: str = ""
    protection: tuple[str, ...] = ()
    target_span: Optional[tuple[int, int]] = None
    explicit_target_span: Optional[tuple[int, int]] = None
    old_target_text: str = ""
    new_target_text: str = ""
    align_key: Optional[tuple[str, str]] = None
    segment_order: int = 0
    input_index: int = 0
    source_start: int = 0
    source_end: int = 0
    status: Optional[str] = None
    old_resolution: Any = None
    new_resolution: Any = None
    known_forms: tuple[str, ...] = ()
    exception_meta: str = ""

    def finish(self, category: str, reason: str, detail: str = "",
               target_span: Optional[tuple[int, int]] = None,
               old_target_text: str = "", new_target_text: str = "") -> None:
        self.category = category
        self.reason = reason
        self.detail = detail
        if target_span is not None:
            self.target_span = target_span
        if old_target_text:
            self.old_target_text = old_target_text
        if new_target_text:
            self.new_target_text = new_target_text

    def to_item(self) -> RippleItem:
        item = self.item
        return RippleItem(
            category=self.category or item.category,
            segment_uid=item.segment_uid,
            start=item.start,
            end=item.end,
            surface=item.surface,
            old_decision=item.old_decision,
            new_decision=item.new_decision,
            reason=self.reason or item.reason,
            detail=self.detail or item.detail,
            old_status=item.old_status,
            new_status=item.new_status,
            old_rule_id=item.old_rule_id,
            new_rule_id=item.new_rule_id,
            old_scope_level=item.old_scope_level,
            new_scope_level=item.new_scope_level,
            speaker=item.speaker,
            addressee=item.addressee,
            usage=item.usage,
            protection=self.protection or item.protection,
            target_span=self.target_span,
            old_target_text=self.old_target_text,
            new_target_text=self.new_target_text,
            occurrence_index=item.occurrence_index,
        )


def _explicit_exception(*mappings: Optional[Mapping[str, Any]]) -> str:
    for mapping in mappings:
        if not isinstance(mapping, Mapping):
            continue
        for key in ("exception", "name_exception", "rule_exception", "exempt"):
            raw = mapping.get(key)
            if not raw:
                continue
            if isinstance(raw, Mapping):
                return _clean(_first(raw, "reason", "note")) or "name_exception"
            if isinstance(raw, str):
                return raw.strip()
            return "name_exception"
    return ""


def preview_ripple(
    segments: Any,
    old_rules: Any,
    new_rules: Any,
    occurrences: Any,
    translations: Any,
) -> RipplePreview:
    """Preview the read-only ripple of changing address rules.

    See the module docstring for the required inputs and result categories.
    All inputs are treated as immutable; the returned preview contains only
    new in-memory objects and writes nothing.
    """
    segment_list = _iter_segments(segments)
    segments_by_uid = {item.uid: item for item in segment_list}
    translations_map = _iter_translations(
        translations, [item.uid for item in segment_list])

    old_rule_set = _rules._coerce_rule_set(old_rules)
    new_rule_set = _rules._coerce_rule_set(new_rules)
    shared_protected = _rule_forms(old_rule_set)
    for form in _rule_forms(new_rule_set):
        if form.casefold() not in {value.casefold() for value in shared_protected}:
            shared_protected.append(form)

    raw_occurrences = list(occurrences or ()) \
        if not isinstance(occurrences, (Mapping, str, bytes)) else [occurrences]
    contexts: list[_Draft] = []
    occurrences_by_segment: dict[str, list[_Draft]] = {}
    for input_index, raw in enumerate(raw_occurrences):
        occ_map, occ_obj, _ = _occurrence_input(raw)
        occurrence_uid = _occurrence_uid(occ_map, occ_obj, segment_list)
        segment = segments_by_uid.get(occurrence_uid)
        translation = translations_map.get(occurrence_uid)
        start, end = _occurrence_span(occ_map, occ_obj)
        source = segment.source if segment is not None else ""
        surface = _occurrence_surface(occ_map, occ_obj, source, start, end)
        ordinal = sum(1 for existing in occurrences_by_segment.get(
            occurrence_uid, ())
            if existing.source_start <= start)
        position = _position(occ_map, occ_obj, segment, translation, ordinal)
        speaker = _lookup(occ_map, occ_obj, (
            "speaker", "speaker_name", "from_speaker", "pov"))
        if speaker is None and segment and isinstance(segment.mapping, Mapping):
            speaker = _first(segment.mapping, "speaker", "from_speaker", "pov")
        if speaker is None and translation and isinstance(translation.mapping, Mapping):
            speaker = _first(translation.mapping, "speaker", "from_speaker", "pov")
        addressee = _occurrence_addressee(occ_map, occ_obj)
        if not addressee:
            addressee = _lookup(occ_map, occ_obj, (
                "addressee", "object", "person"))
        if not addressee and segment and isinstance(segment.mapping, Mapping):
            addressee = _first(segment.mapping, "addressee", "object", "person")
        if not addressee and translation and isinstance(translation.mapping, Mapping):
            addressee = _first(translation.mapping, "addressee", "object",
                               "person")
        usage = _lookup(occ_map, occ_obj, ("usage", "use", "usage_kind"),
                        skip_values=frozenset({"unknown"}))
        if usage is None and segment and isinstance(segment.mapping, Mapping):
            usage = _first(segment.mapping, "usage", "use")
        if usage is None and translation and isinstance(translation.mapping, Mapping):
            usage = _first(translation.mapping, "usage", "use")
        protection = _protection_marks(
            occ_map,
            translation.mapping if translation else None,
            segment.mapping if segment else None)
        exception_meta = _explicit_exception(
            occ_map,
            translation.mapping if translation else None,
            segment.mapping if segment else None)
        occurrence_known = _known_forms(
            occ_map,
            segment.mapping if segment else None,
            translation.mapping if translation else None)
        old_resolution = _rules.resolve(
            old_rule_set, speaker, addressee, usage, position)
        new_resolution = _rules.resolve(
            new_rule_set, speaker, addressee, usage, position)
        old_fields = _decision_fields(old_resolution)
        new_fields = _decision_fields(new_resolution)
        occurrence_status = _occurrence_status(occ_map, occ_obj)
        item = RippleItem(
            category=CATEGORY_NEEDS_REVIEW,
            segment_uid=occurrence_uid,
            start=start,
            end=end,
            surface=surface,
            old_decision=old_fields["rendering"],
            new_decision=new_fields["rendering"],
            old_status=old_fields["status"],
            new_status=new_fields["status"],
            old_rule_id=old_fields["rule_id"],
            new_rule_id=new_fields["rule_id"],
            old_scope_level=old_fields["scope_level"],
            new_scope_level=new_fields["scope_level"],
            speaker=_clean(speaker) or None,
            addressee=_clean(addressee) or None,
            usage=_clean(usage) or None,
            protection=protection,
            occurrence_index=input_index,
        )
        draft = _Draft(
            item=item,
            protection=protection,
            segment_order=segment.order if segment is not None else len(segment_list),
            input_index=input_index,
            source_start=start,
            source_end=end,
            status=occurrence_status,
            old_resolution=old_resolution,
            new_resolution=new_resolution,
            known_forms=tuple(occurrence_known),
            exception_meta=exception_meta,
            new_target_text=new_fields["rendering"] or "",
            old_target_text=old_fields["rendering"] or "",
        )
        if isinstance(occ_map, Mapping):
            explicit = (occ_map.get("target_span")
                        or occ_map.get("translation_span"))
            if isinstance(explicit, (tuple, list)) and len(explicit) >= 2:
                draft.explicit_target_span = (int(explicit[0]), int(explicit[1]))
            elif occ_map.get("target_start") is not None \
                    and occ_map.get("target_end") is not None:
                draft.explicit_target_span = (
                    int(occ_map["target_start"]), int(occ_map["target_end"]))
        contexts.append(draft)
        occurrences_by_segment.setdefault(occurrence_uid, []).append(draft)

    # Classify source/stale/overlap/protection/decision/exception first.
    for draft in contexts:
        item = draft.item
        segment = segments_by_uid.get(item.segment_uid)
        translation = translations_map.get(item.segment_uid)
        new_res = draft.new_resolution
        old_r = item.old_decision
        new_r = item.new_decision
        if segment is None:
            draft.finish(CATEGORY_NEEDS_REVIEW, "segment_missing",
                         "段落不在当前原文中，无法验证出现位置。")
            continue
        if not (0 <= item.start < item.end <= len(segment.source)) \
                or segment.source[item.start:item.end] != item.surface:
            draft.finish(CATEGORY_NEEDS_REVIEW, "stale_occurrence",
                         "原文区间已不匹配原词，出现记录已过期。")
            continue
        if draft.protection:
            draft.finish(
                CATEGORY_PROTECTED,
                "protected:" + ",".join(draft.protection),
                "受保护（" + "、".join(
                    _PROTECTION_LABELS.get(mark, mark)
                    for mark in draft.protection) + "），跳过。")
            continue
        if new_res is not None and new_res.status != "resolved":
            draft.finish(
                CATEGORY_NEEDS_REVIEW,
                new_res.reason or "needs_review",
                new_res.message or "新规则无法给出确定决定，待人工复核。")
            continue
        if new_res is not None and new_res.exception is not None:
            exception = new_res.exception or {}
            exception_reason = _clean(exception.get("reason"))
            draft.finish(
                CATEGORY_EXCEPTION, "name_exception",
                ("名称/规则例外" + (f"：{exception_reason}" if exception_reason else ""))
                + "，不自动改写。")
            continue
        if draft.exception_meta:
            draft.finish(
                CATEGORY_EXCEPTION, "name_exception",
                f"名称/规则例外：{draft.exception_meta}，不自动改写。")
            continue
        if draft.status == "needs_review":
            draft.finish(CATEGORY_NEEDS_REVIEW, "occurrence_needs_review",
                         "出现记录仍待人工确认身份。")
            continue
        if draft.status == "proposed":
            draft.finish(CATEGORY_NEEDS_REVIEW, "occurrence_not_confirmed",
                         "出现记录尚未确认对应，不能自动改写。")
            continue
        if translation is None:
            draft.finish(CATEGORY_NEEDS_REVIEW, "missing_translation",
                         "当前没有该段译文，无法对齐译文位置。")
            continue
        if old_r is None:
            draft.finish(CATEGORY_NEEDS_REVIEW, "old_decision_unavailable",
                         "旧规则无法给出确定决定，无法确认旧译文对应。")
            continue
        draft.align_key = (old_r, new_r or "")

    # Source spans overlapping in the same segment are never auto-applied.
    for uid, group in occurrences_by_segment.items():
        ordered = sorted(group, key=lambda d: (d.source_start, d.source_end,
                                               d.input_index))
        for index, left in enumerate(ordered):
            if left.category is not None:
                continue
            for right in ordered[index + 1:]:
                if right.category is not None:
                    continue
                if right.source_start >= left.source_end:
                    break
                if left.source_start < right.source_end \
                        and right.source_start < left.source_end:
                    # Protected/excluded wins for its own entry; the other is
                    # ambiguous against an overlapping occurrence.
                    if not left.protection:
                        left.finish(CATEGORY_NEEDS_REVIEW,
                                    "overlapping_source_spans",
                                    "原文出现区间重叠，无法安全对应。")
                    if not right.protection:
                        right.finish(CATEGORY_NEEDS_REVIEW,
                                     "overlapping_source_spans",
                                     "原文出现区间重叠，无法安全对应。")

    # Align each segment's remaining occurrences to current target spans.
    for uid, group in occurrences_by_segment.items():
        segment = segments_by_uid.get(uid)
        translation = translations_map.get(uid)
        target_text = translation.target if translation is not None else ""
        pending = [draft for draft in group if draft.category is None]
        if not pending:
            continue
        # Known long forms from local metadata + all rule renderings.
        extra_known = _known_forms(
            segment.mapping if segment else None,
            translation.mapping if translation else None,
            *[draft.known_forms for draft in group])
        protected_forms = list(shared_protected) + list(extra_known)
        for draft in pending:
            if draft.explicit_target_span is not None:
                _align_explicit(draft, target_text, protected_forms)
        by_key: dict[tuple[str, str], list[_Draft]] = {}
        for draft in pending:
            if draft.category is not None:
                continue
            key = draft.align_key or ("", "")
            by_key.setdefault(key, []).append(draft)
        for (old_r, new_r), members in by_key.items():
            if not old_r:
                for draft in members:
                    if draft.category is None:
                        draft.finish(CATEGORY_NEEDS_REVIEW,
                                     "old_decision_unavailable",
                                     "旧决定为空，无法对齐译文。")
                continue
            members.sort(key=lambda d: (d.source_start, d.source_end,
                                        d.input_index))
            if any(draft.align_key is None for draft in members):
                for draft in members:
                    if draft.category is None:
                        draft.finish(CATEGORY_NEEDS_REVIEW,
                                     "cannot_align",
                                     "缺少可对齐的新旧决定。")
                continue
            _align_group(members, target_text, old_r, new_r, protected_forms)

    # Reject overlapping target spans among all aligned entries.
    for uid, group in occurrences_by_segment.items():
        aligned = [draft for draft in group
                   if draft.target_span is not None
                   and draft.category in {CATEGORY_APPLICABLE,
                                          CATEGORY_ALREADY_OK}]
        aligned = sorted(aligned, key=lambda d: (d.target_span[0],
                                                 d.target_span[1],
                                                 d.input_index))
        conflicts: set[int] = set()
        for index, left in enumerate(aligned):
            l_start, l_end = left.target_span  # type: ignore[misc]
            for right in aligned[index + 1:]:
                r_start, r_end = right.target_span  # type: ignore[misc]
                if r_start >= l_end:
                    break
                if l_start < r_end and r_start < l_end:
                    conflicts.add(id(left))
                    conflicts.add(id(right))
        for draft in aligned:
            if id(draft) in conflicts and draft.category != CATEGORY_PROTECTED:
                draft.finish(CATEGORY_NEEDS_REVIEW, "overlapping_target_spans",
                             "译文替换区间重叠，不能安全应用。")
                draft.target_span = None

    # Finalize remaining (there should be none) defensively.
    for draft in contexts:
        if draft.category is None:
            draft.finish(CATEGORY_NEEDS_REVIEW, "cannot_align",
                         "无法对齐原文指称与译文位置。")

    # Build per-segment diffs from the applicable, non-conflicting edits.
    diffs: list[RippleDiff] = []
    edits_by_segment: dict[str, list[RippleEdit]] = {}
    for draft in contexts:
        if draft.category != CATEGORY_APPLICABLE or draft.target_span is None:
            continue
        translation = translations_map.get(draft.item.segment_uid)
        if translation is None:
            continue
        start, end = draft.target_span
        edit = RippleEdit(
            segment_uid=draft.item.segment_uid,
            target_start=start,
            target_end=end,
            old_text=translation.target[start:end],
            new_text=draft.item.new_decision or "",
            source_start=draft.item.start,
            source_end=draft.item.end,
            occurrence_index=draft.item.occurrence_index,
        )
        edits_by_segment.setdefault(draft.item.segment_uid, []).append(edit)
    for uid in segments_by_uid:
        edits = edits_by_segment.get(uid)
        if not edits:
            continue
        translation = translations_map.get(uid)
        before = translation.target if translation is not None else ""
        # Apply strict right-to-left so earlier offsets stay valid.
        ordered = sorted(edits, key=lambda item: (item.target_start,
                                                  item.target_end),
                         reverse=True)
        after = before
        for edit in ordered:
            after = after[:edit.target_start] + edit.new_text \
                + after[edit.target_end:]
        diffs.append(RippleDiff(uid, before, after, list(ordered)))

    buckets: dict[str, list[RippleItem]] = {name: [] for name in CATEGORIES}
    for draft in sorted(contexts, key=lambda d: (
            d.segment_order, d.source_start, d.source_end, d.input_index)):
        buckets[draft.category or CATEGORY_NEEDS_REVIEW].append(draft.to_item())
    return RipplePreview(
        **{name: list(buckets[name]) for name in CATEGORIES},
        diffs=list(diffs),
    )


def _align_explicit(draft: _Draft, target_text: str,
                    protected_forms: Sequence[str]) -> None:
    start, end = draft.explicit_target_span  # type: ignore[misc]
    old_r = draft.item.old_decision or ""
    new_r = draft.item.new_decision or ""
    if not (0 <= start < end <= len(target_text)):
        draft.finish(CATEGORY_CHANGED, "translation_changed",
                     "指定译文区间越界，译文已变化。")
        return
    current = target_text[start:end]
    if new_r and current.casefold() == new_r.casefold():
        draft.finish(CATEGORY_ALREADY_OK, "already_matches_new_decision",
                     "译文当前已符合新决定。", target_span=(start, end),
                     old_target_text=current, new_target_text=new_r)
        return
    if old_r and current.casefold() == old_r.casefold():
        if not _boundary_safe(target_text, start, end, old_r):
            draft.finish(CATEGORY_NEEDS_REVIEW, "boundary_unsafe",
                         "译文替换区间边界不安全，交人工处理。")
            return
        covering = _protected_cover(target_text, start, end, protected_forms)
        if covering is not None:
            draft.finish(CATEGORY_NEEDS_REVIEW, "protected_longer_form",
                         f"替换区间落在已知更长词形「{covering}」内，不能改写。")
            return
        if new_r.casefold() == old_r.casefold():
            draft.finish(CATEGORY_ALREADY_OK, "already_matches_decision",
                         "译文当前已符合决定。", target_span=(start, end),
                         old_target_text=current, new_target_text=new_r)
            return
        draft.finish(CATEGORY_APPLICABLE, "safe_replacement",
                     "已确认对应且边界安全，可替换。", target_span=(start, end),
                     old_target_text=current, new_target_text=new_r)
        return
    draft.finish(CATEGORY_CHANGED, "translation_changed",
                 "译文区间不再等于旧决定对应词形，译文已变化。")


def _align_group(members: list[_Draft], target_text: str, old_r: str,
                 new_r: str, protected_forms: Sequence[str]) -> None:
    for draft in members:
        draft.explicit_target_span = None
    if old_r.casefold() == new_r.casefold():
        spans = _safe_spans(target_text, old_r, old_r, protected_forms)
        if len(spans) == len(members):
            for draft, span in zip(members, spans):
                draft.finish(CATEGORY_ALREADY_OK, "already_matches_decision",
                             "译文当前已符合决定。", target_span=span,
                             old_target_text=old_r, new_target_text=new_r)
        elif not spans:
            for draft in members:
                draft.finish(CATEGORY_CHANGED, "translation_changed",
                             "译文中已找不到旧决定词形，译文已变化。")
        else:
            for draft in members:
                draft.finish(CATEGORY_NEEDS_REVIEW, "ambiguous_alignment",
                             "译文命中数与出现次数无法一一对应，交人工对齐。")
        return
    old_spans = _safe_spans(target_text, old_r, new_r, protected_forms)
    new_spans = _safe_spans(target_text, new_r, new_r, protected_forms)
    combined: list[tuple[tuple[int, int], str]] = (
        [(span, "old") for span in old_spans]
        + [(span, "new") for span in new_spans])
    combined.sort(key=lambda item: (item[0][0], item[0][1]))
    if len(combined) == len(members):
        for draft, (span, kind) in zip(members, combined):
            matched = target_text[span[0]:span[1]]
            if kind == "new":
                draft.finish(CATEGORY_ALREADY_OK,
                             "already_matches_new_decision",
                             "译文当前已符合新决定。", target_span=span,
                             old_target_text=matched, new_target_text=new_r)
            else:
                draft.finish(CATEGORY_APPLICABLE, "safe_replacement",
                             "已确认对应且边界安全，可替换。", target_span=span,
                             old_target_text=matched, new_target_text=new_r)
        return
    if not combined:
        for draft in members:
            draft.finish(CATEGORY_CHANGED, "translation_changed",
                         "译文中既无旧决定也无新决定词形，译文已变化。")
        return
    for draft in members:
        draft.finish(CATEGORY_NEEDS_REVIEW, "ambiguous_alignment",
                     "译文命中与出现次数不一致，无法安全对齐。")
