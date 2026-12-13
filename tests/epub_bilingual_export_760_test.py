"""#760: Experimental bilingual alternating EPUB export (`bilingual.epub`).

Covers source-to-EPUB structure across EPUB/DOCX/PDF/TXT/Markdown, alternating
source-then-target paragraphs with BCP-47 `lang`/`xml:lang`/`dir`, target-only
TOC with secondary source headings (deduplicated when identical), dark-mode-safe
CSS, missing-translation and image preservation, delivery defaults/presets/bundle/
snapshot isolation, and Qt UI matrix/panel/dialogs round-trips.
"""
from __future__ import annotations

import io
import json
import os
import sys
from copy import deepcopy
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["FOLITH_QT_NONINTERACTIVE"] = "1"

import core  # noqa: E402
from epub_export_test import (  # noqa: E402
    XHTML,
    docx_source,
    illustration,
    pdf_source,
    synthetic_epub,
    translated_state,
    validate_package,
)
from folith.application import task_setup  # noqa: E402
from folith.epub import build_bilingual_epub, build_translation_epub  # noqa: E402

XML_LANG = "{http://www.w3.org/XML/1998/namespace}lang"
DC_NS = {"dc": "http://purl.org/dc/elements/1.1/"}
NCX_NS = {"n": "http://www.daisy.org/z3986/2005/ncx/"}


def _parse_all_xml_with_lxml_and_et(data: bytes) -> None:
    """Strict well-formed XML verification with both stdlib ET and lxml."""
    from lxml import etree

    validate_package(data)
    with ZipFile(io.BytesIO(data)) as archive:
        for name in archive.namelist():
            if name.endswith((".xhtml", ".ncx", ".opf", ".xml")):
                raw = archive.read(name)
                ET.fromstring(raw)
                etree.fromstring(raw)


def _chapter_elements(data: bytes, chapter_name: str) -> list[ET.Element]:
    with ZipFile(io.BytesIO(data)) as archive:
        root = ET.fromstring(archive.read(f"EPUB/{chapter_name}"))
    body = root.find("h:body", XHTML)
    assert body is not None
    return list(body)


def _local_tag(element: ET.Element) -> str:
    return element.tag.split("}", 1)[-1]


def test_docx_source_bilingual_epub_alternates_paragraphs_and_keeps_images_and_headings():
    source = docx_source()
    state = translated_state("illustrated.docx", source, target_lang="简体中文")
    state["source_lang"] = "English"
    before = deepcopy(state)

    data, report = build_bilingual_epub(state, source, job_id="docx-bi-760")
    assert state == before
    _parse_all_xml_with_lxml_and_et(data)

    assert report["mode"] == "bilingual"
    assert report["source_language"] == "en"
    assert report["language"] == "zh-CN"
    assert report["image_count"] == 1
    assert report["chapter_count"] == 2

    with ZipFile(io.BytesIO(data)) as archive:
        opf = ET.fromstring(archive.read("EPUB/content.opf"))
        title = opf.findtext(".//dc:title", namespaces=DC_NS)
        assert title and "双语" in title
        identifier = opf.findtext(".//dc:identifier", namespaces=DC_NS)
        assert identifier == "urn:folith:docx-bi-760:bilingual"
        languages = [node.text for node in opf.findall(".//dc:language", DC_NS)]
        assert languages == ["zh-CN", "en"]

        # TOC navigation and NCX only carry translated headings (no source heading clutter).
        nav = ET.fromstring(archive.read("EPUB/nav.xhtml"))
        nav_labels = ["".join(a.itertext()) for a in nav.findall(".//h:nav[@id='toc']//h:a", XHTML)]
        assert len(nav_labels) == 2
        assert all(label.startswith("译文") for label in nav_labels)
        ncx = ET.fromstring(archive.read("EPUB/toc.ncx"))
        ncx_labels = [node.text for node in ncx.findall(".//n:navLabel/n:text", NCX_NS)]
        assert ncx_labels == nav_labels

        # CSS includes muted/dark-mode compatible styles without hardcoded backgrounds.
        css = archive.read("EPUB/style.css").decode("utf-8")
        assert ".bilingual-source" in css
        assert ".bilingual-heading-source" in css
        assert ".bilingual-target" in css
        assert "0.92em" in css
        assert "opacity: 0.78" in css
        assert "border-inline-start" in css
        assert "@media (prefers-color-scheme: dark)" in css
        assert "background" not in css

        # Embedded PNG bytes are preserved unmodified.
        assert archive.read("EPUB/images/image-0001.png") == illustration()

    # Inspect chapter 1 element order:
    # h1 (target) -> p.bilingual-heading-source (source) ->
    # p.bilingual-source (2 sentences joined) -> p.bilingual-target (2 sentences joined) ->
    # figure/img -> caption source/target -> second paragraph source/target.
    elements = _chapter_elements(data, "chapter-0001.xhtml")
    assert _local_tag(elements[0]) == "h1"
    assert elements[0].get("id") == "unit-0"
    assert "译文1" in "".join(elements[0].itertext())

    assert _local_tag(elements[1]) == "p"
    assert elements[1].get("class") == "bilingual-heading-source"
    assert elements[1].get("lang") == "en"
    assert elements[1].get(XML_LANG) == "en"
    assert elements[1].get("dir") == "ltr"
    assert "Chapter 1: An Illustrated Book" in "".join(elements[1].itertext())

    assert elements[2].get("class") == "bilingual-source"
    assert elements[2].get("lang") == "en"
    assert elements[2].get(XML_LANG) == "en"
    assert elements[2].get("dir") == "ltr"
    src_p1 = "".join(elements[2].itertext())
    assert "The first paragraph describes the picture." in src_p1
    assert "It has two sentences." in src_p1

    assert elements[3].get("class") == "bilingual-target"
    assert elements[3].get("id") == "unit-1"
    assert elements[3].get("lang") == "zh-CN"
    assert elements[3].get(XML_LANG) == "zh-CN"
    assert elements[3].get("dir") == "ltr"
    tgt_p1 = "".join(elements[3].itertext())
    assert "译文2" in tgt_p1 and "译文3" in tgt_p1

    assert _local_tag(elements[4]) == "figure"


