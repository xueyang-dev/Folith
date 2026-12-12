"""Plain-text release highlights for the sidebar update popover (#518).

A GitHub release body is markdown written by a human: headings, bullets, links,
images and sometimes raw HTML.  The sidebar only has room for a short, safe
"Highlights" block, so this module extracts that section, strips the markup and
caps the length.  It is Qt-free and has no I/O, so it can be unit-tested without
a window and without the network.
"""
from __future__ import annotations

import html
import re

#: Enough for a few bullets in a 400px-wide popover; the full notes stay one
#: click away ("View full release notes").
MAX_HIGHLIGHTS = 900

_HEADING = re.compile(r"^(?P<level>#{1,6})[ \t]+(?P<title>.*?)[ \t]*#*[ \t]*$")
_HIGHLIGHT_TITLES = (re.compile(r"highlights?|亮点|更新亮点|本次更新|更新内容",
                                re.IGNORECASE),
                     # "What's new" is the same idea under a different heading;
                     # it is only used when the body has no explicit Highlights.
                     re.compile(r"what'?s new", re.IGNORECASE))
_SCRIPT = re.compile(r"<(?:script|style)\b[^>]*>.*?</(?:script|style)>",
                     re.IGNORECASE | re.DOTALL)
_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
_IMAGE = re.compile(r"!\[(?P<alt>[^\]]*)\]\([^)]*\)")
_LINK = re.compile(r"\[(?P<text>[^\]]+)\]\((?P<url>[^)\s]+)[^)]*\)")
_AUTOLINK = re.compile(r"<((?:https?|mailto):[^>\s]+)>", re.IGNORECASE)
_TAG = re.compile(r"</?[A-Za-z][^>]*>")
_ITALIC = re.compile(r"(?<!\*)\*(?!\s)([^*\n]+?)(?<!\s)\*(?!\*)")
_UNDERSCORE_ITALIC = re.compile(r"(?<![_\w])_(?!\s)([^_\n]+?)(?<!\s)_(?![_\w])")


def _headings(lines: list[str]) -> list[tuple[int, int, str]]:
    found: list[tuple[int, int, str]] = []
    for index, raw in enumerate(lines):
        match = _HEADING.match(raw.strip())
        if match:
            found.append((index, len(match.group("level")), match.group("title")))
    return found


def highlight_section(body: str) -> str:
    """The text under a "Highlights" heading, or "" when the body has none."""
    lines = str(body or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    start = level = 0
    for pattern in _HIGHLIGHT_TITLES:
        for index, depth, title in _headings(lines):
            if pattern.search(title):
                start, level = index + 1, depth
                break
        if start:
            break
    if not start:
        return ""
    end = len(lines)
    for index, depth, _title in _headings(lines):
        if index >= start and depth <= level:
            end = index
            break
    return "\n".join(lines[start:end]).strip()


def sanitize(text: str, *, max_chars: int = MAX_HIGHLIGHTS) -> str:
    """Markdown/HTML → plain text, blank-line-normalised and length-capped."""
    value = str(text or "")[:20_000]
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    value = _SCRIPT.sub("", value)
    value = _COMMENT.sub("", value)
    value = _IMAGE.sub(lambda m: m.group("alt").strip(), value)
    value = _LINK.sub(lambda m: m.group("text").strip() or m.group("url"), value)
    value = _AUTOLINK.sub(lambda m: m.group(1), value)
    value = _TAG.sub("", value)
    value = html.unescape(value)

    out: list[str] = []
    in_fence = False
    for raw in value.split("\n"):
        stripped = raw.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        heading = _HEADING.match(stripped)
        if heading:
            stripped = heading.group("title").strip()
        stripped = re.sub(r"^[-*+]\s+", "• ", stripped)
        stripped = stripped.replace("**", "").replace("__", "").replace("`", "")
        stripped = _ITALIC.sub(r"\1", stripped)
        stripped = _UNDERSCORE_ITALIC.sub(r"\1", stripped)
        out.append(stripped.rstrip())
    text = "\n".join(out)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return _cap(text, max_chars)


def _cap(text: str, max_chars: int) -> str:
    limit = max(40, int(max_chars))
    if len(text) <= limit:
        return text
    cut = text[:limit]
    # Prefer a line boundary, then a space, so the popover never ends mid-word.
    for separator in ("\n", " "):
        at = cut.rfind(separator)
        if at >= limit // 2:
            cut = cut[:at]
            break
    return cut.rstrip() + "…"


def highlights(body: str, *, max_chars: int = MAX_HIGHLIGHTS) -> str:
    """The release's Highlights section as capped plain text.

    Falls back to the whole body so a release without the conventional heading
    still shows something rather than an empty popover.
    """
    section = highlight_section(body)
    return sanitize(section or body, max_chars=max_chars)
