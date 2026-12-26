"""Text-layer PDF footnotes, captions and mixed-page native block cleanup."""
from __future__ import annotations

import fitz
import pytest

from folith import pdf_ingestion as pi
from folith.document_ir import PageEnvelope, PageUnderstanding, SemanticBlock
from folith.document_understanding import (
    VisualDocumentAssembler,
    _footnote_continues_across_page,
    understand_mixed_pdf,
)
from folith.spatial_index import SpatialTextIndex, align_blocks


def _footnote_pdf() -> bytes:
    doc = fitz.open()
    page = doc.new_page(width=400, height=600)
    page.insert_text(
        (50, 80),
        "The experiment produced a stable result across trials and then",
        fontsize=11,
    )
    page.insert_text(
        (50, 96),
        "confirmed the effect in the second laboratory.",
        fontsize=11,
    )
    page.draw_line((50, 480), (130, 480), width=0.5)
    page.insert_text(
        (50, 500),
        "1. This footnote explains the measurement error carefully.",
        fontsize=9.5,
    )
    data = doc.tobytes()
    doc.close()
    return data


def _bibliography_pdf() -> bytes:
    doc = fitz.open()
    page = doc.new_page(width=400, height=600)
    page.insert_text(
        (50, 80),
        "This article reviews the history of the harbour and its trade records.",
        fontsize=11,
    )
    page.insert_text((50, 120), "References", fontsize=13)
    page.draw_line((50, 480), (130, 480), width=0.5)
    page.insert_text(
        (50, 500),
        "[1] Smith, J. A History of the Harbour. Press, 2001.",
        fontsize=9,
    )
    page.insert_text(
        (50, 520),
        "[2] Jones, B. Trade and Shipping. Press, 2003.",
        fontsize=9,
    )
    data = doc.tobytes()
    doc.close()
    return data


def _caption_pdf() -> bytes:
    doc = fitz.open()
    page = doc.new_page(width=400, height=600)
    page.insert_text(
        (50, 80),
        "The model reads the conditional text embedding before inference and",
        fontsize=11,
    )
    page.insert_text(
        (50, 120),
        "Figure 1: An example of the conditional text embedding task.",
        fontsize=8,
    )
    page.insert_text(
        (50, 160),
        "then steers the hidden states toward the answer.",
        fontsize=11,
    )
    data = doc.tobytes()
    doc.close()
    return data


def test_numbered_page_bottom_footnote_is_footnote_not_bibliography():
    blocks = pi.classify_blocks(pi.extract_layout_blocks(_footnote_pdf()))
    text_blocks = [b for b in blocks if b.get("block_type") == "text"]
    note = next(b for b in text_blocks if b["text"].startswith("1. This footnote"))
    assert note["role"] == "footnote"
    records = pi.reconstruct_paragraph_records(blocks)
    assert all("measurement error" not in record["text"] for record in records)


def test_real_bibliography_page_is_not_mistaken_for_footnotes():
    blocks = pi.classify_blocks(pi.extract_layout_blocks(_bibliography_pdf()))
    text_blocks = [b for b in blocks if b.get("block_type") == "text"]
    refs = [b for b in text_blocks if b["text"].startswith(("[1]", "[2]"))]
    assert len(refs) == 2
    assert all(block["role"] == "bibliography" for block in refs)
    records = pi.reconstruct_paragraph_records(blocks)
    assert any(
        record["role"] == "bibliography" and record["text"].startswith("[1]")
        for record in records
    )


def test_caption_stays_standalone_and_body_across_it_rejoins():
    blocks = pi.classify_blocks(pi.extract_layout_blocks(_caption_pdf()))
    captions = [b for b in blocks if b.get("role") == "caption"]
    assert len(captions) == 1
    records = pi.reconstruct_paragraph_records(blocks)
    caption_records = [r for r in records if r["role"] == "caption"]
    assert len(caption_records) == 1
    assert caption_records[0]["text"].startswith("Figure 1:")
    body_records = [r for r in records if r["role"] == "body"]
    assert len(body_records) == 1
    body = body_records[0]["text"]
    assert "conditional text embedding before inference" in body
    assert "then steers the hidden states" in body
    assert "Figure 1:" not in body
    # Caption remains a separate translation unit after the bridged body.
    assert [r["role"] for r in records] == ["body", "caption"]