def test_epub_source_bilingual_epub_preserves_spine_toc_links_cover_and_dedups_identical_headings():
    cover_bytes = illustration()
    source = synthetic_epub(
        chapters=[
            {
                "href": "toc.xhtml",
                "body": (
                    "<h1>Contents</h1>"
                    '<p><a href="ch1.xhtml#c1">Chapter One</a></p>'
                    '<p><a href="ch2.xhtml#c2">Prologue</a></p>'
                ),
            },
            {
                "href": "ch1.xhtml",
                "body": (
                    '<h1 id="c1">Chapter One</h1>'
                    "<p>Dawn broke over the valley.</p>"
                    '<img src="img/pic.png" alt="valley"/>'
                ),
            },
            {
                "href": "ch2.xhtml",
                "body": (
                    '<h1 id="c2">Prologue</h1>'
                    "<p>The lantern stayed lit.</p>"
                ),
            },
        ],
        images={"img/cover.png": cover_bytes, "img/pic.png": illustration()},
        cover="img/cover.png",
        title="Valley Chronicles",
    )
    state = translated_state("valley.epub", source, target_lang="简体中文")
    state["source_lang"] = "en"
    for pair in state["pairs"]:
        if pair["source"] == "Contents":
            pair["target"] = "目录"
        elif pair["source"] == "Chapter One":
            pair["target"] = "第一章"
        elif pair["source"] == "Prologue":
            # Identical (ignoring case/whitespace) to source heading: must NOT duplicate.
            pair["target"] = "  prologue  "
        elif pair["source"] == "Dawn broke over the valley.":
            pair["target"] = "黎明照亮了山谷。"
        elif pair["source"] == "The lantern stayed lit.":
            pair["target"] = "提灯一直亮着。"

    data, report = build_bilingual_epub(state, source, job_id="epub-src-760")
    _parse_all_xml_with_lxml_and_et(data)
    assert report["has_cover"] is True
    assert report["linked_toc_count"] == 2

    with ZipFile(io.BytesIO(data)) as archive:
        opf = ET.fromstring(archive.read("EPUB/content.opf"))
        assert opf.findtext(".//dc:title", namespaces=DC_NS) == "Valley Chronicles（双语对照）"
        assert "EPUB/cover.xhtml" in archive.namelist()
        nav = ET.fromstring(archive.read("EPUB/nav.xhtml"))
        nav_labels = ["".join(a.itertext()) for a in nav.findall(".//h:nav[@id='toc']//h:a", XHTML)]
        assert nav_labels == ["封面", "目录", "第一章", "prologue"]

    # Chapter 1 (Contents): linked target paragraphs keep <a href="..."> while source precedes them.
    toc_elements = _chapter_elements(data, "chapter-0001.xhtml")
    assert any(
        el.get("class") == "bilingual-target" and el.find("h:a", XHTML) is not None
        for el in toc_elements
    )

    # Chapter 2 (Chapter One): translated heading + small source heading + body pair + image.
    ch2_elements = _chapter_elements(data, "chapter-0002.xhtml")
    assert _local_tag(ch2_elements[0]) == "h1" and "".join(ch2_elements[0].itertext()) == "第一章"
    assert ch2_elements[1].get("class") == "bilingual-heading-source"
    assert "".join(ch2_elements[1].itertext()) == "Chapter One"
    assert ch2_elements[2].get("class") == "bilingual-source"
    assert "".join(ch2_elements[2].itertext()) == "Dawn broke over the valley."
    assert ch2_elements[3].get("class") == "bilingual-target"
    assert "".join(ch2_elements[3].itertext()) == "黎明照亮了山谷。"
    assert _local_tag(ch2_elements[4]) == "figure"

    # Chapter 3 (Prologue): normalized source == target -> NO bilingual-heading-source emitted.
    ch3_elements = _chapter_elements(data, "chapter-0003.xhtml")
    assert _local_tag(ch3_elements[0]) == "h1"
    assert all(el.get("class") != "bilingual-heading-source" for el in ch3_elements)
    assert ch3_elements[1].get("class") == "bilingual-source"
    assert ch3_elements[2].get("class") == "bilingual-target"


