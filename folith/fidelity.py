"""Read-only structural fidelity inspection for exported deliverables (#1097).

Re-opens both the source bytes and the exported deliverable bytes to count each
structural element independently.  Never trusts counts self-reported by an
exporter; when an optional exporter report disagrees with the independent
re-count, the re-counted number wins and the discrepancy is flagged.

Outputs contain only stable ASCII codes, counts, and booleans: no prose
sentences, no absolute paths, and no document body text.
"""
from __future__ import annotations

import base64
import collections
import dataclasses
import hashlib
import io
import posixpath
import re
import zipfile
from typing import Any, Counter, Dict, List, Mapping, Tuple
from urllib.parse import unquote, unquote_to_bytes, urlsplit

from lxml import etree as LET

from folith.markdown_source import markdown_parser

STRUCTURE_KINDS: Tuple[str, ...] = (
    "heading",
    "toc",
    "footnote",
    "link",
    "image",
    "code_block",
    "table",
    "emphasis",
    "line_break",
)

ROW_STATUSES: Tuple[str, ...] = (
    "preserved",
    "locked",
    "pending",
    "unsupported",
)

TABULAR_FORMATS: Tuple[str, ...] = (
    "csv",
    "tsv",
    "json",
    "po",
    "rpy",
    "yaml",
    "xlsx",
)

SUPPORTED_FORMATS: Tuple[str, ...] = (
    "docx",
    "epub",
    "markdown",
    "txt",
    "pdf",
    *TABULAR_FORMATS,
)

_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
_V_NS = "urn:schemas-microsoft-com:vml"
_XHTML_NS = "http://www.w3.org/1999/xhtml"
_EPUB_TYPE_ATTR = "{http://www.idpf.org/2007/ops}type"
_UNIT_ID_RE = re.compile(r"^unit-(\d+)$")

_MONO_FONT_HINTS = (
    "courier",
    "consolas",
    "menlo",
    "monaco",
    "monospace",
    "fira code",
    "source code",
    "jetbrains mono",
    "dejavu sans mono",
    "liberation mono",
    "sf mono",
    "andale mono",
)
_URL_RE = re.compile(r"https?://[^\s<>()\"']+", re.IGNORECASE)
_TXT_FN_DEF_RE = re.compile(r"^\s*\[(\d+)\]\s+\S")
_TXT_FN_REF_RE = re.compile(r"\[(\d+)\]")
_MD_FN_DEF_RE = re.compile(r"^ {0,3}\[\^([^\s\[\]]+)\]:")
_MD_FN_REF_RE = re.compile(r"\[\^([^\]]+)\](?!:)")
_MD_HTML_EMPH_RE = re.compile(r"<(?:strong|em|del)\b", re.IGNORECASE)
_MD_PARSER = markdown_parser().enable("strikethrough")
_SAFE_EXTERNAL_SCHEMES = frozenset({"http", "https", "mailto"})
_EXTERNAL_SCHEME_PREFIX_RE = re.compile(r"^(?:https?|mailto):", re.IGNORECASE)


def _empty_counts() -> Dict[str, int]:
    return {kind: 0 for kind in STRUCTURE_KINDS}


@dataclasses.dataclass
class _ImageFingerprint:
    kind: str  # "bytes" or "url"
    key: str  # raw_sha256 for "bytes", normalized URL/path for "url"
    raw_bytes: bytes | None = None


@dataclasses.dataclass
class _ArtifactDetails:
    external_links: Counter[str] = dataclasses.field(default_factory=collections.Counter)
    internal_links: Counter[Tuple[Any, ...]] = dataclasses.field(default_factory=collections.Counter)
    images: List[_ImageFingerprint] = dataclasses.field(default_factory=list)


def _safe_urlsplit(raw: str):
    """Split a URL without ever raising ``ValueError`` on malformed input."""
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        return urlsplit(text)
    except ValueError:
        return None


def _is_external_href(raw: str) -> bool:
    text = str(raw or "").strip()
    if not text:
        return False
    parts = _safe_urlsplit(text)
    if parts is not None:
        return parts.scheme.lower() in _SAFE_EXTERNAL_SCHEMES
    return bool(_EXTERNAL_SCHEME_PREFIX_RE.match(text))


def _normalize_external_url(raw: str) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    parts = _safe_urlsplit(text)
    if parts is None:
        return text
    scheme = parts.scheme.lower()
    if scheme == "mailto":
        return f"mailto:{parts.path.strip().lower()}"
    try:
        port = parts.port
    except ValueError:
        return text
    host = (parts.hostname or "").lower()
    if not host:
        return text
    if (scheme == "http" and port == 80) or (scheme == "https" and port == 443):
        port = None
    host_fmt = f"[{host}]" if ":" in host else host
    netloc = host_fmt if port is None else f"{host_fmt}:{port}"
    if parts.username:
        auth = parts.username if not parts.password else f"{parts.username}:{parts.password}"
        netloc = f"{auth}@{netloc}"
    out = f"{scheme}://{netloc}{parts.path}"
    if parts.query:
        out += f"?{parts.query}"
    if parts.fragment:
        out += f"#{parts.fragment}"
    return out


def _decode_data_uri(uri: str) -> bytes | None:
    try:
        header, payload = uri.split(",", 1)
    except ValueError:
        return None
    try:
        if ";base64" in header.lower():
            return base64.b64decode(payload, validate=False)
        return unquote_to_bytes(payload)
    except Exception:
        return None


def _bytes_image_fp(data: bytes) -> _ImageFingerprint:
    return _ImageFingerprint(
        kind="bytes",
        key=hashlib.sha256(data).hexdigest(),
        raw_bytes=data,
    )


def _url_image_fp(src: str) -> _ImageFingerprint:
    cleaned = str(src or "").strip()
    if _is_external_href(cleaned):
        return _ImageFingerprint(kind="url", key=_normalize_external_url(cleaned))
    return _ImageFingerprint(kind="url", key=cleaned)


def _image_pixel_digest(data: bytes | None) -> str | None:
    """Canonical RGB pixel SHA-256 so intentional format transcoding matches."""
    if not data:
        return None
    try:
        from PIL import Image

        with Image.open(io.BytesIO(data)) as im:
            rgb = im.convert("RGB")
            h = hashlib.sha256()
            h.update(f"{rgb.width}x{rgb.height}:".encode("ascii"))
            h.update(rgb.tobytes())
            return h.hexdigest()
    except Exception:
        pass
    try:
        import pymupdf as fitz

        pixmap = None
        try:
            pixmap = fitz.Pixmap(data)
        except Exception:
            head = data[:512].lower()
            ftype = "svg" if b"<svg" in head else None
            with fitz.open(stream=data, filetype=ftype) as doc:
                if len(doc) > 0:
                    pixmap = doc[0].get_pixmap(alpha=False)
        if pixmap is None:
            return None
        if pixmap.alpha:
            pixmap = fitz.Pixmap(pixmap, 0)
        if pixmap.colorspace and pixmap.colorspace.n != 3:
            pixmap = fitz.Pixmap(fitz.csRGB, pixmap)
        h = hashlib.sha256()
        h.update(f"{pixmap.width}x{pixmap.height}:".encode("ascii"))
        h.update(pixmap.samples)
        return h.hexdigest()
    except Exception:
        return None


def _match_links(src: _ArtifactDetails, exp: _ArtifactDetails) -> int:
    ext_matched = sum((src.external_links & exp.external_links).values())
    int_matched = sum((src.internal_links & exp.internal_links).values())
    return ext_matched + int_matched


