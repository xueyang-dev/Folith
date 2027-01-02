"""设置 / 诊断对话框的界面用例（排版、控件一致性、状态可见性）。

这一层钉住的是"看起来像软件"的具体条目，而不是像素：

* 表单标签在控件**上方**（旧界面的排版），不再用右对齐窄标签列；
* 所有复选框都用带自绘对勾的 `style.CheckBox`，且文字区不得被刷上页面底色；
* 独立审校模型：选"与翻译模型相同"时那组字段**收起**，选"单独配置"才出现；
* 外观页三张色卡是**可点选**的主题选择器（此前点了没反应），颜色仍来自 token；
* OCR 引擎显示中文标签，但 `_collect()` 交给核心的仍是 `online/tesseract/paddle`；
* 密钥输入有显示/隐藏按钮，且默认是隐藏（Password）回显。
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

from PySide6.QtCore import QPoint  # noqa: E402
from PySide6.QtWidgets import QLineEdit  # noqa: E402

from folith.qt import adapter, style, theme  # noqa: E402
from folith.qt.dialogs import DiagnosticsDialog, EngineDialog  # noqa: E402
from folith.qt.workers import TaskRunner  # noqa: E402


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication

    instance = QApplication.instance() or QApplication([])
    style.set_current_theme("light")
    style.apply_theme(instance, "light")
    yield instance


def _dialog(app, **config) -> EngineDialog:
    dialog = EngineDialog(adapter.EngineConfig(target_lang="简体中文", **config),
                          TaskRunner())
    dialog.show()
    for _ in range(5):
        app.processEvents()
    return dialog


def test_settings_rows_put_the_name_left_of_the_control(app):
    """设置的一行：左边是名称，右边是控件，控件的右端都停在同一条线上。"""
    from folith.qt import components
    dialog = _dialog(app)
    try:
        row = dialog.key_field.parentWidget()
        while row is not None and not isinstance(row, components.FormRow):
            row = row.parentWidget()
        assert row is not None, "API 密钥应在一行设置里"
        assert row.title_label.text() == "API 密钥"
        dialog.show_page("general")
        app.processEvents()
        page = dialog.pages["general"].widget()
        ends = set()
        for item in page.findChildren(components.FormRow):
            if not item.isVisible():
                continue
            last = item.layout().itemAt(item.layout().count() - 1).widget()
            assert item.title_label.mapTo(page, QPoint(0, 0)).x() \
                < last.mapTo(page, QPoint(0, 0)).x(), item.title_label.text()
            ends.add(last.mapTo(page, QPoint(last.width(), 0)).x())
        assert len(ends) == 1, ends
    finally:
        dialog.close()


def test_workspace_previews_select_and_restore_the_saved_mode(app, tmp_path, monkeypatch):
    from PySide6.QtCore import QSettings, Qt
    from PySide6.QtTest import QTest

    from folith.qt import preferences

    store = QSettings(str(tmp_path / "prefs.ini"), QSettings.Format.IniFormat)
    monkeypatch.setattr(preferences, "settings", lambda: store)
    store.setValue(preferences.WORKSPACE_KEY, "studio")
    dialog = _dialog(app)
    try:
        dialog.show_page("general")
        app.processEvents()
        picker = dialog.workspace_picker
        cat, studio = picker.workbench, picker.studio
        assert cat.text() == "传统 CAT" and studio.text() == "译社"
        assert cat.geometry().right() < studio.x()
        assert abs(cat.width() - studio.width()) <= 1
        for card in (cat, studio):
            assert card.isVisible() and not card.preview.isNull()
            assert card.height() >= card.heightForWidth(card.width())
            assert card.accessibleName() and card.accessibleDescription()
        assert studio.isChecked() and not cat.isChecked()
        QTest.mouseClick(cat, Qt.MouseButton.LeftButton, pos=QPoint(24, 24))
        assert cat.isChecked() and not studio.isChecked()
        assert store.value(preferences.WORKSPACE_KEY) == "workbench"
        cat.setFocus()
        QTest.keyClick(cat, Qt.Key.Key_Right)
        assert studio.isChecked() and not cat.isChecked()
        assert store.value(preferences.WORKSPACE_KEY) == "studio"
    finally:
        dialog.close()


def test_every_checkbox_uses_the_painted_checkmark_widget(app):
    dialog = _dialog(app)
    try:
        boxes = [dialog.auto_term_box, dialog.review_box, dialog.tm_box,
                 dialog.understanding_box, dialog.cleanup_box, dialog.report_box,
                 dialog.deliver_plain_box, dialog.deliver_bilingual_box,
                 dialog.deliver_terms_box, dialog.deliver_evidence_box,
                 dialog.deliver_pdf_box]
        for box in boxes:
            assert isinstance(box, style.CheckBox), type(box)
            assert "QCheckBox" in style.build_qss("light"), "复选框样式缺失"
    finally:
        dialog.close()


def test_reviewer_chooses_a_saved_connection(app):
    dialog = _dialog(app, provider="OpenAI", model="translation-model", api_key="key")
    try:
        library = dialog.connection_library
        assert library.selectors["reviewer"].currentData() == ""
        assert dialog._collect().reviewer_mode == "same"
        profile = dict(library.profiles[0], id="review", name="Review",
                       model="review-model", api_key="review-key")
        library.profiles.append(profile)
        library.refresh()
        selector = library.selectors["reviewer"]
        selector.setCurrentIndex(selector.findData("review"))
        collected = dialog._collect()
        assert collected.reviewer_mode == "separate"
        assert collected.reviewer_model == "review-model"
        assert collected.reviewer_api_key == "review-key"
        selector.setCurrentIndex(0)
        assert dialog._collect().reviewer_mode == "same"
    finally:
        dialog.close()


def test_connection_forwarding_markers_round_trip_through_the_dialog(app):
    """#1066/#1068: the dialog-owned forwarding marker follows the connection checkbox."""
    profile = {
        "id": "gw", "name": "magpie", "provider": "Local Gateway",
        "model": "gateway-model", "api_key": "",
        "base_url": "http://127.0.0.1:3425/v1", "may_forward": True,
    }
    reviewer = {
        "id": "rv", "name": "reviewer-gw", "provider": "Local Gateway",
        "model": "review-model", "api_key": "",
        "base_url": "http://127.0.0.1:3425/v1", "may_forward": True,
    }
    dialog = _dialog(
        app, provider="Local Gateway", model="gateway-model",
        base_url="http://127.0.0.1:3425/v1",
        connections=[profile, reviewer],
        connection_roles={"translation": "gw", "reviewer": "rv"},
        connection_models={"translation": "gateway-model", "reviewer": "review-model"},
        reviewer_mode="separate", reviewer_provider="Local Gateway",
        reviewer_model="review-model", reviewer_base_url="http://127.0.0.1:3425/v1",
    )
    try:
        collected = dialog._collect()
        assert collected.may_forward is True
        assert collected.reviewer_may_forward is True

        library = dialog.connection_library
        library.edit("gw")
        assert library.may_forward.isChecked() is True
        library.may_forward.setChecked(False)
        assert dialog._collect().may_forward is False

        library.edit("rv")
        assert library.may_forward.isChecked() is True
        library.may_forward.setChecked(False)
        assert dialog._collect().reviewer_may_forward is False
    finally:
        dialog.close()


