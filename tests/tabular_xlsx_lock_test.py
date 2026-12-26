"""Tests for XLSX target cell write-lock parity, visibility settings, reporting, and 50k perf (#1098)."""
from __future__ import annotations

import datetime
import io
import sys
import time
import zipfile
from pathlib import Path
from typing import Any, Dict

import openpyxl

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import core  # noqa: E402
from folith.application import cli_run  # noqa: E402
from folith.cli import entry as cli_entry  # noqa: E402
from folith.tabular import (  # noqa: E402
    batching as tab_batch,
    document,
    export as tab_export,
    pipeline as tab_pipe,
    xlsx,
)


def _save_wb(wb: openpyxl.Workbook) -> bytes:
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _build_ooxml_xlsx(sheet_xml: bytes, *, sheet_name: str = "Strings") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            "</Types>",
        )
        zf.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
            "</Relationships>",
        )
        zf.writestr(
            "xl/workbook.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            f'<sheets><sheet name="{sheet_name}" sheetId="1" r:id="rId1"/></sheets></workbook>',
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
            "</Relationships>",
        )
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)
    return buf.getvalue()


def test_xlsx_target_formula_non_text_and_merged_cells_locked_at_open_and_preserved_on_export():
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "UI"
    ws.append(["id", "source", "target"])
    ws.append(["k1", "Writable {0}", ""])
    ws.append(["k2", "Formula target", '=IF(1>0,"OK","NO")'])
    ws.append(["k3", "Number target", 42])
    ws.append(["k4", "Date target", datetime.date(2026, 12, 26)])
    ws.append(["k5", "Bool target", True])
    ws.append(["k6", "Error target", "#DIV/0!"])
    ws.append(["k7", "Merge top-left", ""])
    ws.append(["k8", "Merge non-top-left", ""])
    ws.merge_cells("C8:C9")
    raw = _save_wb(wb)

    mapping = {
        "format": "xlsx",
        "sheets": {"UI": {"has_header": True, "columns": {0: "id", 1: "source", 2: "target"}}},
    }
    opened = document.open_document("locks.xlsx", raw, mapping=mapping)
    by_id = {u.unit_id: u for u in opened["units"]}

    assert by_id["UI!B2"].locked is False
    assert by_id["UI!B3"].locked is True and by_id["UI!B3"].lock_reason == "target_formula"
    assert by_id["UI!B4"].locked is True and by_id["UI!B4"].lock_reason == "target_non_text"
    assert by_id["UI!B5"].locked is True and by_id["UI!B5"].lock_reason == "target_non_text"
    assert by_id["UI!B6"].locked is True and by_id["UI!B6"].lock_reason == "target_non_text"
    assert by_id["UI!B7"].locked is True and by_id["UI!B7"].lock_reason == "target_non_text"
    assert by_id["UI!B8"].locked is False  # top-left of merge C8:C9 is writable
    assert by_id["UI!B9"].locked is True and by_id["UI!B9"].lock_reason == "target_merged"

    assert opened["locked_by_reason"] == {
        "target_formula": 1,
        "target_merged": 1,
        "target_non_text": 4,
    }

    # Build state through TabularBatchRuntime -> locked units never sent to model
    paras, _, facts = tab_pipe.extract_tabular_source("locks.xlsx", raw, mapping=mapping)
    state = core.new_job_state("locks.xlsx")
    state["paras"] = list(paras)
    state["tabular"] = tab_pipe.build_tabular_state(facts)
    rt = tab_batch.prepare_runtime(state, "lock-parity", lambda _jid: raw)
    assert rt is not None

    batch_pairs = [None] * len(paras)
    blocked: set = set()
    for i, p in enumerate(paras):
        rt.prefill_pair(i, i, p, batch_pairs, blocked)

    to_translate = [(i, p) for i, p in enumerate(paras) if i not in blocked]
    assert [rt.units[i].unit_id for i, _ in to_translate] == ["UI!B2", "UI!B8"]
    for i, src in to_translate:
        batch_pairs[i] = {
            "source": src,
            "target": "可写 {0}" if "{0}" in src else "合并首格",
            "initial_target": "",
            "reviewed": True,
            "review_status": "reviewed",
        }
    rt.finalize_batch(0, 0, paras, batch_pairs, [])
    state["pairs"] = list(batch_pairs)

    out_bytes, report, _asset = tab_export.export_tabular_bytes(state, raw)
    assert report["locked_count"] == 6
    assert report["locked_by_reason"] == {
        "target_formula": 1,
        "target_merged": 1,
        "target_non_text": 4,
    }

    # Reopen with openpyxl: every locked cell must remain untouched
    wb_out = openpyxl.load_workbook(io.BytesIO(out_bytes), data_only=False)
    ws_out = wb_out["UI"]
    assert ws_out["C2"].value == "可写 {0}"
    assert ws_out["C3"].value == '=IF(1>0,"OK","NO")'
    assert ws_out["C4"].value == 42
    assert ws_out["C5"].value == datetime.datetime(2026, 12, 26, 0, 0)
    assert ws_out["C6"].value is True
    assert ws_out["C7"].value == "#DIV/0!"
    assert ws_out["C8"].value == "合并首格"
    assert ws_out["C9"].value is None
    assert {str(r) for r in ws_out.merged_cells.ranges} == {"C8:C9"}


