"""Tests for folith/fidelity.py read-only structural fidelity checker (#1097)."""
from __future__ import annotations

import copy
import io
import json
import re
import zipfile

from docx import Document

import core
from folith.docx_roundtrip import build_roundtrip_docx
from folith.epub import build_translation_epub
from folith.fidelity import STRUCTURE_KINDS, inspect_delivery_fidelity
from folith.markdown_export import build_translation_markdown
from format_identity_roundtrip_1097_test import (
    _SYNTHETIC_MARKDOWN,
    _SYNTHETIC_TXT,
    _identity_state,
    _synthetic_docx,
    _synthetic_epub,
    _synthetic_png,
)

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _assert_clean_schema(result: dict, *, forbidden_snippets: tuple[str, ...] = ()) -> None:
    dumped = json.dumps(result, ensure_ascii=False)
    assert not _CJK_RE.search(dumped), f"CJK found in fidelity output: {dumped}"
    assert "/Users/" not in dumped and "C:\\" not in dumped
    for snippet in forbidden_snippets:
        assert snippet not in dumped, f"Body text leaked into fidelity output: {snippet!r}"


def test_identity_samples_all_four_formats_report_preserved():
    # 1. DOCX identity (with link, footnote, image, headings, code block)
    docx_src = _synthetic_docx(include_hyperlink=True, include_footnote=True)
    docx_state = _identity_state("book.docx", docx_src)
    docx_before = copy.deepcopy(docx_state)
    docx_out, docx_rep = build_roundtrip_docx(docx_state, docx_src)
    res_docx = inspect_delivery_fidelity(
        docx_state, docx_src, docx_out.getvalue(),
        source_filename="book.docx", exported_filename="original_format.docx",
        exporter_report=docx_rep,
    )
    assert docx_state == docx_before  # strictly read-only
    assert res_docx["checked"] is True
    assert res_docx["ok"] is True
    assert res_docx["status"] == "checked"
    assert [r["kind"] for r in res_docx["rows"]] == list(STRUCTURE_KINDS)
    assert all(r["status"] == "preserved" for r in res_docx["rows"]), res_docx["rows"]
    by_kind = {r["kind"]: r for r in res_docx["rows"]}
    assert by_kind["heading"]["source_count"] == 3
    assert by_kind["link"]["source_count"] == 1
    assert by_kind["footnote"]["source_count"] == 1
    assert by_kind["image"]["source_count"] == 1
    assert by_kind["code_block"]["source_count"] == 1
    assert by_kind["line_break"]["source_count"] == 1
    _assert_clean_schema(res_docx, forbidden_snippets=("Main Title", "the guide", "def hello"))

    # 2. EPUB identity
    epub_src = _synthetic_epub()
    epub_state = _identity_state("book.epub", epub_src)
    epub_out, epub_rep = build_translation_epub(epub_state, epub_src)
    res_epub = inspect_delivery_fidelity(
        epub_state, epub_src, epub_out,
        source_filename="book.epub", exported_filename="translation.epub",
        exporter_report=epub_rep,
    )
    assert res_epub["checked"] is True
    assert res_epub["ok"] is True
    assert all(r["status"] == "preserved" for r in res_epub["rows"]), res_epub["rows"]
    ep_kind = {r["kind"]: r for r in res_epub["rows"]}
    assert ep_kind["heading"]["source_count"] == 4
    assert ep_kind["link"]["source_count"] == 2
    assert ep_kind["footnote"]["source_count"] == 1
    assert ep_kind["image"]["source_count"] == 1
    assert ep_kind["code_block"]["source_count"] == 1
    _assert_clean_schema(res_epub, forbidden_snippets=("Chapter One", "def hello"))

    # 3. Markdown identity
    md_src = _SYNTHETIC_MARKDOWN.encode("utf-8")
    md_state = _identity_state("doc.md", md_src, mode="paragraph")
    md_out, md_rep = build_translation_markdown(md_state, md_src)
    res_md = inspect_delivery_fidelity(
        md_state, md_src, md_out,
        source_filename="doc.md", exported_filename="translation.md",
        exporter_report=md_rep,
    )
    assert res_md["checked"] is True
    assert res_md["ok"] is True
    assert all(r["status"] == "preserved" for r in res_md["rows"]), res_md["rows"]
    md_kind = {r["kind"]: r for r in res_md["rows"]}
    assert md_kind["heading"]["source_count"] == 3
    assert md_kind["link"]["source_count"] == 1
    assert md_kind["image"]["source_count"] == 1
    assert md_kind["code_block"]["source_count"] == 1
    assert md_kind["footnote"]["source_count"] == 1
    _assert_clean_schema(res_md, forbidden_snippets=("Heading One", "def hello"))

    # 4. TXT identity (exported to translation.docx)
    txt_src = _SYNTHETIC_TXT.encode("utf-8")
    txt_state = _identity_state("notes.txt", txt_src, mode="paragraph")
    txt_docx = core.translations_to_word(txt_state["pairs"], target_lang="English").getvalue()
    res_txt = inspect_delivery_fidelity(
        txt_state, txt_src, txt_docx,
        source_filename="notes.txt", exported_filename="translation.docx",
    )
    assert res_txt["checked"] is True
    assert res_txt["ok"] is True
    assert all(r["status"] == "preserved" for r in res_txt["rows"]), res_txt["rows"]
    txt_kind = {r["kind"]: r for r in res_txt["rows"]}
    assert txt_kind["link"]["source_count"] == 1
    assert txt_kind["footnote"]["source_count"] == 1
    assert txt_kind["code_block"]["source_count"] == 1
    _assert_clean_schema(res_txt, forbidden_snippets=("CHAPTER ONE", "def hello"))


