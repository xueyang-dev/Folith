"""FictionBook 2 (FB2) → EPUB converter.

FB2 is an XML format with a strict structure.  The converter:
- Detects encoding from the XML declaration (windows-1251 is common for Russian)
- Builds one EPUB chapter per <section> inside <body>
- Preserves: headings (title), emphasis (em), strong, poem/stanza (verse),
  epigraph, subtitle, notes with back-links, inline images (binary data URIs)
- Drops: annotations (records as dropped), covers that are images not in text
- Security: defusedxml is used to disable external entities and DTD expansion

No Qt, no core, no network access.
"""
from __future__ import annotations

import base64
import re
from html import escape
from typing import Any

from defusedxml import ElementTree
from defusedxml import DefusedXmlException

from .epub_builder import EbookConvertError, wrap_spine_in_epub

# FB2 namespace
_NS = "http://www.gribuser.ru/xml/fictionbook/2.0"
_XLINK = "http://www.w3.org/1999/xlink"

# Max total bytes for binary (image) data in the FB2
_MAX_BINARY_BYTES = 64 * 1024 * 1024  # 64 MiB


def convert_fb2(data: bytes) -> tuple[bytes, dict]:
    """Convert a raw FB2 byte-string to EPUB bytes and a conversion record."""
    # 1. Detect encoding
    encoding = _detect_encoding(data)

    # 2. Parse XML safely (no external entities, no DTD expansion)
    try:
        root = ElementTree.fromstring(data)
    except DefusedXmlException as exc:
        raise EbookConvertError(f"FB2 文件含有不安全的 XML 结构：{exc}") from exc
    except ElementTree.ParseError as exc:
        raise EbookConvertError(f"FB2 文件解析失败：{exc}") from exc

    def _tag(local: str) -> str:
        return f"{{{_NS}}}{local}"

    # 3. Metadata
    desc = root.find(_tag("description"))
    title_info = desc.find(_tag("title-info")) if desc is not None else None

    title = _text_of(title_info, _tag("book-title")) if title_info is not None else ""
    lang_el = title_info.find(_tag("lang")) if title_info is not None else None
    language = (lang_el.text or "").strip() if lang_el is not None else "und"
    author_parts = []
    if title_info is not None:
        for author_el in title_info.findall(_tag("author")):
            parts = []
            for tag in (_tag("first-name"), _tag("middle-name"), _tag("last-name")):
                el = author_el.find(tag)
                if el is not None and el.text:
                    parts.append(el.text.strip())
            if parts:
                author_parts.append(" ".join(parts))
    author = "; ".join(author_parts) or ""

    # 4. Collect binary (image) objects
    images: dict[str, bytes] = {}
    dropped_binary_bytes = 0
    for binary in root.findall(_tag("binary")):
        bid = binary.get("id") or ""
        content_type = binary.get("content-type") or "image/jpeg"
        raw_b64 = (binary.text or "").strip()
        if not bid or not raw_b64:
            continue
        try:
            img_bytes = base64.b64decode(raw_b64)
        except Exception:  # noqa: BLE001
            dropped_binary_bytes += 1
            continue
        if (sum(len(v) for v in images.values()) + len(img_bytes)) > _MAX_BINARY_BYTES:
            dropped_binary_bytes += len(img_bytes)
            continue
        ext = _ext_for_content_type(content_type)
        safe_bid = re.sub(r"[^a-zA-Z0-9_\-]", "_", bid)
        img_path = f"images/{safe_bid}{ext}"
        images[img_path] = img_bytes

    # Map from href fragment (e.g. "#cover.jpg") → archive path
    href_to_path: dict[str, str] = {}
    for binary in root.findall(_tag("binary")):
        bid = binary.get("id") or ""
        if not bid:
            continue
        safe_bid = re.sub(r"[^a-zA-Z0-9_\-]", "_", bid)
        ext = _ext_for_content_type(binary.get("content-type") or "image/jpeg")
        img_path = f"images/{safe_bid}{ext}"
        href_to_path[f"#{bid}"] = img_path
        href_to_path[bid] = img_path

    # 5. Collect notes (footnotes): <body name="notes"> sections
    notes_map: dict[str, str] = {}  # id → rendered HTML snippet
    for body_el in root.findall(_tag("body")):
        if body_el.get("name") in ("notes", "footnotes", "comments"):
            for section in body_el.findall(_tag("section")):
                note_id = section.get("id") or ""
                if note_id:
                    notes_map[note_id] = _render_section_body(
                        section, href_to_path, notes_map, _tag,
                        inside_note=True
                    )

    # 6. Build chapters from main <body>
    chapters: list[dict] = []
    para_count = 0
    image_count = 0
    dropped: dict[str, int] = {}

    for body_el in root.findall(_tag("body")):
        if body_el.get("name") in ("notes", "footnotes", "comments"):
            continue
        for section in body_el.findall(_tag("section")):
            html_body, stats = _render_section(
                section, href_to_path, notes_map, _tag
            )
            para_count += stats.get("paragraphs", 0)
            image_count += stats.get("images", 0)
            for kind, count in stats.get("dropped", {}).items():
                dropped[kind] = dropped.get(kind, 0) + count
            ch_id = f"ch{len(chapters):04d}"
            ch_title = stats.get("title") or title or f"Chapter {len(chapters)+1}"
            chapters.append({
                "id": ch_id,
                "title": ch_title,
                "body": html_body,
                "lang": language,
            })

    if not chapters:
        raise EbookConvertError("FB2 文件内没有找到正文章节（<body> 下无 <section>）。")

    # 7. Build EPUB
    epub_bytes = wrap_spine_in_epub(
        chapters=chapters,
        images=images,
        title=title or "（无标题）",
        author=author or "",
        language=language or "und",
    )

    # 8. Build record
    dropped_list = [
        {"kind": k, "count": v}
        for k, v in dropped.items()
        if v > 0
    ]
    notes_list: list[str] = []
    if images:
        notes_list.append(f"已保留 {len(images)} 幅图片（行内图）。")
    if notes_map:
        notes_list.append(f"已保留 {len(notes_map)} 条脚注，并建立了回链。")
    if dropped.get("annotation"):
        notes_list.append(f"已忽略 {dropped['annotation']} 个书目注释（<annotation>）。")
    if dropped_binary_bytes:
        notes_list.append(f"有 {dropped_binary_bytes} 字节图片因超出体积限制被忽略。")

    record: dict[str, Any] = {
        "format": "fb2",
        "encoding": encoding,
        "title": title,
        "author": author,
        "language": language,
        "paragraphs": para_count,
        "chapters": len(chapters),
        "images_kept": image_count,
        "dropped": dropped_list,
        "notes": notes_list,
    }
    return epub_bytes, record


