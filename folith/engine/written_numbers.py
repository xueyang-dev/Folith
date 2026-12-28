"""Read numbers written in words or in another locale's notation.

The structure checks compare digits.  A translation that writes ``3,500`` as
``三千五百`` or a German source that writes it as ``3.500`` carries the same
value, so both are rewritten to plain digits before a number is called lost.
"""
from __future__ import annotations

import re
from decimal import Decimal
from typing import Iterable, List, Optional, Tuple

_DIGITS = {char: value for value, chars in enumerate(
    ("零〇", "一", "二两兩", "三", "四", "五", "六", "七", "八", "九")) for char in chars}
_UNITS = {"十": 10, "百": 100, "千": 1000}
_MYRIADS = {"万": 10 ** 4, "萬": 10 ** 4, "亿": 10 ** 8, "億": 10 ** 8}
_HAN = "零〇一二两兩三四五六七八九十百千万萬亿億"
_RUN = re.compile(
    rf"(?P<percent>百分之)?(?P<run>\d+(?:\.\d+)?[十百千][万萬亿億]*|[{_HAN}]+)"
    rf"(?:点(?P<fraction>[零〇一二三四五六七八九]+))?"
    rf"(?P<more>[多余餘])?(?:(?P<unit>[年天岁歲个個倍])半)?")
#: One character alone is usually a word (一样, 十分, 千万别), not a count.
_AMBIGUOUS = frozenset("一十百千万萬亿億") | {
    "千万", "千萬", "万一", "萬一", "一一"}


def _parse(run: str) -> Optional[Tuple[Decimal, Decimal]]:
    """Return ``(value, smallest unit written)`` or ``None`` when not one number."""
    arabic = re.match(r"\d+(?:\.\d+)?", run)
    if arabic:
        unit = Decimal(1)
        for char in run[arabic.end():]:
            unit *= _UNITS.get(char) or _MYRIADS[char]
        return Decimal(arabic[0]) * unit, unit
    if all(char in _DIGITS for char in run):
        if len(run) > 1 and len(run) != 4 and "〇" not in run and "零" not in run:
            return None  # 三五, 七八: an approximate pair, not a number
        return Decimal("".join(str(_DIGITS[char]) for char in run)), Decimal(1)
    total = section = 0
    digit: Optional[int] = None
    last_unit = 0
    smallest = 1
    for char in run:
        if char in _DIGITS:
            if digit not in (None, 0):
                return None
            digit = _DIGITS[char]
            smallest = 1
        elif char in _UNITS:
            unit = _UNITS[char]
            if digit is None and unit != 10:
                return None
            section += (1 if digit is None else digit) * unit
            digit, last_unit, smallest = None, unit, unit
        else:
            myriad = _MYRIADS[char]
            section += digit or 0
            if not section and not total:
                return None
            total = (total + section) * myriad if myriad > (total or 0) \
                else total + section * myriad
            section, digit, last_unit, smallest = 0, None, myriad, myriad
    if digit:
        # 三千五 / 两万三: the trailing digit counts the next lower unit.
        shorthand = last_unit >= 100 and not re.search(r"[零〇].$", run)
        section += digit * (last_unit // 10 if shorthand else 1)
    return Decimal(total + section), Decimal(smallest)


def _plain(value: Decimal) -> str:
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def han_to_digits(text: str, wanted: Iterable[str] = ()) -> str:
    """Rewrite Chinese numerals in *text* as digits.

    ``wanted`` holds the source values.  ``三千多`` stands for one of them only
    when it lies between 3000 and 4000.
    """
    values: List[Decimal] = [Decimal(item) for item in wanted]

    def replace(match: "re.Match[str]") -> str:
        run = match["run"]
        if run in _AMBIGUOUS and not (match["percent"] or match["fraction"]
                                      or match["unit"]
                                      or run == "十" and match["more"]):
            return match[0]
        parsed = _parse(run)
        if parsed is None:
            return match[0]
        value, unit = parsed
        if match["fraction"]:
            value += Decimal("0." + "".join(str(_DIGITS[c]) for c in match["fraction"]))
        if match["unit"]:
            value += Decimal("0.5")
        if match["more"]:
            value = next((item for item in values if value < item < value + unit), value)
        rest = "".join(match[name] or "" for name in ("more", "unit"))
        return f" {_plain(value)}{'%' if match['percent'] else ''}{rest}"

    text = re.sub(
        r"(?<![\d.,])(\d+)([多余餘])",
        lambda m: next((f" {_plain(item)}{m[2]}" for item in values
                        if int(m[1]) and Decimal(m[1]) < item < Decimal(m[1])
                        + 10 ** (len(m[1]) - len(m[1].rstrip("0")))), m[0]), text)
    return _RUN.sub(replace, text)


_GERMAN_WORDS = re.compile(
    r"\b(?:und|nicht|der|das|dem|den|ein|eine[rmns]?|ist|sind|hat|haben|wurden?|waren?|mit|nach"
    r"|von|für|auf|über|rund|etwa|kostet(?:en?)?|kosten|Jahre?n?|Prozent|Millionen|Milliarden?)\b",
    re.I)


def is_german(text: str) -> bool:
    return len({word.casefold() for word in _GERMAN_WORDS.findall(text)}) >= 2


def normalize_german_numbers(src: str, tgt: str) -> Tuple[str, str]:
    """``1.000`` -> ``1000`` and ``2,5`` -> ``2.5`` in a German source.

    The target may keep the German notation, so the same tokens are rewritten
    there too.  German *Billion* is 10^12, unlike the English word.
    """
    if not is_german(src):
        return src, tgt
    changed = {}

    def rewrite(match: "re.Match[str]") -> str:
        token = match[0]
        plain = token.replace(".", "").replace(",", ".")
        changed[token] = plain
        return plain

    src = re.sub(r"(?<![\w.,])(?:\d{1,3}(?:\.\d{3})+(?:,\d+)?|\d+,\d{1,2})(?![\w]|[.,]\d)",
                 rewrite, src)
    src = re.sub(r"\b(\d+(?:\.\d+)?\s+)Billion\b", r"\1Billionen", src)
    for token, plain in changed.items():
        tgt = re.sub(rf"(?<![\w.,]){re.escape(token)}(?!\d|[.,]\d)", plain, tgt)
    return src, tgt
