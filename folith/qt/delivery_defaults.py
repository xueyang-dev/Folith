"""设置里的「交付文件」默认值：和译前准备同一种行、同一种格式块。"""
from __future__ import annotations

from PySide6.QtWidgets import QWidget

from . import components, i18n
from .format_chips import ChipRow, FormatChip

#: 每一行：标题，然后是（属性名, 配置字段, 默认值, 块上的字, 颜色取哪种格式, 完整名称, 说明）。
ROWS = (
    ("译文", (
        ("deliver_plain_box", "deliver_plain_docx", True, "DOCX", "", "纯译文 DOCX", ""),
        ("deliver_pdf_box", "deliver_pdf", False, "PDF", "", "译文 PDF", ""),
        ("deliver_epub_box", "deliver_epub", False, "EPUB", "", "EPUB 电子书", ""))),
    ("双语对照", (
        ("deliver_bilingual_box", "deliver_bilingual_docx", True, "DOCX", "", "双语对照 DOCX", ""),
        ("deliver_bilingual_epub_box", "deliver_bilingual_epub", False, "EPUB", "",
         "双语对照 EPUB", "实验功能：每段原文在上、译文在下交替排版，保留图片与章节目录，支持阅读器"
         "调整字号；默认关闭，尚未经实机阅读器验收。"))),
    ("保留原格式", (
        ("deliver_original_docx_box", "deliver_original_docx", False, "DOCX", "", "原格式译文 DOCX",
         "仅 DOCX 任务可用：在原 DOCX 文件上写回译文，保留样式、表格与页眉页脚。"),
        ("deliver_original_pdf_box", "deliver_original_pdf", False, "PDF", "", "原排版译文 PDF",
         "仅 PDF 任务可用：按原文件的版式重建译文页面。"),
        ("deliver_markdown_box", "deliver_markdown", False, "MD", "", "Markdown（原格式）",
         "仅 Markdown 任务可用：保留标题层级、列表、链接与行内代码，只替换可译文本。"))),
    ("语言资产", (
        ("deliver_terms_box", "deliver_terms_xlsx", True, "术语表", "XLSX", "术语表 XLSX", ""),
        ("deliver_evidence_box", "deliver_evidence", True, "JSONL", "", "段落证据 JSONL", ""))),
)


class DeliveryDefaults(components.FormGroup):
    """``chips`` 的键就是设置窗口上的属性名（保存时按它们取值）。"""

    def __init__(self, config, parent: QWidget | None = None) -> None:
        super().__init__(i18n.tr('交付文件'), parent=parent)
        self.chips: dict[str, FormatChip] = {}
        for title, cells in ROWS:
            row = ChipRow()
            for name, field, default, text, fmt, full, tip in cells:
                label = text if text in ("DOCX", "PDF", "EPUB", "MD", "JSONL") else i18n.tr(text)
                if name == "deliver_bilingual_epub_box":
                    label = i18n.tr('{v0} 实验', v0=label)
                chip = FormatChip(label, fmt or text)
                chip.setChecked(bool(getattr(config, field, default)))
                chip.setAccessibleName(i18n.tr(full))
                chip.setToolTip("\n".join(part for part in (i18n.tr(full), tip and i18n.tr(tip))
                                          if part))
                self.chips[name] = row.add(chip)
            line = self.add_row(components.FormRow(i18n.tr(title), row))
            if title == "保留原格式":
                # 默认值在选文件之前就定了：导入别的格式时不会产出，这里先说清楚。
                line.set_hint(i18n.tr('只在原文就是这种格式时生成'))
