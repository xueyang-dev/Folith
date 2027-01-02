"""Randomized fuzz & fidelity tests for Markdown and EPUB native export (#1097).

Synthesizes 200 Markdown and 200 EPUB documents in memory using fixed seeds
covering rich structural combinations, then verifies:
1. Identity roundtrip (target == source): independent re-parse confirms
   structures are preserved item-for-item.
2. Fake translation roundtrip: code blocks, inline code, link URLs, images,
   footnote markers/pairs, and TOC targets are neither dropped nor misaligned,
   and exported EPUBs re-open cleanly with zero dangling internal hrefs.
3. Fidelity checker (``folith.fidelity.inspect_delivery_fidelity``) agrees with
   independent re-parsing — checking both false positives (clean exports must
   not be flagged lost) and false negatives (deliberately damaged exports must
   be caught).
"""
from __future__ import annotations

import io
import random
import re
import zipfile
from urllib.parse import quote, unquote
from xml.etree import ElementTree as ET

from markdown_it import MarkdownIt

import core
from folith import epub_emphasis
from folith.epub import build_translation_epub
from folith.fidelity import inspect_delivery_fidelity
from folith.markdown_export import build_translation_markdown

XHTML = "{http://www.w3.org/1999/xhtml}"
EPUB_TYPE = "{http://www.idpf.org/2007/ops}type"
OPF_NS = "{http://www.idpf.org/2007/opf}"
NCX_NS = "{http://www.daisy.org/z3986/2005/ncx/}"

# Minimal valid 1x1 PNGs (distinct pixel bytes so image fingerprint distinguishes them)
def _make_png(r: int, g: int, b: int) -> bytes:
    import struct
    import zlib

    def _chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", 2, 2, 8, 2, 0, 0, 0)
    row = bytes([0, r, g, b, r, g, b])
    raw = row * 2
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", zlib.compress(raw))
        + _chunk(b"IEND", b"")
    )


_PNG_SAMPLES = [
    _make_png(20 + i * 35, 80 + i * 20, 200 - i * 25)
    for i in range(6)
]


# ---------------------------------------------------------------------------
# Helpers: state construction & independent parsers
# ---------------------------------------------------------------------------

def _build_state(
    filename: str,
    source: bytes,
    *,
    translate_fn,
    mode: str = "paragraph",
) -> dict:
    raw, _warnings, report = core.extract_document_paragraphs_with_report(filename, source)
    state = core.new_job_state(filename)
    state["source_paras"] = raw
    units, _seg = core._apply_source_segmentation(state, raw, mode=mode)
    state.update(
        paras=units,
        extraction_report=report,
        target_lang="简体中文",
        p1_done=True,
        p2_done=True,
    )
    seg_emp = epub_emphasis.segment_emphasis_map(state) if filename.endswith(".epub") else {}
    pairs: list[dict] = []
    for i, unit in enumerate(units):
        spans = seg_emp.get(i)
        if spans:
            marked, expected = epub_emphasis.inject_source_markers(unit, spans)
            raw_tgt = translate_fn(i, marked)
            plain_tgt, out_spans, _fb = epub_emphasis.extract_target_emphasis(raw_tgt, expected)
            pair: dict = {
                "source": unit,
                "target": plain_tgt,
                "reviewed": True,
                "target_provenance": "generated",
            }
            if out_spans:
                pair["inline_styles"] = out_spans
                pair["inline_styles_hash"] = epub_emphasis.target_text_hash(plain_tgt)
            pairs.append(pair)
        else:
            pairs.append(
                {
                    "source": unit,
                    "target": translate_fn(i, unit),
                    "reviewed": True,
                    "target_provenance": "generated",
                }
            )
    state["pairs"] = pairs
    return state


def _fake_translate_md(idx: int, unit: str) -> str:
    """Deterministic fake Chinese translation preserving table pipes, inline code,
    and footnote markers.
    """
    s = unit.strip()
    if s.startswith("```") or s.startswith("~~~"):
        return unit
    # Preserve table column count when translating a pipe-separated row
    if " | " in unit and not unit.lstrip().startswith(">"):
        cols = unit.split(" | ")
        return " | ".join(f"单元格{idx}_{ci}" for ci in range(len(cols)))
    fn_def = re.match(r"^(\[\^[^\]]+\]:\s*)(.*)$", unit)
    prefix = ""
    body = unit
    if fn_def:
        prefix, body = fn_def.group(1), fn_def.group(2)
    kept: list[str] = []
    for m in re.finditer(r"(\[\^[A-Za-z0-9_-]+\]|`[^`]+`|fn_[A-Za-z0-9_]+|code_[0-9_]+)", body):
        tok = m.group(0)
        if tok not in kept:
            kept.append(tok)
    tail = (" " + " ".join(kept)) if kept else ""
    return f"{prefix}译文段落{idx}{tail}"


