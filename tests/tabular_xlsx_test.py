"""Lossless XLSX reader/writer tests (#1098)."""
from __future__ import annotations

import datetime
import io
import random
import re
import struct
import time
import zipfile
import zlib

import openpyxl
import pytest
from openpyxl.cell.rich_text import CellRichText, TextBlock
from openpyxl.cell.text import InlineFont
from openpyxl.chart import BarChart, Reference
from openpyxl.comments import Comment
from openpyxl.formatting.rule import CellIsRule
from openpyxl.styles import Font, PatternFill
from openpyxl.worksheet.datavalidation import DataValidation

from folith.tabular import EditConflictError, ParseError, read as dispatch_read, write as dispatch_write
from folith.tabular import xlsx


def _save_wb(wb: openpyxl.Workbook) -> bytes:
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _convert_sheet1_inlines_to_shared_strings(raw_xlsx: bytes) -> bytes:
    """Convert inlineStr cells in sheet1.xml into a sharedStrings.xml table (deduplicating duplicates)."""
    strings: list[str] = []
    idx_by_inner: dict[str, int] = {}

    def _repl_cell(m: re.Match[str]) -> str:
        attrs = m.group("attrs")
        inner = m.group("inner")
        if inner not in idx_by_inner:
            idx_by_inner[inner] = len(strings)
            strings.append(inner)
        idx = idx_by_inner[inner]
        new_attrs = attrs.replace('t="inlineStr"', 't="s"')
        return f"<c{new_attrs}><v>{idx}</v></c>"

    cell_re = re.compile(
        r'<c(?P<attrs>[^>]*t="inlineStr"[^>]*)><is>(?P<inner>.*?)</is></c>',
        re.DOTALL,
    )
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(raw_xlsx), "r") as zin, zipfile.ZipFile(out, "w") as zout:
        for item in zin.infolist():
            blob = zin.read(item.filename)
            if item.filename == "xl/worksheets/sheet1.xml":
                text = blob.decode("utf-8")
                blob = cell_re.sub(_repl_cell, text).encode("utf-8")
            elif item.filename == "[Content_Types].xml":
                blob = blob.replace(
                    b"</Types>",
                    b'<Override PartName="/xl/sharedStrings.xml" '
                    b'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>'
                    b"</Types>",
                )
            elif item.filename == "xl/_rels/workbook.xml.rels":
                blob = blob.replace(
                    b"</Relationships>",
                    b'<Relationship Id="rIdSst99" '
                    b'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" '
                    b'Target="sharedStrings.xml"/></Relationships>',
                )
            zout.writestr(item, blob)
        sis = "".join(f"<si>{inner}</si>" for inner in strings)
        sst = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            f'count="{len(strings)}" uniqueCount="{len(strings)}">{sis}</sst>'
        ).encode("utf-8")
        zout.writestr("xl/sharedStrings.xml", sst)
    return out.getvalue()


