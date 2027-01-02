"""工作台右侧操作栏里的"本段参考"：需要注意的地方、术语、前后文、询问 Agent。

右栏按"看 → 查 → 改 → 记"组织（译者处理一段的顺序）：

* **需要注意**：本段未解决的检查项（可以直接「保留译文」或「采用建议」，不用跳去
  审校页）和翻译决策痕迹（中性观察，不是错误）；
* **术语**：本段命中的术语；悬停在本段里标出，点击在全文中定位，↵ 插入首选译名；
  译文出现禁用译名、或没用首选译名时提示；
* **前后文**：上一段、下一段（只在筛选或搜索时显示——平时网格里相邻的行就是前后文）；
* **询问 Agent**：就这一段自由提问，只回答、不改写译文。

这里只放控件与信号；数据来自 :mod:`folith.qt.adapter`，动作由工作台转给窗口。
"""
from __future__ import annotations

from html import escape

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton, QSizePolicy, QToolButton, QVBoxLayout,
    QWidget,
)

from . import components
from . import i18n, platform_ui
from . import icons
from . import style as style_module
from . import theme as theme_module

_SEVERITY_LABELS = {"blocking": "必须处理", "actionable": "建议处理",
                    "informational": "提示"}

#: 候选卡片上"当前译文是什么来路"的说明。键与
#: ``folith.translation_candidates.PROTECTION_*`` 一致；在调用时取词，切换界面
#: 语言后立刻生效（模块级 tr 会冻结在导入时的语言）。
def protection_text(marks) -> str:
    """Human-readable protection summary for a candidate view (empty if none)."""
    labels = {
        "human_accepted": i18n.tr('人工确认过的译文'),
        "human_edit": i18n.tr('人工改写的译文'),
        "reviewed": i18n.tr('已审校的译文'),
    }
    return "、".join(labels.get(str(mark), str(mark)) for mark in marks or [])


def _clear(layout) -> None:
    """Remove and discard every widget in ``layout``.

    Hide before detaching.  A widget added to a visible layout is shown by a
    *queued* call; if it is detached in the same turn (the inspector is rebuilt
    twice by "save and next"), that queued show then runs on a parentless widget
    and it pops up as a stray top-level window that steals focus.  An explicit
    ``hide()`` makes the queued show a no-op.
    """
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.hide()  # before detaching (see segment_assist._clear)
            widget.setParent(None)
            widget.deleteLater()


def _wrapped(text: str, name: str = "") -> QLabel:
    label = QLabel(text)
    label.setWordWrap(True)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    if name:
        label.setObjectName(name)
    return label


class _FindingCard(QWidget):
    """一条检查项卡片。

    每次换段都会重画右栏（#456：``select_segment`` p95 超预算），但卡片里的
    摘要、建议与两个按钮的形状是固定的。创建一次、按当前条目原地更新，
    比每次拆掉重建少掉几十次 ``addWidget`` / 布局失效。
    """

    preserveRequested = Signal(dict)
    acceptRequested = Signal(dict)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("attentionItem")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._item: dict = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(theme_module.SPACE["xs"])
        # Attach before filling: see tests/qt_layout_item_wrapper_test.py (SIGSEGV).
        head = QHBoxLayout()
        layout.addLayout(head)
        head.setSpacing(theme_module.SPACE["xs"])
        self._icon = icons.IconLabel("info", 14, "text-muted")
        head.addWidget(self._icon, 0, Qt.AlignmentFlag.AlignTop)
        self._summary = _wrapped("", "attentionText")
        head.addWidget(self._summary, 1)
        self._suggestion = _wrapped("", "hint")
        self._suggestion.setVisible(False)
        layout.addWidget(self._suggestion)
        self._actions = QWidget()
        actions = QHBoxLayout(self._actions)
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(theme_module.SPACE["md"])
        actions.addStretch(1)
        self._keep = QPushButton(i18n.tr('保留译文'))
        self._keep.setObjectName("inspectorLink")
        self._keep.clicked.connect(
            lambda _checked=False: self.preserveRequested.emit(dict(self._item)))
        actions.addWidget(self._keep)
        self._accept = QPushButton(i18n.tr('采用建议'))
        style_module.set_button(self._accept, "secondary")
        self._accept.clicked.connect(
            lambda _checked=False: self.acceptRequested.emit(dict(self._item)))
        actions.addWidget(self._accept)
        self._actions.setVisible(False)
        layout.addWidget(self._actions)

    def update_item(self, item: dict) -> str:
        """用 ``item`` 刷新这张卡片；返回列进 ``texts()`` 的摘要。"""
        self._item = item
        severity = str(item.get("severity") or "informational")
        # 检查项的摘要多数是模型写的自由文本，不能改写；但交付完整性、确定性检查
        # 这类固定措辞要跟界面语言走。tr_dynamic 只做目录精确匹配，命中不了就
        # 原样返回——模型文案不会进目录，这就是安全边界。
        summary = i18n.tr_dynamic(
            str(item.get("summary") or item.get("reason") or ""))
        self._summary.setText(summary)
        tone = "danger" if severity == "blocking" else (
            "warning" if severity == "actionable" else "text-muted")
        self._icon.set_icon("alert" if severity != "informational" else "info", tone)
        suggestion = str(item.get("suggested_target") or "").strip()
        if suggestion:
            self._suggestion.setText(i18n.tr('建议：{v0}', v0=suggestion))
            self._suggestion.setVisible(True)
        else:
            self._suggestion.setVisible(False)
        decidable = bool(item.get("finding_id")) and item.get("decidable", True)
        # 按钮文字与提示跟着界面语言走；已有控件原地换文案（setText 相同即 no-op）。
        self._keep.setText(i18n.tr('保留译文'))
        self._keep.setToolTip(i18n.tr('确认当前译文没有问题，记录为人工决定'))
        self._accept.setText(i18n.tr('采用建议'))
        self._accept.setToolTip(i18n.tr('把建议译文写入这一段'))
        self._accept.setVisible(bool(suggestion))
        self._actions.setVisible(decidable)
        self.setToolTip(i18n.tr(_SEVERITY_LABELS.get(severity, "提示")))
        self.setVisible(True)
        return summary


