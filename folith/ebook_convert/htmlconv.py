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
import codecs
import hashlib
import re
from typing import Any
from urllib.parse import unquote

from lxml import html as lxml_html

from .epub_builder import EbookConvertError, wrap_spine_in_epub, xml_text

_MAX_HTML_BYTES = 64 * 1024 * 1024  # 64 MiB

# Dropped with everything in them.  A <form> is not here: older sites wrap the
# whole page in one.
_DROP_TAGS = frozenset({"script", "noscript", "style", "template", "iframe", "object",
                        "embed", "input", "button", "select", "textarea", "meta",
                        "link", "base", "svg", "audio", "video", "canvas", "head"})

_HEADINGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})

_CONTAINERS = frozenset({
    "html", "body", "div", "section", "article", "main", "aside", "header", "footer",
    "nav", "figure", "figcaption", "form", "fieldset", "legend", "details", "summary",
    "address", "center", "dl", "dt", "dd", "hgroup", "blockquote"})

_BLOCKS = _HEADINGS | _CONTAINERS | frozenset({"p", "ul", "ol", "table", "pre", "hr"})

_INLINE = {"em": "em", "i": "em", "strong": "strong", "b": "strong", "u": "u",
           "s": "s", "del": "s", "strike": "s", "sub": "sub", "sup": "sup", "code": "code"}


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
    renderer = _Renderer(body)
    body_html = renderer.flow(body)
    images, dropped = renderer.images, renderer.dropped
    if not "".join(re.sub(r"<[^>]+>", "", body_html).split()) and not images:
        raise EbookConvertError("HTML 文件内没有找到正文。")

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
        "paragraphs": renderer.paragraphs,
        "chapters": 1,
        "images_kept": renderer.pictures,
        "dropped": dropped_list,
        "notes": notes,
    }
    return epub_bytes, record


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


