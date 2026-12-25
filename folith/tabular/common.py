"""Shared types, strict encoding codec, and span-splicing helpers for folith.tabular."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Mapping, Sequence, Tuple, Union


class TabularError(ValueError):
    """Base error for lossless tabular and key-value file operations."""


class UnsupportedEncodingError(TabularError):
    """Raised when input bytes are not valid UTF-8 or UTF-16 with BOM."""


class ParseError(TabularError):
    """Raised when input bytes violate the format syntax."""


class EditConflictError(TabularError):
    """Raised on unknown entry IDs, duplicate edits, or overlapping spans."""


@dataclass(frozen=True, slots=True)
class Entry:
    """One addressable, position-anchored translatable entry."""

    entry_id: str
    start: int
    end: int
    source: str
    target: str = ""
    key: str = ""
    comment: str = ""
    line: int = 1
    meta: Dict[str, Any] = field(default_factory=dict)


EditSpec = Union[
    Mapping[str, str],
    Sequence[Union[Tuple[str, str], Mapping[str, Any]]],
]


def decode_strict(data: bytes) -> Tuple[str, str, bytes]:
    """Decode bytes strictly as UTF-8 (with/without BOM) or UTF-16 (with BOM).

    Never guesses legacy encodings (GBK, Shift-JIS, Latin-1, or BOM-less UTF-16).
    Returns ``(text, encoding_name, bom_bytes)``.
    """
    if not isinstance(data, (bytes, bytearray)):
        raise UnsupportedEncodingError("Input must be bytes.")
    raw = bytes(data)
    if raw.startswith(b"\xef\xbb\xbf"):
        try:
            text = raw[3:].decode("utf-8", errors="strict")
        except UnicodeDecodeError as exc:
            raise UnsupportedEncodingError("Invalid UTF-8 bytes after UTF-8 BOM.") from exc
        if "\x00" in text:
            raise UnsupportedEncodingError("NUL byte found in UTF-8 input.")
        return text, "utf-8", b"\xef\xbb\xbf"
    if raw.startswith(b"\xff\xfe"):
        if raw.startswith(b"\xff\xfe\x00\x00"):
            raise UnsupportedEncodingError("UTF-32 LE BOM is not supported; use UTF-8 or UTF-16 with BOM.")
        try:
            text = raw[2:].decode("utf-16-le", errors="strict")
        except UnicodeDecodeError as exc:
            raise UnsupportedEncodingError("Invalid UTF-16-LE bytes after BOM.") from exc
        return text, "utf-16-le", b"\xff\xfe"
    if raw.startswith(b"\xfe\xff"):
        try:
            text = raw[2:].decode("utf-16-be", errors="strict")
        except UnicodeDecodeError as exc:
            raise UnsupportedEncodingError("Invalid UTF-16-BE bytes after BOM.") from exc
        return text, "utf-16-be", b"\xfe\xff"
    if raw.startswith(b"\x00\x00\xfe\xff"):
        raise UnsupportedEncodingError("UTF-32 BE BOM is not supported; use UTF-8 or UTF-16 with BOM.")
    if b"\x00" in raw:
        raise UnsupportedEncodingError("NUL byte found without UTF-16 BOM; encoding is unsupported.")
    try:
        text = raw.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise UnsupportedEncodingError(
            "Unsupported encoding: only UTF-8 (with or without BOM) and UTF-16 with BOM are accepted."
        ) from exc
    return text, "utf-8", b""


def encode_strict(text: str, encoding: str, bom: bytes) -> bytes:
    """Re-encode decoded text using its original encoding and BOM."""
    return bom + text.encode(encoding, errors="strict")


def detect_newline(text: str) -> str:
    """Detect dominant line ending without altering the text."""
    if "\r\n" in text:
        return "\r\n"
    if "\r" in text and "\n" not in text:
        return "\r"
    return "\n"


def normalize_edits(edits: EditSpec) -> List[Tuple[str, str]]:
    """Validate and normalize edit inputs, rejecting duplicate IDs."""
    items: List[Tuple[str, str]] = []
    if edits is None:
        return items
    if isinstance(edits, Mapping):
        for k, v in edits.items():
            if not isinstance(k, str) or not k:
                raise EditConflictError(f"Invalid entry_id: {k!r}")
            if not isinstance(v, str):
                raise EditConflictError(f"Replacement for {k!r} must be str, got {type(v).__name__}")
            items.append((k, v))
        return items
    seen: set[str] = set()
    for raw in edits:
        if isinstance(raw, Mapping):
            eid = raw.get("entry_id") if "entry_id" in raw else raw.get("id")
            val = raw.get("target") if "target" in raw else raw.get("value")
            if not isinstance(eid, str) or not eid:
                raise EditConflictError(f"Invalid edit record without entry_id: {raw!r}")
            if not isinstance(val, str):
                raise EditConflictError(f"Replacement for {eid!r} must be str.")
        elif isinstance(raw, tuple) and len(raw) == 2:
            eid, val = raw
            if not isinstance(eid, str) or not eid or not isinstance(val, str):
                raise EditConflictError(f"Invalid edit tuple: {raw!r}")
        else:
            raise EditConflictError(f"Unsupported edit item: {raw!r}")
        if eid in seen:
            raise EditConflictError(f"Duplicate edit for entry_id: {eid!r}")
        seen.add(eid)
        items.append((eid, val))
    return items


def apply_span_edits(
    raw_bytes: bytes,
    text: str,
    encoding: str,
    bom: bytes,
    entries: Sequence[Entry],
    edits: EditSpec,
    render_value: Callable[[Entry, str], str],
) -> bytes:
    """Validate edits against *entries* and splice only edited spans in reverse order.

    When *edits* is empty, returns ``bytes(raw_bytes)`` directly so unmodified
    files are guaranteed byte-for-byte identical.
    """
    normalized = normalize_edits(edits)
    if not normalized:
        return bytes(raw_bytes)

    by_id: Dict[str, Entry] = {}
    for entry in entries:
        if entry.entry_id in by_id:
            raise EditConflictError(f"Non-unique entry_id in parsed file: {entry.entry_id!r}")
        by_id[entry.entry_id] = entry

    planned: List[Tuple[int, int, str]] = []
    for eid, new_val in normalized:
        entry = by_id.get(eid)
        if entry is None:
            raise EditConflictError(f"Unknown entry_id: {eid!r}")
        if entry.start < 0 or entry.end < entry.start or entry.end > len(text):
            raise EditConflictError(f"Invalid span ({entry.start}, {entry.end}) for {eid!r}")
        planned.append((entry.start, entry.end, render_value(entry, new_val)))

    planned.sort(key=lambda item: (item[0], item[1]))
    for idx in range(1, len(planned)):
        prev_s, prev_e, _ = planned[idx - 1]
        cur_s, cur_e, _ = planned[idx]
        if cur_s < prev_e or (cur_s == prev_s and cur_e == prev_e):
            raise EditConflictError(
                f"Overlapping edit spans: ({prev_s}, {prev_e}) and ({cur_s}, {cur_e})"
            )

    pieces: List[str] = []
    cursor = 0
    for start, end, replacement in planned:
        if start > cursor:
            pieces.append(text[cursor:start])
        pieces.append(replacement)
        cursor = end
    if cursor < len(text):
        pieces.append(text[cursor:])
    return encode_strict("".join(pieces), encoding, bom)


__all__ = [
    "EditConflictError",
    "EditSpec",
    "Entry",
    "ParseError",
    "TabularError",
    "UnsupportedEncodingError",
    "apply_span_edits",
    "decode_strict",
    "detect_newline",
    "encode_strict",
    "normalize_edits",
]
