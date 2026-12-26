"""#521: setup and delivery stages use the same compact summary component."""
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
    return QApplication.instance() or QApplication([])


def test_both_stages_use_the_shared_component():
    """Code check: the one widget is imported by setup and delivery panels."""
    setup = Path(ROOT, "folith/qt/setup_panel.py").read_text(encoding="utf-8")
    delivery = Path(ROOT, "folith/qt/delivery_panel.py").read_text(encoding="utf-8")
    assert "DeliverySummaryRow()" in setup
    assert "DeliverySelector(DeliverySummaryRow(" in delivery
    assert "self.delivery_summary_row" in setup


def test_summary_shows_only_the_file_facts(qapp):
    """#759 / H-5: the row is a file breakdown, not a hidden preset label."""
    import inspect

    from folith.qt.delivery_selector import DeliverySelector
    from folith.qt.delivery_summary import DeliverySummaryRow

    row = DeliverySummaryRow()
    assert not hasattr(row, "preset")
    assert not hasattr(row, "set_summary")
    detail = "3 个文件 · DOCX ×2 · XLSX ×1"
    row.set_detail(detail)
    assert row.detail.text() == detail
    assert row.toolTip() == detail
    assert row.accessibleName() == row.toolTip()
    row.expand(True)
    assert not row.chevron.isHidden()
    assert "preset" not in inspect.signature(DeliverySelector.load).parameters


def test_setup_panel_owns_a_summary_row(qapp):
    from folith.qt.setup_panel import TaskSetupPanel

    panel = TaskSetupPanel()
    assert panel.delivery_summary_row is not None
    assert panel.delivery_summary.isHidden(), "facts are stated once, by the shared row"


def test_setup_shows_the_library_cover_beside_the_decisions(qapp):
    from PySide6.QtCore import QPoint

    from folith.qt.doc_overview import DocumentOverview
    from folith.qt.setup_panel import TaskSetupPanel

    panel = TaskSetupPanel()
    assert isinstance(panel.overview, DocumentOverview)
    panel.resize(1280, 800)
    panel.show()
    qapp.processEvents()
    assert panel.overview.width() * 3 < panel.width(), "the cover must not eat the page"
    # Everything a start needs is on the first screen; only collapsed optional rows
    # (document handling, advanced settings) may sit below the fold.
    viewport = panel.scroll.viewport()
    for control in (panel.source_box, panel.mode_selector, panel.estimate_label,
                    panel.delivery_card, panel.target_box, panel.project_box):
        bottom = control.mapTo(viewport, QPoint(0, control.height())).y()
        assert bottom <= viewport.height(), control.objectName()


