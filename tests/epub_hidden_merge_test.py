"""#627 · CX-44 的两个导出缺口：混合隐藏组合、容器锚点落到隐藏段。

两处都来自「隐藏目录项」与「合并译文」的组合：

1. 旧任务把相邻的隐藏目录项与可见目录项合并成一个译文段（合并操作把两段译文用
   换行拼起来、保留两个来源 refs）。导出原来只在 refs **全是**隐藏项时跳过整组，
   混合组会在可见项处把整组译文输出，等于把隐藏译文重新显示；组里 refs 多于一个
   时目录链接又被跳过。
2. 指向章节容器的片段（`#chapter-div`）原来按「进入容器时的段落下标」解析。容器
   第一个文本段若是隐藏项，`#id` 就落到隐藏段上，链接失效。

合成 EPUB + 合成任务状态，不联网、不用真实书稿。
"""
from __future__ import annotations

import io
import sys
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from folith.epub import SOURCE_REFS, build_translation_epub  # noqa: E402

XHTML = {"h": "http://www.w3.org/1999/xhtml"}

_EPUB_XHTML = """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml"><head><title>t</title></head><body>{body}</body></html>"""

_EPUB_XHTML_STYLED = """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml"><head><title>t</title>
<link rel="stylesheet" href="{css}"/></head><body>{body}</body></html>"""


def _epub(chapters, stylesheets=None):
    files = {}
    manifest, spine = [], []
    for index, chapter in enumerate(chapters):
        href = chapter["href"]
        if chapter.get("stylesheet"):
            content = _EPUB_XHTML_STYLED.format(css=chapter["stylesheet"], body=chapter["body"])
        else:
            content = _EPUB_XHTML.format(body=chapter["body"])
        files[href] = content.encode("utf-8")
        manifest.append(f'<item id="text-{index}" href="{href}" media-type="application/xhtml+xml"/>')
        spine.append(f'<itemref idref="text-{index}"/>')
    for name, text in (stylesheets or {}).items():
        files[name] = text.encode("utf-8")
        manifest.append(f'<item id="css-{len(manifest)}" href="{name}" media-type="text/css"/>')
    opf = f"""<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id">
<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:identifier id="id">x</dc:identifier>
<dc:title>t</dc:title><dc:language>en</dc:language></metadata>
<manifest>{''.join(manifest)}</manifest><spine>{''.join(spine)}</spine></package>"""
    buffer = io.BytesIO()
    with ZipFile(buffer, "w") as archive:
        archive.writestr("mimetype", "application/epub+zip")
        archive.writestr("META-INF/container.xml", """<?xml version="1.0"?>
<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0">
<rootfiles><rootfile full-path="EPUB/content.opf" media-type="application/oebps-package+xml"/>
</rootfiles></container>""")
        archive.writestr("EPUB/content.opf", opf)
        for name, data in files.items():
            archive.writestr("EPUB/" + name, data)
    return buffer.getvalue()


def _state(pairs, *, filename="book.epub", target_lang="简体中文"):
    return {"filename": filename, "target_lang": target_lang, "pairs": pairs}


def _xhtml_texts(data):
    with ZipFile(io.BytesIO(data)) as archive:
        joined = []
        for name in archive.namelist():
            if name.startswith("EPUB/chapter-") and name.endswith(".xhtml"):
                joined.append("".join(ET.fromstring(archive.read(name)).itertext()))
        return "\n".join(joined)


HIDDEN_BODY = """<h1 id="ch1">Chapter One</h1>
<p class="gone">SECRET HIDDEN PARAGRAPH</p>
<p>Visible paragraph after the hidden one.</p>"""
HIDDEN_CSS = ".gone { display: none; }"


def test_a_mixed_hidden_group_is_not_output_at_all():
    """混合组的译文不再按行数猜归属：整组不输出，只给提示并计数。"""
    source = _epub([{"href": "c1.xhtml", "body": HIDDEN_BODY, "stylesheet": "book.css"}],
                   stylesheets={"book.css": HIDDEN_CSS})
    merged = {"source": "SECRET HIDDEN PARAGRAPH\nVisible paragraph after the hidden one.",
              "target": "隐藏的译文\n可见的译文", SOURCE_REFS: (1, 2)}
    data, report = build_translation_epub(_state([merged]), source)
    text = _xhtml_texts(data)
    assert "隐藏的译文" not in text, "隐藏目录项的译文不能显示"
    assert "可见的译文" not in text, "无法可信归属时不猜，整组不输出"
    assert "无法保真拆分" in text
    assert report["mixed_hidden_group_count"] == 1


