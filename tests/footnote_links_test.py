"""Tests for folith.footnote_links (pure footnote reference linking and IR wiring)."""
from __future__ import annotations

import copy
import random
from dataclasses import asdict

import fitz
import pytest

from folith import document_ir, document_understanding, pdf_ingestion
from folith.document_ir import PageEnvelope, PageUnderstanding, SemanticBlock
from folith.footnote_links import (
    FootnoteLinkResult,
    build_footnote_links,
    collect_native_footnotes,
    footnotes_with_all_referrers_excluded,
)


# ---------------------------------------------------------------------------
# Helpers: offline synthetic PDFs and VLM assemblers (zero LLM calls)
# ---------------------------------------------------------------------------

def _make_pdf(pages: list[callable]) -> bytes:
    doc = fitz.open()
    for draw in pages:
        page = doc.new_page(width=595, height=842)
        draw(page)
    data = doc.tobytes()
    doc.close()
    return data


def _draw_body_with_sup(page, x: float, y: float, prefix: str, sup: str, suffix: str = "",
                        body_size: float = 12.0, sup_size: float = 7.5,
                        fontname: str = "helv") -> None:
    page.insert_text((x, y), prefix, fontsize=body_size, fontname=fontname)
    dx = fitz.get_text_length(prefix, fontsize=body_size, fontname=fontname)
    page.insert_text((x + dx, y - 4.0), sup, fontsize=sup_size, fontname=fontname)
    dx2 = fitz.get_text_length(sup, fontsize=sup_size, fontname=fontname)
    if suffix:
        page.insert_text((x + dx + dx2, y), suffix, fontsize=body_size, fontname=fontname)


def _draw_rule(page, y: float, x0: float = 72.0, x1: float = 220.0) -> None:
    page.draw_line((x0, y), (x1, y), color=(0, 0, 0), width=0.5)


def _native_ir_from_pdf(data: bytes, filename: str = "sample.pdf") -> dict:
    layouts = pdf_ingestion.classify_blocks(pdf_ingestion.extract_layout_blocks(data))
    records = pdf_ingestion.reconstruct_paragraph_records(layouts)
    paragraphs = [r["text"] for r in records]
    return document_understanding.native_pdf_document(
        filename, data, paragraphs, paragraph_records=records, layouts=layouts,
    )


def _vlm_ir(page_blocks: list[list[SemanticBlock]], filename: str = "scan.pdf") -> dict:
    data = _make_pdf([lambda _p: None for _ in page_blocks])

    class _StubProvider:
        def understand_page(self, page: PageEnvelope) -> PageUnderstanding:
            return PageUnderstanding(blocks=page_blocks[page.page_index], provider="stub-vlm")

    _, doc = document_understanding.understand_visual_pdf(
        filename, data, _StubProvider(), workers=1,
    )
    return doc


# ---------------------------------------------------------------------------
# 1. Text-layer exact matching & page-reset isolation
# ---------------------------------------------------------------------------

def test_native_single_page_multiple_footnotes_exact_match():
    def page1(p):
        _draw_body_with_sup(p, 72, 120, "First historical claim about the treaty", "1", ".")
        _draw_body_with_sup(p, 72, 160, "Second argument concerning archival evidence", "2", ".")
        _draw_body_with_sup(p, 72, 200, "Third observation from the manuscript margin", "3", ".")
        _draw_rule(p, 690)
        p.insert_text((72, 710), "1. Primary archive folio 12v.", fontsize=8.5)
        p.insert_text((72, 730), "2. Secondary commentary by Smith.", fontsize=8.5)
        p.insert_text((72, 750), "3. Marginal gloss added in 1894.", fontsize=8.5)

    doc = _native_ir_from_pdf(_make_pdf([page1]))
    refs = doc["references"]
    matched = [r for r in refs if r["status"] == "matched"]
    assert len(matched) == 3
    assert [r["marker"]["normalized"] for r in matched] == ["1", "2", "3"]
    for ref in matched:
        assert ref["kind"] == "footnote"
        assert ref["page_id"] == "p1"
        assert ref["extraction_source"] == "native_pdf"
        assert ref["target_placement"] is None
        assert ref["target_footnote_id"]
        assert ref["target_block_ids"]
        assert ref["source_span"] is not None
        assert ref["source_span"]["page_id"] == "p1"
        assert ref["source_span"]["bbox"] is not None
        assert ref["source_span"]["char_start"] is not None


