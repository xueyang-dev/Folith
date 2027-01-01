"""工作台的就地编辑：译文就在中间的双语对照里改，没有第二个编辑位置。

设计约定见 ``docs/agent-inspector-workspace.md``（"一个内容只能有一个可写位置"）：

* 中间网格是唯一编辑区。当前选中的那一行展开：原文整段换行显示，译文格变成
  编辑框；其余行仍是一行一段的轻量表格（6000 多段的书也不会建几千个编辑框）。
* 编辑框只有**一个**，随当前行移动（它浮在表格视口上，按单元格位置摆放）。
  后台刷新不会重建它，所以光标、撤销历史和未提交文字都不会丢。
* 保存按需浮现：内容没变时编辑框下面什么都没有；改了才出现"● 未保存　保存"。
  ⌘S 保存，⌘↩ 保存并进入下一段。
* 对段落的其他操作（审校、重译、排除、段落结构、查看原位置）在右侧操作栏，
  作用于表格里选中的行。
"""
from __future__ import annotations

from PySide6.QtCore import QEvent, QPointF, QRect, QRectF, Qt, Signal
from PySide6.QtGui import (QFontMetrics, QKeySequence, QPainter, QPen, QTextCursor, QTextDocument,
                           QTextOption)
from PySide6.QtWidgets import QApplication
from PySide6.QtWidgets import (
    QHBoxLayout, QLabel, QPlainTextDocumentLayout, QPlainTextEdit, QStyleOptionViewItem,
    QTableView, QVBoxLayout, QWidget,
)

import dataclasses
import math
from bisect import bisect_left
from functools import lru_cache

from . import components
from . import i18n
from . import style as style_module
from . import theme as theme_module
from . import workbench_grid
from .flow_layout import FlowRow
from .source_select import SourceDragSelect


def clear_reverted_draft(view, clear_draft) -> None:
    """Drop an autosaved draft once the editor is back on its committed text."""
    row = view._rows_by_uid.get(view._loaded_uid)
    if row is None or row.target != view._loaded_text:
        return
    try:
        clear_draft(view.job_id, view._loaded_uid)
    except Exception:  # noqa: BLE001 - keep typing usable if draft cleanup fails
        return
    if not row.has_draft:
        return
    row = dataclasses.replace(row, has_draft=False, draft_text="", stale_draft=False)
    view._rows_by_index[row.index] = view._rows_by_uid[row.segment_uid] = row
    if (position := view._pos_by_index.get(row.index)) is not None:
        view._rows[position] = row
    if 0 <= row.index < len(view._all_rows) and view._all_rows[row.index].index == row.index:
        view._all_rows[row.index] = row


@lru_cache(maxsize=4096)
def cell_direction(text: str, language: str | None = None) -> Qt.LayoutDirection:
    """一格文字的书写方向：优先语言设定，再按强方向字符的多少判断（阿拉伯语、希伯来语……从右往左）。"""
    from folith.textual import text_direction

    return (Qt.LayoutDirection.RightToLeft if text_direction(text, language) == "rtl"
            else Qt.LayoutDirection.LeftToRight)

#: 普通行的高度（与表格默认行高一致）。
ROW_HEIGHT = workbench_grid.ROW_HEIGHT
#: 展开行里，编辑框下面那一条（未保存提示与保存按钮）的**最小**高度。
#: 实际高度按列宽动态计算：按钮折行后保存条会变高（见 InlineSegmentEditor.footer_height）。
FOOTER_HEIGHT = 32
#: 编辑框最少显示的行数：短句也要一眼看出"这里可以写"。
MIN_EDITOR_LINES = 2


def set_text_direction(edit, direction: Qt.LayoutDirection) -> None:
    """编辑框按书写方向排：只改 layoutDirection 不够——文档的段落方向和对齐不跟着变，
    阿拉伯语译文仍是左对齐（试用反馈图 5）。"""
    if edit.layoutDirection() != direction:
        edit.setLayoutDirection(direction)
    document = edit.document()
    option = document.defaultTextOption()
    rtl = direction == Qt.LayoutDirection.RightToLeft
    alignment = Qt.AlignmentFlag.AlignAbsolute | (
        Qt.AlignmentFlag.AlignRight if rtl else Qt.AlignmentFlag.AlignLeft)
    if option.textDirection() == direction and option.alignment() == alignment:
        return
    option.setTextDirection(direction)
    option.setAlignment(alignment)
    document.setDefaultTextOption(option)