def _match_images(src_imgs: List[_ImageFingerprint], exp_imgs: List[_ImageFingerprint]) -> int:
    # 1. URL-referenced images (e.g. Markdown external/relative image refs)
    src_urls = collections.Counter(fp.key for fp in src_imgs if fp.kind == "url")
    exp_urls = collections.Counter(fp.key for fp in exp_imgs if fp.kind == "url")
    matched = sum((src_urls & exp_urls).values())

    # 2. Embedded binary images: fast exact raw SHA-256 match first
    src_bin = [fp for fp in src_imgs if fp.kind == "bytes"]
    exp_bin = [fp for fp in exp_imgs if fp.kind == "bytes"]
    if not src_bin or not exp_bin:
        return matched

    exp_by_raw: Dict[str, List[_ImageFingerprint]] = collections.defaultdict(list)
    for fp in exp_bin:
        exp_by_raw[fp.key].append(fp)

    rem_src: List[_ImageFingerprint] = []
    for fp in src_bin:
        bucket = exp_by_raw.get(fp.key)
        if bucket:
            bucket.pop()
            matched += 1
        else:
            rem_src.append(fp)

    rem_exp = [fp for bucket in exp_by_raw.values() for fp in bucket]
    if not rem_src or not rem_exp:
        return matched

    # 3. Transcoding fallback: compare canonical RGB pixel digests for unmatched images
    src_pix = collections.Counter(
        d for fp in rem_src if (d := _image_pixel_digest(fp.raw_bytes)) is not None
    )
    exp_pix = collections.Counter(
        d for fp in rem_exp if (d := _image_pixel_digest(fp.raw_bytes)) is not None
    )
    matched += sum((src_pix & exp_pix).values())
    return matched


def _build_unit_to_raw_ref_map(state: Mapping[str, Any] | None) -> Dict[int, int]:
    """Map exported unit index -> source raw paragraph ordinal (read-only)."""
    if not isinstance(state, Mapping):
        return {}
    mapping: Dict[int, int] = {}
    pairs = state.get("pairs") or []
    for idx, pair in enumerate(pairs):
        if isinstance(pair, Mapping):
            refs = pair.get("epub_source_paragraphs")
            if isinstance(refs, (list, tuple)) and refs:
                first = refs[0]
                if isinstance(first, int) and not isinstance(first, bool):
                    mapping[idx] = first
    if mapping:
        return mapping
    cleanup = state.get("source_cleanup") or {}
    origins = cleanup.get("output_input_indices") if isinstance(cleanup, Mapping) else None
    seg = state.get("segmentation") or {}
    ranges = seg.get("paragraph_ranges") if isinstance(seg, Mapping) else None
    if isinstance(ranges, list):
        for row in ranges:
            if not isinstance(row, Mapping):
                continue
            p_idx = row.get("paragraph_index")
            start = row.get("start")
            end = row.get("end")
            if not (
                isinstance(p_idx, int) and not isinstance(p_idx, bool)
                and isinstance(start, int) and not isinstance(start, bool)
                and isinstance(end, int) and not isinstance(end, bool)
            ):
                continue
            raw_ref = p_idx
            if isinstance(origins, list) and 0 <= p_idx < len(origins):
                orig_refs = origins[p_idx]
                if (
                    isinstance(orig_refs, (list, tuple))
                    and orig_refs
                    and isinstance(orig_refs[0], int)
                    and not isinstance(orig_refs[0], bool)
                ):
                    raw_ref = orig_refs[0]
            for u_idx in range(max(0, start), max(0, end)):
                mapping[u_idx] = raw_ref
    return mapping


def detect_format(filename: str = "", data: bytes | None = None) -> str:
    """Detect canonical format code from filename suffix or package signature."""
    lower = str(filename or "").strip().lower()
    if lower.endswith(".docx"):
        return "docx"
    if lower.endswith(".epub"):
        return "epub"
    if lower.endswith((".md", ".markdown")):
        return "markdown"
    if lower.endswith(".txt"):
        return "txt"
    if lower.endswith(".pdf"):
        return "pdf"
    if lower.endswith(".csv"):
        return "csv"
    if lower.endswith(".tsv"):
        return "tsv"
    if lower.endswith(".json"):
        return "json"
    if lower.endswith(".po"):
        return "po"
    if lower.endswith(".rpy"):
        return "rpy"
    if lower.endswith((".yaml", ".yml")):
        return "yaml"
    if lower.endswith(".xlsx"):
        return "xlsx"
    if lower.endswith((".xlf", ".xliff", ".sdlxliff", ".mqxliff")):
        return "xliff"
    if data and data[:4] == b"%PDF":
        return "pdf"
    if data and data[:4] == b"PK\x03\x04":
        try:
            with zipfile.ZipFile(io.BytesIO(data), "r") as zf:
                names = set(zf.namelist())
                if "word/document.xml" in names:
                    return "docx"
                if "META-INF/container.xml" in names:
                    return "epub"
                if "xl/workbook.xml" in names:
                    return "xlsx"
        except zipfile.BadZipFile:
            return "unknown"
    return "unknown"


def _xml_parse(data: bytes) -> LET._Element:
    parser = LET.XMLParser(resolve_entities=False, no_network=True, recover=False)
    return LET.fromstring(data, parser=parser)


# ---------------------------------------------------------------------------
# DOCX independent counter
# ---------------------------------------------------------------------------

def _docx_is_code_paragraph(p: LET._Element, style_val: str) -> bool:
    style_l = style_val.lower()
    if any(tok in style_l for tok in ("code", "verbatim", "preformatted", "listing", "mono")):
        return True
    runs = [r for r in p.findall(f"{{{_W_NS}}}r") if "".join(t.text or "" for t in r.findall(f"{{{_W_NS}}}t")).strip()]
    if not runs:
        return False
    mono_hits = 0
    for r in runs:
        rpr = r.find(f"{{{_W_NS}}}rPr")
        if rpr is None:
            continue
        rfonts = rpr.find(f"{{{_W_NS}}}rFonts")
        if rfonts is None:
            continue
        fonts = " ".join(
            str(rfonts.get(f"{{{_W_NS}}}{attr}") or "")
            for attr in ("ascii", "hAnsi", "cs", "eastAsia")
        ).lower()
        if any(hint in fonts for hint in _MONO_FONT_HINTS):
            mono_hits += 1
    return mono_hits == len(runs)