def test_native_page_reset_numbers_never_cross_link_across_pages():
    def make_page(label: str):
        def draw(p):
            _draw_body_with_sup(p, 72, 120, f"Main body paragraph on {label}", "1", ".")
            _draw_body_with_sup(p, 72, 160, f"Another paragraph on {label}", "2", ".")
            _draw_rule(p, 700)
            p.insert_text((72, 720), f"1. Footnote one for {label}.", fontsize=8.5)
            p.insert_text((72, 740), f"2. Footnote two for {label}.", fontsize=8.5)
        return draw

    def filler(p):
        p.insert_text((72, 120), "Plain body page without any footnotes at all.", fontsize=12.0)

    doc = _native_ir_from_pdf(_make_pdf([
        make_page("chapter-one"), filler, filler, filler, make_page("chapter-two"),
    ]))
    matched_ones = [
        r for r in doc["references"]
        if r["status"] == "matched" and r["marker"]["normalized"] == "1"
    ]
    assert [r["page_id"] for r in matched_ones] == ["p1", "p5"]
    assert matched_ones[0]["target_footnote_id"] != matched_ones[1]["target_footnote_id"]
    assert matched_ones[0]["target_block_ids"] != matched_ones[1]["target_block_ids"]
    blocks_by_id = {b["block_id"]: b for b in doc["blocks"]}
    assert "chapter-one" in blocks_by_id[matched_ones[0]["target_block_ids"][0]]["text"]
    assert "chapter-two" in blocks_by_id[matched_ones[1]["target_block_ids"][0]]["text"]


# ---------------------------------------------------------------------------
# 2. Multi-reference, multi-paragraph footnote & cross-page continuation
# ---------------------------------------------------------------------------

def test_one_footnote_cited_twice_produces_two_refs_to_one_target():
    def page1(p):
        _draw_body_with_sup(p, 72, 120, "Opening statement citing the primary note", "1", ".")
        _draw_body_with_sup(p, 72, 160, "Later sentence citing the same note again", "1", ".")
        _draw_body_with_sup(p, 72, 200, "Another citation to establish population", "2", ".")
        _draw_rule(p, 690)
        p.insert_text((72, 710), "1. Shared archival reference.", fontsize=8.5)
        p.insert_text((72, 730), "2. Second distinct reference.", fontsize=8.5)

    data = _make_pdf([page1])
    layouts = pdf_ingestion.classify_blocks(pdf_ingestion.extract_layout_blocks(data))
    footnotes = collect_native_footnotes(layouts)
    doc = _native_ir_from_pdf(data)
    result = build_footnote_links(doc, native_footnotes=footnotes, native_layouts=layouts)
    assert isinstance(result, FootnoteLinkResult)
    refs_one = [r for r in result.references if r["status"] == "matched" and r["marker"]["normalized"] == "1"]
    assert len(refs_one) == 2
    assert refs_one[0]["ref_id"] != refs_one[1]["ref_id"]
    assert refs_one[0]["target_footnote_id"] == refs_one[1]["target_footnote_id"]
    assert result.summary["footnote_count"] == 2
    assert result.summary["reference_count"] == 3