#: 编辑框自带撤销历史的深度上限。QPlainTextEdit 的 undo 栈覆盖键盘输入；这里额外
#: 记一份文本快照，用来处理**整段文字被程序化替换**（辅助功能/AX 客户端设置输入框
#: 的值、输入法整段上屏等）的情况——那条路径不会进 Qt 的 undo 栈，⌘Z 于是什么都不做
#: （验收记录：第 18 段输入 x 后按 ⌘Z 仍显示 x[2]）。
UNDO_HISTORY_LIMIT = 200


class _ReadingLayout(QPlainTextDocumentLayout):
    """让纯文本框按阅读行距（拉丁 1.5 / 中文 1.7，F6）排，和表格里画的字逐行对齐。

    ``QPlainTextEdit`` 不理会块格式里的行高，所以选中一段时文字会往上收。Qt 画字、算光标、
    点选位置之前都会先问 :meth:`blockBoundingRect`，在这里把每一行挪到
    :func:`folith.qt.style.reading_layout` 会给的位置。
    """

    def __init__(self, document: QTextDocument) -> None:
        super().__init__(document)
        self._ratio = style_module.reading_line_height("")
        document.contentsChanged.connect(self._measure)

    def _measure(self) -> None:
        self._ratio = style_module.reading_line_height(self.document().toPlainText())

    def blockBoundingRect(self, block):  # noqa: N802 - Qt 命名
        rect = super().blockBoundingRect(block)
        if not block.isValid() or not block.isVisible():
            return rect
        layout, step = block.layout(), self._ratio * _font_pixels(self.document().defaultFont())
        y = 0.0
        for number in range(layout.lineCount()):
            line = layout.lineAt(number)
            if abs(line.y() - y) > 0.01:
                line.setPosition(QPointF(line.x(), y))
            y += max(step, line.height())
        rect.setHeight(y)
        return rect


def use_reading_layout(edit: QPlainTextEdit) -> None:
    """给 ``edit`` 换上按阅读行距排、没有边距的文档。"""
    document = QTextDocument(edit)
    document.setDefaultFont(edit.font())
    layout = _ReadingLayout(document)
    document.setDocumentLayout(layout)
    document.setDocumentMargin(0)
    edit.setDocument(document)
    # Qt 只拿指针；Python 这边的对象要和编辑框活得一样久，否则一重排就访问已释放的内存。
    edit._reading_document = (document, layout)


