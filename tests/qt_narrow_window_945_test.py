"""窗口缩到最窄（720 px）时，工作台、审校页和准备页的字不能被切掉、控件不能互相盖住。

字体在各个系统上宽窄不同，这里一律按字体的实际宽度比较，不写死像素。
"""
from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["FOLITH_QT_NONINTERACTIVE"] = "1"
pytest.importorskip("PySide6")

from PySide6.QtCore import QPoint, QRect, QSettings, Qt  # noqa: E402
from PySide6.QtGui import QFont, QFontMetrics  # noqa: E402
from PySide6.QtWidgets import QApplication, QVBoxLayout, QWidget  # noqa: E402

from folith.qt import i18n, stage as stage_model, style, workbench_footer  # noqa: E402
from folith.qt.setup_panel import TaskSetupPanel  # noqa: E402
from folith.qt.workbench_header import WorkbenchHeader  # noqa: E402
from tests.qt_review_layout_a11y_test import _item, _panel  # noqa: E402
from tests.qt_workbench_layout_test import make  # noqa: E402,F401
from folith.qt.layout_direction import set_layout_direction  # noqa: E402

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
    set_layout_direction(app, Qt.LayoutDirection.LeftToRight)
    i18n.set_language("zh-CN")


def _settle(app) -> None:
    for _ in range(6):
        app.processEvents()


