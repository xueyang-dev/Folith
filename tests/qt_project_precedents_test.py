"""C5b: 项目页「翻译判断」列表、搜索、编辑、删除、无障碍与七种语言。"""
from __future__ import annotations

import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel, QLineEdit, QListView, QPushButton, QWidget  # noqa: E402

from folith import project_precedents as precedents_mod  # noqa: E402
from folith.application.precedents import edit_precedent  # noqa: E402
from folith.engine import projects  # noqa: E402
from tests.project_language_fixture import add_job  # noqa: E402
from tests.qt_delivery_supplement_test import env  # noqa: E402,F401


@pytest.fixture(scope="module")
def app():
    instance = QApplication.instance() or QApplication([])
    from folith.qt import style

    style.apply_theme(instance, "light")
    return instance


def _entry(word="post", *, split=True, target="", variants=None, note="",
           rejected=None, book="海港来信", job_id="book-1",
           when="2026-12-03T10:00:00", **extra):
    entry = {
        "member_keys": [word],
        "preferred_target": "" if split else target,
        "keep_variants": bool(split),
        "note": note,
        "status": "confirmed",
        "source_job_id": job_id,
        "source_title": book,
        "confirmed_at": when,
        "source_lang": "English",
        "target_lang": "简体中文",
    }
    if variants is not None:
        entry["contextual_variants"] = variants
    if rejected is not None:
        entry["rejected_alternatives"] = rejected
    entry.update(extra)
    return entry


def _variant(target, cues=(), sense="", rationale=""):
    return {"target": target, "context_cues": list(cues), "sense_label": sense,
            "rationale": rationale, "evidence_segments": [1]}


def _world(box, entries, *, jobs=("book-1",), name="海岸三部曲"):
    core, adapter = box["core"], box["adapter"]
    created = projects.create_project(name, source_lang="English", target_lang="简体中文")
    project_id = created["project_id"]
    for job_id in jobs:
        add_job(core, job_id, "海港来信.docx", project_id=project_id)
    # 任务文件名即来源书名，与判断里的 source_title 对齐。
    for job_id in jobs:
        state = core.load_job_state(job_id)
        state["filename"] = "海港来信.docx"
        core.save_job_state(job_id, state)
    record = projects.load_project(project_id)
    record[precedents_mod.KEY] = list(entries)
    projects.save_project(record)
    return project_id, adapter.project_detail(project_id)


def _view(app, box, project_id, *, detail=None):
    from folith.qt.projects_view import ProjectsView

    adapter = box["adapter"]
    view = ProjectsView()
    view.resize(1280, 820)
    view.apply_overview(adapter.projects_overview())
    view._selected = project_id
    view.apply_detail(detail or adapter.project_detail(project_id))
    view.show()
    app.processEvents()
    view.tab_bar.button("precedents").click()
    app.processEvents()
    return view


def _labels(widget):
    return [label.text() for label in widget.findChildren(QLabel)]


def _select_word(panel, word):
    for row in range(panel.model.rowCount()):
        entry = panel.model.entry(row)
        if word in entry.get("member_keys", []):
            panel.list_view.setCurrentIndex(panel.model.index(row, 0))
            return entry
    raise AssertionError(f"row not found: {word}")


def _post_entry(**kw):
    defaults = dict(
        word="post",
        split=True,
        note="三种意思中文没有同一个词",
        variants=[
            _variant("邮件", ("morning", "letters", "stamp"), "信件", "说的是送来的信"),
            _variant("岗位", ("keeper", "lighthouse", "on duty"), "职守", "指人守着的位置"),
            _variant("木桩", ("rope", "tied"), "柱子", "能拴绳子的东西"),
        ],
        rejected=[{"target": "哨所", "reason": "太像军事用语"}],
    )
    defaults.update(kw)
    return _entry(**defaults)


def test_project_detail_exposes_precedents_and_open_task_availability(env):  # noqa: F811
    project_id, detail = _world(env, [
        _post_entry(),
        _entry("quay", split=False, target="码头", job_id="deleted-book",
               book="守灯人", note="同一个地方"),
    ])
    assert len(detail["precedents"]) == 2
    assert detail["precedent_job_exists"] == {"book-1": True, "deleted-book": False}
    assert detail["precedents"][0]["member_keys"] == ["post"]
    assert detail["precedents"][0]["contextual_variants"][0]["target"] == "邮件"


