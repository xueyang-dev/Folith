"""PDF visual preview and segment source provenance tracking.

Provides fast, high-fidelity PDF page rendering with text highlight bounding
boxes using PyMuPDF (fitz), allowing translators and reviewers to visually
trace any segment or quality-gate issue back to its exact location on the
original PDF page.
"""
from __future__ import annotations

import collections
import re
import threading
from typing import Any, Dict, List, Optional, Sequence, Tuple

try:
    import pymupdf as fitz
except ImportError:  # pragma: no cover
    fitz = None

import core
from folith.ocr_cache import OCRPageCache


# Cache rendered page images in memory (LRU).  The key is
# ``(job_id, source_signature, page_index, dpi)``: highlights are **not** part
# of it, so changing the selected segment reuses the same base raster (#831).
#
# One lock covers every preview cache and its metrics: the current-page pool
# and the neighbour-warm pool call this module from two threads, so
# ``get -> move_to_end -> insert/evict`` must be atomic (#831 r2 / B2).
_PREVIEW_LOCK = threading.RLock()
_IMAGE_CACHE_MAX_ENTRIES = 128
#: 150-dpi scans are large; entries alone used to allow hundreds of MB (#831 r2).
_IMAGE_CACHE_MAX_BYTES = 64 * 1024 * 1024
_IMAGE_CACHE_BYTES = 0
_IMAGE_CACHE: collections.OrderedDict[Tuple[Any, ...], Tuple[bytes, float, float, int]] = \
    collections.OrderedDict()
_IMAGE_CACHE_METRICS: Dict[str, int] = {"hits": 0, "misses": 0}

# Cache page counts and segment locations by source signature so a re-imported
# source invalidates them without leaking old pages into the new document.
_PAGE_COUNT_CACHE_MAX = 128
_PAGE_COUNT_CACHE: "collections.OrderedDict[Tuple[Any, ...], int]" = collections.OrderedDict()
_SEGMENT_PAGE_CACHE_MAX = 512


def _image_cache_put(key: Tuple[Any, ...], value: Tuple[bytes, float, float, int]) -> None:
    global _IMAGE_CACHE_BYTES
    with _PREVIEW_LOCK:
        previous = _IMAGE_CACHE.pop(key, None)
        if previous is not None:
            _IMAGE_CACHE_BYTES -= len(previous[0])
        _IMAGE_CACHE[key] = value
        _IMAGE_CACHE_BYTES += len(value[0])
        while _IMAGE_CACHE and (len(_IMAGE_CACHE) > _IMAGE_CACHE_MAX_ENTRIES
                                or _IMAGE_CACHE_BYTES > _IMAGE_CACHE_MAX_BYTES):
            _old_key, old = _IMAGE_CACHE.popitem(last=False)
            _IMAGE_CACHE_BYTES -= len(old[0])


def _image_cache_get(key: Tuple[Any, ...]):
    with _PREVIEW_LOCK:
        value = _IMAGE_CACHE.get(key)
        if value is not None:
            _IMAGE_CACHE.move_to_end(key)
        return value


def prune_stale_source_caches(job_id: str) -> None:
    """Drop caches for a replaced source; keep only the current signature.

    Re-imports create a new signature, so old entries can never be hit again;
    without this they stayed in memory until a test called the clear helper.
    """
    global _IMAGE_CACHE_BYTES
    if not job_id:
        return
    current = source_signature(job_id)
    with _PREVIEW_LOCK:
        for cache in (_IMAGE_CACHE, _PAGE_COUNT_CACHE, _SEGMENT_PAGE_CACHE):
            stale = [key for key in cache
                     if key and key[0] == job_id and key[1] != current]
            for key in stale:
                value = cache.pop(key, None)
                if cache is _IMAGE_CACHE and value is not None:
                    _IMAGE_CACHE_BYTES -= len(value[0])


def source_signature(job_id: str) -> Tuple[Any, ...]:
    """Cheap identity of the job's current ``source.bin`` (mtime, size)."""
    try:
        stat = (core.job_dir(job_id) / "source.bin").stat()
    except OSError:
        return ()
    return (int(stat.st_mtime_ns), int(stat.st_size))


