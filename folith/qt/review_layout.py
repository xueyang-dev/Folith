"""审校页的版面：左边是问题清单，右边只讲一个问题，操作固定在底栏。

左栏三行（必须处理 / 建议 / 已处理）是筛选，点哪行看哪组；风险分级收在「全部风险」菜单里。
右边依次是标题、原文、当前译文、建议，再往下是「证据」和「AI 解读」两行，点开才展开。
审校全部段落、一致性回修、概念决策、自动处理在顶栏（:class:`ReviewTools`）。

这里只建控件并挂到面板上，选中什么、按钮何时出现仍由
:class:`folith.qt.review_panel.ReviewPanel` 决定。
"""
from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QActionGroup, QFont, QFontMetrics, QPainter, QPen, QShortcut, QTextLayout
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton, QScrollArea, QSizePolicy,
    QStyle, QStyledItemDelegate, QTextBrowser, QVBoxLayout, QWidget, QWidgetAction,
)

from folith import review_queues

from . import components, i18n, icons, pdf_panel, platform_ui
from . import style as style_module
from . import theme as theme_module
from .library_sidebar import NavItem
from .name_conflict import NameConflictWidget
from .review_queue_list import QueueList, SECTION_HEADER_ROLE
from .split_button import mirror_halves
from .workbench_footer import FooterDock
from .workbench_toolbar import MirrorMenu, menu_button, text_menu_button

SIDEBAR_WIDTH = 292
#: 正文左边的留白和一栏的最大宽度：再宽眼睛就要来回找行首。
MARGIN = theme_module.SPACE["xl"] * 2
COLUMN_WIDTH = 680
_INSET = theme_module.SPACE["sm"] + theme_module.SPACE["xxs"]

#: 左栏的分组。「自动处理（审计）」只在打开自动处理后出现。
NAV = (("must", "alert-circle"), ("suggested", "lightbulb"),
       ("reference", "check-circle"), ("auto", "sparkles"))


def action_button(text: str, icon_name: str, kind: str = "secondary", *, action: str = "",
                  hint_label: str = "", large: bool = True) -> QPushButton:
    """放得下就写全、放不下就省略（完整文字在提示里）的按钮；``action`` 带上键帽。"""
    if action:
        button = components.KeyHintButton(text, action, label=hint_label or text)
    else:
        button = style_module.ElideButton(text)
    style_module.set_button(button, kind, large=large)
    button.setProperty("iconName", icon_name)
    if icon_name:
        style_module.set_button_icon(button, icon_name)
    return button


