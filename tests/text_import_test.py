"""New sources preserve text and order and disclose omitted content."""
import io
import zipfile

import pytest

import core
from folith.qt import adapter


def epub_bytes(*, encrypted=False, missing=False):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as book:
        book.writestr("mimetype", "application/epub+zip")
        book.writestr("META-INF/container.xml", '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="OEBPS/book.opf"/></rootfiles></container>')
        book.writestr("OEBPS/book.opf", '<package xmlns="http://www.idpf.org/2007/opf"><manifest><item id="b" href="second.xhtml" media-type="application/xhtml+xml"/><item id="a" href="first%20chapter.xhtml" media-type="application/xhtml+xml"/></manifest><spine><itemref idref="a"/><itemref idref="b"/></spine></package>')
        if not missing:
            book.writestr("OEBPS/first chapter.xhtml", '<?xml version="1.0" encoding="UTF-8"?><html xmlns="http://www.w3.org/1999/xhtml"><head><title>Metadata only</title></head><body><h1>第一章</h1><p>العربية <em>正文</em>。</p><img src="cover.png"/></body></html>')
        book.writestr("OEBPS/second.xhtml", '<html xmlns="http://www.w3.org/1999/xhtml"><body><p>Second chapter.</p></body></html>')
        if encrypted:
            book.writestr("META-INF/encryption.xml", '<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><EncryptedData xmlns="http://www.w3.org/2001/04/xmlenc#"><CipherData><CipherReference URI="OEBPS/second.xhtml"/></CipherData></EncryptedData></encryption>')
    return stream.getvalue()


@pytest.mark.parametrize("encoding", ["utf-8-sig", "utf-16", "gb18030"])
def test_text_encoding_and_paragraph_boundaries(encoding):
    paragraphs, warnings, report = core.extract_document_paragraphs_with_report(
        "source.TXT", "第一段。\r\n连续行。\r\n\r\n二".encode(encoding))
    assert paragraphs == ["第一段。\n连续行。", "二"]
    assert not warnings
    assert report["status"] == "complete"
    assert not report["ocr_used"]


@pytest.mark.parametrize("suffix", [".md", ".markdown"])
def test_markdown_readable_text_and_explicit_omissions(suffix):
    source = '# Heading\n\nA **bold** [link](https://example.com).\n\n- One\n- Two\n\n| A | B |\n|---|---|\n| C | D |\n\n```python\nSECRET_CODE\n```\n\n![cover](image.png)\n'
    paragraphs, warnings, report = core.extract_document_paragraphs_with_report("source" + suffix, source.encode())
    assert paragraphs[:4] == ["Heading", "A bold link.", "One", "Two"]
    assert any("C" in text and "D" in text for text in paragraphs)
    # #875: the fence stays out of the translatable sequence, but it is carried
    # verbatim by the deliverables and must not be reported as omitted code.
    assert "SECRET_CODE" not in "\n".join(paragraphs)
    assert [block["text"] for block in report["verbatim_blocks"]] == ["SECRET_CODE"]
    assert {item["kind"] for item in report["unsupported"]} == {"image"}
    assert report["status"] == "partial"
    assert not warnings


def test_epub_spine_order_multilingual_text_and_preserved_images():
    paragraphs, warnings, report = core.extract_document_paragraphs_with_report("book.epub", epub_bytes())
    assert paragraphs == ["第一章", "العربية 正文。", "Second chapter."]
    assert not warnings
    assert report["extracted"]["chapters"] == 2
    # EPUB images are carried by the edition exports, so they are not parse
    # failures and not "unsupported content" anymore.
    assert report["unsupported"] == []
    assert report["status"] == "complete"


@pytest.mark.parametrize("data", [b"not a zip", epub_bytes(encrypted=True), epub_bytes(missing=True)])
def test_invalid_or_encrypted_ebook_fails_without_partial_translation(data):
    paragraphs, warnings, report = core.extract_document_paragraphs_with_report("bad.epub", data)
    assert not paragraphs
    assert warnings
    assert report["status"] == "failed"
    assert "DOCX" not in report["error"]