def _tamper_zip_entry(zip_bytes: bytes, entry_name: str, transform) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zin, zipfile.ZipFile(out, "w") as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == entry_name:
                data = transform(data)
            zout.writestr(item, data)
    return out.getvalue()


def test_tampered_artifacts_are_caught_even_if_exporter_report_lies():
    # 1. DOCX: delete hyperlink AND footnoteReference from word/document.xml
    docx_src = _synthetic_docx(include_hyperlink=True, include_footnote=True)
    docx_state = _identity_state("book.docx", docx_src)
    docx_out, docx_rep = build_roundtrip_docx(docx_state, docx_src)
    broken_docx = _tamper_zip_entry(
        docx_out.getvalue(),
        "word/document.xml",
        lambda b: re.sub(rb"<w:hyperlink\b[^>]*>.*?</w:hyperlink>", b"", b, flags=re.S),
    )
    broken_docx = _tamper_zip_entry(
        broken_docx,
        "word/document.xml",
        lambda b: re.sub(rb"<w:footnoteReference\b[^/]*/>", b"", b),
    )
    res_docx = inspect_delivery_fidelity(
        docx_state, docx_src, broken_docx,
        source_filename="book.docx", exported_filename="original_format.docx",
        exporter_report=docx_rep,
    )
    assert res_docx["ok"] is False
    by_k = {r["kind"]: r for r in res_docx["rows"]}
    assert by_k["link"]["exported_count"] == 0 and by_k["link"]["status"] == "pending"
    assert by_k["footnote"]["exported_count"] == 0 and by_k["footnote"]["status"] == "pending"

    # 2. EPUB: delete <img> and <pre><code> while exporter_report still claims image_reference_count=1
    epub_src = _synthetic_epub()
    epub_state = _identity_state("book.epub", epub_src)
    epub_out, epub_rep = build_translation_epub(epub_state, epub_src)
    broken_epub = _tamper_zip_entry(
        epub_out,
        "EPUB/chapter-0001.xhtml",
        lambda b: re.sub(rb"<figure>.*?</figure>", b"", re.sub(rb"<pre\b[^>]*>.*?</pre>", b"", b, flags=re.S), flags=re.S),
    )
    res_epub = inspect_delivery_fidelity(
        epub_state, epub_src, broken_epub,
        source_filename="book.epub", exported_filename="translation.epub",
        exporter_report=epub_rep,
    )
    assert res_epub["ok"] is False
    ep_k = {r["kind"]: r for r in res_epub["rows"]}
    assert ep_k["image"]["exported_count"] == 0 and ep_k["image"]["status"] == "pending"
    assert ep_k["image"]["report_mismatch"] is True
    assert ep_k["code_block"]["exported_count"] == 0 and ep_k["code_block"]["status"] == "pending"
    assert any(d["kind"] == "image" and d["reported_count"] == 1 and d["counted_count"] == 0 for d in res_epub["report_discrepancies"])

    # 3. Markdown: delete code block and image from exported .md while report still claims fenced_code_blocks=1
    md_src = _SYNTHETIC_MARKDOWN.encode("utf-8")
    md_state = _identity_state("doc.md", md_src, mode="paragraph")
    md_out, md_rep = build_translation_markdown(md_state, md_src)
    broken_md = re.sub(r"```python.*?```", "", md_out.decode("utf-8"), flags=re.S)
    broken_md = broken_md.replace("![Diagram](https://example.com/fig.png)", "")
    res_md = inspect_delivery_fidelity(
        md_state, md_src, broken_md.encode("utf-8"),
        source_filename="doc.md", exported_filename="translation.md",
        exporter_report=md_rep,
    )
    assert res_md["ok"] is False
    md_k = {r["kind"]: r for r in res_md["rows"]}
    assert md_k["code_block"]["exported_count"] == 0 and md_k["code_block"]["status"] == "pending"
    assert md_k["code_block"]["report_mismatch"] is True
    assert md_k["image"]["exported_count"] == 0 and md_k["image"]["status"] == "pending"

    # 4. TXT: delete link and indented code block from exported DOCX
    txt_src = _SYNTHETIC_TXT.encode("utf-8")
    txt_state = _identity_state("notes.txt", txt_src, mode="paragraph")
    doc = Document()
    doc.add_paragraph("CHAPTER ONE")
    doc.add_paragraph("Ordinary body paragraph without url or footnote.")
    buf = io.BytesIO()
    doc.save(buf)
    res_txt = inspect_delivery_fidelity(
        txt_state, txt_src, buf.getvalue(),
        source_filename="notes.txt", exported_filename="translation.docx",
    )
    assert res_txt["ok"] is False
    txt_k = {r["kind"]: r for r in res_txt["rows"]}
    assert txt_k["link"]["exported_count"] == 0 and txt_k["link"]["status"] == "pending"
    assert txt_k["footnote"]["exported_count"] == 0 and txt_k["footnote"]["status"] == "pending"
    assert txt_k["code_block"]["exported_count"] == 0 and txt_k["code_block"]["status"] == "pending"


