"""Lossless, span-anchored Gettext PO reader and writer (#1098).

Preserves translator/extracted/reference/previous comments, ``#, fuzzy`` and
other flags, ``msgctxt``, ``msgid``, ``msgid_plural``, all plural forms
``msgstr[0..N]``, line endings, indentation, and BOM bytes.
"""
from __future__ import annotations

import re
from typing import List, Optional, Tuple

from .common import EditSpec, Entry, ParseError, apply_span_edits, decode_strict, detect_newline

_PO_DIRECTIVE_RE = re.compile(
    r'^(?P<kw>msgctxt|msgid_plural|msgid|msgstr(?:\[(?P<pidx>\d+)\])?)[ \t]+(?P<rest>"(?:[^"\\]|\\.)*")[ \t]*$'
)
_PO_CONT_RE = re.compile(r'^(?P<rest>"(?:[^"\\]|\\.)*")[ \t]*$')
_PO_ESCAPE_RE = re.compile(r'\\(.)')


def _unescape_po(literal: str) -> str:
    inner = literal[1:-1]
    out: List[str] = []
    i = 0
    n = len(inner)
    while i < n:
        ch = inner[i]
        if ch != "\\":
            out.append(ch)
            i += 1
            continue
        if i + 1 >= n:
            raise ParseError("Trailing backslash in PO string literal.")
        nxt = inner[i + 1]
        if nxt == "n":
            out.append("\n")
        elif nxt == "t":
            out.append("\t")
        elif nxt == "r":
            out.append("\r")
        elif nxt == '"':
            out.append('"')
        elif nxt == "\\":
            out.append("\\")
        else:
            out.append("\\" + nxt)
        i += 2
    return "".join(out)


def _escape_po_piece(text: str) -> str:
    return (
        text.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\r", "\\r")
        .replace("\t", "\\t")
        .replace("\n", "\\n")
    )


def _line_spans(text: str) -> List[Tuple[int, int, str, str]]:
    """Return ``(start, content_end, content, newline)`` for every line."""
    lines: List[Tuple[int, int, str, str]] = []
    pos = 0
    n = len(text)
    while pos < n:
        nl_idx = text.find("\n", pos)
        cr_idx = text.find("\r", pos)
        if cr_idx >= 0 and (nl_idx < 0 or cr_idx < nl_idx):
            if cr_idx + 1 < n and text[cr_idx + 1] == "\n":
                lines.append((pos, cr_idx, text[pos:cr_idx], "\r\n"))
                pos = cr_idx + 2
            else:
                lines.append((pos, cr_idx, text[pos:cr_idx], "\r"))
                pos = cr_idx + 1
        elif nl_idx >= 0:
            lines.append((pos, nl_idx, text[pos:nl_idx], "\n"))
            pos = nl_idx + 1
        else:
            lines.append((pos, n, text[pos:n], ""))
            pos = n
    return lines


