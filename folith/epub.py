"""Reflowable translation EPUBs built from source order and current targets.

Media never goes through the model. Source paragraph references survive CAT
structure edits; image positions are paragraph boundaries, not target offsets.
"""
from __future__ import annotations

import base64
import collections
import hashlib
import io
import posixpath
import re
import zipfile
from copy import deepcopy
from datetime import datetime, timezone
from functools import cache
from html import escape
from pathlib import Path
from typing import Any
from urllib.parse import unquote, unquote_to_bytes, urlsplit

import pymupdf as fitz
from defusedxml import ElementTree as SafeElementTree
from docx import Document
from docx.oxml.ns import qn

from .delivery_labels import labels as _labels, language_key
from . import pdf_ingestion, segmentation, translation_target
from .textual import text_direction, language_tag

SOURCE_REFS = "epub_source_paragraphs"


class EpubExportError(RuntimeError):
    pass


class ImageOnlySourceError(EpubExportError):
    """来源只有图像（扫描件）：没有文本可以和译文对上。"""


def _text(value: Any) -> str:
    # XML 1.0 characters, including supplementary-plane Unicode.
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ud800-\udfff\ufffe\uffff]", "", str(value or ""))


def _normal(value: Any) -> str:
    return " ".join(_text(value).split())


def _adjacent_text(parts, separators) -> str:
    """Join a paragraph's segments with the blanks recorded when it was cut.

    ``segment_paragraphs`` stores the exact whitespace between the emitted
    units (``paragraph_ranges[*]["separators"]``).  A sentence boundary does not
    always coincide with a space — ``Alpha.Beta.`` is one cleaned paragraph with
    two segments and no blank between them — so assuming ``" "`` here would make
    an otherwise intact map look stale.  Ranges recorded by older rules versions
    have no separators and keep the previous best-effort join.
    """
    values = [str(part or "") for part in parts]
    if isinstance(separators, list) and len(separators) == len(values) - 1 \
            and all(isinstance(item, str) for item in separators):
        return segmentation.reconstruct_source_paragraph(values, separators)
    return " ".join(values)


def _same_paragraph(left: str, right: str) -> bool:
    """Whether two renderings describe the same source paragraph.

    Exact text is preferred.  A whitespace-only difference is still the same
    paragraph — a wrapped line keeps its two blanks, a cleaned paragraph may
    carry one — but no other character may differ, so a split, merge or source
    rewrite still fails closed instead of binding an image to a wrong paragraph.
    """
    if _normal(left) == _normal(right):
        return True
    return re.sub(r"\s+", "", _text(left)) == re.sub(r"\s+", "", _text(right))


def _bind_from_paragraph_ranges(pairs, origins, paragraph_ranges, cleaned) -> bool:
    """Attach raw-paragraph references from the persisted segment→paragraph map.

    ``segmentation.paragraph_ranges`` is the same positional contract the CAT
    list itself uses, so an exclusion that maintains it (the segment leaves the
    map with the pair) can still bind images.  The map is only trusted when it
    still describes the current text: rebuilding a paragraph from its segments
    and the recorded separators has to reproduce that cleaned paragraph.  A
    split or merge breaks that, so those keep failing closed instead of binding
    an image to the wrong paragraph.
    """
    if not isinstance(paragraph_ranges, list) or not paragraph_ranges:
        return False
    owner: dict = {}
    by_paragraph: dict = {}
    for row in paragraph_ranges:
        if not isinstance(row, dict):
            return False
        start, end = row.get("start"), row.get("end")
        paragraph_index = row.get("paragraph_index")
        if isinstance(start, bool) or isinstance(end, bool) \
                or not isinstance(start, int) or not isinstance(end, int) \
                or not isinstance(paragraph_index, int):
            return False
        if not 0 <= paragraph_index < len(origins) or start > end:
            return False
        indexes = []
        for index in range(max(0, start), min(end, len(pairs))):
            if index in owner:
                return False
            owner[index] = paragraph_index
            indexes.append(index)
        by_paragraph[paragraph_index] = (indexes, row.get("separators"))
    if set(owner) != set(range(len(pairs))):
        return False
    for paragraph_index, (indexes, separators) in by_paragraph.items():
        if not indexes:
            continue
        if paragraph_index >= len(cleaned):
            return False
        parts = [pairs[index].get("source") or "" for index in indexes]
        if not _same_paragraph(_adjacent_text(parts, separators),
                               cleaned[paragraph_index]):
            return False
    changed = False
    for index, paragraph_index in owner.items():
        if SOURCE_REFS not in pairs[index]:
            pairs[index][SOURCE_REFS] = list(dict.fromkeys(origins[paragraph_index]))
            changed = True
    return changed


#: Inputs for which :func:`bind_source_references` already found that the pairs
#: cannot be bound (exact keys, most recent last).
_UNBINDABLE: "collections.OrderedDict[tuple, None]" = collections.OrderedDict()


def bind_source_references(state: dict) -> bool:
    """Attach raw paragraph ordinals before an edit changes CAT ordinals.

    Only a verified, unedited initial segmentation can be backfilled. Existing
    references are copied by edits and never recomputed from current ordinals.
    No source parsing or filesystem writes are needed here.

    An exclusion is not "unedited" — the pair is gone — but its positional map
    is maintained, so it is bound from ``segmentation.paragraph_ranges``
    instead of being refused: otherwise excluding one structural fragment would
    silently cost the task its image/text association for every other paragraph.
    """
    if not isinstance(state, dict):
        return False
    pairs = state.get("pairs") or []
    if any(not isinstance(pair, dict) for pair in pairs):
        return False
    if not pairs or all(SOURCE_REFS in pair for pair in pairs):
        return False
    raw = state.get("source_paras") or []
    cleaned = state.get("source_paragraphs") or []
    if not raw:
        return False
    if not cleaned:
        cleaned = raw
    cleanup = state.get("source_cleanup") or {}
    origins = cleanup.get("output_input_indices")
    if origins is None:
        if [_normal(p) for p in raw] != [_normal(p) for p in cleaned]:
            return False
        origins = [[i] for i in range(len(raw))]
    if len(origins) != len(cleaned) or any(
        not refs or any(type(ref) is not int or not 0 <= ref < len(raw) for ref in refs)
        for refs in origins
    ):
        return False
    meta = state.get("segmentation") or {}
    history = state.get("segment_structure_history") or []
    # Structure edits that only remove or restore whole segments.  Every one of
    # them keeps ``paragraph_ranges`` positionally valid, which is what the map
    # is checked against below.
    exclusion_ops = {"exclude", "include", "scope_exclude", "scope_include"}
    if state.get("excluded_segments") and all(
            isinstance(record, dict) and record.get("operation") in exclusion_ops
            for record in history):
        # An exclusion is recorded as a structure edit, but its positional map
        # is maintained and is checked row by row below: an excluded paragraph
        # has an empty range, and every remaining paragraph must still rebuild
        # exactly from its segments.  Refusing here (before the check) is what
        # made a real PDF freeze without any delivery snapshot: the exclusion
        # was legitimate, the map was intact, and the task still lost every
        # image/text reference.  A split, merge or source rewrite does not keep
        # that validity and stays refused.
        return _bind_from_paragraph_ranges(
            pairs, origins, meta.get("paragraph_ranges") or [], cleaned)
    if history:
        # A recorded structure edit (split/merge/source rewrite) means the map
        # below is stale by construction: never backfill from it.
        return False
    # Re-segmenting the whole document costs ~0.3 s on a book and runs before
    # every saved edit; when the pairs cannot be bound (they do not match the
    # initial segmentation) the answer is the same until one of the inputs
    # changes, so a refusal is remembered for exactly these inputs.
    preserve_line_indexes: set[int] = set()
    raw_quotes = {
        int(idx) for idx in (state.get("extraction_report") or {}).get("pre_quote_paragraphs") or []
        if isinstance(idx, int) and not isinstance(idx, bool)
    }
    if raw_quotes:
        for cleaned_idx, refs in enumerate(origins):
            if any(ref in raw_quotes for ref in refs):
                preserve_line_indexes.add(cleaned_idx)
    key = (tuple(cleaned), tuple(tuple(refs) for refs in origins),
           meta.get("mode") or "paragraph", state.get("source_lang"),
           tuple(sorted(preserve_line_indexes)),
           tuple(pair.get("source") for pair in pairs))
    if key in _UNBINDABLE:
        return False
    units, rebuilt = segmentation.segment_paragraphs(
        cleaned, mode=meta.get("mode") or "paragraph",
        source_lang=state.get("source_lang"),
        preserve_line_indexes=preserve_line_indexes or None)
    # Partial translation batches can also be bound while they still occupy
    # the initial prefix. Never accept matching length alone.
    if len(pairs) > len(units) or any(
        _normal(pair.get("source")) != _normal(units[i])
        for i, pair in enumerate(pairs)
    ):
        _UNBINDABLE[key] = None
        while len(_UNBINDABLE) > 8:
            _UNBINDABLE.popitem(last=False)
        return False
    changed = False
    for item in rebuilt["paragraph_ranges"]:
        refs = list(dict.fromkeys(origins[item["paragraph_index"]]))
        for index in range(item["start"], min(item["end"], len(pairs))):
            if SOURCE_REFS not in pairs[index]:
                pairs[index][SOURCE_REFS] = list(refs)
                changed = True
    return changed


def _docx_source(source: bytes, *, preserve_line_breaks: bool = False):
    from .docx_roundtrip import extract_docx_paragraph_entries

    document = Document(io.BytesIO(source))
    nodes, paragraphs, media, warnings = [], [], {}, []
    for paragraph in document.paragraphs:
        kept = extract_docx_paragraph_entries(
            paragraph.text, preserve_line_breaks=preserve_line_breaks
        )
        for part in kept:
            ref = len(paragraphs)
            paragraphs.append(part)
            style = paragraph.style.style_id if paragraph.style is not None else ""
            role = "heading" if style.startswith("Heading") or style == "Title" else "body"
            nodes.append({"kind": "text", "ref": ref, "role": role})
        # Inline/floating pictures are emitted after their complete paragraph.
        # Each occurrence is kept even when the package reuses one media part.
        picture_nodes = list(paragraph._p.iter(qn("a:blip")))
        picture_nodes += list(paragraph._p.iter("{urn:schemas-microsoft-com:vml}imagedata"))
        for picture in picture_nodes:
            rid = picture.get(qn("r:embed")) or picture.get(qn("r:id"))
            if not rid:
                raise EpubExportError("EPUB 无法读取 DOCX 的外链图片，请先将图片嵌入源文件。")
            part = document.part.related_parts.get(rid)
            if part is None:
                raise EpubExportError("EPUB 图片资源缺失，请检查源 DOCX。")
            data = part.blob
            if data.startswith(b"\x89PNG\r\n\x1a\n"):
                ext, mime = "png", "image/png"
            elif data.startswith(b"\xff\xd8"):
                ext, mime = "jpg", "image/jpeg"
            else:
                try:
                    pixmap = fitz.Pixmap(data)
                    if pixmap.colorspace and pixmap.colorspace.n > 3:
                        pixmap = fitz.Pixmap(fitz.csRGB, pixmap)
                    data = pixmap.tobytes("png")
                    ext, mime = "png", "image/png"
                except Exception as exc:
                    raise EpubExportError("EPUB 暂不支持该 DOCX 图片格式，请将其转换为 PNG/JPEG 后重新导入。") from exc
            name = f"images/image-{len(media) + 1:04d}.{ext}"
            media[name] = (data, mime)
            nodes.append({"kind": "image", "name": name})
        if any(True for _ in paragraph._p.iter(qn("wp:anchor"))):
            warnings.append("DOCX 浮动图片已放在其锚定段落之后。")
    if document.tables:
        warnings.append("DOCX 表格及表格内图片未纳入此版 EPUB；导入范围说明仍适用。")
    if any(True for _ in document.element.body.iter(qn("w:txbxContent"))):
        warnings.append("DOCX 文本框内容未纳入此版 EPUB。")
    cover = None
    if nodes and nodes[0]["kind"] == "image":
        cover = nodes.pop(0)["name"]
    return paragraphs, nodes, media, warnings, cover


_IMAGE_SIGNATURES = (
    (b"\x89PNG\r\n\x1a\n", "png", "image/png"),
    (b"\xff\xd8", "jpg", "image/jpeg"),
    (b"GIF87a", "gif", "image/gif"),
    (b"GIF89a", "gif", "image/gif"),
    (b"BM", "bmp", "image/bmp"),
    (b"II*\x00", "tiff", "image/tiff"),
    (b"MM\x00*", "tiff", "image/tiff"),
)

_SKIP_IMAGE_LABELS = {
    "missing": "资源缺失",
    "encrypted": "资源已加密",
    "external": "外链图片（未联网下载）",
    "unreadable": "资源无法读取",
    "unsupported": "图片格式无法识别",
    "vector_svg": "无内嵌位图的矢量 SVG",
    "css_background": "样式表背景图（没有元素实际使用）",
}


def _image_type(data: bytes):
    """Return ``(extension, media type)`` from the actual bytes, not the manifest."""
    if not data:
        return None
    for signature, extension, mime in _IMAGE_SIGNATURES:
        if data.startswith(signature):
            return extension, mime
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp", "image/webp"
    head = data[:2048].lstrip().lower()
    if b"<svg" in head:
        return "svg", "image/svg+xml"
    return None


def _register_media(media: dict, seen: dict, data: bytes, extension: str, mime: str) -> str:
    """One package file per distinct image; repeated references reuse the name."""
    digest = hashlib.sha256(data).hexdigest()
    name = seen.get(digest)
    if name is None:
        name = f"images/image-{len(media) + 1:04d}.{extension}"
        media[name] = (data, mime)
        seen[digest] = name
    return name


def _svg_attributes_href(element) -> str:
    for key in ("href", "{http://www.w3.org/1999/xlink}href"):
        value = element.get(key)
        if value:
            return str(value)
    for key, value in element.attrib.items():
        if str(key).lower().endswith("href") and value:
            return str(value)
    return ""


def _svg_image_hrefs(data: bytes) -> list[str]:
    try:
        root = SafeElementTree.fromstring(data)
    except Exception:  # noqa: BLE001 - a malformed SVG is reported as broken
        return []
    return [_svg_attributes_href(node) for node in root.iter()
            if str(node.tag).split("}")[-1].split(":")[-1].lower() == "image"]


def _zip_target(base_path: str, href) -> str | None:
    """Resolve a relative image href to a ZIP entry name (POSIX semantics only)."""
    text = str(href or "").strip()
    if not text:
        return None
    parts = urlsplit(text)
    if parts.scheme or text.startswith("//"):
        return None
    path = unquote(parts.path or "")
    if not path:
        return None
    return posixpath.normpath(posixpath.join(posixpath.dirname(base_path), path))