def test_unsupported_format_missing_translation_and_empty_output_never_pass():
    # Unsupported format (XLIFF) -> not_checked, ok=False
    res_xliff = inspect_delivery_fidelity(
        {"filename": "strings.xliff", "pairs": [{"source": "A", "target": "甲"}]},
        b"<xliff/>",
        b"<xliff/>",
        source_filename="strings.xliff",
        exported_filename="strings.xliff",
    )
    assert res_xliff["status"] == "not_checked"
    assert res_xliff["checked"] is False
    assert res_xliff["ok"] is False
    _assert_clean_schema(res_xliff)

    # Exported artifact missing translated text -> never ok
    md_src = b"# Title\n\nBody text.\n"
    md_state = {
        "filename": "doc.md",
        "pairs": [
            {"source": "Title", "target": "标题"},
            {"source": "Body text.", "target": "正文内容。"},
        ],
    }
    res_untranslated = inspect_delivery_fidelity(
        md_state, md_src, md_src,
        source_filename="doc.md", exported_filename="translation.md",
    )
    assert res_untranslated["has_translated_content"] is False
    assert res_untranslated["ok"] is False
    assert res_untranslated["status"] == "missing_translation"

    # Empty output bytes -> missing_output, ok=False
    res_empty = inspect_delivery_fidelity(
        md_state, md_src, b"",
        source_filename="doc.md", exported_filename="translation.md",
    )
    assert res_empty["status"] == "missing_output"
    assert res_empty["ok"] is False


def test_locked_and_unsupported_row_classifications():
    # Markdown with image exported to EPUB -> image cannot be carried -> unsupported
    md_src = _SYNTHETIC_MARKDOWN.encode("utf-8")
    md_state = _identity_state("doc.md", md_src, mode="paragraph")
    epub_out, epub_rep = build_translation_epub(md_state, md_src)
    res_md_epub = inspect_delivery_fidelity(
        md_state, md_src, epub_out,
        source_filename="doc.md", exported_filename="translation.epub",
        exporter_report=epub_rep,
    )
    by_k = {r["kind"]: r for r in res_md_epub["rows"]}
    assert by_k["image"]["status"] == "unsupported"
    assert res_md_epub["ok"] is False
    _assert_clean_schema(res_md_epub)

    # Explicit locked structure kind -> locked status while still intact
    locked_state = copy.deepcopy(md_state)
    locked_state["locked_structure_kinds"] = ["code_block"]
    md_out, md_rep = build_translation_markdown(locked_state, md_src)
    res_locked = inspect_delivery_fidelity(
        locked_state, md_src, md_out,
        source_filename="doc.md", exported_filename="translation.md",
        exporter_report=md_rep,
    )
    lk = {r["kind"]: r for r in res_locked["rows"]}
    assert lk["code_block"]["status"] == "locked"
    assert res_locked["ok"] is True
    _assert_clean_schema(res_locked)


def _synthetic_docx_with_internal_bookmarks() -> bytes:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    doc = Document()
    doc.add_heading("Main Title", level=1)

    h_alpha = doc.add_heading("Section Alpha", level=2)
    bm1_start = OxmlElement("w:bookmarkStart")
    bm1_start.set(qn("w:id"), "10")
    bm1_start.set(qn("w:name"), "sec_alpha")
    bm1_end = OxmlElement("w:bookmarkEnd")
    bm1_end.set(qn("w:id"), "10")
    h_alpha._p.insert(0, bm1_start)
    h_alpha._p.append(bm1_end)

    h_beta = doc.add_heading("Subsection Beta", level=3)
    bm2_start = OxmlElement("w:bookmarkStart")
    bm2_start.set(qn("w:id"), "11")
    bm2_start.set(qn("w:name"), "sec_beta")
    bm2_end = OxmlElement("w:bookmarkEnd")
    bm2_end.set(qn("w:id"), "11")
    h_beta._p.insert(0, bm2_start)
    h_beta._p.append(bm2_end)

    p_link = doc.add_paragraph("Jump to ")
    hl = OxmlElement("w:hyperlink")
    hl.set(qn("w:anchor"), "sec_alpha")
    r = OxmlElement("w:r")
    t = OxmlElement("w:t")
    t.text = "Alpha"
    r.append(t)
    hl.append(r)
    p_link._p.append(hl)
    p_link.add_run(" now.")

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _synthetic_bmp(rgb=(51, 102, 204)) -> bytes:
    from PIL import Image

    im = Image.new("RGB", (24, 24), rgb)
    buf = io.BytesIO()
    im.save(buf, format="BMP")
    return buf.getvalue()