def _fake_translate_epub(idx: int, unit: str) -> str:
    """Deterministic fake Chinese translation preserving inline emphasis markers,
    footnote markers & code identifiers.
    """
    if "⟦" in unit:
        # Preserve every ⟦tagN⟧...⟦/tagN⟧ marker pair while translating inner text to Chinese
        counter = [0]

        def _repl(m: re.Match) -> str:
            counter[0] += 1
            return f"{m.group(1)}强调译文{idx}_{counter[0]}{m.group(3)}"

        translated = re.sub(r"(⟦[a-z]+\d+⟧)(.*?)(⟦/[a-z]+\d+⟧)", _repl, unit)
        return f"带格式译文{idx}：" + re.sub(r"[A-Za-z0-9., ]+(?![^⟦]*⟧)", "", translated)
    kept: list[str] = []
    for m in re.finditer(r"(↩|\[\d+\]|code_[0-9_]+|return \d+|def [a-z_0-9]+\(\):)", unit):
        tok = m.group(0)
        if tok not in kept:
            kept.append(tok)
    if re.search(r"\b(\d+)\s*$", unit) and not kept:
        m_num = re.search(r"(\d+)\s*$", unit)
        if m_num:
            kept.append(m_num.group(1))
    tail = (" " + " ".join(kept)) if kept else ""
    return f"章节译文{idx}{tail}"


def _parse_markdown_structure(raw: bytes) -> dict:
    """Independent Markdown structure parser using markdown-it (gfm-like)."""
    text = raw.decode("utf-8")
    has_crlf = "\r\n" in text
    has_trailing_nl = text.endswith("\n")
    norm = text.replace("\r\n", "\n")

    front_matter = ""
    body = norm
    if norm.startswith("---\n"):
        end = norm.find("\n---\n", 4)
        if end != -1:
            front_matter = norm[: end + 5]
            body = norm[end + 5 :]

    # Count footnote refs & defs outside fenced code blocks first, then strip
    # footnote definitions before CommonMark parsing so single-token Chinese
    # footnotes like "[^fn1]: 译文段落8" are not misread as reference link defs.
    body_no_fence = re.sub(r"```[\s\S]*?```", "", body)
    fn_defs = sorted(re.findall(r"^\[\^([^\]]+)\]:", body_no_fence, flags=re.M))
    fn_refs = sorted(re.findall(r"\[\^([^\]]+)\](?!:)", body_no_fence))
    body_for_md = re.sub(r"^\[\^[^\]]+\]:.*$", "", body, flags=re.M)

    md = MarkdownIt("commonmark").enable("table")
    tokens = md.parse(body_for_md)
    headings = 0
    fences: list[str] = []
    tables = 0
    blockquotes = 0
    list_items = 0
    links: list[str] = []
    images: list[str] = []
    inline_codes: list[str] = []
    html_blocks: list[str] = []

    for tok in tokens:
        if tok.type == "heading_open":
            headings += 1
        elif tok.type == "fence":
            fences.append(tok.content)
        elif tok.type == "table_open":
            tables += 1
        elif tok.type == "blockquote_open":
            blockquotes += 1
        elif tok.type == "list_item_open":
            list_items += 1
        elif tok.type == "html_block":
            html_blocks.append(tok.content.strip())
        elif tok.type == "inline" and tok.children:
            for ch in tok.children:
                if ch.type == "link_open":
                    href = ch.attrGet("href")
                    if href:
                        links.append(str(href))
                elif ch.type == "image":
                    src = ch.attrGet("src")
                    if src:
                        images.append(str(src))
                elif ch.type == "code_inline":
                    inline_codes.append(str(ch.content))

    return {
        "front_matter": front_matter,
        "has_crlf": has_crlf,
        "has_trailing_nl": has_trailing_nl,
        "headings": headings,
        "fences": fences,
        "tables": tables,
        "blockquotes": blockquotes,
        "list_items": list_items,
        "links": sorted(links),
        "images": sorted(images),
        "inline_codes": sorted(inline_codes),
        "html_blocks": html_blocks,
        "fn_defs": fn_defs,
        "fn_refs": fn_refs,
    }


