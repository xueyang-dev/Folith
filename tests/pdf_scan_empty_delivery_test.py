"""#884: an original-layout PDF with no placed translation is not a deliverable."""

import json

import core
from original_pdf_renderer_test import _pdf_with_lines, _scanned_pdf, _scan_state, _state


def _delivery_job(monkeypatch, tmp_path, job_id, filename, source, pairs,
                  extraction_report=None):
    """A job the delivery builder can freeze without the translation pipeline."""
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    state = core.new_job_state(filename)
    texts = [pair["source"] for pair in pairs]
    state.update({
        "p1_done": True, "p2_done": True, "source_lang": "en",
        "target_lang": "简体中文",
        "paras": texts, "source_paragraphs": texts, "source_paras": texts,
        "segmentation": {"mode": "sentence", "paragraph_ranges": [
            {"paragraph_index": index, "start": index, "end": index + 1,
             "gate": {"status": "passed", "reason": "lossless_sentence_split"}}
            for index in range(len(texts))]},
        "pairs": pairs,
        "extraction_report": extraction_report or {},
        "delivery_config": dict(core.default_delivery_config(),
                                deliver_original_pdf=True),
    })
    core.save_job_state(job_id, state)
    core.save_source(job_id, source)
    return core.build_delivery_assets(job_id, state)


def _scan_pairs():
    """A scan job whose VLM regions were never persisted as verified geometry."""
    pairs = _scan_state(_scanned_pdf())["pairs"]
    pairs[0]["source_spans"] = [{
        "page_id": "p1", "block_id": None, "char_start": None, "char_end": None,
        "bbox": None, "region_id": None, "grounding_method": "page_only",
        "grounding_quality": "page_only"}]
    return pairs


def _scan_report():
    return _scan_state(_scanned_pdf())["extraction_report"]


def test_scan_without_verified_regions_is_not_delivered_as_original_pdf(
        tmp_path, monkeypatch):
    source = _scanned_pdf()
    pairs = _scan_pairs()
    bundle = _delivery_job(monkeypatch, tmp_path, "scan-empty", "scan.pdf",
                           source, pairs, _scan_report())

    assert "original_layout.pdf" not in bundle
    assert "original_layout_report.json" not in bundle
    manifest = json.loads(bundle["delivery_manifest.json"])
    reason = manifest["skipped_assets"]["original_layout.pdf"]
    assert "0" in reason and "未定位" in reason
    assert "translation.pdf" in reason and "bilingual.docx" in reason
    summary = manifest["original_layout"]
    assert summary["status"] == "empty"
    assert summary["deliverable"] is False
    assert summary["placed"] == 0
    assert summary["unresolved_items"] == 1
    notes = manifest["renderer_notes"]
    assert any(isinstance(note, dict)
               and note.get("code") == "original_layout.empty"
               and note.get("params", {}).get("unresolved") == 1
               for note in notes)


def test_partial_original_layout_reports_placed_and_unlocated_counts(
        tmp_path, monkeypatch):
    source = _pdf_with_lines(["The placed source sentence."])
    state = _state(source, [("The placed source sentence.", "已写入的译文。")])
    pairs = list(state["pairs"])
    pairs.append({
        "source": "A scanned sentence without a verified region.",
        "target": "没有可核对位置的扫描句。",
        "source_spans": [{
            "page_id": "p1", "block_id": None, "char_start": None,
            "char_end": None, "bbox": None, "region_id": None,
            "grounding_method": "page_only", "grounding_quality": "page_only"}],
    })
    bundle = _delivery_job(monkeypatch, tmp_path, "scan-partial", "doc.pdf",
                           source, pairs, state["extraction_report"])

    assert bundle["original_layout.pdf"].startswith(b"%PDF")
    manifest = json.loads(bundle["delivery_manifest.json"])
    assert "original_layout.pdf" not in manifest["skipped_assets"]
    summary = manifest["original_layout"]
    assert summary["status"] == "partial"
    assert summary["deliverable"] is True
    assert summary["placed"] == 1
    assert summary["slots"] == 1
    assert summary["unresolved_items"] == 1
    notes = manifest["renderer_notes"]
    partial = next(note for note in notes
                   if isinstance(note, dict)
                   and note.get("code") == "original_layout.partial")
    assert partial["params"]["placed"] == 1
    assert partial["params"]["slots"] == 1
    assert partial["params"]["unresolved"] == 1


def test_text_layer_pdf_keeps_delivering_the_original_layout_pdf(
        tmp_path, monkeypatch):
    source = _pdf_with_lines(["A sentence that will be translated."])
    state = _state(source, [("A sentence that will be translated.",
                             "一句会被翻译的文本。")])
    bundle = _delivery_job(monkeypatch, tmp_path, "scan-native", "doc.pdf",
                           source, state["pairs"], state["extraction_report"])

    assert bundle["original_layout.pdf"].startswith(b"%PDF")
    manifest = json.loads(bundle["delivery_manifest.json"])
    assert "original_layout.pdf" not in manifest["skipped_assets"]
    summary = manifest["original_layout"]
    assert summary["status"] == "complete"
    assert summary["placed"] == 1
    assert summary["unresolved_items"] == 0