def test_swapped_external_link_target_same_count_is_caught_without_leaking_urls():
    wrong_url = "https://other.example.org/wrong-destination"

    # 1. DOCX: same link count (1 == 1), external target URL swapped
    docx_src = _synthetic_docx(include_hyperlink=True, include_footnote=False)
    docx_state = _identity_state("book.docx", docx_src)
    docx_out, docx_rep = build_roundtrip_docx(docx_state, docx_src)
    swapped_docx = _tamper_zip_entry(
        docx_out.getvalue(),
        "word/_rels/document.xml.rels",
        lambda b: b.replace(b"https://example.com/guide", wrong_url.encode("utf-8")),
    )
    res_docx = inspect_delivery_fidelity(
        docx_state, docx_src, swapped_docx,
        source_filename="book.docx", exported_filename="original_format.docx",
        exporter_report=docx_rep,
    )
    assert res_docx["ok"] is False
    by_k = {r["kind"]: r for r in res_docx["rows"]}
    assert by_k["link"]["source_count"] == 1
    assert by_k["link"]["exported_count"] == 1
    assert by_k["link"]["matched_count"] == 0
    assert by_k["link"]["mismatched_count"] == 1
    assert by_k["link"]["status"] == "pending"
    _assert_clean_schema(res_docx, forbidden_snippets=("example.com", "wrong-destination", "https://"))

    # 2. EPUB: same link count (2 == 2), external target URL swapped
    epub_src = _synthetic_epub()
    epub_state = _identity_state("book.epub", epub_src)
    epub_out, epub_rep = build_translation_epub(epub_state, epub_src)
    swapped_epub = _tamper_zip_entry(
        epub_out,
        "EPUB/chapter-0001.xhtml",
        lambda b: b.replace(b"https://example.com/guide", wrong_url.encode("utf-8")),
    )
    res_epub = inspect_delivery_fidelity(
        epub_state, epub_src, swapped_epub,
        source_filename="book.epub", exported_filename="translation.epub",
        exporter_report=epub_rep,
    )
    assert res_epub["ok"] is False
    ep_k = {r["kind"]: r for r in res_epub["rows"]}
    assert ep_k["link"]["source_count"] == 2
    assert ep_k["link"]["exported_count"] == 2
    assert ep_k["link"]["matched_count"] == 1
    assert ep_k["link"]["mismatched_count"] == 1
    assert ep_k["link"]["status"] == "pending"
    _assert_clean_schema(res_epub, forbidden_snippets=("example.com", "wrong-destination", "https://"))

    # 3. Markdown: same link count (1 == 1), external target URL swapped
    md_src = _SYNTHETIC_MARKDOWN.encode("utf-8")
    md_state = _identity_state("doc.md", md_src, mode="paragraph")
    md_out, md_rep = build_translation_markdown(md_state, md_src)
    swapped_md = md_out.decode("utf-8").replace("https://example.com/guide", wrong_url).encode("utf-8")
    res_md = inspect_delivery_fidelity(
        md_state, md_src, swapped_md,
        source_filename="doc.md", exported_filename="translation.md",
        exporter_report=md_rep,
    )
    assert res_md["ok"] is False
    md_k = {r["kind"]: r for r in res_md["rows"]}
    assert md_k["link"]["source_count"] == 1
    assert md_k["link"]["exported_count"] == 1
    assert md_k["link"]["matched_count"] == 0
    assert md_k["link"]["mismatched_count"] == 1
    assert md_k["link"]["status"] == "pending"
    _assert_clean_schema(res_md, forbidden_snippets=("example.com", "wrong-destination", "https://"))

    # 4. TXT (exported to DOCX): same link count (1 == 1), URL swapped
    txt_src = _SYNTHETIC_TXT.encode("utf-8")
    txt_state = _identity_state("notes.txt", txt_src, mode="paragraph")
    txt_docx = core.translations_to_word(txt_state["pairs"], target_lang="English").getvalue()
    swapped_txt_docx = _tamper_zip_entry(
        txt_docx,
        "word/document.xml",
        lambda b: b.replace(b"https://example.com/guide", wrong_url.encode("utf-8")),
    )
    res_txt = inspect_delivery_fidelity(
        txt_state, txt_src, swapped_txt_docx,
        source_filename="notes.txt", exported_filename="translation.docx",
    )
    assert res_txt["ok"] is False
    txt_k = {r["kind"]: r for r in res_txt["rows"]}
    assert txt_k["link"]["source_count"] == 1
    assert txt_k["link"]["exported_count"] == 1
    assert txt_k["link"]["matched_count"] == 0
    assert txt_k["link"]["mismatched_count"] == 1
    assert txt_k["link"]["status"] == "pending"
    _assert_clean_schema(res_txt, forbidden_snippets=("example.com", "wrong-destination", "https://"))


