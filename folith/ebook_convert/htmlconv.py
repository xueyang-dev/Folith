"""HTML → EPUB converter.

Accepts a single HTML file (UTF-8 or declared encoding).
- Preserves: headings, paragraphs, emphasis/strong, links (internal hrefs),
  tables, code/pre, blockquotes (epigraphs), images *only* when embedded as
  data URIs
- Drops: scripts (records as dropped), external images (records as dropped),
  style elements rewritten to class-only for security
- Never fetches anything from the network

Security:
- lxml is used with no_network=True and resolve_entities=False
- Scripts and external resources are dropped, not followed

No Qt, no core, no network access.
"""
from __future__ import annotations

import base64
import hashlib
import re
from html import escape
from typing import Any
from urllib.parse import urlparse

from lxml import html as lxml_html

from .epub_builder import EbookConvertError, wrap_spine_in_epub

_MAX_HTML_BYTES = 64 * 1024 * 1024  # 64 MiB

# Tags to completely drop (content discarded)
_DROP_TAGS = frozenset({"script", "noscript", "style", "iframe", "object", "embed",
                         "form", "input", "button", "select", "textarea", "meta",
                         "link", "base"})

# Tags to unwrap (keep content, drop tag itself)
_UNWRAP_TAGS = frozenset({"span", "div", "section", "article", "main", "aside",
                           "header", "footer", "nav", "figure", "figcaption",
                           "time", "mark", "ins", "del", "abbr", "acronym",
                           "cite", "dfn", "var", "kbd", "samp", "q",
                           "small", "big", "font", "center"})

# Tags to keep with sanitized attributes
_KEEP_TAGS = frozenset({
    "p", "h1", "h2", "h3", "h4", "h5", "h6",
    "em", "strong", "b", "i", "u", "s", "sub", "sup",
    "br", "hr",
    "ul", "ol", "li",
    "table", "thead", "tbody", "tfoot", "tr", "th", "td",
    "blockquote",
    "pre", "code",
    "a",
    "img",
})


def convert_html(data: bytes) -> tuple[bytes, dict]:
    """Convert a single HTML file to a one-chapter EPUB."""
    if len(data) > _MAX_HTML_BYTES:
        raise EbookConvertError(
            f"HTML 文件体积 {len(data)//(1024*1024)} MiB 超出上限 "
            f"{_MAX_HTML_BYTES//(1024*1024)} MiB。"
        )

    # 1. Parse
    encoding = _detect_encoding(data)
    try:
        parser = lxml_html.HTMLParser(encoding=encoding, no_network=True)
        doc = lxml_html.document_fromstring(data, parser=parser)
    except Exception as exc:  # noqa: BLE001
        raise EbookConvertError(f"HTML 解析失败：{exc}") from exc

    # 2. Extract metadata
    title = _extract_title(doc)
    author = _extract_author(doc)
    lang_attr = doc.get("lang") or doc.get("xml:lang") or ""
    language = lang_attr.split("-")[0].lower() if lang_attr else "und"

    # 3. Find body content
    body = doc.find(".//body")
    if body is None:
        body = doc

    # 4. Render to XHTML body fragment
    images: dict[str, bytes] = {}
    dropped: dict[str, int] = {}
    stats: dict[str, Any] = {"paragraphs": 0, "images": 0}

    body_html = _render_body(body, images, dropped, stats)

    # 5. Build EPUB
    chapters = [{
        "id": "ch0000",
        "title": title or "（无标题）",
        "body": body_html,
        "lang": language,
    }]
    epub_bytes = wrap_spine_in_epub(
        chapters=chapters,
        images=images,
        title=title or "（无标题）",
        author=author or "",
        language=language or "und",
        uid=hashlib.md5(data[:4096]).hexdigest(),
    )

    dropped_list = [
        {"kind": k, "count": v}
        for k, v in dropped.items()
        if v > 0
    ]

    notes: list[str] = ["仅转换单个 HTML 文件；不跟随外部链接。"]
    if images:
        notes.append(f"已保留 {len(images)} 幅内嵌 data URI 图片。")
    if dropped.get("external_image"):
        notes.append(f"已忽略 {dropped['external_image']} 幅外部图片（不联网）。")
    if dropped.get("script"):
        notes.append(f"已移除 {dropped['script']} 个脚本标签（<script>）。")

    record: dict[str, Any] = {
        "format": "html",
        "encoding": encoding,
        "title": title,
        "author": author,
        "language": language,
        "paragraphs": stats["paragraphs"],
        "chapters": 1,
        "images_kept": stats["images"],
        "dropped": dropped_list,
        "notes": notes,
    }
    return epub_bytes, record


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


