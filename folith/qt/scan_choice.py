"""Prepare-page choice for a scanned PDF whose embedded text layer is uncertain.

The card shows a short sample of the same passage from the embedded layer and
from a fresh local OCR reading, then asks which one the task should use.  It
extends the shared issue card and reuses the radio and quote-block components;
the panel maps the choice to the task's ``ocr_mode``.
"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QButtonGroup, QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from . import i18n, style as style_module, theme as theme_module
from .advanced_settings import SettingRadio
from .followup_panel import IssueCard


class ScanChoiceCard(IssueCard):
    """Visible question: embedded text layer or re-recognition."""

    choiceChanged = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(tone="warning", collapsible=False, parent=parent)
        self.set_title(i18n.tr('扫描文字层可能有错字'))
        self.set_summary(i18n.tr(
            '请对照同一段文字的两种识别结果，选择使用哪一种。'))
        space = theme_module.SPACE

        samples = QHBoxLayout()
        self.body.addLayout(samples)
        samples.setContentsMargins(0, 0, 0, 0)
        samples.setSpacing(space["sm"])
        self.layer_caption = QLabel(i18n.tr('文件内嵌文字'))
        self.ocr_caption = QLabel(i18n.tr('本机 OCR 识别'))
        self.layer_sample = QLabel("")
        self.ocr_sample = QLabel("")
        for caption, sample in ((self.layer_caption, self.layer_sample),
                                (self.ocr_caption, self.ocr_sample)):
            box = QFrame()
            box.setObjectName("approvalQuoteBlock")
            column = QVBoxLayout(box)
            column.setContentsMargins(space["sm"], space["xs"],
                                      space["sm"], space["xs"])
            column.setSpacing(space["xxs"])
            caption.setObjectName("rowHint")
            column.addWidget(caption)
            sample.setWordWrap(True)
            sample.setTextFormat(Qt.TextFormat.PlainText)
            sample.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
            style_module.set_text_role(sample, "body")
            column.addWidget(sample)
            samples.addWidget(box, 1)

        choices = QVBoxLayout()
        self.body.addLayout(choices)
        choices.setContentsMargins(0, 0, 0, 0)
        choices.setSpacing(space["xxs"])
        self.layer_radio = SettingRadio(
            i18n.tr('使用内嵌文字'),
            i18n.tr('沿用 PDF 自带的文字层。'))
        self.ocr_radio = SettingRadio(
            i18n.tr('重新识别（推荐）'),
            i18n.tr('忽略内嵌文字层，重新识别页面文字。'))
        self._group = QButtonGroup(self)
        for radio in (self.layer_radio, self.ocr_radio):
            self._group.addButton(radio)
            choices.addWidget(radio)
        self.ocr_radio.setChecked(True)
        self.layer_radio.clicked.connect(lambda: self.choiceChanged.emit("layer"))
        self.ocr_radio.clicked.connect(lambda: self.choiceChanged.emit("ocr"))
        self.setVisible(False)

    def set_report(self, report: dict) -> None:
        report = report or {}
        layer = str(report.get("scan_layer_sample") or "").strip()
        ocr = str(report.get("scan_ocr_sample") or "").strip()
        self.layer_sample.setText(layer or "—")
        self.layer_sample.setToolTip(layer)
        if not ocr:
            reason = str((report.get("tesseract") or {}).get("reason") or "")
            ocr = (i18n.tr('未安装本机 OCR，无法生成对照。')
                   if reason in ("", "not_installed")
                   else i18n.tr('本机 OCR 不可用，无法生成对照。'))
        self.ocr_sample.setText(ocr)
        self.ocr_sample.setToolTip(ocr if report.get("scan_ocr_sample") else "")

    def set_choice(self, value: str) -> None:
        target = self.ocr_radio if str(value) == "ocr" else self.layer_radio
        if not target.isChecked():
            target.setChecked(True)

    def choice(self) -> str:
        return "ocr" if self.ocr_radio.isChecked() else "layer"
