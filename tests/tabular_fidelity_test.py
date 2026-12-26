"""Delivery fidelity verification tests for all 7 tabular/key-value formats (#1097).

Each of the 7 formats (csv, tsv, json, po, rpy, yaml, xlsx) is tested against:
1. Valid exported deliverable -> ok=True
2. Verbatim source copy impostor -> ok=False
3. Tampered non-target cell/metadata/skipped sheet -> ok=False
4. Missing/unwritten translation unit -> ok=False
Plus skipped-sheet byte-for-byte comparison, not_checked guards, and CLI validate --fidelity.
"""
from __future__ import annotations

import copy
import io
import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any, Dict, Tuple

import openpyxl
import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import core  # noqa: E402
from cli_contract_test import _assert_matches_schema  # noqa: E402
from folith import fidelity  # noqa: E402
from folith.cli.schema import COMMANDS  # noqa: E402
from folith.tabular import export as tab_export, pipeline as tab_pipe  # noqa: E402


def _make_xlsx_bytes() -> bytes:
    wb = openpyxl.Workbook()
    ws1 = wb.active
    ws1.title = "UI"
    ws1.append(["id", "source", "target", "note", "count"])
    ws1.append(["k1", "Start {0}", "", "Main menu", 10])
    ws1.append(["k2", "Quit game", "", "Exit button", 20])
    ws1.append(["k3", "Settings", "设置", "Existing", 30])
    ws2 = wb.create_sheet("Meta")
    ws2.append(["key", "value"])
    ws2.append(["version", "1.0.0"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _build_fixture(fmt: str) -> Tuple[str, bytes, Dict[str, Any], bytes, bytes, bytes]:
    """Return ``(filename, source_bytes, state, valid_out, tampered_non_target, missing_one)``."""
    mapping = None
    if fmt == "csv":
        filename = "strings.csv"
        source = (
            "id,source,target,note\n"
            "k1,Start {0},,Main menu\n"
            "k2,Quit game,,Exit button\n"
            "k3,Settings,设置,Existing\n"
        ).encode("utf-8")
        mapping = {"has_header": True, "columns": {0: "id", 1: "source", 2: "target", 3: "comment"}}
        translations = ["开始 {0}", "退出游戏", "设置"]
    elif fmt == "tsv":
        filename = "strings.tsv"
        source = (
            "id\tsource\ttarget\tnote\n"
            "k1\tStart {0}\t\tMain menu\n"
            "k2\tQuit game\t\tExit button\n"
            "k3\tSettings\t设置\tExisting\n"
        ).encode("utf-8")
        mapping = {"has_header": True, "columns": {0: "id", 1: "source", 2: "target", 3: "comment"}}
        translations = ["开始 {0}", "退出游戏", "设置"]
    elif fmt == "json":
        filename = "messages.json"
        source = (
            '{\n'
            '  "version": 1,\n'
            '  "start": "Start {0}",\n'
            '  "quit": "Quit game",\n'
            '  "ok": true\n'
            '}\n'
        ).encode("utf-8")
        translations = ["开始 {0}", "退出游戏"]
    elif fmt == "yaml":
        filename = "messages.yaml"
        source = (
            "# Header comment\n"
            "version: 1\n"
            "ui:\n"
            "  start: Start {0}\n"
            "  quit: Quit game\n"
        ).encode("utf-8")
        translations = ["开始 {0}", "退出游戏"]
    elif fmt == "po":
        filename = "messages.po"
        source = (
            'msgid ""\n'
            'msgstr "Content-Type: text/plain; charset=UTF-8\\n"\n\n'
            '#. Main menu\n'
            '#, fuzzy\n'
            'msgid "Start %s"\n'
            'msgstr ""\n\n'
            '#. Exit button\n'
            'msgid "Quit game"\n'
            'msgstr ""\n'
        ).encode("utf-8")
        translations = ["开始 %s", "退出游戏"]
    elif fmt == "rpy":
        filename = "script.rpy"
        source = (
            "# Dialogue file\n"
            "translate schinese strings:\n\n"
            '    old "Start [name]"\n'
            '    new ""\n\n'
            '    old "Quit game"\n'
            '    new ""\n'
        ).encode("utf-8")
        translations = ["开始 [name]", "退出游戏"]
    elif fmt == "xlsx":
        filename = "strings.xlsx"
        source = _make_xlsx_bytes()
        mapping = {
            "format": "xlsx",
            "sheets": {
                "UI": {"has_header": True, "columns": {0: "id", 1: "source", 2: "target", 3: "comment", 4: "ignore"}},
                "Meta": {"skip": True},
            },
        }
        translations = ["开始 {0}", "退出游戏", "设置"]
    else:
        raise ValueError(fmt)

    paras, _skipped, facts = tab_pipe.extract_tabular_source(filename, source, mapping=mapping)
    tab = tab_pipe.build_tabular_state(facts)
    state = core.new_job_state(filename)
    state["paras"] = list(paras)
    state["tabular"] = tab
    state["p1_done"] = True
    state["p2_done"] = True
    state["target_lang"] = "简体中文"
    state["delivery_config"]["deliver_original_tabular"] = True
    state["delivery_config"]["deliver_plain_docx"] = False
    state["delivery_config"]["deliver_bilingual_docx"] = False
    state["pairs"] = []
    for idx, (src, uid, tgt) in enumerate(zip(paras, tab["unit_ids"], translations)):
        pair: Dict[str, Any] = {
            "source": src,
            "target": tgt,
            "initial_target": tgt if (fmt in ("csv", "tsv", "xlsx") and idx == 2) else "",
            "reviewed": True,
            "review_status": "reviewed",
            "external_segment": {"external_id": uid},
        }
        if fmt in ("csv", "tsv", "xlsx") and idx == 2:
            pair["target_provenance"] = "imported_existing"
            pair["human_edited"] = False
        state["pairs"].append(pair)

    valid_out, _rep, _asset = tab_export.export_tabular_bytes(state, source)

    # Build missing-one-translation artifact (drop second translation)
    partial_state = copy.deepcopy(state)
    partial_state["pairs"][1]["target"] = ""
    missing_one, _rep2, _asset2 = tab_export.export_tabular_bytes(partial_state, source)

    # Build tampered non-target artifact
    if fmt == "csv":
        tampered = valid_out.replace(b"Main menu", b"TAMPERED")
    elif fmt == "tsv":
        tampered = valid_out.replace(b"Main menu", b"TAMPERED")
    elif fmt == "json":
        tampered = valid_out.replace(b'"version": 1', b'"version": 2')
    elif fmt == "yaml":
        tampered = valid_out.replace(b"version: 1", b"version: 2")
    elif fmt == "po":
        tampered = valid_out.replace(b"#. Main menu", b"#. TAMPERED")
    elif fmt == "rpy":
        tampered = valid_out.replace(b"# Dialogue file", b"# TAMPERED file")
    elif fmt == "xlsx":
        # Tamper a non-target numeric cell (E2 = 10 -> 999) inside active sheet XML
        buf = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(valid_out), "r") as zin, zipfile.ZipFile(buf, "w") as zout:
            for item in zin.infolist():
                raw = zin.read(item.filename)
                if item.filename == "xl/worksheets/sheet1.xml":
                    assert b"<v>10</v>" in raw
                    raw = raw.replace(b"<v>10</v>", b"<v>999</v>", 1)
                zout.writestr(item, raw)
        tampered = buf.getvalue()
    else:
        raise ValueError(fmt)

    return filename, source, state, valid_out, tampered, missing_one


@pytest.mark.parametrize("fmt", ["csv", "tsv", "json", "po", "rpy", "yaml", "xlsx"])
def test_tabular_fidelity_four_required_cases_all_7_formats(fmt):
    filename, source, state, valid_out, tampered, missing_one = _build_fixture(fmt)
    exp_name = tab_export.tabular_asset_name(filename)

    # 1. Valid exported deliverable -> ok=True
    res_ok = fidelity.inspect_delivery_fidelity(
        state, source, valid_out, source_filename=filename, exported_filename=exp_name
    )
    assert res_ok["checked"] is True
    assert res_ok["ok"] is True, res_ok
    assert res_ok["status"] == "checked"
    assert res_ok["source_format"] == fmt
    assert res_ok["exported_format"] == fmt
    assert res_ok["tabular"]["unit_order_match"] is True
    assert res_ok["tabular"]["mismatched_target_units"] == 0
    assert res_ok["tabular"]["non_target_mismatch_count"] == 0
    if fmt == "xlsx":
        assert res_ok["tabular"]["skipped_sheets_checked"] == 1
        assert res_ok["tabular"]["skipped_sheets_mismatch_count"] == 0

    # 2. Verbatim source copy impostor -> ok=False
    res_imp = fidelity.inspect_delivery_fidelity(
        state, source, source, source_filename=filename, exported_filename=exp_name
    )
    assert res_imp["ok"] is False, res_imp
    assert res_imp["has_translated_content"] is False
    assert res_imp["tabular"]["unwritten_target_units"] >= 1

    # 3. Tampered non-target cell / metadata -> ok=False
    res_tamp = fidelity.inspect_delivery_fidelity(
        state, source, tampered, source_filename=filename, exported_filename=exp_name
    )
    assert res_tamp["checked"] is True
    assert res_tamp["ok"] is False, res_tamp
    assert res_tamp["tabular"]["non_target_mismatch_count"] >= 1

    # 4. Missing/unwritten one translation unit -> ok=False
    res_miss = fidelity.inspect_delivery_fidelity(
        state, source, missing_one, source_filename=filename, exported_filename=exp_name
    )
    assert res_miss["checked"] is True
    assert res_miss["ok"] is False, res_miss
    assert res_miss["tabular"]["mismatched_target_units"] >= 1
    assert res_miss["tabular"]["unwritten_target_units"] >= 1


def test_xlsx_skipped_sheet_byte_for_byte_tamper_is_rejected():
    filename, source, state, valid_out, _tampered, _missing_one = _build_fixture("xlsx")
    exp_name = tab_export.tabular_asset_name(filename)

    # Modify a single whitespace byte in the skipped worksheet XML (sheet2.xml)
    buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(valid_out), "r") as zin, zipfile.ZipFile(buf, "w") as zout:
        for item in zin.infolist():
            raw = zin.read(item.filename)
            if item.filename == "xl/worksheets/sheet2.xml":
                raw = raw + b" "
            zout.writestr(item, raw)
    tampered_skipped = buf.getvalue()

    res = fidelity.inspect_delivery_fidelity(
        state, source, tampered_skipped, source_filename=filename, exported_filename=exp_name
    )
    assert res["checked"] is True
    assert res["ok"] is False
    assert res["tabular"]["skipped_sheets_checked"] == 1
    assert res["tabular"]["skipped_sheets_mismatch_count"] == 1


