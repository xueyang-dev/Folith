"""EPUB footnote reference, note anchor and return-link resolution (#861).

Source EPUBs encode footnotes in several shapes: EPUB 3 ``epub:type="noteref"``
with ``<aside epub:type="footnote">``, ARIA ``doc-noteref`` / ``doc-backlink``,
or plain EPUB 2 reciprocal fragment links (body ``<a id="r1" href="#fn1">`` and
note ``<p id="fn1">...<a href="#r1">↩</a></p>``).  All of them are resolved
directly from the source EPUB at export time so legacy task states without new
fields keep working unchanged.
"""
from __future__ import annotations

from collections import Counter
import posixpath
import re
from html import escape
from urllib.parse import unquote, urlsplit

_NOTEREF_CLASSES = frozenset({
    "noteref", "footnote-ref", "footnoteref", "fnref", "fn-ref",
    "endnote-ref", "endnoteref", "note-ref", "enref",
})
_BACKLINK_CLASSES = frozenset({
    "backlink", "footnote-back", "footnote-backlink", "fn-back", "fnback",
    "footnoteback", "reversefootnote", "endnote-back", "endnote-backlink",
    "note-back", "backref",
})
_FOOTNOTE_TYPES = frozenset({"footnote", "endnote", "rearnote", "note"})
_FOOTNOTE_ROLES = frozenset({"doc-footnote", "doc-endnote"})
_FOOTNOTE_CLASS_TOKENS = frozenset({
    "footnote", "footnotes", "endnote", "endnotes", "rearnote", "rearnotes",
    "fn", "fnote", "enote",
})
_BACKLINK_GLYPHS = frozenset({
    "↩", "↩︎", "↩️", "↑", "⬆", "↵", "^", "▲", "△", "⇐", "←",
    "back", "return", "返回", "回到正文", "回正文",
})
_NOTEREF_ID_RE = re.compile(r"^(?:fn|note|endnote|en)[-_]?ref", re.IGNORECASE)
_SHORT_MARKER_RE = re.compile(
    r"^(?:\[[^\]]{1,8}\]|\([^)]{1,8}\)|（[^）]{1,8}）|[0-9]{1,4}[.)]?|"
    r"[ivxlcdmIVXLCDM]{1,5}[.)]?|[a-zA-Z][.)]?|[*†‡§¶#¹²³⁴⁵⁶⁷⁸⁹⁰①-⑳]+)$"
)
_BARE_ALNUM_RE = re.compile(r"^[0-9A-Za-z\u0660-\u0669\u06f0-\u06f9]+$")
_BRACKETED_MARKER_RE = re.compile(
    r"^(?:\[[^\]]+\]|\([^)]+\)|（[^）]+）|【[^】]+】|〔[^〕]+〕|［[^］]+］)$"
)
_SUPERSCRIPT_OR_SYMBOL_RE = re.compile(r"^[¹²³⁴⁵⁶⁷⁸⁹⁰①-⑳*†‡§¶]+$")
_DIGIT_CHAR_RE = re.compile(r"[0-9\u0660-\u0669\u06f0-\u06f9]")
_CLOSING_WRAP_CHARS = frozenset("”’\"'」』】》）)]»")
_FOLLOWING_PUNCT_CHARS = frozenset(
    "。.!?！？,，、;；:：”’\"'」』】》）)]»…—–-،؛؟۔"
)
_SENTENCE_END_BEFORE_RE = re.compile(r"""[.!?。！？…؟۔][”’"'」』】》）)\]]*$""")


def element_epub_types(element) -> set[str]:
    """Return lowercase ``epub:type`` tokens on *element* regardless of prefix."""
    tokens: set[str] = set()
    for key, value in getattr(element, "attrib", {}).items():
        lower = str(key).lower()
        if lower == "epub:type" or lower.endswith(":type") or lower == "{http://www.idpf.org/2007/ops}type":
            tokens.update(token.lower() for token in str(value or "").split() if token)
    return tokens


def is_footnote_container(element) -> bool:
    """Whether *element* explicitly marks a footnote or endnote block."""
    if element is None:
        return False
    types = element_epub_types(element)
    if types & _FOOTNOTE_TYPES:
        return True
    role = str(element.get("role") or "").strip().lower()
    if role in _FOOTNOTE_ROLES:
        return True
    classes = {tok.lower() for tok in str(element.get("class") or "").split()}
    if (classes & _FOOTNOTE_CLASS_TOKENS) and not (classes & _NOTEREF_CLASSES):
        return True
    return False