# Cache segment -> (page_index, rects) mapping
_SEGMENT_PAGE_CACHE: "collections.OrderedDict[Tuple[Any, ...], Tuple[Optional[int], List[Any]]]" = \
    collections.OrderedDict()


#: PDF 文件头（`%PDF-1.x`）。判断格式只需要这几个字节。
PDF_MAGIC = b"%PDF"


def has_pdf_source(job_id: str) -> bool:
    """Return whether a valid PDF source document is available for the job.

    只读文件头，不整份读 ``source.bin``：这条判断在打开任务的 GUI 线程上跑
    （``views._load_pdf``），而紧随其后的 ``pdf_page_count`` 为了渲染本来就要把
    整份读一遍。扫描版 PDF 常见 20–50 MB，白读一遍是纯浪费（P2-14）。
    读不到文件（缺失、权限）当没有源文件。
    """
    if not job_id or not fitz:
        return False
    path = core.job_dir(job_id) / "source.bin"
    try:
        with open(path, "rb") as handle:
            head = handle.read(len(PDF_MAGIC))
    except OSError:
        return False
    return head == PDF_MAGIC


def open_pdf_doc(job_id: str):
    """Open and return a PyMuPDF Document from the job's source.bin."""
    if not fitz or not job_id:
        return None
    source = core.load_source(job_id)
    if not source or not isinstance(source, (bytes, bytearray)):
        return None
    try:
        return fitz.open(stream=source, filetype="pdf")
    except Exception:
        return None


def get_pdf_page_count(job_id: str) -> int:
    """Return the total number of pages in the job's PDF source document.

    Cached by source signature: opening a 20–50 MB scan on every panel load was
    a synchronous read on the GUI thread (issue #831).
    """
    prune_stale_source_caches(job_id)
    key = (job_id, source_signature(job_id))
    with _PREVIEW_LOCK:
        cached = _PAGE_COUNT_CACHE.get(key)
        if cached is not None:
            _PAGE_COUNT_CACHE.move_to_end(key)
            return cached
    doc = open_pdf_doc(job_id)
    if doc is None:
        return 0
    try:
        count = int(doc.page_count)
    finally:
        doc.close()
    with _PREVIEW_LOCK:
        _PAGE_COUNT_CACHE[key] = count
        while len(_PAGE_COUNT_CACHE) > _PAGE_COUNT_CACHE_MAX:
            _PAGE_COUNT_CACHE.popitem(last=False)
    return count


def _candidate_search_queries(text: str) -> List[str]:
    """Extract ordered candidate phrases from segment text for PDF searching."""
    cleaned = re.sub(r"\s+", " ", str(text or "")).strip()
    if not cleaned:
        return []
    queries = []
    # 1. Full cleaned string if not too long
    if len(cleaned) <= 120:
        queries.append(cleaned)
    # 2. First 6 words
    words = cleaned.split()
    if len(words) >= 4:
        queries.append(" ".join(words[:6]))
        queries.append(" ".join(words[:4]))
    # 3. Strip punctuation for noise fragments
    alphanumeric_words = re.findall(r"[A-Za-z0-9\u4e00-\u9fff]+", cleaned)
    if alphanumeric_words:
        if len(alphanumeric_words) >= 3:
            queries.append(" ".join(alphanumeric_words[:4]))
            queries.append(" ".join(alphanumeric_words[:2]))
        queries.append(alphanumeric_words[0])
    # Deduplicate while preserving order
    seen = set()
    unique = []
    for q in queries:
        q_norm = q.strip()
        if len(q_norm) >= 2 and q_norm not in seen:
            seen.add(q_norm)
            unique.append(q_norm)
    return unique


