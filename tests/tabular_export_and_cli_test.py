"""End-to-end tests for tabular QA, lossless original-tabular export, CLI --mapping, and GUI admission (#1098)."""
from __future__ import annotations

import contextlib
import io
import json
import re
from pathlib import Path

import openpyxl
import pytest

import core
from folith.application import cli_export_formats, commands, job_config
from folith.cli import entry as cli_entry
from folith.engine import delivery_state
from folith.qt import adapter
from folith.tabular import document, export as tab_export, pipeline as tab_pipe


def _save_wb(wb) -> bytes:
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _parse_batch_sources(user_prompt: str) -> list[str]:
    from folith.batch_alignment import numbered_prompt

    user_prompt = numbered_prompt(user_prompt)
    marker = "【待翻译段落（按序号返回等长数组）】\n"
    idx = user_prompt.rfind(marker)
    assert idx != -1
    block = user_prompt[idx + len(marker) :]
    items: list[str] = []
    for line in block.splitlines():
        m = re.match(r"^\d+\.\s+(.*)$", line)
        if m:
            items.append(m.group(1))
    return items


def _run_cli(args: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = cli_entry.main(args)
    return rc, out.getvalue(), err.getvalue()


def _seed_fake_connection(data_dir: Path) -> None:
    cfg = {
        "provider": "OpenAI",
        "model": "gpt-test",
        "api_key": "sk-test-fake",
        "base_url": "http://127.0.0.1:9999/v1",
        "connections": [
            {
                "id": "conn-1",
                "name": "LocalFake",
                "provider": "OpenAI",
                "model": "gpt-test",
                "models": ["gpt-test"],
                "api_key": "sk-test-fake",
                "base_url": "http://127.0.0.1:9999/v1",
                "protocol": "openai_compat",
            }
        ],
        "connection_roles": {"translation": "conn-1"},
        "connection_models": {"translation": "gpt-test"},
    }
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "provider_config.json").write_text(json.dumps(cfg), encoding="utf-8")


