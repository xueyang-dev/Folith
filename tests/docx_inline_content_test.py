"""Original-format Word export must not drop what is not text (#26, #1097).

Pictures, formulas, notes, page breaks and field codes that share a paragraph
with translated text used to vanish, while the report called them preserved.
"""
import io
import re
import zipfile

import pytest
from docx import Document
from docx.oxml import parse_xml
from docx.shared import RGBColor

import core
from folith.docx_roundtrip import (
    build_roundtrip_docx, extract_roundtrip_units, inline_object_notes)
from folith.qt import i18n
from folith.qt.delivery_notes import render_notes

NS = ('xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
      'xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math" '
      'xmlns:v="urn:schemas-microsoft-com:vml" xmlns:o="urn:schemas-microsoft-com:office:office" '
      'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"')
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def nodes(xml):
    return list(parse_xml(f"<w:p {NS}>{xml}</w:p>"))


def field(code, value="", *, end=True):
    parts = [f'<w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText>{code}</w:instrText></w:r>',
             '<w:r><w:fldChar w:fldCharType="separate"/></w:r>']
    parts += [f"<w:r><w:t>{value}</w:t></w:r>"] if value else []
    parts += ['<w:r><w:fldChar w:fldCharType="end"/></w:r>'] if end else []
    return "".join(parts)


def text(value):
    return f'<w:r><w:t xml:space="preserve">{value}</w:t></w:r>'


def word(*paragraphs, prepare=None):
    document = Document()
    for xml in paragraphs:
        paragraph = document.add_paragraph()
        for node in nodes(xml):
            paragraph._p.append(node)
    if prepare:
        prepare(document)
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()


def export(source, translate):
    paragraphs = core.extract_document_paragraphs_with_report("a.docx", source)[0]
    state = core.new_job_state("a.docx")
    state.update(target_lang="简体中文", paras=list(paragraphs), source_paras=list(paragraphs))
    state["pairs"] = [{"source": item, "target": translate(item), "epub_source_paragraphs": [index]}
                      for index, item in enumerate(paragraphs)]
    data, report = build_roundtrip_docx(state, source)
    return data.getvalue(), report


def part(data, name="word/document.xml"):
    return zipfile.ZipFile(io.BytesIO(data)).read(name)


def layout(data, index=0):
    """The paragraph as a readable string: text, <field codes> and [objects]."""
    paragraph = Document(io.BytesIO(data)).paragraphs[index]._p
    out = []
    for node in paragraph.iter():
        name = node.tag.rsplit("}", 1)[-1]
        if node.tag == f"{W}t":
            out.append(node.text or "")
        elif name == "fldChar":
            out.append({"begin": "<", "separate": "|", "end": ">"}[node.get(f"{W}fldCharType")])
        elif name == "instrText":
            out.append(node.text.strip())
        elif name in OBJECTS or (name == "br" and node.get(f"{W}type")):
            out.append(f"[{name}]")
    return "".join(out)


OBJECT_XML = {
    "drawing": "<w:r><w:drawing/></w:r>",
    "pict": '<w:r><w:pict><v:shape id="s"/></w:pict></w:r>',
    "object": '<w:r><w:object><o:OLEObject ProgID="Equation.3"/></w:object></w:r>',
    "oMath": "<m:oMath><m:r><m:t/></m:r></m:oMath>",
    "sym": '<w:r><w:sym w:font="Wingdings" w:char="F0FC"/></w:r>',
    "endnoteReference": '<w:r><w:endnoteReference w:id="2"/></w:r>',
    "br": '<w:r><w:br w:type="page"/></w:r>',
    "sdt": "<w:sdt><w:sdtContent/></w:sdt>",
    "smartTag": '<w:smartTag w:uri="u" w:element="e"/>',
    "fldSimple": '<w:fldSimple w:instr=" REF a "/>',
}
OBJECTS = set(OBJECT_XML) - {"br"}


@pytest.mark.parametrize("name", OBJECT_XML)
def test_an_object_inside_a_sentence_follows_the_text_and_is_reported(name):
    data, report = export(word(text("Before ") + OBJECT_XML[name] + text(" after.")),
                          lambda _: "译文。")
    assert layout(data) == f"译文。[{name}]"
    assert [item["objects_moved"] for item in report["inline_changes"]] == [1]


@pytest.mark.parametrize("name", OBJECT_XML)
def test_an_object_at_either_end_keeps_its_place_without_a_notice(name):
    source = word(OBJECT_XML[name] + text("First text."), text("Second text.") + OBJECT_XML[name])
    data, report = export(source, lambda item: "一。" if "First" in item else "二。")
    assert [layout(data, 0), layout(data, 1)] == [f"[{name}]一。", f"二。[{name}]"]
    assert report["inline_changes"] == []


