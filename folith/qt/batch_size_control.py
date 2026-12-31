"""「批次大小」这一项：一行三个预设，最右是「自定义大小」的入口，点开才出现滑块；
下面是一句「适合多大上下文的模型」。

对外的取值接口与 :class:`folith.qt.style.SegmentedControl` 相同（``value`` /
``set_value`` / ``set_options`` / ``button`` / ``changed``），准备面板照原样读写。
"""
from __future__ import annotations

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QSlider, QVBoxLayout, QWidget

from folith.application import batch_size
from folith.application.task_setup import BATCH_PROFILES

from . import i18n
from . import icons
from . import style as style_module
from . import theme as theme_module

_DEFAULT = "保守"


class _StepSlider(QSlider):
    """设置页要滚动：鼠标停在滑块上滚轮时翻页，不改数值。"""

    def wheelEvent(self, event) -> None:  # noqa: N802 - Qt API
        event.ignore()


class BatchSizeControl(QWidget):
    changed = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(theme_module.SPACE["sm"])
        self.presets = style_module.SegmentedControl([])
        self.presets.changed.connect(self._pick_preset)
        head = QWidget()
        column.addWidget(head)
        top = QHBoxLayout(head)
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(theme_module.SPACE["md"])
        title = QLabel(i18n.tr('批次大小'))
        title.setObjectName("rowTitle")
        top.addWidget(title, 1)
        top.addWidget(self.presets)
        # 入口同时显示当前字符数：滑块收起时也读得到，自定义值没有对应的预设可亮。
        self.custom_button = QPushButton()
        self.custom_button.setCheckable(True)
        self.custom_button.setIcon(icons.icon("sliders", 14, "text-secondary"))
        self.custom_button.setIconSize(QSize(14, 14))
        self.custom_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.custom_button.setToolTip(i18n.tr('自定义大小'))
        style_module.set_button(self.custom_button, "quiet", small=True)
        top.addWidget(self.custom_button)

        self.slider_row = QWidget()
        column.addWidget(self.slider_row)
        row = QHBoxLayout(self.slider_row)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(theme_module.SPACE["sm"])
        # 滑块按「第几格」取值：键盘左右键正好走一格 400 字符。
        self.slider = _StepSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, (batch_size.MAX_CHARS - batch_size.MIN_CHARS)
                             // batch_size.STEP_CHARS)
        self.slider.setPageStep(2)
        self.slider.setMinimumWidth(150)
        self.slider.setAccessibleName(i18n.tr('自定义大小'))
        self.slider.valueChanged.connect(self._slide)
        row.addWidget(self.slider, 1)
        self.amount = QLabel("")
        self.amount.setObjectName("hint")
        row.addWidget(self.amount)
        self.slider_row.setVisible(False)
        self.custom_button.toggled.connect(self._show_custom)

        # 说明占整行：各语言长短差很多，挤在左半列会折成七八行。
        self.hint = QLabel("")
        self.hint.setObjectName("hint")
        self.hint.setWordWrap(True)
        column.addWidget(self.hint)
        self.hint.setVisible(False)

        self._value = ""
        self._syncing = False
        self.set_value(_DEFAULT)

    # -- 与 SegmentedControl 相同的取值接口 -------------------------------------
    def value(self) -> str:
        return self._value

    def set_value(self, value: str) -> None:
        """程序性设置：不发 ``changed``。读不懂的值按「稳妥」显示。"""
        params = batch_size.params_for(value, BATCH_PROFILES)
        self._value = str(value) if params else _DEFAULT
        self._sync()

    def set_options(self, options: list[tuple[str, str]]) -> None:
        self.presets.set_options(options)
        self._sync()

    def button(self, value: str):
        return self.presets.button(value)

    def chars(self) -> int:
        return (batch_size.params_for(self._value, BATCH_PROFILES)
                or batch_size.params_for(_DEFAULT, BATCH_PROFILES))[1]

    def set_hint(self, text: str) -> None:
        """说明平时在悬停提示和读屏描述里，调滑块时才写在下面。"""
        self.hint.setText(text)
        self.setToolTip(text)
        self.presets.setAccessibleDescription(text)

    # -- 内部 -------------------------------------------------------------------
    def _sync(self) -> None:
        self._syncing = True
        try:
            chars = self.chars()
            self.slider.setValue((chars - batch_size.MIN_CHARS) // batch_size.STEP_CHARS)
            self.presets.set_value(self._value if self._value in BATCH_PROFILES else "")
            amount = i18n.tr('{count} 字符', count=format(chars, ","))
            self.amount.setText(amount)
            self.slider.setAccessibleDescription(amount)
            self.custom_button.setText(format(chars, ","))
            self.custom_button.setAccessibleName(f"{i18n.tr('自定义大小')} · {amount}")
        finally:
            self._syncing = False

    def _show_custom(self, opened: bool) -> None:
        self.slider_row.setVisible(opened)
        self.hint.setVisible(opened)

    def _pick_preset(self, value: str) -> None:
        self._commit(value)

    def _slide(self, step: int) -> None:
        if not self._syncing:
            self._commit(batch_size.profile_for_chars(
                batch_size.MIN_CHARS + step * batch_size.STEP_CHARS, BATCH_PROFILES))

    def _commit(self, value: str) -> None:
        if value == self._value:
            return
        self._value = value
        self._sync()
        self.changed.emit(value)


def hint_text(chars: int, language_code: str = "", *, is_local: bool = False) -> str:
    """预设下面那句说明：适合多大上下文的模型，以及这个大小的代价。"""
    context = batch_size.recommended_context_k(chars, language_code)
    parts = [i18n.tr('适合上下文 {v0}K 及以上的模型（估算，已给思考内容留余量）。', v0=context)]
    if is_local:
        parts.append(i18n.tr('本机模型请确认加载时设置的上下文不小于这个值。'))
    if chars <= 2400:
        parts.append(i18n.tr('批次小：请求次数多，单次最稳。'))
    elif chars <= 4800:
        parts.append(i18n.tr('批次适中：请求更少；长文档先译一章确认质量。'))
    else:
        parts.append(i18n.tr('批次大：请求最少，但更容易漏段或超时；长文档先译一章确认质量。'))
    return ("" if i18n.language() == "zh-CN" else " ").join(parts)
