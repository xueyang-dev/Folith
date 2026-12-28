"""Regression and control tests for PDF layout, cross-page join and source admission."""
from __future__ import annotations

import fitz

import core
from folith import document_ir, pdf_ingestion, segmentation, source_quality


def _synth_book_pdf() -> bytes:
    """Build a synthetic 16-page book covering headers, cover, index, notes and chapters."""
    doc = fitz.open()
    w, h = 433.0, 650.0
    body_size = 11.0
    hdr_size = 10.0  # 90.9% of 11.0pt: above the global 90% size rule

    # Page 1: rotated wrap-around cover (dir=(0, -1), left margin ends at y1=780/883=0.883)
    cover = doc.new_page(width=650.0, height=883.0)
    cover.set_rotation(90)
    cover_lines = [
        (140.0, 780.0, 8.75, "A concise overview printed on the rotated back cover panel"),
        (155.0, 780.0, 8.75, "whose lines extend into the unrotated bottom margin zone."),
        (170.0, 780.0, 8.75, "Additional author biography text stays intact for review."),
        (560.0, 780.0, 7.0, "Cover design: Studio Sample"),
    ]
    for x, y, sz, txt in cover_lines:
        cover.insert_text((x, y), txt, fontsize=sz, rotate=90, fontname="helv")

    # Pages 2..13: body pages with alternating book/chapter running headers at y=41 (ry=[0.051,0.066])
    # Ch 1 spans pages 4..9 (chapter header repeats 3 times < ceil(16*0.2)=4)
    # Ch 2 spans pages 10..13 (chapter header repeats 2 times < 4)
    for pno in range(2, 14):
        page = doc.new_page(width=w, height=h)
        is_odd = (pno % 2 == 1)
        x_body = 61.0 if is_odd else 49.1
        # Running headers emitted AFTER body text in stream (worst-case order!)
        body_y = 66.0
        if pno == 2:
            # Front-matter page with Roman header matching the book title
            page.insert_text((x_body, body_y), "Foreword text opens the volume cleanly.", fontsize=body_size)
            page.insert_text((x_body, body_y + 14), "It explains the structure of the book.", fontsize=body_size)
            page.insert_text((61.0, 41.0), "viii Synthetic monograph title", fontsize=hdr_size)
            continue
        if pno == 3:
            # Chapter 1 opener: standalone bold chapter number + larger bold title
            page.insert_text((108.0, 98.0), "1", fontsize=body_size, fontname="hebo")
            page.insert_text((108.0, 130.0), "First chapter heading", fontsize=15.0, fontname="hebo")
            page.insert_text((x_body, 220.0), "Opening sentence of the first chapter.", fontsize=body_size)
            continue
        if pno == 4:
            # Wholly-bold smaller subheading right above larger unbolded body paragraph
            page.insert_text((x_body, body_y), "Section subheading longer than forty characters", fontsize=9.96, fontname="hebo")
            page.insert_text((x_body, body_y + 22.0), "Unbolded body text begins the new section cleanly here.", fontsize=body_size)
            page.insert_text((x_body, body_y + 34.0), "Another line continues the section without interruption.", fontsize=body_size)
            # Footnote marker in body text
            note_y = 140.0
            page.insert_text((x_body, note_y), "A sentence referencing a note", fontsize=body_size)
            tw = fitz.get_text_length("A sentence referencing a note", fontname="helv", fontsize=body_size)
            page.insert_text((x_body + tw + 1.0, note_y - 3.5), "1", fontsize=6.5)
            page.insert_text((x_body + tw + 6.0, note_y), "continues right here.", fontsize=body_size)
            # Long open paragraph at the bottom of page 4 (right above the footnote)
            # continuing across the running header onto page 5.
            chunks = (
                "The discussion begins with a long introductory",
                "paragraph designed to exceed one hundred and eighty",
                "characters comfortably so that cross-page joining",
                "relies on layout structure alone, noting the",
            )
            y = 480.0
            for chunk in chunks:
                page.insert_text((x_body, y), chunk, fontsize=body_size)
                y += 12.0
            page.draw_line((x_body, 550.0), (x_body + 100.0, 550.0), width=0.5)
            page.insert_text((x_body, 566.0), "1 This bottom footnote stays separated from prose.", fontsize=8.0)
            # Chapter header emitted last in stream
            page.insert_text((180.0, 41.0), "First chapter heading 4", fontsize=hdr_size)
            continue
        if pno == 5:
            # Shifted recto margin + slight first-line indent continuation
            page.insert_text((72.0, body_y), "whole frame of reference.", fontsize=body_size)
            page.insert_text((x_body, body_y + 14.0), "A second paragraph starts normally after the join.", fontsize=body_size)
            page.insert_text((x_body, body_y + 28.0), "It also mentions a value with a legacy glyph \x13 here.", fontsize=body_size)
            page.insert_text((61.0, 41.0), "5 Synthetic monograph title", fontsize=hdr_size)
            continue
        if pno in (6, 8):
            page.insert_text((x_body, body_y), f"Body prose on even page {pno} stays intact.", fontsize=body_size)
            note_num = "2" if pno == 6 else "3"
            note_y = body_y + 14.0
            page.insert_text((x_body, note_y), "A follow-up sentence references note", fontsize=body_size)
            tw = fitz.get_text_length("A follow-up sentence references note", fontname="helv", fontsize=body_size)
            page.insert_text((x_body + tw + 1.0, note_y - 3.5), note_num, fontsize=6.5)
            page.insert_text((x_body + tw + 6.0, note_y), "right here.", fontsize=body_size)
            # Page 6 ends mid-sentence before header
            if pno == 6:
                page.insert_text((x_body, body_y + 40.0), "This clause opens a fight for", fontsize=body_size)
                page.insert_text((x_body, body_y + 54.0), "a real shared goal across the", fontsize=body_size)
            page.insert_text((180.0, 41.0), f"First chapter heading {pno}", fontsize=hdr_size)
            continue
        if pno in (7, 9):
            if pno == 7:
                page.insert_text((x_body, body_y), "boundary without interference.", fontsize=body_size)
            else:
                page.insert_text((x_body, body_y), f"Body prose on odd page {pno} stays intact.", fontsize=body_size)
            page.insert_text((x_body, body_y + 14.0), "Second line establishes normal body layout.", fontsize=body_size)
            page.insert_text((61.0, 41.0), f"{pno} Synthetic monograph title", fontsize=hdr_size)
            continue
        if pno in (10, 12):
            page.insert_text((x_body, body_y), f"Second chapter prose on page {pno}.", fontsize=body_size)
            page.insert_text((x_body, body_y + 14.0), "More body prose fills the column cleanly.", fontsize=body_size)
            page.insert_text((180.0, 41.0), f"Second chapter heading {pno}", fontsize=hdr_size)
            continue
        if pno in (11, 13):
            page.insert_text((x_body, body_y), f"Second chapter prose on odd page {pno}.", fontsize=body_size)
            page.insert_text((x_body, body_y + 14.0), "More body prose fills the column cleanly.", fontsize=body_size)
            page.insert_text((61.0, 41.0), f"{pno} Synthetic monograph title", fontsize=hdr_size)
            continue

    # Page 14: two-column small-font index (9.4pt = 85.5% of 11.0pt) + genuine running header
    idx1 = doc.new_page(width=w, height=h)
    idx1.insert_text((49.1, 66.0), "Alpha entry, 1, 2", fontsize=9.4)
    idx1.insert_text((49.1, 76.0), "Beta entry, 3, 4", fontsize=9.4)
    idx1.insert_text((49.1, 86.0), "Gamma entry, 5, 6", fontsize=9.4)
    idx1.insert_text((49.1, 555.0), "Delta entry, 7, 8", fontsize=9.4)
    idx1.insert_text((49.1, 565.0), "Epsilon entry, 9, 10", fontsize=9.4)
    idx1.insert_text((49.1, 575.0), "Zeta entry, 11, 12", fontsize=9.4)
    idx1.insert_text((228.0, 66.0), "Mu entry, 1, 2", fontsize=9.4)
    idx1.insert_text((228.0, 76.0), "Nu entry, 3, 4", fontsize=9.4)
    idx1.insert_text((228.0, 86.0), "Xi entry, 5, 6", fontsize=9.4)
    idx1.insert_text((228.0, 555.0), "Topic wrapped across lines,", fontsize=9.4)
    idx1.insert_text((246.0, 565.0), "13, 14, 15", fontsize=9.4)
    idx1.insert_text((228.0, 575.0), "Omega entry, 16", fontsize=9.4)
    # Book-title running header above the index
    idx1.insert_text((61.0, 41.0), "14 Synthetic monograph title", fontsize=hdr_size)

    # Page 15: singleton header with sequential page number ("Index 15") + index body
    idx2 = doc.new_page(width=w, height=h)
    idx2.insert_text((49.1, 66.0), "Lambda entry, 1, 2", fontsize=9.4)
    idx2.insert_text((49.1, 76.0), "Sigma entry, 3, 4", fontsize=9.4)
    idx2.insert_text((49.1, 86.0), "Tau entry, 5, 6", fontsize=9.4)
    idx2.insert_text((228.0, 66.0), "Upsilon entry, 7, 8", fontsize=9.4)
    idx2.insert_text((228.0, 76.0), "Phi entry, 9, 10", fontsize=9.4)
    idx2.insert_text((228.0, 86.0), "Psi entry, 11, 12", fontsize=9.4)
    idx2.insert_text((310.0, 41.0), "Index 15", fontsize=hdr_size)

    # Page 16: extra body page so total_pages == 16 (ceil(16*0.2)=4)
    tail = doc.new_page(width=w, height=h)
    tail.insert_text((49.1, 66.0), "Closing colophon paragraph stays intact.", fontsize=body_size)
    tail.insert_text((49.1, 80.0), "Printed for automated regression testing.", fontsize=body_size)
    tail.insert_text((61.0, 41.0), "16 Synthetic monograph title", fontsize=hdr_size)

    try:
        return doc.tobytes()
    finally:
        doc.close()


