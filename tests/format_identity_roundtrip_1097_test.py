"""Part of #1097: identity roundtrip tests (target == source) for DOCX, EPUB, Markdown, TXT.

Generates all source fixtures synthetically in memory (no real books, no committed
binaries).  Verifies what currently round-trips cleanly and records every observed
structural loss with ``@pytest.mark.xfail(strict=True, reason=...)`` so future
format work has an exact, executable baseline.
"""
from __future__ import annotations

import io
import zipfile
from xml.etree import ElementTree as ET

import fitz
from docx import Document
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches
from markdown_it import MarkdownIt

import core
from folith.docx_roundtrip import build_roundtrip_docx
from folith.epub import build_translation_epub
from folith.markdown_export import build_translation_markdown

XHTML = "{http://www.w3.org/1999/xhtml}"
W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


# ---------------------------------------------------------------------------
# In-memory synthetic fixture builders
# ---------------------------------------------------------------------------

def _synthetic_png(rgb=(0.2, 0.4, 0.8)) -> bytes:
    with fitz.open() as doc:
        page = doc.new_page(width=24, height=24)
        page.draw_rect(page.rect, color=rgb, fill=rgb)
        return page.get_pixmap(alpha=False).tobytes("png")


def _identity_state(filename: str, source: bytes, *, mode: str = "sentence") -> dict:
    """Build a job state where every segment's target equals its extracted source."""
    raw, _warnings, report = core.extract_document_paragraphs_with_report(filename, source)
    state = core.new_job_state(filename)
    state["source_paras"] = raw
    units, _seg = core._apply_source_segmentation(state, raw, mode=mode)
    state.update(
        paras=units,
        extraction_report=report,
        target_lang="English",
        p1_done=True,
        p2_done=True,
        pairs=[
            {"source": unit, "target": unit, "reviewed": True, "target_provenance": "generated"}
            for unit in units
        ],
    )
    return state


def _synthetic_docx(*, include_hyperlink: bool = False, include_footnote: bool = True) -> bytes:
    doc = Document()
    doc.add_heading("Main Title", level=1)
    doc.add_heading("Section Alpha", level=2)
    doc.add_heading("Subsection Beta", level=3)

    if include_hyperlink:
        p_body = doc.add_paragraph("Visit ")
        r_id = p_body.part.relate_to("https://example.com/guide", RT.HYPERLINK, is_external=True)
        hl = OxmlElement("w:hyperlink")
        hl.set(qn("r:id"), r_id)
        r = OxmlElement("w:r")
        t = OxmlElement("w:t")
        t.text = "the guide"
        r.append(t)
        hl.append(r)
        p_body._p.append(hl)
        p_body.add_run(" for details.")
    else:
        doc.add_paragraph("Ordinary body paragraph with a footnote marker.")

    p_img = doc.add_paragraph()
    p_img.add_run().add_picture(io.BytesIO(_synthetic_png()), width=Inches(0.3))

    p_code = doc.add_paragraph("def hello():\n    return 42")
    for run in p_code.runs:
        run.font.name = "Courier New"

    buf = io.BytesIO()
    doc.save(buf)
    if not include_footnote:
        return buf.getvalue()

    anchor_bytes = b" for details.</w:t></w:r>" if include_hyperlink else b"footnote marker.</w:t></w:r>"
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(buf.getvalue()), "r") as zin, zipfile.ZipFile(out, "w") as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "[Content_Types].xml":
                data = data.replace(
                    b"</Types>",
                    b'<Override PartName="/word/footnotes.xml" '
                    b'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.footnotes+xml"/>'
                    b"</Types>",
                )
            elif item.filename == "word/_rels/document.xml.rels":
                data = data.replace(
                    b"</Relationships>",
                    b'<Relationship Id="rIdFn99" '
                    b'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/footnotes" '
                    b'Target="footnotes.xml"/></Relationships>',
                )
            elif item.filename == "word/document.xml":
                data = data.replace(
                    anchor_bytes,
                    anchor_bytes
                    + b'<w:r><w:rPr><w:rStyle w:val="FootnoteReference"/></w:rPr>'
                    b'<w:footnoteReference w:id="1"/></w:r>',
                )
            zout.writestr(item, data)
        zout.writestr(
            "word/footnotes.xml",
            (
                b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                b'<w:footnotes xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                b'<w:footnote w:type="separator" w:id="-1"><w:p><w:r><w:separator/></w:r></w:p></w:footnote>'
                b'<w:footnote w:type="continuationSeparator" w:id="0">'
                b'<w:p><w:r><w:continuationSeparator/></w:r></w:p></w:footnote>'
                b'<w:footnote w:id="1"><w:p><w:r><w:t>DOCX footnote explanation.</w:t></w:r></w:p></w:footnote>'
                b"</w:footnotes>"
            ),
        )
    return out.getvalue()