def test_language_badges_preserve_labels_and_values(app):
    from folith.qt import i18n
    from folith.qt.language_picker import language_code

    assert language_code("English") == language_code("en") == "EN"
    assert language_code("简体中文") == language_code("繁体中文") == "ZH"
    assert language_code("中文 + English") == language_code("custom") == ""
    assert all(len(language_code(name)) == 2 for name in adapter.TARGET_LANGUAGES)
    dialog = _dialog(app)
    try:
        ui = dialog.language_box
        for code, label in i18n.available_languages():
            index = ui.findData(code)
            assert not ui.itemIcon(index).isNull()
            assert ui.itemText(index) == label
        assert ui.itemText(ui.findData("en")) == "English (exp.)"
        target = dialog.target_box
        target.setCurrentIndex(target.findText("English"))
        assert target.currentText() == "English"
        assert not target.itemIcon(target.findText("English")).isNull()
        ocr = dialog.ocr_language_box
        assert not ocr.itemIcon(ocr.findData("eng")).isNull()
        assert ocr.itemIcon(ocr.findData("chi_sim+eng")).isNull()
    finally:
        dialog.close()


def test_appearance_and_accent_are_independent(app):
    dialog = _dialog(app)
    try:
        assert [dialog.theme_box.itemData(i) for i in range(dialog.theme_box.count())] == [
            "system", "light", "dark"]
        dialog.theme_box.setCurrentIndex(dialog.theme_box.findData("dark"))
        dialog.accent_box.setCurrentIndex(dialog.accent_box.findData("green"))
        dialog.flush_preferences()
        assert dialog.theme_preference == "dark"
        before = theme.tokens("dark")
        theme.set_accent("green")
        after = theme.tokens("dark")
        assert after["accent"] != before["accent"]
        assert before["bg-selected"] != after["bg-selected"]
        assert before["focus-ring"] != after["focus-ring"]
        assert all(before[key] == after[key] for key in before
                   if key.startswith("bg-") and key != "bg-selected")
    finally:
        theme.set_accent("blue")
        dialog.close()


