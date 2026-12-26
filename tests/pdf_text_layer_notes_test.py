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


# ---------------------------------------------------------------------------
# OC-462 rework: reference-page continuation and split captions
# ---------------------------------------------------------------------------


def _refs_probe_pdf(rf: float, gap: int, n: int, head_prev: bool = False) -> bytes:
    doc = fitz.open()
    cited = 0
    for pg in range(5):
        page = doc.new_page(width=400, height=600)
        y = 60.0
        for i in range(30 if not (head_prev and pg == 4) else 20):
            line = "Ordinary body text runs along this line of the page"
            page.insert_text((50, y), line, fontsize=11)
            if i % 7 == 3:
                cited += 1
                x = 50 + fitz.get_text_length(line, fontsize=11)
                page.insert_text((x, y - 4), str(cited), fontsize=6)
            y += 15
        if head_prev and pg == 4:
            page.insert_text((50, y + 20), "References", fontsize=13)
    page = doc.new_page(width=400, height=600)
    for i in range(n):
        page.insert_text(
            (50, 60 + i * gap),
            f"{i + 1}. Smith, J. A History of the Harbour. Press, {1900 + i}.",
            fontsize=rf,
        )
    data = doc.tobytes()
    doc.close()
    return data


def _all_text(blocks) -> str:
    return "\n".join(record["text"] for record in pi.reconstruct_paragraph_records(blocks))


@pytest.mark.parametrize("rf", [9.5, 9.0])
def test_reference_series_on_following_page_is_never_dropped(rf):
    blocks = pi.classify_blocks(pi.extract_layout_blocks(
        _refs_probe_pdf(rf, 21, 24, False)))
    entries = [b for b in blocks if b.get("page_number") == 6]
    assert len(entries) == 24
    assert all(block["role"] == "bibliography" for block in entries)
    joined = _all_text(blocks)
    assert all(f"Press, {1900 + i}." in joined for i in range(24))


def test_reference_heading_on_previous_page_keeps_continuation_entries():
    blocks = pi.classify_blocks(pi.extract_layout_blocks(
        _refs_probe_pdf(9.0, 21, 24, True)))
    entries = [b for b in blocks if b.get("page_number") == 6]
    assert all(block["role"] == "bibliography" for block in entries)
    joined = _all_text(blocks)
    assert all(f"Press, {1900 + i}." in joined for i in range(24))


def test_reference_headings_numbered_and_named_variants():
    for heading in ("References and Notes", "7. References", "Literature Cited"):
        doc = fitz.open()
        page = doc.new_page(width=400, height=600)
        for i in range(8):
            page.insert_text(
                (50, 60 + i * 15),
                "Ordinary body text runs along this line of the page without ending",
                fontsize=11,
            )
        page.insert_text((50, 200), heading, fontsize=13)
        page.draw_line((50, 470), (130, 470), width=0.5)
        for i in range(4):
            page.insert_text(
                (50, 490 + i * 22),
                f"{i + 1}. Smith, J. A History of the Harbour. Press, {1980 + i}.",
                fontsize=9,
            )
        data = doc.tobytes()
        doc.close()
        blocks = pi.classify_blocks(pi.extract_layout_blocks(data))
        head = next(b for b in blocks if b.get("text") == heading)
        assert head["role"] == "heading", heading
        joined = _all_text(blocks)
        assert all(f"Press, {1980 + i}." in joined for i in range(4)), heading


