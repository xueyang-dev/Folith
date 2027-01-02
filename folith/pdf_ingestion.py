"""Deterministic PDF layout extraction and paragraph reconstruction.

The extractor deliberately keeps layout evidence until after block roles are
classified. Footnotes and running furniture are therefore never fed into the
paragraph joiner merely because a preceding sentence is open. Captions are
readable content (#874), so they are kept as their own translation units.
"""
from __future__ import annotations

import bisect
import math
import re
import statistics
from collections import Counter, defaultdict
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from folith.lazy_imports import LazyModule
from folith.textual import is_unspaced_cjk_character

# #659: PyMuPDF is only needed when a PDF is actually parsed.
fitz = LazyModule("pymupdf")


SENTENCE_TERMINAL = set('.!?"”’…:;。！？؟۔)')
ORNAMENT_RE = re.compile(r"^[\s*•·▪◦‣❦❧—–\-]{1,12}$")
PAGE_NUMBER_RE = re.compile(
    r"^\s*(?:page\s+)?\d{1,4}(?:\s*(?:of|/)\s*\d{1,4})?\s*$",
    re.IGNORECASE,
)
CAPTION_CUE_RE = re.compile(
    r"^(?:fig(?:ure)?\.?\s*\d+|plate\s*\d+|photo(?:graph)?\.?|"
    r"image\s*\d+|table\s*\d+|source\s*:|courtesy\s*:)",
    re.IGNORECASE,
)
BIBLIOGRAPHY_CUE_RE = re.compile(r"^\s*(?:\[\d+\]|\d+[.)])\s+\S")
BIBLIOGRAPHY_NUMBER_RE = re.compile(r"^\s*(?:\[(\d+)\]|(\d+)[.)])\s+\S")
BIBLIOGRAPHY_HEADING_RE = re.compile(
    r"^(?:(?:\d+[.)、]\s*)?"
    r"(?:references(?:\s+and\s+notes)?|bibliography|works\s+cited|"
    r"works\s+consulted|literature\s+cited)|参考文献|參考文獻)$",
    re.IGNORECASE,
)
ABBREV_RE = re.compile(
    r"\b(?:Lt|Col|Gen|Maj|Capt|Sgt|Brig|Mr|Mrs|Ms|Dr|St|No|Vol|pp|"
    r"e\.g|i\.e|vs|etc|a\.m|p\.m|U\.S|A\.F|B\.C|A\.D)\.",
    re.IGNORECASE,
)

SKIPPED_ROLES = {
    "footnote", "header", "footer", "page_number", "ornament", "image",
}
#: Roles translated as ordinary text.  ``caption`` is here on purpose (#874):
#: figure captions and table source notes are readable native text, and skipping
#: them silently dropped whole sentences (including method details inside the
#: caption).  Headers/footers/page numbers stay furniture.
JOINABLE_ROLES = {"body", "quote", "bibliography"}

#: Readable roles that must never disappear silently.  If such a block is not
#: represented in the extracted paragraphs, the import report states how many
#: and where, instead of claiming a complete extraction.
READABLE_ROLES = {"caption"}
_READABLE_ROLE_LABELS = {"caption": "图注与表注"}

#: 脚注多证据判定（见 :func:`_footnote_evidence`）。旧的 0.78 单阈值保留为快速路径；
#: 真实报告里脚注字号常是正文的 0.8 倍左右，落在阈值外。
FOOTNOTE_FAST_SIZE_RATIO = 0.78
FOOTNOTE_SIZE_RATIO = 0.9
FOOTNOTE_REGION_MIN = 0.6
FOOTNOTE_LEAD_RE = re.compile(r"^\s*(\d{1,3}|[*†‡§])(?=\s|\D)")
#: 分隔线：很短的水平线（宽度不超过页宽一半、近乎零高度），位于脚注块之上。
FOOTNOTE_RULE_MAX_WIDTH = 0.5
FOOTNOTE_RULE_MAX_HEIGHT = 2.0
FOOTNOTE_RULE_REACH_EM = 2.0
FOOTNOTE_GAP_EM = 1.0
#: Numbered list entries may skip a number whose block lost its own number.
SERIES_MAX_STEP = 3
#: 夹层记录：B 路径只愿意跨过这样的页底小字号记录。
BRIDGE_SIZE_RATIO = 0.95
BRIDGE_MAX_RECORDS = 3

#: PyMuPDF span flags 的 bold 位（bit 4）。``_font_metrics`` 把它按 ``max()`` 聚合，
#: 所以**一个**加粗 span 就能把整行/整块点亮——单看这一位不足以断言"这块是标题"。
FONT_FLAG_BOLD = 16

#: 加粗要算「整块的排版」必须覆盖过半**字符**（见 :func:`_bold_share`）。
BOLD_DOMINANCE_MIN = 0.5

#: 加粗分支的字号下限（相对正文）：**比正文还小**的加粗文本不是标题。
#:
#: 本仓实测：一篇期刊的摘要在窄栏里排 10.75pt（正文 11.7pt，0.92×），字体回退在
#: 个别字符上换成了带 bold 位的替代字体 → ``font_flags`` 的 max() 把整行点亮，
#: 整段摘要被逐行判成 ``heading``。标题从定义上不小于它统领的正文，所以这一条
#: 不会有真标题被误伤；0.92× 同时还在 ``header``/``footer`` 的 0.9× 阈值之上，
#: 所以它落进 ``quote`` 是唯一正确的归宿。
HEADING_BOLD_MIN_SIZE_RATIO = 0.98

# --- 扫描件上的 OCR 文本层（「图片 + 隐形文字」页）-------------------------------
# 扫描书（Internet Archive、OCRmyPDF、扫描仪自带 OCR）每页是一张整页图片，上面盖
# 一层**隐形**文字（render mode 3，PyMuPDF 里 span 的 ``alpha == 0``）。这层文字的
# 几何是 OCR 估出来的，不是排版：
#
# * 字号逐词抖动（为了让隐形字宽对上图里的词宽），所以"排版一致"的字号判据失效；
# * 行起点逐行抖动，居中排版（封底、扉页）每行起点都不同，"缩进 = 新段"失效；
# * 图里的纹理、装饰会被识别成 ``©`` ``.`` ``—`` 这类孤立符号行，夹在正文行之间，
#   把本该相连的两行隔开；
# * 整页图片让每一行都"挨着图片"，图注判据会把正文行当成图注静默丢掉。
#
# 这类页面改用只依赖**行距**的判据（见 :func:`_overlay_continues`）。
#: 一页的字符里隐形文字占到这个比例，就按 OCR 文本层处理。
OCR_OVERLAY_INVISIBLE_SHARE = 0.6
#: 图片面积占页面这个比例以上算"整页背景图"：它不是图注能依附的插图。
FULL_PAGE_IMAGE_AREA = 0.85
#: 两行之间的空白超过这么多个行高，就是段间空行。
OVERLAY_PARAGRAPH_GAP = 0.9
#: 上一行没结句时允许的行距上限（行高倍数）。
OVERLAY_OPEN_GAP = 2.2
#: 左对齐时，起点右移超过这么多个行高算首行缩进。
OVERLAY_INDENT = 0.8
#: 两行的水平中点相差在这么多个行高以内、起点却不对齐，算居中排版。
OVERLAY_CENTRE_TOLERANCE = 1.5
#: 结句的上一行如果右端离文本右边界还差这么多个行高，就是段末短行。
OVERLAY_SHORT_LINE = 3.0
_ALNUM_RE = re.compile(r"[^\W_]")
#: OCR 层行内的孤立噪声记号（图里的竖线、下划线、波纹）：整词只由这些字符组成时删掉。
#: 破折号、引号等真标点不在其列。
_OVERLAY_NOISE_TOKEN_RE = re.compile(r"(?<!\S)[_|¦~=]+(?!\S)")


#: 标题里可以小写的虚词（Title Case 惯例）。
_TITLE_MINOR_WORDS = {
    "a", "an", "and", "as", "at", "but", "by", "for", "from", "in", "into",
    "nor", "of", "on", "or", "the", "to", "with",
}
#: OCR 层上，按字号判成标题的块至少要有这么多实词首字母大写。
OVERLAY_HEADING_CAPITALISED_SHARE = 0.6


def _looks_like_title(text: str) -> bool:
    """文字本身像不像标题：全大写，或实词大多首字母大写（Title Case）。

    OCR 层的字号逐词抖动，封底一类居中的正文块常被估得比正文大一截，单凭字号
    会被判成标题、从而不再和上下文拼接。真标题（``The Moving Shelves``
    ``in the Middle of Nowhere``）的写法本身就是证据，正文句子不是。
    """
    words = re.findall(r"[^\W\d_][\w’'-]*", text)
    content = [word for word in words if word.casefold() not in _TITLE_MINOR_WORDS]
    if not words:
        # 纯数字的章题（``00:00:00``）没有大小写可看。
        return any(char.isdigit() for char in text)
    if not content:
        return False
    capitalised = sum(1 for word in content if word[:1].isupper())
    return capitalised / len(content) >= OVERLAY_HEADING_CAPITALISED_SHARE


def _is_full_page_image(block: Dict[str, Any]) -> bool:
    width = float(block.get("page_width") or 0)
    height = float(block.get("page_height") or 0)
    if width <= 0 or height <= 0:
        return False
    area = float(block.get("x1", 0) - block.get("x0", 0)) * float(
        block.get("y1", 0) - block.get("y0", 0))
    return area >= width * height * FULL_PAGE_IMAGE_AREA


def page_text_dict(page) -> Dict[str, Any]:
    """Return ``page.get_text("dict")`` without PNG-encoding embedded images.

    PyMuPDF's ``TEXTFLAGS_DICT`` includes ``TEXT_PRESERVE_IMAGES``, which
    re-encodes every image block to PNG (~75 ms/page for large embedded
    images).  This helper strips that flag so text extraction takes ~3 ms/page,
    then splices lightweight image-block stubs back from
    ``page.get_image_info()`` (~0.2 ms/page) to preserve the original block
    list structure.

    Every consumer that uses the result only needs ``type`` and ``bbox`` for
    image blocks (type 1); none reads image bytes from the dict.  Block
    positions in the list are identical to the full dict so
    ``"p{n}-b{raw_number}"`` block IDs produced by :func:`extract_layout_blocks`
    are unchanged.

    Falls back to ``page.get_text("dict")`` (with image bytes) for any page
    where the splice cannot be verified, so callers are never left with an
    inconsistent block list.
    """
    try:
        flags = fitz.TEXTFLAGS_DICT & ~fitz.TEXT_PRESERVE_IMAGES
        text_dict = page.get_text("dict", flags=flags)
        image_info = page.get_image_info()

        if not image_info:
            return text_dict

        text_blocks: List[Dict[str, Any]] = list(text_dict.get("blocks") or [])
        n_img = len(image_info)
        total = len(text_blocks) + n_img

        # Build image-block stubs keyed by their original block index
        # ("number" from get_image_info matches the block's position in the
        # full get_text("dict") result).
        #
        # get_image_info() gives the raw placement rect which may extend
        # slightly outside the page (no CropBox clipping).  page.get_text()
        # clips to the CropBox.  Intersect with page.rect so bbox values are
        # identical to what the full dict returns.
        page_rect = page.rect
        image_by_number: Dict[int, Dict[str, Any]] = {}
        for info in image_info:
            num = info.get("number")
            if num is None:
                return page.get_text("dict")  # missing "number" — fall back
            num = int(num)
            if num in image_by_number:
                return page.get_text("dict")  # duplicate — fall back
            raw_bbox = info["bbox"]
            # Clip to CropBox to match the coordinates returned by get_text("dict").
            clipped = fitz.Rect(raw_bbox) & page_rect
            image_by_number[num] = {"type": 1, "number": num, "bbox": tuple(clipped)}

        # Sanity: all image block indices must fit within [0, total)
        if image_by_number and max(image_by_number) >= total:
            return page.get_text("dict")

        # Merge: image stubs at their original positions; text blocks fill gaps
        result: List[Optional[Dict[str, Any]]] = [None] * total
        for num, stub in image_by_number.items():
            result[num] = stub

        text_iter = iter(text_blocks)
        for i in range(total):
            if result[i] is None:
                tb = next(text_iter, None)
                if tb is None:
                    return page.get_text("dict")  # ran out of text blocks — fall back
                # Without images MuPDF numbers text blocks from 0; the full dict
                # numbers every block by its position, images included.
                result[i] = {**tb, "number": i}

        if any(r is None for r in result):
            return page.get_text("dict")  # unfilled slot — fall back

        return {**text_dict, "blocks": result}
    except Exception:  # noqa: BLE001
        return page.get_text("dict")


def _page_is_ocr_overlay(page_dict: Dict[str, Any]) -> bool:
    """这一页的文字是不是盖在扫描图上的隐形 OCR 层。"""
    total = invisible = 0
    for raw in page_dict.get("blocks") or []:
        if int(raw.get("type") or 0) != 0:
            continue
        for line in raw.get("lines") or []:
            for span in line.get("spans") or []:
                size = len(str(span.get("text") or "").strip())
                total += size
                if span.get("alpha") == 0:
                    invisible += size
    return bool(total) and invisible / total >= OCR_OVERLAY_INVISIBLE_SHARE


def _bbox(value: Sequence[Any]) -> Dict[str, float]:
    values = list(value or [])[:4]
    values += [0.0] * (4 - len(values))
    x0, y0, x1, y1 = (float(item or 0) for item in values)
    return {
        "x0": x0,
        "y0": y0,
        "x1": x1,
        "y1": y1,
        "width": max(0.0, x1 - x0),
        "height": max(0.0, y1 - y0),
    }


def _normalise_line(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "").strip())


def _normalise_repeat(text: str) -> str:
    return re.sub(r"\d+", "#", _normalise_line(text)).casefold()


