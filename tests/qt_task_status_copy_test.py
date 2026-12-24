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
from folith.application import read_models  # noqa: E402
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
    assert "2" in copy.detail and "才能交付" in copy.detail
    assert copy.deliverable is False


def test_review_pending_without_blockers_still_says_review_is_incomplete():
    copy = status_voice.task_status_copy("待审校", blocking=0)
    assert copy.key == "review"
    assert "审校" in copy.detail and "才能交付" in copy.detail


def test_ready_frozen_and_diverged_are_distinct():
    ready = status_voice.task_status_copy("可以冻结交付")
    frozen = status_voice.task_status_copy("已冻结交付 v3")
    diverged = status_voice.task_status_copy("工作版本已偏离冻结交付 v3")
    assert ready.key == "ready" and ready.tone == status_voice.DONE
    assert frozen.key == "frozen" and frozen.tone == status_voice.DONE
    assert "v3" in frozen.label
    assert diverged.key == "diverged" and diverged.tone == status_voice.ATTENTION
    assert "v3" in diverged.label and "又有修改" in diverged.label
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
    assert "1" in line and "才能交付" in line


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
    card = views._TaskCard(_row())
    try:
        assert card.status_label.text() == "待审校"
        assert card.status.tone == "warn"
        # 同一个状态键决定显示文字；需要处理的数量写在悬停提示里。
        assert status_voice.task_status_copy(_row().status_label).key == "review"
        assert card.status.detail == i18n.tr("译文已完成，等你审校")
        assert "2" in card.toolTip()
    finally:
        card.deleteLater()
        app.processEvents()


