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
reported, and ordinary prose numbers (``2019 年``, ``第 1 节``, ``12.5``,
``3 个``, ``12 月``) are not line markers.  A Western ``1 item`` list is still
recognised, including when the source is English and the target is Chinese.
"""
from __future__ import annotations

import re
from typing import List, Sequence, Tuple

from . import script_leak
from .textual import language_tag

Marker = Tuple[Tuple[str, str], str]
"""``((kind, identity), display_text)`` for one line-start marker."""

_CIRCLED = "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳"
_BULLETS = "•·▪◦‣●○◆◇"
_ROMAN = "ivxlcdm"
_CJK_SCRIPTS = frozenset({"han", "kana", "hangul"})
_CJK_BASES = frozenset({"zh", "zho", "cmn", "yue", "ja", "jpn", "ko", "kor"})

#: ``1.`` / ``1)`` / ``1）`` / ``1、`` / ``1．`` / ``1:`` — punctuation delimiters
#: only.  ``1.5`` is not a marker and ``3 个`` / ``12 月`` are handled separately
#: below so a body number cannot become a list marker.
_NUMBER = re.compile(r"^\s*(\d{1,3})(?:[\.\)）\、．:：](?!\d))\s*")
#: A Western list such as ``1 item`` / ``3 People``: the number plus a letter
#: word, never a CJK measure word (``3 个``) or a month (``12 月``).
_NUMBER_SPACE = re.compile(r"^\s*(\d{1,3})\s+(?=[A-Za-z])")
#: A leading note/list number immediately followed by an author initial
#: (e.g. ``3 C. Castoriadis`` or ``14 J.S. Mill``): if a target drops the note
#: number, the exposed initial belongs to the source name, not a new list marker.
_NUMBER_THEN_INITIAL = re.compile(
    r"^\s*(?:[\[\(（【]?\s*\d{1,3}\s*[\]\)）】]?(?:[\.\)）\、．:：](?!\d))?\s+)"
    r"([A-Za-z])(?:[）．]\s*|[\.\)]\s*)"
)
#: ``[1]`` / ``(1)`` / ``（1）`` / ``【1】`` and the same with letters / roman.
_BRACKET = re.compile(
    r"^\s*[\[\(（【]\s*(\d{1,3}|[ivxlcdmIVXLCDM]{1,6}|[A-Za-z]|[一二三四五六七八九十百零〇]+)\s*[\]\)）】]\s*")
#: ``i.`` / ``iv)`` / ``i）`` / ``i．`` — Roman numerals with any delimiter style.
#: Fullwidth delimiters are common in CJK text without a following space
#: (``i）史密斯``); ASCII ``.``/``)`` still require whitespace so ``i.e.`` and
#: ``a.m.`` are not read as list markers.
_ROMAN_MARKER = re.compile(r"^\s*([ivxlcdmIVXLCDM]{1,6})(?:[）．]\s*|[\.\)]\s+)")
#: ``a.`` / ``b)`` / ``a）`` / ``a．`` — lettered list.
_LETTER = re.compile(r"^\s*([A-Za-z])(?:[）．]\s*|[\.\)]\s+)")
#: ``一、`` / ``二．`` / ``一）`` — Han numbering.
_HAN = re.compile(r"^\s*([一二三四五六七八九十百零〇]+)[、\.．）]\s*")
#: ``①`` — circled numbers.
_CIRCLED_MARKER = re.compile(r"^\s*([" + _CIRCLED + r"])\s*")
#: ``•`` / ``- `` / ``* `` — bullet markers.
_BULLET = re.compile(r"^\s*([" + _BULLETS + r"]|[-*—–])\s+")


def _identity_numeric(value: str) -> Tuple[str, str]:
    return ("num", str(int(value)))


def _base_language(target_lang: str) -> str:
    """The base language subtag, tolerant of ``_`` and region variants."""
    tag = language_tag(str(target_lang or "").strip().replace("_", "-"))
    return tag.split("-", 1)[0].casefold()


def _is_cjk_target(target_lang: str) -> bool:
    """True for Han/Kana/Hangul targets (Chinese/Japanese/Korean).

    Standard display names and plain ``zh-CN``/``zh-TW`` resolve through the
    language registry.  Region/subtag forms such as ``zh-Hant-TW`` and
    ``zh-Hans-CN`` fall back to the base language tag so the dialogue-dash
    exemption still applies.
    """
    allowed = script_leak.allowed_scripts(str(target_lang or ""))
    if allowed and allowed & _CJK_SCRIPTS:
        return True
    return _base_language(target_lang) in _CJK_BASES


def _is_western_target(target_lang: str) -> bool:
    """True only when the target is a known non-CJK (Latin-script) language.

    The ``1 item`` whitespace-number form is enabled only for these targets;
    an unknown/empty target is deliberately not guessed.
    """
    allowed = script_leak.allowed_scripts(str(target_lang or ""))
    return allowed == frozenset({"latin"})


def _line_markers(line: str, target_lang: str = "",
                  *, source: bool = False) -> List[Marker]:
    """Every marker that starts ``line`` (there is normally at most one).

    ``source=True`` is used for the source side of the comparison: an English
    source list (``1 item``) must still count when the target is Chinese, so
    the target's CJK gate is only applied to the target line.
    """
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
        if source:
            init_match = _NUMBER_THEN_INITIAL.match(line)
            if init_match:
                initial = init_match.group(1).casefold()
                markers.append((("letter", initial), init_match.group(1) + "."))
                if initial in _ROMAN:
                    markers.append((("roman", initial), init_match.group(1) + "."))
        return markers
    # ``1 item`` is a Western list, but ``3 个`` / ``12 月`` / ``1 人`` are
    # ordinary Chinese body numbers.  A source-side English list must still be
    # recognised when the target is Chinese, so ``source`` bypasses the target
    # gate; the supplied target language only controls the target line.
    if (source or _is_western_target(target_lang)):
        match = _NUMBER_SPACE.match(line)
        if match:
            markers.append((_identity_numeric(match.group(1)),
                            match.group(0).strip()))
            if source:
                init_match = _NUMBER_THEN_INITIAL.match(line)
                if init_match:
                    initial = init_match.group(1).casefold()
                    markers.append((("letter", initial), init_match.group(1) + "."))
                    if initial in _ROMAN:
                        markers.append((("roman", initial), init_match.group(1) + "."))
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


def line_markers(text: str, target_lang: str = "",
                 *, source: bool = False) -> List[Marker]:
    """All line-start list markers in ``text``, in document order."""
    return [marker for line in str(text or "").splitlines()
            for marker in _line_markers(line, target_lang, source=source)]


def added_markers(source: str, target: str, target_lang: str = "") -> List[str]:
    """Display forms of target markers whose identity the source never uses.

    Identities are compared, not raw strings: a source ``1.`` and a target
    ``1)`` carry the same number, so changing the delimiter is not "inventing"
    numbering.  The returned list is deduplicated in target order.
    """
    source_ids = {
        identity for identity, _display in line_markers(
            source, target_lang, source=True)
    }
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


def markers_present(text: str, target_lang: str = "",
                    *, source: bool = False) -> Sequence[Tuple[str, str]]:
    """Identities present in ``text`` (used by tests and diagnostics)."""
    return [identity for identity, _display in line_markers(
        text, target_lang, source=source)]
