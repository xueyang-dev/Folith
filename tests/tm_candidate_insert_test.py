"""C1/C2 of #151: TM candidate insertion and read-only presentation.

The engine's TM scoring is already covered by ``tests/tm_fuzzy_matching_test.py``;
these tests cover the adapter projection, the card widget, one-step undo, the
platform-owned shortcut, and the readonly guard on candidate adoption.
"""
from __future__ import annotations

import io
import os
import threading
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt, QTimer  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from folith import translation_candidates as candidates  # noqa: E402
from folith import workbench_rows  # noqa: E402
from folith.qt import adapter, i18n, platform_ui, views  # noqa: E402
from folith.qt.workbench_grid import MARK_ROLE  # noqa: E402


def _docx(texts):
    from docx import Document

    buf = io.BytesIO()
    doc = Document()
    for text in texts:
        doc.add_paragraph(text)
    doc.save(buf)
    return buf.getvalue()


def _pump(app, seconds=0.4):
    deadline = time.time() + seconds
    while time.time() < deadline:
        app.processEvents()


@pytest.fixture()
def bench(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setenv("FOLITH_DESKTOP_DATA_DIR", str(data_dir))
    monkeypatch.setenv("FOLITH_OUTPUT_DIR", str(data_dir))
    import core

    monkeypatch.setattr(core, "OUTPUT_DIR", data_dir, raising=False)
    sources = ["First sentence of the book.", "Second sentence of the book."]
    path = tmp_path / "book.docx"
    path.write_bytes(_docx(sources))
    config = adapter.EngineConfig(target_lang="简体中文")
    job_id = adapter.import_documents([path], config)[0].job_id
    state = core.load_job_state(job_id)
    state["paras"] = sources
    state["pairs"] = [
        {"source": sources[0], "target": "旧译文", "segment_uid": "s0"},
        {"source": sources[1], "target": "第二段旧译文", "segment_uid": "s1"},
    ]
    state["p1_done"] = state["p2_done"] = True
    core.save_job_state(job_id, state)
    project_id = core.tm_project_id(state)
    tm = {}
    core.tm_put(tm, sources[0], "TM 候选译文", "简体中文", reviewed=True)
    core.save_tm(tm, project_id=project_id)
    view = views.WorkbenchView()
    view.resize(1300, 800)
    view.show()
    view.load(job_id, config, adapter.load_state(job_id),
              adapter.segment_rows(job_id), [])
    view.show_page("translate")
    app.processEvents()
    yield view, app, job_id
    view.flush_draft()
    view.hide()
    view.deleteLater()
    app.processEvents()


def test_adapter_projects_current_tm_candidates(bench):
    view, _app, job_id = bench
    items = adapter.segment_tm_candidates(job_id, 0, view._state)
    assert items, "the seeded reviewed TM entry must be returned"
    assert items[0]["target"] == "TM 候选译文"
    assert items[0]["score"] == 100
    assert items[0]["kind"] == "exact"


def test_cards_render_and_insert_with_one_undo(bench):
    view, app, _job_id = bench
    view._select_only(0)
    _pump(app)
    assert view.tm_box.candidates(), "TM cards should be populated"
    assert view.tm_box.top_candidate_target() == "TM 候选译文"

    view._insert_top_tm_candidate()
    assert view.target_edit.toPlainText() == "TM 候选译文"
    view.target_edit.undo()
    assert view.target_edit.toPlainText() == "旧译文", "one undo restores the pre-insert draft"


def test_workbench_rows_keep_the_readonly_flag():
    rows = workbench_rows.rows_from_state({
        "pairs": [{"source": "s", "target": "t", "readonly": True}],
        "paras": ["s"],
    })
    assert rows[0].readonly is True


def test_cards_show_score_kind_conflict_and_truncation(bench):
    view, _app, _job_id = bench
    view.tm_box.set_candidates([{
        "score": 85, "kind": "fuzzy", "target": "近似译文",
        "context_conflict": True, "provenance": "tmx_import",
    }], truncated=True)
    labels = view.tm_box.findChildren(type(view.tm_box.empty_label))
    texts = [label.text() for label in labels]
    assert any("85%" in text for text in texts)
    # 匹配类型和来源写在匹配度的悬停提示里，读屏读得到同一句。
    assert any(i18n.tr("模糊匹配") in label.toolTip()
               and i18n.tr("模糊匹配") in (label.accessibleName() + label.accessibleDescription())
               for label in labels)
    assert any(i18n.tr("上下文不符，请人工确认") in text for text in texts)
    assert view.tm_box.truncated_label.isVisibleTo(view)


def test_empty_and_unavailable_states(bench):
    view, _app, _job_id = bench
    box = view.tm_box
    view.term_list.set_terms([])
    box.set_candidates([])
    assert box.empty_label.isVisibleTo(view)
    assert view.term_list.isHidden() and box.label.isHidden()
    assert not view.term_add_button.isHidden()
    assert box.empty_label.text() == i18n.tr("本段暂无匹配的术语或翻译记忆。")
    view.term_list.set_terms([{"source": "A", "target": "甲"}])
    assert not view.term_list.isHidden() and not box.label.isHidden()
    assert box.empty_label.text() == i18n.tr("暂无匹配的翻译记忆")
    view.term_list.set_terms([])
    box.set_candidates([{"target": "甲", "score": 100, "kind": "exact"}])
    assert not view.term_list.isHidden() and not box.label.isHidden()
    box.set_candidates([], truncated=True)
    assert box.truncated_label.isVisibleTo(view)
    box.set_candidates([], error=True)
    assert box.error_label.isVisibleTo(view)
    assert not box.empty_label.isVisibleTo(view)
    assert not box.label.isHidden()
    box.set_candidates([])
    assert box.error_label.isHidden() and box.label.isHidden()


def test_tm_shortcut_only_edits_the_visible_editor(bench):
    view, app, job_id = bench
    view.activateWindow()
    view._select_only(0)
    view.target_edit.setFocus()
    _pump(app)
    assert view.target_edit.isVisible()

    QTest.keySequence(view.target_edit, platform_ui.shortcut("tm_insert"))
    _pump(app, 0.05)
    assert view.target_edit.toPlainText() == "TM 候选译文"
    view.target_edit.undo()

    view.target_edit.selectAll()
    view.target_edit.insertPlainText("手工草稿")
    assert view.flush_draft()
    view.show_page("review")
    view.review_panel.list.setFocus()
    _pump(app, 0.1)
    assert not view.target_edit.isVisible()

    QTest.keySequence(view.review_panel.list, platform_ui.shortcut("tm_insert"))
    _pump(app, 0.05)
    assert view.target_edit.toPlainText() == "手工草稿"
    assert not view._dirty
    assert view.flush_draft()

    import core
    drafts = core.load_translation_drafts(job_id) or {}
    assert drafts["s0"]["text"] == "手工草稿"
    committed = adapter.load_state(job_id)["pairs"][0]["target"]
    assert committed == "旧译文"


def test_candidate_refresh_keeps_the_gui_loop_running(bench, monkeypatch):
    """#151 C5: a slow TM fetch runs off the GUI thread and does not stall it."""
    from folith.engine import tm_store

    view, app, _job_id = bench
    assert view._tm_runner.wait_for_done(5000)
    _pump(app, 0.05)

    started = threading.Event()
    release = threading.Event()
    worker_threads = []

    def slow_candidates(*_args, **_kwargs):
        worker_threads.append(threading.current_thread())
        started.set()
        release.wait(2)
        return []

    monkeypatch.setattr(tm_store, "tm_candidates", slow_candidates)
    ticks = []
    timer = QTimer()
    timer.setInterval(10)
    timer.timeout.connect(lambda: ticks.append(time.monotonic()))
    timer.start()
    elapsed = None
    try:
        begin = time.monotonic()
        view._refresh_tm_candidates(1)
        elapsed = time.monotonic() - begin
        assert started.wait(2), "candidate fetch never reached the worker"
        deadline = time.monotonic() + 0.3
        while time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)
    finally:
        timer.stop()
        release.set()
        assert view._tm_runner.wait_for_done(5000)
        _pump(app, 0.05)

    assert elapsed is not None and elapsed < 0.5, (
        f"_refresh_tm_candidates blocked the GUI thread for {elapsed:.2f}s")
    assert worker_threads and worker_threads[0] is not threading.main_thread()
    assert len(ticks) >= 5, (
        f"GUI timer ticked only {len(ticks)} times during the slow fetch")


