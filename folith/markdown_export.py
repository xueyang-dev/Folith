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

from folith import text_import
from folith.markdown_source import markdown_parser
from markdown_it.common.utils import normalizeReference as _normalize_md_ref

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


def _scan(
    source: str,
    *,
    keep_footnotes: bool = True,
    env: dict | None = None,
) -> _Scan:
    """Walk the Markdown tokens and collect every block extraction sees as text."""
    scan = _Scan(front_matter=_front_matter_span(source))
    tokens = markdown_parser(keep_footnotes=keep_footnotes).enable("strikethrough").parse(
        source, {} if env is None else env,
    )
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


def _task_markdown_reading(state: dict, filename: str, source: str) -> tuple[bool, list[str]]:
    """Return ``(is_legacy_footnote_task, raw_paragraphs)`` for *state*.

    Mirrors :func:`folith.epub._text_source_for_task`: Markdown tasks created
    up to 0.9.0.1 read the file with ``keep_footnotes=False`` and therefore
    lacked single-token footnote definitions.
    """
    name = filename or "source.md"
    data = source.encode("utf-8")
    current = [
        str(item or "")
        for item in text_import.extract_text_source(name, data, keep_footnotes=True)[0]
    ]
    before = [
        str(item or "")
        for item in text_import.extract_text_source(name, data, keep_footnotes=False)[0]
    ]
    differs = [_normalize(p) for p in current] != [_normalize(p) for p in before]

    stored = (state or {}).get("source_paras")
    if stored:
        raw = [str(item or "") for item in stored]
    elif differs:
        pairs_src = [
            str(pair.get("source") or "")
            for pair in ((state or {}).get("pairs") or [])
            if isinstance(pair, dict)
        ]
        state_paras = [str(item or "") for item in ((state or {}).get("paras") or [])]
        norm_current = [_normalize(p) for p in current]
        if (
            [_normalize(p) for p in pairs_src] == norm_current
            or [_normalize(p) for p in state_paras] == norm_current
        ):
            raw = current
        else:
            raw = before
    else:
        raw = current

    is_legacy = differs and [_normalize(p) for p in raw] == [_normalize(p) for p in before]
    return is_legacy, raw


def _compile_legacy_label_pattern(bare_labels: list[str]) -> re.Pattern:
    """Compile one longest-first matcher for bracketed ``[^lbl]`` or bare ``^lbl``."""
    parts: list[str] = []
    for bare in sorted(set(bare_labels), key=len, reverse=True):
        esc = re.escape(bare)
        tail_guard = (
            r"(?![A-Za-z0-9_\]])"
            if bare[-1].isascii() and bare[-1].isalnum()
            else r"(?!\])"
        )
        parts.append(r"\[" + esc + r"\]")
        parts.append(r"(?<!\[)" + esc + tail_guard)
    return re.compile("|".join(parts))


def _is_converted_legacy_footnote(
    children: list,
    index: int,
    omitted_ref_defs: dict[str, dict],
    new_fn_refs: set[str],
) -> str | None:
    """If ``children[index:index+3]`` is a legacy footnote stripped to a link, return ``^label``."""
    if index + 2 >= len(children):
        return None
    if (
        children[index].type != "link_open"
        or children[index + 1].type != "text"
        or children[index + 2].type != "link_close"
    ):
        return None
    lbl = str(children[index + 1].content or "")
    if not lbl.startswith("^") or f"[{lbl}]" not in new_fn_refs:
        return None
    ref_def = omitted_ref_defs.get(_normalize_md_ref(lbl))
    if not ref_def:
        return None
    if str(children[index].attrGet("href") or "") != str(ref_def.get("href") or ""):
        return None
    return lbl


def _restore_legacy_footnote_refs(
    target: str,
    old_inline,
    new_inline,
    omitted_ref_defs: dict[str, dict],
) -> tuple[str, bool, set[str]]:
    """Restore bare ``^label`` markers from pre-0.9.1 tasks by exact ordinal slot.

    Compares every occurrence of each omitted footnote's ``^label`` in the old
    reading against the new reading to mark which ordinals are true footnotes vs
    homographic body text (e.g. ``m^1``).  If the translation has the exact same
    occurrence count for every affected label, restores only the footnote slots;
    otherwise leaves the entire paragraph/cell untouched and flags a mismatch.
    """
    if not target or not omitted_ref_defs:
        return target, False, set()
    new_info = _extract_source_inline(list(getattr(new_inline, "children", None) or ()))
    new_fn_refs = set(new_info["source_fn_refs"])
    if not new_fn_refs:
        return target, False, set()

    old_children = list(getattr(old_inline, "children", None) or ())
    converted_labels: list[str] = []
    idx = 0
    while idx < len(old_children):
        lbl = _is_converted_legacy_footnote(old_children, idx, omitted_ref_defs, new_fn_refs)
        if lbl is not None:
            converted_labels.append(lbl)
            idx += 3
        else:
            idx += 1
    if not converted_labels:
        return target, False, set()

    pattern = _compile_legacy_label_pattern(converted_labels)
    slots_by_label: dict[str, list[bool]] = {lbl: [] for lbl in converted_labels}
    idx = 0
    while idx < len(old_children):
        lbl = _is_converted_legacy_footnote(old_children, idx, omitted_ref_defs, new_fn_refs)
        if lbl is not None:
            slots_by_label[lbl].append(True)
            idx += 3
            continue
        ch = old_children[idx]
        if ch.type in {"text", "code_inline"}:
            content = str(ch.content or "")
            for m in pattern.finditer(content):
                tok = m.group(0)
                if not tok.startswith("[") and tok in slots_by_label:
                    slots_by_label[tok].append(False)
        idx += 1

    text = str(target)
    target_hits: dict[str, list[tuple[int, int, bool]]] = {lbl: [] for lbl in slots_by_label}
    for m in pattern.finditer(text):
        tok = m.group(0)
        is_bracketed = tok.startswith("[") and tok.endswith("]")
        lbl = tok[1:-1] if is_bracketed else tok
        if lbl in target_hits:
            target_hits[lbl].append((m.start(), m.end(), is_bracketed))

    # Validate every affected label before modifying anything (all-or-nothing per block).
    for lbl, slots in slots_by_label.items():
        hits = target_hits[lbl]
        if len(hits) != len(slots):
            return target, True, {f"[{item}]" for item in slots_by_label}
        for (_s, _e, is_bracketed), is_fn in zip(hits, slots):
            if is_bracketed and not is_fn:
                return target, True, {f"[{item}]" for item in slots_by_label}

    replacements: list[tuple[int, int, str]] = []
    for lbl, slots in slots_by_label.items():
        for (start, end, is_bracketed), is_fn in zip(target_hits[lbl], slots):
            if is_fn and not is_bracketed:
                replacements.append((start, end, f"[{lbl}]"))
    if not replacements:
        return target, False, set()
    return _apply_replacements(text, replacements), False, set()


