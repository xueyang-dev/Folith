"""Translation quality helpers: prompts, temperature, neighbor context, QA.

Centralises the 0.8.4 translation-quality upgrades outside ``core.py`` so the
core stays within its line budget and each rule can be unit-tested directly.
"""
from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from folith import style_profile as _style_profile

#: Arabic-Indic (U+0660-U+0669) and Extended Arabic-Indic (U+06F0-U+06F9) digits.
_ARABIC_INDIC_DIGIT_RE = re.compile(r"[\u0660-\u0669\u06F0-\u06F9]")
_ARABIC_SCRIPT_TARGETS = frozenset({"arabic", "العربية", "阿拉伯语", "persian", "farsi", "urdu"})

_CJK_TARGETS = frozenset({
    "简体中文", "繁体中文", "繁體中文", "中文", "chinese", "zh", "zh-cn", "zh-tw",
    "日本語", "日语", "japanese", "ja", "한국어", "韩语", "korean", "ko",
})

#: Source-side dialogue quote openers and closers.  ``„…“`` (German),
#: ``‚…‘``, ``‹…›`` and curly single quotes are common conventions too.
_OPEN_QUOTES = ('"', "“", "‘", "„", "‚", "«", "‹", "「", "『")
_QUOTE_PAIRS = {
    '"': '"', "“": "”", "‘": "’", "„": "“", "‚": "‘",
    "«": "»", "‹": "›", "「": "」", "『": "』",
}
#: Any mark a target language may open or close speech with. Conventions differ
#: (German „…“, Danish »…«, British ‘…’), so a target is not judged by the
#: source's mark shapes. ``’`` is left out: it doubles as an apostrophe.
_TARGET_QUOTES = ('"', "“", "”", "„", "«", "»", "‹", "›", "‘", "‚", "「", "」", "『", "』")
_TARGET_QUOTE_RE = re.compile("[" + re.escape("".join(_TARGET_QUOTES)) + "]")
#: Languages such as Spanish, French and Russian mark dialogue with a dash.
_DIALOGUE_DASHES = ("—", "–", "―")
_DIALOGUE_DASH_RE = re.compile(
    r"^\s*(?:[" + re.escape("".join(_DIALOGUE_DASHES)) + r"]|--)")
#: Short function words that stay lowercase inside Title Case titles.
_TITLE_MINOR_WORDS = frozenset(
    "a an and as at but by for from in into nor of on or over the to via vs with "
    "de del der des die du et la le les van von".split())

#: Neighbour window around a translation batch (#649).
#:
#: Two segments is the *floor*: under sentence segmentation or dialogue-heavy
#: prose a ±2 window can be a handful of words ("No." / "Wait."), which drops the
#: speaker, the referent and the scene tone from the prompt.  Short lines
#: therefore pull in up to ``MAX_ITEMS`` neighbours until ``TARGET_CHARS`` is
#: reached; a long paragraph reaches the budget with the first one or two and
#: stops at ``MIN_ITEMS``, so prompt size stays bounded either way.
#:
#: Tasks pinned to the 0.8.4 policy do not widen: their next batch must render
#: the same prompt it always would (CX-49 / CX-54), so ``core.translate_stage``
#: passes ``max_items=2`` for them.
PREV_CONTEXT_MIN_ITEMS = 2
PREV_CONTEXT_MAX_ITEMS = 6
PREV_CONTEXT_TARGET_CHARS = 700
NEXT_CONTEXT_MIN_ITEMS = 2
NEXT_CONTEXT_MAX_ITEMS = 4
NEXT_CONTEXT_TARGET_CHARS = 350
RECENT_TARGET_CONTEXT_COUNT = 3

#: The 0.8.4 translator request policy, kept for tasks that were already
#: translating when the new prompt landed: their next batch must not change prompt
#: or sampling temperature behind the user's back (CX-49).  New tasks and tasks
#: that had not started use the adaptive policy below.
LEGACY_TRANSLATION_TEMPERATURE = 0.3