def test_swapped_internal_link_target_paragraph_same_count_is_caught():
    # 1. EPUB cross-chapter internal link: ch2.xhtml#c2 (unit-5) swapped to unit-6 (still in ch2)
    epub_src = _synthetic_epub()
    epub_state = _identity_state("book.epub", epub_src)
    epub_out, epub_rep = build_translation_epub(epub_state, epub_src)
    swapped_cross = _tamper_zip_entry(
        epub_out,
        "EPUB/chapter-0001.xhtml",
        lambda b: b.replace(b"chapter-0002.xhtml#unit-5", b"chapter-0002.xhtml#unit-6"),
    )
    res_cross = inspect_delivery_fidelity(
        epub_state, epub_src, swapped_cross,
        source_filename="book.epub", exported_filename="translation.epub",
        exporter_report=epub_rep,
    )
    assert res_cross["ok"] is False
    ck = {r["kind"]: r for r in res_cross["rows"]}
    assert ck["link"]["source_count"] == 2
    assert ck["link"]["exported_count"] == 2
    assert ck["link"]["matched_count"] == 1
    assert ck["link"]["mismatched_count"] == 1
    assert ck["link"]["status"] == "pending"
    _assert_clean_schema(res_cross, forbidden_snippets=("chapter-0002", "unit-5", "unit-6", "ch2.xhtml"))

    # 2. EPUB intra-chapter internal link: #sec-alpha (unit-1) swapped to #unit-2
    from epub_export_test import synthetic_epub

    intra_src = synthetic_epub(
        [
            {
                "href": "ch1.xhtml",
                "body": (
                    "<h1>Chapter One</h1>"
                    '<h2 id="sec-alpha">Section Alpha</h2>'
                    '<h3 id="sec-beta">Subsection Beta</h3>'
                    '<p>See <a href="#sec-alpha">Alpha</a> for details.</p>'
                ),
            }
        ],
        title="Intra Book",
    )
    intra_state = _identity_state("intra.epub", intra_src)
    intra_out, intra_rep = build_translation_epub(intra_state, intra_src)
    ok_intra = inspect_delivery_fidelity(
        intra_state, intra_src, intra_out,
        source_filename="intra.epub", exported_filename="translation.epub",
        exporter_report=intra_rep,
    )
    assert ok_intra["ok"] is True
    assert {r["kind"]: r for r in ok_intra["rows"]}["link"]["matched_count"] == 1

    swapped_intra = _tamper_zip_entry(
        intra_out,
        "EPUB/chapter-0001.xhtml",
        lambda b: b.replace(b"#unit-1", b"#unit-2"),
    )
    bad_intra = inspect_delivery_fidelity(
        intra_state, intra_src, swapped_intra,
        source_filename="intra.epub", exported_filename="translation.epub",
        exporter_report=intra_rep,
    )
    assert bad_intra["ok"] is False
    ik = {r["kind"]: r for r in bad_intra["rows"]}
    assert ik["link"]["source_count"] == 1
    assert ik["link"]["exported_count"] == 1
    assert ik["link"]["matched_count"] == 0
    assert ik["link"]["mismatched_count"] == 1
    assert ik["link"]["status"] == "pending"
    _assert_clean_schema(bad_intra, forbidden_snippets=("sec-alpha", "unit-1", "unit-2"))

    # 3. DOCX internal bookmark link: sec_alpha (para 1) swapped to sec_beta (para 2)
    docx_src = _synthetic_docx_with_internal_bookmarks()
    docx_state = _identity_state("bookmarks.docx", docx_src)
    docx_out, docx_rep = build_roundtrip_docx(docx_state, docx_src)
    ok_docx = inspect_delivery_fidelity(
        docx_state, docx_src, docx_out.getvalue(),
        source_filename="bookmarks.docx", exported_filename="original_format.docx",
        exporter_report=docx_rep,
    )
    assert ok_docx["ok"] is True
    assert {r["kind"]: r for r in ok_docx["rows"]}["link"]["matched_count"] == 1

    swapped_docx = _tamper_zip_entry(
        docx_out.getvalue(),
        "word/document.xml",
        lambda b: b.replace(b'w:anchor="sec_alpha"', b'w:anchor="sec_beta"'),
    )
    bad_docx = inspect_delivery_fidelity(
        docx_state, docx_src, swapped_docx,
        source_filename="bookmarks.docx", exported_filename="original_format.docx",
        exporter_report=docx_rep,
    )
    assert bad_docx["ok"] is False
    dk = {r["kind"]: r for r in bad_docx["rows"]}
    assert dk["link"]["source_count"] == 1
    assert dk["link"]["exported_count"] == 1
    assert dk["link"]["matched_count"] == 0
    assert dk["link"]["mismatched_count"] == 1
    assert dk["link"]["status"] == "pending"
    _assert_clean_schema(bad_docx, forbidden_snippets=("sec_alpha", "sec_beta"))