def find_segment_page_and_rects(
    job_id: str,
    segment_text: str,
    start_page_hint: int = 0,
) -> Tuple[Optional[int], List[Any]]:
    """Locate the PDF page number (0-indexed) and highlight rects for segment text.

    Searches forward from ``start_page_hint`` first (since documents are read
    sequentially), falling back to full-document search. Returns ``(page_index, rects)``.
    """
    if not segment_text or not fitz:
        return None, []
    doc = open_pdf_doc(job_id)
    if doc is None:
        return None, []
    try:
        total_pages = doc.page_count
        if total_pages <= 0:
            return None, []

        queries = _candidate_search_queries(segment_text)
        if not queries:
            return None, []

        start_page = max(0, min(start_page_hint, total_pages - 1))
        # Search forward starting from hint, then wrap around
        page_order = list(range(start_page, total_pages)) + list(range(0, start_page))

        for query in queries:
            for page_idx in page_order:
                page = doc[page_idx]
                rects = page.search_for(query)
                if rects:
                    # Return primitive rect coordinates (x0, y0, x1, y1)
                    return page_idx, [[r.x0, r.y0, r.x1, r.y1] for r in rects]
        return _find_ocr_location(job_id, queries, page_order)
    except Exception:
        return None, []
    finally:
        doc.close()


def _find_ocr_location(job_id, queries, page_order):
    """Match retained logical OCR lines and highlight their source rectangles.

    Uses the extraction's exact cache identity, never whichever engine file
    happens to be newest. Cleanup paraphrases without a matching phrase remain
    unmapped. Boxes identify source lines, not fabricated word-level alignment.

    A backend may return text with **no** geometry (the online transcriber).
    Those lines are kept for matching but never produce a rectangle: highlighting
    a placeholder coordinate would point at the wrong place on the page. When the
    text is found but no line has real geometry, the page is returned with an
    empty rect list so the reviewer can still open the original page.
    """
    state = core.load_job_state(job_id) or {}
    ocr = (state.get("extraction_report") or {}).get("ocr") or {}
    identity = dict(ocr.get("cache_identity") or {})
    directory = ocr.get("ocr_cache_dir")
    if not identity or not directory:
        return None, []
    identity.pop("page_index", None)
    cache = OCRPageCache(directory)
    for page_index in page_order:
        params = {**identity, "dpi": (ocr.get("ocr_dpi_used_by_page") or {}).get(
            str(page_index), identity["dpi"])}
        records, _ = cache.load(indices=[page_index], **params)
        record = records.get(str(page_index)) or {}
        lines = []
        scale = record.get("pixels_to_points", 0)
        for block in record.get("blocks") or []:
            for line in block.get("lines") or []:
                text = re.sub(r"\s+", " ", str(line.get("text") or "")).strip()
                if not text:
                    continue
                known = bool(line.get("geometry_known", True)) and bool(
                    line.get("bbox_pdf") or scale)
                if not known:
                    # Keep the text for phrase matching, but mark it as
                    # un-highlightable rather than inventing a rectangle.
                    lines.append((text, None))
                    continue
                left, top, right, bottom = (float(line[key]) for key in
                                            ("left", "top", "right", "bottom"))
                if right <= left or bottom <= top:
                    lines.append((text, None))
                    continue
                lines.append((text, [left * scale, top * scale,
                                     right * scale, bottom * scale]))
        text = " ".join(line[0] for line in lines)
        for query in queries:
            start = text.find(query)
            if start < 0:
                continue
            end = start + len(query)
            cursor = 0
            rects = []
            for value, rect in lines:
                if rect is not None and cursor < end and cursor + len(value) > start:
                    rects.append(rect)
                cursor += len(value) + 1
            # A text-only match still locates the page; it simply cannot
            # highlight. Returning the page is strictly better than telling the
            # reviewer "not found" for text that OCR did read.
            return page_index, rects
    return None, []


