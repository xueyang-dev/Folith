"""文档画像：确定性分布式采样 + LLM 结构化画像 + 校验与降级。

规约（目标文档）：
- 使用全文的分布式样本（长文至少覆盖开头、中部、结尾），不只取开头；
- 模型输出必须是结构化 JSON 并经过 validate；
- 失败时保留 warning 并允许人工填写，绝不静默伪造画像结果；
- 不阻断翻译（快速模式下失败也可继续）。
"""
from __future__ import annotations

import json
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import models
from . import script_leak
from .request_control import get_request_controller as _get_request_controller

MIN_PARAS_FOR_WINDOWS = 3
DEFAULT_WINDOWS = 3
DEFAULT_CHARS_PER_WINDOW = 2500

# 长文档自适应分层采样与章节覆盖兜底（#795 Slice 1）
LONG_DOC_MIN_PARAS = 120
LONG_DOC_MAX_WINDOWS = 8
LONG_DOC_MAX_TOTAL_CHARS = 16000
LONG_DOC_CHAPTER_SNAP_RADIUS = 30
OUTLINE_MAX_ENTRIES = 60
MIN_PARAS_FOR_COVERAGE_GUARD = 100
COVERAGE_MIN_RATIO = 0.5
COVERAGE_TAIL_RATIO = 0.85

_ROMAN_STRICT_RE = re.compile(
    r"^M{0,3}(?:CM|CD|D?C{0,3})(?:XC|XL|L?X{0,3})(?:IX|IV|V?I{0,3})$"
)
_ROMAN_VALUES = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100, "D": 500, "M": 1000}

_WESTERN_UNIT_WORDS = (
    r"part|book|volume|vol\.?|chapter|ch\.?|section|sec\.?|act|scene|"
    r"appendix|canto|lesson|unit|module|episode|lecture|letter|"
    r"chapitre|partie|livre|tome|kapitel|teil|buch|band|abschnitt|"
    r"cap[ií]tulo|capitolo|parte|libro|глава|часть|книга"
)
_LETTER_NUMBERED_UNITS = frozenset({
    "part", "book", "volume", "vol", "section", "sec",
    "appendix", "unit", "module", "partie", "teil", "band", "parte",
})
_EN_NUM_WORD = (
    r"(?:one|two|three|four|five|six|seven|eight|nine|ten|"
    r"eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|"
    r"eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|"
    r"eighty|ninety|hundred)"
    r"(?:[-\s]+(?:one|two|three|four|five|six|seven|eight|nine))?"
)
_EN_NUM_WORD_RE = re.compile(rf"^{_EN_NUM_WORD}$", re.IGNORECASE)
_WESTERN_HEADING_RE = re.compile(
    rf"^(?P<unit>{_WESTERN_UNIT_WORDS})\s+"
    rf"(?P<num>\d+(?:\.\d+)*|{_EN_NUM_WORD}|[IVXLCDM]{{1,8}}|[A-Z])"
    rf"(?P<tail>$|(?:[\s:：—–\-·•|.,].*))$",
    re.IGNORECASE,
)

_CJK_NUM_CHARS = r"0-9０-９一二三四五六七八九十百千万零〇两兩壹贰叁肆伍陆柒捌玖拾"
_CJK_HEADING_RE = re.compile(
    rf"^第\s*[{_CJK_NUM_CHARS}]+\s*[章部卷篇回节節讲講辑輯编編幕集话話]"
    rf"(?P<tail>$|(?:[\s:：—–\-·、.．]+.*)|[^\s:：—–\-·、.．]+)$"
)
_CJK_PREFIX_UNIT_RE = re.compile(
    rf"^(?:卷|篇|部)\s*[{_CJK_NUM_CHARS}上中下]+(?P<tail>$|(?:[\s:：—–\-·、]+.*))$"
)
_CJK_PROSE_PARTICLES = frozenset(
    "的了着过是在中里讲写说提把被让给向对从与和而但若如"
)

_STANDALONE_WESTERN_RE = re.compile(
    r"^(?:prologue|epilogue|preface|foreword|introduction|afterword|conclusion|"
    r"interlude|intermission|coda|postscript|acknowledgements?|"
    r"author'?s\s+note|translator'?s\s+note|editor'?s\s+note|"
    r"appendix|bibliography|references|glossary|endnotes|notes|"
    r"further\s+reading|dramatis\s+personae|cast\s+of\s+characters|"
    r"chronology|timeline|"
    r"avant-propos|pr[eé]face|[eé]pilogue|vorwort|nachwort|einleitung|anhang|"
    r"pr[oó]logo|ep[ií]logo|пролог|эпилог|предисловие|послесловие)"
    r"(?P<tail>\.?$|\s*[:：—–\-·•|]\s*.*)$",
    re.IGNORECASE,
)
_STANDALONE_CJK_RE = re.compile(
    r"^(?:序言|序章|前言|引子|引言|楔子|导言|导论|绪论|终章|尾声|后记|结语|结论|"
    r"附录|致谢|参考文献|注释|译者序|译后记|作者序|"
    r"プロローグ|エピローグ|終章|あとがき|まえがき|序|跋)"
    r"(?P<tail>$|\s*[:：—–\-·•|]\s*.*)$"
)

