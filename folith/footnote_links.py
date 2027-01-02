"""Pure-function footnote collection and same-page citation linking for DocumentIR.

All functions in this module are deterministic, side-effect free (except the
explicit ``apply_footnote_links`` helper), and never call an LLM.  Native text-
layer PDFs and scanned/VLM pages are linked independently per page so extraction
sources never cross-link and non-footnote PDFs remain untouched.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import re
from typing import Any, Iterable, Mapping, Sequence

from folith.document_ir import normalized_bbox

# ---------------------------------------------------------------------------
# Marker normalization & footnote header parsing
# ---------------------------------------------------------------------------

_SUPERSCRIPT_TO_ASCII = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹", "0123456789")
_FULLWIDTH_TO_ASCII = str.maketrans("０１２３４５６７８９", "0123456789")
_ARABIC_TO_ASCII = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
_CIRCLED_CHARS = "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳"
_PAREN_CHARS = "⑴⑵⑶⑷⑸⑹⑺⑻⑼⑽⑾⑿⒀⒁⒂⒃⒄⒅⒆⒇"
_PERIOD_CHARS = "⒈⒉⒊⒋⒌⒍⒎⒏⒐⒑⒒⒓⒔⒕⒖⒗⒘⒙⒚⒛"
_SYMBOL_CHARS = frozenset({"*", "†", "‡", "§", "¶"})

_DIGITS = r"[0-9０-９٠-٩۰-۹]"
_ROMAN = r"(?=[ivxIVX])(?:[xX]{0,3}(?:[iI][xX]|[iI][vV]|[vV]?[iI]{0,3}))"
_CJK_NUM = r"[一二三四五六七八九十百千万零〇两]+"

_LEADING_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("digit", re.compile(rf"^\s*(?:note\s+)({_DIGITS}{{1,3}})(?:[:：.)．、]|\s|$)", re.IGNORECASE)),
    ("digit", re.compile(rf"^\s*[注註]\s*({_DIGITS}{{1,3}}|[①-⑳])(?:[:：.)．、\s]|$)")),
    ("bracket", re.compile(
        rf"^\s*[\[\(（［〔【]\s*({_DIGITS}{{1,3}}|{_ROMAN}|{_CJK_NUM}|[a-zA-Z]|[*†‡§¶])\s*[\]\)）］〕】](?:\s|$)"
    )),
    ("superscript", re.compile(r"^\s*([⁰¹²³⁴-⁹]+)(?=\s|\D|$)")),
    ("digit", re.compile(r"^\s*([①-⑳⑴-⒇⒈-⒛])")),
    ("symbol", re.compile(r"^\s*([*†‡§¶])(?=\s|\D|$)")),
    ("digit", re.compile(rf"^\s*({_DIGITS}{{1,3}})[.)．、）](?!{_DIGITS})")),
    ("cjk", re.compile(rf"^\s*({_CJK_NUM})、")),
    ("digit", re.compile(rf"^\s*({_DIGITS}{{1,3}})\s+")),
    ("roman", re.compile(rf"^\s*({_ROMAN})(?:[)）]|[.．](?=\s|[^a-zA-Z]|$))")),
    ("letter", re.compile(r"^\s*([a-zA-Z])(?:[)）]|[.．](?=\s|[^a-zA-Z]|$))")),
)

_IBID_RE = re.compile(r"^\s*(?:ibid\.?(?=\s|$|[,，;；:：、])|同上)", re.IGNORECASE)
_TERMINAL_CHARS = frozenset(".!?…:;。！？；：؟۔")
_CLOSERS = '"\'”’»」』）)]】〕'
_CONTINUATION_TAIL_CHARS = ("-", "–", "—", ",", "，", "、")

# Abbreviations whose trailing dot + following number must never be treated as a footnote mark.
_ABBREV_WORDS = frozenset({
    "fig", "figs", "no", "nos", "p", "pp", "vol", "vols", "ch", "chap", "sec", "sect",
    "eq", "eqs", "art", "tab", "ref", "refs", "ed", "eds", "al", "cf", "vs", "dr",
    "mr", "mrs", "ms", "st", "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep",
    "sept", "oct", "nov", "dec", "v", "ver", "rev", "pt", "bk", "fn", "par", "para",
    "ser", "op", "loc", "cit", "eg", "ie",
})

_MATH_UNIT_PREFIXES = frozenset({"x", "y", "z", "n", "m", "r", "t", "a", "b", "c", "cm", "mm", "km", "ft", "in"})

# Scanned/VLM Tier-1 (explicit superscript / bracket / circled / symbol / non-excluded post-punct digit)
_VLM_SUPERSCRIPT_RE = re.compile(r"([⁰¹²³⁴-⁹]+)")
_VLM_SQUARE_BRACKET_RE = re.compile(
    r"\[(\d{1,3}|[*†‡§])\]|［(\d{1,3}|[*†‡§])］|〔(\d{1,3}|[*†‡§])〕|【(\d{1,3}|[*†‡§])】"
)
_VLM_PAREN_DIGIT_RE = re.compile(r"\((\d{1,3})\)|（(\d{1,3})）|([⑴-⒇])")
_VLM_PAREN_SYMBOL_RE = re.compile(r"\(([*†‡§])\)|（([*†‡§])）")
_VLM_CIRCLED_RE = re.compile(r"([①-⑳])")
_VLM_SYMBOL_RE = re.compile(r"(?<=[^\s])([*†‡§])(?=$|[\s.,;:?!。！？；：”’\"」』）\])])")
_VLM_POST_PUNCT_DIGIT_RE = re.compile(
    r"(?<=[.?!;:,。！？；：”’\"」』）\]])(\d{1,3})(?=$|[\s,;:)\]”’\"」』\)])"
)
# Scanned/VLM Tier-2 (bare ASCII digit attached to word or standalone — NEVER auto-matched)
_VLM_BARE_WORD_DIGIT_RE = re.compile(r"(?<=[A-Za-z\u4e00-\u9fff])(\d{1,3})(?=$|[.,;:?!\s”’\"」』）\)])")
_VLM_STANDALONE_DIGIT_RE = re.compile(r"(?<!\S)(\d{1,3})(?!\S)")
_PRECEDING_WORD_DOT_RE = re.compile(r"([A-Za-z]+)\.\s*$")
_VERSION_PREFIX_RE = re.compile(r"\bv\d+$", re.IGNORECASE)
_DECIMAL_OR_VERSION_BEFORE_RE = re.compile(r"\d\.$")
_REF_ID_SEQ_RE = re.compile(r"^(.*-)(\d+)$")
_SENTENCE_END_CHARS = frozenset(".!?。！？…؟۔")
_CLOSING_ATTACH_CHARS = frozenset("\"'”’»」』》")
_ENUM_DELIM_AFTER_CHARS = frozenset("、:：")
_POST_MARKER_PUNCT_CHARS = frozenset(".,;!?。，；！？\"'”’»」』》)]）］】〕—–-")


def reference_sort_key(
    ref: Mapping[str, Any],
    page_order: Mapping[str, int] | None = None,
    *,
    default_page_rank: int = 10**9,
) -> tuple[int, str, int, str]:
    """Return a deterministic numeric sort key for a DocumentIR footnote reference."""
    page_id = str(ref.get("page_id") or "")
    page_rank = page_order.get(page_id, default_page_rank) if page_order is not None else default_page_rank
    ref_id = str(ref.get("ref_id") or "")
    match = _REF_ID_SEQ_RE.match(ref_id)
    if match:
        return (page_rank, match.group(1), int(match.group(2)), ref_id)
    return (page_rank, ref_id, -1, ref_id)


@dataclass(frozen=True)
class FootnoteLinkResult:
    """Pure output of :func:`build_footnote_links`."""

    references: list[dict[str, Any]]
    footnote_blocks: list[dict[str, Any]]
    block_relations: dict[str, list[dict[str, Any]]]
    summary: dict[str, int]


def normalize_marker_label(raw: str) -> tuple[str, str]:
    """Return ``(normalized_label, style)`` for a raw footnote marker string."""
    text = str(raw or "").strip()
    if not text:
        return "", "unknown"
    if text in _SYMBOL_CHARS:
        return text, "symbol"
    if len(text) == 1:
        if text in _CIRCLED_CHARS:
            return str(_CIRCLED_CHARS.index(text) + 1), "digit"
        if text in _PAREN_CHARS:
            return str(_PAREN_CHARS.index(text) + 1), "digit"
        if text in _PERIOD_CHARS:
            return str(_PERIOD_CHARS.index(text) + 1), "digit"
    sup = text.translate(_SUPERSCRIPT_TO_ASCII)
    if sup != text and sup.isdigit():
        return str(int(sup)), "superscript"
    trans = text.translate(_FULLWIDTH_TO_ASCII).translate(_ARABIC_TO_ASCII)
    if trans.isdigit():
        return str(int(trans)), "digit"
    if re.fullmatch(_CJK_NUM, text):
        return text, "cjk"
    if re.fullmatch(_ROMAN, text) and len(text) <= 4:
        return text.lower(), "roman"
    if len(text) == 1 and text.isalpha():
        return text.lower(), "letter"
    return text, "unknown"


def parse_leading_footnote_marker(text: str) -> tuple[str | None, str | None, str | None, bool]:
    """Extract leading marker from a footnote block.

    Returns ``(marker_raw, marker_label, marker_style, is_new_marker)``.
    ``Ibid.`` / ``同上`` returns ``(None, None, None, True)`` so it starts a new
    footnote without claiming a numeric label.
    """
    value = str(text or "")
    if _IBID_RE.match(value):
        return None, None, None, True
    for declared_style, pattern in _LEADING_PATTERNS:
        match = pattern.match(value)
        if not match:
            continue
        inner = match.group(1)
        raw_token = match.group(0).strip()
        norm, inferred = normalize_marker_label(inner)
        style = "bracket" if declared_style == "bracket" else (
            inferred if inferred != "unknown" else declared_style
        )
        return raw_token, norm, style, True
    return None, None, None, False


def _native_footnote_continues(previous_text: str, previous_continues_next: bool | None,
                               next_block: Mapping[str, Any]) -> bool:
    """Apply the same positive-signal continuation rule as VLM footnotes."""
    if next_block.get("continues_previous") is False:
        return False
    next_text = str(next_block.get("text") or "").lstrip()
    if not next_text:
        return False
    _raw, _label, _style, is_new = parse_leading_footnote_marker(next_text)
    if is_new:
        return False
    if next_block.get("continues_previous") is True or previous_continues_next is True:
        return True
    prev_stripped = str(previous_text or "").rstrip()
    if prev_stripped.endswith(_CONTINUATION_TAIL_CHARS):
        return True
    prev_core = prev_stripped.rstrip(_CLOSERS).rstrip()
    if (
        prev_core
        and prev_core[-1] not in _TERMINAL_CHARS
        and not prev_core[-1].isdigit()
        and next_text[0].isalpha()
        and next_text[0].islower()
    ):
        return True
    return False


def _same_footnote_size(first: float, second: float) -> bool:
    if first <= 0 or second <= 0:
        return True
    return abs(first - second) <= max(0.8, min(first, second) * 0.12)


def _layout_source_span(block: Mapping[str, Any]) -> dict[str, Any]:
    page_num = int(block.get("page_number") or 1)
    page_id = str(block.get("page_id") or f"p{page_num}")
    width = float(block.get("page_width") or 0.0)
    height = float(block.get("page_height") or 0.0)
    box = None
    if all(k in block for k in ("x0", "y0", "x1", "y1")) and width > 0 and height > 0:
        box = normalized_bbox([block["x0"], block["y0"], block["x1"], block["y1"]], width, height)
    elif isinstance(block.get("bbox"), Sequence) and len(block["bbox"]) == 4:
        raw_box = list(block["bbox"])
        if width > 0 and height > 0 and any(float(v) > 1.0 for v in raw_box):
            box = normalized_bbox(raw_box, width, height)
        else:
            box = normalized_bbox(raw_box)
    return {
        "page_id": page_id,
        "block_id": block.get("block_id"),
        "bbox": box,
    }


def collect_native_footnotes(layouts: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Collect native text-layer footnote blocks into logical footnote records.

    Multi-paragraph footnotes on the same page (no new marker, adjacent, matching
    font size) are grouped into ``paragraph_texts``.  Cross-page continuations
    merge only under explicit positive continuation signals and never swallow
    reset-numbered footnotes.
    """
    ordered = sorted(
        (dict(item) for item in (layouts or ()) if item),
        key=lambda b: (
            int(b.get("page_number") or 0),
            int(b.get("reading_order") or 0),
            float(b.get("y0") or 0.0),
        ),
    )
    # Track per-page block sequence to ensure same-page grouping requires adjacency.
    page_index_by_id: dict[str, tuple[int, int]] = {}
    per_page_pos: dict[int, int] = defaultdict(int)
    for item in ordered:
        pnum = int(item.get("page_number") or 0)
        bid = str(item.get("block_id") or "")
        if bid:
            page_index_by_id[bid] = (pnum, per_page_pos[pnum])
        per_page_pos[pnum] += 1

    fn_blocks = [
        item for item in ordered
        if (item.get("role") == "footnote" or item.get("type") == "footnote")
        and str(item.get("text") or "").strip()
    ]
    if not fn_blocks:
        return []

    collected: list[dict[str, Any]] = []
    per_page_counter: dict[int, int] = defaultdict(int)
    last_meta: dict[str, Any] | None = None

    for block in fn_blocks:
        text = str(block.get("text") or "").strip()
        pnum = int(block.get("page_number") or 1)
        page_id = f"p{pnum}"
        bid = str(block.get("block_id") or "")
        size = float(block.get("font_size") or 0.0)
        span = _layout_source_span(block)
        raw_marker, label, style, is_new = parse_leading_footnote_marker(text)

        merged = False
        if collected and last_meta is not None and not is_new:
            prev_item = collected[-1]
            prev_pnum = last_meta["page_number"]
            if pnum == prev_pnum:
                prev_pos = page_index_by_id.get(last_meta["block_id"], (pnum, -10))[1]
                curr_pos = page_index_by_id.get(bid, (pnum, -1))[1]
                adjacent = (curr_pos == prev_pos + 1) if (prev_pos >= 0 and curr_pos >= 0) else True
                if adjacent and _same_footnote_size(last_meta["font_size"], size):
                    prev_item["block_ids"].append(bid)
                    prev_item["paragraph_texts"].append(text)
                    prev_item["text"] = "\n".join(prev_item["paragraph_texts"])
                    prev_item["source_spans"].append(span)
                    merged = True
            elif pnum == prev_pnum + 1:
                if _native_footnote_continues(
                    prev_item["paragraph_texts"][-1],
                    last_meta.get("continues_next"),
                    block,
                ):
                    if page_id not in prev_item["page_ids"]:
                        prev_item["page_ids"].append(page_id)
                    prev_item["block_ids"].append(bid)
                    prev_item["paragraph_texts"].append(text)
                    prev_item["text"] = "\n".join(prev_item["paragraph_texts"])
                    prev_item["source_spans"].append(span)
                    prev_item["is_continued"] = True
                    merged = True

        if not merged:
            per_page_counter[pnum] += 1
            fn_id = f"fn-{page_id}-{per_page_counter[pnum]}"
            collected.append({
                "footnote_id": fn_id,
                "marker_label": label,
                "marker_raw": raw_marker,
                "marker_style": style,
                "page_ids": [page_id],
                "block_ids": [bid] if bid else [],
                "paragraph_texts": [text],
                "text": text,
                "source_spans": [span],
                "is_continued": False,
            })

        last_meta = {
            "page_number": pnum,
            "block_id": bid,
            "font_size": size,
            "continues_next": block.get("continues_next"),
        }

    return collected


