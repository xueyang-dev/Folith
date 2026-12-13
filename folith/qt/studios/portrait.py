"""Small folded-page portraits. Coordinates are in a 76 × 60 design grid."""
from functools import lru_cache

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QPainter, QPen, QPixmap, QPolygonF

from .. import theme


@lru_cache(maxsize=40)
def portrait(role: str, height: int, dpi: float, mode: str) -> QPixmap:
    scale = height / 60
    image = QPixmap(round(76 * scale * dpi), round(height * dpi))
    image.setDevicePixelRatio(dpi)
    image.fill(Qt.GlobalColor.transparent)
    blue = theme.qcolor(theme.accent_swatch("blue"))
    ink = blue.darker(195)
    paper = theme.qcolor(theme.tokens("light")["bg-surface"])
    if mode == "dark":
        paper = paper.darker(114)
    green = theme.qcolor(theme.accent_swatch("green"))
    gold = theme.qcolor(theme.tokens("dark")["warning"])
    coral = theme.qcolor(theme.tokens("dark")["danger"])
    ribbon = {"details": coral, "terms": green, "translate": blue,
              "review": gold, "deliver": ink}[role]
    p = QPainter(image)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.scale(scale, scale)

    def outline(fill, edge=ink, weight=1.6):
        p.setBrush(fill)
        p.setPen(QPen(edge, weight, Qt.PenStyle.SolidLine,
                      Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))

    def box(x, y, w, h, radius=2):
        p.drawRoundedRect(QRectF(x, y, w, h), radius, radius)

    def polygon(*points):
        p.drawPolygon(QPolygonF([QPointF(*point) for point in points]))

    def circle(x, y, radius):
        p.drawEllipse(QPointF(x, y), radius, radius)

    # Blue binding, offset white leaf, arrow-shaped folded corner and bookmark.
    outline(blue)
    box(12, 7, 41, 49, 7)
    outline(paper)
    polygon((20, 4), (45, 4), (57, 17), (57, 51), (18, 51), (18, 7))
    outline(blue, blue)
    polygon((44, 5), (56, 17), (44, 17))
    outline(paper, ink, 1.2)
    polygon((42, 2), (58, 17), (50, 16), (47, 21))
    outline(ribbon, ribbon, 1)
    polygon((23, 5), (30, 5), (30, 16), (26.5, 13), (23, 16))
    if role == "review":
        p.translate(-4, -2)  # Leave a clear gap between the eye and the lens rim.
    outline(ink, ink, 1)
    for x in (30, 45):
        box(x - 1.3, 24, 2.6, 5, 1.3)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(ink, 1.6))
    p.drawArc(QRectF(34, 28, 7, 6), 205 * 16, 130 * 16)

    if role == "review":
        p.translate(4, 2)

    def arm(x, y, end_x, end_y):
        p.save()
        for color, width in ((ink, 9), (paper, 6)):
            p.setPen(QPen(color, width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawLine(x, y, end_x, end_y)
        p.restore()

    arm(14, 38, 25, 48)
    if role == "details":
        circle(30, 26, 6)
        circle(45, 26, 6)
        p.drawLine(36, 26, 39, 26)
        outline(gold)
        polygon((31, 39), (40, 39), (43, 42), (63, 42), (60, 55), (32, 55))
        outline(paper)
        box(36, 39, 26, 12)
        outline(gold)
        polygon((35, 44), (66, 44), (61, 56), (32, 56))
    elif role == "terms":
        outline(paper)
        box(28, 36, 35, 18)
        outline(green)
        polygon((26, 38), (45, 41), (45, 57), (26, 54))
        polygon((45, 41), (65, 37), (65, 53), (45, 57))
        outline(gold, gold, 1)
        polygon((55, 39), (59, 38), (59, 46), (57, 44), (55, 47))
    elif role == "translate":
        outline(paper)
        polygon((26, 45), (50, 45), (62, 56), (31, 56))
        p.translate(42, 51)
        p.rotate(-48)
        outline(blue)
        box(6, -4, 29, 8)
        outline(gold)
        polygon((0, 0), (7, -4), (7, 4))
        outline(coral)
        box(31, -4, 6, 8)
        p.setPen(QPen(paper, 1))
        p.drawLine(9, -1, 29, -1)
    elif role == "review":
        p.setPen(QPen(ink, 6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(58, 40, 70, 54)
        glass = blue.lighter(180)
        glass.setAlpha(90)
        outline(glass, ink, 3)
        circle(52, 33, 9)
        p.setPen(QPen(paper, 2))
        p.drawArc(QRectF(46, 27, 12, 12), 20 * 16, 56 * 16)
    else:
        outline(gold)
        box(28, 38, 38, 18)
        outline(paper)
        box(31, 41, 32, 11)
        p.drawLine(32, 46, 62, 46)
        outline(blue)
        box(26, 36, 42, 5)
        box(44, 31, 6, 6)
        box(39, 29, 16, 3)
    p.resetTransform()
    p.scale(scale, scale)
    left, right = {"details": (34, 60), "terms": (28, 62), "translate": (30, 52),
                   "review": (27, 62), "deliver": (29, 63)}[role]
    arm(21, 46, left, 49)
    arm(56, 49, right, 44)
    p.end()
    return image
