"""首页视图切换（表格 / 卡片）与项目对话框的界面用例。

卡片视图是"按项目分组浏览任务"的那一屏（旧 Web 界面首页的形态）。这里钉住三件事：

* 两种视图共用**同一份选中状态**：点卡片等于选中表格行，底部动作因此语义一致；
* 卡片按项目分组，未归属的任务有明确分组，空列表仍然走空状态；
* 列数随宽度变化（窄窗口不允许把卡片挤成一条）。

项目对话框侧只验证"外观积木确实换成了统一的一套"：行委托、图标、以及移动项目对话框里
那个复选框必须是带自绘对勾的 `style.CheckBox`。
"""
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

from PySide6.QtCore import QPoint, Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from folith.qt import adapter, style, views  # noqa: E402


@pytest.fixture(scope="module")
def app():
    instance = QApplication.instance() or QApplication([])
    style.set_current_theme("light")
    style.apply_theme(instance, "light")
    yield instance


def _job(job_id: str, filename: str, project_id: str | None = None,
         *, status: str = "待处理", segments: int = 2, active: bool = False) -> adapter.JobRow:
    return adapter.JobRow(
        job_id=job_id, filename=filename, project_id=project_id,
        target_lang="简体中文", status_label=status, progress_label="",
        runtime_status="running" if active else "idle",
        segment_count=segments, updated_at="2026-10-05T19:40:00",
        active=active)


ROWS = [
    _job("j1", "ecology-notes.docx", "p1"),
    _job("j2", "manual-ch1.docx", "p2"),
    _job("j3", "manual-ch2.docx", "p2"),
    _job("j4", "unfiled-draft.docx", None),
]
PROJECTS = [
    {"project_id": "p1", "name": "生态恢复研究", "job_count": 1},
    {"project_id": "p2", "name": "产品手册本地化", "job_count": 2},
    {"project_id": "", "name": "未分类", "job_count": 1, "is_system": True},
]


@pytest.fixture()
def home(app):
    view = views.HomeView()
    view.resize(1400, 900)
    view.set_projects(PROJECTS)
    view.set_rows(ROWS)
    yield view
    view.deleteLater()


def _headings(home) -> list[str]:
    return [label.text() for label in home.card_page.findChildren(views.QLabel)
            if label.objectName() == "groupHeading"]


def test_card_view_is_the_default_and_the_table_is_one_click_away(home):
    # Golden Gate 版式：任务库默认是缩略图卡片，表格留给"几十个任务横着扫"。
    assert home.view_switch.value() == "cards"
    assert home.stack.currentWidget() is home.card_scroll
    home.set_view_mode("table")
    assert home.view_switch.value() == "table"
    assert home.stack.currentWidget() is home.table


def test_cards_are_grouped_by_project(home):
    home.set_view_mode("cards")
    assert sorted(_headings(home)) == sorted(["产品手册本地化", "未归属项目", "生态恢复研究"])
    assert len(home._cards) == len(ROWS)
    # 分组标题带任务数，未归属的任务单独成组。
    assert home._project_label("") == "未归属项目"
    assert home._project_label("p1") == "生态恢复研究"


def test_clicking_a_card_selects_the_same_table_row(home):
    home.set_view_mode("cards")
    home._cards["j3"].clicked.emit("j3")
    assert home.selected_job_id() == "j3"
    assert home.open_button.isEnabled() is True
    assert home._cards["j3"].property("selected") == "true"
    assert home._cards["j1"].property("selected") == "false"


def test_table_selection_updates_cards(home):
    home.set_view_mode("cards")
    home.table.clearSelection()
    for row in range(home.table.rowCount()):
        item = home.table.item(row, 0)
        if str(item.data(views.Qt.ItemDataRole.UserRole)) == "j2":
            item.setSelected(True)
    assert home._cards["j2"].property("selected") == "true"
    assert home._cards["j1"].property("selected") == "false"


def test_double_clicking_a_card_opens_that_task(home):
    opened: list[str] = []
    home.openRequested.connect(opened.append)
    home.set_view_mode("cards")
    home._cards["j4"].activated.emit("j4")
    assert opened == ["j4"]
    assert home.selected_job_id() == "j4"


def test_empty_list_shows_the_empty_state_in_both_views(home):
    home.set_rows([])
    assert home.stack.currentWidget() is home.empty_page
    home.set_view_mode("cards")
    assert home.stack.currentWidget() is home.empty_page
    home.set_view_mode("table")
    assert home.stack.currentWidget() is home.empty_page


def test_column_count_follows_the_window_width(home):
    # 卡片 180–236px 宽（更紧凑的外框，见 _TaskCard.MAX_WIDTH），列数 = 主区能放下几张。
    home.resize(1400, 900)
    assert home._card_columns() == 5
    home.resize(1000, 900)
    assert home._card_columns() == 3
    home.resize(700, 900)
    assert home._card_columns() == 1