def _synthetic_epub() -> bytes:
    from epub_export_test import synthetic_epub

    return synthetic_epub(
        [
            {
                "href": "ch1.xhtml",
                "body": (
                    "<h1>Chapter One</h1>"
                    "<h2>Section Alpha</h2>"
                    "<h3>Subsection Beta</h3>"
                    '<p>Visit <a href="https://example.com/guide">the guide</a> and see '
                    '<a href="ch2.xhtml#c2">Chapter Two</a>'
                    '<sup><a epub:type="noteref" href="#fn1">1</a></sup>.</p>'
                    '<p><img src="images/pic.png" alt="Diagram"/></p>'
                    '<pre><code class="language-python">def hello():\n    return 42</code></pre>'
                    '<aside epub:type="footnote" id="fn1"><p>EPUB footnote explanation.</p></aside>'
                ),
            },
            {
                "href": "ch2.xhtml",
                "body": (
                    '<h1 id="c2">Chapter Two</h1>'
                    "<p>Second chapter body paragraph.</p>"
                ),
            },
        ],
        images={"images/pic.png": _synthetic_png()},
        title="Identity Book",
    )


_SYNTHETIC_MARKDOWN = (
    "# Heading One\n\n"
    "## Heading Two\n\n"
    "### Heading Three\n\n"
    "Visit [the guide](https://example.com/guide) and run `make test` with a footnote[^1].\n\n"
    "![Diagram](https://example.com/fig.png)\n\n"
    "```python\n"
    "def hello():\n"
    "    return 42\n"
    "```\n\n"
    "[^1]: Markdown footnote explanation.\n"
)

_SYNTHETIC_TXT = (
    "CHAPTER ONE\n\n"
    "Ordinary body paragraph with a link https://example.com/guide and footnote [1].\n\n"
    "    def hello():\n"
    "        return 42\n\n"
    "[1] Plain text footnote explanation.\n"
)


# ---------------------------------------------------------------------------
# 1. DOCX identity roundtrip (build_roundtrip_docx)
# ---------------------------------------------------------------------------

def test_docx_identity_preserves_paragraphs_headings_images_and_footnote_part():
    source = _synthetic_docx(include_hyperlink=False, include_footnote=True)
    state = _identity_state("sample.docx", source)
    out_stream, _report = build_roundtrip_docx(state, source)
    out_bytes = out_stream.getvalue()

    reopened = Document(io.BytesIO(out_bytes))
    styled = [(p.style.name, p.text) for p in reopened.paragraphs]
    assert ("Heading 1", "Main Title") in styled
    assert ("Heading 2", "Section Alpha") in styled
    assert ("Heading 3", "Subsection Beta") in styled
    assert ("Normal", "Ordinary body paragraph with a footnote marker.") in styled

    with zipfile.ZipFile(io.BytesIO(out_bytes)) as zf:
        names = zf.namelist()
        assert any(name.startswith("word/media/") for name in names)
        assert "word/footnotes.xml" in names
        assert "DOCX footnote explanation." in zf.read("word/footnotes.xml").decode("utf-8")


def test_docx_identity_preserves_hyperlinks():
    source = _synthetic_docx(include_hyperlink=True, include_footnote=False)
    state = _identity_state("sample_link.docx", source)
    out_stream, _report = build_roundtrip_docx(state, source)
    with zipfile.ZipFile(io.BytesIO(out_stream.getvalue())) as zf:
        doc_xml = zf.read("word/document.xml").decode("utf-8")
        rels_xml = zf.read("word/_rels/document.xml.rels").decode("utf-8")
    assert "<w:hyperlink" in doc_xml
    assert "https://example.com/guide" in rels_xml