def _reparse_inline_with_footnotes(content: str, env: dict):
    tokens = markdown_parser(keep_footnotes=True).enable("strikethrough").parseInline(
        str(content or ""), env,
    )
    return tokens[0] if tokens else None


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



_MD_VERIFY = markdown_parser().enable("strikethrough")
_BALANCED_STYLE_RE: dict[str, re.Pattern] = {
    "strong": re.compile(
        r"(?<!\*)\*\*(?!\s)(.+?)(?<!\s)\*\*(?!\*)|(?<!_)__(?!\s)(.+?)(?<!\s)__(?!_)"
    ),
    "emph": re.compile(
        r"(?<![A-Za-z0-9*])\*(?![\s*])(.+?)(?<!\s)\*(?![A-Za-z0-9*])"
        r"|(?<!\w)_(?!\s)(.+?)(?<!\s)_(?!\w)"
    ),
    "s": re.compile(r"(?<!~)~~(?!\s)(.+?)(?<!\s)~~(?!~)"),
}
_HTML_STYLE_TAGS: dict[str, tuple[str, str]] = {
    "strong": ("<strong>", "</strong>"),
    "emph": ("<em>", "</em>"),
    "s": ("<del>", "</del>"),
}
_MD_OPEN_TYPE: dict[str, str] = {
    "strong": "strong_open",
    "emph": "em_open",
    "s": "s_open",
}
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.。!?！？])\s+")


def _escape_plain_segment(
    text: str,
    *,
    line_start: bool = False,
    escape_stars: bool = True,
    escape_underscores: bool = True,
) -> str:
    """Escape characters that would alter Markdown syntax in context."""
    text = str(text or "").replace("\r", " ").replace("\n", " ")
    if line_start and text:
        match = _ORDERED_START_RE.match(text)
        if match:
            prefix = f"{match.group(1)}\\{match.group(2)}{match.group(3)}"
            return prefix + _escape_plain_segment(
                text[match.end():],
                line_start=False,
                escape_stars=escape_stars,
                escape_underscores=escape_underscores,
            )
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
            out.append("\\~" if (prev == "~" or nxt == "~") else "~")
        elif char == "*":
            if (line_start and index == 0) or (escape_stars and star_count >= 2):
                out.append("\\*")
            else:
                out.append("*")
        elif char == "_":
            intraword = bool(prev and nxt and prev.isalnum() and nxt.isalnum())
            if escape_underscores and not intraword and under_count >= 2:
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


def _escape_text(
    text: str,
    *,
    line_start: bool = False,
    escape_stars: bool = True,
    escape_underscores: bool = True,
) -> str:
    """Escape Markdown syntax while keeping valid ``[^label]`` footnote refs intact."""
    raw = str(text or "").replace("\r", " ").replace("\n", " ")
    if "[^" not in raw:
        return _escape_plain_segment(
            raw,
            line_start=line_start,
            escape_stars=escape_stars,
            escape_underscores=escape_underscores,
        )
    out: list[str] = []
    cursor = 0
    for match in _FOOTNOTE_REF_RE.finditer(raw):
        if match.start() > cursor:
            out.append(_escape_plain_segment(
                raw[cursor:match.start()],
                line_start=line_start and cursor == 0,
                escape_stars=escape_stars,
                escape_underscores=escape_underscores,
            ))
        out.append(match.group(0))
        cursor = match.end()
    if cursor < len(raw):
        out.append(_escape_plain_segment(
            raw[cursor:],
            line_start=line_start and cursor == 0,
            escape_stars=escape_stars,
            escape_underscores=escape_underscores,
        ))
    return "".join(out)