def test_tabular_fidelity_not_checked_guards_never_report_ok():
    filename, source, state, valid_out, _tampered, _missing_one = _build_fixture("csv")
    exp_name = tab_export.tabular_asset_name(filename)

    # Missing tabular state
    no_tab = copy.deepcopy(state)
    no_tab.pop("tabular", None)
    r1 = fidelity.inspect_delivery_fidelity(no_tab, source, valid_out, source_filename=filename, exported_filename=exp_name)
    assert r1["status"] == "not_checked" and r1["checked"] is False and r1["ok"] is False

    # Unconfirmed mapping for CSV
    unconf = copy.deepcopy(state)
    unconf["tabular"]["mapping_confirmed"] = False
    r2 = fidelity.inspect_delivery_fidelity(unconf, source, valid_out, source_filename=filename, exported_filename=exp_name)
    assert r2["status"] == "not_checked" and r2["checked"] is False and r2["ok"] is False

    # Format mismatch (.csv source vs .json exported)
    r3 = fidelity.inspect_delivery_fidelity(state, source, b'{"a":"b"}', source_filename=filename, exported_filename="out.json")
    assert r3["status"] == "not_checked" and r3["checked"] is False and r3["ok"] is False

    # Missing pairs
    no_pairs = copy.deepcopy(state)
    no_pairs["pairs"] = []
    r4 = fidelity.inspect_delivery_fidelity(no_pairs, source, valid_out, source_filename=filename, exported_filename=exp_name)
    assert r4["status"] == "not_checked" and r4["checked"] is False and r4["ok"] is False


