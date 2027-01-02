"""Split out of core.py.

Moved verbatim out of ``core.py``; ``core`` re-exports every public and private
name defined here.  Anything still owned by ``core`` is read late-bound through
``_c`` so that tests (and callers) that patch ``core.X`` keep working.
"""

import io
import re
from folith.delivery_labels import labels as _labels, language_key
from folith.lazy_imports import LazyAttribute, LazyModule
from folith.textual import text_direction
from folith import verbatim_blocks as _verbatim
from html import escape as html_escape
from folith.engine._link import core as _c


# #659: PDF/Excel/DOCX libraries load only when an export actually runs.
fitz = LazyModule("pymupdf")
pd = LazyModule("pandas")
Document = LazyAttribute("docx", "Document")


def _docx_part_texts(document, needle):
    """读取 word/<needle> 部件里的全部文本（脚注/尾注/批注不在正文 XML 里）。"""
    try:
        package = getattr(document.part, "package", None)
        if package is None:
            return []
        blob = None
        for part in package.parts:
            if needle in str(getattr(part, "partname", "")):
                blob = part.blob
                break
        if not blob:
            return []
        from lxml import etree
        root = etree.fromstring(bytes(blob))
    except Exception:  # noqa: BLE001 - report is best-effort, never blocks import
        return []
    return [str(node.text or "").strip() for node in root.iter(f"{_c._W_NS}t")
            if str(node.text or "").strip()]


def _docx_unread_texts(body):
    """Text the paragraph reader skips: content controls, smart tags, simple fields.

    Tables and text boxes have their own entry, and a table of contents is not
    prose, so none of them is counted here.  Neither are page numbers and check
    boxes: only values with letters can be missing from a translation.
    """
    w = _c._W_NS
    wrappers = {f"{w}{name}" for name in ("sdt", "smartTag", "fldSimple", "customXml")}
    skipped = wrappers | {f"{w}{name}" for name in ("tbl", "txbxContent")}
    found = []
    for node in body.iter(*wrappers):
        if _in_shadowed_mc_fallback(node):
            continue
        if any(parent.tag in skipped for parent in node.iterancestors()):
            continue
        gallery = node.find(f"{w}sdtPr/{w}docPartObj/{w}docPartGallery")
        if gallery is not None and gallery.get(f"{w}val") == "Table of Contents":
            continue
        text = "".join(str(part.text or "") for part in node.iter(f"{w}t")).strip()
        if any(char.isalpha() for char in text):
            found.append(text)
    return found


def _in_shadowed_mc_fallback(node) -> bool:
    """True when *node* sits inside an ``mc:Fallback`` paired with an ``mc:Choice``."""
    mc_ns = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"
    mc_alt = f"{mc_ns}AlternateContent"
    mc_choice = f"{mc_ns}Choice"
    mc_fallback = f"{mc_ns}Fallback"
    for anc in node.iterancestors():
        if anc.tag == mc_fallback:
            parent = anc.getparent()
            if parent is not None and parent.tag == mc_alt and parent.find(mc_choice) is not None:
                return True
    return False


def _docx_image_alt_texts(body):
    """Meaningful alt text on embedded Word drawings/VML images skipped by import."""
    from folith.text_import import is_meaningful_alt_text

    wp_ns = "{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}"
    adec_ns = "{http://schemas.microsoft.com/office/drawing/2017/decorative}"
    v_ns = "{urn:schemas-microsoft-com:vml}"
    v_shape_tag = f"{v_ns}shape"
    v_imagedata_tag = f"{v_ns}imagedata"
    found = []
    for doc_pr in body.iter(f"{wp_ns}docPr"):
        if _in_shadowed_mc_fallback(doc_pr):
            continue
        deco = doc_pr.find(f".//{adec_ns}decorative")
        if deco is not None and str(deco.get("val") or "").strip().lower() in {"1", "true"}:
            continue
        text = re.sub(r"\s+", " ", str(doc_pr.get("descr") or doc_pr.get("title") or "")).strip()
        if is_meaningful_alt_text(text):
            found.append(text)
    seen_imagedata: set = set()
    for shape in body.iter(v_shape_tag):
        if _in_shadowed_mc_fallback(shape):
            continue
        shape_alt = re.sub(r"\s+", " ", str(shape.get("alt") or "")).strip()
        if is_meaningful_alt_text(shape_alt):
            found.append(shape_alt)
        else:
            shape_alt = ""
        for img_data in shape.iter(v_imagedata_tag):
            seen_imagedata.add(img_data)
            if _in_shadowed_mc_fallback(img_data):
                continue
            img_alt = re.sub(r"\s+", " ", str(img_data.get("alt") or "")).strip()
            if is_meaningful_alt_text(img_alt) and img_alt != shape_alt:
                found.append(img_alt)
    for img_data in body.iter(v_imagedata_tag):
        if img_data in seen_imagedata or _in_shadowed_mc_fallback(img_data):
            continue
        img_alt = re.sub(r"\s+", " ", str(img_data.get("alt") or "")).strip()
        if is_meaningful_alt_text(img_alt):
            found.append(img_alt)
    return found


