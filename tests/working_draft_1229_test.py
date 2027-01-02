"""#1229: untranslated paragraphs never keep the user from a working draft."""
from __future__ import annotations

import json
from io import BytesIO

import pytest
from docx import Document

import core
from folith import delivery, working_draft
from folith.application import cli_run, commands
from folith.application.working_export import validation_summary
from folith.engine.glossary_checks import is_no_translation_needed

BODY = "The museum opened its doors to visitors."
LONG = "This paragraph describes the transmission of a manuscript across several provinces. " * 5


def _seed(monkeypatch, tmp_path, rows, *, gate=()):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path / "data")
    state = core.new_job_state("book.txt")
    state.update(
        p1_done=True, p2_done=True, report_enabled=False, target_lang="简体中文",
        paras=[source for source, _ in rows],
        pairs=[{"source": source, "target": target} for source, target in rows],
        delivery_config=core.normalize_delivery_config({
            "deliver_plain_docx": True, "deliver_bilingual_docx": True,
            "deliver_tmx": True, "deliver_jsonl": True}))
    real = core._audit_source_quality_for_state
    monkeypatch.setattr(core, "_audit_source_quality_for_state", lambda value: {
        **real(value), "flags": [
            {"segment_index": index, "text": rows[index][0], "reasons": ["fragment"]}
            for index in gate]})
    core.save_job_state("draft", state)
    return state


def _export(tmp_path, dry_run=False):
    return cli_run._export_locked(core, "draft", tmp_path / "out", working=True,
                                  snapshot=None, dry_run=dry_run)


def _docx_text(data):
    document = Document(BytesIO(data))
    cells = [cell.text for table in document.tables for row in table.rows for cell in row.cells]
    return "\n".join([p.text for p in document.paragraphs] + cells)


def test_draft_is_exported_and_lists_untranslated_segments(monkeypatch, tmp_path):
    state = _seed(monkeypatch, tmp_path, [
        (BODY, "博物馆向访客敞开了大门。"), ("Stray heading", ""), ("kati stud", "")], gate=[2])
    preview = _export(tmp_path, dry_run=True)
    assert preview["exportable"] and preview["untranslated"]["segments"] == [2, 3]

    result = _export(tmp_path)
    assert result["untranslated"]["count"] == 2
    assert "第 2–3 段" in result["untranslated"]["summary"]
    files = {item["raw_name"] if "raw_name" in item else item["name"]: item["path"]
             for item in result["files"]}
    read = lambda part: next(open(path, "rb").read() for name, path in files.items() if part in name)
    for kind in ("translation.docx", "bilingual.docx"):
        text = _docx_text(read(kind))
        assert "【未译】Stray heading" in text and "【未译】kati stud" in text
    # Source text must never enter reusable data as if it were a translation.
    assert "未译】" not in read("memory.tmx").decode("utf-8")
    assert "未译】" not in read("bilingual.jsonl").decode("utf-8")
    assert json.loads(read("delivery_manifest.json"))["export_kind"] == "working"
    assert core.load_job_state("draft")["pairs"] == state["pairs"]


def test_formal_delivery_still_waits_for_untranslated_segments(monkeypatch, tmp_path):
    state = _seed(monkeypatch, tmp_path, [(BODY, "博物馆敞开了大门。"), ("kati stud", "")], gate=[1])
    assert core.validate_delivery_translation_state(state)["blocking"]
    with pytest.raises(RuntimeError, match="最终交付未通过"):
        core.create_delivery_snapshot("draft", state)
    assert core.list_delivery_snapshots("draft") == []


def test_real_loss_still_stops_the_draft_and_names_its_segment(monkeypatch, tmp_path):
    state = _seed(monkeypatch, tmp_path, [(LONG, "短译"), ("Stray heading", "")])
    summary = validation_summary(state)
    assert not summary["exportable"]
    assert {item["segment"] for item in summary["blockers"]} == {1}
    assert summary["untranslated"]["segments"] == [2]
    with pytest.raises(Exception) as caught:
        _export(tmp_path)
    assert "第 1 段译文疑似遗漏或被截断" in str(caught.value)
    assert "不能为空" not in str(caught.value)


def test_format_override_survives_untranslated_segments(monkeypatch, tmp_path):
    state = _seed(monkeypatch, tmp_path, [(BODY, "博物馆敞开了大门。"), ("Stray heading", "")])
    bundle = commands.build_working_delivery_bundle(
        "draft", state, delivery_config=core.normalize_delivery_config(
            {"deliver_plain_docx": False, "deliver_bilingual_docx": True}))
    assert "bilingual.docx" in bundle and "translation.docx" not in bundle


def test_gate_finding_with_a_translation_is_still_a_blocker():
    state = {"pairs": [{"source": "kati stud", "target": "卡提"}]}
    assert not delivery.is_untranslated_target_blocker(
        state, {"type": "source_quality_gate", "segment_index": 0})


def test_excluded_segments_are_not_marked_and_labels_follow_the_target():
    state = {"target_lang": "English", "pairs": [
        {"source": "标题", "target": ""}, {"source": "页码", "target": "", "excluded": True}]}
    marked = working_draft.reader_state(state)["pairs"]
    assert [pair["target"] for pair in marked] == ["[Untranslated] 标题", ""]
    assert state["pairs"][0]["target"] == ""


def test_segment_ranges():
    assert working_draft.format_segments([3, 4, 5, 9]) == "3–5、9"
    assert working_draft.format_segments(range(1, 99, 2), limit=2) == "1、3 等"


def test_rows_of_roman_numerals_need_no_translation():
    for text in ("II IV", "VI. VII. VIII.", "VI VII VU IX", "XX XI XI XII XIV XXVIII"):
        assert is_no_translation_needed(text)
    for text in ("I", "MIX", "CIVIL", "VI The Quest", "I saw",
                 "LI XIU", "LIU XIU", "CUI LI", "LU XI", "LI XI", "C. L."):
        assert not is_no_translation_needed(text)


def test_reports_count_marked_paragraphs_as_untranslated():
    from folith.docx_roundtrip import write_roundtrip_docx
    from folith.epub import build_bilingual_epub, build_translation_epub

    document = Document()
    for text in (BODY, "Stray heading"):
        document.add_paragraph(text)
    buffer = BytesIO()
    document.save(buffer)
    source = buffer.getvalue()
    state = core.new_job_state("book.docx")
    state.update(p1_done=True, p2_done=True, target_lang="简体中文",
                 paras=[BODY, "Stray heading"], source_paras=[BODY, "Stray heading"],
                 pairs=[{"source": BODY, "target": "博物馆敞开了大门。"},
                        {"source": "Stray heading", "target": ""}])
    marked = working_draft.reader_state(state)
    for build in (build_translation_epub, build_bilingual_epub):
        _data, report = build(marked, source, job_id="draft")
        assert report["missing_translation_count"] == 1
        assert "1 个翻译单元尚无译文。" in report["warnings"]
    data, report = write_roundtrip_docx(source, marked)
    assert "【未译】Stray heading" in _docx_text(data)
    assert [item["reason"] for item in report["untranslated_units"]] == ["no_target"]
