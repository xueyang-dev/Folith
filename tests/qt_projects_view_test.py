"""项目页（主从布局）与「移到项目」面板。数据来自合成夹具，不含真实文档。"""
from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
# This module drives menus and dialogs; without automation a confirmation sheet
# waits for input and the test never returns on a headless runner.
os.environ.setdefault("FOLITH_QT_NONINTERACTIVE", "1")

from PySide6.QtWidgets import QApplication, QPushButton  # noqa: E402

from folith.qt import style  # noqa: E402
from tests.project_language_fixture import build  # noqa: E402
from tests.qt_delivery_supplement_test import env  # noqa: F401,E402  (fixture)


@pytest.fixture(scope="module")
def app():
    instance = QApplication.instance() or QApplication([])
    style.set_current_theme("light")
    style.apply_theme(instance, "light")
    return instance


def _view(env, app):  # noqa: F811
    from folith.qt.projects_view import ProjectsView

    adapter, core = env["adapter"], env["core"]
    ids = build(core)
    view = ProjectsView()
    view.resize(1200, 760)
    requested: list[tuple] = []
    view.detailRequested.connect(lambda *a: requested.append(a))
    view.apply_overview(adapter.projects_overview())
    return adapter, ids, view, requested


def _load(view, adapter, key, **kw):
    detail = adapter.unsorted_detail(**kw) if key == "unsorted" else adapter.project_detail(key, **kw)
    view.apply_detail(detail)


def test_overview_opens_the_project_with_the_most_pending_and_pins_unsorted(env, app):  # noqa: F811
    adapter, ids, view, requested = _view(env, app)
    assert view.selected_key() == ids["device"]
    assert requested[-1][0] == ids["device"]
    _load(view, adapter, ids["device"])
    labels = [view.tab_bar.button(k).text() for k in ("overview", "terms", "tm")]
    assert labels[0].startswith("概览") and "10" in labels[1]    # 3 条已锁定 + 7 条待确认
    assert view.tab_bar.button("review") is None
    assert "设备说明书项目" == view.title.text()
    assert "英 → 中" in view.subtitle.text()
    # 未分类置顶，并且是列表里的第一行。
    assert view.unsorted_slot.count() == 1
    assert "导出记忆" in view.export_button.text()


def _status_texts(view, column=3):
    """状态列的文字。F15 之后状态格是「圆点 + 文字」的 QTableWidgetItem（不再是芯片控件）。"""
    return [view.term_table.item(r, column).text()
            for r in range(view.term_table.rowCount())]


def test_terms_tab_lists_confirmed_and_pending_in_one_table(env, app):  # noqa: F811
    adapter, ids, view, requested = _view(env, app)
    _load(view, adapter, ids["device"])
    options = {k: view.term_filter.button(k).text() for k in ("all", "confirmed", "pending")}
    assert "10" in options["all"] and "3" in options["confirmed"] and "7" in options["pending"]
    sources = [e["source"] for e in view._term_rows]
    assert sources == sorted(sources, key=str.casefold)         # 一张表，按原文排，确认后不跳位
    assert set(_status_texts(view)) == {"已锁定", "待确认"}
    origins = {e["source"]: view.term_table.item(r, 4).text() for r, e in enumerate(view._term_rows)}
    assert origins["hub"] == "已审校译文" and origins["power outlet"] == "任务术语表"
    assert origins["quick start guide"] == "机器译文" and origins["status light"] in (
        "手动添加", "和术语库不一致")
    hub = next(i for i in view._review_items if i["source"] == "hub")
    assert hub["variants"] == ["hubs"]
    # 只出现一次的候选收起，点「显示」会重新请求带 show_singles 的详情；任务术语表条目不收起。
    assert "smart plug" in sources and "once only" not in sources
    view.singles_button.click()
    assert requested[-1][2] is True
    assert not hasattr(view, "page_review")


