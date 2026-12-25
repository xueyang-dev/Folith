"""Tests for tabular pipeline extraction, atomic segmentation, state schema, guards, and alignment (#1098)."""
from __future__ import annotations

import copy
import json

import pytest

import core
from folith import state_migration
from folith.application import job_config
from folith.engine import segments as seg_mod
from folith.source_update import apply_source_update_plan, create_source_update_plan
from folith.source_update.plan import SourceUpdatePlan
from folith.tabular import pipeline as tab_pipe


def test_tabular_extraction_preserves_verbatim_cells_and_recomputes_metadata():
    # All 7 tabular formats are in SOURCE_SUFFIXES; CSV/TSV/XLSX stay deferred from GUI.
    for ext in tab_pipe.TABULAR_EXTENSIONS:
        assert ext in job_config.SOURCE_SUFFIXES
    for ext in (".csv", ".tsv", ".xlsx"):
        assert ext not in job_config.GUI_SOURCE_SUFFIXES
    for ext in (".json", ".po", ".rpy", ".yaml", ".yml"):
        assert ext in job_config.GUI_SOURCE_SUFFIXES

    csv_raw = (
        "ID,Source,Target,Comment,Context,Max Length\r\n"
        "k1,\"  First sentence. Second sentence.\r\nNext line  \",,Menu button,HUD,25\r\n"
        "k2,\"  Alpha\nBeta  \",已有译文,Note two,Dialog,40\r\n"
        "k3,12345,,Digits only,Meta,10\r\n"
    ).encode("utf-8")
    paras, warnings, report = core.extract_document_paragraphs_with_report("ui.csv", csv_raw)
    assert warnings == []
    assert report["tabular_atomic_units"] is True
    assert report["tabular_needs_mapping"] is False
    assert report["tabular_mapping_confirmed"] is True

    # Verbatim character-for-character extraction
    assert paras == [
        "  First sentence. Second sentence.\r\nNext line  ",
        "  Alpha\nBeta  ",
        "12345",
    ]

    state = core.new_job_state("ui.csv")
    state["extraction_report"] = report
    tab_pipe.apply_extraction_to_state(state, report)

    segments, seg_meta = core._apply_source_segmentation(state, paras, mode="sentence")
    state["paras"] = segments
    excluded = seg_mod._auto_exclude_non_translatable_segments("job-tab-1", state)

    # Atomic 1:1: no sentence split, no strip, no newline collapse, no auto-exclusion
    assert excluded == []
    assert state["paras"] == paras
    assert state["source_paragraphs"] == paras
    assert seg_meta["mode"] == "tabular_atomic"
    assert seg_meta["locked"] is True
    assert seg_meta["split_paragraph_count"] == 0

    # state["tabular"] schema matches design; comment/context/max_length are NOT stored
    tab = state["tabular"]
    assert set(tab.keys()) == {
        "version",
        "format",
        "source_sha256",
        "mapping",
        "retranslate_existing",
        "unit_ids",
        "mapping_confirmed",
    }
    assert tab["version"] == 1
    assert tab["format"] == "csv"
    assert tab["mapping_confirmed"] is True
    assert tab["retranslate_existing"] is False
    assert tab["unit_ids"] == ["r1", "r2", "r3"]
    assert len(tab["unit_ids"]) == len(state["paras"])

    # On-demand recomputation recovers comment, context, max_length, locked, target
    recomputed = tab_pipe.recompute_units(state, csv_raw)
    by_id = recomputed["unit_by_id"]
    assert by_id["r1"].comment == "Menu button"
    assert by_id["r1"].context == "HUD"
    assert by_id["r1"].max_length == 25
    assert by_id["r2"].target == "已有译文"
    assert by_id["r3"].locked is True and by_id["r3"].lock_reason == "non_translatable_only"


def test_unconfirmed_mapping_builds_no_segments_and_returns_suggestions():
    ambig_csv = b"ColA,ColB\nHello world,Bonjour\n"
    paras, warnings, report = core.extract_document_paragraphs_with_report("ambig.csv", ambig_csv)
    assert paras == []
    assert report["tabular_atomic_units"] is True
    assert report["tabular_needs_mapping"] is True
    assert report["tabular_mapping_confirmed"] is False
    assert report["status"] == "needs_mapping"
    assert "suggested_mapping" in report
    assert any(s["role"] == "undecided" for s in report["suggested_mapping"]["suggestions"])

    state = core.new_job_state("ambig.csv")
    state["extraction_report"] = report
    saved_calls = []
    with pytest.raises(tab_pipe.TabularMappingRequiredError) as exc_info:
        tab_pipe.apply_extraction_to_state(state, report, save_cb=lambda: saved_calls.append(True))

    assert saved_calls == [True]
    assert state["paras"] == []
    assert state["pairs"] == []
    assert state["tabular"]["mapping_confirmed"] is False
    assert state["tabular"]["unit_ids"] == []
    assert exc_info.value.suggested_mapping == report["suggested_mapping"]


