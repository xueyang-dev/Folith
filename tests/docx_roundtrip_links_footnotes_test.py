"""DOCX original-format write-back preserves hyperlinks and footnote references
for ordinary plain-text translations, and keeps delivery non-fatal on failure.
"""
from __future__ import annotations

import io
import json
import re
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest
from docx import Document
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

import core
from folith.docx_roundtrip import (
    TagQAError,
    build_roundtrip_docx,
    verify_roundtrip_docx,
)

FIXTURES = Path(__file__).parent / "fixtures" / "docx_contract"
W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
TAG_HYPERLINK = f"{{{W_NS}}}hyperlink"
TAG_FOOTNOTE_REF = f"{{{W_NS}}}footnoteReference"
TAG_BOOKMARK_START = f"{{{W_NS}}}bookmarkStart"
TAG_BOOKMARK_END = f"{{{W_NS}}}bookmarkEnd"
TAG_FOOTNOTE = f"{{{W_NS}}}footnote"


@pytest.fixture()
def data_env(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setattr(core, "OUTPUT_DIR", data_dir, raising=False)
    return data_dir


def _run_plain_pipeline(
    job_id: str,
    filename: str,
    source: bytes,
    target_for,
    *,
    plain_docx: bool = True,
    original_docx: bool = True,
) -> tuple[dict, dict]:
    """Import -> plain translation pairs (no manual XML tags) -> full delivery."""
    raw, _warnings, report = core.extract_document_paragraphs_with_report(filename, source)
    state = core.new_job_state(filename)
    state["source_paras"] = raw
    units, _seg = core._apply_source_segmentation(state, raw, mode="sentence")
    state.update(
        paras=units,
        extraction_report=report,
        target_lang="简体中文",
        p1_done=True,
        p2_done=True,
        pairs=[
            {"source": u, "target": target_for(u), "reviewed": True}
            for u in units
        ],
        delivery_config={
            "deliver_plain_docx": plain_docx,
            "deliver_original_docx": original_docx,
            "deliver_bilingual_docx": False,
            "deliver_terms_xlsx": False,
            "deliver_evidence": False,
        },
    )
    core.save_job_state(job_id, state)
    core.save_source(job_id, source)
    bundle = core.build_delivery_assets(job_id, state)
    return state, bundle


def _combined_link_and_footnote_docx() -> bytes:
    """In-memory DOCX with hyperlink (external + internal) and footnote in the same paragraph."""
    doc = Document()
    doc.add_heading("Combined Fidelity Test", level=1)

    p = doc.add_paragraph("Read ")
    r_id = p.part.relate_to("https://example.com/spec", RT.HYPERLINK, is_external=True)
    hl_ext = OxmlElement("w:hyperlink")
    hl_ext.set(qn("r:id"), r_id)
    r1 = OxmlElement("w:r")
    t1 = OxmlElement("w:t")
    t1.text = "Spec Guide"
    r1.append(t1)
    hl_ext.append(r1)
    p._p.append(hl_ext)

    p.add_run(" and ")
    hl_int = OxmlElement("w:hyperlink")
    hl_int.set(qn("w:anchor"), "sec_notes")
    r2 = OxmlElement("w:r")
    t2 = OxmlElement("w:t")
    t2.text = "Notes Section"
    r2.append(t2)
    hl_int.append(r2)
    p._p.append(hl_int)
    p.add_run(" carefully.")

    p_bm = doc.add_paragraph()
    bm_start = OxmlElement("w:bookmarkStart")
    bm_start.set(qn("w:id"), "77")
    bm_start.set(qn("w:name"), "sec_notes")
    bm_end = OxmlElement("w:bookmarkEnd")
    bm_end.set(qn("w:id"), "77")
    p_bm._p.append(bm_start)
    p_bm.add_run("Notes Section Heading")
    p_bm._p.append(bm_end)

    raw_buf = io.BytesIO()
    doc.save(raw_buf)

    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(raw_buf.getvalue()), "r") as zin, zipfile.ZipFile(out, "w") as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "[Content_Types].xml":
                data = data.replace(
                    b"</Types>",
                    b'<Override PartName="/word/footnotes.xml" '
                    b'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.footnotes+xml"/>'
                    b"</Types>",
                )
            elif item.filename == "word/_rels/document.xml.rels":
                data = data.replace(
                    b"</Relationships>",
                    b'<Relationship Id="rIdFn55" '
                    b'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/footnotes" '
                    b'Target="footnotes.xml"/></Relationships>',
                )
            elif item.filename == "word/document.xml":
                data = data.replace(
                    b" carefully.</w:t></w:r>",
                    b' carefully.</w:t></w:r>'
                    b'<w:r><w:rPr><w:rStyle w:val="FootnoteReference"/></w:rPr>'
                    b'<w:footnoteReference w:id="1"/></w:r>',
                )
            zout.writestr(item, data)
        zout.writestr(
            "word/footnotes.xml",
            (
                b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                b'<w:footnotes xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                b'<w:footnote w:type="separator" w:id="-1"><w:p><w:r><w:separator/></w:r></w:p></w:footnote>'
                b'<w:footnote w:type="continuationSeparator" w:id="0">'
                b'<w:p><w:r><w:continuationSeparator/></w:r></w:p></w:footnote>'
                b'<w:footnote w:id="1"><w:p><w:r><w:t>Combined footnote body.</w:t></w:r></w:p></w:footnote>'
                b"</w:footnotes>"
            ),
        )
    return out.getvalue()