def _svg_embedded_image(book, svg_path: str, data: bytes, encrypted, paths: set):
    """Unwrap an SVG that only wraps a bitmap (the sample cover does this)."""
    for href in _svg_image_hrefs(data):
        target = _zip_target(svg_path, href)
        if not target or target in encrypted or target not in book.namelist():
            continue
        try:
            inner = book.read(target)
        except Exception:  # noqa: BLE001 - one unreadable wrapper must not block delivery
            continue
        kind = _image_type(inner)
        if kind is not None and kind[0] != "svg":
            paths.add(target)
            return inner, kind
    return None


def _svg_unresolved_reason(book, svg_path: str, hrefs, encrypted) -> str:
    """Why an SVG that references a bitmap cannot be turned into a bitmap.

    ``_svg_embedded_image`` returns ``None`` for several different failures;
    the report must name the actual one so a missing resource is not presented
    as an inline vector graphic.
    """
    for href in hrefs:
        text = str(href or "").strip()
        if not text:
            return "missing"
        if urlsplit(text).scheme or text.startswith("//"):
            return "external"
        target = _zip_target(svg_path, text)
        if target is None:
            return "missing"
        if target in encrypted:
            return "encrypted"
        if target not in book.namelist():
            return "missing"
        try:
            inner = book.read(target)
        except Exception:  # noqa: BLE001 - report the package failure instead of a blank image
            return "unreadable"
        kind = _image_type(inner)
        if kind is None or kind[0] == "svg":
            return "unsupported"
    return "unsupported"


def _epub_cover(book, package_path: str, package, manifest: dict, encrypted,
                media: dict, seen: dict, warnings: list[str]):
    """Find the declared cover (EPUB 3 property or EPUB 2 meta) and load it."""
    item = next((value for value in manifest.values()
                 if "cover-image" in (value.get("properties") or "").split()), None)
    if item is None:
        meta = package.find("./{*}metadata/{*}meta[@name='cover']")
        if meta is not None:
            item = manifest.get(str(meta.get("content") or "").strip())
    if item is None or not item.get("href"):
        return None, frozenset()
    from .text_import import epub_item_path

    path = epub_item_path(package_path, item.get("href"))
    if path in encrypted:
        warnings.append("EPUB 封面图片已加密，未纳入译文。")
        return None, frozenset()
    if path not in book.namelist():
        warnings.append("EPUB 封面图片缺失，未纳入译文。")
        return None, frozenset()
    try:
        data = book.read(path)
    except Exception:  # noqa: BLE001 - the cover is optional, never block delivery
        warnings.append("EPUB 封面图片无法读取，未纳入译文。")
        return None, frozenset()
    paths = {path}
    kind = _image_type(data)
    if kind is not None and kind[0] == "svg":
        embedded = _svg_embedded_image(book, path, data, encrypted, paths)
        if embedded is None:
            warnings.append("EPUB 封面是无内嵌位图的矢量 SVG，未纳入译文。")
            return None, frozenset()
        data, kind = embedded
    if kind is None:
        warnings.append("EPUB 封面图片格式无法识别，未纳入译文。")
        return None, frozenset()
    return _register_media(media, seen, data, *kind), frozenset(paths)


def _decode_data_uri(uri: str) -> bytes | None:
    try:
        header, payload = uri.split(",", 1)
    except ValueError:
        return None
    try:
        if ";base64" in header.lower():
            return base64.b64decode(payload, validate=False)
        return unquote_to_bytes(payload)
    except Exception:  # noqa: BLE001 - a broken data URI is skipped with a warning
        return None


# --- CSS background images -------------------------------------------------
#
# A real book can carry a picture only as a CSS background (``table.rabbithole
# { background: url(...) }``).  The image is in the package manifest and must
# reach the delivery, or at least the report — before this the export claimed
# "skipped 0" while quietly dropping it.  Only statically decidable selectors
# are honoured; anything ambiguous is left alone and reported instead.

_CSS_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
_CSS_BLOCK_RE = re.compile(r"(?s)(?P<selector>[^{}]+)\{(?P<body>[^{}]*)\}")
_CSS_URL_RE = re.compile(
    r"url\(\s*(?P<quote>['\"]?)(?P<href>[^'\")]+)(?P=quote)\s*\)", re.IGNORECASE)
_CSS_BACKGROUND_RE = re.compile(
    r"\bbackground(?:-image)?\s*:", re.IGNORECASE)
_CSS_INLINE_BACKGROUND_RE = re.compile(
    r"background(?:-image)?\s*:[^;{}]*?url\(\s*(?P<quote>['\"]?)"
    r"(?P<href>[^'\")]+)(?P=quote)\s*\)", re.IGNORECASE)
_CSS_LINK_RE = re.compile(
    r"<link\b[^>]*\brel\s*=\s*['\"]?[^'\">]*stylesheet[^>]*>", re.IGNORECASE)
_CSS_HREF_ATTR_RE = re.compile(
    r"\bhref\s*=\s*(?P<quote>['\"])(?P<href>.*?)(?P=quote)",
    re.IGNORECASE | re.DOTALL)
_INLINE_STYLE_RE = re.compile(
    r"<style\b[^>]*>(?P<css>.*?)</style>", re.IGNORECASE | re.DOTALL)
_INLINE_STYLE_TYPE_RE = re.compile(
    r"\btype\s*=\s*['\"](?P<type>[^'\"]*)['\"]", re.IGNORECASE)


def _element_tag(element) -> str:
    return str(getattr(element, "tag", "")).split("}")[-1].split(":")[-1].lower()


def _flatten_at_rules(css: str, depth: int = 0, *, keep_nested: bool = True) -> str:
    """Drop at-rule wrappers but keep the style rules inside them.

    ``@media``/``@supports`` bodies contain ordinary rules; ``@font-face`` and
    ``@import`` do not carry a usable background.  Keeping the inner text lets
    one flat rule scan see a media-specific background instead of losing it.
    """
    if depth > 6:
        return ""
    text = str(css or "")
    out: list[str] = []
    index = 0
    while index < len(text):
        match = re.search(r"@[-\w]+\s*[^{;]*", text[index:])
        if match is None:
            out.append(text[index:])
            break
        start = index + match.start()
        out.append(text[index:start])
        opening = text.find("{", start)
        semicolon = text.find(";", start)
        if opening < 0 or (0 <= semicolon < opening):
            index = (semicolon + 1) if semicolon >= 0 else len(text)
            continue
        level = 0
        end = opening
        while end < len(text):
            if text[end] == "{":
                level += 1
            elif text[end] == "}":
                level -= 1
                if level == 0:
                    break
            end += 1
        if keep_nested:
            out.append(_flatten_at_rules(text[opening + 1:end], depth + 1))
        index = end + 1
    return "".join(out)


def _simple_selector(selector: str):
    """Reduce one CSS selector to a compound that can be matched statically.

    Only the rightmost compound of a descendant/child selector is used, with
    attribute selectors and pseudo-classes removed.  Anything that cannot be
    decided without a layout engine returns ``None``, so a decorative picture
    is never attached to a guessed element.
    """
    text = str(selector or "").strip()
    if not text or "|" in text:
        return None
    tokens = re.findall(r"[^\s>+~]+", text)
    if not tokens:
        return None
    compound = re.sub(r"\[[^\]]*\]", "", tokens[-1])
    compound = compound.split(":", 1)[0]
    if not compound or any(char in compound for char in "()[]"):
        return None
    match = re.fullmatch(r"(?P<tag>[A-Za-z][\w-]*)?(?P<rest>(?:[.#][\w-]+)*)",
                         compound)
    if match is None:
        return None
    tag = (match.group("tag") or "").casefold()
    rest = match.group("rest") or ""
    if not tag and not rest:
        return None
    classes = frozenset(part[1:] for part in re.findall(r"\.[\w-]+", rest))
    ids = re.findall(r"#([\w-]+)", rest)
    if len(ids) > 1:
        return None
    return tag, classes, (ids[0] if ids else "")


def _css_background_rules(text: str):
    """``[((tag, classes, id), href), ...]`` for every background image."""
    css = _flatten_at_rules(_CSS_COMMENT_RE.sub("", str(text or "")))
    rules = []
    for block in _CSS_BLOCK_RE.finditer(css):
        body = block.group("body")
        if not _CSS_BACKGROUND_RE.search(body):
            continue
        hrefs = [match.group("href").strip() for match in _CSS_URL_RE.finditer(body)]
        hrefs = [href for href in hrefs
                 if href and not href.casefold().startswith(("data:", "var("))]
        if not hrefs:
            continue
        for selector in block.group("selector").split(","):
            compound = _simple_selector(selector)
            if compound is None:
                continue
            for href in hrefs:
                rules.append((compound, href))
    return rules


_CSS_MEDIA_ATTR_RE = re.compile(r"""\bmedia\s*=\s*(['"])(.*?)\1""", re.IGNORECASE)


def _epub_stylesheets(book, path: str, content: str, encrypted: set, cache: dict):
    """Read linked and inline CSS in document order."""
    from .text_import import decode_text

    tags = sorted([*_CSS_LINK_RE.finditer(content), *_INLINE_STYLE_RE.finditer(content)],
                  key=lambda tag: tag.start())
    for tag in tags:
        header = tag.group(0).split(">", 1)[0]
        media = _CSS_MEDIA_ATTR_RE.search(header)
        media = media.group(2).strip().casefold() if media else ""
        if "css" in tag.groupdict():
            style_type = _INLINE_STYLE_TYPE_RE.search(header)
            if not style_type or style_type.group("type").strip().lower() in ("", "text/css"):
                yield path, tag.group("css"), media
            continue
        match = _CSS_HREF_ATTR_RE.search(header)
        if match is None:
            continue
        sheet = _zip_target(path, match.group("href"))
        if sheet is None or sheet in encrypted:
            continue
        if sheet not in cache:
            try:
                cache[sheet] = decode_text(book.read(sheet))
            except (KeyError, OSError, ValueError, RuntimeError, zipfile.BadZipFile, NotImplementedError):
                cache[sheet] = ""
        yield sheet, cache[sheet], media


def _epub_background_rules(path: str, stylesheets: list, cache: dict) -> tuple[list, set[str]]:
    """Stylesheet backgrounds reaching one spine document, and their targets."""

    rules: list = []
    targets: set[str] = set()
    base = posixpath.dirname(path) or "."

    def add(css_text: str, document_path: str) -> None:
        for compound, href in _css_background_rules(css_text):
            resolved = _zip_target(document_path, href)
            if resolved is None:
                continue
            targets.add(resolved)
            rules.append((compound, posixpath.relpath(resolved, base)))

    for sheet, css, _media in sorted(stylesheets, key=lambda style: style[0] == path):
        if sheet == path:
            add(css, path)
            continue
        if sheet not in cache:
            cache[sheet] = _css_background_rules(css)
        for compound, href in cache[sheet]:
            resolved = _zip_target(sheet, href)
            if resolved is None:
                continue
            targets.add(resolved)
            rules.append((compound, posixpath.relpath(resolved, base)))
    return rules, targets


def _background_resolver(rules: list, document_path: str):
    """Return the background image one element inherits from document styles."""
    base = posixpath.dirname(document_path) or "."

    def resolve(element) -> str:
        style = str(element.get("style") or "")
        if style:
            match = _CSS_INLINE_BACKGROUND_RE.search(style)
            if match:
                target = _zip_target(document_path, match.group("href").strip())
                if target is not None:
                    return posixpath.relpath(target, base)
        tag = _element_tag(element)
        classes = frozenset(str(element.get("class") or "").split())
        ident = str(element.get("id") or "")
        for (rule_tag, rule_classes, rule_id), href in reversed(rules):
            if rule_tag and rule_tag != tag:
                continue
            if rule_id and rule_id != ident:
                continue
            if rule_classes and not rule_classes <= classes:
                continue
            return href
        return ""

    return resolve


_CSS_DISPLAY_RE = re.compile(r"(?:^|;)\s*display\s*:\s*([\w -]+?)\s*(!important)?\s*(?=;|$)",
                             re.IGNORECASE)
_CSS_STATIC_SELECTOR_RE = re.compile(r"[A-Za-z][\w-]*(?:[.#][\w-]+)*|(?:[.#][\w-]+)+")


def _display_value(css: str) -> tuple[bool, str]:
    value, priority = max(reversed(_CSS_DISPLAY_RE.findall(css)),
                          key=lambda declaration: bool(declaration[1]), default=("", ""))
    return bool(priority), value.casefold()


def _css_display_rules(css: str):
    # Conditional rules can differ across readers. Only use unconditional
    # declarations with compound selectors we can evaluate in full.
    for block in _CSS_BLOCK_RE.finditer(_flatten_at_rules(_CSS_COMMENT_RE.sub("", css), keep_nested=False)):
        important, value = _display_value(block.group("body"))
        if not value:
            continue
        for selector in block.group("selector").split(","):
            selector = selector.strip()
            compound = _simple_selector(selector) if _CSS_STATIC_SELECTOR_RE.fullmatch(selector) else None
            if compound:
                tag, _, ident = compound
                priority = (important, False, bool(ident), selector.count("."), bool(tag))
                yield compound, priority, value


def _epub_hidden_resolver(path: str, stylesheets: list, display_cache: dict):
    rules = []
    for sheet, css, media in stylesheets:
        if media not in ("", "all"):
            continue
        if sheet == path:
            rules.extend(_css_display_rules(css))
        else:
            if sheet not in display_cache:
                display_cache[sheet] = list(_css_display_rules(css))
            rules.extend(display_cache[sheet])

    @cache
    def hidden(element) -> bool:
        if element is None:
            return False
        if "hidden" in element.attrib or hidden(element.getparent()):
            return True
        tag, classes, ident = _element_tag(element), set(element.get("class", "").split()), element.get("id")
        important, display = _display_value(element.get("style", ""))
        priority = (important, bool(display), False, 0, False)
        for (rule_tag, rule_classes, rule_id), rank, value in rules:
            if (rank >= priority and (not rule_tag or rule_tag == tag)
                    and (not rule_id or rule_id == ident) and rule_classes <= classes):
                priority, display = rank, value
        return display == "none"

    return hidden


def _paragraph_href(owners: set, *, starts_with_link: bool = False) -> str | None:
    """Return the href that covers the entire paragraph, if there is one.

    A TOC entry often wraps only its chapter number in ``<a>`` and leaves the
    title as plain text after it.  When a run of consecutive paragraphs starts
    with the same single link, the whole entry belongs to that target (#877).
    """
    hrefs = {
        next((ancestor.get("href") for ancestor in (owner, *owner.iterancestors())
              if _element_tag(ancestor) == "a"), None)
        for owner in owners
    }
    if starts_with_link:
        links = {href for href in hrefs if href}
        if len(links) == 1:
            return links.pop()
    return hrefs.pop() if len(hrefs) == 1 else None


def _paragraph_hrefs(owners: set) -> set:
    """Every distinct link target inside a paragraph (for unmapped reporting)."""
    hrefs = set()
    for owner in owners:
        href = next((ancestor.get("href") for ancestor in (owner, *owner.iterancestors())
                     if _element_tag(ancestor) == "a"), None)
        if href:
            hrefs.add(str(href).strip())
    return hrefs


