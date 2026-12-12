"""#877: inline EPUB TOC links survive paragraph reconstruction."""

import io
import zipfile
from urllib.parse import unquote
from xml.etree import ElementTree

import core
from epub_export_test import synthetic_epub, translated_state
from folith.text_import import _html_paragraphs

XHTML = "{http://www.w3.org/1999/xhtml}"
XMLNS = 'xmlns="http://www.w3.org/1999/xhtml"'


def _toc_epub():
    """One <p> with three links: same-file anchor and two cross-file anchors.

    The two ``Same title`` entries point at different anchors, so duplicate
    titles must still resolve to their own destination.
    """
    return synthetic_epub([
        {"href": "ch1.xhtml", "body": (
            '<h1 id="c1">Chapter I.</h1>'
            '<p><a href="#c1">Chapter I.</a><br/>'
            '<a href="ch2.xhtml#c2">Same title</a><br/>'
            '<a href="ch2.xhtml#c3">Same title</a></p>')},
        {"href": "ch2.xhtml", "body": (
            '<h1 id="c2">Same title</h1><p>Second body paragraph.</p>'
            '<h1 id="c3">Same title</h1>')},
    ], title="Inline TOC")


def _unzip(data):
    with zipfile.ZipFile(io.BytesIO(data)) as book:
        return {name: book.read(name) for name in book.namelist()}


def _body_links(files, needle):
    """All <a> elements in the chapter that carries the translated TOC entry."""
    found = []
    for name, data in files.items():
        if not name.endswith(".xhtml") or name.endswith("nav.xhtml"):
            continue
        root = ElementTree.fromstring(data)
        if needle not in "".join(root.itertext()):
            continue
        for link in root.iter(f"{XHTML}a"):
            href = str(link.get("href") or "")
            if href:
                found.append((name, href, "".join(link.itertext())))
    return found


def test_inline_toc_entries_split_and_keep_distinct_cross_file_targets():
    source = _toc_epub()
    paragraphs, _warnings, _report = core.extract_document_paragraphs_with_report(
        "book.epub", source)

    assert "Chapter I." in paragraphs
    assert paragraphs.count("Same title") >= 2
    assert not any("Chapter I." in text and "Same title" in text
                   for text in paragraphs), paragraphs

    state = translated_state("book.epub", source)
    from folith.epub import build_translation_epub
    data, report = build_translation_epub(state, source)
    assert report["linked_toc_count"] == 3, report

    files = _unzip(data)
    toc_links = [item for item in _body_links(files, "Chapter I.")
                 if item[2].startswith("译文")]
    assert len(toc_links) == 3, toc_links
    toc_chapter = toc_links[0][0]
    hrefs = {href for _name, href, _text in toc_links}
    assert len(hrefs) == 3
    same_title = [href for _name, href, text in toc_links if "Same title" in text]
    assert len(same_title) == 2 and same_title[0] != same_title[1]
    assert any(not href.startswith(toc_chapter.split("/")[-1] + "#")
               for href in hrefs)  # at least one cross-file target
    for name, href, _text in toc_links:
        target, _, fragment = href.partition("#")
        target = unquote(target) or name
        target = target.rsplit("/", 1)[-1]
        assert any(path.endswith(target) for path in files), (href, files)
        assert fragment
        xml = next(data for path, data in files.items() if path.endswith(target))
        root = ElementTree.fromstring(xml)
        assert any(element.get("id") == fragment for element in root.iter()), (
            href, target)
    # The reader navigation must stay usable too (EPUB 3 nav + NCX).
    nav = ElementTree.fromstring(
        next(data for name, data in files.items() if name.endswith("nav.xhtml")))
    nav_hrefs = [str(link.get("href")) for link in nav.iter(f"{XHTML}a")
                 if link.get("href")]
    assert len(nav_hrefs) >= 2
    for href in nav_hrefs:
        target, _, fragment = href.partition("#")
        target = unquote(target)
        assert any(path.endswith(target) for path in files), (href, files)
        if fragment:
            xml = next(data for path, data in files.items() if path.endswith(target))
            assert any(element.get("id") == fragment
                       for element in ElementTree.fromstring(xml).iter())


def test_unmapped_toc_link_is_reported_and_the_valid_one_survives():
    source = synthetic_epub([
        {"href": "ch1.xhtml", "body": (
            '<h1 id="c1">Chapter I.</h1>'
            '<p><a href="#missing-anchor">Broken entry</a><br/>'
            '<a href="#c1">Chapter I.</a></p>')},
    ], title="Broken TOC")
    state = translated_state("book.epub", source)
    from folith.epub import build_translation_epub
    data, report = build_translation_epub(state, source)

    assert report["linked_toc_count"] == 1, report
    assert report["unmapped_link_count"] >= 1, report
    assert report["unmapped_links"]
    assert any("链接" in warning for warning in report["warnings"])
    files = _unzip(data)
    hrefs = [href for _name, href, _text in _body_links(files, "Chapter I.")
             if "译文" in _text]
    assert hrefs
    assert not any("missing-anchor" in href for href in hrefs)


def test_br_between_links_starts_a_new_paragraph_but_plain_br_stays_a_space():
    paragraphs, _omitted = _html_paragraphs(
        f'<html {XMLNS}><body>'
        '<p><a href="#c1">Chapter I.</a><br/>'
        '<a href="#c2">Chapter II.</a></p>'
        '<p>Readable<br/>body.</p>'
        '</body></html>')
    assert paragraphs[:2] == ["Chapter I.", "Chapter II."]
    assert "Readable body." in paragraphs


def test_toc_entry_keeps_its_title_text_inside_the_link():
    """Project-Gutenberg shape: <br/> before each <a>, title text after it."""
    source = synthetic_epub([
        {"href": "ch1.xhtml", "body": (
            '<h1 id="c1">Chapter I.</h1><p>Body one.</p>'
            '<h1 id="c2">Chapter II.</h1><p>Body two.</p>'
            '<p><br/><a href="#c1">Chapter I.</a>  The Beginning <br/>'
            '<br/><a href="#c2">Chapter II.</a>  The Return </p>')},
    ], title="Gutenberg TOC")
    paragraphs, _warnings, _report = core.extract_document_paragraphs_with_report(
        "book.epub", source)
    assert "Chapter I. The Beginning" in paragraphs
    assert "Chapter II. The Return" in paragraphs
    assert not any("Chapter I." in text and "Chapter II." in text
                   for text in paragraphs)

    state = translated_state("book.epub", source)
    from folith.epub import build_translation_epub
    data, report = build_translation_epub(state, source)
    assert report["linked_toc_count"] == 2, report
    files = _unzip(data)
    toc_links = [item for item in _body_links(files, "The Beginning")
                 if "译文" in item[2]]
    assert len(toc_links) == 2, toc_links
    _name, href, text = next(item for item in toc_links
                             if "The Beginning" in item[2])
    assert "The Beginning" in text
    target, _, fragment = href.partition("#")
    assert fragment
    xml = next(data for path, data in files.items()
               if path.endswith(unquote(target).rsplit("/", 1)[-1]))
    assert any(element.get("id") == fragment
               for element in ElementTree.fromstring(xml).iter())
