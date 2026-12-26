"""Pure-function tabular/key-value document layer: open -> translate units -> write back (#1098).

Bridges all 7 lossless format modules (CSV, TSV, JSON, PO, RPY, YAML, XLSX) into
a uniform list of translatable units without touching task state or ``core.py``.

Stable Unit ID Rules
--------------------
Every unit receives a deterministic, position/key-anchored ``unit_id`` so:
1. Opening the same file bytes always yields the exact same ``unit_id`` sequence.
2. Editing one unit's text (or filling a previously empty translation cell) never
   alters any other unit's ``unit_id``:

- **CSV / TSV**: ``"r{row_idx}"`` (0-based row number in the file).
- **XLSX**: ``"{sheet_name}!{source_cell_ref}"`` (e.g. ``"Sheet1!B2"``).
- **JSON**: ``entry_id`` from :mod:`folith.tabular.json_kv` (JSON pointer path with
  ``#N`` duplicate disambiguation, e.g. ``"$/ui/title"``, ``"$/items/0"``).
- **YAML**: ``entry_id`` from :mod:`folith.tabular.yaml_kv` (optional ``docN/``
  prefix + key path with ``#N`` duplicate disambiguation).
- **PO**: ``entry_id`` from :mod:`folith.tabular.po_file` (``"po:{msg_idx}"`` or
  ``"po:{msg_idx}:plural:{plural_idx}"``; each plural form is its own unit).
- **RPY**: ``entry_id`` from :mod:`folith.tabular.rpy_file`
  (``"rpy:block:{lang}:{label}:{idx}"`` or ``"rpy:strings:{lang}:{idx}"``).
"""
from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

from . import csv_tsv, json_kv, mapping as col_mapping, po_file, protect, rpy_file, xlsx, yaml_kv
from .common import EditConflictError, Entry, ParseError, TabularError

_URL_STRIP_RE = re.compile(r"(?:https?://|mailto:|www\.)[^\s<>()\"']+", re.IGNORECASE)
_POS_INT_RE = re.compile(r"^\s*(\d+)\s*$")

_EXT_TO_FORMAT: Dict[str, str] = {
    ".csv": "csv",
    ".tsv": "tsv",
    ".json": "json",
    ".po": "po",
    ".rpy": "rpy",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".xlsx": "xlsx",
}


@dataclass(frozen=True, slots=True)
class DocumentUnit:
    """One addressable translation unit extracted from a tabular or key-value file."""

    unit_id: str
    source: str
    target: str = ""
    comment: str = ""
    context: str = ""
    max_length: Optional[int] = None
    locked: bool = False
    lock_reason: str = ""
    translatable: bool = True
    meta: Dict[str, Any] = field(default_factory=dict)


def detect_format(filename: str, data: bytes) -> str:
    """Select canonical format code from *filename* extension and *data* signature."""
    lower = str(filename or "").strip().lower()
    for ext, fmt in _EXT_TO_FORMAT.items():
        if lower.endswith(ext):
            return fmt
    if isinstance(data, (bytes, bytearray)) and bytes(data)[:4] == b"PK\x03\x04":
        return "xlsx"
    if isinstance(data, (bytes, bytearray)):
        head = bytes(data[:512]).lstrip(b"\xef\xbb\xbf\xff\xfe\xfe\xff \t\r\n")
        if head.startswith((b"{", b"[")):
            return "json"
        if b"msgid " in head:
            return "po"
        if b"translate " in head:
            return "rpy"
    raise ParseError(f"Unsupported or unrecognized tabular format for {filename!r}.")


def _is_non_translatable_only(text: str, fmt: str) -> bool:
    """Return True when *text* has no translatable letters (only vars, tags, digits, URLs, punct)."""
    stripped = protect.strip_protected(text, fmt)
    stripped = _URL_STRIP_RE.sub("", stripped)
    for ch in stripped:
        if unicodedata.category(ch).startswith("L"):
            return False
    return True


def _parse_max_length(raw: Any) -> Optional[int]:
    if raw is None:
        return None
    s = str(raw).strip()
    if not s:
        return None
    m = _POS_INT_RE.match(s)
    if not m:
        return None
    val = int(m.group(1))
    return val if val >= 0 else None


