"""#875: Markdown/EPUB code stays verbatim, EPUB <pre> literary quotes translate with line breaks,
and manifest + delivery verification disclose format limits and detect whole-block omission.
"""
from __future__ import annotations

import io
import json
import zipfile

from docx import Document
import fitz

import core
from epub_export_test import synthetic_epub
from folith.assets import build_delivery_manifest
from folith.engine.document_export import (
    build_translation_docx,
    pairs_to_word,
    translations_to_pdf,
)
from folith.epub import build_translation_epub


YAML_MARKDOWN = """# Deploy Guide

Configure the job first.

```yaml
pipeline:
  retries: 2
  env:
    MODE: strict
```

Done.
"""

YAML_BLOCK = "pipeline:\n  retries: 2\n  env:\n    MODE: strict"

EPIGRAPH_EN = "The sea is calm tonight.\nThe tide is full, the moon lies fair."
EPIGRAPH_ZH = "今晚海面平静。\n潮水满盈，明月皎洁。"
EPUB_CODE = "def greet(name):\n    return f'hi {name}'"


def _epub_with_quote_and_code() -> bytes:
    return synthetic_epub([
        {"href": "ch1.xhtml", "body": (
            "<h1>Chapter 1</h1>"
            f"<pre>{EPIGRAPH_EN}</pre>"
            "<p>Opening body paragraph.</p>"
            f'<pre><code class="language-python">{EPUB_CODE}</code></pre>'
            "<p>Closing body paragraph.</p>"
        )},
    ], title="Epigraph And Code")


def test_epub_literary_pre_quote_enters_translation_while_code_stays_verbatim(monkeypatch):
    """Acceptance #2: literary <pre> enters translation with line breaks; <pre><code> stays verbatim."""
    source = _epub_with_quote_and_code()
    paragraphs, warnings, report = core.extract_document_paragraphs_with_report(
        "book.epub", source)

    assert not warnings
    # Literary <pre> enters translatable paragraphs with its line break intact
    assert EPIGRAPH_EN in paragraphs
    # Actual code block stays out of translatable paragraphs and in verbatim_blocks
    assert all(EPUB_CODE not in p for p in paragraphs)
    assert [b["text"] for b in report["verbatim_blocks"]] == [EPUB_CODE]
    assert report["verbatim_blocks"][0]["kind"] == "code"
    assert report.get("pre_quote_paragraphs") == [1]

    # Sentence segmentation + translate_stage must preserve the 2-line break even with periods
    state = {
        "job_id": "job-875-quote",
        "filename": "book.epub",
        "source_lang": "English",
        "target_lang": "简体中文",
        "source_paras": list(paragraphs),
        "extraction_report": report,
        "pairs": [],
        "glossary": [],
        "document_profile": {},
    }
    units, _meta = core._apply_source_segmentation(state, paragraphs, mode="sentence")
    state["paras"] = units
    assert EPIGRAPH_EN in units

    def fake_llm(provider, api_key, model, sys_prompt, user_prompt, **kwargs):
        assert EPUB_CODE not in user_prompt
        return json.dumps([
            "第一章",
            EPIGRAPH_ZH,
            "开篇正文段落。",
            "结尾正文段落。",
        ], ensure_ascii=False)

    monkeypatch.setattr(core, "call_llm", fake_llm)
    out_state = core.translate_stage(
        state, "job-875-quote", [], "DeepSeek", "sk-test", "deepseek-chat",
        "简体中文", "", enable_review=False, use_tm=False, batch_size=10,
        use_translation_cache=False, knowledge_feedback=False,
    )
    assert out_state["pairs"][1]["target"] == EPIGRAPH_ZH

    # Export to EPUB, plain DOCX, bilingual DOCX, and PDF:
    # translated quote keeps line breaks; code stays verbatim!
    epub_bytes, _rep = build_translation_epub(out_state, source)
    from xml.etree import ElementTree as ET
    with zipfile.ZipFile(io.BytesIO(epub_bytes)) as book:
        ch_xml = "".join(book.read(n).decode("utf-8") for n in book.namelist() if "chapter-" in n)
        ch_text = "".join(
            "".join(ET.fromstring(book.read(n)).itertext())
            for n in book.namelist() if "chapter-" in n
        )
    assert "今晚海面平静。<br/>潮水满盈，明月皎洁。" in ch_xml
    assert EPUB_CODE in ch_text

    docx_io, _ = build_translation_docx(out_state, source)
    docx_texts = [p.text for p in Document(io.BytesIO(docx_io.getvalue())).paragraphs]
    assert EPIGRAPH_ZH in docx_texts
    assert EPUB_CODE in docx_texts

    from folith.verbatim_blocks import delivery_pairs
    display = delivery_pairs(out_state)
    bi_docx = pairs_to_word(display, source_lang="English", target_lang="简体中文")
    bi_cells = [c.text for row in Document(io.BytesIO(bi_docx.getvalue())).tables[0].rows for c in row.cells]
    assert EPIGRAPH_ZH in bi_cells
    assert EPUB_CODE in bi_cells

    pdf_bytes = translations_to_pdf(display, target_lang="简体中文")
    with fitz.open(stream=pdf_bytes, filetype="pdf") as pdf:
        pdf_text = "\n".join(page.get_text() for page in pdf)
    assert "今晚海面平静。" in pdf_text and "潮水满盈，明月皎洁。" in pdf_text
    assert "def greet(name):" in pdf_text


