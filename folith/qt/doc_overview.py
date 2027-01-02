"""「准备」页左栏：这份文档本身。

封面和任务库里的是同一本，但在这里整张显示，不裁边。下面一行篇幅，再下面是这本书的
两个归属：翻译哪几章、归到哪个项目（:mod:`folith.qt.prepare_side`）。需要处理的事
（哪些页没有文字层、文件加密）才单独写出来；其余事实在悬停提示里。全部来自本地读取
（:mod:`folith.qt.doc_facts`），不调用模型；读不出来的项就不显示，不猜。
"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QLabel, QProgressBar, QVBoxLayout, QWidget

from . import adapter
from . import i18n
from . import icons
from . import library_cover
from . import theme as theme_module
from .delivery_header import Book, CoverPanel
from .prepare_side import ProjectTag, ScopeEntry


def _human_size(size: int) -> str:
    value = float(max(0, int(size or 0)))
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return ""


def describe(facts: dict, *, source_lang: str = "") -> tuple[str, list[tuple[str, str]]]:
    """事实 → （一行元信息, [(语气, 一句注意事项)]）。语气是 ``ok`` / ``warn``。

    纯函数：测试与界面共用同一套措辞。
    """
    meta: list[str] = []
    if facts.get("format"):
        meta.append(str(facts["format"]))
    if facts.get("pages"):
        meta.append(i18n.tr('{count} 页', count=int(facts["pages"])))
    if facts.get("chapters"):
        meta.append(i18n.tr('{count} 章', count=int(facts["chapters"])))
    if facts.get("bytes"):
        meta.append(_human_size(int(facts["bytes"])))
    if source_lang:
        from folith.source_languages import display_name

        meta.append(i18n.tr('原文：{v0}', v0=display_name(source_lang)))
    notes: list[tuple[str, str]] = []
    if facts.get("encrypted"):
        notes.append(("warn", i18n.tr('文件已加密，无法读取内容')))
    pages = int(facts.get("pages") or 0)
    missing = list(facts.get("pages_without_text") or [])
    if pages and "pages_without_text" in facts:
        if not missing:
            notes.append(("ok", i18n.tr('每页都有文字层，可直接读取正文')))
        elif len(missing) >= pages:
            notes.append(("warn", i18n.tr('整份文档没有文字层，正文需要识别')))
        else:
            from .doc_facts import page_ranges

            notes.append(("warn", i18n.tr('第 {pages} 页没有文字层，需要识别',
                                          pages=page_ranges(missing))))
    if facts.get("images"):
        notes.append(("ok", i18n.tr('含 {count} 张图片', count=int(facts["images"]))))
    return " · ".join(meta), notes


class FullCover(CoverPanel):
    """整张封面：宽度固定，高度跟着原书封面走，书名和作者不会被裁掉。"""

    WIDTH = 168
    #: 太扁或太长的图不再跟着变形：按这个范围留高度，图整张放进去。
    ASPECTS = (1.0, 1.75)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        # 封面图是在绘制途中换上的，尺寸要等这一次画完再改。
        self.cover.artChanged.connect(self._fit, Qt.ConnectionType.QueuedConnection)

    def _fit(self) -> None:
        low, high = self.ASPECTS
        aspect = min(high, max(low, self.cover.art_aspect() or library_cover.ASPECT))
        height = round(self.WIDTH * aspect)
        if height == self.cover.height():
            return
        self.cover.resize(self.WIDTH, height)
        self.setFixedSize(self.WIDTH + 2 * self.PAD, height + 2 * self.PAD)


class DocumentOverview(QWidget):
    """左栏：整张封面、一行篇幅、要注意的地方，然后是翻译范围和项目。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._job_id = ""
        self._filename = ""
        self._source_lang = ""
        self._size: dict = {}
        self._facts_known: dict = {}
        self._details: list[str] = []

        self.cover = FullCover(self)
        self.setFixedWidth(self.cover.width())
        #: 任务库的封面飞过来时的落点（``window._overview_document``）。
        self.paper = self.cover.cover
        self.meta_label = QLabel("")
        self.meta_label.setObjectName("overviewNote")
        self.meta_label.setWordWrap(True)
        # 读取中：一条细的不确定进度条和一句话，读完就收起。没有它，大文件在这里会
        # 空白好几秒，看起来像卡住了。
        self.loading = QWidget()
        loading_layout = QVBoxLayout(self.loading)
        loading_layout.setContentsMargins(0, 0, 0, 0)
        loading_layout.setSpacing(theme_module.SPACE["xs"])
        self.loading_bar = QProgressBar()
        self.loading_bar.setRange(0, 0)
        self.loading_bar.setTextVisible(False)
        self.loading_bar.setFixedHeight(4)
        self.loading_label = QLabel(i18n.tr('正在读取文档…'))
        self.loading_label.setObjectName("overviewNote")
        loading_layout.addWidget(self.loading_bar)
        loading_layout.addWidget(self.loading_label)
        self.loading.setVisible(False)

        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        column.addWidget(self.cover)
        # 封面四周给影子留了一圈，文字往里让同样多，左边才和封面对齐。
        text = QVBoxLayout()
        column.addLayout(text)
        text.setContentsMargins(CoverPanel.PAD, 0, CoverPanel.PAD, 0)
        text.setSpacing(theme_module.SPACE["sm"])
        text.addWidget(self.meta_label)
        text.addWidget(self.loading)
        self.notes = QVBoxLayout()
        text.addLayout(self.notes)
        self.notes.setContentsMargins(0, 0, 0, 0)
        self.notes.setSpacing(theme_module.SPACE["xs"])
        #: 翻译范围与项目：点击、选择都由准备面板接（它们改的是任务，不是这一栏）。
        self.scope_entry = ScopeEntry()
        self.project_tag = ProjectTag()
        text.addSpacing(theme_module.SPACE["xxs"])
        text.addWidget(self.scope_entry)
        text.addSpacing(theme_module.SPACE["xs"])
        text.addWidget(self.project_tag)
        column.addStretch(1)

        from . import doc_facts

        self._facts = doc_facts.loader()
        self._facts.ready.connect(self._ready)

    def set_document(self, job_id: str, filename: str, *, source_lang: str = "",
                     target_lang: str = "") -> None:
        if job_id != self._job_id:
            self._size = {}
        self._job_id = str(job_id or "")
        self._filename = str(filename or "")
        self._source_lang = str(source_lang or "")
        self.cover.set_book(Book(job_id=self._job_id, filename=self._filename,
                                 source_lang=self._source_lang, target_lang=str(target_lang or "")))
        self.cover.setToolTip(self._filename)
        self.cover.setAccessibleName(self._filename)
        self._refresh()

    def set_size(self, size: dict) -> None:
        """篇幅（段数、字符数）：后台数完再补上。"""
        self._size = dict(size or {})
        self._sync_meta()

    def _sync_meta(self) -> None:
        """一行篇幅；文件大小、原文语言和一切正常的事实在悬停提示里。"""
        facts = self._facts_known
        parts = [str(facts["format"])] if facts.get("format") else []
        if facts.get("pages"):
            parts.append(i18n.tr('{count} 页', count=int(facts["pages"])))
        if self._size.get("segments"):
            parts.append(i18n.tr('{count} 段', count=format(int(self._size["segments"]), ",")))
        if self._size.get("chars"):
            parts.append(i18n.tr('{count} 字符', count=format(int(self._size["chars"]), ",")))
        # 每一项内部不断行：折行只发生在「·」处。
        self.meta_label.setText(" · ".join(part.replace(" ", "\u00a0") for part in parts))
        self.meta_label.setVisible(bool(parts))
        self.meta_label.setToolTip("\n".join(self._details))
        self.meta_label.setAccessibleDescription(" · ".join(self._details))

    def _ready(self, job_id: str) -> None:
        if job_id and job_id == self._job_id:
            self._refresh()

    def _refresh(self) -> None:
        if not self._job_id:
            return
        source = adapter.source_path(self._job_id)
        facts = self._facts.request(self._job_id, source, self._filename, priority=10)
        self.loading.setVisible(facts is None and self._facts.pending(self._job_id))
        self._facts_known = dict(facts or {})
        line, notes = describe(self._facts_known, source_lang=self._source_lang)
        self._details = [text for text in (line, *(text for tone, text in notes if tone == "ok")) if text]
        self._sync_meta()
        self._set_notes([note for note in notes if note[0] == "warn"])

    def note_texts(self) -> list[str]:
        texts = []
        for index in range(self.notes.count()):
            row = self.notes.itemAt(index).widget()
            label = row.findChild(QLabel, "overviewNote") if row else None
            if label is not None:
                texts.append(label.text())
        return texts

    def _set_notes(self, notes: list[tuple[str, str]]) -> None:
        while self.notes.count():
            item = self.notes.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()  # before detaching (see segment_assist._clear)
                widget.setParent(None)
                widget.deleteLater()
        for _tone, text in notes:
            row = QWidget()
            layout = QHBoxLayout(row)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(theme_module.SPACE["xs"] + 2)
            mark = icons.IconLabel("alert", 14, "warning")
            label = QLabel(text)
            label.setObjectName("overviewNote")
            label.setWordWrap(True)
            layout.addWidget(mark, 0, Qt.AlignmentFlag.AlignTop)
            layout.addWidget(label, 1)
            self.notes.addWidget(row)