def _restore_whitespace_and_newlines(
    source: str,
    new_text: str,
    existing_target: str = "",
) -> str:
    """Restore outer whitespace from *source* (unless already present) and match cell newlines."""
    if not new_text:
        return new_text

    out = new_text
    if source:
        lead_len = len(source) - len(source.lstrip())
        trail_len = len(source) - len(source.rstrip())
        lead_ws = source[:lead_len]
        trail_ws = source[len(source) - trail_len :] if trail_len else ""
        if lead_ws and not out[0].isspace():
            out = lead_ws + out
        if trail_ws and not out[-1].isspace():
            out = out + trail_ws

    cell_nl: Optional[str] = None
    if "\r\n" in existing_target:
        cell_nl = "\r\n"
    elif "\n" in existing_target:
        cell_nl = "\n"
    elif "\r\n" in source:
        cell_nl = "\r\n"
    elif "\n" in source:
        cell_nl = "\n"

    if cell_nl is not None:
        out = out.replace("\r\n", "\n")
        if cell_nl == "\r\n":
            out = out.replace("\n", "\r\n")
    return out


def _normalize_column_roles(col_spec: Any) -> Dict[int, str]:
    """Normalize a column mapping specification into ``{col_index: role}`` and validate it."""
    val_res = col_mapping.validate(col_spec)
    if not val_res["ok"]:
        codes = ", ".join(str(e.get("code") or "invalid") for e in val_res["errors"])
        raise EditConflictError(f"Invalid column mapping: {codes}")

    out: Dict[int, str] = {}
    if isinstance(col_spec, Mapping):
        keys = list(col_spec.keys())
        if keys and all(isinstance(k, str) for k in keys):
            for role, cols in col_spec.items():
                if cols is None or role == "undecided":
                    continue
                if isinstance(cols, (list, tuple, set)):
                    for c in cols:
                        out[int(c)] = role
                else:
                    out[int(cols)] = role
        else:
            for col, role in col_spec.items():
                r_str = str(role or "")
                if r_str and r_str != "undecided":
                    out[int(col)] = r_str
    elif isinstance(col_spec, Sequence) and not isinstance(col_spec, (str, bytes)):
        for item in col_spec:
            r_str = str(item.get("role") or "")
            if r_str and r_str != "undecided":
                out[int(item["index"])] = r_str
    return out


def _roles_by_kind(col_roles: Mapping[int, str]) -> Dict[str, List[int]]:
    grouped: Dict[str, List[int]] = {}
    for col_idx, role in sorted(col_roles.items()):
        grouped.setdefault(role, []).append(col_idx)
    return grouped


def _extract_sheet_mapping(
    sheet_cfg: Any,
    *,
    label: str,
) -> Tuple[bool, Dict[int, str]]:
    if not isinstance(sheet_cfg, Mapping):
        raise EditConflictError(f"Mapping for {label!r} must be a dict.")
    has_header = sheet_cfg.get("has_header", True)
    if not isinstance(has_header, bool):
        raise EditConflictError(f"'has_header' for {label!r} must be bool.")
    cols_raw = sheet_cfg.get("columns")
    if cols_raw is None:
        raise EditConflictError(f"Mapping for {label!r} is missing 'columns'.")
    return has_header, _normalize_column_roles(cols_raw)