def _zip_target(base_path: str, href: str) -> str | None:
    text = str(href or "").strip()
    if not text:
        return None
    parts = urlsplit(text)
    if parts.scheme or parts.netloc or text.startswith("//"):
        return None
    path = unquote(parts.path or "")
    if not path:
        return None
    return posixpath.normpath(posixpath.join(posixpath.dirname(base_path), path))


def _resolve_href(path: str, href: str, documents: dict) -> tuple[str | None, str, int | None]:
    """Return ``(dest_path, dest_fragment, dest_ref)`` for an internal link."""
    try:
        parts = urlsplit(href)
    except ValueError:
        return None, "", None
    if parts.scheme or parts.netloc or href.startswith("//"):
        return None, "", None
    dest_path = _zip_target(path, href) if parts.path else path
    if dest_path is None:
        return None, "", None
    fragment = unquote(parts.fragment or "")
    start, anchors = documents.get(dest_path, (None, {}))
    dest_ref = anchors.get(fragment) if fragment else start
    return dest_path, fragment, dest_ref


def _explicit_noteref(link: dict) -> bool:
    if "noteref" in (link.get("epub_types") or ()):
        return True
    if link.get("role") == "doc-noteref":
        return True
    classes = set(link.get("classes") or ())
    if classes & _NOTEREF_CLASSES:
        return True
    return any(_NOTEREF_ID_RE.match(aid) for aid in (link.get("anchor_ids") or ()))


def _explicit_backlink(link: dict) -> bool:
    if "backlink" in (link.get("epub_types") or ()):
        return True
    if link.get("role") == "doc-backlink":
        return True
    classes = set(link.get("classes") or ())
    if classes & _BACKLINK_CLASSES:
        return True
    label = str(link.get("text") or "").strip().lower()
    return label in _BACKLINK_GLYPHS


def _is_short_marker(text: str) -> bool:
    stripped = str(text or "").strip()
    return bool(stripped) and len(stripped) <= 10 and bool(_SHORT_MARKER_RE.match(stripped))