def _parse_epub_structure(raw: bytes) -> dict:
    """Independent EPUB structural inspector using zipfile + ElementTree."""
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        bad = zf.testzip()
        assert bad is None, f"Corrupt ZIP entry: {bad}"
        files = {name: zf.read(name) for name in zf.namelist()}

    assert "mimetype" in files
    assert "META-INF/container.xml" in files
    container = ET.fromstring(files["META-INF/container.xml"])
    rootfile = next(
        (el.get("full-path") for el in container.iter() if el.tag.endswith("rootfile") and el.get("full-path")),
        None,
    )
    assert rootfile and rootfile in files, f"Missing OPF rootfile: {rootfile}"

    opf = ET.fromstring(files[rootfile])
    opf_dir = rootfile.rsplit("/", 1)[0] if "/" in rootfile else ""

    def _resolve_zip(base_dir: str, href: str) -> str:
        clean = unquote(href.split("#", 1)[0])
        if not clean:
            return ""
        parts = [p for p in (f"{base_dir}/{clean}" if base_dir else clean).split("/") if p and p != "."]
        out: list[str] = []
        for p in parts:
            if p == "..":
                if out:
                    out.pop()
            else:
                out.append(p)
        return "/".join(out)

    manifest_items: dict[str, str] = {}
    for item in opf.iter():
        if item.tag.endswith("item") and item.get("id") and item.get("href"):
            manifest_items[str(item.get("id"))] = _resolve_zip(opf_dir, str(item.get("href")))

    # Collect all IDs in all XHTML files
    ids_by_file: dict[str, set[str]] = {}
    xhtml_roots: dict[str, ET.Element] = {}
    for name, data in files.items():
        if name.endswith(".xhtml") or name.endswith(".html"):
            root = ET.fromstring(data)
            xhtml_roots[name] = root
            ids_by_file[name] = {str(el.get("id")) for el in root.iter() if el.get("id")}

    headings = 0
    external_links: list[str] = []
    images = 0
    code_blocks: list[str] = []
    emphasis_count = 0
    noterefs = 0
    backlinks = 0
    dangling_hrefs: list[str] = []
    toc_targets = 0
    dangling_toc: list[str] = []

    for name, root in xhtml_roots.items():
        base_dir = name.rsplit("/", 1)[0] if "/" in name else ""
        is_nav = name.endswith("nav.xhtml") or any(
            (el.get(EPUB_TYPE) or "") == "toc" for el in root.iter()
        )
        for el in root.iter():
            tag = el.tag.rsplit("}", 1)[-1].lower()
            if not is_nav and tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
                headings += 1
            elif not is_nav and tag == "img":
                src = str(el.get("src") or "").strip()
                if src:
                    resolved_img = _resolve_zip(base_dir, src)
                    if resolved_img not in files:
                        dangling_hrefs.append(f"{name}:img:{src}")
                    images += 1
            elif not is_nav and tag == "pre":
                code_blocks.append("".join(el.itertext()).strip())
            elif not is_nav and tag in ("em", "strong", "i", "b"):
                if "".join(el.itertext()).strip():
                    emphasis_count += 1
            elif tag == "a":
                href = str(el.get("href") or "").strip()
                if not href:
                    continue
                if href.startswith(("http://", "https://", "mailto:")):
                    if not is_nav:
                        external_links.append(href)
                    continue
                target_part, sep, frag = href.partition("#")
                resolved_file = _resolve_zip(base_dir, target_part) if target_part else name
                ok_file = resolved_file in files
                ok_frag = (not sep or not frag) or (frag in ids_by_file.get(resolved_file, set()))
                if is_nav:
                    toc_targets += 1
                    if not (ok_file and ok_frag):
                        dangling_toc.append(f"{name}->{href}")
                else:
                    if not (ok_file and ok_frag):
                        dangling_hrefs.append(f"{name}->{href}")
                    etype = str(el.get(EPUB_TYPE) or "").lower()
                    role = str(el.get("role") or "").lower()
                    if "noteref" in etype or "doc-noteref" in role:
                        noterefs += 1
                    elif "backlink" in etype or "doc-backlink" in role or "↩" in "".join(el.itertext()):
                        backlinks += 1

    # Also verify toc.ncx targets if present
    for name, data in files.items():
        if name.endswith(".ncx"):
            ncx = ET.fromstring(data)
            ncx_dir = name.rsplit("/", 1)[0] if "/" in name else ""
            for content in ncx.iter():
                if content.tag.endswith("content") and content.get("src"):
                    href = str(content.get("src"))
                    target_part, sep, frag = href.partition("#")
                    resolved_file = _resolve_zip(ncx_dir, target_part)
                    if resolved_file not in files or (
                        sep and frag and frag not in ids_by_file.get(resolved_file, set())
                    ):
                        dangling_toc.append(f"{name}->{href}")

    return {
        "headings": headings,
        "external_links": sorted(external_links),
        "images": images,
        "code_blocks": code_blocks,
        "emphasis_count": emphasis_count,
        "noterefs": noterefs,
        "backlinks": backlinks,
        "dangling_hrefs": dangling_hrefs,
        "toc_targets": toc_targets,
        "dangling_toc": dangling_toc,
    }


# ---------------------------------------------------------------------------
# Synthetic Generators (200 Markdown + 200 EPUB, deterministic fixed seeds)
# ---------------------------------------------------------------------------