@pytest.mark.parametrize("suffix,payload", [
    (".txt", b"First paragraph <alpha & beta>.\n\nSecond paragraph.\n"),
    (".md", b"First markdown paragraph.\n\nSecond markdown paragraph.\n"),
])
def test_txt_and_markdown_sources_export_bilingual_epub(suffix, payload):
    filename = f"novel{suffix}"
    state = translated_state(filename, payload, target_lang="简体中文")
    state["source_lang"] = "en"
    data, report = build_bilingual_epub(state, payload, job_id=f"text-{suffix.lstrip('.')}")
    _parse_all_xml_with_lxml_and_et(data)
    assert report["mode"] == "bilingual"

    elements = _chapter_elements(data, "chapter-0001.xhtml")
    classes = [el.get("class") for el in elements]
    assert classes == [
        "bilingual-source", "bilingual-target",
        "bilingual-source", "bilingual-target",
    ]
    assert "".join(elements[0].itertext()).startswith("First")
    assert "".join(elements[1].itertext()).startswith("译文1")


def test_pdf_source_bilingual_epub_keeps_images_and_captions():
    source = pdf_source()
    state = translated_state("illustrated.pdf", source, target_lang="简体中文")
    state["source_lang"] = "en"
    data, report = build_bilingual_epub(state, source, job_id="pdf-bi-760")
    _parse_all_xml_with_lxml_and_et(data)
    assert report["image_count"] == 1
    # #874 imports PDF captions as translatable pairs.
    assert report["original_caption_count"] == 0
    caption = next(pair for pair in state["pairs"] if "blue illustration" in pair["source"])

    elements = _chapter_elements(data, "chapter-0001.xhtml")
    tags_and_classes = [(_local_tag(el), el.get("class")) for el in elements]
    assert ("figure", None) in tags_and_classes
    assert ("p", "caption") not in tags_and_classes
    paragraphs = [(el.get("class"), "".join(el.itertext())) for el in elements]
    pos = paragraphs.index(("bilingual-source", caption["source"]))
    assert paragraphs[pos + 1] == ("bilingual-target", caption["target"])
    assert ("p", "bilingual-source") in tags_and_classes
    assert ("p", "bilingual-target") in tags_and_classes