_STANDALONE_ROMAN_RE = re.compile(
    r"^(?P<rom>[IVXLCDM]{1,7})(?:\.?|\s*[:：—–\-·•|]\s*(?P<sub>.+))$"
)
_ARABIC_TITLED_RE = re.compile(
    r"^(?P<num>[1-9]\d{0,2}(?:\.\d{1,2})?)\s*[.:：—–\-·•|]\s*(?P<sub>.+)$"
)
_WRAPPED_DASH_RE = re.compile(
    r"^[—–\-·•]{1,4}\s*(?P<core>.+?)\s*[—–\-·•]{1,4}$"
)
_TRAILING_DASH_RE = re.compile(
    r"^(?P<core>.+?)(?:\s+[—–]|\s*(?:——|--))\s*$"
)
_MARKDOWN_HEADING_RE = re.compile(r"^#{1,6}\s+\S")

_DOUBLE_QUOTES = frozenset('"“”「」『』«»')
_EDGE_QUOTES = frozenset('"“”\'‘’「」『』«»')
_SENTENCE_END_PUNCT = frozenset(".。,，;；”\"」』")
_ANY_SENTENCE_PUNCT = frozenset(".。,，;；!！?？")
_METADATA_URL_RE = re.compile(r"https?://", re.IGNORECASE)
_METADATA_TOKENS = (
    "www.", "isbn", "©",
    "all rights reserved", "copyright",
)
_MINOR_TITLE_WORDS = frozenset({
    "a", "an", "the", "and", "but", "or", "nor", "for", "yet", "so",
    "at", "by", "from", "in", "into", "of", "off", "on", "onto", "out",
    "over", "per", "to", "up", "via", "with", "as", "de", "du", "la",
    "le", "les", "des", "der", "die", "das", "und", "von", "zu", "el",
    "los", "las", "del", "y",
})


def _parse_roman(token: str) -> Optional[int]:
    if not token or not _ROMAN_STRICT_RE.match(token):
        return None
    total = 0
    prev = 0
    for ch in reversed(token):
        val = _ROMAN_VALUES[ch]
        if val < prev:
            total -= val
        else:
            total += val
            prev = val
    return total if total > 0 else None


def _has_metadata_marker(text: str) -> bool:
    lowered = text.lower()
    return bool(_METADATA_URL_RE.search(lowered)) or any(tok in lowered for tok in _METADATA_TOKENS)


def _is_title_like_phrase(phrase: str) -> bool:
    """判断短语是否像标题（Title Case / 全大写 / 非拉丁文），过滤普通小写句子。"""
    cleaned = phrase.strip()
    if not cleaned:
        return False
    has_ascii_alpha = any("a" <= ch.lower() <= "z" for ch in cleaned)
    if not has_ascii_alpha:
        return True
    words = [w.strip("()[]'’-:：—–·•") for w in cleaned.split()]
    words = [w for w in words if w]
    if not words:
        return False
    first = words[0]
    if first[0].isascii() and first[0].isalpha() and not first[0].isupper():
        return False
    for idx, word in enumerate(words):
        if not any("a" <= ch.lower() <= "z" for ch in word):
            continue
        if idx > 0 and word.lower() in _MINOR_TITLE_WORDS:
            continue
        # 拉丁文实词应以大写字母或数字开头
        first_alpha = next((ch for ch in word if ch.isalpha()), "")
        if first_alpha and first_alpha.isascii() and not first_alpha.isupper():
            return False
    return True


