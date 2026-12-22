"""Layout changes shown as moving pictures instead of moving layouts.

Animating a real layout re-wraps text, moves an inline editor and repaints a
whole page for every frame, and it competes with whatever the page is loading.
Here the real page takes its final layout at once, underneath, and is usable at
once.  A :class:`Stage` covers it for a fraction of a second and moves pictures
of the old and the new state: one widget, two pixmaps, no layout.

A stage never takes a click or the focus.  Changing direction halfway starts
from the picture that is on screen, at the speed it has.
"""
from __future__ import annotations

from contextlib import contextmanager

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import QMainWindow, QWidget
from shiboken6 import isValid

from . import motion


#: Stages that are covering something right now.
_covering: set["Stage"] = set()


def changed(widget: QWidget) -> None:
    """``widget`` got new content: a stage over it takes its picture again.

    Cheap when nothing is covering the widget, which is nearly always.
    """
    for stage in tuple(_covering):
        if not isValid(stage) or not isValid(stage.area()):
            _covering.discard(stage)
        elif stage.area() is widget or stage.area().isAncestorOf(widget):
            stage.refresh(widget)


class Stage(QWidget):
    """Cover ``area`` with its previous picture, then fade to the current one."""

    KEY = "stage"

    def __init__(self, area: QWidget, *, driver: motion.Motion | None = None,
                 key: str = "", kind: str = "fade", parent: QWidget | None = None) -> None:
        super().__init__(parent or area.parentWidget())
        self._area = area
        self._driver = driver or motion.Motion(self)
        self._key, self._kind = key or self.KEY, kind
        self._before: QPixmap | None = None
        self._after: QPixmap | None = None
        self._value = 0.0
        self._held = False
        self._stale = 0
        self._stale_part = QRect()
        self._waiting: list = []
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.hide()

    def area(self) -> QWidget:
        return self._area

    # ---- taking pictures ------------------------------------------------------
    def _picture(self, part: QRect | None = None) -> QPixmap:
        """The area (or a part of it) as on screen, on the window's real background."""
        root = self._area.window()
        if isinstance(root, QMainWindow) and root.centralWidget() is not None:
            root = root.centralWidget()  # notices float above it and stay live
        corner = self._area.mapTo(root, QPoint(0, 0)) if self._area is not root else QPoint(0, 0)
        return root.grab((part or self._area.rect()).translated(corner))

    def _picture_below(self, part: QRect | None = None) -> QPixmap:
        # Hidden and shown within one event: nothing is painted in between.
        self.hide()
        picture = self._picture(part)
        self.show()
        self.raise_()
        return picture

    def _inside_another(self) -> bool:
        return any(isValid(stage) and isValid(stage.area())
                   and stage.area().isAncestorOf(self._area)
                   for stage in _covering if stage is not self)

    # ---- the transition -------------------------------------------------------
    def playing(self) -> bool:
        return self._held or self._driver.running(self._key)

    def hold(self) -> bool:
        """Keep showing the present state; False when nothing should move."""
        if motion.reduced() or not self._area.isVisible() or self._area.size().isEmpty():
            self.release()
            return False
        if self._inside_another():
            # The whole page is on its way in already: one movement at a time.
            self.release()
            return False
        self._before = self._picture()  # includes this stage while it is playing
        self._remember()
        self._after = None
        self._stale, self._stale_part = 0, QRect()
        self._held = True
        self.setGeometry(QRect(self._area.mapTo(self.parentWidget(), QPoint(0, 0)),
                               self._area.size()))
        _covering.add(self)
        self.show()
        self.raise_()
        self.update()
        return True

    def play(self, *, finished=None, velocity: float = 0.0) -> None:
        """Move to the state the area is in now."""
        if finished is not None:
            self.when_done(finished)
        if not self._held:
            self._settle()
            changed(self._area)
            return
        self._held = False
        self._value = 0.0
        self._driver.animate(self._key, 0.0, 1.0, self._frame, kind=self._kind,
                             finished=self._settle, velocity=velocity)

    @contextmanager
    def change(self):
        """``with stage.change(): switch()`` -- the whole transition."""
        self.hold()
        try:
            yield
        finally:
            self.play()

    def when_done(self, callback) -> None:
        """Call back when the live page is visible again (now, if it is)."""
        self._waiting.append(callback)
        if not self.playing() and not self.isVisible():
            self._settle()

    def refresh(self, widget: QWidget | None = None) -> None:
        """``widget`` in the live page changed: show its new state in a moment.

        Not in the very next frame: Qt shows a widget that was just added to a
        layout one turn of the event loop later.
        """
        if self._after is None:
            return
        area = self._area
        part = area.rect()
        if widget is not None and widget is not area:
            part &= QRect(widget.mapTo(area, QPoint(0, 0)), widget.size())
        if part.isEmpty():
            return
        self._stale_part |= part
        if not self._stale:
            self._stale = 2

    def release(self) -> None:
        """Show the live page now."""
        self._held = False
        self._driver.stop(self._key)
        if self.isVisible():
            self._settle()

    def _frame(self, value: float) -> None:
        self._value = value
        if self._after is None and 0.0 < value < 1.0:
            self._after = self._picture_below()
            self._arrive()
        self._catch_up()
        self.update()

    def _catch_up(self) -> None:
        if self._stale:
            self._stale -= 1
            if not self._stale:
                part, self._stale_part = self._stale_part, QRect()
                picture = self._picture_below(part)
                painter = QPainter(self._after)
                painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
                painter.drawPixmap(part.topLeft(), picture)
                painter.end()
                self._renew()

    def _settle(self) -> None:
        _covering.discard(self)
        self.hide()
        self._before = self._after = None
        self._stale = 0
        self._stale_part = QRect()
        self._forget()
        waiting, self._waiting = self._waiting, []
        for callback in waiting:
            callback()

    # ---- for subclasses -------------------------------------------------------
    def _remember(self) -> None:
        """``_before`` was just taken; the layout is still the old one."""

    def _arrive(self) -> None:
        """``_after`` was just taken; the layout is the final one."""

    def _renew(self) -> None:
        """``_after`` was taken again; places are the same, the content is newer."""

    def _forget(self) -> None:
        """Drop pictures: a page at 2x is some 20 MB."""

    def _compose(self, painter: QPainter) -> None:
        painter.drawPixmap(0, 0, self._before)
        painter.setOpacity(max(0.0, min(1.0, self._value)))
        painter.drawPixmap(0, 0, self._after)

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt naming
        if self._before is None:
            return
        painter = QPainter(self)
        if self._after is None:
            painter.drawPixmap(0, 0, self._before)
        else:
            self._compose(painter)
        painter.end()