def test_propagation_preview_uses_replaceable_and_excluded_counts():
    from folith.qt import tm_propagation

    i18n.set_language("zh-CN")
    text = tm_propagation._preview_text({
        "rows": [{"segment_index": 1}, {"segment_index": 2}],
        "already_correct": [3], "protected": [4], "excluded": [5],
    })
    assert "发现 2 处可替换" in text
    assert "已排除：1 处" in text
    assert "已是此译文：1 处" in text
    assert "只读预览" in text


def test_propagation_preview_names_no_uid_exclusion():
    from folith.qt import tm_propagation

    i18n.set_language("zh-CN")
    text = tm_propagation._preview_text({
        "rows": [], "excluded": [1, 2], "excluded_reasons": {1: "no_uid", 2: "no_uid"},
    })
    assert "缺少稳定标识" in text


def test_propagation_action_is_installed_and_readonly(bench, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    import core

    view, _app, job_id = bench
    before = core.load_job_state(job_id)
    action = view.propagation_action
    assert action.text() == i18n.tr("预览相同原文段")
    assert "只读预览" in action.toolTip()
    assert action in view.segment_more_button.menu().actions()
    labels = [item.text() for item in view.segment_more_button.menu().actions()]
    assert not any("撤销" in label for label in labels)

    seen = []
    monkeypatch.setattr(QMessageBox, "information",
                        staticmethod(lambda _p, title, body: seen.append((title, body))))
    action.trigger()
    assert seen
    assert core.load_job_state(job_id) == before


def test_propagation_preview_does_not_flush_unsaved_draft(bench, monkeypatch):
    """CX-123: triggering read-only preview with dirty editor text must not write drafts."""
    from PySide6.QtWidgets import QMessageBox
    import core

    view, app, job_id = bench
    view._select_only(0)
    _pump(app)
    draft_path = core.translation_drafts_path(job_id)
    draft_before = draft_path.read_bytes() if draft_path.exists() else None
    state_before = core.load_job_state(job_id)

    view.target_edit.setPlainText("未落盘编辑预览译文")
    assert view._dirty is True

    seen = []
    monkeypatch.setattr(QMessageBox, "information",
                        staticmethod(lambda _p, title, body: seen.append((title, body))))
    view.propagation_action.trigger()

    assert seen
    assert view._dirty is True
    assert view.target_edit.toPlainText() == "未落盘编辑预览译文"
    assert (draft_path.read_bytes() if draft_path.exists() else None) == draft_before
    assert core.load_job_state(job_id) == state_before


def test_ui_preview_does_not_trigger_source_update_recovery(bench, monkeypatch):
    """CX-124: workbench preview menu must not run adapter recovery on interrupted job."""
    from PySide6.QtWidgets import QMessageBox
    import core

    view, _app, job_id = bench
    state = core.load_job_state(job_id)
    state["source_update_transaction"] = {"status": "applying", "tx_id": "tx-ui"}
    core.save_job_state(job_id, state)
    state_before = core.load_job_state(job_id)

    def fail_recover(*_args, **_kwargs):
        raise AssertionError("UI preview must never recover or write state")

    monkeypatch.setattr(core, "recover_source_update", fail_recover)
    seen = []
    monkeypatch.setattr(QMessageBox, "information",
                        staticmethod(lambda _p, title, body: seen.append((title, body))))
    view.propagation_action.trigger()
    assert seen
    assert core.load_job_state(job_id) == state_before


def test_shortcut_comes_from_platform_ui(bench):
    view, _app, _job_id = bench
    assert view.tm_insert_action.shortcut() == platform_ui.shortcut("tm_insert")
    hint = platform_ui.shortcut_text("tm_insert")
    assert hint in view.tm_insert_action.toolTip()


def test_readonly_row_is_marked_and_editor_is_read_only(bench):
    import core

    view, app, job_id = bench
    state = core.load_job_state(job_id)
    state["pairs"][0]["readonly"] = True
    state["pairs"][0]["readonly_reason"] = "locked"
    core.save_job_state(job_id, state)
    view.load(job_id, adapter.EngineConfig(target_lang="简体中文"),
              adapter.load_state(job_id), adapter.segment_rows(job_id), [])
    view._select_only(0)
    _pump(app)
    assert view.target_edit.isReadOnly()
    cell = view._segment_model.index(0, 0)
    assert cell.data(MARK_ROLE) == "lock"
    assert "已锁定" in cell.data(Qt.ItemDataRole.AccessibleDescriptionRole)
    assert adapter.segment_rows(job_id)[0].readonly is True
    assert adapter._pair_status(state["pairs"][0]) == "已锁定"


def test_adopting_a_candidate_into_a_readonly_segment_is_refused(tmp_path, monkeypatch):
    import core

    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    job_id = "readonly-adopt"
    state = core.new_job_state("readonly.docx")
    pair = {"source": "Read only source.", "target": "只读译文", "segment_uid": "s0",
            "readonly": True, "readonly_reason": "locked"}
    state.update({"p1_done": True, "p2_done": True, "target_lang": "简体中文",
                  "paras": [pair["source"]], "pairs": [dict(pair)],
                  "findings": [], "review_stats": {}})
    core.save_job_state(job_id, state)
    created = core.commit_candidates(job_id, [{
        "segment_index": 0, "segment_uid": "s0", "source": pair["source"],
        "candidate_target": "候选译文", "origin": candidates.ORIGIN_TARGETED,
        "baseline": candidates.pair_signature(pair),
    }])["created"]
    assert created
    result = core.adopt_translation_candidate(job_id, created[0]["candidate_id"])
    assert result["committed"] is False
    assert result["conflict"] == candidates.CONFLICT_READONLY
    after = core.load_job_state(job_id)
    assert after["pairs"][0]["target"] == "只读译文"


def test_switching_segments_reuses_the_project_tm_snapshot(bench, monkeypatch):
    """#819: one load + one index build covers repeated segment switches."""
    view, app, _job_id = bench
    from folith.engine import tm_store

    counts = {"loads": 0, "builds": 0}
    original_load = view._tm_snapshot.__class__._build

    def counted_build(cache, project_id, target_lang, *, tm=None):
        counts["loads"] += 1
        return original_load(cache, project_id, target_lang, tm=tm)

    original_index = tm_store.tm_candidate_index

    def counted_index(tm, target_lang=None):
        counts["builds"] += 1
        return original_index(tm, target_lang)

    monkeypatch.setattr(view._tm_snapshot.__class__, "_build", counted_build)
    monkeypatch.setattr(tm_store, "tm_candidate_index", counted_index)
    view._tm_snapshot.invalidate()
    view._tm_snapshot.reset_stats()

    for index in (1, 0, 1, 0):
        view._select_only(index)
        _pump(app)

    assert counts == {"loads": 1, "builds": 1}, counts
    assert view._tm_snapshot.stats()["hits"] >= 2
    assert view.tm_box.candidates(), "the reused index must still return the seeded TM entry"