def _destination(href: str, title: str = "") -> str:
    href = str(href or "")
    escaped = href if not re.search(r"[\s<>()]", href) else f"<{href.replace('>', '%3E')}>"
    if title:
        escaped += ' "' + str(title).replace('"', "&quot;") + '"'
    return escaped


def _code_span_markdown(literal: str, preferred_markup: str = "`") -> str:
    """Format an inline code span safely using enough backticks."""
    longest = 0
    run = 0
    for ch in literal:
        if ch == "`":
            run += 1
            longest = max(longest, run)
        else:
            run = 0
    ticks = preferred_markup if len(preferred_markup) > longest else "`" * (longest + 1)
    needs_space = literal.startswith("`") or literal.endswith("`") or (
        literal.startswith(" ") and literal.endswith(" ") and literal.strip()
    )
    return f"{ticks} {literal} {ticks}" if needs_space else f"{ticks}{literal}{ticks}"


def _image_markdown(child) -> str:
    attrs = getattr(child, "attrs", None) or {}
    alt = (
        str(child.content or "")
        .replace("\\", "\\\\")
        .replace("[", "\\[")
        .replace("]", "\\]")
    )
    return "![" + alt + "](" + _destination(
        str(attrs.get("src") or ""), str(attrs.get("title") or "")
    ) + ")"


def _strip_prefix_token(target: str, pattern: re.Pattern) -> str:
    """Strip one occurrence of a leading structural marker from translated text."""
    stripped = pattern.sub("", target, count=1)
    if stripped != target:
        return stripped
    embedded = re.compile(pattern.pattern.lstrip("^"))
    return embedded.sub("", target, count=1)


def _overlaps(claimed: list[tuple[int, int, str, object]], start: int, end: int) -> bool:
    return any(s < end and start < e for s, e, _k, _p in claimed)


def _find_all_unclaimed(
    text: str,
    needle: str,
    claimed: list[tuple[int, int, str, object]],
    *,
    require_word_boundary: bool = True,
    case_insensitive_ascii: bool = False,
) -> list[tuple[int, int]]:
    """Return every non-overlapping match of *needle* inside unclaimed regions of *text*."""
    if not needle:
        return []
    pattern = re.escape(needle)
    if require_word_boundary:
        if needle[0].isascii() and needle[0].isalnum():
            pattern = r"(?<![A-Za-z0-9])" + pattern
        if needle[-1].isascii() and needle[-1].isalnum():
            pattern = pattern + r"(?![A-Za-z0-9])"
    flags = re.IGNORECASE if (case_insensitive_ascii and needle.isascii()) else 0
    hits: list[tuple[int, int]] = []
    for match in re.finditer(pattern, text, flags):
        s, e = match.start(), match.end()
        if not _overlaps(claimed, s, e):
            hits.append((s, e))
    return hits


def _find_first_unclaimed(
    text: str,
    needle: str,
    claimed: list[tuple[int, int, str, object]],
    *,
    start_from: int = 0,
    single_char_boundary: bool = False,
) -> tuple[int, int] | None:
    """Find the first unclaimed occurrence of *needle* at or after *start_from*."""
    if not needle:
        return None
    if single_char_boundary and len(needle) == 1 and needle.isascii() and needle.isalnum():
        pattern = r"(?<![A-Za-z0-9])" + re.escape(needle) + r"(?![A-Za-z0-9])"
        for match in re.finditer(pattern, text[start_from:]):
            s = start_from + match.start()
            e = start_from + match.end()
            if not _overlaps(claimed, s, e):
                return s, e
        return None
    pos = start_from
    while pos <= len(text):
        found = text.find(needle, pos)
        if found < 0:
            return None
        end = found + len(needle)
        if not _overlaps(claimed, found, end):
            return found, end
        pos = found + 1
    return None


