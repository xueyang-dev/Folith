"""Tests for xlsx.set_cells and csv_tsv.set_cells (#1098)."""
from __future__ import annotations

import csv
import datetime
import io
import random
import zipfile

import openpyxl
import pytest
from openpyxl.styles import Font, PatternFill

from folith.tabular import EditConflictError, csv_tsv, decode_strict, xlsx
from tabular_xlsx_test import _convert_sheet1_inlines_to_shared_strings, _inject_formula_cached_and_error, _save_wb


def test_xlsx_set_cells_all_target_kinds_dimension_styles_special_names_and_double_write():
    wb = openpyxl.Workbook()
    ws = wb.active
    # Sheet name containing '!', space, single quote, and Chinese
    special_name = "产品! '清单' 1"
    ws.title = special_name

    ws["A2"] = "Source row 2"
    ws["A2"].font = Font(name="Georgia", bold=True, size=12)
    ws["B2"].fill = PatternFill(start_color="FFEFEFEF", end_color="FFEFEFEF", fill_type="solid")
    ws["D2"] = "Existing D2"

    ws["A5"] = "Source row 5"
    ws["A5"].font = Font(name="Arial", italic=True)
    # No B5 or C5 in row 5; rows 1, 3, 4, 8 do not exist at all

    # Merged region E1:F2 (E1 is top-left -> writable; F1, E2, F2 -> forbidden)
    ws.merge_cells("E1:F2")
    ws["E1"] = "Merged header"

    # Forbidden non-string cells
    ws["A6"] = 123
    ws["B6"] = datetime.date(2026, 12, 26)
    ws["C6"] = True
    ws["B4"] = '=CONCATENATE("a","b")'
    ws["B5"] = "#DIV/0!"

    raw_inline = _inject_formula_cached_and_error(_save_wb(wb))
    raw_shared = _convert_sheet1_inlines_to_shared_strings(raw_inline)

    for variant, raw in (("inline", raw_inline), ("shared", raw_shared)):
        # 1. Forbidden targets must raise EditConflictError
        for forbidden in (
            f"{special_name}!A6",  # number
            f"{special_name}!B6",  # date
            f"{special_name}!C6",  # bool
            f"{special_name}!B4",  # formula with cached string
            f"{special_name}!B5",  # error
            f"{special_name}!F1",  # non-top-left merged
            f"{special_name}!E2",  # non-top-left merged
            f"{special_name}!F2",  # non-top-left merged
        ):
            with pytest.raises(EditConflictError):
                xlsx.set_cells(raw, {forbidden: "nope"})

        # 2. Write across all allowed target kinds at once:
        #    - existing string (D2)
        #    - top-left merged string (E1)
        #    - styled empty cell (B2) -> keeps fill style
        #    - missing cell in existing row before/between/after (C2 with style from A2; C5 without style)
        #    - missing rows (row 1: A1; row 3: B3; row 8: H8)
        first = xlsx.set_cells(
            raw,
            {
                f"{special_name}!D2": "Updated D2",
                f"{special_name}!E1": "Updated Merged",
                f"{special_name}!B2": "Filled styled empty",
                f"{special_name}!C2": "Inserted between B2 and D2",
                f"{special_name}!C5": "Inserted no style",
                f"{special_name}!A1": "Inserted row 1",
                f"{special_name}!B3": "Inserted row 3",
                f"{special_name}!H8": "Expanded dim H8",
            },
            style_sources={
                f"{special_name}!C2": "A2",
            },
        )

        # Untouched ZIP entries remain byte-identical
        with zipfile.ZipFile(io.BytesIO(raw), "r") as zin, zipfile.ZipFile(io.BytesIO(first), "r") as zout:
            assert zin.namelist() == zout.namelist()
            allowed = {"xl/worksheets/sheet1.xml"}
            if variant == "shared":
                allowed.add("xl/sharedStrings.xml")
            for name in zin.namelist():
                if name not in allowed:
                    assert zin.read(name) == zout.read(name)

        wb1 = openpyxl.load_workbook(io.BytesIO(first))
        s1 = wb1[special_name]
        assert s1["D2"].value == "Updated D2"
        assert s1["E1"].value == "Updated Merged"
        assert s1["B2"].value == "Filled styled empty"
        assert s1["B2"].fill.start_color.rgb == "FFEFEFEF"  # preserved styled empty cell fill!
        assert s1["C2"].value == "Inserted between B2 and D2"
        assert s1["C2"].font.name == "Georgia" and s1["C2"].font.bold is True  # cloned from A2!
        assert s1["C5"].value == "Inserted no style"
        assert s1["A1"].value == "Inserted row 1"
        assert s1["B3"].value == "Inserted row 3"
        assert s1["H8"].value == "Expanded dim H8"
        assert s1.calculate_dimension() == "A1:H8"
        assert s1["A6"].value == 123
        assert s1["C6"].value is True

        # 3. Second write on previously inserted / filled cells must succeed cleanly
        second = xlsx.set_cells(
            first,
            {
                f"{special_name}!B2": "Second pass B2",
                f"{special_name}!C2": "Second pass C2",
                f"{special_name}!H8": "Second pass H8",
                f"{special_name}!I9": "Expanded again I9",
            },
        )
        wb2 = openpyxl.load_workbook(io.BytesIO(second))
        s2 = wb2[special_name]
        assert s2["B2"].value == "Second pass B2"
        assert s2["B2"].fill.start_color.rgb == "FFEFEFEF"
        assert s2["C2"].value == "Second pass C2"
        assert s2["C2"].font.name == "Georgia" and s2["C2"].font.bold is True
        assert s2["H8"].value == "Second pass H8"
        assert s2["I9"].value == "Expanded again I9"
        assert s2.calculate_dimension() == "A1:I9"