def _needs_arabic_digit_rule(source_text: str, target_lang: str) -> bool:
    # Unknown source: state the rule rather than silently drop it.
    if not source_text or _ARABIC_INDIC_DIGIT_RE.search(source_text):
        return True
    return str(target_lang or "").strip().casefold() in _ARABIC_SCRIPT_TARGETS


def build_translator_system(
    glossary_text: str,
    style_rules: str,
    target_lang: str,
    *,
    source_text: str = "",
    response_format_mode: str = "array",
    source_lang: str = "",
) -> str:
    """Build a focused, non-contradictory system prompt for batch translation.

    Keeps the ``专业翻译人员`` role marker relied on by runtime/test doubles,
    omits internal architecture jargon and irrelevant niche rules (e.g.
    Arabic-Indic digit conversion when no Arabic digits are present), and
    explicitly guards quotation marks and natural target-language flow.
    """
    lines = [
        f"你是一位专业翻译人员，请将用户提供的段落翻译成{target_lang}。",
        "忠实传达原文含义、语气与体裁，译文须自然流畅，避免逐词直译和生硬翻译腔；"
        "译文与输入段落一一对应并保持顺序。",
        "专有名词、人名、地名、机构名与作品名须遵循已提供的术语表、实体提示和前文既定译法；"
        "无既定译法时结合文体选择自然、连贯的表达并在后文保持一致，仅对明确要求保留原文的词条原样保留。",
        "人工锁定实体/术语优先于审校、TM 和生成式建议；生成式实体提示不得覆盖锁定术语。",
        "URL、邮箱、DOI 及代码/机器标识符逐字符保持不变；引用标注（如 [12]）、数字与日期数值保持不变。"
        "原文段落开头或结尾的对话引号须在译文中对应保留，不要无故省略。",
    ]
    if re.search(r"\b(?:und|oder|nicht|Millionen|Milliarden|Prozent)\b", source_text):
        lines.append("德语中并列的男女职业称谓按目标语习惯合称，避免重复。保留刻意拼错的词和双关的原词并说明含义。"
                     "核对被动句的施受关系和时态。译成中文时小数逗号改为小数点，Millionen 为百万，Milliarden 为十亿。")
    if re.search(r"\b(?:Bruder|Schwester|Brüder|Schwestern)\b", source_text):
        lines.append("亲属称谓未交代长幼时用中性表达，不要自行推断年龄顺序。")
    if re.search(r"\b(?:Signatur|Archiv|Bestand|Literaturverzeichnis)\b", source_text):
        lines.append("结合档案、馆藏或书目语境判断多义词，区分馆藏编号和签名、参考文献和文学作品。")
    if _needs_arabic_digit_rule(source_text, target_lang):
        lines.append(
            "原文的阿拉伯-印度数字（如 ١٢٣、۴۵）在中文、英文等译文中改写为 123、45，"
            "脚注标号 (١) 写作 (1)、引用标注 [٣] 写作 [3]；目标语言本身使用此类数字时保持原样。"
        )
    if "⟦" in str(source_text or ""):
        from folith.epub_emphasis import (
            EMPHASIS_SYSTEM_RULE,
            NOTEREF_SYSTEM_RULE,
            has_emphasis_markers,
            has_noteref_markers,
        )
        if has_emphasis_markers(source_text):
            lines.append(EMPHASIS_SYSTEM_RULE)
        if has_noteref_markers(source_text):
            lines.append(NOTEREF_SYSTEM_RULE)
    if source_lang:
        style_rules = _style_profile.apply_literary_zh_rules(
            style_rules, target_lang=target_lang, source_lang=source_lang)
    style_before, style_after = _style_profile.split_literary_zh_block(style_rules)
    if str(glossary_text or "").strip():
        lines.append(str(glossary_text).strip())
    if style_before:
        lines.append(style_before)
    output_rule = (
        "不要输出分析过程，请严格按响应 JSON Schema 输出合法的 JSON 对象"
        "（translations 数组与待翻译【条目】一一对应且等长，index 从 0 开始递增对应【条目 1】…【条目 N】），"
        "不要包含任何解释文字。"
        if response_format_mode == "json_schema"
        else "不要输出分析过程，请严格输出合法的 JSON 字符串数组，不要包含任何解释文字。"
    )
    lines.extend([
        "注意结合前后文把握指代关系（他/她/它/他们/她们）、说话人口吻与习语隐喻；"
        "输入段落前的序号仅用于对齐（【条目 N】等控制标签仅作定位，不要写入译文），原文本身的编号和数字须保留"
        "（包括段首注号如 1 Author、列表号、年份、页码和章节号）；"
        "原文没有编号的段落不要新增编号或列表标记（如 1.、[1]、(a)、•）；"
        "书目、注释与索引片段须严格逐条对应翻译，禁止合并相邻条目或将前文/邻段内容复制到短片段或纯数字段中。",
        output_rule,
    ])
    if style_after:
        lines.extend(["", style_after])
    return "\n".join(lines)