def test_card_grid_is_rebuilt_without_ghost_widgets(home):
    home.set_view_mode("cards")
    first = home._cards["j1"]
    # 过滤到只剩一个项目：旧卡片必须**立刻**离开界面，而不是等 deleteLater 才消失。
    home.project_filter.setCurrentIndex(
        home.project_filter.findData("p2"))
    assert len(home._cards) == 2
    remaining = home.card_page.findChildren(views._TaskCard)
    assert len(remaining) == 2
    assert first not in remaining


# ------------------------------------------------------------ 首页搜索 -------

def test_home_search_filters_by_name_status_and_project(app):
    home = views.HomeView()
    home.resize(1400, 900)
    home.set_projects(PROJECTS)
    home.set_rows([
        _job("a1", "Skopos theory.pdf", "p1", status="已完成"),
        _job("b2", "Annual report.docx", "p2", status="待审校"),
        _job("c3", "论文初稿.docx", None, status="已完成"),
    ])
    try:
        assert home.table.rowCount() == 3
        home.search_edit.setText("skopos")
        assert home.table.rowCount() == 1
        assert home.table.item(0, 0).data(Qt.ItemDataRole.UserRole) == "a1"
        home.search_edit.setText("已完成")
        assert home.table.rowCount() == 2
        home.search_edit.setText("已完成 论文")
        assert home.table.rowCount() == 1, "多个词必须同时命中"
        home.search_edit.setText("产品手册")      # 项目名也能搜
        assert home.table.rowCount() == 1
        home.search_edit.setText("没有这个")
        assert home.table.rowCount() == 0
        home.search_edit.clear()
        assert home.table.rowCount() == 3
    finally:
        home.deleteLater()


# ------------------------------------------------------------ 首页排序 -------

def test_home_sort_orders_rows_and_keeps_running_tasks_first(app):
    def row(job_id, name, updated, status="已完成", active=False):
        item = _job(job_id, name, status=status, active=active)
        return adapter.JobRow(**{**item.__dict__, "updated_at": updated})

    home = views.HomeView()
    home.set_projects(PROJECTS)
    home.set_rows([row("a", "beta.docx", "2026-10-01"), row("b", "alpha.docx", "2026-10-03"),
                   row("c", "gamma.docx", "2026-09-01", status="运行中", active=True)])
    try:
        def order():
            return [home.table.item(r, 0).data(Qt.ItemDataRole.UserRole)
                    for r in range(home.table.rowCount())]
        assert order() == ["c", "b", "a"], "默认最近更新在前，运行中置顶"
        home.sort_box.setCurrentIndex(home.sort_box.findData("oldest"))
        assert order() == ["c", "a", "b"]
        home.sort_box.setCurrentIndex(home.sort_box.findData("name"))
        assert order() == ["c", "b", "a"]
        home.search_edit.setText("docx")
        assert order() == ["c", "b", "a"], "排序与搜索可以叠加"
    finally:
        home.deleteLater()


def test_cards_are_keyboard_operable(app, home):
    """默认视图是卡片：Tab 聚焦即选中，方向键换卡，回车打开。"""
    from PySide6.QtTest import QTest

    home.show()
    home.set_view_mode("cards")
    app.processEvents()
    opened: list[str] = []
    home.openRequested.connect(opened.append)
    order = list(home._cards)
    first = home._cards[order[0]]
    assert first.focusPolicy() == Qt.FocusPolicy.StrongFocus
    first.setFocus()
    app.processEvents()
    assert home.selected_job_id() == order[0]
    assert home.open_button.isEnabled()
    QTest.keyClick(first, Qt.Key.Key_Right)
    app.processEvents()
    second = home._cards[order[1]]
    if second.hasFocus():       # 离屏平台上焦点可能不落到窗口里：只在落到时校验选中
        assert home.selected_job_id() == order[1]
    QTest.keyClick(home._cards[order[0]], Qt.Key.Key_Return)
    assert opened and opened[-1] == order[0]
    home.hide()


def test_repeated_refresh_reuses_cards_and_does_not_grow_senders(app):
    """#654: refreshing the same list must not rebuild cards or accumulate senders."""
    import gc
    import types

    home = views.HomeView()
    try:
        rows = list(ROWS)
        home.set_rows(rows)
        first_cards = dict(home._cards)
        first_children = len(home.findChildren(object))
        first_senders = [obj for obj in gc.get_objects()
                         if isinstance(obj, types.MethodType) and obj.__self__ is home]

        for _ in range(10):
            home.set_rows(list(rows))

        assert set(home._cards) == set(first_cards)
        for job_id, card in first_cards.items():
            assert home._cards[job_id] is card, "an unchanged card must be reused"
        assert len(home.findChildren(object)) == first_children, \
            "refreshing the same list must not add widgets"
        senders = [obj for obj in gc.get_objects()
                   if isinstance(obj, types.MethodType) and obj.__self__ is home]
        assert len(senders) <= len(first_senders) + 2, \
            "repeated refreshes must not retain a new bound method per card"
    finally:
        home.deleteLater()