def test_collect_native_footnotes_keeps_multi_paragraph_and_cross_page_continuation():
    layouts = [
        # Page 1: footnote 1 has two paragraphs, ends with comma -> continues on page 2
        {
            "block_id": "p1-b1", "page_number": 1, "reading_order": 1, "role": "footnote",
            "text": "1. First paragraph of long note.",
            "font_size": 8.5, "x0": 72, "y0": 700, "x1": 500, "y1": 715,
            "page_width": 595, "page_height": 842,
        },
        {
            "block_id": "p1-b2", "page_number": 1, "reading_order": 2, "role": "footnote",
            "text": "Second paragraph of the same note,",
            "font_size": 8.5, "x0": 72, "y0": 720, "x1": 500, "y1": 735,
            "page_width": 595, "page_height": 842,
        },
        # Page 2: continuation block (lowercase, after comma) + reset-numbered new note 1.
        {
            "block_id": "p2-b1", "page_number": 2, "reading_order": 1, "role": "footnote",
            "text": "continuing seamlessly onto the following page.",
            "font_size": 8.5, "x0": 72, "y0": 700, "x1": 500, "y1": 715,
            "page_width": 595, "page_height": 842,
        },
        {
            "block_id": "p2-b2", "page_number": 2, "reading_order": 2, "role": "footnote",
            "text": "1. Fresh reset footnote on page two.",
            "font_size": 8.5, "x0": 72, "y0": 725, "x1": 500, "y1": 740,
            "page_width": 595, "page_height": 842,
        },
    ]
    footnotes = collect_native_footnotes(layouts)
    assert len(footnotes) == 2
    first, second = footnotes
    assert first["marker_label"] == "1"
    assert first["is_continued"] is True
    assert first["page_ids"] == ["p1", "p2"]
    assert first["block_ids"] == ["p1-b1", "p1-b2", "p2-b1"]
    assert len(first["paragraph_texts"]) == 3
    assert second["marker_label"] == "1"
    assert second["is_continued"] is False
    assert second["page_ids"] == ["p2"]
    assert second["block_ids"] == ["p2-b2"]


# ---------------------------------------------------------------------------
# 3. Short document (1 marker), symbols (*†‡§), & per-page isolation guard
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("symbol", ["*", "†", "‡", "§"])
def test_short_doc_symbol_footnote_single_marker_rescued_on_matching_page(symbol):
    def page1(p):
        _draw_body_with_sup(
            p, 72, 120, "Opening sentence with a symbol note", symbol, ".", fontname="japan"
        )
        _draw_rule(p, 710)
        p.insert_text(
            (72, 730), f"{symbol} Author correspondence address.", fontsize=8.5, fontname="japan"
        )

    doc = _native_ir_from_pdf(_make_pdf([page1]))
    matched = [r for r in doc["references"] if r["status"] == "matched"]
    assert len(matched) == 1
    assert matched[0]["marker"]["normalized"] == symbol
    assert matched[0]["reason"] == "symbol_same_page"
    assert matched[0]["page_id"] == "p1"


def test_short_doc_single_numeric_footnote_rescued_without_touching_other_pages():
    """Director refinement #3: relaxing to 1 marker applies ONLY to the page with the footnote."""
    def page1(p):
        _draw_body_with_sup(p, 72, 120, "Single cited sentence on page one", "1", ".")
        _draw_rule(p, 710)
        p.insert_text((72, 730), "1. Sole footnote on page one.", fontsize=8.5)

    def page2(p):
        _draw_body_with_sup(p, 72, 120, "The quadratic formula contains x", "2", " in plain math.")

    data = _make_pdf([page1, page2])
    layouts = pdf_ingestion.classify_blocks(pdf_ingestion.extract_layout_blocks(data))
    p2_raw = [b for b in layouts if b["page_number"] == 2 and b["block_type"] == "text"]
    assert p2_raw
    # Page 2 has no footnote, so its superscript must NOT be stripped into marks.
    assert all(b["marks"] == [] for b in p2_raw)
    assert any("2" in b["text"] for b in p2_raw)

    doc = _native_ir_from_pdf(data)
    p1_refs = [r for r in doc["references"] if r["page_id"] == "p1"]
    p2_refs = [r for r in doc["references"] if r["page_id"] == "p2"]
    assert len(p1_refs) == 1 and p1_refs[0]["status"] == "matched"
    assert p2_refs == []


def test_single_math_superscript_without_footnote_is_not_linked():
    def page1(p):
        _draw_body_with_sup(p, 72, 120, "Area scales with radius squared r", "2", " everywhere.")

    doc = _native_ir_from_pdf(_make_pdf([page1]))
    assert doc["references"] == []