def resolve_epub_footnotes(
    raw_links: list[dict],
    documents: dict[str, tuple[int | None, dict[str, int]]],
    global_anchor_spans: dict[tuple[str, str], tuple[int, int]],
    explicit_footnote_refs: set[int],
    paragraph_links: dict[int, tuple[str, str]],
    hidden_paragraphs: set[int],
) -> tuple[dict[int, list[dict]], dict[int, list[dict]], set[int], dict[int, set[str]]]:
    """Identify footnote references, footnote bodies and return links across spine files.

    Returns ``(noterefs_by_ref, backlinks_by_ref, footnote_refs, handled_hrefs_by_ref)``.
    """
    candidates: list[dict] = []
    for raw in raw_links:
        if raw.get("hidden"):
            continue
        src_ref = int(raw["paragraph"])
        if src_ref in hidden_paragraphs:
            continue
        href = str(raw.get("href") or "").strip()
        if not href:
            continue
        path = str(raw["path"])
        dest_path, dest_fragment, dest_ref = _resolve_href(path, href, documents)
        if dest_ref is None or dest_ref in hidden_paragraphs or dest_ref == src_ref:
            continue
        # Whole-paragraph TOC links are handled separately unless explicitly
        # tagged as noteref/backlink or inside an explicit footnote.
        if src_ref in paragraph_links and not (
            _explicit_noteref(raw) or _explicit_backlink(raw)
            or src_ref in explicit_footnote_refs
        ):
            continue
        if not dest_fragment and dest_ref not in explicit_footnote_refs:
            continue
        span = global_anchor_spans.get((dest_path, dest_fragment)) if dest_fragment else None
        if span is not None and span[1] > span[0]:
            target_span = (span[0], span[1])
        else:
            target_span = (dest_ref, dest_ref + 1)
        candidates.append({
            **raw,
            "src_ref": src_ref,
            "dest_path": dest_path,
            "dest_fragment": dest_fragment,
            "dest_ref": dest_ref,
            "target_span": target_span,
            "explicit_noteref": _explicit_noteref(raw),
            "explicit_backlink": _explicit_backlink(raw),
        })

    # Index candidates by source paragraph for reciprocal lookup.
    by_src: dict[int, list[int]] = {}
    for idx, cand in enumerate(candidates):
        by_src.setdefault(cand["src_ref"], []).append(idx)

    roles: dict[int, str] = {}  # candidate index -> "noteref" | "backlink"
    footnote_refs: set[int] = set(explicit_footnote_refs)

    # Pass 1: reciprocal link pairs (A -> B_span and B_in_span -> A).
    for i, a in enumerate(candidates):
        span_start, span_end = a["target_span"]
        for ref_in_span in range(span_start, span_end):
            for j in by_src.get(ref_in_span, ()):
                if j == i:
                    continue
                b = candidates[j]
                b_start, b_end = b["target_span"]
                if not (b_start <= a["src_ref"] < b_end):
                    continue
                # Found reciprocal pair (a, b). Decide which is noteref vs backlink.
                a_is_note = (
                    a["explicit_backlink"]
                    or (a["src_ref"] in explicit_footnote_refs and b["src_ref"] not in explicit_footnote_refs)
                )
                b_is_note = (
                    b["explicit_backlink"]
                    or (b["src_ref"] in explicit_footnote_refs and a["src_ref"] not in explicit_footnote_refs)
                )
                if a["explicit_noteref"] and not b["explicit_noteref"]:
                    nr_idx, bl_idx = i, j
                elif b["explicit_noteref"] and not a["explicit_noteref"]:
                    nr_idx, bl_idx = j, i
                elif b_is_note and not a_is_note:
                    nr_idx, bl_idx = i, j
                elif a_is_note and not b_is_note:
                    nr_idx, bl_idx = j, i
                elif a.get("in_sup") and not b.get("in_sup"):
                    nr_idx, bl_idx = i, j
                elif b.get("in_sup") and not a.get("in_sup"):
                    nr_idx, bl_idx = j, i
                elif a["src_ref"] < b["src_ref"]:
                    nr_idx, bl_idx = i, j
                else:
                    nr_idx, bl_idx = j, i
                roles[nr_idx] = "noteref"
                roles[bl_idx] = "backlink"
                nr_cand = candidates[nr_idx]
                fn_start, fn_end = nr_cand["target_span"]
                for fn_ref in range(fn_start, fn_end):
                    if fn_ref not in hidden_paragraphs:
                        footnote_refs.add(fn_ref)
                footnote_refs.add(candidates[bl_idx]["src_ref"])

    # Pass 2: one-way explicit noterefs and sup markers targeting footnotes.
    for i, cand in enumerate(candidates):
        if i in roles:
            continue
        if cand["explicit_noteref"] or (
            cand["dest_ref"] in footnote_refs
            and not cand["explicit_backlink"]
            and (cand.get("in_sup") or _is_short_marker(cand.get("text", "")))
        ):
            roles[i] = "noteref"
            fn_start, fn_end = cand["target_span"]
            for fn_ref in range(fn_start, fn_end):
                if fn_ref not in hidden_paragraphs:
                    footnote_refs.add(fn_ref)

    # Pass 3: one-way explicit backlinks from footnote paragraphs.
    for i, cand in enumerate(candidates):
        if i in roles:
            continue
        if cand["explicit_backlink"] and cand["src_ref"] in footnote_refs:
            roles[i] = "backlink"

    noterefs_by_ref: dict[int, list[dict]] = {}
    backlinks_by_ref: dict[int, list[dict]] = {}
    handled_hrefs_by_ref: dict[int, set[str]] = {}
    anchor_to_ref_key: dict[tuple[str, str], str] = {}

    for i, cand in enumerate(candidates):
        kind = roles.get(i)
        if kind != "noteref":
            continue
        src_ref = cand["src_ref"]
        bucket = noterefs_by_ref.setdefault(src_ref, [])
        ref_key = f"fnref-{src_ref}-{len(bucket)}"
        entry = {
            "ref_key": ref_key,
            "target_ref": cand["dest_ref"],
            "label": str(cand.get("text") or "").strip() or "*",
            "in_sup": bool(cand.get("in_sup")),
            "at_start": bool(cand.get("at_start")),
            "at_end": bool(cand.get("at_end")),
            "raw_href": cand["href"],
        }
        if isinstance(cand.get("char_start"), int) and isinstance(cand.get("char_end"), int):
            entry["char_start"] = cand["char_start"]
            entry["char_end"] = cand["char_end"]
        bucket.append(entry)
        handled_hrefs_by_ref.setdefault(src_ref, set()).add(cand["href"])
        for aid in cand.get("anchor_ids") or ():
            anchor_to_ref_key.setdefault((cand["path"], aid), ref_key)

    # If a body paragraph has exactly one noteref, any anchor pointing to that
    # paragraph also maps to that noteref so backlinks return to the marker.
    sole_ref_key_by_para = {
        ref: items[0]["ref_key"]
        for ref, items in noterefs_by_ref.items()
        if len(items) == 1
    }

    for i, cand in enumerate(candidates):
        kind = roles.get(i)
        if kind != "backlink":
            continue
        src_ref = cand["src_ref"]
        target_ref_key = anchor_to_ref_key.get((cand["dest_path"], cand["dest_fragment"]))
        if target_ref_key is None:
            target_ref_key = sole_ref_key_by_para.get(cand["dest_ref"])
        entry = {
            "target_ref": cand["dest_ref"],
            "target_ref_key": target_ref_key,
            "label": str(cand.get("text") or "").strip() or "↩",
            "at_start": bool(cand.get("at_start")),
            "at_end": bool(cand.get("at_end")),
            "raw_href": cand["href"],
        }
        backlinks_by_ref.setdefault(src_ref, []).append(entry)
        handled_hrefs_by_ref.setdefault(src_ref, set()).add(cand["href"])

    return noterefs_by_ref, backlinks_by_ref, footnote_refs, handled_hrefs_by_ref