def test_xlsx_monolingual_writeback_uses_same_lock_judgment():
    # Construct a monolingual sheet where B2:B3 is merged and B3 contains a string
    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        "<sheetData>"
        '<row r="1"><c r="A1" t="inlineStr"><is><t>id</t></is></c>'
        '<c r="B1" t="inlineStr"><is><t>source</t></is></c></row>'
        '<row r="2"><c r="A2" t="inlineStr"><is><t>k1</t></is></c>'
        '<c r="B2" t="inlineStr"><is><t>Top merged</t></is></c></row>'
        '<row r="3"><c r="A3" t="inlineStr"><is><t>k2</t></is></c>'
        '<c r="B3" t="inlineStr"><is><t>Inner merged</t></is></c></row>'
        "</sheetData>"
        '<mergeCells count="1"><mergeCell ref="B2:B3"/></mergeCells>'
        "</worksheet>"
    ).encode("utf-8")
    raw = _build_ooxml_xlsx(sheet_xml, sheet_name="Mono")
    mapping = {
        "format": "xlsx",
        "sheets": {"Mono": {"has_header": True, "columns": {0: "id", 1: "source"}}},
    }
    opened = document.open_document("mono.xlsx", raw, mapping=mapping)
    by_id = {u.unit_id: u for u in opened["units"]}
    assert by_id["Mono!B2"].locked is False
    assert by_id["Mono!B3"].locked is True
    assert by_id["Mono!B3"].lock_reason == "target_merged"


def test_xlsx_hidden_column_row_sheet_settings_respected_even_when_target_cells_empty():
    wb = openpyxl.Workbook()
    ws1 = wb.active
    ws1.title = "Main"
    ws1.append(["id", "source", ""])
    ws1.append(["k1", "Row hidden text", ""])
    ws1.append(["k2", "Col hidden text", ""])
    ws1.row_dimensions[2].hidden = True
    ws1.column_dimensions["C"].hidden = True

    ws2 = wb.create_sheet("Secret")
    ws2.sheet_state = "hidden"
    ws2.append(["id", "source", "target"])
    ws2.append(["s1", "Hidden sheet text", ""])
    raw = _save_wb(wb)

    mapping = {
        "format": "xlsx",
        "sheets": {
            "Main": {"has_header": True, "columns": {0: "id", 1: "source", 2: "target"}},
            "Secret": {"has_header": True, "columns": {0: "id", 1: "source", 2: "target"}},
        },
    }
    opened = document.open_document("hidden.xlsx", raw, mapping=mapping)
    by_id = {u.unit_id: u for u in opened["units"]}
    assert by_id["Main!B2"].locked is True and by_id["Main!B2"].lock_reason == "hidden_row"
    assert by_id["Main!B3"].locked is True and by_id["Main!B3"].lock_reason == "hidden_column"
    assert by_id["Secret!B2"].locked is True and by_id["Secret!B2"].lock_reason == "hidden_sheet"
    assert opened["fully_locked_sheets"] == [
        {"sheet": "Main", "unit_count": 2, "reasons": {"hidden_column": 1, "hidden_row": 1}},
        {"sheet": "Secret", "unit_count": 1, "reasons": {"hidden_sheet": 1}},
    ]


