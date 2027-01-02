"""Batch prompt framing, alignment validation, and structured-list batching.

Pure-Python helpers shared by ``folith.context``, ``folith.translation_protocol``,
``folith.engine.translation_retry_helpers``, ``folith.repair``, and ``core``.
All checks are deterministic, language-general, and free of model calls.
"""
from __future__ import annotations

import re
from typing import Any, Dict, FrozenSet, List, Optional, Sequence, Set, Tuple

from . import list_markers as _list_markers
from . import numerals as _numerals

ITEM_TAG_LABEL = "条目"
_FALLBACK_TAG_LABELS = ("待译条目", "待译项", "ITEM-TAG")

STRUCTURED_BATCH_MAX_ITEMS = 8
STRUCTURED_BATCH_SOFT_MAX_ITEMS = 10

#: Text can only slip between segments that were translated together.  Beyond
#: twice the largest paragraph batch, one number found one way is a coincidence.
MAX_SINGLE_NUMBER_DISTANCE = 40

ALIGNMENT_ERROR_CODES = frozenset({
    "control_tag_leak",
    "abnormal_expansion",
    "batch_misalignment",
    "prompt_ordinal_echo",
})

#: Standalone pure integer (ASCII or Eastern Arabic / Extended Arabic-Indic).
_PURE_INTEGER_RE = re.compile(r"^\s*[0-9\u0660-\u0669\u06F0-\u06F9]+\s*$")

#: Numeric-only source segment (page number, page range, year range, index pages).
_NUMERIC_ONLY_RE = re.compile(
    r"^\s*[0-9\u0660-\u0669\u06F0-\u06F9]+"
    r"(?:[\s.,\-–—:/()[\]·]+?[0-9\u0660-\u0669\u06F0-\u06F9]+)*\s*$"
)

#: Control tags emitted by Folith prompts (current and historical).
_CONTROL_TAG_RE = re.compile(
    r"【(?:条目|待译条目|待译项|ITEM-TAG)\s*\d+】"
    r"|【段落\s*\d+\s*，\s*标识勿译】"
    r"|【第\s*\d+\s*段】"
)

#: Inline ordinal prefix leaked inside a merged translation segment (e.g. ". 2. London:").
_INLINE_ORDINAL_RE = re.compile(r"(?:^|[\s。！？.!?；;])\s*(\d{1,2})[.)、．]\s+(?=\S)")

#: Letter / ideograph runs for expansion checks (works across Latin, CJK, Cyrillic, Arabic, etc.).
_CJK_CHAR_RE = re.compile(r"[\u3040-\u30ff\u31f0-\u31ff\u3400-\u9fff\uac00-\ud7af]")
_NON_DIGIT_LETTER_RE = re.compile(r"[^\W\d_]", re.UNICODE)
_WORD_RE = re.compile(r"[^\W\d_]+(?:['’\-][^\W\d_]+)*", re.UNICODE)

#: Numeric anchors (years, page numbers, volume/issue numbers, leading note numbers).
_NUMBER_RE = re.compile(r"\d+")
_LEADING_NOTE_NUM_RE = re.compile(
    r"^\s*(?:\[(\d{1,3})\]|\((\d{1,3})\)|(\d{1,3}))[\s.)）、．]+(?=[A-Za-zÀ-ÖØ-öø-ÿ\u0370-\u03FF\u0400-\u04FF])"
)
_LATIN_ANCHOR_RE = re.compile(r"\b[A-Za-zÀ-ÖØ-öø-ÿ][A-Za-zÀ-ÖØ-öø-ÿ'’\-]{3,}\b")

#: High-frequency structural/function words excluded from Latin anchor ownership.
_ANCHOR_STOPWORDS = frozenset({
    "about", "above", "after", "again", "against", "also", "among", "another",
    "because", "before", "being", "between", "books", "both", "could", "during",
    "each", "early", "edition", "edited", "from", "have", "here", "into",
    "just", "late", "like", "many", "more", "most", "much", "must", "only",
    "other", "over", "page", "pages", "part", "press", "same", "shall", "should",
    "since", "some", "still", "such", "than", "that", "their", "them", "then",
    "there", "these", "they", "this", "those", "through", "time", "under",
    "university", "upon", "very", "want", "were", "what", "when", "where",
    "which", "while", "will", "with", "within", "without", "work", "works",
    "would", "your", "april", "august", "december", "february", "january",
    "july", "june", "march", "november", "october", "september",
    "ibid", "cited", "trans", "quoted", "london", "york", "paris", "berlin",
    "cambridge", "oxford", "boston", "chicago", "volume", "chapter", "note",
    "notes", "review", "journal", "history", "social", "society", "modern",
    "political", "economic", "economy", "cultural", "culture", "state",
    "poverty", "poor", "labour", "labor", "class", "world", "human", "life",
    "new", "old", "first", "second", "third", "towards", "england", "britain",
    "america", "europe", "european", "french", "german", "english",
})

