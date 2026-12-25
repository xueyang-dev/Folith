"""Lossless, span-anchored RFC 4180 CSV / TSV reader and writer (#1098).

Uses a compiled regex scanner so 50,000+ rows read and write in well under
5 seconds while preserving exact quoting, ragged column counts, CRLF/LF/CR
line endings, and UTF-8 / UTF-16 BOM bytes.
"""
from __future__ import annotations

import re
from typing import Dict, List, Optional

from .common import EditSpec, Entry, ParseError, apply_span_edits, decode_strict

_PATTERN_CACHE: Dict[str, re.Pattern[str]] = {}


def _cell_pattern(delimiter: str) -> re.Pattern[str]:
    pat = _PATTERN_CACHE.get(delimiter)
    if pat is None:
        d = re.escape(delimiter)
        # Matches one cell (either quoted "..." with "" escapes, or unquoted
        # chars excluding delimiter/quote/CR/LF) followed by delimiter, newline, or EOF.
        pat = re.compile(
            rf'(?P<quoted>"(?:[^"]|"")*")|(?P<plain>[^{d}"\r\n]*)(?P<sep>{d}|\r\n|\n|\r|$)'
        )
        _PATTERN_CACHE[delimiter] = pat
    return pat


def _detect_delimiter(text: str) -> str:
    """Pick tab vs comma from the first line when delimiter is not explicit."""
    nl_pos = len(text)
    for ch in ("\n", "\r"):
        idx = text.find(ch)
        if 0 <= idx < nl_pos:
            nl_pos = idx
    first_line = text[:nl_pos]
    tabs = first_line.count("\t")
    commas = first_line.count(",")
    return "\t" if tabs > commas else ","


def _scan_csv(text: str, delimiter: str) -> List[Entry]:
    n = len(text)
    if n == 0:
        return []

    # Fast regex scanning: match either a quoted field or an unquoted field
    # starting at current position `pos`.
    d_esc = re.escape(delimiter)
    unquoted_re = re.compile(rf'[^{d_esc}"\r\n]*')
    quoted_re = re.compile(r'"(?:[^"]|"")*"')

    entries: List[Entry] = []
    headers: List[str] = []
    row = 0
    col = 0
    line = 1
    pos = 0
    append = entries.append

    while pos < n:
        ch = text[pos]
        if ch == '"':
            m = quoted_re.match(text, pos)
            if m is None:
                raise ParseError(f"Unterminated quoted field at row {row}, col {col}, line {line}.")
            end = m.end()
            raw = m.group(0)
            val = raw[1:-1].replace('""', '"')
            quoted = True
            # After closing quote, next char must be delimiter, CR, LF, or EOF
            if end < n:
                nxt = text[end]
                if nxt not in (delimiter, "\r", "\n"):
                    raise ParseError(
                        f"Unexpected character {nxt!r} after closing quote at row {row}, col {col}, line {line}."
                    )
            newlines_in_cell = raw.count("\n")
            if newlines_in_cell == 0 and "\r" in raw:
                newlines_in_cell = raw.count("\r")
        else:
            m = unquoted_re.match(text, pos)
            assert m is not None
            end = m.end()
            if end < n and text[end] == '"':
                raise ParseError(
                    f"Bare quote inside unquoted field at row {row}, col {col}, line {line}."
                )
            val = m.group(0)
            quoted = False
            newlines_in_cell = 0

        if row == 0:
            headers.append(val)
        key = f"{headers[col]}[{row}]" if (row > 0 and col < len(headers) and headers[col]) else f"r{row}:c{col}"
        append(Entry(
            entry_id=f"r{row}:c{col}",
            start=pos,
            end=end,
            source=val,
            target="",
            key=key,
            comment="",
            line=line,
            meta={
                "row": row,
                "col": col,
                "quoted": quoted,
                "delimiter": delimiter,
            },
        ))

        line += newlines_in_cell
        pos = end
        if pos >= n:
            break
        sep = text[pos]
        if sep == delimiter:
            pos += 1
            col += 1
            # Trailing delimiter at end-of-line or EOF means an empty final cell.
            if pos >= n or text[pos] in ("\r", "\n"):
                if row == 0:
                    headers.append("")
                key_e = f"{headers[col]}[{row}]" if (row > 0 and col < len(headers) and headers[col]) else f"r{row}:c{col}"
                append(Entry(
                    entry_id=f"r{row}:c{col}",
                    start=pos,
                    end=pos,
                    source="",
                    target="",
                    key=key_e,
                    comment="",
                    line=line,
                    meta={
                        "row": row,
                        "col": col,
                        "quoted": False,
                        "delimiter": delimiter,
                    },
                ))
                if pos >= n:
                    break
                if text[pos] == "\r":
                    pos += 2 if (pos + 1 < n and text[pos + 1] == "\n") else 1
                else:
                    pos += 1
                row += 1
                col = 0
                line += 1
        elif sep == "\r":
            pos += 2 if (pos + 1 < n and text[pos + 1] == "\n") else 1
            row += 1
            col = 0
            line += 1
        elif sep == "\n":
            pos += 1
            row += 1
            col = 0
            line += 1
        else:
            raise ParseError(f"Unexpected delimiter state {sep!r} at line {line}.")

    return entries


def _render_cell(entry: Entry, new_value: str) -> str:
    delimiter = str(entry.meta.get("delimiter") or ",")
    was_quoted = bool(entry.meta.get("quoted"))
    needs_quote = (
        was_quoted
        or delimiter in new_value
        or '"' in new_value
        or "\n" in new_value
        or "\r" in new_value
    )
    if needs_quote:
        return '"' + new_value.replace('"', '""') + '"'
    return new_value


def _resolve_delimiter(text: str, delimiter: Optional[str]) -> str:
    if delimiter is None:
        return _detect_delimiter(text)
    if len(delimiter) != 1 or delimiter in ('"', "\r", "\n"):
        raise ParseError(f"Invalid CSV/TSV delimiter: {delimiter!r}")
    return delimiter


def read(data: bytes, *, delimiter: Optional[str] = None) -> List[Entry]:
    """Read CSV/TSV bytes into position-anchored :class:`Entry` records."""
    text, _enc, _bom = decode_strict(data)
    delim = _resolve_delimiter(text, delimiter)
    return _scan_csv(text, delim)


def write(data: bytes, edits: EditSpec, *, delimiter: Optional[str] = None) -> bytes:
    """Apply in-place cell edits to CSV/TSV bytes without rewriting untouched bytes."""
    text, enc, bom = decode_strict(data)
    delim = _resolve_delimiter(text, delimiter)
    entries = _scan_csv(text, delim)
    return apply_span_edits(data, text, enc, bom, entries, edits, _render_cell)


def read_csv(data: bytes) -> List[Entry]:
    return read(data, delimiter=",")


def write_csv(data: bytes, edits: EditSpec) -> bytes:
    return write(data, edits, delimiter=",")


def read_tsv(data: bytes) -> List[Entry]:
    return read(data, delimiter="\t")


def write_tsv(data: bytes, edits: EditSpec) -> bytes:
    return write(data, edits, delimiter="\t")


__all__ = ["read", "read_csv", "read_tsv", "write", "write_csv", "write_tsv"]
