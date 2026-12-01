"""PDF 原页对照：把一段译文对回原页，并高亮它的位置。

只做展示：位置与渲染由适配器（``folith.pdf_preview``）给出。没有行级坐标的来源只能
定位到页，页面会明说"仅定位页面"，不会假装高亮。

它是工作台左侧可展开的面板（acceptance-feedback D2）：选中的段落变了就跟着翻到
那一页并高亮。渲染一页要几百毫秒，所以在可见的窗口里放到后台线程做；渲染完成前
先保留上一张图，过期的结果直接丢掉。
"""
from __future__ import annotations

from PySide6.QtCore import QObject, QRunnable, QSize, Qt, Signal
from PySide6.QtGui import QIntValidator, QPixmap
from PySide6.QtWidgets import (
    QHBoxLayout, QLabel, QLineEdit, QScrollArea, QToolButton, QVBoxLayout, QWidget,
)

from . import adapter
from . import i18n
from . import icons
from . import style as style_module
from . import theme as theme_module
from .flow_layout import FlowRow
from .thread_pools import new_thread_pool

#: (dpi, label).  0 = fit the panel width (rendered at 150 dpi, scaled locally).
ZOOMS = ((0, "适合宽度"), (100, "100%"), (150, "150%"), (200, "200%"))
_FIT_DPI = 150


class _RenderSignals(QObject):
    done = Signal(int, bytes)


class _RenderTask(QRunnable):
    def __init__(self, generation: int, job_id: str, page: int, rects: list, dpi: int) -> None:
        super().__init__()
        self.signals = _RenderSignals()
        self.args = (generation, job_id, page, rects, dpi)

    def run(self) -> None:  # pragma: no cover - exercised through the pool
        generation, job_id, page, rects, dpi = self.args
        try:
            png = adapter.pdf_page_png(job_id, page, rects, dpi=dpi) or b""
        except Exception:  # noqa: BLE001 - a page that cannot render says so
            png = b""
        self.signals.done.emit(generation, png)