def _extract_source_inline(children) -> dict:
    """Extract structured inline elements from a source inline token's children."""
    code_spans: list[tuple[str, str]] = []
    autolinks: list[str] = []
    links: list[dict] = []
    styles: list[dict] = []
    images: list[dict] = []
    source_fn_refs: list[str] = []
    hardbreak_count = 0
    has_text_run = False

    plain_parts: list[str] = []
    link_stack: list[dict] = []
    style_stack: list[dict] = []
    autolink_buf: list[str] | None = None

    first_text_raw = ""
    seen_any_text = False
    leading_prefix = ""
    prefix_kind = ""
    prefix_end = 0

    for child in children:
        kind = child.type
        if kind == "text" and autolink_buf is None:
            raw_content = str(child.content or "")
            if not seen_any_text and raw_content.strip():
                seen_any_text = True
                first_text_raw = raw_content
                fn_def = _FOOTNOTE_DEF_RE.match(raw_content)
                task = None if fn_def else _TASK_MARKER_RE.match(raw_content)
                if fn_def:
                    leading_prefix = fn_def.group(1) + (fn_def.group(2) or " ")
                    prefix_kind = "footnote_def"
                    prefix_end = fn_def.end()
                elif task:
                    leading_prefix = task.group(1) + " "
                    prefix_kind = "task"
                    prefix_end = task.end()
                body_part = raw_content[prefix_end:]
            else:
                body_part = raw_content
            if body_part.strip():
                has_text_run = True
            for ref in _FOOTNOTE_REF_RE.findall(body_part):
                if ref not in source_fn_refs:
                    source_fn_refs.append(ref)
            offset_start = sum(len(p) for p in plain_parts)
            plain_parts.append(body_part)
            for frame in link_stack:
                frame["parts"].append(body_part)
            for frame in style_stack:
                if frame["start"] is None and body_part.strip():
                    frame["start"] = offset_start
                frame["parts"].append(body_part)
        elif kind == "text" and autolink_buf is not None:
            autolink_buf.append(str(child.content or ""))
        elif kind == "code_inline":
            literal = str(child.content or "")
            if literal:
                code_spans.append((literal, str(child.markup or "`")))
            plain_parts.append(literal)
            for frame in link_stack:
                frame["parts"].append(literal)
            for frame in style_stack:
                frame["parts"].append(literal)
        elif kind == "link_open":
            if child.markup == "autolink":
                autolink_buf = []
            else:
                attrs = getattr(child, "attrs", None) or {}
                link_stack.append({
                    "href": str(attrs.get("href") or ""),
                    "title": str(attrs.get("title") or ""),
                    "parts": [],
                })
        elif kind == "link_close":
            if child.markup == "autolink" and autolink_buf is not None:
                url = "".join(autolink_buf).strip()
                if url:
                    autolinks.append(url)
                    plain_parts.append(url)
                autolink_buf = None
            elif link_stack:
                frame = link_stack.pop()
                text = _normalize("".join(frame["parts"]))
                if frame["href"] or text:
                    links.append({
                        "href": frame["href"],
                        "title": frame["title"],
                        "text": text,
                    })
        elif kind in {"strong_open", "em_open", "s_open"}:
            style_kind = {"strong_open": "strong", "em_open": "emph", "s_open": "s"}[kind]
            style_stack.append({
                "kind": style_kind,
                "markup": str(child.markup or ""),
                "start": None,
                "parts": [],
            })
        elif kind in {"strong_close", "em_close", "s_close"}:
            style_kind = {"strong_close": "strong", "em_close": "emph", "s_close": "s"}[kind]
            if style_stack and style_stack[-1]["kind"] == style_kind:
                frame = style_stack.pop()
                text = _normalize("".join(frame["parts"]))
                if text:
                    styles.append({
                        "kind": style_kind,
                        "markup": frame["markup"],
                        "text": text,
                        "starts_at_zero": frame["start"] == 0,
                    })
        elif kind == "image":
            images.append({
                "markdown": _image_markdown(child),
                "before_text": not has_text_run and not plain_parts,
                "after_index": len(plain_parts),
            })
        elif kind == "hardbreak":
            hardbreak_count += 1
            plain_parts.append(" ")
        elif kind == "softbreak":
            plain_parts.append(" ")

    block_plain = _normalize("".join(plain_parts))
    total_plain_len = len(plain_parts)
    for img in images:
        if img["before_text"]:
            img["pos"] = "start"
        elif img["after_index"] >= total_plain_len or not "".join(plain_parts[img["after_index"]:]).strip():
            img["pos"] = "end"
        else:
            img["pos"] = "middle"

    for lk in links:
        lk["covers_whole"] = bool(block_plain and lk["text"] == block_plain)
    for st in styles:
        st["covers_whole"] = bool(block_plain and st["text"] == block_plain)
        st["leading_colon"] = bool(
            st["starts_at_zero"] and st["text"].rstrip().endswith((":", "："))
        )

    return {
        "has_text_run": has_text_run,
        "block_plain": block_plain,
        "first_text_raw": first_text_raw,
        "leading_prefix": leading_prefix,
        "prefix_kind": prefix_kind,
        "code_spans": code_spans,
        "autolinks": autolinks,
        "links": links,
        "styles": styles,
        "images": images,
        "source_fn_refs": source_fn_refs,
        "hardbreak_count": hardbreak_count,
    }


def _md_style_token_counts(markdown_line: str) -> dict[str, int]:
    tokens = _MD_VERIFY.parseInline(markdown_line, {})
    counts = {"strong": 0, "emph": 0, "s": 0}
    if not tokens:
        return counts
    for child in getattr(tokens[0], "children", None) or ():
        if child.type == "strong_open":
            counts["strong"] += 1
        elif child.type == "em_open":
            counts["emph"] += 1
        elif child.type == "s_open":
            counts["s"] += 1
    return counts


def _inline_plain_for_verify(markdown_fragment: str) -> str:
    tokens = _MD_VERIFY.parseInline(markdown_fragment, {})
    if not tokens:
        return ""
    parts: list[str] = []
    for ch in getattr(tokens[0], "children", None) or ():
        if ch.type in {"text", "code_inline"}:
            parts.append(ch.content)
        elif ch.type in {"softbreak", "hardbreak"}:
            parts.append(" ")
    return _normalize("".join(parts))