def test_docx_identity_preserves_body_footnote_reference():
    source = _synthetic_docx(include_hyperlink=False, include_footnote=True)
    state = _identity_state("sample_fn.docx", source)
    out_stream, _report = build_roundtrip_docx(state, source)
    with zipfile.ZipFile(io.BytesIO(out_stream.getvalue())) as zf:
        doc_xml = zf.read("word/document.xml").decode("utf-8")
    assert "footnoteReference" in doc_xml


def test_docx_identity_preserves_multiline_code_breaks_and_indentation():
    source = _synthetic_docx(include_hyperlink=False, include_footnote=False)
    state = _identity_state("sample_code.docx", source)
    assert state["extraction_report"].get("docx_preserve_line_breaks") is True
    out_stream, _report = build_roundtrip_docx(state, source)
    reopened = Document(io.BytesIO(out_stream.getvalue()))
    assert any(p.text == "def hello():\n    return 42" for p in reopened.paragraphs)


def test_docx_translated_line_breaks_aligned_mismatched_and_legacy_compat():
    """AG-18: aligned <w:br/> maps line-by-line, mismatched uses target's own breaks, legacy unchanged."""
    doc = Document()
    p_aligned = doc.add_paragraph()
    r1 = p_aligned.add_run("First line")
    r1.bold = True
    r1.add_break()
    r2 = p_aligned.add_run("    Second line")
    r2.italic = True

    doc.add_paragraph("Alpha line\nBeta line")
    p_unchanged = doc.add_paragraph("def keep_me():\n    return 1")
    for run in p_unchanged.runs:
        run.font.name = "Courier New"

    buf = io.BytesIO()
    doc.save(buf)
    source = buf.getvalue()

    state = _identity_state("breaks.docx", source, mode="paragraph")
    # 1. Matching break count -> line-by-line with original per-line rPr preserved.
    state["pairs"][0]["target"] = "第一行\n    第二行"
    # 2. Mismatched break count -> no guessing, write target's own breaks (0 breaks here).
    state["pairs"][1]["target"] = "合并为一行。"
    # 3. Unchanged paragraph stays verbatim with original font/breaks/indent.

    out_stream, _report = build_roundtrip_docx(state, source)
    reopened = Document(io.BytesIO(out_stream.getvalue()))
    assert reopened.paragraphs[0].text == "第一行\n    第二行"
    assert any(r.bold and "第一行" in r.text for r in reopened.paragraphs[0].runs)
    assert any(r.italic and "    第二行" in r.text for r in reopened.paragraphs[0].runs)
    assert reopened.paragraphs[1].text == "合并为一行。"
    assert reopened.paragraphs[2].text == "def keep_me():\n    return 1"
    assert any(r.font.name == "Courier New" for r in reopened.paragraphs[2].runs)

    # 4. Legacy task (extraction_report without docx_preserve_line_breaks) keeps exact old splitting.
    from folith.docx_roundtrip import extract_docx_paragraphs

    legacy_paras = extract_docx_paragraphs(Document(io.BytesIO(source)), preserve_line_breaks=False)
    assert legacy_paras == [
        "First line",
        "Second line",
        "Alpha line",
        "Beta line",
        "def keep_me():",
        "return 1",
    ]
    legacy_state = core.new_job_state("breaks.docx")
    legacy_state["extraction_report"] = {"version": 1, "format": "docx"}
    legacy_state["source_paras"] = legacy_paras
    legacy_units, _ = core._apply_source_segmentation(legacy_state, legacy_paras, mode="paragraph")
    assert legacy_units == legacy_paras
    legacy_state.update(
        paras=legacy_units,
        target_lang="English",
        p1_done=True,
        p2_done=True,
        pairs=[{"source": u, "target": u, "reviewed": True} for u in legacy_units],
    )
    legacy_out, _ = build_roundtrip_docx(legacy_state, source)
    assert Document(io.BytesIO(legacy_out.getvalue())) is not None


