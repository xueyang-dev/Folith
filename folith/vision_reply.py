"""Decode the vision model's structured page reply, keeping safe partial content.

A dense table page can make the model break its JSON after the table cells,
truncate a string mid-way or loop until the output limit.  Whole-page rejection
used to throw away readable body text and trigger several full-page retries.
This module validates complete replies strictly, salvages only complete blocks
from a damaged reply (turning a broken table into an explicit unread placeholder)
and removes an invented standalone "Page number: N" line without touching prose.
"""
from __future__ import annotations

from dataclasses import replace
import json
import re
from typing import Any, Dict, Optional, Tuple

from folith.document_ir import BLOCK_TYPES, SemanticBlock

#: A standalone line that the model invented instead of a real page number block.
_INVENTED_PAGE_NUMBER_LINE_RE = re.compile(
    r"^\s*page\s+number\s*[:：]\s*\d{1,4}\s*[.。]?\s*$", re.IGNORECASE)


def _unread_table(reason: str) -> SemanticBlock:
    return SemanticBlock("table", "", cells=[], unread_reason=reason)


def _block_from_item(item: Any) -> Optional[SemanticBlock]:
    """One strict block object; ``None`` means an empty block that is dropped."""
    if not isinstance(item, dict) or item.get("t") not in BLOCK_TYPES:
        raise ValueError("invalid_semantic_block")
    text = item.get("s")
    if text is None and item["t"] in {"table", "figure"}:
        # Models routinely leave ``s`` out of a table or figure.
        text = ""
    if not isinstance(text, str):
        raise ValueError("invalid_semantic_block")
    if (item.get("d") not in {None, "ltr", "rtl"}
            or (item.get("l") is not None and not isinstance(item.get("l"), str))):
        raise ValueError("invalid_semantic_language")
    cells = []
    if item["t"] == "table":
        if not isinstance(item.get("c"), list) or not item["c"]:
            raise ValueError("missing_table_cells")
        occupied = set()
        for cell in item["c"]:
            if not isinstance(cell, dict) or not isinstance(cell.get("s"), str):
                raise ValueError("invalid_table_cell")
            coords = [cell.get("r"), cell.get("c"), cell.get("rs", 1), cell.get("cs", 1)]
            if any(type(v) is not int for v in coords) or min(coords[:2]) < 0 or min(coords[2:]) < 1:
                raise ValueError("invalid_table_coordinates")
            row, col, row_span, col_span = coords
            if any(row < er and pr < row + row_span and col < ec and pc < col + col_span
                   for pr, pc, er, ec in occupied):
                raise ValueError("overlapping_table_cells")
            occupied.add((row, col, row + row_span, col + col_span))
            cells.append({"row": row, "col": col, "row_span": row_span, "col_span": col_span,
                          "text": cell["s"], "source_anchor": None})
    if item["t"] == "table" and not text.strip():
        rows = {}
        for cell in cells:
            rows.setdefault(cell["row"], []).append((cell["col"], cell["text"]))
        text = "\n".join("\t".join(value for _, value in sorted(row))
                         for _, row in sorted(rows.items()))
    if not text.strip() and item["t"] not in {"figure", "table"}:
        return None
    flags = {}
    for key, name in (("p", "continues_previous"), ("n", "continues_next")):
        if item.get(key) in (0, 1, True, False):
            flags[name] = bool(item[key])
    return SemanticBlock(item["t"], text.strip(), language=item.get("l"),
                         direction=item.get("d"), cells=cells, **flags)


def _decode_mapping(value: Any) -> Tuple[list, int, Dict[str, Any]]:
    if not isinstance(value, dict) or not isinstance(value.get("b"), list):
        raise ValueError("invalid_semantic_blocks")
    if not value["b"]:
        return [None], 0, {}
    entries = []
    first_error = ""
    for item in value["b"]:
        try:
            block = _block_from_item(item)
        except ValueError as exc:
            code = str(exc) or "invalid_semantic_block"
            first_error = first_error or code
            entries.append(("error", item, code))
        else:
            entries.append(("block" if block is not None else "empty", block, ""))
    has_blocks = any(kind == "block" for kind, _, _ in entries)
    if first_error:
        if not has_blocks:
            raise ValueError(first_error)
        blocks, dropped, invalid, unread = [], 0, 0, 0
        for kind, item, _code in entries:
            if kind == "block":
                blocks.append(item)
            elif kind == "empty":
                dropped += 1
            else:
                invalid += 1
                if isinstance(item, dict) and item.get("t") == "table":
                    blocks.append(_unread_table("invalid_table"))
                    unread += 1
        recovery = {"recovered": True, "partial": True, "reason": "partial_validation",
                    "unread_tables": unread, "invalid_blocks": invalid}
        return blocks, dropped, recovery
    blocks = [item for kind, item, _ in entries if kind == "block"]
    if not blocks:
        raise ValueError("empty_semantic_block")
    return blocks, sum(1 for kind, _, _ in entries if kind == "empty"), {}