def _verify_style_or_html(
    prefix_text: str,
    inner_escaped: str,
    suffix_text: str,
    kind: str,
    markup: str,
) -> tuple[str, bool]:
    """Wrap *inner_escaped* in Markdown markers if MarkdownIt parses it, else HTML tag.

    Returns ``(rendered_fragment, used_markdown_markers)``.
    """
    candidate = f"{markup}{inner_escaped}{markup}"
    probe = f"{prefix_text}{candidate}{suffix_text}"
    target_open = _MD_OPEN_TYPE[kind]
    target_close = target_open.replace("_open", "_close")
    tokens = _MD_VERIFY.parseInline(probe, {})
    children = getattr(tokens[0], "children", None) or () if tokens else ()
    open_tag, close_tag = _HTML_STYLE_TAGS[kind]
    expected_plain = _inline_plain_for_verify(inner_escaped)
    depth = 0
    matched_inner: list[str] = []
    for ch in children:
        if ch.type == target_open:
            depth += 1
        elif ch.type == target_close and depth > 0:
            depth -= 1
            if depth == 0:
                if _normalize("".join(matched_inner)) == expected_plain:
                    return candidate, True
                matched_inner = []
        elif depth > 0:
            if ch.type in {"text", "code_inline"}:
                matched_inner.append(ch.content)
            elif ch.type in {"softbreak", "hardbreak"}:
                matched_inner.append(" ")
    return f"{open_tag}{inner_escaped}{close_tag}", False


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


def _split_hardbreak_lines(target: str, hardbreak_count: int) -> list[str] | None:
    """Split *target* into ``hardbreak_count + 1`` lines if breaks align 1-to-1."""
    if hardbreak_count <= 0:
        return None
    if target.count("\n") == hardbreak_count:
        lines = target.split("\n")
        if all(line.strip() for line in lines):
            return lines
    sentences = [part.strip() for part in _SENTENCE_SPLIT_RE.split(target.strip()) if part.strip()]
    if len(sentences) == hardbreak_count + 1:
        return sentences
    return None


