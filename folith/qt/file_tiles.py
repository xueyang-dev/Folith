"""交付文件的缩略图：图案说内容，底部的色带说格式。

* 译文 = 彩色标题条 + 单栏；双语 = 「A | 文」两栏；术语表 = 表格；其余 = 缩进的数据行。
* 双语图案只有这一张：所有语言对共用，不走翻译文件，从右往左的界面里也不镜像。
  语言方向写在封面上（``library_cover``），不写在图标里。
* 全部由 :func:`paint_thumbnail` 画，没有图片文件；颜色只来自 ``format-*`` token。

:class:`FileTile` 是一个文件（缩略图 + 名称 + 大小），:class:`TileGrid` 负责排成行、
按宽度减列和方向键移动。「打开」「···」浮在缩略图右上角，只在悬停或得到焦点时显示；
它们不参与排版，所以出现和消失不会让任何东西移动。
"""
from __future__ import annotations

import math

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPainterPath, QPen, QTextLayout, QTextOption
from PySide6.QtWidgets import QMenu, QToolButton, QWidget

from . import components, delivery_model, i18n, icons, platform_ui
from . import style as style_module
from . import theme as theme_module
from .delivery_model import TECHNICAL_KEY, FileEntry, distinct_titles

#: 缩略图的设计尺寸；:func:`paint_thumbnail` 按目标矩形等比缩放。
PAGE = QSize(78, 98)
_BAND_TOP = 70.0
_PAGE_RADIUS = 5.5
#: 画在图标里的两个字是图案，不是文案：不进翻译文件，任何界面语言都一样。
_PAIR_GLYPHS = ("A", "文")

PATTERNS = ("translation", "bilingual", "terms", TECHNICAL_KEY)


# ---------------------------------------------------------------------------
# 缩略图
# ---------------------------------------------------------------------------
def _bar(painter: QPainter, x: float, y: float, width: float, height: float, colour: QColor) -> None:
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(colour)
    painter.drawRoundedRect(QRectF(x, y, width, height), height / 2, height / 2)


def _glyph(painter: QPainter, text: str, centre: float, baseline: float, size: int,
           weight: QFont.Weight, colour: QColor) -> None:
    font = QFont(style_module.font_for(style_module.current_theme()))
    font.setPixelSize(size)
    font.setWeight(weight)
    width = QFontMetricsF(font).horizontalAdvance(text)
    # 图标里的字按矢量轮廓填充，避免 Qt 在不同缩放/DPR 间复用字形位图缓存时产生子像素漂移。
    path = QPainterPath()
    path.addText(QPointF(centre - width / 2, baseline), font, text)
    painter.fillPath(path, colour)