class _TargetEdit(QPlainTextEdit):
    """译文编辑框：⌘↩ 交给工作台（保存并进入下一段），Esc 把焦点还给表格。

    ⌘Z / ⇧⌘Z 优先交给 Qt 的原生撤销栈；原生栈为空但文字被程序化换过时，退回本类
    记录的文本快照，保证「撤销」在任何一种输入方式下都真的撤销。
    """

    commitAndNext = Signal()
    escaped = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        use_reading_layout(self)
        self._undo_history: list[str] = []
        self._redo_history: list[str] = []
        self._tracked_text = ""
        self._restoring = False
        self._native_edit_action = False
        self.document().contentsChanged.connect(self._record_text_change)

    def setPlainText(self, text: str) -> None:  # noqa: N802 - Qt 命名
        """程序化装载（切换段落、后台译文到达）是新基线，不当成可撤销的用户编辑。"""
        super().setPlainText(text)
        if not self._restoring:
            self._undo_history.clear()
            self._redo_history.clear()
            self._tracked_text = str(text or "")

    def _record_text_change(self) -> None:
        """记下每次文本变化的上一版，供原生 undo 栈为空时回退。"""
        text = self.toPlainText()
        if self._restoring or self._native_edit_action:
            self._tracked_text = text
            return
        if text == self._tracked_text:
            return
        self._undo_history.append(self._tracked_text)
        if len(self._undo_history) > UNDO_HISTORY_LIMIT:
            del self._undo_history[0]
        self._redo_history.clear()
        self._tracked_text = text

    @staticmethod
    def _undo_pressed(event) -> bool:
        if event.matches(QKeySequence.StandardKey.Undo):
            return True
        modifiers = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
        # Qt 在 macOS 把 ⌘ 报成 ControlModifier；这里也接受 Meta，避免平台差异
        # 让撤销键静默失效。只认 Z，不抢 AltGr 等组合。
        return (event.key() == Qt.Key.Key_Z
                and modifiers in (Qt.KeyboardModifier.ControlModifier,
                                  Qt.KeyboardModifier.MetaModifier))

    @staticmethod
    def _redo_pressed(event) -> bool:
        if event.matches(QKeySequence.StandardKey.Redo):
            return True
        modifiers = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
        control = Qt.KeyboardModifier.ControlModifier
        shift = Qt.KeyboardModifier.ShiftModifier
        return ((event.key() == Qt.Key.Key_Z and modifiers in (
                    control | shift, Qt.KeyboardModifier.MetaModifier | shift))
                or (event.key() == Qt.Key.Key_Y and modifiers in (
                    control, Qt.KeyboardModifier.MetaModifier)))

    def _apply_programmatic_text(self, text: str) -> None:
        self._restoring = True
        try:
            super().setPlainText(text)
        finally:
            self._restoring = False
        self._tracked_text = text
        cursor = self.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        self.setTextCursor(cursor)

    def _history_step(self, source: list[str], target: list[str]) -> bool:
        if not source:
            return False
        text = source.pop()
        target.append(self.toPlainText())
        self._apply_programmatic_text(text)
        return True

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and (
                event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
                == Qt.KeyboardModifier.ControlModifier):
            self.commitAndNext.emit()
            event.accept()
            return
        if event.key() == Qt.Key.Key_Escape:
            self.escaped.emit()
            event.accept()
            return
        if self._undo_pressed(event):
            if self.document().isUndoAvailable():
                # 键盘输入的撤销仍走 Qt 原生栈（保留光标/选区的 Qt 语义）。
                self._native_edit_action = True
                try:
                    super().keyPressEvent(event)
                finally:
                    self._native_edit_action = False
            else:
                self._history_step(self._undo_history, self._redo_history)
            event.accept()
            return
        if self._redo_pressed(event):
            if self.document().isRedoAvailable():
                self._native_edit_action = True
                try:
                    super().keyPressEvent(event)
                finally:
                    self._native_edit_action = False
            else:
                self._history_step(self._redo_history, self._undo_history)
            event.accept()
            return
        super().keyPressEvent(event)


class _EditorFrame(QWidget):
    """编辑框的圆角框：白底，有焦点时是 1.5px 强调色，没焦点时是浅一档的线。

    样式表画不出 1.5px 的边，也算不准里面的字该落在哪，所以自己画。
    """

    LINE = 1.5

    def __init__(self, edit: QPlainTextEdit) -> None:
        super().__init__()
        self.edit = edit
        layout = QVBoxLayout(self)
        layout.setContentsMargins(workbench_grid.TEXT_LEAD, workbench_grid.EDITOR_PAD_Y,
                                  workbench_grid.TEXT_LEAD, workbench_grid.EDITOR_PAD_Y)
        layout.addWidget(edit)
        edit.installEventFilter(self)

    def eventFilter(self, watched, event) -> bool:  # noqa: N802 - Qt 命名
        if event.type() in (QEvent.Type.FocusIn, QEvent.Type.FocusOut):
            self.update()
        return super().eventFilter(watched, event)

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self.edit.setFocus(Qt.FocusReason.MouseFocusReason)      # 点在留白上也是点编辑框
        super().mousePressEvent(event)

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt 命名
        tokens = theme_module.tokens(style_module.current_theme())
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        inset = self.LINE / 2
        painter.setPen(QPen(theme_module.qcolor(
            tokens["accent" if self.edit.hasFocus() else "accent-border"]), self.LINE))
        painter.setBrush(theme_module.qcolor(tokens["bg-library"]))
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(inset, inset, -inset, -inset), 8, 8)


