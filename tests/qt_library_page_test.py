"""任务库新版式的用例：封面、菜单、键盘、筛选，以及几条版式规则。

钉住的是用户能看出来的规则，不是像素：

* 封面颜色只由任务号决定；书脊跟着书名的文字方向；源语言未知时不编；
* 「···」和右键菜单里有全部操作，出现时旁边的字不动；所有操作键盘都能完成；
* 内容区左右各一条线，一屏一个实心按钮，侧栏的数量与列表一致；
* 深浅两套主题下，正文颜色在它的底色上至少 4.5:1。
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

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, Qt  # noqa: E402
from PySide6.QtGui import (QColor, QContextMenuEvent, QEnterEvent, QFontMetricsF,  # noqa: E402
                           QImage, QMouseEvent)
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QPushButton, QWidget  # noqa: E402

from folith import project_digest  # noqa: E402
from folith.qt import (adapter, frame_clock, i18n, library_cover,  # noqa: E402
                       library_text, library_view, motion, platform_ui, style, theme)
from folith.qt.library_card import TaskCard  # noqa: E402

NONE = Qt.KeyboardModifier.NoModifier
SHIFT = Qt.KeyboardModifier.ShiftModifier
CTRL = Qt.KeyboardModifier.ControlModifier


@pytest.fixture(scope="module")
def app():
    instance = QApplication.instance() or QApplication([])
    style.set_current_theme("light")
    style.apply_theme(instance, "light")
    yield instance
    style.set_current_theme("light")
    style.apply_theme(instance, "light")


@pytest.fixture(autouse=True)
def chinese():
    previous = i18n.language()
    i18n.set_language("zh-CN")
    yield
    i18n.set_language(previous)


def _job(job_id: str, filename: str, *, status: str = "待处理", runtime: str = "idle",
         active: bool = False, updated: str = "2026-12-01T10:00:00", segments: int = 1500,
         project: str | None = None, **extra) -> adapter.JobRow:
    return adapter.JobRow(
        job_id=job_id, filename=filename, project_id=project, target_lang="简体中文",
        status_label=status, progress_label="", runtime_status=runtime, segment_count=segments,
        updated_at=updated, active=active, **extra)


#: 八本书，更新时间依次变早，所以默认顺序就是 b0 … b7。
BOOKS = [_job(f"b{index}", f"book {index}.epub", updated=f"2026-12-{20 - index:02d}T10:00:00")
         for index in range(8)]


@pytest.fixture()
def home(app):
    view = library_view.HomeView()
    view.resize(1000, 900)
    view.set_rows(BOOKS)
    view.show()
    view.activateWindow()
    app.processEvents()
    yield view
    view.close()
    view.deleteLater()
    app.processEvents()


def _press(home, key, modifiers=NONE) -> None:
    QTest.keyClick(home._cards[home._current_job], key, modifiers)
    QApplication.processEvents()


# ------------------------------------------------------------------ 封面 ----

def test_cover_colour_depends_only_on_the_task():
    ids = [f"task-{index}" for index in range(200)]
    first = [library_cover.palette_index(job_id) for job_id in ids]
    assert first == [library_cover.palette_index(job_id) for job_id in reversed(ids)][::-1]
    assert set(first) == set(range(1, library_cover.PALETTES + 1)), "几种底色都用得上"


def test_cover_colour_survives_a_restart():
    """不落盘、也不能用 hash()（它每次启动都换种子）：换一个进程算出来还得一样。"""
    import subprocess

    ids = ["a1b2c3", "任务", "9d2f03eff11fc83f"]
    code = (f"import sys; sys.path.insert(0, {str(ROOT)!r}); from folith.qt import library_cover as c; "
            f"print([c.palette_index(i) for i in {ids!r}])")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                          env={**os.environ, "PYTHONHASHSEED": "7", "PYTHONIOENCODING": "utf-8"})
    assert done.stdout.strip() == str([library_cover.palette_index(job_id) for job_id in ids]), done.stderr


@pytest.mark.parametrize("title", [
    "A Very Long Subtitle Explaining Precisely How the Restoration of Coastal Wetlands Changed "
    "Everything We Thought We Knew About Estuaries, Second Revised Edition",
    "重新认识湿地：从海岸线到内陆河谷的生态恢复实践与长期观测记录（第二版修订本）",
    "تاريخ الترجمة في العالم العربي من بيت الحكمة إلى العصر الحديث",
    "Donaudampfschifffahrtselektrizitätenhauptbetriebswerkbauunterbeamtengesellschaft",
    "x", "",
])
@pytest.mark.parametrize("width", [150, 196, 84])
def test_every_title_fits_its_cover(app, title, width):
    cover = library_cover.BookCover()
    cover.resize(width, round(width * library_cover.ASPECT))
    cover.set_book("job", title, "EPUB", "英 → 中")
    size, lines = cover.title_lines()
    room = cover._title_rect()
    metrics = QFontMetricsF(library_cover.serif_font(size))
    assert all(metrics.horizontalAdvance(line) <= room.width() + 1 for line in lines), lines
    assert len(lines) * library_cover.line_height(size) <= room.height() + 1
    if title:
        assert lines and lines[0].strip()
    assert not cover.grab().isNull()


def test_the_spine_follows_the_direction_of_the_title(app):
    cover = library_cover.BookCover()
    cover.resize(196, 264)
    cover.set_book("job", "تاريخ الترجمة", "PDF", "")
    assert cover.spine_on_right()
    cover.set_book("job", "A History of Translation", "PDF", "")
    assert not cover.spine_on_right()


def test_an_unknown_source_language_is_not_invented(monkeypatch):
    row = _job("j", "book.epub")
    monkeypatch.setattr(project_digest, "peek_state", lambda _job_id: {})
    assert library_text.language_pair(row) == "中"
    monkeypatch.setattr(project_digest, "peek_state", lambda _job_id: {"source_lang": "English"})
    pair = library_text.language_pair(row)
    assert "英 → 中" in pair and "zh" not in pair


@pytest.mark.parametrize("filename, title, fmt", [
    ("Survey.final.pdf", "Survey.final", "PDF"), ("论文初稿.docx", "论文初稿", "DOCX"),
    ("notes.markdown", "notes", "MD"), ("v1.2 plan", "v1.2 plan", None)])
def test_titles_drop_the_extension_only(filename, title, fmt):
    row = _job("j", filename)
    assert library_text.book_title(row) == title
    if fmt:
        assert library_text.book_format(row) == fmt


# ---------------------------------------------------------- 状态怎么说 ----

@pytest.mark.parametrize("extra, text, tone", [
    ({"status": "运行中", "runtime": "running", "active": True, "progress_percent": 36},
     "翻译中 36%", "active"),
    ({"status": "可以冻结交付"}, "待交付", "ok"),
    ({"status": "已交付", "snapshot_version": 1}, "已交付", "muted"),
    ({"status": "待审校"}, "待审校", "warn"),
    ({"status": "失败", "runtime": "failed"}, "出错", "danger"),
    ({"status": "无法读取（数据可能损坏）", "error": "Expecting value"}, "无法读取", "danger"),
])
def test_status_line_uses_plain_words(app, extra, text, tone):
    status = library_text.status_of(_job("j", "book.epub", **extra))
    assert (status.text, status.tone) == (text, tone)
    assert "冻结" not in status.text + status.detail


# ------------------------------------------------------------------ 菜单 ----

def _labels(menu) -> list[str]:
    return [action.text() for action in menu.actions() if not action.isSeparator()]


def test_menu_offers_every_action_for_one_task(home):
    opened, moved, deleted = [], [], []
    home.openRequested.connect(opened.append)
    home.moveToProjectRequested.connect(moved.append)
    home.deleteRequested.connect(deleted.append)
    menu = home.open_menu("b2", home.mapToGlobal(QPoint(300, 300)))
    assert home.selected_job_ids() == ["b2"], "菜单针对的就是选中的那一个"
    assert _labels(menu) == ["打开", "移动到项目…", "删除任务"]
    for action in [action for action in menu.actions() if not action.isSeparator()]:
        action.trigger()
    assert (opened, moved, deleted) == (["b2"], [["b2"]], ["b2"])


def test_menu_shows_the_same_shortcuts_that_work(home):
    menu = home.open_menu("b0", home.mapToGlobal(QPoint(300, 300)))
    shown = {action.text(): action.shortcut() for action in menu.actions()}
    assert shown["打开"] == platform_ui.shortcut("library_open")
    assert shown["删除任务"] == platform_ui.shortcut("library_delete")


def test_menu_on_a_selection_covers_all_of_it(home):
    home._select(["b0", "b1", "b3"])
    menu = home.open_menu("b1", home.mapToGlobal(QPoint(300, 300)))
    assert home.selected_job_ids() == ["b0", "b1", "b3"]
    assert _labels(menu) == ["移动到项目…（3 个）", "删除任务（3 个）"]
    menu = home.open_menu("b5", home.mapToGlobal(QPoint(300, 300)))
    assert home.selected_job_ids() == ["b5"], "点在选区外面：只针对那一个"
    assert "打开" in _labels(menu)


def test_right_click_opens_the_menu_of_that_card(home, app):
    asked = []
    home._cards["b1"].menuRequested.connect(lambda job_id, _pos: asked.append(job_id))
    card = home._cards["b1"]
    inside = card.cover_rect().center()
    app.sendEvent(card, QContextMenuEvent(QContextMenuEvent.Reason.Mouse, inside,
                                          card.mapToGlobal(inside)))
    assert asked == ["b1"] and home._menu.isVisible()


def test_more_button_appears_without_moving_anything(home, monkeypatch):
    monkeypatch.setattr(motion, "reduced", lambda: True)
    card = home._cards["b0"]

    def places():
        return [widget.geometry() for widget in (card.title, card.status_label, card.meta, card.more)]

    before = places()
    assert card.more.revealed() == 0.0
    card._sync_more(hovered=True)
    assert card.more.revealed() == 1.0
    assert places() == before
    assert not card.more.geometry().intersects(card.cover_rect()), "不能盖住封面标题"
    assert not card.more.geometry().intersects(card.title.geometry())


LONG_NAMES = {
    "zh": "山间来信：一个南方家族的三代人与他们的茶园、渡口和那些没有寄出的信.epub",
    "en": "An Unnecessarily Thorough History of Small Harbours and Their Keepers.docx",
}


@pytest.mark.parametrize("name", LONG_NAMES)
def test_hovering_never_moves_or_rewraps_the_name(app, monkeypatch, name):
    """书名放不下就在一行末尾省略；指上去、淡入途中、移开之后，画出来的都是同一行字。"""
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "0")
    clock = frame_clock.clock()
    clock._clients.clear()
    monkeypatch.setattr(clock, "_start", lambda _widget: None)      # 由用例一帧一帧推
    host = QWidget()
    card = TaskCard(_job("long", LONG_NAMES[name]), parent=host)
    elsewhere = QPushButton("x", host)      # 键盘焦点在别处：在卡片上时「···」本来就该显示
    host.show()
    elsewhere.setFocus()
    app.processEvents()
    while clock.active():
        clock.beat(1 / 60)
    assert card.more.revealed() == 0.0
    full = LONG_NAMES[name].rpartition(".")[0]

    def line():
        rect = card.title.geometry()
        return rect, card.title.shown_text(card.font())

    def pixels():
        picture = card.grab(card.title.geometry()).toImage().convertToFormat(QImage.Format.Format_RGBA8888)
        return bytes(picture.constBits())

    def assert_still() -> None:
        # 封面的影子换档时，最上面几行的底色会差两三级（共 255 级）；字要是动了，差的是上百级。
        assert line() == before
        assert max(abs(a - b) for a, b in zip(pixels(), ink)) <= 4

    before, ink = line(), pixels()
    assert before[1].endswith("…") and full.startswith(before[1][:-1].rstrip())
    centre = QPointF(card.rect().center())
    QApplication.sendEvent(card, QEnterEvent(centre, centre, centre))
    seen = []
    while clock.active():
        clock.beat(1 / 60)
        seen.append(card.more.revealed())
        assert_still()
    assert any(0.0 < value < 1.0 for value in seen) and seen[-1] == 1.0, "淡入，不是一下子出现"
    assert card.more.isVisible() and card.more.size().width() == card.more.SIDE
    QApplication.sendEvent(card, QEvent(QEvent.Type.Leave))
    while clock.active():
        clock.beat(1 / 60)
        assert_still()
    assert card.more.revealed() == 0.0 and card.more.isVisible(), "位置一直占着"
    # 完整书名在提示和无障碍名称里。
    assert full in card.toolTip() and card.accessibleName() == full
    # 变宽了就重新省略。
    card.set_cover_width(230)
    assert len(card.title.shown_text(card.font())) > len(before[1])
    host.close()
    host.deleteLater()


def test_the_more_button_cannot_be_hit_while_it_is_invisible(home, monkeypatch):
    monkeypatch.setattr(motion, "reduced", lambda: True)
    card = home._cards["b1"]
    asked = []
    card.menuRequested.connect(lambda *_: asked.append(1))
    spot = card.more.geometry().center()
    assert card.childAt(spot) is None, "点到的是这本书"
    for show, hide in ((lambda: card._sync_more(hovered=True), lambda: card._sync_more(hovered=False)),
                       (card.setFocus, card.clearFocus),
                       (card.more.setFocus, card.more.clearFocus)):
        show()
        assert card.more.revealed() == 1.0 and card.childAt(spot) is card.more
        hide()
        assert card.more.revealed() == 0.0 and card.childAt(spot) is None
    assert asked == []


def test_the_slot_is_empty_while_its_book_is_flying(home, app):
    """从工作台返回时书飞回原位：落地前那里只有页面底色，没有影子块，也没有选中框。"""
    card = home._cards["b0"]
    home.select_job("b0")
    card.paper.set_ghost(True)
    app.processEvents()
    page = home.grab().toImage()
    where = card.cover_rect().adjusted(-6, -6, 6, 6).translated(card.mapTo(home, QPoint(0, 0)))
    ground = QColor(theme.tokens("light")["bg-library"])
    assert all(page.pixelColor(x, y) == ground for x in range(where.left(), where.right(), 5)
               for y in range(where.top(), where.bottom(), 5))
    card.paper.set_ghost(False)


# ------------------------------------------------------------------ 键盘 ----

def test_arrows_walk_the_grid_and_return_opens(home):
    opened = []
    home.openRequested.connect(opened.append)
    columns = home._columns
    assert columns == 4
    home.select_job("b0")
    for key, job_id in ((Qt.Key.Key_Right, "b1"), (Qt.Key.Key_Down, "b5"), (Qt.Key.Key_Left, "b4"),
                        (Qt.Key.Key_Up, "b0"), (Qt.Key.Key_End, "b7"), (Qt.Key.Key_Home, "b0")):
        _press(home, key)
        assert home.selected_job_ids() == [job_id]
    _press(home, Qt.Key.Key_Return)
    assert opened == ["b0"]


def test_keyboard_can_select_several_and_delete_them(home):
    deleted = []
    home.deleteRequested.connect(deleted.append)
    home.select_job("b1")
    _press(home, Qt.Key.Key_Right, SHIFT)
    _press(home, Qt.Key.Key_Right, SHIFT)
    assert home.selected_job_ids() == ["b1", "b2", "b3"]
    assert home.delete_button.isVisible() and "3 个" in home.delete_button.text()
    _press(home, Qt.Key.Key_Delete)
    assert deleted == ["b1"], "窗口按选中的整批处理，只发一次"
    _press(home, Qt.Key.Key_Escape)
    assert home.selected_job_ids() == [] and not home.delete_button.isVisible()
    _press(home, Qt.Key.Key_A, CTRL)
    assert len(home.selected_job_ids()) == len(BOOKS)


def test_ctrl_arrow_moves_focus_and_space_picks(home):
    home.select_job("b0")
    _press(home, Qt.Key.Key_Right, CTRL)
    _press(home, Qt.Key.Key_Right, CTRL)
    assert home.selected_job_ids() == ["b0"] and home._current_job == "b2"
    _press(home, Qt.Key.Key_Space)
    assert home.selected_job_ids() == ["b0", "b2"]


def test_the_grid_is_one_stop_and_its_menu_button_the_next(home):
    home.select_job("b3")
    stops = [job_id for job_id, card in home._cards.items()
             if card.focusPolicy() & Qt.FocusPolicy.TabFocus]
    menus = [job_id for job_id, card in home._cards.items()
             if card.more.focusPolicy() & Qt.FocusPolicy.TabFocus]
    assert stops == menus == ["b3"]
    asked = []
    home._cards["b3"].menuRequested.connect(lambda job_id, _pos: asked.append(job_id))
    QTest.keyClick(home._cards["b3"].more, Qt.Key.Key_Return)
    assert asked == ["b3"]


def test_the_keyboard_reaches_books_that_are_not_drawn_yet(app):
    home = library_view.HomeView()
    home.resize(1000, 700)
    home.set_rows([_job(f"m{index:03d}", f"m{index}.txt", updated=f"2026-01-01T{index:05d}")
                   for index in range(90)])
    home.show()
    app.processEvents()
    try:
        assert len(home._cards) < 90
        home.select_job(home._order[0])
        home._reveal(0).setFocus()
        _press(home, Qt.Key.Key_End)
        last = home._order[-1]
        assert home.selected_job_ids() == [last] and last in home._cards
        top = home._cards[last].mapTo(home.card_scroll.viewport(), QPoint(0, 0)).y()
        assert 0 <= top < home.card_scroll.viewport().height()
    finally:
        home.close()
        home.deleteLater()


def test_table_has_the_same_keys(home):
    opened, deleted = [], []
    home.openRequested.connect(opened.append)
    home.deleteRequested.connect(deleted.append)
    home.set_view_mode("table")
    home.select_job("b2")
    QTest.keyClick(home.table, Qt.Key.Key_Return)
    QTest.keyClick(home.table, Qt.Key.Key_Delete)
    assert (opened, deleted) == (["b2"], ["b2"])


# ------------------------------------------------------------- 鼠标选择 ----

def test_double_click_opens_and_empty_space_clears(home, app):
    opened = []
    home.openRequested.connect(opened.append)
    card = home._cards["b1"]
    QTest.mouseDClick(card, Qt.MouseButton.LeftButton, NONE, card.cover_rect().center())
    assert opened == ["b1"]
    home.select_job("b1")
    corner = QPointF(home.card_page.width() - 4, home.card_page.height() - 4)
    app.sendEvent(home.card_page, QMouseEvent(
        QEvent.Type.MouseButtonPress, corner, home.card_page.mapToGlobal(corner),
        Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, NONE))
    assert home.selected_job_ids() == []


def test_shift_and_ctrl_click_pick_ranges(home):
    def click(job_id, modifiers=NONE):
        card = home._cards[job_id]
        QTest.mouseClick(card, Qt.MouseButton.LeftButton, modifiers, card.cover_rect().center())

    click("b1")
    click("b4", SHIFT)
    assert home.selected_job_ids() == ["b1", "b2", "b3", "b4"]
    click("b2", CTRL)
    assert home.selected_job_ids() == ["b1", "b3", "b4"]
    home.set_view_mode("table")
    assert home.selected_job_ids() == ["b1", "b3", "b4"], "换视图不丢选择"


# ------------------------------------------------------------------ 筛选 ----

MIXED = [
    _job("run", "running.epub", status="运行中", runtime="running", active=True, progress_percent=36),
    _job("ready", "ready.docx", status="可以冻结交付"),
    _job("done", "done.pdf", status="已交付", snapshot_version=2),
    _job("bad", "（损坏）", status="无法读取（数据可能损坏）", error="Expecting value"),
    _job("fail", "failed.txt", status="失败", runtime="failed"),
    _job("new", "new.md"),
]


@pytest.mark.parametrize("group, expected", [
    ("active", {"run"}), ("ready", {"ready"}), ("delivered", {"done"}), ("errored", {"bad", "fail"}),
    ("", {"run", "ready", "done", "bad", "fail", "new"})])
def test_groups_show_exactly_what_they_count(home, group, expected):
    home.set_rows(MIXED)
    home.set_group(group)
    assert {row.job_id for row in home._visible_rows()} == expected == set(home._order)
    button = home.group_buttons.get(group, home.tasks_button)
    assert button.count() == len(expected) and button.isChecked()


def test_no_results_explain_themselves_and_offer_a_way_back(home):
    home.search_edit.setText("没有这本书")
    assert home.stack.currentWidget() is home.empty_page
    assert home.empty_title.text() == "没有符合条件的任务"
    assert not home.continue_card.isVisible()
    home.empty_button.click()
    assert home.search_edit.text() == "" and home.stack.currentWidget() is home.card_scroll


def test_a_failed_read_is_not_an_empty_library(app):
    home = library_view.HomeView()
    try:
        home.begin_loading()
        assert home.stack.currentWidget() is home.loading_page
        home.set_status("读取任务列表失败：磁盘不可用")
        assert home.stack.currentWidget() is home.empty_page
        assert home.empty_title.text() == "没能读取任务列表"
        asked = []
        home.refreshRequested.connect(lambda: asked.append(True))
        home.empty_button.click()
        assert asked
    finally:
        home.deleteLater()


# --------------------------------------------------------- 继续上次的工作 ----

def test_single_card_keeps_continue_action_without_duplicate_cover(home, app):
    home.set_rows(BOOKS[:1])
    app.processEvents()
    assert home.continue_button.isVisible() and home.continue_paper.isHidden()
    assert home._cards["b0"].paper.isVisible()
    home.set_view_mode("table")
    app.processEvents()
    assert home.continue_paper.isVisible()
    home.set_view_mode("cards")
    home.set_rows(BOOKS)
    app.processEvents()
    assert home.continue_paper.isVisible()
    home.search_edit.setText("book 4")
    assert home.continue_card.isHidden()


def test_continue_prefers_running_then_latest_unfinished(home):
    home.set_rows(MIXED)
    assert home._continue_job_id == "run"
    assert home.continue_button.text() == "查看"
    assert home.continue_card.progress.isVisibleTo(home.continue_card)
    home.set_rows([_job("done", "done.pdf", status="已交付", snapshot_version=1),
                   _job("old", "old.pdf", updated="2026-01-01T00:00:00"),
                   _job("late", "late.pdf", updated="2026-02-01T00:00:00")])
    assert home._continue_job_id == "late"
    assert not home.continue_card.progress.isVisibleTo(home.continue_card)
    home.set_rows([_job("done", "done.pdf", status="已交付", snapshot_version=1)])
    assert home.continue_card.isHidden()


# ------------------------------------------------------------- 版式规则 ----

def test_everything_in_the_page_starts_on_one_line(home, app):
    left, right = library_view.MARGIN, home.page.width() - library_view.MARGIN

    def span(widget: QWidget) -> tuple[int, int]:
        x = widget.mapTo(home.page, QPoint(0, 0)).x()
        return x, x + widget.width()

    first, last = home._cards["b0"].paper, home._cards["b3"].paper
    for widget in (home.title_label, home.continue_paper, home.scope_label, first, home.status_label):
        assert span(widget)[0] == left, widget
    card = home._cards["b4"]
    for text in (card.title, card.status_label):
        assert span(card)[0] + text.geometry().x() == left
    for widget in (home.import_button, home.continue_button, home.sort_box, home._cards["b3"].more):
        assert right - 1 <= span(widget)[1] <= right, widget
    assert right - home._columns < span(last)[1] <= right
    home.set_view_mode("table")
    app.processEvents()
    assert span(home.table)[0] + home.CELL_PAD == left
    home.search_edit.setText("没有这本书")
    app.processEvents()
    for widget in (home.scope_label, home.empty_title, home.empty_button):
        assert span(widget)[0] == left


def test_one_solid_button_per_screen(home, app):
    for prepare in (lambda: None, home.select_all, lambda: home.set_view_mode("table"),
                    lambda: home.search_edit.setText("没有这本书"), lambda: home.set_rows([])):
        prepare()
        app.processEvents()
        solid = [button for button in home.findChildren(QPushButton)
                 if button.isVisible() and button.property("kind") in ("primary", "danger-solid")]
        assert solid == [home.import_button]


def test_import_is_the_same_primary_button_as_everywhere_else(home, app):
    """「导入」和翻译社检查器里的主按钮：同一个公共方法，高度、字重、圆角都一样。"""
    mine = home.import_button
    other = style.ElideButton("查看实时译文", mine.parentWidget())
    style.mark_primary(other)
    other.move(300, mine.y())
    other.show()
    app.processEvents()
    assert mine.height() == other.height() == theme.CONTROL["md"]
    assert mine.font().weight() == other.font().weight()
    assert mine.font().pixelSize() == other.font().pixelSize()
    # 圆角和底色只能从画面上看：左上角同一块像素完全相同。
    corner = QRect(0, 0, 12, 12)
    page = home.grab().toImage()

    def cut(button):
        return page.copy(corner.translated(button.mapTo(home, QPoint(0, 0))))

    assert cut(mine) == cut(other)
    other.close()
    other.deleteLater()


def test_the_cover_and_continue_open_through_one_signal(app):
    view = library_view.HomeView()
    view.resize(1000, 900)
    view.set_rows([_job("run", "running.epub", status="翻译中", runtime="running", active=True), *BOOKS])
    view.show()
    app.processEvents()
    opened = []
    view.openRequested.connect(opened.append)
    card = view._cards["run"]
    QTest.mouseDClick(card, Qt.MouseButton.LeftButton, NONE, card.cover_rect().center())
    view.continue_button.click()
    assert opened == ["run", "run"]
    view.close()
    view.deleteLater()


def test_footer_names_the_formats_the_code_accepts(home):
    names = library_view.format_names()
    assert {f".{name.lower()}" for name in names} <= set(adapter.SOURCE_SUFFIXES)
    assert len(names) == len(set(names))
    text = home.status_label.fullText()
    assert text.startswith("拖入文档即可导入") and all(name in text for name in names)


def test_the_shield_explains_before_it_switches(home, app):
    switched = []
    home.privacyModeToggled.connect(switched.append)
    home.privacy_control.click()
    app.processEvents()
    assert switched == [], "点盾牌只弹出说明"
    assert home.privacy_control.toolTip()


# -------------------------------------------------------------- 对比度 ----

def _luminance(colour) -> float:
    def channel(value: float) -> float:
        return value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4

    return (0.2126 * channel(colour.redF()) + 0.7152 * channel(colour.greenF())
            + 0.0722 * channel(colour.blueF()))


def _contrast(ink: QColor, ground: QColor, alpha: float = 1.0) -> float:
    share = ink.alphaF() * alpha
    mixed = QColor.fromRgbF(*(a * share + b * (1 - share) for a, b in (
        (ink.redF(), ground.redF()), (ink.greenF(), ground.greenF()), (ink.blueF(), ground.blueF()))))
    high, low = sorted((_luminance(mixed), _luminance(ground)), reverse=True)
    return (high + 0.05) / (low + 0.05)


@pytest.mark.parametrize("name", ["light", "dark"])
def test_library_text_is_readable(name):
    tokens = theme.tokens(name)
    side = "bg-shell"
    pairs = [(ink, "bg-library", 1.0) for ink in (
        "library-ink", "library-ink-2", "library-ink-3", "library-ok", "library-warn",
        "library-danger", "accent")]
    pairs += [(ink, side, 1.0) for ink in ("library-ink", "library-ink-2", "library-ink-3")]
    pairs += [("text-on-accent", "accent-fill", 1.0)]
    for index in range(1, library_cover.PALETTES + 1):
        pairs += [(f"cover-{index}-ink", f"cover-{index}-bg", alpha)
                  for alpha in (1.0, library_cover.FOOT_ALPHA)]
    poor = {pair: round(value, 2) for pair in pairs if (value := _contrast(
        theme.qcolor(tokens[pair[0]]), theme.qcolor(tokens[pair[1]]), pair[2])) < 4.5}
    assert not poor, poor


def test_card_accessible_text_says_what_the_eye_sees(home):
    home.set_rows(MIXED)
    card = home._cards["run"]
    assert isinstance(card, TaskCard)
    assert card.accessibleName() == "running"
    assert "翻译中 36%" in card.accessibleDescription()
