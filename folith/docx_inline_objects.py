"""Keep everything in a Word paragraph that is not text when its text is replaced.

Writing a translation back rebuilds the runs of a paragraph.  Pictures,
formulas, note and comment references, page breaks, content controls and field
codes live between those runs, so they are collected first and put back after:

* objects that came before any text stay in front, the others follow the text;
* a field that starts or ends in another paragraph (a table of contents) keeps
  its half, otherwise Word is left with a broken field;
* a field inside the paragraph is put around its value again when that value can
  be found without guessing.  Otherwise, and inside links, the value stays as
  ordinary text and is counted, so the delivery notes can say so.
"""
from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
_RUN, _RPR, _TEXT, _LINK = f"{_W}r", f"{_W}rPr", f"{_W}t", f"{_W}hyperlink"
_FLD_CHAR, _FLD_TYPE, _INSTR = f"{_W}fldChar", f"{_W}fldCharType", f"{_W}instrText"
_NOTE_REF = f"{_W}footnoteReference"
#: Run content that the translated text replaces.
_TEXT_LIKE = {f"{_W}{name}" for name in (
    "t", "tab", "br", "cr", "noBreakHyphen", "softHyphen", "lastRenderedPageBreak")}
#: Put back by the caller, or without meaning once the text changed.
_NOT_COLLECTED = {f"{_W}{name}" for name in (
    "pPr", "bookmarkStart", "bookmarkEnd", "proofErr")}
#: Anchors rather than visible content; moving them needs no notice.
_SILENT = {f"{_W}{name}" for name in (
    "commentRangeStart", "commentRangeEnd", "commentReference", "fldChar", "instrText",
    "permStart", "permEnd", "annotationRef")}


def _instruction(runs) -> str:
    return " ".join("".join(
        node.text or "" for run in runs for node in run.iter(_INSTR)).split())


@dataclass
class _Field:
    head: List = field(default_factory=list)   # begin … separate
    result: str = ""
    end: Optional[object] = None

    @property
    def instruction(self) -> str:
        return _instruction(self.head)


@dataclass
class InlineObjects:
    leading: List = field(default_factory=list)
    trailing: List = field(default_factory=list)
    fields: List[_Field] = field(default_factory=list)
    #: Codes of fields inside links; the link is rebuilt around plain text.
    flattened: List[str] = field(default_factory=list)
    source_text: str = ""
    #: Visible objects that had text on both sides and now follow the text.
    moved: int = 0


def _is_text_like(node) -> bool:
    if node.tag == f"{_W}br" and node.get(f"{_W}type") in ("page", "column"):
        return False
    return node.tag in _TEXT_LIKE


def _text_of(run) -> str:
    out = []
    for node in run:
        if node.tag == _TEXT:
            out.append(node.text or "")
        elif node.tag == f"{_W}tab":
            out.append("\t")
        elif node.tag == f"{_W}noBreakHyphen":
            out.append("-")
    return "".join(out)


def _split_field_runs(run) -> List:
    """One run per child when a run mixes field codes with other content."""
    children = [node for node in run if node.tag != _RPR]
    if len(children) < 2 or not any(node.tag == _FLD_CHAR for node in children):
        return [run]
    parts = []
    for node in children:
        part = copy.deepcopy(run)
        for child in list(part):
            if child.tag != _RPR:
                part.remove(child)
        part.append(copy.deepcopy(node))
        parts.append(part)
    return parts


def _without_text(run):
    """The run's non-text content, or ``None`` when it only holds text."""
    kept = copy.deepcopy(run)
    for node in list(kept):
        if node.tag != _RPR and _is_text_like(node):
            kept.remove(node)
    kept.tail = None
    return kept if any(node.tag != _RPR for node in kept) else None


def _has_field_code(run) -> bool:
    return run.find(_FLD_CHAR) is not None or run.find(_INSTR) is not None


def _object_in(node, kept_refs: Set[str], kept_fields: Set[str]):
    """What is left of ``node`` once its text is replaced, or ``None``."""
    if node.tag == _RUN:
        note = node.find(_NOTE_REF)
        if node.find(f"{_W}footnoteRef") is not None or (
                note is not None and note.get(f"{_W}id") in kept_refs):
            return None
        return _without_text(node)
    if node.tag == f"{_W}fldSimple" and \
            (node.get(f"{_W}instr") or "").strip() in kept_fields:
        return None
    kept = copy.deepcopy(node)
    kept.tail = None
    if node.tag == _LINK:
        for run in list(kept):
            rest = run if run.tag != _RUN else (
                None if _has_field_code(run) else _without_text(run))
            if rest is None:
                kept.remove(run)
            elif rest is not run:
                kept.replace(run, rest)
        return kept if len(kept) else None
    return kept