def test_xlsx_set_cells_200_random_workbooks():
    rng = random.Random(20261226)
    for i in range(200):
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = f"S{i}" if i % 3 else f"表! {i}"
        ws["A1"] = f"Header {i}"
        ws["A1"].font = Font(name="Arial", bold=True)
        ws["A2"] = f"Src {i}"
        ws["B2"].fill = PatternFill(start_color="FFCCCCCC", end_color="FFCCCCCC", fill_type="solid")
        ws["C2"] = 99
        ws["A4"] = f"Row4 {i}"
        raw = _save_wb(wb)
        if i % 2 == 0:
            raw = _convert_sheet1_inlines_to_shared_strings(raw)

        # Pick one of the 4 target kinds randomly
        target_cell = rng.choice(["A2", "B2", "D2", "B3", "E6"])
        eid = f"{ws.title}!{target_cell}"
        val1 = f"译文_{i}_{target_cell}"
        val2 = f"二次译文_{i}_{target_cell}"

        once = xlsx.set_cells(raw, {eid: val1}, style_sources={eid: "A1"})
        wb_before = openpyxl.load_workbook(io.BytesIO(raw))
        wb_once = openpyxl.load_workbook(io.BytesIO(once))
        sb, so = wb_before[ws.title], wb_once[ws.title]
        assert so[target_cell].value == val1
        for check_ref in ("A1", "A2", "B2", "C2", "A4"):
            if check_ref != target_cell:
                assert so[check_ref].value == sb[check_ref].value

        # Second write on same cell
        twice = xlsx.set_cells(once, {eid: val2})
        wb_twice = openpyxl.load_workbook(io.BytesIO(twice))
        assert wb_twice[ws.title][target_cell].value == val2


