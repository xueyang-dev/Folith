"""Detect numbering / list markers a translation added at a line start (#889).

The Run 002 evaluation found 18 bibliography segments (137–154) rendered with
``1.`` … ``18.`` prefixes although the source paragraphs had none.  Structure
was invented in the target, so the delivered bibliography no longer matched the
book's citation format.

This module is a pure text comparison: it extracts the list-marker identity at
the start of each source and target line and reports the identities the target
has but the source does not.  It does not strip, rewrite or renumber anything;
the caller records a deterministic finding and the normal review/repair path
decides what to do.

A source that already carries the same numbering (any delimiter style) is not
reported, and ordinary prose numbers (``2019 年``, ``第 1 节``, ``12.5``) are not
line markers.
"""
from __future__ import annotations

import re
from typing import List, Sequence, Tuple

from . import script_leak

Marker = Tuple[Tuple[str, str], str]
"""``((kind, identity), display_text)`` for one line-start marker."""

_CIRCLED = "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳"
_BULLETS = "•·▪◦‣●○◆◇"
_ROMAN = "ivxlcdm"
_CJK_SCRIPTS = frozenset({"han", "kana", "hangul"})

#: ``1.`` / ``1)`` / ``1、`` / ``1．`` / ``1:`` / ``1 ``.  ``1.5`` is not a marker.
_NUMBER = re.compile(r"^\s*(\d{1,3})(?:[\.\)、．:：](?!\d)|\s+)\s*")
#: ``[1]`` / ``(1)`` / ``（1）`` / ``【1】`` and the same with letters / roman.
_BRACKET = re.compile(
    r"^\s*[\[\(（【]\s*(\d{1,3}|[ivxlcdmIVXLCDM]{1,6}|[A-Za-z]|[一二三四五六七八九十百零〇]+)\s*[\]\)）】]\s*")
#: ``i.`` / ``iv)`` — Roman numerals with a sentence-style delimiter.
_ROMAN_MARKER = re.compile(r"^\s*([ivxlcdmIVXLCDM]{1,6})[\.\)]\s+")
#: ``a.`` / ``b)`` — lettered list.
_LETTER = re.compile(r"^\s*([A-Za-z])[\.\)]\s+")
#: ``一、`` / ``二．`` — Han numbering.
_HAN = re.compile(r"^\s*([一二三四五六七八九十百零〇]+)[、\.．]\s*")
#: ``①`` — circled numbers.
_CIRCLED_MARKER = re.compile(r"^\s*([" + _CIRCLED + r"])\s*")
#: ``•`` / ``- `` / ``* `` — bullet markers.
_BULLET = re.compile(r"^\s*([" + _BULLETS + r"]|[-*—–])\s+")


def _identity_numeric(value: str) -> Tuple[str, str]:
    return ("num", str(int(value)))


def _is_cjk_target(target_lang: str) -> bool:
    """True for Han/Kana/Hangul targets (Chinese/Japanese/Korean)."""
    allowed = script_leak.allowed_scripts(str(target_lang or ""))
    return bool(allowed and allowed & _CJK_SCRIPTS)


def _line_markers(line: str, target_lang: str = "") -> List[Marker]:
    """Every marker that starts ``line`` (there is normally at most one)."""
    markers: List[Marker] = []
    match = _BRACKET.match(line)
    if match:
        value = match.group(1)
        if value.isdigit():
            identity = _identity_numeric(value)
        elif all(char in "一二三四五六七八九十百零〇" for char in value):
            identity = ("han", value)
        elif len(value) == 1:
            identity = ("letter", value.casefold())
            markers.append((identity, match.group(0).strip()))
            # ``(i)``/``(v)`` are ambiguous: a one-letter list item and a
            # single Roman numeral are the same glyph.  Keep both identities
            # so a delimiter-only change ``i.`` <-> ``(i)`` is not “new”.
            if value.casefold() in _ROMAN:
                markers.append((("roman", value.casefold()),
                                match.group(0).strip()))
            return markers
        else:
            identity = ("roman", value.casefold())
        markers.append((identity, match.group(0).strip()))
        return markers
    match = _NUMBER.match(line)
    if match:
        markers.append((_identity_numeric(match.group(1)),
                        match.group(0).strip()))
        return markers
    match = _ROMAN_MARKER.match(line)
    if match:
        value = match.group(1)
        markers.append((("roman", value.casefold()),
                        match.group(0).strip()))
        # A single Roman glyph (``i.``) is also a plausible letter item; keep
        # both identities so ``(i)`` <-> ``i.`` is a delimiter-only change.
        if len(value) == 1:
            markers.append((("letter", value.casefold()),
                            match.group(0).strip()))
        return markers
    match = _LETTER.match(line)
    if match:
        markers.append((("letter", match.group(1).casefold()),
                        match.group(0).strip()))
        return markers
    match = _HAN.match(line)
    if match:
        markers.append((("han", match.group(1)), match.group(0).strip()))
        return markers
    match = _CIRCLED_MARKER.match(line)
    if match:
        markers.append((("circled", match.group(1)), match.group(0).strip()))
        return markers
    match = _BULLET.match(line)
    if match:
        # In Chinese/Japanese, ``——``/``—`` at the start of a line is a
        # dialogue or poetry dash, not a list bullet.  Keep Western
        # ``-``/``*``/``•`` bullets detectable.
        if _is_cjk_target(target_lang) and match.group(1) in "—–":
            return markers
        markers.append((("bullet", "*"), match.group(0).strip()))
    return markers


def line_markers(text: str, target_lang: str = "") -> List[Marker]:
    """All line-start list markers in ``text``, in document order."""
    return [marker for line in str(text or "").splitlines()
            for marker in _line_markers(line, target_lang)]


def added_markers(source: str, target: str, target_lang: str = "") -> List[str]:
    """Display forms of target markers whose identity the source never uses.

    Identities are compared, not raw strings: a source ``1.`` and a target
    ``1)`` carry the same number, so changing the delimiter is not "inventing"
    numbering.  The returned list is deduplicated in target order.
    """
    source_ids = {identity for identity, _display in line_markers(source, target_lang)}
    added: List[str] = []
    seen = set()
    seen_display = set()
    for identity, display in line_markers(target, target_lang):
        if identity in source_ids or identity in seen or display in seen_display:
            continue
        seen.add(identity)
        seen_display.add(display)
        added.append(display)
    return added


def markers_present(text: str, target_lang: str = "") -> Sequence[Tuple[str, str]]:
    """Identities present in ``text`` (used by tests and diagnostics)."""
    return [identity for identity, _display in line_markers(text, target_lang)]