def translation_temperature(
    style_rules: str = "",
    document_profile: Optional[Dict[str, Any]] = None,
) -> float:
    """Choose sampling temperature by document genre / style rules.

    Literary and publicity prose benefit from slightly warmer phrasing (0.5);
    legal and technical documents stay conservative (0.2); everything else
    keeps 0.3.
    """
    profile_id = _style_profile.infer_style_profile_id(document_profile)
    rules = str(style_rules or "")
    if profile_id in ("literary", "publicity") or any(
        k in rules for k in ("文学", "叙事语气", "人物口吻", "感染力", "适度本地化")
    ):
        return 0.5
    if profile_id in ("legal", "technical") or any(
        k in rules for k in ("法条与条款", "条款结构", "代码、命令与路径")
    ):
        return 0.2
    return 0.3


def select_neighbor_source_context(
    paras: Sequence[str],
    start_index: int,
    end_index: int,
    *,
    direction: str,
    min_items: Optional[int] = None,
    max_items: Optional[int] = None,
    target_chars: Optional[int] = None,
    blocked: Iterable[int] = (),
) -> List[str]:
    """Select preceding or following source segments using a character budget.

    Short dialogue or hard-wrapped lines (e.g. ``"No."`` / ``"Wait."``) pull up
    to ``max_items`` neighbors until ``target_chars`` is reached, while long
    paragraphs stop at ``min_items`` so prompt size stays bounded.
    """
    blocked_set = set(blocked or ())
    total = len(paras)
    if direction == "prev":
        min_n = PREV_CONTEXT_MIN_ITEMS if min_items is None else int(min_items)
        max_n = PREV_CONTEXT_MAX_ITEMS if max_items is None else int(max_items)
        budget = PREV_CONTEXT_TARGET_CHARS if target_chars is None else int(target_chars)
        collected: List[Tuple[int, str]] = []
        chars = 0
        idx = min(start_index, total) - 1
        while idx >= 0 and len(collected) < max_n:
            if idx not in blocked_set:
                text = str(paras[idx] or "")
                collected.append((idx, text))
                chars += len(text)
                if len(collected) >= min_n and chars >= budget:
                    break
            idx -= 1
        collected.reverse()
        return [text for _, text in collected]

    min_n = NEXT_CONTEXT_MIN_ITEMS if min_items is None else int(min_items)
    max_n = NEXT_CONTEXT_MAX_ITEMS if max_items is None else int(max_items)
    budget = NEXT_CONTEXT_TARGET_CHARS if target_chars is None else int(target_chars)
    collected = []
    chars = 0
    idx = max(0, end_index)
    while idx < total and len(collected) < max_n:
        if idx not in blocked_set:
            text = str(paras[idx] or "")
            collected.append((idx, text))
            chars += len(text)
            if len(collected) >= min_n and chars >= budget:
                break
        idx += 1
    return [text for _, text in collected]


