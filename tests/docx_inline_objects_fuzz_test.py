"""Randomized fixed-seed fuzz tests for DOCX inline objects + font/color roundtrip (#1097).

Synthesizes 60 Word documents with random mixes of text, pictures, formulas,
endnotes, comments, page breaks, content controls, complete fields,
cross-paragraph TOCs, and uniformly styled runs (font + color + bold/italic),
then verifies after original-format export that:
1. Every non-text object kind keeps its exact count.
2. All field ``begin`` / ``end`` markers stay strictly balanced and paired.
3. Uniform paragraph font and color properties are preserved on translated runs.
"""
from __future__ import annotations

import io
import random
import re
import time

from docx import Document
from docx.oxml import parse_xml
from lxml import etree as LET

import core
from folith.docx_roundtrip import build_roundtrip_docx

NS = (
    'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
    'xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math" '
    'xmlns:v="urn:schemas-microsoft-com:vml" '
    'xmlns:o="urn:schemas-microsoft-com:office:office" '
    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
)
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
M = "{http://schemas.openxmlformats.org/officeDocument/2006/math}"

FONTS = ("Georgia", "Calibri", "Times New Roman", "Palatino")
COLORS = ("1F4E79", "B03A2E", "2E7D32", "4A235A")


def _rpr_xml(font: str, color: str, *, bold: bool = False, italic: bool = False) -> str:
    bits = [
        f'<w:rFonts w:ascii="{font}" w:hAnsi="{font}"/>',
        f'<w:color w:val="{color}"/>',
        '<w:sz w:val="24"/>',
    ]
    if bold:
        bits.append("<w:b/>")
    if italic:
        bits.append("<w:i/>")
    return "<w:rPr>" + "".join(bits) + "</w:rPr>"


def _styled_text(value: str, font: str, color: str, *, bold: bool = False, italic: bool = False) -> str:
    return f'<w:r>{_rpr_xml(font, color, bold=bold, italic=italic)}<w:t xml:space="preserve">{value}</w:t></w:r>'


def _field_xml(code: str, value: str, font: str, color: str, *, end: bool = True) -> str:
    parts = [
        '<w:r><w:fldChar w:fldCharType="begin"/></w:r>',
        f"<w:r><w:instrText>{code}</w:instrText></w:r>",
        '<w:r><w:fldChar w:fldCharType="separate"/></w:r>',
    ]
    if value:
        parts.append(_styled_text(value, font, color))
    if end:
        parts.append('<w:r><w:fldChar w:fldCharType="end"/></w:r>')
    return "".join(parts)


def _count_doc_objects(xml_bytes: bytes) -> dict[str, int]:
    root = LET.fromstring(xml_bytes)
    counts = {
        "drawing": len(root.findall(f".//{W}drawing")),
        "oMath": len(root.findall(f".//{M}oMath")),
        "object": len(root.findall(f".//{W}object")),
        "endnoteReference": len(root.findall(f".//{W}endnoteReference")),
        "commentRangeStart": len(root.findall(f".//{W}commentRangeStart")),
        "commentRangeEnd": len(root.findall(f".//{W}commentRangeEnd")),
        "commentReference": len(root.findall(f".//{W}commentReference")),
        "page_break": sum(
            1 for br in root.findall(f".//{W}br") if br.get(f"{W}type") == "page"
        ),
        "sdt": len(root.findall(f".//{W}sdt")),
    }
    return counts


def _check_fields_balanced(xml_bytes: bytes) -> tuple[int, int]:
    root = LET.fromstring(xml_bytes)
    depth = 0
    begins = 0
    ends = 0
    for fld in root.iter(f"{W}fldChar"):
        kind = fld.get(f"{W}fldCharType")
        if kind == "begin":
            depth += 1
            begins += 1
        elif kind == "end":
            depth -= 1
            ends += 1
            assert depth >= 0, f"Unmatched fldChar end (depth={depth})"
    assert depth == 0, f"Unclosed fldChar begin (depth={depth}, begins={begins}, ends={ends})"
    assert begins == ends
    return begins, ends


