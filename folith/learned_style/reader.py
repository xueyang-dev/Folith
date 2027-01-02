"""把一份资料读成段落。只读，不写盘，不联网，错误信息里不带原文。"""
from __future__ import annotations

import io
import re
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Tuple
from xml.etree import ElementTree

from folith import source_languages
from folith.engine.migration_report import language_compatibility
from folith.word_count import count_text

FORMATS = ("docx", "epub", "txt", "tmx")
MAX_FILE_BYTES = 50 * 1024 * 1024
MAX_UNPACKED_BYTES = 400 * 1024 * 1024
MIN_UNITS = 1000            # 少于这个字数统计没有意义，不能用
RECOMMENDED_UNITS = 10000   # 建议的字数
MAX_TITLE = 40

_SKIPPED_TITLE = re.compile(
    r"^(?:译者?(?:序|前言|后记|的话|注)|(?:推荐|代|自|原|中文版|再版|作者)?序(?:言|文)?[一二三四五]?|前言|后记|跋|"
    r"目录|目次|版权(?:页|信息|声明)?|参考(?:文献|书目|资料)|引用文献|注释|尾注|脚注|致谢|鸣谢|附录.{0,20}|索引|"
    r"(?:translator.?s\s+)?(?:preface|foreword|note|afterword)|(?:table of )?contents|copyright.{0,20}|"
    r"references|works cited|(?:select(?:ed)? )?bibliography|(?:end|foot)?notes|acknowledge?ments?|index|"
    r"appendi(?:x|ces).{0,20})$", re.I)
_CHAPTER_TITLE = re.compile(
    r"^(?:第\s*[0-9〇零一二三四五六七八九十百]+\s*[章节回卷部篇幕]|(?:chapter|part|book)\s+[\dIVXLC]+\b"
    r"|尾声|楔子|引子|epilogue|prologue).{0,40}$", re.I)
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


class SourceProblem(ValueError):
    """资料不能用。``code`` 供界面选择说明文字。"""

    def __init__(self, code: str, **facts: Any):
        super().__init__(code)
        self.code = code
        self.facts = facts


@dataclass
class Passage:
    text: str
    source: str = ""     # 对应的原文；没有就是空串
    where: str = ""      # 章节标题


@dataclass
class Reading:
    name: str
    format: str
    language: str = ""
    source_language: str = ""
    passages: List[Passage] = field(default_factory=list)
    skipped_sections: List[str] = field(default_factory=list)
    skipped_foreign: int = 0
    skipped_units: int = 0    # TMX 里读不出或语言不符的单元

    @property
    def units(self) -> int:
        return sum(count_text(p.text)["words"] for p in self.passages)

    @property
    def bilingual(self) -> bool:
        return any(p.source for p in self.passages)


_SCRIPTS = (("han", re.compile("[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")), ("kana", re.compile("[\u3040-\u30ff]")),
            ("hangul", re.compile("[\uac00-\ud7a3]")), ("latin", re.compile("[A-Za-z\u00c0-\u024f]")),
            ("cyrillic", re.compile("[\u0400-\u04ff]")), ("arabic", re.compile("[\u0600-\u06ff]")),
            ("hebrew", re.compile("[\u0590-\u05ff]")))


def script_of(text: str) -> str:
    """段落的主要文字；没有字母和汉字时返回空串。"""
    counts = Counter({name: len(rx.findall(text)) for name, rx in _SCRIPTS})
    # 汉字一个就是一个词，拉丁字母约五个才是一个词。
    counts["latin"] = (counts["latin"] + 4) // 5
    if counts["kana"] and counts["kana"] * 5 >= counts["han"]:
        return "kana"
    name, count = counts.most_common(1)[0]
    return name if count else ""


def language_of(texts: List[str]) -> str:
    """按全文抽样判断语言：取开头、中间、结尾，避免被外文题词带偏。"""
    joined = "\n".join(texts)
    size = 6000
    if len(joined) > size * 3:
        middle = len(joined) // 2
        joined = joined[:size] + joined[middle:middle + size] + joined[-size:]
    if script_of(joined) == "han":   # 中文里夹几个假名不算日文
        joined = re.sub("[\u3040-\u30ff]", "", joined)
    return source_languages.detect(joined)


def _check_archive(data: bytes) -> None:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if sum(item.file_size for item in archive.infolist()) > MAX_UNPACKED_BYTES:
                raise SourceProblem("too_large")
    except zipfile.BadZipFile as exc:
        raise SourceProblem("unreadable") from exc


# 读取结果统一成 [(级别, 标题)] 与段落混排的列表；级别 0 表示正文。
_Block = Tuple[int, str, str]    # (标题级别, 文字, 对应原文)


