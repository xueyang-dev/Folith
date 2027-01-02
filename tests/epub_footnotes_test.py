"""#861: EPUB export preserves footnote markers, note anchors and return links."""
from __future__ import annotations

import io
import zipfile
from urllib.parse import unquote
from xml.etree import ElementTree as ET

import core
from epub_export_test import synthetic_epub, translated_state
from folith.epub import build_bilingual_epub, build_translation_epub

XHTML = "{http://www.w3.org/1999/xhtml}"
EPUB_TYPE = "{http://www.idpf.org/2007/ops}type"


def _unzip(data: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(data)) as book:
        return {name: book.read(name) for name in book.namelist()}


def _collect_ids_and_links(files: dict[str, bytes]):
    """Return (ids_by_file, links_list) for all XHTML files in the exported EPUB."""
    ids_by_file: dict[str, set[str]] = {}
    links: list[dict] = []
    for name, raw in files.items():
        if not name.endswith(".xhtml"):
            continue
        root = ET.fromstring(raw)
        ids_by_file[name] = {
            str(el.get("id")) for el in root.iter() if el.get("id")
        }
        if name.endswith("nav.xhtml"):
            continue
        for anchor in root.iter(f"{XHTML}a"):
            href = str(anchor.get("href") or "")
            if not href:
                continue
            links.append({
                "file": name,
                "href": href,
                "id": str(anchor.get("id") or ""),
                "text": "".join(anchor.itertext()),
                "epub_type": str(anchor.get(EPUB_TYPE) or ""),
                "role": str(anchor.get("role") or ""),
                "class": str(anchor.get("class") or ""),
            })
    return ids_by_file, links


def _assert_no_dangling_hrefs(files: dict[str, bytes]) -> None:
    """Every internal href in every XHTML file must land on an existing file & id."""
    ids_by_file, _ = _collect_ids_and_links(files)
    for name, raw in files.items():
        if not name.endswith(".xhtml"):
            continue
        base_dir = name.rsplit("/", 1)[0] if "/" in name else ""
        root = ET.fromstring(raw)
        for anchor in root.iter(f"{XHTML}a"):
            href = str(anchor.get("href") or "").strip()
            if not href or href.startswith(("http://", "https://", "mailto:")):
                continue
            target_file, sep, fragment = href.partition("#")
            target_file = unquote(target_file)
            resolved = f"{base_dir}/{target_file}" if target_file and base_dir else (target_file or name)
            assert resolved in files, f"dangling file href {href!r} in {name}"
            if sep and fragment:
                assert fragment in ids_by_file.get(resolved, set()), (
                    f"dangling fragment {href!r} in {name}; available={ids_by_file.get(resolved)}"
                )


def _resolve_target_element(files: dict[str, bytes], source_file: str, href: str):
    base_dir = source_file.rsplit("/", 1)[0] if "/" in source_file else ""
    target_file, _sep, fragment = href.partition("#")
    target_file = unquote(target_file)
    resolved = f"{base_dir}/{target_file}" if target_file and base_dir else (target_file or source_file)
    root = ET.fromstring(files[resolved])
    for el in root.iter():
        if el.get("id") == fragment:
            return resolved, el
    return resolved, None