class _DecisionRow(QWidget):
    """一条翻译决策痕迹：创建一次，按当前条目原地更新（#456）。"""

    locateRequested = Signal(dict)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._decision: dict = {}
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(2)
        row = QHBoxLayout()
        column.addLayout(row)
        row.setSpacing(theme_module.SPACE["xs"])
        row.addWidget(icons.IconLabel("sparkles", 14, "text-muted"), 0,
                      Qt.AlignmentFlag.AlignTop)
        self._text = _wrapped("", "decisionText")
        row.addWidget(self._text, 1)
        self._locate = QPushButton("")
        self._locate.setObjectName("termChip")
        self._locate.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self._locate.setMinimumWidth(1)
        self._locate.clicked.connect(
            lambda _checked=False: self.locateRequested.emit(dict(self._decision)))
        self._locate.setVisible(False)
        column.addWidget(self._locate)

    def update_decision(self, decision: dict) -> str:
        self._decision = decision
        label = str(decision.get("label") or decision.get("decision_type") or "")
        reason = str(decision.get("reason") or "")
        text = f"{label}：{reason}" if reason else label
        self._text.setText(text)
        # 证据：原文与译文里对应的片段（逐字摘录，模型给不出准确片段的条目已被丢弃）。
        source_span = str(decision.get("source_span") or "")
        target_span = str(decision.get("target_span") or "")
        if source_span or target_span:
            evidence = " → ".join(part for part in (
                f"“{source_span}”" if source_span else "",
                f"“{target_span}”" if target_span else "") if part)
            self._locate.setText(i18n.tr('标出 {v0}', v0=evidence))
            self._locate.setToolTip(i18n.tr('在原文和译文里标出对应位置'))
            self._locate.setVisible(True)
        else:
            self._locate.setVisible(False)
        self.setVisible(True)
        return text


class AttentionList(QWidget):
    """本段需要注意的地方：检查项（可直接处置）+ 翻译决策痕迹。"""

    preserveRequested = Signal(dict)      # 审校队列项：保留当前译文
    acceptRequested = Signal(dict)        # 审校队列项：采用建议译文
    locateRequested = Signal(dict)        # 决策痕迹：在原文 / 译文里标出对应片段
    analyzeRequested = Signal()           # 进一步审视本段（一次模型调用）

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(theme_module.SPACE["sm"])
        self._texts: list[str] = []
        # 控件池：换段只原位更新，不再拆掉重建（#456）。池只增不减；多出来的
        # 行隐藏——隐藏不占布局空间，也不会像拆掉重建那样留下待显示的游离窗口。
        self._cards: list[_FindingCard] = []
        self._decisions: list[_DecisionRow] = []
        self._empty_hint = _wrapped(i18n.tr('没有需要注意的地方。'), "hint")
        self._empty_hint.setVisible(False)
        self._resolved_hint = _wrapped("", "hint")
        self._resolved_hint.setVisible(False)
        self._layout.addWidget(self._empty_hint)
        self._layout.addWidget(self._resolved_hint)
        self._analyze: QPushButton | None = None
        self.analyze_button: QPushButton | None = None

    def texts(self) -> list[str]:
        """当前列出的每一条（测试与无障碍用）。"""
        return list(self._texts)

    def set_items(self, findings: list[dict], decisions: list[dict],
                  resolved_count: int = 0, *, can_analyze: bool = False,
                  analyzing: bool = False) -> None:
        findings = list(findings or [])
        decisions = list(decisions or [])
        self._texts = []
        self.analyze_button = None
        for index, item in enumerate(findings):
            self._texts.append(self._card_at(index).update_item(item))
        for index, decision in enumerate(decisions):
            self._texts.append(self._decision_at(index).update_decision(decision))
        for card in self._cards[len(findings):]:
            card.setVisible(False)
        for row in self._decisions[len(decisions):]:
            row.setVisible(False)
        if not findings and not decisions:
            text = i18n.tr('没有需要注意的地方。')
            self._empty_hint.setText(text)
            self._empty_hint.setVisible(True)
            self._texts.append(text)
        else:
            self._empty_hint.setVisible(False)
        if resolved_count:
            text = i18n.tr('本段另有 {v0} 项已解决。', v0=resolved_count)
            self._resolved_hint.setText(text)
            self._resolved_hint.setVisible(True)
            self._texts.append(text)
        else:
            self._resolved_hint.setVisible(False)
        if can_analyze:
            button = self._analyze_button()
            button.setText(i18n.tr('正在审视…') if analyzing
                           else i18n.tr('进一步审视本段'))
            button.setToolTip(i18n.tr('让模型找出这一段值得注意的翻译取舍（一次模型调用；只说明，不改写）'))
            button.setEnabled(not analyzing)
            button.setVisible(True)
            self.analyze_button = button
        elif self._analyze is not None:
            self._analyze.setVisible(False)

    def _card_at(self, index: int) -> _FindingCard:
        """取第 ``index`` 张卡片；不够就新建一张插在已有卡片之后。"""
        while len(self._cards) <= index:
            card = _FindingCard()
            card.preserveRequested.connect(self.preserveRequested.emit)
            card.acceptRequested.connect(self.acceptRequested.emit)
            self._layout.insertWidget(len(self._cards), card)
            self._cards.append(card)
        return self._cards[index]

    def _decision_at(self, index: int) -> _DecisionRow:
        """取第 ``index`` 条决策行；不够就新建一条插在已有决策行之后。"""
        while len(self._decisions) <= index:
            row = _DecisionRow()
            row.locateRequested.connect(self.locateRequested.emit)
            self._layout.insertWidget(len(self._cards) + len(self._decisions), row)
            self._decisions.append(row)
        return self._decisions[index]

    def _analyze_button(self) -> QPushButton:
        if self._analyze is None:
            button = QPushButton(i18n.tr('进一步审视本段'))
            style_module.set_button(button, "plain")
            button.setIcon(icons.icon("sparkles", 14, "accent"))
            button.clicked.connect(self.analyzeRequested.emit)
            self._layout.addWidget(button, 0, Qt.AlignmentFlag.AlignLeft)
            self._analyze = button
        return self._analyze