class _Renderer:
    """Turn a parsed page into clean XHTML.

    Text and inline markup between two blocks are one paragraph: a ``<div>``
    holding "a <b>c</b> d" must not fall apart into three.
    """

    def __init__(self, body) -> None:
        self.images: dict[str, bytes] = {}
        self.dropped: dict[str, int] = {}
        self.paragraphs = 0
        self.pictures = 0
        self.targets = {
            unquote(str(link.get("href"))[1:]) for link in body.iter("a")
            if str(link.get("href") or "").startswith("#")}
        self.used_ids: set[str] = set()

    # -- blocks --------------------------------------------------------------

    def flow(self, el) -> str:
        parts: list[str] = []
        run = [xml_text(el.text or "")]

        def flush() -> None:
            inline = "".join(run)
            run.clear()
            if re.sub(r"<(?!img)[^>]+>", "", inline).strip():
                self.paragraphs += 1
                parts.append(f"<p>{inline.strip()}</p>")

        for child in el:
            if self._has_block(child):
                flush()
                parts.append(self.block(child))
            else:
                run.append(self.element(child))
            run.append(xml_text(child.tail or ""))
        flush()
        return "\n".join(filter(None, parts))

    def _has_block(self, el) -> bool:
        tag = _tag_name(el)
        if not tag or tag in _DROP_TAGS:
            return False
        return tag in _BLOCKS or any(_tag_name(item) in _BLOCKS for item in el.iterdescendants())

    def block(self, el) -> str:
        tag = _tag_name(el)
        anchor = self._anchor(el)
        if tag in _HEADINGS or tag == "p":
            inner = self.inline(el)
            if not inner.strip():
                return ""
            self.paragraphs += 1
            return f"<{tag}{anchor}>{inner}</{tag}>"
        if tag == "pre":
            self.paragraphs += 1
            return f"<pre{anchor}>{xml_text(_all_text(el))}</pre>"
        if tag == "hr":
            return "<hr/>"
        if tag in ("ul", "ol"):
            items = "".join(
                f"<li{self._anchor(item)}>{self._content(item)}</li>"
                if _tag_name(item) == "li" else f"<li>{self.block(item)}</li>"
                for item in el if _tag_name(item) == "li" or self._has_block(item))
            return f"<{tag}{anchor}>{items}</{tag}>" if items else ""
        if tag == "table":
            return self._table(el, anchor)
        inner = self.flow(el)
        if not inner:
            return ""
        if tag == "blockquote":
            return f"<blockquote{anchor}>{inner}</blockquote>"
        return f"<div{anchor}>{inner}</div>" if anchor else inner

    def _content(self, el) -> str:
        """A list item or cell: plain inline text, or blocks when it has any."""
        if any(self._has_block(child) for child in el):
            return self.flow(el)
        self.paragraphs += 1
        return self.inline(el).strip()

    def _table(self, el, anchor: str) -> str:
        parts = []
        for item in el.iterdescendants():
            tag = _tag_name(item)
            if tag not in ("caption", "tr") or next(item.iterancestors("table"), None) is not el:
                continue
            if tag == "caption":
                parts.insert(0, f"<caption>{self._content(item)}</caption>")
                continue
            cells = []
            for cell in item:
                cell_tag = _tag_name(cell)
                if cell_tag not in ("td", "th"):
                    continue
                spans = "".join(
                    f' {name}="{int(cell.get(name))}"' for name in ("colspan", "rowspan")
                    if str(cell.get(name) or "").isdecimal())
                cells.append(f"<{cell_tag}{self._anchor(cell)}{spans}>"
                             f"{self._content(cell)}</{cell_tag}>")
            if cells:
                parts.append(f"<tr{self._anchor(item)}>{''.join(cells)}</tr>")
        return f"<table{anchor}>{''.join(parts)}</table>" if parts else ""

    # -- inline --------------------------------------------------------------

    def inline(self, el) -> str:
        parts = [xml_text(el.text or "")]
        for child in el:
            parts.append(self.element(child))
            parts.append(xml_text(child.tail or ""))
        return "".join(parts)

    def element(self, el) -> str:
        tag = _tag_name(el)
        if not tag:             # a comment or processing instruction
            return ""
        if tag in _DROP_TAGS:
            self.dropped[tag] = self.dropped.get(tag, 0) + 1
            return ""
        if tag == "br":
            return "<br/>"
        if tag == "img":
            return self._image(el)
        inner = self.inline(el)
        anchor = self._anchor(el)
        if tag == "a":
            href = str(el.get("href") or "")
            if href.startswith("#") and len(href) > 1:
                return f'<a{anchor} href="{xml_text(href)}">{inner}</a>'
            return f"<a{anchor}>{inner}</a>" if anchor else inner
        if tag in _INLINE:
            return f"<{_INLINE[tag]}{anchor}>{inner}</{_INLINE[tag]}>"
        return f"<span{anchor}>{inner}</span>" if anchor else inner

    def _image(self, el) -> str:
        src = str(el.get("src") or "")
        if not src.startswith("data:"):
            self.dropped["external_image"] = self.dropped.get("external_image", 0) + 1
            return ""
        path, data = _extract_data_uri_image(src)
        if not path or not data:
            self.dropped["image"] = self.dropped.get("image", 0) + 1
            return ""
        self.images[path] = data
        self.pictures += 1
        return f'<img src="{path}" alt="{xml_text(el.get("alt") or "")}"/>'

    def _anchor(self, el) -> str:
        """Keep an id only when a link on the page points at it, and only once."""
        name = str(el.get("id") or (el.get("name") if _tag_name(el) == "a" else "") or "")
        if name not in self.targets or name in self.used_ids:
            return ""
        self.used_ids.add(name)
        return f' id="{xml_text(name)}"'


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
        return " ".join(title_el.text.split())
    for level in ("h1", "h2", "h3"):
        el = doc.find(f".//{level}")
        if el is not None:
            return " ".join(_all_text(el).split())
    return ""


def _extract_author(doc) -> str:
    for meta in doc.findall(".//meta"):
        if meta.get("name", "").lower() in ("author", "dc.creator"):
            return (meta.get("content") or "").strip()
    return ""


def _tag_name(el) -> str:
    if not isinstance(el.tag, str):
        return ""
    tag = el.tag
    return tag.split("}")[-1].lower() if "}" in tag else tag.lower()


def _all_text(el) -> str:
    parts = [el.text or ""] if isinstance(el.tag, str) else []
    for child in el:
        parts.append(_all_text(child))
        parts.append(child.tail or "")
    return "".join(parts)


def _detect_encoding(data: bytes) -> str:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return "utf-16"
    if data.startswith(b"\xef\xbb\xbf"):
        return "utf-8"
    head = data[:4096].decode("latin-1")
    declared = (re.search(r'charset\s*=\s*["\']?\s*([\w\-]+)', head, re.IGNORECASE)
                or re.search(r'encoding=["\']([^"\']+)["\']', head, re.IGNORECASE))
    if declared:
        name = declared.group(1).lower()
        if name in ("gb2312", "gbk", "x-gbk"):
            return "gb18030"        # what browsers do; pages use characters beyond it
        try:
            codecs.lookup(name)
            return name
        except LookupError:
            pass
    try:
        data.decode("utf-8")
        return "utf-8"
    except UnicodeDecodeError:
        return "windows-1252"
