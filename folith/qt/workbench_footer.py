"""翻译页底栏：左边是整份进度（点开看分项字数），右边是保存状态。"""
from __future__ import annotations

from PySide6.QtCore import QPointF
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QWidget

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

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt naming
        painter = QPainter(self)
        painter.setFont(self.font())
        painter.setLayoutDirection(self.layoutDirection())
        painter.setPen(theme_module.qcolor(
            theme_module.tokens(style_module.current_theme())[self.tone()]))
        metrics = self.fontMetrics()
        baseline = (self.height() - metrics.height()) / 2 + metrics.ascent()
        painter.drawText(QPointF(0, baseline), self.text())


class FooterText(_Baseline, QLabel):
    def __init__(self) -> None:
        super().__init__("")
        self.setObjectName("footerText")


class FooterLink(_Baseline, ClickableLabel):
    """能点的一段：指针停在上面或键盘走到时用强调色。"""

    def __init__(self) -> None:
        super().__init__("")
        self.setObjectName("wordTotal")

    def tone(self) -> str:
        return "accent" if self.underMouse() or self.hasFocus() else super().tone()

    def enterEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().enterEvent(event)
        self.update()

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().leaveEvent(event)
        self.update()


def build(bench) -> QWidget:
    """建好底栏，把标签挂到 ``bench`` 上，返回这一行。"""
    bar = QFrame()
    bar.setObjectName("workbenchFooter")
    bar.setFixedHeight(HEIGHT)
    row = QHBoxLayout(bar)
    row.setContentsMargins(workbench_grid.MARGIN, 0, workbench_grid.TEXT_TAIL, 0)
    row.setSpacing(theme_module.SPACE["md"])
    # 字数只有一处：这一行本身可点，点开浮窗看分项与当前段 / 所选段。
    bench.word_total_label = FooterLink()
    bench.word_total_label.setToolTip(i18n.tr('字数统计'))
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
