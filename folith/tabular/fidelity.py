"""Read-only delivery fidelity verification for all 7 tabular/key-value formats (#1097).

Independently re-opens both source and exported deliverables to verify:
1. Unit IDs and ordering match identically.
2. Every non-target cell / key / comment / formatting / skipped XLSX sheet XML is untouched.
3. Every translated target cell equals the task's expected translation (after
   whitespace/newline restoration).

Outputs contain only stable ASCII codes, integers, and booleans.
"""
from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple

from lxml import etree as LET

from . import common, csv_tsv, document, json_kv, pipeline as tab_pipe, po_file, rpy_file, xlsx, yaml_kv

TABULAR_FIDELITY_FORMATS: Tuple[str, ...] = (
    "csv",
    "tsv",
    "json",
    "po",
    "rpy",
    "yaml",
    "xlsx",
)

#: Explicit allowlist of XLSX archive parts & worksheet XML regions that
#: surgical write-back (``folith.tabular.xlsx.set_cells``) is permitted to
#: modify.  Every other ZIP entry (styles, workbook/definedNames, comments,
#: charts, drawings, themes, skipped worksheets, rels, content types, etc.)
#: MUST match byte-for-byte, and every other region of an active worksheet XML
#: (column widths/hidden flags, row hidden/height attributes, non-target cells,
#: mergeCells, dataValidations, conditionalFormatting, sheetViews, pageSetup,
#: etc.) MUST remain identical to the source.
XLSX_ALLOWED_MUTATIONS: Tuple[Tuple[str, str], ...] = (
    (
        "active_worksheet_target_cells",
        "Target <c> elements on active worksheets whose unit was translated: "
        "value (<v>/<is>) and string type (t='s'|'inlineStr') are updated, or a "
        "missing target <c>/<row> is inserted in row/column order while preserving "
        "existing style attribute s (or cloning s from the source cell when newly inserted).",
    ),
    (
        "active_worksheet_dimension",
        "The <dimension ref='...'/> element on an active worksheet may expand "
        "its bounding rectangle when newly inserted target cells extend beyond "
        "the source worksheet's original range.",
    ),
    (
        "shared_strings_append",
        "xl/sharedStrings.xml may append new <si> items at the end (and update "
        "sst count/uniqueCount) when existing shared-string target cells are "
        "updated; all pre-existing <si> items at indices 0..N-1 MUST stay identical.",
    ),
)

_TAG_DIMENSION = f"{{{xlsx._MAIN_NS}}}dimension"

_ROW_STATUSES: Tuple[str, ...] = ("preserved", "locked", "pending", "unsupported")


def _empty_summary() -> Dict[str, int]:
    return {s: 0 for s in _ROW_STATUSES}


def _not_checked(
    src_fmt: str,
    exp_fmt: str,
    *,
    status: str = "not_checked",
    reason: str = "",
) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "status": status,
        "checked": False,
        "ok": False,
        "source_format": src_fmt,
        "exported_format": exp_fmt,
        "has_translated_content": False,
        "summary": _empty_summary(),
        "rows": [],
        "report_discrepancies": [],
    }
    if reason:
        out["reason"] = reason
    return out


def _mask_spans(text: str, spans: Sequence[Tuple[int, int, str]]) -> Optional[str]:
    ordered = sorted(spans, key=lambda item: (item[0], item[1]))
    for idx in range(1, len(ordered)):
        prev_s, prev_e, _ = ordered[idx - 1]
        cur_s, cur_e, _ = ordered[idx]
        if cur_s < prev_e or (cur_s == prev_s and cur_e == prev_e):
            return None
    pieces: List[str] = []
    cursor = 0
    for start, end, repl in ordered:
        if start < 0 or end > len(text) or start > end:
            return None
        if start > cursor:
            pieces.append(text[cursor:start])
        pieces.append(repl)
        cursor = end
    if cursor < len(text):
        pieces.append(text[cursor:])
    return "".join(pieces)


