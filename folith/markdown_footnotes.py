"""Pre-parse guard so CommonMark never swallows Markdown footnote definitions.

In plain CommonMark (without a footnote plugin), a footnote definition whose
body has no unquoted second whitespace-separated token — such as
``[^1]: 这是中文脚注。``, ``[^1]: Ibid.``, or ``[^1]: https://example.com`` —
is valid link-reference-definition syntax (CommonMark §4.7).  The parser
silently drops the entire definition line and rewrites body references
``[^1]`` into hyperlinks whose visible text collapses to ``^1``.

Escaping the leading ``[`` of top-level (0-3 leading spaces) footnote
definitions ``[^label]:`` to ``\\[^label]:`` outside fenced/indented code
blocks and inline code spans prevents link-reference matching while keeping
line counts, rendered text, and regular ``[a]: https://...`` link definitions
completely unchanged.
"""
from __future__ import annotations

import re

_FENCE_OPEN_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_FOOTNOTE_DEF_LINE_RE = re.compile(r"^( {0,3})(\[\^[^\s\[\]\r\n]+\]:)")
_UNPROTECT_DEF_LINE_RE = re.compile(r"^( {0,3})\\(\[\^[^\s\[\]\r\n]+\]:)")
_BLOCK_BREAK_RE = re.compile(r"^ {0,3}(?:#{1,6}(?:[ \t]|$)|(?:[-*_][ \t]*){3,}$)")


def _is_fence_close(line: str, fence_char: str, fence_len: int) -> bool:
    stripped = line.rstrip("\r\n")
    m = re.match(r"^ {0,3}(`{3,}|~{3,})[ \t]*$", stripped)
    if not m:
        return False
    marker = m.group(1)
    return marker[0] == fence_char and len(marker) >= fence_len


def _has_matching_backticks(lines: list[str], start_line: int, start_col: int, run_len: int) -> bool:
    """Return True if a backtick run of exact length *run_len* closes before paragraph end."""
    for li in range(start_line, len(lines)):
        raw = lines[li].rstrip("\r\n")
        if li > start_line:
            if not raw.strip() or _BLOCK_BREAK_RE.match(raw):
                return False
            fm = _FENCE_OPEN_RE.match(raw)
            if fm and (fm.group(1)[0] == "~" or "`" not in fm.group(2)):
                return False
        col = start_col if li == start_line else 0
        n = len(raw)
        while col < n:
            if raw[col] == "`":
                end = col
                while end < n and raw[end] == "`":
                    end += 1
                if end - col == run_len:
                    return True
                col = end
            else:
                col += 1
    return False


def _advance_inline_code_state(lines: list[str], line_idx: int, open_bt: int) -> int:
    """Advance CommonMark inline backtick span state across ``lines[line_idx]``."""
    raw = lines[line_idx].rstrip("\r\n")
    col = 0
    n = len(raw)
    while col < n:
        ch = raw[col]
        if open_bt == 0 and ch == "\\" and col + 1 < n:
            col += 2
            continue
        if ch == "`":
            end = col
            while end < n and raw[end] == "`":
                end += 1
            run_len = end - col
            if open_bt == 0:
                if _has_matching_backticks(lines, line_idx, end, run_len):
                    open_bt = run_len
            elif run_len == open_bt:
                open_bt = 0
            col = end
        else:
            col += 1
    return open_bt


def protect_markdown_footnote_definitions(text: str) -> str:
    """Escape line-start ``[^label]:`` outside code blocks and inline code spans."""
    if "[^" not in text:
        return text

    lines = text.splitlines(keepends=True)
    out: list[str] = []
    fence_char = ""
    fence_len = 0
    open_bt = 0

    for idx, line in enumerate(lines):
        stripped = line.rstrip("\r\n")
        if fence_char:
            out.append(line)
            if _is_fence_close(line, fence_char, fence_len):
                fence_char = ""
                fence_len = 0
            continue

        if not stripped.strip():
            open_bt = 0
            out.append(line)
            continue

        if open_bt == 0:
            fm = _FENCE_OPEN_RE.match(stripped)
            if fm and (fm.group(1)[0] == "~" or "`" not in fm.group(2)):
                fence_char = fm.group(1)[0]
                fence_len = len(fm.group(1))
                out.append(line)
                continue
            if _BLOCK_BREAK_RE.match(stripped):
                out.append(line)
                continue
            if _FOOTNOTE_DEF_LINE_RE.match(line):
                out.append(_FOOTNOTE_DEF_LINE_RE.sub(r"\1\\\2", line, count=1))
            else:
                out.append(line)
        else:
            out.append(line)

        open_bt = _advance_inline_code_state(lines, idx, open_bt)

    return "".join(out)


def unprotect_markdown_footnote_definitions(text: str) -> str:
    """Reverse ``protect_markdown_footnote_definitions`` on line-start ``\\[^label]:``."""
    if r"\[^" not in text:
        return text
    return "".join(
        _UNPROTECT_DEF_LINE_RE.sub(r"\1\2", line, count=1)
        for line in text.splitlines(keepends=True)
    )


__all__ = [
    "protect_markdown_footnote_definitions",
    "unprotect_markdown_footnote_definitions",
]
