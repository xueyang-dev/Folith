"""「试译对比」：同一段原文的两版译文，先盲选，再看哪版用了学到的文风（#1223）。

翻译在后台线程，走 :mod:`folith.application.style_trial`；译文和选择都只留在这一页上。
"""
from __future__ import annotations

import html
import random
from typing import Any, Callable

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QPlainTextEdit, QPushButton,
    QScrollArea, QSizePolicy, QStackedWidget, QVBoxLayout, QWidget,
)

from folith.application import style_trial

from . import button_style, i18n, learned_style_text as wording, style as style_module
from . import theme as theme_module
from .flow_layout import FlowRow
from .style_rules_panel import _clear_layout
from .workers import TaskRunner

#: 每个特点一种颜色，译文里的标记和下面的特点用同一种。
TONES = ("warning", "success", "accent")


def _label(text: str = "", role: str = "body", *, wrap: bool = False) -> QLabel:
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(wrap)
    return style_module.set_text_role(label, role)


def _tint(tone: str) -> str:
    tokens = theme_module.tokens(style_module.current_theme())
    return button_style.mix(theme_module.qcolor(style_module.html_color("bg-surface")),
                            theme_module.qcolor(tokens[tone]), 0.2).name()


def _marked(text: str, spans: list[tuple[int, int, str]]) -> str:
    """译文转成富文本；重叠的标记只留先来的那一种。"""
    tones = [""] * len(text)
    for start, end, tone in spans:
        for at in range(max(0, start), min(len(text), end)):
            tones[at] = tones[at] or tone
    parts, at = [], 0
    while at < len(text):
        stop = at
        while stop < len(text) and tones[stop] == tones[at]:
            stop += 1
        body = html.escape(text[at:stop]).replace("\n", "<br>")
        parts.append(f'<span style="background-color:{_tint(tones[at])}">{body}</span>' if tones[at] else body)
        at = stop
    return "".join(parts)


