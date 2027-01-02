"""#759/#945: one row per content, one format-coloured chip per format — not presets.

Covers what the redesign promises: no preset control, the translation / bilingual /
notes / source-format rows, unavailable formats that say why, language assets as one
more row, one summary line, and the last selection remembered in client preferences
(temporary settings — never the user's).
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

from folith.qt.format_chips import FormatChip  # noqa: E402
from folith.qt.layout_direction import set_layout_direction  # noqa: E402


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


def test_rows_and_formats_are_the_redesigned_ones(qapp):
    from folith.qt.delivery_selector import _CONTENT_ROWS, _FORMATS

    assert [title for _key, title in _CONTENT_ROWS] == [
        "译文", "双语对照", "标记术语与翻译难点", "保留原格式"]
    assert _FORMATS == ("DOCX", "PDF", "EPUB", "MD")
    panel = _panel(qapp)
    try:
        shown = {content: [chip.text() for chip in row.findChildren(FormatChip)]
                 for content, row in panel.delivery_selector.rows.items()}
        assert shown["plain"] == ["DOCX", "PDF", "EPUB"]
        assert shown["bilingual"] == ["DOCX", "EPUB"]
        # Glossary, difficult-passage notes and exchange files share one line.
        assert shown["annotate"] == ["术语表", "难点批注", "TBX", "TMX", "JSONL"]
        assert shown["original"] == ["DOCX", "PDF", "MD"]
        assert shown["assets"] == shown["annotate"]
    finally:
        panel.deleteLater()


def test_a_format_nobody_can_produce_has_no_chip_and_the_row_says_why(qapp):
    panel = _panel(qapp)
    try:
        selector = panel.delivery_selector
        assert selector.buttons["deliver_epub"].isEnabled()
        selector.buttons["deliver_epub"].click()
        assert panel.payload()["delivery"]["deliver_epub"] is True

        # Bilingual PDF has no exporter: no chip, and the reason is on the row title.
        row = selector.rows["bilingual"]
        assert "PDF" not in [chip.text() for chip in row.findChildren(FormatChip)]
        assert "双语 PDF 暂无导出能力" in row.title_label.toolTip()
        assert "双语 PDF 暂无导出能力" in row.title_label.accessibleDescription()

        # #760: bilingual EPUB is a normal output, off by default.
        bilingual_epub = selector.buttons["deliver_bilingual_epub"]
        assert bilingual_epub.isEnabled() and not bilingual_epub.isChecked()
        assert bilingual_epub.text() == "EPUB"
        assert "实验" not in bilingual_epub.accessibleName()
    finally:
        panel.deleteLater()


def test_original_format_only_offers_what_this_source_can_give(qapp):
    panel = _panel(qapp, filename="scan.pdf", is_pdf=True, is_docx=False)
    try:
        selector = panel.delivery_selector
        chip = selector.buttons["deliver_original_docx"]
        assert chip.isHidden()
        assert not chip.isEnabled() and not chip.isChecked()
        assert "仅 DOCX 任务可用" in chip.toolTip()
        assert "仅 DOCX 任务可用" in chip.accessibleDescription()
        # Original-format PDF is available for a PDF source.
        assert selector.buttons["deliver_original_pdf"].isEnabled()
        assert not selector.buttons["deliver_original_pdf"].isHidden()
        assert not selector.rows["original"].isHidden()
    finally:
        panel.deleteLater()


def test_language_assets_are_one_row_of_format_coloured_chips(qapp):
    from folith.qt import style

    panel = _panel(qapp)
    try:
        selector = panel.delivery_selector
        for key, fmt in (("deliver_terms_xlsx", "XLSX"), ("deliver_tbx", "TBX"),
                         ("deliver_tmx", "TMX"), ("deliver_jsonl", "JSONL")):
            chip = selector.buttons[key]
            assert selector.rows["assets"].isAncestorOf(chip), key
            # The format is written as text too — colour is only a helper.
            assert chip.text(), key
            assert fmt in chip.accessibleName(), key
            assert chip.tone() == style.format_tone(fmt), key
    finally:
        panel.deleteLater()


def test_format_colours_do_not_follow_the_accent(qapp):
    """Colour here means the file format; changing the accent must not touch it."""
    from folith.qt import style, theme

    panel = _panel(qapp)
    try:
        panel.resize(1160, 820)
        panel.show()
        qapp.processEvents()
        chip = panel.delivery_selector.buttons["deliver_plain_docx"]
        if not chip.isChecked():
            chip.click()

        def picture():
            qapp.processEvents()
            return chip.grab().toImage()

        first = picture()
        theme.set_accent("green")
        style.apply_theme(qapp, "light")
        assert picture() == first
    finally:
        theme.set_accent("blue")
        style.apply_theme(qapp, "light")
        panel.close()
        panel.deleteLater()


def test_a_chip_is_a_checkbox_for_the_keyboard_and_the_whole_block_is_clickable(qapp):
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest

    panel = _panel(qapp)
    try:
        panel.resize(1160, 820)
        panel.show()
        qapp.processEvents()
        chip = panel.delivery_selector.buttons["deliver_epub"]
        assert chip.focusPolicy() & Qt.FocusPolicy.TabFocus
        assert not chip.isChecked()
        QTest.keyClick(chip, Qt.Key.Key_Space)
        assert panel.payload()["delivery"]["deliver_epub"] is True
        # The far end of the block toggles too, not just the mark on the left.
        QTest.mouseClick(chip, Qt.MouseButton.LeftButton,
                         pos=QPoint(chip.width() - 3, chip.height() // 2))
        assert panel.payload()["delivery"]["deliver_epub"] is False
    finally:
        panel.close()
        panel.deleteLater()


def test_the_format_tone_table_has_one_source(qapp):
    from folith.qt import delivery_panel, style

    assert delivery_panel.FORMAT_TONES is style.FORMAT_TONES
    assert style.format_tone("docx") == "doc"
    assert style.format_tone("PDF") == "pdf"
    assert style.format_tone("EPUB") == "book"
    assert style.format_tone("XLSX") == "sheet"
    assert style.format_tone("TBX") == "book"
    assert style.format_tone("JSONL") == "data"
    assert style.format_tone("unknown") == "other"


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
    finally:
        panel.close()
        panel.deleteLater()


@pytest.mark.parametrize("lang", ["zh-CN", "de", "ar"])
def test_chips_never_overlap_and_the_two_cards_share_a_line(qapp, lang):
    """#836/#945: neighbours keep a gap; the last line of chips ends on the card edge."""
    from PySide6.QtCore import QPoint, QRect, Qt

    from folith.application import task_setup
    from folith.qt import i18n

    previous_lang = i18n.language()
    previous_dir = qapp.layoutDirection()
    i18n.set_language(lang)
    set_layout_direction(qapp, Qt.LayoutDirection.RightToLeft if lang == "ar" else Qt.LayoutDirection.LeftToRight)
    panel = _panel(qapp, filename="book.epub", is_pdf=False, is_docx=False,
                   delivery=task_setup.default_new_task_delivery())
    try:
        panel.resize(1160, 820)
        panel.show()
        for _ in range(4):
            qapp.processEvents()
        sel = panel.delivery_selector
        for content, row in sel.rows.items():
            if not row.isVisible():
                continue
            visible_chips = [chip for chip in row.findChildren(FormatChip) if chip.isVisible()]
            rects = sorted((QRect(chip.mapTo(sel, QPoint(0, 0)), chip.size())
                            for chip in visible_chips), key=lambda r: r.left())
            for left, right in zip(rects, rects[1:]):
                assert right.left() - left.right() > 1, (lang, content)
            for index, rect in enumerate(rects):
                assert sel.rect().contains(rect), (lang, content)
                for other in rects[index + 1:]:
                    assert not rect.adjusted(-1, -1, 1, 1).intersects(other), (lang, content)
            for chip in visible_chips:
                assert chip.width() >= chip.sizeHint().width(), (lang, content, chip.text())
        plain, bilingual = sel.rows["plain"], sel.rows["bilingual"]
        assert plain.y() == bilingual.y() and plain.height() == bilingual.height(), lang
        assert plain.width() == bilingual.width(), lang
        extras = sel.rows["assets"]
        assets = [chip.geometry() for chip in extras.chips()]
        left, right = assets[0].left(), extras.width() - 1 - assets[0].right()
        if assets[0].top() < extras.title_label.geometry().bottom():   # beside the title
            edge = (min(rect.left() for rect in assets) if lang == "ar"
                    else extras.width() - 1 - max(rect.right() for rect in assets))
        else:   # wide fonts wrap the chips below the title, starting on the reading side
            edge = right if lang == "ar" else left
        assert edge == 0, (lang, edge)
    finally:
        panel.close()
        panel.deleteLater()
        set_layout_direction(qapp, previous_dir)
        i18n.set_language(previous_lang)


