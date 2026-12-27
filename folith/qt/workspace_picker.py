"""The same workspace choices appear in General settings and the welcome wizard."""
from __future__ import annotations

from PySide6.QtCore import QRect, QRectF, QSize, Qt
from PySide6.QtGui import QFont, QFontMetrics, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QHBoxLayout, QLabel, QRadioButton, QSizePolicy, QVBoxLayout, QWidget

from . import branding, i18n, icons, preferences, style, theme


class IllustratedOption(QRadioButton):
    """A native radio button whose whole preview, name and description are clickable."""

    _pad = theme.SPACE["md"]
    _mark = 16
    _flags = Qt.AlignmentFlag.AlignLeading | Qt.TextFlag.TextWordWrap

    def __init__(self, preview: QPixmap, title: str, description: str, parent: QWidget):
        super().__init__(title, parent)
        self.setAccessibleName(title)
        self.setAccessibleDescription(description)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.preview = preview
        policy = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

    def hitButton(self, pos) -> bool:  # noqa: N802
        return self.rect().contains(pos)

    def _label_font(self, title: bool) -> QFont:
        font = QFont(self.font())
        font.setPixelSize(theme.FONT_SIZES["reading" if title else "label"])
        font.setWeight(QFont.Weight.DemiBold if title else QFont.Weight.Normal)
        return font

    def _layout(self, width: int):
        # Use the same wrapped text bounds to size and paint long translations.
        inner = max(1, width - 2 * self._pad)
        preview = self.preview.size().scaled(inner, 120, Qt.AspectRatioMode.KeepAspectRatio)
        image = QRect((width - preview.width()) // 2, self._pad, preview.width(), preview.height())
        text_width = max(1, inner - self._mark - theme.SPACE["sm"])
        x = self._pad if not self.isRightToLeft() else width - self._pad - text_width
        y = image.bottom() + 1 + theme.SPACE["sm"]
        labels = []
        for title, text in ((True, self.text()), (False, self.accessibleDescription())):
            font = self._label_font(title)
            height = QFontMetrics(font).boundingRect(0, 0, text_width, 0, self._flags, text).height()
            labels.append((QRect(x, y, text_width, height), font, text))
            y += height + theme.SPACE["xxs"]
        return image, labels

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        _, labels = self._layout(width)
        return labels[-1][0].bottom() + 1 + self._pad

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(228, self.heightForWidth(228))

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(120, self.heightForWidth(self.width()))

    def paintEvent(self, event) -> None:  # noqa: N802
        tokens = theme.tokens(style.current_theme())

        def color(key):
            return theme.qcolor(tokens[key])

        selected = self.isChecked()
        p = QPainter(self)
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        if not self.isEnabled():
            p.setOpacity(0.62)
        highlighted = self.isEnabled() and (self.underMouse() or self.hasFocus())
        border = "accent" if selected or highlighted else "border-subtle"
        p.setPen(QPen(color(border), 2 if selected else 1))
        p.setBrush(color("accent-soft" if selected else "bg-surface"))
        radius = theme.RADIUS["md"]
        p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), radius, radius)
        if self.hasFocus() and self.window().testAttribute(Qt.WidgetAttribute.WA_KeyboardFocusChange):
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(color("accent"), 1, Qt.PenStyle.DotLine))
            p.drawRoundedRect(QRectF(self.rect()).adjusted(4, 4, -4, -4), radius - 3, radius - 3)

        image, labels = self._layout(self.width())
        p.save()
        clip = QPainterPath()
        clip.addRoundedRect(QRectF(image), theme.RADIUS["sm"], theme.RADIUS["sm"])
        p.setClipPath(clip)
        p.drawPixmap(image, self.preview, self.preview.rect())
        p.restore()
        for (rect, font, text), token in zip(labels, ("library-ink", "library-ink-3")):
            p.setFont(font)
            p.setPen(color(token))
            p.drawText(rect, self._flags, text)

        x = self._pad if self.isRightToLeft() else self.width() - self._pad - self._mark
        y = (labels[0][0].top() + labels[-1][0].bottom() - self._mark) // 2
        p.setPen(QPen(color("accent-fill" if selected else "text-muted"), 1.4))
        p.setBrush(color("accent-fill" if selected else "bg-surface"))
        p.drawEllipse(QRectF(x, y, self._mark, self._mark))
        if selected:
            tick = icons.pixmap("check", 12, "text-on-accent", stroke=2.5, dpr=self.devicePixelRatioF())
            p.drawPixmap(x + 2, y + 2, tick)
        p.end()


class WorkspacePicker(QWidget):
    def __init__(self):
        super().__init__()
        column = QVBoxLayout(self)
        column.setContentsMargins(0, theme.SPACE["sm"], 0, 0)
        column.setSpacing(theme.SPACE["sm"])
        header = QHBoxLayout()
        column.addLayout(header)
        title = QLabel(i18n.tr("工作界面"))
        title.setObjectName("groupHeader")
        header.addWidget(title)
        hint = QLabel(i18n.tr("下次打开任务时生效。"))
        hint.setObjectName("rowHint")
        hint.setWordWrap(True)
        hint.setAlignment(Qt.AlignmentFlag.AlignTrailing | Qt.AlignmentFlag.AlignVCenter)
        header.addWidget(hint, 1)
        row = QHBoxLayout()
        column.addLayout(row)
        row.setSpacing(theme.SPACE["md"])

        def option(key, title, description):
            path = branding.asset_path(f"folith/resources/brand/workspace-{key}.png")
            return IllustratedOption(QPixmap(str(path)), title, description, self)

        self.workbench = option("workbench", i18n.tr("传统 CAT"), i18n.tr("逐段对照，专注编辑"))
        self.studio = option("studio", i18n.tr("译社"), i18n.tr("查看分工，跟踪进度"))
        row.addWidget(self.workbench, 1)
        row.addWidget(self.studio, 1)
        store = preferences.settings()
        current = self.studio if store.value(preferences.WORKSPACE_KEY) == "studio" else self.workbench
        current.setChecked(True)
        for key, button in (("workbench", self.workbench), ("studio", self.studio)):
            button.toggled.connect(
                lambda on, value=key: on and store.setValue(preferences.WORKSPACE_KEY, value))
