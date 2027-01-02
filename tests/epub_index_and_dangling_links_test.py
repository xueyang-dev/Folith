"""#861 E4: Cross-file index multi-page links, hidden/excluded target stripping,
pre-write zero-dangling-href sanitization, and external inline-link fallback.
"""
from __future__ import annotations

import io
import zipfile
from urllib.parse import unquote
from xml.etree import ElementTree as ET

import core
from epub_export_test import synthetic_epub, translated_state
from folith.epub import build_translation_epub

XHTML = "{http://www.w3.org/1999/xhtml}"


def _unzip(data: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(data)) as book:
        return {name: book.read(name) for name in book.namelist()}


def _find_dangling_hrefs(files: dict[str, bytes]) -> list[tuple[str, str]]:
    ids_by_file: dict[str, set[str]] = {}
    for name, raw in files.items():
        if name.endswith(".xhtml"):
            root = ET.fromstring(raw)
            ids_by_file[name] = {str(el.get("id")) for el in root.iter() if el.get("id")}
    dangling: list[tuple[str, str]] = []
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
            if resolved not in files:
                dangling.append((name, href))
            elif sep and fragment and fragment not in ids_by_file.get(resolved, set()):
                dangling.append((name, href))
    return dangling


def _resolve_target(files: dict[str, bytes], source_file: str, href: str):
    base_dir = source_file.rsplit("/", 1)[0] if "/" in source_file else ""
    target_file, _sep, fragment = href.partition("#")
    target_file = unquote(target_file)
    resolved = f"{base_dir}/{target_file}" if target_file and base_dir else (target_file or source_file)
    root = ET.fromstring(files[resolved])
    for el in root.iter():
        if el.get("id") == fragment:
            return resolved, el
    return resolved, None


# ---------------------------------------------------------------------------
# 1. Cross-file index chapter (Alpha, 1, 2, 3) rewrites all page links in-place
# ---------------------------------------------------------------------------

def test_cross_file_index_multi_page_links_rewrite_in_place_to_chapter_units():
    source = synthetic_epub([
        {"href": "ch1.xhtml", "body": (
            '<h1>Chapter 1</h1>'
            '<p id="a1">First appearance of Alpha in chapter one.</p>'
        )},
        {"href": "ch2.xhtml", "body": (
            '<h1>Chapter 2</h1>'
            '<p id="a2">Second appearance of Alpha in chapter two.</p>'
        )},
        {"href": "ch3.xhtml", "body": (
            '<h1>Chapter 3</h1>'
            '<p id="a3">Third appearance of Alpha in chapter three.</p>'
        )},
        {"href": "index.xhtml", "body": (
            '<h1>Index</h1>'
            '<p>Alpha, <a href="ch1.xhtml#a1">1</a>, <a href="ch2.xhtml#a2">2</a>, <a href="ch3.xhtml#a3">3</a></p>'
        )},
    ], title="Indexed Treatise")
    state = translated_state("book.epub", source)
    translations = [
        "第一章",
        "阿尔法在第一章首次出现。",
        "第二章",
        "阿尔法在第二章再次出现。",
        "第三章",
        "阿尔法在第三章第三次出现。",
        "索引",
        "阿尔法，1，2，3",
    ]
    for pair, tgt in zip(state["pairs"], translations):
        pair["target"] = tgt

    epub_bytes, report = build_translation_epub(state, source)
    files = _unzip(epub_bytes)
    assert _find_dangling_hrefs(files) == []

    # Index chapter is chapter-0004.xhtml
    idx_root = ET.fromstring(files["EPUB/chapter-0004.xhtml"])
    anchors = list(idx_root.iter(f"{XHTML}a"))
    assert len(anchors) == 3, ET.tostring(idx_root, encoding="unicode")
    assert ["".join(a.itertext()) for a in anchors] == ["1", "2", "3"]
    assert all("inline-link-appended" not in str(a.get("class") or "") for a in anchors)
    assert report["inline_link_in_place_count"] == 3
    assert report["inline_link_inferred_count"] == 0

    expected_targets = ["首次出现", "再次出现", "第三次出现"]
    for a, expected_phrase in zip(anchors, expected_targets):
        href = str(a.get("href") or "")
        assert href.startswith("chapter-000") and "#unit-" in href, href
        _file, target_el = _resolve_target(files, "EPUB/chapter-0004.xhtml", href)
        assert target_el is not None
        assert expected_phrase in "".join(target_el.itertext())