def _is_visible(node) -> bool:
    if node.tag == _RUN:
        return any(part.tag != _RPR and part.tag not in _SILENT for part in node)
    return node.tag not in _SILENT


def _children(paragraph) -> List:
    nodes = []
    for child in paragraph:
        if child.tag in _NOT_COLLECTED or not isinstance(child.tag, str):
            continue
        if child.tag == _RUN:
            nodes.extend(_split_field_runs(child))
            continue
        if child.tag == _LINK:
            kinds = [node.get(_FLD_TYPE) for node in child.iter(_FLD_CHAR)]
            if kinds.count("begin") != kinds.count("end"):
                # Half a field inside a link: its codes must survive the link.
                for run in child.iter(_RUN):
                    nodes.extend(_split_field_runs(run))
                continue
        nodes.append(child)
    return nodes


def _field_spans(nodes) -> Tuple[List[Tuple[int, Optional[int], int]], Set[int]]:
    """Outermost complete fields, and the indexes of the codes of half fields."""
    complete, halves, stack = [], set(), []
    for index, node in enumerate(nodes):
        if node.tag != _RUN:
            continue
        code = node.find(_FLD_CHAR)
        kind = code.get(_FLD_TYPE) if code is not None else None
        if kind == "begin":
            stack.append([index, None])
        elif kind == "separate":
            if stack:
                stack[-1][1] = index
            else:
                halves.add(index)
        elif kind == "end":
            if stack:
                begin, separate = stack.pop()
                complete.append((begin, separate, index))
            else:
                halves.add(index)
    for begin, separate in stack:
        halves.update(range(begin, (begin if separate is None else separate) + 1))
        if separate is None:
            halves.update(i for i in range(begin, len(nodes))
                          if nodes[i].tag == _RUN and nodes[i].find(_INSTR) is not None)
    outermost = [span for span in complete
                 if not any(o[0] < span[0] and span[2] < o[2] for o in complete)
                 and span[0] not in halves]
    return outermost, halves


def collect(paragraph, *, kept_refs: Set[str], kept_fields: Set[str]) -> InlineObjects:
    """Collect what must survive; ``kept_*`` are already part of the new text."""
    found = InlineObjects()
    nodes = _children(paragraph)
    spans, halves = _field_spans(nodes)
    by_begin = {span[0]: span for span in spans}
    pending: List[Tuple[object, bool, int]] = []
    text: List[str] = []
    half_ends: List = []

    def keep(node, *, visible: bool) -> None:
        if any(part.strip() for part in text):
            found.trailing.append(node)
            pending.append((node, visible, len(text)))
        else:
            found.leading.append(node)

    def keep_object(node, *, half: bool = False) -> None:
        rest = _object_in(node, kept_refs, kept_fields)
        if rest is not None:
            if half:
                half_ends.append(rest)
            keep(rest, visible=_is_visible(rest))

    index = 0
    while index < len(nodes):
        node = nodes[index]
        if index in by_begin:
            begin, separate, end = by_begin[index]
            body = nodes[separate + 1:end] if separate is not None else []
            result = "".join(_text_of(run) for part in body for run in part.iter(_RUN))
            if result.strip():
                head = [part for part in map(_without_text, nodes[begin:separate + 1])
                        if part is not None]
                found.fields.append(_Field(head, result, copy.deepcopy(nodes[end])))
                for part in body:
                    if part.tag != _RUN or not _has_field_code(part):
                        keep_object(part)
                text.append(result)
            else:  # an index mark, a check box, a linked picture: nothing to translate
                for part in nodes[begin:end + 1]:
                    keep(copy.deepcopy(part), visible=False)
            index = end + 1
            continue
        index += 1
        if node.tag == f"{_W}commentRangeStart":
            found.leading.append(copy.deepcopy(node))
            continue
        # The codes of a complete field were handled above; half fields stay.
        if node.tag != _RUN or index - 1 in halves or not _has_field_code(node):
            keep_object(node, half=index - 1 in halves)
        if node.tag == _RUN:
            text.append(_text_of(node))
        elif node.tag == _LINK:
            text.append("".join(_text_of(run) for run in node.iter(_RUN)))
            if node.find(f".//{_FLD_CHAR}") is not None:
                found.flattened.append(_instruction([node]))
    found.source_text = "".join(text)
    for node, visible, position in pending:
        if not any(part.strip() for part in text[position:]):
            continue
        found.moved += visible
        code = node.find(_FLD_CHAR) if node.tag == _RUN else None
        if code is not None and code.get(_FLD_TYPE) == "end" and node in half_ends:
            # The end of a field from an earlier paragraph.  Behind the text it
            # would pull later words into that field, and Word would erase them.
            found.trailing.remove(node)
            found.leading.append(node)
    return found


