"""Page-range scope metadata shared by CLI, delivery manifests and snapshots.

A sliced PDF contains only the requested pages; the cropped source cannot
prove that the rest of the original document was delivered.  This module
turns the recorded ``page_range`` / source total into the same explicit scope
object everywhere a reviewer, exporter, manifest or frozen snapshot looks.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Mapping, Optional

_PAGE_RANGE_RE = re.compile(r"^\s*(\d+)\s*(?:-\s*(\d+))?\s*$")


def _range_label(start: int, end: int) -> str:
    return str(start) if start == end else f"{start}-{end}"


def page_range_processing(page_range: Any) -> Optional[tuple[int, int, str]]:
    """Return ``(start, end, normalized)`` for a valid inclusive range."""
    text = str(page_range or "").strip()
    match = _PAGE_RANGE_RE.match(text) if text else None
    if match is None:
        return None
    start = int(match.group(1))
    end = int(match.group(2) or start)
    if start < 1 or end < start:
        return None
    return start, end, _range_label(start, end)


def omitted_page_ranges(start: int, end: int, total_pages: int) -> List[str]:
    """Compressed page ranges outside ``start..end`` in a 1-based PDF."""
    ranges: List[str] = []
    if start > 1:
        ranges.append(_range_label(1, start - 1))
    if end < total_pages:
        ranges.append(_range_label(end + 1, total_pages))
    return ranges


def build_page_scope(page_range: Any,
                     source_total_pages: Any = None) -> Optional[Dict[str, Any]]:
    """Build an explicit partial/full page-scope object for one task."""
    parsed = page_range_processing(page_range)
    if parsed is None:
        return None
    start, end, normalized = parsed
    selected = end - start + 1
    total: Optional[int]
    try:
        total = int(source_total_pages) if source_total_pages is not None else None
    except (TypeError, ValueError):
        total = None
    if total is not None and total <= 0:
        total = None
    omitted_count: Optional[int] = None
    ranges: List[str] = []
    omitted_pages: List[int] = []
    if total is not None:
        if end <= total:
            omitted_count = max(0, total - selected)
            ranges = omitted_page_ranges(start, end, total)
            if omitted_count == 0:
                omitted_pages = []
            elif omitted_count <= 200:
                for label in ranges:
                    head, _, tail = label.partition("-")
                    first = int(head)
                    last = int(tail or head)
                    omitted_pages.extend(range(first, last + 1))
        else:
            omitted_count = None
    partial = bool(omitted_count) if omitted_count is not None else True
    if partial:
        if total is not None and ranges:
            detail = (f"仅导入第 {normalized} 页；源文件共 {total} 页，"
                      f"第 {'、'.join(ranges)} 页（{omitted_count} 页）未进入任务和交付。")
        elif total is not None:
            detail = f"仅导入第 {normalized} 页；源文件共 {total} 页，未覆盖全部页面。"
        else:
            detail = f"仅导入第 {normalized} 页；源文件总页数未记录，可能未覆盖全部页面。"
    else:
        detail = f"已选择第 {normalized} 页；覆盖源文件全部 {total} 页。"
    return {
        "page_range": normalized,
        "source_total_pages": total,
        "selected_page_count": selected,
        "omitted_page_count": omitted_count,
        "omitted_page_ranges": ranges,
        "omitted_pages": omitted_pages,
        "partial": partial,
        "note": detail,
    }


def page_scope_for_state(state: Any) -> Optional[Dict[str, Any]]:
    """Read the scope recorded on a task state (None for full-page tasks)."""
    if not isinstance(state, Mapping):
        return None
    raw = str(state.get("page_range") or state.get("source_page_range") or "").strip()
    if not raw:
        return None
    scope = build_page_scope(raw, state.get("source_total_pages"))
    if scope is None:
        return None
    stored_ranges = state.get("omitted_page_ranges")
    if isinstance(stored_ranges, (list, tuple)):
        scope["omitted_page_ranges"] = [str(item) for item in stored_ranges if str(item)]
    stored_count = state.get("omitted_page_count")
    if stored_count is not None:
        try:
            scope["omitted_page_count"] = int(stored_count)
        except (TypeError, ValueError):
            pass
    if scope["omitted_page_count"] is not None and scope["omitted_page_count"] > 0:
        scope["partial"] = True
    if scope["partial"] and not scope.get("note"):
        scope["note"] = (f"仅导入第 {scope['page_range']} 页；"
                         "部分源页面未进入任务和交付。")
    return scope


def add_scope_fields(payload: Dict[str, Any], scope: Optional[Mapping[str, Any]]) -> None:
    """Attach the same explicit page-scope fields to CLI/JSON payloads."""
    if not scope:
        return
    payload["page_range"] = str(scope.get("page_range") or "")
    payload["source_total_pages"] = scope.get("source_total_pages")
    payload["omitted_page_ranges"] = list(scope.get("omitted_page_ranges") or [])
    payload["partial_page_range"] = bool(scope.get("partial"))
    payload["page_scope"] = dict(scope)
