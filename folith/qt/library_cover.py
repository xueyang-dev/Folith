"""任务库的封面：有原书封面就用原书封面，没有就把书名用衬线体排在有书脊的柔和底色上。

书名封面立刻就有，原书封面由 :mod:`folith.qt.source_covers` 在后台读，读到后淡入换上。
底色由任务号算出来，同一任务每次打开都一样，不需要多存一个字段。
"""
from __future__ import annotations

import math
import unicodedata
import zlib
from functools import lru_cache

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (QBrush, QColor, QFont, QFontMetricsF, QImage, QPainter, QPainterPath,
                           QPixmap, QRegion, QTextLayout, QTextOption, QTransform)
from PySide6.QtWidgets import QWidget

from . import motion, source_covers
from . import style as style_module
from . import theme as theme_module

#: 高 / 宽。
ASPECT = 1.345
PALETTES = 6
#: 切口一侧与书脊一侧的圆角（px）：真正的书脊几乎是直的。
RADIUS_EDGE, RADIUS_SPINE = 6.0, 3.0
#: 窄于这个宽度按小封面排（「继续上次的工作」）：字小一档、不写页脚。
SMALL_WIDTH = 120
#: 封面页脚（格式、语言方向）比书名淡一点。
FOOT_ALPHA = 0.78
#: 原书封面的高宽比在这个范围里就铺满（裁掉一点边），之外的整张放进来，两边留底色。
FILL_ASPECTS = (1.12, 1.75)


def palette_index(job_id: str) -> int:
    """任务号 → 1…6 号封面色。``hash()`` 每次启动都不同，不能用。"""
    return zlib.crc32(str(job_id or "").encode("utf-8")) % PALETTES + 1


def is_rtl(text: str) -> bool:
    """第一个有方向的字符是从右到左的（与 Unicode 双向算法的段落规则一致）。"""
    for char in str(text or ""):
        if char.isalpha():
            return unicodedata.bidirectional(char) in ("R", "AL")
    return False


def serif_font(size: int) -> QFont:
    font = QFont()
    font.setFamilies(list(theme_module.SERIF_STACK))
    font.setPixelSize(size)
    return font


def cover_path(rect: QRectF, spine_right: bool = False) -> QPainterPath:
    """书的轮廓：书脊一侧两个小圆角，切口一侧两个大圆角。"""
    left, right = (RADIUS_EDGE, RADIUS_SPINE) if spine_right else (RADIUS_SPINE, RADIUS_EDGE)
    path = QPainterPath()
    path.moveTo(rect.left() + left, rect.top())
    path.lineTo(rect.right() - right, rect.top())
    path.arcTo(QRectF(rect.right() - 2 * right, rect.top(), 2 * right, 2 * right), 90, -90)
    path.lineTo(rect.right(), rect.bottom() - right)
    path.arcTo(QRectF(rect.right() - 2 * right, rect.bottom() - 2 * right, 2 * right, 2 * right), 0, -90)
    path.lineTo(rect.left() + left, rect.bottom())
    path.arcTo(QRectF(rect.left(), rect.bottom() - 2 * left, 2 * left, 2 * left), 270, -90)
    path.lineTo(rect.left(), rect.top() + left)
    path.arcTo(QRectF(rect.left(), rect.top(), 2 * left, 2 * left), 180, -90)
    path.closeSubpath()
    return path


def ring_path(rect: QRectF) -> QPainterPath:
    """选中 / 焦点的一圈：离封面 3px，圆角跟着封面放大。"""
    grown = rect.adjusted(-4, -4, 4, 4)
    path = QPainterPath()
    path.addRoundedRect(grown, RADIUS_EDGE + 2, RADIUS_EDGE + 2)
    return path


# ---------------------------------------------------------------------------
# 投影：先画好存着，悬停时只改两张图的浓淡
# ---------------------------------------------------------------------------
#: 投影图比封面每边多出来的留白（px）。
SHADOW_MARGIN = 26