def _overlaps(start: int, end: int, occupied: list[tuple[int, int]]) -> bool:
    return any(not (end <= s or start >= e) for s, e in occupied)


def _is_digit_char(ch: str) -> bool:
    return bool(ch) and bool(_DIGIT_CHAR_RE.match(ch))


def _find_noteref_span(
    text: str,
    label: str,
    *,
    at_end: bool = False,
    occupied: list[tuple[int, int]],
    expected: int = 1,
) -> tuple[int, int] | None:
    """Find a high-confidence, unique occurrence of *label* in *text*.

    Rules (no guessing, never turn prose numbers such as "有 1 个儿子" or
    mid-sentence "灯塔1照亮了海面" into superscript links):
    1. Bracketed markers (``[1]``, ``（1）``, ``(1)``), Unicode superscript/circled
       markers (``¹``, ``①``), or footnote symbols (``*``, ``†``): match uniquely.
    2. Bare alphanumeric markers (``1``, ``2``, ``a``): match ONLY when
       - immediately after a word char/closing quote AND immediately followed by
         punctuation or end of paragraph (e.g. ``灯塔1。``, ``灯台1。``,
         ``lighthouse1.``, ``المنارة1.``), OR
       - immediately after sentence-ending punctuation (optionally with closing
         quotes, e.g. ``儿子。1``, ``name.1``),
       AND not adjacent to another digit (or ASCII letter for letter labels).
    3. ``expected`` is how many marks for this same note are still to be placed.
       Take the first position only when exactly that many positions match; any
       other count means guessing, so return ``None`` and the caller appends the
       link cleanly at paragraph end.
    """
    _ = at_end  # Ambiguous multi-hit paragraphs must never guess by at_end.
    if not label:
        return None
    escaped = re.escape(label)
    matches: list[tuple[int, int]] = []
    if _BRACKETED_MARKER_RE.match(label) or _SUPERSCRIPT_OR_SYMBOL_RE.match(label):
        for m in re.finditer(escaped, text):
            s, e = m.span()
            if not _overlaps(s, e, occupied):
                matches.append((s, e))
    elif _BARE_ALNUM_RE.match(label):
        ascii_alpha = label.isascii() and label.isalpha()
        for m in re.finditer(escaped, text):
            s, e = m.span()
            if _overlaps(s, e, occupied):
                continue
            before_ch = text[s - 1] if s > 0 else ""
            after_ch = text[e] if e < len(text) else ""
            if _is_digit_char(before_ch) or _is_digit_char(after_ch):
                continue
            if ascii_alpha and (
                (before_ch.isascii() and before_ch.isalpha())
                or (after_ch.isascii() and after_ch.isalpha())
            ):
                continue
            after_word_before_punct_or_end = (
                bool(before_ch)
                and (before_ch.isalpha() or before_ch in _CLOSING_WRAP_CHARS)
                and (not after_ch or after_ch in _FOLLOWING_PUNCT_CHARS)
            )
            after_sentence_end = (
                bool(_SENTENCE_END_BEFORE_RE.search(text[:s]))
                and (not after_ch or after_ch.isspace() or after_ch in _FOLLOWING_PUNCT_CHARS)
            )
            if after_word_before_punct_or_end or after_sentence_end:
                matches.append((s, e))
    else:
        for m in re.finditer(escaped, text):
            s, e = m.span()
            if not _overlaps(s, e, occupied):
                matches.append((s, e))
    return matches[0] if len(matches) == expected else None


