"""Text and reflowable ebook ingestion into the shared paragraph pipeline."""
from __future__ import annotations

import contextlib
import io
import posixpath
import re
import zipfile
from urllib.parse import unquote

from defusedxml import ElementTree
from lxml import etree, html

from folith.markdown_source import markdown_parser

BODY_MEDIA_TYPES = frozenset({"application/xhtml+xml", "text/html"})

#: ``<pre>`` children/classes that identify execution or configuration examples.
#: A plain ``<pre>`` without them is literary text (an epigraph, a poem) whose
#: line breaks are meaningful; both are carried verbatim, but the report names
#: them differently so a reviewer can see what was kept out of translation.
_CODE_HINTS = ("language-", "lang-", "code", "source", "highlight",
               "programlisting", "syntax")


def _pre_text(element) -> str:
    """The literal text of a ``<pre>`` block, indentation and breaks intact.

    ``<br/>`` becomes a newline because that is what it renders as.  HTML
    renderers ignore one newline right after the opening tag, so an indented
    ``<pre>`` in a pretty-printed XHTML file does not gain a blank first line.
    Exactly one trailing newline is removed: the Markdown renderer appends it
    to the fenced block, and keeping it would add a blank line the source never
    had.
    """
    parts: list[str] = []
    # The HTML parser ignores one newline immediately after ``<pre>``; a
    # newline that belongs to a child ``<code>`` is real content.
    strip_leading = bool(element.text and element.text.startswith("\n"))

    def collect(node) -> None:
        if node.text:
            parts.append(node.text)
        for child in node:
            if not isinstance(child.tag, str):
                if child.tail:
                    parts.append(child.tail)
                continue
            if _tag_name(child) == "br":
                parts.append("\n")
            else:
                collect(child)
            if child.tail:
                parts.append(child.tail)

    collect(element)
    text = "".join(parts).replace("\r\n", "\n").replace("\r", "\n")
    if strip_leading and text.startswith("\n"):
        text = text[1:]
    return text[:-1] if text.endswith("\n") else text


def _pre_kind(element) -> str:
    """``code`` for fences/executable examples, ``quote`` for literary ``<pre>``."""
    if any(_tag_name(node) == "code" for node in element.iter()):
        return "code"
    classes = " ".join(
        str(value) for key, value in element.attrib.items()
        if str(key).lower().split(":")[-1] == "class").lower()
    return "code" if any(hint in classes for hint in _CODE_HINTS) else "quote"


def decode_text(data: bytes) -> str:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = data.decode("utf-16")
    else:
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            try:
                text = data.decode("gb18030")
            except UnicodeDecodeError as exc:
                raise ValueError("文本编码无法识别，请另存为 UTF-8 后导入。") from exc
    if "\x00" in text:
        raise ValueError("文本包含空字符，请确认文件格式并另存为 UTF-8。")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _tag_name(element) -> str:
    return str(element.tag).split("}")[-1].split(":")[-1].lower()


def _href(element) -> str:
    """The URL an image element points at (``src``, ``href`` or ``xlink:href``)."""
    src = element.get("src")
    if src is not None:
        return str(src)
    for key, value in element.attrib.items():
        if str(key).lower().endswith("href"):
            return str(value)
    return ""


def _image_records(element, tag: str) -> list[dict]:
    """Describe the source images one element references, in document order.

    ``<img>`` yields one record; an SVG yields one record per embedded
    ``<image>`` (a pure vector SVG yields one ``vector-svg`` record).  Only
    source locations are collected here — no file is opened and no bytes are
    decoded, so callers keep full control over resource handling.
    """
    if tag == "img":
        record = {"tag": "img", "href": _href(element), "at": None}
        alt = str(element.get("alt") or "").strip()
        if alt:
            record["alt"] = alt
        return [record]
    records = [{"tag": "svg-image", "href": _href(node), "at": None}
               for node in element.iter()
               if node is not element and _tag_name(node) == "image"]
    if not records:
        return [{"tag": "vector-svg", "href": "", "at": None}]
    return records


def _object_records(element) -> list[dict]:
    """A bitmap referenced through ``<object data>`` must not vanish silently.

    The object's fallback children are still walked, so the paragraph text
    contract is unchanged; when the object has a ``data`` resource, any nested
    fallback ``img`` would be a duplicate of the same picture on screen, so
    image collection is suppressed while walking those children.
    """
    data = element.get("data")
    if not data:
        return []
    return [{"tag": "object", "href": str(data), "at": None}]


def _linked_anchor(element) -> bool:
    return (element is not None and isinstance(getattr(element, "tag", None), str)
            and _tag_name(element) == "a" and bool(element.get("href")))


def _br_starts_linked_entry(br) -> bool:
    """A ``<br>`` immediately before a link starts a new linked entry.

    Body tables of contents put every entry in one ``<p>`` and separate them
    with ``<br>``.  Joining them with spaces makes one long paragraph whose
    per-entry href cannot be attributed; sentence splitting also pulls the next
    chapter number into the previous entry.  A ``<br>`` with plain text after
    it (poetry, addresses, prose line breaks) stays a space.
    """
    if str(br.tail or "").strip():
        return False  # text before the link: an ordinary line break
    following = br.getnext()
    while following is not None and not isinstance(
            getattr(following, "tag", None), str):
        following = following.getnext()
    return _linked_anchor(following)


