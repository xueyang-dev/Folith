"""PDF 原页对照：把一段译文对回原页，并高亮它的位置。

只做展示：位置与渲染由适配器（``folith.pdf_preview``）给出。没有行级坐标的来源只能
定位到页，页面会明说"仅定位页面"，不会假装高亮。

它是工作台左侧可展开的面板（acceptance-feedback D2）：选中的段落变了就跟着翻到
那一页并高亮。渲染一页要几百毫秒，所以在可见的窗口里放到后台线程做；渲染完成前
先保留上一张图，过期的结果直接丢掉。
"""
from __future__ import annotations

import time

from PySide6.QtCore import QObject, QRunnable, QSize, Qt, Signal
from PySide6.QtGui import QColor, QImage, QIntValidator, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QApplication, QHBoxLayout, QLabel, QLineEdit, QScrollArea, QToolButton,
    QVBoxLayout, QWidget,
)

from folith import pdf_preview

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
    done = Signal(int, object)


class _RenderTask(QRunnable):
    """Current page first: this task renders one base image and returns."""

    def __init__(self, generation: int, job_id: str, page: int, dpi: int) -> None:
        super().__init__()
        self.signals = _RenderSignals()
        self.args = (generation, job_id, page, dpi)

    def run(self) -> None:  # pragma: no cover - exercised through the pool
        generation, job_id, page, dpi = self.args
        try:
            result = adapter.pdf_page_render(job_id, page, dpi=dpi)
        except Exception:  # noqa: BLE001 - a page that cannot render says so
            result = None
        if result and result.get("png"):
            # Decode the PNG on the worker: QImage is thread-safe, QPixmap is not.
            image = QImage.fromData(result["png"])
            if not image.isNull():
                result["image"] = image
        self.signals.done.emit(generation, result)


class _CountSignals(QObject):
    done = Signal(int, str, int)


class _CountTask(QRunnable):
    """Page count off the GUI thread (a large scan used to block panel load)."""

    def __init__(self, generation: int, job_id: str) -> None:
        super().__init__()
        self.signals = _CountSignals()
        self.args = (generation, job_id)

    def run(self) -> None:  # pragma: no cover - exercised through the pool
        generation, job_id = self.args
        try:
            pages = int(adapter.pdf_page_count(job_id))
        except Exception:  # noqa: BLE001 - an unreadable source says so
            pages = 0
        self.signals.done.emit(generation, job_id, pages)


class _LocateSignals(QObject):
    done = Signal(object, str, int, object)


class _LocateTask(QRunnable):
    """Cold source search off the GUI thread; a stale token drops its result."""

    def __init__(self, token: object, job_id: str, index: int, state, page: int) -> None:
        super().__init__()
        self.signals = _LocateSignals()
        self.args = (token, job_id, index, state, page)

    def run(self) -> None:  # pragma: no cover - exercised through the pool
        token, job_id, index, state, page = self.args
        try:
            location = adapter.segment_pdf_location(job_id, index, state=state,
                                                    current_page=page)
        except Exception:  # noqa: BLE001 - a bad anchor says so
            location = {"page": None, "rects": [], "hint": "没能在 PDF 里定位这一段。"}
        self.signals.done.emit(token, job_id, index, location)


class _WarmSignals(QObject):
    done = Signal(object)