def _build_random_workbook(rng: random.Random, idx: int) -> bytes:
    wb = openpyxl.Workbook()
    ws1 = wb.active
    ws1.title = f"Main_{idx}"

    # Mix strings (including duplicates, spaces, newlines, _x000D_, rich text), numbers, dates, bools, formulas
    samples = [
        "Hello world",
        "  leading and trailing  ",
        "line1\nline2",
        "win_x000D_\nbreak",
        "shared text",
        "日本語と中文",
        "A & B < C > D",
    ]
    rows = rng.randint(3, 6)
    for r in range(1, rows + 1):
        val = rng.choice(samples)
        ws1.cell(row=r, column=1, value=val)
        if rng.random() < 0.4:
            ws1.cell(row=r, column=1).font = Font(name="Arial", bold=True, size=11)
        ws1.cell(row=r, column=2, value=rng.randint(1, 500))
        if r == 1:
            ws1.cell(row=r, column=3, value="=SUM(B1:B3)")
        elif r == 2:
            ws1.cell(row=r, column=3, value=True)
        elif r == 3:
            ws1.cell(row=r, column=3, value=datetime.date(2026, 12, 25))
        else:
            ws1.cell(row=r, column=3, value=rng.choice(samples))

    if rng.random() < 0.5:
        ws1.row_dimensions[2].hidden = True
    if rng.random() < 0.5:
        ws1.column_dimensions["A"].hidden = True
    if rng.random() < 0.5:
        ws1["A1"].comment = Comment(f"Note {idx}", "Tester")
    if rng.random() < 0.5:
        ws1.merge_cells("D1:E2")
        ws1["D1"] = f"Merged {idx}"
    # Add styled empty cells (before/between/at row start) so openpyxl emits self-closing <c .../>
    ws1.cell(row=1, column=4).fill = PatternFill(start_color="FFEFEFEF", end_color="FFEFEFEF", fill_type="solid")
    ws1.cell(row=rows + 1, column=1).fill = PatternFill(start_color="FFDDEEFF", end_color="FFDDEEFF", fill_type="solid")
    ws1.cell(row=rows + 1, column=2).fill = PatternFill(start_color="FFDDEEFF", end_color="FFDDEEFF", fill_type="solid")
    ws1.cell(row=rows + 1, column=3, value=f"After empty styled {idx}")

    # Second sheet (possibly hidden / veryHidden)
    ws2 = wb.create_sheet(title=f"Extra_{idx}")
    ws2["A1"].fill = PatternFill(start_color="FFEEFFEE", end_color="FFEEFFEE", fill_type="solid")
    ws2["B1"] = f"Sheet2 cell {idx}"
    ws2["C1"] = 42.5
    state = rng.choice(["visible", "hidden", "veryHidden"])
    ws2.sheet_state = state

    raw = _save_wb(wb)
    # Deterministic >= 50% true sharedStrings.xml samples
    if idx % 2 == 0:
        raw = _convert_sheet1_inlines_to_shared_strings(raw)
    return raw


def test_200_random_workbooks_lossless_noop_and_single_edit():
    rng = random.Random(20261225)
    for i in range(200):
        raw = _build_random_workbook(rng, i)
        entries = xlsx.read(raw)
        assert entries, f"workbook {i} should have string entries"

        # 1. No edits -> byte-for-byte identical
        assert xlsx.write(raw, {}) == raw
        assert dispatch_write("xlsx", raw, []) == raw

        # 2. Single edit -> only touched sheet (+ sharedStrings if t="s") changes; ZIP order identical
        target = rng.choice(entries)
        new_text = f"  Translated_{i}\nLine2_x000D_ & <ok>  "
        edited = xlsx.write(raw, {target.entry_id: new_text})

        with zipfile.ZipFile(io.BytesIO(raw), "r") as zin, zipfile.ZipFile(io.BytesIO(edited), "r") as zout:
            assert zin.namelist() == zout.namelist()
            allowed_changed = {target.meta["sheet_path"]}
            if target.meta["cell_type"] == "s":
                allowed_changed.add("xl/sharedStrings.xml")
            for name in zin.namelist():
                if name not in allowed_changed:
                    assert zin.read(name) == zout.read(name), f"Untouched member {name} changed in wb {i}"

        # Re-read with our reader
        after_entries = dispatch_read("xlsx", edited)
        assert [e.entry_id for e in after_entries] == [e.entry_id for e in entries]
        by_id_after = {e.entry_id: e for e in after_entries}
        assert by_id_after[target.entry_id].source == new_text
        for e in entries:
            if e.entry_id != target.entry_id:
                assert by_id_after[e.entry_id].source == e.source

        # Re-open with openpyxl and verify every sheet, cell, formula, style, hidden state, merges, comments
        wb_before = openpyxl.load_workbook(io.BytesIO(raw), data_only=False)
        wb_after = openpyxl.load_workbook(io.BytesIO(edited), data_only=False)
        assert wb_before.sheetnames == wb_after.sheetnames
        for sname in wb_before.sheetnames:
            sb, sa = wb_before[sname], wb_after[sname]
            assert sb.sheet_state == sa.sheet_state
            assert {str(r) for r in sb.merged_cells.ranges} == {str(r) for r in sa.merged_cells.ranges}
            for r_idx, dim in sb.row_dimensions.items():
                assert bool(dim.hidden) == bool(sa.row_dimensions[r_idx].hidden)
            for c_key, dim in sb.column_dimensions.items():
                assert bool(dim.hidden) == bool(sa.column_dimensions[c_key].hidden)
            for row in sb.iter_rows():
                for cb in row:
                    ca = sa[cb.coordinate]
                    eid = f"{sname}!{cb.coordinate}"
                    if eid == target.entry_id:
                        assert ca.value == new_text
                    else:
                        assert ca.value == cb.value
                    assert (ca.comment.text if ca.comment else None) == (cb.comment.text if cb.comment else None)
                    assert ca.font.name == cb.font.name
                    assert ca.font.bold == cb.font.bold