def test_caption_between_closed_paragraphs_keeps_reading_order():
    doc = fitz.open()
    page = doc.new_page(width=400, height=600)
    page.insert_text((50, 80), "First body sentence ends cleanly here.", fontsize=11)
    page.insert_text((50, 120), "Figure 2. A closed caption.", fontsize=8)
    page.insert_text((50, 160), "Second body sentence follows separately.", fontsize=11)
    data = doc.tobytes()
    doc.close()
    blocks = pi.classify_blocks(pi.extract_layout_blocks(data))
    records = pi.reconstruct_paragraph_records(blocks)
    assert [r["text"] for r in records] == [
        "First body sentence ends cleanly here.",
        "Figure 2. A closed caption.",
        "Second body sentence follows separately.",
    ]


def _mixed_pdf_with_overlay() -> bytes:
    # A scanned page carrying an invisible OCR layer: native blocks exist on p2
    # even though p2 is routed to the visual extractor.
    source = fitz.open()
    sp = source.new_page(width=400, height=600)
    sp.insert_text((40, 80), "The sensorium of the drone.")
    image = sp.get_pixmap().tobytes("png")
    source.close()
    native = fitz.open()
    p1 = native.new_page(width=400, height=600)
    p1.insert_text(
        (40, 80),
        "First native paragraph has ordinary text for extraction.",
        fontsize=11,
    )
    p2 = native.new_page(width=400, height=600)
    p2.insert_image(p2.rect, stream=image)
    for row in range(6):
        p2.insert_text(
            (40, 80 + row * 16),
            "Tbe sensorlum of tbe drone, garbled332.",
            fontsize=11,
            render_mode=3,
        )
    p3 = native.new_page(width=400, height=600)
    p3.insert_text(
        (40, 80),
        "Final native paragraph keeps its original position.",
        fontsize=11,
    )
    data = native.tobytes()
    native.close()
    return data


class _Provider:
    cache_identity = None

    def understand_page(self, envelope):
        return PageUnderstanding(
            [SemanticBlock("paragraph", "The sensorium of the drone.")],
            "fixture-vlm",
        )


def test_mixed_pdf_drops_native_blocks_on_visual_pages_and_keeps_paragraphs():
    data = _mixed_pdf_with_overlay()
    paragraphs, document = understand_mixed_pdf(
        "mixed.pdf", data, [1], _Provider(),
    )
    assert paragraphs == [
        "First native paragraph has ordinary text for extraction.",
        "The sensorium of the drone.",
        "Final native paragraph keeps its original position.",
    ]
    blocks = {block["block_id"]: block for block in document["blocks"]}
    assert all(not block_id.startswith("p2-b") for block_id in blocks)
    native_on_visual = [
        block for block in blocks.values()
        if block.get("provenance", {}).get("provider") == "native_pdf"
        and any(span.get("page_id") == "p2"
                for span in block.get("source_anchor", {}).get("source_spans") or [])
    ]
    assert native_on_visual == []
    assert any(
        block_id.startswith("p2-semantic")
        and any(span.get("page_id") == "p2"
                for span in block.get("source_anchor", {}).get("source_spans") or [])
        for block_id, block in blocks.items()
    )
    translated_pages = [
        {span["page_id"] for span in blocks[bid]["source_anchor"]["source_spans"]}
        for bid in document["translation_block_ids"]
    ]
    assert translated_pages == [{"p1"}, {"p2"}, {"p3"}]


@pytest.mark.parametrize(
    "marker",
    [
        "（三）参见张三《通史》第二卷",
        "三、参见张三《通史》第二卷",
        "Ibid. See the same source.",
        "同上，参见张三《通史》。",
    ],
)
def test_new_note_marker_variants_start_a_new_footnote(marker):
    block = SemanticBlock("footnote", marker, continues_previous=True)
    assert _footnote_continues_across_page(
        "1. Previous footnote continues", True, block,
    ) is False
    # And through the real assembler, even with a positive continuation flag.
    assembler = VisualDocumentAssembler("marker.pdf")
    pages = [
        [SemanticBlock("paragraph", "Body text."),
         SemanticBlock("footnote", "1. Previous footnote continues",
                       continues_next=True)],
        [SemanticBlock("footnote", marker, continues_previous=True)],
    ]
    for index, blocks in enumerate(pages):
        envelope = PageEnvelope("marker.pdf", f"p{index + 1}", index, 400, 600, 0)
        semantic = PageUnderstanding(list(blocks), "vlm", {})
        spatial = SpatialTextIndex(envelope.page_id)
        assembler.add_page(
            envelope, (semantic, align_blocks(envelope, blocks, spatial), spatial, 0.0),
        )
    paragraphs, _document = assembler.finish()
    assert paragraphs == ["Body text.", "1. Previous footnote continues", marker]