#: Reference / bibliography / note / index detectors (language-general).
_BIBLIO_HINT_RE = re.compile(
    r"\(\s*(?:\[\d{4}\]\s*)?(?:1[5-9]|20)\d{2}[a-z]?\s*\)"
    r"|\(\s*n\.d\.\s*\)"
    r"|\b(?:pp?\.\s*\d+|vol\.\s*(?:[ivxlcdm]+|\d+)|eds?\.|edn\.|op\.?\s*cit\.?|ibid\.?|hrsg\.|éd\.|trans\.|quoted\s+after|转引自)\b"
    r"|\bS\.\s*\d+"
    r"|第\s*\d+(?:[–-]\d+)?\s*页"
    r"|(?:1[5-9]|20)\d{2}\s*[,;:.]",
    re.IGNORECASE,
)
_INDEX_ENTRY_RE = re.compile(
    r",\s*\d{1,4}(?:[–-]\d{1,4})?(?:\s*,\s*\d{1,4}(?:[–-]\d{1,4})?)*\s*$"
)
_CITY_PUBLISHER_RE = re.compile(
    r"^[A-ZÀ-ÖØ-Þ][A-Za-zÀ-ÖØ-öø-ÿ\s.\-]{1,28}:\s*(?:[A-Z0-9]|$)"
)
_URL_EMAIL_DOI_RE = re.compile(
    r"https?://|www\.|[\w.+-]+@[\w-]+(?:\.[\w-]+)+|10\.\d{4,9}/",
    re.IGNORECASE,
)
_TERMINAL_PUNCT_RE = re.compile(r"[.!?…。！？؛؟:：\"”’)\]]\s*$")


def is_pure_number_segment(text: Any) -> bool:
    """True only for a standalone integer (ASCII or Eastern Arabic digits)."""
    s = str(text or "")
    return bool(s.strip()) and bool(_PURE_INTEGER_RE.fullmatch(s))


def is_numeric_only_source(text: Any) -> bool:
    """True for short numeric-only spans (page numbers, numeric ranges, years)."""
    s = str(text or "").strip()
    if not s or len(s) > 24:
        return False
    return bool(_NUMERIC_ONLY_RE.fullmatch(s))


def choose_item_tag_label(texts: Sequence[Any]) -> str:
    """Pick a control tag label that does not appear verbatim in ``texts``."""
    joined = "\n".join(str(t or "") for t in (texts or ()))
    for candidate in (ITEM_TAG_LABEL, *_FALLBACK_TAG_LABELS):
        pattern = rf"【{re.escape(candidate)}\s*\d+】"
        if not re.search(pattern, joined):
            return candidate
    return ITEM_TAG_LABEL


def format_prompt_item(index: int, source: Any, *, label: str = ITEM_TAG_LABEL) -> str:
    """Format one source segment with an explicit control tag separated by newline."""
    return f"【{label} {index + 1}】\n{source}"


def numbered_prompt(prompt: Any) -> str:
    """Rewrite item tags as ``N. source`` lines, for offline fakes and audit tools."""
    return re.sub(r"^【(?:条目|待译条目|待译项|ITEM-TAG)\s*(\d+)】\n", r"\1. ",
                  str(prompt or ""), flags=re.M)


def control_tag_leaked(source: Any, target: Any) -> Optional[str]:
    """Return a leaked prompt control tag if ``target`` introduced one."""
    src = str(source or "")
    tgt = str(target or "")
    if not tgt.strip():
        return None
    src_tags = set(_CONTROL_TAG_RE.findall(src))
    for match in _CONTROL_TAG_RE.finditer(tgt):
        tag = match.group(0)
        if tag not in src_tags:
            return tag
    return None