# ---------------------------------------------------------------------------
# Rendering helpers
# ---------------------------------------------------------------------------


def _render_section(
    section, href_to_path: dict, notes_map: dict, _tag,
) -> tuple[str, dict]:
    """Render one top-level <section> to an XHTML body fragment."""
    stats: dict[str, Any] = {"paragraphs": 0, "images": 0, "dropped": {}, "title": ""}
    parts: list[str] = []
    # Track how many times each footnote ID has been back-referenced within
    # this chapter so that subsequent references get unique id= values.
    note_back_counts: dict[str, int] = {}

    title_el = section.find(_tag("title"))
    if title_el is not None:
        heading = _inline_text(title_el, href_to_path, _tag)
        if heading.strip():
            parts.append(f"<h1>{heading}</h1>")
            stats["title"] = _strip_tags(heading)

    for child in section:
        local = _local_tag(child)
        if local == "title":
            continue  # already handled
        html_fragment, child_stats = _render_element(
            child, href_to_path, notes_map, _tag, depth=0,
            note_back_counts=note_back_counts,
        )
        parts.append(html_fragment)
        stats["paragraphs"] += child_stats.get("paragraphs", 0)
        stats["images"] += child_stats.get("images", 0)
        for k, v in child_stats.get("dropped", {}).items():
            stats["dropped"][k] = stats["dropped"].get(k, 0) + v

    return "\n".join(parts), stats


def _render_section_body(
    section, href_to_path: dict, notes_map: dict, _tag, *, inside_note: bool = False
) -> str:
    """Render a footnote section body for inline display."""
    parts: list[str] = []
    for child in section:
        local = _local_tag(child)
        if local == "title":
            parts.append(f"<b>{_inline_text(child, href_to_path, _tag)}</b>")
        else:
            html_fragment, _ = _render_element(
                child, href_to_path, notes_map, _tag, depth=1
            )
            parts.append(html_fragment)
    return " ".join(p.strip() for p in parts if p.strip())


