"""项目页「风格指南」上方两组：已确认的风格规则与候选（#478）。

只做展示与交互；候选的读取、确认、忽略与规则删除都走
:mod:`folith.application.style_rule_ops`，扫描与写盘放在后台线程。
"""
from __future__ import annotations

import html
from typing import Any, Dict, List

from PySide6.QtCore import QEvent, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QPainter, QPainterPath, QTextOption
from PySide6.QtWidgets import (
    QApplication, QFrame, QGridLayout, QHBoxLayout, QLabel,
    QPlainTextEdit, QPushButton, QSizePolicy, QVBoxLayout,
    QWidget,
)

from folith.application import style_rule_ops
from folith.project_style import STYLE_GUIDE_LABELS
from folith.textual import text_direction
from . import i18n, prompts, style as style_module, theme as theme_module
from .workers import TaskRunner

ACTOR = "user"
MAX_VISIBLE_RULES = 12
NEW_RULE = "new"


def _scan_task(job_id: str):
    """后台扫描：只读一个任务的改动，找出尚未确认或忽略的候选。"""
    return style_rule_ops.candidate_rows(job_id)


def _clear_layout(layout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.hide()
            widget.setParent(None)
            widget.deleteLater()
        elif item.layout() is not None:
            _clear_layout(item.layout())


def _elide(text: str = "", role: str = "meta",
           parent: QWidget | None = None) -> QLabel:
    label = style_module.ElideLabel(str(text or ""), parent=parent)
    style_module.set_text_role(label, role)
    return label


def _apply_content_direction(label: QLabel, text: str, *, rtl: bool | None = None) -> None:
    """译文内容按自身文字方向排（RTL 靠右，LTR 靠左），不随界面语言翻转。"""
    if rtl is None:
        rtl = text_direction(text) == "rtl"
    if rtl:
        label.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        label.setAlignment(Qt.AlignmentFlag.AlignRight
                           | Qt.AlignmentFlag.AlignAbsolute
                           | Qt.AlignmentFlag.AlignVCenter)
    else:
        label.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        label.setAlignment(Qt.AlignmentFlag.AlignLeft
                           | Qt.AlignmentFlag.AlignAbsolute
                           | Qt.AlignmentFlag.AlignVCenter)


def _highlight(base: str, token: str, markup: str) -> str:
    if not token:
        return html.escape(base)
    pos = base.find(token)
    if pos < 0:
        return html.escape(base)
    return (html.escape(base[:pos]) + markup
            + html.escape(base[pos + len(token):]))


def _theme_text_colors() -> tuple[str, str]:
    """译文里的旧词用次要文字色、新词用正文色（跟随浅色/深色主题 token）。"""
    return (
        style_module.html_color("text-secondary", over="bg-page"),
        style_module.html_color("text-primary", over="bg-page"),
    )


def _old_word_markup(text: str, secondary: str) -> str:
    esc = html.escape(text)
    return (f'<span style="color: {secondary}; text-decoration: line-through;">'
            f"<s>{esc}</s></span>")


def _new_word_markup(text: str, primary: str) -> str:
    esc = html.escape(text)
    return f'<b><span style="color: {primary};">{esc}</span></b>'


def _preview_markup(preview: dict) -> str:
    before = str(preview.get("before") or "")
    after = str(preview.get("after") or "")
    current = str(preview.get("target") or "")
    old = str(preview.get("old_target") or "")
    secondary, primary = _theme_text_colors()
    esc = html.escape
    old_markup = _old_word_markup(before, secondary)
    new_markup = _new_word_markup(after, primary)
    if before and after:
        pair = old_markup + new_markup
        if after in current:
            return _highlight(current, after, pair)
        if before in old:
            return _highlight(old, before, pair)
        return esc(current or old)
    if before and not after:
        if before in old:
            return _highlight(old, before, old_markup)
        if before in current:
            return _highlight(current, before, old_markup)
        return esc(old or current)
    if after and not before:
        if after in current:
            return _highlight(current, after, new_markup)
        if after in old:
            return _highlight(old, after, new_markup)
        return esc(current or old)
    return esc(current or old)


def _preview_plain(preview: dict) -> str:
    return str(preview.get("target") or preview.get("old_target") or "")


def _preview_accessibility(preview: dict, candidate) -> str:
    """读屏/悬停提示：用文字说明改前和改后，不只依赖颜色或删除线。"""
    old_sentence = str(preview.get("old_target") or preview.get("target") or "")
    new_sentence = str(preview.get("target") or preview.get("old_target") or "")
    before = str(preview.get("before") or getattr(candidate, "before", "") or "")
    after = str(preview.get("after") or getattr(candidate, "after", "") or "")
    summary = i18n.tr('改前：{v0}；改后：{v1}', v0=old_sentence, v1=new_sentence)
    if not before and not after:
        return summary
    return summary + ' · ' + i18n.tr(
        '旧词：{v0}；新词：{v1}',
        v0=before or i18n.tr('新增'), v1=after or i18n.tr('删去'))


def _number_labels() -> Dict[str, str]:
    return {
        "arabic": i18n.tr('阿拉伯数字'),
        "chinese": i18n.tr('汉字'),
        "grouped": i18n.tr('带千分位'),
        "ungrouped": i18n.tr('不带千分位'),
    }


def _candidate_heading(candidate) -> tuple[str, str, str]:
    """返回 ``(改前文字, 改后文字, 富文本)``。"""
    kind = str(getattr(candidate, "kind", "") or "")
    before = str(getattr(candidate, "before", "") or "")
    after = str(getattr(candidate, "after", "") or "")
    if kind == "number":
        labels = _number_labels()
        before = labels.get(before, before)
        after = labels.get(after, after)
    before_text = before or i18n.tr('新增')
    after_text = after or i18n.tr('删去')
    secondary, primary = _theme_text_colors()
    markup = (f"{_old_word_markup(before_text, secondary)} &rarr; "
              f"{_new_word_markup(after_text, primary)}")
    return before_text, after_text, markup


def _suggested_rule(candidate) -> str:
    kind = str(getattr(candidate, "kind", "") or "")
    before = str(getattr(candidate, "before", "") or "")
    after = str(getattr(candidate, "after", "") or "")
    if kind == "number":
        key = (before, after)
        return {
            ("arabic", "chinese"): i18n.tr('数字写汉字'),
            ("chinese", "arabic"): i18n.tr('数字写阿拉伯数字'),
            ("grouped", "ungrouped"): i18n.tr('数字不加千分位'),
            ("ungrouped", "grouped"): i18n.tr('数字加千分位'),
        }.get(key, i18n.tr('统一数字写法'))
    if kind == "punctuation":
        if before and after:
            return i18n.tr('标点用「{v0}」，不用「{v1}」', v0=after, v1=before)
        if before:
            return i18n.tr('不用「{v0}」', v0=before)
        return i18n.tr('在需要处补上「{v0}」', v0=after)
    if before and after:
        return i18n.tr('写「{v0}」，不写「{v1}」', v0=after, v1=before)
    if before:
        return i18n.tr('不用「{v0}」', v0=before)
    return i18n.tr('在需要处补上「{v0}」', v0=after)


class _BudgetBar(QWidget):
    """规则 + 风格指南占用的提示词字符条（规则先占，指南填剩余）。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(4)
        self.setFixedWidth(110)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._rules = 0
        self._guide = 0
        self._used = 0
        self._limit = 1200
        self._over = False
        self.setAccessibleName(i18n.tr('已用 {v0} / {v1} 字符', v0=0, v1=1200))

    def set_values(self, *, rules_chars: int, guide_chars: int, used: int,
                   limit: int, over: bool) -> None:
        self._rules, self._guide = max(0, int(rules_chars)), max(0, int(guide_chars))
        self._used, self._limit, self._over = max(0, int(used)), max(1, int(limit)), bool(over)
        self.setAccessibleName(i18n.tr('已用 {v0} / {v1} 字符',
                                       v0=f"{self._used:,}", v1=f"{self._limit:,}"))
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt 命名
        tokens = theme_module.tokens(style_module.current_theme())
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect())
        radius = rect.height() / 2.0
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(theme_module.qcolor(tokens["bg-surface-sunken"]))
        painter.drawRoundedRect(rect, radius, radius)
        total = self._rules + self._guide + (1 if self._rules and self._guide else 0)
        used = min(self._used, self._limit)
        if used > 0 and self._limit > 0:
            full_width = rect.width() * (used / float(self._limit))
            path = QPainterPath()
            path.addRoundedRect(rect, radius, radius)
            painter.setClipPath(path)
            if self._over:
                painter.setBrush(theme_module.qcolor(tokens["warning"]))
                painter.drawRect(QRectF(rect.left(), rect.top(), full_width, rect.height()))
            else:
                rules_width = full_width if total <= 0 else full_width * (self._rules / float(total))
                painter.setBrush(theme_module.qcolor(tokens["accent"]))
                painter.drawRect(QRectF(rect.left(), rect.top(), rules_width, rect.height()))
                guide_width = max(0.0, full_width - rules_width)
                if guide_width > 0:
                    colour = theme_module.qcolor(tokens["accent"])
                    colour.setAlphaF(0.45)
                    painter.setBrush(colour)
                    painter.drawRect(QRectF(rect.left() + rules_width, rect.top(),
                                            guide_width, rect.height()))
        painter.end()


class StyleRuleRow(QWidget):
    """一条规则占一行：勾选即启用，右边是来源；悬停出现「改写」「看出处」「删除」。

    风格指南的一栏也是一行（``rule["guide_field"]``），不能从这里删除，改写时去编辑那一栏。
    """

    def __init__(self, rule: dict, source_name: str, *, on_toggle, on_edit,
                 on_source, on_delete, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.rule = dict(rule or {})
        self.setObjectName("styleRuleRow")
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        text, enabled = str(self.rule.get("rule") or ""), not self.rule.get("disabled")
        guide = bool(self.rule.get("guide_field"))
        row = QHBoxLayout(self)
        row.setContentsMargins(2, 5, 2, 6)
        row.setSpacing(12)
        self.check = style_module.CheckBox("")
        self.check.setChecked(enabled)
        self.check.setAccessibleName(text)
        self.check.toggled.connect(lambda on: on_toggle(self.rule, on))
        row.addWidget(self.check, 0, Qt.AlignmentFlag.AlignVCenter)
        self.rule_label = QLabel(text)
        self.rule_label.setWordWrap(True)
        self.rule_label.setTextFormat(Qt.TextFormat.PlainText)
        self.rule_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.rule_label.setMinimumWidth(0)
        style_module.set_text_role(self.rule_label, "body" if enabled else "meta")
        _apply_content_direction(self.rule_label, text)
        row.addWidget(self.rule_label, 1, Qt.AlignmentFlag.AlignVCenter)

        self.actions = QWidget(self)
        self.actions.setObjectName("transparent")
        actions = QHBoxLayout(self.actions)
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(2)
        segments = [item for item in (self.rule.get("source_segments") or []) if isinstance(item, dict)]
        self.edit_button = style_module.icon_button("edit", i18n.tr('改写'))
        self.source_button = style_module.icon_button("external-link", i18n.tr('看出处'))
        self.delete_button = style_module.icon_button("trash", i18n.tr('删除'))
        self._buttons = (self.edit_button, self.source_button, self.delete_button)
        for button, shown in zip(self._buttons, (True, bool(self.rule.get("source_job_id")) and bool(segments),
                                                 not guide)):
            button.setAccessibleName(button.toolTip())
            button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            button.installEventFilter(self)
            actions.addWidget(button)
            button.setVisible(shown)
        row.addWidget(self.actions, 0, Qt.AlignmentFlag.AlignVCenter)

        confirmed = bool(self.rule.get("candidate_key") or self.rule.get("source_job_id"))
        self.source_label = QLabel(
            i18n.tr('已停用') if not enabled else i18n.tr('风格指南') if guide
            else i18n.tr('修改中确认') if confirmed else i18n.tr('手写'))
        style_module.set_text_role(self.source_label, "meta")
        self.source_label.setMinimumWidth(84)
        name = str(source_name or self.rule.get("source_job_name") or "")
        if name:
            self.source_label.setToolTip(
                i18n.tr('《{v0}》 · {v1} 段', v0=name, v1=len(segments)) if segments else i18n.tr('《{v0}》', v0=name))
        row.addWidget(self.source_label, 0, Qt.AlignmentFlag.AlignVCenter)

        from PySide6.QtWidgets import QGraphicsOpacityEffect

        self._actions_effect = QGraphicsOpacityEffect(self.actions)
        self._actions_effect.setOpacity(0.0)
        self.actions.setGraphicsEffect(self._actions_effect)
        self._hovered = False
        self.edit_button.clicked.connect(lambda _checked=False: on_edit(self.rule))
        self.source_button.clicked.connect(
            lambda _checked=False: on_source(self.rule, self.source_button))
        self.delete_button.clicked.connect(
            lambda _checked=False: on_delete(self.rule))

    def set_busy(self, busy: bool) -> None:
        for widget in (self.check, self.edit_button, self.delete_button):
            widget.setEnabled(not busy)

    def _sync_actions(self) -> None:
        self._actions_effect.setOpacity(
            1.0 if self._hovered or QApplication.focusWidget() in self._buttons else 0.0)

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().paintEvent(event)
        tokens = theme_module.tokens(style_module.current_theme())
        painter = QPainter(self)
        painter.setPen(theme_module.qcolor(tokens["border-hairline"]))
        painter.drawLine(0, self.height() - 1, self.width(), self.height() - 1)
        painter.end()

    def enterEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self._hovered = True
        self._sync_actions()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self._hovered = False
        self._sync_actions()
        super().leaveEvent(event)

    def eventFilter(self, watched, event) -> bool:  # noqa: N802 - Qt 命名
        if event.type() in (QEvent.Type.FocusIn, QEvent.Type.FocusOut):
            self._sync_actions()
        return super().eventFilter(watched, event)


class RuleEditor(QWidget):
    """新写或改写一条规则，就在列表里编辑。"""

    saved = Signal(str)
    cancelled = Signal()

    def __init__(self, text: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("transparent")
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 8, 0, 10)
        box.setSpacing(6)
        row = QHBoxLayout()
        box.addLayout(row)
        row.setSpacing(8)
        self.edit = _RuleTextEdit(text)
        self.edit.setPlaceholderText(i18n.tr('写一条规则，例如：长辈称“您”，平辈称“你”'))
        self.edit.setAccessibleName(i18n.tr('规则措辞'))
        row.addWidget(self.edit, 1)
        self.cancel_button = QPushButton(i18n.tr('取消'))
        self.save_button = QPushButton(i18n.tr('保存'))
        for button, kind in ((self.cancel_button, "secondary"), (self.save_button, "primary")):
            style_module.set_button(button, kind, small=True)
            row.addWidget(button, 0, Qt.AlignmentFlag.AlignTop)
        self.error_label = QLabel("")
        self.error_label.setObjectName("statusWarn")
        self.error_label.setWordWrap(True)
        box.addWidget(self.error_label)
        self.error_label.setVisible(False)
        self.cancel_button.clicked.connect(self.cancelled)
        self.save_button.clicked.connect(lambda: self.saved.emit(self.edit.text().strip()))
        self.edit.textChanged.connect(self._sync)
        self._sync()

    def _sync(self) -> None:
        self.save_button.setEnabled(bool(self.edit.text().strip()))

    def show_error(self, message: str) -> None:
        self.error_label.setText(message)
        self.error_label.setVisible(bool(message))


class _RuleTextEdit(QPlainTextEdit):
    """随内容增高的规则输入框：长措辞整段换行，超过上限再滚动。"""

    MIN_HEIGHT = 30
    MAX_HEIGHT = 132
    heightChanged = Signal()

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("styleRuleInput")
        self.setTabChangesFocus(True)
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setMinimumWidth(0)
        self.setFixedHeight(self.MIN_HEIGHT)
        self.document().documentLayout().documentSizeChanged.connect(self._fit_height)
        self.textChanged.connect(self._fit_height)
        self.setPlainText(str(text or ""))

    def _fit_height(self, *_args) -> None:
        document = self.document()
        layout = document.documentLayout()
        content = 0.0
        block = document.begin()
        while block.isValid():
            content += layout.blockBoundingRect(block).height()
            block = block.next()
        height = int(content) + 12
        clamped = max(self.MIN_HEIGHT, min(self.MAX_HEIGHT, height))
        self.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
            if height > self.MAX_HEIGHT else Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        if self.height() != clamped:
            self.setFixedHeight(clamped)
            self.updateGeometry()
            self.heightChanged.emit()

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().resizeEvent(event)
        self._fit_height()
        QTimer.singleShot(0, self, self._fit_height)

    def setPlainText(self, text: str) -> None:  # noqa: N802 - Qt 命名
        super().setPlainText(text)
        self._fit_height()

    def text(self) -> str:
        return self.toPlainText()


class StyleCandidateCard(QFrame):
    """一条风格规则候选：改法、例句、可改的规则措辞、确认/忽略与预算提示。"""

    confirmRequested = Signal(str)
    ignoreRequested = Signal(str)

    def __init__(self, entry: dict, *, rtl: bool = False,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.key = str(entry.get("key") or "")
        self.candidate = entry.get("candidate")
        self.previews = list(entry.get("previews") or [])
        self.rtl = bool(rtl)
        self._fit = {"ok": False, "reason": "empty"}
        self._operation_error = ""
        self._busy = False
        self._theme_refreshing = False
        self._syncing_height = False
        self.example_labels: List[QLabel] = []
        self.setObjectName("styleCandidateCard")
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 10, 0, 12)
        box.setSpacing(5)

        header = QHBoxLayout()
        box.addLayout(header)
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(8)
        before_text, after_text, markup = _candidate_heading(self.candidate)
        self._heading_before = before_text
        self._heading_after = after_text
        self.heading = QLabel(markup)
        self.heading.setTextFormat(Qt.TextFormat.RichText)
        self.heading.setWordWrap(True)
        self.heading.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.heading.setMinimumWidth(0)
        heading_tip = i18n.tr('改前：{v0}；改后：{v1}',
                              v0=before_text, v1=after_text)
        self.heading.setToolTip(heading_tip)
        self.heading.setAccessibleName(heading_tip)
        _apply_content_direction(self.heading, f"{before_text}{after_text}",
                                 rtl=self.rtl)
        header.addWidget(self.heading, 1)
        support = len(getattr(self.candidate, "segments", ()) or ())
        counter = len(getattr(self.candidate, "counter_segments", ()) or ())
        self.meta = QLabel(
            i18n.tr('{v0} 段这样改 · {v1} 段没改', v0=support, v1=counter)
            if counter else i18n.tr('{v0} 段这样改 · 没有例外', v0=support))
        style_module.set_text_role(self.meta, "meta")
        self.meta.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        header.addWidget(self.meta, 0, Qt.AlignmentFlag.AlignTop)

        for preview in self.previews:
            example_row = QHBoxLayout()
            box.addLayout(example_row)
            example_row.setContentsMargins(0, 0, 0, 0)
            example_row.setSpacing(8)
            number = QLabel(str(int(preview.get("index", 0)) + 1))
            style_module.set_text_role(number, "time")
            number.setFixedWidth(24)
            number.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
            example_row.addWidget(number, 0, Qt.AlignmentFlag.AlignTop)
            label = QLabel(_preview_markup(preview))
            label.setTextFormat(Qt.TextFormat.RichText)
            label.setWordWrap(False)
            label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            label.setMinimumWidth(0)
            label.setFixedHeight(max(20, label.fontMetrics().height() + 4))
            accessible = _preview_accessibility(preview, self.candidate)
            label.setToolTip(accessible)
            label.setAccessibleName(accessible)
            _apply_content_direction(label, _preview_plain(preview), rtl=self.rtl)
            example_row.addWidget(label, 1)
            self.example_labels.append(label)

        row = QHBoxLayout()
        box.addLayout(row)
        row.setContentsMargins(0, 2, 0, 0)
        row.setSpacing(6)
        self.edit = _RuleTextEdit(_suggested_rule(self.candidate), self)
        self.edit.setAccessibleName(i18n.tr('规则措辞'))
        self.edit.setPlaceholderText(i18n.tr('写一条规则…'))
        self.edit.setLayoutDirection(
            Qt.LayoutDirection.RightToLeft if self.rtl else Qt.LayoutDirection.LeftToRight)
        row.addWidget(self.edit, 1)
        self.confirm_button = QPushButton(i18n.tr('确认'))
        self.confirm_button.setAccessibleName(i18n.tr('确认'))
        style_module.set_button(self.confirm_button, "secondary", small=True)
        self.ignore_button = QPushButton(i18n.tr('忽略'))
        self.ignore_button.setAccessibleName(i18n.tr('忽略'))
        style_module.set_button(self.ignore_button, "quiet", small=True)
        for button in (self.confirm_button, self.ignore_button):
            button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        row.addWidget(self.confirm_button, 0, Qt.AlignmentFlag.AlignTop)
        row.addWidget(self.ignore_button, 0, Qt.AlignmentFlag.AlignTop)

        self.error_label = QLabel("")
        self.error_label.setObjectName("statusWarn")
        self.error_label.setWordWrap(True)
        self.error_label.setVisible(False)
        box.addWidget(self.error_label)

        self.edit.textChanged.connect(self._on_text_changed)
        self.edit.heightChanged.connect(self._fit_height)
        self.confirm_button.clicked.connect(
            lambda _checked=False: self.confirmRequested.emit(self.key))
        self.ignore_button.clicked.connect(
            lambda _checked=False: self.ignoreRequested.emit(self.key))
        QTimer.singleShot(0, self, self._fit_height)

    def changeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().changeEvent(event)
        if (event.type() in (QEvent.Type.StyleChange, QEvent.Type.PaletteChange)
                and hasattr(self, "heading") and not self._theme_refreshing):
            self._theme_refreshing = True
            try:
                self._refresh_theme_colors()
            finally:
                self._theme_refreshing = False

    def _refresh_theme_colors(self) -> None:
        _, _, heading_markup = _candidate_heading(self.candidate)
        self.heading.setText(heading_markup)
        for preview, label in zip(self.previews, self.example_labels):
            label.setText(_preview_markup(preview))

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().paintEvent(event)
        tokens = theme_module.tokens(style_module.current_theme())
        painter = QPainter(self)
        painter.setPen(theme_module.qcolor(tokens["border-hairline"]))
        painter.drawLine(0, self.height() - 1, self.width(), self.height() - 1)
        painter.end()

    def _fit_height(self) -> None:
        if self._syncing_height:
            return
        self._syncing_height = True
        try:
            self.edit._fit_height()
            layout = self.layout()
            if layout is not None:
                layout.invalidate()
                layout.activate()
                hint = layout.sizeHint().height()
                if self.minimumHeight() != hint:
                    self.setMinimumHeight(hint)
                self.updateGeometry()
                parent = self.parentWidget()
                if parent is not None and parent.layout() is not None:
                    parent.layout().invalidate()
                    parent.layout().activate()
        finally:
            self._syncing_height = False

    def text(self) -> str:
        return self.edit.toPlainText()

    def _on_text_changed(self) -> None:
        self._operation_error = ""
        self._show_error()
        self._fit_height()

    def set_fit(self, info: dict) -> None:
        self._fit = dict(info or {"ok": False, "reason": "empty"})
        self.confirm_button.setEnabled(bool(self._fit.get("ok")) and not self._busy)
        self._show_error()

    def set_busy(self, busy: bool) -> None:
        self._busy = bool(busy)
        self.confirm_button.setEnabled(bool(self._fit.get("ok")) and not self._busy)
        self.ignore_button.setEnabled(not self._busy)

    def set_operation_error(self, message: str) -> None:
        self._operation_error = str(message or "").strip()
        self._show_error()

    def _fit_message(self) -> str:
        reason = str(self._fit.get("reason") or "")
        if reason == "budget":
            return i18n.tr('放不下：这条 {v0} 个字符，只剩 {v1} 个。改短，或删一条规则。',
                           v0=int(self._fit.get("rule_chars") or 0),
                           v1=int(self._fit.get("remaining") or 0))
        if reason == "rule_limit":
            return i18n.tr(
                '项目风格规则已经放满（提示词里最多 {v0} 条），这条没有保存。请先删掉不用的规则。',
                v0=int(self._fit.get("rule_limit") or 0))
        if reason == "direction":
            return i18n.tr(
                '这个任务的语言方向与项目不一致（或尚未确定目标语言），'
                '这条风格规则没有保存；请核对项目与任务的语言方向。')
        if reason == "empty":
            return i18n.tr('风格规则不能为空。')
        return str(self._fit.get("message") or "")

    def _show_error(self) -> None:
        message = self._operation_error or self._fit_message()
        self.error_label.setText(message)
        self.error_label.setVisible(bool(message))


class StyleRulesPanel(QWidget):
    """已确认规则与候选两组。只读数据由项目详情传入，扫描与写入在后台。"""

    sourceRequested = Signal(str, int)
    changed = Signal(str)
    guideFieldRequested = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("transparent")
        self._guide_disabled: set[str] = set()
        self._filter = ""
        self._editing = ""               # 正在改写的规则编号；新写的一条是 NEW_RULE
        self.editor: RuleEditor | None = None
        self._runner = TaskRunner(self, max_threads=2)
        self._project_id = ""
        self._project_direction: Dict[str, str] = {}
        self._style_rules: List[dict] = []
        self._style_guide: Dict[str, Any] = {}
        self._tasks: List[dict] = []
        self._tasks_by_id: Dict[str, dict] = {}
        self._selected_job_id = ""
        self._generation = 0
        self._candidates: List[dict] = []
        self._candidate_drafts: Dict[str, str] = {}
        self._candidates_loaded = False
        self._scanning = False
        self._scan_error = ""
        self._hidden_keys: set[str] = set()
        self._rules_expanded = False
        self._write_busy = False
        self.rule_rows: List[StyleRuleRow] = []
        self.candidate_cards: Dict[str, StyleCandidateCard] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 6)
        root.setSpacing(8)

        self.rules_header = QHBoxLayout()
        root.addLayout(self.rules_header)
        self.rules_header.setContentsMargins(0, 0, 0, 0)
        self.rules_header.setSpacing(8)
        self.priority_label = QLabel(i18n.tr('原意和锁定术语优先，其次是自定规则，最后是学到的文风。'))
        self.priority_label.setWordWrap(True)
        style_module.set_text_role(self.priority_label, "meta")
        self.rules_header.addWidget(self.priority_label, 1)
        self.budget_bar = _BudgetBar(self)
        self.budget_label = QLabel("")
        style_module.set_text_role(self.budget_label, "meta")
        self.rules_header.addWidget(self.budget_bar, 0, Qt.AlignmentFlag.AlignVCenter)
        self.rules_header.addWidget(self.budget_label, 0, Qt.AlignmentFlag.AlignVCenter)

        self.budget_warning = style_module.NoticeStrip("", tone="warn", parent=self)
        root.addWidget(self.budget_warning)

        self.rules_host = QWidget(self)
        self.rules_host.setObjectName("transparent")
        self.rules_layout = QVBoxLayout(self.rules_host)
        self.rules_layout.setContentsMargins(0, 0, 0, 0)
        self.rules_layout.setSpacing(0)
        root.addWidget(self.rules_host)

        self.candidates_header = QHBoxLayout()
        root.addLayout(self.candidates_header)
        self.candidates_header.setContentsMargins(0, 10, 0, 0)
        self.candidates_header.setSpacing(8)
        self.candidates_title = QLabel(i18n.tr('候选'))
        style_module.set_text_role(self.candidates_title, "section")
        self.candidates_summary = QLabel("")
        style_module.set_text_role(self.candidates_summary, "meta")
        self.candidates_header.addWidget(self.candidates_title)
        self.candidates_header.addWidget(self.candidates_summary)
        self.candidates_header.addStretch(1)
        self.book_label = QLabel(i18n.tr('来自'))
        style_module.set_text_role(self.book_label, "meta")
        self.book_combo = style_module.ComboBox(self)
        self.book_combo.setAccessibleName(i18n.tr('选择书'))
        self.book_combo.setMinimumWidth(140)
        self.book_combo.setMaximumWidth(240)
        self.book_combo.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.book_combo.setSizeAdjustPolicy(
            self.book_combo.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.book_combo.setMinimumContentsLength(10)
        self.book_combo.currentIndexChanged.connect(self._on_book_changed)
        self.candidates_header.addWidget(self.book_label)
        self.candidates_header.addWidget(self.book_combo)

        self.candidates_host = QWidget(self)
        self.candidates_host.setObjectName("transparent")
        self.candidates_layout = QVBoxLayout(self.candidates_host)
        self.candidates_layout.setContentsMargins(0, 0, 0, 0)
        self.candidates_layout.setSpacing(0)
        root.addWidget(self.candidates_host)

        self._render_budget()
        self._render_rules()
        self._render_candidates()

    # ---------------- 状态 ----------------
    def project_id(self) -> str:
        return self._project_id

    def selected_job_id(self) -> str:
        return self._selected_job_id

    def clear_project(self) -> None:
        self._generation += 1
        self._project_id = ""
        self._project_direction = {}
        self._style_rules = []
        self._style_guide = {}
        self._guide_disabled = set()
        self._editing, self.editor = "", None
        self._tasks = []
        self._tasks_by_id = {}
        self._selected_job_id = ""
        self._candidates = []
        self._candidate_drafts = {}
        self._candidates_loaded = False
        self._scanning = False
        self._scan_error = ""
        self._hidden_keys = set()
        self._rules_expanded = False
        self.book_combo.blockSignals(True)
        self.book_combo.clear()
        self.book_combo.blockSignals(False)
        self.book_label.setVisible(False)
        self.book_combo.setVisible(False)
        self._render_budget()
        self._render_rules()
        self._render_candidates()

    def set_style_guide(self, guide: Any) -> None:
        self._style_guide = dict(guide or {})
        self._render_budget()
        self._render_rules()
        self._refresh_fits()

    def has_unsaved_changes(self) -> bool:
        """候选措辞框里还有没确认/没保存的用户改动。"""
        return bool(self._candidate_drafts) or self._edit_changed()

    def discard_unsaved_changes(self) -> None:
        self._stop_editing()
        if not self._candidate_drafts:
            return
        self._candidate_drafts = {}
        self._render_candidates()

    def set_project_state(self, project_id: str, detail: dict) -> None:
        """应用项目详情（项目详情本身在后台读取，这里不再读盘）。"""
        project_id = str(project_id or "")
        detail = detail or {}
        same_project = project_id == self._project_id
        old_selected = self._selected_job_id
        if not same_project:
            self._generation += 1
            self._project_id = project_id
            self._hidden_keys = set()
            self._rules_expanded = False
            self._editing, self.editor = "", None
            self._candidates = []
            self._candidates_loaded = False
            self._scanning = False
            self._scan_error = ""
            self._selected_job_id = ""
        project = detail.get("project") or {}
        self._project_direction = {
            "source_lang": str(project.get("source_lang") or ""),
            "target_lang": str(project.get("target_lang") or ""),
        }
        self._style_rules = [dict(rule) for rule in (detail.get("style_rules") or [])
                             if isinstance(rule, dict)]
        self._style_guide = dict(detail.get("style_guide") or {})
        self._guide_disabled = set(detail.get("style_guide_disabled") or [])
        raw_tasks = [task for task in (detail.get("tasks") or []) if isinstance(task, dict)]
        ordered = sorted(
            enumerate(raw_tasks),
            key=lambda item: (str(item[1].get("updated_at") or ""), -item[0]),
            reverse=True,
        )
        self._tasks = [task for _index, task in ordered]
        self._tasks_by_id = {str(task.get("job_id") or ""): task for task in self._tasks}
        task_ids = [str(task.get("job_id") or "") for task in self._tasks if task.get("job_id")]
        if same_project and old_selected in task_ids:
            selected = old_selected
        else:
            selected = task_ids[0] if task_ids else ""
        self._selected_job_id = selected
        self._populate_books()
        self._render_budget()
        self._render_rules()
        if not selected:
            self._generation += 1
            self._candidates = []
            self._candidates_loaded = False
            self._scanning = False
            self._scan_error = ""
            self._render_candidates()
            return
        switched = (not same_project) or (selected != old_selected)
        if switched or (not self._candidates_loaded and not self._scanning):
            self._start_scan(selected, clear=switched)
        else:
            self._render_candidates()
            self._refresh_fits()

    def _populate_books(self) -> None:
        self.book_combo.blockSignals(True)
        self.book_combo.clear()
        for task in self._tasks:
            job_id = str(task.get("job_id") or "")
            name = str(task.get("name") or job_id)
            self.book_combo.addItem(name, job_id)
            self.book_combo.setItemData(self.book_combo.count() - 1, name,
                                        Qt.ItemDataRole.ToolTipRole)
        if self._selected_job_id:
            index = self.book_combo.findData(self._selected_job_id)
            if index >= 0:
                self.book_combo.setCurrentIndex(index)
        self.book_combo.blockSignals(False)
        visible = bool(self._tasks)
        self.book_label.setVisible(visible)
        self.book_combo.setVisible(visible)
        if self._selected_job_id:
            task = self._tasks_by_id.get(self._selected_job_id) or {}
            self.book_combo.setToolTip(str(task.get("name") or ""))

    def _on_book_changed(self, index: int) -> None:
        job_id = str(self.book_combo.itemData(index) or "")
        if not job_id:
            return
        task = self._tasks_by_id.get(job_id) or {}
        self.book_combo.setToolTip(str(task.get("name") or ""))
        if job_id == self._selected_job_id and self._candidates_loaded:
            return
        self._selected_job_id = job_id
        self._start_scan(job_id, clear=True)

    def _start_scan(self, job_id: str, *, clear: bool) -> None:
        self._generation += 1
        generation = self._generation
        self._scanning = True
        self._scan_error = ""
        self._candidates_loaded = False
        if clear:
            self._candidates = []
            self._candidate_drafts = {}
        self.candidate_cards = {}
        self._render_candidates()
        self._runner.submit(
            _scan_task, job_id,
            on_done=lambda rows, g=generation, j=job_id: self._scan_done(g, j, rows, ""),
            on_error=lambda message, _detail, g=generation, j=job_id: self._scan_done(
                g, j, None, message),
            label="style-candidates",
        )

    def _scan_done(self, generation: int, job_id: str, rows, error: str) -> None:
        if generation != self._generation or job_id != self._selected_job_id:
            return
        self._scanning = False
        if error:
            self._scan_error = str(error)
            self._candidates = []
            self._candidates_loaded = False
        else:
            self._scan_error = ""
            self._candidates = [row for row in (rows or [])
                                if str(row.get("key") or "") not in self._hidden_keys]
            self._candidates_loaded = True
        self._render_candidates()

    # ---------------- 渲染 ----------------
    def _render_budget(self) -> None:
        budget = style_rule_ops.style_budget(
            style_rules=self._style_rules, style_guide=self._style_guide,
            style_guide_disabled=self._guide_disabled)
        self.budget_bar.set_values(
            rules_chars=budget["rules_chars"], guide_chars=budget["guide_chars"],
            used=budget["used"], limit=budget["limit"], over=budget["over"])
        self.budget_label.setText(i18n.tr(
            '已用 {v0} / {v1} 字符', v0=f"{budget['used']:,}",
            v1=f"{budget['limit']:,}"))
        self.budget_label.setObjectName("statusWarn" if budget["over"] else "")
        style_module.repolish(self.budget_label)
        crowded = bool(budget["guide_crowded_out"])
        self.budget_warning.set_text(
            i18n.tr('规则先占位置，风格指南已经放不下，新任务不会带上它。'
                    '停用几条规则就能腾出位置。') if crowded else "")

    def _guide_rows(self) -> List[dict]:
        """风格指南里填了的每一栏算一行。"""
        rows = []
        for field, label in STYLE_GUIDE_LABELS.items():
            value = self._style_guide.get(field)
            text = i18n.tr('、').join(value) if isinstance(value, list) else " ".join(str(value or "").split())
            if text:
                shown = text if len(text) <= 160 else text[:160] + "…"
                rows.append({"rule": i18n.tr_dynamic(label) + i18n.tr('：') + shown,
                             "guide_field": field, "disabled": field in self._guide_disabled})
        return rows

    def set_filter(self, text: str) -> None:
        self._filter = str(text or "").strip().casefold()
        self._render_rules()

    def _render_rules(self) -> None:
        draft = self.editor.edit.text() if self.editor is not None else None
        typing = self.editor is not None and self.editor.edit.hasFocus()
        focused = next((self._row_key(row.rule) for row in self.rule_rows if row.check.hasFocus()), "")
        self._clear_host(self.rules_layout)
        self.rule_rows, self.editor = [], None
        rules = [rule for rule in [*self._style_rules, *self._guide_rows()]
                 if self._filter in str(rule.get("rule") or "").casefold()]
        holder = QWidget(self.rules_host)
        holder.setObjectName("transparent")
        holder.setMinimumWidth(0)
        box = QVBoxLayout(holder)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)
        if self._editing == NEW_RULE:
            self._add_editor(box, "" if draft is None else draft)
        visible = rules if self._rules_expanded else rules[:MAX_VISIBLE_RULES]
        for rule in visible:
            if self._editing and self._editing == str(rule.get("rule_id") or ""):
                self._add_editor(box, str(rule["rule"]) if draft is None else draft)
                continue
            task = self._tasks_by_id.get(str(rule.get("source_job_id") or "")) or {}
            name = str(task.get("name") or rule.get("source_job_name") or "")
            row = StyleRuleRow(rule, name, on_toggle=self._toggle_rule, on_edit=self._edit_rule,
                               on_source=self._show_rule_source, on_delete=self._delete_rule, parent=holder)
            box.addWidget(row)
            self.rule_rows.append(row)
        if not rules and not self._editing:
            empty = QLabel(i18n.tr('没有符合条件的规则。') if self._filter
                           else i18n.tr('还没有规则。可以自己写，也可以导入风格指南。'))
            empty.setWordWrap(True)
            style_module.set_text_role(empty, "body")
            box.addWidget(empty)
        remaining = len(rules) - len(visible)
        if remaining > 0 or (self._rules_expanded and len(rules) > MAX_VISIBLE_RULES):
            self._expand_button = QPushButton(
                i18n.tr('显示其余 {v0} 条', v0=remaining) if remaining > 0 else i18n.tr('收起'))
            style_module.set_button(self._expand_button, "plain", small=True)
            style_module.set_button_icon(self._expand_button, "chevron-down" if remaining > 0 else "chevron-up", 13)
            self._expand_button.clicked.connect(self._toggle_rules)
            box.addWidget(self._expand_button, 0, Qt.AlignmentFlag.AlignLeft)
        self.rules_layout.addWidget(holder)
        self._sync_write_busy()
        if typing and self.editor is not None:
            self.editor.edit.setFocus()
        for row in self.rule_rows:            # 键盘勾选后列表会重建，焦点留在原处
            if focused and self._row_key(row.rule) == focused:
                row.check.setFocus()

    @staticmethod
    def _row_key(rule: dict) -> str:
        return str(rule.get("guide_field") or rule.get("rule_id") or "")

    # ---------------- 手写、改写与停用 ----------------
    def _add_editor(self, box, text: str) -> None:
        self.editor = RuleEditor(text, self.rules_host)
        self.editor.saved.connect(self._save_rule)
        self.editor.cancelled.connect(self._stop_editing)
        box.addWidget(self.editor)

    def _edit_changed(self) -> bool:
        if self.editor is None:
            return False
        before = next((str(rule["rule"]) for rule in self._style_rules
                       if rule.get("rule_id") == self._editing), "")
        return self.editor.edit.text().strip() != before

    def _start_editing(self, key: str) -> None:
        if self._edit_changed():
            self.editor.show_error(i18n.tr('请先保存或取消这条规则。'))
            self.editor.edit.setFocus()
            return
        self._editing, self.editor = key, None
        self._render_rules()
        if self.editor is not None:
            self.editor.edit.setFocus()

    def _stop_editing(self) -> None:
        if self._editing:
            self._editing, self.editor = "", None
            self._render_rules()

    def start_new_rule(self) -> None:
        self._start_editing(NEW_RULE)

    def _edit_rule(self, rule: dict) -> None:
        if rule.get("guide_field"):
            self.guideFieldRequested.emit(rule["guide_field"])
        else:
            self._start_editing(str(rule.get("rule_id") or ""))

    def _save_rule(self, text: str) -> None:
        new = self._editing == NEW_RULE
        args = (style_rule_ops.add_rule, self._project_id, text) if new else (
            style_rule_ops.edit_rule, self._project_id, self._editing, text)

        def done(project: dict) -> None:
            self._editing, self.editor = "", None
            self._apply_rules(project, i18n.tr('规则已保存。'))

        def failed(message: str) -> None:
            if self.editor is not None:
                self.editor.show_error(i18n.tr_dynamic(message))
        self._submit_write(*args, on_done=done, on_failed=failed, label="style-rule-save")

    def _toggle_rule(self, rule: dict, on: bool) -> None:
        field = rule.get("guide_field")
        change = style_rule_ops.set_guide_field_enabled if field else style_rule_ops.set_rule_enabled

        def failed(message: str) -> None:
            self._render_rules()              # 勾选回到没保存之前的样子
            self.changed.emit(i18n.tr('操作失败：{v0}', v0=i18n.tr_dynamic(message)))
        self._submit_write(change, self._project_id, field or str(rule.get("rule_id") or ""), on,
                           on_done=lambda project: self._apply_rules(project, ""), on_failed=failed,
                           label="style-rule-toggle")

    def _apply_rules(self, project: dict, message: str) -> None:
        self._style_rules = [dict(rule) for rule in (project.get("style_rules") or [])
                             if isinstance(rule, dict)]
        self._guide_disabled = set(project.get("style_guide_disabled") or [])
        self._render_budget()
        self._render_rules()
        self._refresh_fits()
        self.changed.emit(message)

    def _toggle_rules(self) -> None:
        self._rules_expanded = not self._rules_expanded
        self._render_rules()

    def _render_candidates(self) -> None:
        self._clear_host(self.candidates_layout)
        self.candidate_cards = {}
        count = len(self._candidates)
        self.candidates_summary.setText(
            i18n.tr('从你改过的译文里找到 {v0} 条', v0=count) if count else "")
        self.candidates_summary.setVisible(bool(count))
        holder = QWidget(self.candidates_host)
        holder.setObjectName("transparent")
        holder.setMinimumWidth(0)
        box = QVBoxLayout(holder)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)
        line = QFrame(holder)
        line.setObjectName("hairline")
        line.setFixedHeight(1)
        box.addWidget(line)
        if count:
            cols = 1 if count == 1 else 2
            grid = QGridLayout()
            box.addLayout(grid)
            grid.setContentsMargins(0, 0, 0, 0)
            grid.setHorizontalSpacing(26)
            grid.setVerticalSpacing(0)
            for col in range(cols):
                grid.setColumnStretch(col, 1)
            task = self._tasks_by_id.get(self._selected_job_id) or {}
            target_lang = str(task.get("target_lang") or "")
            for index, entry in enumerate(self._candidates):
                key = str(entry.get("key") or "")
                card = StyleCandidateCard(entry, rtl=text_direction("", target_lang) == "rtl",
                                          parent=holder)
                draft = self._candidate_drafts.get(key)
                if draft is not None:
                    card.edit.setPlainText(draft)
                card.confirmRequested.connect(self._confirm_candidate)
                card.ignoreRequested.connect(self._ignore_candidate)
                card.edit.textChanged.connect(lambda k=key: self._remember_candidate_text(k))
                card.edit.textChanged.connect(lambda k=key: self._fit_card(k))
                grid.addWidget(card, index // cols, index % cols)
                self.candidate_cards[key] = card
            self.candidates_layout.addWidget(holder)
            for card in self.candidate_cards.values():
                card.set_busy(self._write_busy)
            self._refresh_fits()
            return
        message = QLabel("")
        message.setWordWrap(True)
        message.setObjectName("styleCandidatesEmpty")
        style_module.set_text_role(message, "body")
        if self._scanning:
            message.setText(i18n.tr('正在查找这本书里反复出现的改法…'))
        elif self._scan_error:
            message.setText(i18n.tr('找不到这本书的风格候选：{v0}',
                                    v0=i18n.tr_dynamic(self._scan_error)))
            message.setObjectName("statusWarn")
            style_module.repolish(message)
        else:
            message.setText(i18n.tr(
                '这本书里还没有反复出现的改法。同一种改法出现在 3 段以上，'
                '会列在这里等你确认。'))
        box.addWidget(message)
        self.candidates_layout.addWidget(holder)

    @staticmethod
    def _clear_host(layout) -> None:
        _clear_layout(layout)

    # ---------------- 预算与操作 ----------------
    def _fit_candidate(self, candidate, text: str) -> dict:
        task = self._tasks_by_id.get(self._selected_job_id) or {}
        return style_rule_ops.candidate_fit(
            self._style_rules, self._style_guide,
            project_id=self._project_id, candidate=candidate, rule_text=text,
            source_job_id=self._selected_job_id,
            source_job_name=str(task.get("name") or ""),
            project_direction=self._project_direction,
            task_direction=(str(task.get("source_lang") or ""),
                            str(task.get("target_lang") or "")),
            style_guide_disabled=self._guide_disabled,
            actor=ACTOR,
        )

    def _remember_candidate_text(self, key: str) -> None:
        card = self.candidate_cards.get(key)
        if card is None:
            return
        text = card.text()
        if text == _suggested_rule(card.candidate):
            self._candidate_drafts.pop(key, None)
        else:
            self._candidate_drafts[key] = text

    def _fit_card(self, key: str) -> None:
        card = self.candidate_cards.get(key)
        if card is None:
            return
        card.set_fit(self._fit_candidate(card.candidate, card.text()))

    def _refresh_fits(self) -> None:
        for key in list(self.candidate_cards):
            self._fit_card(key)

    def _sync_write_busy(self) -> None:
        for card in self.candidate_cards.values():
            card.set_busy(self._write_busy)
        for row in self.rule_rows:
            row.set_busy(self._write_busy)
        if self.editor is not None:
            self.editor.save_button.setEnabled(not self._write_busy and bool(self.editor.edit.text().strip()))

    def _submit_write(self, fn, *args, on_done, on_failed, label: str = "", **kwargs) -> None:
        if self._write_busy:
            return
        self._write_busy = True
        self._sync_write_busy()
        project_id = self._project_id

        def done(result) -> None:
            self._write_busy = False
            self._sync_write_busy()
            if project_id != self._project_id:
                return
            on_done(result)

        def failed(message: str, _detail: str) -> None:
            self._write_busy = False
            self._sync_write_busy()
            if project_id != self._project_id:
                return
            on_failed(message)

        self._runner.submit(fn, *args, on_done=done, on_error=failed,
                            label=label, **kwargs)

    def _confirm_candidate(self, key: str) -> None:
        card = self.candidate_cards.get(key)
        if card is None or self._write_busy:
            return
        text = card.text().strip()
        info = self._fit_candidate(card.candidate, text)
        card.set_fit(info)
        if not info.get("ok"):
            return
        job_id = self._selected_job_id
        candidate = card.candidate
        self._submit_write(
            style_rule_ops.confirm_candidate, job_id, candidate, text, ACTOR,
            actor_type="human",
            on_done=lambda project, k=key, c=candidate: self._confirmed(project, k, c),
            on_failed=lambda message, k=key: self._candidate_failed(k, message),
            label="style-rule-confirm",
        )

    def _candidate_failed(self, key: str, message: str) -> None:
        card = self.candidate_cards.get(key)
        if card is None:
            return
        card.set_operation_error(i18n.tr('操作失败：{v0}',
                                         v0=i18n.tr_dynamic(str(message or ""))))
        self._sync_write_busy()

    def _confirmed(self, project: dict, key: str, candidate) -> None:
        self._hidden_keys.add(key)
        self._candidate_drafts.pop(key, None)
        self._style_rules = [dict(rule) for rule in (project.get("style_rules") or [])
                             if isinstance(rule, dict)]
        self._style_guide = dict(project.get("style_guide") or self._style_guide)
        self._candidates = [entry for entry in self._candidates
                            if str(entry.get("key") or "") != key]
        self._render_budget()
        self._render_rules()
        self._render_candidates()
        self.changed.emit(i18n.tr('项目风格规则已由你确认保存。'))

    def _ignore_candidate(self, key: str) -> None:
        card = self.candidate_cards.get(key)
        if card is None or self._write_busy:
            return
        job_id = self._selected_job_id
        candidate = card.candidate
        self._submit_write(
            style_rule_ops.dismiss_candidate, job_id, candidate,
            on_done=lambda _project, k=key: self._ignored(k),
            on_failed=lambda message, k=key: self._candidate_failed(k, message),
            label="style-rule-dismiss",
        )

    def _ignored(self, key: str) -> None:
        self._hidden_keys.add(key)
        self._candidate_drafts.pop(key, None)
        self._candidates = [entry for entry in self._candidates
                            if str(entry.get("key") or "") != key]
        self._render_candidates()
        self.changed.emit(i18n.tr('已忽略这条候选。'))

    def _delete_rule(self, rule: dict) -> None:
        if self._write_busy:
            return
        rule_id = str(rule.get("rule_id") or "")
        if not rule_id:
            return
        accepted = prompts.ConfirmDialog.ask(
            self, i18n.tr('删除规则'),
            i18n.tr('删除这条规则？以后新建的任务不再带上它。'),
            yes=i18n.tr('删除'), no=i18n.tr('取消'), tone="danger")
        if not accepted:
            return
        project_id = self._project_id
        candidate_key = str(rule.get("candidate_key") or "")
        self._submit_write(
            style_rule_ops.remove_rule, project_id, rule_id,
            on_done=lambda project, k=candidate_key: self._rule_removed(project, k),
            on_failed=lambda message: self.changed.emit(
                i18n.tr('操作失败：{v0}', v0=i18n.tr_dynamic(str(message or "")))),
            label="style-rule-delete",
        )

    def _rule_removed(self, project: dict, candidate_key: str) -> None:
        if candidate_key:
            self._hidden_keys.add(candidate_key)
            self._candidate_drafts.pop(candidate_key, None)
        self._style_rules = [dict(rule) for rule in (project.get("style_rules") or [])
                             if isinstance(rule, dict)]
        self._render_budget()
        self._render_rules()
        self._render_candidates()
        self.changed.emit(i18n.tr('已删除这条规则。'))

    def _show_rule_source(self, rule: dict, anchor: QWidget | None = None) -> None:
        job_id = str(rule.get("source_job_id") or "")
        segments = [int(item.get("index")) for item in (rule.get("source_segments") or [])
                    if isinstance(item, dict) and isinstance(item.get("index"), int)]
        if not job_id or not segments:
            return
        # 「看出处」跳到最早的来源段落；同一任务里的其余来源段由任务内查找定位。
        self.sourceRequested.emit(job_id, segments[0])
