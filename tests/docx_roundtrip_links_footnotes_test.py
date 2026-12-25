"""DOCX original-format write-back preserves hyperlinks and footnote references
for ordinary plain-text translations, and keeps delivery non-fatal on failure.
"""
from __future__ import annotations

import io
import json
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
    assert "".join(int_link.itertext()) == "[1]"
    reopened = Document(io.BytesIO(out_bytes))
    assert "internal compliance guidelines" not in reopened.paragraphs[2].text

    bm_names = {b.get(f"{{{W_NS}}}name") for b in out_doc.findall(f".//{TAG_BOOKMARK_START}")}
    assert bm_names == {"sec_compliance"}
    assert len(out_doc.findall(f".//{TAG_BOOKMARK_END}")) == 1

    inferred = report.get("inferred_placements") or []
    by_id = {(item.get("id") or item.get("anchor")): item for item in inferred}
    assert by_id["rId9"]["placement"] == "matched_text"
    assert by_id["rId9"]["inferred"] is True
    assert by_id["sec_compliance"]["placement"] == "appended_at_end"
    assert by_id["sec_compliance"]["inferred"] is True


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
    assert any(h.get(f"{{{W_NS}}}anchor") == "sec_notes" and "".join(h.itertext()) == "[1]"
               for h in hyperlinks)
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
    assert any("原格式 DOCX 回写失败" in str(note) for note in manifest.get("renderer_notes") or [])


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


def test_unmatched_inline_links_use_numbered_markers_without_source_text(data_env):
    """Unmatched inline links append minimal clickable markers [1], [2] without leaking English text."""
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
    assert reopened.paragraphs[0].text == "开始前请先阅读指南。[1]"
    assert "the guide" not in reopened.paragraphs[0].text
    assert reopened.paragraphs[1].text == "今天请检查两份文档。[1][2]"
    assert "first doc" not in reopened.paragraphs[1].text
    assert "second doc" not in reopened.paragraphs[1].text

    with zipfile.ZipFile(io.BytesIO(source)) as src_zf, zipfile.ZipFile(io.BytesIO(out_bytes)) as out_zf:
        assert src_zf.read("word/_rels/document.xml.rels") == out_zf.read("word/_rels/document.xml.rels")
        out_doc = ET.fromstring(out_zf.read("word/document.xml"))
    links = out_doc.findall(f".//{TAG_HYPERLINK}")
    assert ["".join(h.itertext()) for h in links] == ["[1]", "[1]", "[2]"]
    assert all(h.get(f"{{{R_NS}}}id") for h in links)

    inferred = report.get("inferred_placements") or []
    assert len(inferred) == 3
    assert all(item["inferred"] is True and item["placement"] == "appended_at_end" for item in inferred)