def test_docx_hyperlinks_fixture_plain_translation_preserves_links_rels_and_bookmarks(data_env):
    """docx-hyperlinks.docx through full pipeline: matched span wraps text, translated span appends."""
    source = (FIXTURES / "docx-hyperlinks.docx").read_bytes()
    translations = {
        "Hyperlink Fidelity Test": "超链接保真测试",
        # Keeps original link label 'Example Documentation' -> should wrap that exact span
        "Visit the official documentation at Example Documentation for technical details.":
            "请访问官方文档 Example Documentation 查看技术细节。",
        # Translates link label 'internal compliance guidelines' -> should append at paragraph end
        "See internal compliance guidelines for operational rules.":
            "请参阅内部合规指南了解操作规则。",
        "Compliance Procedures": "合规流程",
    }
    _state, bundle = _run_plain_pipeline(
        "ag14-links", "docx-hyperlinks.docx", source,
        lambda u: translations.get(u, f"译：{u}"),
    )
    assert "original_format.docx" in bundle
    assert "translation.docx" in bundle
    out_bytes = bundle["original_format.docx"]
    report = json.loads(bundle["original_format_report.json"])

    assert verify_roundtrip_docx(source, out_bytes, report=report)["passed"]

    with zipfile.ZipFile(io.BytesIO(source)) as src_zf, zipfile.ZipFile(io.BytesIO(out_bytes)) as out_zf:
        assert src_zf.read("word/_rels/document.xml.rels") == out_zf.read("word/_rels/document.xml.rels")
        out_doc = ET.fromstring(out_zf.read("word/document.xml"))

    hyperlinks = out_doc.findall(f".//{TAG_HYPERLINK}")
    assert len(hyperlinks) == 2
    ext_link = next(h for h in hyperlinks if h.get(f"{{{R_NS}}}id") == "rId9")
    int_link = next(h for h in hyperlinks if h.get(f"{{{W_NS}}}anchor") == "sec_compliance")
    assert "".join(ext_link.itertext()) == "Example Documentation"
    assert "".join(int_link.itertext()) == "↗"
    assert int_link.get(f"{{{W_NS}}}tooltip") == "internal compliance guidelines"
    reopened = Document(io.BytesIO(out_bytes))
    assert "internal compliance guidelines" not in reopened.paragraphs[2].text

    bm_names = {b.get(f"{{{W_NS}}}name") for b in out_doc.findall(f".//{TAG_BOOKMARK_START}")}
    assert bm_names == {"sec_compliance"}
    assert len(out_doc.findall(f".//{TAG_BOOKMARK_END}")) == 1

    inferred = report.get("inferred_placements") or []
    by_id = {(item.get("id") or item.get("anchor")): item for item in inferred}
    assert by_id["rId9"]["placement"] == "matched_text"
    assert by_id["rId9"]["inferred"] is False
    assert by_id["sec_compliance"]["placement"] == "appended_at_end"
    assert by_id["sec_compliance"]["inferred"] is True
    assert by_id["sec_compliance"]["marker"] == "↗"

    # Delivery note counts only inferred (non-matched) links: 1 link, 0 footnotes
    manifest = json.loads(bundle["delivery_manifest.json"])
    assert {
        "code": "original_format_docx.inferred", "params": {"links": 1, "footnotes": 0},
    } in manifest["renderer_notes"]