def test_docx_partial_leading_bold_and_italic_do_not_bleed_into_whole_paragraph():
    """Director review #1: partial leading bold/italic must not turn whole translated paragraph bold/italic."""
    doc = Document()
    p0 = doc.add_paragraph()
    r0a = p0.add_run("Note:")
    r0a.bold = True
    r0a.font.name = "Courier New"
    r0b = p0.add_run(" the server must be restarted.")
    r0b.font.name = "Courier New"

    p1 = doc.add_paragraph()
    r1a = p1.add_run("Hamlet")
    r1a.italic = True
    p1.add_run(" is a tragedy.")

    p2 = doc.add_paragraph()
    r2a = p2.add_run("Entire line bold.")
    r2a.bold = True

    buf = io.BytesIO()
    doc.save(buf)
    source = buf.getvalue()

    for mode in ("paragraph", "sentence"):
        raw, _w, rep = core.extract_document_paragraphs_with_report("styles.docx", source)
        state = core.new_job_state("styles.docx")
        state["extraction_report"] = rep
        state["source_paras"] = raw
        units, _ = core._apply_source_segmentation(state, raw, mode=mode)
        targets = ["注意：必须重启服务器。", "《哈姆雷特》是一部悲剧。", "整行加粗。"]
        assert len(units) == 3
        state.update(
            paras=units,
            target_lang="简体中文",
            p1_done=True,
            p2_done=True,
            pairs=[{"source": u, "target": t, "reviewed": True} for u, t in zip(units, targets)],
        )
        out_stream, _ = build_roundtrip_docx(state, source)
        reopened = Document(io.BytesIO(out_stream.getvalue()))

        assert reopened.paragraphs[0].text == "注意：必须重启服务器。"
        assert all(not r.bold for r in reopened.paragraphs[0].runs if r.text)
        assert any(r.font.name == "Courier New" for r in reopened.paragraphs[0].runs if r.text)

        assert reopened.paragraphs[1].text == "《哈姆雷特》是一部悲剧。"
        assert all(not r.italic for r in reopened.paragraphs[1].runs if r.text)

        assert reopened.paragraphs[2].text == "整行加粗。"
        assert all(r.bold for r in reopened.paragraphs[2].runs if r.text)


def test_docx_double_br_blank_line_splits_on_import_and_restores_exact_breaks():
    """Director review #2: 2+ consecutive <w:br/> split into separate paragraphs and restore exact break count."""
    doc = Document()
    doc.add_paragraph("First paragraph.\n\nSecond paragraph.")
    doc.add_paragraph("Alpha block.\n\n\nBeta block.")
    doc.add_paragraph("Single line one\nSingle line two")
    buf = io.BytesIO()
    doc.save(buf)
    source = buf.getvalue()

    raw, _w, rep = core.extract_document_paragraphs_with_report("double_br.docx", source)
    assert raw == [
        "First paragraph.",
        "Second paragraph.",
        "Alpha block.",
        "Beta block.",
        "Single line one\nSingle line two",
    ]

    for mode in ("paragraph", "sentence"):
        state = core.new_job_state("double_br.docx")
        state["extraction_report"] = rep
        state["source_paras"] = raw
        units, _ = core._apply_source_segmentation(state, raw, mode=mode)
        mapping = {
            "First paragraph.": "第一段。",
            "Second paragraph.": "第二段。",
            "Alpha block.": "甲块。",
            "Beta block.": "乙块。",
            "Single line one\nSingle line two": "单换行一\n单换行二",
        }
        state.update(
            paras=units,
            target_lang="简体中文",
            p1_done=True,
            p2_done=True,
            pairs=[{"source": u, "target": mapping[u], "reviewed": True} for u in units],
        )
        out_stream, _ = build_roundtrip_docx(state, source)
        reopened = Document(io.BytesIO(out_stream.getvalue()))
        assert reopened.paragraphs[0].text == "第一段。\n\n第二段。"
        assert reopened.paragraphs[1].text == "甲块。\n\n\n乙块。"
        assert reopened.paragraphs[2].text == "单换行一\n单换行二"


