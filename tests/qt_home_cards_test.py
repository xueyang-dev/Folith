"""首页视图切换（表格 / 卡片）与项目对话框的界面用例。

这里钉住三件事：

* 两种视图共用**同一份选中状态**：点卡片等于选中表格行，操作因此语义一致；
* 所有任务排成一张连续的网格，按项目看用筛选，空列表仍然走空状态；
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

from folith.qt import adapter, library_view, style, views  # noqa: E402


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


def _place(home, job_id: str) -> tuple[int, int]:
    """这本书的封面在网格里的位置。"""
    point = home._cards[job_id].paper.mapTo(home.card_page, QPoint(0, 0))
    return point.x(), point.y()


def test_card_view_is_the_default_and_the_table_is_one_click_away(home):
    # Golden Gate 版式：任务库默认是缩略图卡片，表格留给"几十个任务横着扫"。
    assert home.view_switch.value() == "cards"
    assert home.stack.currentWidget() is home.card_scroll
    home.set_view_mode("table")
    assert home.view_switch.value() == "table"
    assert home.stack.currentWidget() is home.table_page


def test_cards_are_one_grid_and_projects_are_a_filter(home):
    """定稿没有项目分组：一张连续的网格，顺序就是列表顺序；按项目看走筛选。"""
    home.set_view_mode("cards")
    assert len(home._cards) == len(ROWS)
    order = [row.job_id for row in home._visible_rows()]
    assert sorted(order, key=lambda job_id: _place(home, job_id)[::-1]) == order
    names = [home.project_filter.itemText(index) for index in range(home.project_filter.count())]
    assert names == ["全部项目", "生态恢复研究", "产品手册本地化", "未分类"]
    home.project_filter.setCurrentIndex(home.project_filter.findData("p2"))
    assert set(home._cards) == {"j2", "j3"}


def test_clicking_a_card_selects_the_same_table_row(home):
    home.set_view_mode("cards")
    home._cards["j3"].clicked.emit("j3", Qt.KeyboardModifier.NoModifier)
    assert home.selected_job_ids() == ["j3"]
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
    assert home.stack.currentWidget() is home.empty_state
    home.set_view_mode("cards")
    assert home.stack.currentWidget() is home.empty_state
    home.set_view_mode("table")
    assert home.stack.currentWidget() is home.empty_state


def test_column_count_follows_the_window_width(home):
    # 封面至少 COVER_MIN 宽，列数 = 主区能放下几本；余下的宽度分给每本，整排铺满两条线。
    for width, columns in ((1400, 6), (1000, 4), (700, 2)):
        home.resize(width, 900)
        home._layout_cards()
        assert home._columns == columns
        assert home._cover_width >= home.COVER_MIN
        used = columns * home._cover_width + (columns - 1) * library_view.GUTTER
        room = home._content_width() - 2 * library_view.MARGIN
        assert 0 <= room - used < columns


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


def test_a_changed_row_updates_only_its_card(app, monkeypatch):
    """A summary change redraws that card in place (focus and hover survive); others stay put."""
    home = views.HomeView()
    try:
        rows = list(ROWS)
        home.set_rows(rows)
        before = dict(home._cards)
        redrawn: list[str] = []
        original = views._TaskCard.set_row

        def spy(self, row, pair=""):  # noqa: ANN001 - test double
            redrawn.append(row.job_id)
            return original(self, row, pair)

        monkeypatch.setattr(views._TaskCard, "set_row", spy)
        changed = _job("j2", "manual-ch1.docx", "p2", status="已交付", segments=9)
        home.set_rows([rows[0], changed, rows[2], rows[3]])
        assert redrawn == ["j2"]
        assert home._cards == before, "no card is torn down for a changed summary"
        assert home._cards["j2"].status_label.text() == "已交付"
        assert "9 段" in home._cards["j2"].meta.text()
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
        assert len(home._order) == 120, "every task still has its place in the grid"
        last = home._card_position(119).y() + home._cards["many-0"].height()
        assert home.card_page.minimumHeight() >= last, "the page is long enough for all of them"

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


def test_materialized_cards_carry_their_own_cover(app):
    """封面是用书名排出来的：卡片一建好就有封面，不再等后台读原文的第一页。"""
    home = views.HomeView()
    try:
        home.resize(1100, 700)
        home.set_rows(_many_rows(60))
        home.show()
        app.processEvents()
        home._materialize_cards()
        assert home._cards
        for job_id, card in home._cards.items():
            assert card.paper.title() == f"task-{job_id.split('-')[1]}"
            assert "".join(card.paper.title_lines()[1])
    finally:
        home.deleteLater()


def test_every_tile_leaves_room_for_the_progress_bar(app):
    """#654/CX-68: a running card must not be taller than its place in the grid."""
    running = _job("progress-1", "progress.docx", "p1", active=True)
    running.progress_percent = 42
    home = views.HomeView()
    try:
        home.resize(1100, 700)
        home.set_rows([_job("plain-1", "plain.docx", "p1"), running])
        plain, busy = home._cards["plain-1"], home._cards["progress-1"]
        assert plain.progress is None and busy.progress is not None
        assert plain.size() == busy.size()
        assert busy.rect().contains(busy.progress.geometry())
        assert busy.progress.y() >= busy.status_label.geometry().bottom()
    finally:
        home.deleteLater()