def test_workbench_topbar_shows_live_label_with_source_note(
        app, tmp_path, monkeypatch):
    """The workbench is live; the card remains summary-only."""
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    job_id = "unifiedstatus-live-0001"
    state = core.new_job_state("status.docx")
    state.update({
        "p1_done": True, "p2_done": True, "target_lang": "简体中文",
        "paras": ["First source."],
        "pairs": [{"source": "First source.", "target": "第一段译文。"}],
    })
    core.save_job_state(job_id, state)
    state = core.load_job_state(job_id)
    row = _row(job_id=job_id, status_label="待审校", attention_count=2)
    view = views.WorkbenchView()
    view.apply(job_id, state, adapter.segment_rows(job_id, state), {}, [])
    try:
        view._delivery_preview = {"status_label": "暂不满足交付条件"}
        view._last_runtime = {
            "status": "completed",
            "runtime": {"started_at": "2026-11-01T10:00:00+00:00",
                        "finished_at": "2026-11-01T10:02:00+00:00"},
        }
        view._render_runtime()
        line = view.status_label.text()
        assert "暂不满足交付条件" in line and "实时校验" in line, line
        assert status_voice.voice_for_row(row).label == "待审校"
    finally:
        view.close()
        view.deleteLater()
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
        # The shared count is the same category count the task card badge shows;
        # one failed translation batch gives the "1" this test asserts.
        "translation_failures": [
            {"offset": 0, "segment_count": 1, "recovered": False},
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
        assert "1" in line and "才能交付" in line
        assert "已完成" not in line
    finally:
        view.close()
        view.deleteLater()
        app.processEvents()


def test_card_uses_only_the_summary_and_never_preview():
    """The card is summary-only; a live workbench preview must not change it."""
    job_id = "summary-only-0001"
    row = _row(job_id=job_id, status_label="可以冻结交付", attention_count=2)
    card = status_voice.voice_for_row(row)
    assert card.label == "可以交付"          # 核心的状态值「可以冻结交付」只换显示

    state = core.new_job_state("status.docx")
    work = status_voice.workbench_status_copy(
        state, {"status_label": "暂不满足交付条件"}, job_id, blocking=1)
    assert work.label == "暂不满足交付条件"
    assert work.source_note == "实时校验"
    assert status_voice.voice_for_row(row).label == "可以交付"


def test_card_label_does_not_jump_between_refreshes_or_after_preview():
    row = _row(status_label="待审校", attention_count=1)
    first = status_voice.voice_for_row(row)
    status_voice.workbench_status_copy(
        core.new_job_state("status.docx"),
        {"status_label": "暂不满足交付条件"}, "summary-only-0002", blocking=1)
    second = status_voice.voice_for_row(row)
    assert first.label == second.label == "待审校"
    assert first.detail == second.detail


def test_workbench_source_note_only_when_live_differs_from_summary(monkeypatch):
    monkeypatch.setattr(core, "task_status_label", lambda _state: "待审校")
    state = core.new_job_state("status.docx")
    same = status_voice.workbench_status_copy(
        state, {"status_label": "待审校"}, "note-same", blocking=0)
    assert same.source_note == ""
    different = status_voice.workbench_status_copy(
        state, {"status_label": "暂不满足交付条件"}, "note-diff", blocking=1)
    assert different.source_note == "实时校验"
    tone, line = status_voice.finished_run_line(different, "done", "已完成")
    assert tone == "stalled"
    assert line.endswith("实时校验"), line


def test_workbench_count_is_live_blockers_not_card_attention_count():
    state = core.new_job_state("status.docx")
    row = _row(status_label="待审校", attention_count=3)
    card = status_voice.voice_for_row(row)
    work = status_voice.workbench_status_copy(
        state, {"status_label": "待审校"}, "counts-0001", blocking=1)
    assert "3" in card.detail
    assert "1" in work.detail and "阻断问题" in work.detail
    assert card.detail != work.detail
    assert work.source_note == "实时校验"


@pytest.mark.parametrize("version,current,diverged,core_label,shown", [
    (3, True, False, "已冻结交付 v3", "已交付 v3"),
    (3, False, True, "工作版本已偏离冻结交付 v3", "交付 v3 之后又有修改"),
])
def test_snapshot_label_is_summary_on_card_and_live_on_workbench(
        app, version, current, diverged, core_label, shown):
    job_id = f"snapshot-status-{version}-{current}-{diverged}"
    state = core.new_job_state("status.docx")
    state.update({
        "p1_done": True, "p2_done": True, "target_lang": "简体中文",
        "paras": ["First source."],
        "pairs": [{"source": "First source.", "target": "第一段译文。"}],
    })
    preview = {
        "status_label": "暂不满足交付条件",
        "snapshot": {
            "latest": {"snapshot_version": version},
            "current": current, "diverged": diverged,
        },
    }
    work = status_voice.workbench_status_copy(state, preview, job_id, blocking=1)
    row = _row(job_id=job_id, status_label=core_label,
               snapshot_version=version, diverged=diverged,
               attention_count=0)
    card = status_voice.voice_for_row(row)
    assert card.label == shown
    assert work.label == "暂不满足交付条件"
    assert work.source_note == "实时校验"
    expected_tone = status_voice.ATTENTION if diverged else status_voice.DONE
    expected_qss = "warn" if diverged else "ok"
    assert card.tone == expected_tone
    assert card.qss_state == expected_qss


@pytest.mark.parametrize("running", [True, False])
def test_recovery_count_uses_the_same_active_rule(monkeypatch, running):
    state = core.new_job_state("status.docx")
    state.update({"paras": ["First source."],
                  "pairs": [{"source": "First source.", "target": "第一段译文。"}]})
    base = status_voice.attention_issue_count(state, "")
    monkeypatch.setattr(core, "recovery_summary",
                        lambda *args, **kwargs: {"current_batch": True})
    expected_extra = 0 if running else 1
    assert status_voice.attention_issue_count(
        state, "active-recovery", active=running) == base + expected_extra


def test_summary_row_uses_the_same_snapshot_status_function(monkeypatch):
    # The real _summary_row must call the shared override, not assemble its own
    # f-string.  The function object is shared with the Qt voice module.
    assert read_models.snapshot_status_label is status_voice.snapshot_status_label

    summary = {
        "status_label": "可以冻结交付", "filename": "book.docx",
        "project_id": None, "target_lang": "简体中文",
        "progress_label": "100%", "runtime_status": "idle",
        "updated_at": "2026-12-12T10:00:00", "segment_count": 3,
        "attention_count": 0, "attention_tone": "", "recovery_attention": False,
        "progress_percent": 100, "delivery_status": "approved",
    }
    monkeypatch.setattr(read_models, "_status_label",
                        lambda *_args, **_kwargs: "可以冻结交付")
    monkeypatch.setattr(core, "read_runtime_view",
                        lambda _job: {"runtime_status": "idle", "runtime": {}})
    monkeypatch.setattr(
        core, "delivery_snapshot_status_light",
        lambda _job: {"latest": {"snapshot_version": 3},
                      "current": True, "diverged": False})
    row = read_models._summary_row("snapshot-shared-920", summary)
    assert row.status_label == "已冻结交付 v3"

    monkeypatch.setattr(
        core, "delivery_snapshot_status_light",
        lambda _job: {"latest": {"snapshot_version": 4},
                      "current": False, "diverged": True})
    row = read_models._summary_row("snapshot-shared-920", summary)
    assert row.status_label == "工作版本已偏离冻结交付 v4"

    # Prove the branch truly goes through the shared function, not a local copy.
    monkeypatch.setattr(read_models, "snapshot_status_label",
                        lambda *_args, **_kwargs: "SHARED-SENTINEL")
    monkeypatch.setattr(
        core, "delivery_snapshot_status_light",
        lambda _job: {"latest": {"snapshot_version": 5},
                      "current": True, "diverged": False})
    assert read_models._summary_row("snapshot-shared-920", summary).status_label         == "SHARED-SENTINEL"


def test_summary_row_survives_snapshot_lookup_failure(monkeypatch):
    summary = {
        "status_label": "可以冻结交付", "filename": "book.docx",
        "project_id": None, "target_lang": "简体中文",
        "progress_label": "100%", "runtime_status": "idle",
        "updated_at": "2026-12-12T10:00:00", "segment_count": 3,
        "attention_count": 0, "attention_tone": "", "recovery_attention": False,
        "progress_percent": 100, "delivery_status": "approved",
    }
    monkeypatch.setattr(read_models, "_status_label",
                        lambda *_args, **_kwargs: "可以冻结交付")
    monkeypatch.setattr(core, "read_runtime_view",
                        lambda _job: {"runtime_status": "idle", "runtime": {}})
    monkeypatch.setattr(
        core, "delivery_snapshot_status_light",
        lambda _job: (_ for _ in ()).throw(OSError("snapshot unreadable")))
    assert read_models._summary_row("snapshot-failure-920", summary).status_label         == "可以冻结交付"
