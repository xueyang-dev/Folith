"""翻译模式：三张带原创流程示意图的可视化选择卡（译前准备和任务默认值共用）。

每张卡片直接呈现工作流差异（直接翻译 / 画像与术语 / 译后自动审校）与预估调用信息，
让用户在选择前即可直观比较；支持键盘方向键与回车/空格切换、日夜主题和 RTL 布局。
"""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen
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


def _paint_page(painter: QPainter, rect: QRectF, paper: QColor, rim: QColor,
                bar_color: QColor, lines: tuple[tuple[float, float, bool], ...],
                highlight: QColor | None = None) -> None:
    """Draw a crisp miniature manuscript page with proportional text bars."""
    painter.setPen(QPen(rim, 1.0))
    painter.setBrush(paper)
    painter.drawRoundedRect(rect, 3.5, 3.5)
    painter.setPen(Qt.PenStyle.NoPen)
    x0 = rect.left() + 5.0
    usable = max(4.0, rect.width() - 10.0)
    y = rect.top() + 7.0
    for width_ratio, height, accented in lines:
        painter.setBrush(highlight if (accented and highlight is not None) else bar_color)
        w = max(4.0, usable * width_ratio)
        painter.drawRoundedRect(QRectF(x0, y, w, height), height / 2, height / 2)
        y += height + 3.4