def test_running_headers_cross_page_cover_index_chapters_and_traceability():
    data = _synth_book_pdf()
    layouts = pdf_ingestion.classify_blocks(pdf_ingestion.extract_layout_blocks(data))

    headers = [b for b in layouts if b["block_type"] == "text" and b["role"] == "header"]
    header_texts = {b["text"] for b in headers}
    # Global book title headers + Roman front-matter header + chapter-scoped headers + singleton "Index 15"
    assert "viii Synthetic monograph title" in header_texts
    assert "First chapter heading 4" in header_texts
    assert "First chapter heading 6" in header_texts
    assert "Second chapter heading 10" in header_texts
    assert "Index 15" in header_texts
    assert "14 Synthetic monograph title" in header_texts

    reasons = {b["text"]: b["role_reason"] for b in headers}
    assert reasons["viii Synthetic monograph title"] == "running_repeat_global"
    assert reasons["First chapter heading 4"] == "running_repeat_section"
    assert reasons["Second chapter heading 10"] == "running_repeat_section"
    assert reasons["Index 15"] == "running_band_singleton"

    # Rotated cover lines must never be dropped as footer or footnote.
    p1_blocks = [b for b in layouts if b["page_number"] == 1 and b["block_type"] == "text"]
    assert p1_blocks and all(b["role"] not in pdf_ingestion.SKIPPED_ROLES for b in p1_blocks)
    assert all(b.get("rotated_text") for b in p1_blocks)
    assert all(b.get("role_reason") for b in p1_blocks)

    # Index small-font body blocks must survive while page 14/15 headers are excluded.
    p14_p15_kept = [
        b["text"] for b in layouts
        if b["page_number"] in (14, 15) and b["block_type"] == "text"
        and b["role"] not in pdf_ingestion.SKIPPED_ROLES
    ]
    joined_idx = " ".join(p14_p15_kept)
    for token in ("Alpha entry", "Zeta entry", "Topic wrapped across lines,", "13, 14, 15", "Omega entry", "Lambda entry", "Psi entry"):
        assert token in joined_idx, token

    # Full extraction + IR + segmentation + source-quality pipeline.
    paragraphs, _warnings, report = core.extract_document_paragraphs_with_report(
        "synth-book.pdf", data, ocr_mode="off")
    state = core.new_job_state("synth-book.pdf")
    state["extraction_report"] = report
    segments, _meta = core._apply_source_segmentation(state, paragraphs)
    state["paras"] = list(segments)
    state["source_paras"] = list(paragraphs)
    state["pairs"] = [{"source": text, "target": ""} for text in segments]

    joined_segs = "\n".join(segments)
    # Cross-page sentences heal without leaked headers.
    assert "noting the whole frame of reference." in joined_segs
    assert "a real shared goal across the boundary without interference." in joined_segs
    assert "First chapter heading 4" not in joined_segs
    assert "Second chapter heading 10" not in joined_segs
    assert "Index 15" not in joined_segs

    # Standalone chapter numeral grouped with chapter title heading.
    assert "1 First chapter heading" in paragraphs
    assert "1" not in segments

    # Bold smaller subheading stays separate from larger unbolded body paragraph.
    assert "Section subheading longer than forty characters" in paragraphs
    assert all(
        not ("Section subheading longer than forty characters" in p
             and "Unbolded body text" in p)
        for p in paragraphs
    )

    # Footnote stays separated from body prose and cover lines are kept.
    assert not any("This bottom footnote stays separated from prose." in p for p in paragraphs)
    assert "Cover design: Studio Sample" in joined_segs

    # Traceable excluded blocks & DocumentIR provenance.
    assert report.get("excluded_blocks")
    summary = report.get("excluded_blocks_summary") or {}
    assert summary.get("count") == len(report["excluded_blocks"])
    assert any(k.startswith("header:running_repeat_section") for k in summary.get("by_reason", {}))
    assert any(k.startswith("header:running_band_singleton") for k in summary.get("by_reason", {}))
    ir_blocks = report["document_ir"]["blocks"]
    assert any((b.get("provenance") or {}).get("role_reason") == "running_repeat_section" for b in ir_blocks)

    # Source spans survive even on the block containing a stripped C0 control byte.
    legacy_idx = next(i for i, s in enumerate(segments) if "legacy glyph" in s)
    assert state["segment_source_spans"][legacy_idx]

    # Superscript footnote marks preserved 1-to-1 across pages.
    all_marks = [m for ms in (state.get("segment_source_marks") or []) for m in ms]
    assert [m["text"] for m in all_marks] == ["1", "2", "3"]

    # No two-column index merge across the column gutter.
    assert not any("Alpha entry" in p and "Mu entry" in p for p in paragraphs)
    assert any("Topic wrapped across lines, 13, 14, 15" in p for p in paragraphs)