def format_repair_context(
    context_packet: Optional[Dict[str, Any]] = None,
    ctx_prev: Optional[Sequence[str]] = None,
    ctx_next: Optional[Sequence[str]] = None,
) -> str:
    """Render concise surrounding context so repair_batch never rewrites blind."""
    parts: List[str] = []
    if isinstance(context_packet, dict):
        prev_src = context_packet.get("previous_source_context") or []
        prev_tgt = context_packet.get("previous_accepted_target_context") or []
        next_src = context_packet.get("next_source_context") or []
        entities = context_packet.get("entity_hints") or []
        if prev_src:
            parts.append("【前文原文】：\n" + "\n".join(f"- {s}" for s in prev_src[-3:]))
        if prev_tgt:
            lines = [
                f"- {item.get('source', '')} => {item.get('target', '')}"
                for item in prev_tgt[-3:]
                if isinstance(item, dict) and item.get("target")
            ]
            if lines:
                parts.append("【前文译文参考】：\n" + "\n".join(lines))
        if next_src:
            parts.append("【后文原文】：\n" + "\n".join(f"- {s}" for s in next_src[:2]))
        if entities:
            el = [
                f"- {e.get('source_form')} -> {e.get('preferred_target')}"
                for e in entities[:8]
                if isinstance(e, dict) and e.get("source_form") and e.get("preferred_target")
            ]
            if el:
                parts.append("【专名连续性提示】：\n" + "\n".join(el))
    else:
        if ctx_prev:
            parts.append("【前文原文】：\n" + "\n".join(f"- {s}" for s in list(ctx_prev)[-3:]))
        if ctx_next:
            parts.append("【后文原文】：\n" + "\n".join(f"- {s}" for s in list(ctx_next)[:2]))
    return ("\n\n".join(parts) + "\n\n") if parts else ""


def _is_cjk_target(target_lang: str) -> bool:
    return str(target_lang or "").strip().casefold() in _CJK_TARGETS


def _leading_quote_char(text: str) -> str:
    if not text:
        return ""
    char = text[0]
    if char in _OPEN_QUOTES:
        return char
    if char == "'" and "'" in text[1:]:
        return char
    return ""


def _trailing_quote_char(text: str) -> str:
    if not text:
        return ""
    char = text[-1]
    if char in ('"', "”", "»", "›", "」", "』"):
        return char
    if char == "’" and ("‘" in text[:-1] or "‚" in text[:-1]):
        return char
    if char == "“" and "„" in text[:-1]:
        return char
    if char == "'" and "'" in text[:-1]:
        return char
    return ""


def _starts_dialogue_dash(text: str) -> bool:
    return bool(_DIALOGUE_DASH_RE.match(str(text or "")))


def _has_target_dialogue_marker(text: str) -> bool:
    value = str(text or "").strip()
    if not value:
        return False
    return bool(_DIALOGUE_DASH_RE.match(value)
                or _TARGET_QUOTE_RE.search(value))


def check_quote_preservation(
    src: str,
    tgt: str,
    target_lang: str,
    segment_index: int,
) -> List[Dict[str, Any]]:
    """Detect dropped leading/trailing quotation marks against the source (#630).

    Report-only: ``informational`` severity keeps it out of the automatic repair
    pass, because quote conventions vary and placement depends on the sentence.
    """
    src_s = str(src or "").strip()
    tgt_s = str(tgt or "").strip()
    if not src_s or not tgt_s:
        return []

    from folith.engine.glossary_checks import _deterministic_finding

    if _has_target_dialogue_marker(tgt_s):
        return []
    missing: List[str] = []
    if _leading_quote_char(src_s):
        missing.append("开头引号")
    if _trailing_quote_char(src_s):
        missing.append("结尾引号")
    if _starts_dialogue_dash(src_s):
        missing.append("对话破折号")
    if not missing:
        return []

    label = "与".join(missing)
    return [_deterministic_finding(
        segment_index, "informational", "format_integrity",
        f"译文可能遗漏原文的{label}",
        f"原文在段首/段尾包含对话引号，但当前译文中未出现对应的{label}。",
        "核对对话边界，按目标语言标点规范补回缺失的引号。",
        source_span=src_s[:1] if missing[0] in ("开头引号", "对话破折号")
        else src_s[-1:],
        target_span="",
        reason=f"原文包含{label}但译文缺失",
        kind="quote_missing",
    )]