def test_judgments_tab_lists_selection_and_empty_states(env, app):  # noqa: F811
    from folith.qt import precedents_panel

    project_id, detail = _world(env, [
        _post_entry(),
        _entry("quay", split=False, target="码头", book="守灯人", note="同一个地方"),
    ])
    view = _view(app, env, project_id, detail=detail)
    try:
        tab = view.tab_bar.button("precedents")
        assert tab is not None and "翻译判断" in tab.text() and "2" in tab.text()
        panel = view.page_precedents
        assert view.pages.currentWidget() is panel
        assert isinstance(panel.list_view, QListView)
        assert panel.model.rowCount() == 2
        assert panel.list_view.viewport().findChildren(QPushButton) == []
        # 列表按原词排序。
        assert [panel.model.entry(r)["member_keys"][0]
                for r in range(panel.model.rowCount())] == ["post", "quay"]
        assert panel.model.data(panel.model.index(0, 0), Qt.ItemDataRole.DisplayRole) == "post"
        assert "邮件" in panel.model.data(panel.model.index(0, 0),
                                          precedents_panel.PREVIEW_ROLE)
        _select_word(panel, "quay")
        app.processEvents()
        assert "码头" in " ".join(_labels(panel.detail_pane))
        assert panel.footer_left.text() == "2 条，按原词排序"
        assert panel.footer_right.text() == "第 2 条"
    finally:
        view.deleteLater()

    empty_id, empty_detail = _world(env, [], jobs=(), name="空项目")
    empty_view = _view(app, env, empty_id, detail=empty_detail)
    try:
        tab = empty_view.tab_bar.button("precedents")
        assert tab is not None and "0" in tab.text()
        panel = empty_view.page_precedents
        assert panel.empty_state.isVisible()
        assert not panel.list_view.isVisible()
        assert "还没有翻译判断" in _labels(panel)
    finally:
        empty_view.deleteLater()


def test_search_kind_and_book_filters_cover_every_entry(env, app):  # noqa: F811
    from folith.qt.precedents_panel import PREVIEW_ROLE  # noqa: F401

    entries = [
        _post_entry(),
        _entry("pilot", split=True, book="海港来信", note="两个行当",
               variants=[_variant("领港员", ("harbour",)), _variant("飞行员", ("plane",))]),
        _entry("quay", split=False, target="码头", book="守灯人", note="同一个地方"),
        _entry("the office", split=False, target="皇家海事与沿岸航行事务管理局港口分署",
               book="一九〇三年北海沿岸航行、领港与灯塔事务通信汇编（修订本）",
               note="政府机构"),
    ]
    project_id, detail = _world(env, entries)
    view = _view(app, env, project_id, detail=detail)
    try:
        panel = view.page_precedents
        assert panel.model.rowCount() == 4
        assert panel.footer_left.text() == "4 条，按原词排序"

        panel.search.setText("邮件")
        app.processEvents()
        assert panel.model.rowCount() == 1
        assert panel.model.entry(0)["member_keys"] == ["post"]
        assert panel.footer_left.text() == "4 条里找到 1 条"
        assert not panel.clear_filters_button.isHidden()

        panel.search.setText("同一个地方")       # 理由
        app.processEvents()
        assert [panel.model.entry(0)["member_keys"][0] for _ in [0]] == ["quay"]

        panel.search.setText("守灯人")           # 书名
        app.processEvents()
        assert panel.model.entry(0)["member_keys"] == ["quay"]

        panel.search.setText("office")           # 原词
        app.processEvents()
        assert panel.model.entry(0)["member_keys"] == ["the office"]

        panel.search.setText("没有这个词")
        app.processEvents()
        assert panel.model.rowCount() == 0
        assert panel.no_result_state.isVisible()
        assert any("没有找到「没有这个词」" in text for text in _labels(panel))
        assert not panel.footer.isVisible()
        panel.no_result_state.action_button.click()
        app.processEvents()
        assert panel.search.text() == ""
        assert panel.model.rowCount() == 4

        panel.kind_filter.setCurrentIndex(panel.kind_filter.findData("split"))
        app.processEvents()
        assert {panel.model.entry(r)["keep_variants"] for r in range(panel.model.rowCount())} == {True}
        assert panel.model.rowCount() == 2
        panel.kind_filter.setCurrentIndex(panel.kind_filter.findData("unified"))
        app.processEvents()
        assert panel.model.rowCount() == 2
        panel.kind_filter.setCurrentIndex(panel.kind_filter.findData("all"))
        app.processEvents()

        book_index = panel.book_filter.findData("守灯人")
        assert book_index > 0
        panel.book_filter.setCurrentIndex(book_index)
        app.processEvents()
        assert [panel.model.entry(r)["source_title"] for r in range(panel.model.rowCount())] == ["守灯人"]
        panel.clear_filters_button.click()
        app.processEvents()
        assert panel.model.rowCount() == 4
        assert panel.kind_filter.currentData() == "all"
        assert panel.book_filter.currentIndex() == 0
    finally:
        view.deleteLater()