def test_same_chapter_footnote_roundtrip_without_epub_type():
    """Minimal #861 repro: plain EPUB 2 footnote ref and return link in one chapter."""
    source = synthetic_epub([
        {"href": "ch1.xhtml", "body": (
            '<h1>Chapter 1</h1>'
            '<p>He wrote under a pen name.<a id="ref1" href="#fn1"><sup>1</sup></a></p>'
            '<p>The story continues in order.</p>'
            '<p id="fn1">His real name was Eric Blair. <a href="#ref1">↩</a></p>'
        )},
    ], title="Pseudonym")
    state = translated_state("book.epub", source)
    # Simulate realistic Chinese translation where prose is translated cleanly
    state["pairs"][0]["target"] = "第一章"
    state["pairs"][1]["target"] = "他曾使用化名写作。1"
    state["pairs"][2]["target"] = "故事按顺序继续展开。"
    state["pairs"][3]["target"] = "他的真名是埃里克·布莱尔。↩"

    data, report = build_translation_epub(state, source)
    files = _unzip(data)
    _assert_no_dangling_hrefs(files)
    assert report["unmapped_link_count"] == 0, report
    assert report["footnote_ref_count"] == 1, report
    assert report["footnote_backlink_count"] == 1, report

    _ids, links = _collect_ids_and_links(files)
    noterefs = [link for link in links if link["epub_type"] == "noteref"]
    backlinks = [link for link in links if link["epub_type"] == "backlink"]
    assert len(noterefs) == 1, links
    assert len(backlinks) == 1, links

    # Forward hop: noteref -> footnote element carrying the translated note text
    note_file, note_el = _resolve_target_element(files, noterefs[0]["file"], noterefs[0]["href"])
    assert note_el is not None
    assert "埃里克·布莱尔" in "".join(note_el.itertext())
    assert note_el.get(EPUB_TYPE) == "footnote"

    # Return hop: backlink -> body noteref anchor in body paragraph
    back_file, back_el = _resolve_target_element(files, backlinks[0]["file"], backlinks[0]["href"])
    assert back_el is not None
    assert back_file == noterefs[0]["file"]
    assert back_el.get("id") == noterefs[0]["id"]

    # Footnote translation appears exactly once and reading order is preserved
    chapter_text = "".join(
        "".join(ET.fromstring(raw).itertext())
        for name, raw in sorted(files.items())
        if name.endswith(".xhtml") and not name.endswith("nav.xhtml")
    )
    assert chapter_text.count("他的真名是埃里克·布莱尔") == 1
    assert chapter_text.index("他曾使用化名写作") < chapter_text.index("故事按顺序继续展开") < chapter_text.index("他的真名是埃里克·布莱尔")


def test_cross_file_footnote_links_rewrite_across_chapters():
    """Acceptance #3: body ref and footnote body live in different XHTML files."""
    source = synthetic_epub([
        {"href": "text/ch1.xhtml", "body": (
            '<h1>Chapter 1</h1>'
            '<p>A passage citing an endnote.<sup id="fnref-1">'
            '<a href="../notes/endnotes.xhtml#fn-1" epub:type="noteref">1</a></sup></p>'
        )},
        {"href": "notes/endnotes.xhtml", "body": (
            '<h1>Notes</h1>'
            '<aside id="fn-1" epub:type="footnote">'
            '<p><a href="../text/ch1.xhtml#fnref-1">[1]</a> Endnote explanation text.</p>'
            '</aside>'
        )},
    ], title="Cross-File Notes")
    state = translated_state("book.epub", source)
    data, report = build_translation_epub(state, source)
    files = _unzip(data)
    _assert_no_dangling_hrefs(files)
    assert report["unmapped_link_count"] == 0, report
    assert report["footnote_ref_count"] == 1, report
    assert report["footnote_backlink_count"] == 1, report

    _ids, links = _collect_ids_and_links(files)
    noteref = next(link for link in links if link["epub_type"] == "noteref")
    backlink = next(link for link in links if link["epub_type"] == "backlink")
    assert noteref["file"] != backlink["file"]
    assert noteref["href"].startswith(backlink["file"].rsplit("/", 1)[-1] + "#")
    assert backlink["href"].startswith(noteref["file"].rsplit("/", 1)[-1] + "#")

    _nf, note_el = _resolve_target_element(files, noteref["file"], noteref["href"])
    assert note_el is not None
    assert "Endnote explanation text." in "".join(note_el.itertext())
    _bf, ref_el = _resolve_target_element(files, backlink["file"], backlink["href"])
    assert ref_el is not None
    assert ref_el.get("id") == noteref["id"]