def test_shared_string_isolation_rich_text_metadata_and_non_string_exclusion():
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Data"
    # Two cells sharing the exact same text (will share one <si> after conversion)
    ws["A1"] = "Shared phrase"
    ws["A2"] = "Shared phrase"
    # Multi-font rich text cell (also duplicated to verify isolation)
    rich = CellRichText(
        TextBlock(InlineFont(b=True, rFont="Georgia", sz=13, color="FF112233"), "First "),
        TextBlock(InlineFont(i=True, rFont="Courier New", sz=9), "Second"),
    )
    ws["A3"] = rich
    ws["A4"] = rich
    # Non-string cells: number, date, bool, formula, error
    ws["B1"] = 12345
    ws["B2"] = datetime.date(2026, 5, 1)
    ws["B3"] = False
    ws["B4"] = '=CONCATENATE("a","b")'
    ws["B5"] = "#DIV/0!"
    # Hidden row/col, merged top-left, comment, style, special escapes
    ws["C1"] = "  keep_x000D_\nspaces  "
    ws["C1"].font = Font(name="Verdana", italic=True)
    ws["C1"].comment = Comment("Translator hint", "Author")
    ws.merge_cells("C1:D2")
    ws.row_dimensions[1].hidden = True
    ws.column_dimensions["C"].hidden = True

    ws_hidden = wb.create_sheet("Secret")
    ws_hidden.sheet_state = "veryHidden"
    ws_hidden["A1"] = "Hidden sheet text"

    raw_inline = _save_wb(wb)
    # Inject an explicit formula with cached string result (t="str") into B4 and error cell into B5
    raw_inline = _inject_formula_cached_and_error(raw_inline)
    raw_shared = _convert_sheet1_inlines_to_shared_strings(raw_inline)

    for variant_name, raw in (("inline", raw_inline), ("shared", raw_shared)):
        entries = xlsx.read(raw)
        by_id = {e.entry_id: e for e in entries}

        # Only string cells are listed; formulas, cached formula strings, numbers, dates, bools, errors excluded
        assert set(by_id.keys()) == {"Data!A1", "Data!A2", "Data!A3", "Data!A4", "Data!C1", "Secret!A1"}, variant_name

        # Metadata checks
        c1 = by_id["Data!C1"]
        assert c1.source == "  keep_x000D_\nspaces  "
        assert c1.comment == "Translator hint"
        assert c1.meta["row_hidden"] is True
        assert c1.meta["col_hidden"] is True
        assert c1.meta["merged_top_left"] is True
        assert c1.meta["merged_range"] == "C1:D2"
        assert c1.meta["sheet_hidden"] is False
        assert c1.meta["style_index"] is not None

        sec = by_id["Secret!A1"]
        assert sec.meta["sheet_state"] == "veryHidden"
        assert sec.meta["sheet_hidden"] is True

        a3 = by_id["Data!A3"]
        assert a3.source == "First Second"
        assert a3.meta["rich_text"] is True

        # Editing non-string cells must raise EditConflictError
        for forbidden in ("Data!B1", "Data!B2", "Data!B3", "Data!B4", "Data!B5", "NoSheet!A1", "Data!Z99"):
            with pytest.raises(EditConflictError):
                xlsx.write(raw, {forbidden: "nope"})

        # Editing one shared cell + one rich-text cell must NOT affect their twins
        edited = xlsx.write(raw, {
            "Data!A1": "Updated A1 only",
            "Data!A3": "Translated Rich",
            "Data!C1": "  new_x000D_\nvalue  ",
        })
        wb_out = openpyxl.load_workbook(io.BytesIO(edited), rich_text=True)
        ws_out = wb_out["Data"]
        assert ws_out["A1"].value == "Updated A1 only"
        assert ws_out["A2"].value == "Shared phrase"  # twin untouched!
        assert ws_out["C1"].value == "  new_x000D_\nvalue  "
        assert ws_out["C1"].font.name == "Verdana" and ws_out["C1"].font.italic is True

        # Edited rich text uses first run's font; twin A4 keeps original two-run rich text
        rt_a3 = ws_out["A3"].value
        assert isinstance(rt_a3, CellRichText) and len(rt_a3) == 1
        assert rt_a3[0].text == "Translated Rich"
        assert rt_a3[0].font.rFont == "Georgia" and rt_a3[0].font.b is True and rt_a3[0].font.sz == 13.0
        rt_a4 = ws_out["A4"].value
        assert isinstance(rt_a4, CellRichText) and len(rt_a4) == 2
        assert rt_a4[0].text == "First " and rt_a4[1].text == "Second"


