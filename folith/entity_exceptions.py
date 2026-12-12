"""Segment-scoped entity exceptions recorded by a reviewed unify decision (#522).

A human unify decision applies the reviewed preview only.  Some visible variants
are deliberately left in place because they sit inside a longer valid form
(``皇冠`` inside the registered compound ``皇冠标识``).  Keeping the entity lock
must not keep reporting those reviewed exclusions forever, while a *new* bare
variant in another segment still has to surface.  The record therefore stores
one exception list per reviewed segment; detection filters exactly those
variants, and only in that segment.
"""
from __future__ import annotations


def _segment(value):
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def _clean(value) -> str:
    from . import consistency

    return consistency.spelling(value)


def normalize(raw) -> list[dict]:
    """Normalize ``segment_exceptions`` to a sorted, de-duplicated list."""
    by_segment: dict[int, list[str]] = {}
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        segment = _segment(item.get("segment_id"))
        if segment is None:
            scope = str(item.get("scope") or "")
            if scope.startswith("segment:"):
                try:
                    segment = _segment(int(scope.split(":", 1)[1]))
                except ValueError:
                    segment = None
        if segment is None:
            continue
        variants = []
        for value in item.get("variants") or []:
            text = _clean(value)
            if text and text not in variants:
                variants.append(text)
        if not variants:
            continue
        existing = by_segment.setdefault(segment, [])
        for text in variants:
            if text not in existing:
                existing.append(text)
    return [{"segment_id": segment, "variants": sorted(by_segment[segment])}
            for segment in sorted(by_segment)]


def exception_index(record) -> dict[int, set[str]]:
    """Case-folded excused variants keyed by segment, built once per scan."""
    return {
        item["segment_id"]: {value.casefold() for value in item["variants"]}
        for item in normalize(record.get("segment_exceptions"))
    }


def record_residual_exceptions(record, pairs, *, reviewed_indexes=None,
                               skip_indexes=()) -> list[dict]:
    """Store reviewed segments whose non-preferred variants survived the repair.

    ``reviewed_indexes`` is the occurrence set the user actually saw before the
    decision (the preview scans those rows).  Segments outside it were never
    reviewed and must not be excused; ``skip_indexes`` are read-only rows the
    apply path deliberately left untouched, so they must stay visible too.
    """
    from . import consistency

    reviewed = (None if reviewed_indexes is None else
                {int(index) for index in reviewed_indexes
                 if _segment(index) is not None})
    skipped = {int(index) for index in skip_indexes or ()
               if _segment(index) is not None}
    rows = consistency.current_occurrences(record, pairs, include_exceptions=False)
    preferred = consistency.spelling(record.get("preferred_target")).casefold()
    by_segment: dict[int, list[str]] = {}
    for row in rows:
        index = row.get("index")
        if not isinstance(index, int) or isinstance(index, bool):
            continue
        if reviewed is not None and index not in reviewed:
            continue
        if index in skipped:
            continue
        variants = []
        for value in row.get("variants") or []:
            text = consistency.spelling(value)
            if text and text.casefold() != preferred and text not in variants:
                variants.append(text)
        if variants:
            by_segment[index] = variants
    record["segment_exceptions"] = normalize([
        {"segment_id": index, "variants": variants}
        for index, variants in by_segment.items()])
    return record["segment_exceptions"]
