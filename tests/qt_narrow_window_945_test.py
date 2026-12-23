"""窗口缩到最窄（720 px）时，工作台、审校页和准备页的字不能被切掉、控件不能互相盖住。

字体在各个系统上宽窄不同，这里一律按字体的实际宽度比较，不写死像素。
"""
from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["FOLITH_QT_NONINTERACTIVE"] = "1"
pytest.importorskip("PySide6")

from PySide6.QtCore import QPoint, QRect, Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QVBoxLayout, QWidget  # noqa: E402

from folith.qt import i18n, stage as stage_model, style, workbench_footer  # noqa: E402
from folith.qt.setup_panel import TaskSetupPanel  # noqa: E402
from folith.qt.workbench_header import WorkbenchHeader  # noqa: E402
from tests.qt_review_layout_a11y_test import _item, _panel  # noqa: E402

LANGS = ("zh-CN", "en", "ar", "de", "es", "fr", "ru")


@pytest.fixture()
def app():
    app = QApplication.instance() or QApplication([])
    before, sheet, font = style.current_theme(), app.styleSheet(), app.font()
    style.apply_theme(app, "light")
    yield app
    style.set_current_theme(before)
    app.setStyleSheet(sheet)
    app.setFont(font)
    app.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
    i18n.set_language("zh-CN")


def _settle(app) -> None:
    for _ in range(6):
        app.processEvents()


def _speak(app, language: str) -> None:
    i18n.set_language(language)
    app.setLayoutDirection(Qt.LayoutDirection.RightToLeft if language == "ar"
                           else Qt.LayoutDirection.LeftToRight)


# ---- 翻译页底栏的字数 ---------------------------------------------------------
@pytest.mark.parametrize("language", LANGS)
def test_the_word_count_switches_to_a_shorter_sentence_instead_of_being_cut(app, language):
    _speak(app, language)
    values = {"v1": 100, "v2": 36}
    full = i18n.tr('原文 {v0} 词 · 已译 {v1}% · 已审校 {v2}%', v0="12,462", **values)
    short = i18n.tr('已译 {v1}% · 已审校 {v2}%', **values)
    least = i18n.tr('已译 {v1}%', v1=100)
    label = workbench_footer.FooterLink("字数统计")
    label.setText(full, short, least)
    label.show()
    advance = label.fontMetrics().horizontalAdvance
    assert advance(full) > advance(short) > advance(least)
    for width, shown, tip in ((advance(full), full, "字数统计"), (advance(full) - 1, short, full),
                              (advance(short) - 1, least, full), (advance(full), full, "字数统计")):
        label.resize(width, 36)
        _settle(app)
        assert (label.shown(), label.toolTip()) == (shown, tip)
        assert label.text() == full, "读屏读到的始终是完整的一句"
    label.resize(advance(least) - 1, 36)
    assert label.shown().endswith("…") and advance(label.shown()) <= label.width()
    label.close()


