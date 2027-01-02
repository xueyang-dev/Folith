"""Lossless, span-anchored Ren'Py ``.rpy`` translation block reader & writer (#1098).

Strictly static parser: handles ONLY ``translate <lang> <label>:`` dialogue
blocks and ``translate <lang> strings:`` ``old``/``new`` string pairs.
NEVER executes, compiles, or evaluates file content.
"""
from __future__ import annotations

import re
from typing import List, Optional, Tuple

from .common import EditSpec, Entry, ParseError, apply_span_edits, decode_strict

_TRANSLATE_HEADER_RE = re.compile(
    r'^(?P<indent>[ \t]*)translate[ \t]+(?P<lang>[A-Za-z0-9_]+)[ \t]+(?P<label>[A-Za-z0-9_]+)[ \t]*:[ \t]*(?:#.*)?$'
)
_OLD_NEW_RE = re.compile(
    r'^(?P<indent>[ \t]*)(?P<kw>old|new)[ \t]+(?P<lit>"(?:[^"\\]|\\.)*"|\'(?:[^\'\\]|\\.)*\')[ \t]*(?:#.*)?$'
)
# Dialogue line inside a translate block: optional speaker/modifiers + quoted string literal.
_DIALOGUE_LINE_RE = re.compile(
    r'^(?P<indent>[ \t]*)(?:(?P<speaker>[A-Za-z_][A-Za-z0-9_ \t]*?)[ \t]+)?'
    r'(?P<lit>"(?:[^"\\]|\\.)*"|\'(?:[^\'\\]|\\.)*\')'
    r'(?:[ \t]+(?:with|nointeract)\b[^#]*)?[ \t]*(?:#.*)?$'
)
_COMMENT_LIT_RE = re.compile(r'"(?:[^"\\]|\\.)*"|\'(?:[^\'\\]|\\.)*\'')


def _unescape_rpy(literal: str) -> str:
    quote = literal[0]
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
            raise ParseError("Trailing backslash in RPY string literal.")
        nxt = inner[i + 1]
        if nxt == "n":
            out.append("\n")
        elif nxt == "t":
            out.append("\t")
        elif nxt == "r":
            out.append("\r")
        elif nxt == quote:
            out.append(quote)
        elif nxt == "\\":
            out.append("\\")
        elif nxt in ('"', "'"):
            out.append(nxt)
        else:
            out.append("\\" + nxt)
        i += 2
    return "".join(out)


def _escape_rpy(value: str, quote: str) -> str:
    escaped = (
        value.replace("\\", "\\\\")
        .replace("\r", "\\r")
        .replace("\t", "\\t")
        .replace("\n", "\\n")
    )
    if quote == '"':
        escaped = escaped.replace('"', '\\"')
    else:
        escaped = escaped.replace("'", "\\'")
    return f"{quote}{escaped}{quote}"


def _line_spans(text: str) -> List[Tuple[int, int, str]]:
    lines: List[Tuple[int, int, str]] = []
    pos = 0
    n = len(text)
    while pos < n:
        nl_idx = text.find("\n", pos)
        cr_idx = text.find("\r", pos)
        if cr_idx >= 0 and (nl_idx < 0 or cr_idx < nl_idx):
            if cr_idx + 1 < n and text[cr_idx + 1] == "\n":
                lines.append((pos, cr_idx, text[pos:cr_idx]))
                pos = cr_idx + 2
            else:
                lines.append((pos, cr_idx, text[pos:cr_idx]))
                pos = cr_idx + 1
        elif nl_idx >= 0:
            lines.append((pos, nl_idx, text[pos:nl_idx]))
            pos = nl_idx + 1
        else:
            lines.append((pos, n, text[pos:n]))
            pos = n
    return lines


def _indent_width(indent: str) -> int:
    return len(indent.expandtabs(4))


