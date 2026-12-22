"""「交付」这一页：上面是可以滚动的内容，下面是钉住的底栏。"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QHBoxLayout, QLabel, QListWidget, QPushButton, QScrollArea,
                               QVBoxLayout, QWidget)

from . import i18n
from . import style as style_module
from . import theme as theme_module
from .delivery_panel import DeliveryWorkspace


class ExcludedSection(QWidget):
    """已排除段落：它们已不在工作台里，恢复必须从这里进行。没有时整段不出现。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(theme_module.SPACE["sm"])
        self.title = QLabel(i18n.tr('已排除段落（0）'), self)
        self.title.setObjectName("deliverySection")
        self.hint = QLabel(i18n.tr(
            '被排除的段落不进入译文与交付；原文与排除时的译文完整保留。交付包里会附上这份排除清单。'), self)
        self.hint.setObjectName("deliveryHint")
        self.hint.setWordWrap(True)
        column.addWidget(self.title)
        column.addWidget(self.hint)
        # Attach before filling: see tests/qt_layout_item_wrapper_test.py (SIGSEGV).
        row = QHBoxLayout()
        column.addLayout(row)
        self.list = QListWidget(self)
        self.list.setMaximumHeight(140)
        self.list.setAccessibleName(i18n.tr('已排除段落'))
        self.restore_button = QPushButton(i18n.tr('恢复所选段落'), self)
        style_module.set_button(self.restore_button, "secondary")
        row.addWidget(self.list, 1)
        row.addWidget(self.restore_button, 0, Qt.AlignmentFlag.AlignTop)
        self.empty = style_module.EmptyState(
            icon="check-circle", title=i18n.tr('没有被排除的段落'),
            hint=i18n.tr('排除的段落会出现在这里，并附在交付包中；恢复后段落回到工作台。'), parent=self)
        column.addWidget(self.empty)


class DeliveryPage(QWidget):
    """工作台里的「交付」标签页。窗口不高时内容滚动，底栏一直看得见。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("deliveryPage")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 1, 0, 0)          # 让出标题栏下面那条细线
        column.setSpacing(0)
        scroll = QScrollArea(self)
        column.addWidget(scroll, 1)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.workspace = DeliveryWorkspace()
        scroll.setWidget(self.workspace)
        scroll.viewport().setAutoFillBackground(False)
        self.workspace.setAutoFillBackground(False)
        self.scroll = scroll
        column.addWidget(self.workspace.footer)
        self.excluded = ExcludedSection()
        self.excluded.setVisible(False)
        self.workspace.add_section(self.excluded)
