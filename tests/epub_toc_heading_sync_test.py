"""#862: body TOC labels, EPUB navigation and chapter headings share one translation."""
from __future__ import annotations

import io
import zipfile
from urllib.parse import unquote
from xml.etree import ElementTree as ET

from epub_export_test import synthetic_epub, translated_state
from folith.epub import build_translation_epub

XHTML = "{http://www.w3.org/1999/xhtml}"
NCX = "{http://www.daisy.org/z3986/2005/ncx/}"


def _unzip(data: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(data)) as book:
        return {name: book.read(name) for name in book.namelist()}


def _nav_labels(files: dict[str, bytes]) -> list[str]:
    nav = ET.fromstring(files["EPUB/nav.xhtml"])
    return ["".join(a.itertext()).strip() for a in nav.iter(f"{XHTML}a")]


def _ncx_labels(files: dict[str, bytes]) -> list[str]:
    ncx = ET.fromstring(files["EPUB/toc.ncx"])
    return ["".join(el.itertext()).strip() for el in ncx.iter(f"{NCX}text")][1:]


def _toc_links_in_chapter(files: dict[str, bytes], chapter_name: str) -> list[tuple[str, str]]:
    root = ET.fromstring(files[chapter_name])
    return [
        (str(a.get("href") or ""), "".join(a.itertext()).strip())
        for a in root.iter(f"{XHTML}a")
        if a.get("href")
    ]


def _resolve_heading_text(files: dict[str, bytes], href: str) -> str:
    target, _sep, fragment = href.partition("#")
    target = unquote(target)
    root = ET.fromstring(files[f"EPUB/{target}"])
    for el in root.iter():
        if el.get("id") == fragment:
            return "".join(el.itertext()).strip()
    return ""


def _machine_translated_state(filename: str, source: bytes) -> dict:
    """Build a machine-translated state (not human-edited) for TOC sync tests."""
    state = translated_state(filename, source)
    for pair in state["pairs"]:
        pair["target_provenance"] = "generated"
    return state


def test_matching_toc_entry_nav_and_chapter_heading_share_one_translation():
    """Minimal #862 repro: 'Music at Night' in TOC and unique heading unify."""
    source = synthetic_epub([
        {"href": "toc.xhtml", "body": (
            "<h1>Contents</h1>"
            '<p><a href="ch1.xhtml#c1">Music at Night</a></p>'
        )},
        {"href": "ch1.xhtml", "body": (
            '<h1 id="c1">Music at Night</h1>'
            "<p>A quiet essay on listening.</p>"
        )},
    ], title="Music at Night")
    state = _machine_translated_state("book.epub", source)
    state["pairs"][0]["target"] = "目录"
    state["pairs"][1]["target"] = "夜间音乐"
    state["pairs"][2]["target"] = "夜里的音乐"
    state["pairs"][3]["target"] = "一篇关于聆听的安静随笔。"

    data, report = build_translation_epub(state, source)
    files = _unzip(data)
    links = _toc_links_in_chapter(files, "EPUB/chapter-0001.xhtml")
    assert len(links) == 1, links
    href, toc_label = links[0]
    heading_text = _resolve_heading_text(files, href)
    assert heading_text == "夜里的音乐"
    assert toc_label == "夜里的音乐"
    assert "夜里的音乐" in _nav_labels(files)
    assert "夜里的音乐" in _ncx_labels(files)
    assert "夜间音乐" not in _nav_labels(files)
    assert report["synced_toc_label_count"] == 1


def test_explicit_href_with_minor_punctuation_difference_unifies():
    """#862 comment: explicit source href with minor punctuation difference unifies."""
    source = synthetic_epub([
        {"href": "toc.xhtml", "body": (
            "<h1>Contents</h1>"
            '<p><a href="ch1.xhtml#c1">All Summer in a Day</a></p>'
        )},
        {"href": "ch1.xhtml", "body": (
            '<h1 id="c1">All Summer in a Day.</h1>'
            "<p>It had been raining for seven years.</p>"
        )},
    ], title="Stories")
    state = _machine_translated_state("book.epub", source)
    state["pairs"][0]["target"] = "目录"
    state["pairs"][1]["target"] = "全在一个夏日"
    state["pairs"][2]["target"] = "夏日一日"
    state["pairs"][3]["target"] = "雨已经连续下了七年。"

    data, report = build_translation_epub(state, source)
    files = _unzip(data)
    links = _toc_links_in_chapter(files, "EPUB/chapter-0001.xhtml")
    assert len(links) == 1
    href, toc_label = links[0]
    assert _resolve_heading_text(files, href) == "夏日一日"
    assert toc_label == "夏日一日"
    assert "夏日一日" in _nav_labels(files)
    assert report["synced_toc_label_count"] == 1


