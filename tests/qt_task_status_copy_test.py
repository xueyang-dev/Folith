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


@pytest.fixture(autouse=True)
def _clear_status_cache():
    status_voice.clear_effective_status_cache()
    yield
    status_voice.clear_effective_status_cache()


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
        assert "1" in line and "冻结" in line
        assert "已完成" not in line
    finally:
        view.close()
        view.deleteLater()
        app.processEvents()


def test_effective_status_prefers_live_preview_and_card_falls_back_to_summary():
    job_id = "same-status-0001"
    row = _row(job_id=job_id, status_label="可以冻结交付", attention_count=2)
    assert status_voice.voice_for_row(row).label == "可以冻结交付"

    preview = status_voice.effective_task_status(
        job_id=job_id, summary_label="可以冻结交付",
        preview_label="暂不满足交付条件", version=row.updated_at,
        blocking=2)
    card = status_voice.voice_for_row(row)
    assert card.label == preview.label
    assert card.tone == preview.tone
    assert card.qss_state == preview.qss_state
    run_tone, line = status_voice.finished_run_line(preview, "done", "已完成")
    assert run_tone == "stalled"
    assert line.startswith("暂不满足交付条件")

    # A changed summary invalidates the remembered preview: the card must not
    # keep showing the older live label for a different task state.
    changed = _row(job_id=job_id, status_label="待审校", attention_count=2)
    assert status_voice.voice_for_row(changed).label == "待审校"


def test_attention_issue_count_matches_the_card_badge_and_workbench():
    state = core.new_job_state("status.docx")
    state.update({
        "p1_done": True, "p2_done": True, "target_lang": "简体中文",
        "paras": ["First source."],
        "pairs": [{"source": "First source.", "target": "第一段译文。",
                   "reviewed": False}],
        "translation_failures": [
            {"offset": 0, "segment_count": 1, "recovered": False},
        ],
        "profile_warnings": ["文档画像失败：领域无法确定"],
    })
    count = status_voice.attention_issue_count(state, "count-status-0001")
    assert count == 2
    row = _row(job_id="count-status-0001", status_label="待审校",
               attention_count=count)
    card = status_voice.voice_for_row(row)
    assert "2" in card.detail

    workbench = status_voice.effective_task_status(
        job_id="count-status-0001", summary_label="待审校",
        preview_label="待审校", version=row.updated_at, blocking=count)
    assert "2" in status_voice.finished_run_line(workbench, "done", "已完成")[1]


