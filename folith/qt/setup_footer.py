"""译前准备页的底栏：左边说会生成几个文件，右边是这一页唯一的实心按钮。"""
from __future__ import annotations

from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QWidget

from . import i18n
from . import style as style_module
from . import theme as theme_module
from .delivery_header import DeliveryFooter


class SetupFooter(QFrame):
    """和交付页的底栏同一种高度和发丝线。

    模型连接还没配好时，左边先说原因、旁边是「设置连接…」，而不是点了才报错。
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("deliveryFooter")
        self.setMinimumHeight(DeliveryFooter.HEIGHT)
        row = QHBoxLayout(self)
        row.setContentsMargins(theme_module.SPACE["xl"], theme_module.SPACE["sm"],
                               theme_module.SPACE["xl"], theme_module.SPACE["sm"])
        row.setSpacing(theme_module.SPACE["md"])
        self.connection_note = QLabel("", self)
        self.connection_note.setObjectName("warningText")
        self.connection_note.setWordWrap(True)
        self.connection_note.hide()
        row.addWidget(self.connection_note)
        self.connection_button = _button(i18n.tr('设置连接…'), "plain", self)
        self.connection_button.hide()
        row.addWidget(self.connection_button)
        self._problem_gap = row.count()
        row.addStretch(0)
        # #759: the one place the file summary appears.
        self.files_label = QLabel("", self)
        self.files_label.setObjectName("deliveryHint")
        row.addWidget(self.files_label)
        self.precedent_label = QLabel("", self)
        self.precedent_label.setObjectName("deliveryHint")
        self.precedent_label.hide()
        row.addWidget(self.precedent_label)
        self._gap = row.count()
        row.addStretch(1)
        self.start_button = _button(i18n.tr('开始翻译'), "primary", self, large=True)
        style_module.set_button_icon(self.start_button, "play")
        row.addWidget(self.start_button)

    def show_problem(self, shown: bool) -> None:
        """连接有问题：原因占满左边，文件数挪到按钮旁边。"""
        self.connection_note.setVisible(shown)
        self.connection_button.setVisible(shown)
        self.layout().setStretch(self._problem_gap, 1 if shown else 0)
        self.layout().setStretch(self._gap, 0 if shown else 1)


def _button(text: str, kind: str, parent: QWidget, *, large: bool = False):
    button = style_module.ElideButton(text, parent)
    style_module.set_button(button, kind, large=large)
    return button
