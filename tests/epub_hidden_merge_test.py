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


def test_a_mixed_hidden_group_shows_only_the_visible_translation():
    source = _epub([{"href": "c1.xhtml", "body": HIDDEN_BODY, "stylesheet": "book.css"}],
                   stylesheets={"book.css": HIDDEN_CSS})
    # 合并操作：一个 pair，refs = [隐藏段, 可见段]，译文用换行拼接。
    merged = {"source": "SECRET HIDDEN PARAGRAPH\nVisible paragraph after the hidden one.",
              "target": "隐藏的译文\n可见的译文", SOURCE_REFS: (1, 2)}
    data, report = build_translation_epub(_state([merged]), source)
    text = _xhtml_texts(data)
    assert "可见的译文" in text
    assert "隐藏的译文" not in text, "隐藏目录项的译文不能重新显示出来"
    assert report["mixed_hidden_group_count"] == 0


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