def test_all_seven_formats_import_translate_export_only_targets_change(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    monkeypatch.setattr(core, "OUTPUT_DIR", data_dir)

    # Build 7 realistic samples
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "UI"
    ws.append(["ID", "Source", "Target", "Comment"])
    ws.append(["x1", "Play {mode}", "", "Main button"])
    ws.append(["x2", "Keep existing", "保留旧译", "Keep me"])
    ws.append(["x3", "99999", "", "Locked digits"])
    xlsx_raw = _save_wb(wb)

    samples = [
        (
            "sample.csv",
            "ID,Source,Target,Comment\nk1,Hello {name}!,,Greeting\nk2,Keep me,已有译文,Note\nk3,12345,,Digits\n".encode("utf-8"),
            {"Hello {name}!": "你好 {name}！"},
            ".csv",
        ),
        (
            "sample.tsv",
            "ID\tSource\tTarget\nk1\tStart {n}\t\nk2\t999\t\n".encode("utf-8"),
            {"Start {n}": "开始 {n}"},
            ".tsv",
        ),
        (
            "sample.json",
            b'{\n  "title": "Welcome {user}",\n  "code": "{only_var}"\n}\n',
            {"Welcome {user}": "欢迎 {user}"},
            ".json",
        ),
        (
            "sample.po",
            (
                'msgid ""\n'
                'msgstr "Content-Type: text/plain; charset=UTF-8\\n"\n\n'
                'msgid "Open %s"\n'
                'msgstr ""\n\n'
                'msgid "Done"\n'
                'msgstr "已完成"\n'
            ).encode("utf-8"),
            {"Open %s": "打开 %s"},
            ".po",
        ),
        (
            "sample.rpy",
            (
                'translate zh strings:\n'
                '    old "Options [v]"\n'
                '    new ""\n'
                '    old "Saved"\n'
                '    new "已保存"\n'
            ).encode("utf-8"),
            {"Options [v]": "选项 [v]"},
            ".rpy",
        ),
        (
            "sample.yaml",
            b"en:\n  greeting: Hello $user\n  ver: \"1.0.0\"\n",
            {"Hello $user": "你好 $user"},
            ".yaml",
        ),
        (
            "sample.xlsx",
            xlsx_raw,
            {"Play {mode}": "游玩 {mode}"},
            ".xlsx",
        ),
    ]

    for idx, (fname, raw, fake_map, ext) in enumerate(samples):
        def fake_llm(provider, api_key, model, sys_prompt, user_prompt, _m=fake_map, **kwargs):
            srcs = _parse_batch_sources(user_prompt)
            return json.dumps([_m[s] for s in srcs], ensure_ascii=False)

        monkeypatch.setattr(core, "call_llm", fake_llm)

        # 1. Import via shared application command
        imported = commands.import_document(fname, raw, {"target_lang": "简体中文"})
        job_id = imported.job_id
        state = core.load_job_state(job_id)

        # 2. Extract + atomic segment + translate via core
        paras, _, report = core.extract_document_paragraphs_with_report(fname, raw)
        state["extraction_report"] = report
        tab_pipe.apply_extraction_to_state(state, report)
        segments, _ = core._apply_source_segmentation(state, paras)
        state["paras"] = segments
        state["p1_done"] = True
        core.save_job_state(job_id, state)

        core.translate_stage(
            state,
            job_id,
            [],
            "fake",
            "k",
            "m",
            "简体中文",
            "",
            False,
            use_tm=False,
            use_translation_cache=False,
            knowledge_feedback=False,
            translation_concurrency=1,
        )
        state["p2_done"] = True
        core.save_job_state(job_id, state)

        # 3. Export via CLI `export JOB --working --format original-tabular`
        out_dir = tmp_path / f"out_{idx}"
        rc, stdout, stderr = _run_cli([
            "export", job_id,
            "--working",
            "--format", "original-tabular",
            "--output", str(out_dir),
            "--data-dir", str(data_dir),
            "--json",
        ])
        assert rc == 0, f"{fname} export failed: stdout={stdout} stderr={stderr}"
        payload = json.loads(stdout)
        exported_names = [f["name"] for f in payload["files"]]
        target_files = [n for n in exported_names if n.endswith(f"_translation{ext}")]
        assert len(target_files) == 1, f"Expected *_translation{ext} in {exported_names}"
        exported_bytes = (out_dir / target_files[0]).read_bytes()

        # 4. Re-open exported file and verify ONLY target cells changed
        re_doc = document.open_document(fname, exported_bytes, state["tabular"]["mapping"])
        re_units = {u.unit_id: u for u in re_doc["units"]}
        orig_doc = document.open_document(fname, raw, state["tabular"]["mapping"])
        orig_units = {u.unit_id: u for u in orig_doc["units"]}
        assert list(re_units.keys()) == list(orig_units.keys())

        for uid, orig_u in orig_units.items():
            re_u = re_units[uid]
            if orig_u.locked:
                assert re_u.source == orig_u.source and re_u.target == orig_u.target
            elif re_doc["bilingual"]:
                assert re_u.source == orig_u.source  # source cell untouched!
                if orig_u.target.strip():
                    assert re_u.target == orig_u.target  # existing translation preserved!
                else:
                    assert re_u.target == fake_map[orig_u.source]
            else:
                assert re_u.source == fake_map[orig_u.source]


def test_edited_existing_translation_writes_back_via_overwrite_unit_ids(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    monkeypatch.setattr(core, "OUTPUT_DIR", data_dir)

    csv_raw = "ID,Source,Target\nk1,Hello,旧译一\nk2,World,旧译二\n".encode("utf-8")
    imported = commands.import_document("edit.csv", csv_raw, {"target_lang": "简体中文"})
    job_id = imported.job_id
    state = core.load_job_state(job_id)
    paras, _, report = core.extract_document_paragraphs_with_report("edit.csv", csv_raw)
    state["extraction_report"] = report
    tab_pipe.apply_extraction_to_state(state, report)
    state["paras"], _ = core._apply_source_segmentation(state, paras)
    state["p1_done"] = True
    # Translator edited r1 ("旧译一" -> "译者新改译文一"), left r2 untouched
    state["pairs"] = [
        {
            "source": "Hello",
            "target": "译者新改译文一",
            "initial_target": "旧译一",
            "human_edited": True,
            "target_provenance": "human_edit",
            "external_segment": {"external_id": "r1"},
        },
        {
            "source": "World",
            "target": "旧译二",
            "initial_target": "旧译二",
            "target_provenance": "imported_existing",
            "external_segment": {"external_id": "r2"},
        },
    ]
    state["p2_done"] = True
    core.save_job_state(job_id, state)

    out_bytes, rep, asset_name = tab_export.export_tabular_bytes(state, csv_raw)
    assert asset_name == "translation.csv"
    assert rep["written_count"] == 1
    assert rep["overwritten_existing_ids"] == ["r1"]
    re_units = {u.unit_id: u for u in document.open_document("edit.csv", out_bytes, state["tabular"]["mapping"])["units"]}
    assert re_units["r1"].target == "译者新改译文一"
    assert re_units["r2"].target == "旧译二"


def test_broken_placeholder_blocks_export_and_overlength_is_actionable(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    monkeypatch.setattr(core, "OUTPUT_DIR", data_dir)

    csv_raw = (
        "ID,Source,Target,Max Length\n"
        "k1,Hello {name}!,,30\n"
        "k2,Short label,,3\n"
    ).encode("utf-8")
    imported = commands.import_document("qa.csv", csv_raw, {"target_lang": "简体中文"})
    job_id = imported.job_id
    state = core.load_job_state(job_id)
    paras, _, report = core.extract_document_paragraphs_with_report("qa.csv", csv_raw)
    state["extraction_report"] = report
    tab_pipe.apply_extraction_to_state(state, report)
    state["paras"], _ = core._apply_source_segmentation(state, paras)
    state["p1_done"] = True
    state["pairs"] = [
        {"source": "Hello {name}!", "target": "你好没有变量！", "external_segment": {"external_id": "r1"}},
        {"source": "Short label", "target": "非常长的中文标签", "external_segment": {"external_id": "r2"}},
    ]
    state["p2_done"] = True
    core.save_job_state(job_id, state)

    # 1. Deterministic tabular QA classifies broken placeholder as blocking, over-length as actionable
    findings = tab_export.check_tabular_pairs(state, csv_raw)
    by_reason = {f["reason"]: f for f in findings}
    assert by_reason["tabular_broken_placeholders"]["severity"] == "blocking"
    assert by_reason["tabular_broken_placeholders"]["unit_id"] == "r1"
    assert by_reason["tabular_exceeds_max_length"]["severity"] == "actionable"
    assert by_reason["tabular_exceeds_max_length"]["unit_id"] == "r2"

    # Delivery gate sees blocking finding
    val = delivery_state.validate_delivery_translation_state(state)
    assert val["blocking"] is True
    assert any(f.get("reason") == "tabular_broken_placeholders" for f in val["blocking_findings"])

    # 2. Direct export raises TabularBrokenPlaceholderError listing r1 and produces NO file
    with pytest.raises(tab_export.TabularBrokenPlaceholderError) as exc_info:
        tab_export.export_tabular_bytes(state, csv_raw)
    assert [item["unit_id"] for item in exc_info.value.broken_items] == ["r1"]
    assert "r1" in str(exc_info.value)

    # 3. CLI export refuses (exit code 5 = export_not_ready) and writes NO files
    out_dir = tmp_path / "blocked_out"
    rc, stdout, _stderr = _run_cli([
        "export", job_id,
        "--working",
        "--format", "original-tabular",
        "--output", str(out_dir),
        "--data-dir", str(data_dir),
        "--json",
    ])
    assert rc == 5
    assert not out_dir.exists() or list(out_dir.iterdir()) == []

    # 4. Alias check: `xlsx` MUST still map to `terms-xlsx`
    assert cli_export_formats.parse_formats(["xlsx"]) == ["terms-xlsx"]
    assert cli_export_formats.parse_formats(["original-tabular"]) == ["original-tabular"]


def test_cli_run_tabular_mapping_undecided_stops_and_decided_prints_mapping(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    _seed_fake_connection(data_dir)
    monkeypatch.setattr(core, "OUTPUT_DIR", data_dir)

    llm_called = []

    def fail_if_llm_called(*args, **kwargs):
        llm_called.append(True)
        raise AssertionError("LLM must NOT be called when mapping is undecided or in dry-run")

    monkeypatch.setattr(core, "call_llm", fail_if_llm_called)

    # 1. Undecided columns without --mapping -> exit 3 (needs_human), returns suggested_mapping & --mapping hint, 0 LLM calls
    ambig_csv = tmp_path / "ambig.csv"
    ambig_csv.write_bytes(b"ColA,ColB\nHello world,Bonjour\n")
    rc, stdout, _stderr = _run_cli([
        "run", str(ambig_csv),
        "--target", "简体中文",
        "--data-dir", str(data_dir),
        "--json",
    ])
    assert rc == 3
    err_payload = json.loads(stdout)
    assert err_payload["error"]["code"] == "needs_human"
    assert "--mapping" in err_payload["error"]["hint"]
    assert "--mapping" in err_payload["error"]["next_command"]
    assert "suggested_mapping" in err_payload
    assert llm_called == []

    # 2. Providing --mapping file resolves cleanly and prints used mapping (dry-run JSON + human mode)
    map_file = tmp_path / "map.json"
    map_file.write_text(
        json.dumps({"format": "csv", "has_header": True, "columns": {"0": "source", "1": "target"}}),
        encoding="utf-8",
    )
    rc2, stdout2, stderr2 = _run_cli([
        "run", str(ambig_csv),
        "--target", "简体中文",
        "--mapping", str(map_file),
        "--dry-run",
        "--data-dir", str(data_dir),
        "--json",
    ])
    assert rc2 == 0, stderr2
    ok_payload = json.loads(stdout2)
    assert ok_payload["tabular_mapping"]["columns"] == {"0": "source", "1": "target"} or ok_payload["tabular_mapping"]["columns"] == {0: "source", 1: "target"}

    # 3. Deterministic columns without --mapping -> human output prints used mapping
    clear_csv = tmp_path / "clear.csv"
    clear_csv.write_bytes(b"ID,Source,Target\nk1,Hello,\n")
    rc3, stdout3, stderr3 = _run_cli([
        "run", str(clear_csv),
        "--target", "简体中文",
        "--dry-run",
        "--data-dir", str(data_dir),
    ])
    assert rc3 == 0, stderr3
    assert "表格列映射：" in stdout3
    assert llm_called == []


def test_gui_defers_all_7_tabular_formats_while_cli_keeps_them(tmp_path):
    all_tabular_suffixes = (".csv", ".tsv", ".json", ".po", ".rpy", ".yaml", ".yml", ".xlsx")
    for ext in all_tabular_suffixes:
        assert ext in job_config.SOURCE_SUFFIXES

    assert adapter.SOURCE_SUFFIXES == (
        ".pdf", ".docx", ".epub", ".txt", ".md", ".markdown",
        ".fb2", ".fb2.zip", ".kepub", ".html", ".htm")
    for deferred in all_tabular_suffixes:
        assert deferred in job_config.GUI_DEFERRED_TABULAR_SUFFIXES
        assert deferred not in adapter.SOURCE_SUFFIXES
        assert adapter.is_supported_source(f"table{deferred}") is False
        p = tmp_path / f"table{deferred}"
        p.write_bytes(b"dummy")
        with pytest.raises(adapter.AdapterError) as exc_info:
            adapter.read_source_file(p)
        assert str(exc_info.value) == job_config.GUI_DEFERRED_TABULAR_MESSAGE
