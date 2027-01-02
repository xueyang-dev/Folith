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
from .convert import (
    CONVERTIBLE_SUFFIXES, convert_to_epub, import_bytes, imported_filename,
)
from .epub_builder import EbookConvertError

__all__ = ["CONVERTIBLE_SUFFIXES", "EbookConvertError", "convert_to_epub",
           "import_bytes", "imported_filename"]
