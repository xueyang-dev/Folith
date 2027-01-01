"""#945: the prepare page and the settings window in the redesigned layout.

What must hold however they are drawn: no internal benchmark note on the page, everything
works from the keyboard, the wording for an inherited connection never reaches the saved
value, and right-to-left mirrors the whole layout.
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

from PySide6.QtCore import QPoint, QRect, Qt  # noqa: E402
from PySide6.QtGui import QFont  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QWidget  # noqa: E402

from folith.qt import adapter, components, i18n, setting_rows, style, theme  # noqa: E402
from folith.qt.layout_direction import set_layout_direction  # noqa: E402
from folith.qt.dialogs import EngineDialog  # noqa: E402
from folith.qt.mode_switch import ModeSwitch  # noqa: E402
from folith.qt.setting_rows import PickerLine, RowPicker  # noqa: E402
from folith.qt.setup_panel import TaskSetupPanel  # noqa: E402
from folith.qt.workers import TaskRunner  # noqa: E402


@pytest.fixture(autouse=True)
def _isolate_qt_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("FOLITH_QT_SETTINGS_DIR", str(tmp_path / "settings"))


@pytest.fixture()
def app():
    instance = QApplication.instance() or QApplication([])
    style.set_current_theme("light")
    style.apply_theme(instance, "light")
    yield instance


@pytest.fixture()
def arabic(app):
    previous = i18n.language()
    i18n.set_language("ar")
    set_layout_direction(app, Qt.LayoutDirection.RightToLeft)
    yield app
    set_layout_direction(app, Qt.LayoutDirection.LeftToRight)
    i18n.set_language(previous)


def _settle(app, rounds: int = 5) -> None:
    for _ in range(rounds):
        app.processEvents()


def _panel(app, size=(1160, 820)) -> TaskSetupPanel:
    panel = TaskSetupPanel()
    panel.set_choices(adapter.setup_choices())
    panel.load({"filename": "book.docx", "is_docx": True})
    panel.resize(*size)
    panel.show()
    _settle(app)
    return panel


def _settings(app, page: str = "general", **config) -> EngineDialog:
    dialog = EngineDialog(adapter.EngineConfig(target_lang="简体中文", **config), TaskRunner())
    dialog.show()
    dialog.show_page(page)
    _settle(app)
    return dialog


# ------------------------------------------------------------------ 准备页 ----

def test_no_internal_benchmark_note_or_repository_path_on_the_page(app):
    """译者用不到内部测量，更不该在界面里看到仓库路径。"""
    panel = _panel(app)
    try:
        said = []
        for widget in [panel, *panel.findChildren(QWidget)]:
            said += [widget.toolTip(), widget.accessibleName(), widget.accessibleDescription()]
            if isinstance(widget, (QLabel, QPushButton)):
                said.append(widget.text())
        joined = "\n".join(said)
        assert "标准" in joined, "没有读到页面上的文字，这条检查就不算数"
        for inner in ("Bench", "bench", "docs/", ".md", "实测"):
            assert inner not in joined, inner
        assert "mode_bench" not in adapter.setup_choices()
    finally:
        panel.close()


def test_mode_switch_is_driven_by_the_arrow_keys(app):
    panel = _panel(app)
    try:
        switch = panel.mode_selector
        switch.button("标准").click()
        assert switch.value() == "标准"
        button = switch.button("标准")
        button.setFocus()
        picked = []
        switch.changed.connect(picked.append)
        QTest.keyClick(button, Qt.Key.Key_Right)
        _settle(app)
        assert switch.value() == "学术增强"
        assert picked == ["学术增强"]
        assert panel.payload()["strategy_preset"] == "学术增强"
    finally:
        panel.close()


def test_mode_switch_shows_no_choice_for_a_custom_configuration(app):
    switch = ModeSwitch()
    switch.set_options([{"key": "a", "label": "甲", "steps": (("审校", True),)},
                        {"key": "b", "label": "乙"}])
    changes = []
    switch.changed.connect(changes.append)
    switch.set_value("a")
    assert switch.steps() == {"审校": True}
    switch.set_value("")
    assert switch.value() == "" and switch.steps() == {}
    assert not any(switch.button(key).isChecked() for key in switch.options())
    assert changes == [], "程序设置取值不算用户改过"
    switch.button("b").click()
    assert changes == ["b"]


def test_one_solid_button_on_the_page(app):
    panel = _panel(app)
    try:
        solid = [button for button in panel.findChildren(QPushButton)
                 if button.isVisible() and button.property("kind") == "primary"]
        assert solid == [panel.start_button]
    finally:
        panel.close()


def test_a_connection_problem_is_said_next_to_the_start_button(app):
    """还没配好模型时，原因和「设置连接…」直接写在底栏里，不藏起来。"""
    panel = _panel(app)
    try:
        panel.set_connection_problem("还没有可用的模型连接")
        _settle(app)
        assert panel.connection_note.isVisible()
        assert "还没有可用的模型连接" in panel.connection_note.text()
        assert panel.connection_button.isVisible()
        panel.set_connection_problem("")
        _settle(app)
        assert not panel.connection_note.isVisible()
        assert not panel.connection_button.isVisible()
    finally:
        panel.close()


# -------------------------------------------------------------------- 设置 ----

def test_the_settings_list_is_driven_by_the_arrow_keys_and_stops_at_the_ends(app):
    dialog = _settings(app)
    try:
        keys = [key for key, _icon, _label in dialog.PAGES]
        assert list(dialog.tab_buttons) == keys
        dialog.tab_buttons["general"].setFocus()
        QTest.keyClick(dialog.tab_buttons["general"], Qt.Key.Key_Down)
        _settle(app)
        assert dialog.stack.currentWidget() is dialog.pages["models"]
        assert dialog.tab_buttons["models"].isChecked()
        dialog.show_page("about")
        dialog.tab_buttons["about"].setFocus()
        QTest.keyClick(dialog.tab_buttons["about"], Qt.Key.Key_Down)
        _settle(app)
        assert dialog.stack.currentWidget() is dialog.pages["about"], "到头就停，不绕回第一页"
    finally:
        dialog.close()


def test_the_footer_appears_only_where_there_is_something_to_save(app):
    dialog = _settings(app)
    try:
        for key in dialog.pages:
            dialog.show_page(key)
            _settle(app, 2)
            assert dialog.plane.footer.isVisible() == (key == "models"), key
    finally:
        dialog.close()


def test_same_as_translation_is_only_wording(app):
    """「跟随翻译」是显示文字；存下来的仍是空值，代表没有单独选过。"""
    dialog = _settings(app, "models", provider="OpenAI", model="m", api_key="k")
    try:
        box = dialog.connection_library.selectors["reviewer"]
        assert box.currentText() == "跟随翻译"
        assert box.currentData() == ""
        collected = dialog._collect()
        assert collected.reviewer_mode == "same"
        assert "跟随翻译" not in repr(collected)
    finally:
        dialog.close()


def test_the_privacy_mode_keeps_its_full_explanation(app):
    dialog = _settings(app)
    try:
        row = dialog.privacy_mode_switch.parentWidget()
        while not isinstance(row, components.FormRow):
            row = row.parentWidget()
        assert row.isVisible()
        assert row.title_label.text() == "零出境隐私模式"
        assert row.hint_label.isVisible() and len(row.hint_label.text()) > 20
    finally:
        dialog.close()


def test_default_delivery_chips_save_the_same_fields_as_before(app):
    dialog = _settings(app, "defaults")
    try:
        before = dialog._collect()
        chips = dialog.delivery_defaults.chips
        for name, chip in chips.items():
            assert chip.accessibleName(), name
            assert chip.focusPolicy() & Qt.FocusPolicy.TabFocus, name
        chip = dialog.deliver_epub_box
        chip.setFocus()
        QTest.keyClick(chip, Qt.Key.Key_Space)
        after = dialog._collect()
        assert after.deliver_epub is (not before.deliver_epub)
        assert after.deliver_plain_docx == before.deliver_plain_docx
        assert after.deliver_pdf == before.deliver_pdf
    finally:
        dialog.close()


@pytest.mark.parametrize("text", ["Modellanbieter", "مزوّد الطراز", "模型提供商"])
def test_a_segment_is_wide_enough_for_its_bold_label(app, text):
    """选中的一段是粗体；宽度按常规字重算时，德语和阿拉伯语末尾会被切掉一点。"""
    from PySide6.QtGui import QFont, QFontMetrics

    control = style.SegmentedControl([("a", text), ("b", "x")])
    control.show()
    _settle(app)
    try:
        button = control.button("a")
        bold = QFont(button.font())
        bold.setWeight(QFont.Weight.DemiBold)
        padding = 2 * theme.SPACE["md"] + 2
        assert button.width() >= QFontMetrics(bold).horizontalAdvance(text) + padding
    finally:
        control.close()


# ---------------------------------------------------------------- 从右到左 ----

def test_right_to_left_mirrors_the_settings_window(arabic):
    dialog = _settings(arabic, "models")
    try:
        nav = dialog.nav.mapTo(dialog, QPoint(0, 0)).x()
        plane = dialog.plane.mapTo(dialog, QPoint(0, 0)).x()
        assert plane < nav, "页面列表在右边"
        assert nav + dialog.nav.width() == dialog.width()
    finally:
        dialog.close()


def test_row_text_follows_the_interface_not_its_own_script(arabic):
    """阿拉伯语界面里一行拉丁文字（模型名、「MTI …」）也靠右，和旁边的行对齐。"""
    row = components.FormRow("gpt-model · OpenAI", QLabel("x"), hint="Latin only")
    try:
        for label in (row.title_label, row.hint_label):
            assert label.alignment() & Qt.AlignmentFlag.AlignRight
            assert label.alignment() & Qt.AlignmentFlag.AlignAbsolute
        arrow = setting_rows.DirectionArrow()
        assert arrow.layoutDirection() == Qt.LayoutDirection.RightToLeft
        mirrored = arrow.grab().toImage()
        arrow.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        assert arrow.grab().toImage() != mirrored, "箭头要指向译文那一边"
    finally:
        row.deleteLater()


@pytest.mark.parametrize("stretch", [100, 130, 200])
@pytest.mark.parametrize("language", ["en", "de", "es", "fr", "ru"])
def test_long_languages_fit_the_smallest_settings_window(app, monkeypatch, language, stretch):
    """字体更宽的系统上也一样：最小窗口跟着内容变宽。"""
    from folith.qt import settings_nav

    original = style.font_for

    def wider(name):
        font = QFont(original(name))
        font.setStretch(stretch)
        return font

    monkeypatch.setattr(style, "font_for", wider)
    # 离屏平台的屏幕只有 800 px 宽，这里要的是「屏幕放得下」的情形。
    monkeypatch.setattr(settings_nav, "available_area", lambda _widget: QRect(0, 0, 1920, 1080))
    previous = i18n.language()
    i18n.set_language(language)
    dialog = _settings(app)
    try:
        dialog.resize(dialog.minimumSize())
        for key, page in dialog.pages.items():
            dialog.show_page(key)
            _settle(app)
            assert dialog.width() == dialog.minimumWidth(), "换页不改变窗口大小"
            assert page.horizontalScrollBar().maximum() == 0, (language, key)
            room = page.viewport().width()
            for row in page.findChildren(components.FormRow):
                if not row.isVisible():
                    continue
                title = row.title_label
                assert title.height() >= title.heightForWidth(title.width()), (
                    language, key, title.text())
                end = row.mapTo(page.viewport(), QPoint(row.width(), 0)).x()
                assert end <= room, (language, key, title.text())
    finally:
        dialog.close()
        i18n.set_language(previous)


@pytest.mark.parametrize("stretch", [100, 130, 145])
def test_connection_rows_grow_with_their_wrapped_summary(app, monkeypatch, stretch):
    """摘要折成两行时行也要变高；滚到底是最后一行，不是一片空白。"""
    original = style.font_for

    def wider(name):
        font = QFont(original(name))
        font.setStretch(stretch)
        return font

    monkeypatch.setattr(style, "font_for", wider)
    dialog = _settings(app, "models")
    library = dialog.connection_library
    try:
        for index in range(12):
            library.profiles.append({
                "id": f"long-{index}", "name": f"连接 {index}", "provider": "DeepSeek",
                "model": "a-rather-long-model-name " * (1 + index % 4), "models": [],
                "api_key": "", "base_url": ""})
        library.refresh()
        _settle(app)
        heights = set()
        for row, _words in library._entries:
            summary = row.findChild(QLabel, "connectionSummary")
            assert summary.height() >= summary.heightForWidth(summary.width()), "第二行被切掉"
            heights.add(row.height())
        assert len(heights) > 1, "这组数据里应当有折行的和不折行的"
        last = library._entries[-1][0]
        assert library.rows.height() == last.geometry().bottom() + 1, "最后一行下面没有空白"
        bar = library.list_scroll.verticalScrollBar()
        bar.setValue(bar.maximum())
        _settle(app)
        bottom = last.mapTo(library.list_scroll.viewport(), QPoint(0, last.height())).y()
        assert bottom == library.list_scroll.viewport().height()
        # 搜索只剩一行时，下面的控件不动。
        height = library.list_scroll.maximumHeight()
        library.search.setText("连接 3")
        _settle(app)
        assert library.list_scroll.maximumHeight() == height
    finally:
        dialog.close()


def test_names_give_way_before_the_fixed_choice_at_the_end_of_a_row(app):
    """差几像素时只省略连接名和模型名，思考强度仍写全；拉宽后都回来。"""
    pickers = [RowPicker(floor=60), RowPicker(floor=60), RowPicker()]
    for picker, text in zip(pickers, ("Ollama (11500)", "llama3.2", "Provider default")):
        picker.addItem(text)
    line = PickerLine(*pickers)
    line.show()
    _settle(app)
    full = [picker.sizeHint().width() for picker in pickers]
    whole = line.sizeHint().width()

    def at(width: int) -> list[int]:
        line.resize(width, 40)
        _settle(app)
        assert line.sizeHint().width() == whole, "要多宽不受当前宽度影响"
        return [picker.width() for picker in pickers]

    assert at(whole) == full
    assert at(whole - 10) == [full[0] - 10, *full[1:]]
    floors = [picker.minimumSizeHint().width() for picker in pickers]
    spare = whole - sum(full)
    assert at(spare + floors[0] + floors[1] + full[2]) == [floors[0], floors[1], full[2]]
    assert at(spare + floors[0] + floors[1] + full[2] - 10) == [floors[0], floors[1], full[2] - 10]
    assert at(whole + 100) == full
    line.close()


def test_every_colour_on_these_pages_is_a_theme_token():
    """样式里不写散落的颜色值：换主题时才会一起换。"""
    import re

    for name in ("setting_style", "settings_nav", "setting_rows", "setup_footer",
                 "mode_switch", "format_chips", "delivery_defaults"):
        source = (ROOT / "folith" / "qt" / f"{name}.py").read_text(encoding="utf-8")
        assert not re.findall(r"#[0-9a-fA-F]{6}\b", source), name
    for theme_name in theme.theme_names():
        assert "library-raise" in theme.tokens(theme_name)


def test_usage_cap_keyboard_reveals_editor_above_footer(app):
    panel = _panel(app, size=(980, 720))
    try:
        panel.advanced_toggle.setChecked(True)
        _settle(app)
        trigger = panel.usage_cap_choice
        trigger.setFocus(Qt.FocusReason.TabFocusReason)
        QTest.keyClick(trigger, Qt.Key.Key_Down)
        popup = app.activePopupWidget()
        if popup is not None:                  # macOS opens the list first
            QTest.keyClick(trigger.view(), Qt.Key.Key_Down)
            QTest.keyClick(trigger.view(), Qt.Key.Key_Return)
        assert trigger.value() == "fixed"
        _settle(app)
        editor = panel.usage_cap_panel
        assert editor.calls_edit.hasFocus()
        viewport = panel.scroll.viewport()
        for control in (trigger, editor.calls_edit, editor.tokens_edit):
            bounds = QRect(control.mapTo(viewport, QPoint()), control.size())
            assert viewport.rect().contains(bounds), (control, bounds)
        editor.calls_edit.setText("0")
        assert panel.block_invalid_usage_cap()
        _settle(app)
        assert editor.note_label.isVisible() and editor.calls_edit.hasFocus()
        editor.calls_edit.setText("50")
        _settle(app)
        assert not panel.block_invalid_usage_cap()
        assert editor.caps == {"max_calls": 50, "max_tokens": None}
    finally:
        panel.close()


def test_two_connections_and_inherited_roles_fit_in_russian(app):
    previous = i18n.language()
    i18n.set_language("ru")
    profiles = [dict(id=key, name=key, provider="OpenAI", model="gpt-4.1", api_key="")
                for key in ("primary", "backup")]
    dialog = _settings(app, "models", connections=profiles,
                       connection_roles={"translation": "primary", "reviewer": "backup"})
    try:
        dialog.resize(720, 480)
        _settle(app)
        lib = dialog.connection_library
        assert lib.search.isVisible()
        assert lib.inherited_models["auxiliary"].fullText() == "gpt-4.1"
        assert dialog.pages["models"].horizontalScrollBar().maximum() == 0
    finally:
        dialog.close()
        i18n.set_language(previous)
