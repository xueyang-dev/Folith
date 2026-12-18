"""#1050: progress labels must not claim academic writing for never-started reports."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import core  # noqa: E402
from folith import academic_writer  # noqa: E402
from folith.engine import delivery_state  # noqa: E402


def _state(**overrides):
    state = core.new_job_state("novel.docx")
    state.update({
        "p1_done": True,
        "p2_done": True,
        "p3_done": False,
        "report_enabled": False,
        "paras": ["source"],
        "pairs": [{"source": "source", "target": "译文"}],
    })
    state.update(overrides)
    return state


def _stale_never_started():
    return {
        "status": "stale",
        "current_stage": "not_started",
        "versions": {},
        "artifacts": {},
        "artifact_status": {},
        "quality_status": None,
        "stale_reasons": [{
            "code": "legacy_stale", "source_type": "system",
            "source_id": "翻译流水线写入 CURRENT_TRANSLATION；记录该批次影响范围",
        }],
    }


@pytest.mark.parametrize("report_enabled, expected", [
    (False, "已完成"),
    (True, "报告生成中"),
])
def test_stale_not_started_academic_state_does_not_report_academic_writing(
        report_enabled, expected):
    state = _state(report_enabled=report_enabled,
                   academic_state=_stale_never_started())
    label = delivery_state.progress_label(state)
    assert label == expected
    assert "学术写作" not in label


def test_report_disabled_hides_academic_labels_even_for_started_state():
    state = _state(
        report_enabled=False,
        p3_done=False,
        academic_state={
            "status": "in_progress", "current_stage": "sections",
            "artifacts": {"evidence": {"status": "valid"}},
            "versions": {"evidence": "1"},
        })
    label = delivery_state.progress_label(state)
    assert label == "已完成"
    assert "学术写作" not in label


@pytest.mark.parametrize("academic, expected", [
    ({"status": "in_progress", "current_stage": "sections"},
     "翻译完成 · 学术写作中"),
    ({"status": "stale", "current_stage": "outline"},
     "翻译完成 · 学术写作中"),
    ({"status": "stale", "current_stage": "not_started",
      "artifacts": {"report": {"status": "stale"}}, "versions": {}},
     "翻译完成 · 学术写作中"),
    ({"status": "stale", "current_stage": "not_started",
      "artifacts": {}, "versions": {"report": "1"}},
     "翻译完成 · 学术写作中"),
    ({"status": "failed", "current_stage": "sections"},
     "翻译完成 · 学术写作失败"),
    ({"status": "completed", "current_stage": "completed",
      "quality_status": "review_required"},
     "翻译完成 · 报告待学术复核"),
    ({"status": "completed", "current_stage": "validation_failed",
      "quality_status": "fail"},
     "翻译完成 · 报告验证失败"),
])
def test_started_academic_pipeline_labels_are_unchanged(academic, expected):
    state = _state(report_enabled=True, academic_state=academic)
    assert delivery_state.progress_label(state) == expected


def test_translation_mutation_does_not_stain_never_started_academic_state(
        tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    state = _state(report_enabled=False)
    state["academic_state"] = academic_writer.default_academic_state()
    delivery_state._mark_translation_truth_changed(
        "job-1050", state, [0],
        "翻译流水线写入 CURRENT_TRANSLATION；记录该批次影响范围",
        actor="pipeline", action="translation_batch",
        stale_translation_reviews=False)
    academic = state["academic_state"]
    assert academic["status"] == "not_started"
    assert academic["current_stage"] == "not_started"
    assert academic["stale_reasons"] == []
    assert delivery_state.progress_label(state) == "已完成"


def test_invalidate_names_without_artifacts_does_not_mark_stale():
    state = _state(report_enabled=False)
    state["academic_state"] = academic_writer.default_academic_state()
    academic_writer._invalidate_names(
        state,
        ["evidence", "research_model", "argument_plan", "outline",
         "sections", "validation", "review", "report"],
        "translation changed")
    academic = state["academic_state"]
    assert academic["status"] == "not_started"
    assert academic["stale_reasons"] == []
    assert state["p3_done"] is False
