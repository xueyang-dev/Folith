"""「高级设置」里的几种版面：每组设置按自己的样子排，不做成一列同样的开关。

* :class:`StageCard` —— 翻译流程：译前 → 翻译中 → 译后，每个阶段一列勾选项；
* :class:`FieldRow` —— 切分与请求：几个小控件排成一行，名称在上；放不下就折行；
* :class:`EvenRow` —— 本机 OCR 的几个下拉：等宽并排，名称写在框里（:class:`FieldCombo`）。

说明一律在悬停提示和读屏描述里，界面上只留名称和取值。
"""
from __future__ import annotations

from PySide6.QtCore import QEvent, QPointF, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (
    QButtonGroup, QHBoxLayout, QLabel, QSizePolicy, QStyle, QStyleOptionComboBox, QStylePainter, QVBoxLayout, QWidget,
)

from . import i18n
from . import style as style_module
from . import theme as theme_module
from .language_picker import LanguageComboBox
from .pair_grid import TitleChips, _Arranged, _height, _least

_SP = theme_module.SPACE


def group_heading(title: str) -> TitleChips:
    """一组设置的小标题；右端可以再放状态和动作。"""
    label = style_module.set_text_role(QLabel(title), "label")
    label.setAccessibleName(title)
    return TitleChips(label, gap=_SP["md"], line=theme_module.CONTROL["sm"])


class TextAction(style_module.QPushButton):
    """标题右端的文字动作：文字本身贴着右边线，不留按钮的内边距。"""

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        style_module.set_button(self, "plain", small=True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt 命名
        self.ensurePolished()
        return QSize(self.fontMetrics().horizontalAdvance(self.text()) + 2,
                     super().sizeHint().height())

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt 命名
        return self.sizeHint()

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt 命名
        tokens = theme_module.tokens(style_module.current_theme())
        painter = QPainter(self)
        painter.setPen(theme_module.qcolor(tokens[
            "disabled-ink" if not self.isEnabled()
            else "accent-hover" if self.underMouse() or self.isDown() else "accent"]))
        painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self.text())


def explain(control: QWidget, tip: str) -> None:
    """说明只在悬停提示和读屏描述里。"""
    control.setToolTip(tip)
    control.setAccessibleDescription(tip)


class SettingCheck(style_module.CheckBox):
    """流程里的一步：勾上就做。没勾的也是正常文字色，不是不可用。"""

    def __init__(self, title: str, tip: str = "", parent: QWidget | None = None) -> None:
        super().__init__(title, parent)
        self.setObjectName("settingChoice")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName(title)
        self.setMinimumHeight(theme_module.CONTROL["sm"] + 2)
        if tip:
            explain(self, tip)


class SettingRadio(style_module.RadioButton):
    def __init__(self, title: str, tip: str = "", parent: QWidget | None = None) -> None:
        super().__init__(title, parent)
        self.setObjectName("settingChoice")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName(title)
        self.setMinimumHeight(theme_module.CONTROL["sm"])
        if tip:
            explain(self, tip)


class _ScopeRadio(SettingRadio):
    """「每段都送」。取消它就是选回另一项：互斥的单选框自己不能取消。"""

    other: SettingRadio | None = None

    def setChecked(self, on: bool) -> None:  # noqa: N802 - Qt 命名
        if on or self.other is None:
            super().setChecked(bool(on))
        else:
            self.other.setChecked(True)