def _docx_is_indented_code_text(text: str) -> bool:
    lines = [line for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n") if line.strip()]
    return len(lines) >= 2 and all(line.startswith(("  ", "\t")) for line in lines)


def _count_docx(data: bytes) -> Tuple[Dict[str, int], str, _ArtifactDetails]:
    counts = _empty_counts()
    details = _ArtifactDetails()
    text_parts: List[str] = []
    with zipfile.ZipFile(io.BytesIO(data), "r") as zf:
        names = set(zf.namelist())
        if "word/document.xml" not in names:
            raise ValueError("missing_document_xml")
        doc = _xml_parse(zf.read("word/document.xml"))

        # Load document relationships for link/image verification
        rel_targets: Dict[str, Tuple[str, str]] = {}
        if "word/_rels/document.xml.rels" in names:
            rels_root = _xml_parse(zf.read("word/_rels/document.xml.rels"))
            for rel in rels_root:
                rid = str(rel.get("Id") or "")
                if rid:
                    rel_targets[rid] = (str(rel.get("Target") or ""), str(rel.get("TargetMode") or ""))

        # Load valid footnote ids from word/footnotes.xml
        valid_fn_ids: set[str] = set()
        if "word/footnotes.xml" in names:
            fn_root = _xml_parse(zf.read("word/footnotes.xml"))
            for fn in fn_root.findall(f"{{{_W_NS}}}footnote"):
                fid = str(fn.get(f"{{{_W_NS}}}id") or "")
                fn_type = str(fn.get(f"{{{_W_NS}}}type") or "").lower()
                if fid and fid not in {"-1", "0"} and fn_type not in {"separator", "continuationseparator"}:
                    if "".join(t.text or "" for t in fn.iter(f"{{{_W_NS}}}t")).strip():
                        valid_fn_ids.add(fid)

        body = doc.find(f"{{{_W_NS}}}body")
        if body is None:
            return counts, "", details

        # Tables
        counts["table"] = len(body.findall(f".//{{{_W_NS}}}tbl"))

        # Map bookmark names -> body paragraph ordinal (0-based)
        bookmark_to_para: Dict[str, int] = {}
        pending_bookmarks: List[str] = []
        para_ordinal = 0
        for child in body:
            if child.tag == f"{{{_W_NS}}}bookmarkStart":
                bname = str(child.get(f"{{{_W_NS}}}name") or "").strip()
                if bname:
                    pending_bookmarks.append(bname)
                continue
            for p in (child,) if child.tag == f"{{{_W_NS}}}p" else child.iter(f"{{{_W_NS}}}p"):
                for bname in pending_bookmarks:
                    bookmark_to_para.setdefault(bname, para_ordinal)
                pending_bookmarks.clear()
                for bm in p.iter(f"{{{_W_NS}}}bookmarkStart"):
                    bname = str(bm.get(f"{{{_W_NS}}}name") or "").strip()
                    if bname:
                        bookmark_to_para.setdefault(bname, para_ordinal)
                para_ordinal += 1
        for bname in pending_bookmarks:
            bookmark_to_para.setdefault(bname, para_ordinal)

        # Paragraphs
        for p in body.iter(f"{{{_W_NS}}}p"):
            ppr = p.find(f"{{{_W_NS}}}pPr")
            style_val = ""
            has_outline = False
            if ppr is not None:
                pstyle = ppr.find(f"{{{_W_NS}}}pStyle")
                if pstyle is not None:
                    style_val = str(pstyle.get(f"{{{_W_NS}}}val") or "")
                if ppr.find(f"{{{_W_NS}}}outlineLvl") is not None:
                    has_outline = True
            p_text_chunks: List[str] = []
            for sub in p.iter():
                if sub.tag == f"{{{_W_NS}}}t" and sub.text:
                    p_text_chunks.append(sub.text)
                elif sub.tag in (f"{{{_W_NS}}}br", f"{{{_W_NS}}}cr"):
                    br_type = str(sub.get(f"{{{_W_NS}}}type") or "").lower()
                    if br_type not in {"page", "column"}:
                        p_text_chunks.append("\n")
                        counts["line_break"] += 1
                elif sub.tag == f"{{{_W_NS}}}tab":
                    p_text_chunks.append("\t")
            p_text = "".join(p_text_chunks)
            if p_text.strip():
                text_parts.append(p_text)

            style_l = style_val.lower()
            if (re.match(r"^heading\s*\d+$", style_l) or style_l == "title" or has_outline) and p_text.strip():
                counts["heading"] += 1
            if style_l.startswith("toc") and p_text.strip():
                counts["toc"] += 1
            elif any("toc" in str(instr.text or "").lower().split()[:1] for instr in p.iter(f"{{{_W_NS}}}instrText")):
                counts["toc"] += 1

            if p_text.strip() and (_docx_is_code_paragraph(p, style_val) or _docx_is_indented_code_text(p_text)):
                counts["code_block"] += 1

        # Links (valid rel id or internal bookmark anchor)
        for hl in body.iter(f"{{{_W_NS}}}hyperlink"):
            rid = str(hl.get(f"{{{_R_NS}}}id") or "")
            anchor = str(hl.get(f"{{{_W_NS}}}anchor") or "").strip()
            if rid and rid in rel_targets:
                target, mode = rel_targets[rid]
                target = target.strip()
                counts["link"] += 1
                if mode.lower() == "external" or _is_external_href(target):
                    details.external_links[_normalize_external_url(target)] += 1
                elif target.startswith("#"):
                    frag = unquote(target[1:])
                    if frag in bookmark_to_para:
                        details.internal_links[("para", bookmark_to_para[frag])] += 1
                    else:
                        details.internal_links[("anchor", frag)] += 1
                else:
                    details.internal_links[("rel", target)] += 1
            elif anchor:
                counts["link"] += 1
                if anchor in bookmark_to_para:
                    details.internal_links[("para", bookmark_to_para[anchor])] += 1
                else:
                    details.internal_links[("anchor", anchor)] += 1

        # Footnotes: count body footnoteReference whose definition exists in footnotes.xml
        for fn_ref in body.iter(f"{{{_W_NS}}}footnoteReference"):
            fid = str(fn_ref.get(f"{{{_W_NS}}}id") or "")
            if fid and fid not in {"-1", "0"} and (not valid_fn_ids or fid in valid_fn_ids):
                if valid_fn_ids:
                    counts["footnote"] += 1
        # If footnotes.xml was deleted/emptied, body refs have no definition -> 0 valid footnotes.

        # Images: verify blip/imagedata points to an existing media entry in package
        for blip in body.iter(f"{{{_A_NS}}}blip"):
            rid = str(blip.get(f"{{{_R_NS}}}embed") or blip.get(f"{{{_R_NS}}}link") or "")
            if rid and rid in rel_targets:
                target, mode = rel_targets[rid]
                if mode.lower() == "external":
                    counts["image"] += 1
                    details.images.append(_url_image_fp(target))
                else:
                    media_path = posixpath.normpath(posixpath.join("word", target.lstrip("/")))
                    actual = media_path if media_path in names else (target.lstrip("/") if target.lstrip("/") in names else "")
                    if actual:
                        img_bytes = zf.read(actual)
                        if img_bytes:
                            counts["image"] += 1
                            details.images.append(_bytes_image_fp(img_bytes))
        for vimg in body.iter(f"{{{_V_NS}}}imagedata"):
            rid = str(vimg.get(f"{{{_R_NS}}}id") or "")
            if rid and rid in rel_targets:
                target, mode = rel_targets[rid]
                if mode.lower() == "external":
                    counts["image"] += 1
                    details.images.append(_url_image_fp(target))
                else:
                    media_path = posixpath.normpath(posixpath.join("word", target.lstrip("/")))
                    actual = media_path if media_path in names else (target.lstrip("/") if target.lstrip("/") in names else "")
                    if actual:
                        img_bytes = zf.read(actual)
                        if img_bytes:
                            counts["image"] += 1
                            details.images.append(_bytes_image_fp(img_bytes))
                    else:
                        counts["image"] += 1
                        details.images.append(_url_image_fp(target))

        # Emphasis runs
        for r in body.iter(f"{{{_W_NS}}}r"):
            if not "".join(t.text or "" for t in r.findall(f"{{{_W_NS}}}t")).strip():
                continue
            rpr = r.find(f"{{{_W_NS}}}rPr")
            if rpr is None:
                continue
            for tag_name in ("b", "i", "strike"):
                el = rpr.find(f"{{{_W_NS}}}{tag_name}")
                if el is not None:
                    val = str(el.get(f"{{{_W_NS}}}val") or "1").lower()
                    if val not in {"0", "false", "off"}:
                        counts["emphasis"] += 1

    return counts, "\n".join(text_parts), details


# ---------------------------------------------------------------------------
# EPUB independent counter
# ---------------------------------------------------------------------------

def _tag_local(el: LET._Element) -> str:
    tag = getattr(el, "tag", "")
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1].rsplit(":", 1)[-1].lower()