_ROMAN_NUMERAL_RE = re.compile(
    r"^(?:m{0,3}(?:cm|cd|d?c{0,3})(?:xc|xl|l?x{0,3})(?:ix|iv|v?i{0,3}))$"
)
_HEADER_STRUCTURAL_PREFIX_RE = re.compile(
    r"\b(?:part|chapter|section|appendix|vol(?:ume)?|book|act|scene|"
    r"table|fig(?:ure)?|tier|phase|level|type|no|pp?)\.?$",
    re.IGNORECASE,
)
_HEADER_BIB_INITIAL_RE = re.compile(r"^(?:[A-Z]\.){1,3}$")


def _roman_to_int(token: str) -> Optional[int]:
    """Parse a valid lowercase Roman numeral (1..150), rejecting ordinary words."""
    value = str(token or "")
    if not value or not value.islower() or not _ROMAN_NUMERAL_RE.fullmatch(value):
        return None
    digits = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100, "d": 500, "m": 1000}
    total = 0
    prev = 0
    for ch in reversed(value):
        cur = digits[ch]
        total += -cur if cur < prev else cur
        prev = cur
    return total if 1 <= total <= 150 else None


def _extract_edge_page_number(
    text: str, *, max_number: int = 3000
) -> Optional[Tuple[str, int, str]]:
    """Return ``(side, value, kind)`` for a running page number at either edge."""
    tokens = _normalise_line(text).split()
    if len(tokens) < 2:
        return None
    last = tokens[-1]
    prev = tokens[-2]
    # Index entries end with ``, 101`` or ``, 20–1``; citations end with ``p. 13``.
    if not prev.endswith((",", ";")) and not _HEADER_STRUCTURAL_PREFIX_RE.search(prev):
        if re.fullmatch(r"\d{1,4}", last):
            val = int(last)
            if 1 <= val <= max_number:
                return ("right", val, "arabic")
        roman = _roman_to_int(last)
        if roman is not None:
            return ("right", roman, "roman")
    first = tokens[0]
    second = tokens[1]
    if not _HEADER_BIB_INITIAL_RE.fullmatch(second):
        if re.fullmatch(r"\d{1,4}", first):
            val = int(first)
            if 1 <= val <= max_number:
                return ("left", val, "arabic")
        roman = _roman_to_int(first)
        if roman is not None:
            return ("left", roman, "roman")
    return None


def _normalise_header_key(text: str) -> str:
    """Normalise a margin block for repetition across Arabic and Roman page numbers."""
    normalised = _normalise_line(text)
    edge = _extract_edge_page_number(normalised)
    if edge is not None:
        tokens = normalised.split()
        if edge[0] == "left":
            tokens[0] = "#"
        else:
            tokens[-1] = "#"
        normalised = " ".join(tokens)
    return re.sub(r"\d+", "#", normalised).casefold()


def _line_is_rotated(line: Dict[str, Any]) -> bool:
    """True when a text line runs vertically (rotated ±90° relative to X axis)."""
    direction = line.get("dir")
    if not direction or len(direction) < 2:
        return False
    dx, dy = float(direction[0] or 0), float(direction[1] or 0)
    return abs(dy) > 0.7 and abs(dy) > abs(dx)


def _visual_line_rows(lines: Sequence[Dict[str, Any]]) -> List[List[Dict[str, Any]]]:
    """Group line objects whose vertical extents share the same visual baseline."""
    rows: List[List[Dict[str, Any]]] = []
    for line in lines:
        if not _normalise_line(line.get("text")):
            continue
        y0, y1 = float(line.get("y0") or 0), float(line.get("y1") or 0)
        h = max(0.0, y1 - y0)
        if rows:
            prev = rows[-1][-1]
            py0, py1 = float(prev.get("y0") or 0), float(prev.get("y1") or 0)
            ph = max(0.0, py1 - py0)
            min_h = min(h, ph)
            if min_h > 0 and _overlap(py0, py1, y0, y1) >= 0.5 * min_h:
                rows[-1].append(line)
                continue
        rows.append([line])
    return rows


def _is_single_visual_row(block: Dict[str, Any]) -> bool:
    """True when every non-empty line in the block shares one visual row."""
    if block.get("rotated_text"):
        return False
    lines = [ln for ln in (block.get("lines") or []) if _normalise_line(ln.get("text"))]
    if not lines:
        return False
    return len(_visual_line_rows(lines)) == 1


def _font_metrics(spans: Sequence[Dict[str, Any]]) -> Tuple[float, int, List[str]]:
    sizes = [
        float(span.get("size") or 0)
        for span in spans
        if float(span.get("size") or 0) > 0
    ]
    flags = [int(span.get("flags") or 0) for span in spans]
    fonts = [str(span.get("font") or "") for span in spans if span.get("font")]
    return (
        statistics.median(sizes) if sizes else 0.0,
        max(flags) if flags else 0,
        sorted(set(fonts)),
    )


def _bold_share(spans: Sequence[Dict[str, Any]]) -> float:
    """加粗 span 覆盖的**字符**占比（按 span 文本长度加权）。

    ``_font_metrics`` 的 ``font_flags`` 用 ``max()`` 聚合：一个加粗 span 就能把整行
    点亮。真实 PDF 里这常常不是排版意图——本仓实测一篇期刊摘要的引文里，字体回退把
    个别字符换成带 bold 位的替代字体，于是相邻行的 ``font_flags`` 在 4 / 20 之间交替
    而字号完全相同（10.746），整段引文被逐行判成 ``heading``。

    标题的加粗是**整块**的排版属性，所以这里按字符加权——与 ``font_size`` 取
    ``median`` 同源：要么整块是加粗的，要么不是。
    """
    total = 0
    bold = 0
    for span in spans:
        text = str(span.get("text") or "")
        if not text.strip():
            continue
        total += len(text)
        if int(span.get("flags") or 0) & FONT_FLAG_BOLD:
            bold += len(text)
    return (bold / total) if total else 0.0


# --- 脚注/尾注角标（superscript reference marks）---------------------------
# 角标是最容易在抽取阶段被抹掉的一类行内结构：它一旦和正文拼成同一个字符串，
# 下游就无法把它和真实数字（年份、页码、量词）区分开。这里在 span 级别识别，
# 从可翻译文本中剥离，并把几何证据留在 marks 侧表里供保真链路使用。
#
# 判定同时要求「明显更小」和「明显上抬」两个几何条件：只靠 PyMuPDF 的
# superscript 位会把数学指数（x²）也算进来，而指数恰好是同样被标记为上标、
# 但字号与正文相同的一类 span。
SUPERSCRIPT_FLAG = 1
MARKER_TEXT_RE = re.compile(r"^\d{1,3}$")
MARKER_SYMBOL_RE = re.compile(r"^[*†‡§]$")
MARKER_SIZE_RATIO_MAX = 0.82
MARKER_RAISE_EM_MIN = 0.12
# 文档级准入：真正的脚注角标数量多、编号基本递增、并在正文中分散出现；
# 数学指数往往集中在一小段公式里。三者取其二即可排除公式型误判。
MARKER_MIN_COUNT = 3
#: 编号重置只可能落在很小的值上；跌回一个大数字说明这些不是脚注编号。
MARKER_RESET_MAX = 3
MARKER_MIN_MEDIAN_GAP = 40
MARKER_MIN_PAGES = 3
MARKER_RAISE_EM_MAX = 1.5


def _marker_evidence(span: Dict[str, Any], body_size: float,
                     baselines: Sequence[float],
                     *, allow_symbols: bool = False) -> Optional[Dict[str, Any]]:
    """单个 span 的角标证据；不是角标时返回 None。

    ``baselines`` 是所在页正文行的基线（升序）。角标总是坐在它所属正文行的
    基线之上，所以取「第一个高于该 span 的正文基线」作参照，而不是取该 span
    自己所在行的最大 origin_y——后者在 PDF 把角标单独切成一个 line 对象时会
    退化成零抬升，从而漏检。
    """
    text = str(span.get("text") or "").strip()
    is_numeric = bool(MARKER_TEXT_RE.fullmatch(text))
    is_symbol = allow_symbols and bool(MARKER_SYMBOL_RE.fullmatch(text))
    if not (is_numeric or is_symbol):
        return None
    size = float(span.get("size") or 0.0)
    if size <= 0 or body_size <= 0:
        return None
    if size > body_size * MARKER_SIZE_RATIO_MAX:
        return None
    origin = span.get("origin") or (0.0, 0.0)
    origin_y = float(origin[1])
    reference = next((value for value in baselines if value > origin_y + 0.5), None)
    if reference is None:
        return None
    raise_em = (reference - origin_y) / size
    if raise_em < MARKER_RAISE_EM_MIN or raise_em > MARKER_RAISE_EM_MAX:
        return None
    return {
        "text": text,
        "size": round(size, 3),
        "body_size": round(body_size, 3),
        "raise_em": round(raise_em, 3),
        "flags": int(span.get("flags") or 0),
        "bbox": [round(float(v), 3) for v in (span.get("bbox") or [])],
    }


def _page_body_metrics(page_dict: Dict[str, Any]):
    """页面级正文基准：中位字号 + 正文行基线（升序、去重）。"""
    sizes: List[float] = []
    rows: List[Tuple[float, float]] = []
    for raw in page_dict.get("blocks") or []:
        if int(raw.get("type") or 0) != 0:
            continue
        for line in raw.get("lines") or []:
            for span in line.get("spans") or []:
                if not str(span.get("text") or "").strip():
                    continue
                size = float(span.get("size") or 0.0)
                if size <= 0:
                    continue
                sizes.append(size)
                rows.append((size, float((span.get("origin") or (0.0, 0.0))[1])))
    if not sizes:
        return 0.0, []
    body_size = statistics.median(sizes)
    baselines = sorted({y for size, y in rows if size >= body_size * 0.9})
    return body_size, baselines


def _marker_population_is_footnote_like(candidates: Sequence[Dict[str, Any]]) -> bool:
    """文档级准入：排除数学指数一类的上标数字。

    编号会在章节边界重新从 1 开始，所以"序列必须单调"这条判据会把一本正常的书
    整体否掉——实测一份阿拉伯语语料（自带 4,2,1,5,5 的残段编号）叠加正文角标
    后，单调比只有 0.7，于是全文角标被静默放弃。改成只否决"跌回一个大数字"：
    那才是普通数值混进来的特征，而重新从 1 开始是合法的编号重置。
    """
    if len(candidates) < MARKER_MIN_COUNT:
        return False
    values = [int(item["text"]) for item in candidates]
    for previous, current in zip(values, values[1:]):
        if current < previous and current > MARKER_RESET_MAX:
            return False
    positions = [int(item.get("doc_position") or 0) for item in candidates]
    gaps = [b - a for a, b in zip(positions, positions[1:]) if b > a]
    median_gap = statistics.median(gaps) if gaps else 0
    pages = {item.get("page_number") for item in candidates}
    return median_gap >= MARKER_MIN_MEDIAN_GAP or len(pages) >= MARKER_MIN_PAGES


def _strip_markers(spans: Sequence[Dict[str, Any]],
                   evidence: Dict[int, Dict[str, Any]]):
    """返回 (干净文本, marks)；被剥离的角标按其在干净文本中的位置登记。"""
    parts: List[str] = []
    marks: List[Dict[str, Any]] = []
    cursor = 0
    last_char = ""
    for index, span in enumerate(spans):
        text = str(span.get("text") or "")
        item = evidence.get(index)
        if item is None:
            parts.append(text)
            cursor += len(text)
            if text:
                last_char = text[-1]
            continue
        # 角标两侧都不是空白时补一个空格，避免剥离后把两个词粘成一个。
        right = ""
        for later in spans[index + 1:]:
            right = str(later.get("text") or "")
            if right:
                break
        if last_char and not last_char.isspace() and right and not right[:1].isspace():
            parts.append(" ")
            cursor += 1
            last_char = " "
        record = dict(item)
        record["char_start"] = cursor
        marks.append(record)
    return "".join(parts), marks


def build_page_dict_cache(file_bytes: bytes) -> List[Tuple[Dict[str, Any], float, float, bool, str]]:
    """Open the PDF once and cache per-page data under natural page rotation.

    Each entry is ``(page_dict, width, height, has_images, plain_text)``
    where *page_dict* is ``page.get_text("dict")``, *has_images* is
    ``bool(page.get_images())``, and *plain_text* is ``page.get_text()``.

    The tuple is indexed by 0-based page number.  Callers that would
    otherwise re-open the PDF and call ``get_text("dict")`` independently
    can accept this cache and skip the redundant PDF parse.  The cache uses
    natural page rotation (no ``set_rotation(0)``), which is identical to
    what ``superscript_marker_census`` and ``_pdf_scan_page_indices``
    require; ``extract_layout_blocks`` handles rotation internally.

    Returns an empty list on any error so callers fall back to independent
    parsing gracefully.
    """
    cache: List[Tuple[Dict[str, Any], float, float, bool, str]] = []
    try:
        with fitz.open(stream=file_bytes, filetype="pdf") as doc:
            for page in doc:
                d = page_text_dict(page)
                t = page.get_text()
                w = float(page.rect.width)
                h = float(page.rect.height)
                imgs = bool(page.get_images())
                cache.append((d, w, h, imgs, t))
    except Exception:  # noqa: BLE001
        return []
    return cache


