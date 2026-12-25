"""Markdown source -> translated Markdown in the original format (#885).

The translation pipeline turns a Markdown document into plain-text paragraphs and
sentences.  Rebuilding DOCX/EPUB from those loses the author's Markdown syntax, so
this module writes the translations *back into the source file*: headings, list
markers, links, inline code, tables, front matter and fenced code blocks stay
byte-for-byte, and only the text that was actually translated is replaced.

Design notes
------------
* Blocks are located with ``markdown-it``'s own token map, then matched to the
  stored extraction paragraphs.  If the two sequences ever drift (a cleanup
  merge, a hand-edited source), a sequence matcher maps what it can and the
  export report lists what could not be located instead of guessing.
* Inline markup is never rebuilt from a hard-coded Markdown dialect: emphasis,
  links, code spans, images and HTML inline tokens keep their own markers, and
  the translated text is distributed over the original text runs in proportion
  to their length.  A block with no text run (an image-only paragraph) is left
  untouched.
* Fenced code blocks and front matter are opaque.  They are copied through even
  when the source has no extraction pair for them; #914 records them as
  ``verbatim_blocks`` for the DOCX/EPUB builders, and once it merges the Markdown
  exporter keeps reading them from the source syntax, so the two converge without
  a second code path.
"""
from __future__ import annotations

import codecs
import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher

from markdown_it import MarkdownIt

from folith import text_import

SUFFIXES = (".md", ".markdown")

_ORDERED_START_RE = re.compile(r"^(\d+)([.)])(\s)")
_TASK_MARKER_RE = re.compile(r"^(\[[ xX]\])[ \t]*")
_FOOTNOTE_DEF_RE = re.compile(r"^(\[\^[^\]\s]+\]:)([ \t]*)")
_FOOTNOTE_REF_RE = re.compile(r"\[\^[^\]\s]+\]")
_HTML_ENTITY_RE = re.compile(r"&(?:[A-Za-z][A-Za-z0-9]+|#\d+|#x[0-9A-Fa-f]+);")
_ASCII_PUNCT = frozenset("!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~")
_LINE_START_ESCAPE = frozenset("#>+-=*|")
_SENTENCE_PUNCT = ",.;:!?，。；：！？、"


class MarkdownExportError(RuntimeError):
    """The source cannot be exported as Markdown (wrong format / unreadable)."""


@dataclass
class _Block:
    """One Markdown block that extraction treats as a paragraph."""

    kind: str
    text: str = ""
    inline: object = None
    cells: tuple = ()
    line_map: tuple | None = None
    opaque: bool = False
    note: str = ""
    paragraph_index: int | None = None


@dataclass
class _Scan:
    blocks: list[_Block] = field(default_factory=list)
    fence_count: int = 0
    html_block_count: int = 0
    front_matter: tuple[int, int] | None = None


def markdown_export_applicable(filename, source: bytes | None = None) -> bool:
    """Whether this task/source pair can produce a Markdown original-format file."""
    name = str(filename or "").lower()
    if not name.endswith(SUFFIXES):
        return False
    return source is None or bool(source)


def _decode_source(source: bytes):
    """Decode the Markdown bytes without losing their newline style or BOM.

    ``text_import.decode_text`` normalises CRLF/CR to LF for the paragraph
    pipeline.  A Markdown original-format export must not rewrite a Windows
    file just because it was translated, so the style (and a UTF-8/UTF-16 BOM)
    is recorded here and restored after the text replacements.
    """
    encoding, bom = "utf-8", b""
    if source.startswith(codecs.BOM_UTF8):
        bom = codecs.BOM_UTF8
        try:
            text = source[len(bom):].decode("utf-8")
        except UnicodeDecodeError:
            text = text_import.decode_text(source)
    elif source.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        encoding = "utf-16-le" if source.startswith(codecs.BOM_UTF16_LE) else "utf-16-be"
        bom = codecs.BOM_UTF16_LE if encoding.endswith("le") else codecs.BOM_UTF16_BE
        try:
            text = source[len(bom):].decode(encoding)
        except UnicodeDecodeError as exc:
            raise MarkdownExportError("Markdown 源文件编码无法识别，请另存为 UTF-8。") from exc
    else:
        try:
            text = source.decode("utf-8")
        except UnicodeDecodeError:
            text = text_import.decode_text(source)
    if "\x00" in text:
        raise MarkdownExportError("Markdown 源文件包含空字符，请另存为 UTF-8 后重试。")
    newline = "\r\n" if "\r\n" in text else "\r" if "\r" in text else "\n"
    return (text.replace("\r\n", "\n").replace("\r", "\n"),
            newline, bom, encoding)


def _normalize(value: str) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _line_offsets(source: str) -> list[int]:
    lines = source.splitlines(keepends=True)
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line))
    return offsets


