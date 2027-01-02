"""Build a minimal EPUB 3 archive from a list of (chapter_id, xhtml_str) pairs.

The EPUB produced here is deliberately minimal: it passes the existing
``open_epub`` / ``epub_spine_entries`` contract and carries all the text and
images the converter extracted.  It is *not* a format-faithful representation
of the source — that is the same promise the existing EPUB export already makes.

No Qt, no core, no network access.
"""
from __future__ import annotations

import hashlib
import io
import json
import re
import zipfile
from html import escape


class EbookConvertError(ValueError):
    """Raised when a file cannot be converted (damaged, DRM, unsupported)."""


#: Where a converted book keeps the record of how it was converted.
RECORD_PATH = "META-INF/folith-conversion.json"

# Fixed, so that converting one file twice gives the same bytes: a task is
# recognised by the content of its source.
_ZIP_DATE = (1980, 1, 1, 0, 0, 0)
_MODIFIED = "2000-01-01T00:00:00Z"

_NOT_XML_RE = re.compile("[^\\t\\n\\r\\x20-\\ud7ff\\ue000-\\ufffd\\U00010000-\\U0010ffff]")


def xml_text(text: str) -> str:
    """Escape *text* for XHTML, without the characters XML cannot hold."""
    return escape(_NOT_XML_RE.sub("", text), quote=True)


def add_entry(archive: zipfile.ZipFile, name: str, data, *, stored: bool = False) -> None:
    info = zipfile.ZipInfo(name, _ZIP_DATE)
    info.compress_type = zipfile.ZIP_STORED if stored else zipfile.ZIP_DEFLATED
    archive.writestr(info, data)


def attach_record(epub_bytes: bytes, record: dict) -> bytes:
    """Store the conversion record inside the converted book."""
    buf = io.BytesIO(epub_bytes)
    with zipfile.ZipFile(buf, "a") as archive:
        add_entry(archive, RECORD_PATH,
                  json.dumps(record, ensure_ascii=False, sort_keys=True, indent=1))
    return buf.getvalue()


def read_record(archive: zipfile.ZipFile) -> dict:
    """The record of a converted book, or ``{}`` for any other EPUB."""
    try:
        record = json.loads(archive.read(RECORD_PATH))
    except (KeyError, ValueError):
        return {}
    return record if isinstance(record, dict) else {}


# ---------------------------------------------------------------------------
# EPUB skeleton templates
# ---------------------------------------------------------------------------

_CONTAINER_XML = """\
<?xml version="1.0" encoding="UTF-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles>
    <rootfile full-path="OEBPS/content.opf"
              media-type="application/oebps-package+xml"/>
  </rootfiles>
</container>
"""

_OPF_TEMPLATE = """\
<?xml version="1.0" encoding="UTF-8"?>
<package version="3.0" xmlns="http://www.idpf.org/2007/opf"
         unique-identifier="uid" xml:lang="{lang}">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:identifier id="uid">urn:folith-convert:{uid}</dc:identifier>
    <dc:title>{title}</dc:title>
    <dc:creator>{author}</dc:creator>
    <dc:language>{lang}</dc:language>
    <meta property="dcterms:modified">{modified}</meta>
  </metadata>
  <manifest>
    {manifest_items}
  </manifest>
  <spine>
    {spine_items}
  </spine>
</package>
"""

_CHAPTER_TEMPLATE = """\
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml"
      xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="{lang}">
<head>
  <meta charset="UTF-8"/>
  <title>{title}</title>
</head>
<body>
{body}
</body>
</html>
"""

_MIMETYPE = "application/epub+zip"


# ---------------------------------------------------------------------------
# Image helpers
# ---------------------------------------------------------------------------


def _image_media_type(ext: str) -> str:
    """Map a lower-cased extension to an EPUB-legal media type."""
    return {
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
        ".gif": "image/gif",
        ".svg": "image/svg+xml",
        ".webp": "image/webp",
    }.get(ext, "image/jpeg")


def _safe_id(text: str) -> str:
    """A short, XML-safe identifier derived from *text*."""
    return "id" + hashlib.md5(text.encode()).hexdigest()[:12]


