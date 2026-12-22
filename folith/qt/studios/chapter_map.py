"""Partition the shared manuscript into non-overlapping, navigable ranges."""
from dataclasses import dataclass, field

from PySide6.QtCore import QAbstractListModel, QModelIndex, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QListView, QStyle, QStyledItemDelegate

from .. import i18n, style, theme

COLORS = ("success", "accent", "warning", "danger", "border-subtle")


@dataclass
class Chapter:
    title: str
    first: int
    last: int
    issue: int | None = None
    pending: int = 0
    counts: list = field(default_factory=lambda: [0] * 5)

    def summary(self):
        return i18n.tr("{name} · 已译 {a} · 锁定 {b} · 待核 {c} · 阻断 {d} · 未译 {e}",
                       name=self.title, **dict(zip("abcde", self.counts)))


def ranges(rows, outline, mapping):
    if not rows:
        return
    spans = {}
    for node in outline.get("nodes") or ():
        entry = (mapping.get("nodes") or {}).get(str(node.get("id"))) or {}
        start, end = entry.get("first_segment_index"), entry.get("last_segment_index")
        if (entry.get("state") == "resolved" and node.get("title")
                and isinstance(start, int) and isinstance(end, int)
                and 0 <= start <= end <= rows[-1].index):
            spans[start] = min(spans.get(start, (end, node["title"])), (end, node["title"]))
    # Split parent sections at child anchors. Never extend a label past its mapped end.
    cursor = rows[0].index
    starts = sorted(spans) + [rows[-1].index + 1]
    for i, start in enumerate(starts):
        while cursor < start:
            end = min(cursor + 99, start - 1)
            yield Chapter(i18n.tr("第 {a}–{b} 段", a=cursor + 1, b=end + 1), cursor, end)
            cursor = end + 1
        if start in spans:
            end, title = spans[start]
            cursor = min(end + 1, starts[i + 1])
            yield Chapter(title, start, cursor - 1)