# ---------------------------------------------------------------------------
# 左栏
# ---------------------------------------------------------------------------
class QueueDelegate(QStyledItemDelegate):
    """清单里的一行：每组首项上方画克制的分组标题，行内第一行是问题/段号，第二行是摘要与位置。"""

    HEIGHT = 54
    HEADER_HEIGHT = 28
    _TONE_TOKENS = {
        "danger": "danger",
        "warn": "warning",
        "info": "accent",
        "ok": "success",
        "muted": "text-muted",
    }

    def sizeHint(self, _option, index) -> QSize:  # noqa: N802 - Qt naming
        header = index.data(SECTION_HEADER_ROLE)
        return QSize(0, self.HEIGHT + (self.HEADER_HEIGHT if header else 0))

    def paint(self, painter: QPainter, option, index) -> None:
        tokens = theme_module.tokens(style_module.current_theme())
        colour = lambda name: theme_module.qcolor(tokens[name])  # noqa: E731
        rtl = option.direction == Qt.LayoutDirection.RightToLeft
        side = Qt.AlignmentFlag.AlignRight if rtl else Qt.AlignmentFlag.AlignLeft
        end_side = Qt.AlignmentFlag.AlignLeft if rtl else Qt.AlignmentFlag.AlignRight

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        header = index.data(SECTION_HEADER_ROLE)
        item_rect = QRect(option.rect)
        if header:
            label, count, tone = header
            head_rect = QRect(item_rect.left(), item_rect.top(), item_rect.width(), self.HEADER_HEIGHT)
            item_rect.setTop(item_rect.top() + self.HEADER_HEIGHT)
            if index.row() > 0:
                painter.fillRect(head_rect.left() + _INSET, head_rect.top() + 3,
                                 max(0, head_rect.width() - 2 * _INSET), 1,
                                 colour("border-hairline"))
            dot_size = 6
            dot_y = head_rect.top() + (self.HEADER_HEIGHT - dot_size) // 2 + (3 if index.row() > 0 else 1)
            dot_x = (head_rect.right() - _INSET - dot_size) if rtl else (head_rect.left() + _INSET)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(colour(self._TONE_TOKENS.get(tone, "text-muted")))
            painter.drawEllipse(QRectF(dot_x, dot_y, dot_size, dot_size))

            head_font = QFont(option.font)
            head_font.setPixelSize(theme_module.FONT_SIZES["caption"])
            head_font.setWeight(QFont.Weight.DemiBold)
            painter.setFont(head_font)
            head_fm = QFontMetrics(head_font)
            count_text = str(count)
            count_w = head_fm.horizontalAdvance(count_text) + 4
            text_y = head_rect.top() + (self.HEADER_HEIGHT - head_fm.height()) // 2 + (3 if index.row() > 0 else 1)
            gap = theme_module.SPACE["xs"] + 2
            label_left = (head_rect.left() + _INSET + count_w + gap) if rtl else (head_rect.left() + _INSET + dot_size + gap)
            label_right = (head_rect.right() - _INSET - dot_size - gap) if rtl else (head_rect.right() - _INSET - count_w - gap)
            label_w = max(0, label_right - label_left)
            painter.setPen(colour("library-ink-2"))
            painter.drawText(
                QRect(label_left, text_y, label_w, head_fm.height()),
                int(side | Qt.AlignmentFlag.AlignAbsolute | Qt.AlignmentFlag.AlignVCenter
                    | Qt.TextFlag.TextSingleLine),
                head_fm.elidedText(str(label), Qt.TextElideMode.ElideRight, label_w),
            )
            count_x = (head_rect.left() + _INSET) if rtl else (head_rect.right() - _INSET - count_w)
            painter.setPen(colour("library-ink-3"))
            painter.drawText(
                QRect(count_x, text_y, count_w, head_fm.height()),
                int(end_side | Qt.AlignmentFlag.AlignAbsolute | Qt.AlignmentFlag.AlignVCenter
                    | Qt.TextFlag.TextSingleLine),
                count_text,
            )

        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        focused = (selected and option.widget is not None and option.widget.hasFocus()
                   and getattr(option.widget, "keyboard", True))
        box = QRectF(item_rect).adjusted(.5, .5, -.5, -.5)
        if selected or hovered:
            edge = "accent" if focused else "border-strong" if selected else ""
            painter.setPen(QPen(colour(edge), 1) if edge else Qt.PenStyle.NoPen)
            painter.setBrush(colour("bg-surface-raised" if selected else "library-hover"))
            painter.drawRoundedRect(box, theme_module.RADIUS["md"], theme_module.RADIUS["md"])
        title, _, second = str(index.data(Qt.ItemDataRole.DisplayRole) or "").partition("\n")
        lines = [(title, "body", QFont.Weight.Medium, "library-ink")]
        if second:
            lines.append((second, "label", QFont.Weight.Normal, "library-ink-2"))
        room = item_rect.adjusted(_INSET, 0, -_INSET, 0)
        fonts = []
        for text, size, weight, token in lines:
            font = QFont(option.font)
            font.setPixelSize(theme_module.FONT_SIZES[size])
            font.setWeight(weight)
            fonts.append((text, font, QFontMetrics(font), token))
        gap = theme_module.SPACE["xxs"]
        height = sum(metrics.height() for _t, _f, metrics, _c in fonts) + gap * (len(fonts) - 1)
        top = room.top() + (room.height() - height) // 2
        for text, font, metrics, token in fonts:
            painter.setFont(font)
            painter.setPen(colour(token))
            painter.drawText(
                QRect(room.left(), top, room.width(), metrics.height()),
                int(side | Qt.AlignmentFlag.AlignAbsolute | Qt.AlignmentFlag.AlignVCenter
                    | Qt.TextFlag.TextSingleLine),
                metrics.elidedText(text, Qt.TextElideMode.ElideRight, room.width()))
            top += metrics.height() + gap
        painter.restore()


class RiskMenu(QObject):
    """「全部风险 ⌄」：必审 / 抽查 / 低风险，各带数量和快捷键。"""

    changed = Signal(str)

    OPTIONS = (("all", "全部", "review_queue_all"),
               (review_queues.MUST_REVIEW, "必审", "review_queue_must"),
               (review_queues.SPOT_CHECK, "抽查", "review_queue_spot"),
               (review_queues.LOW_RISK, "低风险", "review_queue_low"))

    def __init__(self, panel: QWidget) -> None:
        super().__init__(panel)
        self.button, self.menu = text_menu_button("segmentFilter")
        self._value = "all"
        self._group = QActionGroup(self.menu)
        self.actions: dict[str, QAction] = {}
        self.shortcuts: dict[str, QShortcut] = {}
        for key, _label, name in self.OPTIONS:
            action = self.menu.addAction("")
            action.setCheckable(True)
            action.setChecked(key == "all")
            action.triggered.connect(lambda _checked=False, value=key: self.choose(value))
            self._group.addAction(action)
            self.actions[key] = action
            shortcut = QShortcut(platform_ui.shortcut(name), panel)
            shortcut.activated.connect(lambda value=key: self.choose(value))
            self.shortcuts[key] = shortcut
        self.set_counts({})

    def value(self) -> str:
        return self._value

    def choose(self, key: str) -> None:
        if key not in self.actions:
            return
        self.actions[key].setChecked(True)
        if key != self._value:
            self._value = key
            self._sync_label()
            self.changed.emit(key)

    def set_counts(self, counts: dict) -> None:
        for key, label, name in self.OPTIONS:
            count = int(counts.get(key) or 0)
            self.actions[key].setText(
                f"{i18n.tr(label)} {count}\t{components.key_hint_text(name)}")
        self._sync_label()

    def _sync_label(self) -> None:
        label = next(label for key, label, _name in self.OPTIONS if key == self._value)
        text = i18n.tr('全部风险') if self._value == "all" else i18n.tr(label)
        self.button.setText(text)
        self.button.setAccessibleName(f"{i18n.tr('审校队列筛选')} · {text}")
        self.button.setProperty("active", "false" if self._value == "all" else "true")
        style_module.repolish(self.button)