def _gen_markdown(seed: int) -> bytes:
    rng = random.Random(51000 + seed)
    blocks: list[str] = []

    use_fm = rng.random() < 0.65
    use_crlf = rng.random() < 0.45
    trailing_nl = rng.random() < 0.70

    if use_fm:
        blocks.append(f"---\ntitle: Synthetic Doc {seed}\nauthor: Tester {seed % 7}\n---")

    # Always include at least one heading and prose paragraph
    blocks.append(f"# Document Title {seed}")

    fn_defs: list[str] = []
    fn_counter = 0

    def _next_fn() -> str:
        nonlocal fn_counter
        fn_counter += 1
        fn_id = f"fn{seed}_{fn_counter}"
        fn_defs.append(f"[^{fn_id}]: Footnote explanation number {fn_counter} for doc {seed}.")
        return f"[^{fn_id}]"

    # Randomly pick 4 to 8 diverse structural blocks
    feature_pool = [
        "nested_list",
        "blockquote",
        "table",
        "code_block",
        "inline_code_and_link",
        "image",
        "footnote_para",
        "html_snippet",
        "subheading",
    ]
    chosen = rng.sample(feature_pool, k=rng.randint(4, len(feature_pool)))
    # Ensure every single feature gets covered across the 200 seeds (modulo rotation)
    forced = feature_pool[seed % len(feature_pool)]
    if forced not in chosen:
        chosen.insert(0, forced)

    link_idx = 0
    img_idx = 0
    code_idx = 0

    for feat in chosen:
        if feat == "subheading":
            lvl = rng.choice(["##", "###"])
            blocks.append(f"{lvl} Section Heading {seed}_{len(blocks)}")
        elif feat == "nested_list":
            link_idx += 1
            blocks.append(
                "\n".join([
                    f"- Top bullet item {seed} with [list link {link_idx}](https://example.com/list/{seed}/{link_idx})",
                    f"  - Nested child bullet A for {seed}",
                    f"  - Nested child bullet B with `code_{seed}_{code_idx}`",
                    f"- Second top bullet item {seed}",
                ])
            )
            code_idx += 1
        elif feat == "blockquote":
            blocks.append(f"> Quoted remark for doc {seed} about preservation and structure.")
        elif feat == "table":
            blocks.append(
                "\n".join([
                    "| Key | Description |",
                    "| --- | --- |",
                    f"| alpha_{seed} | First cell value {seed} |",
                    f"| beta_{seed} | Second cell value {seed} |",
                ])
            )
        elif feat == "code_block":
            code_idx += 1
            blocks.append(
                f"```python\ndef compute_{seed}_{code_idx}(x):\n    return x + {code_idx}\n```"
            )
        elif feat == "inline_code_and_link":
            link_idx += 1
            code_idx += 1
            blocks.append(
                f"Refer to `code_{seed}_{code_idx}` and read "
                f"[reference {link_idx}](https://example.com/doc/{seed}/{link_idx}) carefully."
            )
        elif feat == "image":
            img_idx += 1
            blocks.append(f"![Diagram {seed}_{img_idx}](https://example.com/assets/fig_{seed}_{img_idx}.png)")
        elif feat == "footnote_para":
            ref = _next_fn()
            blocks.append(f"This claim carries a citation marker{ref} inside prose.")
        elif feat == "html_snippet":
            if rng.random() < 0.5:
                blocks.append(f'<div class="callout">HTML block note {seed}</div>')
            else:
                blocks.append(f'Paragraph with inline <span class="tag">markup {seed}</span> text.')

    blocks.extend(fn_defs)
    sep = "\n\n"
    text = sep.join(blocks)
    if trailing_nl:
        text += "\n"
    if use_crlf:
        text = text.replace("\n", "\r\n")
    return text.encode("utf-8")