def superscript_marker_census(
    file_bytes: bytes,
    *,
    _page_dict_cache: Optional[List[Tuple[Dict[str, Any], float, float, bool, str]]] = None,
) -> Dict[str, Any]:
    """Span-level census of superscript markers in a PDF text layer.

    Cheap on purpose: it never reconstructs paragraphs, so the text-layer
    quality gate can report marker counts before paying for a full extraction.
    ``footnote_body_candidates`` applies the same typographic rule
    ``classify_blocks`` uses for footnote blocks, and exists so that "N markers
    but no note text in this document" is visible to the operator.

    Pass ``_page_dict_cache`` (from :func:`build_page_dict_cache`) to reuse
    already-parsed page dicts and avoid a redundant ``fitz.open`` call.
    """
    markers: List[Dict[str, Any]] = []
    footnote_lines = 0
    try:
        def _iter_pages():
            if _page_dict_cache:
                for page_number, (d, w, h, imgs, t) in enumerate(_page_dict_cache):
                    yield page_number, h, d
            else:
                with fitz.open(stream=file_bytes, filetype="pdf") as doc:
                    for page_number, page in enumerate(doc):
                        yield page_number, float(page.rect.height), page_text_dict(page)

        for page_number, height, page_dict in _iter_pages():
            height = height or 1.0
            body_size, baselines = _page_body_metrics(page_dict)
            for raw in page_dict.get("blocks") or []:
                if int(raw.get("type") or 0) != 0:
                    continue
                for line in raw.get("lines") or []:
                    spans = [s for s in line.get("spans") or []
                             if str(s.get("text") or "")]
                    if not spans:
                        continue
                    for span in spans:
                        found = _marker_evidence(span, body_size, baselines)
                        if found:
                            markers.append({
                                "page_number": page_number + 1,
                                "text": found["text"],
                                "size": found["size"],
                                "raise_em": found["raise_em"],
                            })
                    line_size = _font_metrics(spans)[0] or body_size
                    text = _normalise_line(
                        "".join(str(s.get("text") or "") for s in spans))
                    box = _bbox(line.get("bbox"))
                    if (body_size and line_size <= body_size * 0.78
                            and box["y0"] > height * 0.68
                            and len(text) > 20):
                        footnote_lines += 1
    except Exception:  # noqa: BLE001 - a census must never break ingestion
        return {"status": "unavailable", "marker_count": 0,
                "marker_pages": [], "footnote_body_candidates": 0}
    page_numbers = sorted({item["page_number"] for item in markers})
    return {
        "status": "ok",
        "marker_count": len(markers),
        "marker_pages": page_numbers,
        "footnote_body_candidates": footnote_lines,
        "sample": markers[:5],
        "note": ("正文含角标但未发现脚注正文，角标已按引用标记剥离"
                 if markers and not footnote_lines else ""),
    }


def extract_layout_blocks(
    file_bytes: bytes,
    *,
    _page_dict_cache: Optional[List[Tuple[Dict[str, Any], float, float, bool, str]]] = None,
) -> List[Dict[str, Any]]:
    """Extract text and image blocks while retaining page/layout metadata.

    Returned objects are plain dictionaries so they can be inspected in tests
    and persisted as JSON without introducing a second state model.

    Footnote reference marks are removed from the translatable text and kept in
    ``marks`` (additive key) so that fidelity/provenance consumers can still
    place them, while translation never sees a bare digit glued to a sentence.

    Pass ``_page_dict_cache`` (from :func:`build_page_dict_cache`) to reuse
    already-parsed page dicts for non-rotated pages.  Rotated pages still call
    ``page.get_text("dict")`` after ``set_rotation(0)`` so the geometry is
    correct.  The cache is indexed by 0-based page number; if a page falls
    outside the cache length the dict is recomputed normally.
    """
    blocks: List[Dict[str, Any]] = []
    all_candidates: List[Dict[str, Any]] = []
    block_pending: List[Tuple[List[Dict[str, Any]], List[Any]]] = []
    doc_position = 0
    with fitz.open(stream=file_bytes, filetype="pdf") as doc:
        order = 0
        for page_number, page in enumerate(doc):
            # Text geometry is unrotated PDF space, including rotated pages.
            original_rotation = page.rotation  # read before set_rotation
            page.set_rotation(0)
            width, height = float(page.rect.width), float(page.rect.height)
            # Reuse the cached dict when the page was already at rotation 0
            # (natural and normalised dicts are then identical).
            if (_page_dict_cache is not None
                    and original_rotation == 0
                    and page_number < len(_page_dict_cache)):
                page_dict = _page_dict_cache[page_number][0]
            else:
                page_dict = page_text_dict(page)
            page_body_size, baselines = _page_body_metrics(page_dict)
            ocr_overlay = _page_is_ocr_overlay(page_dict)
            rules = _page_rules(page, width)
            line_heights = [
                float(line["bbox"][3]) - float(line["bbox"][1])
                for raw in page_dict.get("blocks") or [] if int(raw.get("type") or 0) == 0
                for line in raw.get("lines") or []
                if len(line.get("bbox") or ()) == 4
                and float(line["bbox"][3]) > float(line["bbox"][1])
            ]
            page_line_height = (
                statistics.median(line_heights) if line_heights else 0.0
            )
            line_right_edges = sorted(
                float(line["bbox"][2])
                for raw in page_dict.get("blocks") or [] if int(raw.get("type") or 0) == 0
                for line in raw.get("lines") or [] if len(line.get("bbox") or ()) == 4
            )
            page_text_x1 = (
                line_right_edges[int(len(line_right_edges) * 0.9)]
                if line_right_edges else 0.0
            )
            line_left_edges = sorted(
                float(line["bbox"][0])
                for raw in page_dict.get("blocks") or [] if int(raw.get("type") or 0) == 0
                for line in raw.get("lines") or [] if len(line.get("bbox") or ()) == 4
            )
            page_text_x0 = (
                line_left_edges[int(len(line_left_edges) * 0.1)]
                if line_left_edges else 0.0
            )
            for raw_number, raw in enumerate(page_dict.get("blocks") or []):
                block_box = _bbox(raw.get("bbox"))
                block_id = f"p{page_number + 1}-b{raw_number}"
                block_type = int(raw.get("type") or 0)
                if block_type == 1:
                    blocks.append(
                        {
                            "block_id": block_id,
                            "block_type": "image",
                            "role": "image",
                            "page_number": page_number + 1,
                            "reading_order": order,
                            "bbox": block_box,
                            "x0": block_box["x0"],
                            "y0": block_box["y0"],
                            "x1": block_box["x1"],
                            "y1": block_box["y1"],
                            "font_size": 0.0,
                            "font_flags": 0,
                            "font_style": [],
                            "relative_width": block_box["width"] / width if width else 0.0,
                            "page_width": width,
                            "page_height": height,
                            "text": "",
                            "lines": [],
                        }
                    )
                    order += 1
                    continue
                if block_type != 0:
                    continue
                line_records = []
                all_spans = []
                pending_lines = []
                superscripts: List[str] = []
                superscript_candidates: List[Dict[str, Any]] = []
                raw_block_cursor = 0
                for line_number, line in enumerate(raw.get("lines") or []):
                    spans = [
                        span
                        for span in line.get("spans") or []
                        if str(span.get("text") or "")
                    ]
                    text = "".join(str(span.get("text") or "") for span in spans)
                    if not _normalise_line(text):
                        continue
                    line_box = _bbox(line.get("bbox"))
                    line_rotated = _line_is_rotated(line)
                    size, flags, fonts = _font_metrics(spans)
                    evidence: Dict[int, Dict[str, Any]] = {}
                    raw_line_cursor = 0
                    for index, span in enumerate(spans):
                        span_text = str(span.get("text") or "")
                        found_any = _marker_evidence(
                            span, page_body_size, baselines, allow_symbols=True
                        )
                        if found_any:
                            superscripts.append(found_any["text"])
                            cand_rec = dict(found_any)
                            cand_rec["page_number"] = page_number + 1
                            cand_rec["block_id"] = block_id
                            cand_rec["line_id"] = f"{block_id}-l{line_number}"
                            cand_rec["char_start"] = raw_line_cursor
                            cand_rec["text_offset"] = raw_block_cursor + raw_line_cursor
                            superscript_candidates.append(cand_rec)
                            if MARKER_TEXT_RE.fullmatch(found_any["text"]):
                                evidence[index] = found_any
                        raw_line_cursor += len(span_text)
                    raw_block_cursor += len(text) + 1
                    clean_text, marks = _strip_markers(spans, evidence)
                    for item in marks:
                        item["page_number"] = page_number + 1
                        item["block_id"] = block_id
                        item["line_id"] = f"{block_id}-l{line_number}"
                    candidates = []
                    for item in marks:
                        candidate = dict(item)
                        candidate["doc_position"] = doc_position + item["char_start"]
                        candidates.append(candidate)
                    if candidates:
                        for candidate in candidates:
                            all_candidates.append(candidate)
                    doc_position += len(text)
                    line_records.append(
                        {
                            "line_id": f"{block_id}-l{line_number}",
                            "text": text,
                            "bbox": line_box,
                            "x0": line_box["x0"],
                            "y0": line_box["y0"],
                            "x1": line_box["x1"],
                            "y1": line_box["y1"],
                            "font_size": size,
                            "font_flags": flags,
                            "font_style": fonts,
                            "rotated_text": line_rotated,
                            "marks": [],
                            "clean_text": clean_text,
                        }
                    )
                    pending_lines.append((line_records[-1], clean_text, marks))
                    all_spans.extend(spans)
                if not line_records:
                    continue
                size, flags, fonts = _font_metrics(all_spans)
                text = _normalise_line(
                    " ".join(line["text"] for line in line_records)
                )
                total_chars = sum(len(_normalise_line(ln["text"])) for ln in line_records)
                rotated_chars = sum(
                    len(_normalise_line(ln["text"]))
                    for ln in line_records
                    if ln.get("rotated_text")
                )
                block_rotated = bool(total_chars and rotated_chars > total_chars * 0.5)
                block_pending.append((line_records, pending_lines))
                blocks.append(
                    {
                        "block_id": block_id,
                        "block_type": "text",
                        "role": "unknown",
                        "page_number": page_number + 1,
                        "reading_order": order,
                        "bbox": block_box,
                        "x0": block_box["x0"],
                        "y0": block_box["y0"],
                        "x1": block_box["x1"],
                        "y1": block_box["y1"],
                        "font_size": size,
                        "font_flags": flags,
                        "font_style": fonts,
                        # 加粗是"整块的排版"还是"个别 span 的强调"：见 _bold_share。
                        # 与 font_flags（max）并存，让 heading 判据能区分两者。
                        "bold_share": round(_bold_share(all_spans), 4),
                        "relative_width": block_box["width"] / width if width else 0.0,
                        "page_width": width,
                        "page_height": height,
                        "text": text,
                        "lines": line_records,
                        "marks": [],
                        # 与文档级准入无关的原始角标证据，供脚注判定核对编号。
                        "superscript_markers": superscripts,
                        "superscript_candidates": superscript_candidates,
                        "rule_above": _rule_above(block_box, rules, page_body_size),
                        "ocr_overlay": ocr_overlay,
                        "rotated_text": block_rotated,
                        "page_rotation": int(original_rotation or 0),
                        "page_line_height": page_line_height,
                        "page_text_x1": page_text_x1,
                        "page_text_x0": page_text_x0,
                    }
                )
                order += 1
    _apply_marker_decisions(blocks, block_pending, all_candidates)
    return blocks


def _apply_marker_decisions(blocks, block_pending, all_candidates) -> None:
    """文档级准入后落定角标：文本剥离，几何证据进 marks。"""
    accepted = _marker_population_is_footnote_like(all_candidates)
    for line_records, pending_lines in block_pending:
        for record, clean_text, marks in pending_lines:
            record.pop("clean_text", None)
            if accepted and marks:
                record["text"] = clean_text
                record["marks"] = [dict(item) for item in marks]
    for block in blocks:
        if block.get("block_type") != "text":
            continue
        lines = block.get("lines") or []
        # Record where each mark sits in the block text.  Segments are ordered
        # slices of that text, so an offset is what lets a mark be assigned to
        # exactly one segment instead of every sibling.
        parts: List[str] = []
        marks: List[Dict[str, Any]] = []
        cursor = 0
        for line in lines:
            text = line["text"]
            if parts:
                cursor += 1  # the single space the join inserts
            for item in line.get("marks") or []:
                record = dict(item)
                record["text_offset"] = cursor + int(item.get("char_start") or 0)
                marks.append(record)
            parts.append(text)
            cursor += len(text)
        block["text"] = _normalise_line(" ".join(parts))
        block["marks"] = marks


def _overlap(a0: float, a1: float, b0: float, b1: float) -> float:
    return max(0.0, min(a1, b1) - max(a0, b0))


def _near_image(
    block: Dict[str, Any], image: Dict[str, Any], body_size: float
) -> bool:
    horizontal = _overlap(
        block["x0"], block["x1"], image["x0"], image["x1"]
    )
    if horizontal <= 0:
        return False
    gap = max(image["y0"] - block["y1"], block["y0"] - image["y1"], 0.0)
    return gap <= max(12.0, body_size * 2.8)


def _is_sentence_terminal(text: str) -> bool:
    value = _normalise_line(text)
    if not value:
        return False
    value = re.sub(r"[\]\)}」』”’']+$", "", value).rstrip()
    if ABBREV_RE.search(value[-12:]):
        return False
    return value[-1] in SENTENCE_TERMINAL


#: 「句内标点」：以它们收尾的行是**在短语中间被切断**的直接证据。
#:
#: 这里刻意不必与 `source_cleanup._is_unfinished_line` 完全同口径。那个判据服务
#: 的是"模型可以改写这一行"的准入，它排除逗号是因为**改写**可能把真标点删掉；
#: 本路径只做拼接（`_join_text` 除了行末连字符不删任何字符），所以逗号可以收。
#:
#: 全角句末（。！？）仍然是段落边界。
INLINE_PUNCTUATION = set(",，、")


def _ends_open(text: str) -> bool:
    """这一行是否"明显还没写完"：不是句末，且以字母 / CJK / 句内标点收尾。

    只认最强的一类证据，比 `source_cleanup._is_unfinished_line` 多收一类句内标点
    （理由见 :data:`INLINE_PUNCTUATION`）；以 ``’`` ``—`` 收尾的行仍然不收。
    """
    value = _normalise_line(text)
    if not value or _is_sentence_terminal(value):
        return False
    last = value[-1:]
    return last.isalpha() or is_unspaced_cjk_character(last) or last in INLINE_PUNCTUATION


