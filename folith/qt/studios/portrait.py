"""Folded-page mascots. All poses share one small vector drawing, in 192 × 160 units."""
from __future__ import annotations

from functools import lru_cache
from math import cos, pi, sin, tau

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap, QTransform

FRAME_COUNT = 30
FPS = 30
SETTLE_FRAMES = 12
WALK_POSES = ("carry", "offer", "return", "receive", "doze")
ROLES = ("details", "terms", "translate", "review", "deliver")
INK = "#102042"
PAPER = "#ffffff"
BLUE = "#1567f5"
GOLD = "#ffda86"
MINT = "#8ae4d0"
SKY = "#7baeff"


def _gradient(a, b):
    fill = QLinearGradient(0, 0, 1, 1)
    fill.setCoordinateMode(QLinearGradient.CoordinateMode.ObjectBoundingMode)
    fill.setColorAt(0, QColor(a))
    fill.setColorAt(1, QColor(b))
    return fill


def _path(start, *segments):
    path = QPainterPath(QPointF(*start))
    for points in segments:
        if len(points) == 2:
            path.lineTo(*points)
        elif len(points) == 4:
            path.quadTo(*points)
        else:
            path.cubicTo(*points)
    return path


class _Pose:
    """Local coordinates keep hands attached to props as the character leans."""

    def __init__(self, painter, role, action, frame):
        self.p = painter
        self.role = role
        self.action = action
        self.at_desk = False
        self.t = t = frame % FRAME_COUNT / FRAME_COUNT
        self.wave = sin(tau * t) if action in ("work", "handoff") else 0
        self.lift = sin(pi * t) ** 2
        self.work = self.lift if action == "work" else 0
        self.pass_on = self.lift if action == "handoff" else 0
        self.sleep = 1 if action == "rest" else 0
        if action in ("settle", "doze"):
            self.sleep = (1 - cos(pi * frame / (SETTLE_FRAMES - 1))) / 2
        self.breath = self.lift if action == "rest" else 0

    def shape(self, path, fill=None, width=2.4, stroke=INK):
        self.p.setBrush(Qt.BrushStyle.NoBrush if fill is None else
                        QColor(fill) if isinstance(fill, str) else fill)
        self.p.setPen(QPen(QColor(stroke), width, Qt.PenStyle.SolidLine,
                           Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
                      if width else Qt.PenStyle.NoPen)
        self.p.drawPath(path)

    def oval(self, x, y, rx, ry, fill, width=0):
        path = QPainterPath()
        path.addEllipse(QPointF(x, y), rx, ry)
        self.shape(path, fill, width)

    def arm(self, x, y):
        self.shape(_path((86, 102), (89, 117, x, y)), width=7)
        self.oval(x, y, 6, 6.7, INK)

    def draw(self, layer, mirrored):
        p = self.p
        if mirrored:
            p.translate(192, 0)
            p.scale(-1, 1)
        if layer == "desk":
            self.at_desk = True
            self.tools()
            return
        p.save()
        courier = self.role == "deliver"
        walking = self.action in ("carry", "return")
        stride = sin(2 * tau * self.t) if walking or (courier and self.pass_on) else 0
        reach = self.lift if self.action in ("offer", "receive") else 0
        for x, sign in ((84, -1), (112, 1)):
            foot = x + sign * (2 + 15 * stride)
            y = 149 - 10 * max(0, sign * stride)
            self.shape(_path((x, 130), (foot, y), (foot + 5 * sign, y)), width=7)
        # Breathe from the hips. The feet stay planted except during delivery.
        lean = {"details": -6, "terms": 6, "translate": -7, "review": 7, "deliver": -4}[self.role]
        bob = 3 * (self.work + self.pass_on + self.breath) + 4 * abs(stride)
        p.translate(98, 134 + 6 * self.sleep - bob)
        p.rotate(lean * self.sleep + self.wave * (1.2 + self.work) + 3 * stride
                 + 6 * reach + (5 if not courier else -4) * self.pass_on)
        p.translate(-98, -134)
        self.shape(_path((49, 53), (32, 54, 35, 71), (41, 122), (42, 137, 58, 138),
                         (137, 144), (153, 145, 153, 126), (149, 54), (49, 53)),
                   _gradient(BLUE, "#28e1d8"), 0)
        page = _path((51, 46), (50, 27, 69, 25), (88, 16), (112, 17, 140, 30, 151, 40),
                     (156, 44, 155, 56), (151, 118), (150, 138, 132, 137),
                     (74, 132), (58, 130, 57, 115), (51, 46))
        self.shape(page, PAPER)
        self.shape(_path((54, 63), (63, 116, 69, 121, 91, 124), (147, 128),
                         (145, 136, 131, 135), (75, 130), (60, 129, 59, 113)), "#dce9fa", 0)
        self.shape(_path((113, 21), (131, 25, 153, 38, 154, 47), (154, 55),
                         (148, 49, 129, 49), (119, 49, 118, 40), (113, 21)),
                   _gradient(BLUE, "#08d7f5"), 1.7)
        self.shape(_path((123, 28), (143, 39), (135, 40), (132, 45)), PAPER, 0)
        tag = {"details": GOLD, "terms": MINT, "deliver": "#a7b6ce"}.get(self.role, SKY)
        self.shape(_path((63, 24), (58, 12, 72, 12), (81, 11, 83, 17), (89, 42),
                         (78, 38), (69, 47), (63, 24)), tag)
        self.face()
        if self.sleep:
            # Hands tuck in as the tools slide down. Closed lids stay closed throughout rest.
            p.save()
            p.setOpacity(self.sleep)
            self.arm(110, 115)
            self.shape(_path((141, 100), (138, 119, 123, 115)), width=7)
            self.oval(123, 115, 6, 6, INK)
            p.restore()
        if self.action in WALK_POSES:
            p.setOpacity(1 - self.sleep)
            if self.action in ("return", "doze"):
                self.arm(82 + 17 * stride, 121 - 6 * abs(stride))
                self.shape(_path((144, 99), (157 - 14 * stride, 119)), width=7)
                self.oval(157 - 14 * stride, 119, 6, 7, INK)
            else:
                self.arm(90 + 20 * reach, 114 - 9 * reach)
                self.shape(_path((145, 100), (154 + 12 * reach, 111 - 8 * reach)), width=7)
                self.oval(154 + 12 * reach, 111 - 8 * reach, 6, 7, INK)
        elif self.role != "translate" and layer == "all":
            self.tools()
        p.restore()
        # The sheet stays in desk coordinates even when the translator leans.
        if self.role == "translate" and layer == "all" and self.action not in WALK_POSES:
            self.tools()
        if self.sleep:
            p.save()
            p.setOpacity(self.sleep)
            if courier or self.role == "details":
                p.translate(-134, 2)
            elif self.role == "translate":
                p.translate(-12, -4)
            p.translate(0, -6 * self.breath)
            for x, y, size in ((152, 31, 9), (166, 16, 13)):
                # The writing desk may be mirrored, but the Zs still read normally.
                left, right = (x + size, x) if mirrored else (x, x + size)
                self.shape(_path((left, y), (right, y), (left, y + size), (right, y + size)),
                           width=3.6, stroke="#6198ed")
            p.restore()

    def tools(self):
        if self.sleep == 1:
            return
        self.p.save()
        if self.sleep:
            # Lay the pencil flat on the fixed sheet. Lower the other tools in hand.
            if self.role != "translate":
                self.p.translate(0, (15 if self.role == "review" else 12) * self.sleep)
            self.p.setOpacity(1 - self.sleep ** 2)
        {"details": self.details, "terms": self.terms, "translate": self.translate,
         "review": self.review, "deliver": self.deliver}[self.role]()
        self.p.restore()

    def face(self):
        glasses = self.role == "details"
        gaze = 3 * self.wave + 3 * self.pass_on
        y = 72 + 4 * self.work - 3 * self.pass_on + 5 * self.sleep
        if glasses:
            self.shape(_path((76, y), (140, y)), width=2)
        for x in ((94, 123) if glasses else (101, 127)):
            if glasses:
                self.oval(x, y, 12.5, 12.5, PAPER, 2.3)
                self.shape(_path((x - 8, y), (x - 7, y - 6, x - 2, y - 8)), width=2, stroke="#bad9f5")
            if self.sleep > .45:
                self.shape(_path((x - 6, y), (x, y + 6, x + 6, y)), width=3.5)
            else:
                self.oval(x + gaze + (3 if glasses else 0), y + (3 * self.work if glasses else 0),
                          3.5, 4.6, INK)
        mouth = 108 if glasses else 114
        self.shape(_path((mouth - 3, y + 7), (mouth, y + 11 + 2 * self.pass_on, mouth + 4, y + 7)), width=2.5)
        if self.sleep or self.pass_on:
            self.p.save()
            self.p.setOpacity(.78 * (self.sleep + self.pass_on))
            for x in ((85, 133) if glasses else (92, 137)):
                self.oval(x, y + (13 if glasses else 7), 5, 2.6, "#ffb498")
            self.p.restore()

    def slip(self, x, y, color, scale=1, checked=False):
        """A page moving out of a folder, dictionary or review queue."""
        self.p.save()
        self.p.translate(x, y)
        self.p.scale(scale, scale)
        self.p.rotate(5 + self.wave * 4)
        self.shape(_path((-21, 0), (20, 0), (20, 46), (-21, 46), (-21, 0)), PAPER)
        for top, end in ((9, 12), (16, 6), (23, 10)):
            self.shape(_path((-13, top), (end, top)), width=3, stroke=color)
        if checked:
            self.shape(_path((-6, 32), (-1, 37), (11, 25)), width=4, stroke="#00946e")
        self.p.restore()

    def details(self):
        # Read the file, tuck it back into the folder, offer the whole dossier.
        dx, dy = 12 * self.pass_on, -23 * self.pass_on + 3 * self.wave
        self.p.save()
        self.p.translate(dx, dy)
        self.shape(_path((96, 133), (98, 93), (115, 93), (121, 99), (154, 99), (154, 136)), "#f2af47")
        self.slip(135, 93 - 37 * self.work, "#98b7d5")
        self.shape(_path((94, 136), (101, 106), (120, 106), (126, 100), (164, 100),
                         (157, 133), (155, 138, 150, 138), (94, 136)), _gradient("#fff0b8", GOLD))
        self.p.restore()
        self.arm(99 + dx, 118 + dy)
        self.oval(158 + dx - 4 * self.work, 118 + dy - 53 * self.work, 6, 7, INK)

    def terms(self):
        # A page pivots about the spine. The index card rises above the book.
        self.p.save()
        self.p.translate(118 + 6 * self.pass_on, 100 + 2 * self.wave)
        self.p.rotate(-6 * self.wave)
        self.shape(_path((-38, -14), (-20, -22, 0, -5), (13, -20, 37, -17),
                         (37, 24), (-38, 23), (-38, -14)), PAPER, 2)
        if self.work:
            x = 33 * cos(pi * self.t)
            self.shape(_path((0, 10), (x / 3 + 11 * self.work, -13 - 35 * self.work, x, -14 - 23 * self.work),
                             (x, 12), (0, 24)), "#f5fbff", 1.6, "#718bae")
        if self.pass_on:
            self.slip(18, -52 * self.pass_on, "#32bd9a", .72)
        self.shape(_path((0, 1), (-38, -10), (-40, 22), (-4, 36), (3, 36),
                         (40, 22), (41, -11), (0, 1)), _gradient("#53c69e", "#208b7e"))
        self.shape(_path((0, 3), (-2, 33)), width=2, stroke="#135767")
        self.shape(_path((-28, -1), (-10, 5)), width=3, stroke=MINT)
        self.oval(-38, 8, 6, 7, INK)
        self.oval(40 - 10 * self.pass_on, 8 - 34 * self.pass_on, 6, 7, INK)
        self.p.restore()

    def translate(self):
        # A fixed sheet on the desktop. Only the handoff lifts it off the table.
        page = QTransform().translate(133 + 4 * self.pass_on, 132 - 45 * self.pass_on)
        page.rotate(-23 * self.pass_on)
        self.p.save()
        self.p.setTransform(page, True)
        self.shape(_path((-42, -3), (5, -22), (43, 3), (-4, 22), (-42, -3)), PAPER, 2.5)
        for x, y, length in ((-27, -2, 27), (-19, 3, 32), (-11, 8, 20)):
            self.shape(_path((x, y), (x + length, y - .4 * length)), width=2.8, stroke="#77a6eb")
        self.p.restore()

        # Advance along the ruled line, then return to the next line.
        stroke = sin(4 * tau * self.t) if self.action == "work" else 0
        offset = 28 * self.work + 2 * stroke
        x = 114 + offset - 18 * self.pass_on - 14 * self.sleep
        y = 135 - .4 * offset + 3 * stroke - 4 * self.pass_on
        self.p.save()
        pencil = QTransform().translate(x, y)
        pencil.rotate(44 - 18 * self.work + 3 * stroke - 63 * self.pass_on + 36 * self.sleep)
        self.p.setTransform(pencil, True)
        self.shape(_path((-9, -15), (-9, -69), (-9, -78, 9, -78, 9, -69),
                         (9, -15), (0, 1), (-9, -15)), SKY)
        self.shape(_path((4, -67), (4, -16)), width=4, stroke="#5088e1")
        self.shape(_path((-9, -15), (-4, -18), (0, -15), (5, -18), (9, -15),
                         (0, 1), (-9, -15)), "#ffe4b9", 1.8)
        self.shape(_path((-3, -5), (3, -5), (0, 1)), INK, 1)
        self.p.restore()
        grip = pencil.map(QPointF(-7, -28))
        self.arm(grip.x(), grip.y())
        hand = page.map(QPointF(30, -3))
        self.oval(hand.x(), hand.y(), 6, 7, INK)

    def review(self):
        # Focus through a moving glass, then show the marked proof.
        if self.pass_on:
            self.p.save()
            self.p.setOpacity(self.pass_on)
            self.slip(98 - 16 * self.pass_on, 104 - 40 * self.pass_on, "#a1b9da", checked=True)
            self.p.restore()
        self.arm(103, 113 - 25 * self.pass_on)
        x = 156 - 34 * self.work + 6 * self.wave
        y = 87 - 14 * self.work - 9 * self.pass_on
        self.shape(_path((x, y + 17), (x - 5, y + 38)), width=10)
        self.shape(_path((x, y + 19), (x - 5, y + 37)), width=5, stroke="#da9539")
        self.oval(x - 4, y + 30, 6, 7, INK)
        self.oval(x, y, 21, 21, _gradient("#ffecad", "#ffac3f"), 2.4)
        self.oval(x, y, 15.7, 15.7, "#fff4d9", 1.8)
        if self.work and abs(127 - x) < 12:
            self.oval(x + (127 - x) * .75, y + 2, 5, 7, INK)
        self.shape(_path((x - 11, y), (x - 8, y - 10, x, y - 11)), width=4, stroke=PAPER)

    def deliver(self):
        # Fold the lid, press the tape, or carry the parcel with alternating steps.
        dx = -26 * self.pass_on + 2 * self.wave
        dy = -11 * self.pass_on + 3 * self.wave
        if self.at_desk:
            dx, dy = -32, 10
            self.shape(_path((143, 104), (151, 123, 131, 123 - 30 * self.work)), width=6)
        self.p.save()
        self.p.translate(dx, dy)
        self.box()
        self.p.restore()
        self.arm(95 + dx, 111 + dy)
        self.oval(163 + dx - 9 * self.work, 113 + dy - 31 * self.work, 6, 7, INK)

    def box(self):
        self.shape(_path((92, 96), (147, 90), (165, 98), (162, 134), (108, 139),
                         (92, 129), (92, 96)), "#edb97d")
        self.shape(_path((92, 96), (108, 103), (108, 139), (92, 129), (92, 96)), "#ca8b55", 1.8)
        self.shape(_path((92, 96), (147, 90), (165, 98), (108, 103), (92, 96)), "#ffe2ae", 2)
        self.shape(_path((108, 95), (125, 101), (125, 116), (142, 114), (142, 100),
                         (125, 92), (108, 95)), "#fff2c7", 1.6)
        if self.work:
            self.shape(_path((92, 96), (147, 90), (165, 98 - 23 * self.work),
                             (108, 103 - 23 * self.work), (92, 96)), "#ffd194", 2)
            # Tuck a manuscript into the opening between the raised lid and the front lip.
            top = 98 - 30 * self.work
            self.shape(_path((113, 100), (111, top), (151, top - 3), (153, 97)), PAPER, 1.8)
            for dy in (7, 13, 19):
                if top + dy < 96:
                    self.shape(_path((119, top + dy), (145, top + dy - 2)), width=2.4, stroke="#7198cd")
            self.shape(_path((108, 103), (165, 98)), width=2)


def paint_parcel(p: QPainter, width: int, height: int, landed: bool) -> None:
    """Use the packer's exact carton artwork, from the carrying pose to the desk."""
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.translate(width / 2, height / 2)
    p.scale(width / 88, width / 88)
    p.translate(-129, -114)
    pose = _Pose(p, "deliver", "carry", 0)
    if landed:
        pose.oval(130, 138, 39, 5, "#30212432")
    pose.box()
    if landed:
        pose.oval(150, 122, 10, 10, "#12865c", 1.5)
        pose.shape(_path((145, 122), (149, 126), (155, 118)), width=2.6, stroke=PAPER)
    p.restore()


def paint_manuscript(p: QPainter, role: str, center: QPointF, height: float) -> None:
    """Carry the same marked sheet all the way into the next pair of hands."""
    p.save()
    p.translate(center)
    p.scale(height / 160, height / 160)
    ink = {"details": "#ecac40", "terms": "#26ae8a", "translate": "#578bea", "review": "#389785"}
    pose = _Pose(p, role, "carry", 0)
    pose.shape(_path((-26, -21), (19, -26), (25, 20), (-20, 25), (-26, -21)), ink[role])
    pose.slip(2, -27, ink[role], 1.1, checked=role == "review")
    p.restore()


@lru_cache(maxsize=256)
def portrait(role: str, height: int, dpi: float, mode: str, frame: int = 0,
             action: str = "work", *, layer: str = "all", mirrored: bool = False) -> QPixmap:
    """Render at display resolution. Keep only recently used poses, never an atlas per window."""
    size = max(1, round(height * dpi))
    pix = QPixmap(round(size * 1.2), size)
    pix.fill(Qt.GlobalColor.transparent)
    with QPainter(pix) as painter:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.scale(size / 160, size / 160)
        _Pose(painter, role, action, frame).draw(layer, mirrored)
        if mode == "dark":
            painter.resetTransform()
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceAtop)
            painter.fillRect(pix.rect(), QColor(24, 44, 79, 46))
    pix.setDevicePixelRatio(dpi)
    return pix