def test_probe_b_b2_reference_entries_remain_translatable():
    def make(pages):
        doc = fitz.open()
        for pg_i, items in enumerate(pages):
            page = doc.new_page(width=400, height=600)
            if pg_i == 1 and items is None:
                items = [(60 + i * 22,
                          f"{12 + i}. Smith, J. A History of the Harbour. Press, {1980 + 12 + i}.",
                          9) for i in range(23)]
            for it in items:
                if it[0] == "rule":
                    page.draw_line((50, it[1]), (130, it[1]), width=0.5)
                    continue
                y, text, fs = it[:3]
                x = it[3] if len(it) > 3 else 50
                page.insert_text((x, y), text, fontsize=fs)
        data = doc.tobytes()
        doc.close()
        return data

    # B-like page 1 references start before the bottom region and continue.
    page1 = [(60 + i * 15, "Ordinary body text runs along this line of the page without ending", 11)
             for i in range(4)]
    page1 += [(150, "was reported earlier", 11), (146, "12", 6, 160),
              (170, "and again in the second survey", 11), (166, "13", 6, 215),
              (300, "References", 13)]
    page1 += [(330 + i * 22, f"{1 + i}. Smith, J. A History of the Harbour. Press, {1980 + i}.", 9)
              for i in range(11)]
    page2 = [(60 + i * 22,
              f"{12 + i}. Smith, J. A History of the Harbour. Press, {1980 + 12 + i}.", 9)
             for i in range(23)]
    blocks = pi.classify_blocks(pi.extract_layout_blocks(make([page1, page2])))
    joined = _all_text(blocks)
    expected_years = [1980 + i for i in range(11)] + [1980 + 12 + i for i in range(23)]
    assert all(f"Press, {year}." in joined for year in expected_years)

    # B2-like: references page after a body page whose superscript marks match.
    body = [(60 + i * 15, "Ordinary body text runs along this line of the page without ending", 11)
            for i in range(20)]
    body += [(400, "was reported", 11), (396, "12", 6, 115),
             (420, "and later", 11), (416, "13", 6, 100)]
    refs = [(60 + i * 22,
             f"{1 + i}. Smith, J. A History of the Harbour. Press, {1980 + i}.", 9)
            for i in range(24)]
    blocks = pi.classify_blocks(pi.extract_layout_blocks(make([body, refs])))
    joined = _all_text(blocks)
    assert all(f"Press, {1980 + i}." in joined for i in range(24))


def test_numbered_body_list_at_page_bottom_stays_translatable():
    items = [
        (60 + i * 15, "Ordinary body text runs along this line of the page without ending", 11)
        for i in range(20)
    ]
    items += [(450, "1. Check the harbour gate before dawn.", 11),
              (480, "2. Close the valve and note the time.", 11)]
    doc = fitz.open()
    page = doc.new_page(width=400, height=600)
    for y, text, fs in items:
        page.insert_text((50, y), text, fontsize=fs)
    data = doc.tobytes()
    doc.close()
    blocks = pi.classify_blocks(pi.extract_layout_blocks(data))
    joined = _all_text(blocks)
    assert "Check the harbour gate before dawn." in joined
    assert "Close the valve and note the time." in joined


def _caption_probe_pdf(pages) -> bytes:
    doc = fitz.open()
    for items in pages:
        page = doc.new_page(width=400, height=600)
        for it in items:
            if it[0] == "rule":
                page.draw_line((50, it[1]), (130, it[1]), width=0.5)
                continue
            y, text, fs = it[:3]
            x = it[3] if len(it) > 3 else 50
            page.insert_text((x, y), text, fontsize=fs)
    data = doc.tobytes()
    doc.close()
    return data


def test_split_caption_second_block_joins_caption_and_body_rejoins():
    body1 = "The model reads the conditional text embedding before inference and"
    body2 = "then steers the hidden states toward the answer."
    cap1 = "Figure 1: An example of the conditional text embedding task with"
    cap2 = "a second caption line that sits in its own block."
    data = _caption_probe_pdf([[
        (80, body1, 11), (120, cap1, 8), (140, cap2, 8), (180, body2, 11),
    ]])
    blocks = pi.classify_blocks(pi.extract_layout_blocks(data))
    records = pi.reconstruct_paragraph_records(blocks)
    caption_records = [r for r in records if r["role"] == "caption"]
    body_records = [r for r in records if r["role"] == "body"]
    assert len(caption_records) == 1
    assert cap1 in caption_records[0]["text"] and cap2 in caption_records[0]["text"]
    assert len(body_records) == 1
    assert body1 in body_records[0]["text"] and body2 in body_records[0]["text"]
    assert cap2 not in body_records[0]["text"]
    assert [r["role"] for r in records] == ["body", "caption"]