def _status_line(name: str, *, wrap: bool = True) -> QLabel:
    label = QLabel("")
    label.setObjectName(name)
    label.setWordWrap(wrap)
    label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    return label


def _sidebar(panel) -> QFrame:
    panel.queue_area = area = QFrame()
    area.setObjectName("qaQueue")
    area.setFixedWidth(SIDEBAR_WIDTH)
    column = QVBoxLayout(area)
    column.setContentsMargins(_INSET, _INSET, _INSET, theme_module.SPACE["md"])
    column.setSpacing(0)
    panel.nav = {}
    for key, icon in NAV:
        item = NavItem(i18n.tr(panel.group_label(key)), icon)
        item.clicked.connect(lambda _checked=False, name=key: panel.show_group(name))
        column.addWidget(item)
        panel.nav[key] = item
        if key == "must":
            panel.queue_summary = _status_line("reviewCoverage")
            panel.queue_summary.setContentsMargins(_INSET, theme_module.SPACE["xs"], _INSET, theme_module.SPACE["xs"])
            panel.queue_summary.hide()
            column.addWidget(panel.queue_summary)
    column.addSpacing(theme_module.SPACE["lg"])
    heading = QHBoxLayout()
    column.addLayout(heading)
    heading.setContentsMargins(0, 0, 0, 0)
    heading.setSpacing(0)
    heading.addSpacing(_INSET)          # 占位会跟着书写方向换边，边距不会
    panel.count_label = style_module.ElideLabel("")
    panel.count_label.setObjectName("reviewCount")
    panel.count_label.set_edge("start")
    panel.risk_filter = RiskMenu(panel)
    panel.risk_filter.changed.connect(panel._risk_changed)
    heading.addWidget(panel.count_label, 1)
    heading.addWidget(panel.risk_filter.button)
    column.addSpacing(theme_module.SPACE["xs"])

    panel.list = QueueList(panel._row_payload, section_of=panel._row_section)
    panel.list.setObjectName("reviewQueue")
    panel.list.setItemDelegate(QueueDelegate(panel.list))
    panel.list.setAccessibleName(i18n.tr('审校队列'))
    panel.list.currentRowChanged.connect(panel._current_changed)
    column.addWidget(panel.list, 1)
    panel.empty_label = _status_line("reviewEmpty")
    panel.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    column.addWidget(panel.empty_label, 1)

    # 审校覆盖了多少、还有哪些风险：不占正文，放在清单下面。
    column.addSpacing(theme_module.SPACE["sm"])
    foot = QVBoxLayout()
    column.addLayout(foot)
    foot.setContentsMargins(_INSET, 0, _INSET, 0)
    foot.setSpacing(theme_module.SPACE["xxs"])
    panel.headline = _status_line("reviewHeadline")
    panel.detail = _status_line("reviewCoverage")
    panel.findings_summary = _status_line("reviewFindingsSummary")
    panel.risk_hint = _status_line("reviewCoverage")
    panel.risk_hint.setVisible(False)
    for label in (panel.headline, panel.detail, panel.findings_summary, panel.risk_hint):
        foot.addWidget(label)
    return area


# ---------------------------------------------------------------------------
# 右边：一个问题
# ---------------------------------------------------------------------------
class ReadingTextBrowser(QTextBrowser):
    """一栏正文：不自己滚动，内容多高就多高，由外面的滚动区滚。"""

    def __init__(self) -> None:
        super().__init__()
        self._fit_timer = QTimer(self)
        self._fit_timer.setSingleShot(True)
        self._fit_timer.timeout.connect(self._fit_document)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.document().setDocumentMargin(0)
        self.document().documentLayout().documentSizeChanged.connect(self._schedule_fit)
        self.textChanged.connect(self._schedule_fit)

    def changeEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().changeEvent(event)
        if event.type() in (event.Type.FontChange, event.Type.ApplicationFontChange):
            self._schedule_fit()

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().resizeEvent(event)
        self._schedule_fit()

    def _schedule_fit(self, *_args) -> None:
        if not self._fit_timer.isActive():
            self._fit_timer.start(0)

    def _fit_document(self) -> None:
        height = int(self.document().size().height() + 2 * self.frameWidth() + 1)
        height = max(self.fontMetrics().lineSpacing(), height)
        if self.minimumHeight() != height or self.maximumHeight() != height:
            self.setFixedHeight(height)


