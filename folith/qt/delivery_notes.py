"""Render structured/legacy delivery renderer notes in the current UI language."""
from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List

from .. import delivery_notes as _notes
from . import i18n

_DOCX_KIND_KEYS = {
    "textbox": "文本框",
    "comment": "批注",
    "formula": "公式",
}
_DOCX_FAILED_KEYS = {
    "track_changes": "原格式 DOCX 没有生成：源文档里有未接受的修订。请先在 Word 中接受修订，再重新导入。",
    "tags": "原格式 DOCX 没有生成：译文里的格式标记不完整，或与原文对不上。请检查标记后重试。",
    "structure": "原格式 DOCX 没有生成：译文段落与原文档对应不上，无法写回。",
    "source": "原格式 DOCX 没有生成：原始 DOCX 文件损坏或无法读取。请重新导入源文件。",
    "other": "原格式 DOCX 没有生成：写回时出错。原因见交付清单 delivery_manifest.json。",
}
_LEGACY_KIND = {
    "文本框": "textbox",
    "批注": "comment",
    "公式": "formula",
    "图片与图形": "image",
    "动态字段": "field",
}


def _render_record(record: Dict[str, Any]) -> str:
    code = str(record.get("code") or "")
    params = record.get("params") if isinstance(record.get("params"), dict) else {}
    if code == _notes.ORIGINAL_LAYOUT_EMPTY:
        return i18n.tr(
            "原排版 PDF 未生成：写入 0 段，未定位 {v0} 段。"
            "请改用纯译文 PDF（translation.pdf）或双语 DOCX（bilingual.docx），"
            "并检查扫描件识别定位。", v0=int(params.get("unresolved") or 0))
    if code == _notes.ORIGINAL_LAYOUT_PARTIAL:
        placed = int(params.get("placed") or 0)
        if int(params.get("slots") or 0) <= 0:
            return i18n.tr(
                "原排版 PDF：写入 {v0} 段；未定位 {v1} 段；"
                "{v2} 处译文未能完整放入源文位置"
                "（详见 original_layout_report.json 的 unfinished 与 pages）。",
                v0=placed, v1=int(params.get("unresolved") or 0),
                v2=int(params.get("unfinished") or 0))
        return i18n.tr(
            "原排版 PDF：写入 {v0}/{v1} 段；未定位 {v2} 段；"
            "{v3} 处译文未能完整放入源文位置"
            "（详见 original_layout_report.json 的 unfinished 与 pages）。",
            v0=placed, v1=int(params.get("slots") or 0),
            v2=int(params.get("unresolved") or 0),
            v3=int(params.get("unfinished") or 0))
    if code == _notes.ORIGINAL_LAYOUT_MISSING_GLYPHS:
        return i18n.tr(
            "原排版 PDF：缺字形 {v0} 处"
            "（{v0} 个段落在系统字体中找不到目标文字的字形，可能显示为空框；"
            "详见 original_layout_report.json 的 missing_glyphs）。",
            v0=int(params.get("count") or 0))
    if code == _notes.ORIGINAL_LAYOUT_UNFINISHED:
        return i18n.tr(
            "原排版 PDF：{v0} 处源文位置未能完成替换，已在页面原处标注"
            "（详见 original_layout_report.json 的 unfinished）。",
            v0=int(params.get("count") or 0))
    if code == _notes.ORIGINAL_LAYOUT_OVERFLOW:
        return i18n.tr(
            "原排版 PDF：{v0} 处译文超出源文位置的范围，可能挤到相邻内容"
            "（详见 original_layout_report.json 的 pages[].overflow）。",
            v0=int(params.get("count") or 0))
    if code == _notes.ORIGINAL_FORMAT_DOCX_PRESERVED:
        kind = str(params.get("kind") or "")
        label = i18n.tr(_DOCX_KIND_KEYS.get(kind, kind))
        return i18n.tr(
            "原格式 DOCX：{v0} 处{v1}原样保留、未翻译"
            "（详见 original_format_report.json 的 preserved）。",
            v0=int(params.get("count") or 0), v1=label)
    if code == _notes.ORIGINAL_FORMAT_DOCX_UNTRANSLATED:
        return i18n.tr(
            "原格式 DOCX：{v0} 个单元没有译文，保留了原文"
            "（详见 original_format_report.json 的 untranslated_units）。",
            v0=int(params.get("count") or 0))
    if code == _notes.ORIGINAL_FORMAT_DOCX_REJECTED:
        kind = str(params.get("kind") or "")
        label = i18n.tr(_DOCX_KIND_KEYS.get(kind, kind))
        return i18n.tr(
            "原格式 DOCX：{v0}未处理"
            "（详见 original_format_report.json 的 rejected）。", v0=label)
    if code == _notes.EPUB_INFERRED_LINKS:
        count = int(params.get("count") or 0)
        if count <= 0:
            return ""
        return i18n.tr(
            "EPUB：有 {v0} 处正文链接的位置是推定的，已放在段末，请核对。",
            v0=count,
        )
    if code == _notes.MARKDOWN_EXPORT_FALLBACK:
        parts: List[str] = []
        dropped_styles = int(params.get("dropped_styles") or 0)
        appended_links = int(params.get("appended_links") or 0)
        dropped_code = int(params.get("dropped_code") or 0)
        dropped_hardbreaks = int(params.get("dropped_hardbreaks") or 0)
        if dropped_styles:
            parts.append(i18n.tr("{v0} 处强调没有保留", v0=dropped_styles))
        if appended_links:
            parts.append(i18n.tr("{v0} 处链接放在段末", v0=appended_links))
        if dropped_code:
            parts.append(i18n.tr("{v0} 处行内代码未出现在译文中", v0=dropped_code))
        if dropped_hardbreaks:
            parts.append(i18n.tr("{v0} 处强制换行未保留", v0=dropped_hardbreaks))
        if not parts:
            return ""
        sep = "，" if i18n.language().startswith("zh") else ", "
        return i18n.tr("Markdown：{v0}，请核对。", v0=sep.join(parts))
    if code == _notes.MARKDOWN_LEGACY_FOOTNOTES_UNTRANSLATED:
        count = int(params.get("count") or 0)
        if count <= 0:
            return ""
        return i18n.tr(
            "Markdown：旧任务有 {v0} 条脚注当时未导入，导出时已保留原文、未翻译。",
            v0=count,
        )
    if code == _notes.MARKDOWN_LEGACY_FOOTNOTE_REFS_UNRESTORED:
        count = int(params.get("count") or 0)
        if count <= 0:
            return ""
        return i18n.tr(
            "Markdown：旧任务有 {v0} 处段落的脚注标记与译文数量对不上，未自动还原，请核对。",
            v0=count,
        )
    if code == _notes.ORIGINAL_FORMAT_DOCX_INFERRED:
        return i18n.tr(
            "原格式 DOCX：{v0} 处链接和 {v1} 处脚注的位置是推定的，请核对"
            "（详见 original_format_report.json 的 inferred_placements）。",
            v0=int(params.get("links") or 0), v1=int(params.get("footnotes") or 0))
    if code == _notes.ORIGINAL_FORMAT_DOCX_OBJECTS_MOVED:
        return i18n.tr(
            "原格式 DOCX：{v0} 处图片、公式等内容原本夹在句子中间，已移到段末，请核对"
            "（详见 original_format_report.json 的 inline_changes）。",
            v0=int(params.get("count") or 0))
    if code == _notes.ORIGINAL_FORMAT_DOCX_STATIC_FIELDS:
        return i18n.tr(
            "原格式 DOCX：{v0} 处自动编号或交叉引用变成了普通文字，不再自动更新，请核对"
            "（详见 original_format_report.json 的 inline_changes）。",
            v0=int(params.get("count") or 0))
    if code == _notes.ORIGINAL_FORMAT_DOCX_FAILED:
        reason = str(params.get("reason") or "")
        return i18n.tr(_DOCX_FAILED_KEYS.get(reason, _DOCX_FAILED_KEYS["other"]))
    if code == _notes.ORIGINAL_TABULAR_UNTRANSLATED:
        count = int(params.get("count") or 0)
        if count <= 0:
            return ""
        return i18n.tr(
            "原格式表格：{v0} 个单元没有译文，保留了原文"
            "（详见 tabular_export_report.json 的 untranslated_unit_ids）。",
            v0=count,
        )
    # New unknown codes are not shown: the default producer only emits known
    # codes.  Legacy plain text is handled separately below.
    return ""