def test_a_changed_row_replaces_only_its_card(app):
    """A summary change rebuilds that card; the others stay untouched."""
    home = views.HomeView()
    try:
        rows = list(ROWS)
        home.set_rows(rows)
        before = dict(home._cards)
        changed = _job("j2", "manual-ch1.docx", "p2", status="已交付", segments=9)
        home.set_rows([rows[0], changed, rows[2], rows[3]])
        assert home._cards["j1"] is before["j1"]
        assert home._cards["j3"] is before["j3"]
        assert home._cards["j2"] is not before["j2"], "the changed row gets a new card"
        assert home._cards["j2"].job_id == "j2"
    finally:
        home.deleteLater()


def _many_rows(count: int, project_id: str = "p1") -> list[adapter.JobRow]:
    return [_job(f"many-{index}", f"task-{index}.docx", project_id) for index in range(count)]


def test_card_page_materializes_only_the_visible_rows(app):
    """#654: the card page holds cards for the viewport (plus a screen), not all tasks."""
    home = views.HomeView()
    try:
        home.resize(1100, 700)
        home.set_rows(_many_rows(120))
        home.show()
        app.processEvents()
        home._materialize_cards()
        assert 0 < len(home._cards) < 120, "far-off cards must stay unmaterialized"
        assert len(home._card_slots) == 120, "every task still gets a placeholder slot"

        # Scrolling to the end materializes the last task (and releases the first ones).
        bar = home.card_scroll.verticalScrollBar()
        bar.setValue(bar.maximum())
        app.processEvents()
        home._materialize_cards()
        assert "many-119" in home._cards, "the last task is reachable by scrolling"

        # A hidden page releases its cards: that is what keeps the endurance run flat.
        home.hide()
        app.processEvents()
        home._materialize_cards()
        assert home._cards == {}
    finally:
        home.deleteLater()


def test_card_page_hidden_releases_cards_and_show_restores_them(app):
    home = views.HomeView()
    try:
        home.resize(1100, 700)
        home.set_rows(_many_rows(120))
        home.show()
        app.processEvents()
        home._materialize_cards()
        materialized = len(home._cards)
        assert materialized > 0
        home.hide()
        app.processEvents()
        home._materialize_cards()
        assert home._cards == {}
        home.show()
        app.processEvents()
        home._materialize_cards()
        assert len(home._cards) > 0
    finally:
        home.deleteLater()


def test_materialized_cards_request_their_cover_preview(app, monkeypatch):
    """#654/CX-68: deferring construction must not drop the cover preview request."""
    requested: list[str] = []
    original = views.HomeView._request_preview

    def spy(self, job_id, filename, paper):  # noqa: ANN001 - test double
        requested.append(job_id)
        return original(self, job_id, filename, paper)

    monkeypatch.setattr(views.HomeView, "_request_preview", spy)
    home = views.HomeView()
    try:
        home.resize(1100, 700)
        home.set_rows(_many_rows(60))
        home.show()
        app.processEvents()
        home._materialize_cards()
        assert requested, "a materialized card must ask for its cover preview"
        assert set(home._cards) <= set(requested), "every shown card asked for a preview"
    finally:
        home.deleteLater()


def test_tile_height_covers_cards_with_a_progress_bar(app):
    """#654/CX-68: a progress row is taller; the slot height must fit the tallest."""
    with_progress = _job("progress-1", "progress.docx", "p1", active=True)
    with_progress.progress_percent = 42
    without = _job("plain-1", "plain.docx", "p1")
    home = views.HomeView()
    try:
        height_mixed = home._card_tile_height([without, with_progress], 200)
        height_plain = home._card_tile_height([without], 200)
        assert height_mixed > height_plain, "progress-bar cards need the taller slot"
        home.resize(1100, 700)
        home.set_rows([without, with_progress])
        slot = home._card_slots["progress-1"]["container"]
        expected = home._card_tile_height([without, with_progress], slot.width())
        assert slot.height() == expected
    finally:
        home.deleteLater()


def test_theme_change_rebuilds_materialized_cards(app):
    """#654/CX-68: card tint is baked in, so a theme switch must not reuse cards."""
    home = views.HomeView()
    try:
        home.set_rows(list(ROWS))
        before = dict(home._cards)
        original = views.current_theme()
        try:
            style.set_current_theme("dark" if original != "dark" else "light")
            home.set_rows(list(ROWS))
        finally:
            style.set_current_theme(original)
        assert home._cards["j1"] is not before["j1"], "a theme change rebuilds the card"
    finally:
        style.set_current_theme("light")
        home.deleteLater()