def test_docx_footnotes_fixture_plain_translation_preserves_all_footnote_references(data_env):
    """docx-footnotes.docx through full pipeline keeps both w:footnoteReference elements and IDs."""
    source = (FIXTURES / "docx-footnotes.docx").read_bytes()
    translations = {
        "Academic Footnotes Test": "学术脚注测试",
        "Folith preserves academic footnotes throughout document lifecycle.":
            "Folith 在整个文档生命周期中保留学术脚注。",
        "Empirical verification requires independent audit.":
            "实证核验需要独立审计。",
    }
    _state, bundle = _run_plain_pipeline(
        "ag14-footnotes", "docx-footnotes.docx", source,
        lambda u: translations.get(u, f"译：{u}"),
    )
    assert "original_format.docx" in bundle
    out_bytes = bundle["original_format.docx"]
    report = json.loads(bundle["original_format_report.json"])

    assert verify_roundtrip_docx(source, out_bytes, report=report)["passed"]

    with zipfile.ZipFile(io.BytesIO(out_bytes)) as out_zf:
        out_doc = ET.fromstring(out_zf.read("word/document.xml"))
        out_fn = ET.fromstring(out_zf.read("word/footnotes.xml"))

    ref_ids = [el.get(f"{{{W_NS}}}id") for el in out_doc.findall(f".//{TAG_FOOTNOTE_REF}")]
    assert ref_ids == ["1", "2"]
    fn_ids = {el.get(f"{{{W_NS}}}id") for el in out_fn.findall(TAG_FOOTNOTE)}
    assert {"1", "2"} <= fn_ids

    inferred = report.get("inferred_placements") or []
    fn_inferred = [item for item in inferred if item.get("kind") == "footnoteReference"]
    assert [item["id"] for item in fn_inferred] == ["1", "2"]
    assert all(item["inferred"] is True for item in fn_inferred)


def test_docx_hyperlink_and_footnote_in_same_paragraph_both_preserved(data_env):
    """A single paragraph containing external link, internal anchor link, and footnote keeps all."""
    source = _combined_link_and_footnote_docx()
    translations = {
        "Combined Fidelity Test": "综合保真测试",
        "Read Spec Guide and Notes Section carefully.":
            "请仔细阅读 Spec Guide 与注释章节。",
        "Notes Section Heading": "注释章节标题",
    }
    _state, bundle = _run_plain_pipeline(
        "ag14-combined", "combined.docx", source,
        lambda u: translations.get(u, f"译：{u}"),
    )
    out_bytes = bundle["original_format.docx"]
    report = json.loads(bundle["original_format_report.json"])

    assert verify_roundtrip_docx(source, out_bytes, report=report)["passed"]

    with zipfile.ZipFile(io.BytesIO(source)) as src_zf, zipfile.ZipFile(io.BytesIO(out_bytes)) as out_zf:
        assert src_zf.read("word/_rels/document.xml.rels") == out_zf.read("word/_rels/document.xml.rels")
        out_doc = ET.fromstring(out_zf.read("word/document.xml"))
        out_fn = ET.fromstring(out_zf.read("word/footnotes.xml"))

    hyperlinks = out_doc.findall(f".//{TAG_HYPERLINK}")
    assert len(hyperlinks) == 2
    assert any(h.get(f"{{{R_NS}}}id") and "".join(h.itertext()) == "Spec Guide" for h in hyperlinks)
    int_link = next(h for h in hyperlinks if h.get(f"{{{W_NS}}}anchor") == "sec_notes")
    assert "".join(int_link.itertext()) == "↗"
    assert int_link.get(f"{{{W_NS}}}tooltip") == "Notes Section"
    reopened = Document(io.BytesIO(out_bytes))
    assert "Notes Section" not in reopened.paragraphs[1].text
    assert [el.get(f"{{{W_NS}}}id") for el in out_doc.findall(f".//{TAG_FOOTNOTE_REF}")] == ["1"]
    assert "sec_notes" in {b.get(f"{{{W_NS}}}name") for b in out_doc.findall(f".//{TAG_BOOKMARK_START}")}
    assert "1" in {el.get(f"{{{W_NS}}}id") for el in out_fn.findall(TAG_FOOTNOTE)}

    inferred = report.get("inferred_placements") or []
    assert any(item["kind"] == "hyperlink" and item["placement"] == "matched_text" for item in inferred)
    assert any(item["kind"] == "hyperlink" and item["anchor"] == "sec_notes"
               and item["placement"] == "appended_at_end" for item in inferred)
    assert any(item["kind"] == "footnoteReference" and item["id"] == "1" for item in inferred)

    manifest = json.loads(bundle["delivery_manifest.json"])
    # Spec Guide matched in-place (not counted); only sec_notes (1 link) + 1 footnote counted
    assert {
        "code": "original_format_docx.inferred", "params": {"links": 1, "footnotes": 1},
    } in manifest["renderer_notes"]


