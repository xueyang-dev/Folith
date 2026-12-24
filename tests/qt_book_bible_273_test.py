"""OC-273 / #676: Book Bible dialog viewing, editing and accepting candidates."""
from __future__ import annotations

import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

import core  # noqa: E402
from folith.qt import adapter  # noqa: E402
from folith.qt.book_bible_dialog import BookBibleDialog  # noqa: E402
from PySide6.QtCore import Qt  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def _make_job(tmp_path, monkeypatch, job_id="qtbookbible27301"):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    state = core.new_job_state("book.docx")
    state.update(
        p1_done=True, p2_done=False, stage="TERMS_PREPARED",
        paras=["The bad patch is near Undershaft."],
        pairs=[{"source": "The bad patch is near Undershaft.",
                "target": "坏区在安德沙夫特附近。"}],
        glossary=core.normalize_glossary([{
            "id": "term-bad", "source": "bad patch", "target": "坏区",
            "preferred": "坏区", "proposed_target": "坏区",
            "behavior": "translate", "status": "candidate",
            "scope": "document",
        }]),
        section_digests=[
            {"unit_id": f"u{index}", "status": "model",
             "key_entities": ["Undershaft"]}
            for index in range(4)
        ],
    )
    core.save_job_state(job_id, state)
    return job_id


def _items(dialog) -> dict:
    output = {}
    for index in range(dialog.tree.topLevelItemCount()):
        item = dialog.tree.topLevelItem(index)
        entry = item.data(0, 0x0100)  # Qt.ItemDataRole.UserRole
        output[entry["source"]] = item
    return output


def _wait_done(app, dialog, timeout=10.0):
    deadline = time.monotonic() + timeout
    while dialog._busy and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)
    app.processEvents()
    assert not dialog._busy, "Book Bible accept did not finish in time"


def test_dialog_shows_pending_candidates_and_accept_all_skips_empty_targets(
        qapp, tmp_path, monkeypatch):
    job_id = _make_job(tmp_path, monkeypatch)
    view = adapter.book_bible_view(job_id)
    dialog = BookBibleDialog(view, job_id=job_id)
    items = _items(dialog)
    assert items["bad patch"].text(1) == "坏区"
    assert items["bad patch"].text(4) == "待确认"
    assert items["Undershaft"].text(1) == ""
    assert "待核实" in items["Undershaft"].text(5)
    assert items["bad patch"].flags() & Qt.ItemFlag.ItemIsEditable
    items["bad patch"].setText(1, "坏补丁")
    dialog.tree.setCurrentItem(items["bad patch"])
    assert dialog.edit_btn.isEnabled()
    assert dialog.accept_selected_btn.isEnabled()

    dialog._accept_all()
    _wait_done(qapp, dialog)
    state = core.load_job_state(job_id)
    entry = next(item for item in state["glossary"]
                 if item["source"] == "bad patch")
    assert entry["status"] == "locked"
    assert entry["preferred"] == "坏补丁"
    assert "已跳过 1 条未填译名的候选。" in dialog.status_label.text()
    refreshed = _items(dialog)
    assert refreshed["bad patch"].text(4) == "已确认"
    assert refreshed["bad patch"].text(1) == "坏补丁"
    assert refreshed["Undershaft"].text(4) == "待确认"
    dialog.close()
    dialog.deleteLater()


def test_dialog_accept_selected_uses_edited_target(
        qapp, tmp_path, monkeypatch):
    job_id = _make_job(tmp_path, monkeypatch, job_id="qtbookbible27302")
    dialog = BookBibleDialog(adapter.book_bible_view(job_id), job_id=job_id)
    item = _items(dialog)["bad patch"]
    item.setText(1, "修补区")
    dialog.tree.setCurrentItem(item)
    dialog._accept_selected()
    _wait_done(qapp, dialog)
    state = core.load_job_state(job_id)
    entry = next(entry for entry in state["glossary"]
                 if entry["source"] == "bad patch")
    assert entry["status"] == "locked"
    assert entry["preferred"] == "修补区"
    dialog.close()
    dialog.deleteLater()


def test_dialog_localizes_categories_and_rename_buttons(qapp, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QInputDialog
    from folith.qt import i18n

    job_id = _make_job(tmp_path, monkeypatch, job_id="qtbookbible27303")
    state = core.load_job_state(job_id)
    state["entity_registry"] = [{
        "id": "ent-open", "source_form": "Undershaft", "preferred_target": "安德沙夫特",
        "status": "human_accepted", "provenance": "human_accepted", "entity_type": "person",
    }]
    core.save_job_state(job_id, state)
    previous = i18n.language()
    try:
        i18n.set_language("en")
        dialog = BookBibleDialog(adapter.book_bible_view(job_id), job_id=job_id)
        items = _items(dialog)
        assert items["bad patch"].text(2) == i18n.tr("术语") == "Terms"
        assert items["Undershaft"].text(2) == i18n.tr("人物") == "Character"
        assert items["bad patch"].text(2) != "term"

        i18n.set_language("zh-CN")
        captured = []
        monkeypatch.setattr(
            QInputDialog, "exec",
            lambda self: captured.append((self.okButtonText(),
                                          self.cancelButtonText())) or 0)
        dialog.tree.setCurrentItem(items["bad patch"])
        dialog._edit_selected_target()
        assert captured == [("确定", "取消")]
        assert "Cancel" not in captured[0] and "OK" not in captured[0]
        dialog.close()
        dialog.deleteLater()
    finally:
        i18n.set_language(previous)


def test_all_book_bible_categories_localize_without_changing_the_stored_value(qapp):
    from folith.qt import i18n
    from folith.qt.book_bible_dialog import _CATEGORY_KEYS, _display_category

    previous = i18n.language()
    try:
        for code in ("zh-CN", "en", "es", "fr", "ru"):
            i18n.set_language(code)
            for raw, key in _CATEGORY_KEYS.items():
                assert _display_category({"category": raw}) == i18n.tr(key)
            assert _display_category({"category": "other_proper"}) == i18n.tr("专名")
            assert _display_category({"entity_type": "person"}) == i18n.tr("人物")
        i18n.set_language("en")
        entry = {"category": "person", "source": "Undershaft"}
        assert _display_category(entry) == "Character"
        assert entry["category"] == "person"
    finally:
        i18n.set_language(previous)


def test_rename_dialog_renders_localized_buttons(qapp, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QInputDialog, QPushButton
    from folith.qt import i18n

    job_id = _make_job(tmp_path, monkeypatch, job_id="qtbookbible27304")
    captured = []

    def show_and_capture(self):
        self.show()
        qapp.processEvents()
        captured.append([button.text() for button in self.findChildren(QPushButton)])
        self.close()
        return 0

    monkeypatch.setattr(QInputDialog, "exec", show_and_capture)
    previous = i18n.language()
    try:
        for code in ("zh-CN", "en", "es", "fr", "ru"):
            i18n.set_language(code)
            dialog = BookBibleDialog(adapter.book_bible_view(job_id), job_id=job_id)
            dialog.tree.setCurrentItem(_items(dialog)["bad patch"])
            captured.clear()
            dialog._edit_selected_target()
            assert set(captured[0]) == {i18n.tr("确定"), i18n.tr("取消")}
            if code == "zh-CN":
                assert "OK" not in captured[0] and "Cancel" not in captured[0]
            dialog.close()
            dialog.deleteLater()
    finally:
        i18n.set_language(previous)