# ---------------------------------------------------------------------------
# 4. Negative cases, needs_review, ambiguous, & dynamic all_referrers_excluded
# ---------------------------------------------------------------------------

def test_orphan_marker_unreferenced_footnote_and_ambiguous_same_page_targets():
    # Build synthetic native IR with:
    # - p1: orphan superscript mark "5" (no footnote 5) + unreferenced footnote "3."
    # - p2: mark "1" + two footnotes both labeled "1." -> ambiguous_target
    doc = document_ir.new_document("edge.pdf", "edge.pdf")
    doc["pages"] = [
        {"page_id": "p1", "page_index": 0, "width": 595.0, "height": 842.0, "rotation": 0},
        {"page_id": "p2", "page_index": 1, "width": 595.0, "height": 842.0, "rotation": 0},
    ]
    doc["blocks"] = [
        {
            "block_id": "p1-b0", "type": "paragraph", "text": "Body citing missing endnote.",
            "reading_order": 0,
            "source_anchor": {"source_spans": [{"page_id": "p1", "block_id": "p1-b0", "bbox": [0.1, 0.1, 0.8, 0.14]}]},
            "marks": [{"text": "5", "text_offset": 27, "char_start": 27, "bbox": [400, 100, 405, 108], "page_number": 1, "block_id": "p1-b0"}],
            "provenance": {"provider": "native_pdf"},
        },
        {
            "block_id": "p1-b1", "type": "footnote", "text": "3. Footnote with no visible citation.",
            "reading_order": 1,
            "source_anchor": {"source_spans": [{"page_id": "p1", "block_id": "p1-b1", "bbox": [0.1, 0.85, 0.8, 0.88]}]},
            "marks": [],
            "provenance": {"provider": "native_pdf"},
        },
        {
            "block_id": "p2-b0", "type": "paragraph", "text": "Column text citing note one.",
            "reading_order": 0,
            "source_anchor": {"source_spans": [{"page_id": "p2", "block_id": "p2-b0", "bbox": [0.1, 0.1, 0.45, 0.14]}]},
            "marks": [{"text": "1", "text_offset": 27, "char_start": 27, "bbox": [250, 100, 255, 108], "page_number": 2, "block_id": "p2-b0"}],
            "provenance": {"provider": "native_pdf"},
        },
        {
            "block_id": "p2-b1", "type": "footnote", "text": "1. Left-column note one.",
            "reading_order": 1,
            "source_anchor": {"source_spans": [{"page_id": "p2", "block_id": "p2-b1", "bbox": [0.1, 0.85, 0.45, 0.88]}]},
            "marks": [],
            "provenance": {"provider": "native_pdf"},
        },
        {
            "block_id": "p2-b2", "type": "footnote", "text": "1. Right-column duplicate note one.",
            "reading_order": 2,
            "source_anchor": {"source_spans": [{"page_id": "p2", "block_id": "p2-b2", "bbox": [0.55, 0.85, 0.9, 0.88]}]},
            "marks": [],
            "provenance": {"provider": "native_pdf"},
        },
    ]
    result = build_footnote_links(doc)
    by_reason = {(r["page_id"], r["reason"]): r for r in result.references}
    assert by_reason[("p1", "orphan_marker")]["status"] == "needs_review"
    assert by_reason[("p1", "unreferenced_footnote")]["status"] == "needs_review"
    amb = by_reason[("p2", "ambiguous_target")]
    assert amb["status"] == "ambiguous"
    assert amb["target_footnote_id"] is None
    assert len(amb["candidate_footnote_ids"]) == 2