@lru_cache(maxsize=24)
def _shadow(width: int, height: int, ratio: float, ink: int, raised: bool) -> QPixmap:
    """一层贴边的接触影加一层柔和的漫射影，按高斯衰减叠二十层，看不出台阶。"""
    margin = SHADOW_MARGIN
    image = QImage(math.ceil((width + 2 * margin) * ratio), math.ceil((height + 2 * margin) * ratio),
                   QImage.Format.Format_ARGB32_Premultiplied)
    image.setDevicePixelRatio(ratio)
    image.fill(Qt.GlobalColor.transparent)
    colour = QColor.fromRgba(ink)
    strength = colour.alphaF()
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setPen(Qt.PenStyle.NoPen)
    page = QRectF(margin, margin, width, height)
    # (模糊半径, 下移, 浓度)
    for blur, drop, share in (((3, 1, 0.9), (20, 10, 1.0)) if raised else ((2, 1, 0.8), (13, 5, 0.62))):
        steps = max(4, int(blur * 1.5))
        weights = [math.exp(-((step + 0.5) / steps * 1.9) ** 2) for step in range(steps)]
        total = sum(weights)
        for step in range(steps):
            # 从外往里叠：每层只加很少一点，内圈累加到完整浓度。
            spread = blur * (1 - 2 * step / steps) * 0.75
            tint = QColor(colour)
            tint.setAlphaF(min(1.0, strength * share * weights[steps - 1 - step] / total * 1.15))
            painter.setBrush(tint)
            rect = page.adjusted(-spread, -spread, spread, spread).translated(0, drop)
            radius = max(2.0, RADIUS_EDGE + spread)
            painter.drawRoundedRect(rect, radius, radius)
    painter.end()
    return QPixmap.fromImage(image)


def paint_shadow(painter: QPainter, rect: QRectF, lift: float = 0.0) -> None:
    """封面的投影：``lift`` 从 0 到 1，平放 → 抬起。

    被封面挡住的那一大块不画（滚动时每张卡省一半以上的像素）。
    """
    ratio = painter.device().devicePixelRatioF() if painter.device() is not None else 1.0
    ink = theme_module.qcolor(theme_module.tokens(style_module.current_theme())["cover-shadow"]).rgba()
    corner = QPointF(rect.x() - SHADOW_MARGIN, rect.y() - SHADOW_MARGIN)
    size = (round(rect.width()), round(rect.height()), round(ratio, 2), ink)
    lift = max(0.0, min(1.0, lift))
    painter.save()
    inset = int(RADIUS_EDGE) + 1            # 圆角外面还看得见投影
    reach = QRegion(QRectF(corner.x(), corner.y(), rect.width() + 2 * SHADOW_MARGIN,
                           rect.height() + 2 * SHADOW_MARGIN).toAlignedRect())
    painter.setClipRegion(reach.subtracted(QRegion(
        rect.toRect().adjusted(inset, inset, -inset, -inset))), Qt.ClipOperation.IntersectClip)
    if lift < 1.0:
        painter.setOpacity(1.0 - lift)
        painter.drawPixmap(corner, _shadow(*size, False))
    if lift > 0.0:
        painter.setOpacity(lift)
        painter.drawPixmap(corner, _shadow(*size, True))
    painter.restore()


# ---------------------------------------------------------------------------
# 书名排版
# ---------------------------------------------------------------------------
def _lines(text: str, font: QFont, width: float, rtl: bool, *,
           anywhere: bool) -> tuple[list[tuple[int, int]], bool]:
    """按宽度折行：``[(起点, 长度)]``，以及有没有哪一行仍然超宽（一个词就放不下）。"""
    option = QTextOption()
    option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere if anywhere
                       else QTextOption.WrapMode.WordWrap)
    option.setTextDirection(Qt.LayoutDirection.RightToLeft if rtl else Qt.LayoutDirection.LeftToRight)
    layout = QTextLayout(text, font)
    layout.setTextOption(option)
    rows, over = [], False
    layout.beginLayout()
    try:
        while True:
            line = layout.createLine()
            if not line.isValid():
                break
            line.setLineWidth(width)
            over = over or line.naturalTextWidth() > width + 0.5
            rows.append((line.textStart(), line.textLength()))
    finally:
        layout.endLayout()
    return rows, over