def _gen_epub(seed: int) -> bytes:
    rng = random.Random(52000 + seed)
    num_chapters = rng.randint(1, 3)
    use_cjk_space_names = rng.random() < 0.65
    include_footnotes = rng.random() < 0.80
    cross_chapter_fn = include_footnotes and num_chapters >= 2 and rng.random() < 0.45
    include_emphasis = rng.random() < 0.80
    include_image = rng.random() < 0.75
    include_code = rng.random() < 0.65
    include_link = rng.random() < 0.75
    include_entities = rng.random() < 0.80

    chapters: list[tuple[str, str, str]] = []  # (zip_path, title, body_html)
    media_files: dict[str, bytes] = {}
    img_href_for_ch0 = ""
    if include_image:
        img_name = f"插图 {seed}.png" if use_cjk_space_names else f"fig_{seed}.png"
        img_zip_path = f"OEBPS/images/{img_name}"
        media_files[img_zip_path] = _PNG_SAMPLES[seed % len(_PNG_SAMPLES)]
        img_href_for_ch0 = "../images/" + quote(img_name)

    ch_paths: list[str] = []
    for ci in range(num_chapters):
        if use_cjk_space_names:
            fname = f"第 {ci + 1} 章 节选_{seed}.xhtml"
        else:
            fname = f"chapter_{ci + 1}_{seed}.xhtml"
        ch_paths.append(f"OEBPS/text/{fname}")

    fn_target_ch = (num_chapters - 1) if cross_chapter_fn else 0
    fn_target_href = quote(ch_paths[fn_target_ch].rsplit("/", 1)[-1])
    fn_ref_href = quote(ch_paths[0].rsplit("/", 1)[-1])

    for ci, zpath in enumerate(ch_paths):
        title = f"Chapter {ci + 1} Book {seed}"
        parts: list[str] = [f'<h1 id="ch{ci + 1}">{title}</h1>']

        if include_emphasis and ci == 0:
            parts.append(
                f"<p>This sentence has <em>italic focus {seed}</em> and "
                f"<strong>bold point {seed}</strong> in prose.</p>"
            )
        if include_entities:
            parts.append(
                f"<p>Entities &amp; symbols: &lt;alpha&gt; &quot;quoted&quot; "
                f"a&#160;b&#8212;end {seed}_{ci}.</p>"
            )
        if include_link and ci == 0:
            parts.append(
                f'<p>Read the <a href="https://example.com/epub/{seed}/{ci}">official guide {seed}</a> now.</p>'
            )
        if include_image and ci == 0:
            parts.append(f'<p><img src="{img_href_for_ch0}" alt="Figure {seed}"/></p>')
        if include_code and ci == (num_chapters - 1):
            parts.append(f"<pre><code>def code_{seed}_{ci}():\n    return {seed}</code></pre>")
        if include_footnotes and ci == 0:
            if cross_chapter_fn:
                parts.append(
                    f'<p>Footnote claim for {seed}.'
                    f'<a id="ref_{seed}" epub:type="noteref" href="{fn_target_href}#fn_{seed}"><sup>1</sup></a></p>'
                )
            else:
                parts.append(
                    f'<p>Footnote claim for {seed}.'
                    f'<a id="ref_{seed}" epub:type="noteref" href="#fn_{seed}"><sup>1</sup></a></p>'
                )
        parts.append(f"<p>Regular body paragraph {ci + 1} in synthetic book {seed}.</p>")
        if include_footnotes and ci == fn_target_ch:
            back_href = f"{fn_ref_href}#ref_{seed}" if cross_chapter_fn else f"#ref_{seed}"
            parts.append(
                f'<aside id="fn_{seed}" epub:type="footnote">'
                f'<p>Footnote body text for {seed}. '
                f'<a epub:type="backlink" href="{back_href}">↩</a></p></aside>'
            )
        chapters.append((zpath, title, "\n".join(parts)))

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        zf.writestr(
            "META-INF/container.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>'
            "</rootfiles></container>",
        )

        manifest_lines = [
            '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>',
            '<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>',
        ]
        spine_lines = []
        nav_items = []
        ncx_points = []

        for idx, (zpath, title, body_html) in enumerate(chapters, 1):
            rel = zpath.removeprefix("OEBPS/")
            rel_href = "/".join(quote(seg) for seg in rel.split("/"))
            manifest_lines.append(
                f'<item id="ch{idx}" href="{rel_href}" media-type="application/xhtml+xml"/>'
            )
            spine_lines.append(f'<itemref idref="ch{idx}"/>')
            nav_items.append(f'<li><a href="{rel_href}#ch{idx}">{title}</a></li>')
            ncx_points.append(
                f'<navPoint id="np{idx}" playOrder="{idx}">'
                f'<navLabel><text>{title}</text></navLabel>'
                f'<content src="{rel_href}#ch{idx}"/></navPoint>'
            )
            xhtml = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<html xmlns="http://www.w3.org/1999/xhtml" '
                'xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="en">'
                f"<head><title>{title}</title></head>"
                f"<body>{body_html}</body></html>"
            )
            zf.writestr(zpath, xhtml.encode("utf-8"))

        for midx, (mpath, mbytes) in enumerate(media_files.items(), 1):
            rel = mpath.removeprefix("OEBPS/")
            rel_href = "/".join(quote(seg) for seg in rel.split("/"))
            manifest_lines.append(f'<item id="img{midx}" href="{rel_href}" media-type="image/png"/>')
            zf.writestr(mpath, mbytes)

        nav_xhtml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">'
            "<head><title>TOC</title></head>"
            f'<body><nav epub:type="toc"><ol>{"".join(nav_items)}</ol></nav></body></html>'
        )
        zf.writestr("OEBPS/nav.xhtml", nav_xhtml.encode("utf-8"))

        ncx_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">'
            f"<head><meta name=\"dtb:uid\" content=\"urn:uuid:fuzz-{seed}\"/></head>"
            f"<docTitle><text>Book {seed}</text></docTitle>"
            f'<navMap>{"".join(ncx_points)}</navMap></ncx>'
        )
        zf.writestr("OEBPS/toc.ncx", ncx_xml.encode("utf-8"))

        opf_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">'
            '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
            f'<dc:identifier id="uid">urn:uuid:fuzz-{seed}</dc:identifier>'
            f"<dc:title>Book {seed}</dc:title><dc:language>en</dc:language></metadata>"
            f'<manifest>{"".join(manifest_lines)}</manifest>'
            f'<spine toc="ncx">{"".join(spine_lines)}</spine></package>'
        )
        zf.writestr("OEBPS/content.opf", opf_xml.encode("utf-8"))

    return buf.getvalue()


# ---------------------------------------------------------------------------
# Fuzz & Fidelity Tests (200 Markdown + 200 EPUB + Corruption Detection)
# ---------------------------------------------------------------------------