def test_status_and_source_filters(env, app):  # noqa: F811
    adapter, ids, view, requested = _view(env, app)
    view.show()
    _load(view, adapter, ids["device"])
    view._tab_changed("terms")
    view.term_filter.set_value("confirmed")
    view._term_filter_changed("confirmed")
    assert {e["kind"] for e in view._term_rows} == {"confirmed"} and len(view._term_rows) == 3
    assert view.basis_combo.isHidden() and view.batch_button.isHidden()
    view._term_filter_changed("pending")
    assert {e["kind"] for e in view._term_rows} == {"pending"} and len(view._term_rows) == 7
    assert not view.basis_combo.isHidden()
    # 来源下拉：选一个来源会重新请求（服务端按来源筛选）。
    view._basis_changed("task")
    assert requested[-1][1] == "task"
    _load(view, adapter, ids["device"], basis="task")
    assert [e["source"] for e in view._term_rows] == ["power outlet", "smart plug"]
    view._term_filter_changed("all")           # 离开「待确认」时来源筛选回到「全部」
    assert view._basis == "all"


def test_accept_uses_the_editable_translation_field(env, app):  # noqa: F811
    adapter, ids, view, _requested = _view(env, app)
    _load(view, adapter, ids["device"])
    view._term_filter_changed("pending")
    got: list[tuple] = []
    view.acceptRequested.connect(lambda item, target: got.append((item["source"], target)))
    view.term_table.selectRow(next(r for r, e in enumerate(view._term_rows) if e["source"] == "hub"))
    assert view.accept_button.text() == "确认" and not view.review_detail.isHidden()
    assert view.term_detail.isHidden()
    view.name_edit.setText("集线盒")
    view.accept_button.click()
    assert got == [("hub", "集线盒")]


def test_confirmed_rows_show_the_term_detail_not_the_review_actions(env, app):  # noqa: F811
    adapter, ids, view, _requested = _view(env, app)
    _load(view, adapter, ids["device"])
    view.term_table.selectRow(next(r for r, e in enumerate(view._term_rows)
                                   if e["source"] == "firmware update"))
    assert view.review_detail.isHidden() and not view.term_detail.isHidden()
    assert view.selected_term()["target"] == "固件更新" and not view.selected_review_item()


def test_conflict_rows_switch_the_primary_action(env, app):  # noqa: F811
    adapter, ids, view, _requested = _view(env, app)
    _load(view, adapter, ids["device"])
    row = next(r for r, e in enumerate(view._term_rows)
               if e["kind"] == "pending" and e["item"]["basis"] == "conflict")
    view.term_table.selectRow(row)
    assert "状态灯" in view.accept_button.text()
    assert view.task_button.text() == "保留原译名"
    assert view.name_edit.isHidden() and view.reject_button.isHidden()


def test_task_term_rows_can_only_be_confirmed_or_rejected(env, app):  # noqa: F811
    adapter, ids, view, _requested = _view(env, app)
    _load(view, adapter, ids["device"])
    view.term_table.selectRow(next(r for r, e in enumerate(view._term_rows)
                                   if e["source"] == "power outlet"))
    assert view.task_button.isHidden() and not view.reject_button.isHidden()
    assert "任务自己术语表" in view.detail_context.text()


def test_unsorted_page_is_a_readonly_summary_with_make_project_buttons(env, app):  # noqa: F811
    adapter, ids, view, _requested = _view(env, app)
    view.select("unsorted")
    _load(view, adapter, "unsorted")
    assert [k for k, _ in view._tab_options(view._detail)] == ["terms", "tm"]
    assert view.menu_labels() == ["导出…"]
    moved: list[str] = []
    view.newFromTaskRequested.connect(moved.append)
    from PySide6.QtWidgets import QPushButton

    buttons = [b for b in view.page_unsorted_terms.findChildren(QPushButton)
               if b.text().startswith("用这个任务新建项目")]
    assert len(buttons) == 3
    buttons[0].click()
    assert len(moved) == 1 and moved[0]
    # 候选并进各任务自己的术语列表，状态是「待确认」；这里唯一的动作是「只用于此任务」。
    decided: list[tuple] = []
    view.decideRequested.connect(lambda item, decision: decided.append((item["source"], decision)))
    keep = [b for b in view.page_unsorted_terms.findChildren(QPushButton) if b.toolTip() == "只用于这个任务"]
    assert len(keep) == 1
    keep[0].click()
    assert decided == [("canary build", "task_only")]


