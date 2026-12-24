"""交付页左边的封面、右边的书名和一行状态，以及窗口底部的操作栏。"""
from __future__ import annotations

import html
from dataclasses import dataclass

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QWidget

from . import i18n, library_cover, library_text, platform_ui
from . import style as style_module
from . import theme as theme_module
from .split_button import SplitButton


@dataclass(frozen=True)
class Book:
    """交付的是哪本书：封面和标题要用的那几样。"""

    job_id: str = ""
    filename: str = ""
    source_lang: str = ""
    target_lang: str = ""
    segments: int = 0

    @classmethod
    def of(cls, job_id: str | None, state: dict) -> "Book":
        pairs = state.get("pairs") or []
        return cls(job_id=str(job_id or ""), filename=str(state.get("filename") or ""),
                   source_lang=str(state.get("source_lang") or ""),
                   target_lang=str(state.get("target_lang") or ""),
                   segments=sum(1 for pair in pairs if not pair.get("excluded")))

    def title(self) -> str:
        return library_text.book_title(self) if (self.filename or self.job_id) \
            else i18n.tr('未命名任务')

    def format(self) -> str:
        return library_text.book_format(self)

    def pair(self) -> str:
        return library_text.language_pair(self, self.source_lang)


class CoverPanel(QWidget):
    """任务库里的那张封面，连同它的影子。"""

    WIDTH = 150
    #: 影子要画在封面外面，四周留出这么多。
    PAD = theme_module.SPACE["md"]

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.cover = library_cover.BookCover(self)
        height = round(self.WIDTH * library_cover.ASPECT)
        self.cover.setGeometry(self.PAD, self.PAD, self.WIDTH, height)
        self.setFixedSize(self.WIDTH + 2 * self.PAD, height + 2 * self.PAD)

    def set_book(self, book: Book) -> None:
        self.cover.set_book(book.job_id, book.title(), book.format(), book.pair())

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt 命名
        if self.cover.is_ghost():       # 书正从任务库飞过来：落地之前不留影子
            return
        painter = QPainter(self)
        library_cover.paint_shadow(painter, self.cover.geometry().toRectF())
        painter.end()


class StatusLine(QLabel):
    """「可以交付 · 612 段 · 必须处理的问题已清零」：只有第一个词带颜色，说明另起一行。"""

    #: 语气 → 颜色。交付页只有好、要处理、出错、还没到四种。
    TOKENS = {"done": "library-ok", "active": "library-ok", "attention": "library-warn",
              "danger": "library-danger", "idle": "library-ink-2"}

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("deliveryStatus")
        self.setTextFormat(Qt.TextFormat.RichText)
        self.setWordWrap(True)
        self._parts: tuple[str, str, tuple[str, ...], str] = ("", "idle", (), "")

    def set_status(self, text: str, tone: str = "idle", detail: str = "", *, facts=()) -> None:
        parts = (str(text or ""), tone if tone in self.TOKENS else "idle",
                 tuple(str(item) for item in facts if item), str(detail or "").strip())
        if parts != self._parts:
            self._parts = parts
            self._render()

    def tone(self) -> str:
        return self._parts[1]

    def text(self) -> str:  # noqa: D401 - Qt 命名
        """纯文字（测试、读屏、复制）。"""
        status, _tone, facts, detail = self._parts
        first = " · ".join(item for item in (status, *facts) if item)
        return "\n".join(item for item in (first, detail) if item)

    def changeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().changeEvent(event)
        if event.type() == QEvent.Type.StyleChange and self._parts[0]:
            self._render()

    def _render(self) -> None:
        status, tone, facts, detail = self._parts
        colour = theme_module.qcolor(
            theme_module.tokens(style_module.current_theme())[self.TOKENS[tone]]).name()
        first = " · ".join([f'<span style="color:{colour}; font-weight:500">{html.escape(status)}</span>',
                            *(html.escape(item) for item in facts)])
        body = html.escape(detail).replace("\n", "<br>")
        markup = (f'<p style="margin:0; line-height:{style_module.PARAGRAPH_LINE_HEIGHT}%">'
                  + first + (f"<br>{body}" if body else "") + "</p>")
        if QLabel.text(self) != markup:
            super().setText(markup)
        if self.accessibleName() != self.text():
            self.setAccessibleName(self.text())


