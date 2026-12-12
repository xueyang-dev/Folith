"""#897 slice 1: one task-status mapping for the card and the workbench header."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["FOLITH_QT_NONINTERACTIVE"] = "1"

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402

import core  # noqa: E402
from folith.qt import adapter, i18n, status_voice, views  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _row(**overrides) -> adapter.JobRow:
    base = dict(
        job_id="status0001", filename="reference.docx", project_id=None,
        target_lang="简体中文", status_label="待审校", progress_label="",
        runtime_status="idle", segment_count=2,
        updated_at="2026-11-01T10:00:00", active=False, attention_count=2)
    base.update(overrides)
    return adapter.JobRow(**base)


# ---------------------------------------------------------------------------
# The mapping
# ---------------------------------------------------------------------------
def test_review_pending_explains_the_blocking_count():
    copy = status_voice.task_status_copy("待审校", blocking=2)
    assert copy.key == "review"
    assert copy.tone == status_voice.ATTENTION
    assert copy.qss_state == "warn"
    assert "2" in copy.detail and "冻结" in copy.detail
    assert copy.deliverable is False


def test_review_pending_without_blockers_still_says_review_is_incomplete():
    copy = status_voice.task_status_copy("待审校", blocking=0)
    assert copy.key == "review"
    assert "审校" in copy.detail and "冻结" in copy.detail


def test_ready_frozen_and_diverged_are_distinct():
    ready = status_voice.task_status_copy("可以冻结交付")
    frozen = status_voice.task_status_copy("已冻结交付 v3")
    diverged = status_voice.task_status_copy("工作版本已偏离冻结交付 v3")
    assert ready.key == "ready" and ready.tone == status_voice.DONE
    assert frozen.key == "frozen" and frozen.tone == status_voice.DONE
    assert "v3" in frozen.label
    assert diverged.key == "diverged" and diverged.tone == status_voice.ATTENTION
    assert "偏离" in diverged.label or "diverged" in diverged.key
    assert ready.deliverable and frozen.deliverable and not diverged.deliverable


def test_unknown_status_keeps_its_text_and_a_neutral_tone():
    copy = status_voice.task_status_copy("新的核心状态")
    assert copy.key == "unknown"
    assert copy.label == "新的核心状态"
    assert copy.tone == status_voice.IDLE
    assert copy.detail == ""


def test_finished_run_line_uses_the_task_status_not_just_done():
    copy = status_voice.task_status_copy("待审校", blocking=1)
    tone, line = status_voice.finished_run_line(copy, "done", "已完成 · 2 分钟")
    assert tone == "stalled"
    assert line.startswith("待审校")
    assert "1" in line and "冻结" in line


def test_all_seven_languages_have_the_new_copy():
    previous = i18n.language()
    try:
        i18n.set_language("zh-CN")
        zh_detail = status_voice.task_status_copy("待审校", blocking=1).detail
        assert zh_detail
        for code, _label in i18n.available_languages():
            i18n.set_language(code)
            copy = status_voice.task_status_copy("待审校", blocking=1)
            assert copy.detail, code
            if code != "zh-CN":
                assert copy.detail != zh_detail, code
                assert "问题待处理" not in copy.detail, code
    finally:
        i18n.set_language(previous)


# ---------------------------------------------------------------------------
# Both surfaces read the same mapping
# ---------------------------------------------------------------------------
def test_task_card_uses_the_shared_mapping(app):
    card = views._TaskCard(_row(), tone="warn")
    try:
        assert card.status_label.text() == "待审校"
        assert card.status_label.property("state") == "warn"
        assert card._voice.status_key == "review"
        assert "2" in card._voice.detail
    finally:
        card.deleteLater()
        app.processEvents()


def test_workbench_header_uses_the_task_status_after_a_finished_run(
        app, tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    job_id = "unifiedstatus0001"
    state = core.new_job_state("status.docx")
    state.update({
        "p1_done": True, "p2_done": True, "target_lang": "简体中文",
        "paras": ["First source.", "Second source."],
        "pairs": [
            {"source": "First source.", "target": "第一段译文。", "reviewed": False},
            {"source": "Second source.", "target": "第二段译文。", "reviewed": False},
        ],
        "findings": [
            {"finding_id": "blocking-1", "segment_index": 0,
             "severity": "blocking", "resolved": False, "status": "open",
             "type": "check", "reason": "术语不一致"},
        ],
    })
    core.save_job_state(job_id, state)
    state = core.load_job_state(job_id)
    rows = adapter.segment_rows(job_id, state)
    view = views.WorkbenchView()
    view.apply(job_id, state, rows, {}, [])
    try:
        view._last_runtime = {
            "status": "completed",
            "runtime": {"started_at": "2026-11-01T10:00:00+00:00",
                        "finished_at": "2026-11-01T10:02:00+00:00"},
        }
        view._render_runtime()
        line = view.status_label.text()
        assert line.startswith("待审校"), line
        assert "1" in line and "冻结" in line
        assert "已完成" not in line
    finally:
        view.close()
        view.deleteLater()
        app.processEvents()
