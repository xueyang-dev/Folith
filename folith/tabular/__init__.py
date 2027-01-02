"""Lossless span-anchored readers and writers for tabular and key-value files (#1098).

Supports CSV/TSV, JSON, Gettext PO, and Ren'Py RPY without external
dependencies and without touching ``core.py``.  Every writer replaces only the
exact character spans of edited entries; untouched bytes (encoding, BOM,
newlines, quoting, comments, key order, indentation, ragged CSV rows, duplicate
JSON keys, PO fuzzy flags/plurals) remain byte-for-byte identical.
"""
from __future__ import annotations

from typing import List

from . import batching, csv_tsv, document, export, json_kv, mapping, pipeline, po_file, protect, rpy_file, xlsx, yaml_kv
from .common import (
    EditConflictError,
    EditSpec,
    Entry,
    ParseError,
    TabularError,
    UnsupportedEncodingError,
    decode_strict,
    encode_strict,
)

SUPPORTED_TABULAR_FORMATS = ("csv", "tsv", "json", "po", "rpy", "xlsx", "yaml", "yml")


def read(fmt: str, data: bytes) -> List[Entry]:
    """Dispatch ``read(data)`` by format code."""
    kind = str(fmt or "").strip().lower().lstrip(".")
    if kind == "csv":
        return csv_tsv.read_csv(data)
    if kind == "tsv":
        return csv_tsv.read_tsv(data)
    if kind == "json":
        return json_kv.read(data)
    if kind == "po":
        return po_file.read(data)
    if kind == "rpy":
        return rpy_file.read(data)
    if kind == "xlsx":
        return xlsx.read(data)
    if kind in ("yaml", "yml"):
        return yaml_kv.read(data)
    raise TabularError(f"Unsupported tabular format: {fmt!r}")


def write(fmt: str, data: bytes, edits: EditSpec) -> bytes:
    """Dispatch ``write(data, edits)`` by format code."""
    kind = str(fmt or "").strip().lower().lstrip(".")
    if kind == "csv":
        return csv_tsv.write_csv(data, edits)
    if kind == "tsv":
        return csv_tsv.write_tsv(data, edits)
    if kind == "json":
        return json_kv.write(data, edits)
    if kind == "po":
        return po_file.write(data, edits)
    if kind == "rpy":
        return rpy_file.write(data, edits)
    if kind == "xlsx":
        return xlsx.write(data, edits)
    if kind in ("yaml", "yml"):
        return yaml_kv.write(data, edits)
    raise TabularError(f"Unsupported tabular format: {fmt!r}")


__all__ = [
    "EditConflictError",
    "EditSpec",
    "Entry",
    "ParseError",
    "SUPPORTED_TABULAR_FORMATS",
    "TabularError",
    "UnsupportedEncodingError",
    "batching",
    "csv_tsv",
    "decode_strict",
    "document",
    "encode_strict",
    "export",
    "json_kv",
    "mapping",
    "pipeline",
    "po_file",
    "protect",
    "read",
    "rpy_file",
    "write",
    "xlsx",
    "yaml_kv",
]
