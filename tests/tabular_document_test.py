"""Tests for folith.tabular.document open_document / write_document across all 7 formats (#1098)."""
from __future__ import annotations

import io
import resource
import sys
import time
import zipfile

import openpyxl
import pytest
from openpyxl.comments import Comment

from folith.tabular import EditConflictError, document
from tabular_xlsx_test import _convert_sheet1_inlines_to_shared_strings, _save_wb


def test_all_seven_formats_end_to_end_open_translate_write_reopen():
    # 1. CSV (bilingual with header, comment, context, max_length, existing target, locked var-only, broken var, formula risk)
    csv_raw = (
        "ID,Source,Target,Comment,Context,Max Length\n"
        "k1,Hello {name}!,,Greeting,Menu,10\n"
        "k2,Already done,已有译文,Note,Menu,20\n"
        "k3,https://example.com/docs,,URL only,Help,50\n"
        "k4,Score +100,,Risk test,HUD,5\n"
        "k5,Bad {var} test,,Placeholder test,HUD,30\n"
        "k6,,,Empty source skipped,HUD,10\n"
    ).encode("utf-8")
    doc_csv = document.open_document("strings.csv", csv_raw)
    assert doc_csv["status"] == "ready" and doc_csv["bilingual"] is True
    by_id = {u.unit_id: u for u in doc_csv["units"]}
    # Empty source k6 (r6) is NOT listed
    assert list(by_id.keys()) == ["r1", "r2", "r3", "r4", "r5"]
    assert by_id["r1"].comment == "Greeting" and by_id["r1"].context == "Menu" and by_id["r1"].max_length == 10
    assert by_id["r2"].target == "已有译文" and by_id["r2"].translatable is False
    assert by_id["r3"].locked is True and by_id["r3"].lock_reason == "non_translatable_only"

    # Stable IDs on repeat open
    assert [u.unit_id for u in document.open_document("strings.csv", csv_raw)["units"]] == list(by_id.keys())

    csv_out, csv_rep = document.write_document(
        csv_raw,
        doc_csv["mapping"],
        {
            "r1": "你好 {name}！",
            "r2": "不应该覆盖已有译文",
            "r4": "+100 分超长译文",   # formula risk '+' AND exceeds max_length 5
            "r5": "丢失了变量",         # broken placeholder -> skipped by default!
        },
        filename="strings.csv",
    )
    assert csv_rep["written_count"] == 2
    assert csv_rep["skipped_count"] == 2
    skip_reasons = {s["unit_id"]: s["reason"] for s in csv_rep["skipped"]}
    assert skip_reasons == {"r2": "existing_translation_preserved", "r5": "broken_placeholders"}
    assert len(csv_rep["placeholder_issues"]) == 1 and csv_rep["placeholder_issues"][0]["unit_id"] == "r5"
    assert len(csv_rep["length_issues"]) == 1 and csv_rep["length_issues"][0]["unit_id"] == "r4"
    assert len(csv_rep["formula_risks"]) == 1 and csv_rep["formula_risks"][0]["trigger"] == "+"

    # Re-open and verify every unit + stable IDs
    re_csv = document.open_document("strings.csv", csv_out, doc_csv["mapping"])
    re_by_id = {u.unit_id: u for u in re_csv["units"]}
    assert list(re_by_id.keys()) == list(by_id.keys())
    assert re_by_id["r1"].source == "Hello {name}!" and re_by_id["r1"].target == "你好 {name}！"
    assert re_by_id["r2"].target == "已有译文"  # untouched
    assert re_by_id["r4"].target == "+100 分超长译文"
    assert re_by_id["r5"].target == ""  # broken placeholder was NOT written

    # Retranslate existing when flag=True
    csv_out2, csv_rep2 = document.write_document(
        csv_raw,
        doc_csv["mapping"],
        {"r2": "强制重译"},
        filename="strings.csv",
        retranslate_existing=True,
    )
    assert csv_rep2["written_count"] == 1
    assert {u.unit_id: u for u in document.open_document("strings.csv", csv_out2, doc_csv["mapping"])["units"]}["r2"].target == "强制重译"

    # 2. TSV (no header row: has_header=False)
    tsv_raw = b"k1\tStart\t\nk2\tQuit\t\n"
    tsv_map = {"format": "tsv", "has_header": False, "columns": {0: "id", 1: "source", 2: "target"}}
    doc_tsv = document.open_document("menu.tsv", tsv_raw, tsv_map)
    assert [u.unit_id for u in doc_tsv["units"]] == ["r0", "r1"]
    tsv_out, tsv_rep = document.write_document(tsv_raw, doc_tsv["mapping"], {"r0": "开始", "r1": "退出"}, filename="menu.tsv")
    assert tsv_rep["written_count"] == 2
    re_tsv = {u.unit_id: u for u in document.open_document("menu.tsv", tsv_out, tsv_map)["units"]}
    assert re_tsv["r0"].target == "开始" and re_tsv["r1"].target == "退出"
    assert re_tsv["r0"].source == "Start"

    # 3. JSON (monolingual -> replaces original value; non-translatable locked)
    json_raw = b'{\n  "ui": {\n    "title": "Welcome {user}",\n    "only_var": "{id}",\n    "ver": "1.2.3"\n  }\n}\n'
    doc_json = document.open_document("en.json", json_raw)
    assert doc_json["bilingual"] is False
    j_units = {u.unit_id: u for u in doc_json["units"]}
    assert j_units["$/ui/only_var"].locked is True and j_units["$/ui/ver"].locked is True
    json_out, json_rep = document.write_document(json_raw, doc_json["mapping"], {"$/ui/title": "欢迎 {user}"}, filename="en.json")
    assert json_rep["written_count"] == 1
    re_json = {u.unit_id: u for u in document.open_document("en.json", json_out)["units"]}
    assert re_json["$/ui/title"].source == "欢迎 {user}"
    assert re_json["$/ui/only_var"].source == "{id}"

    # 4. YAML (monolingual Rails en: root + block scalar)
    yaml_raw = b"en:\n  greeting: Hello $name\n  note: |\n    Line one\n    Line two\n  punct: \"---\"\n"
    doc_yaml = document.open_document("en.yml", yaml_raw)
    y_units = {u.unit_id: u for u in doc_yaml["units"]}
    assert y_units["en.punct"].locked is True
    yaml_out, yaml_rep = document.write_document(
        yaml_raw,
        doc_yaml["mapping"],
        {"en.greeting": "你好 $name", "en.note": "第一行\n第二行\n"},
        filename="en.yml",
    )
    assert yaml_rep["written_count"] == 2
    re_yaml = {u.unit_id: u for u in document.open_document("en.yml", yaml_out)["units"]}
    assert re_yaml["en.greeting"].source == "你好 $name"
    assert re_yaml["en.note"].source == "第一行\n第二行\n"

    # 5. PO (bilingual + fuzzy cleared only on edited message + plural units + msgctxt)
    po_raw = (
        'msgid ""\n'
        'msgstr "Content-Type: text/plain; charset=UTF-8\\n"\n\n'
        '#, fuzzy, python-format\n'
        'msgctxt "menu"\n'
        'msgid "Hello %s"\n'
        'msgstr "旧模糊译文 %s"\n\n'
        '#, fuzzy\n'
        'msgid "Untouched fuzzy"\n'
        'msgstr "保持模糊"\n\n'
        'msgid "%d apple"\n'
        'msgid_plural "%d apples"\n'
        'msgstr[0] ""\n'
        'msgstr[1] ""\n'
    ).encode("utf-8")
    doc_po = document.open_document("app.po", po_raw)
    po_units = {u.unit_id: u for u in doc_po["units"]}
    assert po_units["po:0"].context == "menu"
    assert "po:2:plural:0" in po_units and "po:2:plural:1" in po_units
    po_out, po_rep = document.write_document(
        po_raw,
        doc_po["mapping"],
        {
            "po:0": "你好 %s",
            "po:2:plural:0": "%d 个苹果",
            "po:2:plural:1": "%d 个苹果（复数）",
        },
        filename="app.po",
        retranslate_existing=True,
    )
    assert po_rep["written_count"] == 3
    po_text = po_out.decode("utf-8")
    # Edited message lost 'fuzzy' while keeping 'python-format'
    assert "#, python-format\nmsgctxt \"menu\"" in po_text
    # Untouched message kept its '#, fuzzy' intact!
    assert '#, fuzzy\nmsgid "Untouched fuzzy"' in po_text
    re_po = {u.unit_id: u for u in document.open_document("app.po", po_out)["units"]}
    assert re_po["po:0"].target == "你好 %s" and re_po["po:0"].meta["fuzzy"] is False
    assert re_po["po:1"].target == "保持模糊" and re_po["po:1"].meta["fuzzy"] is True
    assert re_po["po:2:plural:0"].target == "%d 个苹果"
    assert re_po["po:2:plural:1"].target == "%d 个苹果（复数）"

    # 6. RPY (bilingual dialogue + strings)
    rpy_raw = (
        'translate zh start_1:\n'
        '    # hero "Hello [name], press {b}Start{/b}."\n'
        '    hero ""\n\n'
        'translate zh strings:\n'
        '    old "Options"\n'
        '    new ""\n'
    ).encode("utf-8")
    doc_rpy = document.open_document("script.rpy", rpy_raw)
    rpy_units = {u.unit_id: u for u in doc_rpy["units"]}
    assert len(rpy_units) == 2
    d_uid = next(uid for uid in rpy_units if uid.startswith("rpy:block:"))
    s_uid = next(uid for uid in rpy_units if uid.startswith("rpy:strings:"))
    rpy_out, rpy_rep = document.write_document(
        rpy_raw,
        doc_rpy["mapping"],
        {d_uid: "你好 [name]，按 {b}开始{/b}。", s_uid: "选项"},
        filename="script.rpy",
    )
    assert rpy_rep["written_count"] == 2
    re_rpy = {u.unit_id: u for u in document.open_document("script.rpy", rpy_out)["units"]}
    assert re_rpy[d_uid].target == "你好 [name]，按 {b}开始{/b}。"
    assert re_rpy[s_uid].target == "选项"

    # 7. XLSX (multi-sheet with per-sheet mappings, hidden sheet, hidden row, hidden col, comments, sharedStrings)
    wb = openpyxl.Workbook()
    ws1 = wb.active
    ws1.title = "UI"
    ws1.append(["ID", "Source", "Target", "Max Length"])
    ws1.append(["u1", "Play {mode}", "", "15"])
    ws1["B2"].comment = Comment("Main button", "Dev")
    ws1.append(["u2", "Hidden row text", "", "20"])
    ws1.row_dimensions[3].hidden = True
    ws1.append(["u3", "12345", "", "10"])

    ws2 = wb.create_sheet("MonoNoHeader")
    ws2.append(["Solo line one"])
    ws2.append(["Solo line two"])

    ws3 = wb.create_sheet("HiddenSheet")
    ws3.sheet_state = "hidden"
    ws3.append(["Source"])
    ws3.append(["Secret text"])

    xlsx_raw = _convert_sheet1_inlines_to_shared_strings(_save_wb(wb))
    xlsx_map = {
        "format": "xlsx",
        "sheets": {
            "UI": {"has_header": True, "columns": {0: "id", 1: "source", 2: "target", 3: "max_length"}},
            "MonoNoHeader": {"has_header": False, "columns": {0: "source"}},
            "HiddenSheet": {"has_header": True, "columns": {0: "source"}},
        },
    }
    doc_xlsx = document.open_document("loc.xlsx", xlsx_raw, xlsx_map)
    x_units = {u.unit_id: u for u in doc_xlsx["units"]}
    assert x_units["UI!B2"].comment == "Main button" and x_units["UI!B2"].max_length == 15
    assert x_units["UI!B3"].locked is True and x_units["UI!B3"].lock_reason == "hidden_row"
    assert x_units["UI!B4"].locked is True and x_units["UI!B4"].lock_reason == "non_translatable_only"
    assert x_units["HiddenSheet!A2"].locked is True and x_units["HiddenSheet!A2"].lock_reason == "hidden_sheet"
    assert x_units["MonoNoHeader!A1"].locked is False

    xlsx_out, xlsx_rep = document.write_document(
        xlsx_raw,
        doc_xlsx["mapping"],
        {
            "UI!B2": "游玩 {mode}",
            "MonoNoHeader!A1": "单语第一行",
        },
        filename="loc.xlsx",
    )
    assert xlsx_rep["written_count"] == 2
    re_xlsx = {u.unit_id: u for u in document.open_document("loc.xlsx", xlsx_out, xlsx_map)["units"]}
    assert re_xlsx["UI!B2"].source == "Play {mode}" and re_xlsx["UI!B2"].target == "游玩 {mode}"
    assert re_xlsx["MonoNoHeader!A1"].source == "单语第一行"
    assert re_xlsx["MonoNoHeader!A2"].source == "Solo line two"