def _check_span_anchored_non_target(
    fmt: str,
    source_bytes: bytes,
    exported_bytes: bytes,
    writable_ids: Set[str],
) -> int:
    """Return number of non-target mismatches for json/yaml/po/rpy via exact span masking."""
    mod_map = {
        "json": json_kv,
        "yaml": yaml_kv,
        "po": po_file,
        "rpy": rpy_file,
    }
    mod = mod_map[fmt]
    src_text, src_enc, src_bom = common.decode_strict(source_bytes)
    exp_text, exp_enc, exp_bom = common.decode_strict(exported_bytes)
    mismatches = 0
    if (src_enc, src_bom) != (exp_enc, exp_bom):
        mismatches += 1

    src_entries = mod.read(source_bytes)
    exp_entries = mod.read(exported_bytes)
    if [e.entry_id for e in exp_entries] != [e.entry_id for e in src_entries]:
        return mismatches + 1

    src_spans: List[Tuple[int, int, str]] = []
    exp_spans: List[Tuple[int, int, str]] = []
    seen_fuzzy: Set[Tuple[int, int]] = set()
    for se, ee in zip(src_entries, exp_entries):
        if se.entry_id in writable_ids:
            token = f"\x00TARGET:{se.entry_id}\x00"
            src_spans.append((se.start, se.end, token))
            exp_spans.append((ee.start, ee.end, token))
            if fmt == "po":
                for f_start, f_end, f_repl in se.meta.get("fuzzy_flag_spans") or ():
                    key = (int(f_start), int(f_end))
                    if key not in seen_fuzzy:
                        seen_fuzzy.add(key)
                        src_spans.append((int(f_start), int(f_end), str(f_repl)))

    src_skel = _mask_spans(src_text, src_spans)
    exp_skel = _mask_spans(exp_text, exp_spans)
    if src_skel is None or exp_skel is None or src_skel != exp_skel:
        mismatches += 1
    return mismatches


def _check_csv_tsv_non_target(
    fmt: str,
    source_bytes: bytes,
    exported_bytes: bytes,
    src_units: Sequence[document.DocumentUnit],
    writable_ids: Set[str],
) -> int:
    delim = "\t" if fmt == "tsv" else ","
    _src_text, src_enc, src_bom = common.decode_strict(source_bytes)
    _exp_text, exp_enc, exp_bom = common.decode_strict(exported_bytes)
    mismatches = 0
    if (src_enc, src_bom) != (exp_enc, exp_bom):
        mismatches += 1

    src_entries = csv_tsv.read(source_bytes, delimiter=delim)
    exp_entries = csv_tsv.read(exported_bytes, delimiter=delim)

    src_cells: Dict[Tuple[int, int], str] = {
        (int(e.meta["row"]), int(e.meta["col"])): e.source for e in src_entries
    }
    exp_cells: Dict[Tuple[int, int], str] = {
        (int(e.meta["row"]), int(e.meta["col"])): e.source for e in exp_entries
    }

    writable_coords: Set[Tuple[int, int]] = set()
    writable_max_col_by_row: Dict[int, int] = {}
    for u in src_units:
        if u.unit_id in writable_ids:
            r = int(u.meta["row"])
            c = int(u.meta["target_col"])
            writable_coords.add((r, c))
            if c > writable_max_col_by_row.get(r, -1):
                writable_max_col_by_row[r] = c

    for coord in set(src_cells) | set(exp_cells):
        if coord in writable_coords:
            continue
        r, c = coord
        in_src = coord in src_cells
        in_exp = coord in exp_cells
        if in_src and in_exp:
            if src_cells[coord] != exp_cells[coord]:
                mismatches += 1
        elif in_exp and not in_src:
            # Allow empty comma/tab padding cells created to reach a writable target column
            max_tc = writable_max_col_by_row.get(r, -1)
            if not (exp_cells[coord] == "" and c < max_tc):
                mismatches += 1
        else:
            mismatches += 1
    return mismatches


def _canonical_xml(el: Any) -> bytes:
    """Canonical XML serialization (attribute-order invariant) for strict structural comparison."""
    try:
        return LET.tostring(el, method="c14n2")
    except Exception:  # noqa: BLE001
        return LET.tostring(el, method="c14n")


