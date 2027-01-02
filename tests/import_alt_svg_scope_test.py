"""Import scope reporting tests for Word image alt text, EPUB img alt, and EPUB inline SVG text (#1097)."""
from __future__ import annotations

import io
import re
import zipfile

from docx import Document
from docx.oxml import parse_xml

import core
from folith.epub import build_translation_epub
from folith.qt import i18n

DOCX_NS = (
    'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
    'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
    'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
    'xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture" '
    'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" '
    'xmlns:v="urn:schemas-microsoft-com:vml" '
    'xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math" '
    'xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape" '
    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
    'xmlns:adec="http://schemas.microsoft.com/office/drawing/2017/decorative"'
)


def _docx_drawing(descr: str = "", *, name: str = "Picture 1", decorative: bool = False) -> str:
    ext = (
        '<a:extLst><a:ext uri="{C183D7F6-B498-43B3-948B-1728B52AA6E4}">'
        '<adec:decorative val="1"/>'
        "</a:ext></a:extLst>"
        if decorative
        else ""
    )
    return (
        f"<w:r {DOCX_NS}><w:drawing><wp:inline>"
        f'<wp:extent cx="914400" cy="914400"/>'
        f'<wp:docPr id="1" name="{name}" descr="{descr}">{ext}</wp:docPr>'
        f"</wp:inline></w:drawing></w:r>"
    )