def _build_random_docx(seed: int) -> tuple[bytes, dict[int, tuple[str, str]]]:
    """Return ``(docx_bytes, expected_styled_para_index_to_font_color)``."""
    rng = random.Random(seed)
    document = Document()
    styled_expectations: dict[int, tuple[str, str]] = {}
    comment_id = 1
    endnote_id = 1
    ref_id = 1

    # Optionally insert a cross-paragraph TOC (present in ~70% of docs)
    if rng.random() < 0.7:
        toc_font = rng.choice(FONTS)
        toc_color = rng.choice(COLORS)
        toc_rows = rng.randint(2, 3)
        for row_idx in range(toc_rows):
            p = document.add_paragraph()
            prefix = _field_xml(r"TOC \o", "", toc_font, toc_color, end=False) if row_idx == 0 else ""
            row_link = (
                f'<w:hyperlink w:anchor="_Toc{row_idx + 1}">'
                f'<w:r><w:t>Chapter {row_idx + 1}</w:t></w:r>'
                '<w:r><w:tab/></w:r>'
                + _field_xml(f"PAGEREF _Toc{row_idx + 1}", str(row_idx + 2), toc_font, toc_color)
                + "</w:hyperlink>"
            )
            for node in parse_xml(f"<w:p {NS}>{prefix}{row_link}</w:p>"):
                p._p.append(node)
        end_p = document.add_paragraph()
        if rng.random() < 0.5:
            end_xml = (
                '<w:r><w:fldChar w:fldCharType="end"/></w:r>'
                + _styled_text(f"Intro line {seed}.", toc_font, toc_color)
            )
            styled_expectations[len(document.paragraphs) - 1] = (toc_font, toc_color)
        else:
            end_xml = '<w:r><w:fldChar w:fldCharType="end"/></w:r>'
        for node in parse_xml(f"<w:p {NS}>{end_xml}</w:p>"):
            end_p._p.append(node)

    para_count = rng.randint(4, 7)
    object_kinds = [
        "drawing",
        "drawing_with_text",
        "oMath",
        "ole_object",
        "endnote",
        "comment",
        "page_break",
        "sdt",
        "complete_field",
        "xe_field",
        "bold_span",
        "italic_span",
    ]
    for p_ord in range(para_count):
        font = rng.choice(FONTS)
        color = rng.choice(COLORS)
        chosen = rng.sample(object_kinds, k=rng.randint(2, 5))
        chunks: list[str] = [_styled_text(f"Lead sentence {seed}_{p_ord} ", font, color)]

        for kind in chosen:
            if kind == "drawing":
                chunks.append("<w:r><w:drawing/></w:r>")
            elif kind == "drawing_with_text":
                chunks.append(
                    f'<w:r>{_rpr_xml(font, color)}'
                    f'<w:t xml:space="preserve">fig </w:t><w:drawing/>'
                    f'<w:t xml:space="preserve">cap </w:t></w:r>'
                )
            elif kind == "oMath":
                chunks.append("<m:oMath><m:r><m:t>E=mc^2</m:t></m:r></m:oMath>")
            elif kind == "ole_object":
                chunks.append('<w:r><w:object><o:OLEObject ProgID="Equation.3"/></w:object></w:r>')
            elif kind == "endnote":
                chunks.append(f'<w:r><w:endnoteReference w:id="{endnote_id}"/></w:r>')
                endnote_id += 1
            elif kind == "comment":
                cid = comment_id
                comment_id += 1
                chunks.append(
                    f'<w:commentRangeStart w:id="{cid}"/>'
                    + _styled_text(f"note{cid}", font, color)
                    + f'<w:commentRangeEnd w:id="{cid}"/>'
                    + f'<w:r><w:commentReference w:id="{cid}"/></w:r>'
                )
            elif kind == "page_break":
                chunks.append('<w:r><w:br w:type="page"/></w:r>')
            elif kind == "sdt":
                chunks.append("<w:sdt><w:sdtContent/></w:sdt>")
            elif kind == "complete_field":
                rid = ref_id
                ref_id += 1
                chunks.append(_field_xml(f"REF item_{rid}", f"Fig-{rid}", font, color))
            elif kind == "xe_field":
                chunks.append(
                    '<w:r><w:fldChar w:fldCharType="begin"/>'
                    f'<w:instrText>XE "idx_{seed}_{p_ord}"</w:instrText>'
                    '<w:fldChar w:fldCharType="end"/></w:r>'
                )
            elif kind == "bold_span":
                chunks.append(_styled_text(f" key{p_ord} ", font, color, bold=True))
            elif kind == "italic_span":
                chunks.append(_styled_text(f" term{p_ord} ", font, color, italic=True))
            chunks.append(_styled_text(f" mid{p_ord} ", font, color))

        chunks.append(_styled_text(f" tail {seed}_{p_ord}.", font, color))
        p = document.add_paragraph()
        for node in parse_xml(f"<w:p {NS}>{''.join(chunks)}</w:p>"):
            p._p.append(node)
        styled_expectations[len(document.paragraphs) - 1] = (font, color)

    out = io.BytesIO()
    document.save(out)
    return out.getvalue(), styled_expectations