def _open_csv_or_tsv(
    fmt: str,
    data: bytes,
    doc_mapping: Optional[Mapping[str, Any]],
    *,
    sha256: str,
    retranslate_existing: bool,
) -> Dict[str, Any]:
    delim = "\t" if fmt == "tsv" else ","
    entries = csv_tsv.read(data, delimiter=delim)

    # Group cells into ordered rows: row_idx -> {col_idx: Entry}
    rows_map: Dict[int, Dict[int, Entry]] = {}
    max_col = -1
    for e in entries:
        r = int(e.meta["row"])
        c = int(e.meta["col"])
        rows_map.setdefault(r, {})[c] = e
        if c > max_col:
            max_col = c

    sorted_rows = sorted(rows_map.keys())
    if not sorted_rows:
        return {
            "status": "ready",
            "needs_mapping": False,
            "format": fmt,
            "bilingual": False,
            "source_sha256": sha256,
            "mapping": {"format": fmt, "has_header": True, "columns": {}, "source_sha256": sha256},
            "units": [],
        }

    if doc_mapping is None:
        # Suggest mapping from row 0 + next 20 sample rows; NEVER guess if undecided
        first_row = rows_map[sorted_rows[0]]
        headers = [first_row[c].source if c in first_row else "" for c in range(max_col + 1)]
        sample_rows = [
            [rows_map[r][c].source if c in rows_map[r] else "" for c in range(max_col + 1)]
            for r in sorted_rows[1:21]
        ]
        suggestions = col_mapping.suggest(headers, sample_rows)
        val_res = col_mapping.validate(suggestions)
        has_undecided = any(s["role"] == "undecided" for s in suggestions)
        if has_undecided or not val_res["ok"]:
            return {
                "status": "needs_mapping",
                "needs_mapping": True,
                "format": fmt,
                "bilingual": False,
                "source_sha256": sha256,
                "suggested_mapping": {
                    "format": fmt,
                    "has_header": True,
                    "suggestions": suggestions,
                    "validation": val_res,
                },
                "units": [],
            }
        has_header = True
        col_roles = _normalize_column_roles(suggestions)
    else:
        has_header, col_roles = _extract_sheet_mapping(doc_mapping, label=fmt)

    by_role = _roles_by_kind(col_roles)
    src_col = by_role["source"][0]
    tgt_cols = by_role.get("target", [])
    tgt_col: Optional[int] = tgt_cols[0] if tgt_cols else None
    comment_cols = by_role.get("comment", [])
    context_cols = by_role.get("context", [])
    maxlen_cols = by_role.get("max_length", [])
    id_cols = by_role.get("id", [])
    bilingual = tgt_col is not None

    data_rows = sorted_rows[1:] if has_header else sorted_rows
    units: List[DocumentUnit] = []
    for r in data_rows:
        row_cells = rows_map[r]
        src_entry = row_cells.get(src_col)
        src_text = src_entry.source if src_entry is not None else ""
        if not src_text or not src_text.strip():
            continue

        tgt_text = row_cells[tgt_col].source if (tgt_col is not None and tgt_col in row_cells) else ""
        comment_text = "\n".join(
            row_cells[c].source.strip()
            for c in comment_cols
            if c in row_cells and row_cells[c].source.strip()
        )
        context_text = "\n".join(
            row_cells[c].source.strip()
            for c in context_cols
            if c in row_cells and row_cells[c].source.strip()
        )
        max_len: Optional[int] = None
        for c in maxlen_cols:
            if c in row_cells:
                parsed = _parse_max_length(row_cells[c].source)
                if parsed is not None:
                    max_len = parsed
                    break
        row_key = row_cells[id_cols[0]].source.strip() if (id_cols and id_cols[0] in row_cells) else ""

        locked = False
        lock_reason = ""
        if _is_non_translatable_only(src_text, fmt):
            locked = True
            lock_reason = "non_translatable_only"

        has_existing = bilingual and bool(tgt_text.strip())
        translatable = (not locked) and (retranslate_existing or not has_existing)

        units.append(
            DocumentUnit(
                unit_id=f"r{r}",
                source=src_text,
                target=tgt_text,
                comment=comment_text,
                context=context_text,
                max_length=max_len,
                locked=locked,
                lock_reason=lock_reason,
                translatable=translatable,
                meta={
                    "row": r,
                    "source_col": src_col,
                    "target_col": tgt_col if tgt_col is not None else src_col,
                    "key": row_key,
                },
            )
        )

    resolved_mapping = {
        "format": fmt,
        "has_header": has_header,
        "columns": dict(col_roles),
        "source_sha256": sha256,
    }
    lock_summary = summarize_locked_units(units)
    return {
        "status": "ready",
        "needs_mapping": False,
        "format": fmt,
        "bilingual": bilingual,
        "source_sha256": sha256,
        "mapping": resolved_mapping,
        "units": units,
        "locked_by_reason": lock_summary["locked_by_reason"],
        "fully_locked_sheets": lock_summary["fully_locked_sheets"],
    }


def summarize_locked_units(units: Sequence[DocumentUnit]) -> Dict[str, Any]:
    """Summarize locked units by reason and detect worksheets where every unit is locked."""
    by_reason: Dict[str, int] = {}
    sheet_totals: Dict[str, int] = {}
    sheet_locked: Dict[str, Dict[str, int]] = {}
    sheet_order: List[str] = []

    for u in units:
        s_name = str((u.meta or {}).get("sheet") or "")
        if s_name:
            if s_name not in sheet_totals:
                sheet_order.append(s_name)
                sheet_totals[s_name] = 0
                sheet_locked[s_name] = {}
            sheet_totals[s_name] += 1
        if u.locked:
            reason = str(u.lock_reason or "locked")
            by_reason[reason] = by_reason.get(reason, 0) + 1
            if s_name:
                sheet_locked[s_name][reason] = sheet_locked[s_name].get(reason, 0) + 1

    fully_locked_sheets: List[Dict[str, Any]] = []
    for s_name in sheet_order:
        total = sheet_totals[s_name]
        locked_map = sheet_locked[s_name]
        if total > 0 and sum(locked_map.values()) == total:
            fully_locked_sheets.append({
                "sheet": s_name,
                "unit_count": total,
                "reasons": dict(sorted(locked_map.items())),
            })

    return {
        "locked_count": sum(by_reason.values()),
        "locked_by_reason": dict(sorted(by_reason.items())),
        "fully_locked_sheets": fully_locked_sheets,
    }