def test_top_body_headings_are_not_misclassified_as_headers():
    """Control: unnumbered bold headings at the body top edge stay translatable."""
    doc = fitz.open()
    for pno in range(1, 7):
        page = doc.new_page(width=433.0, height=650.0)
        if pno in (2, 4):
            page.insert_text((49.1, 66.0), f"Section {pno // 2}", fontsize=10.5, fontname="hebo")
            page.insert_text((49.1, 102.0), f"Opening paragraph for section {pno // 2} begins.", fontsize=11.0)
            page.insert_text((49.1, 116.0), "Additional prose completes the paragraph.", fontsize=11.0)
        else:
            openers = {
                1: "First page narrative starts right at the top margin.",
                3: "Another chapter argument continues across this page.",
                5: "Historical context frames the next empirical case.",
                6: "Concluding reflections summarize the broader thesis.",
            }
            page.insert_text((49.1, 66.0), openers[pno], fontsize=11.0)
            page.insert_text((49.1, 80.0), "Second line anchors the content top edge.", fontsize=11.0)
            page.insert_text((49.1, 94.0), "Third line establishes body typography.", fontsize=11.0)
    data = doc.tobytes()
    doc.close()

    layouts = pdf_ingestion.classify_blocks(pdf_ingestion.extract_layout_blocks(data))
    kept = [b["text"] for b in layouts if b["role"] not in pdf_ingestion.SKIPPED_ROLES]
    assert "Section 1" in kept
    assert "Section 2" in kept


