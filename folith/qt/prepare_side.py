"""「准备」页左栏里、封面下面的两项：翻译哪几章、归到哪个项目。

* :class:`ScopeEntry`：一行「翻译范围  全书 ⌄」加一条按章节长短分段的细条，
  要翻译的是强调色，排除的是灰色。点一下打开已有的「翻译范围」对话框。
* :class:`ProjectTag`：就是「归入项目」的下拉框，画成一张文件夹标签：没归类时是虚线，
  归了类才上色并写出项目名。

这里只读任务状态，不改；真正的范围变更仍由窗口走适配层。
"""
from __future__ import annotations

from typing import Any, Iterable, Mapping

from PySide6.QtCore import QEvent, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QFont, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QAbstractButton, QPushButton, QSizePolicy, QWidget

from . import i18n, icons
from . import style as style_module
from . import theme as theme_module


def planned_ranges(state: Mapping[str, Any] | None) -> list[tuple[int, int]]:
    """译前已计划排除的原文段落区间 ``[起, 止)``。"""
    plan = (state or {}).get("scope_exclusion_plan")
    entries = plan.get("entries") if isinstance(plan, Mapping) else None
    ranges = []
    for entry in entries or []:
        if isinstance(entry, Mapping):
            start, end = int(entry.get("para_start") or 0), int(entry.get("para_end") or 0)
            if 0 <= start < end:
                ranges.append((start, end))
    return ranges


def scope_parts(nodes: Iterable[Mapping[str, Any]],
                excluded: Iterable[tuple[int, int]]) -> list[tuple[str, int, bool]]:
    """大纲节点 → ``[(标题, 段数, 要不要翻译)]``；没有文字的节点不算。"""
    skipped = list(excluded)
    parts = []
    for node in nodes or []:
        count = int(node.get("para_count") or 0)
        if count <= 0:
            continue
        start = int(node.get("para_start") or 0)
        kept = not any(first <= start and start + count <= last for first, last in skipped)
        parts.append((str(node.get("title") or ""), count, kept))
    return parts


def scope_text(parts: list[tuple[str, int, bool]], kind: str) -> str:
    """「全书」或「7 / 12 章」。只报数量：大纲里的第几项不一定是书里的第几章。"""
    kept = sum(1 for _title, _count, on in parts if on)
    if kept == len(parts):
        return i18n.tr('全书')
    if kind == "page":
        return i18n.tr('{v0} / {v1} 页', v0=kept, v1=len(parts))
    if kind == "chapter":
        return i18n.tr('{v0} / {v1} 章', v0=kept, v1=len(parts))
    return i18n.tr('{v0} / {v1} 组', v0=kept, v1=len(parts))


def _font(widget: QWidget, size: str, weight: QFont.Weight = QFont.Weight.Normal) -> QFont:
    font = QFont(widget.font())
    font.setPixelSize(theme_module.FONT_SIZES[size])
    font.setWeight(weight)
    return font


