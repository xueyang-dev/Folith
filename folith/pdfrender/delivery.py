"""Delivery status for the original-layout PDF (#884).

A render that placed no translated segment produced only the source pages, so it
must not be offered as a finished product.  A partial render stays deliverable,
but the delivery manifest and the freeze notice must state how many segments
were written and how many could not be located.
"""
from __future__ import annotations

from .. import delivery_notes as _notes

#: At least one placed segment makes the file a translation.  The threshold is
#: declared here so a later policy (a share of the slots, for example) has one
#: place to change instead of an ad-hoc comparison in the delivery builder.
MIN_DELIVERABLE_PLACED = 1

__all__ = ["MIN_DELIVERABLE_PLACED", "delivery_summary"]


def delivery_summary(report) -> dict:
    """Return the delivery-facing verdict for one rendered original-layout PDF.

    ``status`` is ``complete`` (every slot written), ``partial`` (some written,
    some not) or ``empty`` (nothing written; withhold the asset).  ``notes`` are
    user-facing sentences for the manifest and the freeze notice.
    """
    totals = (report or {}).get("totals") or {}
    placed = int(totals.get("placed") or 0)
    slots = int(totals.get("slots") or 0)
    unresolved = int(totals.get("unresolved_items") or 0)
    # ``totals["unfinished"]`` also counts pairs with no verified region; those
    # are already reported as ``unresolved_items`` and are not page-level
    # replacements.  Keep this count to the layout failures a page marks.
    unfinished = sum(
        1 for record in (report or {}).get("unfinished") or []
        if str((record or {}).get("reason") or "") != "no_verified_region")
    deliverable = placed >= MIN_DELIVERABLE_PLACED
    notes = []
    if not deliverable:
        status = "empty"
        reason = (
            f"原排版 PDF 没有写入任何译文（写入 0 段；未定位 {unresolved} 段），"
            "已不列为交付文件。请改用纯译文 PDF（translation.pdf）或双语 DOCX"
            "（bilingual.docx），并检查扫描件的识别定位。"
        )
        notes.append(_notes.note(_notes.ORIGINAL_LAYOUT_EMPTY,
                                 unresolved=unresolved))
    else:
        reason = ""
        status = ("partial" if placed < slots or unresolved or unfinished
                  else "complete")
        if status == "partial":
            notes.append(_notes.note(
                _notes.ORIGINAL_LAYOUT_PARTIAL,
                placed=placed, slots=slots, unresolved=unresolved,
                unfinished=unfinished))

    missing_slots = int(totals.get("missing_glyph_slots") or 0)
    if missing_slots:
        notes.append(_notes.note(
            _notes.ORIGINAL_LAYOUT_MISSING_GLYPHS, count=missing_slots))
    if unfinished:
        notes.append(_notes.note(
            _notes.ORIGINAL_LAYOUT_UNFINISHED, count=unfinished))
    overflow = int(totals.get("overflow") or 0)
    if overflow:
        notes.append(_notes.note(
            _notes.ORIGINAL_LAYOUT_OVERFLOW, count=overflow))
    return {
        "status": status,
        "deliverable": deliverable,
        "placed": placed,
        "slots": slots,
        "unresolved_items": unresolved,
        "unfinished": unfinished,
        "reason": reason,
        "notes": notes,
    }