# ---------------------------------------------------------------------------
# 2. Hidden or excluded target paragraphs strip links safely & report unmapped_target_links
# ---------------------------------------------------------------------------

def test_hidden_and_excluded_link_targets_strip_links_and_report_unmapped_target_links():
    css = ".secret { display: none; }\n"
    source = synthetic_epub(
        [
            {"href": "ch1.xhtml", "stylesheet": "styles.css", "body": (
                '<h1>Chapter 1</h1>'
                '<p>See <a href="ch2.xhtml#hid">hidden appendix</a> and '
                '<a href="ch2.xhtml#exc">excluded appendix</a> for details.</p>'
            )},
            {"href": "ch2.xhtml", "stylesheet": "styles.css", "body": (
                '<h1>Chapter 2</h1>'
                '<p id="hid" class="secret">Secret hidden paragraph.</p>'
                '<p id="exc">Paragraph that user excluded from translation.</p>'
                '<p>Visible closing paragraph.</p>'
            )},
        ],
        stylesheets={"styles.css": css},
        title="Hidden And Excluded Targets",
    )
    state = translated_state("book.epub", source)
    # Exclude the "exc" paragraph by leaving its target empty (or marking excluded)
    for pair in state["pairs"]:
        if "excluded from translation" in pair["source"]:
            pair["target"] = ""
            pair["excluded"] = True
        elif "See hidden appendix" in pair["source"]:
            pair["target"] = "详见hidden appendix与excluded appendix。"

    epub_bytes, report = build_translation_epub(state, source)
    files = _unzip(epub_bytes)
    assert _find_dangling_hrefs(files) == []

    ch1_xml = files["EPUB/chapter-0001.xhtml"].decode("utf-8")
    # Plain text preserved, broken <a> tags stripped
    assert "hidden appendix" in ch1_xml
    assert "excluded appendix" in ch1_xml
    ch1_root = ET.fromstring(files["EPUB/chapter-0001.xhtml"])
    assert list(ch1_root.iter(f"{XHTML}a")) == []

    # Both hidden and excluded targets must be recorded in unmapped_target_links & unmapped_links
    unmapped_targets = report.get("unmapped_target_links") or []
    assert len(unmapped_targets) >= 2, report
    reasons = {item.get("reason") for item in unmapped_targets}
    assert "target_hidden" in reasons
    assert any(r in reasons for r in ("inline_link_target_not_exported", "target_not_exported"))
    assert report["unmapped_link_count"] >= 2


# ---------------------------------------------------------------------------
# 3. Pre-write static closed-loop validator strips dangling hrefs, keeps text, never fails export
# ---------------------------------------------------------------------------

def test_static_dangling_href_validator_strips_links_preserves_text_and_reports():
    from folith.epub import sanitize_epub_internal_hrefs

    ch1_body = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">'
        '<head><title>Ch1</title></head><body>'
        '<p id="unit-0">Valid <a href="chapter-0001.xhtml#unit-1">good link</a>, '
        'broken <a href="chapter-0001.xhtml#unit-999"><em>bad fragment</em> text</a>, '
        'missing <a href="chapter-0099.xhtml#unit-0">missing file</a>, '
        'and external <a href="https://example.org/doc">ext</a>.</p>'
        '<p id="unit-1">Target paragraph.</p>'
        '</body></html>'
    )
    files = {"chapter-0001.xhtml": ch1_body.encode("utf-8")}
    removed = sanitize_epub_internal_hrefs(files)
    assert len(removed) == 2
    assert _find_dangling_hrefs(files) == []

    root = ET.fromstring(files["chapter-0001.xhtml"])
    full_text = "".join(root.itertext())
    assert "bad fragment text" in full_text
    assert "missing file" in full_text
    assert "<em>bad fragment</em>" in files["chapter-0001.xhtml"].decode("utf-8")
    remaining_hrefs = [a.get("href") for a in root.iter(f"{XHTML}a")]
    assert remaining_hrefs == ["chapter-0001.xhtml#unit-1", "https://example.org/doc"]