def _starts_continuation(left: str, right: str) -> bool:
    """右行是否"明显是左行的续行"：以小写字母开头，或两侧同为 CJK。

    CJK 分支必须同时看左边，否则「中文段落不以句号收尾」时任何两段都会被并起来。
    """
    head = _normalise_line(right)[:1]
    if not head:
        return False
    if head.islower():
        return True
    return is_unspaced_cjk_character(_normalise_line(left)[-1:]) and is_unspaced_cjk_character(head)


def _is_obvious_continuation(
    previous: Dict[str, Any], current: Dict[str, Any]
) -> bool:
    """两行是否构成「确定性断行整理」意义上的一处续行。

    这是 ``source_cleanup.obvious_line_join`` 的**提取期等价物**。放在这里的理由：
    这几条证据全部只依赖版面与首尾字符，不需要模型；而模型那一步（原始文本整理）
    是 opt-in 的，断行却是版面的确定事实 —— 不该等到模型那一步才生效。

    与合并判据里那套 role / 缩进口径**故意不同**的两点：

    * 不看 role：role 是**跨块**的标签，而"这段文字是否连续"是版面事实，两者不该
      互相牵制。曾经的具体表现是同一段引文里的行因字体回退被逐行判成 ``quote`` /
      ``heading``（本仓实测同段引文里 flag 4 与 20 交替、字号完全相同 10.746）；
      那个误判的**源头**已由 :func:`_bold_heading_evidence` 修掉，但本路径依旧不把
      role 当门槛——窄栏里 role 与"是否连续"本来就是两件事。
    * 不看 ``is_indented``：悬挂缩进的续行**本来就该**缩进；而列边界解不出来的
      窄栏（本仓实测作者单位栏 x0=63.8，落在全局左边距 54.5 右侧）整列都会被误判
      成"段首缩进"。

    取而代之的门槛是**排版一致**：真标题与它引出的正文排版不同，而同一段文字逐行
    的字号只会轻微抖动。没有这一条，一个不以标点收尾的短标题会被并进下一段。
    """
    left = _normalise_line(previous.get("text"))
    right = _normalise_line(current.get("text"))
    if not left or not right:
        return False
    if len(left) >= CONTINUATION_MAX_PREV_CHARS:
        return False
    if not _ends_open(left):
        return False
    if not _starts_continuation(left, right):
        return False
    previous_size = float(previous.get("font_size") or 0)
    current_size = float(current.get("font_size") or 0)
    if previous_size <= 0 or current_size <= 0:
        return False
    return abs(previous_size - current_size) <= (
        max(previous_size, current_size) * CONTINUATION_SIZE_TOLERANCE
    )


def _body_left_edge(text_blocks: Sequence[Dict[str, Any]]) -> float:
    counts = Counter(
        round(float(block.get("x0") or 0), 1) for block in text_blocks
    )
    if not counts:
        return 0.0
    max_count = max(counts.values())
    candidates = [
        x for x, count in counts.items() if count >= max(1, max_count * 0.45)
    ]
    return min(candidates) if candidates else counts.most_common(1)[0][0]


#: 一个左边界要算"文本列"，至少要由连续这么多个同起点的块支撑。
#
#: 「首行缩进」与「列边界」在缩进量上无法区分——本仓实测的期刊版式里，正文列
#: 左边界 49.08、列表续行缩进 66.60（1.5em），与常见的段落缩进同量级。能区分的
#: 是**持续性**：段落缩进是"缩进一行、下一行退回正文边界"，成不了连续 run；
#: 栏、窄框和悬挂缩进的续行则是连续多行同起点。所以用 run 而不是缩进量来判列，
#: 也避免了"两行短段落"把缩进值顶成列的假阳性。
COLUMN_EDGE_MIN_RUN = 2

#: 列边界的纵向作用域容差（正文行距只有几 pt，收紧会把同栏判成不相邻）。
COLUMN_EDGE_SLACK_MIN = 16.0
COLUMN_EDGE_SLACK_EM = 1.5

#: 参照换成列边界后，「起点正好落在某条列边界上」有两种含义：悬挂缩进的续行
#: （相对本段首行只横移一个缩进量）和换到另一列（横移上百 pt）。用位移量区分。
#: 位移取**绝对值**——换列可能是向右（接下一栏）也可能是向左（回到上一栏）。
COLUMN_JUMP_MIN = 36.0
COLUMN_JUMP_EM = 3.5

#: 「确定性断行整理」的规模上限，与 ``source_cleanup.obvious_line_join`` 同口径：
#: 超过这个长度的"未结句行"更可能是真的段落（或表格行），不再自动续行。
CONTINUATION_MAX_PREV_CHARS = 180

#: 续行对的字号容忍度（相对字号）。同一段引文/正文的逐行字号会因字体回退而轻微
#: 抖动（本仓实测 9.69 vs 9.23，差值 4.8%），而**真标题与它引出的正文排版不同**——
#: 这条容忍度就是"排版一致"与"标题不同"之间的分界线。取 6% 是为了覆盖前者、
#: 拦住后者（实测真标题 13pt vs 正文 9.5pt，差值 37%）。
CONTINUATION_SIZE_TOLERANCE = 0.06
#: A split caption's next line starts within this reach (in em) of the previous
#: one; table rows and separate notes sit further away.
CAPTION_LINE_REACH_EM = 3.0


def _page_left_edges(
    text_blocks: Sequence[Dict[str, Any]],
) -> Dict[int, Dict[float, List[Tuple[float, float]]]]:
    """每页的候选列左边界，附带支撑它的纵向区间。

    ``_body_left_edge`` 给的是**全文档**一个左边距；只要某段内容的列起点不等于
    它，整列都会被当成"段首缩进"，于是逐行成段（实测：双栏前置区的摘要 11 行变
    11 段、悬挂缩进列表每个续行都成一段）。这里按页给出若干列起点作为每块自己
    的参照，而不替换掉那个全局值——全局值仍是 ``_line_groups`` 与 ``quote`` 的
    口径，保持不变。

    记录纵向区间是为了让边界只在**它自己所在的那一片版面上**生效：同一个页面上
    存在互不相邻的窄栏时（本仓实测：左栏元数据 54.6 与正文列 49.1 同页），不按
    纵向剪裁就会把正文的缩进段认领到无关的栏上去。
    """
    by_page: Dict[int, List[Dict[str, Any]]] = defaultdict(list)
    for block in text_blocks:
        by_page[int(block.get("page_number") or 0)].append(block)
    edges: Dict[int, Dict[float, List[Tuple[float, float]]]] = {}
    for page, items in by_page.items():
        ordered = sorted(items, key=lambda item: item.get("reading_order", 0))
        supported: Dict[float, List[Tuple[float, float]]] = defaultdict(list)
        index = 0
        while index < len(ordered):
            x0 = round(float(ordered[index].get("x0") or 0), 1)
            stop = index + 1
            while stop < len(ordered) and round(
                float(ordered[stop].get("x0") or 0), 1
            ) == x0:
                stop += 1
            if stop - index >= COLUMN_EDGE_MIN_RUN:
                for item in ordered[index:stop]:
                    supported[x0].append(
                        (float(item.get("y0") or 0), float(item.get("y1") or 0))
                    )
            index = stop
        edges[page] = dict(supported)
    return edges


def _local_left_edge(
    block: Dict[str, Any],
    page_edges: Mapping[int, Mapping[float, Sequence[Tuple[float, float]]]],
    fallback: float,
    slack: float,
) -> float:
    """该块所属文本列的左边界：不右于该块 x0 的最大候选边界。

    ``slack`` 用于跨过相邻行之间与块之间的竖向间隙（排版行距只有几 pt），否则
    同一栏的支撑区间会因为 7pt 的行距而判成不相邻。
    """
    page = int(block.get("page_number") or 0)
    x0 = round(float(block.get("x0") or 0), 1)
    y0 = float(block.get("y0") or 0) - slack
    y1 = float(block.get("y1") or 0) + slack
    best: Optional[float] = None
    for edge, spans in (page_edges.get(page) or {}).items():
        if edge > x0:
            continue
        if not any(span_y0 <= y1 and y0 <= span_y1 for span_y0, span_y1 in spans):
            continue
        if best is None or edge > best:
            best = edge
    return best if best is not None else fallback


def _bold_heading_evidence(
    block: Dict[str, Any], font_size: float, body_size: float
) -> bool:
    """加粗能不能当作"这块是标题"的证据。

    原来的判据只有 ``font_flags & FONT_FLAG_BOLD`` 这一个条件，而 ``font_flags`` 是
    span flags 的 ``max()``——**一个**加粗 span 就足以把整块点亮。本仓实测的形状
    （期刊摘要里的引文，相邻行 flag 4 / 20 交替、字号完全相同 10.746）正是这样被
    逐行判成标题的。所以加粗要同时满足：

    * :data:`BOLD_DOMINANCE_MIN`——加粗覆盖过半**字符**，即它是整块的排版而不是
      个别 span 的强调；
    * :data:`HEADING_BOLD_MIN_SIZE_RATIO`——不比正文小；加粗且更小的文本是强调、
      引文或注释，不是标题。

    没有 ``bold_share`` 的块（测试里手工构造的块、以及更早版本写下的状态块）保持
    旧行为：只看 flags 位。
    """
    if not int(block.get("font_flags") or 0) & FONT_FLAG_BOLD:
        return False
    share = block.get("bold_share")
    if share is not None and float(share) < BOLD_DOMINANCE_MIN:
        return False
    return (
        float(font_size or 0)
        >= float(body_size or 0) * HEADING_BOLD_MIN_SIZE_RATIO
    )


def _page_rules(page: Any, width: float) -> List[Tuple[float, float, float]]:
    """本页的短水平线 ``(x0, x1, y)``；脚注分隔线的几何证据。"""
    rules: List[Tuple[float, float, float]] = []
    try:
        drawings = page.get_drawings()
    except Exception:  # noqa: BLE001 - 线条只是附加证据
        return rules
    for item in drawings:
        rect = item.get("rect")
        if rect is None:
            continue
        w, h = float(rect.width), float(rect.height)
        if h <= FOOTNOTE_RULE_MAX_HEIGHT and 10.0 <= w <= width * FOOTNOTE_RULE_MAX_WIDTH:
            rules.append((float(rect.x0), float(rect.x1), float(rect.y0 + rect.y1) / 2))
    return rules


def _rule_above(box: Dict[str, float], rules: Sequence[Tuple[float, float, float]],
                body_size: float) -> bool:
    reach = body_size * FOOTNOTE_RULE_REACH_EM
    return any(
        box["y0"] - reach <= y <= box["y0"] + 1.0
        and x0 - body_size <= box["x0"] <= x1 + body_size
        for x0, x1, y in rules
    )


def _footnote_evidence(block: Dict[str, Any], body_size: float,
                       markers: Dict[int, set], previous_y1: Optional[float]) -> bool:
    """页底候选块是否为脚注：字号 + 任一证据，或 标记 + 分隔线。"""
    font_size = float(block.get("font_size") or body_size)
    page = int(block.get("page_number") or 0)
    lead = FOOTNOTE_LEAD_RE.match(block.get("text") or "")
    known = (markers.get(page, set()) | markers.get(page - 1, set()))
    marker = bool(lead and lead.group(1) in known)
    rule = bool(block.get("rule_above"))
    gap = (previous_y1 is not None
           and float(block["y0"]) - previous_y1 > body_size * FOOTNOTE_GAP_EM)
    small = font_size <= body_size * FOOTNOTE_SIZE_RATIO
    return (small and (marker or rule or gap)) or (marker and rule)


def _bibliography_series_blocks(
    by_page: Mapping[int, Sequence[Dict[str, Any]]],
) -> set[int]:
    """Ids of numbered entries that belong to a list rather than to footnotes.

    A run of numbered blocks in one type size that starts above the bottom
    footnote region is a list, and so is every numbered run on a page with a
    bibliography heading.  Its later entries stay list entries inside the
    footnote region, even when their numbers match superscript citations.
    Unnumbered blocks do not end a run, because long entries are often split;
    a different type size does, so a body list never claims a footnote.
    """
    marked: set[int] = set()
    for page_blocks in by_page.values():
        blocks = sorted(
            page_blocks,
            key=lambda item: (item.get("reading_order", 0), item.get("y0", 0)),
        )
        heading = False
        # Each run: [last number, type size, starts above the region, block ids]
        runs: List[List[Any]] = []
        for block in blocks:
            text = _normalise_line(block.get("text")) or ""
            if BIBLIOGRAPHY_HEADING_RE.match(text):
                heading = True
                continue
            match = BIBLIOGRAPHY_NUMBER_RE.match(text)
            if not match:
                continue
            number = int(match.group(1) or match.group(2))
            size = float(block.get("font_size") or 0)
            for run in reversed(runs):
                if 0 < number - run[0] <= SERIES_MAX_STEP and _same_size(run[1], size):
                    run[0] = number
                    run[3].append(id(block))
                    break
            else:
                height = float(block.get("page_height") or 0)
                above = not height or float(
                    block.get("y0") or 0) <= height * FOOTNOTE_REGION_MIN
                runs.append([number, size, above, [id(block)]])
        for _number, _size, above, ids in runs:
            if heading or above:
                marked.update(ids)
    return marked


def _is_bottom_footnote(block, by_page, body_size, markers, page_height) -> bool:
    """页底区域内、本页最后一个正文主体块之后的块，按多证据判脚注。"""
    if not page_height or block["y0"] <= page_height * FOOTNOTE_REGION_MIN:
        return False
    page = int(block.get("page_number") or 0)
    peers = by_page.get(page, [])
    previous_y1: Optional[float] = None
    for other in peers:
        if other is block:
            continue
        if other["y0"] > block["y0"]:
            if (float(other.get("font_size") or 0) > body_size * FOOTNOTE_SIZE_RATIO
                    and len(other.get("text") or "") > 40):
                return False
        elif previous_y1 is None or other["y1"] > previous_y1:
            previous_y1 = other["y1"]
    if not _footnote_evidence(block, body_size, markers, previous_y1):
        return False
    if BIBLIOGRAPHY_CUE_RE.match(block.get("text") or ""):
        if any(
            other is not block
            and BIBLIOGRAPHY_HEADING_RE.match(
                _normalise_line(other.get("text")) or "")
            for other in peers
        ):
            return False
        lead = FOOTNOTE_LEAD_RE.match(block.get("text") or "")
        cited_here = bool(lead and lead.group(1) in markers.get(page, set()))
        if not (block.get("rule_above") or cited_here):
            # A number cited only on the previous page is ambiguous with a
            # bibliography entry; keep the readable bibliography role.
            return False
    return True


