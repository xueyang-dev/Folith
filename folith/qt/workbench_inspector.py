"""工作台右侧栏：选中的这一段怎么样、能对它做什么。

从上到下：「第 3 段 待审校 ‹ › ···」、提问和按要求重译共用的输入框、审校 / 点评 / 重译、
然后是会变长的参考内容（需要注意、术语、翻译记忆、前后文、批注），只有它滚动，所以换段时
上面的按钮不动。复制原文、段落结构、原位置、排除、锁定都在「···」里。

这里只建控件并挂到工作台上（属性名不变），点了做什么仍由
:class:`folith.qt.views.WorkbenchView` 决定。
"""
from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QLineEdit, QMenu, QPushButton,
                               QScrollArea, QSizePolicy, QVBoxLayout, QWidget)

from . import (adapter, components, i18n, icons, note_save, platform_ui, segment_assist,
               segment_lock_ui, style as style_module, theme as theme_module, tm_propagation,
               workbench_toolbar)
from .fitting_placeholder import FittingPlaceholder

SPACE = theme_module.SPACE
#: 右侧栏的左右留白；上边距让标题与工具栏里的控件在同一条线上。
MARGIN = SPACE["lg"]
WIDTH = 300


class SegmentStatus(components.StatusLabel):
    """这一段的状态：短的一句跟在标题后面，还有别的要说时才在按钮下面多出一行。

    ``text()`` 是完整的一句（「3/128 · 待审校 · 有未提交草稿」）；``short`` 只写中间的状态，
    位置放在它的悬停提示里。
    """

    def __init__(self) -> None:
        self.short = QLabel()
        self.short.setObjectName("segmentState")
        self._full = ""
        self._wanted = True
        super().__init__("", "idle", wrap=True)

    def _show(self) -> None:
        parts = self._full.split(" · ")
        placeholder = i18n.tr('尚未选择段落')
        short_text = parts[1] if len(parts) > 1 else ""
        if self.short.text() != short_text:
            self.short.setText(short_text)
        tooltip = parts[0] if len(parts) > 1 else ""
        if self.short.toolTip() != tooltip:
            self.short.setToolTip(tooltip)
        extra = " · ".join(parts[2:]) if len(parts) > 1 else self._full
        if extra == placeholder:
            extra = ""
        if self.label.text() != extra:
            self.label.setText(extra)
        self._more = bool(extra)
        shown = self._wanted and self._more
        if self.isHidden() == shown:
            super().setVisible(shown)

    def set_status(self, text: str, tone: str = "idle", detail: str = "") -> None:
        self._full = text
        tone = tone if tone in theme_module.STATUS_TONES else "idle"
        self._tone = tone
        if self.dot._token != theme_module.STATUS_TONES[tone]:
            self.dot._token = theme_module.STATUS_TONES[tone]
            self.dot.update()
        if self.label.property("tone") != tone:
            self.label.setProperty("tone", tone)
            style_module.repolish(self.label)
        if self.detail is not None:
            if self.detail.text() != detail:
                self.detail.setText(detail)
            detail_shown = bool(detail)
            if self.detail.isHidden() == detail_shown:
                self.detail.setVisible(detail_shown)
        self._show()

    def setText(self, text: str) -> None:  # noqa: N802 - Qt 命名
        self._full = text
        self._show()

    def text(self) -> str:
        return self._full

    def setVisible(self, visible: bool) -> None:  # noqa: N802 - Qt 命名
        wanted = bool(visible)
        if self._wanted == wanted:
            return
        self._wanted = wanted
        self.short.setVisible(wanted)
        super().setVisible(wanted and self._more)


class _FocusFrame(QObject):
    """输入框聚焦时，外面那一圈框换成强调色。"""

    def __init__(self, frame: QFrame, field: QWidget) -> None:
        super().__init__(frame)
        self._frame = frame
        field.installEventFilter(self)

    def eventFilter(self, _watched, event) -> bool:  # noqa: N802 - Qt 命名
        if event.type() in (QEvent.Type.FocusIn, QEvent.Type.FocusOut):
            self._frame.setProperty(
                "focused", "true" if event.type() == QEvent.Type.FocusIn else "false")
            style_module.repolish(self._frame)
        return False


def text_button(label: str, *, accent: bool = False, icon: str = "") -> QPushButton:
    """没有底的文字按钮，小一号；放在分组标题的末端或输入框里。"""
    button = QPushButton(label)
    button.setObjectName("inspectorLink")
    button.setProperty("accent", "true" if accent else "false")
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    if icon:
        button.setIcon(icons.icon(icon, 14, "library-ink-2"))
    return button