def _inject_formula_cached_and_error(raw_xlsx: bytes) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(raw_xlsx), "r") as zin, zipfile.ZipFile(out, "w") as zout:
        for item in zin.infolist():
            blob = zin.read(item.filename)
            if item.filename == "xl/worksheets/sheet1.xml":
                text = blob.decode("utf-8")
                text = re.sub(
                    r'<c r="B4"[^>]*>.*?</c>',
                    '<c r="B4" t="str"><f>CONCATENATE("a","b")</f><v>ab</v></c>',
                    text,
                )
                text = re.sub(
                    r'<c r="B5"[^>]*>.*?</c>',
                    '<c r="B5" t="e"><v>#DIV/0!</v></c>',
                    text,
                )
                blob = text.encode("utf-8")
            zout.writestr(item, blob)
    return out.getvalue()


def test_chart_data_validation_and_conditional_formatting_xml_byte_identical():
    # 1. Workbook with a Chart
    wb_chart = openpyxl.Workbook()
    ws = wb_chart.active
    ws.append(["Category", "Count"])
    ws.append(["Alpha", 10])
    ws.append(["Beta", 25])
    chart = BarChart()
    chart.title = "Sales"
    chart.add_data(Reference(ws, min_col=2, min_row=1, max_row=3), titles_from_data=True)
    chart.set_categories(Reference(ws, min_col=1, min_row=2, max_row=3))
    ws.add_chart(chart, "D2")
    raw_chart = _save_wb(wb_chart)
    edited_chart = xlsx.write(raw_chart, {"Sheet!A2": "甲"})
    with zipfile.ZipFile(io.BytesIO(raw_chart), "r") as zin, zipfile.ZipFile(io.BytesIO(edited_chart), "r") as zout:
        chart_members = [n for n in zin.namelist() if "charts/" in n or "drawings/" in n]
        assert chart_members
        for name in chart_members:
            assert zin.read(name) == zout.read(name)

    # 2. Workbook with Data Validation
    wb_dv = openpyxl.Workbook()
    ws_dv = wb_dv.active
    ws_dv["A1"] = "Status"
    ws_dv["A2"] = "Open"
    dv = DataValidation(type="list", formula1='"Open,Closed,Pending"', allow_blank=True)
    ws_dv.add_data_validation(dv)
    dv.add("A2:A10")
    raw_dv = _save_wb(wb_dv)
    edited_dv = xlsx.write(raw_dv, {"Sheet!A1": "状态"})
    with zipfile.ZipFile(io.BytesIO(raw_dv), "r") as zin, zipfile.ZipFile(io.BytesIO(edited_dv), "r") as zout:
        before_xml = zin.read("xl/worksheets/sheet1.xml")
        after_xml = zout.read("xl/worksheets/sheet1.xml")
    m_before = re.search(rb"<dataValidations\b.*?</dataValidations>", before_xml, re.S)
    m_after = re.search(rb"<dataValidations\b.*?</dataValidations>", after_xml, re.S)
    assert m_before is not None and m_after is not None
    assert m_before.group(0) == m_after.group(0)

    # 3. Workbook with Conditional Formatting
    wb_cf = openpyxl.Workbook()
    ws_cf = wb_cf.active
    ws_cf["A1"] = "Score"
    ws_cf["A2"] = 95
    red_fill = PatternFill(start_color="FFEE1111", end_color="FFEE1111", fill_type="solid")
    ws_cf.conditional_formatting.add(
        "A2:A10",
        CellIsRule(operator="greaterThan", formula=["80"], fill=red_fill),
    )
    raw_cf = _save_wb(wb_cf)
    edited_cf = xlsx.write(raw_cf, {"Sheet!A1": "分数"})
    with zipfile.ZipFile(io.BytesIO(raw_cf), "r") as zin, zipfile.ZipFile(io.BytesIO(edited_cf), "r") as zout:
        before_xml = zin.read("xl/worksheets/sheet1.xml")
        after_xml = zout.read("xl/worksheets/sheet1.xml")
    m_before = re.search(rb"<conditionalFormatting\b.*?</conditionalFormatting>", before_xml, re.S)
    m_after = re.search(rb"<conditionalFormatting\b.*?</conditionalFormatting>", after_xml, re.S)
    assert m_before is not None and m_after is not None
    assert m_before.group(0) == m_after.group(0)