def _percentile(values: Sequence[float], fraction: float) -> float:
    ordered = sorted(values)
    position = int(round(fraction * (len(ordered) - 1)))
    return ordered[max(0, min(position, len(ordered) - 1))]


def _page_body_profiles(
    text_blocks: Sequence[Dict[str, Any]], body_size: float
) -> Tuple[Dict[int, float], Dict[int, Tuple[float, float]], Optional[float], Optional[float]]:
    """Estimate per-page dominant font size and body content vertical extents.

    Used to distinguish true outer-margin running furniture from smaller-font
    body sections such as indexes, endnotes, and bibliographies.
    """
    by_page: Dict[int, List[Dict[str, Any]]] = defaultdict(list)
    for block in text_blocks:
        if block.get("rotated_text"):
            continue
        by_page[int(block.get("page_number") or 0)].append(block)

    page_body_size: Dict[int, float] = {}
    page_content_span: Dict[int, Tuple[float, float]] = {}
    content_ry0s: List[float] = []
    content_ry1s: List[float] = []

    for page, items in by_page.items():
        if not items:
            continue
        line_weights: Counter = Counter()
        total_rows = 0
        for block in items:
            size = float(block.get("font_size") or body_size)
            if size <= 0:
                continue
            rows = _visual_line_rows(block.get("lines") or [])
            weight = max(1, len(rows))
            total_rows += weight
            line_weights[round(size, 1)] += weight
        if line_weights and (len(items) >= 3 or total_rows >= 6):
            max_w = max(line_weights.values())
            page_body_size[page] = max(
                size for size, w in line_weights.items() if w == max_w
            )
        p_size = page_body_size.get(page, body_size)
        ph = float(items[0].get("page_height") or 0)
        anchors = [
            block for block in items
            if (
                len(_visual_line_rows(block.get("lines") or [])) >= 2
                or (
                    len(_normalise_line(block.get("text"))) >= 40
                    and float(block.get("font_size") or p_size) >= p_size * 0.95
                )
            )
        ]
        if anchors:
            cy0 = min(float(block.get("y0") or 0) for block in anchors)
            cy1 = max(float(block.get("y1") or 0) for block in anchors)
            page_content_span[page] = (cy0, cy1)
            if ph > 0:
                content_ry0s.append(cy0 / ph)
                content_ry1s.append(cy1 / ph)

    doc_body_y0 = _percentile(content_ry0s, 0.10) if len(content_ry0s) >= 3 else None
    doc_body_y1 = _percentile(content_ry1s, 0.90) if len(content_ry1s) >= 3 else None
    return page_body_size, page_content_span, doc_body_y0, doc_body_y1


def _outside_content_band(
    block: Dict[str, Any],
    side: str,
    page_content_span: Mapping[int, Tuple[float, float]],
    doc_body_y0: Optional[float],
    doc_body_y1: Optional[float],
) -> bool:
    """Whether a single-row margin block sits clearly outside the body text band."""
    ph = float(block.get("page_height") or 0)
    if ph <= 0:
        return False
    font_size = float(block.get("font_size") or 10.0)
    gap = max(4.0, font_size * 0.4)
    page = int(block.get("page_number") or 0)
    span = page_content_span.get(page)
    if side == "header":
        if doc_body_y0 is not None:
            return float(block["y1"]) / ph < doc_body_y0 - 0.008
        return span is not None and float(block["y1"]) + gap <= span[0]
    if doc_body_y1 is not None:
        return float(block["y0"]) / ph > doc_body_y1 + 0.008
    return span is not None and float(block["y0"]) - gap >= span[1]


def _is_protected_page_body_margin(
    block: Dict[str, Any],
    side: str,
    page_body_size: Mapping[int, float],
    page_content_span: Mapping[int, Tuple[float, float]],
    doc_body_y0: Optional[float],
    doc_body_y1: Optional[float],
) -> bool:
    """Protect small-font section body text (indexes, bibliographies, notes)."""
    ph = float(block.get("page_height") or 0)
    if ph <= 0 or block.get("rotated_text"):
        return False
    page = int(block.get("page_number") or 0)
    p_size = page_body_size.get(page)
    if p_size is None:
        return False
    font_size = float(block.get("font_size") or 0)
    if font_size < p_size * 0.95:
        return False
    span = page_content_span.get(page)
    # A multi-row block at this page's own dominant body font size (e.g., a
    # two-column index block reaching the bottom margin on a book whose body
    # pages are shorter) is body content, not margin furniture.
    if not _is_single_visual_row(block):
        return True
    # Check this page's own content span first so shorter pages elsewhere in
    # the document cannot expose the first/last line of a full index page.
    if span is not None:
        if side == "header" and float(block["y0"]) >= span[0] - 1.0:
            return True
        if side == "footer" and float(block["y1"]) <= span[1] + 1.0:
            return True
    if _outside_content_band(block, side, page_content_span, doc_body_y0, doc_body_y1):
        return False
    if side == "header" and doc_body_y0 is not None and float(block["y0"]) / ph >= doc_body_y0 - 0.008:
        return True
    if side == "footer" and doc_body_y1 is not None and float(block["y1"]) / ph <= doc_body_y1 + 0.008:
        return True
    return False


def _is_consistent_edge_number(
    candidate_page: int,
    candidate_edge: Tuple[str, int, str],
    anchors: Sequence[Tuple[int, Tuple[str, int, str]]],
) -> bool:
    """Check whether a singleton header/footer edge number fits surrounding pages."""
    _cside, cval, ckind = candidate_edge
    same_kind = [(p, val) for p, (_s, val, k) in anchors if k == ckind and p != candidate_page]
    if not same_kind:
        return False
    before = [item for item in same_kind if item[0] < candidate_page]
    after = [item for item in same_kind if item[0] > candidate_page]
    prev_item = max(before, key=lambda item: item[0]) if before else None
    next_item = min(after, key=lambda item: item[0]) if after else None
    if prev_item is not None and cval <= prev_item[1]:
        return False
    if next_item is not None and cval >= next_item[1]:
        return False
    # Nearest confirmed header/footer must stay within a small offset drift
    # (books occasionally skip blank/unnumbered pages between chapters).
    nearest = sorted(same_kind, key=lambda item: abs(item[0] - candidate_page))[:2]
    cand_offset = cval - candidate_page
    return any(abs(cand_offset - (val - p)) <= 3 for p, val in nearest)


def _detect_running_furniture(
    text_blocks: Sequence[Dict[str, Any]],
    body_size: float,
    total_pages: int,
    repeat_threshold: int,
    page_body_size: Mapping[int, float],
    page_content_span: Mapping[int, Tuple[float, float]],
    doc_body_y0: Optional[float],
    doc_body_y1: Optional[float],
) -> Dict[int, Tuple[str, str]]:
    """Detect running headers/footers via position, repetition, parity and pagination.

    Returns ``{id(block): (role, reason)}``.  Never modifies the global 0.9
    font-size rule and never flags rotated cover blocks or multi-row body
    columns (e.g., two-column indexes) sitting inside the content band.
    """
    decisions: Dict[int, Tuple[str, str]] = {}
    candidates_by_side: Dict[str, List[Dict[str, Any]]] = {"header": [], "footer": []}

    for block in text_blocks:
        if block.get("rotated_text"):
            continue
        text = _normalise_line(block.get("text"))
        ph = float(block.get("page_height") or 0)
        if not text or ph <= 0 or len(text) >= 120:
            continue
        if (
            ORNAMENT_RE.fullmatch(text)
            or PAGE_NUMBER_RE.fullmatch(text)
            or CAPTION_CUE_RE.match(text)
            or BIBLIOGRAPHY_CUE_RE.match(text)
            or text.endswith(",")
        ):
            continue
        if not _is_single_visual_row(block):
            continue
        ry0 = float(block["y0"]) / ph
        ry1 = float(block["y1"]) / ph
        if ry0 < 0.12 and ry1 <= 0.14:
            candidates_by_side["header"].append(block)
        elif ry1 > 0.88 and ry0 >= 0.86:
            candidates_by_side["footer"].append(block)

    for side, candidates in candidates_by_side.items():
        if not candidates:
            continue
        grouped: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        for block in candidates:
            grouped[_normalise_header_key(block.get("text"))].append(block)

        # Pass 1: document-wide repetition in this margin (Arabic or Roman page numbers).
        for key, items in grouped.items():
            pages = {int(item.get("page_number") or 0) for item in items}
            if len(pages) >= repeat_threshold:
                exact_texts = {_normalise_line(item.get("text")).casefold() for item in items}
                for item in items:
                    outside = _outside_content_band(
                        item, side, page_content_span, doc_body_y0, doc_body_y1
                    )
                    # Different numbered labels (e.g. "Section 1" / "Section 2")
                    # sitting inside the body top/bottom edge are headings, not
                    # running headers.
                    if (
                        len(exact_texts) > 1
                        and total_pages >= 3
                        and not outside
                    ):
                        continue
                    if len(_normalise_line(item.get("text"))) < 100 or outside:
                        decisions[id(item)] = (side, "running_repeat_global")

        # Establish vertical/font bands from Pass 1 hits (for chapter-level checks).
        def _band_profiles(items: Sequence[Dict[str, Any]]) -> List[Dict[str, float]]:
            profiles: List[Dict[str, float]] = []
            clusters: List[List[Dict[str, Any]]] = []
            for item in items:
                ph = float(item.get("page_height") or 1.0)
                ry0, ry1 = float(item["y0"]) / ph, float(item["y1"]) / ph
                sz = float(item.get("font_size") or body_size)
                matched = False
                for cluster in clusters:
                    c_ry0 = statistics.median(float(x["y0"]) / float(x.get("page_height") or 1.0) for x in cluster)
                    c_ry1 = statistics.median(float(x["y1"]) / float(x.get("page_height") or 1.0) for x in cluster)
                    c_sz = statistics.median(float(x.get("font_size") or body_size) for x in cluster)
                    if (abs(ry0 - c_ry0) <= 0.015 and abs(ry1 - c_ry1) <= 0.015
                            and c_sz > 0 and abs(sz - c_sz) <= c_sz * 0.08):
                        cluster.append(item)
                        matched = True
                        break
                if not matched:
                    clusters.append([item])
            for cluster in clusters:
                if len(cluster) < 2:
                    continue
                profiles.append({
                    "count": float(len(cluster)),
                    "ry0": statistics.median(float(x["y0"]) / float(x.get("page_height") or 1.0) for x in cluster),
                    "ry1": statistics.median(float(x["y1"]) / float(x.get("page_height") or 1.0) for x in cluster),
                    "size": statistics.median(float(x.get("font_size") or body_size) for x in cluster),
                    "rx0": _percentile([float(x["x0"]) / float(x.get("page_width") or 1.0) for x in cluster], 0.1),
                    "rx1": _percentile([float(x["x1"]) / float(x.get("page_width") or 1.0) for x in cluster], 0.9),
                })
            return profiles

        def _matches_band(block: Dict[str, Any], bands: Sequence[Dict[str, float]],
                          *, check_x: bool = False) -> bool:
            ph = float(block.get("page_height") or 1.0)
            pw = float(block.get("page_width") or 1.0)
            ry0, ry1 = float(block["y0"]) / ph, float(block["y1"]) / ph
            rx0, rx1 = float(block["x0"]) / pw, float(block["x1"]) / pw
            sz = float(block.get("font_size") or body_size)
            for band in bands:
                if (abs(ry0 - band["ry0"]) <= 0.015
                        and abs(ry1 - band["ry1"]) <= 0.015
                        and band["size"] > 0 and abs(sz - band["size"]) <= band["size"] * 0.08):
                    if not check_x:
                        return True
                    # Opposite-parity running headers often mirror left/right alignment
                    # or shift with the gutter, so allow either edge or mirror position.
                    if (abs(rx0 - band["rx0"]) <= 0.05
                            or abs(rx1 - band["rx1"]) <= 0.05
                            or abs(rx1 - (1.0 - band["rx0"])) <= 0.08):
                        return True
            return False

        # Pass 2: chapter/section-scoped repetition (2 <= pages < repeat_threshold).
        if total_pages >= 4:
            bands = _band_profiles([b for b in candidates if id(b) in decisions])
            for key, items in grouped.items():
                if all(id(item) in decisions for item in items):
                    continue
                pages = sorted({int(item.get("page_number") or 0) for item in items})
                if len(pages) < 2:
                    continue
                ry0s = [float(item["y0"]) / float(item.get("page_height") or 1.0) for item in items]
                if max(ry0s) - min(ry0s) > 0.02:
                    continue
                if any(float(item.get("font_size") or body_size) > body_size * 1.02 for item in items):
                    continue
                if not all(
                    _outside_content_band(item, side, page_content_span, doc_body_y0, doc_body_y1)
                    for item in items
                ):
                    continue
                numbered = []
                for item in items:
                    edge = _extract_edge_page_number(
                        item.get("text") or "", max_number=total_pages + 100
                    )
                    if edge is not None:
                        numbered.append((int(item.get("page_number") or 0), edge))
                numbered.sort(key=lambda pair: pair[0])
                has_sequential_num = (
                    len(numbered) >= 2
                    and len({edge[2] for _, edge in numbered}) == 1
                    and all(b[1][1] > a[1][1] for a, b in zip(numbered, numbered[1:]))
                    and len({edge[1] - p for p, edge in numbered}) <= 2
                )
                same_parity_run = (
                    len({p % 2 for p in pages}) == 1
                    and all((b - a) <= 4 for a, b in zip(pages, pages[1:]))
                )
                band_match = bool(bands) and all(_matches_band(item, bands) for item in items)
                if has_sequential_num or same_parity_run or band_match:
                    for item in items:
                        if id(item) not in decisions:
                            decisions[id(item)] = (side, "running_repeat_section")

        # Pass 3: single-occurrence headers/footers (e.g., foreword or index page)
        # sitting in an established running band with a consistent edge page number.
        confirmed = [b for b in candidates if id(b) in decisions]
        strong_bands = [b for b in _band_profiles(confirmed) if b["count"] >= 3]
        if strong_bands:
            anchors: List[Tuple[int, Tuple[str, int, str]]] = []
            for item in confirmed:
                edge = _extract_edge_page_number(
                    item.get("text") or "", max_number=total_pages + 100
                )
                if edge is not None:
                    anchors.append((int(item.get("page_number") or 0), edge))
            for item in candidates:
                if id(item) in decisions:
                    continue
                if not _outside_content_band(item, side, page_content_span, doc_body_y0, doc_body_y1):
                    continue
                if not _matches_band(item, strong_bands, check_x=True):
                    continue
                edge = _extract_edge_page_number(
                    item.get("text") or "", max_number=total_pages + 100
                )
                if edge is None:
                    continue
                if _is_consistent_edge_number(int(item.get("page_number") or 0), edge, anchors):
                    decisions[id(item)] = (side, "running_band_singleton")

    return decisions


