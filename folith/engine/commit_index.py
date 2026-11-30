"""Incremental indexes and read-only views for the translation commit path.

Why this module exists (issue #656, items 1 and 2)
--------------------------------------------------
The serial commit path and the review-input builder both used to re-derive the
same whole-document facts once per batch:

* ``_commit_batch`` rebuilt "findings for this segment" by scanning *all*
  accumulated findings for every pair in the batch -- ``O(batch x findings)``,
  i.e. ``O(N x F)`` over a document;
* ``_translation_evidence_index`` copied paragraphs, pairs and findings on every
  review / repair-shadow / blind-validation call, and ``TranslationEvidenceIndex``
  copied all three again in its own ``__init__`` -- ``O(N + F)`` per call, twice.

Nothing here changes *what* the pipeline computes.  Every class below is either

* an index that answers the exact same question the linear scan answered
  (:class:`FindingsBySegment`), or
* a read-only ``Sequence`` over the live lists that reproduces the very list the
  old code materialised (:class:`ParagraphsView`, :class:`PairsView`,
  :class:`FindingsView`).

The views exist so the caller can hand "the same sequence" to a consumer without
paying a full copy: they expose the *length captured at construction* plus live
element reads, which is precisely the snapshot a shallow ``list(...)`` copy gave
-- a list copy also shares the element dicts.

Blocking (``blocked_source_indexes``) is applied lazily in ``__getitem__``.  The
masking rules are copied verbatim from the code they replace, because the masked
values are what the reviewer sees.
"""
from __future__ import annotations

import threading
from typing import Any, Dict, Iterable, Iterator, List, Optional, Sequence

#: Keys the evidence index blanks when a segment is blocked by the source
#: quality gate.  Order is irrelevant; the set is the contract.
BLOCKED_PAIR_KEYS = (
    "source", "target", "initial_target", "accepted_target", "suggested_target",
)

SOURCE_QUALITY_GATE = "source_quality_gate"

#: ``segment_id`` wins over ``segment_index``; a present-but-``None``
#: ``segment_id`` does *not* fall back (that is what ``dict.get`` does).
KEY_MODE_FIRST = "first"
#: Either field may name the segment (``||`` of both equality tests).
KEY_MODE_ANY = "any"

_UNHASHABLE = object()


def finding_segment_key(finding: Any) -> tuple:
    """Reproduce ``finding.get("segment_id", finding.get("segment_index"))``.

    Returns ``(key, usable)``; ``usable`` is ``False`` when the key cannot be
    hashed and the record therefore has to be matched by equality.
    """
    if not isinstance(finding, dict):
        return _UNHASHABLE, False
    if "segment_id" in finding:
        value = finding.get("segment_id")
    else:
        value = finding.get("segment_index")
    try:
        hash(value)
    except TypeError:  # unhashable (a list/dict in a hand-written record)
        return _UNHASHABLE, False
    return value, True


def _hashable(value: Any) -> bool:
    try:
        hash(value)
    except TypeError:
        return False
    return True


def _matches_first(finding: Any, segment_id: Any) -> bool:
    if not isinstance(finding, dict):
        return False
    return finding.get("segment_id", finding.get("segment_index")) == segment_id


def _matches_any(finding: Any, segment_id: Any) -> bool:
    if not isinstance(finding, dict):
        return False
    return (finding.get("segment_index") == segment_id
            or finding.get("segment_id") == segment_id)


