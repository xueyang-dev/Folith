"""Turn recognised page lines into body paragraphs without page furniture.

Running heads and page numbers are found by *repetition across pages*, not by a
fixed distance from the paper edge: a scan with wide margins puts the running
head a fifth of the way down the page (#1230).  A removal always needs evidence
from several pages, removes only the line itself (never the block it is glued
to), and is listed in ``excluded`` so the import report can show it.

Paragraphs cut by a page break are then rejoined, with any footnote in between
placed after the completed paragraph.  Blocks without geometry are left alone.
"""
from __future__ import annotations

import re
from collections import Counter
from difflib import SequenceMatcher
from statistics import median
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

from folith.engine.ocr_config import _OCR_PAGE_NUMBER_RE
from folith.ocr_tesseract import _ocr_join_lines
from folith.textual import has_textual_content

#: A head or a page-number sequence must be seen on this many pages.
MIN_PAGES = 3
#: Repeats of one head are at most this many pages apart; recto and verso heads
#: alternate, and a chapter opening or a plate may interrupt them.
_MAX_GAP = 4
#: OCR misspells heads ("Anaiety", "Angiety"), so the comparison is fuzzy.
_SIMILAR = 0.75
#: Half-height of a confirmed band, as a share of the page height.
_BAND = 0.02
_TERMINAL = tuple(".!?:;…。！？：；")
_CLOSERS = "\"'”’»)]）】」』*†‡§°®"
_NUMBER_LIKE = re.compile(r"\W*([0-9IVXLCivxlcOoSsaBgqzZl|]{1,4})\W*")
_ROMAN = re.compile(r"[ivxlc]{1,7}", re.I)
_NOTE_MARK = re.compile(r"\d{1,2}(?!\d)|[*†‡§¹²³⁴-⁹]")
#: "CHAPTER 3", "Part Two", "Table 1. Results": the number belongs to the text.
_LABEL = re.compile(
    r"\W*(?:chapter|part|book|section|volume|vol|lecture|appendix|act|scene|table|figure|fig|plate"
    r"|chapitre|partie|kapitel|teil|cap[ií]tulo|parte|capitolo)\b\W*"
    r"(\d+|[ivxlc]+\b|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve"
    r"|(?:thir|four|fif|six|seven|eigh|nine)teen|twenty)", re.I)


class _Line:
    __slots__ = ("text", "confidence", "box", "role", "block")

    def __init__(self, text, confidence, box, block):
        self.text, self.confidence, self.box = text, confidence, box
        self.block, self.role = block, ""

    @property
    def middle(self):
        return (self.box[1] + self.box[3]) / 2

    def middle_x(self):
        return (self.box[0] + self.box[2]) / 2


class _Page:
    def __init__(self, index: int, record: Mapping[str, Any]):
        self.index = index
        self.height = float(record.get("page_height") or 0)
        self.width = float(record.get("page_width") or 0)
        self.blocks: List[List[_Line]] = []
        self.texts: List[tuple] = []  # (text, confidence) of each whole block
        self.known = self.height > 0
        self.known_blocks = 0
        for number, block in enumerate(record.get("blocks") or []):
            text = _clean(block.get("text"))
            if not text:
                continue
            box = _box(block)
            self.known_blocks += box is not None
            lines = []
            if box is not None:
                lines = [_Line(_clean(line.get("text")), line.get("confidence"), _box(line), number)
                         for line in block.get("lines") or [] if _clean(line.get("text"))]
            if not lines or any(line.box is None for line in lines):
                lines = [_Line(text, block.get("confidence"), box, number)]
            # One line carries the whole block's own text and confidence.
            if len(lines) == 1:
                lines[0].text, lines[0].confidence = text, block.get("confidence")
            self.known = self.known and box is not None
            self.blocks.append(lines)
            self.texts.append((text, block.get("confidence")))

    def lines(self) -> List[_Line]:
        return [line for lines in self.blocks for line in lines if not line.role]

    def row(self, top: bool) -> List[_Line]:
        """The remaining lines on the first (or last) printed row."""
        lines = self.lines()
        if not self.known or not lines:
            return []
        edge = min(lines, key=lambda line: line.box[1]) if top else \
            max(lines, key=lambda line: line.box[3])
        return sorted((line for line in lines if edge.box[1] <= line.middle <= edge.box[3]),
                      key=lambda line: line.box[0])


