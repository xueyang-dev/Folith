"""#875: Markdown fences and EPUB <pre> quotes survive into the deliverables.

The source block is not translated; it is carried verbatim (indentation and
line breaks included) by every rebuilt deliverable, and the import report says
where it went instead of counting it as omitted code.
"""
import io
import json
import zipfile

import pytest

import core


MARKDOWN = """# 技术文档

安装说明。

```yaml
steps:
  - name: install
    run: |
      make build
```

完成。
"""

CODE_TEXT = "steps:\n  - name: install\n    run: |\n      make build"

EPUB_QUOTE = "“人生若只如初见，\n何事秋风悲画扇。”"
EPUB_TEXT = "第一章"


def illustration() -> bytes:
    fitz = pytest.importorskip("fitz")
    with fitz.open() as document:
        page = document.new_page(width=40, height=20)
        page.draw_rect(fitz.Rect(1, 1, 39, 19), color=(0.1, 0.3, 0.6))
        return page.get_pixmap(alpha=False).tobytes("png")


def epub_with_pre(*, hidden: bool = False, image: bool = False, code: bool = False) -> bytes:
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as book:
        book.writestr("mimetype", "application/epub+zip")
        book.writestr(
            "META-INF/container.xml",
            '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            '<rootfiles><rootfile full-path="OEBPS/book.opf"/></rootfiles></container>')
        picture_item = ('<item id="img" href="img.png" media-type="image/png"/>'
                        if image else '')
        book.writestr(
            "OEBPS/book.opf",
            '<package xmlns="http://www.idpf.org/2007/opf"><manifest>'
            '<item id="a" href="chapter.xhtml" media-type="application/xhtml+xml"/>'
            + picture_item +
            '</manifest><spine><itemref idref="a"/></spine></package>')
        picture = '<img src="img.png" alt="illustration"/>' if image else ''
        pre_inner = f"<code>{CODE_TEXT}</code>" if code else EPUB_QUOTE
        book.writestr(
            "OEBPS/chapter.xhtml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>目录</title></head>'
            '<body><h1>第一章</h1><pre' + (' style="display:none"' if hidden else '')
            + '>' + pre_inner + '</pre><p>正文。</p>' + picture + '</body></html>')
        if image:
            book.writestr("OEBPS/img.png", illustration())
    return stream.getvalue()


def delivery_state(filename, paragraphs, pairs, report):
    """Minimal persisted-import state: one segment per paragraph, no cleanup."""
    return {
        "filename": filename,
        "target_lang": "简体中文",
        "source_paras": list(paragraphs),
        "source_paragraphs": list(paragraphs),
        "extraction_report": report,
        "segmentation": {
            "mode": "paragraph",
            "locked": True,
            "paragraph_ranges": [
                {"index": index, "start": index, "end": index + 1}
                for index in range(len(paragraphs))
            ],
        },
        "pairs": pairs,
    }


def docx_paragraph_texts(payload) -> list[str]:
    from docx import Document

    document = Document(io.BytesIO(payload.getvalue() if hasattr(payload, "getvalue")
                                   else payload))
    return [paragraph.text for paragraph in document.paragraphs]


def epub_chapter_markup(payload: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(payload)) as book:
        return "".join(book.read(name).decode("utf-8")
                       for name in book.namelist() if "chapter-" in name)


def test_markdown_fence_is_reported_as_verbatim_not_omitted():
    paragraphs, warnings, report = core.extract_document_paragraphs_with_report(
        "doc.md", MARKDOWN.encode())
    assert paragraphs == ["技术文档", "安装说明。", "完成。"]
    assert not warnings
    blocks = report["verbatim_blocks"]
    assert [block["text"] for block in blocks] == [CODE_TEXT]
    assert blocks[0]["kind"] == "code"
    assert blocks[0]["at"] == 2  # after the two paragraphs above the fence
    assert report["status"] == "complete"
    assert not [item for item in report["unsupported"] if item["kind"] == "code"]
    assert any("原样保留" in note for note in report["notes"])


def test_markdown_fence_round_trips_into_docx_and_epub():
    from folith.engine.document_export import build_translation_docx
    from folith.epub import build_translation_epub

    paragraphs, _warnings, report = core.extract_document_paragraphs_with_report(
        "doc.md", MARKDOWN.encode())
    pairs = [{"source": text, "target": f"译文{index}",
              "epub_source_paragraphs": [index]}
             for index, text in enumerate(paragraphs)]
    state = delivery_state("doc.md", paragraphs, pairs, report)

    docx = build_translation_docx(state, MARKDOWN.encode())[0]
    texts = docx_paragraph_texts(docx)
    assert CODE_TEXT in texts
    assert texts.index(CODE_TEXT) == texts.index("译文1") + 1
    assert not any("译文2" in text and CODE_TEXT in text for text in texts)

    epub, _report = build_translation_epub(state, MARKDOWN.encode())
    markup = epub_chapter_markup(epub)
    assert CODE_TEXT in markup
    assert "  - name: install" in markup  # indentation survives
    assert f"译文{len(paragraphs) - 1}" in markup


def test_epub_pre_quote_is_reported_as_verbatim_not_omitted():
    source = epub_with_pre()
    paragraphs, warnings, report = core.extract_document_paragraphs_with_report(
        "book.epub", source)
    assert paragraphs == [EPUB_TEXT, EPUB_QUOTE, "正文。"]
    assert not warnings
    assert report["status"] == "complete"
    assert report.get("pre_quote_paragraphs") == [1]
    assert not [item for item in report["unsupported"] if item["kind"] == "code"]

    code_source = epub_with_pre(code=True)
    code_paras, code_warnings, code_report = core.extract_document_paragraphs_with_report(
        "code.epub", code_source)
    assert code_paras == [EPUB_TEXT, "正文。"]
    assert not code_warnings
    assert [b["text"] for b in code_report["verbatim_blocks"]] == [CODE_TEXT]
    assert code_report["verbatim_blocks"][0]["kind"] == "code"


def test_epub_pre_quote_round_trips_into_docx_and_epub():
    from folith.engine.document_export import build_translation_docx
    from folith.epub import build_translation_epub

    source = epub_with_pre()
    paragraphs, _warnings, report = core.extract_document_paragraphs_with_report(
        "book.epub", source)
    translated_quote = "译文引文第一行，\n译文引文第二行。"
    pairs = [{"source": text,
              "target": translated_quote if index == 1 else f"译文{index}",
              "epub_source_paragraphs": [index]}
             for index, text in enumerate(paragraphs)]
    state = delivery_state("book.epub", paragraphs, pairs, report)

    epub, _report = build_translation_epub(state, source)
    markup = epub_chapter_markup(epub)
    assert "译文引文第一行，<br/>译文引文第二行。" in markup

    docx = build_translation_docx(state, source)[0]
    texts = docx_paragraph_texts(docx)
    assert translated_quote in texts
    assert texts.index(translated_quote) == texts.index("译文0") + 1


def test_bilingual_docx_and_pdf_carry_verbatim_blocks_after_annotations_shift():
    from folith.engine.document_export import pairs_to_word, translations_to_pdf
    from folith.verbatim_blocks import delivery_pairs, shift_annotations

    paragraphs, _warnings, report = core.extract_document_paragraphs_with_report(
        "doc.md", MARKDOWN.encode())
    pairs = [{"source": text, "target": f"译文{index}"}
             for index, text in enumerate(paragraphs)]
    # Index 2 is the pair after the fence; the inserted block shifts it.
    shifted = shift_annotations({2: [{"type": "rare", "note": "示例"}]},
                                delivery_pairs(delivery_state(
                                    "doc.md", paragraphs, pairs, report)))
    assert set(shifted) == {3}

    display = delivery_pairs(delivery_state("doc.md", paragraphs, pairs, report))
    table = pairs_to_word(display, source_lang="en", target_lang="简体中文")
    from docx import Document

    document = Document(io.BytesIO(table.getvalue()))
    cells = [cell.text for row in document.tables[0].rows for cell in row.cells]
    assert CODE_TEXT in cells

    pdf = translations_to_pdf(display, target_lang="简体中文")
    with pytest.importorskip("fitz").open(stream=pdf, filetype="pdf") as document:
        text = "".join(page.get_text() for page in document)
    assert "steps:" in text and "make build" in text


def test_boundary_maps_through_cleanup_merges_and_sentence_segmentation():
    from folith.verbatim_blocks import delivery_pairs

    state = {
        "pairs": [{"source": "A", "target": "AA"},
                  {"source": "B", "target": "BB"},
                  {"source": "C", "target": "CC"}],
        "extraction_report": {"verbatim_blocks": [
            {"kind": "code", "text": "X\n  Y", "at": 2},
            {"kind": "quote", "text": "尾注", "at": 3},
        ]},
        "source_cleanup": {"output_input_indices": [[0, 1], [2]]},
        "segmentation": {"paragraph_ranges": [
            {"index": 0, "start": 0, "end": 2},
            {"index": 1, "start": 2, "end": 3},
        ]},
    }
    display = delivery_pairs(state)
    assert [pair.get("target") for pair in display] == ["AA", "BB", "X\n  Y", "CC", "尾注"]
    # The task's translation contract is untouched.
    assert len(state["pairs"]) == 3


def test_delivery_manifest_names_verbatim_blocks_separately():
    from folith.engine.segments import excluded_segments_manifest

    _paragraphs, _warnings, report = core.extract_document_paragraphs_with_report(
        "doc.md", MARKDOWN.encode())
    manifest = excluded_segments_manifest({"extraction_report": report, "pairs": []})
    assert manifest["parse_failures"]["unsupported_count"] == 0
    verbatim = manifest["verbatim_blocks"]
    assert verbatim["count"] == 1
    assert verbatim["kinds"] == {"code": 1}
    assert "不参与翻译" in verbatim["rule"]


def test_hidden_pre_is_never_reemitted_by_the_epub_delivery_parser():
    from folith.epub import _epub_source

    _paragraphs, nodes, _media, _warnings, _cover = _epub_source(
        epub_with_pre(hidden=True))
    emitted = [node.get("text") for node in nodes if node["kind"] == "verbatim"
               and node.get("text")]
    assert emitted == []


def test_cleanup_keeps_a_hard_break_around_each_verbatim_block():
    from folith.engine.source_quality import cleanup_constraints

    _paragraphs, _warnings, report = core.extract_document_paragraphs_with_report(
        "doc.md", MARKDOWN.encode())
    # The fence sits between paragraphs 1 and 2, so cleanup must end paragraph 1
    # there instead of joining the text on both sides across the removed block.
    assert cleanup_constraints(report, 3)["hard_breaks_after"] == [1]


def test_epub_pre_survives_the_image_preserving_docx_builder():
    from folith.engine.document_export import build_translation_docx

    source = epub_with_pre(image=True, code=True)
    paragraphs, _warnings, report = core.extract_document_paragraphs_with_report(
        "book.epub", source)
    pairs = [{"source": text, "target": f"译文{index}",
              "epub_source_paragraphs": [index]}
             for index, text in enumerate(paragraphs)]
    state = delivery_state("book.epub", paragraphs, pairs, report)

    docx = build_translation_docx(state, source)[0]
    from docx import Document

    document = Document(io.BytesIO(docx.getvalue()))
    texts = [paragraph.text for paragraph in document.paragraphs]
    assert len(document.inline_shapes) == 1
    assert CODE_TEXT in texts
    assert texts.index(CODE_TEXT) == texts.index("译文0") + 1


def test_delivery_manifest_names_verbatim_blocks():
    from folith.assets import build_delivery_manifest

    _paragraphs, _warnings, report = core.extract_document_paragraphs_with_report(
        "doc.md", MARKDOWN.encode())
    manifest = build_delivery_manifest({"extraction_report": report}, "job-875")
    assert manifest["verbatim_blocks"]["count"] == 1
    assert manifest["verbatim_blocks"]["records"][0]["text"] == CODE_TEXT


def test_epub_pre_line_breaks_written_as_br_are_kept():
    from folith.text_import import _html_paragraphs

    blocks = []
    quotes: set[int] = set()
    paragraphs, _omitted = _html_paragraphs(
        '<html><body><pre>“first line<br/>  second line”</pre></body></html>',
        verbatim=blocks, pre_quotes=quotes)
    assert paragraphs == ["“first line\n  second line”"]
    assert quotes == {0}
    assert blocks == []


def _epub_state(source):
    paragraphs, _warnings, report = core.extract_document_paragraphs_with_report(
        "book.epub", source)
    pairs = [{"source": text, "target": f"译文{index}",
              "epub_source_paragraphs": [index]}
             for index, text in enumerate(paragraphs)]
    return delivery_state("book.epub", paragraphs, pairs, report), paragraphs


def test_hidden_pre_is_flagged_and_skipped_by_every_delivery_format():
    from folith.engine.document_export import (
        build_translation_docx, pairs_to_word, translations_to_pdf)
    from folith.epub import build_translation_epub
    from folith.verbatim_blocks import delivery_pairs

    source = epub_with_pre(hidden=True, image=True)
    state, paragraphs = _epub_state(source)
    report = state["extraction_report"]
    assert paragraphs == [EPUB_TEXT, "正文。"]
    assert report["verbatim_blocks"][0]["hidden"] is True
    assert report["extracted"]["verbatim_blocks"] == 0
    assert report["extracted"]["hidden_verbatim_blocks"] == 1
    assert any("隐藏" in note for note in report["notes"])

    display = delivery_pairs(state)
    assert EPUB_QUOTE not in [pair["target"] for pair in display]
    bilingual = pairs_to_word(display, source_lang="zh", target_lang="zh")
    from docx import Document

    table_texts = [cell.text for row in Document(io.BytesIO(bilingual.getvalue())).tables[0].rows
                   for cell in row.cells]
    assert EPUB_QUOTE not in table_texts

    pdf = translations_to_pdf(display, target_lang="简体中文")
    import fitz

    with fitz.open(stream=pdf, filetype="pdf") as document:
        assert EPUB_QUOTE not in "".join(page.get_text() for page in document)

    # Pure DOCX and the image-preserving DOCX both route through the delivery
    # rows/nodes; the hidden quote must appear in neither.
    docx = build_translation_docx(state, source)[0]
    assert EPUB_QUOTE not in docx_paragraph_texts(docx)
    state_without_image = _epub_state(epub_with_pre(hidden=True))[0]
    pure = build_translation_docx(state_without_image, epub_with_pre(hidden=True))[0]
    assert EPUB_QUOTE not in docx_paragraph_texts(pure)

    epub, _report = build_translation_epub(state, source)
    assert EPUB_QUOTE not in epub_chapter_markup(epub)


def test_verbatim_only_bundle_ships_the_human_readable_manifest(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path, raising=False)
    source = epub_with_pre(code=True)
    state, paragraphs = _epub_state(source)
    state.update({
        "p1_done": True, "p2_done": True,
        "paras": list(paragraphs),
        "delivery_config": dict(core.default_delivery_config(),
                                deliver_plain_docx=True,
                                deliver_bilingual_docx=False,
                                deliver_terms_xlsx=False,
                                deliver_evidence=False,
                                deliver_review_report=False),
    })
    core.save_job_state("verbatim-only", state)
    core.save_source("verbatim-only", source)
    bundle = core.build_delivery_assets("verbatim-only", state)
    assert "excluded_segments.md" in bundle
    assert "excluded_segments.json" in bundle
    markdown = bundle["excluded_segments.md"].decode("utf-8")
    assert "原样保留" in markdown and "代码块 1 个" in markdown
    manifest = json.loads(bundle["delivery_manifest.json"])
    assert manifest["verbatim_blocks"]["count"] == 1
    assert manifest["block_verification"]["ok"] is True


def test_extraction_report_view_exposes_retained_blocks_and_notes():
    from folith.qt import adapter

    _paragraphs, _warnings, report = core.extract_document_paragraphs_with_report(
        "doc.md", MARKDOWN.encode())
    view = adapter.extraction_report_view({"extraction_report": report})
    assert view["available"] is True
    assert [item["text"] for item in view["verbatim_blocks"]] == [CODE_TEXT]
    assert any("原样保留" in note for note in view["notes"])