_ALT_FILENAME_RE = re.compile(
    r"^(?:https?://\S+|[\w.\- /\\]{1,120}\.(?:png|jpe?g|gif|webp|svg|bmp|tiff?|ico|avif|heic|eps|emf|wmf|pdf))$",
    re.IGNORECASE,
)
_ALT_GENERIC_OR_DECORATIVE_RE = re.compile(
    r"^(?:"
    r"(?:decorative|ornamental)\s+(?:image|picture|graphic|border|divider|line|rule|element|icon|flourish|separator|banner|background)"
    r"|(?:section|page|horizontal)\s+(?:divider|rule|separator|break)"
    r"|(?:spacer|blank|empty|placeholder)\s+(?:image|picture|graphic|gif|png)"
    r"|(?:img|image|pic|picture|photo|figure|fig|graphic|chart|diagram|icon|logo"
    r"|divider|spacer|ornament|border|rule|bullet|line|separator|decoration|decorative"
    r"|background|bg|banner|cover|placeholder|untitled|screenshot|screen\s*shot"
    r"|clipart|shape|object"
    r"|图片|插图|图像|图|装饰|装饰图|装饰图片|装饰性图片|分隔线|分割线|分隔符|装饰线条"
    r"|图标|背景|封面|空白|占位图)[\s_\-#]*\d*"
    r")$",
    re.IGNORECASE,
)


def is_meaningful_alt_text(text: str) -> bool:
    """Return True when *text* looks like human-authored descriptive alt text.

    Empty strings, punctuation/numbers only, pure filenames/URLs, generic
    auto-generated placeholders (``Picture 1``, ``IMG_001``), and decorative
    labels are excluded so import scope reports stay noise-free.
    """
    cleaned = re.sub(r"\s+", " ", str(text or "")).strip()
    if not cleaned or not any(ch.isalpha() for ch in cleaned):
        return False
    if _ALT_FILENAME_RE.match(cleaned):
        return False
    if _ALT_GENERIC_OR_DECORATIVE_RE.match(cleaned):
        return False
    return True


def _is_decorative_html_element(element) -> bool:
    role = str(element.get("role") or "").strip().lower()
    if role in {"presentation", "none"}:
        return True
    aria_hidden = str(element.get("aria-hidden") or "").strip().lower()
    return aria_hidden == "true"


def _element_is_hidden(element, hidden) -> bool:
    if hidden is None:
        return False
    if hidden(element):
        return True
    return any(hidden(anc) for anc in element.iterancestors())