def _docx_unsupported_parts(document):
    """Inspect a DOCX for content a paragraph-only extractor cannot translate.

    The point is not to support these structures yet: it is to make sure the
    user is never told "文档已导入" while tables, running heads or footnotes were
    silently dropped.  Counting is deliberately structural (no text heuristics).
    """
    parts = []

    def add(kind, label, count, detail, sample=""):
        if count <= 0:
            return
        parts.append({"kind": kind, "label": label, "count": int(count),
                      "detail": detail, "sample": str(sample or "")[:160]})

    try:
        body = document.element.body
        tables = list(getattr(document, "tables", []) or [])
        table_cells = sum(len(row.cells) for table in tables for row in table.rows)
        table_sample = next(
            (str(cell.text).strip() for table in tables for row in table.rows
             for cell in row.cells if str(cell.text).strip()), "")
        add("table", "表格内容", len(tables),
            f"{len(tables)} 个表格、约 {table_cells} 个单元格；表格文字不进入翻译",
            table_sample)

        headers = footers = 0
        header_sample = footer_sample = ""
        for section in getattr(document, "sections", []) or []:
            for paragraph in getattr(section.header, "paragraphs", []) or []:
                text = str(paragraph.text or "").strip()
                if text:
                    headers += 1
                    header_sample = header_sample or text
            for paragraph in getattr(section.footer, "paragraphs", []) or []:
                text = str(paragraph.text or "").strip()
                if text:
                    footers += 1
                    footer_sample = footer_sample or text
        add("header", "页眉", headers,
            f"页眉有 {headers} 段文字（重复页眉是扫描件最常见的问题来源）；"
            "页眉不进入翻译单元，译文不保留页眉",
            header_sample)
        add("footer", "页脚", footers,
            f"页脚有 {footers} 段文字（通常含页码）；"
            "页脚不进入翻译单元，译文不保留页脚",
            footer_sample)

        boxes = [
            node for node in body.findall(f".//{_c._W_NS}txbxContent")
            if not _in_shadowed_mc_fallback(node)
        ]
        box_sample = next(
            (" ".join(str(node.text or "") for node in box.iter(f"{_c._W_NS}t")).strip()
             for box in boxes
             if " ".join(str(node.text or "") for node in box.iter(f"{_c._W_NS}t")).strip()),
            "")
        add("textbox", "文本框", len(boxes),
            f"{len(boxes)} 个文本框；文本框文字不在正文段落里", box_sample)

        controls = _docx_unread_texts(body)
        add("content_control", "内容控件", len(controls),
            f"{len(controls)} 处内容控件或域里的文字没有进入翻译（表单、合同和模板里常见）；"
            "需要翻译的话，请在 Word 里删除控件、保留文字后重新导入",
            controls[0] if controls else "")

        images = [
            node for node in body.findall(f".//{_c._A_NS}blip")
            if not _in_shadowed_mc_fallback(node)
        ]
        add("image", "图片", len(images),
            f"{len(images)} 张内嵌图片按原样保留在源文件里，但图片内的文字不参与翻译")

        image_alts = _docx_image_alt_texts(body)
        add("image_alt", "图片替代文字", len(image_alts),
            f"{len(image_alts)} 处图片替代文字未纳入文本翻译；保留在源文件中。",
            image_alts[0] if image_alts else "")

        equations = [
            node for node in body.findall(f".//{_c._M_NS}oMath")
            if not _in_shadowed_mc_fallback(node)
        ]
        add("equation", "公式", len(equations),
            f"{len(equations)} 处公式不参与翻译")

        footnotes = _docx_part_texts(document, "footnotes.xml")
        add("footnote", "脚注", len(footnotes),
            f"{len(footnotes)} 条脚注不参与翻译", footnotes[0] if footnotes else "")
        endnotes = _docx_part_texts(document, "endnotes.xml")
        add("endnote", "尾注", len(endnotes),
            f"{len(endnotes)} 条尾注不参与翻译", endnotes[0] if endnotes else "")
        comments = _docx_part_texts(document, "comments.xml")
        add("comment", "批注", len(comments),
            f"{len(comments)} 条批注不参与翻译", comments[0] if comments else "")
    except Exception:  # noqa: BLE001
        return parts
    return parts


def findings_report_md(state):
    """把审查结果渲染成 Markdown 报告（下载/展示用）。"""
    from folith.translation_evidence import translation_review_readiness

    stats = state.get("review_stats") or {}
    readiness = translation_review_readiness(state)
    skipped = int(readiness.get("skipped_count") or 0)
    from folith.terminology import terminology_consistency_summary
    term_summary = terminology_consistency_summary(
        state.get("pairs") or [],
        state.get("glossary") or (state.get("glossary_frozen") or {}).get("entries") or [],
        sections=(state.get("document_profile") or {}).get("sections") or None,
        concept_decisions=state.get("concept_decisions"))
    reason_labels = {
        "already_reviewed_tm": "复用已审校翻译记忆",
        "clean_deterministic": "无确定性风险信号",
        "unknown": "未记录跳过原因",
    }
    lines = [
        "# 翻译审查报告", "",
        "## 概览",
        f"- 已审校段落：{stats.get('reviewed_segments', 0)}",
        f"- 审校批次：{stats.get('batches_reviewed', 0)}",
        f"- 审校失败批次：{stats.get('review_failed', 0)}",
        f"- 翻译记忆复用：{state.get('tm_used_count', 0)} 段",
        f"- 未执行本轮独立语义审校：{skipped} 段",
        f"- 审校覆盖状态：{readiness.get('coverage_status')}",
        f"- 审校覆盖完整：{'是' if readiness.get('coverage_complete') else '否'}",
        f"- blocking：{stats.get('blocking', 0)}",
        f"- actionable：{stats.get('actionable', 0)}",
        f"- informational：{stats.get('informational', 0)}",
        f"- 术语译法不一致：{term_summary['inconsistent_segments']} 段"
        f"（{term_summary['inconsistent_terms']} 个术语）",
        "", "## 审校覆盖",
    ]
    if skipped:
        lines.append(f"{skipped} 段未送审（只把有风险信号的批次送独立审校）：")
        for reason, count in sorted(
                (readiness.get("skipped_reason_counts") or {}).items()):
            lines.append(f"- {reason_labels.get(reason, reason)}：{count} 段")
        lines.append("- 跳过不等于审校通过，也不产生独立审校 Finding。")
    elif readiness.get("coverage_status") == "not_required":
        lines.append("当前任务未启用独立审校。")
    else:
        lines.append(
            f"独立审校覆盖 {readiness.get('reviewed_count', 0)} / "
            f"{len(readiness.get('expected_segment_ids') or [])} 段。")
    trigger_counts = stats.get("review_trigger_counts") or {}
    if trigger_counts:
        lines.append("")
        from folith.review_gate import review_reason_label
        lines.append("### 送审原因分布")
        for reason, count in sorted(trigger_counts.items(), key=lambda x: -x[1]):
            lines.append(f"- {review_reason_label(reason)}：{count} 批次")
    lines.extend(["", "## 待处理问题"])
    findings = state.get("findings") or []
    if not findings:
        lines.append("无。")
    else:
        for f in findings:
            line = f"- 第 {f.get('segment_index', -1) + 1} 段 [{f.get('severity')}] {f.get('reason')}"
            if f.get("suggested_target"):
                line += f"（建议译文：{f['suggested_target']}）"
            lines.append(line)
    return "\n".join(lines)


