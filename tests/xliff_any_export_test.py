"""#526: any task (DOCX/EPUB/PDF/TXT/MD) exports as generated XLIFF 1.2.

Covers the file-level export (schema-valid, correct datatype, translations
round-trip through the product's own importer), the honest failure reasons, and
the delivery-workspace entry a user actually clicks.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import core  # noqa: E402
from folith.qt import xliff_io  # noqa: E402
from xliff12_schema_validation_test import SCHEMAS, _issues  # noqa: E402


@pytest.fixture
def env(tmp_path, monkeypatch):
    from folith.storage import job_repository as repo

    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path / "data")
    (tmp_path / "data").mkdir()
    repo.invalidate_cache()
    yield tmp_path
    repo.invalidate_cache()


def _job(job_id: str, filename: str, pairs, **extra) -> str:
    state = core.new_job_state(filename)
    state.update(p1_done=True, p2_done=True, source_lang="English",
                 target_lang="简体中文", pairs=pairs,
                 paras=[pair["source"] for pair in pairs], **extra)
    core.save_job_state(job_id, state)
    return job_id


def _pair(index: int, target: str = "") -> dict:
    return {"uid": f"u{index}", "source": f"Sentence {index}.",
            "target": target}


def _assert_valid(path: Path) -> None:
    data = path.read_bytes()
    for name, schema in SCHEMAS:
        issues = _issues(schema, data)
        assert not issues, f"{name}: {issues}"


@pytest.mark.parametrize("filename,datatype", [
    ("book.docx", "x-docx"),
    ("book.epub", "x-epub"),
    ("book.pdf", "x-pdf"),
    ("book.txt", "plaintext"),
    ("book.md", "plaintext"),
])
def test_every_source_format_exports_a_schema_valid_xliff(env, filename, datatype):
    job_id = _job(f"job-{Path(filename).stem}", filename,
                  [_pair(0, "第一句。"), _pair(1, "第二句。")])
    destination = env / f"{Path(filename).stem}.xlf"
    result = xliff_io.export_any_file(job_id, str(destination))
    assert destination.is_file()
    assert result["units"] == 2
    _assert_valid(destination)
    xml = destination.read_text(encoding="utf-8")
    assert f'datatype="{datatype}"' in xml
    assert f'original="{filename}"' in xml
    assert 'target-language="zh-CN"' in xml


def test_exported_translations_round_trip_through_the_product_importer(env):
    pairs = [_pair(0, "第一句。"), _pair(1, "第二句。")]
    job_id = _job("roundtrip", "book.docx", pairs)
    destination = env / "roundtrip.xlf"
    xliff_io.export_any_file(job_id, str(destination))

    imported = xliff_io.import_file(str(destination))
    state = core.load_job_state(imported["job_id"])
    assert [pair["target"] for pair in state["pairs"]] == ["第一句。", "第二句。"]
    assert [pair["source"] for pair in state["pairs"]] == [p["source"] for p in pairs]
    assert not (imported.get("report") or {}).get("rejections")


def test_export_of_a_task_without_segments_says_what_is_missing(env):
    job_id = _job("empty", "book.txt", [])
    with pytest.raises(ValueError) as error:
        xliff_io.export_any_file(job_id, str(env / "empty.xlf"))
    assert "还没有段落" in str(error.value)


def test_export_refuses_locked_segment_with_a_one_based_reason(env):
    pairs = [_pair(0, "第一句。"),
             {**_pair(1, "第二句。"),
              "external_segment": {"locked": True, "locked_attribute": "c:locked=true"}}]
    job_id = _job("locked", "book.docx", pairs)
    with pytest.raises(ValueError) as error:
        xliff_io.export_any_file(job_id, str(env / "locked.xlf"))
    message = str(error.value)
    assert "段 2" in message and "锁定" in message


def test_export_refuses_inline_tags_with_their_ids(env):
    pairs = [{**_pair(0, "第一句。"), "source": "Click \ue000t1\ue001."}]
    job_id = _job("inline", "book.docx", pairs)
    with pytest.raises(ValueError) as error:
        xliff_io.export_any_file(job_id, str(env / "inline.xlf"))
    assert "内联标签" in str(error.value) and "t1" in str(error.value)


def test_export_refuses_a_destination_inside_the_task_data_directory(env):
    job_id = _job("inside", "book.docx", [_pair(0, "第一句。")])
    with pytest.raises(ValueError):
        xliff_io.export_any_file(job_id, str(env / "data" / "inside.xlf"))


# ---------------------------------------------------------------------------
# #526 · the entry a user clicks
# ---------------------------------------------------------------------------
import os  # noqa: E402

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["FOLITH_QT_NONINTERACTIVE"] = "1"
pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402


@pytest.fixture(scope="module")
def qt_app():
    from folith.qt import style

    instance = QApplication.instance() or QApplication([])
    style.set_current_theme("light")
    style.apply_theme(instance, "light")
    yield instance


def test_delivery_workspace_exposes_the_xliff_exchange_entry(qt_app):
    from folith.qt import delivery_panel

    workspace = delivery_panel.DeliveryWorkspace()
    try:
        assert workspace.any_xliff_export.isVisible() or not workspace.isVisible()
        workspace.set_any_xliff_availability(3)
        assert workspace.any_xliff_export.isEnabled()
        assert workspace.any_xliff_reason.text() == ""

        workspace.set_any_xliff_availability(0)
        assert not workspace.any_xliff_export.isEnabled()
        assert "还没有可导出的译文段" in workspace.any_xliff_reason.text()

        exports: list[bool] = []
        imports: list[bool] = []
        workspace.anyXliffExportRequested.connect(lambda: exports.append(True))
        workspace.anyXliffImportRequested.connect(lambda: imports.append(True))
        workspace.set_any_xliff_availability(1)
        workspace.any_xliff_export.click()
        workspace.any_xliff_import.click()
        assert exports == [True]
        assert imports == [True]
    finally:
        workspace.deleteLater()


def test_xliff_exchange_entry_is_translated(qt_app):
    from folith.qt import delivery_panel, i18n

    saved = i18n._state["code"]
    try:
        i18n.set_language("en")
        workspace = delivery_panel.DeliveryWorkspace()
        try:
            assert workspace.any_xliff_export.text().startswith("Export XLIFF 1.2")
            assert workspace.any_xliff_import.text().startswith("Import bilingual file")
        finally:
            workspace.deleteLater()
    finally:
        i18n.set_language(saved)


def test_export_flags_segments_with_open_review_findings(env, monkeypatch):
    """CX-79: unresolved review findings must survive as needs-review units."""
    import folith.delivery as delivery

    monkeypatch.setattr(
        delivery, "unresolved_findings",
        lambda state: [{"segment_id": 1, "severity": "actionable"}])
    job_id = _job("findings", "book.docx", [_pair(0, "第一句。"), _pair(1, "第二句。")])
    destination = env / "findings.xlf"
    xliff_io.export_any_file(job_id, str(destination))
    xml = destination.read_text(encoding="utf-8")
    assert 'state="needs-review-translation"' in xml
    assert 'state="translated"' in xml


def test_export_rejects_xml_control_characters_outside_source_and_target(env):
    job_id = _job("bad-reason", "book.txt",
                  [_pair(0, "第一句。")],
                  excluded_segments=[{"excluded_id": "x1", "index": 0,
                                      "source": "S", "target": "",
                                      "reason": "bad\x00reason"}])
    with pytest.raises(ValueError):
        xliff_io.export_any_file(job_id, str(env / "bad-reason.xlf"))
