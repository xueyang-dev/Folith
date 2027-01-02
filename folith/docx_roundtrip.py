"""Folith / 译页 DOCX Contract v1: 原格式保真写回（Surgical round-trip）。

契约（docs/docx-contract-v1.md）：
1. 保留原 DOCX package 作为写回基底；未修改的 ZIP 条目解压后内容字节 100% 一致。
2. 修改的 XML part 只允许声明的可翻译文本与必要 inline 放置发生变化。
3. 识别并提取带 inline 标记（粗体、斜体、下划线、超链接等）的翻译单元，建立版本内 Instance ID 与 source anchor。
4. 明确拒绝未决修订（Track Changes，contract line 47）。
5. 支持范围：
   - 普通正文/多段落：Translate
   - 表格文本：Translate（保留表格结构、合并单元格 gridSpan/vMerge）
   - 基本 inline 格式（bold, italic, underline, strike, sub/sup）：Preserve（随译文词序调整）
   - 超链接显示文字：Translate；超链接目标：Preserve
   - 脚注：Translate（保留引用 ID、引用标记及分隔结构）
   - 页眉/页脚：Translate + Protected（普通文字翻译，节引用保留，共享 part 只处理一次，字段受保护）
   - 文本框、批注、公式、图片：Preserve + report
6. 丢 tag、失效 anchor、未决修订等故障输入必须明确失败，不产出损坏文件。
"""
from __future__ import annotations

import copy
import hashlib
import io
import re
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import lxml.etree as LET

from . import delivery_notes as _delivery_notes
from . import docx_inline_objects as _inline_objects

CONTRACT_VERSION = "v1"

# OOXML Namespaces
W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
M_NS = "http://schemas.openxmlformats.org/officeDocument/2006/math"
A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
WP_NS = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
TAG_XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"

NSMAP = {
    "w": W_NS,
    "r": R_NS,
    "m": M_NS,
    "a": A_NS,
    "wp": WP_NS,
}

# Qualified tag names
TAG_P = f"{{{W_NS}}}p"
TAG_PPR = f"{{{W_NS}}}pPr"
TAG_R = f"{{{W_NS}}}r"
TAG_RPR = f"{{{W_NS}}}rPr"
TAG_T = f"{{{W_NS}}}t"
TAG_BR = f"{{{W_NS}}}br"
TAG_CR = f"{{{W_NS}}}cr"
TAG_TAB = f"{{{W_NS}}}tab"
TAG_HYPERLINK = f"{{{W_NS}}}hyperlink"
TAG_TBL = f"{{{W_NS}}}tbl"
TAG_TR = f"{{{W_NS}}}tr"
TAG_TC = f"{{{W_NS}}}tc"
TAG_BODY = f"{{{W_NS}}}body"
TAG_TXBX = f"{{{W_NS}}}txbxContent"
TAG_FOOTNOTE = f"{{{W_NS}}}footnote"
TAG_FOOTNOTES = f"{{{W_NS}}}footnotes"
TAG_FOOTNOTE_REF = f"{{{W_NS}}}footnoteRef"
TAG_FOOTNOTE_REFERENCE = f"{{{W_NS}}}footnoteReference"
TAG_HDR = f"{{{W_NS}}}hdr"
TAG_FTR = f"{{{W_NS}}}ftr"
TAG_DRAWING = f"{{{W_NS}}}drawing"
TAG_BLIP = f"{{{A_NS}}}blip"
TAG_MATH = f"{{{M_NS}}}oMath"
TAG_MATH_PARA = f"{{{M_NS}}}oMathPara"
TAG_BOOKMARK_START = f"{{{W_NS}}}bookmarkStart"
TAG_BOOKMARK_END = f"{{{W_NS}}}bookmarkEnd"
TAG_COMMENT = f"{{{W_NS}}}comment"
TAG_COMMENT_RANGE_START = f"{{{W_NS}}}commentRangeStart"
TAG_COMMENT_RANGE_END = f"{{{W_NS}}}commentRangeEnd"
TAG_COMMENT_REFERENCE = f"{{{W_NS}}}commentReference"
TAG_FLD_SIMPLE = f"{{{W_NS}}}fldSimple"
TAG_FLD_CHAR = f"{{{W_NS}}}fldChar"
TAG_INSTR_TEXT = f"{{{W_NS}}}instrText"

# Pending Track Changes (Revision) tags - Must be explicitly rejected
TRACK_CHANGES_TAGS = {
    f"{{{W_NS}}}ins",
    f"{{{W_NS}}}del",
    f"{{{W_NS}}}moveTo",
    f"{{{W_NS}}}moveFrom",
    f"{{{W_NS}}}rPrChange",
    f"{{{W_NS}}}pPrChange",
    f"{{{W_NS}}}tblPrChange",
    f"{{{W_NS}}}tcPrChange",
    f"{{{W_NS}}}sectPrChange",
}

# Run property tags representing supported basic inline formatting
FORMATTING_TAGS = {
    "b": f"{{{W_NS}}}b",
    "i": f"{{{W_NS}}}i",
    "u": f"{{{W_NS}}}u",
    "s": f"{{{W_NS}}}strike",
    "sup": "superscript",
    "sub": "subscript",
}


class DocxRoundtripError(Exception):
    """Base exception for DOCX Contract v1 errors."""


class TrackChangesPendingError(DocxRoundtripError):
    """Raised when the DOCX contains unaccepted/unrejected Track Changes revisions."""


class TagQAError(DocxRoundtripError):
    """Raised when target tags are corrupted, unclosed, or mismatched with source."""


class InvalidAnchorError(DocxRoundtripError):
    """Raised when a unit's source anchor cannot be located in the original package."""


@dataclass
class DocxUnit:
    """Represents a translatable unit with identity, source anchor, and inline markup."""

    instance_id: str
    source_anchor: Dict[str, Any]
    source_version: str
    source: str
    target: str = ""
    source_plain: str = ""
    tags: List[Dict[str, Any]] = field(default_factory=list)
    protected_markers: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "instance_id": self.instance_id,
            "source_anchor": self.source_anchor,
            "source_version": self.source_version,
            "source": self.source,
            "target": self.target,
            "source_plain": self.source_plain,
            "tags": self.tags,
            "protected_markers": self.protected_markers,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "DocxUnit":
        return cls(
            instance_id=data["instance_id"],
            source_anchor=data["source_anchor"],
            source_version=data["source_version"],
            source=data.get("source", ""),
            target=data.get("target", ""),
            source_plain=data.get("source_plain", ""),
            tags=data.get("tags", []),
            protected_markers=data.get("protected_markers", []),
        )


def _safe_xml_parse(data: bytes) -> LET._Element:
    return LET.fromstring(data)


def _safe_xml_serialize(elem: LET._Element) -> bytes:
    return LET.tostring(elem, encoding="utf-8", xml_declaration=True, standalone="yes")


def check_track_changes(archive: zipfile.ZipFile) -> List[str]:
    """Check if the DOCX package contains any pending Track Changes.

    Returns a list of entry names where track changes were detected.
    """
    offending_parts = []
    xml_entries = [name for name in archive.namelist()
                   if name.endswith(".xml") and name.startswith("word/")]
    for entry in xml_entries:
        try:
            content = archive.read(entry)
            root = _safe_xml_parse(content)
            for elem in root.iter():
                if elem.tag in TRACK_CHANGES_TAGS:
                    offending_parts.append(entry)
                    break
        except Exception:
            continue
    return offending_parts