def body_paragraphs(records: Mapping[str, Mapping[str, Any]], indices: Iterable[int],
                    direction: str = "ltr") -> Dict[str, Any]:
    """Body paragraphs of the recognised pages, in reading order.

    Returns ``paragraphs`` and the parallel ``confidences``, the ``excluded``
    furniture, and ``known_blocks`` (how many blocks had usable geometry).
    """
    pages = [_Page(index, records.get(str(index)) or {}) for index in indices]
    _mark_heads(pages)
    _mark_page_numbers(pages)
    _mark_paper_edge(pages)
    # The import step drops empty and single-character blocks; dropping them here
    # keeps ``confidences`` parallel to the paragraphs the task ends up with.
    paragraphs = [item for item in _join(pages, direction)
                  if len(item["text"]) > 1 and has_textual_content(item["text"])]
    return {
        "paragraphs": [item["text"] for item in paragraphs],
        "confidences": [item["confidence"] for item in paragraphs],
        "excluded": [_excluded(page, line) for page in pages
                     for lines in page.blocks for line in lines if line.role],
        "known_blocks": sum(page.known_blocks for page in pages),
    }


# ── Furniture ────────────────────────────────────────────────────────────────

def _mark_heads(pages: Sequence[_Page]) -> None:
    """Mark running heads (first row) and running feet (last row)."""
    for top in (True, False):
        rows = []
        for page in pages:
            row = page.row(top)
            text = " ".join(line.text for line in row)
            key = _letters(text)
            if len(key) >= 4 and len(key) <= 90:
                rows.append((page, row, key, _share(page, row), _label(text)))
        groups: List[List[tuple]] = []
        for entry in rows:
            for group in groups:
                if entry[4] == group[0][4] and _similar(entry[2], group[0][2]) and abs(
                        entry[3] - median(item[3] for item in group)) <= _BAND:
                    group.append(entry)
                    break
            else:
                groups.append([entry])
        groups = [run for group in groups for run in _runs(group)]
        confirmed = [group for group in groups if _is_head_run(group)]
        bands = [median(item[3] for item in group) for group in confirmed]
        numbers = [item[0].index for group in confirmed for item in group]
        for group in confirmed:
            _mark((item[1] for item in group), "page_header" if top else "page_footer",
                  "repeated_across_pages")
        # A head seen once or twice (a short chapter, or a badly misread one)
        # still sits exactly where the confirmed heads sit.  Body text does not:
        # a full-width or sentence-like line is never taken on position alone.
        if sum(len(group) for group in confirmed) * 3 < len(rows):
            continue
        for group in groups:
            if len(group) >= MIN_PAGES:
                continue
            for page, row, _key, share, label in group:
                if label:
                    continue  # the opening page of a chapter, not its running head
                # Title pages and back matter lie outside the run of heads.
                if not min(numbers) < page.index < max(numbers):
                    continue
                text = " ".join(line.text for line in row)
                if (any(abs(share - band) <= _BAND / 2 for band in bands)
                        and not text.rstrip(_CLOSERS).endswith(_TERMINAL + (",", "-"))
                        and not _first_letter(text).islower()
                        and _is_set_apart(page, row)):
                    _mark([row], "page_header" if top else "page_footer", "running_head_position")


def _label(text: str) -> str:
    """The number in a chapter-like label, or ``""`` for any other row."""
    match = _LABEL.match(text)
    return match.group(1).casefold() if match else ""


def _runs(group: Sequence[tuple]) -> List[List[tuple]]:
    """Split repeats of one text wherever they stop being close together."""
    runs: List[List[tuple]] = []
    for entry in group:
        if runs and entry[0].index - runs[-1][-1][0].index <= _MAX_GAP:
            runs[-1].append(entry)
        else:
            runs.append([entry])
    return runs


def _is_head_run(run: Sequence[tuple]) -> bool:
    """Enough close repeats, on at least two pages in five of their range.

    A row that ends like a sentence or a speaker name ("HAMLET.") needs twice
    the evidence, because real text looks like that too.
    """
    closed = sum(row[-1].text.rstrip(_CLOSERS).endswith(_TERMINAL) for _page, row, *_ in run)
    needed = MIN_PAGES * 2 if closed * 2 > len(run) else MIN_PAGES
    span = run[-1][0].index - run[0][0].index + 1
    return len(run) >= needed and len(run) * 5 >= span * 2 and _above_different_text(run)


def _above_different_text(group: Sequence[tuple]) -> bool:
    """A head repeats while the page under it changes; identical pages prove nothing."""
    rest = {"".join(line.text for line in page.lines() if line not in row)
            for page, row, *_ in group}
    return len(rest - {""}) >= 2