def classify_blocks(blocks: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Assign deterministic roles using typography, position and image relation."""
    out = [dict(block) for block in blocks or []]
    text_blocks = [block for block in out if block.get("block_type") == "text"]
    if not text_blocks:
        return out
    page_counts = {
        int(block.get("page_number") or 0)
        for block in out
        if block.get("page_number")
    }
    body_x0 = _body_left_edge(text_blocks)
    page_edges = _page_left_edges(text_blocks)
    sizes = [
        float(block.get("font_size") or 0)
        for block in text_blocks
        if float(block.get("font_size") or 0) > 0
    ]
    size_counts = Counter(round(size, 1) for size in sizes)
    max_size_count = max(size_counts.values()) if size_counts else 0
    body_candidates = [
        size for size, count in size_counts.items() if count == max_size_count
    ]
    body_size = max(body_candidates) if body_candidates else 10.0
    image_by_page = defaultdict(list)
    for block in out:
        if block.get("block_type") == "image" and not _is_full_page_image(block):
            image_by_page[int(block.get("page_number") or 0)].append(block)
    markers: Dict[int, set] = defaultdict(set)
    for block in text_blocks:
        markers[int(block.get("page_number") or 0)].update(
            block.get("superscript_markers") or [])
    by_page: Dict[int, List[Dict[str, Any]]] = defaultdict(list)
    for block in text_blocks:
        by_page[int(block.get("page_number") or 0)].append(block)
    bibliography_series = _bibliography_series_blocks(by_page)
    page_number = len(page_counts)
    repeat_threshold = max(2, math.ceil(page_number * 0.2)) if page_number > 1 else 99
    page_body_size, page_content_span, doc_body_y0, doc_body_y1 = _page_body_profiles(
        text_blocks, body_size
    )
    running_decisions = _detect_running_furniture(
        text_blocks,
        body_size,
        page_number,
        repeat_threshold,
        page_body_size,
        page_content_span,
        doc_body_y0,
        doc_body_y1,
    )
    for block in out:
        if block.get("block_type") != "text":
            continue
        text = _normalise_line(block.get("text"))
        page_height = float(block.get("page_height") or 0)
        font_size = float(block.get("font_size") or body_size)
        rotated = bool(block.get("rotated_text"))
        near_image = False if rotated else any(
            _near_image(block, image, body_size)
            for image in image_by_page.get(block.get("page_number"), [])
        )
        in_top_margin = (not rotated and page_height > 0 and block["y0"] < page_height * 0.12)
        in_bottom_margin = (not rotated and page_height > 0 and block["y1"] > page_height * 0.88)
        margin_side = "header" if in_top_margin else ("footer" if in_bottom_margin else "")
        protected_body_margin = bool(
            margin_side
            and _is_protected_page_body_margin(
                block, margin_side, page_body_size, page_content_span, doc_body_y0, doc_body_y1
            )
        )
        running_hit = running_decisions.get(id(block))
        role = "body"
        role_reason = "rotated_non_margin" if rotated else "body"
        if ORNAMENT_RE.fullmatch(text):
            role, role_reason = "ornament", "ornament"
        elif (not rotated and PAGE_NUMBER_RE.fullmatch(text)
              and (in_top_margin or in_bottom_margin)):
            role, role_reason = "page_number", "page_number_margin"
        elif bool(CAPTION_CUE_RE.match(text)) and (
            font_size <= body_size * 1.05 and len(text) <= 420
        ):
            role, role_reason = "caption", "caption_cue"
        elif near_image and (
            bool(CAPTION_CUE_RE.match(text))
            or (
                font_size <= body_size * 0.96
                and len(text) <= 420
                and len(block.get("lines") or []) <= 6
            )
        ):
            role, role_reason = "caption", "caption_near_image"
        elif id(block) in bibliography_series:
            role, role_reason = "bibliography", "bibliography_series"
        elif (not rotated and font_size <= body_size * FOOTNOTE_FAST_SIZE_RATIO
              and block["y0"] > page_height * 0.68):
            role, role_reason = "footnote", "footnote_small_bottom"
        elif running_hit is not None:
            role, role_reason = running_hit
        elif (
            not rotated
            and not protected_body_margin
            and not (BIBLIOGRAPHY_CUE_RE.match(text) and len(text) <= 700)
            and len(text) < 100
            # OCR 层的字号是估出来的、逐行抖动，不能当页眉页脚的证据。
            and font_size <= body_size * 0.9
            and not block.get("ocr_overlay")
            and (in_top_margin or in_bottom_margin)
        ):
            role = "header" if block["y0"] < page_height * 0.2 else "footer"
            role_reason = "small_margin_furniture"
        elif BIBLIOGRAPHY_HEADING_RE.match(text):
            role, role_reason = "heading", "bibliography_heading"
        elif (not rotated and _is_bottom_footnote(block, by_page, body_size, markers, page_height)):
            role, role_reason = "footnote", "footnote_evidence"
        elif BIBLIOGRAPHY_CUE_RE.match(text) and len(text) <= 700:
            role, role_reason = "bibliography", "bibliography_cue"
        elif (
            (
                font_size >= body_size * 1.18
                # 加粗只有在"整块加粗且不小于正文"时才算标题的证据：见
                # _bold_heading_evidence。单看 font_flags 的 bold 位会让一个加粗
                # span 把整行判成标题（实测：期刊摘要引文的相邻行 flag 4/20 交替、
                # 字号完全相同，整段被逐行判成 heading）。
                or _bold_heading_evidence(block, font_size, body_size)
            )
            and len(text) <= 220
            and len(block.get("lines") or []) <= 4
            and not _is_sentence_terminal(text)
            and (not block.get("ocr_overlay") or _looks_like_title(text))
        ):
            role = "heading"
            role_reason = "heading_size" if font_size >= body_size * 1.18 else "heading_bold"
        elif block["x0"] > body_x0 + body_size * 2.2 and len(text) <= 700:
            role = "quote"
            role_reason = "page_body_protected" if protected_body_margin else "quote_indent"
        elif protected_body_margin:
            role_reason = "page_body_protected"
        block["role"] = role
        block["role_reason"] = role_reason
        block["body_x0"] = body_x0
        # 该块自己所属列的左边界。合并判据用它当参照，缩进才有意义——用全文档
        # 左边距会让任何列起点不等于它的内容整列被当成段首缩进。
        block["local_body_x0"] = _local_left_edge(
            block, page_edges, body_x0,
            max(COLUMN_EDGE_SLACK_MIN, body_size * COLUMN_EDGE_SLACK_EM),
        )
        block["body_font_size"] = body_size
        block["near_image"] = near_image
        for line in block.get("lines") or []:
            line["role"] = role
    return out


def _join_text(left: str, right: str) -> str:
    left, right = _normalise_line(left), _normalise_line(right)
    if left.endswith("-") and right[:1].islower():
        return left[:-1] + right
    if (is_unspaced_cjk_character(left[-1:])
            and (is_unspaced_cjk_character(right[:1]) or right.startswith(tuple("、。，！？")))):
        return left + right
    return f"{left} {right}".strip()


def _merge_same_baseline_lines(
    lines: Sequence[Dict[str, Any]], body_size: float
) -> List[Dict[str, Any]]:
    """Rejoin word fragments split across the same visual baseline by PyMuPDF.

    Justified inter-word gaps (often ~0.5–1.5em) can split one line into many
    ``line`` dicts; similarly, a TOC/entry row places a bare right-aligned page
    number on the same baseline as its label.  Wide column gaps between prose
    or numeric table cells stay separate.
    """
    merged: List[Dict[str, Any]] = []
    for raw_line in lines:
        line = dict(raw_line)
        line["marks"] = [dict(item) for item in (raw_line.get("marks") or [])]
        if merged:
            prev = merged[-1]
            py0, py1 = float(prev.get("y0") or 0), float(prev.get("y1") or 0)
            y0, y1 = float(line.get("y0") or 0), float(line.get("y1") or 0)
            min_h = min(max(0.0, py1 - py0), max(0.0, y1 - y0))
            same_row = min_h > 0 and _overlap(py0, py1, y0, y1) >= 0.5 * min_h
            dx = float(line.get("x0") or 0) - float(prev.get("x1") or 0)
            line_size = max(float(prev.get("font_size") or 0),
                            float(line.get("font_size") or 0), body_size)
            normal_word_gap = 0.0 <= dx <= max(16.0, line_size * 2.0)
            prev_text = _normalise_line(prev.get("text"))
            cur_text = _normalise_line(line.get("text"))
            toc_page_num = (
                dx > 0
                and any(ch.isalpha() for ch in prev_text)
                and (
                    bool(PAGE_NUMBER_RE.fullmatch(cur_text))
                    or _roman_to_int(cur_text) is not None
                )
            )
            if same_row and (normal_word_gap or toc_page_num):
                prev["text"] = _join_text(prev_text, cur_text)
                prev["x1"] = max(float(prev.get("x1") or 0), float(line.get("x1") or 0))
                prev["y0"] = min(py0, y0)
                prev["y1"] = max(py1, y1)
                prev["marks"].extend(line["marks"])
                continue
        merged.append(line)
    return merged


def _hanging_indent_threshold(
    lines: Sequence[Dict[str, Any]], min_x0: float, indent_unit: float, body_size: float
) -> Optional[float]:
    """Return the outdent threshold for a hanging-indent block, or ``None``.

    Notes/bibliography blocks often right-align 1-digit and 2-digit numbers
    (e.g. ``1`` at x0=54.1, ``10`` at x0=49.2) while wrapping every continuation
    at a single right-shifted edge (e.g. x0=64.0).  Measuring outdent against the
    continuation edge rather than ``min_x0`` keeps both 1- and 2-digit entries
    intact instead of shattering every line.
    """
    if len(lines) < 2:
        return None
    step_min = max(6.0, body_size * 0.5)
    step_max = max(48.0, body_size * 4.5)
    x0s = [float(ln.get("x0") or 0) for ln in lines]
    # Group nearby continuation edges (rounded to 1pt) and test candidates
    # strictly right of min_x0.
    counts = Counter(round(x, 0) for x in x0s if min_x0 + step_min <= x <= min_x0 + step_max)
    if not counts:
        return None
    cont_x0 = counts.most_common(1)[0][0]
    outdent_max = cont_x0 - step_min
    cont_min = cont_x0 - indent_unit
    for idx in range(len(lines) - 1):
        if x0s[idx] <= outdent_max and x0s[idx + 1] >= cont_min:
            if not _is_sentence_terminal(lines[idx].get("text") or ""):
                return outdent_max
    return None


def _line_groups(block: Dict[str, Any]) -> List[Dict[str, Any]]:
    # Stripping a marker can empty a whole line (a PDF often emits the marker as
    # its own line object).  Those lines must not take their marks with them.
    lines: List[Dict[str, Any]] = []
    carry: List[Dict[str, Any]] = []
    for line in block.get("lines") or []:
        if _normalise_line(line.get("text")):
            if carry:
                line = dict(line)
                line["marks"] = list(carry) + list(line.get("marks") or [])
                carry = []
            lines.append(line)
        else:
            carry.extend(line.get("marks") or [])
    if carry and lines:
        last = dict(lines[-1])
        last["marks"] = list(last.get("marks") or []) + carry
        lines[-1] = last
    if not lines:
        return []
    if block.get("ocr_overlay"):
        return _overlay_rows(block, lines)
    body_size = float(
        block.get("body_font_size") or block.get("font_size") or 10
    )
    rotated = bool(block.get("rotated_text"))
    visual_lines = lines if rotated else _merge_same_baseline_lines(lines, body_size)
    indent_unit = max(2.0, body_size * 0.14)
    # Use the block's own left edge rather than the global body_x0 so verso
    # gutter offsets, blockquotes, notes and right-hand columns do not shatter
    # every single line into its own paragraph group.
    block_base_x0 = (
        float(block.get("body_x0") or block.get("x0") or 0)
        if rotated
        else min(float(ln.get("x0") or 0) for ln in visual_lines)
    )
    hanging_outdent_max = (
        None
        if rotated
        else _hanging_indent_threshold(visual_lines, block_base_x0, indent_unit, body_size)
    )
    groups: List[List[Dict[str, Any]]] = [[]]
    for line in visual_lines:
        lx0 = float(line.get("x0") or 0)
        if groups[-1]:
            if hanging_outdent_max is not None:
                if lx0 <= hanging_outdent_max:
                    groups.append([])
            elif lx0 >= block_base_x0 + indent_unit:
                groups.append([])
        groups[-1].append(line)
    result = []
    for group in groups:
        text = _normalise_line(group[0]["text"])
        marks = [dict(item) for item in (group[0].get("marks") or [])]
        for line in group[1:]:
            text = _join_text(text, line["text"])
            marks.extend(dict(item) for item in (line.get("marks") or []))
        result.append(
            {
                "text": text,
                "role": block.get("role") or "body",
                "page_number": block.get("page_number"),
                "block_id": block.get("block_id"),
                "first_line_x0": group[0].get("x0", block.get("x0", 0)),
                "x1": max(float(item.get("x1") or 0) for item in group),
                "y0": group[0].get("y0", block.get("y0", 0)),
                "last_y1": group[-1].get("y1", block.get("y1", 0)),
                "page_height": block.get("page_height", 0),
                "rotated_text": rotated,
                "marks": marks,
            }
        )
    return result


def _overlay_rows(
    block: Dict[str, Any], lines: Sequence[Dict[str, Any]]
) -> List[Dict[str, Any]]:
    """OCR 层的块：每个视觉行一组，跨行合并交给 :func:`_overlay_continues`。

    OCR 层常把同一视觉行拆成几个"行"对象（逐词定位）；纵向重叠的相邻行先并回
    一行。没有任何字母或数字的行（``©`` ``.`` ``— ]``）是图里纹理的误识别，直接
    丢掉——留着它会把前后本该相连的两行隔开。
    """
    rows: List[Dict[str, Any]] = []
    for line in lines:
        text = _normalise_line(
            _OVERLAY_NOISE_TOKEN_RE.sub(" ", str(line.get("text") or "")))
        if not _ALNUM_RE.search(text):
            continue
        y0, y1 = float(line.get("y0") or 0), float(line.get("y1") or 0)
        if rows:
            last = rows[-1]
            overlap = _overlap(last["y0"], last["y1"], y0, y1)
            if overlap >= 0.5 * min(last["y1"] - last["y0"], y1 - y0) and (
                float(line.get("x0") or 0) >= last["last_x1"] - 1.0
            ):
                last["text"] = _join_text(last["text"], text)
                last["last_x1"] = float(line.get("x1") or 0)
                last["marks"].extend(dict(item) for item in (line.get("marks") or []))
                continue
        rows.append({
            "text": text,
            "role": block.get("role") or "body",
            "page_number": block.get("page_number"),
            "block_id": block.get("block_id"),
            "first_line_x0": float(line.get("x0") or 0),
            "last_x0": float(line.get("x0") or 0),
            "last_x1": float(line.get("x1") or 0),
            "y0": y0,
            "y1": y1,
            "last_y1": y1,
            "page_height": block.get("page_height", 0),
            "marks": [dict(item) for item in (line.get("marks") or [])],
            "ocr_overlay": True,
        })
    return rows


def _overlay_continues(previous: Dict[str, Any], current: Dict[str, Any]) -> bool:
    """OCR 层上，``current`` 这一行是否接着 ``previous`` 那一段。

    只用行距、对齐和句末这几样 OCR 估得准的东西：

    * 段间有空行（行距超过 :data:`OVERLAY_PARAGRAPH_GAP` 个行高）→ 新段；
    * 上一行没结句 → 续行（不看下一行首字母大小写：OCR 常在行首带进噪声字符）；
    * 上一行结句时，居中排版看行距（上面已判）；左对齐看首行缩进和段末短行。
    """
    line_height = float(current.get("line_height") or 0) or 12.0
    if current["page_numbers"][0] != previous["page_numbers"][-1]:
        if current["page_numbers"][0] != previous["page_numbers"][-1] + 1:
            return False
        return not _is_sentence_terminal(previous["text"])
    gap = float(current.get("y0") or 0) - float(previous.get("last_y1") or 0)
    if gap < -line_height:
        return False
    if not _is_sentence_terminal(previous["text"]):
        # 没结句的行后面可以多容一行空白：被丢掉的噪声行（``©`` ``.``）常常
        # 占着一个行位。
        return gap <= line_height * OVERLAY_OPEN_GAP
    if gap > line_height * OVERLAY_PARAGRAPH_GAP:
        return False
    prev_x0, prev_x1 = float(previous["last_x0"]), float(previous["last_x1"])
    cur_x0, cur_x1 = float(current["first_line_x0"]), float(current["last_x1"])
    tolerance = line_height * OVERLAY_CENTRE_TOLERANCE
    # 居中：中点对齐、起点不对齐（起点也对齐的两行只是等宽，按左对齐判即可）。
    centred = (
        abs((prev_x0 + prev_x1) / 2 - (cur_x0 + cur_x1) / 2) <= tolerance
        and abs(prev_x0 - cur_x0) > tolerance
    )
    if centred:
        return True
    if cur_x0 > prev_x0 + line_height * OVERLAY_INDENT:
        return False
    right = float(current.get("page_text_x1") or 0)
    return not (right and prev_x1 < right - line_height * OVERLAY_SHORT_LINE)


def _open_paragraph_behind(
    records: Sequence[Dict[str, Any]], current: Dict[str, Any]
) -> Optional[Dict[str, Any]]:
    """页底夹层记录之后的续接目标：被它们隔开的、尚未写完的正文段。

    只在换页时启用，且夹层必须是句末收尾的页底小字号记录（漏判的脚注 / 页脚
    之类）；标题不是目标。夹层记录留在原处，也就排在合并后的段落之后。
    """
    last = records[-1]
    if (
        last["page_numbers"][-1] == current["page_numbers"][0]
        or not _is_sentence_terminal(last["text"])
    ):
        return None
    index = len(records) - 1
    while index >= 0 and len(records) - 1 - index < BRIDGE_MAX_RECORDS:
        record = records[index]
        body = float(record.get("body_font_size") or 0)
        height = float(record.get("page_height") or 0)
        small = (
            body > 0 and record["font_size"] <= body * BRIDGE_SIZE_RATIO
            and height > 0 and record["last_y1"] > height * FOOTNOTE_REGION_MIN
            and record["page_numbers"][-1] == last["page_numbers"][-1]
        )
        if not small:
            break
        index -= 1
    else:
        return None
    if index < 0 or index == len(records) - 1:
        return None
    target = records[index]
    if (
        target["role"] not in JOINABLE_ROLES
        or target.get("ocr_overlay")
        or target["page_numbers"][-1] != last["page_numbers"][-1]
        or _is_sentence_terminal(target["text"])
    ):
        return None
    return target


def _same_size(left: float, right: float) -> bool:
    return (
        left > 0 and right > 0
        and abs(left - right) <= max(left, right) * CONTINUATION_SIZE_TOLERANCE
    )


def _caption_continues(
    previous: Dict[str, Any], current: Dict[str, Any], top: float
) -> bool:
    """Whether ``current`` is the continuation of a split caption block.

    ``top`` is the upper edge of the current block.
    """
    if (previous.get("role") != "caption"
            or current.get("role") not in {"body", "quote", "caption"}):
        return False
    text = current.get("text") or ""
    if (_is_sentence_terminal(previous.get("text") or "")
            or CAPTION_CUE_RE.match(text) or BIBLIOGRAPHY_CUE_RE.match(text)):
        return False
    size = float(current.get("font_size") or 0)
    # Left-aligned captions share an edge, centred ones share a midpoint.
    shift = min(abs(current["first_line_x0"] - previous["first_line_x0"]),
                abs(current["center_x"] - previous["center_x"]))
    if (previous["page_numbers"][-1] != current["page_numbers"][0]
            or shift > max(COLUMN_JUMP_MIN, size * COLUMN_JUMP_EM)
            or not 0 <= top - previous["last_y1"] + size <= size * CAPTION_LINE_REACH_EM):
        return False
    previous_size = float(previous.get("font_size") or 0)
    current_size = float(current.get("font_size") or 0)
    if not _same_size(previous_size, current_size):
        return False
    body_size = float(
        current.get("body_font_size") or previous.get("body_font_size") or 0)
    return not _same_size(previous_size, body_size)


def _open_caption_behind(
    records: Sequence[Dict[str, Any]], current: Dict[str, Any]
) -> Optional[Dict[str, Any]]:
    """Find the body paragraph a standalone caption was inserted into.

    Captions are their own translation units, but a caption placed inside an
    unfinished paragraph must not stop the body parts from joining under the
    ordinary merge rules.  When the caption's type size cannot be told apart
    from body type, bridging would guess; keep the blocks separate instead.
    """
    index = len(records) - 1
    while index >= 0 and records[index].get("role") == "caption":
        index -= 1
    if index < 0 or index == len(records) - 1:
        return None
    target = records[index]
    body_size = float(
        current.get("body_font_size") or target.get("body_font_size")
        or current.get("font_size") or target.get("font_size") or 0)
    if not _same_size(float(current.get("font_size") or 0), body_size):
        return None  # a table row or a note, not the rest of the body sentence
    for record in records[index + 1:]:
        if _same_size(float(record.get("font_size") or 0), body_size):
            return None
    if target.get("role") not in JOINABLE_ROLES or target.get("ocr_overlay"):
        return None
    return target


def _index_layout(blocks):
    """Keep hanging continuations with their entry, including across columns."""
    pages = {}
    for block in blocks:
        pages.setdefault(block.get("page_number"), []).append(block)

    def top(item, default=float("inf")):
        value = item.get("y0")
        return default if value is None else float(value)

    def is_letter(line):
        text = str(line.get("text") or "").strip()
        return len(text) == 1 and text.isalpha()

    active = False
    for page in pages.values():
        title = next((b for b in page if b.get("role") == "heading"
                      and str(b.get("text", "")).strip().casefold() in
                      {"index", "索引", "register", "sachregister"}), None)
        # Text printed above the index title belongs to the previous section.
        above = [b for b in page if title and b is not title
                 and top(b) < top(title, float("-inf"))]
        rest = [b for b in page if b is not title and not any(b is item for item in above)]
        # A letter printed close to its first entry shares one heading block.
        rows = [b for b in rest if b.get("lines") and (
            b.get("role") in {"body", "quote"}
            or (b.get("role") == "heading" and len(b["lines"]) > 1
                and any(is_letter(line) for line in b["lines"])))]
        lines = [line for b in rows for line in b["lines"]]
        if not (active or title) or not lines or sum(
                bool(re.search(r"[,，] *\d+(?:[–-]\d+)?[, ]*$", str(line.get("text") or "")))
                for line in lines) * 2 < len(lines):
            active = False
            yield from page
            continue
        active = True
        yield from above
        if title:
            yield title
        # Infer margins from the gap between columns, before sorting by baseline.
        # A centred group letter is not the start of a column.
        margins = sorted({round(float(line.get("x0") or 0)) for line in lines
                          if not is_letter(line)}) or [0]
        starts = [margins[0]]
        for left, right in zip(margins, margins[1:]):
            if right - left > 4 * min(float(b.get("font_size") or 10) for b in rows):
                starts.append(right)
        ordered = []
        for block in rest:
            if not any(block is row for row in rows):
                # Letter headings and figures keep their place within the column.
                x = round(float(block.get("x0") or 0)) + 3
                margin = max((v for v in starts if v <= x), default=starts[0])
                ordered.append(((margin, top(block)), block))
                continue
            for line in block["lines"]:
                x = round(float(line.get("x0") or 0))
                margin = max((v for v in starts if v <= x + 3), default=starts[0])
                ordered.append(((margin, top(line, top(block, 0.0))), dict(
                    block, lines=[line], index_row=True,
                    role="body" if block["role"] == "heading" else block["role"],
                    continuation=x - margin > 3 and not is_letter(line))))
        for _, row in sorted(ordered, key=lambda item: item[0]):
            yield row


def reconstruct_paragraph_records(
    blocks: Sequence[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Join only compatible text roles and return text plus layout provenance."""
    records: List[Dict[str, Any]] = []
    ordered_blocks = sorted(
        blocks or [], key=lambda item: item.get("reading_order", 0)
    )
    # Precompute sorted reading_order values for image blocks so the
    # intervening-image check is O(log n) instead of O(n) per text block.
    # Blocks without reading_order default to 0, matching item.get(..., 0).
    image_orders: List[int] = sorted(
        item.get("reading_order", 0)
        for item in ordered_blocks
        if item.get("role") == "image"
    )
    last_kept_order = None
    for block in _index_layout(ordered_blocks):
        role = block.get("role") or "body"
        if role in SKIPPED_ROLES:
            continue
        current_order = block.get("reading_order", 0)
        # Check for an image block whose reading_order lies strictly between
        # last_kept_order and current_order.  Semantics match the old O(n²)
        # any() exactly, including the None branch:
        #   * last_kept_order is None → the or-clause short-circuits to True,
        #     so *any* image in ordered_blocks triggers intervening_image.
        #   * last_kept_order is not None → strict inequalities on both sides.
        # Note: when last_kept_order is None, records is also empty, so
        # intervening_image cannot actually affect the merge decision; we
        # still replicate the exact semantics for correctness.
        if last_kept_order is None:
            intervening_image = bool(image_orders)
        else:
            lo = bisect.bisect_right(image_orders, last_kept_order)
            hi = bisect.bisect_left(image_orders, current_order)
            intervening_image = lo < hi
        for group in _line_groups(block):
            if not group["text"] or group["role"] in SKIPPED_ROLES:
                continue
            column_x0 = float(
                block.get("local_body_x0") or block.get("body_x0")
                or block.get("x0") or 0
            )
            current = {
                "text": group["text"],
                "role": group["role"],
                "page_numbers": [group["page_number"]],
                "block_ids": [group["block_id"]],
                "first_line_x0": group["first_line_x0"],
                "x1": group.get("x1", block.get("x1", 0)),
                "y0": group.get("y0", block.get("y0", 0)),
                "last_y1": group["last_y1"],
                "page_height": group["page_height"],
                "reading_order": current_order,
                "column_x0": column_x0,
                "center_x": (float(block.get("x0") or 0)
                             + float(block.get("x1") or 0)) / 2,
                "font_size": float(block.get("font_size") or 0),
                "body_font_size": float(block.get("body_font_size") or 0),
                "bold_share": block.get("bold_share"),
                "rotated_text": bool(group.get("rotated_text")),
                "marks": [dict(item) for item in (group.get("marks") or [])],
            }
            previous = records[-1] if records else None
            if block.get("index_row"):
                if block["continuation"] and previous and previous["role"] != "heading":
                    previous["text"] = _join_text(previous["text"], current["text"])
                    for key in ("page_numbers", "block_ids", "marks"):
                        previous[key].extend(current[key])
                    previous["last_y1"] = current["last_y1"]
                else:
                    records.append(current)
                last_kept_order = current_order
                continue
            if (previous and current["page_numbers"] == [1]
                    and previous["page_numbers"][-1] == 1
                    and previous["role"] == current["role"] in {"quote", "heading"}
                    and current["text"][:1].islower()
                    and abs(previous["font_size"] - current["font_size"]) < 1
                    and not _is_sentence_terminal(previous["text"])):
                previous["text"] = _join_text(previous["text"], current["text"])
                previous["block_ids"].extend(current["block_ids"])
                previous["marks"].extend(current["marks"])
                previous["last_y1"] = current["last_y1"]
                last_kept_order = current_order
                continue
            overlay = bool(group.get("ocr_overlay"))
            if overlay:
                current.update({
                    "ocr_overlay": True,
                    "y0": group["y0"],
                    "last_x0": group["last_x0"],
                    "last_x1": group["last_x1"],
                    "line_height": float(block.get("page_line_height") or 0),
                    "page_text_x1": float(block.get("page_text_x1") or 0),
                    "page_text_x0": float(block.get("page_text_x0") or 0),
                })
            if (
                records
                and not overlay
                and not records[-1].get("ocr_overlay")
                and _caption_continues(
                    records[-1], current, float(block.get("y0") or 0))
            ):
                previous = records[-1]
                previous["text"] = _join_text(previous["text"], current["text"])
                previous["page_numbers"].extend(current["page_numbers"])
                previous["block_ids"].extend(current["block_ids"])
                previous["marks"].extend(current["marks"])
                previous["last_y1"] = current["last_y1"]
                previous["reading_order"] = current_order
                last_kept_order = current_order
                continue
            if records and overlay and records[-1].get("ocr_overlay"):
                previous = records[-1]
                if (
                    previous["role"] in JOINABLE_ROLES
                    and group["role"] in JOINABLE_ROLES
                    and _overlay_continues(previous, current)
                ):
                    previous["text"] = _join_text(previous["text"], current["text"])
                    previous["page_numbers"].extend(current["page_numbers"])
                    previous["block_ids"].extend(current["block_ids"])
                    previous["marks"].extend(current["marks"])
                    previous["last_y1"] = current["last_y1"]
                    previous["last_x0"] = current["last_x0"]
                    previous["last_x1"] = current["last_x1"]
                    previous["reading_order"] = current_order
                    last_kept_order = current_order
                    continue
                records.append(current)
                last_kept_order = current_order
                continue
            if records and role != "caption":
                previous = records[-1]
                # Never merge rotated text lines (e.g., sideways cover copy) with
                # upright text blocks using horizontal flow heuristics.
                if previous.get("rotated_text") != current.get("rotated_text"):
                    records.append(current)
                    last_kept_order = current_order
                    continue
                if previous.get("rotated_text") and current.get("rotated_text"):
                    records.append(current)
                    last_kept_order = current_order
                    continue
                # Group standalone chapter/section number headings (e.g. "1") with
                # the immediately following title heading in the same column so the
                # ordinal is neither lost nor flagged as an isolated OCR digit.
                if (
                    previous["role"] == "heading"
                    and role == "heading"
                    and not intervening_image
                    and previous["page_numbers"][-1] == current["page_numbers"][0]
                    and re.fullmatch(r"\d{1,3}[.)]?", _normalise_line(previous["text"]))
                    and not re.fullmatch(r"\d{1,3}[.)]?", _normalise_line(current["text"]))
                    and current["font_size"] >= previous["font_size"] * 0.95
                    and not _is_sentence_terminal(current["text"])
                ):
                    vgap = float(current.get("y0") or 0) - float(previous.get("last_y1") or 0)
                    prev_cx = (float(previous["first_line_x0"]) + float(previous.get("x1") or previous["first_line_x0"])) / 2
                    cur_cx = (float(current["first_line_x0"]) + float(current.get("x1") or current["first_line_x0"])) / 2
                    aligned = (
                        abs(float(current["first_line_x0"]) - float(previous["first_line_x0"]))
                        <= max(12.0, current["font_size"] * 2.0)
                        or abs(cur_cx - prev_cx) <= max(20.0, current["font_size"] * 3.0)
                    )
                    if aligned and -current["font_size"] <= vgap <= max(48.0, current["font_size"] * 3.5):
                        previous["text"] = _join_text(previous["text"], current["text"])
                        previous["page_numbers"].extend(current["page_numbers"])
                        previous["block_ids"].extend(current["block_ids"])
                        previous["marks"].extend(current["marks"])
                        previous["last_y1"] = current["last_y1"]
                        previous["x1"] = max(float(previous.get("x1") or 0), float(current.get("x1") or 0))
                        previous["font_size"] = max(previous["font_size"], current["font_size"])
                        previous["reading_order"] = current_order
                        last_kept_order = current_order
                        continue
                bridged = _open_paragraph_behind(records, current)
                if bridged is None:
                    bridged = _open_caption_behind(records, current)
                if bridged is not None:
                    previous = bridged
                same_role = (
                    previous["role"] in JOINABLE_ROLES
                    and role in JOINABLE_ROLES
                )
                is_indented = current["first_line_x0"] >= column_x0 + max(
                    2.0, float(block.get("body_font_size") or 10) * 0.14
                )
                # 参照换成列边界之后，"不缩进"不再等于"同一列"。位移量区分两者：
                # 悬挂缩进的续行相对本段首行只右移一个缩进量（实测 1.5em 量级），
                # 而换列会横移上百 pt。没有这条，左栏末行会被接进右栏首行
                # （实测：页 1 的 "Corresponding author" 行接进摘要首行）。
                #
                # 位移量取**绝对值**：换列可能向右（接下一栏）也可能向左（回到上一
                # 栏），阅读顺序并不保证从左到右。原实现只判右移，负数恒成立，于是
                # 实测把右栏的作者单位（x0=419.88）接进了左栏的 "ARTICLE DATA"
                # （x0=54.48，左移 365pt）——同一行文被拼成
                # "…Zagazig University ARTICLE DATA"。
                column_jump = (
                    current["first_line_x0"] - previous["first_line_x0"]
                )
                same_column = abs(column_jump) <= max(
                    COLUMN_JUMP_MIN,
                    float(block.get("body_font_size") or 10) * COLUMN_JUMP_EM,
                )
                page_break = (
                    current["page_numbers"][0]
                    != previous["page_numbers"][-1]
                )
                gap = current["last_y1"] - previous["last_y1"]
                close_enough = page_break or gap <= max(
                    220.0, float(block.get("body_font_size") or 10) * 12
                ) or intervening_image
                # A wrapped index/list entry whose previous line ends with a comma
                # and whose continuation starts with digits at a hanging indent in
                # the same font size (e.g. "..., consumers," -> "31, 34, 39, 58").
                vgap_blocks = float(current.get("y0") or 0) - float(previous.get("last_y1") or 0)
                same_font = (
                    previous["font_size"] > 0 and current["font_size"] > 0
                    and abs(previous["font_size"] - current["font_size"])
                    <= max(previous["font_size"], current["font_size"]) * CONTINUATION_SIZE_TOLERANCE
                )
                comma_numeric_continuation = (
                    same_role
                    and not page_break
                    and not intervening_image
                    and same_font
                    and _normalise_line(previous["text"]).endswith(",")
                    and bool(re.match(r"^\d", _normalise_line(current["text"])))
                    and 0.0 <= column_jump <= max(COLUMN_JUMP_MIN, current["font_size"] * COLUMN_JUMP_EM)
                    and -current["font_size"] <= vgap_blocks <= max(36.0, current["font_size"] * 3.0)
                )
                # Do not swallow a wholly-bold smaller subheading into the
                # unbolded larger body paragraph that follows it.
                prev_bold = previous.get("bold_share")
                cur_bold = current.get("bold_share")
                subheading_to_body = (
                    prev_bold is not None and cur_bold is not None
                    and float(prev_bold) >= BOLD_DOMINANCE_MIN
                    and float(cur_bold) < BOLD_DOMINANCE_MIN
                    and not same_font
                )
                # 两条合并路径。第一条第 role/缩进/长度的原口径（**逐字不变**）；
                # 第二条认「确定性断行整理」，用来收掉同段文字因版面被切开、
                # 而 role 口径又够不着的位置（见 _is_obvious_continuation）。
                role_path = (
                    same_role
                    and not subheading_to_body
                    and not is_indented
                    and (len(previous["text"]) > 40 or intervening_image)
                )
                continuation_path = _is_obvious_continuation(previous, current)
                # Across a page break, a long open paragraph followed by a
                # lowercase continuation in the same font size and column is
                # the same sentence even if the verso/recto edge or first-line
                # offset shifted.
                cross_page_continuation = (
                    page_break
                    and same_role
                    and not subheading_to_body
                    and same_font
                    and _ends_open(previous["text"])
                    and _starts_continuation(previous["text"], current["text"])
                )
                if (
                    (role_path or continuation_path or cross_page_continuation or comma_numeric_continuation)
                    and previous["role"] != "caption"
                    and same_column
                    and not _is_sentence_terminal(previous["text"])
                    and close_enough
                ):
                    previous["text"] = _join_text(
                        previous["text"], current["text"]
                    )
                    previous["page_numbers"].extend(current["page_numbers"])
                    previous["block_ids"].extend(current["block_ids"])
                    previous["marks"].extend(current["marks"])
                    previous["last_y1"] = current["last_y1"]
                    previous["reading_order"] = current_order
                    last_kept_order = current_order
                    continue
            records.append(current)
            last_kept_order = current_order
    return records