def test_tagged_target_still_uses_strict_tag_qa():
    """Targets that explicitly carry markup tags remain subject to strict TagQAError."""
    source = (FIXTURES / "docx-hyperlinks.docx").read_bytes()
    raw, _w, report = core.extract_document_paragraphs_with_report("docx-hyperlinks.docx", source)
    state = core.new_job_state("docx-hyperlinks.docx")
    state["source_paras"] = raw
    units, _ = core._apply_source_segmentation(state, raw, mode="sentence")
    state.update(
        paras=units, extraction_report=report, target_lang="简体中文",
        p1_done=True, p2_done=True,
        pairs=[
            {
                "source": u,
                "target": '<b>带标签但丢了链接</b>' if "Example Documentation" in u else u,
                "reviewed": True,
            }
            for u in units
        ],
    )
    with pytest.raises(TagQAError, match="缺失该超链接标签"):
        build_roundtrip_docx(state, source)


def test_original_docx_failure_does_not_abort_other_delivery_formats(data_env):
    """When original-format DOCX write-back fails, other formats still deliver and reason is disclosed."""
    source = (FIXTURES / "docx-hyperlinks.docx").read_bytes()
    raw, _w, report = core.extract_document_paragraphs_with_report("docx-hyperlinks.docx", source)
    state = core.new_job_state("docx-hyperlinks.docx")
    state["source_paras"] = raw
    units, _ = core._apply_source_segmentation(state, raw, mode="sentence")
    state.update(
        paras=units, extraction_report=report, target_lang="简体中文",
        p1_done=True, p2_done=True,
        # Trigger TagQAError in original-format write-back (explicit bad tag) while plain/bilingual succeed
        pairs=[
            {
                "source": u,
                "target": '<b>丢了链接</b>' if "Example Documentation" in u else f"译文：{u}",
                "reviewed": True,
            }
            for u in units
        ],
        delivery_config={
            "deliver_plain_docx": True,
            "deliver_bilingual_docx": True,
            "deliver_original_docx": True,
            "deliver_terms_xlsx": False,
            "deliver_evidence": False,
        },
    )
    core.save_job_state("ag14-nonfatal", state)
    core.save_source("ag14-nonfatal", source)

    bundle = core.build_delivery_assets("ag14-nonfatal", state)
    assert "translation.docx" in bundle
    assert "bilingual.docx" in bundle
    assert "original_format.docx" not in bundle
    assert "original_format_report.json" not in bundle

    manifest = json.loads(bundle["delivery_manifest.json"])
    skipped_reason = (manifest.get("skipped_assets") or {}).get("original_format.docx", "")
    assert "原格式 DOCX 回写失败" in skipped_reason
    assert "未用重建文档代替" in skipped_reason
    assert "TagQAError" in skipped_reason  # technical class name stays in manifest report
    assert {
        "code": "original_format_docx.failed", "params": {"reason": "tags"},
    } in manifest["renderer_notes"]
    assert "TagQAError" not in str(manifest["renderer_notes"])