def test_swapped_image_content_same_count_is_caught_and_transcoding_is_preserved():
    different_png = _synthetic_png(rgb=(0.85, 0.15, 0.15))

    # 1. DOCX: same image count (1 == 1), media bytes swapped to a different image
    docx_src = _synthetic_docx(include_hyperlink=False, include_footnote=False)
    docx_state = _identity_state("img.docx", docx_src)
    docx_out, docx_rep = build_roundtrip_docx(docx_state, docx_src)
    with zipfile.ZipFile(io.BytesIO(docx_out.getvalue()), "r") as zf:
        media_entry = next(n for n in zf.namelist() if n.startswith("word/media/"))
    swapped_docx = _tamper_zip_entry(docx_out.getvalue(), media_entry, lambda _b: different_png)
    res_docx = inspect_delivery_fidelity(
        docx_state, docx_src, swapped_docx,
        source_filename="img.docx", exported_filename="original_format.docx",
        exporter_report=docx_rep,
    )
    assert res_docx["ok"] is False
    dk = {r["kind"]: r for r in res_docx["rows"]}
    assert dk["image"]["source_count"] == 1
    assert dk["image"]["exported_count"] == 1
    assert dk["image"]["matched_count"] == 0
    assert dk["image"]["mismatched_count"] == 1
    assert dk["image"]["status"] == "pending"
    _assert_clean_schema(res_docx, forbidden_snippets=("word/media", "image1.png"))

    # 2. EPUB: same image count (1 == 1), image bytes swapped to a different image
    epub_src = _synthetic_epub()
    epub_state = _identity_state("img.epub", epub_src)
    epub_out, epub_rep = build_translation_epub(epub_state, epub_src)
    with zipfile.ZipFile(io.BytesIO(epub_out), "r") as zf:
        epub_img_entry = next(n for n in zf.namelist() if n.startswith("EPUB/images/"))
    swapped_epub = _tamper_zip_entry(epub_out, epub_img_entry, lambda _b: different_png)
    res_epub = inspect_delivery_fidelity(
        epub_state, epub_src, swapped_epub,
        source_filename="img.epub", exported_filename="translation.epub",
        exporter_report=epub_rep,
    )
    assert res_epub["ok"] is False
    ek = {r["kind"]: r for r in res_epub["rows"]}
    assert ek["image"]["source_count"] == 1
    assert ek["image"]["exported_count"] == 1
    assert ek["image"]["matched_count"] == 0
    assert ek["image"]["mismatched_count"] == 1
    assert ek["image"]["status"] == "pending"

    # 3. Markdown: same image count (1 == 1), image URL swapped
    md_src = _SYNTHETIC_MARKDOWN.encode("utf-8")
    md_state = _identity_state("doc.md", md_src, mode="paragraph")
    md_out, md_rep = build_translation_markdown(md_state, md_src)
    swapped_md = md_out.decode("utf-8").replace(
        "https://example.com/fig.png", "https://example.com/other.png"
    ).encode("utf-8")
    res_md = inspect_delivery_fidelity(
        md_state, md_src, swapped_md,
        source_filename="doc.md", exported_filename="translation.md",
        exporter_report=md_rep,
    )
    assert res_md["ok"] is False
    mk = {r["kind"]: r for r in res_md["rows"]}
    assert mk["image"]["source_count"] == 1
    assert mk["image"]["exported_count"] == 1
    assert mk["image"]["matched_count"] == 0
    assert mk["image"]["mismatched_count"] == 1
    assert mk["image"]["status"] == "pending"
    _assert_clean_schema(res_md, forbidden_snippets=("fig.png", "other.png"))

    # 4. Intentional transcoding: BMP in DOCX transcoded to PNG by EPUB exporter still counts as preserved
    from docx.shared import Inches

    bmp_bytes = _synthetic_bmp((51, 102, 204))
    doc = Document()
    doc.add_heading("Bitmap Chapter", level=1)
    doc.add_paragraph("Body paragraph before image.")
    doc.add_paragraph().add_run().add_picture(io.BytesIO(bmp_bytes), width=Inches(0.3))
    bmp_buf = io.BytesIO()
    doc.save(bmp_buf)
    bmp_docx = bmp_buf.getvalue()
    bmp_state = _identity_state("bmp.docx", bmp_docx)
    transcoded_epub, trans_rep = build_translation_epub(bmp_state, bmp_docx)
    # Confirm exporter really transcoded BMP -> PNG (raw bytes differ)
    with zipfile.ZipFile(io.BytesIO(transcoded_epub), "r") as zf:
        exported_imgs = [zf.read(n) for n in zf.namelist() if n.startswith("EPUB/images/")]
    assert len(exported_imgs) == 1
    assert exported_imgs[0].startswith(b"\x89PNG\r\n\x1a\n")
    assert exported_imgs[0] != bmp_bytes

    res_trans = inspect_delivery_fidelity(
        bmp_state, bmp_docx, transcoded_epub,
        source_filename="bmp.docx", exported_filename="translation.epub",
        exporter_report=trans_rep,
    )
    tk = {r["kind"]: r for r in res_trans["rows"]}
    assert tk["image"]["source_count"] == 1
    assert tk["image"]["exported_count"] == 1
    assert tk["image"]["matched_count"] == 1
    assert tk["image"]["mismatched_count"] == 0
    assert tk["image"]["status"] == "preserved"
    assert res_trans["ok"] is True


