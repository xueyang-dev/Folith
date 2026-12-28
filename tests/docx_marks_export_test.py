"""Regression tests for PDF superscript mark propagation into DOCX exports."""
from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pymupdf
import pytest
from lxml import etree

from folith import docx_marks, verbatim_blocks
from folith.document_ir import attach_pair_spans, segment_marks, segment_spans
from folith.document_understanding import native_pdf_document
from folith.engine.document_export import (
    build_translation_docx,
    pairs_to_word,
    translations_to_pdf,
    translations_to_word,
)
from folith.pdf_ingestion import classify_blocks, extract_layout_blocks, reconstruct_paragraphs
from folith.segmentation import segment_paragraphs

W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _read_docx_xml(data: bytes) -> tuple[etree._Element, list[str]]:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        names = zf.namelist()
        root = etree.fromstring(zf.read("word/document.xml"))
    return root, names


def _paragraph_markup(p_el: etree._Element) -> str:
    parts = []
    for r in p_el.iter(f"{W_NS}r"):
        rpr = r.find(f"{W_NS}rPr")
        va = rpr.find(f"{W_NS}vertAlign") if rpr is not None else None
        is_sup = va is not None and va.get(f"{W_NS}val") == "superscript"
        text = "".join(t.text or "" for t in r.iter(f"{W_NS}t"))
        parts.append(f"^{text}^" if is_sup else text)
    return "".join(parts)


def _all_superscripts(root: etree._Element) -> list[str]:
    sups = []
    for r in root.iter(f"{W_NS}r"):
        rpr = r.find(f"{W_NS}rPr")
        va = rpr.find(f"{W_NS}vertAlign") if rpr is not None else None
        if va is not None and va.get(f"{W_NS}val") == "superscript":
            text = "".join(t.text or "" for t in r.iter(f"{W_NS}t")).strip()
            if text:
                sups.append(text)
    return sups


def _make_pdf_with_marks_and_image() -> bytes:
    """Create a 3-page synthetic PDF with chapter resets, mid/end marks, and an image."""
    doc = pymupdf.open()
    # Page 1: image + Chapter 1 paragraph with two marks (mid-sentence + end).
    p1 = doc.new_page(width=612, height=792)
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 20, 20), 0)
    pix.clear_with(120)
    p1.insert_image(pymupdf.Rect(72, 80, 140, 148), stream=pix.tobytes("png"))

    s1 = "First clause ends here."
    s2 = " Second clause ends here."
    p1.insert_text((72, 260), s1, fontsize=10)
    x1 = 72 + pymupdf.get_text_length(s1, fontname="helv", fontsize=10)
    p1.insert_text((x1 + 0.5, 256.2), "1", fontsize=6)
    p1.insert_text((x1 + 4.5, 260), s2, fontsize=10)
    x2 = x1 + 4.5 + pymupdf.get_text_length(s2, fontname="helv", fontsize=10)
    p1.insert_text((x2 + 0.5, 256.2), "2", fontsize=6)

    # Page 2: continuation/cross-page prose + Chapter 1 mark 3.
    p2 = doc.new_page(width=612, height=792)
    s3 = "Chapter one continues with an open line that leads into"
    p2.insert_text((72, 300), s3, fontsize=10)

    # Page 3: finishes sentence from page 2 + Chapter 2 restarts at 1.
    p3 = doc.new_page(width=612, height=792)
    s4 = "the final remark on the next page."
    p3.insert_text((72, 300), s4, fontsize=10)
    x4 = 72 + pymupdf.get_text_length(s4, fontname="helv", fontsize=10)
    p3.insert_text((x4 + 0.5, 296.2), "3", fontsize=6)

    s5 = "Chapter two opens with a reset observation."
    p3.insert_text((72, 360), s5, fontsize=10)
    x5 = 72 + pymupdf.get_text_length(s5, fontname="helv", fontsize=10)
    p3.insert_text((x5 + 0.5, 356.2), "1", fontsize=6)

    data = doc.tobytes()
    doc.close()
    return data