def _apply_doc_fonts(doc):
    """默认字体与可编辑学术文档的基础版式。"""
    from docx.oxml.ns import qn
    from docx.shared import Cm, Pt
    for section in doc.sections:
        section.top_margin = Cm(2.54)
        section.bottom_margin = Cm(2.54)
        section.left_margin = Cm(2.54)
        section.right_margin = Cm(2.54)
    style_sizes = {
        "Normal": 12, "Heading 1": 15, "Heading 2": 13.5,
        "Heading 3": 12.5, "Heading 4": 12, "Title": 18,
    }
    for style_name in ("Normal", "Heading 1", "Heading 2", "Heading 3",
                       "Heading 4", "Title", "Intense Quote", "List Bullet",
                       "List Number"):
        try:
            style = doc.styles[style_name]
        except KeyError:
            continue
        style.font.name = _c.EN_FONT
        if style_name in style_sizes:
            style.font.size = Pt(style_sizes[style_name])
        rpr = style.element.get_or_add_rPr()
        rfonts = rpr.get_or_add_rFonts()
        rfonts.set(qn("w:ascii"), _c.EN_FONT)
        rfonts.set(qn("w:hAnsi"), _c.EN_FONT)
        rfonts.set(qn("w:eastAsia"), _c.CN_FONT)
        if style_name == "Normal":
            style.paragraph_format.line_spacing = 1.5
            style.paragraph_format.space_after = Pt(6)
            style.paragraph_format.first_line_indent = Cm(0.74)
        elif style_name not in {"Title", "Heading 1", "Heading 2", "Heading 3", "Heading 4"}:
            style.paragraph_format.line_spacing = 1.5
            style.paragraph_format.space_after = Pt(6)
            style.paragraph_format.first_line_indent = None


def _apply_run_fonts(run, rtl=False):
    """单个 run 的字体（表格单元格里的 run 不受 Normal 样式继承影响时兜底）。"""
    import unicodedata
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    run.font.name = _c.EN_FONT
    rpr = run._element.get_or_add_rPr()
    rfonts = rpr.get_or_add_rFonts()
    rfonts.set(qn("w:ascii"), _c.EN_FONT)
    rfonts.set(qn("w:hAnsi"), _c.EN_FONT)
    rfonts.set(qn("w:eastAsia"), _c.CN_FONT)
    rfonts.set(qn("w:cs"), "Arial")
    if rtl or any(unicodedata.bidirectional(c) in {"R", "AL"} for c in str(run.text or "")):
        rtl_el = rpr.find(qn("w:rtl"))
        if rtl_el is None:
            rtl_el = OxmlElement("w:rtl")
            rpr.append(rtl_el)
        rtl_el.set(qn("w:val"), "1")


def _apply_paragraph_direction(paragraph, language=None):
    """Set the direction on the individual paragraph, including table cells."""
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    rtl = text_direction(paragraph.text, language) == "rtl"
    ppr = paragraph._p.get_or_add_pPr()
    bidi = ppr.find(qn("w:bidi"))
    if bidi is None:
        bidi = OxmlElement("w:bidi")
        ppr.append(bidi)
    bidi.set(qn("w:val"), "1" if rtl else "0")
    paragraph.alignment = WD_ALIGN_PARAGRAPH.RIGHT if rtl else WD_ALIGN_PARAGRAPH.LEFT
    if rtl:
        # Logical leading alignment stays on the right in RTL renderers;
        # literal "right" is mirrored by paragraph BiDi in LibreOffice.
        ppr.find(qn("w:jc")).set(qn("w:val"), "start")
    for run in paragraph.runs:
        _apply_run_fonts(run, rtl=rtl)


def dict_to_excel(term_dict):
    df = pd.DataFrame(list(term_dict.items()), columns=["Source", "Target"])
    output = io.BytesIO()
    with pd.ExcelWriter(output, engine='openpyxl') as writer:
        df.to_excel(writer, index=False)
    output.seek(0)
    return output


def paragraphs_to_word(paragraphs, source_lang=None):
    doc = Document()
    _apply_doc_fonts(doc)
    doc.add_heading('阶段一：清洗后原文提取', 0)
    for p in paragraphs:
        _apply_paragraph_direction(doc.add_paragraph(p), source_lang)
    out = io.BytesIO()
    doc.save(out)
    out.seek(0)
    return out


def _write_text_with_marks(paragraph, text, edits, *, style_spans=None, palette=None):
    """Write ``text`` plus optional annotation spans and superscript marks."""
    from docx.shared import RGBColor
    from folith import docx_marks as _marks

    segments = _marks.render_segments_with_marks(text, edits, style_spans)
    if not segments:
        paragraph.add_run("")
        return
    active_palette = palette or _c.ANNOTATION_COLORS
    for chunk, atype, is_sup in segments:
        run = paragraph.add_run(chunk)
        _apply_run_fonts(run)
        if is_sup:
            run.font.superscript = True
        if atype is not None:
            run.font.color.rgb = RGBColor.from_string(
                str(active_palette.get(atype, _c.ANNOTATION_COLORS[atype])).lstrip("#"))
            if atype in ("rare", "domain"):
                run.bold = True
            elif atype == "hard":
                run.underline = True


def _pair_mark_edits(pair, segment_index, state, blocks_by_id, glossary, *, is_source=False):
    from folith import docx_marks as _marks

    marks, spans = _marks.pair_marks_and_spans(pair, segment_index, state)
    if not marks:
        return [], {"source_marks": 0, "inserted": 0, "deduplicated": 0}
    source = str(pair.get("source") or "")
    target = source if is_source else str(pair.get("target") or "")
    return _marks.plan_mark_edits(
        source, target, marks,
        is_source_column=is_source,
        source_spans=spans,
        blocks_by_id=blocks_by_id,
        glossary=glossary,
    )