def _html_paragraphs(markup: str | bytes, headings: list | None = None,
                     anchors: dict | None = None,
                     images: list | None = None,
                     decorations=None, *, text_owners: list[set] | None = None,
                     hidden=None, hidden_anchors: set | None = None,
                     anchor_spans: dict | None = None,
                     links: list | None = None,
                     link_starts: list | None = None,
                     verbatim: list | None = None,
                     inline_links: list | None = None,
                     footnote_paragraphs: set | None = None,
                     footnote_containers: dict[int, int] | None = None,
                     inline_styles: list[list[dict]] | None = None,
                     emphasis_resolver=None,
                     pre_quotes: set[int] | None = None,
                     translate_pre_quotes: bool = True,
                     unread_texts: dict[str, list[str]] | None = None):
    """返回 ``(段落, 未纳入内容)``；传入 ``headings`` 列表时，把每个标题块
    ``{"index": 标题段落在结果里的下标, "level": 1–6}`` 追加进去（结构解析用）。
    传入 ``anchors`` 字典时，把元素 id/name 映射到其段落在结果里的下标。
    ``text_owners`` 按段落记录非空文本所属的元素，供导出检查可见性和链接。

    传入 ``images`` 列表时不再丢弃 ``img``/``svg``/``object``：每处引用追加一条
    ``{"tag": "img"|"svg-image"|"vector-svg"|"object", "href": 原始地址, "at": 段落边界}``。
    ``at`` 是“图片之前的完整段落数”：独立图片块落在前后段落之间的边界上，
    段内图片落在该完整段落之后；图片元素本身没有文字，因此不会改变段落序列。
    图片后方的 tail 文本照常并入段落；``<object data>`` 的 fallback 文字照常
    参与段落，图片资源本身由调用方保留或计入跳过。

    传入 ``decorations`` 回调时，每遇到一个元素就调用 ``decorations(element)``；
    返回非空地址说明该元素通过样式（内联 ``style`` 或样式表选择器）引用了一张
    背景图，于是按同样的图片记录规则追加一条 ``{"tag": "css-background", ...}``。
    这里只记录“元素边界上有一张背景图”，不解析 CSS —— 选择器由调用方解析。

    传入 ``links`` 列表时，每个带 ``href`` 的链接追加一条
    ``{"text": 显示文字, "href": 原始地址, "paragraph": 段落下标}``。链接文字
    不会从段落中删除，也不会被改写；这次记录只给导出/QA 提供真实目标。

    传入 ``link_starts`` 列表时，按段落追加一个布尔值：该段第一个非空白文字
    是否属于某个带 ``href`` 的链接（正文目录条目常以链接开头，后面跟标题文字）。
    传入 ``verbatim`` 列表时，``<pre>`` 块不再丢弃，也不进入可翻译段落：它
    按原文追加一条 ``{"kind": "code"|"quote", "text": 原文, "at": 段落边界}``。
    ``at`` 是块之前的完整段落数；块内换行和缩进逐字符保留（#875）。
    """
    if isinstance(markup, bytes):
        markup = decode_text(markup)
    root = html.fromstring(markup)
    omitted = {}
    keep_images = images is not None
    for element in list(root.iter()):
        tag = _tag_name(element)
        drop = tag in {"head", "script", "style", "audio", "video"}
        if not keep_images and tag in {"img", "svg"}:
            drop = True
        if not drop:
            continue
        if unread_texts is not None and tag in {"img", "svg"}:
            if not _is_decorative_html_element(element) and not _element_is_hidden(element, hidden):
                if tag == "img":
                    alt = re.sub(r"\s+", " ", str(element.get("alt") or "")).strip()
                    if is_meaningful_alt_text(alt):
                        unread_texts.setdefault("image_alt", []).append(alt)
                elif tag == "svg":
                    svg_parts = [
                        re.sub(r"\s+", " ", "".join(node.itertext())).strip()
                        for node in element.iter()
                        if _tag_name(node) == "text"
                    ]
                    joined = " / ".join(part for part in svg_parts if part)
                    if joined and any(ch.isalpha() for ch in joined):
                        unread_texts.setdefault("svg_text", []).append(joined)
        if tag not in {"head", "script", "style"}:
            kind = "code" if tag == "pre" else "image" if tag in {"img", "svg"} else "media"
            omitted[kind] = omitted.get(kind, 0) + 1
        element.drop_tree()
    body = next((node for node in root.iter() if _tag_name(node) == "body"), root)
    blocks = {"p", "h1", "h2", "h3", "h4", "h5", "h6", "li", "tr", "blockquote", "div", "section"}
    paragraphs = []
    # Flush around block boundaries; nested lists/divs never duplicate text.
    pending = []
    owners = set()
    paragraph_first_is_link = [False]
    paragraph_has_text = [False]
    link_stack: list[dict] = []
    inline_link_stack: list[dict] = []
    current_para_links: list[dict] = []
    link_chunks: list[tuple[str, tuple[int, ...]]] = []
    inline_link_seq = [0]
    pending_nonws = [0]
    footnote_depth = [0]
    footnote_container_seq = [0]
    active_footnote_container = [0]
    para_footnote_containers: set[int] = set()
    para_in_footnote = [0]
    para_out_footnote = [0]
    styled_chunks: list[tuple[str, tuple[tuple, ...]]] = []
    if inline_links is not None or footnote_paragraphs is not None:
        from .epub_footnotes import element_epub_types, is_footnote_container
    else:
        element_epub_types = None
        is_footnote_container = None
    if inline_styles is not None:
        from .epub_emphasis import normalize_styled_chunks
        from .epub_inline_css import InlineStyleTracker, extract_pre_inline_styles
        style_tracker: InlineStyleTracker | None = InlineStyleTracker(emphasis_resolver)
    else:
        normalize_styled_chunks = None
        extract_pre_inline_styles = None
        style_tracker = None
    # Each open block remembers the images that belong *after that block*.
    # ``has_child_blocks`` decides what "after the block" means: a leaf block
    # (p/li/h1 that only contains inline content) resolves its images after its
    # own flush; a container block resolves them at the boundary captured when
    # the image was met, so an image between two child paragraphs cannot drift
    # to the end of the whole container.
    block_frames: list[dict] = []
    deferred: list[dict] = []
    suppress_images = [0]
    attachment_seq = [0]

    def _compute_inline_link_char_spans(chunks: list[tuple[str, tuple[int, ...]]], target_text: str) -> dict[int, tuple[int, int]]:
        out_chars: list[str] = []
        bounds: dict[int, list[int]] = {}
        in_space = True
        for raw_part, ids in chunks:
            if not raw_part:
                continue
            for ch in raw_part:
                if ch.isspace():
                    if not in_space:
                        out_chars.append(" ")
                        in_space = True
                else:
                    pos = len(out_chars)
                    out_chars.append(ch)
                    in_space = False
                    for lid in ids:
                        b = bounds.get(lid)
                        if b is None:
                            bounds[lid] = [pos, pos + 1]
                        else:
                            b[1] = pos + 1
        if out_chars and out_chars[-1] == " ":
            out_chars.pop()
        if "".join(out_chars) != target_text:
            return {}
        total_len = len(target_text)
        result: dict[int, tuple[int, int]] = {}
        for lid, (s, e) in bounds.items():
            s = max(0, min(s, total_len))
            e = max(0, min(e, total_len))
            while s < e and target_text[s].isspace():
                s += 1
            while e > s and target_text[e - 1].isspace():
                e -= 1
            if s < e:
                result[lid] = (s, e)
        return result

    def flush():
        text = re.sub(r"\s+", " ", "".join(pending)).strip()
        total_nonws = pending_nonws[0]
        if text:
            para_idx = len(paragraphs)
            paragraphs.append(text)
            if text_owners is not None:
                text_owners.append(owners.copy())
            if link_starts is not None:
                link_starts.append(paragraph_first_is_link[0])
            if footnote_paragraphs is not None and (
                footnote_depth[0] > 0
                or (para_in_footnote[0] > 0 and para_out_footnote[0] == 0)
            ):
                footnote_paragraphs.add(para_idx)
                if footnote_containers is not None:
                    cid = active_footnote_container[0] or (
                        next(iter(para_footnote_containers)) if len(para_footnote_containers) == 1 else 0
                    )
                    if cid:
                        footnote_containers[para_idx] = cid
            if inline_links is not None and current_para_links:
                char_spans = _compute_inline_link_char_spans(link_chunks, text)
                for rec in current_para_links:
                    rec["paragraph"] = para_idx
                    rec["at_start"] = rec["start_pos"] == 0
                    rec["at_end"] = rec["end_pos"] == total_nonws
                    lid = rec.pop("_link_id", None)
                    if lid is not None and lid in char_spans:
                        rec["char_start"], rec["char_end"] = char_spans[lid]
                    inline_links.append(rec)
            if inline_styles is not None and normalize_styled_chunks is not None:
                norm_styled, spans = normalize_styled_chunks(styled_chunks)
                inline_styles.append(spans if norm_styled == text else [])
        pending.clear()
        owners.clear()
        styled_chunks.clear()
        link_chunks.clear()
        if style_tracker is not None:
            style_tracker.reset()
        current_para_links.clear()
        para_footnote_containers.clear()
        pending_nonws[0] = 0
        para_in_footnote[0] = 0
        para_out_footnote[0] = 0
        paragraph_first_is_link[0] = False
        paragraph_has_text[0] = False
        for record in deferred:
            record["at"] = len(paragraphs)
        deferred.clear()

    def add_text(text, owner):
        if text:
            pending.append(text)
            if style_tracker is not None:
                styled_chunks.append((text, style_tracker.stack_for(owner)))
            if inline_links is not None:
                link_chunks.append((text, tuple(frame["_link_id"] for frame in inline_link_stack)))
            nonws = len("".join(text.split()))
            if nonws:
                pending_nonws[0] += nonws
                if footnote_paragraphs is not None:
                    if footnote_depth[0] > 0:
                        para_in_footnote[0] += nonws
                        if active_footnote_container[0]:
                            para_footnote_containers.add(active_footnote_container[0])
                    else:
                        para_out_footnote[0] += nonws
            for frame in link_stack:
                frame["text"].append(text)
            for frame in inline_link_stack:
                frame["text"].append(text)
            if text.strip() and not paragraph_has_text[0]:
                paragraph_has_text[0] = True
                paragraph_first_is_link[0] = any(
                    _linked_anchor(ancestor)
                    for ancestor in (owner, *owner.iterancestors()))
            if text_owners is not None and text.strip():
                owners.add(owner)

    def add_image(record: dict) -> None:
        if not keep_images:
            return
        if verbatim is not None:
            attachment_seq[0] += 1
            record["order"] = attachment_seq[0]
        images.append(record)
        if any(chunk.strip() for chunk in pending):
            # Inline image: after the paragraph that contains it.
            deferred.append(record)
        elif block_frames:
            record["candidate"] = len(paragraphs)
            block_frames[-1]["records"].append(record)
        else:
            record["at"] = len(paragraphs)

    def walk(node):
        tag = _tag_name(node)
        if tag == "pre":
            # Code blocks stay out of translation and are carried verbatim.
            # Visible literary <pre> quotes enter translation with line breaks intact (#875).
            flush()
            text = _pre_text(node)
            kind = _pre_kind(node)
            is_hidden = False
            if hidden is not None:
                try:
                    is_hidden = bool(hidden(node))
                except Exception:  # noqa: BLE001 - a broken rule never drops text
                    is_hidden = False
            if kind == "quote" and not is_hidden and translate_pre_quotes:
                if text.strip():
                    para_idx = len(paragraphs)
                    paragraphs.append(text)
                    if text_owners is not None:
                        text_owners.append({node})
                    if link_starts is not None:
                        link_starts.append(False)
                    if inline_styles is not None:
                        pre_spans = (
                            extract_pre_inline_styles(node, text, emphasis_resolver)
                            if extract_pre_inline_styles is not None
                            else []
                        )
                        inline_styles.append(pre_spans)
                    if pre_quotes is not None:
                        pre_quotes.add(para_idx)
                return
            if verbatim is None:
                if not is_hidden:
                    omitted["code"] = omitted.get("code", 0) + 1
            elif text.strip():
                record = {"kind": kind, "text": text, "at": len(paragraphs)}
                if keep_images:
                    attachment_seq[0] += 1
                    record["order"] = attachment_seq[0]
                if hidden is not None:
                    record["hidden"] = is_hidden
                verbatim.append(record)
            return
        block = tag in blocks
        if block:
            flush()
            if block_frames:
                block_frames[-1]["has_child_blocks"] = True
            block_frames.append({"records": [], "has_child_blocks": False})
        entered_footnote = (
            footnote_paragraphs is not None
            and is_footnote_container is not None
            and is_footnote_container(node)
        )
        prev_footnote_container = active_footnote_container[0]
        if entered_footnote:
            if footnote_depth[0] == 0:
                footnote_container_seq[0] += 1
                active_footnote_container[0] = footnote_container_seq[0]
            footnote_depth[0] += 1
        if decorations is not None and keep_images and not suppress_images[0]:
            try:
                decoration = decorations(node)
            except Exception:  # noqa: BLE001 - a broken style must not drop text
                decoration = ""
            if decoration:
                add_image({"tag": "css-background", "href": str(decoration),
                           "at": None})
        link_frame = None
        if links is not None and tag == "a" and node.get("href"):
            link_frame = {"text": [], "href": str(node.get("href")),
                          "paragraph": len(paragraphs)}
            link_stack.append(link_frame)
        inline_frame = None
        if inline_links is not None and tag == "a" and node.get("href"):
            anchor_ids: list[str] = []
            for attr in ("id", "name"):
                val = str(node.get(attr) or "").strip()
                if val and val not in anchor_ids:
                    anchor_ids.append(val)
            parent = node.getparent()
            if parent is not None and _tag_name(parent) in {"sup", "span"}:
                elem_children = [c for c in parent if isinstance(getattr(c, "tag", None), str)]
                if len(elem_children) == 1 and not (parent.text or "").strip():
                    for attr in ("id", "name"):
                        val = str(parent.get(attr) or "").strip()
                        if val and val not in anchor_ids:
                            anchor_ids.append(val)
            in_sup = any(
                _tag_name(anc) == "sup" for anc in node.iterancestors()
            ) or any(
                _tag_name(desc) == "sup" for desc in node.iter()
                if desc is not node and isinstance(getattr(desc, "tag", None), str)
            )
            inline_link_seq[0] += 1
            inline_frame = {
                "_link_id": inline_link_seq[0],
                "href": str(node.get("href")).strip(),
                "title": str(node.get("title") or "").strip(),
                "text": [],
                "anchor_ids": anchor_ids,
                "epub_types": element_epub_types(node) if element_epub_types else set(),
                "role": str(node.get("role") or "").strip().lower(),
                "classes": {tok.lower() for tok in str(node.get("class") or "").split()},
                "in_sup": in_sup,
                "start_pos": pending_nonws[0],
                "hidden": bool(hidden(node)) if hidden is not None else False,
            }
            inline_link_stack.append(inline_frame)
        span_anchor = None
        if anchors is not None:
            node_id = node.get("id") or node.get("name")
            if node_id and str(node_id) not in anchors:
                anchors[str(node_id)] = len(paragraphs)
                # An id on a hidden element itself stays where it is; an id on a
                # visible container whose first paragraph is hidden must move to
                # the first visible paragraph inside it (#627 / CX-44).
                if hidden is not None and hidden_anchors is not None and hidden(node):
                    hidden_anchors.add(str(node_id))
                # Remember the element's own paragraph range: a container's
                # anchor must not jump past its closing tag into the next
                # section when everything inside is hidden (CX-47).
                if anchor_spans is not None:
                    span_anchor = (str(node_id), len(paragraphs))
        add_text(node.text, node)
        for child in node:
            if isinstance(child.tag, str):
                child_tag = _tag_name(child)
                if child_tag == "br":
                    if _br_starts_linked_entry(child):
                        # Each linked line is its own translation unit so the
                        # entry boundary and its href both survive (#877).
                        flush()
                    else:
                        pending.append(" ")
                        if style_tracker is not None:
                            styled_chunks.append((" ", style_tracker.stack_for(node)))
                        if inline_links is not None:
                            link_chunks.append((" ", tuple(frame["_link_id"] for frame in inline_link_stack)))
                elif child_tag in {"img", "svg"}:
                    if keep_images and not suppress_images[0]:
                        for record in _image_records(child, child_tag):
                            add_image(record)
                elif child_tag == "object" and keep_images and not suppress_images[0] \
                        and child.get("data"):
                    for record in _object_records(child):
                        add_image(record)
                    suppress_images[0] += 1
                    try:
                        walk(child)
                    finally:
                        suppress_images[0] -= 1
                else:
                    walk(child)
                if child_tag in {"td", "th"}:
                    pending.append(" | ")
                    if style_tracker is not None:
                        styled_chunks.append((" | ", style_tracker.stack_for(node)))
                    if inline_links is not None:
                        link_chunks.append((" | ", tuple(frame["_link_id"] for frame in inline_link_stack)))
            add_text(child.tail, node)
        if link_frame is not None:
            link_stack.pop()
            visible = re.sub(r"\s+", " ", "".join(link_frame["text"])).strip()
            if visible:
                links.append({"text": visible, "href": link_frame["href"],
                              "paragraph": link_frame["paragraph"]})
        if inline_frame is not None:
            inline_link_stack.pop()
            inline_frame["text"] = re.sub(r"\s+", " ", "".join(inline_frame["text"])).strip()
            inline_frame["end_pos"] = pending_nonws[0]
            if inline_frame["text"] or inline_frame["anchor_ids"]:
                current_para_links.append(inline_frame)
        if span_anchor is not None and anchor_spans is not None:
            anchor_spans[span_anchor[0]] = (span_anchor[1], len(paragraphs))
        if block:
            before = len(paragraphs)
            flush()
            # 标题块在这里成段：只有真产出了标题文本才登记（空标题不算结构）。
            if (headings is not None and tag in {"h1", "h2", "h3", "h4", "h5", "h6"}
                    and len(paragraphs) > before):
                headings.append({"index": len(paragraphs) - 1,
                                 "level": int(tag[1])})
            frame = block_frames.pop()
            for record in frame["records"]:
                # A leaf block (p/li/h1…) owns its inline images: they follow
                # its complete paragraph. A container block only provides the
                # current boundary, captured when the image was met.
                if frame["has_child_blocks"]:
                    record["at"] = record.pop("candidate", len(paragraphs))
                else:
                    record.pop("candidate", None)
                    record["at"] = len(paragraphs)
        if entered_footnote:
            footnote_depth[0] -= 1
            active_footnote_container[0] = prev_footnote_container
    walk(body)
    flush()
    return paragraphs, omitted