def _value_pattern(value: str) -> re.Pattern:
    pattern = re.escape(value)
    if value[0].isascii() and value[0].isalnum():
        pattern = r"(?<![A-Za-z0-9])" + pattern
    if value[-1].isascii() and value[-1].isalnum():
        pattern += r"(?![A-Za-z0-9])"
    return re.compile(pattern)


def _occurrences(runs, pattern) -> List[Tuple[object, int, int]]:
    return [(run, match.start(), match.end())
            for run in runs if run.tag == _RUN
            for node in run.findall(_TEXT)
            for match in pattern.finditer(node.text or "")]


def _run_like(run, text: str):
    piece = copy.deepcopy(run)
    node = piece.find(_TEXT)
    node.text = text
    if text != text.strip():
        node.set(_XML_SPACE, "preserve")
    return piece


def _wrap_value(paragraph, body: List, item: _Field, place) -> bool:
    run, start, end = place
    if len([node for node in run if node.tag != _RPR]) != 1:
        return False
    text = run.find(_TEXT).text
    parts = [_run_like(run, text[:start])] if start else []
    parts += item.head + [_run_like(run, text[start:end]), item.end]
    if end < len(text):
        parts.append(_run_like(run, text[end:]))
    at, spot = paragraph.index(run), body.index(run)
    paragraph.remove(run)
    for offset, part in enumerate(parts):
        paragraph.insert(at + offset, part)
    body[spot:spot + 1] = parts
    return True


def table_of_contents_rows(body) -> Set:
    """Paragraphs whose text Word replaces when it updates a table of contents."""
    rows, open_codes, paragraph = set(), [], None
    for node in body.iter(f"{_W}p", _FLD_CHAR, _INSTR):
        if node.tag == f"{_W}p":
            paragraph = node
        elif node.tag == _INSTR and open_codes:
            open_codes[-1] += node.text or ""
        elif node.tag == _FLD_CHAR and node.get(_FLD_TYPE) == "begin":
            open_codes.append("")
        elif node.tag == _FLD_CHAR and node.get(_FLD_TYPE) == "end" and open_codes:
            open_codes.pop()
        if paragraph is not None and any(
                code.split()[:1] == ["TOC"] for code in open_codes):
            rows.add(paragraph)
    return rows


def restore_fields(paragraph, body: List, found: InlineObjects) -> List[str]:
    """Put fields around their values in ``body``; return those now plain text."""
    lost: List[str] = list(found.flattened)
    if len(found.fields) == 1 and body and \
            found.fields[0].result.strip() == found.source_text.strip():
        only = found.fields[0]
        at = paragraph.index(body[0])
        for offset, part in enumerate(only.head):
            paragraph.insert(at + offset, part)
        paragraph.insert(paragraph.index(body[-1]) + 1, only.end)
        return lost
    by_value: Dict[str, List[_Field]] = {}
    for item in found.fields:
        by_value.setdefault(item.result.strip(), []).append(item)
    for value, items in by_value.items():
        pattern = _value_pattern(value)
        expected = len(pattern.findall(found.source_text))
        # A translation may change the order, so equal values of different
        # fields cannot be told apart: page 2 is not figure 2.
        same = len({item.instruction for item in items}) == 1
        for order, item in enumerate(items):
            places = _occurrences(body, pattern)
            if not (same and len(items) == expected == len(places)
                    and _wrap_value(paragraph, body, item, places[order])):
                lost.append(item.instruction)
    return lost


__all__ = ["InlineObjects", "collect", "restore_fields"]
