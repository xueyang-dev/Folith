"""工作台顶栏：窗口按钮、返回、书名、步骤、运行状态和主按钮，排在同一行。

左右两段占一样宽，步骤因此落在正中；放不下时先省略书名和状态文字，不折行。进度是贴着
下沿的一条细线（:class:`HeaderProgress`），不占高度。这里只建控件、不认识任务：显示什么、
点了做什么都由 :class:`folith.qt.views.WorkbenchView` 决定。

macOS 的红绿灯由系统画在这一行的左端，:meth:`WorkbenchHeader.set_window_inset` 给它们让
位置（从右到左的界面里红绿灯仍在左边，让的就是末端）；Windows 和 Linux 不让。
"""
from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QAction, QPainter
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QMenu, QPushButton, QSizePolicy,
                               QToolButton, QWidget)

from . import components, i18n, icons, style as style_module, theme as theme_module
from .action_button import ActionButton
from .privacy_widgets import PrivacyBadge
from .stagebar import StageBar
from .status_widgets import CheckStatusButton, RoundTab, RunStatusGroup
from .workbench_toolbar import ArrowButton


class HeaderProgress(components.ProgressTrack):
    """顶栏下沿的 2px 进度线；数值接口和进度条一样。没有可数的进度时整条是浅色。"""

    HEIGHT = 2

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(self.HEIGHT)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt naming
        tokens = theme_module.tokens(style_module.current_theme())
        painter = QPainter(self)
        if self.indeterminate():
            painter.fillRect(self.rect(), theme_module.qcolor(tokens["accent-border"]))
            return
        span = self.maximum() - self.minimum()
        width = self.width() * (self._display_value - self.minimum()) / span if span else 0
        left = self.width() - width if self.isRightToLeft() else 0
        token = components.PROGRESS_TONES.get(self.tone(), "accent")
        painter.fillRect(QRectF(left, 0, width, self.height()),
                         theme_module.qcolor(tokens[token]))


def _tool(icon: str, label: str) -> QToolButton:
    if icon in ArrowButton.MIRRORED:
        button = ArrowButton(icon)              # 图标自己管：从右到左时反向
    else:
        button = QToolButton()
        button.setIcon(icons.icon(icon, 16, "library-ink-2"))
    button.setObjectName("roundButton")
    button.setIconSize(QSize(16, 16))
    button.setToolTip(label)
    button.setAccessibleName(label)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    return button