def test_workbench_live_preview_reaches_the_task_card(app, tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    job_id = "same-surface-0001"
    state = core.new_job_state("status.docx")
    state.update({
        "p1_done": True, "p2_done": True, "p3_done": True,
        "report_enabled": False, "source_lang": "English",
        "target_lang": "简体中文", "paras": ["First source."],
        "pairs": [{"source": "First source.", "target": "第一段译文。"}],
    })
    core.save_job_state(job_id, state)
    state = core.load_job_state(job_id)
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
        assert view.status_label.text().startswith("暂不满足交付条件")

        row = _row(job_id=job_id, status_label="可以冻结交付",
                   updated_at=state.get("updated_at") or "", attention_count=0)
        card = status_voice.voice_for_row(row)
        assert card.label == "暂不满足交付条件"
        assert card.tone == status_voice.ATTENTION

        # Workbench is hidden (preview cleared there but it does not redraw):
        # the next card refresh must fall back to the summary immediately.
        view.show()
        app.processEvents()
        view.hide()
        app.processEvents()
        assert status_voice.voice_for_row(row).label == "可以冻结交付"
    finally:
        view.close()
        view.deleteLater()
        app.processEvents()


@pytest.mark.parametrize("version,current,diverged,expected", [
    (3, True, False, "已冻结交付 v3"),
    (3, False, True, "工作版本已偏离冻结交付 v3"),
])
def test_snapshot_label_is_the_same_on_the_card_and_workbench(
        app, version, current, diverged, expected):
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
    work = status_voice.workbench_status_copy(state, preview, job_id)
    row = _row(job_id=job_id, status_label=expected,
               snapshot_version=version, diverged=diverged,
               attention_count=0)
    card = status_voice.voice_for_row(row)
    assert card.label == work.label == expected
    expected_tone = status_voice.ATTENTION if diverged else status_voice.DONE
    expected_qss = "warn" if diverged else "ok"
    assert card.tone == work.tone == expected_tone
    assert card.qss_state == work.qss_state == expected_qss


@pytest.mark.parametrize("active,expected_extra", [(True, 0), (False, 1)])
def test_recovery_count_uses_the_same_active_rule(monkeypatch, active, expected_extra):
    state = core.new_job_state("status.docx")
    state.update({"paras": ["First source."],
                  "pairs": [{"source": "First source.", "target": "第一段译文。"}]})
    base = status_voice.attention_issue_count(state, "")
    monkeypatch.setattr(core, "recovery_summary",
                        lambda *args, **kwargs: {"current_batch": True})
    assert status_voice.attention_issue_count(
        state, "active-recovery", active=active) == base + expected_extra


def test_clearing_preview_falls_back_and_drops_the_cached_label():
    job_id = "clear-preview-0001"
    version = "2026-11-01T10:00:00"
    summary = "可以冻结交付"
    status_voice.effective_task_status(
        job_id=job_id, summary_label=summary, preview_label="暂不满足交付条件",
        version=version, blocking=0)
    row = _row(job_id=job_id, status_label=summary, updated_at=version)
    assert status_voice.voice_for_row(row).label == "暂不满足交付条件"

    cleared = status_voice.effective_task_status(
        job_id=job_id, summary_label=summary, preview_label="",
        version=version, blocking=0, clear_preview=True)
    assert cleared.label == summary
    assert status_voice.voice_for_row(row).label == summary


def test_snapshot_change_does_not_reuse_the_old_preview():
    job_id = "snapshot-cache-0001"
    version = "2026-11-01T10:00:00"
    status_voice.effective_task_status(
        job_id=job_id, summary_label="可以冻结交付",
        preview_label="暂不满足交付条件", version=version,
        snapshot_version=1, blocking=0)
    row = _row(job_id=job_id, status_label="已冻结交付 v2",
               snapshot_version=2, updated_at=version)
    assert status_voice.voice_for_row(row).label == "已冻结交付 v2"


@pytest.mark.parametrize("running", [True, False])
def test_card_and_workbench_count_agree_with_recovery(monkeypatch, running):
    job_id = "recovery-count-0001"
    state = core.new_job_state("status.docx")
    state.update({
        "p1_done": True, "p2_done": True, "target_lang": "简体中文",
        "paras": ["First source."],
        "pairs": [{"source": "First source.", "target": "第一段译文。"}],
        "translation_failures": [
            {"offset": 0, "segment_count": 1, "recovered": False}],
        "profile_warnings": ["文档画像失败：领域无法确定"],
    })
    monkeypatch.setattr(core, "recovery_summary",
                        lambda *args, **kwargs: {"current_batch": True})
    monkeypatch.setattr(core, "read_runtime_view",
                        lambda *args, **kwargs: {
                            "runtime_status": "running" if running else "idle"})
    count = status_voice.attention_issue_count(state, job_id)
    row = _row(job_id=job_id, status_label="待审校", attention_count=count)
    card = status_voice.voice_for_row(row)
    work = status_voice.workbench_status_copy(
        state, {"status_label": "待审校"}, job_id)
    assert card.status_key == work.key == "review"
    assert str(count) in card.detail
    assert str(count) in work.detail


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


def test_card_refresh_drops_a_stale_preview_without_workbench_render(app, monkeypatch):
    status_voice.clear_effective_status_cache()
    now = {"t": 100.0}
    monkeypatch.setattr(status_voice, "_preview_now", lambda: now["t"])
    job_id = "stale-preview-920"
    summary_label = "可以冻结交付"
    status_voice.effective_task_status(
        job_id=job_id, summary_label=summary_label,
        preview_label="暂不满足交付条件", version="v1", blocking=0)
    row = _row(job_id=job_id, status_label=summary_label,
               updated_at="v1", attention_count=0)
    assert status_voice.voice_for_row(row).label == "暂不满足交付条件"

    # The workbench is hidden; its preview was cleared but no workbench render
    # happened.  The card's own refresh must stop reusing the old cache.
    now["t"] += status_voice.PREVIEW_TTL_S + 0.1
    assert status_voice.voice_for_row(row).label == "可以冻结交付"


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