def _epub_types(el: LET._Element) -> set[str]:
    vals: set[str] = set()
    for k, v in el.attrib.items():
        if k == _EPUB_TYPE_ATTR or k.lower().endswith("type"):
            vals.update(tok.lower() for tok in str(v or "").split())
    return vals


def _unwrap_epub_svg_image(
    book: zipfile.ZipFile,
    svg_path: str,
    svg_bytes: bytes,
    zip_names: set[str],
) -> bytes:
    """If an SVG wraps a single in-package bitmap <image>, return that bitmap's bytes."""
    if b"<svg" not in svg_bytes[:512].lower():
        return svg_bytes
    try:
        root = _xml_parse(svg_bytes)
    except Exception:
        return svg_bytes
    for node in root.iter():
        if _tag_local(node) != "image":
            continue
        href = ""
        for k, v in node.attrib.items():
            if k.lower().endswith("href"):
                href = str(v or "").strip()
                break
        if not href:
            continue
        if href.lower().startswith("data:"):
            raw = _decode_data_uri(href)
            if raw:
                return raw
            continue
        target = posixpath.normpath(posixpath.join(posixpath.dirname(svg_path), unquote(href.split("#")[0])))
        if target in zip_names:
            raw = book.read(target)
            if raw and b"<svg" not in raw[:512].lower():
                return raw
    return svg_bytes


def _count_epub(
    data: bytes,
    *,
    unit_to_raw_ref: Mapping[int, int] | None = None,
    is_exported: bool = False,
) -> Tuple[Dict[str, int], str, _ArtifactDetails]:
    from folith.text_import import _html_paragraphs, _pre_kind, decode_text, epub_item_path, epub_spine_entries, open_epub

    counts = _empty_counts()
    details = _ArtifactDetails()
    text_parts: List[str] = []
    u_map = unit_to_raw_ref or {}

    with open_epub(data) as (book, package_path, package, manifest, spine, encrypted):
        zip_names = set(book.namelist())
        spine_docs: List[Tuple[str, LET._Element]] = []
        ids_by_path: Dict[str, set[str]] = {}
        anchor_to_para: Dict[Tuple[str, str], int] = {}
        doc_para_start: Dict[str, int | None] = {}
        first_unit_id_by_path: Dict[str, int] = {}
        para_offset = 0

        for _item, path, content in epub_spine_entries(book, package_path, manifest, spine, encrypted):
            if content is None:
                continue
            raw_bytes = content.encode("utf-8") if isinstance(content, str) else content
            text_content = content if isinstance(content, str) else decode_text(content)
            anchors: Dict[str, int] = {}
            try:
                chapter_paras, _ = _html_paragraphs(text_content, anchors=anchors)
            except Exception:
                chapter_paras = []
            doc_para_start[path] = para_offset if chapter_paras else None
            for aid, local_idx in anchors.items():
                anchor_to_para[(path, aid)] = para_offset + local_idx
            para_offset += len(chapter_paras)

            try:
                root = _xml_parse(raw_bytes)
            except Exception:
                from lxml import html as LHTML
                root = LHTML.fromstring(raw_bytes)
            spine_docs.append((path, root))
            doc_ids: set[str] = set()
            for el in root.iter():
                eid = str(el.get("id") or el.get("name") or "").strip()
                if eid:
                    doc_ids.add(eid)
                    if path not in first_unit_id_by_path:
                        m_unit = _UNIT_ID_RE.match(eid)
                        if m_unit:
                            first_unit_id_by_path[path] = int(m_unit.group(1))
            ids_by_path[path] = doc_ids

        # TOC presence (nav.xhtml or toc.ncx)
        toc_entries = 0
        for item in manifest.values():
            props = set(str(item.get("properties") or "").split())
            if "nav" in props:
                nav_path = epub_item_path(package_path, item.get("href", ""))
                if nav_path in zip_names:
                    try:
                        nav_root = _xml_parse(book.read(nav_path))
                        for nav in nav_root.iter():
                            if _tag_local(nav) == "nav" and "toc" in _epub_types(nav):
                                toc_entries = sum(1 for el in nav.iter() if _tag_local(el) == "a" and el.get("href"))
                                break
                    except Exception:
                        pass
                break
        if toc_entries == 0:
            for item in manifest.values():
                if item.get("media-type") == "application/x-dtbncx+xml":
                    ncx_path = epub_item_path(package_path, item.get("href", ""))
                    if ncx_path in zip_names:
                        try:
                            ncx_root = _xml_parse(book.read(ncx_path))
                            toc_entries = sum(1 for el in ncx_root.iter() if _tag_local(el) == "navpoint")
                        except Exception:
                            pass
                    break
        counts["toc"] = 1 if toc_entries > 0 else 0

        noteref_valid = 0
        footnote_asides = 0

        for path, root in spine_docs:
            body = next((el for el in root.iter() if _tag_local(el) == "body"), root)
            body_text = " ".join("".join(body.itertext()).split())
            if body_text:
                text_parts.append(body_text)

            for el in body.iter():
                local = _tag_local(el)
                if local in {"h1", "h2", "h3", "h4", "h5", "h6"}:
                    if "".join(el.itertext()).strip():
                        counts["heading"] += 1
                elif local == "pre":
                    if _pre_kind(el) == "code" and "".join(el.itertext()).strip():
                        counts["code_block"] += 1
                elif local == "table":
                    counts["table"] += 1
                elif local in {"em", "i", "strong", "b", "del", "s"}:
                    if "".join(el.itertext()).strip():
                        counts["emphasis"] += 1
                elif local == "br":
                    counts["line_break"] += 1
                elif local == "img":
                    src = str(el.get("src") or "").strip()
                    if src.lower().startswith("data:"):
                        raw = _decode_data_uri(src)
                        if raw:
                            counts["image"] += 1
                            details.images.append(_bytes_image_fp(raw))
                    elif src:
                        target = posixpath.normpath(posixpath.join(posixpath.dirname(path), unquote(src.split("#")[0])))
                        if target in zip_names:
                            img_bytes = book.read(target)
                            if len(img_bytes) > 0:
                                img_bytes = _unwrap_epub_svg_image(book, target, img_bytes, zip_names)
                                counts["image"] += 1
                                details.images.append(_bytes_image_fp(img_bytes))
                elif local == "aside":
                    classes = {c.lower() for c in str(el.get("class") or "").split()}
                    et = _epub_types(el)
                    role = str(el.get("role") or "").lower()
                    if "footnote" in et or "endnote" in et or "footnote" in classes or role == "doc-footnote":
                        if "".join(el.itertext()).strip():
                            footnote_asides += 1
                elif local == "a":
                    href = str(el.get("href") or "").strip()
                    if not href:
                        continue
                    classes = {c.lower() for c in str(el.get("class") or "").split()}
                    et = _epub_types(el)
                    role = str(el.get("role") or "").lower()
                    is_noteref = "noteref" in et or "noteref" in classes or role == "doc-noteref"
                    is_backlink = "backlink" in et or "footnote-backlink" in classes or role == "doc-backlink"
                    parts = _safe_urlsplit(href)
                    if _is_external_href(href):
                        if not is_noteref and not is_backlink:
                            counts["link"] += 1
                            details.external_links[_normalize_external_url(href)] += 1
                    elif parts is not None and not parts.scheme and not parts.netloc and not href.startswith("//"):
                        target_path = (
                            posixpath.normpath(posixpath.join(posixpath.dirname(path), unquote(parts.path)))
                            if parts.path else path
                        )
                        frag = unquote(parts.fragment)
                        target_ok = target_path in ids_by_path and (not frag or frag in ids_by_path[target_path])
                        if target_ok:
                            if is_noteref:
                                noteref_valid += 1
                            elif not is_backlink:
                                counts["link"] += 1
                                resolved_para: int | None = None
                                if is_exported and frag:
                                    m_unit = _UNIT_ID_RE.match(frag)
                                    if m_unit:
                                        u_idx = int(m_unit.group(1))
                                        resolved_para = u_map.get(u_idx, u_idx)
                                if resolved_para is None and is_exported and not frag and target_path in first_unit_id_by_path:
                                    u_idx = first_unit_id_by_path[target_path]
                                    resolved_para = u_map.get(u_idx, u_idx)
                                if resolved_para is None and frag and (target_path, frag) in anchor_to_para:
                                    p_idx = anchor_to_para[(target_path, frag)]
                                    resolved_para = u_map.get(p_idx, p_idx) if is_exported else p_idx
                                if resolved_para is None and not frag and doc_para_start.get(target_path) is not None:
                                    p_idx = int(doc_para_start[target_path])  # type: ignore[arg-type]
                                    resolved_para = u_map.get(p_idx, p_idx) if is_exported else p_idx
                                if resolved_para is not None:
                                    details.internal_links[("para", resolved_para)] += 1
                                else:
                                    details.internal_links[("unresolved", target_path, frag)] += 1

        if noteref_valid > 0 and footnote_asides > 0:
            counts["footnote"] = min(noteref_valid, footnote_asides)
        else:
            counts["footnote"] = noteref_valid or footnote_asides

    return counts, "\n".join(text_parts), details


