"""#759: the delivery section is a content × format matrix, not presets.

Covers what the redesign promises: no preset control, the plain-translation /
bilingual / notes / source-format rows, unavailable cells carry a reason (and no
checkbox), language assets as chips, one summary line, and the last selection
remembered in client preferences (temporary settings — never the user's).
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

from PySide6.QtWidgets import QApplication  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    instance = QApplication.instance() or QApplication([])
    from folith.qt import style

    style.set_current_theme("light")
    style.apply_theme(instance, "light")
    yield instance


def _panel(qapp, *, filename="book.docx", is_pdf=False, is_docx=True,
           is_markdown=False, delivery=None):
    from folith.qt import adapter
    from folith.qt.setup_panel import TaskSetupPanel

    panel = TaskSetupPanel()
    panel.set_choices(adapter.setup_choices())
    view = {"filename": filename, "is_pdf": is_pdf, "is_docx": is_docx,
            "is_markdown": is_markdown}
    if delivery is not None:
        view["delivery"] = delivery
    panel.load(view)
    return panel


@pytest.fixture()
def temp_settings(tmp_path, monkeypatch):
    """Redirect QSettings so remembering a selection never touches the user's profile."""
    from folith.qt import preferences

    monkeypatch.setenv(preferences.SETTINGS_DIR_ENV, str(tmp_path / "settings"))
    return tmp_path


def test_the_section_has_no_preset_control_anymore(qapp):
    panel = _panel(qapp)
    try:
        assert not hasattr(panel, "delivery_seg")
        assert not hasattr(panel.delivery_selector, "presets")
    finally:
        panel.deleteLater()


def test_matrix_rows_and_columns_are_the_redesigned_ones(qapp):
    from folith.qt.delivery_selector import _CONTENT_ROWS, _FORMATS

    assert [title for _key, title in _CONTENT_ROWS] == [
        "纯译文", "双语对照", "标记术语与翻译难点", "保留原格式"]
    assert _FORMATS == ("DOCX", "PDF", "EPUB", "MD")


def test_plain_translation_can_be_epub_but_bilingual_cannot(qapp):
    panel = _panel(qapp)
    try:
        selector = panel.delivery_selector
        plain_epub = selector.cells[("plain", "EPUB")]
        assert plain_epub.check is not None and plain_epub.check.isEnabled()
        selector.buttons["deliver_epub"].click()
        assert panel.payload()["delivery"]["deliver_epub"] is True

        # Bilingual PDF remains unavailable; #760 enables experimental bilingual EPUB (off by default).
        pdf_cell = selector.cells[("bilingual", "PDF")]
        assert pdf_cell.check is None or not pdf_cell.check.isVisible()
        assert pdf_cell.reason.text()
        assert not pdf_cell.reason.isHidden()

        bilingual_epub = selector.cells[("bilingual", "EPUB")]
        assert bilingual_epub.check is not None and bilingual_epub.check.isEnabled()
        assert bilingual_epub.check.isChecked() is False
        assert "实验" in bilingual_epub.badge.text()
        assert not bilingual_epub.badge.isHidden()
    finally:
        panel.deleteLater()


def test_unavailable_cells_name_their_reason_in_text_and_accessibility(qapp):
    panel = _panel(qapp, filename="scan.pdf", is_pdf=True, is_docx=False)
    try:
        selector = panel.delivery_selector
        # CX-93: a source-type unavailable cell has *no* checkbox — just the
        # "不可用" mark with the full reason on hover/accessibility.
        cell = selector.cells[("original", "DOCX")]
        assert cell.check is not None and cell.check.isHidden()
        assert cell.reason.text() == "不可用"
        assert not cell.reason.isHidden()
        assert "DOCX" in cell.reason.accessibleDescription()
        # Original-format PDF is available for a PDF source.
        assert selector.buttons["deliver_original_pdf"].isEnabled()
        assert selector.buttons["deliver_original_docx"].isHidden()
    finally:
        panel.deleteLater()