class PdfPanel(QWidget):
    closeRequested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._render_pending = False
        self._render_deferred = False
        self.job_id = ""
        self._page = 0
        self._pages = 0
        self._rects: list = []
        self._segment = -1
        self._generation = 0
        self._source = QPixmap()
        self._pool = new_thread_pool(self, max_threads=1, name="PdfPanel")
        self._tasks: list = []

        def nav(name: str, tip: str) -> QToolButton:
            button = QToolButton()
            button.setObjectName("roundButton")
            button.setIcon(icons.icon(name, 16, "text-secondary"))
            button.setIconSize(QSize(16, 16))
            button.setToolTip(tip)
            button.setAccessibleName(tip)
            return button

        self.title = QLabel(i18n.tr('原页'))
        self.title.setObjectName("sectionTitle")
        self.prev_button = nav("chevron-left", i18n.tr('上一页'))
        self.next_button = nav("chevron-right", i18n.tr('下一页'))
        self.close_button = nav("x", i18n.tr('收起原页'))
        self.close_button.clicked.connect(self.closeRequested.emit)
        self.page_box = QLineEdit()
        # 页码框原来放的是原生 QSpinBox：仓库的 QSS 没有给 QSpinBox 上样式（见
        # setup_panel.py 的同一条约定），深色主题下整块是原生外观、上下箭头黑成一片，
        # 用户看不到当前页码（#83 截图里的"空白/黑块"）。改用普通的 QLineEdit，
        # 它本来就有主题样式；宽度固定、文字居中，语义仍是"当前第几页"。
        self.page_box.setObjectName("pageBox")
        self.page_box.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.page_box.setFixedWidth(56)
        self.page_box.setAccessibleName(i18n.tr('页码'))
        self.page_box.setToolTip(i18n.tr('输入页码后回车跳到该页'))
        self.page_validator = QIntValidator(1, 1, self)
        self.page_box.setValidator(self.page_validator)
        self.page_box.returnPressed.connect(self._commit_page_text)
        self.page_box.editingFinished.connect(self._commit_page_text)
        self.total_label = QLabel("/ —")
        self.zoom_box = style_module.ComboBox()
        for dpi, label in ZOOMS:
            self.zoom_box.addItem(i18n.tr(label), dpi)
        self.zoom_box.setCurrentIndex(0)
        # 定位按钮在审校页的内嵌原页栏里只有约 280 px：西语/俄语的整句会被挤成
        # 半截字（S3-02）。用可省略按钮 + 折行工具行：放得下显示全句，放不下
        # 显示 "…" 并在悬停提示里给出全句，而不是硬裁。
        self.locate_button = style_module.ElideButton(i18n.tr('定位当前段'))
        self.locate_button.setIcon(icons.icon("eye", 16, "text-secondary"))
        self.locate_button.setIconSize(QSize(16, 16))
        self.locate_button.setToolTip(i18n.tr('定位当前段'))
        self.locate_button.setAccessibleName(i18n.tr('定位当前段'))
        self.hint = QLabel("")
        self.hint.setObjectName("hint")
        self.hint.setWordWrap(True)
        self.image = QLabel()
        self.image.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setWidget(self.image)

        # 先建外层、把子布局挂上去，再往里放控件。反过来（先填后挂）时，PySide 会给
        # 每个条目留下一个 QWidgetItem 包装器；`_place_tools` 之后在两条工具行之间
        # 搬控件，Qt 会删掉旧条目，包装器随即变成野指针，等新对象落到同一地址就会在
        # 不相关的行段错误（tests/qt_layout_item_wrapper_test.py）。
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 8, 0, 0)

        head = QHBoxLayout()
        layout.addLayout(head)
        head.setContentsMargins(0, 0, 0, 0)
        head.addWidget(self.title, 1)
        head.addWidget(self.close_button)
        # 翻页与工具（缩放、定位当前段）默认排一行；审校页内嵌的原页栏只有约 280 px，
        # 一行放不下时工具折到第二行，而不是把下拉框和按钮挤得只剩半截字。
        self._bar = QHBoxLayout()
        layout.addLayout(self._bar)
        self._bar.setContentsMargins(0, 0, 0, 0)
        for widget in (self.prev_button, self.page_box, self.total_label, self.next_button):
            self._bar.addWidget(widget)
        self._tools = (self.zoom_box, self.locate_button)
        # 折行工具行：缩放下拉与定位按钮各占一整行也能放下。以前这里是
        # QHBoxLayout——280 px 的栏里两个控件被压成半截，按钮文字直接裁掉
        # （S3-02）。FlowRow 按控件折行，最小宽度只取最宽的那一个。
        self._tool_host = QWidget(self)
        self._tool_host.setObjectName("pdfToolBar")
        self._tool_layout = FlowRow(spacing=theme_module.SPACE["sm"], fill=False)
        self._tool_layout.setContentsMargins(0, 0, 0, 0)
        self._tool_host.setLayout(self._tool_layout)
        # 外层已建好、head 与 _bar 已挂上；工具行容器也先挂上再填控件（见上）。
        layout.addWidget(self._tool_host)
        self._wrapped = True
        self._place_tools(False)
        layout.addWidget(self.hint)
        layout.addWidget(self.scroll, 1)

        self.prev_button.clicked.connect(lambda: self.goto(self._page - 1))
        self.next_button.clicked.connect(lambda: self.goto(self._page + 1))
        self.zoom_box.currentIndexChanged.connect(lambda _i: self._render())
        self.locate_button.clicked.connect(lambda: self.locate(self._segment))
        self._sync()

    # ================= 数据 =================
    def load(self, job_id: str) -> None:
        if job_id == self.job_id:
            return
        self.job_id = job_id
        self._generation += 1  # invalidate a render from the previously attached task
        self._rects = []
        self._page = 0
        self._segment = -1
        self._source = QPixmap()
        self.image.clear()
        self._pages = adapter.pdf_page_count(job_id) if job_id else 0
        self.page_validator.setTop(max(1, self._pages))
        self.page_box.setText("1")
        self.total_label.setText(f"/ {self._pages}" if self._pages else "/ —")
        self.hint.setText("" if self._pages else i18n.tr('无法加载 PDF 源文件或文档为空。'))
        self._render()

    def set_segment(self, index: int) -> None:
        """工作台选中的段落变了：记下来，"定位当前段"据此工作。"""
        self._segment = int(index)
        self._sync()

    def goto(self, page: int, rects: list | None = None) -> None:
        if not self._pages:
            return
        page = max(0, min(int(page), self._pages - 1))
        new_rects = list(rects) if rects is not None else (
            self._rects if page == self._page else [])
        unchanged = page == self._page and new_rects == self._rects and not self._source.isNull()
        self._rects = new_rects
        self._page = page
        self.page_box.setText(str(page + 1))
        if unchanged:
            self._sync()
            return
        self._render()

    def _commit_page_text(self) -> None:
        """回车或离开输入框：跳到输入的页码；输入非法就还原成当前页。"""
        if not self._pages:
            return
        text = self.page_box.text().strip()
        try:
            wanted = int(text)
        except ValueError:
            self.page_box.setText(str(self._page + 1))
            return
        wanted = max(1, min(wanted, self._pages))
        if wanted == self._page + 1:
            self.page_box.setText(str(self._page + 1))
            return
        self.goto(wanted - 1)

    def locate(self, index: int, state: dict | None = None) -> None:
        """跳到第 ``index`` 段所在的原页并高亮（``state``：调用方已读好的任务状态）。"""
        if index < 0 or not self.job_id:
            return
        self._segment = int(index)
        location = adapter.segment_pdf_location(self.job_id, index, state=state,
                                                current_page=self._page)
        if location["page"] is None:
            self.hint.setText(i18n.tr_dynamic(location["hint"]))
            return
        self.goto(location["page"], location["rects"])
        self.hint.setText(i18n.tr('第 {v0} 段：{v1}', v0=index + 1, v1=i18n.tr_dynamic(location["hint"])))

    # ================= 渲染 =================
    def _dpi(self) -> int:
        return int(self.zoom_box.currentData() or 0) or _FIT_DPI

    def _render(self) -> None:
        self._sync()
        if not self.job_id or not self._pages:
            self.image.clear()
            return
        if self._render_deferred:
            self._render_pending = True
            return
        in_window = self.window().isVisible()
        if in_window and not self.isVisible():
            # Rendering a page costs ~0.6 s; opening a task used to pay it even
            # when the original page was never looked at.  Render on show.
            self._render_pending = True
            return
        self._render_pending = False
        self._generation += 1
        if not in_window:
            # Not on screen (scripts, tests): render synchronously.
            self._show_png(adapter.pdf_page_png(self.job_id, self._page, self._rects,
                                                dpi=self._dpi()))
            return
        task = _RenderTask(self._generation, self.job_id, self._page, list(self._rects),
                           self._dpi())
        task.setAutoDelete(False)
        task.signals.done.connect(self._rendered)
        self._tasks.append(task)
        self._pool.start(task)

    def set_render_deferred(self, deferred: bool) -> None:
        """Keep CPU-heavy PDF rendering out of panel transition frames."""
        self._render_deferred = deferred
        if not deferred and self._render_pending and self.isVisible():
            self._render()

    def _rendered(self, generation: int, png: bytes) -> None:
        self._tasks = [task for task in self._tasks if task.args[0] > generation]
        if generation != self._generation:
            return  # a newer page or zoom was asked for meanwhile
        self._show_png(png)

    def _show_png(self, png: bytes | None) -> None:
        if not png:
            self._source = QPixmap()
            self.image.setText(i18n.tr('这一页无法渲染。'))
            return
        pixmap = QPixmap()
        pixmap.loadFromData(png)
        self._source = pixmap
        self._apply_zoom()

    def _apply_zoom(self) -> None:
        if self._source.isNull():
            return
        if int(self.zoom_box.currentData() or 0) == 0:
            width = max(120, self.scroll.viewport().width() - 8)
            ratio = self.devicePixelRatioF() or 1.0
            scaled = self._source.scaledToWidth(int(width * ratio),
                                                Qt.TransformationMode.SmoothTransformation)
            scaled.setDevicePixelRatio(ratio)
            self.image.setPixmap(scaled)
        else:
            self.image.setPixmap(self._source)

    def _place_tools(self, wrapped: bool) -> None:
        """把缩放与定位放在翻页那一行末尾，或折到下面单独一行。"""
        if wrapped == self._wrapped:
            return
        self._wrapped = wrapped
        if wrapped:
            # 行尾的弹簧先拿掉；工具控件从翻页行移到折行容器。
            while self._bar.count():
                item = self._bar.itemAt(self._bar.count() - 1)
                if item is not None and item.widget() is None:
                    self._bar.takeAt(self._bar.count() - 1)
                    continue
                break
            for widget in self._tools:
                self._detach(widget)
                self._tool_layout.addWidget(widget)
        else:
            for widget in self._tools:
                self._detach(widget)
                self._bar.addWidget(widget)
            self._bar.addStretch(1)
        self._sync_tool_height()

    def _detach(self, widget) -> None:
        """把控件从两个布局里摘掉（同一个控件不能同时被两个布局摆放）。"""
        for layout in (self._bar, self._tool_layout):
            index = layout.indexOf(widget)
            if index >= 0:
                layout.takeAt(index)

    def _sync_tool_height(self) -> None:
        """折行工具行的高度随宽度变：两行时不能只按一行的 sizeHint 摆。"""
        if not self._wrapped:
            self._tool_host.setVisible(False)
            return
        self._tool_host.setVisible(True)
        width = max(1, self.width())
        height = int(self._tool_layout.heightForWidth(width))
        if height <= 0:
            height = self._tool_layout.sizeHint().height()
        if self._tool_host.height() != height:
            self._tool_host.setFixedHeight(height)

    def _one_row_width(self) -> int:
        widgets = (self.prev_button, self.page_box, self.total_label, self.next_button, *self._tools)
        spacing = max(0, self._bar.spacing()) * (len(widgets) - 1)
        return sum(widget.sizeHint().width() for widget in widgets) + spacing

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().resizeEvent(event)
        self._place_tools(self.width() < self._one_row_width())
        self._sync_tool_height()
        if int(self.zoom_box.currentData() or 0) == 0:
            self._apply_zoom()

    def showEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().showEvent(event)
        if self._render_pending:
            self._render()

    def _sync(self) -> None:
        self.prev_button.setEnabled(self._page > 0)
        self.next_button.setEnabled(bool(self._pages) and self._page < self._pages - 1)
        self.locate_button.setEnabled(self._segment >= 0 and bool(self._pages))
        self.page_box.setEnabled(bool(self._pages))

    def current_page(self) -> int:
        return self._page