_SAFE_EXTERNAL_SCHEMES = frozenset({"http", "https", "mailto"})


def _is_safe_external_href(href: str) -> bool:
    """Return True for safe external link schemes (http, https, mailto)."""
    try:
        parts = urlsplit(str(href or "").strip())
    except ValueError:
        return False
    return parts.scheme.lower() in _SAFE_EXTERNAL_SCHEMES


def _epub_link_destination(path: str, href: str, documents: dict) -> int | None:
    try:
        parts = urlsplit(href)
    except ValueError:
        return None
    if parts.scheme or parts.netloc or href.startswith("//"):
        return None
    destination = _zip_target(path, href) if parts.path else path
    start, anchors = documents.get(destination, (None, {}))
    return anchors.get(unquote(parts.fragment)) if parts.fragment else start


def _epub_source(source: bytes, *, stats: dict | None = None,
                 translate_pre_quotes: bool = True,
                 include_nonlinear_notes: bool = True):
    """Read source order, paragraph breaks and images from an EPUB payload.

    Returns the same five-tuple as :func:`_docx_source`.  Image positions are
    source paragraph boundaries (independent blocks sit between paragraphs,
    inline images follow their complete paragraph), never offsets inside a
    translated paragraph.  Every reference is kept even when the package stores
    one file; the cover is returned separately and is not repeated in the body.
    """
    from .text_import import _html_paragraphs, decode_text, epub_spine_entries, open_epub

    if stats is None:
        stats = {}
    stats.setdefault("reference_count", 0)
    stats.setdefault("cover_reference_count", 0)
    skipped = stats.setdefault("skipped_reasons", {})
    paragraphs: list[str] = []
    media: dict[str, tuple[bytes, str]] = {}
    attachments_at: dict[int, list[tuple[tuple[int, int, int], dict]]] = collections.defaultdict(list)
    chapter_index = 0
    warnings: list[str] = []
    seen: dict[str, str] = {}
    heading_levels: dict[int, int] = {}
    document_starts: set[int] = set()
    document_types: dict[int, str] = {}
    css_cache: dict[str, str] = {}
    background_cache: dict[str, list] = {}
    display_cache: dict[str, list] = {}
    documents: dict[str, tuple[int | None, dict[str, int]]] = {}
    paragraph_links: dict[int, tuple[str, str]] = {}
    hidden_paragraphs: set[int] = set()
    css_targets_all: set[str] = set()
    used_targets: set[str] = set()
    unmapped_links: list[dict] = []
    raw_inline_links: list[dict] = []
    global_anchor_spans: dict[tuple[str, str], tuple[int, int]] = {}
    explicit_footnote_refs: set[int] = set()
    footnote_container_by_ref: dict[int, tuple[str, int]] = {}
    source_inline_styles: dict[int, list[dict]] = {}
    emphasis_cache: dict = {}
    from .epub_inline_css import build_epub_emphasis_resolver

    def skip(reason: str) -> None:
        skipped[reason] = int(skipped.get(reason, 0)) + 1

    with open_epub(source) as (book, package_path, package, manifest, spine, encrypted):
        cover, cover_paths = _epub_cover(
            book, package_path, package, manifest, encrypted, media, seen, warnings)
        for _item, path, content in epub_spine_entries(
                book, package_path, manifest, spine, encrypted,
                include_nonlinear_notes=include_nonlinear_notes):
            if content is None:
                continue
            chapter_index += 1
            if isinstance(content, bytes):
                content = decode_text(content)
            images: list[dict] = []
            headings: list[dict] = []
            anchors: dict[str, int] = {}
            text_owners: list[set] = []
            link_starts: list[bool] = []
            verbatim_blocks: list[dict] = []
            stylesheets = list(_epub_stylesheets(book, path, content, encrypted, css_cache))
            rules, css_targets = _epub_background_rules(path, stylesheets, background_cache)
            css_targets_all |= css_targets
            # Always resolve inline ``style`` declarations too; linked rules may
            # be absent while one element carries its own background.
            decorations = _background_resolver(rules, path)
            hidden = _epub_hidden_resolver(path, stylesheets, display_cache)
            emphasis_resolver = build_epub_emphasis_resolver(path, stylesheets, emphasis_cache)
            hidden_anchor_names: set[str] = set()
            anchor_spans: dict[str, tuple[int, int]] = {}
            chapter_inline_links: list[dict] = []
            chapter_footnote_refs: set[int] = set()
            chapter_footnote_containers: dict[int, int] = {}
            chapter_inline_styles: list[list[dict]] = []
            chapter, _omitted = _html_paragraphs(
                content, headings=headings, anchors=anchors, images=images,
                decorations=decorations, text_owners=text_owners,
                hidden=hidden, hidden_anchors=hidden_anchor_names,
                anchor_spans=anchor_spans, link_starts=link_starts,
                verbatim=verbatim_blocks, inline_links=chapter_inline_links,
                footnote_paragraphs=chapter_footnote_refs,
                footnote_containers=chapter_footnote_containers,
                inline_styles=chapter_inline_styles,
                emphasis_resolver=emphasis_resolver,
                translate_pre_quotes=translate_pre_quotes)
            offset = len(paragraphs)
            for local_idx, spans in enumerate(chapter_inline_styles):
                if spans:
                    source_inline_styles[offset + local_idx] = spans
            for item in chapter_inline_links:
                item["paragraph"] = offset + int(item["paragraph"])
                item["path"] = path
                raw_inline_links.append(item)
            for fn_local_ref in chapter_footnote_refs:
                explicit_footnote_refs.add(offset + fn_local_ref)
            for fn_local_ref, cid in chapter_footnote_containers.items():
                footnote_container_by_ref[offset + fn_local_ref] = (path, cid)
            for block in verbatim_blocks:
                if block.get("hidden"):
                    continue  # never re-show what the source hides (CX-47)
                attachments_at[offset + int(block["at"])].append((
                    (chapter_index, int(block.get("order") or 0), 0),
                    {"kind": "verbatim", "text": block["text"], "verbatim_kind": block["kind"]},
                ))
            first_visible = None
            for local_ref, owners in enumerate(text_owners):
                ref = offset + local_ref
                if owners and all(hidden(element) for element in owners):
                    hidden_paragraphs.add(ref)
                    continue
                if first_visible is None:
                    first_visible = ref
                starts_with_link = bool(
                    local_ref < len(link_starts) and link_starts[local_ref])
                # Only a run of consecutive linked entries is a TOC; a single
                # prose paragraph that starts with a link keeps its old scope.
                in_link_run = starts_with_link and (
                    (local_ref > 0 and local_ref - 1 < len(link_starts)
                     and link_starts[local_ref - 1])
                    or (local_ref + 1 < len(link_starts)
                        and link_starts[local_ref + 1]))
                href = _paragraph_href(owners, starts_with_link=in_link_run)
                hrefs = _paragraph_hrefs(owners)
                if href and href.strip():
                    paragraph_links[ref] = (path, href.strip())
                elif hrefs:
                    # A paragraph whose link covers only part of it, or a merged
                    # run with several links, cannot be attributed to one target.
                    # Say so instead of silently dropping the link (#877).
                    unmapped_links.append({
                        "paragraph": ref, "hrefs": sorted(hrefs)[:6],
                        "reason": "multiple_links" if len(hrefs) > 1
                        else "partial_paragraph",
                    })
            # An anchor on a visible container must land on the first visible
            # paragraph at or after it; when that paragraph is hidden only
            # because the anchor sits on a hidden element itself, the anchor
            # keeps pointing there and the link is refused as before.
            anchor_refs = {}
            for anchor, index in anchors.items():
                if index >= len(chapter):
                    continue
                ref = offset + index
                if anchor not in hidden_anchor_names:
                    # Stay inside the element that carries the id: a container
                    # whose every paragraph is hidden has no visible target, and
                    # the link must be refused instead of jumping to the next
                    # section (CX-47).
                    span = anchor_spans.get(anchor, (index, len(chapter)))
                    limit = offset + min(span[1], len(chapter))
                    ref = next((candidate for candidate in range(ref, limit)
                                if candidate not in hidden_paragraphs), ref)
                anchor_refs[anchor] = ref
                span = anchor_spans.get(anchor)
                if span is not None:
                    span_start = offset + int(span[0])
                    span_end = offset + min(int(span[1]), len(chapter))
                    if span_end <= span_start:
                        span_end = min(span_start + 1, offset + len(chapter))
                    global_anchor_spans[(path, anchor)] = (span_start, span_end)
            documents.setdefault(path, (first_visible, anchor_refs))
            if first_visible is not None:
                document_starts.add(first_visible)
                document_types[first_visible] = _epub_document_type(content)
            paragraphs.extend(chapter)
            for item in headings:
                index = offset + int(item["index"])
                if 0 <= index < len(paragraphs):
                    heading_levels[index] = int(item["level"])
            for record in images:
                stats["reference_count"] += 1
                if record.get("tag") == "vector-svg":
                    skip("vector_svg")
                    continue
                href = str(record.get("href") or "").strip()
                if href.lower().startswith("data:"):
                    data = _decode_data_uri(href)
                    kind = _image_type(data or b"")
                    if kind is None:
                        skip("unsupported")
                        continue
                    name = _register_media(media, seen, data, *kind)
                    img_node: dict = {"kind": "image", "name": name}
                    alt_text = str(record.get("alt") or "").strip()
                    if alt_text:
                        img_node["alt"] = alt_text
                    attachments_at[offset + int(record["at"])].append((
                        (chapter_index, int(record.get("order") or 0), 1),
                        img_node,
                    ))
                    continue
                target = _zip_target(path, href)
                if target is None:
                    skip("external" if href else "missing")
                    continue
                if cover and target in cover_paths:
                    stats["cover_reference_count"] += 1
                    continue
                if target in encrypted:
                    skip("encrypted")
                    continue
                if target not in book.namelist():
                    skip("missing")
                    continue
                try:
                    data = book.read(target)
                except Exception:  # noqa: BLE001 - one bad package entry must not block delivery
                    skip("unreadable")
                    continue
                kind = _image_type(data)
                if kind is None:
                    skip("unsupported")
                    continue
                if kind[0] == "svg":
                    hrefs = _svg_image_hrefs(data)
                    if hrefs:
                        # An SVG wrapper around an in-package bitmap is
                        # unwrapped so the EPUB carries the actual image.  A
                        # wrapper whose only references are missing/external
                        # must not become a blank SVG picture.
                        embedded = _svg_embedded_image(
                            book, target, data, encrypted, set())
                        if embedded is None:
                            skip(_svg_unresolved_reason(
                                book, target, hrefs, encrypted))
                            continue
                        data, kind = embedded
                    # A pure vector SVG (no <image>) stays as-is: it is a core
                    # EPUB media type. The DOCX rebuild rasterizes it and skips
                    # + reports the one it cannot convert.
                name = _register_media(media, seen, data, *kind)
                img_node = {"kind": "image", "name": name}
                alt_text = str(record.get("alt") or "").strip()
                if alt_text:
                    img_node["alt"] = alt_text
                attachments_at[offset + int(record["at"])].append((
                    (chapter_index, int(record.get("order") or 0), 1),
                    img_node,
                ))
                used_targets.add(target)
        # A stylesheet is shared by every chapter it reaches, so "the picture
        # was not used" can only be decided once the whole book is read.
        for target in sorted(css_targets_all - used_targets):
            if cover and target in cover_paths:
                continue
            # The stylesheet references the picture but no element in the book
            # carries that selector: it is not in the body, so report it
            # instead of claiming that nothing was left out.
            skip("css_background")

    warnings.append("EPUB 译文按阅读顺序重建，不保留源书排版；目录按源书 spine 与标题重建。")
    if media:
        warnings.append("EPUB 图片按原阅读顺序保留；图片内部文字保持原样。")
    skipped_count = sum(int(count) for count in skipped.values())
    if skipped_count:
        details = "、".join(
            f"{_SKIP_IMAGE_LABELS.get(reason, reason)} {count} 处"
            for reason, count in skipped.items())
        warnings.append(f"EPUB 有 {skipped_count} 处图片未纳入译文：{details}。")
    from .epub_footnotes import resolve_epub_footnotes

    noterefs_by_ref, backlinks_by_ref, footnote_refs, handled_footnote_hrefs = (
        resolve_epub_footnotes(
            raw_inline_links, documents, global_anchor_spans,
            explicit_footnote_refs, paragraph_links, hidden_paragraphs,
        )
    )
    inline_links_by_ref: dict[int, list[dict]] = {}
    handled_inline_hrefs: dict[int, set[str]] = {}
    for raw in raw_inline_links:
        if raw.get("hidden"):
            continue
        ref = int(raw["paragraph"])
        if ref in hidden_paragraphs:
            continue
        href = str(raw.get("href") or "").strip()
        if not href:
            continue
        if href in (handled_footnote_hrefs.get(ref) or ()):
            continue
        if ref in paragraph_links and ref not in noterefs_by_ref and ref not in backlinks_by_ref:
            continue
        if _is_safe_external_href(href):
            inline_links_by_ref.setdefault(ref, []).append({
                "kind": "external",
                "href": href,
                "text": str(raw.get("text") or "").strip(),
                "title": str(raw.get("title") or "").strip(),
                "raw_href": href,
            })
            handled_inline_hrefs.setdefault(ref, set()).add(href)
            continue
        destination = _epub_link_destination(raw["path"], href, documents)
        if destination is not None:
            inline_links_by_ref.setdefault(ref, []).append({
                "kind": "internal",
                "target_ref": destination,
                "text": str(raw.get("text") or "").strip(),
                "title": str(raw.get("title") or "").strip(),
                "raw_href": href,
            })
            handled_inline_hrefs.setdefault(ref, set()).add(href)

    handled_all_hrefs: dict[int, set[str]] = {}
    for mapping in (handled_footnote_hrefs, handled_inline_hrefs):
        for p_ref, href_set in mapping.items():
            handled_all_hrefs.setdefault(p_ref, set()).update(href_set)
    if handled_all_hrefs and unmapped_links:
        filtered_unmapped: list[dict] = []
        for item in unmapped_links:
            handled = handled_all_hrefs.get(item.get("paragraph"))
            if not handled:
                filtered_unmapped.append(item)
                continue
            remaining = [h for h in (item.get("hrefs") or ()) if h not in handled]
            if remaining:
                filtered_unmapped.append({**item, "hrefs": remaining})
        unmapped_links = filtered_unmapped

    nodes: list[dict] = []
    for index in range(len(paragraphs) + 1):
        for _order, attachment in sorted(
            attachments_at.get(index, ()), key=lambda item: item[0]
        ):
            nodes.append(attachment)
        if index < len(paragraphs):
            level = heading_levels.get(index)
            entry = {"kind": "text", "ref": index,
                     "role": "heading" if level else "body",
                     "document_start": index in document_starts}
            if level:
                entry["level"] = level
            elif index in document_types:
                entry["document_type"] = document_types[index]
            if index in hidden_paragraphs:
                entry["hidden"] = True
            if index in footnote_refs:
                entry["is_footnote"] = True
                if index in footnote_container_by_ref:
                    entry["footnote_container"] = footnote_container_by_ref[index]
            if index in noterefs_by_ref:
                entry["noterefs"] = noterefs_by_ref[index]
            if index in backlinks_by_ref:
                entry["backlinks"] = backlinks_by_ref[index]
            if index in source_inline_styles:
                entry["source_inline_styles"] = source_inline_styles[index]
            if index in inline_links_by_ref:
                entry["inline_links"] = inline_links_by_ref[index]
            if index in paragraph_links and index not in noterefs_by_ref and index not in backlinks_by_ref:
                path, href = paragraph_links[index]
                destination = _epub_link_destination(path, href, documents)
                if destination is not None:
                    entry["href_ref"] = destination
                elif _is_safe_external_href(href):
                    entry["external_href"] = href
                else:
                    parts = urlsplit(href)
                    unmapped_links.append({
                        "paragraph": index, "hrefs": [href],
                        "reason": "external" if parts.scheme or parts.netloc
                        else "missing_anchor",
                    })
            nodes.append(entry)
    stats["heading_count"] = len(heading_levels)
    stats["document_count"] = len(document_starts)
    stats["body_image_reference_count"] = sum(
        1 for node in nodes if node["kind"] == "image"
    )
    stats["skipped_image_count"] = skipped_count
    stats["unmapped_links"] = unmapped_links
    return paragraphs, nodes, media, warnings, cover


