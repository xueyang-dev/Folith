"""FictionBook 2 (FB2) → EPUB converter.

FB2 is an XML format with a strict structure.  The converter:
- Detects encoding from the XML declaration (windows-1251 is common for Russian)
- Builds one EPUB chapter per <section> inside <body>
- Preserves: headings (title), emphasis (em), strong, poem/stanza (verse),
  epigraph, subtitle, inline images; cited notes become footnotes at the end of
  their chapter, never text inside the sentence that cites them
- Drops: annotations and the cover picture (both recorded as dropped)
- Security: defusedxml is used to disable external entities and DTD expansion

No Qt, no core, no network access.
"""
from __future__ import annotations

import base64
import re
from typing import Any

from defusedxml import ElementTree
from defusedxml import DefusedXmlException

from .epub_builder import EbookConvertError, wrap_spine_in_epub, xml_text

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

    # Files in the wild carry the 2.0 or 2.1 namespace, or none at all.
    for element in root.iter():
        element.tag = str(element.tag).rsplit("}", 1)[-1]

    # 3. Metadata
    desc = root.find("description")
    title_info = desc.find("title-info") if desc is not None else None

    title = _text_of(title_info, "book-title") if title_info is not None else ""
    lang_el = title_info.find("lang") if title_info is not None else None
    language = (lang_el.text or "").strip() if lang_el is not None else "und"
    author_parts = []
    if title_info is not None:
        for author_el in title_info.findall("author"):
            parts = []
            for tag in ("first-name", "middle-name", "last-name"):
                el = author_el.find(tag)
                if el is not None and el.text:
                    parts.append(el.text.strip())
            if parts:
                author_parts.append(" ".join(parts))
    author = "; ".join(author_parts) or ""

    # 4. Collect binary (image) objects
    images: dict[str, bytes] = {}
    dropped_binary_bytes = 0
    for binary in root.findall("binary"):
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
    for binary in root.findall("binary"):
        bid = binary.get("id") or ""
        if not bid:
            continue
        safe_bid = re.sub(r"[^a-zA-Z0-9_\-]", "_", bid)
        ext = _ext_for_content_type(binary.get("content-type") or "image/jpeg")
        img_path = f"images/{safe_bid}{ext}"
        href_to_path[f"#{bid}"] = img_path
        href_to_path[bid] = img_path

    # 5. Collect notes: <body name="notes"> sections, rendered where they are cited
    notes_map: dict[str, Any] = {}
    main_bodies = []
    for body_el in root.findall("body"):
        if body_el.get("name") in ("notes", "footnotes", "comments"):
            for section in body_el.iter("section"):
                if section.get("id"):
                    notes_map[section.get("id")] = section
        else:
            main_bodies.append(body_el)

    # 6. Build chapters from the main bodies
    chapters: list[dict] = []
    stats: dict[str, Any] = {"paragraphs": 0, "images": 0, "dropped": {}}
    cited: set[str] = set()

    def add_chapter(elements) -> None:
        chapter = _Chapter(href_to_path, notes_map, stats)
        body = chapter.render(elements)
        if not _strip_tags(body).strip() and "<img" not in body:
            return
        cited.update(chapter.cited)
        chapters.append({
            "id": f"ch{len(chapters):04d}",
            "title": chapter.title or title or f"Chapter {len(chapters) + 1}",
            "body": body,
            "lang": language,
        })

    for body_el in main_bodies:
        loose: list = []    # book title, epigraphs and text outside any section
        for child in body_el:
            if child.tag == "section":
                if loose:
                    add_chapter(loose)
                    loose = []
                add_chapter([child])
            else:
                loose.append(child)
        if loose:
            add_chapter(loose)

    for kind, found in (
            ("annotation", root.findall("description/title-info/annotation")),
            ("cover_image", root.findall("description/title-info/coverpage/image"))):
        if found:
            _count(stats, kind, len(found))
    uncited = [note for note in notes_map if note not in cited]
    if uncited:
        _count(stats, "uncited_note", len(uncited))

    if not chapters:
        raise EbookConvertError("FB2 文件内没有找到正文。")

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
        for k, v in stats["dropped"].items()
        if v > 0
    ]
    notes_list: list[str] = []
    if images:
        notes_list.append(f"已保留 {len(images)} 幅图片（行内图）。")
    if cited:
        notes_list.append(f"已保留 {len(cited)} 条脚注，并建立了回链。")
    if dropped_binary_bytes:
        notes_list.append(f"有 {dropped_binary_bytes} 字节图片因超出体积限制被忽略。")

    record: dict[str, Any] = {
        "format": "fb2",
        "encoding": encoding,
        "title": title,
        "author": author,
        "language": language,
        "paragraphs": stats["paragraphs"],
        "chapters": len(chapters),
        "images_kept": stats["images"],
        "dropped": dropped_list,
        "notes": notes_list,
    }
    return epub_bytes, record


# ---------------------------------------------------------------------------
# Rendering helpers
# ---------------------------------------------------------------------------


