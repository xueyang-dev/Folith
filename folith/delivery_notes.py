"""Delivery notes moved out of ``core.py`` (big-file ratchet).

The two helpers translate renderer reports into the one-line notes shown in the
delivery manifest; they have no dependencies on core.
"""
from __future__ import annotations


def _original_layout_notes(report) -> list:
    """把原排版 PDF 渲染报告里的缺口翻译成给用户看的一句话提示。

    这些缺口在 PDF 里都有记录（original_layout_report.json），但没人会去翻
    交付包里的 JSON：缺字形、未完成区域这类"产物已生成但有已知损失"的情况，
    必须出现在交付清单和冻结通知里，而不是静默交给用户。
    """
    totals = report.get("totals") or {}
    notes = []
    missing_slots = totals.get("missing_glyph_slots") or 0
    if missing_slots:
        notes.append(
            f"原排版 PDF：{missing_slots} 个段落在系统字体中找不到目标文字的字形，"
            "这些文字可能显示为空框（详见 original_layout_report.json 的 missing_glyphs）。")
    unfinished = totals.get("unfinished") or 0
    if unfinished:
        notes.append(
            f"原排版 PDF：{unfinished} 处源文位置未能完成替换，已在页面原处标注"
            "（详见 original_layout_report.json 的 unfinished）。")
    overflow = totals.get("overflow") or 0
    if overflow:
        notes.append(
            f"原排版 PDF：{overflow} 处译文超出源文位置的范围，可能挤到相邻内容"
            "（详见 original_layout_report.json 的 pages[].overflow）。")
    return notes


def _original_format_docx_notes(report):
    """Content the write-back kept but did not translate, in plain words.

    Preserved objects (text boxes, comments, formulas, ...) and units that had
    no translation are shown in the delivery manifest and freeze notice rather
    than left for the user to discover in Word.
    """
    notes = []
    for item in report.get("preserved") or []:
        if item.get("kind") in ("textbox", "comment", "formula"):
            notes.append(
                f"原格式 DOCX：{item.get('count')} 处{item.get('label')}原样保留、"
                "未翻译（详见 original_format_report.json 的 preserved）。")
    untranslated = report.get("untranslated_units") or []
    if untranslated:
        notes.append(
            f"原格式 DOCX：{len(untranslated)} 个单元没有译文，保留了原文"
            "（详见 original_format_report.json 的 untranslated_units）。")
    for item in report.get("rejected") or []:
        notes.append(
            f"原格式 DOCX：{item.get('label') or item.get('kind')}未处理"
            "（详见 original_format_report.json 的 rejected）。")
    return notes
