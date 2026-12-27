"""CSS & semantic-tag inline emphasis resolver for EPUB import and export (#796).

Parses linked/inline stylesheets and ``style="..."`` attributes for:
- ``font-style``: ``italic`` / ``oblique`` (and ``normal`` overrides)
- ``font-weight``: ``bold`` / ``bolder`` / numeric ``600..999`` (and ``normal`` / ``<600`` overrides)
- ``font`` shorthand declarations carrying ``italic`` / ``oblique`` / ``bold``
- Semantic italic tags ``<cite>``, ``<dfn>``, ``<var>`` alongside ``<em>``, ``<i>``, ``<strong>``, ``<b>``.

Selectors with pseudo-elements/pseudo-classes (e.g. ``p::first-letter``) or
attribute selectors that cannot be decided statically are skipped conservatively.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import cache
import re
from typing import Any, Callable, Sequence

SEMANTIC_ITALIC_TAGS = frozenset({"em", "i", "cite", "dfn", "var"})
SEMANTIC_BOLD_TAGS = frozenset({"strong", "b"})
TAG_TO_EMPHASIS: dict[str, str] = {
    "em": "em",
    "i": "i",
    "cite": "em",
    "dfn": "em",
    "var": "em",
    "strong": "strong",
    "b": "b",
}

_CSS_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
_CSS_BLOCK_RE = re.compile(r"(?s)(?P<selector>[^{}]+)\{(?P<body>[^{}]*)\}")
_CSS_COMPOUND_RE = re.compile(r"^(?P<tag>[A-Za-z][\w-]*)?(?P<rest>(?:[.#][\w-]+)*)$")
_CSS_DECL_RE = re.compile(
    r"(?:^|;)\s*(?P<prop>[A-Za-z-]+)\s*:\s*(?P<val>[^;{}]+?)\s*(?P<imp>!important)?\s*(?=;|$)",
    re.IGNORECASE,
)
_COMBINATOR_SPLIT_RE = re.compile(r"\s*(>)\s*|\s+")


@dataclass(frozen=True)
class _Compound:
    tag: str
    classes: frozenset[str]
    ident: str
    id_count: int
    class_count: int
    tag_count: int


@dataclass(frozen=True)
class _CssEmphasisRule:
    # Sequence of (combinator_from_prev, _Compound); combinator is "" (first), " " (descendant), or ">" (child)
    chain: tuple[tuple[str, _Compound], ...]
    prop: str  # "italic" | "bold"
    value: bool  # True = enable, False = reset to normal
    specificity: tuple[int, int, int, int, int, int]  # (important, inline, ids, classes, tags, order)


@dataclass(frozen=True)
class ResolvedEmphasis:
    """Effective inherited emphasis state for one DOM element."""

    italic: tuple[str, str, int] | None  # (tag, source, depth)
    bold: tuple[str, str, int] | None    # (tag, source, depth)


def _element_tag(element: Any) -> str:
    tag = getattr(element, "tag", "")
    if not isinstance(tag, str):
        return ""
    return tag.split("}")[-1].split(":")[-1].lower()


def _strip_at_rules(css: str, depth: int = 0) -> str:
    """Drop @font-face/@page/@keyframes and conditional at-rules cleanly."""
    if depth > 6:
        return ""
    text = str(css or "")
    out: list[str] = []
    index = 0
    while index < len(text):
        match = re.search(r"@([-\w]+)\s*([^{;]*)", text[index:])
        if match is None:
            out.append(text[index:])
            break
        start = index + match.start()
        out.append(text[index:start])
        at_name = match.group(1).casefold()
        at_cond = match.group(2).strip().casefold()
        opening = text.find("{", start)
        semicolon = text.find(";", start)
        if opening < 0 or (0 <= semicolon < opening):
            index = (semicolon + 1) if semicolon >= 0 else len(text)
            continue
        level = 0
        end = opening
        while end < len(text):
            if text[end] == "{":
                level += 1
            elif text[end] == "}":
                level -= 1
                if level == 0:
                    break
            end += 1
        if at_name == "media" and at_cond in ("", "all", "screen"):
            out.append(_strip_at_rules(text[opening + 1 : end], depth + 1))
        index = end + 1
    return "".join(out)


def _parse_compound(token: str) -> _Compound | None:
    if not token or any(ch in token for ch in ":()[]*+~|"):
        return None
    match = _CSS_COMPOUND_RE.fullmatch(token)
    if match is None:
        return None
    tag = (match.group("tag") or "").casefold()
    rest = match.group("rest") or ""
    if not tag and not rest:
        return None
    classes = frozenset(part[1:] for part in re.findall(r"\.[\w-]+", rest))
    ids = re.findall(r"#([\w-]+)", rest)
    if len(ids) > 1:
        return None
    return _Compound(
        tag=tag,
        classes=classes,
        ident=ids[0] if ids else "",
        id_count=len(ids),
        class_count=len(classes),
        tag_count=1 if tag else 0,
    )


def _parse_selector_chain(selector: str) -> tuple[tuple[str, _Compound], ...] | None:
    text = str(selector or "").strip()
    if not text or any(ch in text for ch in ":[]()+~|*"):
        return None
    parts = [p for p in _COMBINATOR_SPLIT_RE.split(text) if p is not None and p != ""]
    if not parts:
        return None
    chain: list[tuple[str, _Compound]] = []
    pending_comb = ""
    for part in parts:
        if part == ">":
            if not chain or pending_comb == ">":
                return None
            pending_comb = ">"
            continue
        comp = _parse_compound(part)
        if comp is None:
            return None
        comb = pending_comb if chain else ""
        if chain and not comb:
            comb = " "
        chain.append((comb, comp))
        pending_comb = ""
    if pending_comb:
        return None
    return tuple(chain)


def _parse_font_weight_value(raw: str) -> bool | None:
    token = str(raw or "").strip().casefold().split()[0] if str(raw or "").strip() else ""
    if not token:
        return None
    if token in ("bold", "bolder"):
        return True
    if token in ("normal", "lighter"):
        return False
    if token.isdigit():
        num = int(token)
        if 600 <= num <= 1000:
            return True
        if 1 <= num < 600:
            return False
    return None


def _parse_font_style_value(raw: str) -> bool | None:
    token = str(raw or "").strip().casefold().split()[0] if str(raw or "").strip() else ""
    if token in ("italic", "oblique"):
        return True
    if token == "normal":
        return False
    return None


def _extract_declarations(body: str) -> tuple[tuple[bool, bool] | None, tuple[bool, bool] | None]:
    """Return ``(italic_decl, bold_decl)`` where each is ``(important, enabled)`` or None."""
    italic_decl: tuple[bool, bool] | None = None
    bold_decl: tuple[bool, bool] | None = None

    def set_decl(current: tuple[bool, bool] | None, imp: bool, val: bool) -> tuple[bool, bool]:
        if current is None or (imp >= current[0]):
            return (imp, val)
        return current

    for m in _CSS_DECL_RE.finditer(str(body or "")):
        prop = m.group("prop").casefold()
        val = m.group("val").strip()
        imp = bool(m.group("imp"))
        if prop == "font-style":
            parsed = _parse_font_style_value(val)
            if parsed is not None:
                italic_decl = set_decl(italic_decl, imp, parsed)
        elif prop == "font-weight":
            parsed = _parse_font_weight_value(val)
            if parsed is not None:
                bold_decl = set_decl(bold_decl, imp, parsed)
        elif prop == "font":
            # Shorthand tokens before font-size (stop at first token containing a digit+unit or '/')
            tokens = val.casefold().split()
            prefix_tokens: list[str] = []
            for tok in tokens:
                if any(ch.isdigit() for ch in tok) and not tok.isdigit():
                    break
                if "/" in tok:
                    break
                prefix_tokens.append(tok)
            shorthand_italic = False
            shorthand_bold = False
            for tok in prefix_tokens:
                if tok in ("italic", "oblique"):
                    shorthand_italic = True
                elif tok in ("bold", "bolder") or (tok.isdigit() and 600 <= int(tok) <= 1000):
                    shorthand_bold = True
            if shorthand_italic:
                italic_decl = set_decl(italic_decl, imp, True)
            if shorthand_bold:
                bold_decl = set_decl(bold_decl, imp, True)
    return italic_decl, bold_decl


def parse_css_emphasis_rules(css: str, *, start_order: int = 0) -> list[_CssEmphasisRule]:
    """Parse unconditional CSS italic/bold rules from a stylesheet string."""
    cleaned = _strip_at_rules(_CSS_COMMENT_RE.sub("", str(css or "")))
    rules: list[_CssEmphasisRule] = []
    order = start_order
    for block in _CSS_BLOCK_RE.finditer(cleaned):
        italic_decl, bold_decl = _extract_declarations(block.group("body"))
        if italic_decl is None and bold_decl is None:
            continue
        for raw_sel in block.group("selector").split(","):
            chain = _parse_selector_chain(raw_sel)
            if not chain:
                continue
            ids = sum(c.id_count for _comb, c in chain)
            classes = sum(c.class_count for _comb, c in chain)
            tags = sum(c.tag_count for _comb, c in chain)
            order += 1
            if italic_decl is not None:
                imp, val = italic_decl
                rules.append(_CssEmphasisRule(
                    chain=chain,
                    prop="italic",
                    value=val,
                    specificity=(1 if imp else 0, 0, ids, classes, tags, order),
                ))
            if bold_decl is not None:
                imp, val = bold_decl
                rules.append(_CssEmphasisRule(
                    chain=chain,
                    prop="bold",
                    value=val,
                    specificity=(1 if imp else 0, 0, ids, classes, tags, order),
                ))
    return rules


def _matches_compound(element: Any, comp: _Compound) -> bool:
    if comp.tag and _element_tag(element) != comp.tag:
        return False
    if comp.ident and str(element.get("id") or "") != comp.ident:
        return False
    if comp.classes:
        elem_classes = set(str(element.get("class") or "").split())
        if not comp.classes <= elem_classes:
            return False
    return True


def _matches_chain(element: Any, chain: tuple[tuple[str, _Compound], ...]) -> bool:
    idx = len(chain) - 1
    if not _matches_compound(element, chain[idx][1]):
        return False
    cur = element
    while idx > 0:
        comb = chain[idx][0]
        target_comp = chain[idx - 1][1]
        if comb == ">":
            parent = cur.getparent()
            if parent is None or not _matches_compound(parent, target_comp):
                return False
            cur = parent
        else:
            parent = cur.getparent()
            matched_parent = None
            while parent is not None:
                if _matches_compound(parent, target_comp):
                    matched_parent = parent
                    break
                parent = parent.getparent()
            if matched_parent is None:
                return False
            cur = matched_parent
        idx -= 1
    return True


def build_epub_emphasis_resolver(
    path: str = "",
    stylesheets: Sequence[tuple[str, str, str]] = (),
    cache_store: dict[str, list[_CssEmphasisRule]] | None = None,
) -> Callable[[Any], ResolvedEmphasis]:
    """Build a cached per-element emphasis resolver for one XHTML document."""
    all_rules: list[_CssEmphasisRule] = []
    order = 0
    for sheet, css, media in stylesheets or ():
        if str(media or "").strip().casefold() not in ("", "all", "screen"):
            continue
        if sheet and sheet != path and cache_store is not None:
            cached = cache_store.get(sheet)
            if cached is None:
                cached = parse_css_emphasis_rules(css, start_order=0)
                cache_store[sheet] = cached
            for rule in cached:
                order += 1
                sp = rule.specificity
                all_rules.append(_CssEmphasisRule(
                    chain=rule.chain,
                    prop=rule.prop,
                    value=rule.value,
                    specificity=(sp[0], sp[1], sp[2], sp[3], sp[4], order),
                ))
        else:
            parsed = parse_css_emphasis_rules(css, start_order=order)
            all_rules.extend(parsed)
            order += len(parsed)

    def _depth(element: Any) -> int:
        d = 0
        cur = element
        while cur is not None:
            d += 1
            cur = cur.getparent()
        return d

    @cache
    def resolve(element: Any) -> ResolvedEmphasis:
        if element is None:
            return ResolvedEmphasis(italic=None, bold=None)
        tag = _element_tag(element)
        parent = element.getparent()
        parent_state = resolve(parent) if (parent is not None and tag != "body") else ResolvedEmphasis(None, None)
        depth = _depth(element)

        italic_state = parent_state.italic
        bold_state = parent_state.bold

        if tag in SEMANTIC_ITALIC_TAGS:
            italic_state = (TAG_TO_EMPHASIS[tag], "tag", depth)
        if tag in SEMANTIC_BOLD_TAGS:
            bold_state = (TAG_TO_EMPHASIS[tag], "tag", depth)

        best_italic: tuple[tuple[int, int, int, int, int, int], bool] | None = None
        best_bold: tuple[tuple[int, int, int, int, int, int], bool] | None = None

        for rule in all_rules:
            if not _matches_chain(element, rule.chain):
                continue
            if rule.prop == "italic":
                if best_italic is None or rule.specificity >= best_italic[0]:
                    best_italic = (rule.specificity, rule.value)
            else:
                if best_bold is None or rule.specificity >= best_bold[0]:
                    best_bold = (rule.specificity, rule.value)

        inline_style = str(element.get("style") or "")
        if inline_style:
            inl_italic, inl_bold = _extract_declarations(inline_style)
            if inl_italic is not None:
                spec = (1 if inl_italic[0] else 0, 1, 0, 0, 0, 10**9)
                if best_italic is None or spec >= best_italic[0]:
                    best_italic = (spec, inl_italic[1])
            if inl_bold is not None:
                spec = (1 if inl_bold[0] else 0, 1, 0, 0, 0, 10**9)
                if best_bold is None or spec >= best_bold[0]:
                    best_bold = (spec, inl_bold[1])

        if best_italic is not None:
            if best_italic[1]:
                if italic_state is None:
                    italic_tag = tag if tag in ("em", "i") else "em"
                    italic_src = "tag" if tag in SEMANTIC_ITALIC_TAGS else "css"
                    italic_state = (italic_tag, italic_src, depth)
            else:
                italic_state = None

        if best_bold is not None:
            if best_bold[1]:
                if bold_state is None:
                    bold_tag = tag if tag in ("strong", "b") else "strong"
                    bold_src = "tag" if tag in SEMANTIC_BOLD_TAGS else "css"
                    bold_state = (bold_tag, bold_src, depth)
            else:
                bold_state = None

        return ResolvedEmphasis(italic=italic_state, bold=bold_state)

    return resolve


class InlineStyleTracker:
    """Track contiguous italic/bold emphasis spans while walking one HTML paragraph."""

    def __init__(self, resolver: Callable[[Any], ResolvedEmphasis] | None = None) -> None:
        self._resolve = resolver if resolver is not None else build_epub_emphasis_resolver()
        self._seq = 0
        self._active_italic: tuple[int, str, str, int] | None = None  # (span_id, tag, source, depth)
        self._active_bold: tuple[int, str, str, int] | None = None

    def reset(self) -> None:
        self._active_italic = None
        self._active_bold = None

    def stack_for(self, element: Any) -> tuple[tuple[int, str, str], ...]:
        """Return active ``((span_id, tag, source), ...)`` ordered outermost-first."""
        state = self._resolve(element)
        if state.italic is None:
            self._active_italic = None
        else:
            tag, src, depth = state.italic
            if (self._active_italic is None
                    or self._active_italic[1] != tag
                    or self._active_italic[3] > depth):
                self._seq += 1
                self._active_italic = (self._seq, tag, src, depth)

        if state.bold is None:
            self._active_bold = None
        else:
            tag, src, depth = state.bold
            if (self._active_bold is None
                    or self._active_bold[1] != tag
                    or self._active_bold[3] > depth):
                self._seq += 1
                self._active_bold = (self._seq, tag, src, depth)

        entries: list[tuple[int, int, str, str]] = []
        if self._active_italic is not None:
            sid, tag, src, depth = self._active_italic
            entries.append((depth, sid, tag, src))
        if self._active_bold is not None:
            sid, tag, src, depth = self._active_bold
            entries.append((depth, sid, tag, src))
        entries.sort(key=lambda item: (item[0], item[1]))
        return tuple((sid, tag, src) for _depth, sid, tag, src in entries)


def extract_pre_inline_styles(
    pre_node: Any,
    text: str,
    resolver: Callable[[Any], ResolvedEmphasis] | None = None,
) -> list[dict]:
    """Extract inline emphasis spans from a ``<pre>`` quote while preserving newlines."""
    if not text:
        return []
    tracker = InlineStyleTracker(resolver)
    chunks: list[tuple[str, tuple[tuple[int, str, str], ...]]] = []

    def walk(node: Any) -> None:
        if node.text:
            chunks.append((node.text, tracker.stack_for(node)))
        for child in node:
            if isinstance(getattr(child, "tag", None), str):
                walk(child)
            if child.tail:
                chunks.append((child.tail, tracker.stack_for(node)))

    walk(pre_node)
    joined = "".join(part for part, _ in chunks)
    if joined != text:
        return []
    span_bounds: dict[tuple[int, str, str], list[int]] = {}
    pos = 0
    for part, stack in chunks:
        end_pos = pos + len(part)
        for entry in stack:
            bounds = span_bounds.get(entry)
            if bounds is None:
                span_bounds[entry] = [pos, end_pos]
            else:
                bounds[1] = end_pos
        pos = end_pos
    spans: list[dict] = []
    for (_sid, tag, src), (start, end) in sorted(
        span_bounds.items(), key=lambda item: (item[1][0], -item[1][1], item[0][0])
    ):
        s, e = start, end
        while s < e and text[s].isspace():
            s += 1
        while e > s and text[e - 1].isspace():
            e -= 1
        if s < e:
            spans.append({"tag": tag, "start": s, "end": e, "source": src})
    return spans
