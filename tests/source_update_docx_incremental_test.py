"""P0-3: a real DOCX revision (R4 v1 -> R5 v1.1) must reach preview and apply.

The fixture is the Run 001 corpus: 20 body paragraphs plus a table, a header and
a footer.  v1.1 deletes M03, inserts M01_NEW, edits M02/M04/M05/M06/M07/M08/M09/
M11/M12, moves human-edited M10, and changes human-edited M12's source.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import core  # noqa: E402
from folith.qt import adapter  # noqa: E402
from folith.source_update.plan import Resolution  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures" / "source_update"
V1 = (FIXTURES / "r4_v1.docx").read_bytes()
V2 = (FIXTURES / "r5_v1_1.docx").read_bytes()


@pytest.fixture()
def docx_job(tmp_path, monkeypatch):
    monkeypatch.setenv("FOLITH_OUTPUT_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path / "data", raising=False)
    paras, _warnings, report = core.extract_document_paragraphs_with_report("R4.docx", V1)
    assert len(paras) == 20
    segments, segmentation = core.segment_source_paragraphs(paras, mode="paragraph")
    assert len(segments) == 20 and segmentation["mode"] == "paragraph"

    state = core.new_job_state("R4.docx")
    state.update(
        p1_done=True, p2_done=True, target_lang="简体中文",
        paras=list(segments), source_paras=list(paras), source_paragraphs=list(paras),
        segmentation={**segmentation, "locked": True},
        extraction_report=report,
        pairs=[
            {"source": text, "target": f"译文 {i}", "reviewed": False,
             "segment_uid": f"seg-u{i:04d}"}
            for i, text in enumerate(segments)
        ],
    )
    state["pairs"][14].update(target="[M10] 已恢复代码块的缩进必须原样保留。",
                              human_edited=True, target_provenance="human_edit")
    state["pairs"][17].update(target="[M12] 诊断日志的保存期限为七天。",
                              human_edited=True, target_provenance="human_edit")
    job_id = "docx-incremental-test"
    core.save_source(job_id, V1)
    core.save_job_state(job_id, state)
    return job_id


def test_v1_1_reaches_preview_and_preserves_protected_text(docx_job):
    payload = adapter.prepare_source_update(docx_job, str(FIXTURES / "r5_v1_1.docx"))
    plan = payload["plan"]
    assert payload["context"]["non_body_units"]["total"] > 0
    assert "非正文" in adapter.source_update_summary_line(payload)

    assert plan.v1_count == 20 and plan.v2_count == 20
    assert plan.summary["added_count"] >= 1
    assert plan.summary["deleted_count"] >= 1
    assert plan.summary["suspected_count"] >= 1

    moved = next(e for e in plan.entries if e.v1_source and "Never remove indentation" in e.v1_source)
    assert moved.v1_index == 14 and moved.v2_index == 18
    # The LCS keeps the exact human-edited paragraph as the anchor and flags a
    # neighbouring move instead; either way the v2 slot is 18 and the target is
    # preserved below.
    assert moved.classification in {"unchanged", "suspected_changed"}
    if moved.classification == "suspected_changed":
        assert moved.suspected_reason == "moved_segment"

    m12 = next(e for e in plan.entries if e.v1_source and "Store the diagnostic log" in e.v1_source)
    assert m12.v1_index == 17 and m12.v2_index == 16
    assert m12.classification == "suspected_changed"
    assert m12.suspected_reason == "protected_source_changed"
    assert m12.v1_human_edited is True

    # A human must resolve the move and the changed protected paragraph.
    for entry in plan.entries:
        if entry.classification != "suspected_changed":
            continue
        if entry.suspected_reason == "moved_segment":
            plan.resolve(entry.entry_id, Resolution.CONFIRM_REUSE)
        else:
            plan.resolve(entry.entry_id, Resolution.CONFIRM_RETRANSLATE)

    updated = adapter.execute_source_update(docx_job, payload)

    by_source = {str(p["source"]): p for p in updated["pairs"]}
    m10 = by_source["[M10] Never remove indentation from a restored code block."]
    assert m10["target"] == "[M10] 已恢复代码块的缩进必须原样保留。"
    assert m10["human_edited"] is True
    assert not m10.get("retranslation_required")

    m12_new = by_source["[M12] Store the diagnostic log for thirty days."]
    assert m12_new["target"] == "[M12] 诊断日志的保存期限为七天。"
    assert m12_new.get("retranslation_required") is True
    assert m12_new.get("source_update_conflict") is True
    assert m12_new.get("human_edited") is True

    assert by_source["[M01_NEW] Verify the input checksum before opening the restored file."]["target"] == ""
    assert by_source["[M01_NEW] Verify the input checksum before opening the restored file."]["retranslation_required"] is True
    assert by_source["[M02] Use a column limit of 72 for the default display."]["target"] == ""
    assert updated["p2_done"] is False

    excluded_sources = {rec.get("source") for rec in updated.get("excluded_segments") or []}
    assert "[M03] The dry run prints the input path without writing a file." in excluded_sources


def test_exported_v1_1_docx_keeps_protected_text_and_reports_non_body(docx_job):
    import io
    import zipfile
    from xml.etree import ElementTree as ET

    from folith.docx_roundtrip import build_roundtrip_docx

    payload = adapter.prepare_source_update(docx_job, str(FIXTURES / "r5_v1_1.docx"))
    plan = payload["plan"]
    for entry in plan.entries:
        if entry.classification != "suspected_changed":
            continue
        if entry.suspected_reason == "moved_segment":
            plan.resolve(entry.entry_id, Resolution.CONFIRM_REUSE)
        else:
            plan.resolve(entry.entry_id, Resolution.CONFIRM_RETRANSLATE)
    updated = adapter.execute_source_update(docx_job, payload)

    buffer, report = build_roundtrip_docx(updated, core.load_source(docx_job))
    data = buffer.getvalue()
    assert data[:2] == b"PK"
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        assert zf.testzip() is None
        document = ET.fromstring(zf.read("word/document.xml"))
        header = ET.fromstring(zf.read("word/header1.xml"))
        footer = ET.fromstring(zf.read("word/footer1.xml"))
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}

    def all_text(root):
        return "\n".join(node.text or "" for node in root.findall(".//w:t", ns))

    body_text = all_text(document)
    assert "[M10] 已恢复代码块的缩进必须原样保留。" in body_text
    assert "[M12] 诊断日志的保存期限为七天。" in body_text
    assert "[M01_NEW]" in body_text
    assert "Verify the input checksum before opening the restored file." in body_text
    # Non-body parts keep the v1.1 source text and are reported, not guessed.
    assert "Operator reference" in all_text(header)
    assert "Test fixture adapted from RFC 8792" in all_text(footer)
    table = document.find(".//w:tbl", ns)
    assert table is not None, "the v1.1 fixture must still contain its table"
    table_text = all_text(table)
    for expected in ("Example", "Input encoding", "UTF-8"):
        assert expected in table_text, (expected, table_text)
    reasons = {item["reason"] for item in report.get("untranslated_units") or []}
    assert "outside_import_scope" in reasons
