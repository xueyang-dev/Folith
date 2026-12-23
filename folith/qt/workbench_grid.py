"""双语对照表的排版：段号、原文、译文三列的留白，一整行的底色，有问题的才写一句。

* 没问题的段落只有段号，不标状态；有问题的在译文下面写一行（:data:`ISSUE_ROLE`）。
  锁定、未提交草稿、批注在段号后面放一个小图标（:data:`MARK_ROLE`），文字在悬停提示和
  无障碍描述里；
* 底色按整行铺满，分隔线两端缩进，和表头、工具栏、底栏对齐；
* 量行高和画字用同一份 ``QTextLayout``（:meth:`GridDelegate.layout_for`），量多少画多少。

左右留白都写成「起始侧、末端侧」：从右到左的界面里整张表是镜像的。
"""
from __future__ import annotations

import math
from collections import OrderedDict

from PySide6.QtCore import QRect, QRectF, QSize, Qt
from PySide6.QtGui import QFont, QPainter, QPalette
from PySide6.QtWidgets import QHeaderView, QStyle, QStyleOptionViewItem

from . import icons, style as style_module, theme as theme_module

#: 段落的问题：``(文字, 颜色 token)``；没有问题时为 ``None``。
ISSUE_ROLE = Qt.ItemDataRole.UserRole + 2
#: 段号后面的小图标名；没有时为空字符串。
MARK_ROLE = Qt.ItemDataRole.UserRole + 3

SPACE = theme_module.SPACE
#: 整张表的左边距：段号从这里开始。
MARGIN = SPACE["xl"] + SPACE["xs"]
#: 文字列的起始侧、末端侧留白。编辑框的圆角框从格子的起始边画起，里面的字正好对齐。
TEXT_LEAD, TEXT_TAIL = SPACE["md"], SPACE["xl"]
NUMBER_WIDTH = MARGIN + SPACE["xl"] * 2 + SPACE["xs"]      # 段号列宽
PAD_Y = SPACE["md"] - 1
HEADER_HEIGHT = SPACE["xl"] + SPACE["sm"]
ISSUE_GAP = SPACE["xxs"]
#: 一行字加上下留白；还没量过的行先按这个高度占位。
ROW_HEIGHT = 44

#: 编辑框：离格子上下边各留一点，圆角框里的字与同一行原文的字齐平。
EDITOR_GAP = SPACE["xs"]
EDITOR_PAD_Y = PAD_Y - EDITOR_GAP


def insets(column: int) -> tuple[int, int]:
    return (MARGIN, 0) if column == 0 else (TEXT_LEAD, TEXT_TAIL)


def text_rect(cell: QRect, column: int, rtl: bool) -> QRectF:
    """单元格里放文字的范围（绘制、量高和浮层都从这里取）。"""
    lead, tail = insets(column)
    left, right = (tail, lead) if rtl else (lead, tail)
    return QRectF(cell).adjusted(left, PAD_Y, -right, -PAD_Y)


def text_width(column_width: int, column: int) -> int:
    return max(40, column_width - sum(insets(column)))


def issue_font(base: QFont) -> QFont:
    font = QFont(base)
    font.setPixelSize(theme_module.FONT_SIZES["label"])
    return font


def issue_height(base: QFont) -> int:
    return round(theme_module.FONT_SIZES["label"] * 1.5) + ISSUE_GAP


def _printable(text: str) -> str:
    """段内换行在 ``QTextLayout`` 里要写成行分隔符；长度不变，字符位置仍然对得上。"""
    return str(text or "").replace("\n", "\u2028")