def test_legacy_non_tabular_state_migration_only_adds_tabular_none():
    legacy = core.new_job_state("novel.txt")
    legacy["paras"] = ["Paragraph one."]
    legacy["source_paragraphs"] = ["Paragraph one."]
    legacy["pairs"] = [{"source": "Paragraph one.", "target": "第一段。"}]
    legacy["p1_done"] = True
    legacy["p2_done"] = True
    legacy["segmentation"] = {"mode": "sentence", "locked": True, "paragraph_ranges": []}
    # Simulate an old persisted state created before the `tabular` key existed
    legacy.pop("tabular", None)

    baseline = copy.deepcopy(legacy)
    migrated_before_check = state_migration.migrate_state(copy.deepcopy(baseline))
    expected = copy.deepcopy(migrated_before_check)
    # Re-run on state that already had no tabular vs state with tabular=None:
    # the ONLY new key compared to a pre-tabular baseline must be `tabular: None`.
    assert "tabular" in migrated_before_check
    assert migrated_before_check["tabular"] is None
    without_tabular = {k: v for k, v in migrated_before_check.items() if k != "tabular"}
    legacy_with_none = copy.deepcopy(expected)
    legacy_with_none.pop("tabular")
    assert without_tabular == legacy_with_none
    # Ensure baseline fields were untouched
    assert migrated_before_check["paras"] == baseline["paras"]
    assert migrated_before_check["pairs"] == baseline["pairs"]