def _folded_numbers(text: str, target_lang: str = "") -> List[str]:
    folded = _numerals.fold_digits(str(text or ""), target_lang)
    return _NUMBER_RE.findall(folded)


def _leading_note_number(text: str) -> Optional[str]:
    match = _LEADING_NOTE_NUM_RE.match(str(text or ""))
    if not match:
        return None
    return next((group for group in match.groups() if group is not None), None)


def is_abnormal_expansion(
    source: Any, target: Any, target_lang: str = ""
) -> Optional[Dict[str, Any]]:
    """Detect pure-numeric or ultra-short segments expanded into unrelated prose."""
    src = str(source or "").strip()
    tgt = str(target or "").strip()
    if not src or not tgt or src == tgt:
        return None
    if _URL_EMAIL_DOI_RE.search(src) or "{{" in src or "{%" in src:
        return None

    letter_count = len(_NON_DIGIT_LETTER_RE.findall(tgt))
    cjk_count = len(_CJK_CHAR_RE.findall(tgt))
    word_count = len(_WORD_RE.findall(tgt))

    if is_numeric_only_source(src):
        src_nums = set(_folded_numbers(src, target_lang))
        tgt_nums = set(_folded_numbers(tgt, target_lang))
        keeps_nums = src_nums.issubset(tgt_nums) if src_nums else True
        if not keeps_nums and letter_count >= 4:
            return {
                "kind": "numeric_expanded",
                "reason": f"纯数字源段「{src}」丢失原数值并被扩写为正文（新增 {letter_count} 个字母/汉字）",
            }
        if letter_count >= 16 and len(tgt) > max(24, len(src) * 4):
            return {
                "kind": "numeric_expanded",
                "reason": f"纯数字源段「{src}」被异常扩写为长文本（{len(tgt)} 字符）",
            }
        return None

    if len(src) <= 12 and len(_WORD_RE.findall(src)) <= 2:
        # CJK characters are dense: a short Classical Chinese line normally
        # expands into a much longer modern-Chinese sentence.  Only extreme
        # expansion is suspicious for a CJK source.
        cjk_source = len(_CJK_CHAR_RE.findall(src)) >= 2
        if cjk_source:
            cjk_min = max(60, len(src) * 8)
            spaced_min = max(100, len(src) * 12)
        else:
            cjk_min = max(30, len(src) * 5)
            spaced_min = max(50, len(src) * 6)
        cjk_expanded = cjk_count >= 25 and len(tgt) >= cjk_min
        spaced_expanded = word_count >= 12 and len(tgt) >= spaced_min
        if cjk_expanded or spaced_expanded:
            return {
                "kind": "short_fragment_expanded",
                "reason": f"极短源段「{src}」被异常扩写为长文本（{len(tgt)} 字符）",
            }
    return None


def _numeric_anchors(text: str, target_lang: str = "") -> Set[str]:
    anchors: Set[str] = set()
    lead = _leading_note_number(text)
    if lead is not None:
        anchors.add(lead)
    for token in _folded_numbers(text, target_lang):
        if len(token) >= 2:
            anchors.add(token)
    return anchors


def _latin_anchors(text: str) -> Set[str]:
    anchors: Set[str] = set()
    for match in _LATIN_ANCHOR_RE.finditer(str(text or "")):
        raw = match.group(0)
        low = raw.casefold()
        if low in _ANCHOR_STOPWORDS:
            continue
        if raw[:1].isupper() or len(low) >= 6:
            anchors.add(low)
    return anchors