def _row_number(row_el: Any, fallback: int) -> int:
    raw = str(row_el.get("r") or "").strip()
    return int(raw) if raw.isdigit() else fallback


def _check_xlsx_active_sheet_xml(
    src_xml: bytes,
    exp_xml: bytes,
    sheet_path: str,
    writable_refs: Set[str],
    source_cell_by_target_ref: Mapping[str, str],
) -> int:
    """Verify every non-target region of an active worksheet XML matches source strictly.

    Permits ONLY the mutations listed in :data:`XLSX_ALLOWED_MUTATIONS`:
    - target ``<c>`` value/type updates (while preserving style ``s``),
    - insertion of missing target ``<c>`` / ``<row>`` elements (cloning ``s`` from source cell),
    - ``<dimension>`` range expansion.
    Everything else (``<cols>`` widths/hidden, ``<row>`` attributes like ``hidden``/``ht``,
    ``<mergeCells>``, ``<dataValidations>``, ``<conditionalFormatting>``, non-target ``<c>``
    elements and styles, etc.) must match the source identically.
    """
    mismatches = 0
    src_root = xlsx._xml_parse(src_xml, context=f"source:{sheet_path}")
    exp_root = xlsx._xml_parse(exp_xml, context=f"exported:{sheet_path}")

    if src_root.tag != exp_root.tag or dict(src_root.attrib) != dict(exp_root.attrib):
        mismatches += 1

    # 1. Compare every non-<sheetData>, non-<dimension> child in exact order
    src_other = [
        ch for ch in src_root
        if ch.tag not in (xlsx._TAG_SHEET_DATA, _TAG_DIMENSION)
    ]
    exp_other = [
        ch for ch in exp_root
        if ch.tag not in (xlsx._TAG_SHEET_DATA, _TAG_DIMENSION)
    ]
    if len(src_other) != len(exp_other):
        mismatches += 1
    else:
        for sc, ec in zip(src_other, exp_other):
            if _canonical_xml(sc) != _canonical_xml(ec):
                mismatches += 1

    # 2. Compare <sheetData> attributes, rows, row attributes, non-target cells, and target styles
    src_sd = src_root.find(xlsx._TAG_SHEET_DATA)
    exp_sd = exp_root.find(xlsx._TAG_SHEET_DATA)
    if src_sd is None or exp_sd is None:
        if src_sd is not exp_sd:
            mismatches += 1
        return mismatches
    if dict(src_sd.attrib) != dict(exp_sd.attrib):
        mismatches += 1

    src_rows: Dict[int, Any] = {}
    src_row_order: List[int] = []
    src_styles_by_ref: Dict[str, Optional[str]] = {}
    implicit = 0
    for row_el in src_sd.findall(xlsx._TAG_ROW):
        r_num = _row_number(row_el, implicit + 1)
        implicit = r_num
        src_rows[r_num] = row_el
        src_row_order.append(r_num)
        for c_el in row_el.findall(xlsx._TAG_C):
            ref = str(c_el.get("r") or "").upper()
            if ref:
                src_styles_by_ref[ref] = c_el.get("s")

    exp_rows: Dict[int, Any] = {}
    exp_row_order: List[int] = []
    implicit = 0
    for row_el in exp_sd.findall(xlsx._TAG_ROW):
        r_num = _row_number(row_el, implicit + 1)
        implicit = r_num
        exp_rows[r_num] = row_el
        exp_row_order.append(r_num)

    # Row order must stay strictly ascending and preserve every source row
    if exp_row_order != sorted(exp_row_order):
        mismatches += 1

    for r_num in sorted(set(src_rows) | set(exp_rows)):
        s_row = src_rows.get(r_num)
        e_row = exp_rows.get(r_num)
        if s_row is not None and e_row is None:
            mismatches += 1
            continue
        if s_row is None and e_row is not None:
            # Newly inserted row allowed ONLY when every cell in it is a writable target cell
            e_cells = list(e_row.findall(xlsx._TAG_C))
            if not e_cells or any(str(c.get("r") or "").upper() not in writable_refs for c in e_cells):
                mismatches += 1
            continue

        # Both source and exported have this row: all row attributes (hidden, ht, s, etc.) must match
        if dict(s_row.attrib) != dict(e_row.attrib):
            mismatches += 1

        s_cells = {str(c.get("r") or "").upper(): c for c in s_row.findall(xlsx._TAG_C)}
        e_cells = {str(c.get("r") or "").upper(): c for c in e_row.findall(xlsx._TAG_C)}
        for ref in set(s_cells) | set(e_cells):
            sc = s_cells.get(ref)
            ec = e_cells.get(ref)
            if ref in writable_refs:
                if ec is None:
                    mismatches += 1
                    continue
                # Preserve existing style attribute s (or cloned source-cell style if newly inserted)
                if sc is not None:
                    if ec.get("s") != sc.get("s"):
                        mismatches += 1
                else:
                    src_ref = source_cell_by_target_ref.get(ref, "")
                    expected_s = src_styles_by_ref.get(src_ref) if src_ref else None
                    if expected_s is not None and ec.get("s") != expected_s:
                        mismatches += 1
            else:
                if sc is None or ec is None or _canonical_xml(sc) != _canonical_xml(ec):
                    mismatches += 1

    return mismatches