def test_cli_validate_fidelity_tabular_snapshot_and_artifact(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    filename, source, state, _valid_out, tampered, _missing_one = _build_fixture("xlsx")
    job_id = "tab-xlsx-fid"

    old = core.OUTPUT_DIR
    core.OUTPUT_DIR = data_dir
    try:
        core.save_job_state(job_id, state)
        core.save_source(job_id, source)
        core.create_delivery_snapshot(job_id, state)
    finally:
        core.OUTPUT_DIR = old

    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["FOLITH_DESKTOP_DATA_DIR"] = str(data_dir)
    env.pop("FOLITH_OUTPUT_DIR", None)

    def _run(args):
        return subprocess.run(
            [sys.executable, "-m", "folith.cli", *args],
            cwd=str(ROOT), env=env, capture_output=True, text=True, encoding="utf-8", check=False,
        )

    # 1. Auto-discovered snapshot delivery artifact passes fidelity & schema
    res = _run(["validate", job_id, "--fidelity", "--json", "--data-dir", str(data_dir)])
    assert res.returncode == 0, res.stderr
    payload = json.loads(res.stdout)
    _assert_matches_schema(payload, COMMANDS["validate"]["result_schema"], path="$.validate")
    assert payload["fidelity"]["checked"] is True
    assert payload["fidelity"]["ok"] is True
    assert payload["fidelity"]["source_format"] == "xlsx"
    assert payload["fidelity"]["tabular"]["skipped_sheets_checked"] == 1
    assert payload["fidelity"]["tabular"]["skipped_sheets_mismatch_count"] == 0

    # 2. Tampered --artifact fails fidelity
    tamp_path = tmp_path / "tampered.xlsx"
    tamp_path.write_bytes(tampered)
    res_tamp = _run([
        "validate", job_id, "--fidelity", "--artifact", str(tamp_path),
        "--json", "--data-dir", str(data_dir),
    ])
    assert res_tamp.returncode == 0, res_tamp.stderr
    p_tamp = json.loads(res_tamp.stdout)
    _assert_matches_schema(p_tamp, COMMANDS["validate"]["result_schema"], path="$.validate")
    assert p_tamp["fidelity"]["checked"] is True
    assert p_tamp["fidelity"]["ok"] is False
    assert p_tamp["fidelity"]["tabular"]["non_target_mismatch_count"] >= 1


def test_half_translated_job_is_not_ok_with_untranslated_code_and_locked_excluded():
    # 25 untranslated non-locked units + 1 translated + 2 locked empty units
    lines = ["id,source,target\n"]
    lines.append("k0,Translated line,,\n".replace(",,", ","))
    for i in range(1, 26):
        lines.append(f"u{i:02d},Untranslated line {i},\n")
    lines.append("lk1,12345,\n")
    lines.append("lk2,{0},\n")
    source = "".join(lines).encode("utf-8")
    mapping = {"has_header": True, "columns": {0: "id", 1: "source", 2: "target"}}
    paras, _skipped, facts = tab_pipe.extract_tabular_source("half.csv", source, mapping=mapping)
    tab = tab_pipe.build_tabular_state(facts)
    state = core.new_job_state("half.csv")
    state["paras"] = list(paras)
    state["tabular"] = tab
    state["p1_done"] = True
    state["p2_done"] = True
    state["pairs"] = []
    for idx, (src, uid) in enumerate(zip(paras, tab["unit_ids"])):
        if idx == 0:
            state["pairs"].append({
                "source": src,
                "target": "已译行",
                "external_segment": {"external_id": uid},
            })
        elif idx >= 26:
            state["pairs"].append({
                "source": src,
                "target": "",
                "readonly": True,
                "target_provenance": "tabular_locked",
                "external_segment": {"external_id": uid},
            })
        else:
            state["pairs"].append({
                "source": src,
                "target": "",
                "external_segment": {"external_id": uid},
            })

    exported, _rep, exp_name = tab_export.export_tabular_bytes(state, source)
    res = fidelity.inspect_delivery_fidelity(
        state, source, exported, source_filename="half.csv", exported_filename=exp_name
    )
    assert res["checked"] is True
    assert res["ok"] is False
    assert res["status"] == "untranslated"
    assert res["tabular"]["untranslated_count"] == 25
    assert len(res["tabular"]["untranslated_unit_ids"]) == 20
    assert res["tabular"]["untranslated_unit_ids"][0] == tab["unit_ids"][1]
    assert tab["unit_ids"][26] not in res["tabular"]["untranslated_unit_ids"]
    assert tab["unit_ids"][27] not in res["tabular"]["untranslated_unit_ids"]

    # Translate all 25 remaining non-locked units, keep 2 locked rows empty -> ok=True!
    for idx in range(1, 26):
        state["pairs"][idx]["target"] = f"已译 {idx}"
    exported_full, _rep2, exp_name2 = tab_export.export_tabular_bytes(state, source)
    res_full = fidelity.inspect_delivery_fidelity(
        state, source, exported_full, source_filename="half.csv", exported_filename=exp_name2
    )
    assert res_full["checked"] is True
    assert res_full["ok"] is True
    assert res_full["status"] == "checked"
    assert res_full["tabular"]["untranslated_count"] == 0
    assert res_full["tabular"]["untranslated_unit_ids"] == []


def _make_rich_xlsx_with_all_structures() -> bytes:
    from openpyxl.chart import BarChart, Reference
    from openpyxl.comments import Comment
    from openpyxl.formatting.rule import CellIsRule
    from openpyxl.styles import Font, PatternFill
    from openpyxl.workbook.defined_name import DefinedName
    from openpyxl.worksheet.datavalidation import DataValidation

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "UI"
    ws.append(["id", "source", "target", "note", "hidden_col", "val"])
    ws.append(["k1", "Start {0}", "", "Main menu", "secret1", 10])
    ws.append(["k2", "Quit game", "", "Exit button", "secret2", 20])
    ws.append(["k3", "Hidden row text", "", "Hidden note", "secret3", 30])
    ws.append(["k4", "Banner", "", "", "", 40])

    # Cell styles (on both target and non-target cells)
    ws["B2"].font = Font(bold=True, color="FF0000")
    ws["C2"].font = Font(italic=True, color="0000FF")
    ws["D2"].fill = PatternFill(start_color="FFFF00", end_color="FFFF00", fill_type="solid")

    # Column width & hidden column
    ws.column_dimensions["B"].width = 32
    ws.column_dimensions["E"].hidden = True

    # Hidden row
    ws.row_dimensions[4].hidden = True

    # Merged cells (outside target cells)
    ws.merge_cells("D5:E5")

    # Data validation
    dv = DataValidation(type="list", formula1='"A,B,C"', allow_blank=True)
    ws.add_data_validation(dv)
    dv.add("F2:F5")

    # Conditional formatting
    ws.conditional_formatting.add(
        "F2:F5",
        CellIsRule(operator="greaterThan", formula=["15"], fill=PatternFill(start_color="00FF00", end_color="00FF00", fill_type="solid")),
    )

    # Cell comment
    ws["B2"].comment = Comment("Translator note", "Author")

    # Defined name on workbook
    wb.defined_names.add(DefinedName("GameTitle", attr_text="UI!$B$2"))

    # Embedded chart
    chart = BarChart()
    chart.add_data(Reference(ws, min_col=6, min_row=1, max_row=5), titles_from_data=True)
    ws.add_chart(chart, "H2")

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _rewrite_xlsx_zip(data: bytes, mutator) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data), "r") as zin, zipfile.ZipFile(buf, "w") as zout:
        for item in zin.infolist():
            raw = zin.read(item.filename)
            raw = mutator(item.filename, raw)
            zout.writestr(item, raw)
    return buf.getvalue()


