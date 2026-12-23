"""翻译页底栏：左边是整份进度（点开看分项字数），右边是保存状态。

:class:`FooterDock` 是准备页和审校页共用的底部：底栏上面可以多一句说明。
"""
from __future__ import annotations

from PySide6.QtCore import QEvent, QPointF, QSize, Qt
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from . import i18n, style as style_module, theme as theme_module, workbench_grid
from .status_widgets import ClickableLabel

HEIGHT = 36


class _Baseline:
    """底栏的一段文字，按字体自己的基线画。

    ``QLabel`` 按整行文字的实际高度居中：句子里有一个字符走了后备字体（比如「·」），
    或者标签得到了焦点，这一行就高出 1–2 px，和旁边的文字对不齐。
    """

    def tone(self) -> str:
        return "library-danger" if self.property("tone") == "error" else "library-ink-2"

    def shown(self) -> str:
        """画出来的那一句：放不下就带省略号，不切半个字。"""
        return self._fitted(self.text())

    def _fitted(self, *choices: str) -> str:
        """``choices`` 从长到短，写第一句放得下的；都放不下才省略最短的那句。"""
        metrics = self.fontMetrics()
        return next((text for text in choices if metrics.horizontalAdvance(text) <= self.width()),
                    metrics.elidedText(choices[-1], Qt.TextElideMode.ElideRight, self.width()))

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt naming
        painter = QPainter(self)
        painter.setFont(self.font())
        painter.setLayoutDirection(self.layoutDirection())
        painter.setPen(theme_module.qcolor(
            theme_module.tokens(style_module.current_theme())[self.tone()]))
        metrics = self.fontMetrics()
        baseline = (self.height() - metrics.height()) / 2 + metrics.ascent()
        shown = self.shown()
        left = self.width() - metrics.horizontalAdvance(shown) if self.isRightToLeft() else 0
        painter.drawText(QPointF(left, baseline), shown)


class FooterText(_Baseline, QLabel):
    def __init__(self) -> None:
        super().__init__("")
        self.setObjectName("footerText")


class FooterLink(_Baseline, ClickableLabel):
    """能点的一段：指针停在上面或键盘走到时用强调色。

    窗口窄时换成短写法，再放不下才省略。``text()`` 和读屏名称始终是完整的一句，
    没写全时完整的一句也在悬停提示里。
    """

    def __init__(self, tip: str) -> None:
        super().__init__("")
        self.setObjectName("wordTotal")
        self._tip = tip
        self._shorter: tuple[str, ...] = ()
        self._sync_tip()

    def setText(self, text: str, *shorter: str) -> None:  # noqa: N802 - Qt naming
        """``shorter`` 是窄的时候可以换上的写法，从长到短。"""
        self._shorter = shorter
        super().setText(text)
        self._sync_tip()
        self.update()

    def shown(self) -> str:
        return self._fitted(self.text(), *self._shorter)

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt naming
        """只有它让位：旁边的待处理数和保存状态要保持完整。"""
        return QSize(0, super().minimumSizeHint().height())

    def _sync_tip(self) -> None:
        tip = self._tip if self.shown() == self.text() else self.text()
        if tip != self.toolTip():
            self.setToolTip(tip)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().resizeEvent(event)
        self._sync_tip()

    def changeEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().changeEvent(event)
        if event.type() == QEvent.Type.FontChange and hasattr(self, "_tip"):
            self._sync_tip()

    def tone(self) -> str:
        return "accent" if self.underMouse() or self.hasFocus() else super().tone()

    def enterEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().enterEvent(event)
        self.update()

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().leaveEvent(event)
        self.update()


class FooterDock(QFrame):
    """不跟着内容滚的一整块：上面一句说明（可以没有），下面是底栏。

    发丝线画在整块的最上面：滚动的内容在这条线后面消失，不会贴着说明被切掉半行。
    """

    def __init__(self, note: QWidget, footer: QWidget, *, margin: int) -> None:
        super().__init__()
        self.setObjectName("footerDock")
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        # 说明和底栏是一件事，中间不再空一大块。
        note.setContentsMargins(margin, theme_module.SPACE["md"], theme_module.SPACE["xl"], 0)
        column.addWidget(note)
        column.addWidget(footer)


def build(bench) -> QWidget:
    """建好底栏，把标签挂到 ``bench`` 上，返回这一行。"""
    bar = QFrame()
    bar.setObjectName("workbenchFooter")
    bar.setFixedHeight(HEIGHT)
    row = QHBoxLayout(bar)
    row.setContentsMargins(workbench_grid.MARGIN, 0, workbench_grid.TEXT_TAIL, 0)
    row.setSpacing(theme_module.SPACE["md"])
    # 字数只有一处：这一行本身可点，点开浮窗看分项与当前段 / 所选段。
    bench.word_total_label = FooterLink(i18n.tr('字数统计'))
    bench.word_total_label.clicked.connect(bench._show_word_count)
    # 当前段 / 所选段的词数只写在浮窗里，不占底栏。
    bench.word_selection_label = QLabel("")
    bench.word_selection_label.setObjectName("hint")
    bench.word_selection_label.setWordWrap(True)
    bench.word_pending_label = FooterText()
    bench.save_state_label = FooterText()
    row.addWidget(bench.word_total_label)
    row.addWidget(bench.word_pending_label)
    row.addStretch(1)
    row.addWidget(bench.save_state_label)
    sync_save_state(bench)
    return bar


def sync_save_state(bench) -> None:
    """正在保存时说正在保存；有没提交的草稿就说草稿；都没有才写「已保存」。"""
    text = str(getattr(bench, "_save_status", "") or "")
    if not text and getattr(bench, "job_id", ""):
        drafts = bench._dirty or getattr(bench, "_draft_count", 0)
        text = i18n.tr('有未提交草稿') if drafts else i18n.tr('已保存')
    label = bench.save_state_label
    if label.text() != text:
        label.setText(text)
        label.setProperty("tone", "error" if i18n.tr('保存失败') in text else "")
        style_module.repolish(label)