class WorkbenchHeader(QFrame):
    """一行 60px 的顶栏。属性名和工作台上的一致。"""

    HEIGHT = 60
    TITLE_WIDTH = 230
    #: 整个工作台的下限：再窄，原文、译文和右侧栏就没法一起用了。
    MIN_WIDTH = 720
    #: 书名至少留这么宽；步骤已经让位、仍放不下主按钮时用后一个。
    TITLE_ROOM = (96, 64)
    #: 还是放不下时书名可以一直让到没有：窗口标题里还有它，主按钮的动作和数量不能丢。
    TITLE_LEAST = 0
    #: 宽度变了，中段能放多宽要重新算。
    roomChanged = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("unifiedToolbar")
        self.setFixedHeight(self.HEIGHT)
        self.setMinimumWidth(self.MIN_WIDTH)
        # 空白处（书名、按钮之间）也能拖动窗口，像 macOS 的统一工具栏。
        self._drag = components.WindowDragArea(self)

        # ---- 左段 ----
        self.back_button = _tool("chevron-left", i18n.tr('任务列表'))
        self.title_label = style_module.ElideLabel("—")
        self.title_label.setObjectName("workbenchTitle")
        self.title_label.set_edge("start")
        self.title_label.setMinimumWidth(self.TITLE_ROOM[0])
        self.title_label.setMaximumWidth(self.TITLE_WIDTH)
        self._backs = [self.back_button]
        self.lead = QWidget()
        lead = QHBoxLayout(self.lead)
        lead.setContentsMargins(0, 0, 0, 0)
        lead.setSpacing(theme_module.SPACE["sm"])
        lead.addWidget(self.back_button)
        lead.addWidget(self.title_label, 1)
        lead.addStretch(0)

        # ---- 中段：步骤；翻译社把五位成员放进同一个位置（见 ``middle``）----
        self.stage_bar = StageBar()
        self.middle = QWidget()
        middle = QHBoxLayout(self.middle)
        middle.setContentsMargins(0, 0, 0, 0)
        middle.setSpacing(0)
        middle.addWidget(self.stage_bar)

        # ---- 右段 ----
        self.progress = HeaderProgress(self)
        self.run_status = RunStatusGroup(track=self.progress)
        self.privacy_badge = PrivacyBadge()
        self.privacy_badge.setVisible(False)
        self.check_button = CheckStatusButton()
        self.check_tab = RoundTab(self.check_button)
        self.check_tab.setVisible(False)
        self.details_button = _tool("info", i18n.tr('任务详情'))
        self.details_button.setVisible(False)
        self.details_tab = RoundTab(self.details_button)
        self.details_tab.setVisible(False)
        self._build_more()
        self._build_actions()
        self.tail = QWidget()
        tail = QHBoxLayout(self.tail)
        tail.setContentsMargins(0, 0, 0, 0)
        tail.setSpacing(0)               # 图标外面各有一圈留白（RoundTab），不再加间距
        tail.addStretch(1)
        tail.addWidget(self.run_status, 1000)
        for widget in (self.privacy_badge, self.check_tab, self.details_tab,
                       self.header_more_button, self.header_actions_bar):
            tail.addWidget(widget, 0, Qt.AlignmentFlag.AlignVCenter)

        # 两段都不按内容报宽度，只报下限：余量平分，步骤才在正中（例外见 ``_share_room``）。
        for side in (self.lead, self.tail):
            side.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        row = QHBoxLayout(self)
        row.setSpacing(theme_module.SPACE["md"])
        row.addWidget(self.lead, 1)
        row.addWidget(self.middle, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self.tail, 1)
        self._inset = -1
        self.set_window_inset(0)

    def _build_more(self) -> None:
        # #763: 破坏性的「取消任务」不和「暂停」同形并排，低频的「重试当前步骤」和
        # 「运行记录」也在这里；快捷键仍在「任务」菜单里。
        self.activity_action = QAction(icons.icon("clock", 16, "text-secondary"),
                                       i18n.tr('运行记录'), self)
        self.retry_action = QAction(icons.icon("refresh", 16, "text-secondary"),
                                    i18n.tr('重试当前步骤'), self)
        self.retry_action.setToolTip(i18n.tr('重新执行失败的步骤'))
        self.cancel_action = QAction(icons.icon("stop", 16, "danger"), i18n.tr('取消任务'), self)
        self.cancel_action.setToolTip(i18n.tr('停止当前任务；已完成的进度会保留，可以稍后继续'))
        self.header_more_button = _tool("more", i18n.tr('更多'))
        self.header_more_button.setToolTip(i18n.tr('更多任务操作'))
        self.header_more_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.header_more_menu = QMenu(self.header_more_button)
        self.header_more_menu.addActions(
            [self.activity_action, self.retry_action, self.cancel_action])
        self.header_more_button.setMenu(self.header_more_menu)
        # W-84: Space opened this menu but Enter did not; open on both keys.
        components.enable_menu_enter(self.header_more_button)
        self.header_more_button.setVisible(False)

    def _build_actions(self) -> None:
        self.start_button = ActionButton()
        self.start_button.setText(i18n.tr('开始翻译'), i18n.tr('开始'))
        style_module.set_button(self.start_button, "primary")
        self.pause_button = QPushButton(i18n.tr('暂停'))
        style_module.set_button(self.pause_button, "secondary")
        # 推荐的下一步：文案带数字，俄语、德语里很长。放不下时按钮自己换成短的一句
        # （完整文字在提示里），不让它决定整个窗口的最小宽度。
        self.stage_action_button = ActionButton()
        style_module.set_button(self.stage_action_button, "primary")
        self.stage_action_button.setVisible(False)
        self.header_actions_bar = QWidget()
        row = QHBoxLayout(self.header_actions_bar)
        row.setContentsMargins(theme_module.SPACE["sm"], 0, 0, 0)
        row.setSpacing(theme_module.SPACE["sm"])
        for button in (self.start_button, self.pause_button, self.stage_action_button):
            row.addWidget(button)

    # ---- 翻译社往顶栏里放的东西 -----------------------------------------------
    def add_back(self, label: str) -> QToolButton:
        """另一个去处的返回箭头；和「任务列表」占同一个位置，由 :meth:`show_back` 切换。"""
        button = _tool("chevron-left", label)
        self.lead.layout().insertWidget(0, button)
        button.hide()
        self._backs.append(button)
        return button

    def show_back(self, button: QToolButton | None) -> None:
        for item in self._backs:
            item.setVisible(item is (button or self.back_button))

    def insert_tool(self, widget: QWidget) -> None:
        tail = self.tail.layout()
        tail.insertWidget(tail.indexOf(self.header_actions_bar), widget)

    def insert_before_more(self, widget: QWidget) -> QWidget:
        """页面自己的动作：排在「···」前面，和左边的图标隔开一点。"""
        tail = self.tail.layout()
        at = tail.indexOf(self.header_more_button)
        holder = QWidget()
        row = QHBoxLayout(holder)
        row.setContentsMargins(theme_module.SPACE["sm"], 0, theme_module.SPACE["sm"], 0)
        row.addWidget(widget)
        tail.insertWidget(at, holder)
        return holder

    def has_room(self, holder: QWidget) -> bool:
        """右段除了 ``holder`` 还显示着别的；剩下的地方够不够把它完整放下。"""
        tail = self.tail.layout()
        used = holder.layout().sizeHint().width()
        for index in range(tail.count()):
            widget = tail.itemAt(index).widget()
            if widget is self.header_actions_bar and not widget.isHidden():
                used += self._actions_width(brief=False)      # 不靠主按钮缩短来腾地方
            elif widget is not None and widget is not holder and not widget.isHidden():
                used += min(widget.sizeHint().width(), widget.maximumWidth())
        return used <= self.tail.width()

    def add_tool(self, icon: str, label: str) -> QToolButton:
        button = _tool(icon, label)
        tail = self.tail.layout()
        tail.insertWidget(tail.indexOf(self.header_more_button), button)
        button.hide()
        return button

    def middle_room(self) -> int:
        """两段都压到最窄时，中间最多能放多宽。"""
        margins, row = self.layout().contentsMargins(), self.layout()
        side = max(self.lead.minimumSizeHint().width(), self.tail.minimumSizeHint().width())
        more = 0 if self.stage_bar.more_button.isHidden() else self.stage_bar.more_button.sizeHint().width()
        return (self.width() - margins.left() - margins.right() - 2 * row.spacing()
                - 2 * side - more)

    def set_window_inset(self, inset: int) -> None:
        """给系统画在左上角的窗口按钮让出 ``inset``；0 表示不用让。"""
        if inset == self._inset:
            return
        self._inset = inset
        side = theme_module.SPACE["lg"]
        # 边距是物理的左右，从右到左的界面里不镜像；红绿灯也一直在左边。
        self.layout().setContentsMargins(max(side, inset), 0, side, 0)

    def _tail_need(self, *, brief: bool) -> int:
        """右段要多宽：运行状态按它的下限算，主按钮按长句或短句算，其余按完整宽度算。"""
        need, tail = 0, self.tail.layout()
        for index in range(tail.count()):
            widget = tail.itemAt(index).widget()
            if widget is None or widget.isHidden():
                continue
            if widget is self.run_status:
                need += max(widget.minimumSizeHint().width(), widget.minimumWidth())
            elif widget is not self.header_actions_bar:
                need += min(widget.sizeHint().width(), widget.maximumWidth())
            else:
                need += self._actions_width(brief=brief)
        return need

    def _actions_width(self, *, brief: bool) -> int:
        row = self.header_actions_bar.layout()
        shown = [button.width_for(brief) if isinstance(button, ActionButton)
                 else button.sizeHint().width()
                 for button in (self.start_button, self.pause_button, self.stage_action_button)
                 if not button.isHidden()]
        return (row.contentsMargins().left() + sum(shown)
                + row.spacing() * max(0, len(shown) - 1))

    def _share_room(self) -> None:
        """右段放不下、左边又有空位时，步骤往左让一点，好让主按钮把话说完。

        让位的次序：步骤后面的提示、主按钮整句换成短的、步骤只写序号，最后才压书名。
        运行状态的文字一直在变，只按它的下限算，步骤才不会跟着进度晃动。
        """
        row, margins = self.layout(), self.layout().contentsMargins()
        room = self.width() - margins.left() - margins.right() - 2 * row.spacing()
        beside = self.back_button.sizeHint().width() + theme_module.SPACE["sm"]
        steps = not self.stage_bar.isHidden()        # 翻译社的成员按自己的规则收起
        # 按完整的书名算：省略标签报的宽度是省略以后的，拿来用会越算越窄。
        title = min(self.TITLE_ROOM[0], self.title_label.fontMetrics().horizontalAdvance(
            self.title_label.fullText()) + 1)
        spare = (room - beside - title
                 - (self.stage_bar.full_width() if steps else self.middle.sizeHint().width()))
        brief = spare < self._tail_need(brief=False)
        need = self._tail_need(brief=brief)
        tight = steps and spare < need
        for button in (self.start_button, self.stage_action_button):
            button.set_brief(brief, hold=steps)
        self.stage_bar.set_quiet(spare < need + self.stage_bar.hint_width())
        self.stage_bar.set_tight(tight)
        room -= self.middle.sizeHint().width()
        if room <= 0:
            return
        if tight:
            title = min(title, self.TITLE_ROOM[1], max(self.TITLE_LEAST, room - beside - need))
        self.title_label.setMinimumWidth(title)
        tail = max(room // 2, min(need, room - self.lead.sizeHint().width()),
                   min(need, room - beside - title) if steps else 0)
        shares = (1, 1) if tail <= room // 2 else (room - tail, tail)
        if (row.stretch(0), row.stretch(2)) != shares:
            row.setStretch(0, shares[0])
            row.setStretch(2, shares[1])

    def event(self, event) -> bool:
        if event.type() == event.Type.LayoutRequest:
            self._share_room()
        return super().event(event)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt naming
        self._share_room()
        super().resizeEvent(event)
        self.progress.setGeometry(0, self.height() - self.progress.height(),
                                  self.width(), self.progress.height())
        self.progress.raise_()
        self.roomChanged.emit()

    def sync_emphasis(self, *, secondary: bool) -> None:
        """一屏一个实心按钮：别处已有主按钮时（待确认的译法），这里都退成灰的。"""
        last = self.stage_action_button
        for button, quiet in ((self.start_button, secondary or not last.isHidden()),
                              (last, secondary)):
            kind = "secondary" if quiet else "primary"
            if button.property("kind") != kind:
                style_module.set_button(button, kind)