class PageStage(Stage):
    """The window's pages: the sidebar gives way and the sheet takes its room.

    Neither page moves.  The sheet's leading edge travels across them while one
    fades into the other, and the sidebar slides out from under that edge.
    """

    SIDEBAR_TRAVEL = 48

    def __init__(self, shell: QWidget, sheet) -> None:
        super().__init__(shell, parent=shell)
        self._sheet = sheet
        self._edge = self._edge_before = self._edge_after = 0.0
        #: (top, bottom, far side, paper): the page's distances from the window's edges,
        #: and how much of a sheet of paper it is (0 = a flat plane, edge to edge).
        self._frame_before = self._frame_after = (0.0, 0.0, 0.0, 1.0)
        self._sidebar: QPixmap | None = None
        self._pages: tuple[QPixmap, QPixmap] | None = None

    def _rtl(self) -> bool:
        return self.layoutDirection() == Qt.LayoutDirection.RightToLeft

    def _live_edge(self) -> float:
        """Distance of the sheet's leading edge from the window's leading edge."""
        sheet = self._sheet
        if self._rtl():
            return float(self._area.width() - sheet.x() - sheet.width() + sheet.leading_gap())
        return float(sheet.x() + sheet.leading_gap())

    def _live_page(self) -> tuple[float, float, float, float]:
        sheet, area = self._sheet, self._area
        page = sheet._sheet_rect().translated(sheet.x(), sheet.y())
        far = page.x() if self._rtl() else area.width() - page.right()
        return (page.y(), area.height() - page.bottom(), far, 0.0 if sheet.is_plane() else 1.0)

    def _page_now(self) -> tuple[float, ...]:
        """The page's frame on its way: it travels together with the leading edge."""
        span = self._edge_after - self._edge_before
        done = max(0.0, min(1.0, (self._edge - self._edge_before) / span)) if span else 1.0
        return tuple(a + (b - a) * done for a, b in zip(self._frame_before, self._frame_after))

    def _leading(self, start: float, width: float) -> QRectF:
        x = self.width() - start - width if self._rtl() else start
        return QRectF(x, 0, width, self.height())

    @staticmethod
    def _pixels(pixmap: QPixmap, rect: QRectF) -> QRectF:
        ratio = pixmap.devicePixelRatio()
        return QRectF(rect.x() * ratio, rect.y() * ratio,
                      rect.width() * ratio, rect.height() * ratio)

    def _remember(self) -> None:
        if not self._driver.running("edge"):
            self._edge = self._live_edge()
            self._sidebar = None
            self._frame_before = self._live_page()
        else:
            self._frame_before = self._page_now()
        self._edge_before = self._edge

    def _arrive(self) -> None:
        self._edge_after = self._live_edge()
        self._frame_after = self._live_page()
        wide = max(self._edge_before, self._edge_after)
        if self._sidebar is None and self._edge_before != self._edge_after:
            source = self._before if self._edge_before == wide else self._after
            strip = self._leading(0, wide)
            self._sidebar = source.copy(self._pixels(source, strip).toAlignedRect())
        self._pages = (self._page(self._before, self._edge_before),
                       self._page(self._after, self._edge_after))
        if self._edge != self._edge_after:
            self._driver.animate("edge", self._edge, self._edge_after, self._move_edge,
                                 kind="view", finished=self._edge_done)

    def _renew(self) -> None:
        if self._pages is not None:
            self._pages = (self._pages[0], self._page(self._after, self._edge_after))

    def _page(self, picture: QPixmap, edge: float) -> QPixmap:
        """The page alone, continued under the room the sidebar occupies."""
        if edge <= self._sheet.GAP or self._edge_before == self._edge_after:
            return picture
        page = QPixmap(picture)
        painter = QPainter(page)
        inside = self._leading(edge + self._sheet.RADIUS, 1)
        painter.drawPixmap(self._leading(0, edge + self._sheet.RADIUS), picture,
                           self._pixels(picture, inside))
        painter.end()
        return page

    def _move_edge(self, value: float) -> None:
        self._edge = value
        self._catch_up()
        self.update()

    def _edge_done(self) -> None:
        if not self._driver.running(self._key):
            self._settle()

    def _settle(self) -> None:
        # The fade is over before the edge has arrived; the page is live then.
        if self._driver.running("edge") and not motion.reduced() and self.isVisible():
            self._value = 1.0
            return
        super()._settle()

    def release(self) -> None:
        self._driver.stop("edge")
        super().release()

    def playing(self) -> bool:
        return super().playing() or self._driver.running("edge")

    def _forget(self) -> None:
        self._sidebar = self._pages = None

    def _compose(self, painter: QPainter) -> None:
        if self._edge_before == self._edge_after and self._sidebar is None:
            super()._compose(painter)
            return
        edge, gap = self._edge, self._sheet.GAP
        top, bottom, far, paper = self._page_now()
        radius = self._sheet.RADIUS * paper
        painter.drawPixmap(0, 0, self._after)
        # The bare shell behind the sidebar: its colour only changes downwards.
        strip = self._leading(0, edge + self._sheet.RADIUS)
        painter.drawPixmap(strip, self._after,
                           self._pixels(self._after, self._leading(1, 1)))
        wide = max(self._edge_before, self._edge_after, 1.0)
        if self._sidebar is not None:
            wide = max(wide, self._sidebar.deviceIndependentSize().width())
            shown = max(0.0, min(1.0, (edge - gap) / max(1.0, wide - gap)))
            away = (1 - shown) * self.SIDEBAR_TRAVEL * (1 if self._rtl() else -1)
            corner = self._leading(0, self._sidebar.deviceIndependentSize().width()).topLeft()
            painter.setOpacity(shown)
            painter.drawPixmap(corner + QPointF(away, 0), self._sidebar)
            painter.setOpacity(1.0)
        rect = self._leading(edge, self.width() - edge - far).adjusted(0, top, 0, -bottom)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.save()
        painter.setClipRect(strip)  # elsewhere the picture has the shadow already
        painter.setOpacity(paper)
        self._sheet.paint_shadow(painter, rect)
        painter.restore()
        path = QPainterPath()
        path.addRoundedRect(rect, radius, radius)
        painter.setClipPath(path)
        before, after = self._pages
        mix = max(0.0, min(1.0, self._value))
        if mix < 1.0:
            painter.drawPixmap(0, 0, before)
            painter.setOpacity(mix)
        painter.drawPixmap(0, 0, after)