def test_a_one_line_hidden_source_with_two_line_target_never_leaks_line_two():
    """CX-48 反例：隐藏段原文一行、译文两行，相邻可见段译文为空——不能露出第二行。"""
    source = _epub([{"href": "c1.xhtml", "body": HIDDEN_BODY, "stylesheet": "book.css"}],
                   stylesheets={"book.css": HIDDEN_CSS})
    merged = {"source": "SECRET HIDDEN PARAGRAPH\nVisible paragraph after the hidden one.",
              "target": "隐藏第一行\n隐藏第二行", SOURCE_REFS: (1, 2)}
    data, report = build_translation_epub(_state([merged]), source)
    text = _xhtml_texts(data)
    assert "隐藏第一行" not in text
    assert "隐藏第二行" not in text, "隐藏段的第二行不能当成可见段的译文"
    assert "无法保真拆分" in text
    assert report["mixed_hidden_group_count"] == 1


def test_an_unsplittable_mixed_group_says_so_instead_of_showing_hidden_text():
    source = _epub([{"href": "c1.xhtml", "body": HIDDEN_BODY, "stylesheet": "book.css"}],
                   stylesheets={"book.css": HIDDEN_CSS})
    merged = {"source": "SECRET HIDDEN PARAGRAPH\nVisible paragraph after the hidden one.",
              "target": "合并后没留下换行的一整段译文", SOURCE_REFS: (1, 2)}
    data, report = build_translation_epub(_state([merged]), source)
    text = _xhtml_texts(data)
    assert "合并后没留下换行的一整段译文" not in text, "拆不开时也不能把隐藏译文一起显示"
    assert "无法保真拆分" in text, "不能静默删掉可见译文：要给出导出提示"
    assert report["mixed_hidden_group_count"] == 1


def test_a_container_anchor_lands_on_the_first_visible_paragraph():
    body = """<div id="chapter-body">
<p class="gone">SECRET HIDDEN PARAGRAPH</p>
<h2>Visible chapter heading</h2>
<p>Visible paragraph.</p></div>"""
    toc = '<ul><li><a href="c1.xhtml#chapter-body">Visible chapter heading</a></li></ul>'
    source = _epub([
        {"href": "toc.xhtml", "body": toc},
        {"href": "c1.xhtml", "body": body, "stylesheet": "book.css"},
    ], stylesheets={"book.css": HIDDEN_CSS})
    # 段落顺序：目录页一段（ref 0），章节页隐藏段（ref 1）、可见标题（ref 2）、
    # 可见正文（ref 3）。链接指向容器 `#chapter-body`，容器首段是隐藏段。
    pairs = [
        {"source": "Visible chapter heading", "target": "目录条目", SOURCE_REFS: (0,)},
        {"source": "Visible chapter heading", "target": "第一章标题", SOURCE_REFS: (2,)},
        {"source": "Visible paragraph.", "target": "正文译文", SOURCE_REFS: (3,)},
    ]
    data, report = build_translation_epub(_state(pairs), source)
    assert report["linked_toc_count"] == 1, report
    with ZipFile(io.BytesIO(data)) as archive:
        page = ET.fromstring(archive.read("EPUB/chapter-0001.xhtml"))
        link = page.find(".//h:a", XHTML)
        assert link is not None
        href = link.get("href")
        # 容器锚点落到第一个可见段（标题，group 1），不是隐藏段（会被拒绝）。
        assert href.endswith("#unit-1"), href
        path, target = href.split("#", 1)
        with ZipFile(io.BytesIO(data)) as archive:
            destination = ET.fromstring(archive.read("EPUB/" + path))
        assert any(node.get("id") == target for node in destination.iter()), href


def _toc_section_epub():
    """目录页 + 一个带隐藏首段的章节；目录条目链接到章节锚点。"""
    toc = ('<ul><li><a href="c1.xhtml#ch1">Visible chapter heading</a></li>'
           '<li><a href="c1.xhtml#inside">Inside container</a></li></ul>')
    chapter = """<h2 id="ch1">Visible chapter heading</h2>
<div id="inside"><p class="gone">SECRET HIDDEN PARAGRAPH</p></div>
<p>Visible paragraph.</p>"""
    return _epub([
        {"href": "toc.xhtml", "body": toc},
        {"href": "c1.xhtml", "body": chapter, "stylesheet": "book.css"},
    ], stylesheets={"book.css": HIDDEN_CSS})


def test_a_multi_ref_mixed_group_keeps_its_directory_link():
    """目录条目指向的章节段落与隐藏段合并过，链接仍要指到实际输出的单元。"""
    source = _toc_section_epub()
    # 段落顺序：两个目录条目 0、1，章节标题 2，隐藏段 3，可见正文 4。
    # 标题单独成组（链接目的地），隐藏段与可见正文合并成一个多 ref 组。
    merged = {"source": "SECRET HIDDEN PARAGRAPH\nVisible paragraph.",
              "target": "隐藏的译文\n可见正文", SOURCE_REFS: (3, 4)}
    pairs = [
        {"source": "Visible chapter heading", "target": "目录条目", SOURCE_REFS: (0,)},
        {"source": "Visible chapter heading", "target": "第一章标题", SOURCE_REFS: (2,)},
        merged,
    ]
    data, report = build_translation_epub(_state(pairs), source)
    assert report["linked_toc_count"] >= 1, report
    with ZipFile(io.BytesIO(data)) as archive:
        page = ET.fromstring(archive.read("EPUB/chapter-0001.xhtml"))
        links = page.findall(".//h:a", XHTML)
        assert links
        for link in links:
            path, target = link.get("href").split("#", 1)
            destination = ET.fromstring(archive.read("EPUB/" + path))
            assert any(node.get("id") == target for node in destination.iter()), link.get("href")