def test_all_referrers_excluded_is_computed_dynamically_and_never_persisted():
    """Director refinement #2: exclusion status is queried live, not stored in IR."""
    doc = _vlm_ir([[
        SemanticBlock("paragraph", "First paragraph cites note one.¹"),
        SemanticBlock("paragraph", "Second paragraph also cites note one.¹"),
        SemanticBlock("footnote", "1. Shared footnote content."),
    ]])
    # Never persisted in document["references"]
    assert all(r["reason"] != "all_referrers_excluded" for r in doc["references"])
    matched = [r for r in doc["references"] if r["status"] == "matched"]
    assert len(matched) == 2

    # Excluding only segment 0 leaves segment 1 active -> NOT flagged
    assert footnotes_with_all_referrers_excluded(doc, excluded_segment_indices=[0]) == []

    # Excluding both referring segments -> flagged, and footnote block stays intact
    flagged = footnotes_with_all_referrers_excluded(doc, excluded_segment_indices=[0, 1])
    assert len(flagged) == 1
    assert flagged[0]["reason"] == "all_referrers_excluded"
    assert flagged[0]["footnote_id"] == matched[0]["target_footnote_id"]
    assert any(b["type"] == "footnote" for b in doc["blocks"])

    # Un-excluding segment 1 immediately clears the flag without mutating doc
    assert footnotes_with_all_referrers_excluded(doc, excluded_segment_indices=[0]) == []
    assert all(r["reason"] != "all_referrers_excluded" for r in doc["references"])


# ---------------------------------------------------------------------------
# 5. Scanned/VLM conservative matching & Director refinement #1
# ---------------------------------------------------------------------------

def test_vlm_explicit_superscript_and_bracket_markers_match():
    doc = _vlm_ir([[
        SemanticBlock("paragraph", "First claim with superscript.¹ Second claim with bracket[2]. Third with symbol*."),
        SemanticBlock("footnote", "1. First scanned note."),
        SemanticBlock("footnote", "2. Second scanned note."),
        SemanticBlock("footnote", "* Symbol scanned note."),
    ]])
    matched = [r for r in doc["references"] if r["status"] == "matched"]
    assert sorted(r["marker"]["normalized"] for r in matched) == ["*", "1", "2"]
    assert all(r["extraction_source"] == "vlm" for r in matched)


def test_vlm_bare_word_digits_and_abbreviations_never_auto_match():
    """Director refinement #1: word1., COVID19., H2. -> needs_review; decimals/versions/abbrevs excluded."""
    doc = _vlm_ir([[
        SemanticBlock("paragraph", "Outbreak traced to COVID19. Gas sample H2. Also see note1."),
        SemanticBlock("footnote", "1. Note one."),
        SemanticBlock("footnote", "2. Note two."),
        SemanticBlock("footnote", "19. Note nineteen."),
    ]])
    assert [r for r in doc["references"] if r["status"] == "matched"] == []
    bare_refs = [r for r in doc["references"] if r["source_block_id"] is not None]
    assert bare_refs
    assert all(r["status"] in {"needs_review", "ambiguous"} for r in bare_refs)

    # Decimals, versions, and Fig./No./p./Vol. abbreviations must NOT match as footnote citations
    doc_excl = _vlm_ir([[
        SemanticBlock(
            "paragraph",
            "See Fig. 1 and Fig.1, No. 1 and No.1, p. 1 and p.1, Vol. 1 and Vol.1, "
            "ratio 3.1, and release v2.1 or 1.2.3 in the report.",
        ),
        SemanticBlock("footnote", "1. Real footnote whose marker is absent from body."),
        SemanticBlock("footnote", "2. Second footnote."),
        SemanticBlock("footnote", "3. Third footnote."),
    ]])
    assert [r for r in doc_excl["references"] if r["status"] == "matched"] == []


def test_vlm_ambiguous_bare_number_noise_never_guesses():
    doc = _vlm_ir([[
        SemanticBlock("paragraph", "Recorded in 1 day and discussed in note1 without superscript."),
        SemanticBlock("footnote", "1. Ambiguous target note."),
    ]])
    assert [r for r in doc["references"] if r["status"] == "matched"] == []
    assert any(r["status"] in {"ambiguous", "needs_review"} for r in doc["references"])


def test_vlm_system_prompt_unchanged():
    assert "references" not in document_understanding.SYSTEM_PROMPT.lower()


# ---------------------------------------------------------------------------
# 6. Mixed PDF deduplication & boundary isolation
# ---------------------------------------------------------------------------