def _docx_text(paragraph) -> str:
    parts = []
    for node in paragraph.iter(_W + "t", _W + "tab", _W + "br"):
        owner = node.getparent()
        while owner is not None and owner.tag != _W + "p":   # 文本框里的段落不算本段
            owner = owner.getparent()
        if owner is paragraph:
            parts.append(node.text or "" if node.tag == _W + "t" else " ")
    return "".join(parts).strip()


def _docx_blocks(data: bytes, script: str) -> List[_Block]:
    from docx import Document
    from docx.text.paragraph import Paragraph

    from folith.project_style import _docx_heading_level

    _check_archive(data)
    document = Document(io.BytesIO(data))
    blocks: List[_Block] = []
    for child in document.element.body.iterchildren():
        if child.tag == _W + "p":
            text = _docx_text(child)
            if text:
                blocks.append((_docx_heading_level(Paragraph(child, document)), text, ""))
        elif child.tag == _W + "tbl":     # 只收原文、译文并列的双语表格
            for row in child.iter(_W + "tr"):
                cells = ["\n".join(filter(None, map(_docx_text, cell.iter(_W + "p"))))
                         for cell in row.iterchildren(_W + "tc")]
                ours = [c for c in cells if script_of(c) == script]
                others = [c for c in cells if script_of(c) not in ("", script)]
                if len(ours) == 1 and len(others) == 1:
                    blocks.append((0, ours[0], others[0]))
    return blocks


def _epub_blocks(data: bytes) -> List[_Block]:
    from folith.text_import import extract_text_source

    _check_archive(data)
    chapters, _unsupported, _facts = extract_text_source("x.epub", data, per_chapter=True)
    blocks: List[_Block] = []
    for chapter in chapters:
        chapter = [text.strip() for text in chapter if text.strip()]
        if not chapter:
            continue
        first = chapter[0]
        titled = len(first) <= MAX_TITLE and not re.search(r"[。！？!?,，；;”」]$", first)
        blocks.append((1, first if titled else "", ""))
        blocks.extend((0, text, "") for text in chapter[1 if titled else 0:])
    return blocks


def _txt_blocks(data: bytes) -> List[_Block]:
    from folith.text_import import decode_text

    text = decode_text(data)
    parts = [re.sub(r"\s*\n\s*", "\n", part).strip() for part in re.split(r"\n\s*\n", text)]
    parts = [part for part in parts if part]
    lines = [line.strip() for line in text.split("\n") if line.strip()]
    # 不少 TXT 一行就是一段、没有空行；固定宽度折行的英文则要按空行分段。
    if len(parts) * 3 < len(lines) and script_of(text) != "latin":
        parts = lines
    return [(1 if len(part) <= MAX_TITLE and (_CHAPTER_TITLE.match(part) or _SKIPPED_TITLE.match(part)) else 0,
             part.replace("\n", " ") if script_of(part) == "latin" else part, "") for part in parts]


def _drop_sections(blocks: List[_Block]) -> Tuple[List[Tuple[str, str, str]], List[str]]:
    """去掉序言、参考文献等部分。

    某一部分占到全书三成以上，多半是它后面的标题没认出来，正文被算了进去：
    这样的部分保留。
    """
    rows, skipped = [], {}      # rows: (段落, 所属的跳过部分编号或 None)
    where, skip_level, current = "", 0, None
    for level, text, source in blocks:
        if level:
            if skip_level and level <= skip_level:
                skip_level, current = 0, None
            if not skip_level:
                where = text[:MAX_TITLE]
                if _SKIPPED_TITLE.match(text.strip()):
                    skip_level, current = level, len(skipped)
                    skipped[current] = [where, 0]
            continue
        rows.append(((text, source, where), current))
        if current is not None:
            skipped[current][1] += len(text)
    limit = 0.3 * sum(len(row[0]) for row, _section in rows)
    dropped = {section for section, (_name, size) in skipped.items() if size <= limit}
    return ([row for row, section in rows if section not in dropped],
            [name for section, (name, _size) in skipped.items() if section in dropped])


def _pair_up(rows: List[Tuple[str, str, str]], script: str) -> Tuple[List[Passage], int]:
    """双语对照的书里，外文段紧接着译文段：把外文当作这段的原文。"""
    scripts = [script_of(text) for text, _source, _where in rows]
    foreign = sum(1 for s in scripts if s not in ("", script))
    ours = sum(1 for s in scripts if s == script)
    followed = sum(1 for a, b in zip(scripts, scripts[1:]) if a not in ("", script) and b == script)
    alternating = foreign >= 5 and followed >= 0.8 * foreign and followed >= 0.6 * ours
    passages, pending, dropped = [], "", 0
    for (text, source, where), own in zip(rows, scripts):
        if own not in ("", script):
            pending = text if alternating else ""
            dropped += 0 if alternating else 1
            continue
        passages.append(Passage(text, source or pending, where))
        pending = ""
    return passages, dropped