def test_same_baseline_justified_words_and_hanging_indent_notes():
    """Rejoin word-split justified lines and keep 1-/2-digit hanging-indent notes intact."""
    note_lines = [
        {"line_id": "l0", "text": "1 First note opens here with", "x0": 54.1, "y0": 100.0, "x1": 360.0, "y1": 110.0, "font_size": 10.0},
        {"line_id": "l1", "text": "alpha", "x0": 64.0, "y0": 112.0, "x1": 90.0, "y1": 122.0, "font_size": 10.0},
        {"line_id": "l2", "text": "beta", "x0": 98.0, "y0": 112.0, "x1": 120.0, "y1": 122.0, "font_size": 10.0},
        {"line_id": "l3", "text": "gamma.", "x0": 128.0, "y0": 112.0, "x1": 165.0, "y1": 122.0, "font_size": 10.0},
        {"line_id": "l4", "text": "For", "x0": 64.0, "y0": 124.0, "x1": 80.0, "y1": 134.0, "font_size": 10.0},
        {"line_id": "l5", "text": "instance, this stays joined.", "x0": 88.0, "y0": 124.0, "x1": 220.0, "y1": 134.0, "font_size": 10.0},
        {"line_id": "l6", "text": "10 Tenth note shifts left slightly", "x0": 49.2, "y0": 140.0, "x1": 360.0, "y1": 150.0, "font_size": 10.0},
        {"line_id": "l7", "text": "and wraps at the hanging margin.", "x0": 64.0, "y0": 152.0, "x1": 240.0, "y1": 162.0, "font_size": 10.0},
    ]
    block = {
        "block_id": "n1", "block_type": "text", "role": "body", "page_number": 1,
        "x0": 49.2, "y0": 100.0, "x1": 360.0, "y1": 162.0, "page_height": 650.0,
        "font_size": 10.0, "body_font_size": 11.0, "body_x0": 49.1, "lines": note_lines,
    }
    groups = pdf_ingestion._line_groups(block)
    assert [g["text"] for g in groups] == [
        "1 First note opens here with alpha beta gamma. For instance, this stays joined.",
        "10 Tenth note shifts left slightly and wraps at the hanging margin.",
    ]

    # Control: normal first-line-indent multi-paragraph block still splits into 2 paragraphs.
    prose_lines = [
        {"line_id": "p0", "text": "First paragraph begins indented.", "x0": 72.0, "y0": 100.0, "x1": 360.0, "y1": 112.0, "font_size": 11.0},
        {"line_id": "p1", "text": "First paragraph continues at margin.", "x0": 61.0, "y0": 114.0, "x1": 360.0, "y1": 126.0, "font_size": 11.0},
        {"line_id": "p2", "text": "Second paragraph begins indented.", "x0": 72.0, "y0": 130.0, "x1": 360.0, "y1": 142.0, "font_size": 11.0},
        {"line_id": "p3", "text": "Second paragraph finishes here.", "x0": 61.0, "y0": 144.0, "x1": 360.0, "y1": 156.0, "font_size": 11.0},
    ]
    prose_block = {**block, "block_id": "p1", "lines": prose_lines, "font_size": 11.0}
    prose_groups = pdf_ingestion._line_groups(prose_block)
    assert [g["text"] for g in prose_groups] == [
        "First paragraph begins indented. First paragraph continues at margin.",
        "Second paragraph begins indented. Second paragraph finishes here.",
    ]

    # Control: TOC label + right-aligned page number attach cleanly without shifting onto next row.
    toc_lines = [
        {"line_id": "t0", "text": "Chapter One", "x0": 49.1, "y0": 100.0, "x1": 120.0, "y1": 112.0, "font_size": 11.0},
        {"line_id": "t1", "text": "5", "x0": 360.0, "y0": 100.0, "x1": 368.0, "y1": 112.0, "font_size": 11.0},
        {"line_id": "t2", "text": "Chapter Two", "x0": 49.1, "y0": 116.0, "x1": 120.0, "y1": 128.0, "font_size": 11.0},
        {"line_id": "t3", "text": "23", "x0": 355.0, "y0": 116.0, "x1": 368.0, "y1": 128.0, "font_size": 11.0},
    ]
    toc_block = {**block, "block_id": "t1", "lines": toc_lines, "font_size": 11.0}
    assert [g["text"] for g in pdf_ingestion._line_groups(toc_block)] == [
        "Chapter One 5 Chapter Two 23",
    ]