class _RowActions(QWidget):
    """一行术语末端的两个小按钮：平时看不见，指针或键盘焦点到了这一行才显示。

    它一直占着自己的位置（按钮始终可以用 Tab 走到），只换颜色，所以悬停不会推动文字。
    """

    def __init__(self, chip: QFrame, *buttons: QToolButton) -> None:
        super().__init__(chip)
        self.setObjectName("termActions")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        row = QHBoxLayout(self)
        row.setContentsMargins(theme_module.SPACE["sm"], 0, 0, 0)
        row.setSpacing(0)
        for button in buttons:
            row.addWidget(button)
            button.installEventFilter(self)
        self._buttons = buttons
        self.set_lit(False)

    def set_lit(self, lit: bool) -> None:
        value = "true" if lit else "false"
        if self.property("lit") == value:
            return
        for widget in (self, *self._buttons):
            widget.setProperty("lit", value)
            style_module.repolish(widget)

    def sync(self) -> None:
        self.set_lit(self.parentWidget().underMouse()
                     or any(button.hasFocus() for button in self._buttons))

    def eventFilter(self, _watched, event) -> bool:  # noqa: N802 - Qt naming
        if event.type() in (QEvent.Type.FocusIn, QEvent.Type.FocusOut):
            self.sync()
        return False


