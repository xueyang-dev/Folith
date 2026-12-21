"""In-memory address-rule resolution for the Living Book Bible (#944 step 2).

Pure logic only: no persistence, no UI and no model calls.  A
:class:`RelationFact` records an explicit, directional relationship between two
people.  An :class:`AddressRule` is a directional form-of-address decision
(speaker -> addressee) with approval status, version, usage, applicability
scope, rendering, exceptions and provenance segment.  Proposed rules are never
allowed to become production constraints.

``resolve`` applies the fixed precedence order:

1. single occurrence (``occurrence``)
2. paragraph / segment (``paragraph``)
3. specific relation + scope (``relation_scope``)
4. chapter (``chapter``)
5. book default (``book``)

Missing key roles, same-level conflicts, unverified relation dependencies and
hard-constraint conflicts return ``needs_review`` instead of letting a broad
book default hide the ambiguity.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
import hashlib
import re
from typing import Any, Optional

__all__ = [
    "AddressException",
    "AddressRule",
    "HardConstraint",
    "RelationFact",
    "Resolution",
    "RuleScope",
    "RuleSet",
    "SCOPE_LEVELS",
    "SegmentPos",
    "resolve",
]

SCOPE_LEVELS = ("occurrence", "paragraph", "relation_scope", "chapter", "book")
_SCOPE_PRIORITY = {name: index for index, name in enumerate(SCOPE_LEVELS)}
_STATUSES = frozenset({"proposed", "approved"})
_UNKNOWN_ROLE_TOKENS = frozenset({
    "", "unknown", "未知", "?", "？", "待核", "n/a", "na", "none", "null",
    "<unknown>",
})
_WILDCARD_TOKENS = frozenset({"*", "any", "任意", "全部", "all"})

_RELATION_ALIASES = {
    "妹妹": "younger_sister",
    "姐姐": "older_sister",
    "哥哥": "older_brother",
    "弟弟": "younger_brother",
    "姐妹": "sister",
    "兄弟": "brother",
    "母亲": "mother",
    "妈妈": "mother",
    "父亲": "father",
    "爸爸": "father",
    "妻子": "wife",
    "丈夫": "husband",
    "女儿": "daughter",
    "儿子": "son",
    "祖母": "grandmother",
    "奶奶": "grandmother",
    "外婆": "grandmother",
    "祖父": "grandfather",
    "爷爷": "grandfather",
    "外公": "grandfather",
    "姑姑": "aunt",
    "姑妈": "aunt",
    "阿姨": "aunt",
    "姨妈": "aunt",
    "叔叔": "uncle",
    "舅舅": "uncle",
    "伯父": "uncle",
    "侄女": "niece",
    "侄子": "nephew",
    "表亲": "cousin",
    "朋友": "friend",
    "同事": "colleague",
    "邻居": "neighbor",
    "恋人": "romantic_partner",
    "未婚妻": "fiancee",
    "未婚夫": "fiance",
}

_INDEX_MISSING = object()
_setattr = object.__setattr__


def _text(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def _norm(value: Any) -> str:
    return " ".join(_text(value).split()).casefold()


def _norm_relation(value: Any) -> str:
    text = _norm(value).replace("-", "_").replace(" ", "_")
    return _RELATION_ALIASES.get(text, text)


def _is_unknown_role(value: Any) -> bool:
    return value is None or _norm(value) in _UNKNOWN_ROLE_TOKENS


def _is_wildcard(value: Any) -> bool:
    return _norm(value) in _WILDCARD_TOKENS


def _status(value: Any, *, default: str = "proposed") -> str:
    if value is None:
        return default
    text = _text(value).casefold()
    if text not in _STATUSES:
        raise ValueError(
            f"approval status must be one of {sorted(_STATUSES)}; got {value!r}")
    return text


def _index(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        stripped = value.strip()
        if re.fullmatch(r"-?\d+", stripped):
            return int(stripped)
    return value


def _first(mapping: Mapping[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in mapping and mapping[key] is not None:
            return mapping[key]
    return None


def _has_key(mapping: Mapping[str, Any], *keys: str) -> bool:
    return any(key in mapping for key in keys)


def _tuple_items(value: Any) -> tuple[Any, ...]:
    if value is None:
        return ()
    if isinstance(value, (str, bytes)):
        return (value,)
    if isinstance(value, Iterable) and not isinstance(value, Mapping):
        return tuple(value)
    return (value,)


def _version_key(value: Any) -> tuple[int, Any]:
    if isinstance(value, bool):
        return (1, str(value))
    if isinstance(value, (int, float)):
        return (2, float(value))
    text = _text(value)
    try:
        return (2, float(text))
    except ValueError:
        return (1, text.casefold())


def _digest_id(prefix: str, *parts: Any) -> str:
    payload = "|".join(_text(part) for part in parts)
    return f"{prefix}-" + hashlib.sha1(payload.encode("utf-8")).hexdigest()[:12]


def _version_label(value: Any) -> Any:
    return value if value is not None else 1


@dataclass(frozen=True, init=False)
class SegmentPos:
    """Where an occurrence sits in the book."""

    chapter: Optional[Any]
    paragraph: Optional[Any]
    occurrence: Optional[Any]
    offset: Optional[Any]

    def __init__(
        self,
        chapter: Any = None,
        paragraph: Any = None,
        occurrence: Any = None,
        offset: Any = None,
        *,
        segment: Any = None,
        segment_index: Any = None,
        paragraph_index: Any = None,
        chapter_index: Any = None,
        occurrence_index: Any = None,
        char_offset: Any = None,
    ) -> None:
        if chapter is None:
            chapter = chapter_index
        if paragraph is None:
            paragraph = segment if segment is not None else paragraph_index
        if paragraph is None and segment_index is not None:
            paragraph = segment_index
        if occurrence is None:
            occurrence = occurrence_index
        if offset is None:
            offset = char_offset
        _setattr(self, "chapter", _index(chapter))
        _setattr(self, "paragraph", _index(paragraph))
        _setattr(self, "occurrence", _index(occurrence))
        _setattr(self, "offset", _index(offset))

    @property
    def segment(self) -> Optional[Any]:
        return self.paragraph

    def to_dict(self) -> dict[str, Any]:
        return {
            "chapter": self.chapter,
            "paragraph": self.paragraph,
            "occurrence": self.occurrence,
            "offset": self.offset,
        }

    @classmethod
    def coerce(cls, value: Any) -> "SegmentPos":
        if isinstance(value, cls):
            return value
        if value is None:
            return cls()
        if isinstance(value, Mapping):
            return cls(
                chapter=_first(value, "chapter", "chapter_index", "chapter_id"),
                paragraph=_first(value, "paragraph", "paragraph_index", "segment",
                                 "segment_index", "seg"),
                occurrence=_first(value, "occurrence", "occurrence_index", "occurrence_pos"),
                offset=_first(value, "offset", "char_offset", "position"),
            )
        if isinstance(value, (tuple, list)):
            if len(value) == 3:
                return cls(chapter=value[0], paragraph=value[1], occurrence=value[2])
            if len(value) == 2:
                return cls(chapter=value[0], paragraph=value[1])
            if len(value) == 1:
                return cls(chapter=value[0], paragraph=value[0])
            raise ValueError("segment position tuple must have 1, 2 or 3 items")
        if isinstance(value, int) and not isinstance(value, bool):
            # A bare position can stand for both the chapter and paragraph when
            # the caller has no separate chapter map; explicit fields still win.
            return cls(chapter=value, paragraph=value)
        if isinstance(value, (str, bytes)):
            numeric = _index(value)
            return cls(chapter=numeric, paragraph=numeric)
        return cls(
            chapter=_obj_attr(value, "chapter", "chapter_index"),
            paragraph=_obj_attr(value, "paragraph", "paragraph_index", "segment",
                                "segment_index"),
            occurrence=_obj_attr(value, "occurrence", "occurrence_index"),
            offset=_obj_attr(value, "offset", "char_offset"),
        )


def _obj_attr(value: Any, *names: str) -> Any:
    for name in names:
        if hasattr(value, name):
            attr = getattr(value, name)
            if attr is not None:
                return attr
    return None


@dataclass(frozen=True, init=False)
class RuleScope:
    """Applicability range for an address rule.

    Graded bounds are inclusive.  ``chapter=8`` is the single chapter 8 while
    ``from_chapter=8`` means chapter 8 onward (and ``through_chapter=7`` means
    through chapter 7).  Paragraph and segment are interchangeable.
    """

    level: str
    chapter_start: Optional[Any]
    chapter_end: Optional[Any]
    chapters: tuple[Any, ...]
    paragraph_start: Optional[Any]
    paragraph_end: Optional[Any]
    paragraphs: tuple[Any, ...]
    occurrence: Optional[Any]
    at: Optional[SegmentPos]

    def __init__(
        self,
        level: Optional[str] = None,
        *,
        chapter: Any = _INDEX_MISSING,
        chapter_start: Any = None,
        chapter_end: Any = None,
        chapters: Any = None,
        from_chapter: Any = None,
        through_chapter: Any = None,
        paragraph: Any = _INDEX_MISSING,
        paragraph_start: Any = None,
        paragraph_end: Any = None,
        paragraphs: Any = None,
        segment: Any = _INDEX_MISSING,
        segments: Any = None,
        segment_start: Any = None,
        segment_end: Any = None,
        occurrence: Any = None,
        at: Any = None,
        position: Any = None,
        book: Any = None,
    ) -> None:
        start = _index(chapter_start)
        end = _index(chapter_end)
        if chapter is not _INDEX_MISSING and chapter is not None:
            if start is None:
                start = _index(chapter)
            if end is None:
                end = _index(chapter)
        if from_chapter is not None:
            start = _index(from_chapter)
        if through_chapter is not None:
            end = _index(through_chapter)
        chapter_items = tuple(_index(item) for item in _tuple_items(chapters))

        p_start = _index(paragraph_start)
        p_end = _index(paragraph_end)
        raw_paragraph = paragraph if paragraph is not _INDEX_MISSING else segment
        if raw_paragraph is not _INDEX_MISSING and raw_paragraph is not None:
            if p_start is None:
                p_start = _index(raw_paragraph)
            if p_end is None:
                p_end = _index(raw_paragraph)
        if segment_start is not None and p_start is None:
            p_start = _index(segment_start)
        if segment_end is not None and p_end is None:
            p_end = _index(segment_end)
        raw_items = paragraphs if paragraphs is not None else segments
        paragraph_items = tuple(_index(item) for item in _tuple_items(raw_items))

        raw_at = at if at is not None else position
        at_pos = SegmentPos.coerce(raw_at) if raw_at is not None else None
        declared = _text(level).casefold().replace("-", "_").replace(" ", "_")
        if declared in {"default", "document", "global", "all"}:
            declared = "book"
        if declared == "segment":
            declared = "paragraph"
        if declared in {"specific_relation", "relation"}:
            declared = "relation_scope"

        if not declared:
            if at_pos is not None or occurrence is not None:
                declared = "occurrence"
            elif p_start is not None or p_end is not None or paragraph_items:
                declared = "paragraph"
            elif start is not None or end is not None or chapter_items:
                declared = "chapter"
            else:
                declared = "book"

        _setattr(self, "level", declared)
        _setattr(self, "chapter_start", start)
        _setattr(self, "chapter_end", end)
        _setattr(self, "chapters", chapter_items)
        _setattr(self, "paragraph_start", p_start)
        _setattr(self, "paragraph_end", p_end)
        _setattr(self, "paragraphs", paragraph_items)
        _setattr(self, "occurrence", _index(occurrence))
        _setattr(self, "at", at_pos)

    @classmethod
    def book(cls) -> "RuleScope":
        return cls()

    @classmethod
    def chapter(cls, value: Any) -> "RuleScope":
        return cls(chapter=value)

    @classmethod
    def chapter_range(cls, start: Any, end: Any = None) -> "RuleScope":
        if end is None:
            return cls(from_chapter=start)
        return cls(chapter_start=start, chapter_end=end)

    @classmethod
    def from_chapter(cls, start: Any) -> "RuleScope":
        return cls(from_chapter=start)

    @classmethod
    def paragraph(cls, value: Any) -> "RuleScope":
        return cls(paragraph=value)

    @classmethod
    def paragraph_range(cls, start: Any, end: Any = None) -> "RuleScope":
        if end is None:
            return cls(paragraph_start=start)
        return cls(paragraph_start=start, paragraph_end=end)

    @classmethod
    def occurrence(
        cls,
        occurrence: Any = None,
        *,
        chapter: Any = None,
        paragraph: Any = None,
        segment: Any = None,
        at: Any = None,
    ) -> "RuleScope":
        if at is None and chapter is None and paragraph is None and segment is None:
            return cls(occurrence=occurrence)
        if at is None and occurrence is None:
            at = SegmentPos(chapter=chapter, paragraph=paragraph, segment=segment)
        return cls(occurrence=occurrence, chapter=chapter, paragraph=paragraph,
                   segment=segment, at=at)

    def has_chapter_bounds(self) -> bool:
        return bool(self.chapters) or self.chapter_start is not None \
            or self.chapter_end is not None

    def has_paragraph_bounds(self) -> bool:
        return bool(self.paragraphs) or self.paragraph_start is not None \
            or self.paragraph_end is not None

    def has_occurrence_bounds(self) -> bool:
        return self.occurrence is not None or self.at is not None

    def is_book(self) -> bool:
        return not (self.has_chapter_bounds() or self.has_paragraph_bounds()
                    or self.has_occurrence_bounds())

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {"level": self.level}
        if self.chapters:
            result["chapters"] = list(self.chapters)
        if self.chapter_start is not None:
            result["chapter_start"] = self.chapter_start
        if self.chapter_end is not None:
            result["chapter_end"] = self.chapter_end
        if self.paragraphs:
            result["paragraphs"] = list(self.paragraphs)
        if self.paragraph_start is not None:
            result["paragraph_start"] = self.paragraph_start
        if self.paragraph_end is not None:
            result["paragraph_end"] = self.paragraph_end
        if self.occurrence is not None:
            result["occurrence"] = self.occurrence
        if self.at is not None:
            result["at"] = self.at.to_dict()
        return result

    def key(self) -> str:
        return repr(sorted(self.to_dict().items(), key=lambda item: item[0]))

    @classmethod
    def coerce(cls, value: Any) -> "RuleScope":
        if isinstance(value, cls):
            return value
        if value is None:
            return cls()
        if isinstance(value, SegmentPos):
            return cls(at=value)
        if isinstance(value, Mapping):
            if "at" in value or "position" in value or "segment_pos" in value:
                raw_at = _first(value, "at", "position", "segment_pos")
            else:
                raw_at = None
            range_value = value.get("range")
            chapter_start = _first(value, "chapter_start", "chapters_start",
                                   "chapter_from", "from_chapter")
            chapter_end = _first(value, "chapter_end", "chapters_end",
                                 "chapter_to", "through_chapter")
            if isinstance(range_value, (tuple, list)) and len(range_value) == 2:
                chapter_start = range_value[0]
                chapter_end = range_value[1]
            return cls(
                level=_first(value, "level", "scope_type", "type", "kind"),
                chapter=_first(value, "chapter", "chapter_index", "chapter_id"),
                chapter_start=chapter_start,
                chapter_end=chapter_end,
                chapters=_first(value, "chapters"),
                from_chapter=_first(value, "from_chapter", "chapter_from"),
                through_chapter=_first(value, "through_chapter", "to_chapter"),
                paragraph=_first(value, "paragraph", "paragraph_index"),
                paragraph_start=_first(value, "paragraph_start", "paragraph_from",
                                       "from_paragraph"),
                paragraph_end=_first(value, "paragraph_end", "paragraph_to",
                                     "through_paragraph"),
                paragraphs=_first(value, "paragraphs"),
                segment=_first(value, "segment", "segment_index"),
                segments=_first(value, "segments"),
                segment_start=_first(value, "segment_start", "segment_from"),
                segment_end=_first(value, "segment_end", "segment_to"),
                occurrence=_first(value, "occurrence", "occurrence_index"),
                at=raw_at,
                book=bool(value.get("book", False)),
            )
        if isinstance(value, int) and not isinstance(value, bool):
            return cls(chapter=value)
        if isinstance(value, (tuple, list)):
            if len(value) == 2:
                return cls(chapter_start=value[0], chapter_end=value[1])
            if len(value) == 1:
                return cls(chapter=value[0])
            raise ValueError("scope tuple must have 1 or 2 chapter bounds")
        if isinstance(value, str):
            return _scope_from_text(value)
        mapping = {
            "level": _obj_attr(value, "level", "scope_type"),
            "chapter": _obj_attr(value, "chapter", "chapter_index"),
            "chapter_start": _obj_attr(value, "chapter_start"),
            "chapter_end": _obj_attr(value, "chapter_end"),
            "chapters": _obj_attr(value, "chapters"),
            "from_chapter": _obj_attr(value, "from_chapter"),
            "through_chapter": _obj_attr(value, "through_chapter"),
            "paragraph": _obj_attr(value, "paragraph", "paragraph_index"),
            "paragraph_start": _obj_attr(value, "paragraph_start"),
            "paragraph_end": _obj_attr(value, "paragraph_end"),
            "paragraphs": _obj_attr(value, "paragraphs"),
            "segment": _obj_attr(value, "segment", "segment_index"),
            "segments": _obj_attr(value, "segments"),
            "occurrence": _obj_attr(value, "occurrence"),
            "at": _obj_attr(value, "at", "position"),
        }
        mapping = {key: value for key, value in mapping.items() if value is not None}
        if not mapping:
            raise ValueError(f"unsupported scope value: {value!r}")
        return cls(**mapping)


def _scope_from_text(raw: str) -> RuleScope:
    text = _text(raw).casefold()
    if text in {"", "book", "document", "default", "global", "全书", "全书默认", "全局", "默认", "all"}:
        return RuleScope()
    # Chapter forms: chapter:8, ch8, 第8章, chapter:8+, chapter>=8, chapters:8-10
    match = re.fullmatch(
        r"(?:chapters?|chs?|第)?\s*[:=]?#?\s*第?\s*(\d+)\s*章?\s*"
        r"(?:(?P<op>[+\-]|\.\.|~|至|到)\s*(?P<end>\d+)?)?\s*(?:章)?\s*(?P<plus>\+)?",
        text)
    if match and ("章" in text or "ch" in text or ":" in text or "=" in text):
        start = int(match.group(1))
        end_token = match.group("end")
        op = match.group("op") or ("+" if match.group("plus") else "")
        if end_token:
            return RuleScope(chapter_start=start, chapter_end=int(end_token))
        if op in {"+", ".."} and not end_token:
            return RuleScope(from_chapter=start)
        if text.endswith("+") or re.search(r"(?:以上|起|onwards?|onward)$", text):
            return RuleScope(from_chapter=start)
        return RuleScope(chapter=start)
    match = re.fullmatch(
        r"(?:chapter\s*)?(?P<op>>=|>|<=|<)\s*(?:chapter\s*)?(\d+)", text)
    if match:
        value = int(match.group(2))
        op = match.group("op")
        if op == ">=":
            return RuleScope(from_chapter=value)
        if op == ">":
            return RuleScope(from_chapter=value + 1)
        if op == "<=":
            return RuleScope(through_chapter=value)
        return RuleScope(through_chapter=value - 1)
    match = re.fullmatch(
        r"(?:paragraph|paragraphs|para|segments?|segs?|第)?\s*[:=]?#?\s*第?\s*(\d+)\s*段?\s*"
        r"(?:(?P<op>[+\-]|\.\.|~|至|到)\s*(?P<end>\d+)?)?\s*段?",
        text)
    if match and ("段" in text or any(token in text for token in
                                     ("paragraph", "para", "segment", "seg", ":", "="))):
        start = int(match.group(1))
        end_token = match.group("end")
        if end_token:
            return RuleScope(paragraph_start=start, paragraph_end=int(end_token))
        if match.group("op") in {"+", ".."} or text.endswith("+"):
            return RuleScope(paragraph_start=start)
        return RuleScope(paragraph=start)
    match = re.fullmatch(r"(?:occurrence|occ)\s*[:=]\s*(\d+)", text)
    if match:
        return RuleScope(occurrence=int(match.group(1)))
    match = re.fullmatch(r"(?:at|位置)\s*[:=]\s*(\d+)[:/](\d+)(?:[:/](\d+))?", text)
    if match:
        at = SegmentPos(chapter=int(match.group(1)), paragraph=int(match.group(2)),
                        occurrence=int(match.group(3)) if match.group(3) else None)
        return RuleScope(at=at)
    raise ValueError(f"unsupported scope text: {raw!r}")


@dataclass(frozen=True, init=False)
class AddressException:
    """Exception to an address rule (scope/role condition or alternate form)."""

    speaker: Optional[str]
    addressee: Optional[str]
    usage: Optional[str]
    relation: Optional[str]
    scope: Optional[RuleScope]
    rendering: Optional[str]
    literal: str
    reason: str
    source_segment: Any

    def __init__(
        self,
        speaker: Any = None,
        addressee: Any = None,
        usage: Any = None,
        relation: Any = None,
        scope: Any = None,
        rendering: Any = None,
        reason: Any = "",
        source_segment: Any = None,
        *,
        object: Any = None,
        target: Any = None,
        form: Any = None,
        translation: Any = None,
        segment: Any = None,
        literal: Any = "",
    ) -> None:
        if addressee is None:
            addressee = object if object is not None else target
        if rendering is None:
            rendering = form if form is not None else translation
        if source_segment is None:
            source_segment = segment
        _setattr(self, "speaker", _text(speaker) or None)
        _setattr(self, "addressee", _text(addressee) or None)
        _setattr(self, "usage", _text(usage) or None)
        _setattr(self, "relation", _text(relation) or None)
        _setattr(self, "scope",
                           RuleScope.coerce(scope) if scope is not None else None)
        _setattr(self, "rendering",
                           _text(rendering) if _text(rendering) else None)
        _setattr(self, "literal", _text(literal))
        _setattr(self, "reason", _text(reason))
        _setattr(self, "source_segment", source_segment)

    def to_dict(self) -> dict[str, Any]:
        return {
            "speaker": self.speaker,
            "addressee": self.addressee,
            "usage": self.usage,
            "relation": self.relation,
            "scope": self.scope.to_dict() if self.scope is not None else None,
            "rendering": self.rendering,
            "literal": self.literal,
            "reason": self.reason,
            "source_segment": self.source_segment,
        }


def _coerce_exception(value: Any) -> Optional[AddressException]:
    if value is None:
        return None
    if isinstance(value, AddressException):
        return value
    if isinstance(value, Mapping):
        return AddressException(
            speaker=_first(value, "speaker", "from_speaker"),
            addressee=_first(value, "addressee", "object", "target", "person"),
            usage=_first(value, "usage", "use"),
            relation=_first(value, "relation", "relation_key"),
            scope=_first(value, "scope", "range"),
            rendering=_first(value, "rendering", "form", "translation",
                             "target_form", "address_form"),
            reason=_first(value, "reason", "note"),
            source_segment=_first(value, "source_segment", "segment", "evidence_segment"),
            literal=_first(value, "literal") or "",
        )
    if isinstance(value, str):
        text = _text(value)
        scope = None
        try:
            scope = _scope_from_text(text)
        except ValueError:
            pass
        if scope is not None:
            return AddressException(scope=scope, reason=text)
        return AddressException(literal=text, reason=text)
    raise TypeError(f"unsupported address exception: {value!r}")


@dataclass(frozen=True, init=False)
class RelationFact:
    """Explicit, directional relationship fact between two people."""

    id: str
    subject: str
    object: str
    relation: str
    relation_key: str
    status: str
    version: Any
    scope: Optional[RuleScope]
    segment: Any
    quote: str
    hard: bool

    def __init__(
        self,
        subject: Any = None,
        object: Any = None,
        relation: Any = None,
        relation_key: Any = None,
        *,
        person_a: Any = None,
        person_b: Any = None,
        a: Any = None,
        b: Any = None,
        relation_type: Any = None,
        status: Any = None,
        version: Any = 1,
        scope: Any = None,
        segment: Any = None,
        source_segment: Any = None,
        evidence_segment: Any = None,
        quote: Any = "",
        evidence: Any = None,
        hard: Any = False,
        id: Any = None,
    ) -> None:
        if subject is None:
            subject = person_a if person_a is not None else a
        if object is None:
            object = person_b if person_b is not None else b
        if relation is None:
            relation = relation_type
        if relation_key is None:
            relation_key = relation
        if relation is None:
            relation = relation_key
        if source_segment is None:
            source_segment = segment if segment is not None else evidence_segment
        if quote is None or not _text(quote):
            quote = evidence
        subject_text = _text(subject)
        object_text = _text(object)
        relation_text = _text(relation)
        relation_key_text = _text(relation_key)
        approved = _status(status, default="approved")
        version_value = _version_label(version)
        scope_value = RuleScope.coerce(scope) if scope is not None else None
        if not id:
            id = _digest_id(
                "relation", _norm(subject_text), _norm(object_text),
                _norm_relation(relation_key_text or relation_text),
                scope_value.key() if scope_value is not None else "",
            )
        _setattr(self, "id", _text(id))
        _setattr(self, "subject", subject_text)
        _setattr(self, "object", object_text)
        _setattr(self, "relation", relation_text)
        _setattr(self, "relation_key", relation_key_text)
        _setattr(self, "status", approved)
        _setattr(self, "version", version_value)
        _setattr(self, "scope", scope_value)
        _setattr(self, "segment", source_segment)
        _setattr(self, "quote", _text(quote))
        _setattr(self, "hard", bool(hard))

    @property
    def person_a(self) -> str:
        return self.subject

    @property
    def person_b(self) -> str:
        return self.object

    @property
    def relation_type(self) -> str:
        return self.relation

    @property
    def source_segment(self) -> Any:
        return self.segment

    def relation_keys(self) -> frozenset[str]:
        return frozenset(
            key for key in (
                _norm_relation(self.relation),
                _norm_relation(self.relation_key),
            ) if key
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "subject": self.subject,
            "object": self.object,
            "relation": self.relation,
            "relation_key": self.relation_key,
            "status": self.status,
            "version": self.version,
            "scope": self.scope.to_dict() if self.scope is not None else None,
            "segment": self.segment,
            "quote": self.quote,
            "hard": self.hard,
        }


def _scope_from_direct_kwargs(kwargs: Mapping[str, Any]) -> RuleScope:
    keys = (
        "chapter", "chapter_start", "chapter_end", "chapters", "from_chapter",
        "through_chapter", "paragraph", "paragraph_start", "paragraph_end",
        "paragraphs", "segment", "segments", "segment_start", "segment_end",
        "occurrence", "at", "position", "book",
    )
    values = {key: kwargs[key] for key in keys if key in kwargs and kwargs[key] is not None}
    return RuleScope(**values) if values else RuleScope()


@dataclass(frozen=True, init=False)
class AddressRule:
    """Directional form-of-address rule from ``speaker`` to ``addressee``."""

    id: str
    status: str
    version: Any
    addressee: Optional[str]
    speaker: Optional[str]
    usage: Optional[str]
    scope: RuleScope
    rendering: str
    exceptions: tuple[AddressException, ...]
    source_segment: Any
    relation: Optional[str]
    relation_key: Optional[str]

    def __init__(
        self,
        status: Any = None,
        version: Any = 1,
        addressee: Any = None,
        speaker: Any = None,
        usage: Any = None,
        scope: Any = None,
        rendering: Any = None,
        exceptions: Any = None,
        source_segment: Any = None,
        *,
        relation: Any = None,
        relation_key: Any = None,
        id: Any = None,
        object: Any = None,
        target: Any = None,
        form: Any = None,
        translation: Any = None,
        address_form: Any = None,
        target_form: Any = None,
        value: Any = None,
        segment: Any = None,
        evidence_segment: Any = None,
        relation_type: Any = None,
        approved: Any = None,
        exception: Any = None,
        **scope_kwargs: Any,
    ) -> None:
        if addressee is None:
            addressee = object if object is not None else target
        if rendering is None:
            for candidate in (form, translation, address_form, target_form, value):
                if candidate is not None:
                    rendering = candidate
                    break
        if source_segment is None:
            source_segment = segment if segment is not None else evidence_segment
        if relation is None:
            relation = relation_type
        if relation_key is None:
            relation_key = relation
        if relation is None:
            relation = relation_key
        if status is None and approved is not None:
            status = "approved" if approved else "proposed"
        status_text = _status(status, default="proposed")
        rendering_text = _text(rendering)
        if not rendering_text:
            raise ValueError("AddressRule.rendering must be a non-empty string")
        if scope is None:
            scope_value = _scope_from_direct_kwargs(scope_kwargs)
        else:
            scope_value = RuleScope.coerce(scope)
            if scope_kwargs:
                # Explicit direct bounds supplement an object/mapping scope.
                extra = _scope_from_direct_kwargs(scope_kwargs)
                if extra.has_occurrence_bounds() and not scope_value.has_occurrence_bounds():
                    scope_value = RuleScope(
                        level=scope_value.level or extra.level,
                        chapter_start=scope_value.chapter_start or extra.chapter_start,
                        chapter_end=scope_value.chapter_end or extra.chapter_end,
                        chapters=scope_value.chapters or extra.chapters,
                        paragraph_start=scope_value.paragraph_start or extra.paragraph_start,
                        paragraph_end=scope_value.paragraph_end or extra.paragraph_end,
                        paragraphs=scope_value.paragraphs or extra.paragraphs,
                        occurrence=scope_value.occurrence or extra.occurrence,
                        at=scope_value.at or extra.at,
                    )
                elif extra.has_paragraph_bounds() and not scope_value.has_paragraph_bounds():
                    scope_value = RuleScope(
                        level=scope_value.level or extra.level,
                        chapter_start=scope_value.chapter_start or extra.chapter_start,
                        chapter_end=scope_value.chapter_end or extra.chapter_end,
                        chapters=scope_value.chapters or extra.chapters,
                        paragraph_start=scope_value.paragraph_start or extra.paragraph_start,
                        paragraph_end=scope_value.paragraph_end or extra.paragraph_end,
                        paragraphs=scope_value.paragraphs or extra.paragraphs,
                        occurrence=scope_value.occurrence or extra.occurrence,
                        at=scope_value.at or extra.at,
                    )
                elif extra.has_chapter_bounds() and not scope_value.has_chapter_bounds():
                    scope_value = RuleScope(
                        level=scope_value.level or extra.level,
                        chapter_start=scope_value.chapter_start or extra.chapter_start,
                        chapter_end=scope_value.chapter_end or extra.chapter_end,
                        chapters=scope_value.chapters or extra.chapters,
                        paragraph_start=scope_value.paragraph_start or extra.paragraph_start,
                        paragraph_end=scope_value.paragraph_end or extra.paragraph_end,
                        paragraphs=scope_value.paragraphs or extra.paragraphs,
                        occurrence=scope_value.occurrence or extra.occurrence,
                        at=scope_value.at or extra.at,
                    )
        raw_exceptions = exceptions
        if raw_exceptions is None:
            raw_exceptions = exception
        if raw_exceptions is None:
            exception_items: tuple[AddressException, ...] = ()
        else:
            exception_items = tuple(
                item for item in
                (_coerce_exception(value) for value in _tuple_items(raw_exceptions))
                if item is not None
            )
        addressee_text = _text(addressee)
        speaker_text = _text(speaker)
        usage_text = _text(usage)
        relation_text = _text(relation) or None
        relation_key_text = _text(relation_key) or None
        version_value = _version_label(version)
        if not id:
            id = _digest_id(
                "rule", _norm(speaker_text), _norm(addressee_text),
                _norm(usage_text), _norm_relation(relation_key_text or relation_text or ""),
                scope_value.key(),
            )
        _setattr(self, "id", _text(id))
        _setattr(self, "status", status_text)
        _setattr(self, "version", version_value)
        _setattr(self, "addressee", addressee_text or None)
        _setattr(self, "speaker", speaker_text or None)
        _setattr(self, "usage", usage_text or None)
        _setattr(self, "scope", scope_value)
        _setattr(self, "rendering", rendering_text)
        _setattr(self, "exceptions", exception_items)
        _setattr(self, "source_segment", source_segment)
        _setattr(self, "relation", relation_text)
        _setattr(self, "relation_key", relation_key_text)

    @property
    def object(self) -> Optional[str]:
        return self.addressee

    @property
    def target(self) -> Optional[str]:
        return self.addressee

    @property
    def form(self) -> str:
        return self.rendering

    @property
    def translation(self) -> str:
        return self.rendering

    @property
    def segment(self) -> Any:
        return self.source_segment

    def relation_keys(self) -> frozenset[str]:
        return frozenset(
            key for key in (
                _norm_relation(self.relation),
                _norm_relation(self.relation_key),
            ) if key
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "status": self.status,
            "version": self.version,
            "addressee": self.addressee,
            "speaker": self.speaker,
            "usage": self.usage,
            "scope": self.scope.to_dict(),
            "rendering": self.rendering,
            "exceptions": [item.to_dict() for item in self.exceptions],
            "source_segment": self.source_segment,
            "relation": self.relation,
            "relation_key": self.relation_key,
        }


@dataclass(frozen=True, init=False)
class HardConstraint:
    """Hard production constraint that an address rule must not contradict."""

    id: str
    status: str
    version: Any
    speaker: Optional[str]
    addressee: Optional[str]
    usage: Optional[str]
    relation: Optional[str]
    scope: RuleScope
    rendering: Optional[str]
    forbidden: tuple[str, ...]
    exceptions: tuple[AddressException, ...]
    source_segment: Any
    reason: str

    def __init__(
        self,
        *,
        rendering: Any = None,
        forbidden: Any = None,
        speaker: Any = None,
        addressee: Any = None,
        usage: Any = None,
        relation: Any = None,
        scope: Any = None,
        status: Any = None,
        version: Any = 1,
        exceptions: Any = None,
        source_segment: Any = None,
        reason: Any = "",
        id: Any = None,
        form: Any = None,
        required_rendering: Any = None,
        required_form: Any = None,
        forbidden_rendering: Any = None,
        object: Any = None,
        target: Any = None,
        **scope_kwargs: Any,
    ) -> None:
        if rendering is None:
            rendering = next((item for item in (
                form, required_rendering, required_form) if item is not None), None)
        if forbidden is None:
            forbidden = forbidden_rendering
        if addressee is None:
            addressee = object if object is not None else target
        rendering_text = _text(rendering)
        forbidden_items = tuple(
            item for item in (_text(value) for value in _tuple_items(forbidden)) if item)
        if not rendering_text and not forbidden_items:
            raise ValueError(
                "HardConstraint requires rendering or forbidden form(s)")
        status_text = _status(status, default="approved")
        scope_value = RuleScope.coerce(scope) if scope is not None \
            else _scope_from_direct_kwargs(scope_kwargs)
        exception_items = tuple(
            item for item in
            (_coerce_exception(value) for value in _tuple_items(exceptions))
            if item is not None
        )
        if not id:
            id = _digest_id(
                "hard", _norm(speaker), _norm(addressee), _norm(usage),
                _norm_relation(relation or ""), scope_value.key(),
            )
        _setattr(self, "id", _text(id))
        _setattr(self, "status", status_text)
        _setattr(self, "version", _version_label(version))
        _setattr(self, "speaker", _text(speaker) or None)
        _setattr(self, "addressee", _text(addressee) or None)
        _setattr(self, "usage", _text(usage) or None)
        _setattr(self, "relation", _text(relation) or None)
        _setattr(self, "scope", scope_value)
        _setattr(self, "rendering", rendering_text or None)
        _setattr(self, "forbidden", forbidden_items)
        _setattr(self, "exceptions", exception_items)
        _setattr(self, "source_segment", source_segment)
        _setattr(self, "reason", _text(reason))

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "status": self.status,
            "version": self.version,
            "speaker": self.speaker,
            "addressee": self.addressee,
            "usage": self.usage,
            "relation": self.relation,
            "scope": self.scope.to_dict(),
            "rendering": self.rendering,
            "forbidden": list(self.forbidden),
            "exceptions": [item.to_dict() for item in self.exceptions],
            "source_segment": self.source_segment,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class RuleSet:
    """In-memory collection of address rules, relation facts and hard constraints."""

    rules: tuple[AddressRule, ...] = ()
    relations: tuple[RelationFact, ...] = ()
    hard_constraints: tuple[HardConstraint, ...] = ()

    def __init__(
        self,
        rules: Any = (),
        relations: Any = (),
        hard_constraints: Any = (),
    ) -> None:
        _setattr(self, "rules", tuple(rules or ()))
        _setattr(self, "relations", tuple(relations or ()))
        _setattr(self, "hard_constraints", tuple(hard_constraints or ()))


def _is_rule_mapping(value: Mapping[str, Any]) -> bool:
    kind = _text(_first(value, "kind", "type", "entry_type", "object_type")).casefold()
    if kind in {"address_rule", "addressrule", "rule"}:
        return True
    if kind in {"relation", "relation_fact", "relationfact", "fact"}:
        return False
    if kind in {"hard_constraint", "hardconstraint", "constraint"}:
        return False
    if _has_key(value, "forbidden", "forbidden_rendering", "required_rendering",
                "required_form"):
        return False
    return _has_key(value, "rendering", "form", "translation", "target_form") \
        and not (_has_key(value, "subject", "person_a") and _has_key(value, "object", "person_b"))


def _is_relation_mapping(value: Mapping[str, Any]) -> bool:
    kind = _text(_first(value, "kind", "type", "entry_type", "object_type")).casefold()
    if kind in {"relation", "relation_fact", "relationfact", "fact"}:
        return True
    return _has_key(value, "subject", "person_a") and _has_key(value, "object", "person_b") \
        and not _has_key(value, "rendering", "form", "translation")


def _mapping_to_relation(value: Mapping[str, Any]) -> RelationFact:
    return RelationFact(
        subject=_first(value, "subject", "person_a", "a"),
        object=_first(value, "object", "person_b", "b"),
        relation=_first(value, "relation", "relation_type"),
        relation_key=_first(value, "relation_key"),
        status=value.get("status"),
        version=value.get("version", 1),
        scope=value.get("scope"),
        segment=_first(value, "segment", "source_segment", "evidence_segment"),
        quote=_first(value, "quote", "evidence") or "",
        hard=bool(value.get("hard", False)),
        id=value.get("id"),
    )


def _mapping_to_rule(value: Mapping[str, Any]) -> AddressRule:
    scope_value = value.get("scope")
    kwargs: dict[str, Any] = {
        "addressee": _first(value, "addressee", "object", "target", "person"),
        "speaker": _first(value, "speaker", "from_speaker"),
        "usage": _first(value, "usage", "use"),
        "scope": scope_value,
        "rendering": _first(value, "rendering", "form", "translation", "address_form",
                            "target_form", "value"),
        "status": value.get("status"),
        "version": value.get("version", 1),
        "exceptions": value.get("exceptions", value.get("exception")),
        "source_segment": _first(value, "source_segment", "segment", "evidence_segment"),
        "relation": _first(value, "relation", "relation_type"),
        "relation_key": value.get("relation_key"),
        "id": value.get("id"),
        "approved": value.get("approved"),
    }
    scope_keys = (
        "chapter", "chapter_start", "chapter_end", "chapters", "from_chapter",
        "through_chapter", "paragraph", "paragraph_start", "paragraph_end",
        "paragraphs", "segment_index", "segments", "segment_start", "segment_end",
        "occurrence", "at", "position", "book",
    )
    for key in scope_keys:
        if key in value and value[key] is not None:
            if key == "segment_index":
                kwargs["query_segment_index"] = value[key]
            else:
                kwargs[key] = value[key]
    if "query_segment_index" in kwargs:
        segment_index = kwargs.pop("query_segment_index")
        if scope_value is None and "segment" not in kwargs:
            kwargs["segment"] = segment_index
    return AddressRule(**{key: val for key, val in kwargs.items() if val is not None or key in
                          ("exceptions", "version", "rendering", "scope")})


def _mapping_to_hard(value: Mapping[str, Any]) -> HardConstraint:
    kwargs: dict[str, Any] = {
        "rendering": _first(value, "rendering", "form", "required_rendering", "required_form"),
        "forbidden": _first(value, "forbidden", "forbidden_rendering",
                            "forbidden_forms", "disallowed"),
        "speaker": _first(value, "speaker", "from_speaker"),
        "addressee": _first(value, "addressee", "object", "target", "person"),
        "usage": _first(value, "usage", "use"),
        "relation": value.get("relation"),
        "scope": value.get("scope"),
        "status": value.get("status"),
        "version": value.get("version", 1),
        "exceptions": value.get("exceptions"),
        "source_segment": _first(value, "source_segment", "segment"),
        "reason": value.get("reason", ""),
        "id": value.get("id"),
    }
    for key in (
        "chapter", "chapter_start", "chapter_end", "chapters", "from_chapter",
        "through_chapter", "paragraph", "paragraph_start", "paragraph_end",
        "paragraphs", "segment", "segments", "occurrence", "at", "position", "book",
    ):
        if key in value and value[key] is not None:
            kwargs[key] = value[key]
    return HardConstraint(**{
        key: val for key, val in kwargs.items()
        if val is not None or key in ("scope", "version", "forbidden", "exceptions")
    })


def _coerce_rule_set(value: Any) -> RuleSet:
    if value is None:
        return RuleSet()
    if isinstance(value, RuleSet):
        return value
    if isinstance(value, AddressRule):
        return RuleSet(rules=(value,))
    if isinstance(value, RelationFact):
        return RuleSet(relations=(value,))
    if isinstance(value, HardConstraint):
        return RuleSet(hard_constraints=(value,))
    if isinstance(value, Mapping):
        if _has_key(value, "rules", "address_rules", "relations", "relation_facts",
                    "hard_constraints", "constraints"):
            rules = []
            relations = []
            hard = []
            for item in _tuple_items(_first(value, "rules", "address_rules")):
                coerced = _coerce_rule_set(item)
                rules.extend(coerced.rules)
                relations.extend(coerced.relations)
                hard.extend(coerced.hard_constraints)
            for item in _tuple_items(_first(value, "relations", "relation_facts")):
                if isinstance(item, RelationFact):
                    relations.append(item)
                elif isinstance(item, Mapping):
                    relations.append(_mapping_to_relation(item))
                elif item is not None:
                    raise TypeError(f"unsupported relation fact: {item!r}")
            for item in _tuple_items(_first(value, "hard_constraints", "constraints")):
                if isinstance(item, HardConstraint):
                    hard.append(item)
                elif isinstance(item, Mapping):
                    hard.append(_mapping_to_hard(item))
                elif item is not None:
                    raise TypeError(f"unsupported hard constraint: {item!r}")
            return RuleSet(tuple(rules), tuple(relations), tuple(hard))
        if _is_rule_mapping(value):
            return RuleSet(rules=(_mapping_to_rule(value),))
        if _is_relation_mapping(value):
            return RuleSet(relations=(_mapping_to_relation(value),))
        return RuleSet(hard_constraints=(_mapping_to_hard(value),))
    if isinstance(value, Iterable) and not isinstance(value, (str, bytes)):
        rules = []
        relations = []
        hard = []
        for item in value:
            coerced = _coerce_rule_set(item)
            rules.extend(coerced.rules)
            relations.extend(coerced.relations)
            hard.extend(coerced.hard_constraints)
        return RuleSet(tuple(rules), tuple(relations), tuple(hard))
    raise TypeError(f"unsupported rules collection: {value!r}")


def _latest_versions(items: Iterable[Any]) -> list[Any]:
    groups: dict[str, list[Any]] = {}
    for item in items:
        item_id = _text(getattr(item, "id", "")) or _digest_id("item", repr(item))
        groups.setdefault(item_id, []).append(item)
    selected: list[Any] = []
    for item_id in sorted(groups):
        group = groups[item_id]
        top_version = max(group, key=lambda item: _version_key(getattr(item, "version", 1)))
        top_key = _version_key(getattr(top_version, "version", 1))
        selected.extend(item for item in group
                        if _version_key(getattr(item, "version", 1)) == top_key)
    return selected


_MATCH = "match"
_NO = "no"
_UNKNOWN = "unknown"
_MISSING = "missing"


def _role_condition(rule_value: Any, query_norm: str) -> str:
    if rule_value is None:
        return _MISSING
    if not _text(rule_value):
        return _MISSING
    if _is_unknown_role(rule_value):
        return _MISSING
    if _is_wildcard(rule_value):
        return _MATCH
    return _MATCH if _norm(rule_value) == query_norm else _NO


def _usage_condition(rule_value: Any, query_norm: str) -> str:
    if rule_value is None or not _text(rule_value):
        return _MISSING
    if _is_wildcard(rule_value):
        return _MATCH
    return _MATCH if _norm(rule_value) == query_norm else _NO


def _constraint_role_condition(value: Any, query_norm: str) -> bool:
    if value is None or not _text(value) or _is_wildcard(value):
        return True
    return _norm(value) == query_norm


def _range_contains(value: Any, start: Any, end: Any,
                    items: tuple[Any, ...]) -> str:
    if items:
        if value is None:
            return _UNKNOWN
        return _MATCH if value in items else _NO
    if start is None and end is None:
        return _MATCH
    if value is None:
        return _UNKNOWN
    try:
        if start is not None and value < start:
            return _NO
        if end is not None and value > end:
            return _NO
    except TypeError:
        if start is not None and value != start:
            return _NO
        if end is not None and value != end:
            return _NO
    return _MATCH


def _scope_match(scope: Optional[RuleScope], pos: SegmentPos) -> str:
    if scope is None:
        return _MATCH
    unknown = False
    def combine(current: str, result: str) -> str:
        nonlocal unknown
        if current == _NO or result == _NO:
            return _NO
        if result == _UNKNOWN:
            unknown = True
        return _MATCH if not unknown else _UNKNOWN

    result = _MATCH
    if scope.at is not None:
        for field in ("chapter", "paragraph", "occurrence"):
            required = getattr(scope.at, field)
            if required is None:
                continue
            actual = getattr(pos, field)
            if actual is None:
                result = combine(result, _UNKNOWN)
            elif actual != required:
                return _NO
    chapter_result = _range_contains(
        pos.chapter, scope.chapter_start, scope.chapter_end, scope.chapters)
    result = combine(result, chapter_result)
    paragraph_value = pos.paragraph
    paragraph_result = _range_contains(
        paragraph_value, scope.paragraph_start, scope.paragraph_end,
        scope.paragraphs)
    result = combine(result, paragraph_result)
    if scope.occurrence is not None:
        if pos.occurrence is None:
            result = combine(result, _UNKNOWN)
        elif pos.occurrence != scope.occurrence:
            return _NO
    return result


def _rule_level(rule: AddressRule) -> str:
    scope = rule.scope
    if scope.has_occurrence_bounds():
        return "occurrence"
    if scope.has_paragraph_bounds():
        return "paragraph"
    if rule.relation or rule.relation_key:
        return "relation_scope"
    if scope.has_chapter_bounds():
        return "chapter"
    return "book"


def _fact_pair_matches(fact: RelationFact, speaker_norm: str,
                       addressee_norm: str) -> bool:
    return bool(fact.subject and fact.object
                and _norm(fact.subject) == speaker_norm
                and _norm(fact.object) == addressee_norm)


def _relation_condition(
    rule_relation_keys: frozenset[str],
    facts: tuple[RelationFact, ...],
    speaker_norm: str,
    addressee_norm: str,
    pos: SegmentPos,
) -> tuple[str, list[RelationFact]]:
    if not rule_relation_keys:
        return _MATCH, []
    approved_pair: list[RelationFact] = []
    uncertain_scope = False
    proposed_pair: list[RelationFact] = []
    for fact in facts:
        if not _fact_pair_matches(fact, speaker_norm, addressee_norm):
            continue
        if fact.scope is not None:
            scope_result = _scope_match(fact.scope, pos)
            if scope_result == _NO:
                continue
            if scope_result == _UNKNOWN:
                uncertain_scope = True
        if fact.status == "approved":
            approved_pair.append(fact)
        else:
            proposed_pair.append(fact)
    matched = [fact for fact in approved_pair
               if rule_relation_keys & fact.relation_keys()]
    if matched:
        return _MATCH, matched
    if uncertain_scope:
        return _UNKNOWN, []
    if approved_pair:
        return _NO, approved_pair
    if proposed_pair:
        return _MISSING, proposed_pair
    return _MISSING, []


def _exception_matches(
    exception: AddressException,
    speaker_norm: str,
    addressee_norm: str,
    usage_norm: str,
    facts: tuple[RelationFact, ...],
    pos: SegmentPos,
) -> str:
    if exception.literal:
        literal = _norm(exception.literal)
        if literal not in _WILDCARD_TOKENS and literal not in {
                speaker_norm, addressee_norm, usage_norm}:
            return _NO
    unknown = False
    if exception.speaker is not None and not _is_wildcard(exception.speaker):
        if _norm(exception.speaker) != speaker_norm:
            return _NO
    if exception.addressee is not None and not _is_wildcard(exception.addressee):
        if _norm(exception.addressee) != addressee_norm:
            return _NO
    if exception.usage is not None and not _is_wildcard(exception.usage):
        if _norm(exception.usage) != usage_norm:
            return _NO
    if exception.relation:
        rel = frozenset({_norm_relation(exception.relation)})
        rel_result, _ = _relation_condition(
            rel, facts, speaker_norm, addressee_norm, pos)
        if rel_result == _NO:
            return _NO
        if rel_result != _MATCH:
            unknown = True
    if exception.scope is not None:
        scope_result = _scope_match(exception.scope, pos)
        if scope_result == _NO:
            return _NO
        if scope_result == _UNKNOWN:
            unknown = True
    if unknown:
        return _UNKNOWN
    return _MATCH


def _evaluate_exceptions(
    rule: AddressRule,
    speaker_norm: str,
    addressee_norm: str,
    usage_norm: str,
    facts: tuple[RelationFact, ...],
    pos: SegmentPos,
) -> tuple[str, Optional[str], Optional[AddressException], list[AddressException]]:
    """Return (state, rendering_override, applied_exception, matched_exceptions)."""
    if not rule.exceptions:
        return _MATCH, None, None, []
    matched: list[AddressException] = []
    unknown = False
    for exception in rule.exceptions:
        result = _exception_matches(
            exception, speaker_norm, addressee_norm, usage_norm, facts, pos)
        if result == _NO:
            continue
        if result == _UNKNOWN:
            unknown = True
            continue
        matched.append(exception)
    if unknown:
        return _UNKNOWN, None, None, matched
    if not matched:
        return _MATCH, None, None, []
    renderings = [item for item in matched if item.rendering]
    distinct = {_text(item.rendering) for item in renderings}
    if len(distinct) > 1:
        return _UNKNOWN, None, None, matched
    if renderings:
        chosen = renderings[0]
        return _MATCH, chosen.rendering, chosen, matched
    # A matching exception without an alternate rendering excludes the rule.
    return _NO, None, matched[0], matched


def _rule_meta(rule: AddressRule, *, level: str, rendering: str,
               exception: Optional[AddressException] = None,
               facts: Iterable[RelationFact] = ()) -> dict[str, Any]:
    return {
        "id": rule.id,
        "status": rule.status,
        "version": rule.version,
        "speaker": rule.speaker,
        "addressee": rule.addressee,
        "usage": rule.usage,
        "scope_level": level,
        "scope": rule.scope.to_dict(),
        "rendering": rendering,
        "relation": rule.relation or rule.relation_key,
        "source_segment": rule.source_segment,
        "exception": exception.to_dict() if exception is not None else None,
        "relation_facts": [fact.id for fact in facts],
    }


def _evaluate_rules(
    rules: Iterable[AddressRule],
    facts: tuple[RelationFact, ...],
    speaker_norm: str,
    addressee_norm: str,
    usage_norm: str,
    pos: SegmentPos,
    *,
    production: bool,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    matches: list[dict[str, Any]] = []
    uncertain: list[dict[str, Any]] = []
    for rule in rules:
        level = _rule_level(rule)
        speaker_result = _role_condition(rule.speaker, speaker_norm)
        if speaker_result == _NO:
            continue
        addressee_result = _role_condition(rule.addressee, addressee_norm)
        if addressee_result == _NO:
            continue
        usage_result = _usage_condition(rule.usage, usage_norm)
        if usage_result == _NO:
            continue
        scope_result = _scope_match(rule.scope, pos)
        if scope_result == _NO:
            continue
        relation_keys = rule.relation_keys()
        relation_result, matched_facts = _relation_condition(
            relation_keys, facts, speaker_norm, addressee_norm, pos)
        if relation_result == _NO:
            continue
        missing: list[str] = []
        if speaker_result == _MISSING:
            missing.append("speaker")
        if addressee_result == _MISSING:
            missing.append("addressee")
        if usage_result == _MISSING:
            missing.append("usage")
        if scope_result == _UNKNOWN:
            missing.append("position")
        if relation_result == _MISSING:
            missing.append("relation")
        elif relation_result == _UNKNOWN:
            missing.append("position")
        if missing:
            reason = "missing_key_role" if any(
                item in missing for item in ("speaker", "addressee", "usage")) \
                else "missing_relation" if "relation" in missing else "unknown_position"
            uncertain.append({
                "rule": rule, "level": level, "missing": missing, "reason": reason,
                "facts": matched_facts,
            })
            continue
        exception_state, override, exception, matched_exceptions = _evaluate_exceptions(
            rule, speaker_norm, addressee_norm, usage_norm, facts, pos)
        if exception_state == _NO:
            continue
        if exception_state == _UNKNOWN:
            uncertain.append({
                "rule": rule, "level": level, "missing": ["exception"],
                "reason": "exception_conflict", "facts": matched_facts,
                "exceptions": [item.to_dict() for item in matched_exceptions],
            })
            continue
        rendering = override if override is not None else rule.rendering
        matches.append({
            "rule": rule, "level": level, "rendering": rendering,
            "exception": exception, "facts": matched_facts,
            "meta": _rule_meta(rule, level=level, rendering=rendering,
                               exception=exception, facts=matched_facts),
        })
    if not production:
        # Proposed rules are reported only as proposals; callers never build a
        # production constraint from these matches.
        return matches, uncertain
    return matches, uncertain


def _constraint_meta(constraint: HardConstraint) -> dict[str, Any]:
    return constraint.to_dict()


def _hard_constraint_evaluation(
    hard_constraints: Iterable[HardConstraint],
    winner_rendering: str,
    speaker_norm: str,
    addressee_norm: str,
    usage_norm: str,
    facts: tuple[RelationFact, ...],
    pos: SegmentPos,
) -> tuple[list[HardConstraint], Optional[HardConstraint], bool]:
    """Return (applicable, conflicting, uncertain)."""
    applicable: list[HardConstraint] = []
    conflicting: Optional[HardConstraint] = None
    uncertain = False
    for constraint in hard_constraints:
        if constraint.status != "approved":
            continue
        if not _constraint_role_condition(constraint.speaker, speaker_norm):
            continue
        if not _constraint_role_condition(constraint.addressee, addressee_norm):
            continue
        if not _constraint_role_condition(constraint.usage, usage_norm):
            continue
        if constraint.relation:
            rel_result, _ = _relation_condition(
                frozenset({_norm_relation(constraint.relation)}), facts,
                speaker_norm, addressee_norm, pos)
            if rel_result == _NO:
                continue
            if rel_result != _MATCH:
                uncertain = True
                continue
        scope_result = _scope_match(constraint.scope, pos)
        if scope_result == _NO:
            continue
        if scope_result == _UNKNOWN:
            uncertain = True
            continue
        excluded = False
        exception_unknown = False
        for exception in constraint.exceptions:
            result = _exception_matches(
                exception, speaker_norm, addressee_norm, usage_norm, facts, pos)
            if result == _NO:
                continue
            if result == _UNKNOWN:
                exception_unknown = True
                continue
            excluded = True
            break
        if exception_unknown:
            uncertain = True
            continue
        if excluded:
            continue
        applicable.append(constraint)
        required = _text(constraint.rendering)
        if required and _text(winner_rendering) != required:
            conflicting = constraint
        elif any(_text(winner_rendering) == _text(form)
                 for form in constraint.forbidden):
            conflicting = constraint
    return applicable, conflicting, uncertain


@dataclass(frozen=True)
class Resolution:
    """Pure decision returned by :func:`resolve`.

    ``rendering``/``production_constraint`` only ever describe approved
    production rules; proposed rules appear solely in ``proposed_rules``.
    """

    status: str
    rendering: Optional[str] = None
    rule_id: Optional[str] = None
    version: Any = None
    scope_level: Optional[str] = None
    source_segment: Any = None
    evidence_segments: tuple[Any, ...] = ()
    reason: str = ""
    message: str = ""
    candidates: tuple[dict[str, Any], ...] = ()
    proposed_rules: tuple[dict[str, Any], ...] = ()
    conflicts: tuple[dict[str, Any], ...] = ()
    hard_constraints: tuple[dict[str, Any], ...] = ()
    relation_facts: tuple[dict[str, Any], ...] = ()
    exception: Optional[dict[str, Any]] = None
    production_constraint: Optional[dict[str, Any]] = None

    @property
    def needs_review(self) -> bool:
        return self.status == "needs_review"

    @property
    def resolved(self) -> bool:
        return self.status == "resolved"

    @property
    def form(self) -> Optional[str]:
        return self.rendering

    @property
    def target_form(self) -> Optional[str]:
        return self.rendering

    def __getitem__(self, key: str) -> Any:
        return self.to_dict()[key]

    def get(self, key: str, default: Any = None) -> Any:
        return self.to_dict().get(key, default)

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "rendering": self.rendering,
            "rule_id": self.rule_id,
            "version": self.version,
            "scope_level": self.scope_level,
            "source_segment": self.source_segment,
            "evidence_segments": list(self.evidence_segments),
            "reason": self.reason,
            "message": self.message,
            "candidates": list(self.candidates),
            "proposed_rules": list(self.proposed_rules),
            "conflicts": list(self.conflicts),
            "hard_constraints": list(self.hard_constraints),
            "relation_facts": list(self.relation_facts),
            "exception": self.exception,
            "production_constraint": self.production_constraint,
        }


def _proposed_meta(matches: list[dict[str, Any]]) -> tuple[dict[str, Any], ...]:
    return tuple(sorted((item["meta"] for item in matches),
                        key=lambda meta: (str(meta.get("id")), str(meta.get("version")),
                                          str(meta.get("rendering")))))


def _review(reason: str, message: str, *,
            candidates: Iterable[dict[str, Any]] = (),
            proposed: tuple[dict[str, Any], ...] = (),
            conflicts: Iterable[dict[str, Any]] = (),
            hard_constraints: Iterable[dict[str, Any]] = (),
            relation_facts: Iterable[dict[str, Any]] = (),
            scope_level: Optional[str] = None) -> Resolution:
    return Resolution(
        status="needs_review",
        rendering=None,
        reason=reason,
        message=message,
        candidates=tuple(candidates),
        proposed_rules=proposed,
        conflicts=tuple(conflicts),
        hard_constraints=tuple(hard_constraints),
        relation_facts=tuple(relation_facts),
        scope_level=scope_level,
        production_constraint=None,
    )


def resolve(
    rules: Any,
    speaker: Any,
    addressee: Any,
    usage: Any,
    segment_pos: Any,
) -> Resolution:
    """Resolve one directional form-of-address decision.

    ``rules`` may be a :class:`RuleSet`, a mapping with ``rules`` /
    ``relations`` / ``hard_constraints`` keys, or an iterable mixing
    :class:`AddressRule`, :class:`RelationFact` and :class:`HardConstraint`
    instances.
    """
    rule_set = _coerce_rule_set(rules)
    pos = SegmentPos.coerce(segment_pos)
    if _is_unknown_role(speaker):
        return _review("missing_speaker",
                       "说话人未知或缺失，不能套用宽泛称谓默认规则。")
    if _is_unknown_role(addressee):
        return _review("missing_addressee",
                       "称谓对象未知或缺失，不能套用宽泛称谓默认规则。")
    if usage is None or not _text(usage):
        return _review("missing_usage", "用法未知或缺失，不能套用宽泛称谓默认规则。")
    speaker_norm = _norm(speaker)
    addressee_norm = _norm(addressee)
    usage_norm = _norm(usage)

    approved_rules = _latest_versions(
        rule for rule in rule_set.rules if rule.status == "approved")
    proposed_rules = _latest_versions(
        rule for rule in rule_set.rules if rule.status == "proposed")
    approved_facts = _latest_versions(
        fact for fact in rule_set.relations if fact.status == "approved")
    proposed_facts = _latest_versions(
        fact for fact in rule_set.relations if fact.status == "proposed")
    all_facts = tuple(approved_facts) + tuple(proposed_facts)
    approved_constraints = _latest_versions(
        constraint for constraint in rule_set.hard_constraints
        if constraint.status == "approved")

    approved_matches, approved_uncertain = _evaluate_rules(
        approved_rules, all_facts, speaker_norm, addressee_norm, usage_norm, pos,
        production=True)
    proposed_matches, _ = _evaluate_rules(
        proposed_rules, all_facts, speaker_norm, addressee_norm, usage_norm, pos,
        production=False)
    proposed_meta = _proposed_meta(proposed_matches)

    best_priority: Optional[int] = None
    if approved_matches:
        best_priority = min(_SCOPE_PRIORITY[item["level"]] for item in approved_matches)
    relevant_uncertain = [
        item for item in approved_uncertain
        if best_priority is None or _SCOPE_PRIORITY[item["level"]] <= best_priority
    ]
    if relevant_uncertain:
        reason_order = ("missing_key_role", "exception_conflict",
                        "missing_relation", "unknown_position")
        relevant_uncertain.sort(key=lambda item: (
            _SCOPE_PRIORITY[item["level"]],
            reason_order.index(item["reason"]) if item["reason"] in reason_order
            else len(reason_order),
            str(item["rule"].id),
        ))
        chosen = relevant_uncertain[0]
        reason = chosen["reason"]
        message = {
            "missing_key_role": "规则或上下文缺失关键角色，不能套用宽泛默认。",
            "exception_conflict": "例外条件冲突或无法判定，需要人工复核。",
            "missing_relation": "规则依赖的关系事实尚未批准或缺失，需要人工复核。",
            "unknown_position": "规则范围所需的位置信息缺失，不能套用宽泛默认。",
        }[reason]
        return _review(
            reason, message,
            candidates=(item["meta"] for item in approved_matches),
            proposed=proposed_meta,
            conflicts=tuple([
                {
                    "reason": reason,
                    "rule": item["rule"].to_dict(),
                    "missing": item["missing"],
                    "exceptions": item.get("exceptions", []),
                } for item in relevant_uncertain
            ]),
            hard_constraints=(_constraint_meta(item) for item in approved_constraints),
            relation_facts=(fact.to_dict() for fact in all_facts),
            scope_level=chosen["level"],
        )

    if not approved_matches:
        if proposed_matches:
            return _review(
                "no_approved_rule",
                "只有未批准（proposed）规则匹配，未批准规则不能进入生产约束。",
                proposed=proposed_meta,
                relation_facts=(fact.to_dict() for fact in all_facts),
            )
        return _review(
            "no_matching_rule",
            "没有匹配的已批准称谓规则。",
            proposed=proposed_meta,
            relation_facts=(fact.to_dict() for fact in all_facts),
        )

    winning_level = min(
        (item["level"] for item in approved_matches),
        key=lambda level: _SCOPE_PRIORITY[level],
    )
    winning = [item for item in approved_matches if item["level"] == winning_level]
    distinct_renderings = sorted({_text(item["rendering"]) for item in winning})
    if len(distinct_renderings) > 1:
        conflicts = tuple(
            item["meta"] for item in sorted(
                winning,
                key=lambda entry: (
                    str(entry["rule"].id),
                    str(entry["rule"].version),
                    str(entry["meta"]["rendering"]),
                ),
            )
        )
        return _review(
            "same_level_conflict",
            f"{winning_level} 同级已批准规则给出不同译法："
            + " / ".join(distinct_renderings),
            candidates=conflicts,
            proposed=proposed_meta,
            conflicts=conflicts,
            hard_constraints=(_constraint_meta(item) for item in approved_constraints),
            relation_facts=(fact.to_dict() for fact in all_facts),
            scope_level=winning_level,
        )

    winning_sorted = sorted(
        winning,
        key=lambda entry: (str(entry["rule"].id), str(entry["rule"].version)),
    )
    winning_sorted.sort(
        key=lambda entry: _version_key(entry["rule"].version), reverse=True)
    chosen = winning_sorted[0]
    rule: AddressRule = chosen["rule"]
    rendering = chosen["rendering"]
    exceptions_meta = tuple(
        item["meta"] for item in winning_sorted)
    applicable_constraints, conflicting, constraint_uncertain = \
        _hard_constraint_evaluation(
            approved_constraints, rendering, speaker_norm, addressee_norm,
            usage_norm, all_facts, pos)
    hard_meta = tuple(_constraint_meta(item) for item in applicable_constraints)

    hard_relation_conflict = None
    if rule.relation_keys():
        for fact in approved_facts:
            if not fact.hard or not _fact_pair_matches(
                    fact, speaker_norm, addressee_norm):
                continue
            if fact.scope is not None and _scope_match(fact.scope, pos) == _NO:
                continue
            if not (rule.relation_keys() & fact.relation_keys()):
                hard_relation_conflict = fact.to_dict()
                break
    if conflicting is not None or hard_relation_conflict is not None:
        conflict_rows = []
        if conflicting is not None:
            conflict_rows.append(_constraint_meta(conflicting))
        if hard_relation_conflict is not None:
            conflict_rows.append(hard_relation_conflict)
        return _review(
            "hard_constraint_conflict",
            "已批准称谓规则与硬约束冲突，需要人工复核。",
            candidates=exceptions_meta,
            proposed=proposed_meta,
            conflicts=conflict_rows,
            hard_constraints=hard_meta,
            relation_facts=(fact.to_dict() for fact in all_facts),
            scope_level=winning_level,
        )
    if constraint_uncertain:
        return _review(
            "unknown_position",
            "硬约束的适用范围无法确定，需要人工复核。",
            candidates=exceptions_meta,
            proposed=proposed_meta,
            hard_constraints=hard_meta,
            relation_facts=(fact.to_dict() for fact in all_facts),
            scope_level=winning_level,
        )

    evidence_segments: list[Any] = []
    if rule.source_segment is not None:
        evidence_segments.append(rule.source_segment)
    for fact in chosen.get("facts") or ():
        if fact.segment is not None and fact.segment not in evidence_segments:
            evidence_segments.append(fact.segment)
    for constraint in applicable_constraints:
        if constraint.source_segment is not None \
                and constraint.source_segment not in evidence_segments:
            evidence_segments.append(constraint.source_segment)
    exception_meta = chosen["meta"].get("exception")
    production_constraint = {
        "rendering": rendering,
        "rule_id": rule.id,
        "version": rule.version,
        "status": "approved",
        "scope_level": winning_level,
        "source_segment": rule.source_segment,
        "speaker": rule.speaker,
        "addressee": rule.addressee,
        "usage": rule.usage,
        "relation": rule.relation or rule.relation_key,
        "exception": exception_meta,
        "evidence_segments": evidence_segments,
    }
    return Resolution(
        status="resolved",
        rendering=rendering,
        rule_id=rule.id,
        version=rule.version,
        scope_level=winning_level,
        source_segment=rule.source_segment,
        evidence_segments=tuple(evidence_segments),
        reason="resolved",
        message="",
        candidates=exceptions_meta,
        proposed_rules=proposed_meta,
        hard_constraints=hard_meta,
        relation_facts=tuple(fact.to_dict() for fact in chosen.get("facts") or ()),
        exception=exception_meta,
        production_constraint=production_constraint,
    )
