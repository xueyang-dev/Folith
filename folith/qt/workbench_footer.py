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

    文字是自己画的，所以放不下时也要自己省略。``text()`` 和读屏名称始终是完整的一句，
    没写全时完整的一句也在悬停提示里。
    """

    #: 写得全的时候的悬停提示。
    _tip = ""
    #: 窄的时候可以换上的写法，从长到短。
    _shorter: tuple[str, ...] = ()

    def tone(self) -> str:
        return "library-danger" if self.property("tone") == "error" else "library-ink-2"

    def shown(self) -> str:
        """画出来的那一句：写第一句放得下的；都放不下才省略最短的，不切半个字。"""
        metrics, choices = self.fontMetrics(), (self.text(), *self._shorter)
        return next((text for text in choices if self.width_of(text) <= self.width()),
                    metrics.elidedText(choices[-1], Qt.TextElideMode.ElideRight, self.width()))

    def width_of(self, text: str) -> int:
        return self.fontMetrics().horizontalAdvance(text)

    def least(self) -> int:
        """最短的写法要多宽。"""
        return self.width_of((self.text(), *self._shorter)[-1])

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt naming
        """谁让多少由 :class:`WorkbenchFooter` 分，不撑住窗口的最小宽度。"""
        return QSize(0, super().minimumSizeHint().height())

    def setText(self, text: str, *shorter: str) -> None:  # noqa: N802 - Qt naming
        """``shorter`` 是窄的时候可以换上的写法，从长到短。"""
        self._shorter = shorter
        super().setText(text)
        self._sync_tip()
        self.update()

    def _sync_tip(self) -> None:
        tip = self._tip if self.shown() == self.text() else self.text()
        if tip != self.toolTip():
            self.setToolTip(tip)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().resizeEvent(event)
        self._sync_tip()

    def changeEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().changeEvent(event)
        if event.type() == QEvent.Type.FontChange:
            self._sync_tip()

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

    窗口窄时换成短写法，再放不下才省略。
    """

    def __init__(self, tip: str) -> None:
        super().__init__("")
        self.setObjectName("wordTotal")
        self._tip = tip
        self._sync_tip()

    def tone(self) -> str:
        return "accent" if self.underMouse() or self.hasFocus() else super().tone()

    def enterEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().enterEvent(event)
        self.update()

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().leaveEvent(event)
        self.update()


class WorkbenchFooter(QFrame):
    """底栏这一行，自己分宽度：先由字数换短写法；还不够，才由另外两段里长的那段省略。

    交给布局平均分的话，字体宽一点，字数就会被挤到一个字也不剩。
    """

    def __init__(self, total: FooterLink, pending: FooterText, saved: FooterText) -> None:
        super().__init__()
        self.setObjectName("workbenchFooter")
        self.setFixedHeight(HEIGHT)
        self._total, self._others = total, (pending, saved)
        row = QHBoxLayout(self)
        row.setContentsMargins(workbench_grid.MARGIN, 0, workbench_grid.TEXT_TAIL, 0)
        row.setSpacing(theme_module.SPACE["md"])
        row.addWidget(total)
        row.addWidget(pending)
        row.addStretch(1)
        row.addWidget(saved)

    def _share(self) -> None:
        room = self.layout().contentsRect().width() - 2 * self.layout().spacing()
        widths = [label.sizeHint().width() for label in self._others]
        spare = max(0, room - min(self._total.least(), room // 3))
        if sum(widths) > spare:         # 长的先让，让到两段一样长再一起让
            most = max(spare - min(widths), spare // 2)
            widths = [min(width, most) for width in widths]
        for label, width in zip((self._total, *self._others),
                                (max(0, room - sum(widths)), *widths)):
            if label.maximumWidth() != width:
                label.setMaximumWidth(width)

    def event(self, event) -> bool:
        if event.type() == QEvent.Type.LayoutRequest:
            self._share()
        return super().event(event)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().resizeEvent(event)
        self._share()
        self.layout().activate()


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
    # 字数只有一处：这一行本身可点，点开浮窗看分项与当前段 / 所选段。
    bench.word_total_label = FooterLink(i18n.tr('字数统计'))
    bench.word_total_label.clicked.connect(bench._show_word_count)
    # 当前段 / 所选段的词数只写在浮窗里，不占底栏。
    bench.word_selection_label = QLabel("")
    bench.word_selection_label.setObjectName("hint")
    bench.word_selection_label.setWordWrap(True)
    bench.word_pending_label = FooterText()
    bench.save_state_label = FooterText()
    bar = WorkbenchFooter(bench.word_total_label, bench.word_pending_label, bench.save_state_label)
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