def test_multiple_footnotes_and_dropped_marker_do_not_corrupt_numbers():
    """Dropped footnote marker appends safely without touching '1945' in prose."""
    source = synthetic_epub([
        {"href": "ch1.xhtml", "body": (
            '<h1>Chapter 1</h1>'
            '<p>In 1945 he published two essays.<a id="r1" href="#n1" epub:type="noteref"><sup>1</sup></a>'
            ' Later he moved north.<a id="r2" href="#n2" epub:type="noteref"><sup>2</sup></a></p>'
            '<aside id="n1" epub:type="footnote"><p>First note. <a href="#r1">↩</a></p></aside>'
            '<aside id="n2" epub:type="footnote"><p>Second note. <a href="#r2">↩</a></p></aside>'
        )},
    ], title="Two Notes")
    state = translated_state("book.epub", source)
    # Model dropped both footnote digits in translation and dropped the return arrows
    state["pairs"][0]["target"] = "第一章"
    state["pairs"][1]["target"] = "1945年他发表了两篇随笔。后来他搬去了北方。"
    state["pairs"][2]["target"] = "第一条注释。"
    state["pairs"][3]["target"] = "第二条注释。"

    data, report = build_translation_epub(state, source)
    files = _unzip(data)
    _assert_no_dangling_hrefs(files)
    assert report["footnote_ref_count"] == 2, report
    assert report["footnote_backlink_count"] == 2, report

    _ids, links = _collect_ids_and_links(files)
    noterefs = [link for link in links if link["epub_type"] == "noteref"]
    backlinks = [link for link in links if link["epub_type"] == "backlink"]
    assert len(noterefs) == 2
    assert len(backlinks) == 2
    # Each backlink returns to its own distinct noteref anchor
    assert backlinks[0]["href"] != backlinks[1]["href"]
    # '1945年' remains intact as plain text (not split by an <a> around '1')
    ch_xml = files["EPUB/chapter-0001.xhtml"].decode("utf-8")
    assert "1945年他发表了两篇随笔。" in ch_xml


def test_multiparagraph_footnote_and_legacy_state_without_new_fields():
    """Multi-paragraph footnote and legacy state without epub_source_paragraphs both export."""
    source = synthetic_epub([
        {"href": "ch1.xhtml", "body": (
            '<h1>Chapter 1</h1>'
            '<p>Main sentence.<a id="ref1" href="#fn1" epub:type="noteref"><sup>1</sup></a></p>'
            '<aside id="fn1" epub:type="footnote">'
            '<p>Footnote first paragraph.</p>'
            '<p>Footnote second paragraph. <a href="#ref1">↩</a></p>'
            '</aside>'
        )},
    ], title="Legacy State")
    paras, _warnings, _report = core.extract_document_paragraphs_with_report("book.epub", source)
    # Simulate an old task state.json with minimal legacy keys only (no epub_source_paragraphs, no new fields)
    legacy_state = {
        "filename": "book.epub",
        "target_lang": "简体中文",
        "source_paras": list(paras),
        "pairs": [{"source": p, "target": f"译文：{p}"} for p in paras],
    }
    data, report = build_translation_epub(legacy_state, source)
    files = _unzip(data)
    _assert_no_dangling_hrefs(files)
    assert report["footnote_ref_count"] == 1
    assert report["footnote_backlink_count"] == 1
    assert report["unmapped_link_count"] == 0

    # Bilingual EPUB also preserves roundtrip with zero dangling hrefs
    bi_data, bi_report = build_bilingual_epub(legacy_state, source)
    bi_files = _unzip(bi_data)
    _assert_no_dangling_hrefs(bi_files)
    assert bi_report["footnote_ref_count"] == 1
    assert bi_report["footnote_backlink_count"] == 1