def _span(source: str, line_map, offsets: list[int]) -> tuple[int, int] | None:
    if not line_map:
        return None
    start = max(0, min(int(line_map[0]), len(offsets) - 1))
    end = max(start, min(int(line_map[1]), len(offsets) - 1))
    return offsets[start], offsets[end]


def _front_matter_span(source: str) -> tuple[int, int] | None:
    """Return the line span (0-based, end exclusive) of leading front matter.

    Only a delimited YAML/TOML header is treated as front matter: a document that
    merely starts with ``---`` as a thematic break (or a setext heading) stays a
    normal translatable block.  At least one ``key:``/``key =`` line is required.
    """
    lines = source.splitlines()
    if not lines or lines[0].strip() not in {"---", "+++"}:
        return None
    delimiter = lines[0].strip()
    limit = min(len(lines), 300)
    close = None
    for index in range(1, limit):
        stripped = lines[index].strip()
        if stripped == delimiter or (delimiter == "---" and stripped == "..."):
            close = index
            break
    if close is None or close <= 1:
        return None
    body = lines[1:close]
    pattern = re.compile(r"^[A-Za-z0-9_.-]+\s*[:=]")
    if not any(pattern.match(line) for line in body):
        return None
    return 0, close + 1


def _inline_text(token) -> str:
    parts: list[str] = []
    for child in getattr(token, "children", None) or ():
        kind = child.type
        if kind in {"text", "code_inline"}:
            parts.append(child.content)
        elif kind in {"s_open", "s_close"}:
            # text_import uses CommonMark without strikethrough, so raw
            # extraction keeps literal ``~~`` markers.
            parts.append(child.markup)
        elif kind in {"softbreak", "hardbreak"}:
            parts.append(" ")
    return _normalize("".join(parts))


def _html_block_paragraphs(content: str) -> list[str]:
    try:
        paragraphs, _omitted = text_import._html_paragraphs(f"<div>{content}</div>")
    except Exception:  # noqa: BLE001 - a malformed HTML block must not block the export
        return []
    return [text for text in paragraphs if str(text).strip()]


def _scan(source: str) -> _Scan:
    """Walk the Markdown tokens and collect every block extraction sees as text."""
    scan = _Scan(front_matter=_front_matter_span(source))
    tokens = MarkdownIt("commonmark").enable("table").enable("strikethrough").parse(source)
    stack: list[str] = []
    row: dict | None = None

    for token in tokens:
        kind = token.type
        if kind.endswith("_open"):
            name = kind[:-5]
            stack.append(name)
            if name == "tr":
                row = {"inlines": [], "line_map": token.map}
            continue
        if kind.endswith("_close"):
            name = kind[:-6]
            if name == "tr" and row is not None:
                cells = tuple(row["inlines"])
                cell_texts = [_inline_text(cell) for cell in cells]
                text = (" | ".join(cell_texts) + " |") if any(cell_texts) else ""
                if text and text.strip(" |"):
                    scan.blocks.append(_Block(
                        kind="table_row", text=text, cells=cells,
                        line_map=row["line_map"]))
                row = None
            if stack and stack[-1] == name:
                stack.pop()
            elif name in stack:
                while stack and stack.pop() != name:
                    pass
            continue
        if kind == "inline":
            if row is not None:
                row["inlines"].append(token)
                continue
            text = _inline_text(token)
            if not text:
                continue
            if "heading" in stack:
                block_kind = "heading"
            elif "list_item" in stack:
                block_kind = "list_item"
            else:
                block_kind = "paragraph"
            scan.blocks.append(_Block(kind=block_kind, text=text, inline=token,
                                      line_map=token.map))
        elif kind in {"fence", "code_block"}:
            scan.fence_count += 1
            scan.blocks.append(_Block(kind="code", line_map=token.map, opaque=True,
                                      note="fenced_code"))
        elif kind == "html_block":
            scan.html_block_count += 1
            for text in _html_block_paragraphs(token.content) or [""]:
                if text.strip():
                    scan.blocks.append(_Block(
                        kind="html", text=text, line_map=token.map, opaque=True,
                        note="html_block"))
        # ``hr`` and thematic breaks add no paragraph.

    if scan.front_matter:
        start, end = scan.front_matter
        for block in scan.blocks:
            if not block.line_map:
                continue
            if block.line_map[0] < end and block.line_map[1] > start:
                block.opaque = True
                block.note = "front_matter"
    return scan


def _raw_paragraphs(state: dict, source: str) -> list[str]:
    stored = (state or {}).get("source_paras")
    if stored:
        return [str(item or "") for item in stored]
    paragraphs, _unsupported, _facts = text_import.extract_text_source(
        (state or {}).get("filename") or "source.md", source.encode("utf-8"))
    return [str(item or "") for item in paragraphs]