def _export_glossary(state):
    if not isinstance(state, dict):
        return None
    frozen = state.get("glossary_frozen")
    if isinstance(frozen, dict) and isinstance(frozen.get("entries"), list):
        return frozen["entries"]
    return state.get("glossary") or None


def translations_to_word(pairs, target_lang=None, *, state=None):
    """纯译文 DOCX。传入 ``state`` 时把代码块/引文按原文插回段落之间（#875），并恢复 PDF 角标。"""
    from folith import docx_marks as _marks

    if state is not None:
        pairs = _verbatim.delivery_pairs(state) or list(pairs or [])
    blocks_by_id = _marks.document_blocks_by_id(state)
    glossary = _export_glossary(state)
    doc = Document()
    _apply_doc_fonts(doc)
    doc.add_heading(_labels(target_lang)["translation"], 0)
    seg_index = 0
    for pair in pairs or []:
        is_verbatim = bool((pair or {}).get("verbatim"))
        text = str((pair or {}).get("target") or "")
        paragraph = doc.add_paragraph()
        if is_verbatim:
            paragraph.add_run(text)
        else:
            edits, _ = _pair_mark_edits(pair, seg_index, state, blocks_by_id, glossary)
            if edits:
                _write_text_with_marks(paragraph, text, edits)
            else:
                paragraph.add_run(text)
            seg_index += 1
        _apply_paragraph_direction(paragraph, target_lang)
    out = io.BytesIO()
    doc.save(out)
    out.seek(0)
    return out


_DOCX_NATIVE_IMAGE_FORMATS = frozenset({"png", "jpg", "gif", "bmp", "tiff"})


def _docx_image_bytes(data):
    """Return bytes python-docx can embed, converting formats it cannot read.

    ``_docx_source`` converts through MuPDF; the same fallback applies to EPUB
    resources (for example WebP).  Pillow is used only when it is available
    (release builds bundle it).  ``None`` means "skip and report" - one bad
    picture must never block the whole delivery.
    """
    from folith.epub import _image_type

    kind = _image_type(data)
    if kind is None:
        return None
    extension = kind[0]
    if extension in _DOCX_NATIVE_IMAGE_FORMATS:
        return data
    try:
        if extension == "svg":
            with fitz.open(stream=data, filetype="svg") as document:
                pixmap = document[0].get_pixmap(matrix=fitz.Matrix(2, 2), alpha=False)
                return pixmap.tobytes("png")
        pixmap = fitz.Pixmap(data)
        if pixmap.colorspace and pixmap.colorspace.n > 3:
            pixmap = fitz.Pixmap(fitz.csRGB, pixmap)
        return pixmap.tobytes("png")
    except Exception:  # noqa: BLE001 - fall through to the optional Pillow path
        pass
    try:
        from PIL import Image
    except Exception:  # noqa: BLE001 - Pillow is an optional release-build fallback
        return None
    try:
        with Image.open(io.BytesIO(data)) as image:
            output = io.BytesIO()
            image.convert("RGB").save(output, "PNG")
            return output.getvalue()
    except Exception:  # noqa: BLE001 - a corrupt picture is skipped with a warning
        return None