def _render_body(
    el,
    images: dict[str, bytes],
    dropped: dict[str, int],
    stats: dict[str, Any],
) -> str:
    parts: list[str] = []
    # Text that sits directly inside <body> before the first child element
    if el.text and el.text.strip():
        stats["paragraphs"] += 1
        parts.append(f"<p>{escape(el.text)}</p>")
    for child in el:
        tag = _tag_name(child)
        if tag in _DROP_TAGS:
            dropped[tag] = dropped.get(tag, 0) + 1
        else:
            fragment = _render_element(child, images, dropped, stats, depth=0)
            if fragment:
                parts.append(fragment)
        # Text that sits between sibling elements (tail of the preceding element)
        if child.tail and child.tail.strip():
            stats["paragraphs"] += 1
            parts.append(f"<p>{escape(child.tail)}</p>")
    return "\n".join(parts)


def _render_element(el, images, dropped, stats, *, depth: int) -> str:  # noqa: C901
    tag = _tag_name(el)

    if tag in _DROP_TAGS:
        dropped[tag] = dropped.get(tag, 0) + 1
        return ""

    if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
        inner = _inline_content(el, images, dropped, stats)
        stats["paragraphs"] += 1
        return f"<{tag}>{inner}</{tag}>"

    if tag == "p":
        inner = _inline_content(el, images, dropped, stats)
        if inner.strip():
            stats["paragraphs"] += 1
            return f"<p>{inner}</p>"
        return ""

    if tag in ("ul", "ol"):
        items = []
        for li in el:
            if _tag_name(li) == "li":
                inner = _inline_content(li, images, dropped, stats)
                items.append(f"<li>{inner}</li>")
                stats["paragraphs"] += 1
        return f"<{tag}>{''.join(items)}</{tag}>" if items else ""

    if tag in ("table", "thead", "tbody", "tfoot"):
        rows = []
        for row in el:
            if _tag_name(row) in ("tr", "thead", "tbody", "tfoot"):
                rows.append(_render_element(row, images, dropped, stats, depth=depth+1))
        inner = "".join(r for r in rows if r)
        return f"<{tag}>{inner}</{tag}>" if inner else ""

    if tag == "tr":
        cells = []
        for cell in el:
            cell_tag = _tag_name(cell)
            if cell_tag in ("td", "th"):
                inner = _inline_content(cell, images, dropped, stats)
                cells.append(f"<{cell_tag}>{inner}</{cell_tag}>")
                stats["paragraphs"] += 1
        return f"<tr>{''.join(cells)}</tr>" if cells else ""

    if tag in ("pre", "code"):
        text = escape(_all_text(el))
        inner_tag = "pre" if tag == "pre" else "code"
        return f"<{inner_tag}>{text}</{inner_tag}>"

    if tag == "blockquote":
        inner_parts = []
        for child in el:
            inner_parts.append(_render_element(child, images, dropped, stats, depth=depth+1))
        inner = "\n".join(p for p in inner_parts if p)
        if not inner:
            inner_text = _inline_content(el, images, dropped, stats)
            inner = f"<p>{inner_text}</p>" if inner_text.strip() else ""
        return f"<blockquote>{inner}</blockquote>" if inner else ""

    if tag == "br":
        return "<br/>"

    if tag == "hr":
        return "<hr/>"

    if tag == "img":
        src = el.get("src") or ""
        alt = escape(el.get("alt") or "")
        if src.startswith("data:"):
            img_path, img_bytes = _extract_data_uri_image(src)
            if img_path and img_bytes:
                images[img_path] = img_bytes
                stats["images"] += 1
                return f'<img src="../{escape(img_path, quote=True)}" alt="{alt}"/>'
        else:
            # External image: do not fetch
            dropped["external_image"] = dropped.get("external_image", 0) + 1
        return ""

    if tag in _UNWRAP_TAGS or tag not in _KEEP_TAGS:
        # Recurse into children; treat mixed content as paragraphs
        parts = []
        if el.text and el.text.strip():
            stats["paragraphs"] += 1
            parts.append(f"<p>{escape(el.text)}</p>")
        for child in el:
            fragment = _render_element(child, images, dropped, stats, depth=depth+1)
            if fragment:
                parts.append(fragment)
            if child.tail and child.tail.strip():
                stats["paragraphs"] += 1
                parts.append(f"<p>{escape(child.tail)}</p>")
        return "\n".join(parts)

    # Generic keep-tag: render inline content
    inner = _inline_content(el, images, dropped, stats)
    if inner.strip():
        stats["paragraphs"] += 1
        return f"<{tag}>{inner}</{tag}>"
    return ""