def test_manifest_discloses_formats_that_cannot_carry_verbatim_blocks():
    """Acceptance #3 part 1: manifest explicitly names formats that cannot carry verbatim blocks."""
    paragraphs, _warnings, report = core.extract_document_paragraphs_with_report(
        "guide.md", YAML_MARKDOWN.encode("utf-8"))
    state = {
        "filename": "guide.md",
        "source_paras": paragraphs,
        "extraction_report": report,
        "pairs": [{"source": p, "target": f"译文：{p}"} for p in paragraphs],
    }
    manifest = build_delivery_manifest(
        state,
        "job-875-manifest",
        target_lang="简体中文",
        generated_assets=[
            "translation.docx", "bilingual.docx", "translation.epub",
            "memory.tmx", "bilingual.jsonl", "terms.xlsx", "delivery_manifest.json",
        ],
        skipped_assets={"translation.pdf": "renderer skipped"},
    )
    vb = manifest["verbatim_blocks"]
    assert vb["count"] == 1
    omitted_formats = {item["asset"]: item["reason"] for item in vb["omitted_in_formats"]}
    assert "memory.tmx" in omitted_formats
    assert "bilingual.jsonl" in omitted_formats
    assert "translation.pdf" in omitted_formats
    assert "translation.docx" not in omitted_formats
    assert "translation.epub" not in omitted_formats