class DeliveryFooter(QFrame):
    """底栏：左边一句说明，右边是这一刻能做的事，最多一个实心按钮。

    ``交付前``：生成交付（有必须处理的问题时换成「去处理」，旁边是「接受风险并交付」）；
    ``交付后``：打开文件夹、下载全部；
    ``交付后又改过``：两组都在，实心的是「生成交付」，下载退成灰按钮。
    """

    HEIGHT = 60

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("deliveryFooter")
        self.setFixedHeight(self.HEIGHT)
        row = QHBoxLayout(self)
        row.setContentsMargins(theme_module.SPACE["xl"], 0, theme_module.SPACE["xl"], 0)
        row.setSpacing(theme_module.SPACE["sm"])
        self.hint = style_module.ElideLabel("", parent=self)
        self.hint.setObjectName("deliveryHint")
        row.addWidget(self.hint, 1)

        self.risk_button = self._button(i18n.tr('接受风险并交付…'), "quiet", tip=i18n.tr(
            '仍有必须处理的问题时，写下说明并确认后继续交付；问题不会被删除'))
        self.open_folder_button = self._button(
            i18n.tr('打开文件夹'), "secondary", icon="folder", tip=i18n.tr(
                '在{v0}中打开这次交付的文件夹', v0=platform_ui.file_manager_name()))
        self.split = SplitButton(i18n.tr('下载全部'), "download",
                                 menu_name=i18n.tr('下载全部的其他方式'), parent=self)
        self.download_button = self.split.main
        self.zip_action = self.split.add_action("package", i18n.tr('打包 ZIP…'))
        self.save_package_action = self.split.add_action("save", i18n.tr('另存交付文件…'))
        self.save_package_action.setToolTip(i18n.tr(
            '另选一个文件夹，把这次交付的文件逐个复制过去（不会改动原交付）'))
        self.fix_button = self._button(i18n.tr('去处理必须处理的问题'), "primary", icon="shield-check")
        self.deliver_button = self._button(i18n.tr('审校完成后生成交付'), "primary")
        for widget in (self.risk_button, self.open_folder_button, self.split,
                       self.fix_button, self.deliver_button):
            row.addWidget(widget)

    def _button(self, text: str, kind: str, *, icon: str = "", tip: str = ""):
        button = style_module.ElideButton(text, self)
        style_module.set_button(button, kind, large=True)
        if icon:
            style_module.set_button_icon(button, icon)
        if tip:
            button.setToolTip(tip)
        return button

    def set_download_blocked(self, blocked: bool) -> None:
        """打包会失败时按钮就不可用，并在提示里说清楚原因（不是点了才报错）。"""
        self.download_button.setEnabled(not blocked)
        self.zip_action.setEnabled(not blocked)
        tip = (i18n.tr('这次交付里有文件缺失或校验失败，无法打包；请重新生成交付')
               if blocked else i18n.tr('把这一版的全部交付文件打包成一个 ZIP，并选择保存位置'))
        if self.download_button.toolTip() != tip:
            self.download_button.setToolTip(tip)

    def apply(self, *, frozen: bool, gate: bool, show_fix: bool, show_risk: bool) -> None:
        self.split.set_kind("secondary" if gate else "primary")
        self.split.setVisible(frozen)
        self.open_folder_button.setVisible(frozen)
        self.deliver_button.setVisible(gate and not show_fix)
        self.fix_button.setVisible(gate and show_fix)
        self.risk_button.setVisible(gate and show_risk)