class _WarmTask(QRunnable):
    """Low-priority neighbour prewarm; the token cancels stale work."""

    def __init__(self, owner: "PdfPanel", token: object, job_id: str,
                 page: int, dpi: int) -> None:
        super().__init__()
        self.signals = _WarmSignals()
        self.owner = owner
        self.args = (token, job_id, page, dpi)

    def run(self) -> None:  # pragma: no cover - exercised through the pool
        token, job_id, page, dpi = self.args
        try:
            if self.owner.warm_is_current(token):
                adapter.pdf_page_render(job_id, page, dpi=dpi)
        except Exception:  # noqa: BLE001 - prewarm is best effort
            pass
        self.signals.done.emit(token)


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
        self._geometry: tuple | None = None
        self._source_signature: tuple = ()
        self._base_key: tuple | None = None
        self._pool = new_thread_pool(self, max_threads=1, name="PdfPanel")
        self._warm_pool = new_thread_pool(self, max_threads=1, name="PdfPanelWarm")
        self._meta_pool = new_thread_pool(self, max_threads=1, name="PdfPanelMeta")
        self._tasks: list = []
        self._meta_tasks: list = []
        self._warm_token: object = object()
        self._locate_token: object = object()
        self._pending = 0
        self._queued_goto: tuple | None = None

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
        self.scroll.viewport().setAutoFillBackground(False)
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
        signature = adapter.pdf_source_signature(job_id) if job_id else ()
        if job_id == self.job_id and signature == self._source_signature:
            return
        previous = self.job_id
        if previous and previous != job_id:
            # A different task (or closing the task) releases its preview caches.
            pdf_preview.clear_preview_caches(previous)
        self.job_id = job_id
        self._source_signature = signature
        self._generation += 1  # invalidate a render from the previously attached task
        self._warm_token = object()
        self._locate_token = object()
        self._rects = []
        self._page = 0
        self._segment = -1
        self._queued_goto = None
        self._render_pending = False
        self._meta_tasks.clear()
        self._source = QPixmap()
        self._geometry = None
        self._base_key = None
        self.image.clear()
        self._pages = 0
        self.page_validator.setTop(1)
        self.page_box.setText("1")
        self.page_box.setEnabled(False)
        self.total_label.setText("/ …")
        self.hint.setText("" if job_id else i18n.tr('无法加载 PDF 源文件或文档为空。'))
        self._sync()
        if not job_id:
            return
        self._start_meta(_CountTask(self._generation, job_id), self._counted)

    def set_segment(self, index: int) -> None:
        """工作台选中的段落变了：记下来，"定位当前段"据此工作。"""
        self._segment = int(index)
        self._sync()

    def goto(self, page: int, rects: list | None = None) -> None:
        if not self._pages:
            # Page count is still in flight (large scan): remember the target and
            # show the requested page number; clamp it when the count arrives.
            # Do not invalidate a locate that the user asks for afterwards.
            self._page = max(0, int(page))
            self.page_box.setText(str(self._page + 1))
            self._queued_goto = (int(page), list(rects) if rects is not None else None)
            return
        self._locate_token = object()  # a pending locate must not jump after this
        self._goto_now(page, rects)

    def _goto_now(self, page: int, rects: list | None = None) -> None:
        """Apply a page change without cancelling a locate requested afterwards."""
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
        """跳到第 ``index`` 段所在的原页并高亮；冷定位在后台线程完成。"""
        if index < 0 or not self.job_id:
            return
        self._segment = int(index)
        self._locate_token = object()
        token = self._locate_token
        self.locate_button.setEnabled(False)
        self.hint.setText(i18n.tr('正在定位…'))
        task = _LocateTask(token, self.job_id, index, state, self._page)
        task.signals.done.connect(self._located)
        self._start_meta(task, None)

    def _located(self, token: object, job_id: str, index: int, location: dict) -> None:
        self._pending = max(0, self._pending - 1)
        if token is not self._locate_token or job_id != self.job_id:
            return  # the user turned the page / switched task meanwhile
        self._sync()
        if location.get("page") is None:
            self.hint.setText(i18n.tr_dynamic(location.get("hint") or ""))
            return
        self.goto(int(location["page"]), list(location.get("rects") or []))
        self.hint.setText(i18n.tr('第 {v0} 段：{v1}',
                                  v0=index + 1,
                                  v1=i18n.tr_dynamic(location.get("hint") or "")))

    # ================= 渲染 =================
    def _dpi(self) -> int:
        return int(self.zoom_box.currentData() or 0) or _FIT_DPI

    def _start_meta(self, task, slot) -> None:
        """Run page count / locate on the meta pool so a render never queues behind it."""
        task.setAutoDelete(False)

        def finished(*args) -> None:
            # Locate tasks can carry the whole task state: keep the list bounded.
            if task in self._meta_tasks:
                self._meta_tasks.remove(task)
            if slot is not None:
                slot(*args)

        task.signals.done.connect(finished)
        self._pending += 1
        self._meta_tasks.append(task)
        self._meta_pool.start(task)

    def _counted(self, generation: int, job_id: str, pages: int) -> None:
        self._pending = max(0, self._pending - 1)
        if generation != self._generation or job_id != self.job_id:
            return
        self._pages = int(pages)
        queued, self._queued_goto = self._queued_goto, None
        self.page_validator.setTop(max(1, self._pages))
        self.page_box.setEnabled(bool(self._pages))
        self.total_label.setText(f"/ {self._pages}" if self._pages else "/ —")
        self.hint.setText("" if self._pages else i18n.tr('无法加载 PDF 源文件或文档为空。'))
        self._sync()
        if self._pages and queued is not None:
            self._goto_now(int(queued[0]), queued[1])
        elif self._pages:
            self._render()

    def _render(self) -> None:
        self._sync()
        if not self.job_id or not self._pages:
            self.image.clear()
            return
        # Every request supersedes the previous one, even when it is only queued
        # for a later frame; a late render must not overwrite it.
        self._generation += 1
        self._warm_token = object()
        if self._render_deferred:
            self._render_pending = True
            return
        in_window = self.window().isVisible()
        if (in_window and not self.isVisible()) or not in_window:
            # Rendering a page costs ~0.6 s; opening a task used to pay it even
            # when the original page was never looked at.  Render on show.
            self._render_pending = True
            return
        self._render_pending = False
        task = _RenderTask(self._generation, self.job_id, self._page, self._dpi())
        task.setAutoDelete(False)
        task.signals.done.connect(self._rendered)
        self._tasks.append(task)
        self._pending += 1
        self._pool.start(task)

    def set_render_deferred(self, deferred: bool) -> None:
        """Keep CPU-heavy PDF rendering out of panel transition frames."""
        self._render_deferred = deferred
        if not deferred and self._render_pending and self.isVisible():
            self._render()

    def _rendered(self, generation: int, result: dict | None) -> None:
        self._pending = max(0, self._pending - 1)
        self._tasks = [task for task in self._tasks if task.args[0] > generation]
        if generation != self._generation:
            return  # a newer page or zoom was asked for meanwhile
        self._show_render(result)
        if result:
            self._warm_neighbours(generation, int(result.get("page", self._page)),
                                  self._dpi())

    def _warm_neighbours(self, generation: int, page: int, dpi: int) -> None:
        """Prewarm adjacent pages after the current one is on screen (low priority)."""
        token = self._warm_token
        for adjacent in (page + 1, page - 1):
            if adjacent < 0 or adjacent >= self._pages:
                continue
            task = _WarmTask(self, token, self.job_id, adjacent, dpi)
            task.setAutoDelete(False)
            task.signals.done.connect(self._warmed)
            self._pending += 1
            self._warm_pool.start(task)

    def _warmed(self, _token: object) -> None:
        self._pending = max(0, self._pending - 1)

    def warm_is_current(self, token: object) -> bool:
        return token is self._warm_token

    def wait_for_idle(self, timeout: float = 15.0) -> bool:
        """Test/scripting helper: pump until count, locate and render work is done."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            QApplication.processEvents()
            if self._pending == 0:
                QApplication.processEvents()
                return True
            time.sleep(0.01)
        return False

    def _show_render(self, result: dict | None) -> None:
        if not result or not result.get("png"):
            self._source = QPixmap()
            self._geometry = None
            self.image.setText(i18n.tr('这一页无法渲染。'))
            return
        self._geometry = (float(result.get("width") or 0),
                          float(result.get("height") or 0),
                          int(result.get("rotation") or 0))
        base_key = (self.job_id, result.get("signature"), result.get("page"),
                    result.get("dpi"))
        if base_key == self._base_key and not self._source.isNull():
            # Only the highlight rectangles changed: reuse the decoded base.
            self._apply_zoom()
            return
        image = result.get("image")
        if isinstance(image, QImage) and not image.isNull():
            self._source = QPixmap.fromImage(image)
        else:
            self._source = QPixmap()
            self._source.loadFromData(result["png"])
        self._base_key = base_key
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
            self.image.setPixmap(self._composed(scaled))
        else:
            self.image.setPixmap(self._composed(self._source))

    def _composed(self, pixmap: QPixmap) -> QPixmap:
        """Draw the selected rectangles over the cached base raster (#831)."""
        if not self._rects or not self._geometry:
            return pixmap
        width, height, rotation = self._geometry
        if width <= 0:
            return pixmap
        logical_width = pixmap.width() / max(1.0, pixmap.devicePixelRatio())
        scale = logical_width / width
        boxes = adapter.pdf_display_rects(self._rects, rotation, width, height)
        composed = QPixmap(pixmap.size())
        composed.setDevicePixelRatio(pixmap.devicePixelRatio())
        painter = QPainter(composed)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.drawPixmap(0, 0, pixmap)
        fill = QColor(255, 230, 51, 97)
        border = QPen(QColor(230, 166, 13), max(1.0, 1.8 * scale))
        for x0, y0, x1, y1 in boxes:
            rect = (x0 * scale, y0 * scale, (x1 - x0) * scale, (y1 - y0) * scale)
            painter.fillRect(*[int(round(v)) for v in rect], fill)
            painter.setPen(border)
            painter.drawRect(*[int(round(v)) for v in rect])
        painter.end()
        return composed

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

    def hideEvent(self, event) -> None:  # noqa: N802 - Qt naming
        # A hidden panel must not keep warming neighbours or applying a late locate.
        self._warm_token = object()
        self._locate_token = object()
        super().hideEvent(event)

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt naming
        self._warm_token = object()
        self._locate_token = object()
        if self.job_id:
            pdf_preview.clear_preview_caches(self.job_id)
        super().closeEvent(event)

    def _sync(self) -> None:
        self.prev_button.setEnabled(self._page > 0)
        self.next_button.setEnabled(bool(self._pages) and self._page < self._pages - 1)
        self.locate_button.setEnabled(self._segment >= 0 and bool(self._pages))
        self.page_box.setEnabled(bool(self._pages))

    def current_page(self) -> int:
        return self._page