def _is_set_apart(page: _Page, row: Sequence[_Line]) -> bool:
    """A title-like row: centred, or clearly not filling the text column."""
    others = [line for line in page.lines() if line not in row]
    if not others:
        return False
    left = min(line.box[0] for line in others)
    right = max(line.box[2] for line in others)
    start, end = row[0].box[0] - left, right - row[-1].box[2]
    return start > 0.05 * (right - left) and end > 0.05 * (right - left)


def _mark_page_numbers(pages: Sequence[_Page]) -> None:
    for top in (False, True):
        found = []
        for page in pages:
            for line in page.row(top):
                match = _NUMBER_LIKE.fullmatch(line.text) or _OCR_PAGE_NUMBER_RE.fullmatch(line.text)
                if match:
                    token = match.group(1) if match.re is _NUMBER_LIKE else \
                        re.search(r"\d+", line.text).group()
                    found.append((page, line, token, _share(page, [line])))
        offsets = Counter((kind, page.index - value) for page, _line, token, _ in found
                          for kind, value in _values(token))
        agreed = {key for key, count in offsets.items() if count >= MIN_PAGES}
        proven = [item for item in found
                  if any((kind, item[0].index - value) in agreed
                         for kind, value in _values(item[2]))]
        _mark(([item[1]] for item in proven), "page_number", "page_sequence")
        if not proven:
            continue
        # A misread number ("a7", "I") sits where the proven ones sit.
        for page, line, token, share in found:
            if line.role or not (re.search(r"\d", token) or _ROMAN.fullmatch(token)) \
                    or re.fullmatch(r"\d{4}", token):
                continue
            if any(abs(share - other) <= _BAND and abs(
                    line.middle_x() / page.width - known.middle_x() / known_page.width) <= 0.04
                   for known_page, known, _token, other in proven
                   if page.width and known_page.width):
                _mark([[line]], "page_number", "page_number_position")


def _mark_paper_edge(pages: Sequence[_Page]) -> None:
    """The original rule: numbers and repeated blocks close to the paper edge."""
    texts: Counter = Counter()
    blocks = []
    for page in pages:
        for lines in page.blocks:
            left = [line for line in lines if not line.role]
            if left:
                text = " ".join(line.text for line in left)
                key = re.sub(r"\d+", "#", text).casefold()
                texts[key] += 1
                blocks.append((page, left, text, key))
    threshold = max(2, int(len(pages) * 0.2 + 0.999)) if len(pages) > 1 else 99
    for page, lines, text, key in blocks:
        if lines[0].box is None:
            continue
        near_edge = (min(line.box[1] for line in lines) < page.height * 0.12
                     or max(line.box[3] for line in lines) > page.height * 0.88)
        if near_edge and _OCR_PAGE_NUMBER_RE.fullmatch(text):
            _mark([lines], "page_number", "paper_edge")
        elif near_edge and texts[key] >= threshold:
            _mark([lines], "page_furniture", "repeated_at_paper_edge")


def _mark(rows: Iterable[Iterable[_Line]], role: str, reason: str) -> None:
    for row in rows:
        for line in row:
            line.role = f"{role}:{reason}"


# ── Paragraphs ───────────────────────────────────────────────────────────────

def _join(pages: Sequence[_Page], direction: str) -> List[Dict[str, Any]]:
    heights = [line.box[3] - line.box[1] for page in pages if page.known
               for line in page.lines() if len(line.text) > 20]
    body_height = median(heights) if heights else 0
    result: List[Dict[str, Any]] = []
    previous: Optional[Dict[str, Any]] = None
    for page in pages:
        items = []
        for lines, (text, confidence) in zip(page.blocks, page.texts):
            kept = [line for line in lines if not line.role]
            if kept:
                if len(kept) < len(lines):
                    text, confidence = "", _confidence(kept)
                    for line in kept:
                        text = _ocr_join_lines(text, line.text, direction)
                items.append({"text": text, "confidence": confidence, "page": page,
                              "first": kept[0], "last": kept[-1], "lines": kept})
        if page.known:
            # Notes are the run of smaller type at the foot of the page.
            start = len(items)
            while start and _is_note(items[start - 1], body_height):
                start -= 1
            # A low last line of the text is small too.  It is no note when it
            # goes on with an open sentence, or has neither a mark nor a gap.
            while 0 < start < len(items) and not _starts_note(
                    items[start - 1], items[start], body_height):
                start += 1
            for item in items[start:]:
                item["note"] = True
        for item in items:
            if item.get("note"):
                result.append(item)
                continue
            if previous and direction != "rtl" and _continues(previous, item):
                weights = len(previous["text"]), len(item["text"])
                previous["confidence"] = _mean(
                    [previous["confidence"], item["confidence"]], weights)
                previous["text"] = _ocr_join_lines(previous["text"], item["text"], direction)
                previous.update(page=item["page"], last=item["last"])
                continue
            result.append(item)
            previous = item
    return result