def _visual_pdf_source(state: dict, source: bytes):
    """Use the persisted semantic source, rather than re-reading a text layer.

    Whole scan pages are not illustrations. Only figures with real source
    geometry can be cropped; page-only figures are explicitly reported omitted.
    Paragraph references still bind against the original semantic paragraphs,
    so cleanup and CAT structure edits retain their existing export contract.
    """
    from .document_ir import normalized_bbox

    document = (state.get("extraction_report") or {}).get("document_ir") or {}
    blocks = document.get("blocks") or []
    by_id = {block["block_id"]: block for block in blocks}
    ids = document.get("translation_block_ids") or []
    if not ids or len(set(ids)) != len(ids) or any(bid not in by_id for bid in ids):
        raise EpubExportError("EPUB 缺少已识别正文的文档结构，无法导出扫描件。")
    paragraphs = [_text(by_id[bid]["text"]) for bid in ids]
    refs = {bid: index for index, bid in enumerate(ids)}
    pages = {page["page_id"]: page for page in document.get("pages") or []}
    visual_pages = {span["page_id"] for block in blocks
                    if (block.get("provenance") or {}).get("provider") == "vlm"
                    for span in (block.get("source_anchor") or {}).get("source_spans") or []}

    def block_position(block):
        spans = (block.get("source_anchor") or {}).get("source_spans") or []
        page_index = min((pages[s["page_id"]]["page_index"] for s in spans
                          if s.get("page_id") in pages), default=len(pages))
        boxes = [span["bbox"] for span in spans
                 if span.get("bbox") and span.get("page_id") in pages
                 and pages[span["page_id"]]["page_index"] == page_index]
        if boxes:
            first = min(boxes, key=lambda box: (box[1], box[0]))
            return page_index, float(first[1]), float(first[0])
        return page_index, 0.0, 0.0

    text_nodes, figure_nodes, media = [], [], {}
    warnings = ["扫描件 EPUB 使用已识别正文重建；不保留原页排版，也不把整张扫描页作为插图。"]
    with fitz.open(stream=source, filetype="pdf") as pdf:
        for block in blocks:
            bid = block["block_id"]
            if bid in refs:
                role = "heading" if block["type"] in {"title", "heading"} else "body"
                page_index, y0, _x0 = block_position(block)
                text_nodes.append((page_index, refs[bid], y0,
                                   float(block.get("reading_order") or 0),
                                   {"kind": "text", "ref": refs[bid], "role": role}))
            elif block["type"] == "figure":
                spans = (block.get("source_anchor") or {}).get("source_spans") or []
                if ((block.get("provenance") or {}).get("provider") == "native_pdf"
                        and any(s.get("page_id") in visual_pages for s in spans)):
                    # Mixed PDFs retain raw native layout evidence for scanned
                    # pages too. The full-page scan is not a semantic figure.
                    continue
                crops = []
                complete = bool(spans)
                for span in spans:
                    page = pages.get(span.get("page_id"))
                    box = normalized_bbox(span.get("bbox")) if span.get(
                        "grounding_quality") in {"exact", "strong", "approximate"} else None
                    if page and box and 0 <= page["page_index"] < len(pdf):
                        crop = (page["page_index"], tuple(box))
                        if crop not in crops:
                            crops.append(crop)
                    else:
                        complete = False
                if not complete:
                    numbers = sorted({pages[s["page_id"]]["page_index"] + 1 for s in spans
                                      if s.get("page_id") in pages})
                    location = "PDF 第 " + "、".join(map(str, numbers)) + " 页的" if numbers else ""
                    warnings.append(f"{location}插图缺少完整区域坐标，未纳入 EPUB。")
                    continue
                for page_index, box in crops:
                    page = pdf[page_index]
                    rotation = page.rotation
                    page.set_rotation(0)
                    try:
                        rect = fitz.Rect(box[0] * page.rect.width, box[1] * page.rect.height,
                                         box[2] * page.rect.width, box[3] * page.rect.height)
                        data = page.get_pixmap(matrix=fitz.Matrix(2, 2), clip=rect,
                                              alpha=False).tobytes("png")
                    finally:
                        page.set_rotation(rotation)
                    name = f"images/image-{len(media) + 1:04d}.png"
                    media[name] = (data, "image/png")
                    figure_nodes.append((page_index, float(box[1]), float(box[0]),
                                         float(block.get("reading_order") or 0),
                                         [{"kind": "image", "name": name}]))
    return paragraphs, _merge_pdf_nodes(text_nodes, figure_nodes), media, warnings, None


def _merge_pdf_nodes(text_nodes, image_nodes):
    """Keep translation-unit text order and place images where the page has them.

    ``paragraphs`` (and therefore every pair/translation) follow the paragraph
    record order.  The EPUB must render text in that same order or translated
    captions/paragraphs appear rearranged.  Images are inserted by vertical
    geometry; when a page has no bbox for its text (VLM-only pages), the block
    reading order is the only available position and is used instead.

    Text entries are ``(page, ref, y0, order, node)``; image entries are
    ``(page, y0, x0, order, node_or_nodes)``.
    """
    text_by_page, images_by_page = {}, {}
    for entry in text_nodes:
        text_by_page.setdefault(entry[0], []).append(entry)
    for page_number, y0, x0, order, node in image_nodes:
        collected = node if isinstance(node, list) else [node]
        images_by_page.setdefault(page_number, []).append((y0, x0, order, collected))
    result = []
    for page_number in sorted(set(text_by_page) | set(images_by_page)):
        texts = sorted(text_by_page.get(page_number, []), key=lambda item: item[1])
        use_geometry = all(item[2] > 0 for item in texts)
        pending = images_by_page.get(page_number, [])
        if use_geometry:
            pending = sorted(pending, key=lambda item: (item[0], item[1]))
        else:
            pending = sorted(pending, key=lambda item: (item[2], item[1]))
        for _page, _ref, y0, order, node in texts:
            position = y0 if use_geometry else order
            while pending and (pending[0][0] if use_geometry else pending[0][2]) < position:
                result.extend(pending.pop(0)[3])
            result.append(node)
        for item in pending:
            result.extend(item[3])
    return result


def _pdf_source(source: bytes):
    blocks = pdf_ingestion.classify_blocks(pdf_ingestion.extract_layout_blocks(source))
    records = [record for record in pdf_ingestion.reconstruct_paragraph_records(blocks)
               if record.get("text") and not pdf_ingestion.ORNAMENT_RE.fullmatch(record["text"])]
    paragraphs = [_text(record["text"]) for record in records]
    by_id = {block["block_id"]: block for block in blocks}
    text_nodes, image_nodes, media, warnings = [], [], {}, []
    cover = None
    for ref, record in enumerate(records):
        first = by_id[record["block_ids"][0]]
        text_nodes.append((first["page_number"], ref, float(first["y0"]), ref,
                           {"kind": "text", "ref": ref, "role": record["role"]}))
    with fitz.open(stream=source, filetype="pdf") as document:
        vector_pages = []
        for page_number, page in enumerate(document, 1):
            if page.get_drawings():
                vector_pages.append(page_number)
            page_blocks = [block for block in blocks if block["page_number"] == page_number]
            images = [block for block in page_blocks if block["role"] == "image"]
            if images and not records:
                raise ImageOnlySourceError("EPUB 原文件只有图像、没有可关联的文本；扫描页不属于普通文本 PDF 导出范围。")
            # A leading image-only page is the original book cover. Render
            # the whole page, including margins and vector decorations, once.
            if page_number == 1 and images and not any(1 in record["page_numbers"] for record in records):
                cover = "images/cover.png"
                media[cover] = (page.get_pixmap(matrix=fitz.Matrix(2, 2), alpha=False).tobytes("png"), "image/png")
                if page_number in vector_pages:
                    vector_pages.remove(page_number)
                continue
            if images and not any(page_number in record["page_numbers"] for record in records):
                warnings.append(f"PDF 第 {page_number} 页没有文本层，该页图片按原样保留，图片内文字未翻译。")
            for block in images:
                name = f"images/image-{len(media) + 1:04d}.png"
                rectangle = fitz.Rect(block["x0"], block["y0"], block["x1"], block["y1"])
                # A zero-width or zero-height image box (a hairline or a broken
                # extraction) cannot be rendered: MuPDF fails with "Invalid
                # bandwriter header" and that one box used to block the whole
                # delivery. Skip it and say so instead.
                if rectangle.is_empty or rectangle.width < 1 or rectangle.height < 1:
                    warnings.append(f"PDF 第 {page_number} 页有一处图片区域尺寸为零，已跳过。")
                    continue
                # Rendering the image's rectangle preserves PDF masks, rotation
                # and clipping instead of exporting an untransformed image blob.
                try:
                    data = page.get_pixmap(matrix=fitz.Matrix(2, 2), clip=rectangle,
                                           alpha=False).tobytes("png")
                except Exception as exc:  # noqa: BLE001 - one bad picture must not block delivery
                    warnings.append(f"PDF 第 {page_number} 页有一张图片无法提取（{exc}），已跳过。")
                    continue
                media[name] = (data, "image/png")
                image_nodes.append((page_number, float(block["y0"]), float(block["x0"]),
                                    float(block.get("reading_order") or 0),
                                    {"kind": "image", "name": name, "page": page_number}))
        if vector_pages:
            warnings.append("PDF 矢量绘图未自动提取（页码：" + "、".join(map(str, vector_pages)) + "），请核对原文。")
    return paragraphs, _merge_pdf_nodes(text_nodes, image_nodes), media, warnings, cover


_GENERIC_FRONTMATTER_TITLES = frozenset({
    "copyright", "copyright page", "dedication", "title page", "half title",
    "half-title", "colophon", "contents", "table of contents", "cover",
    "acknowledgments", "acknowledgements", "epigraph", "frontmatter", "landmarks",
    "版权", "版权页", "版權", "版權頁", "献词", "獻詞", "题献", "扉页", "扉頁",
    "半书名页", "目录", "目錄", "封面", "版本记录", "题词", "致谢",
})
_GENERIC_FRONTMATTER_TYPES = frozenset({
    "titlepage", "halftitlepage", "copyright-page", "colophon",
    "dedication", "epigraph", "toc", "landmarks",
})


def _toc_title_key(value: str) -> str:
    cleaned = re.sub(r"(?:\s+[.·…]*\s*|[.·…]{2,})\d+\s*$", "", str(value or ""))
    return _normal(cleaned).casefold()


def _toc_title_loose_key(value: str) -> str:
    cleaned = re.sub(r"(?:\s+[.·…]*\s*|[.·…]{2,})\d+\s*$", "", str(value or ""))
    return re.sub(r"[\W_]+", " ", cleaned).strip().casefold()


def _is_human_curated_pair(pair: dict) -> bool:
    """Whether a segment was explicitly edited, confirmed, or locked by a human."""
    if not isinstance(pair, dict):
        return False
    if (
        pair.get("human_edited")
        or pair.get("human_accepted")
        or pair.get("accepted_by_human")
        or pair.get("locked")
    ):
        return True
    provenance = str(pair.get("target_provenance") or "").strip().lower()
    if provenance in {"human_edit", "human_edited", "human_accepted", "human_locked", "human"}:
        return True
    status = str(pair.get("review_status") or "").strip().lower()
    return status in {"human_accepted", "approved", "reviewed_human"}


def _resolve_toc_label_overrides(
    paragraphs: list[str],
    nodes: list[dict],
    groups: list[dict],
    group_links: dict[int, int],
    hidden_refs: set[int],
    *,
    chinese_target: bool,
) -> dict[int, str]:
    """Unify EPUB body TOC entry text with its unique target chapter heading (#862)."""
    node_by_ref = {node["ref"]: node for node in nodes if node["kind"] == "text"}
    visible_headings = [
        node for node in nodes
        if node["kind"] == "text" and node.get("role") == "heading" and not node.get("hidden")
    ]
    exact_heading_counts = collections.Counter(
        _toc_title_key(paragraphs[node["ref"]]) for node in visible_headings
    )
    loose_heading_counts = collections.Counter(
        _toc_title_loose_key(paragraphs[node["ref"]]) for node in visible_headings
    )
    incoming_counts = collections.Counter(group_links.values())
    overrides: dict[int, str] = {}
    for index, dest_group in group_links.items():
        if dest_group == index or incoming_counts[dest_group] != 1:
            continue
        if any(_is_human_curated_pair(pair) for pair in groups[index].get("pairs") or ()):
            continue
        src_visible = [ref for ref in groups[index]["refs"] if ref not in hidden_refs]
        dst_visible = [ref for ref in groups[dest_group]["refs"] if ref not in hidden_refs]
        if len(src_visible) != 1 or len(dst_visible) != 1:
            continue
        src_ref, dst_ref = src_visible[0], dst_visible[0]
        src_node = node_by_ref.get(src_ref) or {}
        dst_node = node_by_ref.get(dst_ref) or {}
        if src_node.get("role") == "heading" or dst_node.get("role") != "heading":
            continue
        if src_node.get("is_footnote") or src_node.get("noterefs") or src_node.get("backlinks"):
            continue
        dst_doc_type = str(dst_node.get("document_type") or "").strip().lower()
        if dst_doc_type in _GENERIC_FRONTMATTER_TYPES:
            continue
        src_title = paragraphs[src_ref]
        dst_title = paragraphs[dst_ref]
        src_key = _toc_title_key(src_title)
        dst_key = _toc_title_key(dst_title)
        if not src_key or not dst_key:
            continue
        if src_key in _GENERIC_FRONTMATTER_TITLES or dst_key in _GENERIC_FRONTMATTER_TITLES:
            continue
        has_explicit_href = "href_ref" in src_node
        if src_key == dst_key:
            if exact_heading_counts[dst_key] != 1:
                continue
        else:
            if not has_explicit_href:
                continue
            src_loose = _toc_title_loose_key(src_title)
            dst_loose = _toc_title_loose_key(dst_title)
            if not src_loose or src_loose != dst_loose or loose_heading_counts[dst_loose] != 1:
                continue
        dst_target, dst_faithful = _visible_group_target(groups[dest_group], hidden_refs)
        src_target, src_faithful = _visible_group_target(groups[index], hidden_refs)
        if not dst_faithful or not dst_target or not src_faithful:
            continue
        canonical = _normalize_title_dashes(dst_target, chinese=chinese_target)
        if canonical and canonical != src_target:
            overrides[index] = canonical
    return overrides