class GridDelegate(style_module.RowDelegate):
    """整行底色 + 按阅读行距排的文字 + 问题一行。"""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.reading_text = True
        self.active_row = -1
        #: 刚保存的段落：segment index -> 绿色底的剩余强度。
        self.saved: dict[int, float] = {}
        #: 当前行的译文由编辑框显示，问题一行画在它下面（视口坐标，由工作台摆放时写入）。
        self.active_issue_top: int | None = None
        self._layouts: OrderedDict = OrderedDict()

    # ---- 排版（量高与绘制共用）------------------------------------------------
    def layout_for(self, text: str, font: QFont, width: int, direction):
        text = _printable(text)
        ratio = style_module.reading_line_height(text)
        key = (text, font.key(), int(width), ratio, direction)
        layout = self._layouts.get(key)
        if layout is None:
            layout = style_module.reading_layout(text, font, width, ratio, direction)
            self._layouts[key] = layout
            if len(self._layouts) > 512:
                self._layouts.popitem(last=False)
        else:
            self._layouts.move_to_end(key)
        return layout

    @staticmethod
    def layout_height(layout, font: QFont, ratio: float) -> int:
        count = layout.lineCount()
        if not count:
            return 0
        last = layout.lineAt(count - 1)
        pixels = font.pixelSize() if font.pixelSize() > 0 else last.height()
        return math.ceil(last.y() + max(ratio * pixels, last.height()))

    def text_height(self, text: str, font: QFont, width: int, direction) -> int:
        layout = self.layout_for(text or " ", font, width, direction)
        return self.layout_height(layout, font, style_module.reading_line_height(text))

    def clear_reading_layouts(self) -> None:
        super().clear_reading_layouts()
        getattr(self, "_layouts", {}).clear()

    # ---- 绘制 ----------------------------------------------------------------
    def _highlighted(self, row: int) -> bool:
        if row == self.active_row:
            return True
        view = self._view
        if view is None or view.selectionModel() is None or row < 0:
            return False
        return view.selectionModel().isRowSelected(row, view.rootIndex())

    def _paint_row(self, painter: QPainter, rect: QRect, index, tokens: dict, rtl: bool) -> None:
        row, column = index.row(), index.column()
        lit = self._highlighted(row)
        if lit:
            painter.fillRect(rect, theme_module.qcolor(tokens["accent-soft"]))
        elif row == self._hover_row:
            painter.fillRect(rect, theme_module.qcolor(tokens["library-hover"]))
        share = self.saved.get(index.data(Qt.ItemDataRole.UserRole), 0.0)
        if share:
            colour = theme_module.qcolor(tokens["success-soft"])
            colour.setAlphaF(colour.alphaF() * share)
            painter.fillRect(rect, colour)
        if lit or self._highlighted(row + 1):
            return                          # 高亮的行自己有边界，不再叠分隔线
        last = index.model().columnCount() - 1
        lead = MARGIN if column == 0 else 0
        tail = TEXT_TAIL if column == last else 0
        left, right = (tail, lead) if rtl else (lead, tail)
        painter.fillRect(QRect(rect.left() + left, rect.bottom(),
                               rect.width() - left - right, 1),
                         theme_module.qcolor(tokens["library-line"]))

    def paint(self, painter, option, index) -> None:  # noqa: N802 - Qt 命名
        tokens = theme_module.tokens(style_module.current_theme())
        styled = QStyleOptionViewItem(option)
        self.initStyleOption(styled, index)
        rtl = option.direction == Qt.LayoutDirection.RightToLeft
        rect, column = option.rect, index.column()
        painter.save()
        self._paint_row(painter, rect, index, tokens, rtl)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        area = text_rect(rect, column, rtl)
        text = _printable(styled.text)
        self.painted_layout = None
        self.painted_text = ""
        bottom = area.top()
        if text:
            font = QFont(styled.font)
            colour = styled.palette.color(QPalette.ColorRole.Text)
            if column == 0:
                font.setPixelSize(theme_module.FONT_SIZES["body"])
                if self._highlighted(index.row()):
                    font.setWeight(QFont.Weight.DemiBold)
                    colour = theme_module.qcolor(tokens["accent"])
            layout = self.layout_for(text, font, int(area.width()), styled.direction)
            painter.setPen(colour)
            layout.draw(painter, area.topLeft())
            bottom += self.layout_height(layout, font, style_module.reading_line_height(text))
            self.painted_layout = layout
            self.painted_text = str(styled.text or "")
            self.painted_cell_rect = QRect(rect)
            self.painted_text_rect = QRectF(area)
            if column == 0:
                self._paint_mark(painter, index, layout, area, tokens, rtl)
        issue = index.data(ISSUE_ROLE)
        if issue:
            top = bottom + ISSUE_GAP
            if index.row() == self.active_row and self.active_issue_top is not None:
                top = self.active_issue_top
            self._paint_issue(painter, issue, area, top, styled.font, tokens, rtl)
        if (option.state & QStyle.StateFlag.State_HasFocus and column == 0
                and index.row() != self.active_row):
            # 键盘停在这一行（没有编辑框的行，比如已排除的）：起始侧一条强调色短线。
            x = rect.right() - 2 if rtl else rect.left()
            painter.fillRect(QRect(x, rect.top(), 3, rect.height()),
                             theme_module.qcolor(tokens["accent"]))
        painter.restore()

    def _paint_mark(self, painter, index, layout, area, tokens, rtl) -> None:
        name = str(index.data(MARK_ROLE) or "")
        if not name:
            return
        size, line = 12, layout.lineAt(0)
        after = line.naturalTextWidth() + SPACE["xs"] + 1
        x = area.right() - after - size if rtl else area.left() + after
        y = area.top() + (line.height() - size) / 2 + 1
        device = painter.device()
        pixmap = icons.pixmap(name, size, theme_module.qcolor(tokens["library-ink-3"]),
                              dpr=device.devicePixelRatioF())
        painter.drawPixmap(QRectF(x, y, size, size).topLeft(), pixmap)

    def _paint_issue(self, painter, issue, area, top, base, tokens, rtl) -> None:
        text, token = issue
        painter.setFont(issue_font(base))
        painter.setPen(theme_module.qcolor(tokens[token]))
        metrics = painter.fontMetrics()
        line = QRectF(area.left(), top, area.width(), issue_height(base) - ISSUE_GAP)
        align = Qt.AlignmentFlag.AlignAbsolute | Qt.AlignmentFlag.AlignVCenter | (
            Qt.AlignmentFlag.AlignRight if rtl else Qt.AlignmentFlag.AlignLeft)
        painter.drawText(line, int(align), metrics.elidedText(
            text.replace("\n", " "), Qt.TextElideMode.ElideRight, int(area.width())))