@pytest.mark.parametrize("lang", ["en", "de", "fr", "es", "ru", "ar"])
def test_every_row_and_chip_is_localized(qapp, lang):
    """#836: no Chinese leaks in titles, chips, tooltips or screen-reader text."""
    import re

    from folith.qt import i18n

    cjk = re.compile(r"[\u4e00-\u9fff]")
    previous_lang = i18n.language()
    i18n.set_language(lang)
    panel = _panel(qapp)
    try:
        sel = panel.delivery_selector
        for content, row in sel.rows.items():
            texts = [row.title_label.text(), row.title_label.toolTip()]
            for chip in row.findChildren(FormatChip):
                texts += [chip.text(), chip.toolTip(), chip.accessibleName(),
                          chip.accessibleDescription()]
            assert not [text for text in texts if cjk.search(text)], (lang, content)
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
        assert panel.delivery_selector.rows["plain"].isVisible()
        assert panel.delivery_selector.rows["assets"].isVisible()

        y_of = lambda w: w.mapTo(panel.body, QPoint(0, 0)).y()
        assert y_of(panel.source_box) < y_of(panel.mode_selector)
        assert y_of(panel.mode_selector) < y_of(panel.delivery_card)
        assert y_of(panel.delivery_card) < y_of(panel.options_group)
        assert panel.options_group.isAncestorOf(panel.advanced_section)
        # How the source is read is a rare choice: inside the advanced settings.
        assert panel.advanced_body.isAncestorOf(panel.source_section)
        assert panel.advanced_body.isAncestorOf(panel.doc_section)
    finally:
        panel.close()
        panel.deleteLater()