# ---------------------------------------------------------------------------
# Markdown independent counter
# ---------------------------------------------------------------------------

def _count_markdown(data: bytes) -> Tuple[Dict[str, int], str, _ArtifactDetails]:
    from folith.markdown_export import _front_matter_span
    from folith.text_import import decode_text

    text = decode_text(data)
    fm_span = _front_matter_span(text)
    if fm_span is not None:
        body = "".join(text.splitlines(keepends=True)[fm_span[1] :])
    else:
        body = text
    counts = _empty_counts()
    details = _ArtifactDetails()
    tokens = _MD_PARSER.parse(body)
    plain_parts: List[str] = []
    fn_defs: set[str] = set()
    fn_refs_all: List[str] = []

    for tok in tokens:
        if tok.type == "heading_open":
            counts["heading"] += 1
        elif tok.type in {"fence", "code_block"}:
            if str(tok.content or "").strip():
                counts["code_block"] += 1
        elif tok.type == "table_open":
            counts["table"] += 1
        elif tok.type == "inline":
            at_line_start = True
            for ch in getattr(tok, "children", None) or ():
                if ch.type == "link_open":
                    at_line_start = False
                    counts["link"] += 1
                    href = str(ch.attrGet("href") or "").strip()
                    if href:
                        if _is_external_href(href):
                            details.external_links[_normalize_external_url(href)] += 1
                        else:
                            details.internal_links[("md", href)] += 1
                    else:
                        details.internal_links[("md", "")] += 1
                elif ch.type == "image":
                    at_line_start = False
                    counts["image"] += 1
                    src = str(ch.attrGet("src") or "").strip()
                    if src.lower().startswith("data:"):
                        raw = _decode_data_uri(src)
                        if raw:
                            details.images.append(_bytes_image_fp(raw))
                        else:
                            details.images.append(_url_image_fp(src))
                    else:
                        details.images.append(_url_image_fp(src))
                elif ch.type in {"strong_open", "em_open", "s_open"}:
                    at_line_start = False
                    counts["emphasis"] += 1
                elif ch.type == "html_inline":
                    at_line_start = False
                    counts["emphasis"] += len(_MD_HTML_EMPH_RE.findall(str(ch.content or "")))
                elif ch.type == "hardbreak":
                    counts["line_break"] += 1
                    at_line_start = True
                elif ch.type == "softbreak":
                    at_line_start = True
                elif ch.type == "text":
                    content = str(ch.content or "")
                    plain_parts.append(content)
                    if at_line_start:
                        m_def = _MD_FN_DEF_RE.match(content)
                        if m_def:
                            fn_defs.add(m_def.group(1))
                            fn_refs_all.extend(_MD_FN_REF_RE.findall(content[m_def.end() :]))
                        else:
                            fn_refs_all.extend(_MD_FN_REF_RE.findall(content))
                        at_line_start = False
                    else:
                        fn_refs_all.extend(_MD_FN_REF_RE.findall(content))
                elif ch.type == "code_inline":
                    at_line_start = False
                    plain_parts.append(str(ch.content or ""))
                else:
                    at_line_start = False

    counts["footnote"] = sum(1 for lbl in fn_refs_all if lbl in fn_defs)

    return counts, " ".join(plain_parts), details


# ---------------------------------------------------------------------------
# TXT independent counter
# ---------------------------------------------------------------------------

def _count_txt(data: bytes) -> Tuple[Dict[str, int], str, _ArtifactDetails]:
    from folith.text_import import _extract_txt_paragraphs, decode_text

    text = decode_text(data)
    counts = _empty_counts()
    details = _ArtifactDetails()
    paras = _extract_txt_paragraphs(text)
    fn_defs: set[str] = set()
    body_paras: List[str] = []
    for p in paras:
        m = _TXT_FN_DEF_RE.match(p)
        if m:
            fn_defs.add(m.group(1))
        else:
            body_paras.append(p)
        urls = _URL_RE.findall(p)
        counts["link"] += len(urls)
        for u in urls:
            details.external_links[_normalize_external_url(u)] += 1
        lines = [line for line in p.split("\n") if line.strip()]
        if len(lines) >= 2 and all(line.startswith(("  ", "\t")) for line in lines):
            counts["code_block"] += 1
        counts["line_break"] += p.count("\n")

    if fn_defs:
        fn_refs = 0
        for bp in body_paras:
            for m in _TXT_FN_REF_RE.finditer(bp):
                if m.group(1) in fn_defs:
                    fn_refs += 1
        counts["footnote"] = fn_refs

    return counts, "\n".join(paras), details


def _count_txt_exported_in_docx(data: bytes) -> Tuple[Dict[str, int], str, _ArtifactDetails]:
    """Count TXT-level structures inside a rebuilt translation.docx."""
    counts = _empty_counts()
    details = _ArtifactDetails()
    text_parts: List[str] = []
    fn_defs: set[str] = set()
    body_paras: List[str] = []
    with zipfile.ZipFile(io.BytesIO(data), "r") as zf:
        if "word/document.xml" not in zf.namelist():
            raise ValueError("missing_document_xml")
        doc = _xml_parse(zf.read("word/document.xml"))
        body = doc.find(f"{{{_W_NS}}}body")
        if body is None:
            return counts, "", details
        for p in body.iter(f"{{{_W_NS}}}p"):
            chunks: List[str] = []
            for sub in p.iter():
                if sub.tag == f"{{{_W_NS}}}t" and sub.text:
                    chunks.append(sub.text)
                elif sub.tag in (f"{{{_W_NS}}}br", f"{{{_W_NS}}}cr"):
                    br_type = str(sub.get(f"{{{_W_NS}}}type") or "").lower()
                    if br_type not in {"page", "column"}:
                        chunks.append("\n")
                elif sub.tag == f"{{{_W_NS}}}tab":
                    chunks.append("\t")
            p_text = "".join(chunks)
            if not p_text.strip():
                continue
            text_parts.append(p_text)
            m = _TXT_FN_DEF_RE.match(p_text)
            if m:
                fn_defs.add(m.group(1))
            else:
                body_paras.append(p_text)
            urls = _URL_RE.findall(p_text)
            counts["link"] += len(urls)
            for u in urls:
                details.external_links[_normalize_external_url(u)] += 1
            lines = [line for line in p_text.split("\n") if line.strip()]
            if len(lines) >= 2 and all(line.startswith(("  ", "\t")) for line in lines):
                counts["code_block"] += 1
            counts["line_break"] += p_text.count("\n")

    if fn_defs:
        fn_refs = 0
        for bp in body_paras:
            for m in _TXT_FN_REF_RE.finditer(bp):
                if m.group(1) in fn_defs:
                    fn_refs += 1
        counts["footnote"] = fn_refs
    return counts, "\n".join(text_parts), details