def _render_inline(
    inline,
    target: str,
    notes: list[str],
    stats: dict[str, int] | None = None,
    *,
    skip_fn_refs: set[str] | None = None,
) -> str | None:
    """Rebuild one inline block deterministically without proportional length guessing."""
    children = list(getattr(inline, "children", None) or ())
    info = _extract_source_inline(children)
    if not info["has_text_run"] and not info["block_plain"]:
        return None

    counters = stats if stats is not None else {
        "dropped_styles": 0, "dropped_strong": 0, "dropped_emph": 0, "dropped_s": 0,
        "appended_links": 0, "dropped_code": 0, "dropped_hardbreaks": 0,
    }

    clean_target = str(target or "")
    leading_prefix = info["leading_prefix"]
    if info["prefix_kind"] == "footnote_def":
        clean_target = _strip_prefix_token(clean_target, _FOOTNOTE_DEF_RE)
    elif info["prefix_kind"] == "task":
        clean_target = _strip_prefix_token(clean_target, _TASK_MARKER_RE)
    if not clean_target.strip():
        clean_target = str(target or "")

    # Hard breaks: keep only when translation has a 1-to-1 break or sentence match.
    hb_count = info["hardbreak_count"]
    if hb_count > 0:
        hb_lines = _split_hardbreak_lines(clean_target, hb_count)
        if hb_lines is None:
            counters["dropped_hardbreaks"] += hb_count
            notes.append("hardbreak_dropped")
            clean_target = clean_target.replace("\r\n", " ").replace("\r", " ").replace("\n", " ")
        else:
            clean_target = "\n".join(hb_lines)
    else:
        clean_target = clean_target.replace("\r\n", " ").replace("\r", " ").replace("\n", " ")

    claimed: list[tuple[int, int, str, object]] = []
    appended_tails: list[str] = []

    # 1. Emphasis/strong/strikethrough Rule 1: translation already carries balanced markers.
    remaining_styles = list(info["styles"])
    satisfied_indices: set[int] = set()
    source_style_kinds = {st["kind"] for st in remaining_styles}
    for kind in ("strong", "s", "emph"):
        if kind not in source_style_kinds:
            continue
        pattern = _BALANCED_STYLE_RE[kind]
        for match in pattern.finditer(clean_target):
            s, e = match.start(), match.end()
            if _overlaps(claimed, s, e):
                continue
            unmatched_idx = next(
                (i for i, st in enumerate(remaining_styles)
                 if i not in satisfied_indices and st["kind"] == kind),
                None,
            )
            if unmatched_idx is None:
                break
            raw_matched = match.group(0)
            inner_matched = next(
                (grp for grp in match.groups() if grp is not None), ""
            )
            marker_len = (len(raw_matched) - len(inner_matched)) // 2
            matched_markup = raw_matched[:marker_len] if marker_len > 0 else remaining_styles[unmatched_idx]["markup"]
            claimed.append((s, e, "passthrough_style", (kind, matched_markup, inner_matched)))
            satisfied_indices.add(unmatched_idx)

    # 2. Inline code: match each literal independently of order; identical literals left-to-right.
    last_pos_for_literal: dict[str, int] = {}
    for literal, markup in info["code_spans"]:
        start_from = last_pos_for_literal.get(literal, 0)
        wrapped = _code_span_markdown(literal, markup)
        hit = _find_first_unclaimed(
            clean_target, wrapped, claimed, start_from=start_from, single_char_boundary=False,
        )
        if hit is not None:
            claimed.append((hit[0], hit[1], "code", (literal, markup)))
            last_pos_for_literal[literal] = hit[1]
            continue
        hit = _find_first_unclaimed(
            clean_target, literal, claimed, start_from=start_from, single_char_boundary=True,
        )
        if hit is not None:
            claimed.append((hit[0], hit[1], "code", (literal, markup)))
            last_pos_for_literal[literal] = hit[1]
        else:
            counters["dropped_code"] += 1
            notes.append("inline_code_dropped")

    # 3. Autolinks: keep <url> in place if URL appears in translation, else append <url>.
    for url in info["autolinks"]:
        hit = _find_first_unclaimed(clean_target, f"<{url}>", claimed)
        if hit is None:
            hit = _find_first_unclaimed(clean_target, url, claimed)
        if hit is not None:
            claimed.append((hit[0], hit[1], "autolink", url))
        else:
            appended_tails.append(f"<{url}>")
            counters["appended_links"] += 1
            notes.append("link_appended")

    # 4. Non-autolink links: exact-once match -> whole-block -> append [↗](url "orig").
    whole_link_dest: str | None = None
    for lk in info["links"]:
        dest = _destination(lk["href"], lk["title"])
        link_text = lk["text"]
        matches = (
            _find_all_unclaimed(
                clean_target, link_text, claimed,
                require_word_boundary=True, case_insensitive_ascii=False,
            )
            if len(link_text.strip()) > 1 else []
        )
        if len(matches) == 1:
            claimed.append((matches[0][0], matches[0][1], "link", dest))
        elif lk["covers_whole"] and whole_link_dest is None and not claimed:
            whole_link_dest = dest
        else:
            tip = lk["text"] or lk["title"]
            appended_dest = _destination(lk["href"], tip)
            appended_tails.append(f"[↗]({appended_dest})")
            counters["appended_links"] += 1
            notes.append("link_appended")

    # 5. Remaining emphasis / strong / strikethrough (Rules 2-5; no guessing).
    whole_styles: list[tuple[str, str]] = []
    for idx, st in enumerate(remaining_styles):
        if idx in satisfied_indices:
            continue
        st_text = st["text"]
        # Rule 2: marked source text occurs in translation exactly once
        matches = (
            _find_all_unclaimed(
                clean_target, st_text, claimed,
                require_word_boundary=True, case_insensitive_ascii=False,
            )
            if len(st_text.strip()) > 1 else []
        )
        if len(matches) == 1:
            claimed.append((matches[0][0], matches[0][1], "style", (st["kind"], st["markup"])))
            continue
        # Rule 3: marker covers the whole block
        if st["covers_whole"]:
            whole_styles.append((st["kind"], st["markup"]))
            continue
        # Rule 4: leading label ending in a colon, translation has a colon in first 20 chars
        if st["leading_colon"]:
            head = clean_target[:20]
            colon_positions = [p for p in (head.find(":"), head.find("：")) if p >= 0]
            if colon_positions:
                c_pos = min(colon_positions)
                if not _overlaps(claimed, 0, c_pos + 1):
                    claimed.append((0, c_pos + 1, "style", (st["kind"], st["markup"])))
                    continue
        # Rule 5: drop marker, keep text untouched, count it
        counters["dropped_styles"] += 1
        kind_key = f"dropped_{st['kind']}"
        counters[kind_key] = counters.get(kind_key, 0) + 1
        notes.append("inline_style_dropped")

    claimed.sort(key=lambda item: item[0])

    # Build segments: (kind, text_or_payload) where kind=="plain" is escapable plain text.
    segments: list[tuple[str, object]] = []
    cursor = 0
    for s, e, kind, payload in claimed:
        if s > cursor:
            segments.append(("plain", clean_target[cursor:s]))
        segments.append((kind, (clean_target[s:e], payload)))
        cursor = e
    if cursor < len(clean_target):
        segments.append(("plain", clean_target[cursor:]))

    def _assemble(escape_stars: bool, escape_underscores: bool) -> tuple[str, dict[str, int]]:
        rendered_parts: list[str] = []
        style_indices: list[tuple[int, str, str, str]] = []
        at_line_start = not leading_prefix
        expected_md = {"strong": 0, "emph": 0, "s": 0}

        def _render_plain(raw_seg: str, starts_line: bool) -> str:
            if "\n" not in raw_seg:
                return _escape_text(
                    raw_seg,
                    line_start=starts_line,
                    escape_stars=escape_stars,
                    escape_underscores=escape_underscores,
                )
            sub_lines = raw_seg.split("\n")
            escaped_lines = [
                _escape_text(
                    sub,
                    line_start=(starts_line if i == 0 else True),
                    escape_stars=escape_stars,
                    escape_underscores=escape_underscores,
                )
                for i, sub in enumerate(sub_lines)
            ]
            return "\\\n".join(escaped_lines)

        for seg_kind, seg_data in segments:
            if seg_kind == "plain":
                raw_seg = str(seg_data)
                rendered_parts.append(_render_plain(raw_seg, at_line_start))
                at_line_start = raw_seg.endswith("\n")
            elif seg_kind == "passthrough_style":
                _raw_span, (st_kind, st_markup, inner_raw) = seg_data
                part_idx = len(rendered_parts)
                rendered_parts.append(f"{st_markup}{inner_raw}{st_markup}")
                style_indices.append((part_idx, inner_raw, st_kind, st_markup))
                at_line_start = False
            elif seg_kind == "code":
                _raw_span, (literal, markup) = seg_data
                rendered_parts.append(_code_span_markdown(literal, markup))
                at_line_start = False
            elif seg_kind == "autolink":
                _raw_span, url = seg_data
                rendered_parts.append(f"<{url}>")
                at_line_start = False
            elif seg_kind == "link":
                raw_span, dest = seg_data
                inner = _escape_text(
                    str(raw_span), line_start=False,
                    escape_stars=escape_stars, escape_underscores=escape_underscores,
                )
                rendered_parts.append(f"[{inner}]({dest})")
                at_line_start = False
            elif seg_kind == "style":
                raw_span, (st_kind, st_markup) = seg_data
                inner = _escape_text(
                    str(raw_span), line_start=False,
                    escape_stars=escape_stars, escape_underscores=escape_underscores,
                )
                part_idx = len(rendered_parts)
                rendered_parts.append(f"{st_markup}{inner}{st_markup}")
                style_indices.append((part_idx, inner, st_kind, st_markup))
                at_line_start = False

        # Verify each wrapped Markdown style actually parses with MarkdownIt;
        # fall back to <strong>/<em>/<del> without adding spaces if flanking fails.
        for part_idx, inner, st_kind, st_markup in style_indices:
            left_ctx = "".join(rendered_parts[:part_idx])
            right_ctx = "".join(rendered_parts[part_idx + 1:])
            wrapped, used_md = _verify_style_or_html(
                left_ctx, inner, right_ctx, st_kind, st_markup,
            )
            rendered_parts[part_idx] = wrapped
            if used_md:
                expected_md[st_kind] += 1
        return "".join(rendered_parts), expected_md

    # Final-block escaping decision: check whether unescaped mid-line * or _
    # in plain text would introduce unintended emphasis/strong tokens.
    candidate, expected_counts = _assemble(escape_stars=False, escape_underscores=False)
    actual_counts = _md_style_token_counts(candidate)
    if (actual_counts["strong"] > expected_counts["strong"]
            or actual_counts["emph"] > expected_counts["emph"]):
        no_star_cand, no_star_exp = _assemble(escape_stars=True, escape_underscores=False)
        no_star_counts = _md_style_token_counts(no_star_cand)
        if (no_star_counts["strong"] <= no_star_exp["strong"]
                and no_star_counts["emph"] <= no_star_exp["emph"]):
            candidate = no_star_cand
        else:
            candidate, _ = _assemble(escape_stars=True, escape_underscores=True)

    # Whole-block style wrappers & whole-block link
    for st_kind, st_markup in whole_styles:
        candidate, _ = _verify_style_or_html("", candidate, "", st_kind, st_markup)
    if whole_link_dest is not None:
        candidate = f"[{candidate}]({whole_link_dest})"

    # Images: preserve start/end position; middle images move to end of block (never lost).
    start_imgs = [img["markdown"] for img in info["images"] if img["pos"] == "start"]
    end_imgs = [img["markdown"] for img in info["images"] if img["pos"] != "start"]
    if start_imgs:
        candidate = " ".join(start_imgs) + " " + candidate
    if end_imgs:
        candidate = candidate + " " + " ".join(end_imgs)

    if info["source_fn_refs"]:
        active_fn_refs = (
            [ref for ref in info["source_fn_refs"] if ref not in skip_fn_refs]
            if skip_fn_refs
            else info["source_fn_refs"]
        )
        if active_fn_refs:
            candidate = _reattach_footnote_refs(candidate, active_fn_refs, notes)

    if appended_tails:
        candidate = candidate + "".join(appended_tails)

    if leading_prefix:
        candidate = leading_prefix + candidate
    return candidate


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