def test_mixed_pdf_keeps_native_and_vlm_footnote_links_isolated():
    def p1_native(p):
        _draw_body_with_sup(p, 72, 120, "Native page one cites first footnote", "1", ".")
        _draw_rule(p, 710)
        p.insert_text((72, 730), "1. Native page one note.", fontsize=8.5)

    def p2_scanned(p):
        # Hidden/native text on scanned page that must be dropped for visual page
        _draw_body_with_sup(p, 72, 120, "Stale OCR overlay", "1", ".")
        _draw_rule(p, 710)
        p.insert_text((72, 730), "1. Stale OCR note.", fontsize=8.5)

    def p3_native(p):
        p.insert_text((72, 120), "Plain native closing page without notes.", fontsize=12.0)

    data = _make_pdf([p1_native, p2_scanned, p3_native])

    class _StubProvider:
        def understand_page(self, page: PageEnvelope) -> PageUnderstanding:
            return PageUnderstanding(
                blocks=[
                    SemanticBlock("paragraph", "Scanned page two text citing note one.¹"),
                    SemanticBlock("footnote", "1. Scanned page two note."),
                ],
                provider="stub-vlm",
            )

    _, doc = document_understanding.understand_mixed_pdf(
        "mixed.pdf", data, [1], _StubProvider(), workers=1,
    )
    p2_blocks = [
        b for b in doc["blocks"]
        if any(s["page_id"] == "p2" for s in (b.get("source_anchor") or {}).get("source_spans") or [])
    ]
    assert all((b.get("provenance") or {}).get("provider") != "native_pdf" for b in p2_blocks)
    matched = [r for r in doc["references"] if r["status"] == "matched"]
    assert [(r["page_id"], r["extraction_source"]) for r in matched] == [
        ("p1", "native_pdf"),
        ("p2", "vlm"),
    ]
    assert matched[0]["target_footnote_id"] != matched[1]["target_footnote_id"]


# ---------------------------------------------------------------------------
# 7. Legacy job compatibility & 200-document random non-footnote IR parity
# ---------------------------------------------------------------------------

def test_legacy_document_without_references_key_is_safe():
    legacy = {
        "version": 1,
        "metadata": {"document_id": "old", "filename": "old.pdf"},
        "pages": [{"page_id": "p1", "page_index": 0, "width": 595.0, "height": 842.0, "rotation": 0}],
        "blocks": [{"block_id": "paragraph-0", "type": "paragraph", "text": "Legacy text."}],
        "translation_block_ids": ["paragraph-0"],
    }
    before = copy.deepcopy(legacy)
    assert footnotes_with_all_referrers_excluded(legacy, excluded_segment_indices=[0]) == []
    assert footnotes_with_all_referrers_excluded(None, excluded_segment_indices=[0]) == []
    assert legacy == before