def test_a_run_with_both_text_and_a_picture_keeps_both_once():
    source = word(text("A ") + '<w:r><w:t xml:space="preserve">inside </w:t><w:drawing/>'
                  "<w:t>tail</w:t></w:r>" + text(" B"))
    data, _ = export(source, lambda item: f"译：{item}")
    assert layout(data) == "译：A inside tail B[drawing]"
    units, _manifest = extract_roundtrip_units(source)
    assert units[0].source_plain == "A inside tail B"


def test_a_linked_picture_and_a_comment_range_survive():
    link = '<w:hyperlink w:anchor="a"><w:r><w:drawing/></w:r></w:hyperlink>'
    comment = ('<w:commentRangeStart w:id="0"/>' + text("noted") + '<w:commentRangeEnd w:id="0"/>'
               '<w:r><w:commentReference w:id="0"/></w:r>')
    data, _ = export(word(text("See ") + comment + text(" words ") + link), lambda _: "译文。")
    names = [node.tag.rsplit("}", 1)[-1] for node in Document(io.BytesIO(data)).paragraphs[0]._p]
    assert names == ["commentRangeStart", "r", "commentRangeEnd", "r", "hyperlink"]
    assert layout(data) == "译文。[drawing]"


def test_a_table_of_contents_keeps_both_halves_of_its_field():
    row = '<w:hyperlink w:anchor="_Toc{0}"><w:r><w:t>{1}</w:t></w:r><w:r><w:tab/></w:r>{2}</w:hyperlink>'
    source = word(
        field(r"TOC \o", end=False) + row.format(1, "One", field("PAGEREF _Toc1", "1")),
        row.format(2, "Two", field("PAGEREF _Toc2", "7")),
        '<w:r><w:fldChar w:fldCharType="end"/></w:r>', text("One body."))
    data, report = export(source, lambda item: {"O": "一", "T": "二"}[item[0]] + item[3:])
    assert layout(data, 0) == r"<TOC \o|一1" and layout(data, 1) == "二7" and layout(data, 2) == ">"
    assert inline_object_notes(report) == []


def test_a_one_paragraph_table_of_contents_stays_a_field():
    data, report = export(word(field(r"TOC \o", "Contents")), lambda _: "目录")
    assert layout(data) == r"<TOC \o|目录>" and report["inline_changes"] == []


def test_a_cross_reference_is_restored_where_its_value_is_unambiguous():
    source = word(text("As ") + field("REF a", "Figure 3") + text(" and ")
                  + field("REF b", "[12]") + text(" show."))
    data, report = export(source, lambda _: "如 Figure 3 和[12]所示。")
    assert layout(data) == "如 <REF a|Figure 3> 和<REF b|[12]>所示。"
    assert report["inline_changes"] == []


def test_equal_values_of_one_field_are_matched_only_when_the_counts_agree():
    source = word(field("REF a", "3") + text(" and again ") + field("REF a", "3") + text("."))
    assert layout(export(source, lambda _: "3，再次 3。")[0]) == "<REF a|3>，再次 <REF a|3>。"
    data, report = export(source, lambda _: "3，再次三，共 13 项。")
    assert layout(data) == "3，再次三，共 13 项。"
    assert report["inline_changes"][0]["static_fields"] == ["REF a", "REF a"]


def test_equal_values_of_different_fields_are_never_swapped():
    source = word(text("See Figure ") + field("REF a", "2") + text(" on page ")
                  + field("PAGEREF a", "2") + text("."))
    data, report = export(source, lambda _: "见第 2 页的图 2。")
    assert layout(data) == "见第 2 页的图 2。"
    assert [note["params"] for note in inline_object_notes(report)] == [{"count": 2}]


def test_a_page_reference_outside_a_table_of_contents_is_reported():
    direct = word(text("See page ") + field("PAGEREF a", "5") + text("."))
    linked = word(text("See ") + '<w:hyperlink w:anchor="a">' + text("page ")
                  + field("PAGEREF a", "5") + "</w:hyperlink>")
    for source, target in ((direct, "见第五页。"), (linked, "见 page 5")):
        report = export(source, lambda _, target=target: target)[1]
        assert [note["params"] for note in inline_object_notes(report)] == [{"count": 1}]


def test_text_after_the_end_of_an_earlier_field_stays_outside_it():
    source = word(field(r"TOC \o", end=False) + text("One"),
                  text("Two") + '<w:r><w:fldChar w:fldCharType="end"/></w:r>' + text(" Body."))
    data, _ = export(source, lambda item: "一" if item == "One" else "二 正文。")
    assert [layout(data, 0), layout(data, 1)] == [r"<TOC \o|一", ">二 正文。"]