def _is_chapter_heading(raw: Any) -> Optional[str]:
    """确定性判断单段是否为章节/分部标题；命中则返回清洗后的标题文本。"""
    if not isinstance(raw, str):
        return None
    stripped = raw.strip()
    if not stripped:
        return None
    raw_lines = [ln.strip() for ln in stripped.splitlines() if ln.strip()]
    if len(raw_lines) > 2:
        return None
    text = re.sub(r"\s+", " ", stripped).strip()
    if not text or len(text) > 120:
        return None
    # 对话行（引号开头）不可能是章节标题
    if text[0] in _EDGE_QUOTES:
        return None

    # 1. Markdown # 标题
    if _MARKDOWN_HEADING_RE.match(text):
        return text

    # 2. 中日文编号分章/分部/分节（第X章 / 第X部 / 第X节 / 卷一 等）
    if len(text) <= 80:
        m_cjk = _CJK_HEADING_RE.match(text) or _CJK_PREFIX_UNIT_RE.match(text)
        if m_cjk:
            tail = (m_cjk.group("tail") or "").strip()
            if not tail:
                return text
            if tail[-1] in _SENTENCE_END_PUNCT or "。" in tail or "，" in tail or "；" in tail:
                return None
            has_sep = bool(re.match(r"^[\s:：—–\-·、.．]", m_cjk.group("tail") or ""))
            if has_sep:
                return text
            # 无分隔符仅放行极短标题（如 "第一章序幕"），拦住 "第一章讲述了..."
            if len(tail) <= 12 and tail[0] not in _CJK_PROSE_PARTICLES:
                return text
            return None

    # 3. 显式多语种结构词 + 编号（Part I / PART ONE / Chapter 1 / CHAPTER TWELVE 等）
    m_west = _WESTERN_HEADING_RE.match(text)
    if m_west and len(text) <= 100:
        num_raw = m_west.group("num")
        unit_key = m_west.group("unit").lower().rstrip(".")
        valid_num = False
        if num_raw.isdigit() or re.fullmatch(r"\d+(?:\.\d+)+", num_raw):
            valid_num = True
        elif _EN_NUM_WORD_RE.match(num_raw):
            valid_num = True
        else:
            roman_val = _parse_roman(num_raw.upper())
            if roman_val is not None and 1 <= roman_val <= 399:
                valid_num = len(num_raw) > 1 or num_raw.isupper()
            elif len(num_raw) == 1 and num_raw.isupper():
                valid_num = unit_key in _LETTER_NUMBERED_UNITS
        if valid_num:
            raw_tail = m_west.group("tail") or ""
            tail = raw_tail.strip()
            if not tail or re.fullmatch(r"[.:：—–\-·•|]+", tail):
                return text
            m_sep = re.match(r"^\s*(?:[:：—–\-·•|]|\.)\s*(?P<sub>.+)$", raw_tail)
            if m_sep:
                sub = m_sep.group("sub").strip()
                if (
                    sub
                    and ". " not in sub
                    and sub[-1] not in (",", ";", "，", "；")
                    and not (sub.endswith(".") and len(sub.split()) > 5)
                ):
                    return text
            else:
                # 仅以空白衔接副标题（如 "Chapter 1 The Beginning"），过滤小写正文句
                if (
                    len(text) <= 90
                    and tail[-1] not in _SENTENCE_END_PUNCT
                    and ". " not in tail
                ):
                    first_alpha = next((ch for ch in tail if ch.isalpha()), "")
                    if not first_alpha or not first_alpha.isascii() or first_alpha.isupper():
                        return text

    # 4. 独立结构关键词（Prologue / Epilogue / 序章 / 尾声 等）
    if len(text) <= 80:
        m_alone = _STANDALONE_WESTERN_RE.match(text) or _STANDALONE_CJK_RE.match(text)
        if m_alone:
            tail = (m_alone.group("tail") or "").strip()
            if not tail or re.fullmatch(r"[.:：—–\-·•|]+", tail):
                return text
            sub = re.sub(r"^[:：—–\-·•|.]+\s*", "", tail).strip()
            if (
                sub
                and sub[-1] not in _SENTENCE_END_PUNCT
                and ". " not in sub
                and "。" not in sub
            ):
                return text

    # 5. 独立罗马数字或数字编号短标题（XII / IV — Crossing / 1. The Beginning）
    if len(text) <= 80 and not any(ch in _DOUBLE_QUOTES for ch in text):
        m_rom = _STANDALONE_ROMAN_RE.match(text)
        if m_rom:
            rom = m_rom.group("rom")
            val = _parse_roman(rom)
            sub = (m_rom.group("sub") or "").strip()
            if val is not None and 1 <= val <= 99:
                if not sub:
                    if rom != "L":
                        return text
                elif (
                    sub[-1] not in _SENTENCE_END_PUNCT
                    and ". " not in sub
                    and _is_title_like_phrase(sub)
                ):
                    return text

        m_num = _ARABIC_TITLED_RE.match(text)
        if m_num and len(text) <= 75:
            sub = m_num.group("sub").strip()
            if (
                sub
                and len(sub.split()) <= 10
                and sub[-1] not in _SENTENCE_END_PUNCT
                and ". " not in sub
                and "。" not in sub
                and _is_title_like_phrase(sub)
            ):
                return text

    # 6. EPUB 装饰破折号独立短标题（如 "Tidelines ——" / "—— Undershaft ——"）
    if (
        not any(ch in _DOUBLE_QUOTES for ch in text)
        and text[-1] not in _EDGE_QUOTES
        and not _has_metadata_marker(text)
    ):
        m_dash = _WRAPPED_DASH_RE.match(text) or _TRAILING_DASH_RE.match(text)
        if m_dash:
            core = m_dash.group("core").strip()
            letter_count = sum(1 for ch in core if ch.isalpha())
            if (
                2 <= len(core) <= 60
                and letter_count >= 2
                and not any(ch in _ANY_SENTENCE_PUNCT for ch in core)
                and len(core.split()) <= 8
                and _is_title_like_phrase(core)
            ):
                return text

    # 7. EPUB 全大写独立短标题（如 "TIDELINES" / "THE STRIP" / "UNDERSHAFT"）
    if (
        3 <= len(text) <= 60
        and not any(ch in _DOUBLE_QUOTES for ch in text)
        and text[-1] not in _EDGE_QUOTES
        and text[-1] not in _ANY_SENTENCE_PUNCT
        and not any(ch in "/|=@" for ch in text)
        and not _has_metadata_marker(text)
        and not any(ch.islower() for ch in text)
    ):
        ascii_upper = sum(1 for ch in text if "A" <= ch <= "Z")
        if ascii_upper >= 3 and 1 <= len(text.split()) <= 8:
            return text

    return None