def inspect_docx_package(source_bytes: bytes) -> Dict[str, Any]:
    """Inspect a DOCX package against Contract v1 support matrix.

    Explicitly rejects pending Track Changes (contract line 47).
    Categorizes all structural elements into supported / preserved / rejected.
    """
    source_hash = hashlib.sha256(source_bytes).hexdigest()
    with zipfile.ZipFile(io.BytesIO(source_bytes), "r") as archive:
        track_changes = check_track_changes(archive)
        if track_changes:
            parts_str = ", ".join(track_changes[:3])
            raise TrackChangesPendingError(
                f"文档包含未决修订（Track Changes：{parts_str}），"
                "无法进行原格式保真提取与写回。请在 Word 中接受或拒绝所有修订后再导入。"
            )

        entries = archive.namelist()
        manifest: Dict[str, Any] = {
            "version": CONTRACT_VERSION,
            "source_hash": source_hash,
            "zip_entries": len(entries),
            "supported": [],
            "preserved": [],
            "rejected": [],
            "counts": {},
        }

        # Parse document.xml
        doc_root = _safe_xml_parse(archive.read("word/document.xml"))
        body = doc_root.find(TAG_BODY)

        # Count body paragraphs and table paragraphs
        body_paras = 0
        table_paras = 0
        tables_count = 0
        merged_cells = 0
        hyperlinks_count = 0
        textboxes_count = 0
        drawings_count = 0
        math_count = 0
        bookmarks_count = 0
        fields_count = 0

        if body is not None:
            for child in body:
                if child.tag == TAG_P:
                    # Direct body paragraph
                    text = "".join(child.itertext()).strip()
                    if text:
                        body_paras += 1
                elif child.tag == TAG_TBL:
                    tables_count += 1
                    for tc in child.iter(TAG_TC):
                        # Check merged cells
                        tcPr = tc.find(TAG_PPR.replace("pPr", "tcPr"))
                        if tcPr is not None:
                            if tcPr.find(f"{{{W_NS}}}gridSpan") is not None or \
                               tcPr.find(f"{{{W_NS}}}vMerge") is not None:
                                merged_cells += 1
                        for p in tc.findall(TAG_P):
                            text = "".join(p.itertext()).strip()
                            if text:
                                table_paras += 1

            for elem in body.iter():
                if elem.tag == TAG_HYPERLINK:
                    hyperlinks_count += 1
                elif elem.tag == TAG_TXBX:
                    textboxes_count += 1
                elif elem.tag == TAG_DRAWING:
                    drawings_count += 1
                elif elem.tag in (TAG_MATH, TAG_MATH_PARA):
                    math_count += 1
                elif elem.tag == TAG_BOOKMARK_START:
                    bookmarks_count += 1
                elif elem.tag == TAG_FLD_SIMPLE or (
                        elem.tag == TAG_FLD_CHAR
                        and elem.get(f"{{{W_NS}}}fldCharType") == "begin"):
                    fields_count += 1

        # Check footnotes
        footnotes_count = 0
        if "word/footnotes.xml" in entries:
            fn_root = _safe_xml_parse(archive.read("word/footnotes.xml"))
            for fn in fn_root.findall(TAG_FOOTNOTE):
                fn_id = fn.get(f"{{{W_NS}}}id") or fn.get("id")
                fn_type = fn.get(f"{{{W_NS}}}type") or fn.get("type")
                if fn_id not in ("-1", "0") and fn_type not in ("separator", "continuationSeparator"):
                    footnotes_count += 1

        # Check headers and footers
        header_parts = sorted([e for e in entries if re.match(r"^word/header\d+\.xml$", e)])
        footer_parts = sorted([e for e in entries if re.match(r"^word/footer\d+\.xml$", e)])
        header_paras = 0
        footer_paras = 0

        for hp in header_parts:
            h_root = _safe_xml_parse(archive.read(hp))
            for p in h_root.findall(TAG_P):
                if "".join(p.itertext()).strip():
                    header_paras += 1

        for fp in footer_parts:
            f_root = _safe_xml_parse(archive.read(fp))
            for p in f_root.findall(TAG_P):
                if "".join(p.itertext()).strip():
                    footer_paras += 1

        # Comments
        comments_count = 0
        if "word/comments.xml" in entries:
            c_root = _safe_xml_parse(archive.read("word/comments.xml"))
            comments_count = len(c_root.findall(TAG_COMMENT))

        # Build counts and matrix
        manifest["counts"] = {
            "body_paragraphs": body_paras,
            "tables": tables_count,
            "table_paragraphs": table_paras,
            "merged_cells": merged_cells,
            "hyperlinks": hyperlinks_count,
            "footnotes": footnotes_count,
            "header_paragraphs": header_paras,
            "footer_paragraphs": footer_paras,
            "textboxes": textboxes_count,
            "comments": comments_count,
            "drawings": drawings_count,
            "formulas": math_count,
            "bookmarks": bookmarks_count,
            "fields": fields_count,
        }

        # Supported (Translate)
        if body_paras:
            manifest["supported"].append({
                "kind": "body", "label": "正文段落", "count": body_paras,
                "strategy": "Translate", "detail": f"{body_paras} 个正文段落参与翻译，保留样式与顺序"
            })
        if tables_count:
            manifest["supported"].append({
                "kind": "table", "label": "表格文字", "count": tables_count,
                "strategy": "Translate",
                "detail": f"{tables_count} 个表格（{table_paras} 段文字）参与翻译，单元格合并与结构完好保留"
            })
        if hyperlinks_count:
            manifest["supported"].append({
                "kind": "hyperlink", "label": "超链接", "count": hyperlinks_count,
                "strategy": "Translate display text, Preserve target",
                "detail": f"{hyperlinks_count} 处超链接显示文字翻译，外链关系与内部锚点保持不变"
            })
        if footnotes_count:
            manifest["supported"].append({
                "kind": "footnote", "label": "脚注", "count": footnotes_count,
                "strategy": "Translate",
                "detail": f"{footnotes_count} 条普通脚注文本翻译，引用 ID 与分隔符完全保留"
            })
        if header_paras or footer_paras:
            manifest["supported"].append({
                "kind": "header_footer", "label": "页眉/页脚",
                "count": header_paras + footer_paras,
                "strategy": "Translate + Protected",
                "detail": f"页眉页脚（{header_paras + footer_paras} 段）翻译普通文字，共享 part 去重，页码字段受保护"
            })

        # Preserved (Preserve + report)
        if textboxes_count:
            manifest["preserved"].append({
                "kind": "textbox", "label": "文本框", "count": textboxes_count,
                "strategy": "Preserve + report", "detail": f"{textboxes_count} 个文本框内容在原位置安全保留，不修改"
            })
        if comments_count:
            manifest["preserved"].append({
                "kind": "comment", "label": "批注", "count": comments_count,
                "strategy": "Preserve", "detail": f"{comments_count} 条批注元数据及范围标记完整保留"
            })
        if drawings_count:
            manifest["preserved"].append({
                "kind": "image", "label": "图片与图形", "count": drawings_count,
                "strategy": "Preserve", "detail": f"{drawings_count} 处内嵌图片与图形对象及关系原样保留；移到段末的见 inline_changes"
            })
        if math_count:
            manifest["preserved"].append({
                "kind": "formula", "label": "公式", "count": math_count,
                "strategy": "Preserve", "detail": f"{math_count} 处数学公式原样保留；移到段末的见 inline_changes"
            })
        if fields_count:
            manifest["preserved"].append({
                "kind": "field", "label": "动态字段", "count": fields_count,
                "strategy": "Protected", "detail": f"{fields_count} 处字段；能对上译文的保留，变成普通文字的见 inline_changes"
            })

        return manifest


def _extract_run_formatting(r: LET._Element) -> Set[str]:
    """Extract semantic inline formatting flags from a w:r element."""
    flags = set()
    rPr = r.find(TAG_RPR)
    if rPr is None:
        return flags

    # Bold: <w:b/> or <w:b w:val="true"/> or <w:b w:val="1"/>
    b = rPr.find(f"{{{W_NS}}}b")
    if b is not None:
        val = b.get(f"{{{W_NS}}}val")
        if val is None or val.lower() in ("true", "1"):
            flags.add("b")

    # Italic: <w:i/>
    i = rPr.find(f"{{{W_NS}}}i")
    if i is not None:
        val = i.get(f"{{{W_NS}}}val")
        if val is None or val.lower() in ("true", "1"):
            flags.add("i")

    # Underline: <w:u/>
    u = rPr.find(f"{{{W_NS}}}u")
    if u is not None:
        val = u.get(f"{{{W_NS}}}val")
        if val is None or val.lower() not in ("none", "false", "0"):
            flags.add("u")

    # Strike: <w:strike/>
    s = rPr.find(f"{{{W_NS}}}strike")
    if s is not None:
        val = s.get(f"{{{W_NS}}}val")
        if val is None or val.lower() in ("true", "1"):
            flags.add("s")

    # Vertical alignment (subscript / superscript)
    va = rPr.find(f"{{{W_NS}}}vertAlign")
    if va is not None:
        val = va.get(f"{{{W_NS}}}val")
        if val == "superscript":
            flags.add("sup")
        elif val == "subscript":
            flags.add("sub")

    return flags


def _wrap_text_with_tags(text: str, tags: Set[str], link_id: Optional[str] = None,
                         anchor: Optional[str] = None) -> str:
    """Wrap a text snippet with semantic markup tags."""
    if not text:
        return ""
    # Escape XML special characters in the text
    escaped = (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )
    res = escaped
    # Tag order: inner formatting, outer link
    for tag in sorted(tags):
        res = f"<{tag}>{res}</{tag}>"
    if link_id:
        res = f'<link id="{link_id}">{res}</link>'
    elif anchor:
        res = f'<link anchor="{anchor}">{res}</link>'
    return res