def test_security_rejects_encrypted_non_xlsx_xxe_and_over_1gib_zip_bomb():
    # 1. Encrypted OLE2 compound file
    with pytest.raises(ParseError):
        xlsx.read(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 64)

    # 2. Non-XLSX ZIP archive
    non_xlsx = io.BytesIO()
    with zipfile.ZipFile(non_xlsx, "w") as zf:
        zf.writestr("hello.txt", b"not an xlsx")
    with pytest.raises(ParseError):
        xlsx.read(non_xlsx.getvalue())
    with pytest.raises(ParseError):
        xlsx.write(non_xlsx.getvalue(), {})

    # 3. Encrypted ZIP entry flag bit
    wb = openpyxl.Workbook()
    ws = wb.active
    ws["A1"] = "Hello"
    valid_raw = _save_wb(wb)
    enc_buf = bytearray(valid_raw)
    # Set general purpose bit 0 (encrypted) in local file header and central directory
    enc_buf[6] |= 0x01
    cd_pos = enc_buf.find(b"PK\x01\x02")
    assert cd_pos > 0
    enc_buf[cd_pos + 8] |= 0x01
    with pytest.raises(ParseError):
        xlsx.read(bytes(enc_buf))

    # 4. XML with external entity / DOCTYPE declaration
    xxe_out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(valid_raw), "r") as zin, zipfile.ZipFile(xxe_out, "w") as zout:
        for item in zin.infolist():
            blob = zin.read(item.filename)
            if item.filename == "xl/worksheets/sheet1.xml":
                blob = b'<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe "boom">]>' + blob
            zout.writestr(item, blob)
    with pytest.raises(ParseError):
        xlsx.read(xxe_out.getvalue())

    # 5. Zip bomb exceeding 1 GiB actual decompressed bytes with forged small file_size in ZIP header
    # Compress 1.02 GiB of zeros on the fly (~1 MiB compressed) and forge uncompressed size = 16 bytes
    target_uncompressed = xlsx.MAX_DECOMPRESSED_BYTES + (2 * 1024 * 1024)
    compressor = zlib.compressobj(level=6, method=zlib.DEFLATED, wbits=-15)
    zero_mb = b"\x00" * (1024 * 1024)
    comp_parts = []
    remaining = target_uncompressed
    while remaining > 0:
        step = min(remaining, len(zero_mb))
        comp_parts.append(compressor.compress(zero_mb[:step]))
        remaining -= step
    comp_parts.append(compressor.flush())
    comp_payload = b"".join(comp_parts)
    comp_size = len(comp_payload)

    # Append a forged zip entry to valid_raw with uncompressed_size lied as 16 bytes
    bomb_buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(valid_raw), "r") as zin, zipfile.ZipFile(bomb_buf, "w") as zout:
        for item in zin.infolist():
            zout.writestr(item, zin.read(item.filename))
        zout.writestr("xl/media/bomb.bin", b"0" * 16, compress_type=zipfile.ZIP_DEFLATED)
    # Replace xl/media/bomb.bin entry with our real 1.02 GiB deflated payload while keeping header file_size=16
    raw_b = bomb_buf.getvalue()
    lfh_sig = b"PK\x03\x04"
    cd_sig = b"PK\x01\x02"
    eocd_sig = b"PK\x05\x06"
    bomb_name = b"xl/media/bomb.bin"
    lfh_pos = raw_b.rfind(lfh_sig, 0, raw_b.find(bomb_name))
    cd_start = raw_b.find(cd_sig)
    cd_bomb = raw_b.rfind(cd_sig, 0, raw_b.rfind(bomb_name))
    eocd_pos = raw_b.rfind(eocd_sig)

    # Rebuild local entry for bomb.bin with forged uncompressed size = 16 and real comp_size
    lfh_head = bytearray(raw_b[lfh_pos : lfh_pos + 30])
    struct.pack_into("<I", lfh_head, 18, comp_size)  # compressed size
    struct.pack_into("<I", lfh_head, 22, 16)         # FORGED uncompressed size!
    fname_len, extra_len = struct.unpack_from("<HH", lfh_head, 26)
    lfh_meta = raw_b[lfh_pos + 30 : lfh_pos + 30 + fname_len + extra_len]
    new_lfh_entry = bytes(lfh_head) + lfh_meta + comp_payload

    old_entry_end = cd_start
    delta = len(new_lfh_entry) - (old_entry_end - lfh_pos)

    cd_bytes = bytearray(raw_b[cd_start:eocd_pos])
    rel_cd_bomb = cd_bomb - cd_start
    struct.pack_into("<I", cd_bytes, rel_cd_bomb + 20, comp_size)
    struct.pack_into("<I", cd_bytes, rel_cd_bomb + 24, 16)  # FORGED uncompressed size!

    eocd_bytes = bytearray(raw_b[eocd_pos:])
    new_cd_offset = cd_start + delta
    struct.pack_into("<I", eocd_bytes, 16, new_cd_offset)

    forged_bomb_xlsx = raw_b[:lfh_pos] + new_lfh_entry + bytes(cd_bytes) + bytes(eocd_bytes)
    with pytest.raises(ParseError):
        xlsx.read(forged_bomb_xlsx)
    with pytest.raises(ParseError):
        xlsx.write(forged_bomb_xlsx, {})