@pytest.mark.parametrize(
    "tamper_kind",
    [
        "merge_cells",
        "hidden_row",
        "hidden_col",
        "col_width",
        "target_cell_style",
        "non_target_cell_style",
        "styles_part",
        "data_validation",
        "conditional_formatting",
        "defined_name",
        "comment_part",
        "chart_part",
    ],
)
def test_xlsx_structural_and_part_integrity_rejects_every_tamper_category(tamper_kind):
    import re as _re

    source = _make_rich_xlsx_with_all_structures()
    mapping = {
        "format": "xlsx",
        "sheets": {
            "UI": {
                "has_header": True,
                "columns": {0: "id", 1: "source", 2: "target", 3: "comment", 4: "ignore", 5: "ignore"},
            }
        },
    }
    paras, _skipped, facts = tab_pipe.extract_tabular_source("rich.xlsx", source, mapping=mapping)
    tab = tab_pipe.build_tabular_state(facts)
    state = core.new_job_state("rich.xlsx")
    state["paras"] = list(paras)
    state["tabular"] = tab
    state["p1_done"] = True
    state["p2_done"] = True
    state["pairs"] = []
    # Unit 2 is on row 4 (hidden row -> locked!); translate all unlocked units
    recomputed = tab_pipe.recompute_units(state, source)
    for idx, u in enumerate(recomputed["units"]):
        if u.locked:
            state["pairs"].append({
                "source": u.source,
                "target": "",
                "readonly": True,
                "target_provenance": "tabular_locked",
                "external_segment": {"external_id": u.unit_id},
            })
        else:
            tgt = "开始 {0}" if "{0}" in u.source else f"译文 {idx}"
            state["pairs"].append({
                "source": u.source,
                "target": tgt,
                "external_segment": {"external_id": u.unit_id},
            })

    valid_out, _rep, exp_name = tab_export.export_tabular_bytes(state, source)
    ok_res = fidelity.inspect_delivery_fidelity(
        state, source, valid_out, source_filename="rich.xlsx", exported_filename=exp_name
    )
    assert ok_res["checked"] is True
    assert ok_res["ok"] is True, ok_res

    def mutate(name: str, raw: bytes) -> bytes:
        if tamper_kind == "merge_cells" and name == "xl/worksheets/sheet1.xml":
            assert b"D5:E5" in raw
            return raw.replace(b"D5:E5", b"D5:F5", 1)
        if tamper_kind == "hidden_row" and name == "xl/worksheets/sheet1.xml":
            assert b'hidden="1"' in raw
            return _re.sub(rb'(<row\b[^>]*\br="4"[^>]*)\bhidden="1"', rb'\1hidden="0"', raw, count=1)
        if tamper_kind == "hidden_col" and name == "xl/worksheets/sheet1.xml":
            assert b'hidden="1"' in raw
            return _re.sub(rb'(<col\b[^>]*)\bhidden="1"', rb'\1hidden="0"', raw, count=1)
        if tamper_kind == "col_width" and name == "xl/worksheets/sheet1.xml":
            assert b'width="32' in raw
            return _re.sub(rb'(<col\b[^>]*\bwidth=")32(\.0)?"', rb'\g<1>99"', raw, count=1)
        if tamper_kind == "target_cell_style" and name == "xl/worksheets/sheet1.xml":
            return _re.sub(rb'(<c\b[^>]*\br="C2"[^>]*\bs=")\d+"', rb'\g<1>0"', raw, count=1)
        if tamper_kind == "non_target_cell_style" and name == "xl/worksheets/sheet1.xml":
            return _re.sub(rb'(<c\b[^>]*\br="D2"[^>]*\bs=")\d+"', rb'\g<1>0"', raw, count=1)
        if tamper_kind == "styles_part" and name == "xl/styles.xml":
            return raw + b" "
        if tamper_kind == "data_validation" and name == "xl/worksheets/sheet1.xml":
            assert b"A,B,C" in raw
            return raw.replace(b"A,B,C", b"A,B,Z", 1)
        if tamper_kind == "conditional_formatting" and name == "xl/worksheets/sheet1.xml":
            assert b"<formula>15</formula>" in raw
            return raw.replace(b"<formula>15</formula>", b"<formula>99</formula>", 1)
        if tamper_kind == "defined_name" and name == "xl/workbook.xml":
            assert b"GameTitle" in raw
            return raw.replace(b"GameTitle", b"OtherName", 1)
        if tamper_kind == "comment_part" and name.startswith("xl/comments"):
            return raw + b" "
        if tamper_kind == "chart_part" and name.startswith("xl/charts/"):
            return raw + b" "
        return raw

    tampered = _rewrite_xlsx_zip(valid_out, mutate)
    assert tampered != valid_out, f"mutator did not change bytes for {tamper_kind}"

    bad_res = fidelity.inspect_delivery_fidelity(
        state, source, tampered, source_filename="rich.xlsx", exported_filename=exp_name
    )
    assert bad_res["checked"] is True
    assert bad_res["ok"] is False, (tamper_kind, bad_res)
    assert bad_res["tabular"]["non_target_mismatch_count"] >= 1, (tamper_kind, bad_res)
