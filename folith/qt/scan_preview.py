"""Illustrations for the two PDF reading methods."""
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QFont, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap, QPolygonF

from . import theme


def scan_preview(*, local: bool) -> QPixmap:
    palette = theme.tokens("light")
    ink = theme.qcolor(palette["success" if local else "accent"])
    paper = theme.qcolor(palette["bg-surface"])
    wash = theme.qcolor(palette["success-soft" if local else "accent-soft"])
    image = QPixmap(720, 288)
    image.fill(wash)
    p = QPainter(image)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.scale(3, 3)

    def block(x, y, w, h, radius, color, opacity=1.0):
        p.setPen(Qt.PenStyle.NoPen)
        p.setOpacity(opacity)
        p.setBrush(color)
        p.drawRoundedRect(QRectF(x, y, w, h), radius, radius)
        p.setOpacity(1.0)

    glow = QLinearGradient(0, 0, 216, 96)
    glow.setColorAt(0, paper)
    glow.setColorAt(1, ink)
    block(0, 0, 240, 96, 0, glow, .10)
    for x in range(10, 240, 10):
        for y in range(8, 96, 10):
            block(x, y, 1.4, 1.4, .7, ink, .15)
    p.translate(120, 48)
    if not local:
        p.rotate(-6)
    block(-32, -34, 70, 77, 6, ink, .12)
    block(-35, -39, 70, 77, 6, ink, .22)
    block(-34, -38, 68, 75, 5, paper)
    if local:
        font = QFont(p.font())
        font.setPixelSize(28)
        font.setWeight(QFont.Weight.DemiBold)
        p.setFont(font)
        p.setPen(ink)
        p.drawText(QRectF(-32, -29, 64, 38), Qt.AlignmentFlag.AlignCenter, "Aa")
        for i, width in enumerate((46, 34)):
            block(-23, 14 + 7 * i, width, 3, 1.5, ink, .35)
        for dx in (-1, 1):
            for dy in (-1, 1):
                p.save()
                p.scale(dx, dy)
                corner = QPainterPath(QPointF(45, 15))
                corner.lineTo(45, 24)
                corner.quadTo(45, 29, 40, 29)
                corner.lineTo(31, 29)
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(QPen(ink, 3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                p.drawPath(corner)
                p.restore()
        block(-52, 2, 104, 9, 4, ink, .13)
        block(-53, 5, 106, 3, 1.5, ink)
    else:
        block(-25, -28, 33, 4, 2, ink)
        block(-25, -18, 50, 24, 3, wash)
        block(-19, -14, 6, 6, 3, theme.qcolor(palette["warning"]))
        p.setBrush(ink)
        p.setOpacity(.74)
        p.drawPolygon(QPolygonF([QPointF(x, y) for x, y in
                                ((-24, 5), (-10, -6), (-4, -1), (9, -13), (24, 5))]))
        for i, width in enumerate((50, 50, 31)):
            block(-25, 12 + 6 * i, width, 3, 1.5, ink, .32)
        for x, y, r in ((36, -14, 15), (48, -27, 6), (-44, 7, 6)):
            p.save()
            p.translate(x, y)
            star = QPainterPath(QPointF(0, -r))
            for a, b in ((r, 0), (0, r), (-r, 0), (0, -r)):
                star.quadTo(0, 0, a, b)
            p.fillPath(star, ink)
            p.restore()
    p.end()
    return image