def test_ocr_backend_shows_labels_but_collects_core_values(app):
    dialog = _dialog(app)
    try:
        labels = [dialog.ocr_backend_box.itemText(i)
                  for i in range(dialog.ocr_backend_box.count())]
        values = [dialog.ocr_backend_box.itemData(i)
                  for i in range(dialog.ocr_backend_box.count())]
        assert values == ["online", "tesseract", "paddle"], values
        assert all(label != value for label, value in zip(labels, values)), labels
        dialog.ocr_backend_box.setCurrentIndex(values.index("tesseract"))
        assert dialog._collect().ocr_backend == "tesseract"
    finally:
        dialog.close()


def test_ocr_backend_labels_come_from_the_shared_source(app):
    """设置页与译前面板必须用**同一份**标签。

    这里曾是手抄的第二份副本（另写了一遍那三个元组），改一处漏一处 —— 而 `online`
    的含义在 VLM 迁移后变过一次，正是这种副本最容易把用户带偏。
    """
    dialog = _dialog(app)
    try:
        labels = [dialog.ocr_backend_box.itemText(i)
                  for i in range(dialog.ocr_backend_box.count())]
        assert labels == [label for label, _ in adapter.OCR_BACKEND_CHOICES]
        assert labels[0] == "视觉理解（VLM，默认）"
    finally:
        dialog.close()


def test_every_settings_tab_page_paints_its_own_background(app):
    """标签页的滚动页面必须自带底色，否则内容比视口短时会露出**纯黑**。

    `QScrollArea` 的 viewport 是透明的（`setAutoFillBackground(False)`），页面自己没有
    背景规则时，剩下的那片就没人画。「扫描件识别」是唯一内容短到会露出来的一栏 ——
    所以这个缺陷在浅色主题下一直存在，只是此前没人翻到那一页。页面铺的是和任务库、
    准备页同一张底（`QWidget#settingsPage`，`bg-library`）。
    """
    from PySide6.QtWidgets import QScrollArea

    dialog = _dialog(app)
    try:
        areas = list(dialog.pages.values()) + [dialog.connection_library.editor_scroll]
        for area in areas:
            assert isinstance(area, QScrollArea)
            page = area.widget()
            assert page is not None
            assert page.objectName() in {"settingsPage", "pageCanvas"}, "页面缺底色会在浅色下露黑"
        ground = theme.qcolor(theme.tokens("light")["bg-library"])
        for key in dialog.pages:
            dialog.show_page(key)
            app.processEvents()
            image = dialog.pages[key].grab().toImage()
            # 每一页的左下角（内容够不到的地方）也是这张底。
            assert image.pixelColor(4, image.height() - 4) == ground, key
        # 连接列表是嵌在页面里的滚动区，空白处同样透出这张底。
        dialog.show_page("models")
        app.processEvents()
        library = dialog.connection_library
        image = dialog.grab().toImage()
        spot = library.list_scroll.mapTo(dialog, library.list_scroll.rect().bottomLeft())
        scale = image.devicePixelRatio()
        assert image.pixelColor(int((spot.x() + 1) * scale),
                                int((spot.y() - 1) * scale)) == ground
    finally:
        dialog.close()


def test_secret_field_hides_the_key_until_revealed(app):
    dialog = _dialog(app)
    try:
        from PySide6.QtWidgets import QLineEdit

        assert dialog.key_edit.echoMode() == QLineEdit.EchoMode.Password
        dialog.key_field.reveal_button.setChecked(True)
        app.processEvents()
        assert dialog.key_edit.echoMode() == QLineEdit.EchoMode.Normal
        dialog.key_field.reveal_button.setChecked(False)
        app.processEvents()
        assert dialog.key_edit.echoMode() == QLineEdit.EchoMode.Password
    finally:
        dialog.close()


def test_diagnostics_summary_labels_are_left_aligned(app):
    report = adapter.diagnostics_report(qt_version="6.11.2", pyside_version="6.11.2")
    dialog = DiagnosticsDialog(report)
    dialog.show()
    app.processEvents()
    try:
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QFormLayout

        forms = [child for child in dialog.findChildren(QFormLayout)]
        assert forms, "诊断概览没有事实表"
        for form in forms:
            assert form.labelAlignment() & Qt.AlignmentFlag.AlignLeft
        paths = [child for child in dialog.findChildren(QLineEdit)
                 if child.objectName() == "pathValue"]
        assert paths, "目录路径必须可选中复制"
        assert all(field.isReadOnly() for field in paths)
    finally:
        dialog.close()