def _check_xlsx_shared_strings_append_only(src_sst_xml: bytes, exp_sst_xml: bytes, sst_path: str) -> int:
    """Verify xl/sharedStrings.xml only appended new <si> items and kept 0..N-1 identical."""
    src_root = xlsx._xml_parse(src_sst_xml, context=f"source:{sst_path}")
    exp_root = xlsx._xml_parse(exp_sst_xml, context=f"exported:{sst_path}")
    src_sis = list(src_root.findall(xlsx._TAG_SI))
    exp_sis = list(exp_root.findall(xlsx._TAG_SI))
    if len(exp_sis) < len(src_sis):
        return 1
    mismatches = 0
    for sc, ec in zip(src_sis, exp_sis):
        if _canonical_xml(sc) != _canonical_xml(ec):
            mismatches += 1
    return mismatches


def _check_xlsx_non_target_and_skipped(
    source_bytes: bytes,
    exported_bytes: bytes,
    norm_mapping: Mapping[str, Any],
    src_units: Sequence[document.DocumentUnit],
    writable_ids: Set[str],
) -> Tuple[int, int, int]:
    """Return ``(non_target_mismatches, skipped_sheets_checked, skipped_sheets_mismatches)``."""
    non_target_mismatches = 0
    skipped_checked = 0
    skipped_mismatches = 0

    writable_by_sheet: Dict[str, Set[str]] = {}
    src_cell_map_by_sheet: Dict[str, Dict[str, str]] = {}
    for u in src_units:
        if u.unit_id in writable_ids:
            s_name = str(u.meta["sheet"])
            tgt_ref = str(u.meta["target_cell"]).upper()
            src_ref = str(u.meta.get("source_cell") or "").upper()
            writable_by_sheet.setdefault(s_name, set()).add(tgt_ref)
            if src_ref:
                src_cell_map_by_sheet.setdefault(s_name, {})[tgt_ref] = src_ref

    sheets_cfg = norm_mapping.get("sheets") if isinstance(norm_mapping.get("sheets"), Mapping) else {}
    skipped_sheet_names = [
        str(s_name)
        for s_name, cfg in sheets_cfg.items()
        if isinstance(cfg, Mapping) and bool(cfg.get("skip"))
    ]
    skipped_set = set(skipped_sheet_names)

    with xlsx._BudgetedZip(source_bytes) as src_bz, xlsx._BudgetedZip(exported_bytes) as exp_bz:
        _src_wb, src_sheets, src_sst_path = xlsx._load_workbook_structure(src_bz)
        _exp_wb, exp_sheets, exp_sst_path = xlsx._load_workbook_structure(exp_bz)

        if [s.name for s in exp_sheets] != [s.name for s in src_sheets]:
            non_target_mismatches += 1

        src_sheet_map = {s.name: s for s in src_sheets}
        exp_sheet_map = {s.name: s for s in exp_sheets}
        skipped_paths: Set[str] = set()

        # 1. Skipped sheets MUST match byte-for-byte at the ZIP part level
        for s_name in skipped_sheet_names:
            skipped_checked += 1
            src_info = src_sheet_map.get(s_name)
            exp_info = exp_sheet_map.get(s_name)
            if src_info is None or exp_info is None:
                skipped_mismatches += 1
                continue
            skipped_paths.add(src_info.path)
            if src_bz.read_entry(src_info.path) != exp_bz.read_entry(exp_info.path):
                skipped_mismatches += 1

        # 2. Identify the exact set of ZIP parts allowed to mutate (per XLSX_ALLOWED_MUTATIONS)
        active_written_by_path: Dict[str, Tuple[str, Set[str]]] = {}
        for s_info in src_sheets:
            if s_info.name in skipped_set:
                continue
            refs = writable_by_sheet.get(s_info.name)
            if refs:
                active_written_by_path[s_info.path] = (s_info.name, refs)

        allowed_mutated_paths: Set[str] = set(active_written_by_path.keys())
        if active_written_by_path and src_sst_path is not None:
            allowed_mutated_paths.add(src_sst_path)

        # 3. ZIP member set and byte-for-byte check for EVERY non-allowed part
        # (styles.xml, workbook.xml / definedNames, comments, charts, drawings,
        #  themes, rels, content types, untouched active worksheets, etc.)
        src_part_names = [info.filename for info in src_bz.infolist]
        exp_part_names = [info.filename for info in exp_bz.infolist]
        if set(src_part_names) != set(exp_part_names):
            non_target_mismatches += 1

        for part_name in set(src_part_names) & set(exp_part_names):
            if part_name in skipped_paths:
                continue  # Already counted under skipped_sheets_mismatch_count
            if part_name in allowed_mutated_paths:
                continue
            if src_bz.read_entry(part_name) != exp_bz.read_entry(part_name):
                non_target_mismatches += 1

        # 4. sharedStrings.xml: only append allowed; existing 0..N-1 entries must be identical
        if src_sst_path is not None and src_sst_path in allowed_mutated_paths:
            if exp_sst_path != src_sst_path or not exp_bz.has(src_sst_path):
                non_target_mismatches += 1
            else:
                src_sst_bytes = src_bz.read_entry(src_sst_path)
                exp_sst_bytes = exp_bz.read_entry(src_sst_path)
                if src_sst_bytes != exp_sst_bytes:
                    non_target_mismatches += _check_xlsx_shared_strings_append_only(
                        src_sst_bytes, exp_sst_bytes, src_sst_path
                    )

        # 5. Active written worksheets: strict XML structural check outside target cells
        for s_path, (s_name, writable_refs) in active_written_by_path.items():
            exp_info = exp_sheet_map.get(s_name)
            if exp_info is None or not exp_bz.has(exp_info.path):
                non_target_mismatches += 1
                continue
            non_target_mismatches += _check_xlsx_active_sheet_xml(
                src_bz.read_entry(s_path),
                exp_bz.read_entry(exp_info.path),
                s_path,
                writable_refs,
                src_cell_map_by_sheet.get(s_name, {}),
            )

    return non_target_mismatches, skipped_checked, skipped_mismatches