def _match_object_end(text: str, start: int) -> Optional[int]:
    """Exclusive end of the JSON object starting at ``start``, or ``None``."""
    depth = 0
    in_string = False
    escaped = False
    for index in range(start, len(text)):
        char = text[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return index + 1
    return None


def _find_string_end(text: str, start: int) -> Optional[int]:
    escaped = False
    for index in range(start + 1, len(text)):
        char = text[index]
        if escaped:
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == '"':
            return index + 1
    return None


def _looks_like_table(text: str) -> bool:
    return bool(re.search(r'"t"\s*:\s*"table"', text))


def _is_runaway_text(text: str) -> bool:
    value = str(text or "")
    if len(value) < 200:
        return False
    lines = [line.strip() for line in value.splitlines() if line.strip()]
    if len(lines) >= 20 and len(set(lines)) <= max(2, len(lines) // 3):
        return True
    period = (value + value).find(value, 1)
    return 0 < period < len(value) and len(value) // period >= 8


def _blocks_are_runaway(blocks: list) -> bool:
    """A damaged reply that mostly repeats itself (never asked of a complete reply)."""
    keys = [(block.type, block.text) for block in blocks
            if isinstance(block, SemanticBlock) and block.type not in {"table", "figure"}]
    if len(keys) < 12:
        return False
    return len(set(keys)) <= len(keys) // 3


def _salvage_blocks(text: str) -> Tuple[Optional[list], int, Dict[str, Any]]:
    """Recover complete block objects from malformed/truncated JSON."""
    match = re.search(r'"b"\s*:\s*\[', text)
    if not match:
        return None, 0, {}
    entries = []
    stray = malformed = incomplete = lost_strings = 0
    closed = False
    pos = match.end()
    while pos < len(text):
        char = text[pos]
        if char in " \t\r\n,":
            pos += 1
            continue
        if char == "]":
            closed = True
            break
        if char == "{":
            end = _match_object_end(text, pos)
            if end is None:
                snippet = text[pos:]
                if _looks_like_table(snippet):
                    entries.append(("unread", "truncated_table"))
                else:
                    incomplete += 1
                    entries.append(("incomplete", None))
                break
            chunk = text[pos:end]
            try:
                value = json.loads(chunk)
            except (TypeError, ValueError):
                malformed += 1
                if _looks_like_table(chunk):
                    entries.append(("unread", "invalid_table"))
                pos = end
                continue
            if isinstance(value, dict):
                entries.append(("item", value))
            else:
                stray += 1
            pos = end
            continue
        if char == '"':
            end = _find_string_end(text, pos)
            stray += 1
            # A bare word is noise; a bare sentence is page text without its block.
            lost_strings += int(end is None or " " in text[pos:end].strip('" '))
            pos = end if end is not None else len(text)
            continue
        stray += 1
        next_object = text.find("{", pos)
        closing = text.find("]", pos)
        if next_object == -1 or (closing != -1 and closing < next_object):
            break
        pos = next_object
    if not entries:
        return None, 0, {}
    blocks, dropped = [], 0
    unread = invalid = 0
    for kind, item in entries:
        if kind == "unread":
            blocks.append(_unread_table(item))
            unread += 1
        elif kind == "item":
            try:
                block = _block_from_item(item)
            except ValueError:
                invalid += 1
                if isinstance(item, dict) and item.get("t") == "table":
                    blocks.append(_unread_table("invalid_table"))
                    unread += 1
            else:
                if block is None:
                    dropped += 1
                elif block.type != "table" and _is_runaway_text(block.text):
                    invalid += 1
                else:
                    blocks.append(block)
    if not blocks or _blocks_are_runaway(blocks):
        return None, 0, {}
    recovery = {
        "recovered": True,
        # Every block was complete and only a stray token broke the JSON: nothing is missing.
        "partial": not closed or bool(unread or invalid or malformed or incomplete or lost_strings),
        "reason": "invalid_semantic_json",
        "unread_tables": unread,
        "invalid_blocks": invalid,
        "stray_tokens": stray,
        "malformed_objects": malformed,
        "dropped_incomplete_blocks": incomplete,
    }
    return blocks, dropped, recovery


def _strip_invented_page_numbers(blocks: list) -> Tuple[list, int]:
    kept_blocks, removed = [], 0
    for block in blocks:
        if (not isinstance(block, SemanticBlock) or block.unread_reason
                or block.type in {"table", "figure", "page_number"}):
            kept_blocks.append(block)
            continue
        lines = str(block.text or "").split("\n")
        kept = [line for line in lines if not _INVENTED_PAGE_NUMBER_LINE_RE.match(line)]
        if len(kept) == len(lines):
            kept_blocks.append(block)
            continue
        removed += len(lines) - len(kept)
        text = "\n".join(kept).strip()
        if text:
            kept_blocks.append(replace(block, text=text))
    return kept_blocks, removed


def decode_semantic_reply(raw: Any, *, page_number: Optional[int] = None
                          ) -> Tuple[list, int, Dict[str, Any]]:
    """Decode one ``{"b": [...]}`` reply, returning ``(blocks, dropped, recovery)``.

    Strict schema validation still applies to every complete block.  When the
    outer JSON is broken or truncated, complete blocks before the damage are
    kept; a damaged table becomes an unread ``table`` placeholder in reading
    order.  ``recovery`` is empty for a clean reply; ``partial`` is true only when
    page content is missing, not for a stray token or an invented page-number line.
    """
    text = str(raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.I)
        if text.endswith("```"):
            text = re.sub(r"\s*```$", "", text)
    try:
        value = json.loads(text)
    except (TypeError, ValueError) as exc:
        blocks, dropped, recovery = _salvage_blocks(text)
        if blocks is None:
            raise ValueError("invalid_semantic_json") from exc
    else:
        blocks, dropped, recovery = _decode_mapping(value)
    if recovery.get("partial") and not any(
            isinstance(block, SemanticBlock) and not block.unread_reason for block in blocks):
        # A broken page that yielded only an unread-table marker has no text to
        # keep; let the normal fallbacks try a smaller scope instead of returning
        # an empty-looking page.
        raise ValueError(recovery.get("reason") or "invalid_semantic_json")
    blocks, removed = _strip_invented_page_numbers(blocks)
    if removed:
        recovery = dict(recovery or {})
        recovery.update({"recovered": True,
                         "page_number_lines_removed": removed,
                         "reason": recovery.get("reason") or "page_number_line"})
        if not blocks:
            blocks = [None]
    return blocks, dropped, recovery


def recovery_report_notes(page_diagnostics: Any) -> Dict[str, Any]:
    """Import-scope notes for partially recovered pages and unread tables."""
    blocked: Dict[str, Any] = {"partial": False, "unsupported": [], "warnings": []}
    unread_rows = []
    partial_pages = []
    for diag in page_diagnostics or []:
        if not isinstance(diag, dict):
            continue
        page = diag.get("page")
        if not isinstance(page, int):
            index = diag.get("page_index")
            page = index + 1 if isinstance(index, int) else None
        unread = diag.get("unread_tables")
        partial = bool(diag.get("partial") or diag.get("semantic_partial")
                       or diag.get("semantic_result") == "partial"
                       or (isinstance(unread, list) and unread))
        recovery = diag.get("recovery") if isinstance(diag.get("recovery"), dict) else {}
        if recovery.get("page_number_lines_removed") and page is not None:
            blocked["warnings"].append(f"第 {page} 页已忽略模型多写的页码行。")
        if not partial:
            continue
        blocked["partial"] = True
        rows = []
        for item in unread if isinstance(unread, list) else []:
            if not isinstance(item, dict):
                continue
            row_page = item.get("page") if isinstance(item.get("page"), int) else page
            position = item.get("position")
            if not isinstance(position, int):
                order = item.get("order")
                position = int(order) + 1 if isinstance(order, int) else 0
            rows.append((row_page, position))
            unread_rows.append((row_page, position))
            if row_page is not None:
                blocked["warnings"].append(
                    f"第 {row_page} 页第 {position} 个块的表格未能读取；"
                    "该页其余正文已保留，表格内容未进入翻译。")
        if not rows:
            partial_pages.append(page)
    if unread_rows:
        count = len(unread_rows)
        where = "、".join(f"第 {page} 页第 {position} 个块"
                         for page, position in unread_rows if page is not None)
        blocked["unsupported"].append({
            "kind": "table",
            "label": "表格",
            "count": count,
            "detail": (f"未读取的表格 {count} 处（{where}）；这些表格未进入翻译，"
                       "原文保留在源文件，可在原页核对。"),
            "sample": where,
            "pages": sorted({page for page, _ in unread_rows if page is not None}),
            "positions": [{"page": page, "position": position}
                          for page, position in unread_rows],
        })
    partial_pages = [page for page in partial_pages if page is not None]
    if partial_pages:
        pages_text = "、".join(str(page) for page in partial_pages)
        detail = f"第 {pages_text} 页的识别结果不完整，只恢复了部分内容；缺失部分未进入翻译。"
        blocked["unsupported"].append({
            "kind": "partial_page",
            "label": "部分内容未读取",
            "count": len(partial_pages),
            "detail": detail,
            "sample": "",
            "pages": partial_pages,
        })
        for page in partial_pages:
            blocked["warnings"].append(
                f"第 {page} 页的识别结果不完整，只恢复了部分内容；缺失部分未进入翻译。")
    return blocked