def _segment_aligned_lines(source: Any, target: Any) -> List[Tuple[str, str]]:
    """Pair source/target lines when line breaks agree, else judge as one line."""
    src_lines = [line.strip() for line in str(source or "").splitlines()
                 if line.strip()]
    tgt_lines = [line.strip() for line in str(target or "").splitlines()
                 if line.strip()]
    if src_lines and len(src_lines) == len(tgt_lines):
        return list(zip(src_lines, tgt_lines))
    return [(str(source or "").strip(), str(target or "").strip())]


def check_dialogue_quote_sequence(
    sources: Sequence[Any],
    targets: Sequence[Any],
    target_lang: str = "",
) -> List[Dict[str, Any]]:
    """Flag vanished dialogue marks in a sequence of spoken lines.

    ``check_quote_preservation`` still handles an isolated quoted segment as an
    informational note.  A dialogue sequence whose marks vanish from some
    lines is actionable so the deterministic repair pass can restore them.
    Speech spanning several segments (opening mark only in the first, closing
    mark only in the last) is a correct shape and is not reported.
    """
    from folith.engine.glossary_checks import _deterministic_finding

    units: List[Dict[str, Any]] = []
    for segment_index, (raw_src, raw_tgt) in enumerate(zip(sources, targets)):
        for src_line, tgt_line in _segment_aligned_lines(raw_src, raw_tgt):
            if not src_line and not tgt_line:
                continue
            units.append({
                "segment_index": segment_index,
                "source": src_line,
                "target": tgt_line,
                "dialogue": False,
                "needs_marker": False,
                "label": "",
            })

    open_closer = ""
    for unit in units:
        src = unit["source"]
        leading = _leading_quote_char(src)
        trailing = _trailing_quote_char(src)
        dash = _starts_dialogue_dash(src)
        role = ""
        if open_closer:
            unit["dialogue"] = True
            if open_closer in src or (open_closer == '"' and '"' in src):
                open_closer = ""
                role = "continuation_close"
                unit["needs_marker"] = True
                unit["label"] = "结尾引号"
            else:
                role = "continuation"
        elif leading:
            unit["dialogue"] = True
            closer = _QUOTE_PAIRS.get(leading, "")
            if closer and closer in src[1:]:
                role = "complete"
            else:
                open_closer = closer
                role = "open"
            unit["needs_marker"] = True
            unit["label"] = "开头引号"
        elif dash:
            unit["dialogue"] = True
            role = "dash"
            unit["needs_marker"] = True
            unit["label"] = "对话破折号"
        elif trailing:
            # A closing mark starting in an earlier batch/segment (or a
            # single-line closing boundary) still needs its target mark.
            unit["dialogue"] = True
            role = "close"
            unit["needs_marker"] = True
            unit["label"] = "结尾引号"
        unit["role"] = role

    # A run of at least two adjacent spoken lines is a dialogue sequence; one
    # isolated quoted segment keeps the existing informational-only handling.
    runs: List[List[Dict[str, Any]]] = []
    current: List[Dict[str, Any]] = []
    for unit in units:
        if unit["dialogue"]:
            current.append(unit)
        else:
            if len(current) >= 2:
                runs.append(current)
            current = []
    if len(current) >= 2:
        runs.append(current)

    missing_by_segment: Dict[int, Dict[str, Any]] = {}
    for run in runs:
        for unit in run:
            if not unit["needs_marker"]:
                continue
            if _has_target_dialogue_marker(unit["target"]):
                continue
            index = unit["segment_index"]
            bucket = missing_by_segment.setdefault(
                index, {"labels": [], "source": unit["source"]})
            if unit["label"] not in bucket["labels"]:
                bucket["labels"].append(unit["label"])

    findings: List[Dict[str, Any]] = []
    for index in sorted(missing_by_segment):
        entries = missing_by_segment[index]
        label = "与".join(entries["labels"])
        findings.append(_deterministic_finding(
            index, "actionable", "format_integrity",
            f"译文可能遗漏原文的{label}",
            f"连续对话中原文带有{label}，但当前译文的对应行未保留任何对话引号或破折号。",
            "核对对话边界，按目标语言标点规范补回缺失的引号或对话破折号。",
            source_span=entries["source"][:120],
            target_span="",
            reason=f"连续对话中原文包含{label}但译文缺失",
            kind="quote_missing",
        ))
    return findings


