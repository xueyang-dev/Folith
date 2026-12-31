"""翻译模式：三张带原创流程示意图的可视化选择卡（译前准备和任务默认值共用）。

每张卡片直接呈现工作流差异（直接翻译 / 画像与术语 / 译后自动审校）与预估调用信息，
让用户在选择前即可直观比较；支持键盘方向键与回车/空格切换、日夜主题和 RTL 布局。
"""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import QAbstractButton, QButtonGroup, QFrame, QHBoxLayout, QSizePolicy, QWidget

from . import i18n, icons
from . import style as style_module
from . import theme as theme_module


#: 模式做的四件事：（名称, 预设里的开关）。名称和「高级设置」里的开关一字不差。
MODE_STEPS: tuple[tuple[str, str], ...] = (
    ("建立文档画像", "enable_understanding"),
    ("自动识别术语", "auto_term"),
    ("使用翻译记忆", "use_tm"),
    ("译后自动审校", "enable_review"),
)


def mode_options(modes) -> list[dict]:
    """（名称, 预设键）→ 开关的数据；步骤读预设里的真实开关，不读模式名。"""
    from folith.application.task_setup import STRATEGY_PRESETS

    return [{"key": key, "label": i18n.tr(label),
             "steps": tuple((i18n.tr(name), bool(STRATEGY_PRESETS.get(key, {}).get(flag)))
                            for name, flag in MODE_STEPS)} for label, key in modes]


def steps_text(steps: dict[str, bool]) -> str:
    """「建立文档画像、自动识别术语 · 不含译后自动审校」。"""
    comma = "、" if i18n.language().startswith("zh") else ", "
    included = comma.join(name for name, on in steps.items() if on)
    excluded = comma.join(name for name, on in steps.items() if not on)
    return " · ".join(part for part in (
        included, i18n.tr('不含{v0}', v0=excluded) if excluded else "") if part)


def _mode_kind(key: str, steps: dict[str, bool]) -> str:
    """Derive visual workflow archetype from real step switches, falling back to preset key."""
    review_name = i18n.tr("译后自动审校")
    profile_name = i18n.tr("建立文档画像")
    term_name = i18n.tr("自动识别术语")
    if steps:
        if steps.get(review_name):
            return "thorough"
        if steps.get(profile_name) or steps.get(term_name):
            return "standard"
        return "fast"
    if key in ("学术增强", "精细", "研究与报告", "研究级", "深度研究"):
        return "thorough"
    if key == "快速":
        return "fast"
    return "standard"


def _mode_caption(kind: str) -> str:
    if kind == "thorough":
        return i18n.tr("译后自动审校")
    if kind == "standard":
        return i18n.tr("画像与术语")
    return i18n.tr("直接翻译")


#: 示意图的画布（px）：直接画在卡片上，靠书写起始边对齐。
_CANVAS = QSize(140, 44)


def _paint_page(painter: QPainter, x: float, ink: dict, *, active: bool = False,
                marks: dict[int, str] | None = None) -> None:
    """一页稿子：四行字；``marks`` 把某一行换成强调色或审校色。"""
    painter.setPen(QPen(ink["edge" if active else "rim"], 1.0))
    painter.setBrush(ink["paper"])
    painter.drawRoundedRect(QRectF(x + 1, 6, 26, 33), 3.5, 3.5)
    painter.setPen(Qt.PenStyle.NoPen)
    for index, width in enumerate((10, 16, 16, 12)):
        painter.setBrush(ink[(marks or {}).get(index, "line")])
        painter.drawRoundedRect(QRectF(x + 6, 13 + index * 5.5, width, 1.8), .9, .9)


def _paint_arrow(painter: QPainter, x: float, ink: dict) -> None:
    painter.setPen(QPen(ink["arrow"], 1.3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                        Qt.PenJoinStyle.RoundJoin))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawLine(QPointF(x + 1, 23), QPointF(x + 14, 23))
    painter.drawPolyline([QPointF(x + 10, 19), QPointF(x + 14, 23), QPointF(x + 10, 27)])