class ScopeEntry(QAbstractButton):
    """「翻译范围」：标签在左、取值在右，下面一条章节细条。整块可点。"""

    BAR = 5
    HEIGHT = 40
    #: 每段至少这么宽才留缝；章节太多时连成一条，只看得出哪一截不译。
    MIN_PART = 4.0

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(self.HEIGHT)
        self._nodes: list[dict] = []
        self._excluded: list[tuple[int, int]] = []
        self._parts: list[tuple[str, int, bool]] = []
        self._value = ""
        self._sync()

    def set_outline(self, nodes: Iterable[Mapping[str, Any]]) -> None:
        self._nodes = [dict(node) for node in nodes or []]
        self._sync()

    def set_excluded(self, ranges: Iterable[tuple[int, int]]) -> None:
        self._excluded = list(ranges)
        self._sync()

    def value(self) -> str:
        return self._value

    def parts(self) -> list[tuple[str, int, bool]]:
        return list(self._parts)

    def _sync(self) -> None:
        self._parts = scope_parts(self._nodes, self._excluded)
        kind = str(next((node.get("kind") for node in self._nodes), "") or "")
        self._value = scope_text(self._parts, kind)
        left_out = [title for title, _count, on in self._parts if not on and title]
        tip = [i18n.tr('开始翻译前按页 / 章 / 节排除不需要翻译的内容：被排除的范围不产生'
                       '模型调用，原文保留、开始后也可以恢复。')]
        if left_out:
            shown = " · ".join(left_out[:6]) + (" …" if len(left_out) > 6 else "")
            tip.append(i18n.tr('不翻译：{v0}', v0=shown))
        self.setToolTip("\n".join([i18n.tr('翻译范围'), *tip]))
        self.setAccessibleName(f"{i18n.tr('翻译范围')} · {self._value}")
        self.setAccessibleDescription(tip[-1] if left_out else "")
        self.update()

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt 命名
        return QSize(168, self.HEIGHT)

    def event(self, event) -> bool:
        if event.type() == QEvent.Type.KeyPress and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.click()
            return True
        return super().event(event)

    def _runs(self, width: float) -> tuple[float, list[tuple[int, bool]]]:
        """（段间缝, [(长度, 要不要翻译)]）：段太多就把相邻同类的并成一截。"""
        parts = [(count, on) for _title, count, on in self._parts] or [(1, True)]
        if len(parts) * self.MIN_PART <= width:
            return 1.5, parts
        runs: list[tuple[int, bool]] = []
        for count, on in parts:
            if runs and runs[-1][1] == on:
                runs[-1] = (runs[-1][0] + count, on)
            else:
                runs.append((count, on))
        return 0.0, runs

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt 命名
        tokens = theme_module.tokens(style_module.current_theme())
        colour = theme_module.qcolor
        rtl = self.layoutDirection() == Qt.LayoutDirection.RightToLeft
        enabled = self.isEnabled()
        lively = enabled and (self.underMouse() or self.hasFocus())
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        width, line = self.width(), 22
        arrow = 12
        x = 0 if rtl else width - arrow
        icons.icon("chevron-down", arrow, "library-ink" if lively else "library-ink-3").paint(
            painter, QRect(x, (line - arrow) // 2 + 1, arrow, arrow))
        value_font = _font(self, "body", QFont.Weight.DemiBold)
        value_width = QFontMetrics(value_font).horizontalAdvance(self._value) + 1
        room = width - arrow - 4
        label_font = _font(self, "body")
        label = i18n.tr('翻译范围')
        label_width = QFontMetrics(label_font).horizontalAdvance(label) + 1
        # 长语言放不下两边：只写取值，靠行首；名称在悬停提示和读屏名称里。
        titled = label_width + theme_module.SPACE["sm"] + value_width <= room
        if titled:
            value_x = arrow + 4 if rtl else room - value_width
        else:
            value_x = width - value_width if rtl else 0
        align = int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignAbsolute
                    | Qt.AlignmentFlag.AlignVCenter)
        painter.setFont(value_font)
        painter.setPen(colour(tokens["library-ink" if enabled else "library-ink-3"]))
        painter.drawText(QRect(value_x, 0, value_width, line), align, self._value)
        if titled:
            painter.setFont(label_font)
            painter.setPen(colour(tokens["library-ink" if lively else "library-ink-3"]))
            painter.drawText(QRect(width - label_width if rtl else 0, 0, label_width, line), align, label)

        bar = QRectF(0, line + theme_module.SPACE["xs"] + 1, width, self.BAR)
        clip = QPainterPath()
        clip.addRoundedRect(bar, self.BAR / 2, self.BAR / 2)
        painter.setClipPath(clip)
        gap, runs = self._runs(width)
        total = sum(count for count, _on in runs)
        usable = width - gap * (len(runs) - 1)
        left = 0.0
        painter.setPen(Qt.PenStyle.NoPen)
        for count, on in runs:
            each = max(1.0, usable * count / total)
            start = width - left - each if rtl else left
            painter.setBrush(colour(tokens["accent" if on else "border-strong"]))
            painter.setOpacity((0.85 if on else 0.6) if enabled else 0.4)
            painter.drawRect(QRectF(start, bar.top(), each, self.BAR))
            left += each + gap
        painter.setOpacity(1.0)
        painter.setClipping(False)
        if self.hasFocus():
            painter.fillRect(QRectF(0, self.height() - 2, width, 1.5), colour(tokens["accent"]))
        painter.end()


class ProjectTag(style_module.ComboBox):
    """「归入项目」：没归类是虚线标签「归入项目…」，归了类是黄色标签加项目名。

    第 0 项永远是「未分类」（面板保证），所以「有没有归类」就是当前是不是第 0 项。
    """

    HEIGHT = 34
    ICON = 16
    PAD = theme_module.SPACE["sm"] + 2

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("projectTag")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(self.HEIGHT)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        # 建项目的入口就在标签末端；名称在悬停提示与无障碍名里。
        self.new_button = QPushButton("", self)
        style_module.set_button(self.new_button, "quiet", small=True)
        self.new_button.setIcon(icons.icon("plus", 14, "library-ink-2"))
        self.new_button.setFixedSize(24, 24)
        self.currentTextChanged.connect(lambda _text: self._sync())
        self._sync()

    def assigned(self) -> bool:
        return self.currentIndex() > 0

    def displayed_text(self) -> str:
        return self.currentText() if self.assigned() else i18n.tr('归入项目…')

    def _sync(self) -> None:
        self.setToolTip(self.currentText() if self.assigned() else i18n.tr('归入项目'))
        self.update()

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt 命名
        return QSize(168, self.HEIGHT)

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt 命名
        return QSize(96, self.HEIGHT)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().resizeEvent(event)
        inset = (self.HEIGHT - self.new_button.height()) // 2
        rtl = self.layoutDirection() == Qt.LayoutDirection.RightToLeft
        self.new_button.move(inset if rtl else self.width() - self.new_button.width() - inset, inset)

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt 命名
        tokens = theme_module.tokens(style_module.current_theme())
        colour = theme_module.qcolor
        on = self.assigned()
        lively = self.isEnabled() and self.underMouse()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        radius = theme_module.RADIUS["sm"] + 2
        ink = "library-warn" if on else ("library-ink" if lively else "library-ink-2")
        if self.hasFocus():
            pen = QPen(colour(tokens["accent"]), 1)
        elif on:
            edge = colour(tokens["warning"])
            edge.setAlphaF(0.55 if lively else 0.32)
            pen = QPen(edge, 1)
        else:
            pen = QPen(colour(tokens["library-ink-3" if lively else "border-strong"]), 1,
                       Qt.PenStyle.CustomDashLine)
            pen.setDashPattern([3.0, 3.0])
        painter.setPen(pen)
        painter.setBrush(colour(tokens["warning-soft"]) if on else Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(rect, radius, radius)
        rtl = self.layoutDirection() == Qt.LayoutDirection.RightToLeft
        middle = (self.height() - self.ICON) // 2
        icons.icon("folder", self.ICON, "warning" if on else ink).paint(
            painter, QRect(self.width() - self.PAD - self.ICON if rtl else self.PAD, middle,
                           self.ICON, self.ICON))
        font = _font(self, "body", QFont.Weight.Medium if on else QFont.Weight.Normal)
        lead = self.PAD + self.ICON + theme_module.SPACE["sm"]
        tail = self.new_button.width() + theme_module.SPACE["sm"]
        room = max(0, self.width() - lead - tail)
        text = QFontMetrics(font).elidedText(self.displayed_text(), Qt.TextElideMode.ElideRight, room)
        painter.setFont(font)
        painter.setPen(colour(tokens[ink]))
        side = Qt.AlignmentFlag.AlignRight if rtl else Qt.AlignmentFlag.AlignLeft
        painter.drawText(QRect(tail if rtl else lead, 0, room, self.height()),
                         int(side | Qt.AlignmentFlag.AlignAbsolute | Qt.AlignmentFlag.AlignVCenter), text)
        painter.end()