def heading_row(layout: QVBoxLayout, label: QLabel, *trailing: QWidget) -> None:
    """分组标题：左边是名字，末端是这一组的动作。"""
    label.setObjectName("inspectorHeading")
    row = QHBoxLayout()
    layout.addLayout(row)
    row.setContentsMargins(0, SPACE["sm"], 0, 0)
    row.setSpacing(SPACE["sm"])
    row.addWidget(label, 1)
    for widget in trailing:
        row.addWidget(widget)


def _column(widget: QWidget, spacing: int = 0) -> QVBoxLayout:
    layout = QVBoxLayout(widget)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(spacing)
    return layout


# ---------------------------------------------------------------------------
# 动作
# ---------------------------------------------------------------------------
def _actions(bench) -> None:
    """按钮和它们的信号。「···」里的动作也各有一个按钮做宿主（见 :func:`_more_menu`）。"""
    tr = i18n.tr

    def button(label: str, tip: str, slot, name: str = "") -> QPushButton:
        widget = QPushButton(label)
        widget.setToolTip(tip)
        widget.setAccessibleName(name or tip.split("：")[0].split("（")[0])
        if slot is not None:
            widget.clicked.connect(slot)
        return widget

    bench.prev_button = workbench_toolbar.icon_button("chevron-left", tr('上一段'))
    bench.next_button = workbench_toolbar.icon_button("chevron-right", tr('下一段'))
    for widget, step in ((bench.prev_button, -1), (bench.next_button, 1)):
        widget.setText("")
        widget.clicked.connect(lambda _checked=False, by=step: bench._step(by))

    bench.review_button = button(
        tr('审校'), tr('审校本段：正式审校这一段，会更新它的审校状态'),
        lambda: bench.reviewCurrentRequested.emit(bench._current_index))
    bench.review_selected_button = button(
        tr('审校所选段落'), tr('审校所选段落'),
        lambda: bench.reviewSelectedRequested.emit(bench.selected_indexes()))
    bench.review_selected_button.setEnabled(False)
    # 审校会改变审校状态，点评只给建议；两者的区别写在各自的提示里。
    bench.analyze_button = button(
        tr('点评'),
        tr('让模型指出这一段值得注意的翻译取舍（最多 3 条，一次模型调用）；只给建议，不改变审校状态'),
        bench._request_analysis, tr('AI 点评本段'))
    bench.retranslate_button = button(
        tr('重译'), tr('重译本段：只重译这一段，并刷新它的审校状态'),
        lambda: bench.retranslateRequested.emit(bench._current_index))
    for widget in (bench.review_button, bench.review_selected_button, bench.analyze_button,
                   bench.retranslate_button):
        style_module.set_button(widget, "secondary")
        widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    bench.copy_source_button = button(tr('复制原文'), tr('复制原文到译文'),
                                      bench._copy_source_to_target)
    bench.restore_button = button(
        tr('恢复原译'), tr('撤销这一段的人工修改，回到修改之前的译文；该段需要重新审校'),
        lambda: bench.restoreRequested.emit(bench._current_index), tr('恢复原译'))
    bench.exclude_button = button(
        tr('排除本段'),
        tr('排除后本段从工作台移出，不进入译文与交付；原文与当前译文完整保留，可在「交付」页的已排除清单里恢复'),
        lambda: bench.excludeRequested.emit(bench._current_index), tr('排除本段'))
    # #765: the toolbar's structural button reads 文档结构; this one says 段落结构.
    bench.structure_button = button(
        tr('段落结构'), tr('改正原文、拆分、合并、插入或删除空段；可撤销最近一次结构操作'),
        None, tr('段落结构…'))
    bench.view_source_button = button(
        tr('原位置'), tr('在 PDF 原页里定位并高亮这一段'),
        lambda: bench.show_source_location(bench._current_index), tr('查看原位置'))
    bench.restore_button.setVisible(False)
    bench.view_source_button.setVisible(False)