class WrapCheckBox(style_module.CheckBox):
    """窄窗口里整句换行的复选框：要人确认的话不能被裁掉半句。"""

    _INDICATOR = 32         # 方框、间隔和两边的余量

    def __init__(self, text: str, parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self._full = text
        self.setAccessibleName(text)

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt naming
        return QSize(0, super().minimumSizeHint().height())

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().resizeEvent(event)
        layout = QTextLayout(self._full, self.font())
        layout.beginLayout()
        lines = []
        while (line := layout.createLine()).isValid():
            line.setLineWidth(max(1, self.width() - self._INDICATOR))
            lines.append(self._full[line.textStart():line.textStart() + line.textLength()].strip())
        layout.endLayout()
        if self.text() != "\n".join(lines):
            self.setText("\n".join(lines))


class Disclosure(QPushButton):
    """正文下面的一行：名称在前，末端是一句说明和箭头；点开在下面展开。"""

    HEIGHT = 48

    def __init__(self, text: str, parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setObjectName("reviewDisclosure")
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(self.HEIGHT)
        self.setAccessibleName(text)
        self._value = ""
        self.toggled.connect(lambda _on: self.update())

    def value(self) -> str:
        return self._value

    def set_value(self, text: str) -> None:
        if text != self._value:
            self._value = text
            self.setAccessibleDescription(text)
            self.update()

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt naming
        # 空格由 Qt 处理；回车在对话框以外不会按下按钮，这里补上。
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not event.isAutoRepeat():
            self.click()
            return
        super().keyPressEvent(event)

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt naming
        tokens = theme_module.tokens(style_module.current_theme())
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        width, height = self.width(), self.height()
        painter.fillRect(0, 0, width, 1, theme_module.qcolor(tokens["library-line"]))
        rtl, lively = self.isRightToLeft(), self.underMouse() or self.hasFocus()
        arrow, gap = 14, theme_module.SPACE["sm"]
        name = "chevron-down" if self.isChecked() else "chevron-left" if rtl else "chevron-right"
        icons.icon(name, arrow, "library-ink-2" if lively else "library-ink-3").paint(
            painter, QRect(0 if rtl else width - arrow, (height - arrow) // 2, arrow, arrow))
        start = Qt.AlignmentFlag.AlignRight if rtl else Qt.AlignmentFlag.AlignLeft
        end = Qt.AlignmentFlag.AlignLeft if rtl else Qt.AlignmentFlag.AlignRight
        fixed = Qt.AlignmentFlag.AlignAbsolute | Qt.AlignmentFlag.AlignVCenter
        font = QFont(self.font())
        font.setPixelSize(theme_module.FONT_SIZES["body"])
        painter.setFont(font)
        painter.setPen(theme_module.qcolor(tokens["library-ink" if self.isEnabled() else "disabled-ink"]))
        painter.drawText(QRect(0, 0, width, height), int(start | fixed), self.text())
        label = QFontMetrics(font).horizontalAdvance(self.text())
        painter.setPen(theme_module.qcolor(tokens["library-ink" if lively else "library-ink-2"]))
        room = max(0, width - label - arrow - 3 * gap)
        left = arrow + gap if rtl else width - arrow - gap - room
        painter.drawText(QRect(left, 0, room, height), int(end | fixed),
                         QFontMetrics(font).elidedText(self._value, Qt.TextElideMode.ElideRight, room))
        if self.hasFocus():
            painter.setPen(QPen(theme_module.qcolor(tokens["accent"]), 1.5))
            painter.drawLine(QPointF(0, height - 1), QPointF(width, height - 1))
        painter.end()

    def enterEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().enterEvent(event)
        self.update()

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().leaveEvent(event)
        self.update()


def _explanation(panel) -> QFrame:
    """AI 解读的结果：只读，不写任务状态、不产生任何决定。"""
    tr = i18n.tr
    panel.ai_explain_button = Disclosure(tr('AI 解读'))
    panel.ai_explain_button.set_value(tr('只解释，不改译文'))
    panel.ai_explain_button.setToolTip(tr("只解释当前选中的问题，不改动译文"))
    panel.ai_explain_button.clicked.connect(panel._explain_clicked)
    panel.explain_area = area = QFrame()
    area.setObjectName("qaExplain")
    column = QVBoxLayout(area)
    column.setContentsMargins(0, 0, 0, theme_module.SPACE["md"])
    column.setSpacing(theme_module.SPACE["sm"])
    panel.explain_status = _status_line("reviewCoverage")
    column.addWidget(panel.explain_status)
    panel.explain_text = ReadingTextBrowser()
    panel.explain_text.setObjectName("reviewEvidence")
    panel.explain_text.setOpenExternalLinks(False)
    panel.explain_text.setVisible(False)
    column.addWidget(panel.explain_text)
    row = QHBoxLayout()
    column.addLayout(row)
    row.setSpacing(theme_module.SPACE["sm"])
    panel.explain_copy = action_button(tr('复制'), "copy", large=False)
    panel.explain_copy.clicked.connect(panel._copy_explanation)
    panel.explain_retry = action_button(tr('重试'), "refresh", large=False)
    panel.explain_retry.clicked.connect(lambda: panel._explain_selected(force=True))
    for button in (panel.explain_copy, panel.explain_retry):
        button.setVisible(False)
        row.addWidget(button)
    row.addStretch(1)
    area.setVisible(False)
    return area


def _detail_column(panel) -> QWidget:
    """标题、正文、证据、解读、处理说明，从上到下一栏。"""
    tr = i18n.tr
    body = QWidget()
    body.setObjectName("qaReviewContent")
    body.setMaximumWidth(COLUMN_WIDTH)
    column = QVBoxLayout(body)
    column.setContentsMargins(0, 0, 0, theme_module.SPACE["xl"])
    column.setSpacing(0)

    head = QHBoxLayout()
    column.addLayout(head)
    head.setSpacing(theme_module.SPACE["md"])
    panel.item_title = _status_line("reviewItemTitle")
    head.addWidget(panel.item_title, 1)
    panel.source_button = action_button(tr('原页'), "eye", large=False)
    panel.source_button.setVisible(False)
    panel.source_button.clicked.connect(panel._open_source)
    head.addWidget(panel.source_button, 0, Qt.AlignmentFlag.AlignTop)
    column.addSpacing(theme_module.SPACE["xs"])
    panel.item_meta = _status_line("reviewItemMeta")
    column.addWidget(panel.item_meta)
    column.addSpacing(theme_module.SPACE["xl"])

    panel.item_body = ReadingTextBrowser()
    panel.item_body.setObjectName("reviewDetail")
    panel.item_body.setOpenExternalLinks(False)
    panel.item_body.setOpenLinks(False)
    panel.item_body.anchorClicked.connect(panel._reading_link)
    panel.item_body.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
    panel.item_body.setAccessibleName(tr('审校详情'))
    column.addWidget(panel.item_body)

    # 名字译法不一：选一个统一。确认按钮在底栏，和别的操作同一个位置。
    panel.conflict = NameConflictWidget(confirm_inside=False)
    panel.conflict.previewRequested.connect(panel.entityPreviewRequested.emit)
    panel.conflict.repairRequested.connect(panel.entityRepairRequested.emit)
    panel.conflict.acceptRequested.connect(panel.entityAcceptRequested.emit)
    panel.conflict.locateRequested.connect(panel._locate_segment)
    panel.conflict.confirmChanged.connect(panel._sync_unify)
    panel.conflict.setVisible(False)
    column.addWidget(panel.conflict)

    panel.source_confirm_box = WrapCheckBox(tr('我已回看 PDF 原页，确认这段是有效正文'))
    panel.source_confirm_box.toggled.connect(panel._sync_buttons)
    panel.source_note_edit = QLineEdit()
    panel.source_note_edit.setPlaceholderText(
        tr('原文核对依据，例如：原页正文清晰可读，且与前后句连续。'))
    panel.source_note_edit.setAccessibleName(tr('原文核对依据'))
    panel.source_note_edit.textChanged.connect(panel._sync_buttons)
    for widget in (panel.source_confirm_box, panel.source_note_edit):
        column.addSpacing(theme_module.SPACE["sm"])
        column.addWidget(widget)

    column.addSpacing(theme_module.SPACE["xl"])
    panel.evidence_toggle = Disclosure(tr('证据'))
    panel.evidence_toggle.clicked.connect(panel._evidence_clicked)
    column.addWidget(panel.evidence_toggle)
    panel.evidence_area = QFrame()
    panel.evidence_area.setObjectName("qaEvidence")
    evidence = QVBoxLayout(panel.evidence_area)
    evidence.setContentsMargins(0, 0, 0, theme_module.SPACE["md"])
    panel.evidence_body = ReadingTextBrowser()
    panel.evidence_body.setObjectName("reviewEvidence")
    panel.evidence_body.setOpenExternalLinks(False)
    panel.evidence_body.setAccessibleName(tr('证据'))
    evidence.addWidget(panel.evidence_body)
    panel.evidence_area.setVisible(False)
    column.addWidget(panel.evidence_area)
    explain_area = _explanation(panel)
    column.addWidget(panel.ai_explain_button)
    column.addWidget(explain_area)

    panel.note_edit = QLineEdit()
    panel.note_edit.setObjectName("reviewNote")
    panel.note_edit.setTextMargins(-2, 0, -2, 0)   # QLineEdit 自己留的 2px：和上面两行对齐
    panel.note_edit.setPlaceholderText(tr('处理说明（可选）：这次决定的依据'))
    panel.note_edit.setAccessibleName(tr('处理说明'))
    column.addWidget(panel.note_edit)
    column.addStretch(1)
    return body


# ---------------------------------------------------------------------------
# 底栏
# ---------------------------------------------------------------------------
class StepPair(QWidget):
    """成对的两个箭头，拼成一个形状：上一项、下一项。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        self.previous, self.next = QPushButton(self), QPushButton(self)
        for button, half, action, label in (
                (self.previous, "main", "review_previous", i18n.tr('上一项')),
                (self.next, "menu", "review_next", i18n.tr('下一项'))):
            style_module.set_button(button, "secondary", large=True)
            button.setProperty("split", half)
            button.setProperty("step", "true")
            button.setAccessibleName(label)
            button.setAccessibleDescription(components.key_hint_text(action))
            button.setToolTip(f"{label} {components.KeyHint.html(action)}")
            row.addWidget(button)
        self._mirror()

    def changeEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().changeEvent(event)
        if event.type() == event.Type.LayoutDirectionChange:
            self._mirror()

    def _mirror(self) -> None:
        mirror_halves(self, (self.previous, self.next))
        back, forward = ("chevron-right", "chevron-left") if self.isRightToLeft() \
            else ("chevron-left", "chevron-right")
        style_module.set_button_icon(self.previous, back)
        style_module.set_button_icon(self.next, forward)


class ReviewFooter(QFrame):
    """固定在底部的一行：走到哪一项、能做什么。最多一个实心按钮，总在最末端。

    ``actions`` 是可能出现在这一行的按钮；少用的收进「···」（见 ``overflow``）。
    """

    HEIGHT = 60

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("qaActionBar")
        self.setFixedHeight(self.HEIGHT)
        self.steps = StepPair()
        self.position = style_module.ElideLabel("")
        self.position.setObjectName("reviewPosition")
        self.position.set_edge("start")
        self.more_button, menu = menu_button("more", i18n.tr('更多操作'))
        self._holder = QWidget(self)
        self.overflow = MirrorMenu(menu, self._holder)
        self._row = row = QHBoxLayout(self)
        row.setContentsMargins(MARGIN, 0, theme_module.SPACE["xl"], 0)
        row.setSpacing(theme_module.SPACE["sm"])
        row.addWidget(self.steps)
        row.addSpacing(theme_module.SPACE["xs"])
        row.addWidget(self.position, 1)
        row.addWidget(self.more_button)
        self._first = row.count()
        self._actions: list[QPushButton] = []
        self._spare: list[QPushButton] = []

    def add_actions(self, *buttons: QPushButton) -> None:
        for button in buttons:
            self._row.addWidget(button)
            self._actions.append(button)

    def add_spare(self, button: QPushButton, icon: str, keys: str) -> None:
        """窗口窄的时候先把它收进「···」，而不是把每个按钮都省略成「…」。"""
        self.overflow.add(button, icon, keys=keys)
        self._spare.append(button)
        self._restore(button)

    def _restore(self, button: QPushButton) -> None:
        before = self._actions[:self._actions.index(button)]
        self.overflow.move(button, self._row, self._first + sum(
            self._row.indexOf(other) >= 0 for other in before))

    def primary(self) -> QPushButton | None:
        return next((button for button in self._actions
                     if not button.isHidden() and button.property("kind") == "primary"), None)

    def arrange(self) -> None:
        """放不下的先收进「···」；实心按钮放到最末端；「···」是空的就不出现。"""
        self._fit()
        primary = self.primary()
        if primary is not None and self._row.indexOf(primary) != self._row.count() - 1:
            self._row.removeWidget(primary)
            self._row.addWidget(primary)
        self.more_button.setVisible(not self.overflow.empty())

    def _fit(self) -> None:
        margins = self._row.contentsMargins()       # 布局自己的 geometry() 可能还是旧的
        room = self.width() - margins.left() - margins.right()
        gap = self._row.spacing()
        shown = [button for button in self._actions if not button.isHidden()]
        used = (self.steps.sizeHint().width() + theme_module.SPACE["xs"] + gap
                + self.position.fontMetrics().horizontalAdvance(self.position.text()) + gap
                + self.more_button.sizeHint().width() + gap
                + sum(button.sizeHint().width() + gap for button in shown))
        for button in self._spare:
            if button not in shown:
                continue
            if button.property("kind") == "primary":     # 主按钮一直在外面
                if self.overflow.holds(button):
                    self._restore(button)
                continue
            inside = self.overflow.holds(button)
            if room > 0 and used > room:
                used -= button.sizeHint().width() + gap
                if not inside:
                    self.overflow.move(button)
            elif inside:
                self._restore(button)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().resizeEvent(event)
        self.arrange()

    def set_position(self, index: int, total: int) -> None:
        self.position.setText(
            i18n.tr('第 {v0} 项，共 {v1} 项', v0=index + 1, v1=total) if 0 <= index < total else "")
        self.steps.previous.setEnabled(0 < index < total)
        self.steps.next.setEnabled(0 <= index < total - 1)


def _footer(panel) -> ReviewFooter:
    tr = i18n.tr
    labels = {name: tr(label) for name, label in platform_ui.REVIEW_ACTIONS}

    def button(text: str, icon: str, kind: str, slot, tip: str = "", *, action: str = "",
               large: bool = True) -> QPushButton:
        widget = action_button(text, icon, kind, action=action, large=large,
                               hint_label=labels.get(action, ""))
        if tip:
            widget.setToolTip(tip)
        widget.clicked.connect(lambda _checked=False: slot())
        return widget

    footer = panel.action_bar = ReviewFooter()
    panel.previous_button, panel.next_button = footer.steps.previous, footer.steps.next
    panel.previous_button.clicked.connect(lambda _checked=False: panel._step(-1))
    panel.next_button.clicked.connect(lambda _checked=False: panel._step(1))

    panel.preserve_button = button(
        tr('保留当前译文'), "", "quiet", lambda: panel._emit_resolve("preserved"),
        tr('这次不改：驳回这一项或接受它的风险，并记录理由'), action="review_keep")
    panel.confirm_button = button(
        tr('确认已解决'), "check", "secondary", lambda: panel._emit_resolve("human_fixed"),
        tr('当前译文已经满足这一项要求（不修改译文）'), action="review_confirm")
    panel.edit_button = button(tr('修改译文'), "edit", "secondary", panel._emit_edit,
                               action="review_edit")
    panel.review_button = button(tr('审校本段'), "shield-check", "secondary", panel._emit_review)
    panel.audit_revoke_button = button(
        tr('撤销自动处理'), "refresh", "secondary", panel._emit_audit_revoke,
        tr('撤销这条自动处理结论；撤销会暂存撤回候选，仍需采用才会改正文。'))
    panel.confirm_source_button = button(
        tr('确认原文并重新翻译'), "check-circle", "primary", panel._emit_confirm_source)
    panel.unify_button = button(tr('确认'), "", "primary", panel.conflict.confirm_button.click)
    panel.apply_button = button(
        tr('暂存为候选'), "", "primary", panel._emit_apply,
        tr('把建议译文暂存为候选并显示差异；采用后才会写入译文'), action="review_apply")
    footer.add_actions(panel.preserve_button, panel.confirm_button, panel.edit_button,
                       panel.review_button, panel.audit_revoke_button,
                       panel.confirm_source_button, panel.unify_button, panel.apply_button)

    panel.open_button = button(
        tr('确认问题存在'), "alert", "secondary", lambda: panel._emit_resolve("confirmed_open"),
        tr('问题是真的，但译文还没改：这一项保持待处理，仍会挡住交付'), action="review_open")
    panel.retranslate_button = button(tr('重译本段'), "refresh", "secondary", panel._emit_retranslate)
    # 把这条建议确认成项目风格规则，以后的任务也按它译：这是人的决定，不用星芒。
    panel.style_rule_button = button(
        tr('保存为项目风格规则…'), "sliders", "secondary",
        lambda: panel.styleRuleRequested.emit(panel.selected_item() or {},
                                              panel.note_edit.text().strip()))
    footer.add_spare(panel.confirm_button, "check", components.key_hint_text("review_confirm"))
    footer.add_spare(panel.preserve_button, "check-circle", components.key_hint_text("review_keep"))
    footer.add_spare(panel.edit_button, "edit", components.key_hint_text("review_edit"))
    footer.overflow.add(panel.open_button, "alert", keys=components.key_hint_text("review_open"))
    footer.overflow.add(panel.retranslate_button, "refresh")
    footer.overflow.add(panel.style_rule_button, "sliders")
    for widget in (panel.audit_revoke_button, panel.unify_button):
        widget.setVisible(False)
    return footer


# ---------------------------------------------------------------------------
# 顶栏里的几个入口
# ---------------------------------------------------------------------------
class ReviewTools(QObject):
    """「审校全部段落」和「···」里的审校操作；只在审校页出现。

    面板单独使用时（测试）它们没有位置，但仍然存在、可以点。
    """

    def __init__(self, panel) -> None:
        super().__init__(panel)
        from .triage_mode import TriageModeRow
        tr = i18n.tr
        self._holder = QWidget(panel)
        self._holder.hide()
        panel.review_all_button = action_button(tr('审校全部段落'), "", large=False)
        panel.review_all_button.setParent(self._holder)
        panel.review_all_button.clicked.connect(
            lambda _checked=False: panel.reviewAllRequested.emit())

        def entry(text: str, icon: str, signal, tip: str = "") -> QAction:
            action = QAction(icons.icon(icon, 16, "text-secondary"), text, self)
            action.setToolTip(tip or text)
            action.triggered.connect(lambda _checked=False: signal.emit())
            return action

        self.review_all_action = entry(tr('审校全部段落'), "shield-check", panel.reviewAllRequested)
        panel.batch_unify_action = entry(
            tr('批量统一译名（{v0}）', v0=0), "check-circle", panel.batchUnifyRequested,
            tr('一次预览并统一多条相同专名的译法；确认前不会改写译文。'))
        panel.consistency_repair_action = entry(
            tr('一致性回修…'), "swap", panel.consistencyRepairRequested,
            tr('逐段查看一致性回修建议；确认所选段落后才会改写译文。'))
        panel.concept_action = entry(tr('译名判断'), "tag", panel.conceptRequested)
        panel.triage_toggle = TriageModeRow()
        # clicked 只在用户操作时发出；刷新时同步勾选状态不会反过来写任务。
        panel.triage_toggle.toggled.connect(
            lambda checked: panel.triageToggleRequested.emit(bool(checked)))
        self._triage = QWidgetAction(self)
        self._triage.setDefaultWidget(panel.triage_toggle)
        self._separators = [QAction(self), QAction(self)]
        for separator in self._separators:
            separator.setSeparator(True)
        self._panel = panel
        self._batch = False
        self._header = self._place = None
        self._shown = True
        self.actions = [self.review_all_action, panel.batch_unify_action, panel.consistency_repair_action,
                        panel.concept_action, self._separators[0], self._triage,
                        self._separators[1]]
        self.set_batch(0)

    def install(self, header) -> None:
        self._place = header.insert_before_more(self._panel.review_all_button)
        self._header = header
        header.installEventFilter(self)
        menu = header.header_more_menu
        menu.insertActions(menu.actions()[0], self.actions)
        menu.setToolTipsVisible(True)
        menu.aboutToShow.connect(self.sync)
        self.set_shown(False)

    def eventFilter(self, watched, event) -> bool:  # noqa: N802 - Qt naming
        if watched is self._header and event.type() == QEvent.Type.Resize:
            QTimer.singleShot(0, self, self.sync)
        return super().eventFilter(watched, event)

    def set_batch(self, count: int) -> None:
        """两条以上能一次统一的译名才值得出现这一项。"""
        self._panel.batch_unify_action.setText(i18n.tr('批量统一译名（{v0}）', v0=count))
        self._batch = count >= 2
        self._panel.batch_unify_action.setVisible(self._batch and self._shown)

    def set_shown(self, shown: bool) -> None:
        self._shown = bool(shown)
        for action in self.actions:
            action.setVisible(self._shown)
        self._panel.batch_unify_action.setVisible(self._batch and self._shown)
        self.sync()

    def sync(self) -> None:
        # 队列是空的时候，页面中间已经有一个「审校全部段落」。
        # 顶栏放不下整句时它在「···」里，不缩成「审校全…」。
        wanted = self._shown and self._panel.empty_state.isHidden()
        button = self._panel.review_all_button
        button.setVisible(wanted)
        roomy = self._place is None or self._header.has_room(self._place)
        if self._place is not None:
            self._place.setVisible(wanted and roomy)
        self.review_all_action.setVisible(wanted and not roomy)
        self.review_all_action.setEnabled(button.isEnabled())


def build(panel) -> None:
    """把整页拼好，控件都挂在 ``panel`` 上。"""
    # Attach before filling: see tests/qt_layout_item_wrapper_test.py (SIGSEGV).
    outer = QVBoxLayout(panel)
    outer.setContentsMargins(0, 0, 0, 0)
    outer.setSpacing(0)
    panel.content = QWidget()
    outer.addWidget(panel.content, 1)
    split = QHBoxLayout(panel.content)
    split.setContentsMargins(0, 0, 0, 0)
    split.setSpacing(0)
    split.addWidget(_sidebar(panel))

    panel.workspace_area = QFrame()
    panel.workspace_area.setObjectName("qaWorkspace")
    split.addWidget(panel.workspace_area, 1)
    workspace = QVBoxLayout(panel.workspace_area)
    workspace.setContentsMargins(0, 0, 0, 0)
    workspace.setSpacing(0)
    reading = QHBoxLayout()
    workspace.addLayout(reading, 1)
    reading.setContentsMargins(0, 0, 0, 0)
    reading.setSpacing(0)

    # 内容多长都在这里滚（#766），底栏不跟着走，「确认」始终看得见。
    canvas = QWidget()
    canvas.setObjectName("qaReviewContent")
    margin = QHBoxLayout(canvas)
    margin.setContentsMargins(MARGIN, theme_module.SPACE["xl"] + theme_module.SPACE["md"],
                              theme_module.SPACE["xl"], 0)
    margin.setSpacing(0)
    margin.addWidget(_detail_column(panel), 1000)
    margin.addStretch(1)
    panel.content_scroll = QScrollArea()
    panel.content_scroll.setObjectName("qaReviewScroll")
    panel.content_scroll.setWidgetResizable(True)
    panel.content_scroll.setFrameShape(QFrame.Shape.NoFrame)
    panel.content_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    panel.content_scroll.viewport().setAutoFillBackground(False)
    panel.content_scroll.setWidget(canvas)
    reading.addWidget(panel.content_scroll, 2)
    # 原页：与翻译页同一个部件，收起后可用标题行里的「原页」再打开。
    panel.pdf = pdf_panel.PdfPanel()
    panel.pdf.setMinimumWidth(280)
    panel.pdf.closeRequested.connect(panel._close_source)
    panel.pdf.setVisible(False)
    reading.addWidget(panel.pdf, 1)

    # 门禁说明和「再点一次」的提示紧挨着按钮，不跟着正文滚走。
    panel.hint = QLabel("")
    panel.hint.setObjectName("reviewHint")
    panel.hint.setWordWrap(True)
    panel.footer_dock = FooterDock(panel.hint, _footer(panel), margin=MARGIN)
    workspace.addWidget(panel.footer_dock)

    panel.empty_state = style_module.EmptyState(icon="shield-check", page=True,
                                                action=i18n.tr('审校全部段落'))
    panel.empty_state.actionTriggered.connect(panel.reviewAllRequested.emit)
    panel.empty_state.setVisible(False)
    outer.addWidget(panel.empty_state, 1)
    panel.tools = ReviewTools(panel)