_LATIN_WORD_RE = re.compile(r"[A-Za-z][A-Za-z'’-]{1,}")


def check_partial_copy_through(
    src: str,
    tgt: str,
    target_lang: str,
    segment_index: int,
    *,
    preserve_re: Optional[re.Pattern] = None,
) -> List[Dict[str, Any]]:
    """Detect substantial verbatim untranslated source clauses in CJK targets (#572).

    Targets partial leaks where the model translated part of a segment and
    copied a whole English/Latin phrase (>= 6 consecutive source words, or
    >= 5 words covering >= 40% of source words) verbatim into a CJK target.

    Title Case runs (cited book titles, organisation names) are skipped. The
    finding is ``informational`` so a kept quotation or sentence-case reference
    title is never rewritten automatically.
    """
    if not _is_cjk_target(target_lang):
        return []
    src_s = str(src or "").strip()
    tgt_s = str(tgt or "").strip()
    if not src_s or not tgt_s or src_s == tgt_s:
        return []

    src_clean = preserve_re.sub(" ", src_s) if preserve_re is not None else src_s
    tgt_clean = preserve_re.sub(" ", tgt_s) if preserve_re is not None else tgt_s

    src_words = [w.casefold() for w in _LATIN_WORD_RE.findall(src_clean)]
    if len(src_words) < 5:
        return []

    # Find longest contiguous run of source words copied verbatim into target.
    tgt_tokens = _LATIN_WORD_RE.findall(tgt_clean)
    if len(tgt_tokens) < 5:
        return []

    src_seq = " ".join(src_words)
    best_run: List[str] = []
    cur_run: List[str] = []
    for tok in tgt_tokens:
        candidate = cur_run + [tok]
        if " ".join(w.casefold() for w in candidate) in src_seq:
            cur_run = candidate
            if len(cur_run) > len(best_run):
                best_run = list(cur_run)
        else:
            # Slide window from previous token if possible.
            cur_run = [tok] if tok.casefold() in src_words else []

    prose_words = [w for w in best_run
                   if w[0].islower() and w.casefold() not in _TITLE_MINOR_WORDS]
    if len(prose_words) >= 2 and (len(best_run) >= 6 or (
        len(best_run) >= 5 and len(best_run) / len(src_words) >= 0.4
    )):
        from folith.engine.glossary_checks import _deterministic_finding
        snippet = " ".join(best_run)
        return [_deterministic_finding(
            segment_index, "informational", "translation_completion",
            "译文包含大段未翻译的原文片段",
            f"译文中原样保留了连续 {len(best_run)} 个源语词（「{snippet[:80]}」），疑似部分漏译或抄写原文。",
            "将未翻译的源语片段译为目标语言；若确属需保留的专名或引文，请确认后放行。",
            source_span=snippet[:120],
            target_span=snippet[:120],
            reason=f"译文疑似部分原样抄写原文（连续 {len(best_run)} 词）",
            kind="partial_copy_through",
            detected_text=snippet[:120],
        )]
    return []


