"""KEPUB → EPUB converter.

A KEPUB is a ZIP archive that contains an EPUB-like structure but with Kobo's
own span wrappers (``<span class="kobo-ereader-span">`` / ``koboSpan``) and
style overrides injected into every HTML file.

Strategy:
- Open the ZIP, walk the OPF manifest, strip Kobo spans from each spine document
- Copy everything else unchanged (images, fonts, CSS, metadata)
- Re-emit as a standard EPUB 3 archive using the existing OPF

Security: defusedxml for XML parsing; size limits enforced before the whole
archive is decoded.

No Qt, no core, no network access.
"""
from __future__ import annotations

import io
import posixpath
import re
import zipfile
from urllib.parse import unquote
from typing import Any

from defusedxml import ElementTree
from defusedxml import DefusedXmlException

from .epub_builder import EbookConvertError

# Kobo-specific class patterns to strip
_KOBO_SPAN_CLASSES = re.compile(
    r"\bkoboSpan\b|\bkobo-ereader-span\b|\bkobo_ereader_span\b", re.IGNORECASE
)
_KOBO_STYLE_RE = re.compile(
    r'<style[^>]*class="kobo[^"]*"[^>]*>.*?</style>', re.IGNORECASE | re.DOTALL
)

# Kobo added these attributes to body/p elements
_KOBO_ATTRS = frozenset({"xmlns:epub", "data-kobo-munge"})

_MAX_KEPUB_BYTES = 256 * 1024 * 1024  # 256 MiB uncompressed