class TermChip(QFrame):
    """一条术语：左边原文，末端是首选译名；悬停时末端浮出「编辑」和「插入」。

    悬停 = 当前行里这一对亮起来；点击 = 全文定位（网格高亮 + 滚动条标记 + 逐处跳转）；
    ✎ = 编辑这条术语（首选译名/禁用译名/状态，保存后可预览受影响译文）；
    ↵ 或 ⌥点击 = 把首选译名插入到译文光标处。出现次数写在悬停提示里。
    """

    hovered = Signal(object)       # 进入时是术语 dict，离开时是 None
    activated = Signal(object)     # 点击：全文定位
    insertRequested = Signal(str)
    editRequested = Signal(object)  # ✎：编辑这条术语

    def __init__(self, term: dict, count: int | None, parent: QWidget | None = None,
                 *, editable: bool = True) -> None:
        super().__init__(parent)
        self.setObjectName("termChip")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setMinimumWidth(1)
        self.setProperty("active", "false")
        # #761: both labels elide with an ellipsis; a long term is never cut mid-glyph.
        self.source_label = style_module.ElideLabel()
        self.source_label.setObjectName("termSource")
        self.target_label = style_module.ElideLabel()
        self.target_label.setObjectName("termTarget")
        self.source_label.set_edge("start")
        self.target_label.set_edge("end")
        for label in (self.source_label, self.target_label):
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, theme_module.SPACE["xxs"] + 1, 0, theme_module.SPACE["xxs"] + 1)
        layout.setSpacing(theme_module.SPACE["sm"])
        layout.addWidget(self.source_label, 1)
        layout.addWidget(self.target_label, 1)

        self.insert_button = QToolButton()
        self.insert_button.setObjectName("termInsert")
        self.insert_button.setText("↵")
        self.insert_button.setAccessibleName(i18n.tr('插入译名'))
        self.insert_button.clicked.connect(
            lambda: self.insertRequested.emit(str(self.term.get("target") or "")))
        self.edit_button = QToolButton()
        self.edit_button.setObjectName("termEdit")
        self.edit_button.setText("✎")
        self.edit_button.setToolTip(i18n.tr('编辑这条术语：改首选译名、禁用译名或状态'))
        self.edit_button.setAccessibleName(i18n.tr('编辑术语'))
        self.edit_button.clicked.connect(lambda: self.editRequested.emit(self.term))
        self.actions_box = _RowActions(self, self.edit_button, self.insert_button)
        self.count: int | None = None
        self.update_term(term, count, editable=editable)

    def update_term(self, term: dict, count: int | None, *, editable: bool) -> None:
        self.term = dict(term)
        source = str(term.get("source") or "")
        target = str(term.get("target") or "")
        self.source_label.setText(source)
        self.target_label.setText(target or "—")
        self.set_count(count)
        self.source_label.setAccessibleName(source)
        self.target_label.setAccessibleName(target or '—')
        self.insert_button.setEnabled(bool(target) and target != "—")
        self.insert_button.setToolTip(i18n.tr(
            '插入「{v0}」到译文光标处（{v1}点击术语也可以）', v0=target,
            v1=platform_ui.modifier_text(Qt.KeyboardModifier.AltModifier)))
        self.edit_button.setVisible(editable)
        self.setAccessibleName(f"{source} → {target}")
        self._place_actions()

    def set_count(self, count: int | None) -> None:
        self.count = count
        tip = i18n.tr('点击：在全文中定位这个术语；悬停：在本段里标出它')
        where = i18n.tr('本文 {v0} 处', v0=count) if count else ""
        self.setToolTip(f"{where}\n{tip}" if where else tip)
        self.setAccessibleDescription(where)

    def _place_actions(self) -> None:
        size = self.actions_box.sizeHint()
        x = 0 if self.isRightToLeft() else self.width() - size.width()
        self.actions_box.setGeometry(x, 0, size.width(), self.height())

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().resizeEvent(event)
        self._place_actions()

    def set_active(self, active: bool) -> None:
        value = "true" if active else "false"
        if self.property("active") != value:
            self.setProperty("active", value)
            style_module.repolish(self)

    def enterEvent(self, event) -> None:  # noqa: N802 - Qt naming
        self.hovered.emit(self.term)
        super().enterEvent(event)
        self.actions_box.set_lit(True)

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt naming
        self.hovered.emit(None)
        super().leaveEvent(event)
        self.actions_box.sync()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt naming
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(
                event.position().toPoint()):
            if event.modifiers() & Qt.KeyboardModifier.AltModifier:
                self.insert_button.click()
            else:
                self.activated.emit(self.term)
            return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt naming
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.activated.emit(self.term)
            return
        super().keyPressEvent(event)


class TermList(QWidget):
    """本段命中的术语（见 :class:`TermChip`）。"""

    matchesChanged = Signal()
    insertRequested = Signal(str)
    hovered = Signal(object)        # 术语 dict 或 None
    activated = Signal(object)      # 术语 dict：全文定位
    editRequested = Signal(object)  # 术语 dict：编辑这条术语

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(0)
        self.buttons: list[TermChip] = []
        self.terms: list[dict] = []
        self._key = None
        self._slots: list[tuple[TermChip, QLabel, QLabel]] = []
        self._empty = _wrapped(i18n.tr('本段没有命中术语。'), "hint")
        self._layout.addWidget(self._empty)

    def set_terms(self, terms: list[dict], counts: dict | None = None,
                  *, editable: bool = True) -> None:
        terms = [dict(term) for term in terms or []]
        counts = counts or {}
        key = (terms, editable)
        if key == self._key:
            self.set_counts(counts)
            return
        self._key = key
        self.terms = terms
        self._empty.setVisible(not terms)
        self.matchesChanged.emit()
        for position, term in enumerate(terms):
            count = counts.get(str(term.get("source") or ""))
            if position == len(self._slots):
                chip = TermChip(term, count, editable=editable)
                chip.insertRequested.connect(self.insertRequested.emit)
                chip.hovered.connect(self.hovered.emit)
                chip.activated.connect(self.activated.emit)
                chip.editRequested.connect(self.editRequested.emit)
                forbidden = _wrapped("", "forbiddenTerm")
                missing = _wrapped("", "termMissing")
                for widget in (chip, forbidden, missing):
                    self._layout.addWidget(widget)
                self._slots.append((chip, forbidden, missing))
            else:
                chip, forbidden, missing = self._slots[position]
                chip.update_term(term, count, editable=editable)
            chip.show()
            hits = term.get("forbidden_hits") or []
            forbidden.setText("\n".join(
                i18n.tr('译文用了禁用译名「{v0}」', v0=hit) for hit in hits))
            forbidden.setVisible(bool(hits))
            missing.setText(i18n.tr(
                '译文里没有用首选译名「{v0}」',
                v0=term.get("missing_preferred_target") or term.get("target"))
                            if term.get("missing_preferred") else "")
            missing.setVisible(bool(term.get("missing_preferred")))
        for slot in self._slots[len(terms):]:
            for widget in slot:
                widget.hide()
        self.buttons = [chip for chip, _, _ in self._slots[:len(terms)]]

    def set_counts(self, counts: dict) -> None:
        for chip in self.buttons:
            chip.set_count(counts.get(str(chip.term.get("source") or "")))

    def set_active(self, source: str) -> None:
        for chip in self.buttons:
            chip.set_active(bool(source) and chip.term.get("source") == source)