def build_translation_docx(state, source, *, roundtrip: bool = False):
    """Rebuild translated DOCX in source order, retaining supported pictures.

    When roundtrip=True (or state["docx_roundtrip"] is True) and source is a DOCX,
    executes surgical round-trip writeback into the original package per Contract v1.
    """
    filename = str(state.get("filename") or "").lower()
    if (roundtrip or state.get("docx_roundtrip") or state.get("roundtrip")) and filename.endswith(".docx") and source:
        from folith.docx_roundtrip import build_roundtrip_docx
        return build_roundtrip_docx(state, source)

    """Rebuild translated DOCX in source order, retaining supported pictures."""
    from folith.epub import (
        EpubExportError, ImageOnlySourceError, _docx_source, _pdf_source,
        _join_targets, _translation_groups, load_epub_source_for_state,
    )
    from docx.shared import Emu
    from docx.enum.text import WD_ALIGN_PARAGRAPH

    filename = str(state.get("filename") or "").lower()
    pairs = state.get("pairs") or []
    is_epub = filename.endswith(".epub")
    stats: dict = {}
    report = {"image_count": 0, "image_reference_count": 0,
              "skipped_image_count": 0, "skipped_image_reasons": {}, "warnings": []}
    if not source or not filename.endswith((".pdf", ".docx", ".epub")):
        report["warnings"] = ["缺少原始文件，无法恢复图片。" if not source else
                              "此来源的译文 DOCX 为纯文字重建，不保留源文件图片。"]
        return translations_to_word(pairs, state.get("target_lang"), state=state), report
    try:
        if filename.endswith(".docx"):
            paragraphs, nodes, media, warnings, cover = _docx_source(
                source,
                preserve_line_breaks=bool(
                    (state.get("extraction_report") or {}).get("docx_preserve_line_breaks")
                ),
            )
        elif is_epub:
            paragraphs, nodes, media, warnings, cover = load_epub_source_for_state(
                state, source, stats=stats)
        else:
            paragraphs, nodes, media, warnings, cover = _pdf_source(source)
        body_reference_count = sum(node["kind"] == "image" for node in nodes)
        source_skipped = int(stats.get("skipped_image_count") or 0)
        source_reasons = {str(key): int(value) for key, value
                          in (stats.get("skipped_reasons") or {}).items()}
        rebrand = (lambda warning: warning) if is_epub else (
            lambda warning: warning.replace("EPUB", "译文 DOCX"))
        report.update(image_count=len(media), image_reference_count=body_reference_count,
                      skipped_image_count=source_skipped,
                      skipped_image_reasons=source_reasons,
                      warnings=[rebrand(warning) for warning in warnings])
        if not media:
            if is_epub:
                report["warnings"].append("源 EPUB 没有可保留的图片，按纯文字重建。")
            return translations_to_word(pairs, state.get("target_lang"), state=state), report
        groups, groups_by_ref = _translation_groups(state, paragraphs)
    except ImageOnlySourceError as exc:
        # 扫描件没有可关联的文本：退回纯文字重建（加图片之前的行为），不阻断交付。
        report.update(image_count=0, warnings=[
            str(exc).replace("EPUB", "译文 DOCX") + " 已改为纯文字重建，不保留图片。"])
        return translations_to_word(pairs, state.get("target_lang"), state=state), report
    except EpubExportError as exc:
        message = str(exc)
        if is_epub:
            # An EPUB task whose source paragraph association cannot be bound
            # (for example a legacy structure edit without source refs) used
            # to deliver a plain-text DOCX before image support.  Keep that
            # deliverable instead of turning the missing association into a
            # hard failure; the report says exactly what was not kept.  The
            # source warnings still describe what could have been preserved,
            # so drop their image-retention claims before adding the fallback.
            report["warnings"] = [
                warning for warning in report["warnings"]
                if "图片按原阅读顺序保留" not in warning
                and "图片内部文字保持原样" not in warning]
            report["warnings"].append(
                message + " 已改为纯文字重建，不保留图片。")
            report.update(image_count=0, image_reference_count=0)
            return translations_to_word(pairs, state.get("target_lang"), state=state), report
        if "来源不一致" not in message:
            raise RuntimeError(message.replace("EPUB", "译文 DOCX")) from exc
        # After re-reading failed pages the source paragraph mapping can no
        # longer be matched to the original file.  Keep the translation
        # deliverable: rebuild a text-only DOCX and report the missing images
        # instead of blocking the whole delivery.  A missing association is a
        # different, structural defect and still fails explicitly.
        report["warnings"].append(
            message.replace("EPUB", "译文 DOCX")
            + " 已改为纯文字重建，不保留图片。")
        report.update(image_count=0, image_reference_count=0)
        return translations_to_word(pairs, state.get("target_lang"), state=state), report
    except Exception as exc:
        raise RuntimeError(f"译文 DOCX 无法读取源文件：{exc}") from exc

    from folith import docx_marks as _marks

    blocks_by_id = _marks.document_blocks_by_id(state)
    glossary = _export_glossary(state)
    mark_totals = {"source_marks": 0, "inserted": 0, "deduplicated": 0}
    doc = Document()
    _apply_doc_fonts(doc)
    doc.add_heading(_labels(state.get("target_lang"))["translation"], 0)
    section = doc.sections[0]
    max_width = section.page_width - section.left_margin - section.right_margin
    max_height = section.page_height - section.top_margin - section.bottom_margin
    # Leave space for the picture paragraph's line box and spacing.
    max_height -= Emu(360000)
    emitted = set()
    inserted_images = 0
    skipped_pictures = 0
    if cover:
        nodes = [{"kind": "image", "name": cover}] + nodes
    for node in nodes:
        if node["kind"] == "text":
            for index in groups_by_ref.get(node["ref"], []):
                if index in emitted:
                    continue
                emitted.add(index)
                group = groups[index]
                targets = group["targets"]
                target = _join_targets(targets)
                pair_indices = group.get("pair_indices") or []
                group_chunks = []
                has_marks = False
                for pos, raw_target in enumerate(targets):
                    seg_text = str(raw_target or "").strip()
                    if not seg_text:
                        continue
                    p_idx = pair_indices[pos] if pos < len(pair_indices) else None
                    pair = pairs[p_idx] if (p_idx is not None and 0 <= p_idx < len(pairs)) else None
                    if pair is not None:
                        edits, st = _pair_mark_edits(pair, p_idx, state, blocks_by_id, glossary)
                        for key in mark_totals:
                            mark_totals[key] += st[key]
                        if edits:
                            has_marks = True
                            # Map edits computed on raw_target to stripped seg_text bounds.
                            lead = len(str(raw_target or "")) - len(str(raw_target or "").lstrip())
                            clipped = [
                                (max(0, min(s - lead, len(seg_text))),
                                 max(0, min(e - lead, len(seg_text))),
                                 label)
                                for s, e, label in edits
                            ]
                            group_chunks.append((seg_text, clipped))
                            continue
                    group_chunks.append((seg_text, []))
                if not has_marks:
                    paragraph = (doc.add_heading(target, level=1)
                                 if target and node["role"] == "heading"
                                 else doc.add_paragraph(target))
                else:
                    paragraph = (doc.add_heading("", level=1)
                                 if target and node["role"] == "heading"
                                 else doc.add_paragraph())
                    # Replicate _join_targets separators while keeping each segment's marks pinned.
                    prev_text = ""
                    for seg_text, seg_edits in group_chunks:
                        if prev_text:
                            joiner = _join_targets([prev_text, seg_text])
                            prefix_len = len(prev_text)
                            sep = joiner[prefix_len:len(joiner) - len(seg_text)]
                            if sep:
                                sep_run = paragraph.add_run(sep)
                                _apply_run_fonts(sep_run)
                        _write_text_with_marks(paragraph, seg_text, seg_edits)
                        prev_text = seg_text
                _apply_paragraph_direction(paragraph, state.get("target_lang"))
        elif node["kind"] == "verbatim":
            # #875: literal source block, line breaks preserved by Run.text.
            paragraph = doc.add_paragraph(node["text"])
            _apply_paragraph_direction(paragraph, state.get("source_lang"))
        elif node["kind"] == "image":
            picture_data = _docx_image_bytes(media[node["name"]][0])
            if picture_data is None:
                skipped_pictures += 1
                continue
            paragraph = doc.add_paragraph()
            paragraph.paragraph_format.first_line_indent = 0
            paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
            try:
                picture = paragraph.add_run().add_picture(io.BytesIO(picture_data))
            except Exception:  # noqa: BLE001 - one bad picture must not block delivery
                element = paragraph._element
                element.getparent().remove(element)
                skipped_pictures += 1
                continue
            scale = min(1, max_width / picture.width, max_height / picture.height)
            picture.width = Emu(round(picture.width * scale))
            picture.height = Emu(round(picture.height * scale))
            inserted_images += 1
        elif node["kind"] == "caption":
            paragraph = doc.add_paragraph(node["text"], style="Caption")
            _apply_paragraph_direction(paragraph, state.get("source_lang"))
    if len(emitted) != len(groups):
        raise RuntimeError("译文 DOCX 有译文无法定位到原文，已停止导出以避免遗漏。")
    if skipped_pictures:
        warnings.append(f"译文 DOCX 有 {skipped_pictures} 张图片格式不受支持，已跳过。")
    report["placement"] = (
        "图片位于原文段落边界（独立图片块在前后段落之间，段内图片在该完整段落之后）；"
        "跨图片合并的译文整体位于图片之前。" if is_epub else
        "图片位于对应完整段落之后；跨图片合并的译文整体位于图片之前。")
    if filename.endswith(".pdf"):
        notes = ["图片内部文字保持原样，PDF 图注保留原文。"]
    elif is_epub:
        # The EPUB source warnings already state the rebuilt layout and that
        # image text stays as-is.
        notes = []
    else:
        notes = ["图片内部文字保持原样。"]
    if not is_epub:
        notes.append("文档重新排版，不保留原页码和坐标。")
    rebrand = (lambda warning: warning) if is_epub else (
        lambda warning: warning.replace("EPUB", "译文 DOCX"))
    report["warnings"] = list(dict.fromkeys(
        [rebrand(warning) for warning in warnings] + notes))
    report["image_count"] = inserted_images
    report["source_image_count"] = len(media)
    report["has_cover"] = bool(cover)
    report["skipped_image_count"] = source_skipped + skipped_pictures
    if skipped_pictures:
        report["skipped_image_reasons"] = {
            **source_reasons, "unsupported_format": skipped_pictures}
    if mark_totals["source_marks"]:
        report["marks"] = mark_totals
    out = io.BytesIO()
    doc.save(out)
    out.seek(0)
    return out, report


