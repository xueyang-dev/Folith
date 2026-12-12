"""Segment-scoped entity exceptions recorded by a reviewed unify decision (#522).

A human unify decision applies the reviewed preview only.  Some visible variants
are deliberately left in place because they sit inside a longer valid form
(``皇冠`` inside the registered compound ``皇冠标识``).  Keeping the entity lock
must not keep reporting those reviewed exclusions forever, while a *new* bare
variant in another segment -- or a bare variant re-introduced later in the same
segment -- still has to surface.

The record therefore stores the **protected longer forms** per reviewed segment,
not the bare variant spelling.  Detection excuses a match only when it falls
inside one of those forms in the current target; changing or undoing the target
makes the exception stop applying on its own, and the normal edit hooks clear
the stale record as well.
"""
from __future__ import annotations

import re


def _segment(value):
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def _clean(value) -> str:
    from . import consistency

    return consistency.spelling(value)


def _contains(text: str, form: str) -> bool:
    return bool(form) and bool(re.search(re.escape(form), str(text or ""), re.IGNORECASE))


def normalize(raw, *, defer_legacy: bool = False) -> list[dict]:
    """Normalize ``segment_exceptions`` to a sorted, de-duplicated list.

    ``forms`` is the current shape (protected longer forms).  Legacy ``variants``
    rows are unsafe: the old shape stored a bare variant, which used to excuse
    every occurrence in the segment.  By default they are dropped; registry
    loading keeps them only long enough for :func:`exception_index` to upgrade
    one when the current target proves a longer known form contains it.
    """
    by_segment: dict[int, list[str]] = {}
    legacy_segments: set[int] = set()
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
        forms = item.get("forms")
        legacy = forms is None or bool(item.get("legacy"))
        if forms is None:
            forms = item.get("variants") or []
        if legacy and not defer_legacy:
            continue
        variants = []
        for value in forms or []:
            text = _clean(value)
            if text and text not in variants:
                variants.append(text)
        if not variants:
            continue
        existing = by_segment.setdefault(segment, [])
        for text in variants:
            if text not in existing:
                existing.append(text)
        if legacy:
            legacy_segments.add(segment)
    output = []
    for segment in sorted(by_segment):
        item = {"segment_id": segment, "forms": sorted(by_segment[segment])}
        if segment in legacy_segments:
            item["legacy"] = True
        output.append(item)
    return output


def _entity_variants(record) -> list[str]:
    """Known spelling variants of the entity itself (preferred + observations)."""
    values = []
    for value in [record.get("preferred_target")] + [
            item.get("target") for item in record.get("observations") or []
            if isinstance(item, dict)]:
        text = _clean(value)
        if text and text not in values:
            values.append(text)
    return values


def _trusted_protected_form(segment: int, form: str, record, pairs) -> bool:
    """A new ``forms`` value is trusted only when it is a longer protected form.

    R6-6 wrote legacy bare variants as unmarked ``forms``.  A form is a real
    protected form only when it is longer than one of the entity's preferred /
    observed variants and the current segment target actually contains it.
    """
    if segment is None or not isinstance(pairs, (list, tuple)):
        return False
    if not 0 <= segment < len(pairs):
        return False
    target = str((pairs[segment] or {}).get("target") or "")
    text = _clean(form)
    if not text or not target or not _contains(target, text):
        return False
    for variant in _entity_variants(record):
        if len(text) > len(variant) and variant.casefold() in text.casefold():
            return True
    return False


def _upgrade_legacy(segment: int, variants, pairs, known_forms) -> list[str]:
    """Upgrade old bare variants only when the current target proves a longer form."""
    if segment is None or not isinstance(pairs, (list, tuple)):
        return []
    if not 0 <= segment < len(pairs):
        return []
    target = str((pairs[segment] or {}).get("target") or "")
    if not target:
        return []
    upgraded = []
    for variant in variants or ():
        bare = _clean(variant)
        if not bare:
            continue
        for form in known_forms or ():
            longer = _clean(form)
            if not longer or len(longer) <= len(bare):
                continue
            if bare.casefold() not in longer.casefold():
                continue
            if not _contains(target, longer):
                continue
            if longer not in upgraded:
                upgraded.append(longer)
    return upgraded