def _render_element(
    el, href_to_path: dict, notes_map: dict, _tag, *, depth: int,
    note_back_counts: dict | None = None,
) -> tuple[str, dict]:
    """Convert a single FB2 block element to XHTML."""
    stats: dict[str, Any] = {"paragraphs": 0, "images": 0, "dropped": {}}
    local = _local_tag(el)

    if local == "p":
        inline = _inline_text(
            el, href_to_path, _tag, notes_map=notes_map,
            note_back_counts=note_back_counts,
        )
        stats["paragraphs"] += 1
        return f"<p>{inline}</p>", stats

    if local == "empty-line":
        return "<br/>", stats

    if local in ("emphasis",):
        return f"<em>{escape(_all_text(el))}</em>", stats

    if local == "strong":
        return f"<strong>{escape(_all_text(el))}</strong>", stats

    if local in ("subtitle",):
        text = _inline_text(el, href_to_path, _tag)
        stats["paragraphs"] += 1
        return f"<h2>{text}</h2>", stats

    if local == "epigraph":
        parts = []
        for child in el:
            fragment, child_stats = _render_element(
                child, href_to_path, notes_map, _tag, depth=depth + 1,
                note_back_counts=note_back_counts,
            )
            parts.append(fragment)
            _merge_stats(stats, child_stats)
        return f'<blockquote class="epigraph">{"".join(parts)}</blockquote>', stats

    if local in ("poem", "cite"):
        parts = []
        for child in el:
            c_local = _local_tag(child)
            if c_local == "title":
                parts.append(f"<h3>{_inline_text(child, href_to_path, _tag)}</h3>")
                continue
            if c_local == "stanza":
                lines = []
                for v in child:
                    if _local_tag(v) == "v":
                        lines.append(
                            f"{_inline_text(v, href_to_path, _tag)}<br/>"
                        )
                        stats["paragraphs"] += 1
                parts.append("<p>" + "".join(lines) + "</p>")
                continue
            fragment, child_stats = _render_element(
                child, href_to_path, notes_map, _tag, depth=depth + 1,
                note_back_counts=note_back_counts,
            )
            parts.append(fragment)
            _merge_stats(stats, child_stats)
        tag = "blockquote"
        return f'<{tag} class="{local}">{"".join(parts)}</{tag}>', stats

    if local == "section":
        parts = []
        inner_title = el.find(_tag("title"))
        if inner_title is not None:
            heading = _inline_text(inner_title, href_to_path, _tag)
            h_level = min(depth + 2, 6)
            parts.append(f"<h{h_level}>{heading}</h{h_level}>")
        for child in el:
            if child is inner_title:
                continue
            fragment, child_stats = _render_element(
                child, href_to_path, notes_map, _tag, depth=depth + 1,
                note_back_counts=note_back_counts,
            )
            parts.append(fragment)
            _merge_stats(stats, child_stats)
        return "\n".join(parts), stats

    if local == "image":
        href = el.get(f"{{{_XLINK}}}href") or el.get("href") or ""
        img_path = href_to_path.get(href) or href_to_path.get(href.lstrip("#"))
        if img_path:
            alt = escape(el.get("alt") or "")
            stats["images"] += 1
            return f'<img src="../{img_path}" alt="{alt}"/>', stats
        return "", stats

    if local == "annotation":
        stats["dropped"]["annotation"] = stats["dropped"].get("annotation", 0) + 1
        return "", stats

    if local == "table":
        html, table_stats = _render_table(el, href_to_path, _tag)
        _merge_stats(stats, table_stats)
        return html, stats

    # Code blocks (FB2 has no official code element, but some books use <code>
    # as an inline, and <pre>/<code> in custom namespaces; treat as verbatim)
    if local in ("code", "pre"):
        text = escape(_all_text(el))
        return f"<pre><code>{text}</code></pre>", stats

    # Fallback: treat unknown block elements as paragraphs
    text = _inline_text(
        el, href_to_path, _tag, notes_map=notes_map,
        note_back_counts=note_back_counts,
    )
    if text.strip():
        stats["paragraphs"] += 1
        return f"<p>{text}</p>", stats
    return "", stats


def _render_table(el, href_to_path: dict, _tag) -> tuple[str, dict]:
    stats: dict[str, Any] = {"paragraphs": 0, "images": 0, "dropped": {}}
    rows = []
    for tr in el:
        if _local_tag(tr) != "tr":
            continue
        cells = []
        for td in tr:
            cell_local = _local_tag(td)
            if cell_local not in ("td", "th"):
                continue
            cell_tag = "th" if cell_local == "th" else "td"
            text = _inline_text(td, href_to_path, _tag)
            cells.append(f"<{cell_tag}>{text}</{cell_tag}>")
            stats["paragraphs"] += 1
        if cells:
            rows.append("<tr>" + "".join(cells) + "</tr>")
    if rows:
        return "<table>" + "".join(rows) + "</table>", stats
    return "", stats