def test_native_pdf_spans_project_exact_char_ranges_and_marks():
    pdf_bytes = _make_pdf_with_marks_and_image()
    layouts = classify_blocks(extract_layout_blocks(pdf_bytes))
    paras = reconstruct_paragraphs(layouts)
    doc_ir = native_pdf_document("sample.pdf", pdf_bytes, paras, layouts=layouts)
    segments, meta = segment_paragraphs(paras)
    spans = segment_spans(doc_ir, paras, segments, meta)
    marks = segment_marks(doc_ir, spans, segments)

    flat = [m for row in marks for m in row]
    assert [m["text"] for m in flat] == ["1", "2", "3", "1"]
    for seg_spans, seg_marks in zip(spans, marks):
        if seg_marks:
            for m in seg_marks:
                matched = [sp for sp in seg_spans if sp.get("block_id") == m["block_id"]]
                assert matched and isinstance(matched[0].get("char_start"), int)
                assert isinstance(matched[0].get("char_end"), int)


def test_translations_and_pairs_to_word_restore_marks_without_footnotes():
    pdf_bytes = _make_pdf_with_marks_and_image()
    layouts = classify_blocks(extract_layout_blocks(pdf_bytes))
    paras = reconstruct_paragraphs(layouts)
    doc_ir = native_pdf_document("sample.pdf", pdf_bytes, paras, layouts=layouts)
    segments, meta = segment_paragraphs(paras)
    spans = segment_spans(doc_ir, paras, segments, meta)
    marks = segment_marks(doc_ir, spans, segments)
    pairs = [{"source": s, "target": f"第{i + 1}句译文。"} for i, s in enumerate(segments)]
    state = {
        "filename": "sample.pdf",
        "source_lang": "en",
        "target_lang": "简体中文",
        "source_paras": paras,
        "paras": segments,
        "pairs": pairs,
        "segmentation": meta,
        "extraction_report": {"document_ir": doc_ir},
        "segment_source_spans": spans,
        "segment_source_marks": marks,
    }
    attach_pair_spans(state)

    # Pure translation DOCX.
    mono_root, mono_names = _read_docx_xml(
        translations_to_word(state["pairs"], "简体中文", state=state).getvalue()
    )
    assert not any("footnotes.xml" in n for n in mono_names)
    assert _all_superscripts(mono_root) == ["1", "2", "3", "1"]

    # Bilingual table DOCX (source + target columns each carry marks).
    bili_root, bili_names = _read_docx_xml(
        pairs_to_word(state["pairs"], source_lang="en", target_lang="简体中文", state=state).getvalue()
    )
    assert not any("footnotes.xml" in n for n in bili_names)
    assert _all_superscripts(bili_root) == ["1", "1", "2", "2", "3", "3", "1", "1"]

    # Image-preserving rebuilt DOCX path (taken when PDF has embedded images).
    rebuilt_io, report = build_translation_docx(state, pdf_bytes)
    rebuilt_root, rebuilt_names = _read_docx_xml(rebuilt_io.getvalue())
    assert not any("footnotes.xml" in n for n in rebuilt_names)
    assert _all_superscripts(rebuilt_root) == ["1", "2", "3", "1"]
    assert report["marks"] == {"source_marks": 4, "inserted": 4, "deduplicated": 0}
    assert report["image_count"] == 1


def test_positions_quotes_multi_mark_and_word_order_reordering():
    # Mid-sentence after quote + end-of-sentence after quote (two marks in one segment).
    quote_pair = {
        "source": "He noted an ‘estimated 9 million do not stay’ and acted ‘by local choice’.",
        "target": "他指出“估计900万人未留下”，并依据“地方选择”采取行动。",
        "marks": [
            {"text": "16", "source_offset": 45},  # right after first closing quote
            {"text": "17", "source_offset": 74},  # at sentence end
        ],
    }
    mono_root, _ = _read_docx_xml(translations_to_word([quote_pair], "简体中文").getvalue())
    body_p = list(mono_root.iter(f"{W_NS}p"))[1]
    rendered = _paragraph_markup(body_p)
    assert rendered == "他指出“估计900万人未留下”^16^，并依据“地方选择”采取行动。^17^"

    # Word-order change anchored by a glossary term ("Smith" moved to sentence start).
    reorder_pair = {
        "source": "In 1998, Smith argued that markets reshape expectations.",
        "target": "史密斯在1998年认为市场重塑了预期。",
        "marks": [{"text": "4", "source_offset": 14}],  # immediately after "Smith"
    }
    state = {
        "target_lang": "简体中文",
        "glossary": [{"source": "Smith", "target": "史密斯", "preferred": "史密斯"}],
        "pairs": [reorder_pair],
    }
    reorder_root, _ = _read_docx_xml(translations_to_word([reorder_pair], "简体中文", state=state).getvalue())
    assert _paragraph_markup(list(reorder_root.iter(f"{W_NS}p"))[1]) == "史密斯^4^在1998年认为市场重塑了预期。"

    # Verbatim name/number anchor without glossary when order shifts.
    num_pair = {
        "source": "Across 42,000 cases, the pattern held firm.",
        "target": "该模式在42,000个案例中保持稳定。",
        "marks": [{"text": "8", "source_offset": 13}],  # right after 42,000
    }
    num_root, _ = _read_docx_xml(translations_to_word([num_pair], "简体中文").getvalue())
    assert _paragraph_markup(list(num_root.iter(f"{W_NS}p"))[1]) == "该模式在42,000^8^个案例中保持稳定。"