def get_segment_source_locations(job_id, segment_index, state=None):
    """Resolve all persisted spans, including cross-page segments.

    An empty rectangle list is a usable page anchor, never a search failure.
    Existing legacy jobs without anchors continue through text search.
    ``state``: the caller's loaded state (read only); reloading copies the whole
    task state, which made following the selection in the original page stall.
    """
    from folith.document_ir import normalized_bbox
    state = (core._job_repo.materialize_layout(job_id, state) if state is not None
             else (core.load_job_state(job_id) or {}))
    pairs = state.get("pairs") or []
    if segment_index < 0:
        return []
    if segment_index < len(pairs) and "source_spans" in pairs[segment_index]:
        spans = pairs[segment_index]["source_spans"]
    else:
        all_spans = state.get("segment_source_spans") or []
        spans = all_spans[segment_index] if segment_index < len(all_spans) else []
    document = (state.get("extraction_report") or {}).get("document_ir") or {}
    pages = {p["page_id"]:p for p in document.get("pages") or []}
    locations = {}
    for span in spans or []:
        page = pages.get(span.get("page_id"))
        if page is None:
            continue
        index = page["page_index"]
        rects = locations.setdefault(index, [])
        box = (normalized_bbox(span.get("bbox"))
               if span.get("grounding_quality") in {"exact", "strong", "approximate"} else None)
        if box:
            rect = [box[0]*page["width"], box[1]*page["height"],
                    box[2]*page["width"], box[3]*page["height"]]
            if rect not in rects:
                rects.append(rect)
    return list(locations.items())


def get_cached_segment_location(
    job_id: str,
    segment_index: int,
    segment_text: str,
    start_page_hint: int = 0,
) -> Tuple[Optional[int], List[Any]]:
    """Return cached or computed (page_index, rects) for a segment."""
    locations = get_segment_source_locations(job_id, segment_index)
    if locations:
        return locations[0]
    manifest = core.job_dir(job_id) / "ocr_cache" / "manifest.json"
    try:
        stamp = manifest.stat().st_mtime_ns
    except OSError:
        stamp = None
    prune_stale_source_caches(job_id)
    cache_key = (job_id, source_signature(job_id), segment_index,
                 (segment_text or "").strip(), stamp)
    with _PREVIEW_LOCK:
        cached = _SEGMENT_PAGE_CACHE.get(cache_key)
        if cached is not None:
            _SEGMENT_PAGE_CACHE.move_to_end(cache_key)
            return cached
    location = find_segment_page_and_rects(job_id, segment_text, start_page_hint)
    if location[0] is not None:
        with _PREVIEW_LOCK:
            _SEGMENT_PAGE_CACHE[cache_key] = location
            while len(_SEGMENT_PAGE_CACHE) > _SEGMENT_PAGE_CACHE_MAX:
                _SEGMENT_PAGE_CACHE.popitem(last=False)
    return location


def display_rects(rects: Sequence[Any], rotation: int,
                  width: float, height: float) -> List[List[float]]:
    """Map search rectangles from page space to the rasterised (rotated) page.

    PyMuPDF's ``search_for`` returns coordinates in the unrotated page space
    while ``get_pixmap`` applies ``/Rotate``.  The panel draws highlights over
    the cached base image, so the rectangles must be rotated first; otherwise
    a 90° scan highlights the wrong edge (issue #831).
    """
    rotation = int(rotation or 0) % 360
    result: List[List[float]] = []
    for r in rects or []:
        if len(r) != 4:
            continue
        x0, y0, x1, y1 = (float(value) for value in r)
        if rotation == 90:
            box = (width - y1, x0, width - y0, x1)
        elif rotation == 180:
            box = (width - x1, height - y1, width - x0, height - y0)
        elif rotation == 270:
            box = (y0, height - x1, y1, height - x0)
        else:
            box = (x0, y0, x1, y1)
        result.append([round(value, 2) for value in box])
    return result