def _count_artifact(
    fmt: str,
    data: bytes,
    *,
    source_format: str = "",
    unit_to_raw_ref: Mapping[int, int] | None = None,
    is_exported: bool = False,
) -> Tuple[Dict[str, int], str, _ArtifactDetails]:
    if fmt == "docx":
        if source_format == "txt":
            return _count_txt_exported_in_docx(data)
        return _count_docx(data)
    if fmt == "epub":
        return _count_epub(data, unit_to_raw_ref=unit_to_raw_ref, is_exported=is_exported)
    if fmt == "markdown":
        return _count_markdown(data)
    if fmt == "txt":
        return _count_txt(data)
    raise ValueError(f"unsupported_format:{fmt}")


# ---------------------------------------------------------------------------
# Exporter self-report extraction (for discrepancy checks only)
# ---------------------------------------------------------------------------

def _reported_counts_from_exporter(
    fmt: str,
    report: Mapping[str, Any] | None,
) -> Dict[str, int]:
    if not isinstance(report, Mapping):
        return {}
    out: Dict[str, int] = {}
    if fmt == "epub":
        if "image_reference_count" in report:
            out["image"] = int(report.get("image_reference_count") or 0)
        if "footnote_ref_count" in report:
            out["footnote"] = int(report.get("footnote_ref_count") or 0)
        if "inline_link_count" in report:
            out["link"] = int(report.get("inline_link_count") or 0) + int(report.get("linked_toc_count") or 0)
    elif fmt == "markdown":
        if "fenced_code_blocks" in report:
            out["code_block"] = int(report.get("fenced_code_blocks") or 0)
    return out


def _inferred_kinds_from_report(
    fmt: str,
    report: Mapping[str, Any] | None,
) -> set[str]:
    if not isinstance(report, Mapping):
        return set()
    pending_kinds: set[str] = set()
    if fmt == "docx":
        for item in report.get("inferred_placements") or ():
            if not isinstance(item, Mapping):
                continue
            if item.get("kind") == "hyperlink" and item.get("placement") == "appended_at_end":
                pending_kinds.add("link")
            elif item.get("kind") == "footnoteReference":
                pending_kinds.add("footnote")
    elif fmt == "epub":
        if int(report.get("inline_link_inferred_count") or 0) > 0:
            pending_kinds.add("link")
        if int(report.get("footnote_ref_appended_count") or 0) > 0:
            pending_kinds.add("footnote")
        if int(report.get("inline_emphasis_fallback_count") or 0) > 0:
            pending_kinds.add("emphasis")
    elif fmt == "markdown":
        if int(report.get("dropped_style_count") or 0) > 0:
            pending_kinds.add("emphasis")
        if int(report.get("appended_link_count") or 0) > 0:
            pending_kinds.add("link")
        if int(report.get("dropped_hardbreak_count") or 0) > 0:
            pending_kinds.add("line_break")
    return pending_kinds


def _unsupported_kinds_from_state(
    state: Mapping[str, Any] | None,
    exporter_report: Mapping[str, Any] | None,
    *,
    exported_format: str = "",
) -> set[str]:
    kinds: set[str] = set()
    ext_rep = (state or {}).get("extraction_report") if isinstance(state, Mapping) else None
    if isinstance(ext_rep, Mapping):
        for item in ext_rep.get("unsupported") or ():
            if not isinstance(item, Mapping) or not int(item.get("count") or 0):
                continue
            raw_k = str(item.get("kind") or "").lower()
            # Markdown images are carried verbatim in translation.md; only report
            # them unsupported when exporting to a non-Markdown format.
            if raw_k == "image" and exported_format != "markdown":
                kinds.add("image")
            elif raw_k == "code" and exported_format not in {"markdown", "epub"}:
                kinds.add("code_block")
            elif raw_k == "table":
                kinds.add("table")
    if isinstance(exporter_report, Mapping):
        if int(exporter_report.get("skipped_image_count") or 0) > 0:
            kinds.add("image")
        for item in exporter_report.get("rejected") or ():
            if isinstance(item, Mapping):
                raw_k = str(item.get("kind") or "").lower()
                if "table" in raw_k:
                    kinds.add("table")
    return kinds


def _locked_kinds_from_state(
    state: Mapping[str, Any] | None,
    exporter_report: Mapping[str, Any] | None,
) -> set[str]:
    kinds: set[str] = set()
    if isinstance(state, Mapping):
        raw_locked = state.get("locked_structure_kinds")
        if isinstance(raw_locked, (list, tuple, set)):
            for item in raw_locked:
                k = str(item or "").strip().lower()
                if k in STRUCTURE_KINDS:
                    kinds.add(k)
    if isinstance(exporter_report, Mapping):
        for item in exporter_report.get("locked_structures") or ():
            k = str(item or "").strip().lower()
            if k in STRUCTURE_KINDS:
                kinds.add(k)
    return kinds


