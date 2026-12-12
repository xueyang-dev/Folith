"""Project style guide asset: normalization, import/export, prompts and checks (#477)."""
from __future__ import annotations

import io

from folith import project_style as style


def test_empty_guide_has_every_optional_field():
    guide = style.empty_style_guide()
    assert guide["register"] == "" and guide["person"] == ""
    assert guide["banned_words"] == [] and guide["free_notes"] == ""
    assert set(guide) >= set(style.STYLE_GUIDE_FIELDS) | {"banned_words", "free_notes"}


def test_normalize_accepts_chinese_and_english_aliases():
    guide = style.normalize_style_guide({
        "语域": "正式书面语",
        "person": "第三人称",
        "标点": "使用中文全角标点",
        "数字与单位": "千分位",
        "citation format": "APA",
        "禁用词": "进行\n一个，thing",
        "其他": "保留作者自己的术语。",
    })
    assert guide["register"] == "正式书面语"
    assert guide["person"] == "第三人称"
    assert guide["punctuation"] == "使用中文全角标点"
    assert guide["numbers_units"] == "千分位"
    assert guide["citation"] == "APA"
    assert guide["banned_words"] == ["进行", "一个", "thing"]
    assert guide["free_notes"] == "保留作者自己的术语。"


def test_markdown_import_reads_named_sections_and_keeps_unknown_content():
    markdown = """# 项目风格指南

## 语域
正式、克制。

## 人称
第三人称有限视角。

## 标点
中文全角标点；引号使用「」。

## 数字与单位
千分位；单位用半角。

## 引文格式
APA 7。

## 禁用词
- 进行
- 一个

## 附录：作者偏好
作者坚持保留原作的破折号。
"""
    result = style.import_markdown(markdown)
    assert result.guide["register"] == "正式、克制。"
    assert result.guide["person"] == "第三人称有限视角。"
    assert result.guide["banned_words"] == ["进行", "一个"]
    assert "作者坚持保留原作的破折号。" in result.guide["free_notes"]
    assert any(w.startswith("unrecognized_section:") for w in result.warnings)


def test_markdown_import_preserves_preamble_as_free_notes():
    result = style.import_markdown("作者说明：保持短句。\n\n## 语域\n正式。")
    assert result.guide["register"] == "正式。"
    assert "作者说明：保持短句。" in result.guide["free_notes"]
    assert "preamble" in result.warnings


def test_markdown_without_recognized_sections_becomes_free_notes():
    result = style.import_markdown("Just free-form guidance.\nNo headings here.")
    assert result.guide["free_notes"] == "Just free-form guidance.\nNo headings here."
    assert "no_recognized_sections" in result.warnings
    assert "free_notes_only" in result.warnings


def test_markdown_export_roundtrips_structure():
    guide = style.normalize_style_guide({
        "register": "正式", "person": "第三人称", "punctuation": "全角",
        "numbers_units": "千分位", "citation": "APA",
        "banned_words": ["进行", "一个"], "free_notes": "保留作者术语。",
    })
    text = style.export_markdown(guide)
    assert text.startswith("# 项目风格指南")
    assert "## 禁用词" in text and "- 进行" in text
    result = style.import_markdown(text)
    assert result.guide == guide


def test_docx_import_reads_headings_and_bullets():
    from docx import Document

    document = Document()
    document.add_heading("项目风格指南", level=1)
    document.add_heading("语域", level=2)
    document.add_paragraph("正式、克制。")
    document.add_heading("禁用词", level=2)
    document.add_paragraph("进行", style="List Bullet")
    document.add_heading("附录", level=2)
    document.add_paragraph("保留作者原注。")
    payload = io.BytesIO()
    document.save(payload)
    result = style.import_docx(payload.getvalue())
    assert result.guide["register"] == "正式、克制。"
    assert result.guide["banned_words"] == ["进行"]
    assert "保留作者原注。" in result.guide["free_notes"]
    assert result.source_kind == "docx"


def test_prompt_block_is_bounded_and_stable():
    guide = style.normalize_style_guide({
        "register": "正式" * 2000,
        "banned_words": ["进行"],
    })
    first = style.prompt_block(guide)
    second = style.prompt_block(dict(reversed(list(guide.items()))))
    assert first == second
    assert len(first) <= style.MAX_PROMPT_CHARS
    assert first.startswith("【项目风格指南】")
    assert "禁用词：进行" in first
    assert style.prompt_block(style.empty_style_guide()) == ""


def test_banned_word_check_is_actionable_with_rule_source():
    guide = style.normalize_style_guide({"banned_words": ["进行", "thing"]})
    findings = style.check_style_guide(
        "We need to do this thing.", "我们需要进行这项操作。", guide, 3)
    by_kind = {f["kind"]: f for f in findings}
    banned = by_kind["project_style_banned_word"]
    assert banned["severity"] == "actionable"
    assert banned["segment_index"] == 3
    assert banned["rule_source"] == "项目风格指南 · 禁用词"
    assert "进行" in banned["target_span"]
    assert banned["reason"]


def test_number_thousands_check_follows_the_guide():
    guide = style.normalize_style_guide({"numbers_units": "数字使用千分位"})
    findings = style.check_style_guide(
        "There were 12345 visitors.", "共有12345名访客。", guide)
    assert [f["kind"] for f in findings] == ["project_style_number_format"]
    assert findings[0]["target_span"] == "12345"
    assert "千分位" in findings[0]["rule_source"]
    # Already formatted / a four-digit year is not flagged.
    assert style.check_style_guide(
        "There were 12,345 visitors.", "共有12,345名访客。", guide) == []
    assert style.check_style_guide("In 2024.", "2024年。", guide) == []


def test_number_fullwidth_and_halfwidth_checks():
    fullwidth = style.normalize_style_guide({"numbers_units": "全角数字"})
    assert style.check_style_guide("42", "42", fullwidth)
    assert style.check_style_guide("42", "４２", fullwidth) == []
    halfwidth = style.normalize_style_guide({"numbers_units": "半角数字"})
    assert style.check_style_guide("42", "４２", halfwidth)
    assert style.check_style_guide("42", "42", halfwidth) == []


def test_no_guide_or_unconfigured_numbers_produces_no_findings():
    assert style.check_style_guide("12345", "12345", style.empty_style_guide()) == []
    guide = style.normalize_style_guide({"numbers_units": "单位用中文"})
    assert style.check_style_guide("12345", "12345", guide) == []


def test_check_batch_offsets_segment_index():
    guide = style.normalize_style_guide({"banned_words": ["进行"]})
    findings = style.check_batch(
        ["a", "b"], ["我们需要进行。", "正常。"], guide, first_index=10)
    assert [f["segment_index"] for f in findings] == [10]
