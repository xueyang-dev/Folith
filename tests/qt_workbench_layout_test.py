"""工作台新版面的约定：顶栏一行、步骤、表格、右侧栏和底栏。

截图能看出好不好看，这里只钉住会悄悄坏掉的事：给系统按钮让位、从右到左的方向、
一屏一个实心按钮、悬停时东西不挪、选中一段时文字不跳。
"""
from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["FOLITH_QT_NONINTERACTIVE"] = "1"
pytest.importorskip("PySide6")

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QPushButton  # noqa: E402

from folith.qt.gc_pause import gc_paused  # noqa: E402
from folith.qt import adapter, i18n, review_layout, style, theme, views, workbench_grid  # noqa: E402
from folith.qt.layout_direction import set_layout_direction  # noqa: E402

SOURCE = "Every library keeps one shelf for the books that nobody has asked for in years. " * 3
TARGET = "每座图书馆都留着一层书架，放那些多年没有人借过的书。" * 4


@pytest.fixture()
def app():
    app = QApplication.instance() or QApplication([])
    before, sheet, font = style.current_theme(), app.styleSheet(), app.font()
    style.apply_theme(app, "light")
    yield app
    style.set_current_theme(before)
    with gc_paused():
        app.setStyleSheet(sheet)
        app.setFont(font)
    set_layout_direction(app, Qt.LayoutDirection.LeftToRight)
    i18n.set_language("zh-CN")


def _state(count: int = 6, **extra) -> dict:
    return {"job_id": "layout", "filename": "第三卷 灯塔看守人.epub", "target_lang": "简体中文",
            "paras": [SOURCE] * count, "p1_done": True, "p2_done": True, "stage": "TRANSLATED",
            "pairs": [{"source": SOURCE, "target": TARGET, "segment_uid": f"u{index}"}
                      for index in range(count)], **extra}


PROBLEM = {"finding_id": "f", "type": "check", "severity": "blocking", "segment_index": 1,
           "summary": "需要确认", "reason": "需要确认", "resolved": False, "status": "open"}


def _settle(app) -> None:
    for _ in range(5):
        app.processEvents()


@pytest.fixture()
def make(app):
    opened = []

    def build(language: str = "zh-CN", width: int = 1440, **extra):
        i18n.set_language(language)
        rtl = language == "ar"
        set_layout_direction(app, Qt.LayoutDirection.RightToLeft if rtl
                               else Qt.LayoutDirection.LeftToRight)
        state = _state(**extra)
        bench = views.WorkbenchView()
        opened.append(bench)
        bench.resize(width, 860)
        bench.load("layout", adapter.EngineConfig(target_lang="简体中文"), state,
                   adapter.segment_rows("layout", state), [])
        bench.show()
        _settle(app)
        return bench

    yield build
    for bench in opened:
        bench.close()
        bench.deleteLater()
    app.processEvents()


def _in(widget, host) -> QRectF:
    return QRectF(widget.rect().translated(widget.mapTo(host, QPoint(0, 0))))


# ---- 顶栏 ---------------------------------------------------------------------
def test_everything_in_the_header_sits_on_one_line(make):
    header = make().header
    centres = {round(_in(widget, header).center().y()) for widget in (
        header.back_button, header.title_label, header.stage_bar)}
    assert max(centres) - min(centres) <= 1, centres
    assert header.height() == header.HEIGHT


def test_the_header_names_the_book_without_its_file_extension(make):
    title = make().header.title_label
    assert title.fullText() == "第三卷 灯塔看守人"
    assert ".epub" in title.toolTip(), "完整文件名仍在悬停提示里"


@pytest.mark.parametrize("language", ["zh-CN", "ar"])
def test_room_for_the_window_buttons_is_always_on_the_left(make, app, language):
    """红绿灯由系统画在左上角，从右到左的界面里也一样；没有它们时两边一样宽。"""
    header = make(language).header
    margins = header.layout().contentsMargins()
    assert margins.left() == margins.right(), "Windows、Linux：不留空位"
    header.set_window_inset(92)
    _settle(app)
    margins = header.layout().contentsMargins()
    assert margins.left() == 92 and margins.right() < 92
    shown = [child for child in (header.lead, header.middle, header.tail) if child.isVisible()]
    assert min(_in(child, header).left() for child in shown) >= 92


