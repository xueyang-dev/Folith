"""顶栏主按钮：放不下完整的一句时整句换成短的，不截成「Traiter les pr…」。

动作和数量是用户决定点不点的依据，省略号恰好截掉末尾的数量。所以每个动作备一句短的
（「处理（3）」），完整的一句留在悬停提示和读屏名称里。什么时候换由顶栏决定
（:meth:`WorkbenchHeader._share_room`），换了以后按钮也跟着收窄，不留一大块空底。
"""
from __future__ import annotations

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import QPushButton

from .style import ElideButton


class ActionButton(ElideButton):
    """``setText(完整, 短)``。``text()`` 始终是完整的一句，画出来的看宽度。"""

    #: 字宽带小数时，``_chrome`` 随当前文字取整会差一两个像素；多留这么多才不会误判放不下。
    SLACK = 2
    _short = ""
    _brief = _hold = False

    def setText(self, text: str, short: str = "") -> None:  # noqa: N802 - Qt 命名
        if (str(text or ""), str(short or "")) == (self.text(), self._short):
            return
        self._short = str(short or "")
        super().setText(text)
        self.updateGeometry()

    def set_brief(self, brief: bool, *, hold: bool) -> None:
        """``hold``：这一句的宽度不让给旁边的控件（运行状态会一起参与压缩）。"""
        if (brief, hold) != (self._brief, self._hold):
            self._brief, self._hold = brief, hold
            self._apply_elide()
            self.updateGeometry()

    def shown(self) -> str:
        """现在画出来的文字。"""
        return QPushButton.text(self).replace("&&", "&")

    def _words(self, brief: bool) -> str:
        return self._short if brief and self._short else self.text()

    def width_for(self, brief: bool) -> int:
        """写全长句或短句要多宽。"""
        return self._chrome() + self._advance(self._words(brief)) + self.SLACK

    def _chrome(self) -> int:
        """文字以外占的宽度（内边距）。"""
        return ElideButton.sizeHint(self).width() - self._advance(self.text())

    def _advance(self, text: str) -> int:
        return self.fontMetrics().horizontalAdvance(text)

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt 命名
        return QSize(self.width_for(self._brief), ElideButton.sizeHint(self).height())

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt 命名
        return self.sizeHint() if self._hold else super().minimumSizeHint()

    def _apply_elide(self) -> None:
        words = self._words(self._brief)
        room = self.width() - self._chrome()
        if self.width() > 0 and self._advance(words) > room:
            if self._short and self._advance(self._short) <= room:
                words = self._short
            else:
                words = self.fontMetrics().elidedText(
                    words, Qt.TextElideMode.ElideRight, max(room, 20))
        QPushButton.setText(self, words.replace("&", "&&"))
        self._apply_tooltip()