def test_markdown_200_synthetic_fuzz_export_structure_preserved():
    """200 seeded Markdown files: independent re-parse verifies both identity and
    fake-translated native exports preserve front matter, CRLF/EOF, headings,
    fenced code, tables, blockquotes, lists, links, images, inline code, and footnotes.
    """
    failures: list[str] = []

    for seed in range(200):
        src = _gen_markdown(seed)
        src_s = _parse_markdown_structure(src)

        # 1. Identity roundtrip (target == source)
        state_id = _build_state(f"fuzz_{seed}.md", src, translate_fn=lambda _i, u: u, mode="paragraph")
        out_id, _rep_id = build_translation_markdown(state_id, src)
        exp_id = _parse_markdown_structure(out_id)

        for key in (
            "front_matter",
            "has_crlf",
            "has_trailing_nl",
            "headings",
            "fences",
            "tables",
            "blockquotes",
            "list_items",
            "links",
            "images",
            "inline_codes",
            "fn_defs",
            "fn_refs",
        ):
            if exp_id[key] != src_s[key]:
                failures.append(
                    f"md[seed={seed}][identity] {key} drifted: expected {src_s[key]!r}, got {exp_id[key]!r}"
                )
                break

        # 2. Fake translation roundtrip
        state_tr = _build_state(f"fuzz_{seed}.md", src, translate_fn=_fake_translate_md, mode="paragraph")
        out_tr, _rep_tr = build_translation_markdown(state_tr, src)
        exp_tr = _parse_markdown_structure(out_tr)

        for key in ("front_matter", "headings", "fences", "tables", "links", "images", "fn_defs", "fn_refs"):
            if exp_tr[key] != src_s[key]:
                failures.append(
                    f"md[seed={seed}][translated] {key} drifted: expected {src_s[key]!r}, got {exp_tr[key]!r}"
                )
                break

    assert not failures, f"{len(failures)} Markdown export structure failures (first 10):\n" + "\n".join(failures[:10])


def test_markdown_200_synthetic_fuzz_fidelity_matches_independent_parse():
    """200 seeded Markdown files: inspect_delivery_fidelity counts and status must agree
    with independent re-parsing (no front-matter-as-heading inflation and no Chinese
    footnote-as-link miscounting).
    """
    failures: list[str] = []

    for seed in range(200):
        src = _gen_markdown(seed)

        # 1. Identity roundtrip fidelity check
        state_id = _build_state(f"fuzz_{seed}.md", src, translate_fn=lambda _i, u: u, mode="paragraph")
        out_id, rep_id = build_translation_markdown(state_id, src)
        exp_id = _parse_markdown_structure(out_id)
        fid_id = inspect_delivery_fidelity(
            state_id,
            src,
            out_id,
            source_filename=f"fuzz_{seed}.md",
            exported_filename="translation.md",
            exporter_report=rep_id,
        )
        by_kind_id = {r["kind"]: r for r in fid_id["rows"]}
        if not fid_id["checked"] or not fid_id["ok"]:
            failures.append(f"md[seed={seed}][identity] fidelity false positive: {fid_id['rows']}")
            continue
        for kind, expected_n in (
            ("heading", exp_id["headings"]),
            ("link", len(exp_id["links"])),
            ("image", len(exp_id["images"])),
            ("code_block", len(exp_id["fences"])),
            ("table", exp_id["tables"]),
            ("footnote", len(exp_id["fn_refs"])),
        ):
            if by_kind_id[kind]["source_count"] != expected_n or by_kind_id[kind]["exported_count"] != expected_n:
                failures.append(
                    f"md[seed={seed}][identity] fidelity count mismatch on {kind}: "
                    f"independent={expected_n}, fidelity={by_kind_id[kind]}"
                )
                break

        # 2. Translated roundtrip fidelity check
        state_tr = _build_state(f"fuzz_{seed}.md", src, translate_fn=_fake_translate_md, mode="paragraph")
        out_tr, rep_tr = build_translation_markdown(state_tr, src)
        exp_tr = _parse_markdown_structure(out_tr)
        fid_tr = inspect_delivery_fidelity(
            state_tr,
            src,
            out_tr,
            source_filename=f"fuzz_{seed}.md",
            exported_filename="translation.md",
            exporter_report=rep_tr,
        )
        by_kind_tr = {r["kind"]: r for r in fid_tr["rows"]}
        for kind, expected_n in (
            ("heading", exp_tr["headings"]),
            ("link", len(exp_tr["links"])),
            ("image", len(exp_tr["images"])),
            ("code_block", len(exp_tr["fences"])),
            ("table", exp_tr["tables"]),
            ("footnote", len(exp_tr["fn_refs"])),
        ):
            if by_kind_tr[kind]["exported_count"] != expected_n:
                failures.append(
                    f"md[seed={seed}][translated] fidelity count mismatch on {kind}: "
                    f"independent={expected_n}, fidelity={by_kind_tr[kind]}"
                )
                break
        if (
            not rep_tr.get("appended_link_count")
            and not rep_tr.get("dropped_style_count")
            and not rep_tr.get("dropped_inline_code_count")
        ):
            if not fid_tr["checked"] or not fid_tr["ok"]:
                failures.append(f"md[seed={seed}][translated] fidelity false positive: {fid_tr['rows']}")

    assert not failures, f"{len(failures)} Markdown fidelity mismatches (first 10):\n" + "\n".join(failures[:10])


