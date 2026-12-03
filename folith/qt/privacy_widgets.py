"""Shared UI widgets for Zero-egress Privacy Mode (#491)."""
from __future__ import annotations

from PySide6.QtCore import QEvent, QSize, Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QSizePolicy, QWidget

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


class SidebarPrivacyControl(QFrame):
    """Compact Privacy Mode toggle mounted in the shared sidebar footer."""

    toggled = Signal(bool)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("sidebarPrivacyCard")
        self.setToolTip(
            i18n.tr('零出境隐私模式：仅允许连接本机模型（127.0.0.1 / ::1 / localhost），拦截所有外部请求。'))

        row = QHBoxLayout(self)
        row.setContentsMargins(theme_module.SPACE["sm"] + 2, theme_module.SPACE["xs"] + 2,
                               theme_module.SPACE["sm"] + 2, theme_module.SPACE["xs"] + 2)
        row.setSpacing(theme_module.SPACE["sm"])

        self.icon_label = QLabel()
        row.addWidget(self.icon_label, 0, Qt.AlignmentFlag.AlignVCenter)

        self.title_label = style.ElideLabel(i18n.tr('隐私模式'), mode=Qt.TextElideMode.ElideRight)
        style.set_text_role(self.title_label, "name")
        row.addWidget(self.title_label, 1, Qt.AlignmentFlag.AlignVCenter)

        self.state_label = QLabel("")
        style.set_text_role(self.state_label, "meta")
        row.addWidget(self.state_label, 0, Qt.AlignmentFlag.AlignVCenter)

        self.switch = components.Switch()
        self.switch.setObjectName("sidebarPrivacySwitch")
        self.switch.setAccessibleName(i18n.tr('零出境隐私模式'))
        self.switch.toggled.connect(self._on_toggled)
        row.addWidget(self.switch, 0, Qt.AlignmentFlag.AlignVCenter)

        self._enabled = False
        self._styling = False
        self._style_key = None
        self._apply_style()

    def is_enabled(self) -> bool:
        return bool(self.switch.isChecked())

    def set_enabled(self, enabled: bool) -> None:
        flag = bool(enabled)
        self._enabled = flag
        self.switch.blockSignals(True)
        self.switch.setChecked(flag)
        self.switch.blockSignals(False)
        self._apply_style()

    def _on_toggled(self, checked: bool) -> None:
        self._enabled = bool(checked)
        self._apply_style()
        self.toggled.emit(bool(checked))

    def _apply_style(self) -> None:
        theme = style.current_theme()
        key = (theme, self._enabled)
        if self._styling or self._style_key == key:
            return
        self._styling = True
        try:
            self._style_key = key
            tokens = theme_module.tokens(theme)
            if self._enabled:
                tone = theme_module.STATUS_TONES["done"]
                bg = tokens.get("status-ok-bg") or ("rgba(22, 163, 74, 0.14)" if theme == "dark" else "rgba(22, 163, 74, 0.10)")
                border = tokens.get("status-ok-border") or ("rgba(34, 197, 94, 0.35)" if theme == "dark" else "rgba(22, 163, 74, 0.28)")
                self.setStyleSheet(
                    f"QFrame#sidebarPrivacyCard {{ background-color: {bg}; border: 1px solid {border}; border-radius: 10px; }}")
                self.icon_label.setPixmap(icons.icon("shield-check", 15, tone).pixmap(QSize(15, 15)))
                self.state_label.setText(i18n.tr('仅本机'))
                self.state_label.setStyleSheet(f"color: {style.text_color(tone)}; background: transparent; border: none;")
            else:
                surface = tokens.get("bg-subtle") or tokens.get("bg-surface") or "transparent"
                border = tokens.get("border-subtle") or "rgba(128, 128, 128, 0.2)"
                self.setStyleSheet(
                    f"QFrame#sidebarPrivacyCard {{ background-color: {surface}; border: 1px solid {border}; border-radius: 10px; }}")
                self.icon_label.setPixmap(icons.icon("shield", 15, "text-secondary").pixmap(QSize(15, 15)))
                self.state_label.setText("")
                self.state_label.setStyleSheet("background: transparent; border: none;")
            self.title_label.setStyleSheet("background: transparent; border: none;")
            self.icon_label.setStyleSheet("background: transparent; border: none;")
        finally:
            self._styling = False

    def changeEvent(self, event) -> None:  # noqa: N802 - Qt override
        super().changeEvent(event)
        if event.type() in (QEvent.Type.PaletteChange, QEvent.Type.StyleChange):
            self._apply_style()