# ---------------------------------------------------------------------------
# Internal helpers for DocumentIR inspection & VLM marker scanning
# ---------------------------------------------------------------------------

def _block_page_ids(block: Mapping[str, Any]) -> list[str]:
    spans = (block.get("source_anchor") or {}).get("source_spans") or []
    return list(dict.fromkeys(str(s["page_id"]) for s in spans if s.get("page_id")))


def _block_provider(block: Mapping[str, Any]) -> str:
    return str((block.get("provenance") or {}).get("provider") or "")


def _normalize_span_bbox(raw_bbox: Any, page_info: Mapping[str, Any] | None) -> list[float] | None:
    if not isinstance(raw_bbox, Sequence) or len(raw_bbox) != 4:
        return None
    try:
        vals = [float(v) for v in raw_bbox]
    except (TypeError, ValueError):
        return None
    if any(v > 1.0 for v in vals):
        if page_info and float(page_info.get("width") or 0) > 0 and float(page_info.get("height") or 0) > 0:
            return normalized_bbox(vals, page_info["width"], page_info["height"])
        return None
    return normalized_bbox(vals)


def _collect_footnotes_from_ir_blocks(
    blocks: Sequence[Mapping[str, Any]],
    *,
    is_native: bool,
) -> list[dict[str, Any]]:
    collected: list[dict[str, Any]] = []
    per_page_counter: dict[str, int] = defaultdict(int)
    for block in blocks:
        if block.get("type") != "footnote":
            continue
        provider = _block_provider(block)
        if is_native != (provider == "native_pdf"):
            continue
        text = str(block.get("text") or "").strip()
        if not text:
            continue
        page_ids = _block_page_ids(block)
        if not page_ids:
            continue
        first_page = page_ids[0]
        per_page_counter[first_page] += 1
        raw_marker, label, style, _is_new = parse_leading_footnote_marker(text)
        prefix = "fn" if is_native else "vfn"
        collected.append({
            "footnote_id": f"{prefix}-{first_page}-{per_page_counter[first_page]}",
            "marker_label": label,
            "marker_raw": raw_marker,
            "marker_style": style,
            "page_ids": page_ids,
            "block_ids": [str(block["block_id"])],
            "paragraph_texts": [text],
            "text": text,
            "source_spans": list((block.get("source_anchor") or {}).get("source_spans") or []),
            "is_continued": len(page_ids) > 1,
        })
    return collected