def test_the_delivery_section_has_no_preset_control(qapp):
    """#759: presets are gone; the section is the matrix plus one summary line."""
    from folith.qt.setup_panel import TaskSetupPanel

    panel = TaskSetupPanel()
    panel.load({"filename": "sample.docx", "is_docx": True})
    assert not hasattr(panel, "delivery_seg")
    assert not hasattr(panel.delivery_selector, "presets")
    assert not hasattr(panel.delivery_summary_row, "preset")


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("source_type", ["docx", "scan"])
def test_the_setup_workbench_fits_in_a_collapsed_view(qapp, tmp_path, monkeypatch, theme, source_type):
    import time

    from PySide6.QtCore import QPoint, QRect

    import core
    from folith.desktop.paths import resolve_paths
    from folith.qt import adapter, style
    from folith.qt.selftest import open_job_and_wait
    from folith.qt.window import MainWindow
    from tests.qt_workers import drain_job_workers

    data = tmp_path / "jobs"
    for key in ("FOLITH_OUTPUT_DIR", "FOLITH_DESKTOP_DATA_DIR"):
        monkeypatch.setenv(key, str(data))
    monkeypatch.setenv("FOLITH_QT_SETTINGS_DIR", str(tmp_path / "settings"))
    monkeypatch.setenv("FOLITH_DESKTOP_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("FOLITH_SKIP_ONBOARDING", "1")
    monkeypatch.setattr(core, "OUTPUT_DIR", data)
    if source_type == "docx":
        from docx import Document

        source = tmp_path / "Chapter One.docx"
        doc = Document()
        doc.add_paragraph("Chapter One. Opening paragraph.")
        doc.save(source)
    else:
        import pymupdf

        source = tmp_path / "scan.pdf"
        # Raster-only pages have no selectable text layer.
        pixmap = pymupdf.Pixmap(pymupdf.csGRAY, pymupdf.IRect(0, 0, 64, 64), False)
        pixmap.clear_with(220)
        with pymupdf.open() as doc:
            image = 0
            for _ in range(6):
                page = doc.new_page()
                image = (page.insert_image(page.rect, xref=image) if image
                         else page.insert_image(page.rect, pixmap=pixmap))
            doc.save(source)

    config = adapter.EngineConfig(provider="自定义中转站", model="stub-model",
                                  api_key="stub-key", target_lang="English")
    job = adapter.import_documents([source], config)[0].job_id
    previous_theme = style.current_theme()
    window = MainWindow(config, resolve_paths(), None)
    window.settings.setValue(window.THEME_KEY, theme)
    assert window.apply_theme_preference() == theme
    window.resize(1280, 800)
    window.show()
    try:
        open_job_and_wait(window, job)
        workbench = window.workbench
        panel = workbench.setup_panel
        assert workbench.setup_page.isVisible()
        assert not workbench.translation_split.isVisible()
        for section in (panel.source_section.section, panel.doc_section,
                        panel.advanced_section):
            assert not section.button.isChecked()
        # #836: delivery is promoted out of a disclosure dropdown and stays expanded.
        assert not hasattr(panel, "delivery_section")
        assert panel.delivery_card.isVisible()
        assert panel.delivery_selector.isVisible()

        deadline = time.monotonic() + 10
        while not panel.source_size() and time.monotonic() < deadline:
            qapp.processEvents()
            time.sleep(0.01)
        assert panel.mode_summary.text()
        assert panel.estimate_label.text()
        # CX-94: the count lives only in the bottom fixed bar.
        assert "个文件" not in panel.overview.meta_label.text()
        assert panel.delivery_footer_label.text() == "将生成 4 个文件"

        def bounds(widget, ancestor):
            return QRect(widget.mapTo(ancestor, QPoint()), widget.size())

        viewport = panel.scroll.viewport()
        for width, height in ((1280, 800), (1366, 768)):
            window.resize(width, height)
            qapp.processEvents()
            assert window.size().toTuple() == (width, height)
            assert panel.scroll.horizontalScrollBar().maximum() == 0
            # Core decisions (language, mode, always-expanded delivery rows + assets)
            # are visible above the fold without expanding any dropdown.
            for control in (panel.source_box, panel.target_box, panel.mode_selector,
                            panel.delivery_card):
                assert viewport.rect().contains(bounds(control, viewport))
            assert panel.start_button.isVisible()
            assert window.rect().contains(bounds(panel.start_button, window))

        window.resize(1000, 600)
        qapp.processEvents()
        vertical = panel.scroll.verticalScrollBar()
        assert vertical.maximum() > 0
        assert panel.scroll.horizontalScrollBar().maximum() == 0
        vertical.setValue(vertical.maximum())
        qapp.processEvents()
        assert viewport.rect().contains(bounds(panel.options_group, viewport).bottomRight())
        assert window.rect().contains(bounds(panel.start_button, window))
    finally:
        window.timer.stop()
        window._closing_accepted = True
        drain_job_workers(core)
        window.close()
        qapp.removeEventFilter(window)
        window.deleteLater()
        from PySide6.QtCore import QCoreApplication, QEvent
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        qapp.processEvents()
        style.apply_theme(qapp, previous_theme)


@pytest.mark.parametrize("source", ["pdf", "docx", "txt"])
def test_setup_deliverables_say_why_a_format_is_unavailable(qapp, source):
    """#759/#945: a format the source or the backend cannot produce says why."""
    from folith.application.task_setup import DELIVERY_OUTPUT_KEYS
    from folith.qt import adapter
    from folith.qt.delivery_selector import _CELL_KEYS
    from folith.qt.setup_panel import TaskSetupPanel

    panel = TaskSetupPanel()
    panel.set_choices(adapter.setup_choices())
    panel.load({"filename": f"sample.{source}", "is_pdf": source == "pdf",
                "is_docx": source == "docx"})
    selector = panel.delivery_selector

    # Every GUI-exposed backend output still has a control somewhere.
    # deliver_original_tabular is CLI-only for now and never appears on ordinary PDF/DOCX/TXT tasks.
    cli_only_delivery_keys = frozenset({"deliver_original_tabular"})
    assert set(selector.buttons) == set(DELIVERY_OUTPUT_KEYS) - cli_only_delivery_keys
    assert panel.payload()["delivery"].get("deliver_original_tabular", False) is False
    assert "tabular" not in panel.delivery_summary_row.detail.text().lower()
    # Formats without a backend capability have no chip; the row title says why.
    for cell_key in (("bilingual", "PDF"),
                     ("annotate", "PDF"), ("annotate", "EPUB"),
                     ("original", "EPUB")):
        content, fmt = cell_key
        assert cell_key not in _CELL_KEYS, cell_key
        title = selector.rows[content].title_label
        assert f"{fmt}：" in title.toolTip(), cell_key
        assert f"{fmt}：" in title.accessibleDescription(), cell_key
    # Source-dependent formats this source cannot produce stay as disabled chips
    # that say why.
    for key, wanted in (("deliver_original_pdf", source == "pdf"),
                        ("deliver_original_docx", source == "docx")):
        box = selector.buttons[key]
        assert not box.isHidden(), key
        assert box.isEnabled() == wanted, key
        assert ("仅" in box.toolTip()) != wanted, key
        assert ("仅" in box.accessibleDescription()) != wanted, key
    assert not selector.buttons["enable_annotate"].isEnabled()
    selector.buttons["deliver_bilingual_docx"].click()
    selector.buttons["enable_annotate"].click()
    assert panel.payload()["delivery"]["enable_annotate"] is True
    selector.buttons["deliver_bilingual_docx"].click()
    assert panel.payload()["delivery"]["enable_annotate"] is False


def test_matrix_edits_drive_the_single_summary_and_the_payload(qapp):
    """#759: ticking format chips updates the one summary and the saved config."""
    from folith.qt import adapter
    from folith.qt.setup_panel import TaskSetupPanel

    panel = TaskSetupPanel()
    panel.set_choices(adapter.setup_choices())
    panel.load({"filename": "scan.pdf", "is_pdf": True})
    selector = panel.delivery_selector
    selector.buttons["deliver_bilingual_docx"].click()
    selector.buttons["deliver_terms_xlsx"].click()
    assert panel.delivery_summary_row.detail.text() == \
        "将生成 2 个文件 · DOCX ×1 · XLSX ×1"
    assert "个文件" not in panel.overview.meta_label.text()
    assert panel.delivery_footer_label.text() == "将生成 2 个文件"
    assert panel.delivery_footer_label.text() == "将生成 2 个文件"
    assert panel.payload()["delivery"]["deliver_bilingual_docx"] is True
    assert panel.payload()["delivery"]["deliver_terms_xlsx"] is True
    assert panel.payload()["delivery"]["deliver_epub"] is False