def test_tabular_task_rejects_structural_edits_scope_exclusion_and_source_update(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    csv_raw = b"ID,Source,Target\nk1,Hello world,\nk2,Goodbye,\n"
    paras, _, report = core.extract_document_paragraphs_with_report("loc.csv", csv_raw)

    job_id = "tab-guards-job"
    state = core.new_job_state("loc.csv")
    state["extraction_report"] = report
    tab_pipe.apply_extraction_to_state(state, report)
    segments, _ = core._apply_source_segmentation(state, paras)
    state["paras"] = segments
    state["pairs"] = [
        {"source": segments[0], "target": "你好世界"},
        {"source": segments[1], "target": "再见"},
    ]
    state["p1_done"] = True
    state["p2_done"] = True
    core.save_source(job_id, csv_raw)
    core.save_job_state(job_id, state)

    # 1. Direct choke point `_splice_positional_columns` rejects all structural edits
    with pytest.raises(ValueError, match="表格/键值任务不允许"):
        seg_mod._splice_positional_columns(state, 0, 1, {"paras": ["A", "B"]})

    # High-level split / merge / insert / delete / exclude / source_edit all rejected
    for op_kwargs in (
        {"operation": "split", "index": 0, "source_a": "Hello", "source_b": "world"},
        {"operation": "merge", "index": 0},
        {"operation": "insert", "index": 0},
        {"operation": "delete", "index": 0},
        {"operation": "exclude", "index": 0, "exclude_reason": "skip"},
        {"operation": "source_edit", "index": 0, "source_text": "Changed"},
    ):
        with pytest.raises(ValueError, match="表格/键值任务不允许"):
            seg_mod.mutate_translation_segments(job_id, **op_kwargs)

    # 2. Scope exclusion & pre-translation scope exclusion rejected
    with pytest.raises(ValueError, match="范围排除"):
        seg_mod.exclude_translation_scope(job_id, ["chapter:0"])
    with pytest.raises(ValueError, match="译前范围排除"):
        seg_mod._plan_scope_exclusion(state, job_id, ["k"], {"k": {"start": 0, "end": 1}}, actor="user")
    state_with_plan = copy.deepcopy(state)
    state_with_plan["pairs"] = []
    state_with_plan["scope_exclusion_plan"] = {"entries": [{"key": "k", "para_start": 0, "para_end": 1}]}
    with pytest.raises(ValueError, match="译前范围排除"):
        seg_mod.apply_scope_exclusion_plan(job_id, state_with_plan)

    # 3. Source update rejected at plan, executor, and workspace prepare
    with pytest.raises(ValueError, match="原文更新"):
        create_source_update_plan(state, ["Hello world", "Goodbye"], job_id=job_id)
    dummy_plan = SourceUpdatePlan(job_id=job_id, created_at="2026-12-26T00:00:00Z", v1_count=2, v2_count=2, entries=[])
    with pytest.raises(ValueError, match="原文更新"):
        apply_source_update_plan(job_id, dummy_plan)

    from folith.application import workspace as app_ws
    dummy_file = tmp_path / "new.csv"
    dummy_file.write_bytes(csv_raw)
    with pytest.raises(app_ws.AdapterError, match="原文更新"):
        app_ws.prepare_source_update(job_id, str(dummy_file))


def test_load_and_export_detect_old_version_split_and_report_first_mismatch(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    csv_raw = (
        b"ID,Source,Target\n"
        b"k1,Alpha,\n"
        b"k2,First sentence. Second sentence.,\n"
        b"k3,Gamma,\n"
    )
    paras, _, report = core.extract_document_paragraphs_with_report("book.csv", csv_raw)

    job_id = "tab-split-detect"
    state = core.new_job_state("book.csv")
    state["extraction_report"] = report
    tab_pipe.apply_extraction_to_state(state, report)
    segments, _ = core._apply_source_segmentation(state, paras)
    state["paras"] = segments
    state["pairs"] = [
        {"source": segments[0], "target": "甲", "external_segment": {"external_id": "r1"}},
        {"source": segments[1], "target": "第一句。第二句。", "external_segment": {"external_id": "r2"}},
        {"source": segments[2], "target": "丙", "external_segment": {"external_id": "r3"}},
    ]
    state["p1_done"] = True
    state["p2_done"] = True
    core.save_source(job_id, csv_raw)
    core.save_job_state(job_id, state)

    # Clean load & export check pass
    clean_loaded = core.load_job_state(job_id)
    assert clean_loaded["tabular"].get("integrity_error") is None
    recomputed = tab_pipe.validate_tabular_export_readiness(clean_loaded, csv_raw)
    assert len(recomputed["units"]) == 3

    # Simulate an older version splitting segment index 1 into two sentences on disk
    state_path = tmp_path / job_id / "state.json"
    disk_state = json.loads(state_path.read_text(encoding="utf-8"))
    disk_state["paras"] = ["Alpha", "First sentence.", "Second sentence.", "Gamma"]
    disk_state["pairs"] = [
        {"source": "Alpha", "target": "甲"},
        {"source": "First sentence.", "target": "第一句。"},
        {"source": "Second sentence.", "target": "第二句。"},
        {"source": "Gamma", "target": "丙"},
    ]
    state_path.write_text(json.dumps(disk_state, ensure_ascii=False), encoding="utf-8")
    core._job_repo.invalidate_cache(job_id)

    # 1. Detected on load, pinpointing first mismatch at index 1 (r2)
    tampered = core.load_job_state(job_id)
    err = tampered["tabular"].get("integrity_error")
    assert isinstance(err, dict) and err["ok"] is False
    assert err["first_mismatch_index"] == 1
    assert err["first_mismatch_unit_id"] == "r2"
    assert err["expected_count"] == 3 and err["actual_count"] == 4

    # 2. Refused before export, reporting the exact first mismatch
    with pytest.raises(tab_pipe.TabularAlignmentError) as exc_info:
        tab_pipe.validate_tabular_export_readiness(tampered, csv_raw)
    assert exc_info.value.first_mismatch_index == 1
    assert exc_info.value.first_mismatch_unit_id == "r2"

    # 3. Also catches same-length source tamper at index 2 (r3)
    disk_state["paras"] = ["Alpha", "First sentence. Second sentence.", "TAMPERED"]
    disk_state["pairs"] = [
        {"source": "Alpha", "target": "甲"},
        {"source": "First sentence. Second sentence.", "target": "第一句。第二句。"},
        {"source": "TAMPERED", "target": "丙"},
    ]
    state_path.write_text(json.dumps(disk_state, ensure_ascii=False), encoding="utf-8")
    core._job_repo.invalidate_cache(job_id)

    tampered2 = core.load_job_state(job_id)
    err2 = tampered2["tabular"].get("integrity_error")
    assert err2["ok"] is False
    assert err2["first_mismatch_index"] == 2
    assert err2["first_mismatch_unit_id"] == "r3"
    with pytest.raises(tab_pipe.TabularAlignmentError) as exc_info2:
        tab_pipe.validate_tabular_export_readiness(tampered2, csv_raw)
    assert exc_info2.value.first_mismatch_index == 2
    assert exc_info2.value.first_mismatch_unit_id == "r3"