def _is_math_superscript_context(text: str, start: int) -> bool:
    if start <= 0:
        return True
    prev_char = text[start - 1]
    if prev_char in ".?!;:,。！？；：”’\"」』）)]":
        return False
    if prev_char.isdigit():
        return True
    word_match = re.search(r"([A-Za-z]+)$", text[:start])
    if word_match and word_match.group(1).lower() in _MATH_UNIT_PREFIXES:
        return True
    return False


def _is_excluded_post_punct_digit(text: str, start: int, end: int) -> bool:
    # Exclude decimals (3.1) and versions (v2.1, 1.2.3)
    prefix = text[:start]
    if _DECIMAL_OR_VERSION_BEFORE_RE.search(prefix):
        return True
    if end < len(text) and text[end] == "." and end + 1 < len(text) and text[end + 1].isdigit():
        return True
    # Exclude abbreviations such as Fig. 1, Fig.1, No. 1, p. 1, Vol. 1
    abbr = _PRECEDING_WORD_DOT_RE.search(prefix)
    if abbr and abbr.group(1).lower() in _ABBREV_WORDS:
        return True
    return False


def _is_excluded_bare_digit(text: str, start: int, end: int) -> bool:
    # Exclude decimals / versions (3.1, v2.1, 1.2.3)
    prefix = text[:start]
    if _DECIMAL_OR_VERSION_BEFORE_RE.search(prefix):
        return True
    if _VERSION_PREFIX_RE.search(text[:end]) and end < len(text) and text[end] == ".":
        return True
    if end < len(text) and text[end] == "." and end + 1 < len(text) and text[end + 1].isdigit():
        return True
    abbr = _PRECEDING_WORD_DOT_RE.search(prefix)
    if abbr and abbr.group(1).lower() in _ABBREV_WORDS:
        return True
    return False