@contextlib.contextmanager
def open_epub(data: bytes):
    """Open an EPUB payload and yield its package facts.

    Yields ``(book, package_path, package, manifest, spine, encrypted)``.  The
    ZIP handle is closed on exit; every caller reads resources from that handle
    only (never from the filesystem).
    """
    book = zipfile.ZipFile(io.BytesIO(data))
    try:
        container = ElementTree.fromstring(book.read("META-INF/container.xml"))
        rootfile = container.find(".//{*}rootfile")
        if rootfile is None or not rootfile.get("full-path"):
            raise ValueError("EPUB 缺少书籍目录。")
        package_path = rootfile.get("full-path")
        package = ElementTree.fromstring(book.read(package_path))
        manifest = {item.get("id"): item for item in package.findall("./{*}manifest/{*}item")}
        spine = package.findall("./{*}spine/{*}itemref")
        if not spine:
            raise ValueError("EPUB 缺少阅读顺序。")
        if "META-INF/encryption.xml" in book.namelist():
            encryption = ElementTree.fromstring(book.read("META-INF/encryption.xml"))
            encrypted = {unquote(item.get("URI", "")) for item in encryption.findall(".//{*}CipherReference")}
        else:
            encrypted = set()
        yield book, package_path, package, manifest, spine, encrypted
    finally:
        book.close()