class ReviewScope(QWidget):
    """自动审校打开之后才有的一问：只送有风险的批次，还是每段都送。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("transparent")
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        row.addSpacing(_SP["xl"])          # 布局的边距不随文字方向镜像，占位会
        column = QVBoxLayout()
        row.addLayout(column, 1)
        self.risky = SettingRadio(i18n.tr('仅有风险的批次'), i18n.tr('只送被规则判为有风险的批次'))
        self.every = _ScopeRadio(
            i18n.tr('每段都送'), i18n.tr('每个批次都送模型审阅，调用次数与耗时会明显增加'))
        self.every.other = self.risky
        self._group = QButtonGroup(self)
        for button in (self.risky, self.every):
            self._group.addButton(button)
            column.addWidget(button)
        self.risky.setChecked(True)


class StageCard(_Arranged):
    """一张卡里的几个阶段，从左到右就是执行顺序；窄了就从上到下。"""

    PAD = _SP["lg"]
    TOP = _SP["md"]
    CHEVRON = 5.0

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._stages: list[QWidget] = []
        self._lines: list[int] = []
        self._stacked = False

    def add_stage(self, title: str, *steps: QWidget) -> QWidget:
        stage = QWidget(self)
        stage.setObjectName("transparent")
        column = QVBoxLayout(stage)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        heading = QLabel(title)
        heading.setObjectName("stageTitle")
        column.addWidget(heading)
        column.addSpacing(_SP["xs"])
        for step in steps:
            column.addWidget(step)
        column.addStretch(1)
        self._stages.append(stage)
        return stage

    def stacked(self) -> bool:
        return self._stacked

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt 命名
        return QSize(max((_least(s) for s in self._stages), default=0) + 2 * self.PAD, 0)

    def _widths(self, width: int) -> list[int] | None:
        """每列多宽；并排放不下时返回 ``None``。能等分就等分。"""
        needs = [_least(stage) + 2 * self.PAD for stage in self._stages]
        if not needs or sum(needs) > width:
            return None
        even = width // len(needs)
        if max(needs) <= even:
            return [even] * len(needs)
        spare = (width - sum(needs)) // len(needs)
        return [need + spare for need in needs]

    def _arrange(self, width: int, *, apply: bool) -> int:
        widths = self._widths(width)
        lines: list[int] = []
        if widths is None:
            y = self.TOP
            for index, stage in enumerate(self._stages):
                if index:
                    y += self.TOP
                    lines.append(y)
                    y += self.TOP
                height = _height(stage, width - 2 * self.PAD)
                if apply:
                    self._place(stage, QRect(self.PAD, y, width - 2 * self.PAD, height))
                y += height
            total = y + self.TOP
        else:
            inner = max(_height(stage, each - 2 * self.PAD)
                        for stage, each in zip(self._stages, widths))
            x = 0
            for index, (stage, each) in enumerate(zip(self._stages, widths)):
                if index:
                    lines.append(x)
                if apply:
                    self._place(stage, QRect(x + self.PAD, self.TOP, each - 2 * self.PAD, inner))
                x += each
            total = inner + 2 * self.TOP
        if apply and (lines != self._lines or self._stacked != (widths is None)):
            self._lines, self._stacked = lines, widths is None
            self.update()
        return total

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt 命名
        tokens = theme_module.tokens(style_module.current_theme())
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(theme_module.qcolor(tokens["library-tile"]))
        radius = theme_module.RADIUS["md"]
        painter.drawRoundedRect(QRectF(self.rect()), radius, radius)
        painter.setPen(QPen(theme_module.qcolor(tokens["library-line"]), 1.0))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        if self._stacked:
            for y in self._lines:
                painter.drawLine(QPointF(self.PAD, y + 0.5), QPointF(self.width() - self.PAD, y + 0.5))
            return
        rtl = self.layoutDirection() == Qt.LayoutDirection.RightToLeft
        size = self.CHEVRON
        heading = next((label for label in self._stages[0].findChildren(QLabel, "stageTitle")), None)
        middle = self.TOP + (heading.height() if heading else 18) / 2.0
        for line in self._lines:
            x = (self.width() - line if rtl else line) + 0.5
            tip = x - size if rtl else x + size
            # 分隔线在标题那一行拐出一个小箭头：执行顺序往这边走。
            painter.drawPolyline(QPolygonF([
                QPointF(x, 0), QPointF(x, middle - size), QPointF(tip, middle),
                QPointF(x, middle + size), QPointF(x, self.height())]))


class FieldRow(_Arranged):
    """几个「名称在上、控件在下」的小项：一行放得下就两端对齐，放不下就折行。"""

    GAP = _SP["lg"]

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._fields: list[QWidget] = []

    def add(self, title: str, control: QWidget, tip: str = "") -> QWidget:
        holder = QWidget(self)
        holder.setObjectName("transparent")
        column = QVBoxLayout(holder)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(_SP["xs"] + 2)
        label = QLabel(title)
        label.setObjectName("rowTitle")
        label.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        column.addWidget(label)
        column.addWidget(control, 0, Qt.AlignmentFlag.AlignLeading | Qt.AlignmentFlag.AlignVCenter)
        if tip:
            holder.setToolTip(tip)
            control.setAccessibleDescription(tip)
        self._fields.append(holder)
        return holder

    def fields(self) -> list[QWidget]:
        return list(self._fields)

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt 命名
        return QSize(max((_least(field) for field in self._fields), default=0), 0)

    def _arrange(self, width: int, *, apply: bool) -> int:
        shown = [field for field in self._fields if not field.isHidden()]
        rows: list[list[tuple[QWidget, int]]] = []
        used = 0
        for field in shown:
            need = min(width, max(_least(field), field.sizeHint().width()))
            if rows and used + self.GAP + need <= width:
                rows[-1].append((field, need))
                used += self.GAP + need
            else:
                rows.append([(field, need)])
                used = need
        # 折行以后各行左对齐、列对列；只有一行时才两端对齐。
        columns: list[int] = []
        if len(rows) > 1:
            most = max(len(row) for row in rows)
            columns = [max((row[i][1] for row in rows if i < len(row)), default=0) for i in range(most)]
            if sum(columns) + self.GAP * (most - 1) > width:
                columns = []
        y = 0
        for row in rows:
            height = max(_height(field, need) for field, need in row)
            gap = self.GAP
            if len(rows) == 1 and len(row) > 1:
                gap = (width - sum(need for _f, need in row)) / (len(row) - 1)
            x = 0.0
            for index, (field, need) in enumerate(row):
                if apply:
                    self._place(field, QRect(round(x), y, need, height))
                x += (columns[index] if columns else need) + gap
            y += height + _SP["md"]
        return max(0, y - _SP["md"])


class EvenRow(_Arranged):
    """几个等宽的控件并排；有一个放不下就全部从上到下排。"""

    GAP = _SP["sm"] + 2

    def __init__(self, *widgets: QWidget, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._widgets = list(widgets)
        for widget in widgets:
            widget.setParent(self)

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt 命名
        return QSize(max((_least(w) for w in self._widgets), default=0), 0)

    def _arrange(self, width: int, *, apply: bool) -> int:
        shown = [widget for widget in self._widgets if not widget.isHidden()]
        if not shown:
            return 0
        each = (width - self.GAP * (len(shown) - 1)) // len(shown)
        fits = max(_least(widget) for widget in shown) <= each
        line = max(_height(widget, each) for widget in shown)
        y = 0
        for index, widget in enumerate(shown):
            height = line if fits else _height(widget, width)
            if apply:
                self._place(widget, QRect(index * (each + self.GAP), 0, each, height) if fits
                            else QRect(0, y, width, height))
            y += height + _SP["sm"]
        return line if fits else y - _SP["sm"]


class _Captioned:
    """框里先写名称（次要色），再写取值。"""

    GAP = _SP["sm"]

    def set_caption(self, text: str) -> None:
        self._caption = text
        self.setAccessibleName(text)
        self.updateGeometry()

    def _caption_room(self) -> int:
        return self.fontMetrics().horizontalAdvance(getattr(self, "_caption", "")) + self.GAP

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt 命名
        hint = super().sizeHint()
        return QSize(hint.width() + self._caption_room(), hint.height())

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt 命名
        return QSize(min(self.sizeHint().width(), self._caption_room() + 84),
                     super().minimumSizeHint().height())

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt 命名
        option = QStyleOptionComboBox()
        self.initStyleOption(option)
        text, option.currentText = option.currentText or self.placeholderText(), ""
        painter = QStylePainter(self)
        painter.drawComplexControl(QStyle.ComplexControl.CC_ComboBox, option)
        field = self.rect().adjusted(_SP["md"], 0, -_SP["sm"] - self.ARROW - self.GAP, 0)
        rtl = self.layoutDirection() == Qt.LayoutDirection.RightToLeft
        room = self._caption_room()
        caption = QRect(field.x(), field.y(), room - self.GAP, field.height())
        value = field.adjusted(room, 0, 0, 0)

        def side(rect: QRect) -> QRect:
            return QRect(self.width() - rect.x() - rect.width(), rect.y(),
                         rect.width(), rect.height()) if rtl else rect

        tokens = theme_module.tokens(style_module.current_theme())
        align = ((Qt.AlignmentFlag.AlignRight if rtl else Qt.AlignmentFlag.AlignLeft)
                 | Qt.AlignmentFlag.AlignVCenter)
        on = self.isEnabled()
        painter.setPen(theme_module.qcolor(tokens["text-secondary" if on else "disabled-ink"]))
        painter.drawText(side(caption), align, getattr(self, "_caption", ""))
        painter.setPen(theme_module.qcolor(tokens["text-primary" if on else "disabled-ink"]))
        painter.drawText(side(value), align, self.fontMetrics().elidedText(
            text, Qt.TextElideMode.ElideRight, value.width()))
        arrow = QRect(self.width() - _SP["sm"] - self.ARROW, (self.height() - self.ARROW) // 2,
                      self.ARROW, self.ARROW)
        painter.drawPixmap(side(arrow).topLeft(), style_module.combo_arrow(self))


class FieldCombo(_Captioned, style_module.ComboBox):
    pass


class LanguageFieldCombo(_Captioned, LanguageComboBox):
    pass


class OcrSource(_Arranged):
    """「视觉理解 / 本机 OCR」在左，「何时识别」在右；窄了就分两行。"""

    GAP = _SP["lg"] + _SP["xs"]

    def __init__(self, choices: tuple[QWidget, ...], when: QWidget,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._choices, self._when = choices, when
        for widget in (*choices, when):
            widget.setParent(self)

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt 命名
        return QSize(max(_least(widget) for widget in (*self._choices, self._when)), 0)

    def _arrange(self, width: int, *, apply: bool) -> int:
        items = [(widget, min(width, widget.sizeHint().width())) for widget in self._choices]
        last = min(width, self._when.sizeHint().width())
        line = max(_height(widget, need) for widget, need in (*items, (self._when, last)))
        x = y = 0
        for widget, need in items:
            if x and x + need > width:
                x, y = 0, y + line
            if apply:
                self._place(widget, QRect(x, y, need, line))
            x += need + self.GAP
        together = y == 0 and x + last <= width
        if not together:
            y += line + _SP["xs"]
        if apply:
            self._place(self._when, QRect(width - last if together else 0, y, last, line))
        return y + line


class OutlineLink(TextAction):
    """「原文结构 · 211 页」：文档识别标题右端的入口，点一下在下面展开。"""

    def __init__(self, section, parent: QWidget | None = None) -> None:
        super().__init__("", parent)
        self._section = section
        self.setCheckable(True)
        self.toggled.connect(section.button.setChecked)
        section.toggled.connect(self._follow)
        section.summary_label.installEventFilter(self)
        self.sync()

    def _follow(self, opened: bool) -> None:
        self.setChecked(bool(opened))

    def eventFilter(self, watched, event) -> bool:  # noqa: N802 - Qt 命名
        if event.type() == QEvent.Type.ToolTipChange:      # set_summary 每次都会改它
            self.sync()
        return super().eventFilter(watched, event)

    def sync(self) -> None:
        summary = self._section.summary_label.fullText().split(" · ")[0]
        title = self._section.title_label.text()
        self.setText(" · ".join(part for part in (title, summary) if part) + "  ›")
        self.setAccessibleName(title)
        self.setToolTip(self._section.summary_label.fullText())
        self.updateGeometry()
