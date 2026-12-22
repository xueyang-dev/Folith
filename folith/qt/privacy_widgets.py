"""Shared UI widgets for Zero-egress Privacy Mode (#491)."""
from __future__ import annotations

from PySide6.QtCore import QEvent, QSize, Qt, Signal
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QSizePolicy, QToolButton,
                               QVBoxLayout, QWidget)

from . import components, i18n, icons, style
from . import theme as theme_module


class PrivacyBadge(QFrame):
    """Persistent top-bar indicator shown whenever Zero-egress Privacy Mode is active."""

    clicked = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("privacyModeBadge")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.setToolTip(
            i18n.tr('零出境隐私模式已开启：仅允许本机地址（127.0.0.1 / ::1 / localhost），已拦截所有外部出站请求。'))
        self.setAccessibleName(i18n.tr('隐私模式 · 仅本机'))

        row = QHBoxLayout(self)
        row.setContentsMargins(10, 4, 10, 4)
        row.setSpacing(6)

        self.icon_label = QLabel()
        self.icon_label.setPixmap(icons.icon("shield-check", 14, theme_module.STATUS_TONES["done"]).pixmap(QSize(14, 14)))
        row.addWidget(self.icon_label, 0, Qt.AlignmentFlag.AlignVCenter)

        self.text_label = QLabel(i18n.tr('隐私模式 · 仅本机'))
        style.set_text_role(self.text_label, "status")
        row.addWidget(self.text_label, 0, Qt.AlignmentFlag.AlignVCenter)

        self._styling = False
        self._style_key = None
        self._apply_style()

    def _apply_style(self) -> None:
        theme = style.current_theme()
        if self._styling or self._style_key == theme:
            return
        self._styling = True
        try:
            self._style_key = theme
            tokens = theme_module.tokens(theme)
            tone_key = theme_module.STATUS_TONES["done"]
            ink = style.text_color(tone_key)
            bg = tokens.get("status-ok-bg") or ("rgba(22, 163, 74, 0.14)" if theme == "dark" else "rgba(22, 163, 74, 0.10)")
            border = tokens.get("status-ok-border") or ("rgba(34, 197, 94, 0.35)" if theme == "dark" else "rgba(22, 163, 74, 0.28)")
            self.setStyleSheet(
                f"QFrame#privacyModeBadge {{"
                f" background-color: {bg};"
                f" border: 1px solid {border};"
                f" border-radius: 12px;"
                f"}}"
            )
            self.text_label.setStyleSheet(f"color: {ink}; background: transparent; border: none;")
            self.icon_label.setStyleSheet("background: transparent; border: none;")
            self.icon_label.setPixmap(icons.icon("shield-check", 14, tone_key).pixmap(QSize(14, 14)))
        finally:
            self._styling = False

    def changeEvent(self, event) -> None:  # noqa: N802 - Qt override
        super().changeEvent(event)
        if event.type() in (QEvent.Type.PaletteChange, QEvent.Type.StyleChange):
            self._apply_style()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt override
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mouseReleaseEvent(event)


class PrivacyPanel(QWidget):
    """点盾牌弹出的说明和开关：先说清会拦下什么，再让人决定开不开。"""

    WIDTH = 288

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(theme_module.SPACE["sm"])
        row = QHBoxLayout()
        column.addLayout(row)
        row.setSpacing(theme_module.SPACE["sm"])
        self.title_label = style.ElideLabel(i18n.tr('隐私模式'))
        style.set_text_role(self.title_label, "section")
        row.addWidget(self.title_label, 1)
        self.switch = components.Switch()
        self.switch.setObjectName("sidebarPrivacySwitch")
        self.switch.setAccessibleName(i18n.tr('隐私模式'))
        row.addWidget(self.switch, 0, Qt.AlignmentFlag.AlignVCenter)
        self.detail_label = QLabel(i18n.tr(
            '开启后只允许连接本机上的模型，其他网络请求一律拦下。云端翻译模型、联网检索和检查更新都会停用，直到你关掉它。'))
        style.set_text_role(self.detail_label, "meta")
        self.detail_label.setWordWrap(True)
        column.addWidget(self.detail_label)
        self.state_label = QLabel("")
        style.set_text_role(self.state_label, "meta")
        self.state_label.setWordWrap(True)
        column.addWidget(self.state_label)

    def height_for(self, width: int) -> int:
        spacing = self.layout().spacing()
        return (max(self.switch.sizeHint().height(), self.title_label.sizeHint().height())
                + self.detail_label.heightForWidth(width) + self.state_label.heightForWidth(width)
                + 2 * spacing)


class PrivacyShield(QToolButton):
    """侧栏底部的盾牌。点它**不会**直接切换，只弹出 :class:`PrivacyPanel`。"""

    toggled_mode = Signal(bool)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("libraryTool")
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.setIconSize(QSize(17, 17))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.panel = PrivacyPanel()
        self.panel.setParent(self)
        self.panel.hide()
        self.switch = self.panel.switch
        self.switch.toggled.connect(self._on_toggled)
        self._popover: components.Popover | None = None
        self.clicked.connect(lambda: self.open_panel())
        self._sync()

    def is_enabled(self) -> bool:
        return bool(self.switch.isChecked())

    def set_enabled(self, enabled: bool) -> None:
        self.switch.blockSignals(True)
        self.switch.setChecked(bool(enabled))
        self.switch.blockSignals(False)
        self._sync()

    def _on_toggled(self, checked: bool) -> None:
        self._sync()
        self.toggled_mode.emit(bool(checked))

    def _sync(self) -> None:
        """悬停提示直接说明现在是开还是关。"""
        on = self.is_enabled()
        text = i18n.tr('隐私模式：已开启，仅本机') if on else i18n.tr('隐私模式：已关闭')
        self.setToolTip(text)
        self.setAccessibleName(text)
        self.setIcon(icons.icon("shield-check" if on else "shield", 17,
                                "library-ok" if on else "library-ink-2"))
        self.panel.state_label.setText(
            i18n.tr('现在是开启状态，外部请求已被拦下。') if on
            else i18n.tr('现在是关闭状态，会按你的设置连接模型服务。'))

    def open_panel(self, anchor: QWidget | None = None) -> None:
        if self._popover is None:
            self._popover = components.Popover(
                i18n.tr('隐私模式'), self.panel, self.window(), header=False)
            self.panel.show()
        width = PrivacyPanel.WIDTH
        inner = width - 20 - 2 * theme_module.SPACE["lg"]
        self._popover.set_popup_size(QSize(width, self.panel.height_for(inner) + 56))
        self._popover.open_at(anchor or self, align="left")
