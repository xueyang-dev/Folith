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
    # Unsupported format (PDF) -> not_checked, ok=False
    res_pdf = inspect_delivery_fidelity(
        {"filename": "paper.pdf", "pairs": [{"source": "A", "target": "甲"}]},
        b"%PDF-1.4 dummy",
        b"%PDF-1.4 dummy",
        source_filename="paper.pdf",
        exported_filename="original_layout.pdf",
    )
    assert res_pdf["status"] == "not_checked"
    assert res_pdf["checked"] is False
    assert res_pdf["ok"] is False
    _assert_clean_schema(res_pdf)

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