def _detect_chapter_headings(paragraphs: List[str]) -> List[Dict[str, Any]]:
    """全量扫描确定性章节标题，不做降采样（供章节锚点对齐与骨架抽取共用）。"""
    out: List[Dict[str, Any]] = []
    for idx, para in enumerate(paragraphs or []):
        title = _is_chapter_heading(para)
        if title is not None:
            out.append({"segment": idx, "title": title})
    return out


def extract_chapter_outline(
    paragraphs: List[str],
    max_entries: int = OUTLINE_MAX_ENTRIES,
) -> List[Dict[str, Any]]:
    """确定性抽取全书章节/分部骨架（零 LLM 调用）。

    每项返回 ``{"segment": idx, "title": text}``；若检出超过 ``max_entries`` 条，
    按首、均匀跨度、尾确定性降采样到 ``max_entries`` 条。
    """
    if not paragraphs or max_entries <= 0:
        return []
    entries = _detect_chapter_headings(paragraphs)
    total = len(entries)
    if total <= max_entries:
        return entries
    if max_entries == 1:
        return [entries[0]]
    picked = [
        round(i * (total - 1) / (max_entries - 1))
        for i in range(max_entries)
    ]
    return [entries[idx] for idx in picked]


def _adaptive_window_count(n: int) -> int:
    if n <= LONG_DOC_MIN_PARAS:
        return DEFAULT_WINDOWS
    if n <= 400:
        return 5
    if n <= 1000:
        return 6
    return LONG_DOC_MAX_WINDOWS