def test_thousand_judgments_load_scroll_and_search_without_per_row_widgets(env, app):  # noqa: F811
    entries = []
    for index in range(1000):
        split = index % 2 == 0
        word = f"term{index:04d}"
        if split:
            entries.append(_entry(word, split=True, book=f"书{index % 7}",
                                  note=f"理由 {index}",
                                  variants=[_variant(f"译名{index}甲"),
                                            _variant(f"译名{index}乙")]))
        else:
            entries.append(_entry(word, split=False, target=f"译名{index}",
                                  book=f"书{index % 7}", note=f"理由 {index}"))
    project_id, detail = _world(env, entries, jobs=())
    opened = time.monotonic()
    view = _view(app, env, project_id, detail=detail)
    try:
        load_elapsed = time.monotonic() - opened
        panel = view.page_precedents
        assert panel.model.rowCount() == 1000
        assert load_elapsed < 3.0, f"opening 1,000 judgments took {load_elapsed:.2f}s"
        assert panel.list_view.viewport().findChildren(QWidget) == []
        assert panel.list_view.verticalScrollBar().maximum() > 0
        # 只滚动模型，不新建控件。
        panel.list_view.scrollTo(panel.model.index(900, 0))
        app.processEvents()
        started = time.monotonic()
        for query in ("term0999", "译名0999", "理由 999", "书6"):
            panel.search.setText(query)
            app.processEvents()
        elapsed = time.monotonic() - started
        assert panel.model.rowCount() >= 1
        assert elapsed < 1.5, f"searching 1,000 judgments took {elapsed:.2f}s"
        panel.search.setText("term0999")
        app.processEvents()
        assert [panel.model.entry(r)["member_keys"][0]
                for r in range(panel.model.rowCount())] == ["term0999"]
    finally:
        view.deleteLater()


def test_detail_shows_split_unified_long_rtl_and_deleted_task(env, app):  # noqa: F811
    long_target = "皇家海事与沿岸航行事务管理局港口分署联络办公室与档案处"
    entries = [
        _post_entry(),
        _entry("quay", split=False, target="码头", book="守灯人", note="同一个地方",
               rejected=[{"target": "岸壁", "reason": "太像建筑"}]),
        _entry("long", split=False, target=long_target, book="长书名", note="长译名"),
        _entry("rtl", split=False, target="بريد الميناء", book="阿拉伯之书", note="从右到左"),
        _entry("gone", split=False, target="旧译", book="已删除的书", job_id="deleted-job"),
    ]
    project_id, detail = _world(env, entries)
    view = _view(app, env, project_id, detail=detail)
    try:
        panel = view.page_precedents
        opened: list[str] = []
        panel.openJobRequested.connect(opened.append)
        _select_word(panel, "post")
        app.processEvents()
        texts = _labels(panel.detail_pane)
        joined = "\n".join(texts)
        for expected in ("post", "分译", "邮件", "岗位", "木桩",
                         "见到 morning、letters、stamp", "信件，说的是送来的信",
                         "不用", "哨所", "太像军事用语", "理由",
                         "三种意思中文没有同一个词", "海港来信"):
            assert expected in joined, (expected, joined)
        assert panel.open_job_button is not None
        source_labels = [label for label in panel.detail_pane.findChildren(QLabel)
                         if "海港来信" in label.text()]
        assert source_labels
        source_label = source_labels[0]
        source_right = source_label.mapTo(
            panel.detail_pane, source_label.rect().topRight()).x()
        button_left = panel.open_job_button.mapTo(
            panel.detail_pane, panel.open_job_button.rect().topLeft()).x()
        assert 0 <= button_left - source_right <= 24, (source_right, button_left)
        button_right = panel.open_job_button.mapTo(
            panel.detail_pane, panel.open_job_button.rect().topRight()).x()
        assert button_right < panel.detail_pane.width() - 40
        panel.open_job_button.click()
        assert opened == ["book-1"]

        _select_word(panel, "quay")
        app.processEvents()
        joined = "\n".join(_labels(panel.detail_pane))
        assert "统一" in joined and "码头" in joined and "岸壁" in joined

        _select_word(panel, "long")
        app.processEvents()
        long_labels = [label for label in panel.detail_pane.findChildren(QLabel)
                       if label.text() == long_target]
        assert long_labels and all(label.wordWrap() for label in long_labels)

        _select_word(panel, "rtl")
        app.processEvents()
        rtl_labels = [label for label in panel.detail_pane.findChildren(QLabel)
                      if "بريد الميناء" in label.text()]
        assert rtl_labels
        assert rtl_labels[0].alignment() & Qt.AlignmentFlag.AlignLeft
        assert not (rtl_labels[0].alignment() & Qt.AlignmentFlag.AlignRight)

        _select_word(panel, "gone")
        app.processEvents()
        assert panel.open_job_button is None
        assert "已删除的书" in "\n".join(_labels(panel.detail_pane))
    finally:
        view.deleteLater()