def epub_item_path(package_path: str, href) -> str:
    """Resolve an EPUB href against the package document (POSIX zip paths)."""
    return posixpath.normpath(posixpath.join(
        posixpath.dirname(package_path),
        unquote(str(href or "").split("#")[0])))


_NONLINEAR_NOTE_TYPE_RE = re.compile(
    r"""(?:epub:type|role)\s*=\s*['"][^'"]*\b(?:footnotes?|endnotes?|rearnotes?|doc-footnotes?|doc-endnotes?)\b""",
    re.IGNORECASE,
)
_HREF_ATTR_SCAN_RE = re.compile(r"""\bhref\s*=\s*['"]([^'"]+)['"]""", re.IGNORECASE)


def _decode_epub_xhtml(book, item, path: str) -> str | bytes:
    content = book.read(path)
    if item.get("media-type") == "application/xhtml+xml":
        document = etree.fromstring(content, etree.XMLParser(resolve_entities=False, no_network=True))
        return etree.tostring(document, encoding="unicode")
    return content


def _linked_zip_paths(base_path: str, markup: str) -> set[str]:
    targets: set[str] = set()
    for m in _HREF_ATTR_SCAN_RE.finditer(markup):
        raw = m.group(1).strip()
        if not raw or raw.startswith(("#", "http://", "https://", "mailto:", "data:")):
            continue
        file_part = unquote(raw.split("#", 1)[0])
        if not file_part:
            continue
        targets.add(posixpath.normpath(posixpath.join(posixpath.dirname(base_path), file_part)))
    return targets