class InlineSegmentEditor(QWidget):
    """浮在表格视口上的编辑框 + 按需出现的保存条。"""

    def __init__(self, table: QTableView) -> None:
        super().__init__(table.viewport())
        self.setObjectName("inlineEditor")
        self._table = table
        self.edit = _TargetEdit()
        self.edit.setObjectName("targetEdit")
        self.edit.setPlaceholderText(i18n.tr('在这里输入译文'))
        self.edit.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.edit.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.edit.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)

        self.state_label = QLabel("")
        self.state_label.setObjectName("inlineState")
        # 提示文字只是加速键说明：放不下就省略，完整文字留在悬停提示里。它不能
        # 和按钮抢宽度——按钮被压到半截字时，"保存"就不可辨了（S3-01）。
        self.hint_label = style_module.ElideLabel(
            i18n.tr('{v0} 保存 · {v1} 保存并进入下一段',
                    v0=components.key_hint_text("save"),
                    v1=components.key_hint_text("save_next")))
        self.hint_label.setObjectName("hint")
        # #524: the save buttons carry the shared keycaps; keep this legacy
        # elide label as a hidden accessibility/tooltip fallback only.
        self.hint_label.setVisible(False)

        # 保存条分两层：上面一行是"● 未保存 + 快捷键提示"，下面一层是动作按钮。
        # 按钮走 FlowRow：译文列在 1280 逻辑 px 下只有约 280–400 px，英文/西语/俄语
        # 的 "Discard changes / Save and next" 单行放不下，折行而不是硬裁（S3-01）。
        # 高度随折行层数变化，见 :meth:`footer_height`。
        self.footer = QWidget()
        self._footer_layout = QVBoxLayout(self.footer)
        self._footer_layout.setContentsMargins(0, 2, 0, 0)
        self._footer_layout.setSpacing(theme_module.SPACE["xs"])
        # 先挂空布局再填控件：先填后挂会让 PySide 给每个条目留下 QWidgetItem
        # 包装器，浮层销毁后包装器残留（见 tests/qt_layout_item_wrapper_test.py）。
        status_row = QHBoxLayout()
        status_row.setContentsMargins(0, 0, 0, 0)
        status_row.setSpacing(theme_module.SPACE["sm"])
        self._footer_layout.addLayout(status_row)
        self._footer_buttons = FlowRow(spacing=theme_module.SPACE["sm"], fill=False)
        self._footer_layout.addLayout(self._footer_buttons)
        status_row.addWidget(self.state_label, 0)
        status_row.addWidget(self.hint_label, 1)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.edit.setFrameShape(QPlainTextEdit.Shape.NoFrame)
        self.frame = _EditorFrame(self.edit)
        layout.addWidget(self.frame, 1)
        layout.addWidget(self.footer)
        self.footer.setVisible(False)
        self.hide()

        # 展开行的原文：只读、可选中（选中一个词即可「加入术语库」）。与编辑框同为
        # 视口上的浮层，由工作台按原文格摆放；表格本身在这一格不再画字。
        self.source_view = QPlainTextEdit(table.viewport())
        use_reading_layout(self.source_view)
        self.source_view.setObjectName("inlineSource")
        self.source_view.setReadOnly(True)
        self.source_view.setFrameShape(QPlainTextEdit.Shape.NoFrame)
        self.source_view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.source_view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.source_view.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.source_view.hide()
        self.source_drag = SourceDragSelect(table, self.source_view)

    def set_source(self, text: str) -> None:
        if self.source_view.toPlainText() != (text or ""):
            self.source_view.setPlainText(text or "")

    def hide_all(self) -> None:
        if self.isHidden() and self.source_view.isHidden():
            return
        focus = QApplication.focusWidget()
        if focus is not None and (focus is self or self.isAncestorOf(focus)
                                  or focus is self.source_view or self.source_view.isAncestorOf(focus)):
            # Hiding a focused editor lets Qt advance the tab chain while the
            # table is scrolling or changing rows. Transfer focus explicitly
            # so that hide cannot select a row and re-enter the placement code.
            if self._table.currentIndex().isValid():
                self._table.setFocus(Qt.FocusReason.OtherFocusReason)
            else:
                focus.clearFocus()
        self.hide()
        self.source_view.hide()

    def add_footer_button(self, button) -> None:
        self._footer_buttons.addWidget(button)

    def set_footer_visible(self, visible: bool) -> None:
        if self.footer.isVisibleTo(self) != visible:
            self.footer.setVisible(visible)
        if visible:
            self._sync_footer_height()

    def footer_height(self, width: int | None = None) -> int:
        """保存条在给定宽度下需要的高度（按钮折行后会变高）。

        ``views._place_inline_editor`` 用它算展开行的高度；固定 32 px 的单行
        保存条在长语言里放不下三个按钮（S3-01），高度必须跟着折行层数走。
        """
        width = max(1, int(width if width is not None else self.width()))
        layout = self.footer.layout()
        if layout is None:
            return FOOTER_HEIGHT
        return max(FOOTER_HEIGHT, int(layout.heightForWidth(width)))

    def _sync_footer_height(self) -> None:
        if self.footer.isHidden():
            return
        height = self.footer_height(self.width())
        if self.footer.height() != height:
            self.footer.setFixedHeight(height)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().resizeEvent(event)
        self._sync_footer_height()

    def editor_height(self, width: int) -> int:
        """圆角框按内容需要的高度（不含保存条）；``width`` 是框里文字的宽度。

        行距走阅读口径（拉丁 1.5 / 中文 1.7，F6），与表格里同一段字排出来一样高。
        """
        text = self.edit.toPlainText() or " "
        measured = reading_height(text, self.edit.font(), width)
        ratio = style_module.reading_line_height(text)
        minimum = MIN_EDITOR_LINES * max(1, math.ceil(_font_pixels(self.edit.font()) * ratio))
        return int(max(measured, minimum)) + 2 * workbench_grid.EDITOR_PAD_Y