def _is_at_paragraph_or_line_start(text: str, start: int) -> bool:
    line_start = max(text.rfind("\n", 0, start), text.rfind("\r", 0, start))
    return not text[line_start + 1 : start].strip()


def _is_attached_after_word_or_sentence_punct(text: str, start: int) -> bool:
    if start <= 0 or _is_at_paragraph_or_line_start(text, start):
        return False
    prev = text[start - 1]
    if prev.isspace():
        return False
    return prev.isalpha() or prev in _SENTENCE_END_CHARS or prev in _CLOSING_ATTACH_CHARS


def _is_cjk_char(ch: str) -> bool:
    return "\u4e00" <= ch <= "\u9fff" or "\u3400" <= ch <= "\u4dbf"


def _is_followed_by_enumeration_body(text: str, start: int, end: int) -> bool:
    after = text[end:]
    if not after or after[0] in "\r\n":
        return False
    first = after[0]
    if first in _ENUM_DELIM_AFTER_CHARS:
        return True
    if first in _POST_MARKER_PUNCT_CHARS:
        return False
    prev = text[start - 1] if start > 0 else ""
    prev_is_sentence_end = prev in _SENTENCE_END_CHARS
    if first.isspace():
        rest = after.lstrip(" \t")
        if not rest or rest[0] in "\r\n":
            return False
        if prev_is_sentence_end:
            return False
        return rest[0].isupper() or _is_cjk_char(rest[0])
    # Immediately followed by word/CJK/digit characters with no intervening punctuation
    if not prev_is_sentence_end and (first.isalpha() or first.isdigit()):
        return True
    return False


def _has_ascending_sequence(values: Sequence[int]) -> bool:
    for idx, val in enumerate(values):
        for later in values[idx + 1 :]:
            if later == val + 1:
                return True
    return False