def epub_spine_entries(
    book,
    package_path: str,
    manifest: dict,
    spine,
    encrypted,
    *,
    include_nonlinear_notes: bool = False,
):
    """Yield ``(item, path, content)`` for every spine entry in reading order.

    ``content`` is the decoded/serialized XHTML markup for body documents and
    ``None`` for entries the text pipeline skips (non-body media types, or
    ``linear="no"`` items that are not endnote/footnote chapters).  When
    *include_nonlinear_notes* is True, ``linear="no"`` note chapters (referenced
    by linear chapters or explicitly marked as footnote/endnote documents) are
    appended AFTER all linear body chapters so they enter translation cleanly.
    """
    deferred_nonlinear: list[tuple] = []
    linear_linked_paths: set[str] = set()
    for ref in spine:
        item = manifest.get(ref.get("idref"))
        if item is None:
            raise ValueError("EPUB 阅读顺序引用了不存在的章节。")
        path = epub_item_path(package_path, item.get("href", ""))
        if path in encrypted:
            raise ValueError("EPUB 正文已加密，无法导入；请提供无 DRM 的版本。")
        if item.get("media-type") not in BODY_MEDIA_TYPES:
            yield item, path, None
            continue
        if ref.get("linear") == "no":
            if include_nonlinear_notes:
                deferred_nonlinear.append((item, path))
            else:
                yield item, path, None
            continue
        content = _decode_epub_xhtml(book, item, path)
        if include_nonlinear_notes:
            text_content = decode_text(content) if isinstance(content, bytes) else content
            linear_linked_paths.update(_linked_zip_paths(path, text_content))
        yield item, path, content

    for item, path in deferred_nonlinear:
        content = _decode_epub_xhtml(book, item, path)
        text_content = decode_text(content) if isinstance(content, bytes) else content
        is_note_doc = (path in linear_linked_paths) or bool(_NONLINEAR_NOTE_TYPE_RE.search(text_content))
        if is_note_doc:
            yield item, path, content
        else:
            yield item, path, None


def _extract_txt_paragraphs(text: str) -> list[str]:
    """Split plain text with legacy ``\\n\\s*\\n``, preserving first-line indent
    only on blocks with >=2 non-blank lines all starting with >=2 ASCII spaces or a tab.
    """
    paragraphs: list[str] = []
    for part in re.split(r"\n\s*\n", text):
        stripped = part.strip()
        if not stripped:
            continue
        lines = part.split("\n")
        while lines and not lines[0].strip():
            lines.pop(0)
        while lines and not lines[-1].strip():
            lines.pop()
        non_blank = [line for line in lines if line.strip()]
        if len(non_blank) >= 2 and all(
            line.startswith(("  ", "\t")) for line in non_blank
        ):
            lines[-1] = lines[-1].rstrip()
            paragraphs.append("\n".join(lines))
        else:
            paragraphs.append(stripped)
    return paragraphs