def test_a_value_that_also_occurs_as_plain_text_is_not_guessed():
    source = word(text("In 3 days see ") + field("REF a", "3") + text("."))
    data, report = export(source, lambda _: "3 天后见第 3 节。")
    assert "<" not in layout(data) and report["inline_changes"][0]["static_fields"] == ["REF a"]


def test_a_field_without_a_visible_value_is_kept_whole():
    mark = ('<w:r><w:fldChar w:fldCharType="begin"/><w:instrText>XE "river"</w:instrText>'
            '<w:fldChar w:fldCharType="end"/></w:r>')
    data, report = export(word(text("The river") + mark + text(" bends.")), lambda _: "河弯。")
    assert layout(data) == '河弯。<XE "river">' and inline_object_notes(report) == []


@pytest.mark.parametrize("name", OBJECT_XML)
def test_an_object_inside_the_value_of_a_field_survives(name):
    inside = field("REF a", "Figure 3").replace(
        "<w:r><w:t>Figure 3", OBJECT_XML[name] + "<w:r><w:t>Figure 3")
    data, _ = export(word(text("See ") + inside + text(" here.")), lambda _: "见 Figure 3。")
    assert layout(data) == f"见 <REF a|Figure 3>。[{name}]"


def test_a_footnote_mark_inside_a_field_is_not_doubled():
    inside = field("REF a", "Figure 3").replace(
        "</w:t></w:r>", '</w:t></w:r><w:r><w:footnoteReference w:id="2"/></w:r>', 1)
    data, _ = export(word(text("See ") + inside), lambda _: "见 Figure 3。")
    assert part(data).count(b"<w:footnoteReference") == 1


def test_paragraphs_without_a_translation_are_left_exactly_as_they_were():
    def prepare(document):
        run = document.add_table(1, 1).cell(0, 0).paragraphs[0].add_run("Cell text")
        run.font.color.rgb = RGBColor(255, 0, 0)
        footer = document.sections[0].footer.paragraphs[0]
        for node in nodes(text("Page ") + field("PAGE", "1")):
            footer._p.append(node)

    source = word(text("Body text."), prepare=prepare)
    data, report = export(source, lambda _: "正文。")
    footer = next(name for name in zipfile.ZipFile(io.BytesIO(source)).namelist()
                  if re.match(r"word/footer\d", name))
    assert part(data, footer) == part(source, footer) and report["modified_parts"] == ["word/document.xml"]
    before, after = (re.search(rb"<w:tbl>.*</w:tbl>", part(item), re.S).group() for item in (source, data))
    assert before == after


def test_moved_objects_and_static_fields_are_told_in_every_language():
    notes = inline_object_notes({"inline_changes": [
        {"objects_moved": 2, "static_fields": ["REF a"]},
        {"static_fields": ["PAGEREF _Toc1"], "in_table_of_contents": True}]})
    assert [note["params"]["count"] for note in notes] == [2, 1]
    before = i18n.language()
    try:
        for lang in ("en", "de", "es", "fr", "ru", "ar"):
            i18n.set_language(lang)
            shown = render_notes(notes)
            assert len(set(shown)) == 2 and not any(re.search(r"[\u4e00-\u9fff]", item) for item in shown)
    finally:
        i18n.set_language(before)


def test_import_says_which_control_text_it_did_not_read():
    def prepare(document):
        body = document.element.body
        block = "<w:sdt {0}>{1}<w:sdtContent><w:p><w:r><w:t>{2}</w:t></w:r></w:p></w:sdtContent></w:sdt>"
        toc = '<w:sdtPr><w:docPartObj><w:docPartGallery w:val="Table of Contents"/></w:docPartObj></w:sdtPr>'
        body.insert(0, parse_xml(block.format(NS, toc, "Contents list")))
        body.insert(1, parse_xml(block.format(NS, "", "Clause in a control")))

    inline = ('<w:sdt><w:sdtContent><w:r><w:t>Party A</w:t></w:r></w:sdtContent></w:sdt>'
              '<w:fldSimple w:instr=" REF a "><w:r><w:t>Table 2</w:t></w:r></w:fldSimple>')
    _p, _w, report = core.extract_document_paragraphs_with_report(
        "a.docx", word(text("Signed by ") + inline, prepare=prepare))
    found = [item for item in report["unsupported"] if item["kind"] == "content_control"]
    assert [(item["count"], item["sample"]) for item in found] == [(3, "Clause in a control")]
    number = '<w:fldSimple w:instr="PAGE"><w:r><w:t>1</w:t></w:r></w:fldSimple>'
    plain = core.extract_document_paragraphs_with_report(
        "a.docx", word(text("Only text on page ") + number))[2]
    assert not [item for item in plain["unsupported"] if item["kind"] == "content_control"]