def _inline_text(
    el, href_to_path: dict, _tag, *,
    notes_map: dict | None = None,
    note_back_counts: dict | None = None,
) -> str:
    """Flatten an element's mixed content to XHTML inline markup."""
    parts: list[str] = []
    if el.text:
        parts.append(escape(el.text))
    for child in el:
        local = _local_tag(child)
        if local == "emphasis":
            parts.append(
                f"<em>{_inline_text(child, href_to_path, _tag, notes_map=notes_map, note_back_counts=note_back_counts)}</em>"
            )
        elif local == "strong":
            parts.append(
                f"<strong>{_inline_text(child, href_to_path, _tag, notes_map=notes_map, note_back_counts=note_back_counts)}</strong>"
            )
        elif local == "strikethrough":
            parts.append(
                f"<s>{_inline_text(child, href_to_path, _tag, notes_map=notes_map, note_back_counts=note_back_counts)}</s>"
            )
        elif local == "sub":
            parts.append(f"<sub>{escape(_all_text(child))}</sub>")
        elif local == "sup":
            parts.append(f"<sup>{escape(_all_text(child))}</sup>")
        elif local == "code":
            parts.append(f"<code>{escape(_all_text(child))}</code>")
        elif local == "a":
            href = child.get(f"{{{_XLINK}}}href") or child.get("href") or ""
            note_type = child.get("type") or ""
            link_text = _inline_text(
                child, href_to_path, _tag, notes_map=notes_map,
                note_back_counts=note_back_counts,
            )
            # Footnote link: render inline note if available
            if note_type in ("note",) and notes_map is not None:
                note_id = href.lstrip("#")
                note_html = notes_map.get(note_id) or notes_map.get(f"#{note_id}") or ""
                if note_html:
                    # Count how many times this note has been back-referenced to
                    # guarantee unique id= attributes across the whole chapter.
                    if note_back_counts is not None:
                        ref_n = note_back_counts.get(note_id, 0) + 1
                        note_back_counts[note_id] = ref_n
                    else:
                        ref_n = 1
                    escaped_id = escape(note_id, quote=True)
                    if ref_n == 1:
                        # First cite: emit the back-link anchor and inline note.
                        parts.append(
                            f'<sup><a id="back-{escaped_id}"'
                            f' href="#{escaped_id}">'
                            f"{link_text}</a></sup>"
                            f'<span id="{escaped_id}" class="note">'
                            f"{note_html}</span>"
                        )
                    else:
                        # Subsequent cites: link to the already-emitted note;
                        # use a counter suffix so the back-link id stays unique.
                        parts.append(
                            f'<sup><a id="back-{escaped_id}-{ref_n}"'
                            f' href="#{escaped_id}">'
                            f"{link_text}</a></sup>"
                        )
                else:
                    parts.append(f"<sup>{link_text}</sup>")
            elif href.startswith("#"):
                parts.append(
                    f'<a href="{escape(href, quote=True)}">{link_text}</a>'
                )
            else:
                parts.append(link_text)
        elif local == "image":
            href = child.get(f"{{{_XLINK}}}href") or child.get("href") or ""
            img_path = href_to_path.get(href) or href_to_path.get(href.lstrip("#"))
            if img_path:
                alt = escape(child.get("alt") or "")
                parts.append(f'<img src="../{img_path}" alt="{alt}"/>')
        else:
            parts.append(
                _inline_text(child, href_to_path, _tag, notes_map=notes_map,
                             note_back_counts=note_back_counts)
            )
        if child.tail:
            parts.append(escape(child.tail))
    return "".join(parts)


def _all_text(el) -> str:
    """All text content under an element, concatenated."""
    texts = [el.text or ""]
    for child in el:
        texts.append(_all_text(child))
        texts.append(child.tail or "")
    return "".join(texts)


def _strip_tags(html_str: str) -> str:
    return re.sub(r"<[^>]+>", "", html_str)


def _local_tag(el) -> str:
    tag = str(el.tag)
    return tag.split("}")[-1] if "}" in tag else tag


def _text_of(parent, tag: str) -> str:
    el = parent.find(tag)
    return (el.text or "").strip() if el is not None else ""


def _merge_stats(dst: dict, src: dict) -> None:
    dst["paragraphs"] = dst.get("paragraphs", 0) + src.get("paragraphs", 0)
    dst["images"] = dst.get("images", 0) + src.get("images", 0)
    for k, v in src.get("dropped", {}).items():
        dst.setdefault("dropped", {})[k] = dst.get("dropped", {}).get(k, 0) + v


# ---------------------------------------------------------------------------
# Encoding detection
# ---------------------------------------------------------------------------


def _detect_encoding(data: bytes) -> str:
    """Return the encoding declared in the XML declaration, or 'utf-8'."""
    # <?xml version="1.0" encoding="windows-1251"?>
    head = data[:256]
    m = re.search(rb'encoding=["\']([^"\']+)["\']', head, re.IGNORECASE)
    if m:
        return m.group(1).decode("ascii", errors="replace").lower()
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return "utf-16"
    return "utf-8"


def _ext_for_content_type(content_type: str) -> str:
    return {
        "image/jpeg": ".jpg",
        "image/png": ".png",
        "image/gif": ".gif",
        "image/svg+xml": ".svg",
        "image/webp": ".webp",
    }.get(content_type.lower().split(";")[0].strip(), ".jpg")