def extract_text_source(filename: str, data: bytes, *, per_chapter: bool = False,
                        translate_pre_quotes: bool = True,
                        preserve_txt_indent: bool = True,
                        keep_footnotes: bool = True):
    """Return paragraphs, omitted-content records and factual import metadata.

    ``per_chapter=True``（结构解析用）额外把 EPUB 每个阅读顺序章节的段落原样
    分组返回：``(章节段落列表, unsupported, facts)``；其余格式只有一组。

    EPUB 里的图片不再算作“未纳入内容”：译文 EPUB / DOCX 按阅读顺序保留原图。
    图片本身不进入翻译单元，Markdown 图片仍按原行为忽略。

    ``keep_footnotes=False`` 只用来核对旧任务：0.9.0.1 及以前导入的 Markdown
    会漏掉没有空格的脚注，任务里保存的段落因此少几段。
    """
    lower = filename.lower()
    omitted = {}
    unread_samples: dict[str, list[str]] = {}
    facts = {}
    chapter_groups: list[list[str]] = []

    # Pre-convert formats that are not natively EPUB.
    # The conversion runs before any other branch so the EPUB path below handles
    # the result without knowing the original format.
    from folith.ebook_convert import CONVERTIBLE_SUFFIXES, convert_to_epub
    _needs_conversion = (
        lower.endswith(".fb2.zip")
        or any(lower.endswith(s) for s in CONVERTIBLE_SUFFIXES if s != ".fb2.zip")
    )
    if _needs_conversion:
        from folith.ebook_convert.epub_builder import EbookConvertError
        try:
            data, _conv_record = convert_to_epub(filename, data)
            filename = filename.rsplit(".", 1)[0] + ".epub"
            lower = filename.lower()
            facts["conversion_record"] = _conv_record
        except EbookConvertError as _exc:
            raise ValueError(str(_exc)) from _exc

    if lower.endswith(".epub"):
        with open_epub(data) as (book, package_path, _package, manifest, spine, encrypted):
            paragraphs = []
            chapters = 0
            source_links: list[dict] = []
            verbatim_blocks: list[dict] = []
            inline_styles_map: dict[str, list[dict]] = {}
            pre_quote_paragraphs: list[int] = []
            # Hidden blocks are excluded from every delivery format, not only
            # from the EPUB rebuild (CX-47).  The same CSS resolver the EPUB
            # exporter uses is applied here so the extraction report can say a
            # block was hidden instead of claiming it was preserved.
            from .epub import _epub_hidden_resolver, _epub_stylesheets
            from .epub_footnotes import resolve_epub_footnotes
            from .epub_inline_css import build_epub_emphasis_resolver
            css_cache: dict = {}
            display_cache: dict = {}
            emphasis_cache: dict = {}
            nonlinear_paths = {
                epub_item_path(package_path, manifest[ref.get("idref")].get("href", ""))
                for ref in spine
                if ref.get("linear") == "no" and ref.get("idref") in manifest
            }
            included_nonlinear_notes = False
            documents_index: dict[str, tuple[int | None, dict[str, int]]] = {}
            global_anchor_spans: dict[tuple[str, str], tuple[int, int]] = {}
            raw_inline_links: list[dict] = []
            explicit_footnote_refs: set[int] = set()
            hidden_paragraphs: set[int] = set()
            for _item, path, content in epub_spine_entries(
                    book, package_path, manifest, spine, encrypted,
                    include_nonlinear_notes=True):
                if content is None:
                    omitted["non_body"] = omitted.get("non_body", 0) + 1
                    continue
                if path in nonlinear_paths:
                    included_nonlinear_notes = True
                if isinstance(content, bytes):
                    content = decode_text(content)
                chapter_links: list[dict] = []
                chapter_verbatim: list[dict] = []
                chapter_inline_styles: list[list[dict]] = []
                chapter_pre_quotes: set[int] = set()
                chapter_anchors: dict[str, int] = {}
                chapter_anchor_spans: dict[str, tuple[int, int]] = {}
                chapter_inline_links: list[dict] = []
                chapter_footnote_refs: set[int] = set()
                chapter_text_owners: list[set] = []
                stylesheets = list(_epub_stylesheets(
                    book, path, content, encrypted, css_cache))
                hidden = _epub_hidden_resolver(path, stylesheets, display_cache)
                emphasis_resolver = build_epub_emphasis_resolver(
                    path, stylesheets, emphasis_cache)
                chapter, missing = _html_paragraphs(
                    content, links=chapter_links, verbatim=chapter_verbatim,
                    anchors=chapter_anchors, anchor_spans=chapter_anchor_spans,
                    text_owners=chapter_text_owners,
                    inline_links=chapter_inline_links,
                    footnote_paragraphs=chapter_footnote_refs,
                    hidden=hidden, inline_styles=chapter_inline_styles,
                    emphasis_resolver=emphasis_resolver,
                    pre_quotes=chapter_pre_quotes,
                    translate_pre_quotes=translate_pre_quotes,
                    unread_texts=unread_samples)
                offset = len(paragraphs)
                first_visible = None
                for local_idx, owners in enumerate(chapter_text_owners):
                    ref = offset + local_idx
                    if owners and all(hidden(el) for el in owners):
                        hidden_paragraphs.add(ref)
                    elif first_visible is None:
                        first_visible = ref
                anchor_refs = {
                    anchor: offset + idx
                    for anchor, idx in chapter_anchors.items()
                    if idx < len(chapter)
                }
                for anchor, (sp_s, sp_e) in chapter_anchor_spans.items():
                    s_g = offset + int(sp_s)
                    e_g = offset + min(int(sp_e), len(chapter))
                    if e_g <= s_g:
                        e_g = min(s_g + 1, offset + len(chapter))
                    global_anchor_spans[(path, anchor)] = (s_g, e_g)
                documents_index.setdefault(path, (first_visible, anchor_refs))
                for fn_local in chapter_footnote_refs:
                    explicit_footnote_refs.add(offset + fn_local)
                for item in chapter_inline_links:
                    item["paragraph"] = offset + int(item["paragraph"])
                    item["path"] = path
                    raw_inline_links.append(item)
                paragraphs.extend(chapter)
                for local_idx, spans in enumerate(chapter_inline_styles):
                    if spans:
                        inline_styles_map[str(offset + local_idx)] = spans
                for local_q in sorted(chapter_pre_quotes):
                    pre_quote_paragraphs.append(offset + local_q)
                for block in chapter_verbatim:
                    record = {"kind": block["kind"], "text": block["text"],
                              "at": offset + int(block["at"])}
                    if block.get("hidden"):
                        record["hidden"] = True
                    verbatim_blocks.append(record)
                for link in chapter_links:
                    link["paragraph"] = offset + int(link.get("paragraph") or 0)
                    source_links.append(link)
                chapter_groups.append(list(chapter))
                chapters += 1
                for kind, count in missing.items():
                    # EPUB images are preserved by the edition exports, so they
                    # are not an unsupported-content failure (unlike Markdown).
                    if kind == "image":
                        continue
                    omitted[kind] = omitted.get(kind, 0) + count
            noterefs_by_ref, _bl, _fn_refs, _handled = resolve_epub_footnotes(
                raw_inline_links, documents_index, global_anchor_spans,
                explicit_footnote_refs, {}, hidden_paragraphs,
            )
            inline_noterefs_map: dict[str, list[dict]] = {}
            for p_ref, items in sorted(noterefs_by_ref.items()):
                entries = [
                    {
                        "label": str(it.get("label") or "*"),
                        "start": int(it["char_start"]),
                        "end": int(it["char_end"]),
                        "in_sup": bool(it.get("in_sup")),
                        "ref_key": str(it.get("ref_key") or ""),
                    }
                    for it in items
                    if isinstance(it.get("char_start"), int)
                    and isinstance(it.get("char_end"), int)
                    and 0 <= it["char_start"] < it["char_end"] <= len(paragraphs[p_ref])
                ]
                if entries:
                    inline_noterefs_map[str(p_ref)] = entries
            facts["chapters"] = chapters
            if source_links:
                facts["source_links"] = source_links
            if verbatim_blocks:
                facts["verbatim_blocks"] = verbatim_blocks
            if inline_styles_map:
                facts["inline_styles"] = inline_styles_map
            if inline_noterefs_map:
                facts["inline_noterefs"] = inline_noterefs_map
            if included_nonlinear_notes:
                facts["include_nonlinear_notes"] = True
            if pre_quote_paragraphs:
                facts["pre_quote_paragraphs"] = pre_quote_paragraphs
    elif lower.endswith((".md", ".markdown")):
        markup = markdown_parser(keep_footnotes=keep_footnotes).render(decode_text(data))
        verbatim_blocks: list[dict] = []
        paragraphs, omitted = (_html_paragraphs(markup, verbatim=verbatim_blocks)
                               if markup.strip() else ([], {}))
        if verbatim_blocks:
            facts["verbatim_blocks"] = verbatim_blocks
    else:
        text = decode_text(data)
        if preserve_txt_indent:
            paragraphs = _extract_txt_paragraphs(text)
            facts["txt_preserve_indent"] = True
        else:
            paragraphs = [part.strip() for part in re.split(r"\n\s*\n", text) if part.strip()]
    labels = {"code": "代码块", "image": "图片", "media": "音视频", "non_body": "非正文阅读项"}
    unsupported = [{"kind": kind, "label": labels[kind], "count": count,
                    "detail": "未纳入文本翻译；保留在源文件中。", "sample": ""}
                   for kind, count in omitted.items()]
    if unread_samples.get("image_alt"):
        alts = unread_samples["image_alt"]
        unsupported.append({
            "kind": "image_alt",
            "label": "图片替代文字",
            "count": len(alts),
            "detail": f"{len(alts)} 处图片替代文字未纳入文本翻译；保留在源文件中。",
            "sample": alts[0][:160],
        })
    if unread_samples.get("svg_text"):
        svgs = unread_samples["svg_text"]
        unsupported.append({
            "kind": "svg_text",
            "label": "矢量图文字",
            "count": len(svgs),
            "detail": f"{len(svgs)} 处矢量图文字未纳入文本翻译；保留在源文件中。",
            "sample": svgs[0][:160],
        })
    if per_chapter:
        if not chapter_groups and paragraphs:
            chapter_groups = [list(paragraphs)]
        return chapter_groups, unsupported, facts
    return paragraphs, unsupported, facts