def test_delivery_verification_checks_original_input_and_detects_whole_block_omission():
    """Acceptance #3 part 2: finished-deliverable check inspects source input and flags omitted blocks."""
    from folith.verbatim_blocks import verify_delivery_blocks

    source_bytes = YAML_MARKDOWN.encode("utf-8")
    paragraphs, _warnings, report = core.extract_document_paragraphs_with_report(
        "guide.md", source_bytes)
    pairs = [{"source": p, "target": f"译文：{p}", "epub_source_paragraphs": [i]}
             for i, p in enumerate(paragraphs)]
    state = {
        "filename": "guide.md",
        "target_lang": "简体中文",
        "source_paras": paragraphs,
        "source_paragraphs": paragraphs,
        "extraction_report": report,
        "segmentation": {"mode": "paragraph", "paragraph_ranges": [
            {"paragraph_index": i, "start": i, "end": i + 1} for i in range(len(paragraphs))
        ]},
        "pairs": pairs,
    }
    good_docx = build_translation_docx(state, source_bytes)[0].getvalue()
    good_epub = build_translation_epub(state, source_bytes)[0]
    good_result = verify_delivery_blocks(
        "guide.md",
        source_bytes,
        {"translation.docx": good_docx, "translation.epub": good_epub},
        state=state,
    )
    assert good_result["ok"] is True, good_result
    assert good_result["omission_count"] == 0
    assert good_result["expected_verbatim_count"] == 1

    # Now build a defective DOCX that silently dropped the YAML code block
    bad_doc = Document()
    for pair in pairs:
        bad_doc.add_paragraph(pair["target"])
    bad_stream = io.BytesIO()
    bad_doc.save(bad_stream)
    bad_result = verify_delivery_blocks(
        "guide.md",
        source_bytes,
        {"translation.docx": bad_stream.getvalue()},
        state=state,
    )
    assert bad_result["ok"] is False, bad_result
    assert bad_result["omission_count"] == 1
    assert bad_result["omissions"][0]["asset"] == "translation.docx"
    assert bad_result["omissions"][0]["reason"] == "verbatim_block_omitted"


def test_legacy_pre_quote_state_reexports_epub_and_docx_without_error():
    """Legacy state built before the pre-quote field existed (quote in verbatim_blocks, no pre_quote_paragraphs) exports cleanly."""
    from verbatim_blocks_test import EPUB_QUOTE, EPUB_TEXT, delivery_state, epub_with_pre

    source = epub_with_pre()
    # Exact state shape produced by ae2b2865 on epub_with_pre()
    legacy_paragraphs = [EPUB_TEXT, "正文。"]
    legacy_report = {
        "format": "epub",
        "status": "complete",
        "verbatim_blocks": [{"kind": "quote", "text": EPUB_QUOTE, "at": 1, "hidden": False}],
        "unsupported": [],
        "notes": [],
    }
    legacy_pairs = [
        {"source": text, "target": f"译文{idx}", "epub_source_paragraphs": [idx]}
        for idx, text in enumerate(legacy_paragraphs)
    ]
    legacy_state = delivery_state("book.epub", legacy_paragraphs, legacy_pairs, legacy_report)

    epub_bytes, _rep = build_translation_epub(legacy_state, source)
    with zipfile.ZipFile(io.BytesIO(epub_bytes)) as book:
        ch_xml = "".join(book.read(n).decode("utf-8") for n in book.namelist() if "chapter-" in n)
    assert EPUB_QUOTE in ch_xml

    docx_io, _drep = build_translation_docx(legacy_state, source)
    docx_texts = [p.text for p in Document(io.BytesIO(docx_io.getvalue())).paragraphs]
    assert EPUB_QUOTE in docx_texts


def test_verify_delivery_blocks_exception_does_not_fail_delivery_manifest(monkeypatch):
    """If verify_delivery_blocks raises, delivery packaging succeeds and marks check_failed."""
    from folith import verbatim_blocks as _vb

    def boom(*args, **kwargs):
        raise RuntimeError("corrupt zip header")

    monkeypatch.setattr(_vb, "verify_delivery_blocks", boom)
    source_bytes = YAML_MARKDOWN.encode("utf-8")
    paragraphs, _w, report = core.extract_document_paragraphs_with_report("guide.md", source_bytes)
    state = {
        "filename": "guide.md",
        "source_paras": paragraphs,
        "extraction_report": report,
        "pairs": [{"source": p, "target": f"译文：{p}"} for p in paragraphs],
    }
    manifest = build_delivery_manifest(
        state,
        "job-875-exc",
        target_lang="简体中文",
        generated_assets=["translation.docx", "delivery_manifest.json"],
        bundle={"translation.docx": b"not-a-valid-docx"},
        source_bin=source_bytes,
    )
    bv = manifest["block_verification"]
    assert bv["ok"] is False
    assert bv["status"] == "check_failed"
    assert "corrupt zip header" in bv["error"]