class WorkbenchRowDelegate(workbench_grid.GridDelegate):
    """在 :class:`~folith.qt.workbench_grid.GridDelegate` 之上：书写方向、全文定位的标记。"""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        #: 全文定位中的术语（term_highlight.Occurrences）；None 表示没有。
        self.focus = None
        self.source_language: str = ""
        self.target_language: str = ""

    def direction_of(self, text: str, column: int) -> Qt.LayoutDirection:
        lang = {1: self.source_language, 2: self.target_language}.get(column)
        return cell_direction(text, lang)

    def paint(self, painter, option, index) -> None:  # noqa: N802 - Qt 命名
        super().paint(painter, option, index)
        found = self.focus
        column, row = index.column(), index.row()
        if found is None or column not in (1, 2):
            return
        position = bisect_left(found.positions, row)
        if position == len(found.positions) or found.positions[position] != row:
            return
        if row == self.active_row:
            return  # 由浮层显示，浮层自己标注（见 WorkbenchView._decorate_current_row）
        from . import term_highlight

        text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        needles = ((found.focus.source, *found.focus.aliases) if column == 1
                   else (found.focus.target,))
        ranges = [span for needle in needles for span in term_highlight.spans(needle, text)]
        if not ranges:
            return
        styled = QStyleOptionViewItem(option)
        self.initStyleOption(styled, index)
        widget = option.widget if option.widget is not None else self.parent()
        rects = term_highlight.text_rects(styled, text, ranges, widget)
        tone = "warning" if row in found.inconsistent else "accent"
        term_highlight.paint_marks(painter, rects, tone)

    def initStyleOption(self, option, index) -> None:  # noqa: N802 - Qt 命名
        super().initStyleOption(option, index)
        column = index.column()
        if index.row() == self.active_row and column in (1, 2):
            # 原文、译文由浮层显示（见 InlineSegmentEditor），这里不画字。
            option.text = ""
            return
        # 每一行都整段换行、顶部对齐（行高按较长的一方自适应）。译成阿拉伯语等从右往左的
        # 语言时这一格按 RTL 排：右对齐、标点与括号随之镜像（试用反馈图 5）。
        option.features |= QStyleOptionViewItem.ViewItemFeature.WrapText
        if column == 0:
            option.direction = self._view.layoutDirection() if self._view else option.direction
        else:
            option.direction = self.direction_of(str(option.text or ""), column)
        option.displayAlignment = (Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        option.textElideMode = Qt.TextElideMode.ElideNone


def _font_pixels(font) -> float:
    """字体的字号（像素）。``pixelSize`` 在点值字体上是 -1，退回 ``pointSizeF``。"""
    size = font.pixelSize()
    if size > 0:
        return float(size)
    points = font.pointSizeF()
    return float(points) if points > 0 else float(QFontMetrics(font).height())


def reading_height(text: str, font, width: int) -> int:
    """按阅读行距（拉丁 1.5 / 中文 1.7）排一段文字需要的高度。

    算法：先用 ``QFontMetrics.boundingRect`` 量出**同一宽度**下用字体天然行距排出来
    的高度，再按 ``目标倍率 / 天然倍率`` 等比放大。天然倍率 = 行距 ÷ 字号，所以
    14px 拉丁的 17.0 → 21.0（1.21→1.50）、中文 20.0 → 23.8（1.43→1.70），
    与审查报告量到的口径一致。

    为什么不用 ``QTextDocument`` 逐段排版量：这条路径在选中每一段、重算每一行高度时
    都会被调用（一本书几千次），实测在完整窗口测试里会把 Qt 排版引擎拖崩
    （``Segmentation fault`` in ``QTextDocument`` 布局，2026-11-04）。等比换算
    既没有这个问题，也不需要把整本书重新排一遍。
    """
    body = str(text or "") or " "
    metrics = QFontMetrics(font)
    rect = metrics.boundingRect(QRect(0, 0, max(40, int(width)), 100000),
                                int(Qt.TextFlag.TextWordWrap), body)
    natural = max(1.0, float(metrics.lineSpacing()) / max(1.0, _font_pixels(font)))
    target = max(1.0, float(style_module.reading_line_height(body)))
    measured = float(rect.height())
    if measured <= metrics.lineSpacing():
        # 只量到一行时才用逐字累加复核：正常换行的文本走 boundingRect 的快路径，
        # 不给几千行的书加成本（CI 的 macOS 上曾因此超时）。
        measured = max(measured,
                       _wrapped_height(body, metrics, width, _font_pixels(font)))
    return int(math.ceil(measured * target / natural))


def _wrapped_height(text: str, metrics, width: int, pixels: int = 0) -> int:
    """按"逐字累加宽度"估算换行高度（CJK 逐个字可断行）。

    ``QFontMetrics.boundingRect(…, TextWordWrap, …)`` 在 Linux 的字体回退下会把整段
    中文当成一个长词，只量出一行；行高因此不随译文变长而增长（CI 上
    ``test_longer_translation_that_arrives_grows_the_open_row`` 就是 ``60 > 60``）。
    缺字形时 ``horizontalAdvance()`` 甚至返回 0，所以这里对全角字符按字号兜底。
    结果只当**下限**用，偶尔高估一两行，绝不会把字裁掉。
    """
    limit = max(40, int(width))
    pixels = float(max(1, int(pixels or 14)))
    narrow = float(max(metrics.averageCharWidth(), 0) or round(pixels * 0.6))
    lines, current = 1, 0.0
    for char in text:
        advance = float(metrics.horizontalAdvance(char))
        if advance <= 0:
            code = ord(char)
            wide = (0x2E80 <= code <= 0x9FFF or 0xAC00 <= code <= 0xD7AF
                    or 0xF900 <= code <= 0xFAFF or 0xFF00 <= code <= 0xFF60)
            advance = pixels if wide else narrow
        if current + advance > limit and current > 0:
            lines += 1
            current = advance
        else:
            current += advance
    return lines * metrics.lineSpacing()


def install_repositioning(table: QTableView, callback) -> None:
    """表格滚动、列宽变化、视口改变大小时重新摆放编辑框。"""
    table.verticalScrollBar().valueChanged.connect(lambda _value: callback())
    table.horizontalScrollBar().valueChanged.connect(lambda _value: callback())
    table.horizontalHeader().sectionResized.connect(lambda *_args: callback())

    class _ResizeWatcher(QWidget):
        def eventFilter(self, watched, event):  # noqa: N802 - Qt 命名
            if event.type() == QEvent.Type.Resize:
                callback()
            return False

    watcher = _ResizeWatcher(table)
    watcher.hide()
    table.viewport().installEventFilter(watcher)
    table._inline_resize_watcher = watcher  # 保活


__all__ = [
    "FOOTER_HEIGHT", "cell_direction", "set_text_direction", "InlineSegmentEditor", "ROW_HEIGHT", "WorkbenchRowDelegate",
    "install_repositioning",
]