def _structure_menu(bench, parent: QWidget) -> QMenu:
    menu = QMenu(i18n.tr('段落结构'), parent)
    menu.setIcon(icons.icon("list", 16, "text-secondary"))
    bench.structure_menu = menu
    bench._structure_actions = {}
    for key, label in (("source_edit", '修改原文…'), ("split", '拆分本段…'),
                       ("merge", '与下一段合并…'), ("insert", '在其后插入空段'),
                       ("delete", '删除空段')):
        action = menu.addAction(i18n.tr(label))
        action.triggered.connect(
            lambda _checked=False, op=key: bench.structureRequested.emit(op, bench._current_index))
        bench._structure_actions[key] = action
    menu.addSeparator()
    bench.undo_structure_action = menu.addAction(i18n.tr('撤销上一次结构操作'))
    bench.undo_structure_action.triggered.connect(
        lambda _checked=False: bench.structureRequested.emit("undo", bench._current_index))
    return menu


def _more_menu(bench) -> None:
    """「···」：这一段少用的操作。

    菜单项点的是同名按钮，见 :class:`folith.qt.workbench_toolbar.MirrorMenu`。
    """
    bench.segment_more_button, menu = workbench_toolbar.menu_button("more", i18n.tr('更多段落操作'))
    holder = QWidget(bench)
    holder.setObjectName("segmentActionHost")
    mirror = workbench_toolbar.MirrorMenu(menu, holder)
    mirror.add(bench.copy_source_button, "copy")
    mirror.add(bench.restore_button, "refresh")
    structure = _structure_menu(bench, menu)
    menu.addMenu(structure)
    mirror.add(bench.structure_button, "", action=structure.menuAction())
    mirror.add(bench.view_source_button, "eye")
    menu.addSeparator()
    bench.exclude_action = menu.addAction(icons.icon("eye-off", 16, "danger"),
                                          i18n.tr('排除本段…'))
    bench.exclude_action.setToolTip(bench.exclude_button.toolTip())
    bench.exclude_action.triggered.connect(lambda _checked=False: bench.exclude_button.click())
    hosts = holder.layout()
    hosts.addWidget(bench.exclude_button)

    # 段落事实（来源、术语、排除原因）没有自己的位置：状态行和参考内容已经说了。
    for name in ("state", "review", "source", "terms", "excluded"):
        label = QLabel("—")
        hosts.addWidget(label)
        setattr(bench, f"fact_{name}", label)

    mirror.sync()
    bench._segment_menu = mirror         # 菜单的连接要有人持有它
    segment_lock_ui.install(bench)
    tm_propagation.install(bench)


# ---------------------------------------------------------------------------
# 参考内容
# ---------------------------------------------------------------------------
def _references(bench) -> None:
    bench.attention_list = segment_assist.AttentionList()
    bench.attention_list.preserveRequested.connect(
        lambda item: bench.findingResolveRequested.emit(
            [str(item.get("finding_id") or "")], adapter.RESOLVE_PRESERVED,
            "工作台：保留当前译文"))
    bench.attention_list.acceptRequested.connect(
        lambda item: bench.suggestionApplyRequested.emit(item, "工作台：采用建议译文"))
    bench.attention_list.locateRequested.connect(bench._locate_decision)
    bench.attention_list.analyzeRequested.connect(bench._request_analysis)
    bench.term_list = segment_assist.TermList()
    bench.term_list.insertRequested.connect(bench._insert_into_target)
    bench.term_list.hovered.connect(bench._hover_term)
    bench.term_list.activated.connect(bench.focus_term)
    bench.term_list.editRequested.connect(bench.termEditRequested.emit)
    bench.term_add_button = text_button(i18n.tr('添加'))
    bench.term_add_button.setAccessibleName(i18n.tr('加入术语库…'))
    bench.term_add_button.setToolTip(
        i18n.tr('先在原文或译文里选中词语，再点这里；也可以直接填写'))
    bench.term_add_button.clicked.connect(bench._request_term_add)
    bench.context_view = segment_assist.ContextView()
    bench.context_view.jumpRequested.connect(bench.select_segment)
    bench.note_box = segment_assist.NoteBox()
    bench.note_box.saveRequested.connect(bench._save_note)
    bench._note_saver = note_save.NoteSaveController(bench)
    bench.tm_box = segment_assist.TMCandidateBox()
    bench.tm_box.insertRequested.connect(bench._insert_tm_candidate)
    terms, memory = bench.term_list, bench.tm_box

    def sync_empty_state():
        # TM arrives asynchronously. Keep errors and partial searches distinct.
        combined = (not terms.terms and not memory.empty_label.isHidden()
                    and memory.truncated_label.isHidden())
        terms.setVisible(not combined)
        memory.label.setVisible(not combined)
        memory.empty_label.setText(i18n.tr("本段暂无匹配的术语或翻译记忆。") if combined
                                   else i18n.tr("暂无匹配的翻译记忆"))

    terms.matchesChanged.connect(sync_empty_state)
    memory.matchesChanged.connect(sync_empty_state)
    sync_empty_state()
    bench.candidate_box = segment_assist.CandidateBox()
    bench.candidate_box.adoptRequested.connect(bench.candidateAdoptRequested.emit)
    bench.candidate_box.discardRequested.connect(bench.candidateDiscardRequested.emit)
    bench.ask_box = segment_assist.AskAgentBox()
    bench.ask_box.askRequested.connect(
        lambda question: bench.askAgentRequested.emit(bench._current_index, question))