# ---------------------------------------------------------------------------
# Public builder
# ---------------------------------------------------------------------------


def wrap_spine_in_epub(
    *,
    chapters: list[dict],
    images: dict[str, bytes],
    title: str,
    author: str,
    language: str,
    uid: str = "",
) -> bytes:
    """Assemble a ZIP-based EPUB 3 archive from pre-built chapter bodies.

    Parameters
    ----------
    chapters:
        List of ``{"id": str, "title": str, "body": str, "lang": str}`` dicts.
        ``body`` is a fragment of XHTML (no ``<html>``/``<body>`` wrapper).
        ``lang`` overrides the book language for that chapter when set.
    images:
        Dict mapping an archive-relative path (e.g. ``"images/cover.png"``) to
        raw image bytes.  Paths must start with ``"images/"`` and contain no
        ``..`` components.
    title:
        Book title (plain text, will be XML-escaped).
    author:
        Author name (plain text, will be XML-escaped).
    language:
        BCP 47 language tag (e.g. ``"ru"``, ``"ar"``, ``"zh"``).
    uid:
        Stable unique identifier for the book; any string.  A hash of the title
        is used when not supplied.
    """
    if not uid:
        uid = hashlib.md5(title.encode()).hexdigest()

    # Validate image paths
    for img_path in images:
        if ".." in img_path or not img_path.startswith("images/"):
            raise EbookConvertError(
                f"图像路径 {img_path!r} 不合法（必须以 images/ 开头，不含 ..）。"
            )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        # mimetype must be stored (not compressed) and first
        add_entry(zf, "mimetype", _MIMETYPE, stored=True)
        add_entry(zf, "META-INF/container.xml", _CONTAINER_XML)

        manifest_items: list[str] = []
        spine_items: list[str] = []

        for i, chapter in enumerate(chapters):
            cid = chapter.get("id") or f"ch{i:04d}"
            chapter_path = f"OEBPS/{cid}.xhtml"
            lang = chapter.get("lang") or language or "und"
            ctitle = chapter.get("title") or title
            body = chapter.get("body") or ""
            xhtml = _CHAPTER_TEMPLATE.format(
                lang=xml_text(lang),
                title=xml_text(ctitle),
                body=body,
            )
            add_entry(zf, chapter_path, xhtml)
            manifest_items.append(
                f'<item id="{cid}" href="{cid}.xhtml"'
                f' media-type="application/xhtml+xml"/>'
            )
            spine_items.append(f'<itemref idref="{cid}"/>')

        for img_path, img_data in images.items():
            # img_path is relative to OEBPS; the manifest href must be relative
            # to the OPF document which lives at OEBPS/content.opf
            zf_path = f"OEBPS/{img_path}"
            add_entry(zf, zf_path, img_data)
            ext = img_path.rsplit(".", 1)[-1] if "." in img_path else ""
            mtype = _image_media_type(f".{ext.lower()}")
            img_id = _safe_id(img_path)
            manifest_items.append(
                f'<item id="{img_id}" href="{img_path}" media-type="{mtype}"/>'
            )

        # Contents page: EPUB 3 requires one; it is not part of the reading order.
        entries = "".join(
            f'<li><a href="{chapter.get("id") or f"ch{i:04d}"}.xhtml">'
            f'{xml_text(chapter.get("title") or title)}</a></li>'
            for i, chapter in enumerate(chapters))
        add_entry(zf, "OEBPS/nav.xhtml", _CHAPTER_TEMPLATE.format(
            lang=xml_text(language or "und"), title=xml_text(title),
            body=f'<nav epub:type="toc"><ol>{entries}</ol></nav>'))
        manifest_items.append('<item id="nav" href="nav.xhtml" properties="nav"'
                              ' media-type="application/xhtml+xml"/>')

        opf = _OPF_TEMPLATE.format(
            uid=escape(uid, quote=True),
            title=xml_text(title),
            author=xml_text(author),
            lang=escape(language or "und", quote=True),
            modified=_MODIFIED,
            manifest_items="\n    ".join(manifest_items),
            spine_items="\n    ".join(spine_items),
        )
        add_entry(zf, "OEBPS/content.opf", opf)

    return buf.getvalue()

