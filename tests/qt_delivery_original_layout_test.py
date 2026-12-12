"""#884: the delivery page must persistently explain a withheld original PDF."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QLabel, QPushButton  # noqa: E402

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
        "renderer_notes": (
            [] if status == "complete" else
            ["原排版 PDF：写入 {v0}/{v1} 段；未定位 {v2} 段。".format(
                v0=placed, v1=slots, v2=unresolved)]
            if status == "partial" else
            ["原排版 PDF：写入 0 段；未定位 2 段。"]),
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
            assert "原排版" not in panel.original_layout_notice.text()
        finally:
            panel.close()
    finally:
        i18n.set_language("zh-CN")


def _snapshot_from_delivery_manifest(tmp_path, delivery_manifest: dict):
    """Create a real snapshot with the delivery manifest as an asset (#884)."""
    import json

    import core
    from folith import snapshots

    state = core.new_job_state("scan.pdf")
    state.update(
        p1_done=True, p2_done=True, delivery_status="final",
        pairs=[{"source": "source", "target": "target"}],
    )
    assets = {"delivery_manifest.json": json.dumps(
        delivery_manifest, ensure_ascii=False).encode("utf-8"),
        "translation.pdf": b"%PDF-1.4"}
    if delivery_manifest.get("original_layout", {}).get("deliverable"):
        assets["original_layout.pdf"] = b"%PDF-1.4 layout"
    root = tmp_path / "job"
    snapshots.create_snapshot(
        root, "job-923", state, assets,
        {"filename": "scan.pdf", "source_hash": "hash"}, None)
    latest = snapshots.latest_snapshot(root)
    assert latest is not None
    return latest


def test_real_empty_snapshot_keeps_the_omission_notice(tmp_path):
    latest = _snapshot_from_delivery_manifest(tmp_path, {
        "assets": [{"name": "translation.pdf", "size": 1, "sha256": "a"}],
        "created_at": "2026-12-12T00:00:00+00:00",
        "renderer_notes": ["原排版 PDF：写入 0 段；未定位 2 段；缺字形 1 处。"],
        "skipped_assets": {
            "original_layout.pdf":
                "原排版 PDF 没有写入任何译文（写入 0 段；未定位 2 段），"
                "已不列为交付文件。请改用纯译文 PDF（translation.pdf）或"
                "双语 DOCX（bilingual.docx）。"},
        "original_layout": {
            "status": "empty", "deliverable": False, "placed": 0, "slots": 0,
            "unresolved_items": 2, "unfinished": 0},
    })
    # The snapshot manifest itself must carry the page's persistent fields.
    assert latest["original_layout"]["status"] == "empty"
    assert latest["skipped_assets"]["original_layout.pdf"]
    assert latest["renderer_notes"]
    model = delivery_panel.build_model(latest)
    assert model.original_layout_status == "empty"
    assert "translation.pdf" in model.original_layout_note
    app = QApplication.instance() or QApplication([])
    i18n.set_language("zh-CN")
    panel = _panel(app)
    try:
        panel.set_model(model)
        app.processEvents()
        assert not panel.original_layout_notice.isHidden()
        assert "未定位 2" in panel.original_layout_notice.text()
        # renderer_notes are rendered too, not just stored on the model.
        assert "缺字形 1" in panel.original_layout_notice.text()
    finally:
        panel.close()


def test_real_partial_snapshot_keeps_counts_and_renderer_notes(tmp_path):
    latest = _snapshot_from_delivery_manifest(tmp_path, {
        "assets": [{"name": "translation.pdf", "size": 1, "sha256": "a"},
                   {"name": "original_layout.pdf", "size": 2, "sha256": "b"}],
        "created_at": "2026-12-12T00:00:00+00:00",
        "renderer_notes": ["原排版 PDF：1 处译文超出源文位置的范围。"],
        "original_layout": {
            "status": "partial", "deliverable": True, "placed": 1, "slots": 3,
            "unresolved_items": 2, "unfinished": 0},
    })
    assert latest["original_layout"]["status"] == "partial"
    model = delivery_panel.build_model(latest)
    assert model.original_layout_status == "partial"
    assert "1/3" in model.original_layout_note
    app = QApplication.instance() or QApplication([])
    i18n.set_language("zh-CN")
    panel = _panel(app)
    try:
        panel.set_model(model)
        app.processEvents()
        assert "1/3" in panel.original_layout_notice.text()
        assert "超出源文位置" in panel.original_layout_notice.text()
    finally:
        panel.close()


def test_real_complete_snapshot_has_no_original_layout_notice(tmp_path):
    latest = _snapshot_from_delivery_manifest(tmp_path, {
        "assets": [{"name": "translation.pdf", "size": 1, "sha256": "a"},
                   {"name": "original_layout.pdf", "size": 2, "sha256": "b"}],
        "created_at": "2026-12-12T00:00:00+00:00",
        "renderer_notes": [],
        "original_layout": {
            "status": "complete", "deliverable": True, "placed": 3, "slots": 3,
            "unresolved_items": 0, "unfinished": 0},
    })
    assert latest["original_layout"]["status"] == "complete"
    model = delivery_panel.build_model(latest)
    assert model.original_layout_status == "complete"
    assert model.original_layout_note == ""
    app = QApplication.instance() or QApplication([])
    i18n.set_language("zh-CN")
    panel = _panel(app)
    try:
        panel.set_model(model)
        app.processEvents()
        assert panel.original_layout_notice.isHidden()
    finally:
        panel.close()


def test_old_snapshot_without_delivery_fields_is_safe(tmp_path):
    """A snapshot frozen before #884 must not crash the delivery page."""
    import json

    import core
    from folith import snapshots

    state = core.new_job_state("old.pdf")
    state.update(p1_done=True, p2_done=True, delivery_status="final",
                 pairs=[{"source": "a", "target": "b"}])
    root = tmp_path / "old-job"
    snapshots.create_snapshot(
        root, "old-job", state,
        {"delivery_manifest.json": json.dumps(
            {"assets": [{"name": "translation.pdf", "size": 1, "sha256": "a"}]}
        ).encode("utf-8"), "translation.pdf": b"%PDF"},
        {"filename": "old.pdf", "source_hash": "h"}, None)
    latest = snapshots.latest_snapshot(root)
    assert latest is not None
    model = delivery_panel.build_model(latest)
    assert model.original_layout_status == ""
    assert model.original_layout_note == ""
    assert model.renderer_notes == ()


def test_structured_renderer_notes_are_localized_in_english_and_german():
    app = QApplication.instance() or QApplication([])
    notes = [
        {"code": "original_layout.empty", "params": {"unresolved": 2}},
        {"code": "original_layout.missing_glyphs", "params": {"count": 1}},
        {"code": "original_format_docx.preserved",
         "params": {"count": 2, "kind": "textbox"}},
    ]
    try:
        for language in ("en", "de"):
            i18n.set_language(language)
            manifest = _manifest("empty", unresolved=2, with_asset=False)
            manifest["renderer_notes"] = notes
            model = delivery_panel.build_model(manifest)
            panel = _panel(app)
            try:
                panel.set_model(model)
                app.processEvents()
                texts = [panel.original_layout_notice.text()]
                texts.extend(widget.text() for widget in panel.findChildren(QLabel)
                             if widget.isVisibleTo(panel))
                texts.extend(widget.text() for widget in panel.findChildren(QPushButton)
                             if widget.isVisibleTo(panel) and widget.text())
                text = "\n".join(texts)
                assert text.strip(), language
                assert not any("\u4e00" <= char <= "\u9fff" for char in text), (
                    language, text)
                assert not any("\u4e00" <= char <= "\u9fff"
                               for note in model.renderer_notes for char in note), (
                    language, model.renderer_notes)
            finally:
                panel.close()
    finally:
        i18n.set_language("zh-CN")


def test_legacy_known_note_is_localized_and_unknown_text_stays_raw():
    QApplication.instance() or QApplication([])
    try:
        i18n.set_language("en")
        manifest = _manifest("empty", unresolved=2, with_asset=False)
        manifest["renderer_notes"] = [
            "原排版 PDF：写入 0 段；未定位 2 段；缺字形 1 处。",
            "custom old note",
        ]
        model = delivery_panel.build_model(manifest)
        assert any("Original-layout PDF" in note
                   for note in model.renderer_notes)
        assert any("missing glyphs" in note for note in model.renderer_notes)
        assert "custom old note" in model.renderer_notes
        assert not any("原排版" in note for note in model.renderer_notes)
    finally:
        i18n.set_language("zh-CN")


def test_structured_notes_survive_a_real_snapshot_and_render_in_english(tmp_path):
    latest = _snapshot_from_delivery_manifest(tmp_path, {
        "assets": [{"name": "translation.pdf", "size": 1, "sha256": "a"}],
        "created_at": "2026-12-12T00:00:00+00:00",
        "renderer_notes": [
            {"code": "original_layout.empty", "params": {"unresolved": 2}},
            {"code": "original_layout.missing_glyphs", "params": {"count": 1}},
        ],
        "original_layout": {
            "status": "empty", "deliverable": False, "placed": 0, "slots": 0,
            "unresolved_items": 2, "unfinished": 0},
    })
    assert latest["renderer_notes"][0]["code"] == "original_layout.empty"
    app = QApplication.instance() or QApplication([])
    try:
        i18n.set_language("en")
        model = delivery_panel.build_model(latest)
        assert any("Original-layout PDF" in note for note in model.renderer_notes)
        assert any("missing glyphs" in note for note in model.renderer_notes)
        panel = _panel(app)
        try:
            panel.set_model(model)
            app.processEvents()
            text = panel.original_layout_notice.text()
            assert "Original-layout PDF" in text
            assert not any("\u4e00" <= char <= "\u9fff" for char in text), text
        finally:
            panel.close()
    finally:
        i18n.set_language("zh-CN")