def inspect_tabular_delivery_fidelity(
    state: Mapping[str, Any] | None,
    source_bytes: bytes,
    exported_bytes: bytes,
    *,
    fmt: str,
    source_filename: str = "",
    exported_filename: str = "",
    exporter_report: Mapping[str, Any] | None = None,
) -> Dict[str, Any]:
    """Verify tabular/key-value delivery fidelity independently against source & task state."""
    del exporter_report  # Never trust self-reported exporter counts.

    if not isinstance(state, Mapping) or not isinstance(state.get("tabular"), Mapping):
        return _not_checked(fmt, fmt, reason="missing_tabular_state")

    tab = state["tabular"]
    retranslate = bool(tab.get("retranslate_existing", False))
    raw_mapping = tab.get("mapping")
    if fmt in ("csv", "tsv", "xlsx"):
        if not tab.get("mapping_confirmed") or not isinstance(raw_mapping, Mapping):
            return _not_checked(fmt, fmt, reason="missing_tabular_mapping")
        norm_mapping: Optional[Dict[str, Any]] = tab_pipe._normalize_mapping_for_open(raw_mapping)
    else:
        norm_mapping = (
            tab_pipe._normalize_mapping_for_open(raw_mapping)
            if isinstance(raw_mapping, Mapping)
            else None
        )

    src_fname = source_filename or str(state.get("filename") or f"source.{fmt}")
    exp_fname = exported_filename or f"translation.{fmt}"

    try:
        opened_src = document.open_document(
            src_fname,
            source_bytes,
            mapping=norm_mapping if fmt in ("csv", "tsv", "xlsx") else None,
            retranslate_existing=retranslate,
        )
    except Exception:  # noqa: BLE001
        return _not_checked(fmt, fmt, status="corrupt_source", reason="corrupt_source")

    if opened_src.get("needs_mapping"):
        return _not_checked(fmt, fmt, reason="mapping_incomplete")

    try:
        opened_exp = document.open_document(
            exp_fname,
            exported_bytes,
            mapping=norm_mapping if fmt in ("csv", "tsv", "xlsx") else None,
            retranslate_existing=retranslate,
        )
    except Exception:  # noqa: BLE001
        return _not_checked(fmt, fmt, status="corrupt_output", reason="corrupt_output")

    if opened_exp.get("needs_mapping"):
        return _not_checked(fmt, fmt, reason="mapping_incomplete")

    src_units: List[document.DocumentUnit] = list(opened_src.get("units") or [])
    exp_units: List[document.DocumentUnit] = list(opened_exp.get("units") or [])
    if not src_units:
        return _not_checked(fmt, fmt, reason="no_units")

    pairs = list(state.get("pairs") or [])
    if not pairs:
        return _not_checked(fmt, fmt, reason="missing_pairs")

    src_ids = [u.unit_id for u in src_units]
    exp_ids = [u.unit_id for u in exp_units]
    unit_order_match = exp_ids == src_ids
    state_unit_ids = list(tab.get("unit_ids") or [])
    if state_unit_ids and state_unit_ids != src_ids:
        unit_order_match = False

    # Map pairs to unit_ids (strict external_id when present)
    pair_by_uid: Dict[str, Mapping[str, Any]] = {}
    has_external_ids = any(
        isinstance(p, Mapping)
        and isinstance(p.get("external_segment"), Mapping)
        and bool(p["external_segment"].get("external_id"))
        for p in pairs
    )
    if has_external_ids:
        for p in pairs:
            if isinstance(p, Mapping):
                ext = p.get("external_segment")
                if isinstance(ext, Mapping) and ext.get("external_id"):
                    pair_by_uid[str(ext["external_id"])] = p
    elif len(pairs) == len(src_units):
        for u, p in zip(src_units, pairs):
            if isinstance(p, Mapping):
                pair_by_uid[u.unit_id] = p
    else:
        return _not_checked(fmt, fmt, reason="pair_alignment_unavailable")

    exp_by_id: Dict[str, document.DocumentUnit] = {u.unit_id: u for u in exp_units}
    is_doc_bilingual = bool(opened_src.get("bilingual"))

    writable_ids: Set[str] = set()
    checked_target_units = 0
    matched_target_units = 0
    mismatched_target_units = 0
    unwritten_target_units = 0
    untranslated_ids: List[str] = []
    non_target_mismatch_count = 0
    distinct_written_targets = 0

    for u in src_units:
        unit_bilingual = bool(u.meta.get("bilingual", is_doc_bilingual))
        src_cell_val = u.target if unit_bilingual else u.source
        pair = pair_by_uid.get(u.unit_id)

        will_write = False
        expected_val = src_cell_val
        is_locked = bool(u.locked) or (pair is not None and bool(pair.get("readonly")))
        if not is_locked:
            tgt = str((pair or {}).get("target") or "")
            if not tgt.strip():
                untranslated_ids.append(u.unit_id)
            else:
                has_existing = unit_bilingual and bool(u.target.strip())
                if (
                    has_existing
                    and tgt == u.target
                    and not (pair or {}).get("human_edited")
                    and not retranslate
                ):
                    will_write = False
                    expected_val = u.target
                else:
                    will_write = True
                    expected_val = document._restore_whitespace_and_newlines(
                        u.source, tgt, u.target if unit_bilingual else ""
                    )

        exp_u = exp_by_id.get(u.unit_id)
        if will_write:
            writable_ids.add(u.unit_id)
            checked_target_units += 1
            if exp_u is None:
                mismatched_target_units += 1
                unwritten_target_units += 1
            else:
                actual_val = exp_u.target if unit_bilingual else exp_u.source
                if actual_val == expected_val:
                    matched_target_units += 1
                    if actual_val != src_cell_val or (unit_bilingual and bool(actual_val.strip())):
                        distinct_written_targets += 1
                else:
                    mismatched_target_units += 1
                    if actual_val == src_cell_val:
                        unwritten_target_units += 1
        else:
            if exp_u is None:
                non_target_mismatch_count += 1
            else:
                actual_val = exp_u.target if unit_bilingual else exp_u.source
                if actual_val != expected_val:
                    non_target_mismatch_count += 1

    # Non-target content & skipped-sheet verification
    skipped_sheets_checked = 0
    skipped_sheets_mismatch_count = 0
    try:
        if fmt in ("json", "yaml", "po", "rpy"):
            non_target_mismatch_count += _check_span_anchored_non_target(
                fmt, source_bytes, exported_bytes, writable_ids
            )
        elif fmt in ("csv", "tsv"):
            non_target_mismatch_count += _check_csv_tsv_non_target(
                fmt, source_bytes, exported_bytes, src_units, writable_ids
            )
        elif fmt == "xlsx":
            nt_m, sk_c, sk_m = _check_xlsx_non_target_and_skipped(
                source_bytes,
                exported_bytes,
                opened_src["mapping"],
                src_units,
                writable_ids,
            )
            non_target_mismatch_count += nt_m
            skipped_sheets_checked = sk_c
            skipped_sheets_mismatch_count = sk_m
    except Exception:  # noqa: BLE001
        return _not_checked(fmt, fmt, status="corrupt_output", reason="corrupt_output")

    untranslated_count = len(untranslated_ids)
    has_translated = bool(
        checked_target_units > 0
        and matched_target_units > 0
        and distinct_written_targets > 0
    )
    all_checks_pass = bool(
        has_translated
        and untranslated_count == 0
        and unit_order_match
        and mismatched_target_units == 0
        and unwritten_target_units == 0
        and non_target_mismatch_count == 0
        and skipped_sheets_mismatch_count == 0
    )
    if not has_translated:
        top_status = "missing_translation"
    elif untranslated_count > 0:
        top_status = "untranslated"
    else:
        top_status = "checked"

    return {
        "status": top_status,
        "checked": True,
        "ok": all_checks_pass,
        "source_format": fmt,
        "exported_format": fmt,
        "has_translated_content": has_translated,
        "translated_sample_matched": matched_target_units,
        "translated_sample_total": checked_target_units,
        "summary": _empty_summary(),
        "rows": [],
        "report_discrepancies": [],
        "tabular": {
            "source_unit_count": len(src_units),
            "exported_unit_count": len(exp_units),
            "unit_order_match": unit_order_match,
            "checked_target_units": checked_target_units,
            "matched_target_units": matched_target_units,
            "mismatched_target_units": mismatched_target_units,
            "unwritten_target_units": unwritten_target_units,
            "untranslated_count": untranslated_count,
            "untranslated_unit_ids": untranslated_ids[:20],
            "non_target_mismatch_count": non_target_mismatch_count,
            "skipped_sheets_checked": skipped_sheets_checked,
            "skipped_sheets_mismatch_count": skipped_sheets_mismatch_count,
        },
    }


__all__ = [
    "TABULAR_FIDELITY_FORMATS",
    "XLSX_ALLOWED_MUTATIONS",
    "inspect_tabular_delivery_fidelity",
]
