"""任务库页：页头、继续上次的工作、封面网格 / 表格、底部提示。

两条版式规则，别的都从它们来：

* 内容区里所有东西的左边、右边各落在同一条线上（:data:`MARGIN`）；
* 一屏只有一个实心按钮：页头的「导入」。

选中状态只有一份，在 :attr:`HomeView.table` 的选择模型里；卡片只是把它画出来，
所以切换视图不丢选择。
"""
from __future__ import annotations

from bisect import bisect_right
from contextlib import contextmanager
from pathlib import Path

from PySide6.QtCore import (QEvent, QItemSelection, QItemSelectionModel, QPoint, QRect, QRectF,
                            QSize, QTimer, Qt, Signal)
from PySide6.QtGui import QGuiApplication, QKeySequence, QPainter
from PySide6.QtWidgets import (
    QAbstractItemView, QFrame, QHBoxLayout, QHeaderView, QLabel, QMenu, QPushButton,
    QScrollArea, QSizePolicy, QStackedWidget, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from folith.application.next_step import next_step_for_row

from . import adapter, components, i18n, icons, library_card, library_cover, library_text
from . import platform_ui, transitions, update_pill, xliff_io
from . import style as style_module
from . import theme as theme_module
from .library_card import TaskCard
from .library_controls import (DropFrame, GridPage, LeadLabel, LibrarySkeleton, TableRows, TextPicker,
                               ViewToggle)
from .library_sidebar import LibrarySidebar

#: 内容区左右两条线离边缘的距离（px）。
MARGIN = theme_module.SPACE["xxl"]
#: 卡片之间的横向间距。
GUTTER = theme_module.SPACE["xl"]
HOME_SORTS = (("最近更新", "updated"), ("最早更新", "oldest"),
              ("按名称", "name"), ("按状态", "status"))


def sort_job_rows(rows: list, key: str) -> list:
    """首页排序。运行中的任务始终排在最前；同一键下保持原顺序（稳定排序）。"""
    rows = list(rows)
    if key == "oldest":
        rows.sort(key=lambda row: row.updated_at or "")
    elif key == "name":
        rows.sort(key=lambda row: (row.title or row.filename or "").casefold())
    elif key == "status":
        rows.sort(key=lambda row: row.status_label or "")
    else:
        rows.sort(key=lambda row: row.updated_at or "", reverse=True)
    rows.sort(key=lambda row: not row.active)
    return rows


def format_names() -> list[str]:
    """能导入的格式，按代码实际支持的来（.md 与 .markdown 是同一种）。"""
    return list(dict.fromkeys("MD" if suffix == ".markdown" else suffix.lstrip(".").upper()
                              for suffix in adapter.SOURCE_SUFFIXES))


class ContinueBlock(QWidget):
    """继续上次的工作：直接排在页面上，下面一条细线，不是一张卡。"""

    COVER_WIDTH = 84
    PAD_TOP, PAD_BOTTOM = 14, 26

    activated = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(MARGIN, self.PAD_TOP, MARGIN, self.PAD_BOTTOM)
        row.setSpacing(theme_module.SPACE["xl"] - 2)
        self.cover = library_cover.BookCover()
        self.cover.setFixedSize(self.COVER_WIDTH, round(self.COVER_WIDTH * library_cover.ASPECT))
        row.addWidget(self.cover, 0, Qt.AlignmentFlag.AlignVCenter)
        # Attach before filling: see tests/qt_layout_item_wrapper_test.py (SIGSEGV).
        text = QVBoxLayout()
        row.addLayout(text, 1)
        text.setSpacing(theme_module.SPACE["xs"])
        text.addStretch(1)
        self.caption = LeadLabel(i18n.tr('继续上次的工作'))
        self.caption.setObjectName("libraryMeta")
        self.title = LeadLabel("")
        self.title.setObjectName("continueName")
        self.meta = LeadLabel("")
        self.meta.setObjectName("libraryMeta")
        self.progress = components.ProgressLine(0, track="library-line")
        self.progress.setFixedHeight(TaskCard.BAR_HEIGHT)
        for widget in (self.caption, self.title, self.meta):
            text.addWidget(widget)
        text.addSpacing(theme_module.SPACE["xs"])
        bar = QHBoxLayout()
        text.addLayout(bar)
        bar.addWidget(self.progress, 3)
        bar.addStretch(2)
        text.addStretch(1)
        self.button = QPushButton("")
        style_module.set_button(self.button, "secondary")
        self.button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.button.clicked.connect(self.activated)
        row.addWidget(self.button, 0, Qt.AlignmentFlag.AlignVCenter)

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        if self.cover.isVisible():
            library_cover.paint_shadow(painter, QRectF(self.cover.geometry()))
        line = theme_module.qcolor(theme_module.tokens(style_module.current_theme())["library-line"])
        painter.fillRect(QRect(MARGIN, self.height() - 1, self.width() - 2 * MARGIN, 1), line)
        painter.end()

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if (self.cover.isVisible() and event.button() == Qt.MouseButton.LeftButton
                and self.cover.geometry().contains(event.position().toPoint())):
            self.activated.emit()
        super().mouseDoubleClickEvent(event)


class HomeView(QWidget):
    """任务库。侧栏也在这里建好，由窗口通过 :meth:`take_sidebar` 拿去放到页面栈左边。"""

    #: #654: below this many tasks every card is materialized (normal libraries);
    #: above it only the rows near the viewport are, and hidden pages release them.
    CARD_VIRTUALIZE_MIN = 48

    importRequested = Signal()
    openRequested = Signal(str)
    openStepRequested = Signal(str, str)
    checkRequested = Signal(str)
    deleteRequested = Signal(str)
    refreshRequested = Signal()
    #: 侧栏「任务库」：从项目页回到任务库。
    tasksRequested = Signal()
    manageProjectsRequested = Signal()
    moveToProjectRequested = Signal(list)
    privacyModeToggled = Signal(bool)
    privacyBadgeClicked = Signal()
    settingsRequested = Signal()
    connectionRequested = Signal()          # 侧栏连接状态：打开逐项状态的浮窗
    #: 文档被拖进来、且至少有一个格式能导入（只带能导入的路径）。
    filesDropped = Signal(list)
    dropRejected = Signal(str)

    COLUMNS = ("文档", "状态", "语言", "段落", "更新时间")
    SIDEBAR_WIDTH = LibrarySidebar.WIDTH
    #: 页头高度；macOS 上它就是窗口顶部可拖动的那一条。
    HEADER_HEIGHT = 64
    #: 封面最窄多少（px）：列数 = 可用宽度放得下几本这么宽的，再把余下的宽度分给每本。
    COVER_MIN = 150
    #: 两行卡片之间（一行的进度条到下一行封面）的距离。
    ROW_GAP = 28
    #: 表格的文字与内容线对齐：表格往外多伸出一个单元格内边距。
    CELL_PAD = theme_module.SPACE["sm"]

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._rows: list = []
        self._loaded = False
        self._loading = False
        self._status_override = ""
        self._status_key = ""
        self._engine_problem = ""
        self._projects: list[dict] = []
        self._view_mode = "cards"
        self._continue_job_id = ""
        self._continue_next_target = ""
        self._drop_skipped: list[str] = []
        self._menu: QMenu | None = None
        #: 网格：任务号的显示顺序、各自的行数据、已经建出来的卡片。
        self._order: list[str] = []
        self._card_rows: dict[str, object] = {}
        self._cards: dict[str, TaskCard] = {}
        self._signatures: dict[str, tuple] = {}
        self._table_signature: tuple = ()
        self._current_job = ""
        self._anchor_job = ""
        self._columns = 1
        self._cover_width = 165
        self._row_tops: list[int] = []

        self._build_sidebar()
        main = QWidget()
        main.setObjectName("libraryPage")
        main.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.page = main
        # 窗口刚打开时焦点落在这里：不给任何控件画焦点框，Tab 从页头开始，方向键直接进网格。
        main.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        column = QVBoxLayout(main)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        self._build_header(column)
        self._build_body(column)
        self._build_footer(column)
        self._drop_frame = DropFrame(main)

        shell = QHBoxLayout(self)
        shell.setContentsMargins(0, 0, 0, 0)
        shell.setSpacing(0)
        shell.addWidget(self.sidebar)
        shell.addWidget(main, 1)
        self._shell = shell
        self.setAcceptDrops(True)

        self._materialize_timer = QTimer(self)
        self._materialize_timer.setSingleShot(True)
        self._materialize_timer.setInterval(0)
        self._materialize_timer.timeout.connect(self._materialize_cards)
        self._materialize_timer.timeout.connect(lambda: transitions.changed(self))
        self._sync_body()
        self._sync_footer()

    # ================= 组装 =================
    def _build_sidebar(self) -> None:
        side = LibrarySidebar()
        self.sidebar = side
        side.tasksRequested.connect(self.tasksRequested)
        side.projectsRequested.connect(self.manageProjectsRequested)
        side.groupRequested.connect(self.set_group)
        side.settingsRequested.connect(self.settingsRequested)
        side.engineClicked.connect(self._engine_clicked)
        side.privacyToggled.connect(self.privacyModeToggled)
        side.privacy_badge.clicked.connect(self.privacyBadgeClicked)
        # 窗口、脚本和测试按这些名字找控件。
        self.tasks_button = side.tasks_button
        self.manage_projects_button = side.projects_button
        self.group_buttons = side.group_buttons
        self.pending_badge = side.pending_badge
        self.settings_button = side.settings_button
        self.engine_card = side.engine
        self.engine_label = side.engine.label
        self.engine_dot = side.engine.dot
        self.privacy_control = side.privacy_control
        self.privacy_badge = side.privacy_badge
        update_pill.install(self, side.footer_layout)

    def _build_header(self, column: QVBoxLayout) -> None:
        self.header = QWidget()
        self.header.setObjectName("transparent")
        self.header.setFixedHeight(self.HEADER_HEIGHT)
        column.addWidget(self.header)
        row = QHBoxLayout(self.header)
        row.setContentsMargins(MARGIN, 0, MARGIN, 0)
        row.setSpacing(theme_module.SPACE["md"])
        self.title_label = style_module.PreferredElideLabel(i18n.tr('任务库'))
        self.title_label.setObjectName("libraryTitle")
        row.addWidget(self.title_label)
        row.addStretch(1)
        self.search_edit = components.SearchBar(i18n.tr('搜索'), shortcut_scope=self)
        self.search_edit.setProperty("library", "true")
        self.search_edit.setAccessibleDescription(i18n.tr('搜索任务：文档名、状态、语言…'))
        self.search_edit.setMinimumWidth(130)
        self.search_edit.setMaximumWidth(220)
        self.search_edit.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.search_edit.textChanged.connect(self._apply_filter)
        row.addWidget(self.search_edit, 6)
        self.view_switch = ViewToggle()
        self.view_switch.set_value(self._view_mode)
        self.view_switch.changed.connect(self._set_view_mode)
        row.addWidget(self.view_switch)
        self.import_button = QPushButton(i18n.tr('导入'))
        style_module.set_button(self.import_button, "primary")
        self.import_button.setIcon(icons.icon("plus", 15, "text-on-accent", stroke=2.0))
        self.import_button.setIconSize(QSize(15, 15))
        self.import_button.setToolTip(i18n.tr('导入文档'))
        self.import_button.setAccessibleDescription(i18n.tr('导入文档'))
        self.import_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.import_button.clicked.connect(self.importRequested)
        row.addWidget(self.import_button)
        #: 内容滚到页头下面时才出现的一条线。
        self.header_line = QFrame(self.header)
        self.header_line.setObjectName("libraryLine")
        self.header_line.hide()

    def _build_top_panel(self) -> QWidget:
        """继续区 + 列表标题行。卡片视图里随内容滚动，表格视图里停在表格上方。"""
        panel = QWidget()
        panel.setObjectName("transparent")
        column = QVBoxLayout(panel)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        self.continue_card = ContinueBlock()
        self.continue_card.activated.connect(self._open_continue)
        self.continue_card.hide()
        self.continue_paper = self.continue_card.cover
        self.continue_title = self.continue_card.title
        self.continue_meta = self.continue_card.meta
        self.continue_button = self.continue_card.button
        column.addWidget(self.continue_card)
        self.list_head = QWidget()
        self.list_head.setObjectName("transparent")
        self.list_head.setFixedHeight(self.HEAD_HEIGHT)
        column.addWidget(self.list_head)
        row = QHBoxLayout(self.list_head)
        row.setContentsMargins(MARGIN, theme_module.SPACE["sm"], MARGIN, 0)
        row.setSpacing(theme_module.SPACE["lg"])
        self.scope_label = LeadLabel("")
        self.scope_label.setObjectName("libraryScope")
        row.addWidget(self.scope_label, 1)
        self.project_filter = TextPicker()
        self.project_filter.addItem(i18n.tr('全部项目'), "")
        self.project_filter.setToolTip(i18n.tr('按项目筛选任务'))
        self.project_filter.setAccessibleName(i18n.tr('按项目筛选任务'))
        self.project_filter.currentIndexChanged.connect(self._apply_filter)
        self.project_filter.hide()
        row.addWidget(self.project_filter)
        self.sort_box = TextPicker()
        for label, key in HOME_SORTS:
            self.sort_box.addItem(i18n.tr(label), key)
        self.sort_box.setToolTip(i18n.tr('任务排序'))
        self.sort_box.setAccessibleName(i18n.tr('任务排序'))
        self.sort_box.currentIndexChanged.connect(self._apply_filter)
        row.addWidget(self.sort_box)
        return panel

    HEAD_HEIGHT = 52

    def _build_body(self, column: QVBoxLayout) -> None:
        self.stack = QStackedWidget()
        # 全局 QSS 给页面栈铺 bg-page；这里透明，露出内容区的纯色底。
        self.stack.setObjectName("transparent")
        column.addWidget(self.stack, 1)
        self.top_panel = self._build_top_panel()

        # ---- 首次载入：骨架 ----
        self.loading_page = QWidget()
        self.loading_page.setObjectName("transparent")
        self._skeleton = components.SkeletonPanel(
            self.stack, (), self, view=LibrarySkeleton(self, accessible_name=i18n.tr('正在载入任务…')))

        #: 下面还有内容时，底部那行上方的细线（与页头下面那条对称）。
        self.footer_line = QFrame(self.stack)
        self.footer_line.setObjectName("libraryLine")
        self.footer_line.hide()

        # ---- 封面网格 ----
        self.card_page = GridPage()
        self.card_scroll = QScrollArea()
        self.card_scroll.setWidgetResizable(True)
        self.card_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self.card_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.card_scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.card_scroll.viewport().setAutoFillBackground(False)
        self.card_scroll.setWidget(self.card_page)
        self.card_scroll.viewport().installEventFilter(self)
        self.card_page.installEventFilter(self)
        self.card_scroll.verticalScrollBar().valueChanged.connect(self._scrolled)
        self.card_scroll.verticalScrollBar().rangeChanged.connect(lambda *_: self._sync_lines())
        self.top_panel.setParent(self.card_page)

        # ---- 表格 ----
        self.table_page = QWidget()
        self.table_page.setObjectName("transparent")
        self._table_column = QVBoxLayout(self.table_page)
        self._table_column.setContentsMargins(0, 0, 0, 0)
        self._table_column.setSpacing(0)
        self._table_holder = QHBoxLayout()
        self._table_column.addLayout(self._table_holder, 1)
        self.table = self._build_table()
        self._table_holder.addWidget(self.table)
        self.table.verticalScrollBar().rangeChanged.connect(lambda *_: self._sync_table_margins())
        self._sync_table_margins()

        # ---- 筛选后没有结果 / 读取失败 ----
        self.empty_page = QWidget()
        self.empty_page.setObjectName("transparent")
        self._empty_column = QVBoxLayout(self.empty_page)
        self._empty_column.setContentsMargins(MARGIN, 0, MARGIN, 0)
        self._empty_column.setSpacing(theme_module.SPACE["sm"])
        self.empty_title = LeadLabel("")
        self.empty_title.setObjectName("libraryScope")
        self.empty_hint = QLabel("")
        self.empty_hint.setObjectName("libraryMeta")
        self.empty_hint.setWordWrap(True)
        self.empty_hint.setTextFormat(Qt.TextFormat.PlainText)
        self.empty_button = QPushButton("")
        style_module.set_button(self.empty_button, "secondary")
        self.empty_button.clicked.connect(self._empty_action)
        self._empty_column.addWidget(self.empty_title)
        self._empty_column.addWidget(self.empty_hint)
        self._empty_column.addSpacing(theme_module.SPACE["xs"])
        self._empty_column.addWidget(self.empty_button, 0, Qt.AlignmentFlag.AlignLeft)
        self._empty_column.addStretch(1)

        # ---- 一个任务都没有：虚线大拖放区 ----
        self.empty_state = QWidget()
        self.empty_state.setObjectName("transparent")
        hero = QVBoxLayout(self.empty_state)
        hero.setContentsMargins(MARGIN, theme_module.SPACE["sm"], MARGIN, MARGIN)
        self.drop_tile = components.DropTile(" · ".join(format_names()),
                                             title=i18n.tr('把文档拖到这里'))
        self.drop_tile.clicked.connect(self.importRequested)
        self.drop_tile.stateChanged.connect(self._sync_footer)
        hero.addWidget(self.drop_tile)

        for page in (self.loading_page, self.card_scroll, self.table_page,
                     self.empty_page, self.empty_state):
            self.stack.addWidget(page)

    def _build_table(self) -> QTableWidget:
        table = QTableWidget(0, len(self.COLUMNS))
        table.setObjectName("libraryTable")
        table.setHorizontalHeaderLabels([i18n.tr(name) for name in self.COLUMNS])
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setShowGrid(False)
        # Tab 离开表格，不在单元格之间走（方向键才是）。
        table.setTabKeyNavigation(False)
        table.verticalHeader().setVisible(False)
        table.verticalHeader().setDefaultSectionSize(theme_module.CONTROL["row"])
        header = table.horizontalHeader()
        header.setFixedHeight(theme_module.CONTROL["header"])
        header.setHighlightSections(False)
        header.setMinimumSectionSize(40)
        # 只有文档名伸展：其余按内容收窄，多出来的宽度全部留给最长的那一列。
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for index in range(1, len(self.COLUMNS)):
            header.setSectionResizeMode(index, QHeaderView.ResizeMode.ResizeToContents)
        left = Qt.AlignmentFlag.AlignLeading | Qt.AlignmentFlag.AlignVCenter
        right = Qt.AlignmentFlag.AlignTrailing | Qt.AlignmentFlag.AlignVCenter
        for index in range(len(self.COLUMNS)):
            table.horizontalHeaderItem(index).setTextAlignment(right if index in (3, 4) else left)
        table.setItemDelegate(TableRows(table, self.CELL_PAD))
        table.itemSelectionChanged.connect(self._selection_changed)
        # Qt 在 FocusIn 之后才设置 currentIndex：这里补一次，保证"键盘进来就有选中行"
        table.currentCellChanged.connect(lambda *_args: self._select_current_row_for_keyboard())
        table.doubleClicked.connect(lambda _index: self._open_selected())
        table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        table.customContextMenuRequested.connect(self._table_menu)
        table.installEventFilter(self)
        return table

    def _sync_table_margins(self) -> None:
        """表格往两边各多伸一个单元格内边距，文字就落在内容线上；滚动条放在右边距里。"""
        bar = self.table.verticalScrollBar()
        shown = bar.sizeHint().width() if bar.maximum() > bar.minimum() else 0
        edge = MARGIN - self.CELL_PAD
        with_bar = max(0, edge - shown)
        rtl = self.layoutDirection() == Qt.LayoutDirection.RightToLeft
        self._table_holder.setContentsMargins(with_bar if rtl else edge, 0,
                                              edge if rtl else with_bar, 0)

    def _build_footer(self, column: QVBoxLayout) -> None:
        self.footer = QWidget()
        self.footer.setObjectName("transparent")
        self.footer.setFixedHeight(48)
        column.addWidget(self.footer)
        row = QHBoxLayout(self.footer)
        row.setContentsMargins(MARGIN, 0, MARGIN, 0)
        row.setSpacing(theme_module.SPACE["sm"])
        self.status_label = LeadLabel("")
        self.status_label.setObjectName("libraryHint")
        row.addWidget(self.status_label, 1)
        self.move_button = QPushButton(i18n.tr('移动到项目…'))
        self.delete_button = QPushButton(i18n.tr('删除任务'))
        self.clear_button = QPushButton(i18n.tr('取消选择'))
        for button, kind, action in ((self.clear_button, "secondary", self.clear_selection),
                                     (self.move_button, "secondary", self._move_selected),
                                     (self.delete_button, "danger", self._delete_selected)):
            style_module.set_button(button, kind)
            button.clicked.connect(lambda _checked=False, run=action: run())
            button.hide()
            row.addWidget(button)

    # ================= 侧栏（窗口级导航） =================
    def take_sidebar(self) -> QWidget:
        """把侧栏交给窗口，放在整个页面栈左侧：任务库、项目页都看得到它。"""
        self._shell.removeWidget(self.sidebar)
        return self.sidebar

    def set_top_inset(self, inset: int) -> None:
        """macOS 上系统按钮占的高度：侧栏的内容排在它下面。"""
        self.sidebar.set_top_inset(inset)

    def set_pending_badge(self, count: int) -> None:
        """侧栏「项目」上的待确认术语数；0 时不显示。"""
        self.sidebar.set_pending(count)
        # 这个数和各任务的原文语言来自同一次后台读取：读完了，封面上的语言方向也有了。
        self._refresh_pairs()

    def set_current_nav(self, name: str) -> None:
        """点亮当前页对应的侧栏项（``tasks`` / ``projects``）。"""
        self.sidebar.set_position(name)

    def set_group(self, key: str) -> None:
        """只看一种状态的任务（:data:`library_text.GROUPS`）；空串 = 全部。"""
        key = key if key in library_text.GROUPS else ""
        self.sidebar.set_position("tasks", key)
        if not key:
            # 「任务库」= 看全部：搜索和项目筛选也一起放开，免得以为任务少了。
            with self._quiet(self.project_filter):
                self.project_filter.setCurrentIndex(0)
            self.search_edit.clear()
        self._status_key = key
        self.card_scroll.verticalScrollBar().setValue(0)
        self._apply_filter()

    def group(self) -> str:
        return self._status_key

    def _engine_clicked(self) -> None:
        if self._engine_problem:
            self.settingsRequested.emit()
        else:
            self.connectionRequested.emit()

    def set_engine_problem(self, problem: str, model_label: str = "") -> None:
        """模型没配好：平时只有左下角这一句，导入不拦，开始翻译时再引导去配置。"""
        self._engine_problem = str(problem or "")
        if problem:
            self.engine_card.show_state(i18n.tr('配置翻译模型'), "warn",
                                        i18n.tr("尚未配置可用的模型连接：{v0}。", v0=problem))
        else:
            self.engine_card.show_state(model_label or i18n.tr('配置翻译模型'),
                                        "ok" if model_label else "muted")

    def set_connection_overview(self, overview: dict, title: str = "") -> None:
        """显示最严重的那一条；配置本身不完整时由 :meth:`set_engine_problem` 说。"""
        if self._engine_problem:
            return
        from . import connection_status

        summary = connection_status.describe(overview)
        self.engine_card.show_state(title or summary, {
            "ok": "ok", "danger": "error", "warning": "warn"}.get(overview.get("tone"), "muted"),
            "\n".join(dict.fromkeys(part for part in (title, summary) if part)))

    # ================= 拖放 =================
    @staticmethod
    def _dropped_paths(event) -> list[str]:
        mime = event.mimeData()
        if not mime.hasUrls():
            return []
        return [url.toLocalFile() for url in mime.urls() if url.isLocalFile()]

    @staticmethod
    def _importable(path: str) -> bool:
        return path.lower().endswith((*adapter.SOURCE_SUFFIXES, *xliff_io.BILINGUAL_SUFFIXES))

    def dragEnterEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        paths = self._dropped_paths(event)
        if not paths:
            event.ignore()
            return
        good = [path for path in paths if self._importable(path)]
        if good:
            self.drop_tile.set_ready(len(good))
        else:
            self.drop_tile.set_reject(paths)
        event.acceptProposedAction()

    def dragMoveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        event.acceptProposedAction()

    def dragLeaveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self.drop_tile.set_idle()
        super().dragLeaveEvent(event)

    def dropEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        from ..application.job_config import GUI_DEFERRED_TABULAR_SUFFIXES  # noqa: PLC0415
        from . import import_completion  # noqa: PLC0415

        paths = self._dropped_paths(event)
        good = [path for path in paths if self._importable(path)]
        deferred_paths = [
            path for path in paths
            if Path(path).suffix.lower() in GUI_DEFERRED_TABULAR_SUFFIXES
        ]
        self._drop_skipped = [Path(path).name for path in paths if not self._importable(path)]
        event.acceptProposedAction()
        if not good:
            if deferred_paths:
                self.dropRejected.emit(import_completion.deferred_tabular_notice())
            self.drop_tile.show_result([], [], self._drop_skipped)
            return
        self.drop_tile.set_busy(len(good))
        self.filesDropped.emit(good + deferred_paths)

    def show_drop_result(self, imported: list[str], failed: list[str]) -> None:
        self.drop_tile.show_result(imported, failed, self._drop_skipped)

    # ================= 数据 =================
    @staticmethod
    @contextmanager
    def _quiet(*widgets):
        for widget in widgets:
            widget.blockSignals(True)
        try:
            yield
        finally:
            for widget in widgets:
                widget.blockSignals(False)

    def begin_loading(self) -> None:
        """窗口开始后台读列表：只在第一次还没有内容时显示骨架。"""
        self._loading = True
        if not self._loaded:
            self._sync_body()
            self._skeleton.begin()

    def set_rows(self, rows: list) -> None:
        self._rows = list(rows)
        self._loaded, self._loading = True, False
        # A finished read replaces the "loading" line; an empty library is not a failed read.
        self._status_override = ""
        self.sidebar.set_counts(len(self._rows), library_text.group_counts(self._rows))
        self._apply_filter()
        self._skeleton.finish()
        transitions.changed(self)

    def set_projects(self, projects: list[dict]) -> None:
        current = self.project_filter.currentData() or ""
        self._projects = list(projects)
        with self._quiet(self.project_filter):
            self.project_filter.clear()
            self.project_filter.addItem(i18n.tr('全部项目'), "")
            for project in projects:
                self.project_filter.addItem(self._project_name(project),
                                            project.get("project_id") or "")
            index = self.project_filter.findData(current)
            self.project_filter.setCurrentIndex(index if index >= 0 else 0)
        # 只有系统自带的「未分类」时没什么可筛，不占地方。
        self.project_filter.setVisible(any(not project.get("is_system") for project in projects))
        self.project_filter.updateGeometry()

    @staticmethod
    def _project_name(project: dict) -> str:
        if project.get("is_system"):
            return i18n.tr('未分类')
        return str(project.get("name") or i18n.tr("未命名项目"))

    def set_status(self, text: str) -> None:
        """底部那行：有消息时显示消息（读取失败之类），没有就回到导入提示。"""
        self._status_override = str(text or "")
        if text and self._loading and not self._loaded:
            self._loaded = True          # 第一次读取就失败：不能让骨架一直呼吸下去
            self._sync_body()
        self._loading = False if not text else self._loading
        self._sync_footer()
        self._skeleton.finish()

    def _filtered_rows(self) -> list:
        project = self.project_filter.currentData() or ""
        rows = self._rows if not project else [
            row for row in self._rows if (row.project_id or "") == project]
        words = self.search_edit.text().strip().casefold().split()
        if not words:
            return list(rows)
        # 所有词都要命中：文档名、状态（界面上的说法和内部的说法都认）、语言、项目、任务号。
        names = {self.project_filter.itemData(index): self.project_filter.itemText(index)
                 for index in range(1, self.project_filter.count())}
        matched = []
        for row in rows:
            haystack = " ".join((
                row.title, row.filename or "", row.status_label or "", row.progress_label or "",
                library_text.status_of(row).text, row.target_lang or "",
                library_text.language_pair(row), row.job_id,
                names.get(row.project_id or "", ""))).casefold()
            if all(word in haystack for word in words):
                matched.append(row)
        return matched

    def _visible_rows(self) -> list:
        rows = [row for row in self._filtered_rows()
                if library_text.in_group(row, self._status_key)]
        return sort_job_rows(rows, self.sort_box.currentData() or "updated")

    def _is_filtered(self) -> bool:
        return bool(self._status_key or self.search_edit.text().strip()
                    or self.project_filter.currentData())

    def _apply_filter(self, *_args) -> None:
        rows = self._visible_rows()
        self.sidebar.refresh_brand()
        self.scope_label.setText(i18n.tr('搜索结果') if self.search_edit.text().strip()
                                 else library_text.group_label(self._status_key))
        self._refresh_continue()
        self._fill_table(rows)
        self._fill_cards(rows)
        self._sync_body(rows)
        self._selection_changed()

    # ================= 显示哪一页 =================
    def _sync_body(self, rows: list | None = None) -> None:
        rows = self._visible_rows() if rows is None else rows
        failed = self._loaded and not self._rows and bool(self._status_override)
        if not self._loaded:
            page = self.loading_page
        elif failed:
            page = self.empty_page
            self._show_empty(i18n.tr('没能读取任务列表'), self._status_override, i18n.tr('重试'))
        elif not self._rows:
            page = self.empty_state
        elif not rows:
            page = self.empty_page
            self._show_empty(i18n.tr('没有符合条件的任务'), "", i18n.tr('查看全部任务'))
        else:
            page = self.card_scroll if self._view_mode == "cards" else self.table_page
        self._place_top_panel(page)
        self.top_panel.setVisible(page is not self.empty_state and not failed)
        # 一个任务都没有时没有东西可搜、可切换。
        for widget in (self.search_edit, self.view_switch):
            widget.setVisible(bool(self._rows) or not self._loaded)
        if self.stack.currentWidget() is not page:
            self.stack.setCurrentWidget(page)
            if self._skeleton.visible():
                self._skeleton.raise_()
        self._sync_lines()

    def _show_empty(self, title: str, hint: str, action: str) -> None:
        self.empty_title.setText(title)
        self.empty_hint.setText(hint)
        self.empty_hint.setVisible(bool(hint))
        self.empty_button.setText(action)

    def _empty_action(self) -> None:
        if self._rows:
            self.set_group("")
        else:
            self._loaded = False
            self.refreshRequested.emit()

    def _place_top_panel(self, page: QWidget) -> None:
        host = {self.table_page: self.table_page, self.empty_page: self.empty_page}.get(
            page, self.card_page)
        if self.top_panel.parentWidget() is not host:
            for layout in (self._table_column, self._empty_column):
                layout.removeWidget(self.top_panel)
            self.top_panel.hide()          # before re-parenting (see segment_assist._clear)
            self.top_panel.setParent(host)
            if host is self.table_page:
                self._table_column.insertWidget(0, self.top_panel)
            elif host is self.empty_page:
                self._empty_column.insertWidget(0, self.top_panel)
        # 筛选没结果的那一页自己有左右边距，标题行不再加一遍。
        inner = 0 if host is self.empty_page else MARGIN
        self.list_head.layout().setContentsMargins(inner, theme_module.SPACE["sm"], inner, 0)
        if host is self.card_page:
            self.top_panel.show()
            self._layout_cards()

    def _scrolled(self, _value: int) -> None:
        self._sync_lines()
        self._schedule_materialize()

    def _sync_lines(self) -> None:
        """滚动边缘的细线：上面 / 下面还有没露出来的内容时才画。"""
        bar = self.card_scroll.verticalScrollBar()
        cards = self.stack.currentWidget() is self.card_scroll
        self.header_line.setVisible(cards and bar.value() > 0)
        self.footer_line.setVisible(cards and bar.value() < bar.maximum())
        self.footer_line.setGeometry(0, self.stack.height() - 1, self.stack.width(), 1)
        self.footer_line.raise_()

    # ================= 继续上次的工作 =================
    def _continue_candidate(self):
        """最近更新的、还没交付也没出错的任务（运行中的优先）。"""
        candidates = [row for row in self._rows
                      if not row.snapshot_version and not library_text.is_unreadable(row)
                      and not library_text.in_group(row, "delivered")]
        return sort_job_rows(candidates, "updated")[0] if candidates else None

    #: 窗口矮于这个高度时，表格视图不放继续区（它不随表格滚动，会把表格挤没）。
    CONTINUE_TABLE_HEIGHT = 640

    def _refresh_continue(self) -> None:
        row = self._continue_candidate()
        # 搜索或筛选时它会和结果打架：只在看全部时出现。
        show = (row is not None and not self._is_filtered()
                and (self._view_mode == "cards" or self.height() >= self.CONTINUE_TABLE_HEIGHT))
        self.continue_card.setVisible(show)
        if not show:
            self._continue_job_id = self._continue_next_target = ""
            return
        self._continue_job_id = row.job_id
        step = next_step_for_row(row)
        self._continue_next_target = step["target"]
        self.continue_card.setProperty("nextTarget", step["target"])
        self.continue_button.setProperty("nextTarget", step["target"])
        title, status = library_text.book_title(row), library_text.status_of(row)
        self.continue_paper.setVisible(len(self._rows) > 1 or self._view_mode == "table")
        self.continue_paper.set_book(row.job_id, title, library_text.book_format(row))
        self.continue_title.setText(title)
        self.continue_meta.setText(" · ".join(part for part in (
            library_text.segments_text(row),
            status.text if row.active else status.detail or status.text) if part))
        self.continue_card.progress.setVisible(status.percent is not None)
        if status.percent is not None:
            self.continue_card.progress.set_token(status.token)
            self.continue_card.progress.set_value(status.percent)
        self.continue_button.setText(self._step_label(row))
        self.continue_button.setAccessibleDescription(title)

    @staticmethod
    def _step_label(row) -> str:
        if row.active:
            return i18n.tr('查看')
        return {"review": lambda: i18n.tr('继续审校'), "delivery": lambda: i18n.tr('前往交付')}.get(
            next_step_for_row(row)["target"], lambda: i18n.tr('打开'))()

    def _open_continue(self) -> None:
        if not self._continue_job_id:
            return
        page = {"review": "review", "delivery": "deliver"}.get(self._continue_next_target, "")
        if page:
            self.openStepRequested.emit(self._continue_job_id, page)
        else:
            self.openRequested.emit(self._continue_job_id)

    # ================= 表格 =================
    def _fill_table(self, rows: list) -> None:
        theme = style_module.current_theme()
        values = [(row.job_id, library_text.book_title(row), library_text.status_of(row),
                   library_text.language_pair(row) or "—",
                   f"{row.segment_count:,}" if row.segment_count else "—",
                   library_text.stamp_text(row.updated_at) or "—", row.title) for row in rows]
        signature = (theme, theme_module.accent(), i18n.language(), tuple(values))
        if signature == self._table_signature:
            return
        self._table_signature = signature
        kept = self.selected_job_ids()
        tokens = theme_module.tokens(theme)
        ink, soft = (theme_module.qcolor(tokens[name]) for name in ("library-ink", "library-ink-3"))
        start = Qt.AlignmentFlag.AlignLeading | Qt.AlignmentFlag.AlignVCenter
        end = Qt.AlignmentFlag.AlignTrailing | Qt.AlignmentFlag.AlignVCenter
        table = self.table
        with self._quiet(table, table.selectionModel()):
            table.setRowCount(len(values))
            for index, (job_id, title, status, pair, count, stamp, filename) in enumerate(values):
                for column, text in enumerate((title, status.text, pair, count, stamp)):
                    item = table.item(index, column)
                    if item is None:
                        item = QTableWidgetItem()
                        item.setTextAlignment(end if column in (3, 4) else start)
                        if column == 0:
                            font = item.font()
                            font.setWeight(font.Weight.DemiBold)
                            item.setFont(font)
                        table.setItem(index, column, item)
                    item.setText(text)
                    item.setForeground(ink if column == 0
                                       else theme_module.qcolor(tokens[status.token]) if column == 1
                                       else soft)
                table.item(index, 0).setData(Qt.ItemDataRole.UserRole, job_id)
                table.item(index, 0).setToolTip(filename)
                table.item(index, 1).setToolTip(status.detail)
        # 选中跟着任务走，不跟着行号走：排序变了或删掉一行，选中的还是原来那几个。
        self._select(kept)

    # ================= 封面网格 =================
    def _content_width(self) -> int:
        if self.card_scroll.isVisible():
            return self.card_scroll.width()
        # 还没显示过：滚动区的宽度是 Qt 的默认值，用整页的宽度算。
        return self.width() - (self.sidebar.width() if self.isAncestorOf(self.sidebar) else 0)

    def _measure_grid(self) -> None:
        """列数与封面宽度：整排正好铺满左右两条线之间。"""
        room = max(self.COVER_MIN, self._content_width() - 2 * MARGIN)
        self._columns = max(1, (room + GUTTER) // (self.COVER_MIN + GUTTER))
        self._cover_width = (room - GUTTER * (self._columns - 1)) // self._columns

    def skeleton_blocks(self) -> list[tuple[QRectF, float]]:
        """载入时的占位块：继续区、标题行和封面网格各在它们将来的位置上。"""
        self._measure_grid()
        full, sm, md = self._content_width(), theme_module.SPACE["xs"], theme_module.RADIUS["sm"]
        width = ContinueBlock.COVER_WIDTH
        height = round(width * library_cover.ASPECT)
        top = ContinueBlock.PAD_TOP
        text = MARGIN + width + theme_module.SPACE["xl"]
        blocks = [(QRectF(MARGIN, top, width, height), md),
                  (QRectF(text, top + height / 2 - 22, 180, 16), sm),
                  (QRectF(text, top + height / 2 + 6, 120, 12), sm)]
        top += height + ContinueBlock.PAD_BOTTOM
        blocks.append((QRectF(MARGIN, top + 22, 72, 14), sm))
        top += self.HEAD_HEIGHT + theme_module.SPACE["xs"]
        cover = self._cover_width
        for column in range(self._columns):
            x = MARGIN + column * (cover + GUTTER)
            under = top + TaskCard.cover_height(cover) + TaskCard.TEXT_GAP
            blocks += [(QRectF(x, top, cover, TaskCard.cover_height(cover)), md),
                       (QRectF(x, under + 5, cover * 0.7, 13), sm),
                       (QRectF(x, under + 28, cover * 0.45, 11), sm)]
        if self.layoutDirection() == Qt.LayoutDirection.RightToLeft:
            blocks = [(QRectF(full - rect.right(), rect.y(), rect.width(), rect.height()), radius)
                      for rect, radius in blocks]
        return blocks

    def _fill_cards(self, rows: list) -> None:
        """换一批任务：还在的卡片原地更新，不拆不重建，所以焦点和悬停都不断。"""
        self._order = [row.job_id for row in rows]
        self._card_rows = {row.job_id: row for row in rows}
        for job_id in [job_id for job_id in self._cards if job_id not in self._card_rows]:
            self._drop_card(job_id)
        for job_id, card in self._cards.items():
            self._update_card(card, self._card_rows[job_id])
        if self._current_job not in self._card_rows:
            self._current_job = self._order[0] if self._order else ""
        if self._anchor_job not in self._card_rows:
            self._anchor_job = ""
        self._layout_cards()

    def _update_card(self, card: TaskCard, row) -> None:
        pair = library_text.language_pair(row)
        signature = library_card.card_signature(row, pair)
        if self._signatures.get(row.job_id) != signature:
            self._signatures[row.job_id] = signature
            card.set_row(row, pair)

    def _refresh_pairs(self) -> None:
        if not self._rows:
            return
        for job_id, card in self._cards.items():
            self._update_card(card, self._card_rows[job_id])
        self._fill_table(self._visible_rows())

    def _top_height(self) -> int:
        """继续区 + 标题行的高度，由已知的几个数算出来，不等布局跑完。"""
        layout = self.top_panel.layout()
        layout.activate()
        return layout.sizeHint().height()

    def _layout_cards(self) -> None:
        """按已知的尺寸直接摆放：滚动区还没排好版时位置也是对的（#442）。"""
        self._measure_grid()
        full = self._content_width()
        # 滚动条占掉的那几像素落在右边距里：两条线不因为有没有滚动条而动。
        shift = self.card_scroll.viewport().x() if self.card_scroll.isVisible() else 0
        top = self._top_height()
        if self.top_panel.parentWidget() is self.card_page:
            self.top_panel.setGeometry(-shift, 0, full, top)
        tile = TaskCard.size_for(self._cover_width)
        pad = TaskCard.PAD
        pitch = tile.height() - pad.top() - pad.bottom() + self.ROW_GAP
        start = top + theme_module.SPACE["xs"] - pad.top()
        lines = (len(self._order) + self._columns - 1) // self._columns
        self._row_tops = [start + line * pitch for line in range(lines)]
        bottom = (self._row_tops[-1] + tile.height() if self._row_tops else top)
        self.card_page.setMinimumHeight(bottom + theme_module.SPACE["md"])
        self._shift, self._full = shift, full
        for index, job_id in enumerate(self._order):
            if job_id in self._cards:
                self._ensure_card(index)
        self._materialize_cards()

    def _card_position(self, index: int) -> QPoint:
        line, column = divmod(index, self._columns)
        tile = TaskCard.size_for(self._cover_width)
        x = MARGIN - TaskCard.PAD.left() + column * (self._cover_width + GUTTER)
        if self.layoutDirection() == Qt.LayoutDirection.RightToLeft:
            x = self._full - x - tile.width()
        return QPoint(x - self._shift, self._row_tops[line])

    # ---- 虚拟化（#654）：任务很多时只给视口附近的任务建卡片 ----
    def _schedule_materialize(self) -> None:
        if not self._materialize_timer.isActive():
            self._materialize_timer.start()

    def _indexes_near(self, margin: int) -> range:
        """视口上下各多 ``margin`` 像素以内的那几行（按显示顺序的下标）。"""
        height = self.card_scroll.viewport().height()
        offset = self.card_scroll.verticalScrollBar().value()
        first = max(0, bisect_right(self._row_tops, offset - margin) - 1)
        last = bisect_right(self._row_tops, offset + height + margin)
        return range(first * self._columns, min(len(self._order), last * self._columns))

    def _wanted(self) -> tuple[range, range]:
        """（马上要有卡片的, 现在应该有卡片的）：看得见的一次建齐，看不见的一行一行补。"""
        count = len(self._order)
        if not self.card_scroll.isVisible():
            # 页面没显示（工作台开着）：大任务库全部放掉，回来再建，长时间运行内存才不涨。
            everything = range(count if count <= self.CARD_VIRTUALIZE_MIN else 0)
            return everything, everything
        near = range(count) if count <= self.CARD_VIRTUALIZE_MIN \
            else self._indexes_near(max(80, self.card_scroll.viewport().height()))
        return self._indexes_near(0), near

    def _materialize_cards(self) -> None:
        if not self._row_tops:
            return
        now, wanted = self._wanted()
        keep = {self._order[index] for index in (*wanted, *now)}
        focus = self._focused_card()
        if focus is not None:
            keep.add(focus.job_id)      # 正拿着键盘焦点的那张不能回收
        for job_id in [job_id for job_id in self._cards if job_id not in keep]:
            self._drop_card(job_id)
        for index in now:
            if self._order[index] not in self._cards:
                self._ensure_card(index)
        if focus is not None and focus.job_id in self._card_rows:
            self._ensure_card(self._order.index(focus.job_id))
        later = [index for index in wanted if self._order[index] not in self._cards]
        # 先往下补（多半是往下滚），再补上面的；一次一行，不让滚动卡住。
        later.sort(key=lambda index: (index < now.start, index))
        for index in later[:self._columns]:
            self._ensure_card(index)
        if len(later) > self._columns:
            self._schedule_materialize()

    def _ensure_card(self, index: int) -> TaskCard:
        job_id = self._order[index]
        card = self._cards.get(job_id)
        if card is None:
            row = self._card_rows[job_id]
            pair = library_text.language_pair(row)
            card = TaskCard(row, pair=pair, parent=self.card_page)
            self._signatures[job_id] = library_card.card_signature(row, pair)
            card.clicked.connect(self._card_clicked)
            card.activated.connect(self._open_job)
            card.navigate.connect(self._navigate)
            card.menuRequested.connect(self.open_menu)
            card.focused.connect(self._card_focused)
            card.set_selected(job_id in set(self.selected_job_ids()))
            self._cards[job_id] = card
            if job_id == self._current_job:
                self._mark_current(card)
        card.set_cover_width(self._cover_width)
        card.move(self._card_position(index))
        if not card.isVisibleTo(self.card_page):
            card.show()
        return card

    def _drop_card(self, job_id: str) -> None:
        card = self._cards.pop(job_id)
        self._signatures.pop(job_id, None)
        if self._focused_card() is card:
            self.sort_box.setFocus(Qt.FocusReason.OtherFocusReason)
        card.hide()  # before detaching (see segment_assist._clear)
        card.setParent(None)
        card.deleteLater()

    def _focused_card(self) -> TaskCard | None:
        widget = self.window().focusWidget()
        while widget is not None and widget is not self:
            if isinstance(widget, TaskCard):
                return widget
            widget = widget.parentWidget()
        return None

    def _mark_current(self, card: TaskCard) -> None:
        """整个网格在 Tab 顺序里只占「当前这张卡 → 它的「···」」两站，跟在排序后面。"""
        card.set_current(True)
        QWidget.setTabOrder(self.sort_box, card)
        QWidget.setTabOrder(card, card.more)

    def _set_current(self, job_id: str) -> None:
        if job_id == self._current_job:
            return
        previous = self._cards.get(self._current_job)
        if previous is not None:
            previous.set_current(False)
        self._current_job = job_id
        card = self._cards.get(job_id)
        if card is not None:
            self._mark_current(card)

    # ================= 选中 =================
    def _row_of(self, job_id: str) -> int:
        try:
            return self._order.index(job_id)
        except ValueError:
            return -1

    def selected_job_ids(self) -> list[str]:
        """当前选中的任务（按列表顺序）。"""
        rows = sorted({index.row() for index in self.table.selectionModel().selectedIndexes()})
        items = (self.table.item(row, 0) for row in rows)
        return [str(item.data(Qt.ItemDataRole.UserRole)) for item in items if item is not None]

    def selected_job_id(self) -> str:
        """兼容单选用途：返回第一个选中的任务。"""
        ids = self.selected_job_ids()
        return ids[0] if ids else ""

    def _select(self, job_ids, *, current: str = "") -> None:
        model, table = self.table.selectionModel(), self.table
        wanted = set(job_ids)
        selection, last = QItemSelection(), len(self.COLUMNS) - 1
        for row in range(table.rowCount()):
            item = table.item(row, 0)
            if item is not None and item.data(Qt.ItemDataRole.UserRole) in wanted:
                selection.select(table.model().index(row, 0), table.model().index(row, last))
        model.select(selection, QItemSelectionModel.SelectionFlag.ClearAndSelect)
        if current:
            row = self._row_of(current)
            if 0 <= row < table.rowCount():
                model.setCurrentIndex(table.model().index(row, 0),
                                      QItemSelectionModel.SelectionFlag.NoUpdate)

    def select_job(self, job_id: str) -> None:
        if self._row_of(job_id) >= 0:
            self._anchor_job = job_id
            self._set_current(job_id)
            self._select([job_id], current=job_id)

    def clear_selection(self) -> None:
        self._select([])

    def _card_clicked(self, job_id: str, modifiers) -> None:
        modifiers = Qt.KeyboardModifier(modifiers)
        chosen = self.selected_job_ids()
        if modifiers & Qt.KeyboardModifier.ShiftModifier:
            self._extend_to(job_id)
            return
        self._anchor_job = job_id
        self._set_current(job_id)
        # Qt 的 Control 在 macOS 上就是 ⌘。
        if modifiers & Qt.KeyboardModifier.ControlModifier:
            chosen = [item for item in chosen if item != job_id] if job_id in chosen \
                else chosen + [job_id]
            self._select(chosen, current=job_id)
        else:
            self._select([job_id], current=job_id)

    def _extend_to(self, job_id: str) -> None:
        anchor = self._row_of(self._anchor_job or self.selected_job_id() or job_id)
        target = self._row_of(job_id)
        first, last = sorted((max(anchor, 0), max(target, 0)))
        self._anchor_job = self._order[max(anchor, 0)]
        self._set_current(job_id)
        self._select(self._order[first:last + 1], current=job_id)

    def _card_focused(self, job_id: str) -> None:
        """Tab 走进网格：还没有选中任何任务时，焦点所在的就是选中的。"""
        self._set_current(job_id)
        if not self.selected_job_ids():
            self._select([job_id], current=job_id)

    def _navigate(self, job_id: str, step: int, modifiers) -> None:
        """方向键换卡：左右一张，上下一行，Home / End 到头。顺序包含还没建出来的卡。"""
        index = self._row_of(job_id)
        if index < 0:
            return
        if abs(step) == 1000:
            target = 0 if step < 0 else len(self._order) - 1
        else:
            target = index + (step if abs(step) == 1
                              else self._columns if step > 0 else -self._columns)
            if step == 100 and target >= len(self._order) \
                    and index // self._columns < (len(self._order) - 1) // self._columns:
                target = len(self._order) - 1       # 下一行不满：落到最后一张
        if not 0 <= target < len(self._order) or target == index:
            return
        goal = self._order[target]
        modifiers = Qt.KeyboardModifier(modifiers)
        if modifiers & Qt.KeyboardModifier.ShiftModifier:
            self._extend_to(goal)
        elif modifiers & Qt.KeyboardModifier.ControlModifier:
            self._set_current(goal)                 # 只挪焦点，配合空格挑着选
        else:
            self.select_job(goal)
        self._reveal(target).setFocus(Qt.FocusReason.OtherFocusReason)

    def _reveal(self, index: int) -> TaskCard:
        card = self._ensure_card(index)
        bar = self.card_scroll.verticalScrollBar()
        height = self.card_scroll.viewport().height()
        top = 0 if index < self._columns and card.height() + self._row_tops[0] <= height \
            else card.y()
        bottom = card.y() + card.height() + theme_module.SPACE["sm"]
        if top < bar.value():
            bar.setValue(top)
        elif bottom > bar.value() + height:
            bar.setValue(bottom - height)
        return card

    def _selection_changed(self) -> None:
        ids = self.selected_job_ids()
        chosen = set(ids)
        for job_id, card in self._cards.items():
            card.set_selected(job_id in chosen)
        # 底部操作栏只为多选出现；一个任务的操作都在「···」和右键菜单里。
        many = len(ids) > 1
        if many:
            self.move_button.setText(i18n.tr("移动到项目…（{v0} 个）", v0=len(ids)))
            self.delete_button.setText(i18n.tr("删除任务（{v0} 个）", v0=len(ids)))
        for button in (self.clear_button, self.move_button, self.delete_button):
            button.setVisible(many)
        self._sync_footer()

    def _select_current_row_for_keyboard(self) -> None:
        """键盘进入表格时，把"当前行"变成"选中行"（只在还没有选中时动手）。"""
        if not self.table.hasFocus() or self.selected_job_ids():
            return
        row = max(self.table.currentRow(), 0)
        if row < self.table.rowCount():
            self.table.selectRow(row)

    # ================= 底部一行 =================
    def _sync_footer(self) -> None:
        count = len(self.selected_job_ids()) if hasattr(self, "table") else 0
        state = self.drop_tile.state()
        self._drop_frame.set_state(state if self._rows and state in ("ready", "reject") else "")
        tone = ""
        if self._status_override:
            text = self._status_override
        elif state != "idle":
            detail = " ".join(self.drop_tile.detail.text().split("\n"))
            text = " · ".join(part for part in (self.drop_tile.title.text(), detail) if part)
            tone = {"reject": "danger", "error": "danger", "warn": "warn", "done": "ok"}.get(state, "active")
        elif count > 1:
            text = i18n.tr("已选择 {v0} 个任务", v0=count)
        else:
            separator = {"zh-CN": "、", "ar": "، "}.get(i18n.language(), ", ")
            formats = separator.join(format_names())
            text = i18n.tr('拖入文档即可导入 · 支持 {v0}', v0=formats)
        self.status_label.setText(text)
        if (self.status_label.property("state") or "") != tone:
            self.status_label.setProperty("state", tone)
            style_module.repolish(self.status_label)
        # 空的任务库里，虚线区已经把这句话说过一遍了。
        empty = self._loaded and not self._rows and not self._status_override
        self.footer.setVisible(not empty)

    # ================= 操作：打开、移动、删除 =================
    def _open_job(self, job_id: str) -> None:
        self.select_job(job_id)
        self.openRequested.emit(job_id)

    def _open_selected(self) -> None:
        job_id = self.selected_job_id()
        if job_id:
            self.openRequested.emit(job_id)

    def _move_selected(self) -> None:
        ids = self.selected_job_ids()
        if ids:
            self.moveToProjectRequested.emit(ids)

    def _delete_selected(self) -> None:
        # 窗口按「当前选中的整批」处理并确认一次，发一次信号就够。
        job_id = self.selected_job_id()
        if job_id:
            self.deleteRequested.emit(job_id)

    def open_menu(self, job_id: str, position: QPoint) -> QMenu:
        """「···」、右键和菜单键都到这里。点在没选中的任务上，先只选中它。"""
        ids = self.selected_job_ids()
        if job_id not in ids:
            self.select_job(job_id)
            ids = [job_id]
        row = self._card_rows.get(job_id)
        menu = QMenu(self)
        if len(ids) == 1:
            action = menu.addAction(icons.icon("arrow-right", 16, "library-ink-2"), i18n.tr('打开'))
            action.setShortcut(platform_ui.shortcut("library_open"))
            action.triggered.connect(lambda: self._open_job(job_id))
            page = {"review": "review", "delivery": "deliver"}.get(next_step_for_row(row)["target"])
            if page and not row.active:
                action = menu.addAction(icons.icon("check-circle" if page == "review" else "upload",
                                                   16, "library-ink-2"), self._step_label(row))
                action.triggered.connect(lambda: self.openStepRequested.emit(job_id, page))
            if row.attention_count:
                action = menu.addAction(icons.icon("alert-circle", 16, "library-ink-2"), i18n.tr(
                    '查看需要处理的问题（{v0}）', v0=row.attention_count))
                action.triggered.connect(lambda: self.checkRequested.emit(job_id))
            menu.addSeparator()
        many = len(ids) > 1
        action = menu.addAction(icons.icon("folder", 16, "library-ink-2"),
                                i18n.tr("移动到项目…（{v0} 个）", v0=len(ids)) if many
                                else i18n.tr('移动到项目…'))
        action.triggered.connect(self._move_selected)
        menu.addSeparator()
        action = menu.addAction(icons.icon("trash", 16, "library-danger"),
                                i18n.tr("删除任务（{v0} 个）", v0=len(ids)) if many
                                else i18n.tr('删除任务'))
        action.setShortcut(platform_ui.shortcut("library_delete"))
        action.triggered.connect(self._delete_selected)
        for action in menu.actions():
            action.setShortcutVisibleInContextMenu(True)
        self._popup(menu, position)
        return menu

    def _popup(self, menu: QMenu, position: QPoint) -> None:
        if self._menu is not None:
            self._menu.deleteLater()
        self._menu = menu
        # 靠近屏幕底边时整个上移，不让 Qt 把菜单压成带滚动箭头的一截。
        room = (self.screen() or QGuiApplication.primaryScreen()).availableGeometry()
        size = menu.sizeHint()
        menu.popup(QPoint(position.x(), max(room.top(), min(
            position.y(), room.bottom() - size.height() - theme_module.SPACE["xs"]))))

    def _page_menu(self, position: QPoint) -> None:
        """空白处的右键：刷新和全选。列表本来就会自己刷新，这里给想手动来一次的人。"""
        menu = QMenu(self)
        menu.addAction(icons.icon("refresh", 16, "library-ink-2"), i18n.tr('刷新任务')).triggered.connect(
            lambda: self.refreshRequested.emit())
        action = menu.addAction(i18n.tr('全选'))
        action.setShortcut(QKeySequence(QKeySequence.StandardKey.SelectAll))
        action.setShortcutVisibleInContextMenu(True)
        action.triggered.connect(self.select_all)
        self._popup(menu, position)

    def _table_menu(self, position: QPoint) -> None:
        item = self.table.item(self.table.rowAt(position.y()), 0)
        if item is None and self.table.hasFocus() and self.selected_job_id():
            job_id = self.selected_job_id()         # 菜单键：没有落在某一行上
        elif item is None:
            return
        else:
            job_id = str(item.data(Qt.ItemDataRole.UserRole))
        self.open_menu(job_id, self.table.viewport().mapToGlobal(position))

    def select_all(self) -> None:
        self._select(self._order)

    def _library_key(self, event) -> bool:
        """网格和表格共用的键：删除、全选、取消选择。"""
        if event.matches(QKeySequence.StandardKey.SelectAll):
            self.select_all()
        elif platform_ui.matches(event, "library_delete") or event.key() == Qt.Key.Key_Delete:
            self._delete_selected()
        elif event.key() == Qt.Key.Key_Escape and self.selected_job_ids():
            self.clear_selection()
        else:
            return False
        event.accept()
        return True

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if self._focused_card() is not None and self._library_key(event):
            return
        if self.page.hasFocus() and self._order and event.key() in (
                Qt.Key.Key_Down, Qt.Key.Key_Up, Qt.Key.Key_Left, Qt.Key.Key_Right):
            if self._view_mode == "table":
                self.table.setFocus(Qt.FocusReason.OtherFocusReason)
            else:
                self._reveal(self._row_of(self._current_job)).setFocus(Qt.FocusReason.OtherFocusReason)
            event.accept()
            return
        super().keyPressEvent(event)

    # ================= 视图切换 =================
    def _set_view_mode(self, value: str) -> None:
        self._view_mode = value if value in ("table", "cards") else "table"
        self._refresh_continue()
        self._sync_body()
        self._selection_changed()

    def set_view_mode(self, value: str) -> None:
        """给窗口/测试用：切换视图时同步按钮。"""
        self._set_view_mode(value)
        self.view_switch.set_value(self._view_mode)

    # ================= 事件 =================
    def showEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().showEvent(event)
        if self.window().focusWidget() is None:
            self.page.setFocus(Qt.FocusReason.OtherFocusReason)
        self._layout_cards()
        self._schedule_materialize()

    def hideEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().hideEvent(event)
        self._schedule_materialize()

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().resizeEvent(event)
        if self._view_mode == "table":
            self._refresh_continue()
        self.header_line.setGeometry(0, self.HEADER_HEIGHT - 1, self.header.width(), 1)
        self._sync_lines()
        self._layout_cards()

    def changeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().changeEvent(event)
        if event.type() == QEvent.Type.StyleChange and not getattr(self, "_restyle_pending", False):
            # 换一次主题会连发几个 StyleChange：合并到下一轮只重画一次。
            self._restyle_pending = True
            QTimer.singleShot(0, self, self._restyle)

    def _restyle(self) -> None:
        self._restyle_pending = False
        if self._rows:
            self._fill_table(self._visible_rows())

    def eventFilter(self, watched, event) -> bool:  # noqa: N802 - Qt 命名
        kind = event.type()
        if watched is getattr(self, "table", None):
            if kind == QEvent.Type.FocusIn:
                self._select_current_row_for_keyboard()
            elif kind == QEvent.Type.KeyPress:
                if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                    self._open_selected()
                    return True
                return self._library_key(event)
        elif watched is getattr(self, "card_page", None):
            if kind == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                self.clear_selection()              # 点空白处取消选中
            elif kind == QEvent.Type.ContextMenu:
                self._page_menu(event.globalPos())
                return True
        elif "card_scroll" in self.__dict__ and watched is self.card_scroll.viewport():
            if kind == QEvent.Type.Resize:
                QTimer.singleShot(0, self, self._layout_cards)
        return super().eventFilter(watched, event)