def _align(blocks: list[_Block], raw: list[str]) -> tuple[dict[int, int], list[int], list[int]]:
    """Map block positions to extraction paragraph indexes.

    Identity is used when every text block matches the stored paragraph exactly;
    otherwise a sequence matcher recovers the unambiguous runs and reports the
    rest.  Guessing by position after a mismatch would silently write a
    translation onto the wrong paragraph.
    """
    texts = [_normalize(block.text) for block in blocks if block.text]
    wanted = [_normalize(item) for item in raw]
    indexes = [index for index, block in enumerate(blocks) if block.text]
    if len(texts) == len(wanted) and all(a == b for a, b in zip(texts, wanted)):
        return {block_index: raw_index
                for block_index, raw_index in zip(indexes, range(len(wanted)))}, [], []
    mapping: dict[int, int] = {}
    matched_raw: set[int] = set()
    matcher = SequenceMatcher(a=wanted, b=texts, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for offset in range(i2 - i1):
                mapping[indexes[j1 + offset]] = i1 + offset
                matched_raw.add(i1 + offset)
    unmatched_raw = [index for index in range(len(wanted)) if index not in matched_raw]
    unmatched_blocks = [indexes[j] for j in range(len(texts)) if indexes[j] not in mapping]
    return mapping, unmatched_raw, unmatched_blocks


def _paragraph_targets(state: dict, raw_count: int):
    """Per raw-paragraph translations, plus honest counts of what is missing."""
    pairs = [pair for pair in (state or {}).get("pairs") or [] if isinstance(pair, dict)]
    ranges = ((state or {}).get("segmentation") or {}).get("paragraph_ranges") or []
    origins = ((state or {}).get("source_cleanup") or {}).get("output_input_indices")
    targets: dict[int, str] = {}
    missing = 0
    merged: list[int] = []
    if not ranges:
        for index, pair in enumerate(pairs[:raw_count]):
            target = str(pair.get("target") or "")
            if target.strip():
                targets[index] = target
            else:
                missing += 1
        return targets, missing + max(0, raw_count - len(pairs)), merged
    for position, entry in enumerate(ranges):
        start = int((entry or {}).get("start") or 0)
        end = int((entry or {}).get("end") or 0)
        if not (0 <= start < end <= len(pairs)):
            continue
        parts = [str(pair.get("target") or "") for pair in pairs[start:end]]
        refs = origins[position] if origins and position < len(origins) else [position]
        refs = [int(ref) for ref in refs if isinstance(ref, int)]
        if not refs:
            continue
        if not parts or any(not part.strip() for part in parts):
            continue
        separators = list((entry or {}).get("separators") or [])
        text = parts[0]
        for offset in range(1, len(parts)):
            separator = separators[offset - 1] if offset - 1 < len(separators) else " "
            text += str(separator) + parts[offset]
        targets[refs[0]] = text
        merged.extend(refs[1:])
    missing += sum(1 for index in range(raw_count) if index not in targets)
    return targets, missing, merged


def _escape_plain_segment(text: str, *, line_start: bool = False) -> str:
    """Escape only characters that would alter Markdown syntax in context."""
    text = str(text or "").replace("\r", " ").replace("\n", " ")
    if line_start and text:
        match = _ORDERED_START_RE.match(text)
        if match:
            prefix = f"{match.group(1)}\\{match.group(2)}{match.group(3)}"
            return prefix + _escape_plain_segment(text[match.end():], line_start=False)
    star_count = text.count("*")
    under_count = text.count("_")
    bracket_syntax = bool(re.search(r"!\[|\]\s*[\(\[:]", text))
    out: list[str] = []
    length = len(text)
    for index, char in enumerate(text):
        prev = text[index - 1] if index > 0 else ""
        nxt = text[index + 1] if index + 1 < length else ""
        if char == "&":
            out.append("&amp;" if _HTML_ENTITY_RE.match(text, index) else "&")
        elif char == "\\":
            out.append("\\\\" if (not nxt or nxt in _ASCII_PUNCT) else "\\")
        elif char in {"`", "|"}:
            out.append("\\" + char)
        elif char == "<":
            out.append("\\<" if (nxt and (nxt.isalpha() or nxt in "/!?")) else "<")
        elif char == ">":
            out.append("\\>" if (line_start and index == 0) else ">")
        elif char == "~":
            if prev == "~" or nxt == "~":
                out.append("\\~")
            else:
                out.append("~")
        elif char == "*":
            if (line_start and index == 0) or star_count >= 2:
                out.append("\\*")
            else:
                out.append("*")
        elif char == "_":
            intraword = bool(prev and nxt and prev.isalnum() and nxt.isalnum())
            if not intraword and under_count >= 2:
                out.append("\\_")
            else:
                out.append("_")
        elif char in {"[", "]"}:
            out.append("\\" + char if bracket_syntax else char)
        elif char in _LINE_START_ESCAPE and index == 0 and line_start:
            out.append("\\" + char)
        else:
            out.append(char)
    return "".join(out)


def _escape_text(text: str, *, line_start: bool = False) -> str:
    """Escape Markdown syntax while keeping valid ``[^label]`` footnote refs intact."""
    raw = str(text or "").replace("\r", " ").replace("\n", " ")
    if "[^" not in raw:
        return _escape_plain_segment(raw, line_start=line_start)
    out: list[str] = []
    cursor = 0
    for match in _FOOTNOTE_REF_RE.finditer(raw):
        if match.start() > cursor:
            out.append(_escape_plain_segment(
                raw[cursor:match.start()], line_start=line_start and cursor == 0))
        out.append(match.group(0))
        cursor = match.end()
    if cursor < len(raw):
        out.append(_escape_plain_segment(
            raw[cursor:], line_start=line_start and cursor == 0))
    return "".join(out)


def _destination(href: str, title: str = "") -> str:
    href = str(href or "")
    escaped = href if not re.search(r"[\s<>()]", href) else f"<{href.replace('>', '%3E')}>"
    if title:
        escaped += ' "' + str(title).replace('"', "&quot;") + '"'
    return escaped


def _split_text(
    text: str,
    weights: list[int],
    *,
    before_punct_flags: list[bool] | None = None,
    prefer_sentence_end_flags: list[bool] | None = None,
) -> list[str]:
    """Distribute one translation over the original text runs, proportionally.

    Every non-empty run gets at least one character when the translation is long
    enough; an empty slice inside ``**``/``*`` markers would turn the pair into
    literal markers and change the re-imported text.
    """
    if not weights:
        return []
    if len(weights) == 1:
        return [text]
    total = sum(max(1, weight) for weight in weights)
    parts: list[str] = []
    previous = 0
    allocated = 0
    for position, weight in enumerate(weights[:-1]):
        allocated += max(1, weight)
        cut = round(len(text) * allocated / total)
        remaining_slots = len(weights) - position - 1
        floor = previous + (1 if len(text) - previous > remaining_slots else 0)
        ceiling = max(floor, len(text) - remaining_slots)
        cut = max(floor, min(ceiling, cut))
        cut_before = bool(before_punct_flags[position]) if before_punct_flags else False
        prefer_sent = bool(prefer_sentence_end_flags[position]) if prefer_sentence_end_flags else False
        cut = _snap_cut(
            text, floor, cut, high=ceiling,
            cut_before_punct=cut_before, prefer_sentence_end=prefer_sent,
        )
        cut = max(floor, min(ceiling, cut))
        parts.append(text[previous:cut])
        previous = cut
    parts.append(text[previous:])
    return parts


_TERMINAL_PUNCT = ".。!?！？"


def _snap_cut(
    text: str,
    low: int,
    cut: int,
    window: int = 20,
    *,
    high: int | None = None,
    cut_before_punct: bool = False,
    prefer_sentence_end: bool = False,
) -> int:
    """Keep a proportional cut on a word or punctuation boundary when possible."""
    upper = len(text) if high is None else min(len(text), high)
    cut = max(low, min(upper, cut))
    if cut <= low or cut >= upper:
        return cut
    if prefer_sentence_end:
        for distance in range(0, window + 1):
            for candidate in (cut - distance, cut + distance):
                if low <= candidate < upper and text[candidate] in _TERMINAL_PUNCT:
                    pos = candidate + 1
                    while pos < upper and text[pos] in _TERMINAL_PUNCT:
                        pos += 1
                    if low <= pos <= upper:
                        return pos
    # Never leave trailing sentence punctuation orphaned at the start of the next line.
    if not cut_before_punct and text[cut] in _SENTENCE_PUNCT:
        pos = cut
        while pos < upper and text[pos] in _SENTENCE_PUNCT:
            pos += 1
        return min(upper, pos)
    if text[cut - 1].isspace() or text[cut].isspace():
        return cut
    for distance in range(1, window + 1):
        for candidate in (cut - distance, cut + distance):
            if low <= candidate < len(text):
                if text[candidate].isspace():
                    pos = candidate + 1
                    if low <= pos <= upper:
                        return pos
                if text[candidate] in _SENTENCE_PUNCT:
                    pos = candidate if cut_before_punct else candidate + 1
                    if low <= pos <= upper:
                        return pos
    return cut


def _strip_protected_literal(text: str, literal: str) -> str:
    """Remove code/URL text the model repeated, so it is not shown twice."""
    literal = str(literal or "")
    if not literal.strip() or literal not in text:
        return text
    stripped = text.replace(literal, " ", 1)
    return re.sub(r"[ \t]{2,}", " ", stripped).strip() if stripped.strip() else text


def _text_slots(children) -> list[int]:
    """Indexes of text tokens that may receive translated characters."""
    slots: list[int] = []
    autolink = 0
    for index, child in enumerate(children):
        if child.type == "link_open" and child.markup == "autolink":
            autolink += 1
        elif child.type == "link_close" and child.markup == "autolink":
            autolink = max(0, autolink - 1)
        elif child.type == "text" and not autolink and child.content.strip():
            slots.append(index)
    return slots


def _strip_prefix_token(target: str, pattern: re.Pattern) -> str:
    """Strip one occurrence of a leading structural marker from translated text."""
    stripped = pattern.sub("", target, count=1)
    if stripped != target:
        return stripped
    # Also handle a translation prefix placed before the marker (e.g. "译文：[ ] item").
    embedded = re.compile(pattern.pattern.lstrip("^"))
    return embedded.sub("", target, count=1)


def _before_punct_flags(children, slots: list[int]) -> tuple[list[bool], list[bool]]:
    """For each boundary between adjacent slots, punctuation placement & break flags."""
    before_punct: list[bool] = []
    prefer_sent: list[bool] = []
    for left_idx, right_idx in zip(slots, slots[1:]):
        between = [children[k].type for k in range(left_idx + 1, right_idx)]
        has_break = any(kind in {"softbreak", "hardbreak"} for kind in between)
        if has_break:
            before_punct.append(False)
            left_text = str(children[left_idx].content or "").rstrip()
            prefer_sent.append(bool(left_text and left_text[-1] in _TERMINAL_PUNCT))
            continue
        prefer_sent.append(False)
        right_text = str(children[right_idx].content or "").lstrip()
        before_punct.append(bool(right_text and right_text[0] in _SENTENCE_PUNCT))
    return before_punct, prefer_sent


def _allocate_slots(children, slots: list[int], target: str) -> dict[int, str]:
    """Map translated text onto text slots, anchoring on preserved literals when present."""
    # Collect anchor spans in source token order:
    #   ("literal", start_idx, end_idx, literal_text) for code_inline / autolink
    #   ("strike", start_idx, end_idx, inner_slots) for ~~...~~ when target keeps ~~...~~
    anchors: list[tuple] = []
    idx = 0
    while idx < len(children):
        child = children[idx]
        if child.type == "code_inline" and child.content.strip():
            anchors.append(("literal", idx, idx + 1, child.content))
            idx += 1
            continue
        if child.type == "link_open" and child.markup == "autolink":
            end = idx + 1
            parts: list[str] = []
            while end < len(children) and not (
                children[end].type == "link_close" and children[end].markup == "autolink"
            ):
                if children[end].type == "text":
                    parts.append(children[end].content)
                end += 1
            literal = "".join(parts).strip()
            if literal:
                anchors.append(("literal", idx, end + 1, literal))
            idx = end + 1
            continue
        if child.type == "s_open":
            end = idx + 1
            inner: list[int] = []
            while end < len(children) and children[end].type != "s_close":
                if end in slots:
                    inner.append(end)
                end += 1
            if inner:
                anchors.append(("strike", idx, end + 1, inner))
            idx = end + 1
            continue
        idx += 1

    # Walk anchors and match them left-to-right in ``target`` to partition slots cleanly.
    slot_for: dict[int, str] = {}
    remaining = target
    slot_cursor = 0

    def _fill_range(slot_slice: list[int], text_piece: str) -> None:
        if not slot_slice:
            return
        cleaned = text_piece.replace("~~", "") if any(
            children[k].type == "s_open" for k in range(len(children))
        ) else text_piece
        if not cleaned.strip():
            cleaned = text_piece
        weights = [max(1, len(children[s].content.strip())) for s in slot_slice]
        flags, sent_flags = _before_punct_flags(children, slot_slice)
        slices = _split_text(
            cleaned, weights,
            before_punct_flags=flags, prefer_sentence_end_flags=sent_flags,
        )
        for s_idx, piece in zip(slot_slice, slices):
            slot_for[s_idx] = piece

    for anchor in anchors:
        kind = anchor[0]
        start_tok = anchor[1]
        before_slots = [s for s in slots[slot_cursor:] if s < start_tok]
        if kind == "literal":
            literal = anchor[3]
            pos = remaining.find(literal)
            if pos < 0:
                continue
            left_text = remaining[:pos]
            right_text = remaining[pos + len(literal):]
            if before_slots:
                _fill_range(before_slots, left_text)
                slot_cursor += len(before_slots)
            remaining = right_text
        elif kind == "strike":
            inner_slots = anchor[3]
            match = re.search(r"~~(.+?)~~", remaining)
            if match is None:
                continue
            left_text = remaining[:match.start()]
            inner_text = match.group(1)
            right_text = remaining[match.end():]
            if before_slots:
                _fill_range(before_slots, left_text)
                slot_cursor += len(before_slots)
            _fill_range(inner_slots, inner_text)
            slot_cursor += len(inner_slots)
            remaining = right_text

    tail_slots = slots[slot_cursor:]
    # Strip any unmatched protected literals so they are not duplicated.
    if tail_slots:
        for anchor in anchors:
            if anchor[0] == "literal" and anchor[1] >= (tail_slots[0] if tail_slots else 0):
                remaining = _strip_protected_literal(remaining, anchor[3])
        _fill_range(tail_slots, remaining)
    return slot_for


def _reattach_footnote_refs(rendered: str, source_refs: list[str], notes: list[str]) -> str:
    """Re-attach any source ``[^label]`` footnote references dropped by translation."""
    missing = [ref for ref in source_refs if ref not in rendered]
    if not missing:
        return rendered
    notes.append("footnote_ref_reattached")
    suffix = "".join(missing)
    tail = re.search(r"([.。!?！？]+)\s*$", rendered)
    if tail:
        return rendered[:tail.start(1)] + suffix + rendered[tail.start(1):]
    return rendered + suffix


def _render_inline(inline, target: str, notes: list[str]) -> str | None:
    """Rebuild one inline run with the translation in its text tokens."""
    children = list(getattr(inline, "children", None) or ())
    slots = _text_slots(children)
    if not slots:
        return None
    clean_target = str(target)

    # Detect and protect leading structural prefixes (task checkbox / footnote def).
    leading_prefix = ""
    first_slot_idx = slots[0]
    first_source = str(children[first_slot_idx].content or "")
    fn_def = _FOOTNOTE_DEF_RE.match(first_source)
    task_marker = None if fn_def else _TASK_MARKER_RE.match(first_source)
    if fn_def:
        leading_prefix = fn_def.group(1) + (fn_def.group(2) or " ")
        clean_target = _strip_prefix_token(clean_target, _FOOTNOTE_DEF_RE)
    elif task_marker:
        leading_prefix = task_marker.group(1) + " "
        clean_target = _strip_prefix_token(clean_target, _TASK_MARKER_RE)

    # Collect inline footnote references present in source (excluding footnote def label).
    source_fn_refs: list[str] = []
    for idx in slots:
        chunk = str(children[idx].content or "")
        if idx == first_slot_idx and fn_def:
            chunk = chunk[fn_def.end():]
        for ref in _FOOTNOTE_REF_RE.findall(chunk):
            if ref not in source_fn_refs:
                source_fn_refs.append(ref)

    if not clean_target.strip():
        clean_target = str(target)
    slot_for = _allocate_slots(children, slots, clean_target)
    # Avoid emitting empty emphasis/strikethrough wrappers (e.g. ``****`` / ``~~~~``).
    skip_wrappers: set[int] = set()
    wrapper_stack: list[tuple[str, int]] = []
    for idx, child in enumerate(children):
        if child.type in {"strong_open", "emph_open", "s_open"}:
            wrapper_stack.append((child.type[:-5], idx))
        elif child.type in {"strong_close", "emph_close", "s_close"} and wrapper_stack:
            name = child.type[:-6]
            if wrapper_stack[-1][0] == name:
                _wname, open_idx = wrapper_stack.pop()
                has_content = any(
                    str(slot_for.get(k, "")).strip()
                    for k in range(open_idx + 1, idx)
                    if k in slot_for
                )
                if not has_content:
                    skip_wrappers.add(open_idx)
                    skip_wrappers.add(idx)
                    notes.append("inline_style_omitted")
    out: list[str] = []
    links: list[object] = []
    autolink = 0
    first_text = True
    line_start = True
    for index, child in enumerate(children):
        kind = child.type
        if kind == "text":
            if index in slot_for:
                source_text = str(child.content)
                if first_text and leading_prefix:
                    out.append(leading_prefix)
                    source_body = source_text[
                        fn_def.end() if fn_def else task_marker.end():
                    ]
                    leading = ""
                    trailing = source_body[len(source_body.rstrip()):]
                    value = _escape_text(str(slot_for[index]).strip(), line_start=False)
                else:
                    leading = source_text[:len(source_text) - len(source_text.lstrip())]
                    trailing = source_text[len(source_text.rstrip()):]
                    value = _escape_text(str(slot_for[index]).strip(), line_start=line_start)
                first_text = False
                out.append(leading + value + trailing)
                line_start = False
            else:
                out.append(child.content)
                line_start = False
        elif kind == "code_inline":
            out.append(f"{child.markup}{child.content}{child.markup}")
            line_start = False
        elif kind in {"strong_open", "emph_open", "s_open"}:
            if index not in skip_wrappers:
                out.append(child.markup)
                line_start = False
        elif kind in {"strong_close", "emph_close", "s_close"}:
            if index not in skip_wrappers:
                out.append(child.markup)
                line_start = False
        elif kind == "link_open":
            if child.markup == "autolink":
                autolink += 1
                out.append("<")
            else:
                links.append(child)
                out.append("[")
            line_start = False
        elif kind == "link_close":
            if child.markup == "autolink":
                autolink = max(0, autolink - 1)
                out.append(">")
            elif links:
                opening = links.pop()
                title = str((getattr(opening, "attrs", None) or {}).get("title") or "")
                out.append("](" + _destination(
                    str((getattr(opening, "attrs", None) or {}).get("href") or ""),
                    title) + ")")
            else:
                out.append("]")
            line_start = False
        elif kind == "image":
            attrs = getattr(child, "attrs", None) or {}
            # Keep the author's alt text as written; only brackets that would
            # close the image label need escaping.
            alt = (str(child.content or "").replace("\\", "\\\\")
                   .replace("[", "\\[").replace("]", "\\]"))
            out.append("![" + alt + "](" + _destination(
                str(attrs.get("src") or ""), str(attrs.get("title") or "")) + ")")
            line_start = False
        elif kind == "softbreak":
            out.append("\n")
            line_start = True
        elif kind == "hardbreak":
            out.append("\\\n")
            line_start = True
        elif kind == "html_inline":
            out.append(child.content)
            line_start = bool(child.content.endswith("\n"))
        elif child.markup:
            out.append(child.markup)
            line_start = False
        elif child.content:
            out.append(child.content)
            line_start = False
        else:
            notes.append(f"inline token {kind} could not be serialized")
            return None
    rendered = "".join(out)
    if source_fn_refs:
        rendered = _reattach_footnote_refs(rendered, source_fn_refs, notes)
    return rendered


def _locate(source: str, offsets: list[int], block: _Block) -> tuple[int, int] | None:
    span = _span(source, block.line_map, offsets)
    if span is None or block.inline is None:
        return None
    content = str(block.inline.content or "")
    if not content.strip():
        return None
    start, end = span
    position = source.find(content, start, end)
    if position < 0:
        return None
    return position, position + len(content)


def _cell_locations(source: str, offsets: list[int], block: _Block) -> list[tuple[int, int, object]]:
    span = _span(source, block.line_map, offsets)
    if span is None or not block.cells:
        return []
    start, end = span
    cursor = start
    located: list[tuple[int, int, object]] = []
    for cell in block.cells:
        content = str(cell.content or "")
        if not content.strip():
            located.append((cursor, cursor, cell))
            continue
        position = source.find(content, cursor, end)
        if position < 0:
            return []
        located.append((position, position + len(content), cell))
        cursor = position + len(content)
    return located


def _split_table_cells(text: str) -> list[str]:
    r"""Split a table row on unescaped pipes; ``\|`` is a literal pipe."""
    cells: list[str] = []
    buffer: list[str] = []
    index = 0
    while index < len(text):
        char = text[index]
        if char == "\\" and index + 1 < len(text) and text[index + 1] == "|":
            buffer.append("|")
            index += 2
            continue
        if char == "|":
            cells.append("".join(buffer).strip())
            buffer = []
            index += 1
            continue
        buffer.append(char)
        index += 1
    cells.append("".join(buffer).strip())
    return cells


def _table_parts(target: str, count: int, notes: list[str]) -> list[str]:
    cells = _split_table_cells(str(target or "").strip())
    if cells and cells[0] == "":
        cells.pop(0)          # the row's leading pipe
    if cells and cells[-1] == "":
        cells.pop()           # the row's trailing pipe
    cells = cells or [""]
    if len(cells) == count:
        return cells
    notes.append("table_row_split")
    if len(cells) > count:
        # The translated row has more pipes than the source table has cells:
        # a cell's own ``|`` is indistinguishable from a separator. Keep the
        # extra pipes in the earlier cell(s), using the last count-1 pipes as
        # cell boundaries; the row still has exactly ``count`` cells.
        merged = [" | ".join(cells[:len(cells) - count + 1])]
        merged.extend(cells[len(cells) - count + 1:])
        return merged
    return _split_text(str(target or ""), [1] * count)


def _apply_replacements(source: str, replacements: list[tuple[int, int, str]]) -> str:
    for start, end, text in sorted(replacements, key=lambda item: item[0], reverse=True):
        source = source[:start] + text + source[end:]
    return source


def build_translation_markdown(state: dict, source: bytes) -> tuple[bytes, dict]:
    """Return the translated Markdown file and a factual export report."""
    if not source:
        raise MarkdownExportError("Markdown 原格式导出需要原始 .md 文件。")
    text, newline, bom, encoding = _decode_source(source)
    filename = str((state or {}).get("filename") or "")
    if filename and not str(filename).lower().endswith(SUFFIXES):
        raise MarkdownExportError("Markdown 原格式导出只适用于 Markdown 来源。")

    scan = _scan(text)
    offsets = _line_offsets(text)
    raw = _raw_paragraphs(state or {}, text)
    mapping, unmapped_raw, unmapped_blocks = _align(scan.blocks, raw)
    targets, missing, merged = _paragraph_targets(state or {}, len(raw))

    notes: list[str] = []
    replacements: list[tuple[int, int, str]] = []
    translated = 0
    opaque = 0
    for block_index, block in enumerate(scan.blocks):
        if not block.text:
            continue
        raw_index = mapping.get(block_index)
        if block.opaque:
            opaque += 1
            if block.note == "front_matter":
                notes.append("front_matter_preserved")
            elif block.note == "html_block":
                notes.append("html_block_preserved")
            continue
        if raw_index is None:
            continue
        target = targets.get(raw_index)
        if not target or not target.strip():
            if raw_index in merged:
                notes.append("paragraph_merged_by_cleanup")
            continue
        # Unchanged paragraph (target == source): keep original source bytes
        # verbatim so no syntax, whitespace or punctuation is altered.
        if _normalize(target) == _normalize(raw[raw_index]) or _normalize(target) == _normalize(block.text):
            translated += 1
            continue
        if block.kind == "table_row":
            parts = _table_parts(target, len(block.cells), notes)
            located = _cell_locations(text, offsets, block)
            if not located:
                notes.append("table_row_unlocated")
                continue
            row_replacements = []
            for (cell_start, cell_end, cell), part in zip(located, parts):
                replacement = _render_inline(cell, part, notes)
                if replacement is None:
                    # A cell with no text run (only inline code/an image) keeps
                    # its source content; the other cells still translate.
                    notes.append("table_cell_without_text")
                    continue
                row_replacements.append((cell_start, cell_end, replacement))
            if not row_replacements:
                notes.append("table_row_untranslated")
                continue
            replacements.extend(row_replacements)
            translated += 1
            continue
        located = _locate(text, offsets, block)
        if located is None:
            notes.append("block_unlocated")
            continue
        replacement = _render_inline(block.inline, target, notes)
        if replacement is None:
            notes.append("inline_untranslated")
            continue
        replacements.append((located[0], located[1], replacement))
        translated += 1

    output = _apply_replacements(text, replacements)
    if newline != "\n":
        output = output.replace("\n", newline)
    encoded = bom + output.encode(encoding)
    report = {
        "format": "Markdown",
        "newline": {"\r\n": "crlf", "\r": "cr", "\n": "lf"}[newline],
        "bom": bool(bom),
        "source_filename": filename,
        "paragraph_count": len(raw),
        "block_count": sum(1 for block in scan.blocks if block.text),
        "translated_block_count": translated,
        "untranslated_paragraph_count": missing,
        "opaque_paragraph_count": opaque,
        "fenced_code_blocks": scan.fence_count,
        "html_block_count": scan.html_block_count,
        "front_matter_preserved": bool(scan.front_matter),
        "mapping": "index" if not unmapped_raw and not unmapped_blocks else "partial",
        "unmapped_source_paragraphs": [index + 1 for index in unmapped_raw],
        "unmapped_blocks": [block.text[:120] for block in
                            (scan.blocks[index] for index in unmapped_blocks)],
        "structure_notes": list(dict.fromkeys(notes)),
        "rule": "只替换可译文本；标题、列表、链接、行内代码、表格、front matter 与围栏代码块"
                "保留源文件的 Markdown 语法。",
    }
    return encoded, report


def append_delivery_assets(bundle: dict, skipped_assets: dict, config: dict,
                           state: dict, source: bytes | None) -> None:
    """Attach ``translation.md`` when the Markdown delivery flag is on."""
    import json

    if not config.get("deliver_markdown"):
        return
    filename = (state or {}).get("filename", "")
    if not markdown_export_applicable(filename):
        skipped_assets["translation.md"] = (
            "Markdown 原格式导出需要 .md 来源；当前来源不是 Markdown。")
        return
    if not source:
        skipped_assets["translation.md"] = (
            "缺少原始 Markdown 文件，无法按原格式导出；请重新上传源文件。")
        return
    try:
        data, report = build_translation_markdown(state, source)
    except MarkdownExportError as exc:
        skipped_assets["translation.md"] = str(exc)
        return
    except Exception as exc:  # noqa: BLE001 - never block the other deliverables
        skipped_assets["translation.md"] = (
            f"Markdown 原格式导出失败：{type(exc).__name__}: {exc}")
        return
    bundle["translation.md"] = data
    bundle["markdown_export_report.json"] = (
        json.dumps(report, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