class _ContextRow(QWidget):
    """一行前后文：标题 + 原文 + 译文，各自按宽度省略，点一下跳过去。

    行控件只建一次，换段/换邻居时原地换文字（#456）。以前每次选段都新建两行，
    单是 ``QBoxLayout.addWidget`` 就占掉 ``select_segment`` 的一半耗时。
    """

    clicked = Signal()

    def __init__(self, title: str = "", source: str = "", target: str = "") -> None:
        super().__init__()
        self.setObjectName("contextRow")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, theme_module.SPACE["xs"], 0, theme_module.SPACE["xs"])
        layout.setSpacing(0)
        self.heading = QLabel(title)
        self.heading.setObjectName("hint")
        layout.addWidget(self.heading)
        self.source_label = style_module.ElideLabel(source)
        self.source_label.setObjectName("contextSource")
        layout.addWidget(self.source_label)
        self.target_label = style_module.ElideLabel(target or "—")
        self.target_label.setObjectName("contextTarget")
        layout.addWidget(self.target_label)
        self.index: int | None = None
        self._text = f"{title}\n{source}\n{target}"

    def set_content(self, title: str, source: str, target: str) -> None:
        if self.heading.text() != title:
            self.heading.setText(title)
        self.source_label.setText(source)   # ElideLabel 对相同文字是 no-op
        self.target_label.setText(target or "—")
        self._text = f"{title}\n{source}\n{target}"

    def text(self) -> str:
        return self._text

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mouseReleaseEvent(event)


class ContextView(QWidget):
    """前后文：上一段、下一段各一行（原文 / 译文）。点一下跳过去。"""

    jumpRequested = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(theme_module.SPACE["xs"])
        self.rows: dict[str, _ContextRow] = {}
        # 固定两行（上一段 / 下一段）：没有邻居时隐藏，不拆控件。
        self._pool: dict[str, _ContextRow] = {}
        for key in ("previous", "next"):
            row = _ContextRow()
            row.clicked.connect(lambda _checked=False, k=key: self._jump(k))
            row.setVisible(False)
            self._layout.addWidget(row)
            self._pool[key] = row
        self._hint = _wrapped(i18n.tr('没有相邻段落。'), "hint")
        self._hint.setVisible(False)
        self._layout.addWidget(self._hint)

    def _jump(self, key: str) -> None:
        row = self._pool.get(key)
        if row is not None and row.index is not None:
            self.jumpRequested.emit(row.index)

    def set_context(self, context: dict) -> None:
        context = context if isinstance(context, dict) else {}
        for key, label in (("previous", i18n.tr('上一段')), ("next", i18n.tr('下一段'))):
            item = context.get(key)
            row = self._pool[key]
            if not isinstance(item, dict) or not item:
                row.setVisible(False)
                row.index = None
                self.rows.pop(key, None)
                continue
            row.index = item["index"]
            row.set_content(f"{label} #{item['index'] + 1}", item["source"], item["target"])
            tooltip = i18n.tr('跳到第 {v0} 段', v0=item["index"] + 1)
            if row.toolTip() != tooltip:
                row.setToolTip(tooltip)
            row.setVisible(True)
            self.rows[key] = row
        self._hint.setText(i18n.tr('没有相邻段落。'))
        self._hint.setVisible(not self.rows)


class AskAgentBox(QWidget):
    """询问 Agent：自由问答。只回答，不改写译文。"""

    askRequested = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.input = QLineEdit()
        self.input.setPlaceholderText(i18n.tr('问这一段，如：为什么这样译'))
        self.input.returnPressed.connect(self._ask)
        self.button = QPushButton(i18n.tr('提问'))
        self.button.clicked.connect(self._ask)
        self.answer = _wrapped("", "agentAnswer")
        self.answer.setVisible(False)
        # Attach before filling: see tests/qt_layout_item_wrapper_test.py (SIGSEGV).
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(theme_module.SPACE["xs"])
        row = QHBoxLayout()
        layout.addLayout(row)
        row.setSpacing(theme_module.SPACE["xs"])
        row.addWidget(self.input, 1)
        row.addWidget(self.button)
        layout.addWidget(self.answer)

    def _ask(self) -> None:
        question = self.input.text().strip()
        if question:
            self.set_busy(True)
            self.askRequested.emit(question)

    def set_busy(self, busy: bool) -> None:
        self.button.setEnabled(not busy)
        self.input.setEnabled(not busy)
        if busy:
            self.answer.setText(i18n.tr('正在询问…'))
            self.answer.setVisible(True)

    def set_answer(self, text: str) -> None:
        self.set_busy(False)
        self.answer.setText(text)
        self.answer.setVisible(bool(text))

    def reset(self) -> None:
        """换段时清空：上一段的回答不能留在下一段上。"""
        self.set_busy(False)
        self.input.clear()
        self.answer.clear()
        self.answer.setVisible(False)