def _library_rows(count_per_project: int) -> tuple[list[adapter.JobRow], list[dict]]:
    """两个项目、各 ``count_per_project`` 个任务（CX-126 的多分组规模）。"""
    rows = [_job(f"p1-{index:03d}", f"one-{index:03d}.docx", "p1")
            for index in range(count_per_project)]
    rows += [_job(f"p2-{index:03d}", f"two-{index:03d}.docx", "p2")
             for index in range(count_per_project)]
    projects = [
        {"project_id": "p1", "name": "生态恢复研究", "job_count": count_per_project},
        {"project_id": "p2", "name": "产品手册本地化", "job_count": count_per_project},
    ]
    return rows, projects


def test_multi_project_library_places_the_second_group_where_it_is_drawn(app):
    """CX-126：每组的预计几何只结算一次，第二组不能偏出两万像素。

    卡片视口判断用的是记录下来的预计顶部；这里用真实布局（容器的实际 y）核对：
    预计值必须与容器落点一致，且滚到第二组中段时视口内的卡片都要物化。
    """
    from PySide6.QtCore import QPoint

    home = views.HomeView()
    try:
        home.show()
        for width in range(900, 1400, 40):      # 三列（CX-126 的离屏用例）
            home.resize(width, 900)
            app.processEvents()
            if home._card_columns() == 3:
                break
        assert home._card_columns() == 3, "离屏窗口没有排成三列"

        rows, projects = _library_rows(150)
        home.set_projects(projects)
        home.set_rows(rows)
        for _ in range(10):
            app.processEvents()

        worst = 0
        for slot in home._card_slots.values():
            real = slot["container"].mapTo(home.card_page, QPoint(0, 0)).y()
            worst = max(worst, abs(slot["top"] - real))
        assert worst <= 2, f"预计卡片顶部与真实布局相差 {worst} px"

        scroll = home.card_scroll.verticalScrollBar()
        scroll.setValue(int(home._card_slots["p2-075"]["top"]))
        for _ in range(10):
            app.processEvents()
        assert scroll.value() > 0, "应当已经滚到第二组"
        top, height = scroll.value(), home.card_scroll.viewport().height()
        shown = {job_id for job_id, slot in home._card_slots.items()
                 if slot["top"] + slot["height"] > top and slot["top"] < top + height}
        assert shown, "视口里应当有卡片"
        missing = sorted(shown - set(home._cards))
        assert not missing, f"第二组视口内的卡片没有物化：{missing}"
    finally:
        home.deleteLater()


def test_complete_translation_does_not_imply_delivery(home, app):
    row = _job("pending", "pending.docx", status="待审校")
    row.progress_percent = 100
    home.set_rows([row])
    assert home.continue_stage.text() == "待审校"
    assert home.continue_button.text() == "继续审校"
    assert home.continue_button.property("nextTarget") == "review"


def test_small_projects_share_a_row_when_space_permits(home, app):
    home.set_rows(ROWS[:3])
    home.show()
    app.processEvents()
    first, second = (home._cards[key].mapTo(home.card_page, QPoint(0, 0))
                     for key in ("j1", "j2"))
    assert first.y() == second.y() and first.x() != second.x()
    home.resize(900, 700)
    app.processEvents()
    assert home._cards["j1"].mapTo(home.card_page, QPoint()).y() != (
        home._cards["j2"].mapTo(home.card_page, QPoint()).y())
    home.close()


def test_cover_grid_aligns_paper_and_import_with_mixed_progress(home, app):
    rows = [_job("a", "a.docx", "p1"), _job("b", "b.docx", "p2"),
            _job("c", "c.docx", "p2")]
    rows[0].progress_percent = rows[1].progress_percent = 100
    home.set_rows(rows)
    home.show()
    for width in (1440, 1280):
        home.resize(width, 900)
        app.processEvents()
        cards = list(home._cards.values())
        assert any(c.progress is None for c in cards) and any(c.progress for c in cards)
        tiles = [c.paper for c in cards] + [home.drop_tile]
        assert len({tile.mapTo(home.card_page, QPoint()).y() for tile in tiles}) == 1
        assert all(tile.size() == tiles[0].size() for tile in tiles)
        assert len({c.title.mapTo(home.card_page, QPoint()).y() for c in cards}) == 1
        for heading in home.card_page.findChildren(views.QLabel, "groupHeading"):
            assert heading.text() == heading.fullText()
            assert heading.width() <= heading.fontMetrics().horizontalAdvance(heading.text()) + 4
    home.close()
