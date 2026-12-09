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
#: Only sentence-final periods and commas may be ignored after a URL.  ``;``
#: and ``:`` stay strict because they continue a query or port; ``?`` starts a
#: query.  Quotes already end the token because they are not URL body chars.
_SENTENCE_TAIL = frozenset(".,")
#: Closing delimiters around a URL (Markdown, parentheses, brackets).  They are
#: not part of the link, but must still be followed by a non-URL character.
_URL_CLOSERS = frozenset(")]}")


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


def source_links_from_state(state) -> list[dict]:
    """Return the link metadata the importer already stored on ``state``.

    Every QA/review consumer reads the same ``extraction_report.source_links``
    field; centralising it here keeps the visible-text/href comparison identical
    across those paths without re-extracting the source or touching the disk.
    """
    report = (state or {}).get("extraction_report") or {}
    links = report.get("source_links") if isinstance(report, dict) else None
    return [link for link in links or [] if isinstance(link, dict)]


def _display_names_token(display: str, token: str) -> bool:
    left = clean_display(display).strip()
    right = clean_display(token).strip()
    if not left or not right:
        return False
    return left == right or left in right or right in left


def hrefs_for_token(token: str, source_links, source: str = "") -> list[str]:
    """Return the real href for *token* only when that result is unambiguous.

    The visible text must occur in the source segment.  If the same display
    text is attached to different destinations elsewhere in the book, there is
    no paragraph-level context in this payload that can tell them apart, so the
    result is empty and the caller falls back to comparing the visible URL.
    A single distinct absolute HTTP(S) destination is required.
    """
    source_clean = clean_display(source)
    matched: list[dict] = []
    for link in source_links or []:
        if not isinstance(link, dict):
            continue
        display = str(link.get("text") or "").strip()
        if not display:
            continue
        if source and clean_display(display) not in source_clean:
            continue
        if _display_names_token(display, token):
            matched.append(link)
    if not matched:
        return []
    hrefs: list[str] = []
    for link in matched:
        href = _absolute_http_url(link.get("href"))
        if not href:
            # A duplicate display with an unusable/relative href is still an
            # ambiguous context: never borrow another location's absolute href.
            return []
        if href not in hrefs:
            hrefs.append(href)
    return hrefs if len(hrefs) == 1 else []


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
        # A sentence period/comma or closing delimiter is allowed after a URL
        # only when it is not followed by more URL characters.  This keeps
        # "example.org.invalid", "/report.pdf" and "?id=7;page=2" different.
        after_is_sentence = after in _SENTENCE_TAIL and (
            not following or not _URL_BODY_CHAR.fullmatch(following))
        after_is_closer = after in _URL_CLOSERS and (
            not following or not _URL_BODY_CHAR.fullmatch(following))
        before_continues = bool(_URL_BODY_CHAR.fullmatch(before)) \
            and before not in "([{\"'<"
        if (not before or not before_continues or prefix == "://") \
                and (not after or not _URL_BODY_CHAR.fullmatch(after)
                     or after_is_sentence or after_is_closer):
            return True
        start = index + 1


def url_kept(expected: str, target: str) -> bool:
    """True when *target* keeps the complete *expected* URL.

    Soft-break characters in either string are ignored for this comparison.
    A changed domain, path or query does not match.
    """
    expected_clean = clean_display(expected).strip()
    # PRESERVE_RE uses \S+, so a URL ending a sentence can carry the sentence
    # period/comma in its token.  Those characters are not part of the link.
    while expected_clean and expected_clean[-1] in _SENTENCE_TAIL:
        expected_clean = expected_clean[:-1]
    if not expected_clean:
        return False
    target_clean = clean_display(target)
    return _contains_url(expected_clean, target_clean)