def reconstruct_paragraphs(blocks: Sequence[Dict[str, Any]]) -> List[str]:
    """Reconstruct main-text paragraphs after role classification."""
    return [
        record["text"]
        for record in reconstruct_paragraph_records(blocks)
        if record.get("text") and not ORNAMENT_RE.fullmatch(record["text"])
    ]


def _omission_key(value: str) -> str:
    """Coverage key that ignores layout whitespace and repaired line hyphens."""
    return re.sub(r"[\s\-\u00ad\u2010\u2011]+", "", str(value or ""))


def readable_omissions(
    layouts: Sequence[Dict[str, Any]], paragraphs: Sequence[str]
) -> List[Dict[str, Any]]:
    """Readable native blocks that did not reach the translation paragraphs.

    Captions are translated, so this is normally empty.  When a layout still
    drops one (a future filter, a page that produced no paragraph), the import
    scope must say so: the caller turns these entries into ``unsupported``
    items, which makes ``extraction_report.status`` ``partial`` and lists the
    category, count and original page instead of claiming a complete import.
    """
    joined = _omission_key("\n".join(str(item) for item in paragraphs or []))
    counts: Counter = Counter()
    samples: Dict[str, str] = {}
    pages: Dict[str, set] = defaultdict(set)
    for block in layouts or []:
        role = str(block.get("role") or "")
        if role not in READABLE_ROLES:
            continue
        text = _normalise_line(block.get("text"))
        if not text or not _ALNUM_RE.search(text):
            continue
        key = _omission_key(text)
        if key and key in joined:
            continue
        counts[role] += 1
        samples.setdefault(role, text)
        page = int(block.get("page_number") or 0)
        if page:
            pages[role].add(page)
    entries: List[Dict[str, Any]] = []
    for role, count in counts.items():
        label = _READABLE_ROLE_LABELS.get(role, role)
        page_list = sorted(pages[role])
        where = ("第 " + "、".join(str(page) for page in page_list) + " 页"
                 if page_list else "原页")
        entries.append({
            "kind": role,
            "label": label,
            "count": count,
            "detail": (f"{count} 条{label}（{where}）未进入翻译；"
                       "原文保留在源文件，可在原页核对。"),
            "sample": samples[role][:120],
            "pages": page_list,
        })
    return entries