class _Chapter:
    """Render FB2 elements to one XHTML body, keeping cited notes for its end."""

    _INLINE = {"emphasis": "em", "strong": "strong", "strikethrough": "s",
               "sub": "sub", "sup": "sup", "code": "code"}

    def __init__(self, href_to_path: dict, notes_map: dict, stats: dict) -> None:
        self.images = href_to_path
        self.notes = notes_map
        self.stats = stats
        self.title = ""
        self.cited: dict[str, int] = {}     # note id -> times cited, in order

    def render(self, elements) -> str:
        parts = [self.block(element, 0) for element in elements]
        asides: list[str] = []
        done: set[str] = set()
        while len(done) < len(self.cited):   # a note may cite another note
            note_id = next(item for item in self.cited if item not in done)
            done.add(note_id)
            asides.append(self._note(note_id))
        return "\n".join(part for part in [*parts, *asides] if part)

    def _note(self, note_id: str) -> str:
        section = self.notes[note_id]
        parts = []
        for child in section:
            # The title is the printed marker ("1", "[1]", "*"); words are content.
            if child.tag == "title":
                label = self.lines(child)
                if any(char.isalpha() for char in _strip_tags(label)):
                    parts.append(f"<p>{label}</p>")
            elif child.tag != "section":
                parts.append(self.block(child, 1))
        return (f'<aside epub:type="footnote" id="{xml_text(note_id)}">'
                f'{"".join(parts)}</aside>')

    def block(self, el, depth: int) -> str:
        tag = el.tag
        if tag in ("p", "text-author", "date"):
            return self._paragraph(self.inline(el))
        if tag == "empty-line":
            return ""
        if tag == "subtitle":
            return self._paragraph(self.inline(el), "h3")
        if tag == "title":
            heading = self.lines(el)
            if heading and not self.title:
                self.title = " ".join(_strip_tags(heading.replace("<br/>", " ")).split())
            return self._paragraph(heading, f"h{min(depth + 1, 6)}")
        if tag == "section":
            inner = "\n".join(filter(None, (self.block(child, depth + (child.tag == "section"))
                                            for child in el)))
            anchor = el.get("id")
            return f'<div id="{xml_text(anchor)}">{inner}</div>' if anchor and inner else inner
        if tag in ("epigraph", "cite", "poem"):
            inner = "".join(self.block(child, max(depth, 2)) for child in el)
            return f'<blockquote class="{tag}">{inner}</blockquote>' if inner else ""
        if tag == "stanza":
            lines = [self.inline(child) for child in el if child.tag == "v"]
            others = "".join(self.block(child, max(depth, 2)) for child in el if child.tag != "v")
            return others + self._paragraph("<br/>".join(filter(str.strip, lines)))
        if tag == "image":
            picture = self._image(el)
            return f"<p>{picture}</p>" if picture else ""
        if tag == "annotation":
            _count(self.stats, "annotation", 1)
            return ""
        if tag == "table":
            return self._table(el)
        if tag == "pre":
            return f"<pre>{xml_text(''.join(el.itertext()))}</pre>"
        return self._paragraph(self.inline(el))

    def _paragraph(self, inline: str, tag: str = "p") -> str:
        if not inline.strip():
            return ""
        self.stats["paragraphs"] += 1
        return f"<{tag}>{inline}</{tag}>"

    def _table(self, el) -> str:
        rows = []
        for row in el.iter("tr"):
            cells = []
            for cell in row:
                if cell.tag not in ("td", "th"):
                    continue
                spans = "".join(f' {name}="{int(cell.get(name))}"' for name in ("colspan", "rowspan")
                                if str(cell.get(name) or "").isdigit())
                cells.append(f"<{cell.tag}{spans}>{self.inline(cell)}</{cell.tag}>")
                self.stats["paragraphs"] += 1
            if cells:
                rows.append("<tr>" + "".join(cells) + "</tr>")
        return "<table>" + "".join(rows) + "</table>" if rows else ""

    def _image(self, el) -> str:
        path = self.images.get(_href(el))
        if not path:
            _count(self.stats, "image", 1)
            return ""
        self.stats["images"] += 1
        return f'<img src="{path}" alt="{xml_text(el.get("alt") or "")}"/>'

    def lines(self, el) -> str:
        """A title: each of its paragraphs is one line of the heading."""
        children = [child for child in el if child.tag == "p"]
        if not children:
            return self.inline(el).strip()
        return "<br/>".join(filter(None, (self.inline(child).strip() for child in children)))

    def inline(self, el) -> str:
        parts = [xml_text(el.text or "")]
        for child in el:
            inner_tag = self._INLINE.get(child.tag)
            if child.tag == "image":
                parts.append(self._image(child))
            elif child.tag == "a":
                parts.append(self._link(child))
            elif inner_tag:
                parts.append(f"<{inner_tag}>{self.inline(child)}</{inner_tag}>")
            else:
                inner = self.inline(child)
                # Paragraphs inside a cell must not run into each other.
                parts.append(f"{inner} " if child.tag in ("p", "v") else inner)
            parts.append(xml_text(child.tail or ""))
        return "".join(parts)

    def _link(self, el) -> str:
        target = _href(el).lstrip("#")
        label = self.inline(el)
        if target not in self.notes:
            return label
        count = self.cited[target] = self.cited.get(target, 0) + 1
        note_id = xml_text(target)
        anchor = f"back-{note_id}" + (f"-{count}" if count > 1 else "")
        label = label.strip() or "*"
        if "<sup>" not in label:
            label = f"<sup>{label}</sup>"
        return f'<a epub:type="noteref" id="{anchor}" href="#{note_id}">{label}</a>'


def _href(el) -> str:
    return next((value for key, value in el.attrib.items()
                 if key == "href" or key.endswith("}href")), "")


def _count(stats: dict, kind: str, amount: int) -> None:
    stats["dropped"][kind] = stats["dropped"].get(kind, 0) + amount


def _strip_tags(html_str: str) -> str:
    return re.sub(r"<[^>]+>", "", html_str)


def _text_of(parent, tag: str) -> str:
    el = parent.find(tag)
    return (el.text or "").strip() if el is not None else ""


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