def test_diagnostics_buttons_carry_icons(app):
    report = adapter.diagnostics_report(qt_version="6.11.2", pyside_version="6.11.2")
    dialog = DiagnosticsDialog(report)
    dialog.show()
    app.processEvents()
    try:
        for button in (dialog.export_button, dialog.reveal_button,
                       dialog.copy_button):
            assert not button.icon().isNull(), button.text()
    finally:
        dialog.close()


def test_untested_connection_has_visible_status_text(app):
    from folith.qt import components

    dialog = _dialog(app, provider="DeepSeek", model="deepseek-v4-flash", api_key="demo")
    try:
        dialog.show_page("models")
        app.processEvents()
        statuses = dialog.connection_library.findChildren(components.StatusLabel)
        assert any(state.isVisible() and state.label.text() == "未测试"
                   and state.label.width() >= state.label.fontMetrics().horizontalAdvance("未测试")
                   for state in statuses)
    finally:
        dialog.close()


def test_scan_choices_follow_backend_mode_and_model_changes(app, monkeypatch):
    monkeypatch.setattr(adapter.core, "_find_tesseract", lambda: "tesseract")
    monkeypatch.setattr(adapter.core, "_ocr_backend_version", lambda *_: "5.5")
    monkeypatch.setattr(adapter.core, "installed_ocr_languages", lambda: ["eng", "osd"])
    dialog = _dialog(app, ocr_backend="online", ocr_language="eng")
    try:
        library = dialog.connection_library
        library.local_models_panel.set_results({})
        dialog.show_page("vision")
        assert dialog.vision_option.isChecked()
        assert dialog.ocr_language_row.isHidden()
        dialog.local_option.click()
        assert dialog._collect().ocr_backend == "tesseract"
        assert not dialog.ocr_language_row.isHidden()
        dialog.ocr_mode_picker.button("off").click()
        assert dialog.ocr_language_row.isHidden()
        dialog.ocr_mode_picker.button("force").click()
        assert dialog._collect().ocr_language == "eng"
        assert not dialog.ocr_language_row.isHidden()
        dialog.vision_option.click()
        assert dialog._collect().ocr_backend == "online"
        assert dialog.ocr_language_row.isHidden()
        dialog.configure_vision.click()
        assert dialog.current_page() == "models"
        assert library.welcome.isVisible() and library.role_group.isHidden()
        assert not library.add_button.isVisible() and dialog.models_apply_button.isVisible()
        library.profiles = [dict(id="a", name="A", provider="OpenAI", model="gpt-4.1",
                                 api_key="", base_url="")]
        library.roles["translation"] = "a"
        library.refresh()
        assert library.welcome.isHidden() and library.role_group.isVisible()
        dialog.show_page("vision")
        assert dialog.vision_detail.fullText() == "A · gpt-4.1"
        dialog.configure_vision.click()
        assert dialog.vision_connection_box.hasFocus()
    finally:
        dialog.close()


def test_custom_api_editor_only_shows_catalog_after_adding_a_model(app):
    dialog = _dialog(app)
    library = dialog.connection_library
    try:
        library.open_editor()
        library.kind.set_value("custom")
        library.change_kind("custom")
        assert dialog.base_edit.placeholderText().startswith("https://")
        assert library.model_list.isHidden()
        library.models.setText("example-vlm")
        library.add_model()
        assert not library.model_list.isHidden()
        assert dialog.model_box.currentText() == "example-vlm"
    finally:
        library.editor.close()
        dialog.close()


def test_connection_errors_point_to_the_field_and_clear_on_edit(app):
    dialog = _dialog(app)
    lib = dialog.connection_library
    try:
        lib.open_editor()
        lib.editor.show()
        lib.kind.button("custom").click()
        lib.test_and_save()
        assert lib.id_error.isVisible()
        assert lib.provider_id.property("invalid")
        assert lib.editor.focusWidget() is lib.provider_id
        lib.provider_id.setText("studio")
        assert lib.id_error.isHidden()
        lib.models.setText("example-vlm")
        lib.test_and_save()
        assert lib.address_error.isVisible()
        assert lib.editor.focusWidget() is dialog.base_edit
        assert "API" in dialog.base_edit.accessibleDescription()
        assert not lib.model_error.isVisible()
        assert dialog.model_box.currentText() == "example-vlm"
        dialog.base_edit.setText("https://api.example.com/v1")
        assert lib.address_error.isHidden()
        assert not dialog.base_edit.property("invalid")
        assert lib._editor_profile()["model"] == "example-vlm"
        lib.profiles.append({"id": "duplicate", "provider_id": "studio"})
        lib.test_and_save()
        assert "已被使用" in lib.id_error.label.text()
        lib.kind.button("catalog").click()
        assert lib.id_error.isHidden()
    finally:
        lib.editor.close()
        dialog.close()
