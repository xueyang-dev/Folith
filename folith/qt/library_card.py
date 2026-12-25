"""任务库里的一本书：封面、书名一行、状态一行，右端的「···」。

卡片只管自己的样子和手感；选中了谁、方向键去哪、菜单里有什么由
:class:`folith.qt.library_view.HomeView` 决定（它知道全部顺序）。
"""
from __future__ import annotations

from PySide6.QtCore import QEvent, QMargins, QPoint, QPointF, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import QToolButton, QWidget

from folith.application.next_step import next_step_for_row

from . import components, i18n, icons, library_cover, library_text, motion
from . import style as style_module
from . import theme as theme_module


def card_signature(row, pair: str) -> tuple:
    """卡片上画得出来的一切：没变就继续用原来那张卡。"""
    status = library_text.status_of(row)
    return (row.job_id, row.filename, row.segment_count, row.updated_at, row.attention_count,
            row.project_id, pair, status.text, status.tone, status.detail, status.percent)


class MoreButton(QToolButton):
    """「···」：位置一直占着，指到卡片或键盘走到这里才显出来，所以旁边的字不会动。"""

    SIDE = 24

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("libraryMore")
        self.setFixedSize(self.SIDE, self.SIDE)
        self.setIcon(icons.icon("more", 16, "library-ink"))
        self.setIconSize(QSize(16, 16))
        self.setToolTip(i18n.tr("更多操作"))
        self.setAccessibleName(i18n.tr("更多操作"))
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._shown = 0.0
        self._motion = motion.Motion(self)
        # 看不见的时候点不到：鼠标直接落在下面的卡片上（选中这本书，不弹菜单）。
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def reveal(self, shown: bool) -> None:
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, not shown)
        target = 1.0 if shown else 0.0
        if target != self._shown or self._motion.running("reveal"):
            self._motion.animate("reveal", self._shown, target, self._set_shown, kind="local")

    def revealed(self) -> float:
        return self._shown

    def _set_shown(self, value: float) -> None:
        self._shown = float(value)
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt 命名
        if self._shown <= 0.0:
            return
        tokens = theme_module.tokens(style_module.current_theme())
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setOpacity(min(1.0, self._shown))
        strong = self.underMouse() or self.isDown()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(theme_module.qcolor(tokens["library-field-hover" if strong else "library-field"]))
        radius = theme_module.RADIUS["sm"]
        painter.drawRoundedRect(QRectF(self.rect()), radius, radius)
        if self.hasFocus():
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(theme_module.qcolor(tokens["accent"]), 2))
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), radius - 1, radius - 1)
        size = self.iconSize().width()
        self.icon().paint(painter, QRect((self.width() - size) // 2, (self.height() - size) // 2,
                                         size, size))
        painter.end()


_ONE_LINE = Qt.AlignmentFlag.AlignAbsolute | Qt.AlignmentFlag.AlignVCenter | Qt.TextFlag.TextSingleLine
_FROM_LEFT, _FROM_RIGHT = (int(Qt.AlignmentFlag.AlignLeft | _ONE_LINE),
                           int(Qt.AlignmentFlag.AlignRight | _ONE_LINE))


class CardText:
    """封面下面的一段字。由卡片自己画，不是控件：一屏几十张卡，每张省三个控件，滚动才跟手。"""

    def __init__(self, size: str, token: str, weight=QFont.Weight.Normal) -> None:
        self.token = token
        self._pixels = theme_module.FONT_SIZES[size]
        self._weight = weight
        self._text = ""
        self._rect = QRect()
        self._fitted: tuple = ()

    def text(self) -> str:
        return self._text

    def set_text(self, text: str) -> None:
        self._text = str(text or "")

    def geometry(self) -> QRect:
        return QRect(self._rect)

    def set_geometry(self, rect: QRect) -> None:
        self._rect = rect

    def shown_text(self, base: QFont) -> str:
        """现在画出来的字：整段，或者按这一格的宽度在末尾省略。"""
        key = (self._text, self._rect.width(), base.key())
        if not self._fitted or self._fitted[0] != key:
            font = self.font(base)
            self._fitted = (key, font, QFontMetrics(font).elidedText(
                self._text, Qt.TextElideMode.ElideRight, self._rect.width()))
        return self._fitted[2]

    def font(self, base: QFont) -> QFont:
        font = QFont(base)
        font.setPixelSize(self._pixels)
        font.setWeight(self._weight)
        return font

    def paint(self, painter: QPainter, base: QFont, tokens: dict, rtl: bool) -> None:
        """按界面方向贴起始边（不按文字方向），放不下就在末尾省略。"""
        if not self._text or self._rect.isEmpty():
            return
        shown = self.shown_text(base)
        painter.setFont(self._fitted[1])
        painter.setPen(theme_module.qcolor(tokens[self.token]))
        painter.drawText(self._rect, _FROM_RIGHT if rtl else _FROM_LEFT, shown)