def _split_table_row_fallback(text: str, count: int) -> list[str]:
    """Fallback split only when a translated table row has fewer pipes than columns."""
    if count <= 1:
        return [text]
    words = text.split()
    if len(words) >= count:
        per = max(1, len(words) // count)
        parts = [" ".join(words[i * per:(i + 1) * per]) for i in range(count - 1)]
        parts.append(" ".join(words[(count - 1) * per:]))
        return parts
    return [text] + [""] * (count - 1)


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
        merged = [" | ".join(cells[:len(cells) - count + 1])]
        merged.extend(cells[len(cells) - count + 1:])
        return merged
    return _split_table_row_fallback(str(target or ""), count)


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

    is_legacy, raw = _task_markdown_reading(state or {}, filename, text)
    env_new: dict = {}
    scan_new = _scan(text, keep_footnotes=True, env=env_new)
    if is_legacy:
        env_old: dict = {}
        scan = _scan(text, keep_footnotes=False, env=env_old)
        new_refs_map = env_new.get("references") or {}
        omitted_ref_defs = {
            k: v
            for k, v in (env_old.get("references") or {}).items()
            if k not in new_refs_map
        }
        legacy_footnote_count = len(omitted_ref_defs)
        scan_new_by_span = {
            (blk.kind, tuple(blk.line_map)): blk
            for blk in scan_new.blocks
            if blk.line_map is not None
        }
    else:
        scan = scan_new
        omitted_ref_defs = {}
        legacy_footnote_count = 0
        scan_new_by_span = {}
    offsets = _line_offsets(text)
    mapping, unmapped_raw, unmapped_blocks = _align(scan.blocks, raw)
    targets, missing, merged = _paragraph_targets(state or {}, len(raw))

    notes: list[str] = []
    if legacy_footnote_count > 0:
        notes.append("legacy_footnotes_untranslated")
    stats: dict[str, int] = {
        "dropped_styles": 0,
        "dropped_strong": 0,
        "dropped_emph": 0,
        "dropped_s": 0,
        "appended_links": 0,
        "dropped_code": 0,
        "dropped_hardbreaks": 0,
        "legacy_unrestored_footnotes": 0,
    }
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
            new_blk = (
                scan_new_by_span.get((block.kind, tuple(block.line_map)))
                if (is_legacy and block.line_map is not None)
                else None
            )
            render_cells = (
                new_blk.cells
                if (new_blk is not None and len(new_blk.cells) == len(located))
                else None
            )
            row_replacements = []
            row_unrestored = False
            for cell_idx, ((cell_start, cell_end, cell), part) in enumerate(zip(located, parts)):
                if _normalize(part) == _normalize(_inline_text(cell)):
                    continue
                render_cell = cell
                render_part = part
                skip_refs: set[str] | None = None
                if is_legacy:
                    if render_cells is not None:
                        render_cell = render_cells[cell_idx]
                    else:
                        render_cell = _reparse_inline_with_footnotes(cell.content, env_new) or cell
                    render_part, mismatched, skip_refs = _restore_legacy_footnote_refs(
                        part, cell, render_cell, omitted_ref_defs,
                    )
                    if mismatched:
                        row_unrestored = True
                replacement = _render_inline(
                    render_cell, render_part, notes, stats=stats, skip_fn_refs=skip_refs,
                )
                if replacement is None:
                    notes.append("table_cell_without_text")
                    continue
                row_replacements.append((cell_start, cell_end, replacement))
            if row_unrestored:
                stats["legacy_unrestored_footnotes"] += 1
                notes.append("legacy_footnote_ref_unrestored")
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
        render_inline_tok = block.inline
        render_target = target
        skip_refs = None
        if is_legacy:
            new_blk = (
                scan_new_by_span.get((block.kind, tuple(block.line_map)))
                if block.line_map is not None
                else None
            )
            if new_blk is not None and new_blk.inline is not None:
                render_inline_tok = new_blk.inline
            else:
                render_inline_tok = (
                    _reparse_inline_with_footnotes(block.inline.content, env_new)
                    or block.inline
                )
            render_target, mismatched, skip_refs = _restore_legacy_footnote_refs(
                target, block.inline, render_inline_tok, omitted_ref_defs,
            )
            if mismatched:
                stats["legacy_unrestored_footnotes"] += 1
                notes.append("legacy_footnote_ref_unrestored")
        replacement = _render_inline(
            render_inline_tok, render_target, notes, stats=stats, skip_fn_refs=skip_refs,
        )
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
        "dropped_style_count": stats["dropped_styles"],
        "dropped_style_counts": {
            "strong": stats["dropped_strong"],
            "emph": stats["dropped_emph"],
            "s": stats["dropped_s"],
        },
        "appended_link_count": stats["appended_links"],
        "dropped_inline_code_count": stats["dropped_code"],
        "dropped_hardbreak_count": stats["dropped_hardbreaks"],
        "legacy_untranslated_footnote_count": legacy_footnote_count,
        "legacy_unrestored_footnote_count": stats["legacy_unrestored_footnotes"],
        "mapping": "index" if not unmapped_raw and not unmapped_blocks else "partial",
        "unmapped_source_paragraphs": [index + 1 for index in unmapped_raw],
        "unmapped_blocks": [block.text[:120] for block in
                            (scan.blocks[index] for index in unmapped_blocks)],
        "structure_notes": list(dict.fromkeys(notes)),
        "rule": "只替换可译文本；标题、列表、链接、行内代码、表格、front matter 与围栏代码块"
                "保留源文件的 Markdown 语法。",
    }
    return encoded, report