def test_segmentation_keeps_parenthetical_citations_and_personal_initials():
    text = (
        "Background note (see A. Author (1992) Long Study Title: Subtitle Here. "
        "City: Sample Press, p.13.) Following sentence."
    )
    segs, _ = segmentation.segment_paragraphs([text], mode="sentence", source_lang="en")
    assert segs == [
        "Background note (see A. Author (1992) Long Study Title: Subtitle Here. City: Sample Press, p.13.)",
        "Following sentence.",
    ]

    bib = "24 A. Editor (1993) Essay, in B. First and C.D. Second (eds) Collected Papers. City: Press."
    bib_segs, _ = segmentation.segment_paragraphs([bib], mode="sentence", source_lang="en")
    assert bib_segs[0].startswith("24 A. Editor (1993) Essay, in B. First and C.D. Second (eds) Collected Papers.")

    initials = "14 J.S. Example (1836) Title of Essay."
    init_segs, _ = segmentation.segment_paragraphs([initials], mode="sentence", source_lang="en")
    assert init_segs == [initials]

    # Controls: country initials and unbalanced parens keep splitting.
    countries = "The rule applies in the U.K. It also applies in the U.S."
    assert segmentation.segment_paragraphs([countries])[0] == [
        "The rule applies in the U.K.",
        "It also applies in the U.S.",
    ]
    unbalanced = "Broken (paren here. Next sentence."
    assert segmentation.segment_paragraphs([unbalanced])[0] == [
        "Broken (paren here.",
        "Next sentence.",
    ]
    overlong = "Lead (" + "word " * 60 + "Mid sentence. End here.) After."
    overlong_segs = segmentation.segment_paragraphs([overlong])[0]
    assert len(overlong_segs) >= 2