def translations_to_pdf(pairs, target_lang=None, *, state=None):
    """Render a paginated, Unicode-aware translation PDF with PyMuPDF Story."""
    # Full-width paragraphs, not one-row tables: MuPDF does not split a table
    # row across pages, so a paragraph taller than the page used to be cut off
    # (about 37% of a six-page paragraph was lost). ``width: 100%`` keeps the
    # start-edge alignment that the table cell previously provided.
    from folith import docx_marks as marks

    blocks = marks.document_blocks_by_id(state)
    glossary = _export_glossary(state)
    rows = []
    index = 0
    for pair in pairs or []:
        pair = pair if isinstance(pair, dict) else {}
        text = str(pair.get("target") or "")
        if pair.get("verbatim"):
            rows.append(f'<pre class="verbatim">{html_escape(text or pair.get("source") or "")}</pre>')
            continue
        edits, _ = _pair_mark_edits(pair, index, state, blocks, glossary)
        index += 1
        rendered = html_escape(text)
        if edits:
            rendered = "".join(
                f"<sup>{html_escape(chunk)}</sup>" if raised else html_escape(chunk)
                for chunk, _, raised in marks.render_segments_with_marks(text, edits))
        rows.append(f'<p class="entry" dir="{text_direction(text, target_lang)}" '
                    f'style="text-align: start">{rendered}</p>')
    paragraphs = "".join(rows)
    html = f'<article><h1>{_labels(target_lang)["translation"]}</h1>{paragraphs}</article>'
    css = (
        "@page { size: A4; } "
        "body { font-family: sans-serif; font-size: 11pt; line-height: 1.65; "
        "color: #1f2937; } h1 { font-size: 20pt; margin: 0 0 20pt; "
        "color: #111827; } p.entry { width: 100%; margin: 0 0 10pt; } "
        "pre.verbatim { white-space: pre-wrap; font-family: monospace; "
        "font-size: 9.5pt; line-height: 1.4; margin: 0 0 10pt; }"
    )
    story = fitz.Story(html=html, user_css=css, em=11)
    page_rect = fitz.paper_rect("a4")
    content_rect = fitz.Rect(54, 54, page_rect.width - 54, page_rect.height - 54)

    def rectfn(_rect_num, _filled):
        return page_rect, content_rect, None

    pdf = story.write_with_links(rectfn)
    for number, page in enumerate(pdf, start=1):
        page.insert_text(
            (page_rect.width / 2 - 4, page_rect.height - 25), str(number),
            fontsize=9, fontname="helv", color=(0.45, 0.48, 0.52))
    data = pdf.tobytes(garbage=4, deflate=True)
    pdf.close()
    return data


def glossary_to_excel(entries, fallback=None):
    normalized = _c.normalize_glossary(entries or [])
    if normalized:
        rows = [{
            "Source": entry.get("source") or "",
            "Target": entry.get("preferred") or entry.get("target") or "",
            "Status": entry.get("status") or "",
            "Domain": entry.get("domain") or "",
            "Note": entry.get("note") or "",
        } for entry in normalized]
        frame = pd.DataFrame(rows)
    else:
        frame = pd.DataFrame(list((fallback or {}).items()),
                             columns=["Source", "Target"])
    output = io.BytesIO()
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        frame.to_excel(writer, index=False)
    output.seek(0)
    return output


def _is_latin_word_char(ch):
    if not ch:
        return False
    if ch.isascii() and (ch.isalnum() or ch == "_"):
        return True
    return "\u00C0" <= ch <= "\u024F"


def _expand_span_end(text, start, end, last_is_latin):
    if last_is_latin:
        while end < len(text) and _is_latin_word_char(text[end]):
            end += 1
    return start, end


