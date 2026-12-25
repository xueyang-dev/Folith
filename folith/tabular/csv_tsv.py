"""Lossless, span-anchored RFC 4180 CSV / TSV reader and writer (#1098).

Uses a compiled regex scanner so 50,000+ rows read and write in well under
5 seconds while preserving exact quoting, ragged column counts, CRLF/LF/CR
line endings, and UTF-8 / UTF-16 BOM bytes.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple, Union

from .common import (
    EditConflictError,
    EditSpec,
    Entry,
    ParseError,
    apply_span_edits,
    decode_strict,
    detect_newline,
    encode_strict,
)

_CSV_CELL_ID_RE = re.compile(r"^r(\d+):c(\d+)$")
_CSV_FORMULA_PREFIXES = frozenset({"=", "+", "-", "@"})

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


def _render_new_cell(new_value: str, delimiter: str, *, was_quoted: bool = False) -> str:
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


def _parse_csv_cell_coord(key: Any) -> Tuple[int, int]:
    if isinstance(key, tuple) and len(key) == 2:
        r, c = key
        if not isinstance(r, bool) and not isinstance(c, bool) and isinstance(r, int) and isinstance(c, int) and r >= 0 and c >= 0:
            return r, c
        raise EditConflictError(f"Invalid CSV cell coordinate: {key!r}")
    if isinstance(key, str):
        m = _CSV_CELL_ID_RE.match(key.strip())
        if m:
            return int(m.group(1)), int(m.group(2))
    raise EditConflictError(f"Invalid CSV cell target (expected 'rN:cM' or (row, col)): {key!r}")


def _normalize_csv_cell_edits(
    cells: Union[
        Mapping[Any, str],
        Sequence[Union[Tuple[Any, str], Mapping[str, Any]]],
    ],
) -> List[Tuple[int, int, str]]:
    if cells is None:
        return []
    out: List[Tuple[int, int, str]] = []
    seen: set[Tuple[int, int]] = set()
    if isinstance(cells, Mapping):
        raw_items = list(cells.items())
    else:
        raw_items = []
        for item in cells:
            if isinstance(item, Mapping):
                k = item.get("entry_id") if "entry_id" in item else (
                    (item.get("row"), item.get("col")) if "row" in item and "col" in item else item.get("id")
                )
                v = item.get("target") if "target" in item else item.get("value")
                raw_items.append((k, v))
            elif isinstance(item, tuple) and len(item) == 2:
                raw_items.append((item[0], item[1]))
            else:
                raise EditConflictError(f"Unsupported CSV cell edit item: {item!r}")
    for k, v in raw_items:
        r, c = _parse_csv_cell_coord(k)
        if not isinstance(v, str):
            raise EditConflictError(f"Replacement for ({r}, {c}) must be str, got {type(v).__name__}")
        if (r, c) in seen:
            raise EditConflictError(f"Duplicate CSV cell edit for r{r}:c{c}")
        seen.add((r, c))
        out.append((r, c, v))
    return out


def set_cells(
    data: bytes,
    cells: Union[
        Mapping[Any, str],
        Sequence[Union[Tuple[Any, str], Mapping[str, Any]]],
    ],
    *,
    delimiter: Optional[str] = None,
) -> Tuple[bytes, Dict[str, Any]]:
    """Write cells by 0-based ``(row, col)`` or ``'rN:cM'`` into CSV/TSV bytes.

    Supports existing cells, empty fields, missing trailing columns on ragged
    rows, and new rows beyond EOF while leaving untouched rows byte-for-byte
    identical.  Reports Excel formula-injection risks (values starting with
    ``=``, ``+``, ``-``, or ``@``) in ``report['formula_risks']`` without
    altering the written translation text.
    """
    text, enc, bom = decode_strict(data)
    delim = _resolve_delimiter(text, delimiter)
    normalized = _normalize_csv_cell_edits(cells)
    if not normalized:
        return bytes(data), {"formula_risks": []}

    entries = _scan_csv(text, delim)
    nl = detect_newline(text)

    # Index existing entries and row end offsets / column counts
    by_coord: Dict[Tuple[int, int], Entry] = {}
    row_max_col: Dict[int, int] = {}
    row_end_pos: Dict[int, int] = {}
    max_existing_row = -1
    for e in entries:
        r = int(e.meta["row"])
        c = int(e.meta["col"])
        by_coord[(r, c)] = e
        if r > max_existing_row:
            max_existing_row = r
        if c >= row_max_col.get(r, -1):
            row_max_col[r] = c
            row_end_pos[r] = e.end

    formula_risks: List[Dict[str, Any]] = []
    spans: List[Tuple[int, int, str]] = []
    extend_by_row: Dict[int, Dict[int, str]] = {}
    new_rows: Dict[int, Dict[int, str]] = {}

    for r, c, val in sorted(normalized, key=lambda item: (item[0], item[1])):
        if val and val[0] in _CSV_FORMULA_PREFIXES:
            formula_risks.append({
                "entry_id": f"r{r}:c{c}",
                "row": r,
                "col": c,
                "trigger": val[0],
            })
        existing = by_coord.get((r, c))
        if existing is not None:
            spans.append((existing.start, existing.end, _render_cell(existing, val)))
        elif r in row_max_col:
            extend_by_row.setdefault(r, {})[c] = val
        else:
            new_rows.setdefault(r, {})[c] = val

    # Extend ragged rows by inserting only the minimal needed delimiters before the row's newline
    for r, col_map in extend_by_row.items():
        cur_col = row_max_col[r]
        insert_pos = row_end_pos[r]
        max_target_col = max(col_map.keys())
        buf: List[str] = []
        for col_idx in range(cur_col + 1, max_target_col + 1):
            buf.append(delim)
            if col_idx in col_map:
                buf.append(_render_new_cell(col_map[col_idx], delim))
        spans.append((insert_pos, insert_pos, "".join(buf)))

    # Append brand-new rows beyond EOF if requested
    if new_rows:
        had_trailing_nl = text.endswith(("\n", "\r"))
        max_new_row = max(new_rows.keys())
        append_parts: List[str] = []
        if text and not had_trailing_nl:
            append_parts.append(nl)
        start_r = max_existing_row + 1
        for r in range(start_r, max_new_row + 1):
            col_map = new_rows.get(r)
            if col_map:
                max_c = max(col_map.keys())
                cells_rendered = [
                    _render_new_cell(col_map[c], delim) if c in col_map else ""
                    for c in range(max_c + 1)
                ]
                append_parts.append(delim.join(cells_rendered))
            if r < max_new_row or had_trailing_nl:
                append_parts.append(nl)
        spans.append((len(text), len(text), "".join(append_parts)))

    spans.sort(key=lambda item: (item[0], item[1]))
    pieces: List[str] = []
    cursor = 0
    for start, end, repl in spans:
        if start > cursor:
            pieces.append(text[cursor:start])
        pieces.append(repl)
        cursor = end
    if cursor < len(text):
        pieces.append(text[cursor:])

    return encode_strict("".join(pieces), enc, bom), {"formula_risks": formula_risks}


def set_csv_cells(data: bytes, cells: Any) -> Tuple[bytes, Dict[str, Any]]:
    return set_cells(data, cells, delimiter=",")


def set_tsv_cells(data: bytes, cells: Any) -> Tuple[bytes, Dict[str, Any]]:
    return set_cells(data, cells, delimiter="\t")


def read_csv(data: bytes) -> List[Entry]:
    return read(data, delimiter=",")


def write_csv(data: bytes, edits: EditSpec) -> bytes:
    return write(data, edits, delimiter=",")


def read_tsv(data: bytes) -> List[Entry]:
    return read(data, delimiter="\t")


def write_tsv(data: bytes, edits: EditSpec) -> bytes:
    return write(data, edits, delimiter="\t")


__all__ = [
    "read",
    "read_csv",
    "read_tsv",
    "set_cells",
    "set_csv_cells",
    "set_tsv_cells",
    "write",
    "write_csv",
    "write_tsv",
]