def test_language_tags_fallback_to_und_and_rtl_direction_is_per_paragraph():
    payload = "مرحبا بالعالم في هذا الفصل.\n\nفقرة ثانية.\n".encode("utf-8")
    state = translated_state("arabic.txt", payload, target_lang="English")
    # Missing source_lang -> lang="und", yet Arabic text still resolves dir="rtl".
    state.pop("source_lang", None)
    state["pairs"][0]["target"] = "Hello world in this chapter."
    state["pairs"][1]["target"] = "Second paragraph."

    data, report = build_bilingual_epub(state, payload, job_id="rtl-und")
    _parse_all_xml_with_lxml_and_et(data)
    assert report["source_language"] == "und"
    assert report["language"] == "en"
    elements = _chapter_elements(data, "chapter-0001.xhtml")
    assert elements[0].get("class") == "bilingual-source"
    assert elements[0].get("lang") == "und"
    assert elements[0].get(XML_LANG) == "und"
    assert elements[0].get("dir") == "rtl"
    assert elements[1].get("class") == "bilingual-target"
    assert elements[1].get("lang") == "en"
    assert elements[1].get(XML_LANG) == "en"
    assert elements[1].get("dir") == "ltr"

    # Unrecognized source_lang also falls back to "und".
    state["source_lang"] = "Not A Real Language??"
    data2, report2 = build_bilingual_epub(state, payload, job_id="rtl-bad")
    _parse_all_xml_with_lxml_and_et(data2)
    assert report2["source_language"] == "und"

    # English source -> Arabic target: source is ltr/en, target is rtl/ar.
    en_payload = b"The desert wind whispered.\n"
    en_state = translated_state("desert.txt", en_payload, target_lang="阿拉伯语")
    en_state["source_lang"] = "English"
    en_state["pairs"][0]["target"] = "همست رياح الصحراء."
    ar_data, ar_report = build_bilingual_epub(en_state, en_payload, job_id="en-to-ar")
    _parse_all_xml_with_lxml_and_et(ar_data)
    assert ar_report["source_language"] == "en"
    assert ar_report["language"] == "ar"
    assert ar_report["direction"] == "rtl"
    ar_elements = _chapter_elements(ar_data, "chapter-0001.xhtml")
    assert ar_elements[0].get("lang") == "en" and ar_elements[0].get("dir") == "ltr"
    assert ar_elements[1].get("lang") == "ar" and ar_elements[1].get("dir") == "rtl"
    with ZipFile(io.BytesIO(ar_data)) as archive:
        opf = ET.fromstring(archive.read("EPUB/content.opf"))
        assert "(ثنائي اللغة)" in (opf.findtext(".//dc:title", namespaces=DC_NS) or "")


def test_missing_translation_and_xml_escaping_in_bilingual_epub():
    from docx import Document

    doc = Document()
    doc.add_heading('Chapter 1 <Alpha & "Beta">', level=1)
    doc.add_paragraph('First <tag & "quote">.')
    doc.add_paragraph("Paragraph awaiting translation.")
    buf = io.BytesIO()
    doc.save(buf)
    source = buf.getvalue()

    state = translated_state("missing.docx", source, target_lang="简体中文")
    state["source_lang"] = "English"
    state["pairs"][1]["target"] = '<escaped & target> 😀'
    state["pairs"][2]["target"] = ""

    data, report = build_bilingual_epub(state, source, job_id="missing-760")
    _parse_all_xml_with_lxml_and_et(data)
    assert report["missing_translation_count"] == 1

    elements = _chapter_elements(data, "chapter-0001.xhtml")
    missing_indices = [i for i, el in enumerate(elements) if el.get("class") == "missing"]
    assert len(missing_indices) == 1
    idx = missing_indices[0]
    assert elements[idx].get("aria-label") == "尚无译文"
    assert idx > 0 and elements[idx - 1].get("class") == "bilingual-source"
    assert "Paragraph awaiting translation." in "".join(elements[idx - 1].itertext())
    assert any('<tag & "quote">' in "".join(el.itertext()) for el in elements)
    assert any("<escaped & target> 😀" in "".join(el.itertext()) for el in elements)


