"""Regression tests for tabular pipeline review fixes: XLIFF readonly, JSON mapping reload, stop signals, compact state (#1098)."""
from __future__ import annotations

import io
import json
import re

import openpyxl
import pytest

import core
from folith import delivery, translation_evidence, translation_target, usage_caps, workflow_errors
from folith.engine import delivery_state
from folith.tabular import batching as tab_batch
from folith.tabular import pipeline as tab_pipe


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


def test_xliff_readonly_empty_still_blocks_and_review_readiness_unchanged():
    # SDLXLIFF / MQXLIFF readonly empty segment (NOT tabular_locked) MUST still be reported as blocking!
    xliff_pairs = [
        {
            "source": "Hello SDLXLIFF",
            "target": "",
            "readonly": True,
            "readonly_reason": "external_locked",
            "target_provenance": "imported",
        }
    ]
    t_rep = translation_target.validate_translation_pairs(xliff_pairs)
    assert t_rep["blocking"] is True
    assert any(i["code"] == "empty_target" for i in t_rep["issues"])
    assert t_rep.get("locked_empty_count", 0) == 0

    xliff_state = core.new_job_state("sample.sdlxliff")
    xliff_state["paras"] = ["Hello SDLXLIFF"]
    xliff_state["pairs"] = list(xliff_pairs)
    xliff_state["p1_done"] = True
    xliff_state["p2_done"] = True
    assert len(delivery.unresolved_blocking(xliff_state)) == 1
    d_rep = delivery_state.validate_delivery_translation_state(xliff_state)
    assert d_rep["blocking"] is True

    # XLIFF readonly row with non-empty target MUST remain in expected_segment_ids (matching pre-tabular behavior)
    xliff_review_state = core.new_job_state("sample.sdlxliff")
    xliff_review_state["paras"] = ["Hello SDLXLIFF"]
    xliff_review_state["pairs"] = [
        {
            "source": "Hello SDLXLIFF",
            "target": "你好",
            "readonly": True,
            "readonly_reason": "external_locked",
        }
    ]
    xliff_review_state["p1_done"] = True
    xliff_review_state["p2_done"] = True
    xliff_review_state["translation_core_review_required"] = True
    readiness = translation_evidence.translation_review_readiness(xliff_review_state)
    assert readiness["expected_segment_ids"] == [0]

    # Contrast: tabular_locked empty row IS exempted and counted in locked_empty_count
    tab_pairs = [
        {
            "source": "12345",
            "target": "",
            "readonly": True,
            "readonly_reason": "non_translatable_only",
            "target_provenance": "tabular_locked",
        }
    ]
    tab_rep = translation_target.validate_translation_pairs(tab_pairs)
    assert tab_rep["blocking"] is False
    assert tab_rep["locked_empty_count"] == 1


def test_persisted_json_mapping_reload_works_for_csv_and_multisheet_xlsx(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)

    def fake_llm(provider, api_key, model, sys_prompt, user_prompt, **kwargs):
        srcs = _parse_batch_sources(user_prompt)
        return json.dumps([f"译:{s}" for s in srcs], ensure_ascii=False)

    monkeypatch.setattr(core, "call_llm", fake_llm)

    # 1. CSV: unconfirmed -> user confirms mapping -> save_job_state (JSON stringifies int col keys!) -> reload -> extract & translate
    csv_raw = b"ColA,ColB\nHello world,\nGoodbye,\n"
    job_csv = "tab-reload-csv"
    paras0, _, rep0 = core.extract_document_paragraphs_with_report("ambig.csv", csv_raw)
    assert paras0 == [] and rep0["tabular_needs_mapping"] is True

    st_csv = core.new_job_state("ambig.csv")
    st_csv["target_lang"] = "简体中文"
    st_csv["extraction_report"] = rep0
    core.save_source(job_csv, csv_raw)
    with pytest.raises(tab_pipe.TabularMappingRequiredError):
        tab_pipe.apply_extraction_to_state(st_csv, rep0, save_cb=lambda: core.save_job_state(job_csv, st_csv))

    # User confirms mapping and saves to disk (JSON converts {0: "source", 1: "target"} -> {"0": "source", "1": "target"})
    st_csv["tabular"]["mapping"] = {"format": "csv", "has_header": True, "columns": {0: "source", 1: "target"}}
    st_csv["tabular"]["mapping_confirmed"] = True
    core.save_job_state(job_csv, st_csv)
    core._job_repo.invalidate_cache(job_csv)

    reloaded_csv = core.load_job_state(job_csv)
    assert "0" in reloaded_csv["tabular"]["mapping"]["columns"]  # stringified by JSON!
    paras1, _, rep1 = core.extract_document_paragraphs_with_report(
        "ambig.csv", csv_raw, tabular_mapping=reloaded_csv["tabular"]["mapping"]
    )
    assert paras1 == ["Hello world", "Goodbye"]
    reloaded_csv["extraction_report"] = rep1
    tab_pipe.apply_extraction_to_state(reloaded_csv, rep1)
    reloaded_csv["paras"], _ = core._apply_source_segmentation(reloaded_csv, paras1)
    reloaded_csv["p1_done"] = True
    core.save_job_state(job_csv, reloaded_csv)
    core.translate_stage(
        reloaded_csv, job_csv, [], "fake", "k", "m", "简体中文", "", False,
        use_tm=False, use_translation_cache=False, knowledge_feedback=False, translation_concurrency=1,
    )
    assert [p["target"] for p in reloaded_csv["pairs"]] == ["译:Hello world", "译:Goodbye"]

    # 2. Multi-sheet XLSX with skip + persisted JSON mapping reload
    wb = openpyxl.Workbook()
    ws1 = wb.active
    ws1.title = "S1"
    ws1.append(["ColX", "ColY"])
    ws1.append(["Play game", ""])
    ws2 = wb.create_sheet("S2")
    ws2.append(["NoteA", "NoteB"])
    ws2.append(["Internal", "Skip me"])
    xlsx_raw = _save_wb(wb)

    job_xlsx = "tab-reload-xlsx"
    st_x = core.new_job_state("multi.xlsx")
    st_x["target_lang"] = "简体中文"
    st_x["tabular"] = {
        "version": 1,
        "format": "xlsx",
        "source_sha256": "",
        "mapping": {
            "format": "xlsx",
            "sheets": {
                "S1": {"has_header": True, "columns": {0: "source", 1: "target"}},
                "S2": {"skip": True},
            },
        },
        "retranslate_existing": False,
        "unit_ids": [],
        "mapping_confirmed": True,
    }
    core.save_source(job_xlsx, xlsx_raw)
    core.save_job_state(job_xlsx, st_x)
    core._job_repo.invalidate_cache(job_xlsx)

    reloaded_x = core.load_job_state(job_xlsx)
    assert "0" in reloaded_x["tabular"]["mapping"]["sheets"]["S1"]["columns"]
    paras_x, _, rep_x = core.extract_document_paragraphs_with_report(
        "multi.xlsx", xlsx_raw, tabular_mapping=reloaded_x["tabular"]["mapping"]
    )
    assert paras_x == ["Play game"]
    reloaded_x["extraction_report"] = rep_x
    tab_pipe.apply_extraction_to_state(reloaded_x, rep_x)
    reloaded_x["paras"], _ = core._apply_source_segmentation(reloaded_x, paras_x)
    reloaded_x["p1_done"] = True
    core.save_job_state(job_xlsx, reloaded_x)
    core.translate_stage(
        reloaded_x, job_xlsx, [], "fake", "k", "m", "简体中文", "", False,
        use_tm=False, use_translation_cache=False, knowledge_feedback=False, translation_concurrency=1,
    )
    assert [p["target"] for p in reloaded_x["pairs"]] == ["译:Play game"]