def test_arrows_point_the_other_way_in_right_to_left(make):
    def picture(bench):
        return bench.header.back_button.icon().pixmap(16, 16).toImage()

    left = picture(make("zh-CN"))
    bench = make("ar")
    assert picture(bench) != left
    header = bench.header
    assert _in(header.back_button, header).left() > header.width() / 2, "返回在右边"


def test_the_current_step_is_a_neutral_plate_not_an_accent(make):
    bench = make()
    step = next(button for button in bench.stage_bar.findChildren(QPushButton.__mro__[1])
                if getattr(button, "_active", False))
    image = step.grab().toImage()
    ratio = image.devicePixelRatio()
    rect = step.content_geometry().highlight
    colour = image.pixelColor(QPointF((rect.left() + 5) * ratio, rect.center().y() * ratio).toPoint())
    assert colour.saturation() < 24, colour.name()


def test_one_solid_button_on_the_review_page(make, app):
    bench = make(findings=[PROBLEM])
    bench.show_page("review")
    _settle(app)
    solid = [button for button in bench.findChildren(QPushButton)
             if button.isVisible() and button.property("kind") == "primary"]
    assert len(solid) == 1, [button.text() for button in solid]
    assert bench.review_panel.isAncestorOf(solid[0])


# ---- 审校页在顶栏里的动作 --------------------------------------------------------
def test_review_actions_are_in_the_header_only_on_the_review_page(make, app):
    bench = make(findings=[PROBLEM])
    button = bench.review_panel.review_all_button
    actions = bench.review_panel.tools.actions
    assert not button.isVisible()
    assert not any(action.isVisible() for action in actions)
    bench.show_page("review")
    _settle(app)
    assert button.isVisible() and bench.header.isAncestorOf(button)
    bench.show_page("translate")
    _settle(app)
    assert not button.isVisible() and not any(action.isVisible() for action in actions)


def test_review_all_moves_into_the_menu_when_the_header_is_narrow(make, app):
    bench = make("de", width=1500, findings=[PROBLEM])
    bench.show_page("review")
    _settle(app)
    button, action = (bench.review_panel.review_all_button,
                      bench.review_panel.tools.review_all_action)
    assert button.isVisible() and not action.isVisible()
    bench.resize(bench.minimumSizeHint().width(), 860)
    _settle(app)
    QTest.qWait(20)
    assert action.isVisible() and not button.isVisible(), "放不下整句就进菜单，不缩成半句"


# ---- 表格和编辑框 ---------------------------------------------------------------
@pytest.mark.parametrize("language", ["zh-CN", "ar"])
def test_selecting_a_segment_does_not_move_its_text(make, app, language):
    """画出来的译文换成编辑框以后，每一行还在原来的位置。"""
    bench = make(language)
    table = bench.segment_list
    bench.select_segment(1)
    _settle(app)
    index = table.model().index(1, 2)
    cell = table.visualRect(index)
    rtl = bench.layoutDirection() == Qt.LayoutDirection.RightToLeft
    area = workbench_grid.text_rect(cell, 2, rtl)
    edit = bench.target_edit
    viewport = edit.viewport()
    origin = QPointF(viewport.mapTo(table.viewport(), QPoint(0, 0))) + edit.contentOffset()
    painted = bench.row_delegate.layout_for(
        TARGET, table.font(), int(area.width()), Qt.LayoutDirection.LeftToRight)
    block = edit.document().firstBlock()
    edit.document().documentLayout().blockBoundingRect(block)
    typed = block.layout()
    assert typed.lineCount() == painted.lineCount() > 1
    for number in range(painted.lineCount()):
        assert abs(origin.y() + typed.lineAt(number).y()
                   - area.top() - painted.lineAt(number).y()) <= 1, number
    assert abs(origin.x() - area.left()) <= 1