def test_theme_change_repaints_materialized_cards(app):
    """#654/CX-68: the cover picture is cached, so a theme switch must not keep the old one."""
    home = views.HomeView()
    try:
        home.set_rows(list(ROWS))
        cover = home._cards["j1"].paper
        light = cover.grab().toImage()
        style.set_current_theme("dark")
        dark = cover.grab().toImage()
        style.set_current_theme("light")
        assert dark != light, "the cover follows the theme"
        assert cover.grab().toImage() == light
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


def test_a_long_library_places_every_row_where_it_is_calculated(app):
    """CX-126：卡片位置是算出来的，不等布局；算的和画的必须一致，滚到哪里都有卡片。"""
    home = views.HomeView()
    try:
        home.resize(1100, 900)
        home.show()
        rows, projects = _library_rows(150)
        home.set_projects(projects)
        home.set_rows(rows)
        for _ in range(10):
            app.processEvents()
        assert len(home._row_tops) == -(-300 // home._columns)

        middle = home._order.index("p2-075")
        scroll = home.card_scroll.verticalScrollBar()
        scroll.setValue(home._card_position(middle).y())
        for _ in range(10):
            app.processEvents()
        assert scroll.value() > 0, "应当已经滚到中段"
        top, height = scroll.value(), home.card_scroll.viewport().height()
        tile = home._cards["p2-075"].height()
        shown = {job_id for index, job_id in enumerate(home._order)
                 if home._card_position(index).y() + tile > top
                 and home._card_position(index).y() < top + height}
        assert len(shown) >= home._columns, "视口里应当有卡片"
        missing = sorted(shown - set(home._cards))
        assert not missing, f"视口内的卡片没有建出来：{missing}"
        for job_id in shown:
            assert home._cards[job_id].pos() == home._card_position(home._order.index(job_id))
    finally:
        home.deleteLater()


def test_complete_translation_does_not_imply_delivery(home, app):
    row = _job("pending", "pending.docx", status="待审校")
    row.progress_percent = 100
    home.set_rows([row])
    assert "审校" in home.continue_meta.text() and "交付" not in home.continue_meta.text()
    assert home.continue_button.text() == "继续审校"
    assert home.continue_button.property("nextTarget") == "review"


def test_small_projects_share_a_row(home, app):
    """不同项目的任务接着排，任何宽度下都不会因为换了项目就另起一行。"""
    home.set_rows(ROWS[:3])
    home.show()
    for width in (1400, 900):
        home.resize(width, 700)
        app.processEvents()
        first, second = _place(home, "j1"), _place(home, "j2")
        assert first[1] == second[1] and first[0] != second[0]
    home.close()


def test_cover_grid_aligns_paper_and_text_with_mixed_progress(home, app):
    rows = [_job("a", "a.docx", "p1", active=True), _job("b", "b.docx", "p2"),
            _job("c", "c.docx", "p2")]
    rows[0].progress_percent, rows[1].progress_percent = 40, 100
    home.set_rows(rows)
    home.show()
    for width in (1440, 1280):
        home.resize(width, 900)
        app.processEvents()
        cards = list(home._cards.values())
        assert any(c.progress is None for c in cards) and any(c.progress for c in cards)
        assert len({c.paper.mapTo(home.card_page, QPoint()).y() for c in cards}) == 1
        assert len({c.paper.size().toTuple() for c in cards}) == 1
        assert len({c.y() + c.title.geometry().y() for c in cards}) == 1
        assert len({c.y() + c.status_label.geometry().y() for c in cards}) == 1
    home.close()