def _find_span(text, needle):
    """宽容定位子串：统一引号/破折号/省略号、折叠空白后查找，返回 (start, end) 或 None。
    对于西文字词，确保不从词中截断，且若命中词首则完整包含整个单词（如 Egypt 命中 Egyptian MiGs 时标全 Egyptian）。
    """
    if not needle or not text:
        return None

    first_is_latin = _is_latin_word_char(needle[0])
    last_is_latin = _is_latin_word_char(needle[-1])

    # 1. 直接子串查找（首字符为西文字母时，确保位于词首边界，避免在 smart 中误中 art）
    if first_is_latin:
        curr = 0
        while True:
            pos = text.find(needle, curr)
            if pos < 0:
                break
            if pos == 0 or not _is_latin_word_char(text[pos - 1]):
                return _expand_span_end(text, pos, pos + len(needle), last_is_latin)
            curr = pos + 1
    else:
        pos = text.find(needle)
        if pos >= 0:
            return _expand_span_end(text, pos, pos + len(needle), last_is_latin)

    # 2. 宽容归一化查找（引号、破折号、省略号统一及空白折叠）
    mapping = []
    norm_chars = []
    for orig_idx, ch in enumerate(text):
        ch2 = ch.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
        ch2 = ch2.replace("–", "-").replace("—", "-").replace("…", "...")
        if ch2.isspace():
            if norm_chars and norm_chars[-1] != " ":
                norm_chars.append(" ")
                mapping.append(None)
            continue
        norm_chars.append(ch2)
        mapping.append(orig_idx)
    norm_text = "".join(norm_chars)
    needle2 = needle.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    needle2 = needle2.replace("–", "-").replace("—", "-").replace("…", "...")
    needle2 = re.sub(r"\s+", " ", needle2).strip()

    curr = 0
    pos = -1
    while True:
        pos = norm_text.find(needle2, curr)
        if pos < 0:
            break
        if first_is_latin and pos > 0 and _is_latin_word_char(norm_text[pos - 1]):
            curr = pos + 1
            continue
        break

    if pos < 0:
        return None

    start = None
    for i in range(pos, len(mapping)):
        if mapping[i] is not None:
            start = mapping[i]
            break
    end = None
    for i in range(min(pos + len(needle2), len(mapping)) - 1, -1, -1):
        if mapping[i] is not None:
            end = mapping[i] + 1
            break
    if start is None or end is None:
        return None
    return _expand_span_end(text, start, end, last_is_latin)


def _colored_cell(cell, text, spans, colors=None, edits=None):
    """把一个单元格按 spans（(start,end,type) 已排序不重叠）拆成带色 run，并可嵌入上标角标。"""
    if edits:
        _write_text_with_marks(
            cell.paragraphs[0], text, edits, style_spans=spans, palette=colors)
        return
    from docx.shared import RGBColor
    palette = colors or _c.ANNOTATION_COLORS
    cursor = 0
    first = True
    for start, end, atype in spans:
        if start > cursor:
            run = cell.paragraphs[0].add_run(text[cursor:start])
            _apply_run_fonts(run)
        run = cell.paragraphs[0].add_run(text[start:end])
        _apply_run_fonts(run)
        run.font.color.rgb = RGBColor.from_string(
            str(palette.get(atype, _c.ANNOTATION_COLORS[atype])).lstrip("#"))
        if atype in ("rare", "domain"):
            run.bold = True
        elif atype == "hard":
            run.underline = True
        cursor = end
        first = False
    if cursor < len(text):
        run = cell.paragraphs[0].add_run(text[cursor:])
        _apply_run_fonts(run)
    if first and not text:
        cell.paragraphs[0].add_run("")


def pairs_to_word(pairs, annotations=None, colors=None, *, source_lang=None, target_lang=None, state=None):
    """双语对照表 -> Word 表格。

    annotations: {seg: [{"type": "rare|domain|hard", "src_span": [s,e]|None,
                         "tgt_span": [s,e]|None, "note": str}]}
    colors: {"rare"|"domain"|"hard": "RRGGBB"}，可自定义三类标注颜色。
    state: 可选任务状态，用于在 pair 未内嵌 ``marks`` 时回退读取 ``segment_source_marks``。
    """
    from folith import docx_marks as _marks

    palette = dict(_c.ANNOTATION_COLORS)
    if colors:
        palette.update({k: str(v).lstrip("#") for k, v in colors.items()})
    blocks_by_id = _marks.document_blocks_by_id(state)
    glossary = _export_glossary(state)
    doc = Document()
    _apply_doc_fonts(doc)
    table = doc.add_table(rows=1, cols=2)
    table.style = 'Table Grid'
    words = _labels(target_lang)
    table.rows[0].cells[0].text = words["source"]
    table.rows[0].cells[1].text = words["target"]
    annot = _c._clean_annotations(
        _verbatim.shift_annotations(annotations, pairs), pairs) if annotations else {}
    seg_index = 0
    for i, pair in enumerate(pairs):
        row = table.add_row().cells
        seg_annot = annot.get(i) or []
        src_text = str(pair.get('source') or '')
        tgt_text = str(pair.get('target') or '')
        src_spans = _c._compose_spans(
            [(it["src_span"][0], it["src_span"][1], it["type"])
             for it in seg_annot if it.get("src_span")], len(src_text))
        tgt_spans = _c._compose_spans(
            [(it["tgt_span"][0], it["tgt_span"][1], it["type"])
             for it in seg_annot if it.get("tgt_span")], len(tgt_text))
        if (pair or {}).get("verbatim"):
            src_edits = tgt_edits = []
        else:
            src_edits, _ = _pair_mark_edits(
                pair, seg_index, state, blocks_by_id, glossary, is_source=True)
            tgt_edits, _ = _pair_mark_edits(
                pair, seg_index, state, blocks_by_id, glossary, is_source=False)
            seg_index += 1
        _colored_cell(row[0], src_text, src_spans, palette, edits=src_edits)
        _colored_cell(row[1], tgt_text, tgt_spans, palette, edits=tgt_edits)
        for paragraph in row[0].paragraphs:
            _apply_paragraph_direction(paragraph, source_lang)
        for paragraph in row[1].paragraphs:
            _apply_paragraph_direction(paragraph, target_lang)
    # 图例（放表格后，避免挤占首行）
    p_legend = doc.add_paragraph()
    legend_parts = [
        f"{words[k]}（#{palette.get(k, _c.ANNOTATION_COLORS[k])}）"
        if language_key(target_lang) in ("zh", "ja") else
        f"{words[k]} (#{palette.get(k, _c.ANNOTATION_COLORS[k])})"
        for k in ("rare", "domain", "hard")]
    run = p_legend.add_run(
        words["legend"] + words["joiner"].join(legend_parts) + words["end"])
    _apply_run_fonts(run)
    out = io.BytesIO()
    doc.save(out)
    out.seek(0)
    return out