def append_delivery_assets(
    bundle: dict,
    skipped_assets: dict,
    config: dict,
    state: dict,
    source: bytes | None,
    renderer_notes: list | None = None,
) -> None:
    """Attach ``translation.md`` when the Markdown delivery flag is on."""
    import json

    from folith import delivery_notes as _delivery_notes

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
        json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    ).encode("utf-8")
    if renderer_notes is not None and any(
        int(report.get(k) or 0) > 0
        for k in (
            "dropped_style_count",
            "appended_link_count",
            "dropped_inline_code_count",
            "dropped_hardbreak_count",
        )
    ):
        renderer_notes.append(_delivery_notes.note(
            _delivery_notes.MARKDOWN_EXPORT_FALLBACK,
            dropped_styles=int(report.get("dropped_style_count") or 0),
            appended_links=int(report.get("appended_link_count") or 0),
            dropped_code=int(report.get("dropped_inline_code_count") or 0),
            dropped_hardbreaks=int(report.get("dropped_hardbreak_count") or 0),
        ))
    legacy_fn_count = int(report.get("legacy_untranslated_footnote_count") or 0)
    if renderer_notes is not None and legacy_fn_count > 0:
        renderer_notes.append(_delivery_notes.note(
            _delivery_notes.MARKDOWN_LEGACY_FOOTNOTES_UNTRANSLATED,
            count=legacy_fn_count,
        ))
    unrestored_fn_count = int(report.get("legacy_unrestored_footnote_count") or 0)
    if renderer_notes is not None and unrestored_fn_count > 0:
        renderer_notes.append(_delivery_notes.note(
            _delivery_notes.MARKDOWN_LEGACY_FOOTNOTE_REFS_UNRESTORED,
            count=unrestored_fn_count,
        ))