def test_prefixed_xhtml_excludes_metadata_and_preserves_body():
    from folith.text_import import _html_paragraphs
    paragraphs, omitted = _html_paragraphs('<x:html xmlns:x="http://www.w3.org/1999/xhtml"><x:head><x:title>Metadata</x:title></x:head><x:body><x:p>Readable <x:br/>body.</x:p></x:body></x:html>')
    assert paragraphs == ["Readable body."]
    assert not omitted


def test_utf8_html_without_charset_preserves_multilingual_text():
    from folith.text_import import _html_paragraphs
    paragraphs, omitted = _html_paragraphs('<html><body><p>中文 العربية</p></body></html>'.encode())
    assert paragraphs == ["中文 العربية"]
    assert not omitted


@pytest.mark.parametrize("suffix,data", [(".txt", b"Text paragraph."), (".md", b"# Heading"), (".markdown", b"Body text."), (".epub", epub_bytes())])
def test_actual_file_admission_reaches_shared_extraction(tmp_path, suffix, data):
    path = tmp_path / ("source" + suffix)
    path.write_bytes(data)
    name, raw = adapter.read_source_file(path)
    paragraphs, warnings, report = core.extract_document_paragraphs_with_report(name, raw)
    assert paragraphs, warnings
    assert report["status"] != "failed"


@pytest.mark.parametrize("suffix,data", [(".txt", b"Text paragraph."), (".md", b"# Heading"), (".epub", epub_bytes())])
def test_new_sources_can_export_translation_epub(suffix, data):
    from folith.epub import build_translation_epub
    paragraphs, _, _ = core.extract_document_paragraphs_with_report("source" + suffix, data)
    state = {"filename": "source" + suffix, "source_paras": paragraphs,
             "source_paragraphs": paragraphs, "target_lang": "简体中文",
             "pairs": [{"source": text, "target": f"译文 {index}", "epub_source_paragraphs": [index]}
                       for index, text in enumerate(paragraphs)]}
    output, report = build_translation_epub(state, data)
    assert report["image_count"] == 0
    if suffix == ".epub":
        # The image is missing from this fixture; it is skipped with a reason,
        # and the EPUB path is no longer a plain-text rebuild.
        assert any("资源缺失" in warning for warning in report["warnings"])
        assert not any("纯文字" in warning for warning in report["warnings"])
    else:
        assert any("纯文字" in warning for warning in report["warnings"])
    with zipfile.ZipFile(io.BytesIO(output)) as book:
        translated = "".join(book.read(name).decode() for name in book.namelist() if "chapter-" in name)
    assert all(f"译文 {index}" in translated for index in range(len(paragraphs)))


def test_epub_images_are_not_reported_as_parse_failures():
    from folith.engine.segments import excluded_segments_manifest
    from folith.text_import import _html_paragraphs

    markup = '<html><body><p>Text <img src="a.png"/> tail.</p></body></html>'
    paragraphs, omitted = _html_paragraphs(markup)
    assert paragraphs == ["Text tail."]
    assert omitted == {"image": 1}

    images = []
    paragraphs, omitted = _html_paragraphs(markup, images=images)
    assert paragraphs == ["Text tail."]
    assert omitted == {}
    assert images == [{"tag": "img", "href": "a.png", "at": 1}]

    _paragraphs, _warnings, report = core.extract_document_paragraphs_with_report(
        "book.epub", epub_bytes())
    assert not [item for item in report["unsupported"] if item["kind"] == "image"]
    manifest = excluded_segments_manifest({"extraction_report": report})
    assert manifest["parse_failures"]["unsupported_count"] == 0


def test_epub_per_chapter_extraction_matches_full_sequence():
    from folith.text_import import extract_text_source

    paragraphs, _unsupported, facts = extract_text_source("book.epub", epub_bytes())
    groups, _unsupported, per_chapter_facts = extract_text_source(
        "book.epub", epub_bytes(), per_chapter=True)
    assert [text for group in groups for text in group] == paragraphs
    assert per_chapter_facts == facts
    assert facts["chapters"] == len(groups)