def test_language_assets_are_one_row_of_format_coloured_chips(qapp):
    from folith.qt import style

    panel = _panel(qapp)
    try:
        selector = panel.delivery_selector
        for key in ("deliver_terms_xlsx", "deliver_tbx", "deliver_tmx", "deliver_jsonl"):
            assert key in selector.buttons
            check = selector.buttons[key]
            assert check.text(), key
            # The format is written as text too — colour is only a helper.
            chip = selector._asset_chips[key]
            labels = [chip.layout().itemAt(i).widget() for i in range(chip.layout().count())]
            assert any(isinstance(label, type(style.format_badge("XLSX")))
                       for label in labels), key
    finally:
        panel.deleteLater()


def test_the_format_tone_table_has_one_source(qapp):
    from folith.qt import delivery_panel, style

    assert delivery_panel.FORMAT_TONES is style.FORMAT_TONES
    assert style.format_tone("docx") == "accent"
    assert style.format_tone("PDF") == "danger"
    assert style.format_tone("EPUB") == "info"
    assert style.format_tone("XLSX") == "success"
    assert style.format_tone("TBX") == "info"
    assert style.format_tone("JSONL") == "warning"
    assert style.format_tone("unknown") == "muted"


def test_remembered_selection_seeds_the_next_new_task(qapp, temp_settings):
    from folith.qt import adapter, preferences
    from folith.qt.delivery_selector import remember_selection
    from folith.qt.setup_panel import TaskSetupPanel

    chosen = {"deliver_plain_docx": True, "deliver_pdf": True,
              "deliver_terms_xlsx": True}
    remember_selection(chosen)
    stored = preferences.delivery_selection()
    assert set(stored) == {"deliver_plain_docx", "deliver_pdf", "deliver_terms_xlsx"}

    panel = TaskSetupPanel()
    panel.set_choices(adapter.setup_choices())
    try:
        panel.load(adapter.task_setup_view(adapter.EngineConfig(), "new-task-759"))
        config = panel.delivery_selector.config()
        assert config["deliver_pdf"] is True
        assert config["deliver_plain_docx"] is True
        assert config["deliver_epub"] is False
        # The default four-file set is replaced by the remembered one.
        assert panel.delivery_summary_row.detail.text() == \
            "将生成 3 个文件 · DOCX ×1 · PDF ×1 · XLSX ×1"
    finally:
        panel.deleteLater()


def test_a_remembered_cell_unavailable_for_this_source_is_not_checked(temp_settings):
    from folith.qt import preferences
    from folith.qt.delivery_selector import apply_remembered_selection

    preferences.set_delivery_selection(["deliver_original_docx", "deliver_plain_docx"])
    config = apply_remembered_selection({"deliver_plain_docx": False,
                                         "deliver_original_docx": False})
    # Remembering keeps both keys; which ones are usable is decided per source.
    assert config["deliver_original_docx"] is True
    panel = _panel(None, filename="scan.pdf", is_pdf=True, is_docx=False,
                   delivery=config)
    try:
        saved = panel.delivery_selector.config()
        assert saved["deliver_original_docx"] is False, "DOCX write-back needs a DOCX source"
        assert saved["deliver_plain_docx"] is True
        # The preference itself is kept for the next DOCX task.
        assert "deliver_original_docx" in (preferences.delivery_selection() or [])
    finally:
        panel.deleteLater()


def test_an_old_task_config_round_trips_unchanged(qapp):
    panel = _panel(qapp, delivery={
        "deliver_plain_docx": True, "deliver_bilingual_docx": True,
        "deliver_pdf": True, "deliver_terms_xlsx": True, "deliver_tmx": True})
    try:
        config = panel.delivery_selector.config()
        assert config["deliver_plain_docx"] and config["deliver_bilingual_docx"]
        assert config["deliver_pdf"] and config["deliver_terms_xlsx"]
        assert config["deliver_tmx"] and not config["deliver_epub"]
    finally:
        panel.deleteLater()