def _legacy_native_pdf_document_without_links(filename: str, data: bytes, paragraphs, *,
                                              paragraph_records, layouts) -> dict:
    """Reference snapshot of native_pdf_document prior to footnote_links wiring."""
    document = document_ir.new_document(filename, filename)
    with fitz.open(stream=data, filetype="pdf") as pdf:
        for i, page in enumerate(pdf):
            rotation = page.rotation
            page.set_rotation(0)
            document["pages"].append(PageEnvelope(
                filename, f"p{i + 1}", i, page.rect.width, page.rect.height, rotation,
            ).to_page())
    pages = {p["page_id"]: p for p in document["pages"]}
    for raw in layouts:
        p = pages[f'p{raw["page_number"]}']
        box = document_ir.normalized_bbox([raw[k] for k in ("x0", "y0", "x1", "y1")], p["width"], p["height"])
        kind = {"body": "paragraph", "image": "figure", "quote": "paragraph", "bibliography": "paragraph"}.get(
            raw["role"], raw["role"],
        )
        span = asdict(document_ir.SourceSpan(
            p["page_id"], block_id=raw["block_id"], bbox=box,
            grounding_method="native_pdf" if box else "page_only",
            grounding_quality="exact" if box else "page_only",
        ))
        document["blocks"].append({
            "block_id": raw["block_id"],
            "type": kind if kind in document_ir.BLOCK_TYPES else "unknown",
            "text": raw["text"],
            "reading_order": raw["reading_order"],
            "source_anchor": {"source_spans": [span]},
            "marks": [dict(item) for item in (raw.get("marks") or [])],
            "styles": {
                "font_size": raw["font_size"],
                "font_flags": raw["font_flags"],
                "font_style": raw["font_style"],
            },
            "provenance": {"provider": "native_pdf"},
        })
    provider = document_understanding.NativeDocumentProvider(layouts)
    semantic_nodes = {}
    for page in document["pages"]:
        env = PageEnvelope(filename, page["page_id"], page["page_index"],
                           page["width"], page["height"], page["rotation"])
        for block in provider.understand_page(env).blocks:
            semantic_nodes[block.region_ids[0]] = block
    for block in document["blocks"]:
        semantic = semantic_nodes[block["block_id"]]
        block.update(type=semantic.type, language=semantic.language,
                     direction=semantic.direction, parent_id=semantic.parent_id)
        if semantic.type == "figure":
            aid = f'{block["block_id"]}-asset'
            block["asset_ref"] = aid
            document["assets"].append({
                "asset_id": aid, "source_artifact": "source.bin",
                "source_anchor": block["source_anchor"],
            })
    raw_blocks = {b["block_id"]: b for b in document["blocks"]}
    cursor = 0
    for index, text in enumerate(paragraphs):
        record = next((r for r in paragraph_records[cursor:] if r["text"] == text), None)
        spans = []
        if record:
            cursor = paragraph_records.index(record, cursor) + 1
            for bid in dict.fromkeys(record["block_ids"]):
                spans.extend(raw_blocks[bid]["source_anchor"]["source_spans"])
        bid = f"paragraph-{index}"
        document["blocks"].append({
            "block_id": bid, "type": "paragraph", "text": text, "reading_order": index,
            "relations": [{"type": "derived_from", "block_id": b} for b in (record or {}).get("block_ids", [])],
            "source_anchor": {"source_spans": spans},
            "provenance": {"provider": "native_pdf"},
        })
        document["translation_block_ids"].append(bid)
    document["provenance"] = {"provider": "native_pdf"}
    return document


def test_200_random_non_footnote_pdfs_produce_verbatim_identical_ir():
    rng = random.Random(20261227)
    vocab = [
        "history", "archive", "method", "result", "chapter", "evidence", "source",
        "context", "analysis", "system", "model", "version", "Fig. 1", "No. 2",
        "p. 14", "Vol. 3", "3.14", "v2.1", "1998", "COVID19.", "H2.",
    ]
    for seed_idx in range(200):
        page_count = rng.randint(1, 3)

        def make_drawer(p_idx: int, s_idx: int):
            n_paras = rng.randint(2, 4)
            lines = []
            if p_idx == 0 and rng.random() < 0.5:
                lines.append((f"Chapter {s_idx + 1}: Overview", 15.0))
            for _ in range(n_paras):
                words = [rng.choice(vocab) for _ in range(rng.randint(6, 12))]
                lines.append((" ".join(words) + ".", 12.0))

            def draw(page, _lines=lines):
                y = 90.0
                for text, size in _lines:
                    page.insert_text((72, y), text, fontsize=size)
                    y += 36.0
            return draw

        data = _make_pdf([make_drawer(i, seed_idx) for i in range(page_count)])
        layouts = pdf_ingestion.classify_blocks(pdf_ingestion.extract_layout_blocks(data))
        records = pdf_ingestion.reconstruct_paragraph_records(layouts)
        paragraphs = [r["text"] for r in records]

        actual = document_understanding.native_pdf_document(
            f"rand-{seed_idx}.pdf", data, paragraphs,
            paragraph_records=records, layouts=layouts,
        )
        expected = _legacy_native_pdf_document_without_links(
            f"rand-{seed_idx}.pdf", data, paragraphs,
            paragraph_records=records, layouts=layouts,
        )
        assert actual["references"] == []
        assert actual == expected, f"IR drifted on random non-footnote PDF #{seed_idx}"