class CandidateBox(QWidget):
    """待采用的重译候选：当前译文 vs 候选译文，采用 / 丢弃。

    生成候选不会改稿，所以这里必须把"当前译文"和"候选"并排摆出来，用户才能判断
    要不要采用。差异按字符高亮（新增绿、删除红），沿用审校页已有的颜色语义。
    采用是核心事务（带身份与基线校验），失败时按钮保持可用并把原因写在状态行。
    """

    adoptRequested = Signal(str)      # candidate_id
    discardRequested = Signal(str)    # candidate_id

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._candidate_id = ""
        self._candidate_target = ""
        self._last_diff: dict = {}
        self._last_fallback = ""
        self._key = None
        self.label = style_module.SectionLabel(i18n.tr('待采用候选'))
        self.meta = _wrapped("", "hint")
        self.current = _wrapped("", "candidateCurrent")
        self.proposal = QLabel("")
        self.proposal.setWordWrap(True)
        self.proposal.setTextFormat(Qt.TextFormat.RichText)
        self.proposal.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.proposal.setObjectName("candidateProposal")
        self.checks = _wrapped("", "candidateChecks")
        self.status = _wrapped("", "hint")
        self.status.setVisible(False)
        self.adopt_button = QPushButton(i18n.tr('采用候选'))
        self.adopt_button.setToolTip(
            i18n.tr('把候选译文写进这一段（会重新标记为待审校，并留下变更记录）'))
        self.adopt_button.clicked.connect(
            lambda: self.adoptRequested.emit(self._candidate_id))
        self.discard_button = QPushButton(i18n.tr('丢弃'))
        style_module.set_button(self.discard_button, "plain")
        self.discard_button.setToolTip(i18n.tr('关掉这个候选；当前译文保持不变'))
        self.discard_button.clicked.connect(
            lambda: self.discardRequested.emit(self._candidate_id))
        self._current_heading = QLabel(i18n.tr('当前译文'))
        self._current_heading.setObjectName("hint")
        # Attach before filling: see tests/qt_layout_item_wrapper_test.py (SIGSEGV).
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(theme_module.SPACE["xs"])
        layout.addWidget(self.label)
        layout.addWidget(self.meta)
        layout.addWidget(self._current_heading)
        layout.addWidget(self.current)
        layout.addWidget(self.proposal)
        layout.addWidget(self.checks)
        layout.addWidget(self.status)
        actions = QHBoxLayout()
        layout.addLayout(actions)
        actions.setSpacing(theme_module.SPACE["xs"])
        actions.addStretch(1)
        actions.addWidget(self.discard_button)
        actions.addWidget(self.adopt_button)
        self.setVisible(False)

    def set_candidates(self, items: list[dict]) -> None:
        """Show the newest pending candidate; hide the box when there is none.

        Only an untouched rebuild is skipped: the block is rebuilt whenever the
        candidate or the current translation changed, because the diff depends on
        both and a stale diff is worse than no diff.
        """
        item = dict(items[0]) if items else {}
        key = repr((item.get("candidate_id"), item.get("status"),
                    item.get("candidate_target"), item.get("current_target"),
                    item.get("protection_labels")))
        if not item:
            # 没有候选时按钮不能是活的：点下去只会发出空 id，窗口只能静默忽略。
            self.adopt_button.setEnabled(False)
            self.discard_button.setEnabled(False)
        if key == self._key:
            self.setVisible(bool(item))
            return
        self._key = key
        self._candidate_id = str(item.get("candidate_id") or "")
        self._candidate_target = str(item.get("candidate_target") or "")
        if not item:
            self.setVisible(False)
            return
        self.status.setVisible(False)
        self.setVisible(True)
        origin = str(item.get("origin_label") or "")
        # 当前译文是人工处理过的：直接写在来源行里，采用前就能看到代价。
        protection = protection_text(item.get("protection"))
        meta = " · ".join(part for part in (
            origin,
            protection,
            str(item.get("model") or ""),
            str(item.get("generated_at") or "").replace("T", " ")[:16]) if part)
        self.meta.setText(meta)
        self.meta.setVisible(bool(meta))
        self.current.setText(str(item.get("current_target") or "") or "—")
        self._show_diff(item.get("diff") or {},
                        str(item.get("candidate_target") or ""))
        checks = item.get("checks") or {}
        warning = []
        if checks.get("blocking"):
            warning.append(i18n.tr('{v0} 项必须处理', v0=checks["blocking"]))
        if checks.get("actionable"):
            warning.append(i18n.tr('{v0} 项建议检查', v0=checks["actionable"]))
        self.checks.setText(i18n.tr('候选本身仍有：{v0}', v0="、".join(warning))
                            if warning else "")
        self.checks.setVisible(bool(warning))
        adoptable = bool(item.get("adoptable", True))
        self.adopt_button.setEnabled(adoptable)
        self.discard_button.setEnabled(True)
        if not adoptable:
            self.adopt_button.setToolTip(str(item.get("conflict_reason") or ""))
            self.set_status(str(item.get("conflict_reason") or ""), error=True)

    def candidate_text(self) -> str:
        """当前展示的候选原文（测试与无障碍读取用，不带高亮标记）。"""
        return self._candidate_target

    def candidate_id(self) -> str:
        return self._candidate_id

    def set_status(self, text: str, *, error: bool = False) -> None:
        self.status.setText(text)
        self.status.setObjectName("candidateError" if error else "hint")
        self.status.setVisible(bool(text))
        style_module.repolish(self.status)

    def _diff_html(self, diff: dict, fallback: str) -> str:
        tokens = theme_module.tokens(style_module.current_theme())
        chunks = diff.get("chunks") or []
        if not chunks:
            return escape(fallback) or "—"
        parts = []
        for chunk in chunks:
            text = escape(str(chunk.get("text") or ""))
            tag = str(chunk.get("tag") or "equal")
            if tag == "insert":
                parts.append(
                    f'<span style="background:{tokens["success-soft"]};'
                    f'color:{tokens["success"]}">{text}</span>')
            elif tag == "delete":
                parts.append(
                    f'<span style="background:{tokens["danger-soft"]};'
                    f'color:{tokens["danger"]};'
                    f'text-decoration:line-through">{text}</span>')
            else:
                parts.append(text)
        return "".join(parts) or "—"

    def _show_diff(self, diff: dict, fallback: str) -> None:
        self._last_diff = diff
        self._last_fallback = fallback
        self.proposal.setText(self._diff_html(diff, fallback))

    def changeEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().changeEvent(event)
        if (event.type() == QEvent.Type.PaletteChange
                and getattr(self, "_last_diff", None) is not None):
            self.proposal.setText(self._diff_html(
                self._last_diff, self._last_fallback))

    def reset(self) -> None:
        self._key = None
        self._candidate_id = ""
        self._candidate_target = ""
        self._last_diff = {}
        self._last_fallback = ""
        self.proposal.setText("")
        self.current.setText("")
        self.checks.setVisible(False)
        self.status.setVisible(False)
        self.setVisible(False)