def _whole_paragraph_toc_links_docx() -> bytes:
    """Synthetic DOCX whose TOC paragraphs are each a single whole-paragraph internal link."""
    doc = Document()
    for label, anchor in (("Introduction", "sec_intro"), ("Methods", "sec_methods")):
        p = doc.add_paragraph()
        hl = OxmlElement("w:hyperlink")
        hl.set(qn("w:anchor"), anchor)
        r = OxmlElement("w:r")
        t = OxmlElement("w:t")
        t.text = label
        r.append(t)
        hl.append(r)
        p._p.append(hl)
    for bm_id, (heading, anchor) in enumerate(
        (("Introduction", "sec_intro"), ("Methods", "sec_methods")), start=10
    ):
        p_h = doc.add_heading("", level=1)
        bm_s = OxmlElement("w:bookmarkStart")
        bm_s.set(qn("w:id"), str(bm_id))
        bm_s.set(qn("w:name"), anchor)
        bm_e = OxmlElement("w:bookmarkEnd")
        bm_e.set(qn("w:id"), str(bm_id))
        p_h._p.append(bm_s)
        p_h.add_run(heading)
        p_h._p.append(bm_e)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _inline_external_links_docx() -> bytes:
    """Synthetic DOCX with 1-link and 2-link paragraphs where link text is translated."""
    doc = Document()
    # Single inline external link
    p1 = doc.add_paragraph("Read ")
    r1 = p1.part.relate_to("https://example.com/guide", RT.HYPERLINK, is_external=True)
    hl1 = OxmlElement("w:hyperlink")
    hl1.set(qn("r:id"), r1)
    run1 = OxmlElement("w:r")
    t1 = OxmlElement("w:t")
    t1.text = "the guide"
    run1.append(t1)
    hl1.append(run1)
    p1._p.append(hl1)
    p1.add_run(" before you start.")

    # Two inline external links in the same paragraph
    p2 = doc.add_paragraph("Check ")
    r2 = p2.part.relate_to("https://example.com/a", RT.HYPERLINK, is_external=True)
    hl2 = OxmlElement("w:hyperlink")
    hl2.set(qn("r:id"), r2)
    run2 = OxmlElement("w:r")
    t2 = OxmlElement("w:t")
    t2.text = "first doc"
    run2.append(t2)
    hl2.append(run2)
    p2._p.append(hl2)
    p2.add_run(" and ")
    r3 = p2.part.relate_to("https://example.com/b", RT.HYPERLINK, is_external=True)
    hl3 = OxmlElement("w:hyperlink")
    hl3.set(qn("r:id"), r3)
    run3 = OxmlElement("w:r")
    t3 = OxmlElement("w:t")
    t3.text = "second doc"
    run3.append(t3)
    hl3.append(run3)
    p2._p.append(hl3)
    p2.add_run(" today.")

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def test_whole_paragraph_link_wraps_translated_text_without_appending_source(data_env):
    """TOC-style whole-paragraph link wraps translated text ('引言'/'方法') with zero source leak."""
    source = _whole_paragraph_toc_links_docx()
    translations = {"Introduction": "引言", "Methods": "方法"}
    _state, bundle = _run_plain_pipeline(
        "ag14-toc-whole", "toc.docx", source, lambda u: translations[u],
    )
    out_bytes = bundle["original_format.docx"]
    report = json.loads(bundle["original_format_report.json"])
    assert verify_roundtrip_docx(source, out_bytes, report=report)["passed"]

    reopened = Document(io.BytesIO(out_bytes))
    assert [p.text for p in reopened.paragraphs[:2]] == ["引言", "方法"]
    assert "Introduction" not in reopened.paragraphs[0].text
    assert "Methods" not in reopened.paragraphs[1].text

    with zipfile.ZipFile(io.BytesIO(out_bytes)) as zf:
        out_doc = ET.fromstring(zf.read("word/document.xml"))
    links = out_doc.findall(f".//{TAG_HYPERLINK}")
    assert [(h.get(f"{{{W_NS}}}anchor"), "".join(h.itertext())) for h in links] == [
        ("sec_intro", "引言"),
        ("sec_methods", "方法"),
    ]