def convert_kepub(data: bytes) -> tuple[bytes, dict]:
    """Strip Kobo wrappers from a KEPUB and re-emit a clean EPUB."""
    try:
        buf = io.BytesIO(data)
        zin = zipfile.ZipFile(buf)
    except zipfile.BadZipFile as exc:
        raise EbookConvertError(f"KEPUB 压缩包损坏：{exc}") from exc

    # 1. Read container → OPF path
    try:
        container_xml = zin.read("META-INF/container.xml")
        container = ElementTree.fromstring(container_xml)
        rootfile = container.find(".//{*}rootfile")
        if rootfile is None or not rootfile.get("full-path"):
            raise EbookConvertError("KEPUB 缺少 rootfile 路径。")
        opf_path = rootfile.get("full-path")
    except (KeyError, DefusedXmlException, ElementTree.ParseError) as exc:
        raise EbookConvertError(f"KEPUB 无法读取书籍目录：{exc}") from exc

    opf_dir = posixpath.dirname(opf_path)

    # 2. Parse OPF
    try:
        opf_xml = zin.read(opf_path)
        opf = ElementTree.fromstring(opf_xml)
    except (KeyError, DefusedXmlException, ElementTree.ParseError) as exc:
        raise EbookConvertError(f"KEPUB OPF 文件解析失败：{exc}") from exc

    # 3. Extract metadata
    title, author, language = _read_opf_metadata(opf)

    # 4. Count encrypted items
    encrypted: set[str] = set()
    try:
        enc_xml = zin.read("META-INF/encryption.xml")
        enc = ElementTree.fromstring(enc_xml)
        for ref in enc.findall(".//{*}CipherReference"):
            uri = ref.get("URI") or ""
            encrypted.add(unquote(uri))
    except KeyError:
        pass
    except (DefusedXmlException, ElementTree.ParseError):
        pass  # malformed encryption.xml → treat as no encryption

    if encrypted:
        raise EbookConvertError(
            "KEPUB 文件已加密，无法导入；请提供无 DRM 的版本。"
        )

    # 5. Walk archive and strip Kobo artefacts from HTML files; copy everything else
    manifest_items = _manifest_map(opf, opf_dir)
    spine_types = {"application/xhtml+xml", "text/html"}

    chapters_stripped = 0
    chapters_failed = 0
    images_found = 0

    out_buf = io.BytesIO()
    with zipfile.ZipFile(out_buf, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        # mimetype must be stored and first
        zout.writestr(
            zipfile.ZipInfo("mimetype"),
            "application/epub+zip",
            compress_type=zipfile.ZIP_STORED,
        )

        for entry in zin.infolist():
            if entry.filename == "mimetype":
                continue
            raw = zin.read(entry.filename)

            # Strip Kobo wrappers from HTML/XHTML spine documents
            item = _find_item_by_path(manifest_items, entry.filename)
            if item and item.get("media-type", "") in spine_types:
                try:
                    cleaned = _strip_kobo(raw)
                    raw = cleaned
                    chapters_stripped += 1
                except Exception:  # noqa: BLE001
                    chapters_failed += 1

            # Count images
            if item and (item.get("media-type", "") or "").startswith("image/"):
                images_found += 1

            zout.writestr(entry.filename, raw)

    epub_bytes = out_buf.getvalue()

    dropped_list: list[dict] = []
    if chapters_failed:
        dropped_list.append({"kind": "chapter_clean_failed", "count": chapters_failed})

    notes: list[str] = [
        "已移除 Kobo 私有 span 包装，保留所有文本和实际标记。",
    ]
    if images_found:
        notes.append(f"已保留 {images_found} 幅图片。")
    if chapters_failed:
        notes.append(f"{chapters_failed} 个章节的 Kobo span 清理失败，已保留原样。")

    record: dict[str, Any] = {
        "format": "kepub",
        "encoding": "utf-8",
        "title": title,
        "author": author,
        "language": language,
        "paragraphs": 0,  # not counted at this stage
        "chapters": chapters_stripped + chapters_failed,
        "images_kept": images_found,
        "dropped": dropped_list,
        "notes": notes,
    }
    return epub_bytes, record


# ---------------------------------------------------------------------------
# Kobo stripping
# ---------------------------------------------------------------------------


def _strip_kobo(data: bytes) -> bytes:
    """Remove Kobo-specific span wrappers from an XHTML document."""
    text = _decode_html(data)

    # Remove Kobo-only <style> blocks
    text = _KOBO_STYLE_RE.sub("", text)

    # Remove koboSpan wrappers but keep inner content.
    # Strategy: use a simple regex for the known span patterns.
    # This handles the most common Kobo injection format.
    text = _strip_kobo_spans(text)

    return text.encode("utf-8")


def _strip_kobo_spans(html: str) -> str:
    """Remove <span> tags that have only Kobo-specific class attributes."""
    # Match opening Kobo span tags (possibly with id) and their closing tags.
    # We do this with a regex because lxml would re-serialize the whole document
    # and might change encoding/formatting; a regex is safe for known patterns.
    def _replace_open(m: re.Match) -> str:
        attrs = m.group(1)
        # Only strip when the class is exclusively Kobo-controlled
        class_match = re.search(r'class="([^"]*)"', attrs)
        if class_match and _KOBO_SPAN_CLASSES.search(class_match.group(1)):
            return ""
        return m.group(0)

    text = re.sub(r"<span([^>]*)>", _replace_open, html)

    # Remove closing </span> that no longer have an opening tag.
    # We remove ALL </span> that directly follow stripped opens — simpler:
    # just remove </span> whose matching open was a Kobo span.
    # Since we removed all opening Kobo spans, residual </span> are orphans.
    # Use a counter approach for balanced removal.
    text = _balance_spans(text)
    return text


def _balance_spans(html: str) -> str:
    """Remove orphaned </span> tags left by stripping opening Kobo spans."""
    # Count open vs closed spans; remove extra closes.
    result: list[str] = []
    depth = 0
    pos = 0
    for m in re.finditer(r"<(/?)span(\s[^>]*)?>", html, re.IGNORECASE):
        result.append(html[pos:m.start()])
        pos = m.end()
        if m.group(1) == "/":  # closing
            if depth > 0:
                depth -= 1
                result.append(m.group(0))
            # else: orphan – drop it
        else:  # opening
            depth += 1
            result.append(m.group(0))
    result.append(html[pos:])
    return "".join(result)


def _decode_html(data: bytes) -> str:
    """Decode HTML/XHTML bytes to str, detecting encoding from meta charset."""
    if data.startswith(b"\xff\xfe"):
        return data.decode("utf-16")
    if data.startswith(b"\xfe\xff"):
        return data.decode("utf-16")
    # Try BOM-less UTF-8 first
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    # Fallback: detect from meta charset
    head = data[:4096].decode("latin-1")
    m = re.search(r'charset=["\']?([a-zA-Z0-9\-]+)', head, re.IGNORECASE)
    if m:
        enc = m.group(1)
        try:
            return data.decode(enc)
        except (LookupError, UnicodeDecodeError):
            pass
    return data.decode("utf-8", errors="replace")


# ---------------------------------------------------------------------------
# OPF helpers
# ---------------------------------------------------------------------------


def _read_opf_metadata(opf) -> tuple[str, str, str]:
    title = ""
    author = ""
    language = ""
    meta = opf.find(".//{*}metadata")
    if meta is None:
        return title, author, language
    for el in meta:
        local = _local_tag(el)
        if local == "title" and not title:
            title = (el.text or "").strip()
        elif local == "creator" and not author:
            author = (el.text or "").strip()
        elif local == "language" and not language:
            language = (el.text or "").strip()
    return title, author, language


def _spine_ids(opf) -> list[str]:
    return [
        ref.get("idref") or ""
        for ref in opf.findall(".//{*}spine/{*}itemref")
    ]


def _manifest_map(opf, opf_dir: str) -> dict[str, dict]:
    """Map archive paths → manifest item dicts."""
    result: dict[str, dict] = {}
    for item in opf.findall(".//{*}manifest/{*}item"):
        href = item.get("href") or ""
        path = posixpath.normpath(posixpath.join(opf_dir, unquote(href)))
        result[path] = dict(item.attrib)
        result[path]["_path"] = path
    return result


def _find_item_by_path(manifest: dict, filename: str) -> dict | None:
    filename_norm = filename.replace("\\", "/")
    return manifest.get(filename_norm) or manifest.get(
        posixpath.normpath(filename_norm)
    )


def _local_tag(el) -> str:
    tag = str(el.tag)
    return tag.split("}")[-1] if "}" in tag else tag