class DifferenceChip(QPushButton):
    """一个看得出差异的特点；颜色和译文里的标记一致，点开看依据。"""

    def __init__(self, title: str, tone: str, parent: QWidget | None = None) -> None:
        super().__init__(title, parent)
        self._tone = tone
        style_module.set_button(self, "quiet", small=True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt 命名
        return QSize(self.fontMetrics().horizontalAdvance(self.text()) + 42, 30)

    minimumSizeHint = sizeHint

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt 命名
        tokens = theme_module.tokens(style_module.current_theme())
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        painter.setPen(theme_module.qcolor(tokens["accent"]) if self.hasFocus() else Qt.PenStyle.NoPen)
        fill = theme_module.qcolor(_tint(self._tone))
        painter.setBrush(fill.darker(105) if self.underMouse() else fill)
        painter.drawRoundedRect(rect, 7, 7)
        painter.setPen(theme_module.qcolor(tokens["text-primary"]))
        rtl = self.layoutDirection() == Qt.LayoutDirection.RightToLeft
        text = rect.adjusted(24 if rtl else 11, 0, -11 if rtl else -24, 0)
        painter.drawText(text, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self.text())
        x, y = (rect.left() + 15 if rtl else rect.right() - 15), rect.center().y()
        step = -3.5 if rtl else 3.5
        for dy in (-3.5, 3.5):
            painter.drawLine(int(x), int(y + dy), int(x + step), int(y))
        painter.end()


class PassageDialog(QDialog):
    """从项目的任务里选一段原文。"""

    def __init__(self, tasks: list[dict], runner: TaskRunner, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(i18n.tr('从任务选段'))
        self.setMinimumSize(620, 460)
        self._runner, self._job = runner, ""
        self.name = ""
        box = QVBoxLayout(self)
        box.setContentsMargins(22, 20, 22, 18)
        box.setSpacing(12)
        self.tasks = style_module.ComboBox()
        self.tasks.setAccessibleName(i18n.tr('任务'))
        for task in tasks:
            self.tasks.addItem(str(task.get("name") or ""), str(task.get("job_id") or ""))
        box.addWidget(self.tasks)
        self.list = QListWidget()
        self.list.setWordWrap(True)
        self.list.setAccessibleName(i18n.tr('原文段落'))
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        box.addWidget(self.list, 1)
        self.status = _label("", "meta", wrap=True)
        box.addWidget(self.status)
        foot = QHBoxLayout()
        box.addLayout(foot)
        foot.addStretch(1)
        cancel, self.use = QPushButton(i18n.tr('取消')), QPushButton(i18n.tr('用这一段'))
        style_module.set_button(cancel, "secondary")
        style_module.set_button(self.use, "primary")
        foot.addWidget(cancel)
        foot.addWidget(self.use)
        cancel.clicked.connect(self.reject)
        self.use.clicked.connect(self.accept)
        self.list.itemDoubleClicked.connect(lambda _item: self.accept())
        self.list.currentRowChanged.connect(lambda row: self.use.setEnabled(row >= 0))
        self.tasks.currentIndexChanged.connect(self._load)
        self._load()

    def passage(self) -> str:
        item = self.list.currentItem()
        return str(item.data(Qt.ItemDataRole.UserRole)) if item else ""

    def _load(self, *_args) -> None:
        self._job = job = str(self.tasks.currentData() or "")
        self.list.clear()
        self.use.setEnabled(False)
        self.status.setText(i18n.tr('正在读取原文…'))

        def done(result: dict) -> None:
            if job != self._job or not self.isVisible():
                return
            self.name = result["name"]
            for text in result["passages"][:400]:
                shown = text if len(text) <= 150 else text[:150] + "…"
                item = QListWidgetItem(shown)
                item.setData(Qt.ItemDataRole.UserRole, text)
                self.list.addItem(item)
            self.status.setText("" if result["passages"] else i18n.tr('这个任务里没有长度合适的段落。'))

        def failed(message: str, _detail: str) -> None:
            if job == self._job and self.isVisible():
                self.status.setText(i18n.tr('操作失败：{v0}', v0=i18n.tr_dynamic(message)))
        self._runner.submit(style_trial.task_passages, job, on_done=done, on_error=failed, label="style-trial-passages")


class _Divider(QWidget):
    """两版之间的竖线。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedWidth(1)

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        painter.fillRect(self.rect(), theme_module.qcolor(
            theme_module.tokens(style_module.current_theme())["border-subtle"]))
        painter.end()


class _Version(QWidget):
    """一版译文。选择之前只叫「译文 A」「译文 B」。"""

    def __init__(self, title: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("transparent")
        box = QVBoxLayout(self)
        box.setContentsMargins(24, 18, 24, 18)
        box.setSpacing(12)
        head = QHBoxLayout()
        box.addLayout(head)
        head.setSpacing(8)
        head.addStrut(26)  # 「你的选择」出现时标题行不变高，两版的首行对齐
        head.addWidget(_label(title, "label"))
        self.chosen = _label(i18n.tr('你的选择'), "status")
        self.chosen.setProperty("tone", "info")
        head.addWidget(self.chosen)
        self.role = style_module.ElideLabel("")
        style_module.set_text_role(self.role, "meta")
        head.addWidget(self.role, 1)
        self.text = QLabel("")
        self.text.setTextFormat(Qt.TextFormat.RichText)
        self.text.setWordWrap(True)
        self.text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.text.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeading)
        box.addWidget(self.text, 1)
        self.button = QPushButton(i18n.tr('这版更像我'))
        style_module.set_button(self.button, "secondary")
        box.addWidget(self.button, 0, Qt.AlignmentFlag.AlignLeading)

    def show_text(self, text: str, spans=(), role: str = "", chosen: bool = False, revealed: bool = False) -> None:
        body = wording.serif(_marked(text, list(spans)), 19)
        self.text.setText(f'<div style="line-height:155%">{body}</div>')
        self.role.setText(role)
        self.chosen.setVisible(chosen)
        self.button.setVisible(not revealed)


class StyleTrialPage(QWidget):
    """``config`` 返回当前的模型连接；离开这一页之后才回来的译文直接丢弃。"""

    closed = Signal()
    traitRequested = Signal(str)

    def __init__(self, config: Callable[[], Any], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("transparent")
        self._config, self._runner = config, TaskRunner(self, max_threads=2)
        self._project_id, self._trait, self._trait_title, self._origin = "", "", "", ""
        self._tasks: list[dict] = []
        self._generation, self._busy = 0, False
        self.trial: style_trial.Trial | None = None
        self.styled_first, self.choice = True, ""
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(12)
        head = QHBoxLayout()
        box.addLayout(head)
        head.setSpacing(8)
        head.addWidget(_label(i18n.tr('试译对比'), "card-title"))
        self.subtitle = style_module.ElideLabel("")
        style_module.set_text_role(self.subtitle, "meta")
        head.addWidget(self.subtitle, 1)
        self.pick_button = QPushButton(i18n.tr('从任务选段'))
        self.paste_button = QPushButton(i18n.tr('粘贴原文'))
        self.back_button = QPushButton(i18n.tr('返回'))
        for button, slot in ((self.pick_button, self.choose_passage), (self.paste_button, self.write_source),
                             (self.back_button, self.close_page)):
            style_module.set_button(button, "secondary")
            button.clicked.connect(lambda _checked=False, fn=slot: fn())
            head.addWidget(button)
        self.stack = QStackedWidget()
        box.addWidget(self.stack, 1)
        self.source_page, self.result_page = self._build_source(), self._build_result()
        self.stack.addWidget(self.source_page)
        self.stack.addWidget(self.result_page)

    def _build_source(self) -> QWidget:
        page = QWidget()
        page.setObjectName("transparent")
        box = QVBoxLayout(page)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(10)
        self.intro = _label("", "body", wrap=True)
        box.addWidget(self.intro)
        self.source_edit = QPlainTextEdit()
        self.source_edit.setPlaceholderText(i18n.tr('粘贴一段原文，或从任务里选一段'))
        self.source_edit.setAccessibleName(i18n.tr('原文'))
        self.source_edit.setMaximumHeight(260)
        self.source_edit.textChanged.connect(self._sync_source)
        box.addWidget(self.source_edit, 1)
        row = QHBoxLayout()
        box.addLayout(row)
        row.setSpacing(12)
        self.count = _label("", "meta")
        row.addWidget(self.count)
        self.status = _label("", "meta", wrap=True)
        row.addWidget(self.status, 1)
        self.run_button = QPushButton(i18n.tr('开始试译'))
        style_module.set_button(self.run_button, "primary")
        self.run_button.clicked.connect(lambda: self.start())
        row.addWidget(self.run_button)
        self.problem = _label("", "status", wrap=True)
        self.problem.setProperty("tone", "attention")
        box.addWidget(self.problem)
        self.problem.setVisible(False)
        box.addStretch(1)
        return page

    def _build_result(self) -> QWidget:
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QScrollArea.Shape.NoFrame)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        area.viewport().setAutoFillBackground(False)
        holder = QWidget()
        holder.setObjectName("transparent")
        area.setWidget(holder)
        box = QVBoxLayout(holder)
        box.setContentsMargins(0, 0, 0, 12)
        box.setSpacing(16)
        self.source_text = QLabel("")
        self.source_text.setTextFormat(Qt.TextFormat.RichText)
        self.source_text.setWordWrap(True)
        self.source_text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        box.addWidget(self.source_text)
        card = style_module.Card()
        card.setMinimumHeight(260)
        box.addWidget(card)
        pair = QHBoxLayout(card)
        pair.setContentsMargins(0, 0, 0, 0)
        pair.setSpacing(0)
        self.versions = (_Version(i18n.tr('译文 A')), _Version(i18n.tr('译文 B')))
        for side, version in enumerate(self.versions):
            version.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            version.button.clicked.connect(lambda _checked=False, key="ab"[side]: self.choose(key))
            pair.addWidget(version, 1)
            if not side:
                pair.addWidget(_Divider())
        self.vote_row = QWidget()
        self.vote_row.setObjectName("transparent")
        votes = QHBoxLayout(self.vote_row)
        votes.setContentsMargins(0, 0, 0, 0)
        votes.setSpacing(8)
        votes.addWidget(_label(i18n.tr('两版的术语和自定规则相同'), "meta", wrap=True), 1)
        self.vote_buttons = {}
        for key, text in self._other_choices().items():
            button = QPushButton(text)
            style_module.set_button(button, "secondary")
            button.clicked.connect(lambda _checked=False, k=key: self.choose(k))
            votes.addWidget(button)
            self.vote_buttons[key] = button
        votes.addStretch(1)
        box.addWidget(self.vote_row)
        self.outcome = style_module.Card()
        box.addWidget(self.outcome)
        box.addStretch(1)
        after = QVBoxLayout(self.outcome)
        after.setContentsMargins(20, 16, 20, 16)
        after.setSpacing(12)
        self.outcome_title = _label("", "section", wrap=True)
        after.addWidget(self.outcome_title)
        self.chip_host = QWidget()
        self.chip_host.setObjectName("transparent")
        self.chip_row = FlowRow(self.chip_host, spacing=8, fill=False)
        self.chip_row.setContentsMargins(0, 0, 0, 0)
        after.addWidget(self.chip_host)
        foot = QHBoxLayout()
        after.addLayout(foot)
        foot.setSpacing(8)
        self.again_button = QPushButton(i18n.tr('重新选择'))
        self.retry_button = QPushButton(i18n.tr('同一段重试'))
        self.next_button = QPushButton(i18n.tr('再试一段'))
        for button, kind, slot in ((self.again_button, "secondary", lambda: self.choose("")),
                                   (self.retry_button, "secondary", self.start),
                                   (self.next_button, "primary", self.write_source)):
            style_module.set_button(button, kind)
            button.clicked.connect(lambda _checked=False, fn=slot: fn())
        foot.addWidget(self.again_button)
        foot.addWidget(self.retry_button)
        foot.addWidget(_label(i18n.tr('这次选择不会改动项目设置'), "meta", wrap=True), 1)
        foot.addWidget(self.next_button)
        return area

    @staticmethod
    def _other_choices() -> dict[str, str]:
        return {"same": i18n.tr('差不多'), "neither": i18n.tr('都不像'), "wrong": i18n.tr('有误译')}

    # ---- 进出 -----------------------------------------------------------------
    def open(self, project_id: str, tasks: list[dict], trait_key: str = "", trait_title: str = "") -> None:
        if project_id != self._project_id:
            self.source_edit.clear()
            self._origin = ""
        self._generation += 1
        self._set_busy(False)
        self._project_id, self._tasks = project_id, [t for t in tasks if t.get("job_id")]
        self._trait, self._trait_title = trait_key, trait_title
        self.trial, self.choice = None, ""
        self.pick_button.setVisible(bool(self._tasks))
        self.intro.setText(
            i18n.tr('用当前模型把同一段译两遍，两版只差「{v0}」这一条。先选更像你的一版，再看哪版用了它。', v0=trait_title)
            if trait_key else
            i18n.tr('用当前模型把同一段译两遍：一版用学到的文风，一版只用自定规则。先选更像你的一版，再看答案。'))
        self.write_source()

    def close_page(self) -> None:
        self._generation += 1
        self._set_busy(False)
        self.closed.emit()

    def write_source(self) -> None:
        """回到原文框；上一段留着，全选后直接粘贴就会换掉。"""
        self._generation += 1
        self._set_busy(False)
        self._show_problem("")
        self._sync_source()
        self.stack.setCurrentWidget(self.source_page)
        self.source_edit.setFocus()
        self.source_edit.selectAll()

    def choose_passage(self) -> None:
        dialog = PassageDialog(self._tasks, self._runner, self)
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.passage():
            self.use_passage(dialog.passage(), dialog.name)

    def use_passage(self, text: str, name: str = "") -> None:
        self.write_source()
        self.source_edit.setPlainText(text)
        self._origin = text
        self.subtitle.setText(name)
        self.run_button.setFocus()

    def _sync_source(self) -> None:
        text = self.source_edit.toPlainText()
        if text != self._origin:
            self._origin = ""
            self.subtitle.setText("")
        size = sum(map(len, style_trial.paragraphs(text)))
        self.count.setText(i18n.tr('{v0} / {v1} 个字符', v0=f"{size:,}", v1=f"{style_trial.MAX_SOURCE_CHARS:,}"))
        self.run_button.setEnabled(not self._busy and 0 < size <= style_trial.MAX_SOURCE_CHARS)

    def _show_problem(self, message: str) -> None:
        self.problem.setText(message)
        self.problem.setVisible(bool(message))

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self.source_edit.setReadOnly(busy)
        self.status.setText(i18n.tr('正在译两版，通常不到一分钟…') if busy else "")
        for button in (self.pick_button, self.paste_button, self.retry_button):
            button.setEnabled(not busy)
        self._sync_source()

    # ---- 试译 -----------------------------------------------------------------
    def start(self) -> None:
        source = self.source_edit.toPlainText()
        if self._busy or not style_trial.paragraphs(source):
            return
        self._generation += 1
        generation = self._generation
        self.stack.setCurrentWidget(self.source_page)
        self._show_problem("")
        self._set_busy(True)

        def done(trial) -> None:
            if generation == self._generation:
                self._set_busy(False)
                self.show_trial(trial)

        def failed(message: str, _detail: str) -> None:
            if generation == self._generation:
                self._set_busy(False)
                self._show_problem(i18n.tr('没有译成：{v0}', v0=i18n.tr_dynamic(message)))
        self._runner.submit(style_trial.run, self._project_id, source, self._config(), self._trait,
                            on_done=done, on_error=failed, label="style-trial")

    def show_trial(self, trial, styled_first: bool | None = None) -> None:
        self.trial = trial
        self.styled_first = random.random() < 0.5 if styled_first is None else styled_first
        body = html.escape(trial.source).replace("\n", "<br>")
        self.source_text.setText(f'<div style="line-height:150%">{wording.serif(body, 15)}</div>')
        self.choose("")
        self.stack.setCurrentWidget(self.result_page)
        self.result_page.verticalScrollBar().setValue(0)

    def choose(self, choice: str) -> None:
        """``choice``：``a`` / ``b``、另外三种回答，或空（重新选择）。选了才揭晓。"""
        if self.trial is None:
            return
        self.choice = choice
        revealed, trial = bool(choice), self.trial
        shown = trial.differences if revealed else ()
        for side, version in enumerate(self.versions):
            styled = (side == 0) == self.styled_first
            if self._trait:
                role = i18n.tr('用了这条特点') if styled else i18n.tr('没用这条特点')
            else:
                role = i18n.tr('使用学到的文风') if styled else i18n.tr('仅用自定规则')
            spans = [(start, end, TONES[at]) for at, item in enumerate(shown)
                     for start, end in item["styled" if styled else "plain"]]
            version.show_text(trial.styled if styled else trial.plain, spans, role if revealed else "",
                              choice == "ab"[side], revealed)
        self.vote_row.setVisible(not revealed)
        self.outcome.setVisible(revealed)
        _clear_layout(self.chip_row)
        for at, item in enumerate(shown):
            chip = DifferenceChip(i18n.tr_dynamic(item["title"]), TONES[at], self.chip_host)
            chip.clicked.connect(lambda _checked=False, key=item["key"]: self.traitRequested.emit(key))
            self.chip_row.addWidget(chip)
        self.chip_host.setVisible(bool(shown))
        said = self._other_choices().get(choice, "")
        found = (i18n.tr('两版译文完全一样，可以换一段更长的原文。') if trial.styled == trial.plain
                 else i18n.tr('能看出差异的特点') if shown else i18n.tr('这一段里没有找到能对上具体特点的差异。'))
        self.outcome_title.setText(i18n.tr('你选了「{v0}」。{v1}', v0=said, v1=found) if said else found)