def test_remembered_unavailable_cell_survives_starts_on_other_sources(temp_settings):
    """CX-93 blocker 1: a start must not erase the preference it cannot use today.

    DOCX task remembers plain DOCX + original-format DOCX → EPUB task starts
    (original DOCX unavailable, so it is not checked) → the next DOCX task must
    bring original-format DOCX back.
    """
    from folith.application import task_setup
    from folith.qt import adapter, preferences
    from folith.qt.setup_panel import TaskSetupPanel

    panel = TaskSetupPanel()
    panel.set_choices(adapter.setup_choices())
    try:
        panel.load({"filename": "book1.docx", "is_docx": True, "pending": True,
                    "delivery": task_setup.delivery_config_for_outputs(
                        "deliver_plain_docx", "deliver_original_docx")})
        panel._start_clicked()
        assert set(preferences.delivery_selection() or []) == {
            "deliver_plain_docx", "deliver_original_docx"}

        # EPUB source: original-format DOCX is unavailable, so it must not be
        # checked — but starting this task must keep the recorded preference.
        panel.load({"filename": "book2.epub", "is_docx": False, "pending": True,
                    "delivery": task_setup.default_new_task_delivery()})
        assert panel.delivery_selector.config()["deliver_original_docx"] is False
        panel._start_clicked()
        assert "deliver_original_docx" in (preferences.delivery_selection() or [])

        # Back to a DOCX task: the remembered cell is offered again.
        panel.load({"filename": "book3.docx", "is_docx": True, "pending": True,
                    "delivery": task_setup.default_new_task_delivery()})
        assert panel.delivery_selector.config()["deliver_original_docx"] is True
        assert panel.delivery_selector.config()["deliver_plain_docx"] is True
    finally:
        panel.deleteLater()


def test_only_the_bottom_bar_shows_the_file_count(qapp):
    """#759/CX-94: exactly one visible file-count label on the prepare page."""
    from PySide6.QtWidgets import QLabel

    from folith.application import task_setup

    panel = _panel(qapp, delivery=task_setup.default_new_task_delivery())
    try:
        panel.resize(760, 900)
        panel.show()
        qapp.processEvents()
        counts = [label.text() for label in panel.findChildren(QLabel)
                  if label.isVisible() and "个文件" in label.text()]
        assert counts == [panel.delivery_footer_label.text()], counts
        assert panel.delivery_summary_row.isHidden(), "no in-card summary on setup"
        assert panel.overview.outputs_label.isHidden(), "left overview has no file count"
    finally:
        panel.close()
        panel.deleteLater()


@pytest.mark.parametrize("lang", ["zh-CN", "de", "ar"])
def test_matrix_cells_center_under_format_headers(qapp, lang):
    """#836: checkboxes and unavailable labels align dead-center under DOCX/PDF/EPUB."""
    from PySide6.QtCore import Qt

    from folith.application import task_setup
    from folith.qt import i18n

    previous_lang = i18n.language()
    previous_dir = qapp.layoutDirection()
    i18n.set_language(lang)
    qapp.setLayoutDirection(
        Qt.LayoutDirection.RightToLeft if lang == "ar" else Qt.LayoutDirection.LeftToRight)
    panel = _panel(qapp, filename="book.epub", is_pdf=False, is_docx=False,
                   delivery=task_setup.default_new_task_delivery())
    try:
        panel.resize(1160, 820)
        panel.show()
        qapp.processEvents()
        sel = panel.delivery_selector
        for fmt, header in sel.format_headers.items():
            header_x = header.mapTo(sel, header.rect().center()).x()
            for (content, cell_fmt), cell in sel.cells.items():
                if cell_fmt != fmt:
                    continue
                target = (cell.check if (cell.check is not None and cell.check.isVisible())
                          else cell.reason)
                assert target.isVisible(), (lang, content, fmt)
                target_x = target.mapTo(sel, target.rect().center()).x()
                assert abs(header_x - target_x) <= 1, (
                    lang, content, fmt, header_x, target_x)
    finally:
        panel.close()
        panel.deleteLater()
        qapp.setLayoutDirection(previous_dir)
        i18n.set_language(previous_lang)