def _fake_translate_docx_para(idx: int, src: str) -> str:
    """Deterministic fake Chinese translation preserving Fig-N field values."""
    figs = re.findall(r"Fig-\d+", src)
    tail = (" " + " ".join(figs)) if figs else ""
    return f"译文段落{idx}{tail}。"


def test_docx_inline_objects_and_styles_60_document_fuzz():
    """60 seeded DOCX docs with mixed inline objects, TOCs, fields, and styles
    preserve object counts, balanced fields, and uniform font/color in < 60s.
    """
    t0 = time.monotonic()
    for seed in range(60):
        source, styled_expectations = _build_random_docx(20260937 + seed)
        paragraphs = core.extract_document_paragraphs_with_report("fuzz.docx", source)[0]
        assert paragraphs, f"seed={seed}: expected extracted paragraphs"

        rng = random.Random(9000 + seed)
        state = core.new_job_state("fuzz.docx")
        state.update(
            target_lang="简体中文",
            paras=list(paragraphs),
            source_paras=list(paragraphs),
        )
        pairs = []
        for idx, para in enumerate(paragraphs):
            # Leave ~15% paragraphs untranslated to test verbatim skip alongside translated ones
            target = "" if (idx > 0 and rng.random() < 0.15) else _fake_translate_docx_para(idx, para)
            pairs.append({
                "source": para,
                "target": target,
                "epub_source_paragraphs": [idx],
            })
        state["pairs"] = pairs

        out_buf, _report = build_roundtrip_docx(state, source)
        exported = out_buf.getvalue()

        # Re-open cleanly with python-docx and inspect word/document.xml
        src_doc = Document(io.BytesIO(source))
        exp_doc = Document(io.BytesIO(exported))
        assert len(exp_doc.paragraphs) == len(src_doc.paragraphs), f"seed={seed}: paragraph count drifted"

        src_xml = LET.tostring(src_doc.element)
        exp_xml = LET.tostring(exp_doc.element)

        assert _count_doc_objects(exp_xml) == _count_doc_objects(src_xml), (
            f"seed={seed}: object counts changed: src={_count_doc_objects(src_xml)} exp={_count_doc_objects(exp_xml)}"
        )
        _check_fields_balanced(exp_xml)

        # Verify font and color are preserved on every styled paragraph's text runs
        for p_idx, (exp_font, exp_color) in styled_expectations.items():
            p_elem = exp_doc.paragraphs[p_idx]._p
            text_runs = [
                r for r in p_elem.findall(f"{W}r")
                if any((t.text or "").strip() for t in r.findall(f"{W}t"))
            ]
            assert text_runs, f"seed={seed} p={p_idx}: missing text runs after export"
            for r in text_runs:
                rpr = r.find(f"{W}rPr")
                assert rpr is not None, f"seed={seed} p={p_idx}: run lost w:rPr"
                rfonts = rpr.find(f"{W}rFonts")
                color = rpr.find(f"{W}color")
                assert rfonts is not None and rfonts.get(f"{W}ascii") == exp_font, (
                    f"seed={seed} p={p_idx}: expected font {exp_font}, got {LET.tostring(rpr)}"
                )
                assert color is not None and color.get(f"{W}val") == exp_color, (
                    f"seed={seed} p={p_idx}: expected color {exp_color}, got {LET.tostring(rpr)}"
                )

    elapsed = time.monotonic() - t0
    assert elapsed < 60.0, f"Fuzz test took {elapsed:.2f}s (limit 60s)"