def _reference_area(bench) -> QScrollArea:
    area = bench.segment_extra_section = QScrollArea()
    area.setObjectName("segmentReferences")
    area.setWidgetResizable(True)
    area.setFrameShape(QScrollArea.Shape.NoFrame)
    area.viewport().setAutoFillBackground(False)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    # 填满按钮下方的剩余高度（随窗口伸缩）；外层滚动只在窗口矮到装不下最小高度时才出现。
    area.setMinimumHeight(180)
    area.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)
    area.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    area.setAccessibleName(" / ".join(
        i18n.tr(label) for label in ('需要注意', '术语', '翻译记忆', '前后文', '批注')))
    area.setAccessibleDescription(
        i18n.tr('滚动查看本段的注意事项、术语、翻译记忆、前后文和批注。'))
    body = QWidget()
    body.setObjectName("segmentReferencesBody")
    body.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
    # The scroll area must grow its content instead of squeezing reference
    # widgets below their natural heights (which clips term button text).
    for widget in (bench.attention_list, bench.term_list, bench.context_view, bench.note_box):
        widget.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
    column = QVBoxLayout(body)
    column.setContentsMargins(MARGIN, 0, MARGIN, SPACE["lg"])
    column.setSpacing(SPACE["xs"] + SPACE["xxs"])
    bench.attention_label = style_module.SectionLabel(i18n.tr('需要注意'))
    bench.attention_label.setObjectName("attentionHeading")
    column.addWidget(bench.attention_label)
    column.addWidget(bench.attention_list)
    bench.term_heading = style_module.SectionLabel(i18n.tr('术语'))
    heading_row(column, bench.term_heading, bench.term_add_button)
    column.addWidget(bench.term_list)
    heading_row(column, bench.tm_box.label, bench.tm_box.adopt_button)
    column.addWidget(bench.tm_box)
    # 前后文：平时网格里相邻的行就是前后文；只有筛选 / 搜索让相邻行不再相邻时才出现。
    bench.context_heading = style_module.SectionLabel(i18n.tr('原文中的前后文'))
    bench.context_heading.setObjectName("inspectorHeading")
    column.addWidget(bench.context_heading)
    column.addWidget(bench.context_view)
    heading_row(column, style_module.SectionLabel(i18n.tr('批注')))
    column.addWidget(bench.note_box)
    column.addStretch(1)
    area.setWidget(body)
    # setWidget() enables autoFillBackground on its child. Its Base palette
    # stays light on macOS even in our dark theme, obscuring pale text.
    body.setAutoFillBackground(False)
    return area


# ---------------------------------------------------------------------------
# 输入框
# ---------------------------------------------------------------------------
def _ask_box(bench) -> QFrame:
    """一个共用输入框：写一句要求点「按要求重译」，或者问一个问题点「提问」。"""
    frame = bench.assist_row = QFrame()
    frame.setObjectName("askBox")
    column = QVBoxLayout(frame)
    column.setContentsMargins(SPACE["md"] - 1, SPACE["sm"], SPACE["md"] - 1, SPACE["xs"])
    column.setSpacing(SPACE["xs"])
    field = bench.assist_input = QLineEdit()
    field.setObjectName("askInput")
    FittingPlaceholder(field, i18n.tr('问这一段，或说想怎么改'), i18n.tr('提问'))
    field.setToolTip(i18n.tr('选中一句后直接输入问题或重译要求'))
    field.setAccessibleName(i18n.tr('AI 指令输入'))
    field.setMinimumWidth(160)
    _FocusFrame(frame, field)
    column.addWidget(field)
    bench.assist_ask = text_button(i18n.tr('提问'))
    bench.assist_retranslate = text_button(i18n.tr('按要求重译'), accent=True)
    row = QHBoxLayout()
    column.addLayout(row)
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(SPACE["md"])
    row.addStretch(1)
    row.addWidget(bench.assist_ask)
    row.addWidget(bench.assist_retranslate)

    def send_suggestion() -> None:
        text = field.text().strip()
        if text:
            # 生成的是一个持久化候选；预览与采用在下面的候选里完成。
            bench.suggestRequested.emit(bench._current_index, text)

    def send_question() -> None:
        text = field.text().strip()
        if text:
            bench.ask_box.input.setText(text)
            bench.ask_box._ask()

    bench.assist_retranslate.clicked.connect(send_suggestion)
    bench.assist_ask.clicked.connect(send_question)
    field.returnPressed.connect(send_suggestion)
    bench.ask_box.input.setVisible(False)
    bench.ask_box.button.setVisible(False)
    return frame