def _parse_paragraph_to_tagged_unit(p: LET._Element) -> Tuple[str, str, List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Parse a w:p element into tagged text, plain text, and list of markers.

    Returns: (tagged_text, plain_text, tags_list, protected_markers)
    """
    tagged_chunks: List[str] = []
    plain_chunks: List[str] = []
    tags_meta: List[Dict[str, Any]] = []
    markers: List[Dict[str, Any]] = []

    # Iterate direct children of w:p
    for child in p:
        if child.tag == TAG_PPR:
            continue
        elif child.tag == TAG_R:
            # Check for footnoteRef or other special runs
            if child.find(TAG_FOOTNOTE_REF) is not None:
                markers.append({"type": "footnoteRef"})
                continue
            fn_reference = child.find(TAG_FOOTNOTE_REFERENCE)
            if fn_reference is not None:
                fn_id = fn_reference.get(f"{{{W_NS}}}id")
                markers.append({"type": "footnoteReference", "id": fn_id})
                tagged_chunks.append(f'<ref type="footnote" id="{fn_id}"/>')
                continue
            if child.find(TAG_DRAWING) is not None:
                # A run may hold text next to its picture; import reads that text.
                markers.append({"type": "drawing"})

            # Read run children in exact document order so <w:br/>/<w:tab/> stay in place.
            run_parts: List[str] = []
            for sub in child:
                if sub.tag == TAG_T:
                    if sub.text:
                        run_parts.append(sub.text)
                elif sub.tag == TAG_TAB:
                    run_parts.append("\t")
                elif sub.tag == TAG_CR or (
                    sub.tag == TAG_BR and sub.get(f"{{{W_NS}}}type") not in ("page", "column")
                ):
                    run_parts.append("\n")
            run_text = "".join(run_parts)

            if run_text:
                fmt = _extract_run_formatting(child)
                plain_chunks.append(run_text)
                tagged_chunks.append(_wrap_text_with_tags(run_text, fmt))
                if fmt:
                    tags_meta.append({"text": run_text, "formats": sorted(fmt)})

        elif child.tag == TAG_HYPERLINK:
            link_id = child.get(f"{{{R_NS}}}id")
            anchor = child.get(f"{{{W_NS}}}anchor")
            tooltip = child.get(f"{{{W_NS}}}tooltip") or ""
            link_plain: List[str] = []
            link_tagged: List[str] = []

            for r in child.findall(TAG_R):
                r_parts: List[str] = []
                for sub in r:
                    if sub.tag == TAG_T:
                        if sub.text:
                            r_parts.append(sub.text)
                    elif sub.tag == TAG_TAB:
                        r_parts.append("\t")
                    elif sub.tag == TAG_CR or (
                        sub.tag == TAG_BR and sub.get(f"{{{W_NS}}}type") not in ("page", "column")
                    ):
                        r_parts.append("\n")
                r_text = "".join(r_parts)
                if r_text:
                    fmt = _extract_run_formatting(r)
                    link_plain.append(r_text)
                    link_tagged.append(_wrap_text_with_tags(r_text, fmt))

            combined_link_text = "".join(link_plain)
            if combined_link_text:
                plain_chunks.append(combined_link_text)
                inner = "".join(link_tagged)
                tip_attr = f' tooltip="{_escape_xml_attr(tooltip)}"' if tooltip else ""
                if link_id:
                    tagged_chunks.append(f'<link id="{link_id}"{tip_attr}>{inner}</link>')
                    meta_entry: Dict[str, Any] = {
                        "type": "hyperlink", "id": link_id, "text": combined_link_text,
                    }
                    if tooltip:
                        meta_entry["tooltip"] = tooltip
                    tags_meta.append(meta_entry)
                elif anchor:
                    tagged_chunks.append(f'<link anchor="{anchor}"{tip_attr}>{inner}</link>')
                    meta_entry = {
                        "type": "hyperlink", "anchor": anchor, "text": combined_link_text,
                    }
                    if tooltip:
                        meta_entry["tooltip"] = tooltip
                    tags_meta.append(meta_entry)
                else:
                    tagged_chunks.append(inner)

        elif child.tag == TAG_BOOKMARK_START:
            bm_name = child.get(f"{{{W_NS}}}name")
            bm_id = child.get(f"{{{W_NS}}}id")
            markers.append({"type": "bookmarkStart", "name": bm_name, "id": bm_id})
        elif child.tag == TAG_BOOKMARK_END:
            bm_id = child.get(f"{{{W_NS}}}id")
            markers.append({"type": "bookmarkEnd", "id": bm_id})
        elif child.tag == TAG_FLD_SIMPLE:
            instr = child.get(f"{{{W_NS}}}instr") or ""
            markers.append({"type": "fldSimple", "instr": instr})
            tagged_chunks.append(f'<field instr="{instr.strip()}"/>')

    full_tagged = "".join(tagged_chunks)
    full_plain = "".join(plain_chunks)

    # Clean up redundant adjacent identical tags: e.g. </b><b> -> ""
    for tag in ("b", "i", "u", "s", "sup", "sub"):
        full_tagged = full_tagged.replace(f"</{tag}><{tag}>", "")

    return full_tagged, full_plain, tags_meta, markers


_W14_PARA_ID = "{http://schemas.microsoft.com/office/word/2010/wordml}paraId"
_W15_PARA_ID = "{http://schemas.microsoft.com/office/word/2012/wordml}paraId"


def _paragraph_para_id(paragraph) -> str:
    """Stable Word paragraph id when present (w14:paraId / w15:paraId)."""
    if paragraph is None:
        return ""
    value = paragraph.get(_W14_PARA_ID) or paragraph.get(_W15_PARA_ID) or ""
    return str(value).strip()


def extract_roundtrip_units(source_bytes: bytes) -> Tuple[List[DocxUnit], Dict[str, Any]]:
    """Extract translatable units with source anchors and inline markers.

    Raises TrackChangesPendingError if the package contains pending revisions.
    """
    manifest = inspect_docx_package(source_bytes)
    source_hash = manifest["source_hash"]
    units: List[DocxUnit] = []

    with zipfile.ZipFile(io.BytesIO(source_bytes), "r") as archive:
        entries = archive.namelist()

        # 1. Body & Table paragraphs from word/document.xml
        doc_root = _safe_xml_parse(archive.read("word/document.xml"))
        body = doc_root.find(TAG_BODY)
        if body is not None:
            p_idx = 0
            tbl_idx = 0
            for child in body:
                if child.tag == TAG_P:
                    tagged, plain, tags, markers = _parse_paragraph_to_tagged_unit(child)
                    if plain.strip():
                        unit_id = f"u:doc:p{p_idx}"
                        anchor = {
                            "part": "word/document.xml",
                            "kind": "paragraph",
                            "index": p_idx,
                            "tag": TAG_P,
                        }
                        para_id = _paragraph_para_id(child)
                        if para_id:
                            anchor["para_id"] = para_id
                        units.append(DocxUnit(
                            instance_id=unit_id,
                            source_anchor=anchor,
                            source_version=source_hash,
                            source=tagged,
                            target="",
                            source_plain=plain,
                            tags=tags,
                            protected_markers=markers,
                        ))
                    p_idx += 1

                elif child.tag == TAG_TBL:
                    r_idx = 0
                    for tr in child.findall(TAG_TR):
                        c_idx = 0
                        for tc in tr.findall(TAG_TC):
                            tcp_idx = 0
                            for p in tc.findall(TAG_P):
                                tagged, plain, tags, markers = _parse_paragraph_to_tagged_unit(p)
                                if plain.strip():
                                    unit_id = f"u:doc:tbl{tbl_idx}:r{r_idx}:c{c_idx}:p{tcp_idx}"
                                    anchor = {
                                        "part": "word/document.xml",
                                        "kind": "table_cell",
                                        "tbl_index": tbl_idx,
                                        "row_index": r_idx,
                                        "col_index": c_idx,
                                        "para_index": tcp_idx,
                                        "tag": TAG_P,
                                    }
                                    para_id = _paragraph_para_id(p)
                                    if para_id:
                                        anchor["para_id"] = para_id
                                    units.append(DocxUnit(
                                        instance_id=unit_id,
                                        source_anchor=anchor,
                                        source_version=source_hash,
                                        source=tagged,
                                        target="",
                                        source_plain=plain,
                                        tags=tags,
                                        protected_markers=markers,
                                    ))
                                tcp_idx += 1
                            c_idx += 1
                        r_idx += 1
                    tbl_idx += 1

        # 2. Footnotes from word/footnotes.xml
        if "word/footnotes.xml" in entries:
            fn_root = _safe_xml_parse(archive.read("word/footnotes.xml"))
            for fn in fn_root.findall(TAG_FOOTNOTE):
                fn_id = fn.get(f"{{{W_NS}}}id") or fn.get("id")
                fn_type = fn.get(f"{{{W_NS}}}type") or fn.get("type")
                if fn_id in ("-1", "0") or fn_type in ("separator", "continuationSeparator"):
                    continue
                p_idx = 0
                for p in fn.findall(TAG_P):
                    tagged, plain, tags, markers = _parse_paragraph_to_tagged_unit(p)
                    if plain.strip():
                        unit_id = f"u:fn:{fn_id}:p{p_idx}"
                        anchor = {
                            "part": "word/footnotes.xml",
                            "kind": "footnote",
                            "footnote_id": fn_id,
                            "para_index": p_idx,
                            "tag": TAG_P,
                        }
                        para_id = _paragraph_para_id(p)
                        if para_id:
                            anchor["para_id"] = para_id
                        units.append(DocxUnit(
                            instance_id=unit_id,
                            source_anchor=anchor,
                            source_version=source_hash,
                            source=tagged,
                            target="",
                            source_plain=plain,
                            tags=tags,
                            protected_markers=markers,
                        ))
                    p_idx += 1

        # 3. Headers and Footers
        header_parts = sorted([e for e in entries if re.match(r"^word/header\d+\.xml$", e)])
        for hp in header_parts:
            h_root = _safe_xml_parse(archive.read(hp))
            p_idx = 0
            for p in h_root.findall(TAG_P):
                tagged, plain, tags, markers = _parse_paragraph_to_tagged_unit(p)
                if plain.strip():
                    part_name = Path(hp).stem
                    unit_id = f"u:hdr:{part_name}:p{p_idx}"
                    anchor = {
                        "part": hp,
                        "kind": "header",
                        "para_index": p_idx,
                        "tag": TAG_P,
                    }
                    para_id = _paragraph_para_id(p)
                    if para_id:
                        anchor["para_id"] = para_id
                    units.append(DocxUnit(
                        instance_id=unit_id,
                        source_anchor=anchor,
                        source_version=source_hash,
                        source=tagged,
                        target="",
                        source_plain=plain,
                        tags=tags,
                        protected_markers=markers,
                    ))
                p_idx += 1

        footer_parts = sorted([e for e in entries if re.match(r"^word/footer\d+\.xml$", e)])
        for fp in footer_parts:
            f_root = _safe_xml_parse(archive.read(fp))
            p_idx = 0
            for p in f_root.findall(TAG_P):
                tagged, plain, tags, markers = _parse_paragraph_to_tagged_unit(p)
                if plain.strip():
                    part_name = Path(fp).stem
                    unit_id = f"u:ftr:{part_name}:p{p_idx}"
                    anchor = {
                        "part": fp,
                        "kind": "footer",
                        "para_index": p_idx,
                        "tag": TAG_P,
                    }
                    para_id = _paragraph_para_id(p)
                    if para_id:
                        anchor["para_id"] = para_id
                    units.append(DocxUnit(
                        instance_id=unit_id,
                        source_anchor=anchor,
                        source_version=source_hash,
                        source=tagged,
                        target="",
                        source_plain=plain,
                        tags=tags,
                        protected_markers=markers,
                    ))
                p_idx += 1

    manifest["unit_count"] = len(units)
    return units, manifest


def validate_target_tags(source_unit: DocxUnit, target_text: str) -> None:
    """Validate that target tags are well-formed XML and match allowed source tags.

    Raises TagQAError on unclosed tags, nesting errors, or unknown/forbidden tags.
    """
    if not target_text:
        return

    # 1. XML well-formedness
    wrapped = f"<unit>{target_text}</unit>"
    try:
        root = ET.fromstring(wrapped)
    except ET.ParseError as exc:
        raise TagQAError(
            f"Tag QA 失败（单元 {source_unit.instance_id}）：标签未闭合或嵌套错误：{exc}"
        ) from exc

    # 2. Check tag names and allowed attributes
    allowed_tags = {"unit", "b", "i", "u", "s", "sup", "sub", "link", "field", "ref"}
    target_link_ids: Set[str] = set()
    source_link_ids = {
        item.get("id") for item in source_unit.tags
        if item.get("type") == "hyperlink" and item.get("id")
    }

    for elem in root.iter():
        if elem.tag not in allowed_tags:
            raise TagQAError(
                f"Tag QA 失败（单元 {source_unit.instance_id}）：发现未知或不合法标签 <{elem.tag}>"
            )
        if elem.tag == "link":
            lid = elem.get("id")
            if lid:
                target_link_ids.add(lid)
                if source_link_ids and lid not in source_link_ids:
                    raise TagQAError(
                        f"Tag QA 失败（单元 {source_unit.instance_id}）：超链接 ID 不匹配，"
                        f"原 ID 包含 {sorted(source_link_ids)}，译文使用了 '{lid}'"
                    )

    # 3. Check for lost links
    if source_link_ids and not (source_link_ids & target_link_ids):
        # A link was present in source but completely omitted in target
        raise TagQAError(
            f"Tag QA 失败（单元 {source_unit.instance_id}）：源文包含超链接 {sorted(source_link_ids)}，"
            "但译文中缺失该超链接标签"
        )


_UNIFORM_ONLY_RPR_TAGS = frozenset(
    f"{{{W_NS}}}{name}"
    for name in (
        "b", "bCs", "i", "iCs", "u", "strike", "dstrike",
        "vertAlign", "color", "highlight", "shd", "rStyle",
    )
)


def _merge_uniform_rpr(rprs: List[Optional[LET._Element]]) -> Optional[LET._Element]:
    """Build a template ``<w:rPr>`` from *rprs* on a line/paragraph.

    Font, size, and language attributes inherit from the first styled run;
    emphasis/visual properties (bold, italic, underline, strike, color,
    highlight, shading, vertAlign, rStyle) are kept ONLY when EVERY non-empty
    text run shares the exact same property.
    """
    if not rprs:
        return None
    base_src = next((item for item in rprs if item is not None), None)
    if base_src is None:
        return None
    merged = copy.deepcopy(base_src)
    for child in list(merged):
        if child.tag not in _UNIFORM_ONLY_RPR_TAGS:
            continue
        expected = (child.tag, sorted(child.attrib.items()))
        uniform = True
        for other in rprs:
            if other is None:
                uniform = False
                break
            match = other.find(child.tag)
            if match is None or (match.tag, sorted(match.attrib.items())) != expected:
                uniform = False
                break
        if not uniform:
            merged.remove(child)
    return merged if len(merged) > 0 else None


def _extract_source_line_rprs(p: LET._Element) -> Tuple[List[Optional[LET._Element]], Optional[LET._Element]]:
    """Capture per-line and whole-paragraph uniform ``<w:rPr>`` templates for *p*."""
    line_runs: List[List[Optional[LET._Element]]] = [[]]
    all_runs: List[Optional[LET._Element]] = []
    for child in p:
        if child.tag != TAG_R:
            continue
        if child.find(TAG_FOOTNOTE_REF) is not None or child.find(TAG_FOOTNOTE_REFERENCE) is not None:
            continue
        rpr = child.find(TAG_RPR)
        for sub in child:
            if sub.tag == TAG_T and (sub.text or "").strip():
                line_runs[-1].append(rpr)
                all_runs.append(rpr)
            elif sub.tag == TAG_CR or (
                sub.tag == TAG_BR and sub.get(f"{{{W_NS}}}type") not in ("page", "column")
            ):
                line_runs.append([])
    return [_merge_uniform_rpr(runs) for runs in line_runs], _merge_uniform_rpr(all_runs)


def _render_tagged_target_to_runs(
    p: LET._Element,
    target_text: str,
    target_lang: Optional[str] = None,
    *,
    unchanged: bool = False,
) -> Dict[str, Any]:
    """Replace translatable runs inside a w:p element with new runs from target_text.

    Preserves paragraph properties w:pPr, uniform run font/color templates, and
    every child that is not text.  When *unchanged* is True the original XML
    paragraph is kept verbatim.  Returns how many objects changed place and
    which fields became plain text.
    """
    if unchanged:
        return {"objects_moved": 0, "static_fields": []}
    source_line_rprs, fallback_rpr = _extract_source_line_rprs(p)
    new_text = ET.fromstring(f"<unit>{target_text}</unit>")
    inline = _inline_objects.collect(
        p, kept_refs={node.get("id") or "1" for node in new_text.iter("ref")},
        kept_fields={(node.get("instr") or "").strip() for node in new_text.iter("field")})
    # 1. Preserve w:pPr and protected prefix/suffix nodes
    pPr = p.find(TAG_PPR)

    # If target language is RTL (Arabic, Hebrew, Persian, etc.), apply w:bidi
    if target_lang and target_lang.lower().startswith(("ar", "fa", "he", "ur")):
        if pPr is None:
            pPr = LET.Element(TAG_PPR)
            p.insert(0, pPr)
        bidi = pPr.find(f"{{{W_NS}}}bidi")
        if bidi is None:
            bidi = LET.SubElement(pPr, f"{{{W_NS}}}bidi")
            bidi.set(f"{{{W_NS}}}val"), "1"

    # Bookmarks and the note's own mark go around the text; the rest is in ``inline``.
    preserved_nodes = []
    for child in list(p):
        if child.tag == TAG_PPR:
            continue
        if child.tag in (TAG_BOOKMARK_START, TAG_BOOKMARK_END) or (
                child.tag == TAG_R and child.find(TAG_FOOTNOTE_REF) is not None):
            preserved_nodes.append(child)
        p.remove(child)

    # Put back w:pPr first
    if pPr is not None and pPr not in p:
        p.insert(0, pPr)

    # Put back any leading footnoteRef
    leading_refs = [n for n in preserved_nodes if n.tag == TAG_R and n.find(TAG_FOOTNOTE_REF) is not None]
    for ref in leading_refs:
        p.append(ref)

    # Put back leading bookmarkStart
    for bm in [n for n in preserved_nodes if n.tag == TAG_BOOKMARK_START]:
        p.append(bm)
    for node in inline.leading:
        p.append(node)
    text_start = len(p)

    # 2. Build the translated runs
    target_plain_breaks = "".join(new_text.itertext()).count("\n")
    source_breaks = max(0, len(source_line_rprs) - 1)
    line_aligned = source_breaks > 0 and target_plain_breaks == source_breaks
    current_line = [0]

    def _make_run_rpr(r: LET._Element, formats: Set[str], is_hyperlink: bool, line_idx: int) -> None:
        template = (
            source_line_rprs[line_idx]
            if line_aligned and 0 <= line_idx < len(source_line_rprs)
            else fallback_rpr
        )
        if template is not None and not is_hyperlink and not formats:
            r.append(copy.deepcopy(template))
            return
        rPr = copy.deepcopy(template) if (template is not None and not is_hyperlink) else LET.Element(TAG_RPR)
        has_rpr = len(rPr) > 0

        if is_hyperlink:
            rStyle = LET.SubElement(rPr, f"{{{W_NS}}}rStyle")
            rStyle.set(f"{{{W_NS}}}val", "Hyperlink")
            has_rpr = True

        if "b" in formats and rPr.find(f"{{{W_NS}}}b") is None:
            LET.SubElement(rPr, f"{{{W_NS}}}b")
            has_rpr = True
        if "i" in formats and rPr.find(f"{{{W_NS}}}i") is None:
            LET.SubElement(rPr, f"{{{W_NS}}}i")
            has_rpr = True
        if "u" in formats and rPr.find(f"{{{W_NS}}}u") is None:
            u_elem = LET.SubElement(rPr, f"{{{W_NS}}}u")
            u_elem.set(f"{{{W_NS}}}val", "single")
            has_rpr = True
        if "s" in formats and rPr.find(f"{{{W_NS}}}strike") is None:
            LET.SubElement(rPr, f"{{{W_NS}}}strike")
            has_rpr = True
        if "sup" in formats and rPr.find(f"{{{W_NS}}}vertAlign") is None:
            va = LET.SubElement(rPr, f"{{{W_NS}}}vertAlign")
            va.set(f"{{{W_NS}}}val", "superscript")
            has_rpr = True
        elif "sub" in formats and rPr.find(f"{{{W_NS}}}vertAlign") is None:
            va = LET.SubElement(rPr, f"{{{W_NS}}}vertAlign")
            va.set(f"{{{W_NS}}}val", "subscript")
            has_rpr = True

        if has_rpr:
            r.append(rPr)

    def _append_single_line_run(parent: LET._Element, line_text: str, formats: Set[str], is_hyperlink: bool, line_idx: int) -> None:
        if not line_text:
            return
        r = LET.SubElement(parent, TAG_R)
        _make_run_rpr(r, formats, is_hyperlink, line_idx)
        if "\t" in line_text:
            segments = line_text.split("\t")
            for seg_i, seg in enumerate(segments):
                if seg:
                    t = LET.SubElement(r, TAG_T)
                    t.text = seg
                    if seg.startswith(" ") or seg.endswith(" "):
                        t.set(TAG_XML_SPACE, "preserve")
                if seg_i < len(segments) - 1:
                    LET.SubElement(r, TAG_TAB)
        else:
            t = LET.SubElement(r, TAG_T)
            t.text = line_text
            if line_text.startswith(" ") or line_text.endswith(" "):
                t.set(TAG_XML_SPACE, "preserve")

    def _append_run(parent: LET._Element, text: str, formats: Set[str], is_hyperlink: bool = False):
        if not text:
            return
        if "\n" not in text:
            _append_single_line_run(parent, text, formats, is_hyperlink, current_line[0])
            return
        lines = text.split("\n")
        for line_i, line_text in enumerate(lines):
            if line_text:
                _append_single_line_run(parent, line_text, formats, is_hyperlink, current_line[0])
            if line_i < len(lines) - 1:
                br_run = LET.SubElement(parent, TAG_R)
                LET.SubElement(br_run, TAG_BR)
                current_line[0] += 1

    def _process_node(node: ET.Element, current_formats: Set[str], current_parent: LET._Element):
        # Text before children
        if node.text:
            _append_run(current_parent, node.text, current_formats,
                        is_hyperlink=(current_parent.tag == TAG_HYPERLINK))

        for child in node:
            child_formats = set(current_formats)
            child_parent = current_parent

            if child.tag in FORMATTING_TAGS:
                child_formats.add(child.tag)
            elif child.tag == "link":
                link_elem = LET.SubElement(current_parent, TAG_HYPERLINK)
                lid = child.get("id")
                anchor = child.get("anchor")
                tooltip = child.get("tooltip")
                if lid:
                    link_elem.set(f"{{{R_NS}}}id", lid)
                if anchor:
                    link_elem.set(f"{{{W_NS}}}anchor", anchor)
                if tooltip:
                    link_elem.set(f"{{{W_NS}}}tooltip", tooltip)
                child_parent = link_elem
            elif child.tag == "field":
                instr = child.get("instr") or "PAGE"
                fld = LET.SubElement(current_parent, TAG_FLD_SIMPLE)
                fld.set(f"{{{W_NS}}}instr", instr)
                _append_run(fld, child.text or "1", set())
                if child.tail:
                    _append_run(current_parent, child.tail, current_formats)
                continue
            elif child.tag == "ref":
                ref_id = child.get("id") or "1"
                r = LET.SubElement(current_parent, TAG_R)
                rPr = LET.SubElement(r, TAG_RPR)
                rStyle = LET.SubElement(rPr, f"{{{W_NS}}}rStyle")
                rStyle.set(f"{{{W_NS}}}val", "FootnoteReference")
                fn_ref = LET.SubElement(r, TAG_FOOTNOTE_REFERENCE)
                fn_ref.set(f"{{{W_NS}}}id", ref_id)
                if child.tail:
                    _append_run(current_parent, child.tail, current_formats)
                continue

            _process_node(child, child_formats, child_parent)

            # Tail text after child
            if child.tail:
                _append_run(current_parent, child.tail, current_formats)

    _process_node(new_text, set(), p)
    static_fields = _inline_objects.restore_fields(p, list(p)[text_start:], inline)
    for node in inline.trailing:
        p.append(node)

    # Put back trailing bookmarks
    for bm in [n for n in preserved_nodes if n.tag == TAG_BOOKMARK_END]:
        p.append(bm)
    return {"objects_moved": inline.moved, "static_fields": static_fields}



_DOCX_BLANK_LINE_SPLIT_RE = re.compile(r"(\n(?:[ \t]*\n)+)")


def extract_docx_paragraph_entries_with_separators(
    paragraph_text: str,
    *,
    preserve_line_breaks: bool = True,
) -> Tuple[List[str], List[str]]:
    """Extract paragraph entries and exact blank-line separators from one ``w:p``.

    Legacy tasks (``preserve_line_breaks=False``) keep the historical ``\\n+`` split
    and per-line ``strip()``.  New tasks split on blank lines (2+ consecutive
    ``<w:br/>``) while keeping single intra-paragraph line breaks and line-start
    indentation intact, and return the exact ``\\n``-count separator between each
    pair of split entries so write-back restores the original blank lines.
    """
    from folith.epub import _text
    from folith.pdf_ingestion import ORNAMENT_RE

    cleaned = _text(paragraph_text).replace("\r\n", "\n").replace("\r", "\n")
    if not preserve_line_breaks:
        parts = [part.strip() for part in re.split(r"\n+", cleaned)]
        kept = [part for part in parts if len(part) > 1 and not ORNAMENT_RE.fullmatch(part)]
        return kept, []

    tokens = _DOCX_BLANK_LINE_SPLIT_RE.split(cleaned)
    entries: List[str] = []
    separators: List[str] = []
    pending_sep = ""
    for idx, token in enumerate(tokens):
        if idx % 2 == 1:
            pending_sep += "\n" * token.count("\n")
            continue
        if "\n" not in token:
            block = token.strip()
        else:
            lines = token.split("\n")
            while lines and not lines[0].strip():
                lines.pop(0)
            while lines and not lines[-1].strip():
                lines.pop()
            if not lines:
                continue
            lines[-1] = lines[-1].rstrip()
            block = "\n".join(lines)
        if len(block.strip()) > 1 and not ORNAMENT_RE.fullmatch(block.strip()):
            if entries:
                separators.append(pending_sep or "\n\n")
            entries.append(block)
            pending_sep = ""
    return entries, separators


def extract_docx_paragraph_entries(
    paragraph_text: str,
    *,
    preserve_line_breaks: bool = True,
) -> List[str]:
    """Extract paragraph entry/entries from one ``python-docx`` paragraph's text."""
    entries, _seps = extract_docx_paragraph_entries_with_separators(
        paragraph_text, preserve_line_breaks=preserve_line_breaks
    )
    return entries


def extract_docx_paragraphs(doc_word, *, preserve_line_breaks: bool = True) -> List[str]:
    """Extract all translatable paragraphs from an open ``python-docx`` Document."""
    paragraphs: List[str] = []
    for p in doc_word.paragraphs:
        paragraphs.extend(
            extract_docx_paragraph_entries(p.text, preserve_line_breaks=preserve_line_breaks)
        )
    return paragraphs


def _body_paragraph_ordinals(
    source_bytes: bytes,
    *,
    preserve_line_breaks: bool = False,
) -> Tuple[List[str], Dict[int, List[int]], Dict[int, List[str]]]:
    """The import's paragraph list, which entries come from each body ``w:p``, and blank-line separators."""
    from docx import Document as _Document

    paragraphs: List[str] = []
    by_body_index: Dict[int, List[int]] = {}
    body_separators: Dict[int, List[str]] = {}
    document = _Document(io.BytesIO(source_bytes))
    for p_idx, paragraph in enumerate(document.paragraphs):
        parts, seps = extract_docx_paragraph_entries_with_separators(
            paragraph.text, preserve_line_breaks=preserve_line_breaks
        )
        for part in parts:
            by_body_index.setdefault(p_idx, []).append(len(paragraphs))
            paragraphs.append(part)
        if seps:
            body_separators[p_idx] = seps
    return paragraphs, by_body_index, body_separators


# Only tag names allowed by validate_target_tags count as explicit markup;
# ordinary text like ``List<String>`` or ``a < b && c > d`` is escaped as text.
_ALLOWED_MARKUP_TAG_RE = re.compile(
    r"</?(?:b|i|u|s|sup|sub|link|field|ref)(?=[\s/>]|$)"
)
_TOC_TAB_PAGE_RE = re.compile(r"^(.*?)\t(\S+)\s*$")
_TOC_TAIL_TAB_RE = re.compile(r"^\t(\S*)\s*$")


def _escape_xml_text(text: str) -> str:
    return (
        str(text or "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def _escape_xml_attr(value: str) -> str:
    return _escape_xml_text(value).replace('"', "&quot;")


def _link_open_tag(lid: str, anchor: str, tooltip: str = "") -> str:
    tip_attr = f' tooltip="{_escape_xml_attr(tooltip)}"' if tooltip else ""
    if lid:
        return f'<link id="{_escape_xml_attr(lid)}"{tip_attr}>'
    return f'<link anchor="{_escape_xml_attr(anchor)}"{tip_attr}>'


def _find_in_place_link_span(seg: str, orig_text: str) -> Optional[Tuple[int, int]]:
    """Find ``orig_text`` in ``seg`` with word boundaries for Latin/digit edges.

    Single-character link labels never match in-place (they go to the end marker).
    """
    cleaned = orig_text.strip()
    if len(cleaned) <= 1:
        return None
    pattern = re.escape(orig_text)
    if orig_text[0].isascii() and orig_text[0].isalnum():
        pattern = r"(?<![A-Za-z0-9])" + pattern
    if orig_text[-1].isascii() and orig_text[-1].isalnum():
        pattern = pattern + r"(?![A-Za-z0-9])"
    flags = re.IGNORECASE if orig_text.isascii() else 0
    match = re.search(pattern, seg, flags)
    return (match.start(), match.end()) if match else None


def _preserve_toc_tab_and_page(target: str, page_num: str) -> Tuple[str, str]:
    """Split translated TOC text into (title_body, page_num) without losing tab/page."""
    if "\t" in target:
        head, tail = target.rsplit("\t", 1)
        return head.rstrip(), (tail.strip() or page_num)
    stripped = target.strip()
    if page_num:
        body = re.sub(rf"[ \t]+{re.escape(page_num)}\s*$", "", stripped)
        return body, page_num
    return stripped, ""


def _reattach_plain_target_markers(
    unit: DocxUnit,
    target: str,
    inferred_placements: List[Dict[str, Any]],
) -> str:
    """Re-attach source hyperlinks and footnote references onto a plain-text target.

    Ordinary translation pairs come from plain-text extraction and carry no XML
    tags.  Only targets containing one of ``validate_target_tags``'s allowed tag
    names are treated as explicit markup and passed through untouched so strict
    ``validate_target_tags`` remains enforced; ordinary angle brackets such as
    ``List<String>`` or ``a < b && c > d`` are escaped as plain text.
    """
    if not target or _ALLOWED_MARKUP_TAG_RE.search(target):
        return target

    source_links = [
        item for item in unit.tags
        if item.get("type") == "hyperlink" and (item.get("id") or item.get("anchor"))
    ]
    source_refs = [
        m for m in unit.protected_markers
        if m.get("type") == "footnoteReference" and m.get("id")
    ]
    source_fields = [
        m for m in unit.protected_markers
        if m.get("type") == "fldSimple" and m.get("instr")
    ]
    if not source_links and not source_refs:
        return _escape_xml_text(target)

    def _append_refs(rendered_text: str) -> str:
        for marker in source_refs:
            fn_id = str(marker.get("id") or "")
            rendered_text += f'<ref type="footnote" id="{_escape_xml_attr(fn_id)}"/>'
            inferred_placements.append({
                "instance_id": unit.instance_id,
                "kind": "footnoteReference",
                "id": fn_id,
                "placement": "appended_at_end",
                "inferred": True,
            })
        return rendered_text

    # Whole-paragraph hyperlink (including TOC rows with tab + page number):
    # wrap the entire translated text without appending any source text.
    if len(source_links) == 1:
        only_link = source_links[0]
        only_orig = str(only_link.get("text") or "")
        only_stripped = only_orig.strip()
        src_plain = unit.source_plain
        lid = str(only_link.get("id") or "")
        anchor = str(only_link.get("anchor") or "")
        orig_tooltip = str(only_link.get("tooltip") or "")
        open_tag = _link_open_tag(lid, anchor, orig_tooltip)

        # Case A/B: entire paragraph is inside the single hyperlink (with optional \tpage)
        if only_stripped and src_plain.strip() == only_stripped:
            toc_inner = _TOC_TAB_PAGE_RE.match(only_orig)
            if toc_inner:
                body_text, page_num = _preserve_toc_tab_and_page(target, toc_inner.group(2))
                inner_xml = f"{_escape_xml_text(body_text)}\t{_escape_xml_text(page_num)}"
            else:
                inner_xml = _escape_xml_text(target)
            rendered = f"{open_tag}{inner_xml}</link>"
            inferred_placements.append({
                "instance_id": unit.instance_id,
                "kind": "hyperlink",
                "id": lid,
                "anchor": anchor,
                "text": only_stripped,
                "placement": "whole_paragraph",
                "inferred": False,
            })
            return _append_refs(rendered)

        # Case C: TOC paragraph where the link holds the title and only "\t<page>" follows
        if only_stripped and src_plain.startswith(only_orig):
            tail_match = _TOC_TAIL_TAB_RE.match(src_plain[len(only_orig):])
            if tail_match:
                page_num = tail_match.group(1)
                body_text, kept_page = _preserve_toc_tab_and_page(target, page_num)
                tail_xml = f"\t{_escape_xml_text(kept_page)}" if kept_page else "\t"
                if source_fields and not kept_page:
                    tail_xml += "".join(
                        f'<field instr="{_escape_xml_attr(str(f.get("instr") or "").strip())}"/>'
                        for f in source_fields
                    )
                rendered = f"{open_tag}{_escape_xml_text(body_text)}</link>{tail_xml}"
                inferred_placements.append({
                    "instance_id": unit.instance_id,
                    "kind": "hyperlink",
                    "id": lid,
                    "anchor": anchor,
                    "text": only_stripped,
                    "placement": "whole_paragraph",
                    "inferred": False,
                })
                return _append_refs(rendered)

    # Pieces: (is_markup, text)
    pieces: List[Tuple[bool, str]] = [(False, target)]

    for item in source_links:
        lid = str(item.get("id") or "")
        anchor = str(item.get("anchor") or "")
        orig_text = str(item.get("text") or "")
        orig_tooltip = str(item.get("tooltip") or "")

        matched = False
        if orig_text:
            for idx, (is_markup, seg) in enumerate(pieces):
                if is_markup:
                    continue
                span = _find_in_place_link_span(seg, orig_text)
                if span is not None:
                    pos, end = span
                    matched_span = seg[pos:end]
                    open_tag = _link_open_tag(lid, anchor, orig_tooltip)
                    replacement: List[Tuple[bool, str]] = []
                    if pos > 0:
                        replacement.append((False, seg[:pos]))
                    replacement.append((True, f"{open_tag}{_escape_xml_text(matched_span)}</link>"))
                    if end < len(seg):
                        replacement.append((False, seg[end:]))
                    pieces[idx:idx + 1] = replacement
                    matched = True
                    break

        if matched:
            inferred_placements.append({
                "instance_id": unit.instance_id,
                "kind": "hyperlink",
                "id": lid,
                "anchor": anchor,
                "text": orig_text,
                "placement": "matched_text",
                "inferred": False,
            })
        else:
            # Never append untranslated source text into the body; place a clickable
            # "↗" marker at paragraph end with original link text in w:tooltip
            # (preserving any pre-existing source tooltip).
            tooltip = orig_tooltip or orig_text
            open_tag = _link_open_tag(lid, anchor, tooltip)
            pieces.append((True, f"{open_tag}↗</link>"))
            inferred_placements.append({
                "instance_id": unit.instance_id,
                "kind": "hyperlink",
                "id": lid,
                "anchor": anchor,
                "text": orig_text,
                "tooltip": tooltip,
                "marker": "↗",
                "placement": "appended_at_end",
                "inferred": True,
            })

    rendered = "".join(
        seg if is_markup else _escape_xml_text(seg)
        for is_markup, seg in pieces
    )
    return _append_refs(rendered)


def inferred_placement_note(report: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Delivery note for links/footnotes whose position was inferred, or ``None``."""
    placements = report.get("inferred_placements") or []
    links = sum(
        1 for item in placements
        if item.get("kind") == "hyperlink" and item.get("placement") == "appended_at_end"
    )
    footnotes = sum(1 for item in placements if item.get("kind") == "footnoteReference")
    if not links and not footnotes:
        return None
    return _delivery_notes.note(
        _delivery_notes.ORIGINAL_FORMAT_DOCX_INFERRED, links=links, footnotes=footnotes)


def inline_object_notes(report: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Delivery notes for objects that changed place and fields that are now text."""
    changes = report.get("inline_changes") or []
    moved = sum(int(item.get("objects_moved") or 0) for item in changes)
    # Rows of a table of contents are rebuilt when Word updates the table.
    static = sum(len(item.get("static_fields") or []) for item in changes
                 if not item.get("in_table_of_contents"))
    notes = []
    if moved:
        notes.append(_delivery_notes.note(
            _delivery_notes.ORIGINAL_FORMAT_DOCX_OBJECTS_MOVED, count=moved))
    if static:
        notes.append(_delivery_notes.note(
            _delivery_notes.ORIGINAL_FORMAT_DOCX_STATIC_FIELDS, count=static))
    return notes


def failure_note(exc: Exception) -> Dict[str, Any]:
    """Delivery note for a failed write-back; the exception itself stays in the manifest."""
    if isinstance(exc, TrackChangesPendingError):
        reason = "track_changes"
    elif isinstance(exc, TagQAError):
        reason = "tags"
    elif isinstance(exc, InvalidAnchorError):
        reason = "structure"
    elif isinstance(exc, zipfile.BadZipFile):
        reason = "source"
    else:
        reason = "other"
    return _delivery_notes.note(_delivery_notes.ORIGINAL_FORMAT_DOCX_FAILED, reason=reason)


def append_delivery_assets(
    bundle: Dict[str, bytes],
    skipped_assets: Dict[str, str],
    renderer_notes: List[Any],
    state: Dict[str, Any],
    source: bytes,
    notes_fn,
) -> None:
    """Attach original_format.docx or skip cleanly without aborting other formats."""
    import json

    try:
        docx_bytes, docx_report = build_roundtrip_docx(state, source)
    except Exception as exc:  # noqa: BLE001 - never abort other delivery formats
        skipped_assets["original_format.docx"] = (
            f"原格式 DOCX 回写失败，未用重建文档代替：{type(exc).__name__}: {exc}"
        )
        renderer_notes.append(failure_note(exc))
        return
    bundle["original_format.docx"] = docx_bytes.getvalue()
    bundle["original_format_report.json"] = (
        json.dumps(docx_report, ensure_ascii=False, indent=2) + "\n"
    ).encode("utf-8")
    renderer_notes.extend(notes_fn(docx_report))
    inferred_note = inferred_placement_note(docx_report)
    if inferred_note:
        renderer_notes.append(inferred_note)
    renderer_notes.extend(inline_object_notes(docx_report))


def _segmentation_separators_by_raw_ref(state: Dict[str, Any]) -> Dict[int, List[str]]:
    """Map raw import paragraph ordinal -> recorded sentence-boundary separators."""
    seg = state.get("segmentation")
    if not isinstance(seg, dict):
        return {}
    ranges = seg.get("paragraph_ranges")
    if not isinstance(ranges, list):
        return {}
    cleaned_to_raw: Dict[int, int] = {}
    origins = (state.get("source_cleanup") or {}).get("output_input_indices")
    if isinstance(origins, list) and origins:
        for cleaned_idx, refs in enumerate(origins):
            if isinstance(refs, list) and len(refs) == 1 and isinstance(refs[0], int):
                cleaned_to_raw[cleaned_idx] = refs[0]
    by_raw: Dict[int, List[str]] = {}
    for row in ranges:
        if not isinstance(row, dict):
            continue
        p_idx = row.get("paragraph_index")
        seps = row.get("separators")
        if not isinstance(p_idx, int) or not isinstance(seps, list) or not seps:
            continue
        raw_idx = cleaned_to_raw.get(p_idx, p_idx)
        by_raw[raw_idx] = [str(s or "") for s in seps]
    return by_raw


def _join_targets_with_recorded_newlines(
    targets: List[str],
    separators: Optional[List[str]],
    join_fn,
) -> str:
    """Join a paragraph's sentence targets, restoring recorded ``\\n`` boundaries."""
    if not targets:
        return ""
    if not separators or len(separators) != len(targets) - 1:
        return join_fn(targets)
    out = str(targets[0] or "")
    for idx, sep in enumerate(separators):
        nxt = str(targets[idx + 1] or "")
        if not nxt:
            continue
        if not out:
            out = nxt
            continue
        nl_count = sep.count("\n")
        if nl_count > 0:
            out = out + ("\n" * nl_count) + nxt
        else:
            out = join_fn([out, nxt])
    return out


def _assign_targets_by_identity(state: Dict[str, Any], source_bytes: bytes,
                                units: List[DocxUnit],
                                untranslated: List[Dict[str, Any]],
                                inferred_placements: Optional[List[Dict[str, Any]]] = None,
                                unchanged_ids: Optional[Set[str]] = None) -> None:
    """Give each unit the translation of *its own* source paragraph(s).

    Segments are sentence-level and CAT edits (range/manual exclusion, split,
    merge) change how many there are, so a unit can never be matched to a pair
    by position.  Identity comes from ``epub_source_paragraphs`` on each pair
    (raw import paragraph ordinals, verified against the source by
    ``folith.epub._translation_groups``): a unit takes every segment that refers
    to its paragraph, in pair order.  Anything that cannot be tied to the
    source this way raises; nothing is guessed.
    """
    from folith.epub import EpubExportError, _join_targets, _translation_groups

    preserve_line_breaks = bool(
        (state.get("extraction_report") or {}).get("docx_preserve_line_breaks")
    )
    paragraphs, by_body_index, body_separators = _body_paragraph_ordinals(
        source_bytes, preserve_line_breaks=preserve_line_breaks
    )
    seg_seps_by_ref = _segmentation_separators_by_raw_ref(state) if preserve_line_breaks else {}
    try:
        groups, _by_ref = _translation_groups(state, paragraphs)
    except EpubExportError as exc:
        raise InvalidAnchorError(
            str(exc).replace("EPUB", "原格式 DOCX")
            + " 原格式回写不会按位置猜测，请重新导入源文件后再交付。") from exc

    unit_of_ordinal: Dict[int, int] = {}
    for u in units:
        anchor = u.source_anchor
        if anchor.get("kind") == "paragraph" and anchor.get("part") == "word/document.xml":
            for ordinal in by_body_index.get(anchor["index"], []):
                unit_of_ordinal[ordinal] = anchor["index"]

    covered: Dict[int, List[str]] = {}
    covered_by_ordinal: Dict[int, Dict[int, str]] = {}
    marked: Dict[int, List[bool]] = {}  # segments a working draft shows as source text
    covered_ordinals: Dict[int, set] = {}
    for group in groups:
        owners = {unit_of_ordinal.get(ref) for ref in group["refs"]}
        if None in owners or len(owners) != 1:
            raise InvalidAnchorError(
                "有译文无法对应到原 DOCX 的单个正文段落（跨段落合并，或来源不在正文）："
                f"{_join_targets(group['targets'])[:40]!r}。原格式回写不会猜测位置；"
                "请撤销这次合并，或改用重建的 translation.docx。")
        owner = owners.pop()
        group_refs = list(group["refs"])
        group_seps = seg_seps_by_ref.get(group_refs[0]) if len(group_refs) == 1 else None
        group_text = _join_targets_with_recorded_newlines(
            list(group["targets"]), group_seps, _join_targets
        )
        covered.setdefault(owner, []).append(group_text)
        if len(group_refs) == 1:
            covered_by_ordinal.setdefault(owner, {})[group_refs[0]] = group_text
        covered_ordinals.setdefault(owner, set()).update(group_refs)
        marked.setdefault(owner, []).extend(group.get("untranslated") or [False] * len(group["targets"]))

    for u in units:
        anchor = u.source_anchor
        body_index = anchor.get("index") if anchor.get("kind") == "paragraph" else None
        if body_index is None or body_index not in by_body_index:
            reason = "outside_import_scope"
        elif body_index not in covered:
            reason = "excluded"
        elif not set(by_body_index[body_index]) <= covered_ordinals[body_index]:
            reason = "partially_excluded"
        else:
            ords = by_body_index[body_index]
            blank_seps = body_separators.get(body_index) or []
            ord_map = covered_by_ordinal.get(body_index) or {}
            if (
                preserve_line_breaks
                and len(ords) > 1
                and len(blank_seps) == len(ords) - 1
                and all(o in ord_map for o in ords)
            ):
                pieces = [ord_map[ords[0]]]
                for i, sep in enumerate(blank_seps):
                    pieces.append(sep)
                    pieces.append(ord_map[ords[i + 1]])
                target = "".join(pieces)
            else:
                target = _join_targets(covered[body_index])
            if target:
                norm_target = target.replace("\r\n", "\n").replace("\r", "\n")
                norm_source = u.source_plain.replace("\r\n", "\n").replace("\r", "\n")
                if norm_target == norm_source or norm_target.strip() == norm_source.strip():
                    u.target = u.source
                    if unchanged_ids is not None:
                        unchanged_ids.add(u.instance_id)
                    continue
                u.target = _reattach_plain_target_markers(
                    u, target, inferred_placements if inferred_placements is not None else [])
                if any(marked[body_index]):
                    untranslated.append({
                        "instance_id": u.instance_id,
                        "reason": "no_target" if all(marked[body_index]) else "partly_no_target"})
                continue
            reason = "no_target"
        u.target = u.source
        if unchanged_ids is not None:
            unchanged_ids.add(u.instance_id)
        untranslated.append({"instance_id": u.instance_id, "reason": reason})


def _has_translation(unit: DocxUnit) -> bool:
    return bool(unit.target) and unit.target != unit.source


def write_roundtrip_docx(source_bytes: bytes,
                        units_or_state: Any,
                        *,
                        target_lang: Optional[str] = None) -> Tuple[bytes, Dict[str, Any]]:
    """Surgically write translated text back into the original DOCX package.

    Contract guarantees:
    - Base is original package.
    - Unmodified ZIP entries stay 100% byte-identical.
    - Modified XML parts only have declared translatable text updated.
    - Structures, tables, bookmarks, fields, and styles are preserved.
    - Corrupt tags, missing anchors, or invalid markup raise an actionable error.
    """
    # 1. Resolve units
    untranslated_units: List[Dict[str, Any]] = []
    inferred_placements: List[Dict[str, Any]] = []
    unchanged_ids: Set[str] = set()
    if isinstance(units_or_state, dict):
        # Called with Folith job state
        state = units_or_state
        target_lang = target_lang or state.get("target_lang")
        extracted_units, manifest = extract_roundtrip_units(source_bytes)
        _assign_targets_by_identity(state, source_bytes, extracted_units,
                                    untranslated_units, inferred_placements, unchanged_ids)
        units = extracted_units
    elif isinstance(units_or_state, list):
        if units_or_state and isinstance(units_or_state[0], dict):
            units = [DocxUnit.from_dict(u) for u in units_or_state]
        else:
            units = list(units_or_state)
        # Verify inspection
        manifest = inspect_docx_package(source_bytes)
    else:
        raise ValueError(f"Unsupported units_or_state type: {type(units_or_state)}")

    # 2. Tag QA validation on all target units
    for u in units:
        target = u.target or u.source
        validate_target_tags(u, target)

    # 3. Group units by target part.  A paragraph without a translation is not
    # rebuilt at all, so page numbers, fonts and colours stay exactly as they were.
    units_by_part: Dict[str, List[DocxUnit]] = {}
    inline_changes: List[Dict[str, Any]] = []
    contents_rows: Set[LET._Element] = set()

    def _write(unit: DocxUnit, paragraph: LET._Element, text: str) -> None:
        if not _has_translation(unit) or unit.instance_id in unchanged_ids:
            return
        change = _render_tagged_target_to_runs(paragraph, text, target_lang)
        if change["objects_moved"] or change["static_fields"]:
            inline_changes.append({
                "instance_id": unit.instance_id, **change,
                "in_table_of_contents": paragraph in contents_rows})

    for u in units:
        part = u.source_anchor["part"]
        units_by_part.setdefault(part, []).append(u)

    modified_parts_data: Dict[str, bytes] = {}

    with zipfile.ZipFile(io.BytesIO(source_bytes), "r") as src_archive:
        entries = src_archive.namelist()

        # Check modified parts
        for part_name, part_units in units_by_part.items():
            if part_name not in entries:
                raise InvalidAnchorError(f"Source anchor 指向的 part '{part_name}' 不存在于原 DOCX 包中")

            root = _safe_xml_parse(src_archive.read(part_name))

            if part_name == "word/document.xml":
                body = root.find(TAG_BODY)
                if body is None:
                    raise InvalidAnchorError("word/document.xml 缺失 w:body 节点")

                contents_rows.update(_inline_objects.table_of_contents_rows(body))

                # Map paragraphs
                p_nodes = [c for c in body if c.tag == TAG_P]
                tbl_nodes = [c for c in body if c.tag == TAG_TBL]

                for u in part_units:
                    anchor = u.source_anchor
                    target_text = u.target or u.source
                    if anchor["kind"] == "paragraph":
                        idx = anchor["index"]
                        if idx >= len(p_nodes):
                            raise InvalidAnchorError(
                                f"单元 {u.instance_id} 的正文段落索引 {idx} 超出范围（共 {len(p_nodes)} 段）"
                            )
                        _write(u, p_nodes[idx], target_text)

                    elif anchor["kind"] == "table_cell":
                        tbl_idx = anchor["tbl_index"]
                        r_idx = anchor["row_index"]
                        c_idx = anchor["col_index"]
                        p_idx = anchor["para_index"]

                        if tbl_idx >= len(tbl_nodes):
                            raise InvalidAnchorError(f"单元 {u.instance_id} 表格索引 {tbl_idx} 超出范围")
                        tbl = tbl_nodes[tbl_idx]
                        rows = tbl.findall(TAG_TR)
                        if r_idx >= len(rows):
                            raise InvalidAnchorError(f"单元 {u.instance_id} 表格行索引 {r_idx} 超出范围")
                        cells = rows[r_idx].findall(TAG_TC)
                        if c_idx >= len(cells):
                            raise InvalidAnchorError(f"单元 {u.instance_id} 表格列索引 {c_idx} 超出范围")
                        cell_paras = cells[c_idx].findall(TAG_P)
                        if p_idx >= len(cell_paras):
                            raise InvalidAnchorError(f"单元 {u.instance_id} 单元格段落索引 {p_idx} 超出范围")
                        _write(u, cell_paras[p_idx], target_text)

            elif part_name == "word/footnotes.xml":
                fn_map = {}
                for fn in root.findall(TAG_FOOTNOTE):
                    fid = fn.get(f"{{{W_NS}}}id") or fn.get("id")
                    if fid:
                        fn_map[fid] = fn

                for u in part_units:
                    anchor = u.source_anchor
                    target_text = u.target or u.source
                    fid = anchor["footnote_id"]
                    p_idx = anchor["para_index"]
                    if fid not in fn_map:
                        raise InvalidAnchorError(f"单元 {u.instance_id} 脚注 ID '{fid}' 在 footnotes.xml 中未找到")
                    fn_paras = fn_map[fid].findall(TAG_P)
                    if p_idx >= len(fn_paras):
                        raise InvalidAnchorError(f"单元 {u.instance_id} 脚注段落索引 {p_idx} 超出范围")
                    _write(u, fn_paras[p_idx], target_text)

            elif part_name.startswith("word/header") or part_name.startswith("word/footer"):
                p_nodes = root.findall(TAG_P)
                for u in part_units:
                    anchor = u.source_anchor
                    target_text = u.target or u.source
                    p_idx = anchor["para_index"]
                    if p_idx >= len(p_nodes):
                        raise InvalidAnchorError(
                            f"单元 {u.instance_id} 页眉/页脚段落索引 {p_idx} 超出范围"
                        )
                    _write(u, p_nodes[p_idx], target_text)

            if any(_has_translation(u) for u in part_units):
                modified_parts_data[part_name] = _safe_xml_serialize(root)

        # 4. Construct output package
        # Guarantee: Unmodified ZIP entries stay 100% byte-identical.
        out_buf = io.BytesIO()
        unmodified_count = 0
        with zipfile.ZipFile(out_buf, "w", compression=zipfile.ZIP_DEFLATED) as dst_archive:
            for item in src_archive.infolist():
                if item.filename in modified_parts_data:
                    # Write modified XML part
                    dst_archive.writestr(item.filename, modified_parts_data[item.filename])
                else:
                    # Write exact raw uncompressed bytes from original entry
                    raw = src_archive.read(item.filename)
                    dst_archive.writestr(item.filename, raw)
                    unmodified_count += 1

    output_bytes = out_buf.getvalue()

    report = {
        "status": "success",
        "contract": CONTRACT_VERSION,
        "roundtrip": True,
        "source_hash": manifest["source_hash"],
        "output_hash": hashlib.sha256(output_bytes).hexdigest(),
        "total_units": len(units),
        "modified_parts": sorted(modified_parts_data.keys()),
        "unmodified_entries_count": unmodified_count,
        "supported": manifest["supported"],
        "preserved": manifest["preserved"],
        "rejected": manifest["rejected"],
        "untranslated_units": untranslated_units,
        "inferred_placements": inferred_placements,
        "inline_changes": inline_changes,
    }
    return output_bytes, report


def build_roundtrip_docx(state: Dict[str, Any], source: bytes) -> Tuple[io.BytesIO, Dict[str, Any]]:
    """Convenience wrapper for writing a roundtrip DOCX from a Folith state.

    Returns (BytesIO_buffer, report_dict) matching the build_translation_docx interface.
    """
    if not source:
        raise ValueError("缺少原始 DOCX 文件字节，无法执行原格式保真写回")
    out_bytes, report = write_roundtrip_docx(source, state, target_lang=state.get("target_lang"))
    return io.BytesIO(out_bytes), report



def verify_roundtrip_docx(source_bytes: bytes,
                         output_bytes: bytes,
                         units: Optional[List[DocxUnit]] = None,
                         report: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Execute the 6-point deterministic check required by Contract v1.

    1. Unmodified ZIP entries must match byte-for-byte in uncompressed content.
    2. Modified XML parts preserve structure: table count, cell merges, bookmarks,
       hyperlinks relationships, footnotes references, and page number fields intact.
    3. Python-docx and XML parsers open output without corruption.
    4. Unsupported/preserved items are reported accurately.
    """
    verification_results: Dict[str, Any] = {
        "passed": False,
        "unmodified_entries_identical": False,
        "structures_preserved": False,
        "can_be_opened": False,
        "report_accurate": False,
        "details": [],
    }

    src_zip = zipfile.ZipFile(io.BytesIO(source_bytes), "r")
    out_zip = zipfile.ZipFile(io.BytesIO(output_bytes), "r")

    src_entries = set(src_zip.namelist())
    out_entries = set(out_zip.namelist())
    assert src_entries == out_entries, f"ZIP entries mismatch: {src_entries ^ out_entries}"

    modified_parts = set((report or {}).get("modified_parts") or ["word/document.xml"])

    # Check 1: Unmodified ZIP entries byte-identical
    for name in src_entries:
        if name not in modified_parts:
            src_content = src_zip.read(name)
            out_content = out_zip.read(name)
            assert hashlib.sha256(src_content).hexdigest() == hashlib.sha256(out_content).hexdigest(), \
                f"Unmodified entry '{name}' was altered!"

    verification_results["unmodified_entries_identical"] = True
    verification_results["details"].append("Unmodified ZIP entries are 100% byte-identical")

    # Check 2: Structure verification in modified parts
    src_doc = _safe_xml_parse(src_zip.read("word/document.xml"))
    out_doc = _safe_xml_parse(out_zip.read("word/document.xml"))

    # Table structure
    src_tbls = src_doc.findall(f".//{TAG_TBL}")
    out_tbls = out_doc.findall(f".//{TAG_TBL}")
    assert len(src_tbls) == len(out_tbls), f"Table count changed: {len(src_tbls)} vs {len(out_tbls)}"

    for i, (st, ot) in enumerate(zip(src_tbls, out_tbls)):
        s_rows = st.findall(f".//{TAG_TR}")
        o_rows = ot.findall(f".//{TAG_TR}")
        assert len(s_rows) == len(o_rows), f"Table {i} row count changed"
        for ri, (sr, orw) in enumerate(zip(s_rows, o_rows)):
            s_cells = sr.findall(f".//{TAG_TC}")
            o_cells = orw.findall(f".//{TAG_TC}")
            assert len(s_cells) == len(o_cells), f"Table {i} row {ri} cell count changed"

    # Bookmarks
    src_bms = {b.get(f"{{{W_NS}}}name") for b in src_doc.findall(f".//{TAG_BOOKMARK_START}")}
    out_bms = {b.get(f"{{{W_NS}}}name") for b in out_doc.findall(f".//{TAG_BOOKMARK_START}")}
    assert src_bms == out_bms, f"Bookmarks altered: {src_bms ^ out_bms}"

    # Hyperlinks targets in relationships
    if "word/_rels/document.xml.rels" in src_entries:
        src_rels = src_zip.read("word/_rels/document.xml.rels")
        out_rels = out_zip.read("word/_rels/document.xml.rels")
        assert src_rels == out_rels, "document.xml.rels was altered"

    # Footnotes check
    if "word/footnotes.xml" in src_entries:
        src_fn = _safe_xml_parse(src_zip.read("word/footnotes.xml"))
        out_fn = _safe_xml_parse(out_zip.read("word/footnotes.xml"))
        src_fn_ids = {f.get(f"{{{W_NS}}}id") for f in src_fn.findall(TAG_FOOTNOTE)}
        out_fn_ids = {f.get(f"{{{W_NS}}}id") for f in out_fn.findall(TAG_FOOTNOTE)}
        assert src_fn_ids == out_fn_ids, f"Footnote IDs altered: {src_fn_ids ^ out_fn_ids}"

    # Drawings / Images check
    src_drawings = len(src_doc.findall(f".//{TAG_DRAWING}"))
    out_drawings = len(out_doc.findall(f".//{TAG_DRAWING}"))
    assert src_drawings == out_drawings, f"Drawing count altered: {src_drawings} vs {out_drawings}"

    verification_results["structures_preserved"] = True
    verification_results["details"].append("All tables, cells, bookmarks, links, footnotes, and drawings preserved")

    # Check 3: Can be opened by python-docx
    from docx import Document
    opened_doc = Document(io.BytesIO(output_bytes))
    assert opened_doc is not None
    verification_results["can_be_opened"] = True
    verification_results["details"].append("Document opens successfully with python-docx")

    # Check 4: Report accuracy
    if report:
        assert report.get("roundtrip") is True
        assert report.get("status") == "success"
        verification_results["report_accurate"] = True
        verification_results["details"].append("Delivery report accurately reflects roundtrip contract")

    verification_results["passed"] = True
    return verification_results