class HealthModel(QAbstractListModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.chapters = []
        self.owner = {}
        self.buckets = {}
        self.issues = {}
        self.reasons = {}
        self.translated = set()
        self.totals = [0] * len(COLORS)
        self.pending_review = []

    def rowCount(self, parent=QModelIndex()):  # noqa: N802
        return 0 if parent.isValid() else len(self.chapters)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        chapter = self.chapters[index.row()]
        if role == Qt.ItemDataRole.DisplayRole:
            return chapter.title
        if role in (Qt.ItemDataRole.AccessibleTextRole, Qt.ItemDataRole.ToolTipRole):
            return chapter.summary()

    def bucket(self, row):
        if row.index in self.issues:
            return self.issues[row.index]
        if row.readonly:
            return 1
        return 0 if row.target.strip() else 4

    def rebuild(self, rows, outline, mapping, queue, blockers):
        self.beginResetModel()
        self.chapters = list(ranges(rows, outline, mapping))
        self.issues = {item.get("segment_index"): 2 for item in queue
                       if item.get("list_group") in ("must", "suggested") and not item.get("handled")}
        self.issues.update((item.get("segment_index"), 3) for item in blockers)
        self.reasons = {item.get("segment_index"): item["reason"] for item in queue
                        if item.get("reason") and not item.get("handled")}
        self.reasons.update((item.get("segment_index"), item["reason"]) for item in blockers
                            if item.get("reason"))
        self.pending_review = [item for item in queue
                               if item.get("list_group") == "must" and not item.get("handled")]
        self.translated.clear()
        self.totals = [0] * len(COLORS)
        self.owner.clear()
        self.buckets.clear()
        number = 0
        for row in rows:
            while row.index > self.chapters[number].last:
                number += 1
            self.owner[row.index] = number
            # Coverage is independent of lock and review status.
            if row.target.strip():
                self.translated.add(row.index)
            bucket = self.buckets[row.index] = self.bucket(row)
            chapter = self.chapters[number]
            if bucket in (2, 3) and (chapter.issue is None or bucket > self.buckets[chapter.issue]):
                chapter.issue = row.index
            chapter.counts[bucket] += 1
            self.totals[bucket] += 1
        # The review queue counts items. The bar counts each segment once.
        for item in self.pending_review:
            index = item.get("segment_index")
            if index in self.owner:
                self.chapters[self.owner[index]].pending += 1
        self.endResetModel()

    def patch(self, rows):
        changed = set()
        for row in rows:
            if row.index not in self.owner:
                continue
            number = self.owner[row.index]
            if row.target.strip():
                self.translated.add(row.index)
            else:
                self.translated.discard(row.index)
            before, after = self.buckets[row.index], self.bucket(row)
            if before != after:
                for counts in (self.chapters[number].counts, self.totals):
                    counts[before] -= 1
                    counts[after] += 1
                self.buckets[row.index] = after
                changed.add(number)
        for number in changed:
            self.dataChanged.emit(self.index(number), self.index(number))


class ChapterDelegate(QStyledItemDelegate):
    def sizeHint(self, option, index):  # noqa: N802
        return QSize(180, 56)

    def paint(self, painter, option, index):
        chapter = index.model().chapters[index.row()]
        tokens = theme.tokens(style.current_theme())

        def color(key):
            return theme.qcolor(tokens[key])

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rtl = option.direction == Qt.LayoutDirection.RightToLeft
        rect = QRectF(option.rect).adjusted(4, 2, -4, -2)
        selected = option.state & QStyle.StateFlag.State_Selected
        painter.setPen(QPen(color("accent"), 1) if option.state & QStyle.StateFlag.State_HasFocus
                       else Qt.PenStyle.NoPen)
        painter.setBrush(color("accent-soft" if selected else "bg-surface"))
        painter.drawRoundedRect(rect, 6, 6)
        inner = rect.adjusted(12, 4, -12, -8)
        bar = QRectF(inner.left(), inner.bottom() - 4, inner.width(), 4)
        inner.setHeight(28)
        for slot in (3, 2):
            if not chapter.counts[slot]:
                continue
            text = (i18n.tr("{count} 项阻断", count=chapter.counts[slot]) if slot == 3 else
                    i18n.tr("{count} 待核", count=chapter.counts[slot]))
            if option.fontMetrics.horizontalAdvance(text) > 55:
                text = str(chapter.counts[slot])
            width = option.fontMetrics.horizontalAdvance(text) + 14
            badge = QRectF(inner.left() if rtl else inner.right() - width, inner.top()+4, width, 20)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(color(COLORS[slot] + "-soft"))
            painter.drawRoundedRect(badge, 6, 6)
            painter.setPen(color(COLORS[slot]))
            painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, text)
            inner.adjust(width+4 if rtl else 0, 0, 0 if rtl else -width-4, 0)
        painter.setPen(color("text-primary"))
        painter.drawText(inner, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeading,
                         option.fontMetrics.elidedText(chapter.title, Qt.TextElideMode.ElideRight,
                                                       max(0, int(inner.width()))))
        path = QPainterPath()
        path.addRoundedRect(bar, 2, 2)
        painter.setClipPath(path)
        total = sum(chapter.counts) or 1
        x = 0
        for token, count in zip(COLORS, chapter.counts):
            width = bar.width() * count / total
            painter.fillRect(QRectF(bar.right()-x-width if rtl else bar.left()+x,
                                    bar.top(), width, 4), color(token))
            x += width
        painter.restore()


class ChapterMap(QListView):
    enteredChapter = Signal(int)

    def keyPressEvent(self, event):  # noqa: N802
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.enteredChapter.emit(self.currentIndex().row())
        else:
            super().keyPressEvent(event)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFrameShape(QListView.Shape.NoFrame)
        self.viewport().setAutoFillBackground(False)
        self.setAccessibleName(i18n.tr("章节"))
        self.setModel(HealthModel(self))
        self.setItemDelegate(ChapterDelegate(self))
        self.setUniformItemSizes(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setEditTriggers(QListView.EditTrigger.NoEditTriggers)