def _add_formatted_runs(paragraph, text):
    parts = text.split('**')
    for i, part in enumerate(parts):
        run = paragraph.add_run(part)
        _apply_run_fonts(run)
        if i % 2 != 0:
            run.bold = True


def _markdown_table_row(line):
    value = str(line or "").strip()
    if value.startswith("|"):
        value = value[1:]
    if value.endswith("|"):
        value = value[:-1]
    return [cell.strip() for cell in value.split("|")]


def _add_markdown_table(doc, rows):
    columns = max(len(row) for row in rows)
    table = doc.add_table(rows=1, cols=columns)
    table.style = "Table Grid"
    for row_index, values in enumerate(rows):
        cells = table.rows[0].cells if row_index == 0 else table.add_row().cells
        for col_index in range(columns):
            cell = cells[col_index]
            cell.text = ""
            paragraph = cell.paragraphs[0]
            paragraph.paragraph_format.line_spacing = 1.35
            paragraph.paragraph_format.space_after = 0
            paragraph.paragraph_format.first_line_indent = None
            run = paragraph.add_run(values[col_index] if col_index < len(values) else "")
            _apply_run_fonts(run)
            if row_index == 0:
                run.bold = True
    return table


def markdown_to_word(md_text, theory):
    doc = Document()
    _apply_doc_fonts(doc)
    md_text = re.sub(r'```markdown|```', '', md_text).strip()
    md_text = re.sub(r'<!--.*?-->', '', md_text, flags=re.DOTALL)
    quote_labels = {
        "SYNTHETIC_SOURCE": "真实源文",
        "SIMULATED": "模拟初译",
        "OPTIMIZED": "优化译文",
    }
    quote_labels.update({"SOURCE": "原文", "INITIAL": "初译", "TARGET": "终译"})
    md_text = re.sub(
        r'(?m)^>\s*\[(SYNTHETIC_SOURCE|SIMULATED|OPTIMIZED|SOURCE|INITIAL|TARGET)\s+'
        r'(?:SC-\d{4,}|seg-[A-Za-z0-9_-]+)\]:\s*',
        lambda match: f"> {quote_labels[match.group(1)]}：", md_text)
    lines = md_text.splitlines()
    while lines and not lines[0].strip():
        lines.pop(0)
    if lines and re.match(r"^#\s+翻译实践报告", lines[0], re.IGNORECASE):
        lines.pop(0)
    deduped = []
    for line in lines:
        heading = re.match(r"^(#{1,6})\s+(.+?)\s*$", line.strip())
        if heading:
            title = re.sub(r"\s+#+\s*$", "", heading.group(2)).strip()
            previous = next((value for value in reversed(deduped) if value.strip()), "")
            previous_heading = re.match(r"^#{1,6}\s+(.+?)\s*$", previous.strip())
            if previous_heading:
                previous_title = re.sub(r"\s+#+\s*$", "", previous_heading.group(1)).strip()
                if re.sub(r"^\d+(?:\.\d+)*[.、．]?\s*", "", title).casefold() == \
                        re.sub(r"^\d+(?:\.\d+)*[.、．]?\s*", "", previous_title).casefold():
                    continue
        deduped.append(line)
    title = doc.add_heading(f'翻译实践报告：基于{theory}', 0)
    title.alignment = 1
    index = 0
    while index < len(deduped):
        line = deduped[index].strip()
        if ("|" in line and index + 1 < len(deduped)
                and _c._is_markdown_table_separator(deduped[index + 1])):
            rows = [_markdown_table_row(line)]
            index += 2
            while index < len(deduped) and "|" in deduped[index] and deduped[index].strip():
                rows.append(_markdown_table_row(deduped[index]))
                index += 1
            _add_markdown_table(doc, rows)
            continue
        line = line.strip()
        if not line:
            index += 1
            continue
        heading = re.match(r"^(#{1,6})\s+(.+?)\s*$", line)
        if heading:
            heading_level = max(1, min(4, len(heading.group(1)) - 1))
            doc.add_heading(heading.group(2).strip(), level=heading_level)
        elif line.startswith(('- ', '* ')):
            p = doc.add_paragraph(style='List Bullet')
            _add_formatted_runs(p, line[2:])
        elif line.startswith('> '):
            p = doc.add_paragraph(style='Intense Quote')
            _add_formatted_runs(p, line[2:])
        else:
            p = doc.add_paragraph()
            _add_formatted_runs(p, line)
        index += 1
    doc_io = io.BytesIO()
    doc.save(doc_io)
    doc_io.seek(0)
    return doc_io


def append_epub_delivery_assets(
    bundle: dict,
    skipped_assets: dict,
    config: dict,
    state: dict,
    source: bytes | None,
    *,
    job_id: str = "",
    renderer_notes: list | None = None,
) -> None:
    """Append requested plain and/or bilingual EPUB outputs to a delivery bundle."""
    import json
    from folith import delivery_notes as _delivery_notes
    from folith.epub import (
        EpubExportError,
        build_bilingual_epub,
        build_translation_epub,
    )

    targets = (
        ("deliver_epub", "translation.epub", "epub_export_report.json", build_translation_epub),
        ("deliver_bilingual_epub", "bilingual.epub", "bilingual_epub_export_report.json", build_bilingual_epub),
    )
    reported_inferred = False
    for flag, epub_name, report_name, builder in targets:
        if not config.get(flag):
            continue
        try:
            epub_bytes, epub_report = builder(state, source, job_id=job_id)
        except EpubExportError as exc:
            # The source map can change after a failed-page re-read;
            # skip the reflow EPUB with a manifest note rather than
            # blocking the translated DOCX and the rest of the bundle.
            skipped_assets[epub_name] = str(exc)
        else:
            bundle[epub_name] = epub_bytes
            bundle[report_name] = (
                json.dumps(epub_report, ensure_ascii=False, indent=2) + "\n"
            ).encode("utf-8")
            inferred = int(epub_report.get("inline_link_inferred_count") or 0)
            if renderer_notes is not None and inferred > 0 and not reported_inferred:
                renderer_notes.append(_delivery_notes.note(
                    _delivery_notes.EPUB_INFERRED_LINKS,
                    count=inferred,
                ))
                reported_inferred = True