def _legacy_records(text: str) -> List[Dict[str, Any]]:
    """Split old Chinese note strings into every recognized record."""
    value = str(text or "")
    records: List[Dict[str, Any]] = []
    empty = re.search(
        r"原排版 PDF(?:\s+没有写入任何译文（写入 0 段；未定位 (\d+) 段）"
        r"|：写入 0 段；未定位 (\d+) 段)", value)
    if empty:
        unresolved = next((int(group) for group in empty.groups() if group), 0)
        records.append(_notes.note(_notes.ORIGINAL_LAYOUT_EMPTY,
                                   unresolved=unresolved))
    partial = re.search(r"原排版 PDF：写入 (\d+)/(\d+) 段", value)
    if not partial:
        single = re.search(r"原排版 PDF：写入 (\d+) 段", value)
        if single and int(single.group(1)) > 0:
            partial = single
    if partial:
        unresolved = re.search(r"未定位 (\d+) 段", value)
        unfinished = re.search(r"(\d+) 处译文未能完整放入", value)
        placed = int(partial.group(1))
        slots = int(partial.group(2)) if partial.re.groups > 1 else 0
        records.append(_notes.note(
            _notes.ORIGINAL_LAYOUT_PARTIAL, placed=placed, slots=slots,
            unresolved=int(unresolved.group(1)) if unresolved else 0,
            unfinished=int(unfinished.group(1)) if unfinished else 0))
    missing = re.search(
        r"缺字形 (\d+) 处|(\d+) 个段落在系统字体中找不到", value)
    if missing:
        count = next((int(group) for group in missing.groups() if group), 0)
        records.append(_notes.note(
            _notes.ORIGINAL_LAYOUT_MISSING_GLYPHS, count=count))
    unfinished = re.search(r"(\d+) 处源文位置未能完成替换", value)
    if unfinished:
        records.append(_notes.note(
            _notes.ORIGINAL_LAYOUT_UNFINISHED, count=int(unfinished.group(1))))
    overflow = re.search(r"(\d+) 处译文超出源文位置", value)
    if overflow:
        records.append(_notes.note(
            _notes.ORIGINAL_LAYOUT_OVERFLOW, count=int(overflow.group(1))))
    preserved = re.search(r"原格式 DOCX：(\d+) 处(.+?)原样保留", value)
    if preserved:
        records.append(_notes.note(
            _notes.ORIGINAL_FORMAT_DOCX_PRESERVED,
            count=int(preserved.group(1)),
            kind=_LEGACY_KIND.get(preserved.group(2), preserved.group(2))))
    untranslated = re.search(r"原格式 DOCX：(\d+) 个单元没有译文", value)
    if untranslated:
        records.append(_notes.note(
            _notes.ORIGINAL_FORMAT_DOCX_UNTRANSLATED,
            count=int(untranslated.group(1))))
    rejected = re.search(r"原格式 DOCX：(.+?)未处理", value)
    if rejected:
        records.append(_notes.note(
            _notes.ORIGINAL_FORMAT_DOCX_REJECTED,
            kind=_LEGACY_KIND.get(rejected.group(1), rejected.group(1))))
    return records


def render_note(note: Any) -> str:
    """Render one record; legacy known strings are localized, unknown raw kept."""
    if isinstance(note, dict):
        return _render_record(note)
    text = str(note or "")
    records = _legacy_records(text)
    if records:
        return "\n".join(filter(None, (_render_record(item) for item in records)))
    return text


def render_notes(notes: Iterable[Any]) -> List[str]:
    """Render and deduplicate a note list for the current language."""
    rendered: List[str] = []
    for note in notes or ():
        text = render_note(note)
        if text and text not in rendered:
            rendered.append(text)
    return rendered


__all__ = ["render_note", "render_notes"]