class FindingsBySegment:
    """Append-only ``segment id -> finding positions`` index over a live list.

    Two key modes exist because the two consumers in ``core.py`` genuinely ask
    different questions, and both have to keep their exact answer:

    * :data:`KEY_MODE_FIRST` -- ``f.get("segment_id", f.get("segment_index"))``
      (the commit path's TM-eligibility test);
    * :data:`KEY_MODE_ANY` -- ``segment_index == i or segment_id == i``
      (``TranslationEvidenceIndex.get_findings``).

    The list is indexed lazily: the first query indexes the whole current tail,
    later queries index only what was appended since.  ``O(1)`` per finding,
    ``O(1)`` per lookup.

    The index stores *positions*, not findings, so a query can be bounded to
    "the first ``upto`` entries" -- exactly the snapshot a ``list(findings)``
    copy taken at that moment would have contained, with no leak from later
    appends.  ``sync`` is lock-guarded because the review worker threads read
    the index while the commit thread appends.
    """

    __slots__ = ("_findings", "_mode", "_indexed", "_index", "_alt", "_other",
                 "_lock")

    def __init__(self, findings: Optional[List[Dict[str, Any]]] = None,
                 mode: str = KEY_MODE_FIRST):
        if mode not in (KEY_MODE_FIRST, KEY_MODE_ANY):
            raise ValueError(f"不支持的索引模式：{mode}")
        self._findings = findings if findings is not None else []
        self._mode = mode
        self._indexed = 0
        self._index: Dict[Any, List[int]] = {}
        # KEY_MODE_ANY indexes both fields; KEY_MODE_FIRST never uses these.
        self._alt: Dict[Any, List[int]] = {}
        self._other: List[int] = []
        self._lock = threading.Lock()

    # -- maintenance --------------------------------------------------
    def _reset(self) -> None:
        self._index = {}
        self._alt = {}
        self._other = []
        self._indexed = 0

    def sync(self) -> int:
        """Index whatever was appended since the last call; return the count."""
        with self._lock:
            return self._sync_locked()

    def _sync_locked(self) -> int:
        total = len(self._findings)
        if total < self._indexed:
            self._reset()
        added = 0
        for position in range(self._indexed, total):
            finding = self._findings[position]
            added += 1
            if self._mode == KEY_MODE_FIRST:
                key, usable = finding_segment_key(finding)
                if usable:
                    self._index.setdefault(key, []).append(position)
                elif isinstance(finding, dict):
                    self._other.append(position)
                continue
            if not isinstance(finding, dict):
                self._other.append(position)
                continue
            indexed_any = False
            for field, index in (("segment_index", self._index),
                                 ("segment_id", self._alt)):
                value = finding.get(field)
                if value is None or not _hashable(value):
                    continue
                index.setdefault(value, []).append(position)
                indexed_any = True
            if not indexed_any:
                self._other.append(position)
        self._indexed = total
        return added

    # -- queries ------------------------------------------------------
    def by_segment(self, segment_id: Any,
                   upto: Optional[int] = None) -> List[Dict[str, Any]]:
        """Findings for ``segment_id``, in list order.

        ``upto`` bounds the answer to the first ``upto`` entries.

        The index sync *and* the read happen under ``self._lock`` (#656 /
        CX-57): the commit thread appends while review workers read, and a
        lookup that ran outside the lock could see ``_index``/``_alt``
        half-updated relative to ``_indexed``.
        """
        with self._lock:
            self._sync_locked()
            findings = self._findings
            positions = self._positions(segment_id)
            if positions is None:
                # A selector no index can hold (unhashable): answer by equality.
                matcher = (_matches_any if self._mode == KEY_MODE_ANY
                           else _matches_first)
                positions = [position for position in range(self._indexed)
                             if matcher(findings[position], segment_id)]
            if upto is not None:
                positions = [position for position in positions
                             if position < upto]
            return [findings[position] for position in positions]

    def _positions(self, segment_id: Any) -> Optional[List[int]]:
        if self._other:
            matcher = _matches_any if self._mode == KEY_MODE_ANY else _matches_first
            return sorted({position for position in range(self._indexed)
                           if matcher(self._findings[position], segment_id)})
        try:
            primary = self._index.get(segment_id) or ()
        except TypeError:
            return None
        if self._mode != KEY_MODE_ANY:
            return list(primary)
        try:
            secondary = self._alt.get(segment_id) or ()
        except TypeError:
            return None
        if not secondary:
            return list(primary)
        return sorted(set(primary).union(secondary))

    def has_for_segment(self, segment_id: Any) -> bool:
        return bool(self.by_segment(segment_id))

    def __len__(self) -> int:
        return len(self._findings)