@lru_cache(maxsize=512)
def fit_title(text: str, width: int, height: int, sizes: tuple[int, ...]) -> tuple[int, tuple[str, ...]]:
    """书名排进 ``width×height``：``(字号, 各行)``。

    从最大一档往下试，选第一个能整词折行、又放得下的字号。到最小一档还放不下：
    没有空格的长词允许在词中间断开，行数超出的部分在最后一行用「…」收尾。
    """
    rtl = is_rtl(text)
    for size in sizes:
        font = serif_font(size)
        rows, over = _lines(text, font, width, rtl, anywhere=False)
        room = max(1, int(height // line_height(size)))
        if not over and len(rows) <= room:
            return size, tuple(text[start:start + length].strip() for start, length in rows)
    size = sizes[-1]
    font = serif_font(size)
    rows, _over = _lines(text, font, width, rtl, anywhere=True)
    room = max(1, int(height // line_height(size)))
    out = [text[start:start + length].strip() for start, length in rows[:room]]
    if len(rows) > room:
        out[-1] = QFontMetricsF(font).elidedText(text[rows[room - 1][0]:].strip(),
                                                Qt.TextElideMode.ElideRight, width)
    return size, tuple(out)


def line_height(size: int) -> float:
    return size * 1.24


class BookCover(QWidget):
    """一本书的正面。接口与 ``components.CoverArt`` 相同的那部分供飞行动画使用。"""

    #: 换上（或撤下）了原书封面。在绘制途中也会发出：要改尺寸的接收方须排队处理。
    artChanged = Signal()

    SIZES = theme_module.COVER_SIZES
    SMALL_SIZES = theme_module.COVER_SIZES_SMALL

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._title = ""
        self._format = ""
        self._pair = ""
        self._palette = 1
        self._ghost = False
        self._lift = 0.0
        self._picture: QPixmap | None = None
        self._picture_key: tuple = ()
        # 原书封面：画到这本书时才去要，读到之前先显示书名封面。
        self._job_id = ""
        self._asked = False
        self._art: QImage | None = None
        self._drawn: QPixmap | None = None          # 淡入时垫在下面的书名封面
        self._art_shown = 1.0
        self._motion = motion.Motion(self)
        source_covers.loader().ready.connect(self._art_ready)

    # ---- 内容 ----
    def set_book(self, job_id: str, title: str, fmt: str = "", pair: str = "") -> None:
        content = (palette_index(job_id), title, fmt, pair)
        if content != (self._palette, self._title, self._format, self._pair):
            self._palette, self._title, self._format, self._pair = content
            self.update()
        if job_id != self._job_id:
            self._job_id = str(job_id or "")
            self._set_art(None)
        self._asked = False         # 原文可能换过：下次画的时候再核对一次

    def has_art(self) -> bool:
        """现在显示的是原书封面吗。"""
        return self._art is not None

    def _set_art(self, image: QImage | None, *, fade: bool = False) -> None:
        if image is self._art:
            return
        self._drawn = self._picture if fade and image is not None else None
        self._art, self._picture = image, None
        if self._drawn is not None:
            self._motion.animate("art", 0.0, 1.0, self._show_art, kind="local")
        else:
            self._motion.stop("art")
            self._art_shown = 1.0
        self.artChanged.emit()
        self.update()

    def art_aspect(self) -> float:
        """原书封面的高宽比；还没有原书封面时是 0。"""
        return self._art.height() / self._art.width() if self._art is not None else 0.0

    def _show_art(self, value: float) -> None:
        self._art_shown = max(0.0, min(1.0, float(value)))
        if self._art_shown >= 1.0:
            self._drawn = None
        self.update()

    def _art_ready(self, job_id: str) -> None:
        if job_id == self._job_id and self._asked:
            self._set_art(source_covers.request(self._job_id, self._format), fade=self.isVisible())

    def title(self) -> str:
        return self._title

    def pair(self) -> str:
        return self._pair

    def palette_number(self) -> int:
        return self._palette

    def spine_on_right(self) -> bool:
        """从右往左读的书，书脊在右边。"""
        return is_rtl(self._title)

    def title_lines(self) -> tuple[int, tuple[str, ...]]:
        area = self._title_rect()
        return fit_title(self._title, int(area.width()), int(area.height()),
                         self.SMALL_SIZES if self._small() else self.SIZES)

    # ---- 飞行动画要用的接口 ----
    def page_rect(self) -> QRectF:
        return QRectF(self.rect())

    def radius(self) -> float:
        return RADIUS_EDGE

    def is_ghost(self) -> bool:
        return self._ghost

    def set_ghost(self, ghost: bool) -> None:
        self._ghost = bool(ghost)
        (self.parentWidget() or self).update()      # 影子和选中框是卡片画的

    def set_lift(self, value: float) -> None:
        self._lift = float(value)

    def lift(self) -> float:
        return self._lift

    # ---- 尺寸 ----
    def _small(self) -> bool:
        return self.width() < SMALL_WIDTH

    def _pads(self) -> tuple[float, float, float]:
        """（书脊一侧, 切口一侧, 上下）的留白。"""
        return (10.0, 7.0, 13.0) if self._small() else (16.0, 13.0, 19.0)

    def _content_rect(self) -> QRectF:
        spine, edge, top = self._pads()
        left, right = (edge, spine) if self.spine_on_right() else (spine, edge)
        return QRectF(self.rect()).adjusted(left, top, -right, -top)

    def _title_rect(self) -> QRectF:
        rect = self._content_rect()
        return rect if self._small() else rect.adjusted(0, 0, 0, -26)

    # ---- 绘制 ----
    def changeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().changeEvent(event)
        if event.type() in (QEvent.Type.StyleChange, QEvent.Type.PaletteChange):
            self.update()

    def _render(self) -> QPixmap:
        """封面画一次存成图：滚动和悬停时只搬图，不重新排字。"""
        theme = style_module.current_theme()
        ratio = self.devicePixelRatioF() or 1.0
        key = (self._title, self._format, self._pair, self._palette, theme, ratio,
               self.width(), self.height())
        if self._picture is not None and self._picture_key == key:
            return self._picture
        picture = QPixmap(max(1, math.ceil(self.width() * ratio)),
                          max(1, math.ceil(self.height() * ratio)))
        picture.setDevicePixelRatio(ratio)
        picture.fill(Qt.GlobalColor.transparent)
        painter = QPainter(picture)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        self._paint_book(painter, theme_module.tokens(theme))
        painter.end()
        self._picture, self._picture_key = picture, key
        return picture

    def _paint_book(self, painter: QPainter, tokens: dict) -> None:
        colour = theme_module.qcolor
        rect = QRectF(self.rect())
        right = self.spine_on_right()
        outline = cover_path(rect, right)
        painter.fillPath(outline, colour(tokens[f"cover-{self._palette}-bg"]))
        if self._art is not None:
            self._paint_art(painter, rect, outline)
        ink = colour(tokens[f"cover-{self._palette}-ink"])
        # 书脊：离边 6px 的一道压痕。
        inset = 5.0 if self._small() else 6.0
        x = rect.right() - inset - 1 if right else rect.left() + inset
        painter.fillRect(QRectF(x, rect.top(), 1.0, rect.height()), colour(tokens["cover-spine"]))
        # 边缘一圈极淡的线：浅色封面在白底上、深色封面在黑底上都有边。
        painter.strokePath(cover_path(rect.adjusted(0.5, 0.5, -0.5, -0.5), right),
                           colour(tokens["cover-edge"]))
        if self._art is not None:
            return

        area = self._title_rect()
        size, lines = self.title_lines()
        font = serif_font(size)
        painter.setFont(font)
        painter.setPen(ink)
        rtl = is_rtl(self._title)
        option = QTextOption()
        option.setWrapMode(QTextOption.WrapMode.NoWrap)
        option.setTextDirection(Qt.LayoutDirection.RightToLeft if rtl else Qt.LayoutDirection.LeftToRight)
        # AlignLeft 在从右到左的段落里表示「起始边」，也就是右边。
        option.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        step = line_height(size)
        for index, line in enumerate(lines):
            painter.drawText(QRectF(area.left(), area.top() - size * 0.16 + index * step,
                                    area.width(), step * 1.6), line, option)
        if self._small():
            return
        foot = self._content_rect()
        small = QFont(self.font())
        small.setPixelSize(theme_module.FONT_SIZES["caption"])
        painter.setFont(small)
        metrics = QFontMetricsF(small)
        soft = QColor(ink)
        soft.setAlphaF(FOOT_ALPHA)
        painter.setPen(soft)
        band = QRectF(foot.left(), foot.bottom() - metrics.height(), foot.width(), metrics.height())
        pair_width = metrics.horizontalAdvance(self._pair)
        painter.drawText(band, int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignAbsolute
                                   | Qt.AlignmentFlag.AlignVCenter),
                         metrics.elidedText(self._pair, Qt.TextElideMode.ElideRight, band.width()))
        if metrics.horizontalAdvance(self._format) + pair_width + 10 <= band.width():
            painter.drawText(band, int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignAbsolute
                                       | Qt.AlignmentFlag.AlignVCenter), self._format)

    def _paint_art(self, painter: QPainter, rect: QRectF, outline: QPainterPath) -> None:
        art = self._art
        width, height = art.width(), art.height()
        fill = FILL_ASPECTS[0] <= height / width <= FILL_ASPECTS[1]
        scale = (max if fill else min)(rect.width() / width, rect.height() / height)
        target = QRectF(0, 0, width * scale, height * scale)
        target.moveCenter(rect.center())
        # 用图当画刷填轮廓：圆角是平滑的（裁剪路径不做抗锯齿）。
        brush = QBrush(art)
        brush.setTransform(QTransform.fromTranslate(target.x(), target.y()).scale(scale, scale))
        shape = outline
        if not fill:
            inner = QPainterPath()
            inner.addRect(target)
            shape = outline.intersected(inner)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.fillPath(shape, brush)

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt 命名
        if self._ghost:
            return
        if not self._asked:
            self._asked = True
            found = source_covers.request(self._job_id, self._format)
            if found is not None or not source_covers.loader().pending(self._job_id):
                self._set_art(found)
        painter = QPainter(self)
        if self._drawn is not None:
            painter.drawPixmap(self.rect(), self._drawn)
            painter.setOpacity(self._art_shown)
        painter.drawPixmap(0, 0, self._render())
        painter.end()