def test_caption_single_block_tight_and_page_end_body_bridge_still_work():
    body1 = "The model reads the conditional text embedding before inference and"
    body2 = "then steers the hidden states toward the answer."
    data = _caption_probe_pdf([[
        (80, body1, 11),
        (120, "Figure 1: An example of the conditional text embedding task with", 8),
        (130, "a second caption line that follows directly.", 8),
        (170, body2, 11),
    ]])
    blocks = pi.classify_blocks(pi.extract_layout_blocks(data))
    records = pi.reconstruct_paragraph_records(blocks)
    body_records = [r for r in records if r["role"] == "body"]
    caption_records = [r for r in records if r["role"] == "caption"]
    assert len(body_records) == 1
    assert body1 in body_records[0]["text"] and body2 in body_records[0]["text"]
    assert len(caption_records) == 1
    assert "Figure 1:" in caption_records[0]["text"]
    assert "a second caption line that follows directly." in caption_records[0]["text"]
    assert [r["role"] for r in records] == ["body", "caption"]

    data = _caption_probe_pdf([
        [(80, body1, 11), (520, "Table 2: Sizes of the harbour cranes", 8)],
        [(80, body2, 11)],
    ])
    blocks = pi.classify_blocks(pi.extract_layout_blocks(data))
    records = pi.reconstruct_paragraph_records(blocks)
    assert len([r for r in records if r["role"] == "body"]) == 1
    assert body1 in records[0]["text"] and body2 in records[0]["text"]
    assert any(r["role"] == "caption" and "Table 2:" in r["text"] for r in records)


def test_caption_same_font_as_body_does_not_bridge_blocks():
    body1 = "The model reads the conditional text task with"
    body2 = "a second caption line in its own block."
    tail = "then steers the hidden states toward the answer."
    data = _caption_probe_pdf([
        [(80, body1, 11), (120, "Figure 1: An example of the conditional text task with", 11),
         (150, body2, 11), (190, tail, 11)],
    ])
    blocks = pi.classify_blocks(pi.extract_layout_blocks(data))
    records = pi.reconstruct_paragraph_records(blocks)
    assert [r["text"] for r in records] == [
        body1,
        "Figure 1: An example of the conditional text task with",
        body2,
        tail,
    ]


# ---------------------------------------------------------------------------
# Boundaries between numbered lists, references, footnotes and captions
# ---------------------------------------------------------------------------

_LINE = "Ordinary body text runs along this line of the page"


def _body_lines(y0, count):
    return [(y0 + i * 15, _LINE, 11) for i in range(count)]


def _superscript(y, number):
    return (y - 4, str(number), 6, 50 + fitz.get_text_length(_LINE, fontsize=11))


def _reference_lines(y0, first, count):
    return [
        (y0 + i * 21,
         f"{first + i}. Smith, J. A History of the Harbour. Press, {1900 + first + i}.", 9)
        for i in range(count)
    ]


def _classified(pages):
    return pi.classify_blocks(pi.extract_layout_blocks(_caption_probe_pdf(pages)))


def _texts(blocks):
    return [record["text"] for record in pi.reconstruct_paragraph_records(blocks)]


def test_footnote_after_a_numbered_list_page_stays_out_of_the_body():
    body_list = [
        (170 + i * 20, f"{i + 1}. Check the harbour gate before dawn.", 11)
        for i in range(3)
    ]
    blocks = _classified([
        _body_lines(60, 6) + body_list + _body_lines(250, 15),
        _body_lines(60, 25)
        + [("rule", 500), (515, "4. The gate was rebuilt after the storm.", 8)],
    ])
    note = next(b for b in blocks if b["text"].startswith("4. The gate"))
    assert note["role"] == "footnote"
    assert "The gate was rebuilt" not in "\n".join(_texts(blocks))
    assert "\n".join(_texts(blocks)).count("Check the harbour gate") == 3