def test_50k_rows_by_3_cols_read_and_write_under_15s():
    # Build a valid 50,000 x 3 XLSX quickly in memory (matching standard OOXML sheet1.xml)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws["A1"] = "seed"
    ws["A2"].fill = PatternFill(start_color="FFEFEFEF", end_color="FFEFEFEF", fill_type="solid")
    ws["A3"].fill = PatternFill(start_color="FFDDEEFF", end_color="FFDDEEFF", fill_type="solid")
    base_raw = _save_wb(wb)

    row_xml_parts = [
        f'<row r="{r}">'
        f'<c r="A{r}" t="inlineStr"><is><t>id_{r}</t></is></c>'
        f'<c r="B{r}" t="inlineStr"><is><t>Source text for row {r}</t></is></c>'
        f'<c r="C{r}" t="inlineStr"><is><t>Note {r}</t></is></c>'
        f"</row>"
        for r in range(1, 50001)
    ]
    big_sheet = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        "<sheetData>"
        + "".join(row_xml_parts)
        + "</sheetData></worksheet>"
    ).encode("utf-8")

    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(base_raw), "r") as zin, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            blob = big_sheet if item.filename == "xl/worksheets/sheet1.xml" else zin.read(item.filename)
            zout.writestr(item, blob)
    big_xlsx = out.getvalue()

    t0 = time.perf_counter()
    entries = xlsx.read(big_xlsx)
    read_sec = time.perf_counter() - t0
    assert len(entries) == 150000
    assert read_sec < 15.0, f"50k x 3 XLSX read took {read_sec:.2f}s (>= 15s)"

    t1 = time.perf_counter()
    edited = xlsx.write(big_xlsx, {
        "Sheet!B1": "译文第一行",
        "Sheet!B25000": "译文中间行",
        "Sheet!B50000": "译文最后一行",
    })
    write_sec = time.perf_counter() - t1
    assert write_sec < 15.0, f"50k x 3 XLSX write took {write_sec:.2f}s (>= 15s)"

    # Verify edits took effect cleanly
    after = xlsx.read(edited)
    assert len(after) == 150000
    assert after[1].source == "译文第一行"
    assert after[24999 * 3 + 1].source == "译文中间行"
    assert after[49999 * 3 + 1].source == "译文最后一行"
    print(f"\n[xlsx benchmark] 50,000x3 XLSX read={read_sec:.3f}s, write={write_sec:.3f}s")


