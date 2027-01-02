"""Structured, localizable delivery renderer notes (#923).

The manifest stores a note as ``{"code": ..., "params": {...}}`` instead of a
sentence frozen in the language of the machine that created the snapshot.  The
delivery page and the freeze notice render it with the current UI language.
Legacy string notes are recognized by :mod:`folith.qt.delivery_notes`; unknown
legacy text is shown as-is for old snapshots, while new code paths only emit
known codes.
"""
from __future__ import annotations

from typing import Any, Dict

ORIGINAL_LAYOUT_EMPTY = "original_layout.empty"
ORIGINAL_LAYOUT_PARTIAL = "original_layout.partial"
ORIGINAL_LAYOUT_MISSING_GLYPHS = "original_layout.missing_glyphs"
ORIGINAL_LAYOUT_UNFINISHED = "original_layout.unfinished"
ORIGINAL_LAYOUT_OVERFLOW = "original_layout.overflow"
ORIGINAL_FORMAT_DOCX_PRESERVED = "original_format_docx.preserved"
ORIGINAL_FORMAT_DOCX_UNTRANSLATED = "original_format_docx.untranslated"
ORIGINAL_FORMAT_DOCX_REJECTED = "original_format_docx.rejected"
EPUB_INFERRED_LINKS = "epub_export.inferred_links"
MARKDOWN_EXPORT_FALLBACK = "markdown_export.fallback"
MARKDOWN_LEGACY_FOOTNOTES_UNTRANSLATED = "markdown_export.legacy_footnotes_untranslated"
MARKDOWN_LEGACY_FOOTNOTE_REFS_UNRESTORED = "markdown_export.legacy_footnote_refs_unrestored"
ORIGINAL_FORMAT_DOCX_INFERRED = "original_format_docx.inferred"
ORIGINAL_FORMAT_DOCX_OBJECTS_MOVED = "original_format_docx.objects_moved"
ORIGINAL_FORMAT_DOCX_STATIC_FIELDS = "original_format_docx.static_fields"
ORIGINAL_FORMAT_DOCX_FAILED = "original_format_docx.failed"
ORIGINAL_TABULAR_UNTRANSLATED = "original_tabular.untranslated"


def note(code: str, **params: Any) -> Dict[str, Any]:
    """One renderer note record: stable code plus scalar parameters."""
    return {"code": str(code), "params": dict(params)}


__all__ = [
    "EPUB_INFERRED_LINKS",
    "MARKDOWN_EXPORT_FALLBACK",
    "MARKDOWN_LEGACY_FOOTNOTES_UNTRANSLATED",
    "MARKDOWN_LEGACY_FOOTNOTE_REFS_UNRESTORED",
    "ORIGINAL_FORMAT_DOCX_FAILED",
    "ORIGINAL_FORMAT_DOCX_INFERRED",
    "ORIGINAL_FORMAT_DOCX_OBJECTS_MOVED",
    "ORIGINAL_FORMAT_DOCX_PRESERVED",
    "ORIGINAL_FORMAT_DOCX_REJECTED",
    "ORIGINAL_FORMAT_DOCX_STATIC_FIELDS",
    "ORIGINAL_FORMAT_DOCX_UNTRANSLATED",
    "ORIGINAL_LAYOUT_EMPTY",
    "ORIGINAL_LAYOUT_MISSING_GLYPHS",
    "ORIGINAL_LAYOUT_OVERFLOW",
    "ORIGINAL_LAYOUT_PARTIAL",
    "ORIGINAL_LAYOUT_UNFINISHED",
    "ORIGINAL_TABULAR_UNTRANSLATED",
    "note",
]