def test_deduplication_and_body_numbers_and_exponents():
    # 〔16〕 is upgraded in place, 17 is freshly inserted; body numbers 25/1998 stay plain.
    pair_mixed = {
        "source": "In 1998, 25 cases stayed ‘open’ and ended ‘late’.",
        "target": "1998年有25起案例保持“开放”〔16〕，并“延迟”结束。",
        "marks": [
            {"text": "16", "source_offset": 31},
            {"text": "17", "source_offset": 49},
        ],
    }
    root, _ = _read_docx_xml(translations_to_word([pair_mixed], "简体中文").getvalue())
    rendered = _paragraph_markup(list(root.iter(f"{W_NS}p"))[1])
    assert rendered == "1998年有25起案例保持“开放”^16^，并“延迟”结束。^17^"
    assert _all_superscripts(root) == ["16", "17"]

    # <sup>3</sup> and standalone Unicode superscript ¹² upgrade without duplicating.
    pair_html_uni = {
        "source": "First claim and second claim.",
        "target": "第一项论断<sup>3</sup>与第二项论断¹²。",
        "marks": [{"text": "3", "source_offset": 11}, {"text": "12", "source_offset": 28}],
    }
    root2, _ = _read_docx_xml(translations_to_word([pair_html_uni], "简体中文").getvalue())
    assert _paragraph_markup(list(root2.iter(f"{W_NS}p"))[1]) == "第一项论断^3^与第二项论断^12^。"
    assert _all_superscripts(root2) == ["3", "12"]

    # Real body digits and math/SI exponents must NOT suppress a note mark.
    pair_body_num = {
        "source": "Area of 2 m² in 1998.",
        "target": "1998年面积为2 m²。",
        "marks": [{"text": "2", "source_offset": 21}],
    }
    root3, _ = _read_docx_xml(translations_to_word([pair_body_num], "简体中文").getvalue())
    assert _paragraph_markup(list(root3.iter(f"{W_NS}p"))[1]) == "1998年面积为2 m²。^2^"
    assert _all_superscripts(root3) == ["2"]

    # Literal 〔1〕 already present in source is preserved untouched; note mark 1 still renders.
    pair_literal = {
        "source": "Item 〔1〕 appears here.",
        "target": "条目〔1〕见于此处。",
        "marks": [{"text": "1", "source_offset": 22}],
    }
    root4, _ = _read_docx_xml(translations_to_word([pair_literal], "简体中文").getvalue())
    assert _paragraph_markup(list(root4.iter(f"{W_NS}p"))[1]) == "条目〔1〕见于此处。^1^"

    # Empty target never gets a floating orphan superscript.
    edits, stats = docx_marks.plan_mark_edits("Source sentence.", "", [{"text": "5", "source_offset": 16}])
    assert edits == [] and stats["inserted"] == 0