def _render_page(job_id: str, page_index: int, dpi: int) -> Optional[dict]:
    """Render one page (no highlights) and report its rotated geometry."""
    if not fitz or not job_id:
        return None
    prune_stale_source_caches(job_id)
    signature = source_signature(job_id)
    cache_key = (job_id, signature, int(page_index), int(dpi))
    cached = _image_cache_get(cache_key)
    if cached is not None:
        with _PREVIEW_LOCK:
            _IMAGE_CACHE_METRICS["hits"] += 1
        png, width, height, rotation = cached
        return {"png": png, "width": width, "height": height,
                "rotation": rotation, "page": int(page_index), "dpi": int(dpi),
                "signature": signature}
    with _PREVIEW_LOCK:
        _IMAGE_CACHE_METRICS["misses"] += 1
    doc = open_pdf_doc(job_id)
    if doc is None:
        return None
    try:
        if page_index < 0 or page_index >= doc.page_count:
            return None
        page = doc[page_index]
        pix = page.get_pixmap(dpi=int(dpi), alpha=False)
        png = pix.tobytes("png")
        if not png:
            return None
        rect = page.rect
        width, height, rotation = float(rect.width), float(rect.height), int(page.rotation or 0)
        _image_cache_put(cache_key, (png, width, height, rotation))
        return {"png": png, "width": width, "height": height,
                "rotation": rotation, "page": int(page_index), "dpi": int(dpi),
                "signature": signature}
    except Exception:
        return None
    finally:
        doc.close()


def render_pdf_page(job_id: str, page_index: int, dpi: int = 150) -> Optional[dict]:
    """Render a page for the preview panel, reusing the base image by signature.

    Returns ``{png, width, height, rotation, page, dpi}``.  Highlights are not
    baked into the PNG: the panel draws them over the cached base so a segment
    change never re-renders the page (#831).
    """
    return _render_page(job_id, page_index, dpi)


def render_pdf_page_image(
    job_id: str,
    page_index: int,
    highlight_rects: Optional[Sequence[Any]] = None,
    dpi: int = 150,
) -> Optional[bytes]:
    """Return the base page PNG; ``highlight_rects`` is accepted for callers but
    no longer part of the cache key or the raster (see :func:`render_pdf_page`)."""
    _ = highlight_rects  # Highlights are drawn by the caller over the base image.
    result = _render_page(job_id, page_index, dpi)
    return result["png"] if result else None


def segment_pdf_location(job_id: str, index: int, state: Optional[dict] = None,
                         current_page: int = 0) -> dict:
    """``{page, rects, hint}`` for a segment (adapter delegates here, #831)."""
    from folith.storage.cold_state import ColdStateError

    state = state if state is not None else core.load_job_state(job_id)
    pairs = (state or {}).get("pairs") or []
    paras = (state or {}).get("paras") or []
    text = ""
    if 0 <= index < len(pairs):
        text = str(pairs[index].get("source") or "")
    elif 0 <= index < len(paras):
        text = str(paras[index] or "")
    if not text:
        return {"page": None, "rects": [], "hint": "这一段没有原文，无法定位。"}
    try:
        locations = get_segment_source_locations(job_id, index, state=state)
    except ColdStateError as exc:
        return {"page": None, "rects": [], "hint": str(exc)}
    current = next((loc for loc in locations if loc[0] == current_page), None)
    page, rects = current or get_cached_segment_location(
        job_id, index, text, start_page_hint=current_page)
    if page is None:
        return {"page": None, "rects": [], "hint": "没能在 PDF 里定位这一段。"}
    return {"page": int(page), "rects": [list(r) for r in rects or []],
            "hint": ("已高亮" if rects else "在本页（仅定位页面，没有行级坐标，不画高亮）")}


def clear_preview_caches(job_id: str = "") -> None:
    """Drop cached rasters/counts/locations (tests, task close or re-import)."""
    global _IMAGE_CACHE_BYTES
    with _PREVIEW_LOCK:
        for cache in (_IMAGE_CACHE, _PAGE_COUNT_CACHE, _SEGMENT_PAGE_CACHE):
            if job_id:
                for key in [k for k in cache if k and k[0] == job_id]:
                    value = cache.pop(key, None)
                    if cache is _IMAGE_CACHE and value is not None:
                        _IMAGE_CACHE_BYTES -= len(value[0])
            else:
                cache.clear()
        if not job_id:
            _IMAGE_CACHE_BYTES = 0
            _IMAGE_CACHE_METRICS["hits"] = 0
            _IMAGE_CACHE_METRICS["misses"] = 0