def test_edit_uses_snapshot_and_preserves_other_fields_and_user_input_on_conflict(env, app):  # noqa: F811
    from folith.application.precedents import precedent_key  # noqa: F401

    project_id, detail = _world(env, [
        _entry("quay", split=False, target="码头", note="全书只写到寄岸",
               book="海港来信", rejected=[{"target": "岸壁", "reason": "太像建筑"}],
               related_terms=["dock"], scope_note="全书", evidence_anchors=["quay 1"]),
    ])
    view = _view(app, env, project_id, detail=detail)
    try:
        panel = view.page_precedents
        reloaded: list[bool] = []
        panel.reloadRequested.connect(lambda: reloaded.append(True))
        _select_word(panel, "quay")
        app.processEvents()
        assert panel.edit_button is not None
        panel.edit_button.click()
        app.processEvents()
        assert panel.target_edit.text() == "码头"
        assert panel.target_edit.toolTip() != "不可编辑的词形"
        # 界面不给改原词入口：可编辑输入框里只有译名 / 不用译名 / 理由，没有原词栏。
        assert all(edit.text() != "quay" for edit in panel.findChildren(QLineEdit))
        panel.target_edit.setText("码头边")
        panel.note_edit.setText("改过的理由")
        panel.save_button.click()
        app.processEvents()

        saved = projects.load_project(project_id)[precedents_mod.KEY][0]
        assert saved["preferred_target"] == "码头边"
        assert saved["note"] == "改过的理由"
        assert saved["member_keys"] == ["quay"]
        assert saved["project_edited"] is True and saved["project_edited_at"]
        assert saved["rejected_alternatives"] == [{"target": "岸壁", "reason": "太像建筑"}]
        assert saved["related_terms"] == ["dock"]
        assert saved["scope_note"] == "全书"
        assert saved["evidence_anchors"] == ["quay 1"]
        assert saved["source_job_id"] == "book-1" and saved["source_title"] == "海港来信"
        assert reloaded == [True]
        assert "码头边" in "\n".join(_labels(panel.detail_pane))

        # 别处改过之后，用户保存：保留输入并提示冲突，不覆盖别处的改动。
        current = projects.load_project(project_id)[precedents_mod.KEY][0]
        edit_precedent(project_id, current, {"preferred_target": "别处改的"})
        panel.edit_button.click()
        app.processEvents()
        panel.target_edit.setText("用户填的")
        panel.save_button.click()
        app.processEvents()
        assert panel.target_edit.text() == "用户填的"
        assert not panel.notice.isHidden()
        assert "已经被别处改动或删除" in panel.notice.text()
        after = projects.load_project(project_id)[precedents_mod.KEY][0]
        assert after["preferred_target"] == "别处改的"
        # 取消退出编辑，不写盘；后台刷新带回别处的改动后界面显示最新值。
        panel.cancel_button.click()
        app.processEvents()
        assert panel.edit_button is not None and panel.save_button is None
        assert projects.load_project(project_id)[precedents_mod.KEY][0]["preferred_target"] == "别处改的"
        panel.load(env["adapter"].project_detail(project_id))
        app.processEvents()
        assert "别处改的" in "\n".join(_labels(panel.detail_pane))
    finally:
        view.deleteLater()