def exception_index(record, *, pairs=None, known_forms=()) -> dict[int, set[str]]:
    """Case-folded protected forms keyed by segment, built once per scan.

    New ``forms`` records are trusted.  Legacy ``variants`` are upgraded only
    from the current target via known longer forms; otherwise they are dropped
    so a stale bare-variant exception cannot hide a new conflict (#522).
    """
    output: dict[int, set[str]] = {}
    for item in normalize(record.get("segment_exceptions"), defer_legacy=True):
        segment = item["segment_id"]
        forms = list(item.get("forms") or [])
        trusted = []
        bare = []
        for form in forms:
            if _trusted_protected_form(segment, form, record, pairs):
                if form not in trusted:
                    trusted.append(form)
            else:
                bare.append(form)
        if bare:
            for form in _upgrade_legacy(segment, bare, pairs, known_forms):
                if form not in trusted:
                    trusted.append(form)
        if not trusted:
            continue
        output[segment] = {value.casefold() for value in trusted}
    return output


def spans(text: str, forms) -> list[tuple[int, int]]:
    """Spans of the protected forms in *text*; matches inside them are excused."""
    output = []
    for form in forms or ():
        for match in re.finditer(re.escape(form), str(text or ""), re.IGNORECASE):
            output.append((match.start(), match.end()))
    return output


def clear_segments(state, indexes=None) -> bool:
    """Drop exceptions for *indexes* (all when None); return whether anything changed."""
    if not isinstance(state, dict):
        return False
    records = state.get("entity_registry")
    if not isinstance(records, list):
        return False
    wanted = None if indexes is None else {
        _segment(index) for index in indexes if _segment(index) is not None}
    changed = False
    for record in records:
        if not isinstance(record, dict):
            continue
        # Keep legacy rows while clearing: they are only unsafe when *used* as
        # an excuse, and a clear of another segment must not silently drop them.
        current = normalize(record.get("segment_exceptions"), defer_legacy=True)
        if wanted is None:
            kept = []
        elif not current:
            continue
        else:
            kept = [item for item in current if item["segment_id"] not in wanted]
        if kept != current:
            record["segment_exceptions"] = kept
            changed = True
    return changed


def record_residual_exceptions(record, pairs, *, reviewed_indexes=None,
                               skip_indexes=(), known_forms=()) -> list[dict]:
    """Store reviewed segments whose non-preferred variants survived in a longer form.

    ``reviewed_indexes`` is the occurrence set the user actually saw before the
    decision.  A variant is only excused when a **longer known form** containing
    it still exists in that segment; a bare variant that survived (or a bare
    form re-introduced later) is intentionally left visible in the queue.
    """
    from . import consistency

    reviewed = (None if reviewed_indexes is None else
                {int(index) for index in reviewed_indexes
                 if _segment(index) is not None})
    skipped = {int(index) for index in skip_indexes or ()
               if _segment(index) is not None}
    rows = consistency.current_occurrences(record, pairs, include_exceptions=False)
    preferred = consistency.spelling(record.get("preferred_target")).casefold()
    known = []
    for value in known_forms or ():
        form = consistency.spelling(value)
        if (form and form not in known
                and form.casefold() != preferred):
            known.append(form)
    by_segment: dict[int, list[str]] = {}
    for row in rows:
        index = row.get("index")
        if not isinstance(index, int) or isinstance(index, bool):
            continue
        if reviewed is not None and index not in reviewed:
            continue
        if index in skipped:
            continue
        target = row.get("target") or ""
        protected = []
        for value in row.get("variants") or []:
            variant = consistency.spelling(value)
            if not variant:
                continue
            for form in known:
                if len(form) <= len(variant):
                    continue
                if variant.casefold() not in form.casefold():
                    continue
                if not _contains(target, form) or form in protected:
                    continue
                protected.append(form)
        if protected:
            by_segment[index] = protected
    record["segment_exceptions"] = normalize([
        {"segment_id": index, "forms": forms}
        for index, forms in by_segment.items()])
    return record["segment_exceptions"]