def _scan_vlm_block_candidates(
    text: str,
    page_fn_labels: set[str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Scan one VLM body block for Tier-1 (explicit) and Tier-2 (uncertain/bare) footnote marks."""
    tier1: list[dict[str, Any]] = []
    tier2: list[dict[str, Any]] = []
    used_spans: list[tuple[int, int]] = []

    def overlaps(s: int, e: int) -> bool:
        return any(not (e <= us or s >= ue) for us, ue in used_spans)

    # Pre-scan all parenthesized and circled numerals in this paragraph to detect
    # ascending enumerations like (1) ... (2) ... or ① ... ② ... even if not all
    # numbers have a corresponding footnote on the page.
    paren_matches = list(_VLM_PAREN_DIGIT_RE.finditer(text))
    paren_nums: list[int] = []
    for m in paren_matches:
        inner = m.group(1) or m.group(2) or m.group(3) or ""
        norm, _ = normalize_marker_label(inner)
        if norm.isdigit():
            paren_nums.append(int(norm))
    paren_is_series = _has_ascending_sequence(paren_nums)

    circled_matches = list(_VLM_CIRCLED_RE.finditer(text))
    circled_nums: list[int] = []
    for m in circled_matches:
        norm, _ = normalize_marker_label(m.group(1))
        if norm.isdigit():
            circled_nums.append(int(norm))
    circled_is_series = _has_ascending_sequence(circled_nums)

    # 1a. Unicode superscript digits
    for m in _VLM_SUPERSCRIPT_RE.finditer(text):
        s, e = m.start(1), m.end(1)
        norm, style = normalize_marker_label(m.group(1))
        if norm not in page_fn_labels:
            continue
        if _is_math_superscript_context(text, s):
            continue
        tier1.append({"raw": m.group(1), "normalized": norm, "style": style, "start": s, "end": e})
        used_spans.append((s, e))

    # 1b. Square / corner bracketed markers: [1], ［1］, 〔1〕, 【1】
    # Attached after word/punctuation -> Tier-1 matched; at paragraph/line start -> needs_review.
    for m in _VLM_SQUARE_BRACKET_RE.finditer(text):
        s, e = m.start(0), m.end(0)
        if overlaps(s, e):
            continue
        inner = m.group(1) or m.group(2) or m.group(3) or m.group(4) or ""
        norm, _ = normalize_marker_label(inner)
        if norm not in page_fn_labels:
            continue
        if _is_at_paragraph_or_line_start(text, s):
            tier2.append({
                "raw": m.group(0), "normalized": norm, "style": "bracket",
                "start": s, "end": e, "bare_kind": "demoted_marker",
            })
        else:
            tier1.append({"raw": m.group(0), "normalized": norm, "style": "bracket", "start": s, "end": e})
        used_spans.append((s, e))

    # 1c. Parenthesized digits: (1), （1）, ⑴-⒇
    # Strict enumeration guard: only Tier-1 when immediately attached after a word or
    # sentence-ending punctuation, NOT followed by enumeration body text, and NOT part
    # of an ascending numbered series in the same paragraph.
    for m in paren_matches:
        s, e = m.start(0), m.end(0)
        if overlaps(s, e):
            continue
        inner = m.group(1) or m.group(2) or m.group(3) or ""
        norm, _ = normalize_marker_label(inner)
        if norm not in page_fn_labels:
            continue
        can_match = (
            not paren_is_series
            and _is_attached_after_word_or_sentence_punct(text, s)
            and not _is_followed_by_enumeration_body(text, s, e)
        )
        if can_match:
            tier1.append({"raw": m.group(0), "normalized": norm, "style": "bracket", "start": s, "end": e})
        else:
            tier2.append({
                "raw": m.group(0), "normalized": norm, "style": "bracket",
                "start": s, "end": e, "bare_kind": "demoted_marker",
            })
        used_spans.append((s, e))

    # 1c'. Parenthesized symbols: (*), (†), etc.
    for m in _VLM_PAREN_SYMBOL_RE.finditer(text):
        s, e = m.start(0), m.end(0)
        if overlaps(s, e):
            continue
        inner = m.group(1) or m.group(2) or ""
        norm, _ = normalize_marker_label(inner)
        if norm not in page_fn_labels:
            continue
        if _is_at_paragraph_or_line_start(text, s):
            tier2.append({
                "raw": m.group(0), "normalized": norm, "style": "bracket",
                "start": s, "end": e, "bare_kind": "demoted_marker",
            })
        else:
            tier1.append({"raw": m.group(0), "normalized": norm, "style": "bracket", "start": s, "end": e})
        used_spans.append((s, e))

    # 1d. Circled numerals: ①-⑳ (same strict enumeration guard as parenthesized digits)
    for m in circled_matches:
        s, e = m.start(1), m.end(1)
        if overlaps(s, e):
            continue
        norm, style = normalize_marker_label(m.group(1))
        if norm not in page_fn_labels:
            continue
        can_match = (
            not circled_is_series
            and _is_attached_after_word_or_sentence_punct(text, s)
            and not _is_followed_by_enumeration_body(text, s, e)
        )
        if can_match:
            tier1.append({"raw": m.group(1), "normalized": norm, "style": style, "start": s, "end": e})
        else:
            tier2.append({
                "raw": m.group(1), "normalized": norm, "style": style,
                "start": s, "end": e, "bare_kind": "demoted_marker",
            })
        used_spans.append((s, e))

    # 1e. Explicit symbols (*, †, ‡, §)
    for m in _VLM_SYMBOL_RE.finditer(text):
        s, e = m.start(1), m.end(1)
        if overlaps(s, e):
            continue
        norm, style = normalize_marker_label(m.group(1))
        if norm not in page_fn_labels:
            continue
        tier1.append({"raw": m.group(1), "normalized": norm, "style": style, "start": s, "end": e})
        used_spans.append((s, e))

    # 1f. Digit immediately after sentence/clause punctuation (excluding decimals, versions, abbrevs)
    for m in _VLM_POST_PUNCT_DIGIT_RE.finditer(text):
        s, e = m.start(1), m.end(1)
        if overlaps(s, e):
            continue
        norm, style = normalize_marker_label(m.group(1))
        if norm not in page_fn_labels:
            continue
        if _is_excluded_post_punct_digit(text, s, e):
            continue
        tier1.append({"raw": m.group(1), "normalized": norm, "style": style, "start": s, "end": e})
        used_spans.append((s, e))

    # Tier 2: bare digits attached to words (word1., COVID19., H2.) or standalone numbers.
    # These are NEVER auto-matched — only surfaced as needs_review / ambiguous.
    for kind, pattern in (("word_bare", _VLM_BARE_WORD_DIGIT_RE), ("standalone", _VLM_STANDALONE_DIGIT_RE)):
        for m in pattern.finditer(text):
            s, e = m.start(1), m.end(1)
            if overlaps(s, e):
                continue
            norm, style = normalize_marker_label(m.group(1))
            if norm not in page_fn_labels:
                continue
            if _is_excluded_bare_digit(text, s, e):
                continue
            tier2.append({
                "raw": m.group(1), "normalized": norm, "style": style,
                "start": s, "end": e, "bare_kind": kind,
            })
            used_spans.append((s, e))

    tier1.sort(key=lambda item: item["start"])
    tier2.sort(key=lambda item: item["start"])
    return tier1, tier2


# ---------------------------------------------------------------------------
# Main pure entry point
# ---------------------------------------------------------------------------

def build_footnote_links(
    document: Mapping[str, Any],
    *,
    native_footnotes: Sequence[Mapping[str, Any]] = (),
    native_layouts: Sequence[Mapping[str, Any]] = (),
    short_doc_symbol_rescue: bool = True,
) -> FootnoteLinkResult:
    """Build same-page footnote reference records for a ``DocumentIR``.

    Pure function: never mutates *document*, *native_footnotes*, or
    *native_layouts*.  Native text-layer pages and VLM/scanned pages are linked
    separately so extraction sources never cross-link.
    """
    pages_by_id = {
        str(p["page_id"]): p for p in (document.get("pages") or []) if p.get("page_id")
    }
    page_order = {
        str(p["page_id"]): int(p.get("page_index", idx))
        for idx, p in enumerate(document.get("pages") or [])
        if p.get("page_id")
    }
    blocks = list(document.get("blocks") or [])

    # Map raw block_id -> derived semantic paragraph block_id (for native PDFs).
    raw_to_derived: dict[str, str] = {}
    for block in blocks:
        bid = str(block.get("block_id") or "")
        for rel in block.get("relations") or []:
            if rel.get("type") == "derived_from" and rel.get("block_id"):
                raw_to_derived.setdefault(str(rel["block_id"]), bid)

    # 1. Gather native and VLM footnotes independently.
    if native_footnotes:
        native_fns = [dict(item) for item in native_footnotes]
    elif native_layouts:
        native_fns = collect_native_footnotes(native_layouts)
    else:
        native_fns = _collect_footnotes_from_ir_blocks(blocks, is_native=True)

    vlm_fns = _collect_footnotes_from_ir_blocks(blocks, is_native=False)

    native_fns_by_page: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for fn in native_fns:
        if fn.get("page_ids"):
            native_fns_by_page[str(fn["page_ids"][0])].append(fn)

    vlm_fns_by_page: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for fn in vlm_fns:
        if fn.get("page_ids"):
            vlm_fns_by_page[str(fn["page_ids"][0])].append(fn)

    # 2. Index raw layout superscript_candidates by block_id (for per-page rescue).
    layout_by_bid: dict[str, Mapping[str, Any]] = {}
    for item in native_layouts or ():
        bid = str(item.get("block_id") or "")
        if bid:
            layout_by_bid[bid] = item

    references: list[dict[str, Any]] = []
    block_relations: dict[str, list[dict[str, Any]]] = defaultdict(list)
    ref_seq_by_page: dict[str, int] = defaultdict(int)
    referenced_fn_ids: set[str] = set()

    def next_ref_id(page_id: str) -> str:
        idx = ref_seq_by_page[page_id]
        ref_seq_by_page[page_id] += 1
        return f"fnref-{page_id}-{idx}"

    def add_relation(bid: str | None, relation: dict[str, Any]) -> None:
        if not bid:
            return
        existing = block_relations[bid]
        if relation not in existing:
            existing.append(relation)

    # 3. Link native text-layer pages.
    native_raw_blocks = [
        b for b in blocks
        if _block_provider(b) == "native_pdf"
        and b.get("type") != "footnote"
        and not any(r.get("type") == "derived_from" for r in (b.get("relations") or []))
    ]
    native_blocks_by_page: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for block in native_raw_blocks:
        pids = _block_page_ids(block)
        if pids:
            native_blocks_by_page[pids[0]].append(block)

    native_pages = sorted(
        set(native_blocks_by_page.keys()) | set(native_fns_by_page.keys()),
        key=lambda pid: page_order.get(pid, 10**9),
    )

    for page_id in native_pages:
        page_info = pages_by_id.get(page_id)
        page_fns = native_fns_by_page.get(page_id, [])
        fns_by_label: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for fn in page_fns:
            if fn.get("marker_label"):
                fns_by_label[str(fn["marker_label"])].append(fn)
        page_fn_labels = set(fns_by_label.keys())

        for block in native_blocks_by_page.get(page_id, []):
            raw_bid = str(block.get("block_id") or "")
            source_bid = raw_to_derived.get(raw_bid, raw_bid)
            marks = list(block.get("marks") or [])
            seen_keys: set[tuple[str, int]] = set()
            seen_bboxes: set[tuple[str, tuple[float, ...]]] = set()
            candidates: list[dict[str, Any]] = []

            for m in marks:
                raw_text = str(m.get("text") or "").strip()
                norm, style = normalize_marker_label(raw_text)
                if not norm:
                    continue
                offset = int(m.get("text_offset", m.get("char_start", 0)) or 0)
                norm_box = _normalize_span_bbox(m.get("bbox"), page_info)
                seen_keys.add((norm, offset))
                if norm_box is not None:
                    seen_bboxes.add((norm, tuple(round(v, 3) for v in norm_box)))
                candidates.append({
                    "raw": raw_text,
                    "normalized": norm,
                    "style": style,
                    "char_start": offset,
                    "char_end": offset,
                    "bbox": norm_box,
                })

            # Per-page rescue (short doc >=1 marker & symbols *†‡§): ONLY on pages
            # that actually carry a matching bottom footnote, never affecting other pages.
            # When ``marks`` is already populated on this block, numeric markers were
            # already stripped into ``marks``, so only rescue non-duplicate symbols.
            if short_doc_symbol_rescue and page_fn_labels:
                raw_layout = layout_by_bid.get(raw_bid) or {}
                sup_cands = list(raw_layout.get("superscript_candidates") or [])
                if sup_cands:
                    for cand in sup_cands:
                        raw_text = str(cand.get("text") or "").strip()
                        norm, style = normalize_marker_label(raw_text)
                        if norm not in page_fn_labels:
                            continue
                        if marks and style != "symbol":
                            continue
                        offset = int(cand.get("text_offset", cand.get("char_start", 0)) or 0)
                        norm_box = _normalize_span_bbox(cand.get("bbox"), page_info)
                        box_key = (norm, tuple(round(v, 3) for v in norm_box)) if norm_box is not None else None
                        if (norm, offset) in seen_keys or (box_key is not None and box_key in seen_bboxes):
                            continue
                        seen_keys.add((norm, offset))
                        if box_key is not None:
                            seen_bboxes.add(box_key)
                        candidates.append({
                            "raw": raw_text,
                            "normalized": norm,
                            "style": style,
                            "char_start": offset,
                            "char_end": offset + len(raw_text),
                            "bbox": norm_box,
                        })
                elif raw_layout.get("superscript_markers"):
                    for raw_text in raw_layout.get("superscript_markers") or []:
                        norm, style = normalize_marker_label(str(raw_text))
                        if norm not in page_fn_labels:
                            continue
                        if any(k[0] == norm for k in seen_keys):
                            continue
                        seen_keys.add((norm, 0))
                        candidates.append({
                            "raw": str(raw_text),
                            "normalized": norm,
                            "style": style,
                            "char_start": None,
                            "char_end": None,
                            "bbox": None,
                        })

            for cand in candidates:
                targets = fns_by_label.get(cand["normalized"], [])
                ref_id = next_ref_id(page_id)
                source_span = {
                    "page_id": page_id,
                    "block_id": raw_bid,
                    "char_start": cand["char_start"],
                    "char_end": cand["char_end"],
                    "bbox": cand["bbox"],
                }
                if len(targets) == 1:
                    target = targets[0]
                    fn_id = str(target["footnote_id"])
                    target_bids = list(target["block_ids"])
                    reason = "symbol_same_page" if cand["style"] == "symbol" else "exact_same_page"
                    status = "matched"
                    referenced_fn_ids.add(fn_id)
                    references.append({
                        "ref_id": ref_id,
                        "kind": "footnote",
                        "status": status,
                        "reason": reason,
                        "marker": {"raw": cand["raw"], "normalized": cand["normalized"], "style": cand["style"]},
                        "page_id": page_id,
                        "source_block_id": source_bid,
                        "source_span": source_span,
                        "target_footnote_id": fn_id,
                        "target_block_ids": target_bids,
                        "candidate_footnote_ids": [fn_id],
                        "target_placement": None,
                        "extraction_source": "native_pdf",
                    })
                    add_relation(source_bid, {
                        "type": "cites_footnote",
                        "ref_id": ref_id,
                        "target_block_id": target_bids[0] if target_bids else None,
                        "status": status,
                    })
                    for tbid in target_bids:
                        add_relation(tbid, {
                            "type": "cited_by",
                            "ref_id": ref_id,
                            "source_block_id": source_bid,
                        })
                elif len(targets) > 1:
                    cand_ids = [str(t["footnote_id"]) for t in targets]
                    referenced_fn_ids.update(cand_ids)
                    references.append({
                        "ref_id": ref_id,
                        "kind": "footnote",
                        "status": "ambiguous",
                        "reason": "ambiguous_target",
                        "marker": {"raw": cand["raw"], "normalized": cand["normalized"], "style": cand["style"]},
                        "page_id": page_id,
                        "source_block_id": source_bid,
                        "source_span": source_span,
                        "target_footnote_id": None,
                        "target_block_ids": [],
                        "candidate_footnote_ids": cand_ids,
                        "target_placement": None,
                        "extraction_source": "native_pdf",
                    })
                    add_relation(source_bid, {
                        "type": "cites_footnote",
                        "ref_id": ref_id,
                        "target_block_id": None,
                        "status": "ambiguous",
                    })
                else:
                    references.append({
                        "ref_id": ref_id,
                        "kind": "footnote",
                        "status": "needs_review",
                        "reason": "orphan_marker",
                        "marker": {"raw": cand["raw"], "normalized": cand["normalized"], "style": cand["style"]},
                        "page_id": page_id,
                        "source_block_id": source_bid,
                        "source_span": source_span,
                        "target_footnote_id": None,
                        "target_block_ids": [],
                        "candidate_footnote_ids": [],
                        "target_placement": None,
                        "extraction_source": "native_pdf",
                    })
                    add_relation(source_bid, {
                        "type": "cites_footnote",
                        "ref_id": ref_id,
                        "target_block_id": None,
                        "status": "needs_review",
                    })

        # Unreferenced native footnotes on this page.
        for fn in page_fns:
            fn_id = str(fn["footnote_id"])
            if fn_id in referenced_fn_ids:
                continue
            ref_id = next_ref_id(page_id)
            references.append({
                "ref_id": ref_id,
                "kind": "footnote",
                "status": "needs_review",
                "reason": "unreferenced_footnote",
                "marker": {
                    "raw": fn.get("marker_raw") or "",
                    "normalized": fn.get("marker_label") or "",
                    "style": fn.get("marker_style") or "unknown",
                },
                "page_id": page_id,
                "source_block_id": None,
                "source_span": None,
                "target_footnote_id": fn_id,
                "target_block_ids": list(fn.get("block_ids") or []),
                "candidate_footnote_ids": [fn_id],
                "target_placement": None,
                "extraction_source": "native_pdf",
            })

    # 4. Link VLM / scanned pages (conservative, zero prompt changes).
    vlm_body_blocks = [
        b for b in blocks
        if _block_provider(b) != "native_pdf"
        and b.get("type") in {"paragraph", "list_item", "heading", "caption"}
    ]
    vlm_blocks_by_page: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for block in vlm_body_blocks:
        for pid in _block_page_ids(block):
            vlm_blocks_by_page[pid].append(block)

    vlm_pages = sorted(
        vlm_fns_by_page.keys(),
        key=lambda pid: page_order.get(pid, 10**9),
    )
    for page_id in vlm_pages:
        page_fns = vlm_fns_by_page.get(page_id, [])
        fns_by_label: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for fn in page_fns:
            if fn.get("marker_label"):
                fns_by_label[str(fn["marker_label"])].append(fn)
        page_fn_labels = set(fns_by_label.keys())

        # Collect Tier-1 and Tier-2 candidates across all VLM body blocks on this page.
        page_tier1: list[tuple[Mapping[str, Any], dict[str, Any]]] = []
        page_tier2: list[tuple[Mapping[str, Any], dict[str, Any]]] = []
        for block in vlm_blocks_by_page.get(page_id, []):
            t1, t2 = _scan_vlm_block_candidates(str(block.get("text") or ""), page_fn_labels)
            page_tier1.extend((block, c) for c in t1)
            page_tier2.extend((block, c) for c in t2)

        tier1_labels_matched: set[str] = set()
        for block, cand in page_tier1:
            bid = str(block.get("block_id") or "")
            targets = fns_by_label.get(cand["normalized"], [])
            ref_id = next_ref_id(page_id)
            spans = (block.get("source_anchor") or {}).get("source_spans") or []
            block_bbox = next((s.get("bbox") for s in spans if s.get("page_id") == page_id), None)
            source_span = {
                "page_id": page_id,
                "block_id": bid,
                "char_start": cand["start"],
                "char_end": cand["end"],
                "bbox": block_bbox,
            }
            if len(targets) == 1:
                target = targets[0]
                fn_id = str(target["footnote_id"])
                target_bids = list(target["block_ids"])
                reason = "symbol_same_page" if cand["style"] == "symbol" else "exact_same_page"
                tier1_labels_matched.add(cand["normalized"])
                referenced_fn_ids.add(fn_id)
                references.append({
                    "ref_id": ref_id,
                    "kind": "footnote",
                    "status": "matched",
                    "reason": reason,
                    "marker": {"raw": cand["raw"], "normalized": cand["normalized"], "style": cand["style"]},
                    "page_id": page_id,
                    "source_block_id": bid,
                    "source_span": source_span,
                    "target_footnote_id": fn_id,
                    "target_block_ids": target_bids,
                    "candidate_footnote_ids": [fn_id],
                    "target_placement": None,
                    "extraction_source": "vlm",
                })
                add_relation(bid, {
                    "type": "cites_footnote",
                    "ref_id": ref_id,
                    "target_block_id": target_bids[0] if target_bids else None,
                    "status": "matched",
                })
                for tbid in target_bids:
                    add_relation(tbid, {
                        "type": "cited_by",
                        "ref_id": ref_id,
                        "source_block_id": bid,
                    })
            elif len(targets) > 1:
                cand_ids = [str(t["footnote_id"]) for t in targets]
                referenced_fn_ids.update(cand_ids)
                references.append({
                    "ref_id": ref_id,
                    "kind": "footnote",
                    "status": "ambiguous",
                    "reason": "ambiguous_target",
                    "marker": {"raw": cand["raw"], "normalized": cand["normalized"], "style": cand["style"]},
                    "page_id": page_id,
                    "source_block_id": bid,
                    "source_span": source_span,
                    "target_footnote_id": None,
                    "target_block_ids": [],
                    "candidate_footnote_ids": cand_ids,
                    "target_placement": None,
                    "extraction_source": "vlm",
                })
                add_relation(bid, {
                    "type": "cites_footnote",
                    "ref_id": ref_id,
                    "target_block_id": None,
                    "status": "ambiguous",
                })

        # Tier-2 demoted markers & bare digits: NEVER matched; emit needs_review
        # or ambiguous (never auto-linked).
        tier2_by_label: dict[str, list[tuple[Mapping[str, Any], dict[str, Any]]]] = defaultdict(list)
        for block, cand in page_tier2:
            if cand["normalized"] not in tier1_labels_matched:
                tier2_by_label[cand["normalized"]].append((block, cand))

        for label, entries in tier2_by_label.items():
            targets = fns_by_label.get(label, [])
            if not targets:
                continue
            cand_ids = [str(t["footnote_id"]) for t in targets]
            demoted_entries = [e for e in entries if e[1]["bare_kind"] == "demoted_marker"]
            word_bare_entries = [e for e in entries if e[1]["bare_kind"] == "word_bare"]
            if demoted_entries:
                emit_entries = demoted_entries
                status = "ambiguous" if len(targets) > 1 else "needs_review"
                reason = "ambiguous_target" if len(targets) > 1 else "scan_uncertain_position"
            elif word_bare_entries:
                emit_entries = word_bare_entries
                is_ambiguous = len(entries) > 1 or len(targets) > 1
                status = "ambiguous" if is_ambiguous else "needs_review"
                reason = (
                    "ambiguous_target" if len(targets) > 1
                    else "ambiguous_marker" if len(entries) > 1
                    else "scan_uncertain_position"
                )
            else:
                # If only standalone ordinary numbers exist, leave footnote unreferenced.
                continue
            referenced_fn_ids.update(cand_ids)
            for block, cand in emit_entries:
                bid = str(block.get("block_id") or "")
                ref_id = next_ref_id(page_id)
                spans = (block.get("source_anchor") or {}).get("source_spans") or []
                block_bbox = next((s.get("bbox") for s in spans if s.get("page_id") == page_id), None)
                references.append({
                    "ref_id": ref_id,
                    "kind": "footnote",
                    "status": status,
                    "reason": reason,
                    "marker": {"raw": cand["raw"], "normalized": cand["normalized"], "style": cand["style"]},
                    "page_id": page_id,
                    "source_block_id": bid,
                    "source_span": {
                        "page_id": page_id,
                        "block_id": bid,
                        "char_start": cand["start"],
                        "char_end": cand["end"],
                        "bbox": block_bbox,
                    },
                    "target_footnote_id": None,
                    "target_block_ids": [],
                    "candidate_footnote_ids": cand_ids,
                    "target_placement": None,
                    "extraction_source": "vlm",
                })
                add_relation(bid, {
                    "type": "cites_footnote",
                    "ref_id": ref_id,
                    "target_block_id": None,
                    "status": status,
                })

        for fn in page_fns:
            fn_id = str(fn["footnote_id"])
            if fn_id in referenced_fn_ids:
                continue
            ref_id = next_ref_id(page_id)
            references.append({
                "ref_id": ref_id,
                "kind": "footnote",
                "status": "needs_review",
                "reason": "unreferenced_footnote",
                "marker": {
                    "raw": fn.get("marker_raw") or "",
                    "normalized": fn.get("marker_label") or "",
                    "style": fn.get("marker_style") or "unknown",
                },
                "page_id": page_id,
                "source_block_id": None,
                "source_span": None,
                "target_footnote_id": fn_id,
                "target_block_ids": list(fn.get("block_ids") or []),
                "candidate_footnote_ids": [fn_id],
                "target_placement": None,
                "extraction_source": "vlm",
            })

    references.sort(key=lambda r: reference_sort_key(r, page_order))
    summary = {
        "matched": sum(1 for r in references if r["status"] == "matched"),
        "needs_review": sum(1 for r in references if r["status"] == "needs_review"),
        "ambiguous": sum(1 for r in references if r["status"] == "ambiguous"),
        "footnote_count": len(native_fns) + len(vlm_fns),
        "reference_count": sum(1 for r in references if r["source_block_id"] is not None),
    }
    return FootnoteLinkResult(
        references=references,
        footnote_blocks=native_fns,
        block_relations=dict(block_relations),
        summary=summary,
    )


def apply_footnote_links(document: dict[str, Any], result: FootnoteLinkResult) -> dict[str, Any]:
    """Attach computed references and block relations onto a DocumentIR in-place.

    When *result* has no references or relations, ``document['blocks']`` is left
    completely untouched so non-footnote PDFs stay verbatim identical.
    """
    document["references"] = [dict(ref) for ref in result.references]
    if not result.block_relations:
        return document
    by_id = {str(b.get("block_id") or ""): b for b in (document.get("blocks") or [])}
    for bid, rels in result.block_relations.items():
        block = by_id.get(bid)
        if block is None:
            continue
        existing = block.setdefault("relations", [])
        for rel in rels:
            if rel not in existing:
                existing.append(dict(rel))
    return document


def footnotes_with_all_referrers_excluded(
    document: Mapping[str, Any] | None,
    excluded_block_ids: Iterable[str] = (),
    *,
    excluded_segment_indices: Iterable[int] = (),
) -> list[dict[str, Any]]:
    """Dynamically compute footnotes whose every citing body block is excluded.

    Exclusion is user-mutable state and is therefore never persisted inside
    ``DocumentIR['references']``.  Legacy documents lacking ``references``
    cleanly return ``[]``.
    """
    if not isinstance(document, Mapping):
        return []
    refs = document.get("references") or []
    if not refs:
        return []

    excluded: set[str] = {str(bid) for bid in (excluded_block_ids or ()) if bid}
    t_ids = list(document.get("translation_block_ids") or [])
    for idx in excluded_segment_indices or ():
        if isinstance(idx, int) and 0 <= idx < len(t_ids):
            excluded.add(str(t_ids[idx]))

    if not excluded:
        return []

    # Also include raw block IDs derived into excluded semantic blocks.
    for block in document.get("blocks") or []:
        bid = str(block.get("block_id") or "")
        if bid in excluded:
            for rel in block.get("relations") or []:
                if rel.get("type") == "derived_from" and rel.get("block_id"):
                    excluded.add(str(rel["block_id"]))

    by_footnote: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for ref in refs:
        if ref.get("status") != "matched":
            continue
        fn_id = ref.get("target_footnote_id")
        src_bid = ref.get("source_block_id")
        if fn_id and src_bid:
            by_footnote[str(fn_id)].append(ref)

    flagged: list[dict[str, Any]] = []
    for fn_id, fn_refs in by_footnote.items():
        src_bids = [str(r["source_block_id"]) for r in fn_refs]
        if src_bids and all(bid in excluded for bid in src_bids):
            first = fn_refs[0]
            flagged.append({
                "footnote_id": fn_id,
                "page_id": first.get("page_id"),
                "target_block_ids": list(first.get("target_block_ids") or []),
                "excluded_ref_ids": [str(r["ref_id"]) for r in fn_refs],
                "excluded_source_block_ids": list(dict.fromkeys(src_bids)),
                "reason": "all_referrers_excluded",
            })
    return flagged