def test_unmatched_inline_links_use_arrow_markers_and_tooltips_without_source_text(data_env):
    """Unmatched inline links append clickable '↗' markers with w:tooltip and zero source text leak."""
    source = _inline_external_links_docx()
    translations = {
        "Read the guide before you start.": "开始前请先阅读指南。",
        "Check first doc and second doc today.": "今天请检查两份文档。",
    }
    _state, bundle = _run_plain_pipeline(
        "ag14-inline-markers", "inline.docx", source, lambda u: translations[u],
    )
    out_bytes = bundle["original_format.docx"]
    report = json.loads(bundle["original_format_report.json"])
    assert verify_roundtrip_docx(source, out_bytes, report=report)["passed"]

    reopened = Document(io.BytesIO(out_bytes))
    assert reopened.paragraphs[0].text == "开始前请先阅读指南。↗"
    assert "the guide" not in reopened.paragraphs[0].text
    assert reopened.paragraphs[1].text == "今天请检查两份文档。↗↗"
    assert "first doc" not in reopened.paragraphs[1].text
    assert "second doc" not in reopened.paragraphs[1].text

    with zipfile.ZipFile(io.BytesIO(source)) as src_zf, zipfile.ZipFile(io.BytesIO(out_bytes)) as out_zf:
        assert src_zf.read("word/_rels/document.xml.rels") == out_zf.read("word/_rels/document.xml.rels")
        out_doc = ET.fromstring(out_zf.read("word/document.xml"))
    links = out_doc.findall(f".//{TAG_HYPERLINK}")
    assert ["".join(h.itertext()) for h in links] == ["↗", "↗", "↗"]
    assert [h.get(f"{{{W_NS}}}tooltip") for h in links] == ["the guide", "first doc", "second doc"]
    assert all(h.get(f"{{{R_NS}}}id") for h in links)

    inferred = report.get("inferred_placements") or []
    assert len(inferred) == 3
    assert all(item["inferred"] is True and item["placement"] == "appended_at_end" for item in inferred)
    manifest = json.loads(bundle["delivery_manifest.json"])
    assert {
        "code": "original_format_docx.inferred", "params": {"links": 3, "footnotes": 0},
    } in manifest["renderer_notes"]


def test_toc_row_preserves_tab_page_number_and_existing_tooltip(data_env):
    """TOC link keeps w:tab and page number; existing w:tooltip on a link is preserved."""
    doc = Document()
    # TOC line with link + w:tab + page number inside hyperlink, plus existing tooltip
    p_toc = doc.add_paragraph()
    hl_toc = OxmlElement("w:hyperlink")
    hl_toc.set(qn("w:anchor"), "sec_intro")
    hl_toc.set(qn("w:tooltip"), "Jump to Intro")
    r_title = OxmlElement("w:r")
    t_title = OxmlElement("w:t")
    t_title.text = "Introduction"
    r_title.append(t_title)
    r_tab = OxmlElement("w:r")
    r_tab.append(OxmlElement("w:tab"))
    r_page = OxmlElement("w:r")
    t_page = OxmlElement("w:t")
    t_page.text = "12"
    r_page.append(t_page)
    hl_toc.append(r_title)
    hl_toc.append(r_tab)
    hl_toc.append(r_page)
    p_toc._p.append(hl_toc)

    # Inline link with existing tooltip whose text is translated
    p_body = doc.add_paragraph("See ")
    rid = p_body.part.relate_to("https://example.com/custom", RT.HYPERLINK, is_external=True)
    hl_body = OxmlElement("w:hyperlink")
    hl_body.set(qn("r:id"), rid)
    hl_body.set(qn("w:tooltip"), "Custom Author Tip")
    r_b = OxmlElement("w:r")
    t_b = OxmlElement("w:t")
    t_b.text = "handbook"
    r_b.append(t_b)
    hl_body.append(r_b)
    p_body._p.append(hl_body)
    p_body.add_run(" now.")

    buf = io.BytesIO()
    doc.save(buf)
    source = buf.getvalue()

    translations = {
        "Introduction 12": "引言 12",
        "See handbook now.": "现在请查看手册。",
    }
    _state, bundle = _run_plain_pipeline(
        "ag14-toc-tab", "toc_tab.docx", source, lambda u: translations[u],
    )
    out_bytes = bundle["original_format.docx"]
    with zipfile.ZipFile(io.BytesIO(out_bytes)) as zf:
        out_doc = ET.fromstring(zf.read("word/document.xml"))
    links = out_doc.findall(f".//{TAG_HYPERLINK}")
    assert len(links) == 2
    # TOC link kept <w:tab/>, page number 12, translated title, and original tooltip
    assert links[0].get(f"{{{W_NS}}}tooltip") == "Jump to Intro"
    assert links[0].find(f".//{{{W_NS}}}tab") is not None
    assert "".join(links[0].itertext()) == "引言12"
    # Inline link kept existing tooltip instead of overwriting with "handbook"
    assert "".join(links[1].itertext()) == "↗"
    assert links[1].get(f"{{{W_NS}}}tooltip") == "Custom Author Tip"