@pytest.mark.parametrize("suffix,data", [
    (".md", "# 标题\n\n![图](image.png)\n\n正文。".encode()),
    (".md", b"![only image](image.png)\n"),
    (".txt", b"Text paragraph."),
])
def test_text_and_markdown_reports_do_not_claim_images_are_preserved(suffix, data):
    _paragraphs, _warnings, report = core.extract_document_paragraphs_with_report(
        "source" + suffix, data)
    notes = " ".join(report["notes"])
    assert "图片仅保留" not in notes
    assert "译文 EPUB" not in notes
    if suffix in {".md", ".markdown"}:
        assert "Markdown 图片不纳入" in notes


def test_txt_unicode_blank_lines_and_indented_block_rules():
    """Director review: preserve legacy \\n\\s*\\n splitting and keep indent only on fully indented multi-line blocks."""
    from folith.text_import import extract_text_source

    # 1. Blank lines containing U+3000, U+00A0, or form feed must still split paragraphs.
    paras_cjk, _, _ = extract_text_source("a.txt", "　　第一段。\n　　\n　　第二段。\n".encode("utf-8"))
    assert paras_cjk == ["第一段。", "第二段。"]

    paras_nbsp, _, _ = extract_text_source("b.txt", "One.\n\u00a0\nTwo.".encode("utf-8"))
    assert paras_nbsp == ["One.", "Two."]

    paras_ff, _, _ = extract_text_source("c.txt", "End of page.\n\x0c\nNext page.".encode("utf-8"))
    assert paras_ff == ["End of page.", "Next page."]

    # 2. Only blocks with >=2 non-blank lines all starting with >=2 ASCII spaces or a tab keep first-line indent.
    doc = (
        "    Once upon a time there was\na fox\n\n"
        "        CHAPTER ONE\n\n"
        "　　第一行\n　　第二行\n\n"
        "    def hello():\n        return 42\n\n"
        "  Roses are red\n  Violets are blue\n\n"
        "\tline_one()\n\t\tline_two()\n"
    ).encode("utf-8")
    paras, _, _ = extract_text_source("mix.txt", doc)
    assert paras == [
        "Once upon a time there was\na fox",
        "CHAPTER ONE",
        "第一行\n　　第二行",
        "    def hello():\n        return 42",
        "  Roses are red\n  Violets are blue",
        "\tline_one()\n\t\tline_two()",
    ]


def test_txt_paragraph_partition_matches_legacy_on_randomized_whitespace():
    """Randomized comparison: new TXT paragraphs equal legacy paragraphs modulo leading ASCII indent on indented blocks."""
    import random
    from folith.text_import import extract_text_source

    rng = random.Random(20261225)
    seps = ["\n\n", "\n \n", "\n\t\n", "\n　　\n", "\n\u00a0\n", "\n\x0c\n", "\r\n\r\n", "\n\n\n", "\r\n \u00a0 \r\n"]
    indents = ["", " ", "  ", "    ", "\t", "　　", "\u00a0\u00a0"]
    words = ["alpha", "beta", "第一段。", "def f():", "return 1", "CHAPTER", "verse line"]

    for _ in range(120):
        chunks = []
        for _b in range(rng.randint(2, 6)):
            line_count = rng.randint(1, 3)
            lines = [rng.choice(indents) + rng.choice(words) + rng.choice(["", " ", "\t"]) for _ in range(line_count)]
            nl = rng.choice(["\n", "\r\n"])
            chunks.append(nl.join(lines))
        raw_text = chunks[0]
        for ch in chunks[1:]:
            raw_text += rng.choice(seps) + ch
        if rng.random() < 0.3:
            raw_text = rng.choice(["\n", "  \n\n", "　\n"]) + raw_text
        if rng.random() < 0.3:
            raw_text = raw_text + rng.choice(["\n", "\n\n", "\r\n"])
        data = raw_text.encode("utf-8")
        new_paras, _, _ = extract_text_source("rand.txt", data, preserve_txt_indent=True)
        old_paras, _, _ = extract_text_source("rand.txt", data, preserve_txt_indent=False)
        assert [p.strip() for p in new_paras] == old_paras
        assert [p.lstrip(" \t") for p in new_paras] == old_paras
