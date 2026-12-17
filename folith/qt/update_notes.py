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
from urllib.parse import urlsplit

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
_BOLD = re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*|__(?=\S)(.+?)(?<=\S)__")
_INLINE_CODE = re.compile(r"`([^`\n]+)`")
_ORDERED_ITEM = re.compile(r"^\d+[.)]\s+(.*)$")
_UNORDERED_ITEM = re.compile(r"^[-*+]\s+(.*)$")
_SAFE_LINK_SCHEMES = frozenset({"https", "http"})
MAX_DIALOG_NOTES = 20_000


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


def format_bytes(size: int | float) -> str:
    """Human-readable byte size for update progress (e.g. ``82.0 MB``)."""
    value = max(0.0, float(size or 0))
    if value < 1024:
        return f"{int(value)} B"
    if value < 1024 * 1024:
        return f"{value / 1024:.1f} KB"
    if value < 1024 * 1024 * 1024:
        return f"{value / (1024 * 1024):.1f} MB"
    return f"{value / (1024 * 1024 * 1024):.2f} GB"


def _render_inline(text: str, *, code_bg: str, code_fg: str, link_fg: str) -> str:
    """Escape raw text and convert safe inline Markdown to HTML."""
    # Protect inline code spans first so markers inside code are not formatted.
    code_tokens: list[str] = []

    def _stash_code(match: re.Match[str]) -> str:
        escaped = html.escape(match.group(1), quote=True)
        pill = (
            f'<code style="background:{code_bg}; color:{code_fg}; '
            f'padding:1px 5px; border-radius:4px; font-family:monospace;">'
            f'{escaped}</code>'
        )
        code_tokens.append(pill)
        return f"\x00CODE{len(code_tokens) - 1}\x00"

    working = _INLINE_CODE.sub(_stash_code, text)

    # Protect markdown links with strict scheme validation (https/http only).
    link_tokens: list[str] = []

    def _stash_link(match: re.Match[str]) -> str:
        label = html.escape(match.group("text").strip(), quote=True)
        url = match.group("url").strip()
        try:
            parsed = urlsplit(url)
        except ValueError:
            return label
        if parsed.scheme.lower() in _SAFE_LINK_SCHEMES and parsed.netloc:
            safe_url = html.escape(url, quote=True)
            anchor = (
                f'<a href="{safe_url}" style="color:{link_fg}; '
                f'text-decoration:underline;">{label or safe_url}</a>'
            )
            link_tokens.append(anchor)
            return f"\x00LINK{len(link_tokens) - 1}\x00"
        return label

    working = _IMAGE.sub(lambda m: m.group("alt").strip(), working)
    working = _LINK.sub(_stash_link, working)
    working = _AUTOLINK.sub(lambda m: m.group(1), working)
    working = _TAG.sub("", working)
    working = html.escape(html.unescape(working), quote=True)

    working = _BOLD.sub(lambda m: f"<b>{m.group(1) or m.group(2)}</b>", working)
    working = _ITALIC.sub(r"<i>\1</i>", working)
    working = _UNDERSCORE_ITALIC.sub(r"<i>\1</i>", working)

    for idx, anchor in enumerate(link_tokens):
        working = working.replace(f"\x00LINK{idx}\x00", anchor)
    for idx, pill in enumerate(code_tokens):
        working = working.replace(f"\x00CODE{idx}\x00", pill)
    return working


def render_html(body: str, *, colors: dict[str, str] | None = None,
                max_chars: int = MAX_DIALOG_NOTES) -> str:
    """Convert GitHub release Markdown to safe rich HTML for ``QTextBrowser``.

    All raw HTML tags, ``<script>`` / ``<style>`` blocks, comments, and
    non-HTTP(S) links are stripped or escaped before formatting.
    """
    palette = colors or {}
    code_bg = palette.get("code_bg", "rgba(128,128,128,0.14)")
    code_fg = palette.get("code_fg", "inherit")
    link_fg = palette.get("link_fg", "#2563eb")
    heading_fg = palette.get("heading_fg", "inherit")

    raw = str(body or "")[:max_chars]
    raw = raw.replace("\r\n", "\n").replace("\r", "\n")
    raw = _SCRIPT.sub("", raw)
    raw = _COMMENT.sub("", raw)

    blocks: list[str] = []
    paragraph: list[str] = []
    list_tag: str | None = None
    list_items: list[str] = []
    in_fence = False
    fence_lines: list[str] = []

    def flush_paragraph() -> None:
        if not paragraph:
            return
        joined = "<br/>".join(
            _render_inline(line, code_bg=code_bg, code_fg=code_fg, link_fg=link_fg)
            for line in paragraph
        )
        blocks.append(f'<p style="margin:0 0 10px 0; line-height:1.55;">{joined}</p>')
        paragraph.clear()

    def flush_list() -> None:
        nonlocal list_tag
        if not list_items or list_tag is None:
            list_tag = None
            list_items.clear()
            return
        items_html = "".join(
            f'<li style="margin:0 0 4px 0; line-height:1.5;">{item}</li>'
            for item in list_items
        )
        blocks.append(f'<{list_tag} style="margin:0 0 10px 0; padding-left:18px;">{items_html}</{list_tag}>')
        list_tag = None
        list_items.clear()

    def flush_fence() -> None:
        if not fence_lines:
            return
        escaped = html.escape("\n".join(fence_lines), quote=True)
        blocks.append(
            f'<pre style="margin:0 0 10px 0; padding:8px 10px; '
            f'background:{code_bg}; color:{code_fg}; border-radius:6px; '
            f'font-family:monospace; white-space:pre-wrap;">{escaped}</pre>'
        )
        fence_lines.clear()

    for raw_line in raw.split("\n"):
        stripped = raw_line.strip()
        if stripped.startswith("```"):
            flush_paragraph()
            flush_list()
            if in_fence:
                flush_fence()
                in_fence = False
            else:
                in_fence = True
            continue
        if in_fence:
            fence_lines.append(raw_line)
            continue
        if not stripped:
            flush_paragraph()
            flush_list()
            continue
        heading = _HEADING.match(stripped)
        if heading:
            flush_paragraph()
            flush_list()
            level = min(3, len(heading.group("level")))
            size = {1: "15px", 2: "14px", 3: "13px"}[level]
            title_html = _render_inline(
                heading.group("title").strip(),
                code_bg=code_bg, code_fg=code_fg, link_fg=link_fg,
            )
            blocks.append(
                f'<p style="margin:8px 0 6px 0; font-size:{size}; '
                f'font-weight:600; color:{heading_fg};">{title_html}</p>'
            )
            continue
        unordered = _UNORDERED_ITEM.match(stripped)
        if unordered:
            flush_paragraph()
            if list_tag != "ul":
                flush_list()
                list_tag = "ul"
            list_items.append(_render_inline(
                unordered.group(1), code_bg=code_bg, code_fg=code_fg, link_fg=link_fg))
            continue
        ordered = _ORDERED_ITEM.match(stripped)
        if ordered:
            flush_paragraph()
            if list_tag != "ol":
                flush_list()
                list_tag = "ol"
            list_items.append(_render_inline(
                ordered.group(1), code_bg=code_bg, code_fg=code_fg, link_fg=link_fg))
            continue
        flush_list()
        paragraph.append(stripped)

    if in_fence:
        flush_fence()
    flush_paragraph()
    flush_list()
    return "".join(blocks)