def test_angle_brackets_like_generics_and_comparisons_export_without_tag_qa_error(data_env):
    """Plain text containing List<String> or a < b && c > d is escaped, not treated as markup."""
    doc = Document()
    doc.add_paragraph("Use List<String> and check a < b && c > d.")
    buf = io.BytesIO()
    doc.save(buf)
    source = buf.getvalue()

    _state, bundle = _run_plain_pipeline(
        "ag14-angles", "angles.docx", source,
        lambda _u: "使用 List<String> 并检查 a < b && c > d。",
    )
    assert "original_format.docx" in bundle
    reopened = Document(io.BytesIO(bundle["original_format.docx"]))
    assert reopened.paragraphs[0].text == "使用 List<String> 并检查 a < b && c > d。"

    # Broken allowed tag still raises TagQAError
    raw, _w, rep = core.extract_document_paragraphs_with_report("angles.docx", source)
    bad_state = core.new_job_state("angles.docx")
    bad_state["source_paras"] = raw
    units, _ = core._apply_source_segmentation(bad_state, raw, mode="sentence")
    bad_state.update(
        paras=units, extraction_report=rep, target_lang="简体中文",
        p1_done=True, p2_done=True,
        pairs=[{"source": units[0], "target": "这是<b>未闭合标签", "reviewed": True}],
    )
    with pytest.raises(TagQAError, match="未闭合或嵌套错误"):
        build_roundtrip_docx(bad_state, source)


def test_inplace_matching_requires_word_boundaries_and_rejects_single_chars(data_env):
    """Latin/digit links require word boundaries; single-character links always go to '↗'."""
    doc = Document()
    # "API" inside "RAPID" must NOT match; single-char "a" must NOT match
    p1 = doc.add_paragraph("Use ")
    r1 = p1.part.relate_to("https://example.com/api", RT.HYPERLINK, is_external=True)
    hl1 = OxmlElement("w:hyperlink")
    hl1.set(qn("r:id"), r1)
    run1 = OxmlElement("w:r")
    t1 = OxmlElement("w:t")
    t1.text = "API"
    run1.append(t1)
    hl1.append(run1)
    p1._p.append(hl1)
    p1.add_run(" and ")
    r2 = p1.part.relate_to("https://example.com/a", RT.HYPERLINK, is_external=True)
    hl2 = OxmlElement("w:hyperlink")
    hl2.set(qn("r:id"), r2)
    run2 = OxmlElement("w:r")
    t2 = OxmlElement("w:t")
    t2.text = "a"
    run2.append(t2)
    hl2.append(run2)
    p1._p.append(hl2)
    p1.add_run(" end.")

    buf = io.BytesIO()
    doc.save(buf)
    source = buf.getvalue()

    _state, bundle = _run_plain_pipeline(
        "ag14-boundaries", "bounds.docx", source,
        lambda _u: "使用 RAPID 与 alpha 结束。",
    )
    out_bytes = bundle["original_format.docx"]
    reopened = Document(io.BytesIO(out_bytes))
    assert reopened.paragraphs[0].text == "使用 RAPID 与 alpha 结束。↗↗"
    with zipfile.ZipFile(io.BytesIO(out_bytes)) as zf:
        out_doc = ET.fromstring(zf.read("word/document.xml"))
    links = out_doc.findall(f".//{TAG_HYPERLINK}")
    assert [(h.get(f"{{{W_NS}}}tooltip"), "".join(h.itertext())) for h in links] == [
        ("API", "↗"),
        ("a", "↗"),
    ]