def test_excluded_footnote_does_not_leave_dangling_href():
    """If the footnote paragraph is excluded from pairs, no broken href is emitted."""
    source = synthetic_epub([
        {"href": "ch1.xhtml", "body": (
            '<h1>Chapter 1</h1>'
            '<p>Body with note.<a id="ref1" href="#fn1" epub:type="noteref"><sup>1</sup></a></p>'
            '<aside id="fn1" epub:type="footnote"><p>Omitted note. <a href="#ref1">↩</a></p></aside>'
        )},
    ], title="Excluded Note")
    state = translated_state("book.epub", source)
    # Clear the footnote translation so it is not emitted as an emitting target
    state["pairs"][-1]["target"] = ""
    data, report = build_translation_epub(state, source)
    files = _unzip(data)
    _assert_no_dangling_hrefs(files)
    assert report["footnote_ref_count"] == 0
    assert report["unmapped_link_count"] >= 1


def _strip_appended_noterefs(element: ET.Element) -> str:
    """Return paragraph text after removing any newly appended noteref <a> tags."""
    parts: list[str] = []

    def walk(node: ET.Element) -> None:
        classes = set(str(node.get("class") or "").split())
        if node.tag == f"{XHTML}a" and "noteref-appended" in classes:
            if node.tail:
                parts.append(node.tail)
            return
        if node.text:
            parts.append(node.text)
        for child in node:
            walk(child)
        if node.tail:
            parts.append(node.tail)

    walk(element)
    return "".join(parts)


def test_aside_does_not_alter_paragraph_splitting():
    """<aside> must keep the exact same paragraph segmentation as ae2b2865."""
    from folith.text_import import _html_paragraphs

    p1, _ = _html_paragraphs("<html><body><aside>Note one.</aside><aside>Note two.</aside></body></html>")
    assert p1 == ["Note one.Note two."]

    p2, _ = _html_paragraphs("<html><body><p>Before <aside>inside</aside> after.</p></body></html>")
    assert p2 == ["Before inside after."]

    p3, _ = _html_paragraphs(
        '<html><body><p>Body.</p><aside id="fn1" epub:type="footnote"><p>Note text.</p></aside></body></html>'
    )
    assert p3 == ["Body.", "Note text."]

    # Legacy task whose source_paras used ae2b2865 segmentation must export cleanly
    source = synthetic_epub([
        {"href": "ch1.xhtml", "body": (
            "<h1>Chapter 1</h1>"
            "<p>Before <aside>inside</aside> after.</p>"
            "<aside>Note one.</aside><aside>Note two.</aside>"
        )},
    ], title="Legacy Aside")
    legacy_state = {
        "filename": "book.epub",
        "target_lang": "简体中文",
        "source_paras": ["Chapter 1", "Before inside after.", "Note one.Note two."],
        "pairs": [
            {"source": "Chapter 1", "target": "第一章"},
            {"source": "Before inside after.", "target": "前中后。"},
            {"source": "Note one.Note two.", "target": "注一。注二。"},
        ],
    }
    data, _report = build_translation_epub(legacy_state, source)
    _assert_no_dangling_hrefs(_unzip(data))