def _scan_po(text: str) -> List[Entry]:
    lines = _line_spans(text)
    nl_default = detect_newline(text)
    entries: List[Entry] = []
    msg_index = 0

    comments: List[str] = []
    flags: List[str] = []
    msgctxt: Optional[str] = None
    msgid: Optional[str] = None
    msgid_plural: Optional[str] = None
    msgstr_items: List[Tuple[Optional[int], int, int, str, int, bool]] = []
    # Each msgstr_item: (plural_index_or_None, span_start, span_end, decoded, line_no, is_multiline)

    active_kw: Optional[str] = None
    active_pidx: Optional[int] = None
    active_parts: List[str] = []
    active_start = 0
    active_end = 0
    active_line = 1
    active_multiline = False

    def _finish_directive() -> None:
        nonlocal active_kw, active_pidx, active_parts, active_start, active_end, active_line, active_multiline
        nonlocal msgctxt, msgid, msgid_plural
        if active_kw is None:
            return
        val = "".join(_unescape_po(p) for p in active_parts)
        if active_kw == "msgctxt":
            msgctxt = val
        elif active_kw == "msgid":
            msgid = val
        elif active_kw == "msgid_plural":
            msgid_plural = val
        elif active_kw.startswith("msgstr"):
            msgstr_items.append((active_pidx, active_start, active_end, val, active_line, active_multiline))
        active_kw = None
        active_pidx = None
        active_parts = []
        active_multiline = False

    def _flush_message() -> None:
        nonlocal msg_index, comments, flags, msgctxt, msgid, msgid_plural, msgstr_items
        _finish_directive()
        if msgid is None and not msgstr_items:
            comments = []
            flags = []
            msgctxt = None
            msgid_plural = None
            return
        if msgid is None:
            raise ParseError("PO message missing msgid.")
        # Skip gettext header block (empty msgid with no msgctxt and no plural)
        if msgid == "" and not msgctxt and msgid_plural is None:
            comments = []
            flags = []
            msgctxt = None
            msgid = None
            msgid_plural = None
            msgstr_items = []
            return
        is_fuzzy = "fuzzy" in flags
        joined_comment = "\n".join(comments)
        base_key = f"{msgctxt}\x04{msgid}" if msgctxt else msgid
        for pidx, span_s, span_e, target_val, line_no, is_ml in msgstr_items:
            if pidx is None:
                eid = f"po:{msg_index}"
                src_text = msgid
                entry_key = base_key
            else:
                eid = f"po:{msg_index}:plural:{pidx}"
                src_text = msgid if pidx == 0 else (msgid_plural if msgid_plural is not None else msgid)
                entry_key = f"{base_key}[{pidx}]"
            entries.append(Entry(
                entry_id=eid,
                start=span_s,
                end=span_e,
                source=src_text,
                target=target_val,
                key=entry_key,
                comment=joined_comment,
                line=line_no,
                meta={
                    "fuzzy": is_fuzzy,
                    "flags": list(flags),
                    "msgctxt": msgctxt or "",
                    "msgid_plural": msgid_plural,
                    "plural_index": pidx,
                    "multiline": is_ml,
                    "newline": nl_default,
                },
            ))
        msg_index += 1
        comments = []
        flags = []
        msgctxt = None
        msgid = None
        msgid_plural = None
        msgstr_items = []

    for idx, (l_start, l_end, content, _nl) in enumerate(lines):
        line_no = idx + 1
        stripped = content.strip()
        if not stripped:
            _flush_message()
            continue
        if stripped.startswith("#"):
            if msgid is not None or msgstr_items or msgctxt is not None:
                _flush_message()
            if stripped.startswith("#,"):
                raw_flags = stripped[2:].strip()
                flags.extend(tok.strip() for tok in raw_flags.split(",") if tok.strip())
            elif stripped.startswith("#~"):
                # Obsolete entry line: keep untouched without breaking parser.
                continue
            else:
                comments.append(stripped)
            continue

        dm = _PO_DIRECTIVE_RE.match(content)
        if dm is not None:
            kw = dm.group("kw")
            # A new msgctxt or msgid after an existing msgstr starts a new message even without a blank line.
            if kw in ("msgctxt", "msgid") and (msgstr_items or (kw == "msgid" and msgid is not None)):
                _flush_message()
            else:
                _finish_directive()
            active_kw = kw
            pidx_str = dm.group("pidx")
            active_pidx = int(pidx_str) if pidx_str is not None else None
            lit = dm.group("rest")
            active_parts = [lit]
            active_start = l_start + dm.start("rest")
            active_end = l_start + dm.end("rest")
            active_line = line_no
            active_multiline = False
            continue

        cm = _PO_CONT_RE.match(content)
        if cm is not None and active_kw is not None:
            lit = cm.group("rest")
            active_parts.append(lit)
            active_end = l_start + cm.end("rest")
            active_multiline = True
            continue

        raise ParseError(f"Unrecognized PO syntax at line {line_no}: {content!r}")

    _flush_message()
    return entries


def _render_po_value(entry: Entry, new_value: str) -> str:
    nl = str(entry.meta.get("newline") or "\n")
    if "\n" in new_value and (entry.meta.get("multiline") or new_value.count("\n") >= 1):
        chunks = new_value.splitlines(keepends=True)
        if len(chunks) > 1 or (chunks and chunks[0].endswith("\n")):
            parts = ['""'] + [f'"{_escape_po_piece(ch)}"' for ch in chunks]
            return nl.join(parts)
    return f'"{_escape_po_piece(new_value)}"'


def read(data: bytes) -> List[Entry]:
    """Read Gettext PO bytes into position-anchored :class:`Entry` records."""
    text, _enc, _bom = decode_strict(data)
    return _scan_po(text)


def write(data: bytes, edits: EditSpec) -> bytes:
    """Apply in-place msgstr edits to PO bytes without touching comments, fuzzy flags, or other lines."""
    text, enc, bom = decode_strict(data)
    entries = _scan_po(text)
    return apply_span_edits(data, text, enc, bom, entries, edits, _render_po_value)


__all__ = ["read", "write"]