def test_split_edit_cues_validation_add_and_remove(env, app):  # noqa: F811
    project_id, detail = _world(env, [_post_entry()])
    view = _view(app, env, project_id, detail=detail)
    try:
        panel = view.page_precedents
        _select_word(panel, "post")
        app.processEvents()
        panel.edit_button.click()
        app.processEvents()
        assert len(panel.variant_rows) == 3
        row = panel.variant_rows[0]
        assert row.target_edit.text() == "邮件"
        assert "morning" in row.cues_edit.text() and "letters" in row.cues_edit.text()
        row.target_edit.setText("")            # 校验：译名不能空
        panel.save_button.click()
        app.processEvents()
        assert not panel.notice.isHidden() and "请填写译名" in panel.notice.text()
        assert projects.load_project(project_id)[precedents_mod.KEY][0]["contextual_variants"][0]["target"] == "邮件"

        row.target_edit.setText("信件")
        row.cues_edit.setText("morning、letters、stamp")
        panel.variant_rows[2].remove_button.click()
        app.processEvents()
        assert len(panel.variant_rows) == 2
        panel.add_variant_button.click()
        app.processEvents()
        assert len(panel.variant_rows) == 3
        panel.variant_rows[2].target_edit.setText("木桩")
        panel.variant_rows[2].cues_edit.setText("rope、tied")
        panel.save_button.click()
        app.processEvents()
        saved = projects.load_project(project_id)[precedents_mod.KEY][0]
        assert [v["target"] for v in saved["contextual_variants"]] == ["信件", "岗位", "木桩"]
        assert saved["contextual_variants"][0]["context_cues"] == ["morning", "letters", "stamp"]
        assert saved["contextual_variants"][0]["sense_label"] == "信件"
        assert saved["contextual_variants"][0]["rationale"] == "说的是送来的信"
        assert saved["member_keys"] == ["post"]
        assert saved["rejected_alternatives"] == [{"target": "哨所", "reason": "太像军事用语"}]
        assert "信件" in "\n".join(_labels(panel.detail_pane))
    finally:
        view.deleteLater()


def test_delete_confirms_then_uses_delete_interface(env, app, monkeypatch):  # noqa: F811
    from folith.qt import bootstrap, prompts

    project_id, detail = _world(env, [
        _post_entry(),
        _entry("quay", split=False, target="码头", book="守灯人"),
    ])
    view = _view(app, env, project_id, detail=detail)
    try:
        panel = view.page_precedents
        _select_word(panel, "post")
        app.processEvents()
        asked: list[tuple] = []
        outcome = {"ok": False}

        def fake_ask(_parent, title, message, **_kw):
            asked.append((title, message))
            return outcome["ok"]

        monkeypatch.setattr(bootstrap, "automation", lambda: False)
        monkeypatch.setattr(prompts.ConfirmDialog, "ask", staticmethod(fake_ask))
        reloaded: list[bool] = []
        panel.reloadRequested.connect(lambda: reloaded.append(True))

        panel.delete_button.click()
        app.processEvents()
        assert asked and "post" in asked[0][0]
        assert "以后的书不会再提示沿用它" in asked[0][1]
        assert len(projects.load_project(project_id)[precedents_mod.KEY]) == 2

        outcome["ok"] = True
        panel.delete_button.click()
        app.processEvents()
        record = projects.load_project(project_id)
        assert [e["member_keys"][0] for e in record[precedents_mod.KEY]] == ["quay"]
        deletions = record[precedents_mod.DELETIONS_KEY]
        assert len(deletions) == 1 and deletions[0]["member_keys"] == ["post"]
        assert deletions[0]["source_job_id"] == "book-1"
        assert panel.model.rowCount() == 1
        assert reloaded == [True]
        assert "码头" in "\n".join(_labels(panel.detail_pane))
    finally:
        view.deleteLater()