def test_cjk_and_high_confidence_markers_link_in_place_once():
    """High-confidence markers (灯塔1。, 灯台1。, 儿子。1, [1], （1）, ¹) link in place once."""
    source = synthetic_epub([
        {"href": "ch1.xhtml", "body": (
            "<h1>Chapter 1</h1>"
            '<p>Lighthouse.<a id="r1" href="#f1" epub:type="noteref"><sup>1</sup></a></p>'
            '<p>Japanese tower.<a id="r2" href="#f2" epub:type="noteref"><sup>1</sup></a></p>'
            '<p>Son.<a id="r3" href="#f3" epub:type="noteref"><sup>1</sup></a></p>'
            '<p>Bracket.<a id="r4" href="#f4" epub:type="noteref">[2]</a></p>'
            '<p>Fullwidth.<a id="r5" href="#f5" epub:type="noteref">（3）</a></p>'
            '<p>Super.<a id="r6" href="#f6" epub:type="noteref">¹</a></p>'
            '<aside id="f1" epub:type="footnote"><p>N1 <a href="#r1">↩</a></p></aside>'
            '<aside id="f2" epub:type="footnote"><p>N2 <a href="#r2">↩</a></p></aside>'
            '<aside id="f3" epub:type="footnote"><p>N3 <a href="#r3">↩</a></p></aside>'
            '<aside id="f4" epub:type="footnote"><p>N4 <a href="#r4">↩</a></p></aside>'
            '<aside id="f5" epub:type="footnote"><p>N5 <a href="#r5">↩</a></p></aside>'
            '<aside id="f6" epub:type="footnote"><p>N6 <a href="#r6">↩</a></p></aside>'
        )},
    ], title="In-Place Markers")
    state = translated_state("book.epub", source)
    targets = {
        0: "第一章",
        1: "灯塔1。",
        2: "灯台1。",
        3: "儿子。1",
        4: "括号[2]中间。",
        5: "全角（3）中间。",
        6: "上标¹中间。",
    }
    for idx, val in targets.items():
        state["pairs"][idx]["target"] = val

    data, report = build_translation_epub(state, source)
    files = _unzip(data)
    _assert_no_dangling_hrefs(files)
    assert report["footnote_ref_count"] == 6
    assert report["footnote_ref_appended_count"] == 0, report
    ch_xml = files["EPUB/chapter-0001.xhtml"].decode("utf-8")
    assert "灯塔<a " in ch_xml and "><sup>1</sup></a>。" in ch_xml
    assert "灯台<a " in ch_xml
    assert "儿子。<a " in ch_xml
    # Each marker appears exactly once (no duplication)
    root = ET.fromstring(files["EPUB/chapter-0001.xhtml"])
    for idx in range(1, 7):
        el = next(e for e in root.iter(f"{XHTML}p") if e.get("id") == f"unit-{idx}")
        assert "".join(el.itertext()) == targets[idx]


def test_mid_sentence_and_ambiguous_bare_digits_stay_untouched_and_append_with_count():
    """Never turn prose digits ('他有 1 个儿子。', '灯塔1照亮了海面。') or ambiguous hits into superscript."""
    source = synthetic_epub([
        {"href": "ch1.xhtml", "body": (
            "<h1>Chapter 1</h1>"
            '<p>He has 1 son.<a id="r1" href="#f1" epub:type="noteref"><sup>1</sup></a></p>'
            '<p>Lighthouse shone.<a id="r2" href="#f2" epub:type="noteref"><sup>1</sup></a></p>'
            '<p>Ambiguous.<a id="r3" href="#f3" epub:type="noteref"><sup>1</sup></a></p>'
            '<aside id="f1" epub:type="footnote"><p>N1 <a href="#r1">↩</a></p></aside>'
            '<aside id="f2" epub:type="footnote"><p>N2 <a href="#r2">↩</a></p></aside>'
            '<aside id="f3" epub:type="footnote"><p>N3 <a href="#r3">↩</a></p></aside>'
        )},
    ], title="Safe Append")
    state = translated_state("book.epub", source)
    state["pairs"][0]["target"] = "第一章"
    state["pairs"][1]["target"] = "他有 1 个儿子。"
    state["pairs"][2]["target"] = "灯塔1照亮了海面。"
    state["pairs"][3]["target"] = "灯塔1。儿子。1"  # two candidate spots -> refuse to guess

    data, report = build_translation_epub(state, source)
    files = _unzip(data)
    _assert_no_dangling_hrefs(files)
    assert report["footnote_ref_count"] == 3
    assert report["footnote_ref_appended_count"] == 3, report
    ch_xml = files["EPUB/chapter-0001.xhtml"].decode("utf-8")
    assert "他有 1 个儿子。<a " in ch_xml
    assert "灯塔1照亮了海面。<a " in ch_xml
    assert "灯塔1。儿子。1<a " in ch_xml