def _open_xlsx(
    data: bytes,
    doc_mapping: Optional[Mapping[str, Any]],
    *,
    sha256: str,
    retranslate_existing: bool,
) -> Dict[str, Any]:
    entries, sheet_layouts = xlsx.read_with_layout(data)

    # Group entries by sheet in workbook sheet order -> rows -> 0-based col index
    sheet_order: List[str] = []
    sheet_rows: Dict[str, Dict[int, Dict[int, Entry]]] = {}
    sheet_max_col: Dict[str, int] = {}

    for e in entries:
        s_name = str(e.meta["sheet"])
        if s_name not in sheet_rows:
            sheet_order.append(s_name)
            sheet_rows[s_name] = {}
            sheet_max_col[s_name] = -1
        r_num = int(e.meta["row"])
        c_zero = int(e.meta["col"]) - 1
        sheet_rows[s_name].setdefault(r_num, {})[c_zero] = e
        if c_zero > sheet_max_col[s_name]:
            sheet_max_col[s_name] = c_zero

    if not sheet_order:
        return {
            "status": "ready",
            "needs_mapping": False,
            "format": "xlsx",
            "bilingual": False,
            "source_sha256": sha256,
            "mapping": {"format": "xlsx", "sheets": {}, "source_sha256": sha256},
            "skipped_sheets": [],
            "units": [],
            "locked_by_reason": {},
            "fully_locked_sheets": [],
        }

    # Resolve per-sheet mappings
    per_sheet_cfg: Dict[str, Tuple[bool, Dict[int, str]]] = {}
    skipped_sheets: List[str] = []
    if doc_mapping is None:
        suggestions_by_sheet: Dict[str, Any] = {}
        needs_map = False
        for s_name in sheet_order:
            s_rows = sheet_rows[s_name]
            sorted_r = sorted(s_rows.keys())
            mcol = sheet_max_col[s_name]
            first_r = s_rows[sorted_r[0]]
            headers = [first_r[c].source if c in first_r else "" for c in range(mcol + 1)]
            samples = [
                [s_rows[r][c].source if c in s_rows[r] else "" for c in range(mcol + 1)]
                for r in sorted_r[1:21]
            ]
            sugs = col_mapping.suggest(headers, samples)
            val_res = col_mapping.validate(sugs)
            has_undecided = any(s["role"] == "undecided" for s in sugs)
            suggestions_by_sheet[s_name] = {
                "has_header": True,
                "suggestions": sugs,
                "validation": val_res,
            }
            if has_undecided or not val_res["ok"]:
                needs_map = True
            else:
                per_sheet_cfg[s_name] = (True, _normalize_column_roles(sugs))

        if needs_map:
            return {
                "status": "needs_mapping",
                "needs_mapping": True,
                "format": "xlsx",
                "bilingual": False,
                "source_sha256": sha256,
                "suggested_mapping": {
                    "format": "xlsx",
                    "sheets": suggestions_by_sheet,
                },
                "skipped_sheets": [],
                "units": [],
            }
    else:
        sheets_cfg = doc_mapping.get("sheets")
        if sheets_cfg is None and ("columns" in doc_mapping or "skip" in doc_mapping):
            if len(sheet_order) != 1:
                raise EditConflictError("Multi-sheet XLSX requires per-sheet mapping under 'sheets'.")
            sheets_cfg = {sheet_order[0]: doc_mapping}
        if not isinstance(sheets_cfg, Mapping):
            raise EditConflictError("XLSX mapping must provide a 'sheets' dict.")
        for s_name in sheets_cfg:
            if s_name not in sheet_rows:
                raise EditConflictError(f"Mapping references unknown or empty worksheet: {s_name!r}")
        for s_name in sheet_order:
            if s_name not in sheets_cfg:
                raise EditConflictError(f"Missing column mapping for worksheet: {s_name!r}")
            sheet_cfg = sheets_cfg[s_name]
            if not isinstance(sheet_cfg, Mapping):
                raise EditConflictError(f"Mapping for {s_name!r} must be a dict.")
            skip_flag = sheet_cfg.get("skip", False)
            if not isinstance(skip_flag, bool):
                raise EditConflictError(f"'skip' for {s_name!r} must be bool.")
            if skip_flag:
                skipped_sheets.append(s_name)
            else:
                per_sheet_cfg[s_name] = _extract_sheet_mapping(sheet_cfg, label=s_name)
        if len(skipped_sheets) == len(sheet_order):
            raise EditConflictError(
                "Cannot skip all worksheets; at least one worksheet must remain active."
            )

    units: List[DocumentUnit] = []
    any_bilingual = False
    resolved_sheets: Dict[str, Any] = {}
    skipped_set: Set[str] = set(skipped_sheets)

    for s_name in sheet_order:
        if s_name in skipped_set:
            resolved_sheets[s_name] = {"skip": True}
            continue
        has_header, col_roles = per_sheet_cfg[s_name]
        resolved_sheets[s_name] = {"has_header": has_header, "columns": dict(col_roles)}
        by_role = _roles_by_kind(col_roles)
        src_col = by_role["source"][0]
        tgt_cols = by_role.get("target", [])
        tgt_col: Optional[int] = tgt_cols[0] if tgt_cols else None
        comment_cols = by_role.get("comment", [])
        context_cols = by_role.get("context", [])
        maxlen_cols = by_role.get("max_length", [])
        id_cols = by_role.get("id", [])
        is_bilingual = tgt_col is not None
        if is_bilingual:
            any_bilingual = True

        s_rows = sheet_rows[s_name]
        sorted_r = sorted(s_rows.keys())
        data_rows = sorted_r[1:] if has_header else sorted_r
        layout = sheet_layouts.get(s_name)
        write_col_1based = (tgt_col + 1) if tgt_col is not None else (src_col + 1)
        write_col_letters = xlsx._int_to_col_letters(write_col_1based)

        sheet_is_hidden = bool(layout.sheet_hidden) if layout is not None else False
        hidden_rows = layout.hidden_rows if layout is not None else set()
        hidden_col_ranges = layout.hidden_col_ranges if layout is not None else ()
        src_col_hidden = xlsx.is_col_hidden(src_col + 1, hidden_col_ranges) if hidden_col_ranges else False
        write_col_hidden = (
            xlsx.is_col_hidden(write_col_1based, hidden_col_ranges) if hidden_col_ranges else False
        )
        col_is_hidden = src_col_hidden or write_col_hidden
        formula_refs = layout.formula_refs if layout is not None else set()
        formula_rects = layout.formula_rects if layout is not None else ()
        non_text_refs = layout.non_text_refs if layout is not None else set()
        merged_rects = layout.merged_rects if layout is not None else ()

        for r_num in data_rows:
            row_cells = s_rows[r_num]
            src_entry = row_cells.get(src_col)
            if src_entry is None:
                continue
            src_text = src_entry.source
            if not src_text or not src_text.strip():
                continue

            tgt_entry = row_cells.get(tgt_col) if tgt_col is not None else None
            tgt_text = tgt_entry.source if tgt_entry is not None else ""

            comment_parts: List[str] = []
            if src_entry.comment.strip():
                comment_parts.append(src_entry.comment.strip())
            for c in comment_cols:
                if c in row_cells and row_cells[c].source.strip():
                    comment_parts.append(row_cells[c].source.strip())
            comment_text = "\n".join(comment_parts)

            context_text = "\n".join(
                row_cells[c].source.strip()
                for c in context_cols
                if c in row_cells and row_cells[c].source.strip()
            )
            max_len: Optional[int] = None
            for c in maxlen_cols:
                if c in row_cells:
                    parsed = _parse_max_length(row_cells[c].source)
                    if parsed is not None:
                        max_len = parsed
                        break
            row_key = row_cells[id_cols[0]].source.strip() if (id_cols and id_cols[0] in row_cells) else ""

            src_cell_ref = str(src_entry.meta["cell"])
            write_cell_ref = f"{write_col_letters}{r_num}"

            # Locking priority:
            # hidden sheet -> hidden row -> hidden col (from <col> settings) ->
            # unwritable target cell (shared with set_cells, incl. monolingual write-back) ->
            # non-translatable only
            locked = False
            lock_reason = ""
            if sheet_is_hidden or src_entry.meta.get("sheet_hidden"):
                locked = True
                lock_reason = "hidden_sheet"
            elif r_num in hidden_rows or src_entry.meta.get("row_hidden"):
                locked = True
                lock_reason = "hidden_row"
            elif col_is_hidden or src_entry.meta.get("col_hidden") or (
                tgt_entry is not None and tgt_entry.meta.get("col_hidden")
            ):
                locked = True
                lock_reason = "hidden_column"
            else:
                cell_lock = xlsx.target_cell_lock_reason(
                    r_num,
                    write_col_1based,
                    write_cell_ref,
                    formula_refs=formula_refs,
                    non_text_refs=non_text_refs,
                    merged_rects=merged_rects,
                    formula_rects=formula_rects,
                )
                if cell_lock:
                    locked = True
                    lock_reason = cell_lock
                elif _is_non_translatable_only(src_text, "xlsx"):
                    locked = True
                    lock_reason = "non_translatable_only"

            has_existing = is_bilingual and bool(tgt_text.strip())
            translatable = (not locked) and (retranslate_existing or not has_existing)

            units.append(
                DocumentUnit(
                    unit_id=f"{s_name}!{src_cell_ref}",
                    source=src_text,
                    target=tgt_text,
                    comment=comment_text,
                    context=context_text,
                    max_length=max_len,
                    locked=locked,
                    lock_reason=lock_reason,
                    translatable=translatable,
                    meta={
                        "sheet": s_name,
                        "row": r_num,
                        "source_cell": src_cell_ref,
                        "target_cell": write_cell_ref,
                        "bilingual": is_bilingual,
                        "key": row_key,
                    },
                )
            )

    lock_summary = summarize_locked_units(units)
    return {
        "status": "ready",
        "needs_mapping": False,
        "format": "xlsx",
        "bilingual": any_bilingual,
        "source_sha256": sha256,
        "mapping": {"format": "xlsx", "sheets": resolved_sheets, "source_sha256": sha256},
        "skipped_sheets": skipped_sheets,
        "units": units,
        "locked_by_reason": lock_summary["locked_by_reason"],
        "fully_locked_sheets": lock_summary["fully_locked_sheets"],
    }