class KnownFormsIndex:
    """Casefolded "forms the project already knows", maintained incrementally.

    ``_commit_batch`` used to rebuild this set from four sources on every batch:
    the frozen glossary, the knowledge-candidate queue, the entity registry
    (source forms plus aliases) and the in-flight extractions.  The glossary is
    fixed for the whole stage, the candidate queue and the registry only grow
    (``knowledge.merge_extraction`` copies the queue and refines entries *by
    source key*, and ``EntityRegistry.observe`` appends records and never
    rewrites ``source_form``/``aliases``), so only the in-flight set has to be
    re-derived per batch.

    The object advertises ``normalized = True``: every member is already
    casefolded and non-empty, which lets ``knowledge.batch_knowledge_signals``
    use it as a membership container instead of re-copying it.
    """

    __slots__ = ("_static", "_grown", "_pending", "_candidates_len",
                 "_records_len")

    #: Tells ``batch_knowledge_signals`` the members are already normalized.
    normalized = True

    def __init__(self, glossary: Optional[Sequence[Dict[str, Any]]] = None):
        self._static = {
            str(entry.get("source") or "").casefold()
            for entry in (glossary or ()) if isinstance(entry, dict)}
        self._static.discard("")
        self._grown = set()
        self._pending = frozenset()
        self._candidates_len = 0
        self._records_len = 0

    def refresh_candidates(self, candidates: Sequence[Dict[str, Any]]) -> int:
        """Add the queue tail; returns how many new forms were indexed."""
        candidates = candidates or ()
        total = len(candidates)
        if total < self._candidates_len:
            # The queue was replaced by a shorter one: rebuild its contribution
            # rather than answer from a stale prefix.
            self._candidates_len = 0
            self._grown = set()
            self._records_len = 0
        added = 0
        for position in range(self._candidates_len, total):
            item = candidates[position]
            if not isinstance(item, dict):
                continue
            form = str(item.get("source")
                       or item.get("source_expression") or "").casefold()
            if form and form not in self._grown:
                self._grown.add(form)
                added += 1
        self._candidates_len = total
        return added

    def refresh_records(self, records: Sequence[Dict[str, Any]]) -> int:
        """Add the registry tail (source form plus aliases)."""
        records = records or ()
        total = len(records)
        if total < self._records_len:
            self._records_len = 0
            self._grown = set()
            self._candidates_len = 0
        added = 0
        for position in range(self._records_len, total):
            record = records[position]
            if not isinstance(record, dict):
                continue
            forms = [str(record.get("source_form") or "")]
            forms.extend(str(alias or "") for alias in record.get("aliases") or [])
            for form in forms:
                key = form.casefold()
                if key and key not in self._grown:
                    self._grown.add(key)
                    added += 1
        self._records_len = total
        return added

    def set_pending(self, forms: Iterable[str]) -> int:
        """Replace the in-flight extraction contribution."""
        self._pending = frozenset(form for form in forms if form)
        return len(self._pending)

    def __contains__(self, form: Any) -> bool:
        key = str(form or "").casefold()
        if not key:
            return False
        return (key in self._static or key in self._grown
                or key in self._pending)

    def __len__(self) -> int:
        return len(self._static) + len(self._grown) + len(self._pending)


class ParagraphsView(Sequence):
    """``paras`` with ``blocked_source_indexes`` masked to ``""``, no copy."""

    __slots__ = ("_paragraphs", "_blocked", "_len")

    def __init__(self, paragraphs: Optional[Sequence[str]] = None,
                 blocked: Optional[Iterable[int]] = None):
        self._paragraphs = paragraphs if paragraphs is not None else ()
        self._blocked = frozenset(blocked or ())
        self._len = len(self._paragraphs)

    def __len__(self) -> int:
        return self._len

    def __getitem__(self, index):
        if isinstance(index, slice):
            return [self[position] for position in range(*index.indices(self._len))]
        if index < 0:
            index += self._len
        if not 0 <= index < self._len:
            raise IndexError(index)
        if index in self._blocked:
            return ""
        return self._paragraphs[index]


