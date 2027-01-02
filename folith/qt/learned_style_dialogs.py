"""学到的文风用到的两个窗口：添加资料、删除资料（#1223）。"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget

from . import i18n, learned_style_text as wording, style as style_module, theme as theme_module
from .prompts import ConfirmDialog


def _label(text: str, role: str, *, wrap: bool = False) -> QLabel:
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(wrap)
    return style_module.set_text_role(label, role)


class AddSourcesDialog(QDialog):
    """检查过的文件列表：能用的默认勾上，不能用的说明原因。"""

    def __init__(self, candidates: list, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.candidates = list(candidates)
        self.checks: list[style_module.CheckBox] = []
        self.setObjectName("promptDialog")
        self.setWindowTitle(i18n.tr('添加资料'))
        self.setModal(True)
        self.setMinimumWidth(600)
        space = theme_module.SPACE
        box = QVBoxLayout(self)
        box.setContentsMargins(space["xl"], space["lg"], space["xl"], space["lg"])
        box.setSpacing(space["md"])
        box.addWidget(_label(i18n.tr('添加资料'), "card-title"))

        self.area = QScrollArea()
        self.area.setWidgetResizable(True)
        self.area.setFrameShape(QScrollArea.Shape.NoFrame)
        self.area.viewport().setAutoFillBackground(False)
        holder = QWidget()
        holder.setObjectName("transparent")
        self.area.setWidget(holder)
        self.rows = QVBoxLayout(holder)
        self.rows.setContentsMargins(0, 0, 0, 0)
        self.rows.setSpacing(0)
        for candidate in self.candidates:
            self._add_row(candidate)
        self.rows.addStretch(1)
        box.addWidget(self.area)

        hints = [i18n.tr('建议只勾选和本项目文体相近的资料。'),
                 i18n.tr('资料保存在本机。试译和翻译时，少量例句会发给你选定的模型服务。'),
                 i18n.tr('你改写过的特点和自定规则会保留。')]
        self.hint = _label("\n".join(hints), "meta", wrap=True)
        box.addWidget(self.hint)

        buttons = QHBoxLayout()
        box.addLayout(buttons)
        buttons.setSpacing(space["sm"])
        buttons.addStretch(1)
        self.cancel_button = QPushButton(i18n.tr('取消'))
        self.add_button = QPushButton("")
        style_module.set_button(self.cancel_button, "secondary")
        style_module.set_button(self.add_button, "primary")
        self.cancel_button.clicked.connect(self.reject)
        self.add_button.clicked.connect(self.accept)
        self.add_button.setDefault(True)
        buttons.addWidget(self.cancel_button)
        buttons.addWidget(self.add_button)
        self._sync()

    def showEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        # 样式生效后行高才准：列表有多高就留多高，太长时滚动。
        super().showEvent(event)
        needed = self.rows.heightForWidth(self.area.viewport().width())
        self.area.setMinimumHeight(min(360, needed))
        self.area.setMaximumHeight(360)
        self.adjustSize()

    def _add_row(self, candidate) -> None:
        row = QWidget()
        row.setObjectName("transparent")
        self.rows.addWidget(row)
        column = QVBoxLayout(row)
        column.setContentsMargins(0, 8, 0, 0)
        column.setSpacing(8)
        line = QHBoxLayout()
        column.addLayout(line)
        line.setSpacing(12)
        check = style_module.CheckBox("")
        check.setAccessibleName(candidate.name)
        check.setChecked(not candidate.problem)
        check.setEnabled(not candidate.problem)
        check.toggled.connect(self._sync)
        self.checks.append(check)
        line.addWidget(check)
        texts = QVBoxLayout()
        line.addLayout(texts, 1)
        texts.setSpacing(1)
        name = style_module.ElideLabel(f"{candidate.name}.{candidate.format}")
        style_module.set_text_role(name, "body")
        texts.addWidget(name)
        note = _label(wording.problem_text(candidate) if candidate.problem else wording.note_text(candidate),
                      "meta", wrap=True)
        texts.addWidget(note)
        language = i18n.tr_dynamic(candidate.language) if candidate.language else ""
        if candidate.source_language and language:
            language = f"{i18n.tr_dynamic(candidate.source_language)} → {language}"
        for text, width in ((language, 120), (wording.amount(candidate.units, candidate.language)
                                              if candidate.units else "", 72)):
            cell = _label(text, "meta")
            cell.setMinimumWidth(width)
            line.addWidget(cell)
        preview = QPushButton(i18n.tr('预览'))
        style_module.set_button(preview, "plain", small=True)
        preview.setEnabled(bool(candidate.preview))
        line.addWidget(preview)
        body = _label("\n".join(candidate.preview), "meta", wrap=True)
        body.setContentsMargins(30, 0, 0, 0)
        body.setVisible(False)
        column.addWidget(body)
        preview.clicked.connect(lambda _checked=False, b=body: b.setVisible(b.isHidden()))
        for widget in (name, note):
            widget.setEnabled(not candidate.problem)
        rule = QFrame()
        rule.setObjectName("hairline")
        rule.setFixedHeight(1)
        column.addWidget(rule)

    def _sync(self, *_args) -> None:
        count = len(self.selected())
        self.add_button.setEnabled(count > 0)
        self.add_button.setText(i18n.tr('添加 {v0} 份并分析', v0=count) if count else i18n.tr('添加'))

    def selected(self) -> list:
        return [candidate for candidate, check in zip(self.candidates, self.checks) if check.isChecked()]


class RemoveSourceDialog(ConfirmDialog):
    """删除资料；旁边给出「只是不参考」。"""

    def __init__(self, name: str, lost: list[str], *, in_use: bool, parent: QWidget | None = None) -> None:
        lines = [i18n.tr('它的例句会一起删除，相关比例会重新计算。')]
        if lost:
            titles = i18n.tr('、').join(i18n.tr_dynamic(title) for title in lost[:4])
            lines.append(i18n.tr('这些特点没有了依据，会随之消失：{v0}', v0=titles) if len(lost) <= 4 else
                         i18n.tr('{v0} 等 {v1} 个特点没有了依据，会随之消失。', v0=titles, v1=len(lost)))
        lines.append(i18n.tr('你改写过的要求和自定规则会保留。'))
        super().__init__(parent, i18n.tr('删除「{v0}」？', v0=name), "\n".join(lines),
                         yes=i18n.tr('删除资料'), no=i18n.tr('取消'), tone="danger")
        self.only_disable = False
        self.keep_button = None
        if in_use:
            self.keep_button = self.add_button(i18n.tr('只是不参考'), self._keep)
            self._buttons.removeWidget(self.keep_button)
            self._buttons.insertWidget(self._buttons.indexOf(self.no_button), self.keep_button)

    def _keep(self) -> None:
        self.only_disable = True
        self.reject()