def test_source_quality_admits_vs_title_case_without_weakening_fragment_gate():
    passed = source_quality.audit_source_segments([
        "Settlers vs. Nomads",
        "State v. Citizen",
        "A complete sentence ends normally.",
    ])
    assert passed["status"] == "passed"
    assert passed["flagged_count"] == 0

    blocked = source_quality.audit_source_segments([
        "21",
        "kati",
        "a vs b",
        "Miller (eds)",
        "Press, p.13.)",
        "For",
    ])
    assert blocked["status"] == "blocked"
    assert [f["segment_index"] for f in blocked["flags"]] == [0, 1, 2, 3, 4, 5]


def test_rotated_cover_does_not_merge_with_upright_body_or_formula():
    rotated = {
        "block_id": "r1", "block_type": "text", "role": "body", "page_number": 1,
        "reading_order": 0, "x0": 100.0, "y0": 500.0, "x1": 110.0, "y1": 780.0,
        "page_height": 883.0, "font_size": 8.75, "body_font_size": 11.0,
        "body_x0": 49.1, "local_body_x0": 49.1, "rotated_text": True,
        "lines": [{"line_id": "r1-l0", "text": "Rotated line ends without period",
                   "x0": 100.0, "y0": 500.0, "x1": 110.0, "y1": 780.0, "font_size": 8.75}],
    }
    upright = {
        "block_id": "u1", "block_type": "text", "role": "body", "page_number": 1,
        "reading_order": 1, "x0": 49.1, "y0": 100.0, "x1": 360.0, "y1": 112.0,
        "page_height": 883.0, "font_size": 11.0, "body_font_size": 11.0,
        "body_x0": 49.1, "local_body_x0": 49.1, "rotated_text": False,
        "lines": [{"line_id": "u1-l0", "text": "continues upright text.",
                   "x0": 49.1, "y0": 100.0, "x1": 360.0, "y1": 112.0, "font_size": 11.0}],
    }
    recs = pdf_ingestion.reconstruct_paragraph_records([rotated, upright])
    assert len(recs) == 2

    # Formula block keeps non-header classification and admission behavior intact.
    assert source_quality.is_formula_continuation(
        ", · · · , h", container="H = [h 1 , · · · , h", block_type="paragraph"
    ) is True
    assert source_quality.is_formula_continuation(
        "kati", container="kati", block_type="paragraph"
    ) is False


