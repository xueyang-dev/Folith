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


# ---------------------------------------------------------------------------
# Rich release notes card (#518 updated UI design)
# ---------------------------------------------------------------------------

MAX_RICH_CHARS = 4000
_SAFE_LINK = re.compile(r"^https?://|^mailto:", re.IGNORECASE)


def _inline_markdown(text: str) -> str:
    escaped = html.escape(text, quote=True)
    # Links are converted before emphasis/code so URLs keep their shape; only
    # web/mail links survive, everything else becomes plain text.
    def link(match: re.Match[str]) -> str:
        label, url = match.group("text"), match.group("url")
        if not _SAFE_LINK.match(html.unescape(url)):
            return label
        return f'<a href="{url}">{label}</a>'
    escaped = re.sub(
        r"\[(?P<text>[^\]]+)\]\((?P<url>[^)\s]+)[^)]*\)", link, escaped)
    escaped = re.sub(
        r"&lt;((?:https?|mailto):[^&\s]+)&gt;",
        lambda m: (f'<a href="{m.group(1)}">{m.group(1)}</a>'
                   if _SAFE_LINK.match(html.unescape(m.group(1))) else m.group(0)),
        escaped, flags=re.IGNORECASE)
    escaped = re.sub(r"`([^`\n]+)`", r"<code>\1</code>", escaped)
    escaped = re.sub(r"\*\*([^*\n]+)\*\*", r"<strong>\1</strong>", escaped)
    escaped = re.sub(r"(?<!\*)\*([^*\n]+)\*(?!\*)", r"<em>\1</em>", escaped)
    return escaped


def markdown_html(body: str, *, max_chars: int = MAX_RICH_CHARS) -> str:
    """Render release highlights as small, sanitized HTML for QTextBrowser."""
    raw = str(body or "")
    raw = raw[:20_000]
    raw = _SCRIPT.sub("", raw)
    raw = _COMMENT.sub("", raw)
    raw = _IMAGE.sub(lambda m: m.group("alt").strip(), raw)
    raw = _TAG.sub("", raw)
    raw = raw.replace("\r\n", "\n").replace("\r", "\n")
    if len(raw) > max_chars:
        raw = raw[:max_chars].rstrip() + "…"
    blocks: list[str] = []
    bullets: list[str] = []
    para: list[str] = []

    def flush_para() -> None:
        if para:
            blocks.append("<p>" + "<br>".join(_inline_markdown(line)
                                                for line in para) + "</p>")
            para.clear()

    def flush_bullets() -> None:
        if bullets:
            blocks.append("<ul>" + "".join(
                f"<li>{_inline_markdown(item)}</li>" for item in bullets) + "</ul>")
            bullets.clear()

    for line in raw.split("\n"):
        stripped = line.strip()
        if not stripped:
            flush_para()
            flush_bullets()
            continue
        heading = _HEADING.match(stripped)
        if heading:
            flush_para()
            flush_bullets()
            level = min(6, max(1, len(heading.group("level"))))
            blocks.append(f"<h{level}>{_inline_markdown(heading.group('title'))}</h{level}>")
            continue
        if stripped.startswith("```"):
            flush_para()
            flush_bullets()
            continue
        if re.match(r"^[-*+]\s+", stripped):
            flush_para()
            bullets.append(re.sub(r"^[-*+]\s+", "", stripped))
            continue
        flush_bullets()
        para.append(stripped)
    flush_para()
    flush_bullets()
    return "".join(blocks)