def _toc_links(paragraphs: list[str], nodes: list[dict]) -> dict[int, int]:
    """Link source contents entries only to an unambiguous later heading."""
    def key(value):
        value = re.sub(r"(?:\s+[.·…]*\s*|[.·…]{2,})\d+\s*$", "", value)
        return _normal(value).casefold()

    text_nodes = [node for node in nodes if node["kind"] == "text"]
    links = {}
    for start, node in enumerate(text_nodes):
        if key(paragraphs[node["ref"]]) not in {"contents", "table of contents", "目录", "目錄"}:
            continue
        end = next((i for i in range(start + 1, len(text_nodes))
                    if text_nodes[i]["role"] == "heading"), len(text_nodes))
        headings = {}
        for offset in range(end, len(text_nodes)):
            candidate = text_nodes[offset]
            if candidate["role"] != "heading":
                continue
            headings.setdefault(key(paragraphs[candidate["ref"]]), []).append(candidate["ref"])
            # PDF extraction can split one wrapped title into adjacent heading
            # paragraphs. Match their complete text to the contents entry.
            parts = [paragraphs[candidate["ref"]]]
            for following in text_nodes[offset + 1:]:
                if following["role"] != "heading":
                    break
                parts.append(paragraphs[following["ref"]])
                headings.setdefault(key(" ".join(parts)), []).append(candidate["ref"])
        for entry in text_nodes[start + 1:end]:
            matches = headings.get(key(paragraphs[entry["ref"]]), [])
            if len(matches) == 1:
                links[entry["ref"]] = matches[0]
    return links


#: Han, kana and full-width punctuation: text that is written without spaces
#: between words.  **Hangul is deliberately absent**: Korean separates words
#: with spaces, so a re-exported Korean task must keep them ("이것은" +
#: "책입니다." stays two words, not "이것은책입니다.").  Korean only joins
#: through the punctuation rule below (#629 / CX-44).
_CJK_SIDE_RE = re.compile(
    r"[\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff"
    r"\u3000-\u303f\uff01-\uff60\u2014\u2026]")
#: Curly quotes are shared by Chinese and English typography, so they decide
#: nothing on their own: the character inside them does.
_SHARED_QUOTES = "\u201c\u201d\u2018\u2019"


def _cjk_side(char: str) -> bool:
    return bool(char) and bool(_CJK_SIDE_RE.match(char))


#: Closing punctuation never takes a blank in front of it, in either width.
#: A hard-wrapped source can end a paragraph with an orphan ``"."`` fragment,
#: and joining it as ``" ."`` is a visible export defect (#630).
_CLOSING_PUNCT = ".,;:!?…。，、；：！？）〕］｝〉》」』】”’»)]}"
#: A fragment made only of closing punctuation.
_ORPHAN_PUNCT_RE = re.compile(r"^[" + re.escape(_CLOSING_PUNCT) + r"]+$")
#: Marks that already end a sentence: a lone "." after one of these is noise.
_SENTENCE_END = "。．.!?！？…"


def _joins_without_space(left: str, right: str) -> bool:
    """Whether two adjacent segments of one paragraph meet without a blank.

    Chinese/Japanese segments are concatenated directly; a sentence boundary
    such as ``发颤。`` + ``“我太害怕了。”`` must not gain a half-width space.
    English segments (``scared.”`` + ``“Hi``) keep the space.  Closing
    punctuation on the right never takes a blank: ``（完）`` + ``.`` is
    ``（完）.``, not ``（完） .`` (#630).
    """
    # A dot that opens a token (``.NET``, ``.env``) is not closing punctuation.
    if right[0] in _CLOSING_PUNCT and not re.match(r"\.[A-Za-z0-9]", right):
        return True
    edge_left, edge_right = left[-1], right[0]
    if not (_cjk_side(edge_left) or edge_left in _SHARED_QUOTES):
        return False
    if not (_cjk_side(edge_right) or edge_right in _SHARED_QUOTES):
        return False
    core_left = next((c for c in reversed(left) if c not in _SHARED_QUOTES), "")
    core_right = next((c for c in right if c not in _SHARED_QUOTES), "")
    return _cjk_side(core_left) or _cjk_side(core_right)


def _join_targets(values: list[str]) -> str:
    result = ""
    for value in values:
        value = _text(value).strip()
        if not value:
            continue
        if _ORPHAN_PUNCT_RE.match(value):
            # A lone ".", "……" or "。" fragment: attach it without a blank so it
            # never becomes " .".  Only the one case the report proved is a
            # duplicate is dropped: a lone ASCII "." after a sentence-final mark.
            # Everything else stays — "……" and "。" are content of their own, and
            # "等等…" + "…" must become "等等……", not lose an ellipsis; a closing
            # quote in '……”' must not vanish either (#630 / CX-44).
            if result and value == "." and result[-1] in _SENTENCE_END:
                continue
            result += value
            continue
        if result and not _joins_without_space(result, value):
            result += " "
        result += value
    return result


def _visible_group_target(group: dict, hidden_refs: set) -> tuple[str, bool]:
    """The translation of a group that has visible source refs, or a refusal.

    A merge can join a hidden directory item and its visible neighbour into one
    pair, with both refs and one translation.  There is no reliable way to tell
    which part of that translation belongs to which ref: line counts agree by
    coincidence in both directions (a two-line hidden item next to an untranslated
    neighbour looked identical to a one-line-per-ref merge, CX-47/CX-48).  So this
    no longer splits anything.  A group that mixes hidden and visible refs gives
    back ``("", False)``; the caller emits an export note, counts it, and never
    links to it.  Hidden text is therefore never re-shown, and a visible
    translation that cannot be attributed is reported rather than silently
    dropped or guessed at.

    Per-ref recovery is deferred until the merge records attribution itself (see
    the PR description); all-visible groups render exactly as before.
    """
    refs = list(group["refs"])
    if any(ref in hidden_refs for ref in refs):
        return "", False
    return _join_targets(group["targets"]), True


def _join_group_emphasis(group: dict, target_text: str) -> tuple[list[dict], list[str]]:
    """Project per-pair validated emphasis spans and whole-paragraph styles onto joined target text."""
    from .epub_emphasis import EMPHASIS_TAGS, _drop_crossing_spans, valid_pair_spans

    pairs = group.get("pairs") or []
    result = ""
    projected: list[dict] = []
    fallback_reasons: list[str] = []
    pair_whole_tags: list[tuple[int, int, list[str]]] = []
    non_empty_pair_count = 0
    for pair in pairs:
        raw_target = str(pair.get("target") or "")
        spans, fb_reason = valid_pair_spans(pair, raw_target)
        if fb_reason:
            fallback_reasons.append(fb_reason)
        whole_tags = [
            str(t) for t in (pair.get("whole_paragraph_styles") or ())
            if str(t) in EMPHASIS_TAGS
        ]
        cleaned = _text(raw_target)
        value = cleaned.strip()
        if not value:
            continue
        non_empty_pair_count += 1
        leading = len(cleaned) - len(cleaned.lstrip())
        if _ORPHAN_PUNCT_RE.match(value):
            if result and value == "." and result[-1] in _SENTENCE_END:
                continue
            base = len(result)
            result += value
        else:
            if result and not _joins_without_space(result, value):
                result += " "
            base = len(result)
            result += value
        if whole_tags:
            pair_whole_tags.append((base, base + len(value), whole_tags))
        for sp in spans:
            s = base + max(0, sp["start"] - leading)
            e = base + min(len(value), sp["end"] - leading)
            if 0 <= s < e <= len(target_text):
                projected.append({"tag": sp["tag"], "start": s, "end": e})
    if result != target_text:
        return [], fallback_reasons or ["group_join_mismatch"]
    whole_spans: list[dict] = []
    if pair_whole_tags:
        if (len(pair_whole_tags) == non_empty_pair_count
                and len({tuple(tags) for _b, _e, tags in pair_whole_tags}) == 1
                and target_text):
            for tag in pair_whole_tags[0][2]:
                whole_spans.append({"tag": tag, "start": 0, "end": len(target_text)})
        else:
            for base, end_pos, tags in pair_whole_tags:
                if 0 <= base < end_pos <= len(target_text):
                    for tag in tags:
                        whole_spans.append({"tag": tag, "start": base, "end": end_pos})
    return _drop_crossing_spans(whole_spans + projected), fallback_reasons


def _markup(value: Any) -> str:
    return escape(_text(value)).replace("\n", "<br/>")


_language = language_tag

#: Front-matter documents that carry no heading: name them by ``epub:type``
#: instead of degrading to "正文 N" (#799).
_FRONT_MATTER_LABELS = {
    "titlepage": "扉页",
    "halftitlepage": "半书名页",
    "copyright-page": "版权页",
    "colophon": "版本记录",
    "dedication": "献词",
    "epigraph": "题词",
    "foreword": "前言",
    "preface": "序言",
    "acknowledgments": "致谢",
    "other-credits": "作品表",
    "contributors": "作者与贡献者",
    "toc": "目录",
    "landmarks": "书签",
    "frontmatter": "正文前",
    "bodymatter": "正文",
    "part": "部",
}

#: A decorative dash run at the **end** of a title (#799, CX-126).
#:
#: Two shapes only: dash characters that carry their own dash semantics (em /
#: en / horizontal bar, possibly repeated: ``—``, ``——``, ``—— ——``), and any
#: dash-like character when a space separates it from the words (``Chapter -``).
#: The katakana long vowel ``ー`` is **never** decorative — it is a letter that
#: ends ordinary Japanese words ("東京タワー", "ラーメン"), and treating it as a
#: dash truncated real titles.  Neither are the wave dash ``〜`` or ``～``.
_EM_DASH_CHARS = "—–―‒"
_SPACED_DASH_CHARS = _EM_DASH_CHARS + "─-−－"
_TRAILING_DASH_RE = re.compile(
    "(?:"
    rf"[ \t\u00a0]+[{re.escape(_SPACED_DASH_CHARS)}]+"
    "|"
    rf"[{re.escape(_EM_DASH_CHARS)}]+"
    ")+[ \t\u00a0]*$")


def _epub_document_type(content: str) -> str:
    """The ``epub:type`` declared in one spine document (``""`` if none).

    ``<body epub:type="copyright-page">`` and the leading ``<section
    epub:type="titlepage">`` both count.  The value is read through its
    *namespace*, so an ``e:type`` prefix bound to the same EPUB URI works too
    (CX-126).  A multi-value declaration (``frontmatter copyright-page``) keeps
    the most specific token: generic ``frontmatter``/``bodymatter``/
    ``backmatter`` only stand in when nothing more precise is declared.
    """
    if "type" not in content:
        return ""
    try:
        root = SafeElementTree.fromstring(content)
    except SafeElementTree.ParseError:
        return ""
    generic = {"frontmatter", "bodymatter", "backmatter"}
    for node in root.iter():
        value = (node.get("{http://www.idpf.org/2007/ops}type") or "").strip()
        if not value:
            continue
        tokens = value.split()
        specific = [token for token in tokens if token not in generic]
        return (specific or tokens)[0]
    return ""


def _normalize_title_dashes(title: str, *, chinese: bool) -> str:
    """Collapse a decorative dash run at the end of a chapter title (#799).

    Only the *end* of a heading is touched: a dash inside the title, and every
    dash in the body text, stays exactly as it was.  A Chinese target gets one
    "——"; other targets keep no trailing dash at all.
    """
    text = str(title or "")
    stripped = text.rstrip()
    match = _TRAILING_DASH_RE.search(stripped)
    if match is None:
        return text
    head = stripped[:match.start()].rstrip()
    if not head:
        return text
    return head + ("——" if chinese else "")


def _front_matter_label(document_type: str, index: int) -> str:
    """Name for a chapter whose first node is not a heading."""
    label = _FRONT_MATTER_LABELS.get(str(document_type or "").strip().lower(), "")
    return label or f"正文 {index}"


def _chapter_label(document_type: str, index: int, target_lang: Any) -> str:
    if language_key(target_lang) == "zh":
        return _front_matter_label(document_type, index)
    kind = str(document_type or "").strip().lower()
    if kind in _FRONT_MATTER_LABELS and kind != "bodymatter":
        return kind.replace("-", " ").title()
    return f'{_labels(target_lang)["body"]} {index}'


def source_epub_title(source: bytes) -> str:
    """The source book's OPF ``dc:title`` (``""`` when the package has none).

    Read through the same opener the importer uses, so an encrypted or broken
    package behaves exactly like it does during import.
    """
    from .text_import import open_epub

    try:
        with open_epub(source) as (_book, _path, package, _manifest, _spine, _enc):
            node = package.find("./{*}metadata/{*}title")
            return str(node.text or "").strip() if node is not None else ""
    except Exception:
        return ""

def _xhtml(title: str, body: str, language: str, direction: str | None = None) -> bytes:
    return (f'<?xml version="1.0" encoding="utf-8"?>\n'
            f'<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" '
            f'xml:lang="{language}" lang="{language}" '
            f'dir="{direction or text_direction(re.sub(r"<[^>]+>", " ", body), language)}"><head><title>{_markup(title)}</title>'
            f'<link rel="stylesheet" type="text/css" href="style.css"/></head><body>{body}</body></html>').encode("utf-8")


def _text_source_for_task(state: dict, filename: str, source: bytes):
    """Read a TXT / Markdown source the way this task was imported.

    Markdown tasks created up to 0.9.0.1 may lack some footnotes (see
    :mod:`folith.markdown_source`).  Their paragraphs only line up with the old
    reading, and they must stay exportable.
    """
    from .text_import import extract_text_source

    preserve_txt_indent = bool(
        (state.get("extraction_report") or {}).get("txt_preserve_indent")
    )
    current = extract_text_source(
        filename, source, preserve_txt_indent=preserve_txt_indent,
    )
    if not filename.lower().endswith((".md", ".markdown")):
        return current
    before = extract_text_source(filename, source, keep_footnotes=False)
    # A task without recorded source paragraphs predates this fix as well.
    recorded = state.get("source_paras") or before[0]
    if [_normal(p) for p in recorded] == [_normal(_text(p)) for p in before[0]]:
        return before
    return current