def test_keyboard_access_and_accessible_names(env, app):  # noqa: F811
    from PySide6.QtTest import QTest

    project_id, detail = _world(env, [
        _post_entry(),
        _entry("quay", split=False, target="码头", book="守灯人"),
    ])
    view = _view(app, env, project_id, detail=detail)
    try:
        panel = view.page_precedents
        _select_word(panel, "post")
        app.processEvents()
        for button in (panel.edit_button, panel.delete_button):
            assert button is not None and button.accessibleName().strip()
            assert button.focusPolicy() != Qt.FocusPolicy.NoFocus
        assert panel.search.accessibleName().strip()
        assert panel.kind_filter.accessibleName().strip()
        assert panel.book_filter.accessibleName().strip()
        assert panel.list_view.accessibleName().strip()
        panel.list_view.setFocus()
        QTest.keyClick(panel.list_view, Qt.Key.Key_Down)
        app.processEvents()
        assert panel.model.entry(panel.list_view.currentIndex().row())["member_keys"] == ["quay"]
        assert "码头" in "\n".join(_labels(panel.detail_pane))

        panel.edit_button.click()
        app.processEvents()
        assert panel.save_button.accessibleName().strip()
        assert panel.cancel_button.accessibleName().strip()
        for row in panel.variant_rows:
            assert row.remove_button.accessibleName().strip()
            assert row.target_edit.accessibleName().strip()
            assert row.cues_edit.accessibleName().strip()
        QTest.keyClick(panel, Qt.Key.Key_Escape)
        app.processEvents()
        assert panel.edit_button is not None and panel.save_button is None
    finally:
        view.deleteLater()


def _monkey_confirm(monkeypatch, answers):
    from folith.qt import bootstrap, prompts

    asked: list[tuple] = []

    def fake(_parent, title, message, **kwargs):
        asked.append((title, message, kwargs))
        return answers.pop(0)

    monkeypatch.setattr(bootstrap, "automation", lambda: False)
    monkeypatch.setattr(prompts.ConfirmDialog, "ask", staticmethod(fake))
    return asked


def _click_row(panel, word):
    for row in range(panel.model.rowCount()):
        if word in panel.model.entry(row).get("member_keys", []):
            panel.list_view.setCurrentIndex(panel.model.index(row, 0))
            return row
    raise AssertionError(f"row not found: {word}")


def test_edit_keeps_draft_when_search_or_filter_changes(env, app, monkeypatch):  # noqa: F811
    project_id, detail = _world(env, [
        _post_entry(),
        _entry("quay", split=False, target="码头", book="守灯人"),
    ])
    view = _view(app, env, project_id, detail=detail)
    try:
        panel = view.page_precedents
        asked = _monkey_confirm(monkeypatch, [])
        _select_word(panel, "post")
        app.processEvents()
        panel.edit_button.click()
        app.processEvents()
        panel.variant_rows[0].target_edit.setText("信件草稿")
        panel.note_edit.setText("改过的理由")

        panel.search.setText("quay")
        app.processEvents()
        assert panel.save_button is not None and panel.variant_rows
        assert panel.variant_rows[0].target_edit.text() == "信件草稿"
        assert panel.note_edit.text() == "改过的理由"
        assert panel.model.rowCount() == 1
        assert panel.model.entry(0)["member_keys"] == ["quay"]
        assert asked == []

        panel.search.setText("")
        panel.kind_filter.setCurrentIndex(panel.kind_filter.findData("unified"))
        app.processEvents()
        assert panel.save_button is not None
        assert panel.variant_rows[0].target_edit.text() == "信件草稿"
        assert panel.note_edit.text() == "改过的理由"
        assert panel.model.rowCount() == 1
        assert panel.model.entry(0)["member_keys"] == ["quay"]

        panel.search.setText("没有结果")
        app.processEvents()
        assert panel.model.rowCount() == 0
        assert panel.save_button is not None
        assert panel.variant_rows[0].target_edit.text() == "信件草稿"
        assert asked == []
    finally:
        view.deleteLater()