def _open_key_value_or_bilingual(
    fmt: str,
    data: bytes,
    *,
    sha256: str,
    retranslate_existing: bool,
) -> Dict[str, Any]:
    if fmt == "json":
        entries = json_kv.read(data)
        bilingual = False
    elif fmt == "yaml":
        entries = yaml_kv.read(data)
        bilingual = False
    elif fmt == "po":
        entries = po_file.read(data)
        bilingual = True
    elif fmt == "rpy":
        entries = rpy_file.read(data)
        bilingual = True
    else:
        raise ParseError(f"Unsupported format: {fmt!r}")

    units: List[DocumentUnit] = []
    for e in entries:
        src_text = e.source
        if not src_text or not src_text.strip():
            continue
        tgt_text = e.target if bilingual else ""
        context_text = ""
        if fmt == "po":
            context_text = str(e.meta.get("msgctxt") or "")
        elif fmt == "rpy":
            parts = [str(e.meta.get("label") or ""), str(e.meta.get("speaker") or "")]
            context_text = ":".join(p for p in parts if p)
        elif fmt in ("json", "yaml"):
            context_text = e.key

        locked = False
        lock_reason = ""
        if _is_non_translatable_only(src_text, fmt):
            locked = True
            lock_reason = "non_translatable_only"

        has_existing = bilingual and bool(tgt_text.strip())
        translatable = (not locked) and (retranslate_existing or not has_existing)

        units.append(
            DocumentUnit(
                unit_id=e.entry_id,
                source=src_text,
                target=tgt_text,
                comment=e.comment,
                context=context_text,
                max_length=None,
                locked=locked,
                lock_reason=lock_reason,
                translatable=translatable,
                meta=dict(e.meta),
            )
        )

    lock_summary = summarize_locked_units(units)
    return {
        "status": "ready",
        "needs_mapping": False,
        "format": fmt,
        "bilingual": bilingual,
        "source_sha256": sha256,
        "mapping": {"format": fmt, "source_sha256": sha256},
        "units": units,
        "locked_by_reason": lock_summary["locked_by_reason"],
        "fully_locked_sheets": lock_summary["fully_locked_sheets"],
    }