def _translation_groups(state: dict, paragraphs: list[str]):
    """Resolve translated paragraphs once for both reflow delivery formats."""
    working = deepcopy(state)
    raw = working.get("source_paras")
    if raw is None or not raw:
        # An untouched legacy task can be matched to the source; no guesses
        # based on mutable paragraph indexes or fuzzy string search.
        working["source_paras"] = list(paragraphs)
        raw = paragraphs
    if [_normal(p) for p in raw] != [_normal(p) for p in paragraphs]:
        raise EpubExportError("EPUB 原文段落与任务来源不一致，无法可靠定位图片；请重新导入源文件建立图文关联。")
    bind_source_references(working)
    pairs = working.get("pairs") or []
    if not pairs or any(SOURCE_REFS not in pair for pair in pairs):
        raise EpubExportError("EPUB 缺少图文来源关联；此任务的段落结构已变更或来源映射不完整，请重新导入建立关联。")
    groups = []
    for pair_index, pair in enumerate(pairs):
        refs = tuple(pair[SOURCE_REFS])
        if not refs or any(type(ref) is not int or not 0 <= ref < len(paragraphs) for ref in refs):
            raise EpubExportError("EPUB 段落来源关联无效，请重新导入源文件。")
        if groups and groups[-1]["refs"] == refs:
            groups[-1]["targets"].append(pair.get("target") or "")
            groups[-1]["sources"].append(pair.get("source") or "")
            groups[-1]["pairs"].append(pair)
            groups[-1]["pair_indices"].append(pair_index)
            groups[-1]["untranslated"].append(bool(pair.get("untranslated")))
        else:
            groups.append({"refs": refs, "targets": [pair.get("target") or ""],
                           "sources": [pair.get("source") or ""],
                           "source": pair.get("source") or "",
                           "pairs": [pair],
                           "pair_indices": [pair_index],
                           "untranslated": [bool(pair.get("untranslated"))]})
    groups_by_ref = {}
    for index, group in enumerate(groups):
        for ref in group["refs"]:
            groups_by_ref.setdefault(ref, []).append(index)
    return groups, groups_by_ref


_BASE_EPUB_CSS = (
    'body { margin: 0 5%; line-height: 1.6; } '
    'p { margin: 0.7em 0; } '
    'h1,h2 { line-height: 1.3; } '
    'pre.verbatim { white-space: pre-wrap; font-family: monospace; '
    'font-size: 0.9em; line-height: 1.4; margin: 0.8em 0; } '
    'pre.verbatim code { font-family: inherit; } '
    'figure { margin: 1em 0; text-align: center; break-inside: avoid; } '
    'img { max-width: 100%; height: auto; } '
    '.caption { text-align: center; font-size: 0.9em; } '
    '.cover { text-align: center; margin: 0; padding: 0; } '
    '.cover img { max-height: 95vh; object-fit: contain; } '
    'aside.footnote { font-size: 0.92em; margin: 0.7em 0; padding-inline-start: 0.8em; '
    'border-inline-start: 2px solid #ccc; } '
    '.noteref, .footnote-backlink, .inline-link-appended { text-decoration: none; }'
)

_BILINGUAL_EPUB_CSS = (
    ' .bilingual-source { font-size: 0.92em; line-height: 1.55; opacity: 0.78; '
    'color: #555b66; margin: 0.9em 0 0.25em 0; padding-inline-start: 0.65em; '
    'border-inline-start: 2px solid currentColor; }'
    ' .bilingual-target { margin: 0.2em 0 1.05em 0; }'
    ' .bilingual-heading-source { font-size: 0.92em; line-height: 1.4; opacity: 0.78; '
    'color: #555b66; margin: 0.15em 0 0.9em 0; padding-inline-start: 0.65em; '
    'border-inline-start: 2px solid currentColor; }'
    ' @media (prefers-color-scheme: dark) {'
    ' .bilingual-source, .bilingual-heading-source { color: #b4bcc8; opacity: 0.82; }'
    ' }'
)


def _visible_group_source(group: dict, hidden_refs: set) -> str:
    """The joined source text of an all-visible group (empty if any ref is hidden)."""
    if any(ref in hidden_refs for ref in group["refs"]):
        return ""
    return _join_targets(group.get("sources") or [group.get("source") or ""])


def _render_group_source_markup(
    source_text: str,
    visible_refs: list[int],
    paragraphs: list[str],
    node_by_ref: dict[int, dict],
) -> str:
    """Render bilingual source text preserving source-book inline emphasis when aligned."""
    from .epub_emphasis import _drop_crossing_spans, render_inline_markup

    if not source_text or not visible_refs:
        return _markup(source_text)
    projected: list[dict] = []
    cursor = 0
    for ref in visible_refs:
        if not (0 <= ref < len(paragraphs)):
            continue
        ref_text = paragraphs[ref]
        ref_spans = node_by_ref.get(ref, {}).get("source_inline_styles") or []
        pos = source_text.find(ref_text, cursor)
        if pos >= 0:
            for sp in ref_spans:
                ns = pos + int(sp["start"])
                ne = pos + int(sp["end"])
                if 0 <= ns < ne <= len(source_text):
                    projected.append({"tag": sp["tag"], "start": ns, "end": ne})
            cursor = pos + len(ref_text)
    safe = _drop_crossing_spans(projected)
    if not safe:
        return _markup(source_text)
    return render_inline_markup(
        source_text,
        emphasis_spans=safe,
        noterefs=(),
        backlinks=(),
        markup_fn=_markup,
    )


def _bilingual_book_title(title: str, language: str, direction: str,
                          target_lang: Any = "") -> str:
    """Append a clear bilingual marker to the package title without doubling it."""
    if str(language).lower().startswith("zh"):
        suffix = "（双语对照）"
    elif direction == "rtl":
        suffix = " (ثنائي اللغة)"
    else:
        suffix = _labels(target_lang)["bilingual"]
    return title if title.endswith(suffix) else f"{title}{suffix}"


def load_epub_source_for_state(state: dict, source: bytes, *, stats: dict | None = None):
    """Parse an EPUB source with legacy ``<pre>`` quote and ``linear="no"`` note compatibility."""
    from . import verbatim_blocks as _verbatim

    legacy_quotes = _verbatim.uses_legacy_verbatim_quotes(state)
    include_nonlinear = bool((state.get("extraction_report") or {}).get("include_nonlinear_notes"))
    result = _epub_source(
        source, stats=stats,
        translate_pre_quotes=not legacy_quotes,
        include_nonlinear_notes=include_nonlinear,
    )
    raw_state_paras = state.get("source_paras") or []
    if (not legacy_quotes and raw_state_paras
            and not (state.get("extraction_report") or {}).get("pre_quote_paragraphs")
            and [_normal(p) for p in raw_state_paras] != [_normal(p) for p in result[0]]):
        alt_stats: dict = {}
        alt = _epub_source(
            source, stats=alt_stats,
            translate_pre_quotes=False,
            include_nonlinear_notes=include_nonlinear,
        )
        if [_normal(p) for p in raw_state_paras] == [_normal(p) for p in alt[0]]:
            if stats is not None:
                stats.clear()
                stats.update(alt_stats)
            return alt
    return result