def _check_translated_content(
    state: Mapping[str, Any] | None,
    exported_text: str,
) -> Tuple[bool, int, int]:
    """Verify non-empty translated targets were actually written into the output."""
    if not isinstance(state, Mapping):
        return bool(exported_text.strip()), 0, 0
    pairs = state.get("pairs") or []
    if not isinstance(pairs, list) or not pairs:
        return bool(exported_text.strip()), 0, 0

    non_empty_targets = [
        str(p.get("target") or "").strip()
        for p in pairs
        if isinstance(p, Mapping) and str(p.get("target") or "").strip()
    ]
    if not non_empty_targets:
        return False, 0, len(pairs)

    norm_exported = " ".join(exported_text.split())
    if not norm_exported:
        return False, 0, len(non_empty_targets)

    # Check whether translated targets appear in exported text (sample up to 20
    # distinct non-empty targets with >= 2 chars to keep check O(1) and robust).
    candidates = [t for t in non_empty_targets if len(t) >= 2]
    if not candidates:
        candidates = non_empty_targets
    step = max(1, len(candidates) // 20)
    sampled = candidates[::step][:20]
    matched = 0
    for target in sampled:
        norm_t = " ".join(target.split())
        if norm_t in norm_exported:
            matched += 1
            continue
        # Handle multi-line / inline-formatted paragraphs by checking first 24 non-ws chars
        compact_t = re.sub(r"\s+", "", norm_t)[:24]
        compact_e = re.sub(r"\s+", "", norm_exported)
        if compact_t and compact_t in compact_e:
            matched += 1
    return matched > 0, matched, len(sampled)


def _compact_text(text: str) -> str:
    return re.sub(r"\s+", "", str(text or ""))


def _target_matches_text(target: str, norm_text: str, compact_text: str) -> bool:
    norm_t = " ".join(str(target or "").split())
    if not norm_t:
        return False
    if norm_t in norm_text:
        return True
    compact_t = _compact_text(norm_t)
    if not compact_t:
        return False
    probe = compact_t[:24] if len(compact_t) > 24 else compact_t
    return probe in compact_text


def _pair_page_indexes(pair: Mapping[str, Any], src_page_count: int) -> List[int]:
    pages: List[int] = []
    for span in pair.get("source_spans") or ():
        if not isinstance(span, Mapping):
            continue
        p_idx: int | None = None
        pid = span.get("page_id")
        if isinstance(pid, str) and pid.lower().startswith("p") and pid[1:].isdigit():
            p_idx = int(pid[1:]) - 1
        elif isinstance(span.get("page"), int) and not isinstance(span.get("page"), bool):
            p_idx = int(span["page"]) - 1
        elif isinstance(span.get("page_index"), int) and not isinstance(span.get("page_index"), bool):
            p_idx = int(span["page_index"])
        if p_idx is not None and 0 <= p_idx < src_page_count and p_idx not in pages:
            pages.append(p_idx)
    return pages


def _inspect_pdf_delivery_fidelity(
    state: Mapping[str, Any] | None,
    source_bytes: bytes,
    exported_bytes: bytes,
) -> Dict[str, Any]:
    """Read-only page-level translation delivery verification for PDF -> PDF."""
    import pymupdf as fitz

    try:
        with fitz.open(stream=source_bytes, filetype="pdf") as src_doc:
            src_page_texts = [page.get_text("text") or "" for page in src_doc]
    except Exception:
        return {
            "status": "corrupt_source",
            "checked": False,
            "ok": False,
            "source_format": "pdf",
            "exported_format": "pdf",
            "has_translated_content": False,
            "summary": {s: 0 for s in ROW_STATUSES},
            "rows": [],
            "report_discrepancies": [],
        }

    if not src_page_texts:
        return {
            "status": "corrupt_source",
            "checked": False,
            "ok": False,
            "source_format": "pdf",
            "exported_format": "pdf",
            "has_translated_content": False,
            "summary": {s: 0 for s in ROW_STATUSES},
            "rows": [],
            "report_discrepancies": [],
        }

    try:
        with fitz.open(stream=exported_bytes, filetype="pdf") as exp_doc:
            exp_page_texts = [page.get_text("text") or "" for page in exp_doc]
    except Exception:
        return {
            "status": "corrupt_output",
            "checked": False,
            "ok": False,
            "source_format": "pdf",
            "exported_format": "pdf",
            "has_translated_content": False,
            "summary": {s: 0 for s in ROW_STATUSES},
            "rows": [],
            "report_discrepancies": [],
        }

    if not exp_page_texts:
        return {
            "status": "corrupt_output",
            "checked": False,
            "ok": False,
            "source_format": "pdf",
            "exported_format": "pdf",
            "has_translated_content": False,
            "summary": {s: 0 for s in ROW_STATUSES},
            "rows": [],
            "report_discrepancies": [],
        }

    src_count = len(src_page_texts)
    exp_count = len(exp_page_texts)
    page_count_match = src_count == exp_count

    # Exported PDF with no readable text layer on any page cannot be verified -> not_checked, ok=False
    if all(not txt.strip() for txt in exp_page_texts):
        return {
            "status": "not_checked",
            "reason": "no_text_layer",
            "checked": False,
            "ok": False,
            "source_format": "pdf",
            "exported_format": "pdf",
            "has_translated_content": False,
            "summary": {s: 0 for s in ROW_STATUSES},
            "rows": [],
            "report_discrepancies": [],
            "pdf_pages": {
                "source_page_count": src_count,
                "exported_page_count": exp_count,
                "page_count_match": page_count_match,
                "written_pages": 0,
                "unwritten_pages": 0,
                "no_text_layer_pages": exp_count,
                "pages": [
                    {"page": idx + 1, "status": "no_text_layer"}
                    for idx in range(exp_count)
                ],
            },
        }

    # Build per-page expected target list from state["pairs"] (via source_spans or source-page match)
    src_norms = [" ".join(t.split()) for t in src_page_texts]
    src_compacts = [_compact_text(t) for t in src_norms]
    pairs = (state.get("pairs") or []) if isinstance(state, Mapping) else []
    changed_by_page: Dict[int, List[str]] = collections.defaultdict(list)
    targets_by_page: Dict[int, List[str]] = collections.defaultdict(list)
    changed_all_targets: List[str] = []
    all_targets: List[str] = []

    for pair in pairs:
        if not isinstance(pair, Mapping):
            continue
        tgt = str(pair.get("target") or "").strip()
        src = str(pair.get("source") or "").strip()
        if not tgt:
            continue
        is_changed = _compact_text(tgt) != _compact_text(src)
        all_targets.append(tgt)
        if is_changed:
            changed_all_targets.append(tgt)
        p_idxs = _pair_page_indexes(pair, src_count)
        if not p_idxs and src:
            for p_i in range(src_count):
                if _target_matches_text(src, src_norms[p_i], src_compacts[p_i]):
                    p_idxs.append(p_i)
                    break
        for p_i in p_idxs:
            targets_by_page[p_i].append(tgt)
            if is_changed:
                changed_by_page[p_i].append(tgt)

    # Sample up to 20 targets overall for aggregate translated-content check
    # (prefer targets that actually differ from source so an unchanged source copy cannot pass)
    full_exp_text = "\n".join(exp_page_texts)
    if changed_all_targets:
        probe_state: Mapping[str, Any] = {
            "pairs": [{"target": t} for t in changed_all_targets]
        }
    else:
        probe_state = state if isinstance(state, Mapping) else {}
    has_translated, matched_targets, sampled_targets = _check_translated_content(
        probe_state, full_exp_text
    )

    page_rows: List[Dict[str, Any]] = []
    written_pages = 0
    unwritten_pages = 0
    no_text_layer_pages = 0

    for p_idx, raw_text in enumerate(exp_page_texts):
        if not raw_text.strip():
            no_text_layer_pages += 1
            page_rows.append({"page": p_idx + 1, "status": "no_text_layer"})
            continue

        norm_p = " ".join(raw_text.split())
        compact_p = _compact_text(norm_p)
        expected_on_page = changed_by_page.get(p_idx) or targets_by_page.get(p_idx)
        candidates = (
            expected_on_page
            if expected_on_page
            else (changed_all_targets if changed_all_targets else all_targets)
        )

        if not candidates:
            unwritten_pages += 1
            page_rows.append({"page": p_idx + 1, "status": "unwritten"})
            continue

        step = max(1, len(candidates) // 10)
        sampled = candidates[::step][:10]
        found = any(_target_matches_text(t, norm_p, compact_p) for t in sampled)
        if found:
            written_pages += 1
            page_rows.append({"page": p_idx + 1, "status": "written"})
        else:
            unwritten_pages += 1
            page_rows.append({"page": p_idx + 1, "status": "unwritten"})

    all_pages_written = (
        page_count_match
        and written_pages == exp_count
        and unwritten_pages == 0
        and no_text_layer_pages == 0
    )
    ok = bool(has_translated and all_pages_written)
    top_status = "checked" if has_translated else "missing_translation"

    return {
        "status": top_status,
        "checked": True,
        "ok": ok,
        "source_format": "pdf",
        "exported_format": "pdf",
        "has_translated_content": has_translated,
        "translated_sample_matched": matched_targets,
        "translated_sample_total": sampled_targets,
        "summary": {s: 0 for s in ROW_STATUSES},
        "rows": [],
        "report_discrepancies": [],
        "pdf_pages": {
            "source_page_count": src_count,
            "exported_page_count": exp_count,
            "page_count_match": page_count_match,
            "written_pages": written_pages,
            "unwritten_pages": unwritten_pages,
            "no_text_layer_pages": no_text_layer_pages,
            "pages": page_rows,
        },
    }


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def inspect_delivery_fidelity(
    state: Mapping[str, Any] | None,
    source_bytes: bytes | None,
    exported_bytes: bytes | None,
    *,
    source_filename: str = "",
    exported_filename: str = "",
    exporter_report: Mapping[str, Any] | None = None,
) -> Dict[str, Any]:
    """Inspect structural fidelity of an exported deliverable (read-only).

    Returns a JSON-serializable dict containing only stable ASCII codes,
    integers, and booleans (no Chinese text, no paths, no document body text).
    """
    fname = source_filename or str((state or {}).get("filename") or "")
    src_fmt = detect_format(fname, source_bytes)

    if src_fmt not in SUPPORTED_FORMATS:
        return {
            "status": "not_checked",
            "checked": False,
            "ok": False,
            "source_format": src_fmt,
            "exported_format": detect_format(exported_filename, exported_bytes),
            "has_translated_content": False,
            "summary": {s: 0 for s in ROW_STATUSES},
            "rows": [],
            "report_discrepancies": [],
        }

    if not source_bytes:
        return {
            "status": "missing_source",
            "checked": False,
            "ok": False,
            "source_format": src_fmt,
            "exported_format": detect_format(exported_filename, exported_bytes),
            "has_translated_content": False,
            "summary": {s: 0 for s in ROW_STATUSES},
            "rows": [],
            "report_discrepancies": [],
        }

    if not exported_bytes:
        return {
            "status": "missing_output",
            "checked": False,
            "ok": False,
            "source_format": src_fmt,
            "exported_format": detect_format(exported_filename, None),
            "has_translated_content": False,
            "summary": {s: 0 for s in ROW_STATUSES},
            "rows": [],
            "report_discrepancies": [],
        }

    exp_fmt = detect_format(exported_filename, exported_bytes)
    if exp_fmt == "unknown":
        exp_fmt = src_fmt

    if src_fmt == "pdf":
        if exp_fmt != "pdf":
            return {
                "status": "not_checked",
                "checked": False,
                "ok": False,
                "source_format": src_fmt,
                "exported_format": exp_fmt,
                "has_translated_content": False,
                "summary": {s: 0 for s in ROW_STATUSES},
                "rows": [],
                "report_discrepancies": [],
            }
        return _inspect_pdf_delivery_fidelity(state, source_bytes, exported_bytes)

    if src_fmt in TABULAR_FORMATS:
        if exp_fmt != src_fmt:
            return {
                "status": "not_checked",
                "reason": "format_mismatch",
                "checked": False,
                "ok": False,
                "source_format": src_fmt,
                "exported_format": exp_fmt,
                "has_translated_content": False,
                "summary": {s: 0 for s in ROW_STATUSES},
                "rows": [],
                "report_discrepancies": [],
            }
        from folith.tabular.fidelity import inspect_tabular_delivery_fidelity  # noqa: PLC0415

        return inspect_tabular_delivery_fidelity(
            state,
            source_bytes,
            exported_bytes,
            fmt=src_fmt,
            source_filename=fname,
            exported_filename=exported_filename,
            exporter_report=exporter_report,
        )

    unit_to_raw_ref = _build_unit_to_raw_ref_map(state)

    try:
        source_counts, _src_text, source_details = _count_artifact(src_fmt, source_bytes)
    except Exception:
        return {
            "status": "corrupt_source",
            "checked": False,
            "ok": False,
            "source_format": src_fmt,
            "exported_format": exp_fmt,
            "has_translated_content": False,
            "summary": {s: 0 for s in ROW_STATUSES},
            "rows": [],
            "report_discrepancies": [],
        }

    try:
        exported_counts, exported_text, exported_details = _count_artifact(
            exp_fmt,
            exported_bytes,
            source_format=src_fmt,
            unit_to_raw_ref=unit_to_raw_ref,
            is_exported=True,
        )
    except Exception:
        return {
            "status": "corrupt_output",
            "checked": False,
            "ok": False,
            "source_format": src_fmt,
            "exported_format": exp_fmt,
            "has_translated_content": False,
            "summary": {s: 0 for s in ROW_STATUSES},
            "rows": [],
            "report_discrepancies": [],
        }

    has_translated, matched_targets, sampled_targets = _check_translated_content(
        state, exported_text
    )
    reported_counts = _reported_counts_from_exporter(exp_fmt, exporter_report)
    inferred_kinds = _inferred_kinds_from_report(exp_fmt, exporter_report)
    unsupported_kinds = _unsupported_kinds_from_state(
        state, exporter_report, exported_format=exp_fmt
    )
    locked_kinds = _locked_kinds_from_state(state, exporter_report)

    link_matched = min(
        int(source_counts.get("link", 0)),
        int(exported_counts.get("link", 0)),
        _match_links(source_details, exported_details),
    )
    image_matched = min(
        int(source_counts.get("image", 0)),
        int(exported_counts.get("image", 0)),
        _match_images(source_details.images, exported_details.images),
    )
    identity_matched: Dict[str, int] = {
        "link": link_matched,
        "image": image_matched,
    }

    rows: List[Dict[str, Any]] = []
    discrepancies: List[Dict[str, Any]] = []
    summary: Dict[str, int] = {s: 0 for s in ROW_STATUSES}

    for kind in STRUCTURE_KINDS:
        src_n = int(source_counts.get(kind, 0))
        exp_n = int(exported_counts.get(kind, 0))
        delta = exp_n - src_n
        has_identity_check = kind in identity_matched
        matched_n = identity_matched[kind] if has_identity_check else min(src_n, exp_n)
        mismatched_n = max(0, min(src_n, exp_n) - matched_n) if has_identity_check else 0

        if src_n == 0:
            row_status = "preserved"
        elif has_identity_check and matched_n < src_n:
            row_status = "unsupported" if (exp_n < src_n and kind in unsupported_kinds) else "pending"
        elif exp_n < src_n:
            row_status = "unsupported" if kind in unsupported_kinds else "pending"
        elif kind in inferred_kinds:
            row_status = "pending"
        elif kind in locked_kinds:
            row_status = "locked"
        else:
            row_status = "preserved"

        summary[row_status] += 1
        row: Dict[str, Any] = {
            "kind": kind,
            "source_count": src_n,
            "exported_count": exp_n,
            "delta": delta,
            "status": row_status,
        }
        if has_identity_check:
            row["matched_count"] = matched_n
            row["mismatched_count"] = mismatched_n
        if kind in reported_counts:
            rep_n = int(reported_counts[kind])
            row["reported_count"] = rep_n
            if rep_n != exp_n:
                row["report_mismatch"] = True
                discrepancies.append({
                    "kind": kind,
                    "reported_count": rep_n,
                    "counted_count": exp_n,
                })
        rows.append(row)

    has_loss = any(
        row["status"] in {"pending", "unsupported"} and row["source_count"] > 0
        for row in rows
    )
    ok = bool(has_translated and not has_loss and not discrepancies)
    top_status = "checked" if has_translated else "missing_translation"

    return {
        "status": top_status,
        "checked": True,
        "ok": ok,
        "source_format": src_fmt,
        "exported_format": exp_fmt,
        "has_translated_content": has_translated,
        "translated_sample_matched": matched_targets,
        "translated_sample_total": sampled_targets,
        "summary": summary,
        "rows": rows,
        "report_discrepancies": discrepancies,
    }


__all__ = [
    "ROW_STATUSES",
    "STRUCTURE_KINDS",
    "SUPPORTED_FORMATS",
    "detect_format",
    "inspect_delivery_fidelity",
]