def _adaptive_window_budget(k: int) -> Tuple[int, int]:
    """为长文档自适应窗口返回 (target_chars, hard_cap_chars)，控制总字符不超过 ~16,000。"""
    hard_cap = max(800, LONG_DOC_MAX_TOTAL_CHARS // max(1, k))
    target = min(1800 if k >= LONG_DOC_MAX_WINDOWS else 2000, hard_cap)
    return target, hard_cap


def _snap_edges_to_headings(
    edges: List[int],
    heading_segments: List[int],
    n: int,
) -> List[int]:
    """将非首/非末窗理论起点吸附到 ±LONG_DOC_CHAPTER_SNAP_RADIUS 内的章节标题。"""
    if len(edges) <= 2 or not heading_segments:
        return edges
    gap = (n - 1) / max(1, len(edges) - 1)
    radius = min(LONG_DOC_CHAPTER_SNAP_RADIUS, max(1, int(gap // 3)))
    snapped = list(edges)
    for i in range(1, len(edges) - 1):
        target = edges[i]
        low = max(snapped[i - 1] + 1, target - radius)
        high = min(edges[i + 1] - 1, target + radius)
        if low > high:
            continue
        candidates = [h for h in heading_segments if low <= h <= high]
        if candidates:
            snapped[i] = min(candidates, key=lambda h: (abs(h - target), h))
    return snapped


def distributed_sample(
    paragraphs: List[str],
    n_windows: Optional[int] = None,
    chars_per_window: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """分布式采样：返回覆盖全书跨度的非重叠窗口。

    每项：{"window": i, "start_segment": s, "end_segment": e, "text": str}。
    - 短/中文档（``len(paragraphs) <= 120``）或调用方显式指定 ``n_windows`` 时，
      保持历史 3 窗 × 2500 字行为不变；
    - 长文档（``> 120`` 段）走默认参数时，窗口数自适应扩至最多 8 窗、总字符受
      ``LONG_DOC_MAX_TOTAL_CHARS`` 封顶，并将非首/非末窗起点吸附到附近章节标题；
    - 尾窗始终从书末往前收，守住 ``#672`` 第 4 点不变量。
    """
    if not paragraphs:
        return []
    n = len(paragraphs)
    if n < MIN_PARAS_FOR_WINDOWS:
        return [{"window": 0, "start_segment": 0, "end_segment": n - 1,
                 "text": "\n".join(paragraphs)}]

    adaptive_long = n_windows is None and n > LONG_DOC_MIN_PARAS
    if n_windows is None:
        effective_windows = _adaptive_window_count(n) if adaptive_long else DEFAULT_WINDOWS
    else:
        effective_windows = n_windows

    hard_cap: Optional[int] = None
    if chars_per_window is None:
        if adaptive_long:
            effective_chars, hard_cap = _adaptive_window_budget(effective_windows)
        else:
            effective_chars = DEFAULT_CHARS_PER_WINDOW
    else:
        effective_chars = chars_per_window

    windows = []
    # 均匀切分段落空间，保证首/中/尾都被覆盖。窗口起点仍是原公式
    # ``round(i * (n - 1) / (k - 1))``，所以首窗在 0、中窗在书的中部、末窗的
    # 起点恰好是 n - 1 —— 但末窗改为**从书末往前收**：旧实现从起点往后收，
    # 起点与终点都等于 n - 1，尾窗只采到 1 段，而不是一个满预算的尾窗（#672 第 4 点）。
    edges = sorted({round(i * (n - 1) / max(1, effective_windows - 1))
                    for i in range(max(1, effective_windows))})
    if adaptive_long and len(edges) > 2:
        heading_segments = [item["segment"] for item in _detect_chapter_headings(paragraphs)]
        edges = _snap_edges_to_headings(edges, heading_segments, n)

    previous_end = -1
    for i, start in enumerate(edges):
        # 只有"多个窗口里的最后一个"锚到书末；单窗口保持历史上"从开头取"的形状。
        last = i + 1 >= len(edges) and len(edges) > 1
        if last:
            # 下界卡在上一窗结束之后，两个窗口不重叠；从末尾往前收，既覆盖到
            # 真正的结尾，也能凑满字符预算。
            lower = previous_end + 1
            if lower > n - 1:
                lower = n - 1
            text_parts, chars, seg_start, j = [], 0, n - 1, n - 1
            while j >= lower:
                para = paragraphs[j]
                added_len = len(para) + (1 if text_parts else 0)
                if hard_cap is not None and text_parts and chars + added_len > hard_cap:
                    break
                text_parts.append(para)
                chars += added_len if hard_cap is not None else len(para)
                seg_start = j
                j -= 1
                if chars >= effective_chars:
                    break
            if not text_parts:
                seg_start = n - 1
                text_parts = [paragraphs[n - 1]]
            text_parts.reverse()
            seg_end = n - 1
            previous_end = seg_end
        else:
            next_edge = edges[i + 1] if i + 1 < len(edges) else n
            end = max(next_edge - 1, start)
            # 从 start 起收集段落，直到字符上限
            text_parts, chars = [], 0
            seg_start, seg_end = start, start
            for j in range(start, end + 1):
                para = paragraphs[j]
                added_len = len(para) + (1 if text_parts else 0)
                if hard_cap is not None and text_parts and chars + added_len > hard_cap:
                    break
                text_parts.append(para)
                chars += added_len if hard_cap is not None else len(para)
                seg_end = j
                if chars >= effective_chars:
                    break
            previous_end = seg_end
        windows.append({
            "window": i,
            "start_segment": seg_start,
            "end_segment": seg_end,
            "text": "\n".join(text_parts),
        })
    return windows


def _format_structure_overview(
    total_paragraphs: int,
    outline: List[Dict[str, Any]],
) -> str:
    """在长文档或存在章节骨架时，为画像 prompt 构造紧凑的全书结构概览。"""
    if total_paragraphs <= 0:
        return ""
    if not outline and total_paragraphs < MIN_PARAS_FOR_COVERAGE_GUARD:
        return ""
    last_idx = total_paragraphs - 1
    lines = [f"【全书结构概览：共 {total_paragraphs} 段（0..{last_idx}）】"]
    if outline:
        lines.append(f"章节骨架（共 {len(outline)} 条，段号从 0 开始）：")
        for item in outline:
            seg = item["segment"]
            title = str(item.get("title") or "").strip()[:80]
            lines.append(f"- 段 {seg}：{title}")
    else:
        lines.append(
            f"（未检测到明确章节标题；请结合下方分布式样本给出覆盖 0..{last_idx} 的主要区间。）"
        )
    return "\n".join(lines)


def _fill_uncovered_range(
    gap_start: int,
    gap_end: int,
    normalized_outline: List[Tuple[int, str]],
    make_section: Callable[[int, int, str], Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], bool]:
    """为单个未覆盖段区间 ``[gap_start, gap_end]`` 生成连续、无重叠的兜底 sections。

    优先使用落在该区间内的章节骨架锚点；无锚点时按均匀区块划分。
    返回 ``(sections, used_outline)``。
    """
    anchors = [
        (seg, title) for seg, title in normalized_outline
        if gap_start <= seg <= gap_end
    ]
    prev_anchor_title = ""
    for seg, title in normalized_outline:
        if seg < gap_start:
            prev_anchor_title = title
        else:
            break

    added: List[Dict[str, Any]] = []
    if anchors:
        first_anchor_seg = anchors[0][0]
        if first_anchor_seg > gap_start:
            prefix_end = first_anchor_seg - 1
            if gap_start == 0:
                gap_label = f"前文（段落 0-{prefix_end}）"
            elif prev_anchor_title:
                gap_label = f"{prev_anchor_title}（续）"
            else:
                gap_label = f"段落 {gap_start}-{prefix_end}"
            added.append(make_section(gap_start, prefix_end, gap_label))
        for idx, (anchor_seg, title) in enumerate(anchors):
            sec_end = (
                anchors[idx + 1][0] - 1
                if idx + 1 < len(anchors)
                else gap_end
            )
            added.append(make_section(anchor_seg, sec_end, title))
        return added, True

    span = gap_end - gap_start + 1
    chunk_count = max(1, min(12, (span + 249) // 250))
    chunk_count = min(chunk_count, span)
    for idx in range(chunk_count):
        c_start = gap_start + (idx * span) // chunk_count
        c_end = gap_start + ((idx + 1) * span) // chunk_count - 1
        added.append(
            make_section(
                c_start,
                c_end,
                f"自动分区 {idx + 1}（段落 {c_start}-{c_end}）",
            )
        )
    return added, False


def ensure_full_document_sections(
    profile: models.DocumentProfile,
    paragraphs: List[str],
    outline: Optional[List[Dict[str, Any]]] = None,
) -> Tuple[models.DocumentProfile, List[str]]:
    """长文档 sections 全书覆盖兜底（#795 Slice 1）。

    当文档 ``len(paragraphs) >= 100`` 且模型返回的 ``sections`` 存在以下任一退化时：
    - 最远未覆盖到末尾附近（``max_end < int(0.85 * (n - 1))``）；
    - 总覆盖段数不足一半（``covered_count < int(0.5 * n)``，例如首尾有但中间 95% 全空）；
    - 存在单段大面积未覆盖空缺（``>= max(100, int(0.2 * n))`` 段）；

    保留并去重叠规范模型已有有效 sections，为每个未覆盖区间 ``[gap_start, gap_end]``
    基于章节骨架（或无章节标题时的均匀区块）补齐连续、无重叠、合法的兜底 sections，
    按 ``(start_segment, end_segment)`` 排序返回，并附带清晰告警说明。
    """
    if not isinstance(profile, dict) or not paragraphs:
        return profile, []
    n = len(paragraphs)
    if n < MIN_PARAS_FOR_COVERAGE_GUARD:
        return profile, []

    last_idx = n - 1
    raw_valid: List[Dict[str, Any]] = []
    for sec in profile.get("sections") or []:
        if not isinstance(sec, dict):
            continue
        try:
            start = int(sec.get("start_segment"))
            end = int(sec.get("end_segment"))
        except (TypeError, ValueError):
            continue
        if start < 0 or end < start or start > last_idx:
            continue
        clamped_end = min(end, last_idx)
        entry = dict(sec)
        entry["start_segment"] = start
        entry["end_segment"] = clamped_end
        raw_valid.append(entry)

    # 排序并消解模型可能返回的区间重叠，保证覆盖统计与后续补齐严格无重叠。
    raw_valid.sort(key=lambda item: (item["start_segment"], -item["end_segment"]))
    clean_existing: List[Dict[str, Any]] = []
    cursor = -1
    for entry in raw_valid:
        start = entry["start_segment"]
        end = entry["end_segment"]
        if end <= cursor:
            continue
        if start <= cursor:
            entry = dict(entry)
            entry["start_segment"] = cursor + 1
        clean_existing.append(entry)
        cursor = end

    covered_count = sum(
        sec["end_segment"] - sec["start_segment"] + 1 for sec in clean_existing
    )
    max_end = clean_existing[-1]["end_segment"] if clean_existing else -1

    gaps: List[Tuple[int, int]] = []
    pos = 0
    for sec in clean_existing:
        if sec["start_segment"] > pos:
            gaps.append((pos, sec["start_segment"] - 1))
        pos = sec["end_segment"] + 1
    if pos <= last_idx:
        gaps.append((pos, last_idx))

    min_tail = int(COVERAGE_TAIL_RATIO * last_idx)
    min_covered = int(COVERAGE_MIN_RATIO * n)
    largest_gap = max((g_end - g_start + 1 for g_start, g_end in gaps), default=0)
    large_gap_threshold = max(MIN_PARAS_FOR_COVERAGE_GUARD, int(0.2 * n))
    needs_fallback = (
        max_end < min_tail
        or covered_count < min_covered
        or largest_gap >= large_gap_threshold
    )
    if not needs_fallback or not gaps:
        return profile, []

    resolved_outline = extract_chapter_outline(paragraphs) if outline is None else outline
    normalized_outline: List[Tuple[int, str]] = []
    seen_segs = set()
    for item in resolved_outline or []:
        if not isinstance(item, dict):
            continue
        try:
            seg = int(item.get("segment"))
        except (TypeError, ValueError):
            continue
        if seg < 0 or seg > last_idx or seg in seen_segs:
            continue
        title = str(item.get("title") or "").strip()[:120]
        if not title:
            continue
        seen_segs.add(seg)
        normalized_outline.append((seg, title))
    normalized_outline.sort(key=lambda item: item[0])

    used_ids = {
        str(sec.get("section_id") or sec.get("id") or "")
        for sec in clean_existing
    }
    profile_domain = str(profile.get("domain") or "").strip()
    profile_style = str(profile.get("register") or profile.get("genre") or "").strip()
    seq = 1

    def _next_id() -> str:
        nonlocal seq
        while True:
            candidate = f"auto-sec-{seq}"
            seq += 1
            if candidate not in used_ids:
                used_ids.add(candidate)
                return candidate

    def _make_section(seg_start: int, seg_end: int, label: str) -> Dict[str, Any]:
        sec_id = _next_id()
        clean_label = label.strip() or f"段落 {seg_start}-{seg_end}"
        return {
            "section_id": sec_id,
            "id": sec_id,
            "label": clean_label,
            "topic": clean_label,
            "domain": profile_domain,
            "style": profile_style,
            "start_segment": seg_start,
            "end_segment": seg_end,
            "inferred_from": "deterministic_outline",
        }

    added: List[Dict[str, Any]] = []
    used_outline_any = False
    used_uniform_any = False
    for gap_start, gap_end in gaps:
        gap_sections, used_outline = _fill_uncovered_range(
            gap_start, gap_end, normalized_outline, _make_section
        )
        added.extend(gap_sections)
        if used_outline:
            used_outline_any = True
        else:
            used_uniform_any = True

    merged = clean_existing + added
    merged.sort(key=lambda item: (item["start_segment"], item["end_segment"]))
    updated = dict(profile)
    updated["sections"] = merged

    gap_desc = "、".join(f"{g_start}-{g_end}" for g_start, g_end in gaps)
    if used_outline_any and used_uniform_any:
        source_desc = "章节骨架与均匀分区"
    elif used_outline_any:
        source_desc = "章节骨架"
    else:
        source_desc = "均匀分区"

    if not clean_existing:
        warning = (
            f"文档画像结构兜底：模型未返回有效分节（共 {n} 段），"
            f"已基于{source_desc}为段落 {gap_desc} 补齐 {len(added)} 个章节区间。"
        )
    elif max_end < min_tail:
        warning = (
            f"文档画像结构兜底：模型仅覆盖 {covered_count}/{n} 段（最远至第 {max_end} 段），"
            f"已基于{source_desc}为段落 {gap_desc} 补齐 {len(added)} 个章节区间。"
        )
    else:
        warning = (
            f"文档画像结构兜底：模型分节存在大段空缺（仅覆盖 {covered_count}/{n} 段），"
            f"已基于{source_desc}为段落 {gap_desc} 补齐 {len(added)} 个章节区间。"
        )
    return updated, [warning]


def _parse_profile_json(text: str) -> Optional[Dict[str, Any]]:
    """宽容解析画像 JSON：剥离 Markdown 代码块与前后解释文字。"""
    if not isinstance(text, str) or not text.strip():
        return None
    candidate = text.strip()
    candidate = re.sub(r"^```(?:json)?\s*", "", candidate, flags=re.DOTALL)
    candidate = re.sub(r"\s*```$", "", candidate, flags=re.DOTALL).strip()
    try:
        obj = json.loads(candidate)
        if isinstance(obj, dict):
            return obj
    except Exception:
        pass
    decoder = json.JSONDecoder()
    for m in re.finditer(r"\{", candidate):
        try:
            obj, _ = decoder.raw_decode(candidate[m.start():])
        except Exception:
            continue
        if isinstance(obj, dict):
            return obj
    return None


def _profile_system_prompt(target_lang: str = "") -> str:
    lang_hint = f"（目标语言：{target_lang}）" if target_lang else ""
    topic_rule = "" if not target_lang or script_leak.is_chinese_target(target_lang) else (
        "\n4. sections 的 topic 用原文语言书写，人名、地名照原文，不要译成中文。")
    return (
        "你是一位严谨的文本分析专家。请对用户提供的文档样本做【文档画像】"
        f"{lang_hint}，输出结构化 JSON，字段如下：\n"
        '{"domain": "学科领域（如 生物学/历史学/计算机科学）",\n'
        ' "subdomain": "细分领域",\n'
        ' "genre": "文本类型（如 学术专著/回忆录/教材/论文）",\n'
        ' "audience": "目标读者",\n'
        ' "register": "语域（如 正式书面语/半正式/口语化）",\n'
        ' "style_constraints": "文体与风格约束（翻译时需要遵守的要点）",\n'
        ' "confidence": 0.0-1.0 之间的置信度数字,\n'
        ' "sections": [{"section_id": "唯一ID", "start_segment": 起始段序号, '
        '"end_segment": 结束段序号, "topic": "主题", "domain": "领域", '
        '"style": "文体"}]}\n'
        "要求：\n"
        "1. 只依据样本中的真实文本，不要臆造；不确定的字段留空字符串，"
        "不要编造具体名词。\n"
        "2. sections 可选：如果能从全书结构概览、章节骨架或样本中可靠看出分节则给出，"
        "start_segment/end_segment 必须是合法的段落序号（从 0 开始，不重叠）；"
        "当样本顶部给出了【全书结构概览】与章节骨架时，sections 应覆盖全书主要区间"
        "（直到末段 N-1），不得只输出开篇几段；确实看不出分节时返回空数组 []。\n"
        "3. 严格输出合法 JSON 对象，不要包含任何解释文字。"
        f"{topic_rule}"
    )


def profile_document(
    paragraphs: List[str],
    provider: str,
    api_key: str,
    model: str,
    target_lang: str = "",
    call_llm: Optional[Callable] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
) -> Tuple[Optional[models.DocumentProfile], List[str]]:
    """生成文档画像。返回 (profile, warnings)。

    失败/校验不过时返回 (None, [warning...])，由调用方决定降级策略；
    绝不返回伪造的“成功”画像。
    """
    warnings: List[str] = []
    samples = distributed_sample(paragraphs)
    if not samples:
        return None, ["文档画像失败：无文本样本"]

    outline = extract_chapter_outline(paragraphs)
    overview_header = _format_structure_overview(len(paragraphs), outline)
    # 拼样本时明确标注窗口与段落区间，便于模型给出可校验的 section 边界
    sample_body = "\n\n".join(
        f"【样本 {w['window'] + 1}，段落 {w['start_segment']}-{w['end_segment']}】\n{w['text']}"
        for w in samples
    )
    sample_text = f"{overview_header}\n\n{sample_body}" if overview_header else sample_body
    sys_prompt = _profile_system_prompt(target_lang)
    if call_llm is None:
        import core
        call_llm = core.call_llm

    # 限流走全进程共享的 provider 闸门。这条路径以前是自己 `sleep(10)`，
    # 那是同一限流问题的第二套实现：它既不知道正文翻译刚刚被限流，
    # 也不会把自己的限流告诉别人，于是同一个 provider 被反复同时冲击。
    controller = _get_request_controller(provider, model)

    last_err = "模型未返回内容"
    request_text = sample_text
    for _attempt in range(3):
        try:
            controller.acquire(cancel_check)
            res = call_llm(provider, api_key, model, sys_prompt, request_text, temperature=0.1)
            controller.note_success()
            raw = _parse_profile_json(res)
            if raw is None:
                last_err = "返回内容不是合法 JSON 对象"
                request_text = sample_text + "\n\n上次输出不是合法 JSON 对象。请重新分析样本，只输出完整 JSON 对象，不要解释。"
                continue
            profile = models.normalize_document_profile(raw)
            problems = models.validate_document_profile(profile)
            if problems and not profile.get("domain"):
                # 关键字段缺失视为画像失败（不静默伪造）
                last_err = "画像缺少关键字段：" + "；".join(problems)
                request_text = sample_text + "\n\n上次画像校验失败：" + last_err + "。请根据样本重新输出完整 JSON 对象。"
                continue
            profile, coverage_warnings = ensure_full_document_sections(
                profile, paragraphs, outline=outline
            )
            # #867: deterministic metalinguistic candidates are attached for
            # review, but stay disabled until the user confirms them.
            from folith import metalinguistic as _meta
            profile["metalinguistic"] = _meta.candidates_for_paragraphs(paragraphs)
            profile["metalinguistic_protection"] = False
            for p in problems:
                warnings.append(f"文档画像提示：{p}")
            warnings.extend(coverage_warnings)
            return profile, warnings
        except Exception as e:
            from .workflow_errors import raise_if_fatal
            raise_if_fatal(e)
            raw_error = str(e)
            if "任务已请求取消" in raw_error or "请求取消" in raw_error:
                raise RuntimeError("任务已请求取消") from e
            provider_status = {"status": "unknown"}
            try:
                from folith.engine.llm_provider import (
                    persisted_auxiliary_failure, provider_error_status)
                provider_status = provider_error_status(e)
                # 未分类的远端回包不再把原文写进画像警告。限流/额度仍用分类文案。
                last_err = persisted_auxiliary_failure(
                    e, api_key=api_key, stage="document_profile")
            except Exception:  # pragma: no cover - defensive import fallback
                last_err = f"诊断未能生成（{type(e).__name__}）"
            if provider_status.get("status") == "quota_exhausted":
                # 额度用尽不是限流：等多久都不会恢复，再试只会把同一份额度再撞一次，
                # 还把失败推迟到更晚（#49 的真实原因就是这个）。直接如实降级。
                break
            if (provider_status.get("status") == "rate_limited"
                    or "429" in raw_error or "RESOURCE_EXHAUSTED" in raw_error
                    or "rate limit" in raw_error.lower()):
                controller.note_rate_limited()
                continue
            break
    warnings.append(f"文档画像失败（{last_err[:160]}），已跳过；可在 UI 中人工填写。")
    return None, warnings