def open_document(
    filename: str,
    data: bytes,
    mapping: Optional[Mapping[str, Any]] = None,
    *,
    retranslate_existing: bool = False,
) -> Dict[str, Any]:
    """Open a tabular or key-value file into ordered :class:`DocumentUnit` records.

    Pure function: never touches task state, filesystem, or ``core.py``.
    """
    if not isinstance(data, (bytes, bytearray)):
        raise ParseError("Document input must be bytes.")
    raw = bytes(data)
    sha256 = hashlib.sha256(raw).hexdigest()
    fmt = detect_format(filename, raw)

    if fmt in ("csv", "tsv"):
        return _open_csv_or_tsv(
            fmt, raw, mapping, sha256=sha256, retranslate_existing=retranslate_existing
        )
    if fmt == "xlsx":
        return _open_xlsx(
            raw, mapping, sha256=sha256, retranslate_existing=retranslate_existing
        )
    return _open_key_value_or_bilingual(
        fmt, raw, sha256=sha256, retranslate_existing=retranslate_existing
    )


def write_document(
    data: bytes,
    mapping: Optional[Mapping[str, Any]],
    translations: Mapping[str, str],
    *,
    filename: str = "",
    retranslate_existing: bool = False,
    overwrite_unit_ids: Optional[Iterable[str]] = None,
    allow_broken_placeholders: bool = False,
    expected_sha256: Optional[str] = None,
) -> Tuple[bytes, Dict[str, Any]]:
    """Write translated units back into *data* losslessly and return ``(new_bytes, report)``.

    Raises :class:`EditConflictError` (writing nothing) when:
    - The file content digest does not match ``expected_sha256`` / ``mapping["source_sha256"]``.
    - The mapping is invalid or incomplete.
    - Any translation or ``overwrite_unit_ids`` entry targets an unknown or locked unit.
    """
    if not isinstance(data, (bytes, bytearray)):
        raise ParseError("Document input must be bytes.")
    raw = bytes(data)
    actual_sha256 = hashlib.sha256(raw).hexdigest()

    # Verify content digest guard
    req_sha = expected_sha256
    if req_sha is None and isinstance(mapping, Mapping):
        raw_sha = mapping.get("source_sha256")
        if isinstance(raw_sha, str) and raw_sha.strip():
            req_sha = raw_sha.strip()
    if req_sha is not None and req_sha != actual_sha256:
        raise EditConflictError(
            "Source file content digest mismatch: file has changed since open_document."
        )

    # Determine format from mapping["format"] or filename/content
    fmt = ""
    if isinstance(mapping, Mapping) and mapping.get("format"):
        fmt = str(mapping["format"]).strip().lower().lstrip(".")
        if fmt == "yml":
            fmt = "yaml"
    if not fmt:
        fmt = detect_format(filename, raw)

    if fmt in ("csv", "tsv", "xlsx") and mapping is None:
        raise EditConflictError(f"Explicit column mapping is required to write {fmt!r} documents.")

    doc_fname = filename or f"document.{fmt}"
    opened = open_document(
        doc_fname,
        raw,
        mapping if fmt in ("csv", "tsv", "xlsx") else None,
        retranslate_existing=retranslate_existing,
    )
    if opened["needs_mapping"]:
        raise EditConflictError("Document mapping is incomplete or undecided.")

    units: List[DocumentUnit] = opened["units"]
    unit_by_id: Dict[str, DocumentUnit] = {u.unit_id: u for u in units}
    is_bilingual = bool(opened["bilingual"])

    # Validate overwrite_unit_ids up front before writing anything
    overwrite_set: Set[str] = set()
    if overwrite_unit_ids is not None:
        if isinstance(overwrite_unit_ids, (str, bytes)) or not isinstance(
            overwrite_unit_ids, Iterable
        ):
            raise EditConflictError("overwrite_unit_ids must be an iterable of unit_id strings.")
        for uid in overwrite_unit_ids:
            if not isinstance(uid, str) or uid not in unit_by_id:
                raise EditConflictError(f"Unknown unit_id in overwrite_unit_ids: {uid!r}")
            unit = unit_by_id[uid]
            if unit.locked:
                raise EditConflictError(
                    f"Cannot overwrite locked unit {uid!r} (reason: {unit.lock_reason})."
                )
            overwrite_set.add(uid)

    # Validate every requested translation target up front before writing anything
    if not isinstance(translations, Mapping):
        raise EditConflictError("translations must be a mapping of {unit_id: text}.")
    for uid, new_text in translations.items():
        if not isinstance(uid, str) or uid not in unit_by_id:
            raise EditConflictError(f"Unknown unit_id in translations: {uid!r}")
        if not isinstance(new_text, str):
            raise EditConflictError(f"Translation for {uid!r} must be str.")
        unit = unit_by_id[uid]
        if unit.locked:
            raise EditConflictError(
                f"Cannot write to locked unit {uid!r} (reason: {unit.lock_reason})."
            )

    accepted: Dict[str, str] = {}
    skipped: List[Dict[str, Any]] = []
    placeholder_issues: List[Dict[str, Any]] = []
    length_issues_list: List[Dict[str, Any]] = []
    formula_risks: List[Dict[str, Any]] = []

    for uid, new_text in translations.items():
        unit = unit_by_id[uid]
        unit_bilingual = bool(unit.meta.get("bilingual", is_bilingual))

        # Preserve existing translation unless retranslate_existing=True or explicitly authorized
        allow_overwrite = retranslate_existing or (uid in overwrite_set)
        if unit_bilingual and unit.target.strip() and not allow_overwrite:
            skipped.append({"unit_id": uid, "reason": "existing_translation_preserved"})
            continue

        final_text = _restore_whitespace_and_newlines(
            unit.source, new_text, unit.target if unit_bilingual else ""
        )

        # Placeholder & tag protection check
        cmp_res = protect.compare(unit.source, final_text, fmt)
        if not cmp_res["ok"]:
            placeholder_issues.append({
                "unit_id": uid,
                "missing": cmp_res["missing"],
                "extra": cmp_res["extra"],
                "malformed": cmp_res["malformed"],
            })
            if not allow_broken_placeholders:
                skipped.append({"unit_id": uid, "reason": "broken_placeholders"})
                continue

        # Length check (report-only, never modifies translation)
        if unit.max_length is not None:
            len_res = col_mapping.length_issues(
                [{"entry_id": uid, "target": final_text}],
                {uid: unit.max_length},
                fmt=fmt,
            )
            if len_res:
                issue = dict(len_res[0])
                issue["unit_id"] = uid
                length_issues_list.append(issue)

        accepted[uid] = final_text

    if not accepted:
        out_bytes = raw
    elif fmt in ("csv", "tsv"):
        delim = "\t" if fmt == "tsv" else ","
        cell_edits: Dict[Tuple[int, int], str] = {}
        for uid, val in accepted.items():
            u = unit_by_id[uid]
            cell_edits[(int(u.meta["row"]), int(u.meta["target_col"]))] = val
        out_bytes, csv_rep = csv_tsv.set_cells(raw, cell_edits, delimiter=delim)
        formula_risks = list(csv_rep.get("formula_risks") or [])
    elif fmt == "xlsx":
        xlsx_edits: Dict[str, str] = {}
        style_sources: Dict[str, str] = {}
        for uid, val in accepted.items():
            u = unit_by_id[uid]
            s_name = str(u.meta["sheet"])
            tgt_ref = str(u.meta["target_cell"])
            src_ref = str(u.meta["source_cell"])
            target_key = f"{s_name}!{tgt_ref}"
            xlsx_edits[target_key] = val
            if tgt_ref != src_ref:
                style_sources[target_key] = src_ref
        out_bytes = xlsx.set_cells(raw, xlsx_edits, style_sources=style_sources)
    elif fmt == "json":
        out_bytes = json_kv.write(raw, accepted)
    elif fmt == "yaml":
        out_bytes = yaml_kv.write(raw, accepted)
    elif fmt == "po":
        out_bytes = po_file.write(raw, accepted, clear_fuzzy=True)
    elif fmt == "rpy":
        out_bytes = rpy_file.write(raw, accepted)
    else:
        raise TabularError(f"Unsupported format: {fmt!r}")

    report = {
        "format": fmt,
        "written_count": len(accepted),
        "skipped_count": len(skipped),
        "skipped": skipped,
        "skipped_sheets": list(opened.get("skipped_sheets") or []),
        "placeholder_issues": placeholder_issues,
        "length_issues": length_issues_list,
        "formula_risks": formula_risks,
        "source_sha256": actual_sha256,
        "output_sha256": hashlib.sha256(out_bytes).hexdigest(),
    }
    return out_bytes, report


__all__ = [
    "DocumentUnit",
    "detect_format",
    "open_document",
    "write_document",
]