def test_cli_warns_before_model_call_when_sheet_is_fully_locked(tmp_path, capsys):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "AllLocked"
    ws.append(["id", "source", ""])
    ws.append(["k1", "First item", ""])
    ws.append(["k2", "Second item", ""])
    ws.column_dimensions["C"].hidden = True
    src_path = tmp_path / "locked_sheet.xlsx"
    src_path.write_bytes(_save_wb(wb))

    mapping_path = tmp_path / "map.json"
    mapping_path.write_text(
        '{"format":"xlsx","sheets":{"AllLocked":{"has_header":true,"columns":{"0":"id","1":"source","2":"target"}}}}',
        encoding="utf-8",
    )

    tab_opened = cli_run._prepare_tabular_mapping(src_path, src_path.read_bytes(), str(mapping_path))
    assert tab_opened is not None
    summary = cli_run._tabular_locked_summary(tab_opened)
    assert summary["locked_count"] == 2
    assert summary["locked_by_reason"] == {"hidden_column": 2}
    assert summary["fully_locked_sheets"] == [
        {"sheet": "AllLocked", "unit_count": 2, "reasons": {"hidden_column": 2}}
    ]

    cli_run._emit_pre_translation_tabular_notices(tab_opened)
    err = capsys.readouterr().err
    assert "AllLocked" in err
    assert "hidden_column" in err

    # Human renderer for dry-run plan also surfaces locked counts and sheet warning
    rendered = cli_entry._render_run({
        "dry_run": True,
        "job_id": "job-1",
        "reused": False,
        "plan": {
            "source_filename": "locked_sheet.xlsx",
            "target_lang": "简体中文",
            "preset": "standard",
            "provider": "stub",
            "model": "stub",
            "online": False,
            "privacy_mode": False,
            "blocked_by_privacy": False,
            "tabular_mapping": tab_opened["mapping"],
            "tabular_locked_summary": summary,
        },
        "tabular_mapping": tab_opened["mapping"],
        "tabular_locked_summary": summary,
    })
    assert "AllLocked" in rendered
    assert "hidden_column" in rendered


