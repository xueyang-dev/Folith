"""Prepare page: uncertain scanned text layer asks the user to choose."""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import pymupdf
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["FOLITH_QT_NONINTERACTIVE"] = "1"
os.environ["FOLITH_EXIT_FORCE_PROMPT"] = "0"

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from PySide6.QtWidgets import QApplication  # noqa: E402

import core  # noqa: E402
from folith.application import commands as cmd  # noqa: E402
from folith.application import workspace  # noqa: E402
from folith.application.settings import SettingsSources  # noqa: E402
from folith.qt import adapter  # noqa: E402

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")

REPORT = {
    "scan_detected": True,
    "scan_choice_required": True,
    "scan_layer_sample": "The morning light fell across the quiet valley.",
    "scan_ocr_sample": "The morning light fell across the quiet valley.",
}


@pytest.fixture(scope="module")
def qt_app():
    yield QApplication.instance() or QApplication([])


@pytest.fixture()
def data_env(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("FOLITH_OUTPUT_DIR", str(data_dir))
    monkeypatch.setenv("FOLITH_QT_SETTINGS_DIR", str(tmp_path / "settings"))
    monkeypatch.setattr(core, "OUTPUT_DIR", data_dir, raising=False)
    return data_dir


def _scan_pdf() -> bytes:
    line = "The morning light fell across the quiet valley and the river moved slowly."
    source = pymupdf.open()
    page = source.new_page(width=595, height=842)
    page.insert_text((60, 120), line, fontsize=14)
    result = pymupdf.open()
    scan = result.new_page(width=595, height=842)
    scan.insert_image(scan.rect,
                      stream=page.get_pixmap(dpi=100, alpha=False).tobytes("png"))
    scan.insert_text((60, 120), line, fontsize=14, render_mode=3)
    data = result.tobytes()
    source.close()
    result.close()
    return data


def _pdf_job(data_env) -> str:
    imported = cmd.import_document(
        "scan.pdf", _scan_pdf(),
        SettingsSources(explicit={"source_lang": "English"}))
    return imported.job_id


def _panel(data_env, qt_app, monkeypatch, report):
    from folith.qt.setup_panel import TaskSetupPanel

    job_id = _pdf_job(data_env)
    monkeypatch.setattr(workspace, "pdf_text_layer_quality",
                        lambda _job, value=dict(report): dict(value))
    panel = TaskSetupPanel()
    panel.set_choices(adapter.setup_choices())
    panel.load(adapter.task_setup_view(adapter.EngineConfig(), job_id))
    panel.resize(980, 900)
    panel.show()
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        qt_app.processEvents()
        if panel._scan_quality:
            break
        time.sleep(0.01)
    qt_app.processEvents()
    return panel, job_id


def test_uncertain_scan_shows_the_choice_and_recommends_re_recognition(
        data_env, qt_app, monkeypatch):
    panel, _job_id = _panel(data_env, qt_app, monkeypatch, REPORT)
    try:
        assert panel.advanced_section.is_expanded() is False
        card = panel.scan_choice_card
        assert card.isVisible() is True
        assert card.layer_sample.text() == REPORT["scan_layer_sample"]
        assert card.ocr_sample.text() == REPORT["scan_ocr_sample"]
        assert panel.ocr_mode_box.currentData() == "force"
        assert panel.payload()["ocr"]["mode"] == "force"

        card.layer_radio.click()
        qt_app.processEvents()
        assert panel.ocr_mode_box.currentData() == "auto"
        assert panel.payload()["ocr"]["mode"] == "auto"

        card.ocr_radio.click()
        qt_app.processEvents()
        assert panel.ocr_mode_box.currentData() == "force"
        assert panel.payload()["ocr"]["mode"] == "force"
    finally:
        panel.close()


def test_missing_local_ocr_shows_the_placeholder_and_still_asks(
        data_env, qt_app, monkeypatch):
    panel, _job_id = _panel(data_env, qt_app, monkeypatch,
                            {**REPORT, "scan_ocr_sample": ""})
    try:
        card = panel.scan_choice_card
        assert card.isVisible() is True
        assert card.layer_sample.text() == REPORT["scan_layer_sample"]
        assert "未安装" in card.ocr_sample.text()
        assert panel.ocr_mode_box.currentData() == "force"
    finally:
        panel.close()


def test_normal_digital_pdf_leaves_the_choice_hidden(data_env, qt_app, monkeypatch):
    panel, _job_id = _panel(data_env, qt_app, monkeypatch,
                            {"scan_detected": False, "scan_choice_required": False})
    try:
        assert panel.scan_choice_card.isVisible() is False
        assert panel.ocr_mode_box.currentData() == "auto"
    finally:
        panel.close()


def test_unavailable_local_ocr_is_not_reported_as_not_installed(qt_app):
    from folith.qt.scan_choice import ScanChoiceCard

    card = ScanChoiceCard()
    try:
        card.set_report({**REPORT, "scan_ocr_sample": "",
                         "tesseract": {"reason": "language_unavailable"}})
        assert "不可用" in card.ocr_sample.text()
    finally:
        card.close()


def test_text_layer_only_choice_survives_reselecting_the_layer(
        data_env, qt_app, monkeypatch):
    panel, _job_id = _panel(data_env, qt_app, monkeypatch, REPORT)
    try:
        panel._set_ocr_mode("off")
        panel.scan_choice_card.set_choice("ocr")
        panel.scan_choice_card.layer_radio.click()
        qt_app.processEvents()
        assert panel.ocr_mode_box.currentData() == "off"
    finally:
        panel.close()


def test_prepare_page_quality_check_reads_the_saved_source_language(
        data_env, monkeypatch):
    job_id = _pdf_job(data_env)
    monkeypatch.setattr(core, "_find_tesseract", lambda: "")
    first = workspace.pdf_text_layer_quality(job_id)
    assert first["scan_choice_required"] is True
    assert first["scan_layer_sample"]
    second = workspace.pdf_text_layer_quality(job_id)
    assert second == first
