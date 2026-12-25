"""Lossless span-anchored YAML key-value / i18n file reader and writer (#1098).

Targets localization / key-value YAML files (nested mappings, sequences,
plain/single/double quoted scalars, and ``|`` / ``>`` block scalars) with zero
third-party dependencies (no PyYAML).

- Lists only string scalar values; keys, numbers, booleans, nulls, anchors,
  aliases, tags, and flow collections (``{}`` / ``[]``) are left verbatim.
- Preserves duplicate keys, multi-document markers (``---`` / ``...``),
  comments, blank lines, Ruby/Rails root locale keys (e.g. ``en:``), original
  encoding/BOM, and line endings.
- Rejects tab indentation and unsupported/malformed structures with
  :class:`ParseError` instead of guessing.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from .common import (
    EditSpec,
    Entry,
    ParseError,
    apply_span_edits,
    decode_strict,
    detect_newline,
)

_BOOL_LITERALS = frozenset({
    "true", "false", "yes", "no", "on", "off", "y", "n",
})
_NULL_LITERALS = frozenset({"null", "~"})
_PLAIN_RESERVED_VALUES = frozenset({"=", "<<"})

_INT_RE = re.compile(
    r"^[+-]?(?:0|[1-9][0-9_]*|0x[0-9a-fA-F_]+|0o[0-7_]+|0b[01_]+)$"
)
_FLOAT_RE = re.compile(
    r"^[+-]?(?:(?:[0-9][0-9_]*\.[0-9_]*|\.[0-9][0-9_]*)(?:[eE][+-]?[0-9_]+)?|"
    r"[0-9][0-9_]*[eE][+-]?[0-9_]+|\.(?:inf|Inf|INF)|\.nan|\.NaN|\.NAN)$"
)
_SEXAGESIMAL_RE = re.compile(
    r"^[+-]?[0-9][0-9_]*(?::[0-5]?[0-9])+(?:\.[0-9_]*)?$"
)
_DATE_RE = re.compile(
    r"^\d{4}-\d{1,2}-\d{1,2}(?:(?:[Tt]|[ \t]+)\d{1,2}:\d{2}:\d{2}(?:\.\d+)?(?:[Zz]|[ \t]*[+-]\d{1,2}(?::\d{2})?)?)?$"
)
_BLOCK_HEADER_RE = re.compile(
    r"^(?P<indicator>[|>])(?P<mod>[+-]?[1-9]?|[1-9][+-]?)(?P<tail>[ \t]*(?:#.*)?)$"
)
_PLAIN_FORBIDDEN_START = frozenset("-?:,[]{}#&*!|>'\"%@`")
_DOUBLE_ESCAPES: Dict[str, str] = {
    "0": "\x00",
    "a": "\x07",
    "b": "\x08",
    "t": "\t",
    "\t": "\t",
    "n": "\n",
    "v": "\x0b",
    "f": "\x0c",
    "r": "\r",
    "e": "\x1b",
    " ": " ",
    '"': '"',
    "/": "/",
    "\\": "\\",
    "N": "\x85",
    "_": "\xa0",
    "L": "\u2028",
    "P": "\u2029",
}


@dataclass(frozen=True, slots=True)
class _Line:
    lineno: int  # 1-based
    start: int   # char offset of line start in text
    end: int     # char offset before newline
    full_end: int  # char offset after newline
    raw: str     # line text without line ending
    nl: str      # "\r\n", "\n", "\r", or ""


def _split_lines_with_offsets(text: str) -> List[_Line]:
    lines: List[_Line] = []
    pos = 0
    n = len(text)
    lineno = 1
    while pos < n:
        line_start = pos
        while pos < n and text[pos] not in ("\n", "\r"):
            pos += 1
        line_end = pos
        if pos < n:
            if text[pos] == "\r" and pos + 1 < n and text[pos + 1] == "\n":
                nl = "\r\n"
                pos += 2
            else:
                nl = text[pos]
                pos += 1
        else:
            nl = ""
        lines.append(_Line(lineno, line_start, line_end, pos, text[line_start:line_end], nl))
        lineno += 1
    return lines


def _leading_indent(raw: str, lineno: int) -> Tuple[int, bool]:
    """Return ``(space_indent, is_blank_or_comment)``; reject tab indentation."""
    i = 0
    n = len(raw)
    while i < n and raw[i] == " ":
        i += 1
    if i < n and raw[i] == "\t":
        # Blank line with only spaces/tabs is allowed if truly blank; otherwise tab indent is illegal.
        if raw[i:].strip() == "":
            return i, True
        raise ParseError(f"Tab indentation is not allowed in YAML (line {lineno}).")
    if i == n or raw[i] == "#":
        return i, True
    return i, False


def _is_doc_start(raw: str) -> bool:
    if not raw.startswith("---"):
        return False
    rest = raw[3:]
    return rest == "" or rest[0] in (" ", "\t")


def _is_doc_end(raw: str) -> bool:
    if not raw.startswith("..."):
        return False
    rest = raw[3:]
    return rest == "" or rest[0] in (" ", "\t")


def _is_non_string_plain(val: str) -> bool:
    if not val:
        return True
    low = val.lower()
    if low in _NULL_LITERALS or low in _BOOL_LITERALS:
        return True
    if _INT_RE.match(val) or _FLOAT_RE.match(val) or _DATE_RE.match(val):
        return True
    return False


def _needs_double_quote_from_plain(val: str) -> bool:
    if not val:
        return True
    if val[0].isspace() or val[-1].isspace():
        return True
    if val[0] in _PLAIN_FORBIDDEN_START:
        return True
    if ": " in val or ":\t" in val or val.endswith(":"):
        return True
    if " #" in val or "\t#" in val:
        return True
    for ch in val:
        code = ord(ch)
        if code < 0x20 or code == 0x7F or ch in ("\u0085", "\u2028", "\u2029"):
            return True
    if _is_non_string_plain(val):
        return True
    if val in _PLAIN_RESERVED_VALUES or _SEXAGESIMAL_RE.match(val):
        return True
    return False


def _encode_double_quoted(val: str) -> str:
    out: List[str] = ['"']
    for ch in val:
        code = ord(ch)
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        elif ch == "\x00":
            out.append("\\0")
        elif ch == "\x07":
            out.append("\\a")
        elif ch == "\x08":
            out.append("\\b")
        elif ch == "\x0b":
            out.append("\\v")
        elif ch == "\x0c":
            out.append("\\f")
        elif ch == "\x1b":
            out.append("\\e")
        elif ch == "\u0085":
            out.append("\\N")
        elif ch == "\u2028":
            out.append("\\L")
        elif ch == "\u2029":
            out.append("\\P")
        elif code < 0x20 or code == 0x7F:
            out.append(f"\\x{code:02x}")
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def _can_single_quote(val: str) -> bool:
    for ch in val:
        code = ord(ch)
        if code < 0x20 or code == 0x7F or ch in ("\u0085", "\u2028", "\u2029"):
            return False
    return True


def _encode_single_quoted(val: str) -> str:
    return "'" + val.replace("'", "''") + "'"


def _decode_double_quoted(raw_slice: str, lineno: int) -> str:
    assert raw_slice.startswith('"') and raw_slice.endswith('"')
    inner = raw_slice[1:-1]
    out: List[str] = []
    i = 0
    n = len(inner)
    while i < n:
        ch = inner[i]
        if ch == "\\":
            i += 1
            if i >= n:
                raise ParseError(f"Unterminated escape in double-quoted string (line {lineno}).")
            esc = inner[i]
            if esc in ("\n", "\r"):
                # Escaped line break: swallow newline and leading whitespace on next line
                if esc == "\r" and i + 1 < n and inner[i + 1] == "\n":
                    i += 2
                else:
                    i += 1
                while i < n and inner[i] in (" ", "\t"):
                    i += 1
                continue
            if esc in _DOUBLE_ESCAPES:
                out.append(_DOUBLE_ESCAPES[esc])
                i += 1
            elif esc == "x":
                hx = inner[i + 1 : i + 3]
                if len(hx) != 2 or not all(c in "0123456789abcdefABCDEF" for c in hx):
                    raise ParseError(f"Invalid \\x escape in double-quoted string (line {lineno}).")
                out.append(chr(int(hx, 16)))
                i += 3
            elif esc == "u":
                hx = inner[i + 1 : i + 5]
                if len(hx) != 4 or not all(c in "0123456789abcdefABCDEF" for c in hx):
                    raise ParseError(f"Invalid \\u escape in double-quoted string (line {lineno}).")
                out.append(chr(int(hx, 16)))
                i += 5
            elif esc == "U":
                hx = inner[i + 1 : i + 9]
                if len(hx) != 8 or not all(c in "0123456789abcdefABCDEF" for c in hx):
                    raise ParseError(f"Invalid \\U escape in double-quoted string (line {lineno}).")
                cp = int(hx, 16)
                if cp > 0x10FFFF:
                    raise ParseError(f"Unicode code point out of range in \\U escape (line {lineno}).")
                out.append(chr(cp))
                i += 9
            else:
                raise ParseError(f"Unknown escape \\{esc} in double-quoted string (line {lineno}).")
        elif ch in ("\n", "\r"):
            # Unescaped newline inside double-quoted scalar folds per YAML spec
            # Strip trailing spaces/tabs before the newline
            while out and out[-1] in (" ", "\t"):
                out.pop()
            nl_count = 0
            while i < n and inner[i] in ("\n", "\r", " ", "\t"):
                if inner[i] == "\r":
                    nl_count += 1
                    i += 2 if (i + 1 < n and inner[i + 1] == "\n") else 1
                elif inner[i] == "\n":
                    nl_count += 1
                    i += 1
                else:
                    i += 1
            out.append(" " if nl_count == 1 else "\n" * (nl_count - 1))
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _decode_single_quoted(raw_slice: str) -> str:
    assert raw_slice.startswith("'") and raw_slice.endswith("'")
    inner = raw_slice[1:-1]
    if "\n" not in inner and "\r" not in inner:
        return inner.replace("''", "'")
    out: List[str] = []
    i = 0
    n = len(inner)
    while i < n:
        ch = inner[i]
        if ch == "'" and i + 1 < n and inner[i + 1] == "'":
            out.append("'")
            i += 2
        elif ch in ("\n", "\r"):
            while out and out[-1] in (" ", "\t"):
                out.pop()
            nl_count = 0
            while i < n and inner[i] in ("\n", "\r", " ", "\t"):
                if inner[i] == "\r":
                    nl_count += 1
                    i += 2 if (i + 1 < n and inner[i + 1] == "\n") else 1
                elif inner[i] == "\n":
                    nl_count += 1
                    i += 1
                else:
                    i += 1
            out.append(" " if nl_count == 1 else "\n" * (nl_count - 1))
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _scan_quoted_end(text: str, start: int, quote: str, lineno: int) -> int:
    """Return index immediately after closing quote, supporting multiline quoted scalars."""
    n = len(text)
    i = start + 1
    while i < n:
        ch = text[i]
        if quote == '"':
            if ch == "\\":
                i += 2
                continue
            if ch == '"':
                return i + 1
        else:
            if ch == "'":
                if i + 1 < n and text[i + 1] == "'":
                    i += 2
                    continue
                return i + 1
        i += 1
    raise ParseError(f"Unterminated {quote}-quoted scalar starting at line {lineno}.")


def _scan_flow_end(text: str, start: int, lineno: int) -> int:
    """Return index immediately after matching closing ``}`` or ``]``."""
    n = len(text)
    stack: List[str] = []
    i = start
    while i < n:
        ch = text[i]
        if ch in ('"', "'"):
            i = _scan_quoted_end(text, i, ch, lineno)
            continue
        if ch == "#" and i > start and text[i - 1] in (" ", "\t"):
            while i < n and text[i] not in ("\n", "\r"):
                i += 1
            continue
        if ch == "{":
            stack.append("}")
        elif ch == "[":
            stack.append("]")
        elif ch in ("}", "]"):
            if not stack or stack[-1] != ch:
                raise ParseError(f"Mismatched flow bracket {ch!r} (line {lineno}).")
            stack.pop()
            if not stack:
                return i + 1
        i += 1
    raise ParseError(f"Unterminated flow collection starting at line {lineno}.")


def _decode_block_scalar(
    indicator: str,
    chomp: str,
    body_lines: List[str],
    trailing_empty_lines: int,
) -> str:
    """Decode YAML 1.2 literal (``|``) or folded (``>``) block scalar lines."""
    if not body_lines:
        if chomp == "+":
            return "\n" * trailing_empty_lines
        return ""

    if indicator == "|":
        core = "\n".join(body_lines)
    else:
        # YAML folded scalar (>):
        # - consecutive non-empty normal lines join with a single space
        # - blank lines collapse by one between normal lines (1 blank -> \n, k blanks -> \n*k)
        # - more-indented lines (starting with space/tab) preserve line breaks before and after
        parts: List[str] = []
        idx = 0
        total = len(body_lines)
        while idx < total:
            line = body_lines[idx]
            if line == "":
                # Leading empty line(s)
                empty_run = 0
                while idx < total and body_lines[idx] == "":
                    empty_run += 1
                    idx += 1
                parts.append("\n" * empty_run)
                continue

            is_more = line[0] in (" ", "\t")
            parts.append(line)
            idx += 1
            if idx >= total:
                break

            # Look ahead at empty lines following this content line
            empty_run = 0
            while idx < total and body_lines[idx] == "":
                empty_run += 1
                idx += 1
            if idx >= total:
                # Trailing empty lines were stripped into trailing_empty_lines already
                break
            next_is_more = body_lines[idx][0] in (" ", "\t")
            if is_more or next_is_more:
                parts.append("\n" * (1 + empty_run))
            elif empty_run == 0:
                parts.append(" ")
            else:
                parts.append("\n" * empty_run)
        core = "".join(parts)

    if chomp == "-":
        return core
    if chomp == "+":
        return core + "\n" * (1 + trailing_empty_lines)
    # Default clip ("")
    return core + "\n"


def _strip_plain_comment(raw_val: str) -> Tuple[str, int, str]:
    """Strip trailing ``# comment`` and trailing spaces from a plain scalar slice.

    Returns ``(value_text, value_end_offset_within_raw_val, inline_comment)``.
    """
    n = len(raw_val)
    comment_pos = n
    comment_text = ""
    for idx in range(n):
        if raw_val[idx] == "#" and (idx == 0 or raw_val[idx - 1] in (" ", "\t")):
            comment_pos = idx
            comment_text = raw_val[idx + 1 :].strip()
            break
    end = comment_pos
    while end > 0 and raw_val[end - 1] in (" ", "\t"):
        end -= 1
    return raw_val[:end], end, comment_text


def _parse_mapping_key(raw: str, indent: int, lineno: int) -> Optional[Tuple[str, int]]:
    """If ``raw[indent:]`` starts a mapping entry, return ``(decoded_key, after_colon_col)``."""
    n = len(raw)
    if indent >= n:
        return None
    ch = raw[indent]
    if ch == '"':
        i = indent + 1
        while i < n:
            if raw[i] == "\\":
                i += 2
                continue
            if raw[i] == '"':
                key_end = i + 1
                break
            i += 1
        else:
            return None
        rest_i = key_end
        while rest_i < n and raw[rest_i] in (" ", "\t"):
            rest_i += 1
        if rest_i < n and raw[rest_i] == ":" and (rest_i + 1 == n or raw[rest_i + 1] in (" ", "\t")):
            return _decode_double_quoted(raw[indent:key_end], lineno), rest_i + 1
        return None

    if ch == "'":
        i = indent + 1
        while i < n:
            if raw[i] == "'":
                if i + 1 < n and raw[i + 1] == "'":
                    i += 2
                    continue
                key_end = i + 1
                break
            i += 1
        else:
            return None
        rest_i = key_end
        while rest_i < n and raw[rest_i] in (" ", "\t"):
            rest_i += 1
        if rest_i < n and raw[rest_i] == ":" and (rest_i + 1 == n or raw[rest_i + 1] in (" ", "\t")):
            return _decode_single_quoted(raw[indent:key_end]), rest_i + 1
        return None

    # Unquoted key: cannot start with sequence indicator "- " or complex key "? "
    if ch in ("-", "?", "{", "[", "}", "]", "#", "&", "*", "!", "|", ">", "%", "@", "`"):
        return None

    i = indent
    while i < n:
        if raw[i] == ":" and (i + 1 == n or raw[i + 1] in (" ", "\t")):
            key_text = raw[indent:i].rstrip(" \t")
            if not key_text:
                return None
            return key_text, i + 1
        if raw[i] == "#" and i > indent and raw[i - 1] in (" ", "\t"):
            return None
        i += 1
    return None


def _is_seq_item(raw: str, indent: int) -> bool:
    if indent >= len(raw) or raw[indent] != "-":
        return False
    return indent + 1 == len(raw) or raw[indent + 1] in (" ", "\t")


class _YamlParser:
    """Line-oriented span-tracking parser for key-value / i18n YAML files."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.lines = _split_lines_with_offsets(text)
        self.n_lines = len(self.lines)
        self.entries: List[Entry] = []
        self.doc_count = sum(1 for ln in self.lines if _is_doc_start(ln.raw))
        self.multi_doc = self.doc_count > 1
        self.doc_index = 0
        self.seen_ids: Dict[str, int] = {}

    def _make_entry_id(self, path_parts: List[str]) -> str:
        base = ".".join(path_parts) if path_parts else ""
        if self.multi_doc:
            base = f"doc{self.doc_index}/{base}" if base else f"doc{self.doc_index}"
        count = self.seen_ids.get(base, 0) + 1
        self.seen_ids[base] = count
        return base if count == 1 else f"{base}#{count}"

    def _line_index_at_offset(self, offset: int, hint: int) -> int:
        idx = hint
        while idx < self.n_lines and self.lines[idx].full_end <= offset:
            idx += 1
        return idx

    def _skip_indented_block(self, idx: int, parent_indent: int) -> int:
        while idx < self.n_lines:
            ln = self.lines[idx]
            if _is_doc_start(ln.raw) or _is_doc_end(ln.raw):
                break
            ind, is_blank = _leading_indent(ln.raw, ln.lineno)
            if is_blank:
                idx += 1
                continue
            if ind <= parent_indent:
                break
            idx += 1
        return idx

    def _parse_block_scalar(
        self,
        header_line_idx: int,
        val_col: int,
        parent_indent: int,
        path_parts: List[str],
        key_name: str,
        leading_comment: str,
    ) -> int:
        ln = self.lines[header_line_idx]
        header_raw = ln.raw[val_col:]
        m = _BLOCK_HEADER_RE.match(header_raw)
        if m is None:
            raise ParseError(f"Invalid YAML block scalar header {header_raw!r} (line {ln.lineno}).")
        indicator = m.group("indicator")
        mod = m.group("mod") or ""
        tail = m.group("tail") or ""
        chomp = ""
        explicit_indent: Optional[int] = None
        for ch in mod:
            if ch in ("+", "-"):
                chomp = ch
            elif ch.isdigit():
                explicit_indent = int(ch)
        header_comment = ""
        if "#" in tail:
            header_comment = tail[tail.index("#") + 1 :].strip()

        span_start = ln.start + val_col
        idx = header_line_idx + 1
        content_indent: Optional[int] = (
            parent_indent + explicit_indent if explicit_indent is not None else None
        )
        leading_blanks: List[Tuple[int, int]] = []  # (line_idx, space_count)
        raw_body: List[Tuple[int, str, bool]] = []  # (line_idx, stripped_text, is_empty)
        last_block_line = header_line_idx

        while idx < self.n_lines:
            cur = self.lines[idx]
            if _is_doc_start(cur.raw) or _is_doc_end(cur.raw):
                break
            # Count leading spaces (tabs AFTER content_indent are allowed as content;
            # tabs BEFORE content_indent on non-blank lines are illegal!)
            spaces = 0
            while spaces < len(cur.raw) and cur.raw[spaces] == " ":
                spaces += 1
            is_all_spaces = spaces == len(cur.raw)
            if is_all_spaces:
                if content_indent is None:
                    leading_blanks.append((idx, spaces))
                else:
                    if spaces > content_indent:
                        raw_body.append((idx, cur.raw[content_indent:], False))
                    else:
                        raw_body.append((idx, "", True))
                idx += 1
                continue

            if content_indent is None:
                if cur.raw[spaces] == "\t":
                    raise ParseError(f"Tab indentation is not allowed in YAML block scalar (line {cur.lineno}).")
                if spaces <= parent_indent:
                    break
                content_indent = spaces
                for b_idx, b_spaces in leading_blanks:
                    if b_spaces > content_indent:
                        raise ParseError(
                            f"Leading blank line more indented than block scalar content (line {self.lines[b_idx].lineno})."
                        )
                    raw_body.append((b_idx, "", True))
                leading_blanks.clear()
            else:
                if spaces < content_indent:
                    if cur.raw[spaces] == "\t" and cur.raw[spaces:].strip():
                        raise ParseError(f"Tab indentation is not allowed in YAML (line {cur.lineno}).")
                    break

            raw_body.append((idx, cur.raw[content_indent:], False))
            idx += 1

        # Determine trailing empty lines belonging to block vs trailing whitespace outside block
        trailing_empty = 0
        while raw_body and raw_body[-1][2]:
            raw_body.pop()
            trailing_empty += 1

        if raw_body:
            last_content_line_idx = raw_body[-1][0]
            if chomp == "+":
                last_block_line = last_content_line_idx + trailing_empty
            else:
                last_block_line = last_content_line_idx
            decoded_lines = [item[1] for item in raw_body]
        else:
            # Empty block scalar (possibly only blank lines)
            if content_indent is None:
                trailing_empty = len(leading_blanks)
            last_block_line = header_line_idx + (trailing_empty if chomp == "+" else 0)
            decoded_lines = []

        span_end = self.lines[last_block_line].end
        decoded = _decode_block_scalar(indicator, chomp, decoded_lines, trailing_empty)
        block_indent = content_indent if content_indent is not None else parent_indent + 2
        comment = header_comment or leading_comment
        eid = self._make_entry_id(path_parts)
        self.entries.append(
            Entry(
                entry_id=eid,
                start=span_start,
                end=span_end,
                source=decoded,
                target="",
                key=key_name,
                comment=comment,
                line=ln.lineno,
                meta={
                    "style": "literal" if indicator == "|" else "folded",
                    "chomp": chomp,
                    "explicit_indent": explicit_indent,
                    "block_indent": block_indent,
                    "parent_indent": parent_indent,
                    "header_tail": tail,
                },
            )
        )
        return idx

    def _parse_value(
        self,
        line_idx: int,
        val_col: int,
        parent_indent: int,
        path_parts: List[str],
        key_name: str,
        leading_comment: str,
    ) -> int:
        ln = self.lines[line_idx]
        n = len(ln.raw)
        while val_col < n and ln.raw[val_col] in (" ", "\t"):
            val_col += 1

        # Empty value on this line -> nested block or null
        if val_col >= n or ln.raw[val_col] == "#":
            return self._parse_nested_after_empty(line_idx + 1, parent_indent, path_parts)

        ch = ln.raw[val_col]

        # Anchors (&), aliases (*), tags (!) -> never list, preserve verbatim
        if ch in ("&", "*", "!"):
            rest = ln.raw[val_col:]
            # Consume token (e.g. &anchor, *alias, !!str)
            tok_end = val_col
            while tok_end < n and ln.raw[tok_end] not in (" ", "\t"):
                tok_end += 1
            after_tok = ln.raw[tok_end:].strip()
            if not after_tok or after_tok.startswith("#"):
                # Anchored/tagged nested block -> skip entire block verbatim
                return self._skip_indented_block(line_idx + 1, parent_indent)
            # Anchored/tagged flow collection or quoted or plain scalar on same line
            after_col = tok_end
            while after_col < n and ln.raw[after_col] in (" ", "\t"):
                after_col += 1
            if after_col < n and ln.raw[after_col] in ("{", "["):
                end_off = _scan_flow_end(self.text, ln.start + after_col, ln.lineno)
                return self._line_index_at_offset(end_off, line_idx) + 1
            if after_col < n and ln.raw[after_col] in ('"', "'"):
                end_off = _scan_quoted_end(self.text, ln.start + after_col, ln.raw[after_col], ln.lineno)
                return self._line_index_at_offset(end_off, line_idx) + 1
            if after_col < n and ln.raw[after_col] in ("|", ">"):
                return self._skip_indented_block(line_idx + 1, parent_indent)
            _ = rest
            return line_idx + 1

        # Flow collections ({} / []) -> never list, preserve verbatim
        if ch in ("{", "["):
            end_off = _scan_flow_end(self.text, ln.start + val_col, ln.lineno)
            end_line = self._line_index_at_offset(end_off, line_idx)
            # Check nothing non-comment follows on end_line
            tail = self.text[end_off : self.lines[end_line].end].strip()
            if tail and not tail.startswith("#"):
                raise ParseError(f"Unexpected trailing content after flow collection (line {self.lines[end_line].lineno}).")
            return end_line + 1

        # Block scalar (| or >)
        if ch in ("|", ">"):
            return self._parse_block_scalar(
                line_idx, val_col, parent_indent, path_parts, key_name, leading_comment
            )

        # Double-quoted or single-quoted scalar
        if ch in ('"', "'"):
            abs_start = ln.start + val_col
            abs_end = _scan_quoted_end(self.text, abs_start, ch, ln.lineno)
            end_line = self._line_index_at_offset(abs_end, line_idx)
            tail = self.text[abs_end : self.lines[end_line].end]
            tail_stripped = tail.strip()
            inline_comment = ""
            if tail_stripped:
                if tail_stripped.startswith("#"):
                    inline_comment = tail_stripped[1:].strip()
                else:
                    raise ParseError(
                        f"Unexpected content after closing {ch} quote (line {self.lines[end_line].lineno})."
                    )
            raw_token = self.text[abs_start:abs_end]
            decoded = (
                _decode_double_quoted(raw_token, ln.lineno)
                if ch == '"'
                else _decode_single_quoted(raw_token)
            )
            eid = self._make_entry_id(path_parts)
            self.entries.append(
                Entry(
                    entry_id=eid,
                    start=abs_start,
                    end=abs_end,
                    source=decoded,
                    target="",
                    key=key_name,
                    comment=inline_comment or leading_comment,
                    line=ln.lineno,
                    meta={"style": "double" if ch == '"' else "single"},
                )
            )
            return end_line + 1

        # Unsupported indicator characters starting a plain value
        if ch in ("%", "@", "`", "}", "]", ","):
            raise ParseError(f"Unsupported YAML value syntax starting with {ch!r} (line {ln.lineno}).")

        # Plain scalar (single line; reject ambiguous multiline plain continuations or illegal ': ')
        raw_val = ln.raw[val_col:]
        val_text, rel_end, inline_comment = _strip_plain_comment(raw_val)
        if ": " in val_text or ":\t" in val_text or val_text.endswith(":"):
            raise ParseError(
                f"Illegal unquoted ':' in plain YAML scalar (line {ln.lineno}): {val_text!r}"
            )
        if not val_text or _is_non_string_plain(val_text):
            return line_idx + 1

        # Check if next non-blank line is an indented continuation (unsupported multiline plain scalar)
        next_idx = line_idx + 1
        while next_idx < self.n_lines:
            n_ln = self.lines[next_idx]
            if _is_doc_start(n_ln.raw) or _is_doc_end(n_ln.raw):
                break
            n_ind, n_blank = _leading_indent(n_ln.raw, n_ln.lineno)
            if n_blank:
                next_idx += 1
                continue
            if n_ind > parent_indent:
                raise ParseError(
                    f"Unsupported multiline plain scalar or unexpected indentation (line {n_ln.lineno})."
                )
            break

        eid = self._make_entry_id(path_parts)
        self.entries.append(
            Entry(
                entry_id=eid,
                start=ln.start + val_col,
                end=ln.start + val_col + rel_end,
                source=val_text,
                target="",
                key=key_name,
                comment=inline_comment or leading_comment,
                line=ln.lineno,
                meta={"style": "plain"},
            )
        )
        return line_idx + 1

    def _parse_nested_after_empty(
        self, idx: int, parent_indent: int, path_parts: List[str]
    ) -> int:
        # Peek ahead for first non-blank, non-comment line
        peek = idx
        while peek < self.n_lines:
            ln = self.lines[peek]
            if _is_doc_start(ln.raw) or _is_doc_end(ln.raw):
                return peek
            ind, is_blank = _leading_indent(ln.raw, ln.lineno)
            if is_blank:
                peek += 1
                continue
            # Sequence items under a mapping key may sit at parent_indent (valid YAML!) or > parent_indent
            if ind > parent_indent or (ind == parent_indent and _is_seq_item(ln.raw, ind)):
                return self._parse_block(idx, ind, path_parts)
            return idx
        return idx

    def _parse_block(self, idx: int, expected_indent: int, path_parts: List[str]) -> int:
        # Determine whether this block is a sequence or a mapping by peeking first real line
        peek = idx
        while peek < self.n_lines:
            ln = self.lines[peek]
            if _is_doc_start(ln.raw) or _is_doc_end(ln.raw):
                return peek
            ind, is_blank = _leading_indent(ln.raw, ln.lineno)
            if is_blank:
                peek += 1
                continue
            if ind < expected_indent:
                return peek
            if ind > expected_indent:
                raise ParseError(f"Unexpected indentation at line {ln.lineno}.")
            if _is_seq_item(ln.raw, ind):
                return self._parse_sequence(idx, expected_indent, path_parts)
            return self._parse_mapping(idx, expected_indent, path_parts)
        return self.n_lines

    def _parse_mapping(self, idx: int, indent: int, path_parts: List[str]) -> int:
        pending_comments: List[str] = []
        while idx < self.n_lines:
            ln = self.lines[idx]
            if _is_doc_start(ln.raw) or _is_doc_end(ln.raw):
                return idx
            ind, is_blank = _leading_indent(ln.raw, ln.lineno)
            if is_blank:
                stripped = ln.raw.strip()
                if stripped.startswith("#"):
                    pending_comments.append(stripped[1:].strip())
                else:
                    pending_comments.clear()
                idx += 1
                continue
            if ind < indent:
                return idx
            if ind > indent:
                raise ParseError(f"Unexpected indentation at line {ln.lineno}.")

            # Complex key (? ...) -> reject explicitly
            if ln.raw[ind] == "?" and (ind + 1 == len(ln.raw) or ln.raw[ind + 1] in (" ", "\t")):
                raise ParseError(f"Unsupported YAML explicit key syntax '?' (line {ln.lineno}).")

            parsed_key = _parse_mapping_key(ln.raw, ind, ln.lineno)
            if parsed_key is None:
                raise ParseError(f"Expected mapping key at line {ln.lineno}: {ln.raw!r}")
            key_name, after_colon = parsed_key
            comment = "\n".join(pending_comments)
            pending_comments.clear()
            idx = self._parse_value(
                idx, after_colon, indent, [*path_parts, key_name], key_name, comment
            )
        return idx

    def _parse_sequence(self, idx: int, indent: int, path_parts: List[str]) -> int:
        seq_index = 0
        pending_comments: List[str] = []
        while idx < self.n_lines:
            ln = self.lines[idx]
            if _is_doc_start(ln.raw) or _is_doc_end(ln.raw):
                return idx
            ind, is_blank = _leading_indent(ln.raw, ln.lineno)
            if is_blank:
                stripped = ln.raw.strip()
                if stripped.startswith("#"):
                    pending_comments.append(stripped[1:].strip())
                else:
                    pending_comments.clear()
                idx += 1
                continue
            if ind < indent:
                return idx
            if ind > indent:
                raise ParseError(f"Unexpected indentation in sequence at line {ln.lineno}.")
            if not _is_seq_item(ln.raw, ind):
                # Sequence ended (e.g. sibling mapping key at same indent)
                return idx

            item_label = f"[{seq_index}]"
            if path_parts:
                item_path = [*path_parts[:-1], f"{path_parts[-1]}{item_label}"]
            else:
                item_path = [item_label]
            seq_index += 1
            comment = "\n".join(pending_comments)
            pending_comments.clear()

            col = ind + 1
            n = len(ln.raw)
            while col < n and ln.raw[col] in (" ", "\t"):
                col += 1
            if col >= n or ln.raw[col] == "#":
                idx = self._parse_nested_after_empty(idx + 1, indent, item_path)
                continue

            # Compact nested mapping item: "- key: value"
            compact_key = _parse_mapping_key(ln.raw, col, ln.lineno)
            if compact_key is not None:
                k_name, after_colon = compact_key
                idx = self._parse_value(
                    idx, after_colon, col, [*item_path, k_name], k_name, comment
                )
                # Parse any sibling keys belonging to this compact mapping at indent == col
                idx = self._parse_mapping(idx, col, item_path)
                continue

            # Compact nested sequence item: "- - value" -> unsupported, fail closed
            if _is_seq_item(ln.raw, col):
                raise ParseError(f"Unsupported nested inline sequence '- -' (line {ln.lineno}).")

            idx = self._parse_value(idx, col, indent, item_path, item_label, comment)
        return idx

    def parse(self) -> List[Entry]:
        idx = 0
        seen_content_in_doc = False
        while idx < self.n_lines:
            ln = self.lines[idx]
            if _is_doc_start(ln.raw):
                if seen_content_in_doc or self.doc_index > 0:
                    self.doc_index += 1
                seen_content_in_doc = False
                # Inline directive/value after "---"
                rest = ln.raw[3:].strip()
                if rest and not rest.startswith("#"):
                    raise ParseError(f"Unsupported inline document value after '---' (line {ln.lineno}).")
                idx += 1
                continue
            if _is_doc_end(ln.raw):
                seen_content_in_doc = True
                idx += 1
                continue
            ind, is_blank = _leading_indent(ln.raw, ln.lineno)
            if is_blank:
                idx += 1
                continue
            # Reject YAML directives (%YAML / %TAG) we don't implement
            if ind == 0 and ln.raw.startswith("%"):
                raise ParseError(f"Unsupported YAML directive at line {ln.lineno}: {ln.raw!r}")
            seen_content_in_doc = True
            idx = self._parse_block(idx, ind, [])
        return self.entries