def test_default_config_off_excluded_from_presets_and_bundle_snapshot_roundtrip(tmp_path, monkeypatch):
    from folith.qt import delivery_panel, engine_config

    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)

    # Defaults are False everywhere and excluded from every preset & new-task default.
    assert core.DELIVERY_CONFIG_DEFAULTS["deliver_bilingual_epub"] is False
    assert core.default_delivery_config()["deliver_bilingual_epub"] is False
    assert engine_config.EngineConfig().deliver_bilingual_epub is False
    assert task_setup.default_new_task_delivery()["deliver_bilingual_epub"] is False
    for preset_name, preset in task_setup.DELIVERY_PRESETS.items():
        assert "deliver_bilingual_epub" not in preset["outputs"], preset_name
    for preset_name, cfg in task_setup.DELIVERY_PRESET_CONFIGS.items():
        assert cfg["deliver_bilingual_epub"] is False, preset_name

    # Delivery panel classifies bilingual.epub under bilingual and its report under technical.
    assert delivery_panel.asset_group("bilingual.epub") == ("bilingual", "file-text")
    assert delivery_panel.asset_group("bilingual_epub_export_report.json") == (
        delivery_panel.TECHNICAL_KEY, "file-code")

    # Enabling deliver_bilingual_epub alone builds bilingual.epub without translation.epub.
    source = docx_source()
    state = translated_state("bundle.docx", source, target_lang="简体中文")
    state["source_lang"] = "English"
    only_bi = {key: False for key in core.default_delivery_config()}
    only_bi["deliver_bilingual_epub"] = True
    state["delivery_config"] = only_bi
    core.save_source("bilingual-only", source)
    core.save_job_state("bilingual-only", state)

    bundle = core.build_delivery_assets("bilingual-only", state)
    assert set(bundle) == {
        "bilingual.epub",
        "bilingual_epub_export_report.json",
        "delivery_manifest.json",
    }
    _parse_all_xml_with_lxml_and_et(bundle["bilingual.epub"])
    report = json.loads(bundle["bilingual_epub_export_report.json"])
    assert report["mode"] == "bilingual"
    assert report["image_count"] == 1

    # Enabling both plain and bilingual EPUB builds two independent EPUB files in one snapshot.
    both = dict(only_bi, deliver_epub=True)
    state["delivery_config"] = both
    core.save_job_state("bilingual-only", state)
    snapshot = core.create_delivery_snapshot("bilingual-only", state)
    assets = core.delivery_snapshot_assets("bilingual-only", snapshot["snapshot_version"])
    assert {"translation.epub", "epub_export_report.json",
            "bilingual.epub", "bilingual_epub_export_report.json"} <= set(assets)
    assert assets["translation.epub"] != assets["bilingual.epub"]
    _parse_all_xml_with_lxml_and_et(assets["translation.epub"])
    _parse_all_xml_with_lxml_and_et(assets["bilingual.epub"])

    # Plain translation.epub remains untouched and free of bilingual-source markup.
    plain_bytes, _ = build_translation_epub(state, source, job_id="plain-check")
    with ZipFile(io.BytesIO(plain_bytes)) as archive:
        ch1 = archive.read("EPUB/chapter-0001.xhtml").decode("utf-8")
        assert "bilingual-source" not in ch1

    # Missing source skips bilingual.epub in delivery_manifest without crashing the bundle.
    no_src_state = translated_state("nosrc.docx", source, target_lang="简体中文")
    no_src_state["delivery_config"] = dict(only_bi, deliver_plain_docx=True)
    core.save_job_state("bilingual-nosrc", no_src_state)
    nosrc_bundle = core.build_delivery_assets("bilingual-nosrc", no_src_state)
    assert "bilingual.epub" not in nosrc_bundle
    assert "translation.docx" in nosrc_bundle
    nosrc_manifest = json.loads(nosrc_bundle["delivery_manifest.json"])
    assert "bilingual.epub" in (nosrc_manifest.get("skipped_assets") or {})