def test_csv_tsv_set_cells_ragged_empty_new_rows_formula_risks_and_double_write():
    raw_csv = b"id,source,target\r\nk1,Hello,\r\nk2,World\r\nk3,Keep me,Existing\r\n"
    # Write to:
    # - empty trailing cell r1:c2
    # - missing cell on ragged row r2:c2 (and even further r2:c4!)
    # - formula-risk translations starting with =, +, -, @
    # - untouched row 3 must remain byte-for-byte identical
    once, rep1 = csv_tsv.set_csv_cells(
        raw_csv,
        {
            "r1:c2": "=SUM(A1:A2)",
            (2, 2): "+100 points",
            (2, 4): "-50%",
            (4, 1): "@mention",
        },
    )
    text1 = once.decode("utf-8")
    # Untouched header and row 3 byte-identical
    lines = text1.splitlines(keepends=True)
    assert lines[0] == "id,source,target\r\n"
    assert lines[3] == "k3,Keep me,Existing\r\n"
    # Formula values NOT altered
    parsed = list(csv.reader(io.StringIO(text1)))
    assert parsed[1] == ["k1", "Hello", "=SUM(A1:A2)"]
    assert parsed[2] == ["k2", "World", "+100 points", "", "-50%"]
    assert parsed[3] == ["k3", "Keep me", "Existing"]
    assert parsed[4] == ["", "@mention"]

    # All 4 formula risks reported with exact coordinates and triggers
    assert rep1["formula_risks"] == [
        {"entry_id": "r1:c2", "row": 1, "col": 2, "trigger": "="},
        {"entry_id": "r2:c2", "row": 2, "col": 2, "trigger": "+"},
        {"entry_id": "r2:c4", "row": 2, "col": 4, "trigger": "-"},
        {"entry_id": "r4:c1", "row": 4, "col": 1, "trigger": "@"},
    ]

    # Second write on already-filled and newly-added cells
    twice, rep2 = csv_tsv.set_csv_cells(once, {"r1:c2": "Safe text", (2, 4): "Updated, with comma"})
    assert rep2["formula_risks"] == []
    parsed2 = list(csv.reader(io.StringIO(twice.decode("utf-8"))))
    assert parsed2[1][2] == "Safe text"
    assert parsed2[2][4] == "Updated, with comma"
    assert parsed2[3] == ["k3", "Keep me", "Existing"]


def test_csv_tsv_set_cells_200_random_files():
    rng = random.Random(20261227)
    for i in range(200):
        delim = "," if i % 2 == 0 else "\t"
        nl = "\r\n" if i % 3 == 0 else "\n"
        enc, bom = rng.choice([
            ("utf-8", b""),
            ("utf-8", b"\xef\xbb\xbf"),
            ("utf-16-le", b"\xff\xfe"),
            ("utf-16-be", b"\xfe\xff"),
        ])
        rows = [
            ["id", "source", "target"],
            [f"k1_{i}", "Hello", ""],
            [f"k2_{i}", "Ragged row"],
            [f"k3_{i}", "Keep", "Old"],
        ]
        raw_text = nl.join(delim.join(r) for r in rows) + nl
        raw = bom + raw_text.encode(enc)

        # No-op stays byte-identical
        noop_bytes, noop_rep = csv_tsv.set_cells(raw, {}, delimiter=delim)
        assert noop_bytes == raw and noop_rep == {"formula_risks": []}

        # Pick existing empty cell, ragged missing cell, or new row cell
        target_r, target_c = rng.choice([(1, 2), (2, 2), (2, 3), (3, 2), (4, 2)])
        val1 = rng.choice([f"译文 {i}", f"has{delim}sep", f"=RISK_{i}", "plain"])
        val2 = f"second_{i}"

        once, rep = csv_tsv.set_cells(raw, {(target_r, target_c): val1}, delimiter=delim)
        t_once, enc_once, bom_once = decode_strict(once)
        assert enc_once == enc and bom_once == bom
        if val1[0] in "=+-@":
            assert len(rep["formula_risks"]) == 1 and rep["formula_risks"][0]["row"] == target_r
        else:
            assert rep["formula_risks"] == []

        parsed = list(csv.reader(io.StringIO(t_once), delimiter=delim))
        assert parsed[target_r][target_c] == val1
        # Untouched rows remain identical
        for r_idx in range(len(rows)):
            if r_idx != target_r:
                assert parsed[r_idx] == rows[r_idx]

        # Second write succeeds
        twice, _ = csv_tsv.set_cells(once, {(target_r, target_c): val2}, delimiter=delim)
        t_twice, _, _ = decode_strict(twice)
        parsed2 = list(csv.reader(io.StringIO(t_twice), delimiter=delim))
        assert parsed2[target_r][target_c] == val2
