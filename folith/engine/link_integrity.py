"""Comparison-only helpers for source links (#860).

An EPUB link has two different strings: the visible text and the actual
``href``.  A line-break character (U+200B, U+FEFF, soft hyphen) can sit in the
visible text while the ``href`` is clean.  The translation normally keeps the
real target, so the checker must compare against the ``href`` when the importer
recorded one.  These helpers never rewrite source text, saved hrefs or targets:
they only produce values used for comparison.
"""
from __future__ import annotations

import re
from urllib.parse import urlsplit

#: Characters produced by soft line breaking in displayed text.  U+200B is the
#: EPUB copyright-page case; U+FEFF and U+00AD are the same kind of invisible
#: break.  ZWJ/ZWNJ (U+200D/U+200C) are *not* included: they carry meaning in
#: emoji and bidirectional text.
_SOFT_BREAK_CHARS = str.maketrans({
    "\u200b": "",
    "\ufeff": "",
    "\u00ad": "",
})

#: A whole-segment bare URL: a domain with an optional port, path, query and
#: fragment.  At least two labels and an alphabetic TLD are required, which
#: keeps ordinary prose ("e.g.", "Mr. Smith") out.  This deliberately does not
#: try to validate the TLD against a registry snapshot.
_BARE_URL = re.compile(
    r"^(?:https?://)?"
    r"(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+"
    r"[A-Za-z]{2,63}"
    r"(?::\d{1,5})?"
    r"(?:/[^\s]*)?(?:\?[^\s]*)?(?:#[^\s]*)?$",
    re.IGNORECASE,
)

#: Characters that continue a URL.  When either side of a matched href is one
#: of these, the match is only a prefix of a different URL (changed path,
#: query or domain), not the same link.
_URL_BODY_CHAR = re.compile(r"[A-Za-z0-9._~:/?#\[\]@!$&'()*+,;=%-]")
#: Punctuation that may directly follow a URL in a sentence.  ``?`` is not
#: here: it starts a query and must keep the comparison strict.
_URL_TAIL_PUNCTUATION = frozenset(".,;:!)]}")


def clean_display(text) -> str:
    """Return *text* without soft-break characters, for comparison only."""
    return str(text or "").translate(_SOFT_BREAK_CHARS)


def is_bare_url(text) -> bool:
    """True when the whole segment is a URL/domain with no surrounding prose."""
    value = str(text or "").strip()
    return bool(value) and not any(char.isspace() for char in value) \
        and bool(_BARE_URL.fullmatch(value))


def _absolute_http_url(href) -> str:
    try:
        parts = urlsplit(str(href or "").strip())
    except ValueError:
        return ""
    if parts.scheme.lower() not in {"http", "https"} or not parts.netloc:
        return ""
    return str(href).strip()


def _display_names_token(display: str, token: str) -> bool:
    left = clean_display(display).strip()
    right = clean_display(token).strip()
    if not left or not right:
        return False
    return left == right or left in right or right in left


def hrefs_for_token(token: str, source_links, source: str = "") -> list[str]:
    """Return real hrefs whose visible text identifies *token* in *source*.

    Only absolute HTTP(S) hrefs are returned.  The visible text must occur in
    the source segment, so a link elsewhere in the same task cannot supply the
    wrong target.  The caller can then compare the translation with the actual
    destination instead of the displayed string.
    """
    source_clean = clean_display(source)
    hrefs: list[str] = []
    for link in source_links or []:
        if not isinstance(link, dict):
            continue
        display = str(link.get("text") or "").strip()
        if not display:
            continue
        if source and clean_display(display) not in source_clean:
            continue
        if not _display_names_token(display, token):
            continue
        href = _absolute_http_url(link.get("href"))
        if href and href not in hrefs:
            hrefs.append(href)
    return hrefs


def _contains_url(url: str, text: str) -> bool:
    """True when *url* occurs as a complete URL in *text*."""
    start = 0
    while True:
        index = text.find(url, start)
        if index < 0:
            return False
        before = text[index - 1] if index else ""
        after_index = index + len(url)
        after = text[after_index] if after_index < len(text) else ""
        following = text[after_index + 1] if after_index + 1 < len(text) else ""
        prefix = text[max(0, index - 3):index]
        # A sentence period is allowed after a URL; a period that starts a
        # longer domain/path ("example.org.cn", "1234.html") is not.
        after_is_punctuation = after in _URL_TAIL_PUNCTUATION and (
            not following or not _URL_BODY_CHAR.fullmatch(following))
        before_continues = bool(_URL_BODY_CHAR.fullmatch(before)) \
            and before not in "([{\"'<"
        if (not before or not before_continues or prefix == "://") \
                and (not after or not _URL_BODY_CHAR.fullmatch(after)
                     or after_is_punctuation):
            return True
        start = index + 1


def url_kept(expected: str, target: str) -> bool:
    """True when *target* keeps the complete *expected* URL.

    Soft-break characters in either string are ignored for this comparison.
    A changed domain, path or query does not match.
    """
    expected_clean = clean_display(expected).strip()
    if not expected_clean:
        return False
    target_clean = clean_display(target)
    return _contains_url(expected_clean, target_clean)