def excluded_text_blocks(
    layouts: Sequence[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Return traceable metadata for every non-empty text block skipped at import."""
    entries: List[Dict[str, Any]] = []
    for block in layouts or []:
        if block.get("block_type") != "text":
            continue
        role = str(block.get("role") or "")
        if role not in SKIPPED_ROLES:
            continue
        text = _normalise_line(block.get("text"))
        if not text:
            continue
        entries.append({
            "block_id": str(block.get("block_id") or ""),
            "page_number": int(block.get("page_number") or 0),
            "role": role,
            "role_reason": str(block.get("role_reason") or role),
            "font_size": round(float(block.get("font_size") or 0.0), 3),
            "body_font_size": round(float(block.get("body_font_size") or 0.0), 3),
            "bbox": {
                k: round(float(block.get(k) or 0.0), 2)
                for k in ("x0", "y0", "x1", "y1")
            },
            "sample": text[:120],
        })
    return entries


def extract_pdf_paragraphs(
    file_bytes: bytes,
    *,
    _layouts: Optional[List[Dict[str, Any]]] = None,
) -> List[str]:
    """Extract body/heading/caption paragraphs while excluding page furniture.

    Pass ``_layouts`` (the result of ``classify_blocks(extract_layout_blocks(…))``)
    to reuse an already-computed layout and avoid a redundant ``fitz.open`` call.
    """
    if _layouts is None:
        _layouts = classify_blocks(extract_layout_blocks(file_bytes))
    return reconstruct_paragraphs(_layouts)
