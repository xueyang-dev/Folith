"""Direct navigation from the live book overview. All actions only open a page."""
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QFont, QPainter, QPen
from PySide6.QtWidgets import QAbstractButton, QHBoxLayout, QSizePolicy

from .. import icons, style, theme


class _PageButton(QAbstractButton):
    def __init__(self, glyph, parent):
        super().__init__(parent)
        self.glyph = glyph
        self.percent = None
        self.heading = self.detail = ""
        self.tone = "idle"
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def present(self, heading, detail, tone, percent=None, hint=""):
        self.heading, self.detail, self.tone, self.percent = heading, detail, tone, percent
        name = f"{heading} · {detail}"
        if percent is not None:
            name = f"{name} · {percent}%"
        self.setAccessibleName(name)
        self.setToolTip(f"{hint}\n{name}" if hint else name)
        self.update()

    def enterEvent(self, event):  # noqa: N802
        super().enterEvent(event)
        self.update()

    def leaveEvent(self, event):  # noqa: N802
        super().leaveEvent(event)
        self.update()

    def keyPressEvent(self, event):  # noqa: N802
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.click()
        elif event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right,
                             Qt.Key.Key_Up, Qt.Key.Key_Down):
            stage = self.parentWidget().parentWidget() if self.parentWidget() else None
            if stage is not None and hasattr(stage, "keyPressArrow") and stage.keyPressArrow(event):
                return
            super().keyPressEvent(event)
        else:
            super().keyPressEvent(event)

    def paintEvent(self, event):  # noqa: N802
        tokens = theme.tokens(style.current_theme())

        def color(token):
            return theme.qcolor(tokens[token])

        rtl = self.isRightToLeft()
        width, height = self.width(), self.height()
        cy = height / 2

        def box(x, y, w, h):
            return QRectF(width - x - w if rtl else x, y, w, h)

        ink = theme.STATUS_TONES[self.tone]
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            if self.underMouse() or self.hasFocus() or self.isDown():
                p.setPen(QPen(color("accent"), 1.5) if self.hasFocus() else Qt.PenStyle.NoPen)
                p.setBrush(color("bg-selected" if self.isDown() else "bg-hover"))
                p.drawRoundedRect(QRectF(self.rect()).adjusted(2, 2, -2, -2), 7, 7)
            if self.percent is not None:
                ring = box(14, cy - 19, 38, 38)
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(QPen(color("border-subtle"), 3))
                p.drawEllipse(ring)
                p.setPen(QPen(color(ink), 3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                p.drawArc(ring, 90 * 16, -round(360 * 16 * self.percent / 100))
                font = QFont(self.font())
                font.setPixelSize(theme.FONT_SIZES["caption"])
                font.setWeight(QFont.Weight.Bold)
                p.setFont(font)
                p.setPen(color("text-primary"))
                p.drawText(ring, Qt.AlignmentFlag.AlignCenter, f"{self.percent}%")
                lead = 65
            else:
                icons.icon(self.glyph, 24, ink).paint(p, box(15, cy - 12, 24, 24).toRect())
                lead = 50
            align = (Qt.AlignmentFlag.AlignRight if rtl else Qt.AlignmentFlag.AlignLeft) | Qt.AlignmentFlag.AlignVCenter
            font = QFont(self.font())
            for y, text, size, weight, token in (
                (cy - 20, self.heading, "label", QFont.Weight.Medium, "text-secondary"),
                (cy, self.detail, "reading", QFont.Weight.DemiBold, ink if self.tone != "idle" else "text-primary"),
            ):
                font.setPixelSize(theme.FONT_SIZES[size])
                font.setWeight(weight)
                p.setFont(font)
                p.setPen(color(token))
                rect = box(lead, y, max(0, width - lead - 30), 20)
                p.drawText(rect, align, p.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight,
                                                                 int(rect.width())))
            arrow = "chevron-left" if rtl else "chevron-right"
            icons.icon(arrow, 14, "accent" if self.underMouse() else "text-muted").paint(
                p, box(width - 24, cy - 7, 14, 14).toRect())


class Overview(style.Surface):
    def __init__(self, stage):
        super().__init__(stage)
        row = QHBoxLayout(self)
        row.setContentsMargins(4, 2, 4, 2)
        row.setSpacing(2)
        self.pages = {}
        for page, glyph, stretch in (("translate", "book-open", 4), ("review", "review", 3), ("deliver", "inbox", 3)):
            button = _PageButton(glyph, self)
            button.clicked.connect(lambda checked=False, key=page: stage.openWorkbenchRequested.emit(key))
            row.addWidget(button, stretch)
            self.pages[page] = button

    def paintEvent(self, event):  # noqa: N802
        super().paintEvent(event)
        tokens = theme.tokens(style.current_theme())
        with QPainter(self) as p:
            for key in ("review", "deliver"):
                rect = self.pages[key].geometry()
                x = rect.right() + 1 if self.isRightToLeft() else rect.left() - 1
                p.fillRect(x, rect.center().y() - 15, 1, 30, theme.qcolor(tokens["border-divider"]))