def test_styled_empty_self_closing_cells_do_not_block_editing_following_cells():
    """Director review: self-closing <c .../> cells (styled blanks) must not swallow following cells."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws["A1"] = "seed"
    ws["A2"].fill = PatternFill(start_color="FFEFEFEF", end_color="FFEFEFEF", fill_type="solid")
    ws["A3"].fill = PatternFill(start_color="FFDDEEFF", end_color="FFDDEEFF", fill_type="solid")
    base_raw = _save_wb(wb)

    # Test both sharedStrings (t="s") and inlineStr (t="inlineStr"), with:
    # - self-closing empty cells at row start, before, between, consecutive multiple
    # - both "/> and " /> forms
    # - attribute values containing '/' and '>'
    inline_sheet = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        "<sheetData>"
        '<row r="1">'
        '<c r="A1" s="0"/>'
        '<c r="B1" t="inlineStr"><is><t>First</t></is></c>'
        '<c r="C1" s="1" />'
        '<c r="D1" s="2"/>'
        '<c r="E1" t="inlineStr"><is><t>Middle</t></is></c>'
        '<c r="F1" vm="1" cm="0" />'
        '<c r="G1" t="inlineStr"><is><t>Last</t></is></c>'
        "</row>"
        '<row r="2">'
        '<c r="A2" s="0"/><c r="B2" s="1" />'
        '<c r="C2" t="inlineStr"><is><t>AfterTwo</t></is></c>'
        "</row>"
        "</sheetData></worksheet>"
    ).encode("utf-8")

    # Also test attribute values containing '/' and '>' directly on _patch_sheet_xml
    attr_edge_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        "<sheetData>"
        '<row r="1">'
        '<c r="A1" custom="a/b>c"/>'
        '<c r="B1" custom="x/y>z" t="inlineStr"><is><t>Keep</t></is></c>'
        "</row></sheetData></worksheet>"
    ).encode("utf-8")
    patched_edge = xlsx._patch_sheet_xml(attr_edge_xml, {"B1": ("inlineStr", "Changed", "")})
    assert b'<c r="A1" custom="a/b>c"/>' in patched_edge
    assert b'<c r="B1" custom="x/y>z" t="inlineStr"><is><t>Changed</t></is></c>' in patched_edge

    def _replace_sheet1(raw_bytes: bytes, sheet_bytes: bytes) -> bytes:
        out = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as zin, zipfile.ZipFile(out, "w") as zout:
            for item in zin.infolist():
                blob = sheet_bytes if item.filename == "xl/worksheets/sheet1.xml" else zin.read(item.filename)
                zout.writestr(item, blob)
        return out.getvalue()

    inline_xlsx = _replace_sheet1(base_raw, inline_sheet)
    shared_xlsx = _convert_sheet1_inlines_to_shared_strings(inline_xlsx)

    for variant, raw in (("inline", inline_xlsx), ("shared", shared_xlsx)):
        entries = xlsx.read(raw)
        assert [e.entry_id for e in entries] == [
            "Sheet!B1", "Sheet!E1", "Sheet!G1", "Sheet!C2"
        ], variant
        edited = xlsx.write(raw, {
            "Sheet!B1": "一",
            "Sheet!E1": "二",
            "Sheet!G1": "三",
            "Sheet!C2": "四",
        })
        reopened = openpyxl.load_workbook(io.BytesIO(edited))
        s = reopened["Sheet"]
        assert s["A1"].value is None
        assert s["B1"].value == "一"
        assert s["C1"].value is None and s["D1"].value is None
        assert s["E1"].value == "二"
        assert s["F1"].value is None
        assert s["G1"].value == "三"
        assert s["A2"].value is None and s["B2"].value is None
        assert s["C2"].value == "四"


def test_illegal_xml_control_characters_in_edit_raise_before_writing():
    wb = openpyxl.Workbook()
    ws = wb.active
    ws["A1"] = "Hello"
    raw_inline = _save_wb(wb)
    raw_shared = _convert_sheet1_inlines_to_shared_strings(raw_inline)

    for raw in (raw_inline, raw_shared):
        for bad in ("bad\x00char", "bad\x01char", "bad\x0bchar", "bad\x0cchar", "bad\x1fchar", "bad\ufffechar"):
            with pytest.raises(EditConflictError):
                xlsx.write(raw, {"Sheet!A1": bad})
        # Legal XML whitespace (\t, \n, \r) still succeeds and reopens cleanly
        ok = xlsx.write(raw, {"Sheet!A1": "ok\tline1\nline2\r\nline3"})
        reopened = openpyxl.load_workbook(io.BytesIO(ok))
        assert reopened.active["A1"].value == "ok\tline1\nline2\r\nline3"