def _paint_mode_illustration(painter: QPainter, left: float, top: float, room: float, kind: str, *,
                             rtl: bool) -> None:
    """这一档的流程：原文 → 译文；标准多一张术语对照；精细多一遍审校。"""
    tokens = theme_module.tokens(style_module.current_theme())
    colour = theme_module.qcolor
    accent = colour(tokens["accent"])
    edge = QColor(accent)
    edge.setAlphaF(0.55)
    ink = {"paper": colour(tokens["format-page"]), "rim": colour(tokens["format-line"]),
           "line": colour(tokens["format-line"]), "edge": edge, "accent": accent,
           "arrow": colour(tokens["library-ink-3"]), "review": colour(tokens["warning"])}
    painter.save()
    painter.translate(left, top)
    scale = min(1.0, room / _CANVAS.width())
    painter.scale(scale, scale)
    if rtl:
        painter.translate(_CANVAS.width(), 0)
        painter.scale(-1, 1)
    _paint_page(painter, 0, ink)
    if kind == "fast":
        _paint_arrow(painter, 33, ink)
        _paint_page(painter, 53, ink, active=True, marks={0: "accent"})
    elif kind == "standard":
        # 压在原文角上的一张术语对照。
        painter.setPen(QPen(ink["edge"], 1.0))
        painter.setBrush(ink["paper"])
        painter.drawRoundedRect(QRectF(16, 1, 24, 13), 3, 3)
        painter.setPen(Qt.PenStyle.NoPen)
        for y in (4.5, 8.5):
            for x, token in ((20, "line"), (29, "accent")):
                painter.setBrush(ink[token])
                painter.drawRoundedRect(QRectF(x, y, 7, 1.8), .9, .9)
        _paint_arrow(painter, 44, ink)
        _paint_page(painter, 64, ink, active=True, marks={1: "accent", 2: "accent"})
    else:
        _paint_arrow(painter, 33, ink)
        _paint_page(painter, 53, ink, marks={1: "review"})
        _paint_arrow(painter, 86, ink)
        _paint_page(painter, 106, ink, active=True, marks={0: "accent"})
        seal = QPointF(132, 37)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(colour(tokens["accent-fill"]))
        painter.drawEllipse(seal, 6.5, 6.5)
        painter.setPen(QPen(colour(tokens["text-on-accent"]), 1.5, Qt.PenStyle.SolidLine,
                            Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPolyline([seal + QPointF(-3, .2), seal + QPointF(-.8, 2.4), seal + QPointF(3.1, -1.9)])
    painter.restore()


class ModeSegment(QAbstractButton):
    """一张翻译模式可视化选择卡：流程示意 + 单选标记，下面是模式名、流程摘要和预估。"""

    _PAD = theme_module.SPACE["md"] + 1
    _TOP = theme_module.SPACE["md"]
    _MARK = 17
    _RADIUS = theme_module.RADIUS["md"] + 1
    _CARD_H = 132

    def __init__(self, key: str, label: str, description: str = "",
                 steps: tuple[tuple[str, bool], ...] = (), parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setText(label)
        self.setCheckable(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setMinimumWidth(112)
        self.setFixedHeight(self._CARD_H)
        self.setAccessibleName(label)
        self.key = str(key)
        #: 工作流步骤（键是**已翻译**的步骤名）→ 这一档做不做。
        self.steps: dict[str, bool] = {name: bool(on) for name, on in steps}
        self._kind = _mode_kind(self.key, self.steps)
        self._caption = _mode_caption(self._kind)
        self._description = str(description or "")
        self._estimate = ""
        self._compact_estimate = ""
        self._basis = ""
        self._sync_tip()

    def kind(self) -> str:
        return self._kind

    def caption(self) -> str:
        return self._caption

    def _title_font(self) -> QFont:
        font = QFont(self.font())
        font.setPixelSize(theme_module.FONT_SIZES["reading"])
        font.setWeight(QFont.Weight.DemiBold)
        return font

    def displayed_title(self) -> str:
        """Title string as elided for the card's current width."""
        return QFontMetrics(self._title_font()).elidedText(
            self.text(), Qt.TextElideMode.ElideRight, max(1, self.width() - 2 * self._PAD))

    def description(self) -> str:
        return self._description

    def estimate(self) -> str:
        return self._estimate

    def set_estimate(self, tokens: str, duration: str = "", calls: str = "", *,
                     basis: str = "") -> None:
        """这一档在这份文档上的大约成本；空串表示还不知道。"""
        self._estimate = " · ".join(part for part in (calls, tokens, duration) if part)
        self._basis = basis
        # Compact card footnote prefers calls + duration so all 3 cards compare cleanly.
        self._compact_estimate = " · ".join(part for part in (calls, duration) if part) or tokens
        self._sync_tip()
        self.update()

    def _sync_tip(self) -> None:
        included = " · ".join(name for name, on in self.steps.items() if on)
        tip = "\n".join(part for part in (self.text(), self._caption, self._description,
                                          included, self._estimate, self._basis) if part)
        self.setToolTip(tip)
        self.setAccessibleDescription(tip)

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt naming
        return QSize(164, self._CARD_H)

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt naming
        return QSize(112, self._CARD_H)

    def enterEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().enterEvent(event)
        self.update()

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().leaveEvent(event)
        self.update()

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt naming
        key = event.key()
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.click()
            event.accept()
            return
        if key in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            parent = self.parentWidget()
            if isinstance(parent, ModeSwitch):
                step = (-1 if key == Qt.Key.Key_Right else 1) if self.isRightToLeft() \
                    else (1 if key == Qt.Key.Key_Right else -1)
                if parent._step_from(self.key, step):
                    event.accept()
                    return
        super().keyPressEvent(event)

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt naming
        tokens = theme_module.tokens(style_module.current_theme())

        def c(key: str) -> QColor:
            return theme_module.qcolor(tokens[key])

        selected = self.isChecked()
        hovered = self.isEnabled() and self.underMouse()
        focused = self.hasFocus()
        rtl = self.isRightToLeft()

        p = QPainter(self)
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        if not self.isEnabled():
            p.setOpacity(0.55)

        ring = 1.6 if selected else 1.0
        outer = QRectF(self.rect()).adjusted(ring / 2, ring / 2, -ring / 2, -ring / 2)
        p.setPen(QPen(c("accent" if selected or focused
                        else "border-strong" if hovered else "border-subtle"), ring))
        p.setBrush(c("accent-soft" if selected else "bg-library"))
        p.drawRoundedRect(outer, self._RADIUS, self._RADIUS)

        if focused and self.window().testAttribute(Qt.WidgetAttribute.WA_KeyboardFocusChange):
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(c("accent"), 1.2, Qt.PenStyle.DotLine))
            p.drawRoundedRect(outer.adjusted(3.5, 3.5, -3.5, -3.5), self._RADIUS - 3.5, self._RADIUS - 3.5)

        pad = self._PAD
        inner_w = max(1, self.width() - 2 * pad)
        # 单选标记在书写方向的末端角上（选没选中不只靠颜色）。
        mark_x = pad if rtl else self.width() - pad - self._MARK
        p.setPen(QPen(c("accent-fill" if selected else "library-ink-3"), 1.4))
        p.setBrush(c("accent-fill") if selected else Qt.BrushStyle.NoBrush)
        p.drawEllipse(QRectF(mark_x, self._TOP, self._MARK, self._MARK).adjusted(.7, .7, -.7, -.7))
        if selected:
            tick = icons.pixmap("check", 11, "text-on-accent", stroke=2.5,
                                dpr=self.devicePixelRatioF())
            p.drawPixmap(mark_x + 3, self._TOP + 3, tick)

        # 窄卡片里示意图等比缩小，不压到单选标记。
        room = min(_CANVAS.width(), inner_w - self._MARK - theme_module.SPACE["xs"])
        _paint_mode_illustration(p, self.width() - pad - room if rtl else pad, self._TOP, room,
                                 self._kind, rtl=rtl)

        y = self._TOP + _CANVAS.height() + theme_module.SPACE["sm"]
        align = (Qt.AlignmentFlag.AlignRight if rtl else Qt.AlignmentFlag.AlignLeft) \
            | Qt.AlignmentFlag.AlignAbsolute | Qt.AlignmentFlag.AlignVCenter
        title_font = self._title_font()
        title_h = QFontMetrics(title_font).height()
        p.setFont(title_font)
        p.setPen(c("library-ink"))
        p.drawText(QRect(pad, y, inner_w, title_h), int(align | Qt.TextFlag.TextSingleLine),
                   self.displayed_title())
        y += title_h + 2

        # Workflow difference caption
        cap_font = QFont(self.font())
        cap_font.setPixelSize(theme_module.FONT_SIZES["label"])
        cap_font.setWeight(QFont.Weight.Normal)
        cap_fm = QFontMetrics(cap_font)
        quiet = c("accent" if selected else "library-ink-3")
        p.setFont(cap_font)
        p.setPen(quiet)
        p.drawText(
            QRect(pad, y, inner_w, cap_fm.height()),
            int(align | Qt.TextFlag.TextSingleLine),
            cap_fm.elidedText(self._caption, Qt.TextElideMode.ElideRight, inner_w),
        )

        y += cap_fm.height() + 2

        # Footnote: compact per-tier estimate if available; otherwise subtle step depth pips.
        meta_text = self._compact_estimate
        if meta_text:
            p.drawText(
                QRect(pad, y, inner_w, cap_fm.height()),
                int(align | Qt.TextFlag.TextSingleLine),
                cap_fm.elidedText(meta_text, Qt.TextElideMode.ElideRight, inner_w),
            )
        else:
            # 3-stage depth indicator (translate / profile+terms / independent review)
            depth = 3 if self._kind == "thorough" else (2 if self._kind == "standard" else 1)
            pip_w, pip_h, pip_gap = 18.0, 3.0, 4.0
            total_w = 3 * pip_w + 2 * pip_gap
            start_x = (self.width() - pad - total_w) if rtl else float(pad)
            pip_y = y + 5.0
            p.setPen(Qt.PenStyle.NoPen)
            for idx in range(3):
                active = (2 - idx < depth) if rtl else (idx < depth)
                p.setBrush(c("accent" if (active and selected) else "library-ink-3" if active else "border-subtle"))
                p.drawRoundedRect(QRectF(start_x + idx * (pip_w + pip_gap), pip_y, pip_w, pip_h),
                                  pip_h / 2, pip_h / 2)
        p.end()


class ModeSwitch(QFrame):
    """三张等宽的可视化翻译模式卡（译前准备和任务默认值共用）。

    ``changed`` 只在用户真的换了一档时发出；``value()`` 为空表示当前配置不对应任何一档
    （用户逐项改过），这时哪一档都不亮。
    """

    changed = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("transparent")
        self.setFrameShape(QFrame.Shape.NoFrame)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._options: dict[str, ModeSegment] = {}
        self._value = ""
        self._row = QHBoxLayout(self)
        self._row.setContentsMargins(0, 0, 0, 0)
        self._row.setSpacing(theme_module.SPACE["sm"] + 2)

    def set_options(self, options: list[dict]) -> None:
        """每项 ``{"key", "label", "description", "steps": ((名称, 做不做), …)}``。"""
        for button in self._options.values():
            self._group.removeButton(button)
            self._row.removeWidget(button)
            button.hide()      # 先藏，再脱离父级（见 segment_assist._clear）
            button.setParent(None)
            button.deleteLater()
        self._options = {}
        self._value = ""
        for item in options:
            key = str(item.get("key") or "")
            if not key:
                continue
            button = ModeSegment(key, str(item.get("label") or key),
                                 str(item.get("description") or ""),
                                 tuple(item.get("steps") or ()), self)
            button.clicked.connect(lambda _checked=False, k=key: self._pick(k))
            self._group.addButton(button)
            self._row.addWidget(button, 1)
            self._options[key] = button

    def options(self) -> tuple[str, ...]:
        return tuple(self._options)

    def button(self, key: str) -> ModeSegment | None:
        return self._options.get(key)

    def set_estimates(self, texts: dict[str, tuple[str, str, str]], basis: str = "") -> None:
        """每一档的（token, 耗时, 调用次数）与估算依据；空字典表示清掉。"""
        for key, button in self._options.items():
            button.set_estimate(*texts.get(key, ("", "", "")), basis=basis)

    def value(self) -> str:
        return self._value

    def steps(self) -> dict[str, bool]:
        """选中的那一档做哪几步；一档都没选时为空。"""
        button = self._options.get(self._value)
        return dict(button.steps) if button is not None else {}

    def set_value(self, key: str) -> None:
        """选中一档；空值表示一档都不选。不发 ``changed``。"""
        key = str(key or "")
        if key == self._value:
            return
        if not key:
            self._group.setExclusive(False)
            for button in self._options.values():
                button.setChecked(False)
            self._group.setExclusive(True)
            self._value = ""
            return
        button = self._options.get(key)
        if button is not None:
            button.setChecked(True)
            self._value = key

    def _step_from(self, key: str, delta: int) -> bool:
        keys = list(self._options)
        if key not in keys or len(keys) <= 1:
            return False
        target = keys[(keys.index(key) + delta) % len(keys)]
        button = self._options[target]
        button.setFocus(Qt.FocusReason.TabFocusReason)
        button.click()
        return True

    def _pick(self, key: str) -> None:
        if key != self._value:
            self._value = key
            self.changed.emit(key)