def test_batch_accept_goes_through_a_preview(env, app):  # noqa: F811
    adapter, ids, view, _requested = _view(env, app)
    _load(view, adapter, ids["device"])
    view._term_filter_changed("pending")
    batches: list[list] = []
    view.batchAcceptRequested.connect(batches.append)
    view.batch_button.click()      # 没勾选：依据可靠的（已审校译文 + 任务术语表）一起确认
    assert batches and {i["basis"] for i in batches[0]} == {"reviewed", "task"}
    plan = adapter.preview_accept(ids["device"], batches[0])
    assert plan["add"] and not plan["differs"]
    from folith.qt.project_sheets import BatchAcceptDialog

    dialog = BatchAcceptDialog(plan, "设备说明书项目")
    assert dialog.add_count == len(plan["add"])


def test_move_sheet_new_project_shows_counts_and_builds_the_request(env, app):  # noqa: F811
    from folith.qt.project_sheets import MoveToProjectSheet

    adapter, ids, _view_, _r = _view(env, app)
    sheet = MoveToProjectSheet(["notes"])
    sheet.mode.set_value("new")
    sheet._refresh()
    assert sheet.carry_terms_title.text() == "3 条已锁定的术语，收进项目术语库"
    assert "1 条暂定术语随任务过去" in sheet.carry_terms_hint.text()
    assert "2 条翻译记忆" in sheet.carry_tm_title.text()
    assert sheet.name_edit.text() == "Release notes 4.2"    # 取自文件名（去掉扩展名）
    sheet.name_edit.setText("发布说明")
    sheet.carry_tm.setChecked(False)
    request = sheet.request()
    assert request["new_project"] == {"name": "发布说明"}
    assert request["carry_terms"] is True and request["carry_tm"] is False
    assert sheet.ok_button.text() == "新建并移入"


def test_move_sheet_existing_previews_conflicts_and_direction_mismatch(env, app):  # noqa: F811
    from folith.qt.project_sheets import MoveToProjectSheet

    adapter, ids, _view_, _r = _view(env, app)
    core = env["core"]
    core.set_project_term(ids["device"], "rollback", "回退")
    sheet = MoveToProjectSheet(["notes", "arabic"], project_id=ids["device"])
    preview = sheet._preview
    first, second = preview["reports"]
    assert first["terms_conflicting"] == [{"source": "rollback", "task": "回滚", "project": "回退"}]
    assert second["direction_mismatch"] and second["suggested_project"]["project_id"] == ids["middle"]
    assert sheet.ok_button.text() == "移动 2 个任务"
    # 点「改放进…」切到方向相同的项目：预览随之重算，方向不同的提示消失。
    sheet._pick(ids["middle"])
    assert sheet.target_project() == ids["middle"]
    assert sheet.request()["project_id"] == ids["middle"]


def test_move_sheet_to_unsorted_carries_nothing(env, app):  # noqa: F811
    from folith.qt.project_sheets import MoveToProjectSheet

    adapter, ids, _view_, _r = _view(env, app)
    sheet = MoveToProjectSheet(["manual-ch3"])
    sheet._pick(env["core"].SYSTEM_PROJECT_ID)
    report = sheet._preview["reports"][0]
    assert report["carries_nothing"] and not report["terms_added"]