def test_docx_sentence_split_at_newline_restores_br_on_writeback():
    """Director review #3: sentence boundary right at a newline puts back <w:br/> from segmentation separators."""
    doc = Document()
    doc.add_paragraph("Line one ends here.\nLine two ends here.")
    buf = io.BytesIO()
    doc.save(buf)
    source = buf.getvalue()

    raw, _w, rep = core.extract_document_paragraphs_with_report("sent_br.docx", source)
    assert raw == ["Line one ends here.\nLine two ends here."]

    state = core.new_job_state("sent_br.docx")
    state["extraction_report"] = rep
    state["source_paras"] = raw
    units, seg = core._apply_source_segmentation(state, raw, mode="sentence")
    assert units == ["Line one ends here.", "Line two ends here."]
    assert seg["paragraph_ranges"][0]["separators"] == ["\n"]

    state.update(
        paras=units,
        target_lang="简体中文",
        p1_done=True,
        p2_done=True,
        pairs=[
            {"source": units[0], "target": "第一行到此结束。", "reviewed": True},
            {"source": units[1], "target": "第二行到此结束。", "reviewed": True},
        ],
    )
    out_stream, _ = build_roundtrip_docx(state, source)
    reopened = Document(io.BytesIO(out_stream.getvalue()))
    assert reopened.paragraphs[0].text == "第一行到此结束。\n第二行到此结束。"


# ---------------------------------------------------------------------------
# 2. EPUB identity roundtrip (build_translation_epub)
# ---------------------------------------------------------------------------

def test_epub_identity_preserves_paragraphs_headings_footnotes_images_and_code():
    source = _synthetic_epub()
    state = _identity_state("book.epub", source)
    out_bytes, _report = build_translation_epub(state, source)

    with zipfile.ZipFile(io.BytesIO(out_bytes)) as zf:
        names = set(zf.namelist())
        assert "EPUB/images/image-0001.png" in names
        ch1 = ET.fromstring(zf.read("EPUB/chapter-0001.xhtml"))
        ch2 = ET.fromstring(zf.read("EPUB/chapter-0002.xhtml"))

    # Heading hierarchy h1 -> h2 -> h3 preserved
    headings_ch1 = [
        (el.tag.replace(XHTML, ""), "".join(el.itertext()).strip())
        for el in ch1.iter()
        if el.tag in {f"{XHTML}h1", f"{XHTML}h2", f"{XHTML}h3"}
    ]
    assert headings_ch1 == [
        ("h1", "Chapter One"),
        ("h2", "Section Alpha"),
        ("h3", "Subsection Beta"),
    ]
    assert ["".join(el.itertext()).strip() for el in ch2.iter(f"{XHTML}h1")] == ["Chapter Two"]

    # Body paragraph text and footnote link + aside preserved
    body_paras = ["".join(el.itertext()).strip() for el in ch1.iter(f"{XHTML}p")]
    assert "Visit the guide and see Chapter Two1." in body_paras
    assert "EPUB footnote explanation." in body_paras
    noterefs = [a for a in ch1.iter(f"{XHTML}a") if a.get("class") == "noteref"]
    assert len(noterefs) == 1
    assert any(aside.get("class") == "footnote" for aside in ch1.iter(f"{XHTML}aside"))

    # Image element and verbatim code block preserved
    imgs = list(ch1.iter(f"{XHTML}img"))
    assert len(imgs) == 1 and imgs[0].get("src") == "images/image-0001.png"
    pres = ["".join(pre.itertext()) for pre in ch1.iter(f"{XHTML}pre")]
    assert pres == ["def hello():\n    return 42"]


def test_epub_identity_reimport_keeps_code_block_out_of_translatable_paragraphs():
    source = _synthetic_epub()
    state = _identity_state("book.epub", source)
    out_bytes, _report = build_translation_epub(state, source)
    re_raw, _w, re_rep = core.extract_document_paragraphs_with_report("book.epub", out_bytes)
    assert re_raw == state["source_paras"]
    assert [b["text"] for b in re_rep.get("verbatim_blocks") or []] == [
        "def hello():\n    return 42"
    ]
    assert [b["kind"] for b in re_rep.get("verbatim_blocks") or []] == ["code"]


def test_epub_identity_preserves_inline_hyperlinks():
    source = _synthetic_epub()
    state = _identity_state("book.epub", source)
    out_bytes, report = build_translation_epub(state, source)
    with zipfile.ZipFile(io.BytesIO(out_bytes)) as zf:
        ch1 = ET.fromstring(zf.read("EPUB/chapter-0001.xhtml"))
    hrefs = {str(a.get("href") or "") for a in ch1.iter(f"{XHTML}a")}
    assert "https://example.com/guide" in hrefs
    assert any(h.startswith("chapter-0002.xhtml#") for h in hrefs)
    assert report["inline_link_in_place_count"] == 2
    assert report["inline_link_inferred_count"] == 0
    assert report["unmapped_link_count"] == 0


