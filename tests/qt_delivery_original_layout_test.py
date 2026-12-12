"""#884: the delivery page must persistently explain a withheld original PDF."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from folith.qt import delivery_panel, i18n  # noqa: E402


def _manifest(status: str, *, placed: int = 0, slots: int = 0,
              unresolved: int = 0, with_asset: bool = False) -> dict:
    assets = [{"name": "translation.pdf", "size": 123, "sha256": "a"}]
    if with_asset:
        assets.append({"name": "original_layout.pdf", "size": 456, "sha256": "b"})
    data = {
        "created_at": "2026-12-12T00:00:00+00:00",
        "snapshot_version": 3,
        "assets": assets,
        "renderer_notes": ["原排版 PDF：写入 0 段；未定位 2 段。"],
        "original_layout": {
            "status": status, "placed": placed, "slots": slots,
            "unresolved_items": unresolved, "unfinished": 0,
        },
    }
    if status in {"empty", "skipped"}:
        data["skipped_assets"] = {
            "original_layout.pdf":
                "原排版 PDF 没有写入任何译文（写入 0 段；未定位 2 段），"
                "已不列为交付文件。请改用纯译文 PDF（translation.pdf）或"
                "双语 DOCX（bilingual.docx）。"}
    return data


def _panel(app):
    panel = delivery_panel.DeliveryWorkspace()
    panel.show()
    app.processEvents()
    return panel


def test_empty_original_layout_is_a_persistent_delivery_page_notice():
    app = QApplication.instance() or QApplication([])
    i18n.set_language("zh-CN")
    model = delivery_panel.build_model(_manifest(
        "empty", unresolved=2, with_asset=False))
    assert model.original_layout_status == "empty"
    assert "0" in model.original_layout_note
    assert "translation.pdf" in model.original_layout_note
    assert "bilingual.docx" in model.original_layout_note
    assert model.renderer_notes

    panel = _panel(app)
    try:
        panel.set_model(model)
        app.processEvents()
        assert not panel.original_layout_notice.isHidden()
        assert "未生成" in panel.original_layout_notice.text()
        assert "translation.pdf" in panel.original_layout_notice.text()
    finally:
        panel.close()

    # A later visit/delivery-page rebuild reads the same manifest and keeps it.
    second = _panel(app)
    try:
        second.set_model(delivery_panel.build_model(_manifest(
            "empty", unresolved=2, with_asset=False)))
        app.processEvents()
        assert not second.original_layout_notice.isHidden()
        assert "未定位 2" in second.original_layout_notice.text()
    finally:
        second.close()


def test_partial_original_layout_is_a_line_with_counts():
    app = QApplication.instance() or QApplication([])
    i18n.set_language("zh-CN")
    model = delivery_panel.build_model(_manifest(
        "partial", placed=1, slots=3, unresolved=2, with_asset=True))
    assert model.original_layout_status == "partial"
    assert "1/3" in model.original_layout_note
    assert "未定位 2" in model.original_layout_note
    panel = _panel(app)
    try:
        panel.set_model(model)
        app.processEvents()
        assert not panel.original_layout_notice.isHidden()
        assert "1/3" in panel.original_layout_notice.text()
        assert panel.row_for("original_layout.pdf") is not None
    finally:
        panel.close()


def test_complete_original_layout_has_no_notice():
    app = QApplication.instance() or QApplication([])
    i18n.set_language("zh-CN")
    model = delivery_panel.build_model(_manifest(
        "complete", placed=3, slots=3, with_asset=True))
    assert model.original_layout_status == "complete"
    assert model.original_layout_note == ""
    panel = _panel(app)
    try:
        panel.set_model(model)
        app.processEvents()
        assert panel.original_layout_notice.isHidden()
    finally:
        panel.close()


def test_delivery_notice_is_localized_in_english():
    app = QApplication.instance() or QApplication([])
    try:
        i18n.set_language("en")
        model = delivery_panel.build_model(_manifest(
            "empty", unresolved=2, with_asset=False))
        assert "Original-layout PDF" in model.original_layout_note
        assert "translation.pdf" in model.original_layout_note
        assert "原排版" not in model.original_layout_note
        panel = _panel(app)
        try:
            panel.set_model(model)
            app.processEvents()
            assert "Original-layout PDF" in panel.original_layout_notice.text()
        finally:
            panel.close()
    finally:
        i18n.set_language("zh-CN")