def _paint_pattern(painter: QPainter, pattern: str, ink: QColor, line: QColor, muted: QColor) -> None:
    soft = QColor(ink)
    soft.setAlphaF(ink.alphaF() * 0.45)
    if pattern == "bilingual":
        _glyph(painter, _PAIR_GLYPHS[0], 22, 25, 16, QFont.Weight.DemiBold, muted)
        _glyph(painter, _PAIR_GLYPHS[1], 55, 25, 16, QFont.Weight.DemiBold, ink)
        painter.setPen(QPen(line, 1))
        painter.drawLine(QPointF(39, 11), QPointF(39, 59))
        for y, left, right in ((33, 23, 24), (40, 21, 22), (47, 23, 24), (54, 16, 15)):
            _bar(painter, 11, y, left, 2.6, line)
            _bar(painter, 43, y, right, 2.6, soft)
    elif pattern == "terms":
        table = QRectF(10, 12, 58, 46)
        outline = QPainterPath()
        outline.addRoundedRect(table, 2.5, 2.5)
        head = QColor(ink)
        head.setAlphaF(ink.alphaF() * 0.22)
        painter.save()
        painter.setClipPath(outline, Qt.ClipOperation.IntersectClip)
        painter.fillRect(QRectF(10, 12, 58, 10), head)
        painter.restore()
        painter.setPen(QPen(line, 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(outline)
        for y in (22, 34, 46):
            painter.drawLine(QPointF(10, y), QPointF(68, y))
        painter.drawLine(QPointF(39, 12), QPointF(39, 58))
        for y, left, right in ((27, 17, 14), (39, 14, 18), (51, 18, 12)):
            _bar(painter, 15, y, left, 2.6, line)
            _bar(painter, 44, y, right, 2.6, soft)
    elif pattern == TECHNICAL_KEY:
        for y, x, width, tinted in ((14, 11, 12, True), (23, 18, 34, False), (32, 18, 42, False),
                                    (41, 25, 28, True), (50, 18, 30, False), (59, 11, 12, True)):
            _bar(painter, x, y, width, 2.6, soft if tinted else line)
    else:
        _bar(painter, 11, 13, 30, 5, ink)
        for y, width in ((26, 54), (33, 56), (40, 50), (47, 56), (54, 34)):
            _bar(painter, 11, y, width, 2.6, line)


def paint_thumbnail(painter: QPainter, rect: QRectF, pattern: str, file_format: str,
                    *, broken: bool = False) -> None:
    """在 ``rect`` 里画一张缩略图。唯一的画法，任何页面要文件图标都用它。

    ``broken``：文件丢失或校验没通过。图案褪掉，页面描红边，正中一个叹号——
    不靠颜色也看得出这一份有问题。
    """
    t = theme_module.tokens(style_module.current_theme())
    colour = theme_module.qcolor
    tone = style_module.format_tone(file_format)
    line = colour(t["format-line"])
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.translate(rect.topLeft())
    painter.scale(rect.width() / PAGE.width(), rect.height() / PAGE.height())
    page = QRectF(0, 0, PAGE.width(), PAGE.height())
    shape = QPainterPath()
    shape.addRoundedRect(page, _PAGE_RADIUS, _PAGE_RADIUS)
    painter.fillPath(shape, colour(t["format-page"]))

    painter.save()
    painter.setOpacity(0.3 if broken else 1.0)
    _paint_pattern(painter, pattern, colour(t[f"format-{tone}-ink"]), line, colour(t["library-ink-3"]))
    painter.restore()

    painter.save()
    painter.setClipPath(shape, Qt.ClipOperation.IntersectClip)
    painter.fillRect(QRectF(0, _BAND_TOP, page.width(), page.height() - _BAND_TOP),
                     colour(t[f"format-{'other' if broken else tone}-fill"]))
    painter.restore()
    _glyph(painter, str(file_format or "FILE").upper()[:6], page.width() / 2, 88.5, 13,
           QFont.Weight.Bold, QColor(Qt.GlobalColor.white))

    danger = colour(t["library-danger"])
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(QPen(danger, 1.5) if broken else QPen(line, 1))
    inset = 0.75 if broken else 0.5
    painter.drawRoundedRect(page.adjusted(inset, inset, -inset, -inset),
                            _PAGE_RADIUS - inset, _PAGE_RADIUS - inset)
    if broken:
        centre = QPointF(page.width() / 2, _BAND_TOP / 2)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(danger)
        painter.drawEllipse(centre, 13, 13)
        mark = colour(t["format-page"])
        _bar(painter, centre.x() - 1.4, centre.y() - 7.5, 2.8, 9, mark)
        painter.setBrush(mark)
        painter.drawEllipse(QPointF(centre.x(), centre.y() + 5.6), 1.7, 1.7)
    painter.restore()


# ---------------------------------------------------------------------------
# 一个文件
# ---------------------------------------------------------------------------
def _name_lines(text: str, font: QFont, width: float, limit: int) -> list[str]:
    """名称折成最多 ``limit`` 行，放不下的在最后一行收成省略号。"""
    layout = QTextLayout(text, font)
    option = QTextOption()
    option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
    layout.setTextOption(option)
    starts = []
    layout.beginLayout()
    try:
        while True:
            line = layout.createLine()
            if not line.isValid():
                break
            line.setLineWidth(width)
            starts.append((line.textStart(), line.textLength()))
    finally:
        layout.endLayout()
    rows = [text[start:start + length].strip() for start, length in starts[:limit]]
    if len(starts) > limit:
        rows[-1] = QFontMetricsF(font).elidedText(text[starts[limit - 1][0]:].strip(),
                                                 Qt.TextElideMode.ElideRight, width)
    return rows


def _font(size: str, weight: QFont.Weight) -> QFont:
    font = QFont(style_module.font_for(style_module.current_theme()))
    font.setPixelSize(theme_module.FONT_SIZES[size])
    font.setWeight(weight)
    return font


#: 量过的格子宽度：语言和字体不变就不再量（交付页每秒刷新一次）。
_WIDTHS: dict[tuple, int] = {}


def _fitting_width(name_font: QFont, note_font: QFont, alert_font: QFont) -> int:
    names, notes = QFontMetricsF(name_font), QFontMetricsF(note_font)
    alerts = QFontMetricsF(alert_font)
    titles = [delivery_model.asset_title(name) for name in delivery_model.KNOWN_FILES]
    widest = max(
        max(names.horizontalAdvance(word) for title in titles for word in title.split()),
        # 字体的度量和真正画出来的宽度差一点，说明那一行只有一行，多留 6%。
        max(notes.horizontalAdvance(delivery_model.asset_summary(name)) / 0.94
            for name in delivery_model.KNOWN_FILES),
        max(alerts.horizontalAdvance(text) / 0.94 for text in delivery_model.alert_notes()))
    margin = 2 * theme_module.SPACE["xs"]
    width = max(FileTile.MIN_WIDTH, math.ceil(widest) + margin)
    while any(len(_name_lines(title, name_font, width - margin, FileTile.MAX_NAME_LINES + 1))
              > FileTile.MAX_NAME_LINES for title in titles):
        width += 2
    return width


def tile_width() -> int:
    """一格多宽。按现在的语言和字体量出来：我们自己起的名称三行之内写得全，也不从词中间断开。

    中文和大多数字体下就是 :attr:`FileTile.MIN_WIDTH`；字更宽时格子跟着变宽，由网格减列。
    """
    weight = QFont.Weight
    fonts = (_font("body", weight.DemiBold), _font("label", weight.Normal),
             _font("label", weight.DemiBold))
    key = (i18n.language(), *(font.key() for font in fonts))
    if key not in _WIDTHS:
        _WIDTHS[key] = _fitting_width(*fonts)
    return _WIDTHS[key]


def tile_inset() -> int:
    """缩略图离格子边的距离：外面的标题缩进这么多，就和第一张缩略图左对齐。"""
    return (tile_width() - PAGE.width()) // 2


class FileTile(QWidget):
    """一个交付文件：缩略图、名称、大小（交付前是一句说明）。"""

    MIN_WIDTH = 118
    TOP, BOTTOM, GAP = theme_module.SPACE["md"], theme_module.SPACE["sm"], theme_module.SPACE["sm"]
    NAME_LINE, NOTE_LINE = 18, 16
    #: 我们自己起的名称最多三行；直接显示文件名时（可能很长）两行就省略。
    MAX_NAME_LINES, MAX_FILE_NAME_LINES = 3, 2

    openRequested = Signal(str)
    revealRequested = Signal(str)
    saveCopyRequested = Signal(str)
    copyPathRequested = Signal(str)
    infoRequested = Signal(str)
    #: 方向键想去哪边：-1 / +1 是前后一个，-2 / +2 是上下一行，±3 是头尾。
    moveRequested = Signal(int)
    focused = Signal()

    def __init__(self, entry: FileEntry, title: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.entry = entry
        self._title = title or distinct_titles([entry.name])[0]
        self._hover = False
        self._name_rows = 1
        self._width = tile_width()
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.open_button = self.more_button = None
        parts = [self._title, entry.format, entry.size_text]
        self.setAccessibleName(_comma().join(parts))
        self.setToolTip(self._tooltip())
        if not entry.planned:
            self._build_actions()
        self.set_name_rows(1)

    # ---- 内容 ----
    def title(self) -> str:
        return self._title

    def caption(self) -> str:
        """名称下面那一行：大小、「文件缺失」或交付前的说明。"""
        return self.entry.size_text

    def pattern(self) -> str:
        return self.entry.group

    def is_broken(self) -> bool:
        return self.entry.missing or self.entry.damaged

    def _tooltip(self) -> str:
        if self.entry.missing:
            return i18n.tr("{v0}\n文件在磁盘上找不到；交付后的版本不可修改，请重新生成交付或从备份恢复。",
                           v0=self.entry.name)
        if self.entry.damaged:
            return i18n.tr("{v0}\n文件内容和交付时的记录不一致；请重新生成交付或从备份恢复。",
                           v0=self.entry.name)
        if self.entry.planned:
            return ""
        return i18n.tr("{v0}\n大小：{v1}", v0=self.entry.name, v1=self.entry.size_text)

    # ---- 尺寸 ----
    def name_font(self) -> QFont:
        return _font("body", QFont.Weight.DemiBold)

    def name_lines(self, limit: int = MAX_NAME_LINES) -> list[str]:
        """名称在格子里排成的那几行；放不下的部分在最后一行省略。"""
        if self._title == self.entry.name.rsplit("/", 1)[-1]:
            limit = min(limit, self.MAX_FILE_NAME_LINES)
        return _name_lines(self._title, self.name_font(),
                           self._width - 2 * theme_module.SPACE["xs"], limit)

    def set_name_rows(self, rows: int) -> None:
        """名称留几行：同一个网格里所有格子一样高，大小那一行才对得齐。"""
        self._name_rows = max(1, min(rows, self.MAX_NAME_LINES))
        self.setFixedSize(self._width, self.TOP + PAGE.height() + self.GAP
                          + self._name_rows * self.NAME_LINE + self.NOTE_LINE + self.BOTTOM)

    def page_rect(self) -> QRect:
        return QRect(QPoint((self._width - PAGE.width()) // 2, self.TOP), PAGE)

    # ---- 操作 ----
    def _build_actions(self) -> None:
        name = self.entry.name
        self.open_button = self._action_button(
            "external-link", i18n.tr('文件在磁盘上找不到，无法打开') if self.entry.missing
            else i18n.tr('用默认应用打开'))
        self.open_button.setAccessibleName(i18n.tr('打开 {v0}', v0=name))
        self.open_button.setEnabled(not self.entry.missing)
        self.open_button.clicked.connect(self._open)
        # 菜单按钮用 QToolButton + InstantPopup：Space 和回车都能打开菜单。
        self.more_button = self._action_button("more", i18n.tr('更多操作'))
        self.more_button.setAccessibleName(i18n.tr('{v0} 的更多操作', v0=name))
        self.more_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.more_button.setMenu(self._build_menu())
        self.more_button.menu().aboutToHide.connect(self._sync_actions)
        components.enable_menu_enter(self.more_button)

    def _action_button(self, icon: str, tip: str) -> QToolButton:
        button = QToolButton(self)
        button.setObjectName("fileTileAction")
        button.setIcon(icons.icon(icon, 14, "library-ink-2"))
        button.setIconSize(QSize(14, 14))
        button.setToolTip(tip)
        button.hide()
        button.installEventFilter(self)
        return button

    def _build_menu(self) -> QMenu:
        name, usable = self.entry.name, not self.entry.missing
        menu = QMenu(self.more_button)

        def add(icon: str, text: str, signal, enabled: bool = True) -> None:
            action = menu.addAction(icons.icon(icon, 16, "text-secondary"), text)
            action.setEnabled(enabled)
            action.triggered.connect(lambda: signal.emit(name))

        add("external-link", i18n.tr('打开文件'), self.openRequested, usable)
        add("folder", i18n.tr('在{v0}中显示', v0=platform_ui.file_manager_name()),
            self.revealRequested, usable)
        menu.addSeparator()
        add("save", i18n.tr('另存文件副本…'), self.saveCopyRequested, usable)
        add("copy", i18n.tr('复制文件路径'), self.copyPathRequested)
        menu.addSeparator()
        add("info", i18n.tr('查看文件信息…'), self.infoRequested)
        return menu

    def _open(self) -> None:
        if not self.entry.planned and not self.entry.missing:
            self.openRequested.emit(self.entry.name)

    def actions_visible(self) -> bool:
        return self.open_button is not None and not self.open_button.isHidden()

    def _sync_actions(self) -> None:
        if self.open_button is None:
            return
        inside = self.hasFocus() or self.open_button.hasFocus() or self.more_button.hasFocus()
        shown = self._hover or inside or self.more_button.menu().isVisible()
        for button in (self.open_button, self.more_button):
            button.setVisible(shown)
        self.update()

    # ---- 事件 ----
    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().resizeEvent(event)
        self._place_actions()

    def changeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().changeEvent(event)
        if event.type() == QEvent.Type.LayoutDirectionChange:
            self._place_actions()
        elif event.type() in (QEvent.Type.StyleChange, QEvent.Type.PaletteChange):
            self.update()

    def _place_actions(self) -> None:
        if self.open_button is None:
            return
        side = 26
        x = theme_module.SPACE["xs"] if self.isRightToLeft() \
            else self.width() - side - theme_module.SPACE["xs"]
        for index, button in enumerate((self.open_button, self.more_button)):
            button.setGeometry(x, 5 + index * (side + 3), side, side)

    def eventFilter(self, _watched, event) -> bool:  # noqa: N802 - Qt 命名
        if event.type() in (QEvent.Type.FocusIn, QEvent.Type.FocusOut):
            self._sync_actions()
        return False

    def enterEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().enterEvent(event)
        self._hover = True
        self._sync_actions()

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().leaveEvent(event)
        self._hover = False
        self._sync_actions()

    def focusInEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().focusInEvent(event)
        self._sync_actions()
        self.focused.emit()

    def focusOutEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().focusOutEvent(event)
        # Tab 从格子走到「打开」：先别藏，等焦点真的落到别处再收。
        if event.reason() != Qt.FocusReason.PopupFocusReason:
            self._sync_actions()

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.MouseButton.LeftButton:
            self._open()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def contextMenuEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if self.more_button is not None:
            self.more_button.menu().popup(event.globalPos())
            event.accept()

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        key = event.key()
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._open()
            event.accept()
            return
        forward = -1 if self.isRightToLeft() else 1
        step = {Qt.Key.Key_Right: forward, Qt.Key.Key_Left: -forward, Qt.Key.Key_Down: 2,
                Qt.Key.Key_Up: -2, Qt.Key.Key_End: 3, Qt.Key.Key_Home: -3}.get(key)
        if step is not None:
            self.moveRequested.emit(step)
            event.accept()
            return
        super().keyPressEvent(event)

    # ---- 绘制 ----
    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt 命名
        t = theme_module.tokens(style_module.current_theme())
        colour = theme_module.qcolor
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        frame = QRectF(self.rect())
        if self.actions_visible():
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(colour(t["library-hover"]))
            painter.drawRoundedRect(frame, theme_module.RADIUS["md"], theme_module.RADIUS["md"])
        if self.hasFocus():
            painter.setPen(QPen(colour(t["accent"]), 2))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(frame.adjusted(1, 1, -1, -1), theme_module.RADIUS["md"] - 1,
                                    theme_module.RADIUS["md"] - 1)
        paint_thumbnail(painter, QRectF(self.page_rect()), self.pattern(), self.entry.format,
                        broken=self.is_broken())
        option = QTextOption(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)
        option.setWrapMode(QTextOption.WrapMode.NoWrap)
        option.setTextDirection(self.layoutDirection())
        margin = theme_module.SPACE["xs"]
        y = self.page_rect().bottom() + 1 + self.GAP
        font = self.name_font()
        painter.setFont(font)
        painter.setPen(colour(t["library-ink"]))
        for row in self.name_lines(self._name_rows):
            painter.drawText(QRectF(margin, y, self.width() - 2 * margin, self.NAME_LINE), row, option)
            y += self.NAME_LINE
        font.setPixelSize(theme_module.FONT_SIZES["label"])
        font.setWeight(QFont.Weight.DemiBold if self.is_broken() else QFont.Weight.Normal)
        painter.setFont(font)
        painter.setPen(colour(t["library-danger" if self.is_broken() else "library-ink-3"]))
        note = QFontMetricsF(font).elidedText(self.caption(), Qt.TextElideMode.ElideRight,
                                              self.width() - 2 * margin)
        painter.drawText(QRectF(margin, y, self.width() - 2 * margin, self.NOTE_LINE), note, option)
        painter.end()


def _comma() -> str:
    return "，" if i18n.language().startswith("zh") else ", "


# ---------------------------------------------------------------------------
# 一组文件
# ---------------------------------------------------------------------------
class TileGrid(QWidget):
    """从行首开始排，每行最多五个，放不下就减列；整组只占一个 Tab 位，组内用方向键。"""

    MAX_COLUMNS = 5
    GAP_X, GAP_Y = theme_module.SPACE["xs"], theme_module.SPACE["xs"]

    openRequested = Signal(str)
    revealRequested = Signal(str)
    saveCopyRequested = Signal(str)
    copyPathRequested = Signal(str)
    infoRequested = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.tiles: list[FileTile] = []
        self._entries: tuple[FileEntry, ...] | None = None
        self._language = ""
        self._tile_width = tile_width()

    def set_entries(self, entries) -> None:
        """内容没变就不重建（交付页每秒刷新一次）。"""
        entries = tuple(entries)
        if entries == self._entries and self._language == i18n.language():
            return
        self._entries, self._language = entries, i18n.language()
        self._tile_width = tile_width()
        for tile in self.tiles:
            tile.hide()
            tile.setParent(None)
            tile.deleteLater()
        self.tiles = []
        for entry, title in zip(entries, distinct_titles(item.name for item in entries)):
            tile = FileTile(entry, title, self)
            tile.openRequested.connect(self.openRequested)
            tile.revealRequested.connect(self.revealRequested)
            tile.saveCopyRequested.connect(self.saveCopyRequested)
            tile.copyPathRequested.connect(self.copyPathRequested)
            tile.infoRequested.connect(self.infoRequested)
            tile.moveRequested.connect(lambda step, source=tile: self._move(source, step))
            tile.focused.connect(lambda source=tile: self._set_current(source))
            self.tiles.append(tile)
            tile.show()
        rows = max((len(tile.name_lines()) for tile in self.tiles), default=1)
        for tile in self.tiles:
            tile.set_name_rows(rows)
        self._set_current(self.tiles[0] if self.tiles else None)
        self._arrange()

    def columns(self) -> int:
        fits = (self.width() + self.GAP_X) // (self._tile_width + self.GAP_X)
        return max(1, min(self.MAX_COLUMNS, fits))

    def _arrange(self) -> None:
        columns = self.columns()
        height = 0
        for index, tile in enumerate(self.tiles):
            row, column = divmod(index, columns)
            x = column * (self._tile_width + self.GAP_X)
            if self.isRightToLeft():
                x = self.width() - x - self._tile_width
            tile.move(x, row * (tile.height() + self.GAP_Y))
            height = tile.geometry().bottom() + 1
        if self.minimumHeight() != height or self.maximumHeight() != height:
            self.setFixedHeight(height)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().resizeEvent(event)
        self._arrange()

    def changeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().changeEvent(event)
        if event.type() == QEvent.Type.LayoutDirectionChange:
            self._arrange()

    def _set_current(self, current: FileTile | None) -> None:
        for tile in self.tiles:
            policy = (Qt.FocusPolicy.NoFocus if tile.entry.planned
                      else Qt.FocusPolicy.StrongFocus if tile is current
                      else Qt.FocusPolicy.ClickFocus)
            if tile.focusPolicy() != policy:
                tile.setFocusPolicy(policy)

    def _move(self, source: FileTile, step: int) -> None:
        here = self.tiles.index(source)
        last = len(self.tiles) - 1
        if abs(step) == 3:
            target = last if step > 0 else 0
        elif abs(step) == 2:
            target = here + (1 if step > 0 else -1) * self.columns()
            if target > last and here // self.columns() < last // self.columns():
                target = last           # 最后一行不满时，往下落到最后一个
        else:
            target = here + step
        if 0 <= target <= last and target != here:
            self.tiles[target].setFocus(Qt.FocusReason.TabFocusReason)
