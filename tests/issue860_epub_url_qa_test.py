"""#860: EPUB display URLs, real hrefs and whole-segment bare domains.

The first two tests deliberately go through the real EPUB importer and the
normal ``core.check_translation_batch`` entry point.  They are not helper-only
tests: the paragraph containing U+200B and the ``href`` metadata both come from
the fixture archive, and the second test fails unless the checker compares the
translation with the actual href rather than the visible text.
"""
from __future__ import annotations

import io
import zipfile

import core


def _epub(*paragraphs: str) -> bytes:
    body = "".join(paragraphs)
    xhtml = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>t</title></head>'
        f"<body>{body}</body></html>")
    opf = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0">'
        '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
        "<dc:title>t</dc:title><dc:language>en</dc:language></metadata>"
        '<manifest><item id="c" href="c.xhtml" '
        'media-type="application/xhtml+xml"/></manifest>'
        '<spine><itemref idref="c"/></spine></package>')
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("mimetype", "application/epub+zip")
        archive.writestr(
            "META-INF/container.xml",
            '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            '<rootfiles><rootfile full-path="EPUB/content.opf"/></rootfiles>'
            "</container>")
        archive.writestr("EPUB/content.opf", opf)
        archive.writestr("EPUB/c.xhtml", xhtml)
    return buffer.getvalue()


def _import(*paragraphs: str):
    text, _warnings, report = core.extract_document_paragraphs_with_report(
        "book.epub", _epub(*paragraphs))
    return text, report


def test_epub_import_keeps_the_visible_break_and_qa_uses_the_clean_href():
    source, report = _import(
        '<p>See <a href="https://example.org/1234">'
        "https://example.org/\u200b1234</a> for details.</p>",
        "<p>example.org</p>")
    bare = source[1]
    assert len(source) == 2
    # The importer must not rewrite the source display text.
    assert "\u200b" in source[0]
    assert bare == "example.org"
    assert report["source_links"] == [
        {"text": "https://example.org/\u200b1234",
         "href": "https://example.org/1234", "paragraph": 0},
    ]

    findings = core.check_translation_batch(
        source,
        ["详情见 https://example.org/1234 。", "example.org"],
        [], "简体中文", source_links=report["source_links"])
    assert findings == []


def test_epub_href_is_the_comparison_target_not_just_the_visible_text():
    source, report = _import(
        '<p>See <a href="https://example.org/9999">'
        "https://example.org/\u200b1234</a> for details.</p>")
    source = source[0]
    links = report["source_links"]

    wrong_destination = core.check_translation_batch(
        [source], ["详情见 https://example.org/1234 。"], [], "简体中文",
        source_links=links)
    assert any(f.get("category") == "format_integrity"
               and f.get("kind") == "url" for f in wrong_destination)

    real_destination = core.check_translation_batch(
        [source], ["详情见 https://example.org/9999 。"], [], "简体中文",
        source_links=links)
    assert real_destination == []


def test_duplicate_visible_urls_do_not_borrow_another_paragraphs_href():
    source, report = _import(
        '<p>First see <a href="https://example.org/one">'
        "https://example.org/alias</a> for details.</p>",
        '<p>Second see <a href="https://example.org/two">'
        "https://example.org/alias</a> for details.</p>")
    assert [link["href"] for link in report["source_links"]] == [
        "https://example.org/one", "https://example.org/two"]

    # The same display text has two destinations.  With no paragraph context in
    # the QA payload, the second paragraph's href must not satisfy the first.
    findings = core.check_translation_batch(
        [source[0]], ["详情见 https://example.org/two 。"], [], "简体中文",
        source_links=report["source_links"])
    assert any(f.get("category") == "format_integrity"
               and f.get("kind") == "url" for f in findings)

    # Ambiguity falls back to the visible URL, which is what both paragraphs
    # actually display.
    visible = core.check_translation_batch(
        [source[0]], ["详情见 https://example.org/alias 。"], [], "简体中文",
        source_links=report["source_links"])
    assert visible == []


def test_url_changes_still_report_without_href_metadata():
    source = "See https://example.org/report?id=7 for details."
    for target in (
            "详情见 https://example.net/report?id=7 。",
            "详情见 https://example.org/other?id=7 。",
            "详情见 https://example.org/report?id=8 。"):
        findings = core.check_translation_batch([source], [target], [], "简体中文")
        assert any(f.get("category") == "format_integrity"
                   and f.get("kind") == "url" for f in findings), target
    kept = core.check_translation_batch(
        [source], ["详情见 https://example.org/report?id=7 。"], [], "简体中文")
    assert kept == []

    # A longer domain is not a prefix match, while sentence punctuation after
    # the same URL is fine.
    assert core.check_translation_batch(
        ["See https://example.org for details."],
        ["详情见 https://example.org.cn 。"], [], "简体中文")
    assert core.check_translation_batch(
        ["See https://example.org for details."],
        ["详情见 https://example.org。"], [], "简体中文") == []


def test_complete_url_tokens_reject_suffixes_that_look_like_punctuation():
    for source, target in (
            ("See https://example.org for details.",
             "详情见 https://example.org.invalid 。"),
            ("See https://example.org/report for details.",
             "详情见 https://example.org/report.pdf 。"),
            ("See https://example.org/report?id=7 for details.",
             "详情见 https://example.org/report?id=7;page=2 。")):
        findings = core.check_translation_batch([source], [target], [], "简体中文")
        assert any(f.get("category") == "format_integrity"
                   and f.get("kind") == "url" for f in findings), target

    # Sentence-final period/comma belongs to the prose, not the URL; quotes
    # likewise delimit the link instead of extending it.
    for target in (
            "详情见 https://example.org. 。",
            "详情见 https://example.org, 。",
            "详情见 “https://example.org”。"):
        assert core.check_translation_batch(
            ["See https://example.org for details."], [target], [],
            "简体中文") == [], target

    # PRESERVE_RE may put the sentence period/comma in the source token; it is
    # still the same link.
    assert core.check_translation_batch(
        ["See https://example.org."], ["详情见 https://example.org 。"], [],
        "简体中文") == []
    assert core.check_translation_batch(
        ["See https://example.org,"], ["详情见 https://example.org 。"], [],
        "简体中文") == []


def test_bare_domain_is_allowed_but_a_changed_domain_still_reports():
    assert core.check_translation_batch(["example.org"], ["example.org"], [],
                                        "简体中文") == []
    findings = core.check_translation_batch(["example.org"], ["example.com"], [],
                                            "简体中文")
    assert any(f.get("category") == "format_integrity"
               and f.get("kind") == "url" for f in findings)


def test_normal_copy_and_untranslated_headings_still_fire():
    for source in ("Keep this text now.", "Introduction to the volume", "Another line goes here."):
        findings = core.check_translation_batch([source], [source], [], "简体中文")
        assert any(f.get("category") == "translation_completion" for f in findings), source