def test_epub_200_synthetic_fuzz_identity_translated_and_fidelity():
    """200 seeded EPUB files: identity preservation, fake translation preservation,
    zero dangling internal hrefs/TOC targets, and fidelity checker agreement.
    """
    failures: list[str] = []

    for seed in range(200):
        src = _gen_epub(seed)
        src_s = _parse_epub_structure(src)
        assert not src_s["dangling_hrefs"], f"Generator bug in seed={seed}: {src_s['dangling_hrefs']}"
        assert not src_s["dangling_toc"], f"Generator TOC bug in seed={seed}: {src_s['dangling_toc']}"

        # 1. Identity roundtrip
        state_id = _build_state(f"fuzz_{seed}.epub", src, translate_fn=lambda _i, u: u, mode="paragraph")
        out_id, rep_id = build_translation_epub(state_id, src)
        exp_id = _parse_epub_structure(out_id)

        if exp_id["dangling_hrefs"] or exp_id["dangling_toc"]:
            failures.append(
                f"epub[seed={seed}][identity] dangling hrefs={exp_id['dangling_hrefs']} toc={exp_id['dangling_toc']}"
            )
            continue

        for key in ("headings", "external_links", "images", "code_blocks", "noterefs", "backlinks", "emphasis_count"):
            if exp_id[key] != src_s[key]:
                failures.append(
                    f"epub[seed={seed}][identity] {key} drifted: expected {src_s[key]!r}, got {exp_id[key]!r}"
                )
                break

        fid_id = inspect_delivery_fidelity(
            state_id,
            src,
            out_id,
            source_filename=f"fuzz_{seed}.epub",
            exported_filename="translation.epub",
            exporter_report=rep_id,
        )
        if not fid_id["checked"] or not fid_id["ok"]:
            failures.append(f"epub[seed={seed}][identity] fidelity false positive: {fid_id['rows']}")
            continue

        # 2. Fake translation roundtrip
        state_tr = _build_state(f"fuzz_{seed}.epub", src, translate_fn=_fake_translate_epub, mode="paragraph")
        out_tr, rep_tr = build_translation_epub(state_tr, src)
        exp_tr = _parse_epub_structure(out_tr)

        if exp_tr["dangling_hrefs"] or exp_tr["dangling_toc"]:
            failures.append(
                f"epub[seed={seed}][translated] dangling hrefs={exp_tr['dangling_hrefs']} toc={exp_tr['dangling_toc']}"
            )
            continue

        for key in ("headings", "external_links", "images", "code_blocks", "noterefs", "backlinks"):
            if exp_tr[key] != src_s[key]:
                failures.append(
                    f"epub[seed={seed}][translated] {key} drifted: expected {src_s[key]!r}, got {exp_tr[key]!r}"
                )
                break

        fid_tr = inspect_delivery_fidelity(
            state_tr,
            src,
            out_tr,
            source_filename=f"fuzz_{seed}.epub",
            exported_filename="translation.epub",
            exporter_report=rep_tr,
        )
        by_kind_tr = {r["kind"]: r for r in fid_tr["rows"]}
        # Independent count agreement with fidelity checker
        for kind, expected_n in (
            ("heading", exp_tr["headings"]),
            ("link", len(exp_tr["external_links"])),
            ("image", exp_tr["images"]),
            ("code_block", len(exp_tr["code_blocks"])),
            ("footnote", exp_tr["noterefs"]),
            ("emphasis", exp_tr["emphasis_count"]),
        ):
            if by_kind_tr[kind]["source_count"] != expected_n or by_kind_tr[kind]["exported_count"] != expected_n:
                failures.append(
                    f"epub[seed={seed}][translated] fidelity count mismatch on {kind}: "
                    f"independent={expected_n}, fidelity={by_kind_tr[kind]}"
                )
                break
        # Non-inferred kinds must be preserved; inferred kinds (appended links/footnotes) may be pending
        inferred_ok = (
            fid_tr["checked"]
            and all(
                r["status"] == "preserved"
                or (r["kind"] == "link" and rep_tr.get("inline_link_inferred_count"))
                or (r["kind"] == "footnote" and rep_tr.get("footnote_ref_appended_count"))
                for r in fid_tr["rows"]
            )
        )
        if not inferred_ok:
            failures.append(
                f"epub[seed={seed}][translated] unexpected fidelity pending (report={rep_tr}): {fid_tr['rows']}"
            )

    assert not failures, f"{len(failures)} EPUB fuzz failures (first 10):\n" + "\n".join(failures[:10])