def test_malformed_urls_do_not_mark_corrupt_and_still_detect_target_swaps():
    """Second-round review: malformed URLs must compare verbatim (stripped) without corrupt_source/output."""
    from docx.opc.constants import RELATIONSHIP_TYPE as RT
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from epub_export_test import synthetic_epub

    bad_url_a = "http://exa.com:abc/x"
    bad_url_b = "http://exa.com:xyz/y"
    bad_ipv6_a = "http://[bad"
    bad_ipv6_b = "http://[other"
    good_url = "https://example.com/good"

    # 1. DOCX: one malformed URL + one good URL
    doc = Document()
    doc.add_heading("Link Check", level=1)
    p = doc.add_paragraph("See ")
    for label, url, suffix in (("bad", bad_url_a, " and "), ("good", good_url, ".")):
        rid = p.part.relate_to(url, RT.HYPERLINK, is_external=True)
        hl = OxmlElement("w:hyperlink")
        hl.set(qn("r:id"), rid)
        r = OxmlElement("w:r")
        t = OxmlElement("w:t")
        t.text = label
        r.append(t)
        hl.append(r)
        p._p.append(hl)
        p.add_run(suffix)
    buf = io.BytesIO()
    doc.save(buf)
    docx_src = buf.getvalue()
    docx_state = _identity_state("malformed.docx", docx_src)
    docx_out, docx_rep = build_roundtrip_docx(docx_state, docx_src)
    res_docx_ok = inspect_delivery_fidelity(
        docx_state, docx_src, docx_out.getvalue(),
        source_filename="malformed.docx", exported_filename="original_format.docx",
        exporter_report=docx_rep,
    )
    assert res_docx_ok["status"] == "checked"
    assert res_docx_ok["ok"] is True
    assert {r["kind"]: r for r in res_docx_ok["rows"]}["link"]["status"] == "preserved"

    swapped_docx = _tamper_zip_entry(
        docx_out.getvalue(),
        "word/_rels/document.xml.rels",
        lambda b: b.replace(bad_url_a.encode("utf-8"), bad_url_b.encode("utf-8")),
    )
    res_docx_bad = inspect_delivery_fidelity(
        docx_state, docx_src, swapped_docx,
        source_filename="malformed.docx", exported_filename="original_format.docx",
        exporter_report=docx_rep,
    )
    assert res_docx_bad["status"] == "checked"
    assert res_docx_bad["ok"] is False
    dk = {r["kind"]: r for r in res_docx_bad["rows"]}["link"]
    assert dk["source_count"] == 2 and dk["exported_count"] == 2
    assert dk["matched_count"] == 1 and dk["mismatched_count"] == 1
    assert dk["status"] == "pending"

    # 2. EPUB: one malformed URL + one good URL
    epub_src = synthetic_epub(
        [
            {
                "href": "ch1.xhtml",
                "body": (
                    "<h1>Chapter One</h1>"
                    f'<p>See <a href="{bad_url_a}">bad</a> and <a href="{good_url}">good</a>.</p>'
                ),
            }
        ],
        title="Malformed Link Book",
    )
    epub_state = _identity_state("malformed.epub", epub_src)
    epub_out, epub_rep = build_translation_epub(epub_state, epub_src)
    res_epub_ok = inspect_delivery_fidelity(
        epub_state, epub_src, epub_out,
        source_filename="malformed.epub", exported_filename="translation.epub",
        exporter_report=epub_rep,
    )
    assert res_epub_ok["status"] == "checked"
    assert res_epub_ok["ok"] is True
    assert {r["kind"]: r for r in res_epub_ok["rows"]}["link"]["status"] == "preserved"

    swapped_epub = _tamper_zip_entry(
        epub_out,
        "EPUB/chapter-0001.xhtml",
        lambda b: b.replace(bad_url_a.encode("utf-8"), bad_url_b.encode("utf-8")),
    )
    res_epub_bad = inspect_delivery_fidelity(
        epub_state, epub_src, swapped_epub,
        source_filename="malformed.epub", exported_filename="translation.epub",
        exporter_report=epub_rep,
    )
    assert res_epub_bad["status"] == "checked"
    assert res_epub_bad["ok"] is False
    ek = {r["kind"]: r for r in res_epub_bad["rows"]}["link"]
    assert ek["source_count"] == 2 and ek["exported_count"] == 2
    assert ek["matched_count"] == 1 and ek["mismatched_count"] == 1
    assert ek["status"] == "pending"

    # 3. Markdown: one malformed URL (non-numeric port) + one good URL
    md_src = f"# Title\n\nSee [a]({bad_url_a}) and [b]({good_url}).\n".encode("utf-8")
    md_state = _identity_state("malformed.md", md_src, mode="paragraph")
    md_out, md_rep = build_translation_markdown(md_state, md_src)
    res_md_ok = inspect_delivery_fidelity(
        md_state, md_src, md_out,
        source_filename="malformed.md", exported_filename="translation.md",
        exporter_report=md_rep,
    )
    assert res_md_ok["status"] == "checked"
    assert res_md_ok["ok"] is True
    assert {r["kind"]: r for r in res_md_ok["rows"]}["link"]["status"] == "preserved"

    swapped_md = md_out.decode("utf-8").replace(bad_url_a, bad_url_b).encode("utf-8")
    res_md_bad = inspect_delivery_fidelity(
        md_state, md_src, swapped_md,
        source_filename="malformed.md", exported_filename="translation.md",
        exporter_report=md_rep,
    )
    assert res_md_bad["status"] == "checked"
    assert res_md_bad["ok"] is False
    mk = {r["kind"]: r for r in res_md_bad["rows"]}["link"]
    assert mk["source_count"] == 2 and mk["exported_count"] == 2
    assert mk["matched_count"] == 1 and mk["mismatched_count"] == 1
    assert mk["status"] == "pending"

    # 4. TXT: one malformed IPv6 URL (http://[bad) + one good URL
    txt_src = f"Title\n\nCheck {bad_ipv6_a} and {good_url} today.\n".encode("utf-8")
    txt_state = _identity_state("malformed.txt", txt_src, mode="paragraph")
    txt_docx = core.translations_to_word(txt_state["pairs"], target_lang="English").getvalue()
    res_txt_ok = inspect_delivery_fidelity(
        txt_state, txt_src, txt_docx,
        source_filename="malformed.txt", exported_filename="translation.docx",
    )
    assert res_txt_ok["status"] == "checked"
    assert res_txt_ok["ok"] is True
    assert {r["kind"]: r for r in res_txt_ok["rows"]}["link"]["status"] == "preserved"

    swapped_txt = _tamper_zip_entry(
        txt_docx,
        "word/document.xml",
        lambda b: b.replace(bad_ipv6_a.encode("utf-8"), bad_ipv6_b.encode("utf-8")),
    )
    res_txt_bad = inspect_delivery_fidelity(
        txt_state, txt_src, swapped_txt,
        source_filename="malformed.txt", exported_filename="translation.docx",
    )
    assert res_txt_bad["status"] == "checked"
    assert res_txt_bad["ok"] is False
    tk = {r["kind"]: r for r in res_txt_bad["rows"]}["link"]
    assert tk["source_count"] == 2 and tk["exported_count"] == 2
    assert tk["matched_count"] == 1 and tk["mismatched_count"] == 1
    assert tk["status"] == "pending"
    _assert_clean_schema(res_txt_bad, forbidden_snippets=(bad_ipv6_a, bad_ipv6_b, good_url))


