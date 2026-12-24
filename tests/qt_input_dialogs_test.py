"""Simple Qt input dialogs keep localized buttons and release their windows."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")

import core  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def restore_language():
    from folith.qt import i18n

    previous = i18n.language()
    yield
    i18n.set_language(previous)


def _capture_dialog_buttons(qapp, monkeypatch, *, text=None, integer=None):
    from PySide6.QtWidgets import QDialog, QInputDialog, QPushButton

    captured = []
    released = []
    original_delete_later = QInputDialog.deleteLater

    def show_and_accept(dialog):
        dialog.show()
        qapp.processEvents()
        captured.append([button.text() for button in dialog.findChildren(QPushButton)])
        if dialog.inputMode() == QInputDialog.InputMode.TextInput:
            if text is not None:
                dialog.setTextValue(text)
        elif integer is not None:
            dialog.setIntValue(integer)
        dialog.close()
        return QDialog.DialogCode.Accepted

    def record_delete_later(dialog):
        released.append(dialog)
        original_delete_later(dialog)

    monkeypatch.setattr(QInputDialog, "exec", show_and_accept)
    monkeypatch.setattr(QInputDialog, "deleteLater", record_delete_later)
    return captured, released


@pytest.mark.parametrize("code", ["zh-CN", "en", "es", "ru", "ar", "fr", "de"])
def test_terms_replacement_dialog_buttons_use_the_ui_language(
        qapp, monkeypatch, code):
    from PySide6.QtWidgets import QTableWidgetItem
    from PySide6.QtCore import Qt

    from folith.qt import i18n
    from folith.qt.terms_panel import TermsPanel

    i18n.set_language(code)
    panel = TermsPanel()
    view = {"rows": [{
        "id": "t1", "source": "Alpha", "preferred": "甲", "status": "candidate",
        "domain": "", "note": "", "occurrences": 1,
    }], "frozen": False, "frozen_version": None, "bypassed": False,
        "quality_mode": True, "started": True, "blocks_start": False,
        "pending_count": 1, "can_stage": True}
    panel.apply("j", view)
    panel.impact_table.setRowCount(1)
    item = QTableWidgetItem("8")
    item.setData(Qt.ItemDataRole.UserRole, 7)
    panel.impact_table.setItem(0, 0, item)
    panel.table.selectRow(0)
    captured, released = _capture_dialog_buttons(qapp, monkeypatch, text="旧名")
    received = []
    panel.replacementRequested.connect(lambda *args: received.append(args))
    panel._request_replacement(False)
    assert received and received[0][1] == "旧名"
    assert set(captured[0]) == {i18n.tr("确定"), i18n.tr("取消")}
    assert len(released) == 1
    panel.deleteLater()


@pytest.mark.parametrize("code", ["zh-CN", "en", "es", "ru", "ar", "fr", "de"])
def test_outline_edit_dialogs_use_localized_buttons_for_every_input(
        qapp, tmp_path, monkeypatch, code):
    from folith.qt import i18n, outline_edit

    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    i18n.set_language(code)
    extracted = {
        "nodes": [{
            "id": "n1", "title": "Original", "level": 1,
            "para_start": 0, "paragraphs": ["A", "B"],
        }],
        "paragraphs": ["A", "B", "C"],
    }
    captured, released = _capture_dialog_buttons(
        qapp, monkeypatch, text="Renamed", integer=2)
    for operation in ("rename", "level", "boundary"):
        captured.clear()
        released.clear()
        assert outline_edit.edit(
            None, f"outline-{code}", extracted, extracted, operation, "n1") is True
        assert set(captured[0]) == {i18n.tr("确定"), i18n.tr("取消")}
        assert len(released) == 1