def test_numbered_footnote_with_a_same_page_marker_needs_no_rule():
    pages = []
    for page in range(5):
        first = page * 2 + 1
        pages.append(
            _body_lines(60, 8) + _body_lines(210, 8) + _body_lines(360, 8)
            + [_superscript(105, first), _superscript(240, first + 1)]
            + [(530, f"{first}. The harbour master kept two separate logs.", 8.8),
               (548, f"{first + 1}. The second log was lost in the fire.", 8.8)]
        )
    blocks = _classified(pages)
    joined = "\n".join(_texts(blocks))
    assert "harbour master" not in joined and "second log" not in joined
    assert sum(b.get("role") == "footnote" for b in blocks) == 10
    assert joined.count(_LINE) == 24 * 5


def test_number_matching_only_the_previous_page_is_not_a_footnote():
    cited = [
        _body_lines(60, 28) + [_superscript(105, k * 2 + 1), _superscript(240, k * 2 + 2)]
        for k in range(5)
    ]
    last = _body_lines(60, 20) + [(500, "10. Close the valve and note the time.", 9)]
    assert "10. Close the valve" in "\n".join(_texts(_classified(cited + [last])))


def test_running_reference_header_is_page_furniture_not_a_heading():
    pages = [_body_lines(60, 20)] + [
        [(40, "References", 9)] + _reference_lines(80, 1 + 20 * k, 20) for k in range(3)
    ]
    blocks = _classified(pages)
    assert [b["role"] for b in blocks if b["text"] == "References"] == ["header"] * 3
    texts = _texts(blocks)
    assert "References" not in texts
    joined = "\n".join(texts)
    assert all(f"Press, {1900 + n}." in joined for n in range(1, 61))


def test_reference_entries_survive_an_unnumbered_block_between_them():
    cited = [
        _body_lines(60, 28)
        + [_superscript(60 + i * 15, k * 4 + j + 1) for j, i in enumerate((3, 10, 17, 24))]
        for k in range(5)
    ]
    refs = (
        _reference_lines(60, 1, 16)
        + [("rule", 392), (400, "Reprinted by the harbour trust in a later edition.", 9)]
        + _reference_lines(421, 17, 6)
    )
    joined = "\n".join(_texts(_classified(cited + [refs])))
    assert all(f"Press, {1900 + n}." in joined for n in range(1, 23))
    assert "Reprinted by the harbour trust" in joined


def test_adjacent_captions_and_table_rows_are_not_merged():
    blocks = _classified([
        _body_lines(60, 8)
        + [(220, "Figure 1 Map of the harbour", 8), (240, "Figure 2 Plan of the lighthouse", 8)]
        + _body_lines(300, 8),
    ])
    texts = _texts(blocks)
    assert "Figure 1 Map of the harbour" in texts
    assert "Figure 2 Plan of the lighthouse" in texts

    texts = _texts(_classified([
        _body_lines(60, 8)
        + [(220, "Table 1 Crane sizes in the harbour", 8), (250, "North crane 12 m", 8)]
        + _body_lines(330, 8),
    ]))
    assert "Table 1 Crane sizes in the harbour" in texts
    assert "North crane 12 m" in texts


def test_caption_does_not_absorb_small_type_on_the_next_page():
    blocks = _classified([
        _body_lines(60, 28) + [(520, "Figure 1 Map of the harbour", 8)],
        _body_lines(60, 3) + [(160, "A separate note in small type sits here.", 8)]
        + _body_lines(200, 15),
    ])
    assert "Figure 1 Map of the harbour" in _texts(blocks)


def _centred(y, text, size, centre=200):
    return (y, text, size, centre - fitz.get_text_length(text, fontsize=size) / 2)


def test_split_centred_caption_stays_one_unit():
    first = "Figure 3 The harbour seen from the northern breakwater in the early"
    second = "morning before the storm"
    texts = _texts(_classified([
        _body_lines(60, 8)
        + [_centred(230, first, 9), _centred(251, second, 9)]
        + _body_lines(300, 8),
    ]))
    assert f"{first} {second}" in texts


def test_caption_in_one_column_does_not_take_a_line_from_the_other():
    caption = "Figure 4 Map of the harbour"
    other = "A side remark in small type"
    texts = _texts(_classified([
        _body_lines(60, 8)
        + [(230, caption, 8), (244, other, 8, 260)]
        + _body_lines(300, 8),
    ]))
    assert caption in texts and other in texts