def test_sidebar_badge_shows_the_total_pending(env, app):  # noqa: F811
    from folith.qt import views

    adapter, ids, _view_, _r = _view(env, app)
    home = views.HomeView()
    home.set_pending_badge(adapter.pending_total())
    assert home.pending_badge.text() == str(adapter.pending_total())
    assert not home.pending_badge.isHidden()
    home.set_pending_badge(0)
    assert home.pending_badge.isHidden()
    assert not hasattr(home, "library_button")


def test_unsorted_hides_the_more_menu_and_the_sidebar_shows_where_you_are(env, app):  # noqa: F811
    from folith.qt import views

    adapter, ids, view, _r = _view(env, app)
    view.show()
    view.select("unsorted")
    _load(view, adapter, "unsorted")
    assert view.more_button.isHidden() and not view.export_button.isHidden()
    view.select(ids["device"])
    _load(view, adapter, ids["device"])
    assert not view.more_button.isHidden()

    home = views.HomeView()
    home.set_projects(adapter.project_options())
    home.group_buttons["delivered"].click()
    home.set_current_nav("projects")
    assert home.manage_projects_button.isChecked()
    assert not home.tasks_button.isChecked() and not home.group_buttons["delivered"].isChecked()
    home.set_current_nav("tasks")        # 回来时还在离开前的那一组
    assert home.group_buttons["delivered"].isChecked() and home.group() == "delivered"


def test_preview_hides_zero_lines_and_says_so_when_every_term_conflicts(env, app):  # noqa: F811
    from PySide6.QtWidgets import QLabel

    from folith.qt.project_sheets import MoveToProjectSheet

    adapter, ids, _v, _r = _view(env, app)
    core = env["core"]
    for source, target in (("rollback", "回退"), ("feature flag", "功能标志"), ("hotfix", "紧急修复")):
        core.set_project_term(ids["device"], source, target)
    sheet = MoveToProjectSheet(["notes"], project_id=ids["device"])
    texts = [label.text() for label in sheet.after_scroll.widget().findChildren(QLabel)]
    assert not any(t.startswith("0 条") for t in texts), texts
    assert any("术语都和项目现有译名不一致" in t for t in texts), texts


def test_count_badge_is_a_small_pill(env, app):  # noqa: F811
    from folith.qt import components

    badge = components.CountBadge("46", "info")
    assert badge.height() == 18 and badge.width() < 40


def test_conflict_row_keeps_the_real_occurrence_count(env, app):  # noqa: F811
    adapter, ids, view, _r = _view(env, app)
    env["core"].promote_term_to_project("manual-ch3", "status light")   # 登记成待决冲突
    _load(view, adapter, ids["device"])
    row = next(i for i in view._review_items if i["basis"] == "conflict")
    assert row["kind"] == "conflict"
    assert row["source"] == "status light" and row["hits"] == 3
    assert view.term_table.item(next(r for r, e in enumerate(view._term_rows)
                                     if e.get("item") is row), 5).text() == "3"


def test_translation_memory_table_has_equal_text_columns_and_no_empty_column(env, app):  # noqa: F811
    from PySide6.QtWidgets import QHeaderView

    adapter, ids, view, _r = _view(env, app)
    core = env["core"]
    tm = {}
    core.tm_put(tm, "Hello.", "你好。", "简体中文")
    core.save_tm(tm, ids["device"])
    _load(view, adapter, ids["device"])
    assert view.tm_table.columnCount() == 3
    header = view.tm_table.horizontalHeader()
    assert header.sectionResizeMode(0) == header.sectionResizeMode(1) == QHeaderView.ResizeMode.Stretch


def test_more_menu_marks_delete_as_danger_and_it_is_activatable(env, app):  # noqa: F811
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    from folith.qt.projects_view import _DangerAction

    adapter, ids, view, _r = _view(env, app)
    _load(view, adapter, ids["device"])
    view._open_more()
    danger = [a for a in view._menu.actions() if isinstance(a, _DangerAction)]
    assert len(danger) == 1 and danger[0].text() == "删除项目…"
    fired = []
    danger[0].triggered.connect(lambda *_: fired.append(1))
    QTest.keyClick(danger[0]._label, Qt.Key.Key_Return)
    assert fired == [1]