def _build_epub(
    state: dict,
    source: bytes,
    *,
    job_id: str = "",
    bilingual: bool = False,
) -> tuple[bytes, dict]:
    """Create a self-contained EPUB 3 (plain or alternating bilingual) and scope report."""
    if not source:
        raise EpubExportError("EPUB 需要原始文件才能保留图片，请重新上传源文件。")
    validation = translation_target.validate_translation_pairs(state.get("pairs") or [], allow_empty=True)
    if validation["blocking"]:
        raise EpubExportError("EPUB 译文未通过正文格式检查。")
    filename = state.get("filename") or ""
    stats: dict = {}
    try:
        if filename.lower().endswith(".docx"):
            paragraphs, nodes, media, warnings, cover = _docx_source(
                source,
                preserve_line_breaks=bool(
                    (state.get("extraction_report") or {}).get("docx_preserve_line_breaks")
                ),
            )
        elif filename.lower().endswith(".pdf"):
            if (state.get("extraction_report") or {}).get("semantic_source") in {"vlm", "mixed"}:
                paragraphs, nodes, media, warnings, cover = _visual_pdf_source(state, source)
            else:
                paragraphs, nodes, media, warnings, cover = _pdf_source(source)
        elif filename.lower().endswith(".epub"):
            paragraphs, nodes, media, warnings, cover = load_epub_source_for_state(
                state, source, stats=stats)
        elif filename.lower().endswith((".txt", ".md", ".markdown")):
            from . import verbatim_blocks as _verbatim
            paragraphs, omitted, facts = _text_source_for_task(state, filename, source)
            paragraphs = [_text(text) for text in paragraphs]
            nodes = _verbatim.text_nodes(len(paragraphs), facts)
            media, cover = {}, None
            warnings = ["TXT / Markdown 来源导出为重建的纯文字 EPUB；"
                        "不保留源书排版，Markdown 图片与音视频未纳入译文。"]
            warnings.extend(f'{item["label"]}（{item["count"]}）未纳入译文。' for item in omitted)
        else:
            raise EpubExportError("EPUB 导出不支持此来源格式。")
    except EpubExportError:
        raise
    except Exception as exc:
        raise EpubExportError(f"EPUB 无法读取源文件：{exc}") from exc
    groups, groups_by_ref = _translation_groups(state, paragraphs)
    pairs = state.get("pairs") or []
    # Book title (#799): a title the user/pipeline translated wins, then the
    # source book's own OPF `dc:title`; the *file name* is only the last resort,
    # because a downloaded EPUB is usually called something like
    # "Some Book (z-lib.org).epub".
    stem = Path(filename).stem.strip()
    explicit_title = str(state.get("book_title") or "").strip()
    if explicit_title and explicit_title != stem:
        title = explicit_title
    elif filename.lower().endswith(".epub"):
        title = source_epub_title(source) or explicit_title or stem or _labels(state.get("target_lang"))["translation"]
    else:
        title = explicit_title or stem or _labels(state.get("target_lang"))["translation"]
    source_lang_raw = state.get("source_lang")
    source_language = _language(str(source_lang_raw or ""))
    target_lang_raw = state.get("target_lang")
    language = _language(str(target_lang_raw or "简体中文"))
    direction = text_direction(" ".join(str(pair.get("target") or "") for pair in pairs),
                               target_lang_raw)
    source_links = _toc_links(paragraphs, nodes)
    source_links.update((node["ref"], node["href_ref"]) for node in nodes if "href_ref" in node)
    hidden_refs = {node["ref"] for node in nodes if node.get("hidden")}
    # Which groups will actually emit a unit: everything except all-hidden
    # groups and mixed groups whose translation cannot be attributed per ref.
    # Links are only ever pointed at one of these, so a link target always has a
    # real element to land on (no KeyError, no jump to a paragraph that was
    # dropped) — CX-47.
    emitting = {}
    for index, group in enumerate(groups):
        if hidden_refs.issuperset(group["refs"]):
            continue
        target, faithful = _visible_group_target(group, hidden_refs)
        if faithful and target:
            emitting[index] = True
    group_links = {}
    unmapped_target_links: list[dict] = []
    for index, group in enumerate(groups):
        visible = [ref for ref in group["refs"] if ref not in hidden_refs]
        if len(visible) != 1 or index not in emitting:
            continue
        ref = visible[0]
        destination_ref = source_links.get(ref)
        if destination_ref is None:
            continue
        if destination_ref in hidden_refs:
            unmapped_target_links.append({
                "paragraph": ref, "href_ref": destination_ref,
                "reason": "target_hidden",
            })
            continue
        destinations = [candidate for candidate in groups_by_ref.get(destination_ref, [])
                        if candidate in emitting]
        if destinations:
            group_links[index] = destinations[0]
        else:
            unmapped_target_links.append({
                "paragraph": ref, "href_ref": destination_ref,
                "reason": "target_not_exported",
            })
    from .epub_emphasis import render_inline_markup, valid_pair_noterefs

    node_by_ref = {node["ref"]: node for node in nodes if node["kind"] == "text"}
    group_external_links: dict[int, str] = {}
    group_inline_links: dict[int, list[dict]] = {}
    footnote_groups: set[int] = set()
    footnote_container_by_group: dict[int, tuple] = {}
    group_noterefs: dict[int, list[dict]] = {}
    group_backlinks: dict[int, list[dict]] = {}
    emitted_noteref_anchors: dict[str, str] = {}
    for index, group in enumerate(groups):
        if index not in emitting:
            continue
        visible = [ref for ref in group["refs"] if ref not in hidden_refs]
        ext_hrefs = {
            node_by_ref.get(ref, {}).get("external_href")
            for ref in visible
            if node_by_ref.get(ref, {}).get("external_href")
        }
        if len(ext_hrefs) == 1 and len(visible) == sum(
            1 for ref in visible if node_by_ref.get(ref, {}).get("external_href")
        ):
            group_external_links[index] = next(iter(ext_hrefs))
        if any(node_by_ref.get(ref, {}).get("is_footnote") for ref in visible):
            footnote_groups.add(index)
            containers = {
                node_by_ref.get(ref, {}).get("footnote_container")
                for ref in visible
                if node_by_ref.get(ref, {}).get("footnote_container") is not None
            }
            if len(containers) == 1:
                footnote_container_by_group[index] = next(iter(containers))
        for ref in visible:
            node = node_by_ref.get(ref) or {}
            for il in node.get("inline_links") or ():
                if il["kind"] == "external":
                    group_inline_links.setdefault(index, []).append({
                        "href": il["href"],
                        "text": il.get("text") or "",
                        "title": il.get("title") or "",
                        "kind": "external",
                    })
                else:
                    dest_ref = il["target_ref"]
                    if dest_ref in hidden_refs:
                        unmapped_target_links.append({
                            "paragraph": ref, "href_ref": dest_ref,
                            "reason": "target_hidden",
                        })
                        continue
                    dests = [c for c in groups_by_ref.get(dest_ref, []) if c in emitting]
                    if dests:
                        group_inline_links.setdefault(index, []).append({
                            "href": f"epub-unit:{dests[0]}",
                            "text": il.get("text") or "",
                            "title": il.get("title") or "",
                            "kind": "internal",
                        })
                    else:
                        unmapped_target_links.append({
                            "paragraph": ref, "href_ref": dest_ref,
                            "reason": "inline_link_target_not_exported",
                        })
        group_pair_noteref_offsets: list[dict] = []
        grp_pairs = group.get("pairs") or []
        grp_result = ""
        for p_item in grp_pairs:
            raw_t = str(p_item.get("target") or "")
            cleaned_t = _text(raw_t)
            val_t = cleaned_t.strip()
            if not val_t:
                continue
            lead_t = len(cleaned_t) - len(cleaned_t.lstrip())
            if _ORPHAN_PUNCT_RE.match(val_t):
                if grp_result and val_t == "." and grp_result[-1] in _SENTENCE_END:
                    continue
                base_t = len(grp_result)
                grp_result += val_t
            else:
                if grp_result and not _joins_without_space(grp_result, val_t):
                    grp_result += " "
                base_t = len(grp_result)
                grp_result += val_t
            for fn_it in valid_pair_noterefs(p_item, raw_t):
                adj = base_t + max(0, min(len(val_t), int(fn_it["offset"]) - lead_t))
                group_pair_noteref_offsets.append({**fn_it, "offset": adj})
        fn_offset_by_key = {
            str(it.get("ref_key") or ""): int(it["offset"])
            for it in group_pair_noteref_offsets
            if it.get("ref_key")
        }
        fn_offset_cursor = 0
        for ref in visible:
            node = node_by_ref.get(ref) or {}
            for nr in node.get("noterefs") or ():
                dest_ref = nr["target_ref"]
                if dest_ref in hidden_refs:
                    unmapped_target_links.append({
                        "paragraph": ref, "href_ref": dest_ref,
                        "reason": "target_hidden",
                    })
                    continue
                dests = [c for c in groups_by_ref.get(dest_ref, [])
                         if c in emitting and c != index]
                if dests:
                    bucket = group_noterefs.setdefault(index, [])
                    anchor_id = f"fnref-{index}-{len(bucket)}"
                    emitted_noteref_anchors.setdefault(nr["ref_key"], anchor_id)
                    nr_entry: dict = {
                        "anchor_id": anchor_id,
                        "href": f"epub-unit:{dests[0]}",
                        "label": nr["label"],
                        "in_sup": nr.get("in_sup", False),
                        "at_end": nr.get("at_end", False),
                    }
                    if nr["ref_key"] in fn_offset_by_key:
                        nr_entry["insert_offset"] = fn_offset_by_key[nr["ref_key"]]
                    elif fn_offset_cursor < len(group_pair_noteref_offsets):
                        nr_entry["insert_offset"] = int(group_pair_noteref_offsets[fn_offset_cursor]["offset"])
                        fn_offset_cursor += 1
                    bucket.append(nr_entry)
                else:
                    unmapped_target_links.append({
                        "paragraph": ref, "href_ref": dest_ref,
                        "reason": "footnote_target_not_exported",
                    })
    for index, group in enumerate(groups):
        if index not in emitting:
            continue
        visible = [ref for ref in group["refs"] if ref not in hidden_refs]
        for ref in visible:
            node = node_by_ref.get(ref) or {}
            for bl in node.get("backlinks") or ():
                dest_ref = bl["target_ref"]
                if dest_ref in hidden_refs:
                    continue
                dests = [c for c in groups_by_ref.get(dest_ref, [])
                         if c in emitting and c != index]
                if dests:
                    ref_key = bl.get("target_ref_key")
                    anchor_id = emitted_noteref_anchors.get(ref_key) if ref_key else None
                    href = f"epub-anchor:{anchor_id}" if anchor_id else f"epub-unit:{dests[0]}"
                    group_backlinks.setdefault(index, []).append({
                        "href": href,
                        "label": bl["label"],
                        "at_start": bl.get("at_start", False),
                        "at_end": bl.get("at_end", False),
                    })
                else:
                    unmapped_target_links.append({
                        "paragraph": ref, "href_ref": dest_ref,
                        "reason": "backlink_target_not_exported",
                    })
    unit_locations = {}
    anchor_locations: dict[str, str] = {}
    emphasis_source_count = 0
    emphasis_preserved_count = 0
    emphasis_fallback_count = 0
    emphasis_fallbacks: list[dict] = []
    footnote_render_stats: dict = {"appended_noterefs": 0}
    inline_link_render_stats: dict = {"in_place": 0, "inferred": 0, "inferred_details": []}
    mixed_unsplittable = 0
    emitted = {index for index, group in enumerate(groups) if hidden_refs.issuperset(group["refs"])}
    chinese_target = str(language).lower().startswith("zh")
    toc_label_overrides = (
        _resolve_toc_label_overrides(
            paragraphs, nodes, groups, group_links, hidden_refs,
            chinese_target=chinese_target,
        )
        if filename.lower().endswith(".epub")
        else {}
    )
    chapters = []
    words = _labels(target_lang_raw)
    current_title, current_parts, current_size = words["body"], [], 0
    open_aside_container: tuple | None = None

    def _close_open_aside() -> None:
        nonlocal open_aside_container
        if open_aside_container is not None:
            current_parts.append("</aside>")
            open_aside_container = None

    caption_count = sum(node["kind"] == "caption" for node in nodes)
    for node in nodes:
        if node.get("hidden"):
            continue
        if node["kind"] == "text":
            for index in groups_by_ref.get(node["ref"], []):
                if index in emitted:
                    continue
                emitted.add(index)
                target, faithful = _visible_group_target(groups[index], hidden_refs)
                if not faithful:
                    mixed_unsplittable += 1
                if not target:
                    _close_open_aside()
                    if not faithful:
                        # Visible text was merged with a hidden item and the
                        # lines do not map back onto the refs: say so instead of
                        # showing hidden content or dropping the paragraph.
                        mixed_note = words["merged_hidden"]
                        current_parts.append(
                            f'<p class="export-note">{_markup(mixed_note)}</p>')
                    else:
                        if bilingual:
                            source_text = _visible_group_source(groups[index], hidden_refs)
                            if source_text:
                                src_dir = text_direction(source_text, source_lang_raw)
                                vis_refs_missing = [r for r in groups[index]["refs"] if r not in hidden_refs]
                                src_markup = _render_group_source_markup(
                                    source_text, vis_refs_missing, paragraphs, node_by_ref)
                                current_parts.append(
                                    f'<p class="bilingual-source" lang="{source_language}" '
                                    f'xml:lang="{source_language}" dir="{src_dir}">'
                                    f'{src_markup}</p>')
                        current_parts.append(f'<p class="missing" aria-label="{words["missing"]}"></p>')
                    continue
                heading = node["role"] == "heading"
                level = int(node.get("level") or 1)
                chapter_heading = heading and level <= 1
                starts_document = bool(node.get("document_start"))
                if (starts_document and not current_parts and not heading):
                    # First document of a chapter that has no heading: name it by
                    # its epub:type instead of leaving the "正文" placeholder.
                    current_title = _chapter_label(
                        node.get("document_type", ""), len(chapters) + 1,
                        target_lang_raw)
                if current_parts and (chapter_heading or starts_document or current_size > 100_000):
                    _close_open_aside()
                    chapters.append((current_title, "".join(current_parts)))
                    current_parts, current_size = [], 0
                    if heading:
                        current_title = _normalize_title_dashes(
                            target, chinese=chinese_target)
                    else:
                        current_title = _chapter_label(
                            node.get("document_type", ""), len(chapters) + 1,
                            target_lang_raw)
                elif heading:
                    current_title = _normalize_title_dashes(
                        target, chinese=chinese_target)
                tag = ("h1" if level <= 1 else f"h{min(level, 6)}") if heading else "p"
                chapter_file = f"chapter-{len(chapters) + 1:04d}.xhtml"
                unit_locations[index] = f"{chapter_file}#unit-{index}"
                # The heading shown in the chapter body must read exactly like
                # the entry in the navigation / NCX (CX-126); body paragraphs
                # are never touched.
                shown = (_normalize_title_dashes(target, chinese=chinese_target)
                         if heading else toc_label_overrides.get(index, target))
                visible_refs = [ref for ref in groups[index]["refs"] if ref not in hidden_refs]
                src_spans_for_group = [
                    sp for ref in visible_refs
                    for sp in (node_by_ref.get(ref, {}).get("source_inline_styles") or ())
                ]
                emphasis_source_count += len(src_spans_for_group)
                if index in toc_label_overrides:
                    group_emphasis, fb_reasons = [], []
                else:
                    group_emphasis, fb_reasons = _join_group_emphasis(groups[index], target)
                if group_emphasis and shown != target:
                    group_emphasis = [
                        sp for sp in group_emphasis if sp["end"] <= len(shown)
                    ]
                if not group_emphasis and not fb_reasons and len(visible_refs) == 1:
                    sole_ref = visible_refs[0]
                    sole_src = paragraphs[sole_ref]
                    sole_spans = node_by_ref.get(sole_ref, {}).get("source_inline_styles") or []
                    whole_tags = [
                        sp["tag"] for sp in sole_spans
                        if sp["start"] == 0 and sp["end"] == len(sole_src)
                    ]
                    if whole_tags and len(whole_tags) == len(sole_spans) and shown:
                        group_emphasis = [
                            {"tag": t, "start": 0, "end": len(shown)} for t in whole_tags
                        ]
                if group_emphasis:
                    emphasis_preserved_count += len(group_emphasis)
                elif src_spans_for_group:
                    emphasis_fallback_count += 1
                    emphasis_fallbacks.append({
                        "unit": index,
                        "reason": fb_reasons[0] if fb_reasons else "missing_inline_styles",
                        "source_span_count": len(src_spans_for_group),
                    })
                nr_list = group_noterefs.get(index) or []
                bl_list = group_backlinks.get(index) or []
                il_list = group_inline_links.get(index) or []
                for nr in nr_list:
                    anchor_locations[nr["anchor_id"]] = f"{chapter_file}#{nr['anchor_id']}"
                if nr_list or bl_list or group_emphasis or il_list:
                    markup = render_inline_markup(
                        shown,
                        emphasis_spans=group_emphasis,
                        noterefs=nr_list,
                        backlinks=bl_list,
                        markup_fn=_markup,
                        stats_out=footnote_render_stats,
                        inline_links=il_list,
                        inline_link_stats=inline_link_render_stats,
                    )
                    if index in group_links and not nr_list and not bl_list and not il_list:
                        markup = f'<a href="epub-unit:{group_links[index]}">{markup}</a>'
                    elif index in group_external_links and not nr_list and not bl_list and not il_list:
                        markup = f'<a href="{escape(group_external_links[index], quote=True)}">{markup}</a>'
                else:
                    markup = _markup(shown)
                    if index in group_links:
                        markup = f'<a href="epub-unit:{group_links[index]}">{markup}</a>'
                    elif index in group_external_links:
                        markup = f'<a href="{escape(group_external_links[index], quote=True)}">{markup}</a>'
                is_footnote_unit = (index in footnote_groups) and not heading
                fn_container = footnote_container_by_group.get(index) if is_footnote_unit else None
                if not is_footnote_unit or fn_container is None or fn_container != open_aside_container:
                    _close_open_aside()
                if bilingual:
                    source_text = _visible_group_source(groups[index], hidden_refs)
                    src_markup = _render_group_source_markup(
                        source_text, visible_refs, paragraphs, node_by_ref) if source_text else ""
                    tgt_dir = text_direction(shown, target_lang_raw)
                    if heading:
                        current_parts.append(
                            f'<{tag} id="unit-{index}" lang="{language}" '
                            f'xml:lang="{language}" dir="{tgt_dir}">{markup}</{tag}>')
                        if source_text and _normal(source_text).casefold() != _normal(shown).casefold():
                            src_dir = text_direction(source_text, source_lang_raw)
                            current_parts.append(
                                f'<p class="bilingual-heading-source" lang="{source_language}" '
                                f'xml:lang="{source_language}" dir="{src_dir}">'
                                f'{src_markup}</p>')
                    elif is_footnote_unit:
                        fn_inner = []
                        if source_text:
                            src_dir = text_direction(source_text, source_lang_raw)
                            fn_inner.append(
                                f'<p class="bilingual-source" lang="{source_language}" '
                                f'xml:lang="{source_language}" dir="{src_dir}">'
                                f'{src_markup}</p>')
                        if fn_container is not None and fn_container == open_aside_container:
                            fn_inner.append(
                                f'<p id="unit-{index}" class="bilingual-target" lang="{language}" '
                                f'xml:lang="{language}" dir="{tgt_dir}">{markup}</p>')
                            current_parts.append("".join(fn_inner))
                        elif fn_container is not None:
                            fn_inner.append(
                                f'<p class="bilingual-target" lang="{language}" '
                                f'xml:lang="{language}" dir="{tgt_dir}">{markup}</p>')
                            current_parts.append(
                                f'<aside id="unit-{index}" class="footnote" '
                                f'epub:type="footnote" role="doc-footnote">'
                                f'{"".join(fn_inner)}')
                            open_aside_container = fn_container
                        else:
                            fn_inner.append(
                                f'<p class="bilingual-target" lang="{language}" '
                                f'xml:lang="{language}" dir="{tgt_dir}">{markup}</p>')
                            current_parts.append(
                                f'<aside id="unit-{index}" class="footnote" '
                                f'epub:type="footnote" role="doc-footnote">'
                                f'{"".join(fn_inner)}</aside>')
                    else:
                        if source_text:
                            src_dir = text_direction(source_text, source_lang_raw)
                            current_parts.append(
                                f'<p class="bilingual-source" lang="{source_language}" '
                                f'xml:lang="{source_language}" dir="{src_dir}">'
                                f'{src_markup}</p>')
                        current_parts.append(
                            f'<p id="unit-{index}" class="bilingual-target" '
                            f'lang="{language}" xml:lang="{language}" dir="{tgt_dir}">'
                            f'{markup}</p>')
                elif is_footnote_unit:
                    if fn_container is not None and fn_container == open_aside_container:
                        current_parts.append(f'<p id="unit-{index}">{markup}</p>')
                    elif fn_container is not None:
                        current_parts.append(
                            f'<aside id="unit-{index}" class="footnote" '
                            f'epub:type="footnote" role="doc-footnote">'
                            f'<p>{markup}</p>')
                        open_aside_container = fn_container
                    else:
                        current_parts.append(
                            f'<aside id="unit-{index}" class="footnote" '
                            f'epub:type="footnote" role="doc-footnote">'
                            f'<p>{markup}</p></aside>')
                else:
                    current_parts.append(f'<{tag} id="unit-{index}">{markup}</{tag}>')
                current_size += len(target)
        elif node["kind"] == "image":
            _close_open_aside()
            source_alt = str(node.get("alt") or "").strip()
            alt = (
                escape(source_alt, quote=True)
                if source_alt
                else f"{words['image_alt']} {list(media).index(node['name']) + 1}"
            )
            current_parts.append(f'<figure><img src="{node["name"]}" alt="{alt}"/></figure>')
        elif node["kind"] == "verbatim":
            _close_open_aside()
            # #875 / #1097: code blocks carry <code> so re-importing the EPUB keeps
            # them out of translatable paragraphs; pre-wrap preserves newlines/indentation.
            escaped_verbatim = escape(_text(node["text"]))
            if node.get("verbatim_kind") == "code":
                current_parts.append(
                    f'<pre class="verbatim"><code>{escaped_verbatim}</code></pre>')
            else:
                current_parts.append(
                    f'<pre class="verbatim">{escaped_verbatim}</pre>')
            current_size += len(node["text"])
        else:
            _close_open_aside()
            caption_direction = text_direction(node["text"], source_lang_raw)
            current_parts.append(f'<p class="caption" lang="und" dir="{caption_direction}">{_markup(node["text"])}</p>')
    _close_open_aside()
    if current_parts:
        chapters.append((current_title, "".join(current_parts)))
    if len(emitted) != len(groups):
        raise EpubExportError("EPUB 有译文无法定位到原文，已停止导出以避免遗漏。")
    if not chapters:
        raise EpubExportError("EPUB 尚无可导出的译文或图片。")
    dangling_links_removed: list[dict] = []
    _a_internal_re = re.compile(
        r'<a\b([^>]*?)\bhref="(epub-(?:unit|anchor):[^"]+)"([^>]*)>(.*?)</a>',
        re.DOTALL,
    )

    def _resolve_epub_hrefs(body: str) -> str:
        def _repl(match: re.Match[str]) -> str:
            pre, token, post, inner = match.group(1), match.group(2), match.group(3), match.group(4)
            if token.startswith("epub-unit:"):
                uid = int(token.split(":", 1)[1])
                resolved = unit_locations.get(uid)
                if resolved is not None:
                    return f'<a{pre}href="{resolved}"{post}>{inner}</a>'
                dangling_links_removed.append({"href": token, "reason": "unresolved_unit_anchor"})
                return inner
            aid = token.split(":", 1)[1]
            resolved = anchor_locations.get(aid)
            if resolved is not None:
                return f'<a{pre}href="{resolved}"{post}>{inner}</a>'
            dangling_links_removed.append({"href": token, "reason": "unresolved_anchor"})
            return inner

        return _a_internal_re.sub(_repl, body)

    chapters = [(label, _resolve_epub_hrefs(body)) for label, body in chapters]
    for detail in inline_link_render_stats.get("inferred_details") or ():
        raw_h = str(detail.get("href") or "")
        if raw_h.startswith("epub-unit:"):
            uid = int(raw_h.split(":", 1)[1])
            if uid in unit_locations:
                detail["href"] = unit_locations[uid]
    warnings = list(dict.fromkeys(warnings))
    if caption_count:
        warnings.append(f"{caption_count} 条 PDF 图注保留原文；图片内部文字保持原样。")
    elif media and not filename.lower().endswith(".epub"):
        warnings.append("图片内部文字保持原样。")
    missing = sum(bool(str(pair.get("source") or "").strip()) and (
        bool(pair.get("untranslated")) or not str(pair.get("target") or "").strip()) for pair in pairs)
    if missing:
        warnings.append(f"{missing} 个翻译单元尚无译文。")
    unmapped_links = list(stats.get("unmapped_links") or []) + unmapped_target_links
    if unmapped_links:
        warnings.append(
            f"{len(unmapped_links)} 个正文链接未能映射到译文锚点，已从正文链接中移除"
            "（详见导出报告的 unmapped_links）。")
    if emphasis_fallback_count:
        warnings.append(
            f"{emphasis_fallback_count} 段的内联斜体/强调未能安全回填，已退回为无强调纯文本，"
            "译文文字完整保留（详见导出报告的 inline_emphasis_fallbacks）。")
    appended_noterefs = int(footnote_render_stats.get("appended_noterefs") or 0)
    if appended_noterefs:
        warnings.append(
            f"{appended_noterefs} 处脚注标号无法在译文原位唯一确认，已安全追加至对应段尾（正文数字未改动）。")
    inline_link_in_place = int(inline_link_render_stats.get("in_place") or 0)
    inline_link_inferred = int(inline_link_render_stats.get("inferred") or 0)
    if inline_link_inferred:
        warnings.append(
            f"有 {inline_link_inferred} 处正文链接的位置是推定的，已放在段末「↗」，请核对（详见导出报告的 inline_links_inferred）。")
    body_image_count = sum(node["kind"] == "image" for node in nodes)
    heading_node_count = sum(node["kind"] == "text" and node["role"] == "heading"
                             for node in nodes)
    source_image_count = int(stats.get("reference_count") or 0) or len(media)
    report = {"format": "EPUB 3", "layout": "reflowable", "source_filename": filename,
              "image_count": len(media), "image_reference_count": body_image_count,
              "source_image_reference_count": source_image_count,
              "cover_reference_count": int(stats.get("cover_reference_count") or 0),
              "skipped_image_count": int(stats.get("skipped_image_count") or 0),
              "skipped_image_reasons": {str(key): int(value)
                                        for key, value in (stats.get("skipped_reasons") or {}).items()},
              "has_cover": bool(cover), "original_caption_count": caption_count,
              "chapter_count": len(chapters), "linked_toc_count": len(group_links),
              "synced_toc_label_count": len(toc_label_overrides),
              "footnote_ref_count": sum(len(items) for items in group_noterefs.values()),
              "footnote_ref_appended_count": appended_noterefs,
              "footnote_backlink_count": sum(len(items) for items in group_backlinks.values()),
              "inline_link_count": inline_link_in_place + inline_link_inferred,
              "inline_link_in_place_count": inline_link_in_place,
              "inline_link_inferred_count": inline_link_inferred,
              "inline_links_inferred": list(inline_link_render_stats.get("inferred_details") or [])[:20],
              "inline_emphasis_source_count": emphasis_source_count,
              "inline_emphasis_preserved_count": emphasis_preserved_count,
              "inline_emphasis_fallback_count": emphasis_fallback_count,
              "inline_emphasis_fallbacks": emphasis_fallbacks[:20],
              "missing_translation_count": missing,
              "unmapped_link_count": len(unmapped_links),
              "unmapped_links": unmapped_links[:20],
              "mixed_hidden_group_count": mixed_unsplittable,
              "source_document_count": int(stats.get("document_count") or 0),
              "source_heading_count": int(
                  stats.get("heading_count") or heading_node_count),
              "placement": "图片位于原文段落边界（独立图片块在前后段落之间，段内图片在该完整段落之后）；"
                           "跨图片合并的译文整体位于图片之前。",
              "language": language, "direction": direction,
              "warnings": warnings}
    if bilingual:
        report["mode"] = "bilingual"
        report["source_language"] = source_language
    book_title = _bilingual_book_title(title, language, direction, target_lang_raw) if bilingual else title
    identifier = "urn:folith:" + (job_id or "translation") + (":bilingual" if bilingual else "")
    files, entries = {}, []
    toc_heading = "جدول المحتويات" if direction == "rtl" else _labels(target_lang_raw)["contents"]
    cover_label = "الغلاف" if direction == "rtl" else _labels(target_lang_raw)["cover"]
    if cover:
        files["cover.xhtml"] = _xhtml(book_title, f'<section epub:type="cover" class="cover"><img src="{cover}" alt="{_labels(target_lang_raw)["cover_alt"]}"/></section>', language, direction)
        entries.append(("cover.xhtml", cover_label))
    for index, (chapter_title, body) in enumerate(chapters, 1):
        name = f"chapter-{index:04d}.xhtml"
        files[name] = _xhtml(chapter_title, body, language, direction)
        entries.append((name, chapter_title))
    toc = f'<nav epub:type="toc" id="toc"><h1>{_markup(toc_heading)}</h1><ol>' + "".join(
        f'<li><a href="{name}">{_markup(label)}</a></li>' for name, label in entries) + '</ol></nav>'
    if cover:
        toc += f'<nav epub:type="landmarks" hidden="hidden"><ol><li><a epub:type="cover" href="cover.xhtml">{_markup(cover_label)}</a></li></ol></nav>'
    files["nav.xhtml"] = _xhtml(toc_heading, toc, language, direction)
    static_dangling = sanitize_epub_internal_hrefs(files)
    if static_dangling:
        dangling_links_removed.extend(static_dangling)
    if dangling_links_removed:
        unmapped_target_links.extend(dangling_links_removed)
        unmapped_links = list(stats.get("unmapped_links") or []) + unmapped_target_links
        report["unmapped_link_count"] = len(unmapped_links)
        report["unmapped_links"] = unmapped_links[:20]
        report["unmapped_target_links"] = unmapped_target_links[:20]
        warnings.append(
            f"{len(dangling_links_removed)} 处悬空内部链接已自动移除（文字完整保留，详见导出报告的 dangling_links_removed）。"
        )
        report["warnings"] = list(dict.fromkeys(warnings))
    report["dangling_links_removed_count"] = len(dangling_links_removed)
    report["dangling_links_removed"] = dangling_links_removed[:20]
    report["unmapped_target_links"] = unmapped_target_links[:20]
    files["style.css"] = (
        (_BASE_EPUB_CSS + _BILINGUAL_EPUB_CSS) if bilingual else _BASE_EPUB_CSS
    ).encode("utf-8")
    manifest = ['<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>',
                '<item id="css" href="style.css" media-type="text/css"/>',
                '<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>']
    spine = []
    for index, (name, _) in enumerate(entries):
        manifest.append(f'<item id="content-{index}" href="{name}" media-type="application/xhtml+xml"/>')
        spine.append(f'<itemref idref="content-{index}"/>')
    for index, (name, (_, mime)) in enumerate(media.items()):
        properties = ' properties="cover-image"' if name == cover else ''
        manifest.append(f'<item id="image-{index}" href="{name}" media-type="{mime}"{properties}/>')
    modified = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    languages_xml = f'<dc:language>{language}</dc:language>'
    if bilingual and source_language != "und" and source_language.casefold() != language.casefold():
        languages_xml += f'<dc:language>{source_language}</dc:language>'
    files["content.opf"] = (f'<?xml version="1.0" encoding="utf-8"?>'
        f'<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="book-id">'
        f'<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:identifier id="book-id">{escape(_text(identifier))}</dc:identifier>'
        f'<dc:title>{escape(_text(book_title))}</dc:title>{languages_xml}'
        f'<meta property="dcterms:modified">{modified}</meta><meta property="rendition:layout">reflowable</meta></metadata>'
        f'<manifest>{"".join(manifest)}</manifest><spine toc="ncx" page-progression-direction="{direction}">{"".join(spine)}</spine></package>').encode("utf-8")
    files["toc.ncx"] = (f'<?xml version="1.0" encoding="utf-8"?>'
        f'<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1"><head>'
        f'<meta name="dtb:uid" content="{escape(identifier, quote=True)}"/></head>'
        f'<docTitle><text>{_markup(book_title)}</text></docTitle><navMap>' + "".join(
        f'<navPoint id="nav-{index}" playOrder="{index + 1}"><navLabel><text>{_markup(label)}</text></navLabel>'
        f'<content src="{name}"/></navPoint>' for index, (name, label) in enumerate(entries)) + '</navMap></ncx>').encode("utf-8")
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("mimetype", b"application/epub+zip", compress_type=zipfile.ZIP_STORED)
        archive.writestr("META-INF/container.xml", b'<?xml version="1.0"?><container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0"><rootfiles><rootfile full-path="EPUB/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>')
        for name, data in files.items():
            archive.writestr("EPUB/" + name, data)
        for name, (data, _) in media.items():
            archive.writestr("EPUB/" + name, data)
    return output.getvalue(), report