def check_preserved_tokens(
    src: str,
    tgt: str,
    target_lang: str,
    segment_index: int,
    *,
    source_links: Optional[Any] = None,
) -> List[Dict[str, Any]]:
    """Report preserved tokens (placeholders, URLs, emails, DOIs, citations) lost in *tgt*.

    ``source_links`` is the extraction report's source-link metadata (EPUB
    ``<a href>``).  When present, URL checks compare against the real
    destination instead of the visible text; neither string is rewritten.
    """
    from folith.engine import link_integrity as _link_integrity
    from folith.engine._link import core as _c
    from folith.engine.glossary_checks import _deterministic_finding

    findings: List[Dict[str, Any]] = []
    preserved_tokens = _c.extract_preserved_tokens(src)
    if _link_integrity.is_bare_url(src):
        # A whole segment that is only a domain/URL is a machine identifier.
        # #860: allow it to stay as-is, but keep a changed link visible.
        preserved_tokens.setdefault(src.strip(), "url")
    for token, kind in preserved_tokens.items():
        if kind == "url":
            # With real href metadata, compare against the destination the EPUB
            # actually points at; otherwise ignore soft line-break characters.
            hrefs = _link_integrity.hrefs_for_token(token, source_links, src)
            if hrefs:
                if any(_link_integrity.url_kept(href, tgt) for href in hrefs):
                    continue
            elif _link_integrity.url_kept(token, tgt):
                continue
        elif token in tgt:
            continue
        # A citation [٣] that a Chinese / English translation writes as [3]
        # is kept; identifiers must match character for character.
        elif kind not in _c._VERBATIM_PRESERVE_KINDS and _c._numerals.fold_digits(
                token, target_lang) in _c._numerals.fold_digits(tgt, target_lang):
            continue
        severity = _c.PRESERVE_SEVERITY.get(kind, "actionable")
        findings.append(_deterministic_finding(
            segment_index, severity, "format_integrity",
            f"译文遗漏必须保留的{kind}「{token}」",
            f"原文包含必须保留的 {kind}「{token}」，但当前译文中找不到该内容。",
            "补回该保留项后重新检查占位符、链接或引用格式，确认其余译文未被破坏。",
            source_span=token, target_span="",
            reason=f"保留项 {kind}「{token}」在译文中丢失", kind=kind))
    return findings