def _has_block_unsafe_control_chars(val: str) -> bool:
    for ch in val:
        code = ord(ch)
        if ch in ("\n", "\t"):
            continue
        if code < 0x20 or code == 0x7F or ch in ("\u0085", "\u2028", "\u2029"):
            return True
    return False


def _render_block_scalar(entry: Entry, new_val: str, nl: str) -> str:
    if _has_block_unsafe_control_chars(new_val):
        return _encode_double_quoted(new_val)

    style = str(entry.meta.get("style") or "literal")
    orig_chomp = str(entry.meta.get("chomp") or "")
    block_indent = int(entry.meta.get("block_indent") or 2)
    parent_indent = int(entry.meta.get("parent_indent") or 0)
    header_tail = str(entry.meta.get("header_tail") or "")
    indent_prefix = " " * block_indent

    # Count trailing newlines in new_val
    trailing_nls = 0
    while trailing_nls < len(new_val) and new_val[len(new_val) - 1 - trailing_nls] == "\n":
        trailing_nls += 1
    core = new_val[: len(new_val) - trailing_nls] if trailing_nls else new_val

    if not core:
        # Empty or newlines-only value
        if trailing_nls == 0:
            chomp = "-" if orig_chomp == "-" else ""
            ind = "|" if style == "literal" else ">"
            return f"{ind}{chomp}{header_tail}"
        return _encode_double_quoted(new_val)

    # Choose chomp compatible with trailing_nls (preferring original chomp when exact)
    if trailing_nls == 0:
        chomp = "-"
        extra_blank_lines = 0
    elif trailing_nls == 1:
        chomp = "+" if orig_chomp == "+" else ""
        extra_blank_lines = 0
    else:
        chomp = "+"
        extra_blank_lines = trailing_nls - 1

    # Explicit indentation indicator needed if first non-empty line starts with spaces
    explicit_ind = ""
    core_lines = core.split("\n")
    first_non_empty = next((ln for ln in core_lines if ln != ""), "")
    if first_non_empty.startswith(" "):
        delta = block_indent - parent_indent
        if 1 <= delta <= 9:
            explicit_ind = str(delta)
        else:
            return _encode_double_quoted(new_val)

    if style == "folded":
        # Encode paragraphs separated by blank lines so YAML folded decoding reproduces new_val exactly
        folded_lines: List[str] = []
        idx = 0
        total = len(core_lines)
        while idx < total:
            line = core_lines[idx]
            folded_lines.append(line)
            if idx + 1 < total:
                next_line = core_lines[idx + 1]
                # Between two non-empty, non-more-indented lines, folded > needs an empty line
                # to represent a single literal '\n'.
                cur_more = bool(line) and line[0] in (" ", "\t")
                nxt_more = bool(next_line) and next_line[0] in (" ", "\t")
                if line != "" and next_line != "" and not cur_more and not nxt_more:
                    folded_lines.append("")
                elif line != "" and next_line == "" and not cur_more:
                    # One blank line already follows; folded collapses 1 blank -> 1 '\n',
                    # so add 1 extra blank line to preserve the blank line as '\n\n'!
                    folded_lines.append("")
            idx += 1

        # Verify folded decoding reproduces new_val byte-for-byte; otherwise fall back safely
        if _decode_block_scalar(">", chomp, folded_lines, extra_blank_lines) == new_val:
            header = f">{explicit_ind}{chomp}{header_tail}"
            rendered_lines = [header]
            for fl in folded_lines:
                rendered_lines.append(f"{indent_prefix}{fl}" if fl else "")
            for _ in range(extra_blank_lines):
                rendered_lines.append("")
            return nl.join(rendered_lines)
        # Fallback to double-quoted if folded > cannot represent exact whitespace/newlines
        return _encode_double_quoted(new_val)

    # Literal block scalar (|)
    header = f"|{explicit_ind}{chomp}{header_tail}"
    rendered_lines = [header]
    for cl in core_lines:
        rendered_lines.append(f"{indent_prefix}{cl}" if cl else "")
    for _ in range(extra_blank_lines):
        rendered_lines.append("")
    return nl.join(rendered_lines)