class GridHeader(QHeaderView):
    """段 / 原文 / 译文：小号浅色字，底下一条和正文同样缩进的线。"""

    def __init__(self, parent=None) -> None:
        super().__init__(Qt.Orientation.Horizontal, parent)
        self.setSectionsClickable(False)
        self.setHighlightSections(False)
        self.setFixedHeight(HEADER_HEIGHT)

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt naming
        return QSize(super().sizeHint().width(), HEADER_HEIGHT)

    def paintSection(self, painter, rect, logical) -> None:  # noqa: N802 - Qt naming
        if not rect.isValid():
            return
        tokens = theme_module.tokens(style_module.current_theme())
        rtl = self.isRightToLeft()
        lead, tail = insets(logical)
        left, right = (tail, lead) if rtl else (lead, tail)
        painter.save()
        font = QFont(self.font())
        font.setPixelSize(theme_module.FONT_SIZES["label"])
        font.setWeight(QFont.Weight.Normal)
        painter.setFont(font)
        painter.setPen(theme_module.qcolor(tokens["library-ink-3"]))
        text = str(self.model().headerData(logical, Qt.Orientation.Horizontal) or "")
        painter.drawText(rect.adjusted(left, 0, -right, 0), int(self.defaultAlignment()), text)
        lead = MARGIN if logical == 0 else 0
        tail = TEXT_TAIL if logical == self.count() - 1 else 0
        left, right = (tail, lead) if rtl else (lead, tail)
        painter.fillRect(QRect(rect.left() + left, rect.bottom(), rect.width() - left - right, 1),
                         theme_module.qcolor(tokens["library-line"]))
        painter.restore()


def natural_height(table, delegate: GridDelegate, row, untranslated: str,
                   issue: bool) -> int:
    """一段全部展开需要的高度：原文、译文里较长的一方，加上问题一行。"""
    font = table.font()
    target = str((row.draft_text if row.has_draft else row.target) or "")
    if not target.strip():
        target = untranslated
    heights = [delegate.text_height(text, font, text_width(table.columnWidth(column), column),
                                    delegate.direction_of(text, column))
               for column, text in ((1, str(row.source or "")), (2, target))]
    if issue:
        heights[1] += issue_height(font)
    return max(ROW_HEIGHT, max(heights) + 2 * PAD_Y)


def place_editor(table, delegate: GridDelegate, editor, position: int, row,
                 minimum: int, issue: bool) -> bool:
    """让当前行容得下原文和编辑框，再把两个浮层摆到文字所在的位置。

    ``False`` 表示这一行不在视口里，调用方把浮层收起来。
    """
    model, font = table.model(), table.font()
    column = table.columnWidth(2)
    footer = editor.footer_height(max(1, column - TEXT_TAIL + TEXT_LEAD)) \
        if editor.footer.isVisibleTo(editor) else 0
    ring = editor.editor_height(text_width(column, 2))
    below = issue_height(font) if issue else 0
    wanted = max(minimum, 2 * EDITOR_GAP + ring + footer + below)
    # 特别长的一段不能占满整个视口：超过六成高就在框里滚动。
    height = min(wanted, max(160, int(table.viewport().height() * 0.6)))
    if table.rowHeight(position) != height:
        table.setRowHeight(position, height)
    cell = table.visualRect(model.index(position, 2))
    if not cell.isValid() or cell.bottom() < 0 or cell.top() > table.viewport().height():
        return False
    rtl = table.isRightToLeft()
    edge = TEXT_TAIL - TEXT_LEAD                 # 圆角框比文字宽出一圈，末端仍留在栏里
    left, right = (edge, 0) if rtl else (0, edge)
    box = cell.adjusted(left, EDITOR_GAP, -right, -EDITOR_GAP - below)
    editor.setGeometry(box)
    delegate.active_issue_top = box.bottom() + 1 + ISSUE_GAP if issue else None
    source = text_rect(table.visualRect(model.index(position, 1)), 1, rtl).toRect()
    editor.source_view.setGeometry(source.adjusted(0, 0, 0, PAD_Y - 1))
    return True