def test_excluded_text_blocks_returns_complete_audit_entries():
    blocks = [
        {"block_id": "p1-b0", "block_type": "text", "role": "header",
         "role_reason": "running_repeat_section", "page_number": 4,
         "font_size": 9.963, "body_font_size": 11.0,
         "x0": 150.0, "y0": 33.2, "x1": 370.0, "y1": 43.2, "text": "Chapter title 4"},
        {"block_id": "p1-b1", "block_type": "text", "role": "body",
         "role_reason": "body", "page_number": 4,
         "font_size": 11.0, "body_font_size": 11.0,
         "x0": 49.1, "y0": 56.3, "x1": 360.0, "y1": 80.0, "text": "Body text."},
        {"block_id": "p1-b2", "block_type": "image", "role": "image",
         "page_number": 4, "font_size": 0.0, "text": ""},
    ]
    excluded = pdf_ingestion.excluded_text_blocks(blocks)
    assert len(excluded) == 1
    assert excluded[0]["block_id"] == "p1-b0"
    assert excluded[0]["role"] == "header"
    assert excluded[0]["role_reason"] == "running_repeat_section"
    assert excluded[0]["page_number"] == 4
    assert excluded[0]["bbox"] == {"x0": 150.0, "y0": 33.2, "x1": 370.0, "y1": 43.2}
    assert excluded[0]["sample"] == "Chapter title 4"


def test_document_ir_retains_marks_across_merged_blocks():
    doc = document_ir.new_document("m.pdf", "m.pdf")
    doc["blocks"] = [
        {"block_id": "p1-b0", "type": "paragraph", "text": "First half",
         "marks": [{"text": "1", "text_offset": 10, "page_number": 1}],
         "source_anchor": {"source_spans": [{"page_id": "p1", "block_id": "p1-b0", "bbox": [0.1, 0.1, 0.8, 0.2], "grounding_method": "native_pdf", "grounding_quality": "exact"}]}},
        {"block_id": "p2-b0", "type": "paragraph", "text": "second half.",
         "marks": [{"text": "2", "text_offset": 12, "page_number": 2}],
         "source_anchor": {"source_spans": [{"page_id": "p2", "block_id": "p2-b0", "bbox": [0.1, 0.1, 0.8, 0.2], "grounding_method": "native_pdf", "grounding_quality": "exact"}]}},
        {"block_id": "paragraph-0", "type": "paragraph", "text": "First half second half.",
         "source_anchor": {"source_spans": [
             {"page_id": "p1", "block_id": "p1-b0", "bbox": [0.1, 0.1, 0.8, 0.2], "grounding_method": "native_pdf", "grounding_quality": "exact"},
             {"page_id": "p2", "block_id": "p2-b0", "bbox": [0.1, 0.1, 0.8, 0.2], "grounding_method": "native_pdf", "grounding_quality": "exact"},
         ]}},
    ]
    doc["translation_block_ids"] = ["paragraph-0"]
    segs, meta = segmentation.segment_paragraphs(["First half second half."])
    spans = document_ir.segment_spans(doc, ["First half second half."], segs, meta)
    marks = document_ir.segment_marks(doc, spans, segs)
    assert [m["text"] for m in marks[0]] == ["1", "2"]