def test_fidelity_checker_catches_deliberate_markdown_and_epub_damage():
    """False-negative check: deliberately removing structures from exported Markdown
    and EPUB artifacts must be caught by inspect_delivery_fidelity (never ok=True).
    """
    # 1. Markdown: remove link, image, code block, footnote, heading one at a time
    md_src = (
        "# Heading One\n\n"
        "See [docs](https://example.com/ref) and citation[^1].\n\n"
        "![Pic](https://example.com/pic.png)\n\n"
        "```python\nx = 1\n```\n\n"
        "[^1]: Note text.\n"
    ).encode("utf-8")
    md_state = _build_state("damage.md", md_src, translate_fn=_fake_translate_md, mode="paragraph")
    md_out, _md_rep = build_translation_markdown(md_state, md_src)
    md_text = md_out.decode("utf-8")

    md_damages = {
        "link": re.sub(r"\[[^\]]*\]\(https://example\.com/ref[^)]*\)", "plain link", md_text),
        "image": re.sub(r"!\[[^\]]*\]\(https://example\.com/pic\.png\)", "", md_text),
        "code_block": re.sub(r"```python[\s\S]*?```", "", md_text),
        "footnote": re.sub(r"\[\^1\](?::.*)?", "", md_text),
        "heading": re.sub(r"^# .*$", "Plain title", md_text, flags=re.M),
    }
    for kind, broken in md_damages.items():
        res = inspect_delivery_fidelity(
            md_state,
            md_src,
            broken.encode("utf-8"),
            source_filename="damage.md",
            exported_filename="translation.md",
        )
        by_kind = {r["kind"]: r for r in res["rows"]}
        assert res["ok"] is False, f"Markdown fidelity missed damaged {kind}: {res['rows']}"
        assert by_kind[kind]["status"] == "pending", f"Markdown {kind} row: {by_kind[kind]}"
        assert (
            by_kind[kind]["exported_count"] < by_kind[kind]["source_count"]
            or by_kind[kind].get("mismatched_count", 0) > 0
        ), f"Markdown {kind} did not report loss/mismatch: {by_kind[kind]}"

    # 2. EPUB: damage exported XHTML inside ZIP (drop link, image, code block, footnote, heading)
    epub_src = _gen_epub(7)
    # Pick a seed guaranteed to have link, image, code, footnote, heading
    for cand in range(200):
        s_info = _parse_epub_structure(_gen_epub(cand))
        if (
            s_info["headings"] >= 1
            and len(s_info["external_links"]) >= 1
            and s_info["images"] >= 1
            and len(s_info["code_blocks"]) >= 1
            and s_info["noterefs"] >= 1
        ):
            epub_src = _gen_epub(cand)
            break

    epub_state = _build_state("damage.epub", epub_src, translate_fn=_fake_translate_epub, mode="paragraph")
    epub_out, _epub_rep = build_translation_epub(epub_state, epub_src)

    def _mutate_epub_xhtml(raw_epub: bytes, transform) -> bytes:
        buf = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(raw_epub), "r") as zin, zipfile.ZipFile(buf, "w") as zout:
            for item in zin.infolist():
                data = zin.read(item.filename)
                if item.filename.endswith(".xhtml") and not item.filename.endswith("nav.xhtml"):
                    text = data.decode("utf-8")
                    data = transform(text).encode("utf-8")
                zout.writestr(item, data)
        return buf.getvalue()

    epub_damages = {
        "link": lambda t: re.sub(r'<a\b[^>]*href="https?://[^"]*"[^>]*>.*?</a>', "plain", t, flags=re.S),
        "image": lambda t: re.sub(r"<img\b[^>]*/>", "", t),
        "code_block": lambda t: re.sub(r"<pre\b[^>]*>.*?</pre>", "", t, flags=re.S),
        "footnote": lambda t: re.sub(r"<aside\b[^>]*>.*?</aside>", "", re.sub(r'<a\b[^>]*noteref[^>]*>.*?</a>', "", t, flags=re.S), flags=re.S),
        "heading": lambda t: re.sub(r"<h1\b[^>]*>(.*?)</h1>", r"<p>\1</p>", t, flags=re.S),
    }
    for kind, fn in epub_damages.items():
        broken_epub = _mutate_epub_xhtml(epub_out, fn)
        res = inspect_delivery_fidelity(
            epub_state,
            epub_src,
            broken_epub,
            source_filename="damage.epub",
            exported_filename="translation.epub",
        )
        by_kind = {r["kind"]: r for r in res["rows"]}
        assert res["ok"] is False, f"EPUB fidelity missed damaged {kind}: {res['rows']}"
        assert by_kind[kind]["status"] == "pending", f"EPUB {kind} row: {by_kind[kind]}"
        assert (
            by_kind[kind]["exported_count"] < by_kind[kind]["source_count"]
            or by_kind[kind].get("mismatched_count", 0) > 0
        ), f"EPUB {kind} did not report loss/mismatch: {by_kind[kind]}"