def _render_yaml_value(entry: Entry, new_val: str, nl: str) -> str:
    style = str(entry.meta.get("style") or "plain")
    if style == "double":
        return _encode_double_quoted(new_val)
    if style == "single":
        if _can_single_quote(new_val):
            return _encode_single_quoted(new_val)
        return _encode_double_quoted(new_val)
    if style in ("literal", "folded"):
        return _render_block_scalar(entry, new_val, nl)
    # Plain style: keep plain when safe, otherwise upgrade to double-quoted
    if _needs_double_quote_from_plain(new_val):
        return _encode_double_quoted(new_val)
    return new_val


def read(data: bytes) -> List[Entry]:
    """Read all translatable string entries from a YAML key-value / i18n file."""
    text, _enc, _bom = decode_strict(data)
    return _YamlParser(text).parse()


def write(data: bytes, edits: EditSpec) -> bytes:
    """Apply span edits to a YAML file, preserving untouched bytes verbatim."""
    text, encoding, bom = decode_strict(data)
    entries = _YamlParser(text).parse()
    nl = detect_newline(text)
    return apply_span_edits(
        data,
        text,
        encoding,
        bom,
        entries,
        edits,
        lambda entry, val: _render_yaml_value(entry, val, nl),
    )


__all__ = ["read", "write"]