def test_delivery_ui_displays_plain_chinese_warning_and_non_done_status_on_original_docx_skip(data_env):
    """Qt delivery page shows non-done attention tone and plain-Chinese failure reason without class name."""
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication, QLabel
    from folith.qt import delivery_model, delivery_panel, i18n, style

    app = QApplication.instance() or QApplication([])
    style.apply_theme(app, "light")
    i18n.set_language("zh-CN")

    source = (FIXTURES / "docx-hyperlinks.docx").read_bytes()
    raw, _w, rep = core.extract_document_paragraphs_with_report("docx-hyperlinks.docx", source)
    state = core.new_job_state("docx-hyperlinks.docx")
    state["source_paras"] = raw
    units, _ = core._apply_source_segmentation(state, raw, mode="sentence")
    state.update(
        paras=units, extraction_report=rep, target_lang="简体中文",
        p1_done=True, p2_done=True,
        pairs=[
            {"source": u, "target": "<b>丢了链接</b>" if "Example Documentation" in u else f"译：{u}",
             "reviewed": True}
            for u in units
        ],
        delivery_config={
            "deliver_plain_docx": True,
            "deliver_original_docx": True,
            "deliver_bilingual_docx": False,
            "deliver_terms_xlsx": False,
            "deliver_evidence": False,
        },
    )
    core.save_job_state("ag14-ui-skip", state)
    core.save_source("ag14-ui-skip", source)
    bundle = core.build_delivery_assets("ag14-ui-skip", state)
    manifest = json.loads(bundle["delivery_manifest.json"])

    latest = {
        "snapshot_version": 1,
        "created_at": "2026-12-25T12:00:00Z",
        "assets": [{"name": "translation.docx", "size": len(bundle["translation.docx"])}],
        "skipped_assets": manifest["skipped_assets"],
        "renderer_notes": manifest["renderer_notes"],
        "approval": {"note": "测试交付"},
    }
    model = delivery_model.build_model(latest, source_name="docx-hyperlinks.docx", integrity=True)
    assert "original_format.docx" in model.skipped

    panel = delivery_panel.DeliveryWorkspace()
    try:
        panel.resize(1100, 720)
        panel.show()
        panel.set_model(model)
        panel.set_gate(frozen=True, diverged=False, status="", tone="done", detail="",
                       deliver_label="", can_deliver=False, show_fix=False,
                       fix_label="", show_risk=False, note_enabled=False)
        app.processEvents()

        # Must NOT show as green "done" when an output was skipped
        assert panel.status_label.property("tone") != "done"
        assert getattr(panel.status_label, "_tone", "") != "done"
        notice_text = "\n".join(
            lbl.text() for lbl in panel.original_layout_notice.findChildren(QLabel)
        )
        assert "原格式 DOCX 没有生成" in notice_text
        assert "TagQAError" not in notice_text
        assert not panel.original_layout_notice.isHidden()
    finally:
        panel.close()
        panel.deleteLater()


def test_export_notes_follow_the_interface_language():
    from folith import docx_roundtrip
    from folith.qt import i18n
    from folith.qt.delivery_notes import render_notes

    failures = [
        docx_roundtrip.TrackChangesPendingError("x"), docx_roundtrip.TagQAError("x"),
        docx_roundtrip.InvalidAnchorError("x"), zipfile.BadZipFile("x"), RuntimeError("x"),
    ]
    notes = [docx_roundtrip.failure_note(exc) for exc in failures]
    notes.append(docx_roundtrip.inferred_placement_note({"inferred_placements": [
        {"kind": "hyperlink", "placement": "appended_at_end"},
        {"kind": "footnoteReference"},
    ]}))
    before = i18n.language()
    try:
        for lang in ("en", "de", "es", "fr", "ru", "ar"):
            i18n.set_language(lang)
            rendered = render_notes(notes)
            assert len(set(rendered)) == len(notes)
            assert not any(re.search(r"[\u4e00-\u9fff]", text) for text in rendered), lang
        i18n.set_language("zh-CN")
        assert len(set(render_notes(notes))) == len(notes)
    finally:
        i18n.set_language(before)