def test_edit_asks_before_switching_rows_and_cancel_keeps_draft(env, app, monkeypatch):  # noqa: F811
    project_id, detail = _world(env, [
        _post_entry(),
        _entry("quay", split=False, target="码头", book="守灯人"),
    ])
    view = _view(app, env, project_id, detail=detail)
    try:
        panel = view.page_precedents
        asked = _monkey_confirm(monkeypatch, [False, True])
        _select_word(panel, "post")
        app.processEvents()
        panel.edit_button.click()
        app.processEvents()
        panel.variant_rows[0].target_edit.setText("信件草稿")

        _click_row(panel, "quay")
        app.processEvents()
        assert len(asked) == 1
        assert panel.save_button is not None
        assert panel.variant_rows[0].target_edit.text() == "信件草稿"
        current = panel.list_view.currentIndex().row()
        assert panel.model.entry(current)["member_keys"] == ["post"]

        _click_row(panel, "quay")
        app.processEvents()
        assert len(asked) == 2
        assert panel.save_button is None and panel.edit_button is not None
        assert "码头" in "\n".join(_labels(panel.detail_pane))
        current = panel.list_view.currentIndex().row()
        assert panel.model.entry(current)["member_keys"] == ["quay"]
    finally:
        view.deleteLater()


def test_edit_switches_rows_without_prompt_when_unchanged(env, app, monkeypatch):  # noqa: F811
    project_id, detail = _world(env, [
        _post_entry(),
        _entry("quay", split=False, target="码头", book="守灯人"),
    ])
    view = _view(app, env, project_id, detail=detail)
    try:
        panel = view.page_precedents
        asked = _monkey_confirm(monkeypatch, [])
        _select_word(panel, "post")
        app.processEvents()
        panel.edit_button.click()
        app.processEvents()
        _click_row(panel, "quay")
        app.processEvents()
        assert asked == []
        assert panel.save_button is None and panel.edit_button is not None
        assert "码头" in "\n".join(_labels(panel.detail_pane))
        current = panel.list_view.currentIndex().row()
        assert panel.model.entry(current)["member_keys"] == ["quay"]
    finally:
        view.deleteLater()


def test_source_book_filter_caps_width_elides_and_tooltips_full_title(env, app):  # noqa: F811
    long_title = "一九〇三年北海沿岸航行、领港与灯塔事务通信汇编（修订本）"
    project_id, detail = _world(env, [
        _entry("post", split=False, target="邮件", book=long_title),
        _entry("quay", split=False, target="码头", book="守灯人"),
    ])
    view = _view(app, env, project_id, detail=detail)
    try:
        panel = view.page_precedents
        index = panel.book_filter.findData(long_title)
        assert index > 0
        panel.book_filter.setCurrentIndex(index)
        app.processEvents()
        assert panel.book_filter.maximumWidth() <= 220
        assert panel.book_filter.sizeHint().width() <= 220
        assert panel.book_filter.width() <= 220
        assert panel.book_filter.currentText() == f"《{long_title}》"
        assert panel.book_filter.toolTip() == long_title
        full_width = panel.book_filter.fontMetrics().horizontalAdvance(panel.book_filter.currentText())
        assert panel.book_filter.width() < full_width
    finally:
        view.deleteLater()


def test_rtl_detail_second_column_stays_left_aligned(env, app):  # noqa: F811
    project_id, detail = _world(env, [
        _entry("post", split=True, book="مشروع الميناء", note="ثلاثة معانٍ",
               variants=[_variant("بريد", ("morning", "letters"), "رسائل", "ما يصل من بريد"),
                         _variant("منصب", ("keeper",), "وظيفة", "مكان حراسة")],
               rejected=[{"target": "مخفر", "reason": "يشبه المصطلح العسكري"}]),
    ])
    view = _view(app, env, project_id, detail=detail)
    try:
        panel = view.page_precedents
        _select_word(panel, "post")
        app.processEvents()
        labels = panel.detail_pane.findChildren(QLabel)
        checks = ["见到 morning、letters", "ما يصل من بريد",
                  "مخفر　يشبه المصطلح العسكري", "ثلاثة معانٍ"]
        for needle in checks:
            matching = [label for label in labels if needle in label.text()]
            assert matching, needle
            for label in matching:
                alignment = label.alignment()
                assert alignment & Qt.AlignmentFlag.AlignLeft, label.text()
                assert not (alignment & Qt.AlignmentFlag.AlignRight), label.text()
                left = label.mapTo(panel.detail_pane, QPoint(0, 0)).x()
                assert left < panel.detail_scroll.viewport().width() / 2, (label.text(), left)
                assert label.textFormat() == Qt.TextFormat.PlainText
    finally:
        view.deleteLater()