def _visible_bars(sheet):
    from PySide6.QtWidgets import QScrollBar

    return [b for b in sheet.findChildren(QScrollBar) if b.isVisible()]


def test_move_preview_has_no_scrollbar_anywhere_when_content_fits(env, app):  # noqa: F811
    from folith.qt.project_sheets import MoveToProjectSheet

    adapter, ids, _v, _r = _view(env, app)
    core = env["core"]
    # 最拥挤的一页：全部冲突表 + 方向不同说明 + 两个任务。
    for source, target in (("rollback", "回退"), ("feature flag", "功能标志"), ("hotfix", "紧急修复")):
        core.set_project_term(ids["device"], source, target)
    sheet = MoveToProjectSheet(["notes", "arabic"], project_id=ids["device"])
    sheet.show()
    app.processEvents()
    assert _visible_bars(sheet) == []
    scroll = sheet.after_scroll
    # 内容放得下：卡片底部不留大片空白（内边距 + 几像素以内）。
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QWidget

    holder = scroll.widget()
    bottoms = [c.mapTo(holder, QPoint(0, c.height())).y()
               for c in holder.findChildren(QWidget) if c.isVisible()]
    assert scroll.height() - max(bottoms) <= 16, (scroll.height(), max(bottoms))


def test_move_preview_scrolls_when_many_tasks_overflow(env, app):  # noqa: F811
    from tests.project_language_fixture import add_job
    from folith.qt.project_sheets import MoveToProjectSheet

    adapter, ids, _v, _r = _view(env, app)
    core = env["core"]
    for n in range(10):
        add_job(core, f"extra-{n}", f"附加任务 {n}.docx", project_id=None,
                terms=[{"source": f"term{n}", "target": f"术语{n}", "preferred": f"术语{n}",
                        "status": "locked", "behavior": "translate"}])
    sheet = MoveToProjectSheet(["notes"] + [f"extra-{n}" for n in range(10)],
                               project_id=ids["device"])
    sheet.show()
    for _ in range(5):
        app.processEvents()
    bar = sheet.after_scroll.verticalScrollBar()
    assert bar.isVisible() and bar.maximum() > 0
    assert sheet.after_scroll.height() == sheet.PREVIEW_MAX


def test_conflict_strip_is_amber_with_the_button_inside(env, app):  # noqa: F811
    from PySide6.QtWidgets import QPushButton

    adapter, ids, view, _r = _view(env, app)
    _load(view, adapter, ids["device"])
    strip = view._notice_row("x", "逐条处理", lambda: None, "warn")
    button = strip.findChild(QPushButton)
    assert button is not None and button.text() == "逐条处理"


LONG_NAME = "2 Part3提取自The Sensorium Of The Drone And Communities (Kathrin Maurer).pdf"


def test_detail_never_scrolls_horizontally_at_narrow_width_with_a_long_task_name(env, app):  # noqa: F811
    from PySide6.QtWidgets import QScrollArea

    from tests.project_language_fixture import add_job

    adapter, core = env["adapter"], env["core"]
    ids = build(core)
    add_job(core, "long-name", LONG_NAME, project_id=ids["device"],
            terms=[{"source": "drone", "target": "无人机", "preferred": "无人机",
                    "status": "locked", "behavior": "translate"}])
    add_job(core, "long-unsorted", LONG_NAME, project_id=None)
    from folith.qt.projects_view import ProjectsView

    for width in (1000, 1280):
        view = ProjectsView(margins=(20, 12, 20, 12))
        view.resize(width - 220, 600)  # 窗口去掉侧栏后的页面宽度
        view.show()
        view.apply_overview(adapter.projects_overview())
        for key in (ids["device"], "unsorted"):
            _load(view, adapter, key)
            for tab in ("overview", "terms", "tm"):
                view.tab_bar.set_value(tab)
                view._tab_changed(tab)
                if tab == "terms":
                    view._term_filter_changed("pending" if key != "unsorted" else "all")
                app.processEvents()
                for area in view.findChildren(QScrollArea):
                    if area.isVisible():
                        bar = area.horizontalScrollBar()
                        assert not bar.isVisible() and bar.maximum() == 0, (width, key, tab)
        _load(view, adapter, ids["device"])
        view.tab_bar.set_value("overview")
        view._tab_changed("overview")
        app.processEvents()
        columns = view.stat_grid.columns()
        if width >= 1280:
            assert columns == 4 and view.card_grid.columns() == 2
        if width <= 1000:
            assert columns in (2, 1) and view.card_grid.columns() == 1
        view.close()