def _build_docx_with_drawings(body_text: str, drawings: list[str]) -> bytes:
    doc = Document()
    p = doc.add_paragraph(body_text)
    for xml in drawings:
        p._p.append(parse_xml(xml))
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _build_epub(body_html: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        zf.writestr(
            "META-INF/container.xml",
            '<?xml version="1.0" encoding="utf-8"?>'
            '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>'
            "</rootfiles></container>",
        )
        zf.writestr(
            "OEBPS/content.opf",
            '<?xml version="1.0" encoding="utf-8"?>'
            '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">'
            '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
            '<dc:identifier id="uid">urn:test:alt-svg</dc:identifier>'
            "<dc:title>Alt SVG Test</dc:title><dc:language>en</dc:language></metadata>"
            '<manifest><item id="c1" href="ch1.xhtml" media-type="application/xhtml+xml"/></manifest>'
            '<spine><itemref idref="c1"/></spine></package>',
        )
        zf.writestr(
            "OEBPS/ch1.xhtml",
            '<?xml version="1.0" encoding="utf-8"?>'
            '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Ch1</title></head>'
            f"<body>{body_html}</body></html>",
        )
    return buf.getvalue()


def test_docx_import_reports_meaningful_image_alt_and_ignores_noise():
    source = _build_docx_with_drawings(
        "Main paragraph text.",
        [
            _docx_drawing("Water cycle across coastal mountains"),
            _docx_drawing("图表：1990—2020年降雨量变化"),
            # Noise / decorative / filenames must be ignored:
            _docx_drawing(""),
            _docx_drawing("   "),
            _docx_drawing("photo_001.jpg"),
            _docx_drawing("images/diagram-2.PNG"),
            _docx_drawing("Picture 3"),
            _docx_drawing("IMG_9912"),
            _docx_drawing("decorative divider"),
            _docx_drawing("装饰图"),
            _docx_drawing("Real text but marked decorative", decorative=True),
        ],
    )
    paragraphs, _warnings, report = core.extract_document_paragraphs_with_report("alt.docx", source)
    assert paragraphs == ["Main paragraph text."]
    found = [item for item in report["unsupported"] if item["kind"] == "image_alt"]
    assert len(found) == 1
    assert found[0]["count"] == 2
    assert found[0]["sample"] == "Water cycle across coastal mountains"
    assert "2" in found[0]["detail"]


def test_docx_import_omits_image_alt_entry_when_all_alts_are_decorative_or_filenames():
    source = _build_docx_with_drawings(
        "Plain paragraph.",
        [
            _docx_drawing(""),
            _docx_drawing("cover.webp"),
            _docx_drawing("icon"),
            _docx_drawing("分隔线"),
            _docx_drawing("---"),
        ],
    )
    paragraphs, _warnings, report = core.extract_document_paragraphs_with_report("noise.docx", source)
    assert paragraphs == ["Plain paragraph."]
    assert not [item for item in report["unsupported"] if item["kind"] == "image_alt"]


def test_docx_import_alt_dedup_mc_alternate_content_and_vml_shape_imagedata():
    """mc:AlternateContent (Choice+Fallback) and v:shape+v:imagedata must count once;
    fallback-only VML still counts; two distinct images with equal alt text still count as 2.
    """
    mc_choice_and_fallback = (
        f"<w:r {DOCX_NS}><mc:AlternateContent>"
        '<mc:Choice Requires="wps"><w:drawing><wp:inline>'
        '<wp:extent cx="914400" cy="914400"/>'
        '<wp:docPr id="1" name="Picture 1" descr="A harbour at dusk"/>'
        "</wp:inline></w:drawing></mc:Choice>"
        '<mc:Fallback><w:pict><v:shape id="s1" alt="A harbour at dusk">'
        '<v:imagedata alt="A harbour at dusk"/>'
        "</v:shape></w:pict></mc:Fallback>"
        "</mc:AlternateContent></w:r>"
    )
    src_mc = _build_docx_with_drawings("Harbour paragraph.", [mc_choice_and_fallback])
    rep_mc = core.extract_document_paragraphs_with_report("mc.docx", src_mc)[2]
    found_mc = [item for item in rep_mc["unsupported"] if item["kind"] == "image_alt"]
    assert [(item["count"], item["sample"]) for item in found_mc] == [(1, "A harbour at dusk")]

    mc_fallback_only = (
        f"<w:r {DOCX_NS}><mc:AlternateContent>"
        '<mc:Fallback><w:pict><v:shape id="s2" alt="Legacy harbour view">'
        '<v:imagedata alt="Legacy harbour view"/>'
        "</v:shape></w:pict></mc:Fallback>"
        "</mc:AlternateContent></w:r>"
    )
    standalone_vml_dup = (
        f'<w:r {DOCX_NS}><w:pict><v:shape id="s3" alt="Standalone VML bridge">'
        '<v:imagedata alt="Standalone VML bridge"/>'
        "</v:shape></w:pict></w:r>"
    )
    src_vml = _build_docx_with_drawings("VML paragraph.", [mc_fallback_only, standalone_vml_dup])
    rep_vml = core.extract_document_paragraphs_with_report("vml.docx", src_vml)[2]
    found_vml = [item for item in rep_vml["unsupported"] if item["kind"] == "image_alt"]
    assert [(item["count"], item["sample"]) for item in found_vml] == [(2, "Legacy harbour view")]

    # Two distinct images sharing the exact same descriptive alt text still count as 2
    src_two = _build_docx_with_drawings(
        "Two identical captions.",
        [
            _docx_drawing("Same architectural facade", name="Picture 1"),
            _docx_drawing("Same architectural facade", name="Picture 2"),
        ],
    )
    rep_two = core.extract_document_paragraphs_with_report("two.docx", src_two)[2]
    found_two = [item for item in rep_two["unsupported"] if item["kind"] == "image_alt"]
    assert [(item["count"], item["sample"]) for item in found_two] == [(2, "Same architectural facade")]


def test_docx_import_mc_alternate_content_dedups_textbox_image_equation_and_control():
    """Choice+Fallback counts once for textbox, image, equation, and content_control;
    fallback-only legacy still counts; two distinct textboxes still count as 2;
    extracted paragraphs remain unchanged.
    """
    mc_textbox = (
        f"<w:r {DOCX_NS}><mc:AlternateContent>"
        '<mc:Choice Requires="wps"><w:drawing><wp:inline><a:graphic><a:graphicData>'
        '<wps:wsp><wps:txbx><w:txbxContent><w:p><w:r><w:t>Choice box text</w:t></w:r></w:p></w:txbxContent></wps:txbx></wps:wsp>'
        "</a:graphicData></a:graphic></wp:inline></w:drawing></mc:Choice>"
        '<mc:Fallback><w:pict><v:shape><v:textbox><w:txbxContent><w:p><w:r><w:t>Fallback box text</w:t></w:r></w:p></w:txbxContent></v:textbox></v:shape></w:pict></mc:Fallback>'
        "</mc:AlternateContent></w:r>"
    )
    mc_image = (
        f"<w:r {DOCX_NS}><mc:AlternateContent>"
        '<mc:Choice Requires="asvg"><w:drawing><wp:inline><a:graphic><a:graphicData>'
        '<pic:pic><pic:blipFill><a:blip r:embed="rId1"/></pic:blipFill></pic:pic>'
        "</a:graphicData></a:graphic></wp:inline></w:drawing></mc:Choice>"
        '<mc:Fallback><w:drawing><wp:inline><a:graphic><a:graphicData>'
        '<pic:pic><pic:blipFill><a:blip r:embed="rId2"/></pic:blipFill></pic:pic>'
        "</a:graphicData></a:graphic></wp:inline></w:drawing></mc:Fallback>"
        "</mc:AlternateContent></w:r>"
    )
    mc_equation = (
        f"<w:r {DOCX_NS}><mc:AlternateContent>"
        '<mc:Choice Requires="m"><m:oMath><m:r><m:t>E=mc^2</m:t></m:r></m:oMath></mc:Choice>'
        '<mc:Fallback><m:oMath><m:r><m:t>E=mc^2</m:t></m:r></m:oMath></mc:Fallback>'
        "</mc:AlternateContent></w:r>"
    )
    mc_control = (
        f"<w:r {DOCX_NS}><mc:AlternateContent>"
        '<mc:Choice Requires="w15"><w:sdt><w:sdtContent><w:r><w:t>Choice clause</w:t></w:r></w:sdtContent></w:sdt></mc:Choice>'
        '<mc:Fallback><w:sdt><w:sdtContent><w:r><w:t>Fallback clause</w:t></w:r></w:sdtContent></w:sdt></mc:Fallback>'
        "</mc:AlternateContent></w:r>"
    )

    src_mc = _build_docx_with_drawings(
        "Body text stays intact.",
        [mc_textbox, mc_image, mc_equation, mc_control],
    )
    paras, _w, rep = core.extract_document_paragraphs_with_report("mc_all.docx", src_mc)
    assert paras == ["Body text stays intact."]
    by_kind = {item["kind"]: item for item in rep["unsupported"]}
    assert by_kind["textbox"]["count"] == 1
    assert by_kind["textbox"]["sample"] == "Choice box text"
    assert by_kind["image"]["count"] == 1
    assert by_kind["equation"]["count"] == 1
    assert by_kind["content_control"]["count"] == 1
    assert by_kind["content_control"]["sample"] == "Choice clause"

    # Legacy fallback-only (no mc:Choice) must still be counted for all four kinds
    legacy_only = [
        f"<w:r {DOCX_NS}><mc:AlternateContent><mc:Fallback><w:pict><v:shape><v:textbox>"
        "<w:txbxContent><w:p><w:r><w:t>Legacy box</w:t></w:r></w:p></w:txbxContent>"
        "</v:textbox></v:shape></w:pict></mc:Fallback></mc:AlternateContent></w:r>",
        f"<w:r {DOCX_NS}><mc:AlternateContent><mc:Fallback><w:drawing><wp:inline><a:graphic><a:graphicData>"
        '<pic:pic><pic:blipFill><a:blip r:embed="rId3"/></pic:blipFill></pic:pic>'
        "</a:graphicData></a:graphic></wp:inline></w:drawing></mc:Fallback></mc:AlternateContent></w:r>",
        f"<w:r {DOCX_NS}><mc:AlternateContent><mc:Fallback>"
        "<m:oMath><m:r><m:t>a+b</m:t></m:r></m:oMath>"
        "</mc:Fallback></mc:AlternateContent></w:r>",
        f"<w:r {DOCX_NS}><mc:AlternateContent><mc:Fallback>"
        "<w:sdt><w:sdtContent><w:r><w:t>Legacy control</w:t></w:r></w:sdtContent></w:sdt>"
        "</mc:Fallback></mc:AlternateContent></w:r>",
    ]
    src_legacy = _build_docx_with_drawings("Legacy doc.", legacy_only)
    paras_leg, _w, rep_leg = core.extract_document_paragraphs_with_report("legacy_all.docx", src_legacy)
    assert paras_leg == ["Legacy doc."]
    by_leg = {item["kind"]: item for item in rep_leg["unsupported"]}
    assert by_leg["textbox"]["count"] == 1 and by_leg["textbox"]["sample"] == "Legacy box"
    assert by_leg["image"]["count"] == 1
    assert by_leg["equation"]["count"] == 1
    assert by_leg["content_control"]["count"] == 1 and by_leg["content_control"]["sample"] == "Legacy control"

    # Two distinct textboxes (even both inside mc:AlternateContent) still count as 2
    src_two_boxes = _build_docx_with_drawings("Two boxes.", [mc_textbox, mc_textbox])
    rep_two_boxes = core.extract_document_paragraphs_with_report("two_boxes.docx", src_two_boxes)[2]
    tb_items = [item for item in rep_two_boxes["unsupported"] if item["kind"] == "textbox"]
    assert len(tb_items) == 1 and tb_items[0]["count"] == 2


def test_epub_import_reports_meaningful_img_alt_and_svg_text_without_changing_paragraphs():
    body_html = """
    <p>Opening paragraph.</p>
    <img src="a.png" alt="Map of Silk Road trade routes"/>
    <img src="b.png" alt="示意图：热量传递方向"/>
    <img src="c.png" alt=""/>
    <img src="d.png" alt="images/fig_04.jpg"/>
    <img src="e.png" alt="decorative border"/>
    <img src="f.png" alt="Image 2"/>
    <img src="g.png" alt="Hidden role alt" role="presentation"/>
    <img src="h.png" alt="Aria hidden alt" aria-hidden="true"/>
    <svg viewBox="0 0 100 40"><text x="5" y="20">Input</text><text x="50" y="20">Output</text></svg>
    <svg viewBox="0 0 100 40"><text x="5" y="20">矢量图中文标注</text></svg>
    <svg viewBox="0 0 10 10"><rect width="10" height="10"/></svg>
    <svg viewBox="0 0 10 10"><text>123</text></svg>
    <svg viewBox="0 0 10 10" aria-hidden="true"><text>Decorative SVG</text></svg>
    <p>Closing paragraph.</p>
    """
    source = _build_epub(body_html)
    paragraphs, _warnings, report = core.extract_document_paragraphs_with_report("book.epub", source)
    assert paragraphs == ["Opening paragraph.", "Closing paragraph."]

    alt_items = [item for item in report["unsupported"] if item["kind"] == "image_alt"]
    assert len(alt_items) == 1
    assert alt_items[0]["count"] == 2
    assert alt_items[0]["sample"] == "Map of Silk Road trade routes"

    svg_items = [item for item in report["unsupported"] if item["kind"] == "svg_text"]
    assert len(svg_items) == 1
    assert svg_items[0]["count"] == 2
    assert "Input" in svg_items[0]["sample"] and "Output" in svg_items[0]["sample"]

    # Existing / legacy EPUB export still lines up cleanly with unchanged paragraphs
    state = core.new_job_state("book.epub")
    state.update(
        source_paras=list(paragraphs),
        paras=list(paragraphs),
        target_lang="简体中文",
        pairs=[
            {"source": "Opening paragraph.", "target": "开头段落。"},
            {"source": "Closing paragraph.", "target": "结尾段落。"},
        ],
    )
    epub_bytes, _exp_report = build_translation_epub(state, source)
    assert epub_bytes


def test_import_alt_and_svg_scope_copy_localized_in_all_7_locales():
    body_html = (
        '<p>Body.</p>'
        '<img src="a.png" alt="Chart of annual rainfall"/>'
        '<svg><text>Diagram label</text></svg>'
    )
    _p, _w, report = core.extract_document_paragraphs_with_report("loc.epub", _build_epub(body_html))
    items = [
        item for item in report["unsupported"]
        if item["kind"] in {"image_alt", "svg_text"}
    ]
    assert {item["kind"] for item in items} == {"image_alt", "svg_text"}

    cjk_re = re.compile(r"[\u4e00-\u9fff]")
    prev = i18n.language()
    try:
        i18n.set_language("zh-CN")
        for item in items:
            assert i18n.tr_dynamic(item["label"])
            assert "1" in i18n.tr_dynamic(item["detail"])
        for loc in ("en", "de", "es", "fr", "ru", "ar"):
            i18n.set_language(loc)
            for item in items:
                lbl = i18n.tr_dynamic(item["label"])
                det = i18n.tr_dynamic(item["detail"])
                assert lbl and not cjk_re.search(lbl), f"{loc} label leaked CJK: {lbl!r}"
                assert det and not cjk_re.search(det), f"{loc} detail leaked CJK: {det!r}"
                assert "1" in det, f"{loc} detail lost count: {det!r}"
    finally:
        i18n.set_language(prev)
