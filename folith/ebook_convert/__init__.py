"""Lightweight pre-import converters for additional ebook formats.

Each converter turns a source file into a minimal but well-formed EPUB that
the existing EPUB import, translation and export pipeline can process unchanged.
No Qt, no core, no network access.

Public API
----------
``convert_to_epub(filename, data)``
    Accept a filename and its raw bytes; return ``(epub_bytes, record)`` where
    ``record`` is a structured dict describing the conversion.

``CONVERTIBLE_SUFFIXES``
    Tuple of lower-cased suffixes this package handles.
"""
from .convert import convert_to_epub, CONVERTIBLE_SUFFIXES

__all__ = ["convert_to_epub", "CONVERTIBLE_SUFFIXES"]