def _unwrap_xhtml_element(parent, index: int, elem) -> None:
    """Replace *elem* at ``parent[index]`` with its text, children, and tail."""
    tail = elem.tail or ""
    children = list(elem)
    if children:
        children[-1].tail = (children[-1].tail or "") + tail
        if elem.text:
            if index > 0:
                parent[index - 1].tail = (parent[index - 1].tail or "") + elem.text
            else:
                parent.text = (parent.text or "") + elem.text
        parent.remove(elem)
        for offset, child in enumerate(children):
            parent.insert(index + offset, child)
    else:
        combined = (elem.text or "") + tail
        if combined:
            if index > 0:
                parent[index - 1].tail = (parent[index - 1].tail or "") + combined
            else:
                parent.text = (parent.text or "") + combined
        parent.remove(elem)


def sanitize_epub_internal_hrefs(files: dict[str, bytes]) -> list[dict]:
    """Validate every internal XHTML ``href`` across *files* in place.

    Any dangling relative ``href`` (missing target file or missing target ``id``)
    has its ``<a>`` wrapper stripped while preserving all inner text and child
    markup.  Never raises on dangling links; returns records of removed links.
    """
    from xml.etree import ElementTree as _ET

    xhtml_ns = "http://www.w3.org/1999/xhtml"
    epub_ns = "http://www.idpf.org/2007/ops"
    _ET.register_namespace("", xhtml_ns)
    _ET.register_namespace("epub", epub_ns)
    anchor_tag = f"{{{xhtml_ns}}}a"

    roots: dict[str, _ET.Element] = {}
    ids_by_file: dict[str, set[str]] = {}
    for name, raw in files.items():
        if not name.endswith(".xhtml"):
            continue
        try:
            root = _ET.fromstring(raw)
        except Exception:  # noqa: BLE001 - malformed xhtml handled elsewhere
            continue
        roots[name] = root
        ids_by_file[name] = {str(el.get("id")) for el in root.iter() if el.get("id")}

    removed: list[dict] = []

    def _walk(parent: _ET.Element, file_name: str, base_dir: str) -> bool:
        changed = False
        idx = 0
        while idx < len(parent):
            child = parent[idx]
            if _walk(child, file_name, base_dir):
                changed = True
            if child.tag == anchor_tag:
                href = str(child.get("href") or "").strip()
                if href and not href.startswith(("http://", "https://", "mailto:", "tel:", "data:")):
                    target_part, sep, fragment = href.partition("#")
                    target_part = unquote(target_part)
                    fragment = unquote(fragment)
                    if target_part:
                        resolved = posixpath.normpath(posixpath.join(base_dir, target_part)) if base_dir else posixpath.normpath(target_part)
                    else:
                        resolved = file_name
                    reason = None
                    if resolved not in files:
                        reason = "dangling_file"
                    elif sep and fragment and fragment not in ids_by_file.get(resolved, set()):
                        reason = "dangling_fragment"
                    if reason is not None:
                        removed.append({
                            "file": file_name,
                            "href": href,
                            "text": "".join(child.itertext()),
                            "reason": reason,
                        })
                        _unwrap_xhtml_element(parent, idx, child)
                        changed = True
                        continue
            idx += 1
        return changed

    for name, root in roots.items():
        base_dir = posixpath.dirname(name)
        if _walk(root, name, base_dir):
            files[name] = _ET.tostring(root, encoding="utf-8", xml_declaration=True)
    return removed


def build_translation_epub(state: dict, source: bytes, *, job_id: str = "") -> tuple[bytes, dict]:
    """Create a self-contained EPUB 3 and a human-readable scope report."""
    return _build_epub(state, source, job_id=job_id, bilingual=False)


def build_bilingual_epub(state: dict, source: bytes, *, job_id: str = "") -> tuple[bytes, dict]:
    """Create a reflowable bilingual EPUB 3 with alternating source and target paragraphs."""
    return _build_epub(state, source, job_id=job_id, bilingual=True)