def _make_text_pdf(page_texts: list[str]) -> bytes:
    import fitz

    doc = fitz.open()
    for txt in page_texts:
        page = doc.new_page(width=400, height=240)
        if txt:
            page.insert_text((36, 60), txt, fontsize=11, fontname="helv")
    raw = doc.tobytes()
    doc.close()
    return raw


def _make_scanned_image_only_pdf(page_count: int = 2) -> bytes:
    import fitz

    img = _synthetic_png(rgb=(0.9, 0.9, 0.9))
    doc = fitz.open()
    for _ in range(page_count):
        page = doc.new_page(width=400, height=240)
        page.insert_image(fitz.Rect(20, 20, 380, 220), stream=img)
    raw = doc.tobytes()
    doc.close()
    return raw


def test_pdf_delivery_fidelity_normal_impostor_half_written_and_scanned():
    src_pages = [
        "Page one English source text about systems.",
        "Page two English source text about networks.",
        "Page three English source text about storage.",
        "Page four English source text about testing.",
    ]
    tgt_pages = [
        "Page un texte traduit sur les systemes.",
        "Page deux texte traduit sur les reseaux.",
        "Page trois texte traduit sur le stockage.",
        "Page quatre texte traduit sur les tests.",
    ]
    source_pdf = _make_text_pdf(src_pages)
    state = {
        "filename": "manual.pdf",
        "pairs": [
            {
                "source": src_pages[i],
                "target": tgt_pages[i],
                "source_spans": [{"page_id": f"p{i + 1}"}],
            }
            for i in range(4)
        ],
    }

    # 1. Normal translated PDF: all 4 pages written, page count matches -> ok=True
    normal_pdf = _make_text_pdf(tgt_pages)
    res_ok = inspect_delivery_fidelity(
        state, source_pdf, normal_pdf,
        source_filename="manual.pdf", exported_filename="original_layout.pdf",
    )
    assert res_ok["checked"] is True
    assert res_ok["ok"] is True
    assert res_ok["status"] == "checked"
    pp = res_ok["pdf_pages"]
    assert pp["source_page_count"] == 4
    assert pp["exported_page_count"] == 4
    assert pp["page_count_match"] is True
    assert pp["written_pages"] == 4
    assert pp["unwritten_pages"] == 0
    assert pp["no_text_layer_pages"] == 0
    assert [p["status"] for p in pp["pages"]] == ["written", "written", "written", "written"]
    _assert_clean_schema(res_ok, forbidden_snippets=("English source", "texte traduit"))

    # 2. Source-copy impostor PDF (exact copy of source bytes): 0 written, 4 unwritten -> ok=False
    res_impostor = inspect_delivery_fidelity(
        state, source_pdf, source_pdf,
        source_filename="manual.pdf", exported_filename="original_layout.pdf",
    )
    assert res_impostor["ok"] is False
    assert res_impostor["has_translated_content"] is False
    assert res_impostor["status"] == "missing_translation"
    ip = res_impostor["pdf_pages"]
    assert ip["written_pages"] == 0
    assert ip["unwritten_pages"] == 4
    assert ip["no_text_layer_pages"] == 0
    _assert_clean_schema(res_impostor)

    # 3. Half-pages-translated PDF (pages 1-2 translated, pages 3-4 still source) -> ok=False
    half_pdf = _make_text_pdf([tgt_pages[0], tgt_pages[1], src_pages[2], src_pages[3]])
    res_half = inspect_delivery_fidelity(
        state, source_pdf, half_pdf,
        source_filename="manual.pdf", exported_filename="original_layout.pdf",
    )
    assert res_half["checked"] is True
    assert res_half["ok"] is False
    hp = res_half["pdf_pages"]
    assert hp["page_count_match"] is True
    assert hp["written_pages"] == 2
    assert hp["unwritten_pages"] == 2
    assert hp["no_text_layer_pages"] == 0
    assert [p["status"] for p in hp["pages"]] == ["written", "written", "unwritten", "unwritten"]
    _assert_clean_schema(res_half)

    # 4. Scanned / image-only PDF (no extractable text layer) -> not_checked, ok=False
    scanned_pdf = _make_scanned_image_only_pdf(page_count=4)
    res_scan = inspect_delivery_fidelity(
        state, source_pdf, scanned_pdf,
        source_filename="manual.pdf", exported_filename="original_layout.pdf",
    )
    assert res_scan["status"] == "not_checked"
    assert res_scan["reason"] == "no_text_layer"
    assert res_scan["checked"] is False
    assert res_scan["ok"] is False
    sp = res_scan["pdf_pages"]
    assert sp["written_pages"] == 0
    assert sp["unwritten_pages"] == 0
    assert sp["no_text_layer_pages"] == 4
    assert [p["status"] for p in sp["pages"]] == ["no_text_layer"] * 4
    _assert_clean_schema(res_scan)

    # 5. Page-count mismatch (only 2 translated pages out of 4 source pages) -> ok=False
    short_pdf = _make_text_pdf(tgt_pages[:2])
    res_short = inspect_delivery_fidelity(
        state, source_pdf, short_pdf,
        source_filename="manual.pdf", exported_filename="original_layout.pdf",
    )
    assert res_short["ok"] is False
    assert res_short["pdf_pages"]["page_count_match"] is False
    assert res_short["pdf_pages"]["source_page_count"] == 4
    assert res_short["pdf_pages"]["exported_page_count"] == 2