class TaskCard(QWidget):
    """一个任务一本书。单击选中，双击或回车打开，右键或「···」出菜单。"""

    #: (任务号, 修饰键)：单击或空格。
    clicked = Signal(str, object)
    activated = Signal(str)
    #: (任务号, 方向, 修饰键)：方向键。±1 = 前后一张，±100 = 上下一行，±1000 = 首尾。
    navigate = Signal(str, int, object)
    #: (任务号, 屏幕坐标)
    menuRequested = Signal(str, QPoint)
    focused = Signal(str)

    #: 封面四周给投影和抬起留的空间；网格按封面对齐，不按这个外框对齐。
    PAD = QMargins(12, 12, 12, 8)
    ASPECT = library_cover.ASPECT
    LIFT = 3
    TEXT_GAP = 10
    NAME_HEIGHT = 24
    STATUS_HEIGHT = 18
    BAR_GAP = 8
    BAR_HEIGHT = 3
    #: 封面下面所有东西的高度。进度条的位置一直留着，同一排卡片才一样高。
    BELOW = TEXT_GAP + NAME_HEIGHT + STATUS_HEIGHT + BAR_GAP + BAR_HEIGHT

    def __init__(self, row, *, pair: str = "", parent: QWidget | None = None, tone: str = "") -> None:
        super().__init__(parent)
        self.job_id = row.job_id
        self._selected = False
        self._lift = 0.0
        self._motion = motion.Motion(self)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

        self.paper = library_cover.BookCover(self)
        self.title = CardText("body", "library-ink", QFont.Weight.DemiBold)
        self.status_label = CardText("label", "library-ink-3")
        self.meta = CardText("label", "library-ink-3")
        self.progress: components.ProgressLine | None = None
        self.more = MoreButton(self)
        self.more.clicked.connect(self._open_menu_below)
        self.more.installEventFilter(self)
        self.set_row(row, pair)
        self.set_cover_width(165)

    # ---- 内容 -------------------------------------------------------------
    def set_row(self, row, pair: str = "") -> None:
        self.row = row
        title = library_text.book_title(row)
        status = library_text.status_of(row)
        self.status = status
        #: 这个任务下一步该做什么：与工作台、命令行同一份判断。
        self.setProperty("nextTarget", next_step_for_row(row)["target"])
        fmt, pair = library_text.book_format(row), pair or library_text.language_pair(row)
        self.paper.set_book(row.job_id, title, fmt, pair)
        self.title.set_text(title)
        self.status_label.set_text(status.text)
        self.status_label.token = status.token
        segments = library_text.segments_text(row)
        self.meta.set_text(f"· {segments}" if segments else "")
        if status.percent is None:
            if self.progress is not None:
                self.progress.hide()
                self.progress.deleteLater()
                self.progress = None
        else:
            if self.progress is None:
                self.progress = components.ProgressLine(
                    status.percent, token=status.token, track="library-line", parent=self)
                self.progress.setFixedHeight(self.BAR_HEIGHT)
                self.progress.show()
            self.progress.set_token(status.token)
            self.progress.set_value(status.percent)
        attention = (i18n.tr("{v0} 项需要处理", v0=row.attention_count) if row.attention_count else "")
        updated = library_text.stamp_text(row.updated_at)
        facts = [part for part in (
            " · ".join(part for part in (status.text, segments) if part), status.detail, attention,
            # 原书封面上不写字，格式和语言方向放在这里。
            " · ".join(part for part in (fmt, pair) if part),
            i18n.tr("更新于 {v0}", v0=updated) if updated else "") if part]
        from html import escape

        self.setToolTip(f"<b>{escape(row.title or title)}</b><br>" + "<br>".join(map(escape, facts)))
        self.setAccessibleName(title)
        self.setAccessibleDescription(" · ".join(facts))
        self._place()
        self.update()

    # ---- 尺寸与摆放 -------------------------------------------------------
    @classmethod
    def cover_height(cls, width: int) -> int:
        return round(width * cls.ASPECT)

    @classmethod
    def size_for(cls, cover_width: int) -> QSize:
        pad = cls.PAD
        return QSize(cover_width + pad.left() + pad.right(),
                     pad.top() + cls.cover_height(cover_width) + cls.BELOW + pad.bottom())

    def set_cover_width(self, width: int) -> None:
        size = self.size_for(int(width))
        if self.size() != size:
            self.setFixedSize(size)
        self._place()

    def cover_rect(self) -> QRect:
        """封面平放时的位置（不含抬起）。"""
        width = self.width() - self.PAD.left() - self.PAD.right()
        return QRect(self.PAD.left(), self.PAD.top(), width, self.cover_height(width))

    def _place(self) -> None:
        cover = self.cover_rect()
        if cover.width() <= 0:
            return
        self.paper.setGeometry(cover.translated(0, -round(self.LIFT * self._lift)))
        rtl = self.layoutDirection() == Qt.LayoutDirection.RightToLeft

        def area(start: int, top: int, width: int, height: int) -> QRect:
            x = cover.right() + 1 - start - width if rtl else cover.left() + start
            return QRect(x, top, max(0, width), height)

        top = cover.bottom() + 1 + self.TEXT_GAP
        side = MoreButton.SIDE
        self.title.set_geometry(area(0, top, cover.width() - side - 4, self.NAME_HEIGHT))
        self.more.setGeometry(area(cover.width() - side, top, side, side))
        top += self.NAME_HEIGHT
        # 状态先占它要的宽度，段落数用剩下的；放不下时先省略段落数。
        metrics = QFontMetrics(self.status_label.font(self.font()))
        status_width = min(cover.width(), metrics.horizontalAdvance(self.status.text) + 2)
        gap = max(0, metrics.horizontalAdvance(" ") - 2)      # 状态那一格已经多给了 2px
        self.status_label.set_geometry(area(0, top, status_width, self.STATUS_HEIGHT))
        rest = cover.width() - status_width - gap
        self.meta.set_geometry(area(status_width + gap, top, rest if rest > 24 else 0, self.STATUS_HEIGHT))
        if self.progress is not None:
            self.progress.setGeometry(
                area(0, top + self.STATUS_HEIGHT + self.BAR_GAP, cover.width(), self.BAR_HEIGHT))

    def changeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().changeEvent(event)
        if event.type() in (QEvent.Type.LayoutDirectionChange, QEvent.Type.FontChange,
                            QEvent.Type.StyleChange) and hasattr(self, "more"):
            self._place()

    # ---- 选中与绘制 -------------------------------------------------------
    def is_selected(self) -> bool:
        return self._selected

    def set_selected(self, selected: bool) -> None:
        self.setProperty("selected", "true" if selected else "false")
        if selected != self._selected:
            self._selected = selected
            self.update()

    def set_current(self, current: bool) -> None:
        """整个网格只占一个 Tab 位：当前这张卡，然后是它的「···」。"""
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus if current else Qt.FocusPolicy.ClickFocus)
        self.more.setFocusPolicy(Qt.FocusPolicy.TabFocus if current else Qt.FocusPolicy.NoFocus)

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.paper.geometry())
        away = self.paper.is_ghost()        # 书正在飞：位置空着，不留影子和选中框
        if not away:
            library_cover.paint_shadow(painter, rect, self._lift)
        tokens = theme_module.tokens(style_module.current_theme())
        rtl = self.layoutDirection() == Qt.LayoutDirection.RightToLeft
        for text in (self.title, self.status_label, self.meta):
            text.paint(painter, self.font(), tokens, rtl)
        focused = self.hasFocus()
        if (self._selected or focused) and not away:
            ink = theme_module.qcolor(tokens["accent"])
            if not self._selected:
                ink.setAlphaF(0.45)      # 焦点到了但没选中（⌘/Ctrl + 方向键）
            painter.setPen(QPen(ink, 2.5 if self._selected and focused else 2))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(library_cover.ring_path(rect))
        painter.end()

    # ---- 手感：悬停抬起、按下略沉 ------------------------------------------
    def _set_lift(self, value: float) -> None:
        self._lift = float(value)
        self.paper.set_lift(self._lift)
        self.paper.move(self.paper.x(), self.cover_rect().top() - round(self.LIFT * self._lift))
        self.update()

    def _lift_to(self, value: float, kind: str = "local") -> None:
        self._motion.animate("paper-lift", self._lift, value, self._set_lift, kind=kind)

    def _sync_more(self, *, hovered: bool | None = None) -> None:
        hovered = self.underMouse() if hovered is None else hovered
        self.more.reveal(hovered or self.hasFocus() or self.more.hasFocus() or self.more.isDown())

    def enterEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self._lift_to(1.0)
        self._sync_more(hovered=True)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self._lift_to(0.0)
        self._sync_more(hovered=False)
        super().leaveEvent(event)

    def _on_book(self, position) -> bool:
        """点在书或文字上，而不是给投影留的空边上。"""
        return self.rect().marginsRemoved(self.PAD).contains(position.toPoint())

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if not self._on_book(event.position()):
            event.ignore()          # 空白处：交给网格去取消选中
            return
        if event.button() == Qt.MouseButton.LeftButton:
            self._lift_to(-0.3, "select")
            self.clicked.emit(self.job_id, event.modifiers())
        event.accept()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.MouseButton.LeftButton:
            self._lift_to(1.0 if self.underMouse() else 0.0, "select")
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.MouseButton.LeftButton and self._on_book(event.position()):
            self.activated.emit(self.job_id)
        event.accept()

    # ---- 菜单 -------------------------------------------------------------
    def _open_menu_below(self) -> None:
        self.menuRequested.emit(self.job_id, self.more.mapToGlobal(QPoint(0, self.more.height() + 4)))

    def contextMenuEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.reason() == event.Reason.Keyboard:      # Windows 的菜单键 / Shift+F10
            self._open_menu_below()
        elif self._on_book(QPointF(event.pos())):
            self.menuRequested.emit(self.job_id, event.globalPos())
        else:
            event.ignore()
            return
        event.accept()

    # ---- 键盘 -------------------------------------------------------------
    def eventFilter(self, watched, event) -> bool:  # noqa: N802 - Qt 命名
        if watched is getattr(self, "more", None):
            if event.type() in (QEvent.Type.FocusIn, QEvent.Type.FocusOut):
                self._sync_more()
            elif event.type() == QEvent.Type.KeyPress and event.key() in (
                    Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self._open_menu_below()
                return True
        return super().eventFilter(watched, event)

    def focusInEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().focusInEvent(event)
        self._sync_more()
        self.update()
        if event.reason() != Qt.FocusReason.MouseFocusReason:    # 鼠标点的由 clicked 处理
            self.focused.emit(self.job_id)

    def focusOutEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().focusOutEvent(event)
        self._sync_more()
        self.update()

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        key = event.key()
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.activated.emit(self.job_id)
        elif key == Qt.Key.Key_Space:
            self.clicked.emit(self.job_id, Qt.KeyboardModifier.ControlModifier)
        elif key in _STEPS:
            step = _STEPS[key]
            if self.layoutDirection() == Qt.LayoutDirection.RightToLeft and abs(step) == 1:
                step = -step
            self.navigate.emit(self.job_id, step, event.modifiers())
        else:
            super().keyPressEvent(event)       # 删除、全选由网格统一处理
            return
        event.accept()


_STEPS = {Qt.Key.Key_Left: -1, Qt.Key.Key_Right: 1, Qt.Key.Key_Up: -100, Qt.Key.Key_Down: 100,
          Qt.Key.Key_Home: -1000, Qt.Key.Key_End: 1000}