def test_a_two_line_hidden_item_never_shows_its_second_line():
    """隐藏段本身两行、相邻可见段未翻译：不能把隐藏的第二行当可见译文显示。"""
    source = _epub([{"href": "c1.xhtml", "body": HIDDEN_BODY, "stylesheet": "book.css"}],
                   stylesheets={"book.css": HIDDEN_CSS})
    merged = {"source": "SECRET HIDDEN PARAGRAPH\nstill hidden\nVisible paragraph after the hidden one.",
              "target": "隐藏第一行\n隐藏第二行", SOURCE_REFS: (1, 2)}
    data, report = build_translation_epub(_state([merged]), source)
    text = _xhtml_texts(data)
    assert "隐藏第一行" not in text and "隐藏第二行" not in text
    assert "无法保真拆分" in text
    assert report["mixed_hidden_group_count"] == 1


def test_a_directory_link_into_an_unsplittable_group_does_not_crash():
    source = _toc_section_epub()
    merged = {"source": "SECRET HIDDEN PARAGRAPH\nVisible paragraph.",
              "target": "拆不开的一整段", SOURCE_REFS: (3, 4)}
    pairs = [
        {"source": "Visible chapter heading", "target": "目录条目", SOURCE_REFS: (0,)},
        {"source": "Visible chapter heading", "target": "第一章标题", SOURCE_REFS: (2,)},
        merged,
    ]
    data, report = build_translation_epub(_state(pairs), source)
    assert report["mixed_hidden_group_count"] == 1
    assert "拆不开的一整段" not in _xhtml_texts(data)
    assert "无法保真拆分" in _xhtml_texts(data)


def test_a_container_with_only_hidden_paragraphs_does_not_jump_outside():
    """容器内只有隐藏段：链接不能落到容器外的下一节。"""
    toc = '<ul><li><a href="c1.xhtml#inside">Inside container</a></li></ul>'
    chapter = """<div id="inside"><p class="gone">SECRET HIDDEN PARAGRAPH</p></div>
<h2>Unrelated next section</h2><p>Other text.</p>"""
    source = _epub([
        {"href": "toc.xhtml", "body": toc},
        {"href": "c1.xhtml", "body": chapter, "stylesheet": "book.css"},
    ], stylesheets={"book.css": HIDDEN_CSS})
    # 段落顺序：目录条目 0，隐藏段 1，无关章节标题 2，其他正文 3。
    pairs = [
        {"source": "Inside container", "target": "目录条目", SOURCE_REFS: (0,)},
        {"source": "Unrelated next section", "target": "无关章节", SOURCE_REFS: (2,)},
        {"source": "Other text.", "target": "其他正文", SOURCE_REFS: (3,)},
    ]
    data, report = build_translation_epub(_state(pairs), source)
    assert report["linked_toc_count"] == 0, report
    assert "无关章节" in _xhtml_texts(data)


def test_a_directory_entry_that_points_into_a_mixed_group_is_not_linked():
    """多 ref 目录条目真正指向混合组：不生成链接，但给出提示并计数。"""
    # 目录条目用显式 href 指向章节里带 id 的可见段（混合组的第二行），
    # 这样链接目的地就是那个不会输出译文的组。
    toc = '<ul><li><a href="c1.xhtml#p4">Visible paragraph.</a></li></ul>'
    chapter = ("""<h2 id="ch1">Visible chapter heading</h2>
<p class="gone">SECRET HIDDEN PARAGRAPH</p>
<p id="p4">Visible paragraph.</p>""")
    source = _epub([
        {"href": "toc.xhtml", "body": toc},
        {"href": "c1.xhtml", "body": chapter, "stylesheet": "book.css"},
    ], stylesheets={"book.css": HIDDEN_CSS})
    # 段落顺序：目录条目 0，章节标题 1，隐藏段 2，可见正文 3。
    merged = {"source": "SECRET HIDDEN PARAGRAPH\nVisible paragraph.",
              "target": "隐藏的译文\n可见正文", SOURCE_REFS: (2, 3)}
    pairs = [
        {"source": "Visible paragraph.", "target": "目录条目", SOURCE_REFS: (0,)},
        {"source": "Visible chapter heading", "target": "第一章标题", SOURCE_REFS: (1,)},
        merged,
    ]
    data, report = build_translation_epub(_state(pairs), source)
    assert report["mixed_hidden_group_count"] == 1
    assert report["linked_toc_count"] == 0, "不输出译文的组不能成为链接目标"
    text = _xhtml_texts(data)
    assert "隐藏的译文" not in text
    assert "无法保真拆分" in text