def _paint_arrow(painter: QPainter, x1: float, x2: float, y: float, color: QColor) -> None:
    pen = QPen(color, 1.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.drawLine(QPointF(x1, y), QPointF(x2, y))
    painter.drawLine(QPointF(x2 - 3.6, y - 3.0), QPointF(x2, y))
    painter.drawLine(QPointF(x2 - 3.6, y + 3.0), QPointF(x2, y))


def _paint_mode_illustration(painter: QPainter, rect: QRectF, kind: str, *,
                             selected: bool, rtl: bool) -> None:
    """Draw original editorial workflow diagram on a 168x58 logical canvas."""
    tokens = theme_module.tokens(style_module.current_theme())
    c = theme_module.qcolor
    paper = c(tokens["format-page"])
    rim = c(tokens["format-line"])
    neutral = c(tokens["format-line"])
    accent = c(tokens["accent"])
    accent_muted = QColor(accent)
    accent_muted.setAlphaF(0.72 if selected else 0.48)
    accent_soft = QColor(accent)
    accent_soft.setAlphaF(0.24 if selected else 0.16)
    ink_muted = c(tokens["library-ink-3"])
    arrow_ink = accent if selected else ink_muted
    ok_ink = c(tokens["success"])

    # Soft illustration tray
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    tray_bg = c(tokens["accent-soft"]) if selected else c(tokens["bg-surface-sunken"])
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(tray_bg)
    painter.drawRoundedRect(rect, theme_module.RADIUS["sm"], theme_module.RADIUS["sm"])

    # Fit 168x58 logical canvas centered inside rect
    lw, lh = 168.0, 58.0
    scale = min((rect.width() - 8.0) / lw, (rect.height() - 6.0) / lh)
    scale = max(0.55, min(1.15, scale))
    dx = rect.center().x() - (lw * scale) / 2.0
    dy = rect.center().y() - (lh * scale) / 2.0
    painter.translate(dx, dy)
    painter.scale(scale, scale)
    if rtl:
        painter.translate(lw, 0)
        painter.scale(-1, 1)

    source_lines = ((0.62, 2.6, False), (0.95, 2.2, False), (0.86, 2.2, False), (0.70, 2.2, False))
    target_lines = ((0.58, 2.8, True), (0.94, 2.2, False), (0.88, 2.2, False), (0.64, 2.2, False))

    if kind == "fast":
        # Direct 1-pass translation: Source page -> Target page
        _paint_page(painter, QRectF(32, 10, 34, 38), paper, rim, neutral, source_lines)
        _paint_arrow(painter, 74, 94, 29, arrow_ink)
        _paint_page(painter, QRectF(102, 10, 34, 38), paper,
                    accent_muted if selected else rim, accent_soft, target_lines, accent_muted)

    elif kind == "standard":
        # Context + Glossary anchored translation: Source + Glossary card -> Term-anchored Target
        _paint_page(painter, QRectF(20, 14, 32, 36), paper, rim, neutral, source_lines)
        # Overlapping miniature glossary / profile index card
        card = QRectF(38, 6, 32, 22)
        painter.setPen(QPen(accent_muted, 1.0))
        painter.setBrush(paper)
        painter.drawRoundedRect(card, 3.0, 3.0)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(accent_soft)
        painter.drawRoundedRect(QRectF(card.left() + 1, card.top() + 1, card.width() - 2, 6), 2.0, 2.0)
        painter.setBrush(accent_muted)
        painter.drawRoundedRect(QRectF(card.left() + 4.5, card.top() + 3.0, 12, 2.2), 1.1, 1.1)
        painter.setBrush(neutral)
        painter.drawRoundedRect(QRectF(card.left() + 4.5, card.top() + 10.5, 21, 2.0), 1.0, 1.0)
        painter.drawRoundedRect(QRectF(card.left() + 4.5, card.top() + 15.0, 16, 2.0), 1.0, 1.0)

        _paint_arrow(painter, 77, 94, 30, arrow_ink)
        tgt = QRectF(102, 10, 38, 39)
        _paint_page(painter, tgt, paper, accent_muted if selected else rim,
                    accent_soft, target_lines, accent_muted)
        # Highlighted anchored term pills inside target page
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(accent)
        painter.drawRoundedRect(QRectF(tgt.left() + 5.0, tgt.top() + 19.0, 11.5, 2.6), 1.3, 1.3)
        painter.drawRoundedRect(QRectF(tgt.left() + 16.5, tgt.top() + 24.5, 10.0, 2.6), 1.3, 1.3)

    else:
        # Thorough: Source + Glossary -> Draft galley -> Independently proofread & verified galley
        _paint_page(painter, QRectF(12, 13, 28, 34), paper, rim, neutral, source_lines[:3])
        # Mini glossary tab perched on source
        painter.setPen(QPen(accent_muted, 0.9))
        painter.setBrush(paper)
        painter.drawRoundedRect(QRectF(24, 6, 20, 12), 2.5, 2.5)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(accent_muted)
        painter.drawRoundedRect(QRectF(27.5, 10.5, 12, 2.2), 1.1, 1.1)

        _paint_arrow(painter, 48, 60, 30, arrow_ink)
        # Draft galley with editorial proof mark
        galley = QRectF(65, 11, 32, 37)
        _paint_page(painter, galley, paper, rim, accent_soft, target_lines, accent_muted)
        warn = c(tokens["warning"])
        painter.setPen(QPen(warn, 1.3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawLine(QPointF(galley.left() + 5.0, galley.top() + 23.0),
                         QPointF(galley.left() + 19.0, galley.top() + 23.0))

        _paint_arrow(painter, 103, 115, 30, arrow_ink)
        # Verified final galley with check seal
        final = QRectF(120, 11, 32, 37)
        _paint_page(painter, final, paper, accent_muted if selected else rim,
                    accent_soft, target_lines, accent_muted)
        seal_center = QPointF(final.right() - 2.0, final.bottom() - 3.0)
        painter.setPen(QPen(paper, 1.6))
        painter.setBrush(ok_ink if selected else accent_muted)
        painter.drawEllipse(seal_center, 8.2, 8.2)
        # Crisp checkmark inside seal
        check = QPainterPath(QPointF(seal_center.x() - 3.4, seal_center.y() + 0.2))
        check.lineTo(QPointF(seal_center.x() - 0.8, seal_center.y() + 2.8))
        check.lineTo(QPointF(seal_center.x() + 3.8, seal_center.y() - 2.6))
        painter.setPen(QPen(c(tokens["text-on-accent"]), 1.7, Qt.PenStyle.SolidLine,
                            Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(check)

    painter.restore()


class ModeSegment(QAbstractButton):
    """一张翻译模式可视化选择卡：顶部示意图 + 模式名 + 单选标记 + 流程摘要 + 预估。"""

    _PAD = theme_module.SPACE["xs"] + 2       # 6px
    _ILLUS_H = 46
    _MARK = 15
    _CARD_H = 112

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

    def displayed_title(self) -> str:
        """Title string as elided for the card's current width."""
        title_font = QFont(self.font())
        title_font.setPixelSize(theme_module.FONT_SIZES["reading"])
        title_font.setWeight(QFont.Weight.DemiBold)
        inner_w = max(1, self.width() - 2 * self._PAD)
        title_w = max(1, inner_w - self._MARK - theme_module.SPACE["xs"])
        return QFontMetrics(title_font).elidedText(
            self.text(), Qt.TextElideMode.ElideRight, title_w)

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

        outer = QRectF(self.rect()).adjusted(1.0, 1.0, -1.0, -1.0)
        radius = theme_module.RADIUS["md"]
        fill_token = "accent-soft" if selected else ("bg-hover" if hovered else "bg-surface")
        border_token = "accent" if selected or focused else ("border-strong" if hovered else "border-subtle")
        p.setPen(QPen(c(border_token), 2.0 if selected else 1.0))
        p.setBrush(c(fill_token))
        p.drawRoundedRect(outer, radius, radius)

        if focused and self.window().testAttribute(Qt.WidgetAttribute.WA_KeyboardFocusChange):
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(c("accent"), 1.2, Qt.PenStyle.DotLine))
            p.drawRoundedRect(outer.adjusted(3.5, 3.5, -3.5, -3.5), max(2.0, radius - 3.5),
                              max(2.0, radius - 3.5))

        # Top illustration area
        inset = 5.0
        illus_rect = QRectF(inset, inset, max(20.0, self.width() - 2 * inset), self._ILLUS_H)
        _paint_mode_illustration(p, illus_rect, self._kind, selected=selected, rtl=rtl)

        # Text region below illustration
        pad = self._PAD + 2
        y = int(illus_rect.bottom()) + 5
        inner_w = max(1, self.width() - 2 * pad)
        align = (Qt.AlignmentFlag.AlignRight if rtl else Qt.AlignmentFlag.AlignLeft) \
            | Qt.AlignmentFlag.AlignAbsolute | Qt.AlignmentFlag.AlignVCenter

        # Title + radio checkmark indicator on same row
        title_font = QFont(self.font())
        title_font.setPixelSize(theme_module.FONT_SIZES["reading"])
        title_font.setWeight(QFont.Weight.DemiBold)
        title_fm = QFontMetrics(title_font)
        title_h = max(self._MARK, title_fm.height())
        title_w = max(1, inner_w - self._MARK - theme_module.SPACE["xs"])
        title_x = pad + self._MARK + theme_module.SPACE["xs"] if rtl else pad
        p.setFont(title_font)
        p.setPen(c("library-ink"))
        p.drawText(
            QRect(title_x, y, title_w, title_h),
            int(align | Qt.TextFlag.TextSingleLine),
            title_fm.elidedText(self.text(), Qt.TextElideMode.ElideRight, title_w),
        )

        # Radio circle indicator (non-color selection signifier)
        mark_x = pad if rtl else self.width() - pad - self._MARK
        mark_y = y + (title_h - self._MARK) // 2
        p.setPen(QPen(c("accent-fill" if selected else "text-muted"), 1.4))
        p.setBrush(c("accent-fill" if selected else "bg-surface"))
        p.drawEllipse(QRectF(mark_x, mark_y, self._MARK, self._MARK))
        if selected:
            tick = icons.pixmap("check", 11, "text-on-accent", stroke=2.5,
                                dpr=self.devicePixelRatioF())
            p.drawPixmap(mark_x + 2, mark_y + 2, tick)

        y += title_h + 2

        # Workflow difference caption
        cap_font = QFont(self.font())
        cap_font.setPixelSize(theme_module.FONT_SIZES["label"])
        cap_font.setWeight(QFont.Weight.Normal)
        cap_fm = QFontMetrics(cap_font)
        p.setFont(cap_font)
        p.setPen(c("library-ink-2"))
        p.drawText(
            QRect(pad, y, inner_w, cap_fm.height()),
            int(align | Qt.TextFlag.TextSingleLine),
            cap_fm.elidedText(self._caption, Qt.TextElideMode.ElideRight, inner_w),
        )

        y += cap_fm.height() + 3

        # Footnote: compact per-tier estimate if available; otherwise subtle step depth pips.
        meta_text = self._compact_estimate
        if meta_text:
            meta_font = QFont(self.font())
            meta_font.setPixelSize(theme_module.FONT_SIZES["caption"])
            meta_font.setWeight(QFont.Weight.Normal)
            meta_fm = QFontMetrics(meta_font)
            p.setFont(meta_font)
            p.setPen(c("accent" if selected else "library-ink-3"))
            p.drawText(
                QRect(pad, y, inner_w, meta_fm.height()),
                int(align | Qt.TextFlag.TextSingleLine),
                meta_fm.elidedText(meta_text, Qt.TextElideMode.ElideRight, inner_w),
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