class TMCandidateBox(QWidget):
    """本段的翻译记忆候选：匹配程度和译文写在一起，类型与来源在悬停提示里。

    「采用」只改编辑框草稿，不写正文真值；保存仍走现有编辑/保存路径。最好的一条的「采用」
    在分组标题的末端（``label`` 与 ``adopt_button`` 由右侧栏摆放），其余各条自带一个。
    """

    matchesChanged = Signal()
    insertRequested = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._items: list[dict] = []
        self._matches: list[tuple[QLabel, int, str, str]] = []
        self._key = None
        self.label = style_module.SectionLabel(i18n.tr('翻译记忆'))
        self.adopt_button = self._adopt_button(self.top_candidate_target)
        self.adopt_button.setVisible(False)
        self.empty_label = _wrapped(i18n.tr('暂无匹配的翻译记忆'), "hint")
        self.error_label = _wrapped(i18n.tr('翻译记忆暂不可用'), "hint")
        self.error_label.setVisible(False)
        self.truncated_label = _wrapped(i18n.tr('部分检索：候选可能不完整'), "hint")
        self.truncated_label.setVisible(False)
        self._cards_layout = QVBoxLayout()
        self._cards_layout.setContentsMargins(0, 0, 0, 0)
        self._cards_layout.setSpacing(theme_module.SPACE["sm"])
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(theme_module.SPACE["xs"])
        layout.addWidget(self.empty_label)
        layout.addWidget(self.error_label)
        layout.addWidget(self.truncated_label)
        layout.addLayout(self._cards_layout)

    def _card_key(self, items: list[dict], truncated: bool) -> str:
        return repr(([
            (item.get("score"), item.get("kind"), item.get("target"),
             item.get("context_conflict"), item.get("provenance"))
            for item in items or ()
        ], truncated))

    def set_candidates(self, items: list[dict], *, error: bool = False,
                       truncated: bool = False) -> None:
        """Replace the cards; identical content is not rebuilt (no flicker)."""
        items = list(items or [])
        key = self._card_key(items, truncated)
        if key == self._key and not error:
            return
        self._key = None if error else key
        _clear(self._cards_layout)
        self._matches = []
        self._items = items
        self.error_label.setVisible(error)
        self.empty_label.setVisible(not error and not items)
        self.truncated_label.setVisible(not error and bool(truncated))
        self.adopt_button.setVisible(not error and bool(items))
        self.matchesChanged.emit()
        if error or not items:
            return
        for position, candidate in enumerate(items):
            self._add_card(candidate, own_button=position > 0)
        self._colour_matches()

    def _adopt_button(self, text) -> QPushButton:
        """「采用」；``text`` 在点击时才取，换段后不会插入上一段的候选。"""
        button = QPushButton(i18n.tr('采用'))
        button.setObjectName("inspectorLink")
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setToolTip(i18n.tr('插入此建议到译文编辑框（{v0}）',
                                  v0=components.KeyHint.html("tm_insert")))
        button.clicked.connect(lambda _checked=False: self.insertRequested.emit(text()))
        return button

    def _add_card(self, candidate: dict, *, own_button: bool) -> None:
        card = QWidget()
        card.setObjectName("tmCandidate")
        body = QVBoxLayout(card)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(theme_module.SPACE["xs"])
        score = int(candidate.get("score") or 0)
        target_text = str(candidate.get("target") or "")
        match = i18n.tr('{v0}% 匹配', v0=score)
        label = _wrapped("", "candidateText")
        label.setTextFormat(Qt.TextFormat.RichText)
        self._matches.append((label, score, match, target_text))
        label.setAccessibleName(f"{match} {target_text}")
        kind = {"exact": '精确匹配', "normalized": '排版归一',
                "fuzzy": '模糊匹配'}.get(str(candidate.get("kind") or ""))
        raw_provenance = str(candidate.get("provenance") or "")
        provenance = (i18n.tr("导入") if raw_provenance in
                      ("tmx_import", "imported", "tmx", "xliff") else
                      raw_provenance or i18n.tr("项目 TM"))
        origin = " · ".join(part for part in (i18n.tr(kind) if kind else "", provenance) if part)
        label.setToolTip(origin)
        label.setAccessibleDescription(origin)
        body.addWidget(label)
        if candidate.get("context_conflict"):
            warning = QHBoxLayout()
            body.addLayout(warning)
            warning.setSpacing(theme_module.SPACE["xs"])
            warning.addWidget(icons.IconLabel("alert", 14, "warning"), 0,
                              Qt.AlignmentFlag.AlignTop)
            warning.addWidget(_wrapped(i18n.tr('上下文不符，请人工确认'), "hint"), 1)
        if own_button:
            row = QHBoxLayout()
            body.addLayout(row)
            row.addStretch(1)
            row.addWidget(self._adopt_button(lambda text=target_text: text))
        self._cards_layout.addWidget(card)

    def _colour_matches(self) -> None:
        """匹配程度写在译文前面、单独一个颜色；换主题时重写一遍。"""
        tokens = theme_module.tokens(style_module.current_theme())
        for label, score, match, text in self._matches:
            colour = theme_module.qcolor(tokens[
                "library-ok" if score >= 85 else "library-ink-2"]).name()
            label.setText(f'<span style="color:{colour}">{escape(match)}</span>'
                          f'&nbsp;&nbsp; {escape(text)}'.replace("\n", "<br>"))

    def changeEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().changeEvent(event)
        if event.type() == QEvent.Type.PaletteChange:
            self._colour_matches()

    def top_candidate_target(self) -> str:
        return str(self._items[0].get("target") or "") if self._items else ""

    def candidates(self) -> list[dict]:
        return list(self._items)

    def reset(self) -> None:
        self._key = None
        self._items = []
        _clear(self._cards_layout)
        self._matches = []
        self.adopt_button.setVisible(False)
        self.empty_label.setVisible(True)
        self.error_label.setVisible(False)
        self.truncated_label.setVisible(False)
        self.matchesChanged.emit()