def _normalized_key(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip().casefold()


def _source_tokens(text: str) -> FrozenSet[str]:
    """Comparable content tokens for source-similarity evidence.

    Spaced scripts keep word tokens.  CJK text has no spaces, so treating a
    whole line as one token made every pair of Chinese lines look completely
    unrelated; CJK characters are therefore compared individually.
    """
    value = str(text or "")
    tokens = {match.group(0).casefold()
              for match in _CJK_CHAR_RE.finditer(value)}
    non_cjk = _CJK_CHAR_RE.sub(" ", value)
    tokens.update(word.casefold()
                  for word in re.findall(r"[^\W_]+", non_cjk, re.UNICODE))
    return frozenset(tokens)


def _is_terse_source(text: Any) -> bool:
    """True for a very short source line whose translation may repeat another.

    A handful of CJK characters can carry a whole classical sentence, and
    modern-Chinese renderings may be much longer than the source.  Script-aware
    length keeps such lines from being treated as distinct full paragraphs.
    """
    value = str(text or "").strip()
    if not value:
        return True
    cjk_chars = len(_CJK_CHAR_RE.findall(value))
    letters = sum(1 for char in value if char.isalpha())
    if cjk_chars >= 2 and cjk_chars * 2 >= letters:
        return cjk_chars <= 12
    return len(value) <= 12 and len(_WORD_RE.findall(value)) <= 3


def _jaccard(a: FrozenSet[str], b: FrozenSet[str]) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def _has_anchor(anchor_kind: str, token: str, target: str, target_lang: str = "") -> bool:
    if anchor_kind == "num":
        tgt_nums = set(_folded_numbers(target, target_lang))
        return token in tgt_nums
    # Word-boundary match avoids matching e.g. "mill" inside "million".
    return bool(re.search(rf"(?<![A-Za-zÀ-ÖØ-öø-ÿ]){re.escape(token)}(?![A-Za-zÀ-ÖØ-öø-ÿ])",
                          target, re.IGNORECASE))


def _unique_batch_anchors(
    sources: Sequence[str], target_lang: str = ""
) -> List[List[Tuple[str, str]]]:
    """Anchors appearing in exactly one source item within the batch."""
    num_owners: Dict[str, List[int]] = {}
    lat_owners: Dict[str, List[int]] = {}
    for idx, src in enumerate(sources):
        for tok in _numeric_anchors(src, target_lang):
            num_owners.setdefault(tok, []).append(idx)
        for tok in _latin_anchors(src):
            lat_owners.setdefault(tok, []).append(idx)
    per_item: List[List[Tuple[str, str]]] = [[] for _ in sources]
    for tok, owners in num_owners.items():
        if len(owners) == 1:
            per_item[owners[0]].append(("num", tok))
    for tok, owners in lat_owners.items():
        if len(owners) == 1:
            per_item[owners[0]].append(("latin", tok))
    return per_item


_LETTER_RUN_RE = re.compile(r"[A-Za-zÀ-ÖØ-öø-ÿ]+", re.IGNORECASE)
#: Letters that ``re.IGNORECASE`` treats as s / i although ``lower()`` does not.
_LETTER_FOLD = str.maketrans({"ſ": "s", "ı": "i", "İ": "i"})


def _foreign_anchor_hits(
    unique_anchors: Sequence[Sequence[Tuple[str, str]]],
    targets: Sequence[str],
    target_lang: str = "",
) -> List[Dict[int, List[Tuple[str, str]]]]:
    """For each target, the unique anchors of other segments that it contains.

    The delivery check passes a whole book, so every anchor is looked up through
    an index instead of being searched in every target (that grows with the
    square of the segment count and takes minutes on a long book).
    """
    by_number: Dict[str, Tuple[int, int]] = {}
    by_letters: Dict[str, List[Tuple[int, int, str]]] = {}
    for owner, anchors in enumerate(unique_anchors):
        for order, (kind, tok) in enumerate(anchors):
            if kind == "num":
                by_number[tok] = (owner, order)
            else:
                # A whole-word match always contains the anchor's own letter runs.
                key = max(_LETTER_RUN_RE.findall(tok), key=len)
                by_letters.setdefault(key, []).append((owner, order, tok))

    result: List[Dict[int, List[Tuple[str, str]]]] = []
    for idx, tgt in enumerate(targets):
        found: List[Tuple[int, int, str, str]] = []
        if by_number:
            for tok in set(_folded_numbers(tgt, target_lang)):
                if tok in by_number:
                    found.append((*by_number[tok], "num", tok))
        if by_letters:
            runs = {run.translate(_LETTER_FOLD).lower()
                    for run in _LETTER_RUN_RE.findall(tgt)}
            for run in runs:
                for owner, order, tok in by_letters.get(run, ()):
                    if owner != idx and _has_anchor("latin", tok, tgt, target_lang):
                        found.append((owner, order, "latin", tok))
        hits: Dict[int, List[Tuple[str, str]]] = {}
        for owner, _order, kind, tok in sorted(found):
            if owner != idx:
                hits.setdefault(owner, []).append((kind, tok))
        result.append(hits)
    return result


def _own_anchor(anchor: Tuple[str, str], source: str, target: str, target_lang: str) -> bool:
    """True when the segment's own source explains an anchor found in its target.

    Either the source holds the same token, or the same value at another scale
    (``1.2 million`` becomes ``120万``), so nothing came from another segment.
    """
    kind, token = anchor
    if _has_anchor(kind, token, source, target_lang):
        return True
    if kind != "num":
        return False
    from .engine.glossary_checks import _expand_counts  # noqa: PLC0415  (import cycle)

    ungrouped = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", source)
    source_values: Dict[str, str] = {}
    target_values: Dict[str, str] = {}
    _expand_counts(ungrouped, [], source_values)
    _expand_counts(target, [], target_values)
    known = set(source_values) | set(_folded_numbers(ungrouped, target_lang))
    return any(value in known and token in _folded_numbers(written, target_lang)
               for value, written in target_values.items())


def _is_entry_like_segment(text: str) -> bool:
    s = str(text or "").strip()
    if not s:
        return False
    return bool(
        _TERMINAL_PUNCT_RE.search(s)
        or _BIBLIO_HINT_RE.search(s)
        or _CITY_PUBLISHER_RE.match(s)
        or _leading_note_number(s) is not None
        or (len(s) <= 100 and _INDEX_ENTRY_RE.search(s))
    )


def find_prompt_ordinal_echoes(
    sources: Sequence[Any], targets: Sequence[Any], target_lang: str = ""
) -> List[int]:
    """Indices where target adds a leading number matching its 1-based batch position."""
    echoed: List[int] = []
    for idx, (raw_src, raw_tgt) in enumerate(zip(sources, targets)):
        src = str(raw_src or "")
        tgt = str(raw_tgt or "")
        if not tgt.strip():
            continue
        expected_num = str(idx + 1)
        added = _list_markers.added_markers(src, tgt, target_lang)
        for marker in added:
            m = re.match(r"^(\d{1,3})[.)）、．:：]$", marker.strip())
            if m and str(int(m.group(1))) == expected_num:
                echoed.append(idx)
                break
    return echoed


def _finding(
    segment_index: int,
    severity: str,
    category: str,
    summary: str,
    explanation: str,
    recommendation: str,
    *,
    kind: str,
    reason: str,
    source_span: Optional[str] = None,
    target_span: Optional[str] = None,
    detected_text: Optional[str] = None,
) -> Dict[str, Any]:
    finding: Dict[str, Any] = {
        "segment_index": segment_index,
        "segment_id": segment_index,
        "type": "check",
        "severity": severity,
        "category": category,
        "summary": summary,
        "source_span": source_span,
        "target_span": target_span,
        "explanation": explanation,
        "recommendation": recommendation,
        "confidence": None,
        "detector": "Deterministic QA",
        "diagnostic_version": 1,
        "reason": reason,
        "kind": kind,
    }
    if detected_text:
        finding["detected_text"] = detected_text
    return finding


def detect_batch_alignment_issues(
    sources: Sequence[Any],
    targets: Sequence[Any],
    *,
    target_lang: str = "",
    check_ordinal_echo: bool = True,
    check_cross_segment: bool = True,
) -> Dict[str, Any]:
    """Check one translated batch for tag leaks, expansions, shifts, merges, and echoes."""
    src_list = [str(s or "") for s in sources]
    tgt_list = [str(t or "") for t in targets]
    n = min(len(src_list), len(tgt_list))
    findings: List[Dict[str, Any]] = []
    affected: Set[int] = set()
    codes: List[str] = []

    def _note_code(code: str) -> None:
        if code not in codes:
            codes.append(code)

    # 1) Control tag leaks (any batch size >= 1).
    for idx in range(n):
        leaked = control_tag_leaked(src_list[idx], tgt_list[idx])
        if leaked:
            _note_code("control_tag_leak")
            affected.add(idx)
            findings.append(_finding(
                idx, "blocking", "format_integrity",
                f"译文混入提示控制标签「{leaked}」",
                "译文包含了仅用于提示对齐的内部控制标签，不能进入最终译文。",
                "重新翻译该段并移除控制标签，保留原文本身的数字与编号。",
                kind="control_tag_leak",
                reason=f"译文混入提示控制标签「{leaked}」",
                source_span=src_list[idx][:120],
                target_span=leaked,
                detected_text=leaked,
            ))

    # 2) Pure-digit / ultra-short abnormal expansion (any batch size >= 1).
    for idx in range(n):
        exp = is_abnormal_expansion(src_list[idx], tgt_list[idx], target_lang)
        if exp:
            _note_code("abnormal_expansion")
            affected.add(idx)
            findings.append(_finding(
                idx, "blocking", "translation_alignment",
                "纯数字或极短源段被异常扩写",
                exp["reason"] + "，可能复制了相邻段落或发生了幻觉增译。",
                "仅保留或忠实翻译本段原文；纯页码/编号应保持原数值。",
                kind="abnormal_expansion",
                reason=exp["reason"],
                source_span=src_list[idx][:120],
                target_span=tgt_list[idx][:120],
                detected_text=tgt_list[idx][:80],
            ))

    misaligned_indices: Set[int] = set()
    shift_reasons: Dict[int, str] = {}
    if check_cross_segment and n >= 2:
        unique_anchors = _unique_batch_anchors(src_list[:n], target_lang)
        # Map each segment -> which unique anchors of OTHER segments appear in target[i].
        target_hits_owner = _foreign_anchor_hits(unique_anchors, tgt_list[:n], target_lang)
        keeps_own: List[bool] = [True] * n
        for idx in range(n):
            own = unique_anchors[idx]
            tgt = tgt_list[idx]
            if own:
                keeps_own[idx] = any(_has_anchor(kind, tok, tgt, target_lang) for kind, tok in own)

        # 3a) Cross-segment anchor transfer / merge detection.
        strong_transfers: List[Tuple[int, int, List[Tuple[str, str]], bool]] = []
        for idx in range(n):
            for owner, found in target_hits_owner[idx].items():
                owner_lost_own = not keeps_own[owner]
                if not owner_lost_own:
                    continue
                hits = [hit for hit in found
                        if not _own_anchor(hit, src_list[idx], tgt_list[idx], target_lang)]
                if (len(hits) == 1 and abs(idx - owner) > MAX_SINGLE_NUMBER_DISTANCE
                        and idx not in target_hits_owner[owner]):
                    continue  # one-way; two swapped segments still count
                has_num = any(kind == "num" for kind, _ in hits)
                if not (has_num or len(hits) >= 2):
                    continue
                adjacent = abs(idx - owner) == 1
                is_merge_or_shift = (
                    (not adjacent)
                    or keeps_own[idx]  # donor kept its own AND absorbed victim's anchor
                    or (len(hits) >= 2)
                    or (_is_entry_like_segment(src_list[idx]) and _is_entry_like_segment(src_list[owner]))
                )
                if is_merge_or_shift:
                    strong_transfers.append((idx, owner, hits, keeps_own[idx]))

        # Two or more transfers, or any non-adjacent / merge transfer, confirm batch misalignment.
        non_adjacent_or_merge = any(
            (abs(idx - owner) >= 2) or donor_kept or (len(hits) >= 2)
            for idx, owner, hits, donor_kept in strong_transfers
        )
        if len(strong_transfers) >= 2 or non_adjacent_or_merge:
            for idx, owner, hits, donor_kept in strong_transfers:
                tokens = "、".join(tok for _, tok in hits[:4])
                if donor_kept:
                    msg = f"译文疑似合并了第 {owner + 1} 项内容（含其独有标识「{tokens}」）"
                else:
                    msg = f"译文疑似错位为第 {owner + 1} 项内容（含其独有标识「{tokens}」）"
                misaligned_indices.add(idx)
                misaligned_indices.add(owner)
                shift_reasons.setdefault(idx, msg)
                shift_reasons.setdefault(owner, f"本段独有标识「{tokens}」出现在第 {idx + 1} 项译文中")

        # 3b) Inline ordinal merge (e.g. ". 2. London:" inside item 0).
        for idx in range(n):
            src_nums = set(_folded_numbers(src_list[idx], target_lang))
            for m in _INLINE_ORDINAL_RE.finditer(tgt_list[idx]):
                if m.start() == 0:
                    continue
                num = str(int(m.group(1)))
                pos = int(num) - 1
                if 0 <= pos < n and pos != idx and num not in src_nums:
                    # Only trigger when paired with another transfer signal or anchor hit
                    # belonging to the cited position (avoids prose like "see 2. note").
                    if pos in target_hits_owner[idx] or idx in misaligned_indices:
                        misaligned_indices.add(idx)
                        misaligned_indices.add(pos)
                        shift_reasons.setdefault(
                            idx, f"译文内嵌了第 {pos + 1} 项的提示序号「{num}.」并疑似合并该项内容"
                        )

        # 3c) Duplicate targets for clearly distinct source segments.
        by_norm: Dict[str, List[int]] = {}
        for idx in range(n):
            key = _normalized_key(tgt_list[idx])
            if key:
                by_norm.setdefault(key, []).append(idx)
        for key, group in by_norm.items():
            if len(group) < 2 or len(key) < 6:
                continue
            # Word sets are built once per segment, and compared once per distinct
            # pair: a bulk replacement can leave hundreds of identical targets.
            words = [_source_tokens(src_list[idx]) for idx in group]
            distinct = {token_set: pos for pos, token_set in enumerate(dict.fromkeys(words))}
            if len(distinct) == 1 and words[0]:
                continue
            similar = [[_jaccard(a, b) >= 0.4 for b in distinct] for a in distinct]
            kinds = [distinct[token_set] for token_set in words]
            for pos_a in range(len(group)):
                for pos_b in range(pos_a + 1, len(group)):
                    ia, ib = group[pos_a], group[pos_b]
                    if similar[kinds[pos_a]][kinds[pos_b]]:
                        continue
                    anchor_backed = bool(
                        target_hits_owner[ia] or target_hits_owner[ib]
                    )
                    # Two terse source lines (Classical Chinese, one-word
                    # replies) can legitimately share one translation.  A long
                    # shared target is only evidence when the sources carry
                    # enough content, or an anchor proves cross-segment reuse.
                    both_terse = (_is_terse_source(src_list[ia])
                                  and _is_terse_source(src_list[ib]))
                    if ((len(key) >= 20 and not both_terse)
                            or (anchor_backed and len(key) >= 6)):
                        misaligned_indices.add(ia)
                        misaligned_indices.add(ib)
                        shift_reasons.setdefault(
                            ia, f"与第 {ib + 1} 项译文重复，但对应原文明显不同"
                        )
                        shift_reasons.setdefault(
                            ib, f"与第 {ia + 1} 项译文重复，但对应原文明显不同"
                        )

        if misaligned_indices:
            _note_code("batch_misalignment")
            for idx in sorted(misaligned_indices):
                affected.add(idx)
                reason = shift_reasons.get(idx, "本批译文存在跨段错位、合并或重复")
                findings.append(_finding(
                    idx, "blocking", "translation_alignment",
                    "译文与原文跨段错位、合并或重复",
                    reason + "。等长响应数组无法证明内容一一对应。",
                    "按受影响范围逐段重译并核对与相邻段落的对应关系。",
                    kind="batch_misalignment",
                    reason=reason,
                    source_span=src_list[idx][:120],
                    target_span=tgt_list[idx][:120],
                    detected_text=tgt_list[idx][:80],
                ))

    # 4) Batch-level prompt-ordinal echo (>= 2 items echoing exact 1-based batch position).
    if check_ordinal_echo and n >= 2:
        echoes = find_prompt_ordinal_echoes(src_list[:n], tgt_list[:n], target_lang)
        if len(echoes) >= 2:
            _note_code("prompt_ordinal_echo")
            for idx in echoes:
                affected.add(idx)
                findings.append(_finding(
                    idx, "blocking", "format_integrity",
                    f"译文疑似混入批次提示序号「{idx + 1}.」",
                    f"本批共 {len(echoes)} 个无编号原文的译文以各自批内序号开头，高度疑似复制了提示控制编号。",
                    "重新翻译受影响条目，不要输出提示控制标签或额外序号；保留原文本身的编号。",
                    kind="prompt_ordinal_echo",
                    reason=f"批内 {len(echoes)} 段译文复制了提示序号（本段为「{idx + 1}.」）",
                    source_span=src_list[idx][:120],
                    target_span=f"{idx + 1}.",
                    detected_text=f"{idx + 1}.",
                ))

    ok = not findings
    primary_code = codes[0] if codes else ""
    if "batch_misalignment" in codes:
        primary_code = "batch_misalignment"
    localized = bool(
        affected
        and "batch_misalignment" not in codes
        and len(affected) < n
    )
    summary = findings[0]["reason"] if findings else ""
    return {
        "ok": ok,
        "error_code": primary_code,
        "error_codes": codes,
        "summary": summary,
        "affected_indexes": sorted(affected),
        "findings": findings,
        "localized": localized,
    }


def is_reference_or_index_item(text: Any) -> bool:
    """True for bibliography, citation, endnote, or index entry lines."""
    s = str(text or "").strip()
    if not s:
        return False
    if _BIBLIO_HINT_RE.search(s):
        return True
    if _leading_note_number(s) is not None and len(s) <= 280:
        return True
    if _CITY_PUBLISHER_RE.match(s) and len(s) <= 100:
        return True
    if len(s) <= 100 and _INDEX_ENTRY_RE.search(s) and not re.search(r"[.!?。！？]\s+\S", s):
        return True
    return False


def starts_numbered_note_entry(text: Any) -> bool:
    """True when a segment begins a numbered note/bibliography item."""
    return _leading_note_number(str(text or "")) is not None


def is_note_continuation_fragment(text: Any) -> bool:
    """True for a short bibliography/note continuation line without a new note number."""
    s = str(text or "").strip()
    if not s or len(s) > 120 or starts_numbered_note_entry(s):
        return False
    if is_pure_number_segment(s):
        return False
    if _INDEX_ENTRY_RE.search(s) and not re.search(r"\bpp?\.\s*\d+|\bvol\.|\bop\.?\s*cit\.|\bS\.\s*\d+|第\s*\d+.*页", s, re.IGNORECASE):
        return False
    return bool(
        is_reference_or_index_item(s)
        or _CITY_PUBLISHER_RE.match(s)
        or len(s) <= 45
    )


def mark_structured_list_flags(segments: Sequence[str]) -> List[bool]:
    """Identify segments belonging to dense bibliography/notes/index runs (>= 3 items)."""
    n = len(segments)
    raw = [is_reference_or_index_item(s) for s in segments]
    # Also mark short continuation fragments sandwiched between reference items.
    in_run = [False] * n
    window = 5
    for idx in range(n):
        lo = max(0, idx - 2)
        hi = min(n, idx + window - 2)
        hits = sum(1 for j in range(lo, hi) if raw[j])
        if raw[idx] and hits >= 2:
            in_run[idx] = True
        elif hits >= 3 and (is_note_continuation_fragment(segments[idx]) or is_numeric_only_source(segments[idx])):
            in_run[idx] = True
    # Fill isolated 1-item gaps inside a structured run (e.g. "London:" or "June.").
    for idx in range(1, n - 1):
        if not in_run[idx] and in_run[idx - 1] and in_run[idx + 1] and len(str(segments[idx] or "").strip()) <= 80:
            in_run[idx] = True
    return in_run


def split_structured_group_batches(
    batches: Sequence[Sequence[str]],
    *,
    max_items: int = STRUCTURED_BATCH_MAX_ITEMS,
    soft_max_items: int = STRUCTURED_BATCH_SOFT_MAX_ITEMS,
) -> List[List[str]]:
    """Shrink oversized bibliography/notes/index batches without splitting note entries."""
    result: List[List[str]] = []
    for raw_batch in batches:
        batch = list(raw_batch)
        if len(batch) <= max_items:
            result.append(batch)
            continue
        flags = mark_structured_list_flags(batch)
        if sum(flags) < max(3, int(len(batch) * 0.5)):
            result.append(batch)
            continue
        cur: List[str] = []
        for idx, item in enumerate(batch):
            if cur:
                at_limit = len(cur) >= max_items
                at_soft = len(cur) >= soft_max_items
                is_boundary = (
                    starts_numbered_note_entry(item)
                    or not is_note_continuation_fragment(item)
                    or not flags[idx]
                )
                if at_soft or (at_limit and is_boundary):
                    result.append(cur)
                    cur = []
            cur.append(item)
        if cur:
            result.append(cur)
    return result
