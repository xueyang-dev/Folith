"""输入框的提示按实际宽度挑一句：放得下就写全，放不下就换短的，绝不写半句。

字体有宽有窄，窗口也会变窄，光把文案缩短没有底。完整的说明始终在悬停提示和读屏名称里。
"""
from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QEvent, QObject
from PySide6.QtWidgets import QLineEdit


class FittingPlaceholder(QObject):
    """``choices`` 从长到短；连最短的都放不下就不写（图标和按钮还在）。

    ``room`` 给出写某一句时能用的宽度，``changed`` 在换了一句之后调用。提示不参与输入框的 ``sizeHint``，所以换一句不会
    反过来改变宽度，也就不会来回跳。
    """

    def __init__(self, field: QLineEdit, *choices: str,
                 room: Callable[[str], int] | None = None,
                 changed: Callable[[], None] | None = None) -> None:
        super().__init__(field)
        self._field = field
        self.choices = choices
        self._room = room or (lambda _choice: field.width() - 16)
        self._changed = changed
        field.installEventFilter(self)
        self.fit()

    def fit(self) -> None:
        metrics = self._field.fontMetrics()
        text = next((choice for choice in self.choices
                     if metrics.horizontalAdvance(choice) <= self._room(choice)), "")
        if text != self._field.placeholderText():
            self._field.setPlaceholderText(text)
            if self._changed is not None:
                self._changed()

    def eventFilter(self, _watched, event) -> bool:  # noqa: N802 - Qt naming
        if event.type() in (QEvent.Type.Resize, QEvent.Type.FontChange,
                            QEvent.Type.StyleChange):
            self.fit()
        return False