def test_docx_page_and_column_breaks_are_not_extracted_as_newlines_in_runs_or_links():
    """<w:br w:type='page|column'/> must not become \\n in _parse_paragraph_to_tagged_unit,
    neither in body runs nor inside hyperlinks, while plain <w:br/> stays \\n; direct-units
    export, normal task export, and legacy task alignment must all stay clean.
    """
    from folith.docx_roundtrip import extract_roundtrip_units, write_roundtrip_docx

    doc = Document()
    p1 = doc.add_paragraph()
    p1_xml = (
        f"<w:p {NS}>"
        '<w:r><w:t xml:space="preserve">Before page</w:t><w:br w:type="page"/>'
        '<w:t xml:space="preserve"> after page</w:t><w:br w:type="column"/>'
        '<w:t xml:space="preserve"> after col</w:t><w:br/>'
        '<w:t xml:space="preserve">next line</w:t></w:r>'
        "</w:p>"
    )
    for node in parse_xml(p1_xml):
        p1._p.append(node)

    p2 = doc.add_paragraph()
    p2_xml = (
        f"<w:p {NS}>"
        '<w:hyperlink w:anchor="sec1">'
        '<w:r><w:t xml:space="preserve">Link start</w:t><w:br w:type="page"/>'
        '<w:t xml:space="preserve"> link end</w:t><w:br w:type="column"/>'
        '<w:t xml:space="preserve"> tail</w:t><w:br w:type="textWrapping"/>'
        '<w:t xml:space="preserve">wrapped</w:t></w:r>'
        "</w:hyperlink>"
        "</w:p>"
    )
    for node in parse_xml(p2_xml):
        p2._p.append(node)

    buf = io.BytesIO()
    doc.save(buf)
    source = buf.getvalue()

    units, _manifest = extract_roundtrip_units(source)
    assert len(units) == 2
    assert units[0].source_plain == "Before page after page after col\nnext line"
    assert units[1].source_plain == "Link start link end tail\nwrapped"

    # Direct units entry point: must NOT emit extra soft <w:br/> for page/column breaks
    units[0].target = "分页前 分页后 分栏后\n下一行"
    units[1].target = '<link anchor="sec1">链接起 链接止 尾\n折行</link>'
    direct_out, _rep = write_roundtrip_docx(source, units)
    exp_doc = Document(io.BytesIO(direct_out))
    all_brs = exp_doc.element.findall(f".//{W}br")
    page_brs = [br for br in all_brs if br.get(f"{W}type") == "page"]
    col_brs = [br for br in all_brs if br.get(f"{W}type") == "column"]
    soft_brs = [br for br in all_brs if br.get(f"{W}type") not in ("page", "column")]
    assert len(page_brs) == 2
    assert len(col_brs) == 2
    assert len(soft_brs) == 2  # exactly the two real line breaks, no extra breaks

    # Normal task entry point & legacy task (preserve_line_breaks=False) both align cleanly
    for preserve_flag in (True, False):
        if preserve_flag:
            paras, _w, ext_rep = core.extract_document_paragraphs_with_report("br.docx", source)
        else:
            from folith.docx_roundtrip import extract_docx_paragraph_entries_with_separators

            paras = []
            for p in Document(io.BytesIO(source)).paragraphs:
                entries, _seps = extract_docx_paragraph_entries_with_separators(
                    p.text, preserve_line_breaks=False
                )
                paras.extend(entries)
            ext_rep = {}
        state = core.new_job_state("br.docx")
        state.update(
            target_lang="简体中文",
            paras=list(paras),
            source_paras=list(paras),
            extraction_report=ext_rep,
            pairs=[
                {"source": s, "target": f"译文{i}", "epub_source_paragraphs": [i]}
                for i, s in enumerate(paras)
            ],
        )
        out_buf, rep = build_roundtrip_docx(state, source)
        assert rep["untranslated_units"] == []
        assert out_buf.getvalue()