def _speak(app, language: str) -> None:
    i18n.set_language(language)
    set_layout_direction(app, Qt.LayoutDirection.RightToLeft if language == "ar"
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


def _bar(app):
    class Bench:
        job_id, _save_status, _dirty, _draft_count = "", "", False, 0

        def _show_word_count(self) -> None: ...

    bench = Bench()
    bar = workbench_footer.build(bench)
    bench.word_total_label.setText("原文 12,462 词 · 已译 100% · 已审校 36%",
                                   "已译 100% · 已审校 36%", "已译 100%")
    bench.word_pending_label.setText("还有 12 个问题待处理")
    bench.save_state_label.setText("有未提交草稿")
    bar.show()
    _settle(app)
    margins, gaps = bar.layout().contentsMargins(), 2 * bar.layout().spacing()
    return (bar, margins.left() + margins.right() + gaps, bench.word_total_label,
            bench.word_pending_label, bench.save_state_label)


def test_the_word_count_gives_way_first_then_the_longer_status(app):
    bar, chrome, total, pending, saved = _bar(app)
    full = pending.sizeHint().width() + saved.sizeHint().width()

    def at(width: int) -> list[str]:
        bar.resize(chrome + width, bar.height())
        _settle(app)
        assert max(total.geometry().right(), pending.geometry().right()) <= bar.width()
        assert total.width() + pending.width() + saved.width() <= width
        return [label.shown() for label in (total, pending, saved)]

    whole = [total.text(), pending.text(), saved.text()]
    assert at(full + total.sizeHint().width() + 40) == whole
    # 字数刚好只剩最短的一句，另外两段仍完整。
    assert at(full + total.least()) == ["已译 100%", *whole[1:]]
    # 再窄：长的那段省略，短的仍完整，字数还在。
    shown = at(full + total.least() - 20)
    assert shown[0] == "已译 100%" and shown[1].endswith("…") and shown[2] == whole[2]
    assert pending.toolTip() == whole[1]
    # 极窄也都还看得见。
    assert all(at(total.least() * 3))
    assert at(full + total.sizeHint().width() + 40) == whole, "拉宽后都要回来"
    bar.close()


def _ink(label) -> tuple[int, int]:
    """文字实际画到的最左和最右一列。"""
    image = label.grab().toImage()
    paper, ratio = image.pixelColor(0, 0), image.devicePixelRatio()
    columns = [x for x in range(image.width())
               if any(image.pixelColor(x, y) != paper for y in range(image.height()))]
    return round(columns[0] / ratio), round(columns[-1] / ratio)


@pytest.mark.parametrize("language", LANGS)
def test_footer_texts_stay_inside_their_labels_in_the_narrowest_workbench(make, app, language):  # noqa: F811
    view = make(language, width=720)
    assert view.width() == 720
    view.word_pending_label.setText(i18n.tr('还有 {v0} 个问题待处理', v0=12))
    view.save_state_label.setText(i18n.tr('有未提交草稿'))
    _settle(app)
    for label in (view.word_total_label, view.word_pending_label, view.save_state_label):
        shown, room = label.shown(), label.width()
        assert shown and label.fontMetrics().horizontalAdvance(shown) <= room, (shown, room)
        if shown != label.text():
            assert label.toolTip() == label.text(), "没写全时，完整的一句在悬停提示里"


@pytest.mark.parametrize("language", ("zh-CN", "en", "ar"))
def test_footer_text_starts_at_the_reading_side_of_a_wide_label(app, language):
    """标签比文字宽时，从右到左的界面靠右画，其余靠左。"""
    _speak(app, language)
    label = workbench_footer.FooterText()
    label.setText(i18n.tr('有未提交草稿'))
    label.resize(label.width_of(label.text()) + 60, 36)
    label.show()
    _settle(app)
    left, right = _ink(label)
    blank = (left, label.width() - 1 - right)
    start, end = reversed(blank) if language == "ar" else blank
    assert start <= 4 and end >= 50, blank
    label.close()


def test_a_cut_off_status_can_be_read_in_full_from_its_tooltip(app):
    label = workbench_footer.FooterText()
    label.setText("保存失败：磁盘空间不足，请清理后重试")
    label.show()
    label.resize(60, 36)
    _settle(app)
    assert label.shown().endswith("…") and label.toolTip() == label.text()
    label.resize(label.width_of(label.text()), 36)
    _settle(app)
    assert (label.shown(), label.toolTip()) == (label.text(), "")
    label.close()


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
    header.stage_action_button.setText(i18n.tr('继续处理 {v0} 个必须处理的问题', v0=2),
                                       i18n.tr('处理（{v0}）', v0=2))
    header.stage_action_button.show()
    header.resize(width, header.HEIGHT)
    header.show()
    _settle(app)
    return header


@pytest.mark.parametrize("language", LANGS)
def test_steps_shrink_to_numbers_before_the_main_button_loses_its_words(app, language):
    """窄到连短句都放不下时步骤只写序号，主按钮仍写全短句；拉宽后名字都回来。"""
    _speak(app, language)
    header = _header(app, 2000)
    steps, action = header.stage_bar.steps, header.stage_action_button
    names = [button.visible_label() for button in steps.values()]
    assert not any(name.isdigit() for name in names)
    # 刚好少到放不下名字的宽度：和字体有关，所以现算。
    margins = header.layout().contentsMargins()
    header.setMinimumWidth(0)
    header.resize(margins.left() + header.TITLE_ROOM[0] + header.stage_bar.full_width()
                  + header._tail_need(brief=True) + 2 * header.layout().spacing()
                  + margins.right() - 1, header.HEIGHT)
    _settle(app)
    assert [button.visible_label() for button in steps.values()] == ["1", names[1], "3", "4"]
    assert action.shown() == i18n.tr('处理（{v0}）', v0=2)
    assert action.width() >= action.width_for(True)
    assert header.title_label.width() >= header.TITLE_ROOM[1]
    assert steps["review"].accessibleName(), "名字仍在读屏名称和提示里"
    header.resize(2000, header.HEIGHT)
    _settle(app)
    assert [button.visible_label() for button in steps.values()] == names, "拉宽后要能回来"
    header.close()


#: 审校投影会推荐的每一种动作（中文原文，和 ``workbench_view._primary_action`` 一致）。
ACTIONS = (("handle_finding", "继续处理 12 个必须处理的问题"), ("handle_finding", "检查 12 个建议"),
           ("review_segments", "重试失败的 12 段"), ("review_segments", "重新审校 12 段"),
           ("review_segments", "审校尚未完成的 12 段"))


def _recommended(kind: str, label: str) -> dict:
    return stage_model._action({"primary_action": {
        "kind": kind, "label": label, "item_id": "f1", "segment_ids": [1]}}, {}, stage_model.REVIEW)


@pytest.fixture()
def wide_font(app, monkeypatch):
    """每个字宽 1.3 倍：Windows 的界面字体比 macOS 宽，这里再多留一些。"""
    plain = style.font_for

    def wide(*args, **kwargs):
        font = QFont(plain(*args, **kwargs))
        font.setLetterSpacing(QFont.SpacingType.PercentageSpacing, 130)
        return font

    monkeypatch.setattr(style, "font_for", wide)
    sample = "Resolve required issues"
    ratio = (QFontMetrics(wide("light")).horizontalAdvance(sample)
             / QFontMetrics(plain("light")).horizontalAdvance(sample))
    assert 1.25 < ratio < 1.4, ratio
    app.setFont(wide("light"))
    style.apply_theme(app, "light")


#: 打开过准备页后窗口最窄 836；没打开过时能到 720，那里只按系统字体的宽度查。
@pytest.mark.parametrize(("width", "font"), ((836, "wide_font"), (720, "app")))
@pytest.mark.parametrize("language", LANGS)
def test_the_main_button_says_the_action_and_the_count_in_a_narrow_window(
        request, make, language, width, font):  # noqa: F811
    request.getfixturevalue(font)
    view = make(language, width=width)
    button = view.stage_action_button
    actions = [_recommended(*action) for action in ACTIONS] + [
        stage_model._action({}, {}, stage_model.REVIEW),
        stage_model._action({}, {"can_deliver": True}, stage_model.DELIVER)]
    for action in actions:
        view._stage_action = action
        view._sync_stage_action()
        _settle(QApplication.instance())
        full, short, shown = action["label"], action["short_label"], button.shown()
        assert button.isVisible() and short
        assert shown in (full, short), (shown, button.width())
        assert button.width() >= button.width_for(shown != full), "字没有写全"
        assert view.header.rect().contains(
            QRect(button.mapTo(view.header, QPoint(0, 0)), button.size()))
        if "12" in full:
            assert "12" in shown
        assert button.toolTip() == button.accessibleName() == full


@pytest.mark.parametrize("language", LANGS)
def test_the_main_button_says_the_whole_sentence_when_there_is_room(make, wide_font, language):  # noqa: F811
    view = make(language, width=836)
    view._stage_action = action = _recommended(*ACTIONS[0])
    view._sync_stage_action()
    for width, whole in ((1700, True), (836, False), (1700, True)):
        view.resize(width, 860)
        _settle(QApplication.instance())
        assert view.stage_action_button.shown() == action["label" if whole else "short_label"]


def test_every_recommended_review_action_has_a_short_form():
    """``_primary_action`` 换了说法、短句没跟上时，这里先失败。"""
    from folith import workbench_view

    item = {"id": "x", "severity": "blocking"}
    ready = {"failed_segment_ids": [], "stale_segment_ids": [], "missing_segment_ids": []}
    cases = [(dict(ready, failed_segment_ids=[1, 2]), {}, []),
             (dict(ready, stale_segment_ids=[1, 2]), {}, []),
             (dict(ready, missing_segment_ids=[1, 2]), {}, []),
             (ready, {"blocking": 2}, [item]),
             (ready, {"actionable": 2}, [dict(item, severity="actionable")])]
    for readiness, counts, items in cases:
        primary = workbench_view._primary_action(readiness, counts, items)
        short = _recommended(primary["kind"], primary["label"])["short_label"]
        assert "2" in short and len(short) < len(primary["label"])


# ---- 首次引导 -----------------------------------------------------------------
@pytest.fixture()
def guide(app, monkeypatch, tmp_path):
    from folith.qt import adapter, dialog_fit, dialogs, onboarding, preferences
    from folith.qt.workers import TaskRunner

    store = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    monkeypatch.setattr(preferences, "settings", lambda: store)
    monkeypatch.setattr(adapter.core, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(adapter.core, "load_ocr_online_config", lambda *a, **k: {})
    opened = []

    def build(language: str, area: QRect):
        monkeypatch.setattr(dialog_fit, "available_area", lambda _widget: area)
        _speak(app, language)
        form = dialogs.EngineDialog(adapter.EngineConfig(), TaskRunner())
        wizard = onboarding.WelcomeDialog(form)
        opened.extend((wizard, form))
        wizard.show()
        wizard.go(1)
        _settle(app)
        return wizard, form.connection_library

    yield build
    for window in opened:
        window.close()
        window.deleteLater()
    app.processEvents()


@pytest.mark.parametrize("language", LANGS)
def test_the_connect_step_opens_tall_enough_to_need_no_scrolling(guide, language):
    wizard, library = guide(language, QRect(0, 0, 2400, 1400))
    assert library.editor_scroll.verticalScrollBar().maximum() == 0
    assert _on_screen(library.models, wizard).height() == library.models.height()
    # 只加到够用：滚动区里最多空出一行。
    spare = library.editor_scroll.height() - library.editor_scroll.widget().sizeHint().height()
    assert spare <= library.models.height()


@pytest.mark.parametrize("language", ("zh-CN", "fr", "ar"))
def test_a_short_screen_scrolls_the_connect_step_and_shows_there_is_more(app, guide, language):
    area = QRect(0, 0, 1600, 640)
    wizard, library = guide(language, area)
    assert area.contains(wizard.frameGeometry())
    bar, fade = library.editor_scroll.verticalScrollBar(), library.editor_fade
    assert bar.maximum() > 0 and fade.edges() == (False, True), "下沿淡出：下面还有"
    bar.setValue(bar.maximum())
    _settle(app)
    assert fade.edges() == (True, False)
    assert _on_screen(library.models, wizard).height() == library.models.height()


@pytest.mark.parametrize("language", LANGS)
def test_guide_step_names_wrap_instead_of_being_cut(app, wide_font, guide, language):  # noqa: F811
    wizard, _library = guide(language, QRect(0, 0, 2400, 1400))
    for index in range(4):
        wizard.go(index)
        _settle(app)
        for _number, name in wizard.step_labels:
            advance = name.fontMetrics().horizontalAdvance
            assert max(advance(word) for word in name.text().split()) <= name.width()
            assert name.height() >= name.heightForWidth(name.width())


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


def test_shared_layout_direction_helper_switches_app_and_widget(app):
    from folith.qt.layout_direction import set_layout_direction

    host = QWidget()
    host.show()
    app.processEvents()
    try:
        set_layout_direction(host, Qt.LayoutDirection.RightToLeft)
        assert host.layoutDirection() == Qt.LayoutDirection.RightToLeft
        set_layout_direction(app, Qt.LayoutDirection.RightToLeft)
        assert app.layoutDirection() == Qt.LayoutDirection.RightToLeft
        set_layout_direction(app, Qt.LayoutDirection.LeftToRight)
        assert app.layoutDirection() == Qt.LayoutDirection.LeftToRight
    finally:
        host.close()
        host.deleteLater()
        app.processEvents()