@pytest.mark.parametrize("lang", ["en", "de", "fr", "es", "ru", "ar"])
def test_asset_chips_put_checkbox_before_badge_and_localize_every_label(qapp, lang):
    """#836: checkbox + translated label precedes format badge; no Chinese leaks."""
    import re

    from PySide6.QtWidgets import QCheckBox, QLabel

    from folith.qt import i18n

    cjk = re.compile(r"[\u4e00-\u9fff]")
    previous_lang = i18n.language()
    i18n.set_language(lang)
    panel = _panel(qapp)
    try:
        sel = panel.delivery_selector
        for key in ("deliver_terms_xlsx", "deliver_tbx", "deliver_tmx", "deliver_jsonl"):
            chip = sel._asset_chips[key]
            first = chip.layout().itemAt(0).widget()
            second = chip.layout().itemAt(1).widget()
            assert isinstance(first, QCheckBox), (lang, key)
            assert isinstance(second, QLabel) and second.objectName() == "formatBadge", (
                lang, key)
            assert first.text() and not cjk.search(first.text()), (lang, key, first.text())
    finally:
        panel.deleteLater()
        i18n.set_language(previous_lang)


def test_delivery_is_always_expanded_and_prioritized_above_secondary_settings(qapp):
    """#836: delivery is no longer in a secondary dropdown and sits above optional settings."""
    from PySide6.QtCore import QPoint

    from folith.application import task_setup

    panel = _panel(qapp, delivery=task_setup.default_new_task_delivery())
    try:
        panel.resize(1160, 820)
        panel.show()
        qapp.processEvents()
        assert not hasattr(panel, "delivery_section")
        assert panel.delivery_card.isVisible()
        assert panel.delivery_selector.isVisible()
        assert panel.delivery_selector.groups["translation_items"].isVisible()
        assert panel.delivery_selector.groups["asset_items"].isVisible()

        y_of = lambda w: w.mapTo(panel.body, QPoint(0, 0)).y()
        assert y_of(panel.source_box) < y_of(panel.mode_selector)
        assert y_of(panel.mode_selector) < y_of(panel.delivery_card)
        assert y_of(panel.delivery_card) < y_of(panel.options_group)
        assert y_of(panel.options_group) < y_of(panel.source_section)
        assert y_of(panel.source_section) < y_of(panel.doc_section)
        assert y_of(panel.doc_section) < y_of(panel.advanced_section)
    finally:
        panel.close()
        panel.deleteLater()


def test_markdown_source_offers_the_markdown_cell(qapp):
    from folith.qt.delivery_selector import _structural_reason

    panel = _panel(qapp, filename="doc.md", is_pdf=False, is_docx=False,
                   is_markdown=True)
    try:
        selector = panel.delivery_selector
        cell = selector.cells[("original", "MD")]
        assert cell.check is not None and cell.check.isEnabled()
        assert not cell.check.isHidden()
        assert not _structural_reason(
            "original", "MD", is_pdf=False, is_docx=False, is_markdown=True)
        cell.check.click()
        assert panel.payload()["delivery"]["deliver_markdown"] is True
    finally:
        panel.deleteLater()


def test_non_markdown_source_hides_the_markdown_cell_with_a_reason(qapp):
    panel = _panel(qapp, filename="book.docx", is_pdf=False, is_docx=True,
                   is_markdown=False)
    try:
        cell = panel.delivery_selector.cells[("original", "MD")]
        assert cell.check is not None and cell.check.isHidden()
        assert cell.reason.text() == "不可用"
        assert not cell.reason.isHidden()
        assert "Markdown" in cell.reason.accessibleDescription()
    finally:
        panel.deleteLater()
