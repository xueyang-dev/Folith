"""Lossless, span-anchored JSON string reader and writer (#1098).

Uses a strict RFC 8259 recursive-descent parser that preserves duplicate keys,
exact key order, indentation, whitespace, number formatting, CRLF/LF line
endings, and BOM bytes.
"""
from __future__ import annotations

import json
import re
from typing import Dict, List, Tuple

from .common import EditSpec, Entry, ParseError, apply_span_edits, decode_strict

_WS_RE = re.compile(r"[ \t\r\n]*")
_NUMBER_RE = re.compile(r"-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?")
_STRING_RE = re.compile(r'"(?:[^"\\\x00-\x1f]|\\(?:["\\/bfnrt]|u[0-9a-fA-F]{4}))*"')
_NON_ASCII_UESCAPE_RE = re.compile(
    r"\\u(?:00[89a-fA-F][0-9a-fA-F]|0[1-9a-fA-F][0-9a-fA-F]{2}|[1-9a-fA-F][0-9a-fA-F]{3})"
)
MAX_JSON_DEPTH = 256


def _escape_key_segment(key: str) -> str:
    return key.replace("~", "~0").replace("/", "~1")


class _JsonScanner:
    def __init__(self, text: str) -> None:
        self.text = text
        self.n = len(text)
        self.pos = 0
        self.depth = 0
        self.entries: List[Entry] = []
        self.use_ascii_escapes = bool(text.isascii() and _NON_ASCII_UESCAPE_RE.search(text))

    def _skip_ws(self) -> None:
        m = _WS_RE.match(self.text, self.pos)
        if m is not None:
            self.pos = m.end()

    def _line_at(self, offset: int) -> int:
        return self.text.count("\n", 0, offset) + 1

    def _parse_string_token(self) -> Tuple[int, int, str]:
        m = _STRING_RE.match(self.text, self.pos)
        if m is None:
            raise ParseError(f"Invalid JSON string at offset {self.pos} (line {self._line_at(self.pos)}).")
        start, end = m.start(), m.end()
        raw = m.group(0)
        try:
            decoded = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ParseError(f"Malformed JSON string escape at line {self._line_at(start)}: {exc}") from exc
        self.pos = end
        return start, end, decoded

    def parse_root(self) -> List[Entry]:
        self._skip_ws()
        if self.pos >= self.n:
            raise ParseError("Empty JSON document.")
        self._parse_value("$", "")
        self._skip_ws()
        if self.pos != self.n:
            raise ParseError(f"Trailing data in JSON at offset {self.pos} (line {self._line_at(self.pos)}).")
        return self.entries

    def _parse_value(self, path: str, key_label: str) -> None:
        self._skip_ws()
        if self.pos >= self.n:
            raise ParseError(f"Unexpected EOF in JSON at offset {self.pos}.")
        ch = self.text[self.pos]
        if ch == "{":
            self._parse_object(path)
        elif ch == "[":
            self._parse_array(path)
        elif ch == '"':
            start, end, val = self._parse_string_token()
            self.entries.append(Entry(
                entry_id=path,
                start=start,
                end=end,
                source=val,
                target="",
                key=key_label or path,
                comment="",
                line=self._line_at(start),
                meta={
                    "raw_ascii": self.text[start:end].isascii(),
                    "ensure_ascii": self.use_ascii_escapes,
                },
            ))
        elif ch in "-0123456789":
            m = _NUMBER_RE.match(self.text, self.pos)
            if m is None:
                raise ParseError(f"Invalid JSON number at offset {self.pos}.")
            self.pos = m.end()
        elif self.text.startswith("true", self.pos):
            self.pos += 4
        elif self.text.startswith("false", self.pos):
            self.pos += 5
        elif self.text.startswith("null", self.pos):
            self.pos += 4
        else:
            raise ParseError(f"Unexpected character {ch!r} in JSON at offset {self.pos}.")

    def _parse_object(self, path: str) -> None:
        self.depth += 1
        if self.depth > MAX_JSON_DEPTH:
            raise ParseError(f"JSON nesting depth exceeds maximum ({MAX_JSON_DEPTH}).")
        try:
            self.pos += 1  # '{'
            self._skip_ws()
            if self.pos < self.n and self.text[self.pos] == "}":
                self.pos += 1
                return
            seen_keys: Dict[str, int] = {}
            while True:
                self._skip_ws()
                if self.pos >= self.n or self.text[self.pos] != '"':
                    raise ParseError(f"Expected object key string at offset {self.pos}.")
                _ks, _ke, key = self._parse_string_token()
                occ = seen_keys.get(key, 0) + 1
                seen_keys[key] = occ
                seg = _escape_key_segment(key)
                if occ > 1:
                    seg = f"{seg}#{occ}"
                child_path = f"{path}/{seg}"
                self._skip_ws()
                if self.pos >= self.n or self.text[self.pos] != ":":
                    raise ParseError(f"Expected ':' after key {key!r} at offset {self.pos}.")
                self.pos += 1
                self._parse_value(child_path, key)
                self._skip_ws()
                if self.pos >= self.n:
                    raise ParseError("Unterminated JSON object.")
                nxt = self.text[self.pos]
                if nxt == ",":
                    self.pos += 1
                    continue
                if nxt == "}":
                    self.pos += 1
                    return
                raise ParseError(f"Expected ',' or '}}' in JSON object at offset {self.pos}.")
        finally:
            self.depth -= 1

    def _parse_array(self, path: str) -> None:
        self.depth += 1
        if self.depth > MAX_JSON_DEPTH:
            raise ParseError(f"JSON nesting depth exceeds maximum ({MAX_JSON_DEPTH}).")
        try:
            self.pos += 1  # '['
            self._skip_ws()
            if self.pos < self.n and self.text[self.pos] == "]":
                self.pos += 1
                return
            index = 0
            while True:
                child_path = f"{path}[{index}]"
                self._parse_value(child_path, child_path)
                index += 1
                self._skip_ws()
                if self.pos >= self.n:
                    raise ParseError("Unterminated JSON array.")
                nxt = self.text[self.pos]
                if nxt == ",":
                    self.pos += 1
                    continue
                if nxt == "]":
                    self.pos += 1
                    return
                raise ParseError(f"Expected ',' or ']' in JSON array at offset {self.pos}.")
        finally:
            self.depth -= 1


def _render_json_string(entry: Entry, new_value: str) -> str:
    return json.dumps(new_value, ensure_ascii=bool(entry.meta.get("ensure_ascii")))


def read(data: bytes) -> List[Entry]:
    """Read JSON bytes into position-anchored string leaf :class:`Entry` records."""
    text, _enc, _bom = decode_strict(data)
    return _JsonScanner(text).parse_root()


def write(data: bytes, edits: EditSpec) -> bytes:
    """Apply in-place string value edits to JSON bytes without rewriting untouched bytes."""
    text, enc, bom = decode_strict(data)
    entries = _JsonScanner(text).parse_root()
    return apply_span_edits(data, text, enc, bom, entries, edits, _render_json_string)


__all__ = ["read", "write"]