class PairsView(Sequence):
    """``committed`` followed by ``batch``, with blocked indexes masked.

    ``len()`` is frozen at construction, exactly like the ``list(pairs) +
    list(batch_pairs)`` expression it replaces: appending to ``pairs`` later
    cannot grow a sequence a caller already holds.
    """

    __slots__ = ("_committed", "_batch", "_blocked", "_committed_len", "_len")

    def __init__(self, committed: Optional[Sequence[Dict[str, Any]]] = None,
                 batch: Optional[Sequence[Dict[str, Any]]] = None,
                 blocked: Optional[Iterable[int]] = None):
        self._committed = committed if committed is not None else ()
        self._batch = batch if batch is not None else ()
        self._blocked = frozenset(blocked or ())
        self._committed_len = len(self._committed)
        self._len = self._committed_len + len(self._batch)

    def __len__(self) -> int:
        return self._len

    def __getitem__(self, index):
        if isinstance(index, slice):
            return [self[position] for position in range(*index.indices(self._len))]
        if index < 0:
            index += self._len
        if not 0 <= index < self._len:
            raise IndexError(index)
        if index < self._committed_len:
            pair = self._committed[index]
        else:
            pair = self._batch[index - self._committed_len]
        if index in self._blocked and isinstance(pair, dict):
            masked = dict(pair)
            for key in BLOCKED_PAIR_KEYS:
                masked[key] = ""
            return masked
        return pair


class FindingsView(Sequence):
    """``findings`` minus source-quality findings for blocked segments.

    Same membership as the list comprehension it replaces, and the same
    snapshot: the number of findings visible is frozen at construction, so an
    append by another thread after the reviewer's input is built cannot leak
    into it.  Per-segment lookups go through :class:`FindingsBySegment` in
    :data:`KEY_MODE_ANY` -- the evidence index's own rule, which is not the
    commit path's -- and stay ``O(findings of that segment)``.
    """

    __slots__ = ("_source", "_index", "_blocked", "_count")

    def __init__(self, findings: Optional[List[Dict[str, Any]]] = None,
                 blocked: Optional[Iterable[int]] = None,
                 index: Optional["FindingsBySegment"] = None):
        self._source = findings if findings is not None else []
        self._index = index if index is not None else FindingsBySegment(
            self._source, mode=KEY_MODE_ANY)
        self._blocked = frozenset(blocked or ())
        self._count = len(self._source)

    def _hidden(self, finding: Any) -> bool:
        if not self._blocked or not isinstance(finding, dict):
            return False
        if finding.get("type") != SOURCE_QUALITY_GATE:
            return False
        segment_index = finding.get("segment_index")
        if isinstance(segment_index, bool) or not isinstance(segment_index, int):
            return False
        return segment_index in self._blocked

    def _visible(self) -> Iterator[Dict[str, Any]]:
        for position in range(self._count):
            finding = self._source[position]
            if not self._hidden(finding):
                yield finding

    def __len__(self) -> int:
        return sum(1 for _ in self._visible())

    def __getitem__(self, index):
        if isinstance(index, slice):
            return [self[position] for position in range(*index.indices(len(self)))]
        if index < 0:
            index += len(self)
        if not 0 <= index < len(self):
            raise IndexError(index)
        for position, finding in enumerate(self._visible()):
            if position == index:
                return finding
        raise IndexError(index)

    def __iter__(self) -> Iterator[Dict[str, Any]]:
        return self._visible()

    def for_segment(self, segment_id: Any) -> List[Dict[str, Any]]:
        """Findings for one segment (either key field), blocked rules applied."""
        return [finding for finding
                in self._index.by_segment(segment_id, upto=self._count)
                if not self._hidden(finding)]