def check_source_residuals(
    src: str,
    tgt: str,
    target_lang: str,
    segment_index: int,
    document_profile: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Wrap ``find_residuals`` matches as deterministic findings."""
    from folith.engine._link import core as _c
    from folith.engine.glossary_checks import _deterministic_finding

    findings: List[Dict[str, Any]] = []
    for residual, sev in _c.find_residuals(
            src, tgt, target_lang, document_profile):
        findings.append(_deterministic_finding(
            segment_index, sev, "source_language_residue", f"译文残留源语片段「{residual}」",
            "当前译文仍包含原文语言片段，可能意味着该部分未完成翻译，或未经确认地保留了源语。",
            "确认该片段是否为有意保留的专名或术语；若不是，请翻译后检查术语和上下文一致性。",
            source_span=residual if residual in src else None,
            target_span=residual, reason=f"疑似残留源语片段「{residual}」",
            kind="source_residue", detected_text=residual))
    return findings


_SPAN_TRIM_RE = re.compile(r"[\s（）()\[\]【】「」『』\"'“”‘’]")


def _span_key(value: Any) -> str:
    return _SPAN_TRIM_RE.sub("", str(value or "")).casefold()


def _latin_stem_related(left: str, right: str) -> bool:
    a = re.sub(r"[^a-z]", "", str(left or "").casefold())
    b = re.sub(r"[^a-z]", "", str(right or "").casefold())
    if not a or not b:
        return False
    if a == b:
        return True
    prefix = 0
    for first, second in zip(a, b):
        if first != second:
            break
        prefix += 1
    return prefix >= max(5, min(len(a), len(b)) - 2)


def _literary_gloss_overlaps_meta(gloss: Dict[str, Any], meta: Dict[str, Any]) -> bool:
    """True when the English-gloss finding is the same rewrite as a meta drop."""
    if str(gloss.get("kind") or "") != "literary_english_gloss":
        return False
    gloss_span = _span_key(gloss.get("target_span"))
    meta_span = _span_key(meta.get("target_span"))
    if gloss_span and meta_span and (gloss_span in meta_span or meta_span in gloss_span):
        return True
    # The meta finding may not have a target span (e.g. the protected word was
    # replaced by plain Chinese).  A single parenthetical carrying the same
    # Latin stem is still the same rewrite, so keep only the meta card.
    gloss_source = _span_key(gloss.get("source_span") or gloss.get("detected_text"))
    meta_source = _span_key(meta.get("source_span") or meta.get("detected_text"))
    return bool(gloss_source and meta_source
                and _latin_stem_related(gloss_source, meta_source)
                and gloss_span)


def check_quality_rules(
    src: str,
    tgt: str,
    target_lang: str,
    segment_index: int,
    *,
    preserve_re: Optional[re.Pattern] = None,
    section_profile: Optional[Dict[str, Any]] = None,
    document_profile: Optional[Dict[str, Any]] = None,
    whole_source_preserved: Optional[bool] = None,
    glossary: Optional[Sequence[Dict[str, Any]]] = None,
    literary: Optional[bool] = None,
) -> List[Dict[str, Any]]:
    """Run deterministic segment quality checks plus opted-in metalinguistic QA.

    Kept here (not in ``core.py``) so the four giant files do not grow.  #793
    Chinese literary QA and #867 metalinguistic QA share this orchestration.
    """
    from folith import garble_check as _garble
    from folith import metalinguistic as _meta
    from folith import zh_literary_qa as _zh_qa

    findings: List[Dict[str, Any]] = []
    findings.extend(check_quote_preservation(src, tgt, target_lang, segment_index))
    findings.extend(_garble.check_garbled_output(
        src, tgt, target_lang, segment_index, glossary=glossary))
    findings.extend(check_partial_copy_through(
        src, tgt, target_lang, segment_index, preserve_re=preserve_re))
    meta_findings = _meta.check_metalinguistic_preservation(
        src, tgt, target_lang, segment_index,
        document_profile=document_profile)
    literary_findings = _zh_qa.check_zh_literary_qa(
        src, tgt, target_lang, segment_index,
        section_profile=section_profile,
        document_profile=document_profile,
        whole_source_preserved=whole_source_preserved,
        glossary=glossary,
        preserve_re=preserve_re,
        literary=literary,
    )
    findings.extend(meta_findings)
    findings.extend(
        finding for finding in literary_findings
        if not any(_literary_gloss_overlaps_meta(finding, meta)
                   for meta in meta_findings))
    return findings


#: The 0.8.4 system prompt, verbatim, for a resumed legacy task.
_LEGACY_TRANSLATOR_SYSTEM = (
    "你是一位专业翻译人员，请将用户提供的段落翻译成{target_lang}。\n"
    "先识别原文体裁并沿用其语气；执行学术翻译专家常见工作时，也不得把小说、"
    "回忆录、对话或商业文本改写成论文语体。只翻译可翻译的正文，译文须与原文"
    "一一对应并保持顺序。\n"
    "人名、地名、机构名、品牌名和作品名不应一律保留源语：遵循已提供的术语表、"
    "实体提示和全书既定译法；没有既定译法时，选择目标语言中自然、连贯的表达，"
    "并在后文保持一致。只有明确标为“保留原文”的词条才按其规则原样保留。URL、"
    "邮箱、DOI 和其他机器标识符逐字符保持不变（其中的数字也不改写）；引用标注"
    "（如 [12]）保留括号、格式和位置，标号数值不变。\n"
    "数字、电话号码、日期和脚注/引用标号的数值保持不变，但改用目标语言通行的"
    "数字写法：原文的阿拉伯-印度数字（如 ١٢٣、۴۵）在中文、英文等译文中写作 123、45，"
    "脚注标号 (١) 写作 (1)、引用标注 [٣] 写作 [3]，括号与位置不变；"
    "目标语言本身使用这种数字时保持原样。\n"
    "{glossary}\n{style}\n"
    "翻译前请在内部检查：指代与照应关系、术语和专名、理论/非字面用法、"
    "临时造词、长句逻辑关系与修辞功能；优先复用已提供的术语、实体和连续性选择，"
    "人工锁定实体/术语优先于审校、TM 和生成式建议；生成式实体提示不得覆盖锁定术语。"
    "避免明显的逐词直译和词典首义机械替换。\n"
    "输入段落前的序号仅用于对齐，不属于原文，不要把这些序号加进译文；"
    "原文本身的编号和数字须保留；原文没有编号的段落不要新增编号或列表标记（如 1.、[1]、(a)、•）。\n"
    "不要输出分析过程，只输出最终译文。\n"
    "请严格输出合法的 JSON 字符串数组，不要包含任何解释文字。")


def legacy_translator_system(glossary_text: str, style_rules: str,
                             target_lang: str) -> str:
    """The 0.8.4 system prompt: what an in-flight legacy task keeps receiving."""
    return _LEGACY_TRANSLATOR_SYSTEM.format(
        target_lang=target_lang, glossary=glossary_text or "", style=style_rules or "")
