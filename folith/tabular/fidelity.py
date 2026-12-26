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


def _xlsx_cell_signature(
    c_el: Any,
    sst: Sequence[xlsx._SharedStringItem],
) -> Tuple[str, str, str, str]:
    c_type = str(c_el.get("t") or "")
    c_style = str(c_el.get("s") or "")
    f_el = c_el.find(xlsx._TAG_F)
    formula_txt = (f_el.text or "") if f_el is not None else ""
    if c_type == "s":
        v_el = c_el.find(xlsx._TAG_V)
        raw_idx = (v_el.text or "").strip() if v_el is not None else ""
        try:
            idx = int(raw_idx)
            val_txt = sst[idx].text if 0 <= idx < len(sst) else f"__bad_sst:{raw_idx}"
        except ValueError:
            val_txt = f"__bad_sst:{raw_idx}"
    elif c_type == "inlineStr":
        is_el = c_el.find(xlsx._TAG_IS)
        if is_el is not None:
            val_txt, _rich, _rpr = xlsx._extract_rich_container(is_el)
        else:
            val_txt = ""
    else:
        v_el = c_el.find(xlsx._TAG_V)
        val_txt = (v_el.text or "") if v_el is not None else ""
    return (c_type, c_style, formula_txt, val_txt)


def _xlsx_sheet_cells(
    sheet_xml: bytes,
    sst: Sequence[xlsx._SharedStringItem],
    context: str,
) -> Dict[str, Tuple[str, str, str, str]]:
    root = xlsx._xml_parse(sheet_xml, context=context)
    sheet_data = root.find(xlsx._TAG_SHEET_DATA)
    if sheet_data is None:
        return {}
    cells: Dict[str, Tuple[str, str, str, str]] = {}
    for row_el in sheet_data.findall(xlsx._TAG_ROW):
        for c_el in row_el.findall(xlsx._TAG_C):
            ref = str(c_el.get("r") or "").upper()
            if ref:
                cells[ref] = _xlsx_cell_signature(c_el, sst)
    return cells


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
    for u in src_units:
        if u.unit_id in writable_ids:
            s_name = str(u.meta["sheet"])
            tgt_ref = str(u.meta["target_cell"]).upper()
            writable_by_sheet.setdefault(s_name, set()).add(tgt_ref)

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

        # 1. Skipped sheets MUST match byte-for-byte at the ZIP part level
        for s_name in skipped_sheet_names:
            skipped_checked += 1
            src_info = src_sheet_map.get(s_name)
            exp_info = exp_sheet_map.get(s_name)
            if src_info is None or exp_info is None:
                skipped_mismatches += 1
                continue
            if src_bz.read_entry(src_info.path) != exp_bz.read_entry(exp_info.path):
                skipped_mismatches += 1

        # 2. Active sheets: compare EVERY non-target cell (strings, numbers, formulas, styles) & comments
        src_sst = xlsx._load_shared_strings(src_bz, src_sst_path)
        exp_sst = xlsx._load_shared_strings(exp_bz, exp_sst_path)
        for s_info in src_sheets:
            if s_info.name in skipped_set:
                continue
            exp_info = exp_sheet_map.get(s_info.name)
            if exp_info is None:
                non_target_mismatches += 1
                continue
            writable_refs = writable_by_sheet.get(s_info.name, set())
            src_cells = _xlsx_sheet_cells(src_bz.read_entry(s_info.path), src_sst, s_info.path)
            exp_cells = _xlsx_sheet_cells(exp_bz.read_entry(exp_info.path), exp_sst, exp_info.path)
            for ref in set(src_cells) | set(exp_cells):
                if ref in writable_refs:
                    continue
                if src_cells.get(ref) != exp_cells.get(ref):
                    non_target_mismatches += 1

            src_comments = xlsx._load_sheet_comments(src_bz, s_info.path)
            exp_comments = xlsx._load_sheet_comments(exp_bz, exp_info.path)
            if src_comments != exp_comments:
                non_target_mismatches += 1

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
    non_target_mismatch_count = 0
    distinct_written_targets = 0

    for u in src_units:
        unit_bilingual = bool(u.meta.get("bilingual", is_doc_bilingual))
        src_cell_val = u.target if unit_bilingual else u.source
        pair = pair_by_uid.get(u.unit_id)

        will_write = False
        expected_val = src_cell_val
        if not u.locked and not (pair is not None and pair.get("readonly")):
            tgt = str((pair or {}).get("target") or "")
            if tgt.strip():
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

    has_translated = bool(
        checked_target_units > 0
        and matched_target_units > 0
        and distinct_written_targets > 0
    )
    all_checks_pass = bool(
        has_translated
        and unit_order_match
        and mismatched_target_units == 0
        and unwritten_target_units == 0
        and non_target_mismatch_count == 0
        and skipped_sheets_mismatch_count == 0
    )
    top_status = "checked" if has_translated else "missing_translation"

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
            "non_target_mismatch_count": non_target_mismatch_count,
            "skipped_sheets_checked": skipped_sheets_checked,
            "skipped_sheets_mismatch_count": skipped_sheets_mismatch_count,
        },
    }


__all__ = [
    "TABULAR_FIDELITY_FORMATS",
    "inspect_tabular_delivery_fidelity",
]