def test_only_the_word_count_gives_way_in_the_footer(app):
    """旁边的待处理数和保存状态保持完整。"""
    class Bench:
        job_id, _save_status, _dirty, _draft_count = "", "", False, 0

        def _show_word_count(self) -> None: ...

    bench = Bench()
    bar = workbench_footer.build(bench)
    total, others = bench.word_total_label, (bench.word_pending_label, bench.save_state_label)
    total.setText("原文 12,462 词 · 已译 100% · 已审校 36%", "已译 100% · 已审校 36%", "已译 100%")
    others[0].setText("还有 2 个问题待处理")
    others[1].setText("有未提交草稿")
    bar.show()
    bar.resize(bar.sizeHint().width() - total.sizeHint().width() // 3, bar.height())
    _settle(app)
    assert total.width() < total.sizeHint().width()
    assert total.shown() != total.text()
    for label in others:
        assert label.width() >= label.fontMetrics().horizontalAdvance(label.text())
        assert label.shown() == label.text()
    bar.close()


# ---- 顶栏 ---------------------------------------------------------------------
def _header(app, width: int) -> WorkbenchHeader:
    header = WorkbenchHeader()
    header.title_label.setText("The Harbourmaster's Daughter and Other Stories")
    header.stage_bar.set_stages({"current": "translate", "steps": [
        {"id": step, "label": i18n.tr(stage_model.STEP_LABELS[step]),
         "short_label": i18n.tr(stage_model.STEP_SHORT_LABELS[step]), "state": state}
        for step, state in (("prepare", stage_model.DONE), ("translate", stage_model.DONE),
                            ("review", stage_model.ATTENTION), ("deliver", stage_model.TODO))]})
    header.stage_bar.set_active_page("translate")
    header.start_button.hide()
    header.pause_button.hide()
    header.run_status.hide()
    header.stage_action_button.setText(i18n.tr('继续处理 {v0} 个必须处理的问题', v0=2))
    header.stage_action_button.show()
    header.resize(width, header.HEIGHT)
    header.show()
    _settle(app)
    return header


@pytest.mark.parametrize("language", LANGS)
def test_steps_shrink_to_numbers_before_the_main_button_loses_its_words(app, language):
    """窄到放不下时步骤先只写序号，主按钮仍读得出要做什么；拉宽后名字都回来。"""
    _speak(app, language)
    header = _header(app, 2000)
    steps, action = header.stage_bar.steps, header.stage_action_button
    names = [button.visible_label() for button in steps.values()]
    assert not any(name.isdigit() for name in names)
    # 刚好少到放不下名字的宽度：和字体有关，所以现算。
    margins = header.layout().contentsMargins()
    header.setMinimumWidth(0)
    header.resize(margins.left() + header.TITLE_ROOM[0] + header.stage_bar.full_width()
                  + header._tail_floor() + 2 * header.layout().spacing() + margins.right(),
                  header.HEIGHT)
    _settle(app)
    assert [button.visible_label() for button in steps.values()] == ["1", names[1], "3", "4"]
    assert action.width() >= min(header.ACTION_ROOM, action.sizeHint().width())
    assert header.title_label.width() >= header.TITLE_ROOM[1]
    assert steps["review"].accessibleName(), "名字仍在读屏名称和提示里"
    header.resize(2000, header.HEIGHT)
    _settle(app)
    assert [button.visible_label() for button in steps.values()] == names, "拉宽后要能回来"
    header.close()


# ---- 审校页 -------------------------------------------------------------------
def _on_screen(widget, root) -> QRect:
    """真正画出来的那一块：滚到视口外面的部分不算。"""
    box = widget.visibleRegion().boundingRect()
    return QRect(widget.mapTo(root, box.topLeft()), box.size()) if box.isValid() else QRect()


@pytest.mark.parametrize("height", (430, 560, 760))
@pytest.mark.parametrize("language", ("zh-CN", "en", "ar"))
def test_nothing_that_scrolls_is_drawn_over_the_review_footer(app, language, height):
    _speak(app, language)
    panel = _panel(_item())
    panel.resize(720, height)
    _settle(app)
    bar = panel.content_scroll.verticalScrollBar()
    footer = _on_screen(panel.action_bar, panel)
    assert footer.height() == panel.action_bar.HEIGHT
    for at in (0, bar.maximum() // 2, bar.maximum()):
        bar.setValue(at)
        _settle(app)
        for widget in (panel.ai_explain_button, panel.content_scroll.viewport(), panel.hint):
            assert not _on_screen(widget, panel).intersects(footer)
    # 滚到底，「AI 解读」整行都在底栏上面。
    assert _on_screen(panel.ai_explain_button, panel).height() == panel.ai_explain_button.height()
    shown = [button for button in panel.action_bar._actions if button.isVisible()]
    boxes = [_on_screen(button, panel) for button in shown]
    assert not any(one.intersects(two) for i, one in enumerate(boxes) for two in boxes[i + 1:])
    panel.close()


# ---- 准备页 -------------------------------------------------------------------
def _lines(dock) -> list[int]:
    """最左边一列里和纸色不同的行，也就是横线。"""
    image = dock.grab().toImage()
    ratio, x = image.devicePixelRatio(), 3
    paper = image.pixelColor(x, image.height() - 3)
    return [round(y / ratio) for y in range(image.height()) if image.pixelColor(x, y) != paper]


def test_the_hairline_sits_above_the_reminder_on_the_prepare_page(app):
    host = QWidget()
    panel = TaskSetupPanel()
    QVBoxLayout(host).addWidget(panel)
    host.resize(1000, 640)
    host.show()
    hint, footer = panel.review_family_hint, panel.footer_bar
    dock = footer.parentWidget()
    _settle(app)
    height = dock.height()
    assert _lines(dock) == [0], "没有提醒时只有底栏上面那一条"
    hint.set_hint({"show": True, "family": "deepseek", "suggestion": {}})
    _settle(app)
    assert hint.parentWidget() is dock and dock.height() > height
    assert hint.mapTo(dock, QPoint(0, 0)).y() < footer.y()
    assert _lines(dock) == [0], "一整块只有一条线，在提醒上面"
    host.close()


def test_the_hairline_sits_above_the_note_on_the_review_page(app):
    panel = _panel(_item())
    panel.resize(720, 560)
    _settle(app)
    dock = panel.footer_dock
    assert panel.hint.isVisible() and panel.hint.y() < panel.action_bar.y()
    assert _lines(dock) == [0]
    panel.close()
    empty = _panel()
    _settle(app)
    assert not empty.footer_dock.isVisible(), "没有选中的项就没有底栏，也不留一条线"
    empty.close()