def _title_row(bench, parent: QVBoxLayout) -> None:
    row = QHBoxLayout()
    parent.addLayout(row)
    row.setContentsMargins(0, 0, 0, SPACE["xxs"])
    row.setSpacing(SPACE["sm"])
    bench.selection_title = QLabel(i18n.tr('尚未选择段落'))
    bench.selection_title.setObjectName("inspectorTitle")
    row.addWidget(bench.selection_title)
    row.addWidget(bench.segment_status.short)
    row.addStretch(1)
    tools = bench.single_segment_section = QWidget()
    tools.setObjectName("transparent")
    box = QHBoxLayout(tools)
    box.setContentsMargins(0, 0, 0, 0)
    box.setSpacing(SPACE["xxs"])
    for button in (bench.prev_button, bench.next_button, bench.segment_more_button):
        box.addWidget(button)
    row.addWidget(tools)


def build(bench) -> QScrollArea:
    """建好右侧栏，把控件挂到 ``bench`` 上，返回外层滚动区。"""
    bench.segment_status = SegmentStatus()
    bench.segment_status.set_status(i18n.tr('尚未选择段落'), "idle")
    _references(bench)
    _actions(bench)
    _more_menu(bench)

    panel = QWidget()
    panel.setObjectName("segmentInspector")
    panel.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
    outer = _column(panel, SPACE["xs"])
    fixed = QWidget()
    fixed.setObjectName("transparent")
    outer.addWidget(fixed)
    top = QVBoxLayout(fixed)
    top.setContentsMargins(MARGIN, SPACE["md"], MARGIN, 0)
    top.setSpacing(SPACE["sm"])
    _title_row(bench, top)
    top.addWidget(_ask_box(bench))
    # 放得下就一行等分，放不下就折行：按钮永远不会被挤出右边。
    buttons = components.FlowRow(spacing=SPACE["xs"] + SPACE["xxs"])
    top.addLayout(buttons)
    for button in (bench.review_button, bench.review_selected_button, bench.analyze_button,
                   bench.retranslate_button):
        buttons.addWidget(button)
    top.addWidget(bench.segment_status)
    # The two result boxes share one zero-spacing holder: empty, they take no room.
    results = QWidget()
    results.setObjectName("transparent")
    column = _column(results)
    column.addWidget(bench.candidate_box)
    column.addWidget(bench.ask_box)
    top.addWidget(results)
    outer.addWidget(_reference_area(bench), 1)
    bench.multi_hint = QLabel(i18n.tr(
        '按住 {v0} 或 {v1} 点选可以多选；批量操作会作用于所有选中的段落。',
        v0=platform_ui.modifier_text(Qt.KeyboardModifier.ShiftModifier),
        v1=platform_ui.modifier_text(Qt.KeyboardModifier.ControlModifier)))
    bench.multi_hint.setObjectName("hint")
    bench.multi_hint.setWordWrap(True)
    bench.multi_hint.setContentsMargins(MARGIN, 0, MARGIN, 0)
    bench.multi_hint.setVisible(False)
    outer.addWidget(bench.multi_hint)
    # 多选时参考内容隐藏，由这段弹性空白把内容顶到上方。
    outer.addStretch(0)

    # 套一层滚动区：窗口很矮时右侧栏自己滚动，而不是把窗口的最小高度撑大（见 R63）。
    scroll = QScrollArea()
    scroll.setObjectName("segmentInspectorScroll")
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QScrollArea.Shape.NoFrame)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    scroll.viewport().setAutoFillBackground(False)
    scroll.setWidget(panel)
    components.scroll_fade(scroll)
    return scroll