# ---------------------------------------------------------------------------
# 4. Unmatchable external inline link falls back to paragraph-end ↗ + title & warning
# ---------------------------------------------------------------------------

def test_unmatchable_external_inline_link_appends_arrow_with_title_and_warning():
    source = synthetic_epub([
        {"href": "ch1.xhtml", "body": (
            '<h1>Chapter 1</h1>'
            '<p>Read the report by <a href="https://example.org/who">World Health Organization</a> today.</p>'
        )},
    ], title="External Link Fallback")
    state = translated_state("book.epub", source)
    state["pairs"][0]["target"] = "第一章"
    state["pairs"][1]["target"] = "请阅读世界卫生组织今日发布的报告。"

    epub_bytes, report = build_translation_epub(state, source)
    files = _unzip(epub_bytes)
    assert _find_dangling_hrefs(files) == []

    ch1_root = ET.fromstring(files["EPUB/chapter-0001.xhtml"])
    anchors = list(ch1_root.iter(f"{XHTML}a"))
    assert len(anchors) == 1
    a = anchors[0]
    assert a.get("href") == "https://example.org/who"
    assert a.get("title") == "World Health Organization"
    assert "".join(a.itertext()) == "↗"
    assert "inline-link-appended" in str(a.get("class") or "")
    assert report["inline_link_inferred_count"] == 1
    assert report["inline_links_inferred"]
    assert any("↗" in w for w in report["warnings"])


# ---------------------------------------------------------------------------
# 5. Legacy task re-export succeeds without error and with zero dangling hrefs
# ---------------------------------------------------------------------------

def test_legacy_task_reexport_succeeds_cleanly_with_zero_dangling_hrefs():
    source = synthetic_epub([
        {"href": "ch1.xhtml", "body": (
            '<h1>Chapter 1</h1>'
            '<p id="p1">Legacy body paragraph citing <a href="ch2.xhtml#p2">Chapter 2</a>.</p>'
        )},
        {"href": "ch2.xhtml", "body": (
            '<h1>Chapter 2</h1>'
            '<p id="p2">Legacy second chapter body.</p>'
        )},
    ], title="Legacy Reexport")
    legacy_state = core.new_job_state("legacy.epub")
    legacy_state.update({
        "job_id": "job-e4-legacy",
        "source_lang": "English",
        "target_lang": "简体中文",
        "source_paras": [
            "Chapter 1",
            "Legacy body paragraph citing Chapter 2.",
            "Chapter 2",
            "Legacy second chapter body.",
        ],
        "source_paragraphs": [
            "Chapter 1",
            "Legacy body paragraph citing Chapter 2.",
            "Chapter 2",
            "Legacy second chapter body.",
        ],
        "paras": [
            "Chapter 1",
            "Legacy body paragraph citing Chapter 2.",
            "Chapter 2",
            "Legacy second chapter body.",
        ],
        "pairs": [
            {"source": "Chapter 1", "target": "第一章"},
            {"source": "Legacy body paragraph citing Chapter 2.", "target": "引用第二章的旧正文段落。"},
            {"source": "Chapter 2", "target": "第二章"},
            {"source": "Legacy second chapter body.", "target": "旧第二章正文。"},
        ],
        "extraction_report": {"chapters": 2},
    })
    epub_bytes, report = build_translation_epub(legacy_state, source)
    files = _unzip(epub_bytes)
    assert _find_dangling_hrefs(files) == []
    assert report["dangling_links_removed_count"] == 0
    assert report["chapter_count"] == 2


def test_delivery_bundle_passes_its_note_list_to_the_epub_export(monkeypatch):
    import core
    from folith.engine import document_export

    seen = {}
    monkeypatch.setattr(document_export, "append_epub_delivery_assets",
                        lambda *_args, **kwargs: seen.update(kwargs))
    state = core.new_job_state("book.epub")
    state.update(paras=["Text."], pairs=[{"source": "Text.", "target": "正文。"}],
                 p1_done=True, p2_done=True, delivery_config={"deliver_epub": True})
    core._delivery_asset_bundle("epub-notes", state, "简体中文", "", "")
    assert isinstance(seen.get("renderer_notes"), list)