def test_epub_translated_inline_hyperlinks_use_end_arrow_without_leaking_source_text():
    import re
    from epub_export_test import synthetic_epub
    from folith import delivery_notes
    from folith.qt import delivery_notes as qt_delivery_notes
    from folith.qt import i18n

    source = _synthetic_epub()
    state = _identity_state("book.epub", source)
    # Translate the body paragraph containing external + cross-chapter + footnote links
    # into Chinese so neither "the guide" nor "Chapter Two" appears verbatim.
    for pair in state["pairs"]:
        if "Visit the guide" in pair["source"]:
            pair["target"] = "请访问指南并查看第二章。"
        elif pair["source"] == "Chapter Two":
            pair["target"] = "第二章"

    out_bytes, report = build_translation_epub(state, source)
    with zipfile.ZipFile(io.BytesIO(out_bytes)) as zf:
        ch1 = ET.fromstring(zf.read("EPUB/chapter-0001.xhtml"))
        ch2 = ET.fromstring(zf.read("EPUB/chapter-0002.xhtml"))
    body_p = next(p for p in ch1.iter(f"{XHTML}p") if "请访问指南并查看第二章。" in "".join(p.itertext()))
    full_text = "".join(body_p.itertext())
    assert "the guide" not in full_text
    assert "Chapter Two" not in full_text

    appended_links = [
        a for a in body_p.iter(f"{XHTML}a")
        if "inline-link-appended" in str(a.get("class") or "").split()
    ]
    assert len(appended_links) == 2
    assert [a.text for a in appended_links] == ["↗", "↗"]
    assert appended_links[0].get("href") == "https://example.com/guide"
    assert appended_links[0].get("title") == "the guide"
    assert str(appended_links[1].get("href") or "").startswith("chapter-0002.xhtml#unit-")
    assert appended_links[1].get("title") == "Chapter Two"
    target_id = str(appended_links[1].get("href")).split("#", 1)[1]
    assert any(el.get("id") == target_id for el in ch2.iter())

    assert report["inline_link_count"] == 2
    assert report["inline_link_in_place_count"] == 0
    assert report["inline_link_inferred_count"] == 2
    assert len(report["inline_links_inferred"]) == 2
    assert report["inline_links_inferred"][0]["placement"] == "paragraph_end_inferred"

    # Whole-paragraph external link wraps the whole translated paragraph without ↗,
    # while single-char / non-word-boundary Latin matches fall back to ↗.
    edge_source = synthetic_epub(
        [{
            "href": "ch1.xhtml",
            "body": (
                '<p><a href="https://example.com/home">Homepage</a></p>'
                '<p>See <a href="https://example.com/a">a</a> and '
                '<a href="https://example.com/g">guide</a> here.</p>'
            ),
        }],
        title="Link Edge Cases",
    )
    edge_state = _identity_state("edge.epub", edge_source)
    edge_state["pairs"][0]["target"] = "主页"
    edge_state["pairs"][1]["target"] = "See alpha and guidelines here."
    edge_bytes, edge_rep = build_translation_epub(edge_state, edge_source)
    with zipfile.ZipFile(io.BytesIO(edge_bytes)) as zf:
        ech1 = ET.fromstring(zf.read("EPUB/chapter-0001.xhtml"))
    paras = list(ech1.iter(f"{XHTML}p"))
    p0_links = list(paras[0].iter(f"{XHTML}a"))
    assert len(p0_links) == 1
    assert p0_links[0].get("href") == "https://example.com/home"
    assert "".join(p0_links[0].itertext()) == "主页"
    assert "Homepage" not in "".join(paras[0].itertext())
    p1_appended = [
        a for a in paras[1].iter(f"{XHTML}a")
        if "inline-link-appended" in str(a.get("class") or "").split()
    ]
    assert [a.get("href") for a in p1_appended] == [
        "https://example.com/a",
        "https://example.com/g",
    ]
    assert edge_rep["inline_link_inferred_count"] == 2

    # Structured delivery note localized across all 7 languages (including i18n.tr_dynamic).
    note = delivery_notes.note(delivery_notes.EPUB_INFERRED_LINKS, count=2)
    prev_lang = i18n.language()
    try:
        i18n.set_language("zh-CN")
        assert qt_delivery_notes.render_notes([note]) == [
            "EPUB：有 2 处正文链接的位置是推定的，已放在段末，请核对。"
        ]
        cjk_re = re.compile(r"[\u4e00-\u9fff]")
        for loc in ("en", "es", "ru", "ar", "fr", "de"):
            i18n.set_language(loc)
            rendered = qt_delivery_notes.render_notes([note])
            assert len(rendered) == 1
            assert not cjk_re.search(rendered[0]), f"CJK leaked in {loc}: {rendered[0]!r}"
            assert "2" in rendered[0]
            dyn = i18n.tr_dynamic(
                "EPUB：有 {v0} 处正文链接的位置是推定的，已放在段末，请核对。"
            )
            assert not cjk_re.search(dyn), f"tr_dynamic CJK leaked in {loc}: {dyn!r}"
    finally:
        i18n.set_language(prev_lang)