class ColumnStage(Stage):
    """A splitter's columns: each one glides to its new place and width.

    Text wraps once, for the final width, and one wrapping fades into the other.
    ``main`` stays readable from its leading edge; a side column slides in and
    out behind the outer edge of the splitter, attached to its neighbour.
    """

    def __init__(self, split, main: QWidget, *, driver: motion.Motion, key: str,
                 kind: str) -> None:
        super().__init__(split, driver=driver, key=key, kind=kind)
        self._main = main
        self._from: list[QRectF] = []
        self._to: list[QRectF] = []
        self._speeds: list[float] = []
        self._backdrop = None

    def _columns(self) -> list[QRectF]:
        split = self._area
        return [QRectF(split.widget(i).geometry()) if split.widget(i).isVisible()
                else QRectF() for i in range(split.count())]

    def _before_main(self, index: int) -> bool:
        """Whether a side column is on the left of the main one on screen."""
        rtl = self.layoutDirection() == Qt.LayoutDirection.RightToLeft
        return (index < self._area.indexOf(self._main)) != rtl

    def _remember(self) -> None:
        self._speeds = []
        if self._to and self._driver.running(self._key):
            speed = self._driver.velocity(self._key)
            self._speeds = [(b.width() - a.width()) * speed
                            for a, b in zip(self._from, self._to)]
            self._from = self._now()
        else:
            self._from = self._columns()
        self._to = []

    def _arrive(self) -> None:
        self._to = self._columns()
        # A closed column has a place too: no width, at its side of the split.
        for one, other in ((self._from, self._to), (self._to, self._from)):
            for i, rect in enumerate(one):
                if rect.width() <= 0 and other[i].width() > 0:
                    x = 0 if self._before_main(i) else self.width()
                    one[i] = QRectF(x, other[i].y(), 0, other[i].height())
        # Between columns the page behind them shows; so it does at the corner.
        self._backdrop = self._after.copy(0, 0, 1, 1).toImage().pixelColor(0, 0)
        spans = [b.width() - a.width() for a, b in zip(self._from, self._to)]
        widest = max(range(len(spans)), key=lambda i: abs(spans[i]), default=0)
        if self._speeds and spans[widest]:
            self._driver.redirect(self._key, self._speeds[widest] / spans[widest])

    def _forget(self) -> None:
        self._from, self._to, self._speeds = [], [], []

    def _now(self) -> list[QRectF]:
        t = self._value
        return [QRectF(a.x() + (b.x() - a.x()) * t, b.y(),
                       max(0.0, a.width() + (b.width() - a.width()) * t), b.height())
                for a, b in zip(self._from, self._to)]

    def _compose(self, painter: QPainter) -> None:
        painter.fillRect(self.rect(), self._backdrop)
        rtl = self.layoutDirection() == Qt.LayoutDirection.RightToLeft
        # Two wrappings of one text are only briefly on top of each other.
        mix = max(0.0, min(1.0, (self._value - 0.06) / 0.3))
        main = self._area.indexOf(self._main)
        for i, rect in enumerate(self._now()):
            if rect.width() < 0.5:
                continue
            a, b = self._from[i], self._to[i]
            layers = []
            if a.width() > 0 and (mix < 1.0 or b.width() <= 0):
                layers.append((self._before, a, 1.0))
            if b.width() > 0:
                layers.append((self._after, b, mix if a.width() > 0 else 1.0))
            hold_right = rtl if i == main else self._before_main(i)
            painter.save()
            painter.setClipRect(rect)
            for picture, part, opacity in layers:
                x = rect.x() + rect.width() - part.width() if hold_right else rect.x()
                painter.setOpacity(opacity)
                if picture is self._before and part.width() > b.width() > 0:
                    # Where the new picture does not reach, the old one fades itself.
                    new = QRectF(x + part.width() - b.width() if hold_right else x,
                                 rect.y(), b.width(), rect.height())
                    rest = QRectF(x, rect.y(), part.width() - b.width(), rect.height())
                    if not hold_right:
                        rest.moveLeft(new.right())
                    painter.save()
                    painter.setClipRect(rest, Qt.ClipOperation.IntersectClip)
                    painter.setOpacity(1.0 - mix)
                    self._draw_part(painter, picture, part, x)
                    painter.restore()
                    painter.save()
                    painter.setClipRect(new, Qt.ClipOperation.IntersectClip)
                    self._draw_part(painter, picture, part, x)
                    painter.restore()
                    continue
                self._draw_part(painter, picture, part, x)
            painter.restore()

    @staticmethod
    def _draw_part(painter: QPainter, picture: QPixmap, part: QRectF, x: float) -> None:
        ratio = picture.devicePixelRatio()
        painter.drawPixmap(QPointF(round(x * ratio) / ratio, part.y()), picture,
                           QRectF(part.x() * ratio, part.y() * ratio,
                                  part.width() * ratio, part.height() * ratio))


def switch(stack, page: QWidget, *, kind: str = "fade") -> None:
    """Show ``page`` in a page container, fading from the one it replaces."""
    if stack.currentWidget() is page:
        return
    stage = getattr(stack, "_page_fade", None)
    if stage is None:
        if stack.parentWidget() is None:
            stack.setCurrentWidget(page)
            return
        stage = stack._page_fade = Stage(stack, kind=kind)
    with stage.change():
        stack.setCurrentWidget(page)