@pytest.fixture(scope="module")
def qapp():
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def test_qt_delivery_selector_panel_and_dialogs_roundtrip_bilingual_epub(qapp, tmp_path, monkeypatch):
    from folith.qt import adapter, delivery_panel, dialogs, views
    from folith.qt.setup_panel import TaskSetupPanel
    from folith.qt.window import MainWindow

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("FOLITH_DESKTOP_DATA_DIR", str(data_dir))
    monkeypatch.setenv("FOLITH_OUTPUT_DIR", str(data_dir))
    monkeypatch.setenv("FOLITH_QT_SETTINGS_DIR", str(tmp_path / "settings"))
    monkeypatch.setattr(core, "OUTPUT_DIR", data_dir, raising=False)

    # 1. MainWindow & EngineDialog persistence & round-trip.
    assert "deliver_bilingual_epub" in MainWindow.DELIVERY_KEYS
    assert "deliver_bilingual_epub" in dialogs.EngineDialog.OWNED_FIELDS

    dialog = dialogs.EngineDialog(adapter.EngineConfig(), None, None)
    try:
        assert dialog.deliver_bilingual_epub_box.isChecked() is False
        assert "实验" in dialog.deliver_bilingual_epub_box.toolTip()
        dialog.deliver_bilingual_epub_box.setChecked(True)
        collected = dialog._collect()
        assert collected.deliver_bilingual_epub is True
    finally:
        dialog.deleteLater()

    # 2. TaskSetupPanel / DeliverySelector matrix cell & experimental marker.
    source_path = tmp_path / "novel.docx"
    source_path.write_bytes(docx_source())
    config = adapter.EngineConfig(target_lang="简体中文", deliver_bilingual_epub=True)
    job_id = adapter.import_documents([source_path], config)[0].job_id
    state = core.load_job_state(job_id) or {}
    assert state["delivery_config"]["deliver_bilingual_epub"] is True
    assert "bilingual.epub" in adapter.delivery_preview(job_id, config)["asset_names"]

    panel = TaskSetupPanel()
    panel.set_choices(adapter.setup_choices())
    try:
        panel.load(adapter.task_setup_view(adapter.EngineConfig(), job_id))
        selector = panel.delivery_selector
        cell = selector.cells[("bilingual", "EPUB")]
        assert cell.check is not None and cell.check.isEnabled()
        assert cell.check.isChecked() is False
        assert "实验" in cell.badge.text() and not cell.badge.isHidden()
        assert "实验" in cell.check.accessibleName()
        assert "实验" in cell.check.toolTip()

        selector.buttons["deliver_bilingual_epub"].click()
        payload = panel.payload()
        assert payload["delivery"]["deliver_bilingual_epub"] is True
        adapter.apply_task_setup(adapter.EngineConfig(), job_id, payload)
        assert core.load_job_state(job_id)["delivery_config"]["deliver_bilingual_epub"] is True
    finally:
        panel.deleteLater()

    # 3. DeliveryPanel supplement flow adds bilingual.epub into a new frozen snapshot.
    supp_path = tmp_path / "story.docx"
    supp_path.write_bytes(docx_source())
    supp_cfg = adapter.EngineConfig(target_lang="简体中文", deliver_epub=False, deliver_bilingual_epub=False)
    supp_job = adapter.import_documents([supp_path], supp_cfg)[0].job_id
    built = translated_state("story.docx", supp_path.read_bytes(), target_lang="简体中文")
    supp_state = core.load_job_state(supp_job) or {}
    supp_state.update(
        source_paras=built["source_paras"],
        paras=built["paras"],
        pairs=built["pairs"],
        segmentation=built["segmentation"],
        extraction_report=built["extraction_report"],
        source_lang="English",
        target_lang="简体中文",
        p1_done=True,
        p2_done=True,
        delivery_config=core.normalize_delivery_config(
            {"deliver_plain_docx": True, "deliver_bilingual_docx": False,
             "deliver_epub": False, "deliver_bilingual_epub": False,
             "deliver_terms_xlsx": False, "deliver_evidence": False}),
    )
    core.save_job_state(supp_job, supp_state)

    first = adapter.deliver(supp_job, supp_cfg)
    offered_keys = {item["key"] for item in adapter.supplementable_outputs(supp_job)}
    assert "deliver_bilingual_epub" in offered_keys

    bench = views.WorkbenchView()
    emitted: list[list[str]] = []
    bench.supplementRequested.connect(emitted.append)
    try:
        pane = bench.delivery
        view = adapter.delivery_supplement_view(supp_job, core.load_job_state(supp_job))
        pane.set_supplements(supp_job, view)
        pane.supplement_header.toggled.emit(True)
        pane.delivery_selector.buttons["deliver_bilingual_epub"].click()
        assert pane.supplement_button.isEnabled()
        pane.supplement_button.click()
        assert emitted == [["deliver_bilingual_epub"]]

        second = adapter.add_delivery_outputs(supp_job, emitted[0], supp_cfg)
        assert second["version"] == first["version"] + 1
        assets = core.delivery_snapshot_assets(supp_job, second["version"])
        assert "bilingual.epub" in assets
        _parse_all_xml_with_lxml_and_et(assets["bilingual.epub"])

        first_assets = core.delivery_snapshot_assets(supp_job, first["version"])
        assert "bilingual.epub" not in first_assets
        latest = next(
            item for item in core.list_delivery_snapshots(supp_job)
            if item.get("snapshot_version") == second["version"]
        )
        model = delivery_panel.build_model(latest)
        by_group = {group.key: [f.name for f in group.files] for group in model.groups}
        assert "bilingual.epub" in by_group.get("bilingual", [])
        assert model.technical is not None
        assert "bilingual_epub_export_report.json" in [f.name for f in model.technical.files]
    finally:
        bench.deleteLater()
        qapp.processEvents()