def test_pending_view_shows_at_least_six_rows_at_1000x600(env, app):  # noqa: F811
    from folith.qt.projects_view import ProjectsView

    adapter, core = env["adapter"], env["core"]
    ids = build(core)
    view = ProjectsView(margins=(8, 12, 12, 12))
    view.setFixedSize(1000 - 240, 555)      # 窗口 1000×600 里页面卡片的实际高度（去掉菜单栏与外壳间隙）
    view.show()
    view.apply_overview(adapter.projects_overview())
    _load(view, adapter, ids["device"])
    view.tab_bar.set_value("terms")
    view._tab_changed("terms")
    view._term_filter_changed("pending")
    view.term_table.selectRow(0)
    app.processEvents()
    table = view.term_table
    visible_rows = table.viewport().height() // table.verticalHeader().defaultSectionSize()
    assert visible_rows >= 6, (visible_rows, table.viewport().height())
    # 提示行不常驻（已有已锁定术语时只是筛选条上的提示）；详情的动作在窄页上最多两行。
    assert view.term_note.isHidden() and view.term_filter.toolTip()
    assert view.review_actions.rowCount() == 1
    view.close()


def test_unsorted_cards_use_confirmed_pending_chips_and_one_column_layout(env, app):  # noqa: F811
    from PySide6.QtWidgets import QLabel

    from tests.project_language_fixture import add_job
    from folith.qt.projects_view import ProjectsView

    adapter, core = env["adapter"], env["core"]
    build(core)
    add_job(core, "long-unsorted", LONG_NAME, project_id=None)
    view = ProjectsView(margins=(8, 12, 12, 12))
    view.resize(900, 700)
    view.show()
    view.apply_overview(adapter.projects_overview())
    view.select("unsorted")
    _load(view, adapter, "unsorted")
    for _ in range(8):          # 卡片分批补上
        app.processEvents()
    texts = {label.text() for label in view.page_unsorted_terms.findChildren(QLabel)}
    assert {"已锁定", "待确认"} <= texts and not texts & {"已确认", "暂定"}
    assert any("条已锁定" in t for t in texts) and not any("条已确认" in t for t in texts)
    # 同一页上各卡片的「译名」列起点一致（固定的列布局）。
    xs = {label.mapTo(view.page_unsorted_terms.widget(), label.rect().topLeft()).x()
          for label in view.page_unsorted_terms.findChildren(QLabel) if label.text() == "译名"}
    assert len(xs) == 1, xs
    view.close()