def test_locale_catalogs_cover_new_strings_and_backend_messages():
    import importlib.util
    import json
    from pathlib import Path

    from folith.qt import i18n

    root = Path(__file__).resolve().parents[1]
    codes = [code for code, _label in i18n.available_languages()]
    catalogs = {
        code: json.loads((root / "folith" / "resources" / "locales" / f"qt-{code}.json")
                         .read_text(encoding="utf-8"))
        for code in codes
    }
    new_keys = [
        "翻译判断", "搜索原词、译名、理由或书名", "分译和统一", "只看分译", "只看统一",
        "全部来源书", "分译", "统一", "正在编辑", "理由", "见到 {v0}", "{v0}，{v1}",
        "删除译名", "线索", "线索：用逗号分隔", "添加译名", "添加不用的译名",
        "不用的译名", "理由（可选）", "只影响以后沿用它的书。已经沿用的书不变。",
        "请填写译名", "保存失败，请稍后再试。", "删除失败，请稍后再试。",
        "还没有翻译判断", "在任务里定下分译或统一译名，再把任务存入项目，就会出现在这里。",
        "没有找到「{v0}」", "已搜过全部 {v0} 条。", "清除搜索", "清除筛选",
        "没有符合条件的判断", "换个筛选条件试试。",
        "{v0} 条里找到 {v1} 条", "{v0} 条，按原词排序", "第 {v0} 条",
        "删除「{v0}」的判断？", "以后的书不会再提示沿用它。已经沿用的书不变。",
        "切换判断会丢弃还没保存的修改。确定放弃吗？",
        "《{v0}》", "{v0} 月 {v1} 日", "翻译判断列表", "筛选判断类型", "筛选来源书",
        "这条判断的内容不完整，请重新打开。", "这条判断已经不在了，请重新打开。",
        "这条判断已经被别处改动或删除，请重新打开后再试。",
        "这条判断的内容不完整，没有保存。", "判断的词形不能编辑。", "必须指定项目",
        "项目已被删除，本次修改未生效。", "项目不存在：{v0}",
    ]
    for key in new_keys:
        for code in codes:
            assert key in catalogs[code], (code, key)
            if code != "zh-CN":
                assert catalogs[code][key] != key, (code, key)

    spec = importlib.util.spec_from_file_location(
        "check_locale_order", root / "scripts" / "check_locale_order.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.check() == []

    previous = i18n.language()
    try:
        i18n.set_language("en")
        assert i18n.tr("翻译判断") != "翻译判断"
        for message in ("这条判断已经被别处改动或删除，请重新打开后再试。",
                        "这条判断已经不在了，请重新打开。",
                        "这条判断的内容不完整，请重新打开。",
                        "这条判断的内容不完整，没有保存。",
                        "判断的词形不能编辑。"):
            assert i18n.tr_dynamic(message) != message and not any(
                "\u4e00" <= ch <= "\u9fff" for ch in i18n.tr_dynamic(message))
    finally:
        i18n.set_language(previous)


def test_late_project_detail_for_another_project_is_dropped():
    from folith.qt import window as window_module

    class _Projects:
        def __init__(self):
            self.selected = "new"
            self.applied = []

        def selected_key(self):
            return self.selected

        def apply_detail(self, detail):
            self.applied.append(detail)

        def _note(self, _message):
            pass

    class _Runner:
        def __init__(self):
            self.calls = []

        def submit(self, fn, *args, on_done=None, on_error=None, label="", **kwargs):
            self.calls.append((fn, args, kwargs, on_done, on_error, label))

    class _Stub:
        def __init__(self):
            self.projects = _Projects()
            self.runner = _Runner()

    stub = _Stub()
    window_module.MainWindow.load_project_detail(stub, "old", "all", False)
    _fn, _args, _kwargs, on_done, _on_error, _label = stub.runner.calls[0]
    on_done({"project": {"project_id": "old"}})
    assert stub.projects.applied == []
    stub.projects.selected = "old"
    on_done({"project": {"project_id": "old"}})
    assert stub.projects.applied == [{"project": {"project_id": "old"}}]