def test_a_segment_with_a_problem_says_so_under_its_translation(make):
    findings = [{"finding_id": str(number), "type": "check", "severity": "actionable",
                 "segment_index": 2, "summary": f"问题 {number}", "reason": "", "resolved": False,
                 "status": "open"} for number in range(3)]
    model = make(findings=findings)._segment_model
    assert model.index(2, 2).data(workbench_grid.ISSUE_ROLE)[0] == "问题 0 · 另有 2 项"
    assert model.index(1, 2).data(workbench_grid.ISSUE_ROLE) is None
    assert [model.index(row, 0).data() for row in range(3)] == ["1", "2", "3"]
    tokens = theme.tokens(style.current_theme())
    assert model.index(2, 2).data(workbench_grid.ISSUE_ROLE)[1] in tokens


# ---- 底栏 ---------------------------------------------------------------------
def test_the_footer_says_whether_the_work_is_saved(make, app):
    from folith.qt import _workbench_save_projection as projection

    bench = make()
    label = bench.save_state_label
    assert label.text() == "已保存"
    projection.set_save_status(bench, "正在保存…")
    assert label.text() == "正在保存…"
    projection.set_save_status(bench, "保存失败：磁盘已满")
    assert "保存失败" in label.text() and label.property("tone") == "error"
    projection.set_save_status(bench, "")
    assert label.text() == "已保存" and label.property("tone") == ""


# ---- 展开行 --------------------------------------------------------------------
def test_a_disclosure_row_opens_from_the_keyboard_and_keeps_its_place(app):
    row = review_layout.Disclosure("证据")
    row.resize(400, row.sizeHint().height())
    row.show()
    app.processEvents()
    before = row.geometry()
    opened = []
    row.toggled.connect(opened.append)
    row.setFocus()
    QTest.keyClick(row, Qt.Key.Key_Space)
    QTest.keyClick(row, Qt.Key.Key_Return)
    assert opened == [True, False]
    QTest.mouseMove(row, QPoint(20, 10))
    app.processEvents()
    assert row.geometry() == before and row.sizeHint().height() == before.height()
    row.close()


def test_a_narrow_window_gives_the_primary_button_the_room_beside_the_title(make):
    """书名旁边还有空位时，主按钮不省略；宽窗口里步骤仍在正中。"""
    bench = make(width=1000, findings=[PROBLEM])
    header, button = bench.header, bench.header.stage_action_button
    button.setText("继续处理 2 个必须处理的问题")
    button.show()
    header.title_label.setText("短书名")
    _settle(QApplication.instance())
    assert button.width() >= min(button.sizeHint().width(), button.maximumWidth())
    assert header.title_label.width() >= header.title_label.sizeHint().width()

    bench.resize(1600, 860)
    _settle(QApplication.instance())
    assert abs(header.lead.width() - header.tail.width()) <= 1


def test_inspector_buttons_are_white_on_the_grey_column(make):
    bench = make()
    button = next(item for item in bench.inspector_scroll.widget().findChildren(QPushButton)
                  if item.property("kind") == "secondary" and item.isVisible())
    image = button.grab().toImage()
    middle = image.pixelColor(image.width() // 2, round(4 * image.devicePixelRatio()))
    assert middle.name() == theme.tokens("light")["bg-surface-raised"].lower()


def test_footer_texts_share_one_baseline(make, app):
    """得到焦点、句子里有走后备字体的字符，都不能让这一段比旁边的高。

    每段都以同样的四个字开头，只比较这四个字的墨迹上下位置。
    """
    view = make()
    ink = []
    view.word_total_label.setText("还有问题 · 已译 100% · تم")
    view.word_pending_label.setText("还有问题")
    view.save_state_label.setText("还有问题 ·")
    view.word_total_label.setFocus()
    _settle(app)
    width = view.word_pending_label.width()
    for label in (view.word_total_label, view.word_pending_label, view.save_state_label):
        box = QRect(label.x(), 3, width - 1, view.word_bar.height() - 3)
        image = view.word_bar.grab(box).toImage()
        paper = image.pixelColor(0, 0)
        rows = [y for y in range(image.height())
                if any(image.pixelColor(x, y) != paper for x in range(image.width()))]
        ink.append((rows[0], rows[-1]))
    assert ink[0] == ink[1] == ink[2]