def test_abbreviated_entries_and_generic_frontmatter_keep_their_own_labels():
    """Acceptance #2: abbreviated TOC labels and copyright/dedication labels stay distinct."""
    source = synthetic_epub([
        {"href": "toc.xhtml", "body": (
            "<h1>Contents</h1>"
            '<p><a href="ded.xhtml#d1">Dedication</a></p>'
            '<p><a href="copy.xhtml#cp1">Copyright</a></p>'
            '<p><a href="ch1.xhtml#c1">Ch. 1: Music</a></p>'
        )},
        {"href": "ded.xhtml", "body_attrs": 'epub:type="dedication"', "body": (
            '<h1 id="d1">Dedication</h1>'
            "<p>For my friends.</p>"
        )},
        {"href": "copy.xhtml", "body_attrs": 'epub:type="copyright-page"', "body": (
            '<h1 id="cp1">Copyright</h1>'
            "<p>All rights reserved.</p>"
        )},
        {"href": "ch1.xhtml", "body": (
            '<h1 id="c1">Chapter 1: Music at Night</h1>'
            "<p>Opening line.</p>"
        )},
    ], title="Frontmatter And Abbrev")
    state = _machine_translated_state("book.epub", source)
    state["pairs"][0]["target"] = "目录"
    state["pairs"][1]["target"] = "题献"
    state["pairs"][2]["target"] = "版权说明"
    state["pairs"][3]["target"] = "第一章：音乐（简）"
    state["pairs"][4]["target"] = "献词"
    state["pairs"][5]["target"] = "献给朋友们。"
    state["pairs"][6]["target"] = "版权页"
    state["pairs"][7]["target"] = "保留所有权利。"
    state["pairs"][8]["target"] = "第一章：夜里的音乐"
    state["pairs"][9]["target"] = "开篇第一句。"

    data, report = build_translation_epub(state, source)
    files = _unzip(data)
    links = _toc_links_in_chapter(files, "EPUB/chapter-0001.xhtml")
    assert len(links) == 3, links
    labels = [label for _href, label in links]
    assert labels == ["题献", "版权说明", "第一章：音乐（简）"]
    # Clicking each link still reaches its target heading
    assert _resolve_heading_text(files, links[0][0]) == "献词"
    assert _resolve_heading_text(files, links[1][0]) == "版权页"
    assert _resolve_heading_text(files, links[2][0]) == "第一章：夜里的音乐"
    assert report["synced_toc_label_count"] == 0


def test_duplicate_ambiguous_headings_are_not_merged():
    """Acceptance #3: duplicate headings without unique match must not be merged."""
    source = synthetic_epub([
        {"href": "toc.xhtml", "body": (
            "<h1>Contents</h1>"
            "<p>Interlude</p>"
            "<p>Interlude</p>"
        )},
        {"href": "ch1.xhtml", "body": (
            "<h1>Interlude</h1>"
            "<p>First interlude prose.</p>"
        )},
        {"href": "ch2.xhtml", "body": (
            "<h1>Interlude</h1>"
            "<p>Second interlude prose.</p>"
        )},
    ], title="Duplicate Headings")
    state = _machine_translated_state("book.epub", source)
    state["pairs"][0]["target"] = "目录"
    state["pairs"][1]["target"] = "幕间一"
    state["pairs"][2]["target"] = "幕间二"
    state["pairs"][3]["target"] = "插曲甲"
    state["pairs"][4]["target"] = "第一段正文。"
    state["pairs"][5]["target"] = "插曲乙"
    state["pairs"][6]["target"] = "第二段正文。"

    data, report = build_translation_epub(state, source)
    files = _unzip(data)
    ch1_xml = files["EPUB/chapter-0001.xhtml"].decode("utf-8")
    assert "幕间一" in ch1_xml
    assert "幕间二" in ch1_xml
    assert "插曲甲" not in ch1_xml
    assert "插曲乙" not in ch1_xml
    assert report["synced_toc_label_count"] == 0