def test_bilingual_annotations_verbatim_rtl_and_pdf_compatibility():
    # Verbatim row inserted before real segment must not shift segment_source_marks.
    state = {
        "target_lang": "简体中文",
        "source_lang": "en",
        "pairs": [
            {"source": "Annotated phrase here.", "target": "带标注的短语在这里。"},
        ],
        "segment_source_marks": [[{"text": "9", "source_offset": 22}]],
        "extraction_report": {"verbatim_blocks": [{"kind": "code", "text": "x = 1", "at": 0}]},
    }
    display = verbatim_blocks.delivery_pairs(state)
    mono_root, _ = _read_docx_xml(translations_to_word(display, "简体中文", state=state).getvalue())
    assert _all_superscripts(mono_root) == ["9"]

    annotations = {0: [{"type": "rare", "src_span": [0, 9], "tgt_span": [0, 4], "note": "n"}]}
    bili_root, _ = _read_docx_xml(
        pairs_to_word(display, annotations=annotations, source_lang="en", target_lang="简体中文", state=state).getvalue()
    )
    assert _all_superscripts(bili_root) == ["9", "9"]
    # Bold annotation run must survive alongside superscript run.
    assert any(r.find(f"{W_NS}rPr/{W_NS}b") is not None for r in bili_root.iter(f"{W_NS}r"))

    # Arabic RTL paragraph keeps w:bidi="1" alongside w:vertAlign="superscript".
    ar_pair = {
        "source": "Short note.",
        "target": "ملاحظة قصيرة.",
        "marks": [{"text": "1", "source_offset": 11}],
    }
    ar_root, _ = _read_docx_xml(translations_to_word([ar_pair], "ar").getvalue())
    ar_p = list(ar_root.iter(f"{W_NS}p"))[1]
    bidi = ar_p.find(f"{W_NS}pPr/{W_NS}bidi")
    assert bidi is not None and bidi.get(f"{W_NS}val") == "1"
    assert _all_superscripts(ar_root) == ["1"]

    # Reflow PDF export stays unaffected by mark dicts.
    pdf_bytes = translations_to_pdf([ar_pair], target_lang="ar")
    assert pdf_bytes.startswith(b"%PDF-")


def test_reference_pdf_marks_roundtrip_if_available():
    import os

    path = os.environ.get("FOLITH_REFERENCE_PDF")
    if not path:
        pytest.skip("set FOLITH_REFERENCE_PDF to run the local reference test")
    pdf_path = Path(path)
    pdf_bytes = pdf_path.read_bytes()
    layouts = classify_blocks(extract_layout_blocks(pdf_bytes))
    paras = reconstruct_paragraphs(layouts)
    doc_ir = native_pdf_document(pdf_path.name, pdf_bytes, paras, layouts=layouts)
    segments, meta = segment_paragraphs(paras)
    spans = segment_spans(doc_ir, paras, segments, meta)
    smarks = segment_marks(doc_ir, spans, segments)

    expected = [m["text"] for row in smarks for m in row]
    assert len(expected) == 109
    assert sum(1 for row in smarks if row) == 108

    # Verify per-chapter resets remain in exact reading order (no p98-6 before p97-5 swap).
    seq = [(m.get("page_number"), int(m["text"])) for row in smarks for m in row]
    resets = [(seq[k - 1], seq[k]) for k in range(1, len(seq)) if seq[k][1] < seq[k - 1][1]]
    assert all(curr[1] == 1 for _prev, curr in resets)

    import re
    xml_bad = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ud800-\udfff\ufffe\uffff]")
    pairs = [{"source": xml_bad.sub("", s), "target": f"测试译文{i}。"} for i, s in enumerate(segments)]
    state = {
        "filename": pdf_path.name,
        "source_lang": "en",
        "target_lang": "简体中文",
        "source_paras": paras,
        "paras": segments,
        "pairs": pairs,
        "segmentation": meta,
        "extraction_report": {"document_ir": doc_ir},
        "segment_source_spans": spans,
        "segment_source_marks": smarks,
    }
    attach_pair_spans(state)

    mono_root, mono_names = _read_docx_xml(translations_to_word(state["pairs"], "简体中文", state=state).getvalue())
    assert not any("footnotes.xml" in n for n in mono_names)
    assert _all_superscripts(mono_root) == expected

    bili_root, bili_names = _read_docx_xml(
        pairs_to_word(state["pairs"], source_lang="en", target_lang="简体中文", state=state).getvalue()
    )
    assert not any("footnotes.xml" in n for n in bili_names)
    assert len(_all_superscripts(bili_root)) == 218

    rebuilt_io, report = build_translation_docx(state, pdf_bytes)
    rebuilt_root, rebuilt_names = _read_docx_xml(rebuilt_io.getvalue())
    assert not any("footnotes.xml" in n for n in rebuilt_names)
    assert _all_superscripts(rebuilt_root) == expected
    assert report["marks"]["source_marks"] == 109
    assert report["marks"]["inserted"] == 109