def test_prose_text_verbatim_preserved_across_zh_ja_en_ar():
    """Removing newly appended footnote markers must reproduce the exact translation across zh/ja/en/ar."""
    cases = [
        ("灯塔1。", 0),
        ("他有 1 个儿子。", 1),
        ("灯台1。", 0),
        ("彼には 1 人の息子がいる。", 1),
        ("The lighthouse1.", 0),
        ("He has 1 son.", 1),
        ("المنارة1.", 0),
        ("لديه 1 ابن.", 1),
    ]
    body_parts = ["<h1>Chapter 1</h1>"]
    note_parts = []
    for idx in range(len(cases)):
        body_parts.append(
            f'<p>Source {idx}.<a id="r{idx}" href="#f{idx}" epub:type="noteref"><sup>1</sup></a></p>'
        )
        note_parts.append(
            f'<aside id="f{idx}" epub:type="footnote"><p>Note {idx} <a href="#r{idx}">↩</a></p></aside>'
        )
    source = synthetic_epub([{"href": "ch1.xhtml", "body": "".join(body_parts + note_parts)}], title="Multilingual")
    state = translated_state("book.epub", source)
    state["pairs"][0]["target"] = "第一章"
    for idx, (text, _exp_appended) in enumerate(cases, 1):
        state["pairs"][idx]["target"] = text

    data, report = build_translation_epub(state, source)
    files = _unzip(data)
    _assert_no_dangling_hrefs(files)
    assert report["footnote_ref_count"] == len(cases)
    assert report["footnote_ref_appended_count"] == sum(a for _t, a in cases), report
    root = ET.fromstring(files["EPUB/chapter-0001.xhtml"])
    for idx, (expected_text, _exp_appended) in enumerate(cases, 1):
        p_el = next(e for e in root.iter(f"{XHTML}p") if e.get("id") == f"unit-{idx}")
        assert _strip_appended_noterefs(p_el) == expected_text



def _rendered(text, *hrefs, label="¹"):
    from folith.epub_footnotes import render_paragraph_with_footnotes
    return render_paragraph_with_footnotes(
        text, backlinks=[], markup_fn=lambda value: value,
        noterefs=[{"label": label, "anchor_id": f"ref-{i}", "href": href, "in_sup": True}
                  for i, href in enumerate(hrefs, 1)])


def test_one_note_cited_twice_in_a_paragraph_is_linked_at_both_marks():
    for label in ("¹", "1", "[1]"):
        html = _rendered(f"第一点{label}，第二点{label}。", "#n1", "#n1", label=label)
        assert "noteref-appended" not in html
        assert html.index('id="ref-1"') < html.index("第二点") < html.index('id="ref-2"')
        assert html.endswith("。")


def test_equal_marks_of_different_notes_or_a_wrong_count_are_not_guessed():
    assert _rendered("甲*，乙*。", "#n1", "#n2", label="*").count("noteref-appended") == 2
    assert _rendered("甲¹，乙¹，丙¹。", "#n1", "#n1").count("noteref-appended") == 2


def test_note_marks_survive_a_cleanup_that_merges_or_edits_paragraphs():
    from folith.epub_emphasis import segment_noteref_map
    first, second = "The  harbour was calm1 that", "morning, and the boat\u00ad left2 early."
    ref = lambda text, label: [{"label": label, "start": text.index(label),
                                "end": text.index(label) + 1, "ref_key": label}]
    notes = {"inline_noterefs": {"0": ref(first, "1"), "1": ref(second, "2")}}
    merged = "The harbour was calm1 that morning, and the boat left2 early."
    found = segment_noteref_map({
        "extraction_report": notes, "source_paras": [first, second],
        "source_paragraphs": [merged], "paras": [merged],
        "source_cleanup": {"output_input_indices": [[0, 1]]}})
    assert [merged[item["start"]:item["end"]] for item in found[0]] == ["1", "2"]
    cleaned = first.replace("  ", " ")
    found = segment_noteref_map({
        "extraction_report": notes, "source_paras": [first], "source_paragraphs": [cleaned],
        "paras": [cleaned], "source_cleanup": {"output_input_indices": [[0]]}})
    assert cleaned[found[0][0]["start"]] == "1"