def _scan_rpy(text: str) -> List[Entry]:
    lines = _line_spans(text)
    entries: List[Entry] = []
    block_lang: Optional[str] = None
    block_label: Optional[str] = None
    block_indent: int = -1
    block_is_strings: bool = False
    block_ordinal = 0
    block_comments: List[str] = []
    pending_old: Optional[str] = None
    string_pair_idx = 0
    dialogue_idx = 0

    for idx, (l_start, _l_end, content) in enumerate(lines):
        line_no = idx + 1
        stripped = content.strip()
        if not stripped:
            continue

        leading_ws = content[: len(content) - len(content.lstrip(" \t"))]
        cur_indent = _indent_width(leading_ws)

        # Check if we exited an active translate block
        if block_lang is not None and not stripped.startswith("#") and cur_indent <= block_indent:
            if pending_old is not None:
                raise ParseError(f"Unmatched 'old' without 'new' before line {line_no}.")
            block_lang = None
            block_label = None
            block_indent = -1
            block_is_strings = False
            block_comments = []

        # New translate block header
        hm = _TRANSLATE_HEADER_RE.match(content)
        if hm is not None:
            if pending_old is not None:
                raise ParseError(f"Unmatched 'old' without 'new' before line {line_no}.")
            block_lang = hm.group("lang")
            block_label = hm.group("label")
            block_indent = _indent_width(hm.group("indent"))
            block_is_strings = block_label == "strings"
            block_ordinal += 1
            block_comments = []
            dialogue_idx = 0
            continue

        if block_lang is None:
            # Ignore arbitrary Ren'Py / Python code outside translate blocks.
            continue

        if stripped.startswith("#"):
            block_comments.append(stripped)
            continue

        if block_is_strings:
            om = _OLD_NEW_RE.match(content)
            if om is None:
                continue
            kw = om.group("kw")
            lit = om.group("lit")
            decoded = _unescape_rpy(lit)
            if kw == "old":
                if pending_old is not None:
                    raise ParseError(f"Consecutive 'old' without 'new' at line {line_no}.")
                pending_old = decoded
            else:  # kw == "new"
                if pending_old is None:
                    raise ParseError(f"Unexpected 'new' without preceding 'old' at line {line_no}.")
                span_s = l_start + om.start("lit")
                span_e = l_start + om.end("lit")
                eid = f"rpy:strings:{block_lang}:{string_pair_idx}"
                entries.append(Entry(
                    entry_id=eid,
                    start=span_s,
                    end=span_e,
                    source=pending_old,
                    target=decoded,
                    key=f"{block_lang}:strings:{pending_old}",
                    comment="\n".join(block_comments),
                    line=line_no,
                    meta={
                        "block_kind": "strings",
                        "language": block_lang,
                        "quote": lit[0],
                    },
                ))
                string_pair_idx += 1
                pending_old = None
                block_comments = []
        else:
            # Dialogue block inside `translate <lang> <label>:`
            # Ignore non-dialogue statements like `voice "..."` or `pass`
            if stripped == "pass" or stripped.startswith(("voice ", "play ", "stop ", "scene ", "show ", "hide ")):
                continue
            dm = _DIALOGUE_LINE_RE.match(content)
            if dm is None:
                continue
            lit = dm.group("lit")
            decoded = _unescape_rpy(lit)
            speaker = (dm.group("speaker") or "").strip()
            # Recover source dialogue from preceding comment line if present
            src_from_comment = ""
            for c_line in reversed(block_comments):
                c_matches = _COMMENT_LIT_RE.findall(c_line)
                if c_matches:
                    src_from_comment = _unescape_rpy(c_matches[-1])
                    break
            span_s = l_start + dm.start("lit")
            span_e = l_start + dm.end("lit")
            eid = f"rpy:block:{block_lang}:{block_label}:{dialogue_idx}"
            entries.append(Entry(
                entry_id=eid,
                start=span_s,
                end=span_e,
                source=src_from_comment or decoded,
                target=decoded,
                key=f"{block_lang}:{block_label}:{dialogue_idx}",
                comment="\n".join(block_comments),
                line=line_no,
                meta={
                    "block_kind": "translate",
                    "language": block_lang,
                    "label": block_label,
                    "speaker": speaker,
                    "quote": lit[0],
                },
            ))
            dialogue_idx += 1
            block_comments = []

    if pending_old is not None:
        raise ParseError("Unmatched 'old' without 'new' at end of RPY file.")
    return entries


def _render_rpy_value(entry: Entry, new_value: str) -> str:
    quote = str(entry.meta.get("quote") or '"')
    return _escape_rpy(new_value, quote)


def read(data: bytes) -> List[Entry]:
    """Statically read Ren'Py translate blocks and old/new pairs into :class:`Entry` records."""
    text, _enc, _bom = decode_strict(data)
    return _scan_rpy(text)


def write(data: bytes, edits: EditSpec) -> bytes:
    """Apply in-place string edits to RPY translate/new literals without executing or rewriting other lines."""
    text, enc, bom = decode_strict(data)
    entries = _scan_rpy(text)
    return apply_span_edits(data, text, enc, bom, entries, edits, _render_rpy_value)


__all__ = ["read", "write"]