def test_epub_identity_preserves_image_alt_and_image_code_order():
    source = _synthetic_epub()
    state = _identity_state("book.epub", source)
    out_bytes, _report = build_translation_epub(state, source)
    with zipfile.ZipFile(io.BytesIO(out_bytes)) as zf:
        ch1_xml = zf.read("EPUB/chapter-0001.xhtml").decode("utf-8")
        ch1 = ET.fromstring(ch1_xml)
    imgs = list(ch1.iter(f"{XHTML}img"))
    assert imgs[0].get("alt") == "Diagram"
    assert ch1_xml.index("<figure>") < ch1_xml.index("<pre ")


def test_epub_preserves_code_before_image_order_and_special_alt_text():
    from epub_export_test import synthetic_epub

    source = synthetic_epub(
        [
            {
                "href": "ch1.xhtml",
                "body": (
                    "<h1>Code First</h1>"
                    "<p>Intro paragraph.</p>"
                    '<pre><code class="language-python">x = 1</code></pre>'
                    '<p><img src="images/a.png" alt="Flow &amp; &quot;State&quot; &lt;1&gt;"/></p>'
                    '<pre><code class="language-python">y = 2</code></pre>'
                    '<p><img src="images/b.png"/></p>'
                ),
            },
        ],
        images={"images/a.png": _synthetic_png((0.1, 0.2, 0.3)), "images/b.png": _synthetic_png((0.7, 0.2, 0.1))},
        title="Order Book",
    )
    state = _identity_state("order.epub", source)
    out_bytes, _report = build_translation_epub(state, source)
    with zipfile.ZipFile(io.BytesIO(out_bytes)) as zf:
        ch1_xml = zf.read("EPUB/chapter-0001.xhtml").decode("utf-8")
        ch1 = ET.fromstring(ch1_xml)
    imgs = list(ch1.iter(f"{XHTML}img"))
    assert imgs[0].get("alt") == 'Flow & "State" <1>'
    assert imgs[1].get("alt") == "Original illustration 2"
    p1 = ch1_xml.index("x = 1")
    f1 = ch1_xml.index("images/image-0001.png")
    p2 = ch1_xml.index("y = 2")
    f2 = ch1_xml.index("images/image-0002.png")
    assert p1 < f1 < p2 < f2
    re_raw, _w, re_rep = core.extract_document_paragraphs_with_report("order.epub", out_bytes)
    assert re_raw == state["source_paras"]
    assert [b["text"] for b in re_rep.get("verbatim_blocks") or []] == ["x = 1", "y = 2"]


# ---------------------------------------------------------------------------
# 3. Markdown identity roundtrip (build_translation_markdown)
# ---------------------------------------------------------------------------