def _find_backlink_span(
    text: str,
    label: str,
    *,
    at_start: bool,
    at_end: bool,
    occupied: list[tuple[int, int]],
) -> tuple[int, int] | None:
    """Find an unambiguous occurrence of a backlink label in a footnote paragraph."""
    if not label:
        return None
    escaped = re.escape(label)
    matches: list[tuple[int, int]] = []
    if _BARE_ALNUM_RE.match(label):
        pattern = re.compile(rf"(?<![0-9A-Za-z]){escaped}(?![0-9A-Za-z])")
    else:
        pattern = re.compile(escaped)
    for m in pattern.finditer(text):
        s, e = m.span()
        if not _overlaps(s, e, occupied):
            matches.append((s, e))
    if not matches:
        return None
    if at_end:
        for s, e in reversed(matches):
            if not text[e:].strip():
                return s, e
    if at_start:
        for s, e in matches:
            prefix = text[:s].strip()
            if not prefix or prefix.endswith(("：", ":")):
                return s, e
    if len(matches) == 1 and not _BARE_ALNUM_RE.match(label):
        return matches[0]
    return None


def render_paragraph_with_footnotes(
    shown: str,
    *,
    noterefs: list[dict],
    backlinks: list[dict],
    markup_fn,
) -> str:
    """Render *shown* to XHTML with footnote reference links and return links."""
    replacements: list[tuple[int, int, str]] = []
    occupied: list[tuple[int, int]] = []
    prepends: list[str] = []
    appends: list[str] = []

    def same_note(nr: dict) -> tuple[str, str]:
        return str(nr.get("label") or "*").strip() or "*", str(nr["href"])

    # One note cited twice in a paragraph has two equal marks: fill them in order.
    waiting = Counter(same_note(nr) for nr in noterefs)
    for nr in noterefs:
        expected = waiting[same_note(nr)]
        waiting[same_note(nr)] -= 1
        label = str(nr.get("label") or "*").strip() or "*"
        anchor_id = escape(str(nr["anchor_id"]), quote=True)
        href = escape(str(nr["href"]), quote=True)
        inner_label = escape(label)
        if nr.get("in_sup") or _BARE_ALNUM_RE.match(label) or label in {"*", "†", "‡"}:
            inner = f"<sup>{inner_label}</sup>"
        else:
            inner = inner_label
        span = _find_noteref_span(shown, label, occupied=occupied, expected=expected)
        if span is not None:
            tag = (
                f'<a id="{anchor_id}" class="noteref" epub:type="noteref" '
                f'role="doc-noteref" href="{href}">{inner}</a>'
            )
            occupied.append(span)
            replacements.append((span[0], span[1], tag))
        else:
            tag = (
                f'<a id="{anchor_id}" class="noteref noteref-appended" epub:type="noteref" '
                f'role="doc-noteref" href="{href}">{inner}</a>'
            )
            appends.append(tag)

    for bl in backlinks:
        label = str(bl.get("label") or "↩").strip() or "↩"
        href = escape(str(bl["href"]), quote=True)
        tag = (
            f'<a class="footnote-backlink" epub:type="backlink" '
            f'role="doc-backlink" href="{href}">{escape(label)}</a>'
        )
        span = _find_backlink_span(
            shown,
            label,
            at_start=bool(bl.get("at_start")),
            at_end=bool(bl.get("at_end")),
            occupied=occupied,
        )
        if span is not None:
            occupied.append(span)
            replacements.append((span[0], span[1], tag))
        elif bl.get("at_start") and not bl.get("at_end") and label.lower() not in _BACKLINK_GLYPHS:
            prepends.append(tag + " ")
        else:
            appends.append(" " + tag)

    replacements.sort(key=lambda item: item[0])
    pieces: list[str] = list(prepends)
    cursor = 0
    for start, end, html_tag in replacements:
        if start > cursor:
            pieces.append(markup_fn(shown[cursor:start]))
        pieces.append(html_tag)
        cursor = end
    if cursor < len(shown):
        pieces.append(markup_fn(shown[cursor:]))
    pieces.extend(appends)
    return "".join(pieces)