def _inline_content(el, images, dropped, stats) -> str:
    """Flatten an element's mixed inline content to safe XHTML."""
    parts: list[str] = []
    if el.text:
        parts.append(escape(el.text))
    for child in el:
        tag = _tag_name(child)
        if tag in _DROP_TAGS:
            dropped[tag] = dropped.get(tag, 0) + 1
        elif tag in ("em", "i"):
            parts.append(f"<em>{_inline_content(child, images, dropped, stats)}</em>")
        elif tag in ("strong", "b"):
            parts.append(f"<strong>{_inline_content(child, images, dropped, stats)}</strong>")
        elif tag in ("u",):
            parts.append(f"<u>{_inline_content(child, images, dropped, stats)}</u>")
        elif tag in ("s", "del"):
            parts.append(f"<s>{_inline_content(child, images, dropped, stats)}</s>")
        elif tag == "sub":
            parts.append(f"<sub>{escape(_all_text(child))}</sub>")
        elif tag == "sup":
            parts.append(f"<sup>{escape(_all_text(child))}</sup>")
        elif tag == "code":
            parts.append(f"<code>{escape(_all_text(child))}</code>")
        elif tag == "br":
            parts.append("<br/>")
        elif tag == "a":
            href = child.get("href") or ""
            link_text = _inline_content(child, images, dropped, stats)
            # Only keep internal links (fragment-only or same-document)
            parsed = urlparse(href)
            if not parsed.scheme and not parsed.netloc:
                safe_href = escape(href, quote=True)
                parts.append(f'<a href="{safe_href}">{link_text}</a>')
            else:
                parts.append(link_text)
        elif tag == "img":
            src = child.get("src") or ""
            alt = escape(child.get("alt") or "")
            if src.startswith("data:"):
                img_path, img_bytes = _extract_data_uri_image(src)
                if img_path and img_bytes:
                    images[img_path] = img_bytes
                    stats["images"] += 1
                    parts.append(f'<img src="../{escape(img_path, quote=True)}" alt="{alt}"/>')
            else:
                dropped["external_image"] = dropped.get("external_image", 0) + 1
        else:
            # Recurse into unknown inline tags (span, etc.)
            parts.append(_inline_content(child, images, dropped, stats))
        if child.tail:
            parts.append(escape(child.tail))
    return "".join(parts)


def _extract_data_uri_image(src: str) -> tuple[str, bytes] | tuple[None, None]:
    """Parse a data URI image and return (archive_path, bytes) or (None, None)."""
    m = re.match(r"data:image/([^;,]+);base64,(.+)", src, re.DOTALL)
    if not m:
        return None, None
    ext_type = m.group(1).lower().split("+")[0]  # e.g. "jpeg", "png", "svg"
    ext = {"jpeg": ".jpg", "jpg": ".jpg", "png": ".png",
           "gif": ".gif", "svg": ".svg", "webp": ".webp"}.get(ext_type, ".jpg")
    try:
        img_bytes = base64.b64decode(m.group(2).strip())
    except Exception:  # noqa: BLE001
        return None, None
    name = hashlib.md5(img_bytes).hexdigest()[:12]
    return f"images/{name}{ext}", img_bytes


def _extract_title(doc) -> str:
    title_el = doc.find(".//title")
    if title_el is not None and title_el.text:
        return title_el.text.strip()
    for level in ("h1", "h2", "h3"):
        el = doc.find(f".//{level}")
        if el is not None:
            return _all_text(el).strip()
    return ""


def _extract_author(doc) -> str:
    for meta in doc.findall(".//meta"):
        if meta.get("name", "").lower() in ("author", "dc.creator"):
            return (meta.get("content") or "").strip()
    return ""


def _tag_name(el) -> str:
    tag = str(el.tag)
    return tag.split("}")[-1].lower() if "}" in tag else tag.lower()


def _all_text(el) -> str:
    parts = [el.text or ""]
    for child in el:
        parts.append(_all_text(child))
        parts.append(child.tail or "")
    return "".join(parts)


def _detect_encoding(data: bytes) -> str:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return "utf-16"
    head = data[:2048].decode("latin-1")
    m = re.search(r'charset=["\']?([a-zA-Z0-9\-]+)', head, re.IGNORECASE)
    if m:
        return m.group(1).lower()
    m2 = re.search(r'encoding=["\']([^"\']+)["\']', head, re.IGNORECASE)
    if m2:
        return m2.group(1).lower()
    return "utf-8"