def test_unsorted_detail_fits_the_viewport_at_1000x600_with_a_long_file_name(env, app):  # noqa: F811
    from PySide6.QtWidgets import QLabel, QScrollArea, QWidget

    from tests.project_language_fixture import add_job
    from folith.qt.projects_view import ProjectsView

    adapter, core = env["adapter"], env["core"]
    build(core)
    add_job(core, "long-unsorted", LONG_NAME, project_id=None,
            candidates=[], terms=[{"source": "sensorium", "target": "感官系统", "preferred": "感官系统",
                                   "status": "provisional", "behavior": "translate"}])
    for width in (900, 1000 - 240 + 0, 1280 - 240):
        view = ProjectsView(margins=(8, 12, 12, 12))
        view.setFixedSize(max(width, 760), 555)
        view.show()
        view.apply_overview(adapter.projects_overview())
        view.select("unsorted")
        _load(view, adapter, "unsorted")
        app.processEvents()
        scroll = view.page_unsorted_terms
        assert isinstance(scroll, QScrollArea)
        viewport = scroll.viewport()
        assert scroll.widget().width() <= viewport.width()
        assert not scroll.horizontalScrollBar().isVisible()
        for child in scroll.widget().findChildren(QWidget):
            if child.isVisible():
                right = child.mapTo(viewport, child.rect().topRight()).x()
                assert right <= viewport.width() + 1, (type(child).__name__, right, viewport.width())
        sources = [l for l in scroll.widget().findChildren(QLabel) if l.text() == "rollback"]
        assert sources and sources[0].width() >= 120, sources[0].width()
        view.close()


def test_a_long_term_list_fills_in_batches_and_the_selected_row_is_ready(env, app):  # noqa: F811
    from folith.qt.projects_view import ProjectsView

    adapter, ids, view, _r = _view(env, app)
    detail = adapter.project_detail(ids["device"])
    base = detail["review"]["items"][0]
    items = [{**base, "source": f"term {n:03d}", "target": f"术语{n}", "members": [], "variants": []}
             for n in range(250)]
    detail["review"] = {**detail["review"], "items": items, "total": 250}
    detail["term_counts"] = {"confirmed": 3, "pending": 250, "all": 253}
    view.apply_detail(detail)
    table = view.term_table
    filled = sum(1 for r in range(table.rowCount()) if table.item(r, 1) is not None)
    assert 0 < filled < table.rowCount()           # 先只建能看到的那一批
    assert table.item(table.currentRow(), 1) is not None
    for _ in range(20):
        app.processEvents()
    assert all(table.item(r, 1) is not None for r in range(table.rowCount()))
    # 切换时没补完的批次作废，不会写进新内容。
    view.apply_detail(detail)
    view._fill_token += 1
    view.flush_rows()
    assert all(table.item(r, 1) is not None for r in range(table.rowCount()))


def test_switching_back_to_a_seen_project_shows_it_before_the_background_read(env, app):  # noqa: F811
    adapter, ids, view, requested = _view(env, app)
    _load(view, adapter, ids["device"])
    view.select(ids["annual"])
    _load(view, adapter, ids["annual"])
    requested.clear()
    view.select(ids["device"])
    assert view.title.text() == "设备说明书项目"      # 立刻显示上次的内容
    assert requested and requested[-1][0] == ids["device"]   # 同时请求后台刷新


def test_task_rows_have_a_menu_with_open_move_and_delete(env, app):  # noqa: F811
    from tests.project_language_fixture import add_job

    adapter, core = env["adapter"], env["core"]
    ids = build(core)
    add_job(core, "menu-task", "menu.docx", project_id=ids["device"])
    from folith.qt.projects_view import ProjectsView

    view = ProjectsView()
    view.resize(1200, 760)
    view.show()
    view.apply_overview(adapter.projects_overview())
    _load(view, adapter, ids["device"])
    app.processEvents()
    seen: dict[str, list] = {"open": [], "move": [], "delete": []}
    view.openJobRequested.connect(lambda job, _i: seen["open"].append(job))
    view.moveRequested.connect(lambda jobs: seen["move"].append(jobs))
    view.deleteJobsRequested.connect(lambda jobs: seen["delete"].append(jobs))

    # F19：行内「更多」现在是全局方形图标按钮（#iconButton），不再是没样式的原生
    # QToolButton；用动态属性标记它，测试仍按"任务行里的更多"精确定位。
    buttons = [b for b in view.findChildren(QPushButton) if b.property("taskRowMore")]
    assert buttons, "每个任务行都应有「更多」按钮"
    jobs = [t["job_id"] for t in view._detail["tasks"]]
    assert len(buttons) == len(jobs)

    menu = view.task_menu(jobs[0])
    labels = [a.text() for a in menu.actions() if not a.isSeparator()]
    assert labels == ["打开", "移到项目…", "删除…"]
    for action in [a for a in menu.actions() if not a.isSeparator()]:
        action.trigger()
    assert seen == {"open": [jobs[0]], "move": [[jobs[0]]], "delete": [[jobs[0]]]}