def _read_tmx(data: bytes, target_lang: str, reading: Reading) -> None:
    from folith.engine.glossary_checks import _local_name, _tmx_seg_text, _xml_lang

    if b"<!ENTITY" in data or "<!ENTITY".encode("utf-16-le") in data:
        raise SourceProblem("unreadable")
    root = ElementTree.fromstring(data)
    header = next((n for n in root if _local_name(n.tag) == "header"), None)
    declared_source = str(header.get("srclang") or "") if header is not None else ""
    if declared_source.casefold() == "*all*":
        declared_source = ""
    languages, seen = Counter(), set()
    for tu in root.iter():
        if _local_name(tu.tag) != "tu":
            continue
        sides = []
        for tuv in tu:
            if _local_name(tuv.tag) != "tuv":
                continue
            seg = next((n for n in tuv if _local_name(n.tag) == "seg"), None)
            text = _tmx_seg_text(seg) if seg is not None else None
            if text and text.strip():
                sides.append((_xml_lang(tuv), text.strip()))
        source_lang = str(tu.get("srclang") or declared_source or (sides[0][0] if sides else ""))
        # 只学译文一侧：原文一侧即使语言相同，也不是译者写的。
        targets = [s for i, s in enumerate(sides)
                   if (s[0].casefold() != source_lang.casefold() if s[0] and source_lang else i > 0)]
        ours = [s for s in targets if language_compatibility(s[0], target_lang) != "different"]
        for lang, _text in targets:
            languages[lang] += 1
        if not ours:
            reading.skipped_units += 1
            continue
        chosen = ours[0]
        if chosen[1] in seen:
            continue
        seen.add(chosen[1])
        original = next((s for s in sides if s is not chosen), ("", ""))
        reading.source_language = reading.source_language or original[0]
        reading.passages.append(Passage(chosen[1], original[1]))
    if not reading.passages and languages:
        declared = languages.most_common(1)[0][0]
        raise SourceProblem("language", language=source_languages.match(declared) or declared)


def read(filename: str, data: bytes, target_lang: str) -> Reading:
    """读一份资料。不能用时抛 :class:`SourceProblem`。"""
    suffix = Path(filename).suffix.lower().lstrip(".")
    if suffix not in FORMATS:
        raise SourceProblem("format")
    if len(data) > MAX_FILE_BYTES:
        raise SourceProblem("too_large")
    reading = Reading(name=Path(filename).stem, format=suffix)
    script = script_of(source_sample(target_lang))
    try:
        if suffix == "tmx":
            _read_tmx(data, target_lang, reading)
        else:
            blocks = {"docx": lambda: _docx_blocks(data, script), "epub": lambda: _epub_blocks(data),
                      "txt": lambda: _txt_blocks(data)}[suffix]()
            rows, reading.skipped_sections = _drop_sections(blocks)
            reading.passages, reading.skipped_foreign = _pair_up(rows, script)
            if not reading.passages and rows:    # 全是别的文字：留给下面报语言不符
                reading.passages = [Passage(*row) for row in rows]
    except SourceProblem:
        raise
    except Exception as exc:  # noqa: BLE001 - 损坏的文件有很多种，界面只需要知道读不出来
        raise SourceProblem("unreadable") from exc
    if not reading.passages:
        raise SourceProblem("empty")
    reading.language = language_of([p.text for p in reading.passages])
    if language_compatibility(reading.language, target_lang) == "different":
        raise SourceProblem("language", language=reading.language, units=reading.units)
    if reading.bilingual and not reading.source_language:
        reading.source_language = language_of([p.source for p in reading.passages if p.source])
    elif reading.source_language:
        reading.source_language = source_languages.match(reading.source_language) or reading.source_language
    if reading.units < MIN_UNITS:
        raise SourceProblem("too_short", units=reading.units, language=reading.language)
    return reading


def source_sample(language: str) -> str:
    """某种语言的文字样例，只用来判断它用哪种文字。"""
    from folith.textual import language_tag

    primary = language_tag(str(language or "")).split("-", 1)[0].casefold()
    return {"zh": "中", "yue": "中", "ja": "かな", "ko": "한", "ru": "Кириллица", "uk": "Кириллица",
            "ar": "العربية", "fa": "العربية", "ur": "العربية", "ug": "العربية", "he": "עברית"}.get(primary, "latin")


def notes_of(reading: Reading) -> Dict[str, Any]:
    """界面在文件名下面说明的事实；不含原文正文。"""
    return {"skipped_sections": list(reading.skipped_sections), "skipped_foreign": reading.skipped_foreign,
            "skipped_units": reading.skipped_units, "bilingual": reading.bilingual,
            "short": reading.units < RECOMMENDED_UNITS}