def test_markdown_identity_preserves_paragraphs_headings_links_images_and_code():
    source = _SYNTHETIC_MARKDOWN.encode("utf-8")
    state = _identity_state("doc.md", source, mode="paragraph")
    out_bytes, report = build_translation_markdown(state, source)
    out_text = out_bytes.decode("utf-8")

    # Heading hierarchy H1/H2/H3 preserved
    tokens = MarkdownIt("commonmark").enable("table").parse(out_text)
    heading_tags = [tok.tag for tok in tokens if tok.type == "heading_open"]
    assert heading_tags == ["h1", "h2", "h3"]

    # Links, images, inline code, fenced code block preserved
    assert "[the guide](https://example.com/guide)" in out_text
    assert "`make test`" in out_text
    assert "![Diagram](https://example.com/fig.png)" in out_text
    assert "```python\ndef hello():\n    return 42\n```" in out_text

    # Re-opening exported Markdown recovers identical paragraphs
    re_raw, _w, _rep = core.extract_document_paragraphs_with_report("doc.md", out_bytes)
    assert re_raw == state["source_paras"]
    assert report["untranslated_paragraph_count"] == 0


def test_markdown_identity_preserves_footnote_syntax_unescaped():
    source = _SYNTHETIC_MARKDOWN.encode("utf-8")
    state = _identity_state("doc.md", source, mode="paragraph")
    out_bytes, _report = build_translation_markdown(state, source)
    out_text = out_bytes.decode("utf-8")
    assert "with a footnote[^1]." in out_text
    assert "\n[^1]: Markdown footnote explanation.\n" in out_text


# ---------------------------------------------------------------------------
# 4. TXT identity roundtrip (DOCX & EPUB delivery from .txt source)
# ---------------------------------------------------------------------------

def test_txt_identity_preserves_paragraphs_url_and_footnote_text_across_exports():
    source = _SYNTHETIC_TXT.encode("utf-8")
    state = _identity_state("notes.txt", source, mode="paragraph")

    # Export to plain DOCX (default TXT delivery) and re-open
    docx_stream = core.translations_to_word(state["pairs"], target_lang="English")
    reopened_docx = Document(docx_stream)
    docx_texts = [p.text for p in reopened_docx.paragraphs]
    for para in state["source_paras"]:
        assert para in docx_texts

    # Export to EPUB and re-open via importer
    epub_bytes, _report = build_translation_epub(state, source)
    re_raw, _w, _rep = core.extract_document_paragraphs_with_report("notes.txt.epub", epub_bytes)
    # Note: <br/> inside EPUB <p> collapses to whitespace on re-extraction for code block;
    # ordinary paragraphs, URL, and footnote text round-trip verbatim.
    assert "CHAPTER ONE" in re_raw
    assert "Ordinary body paragraph with a link https://example.com/guide and footnote [1]." in re_raw
    assert "[1] Plain text footnote explanation." in re_raw


def test_txt_identity_preserves_indented_code_block_leading_spaces():
    source = _SYNTHETIC_TXT.encode("utf-8")
    state = _identity_state("notes.txt", source, mode="paragraph")
    assert state["extraction_report"].get("txt_preserve_indent") is True
    docx_stream = core.translations_to_word(state["pairs"], target_lang="English")
    reopened_docx = Document(docx_stream)
    docx_texts = [p.text for p in reopened_docx.paragraphs]
    assert "    def hello():\n        return 42" in docx_texts

    # Sentence mode also preserves indented multi-line TXT code blocks verbatim.
    sent_state = _identity_state("notes.txt", source, mode="sentence")
    assert "    def hello():\n        return 42" in sent_state["paras"]

    # Legacy TXT task (extraction_report without txt_preserve_indent) keeps exact
    # legacy segmentation and re-parsing without shifting paragraphs.
    from folith.text_import import extract_text_source

    legacy_paras, _u, legacy_facts = extract_text_source(
        "notes.txt", source, preserve_txt_indent=False,
    )
    assert "txt_preserve_indent" not in legacy_facts
    assert "def hello():\n        return 42" in legacy_paras
    legacy_state = core.new_job_state("notes.txt")
    legacy_state["extraction_report"] = {"version": 1, "format": "txt"}
    legacy_state["source_paras"] = legacy_paras
    legacy_units, _ = core._apply_source_segmentation(legacy_state, legacy_paras, mode="paragraph")
    assert legacy_units == legacy_paras
    legacy_state.update(
        paras=legacy_units,
        target_lang="English",
        p1_done=True,
        p2_done=True,
        pairs=[{"source": u, "target": u, "reviewed": True} for u in legacy_units],
    )
    legacy_epub, _rep = build_translation_epub(legacy_state, source)
    assert legacy_epub