class NoteBox(QWidget):
    """段落批注：留给自己或审校的一句话。不是译文，不进交付，不影响审校。"""

    saveRequested = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        from PySide6.QtWidgets import QPlainTextEdit

        self.edit = QPlainTextEdit()
        self.edit.setPlaceholderText(i18n.tr('给这一段留个批注，只有自己和审校看得到'))
        self.edit.setObjectName("noteEdit")
        self.edit.setFixedHeight(64)
        self.edit.document().setDocumentMargin(0)
        self.edit.textChanged.connect(self._changed)
        self.meta = _wrapped("", "hint")
        self.save_button = QPushButton(i18n.tr('保存批注'))
        self.save_button.setObjectName("inspectorLink")
        self.save_button.clicked.connect(lambda: self.saveRequested.emit(self.edit.toPlainText()))
        self.save_button.setEnabled(False)
        # Attach before filling: see tests/qt_layout_item_wrapper_test.py (SIGSEGV).
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(theme_module.SPACE["xs"])
        layout.addWidget(self.edit)
        row = QHBoxLayout()
        layout.addLayout(row)
        row.addWidget(self.meta, 1)
        row.addWidget(self.save_button)
        self._saved = ""

    def set_note(self, note: dict | None) -> None:
        note = note or {}
        self._saved = str(note.get("text") or "")
        self.edit.blockSignals(True)
        self.edit.setPlainText(self._saved)
        self.edit.blockSignals(False)
        stamp = str(note.get("updated_at") or "")[:16].replace("T", " ")
        self.meta.setText(i18n.tr('更新于 {v0}', v0=stamp) if stamp else "")
        self.save_button.setEnabled(False)
        self.save_button.setVisible(bool(self._saved))

    def apply_saved(self, note: dict | None) -> None:
        """Record a background save without replacing newer text in the editor."""
        note = note or {}
        self._saved = str(note.get("text") or "")
        stamp = str(note.get("updated_at") or "")[:16].replace("T", " ")
        self.meta.setText(i18n.tr('更新于 {v0}', v0=stamp) if stamp else "")
        self._changed()

    def _changed(self) -> None:
        dirty = self.edit.toPlainText().strip() != self._saved.strip()
        self.save_button.setEnabled(dirty)
        # #765: with no note and no edit there is nothing to save, and a disabled
        # button's grey text was barely readable — hide it until it can do work.
        self.save_button.setVisible(dirty or bool(self._saved))


__all__ = ["AskAgentBox", "AttentionList", "CandidateBox", "ContextView",
           "NoteBox", "TMCandidateBox", "TermList"]
