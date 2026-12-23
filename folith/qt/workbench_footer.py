"""翻译页底栏：左边是整份进度（点开看分项字数），右边是保存状态。"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QWidget

from . import i18n, style as style_module, theme as theme_module, workbench_grid
from .status_widgets import ClickableLabel

HEIGHT = 36


def build(bench) -> QWidget:
    """建好底栏，把标签挂到 ``bench`` 上，返回这一行。"""
    bar = QFrame()
    bar.setObjectName("workbenchFooter")
    bar.setFixedHeight(HEIGHT)
    row = QHBoxLayout(bar)
    row.setContentsMargins(workbench_grid.MARGIN, 0, workbench_grid.TEXT_TAIL, 0)
    row.setSpacing(theme_module.SPACE["md"])
    # 字数只有一处：这一行本身可点，点开浮窗看分项与当前段 / 所选段。
    bench.word_total_label = ClickableLabel("")
    bench.word_total_label.setObjectName("wordTotal")
    bench.word_total_label.setToolTip(i18n.tr('字数统计'))
    bench.word_total_label.clicked.connect(bench._show_word_count)
    # 当前段 / 所选段的词数只写在浮窗里，不占底栏。
    bench.word_selection_label = QLabel("")
    bench.word_selection_label.setObjectName("hint")
    bench.word_selection_label.setWordWrap(True)
    bench.word_pending_label = _text()
    bench.save_state_label = _text()
    row.addWidget(bench.word_total_label)
    row.addWidget(bench.word_pending_label)
    row.addStretch(1)
    row.addWidget(bench.save_state_label)
    sync_save_state(bench)
    return bar


def _text() -> QLabel:
    """不能点的一段文字，和左边能点的那段落在同一条基线上。

    能获得焦点的 ``QLabel`` 由 Qt 换一套排版来画，比普通的高 1–2 px。这里让普通的也走
    那一套，但不接受焦点。
    """
    label = QLabel()
    label.setObjectName("footerText")
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByKeyboard)
    label.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    return label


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
