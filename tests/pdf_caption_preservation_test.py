"""#874: readable native-PDF captions and table source notes must not vanish."""

import fitz

import core
from folith import assets, pdf_ingestion


def _make_pdf(caption_text):
    document = fitz.open()
    page = document.new_page(width=612, height=792)
    page.insert_text((72, 30), "Folith running header", fontsize=9)
    page.insert_text(
        (72, 100),
        "The model reads the conditional text embedding before inference.",
        fontsize=11,
    )
    page.insert_text((72, 140), "It then steers the hidden states.", fontsize=11)
    page.insert_text((72, 200), caption_text, fontsize=8)
    page.insert_text((72, 780), "7", fontsize=9)
    try:
        return document.tobytes()
    finally:
        document.close()


def _translation_spans(report, needle):
    document = report["document_ir"]
    blocks = {block["block_id"]: block for block in document["blocks"]}
    spans = []
    for block_id in document["translation_block_ids"]:
        block = blocks[block_id]
        if needle in block["text"]:
            spans.extend(block["source_anchor"]["source_spans"])
    return spans


def test_native_figure_caption_enters_translation_with_source_position():
    caption = (
        "Figure 1: An example of the conditional text embedding task. "
        "Notably, conditions are coarser-grained than labels."
    )
    data = _make_pdf(caption)

    paragraphs, warnings, report = core.extract_document_paragraphs_with_report(
        "paper.pdf", data)

    joined = "\n".join(paragraphs)
    assert "Figure 1:" in joined
    assert "coarser-grained" in joined
    assert report["status"] == "complete", report["unsupported"]
    assert not report.get("unsupported")
    spans = _translation_spans(report, "Figure 1:")
    assert spans and spans[0]["page_id"] == "p1"
    assert spans[0].get("bbox")
    # Ordinary furniture keeps its own rule.
    assert "running header" not in joined
    assert "7" not in paragraphs
    assert not warnings or all("图注" not in warning for warning in warnings)


def test_native_table_source_note_enters_translation():
    note = "Source: Original table for this publication."
    data = _make_pdf(note)

    paragraphs, _warnings, report = core.extract_document_paragraphs_with_report(
        "report.pdf", data)

    assert note in paragraphs
    assert report["status"] == "complete"
    spans = _translation_spans(report, "Source:")
    assert spans and spans[0]["page_id"] == "p1"


def test_readable_omissions_reports_a_skipped_caption_with_page_and_sample():
    layouts = [
        {"role": "body", "text": "Body text.", "page_number": 1},
        {"role": "caption", "text": "Figure 1: A method overview.",
         "page_number": 3},
    ]

    entries = pdf_ingestion.readable_omissions(layouts, ["Body text."])

    assert len(entries) == 1
    entry = entries[0]
    assert entry["kind"] == "caption"
    assert entry["count"] == 1
    assert entry["pages"] == [3]
    assert "Figure 1" in entry["sample"]
    assert "图注" in entry["label"]

    included = pdf_ingestion.readable_omissions(
        layouts, ["Body text.", "Figure 1: A method overview."])
    assert included == []


def test_extraction_report_marks_partial_when_a_caption_is_omitted(monkeypatch):
    entry = {
        "kind": "caption",
        "label": "图注与表注",
        "count": 1,
        "detail": "1 条图注与表注（第 1 页）未进入翻译。",
        "sample": "Figure 1: An example.",
        "pages": [1],
    }
    monkeypatch.setattr(
        core._pdf_ingestion, "readable_omissions",
        lambda layouts, paragraphs: [dict(entry)])

    _paragraphs, warnings, report = core.extract_document_paragraphs_with_report(
        "paper.pdf", _make_pdf("Figure 1: An example."))

    assert report["status"] == "partial"
    assert report["unsupported"] == [entry]
    assert report["unsupported_total"] == 1
    assert any("图注" in warning for warning in warnings)


def test_delivery_manifest_carries_known_omissions_and_extraction_status():
    state = core.new_job_state("paper.pdf")
    state["extraction_report"] = {
        "status": "partial",
        "unsupported": [
            {"kind": "caption", "label": "图注与表注", "count": 2,
             "detail": "2 条图注与表注未进入翻译。", "sample": "Source: …",
             "pages": [1, 2]},
        ],
    }

    manifest = assets.build_delivery_manifest(state, "job-caption")

    assert manifest["extraction_status"] == "partial"
    assert manifest["known_omissions"] == [
        {"kind": "caption", "label": "图注与表注", "count": 2,
         "detail": "2 条图注与表注未进入翻译。", "sample": "Source: …",
         "pages": [1, 2]},
    ]


def test_delivery_manifest_is_clean_without_known_omissions():
    state = core.new_job_state("plain.pdf")
    state["extraction_report"] = {"status": "complete", "unsupported": []}

    manifest = assets.build_delivery_manifest(state, "job-plain")

    assert manifest["extraction_status"] == "complete"
    assert manifest["known_omissions"] == []