def test_misalignment_retry_propagates_stop_signals_and_preserves_first_on_transient_error():
    from folith.tabular.document import DocumentUnit

    rt = tab_batch.TabularBatchRuntime(
        fmt="csv",
        units=[
            DocumentUnit(unit_id="r1", source="Hello {user}"),
            DocumentUnit(unit_id="r2", source="Score {points}"),
        ],
    )
    to_translate = [(0, "Hello {user}"), (1, "Score {points}")]
    swapped = ["得分 {points}", "你好 {user}"]

    # 1. Usage cap stop during retry MUST propagate (never swallowed!)
    def raise_cap():
        raise usage_caps.cap_error()

    with pytest.raises(usage_caps.UsageCapReachedError):
        rt.check_misalignment(0, to_translate, swapped, 0, raise_cap)

    # 2. User cancellation / WorkflowStopped during retry MUST propagate (never swallowed!)
    def raise_cancel():
        raise RuntimeError("任务已请求取消")

    with pytest.raises(RuntimeError, match="任务已请求取消"):
        rt.check_misalignment(0, to_translate, swapped, 0, raise_cancel)

    def raise_stopped():
        raise workflow_errors.WorkflowStopped("balance low", reason="insufficient_balance")

    with pytest.raises(workflow_errors.WorkflowStopped):
        rt.check_misalignment(0, to_translate, swapped, 0, raise_stopped)

    # 3. Ordinary transient failure keeps first attempt targets AND leaves blocking findings
    def raise_transient():
        raise RuntimeError("temporary timeout")

    kept = rt.check_misalignment(0, to_translate, swapped, 0, raise_transient)
    assert kept == swapped
    findings = rt.misalignment_findings(0)
    assert len(findings) == 2
    assert all(f["severity"] == "blocking" for f in findings)


def test_compact_tabular_state_omits_per_row_gate_and_deduplicates_extraction_report():
    csv_raw = b"ID,Source,Target\nk1,Alpha,\nk2,Beta,\n"
    paras, _, report = core.extract_document_paragraphs_with_report("compact.csv", csv_raw)
    state = core.new_job_state("compact.csv")
    state["extraction_report"] = report
    tab_pipe.apply_extraction_to_state(state, report)

    # 1. extraction_report must NOT keep duplicate tabular_unit_ids or tabular_mapping once written to state["tabular"]
    assert "tabular_unit_ids" not in state["extraction_report"]
    assert "tabular_mapping" not in state["extraction_report"]
    assert state["tabular"]["unit_ids"] == ["r1", "r2"]
    assert isinstance(state["tabular"]["mapping"], dict)

    # 2. segmentation.paragraph_ranges must NOT store redundant per-row "gate" dicts; top-level summary gate stays
    segments, seg_meta = core._apply_source_segmentation(state, paras)
    assert segments == ["Alpha", "Beta"]
    assert seg_meta["gate"]["status"] == "passed"
    assert len(seg_meta["paragraph_ranges"]) == 2
    for row in seg_meta["paragraph_ranges"]:
        assert "gate" not in row