def test_needs_mapping_and_strict_error_rejections():
    # 1. Undecided headers without explicit mapping -> status="needs_mapping", never guesses
    ambig_csv = b"ColA,ColB\nHello,World\n"
    opened = document.open_document("ambig.csv", ambig_csv)
    assert opened["status"] == "needs_mapping"
    assert opened["needs_mapping"] is True
    assert opened["units"] == []
    assert any(s["role"] == "undecided" for s in opened["suggested_mapping"]["suggestions"])

    # 2. Bad mapping (missing source / target == source / duplicate col) -> EditConflictError
    for bad_map in (
        {"format": "csv", "has_header": True, "columns": {0: "id", 1: "target"}},
        {"format": "csv", "has_header": True, "columns": {"source": 0, "target": 0}},
        {"format": "csv", "has_header": "yes", "columns": {0: "source"}},
    ):
        with pytest.raises(EditConflictError):
            document.open_document("ambig.csv", ambig_csv, bad_map)
        with pytest.raises(EditConflictError):
            document.write_document(ambig_csv, bad_map, {"r1": "x"}, filename="ambig.csv")

    # 3. Attempting to write to a locked unit -> EditConflictError
    locked_csv = b"ID,Source,Target\nk1,12345,\nk2,Hello,\n"
    doc_l = document.open_document("locked.csv", locked_csv)
    with pytest.raises(EditConflictError):
        document.write_document(locked_csv, doc_l["mapping"], {"r1": "一二三四五"}, filename="locked.csv")

    # 4. File changed (content digest mismatch) -> EditConflictError
    modified_csv = locked_csv + b"k3,Extra,\n"
    with pytest.raises(EditConflictError):
        document.write_document(modified_csv, doc_l["mapping"], {"r2": "你好"}, filename="locked.csv")