def test_project_rows_keep_one_selected_and_support_keyboard(env, app):  # noqa: F811
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    _, ids, view, requests = _view(env, app)
    view.show()
    app.processEvents()
    try:
        group = view._nav_group
        old = group.checkedButton()
        assert old.key == ids["device"] and old.marker.isVisible()
        first = view.unsorted_slot.itemAt(0).widget()
        QTest.mouseClick(first, Qt.MouseButton.LeftButton)
        assert view.selected_key() == "unsorted" and first.marker.isVisible()
        assert not old.isChecked() and old.marker.isHidden()
        first.setFocus()
        QTest.keyClick(first, Qt.Key.Key_Down)
        current = group.checkedButton()
        assert current is not first and current.hasFocus()
        assert requests[-1][0] == current.key == view.selected_key()
        assert [row for row in group.buttons() if row.marker.isVisible()] == [current]
        QTest.keyClick(current, Qt.Key.Key_Space)
        assert current.isChecked()
        view.search.setText("no-matching-project")
        assert current.isHidden() and group.checkedButton() is None
        view.search.clear()
        assert group.checkedButton().key == view.selected_key()
    finally:
        view.close()


def test_long_project_name_keeps_actions_and_full_name_accessible(env, app):  # noqa: F811
    adapter, ids, view, _ = _view(env, app)
    view.resize(980, 650)
    name = "2026 年度 <b>技术文档</b> 版本 " * 9
    data = adapter.projects_overview()
    project = next(p for p in data["projects"] if p["project_id"] == ids["device"])
    project["name"] = name
    view.apply_overview(data)
    detail = adapter.project_detail(ids["device"])
    detail["project"]["name"] = name
    view.apply_detail(detail)
    view.show()
    app.processEvents()
    try:
        row = view._nav_group.checkedButton()
        assert row.accessibleName() == row.title.fullText() == name
        assert row.title.text() != name and row.title.width() > 0
        assert view.title.toolTip() == name
        assert view.title.width() > 0 and view.title.text() != name
        assert view.content.rect().contains(view.more_button.geometry())
    finally:
        view.close()


def test_many_projects_scroll_without_clipping_names_or_losing_selection(app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    from folith.qt.projects_view import ProjectsView

    view = ProjectsView()
    view.resize(980, 530)
    projects = [
        {"project_id": str(i), "name": f"技术专著本地化 · 第六章修订版 {i:02d}",
         "direction_label": "英 → 中", "pending": 23 if i == 14 else 0, "job_count": i + 1}
        for i in range(15)
    ]
    view.apply_overview({"projects": projects, "unsorted": {"job_count": 1}})
    app.processEvents()  # 项目页尚未打开时就收到列表。
    view.show()
    app.processEvents()
    try:
        group = view._nav_group
        current = group.checkedButton()
        assert current.title.text().endswith("14")
        assert current.visibleRegion().boundingRect() == current.rect()
        assert current.height() >= current.layout().minimumSize().height()
        current.setFocus()
        for _ in range(10):
            QTest.keyClick(group.checkedButton(), Qt.Key.Key_Up)
            app.processEvents()
        current = group.checkedButton()
        assert current.key == view.selected_key() == "4"
        assert current.visibleRegion().boundingRect() == current.rect()
        assert current.title.text().endswith("04")
    finally:
        view.close()