def _continues(previous: Mapping[str, Any], item: Mapping[str, Any]) -> bool:
    """Whether *item* is the rest of a sentence that *previous* left open."""
    before, after = previous["page"], item["page"]
    if not (before.known and after.known) or after.index - before.index > 1:
        return False
    text = previous["text"].rstrip(_CLOSERS + "0123456789 ")
    last, first = text[-1:], item["text"].lstrip("\"'“‘«([ ")[:1]
    if last.lower() == last.upper() and last not in "-‐‑—–,":
        return False  # finished sentence, or a script without letter case
    if not _fills_line(previous["last"], before) and last not in "-‐‑":
        return False
    if first.islower():
        return True
    # "… of the || Renaissance": only a page break explains a capital here, and
    # a new paragraph would be indented.
    return (before is not after and first.isupper() and last not in "-‐‑"
            and len(item["lines"]) > 1 and _starts_flush(item, after))


def _column(line: _Line, page: _Page) -> tuple:
    lines = [other for other in page.lines() if other.box[0] < line.box[2]
             and other.box[2] > line.box[0]]
    return (median(sorted(other.box[0] for other in lines)[:max(1, len(lines) // 2)]),
            median(sorted((other.box[2] for other in lines), reverse=True)[:max(1, len(lines) // 2)]))


def _fills_line(line: _Line, page: _Page) -> bool:
    left, right = _column(line, page)
    return right - line.box[2] <= 0.06 * (right - left)


def _starts_flush(item: Mapping[str, Any], page: _Page) -> bool:
    first = item["first"]
    left, right = _column(first, page)
    return first.box[0] - left <= 0.015 * (right - left) and _fills_line(first, page)


def _is_note(item: Mapping[str, Any], body_height: float) -> bool:
    height = median(line.box[3] - line.box[1] for line in item["lines"])
    limit = 0.93 if _NOTE_MARK.match(item["text"]) else 0.84
    return bool(body_height) and height < limit * body_height


def _starts_note(above: Mapping[str, Any], item: Mapping[str, Any], body_height: float) -> bool:
    if _continues(above, item):
        return False
    return bool(_NOTE_MARK.match(item["text"])) or (
        item["first"].box[1] - above["last"].box[3] > 0.6 * body_height)


# ── Small helpers ────────────────────────────────────────────────────────────

def _clean(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _box(item: Mapping[str, Any]) -> Optional[List[float]]:
    box = item.get("bbox_pdf")
    if not box or item.get("geometry_known") is False:
        return None
    return [float(value) for value in box]


def _letters(text: str) -> str:
    return "".join(char for char in text.casefold() if char.isalpha())


def _first_letter(text: str) -> str:
    return next((char for char in text if char.isalpha()), "")


def _similar(left: str, right: str) -> bool:
    if left == right:
        return True
    matcher = SequenceMatcher(None, left, right, autojunk=False)
    return (matcher.real_quick_ratio() >= _SIMILAR and matcher.quick_ratio() >= _SIMILAR
            and matcher.ratio() >= _SIMILAR)


def _share(page: _Page, row: Sequence[_Line]) -> float:
    return sum(line.middle for line in row) / len(row) / page.height


def _values(token: str) -> List[tuple]:
    if token.isdigit():
        return [("arabic", int(token))]
    if not _ROMAN.fullmatch(token):
        return []
    digits = [{"i": 1, "v": 5, "x": 10, "l": 50, "c": 100}[char] for char in token.lower()]
    return [("roman", sum(-value if value < max(digits[place:]) else value
                          for place, value in enumerate(digits)))]


def _confidence(lines: Sequence[_Line]) -> Optional[float]:
    return _mean([line.confidence for line in lines], [1] * len(lines))


def _mean(values: Sequence[Any], weights: Sequence[float]) -> Optional[float]:
    known = [(float(value), weight) for value, weight in zip(values, weights) if value is not None]
    total = sum(weight for _value, weight in known)
    return sum(value * weight for value, weight in known) / total if total else None


def _excluded(page: _Page, line: _Line) -> Dict[str, Any]:
    role, _, reason = line.role.partition(":")
    return {
        "block_id": f"ocr-p{page.index + 1}-b{line.block}", "page_number": page.index + 1,
        "role": role, "role_reason": reason, "sample": line.text[:120],
        "bbox": dict(zip(("x0", "y0", "x1", "y1"), (round(value, 2) for value in line.box))),
    }