def test_50k_row_xlsx_with_mixed_formulas_prep_stays_within_1_3x_baseline(monkeypatch):
    n = 50_000
    pure_rows = [
        '<row r="1"><c r="A1" t="inlineStr"><is><t>id</t></is></c>'
        '<c r="B1" t="inlineStr"><is><t>source</t></is></c>'
        '<c r="C1" t="inlineStr"><is><t>target</t></is></c>'
        '<c r="D1" t="inlineStr"><is><t>note</t></is></c></row>'
    ]
    formula_rows = list(pure_rows)
    for i in range(2, n + 2):
        base = (
            f'<row r="{i}"><c r="A{i}" t="inlineStr"><is><t>k{i}</t></is></c>'
            f'<c r="B{i}" t="inlineStr"><is><t>Hello {{0}} item {i}</t></is></c>'
        )
        pure_rows.append(base + f'<c r="D{i}" t="inlineStr"><is><t>ok</t></is></c></row>')
        tgt_f = f'<c r="C{i}"><f>IF(1&gt;0,&quot;OK&quot;,&quot;NO&quot;)</f><v>OK</v></c>' if i % 10 == 0 else ""
        formula_rows.append(base + tgt_f + f'<c r="D{i}"><f>1+1</f><v>2</v></c></row>')

    def _wrap(rows_list):
        return _build_ooxml_xlsx(
            (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                "<sheetData>" + "".join(rows_list) + "</sheetData></worksheet>"
            ).encode("utf-8"),
            sheet_name="Strings",
        )

    pure_raw = _wrap(pure_rows)
    formula_raw = _wrap(formula_rows)
    mapping: Dict[str, Any] = {
        "format": "xlsx",
        "sheets": {"Strings": {"has_header": True, "columns": {0: "id", 1: "source", 2: "target", 3: "ignore"}}},
    }

    # Verify single XML parse per sheet (no redundant double pass)
    parse_calls = 0
    real_parse = xlsx._parse_sheet_entries_and_layout

    def _counting_parse(*args, **kwargs):
        nonlocal parse_calls
        parse_calls += 1
        return real_parse(*args, **kwargs)

    monkeypatch.setattr(xlsx, "_parse_sheet_entries_and_layout", _counting_parse)

    t0 = time.perf_counter()
    paras_pure, _, _ = tab_pipe.extract_tabular_source("pure.xlsx", pure_raw, mapping=mapping)
    t_pure = time.perf_counter() - t0
    assert len(paras_pure) == n

    parse_calls = 0
    t1 = time.perf_counter()
    paras_f, _, facts_f = tab_pipe.extract_tabular_source("formula.xlsx", formula_raw, mapping=mapping)
    t_formula = time.perf_counter() - t1

    assert parse_calls == 1, f"Expected single XML parse per sheet, got {parse_calls}"
    assert len(paras_f) == n
    assert facts_f["tabular_locked_count"] == n // 10
    assert facts_f["tabular_locked_by_reason"] == {"target_formula": n // 10}
    assert t_formula <= t_pure * 1.3, (
        f"50k mixed-formula prep ({t_formula:.3f}s) exceeded 1.3x of pure baseline ({t_pure:.3f}s)"
    )


def test_xlsx_array_formula_and_datatable_lock_entire_range_while_adjacent_cell_stays_writable():
    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        "<sheetData>"
        '<row r="1"><c r="A1" t="inlineStr"><is><t>id</t></is></c>'
        '<c r="B1" t="inlineStr"><is><t>source</t></is></c>'
        '<c r="C1" t="inlineStr"><is><t>target</t></is></c></row>'
        # Multi-cell array formula C2:C4 (C3 has cached inlineStr, C4 is blank cell element)
        '<row r="2"><c r="A2" t="inlineStr"><is><t>k1</t></is></c>'
        '<c r="B2" t="inlineStr"><is><t>Array top</t></is></c>'
        '<c r="C2"><f t="array" ref="C2:C4">B2:B4</f><v>Array top</v></c></row>'
        '<row r="3"><c r="A3" t="inlineStr"><is><t>k2</t></is></c>'
        '<c r="B3" t="inlineStr"><is><t>Array mid</t></is></c>'
        '<c r="C3" t="inlineStr"><is><t>Cached spill</t></is></c></row>'
        '<row r="4"><c r="A4" t="inlineStr"><is><t>k3</t></is></c>'
        '<c r="B4" t="inlineStr"><is><t>Array end</t></is></c></row>'
        # Adjacent normal cell right next to C2:C4 -> MUST be writable
        '<row r="5"><c r="A5" t="inlineStr"><is><t>k4</t></is></c>'
        '<c r="B5" t="inlineStr"><is><t>Adjacent normal</t></is></c></row>'
        # Single-cell array formula C6
        '<row r="6"><c r="A6" t="inlineStr"><is><t>k5</t></is></c>'
        '<c r="B6" t="inlineStr"><is><t>Single array</t></is></c>'
        '<c r="C6"><f t="array" ref="C6">SUM(1,2)</f><v>3</v></c></row>'
        # Adjacent normal cell right next to C6 -> MUST be writable
        '<row r="7"><c r="A7" t="inlineStr"><is><t>k6</t></is></c>'
        '<c r="B7" t="inlineStr"><is><t>After single</t></is></c></row>'
        # Multi-cell dataTable C8:C9
        '<row r="8"><c r="A8" t="inlineStr"><is><t>k7</t></is></c>'
        '<c r="B8" t="inlineStr"><is><t>Table top</t></is></c>'
        '<c r="C8"><f t="dataTable" dt2D="0" ref="C8:C9" r1="A1"/><v>1</v></c></row>'
        '<row r="9"><c r="A9" t="inlineStr"><is><t>k8</t></is></c>'
        '<c r="B9" t="inlineStr"><is><t>Table second</t></is></c></row>'
        # Adjacent normal cell after dataTable -> MUST be writable
        '<row r="10"><c r="A10" t="inlineStr"><is><t>k9</t></is></c>'
        '<c r="B10" t="inlineStr"><is><t>After table</t></is></c></row>'
        "</sheetData>"
        "</worksheet>"
    ).encode("utf-8")
    raw = _build_ooxml_xlsx(sheet_xml, sheet_name="Arr")
    mapping = {
        "format": "xlsx",
        "sheets": {"Arr": {"has_header": True, "columns": {0: "id", 1: "source", 2: "target"}}},
    }

    opened = document.open_document("arr.xlsx", raw, mapping=mapping)
    by_id = {u.unit_id: u for u in opened["units"]}

    # Every cell in C2:C4, C6, and C8:C9 must be locked as target_formula
    for ref in ("Arr!B2", "Arr!B3", "Arr!B4", "Arr!B6", "Arr!B8", "Arr!B9"):
        assert by_id[ref].locked is True, ref
        assert by_id[ref].lock_reason == "target_formula", (ref, by_id[ref].lock_reason)

    # Adjacent normal cells C5, C7, C10 must remain writable
    for ref in ("Arr!B5", "Arr!B7", "Arr!B10"):
        assert by_id[ref].locked is False, ref

    # Write-back (xlsx.set_cells) must share the exact same judgment
    import pytest as _pytest
    from folith.tabular.common import EditConflictError

    for blocked_cell in ("Arr!C2", "Arr!C3", "Arr!C4", "Arr!C6", "Arr!C8", "Arr!C9"):
        with _pytest.raises(EditConflictError):
            xlsx.set_cells(raw, {blocked_cell: "SHOULD NOT WRITE"})

    # Writing adjacent cells C5, C7, C10 succeeds cleanly
    out = xlsx.set_cells(raw, {"Arr!C5": "可写5", "Arr!C7": "可写7", "Arr!C10": "可写10"})
    wb_out = openpyxl.load_workbook(io.BytesIO(out), data_only=False)
    ws_out = wb_out["Arr"]
    assert ws_out["C5"].value == "可写5"
    assert ws_out["C7"].value == "可写7"
    assert ws_out["C10"].value == "可写10"
    assert ws_out["C3"].value == "Cached spill"