def test_unlinked_plain_toc_matching_unique_heading_also_unifies():
    """Plain TOC without source <a> matched uniquely via _toc_links shares heading translation."""
    source = synthetic_epub([
        {"href": "toc.xhtml", "body": (
            "<h1>Contents</h1>"
            "<p>Music at Night</p>"
        )},
        {"href": "ch1.xhtml", "body": (
            "<h1>Music at Night</h1>"
            "<p>Body paragraph.</p>"
        )},
    ], title="Plain TOC")
    state = _machine_translated_state("book.epub", source)
    state["pairs"][0]["target"] = "目录"
    state["pairs"][1]["target"] = "夜间音乐"
    state["pairs"][2]["target"] = "夜里的音乐"
    state["pairs"][3]["target"] = "正文段落。"

    data, report = build_translation_epub(state, source)
    files = _unzip(data)
    links = _toc_links_in_chapter(files, "EPUB/chapter-0001.xhtml")
    assert len(links) == 1
    href, toc_label = links[0]
    assert toc_label == "夜里的音乐"
    assert _resolve_heading_text(files, href) == "夜里的音乐"
    assert "夜里的音乐" in _nav_labels(files)
    assert report["synced_toc_label_count"] == 1


def _human_curated_toc_source_and_state():
    source = synthetic_epub([
        {"href": "toc.xhtml", "body": (
            "<h1>Contents</h1>"
            '<p><a href="ch1.xhtml#c1">Music at Night</a></p>'
        )},
        {"href": "ch1.xhtml", "body": (
            '<h1 id="c1">Music at Night</h1>'
            "<p>A quiet essay on listening.</p>"
        )},
    ], title="Music at Night")
    state = _machine_translated_state("book.epub", source)
    state["pairs"][0]["target"] = "目录"
    state["pairs"][1]["target"] = "夜乐（人工定名）"
    state["pairs"][2]["target"] = "夜里的音乐"
    state["pairs"][3]["target"] = "一篇关于聆听的安静随笔。"
    return source, state


def test_human_edited_toc_entry_is_not_overridden_by_heading():
    """Human-edited TOC entries must keep their manual translation."""
    source, state = _human_curated_toc_source_and_state()
    state["pairs"][1]["human_edited"] = True
    state["pairs"][1]["target_provenance"] = "human_edit"

    data, report = build_translation_epub(state, source)
    files = _unzip(data)
    links = _toc_links_in_chapter(files, "EPUB/chapter-0001.xhtml")
    assert len(links) == 1
    href, toc_label = links[0]
    assert toc_label == "夜乐（人工定名）"
    assert _resolve_heading_text(files, href) == "夜里的音乐"
    assert report["synced_toc_label_count"] == 0


def test_human_accepted_toc_entry_is_not_overridden_by_heading():
    """Human-accepted / confirmed TOC entries must not be overwritten."""
    source, state = _human_curated_toc_source_and_state()
    state["pairs"][1]["human_accepted"] = True

    data, report = build_translation_epub(state, source)
    files = _unzip(data)
    links = _toc_links_in_chapter(files, "EPUB/chapter-0001.xhtml")
    assert len(links) == 1
    href, toc_label = links[0]
    assert toc_label == "夜乐（人工定名）"
    assert _resolve_heading_text(files, href) == "夜里的音乐"
    assert report["synced_toc_label_count"] == 0


def test_locked_or_provenance_human_toc_entry_is_not_overridden():
    """TOC entries marked via target_provenance or locked stay intact."""
    for marker in (
        {"target_provenance": "human_edit"},
        {"accepted_by_human": "editor"},
        {"review_status": "human_accepted"},
        {"locked": True},
    ):
        source, state = _human_curated_toc_source_and_state()
        state["pairs"][1].update(marker)
        data, report = build_translation_epub(state, source)
        files = _unzip(data)
        links = _toc_links_in_chapter(files, "EPUB/chapter-0001.xhtml")
        assert links[0][1] == "夜乐（人工定名）", marker
        assert report["synced_toc_label_count"] == 0
