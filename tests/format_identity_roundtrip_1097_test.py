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
import pytest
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


@pytest.mark.xfail(
    strict=True,
    reason=(
        "core.py:2412-2416 extracts plain p.text without <link id=...> tags, so "
        "folith/docx_roundtrip.py:738-785 validate_target_tags raises TagQAError "
        "on target == source when a DOCX paragraph contains <w:hyperlink>."
    ),
)
def test_docx_identity_preserves_hyperlinks():
    source = _synthetic_docx(include_hyperlink=True, include_footnote=False)
    state = _identity_state("sample_link.docx", source)
    out_stream, _report = build_roundtrip_docx(state, source)
    with zipfile.ZipFile(io.BytesIO(out_stream.getvalue())) as zf:
        doc_xml = zf.read("word/document.xml").decode("utf-8")
        rels_xml = zf.read("word/_rels/document.xml.rels").decode("utf-8")
    assert "<w:hyperlink" in doc_xml
    assert "https://example.com/guide" in rels_xml


@pytest.mark.xfail(
    strict=True,
    reason=(
        "folith/docx_roundtrip.py:908-932 drops <w:footnoteReference> runs during "
        "paragraph rewrite when target text lacks explicit <ref id=.../> markup "
        "(plain extraction in core.py:2412-2416 strips footnote reference tags)."
    ),
)
def test_docx_identity_preserves_body_footnote_reference():
    source = _synthetic_docx(include_hyperlink=False, include_footnote=True)
    state = _identity_state("sample_fn.docx", source)
    out_stream, _report = build_roundtrip_docx(state, source)
    with zipfile.ZipFile(io.BytesIO(out_stream.getvalue())) as zf:
        doc_xml = zf.read("word/document.xml").decode("utf-8")
    assert "footnoteReference" in doc_xml


@pytest.mark.xfail(
    strict=True,
    reason=(
        "core.py:2413 and folith/docx_roundtrip.py:952 split <w:br/> on \\n+ and "
        "strip leading spaces, collapsing multi-line indented code paragraphs into "
        "one space-joined line on write-back."
    ),
)
def test_docx_identity_preserves_multiline_code_breaks_and_indentation():
    source = _synthetic_docx(include_hyperlink=False, include_footnote=False)
    state = _identity_state("sample_code.docx", source)
    out_stream, _report = build_roundtrip_docx(state, source)
    reopened = Document(io.BytesIO(out_stream.getvalue()))
    assert any(p.text == "def hello():\n    return 42" for p in reopened.paragraphs)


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


@pytest.mark.xfail(
    strict=True,
    reason=(
        "folith/epub.py:749-765 (_paragraph_href) and 2063-2077 only preserve "
        "whole-paragraph TOC links and footnote noterefs; inline external and "
        "internal <a href=...> links inside prose paragraphs are dropped."
    ),
)
def test_epub_identity_preserves_inline_hyperlinks():
    source = _synthetic_epub()
    state = _identity_state("book.epub", source)
    out_bytes, _report = build_translation_epub(state, source)
    with zipfile.ZipFile(io.BytesIO(out_bytes)) as zf:
        ch1 = ET.fromstring(zf.read("EPUB/chapter-0001.xhtml"))
    hrefs = {str(a.get("href") or "") for a in ch1.iter(f"{XHTML}a")}
    assert "https://example.com/guide" in hrefs
    assert any(h.startswith("chapter-0002.xhtml#") for h in hrefs)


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


@pytest.mark.xfail(
    strict=True,
    reason=(
        "folith/text_import.py:668 calls part.strip() on each blank-line-delimited "
        "TXT block, stripping the first line's leading indentation from indented "
        "code blocks ('    def hello():' -> 'def hello():') while leaving later "
        "lines indented."
    ),
)
def test_txt_identity_preserves_indented_code_block_leading_spaces():
    source = _SYNTHETIC_TXT.encode("utf-8")
    state = _identity_state("notes.txt", source, mode="paragraph")
    docx_stream = core.translations_to_word(state["pairs"], target_lang="English")
    reopened_docx = Document(docx_stream)
    docx_texts = [p.text for p in reopened_docx.paragraphs]
    assert "    def hello():\n        return 42" in docx_texts