def test_50k_rows_csv_and_xlsx_full_cycle_under_30s_with_peak_memory():
    def _rss_mib() -> float:
        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return rss / (1024 * 1024) if sys.platform == "darwin" else rss / 1024.0

    # 1. 50,000-row CSV full cycle: open -> translate -> write -> reopen
    csv_lines = ["ID,Source,Target\n"] + [f"id_{i},Source item {i},\n" for i in range(1, 50001)]
    big_csv = "".join(csv_lines).encode("utf-8")

    t0 = time.perf_counter()
    doc_c = document.open_document("big.csv", big_csv)
    assert len(doc_c["units"]) == 50000
    translations_c = {u.unit_id: f"译文 {idx}" for idx, u in enumerate(doc_c["units"])}
    out_csv, rep_c = document.write_document(big_csv, doc_c["mapping"], translations_c, filename="big.csv")
    re_c = document.open_document("big.csv", out_csv, doc_c["mapping"])
    csv_elapsed = time.perf_counter() - t0
    rss_after_csv = _rss_mib()

    assert rep_c["written_count"] == 50000
    assert len(re_c["units"]) == 50000
    assert re_c["units"][0].target == "译文 0"
    assert re_c["units"][-1].target == "译文 49999"
    assert csv_elapsed < 30.0, f"50k CSV cycle took {csv_elapsed:.2f}s (>= 30s)"

    # 2. 50,000-row XLSX full cycle: open -> translate -> write -> reopen
    wb = openpyxl.Workbook()
    ws = wb.active
    ws["A1"] = "seed"
    base_raw = _save_wb(wb)
    row_xml = [
        '<row r="1">'
        '<c r="A1" t="inlineStr"><is><t>ID</t></is></c>'
        '<c r="B1" t="inlineStr"><is><t>Source</t></is></c>'
        '<c r="C1" t="inlineStr"><is><t>Target</t></is></c>'
        "</row>"
    ] + [
        f'<row r="{r}">'
        f'<c r="A{r}" t="inlineStr"><is><t>id_{r - 1}</t></is></c>'
        f'<c r="B{r}" t="inlineStr"><is><t>Source text {r - 1}</t></is></c>'
        f"</row>"
        for r in range(2, 50002)
    ]
    big_sheet = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        "<sheetData>" + "".join(row_xml) + "</sheetData></worksheet>"
    ).encode("utf-8")
    out_zip = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(base_raw), "r") as zin, zipfile.ZipFile(out_zip, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            blob = big_sheet if item.filename == "xl/worksheets/sheet1.xml" else zin.read(item.filename)
            zout.writestr(item, blob)
    big_xlsx = out_zip.getvalue()

    t1 = time.perf_counter()
    doc_x = document.open_document("big.xlsx", big_xlsx)
    assert len(doc_x["units"]) == 50000
    translations_x = {u.unit_id: f"译文 {idx}" for idx, u in enumerate(doc_x["units"])}
    out_xlsx, rep_x = document.write_document(big_xlsx, doc_x["mapping"], translations_x, filename="big.xlsx")
    re_x = document.open_document("big.xlsx", out_xlsx, doc_x["mapping"])
    xlsx_elapsed = time.perf_counter() - t1
    rss_after_xlsx = _rss_mib()

    assert rep_x["written_count"] == 50000
    assert len(re_x["units"]) == 50000
    assert re_x["units"][0].target == "译文 0"
    assert re_x["units"][-1].target == "译文 49999"
    assert xlsx_elapsed < 30.0, f"50k XLSX cycle took {xlsx_elapsed:.2f}s (>= 30s)"

    print(
        f"\n[document benchmark] 50k CSV={csv_elapsed:.3f}s (RSS={rss_after_csv:.1f} MiB), "
        f"50k XLSX={xlsx_elapsed:.3f}s (RSS={rss_after_xlsx:.1f} MiB)"
    )