@pytest.mark.parametrize("filename,is_pdf,is_docx,delivery", [
    ("book.docx", False, True, {
        "deliver_plain_docx": True, "deliver_bilingual_docx": True,
        "enable_annotate": True, "deliver_original_docx": True,
        "deliver_terms_xlsx": True,
    }),
    ("scan.pdf", True, False, {
        "deliver_plain_docx": True, "deliver_original_pdf": True,
        "deliver_original_docx": True,  # unavailable on PDF -> excluded in both
        "deliver_tbx": True, "deliver_jsonl": True,
    }),
    ("novel.epub", False, False, {
        "deliver_epub": True, "deliver_bilingual_epub": True,
        "deliver_tmx": True,
    }),
])
def test_setup_preview_count_matches_planned_delivery_manifest(
        qapp, filename, is_pdf, is_docx, delivery):
    """UI-08: 相同任务配置下，译前预告文件数量与交付清单计划文件数严格一致，且缩略图分组正确。"""
    from folith.application.delivery_plan import planned_outputs

    panel = _panel(qapp, filename=filename, is_pdf=is_pdf, is_docx=is_docx, delivery=delivery)
    try:
        selector = panel.delivery_selector
        # 主要成品与辅助产物分组存在，且每行挂载缩略图预览。
        assert selector.primary_group.isAncestorOf(selector.rows["plain"])
        assert selector.primary_group.isAncestorOf(selector.rows["bilingual"])
        assert selector.primary_group.isAncestorOf(selector.rows["original"])
        assert selector.supporting_group.isAncestorOf(selector.rows["annotate"])
        assert selector.supporting_group.isAncestorOf(selector.rows["assets"])
        assert set(selector.previews) >= {"plain", "bilingual", "original"}

        cfg = selector.config()
        planned = planned_outputs({
            "filename": filename,
            "delivery_config": cfg,
            "enable_annotate": cfg.get("enable_annotate", False),
        })
        assert selector.file_count() == len(planned)
        assert f"将生成 {len(planned)} 个文件" in selector.file_summary()
    finally:
        panel.close()
        panel.deleteLater()


def test_markdown_source_offers_the_markdown_chip(qapp):
    from folith.qt.delivery_selector import _structural_reason

    panel = _panel(qapp, filename="doc.md", is_pdf=False, is_docx=False,
                   is_markdown=True)
    try:
        selector = panel.delivery_selector
        chip = selector.buttons["deliver_markdown"]
        assert chip.isEnabled()
        assert not chip.isHidden()
        assert not _structural_reason(
            "original", "MD", is_pdf=False, is_docx=False, is_markdown=True)
        chip.click()
        assert panel.payload()["delivery"]["deliver_markdown"] is True
    finally:
        panel.deleteLater()


def test_non_markdown_source_hides_and_disables_the_markdown_chip(qapp):
    panel = _panel(qapp, filename="book.docx", is_pdf=False, is_docx=True,
                   is_markdown=False)
    try:
        chip = panel.delivery_selector.buttons["deliver_markdown"]
        assert chip.isHidden()
        assert not chip.isEnabled()
        assert not chip.isChecked()
        assert "Markdown" in chip.accessibleDescription()
    finally:
        panel.deleteLater()
