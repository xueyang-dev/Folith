"""The shared, on-demand model behind the Workbench's bilingual table."""
from __future__ import annotations

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt
from PySide6.QtGui import QBrush

from folith.workbench_rows import WorkbenchRow

from . import i18n, style, theme

_Role = Qt.ItemDataRole
_CELL_ROLES = frozenset((_Role.DisplayRole, _Role.ForegroundRole, _Role.ToolTipRole,
                         _Role.AccessibleTextRole, _Role.AccessibleDescriptionRole,
                         _Role.UserRole, _Role.UserRole + 1))


class SegmentTableModel(QAbstractTableModel):
    def __init__(self, headers: tuple[str, ...], parent=None) -> None:
        super().__init__(parent)
        self._headers = headers
        self._job_id = ""
        self._rows: list[WorkbenchRow] = []
        self._notes: dict = {}
        self._pending_saved: dict = {}
        # #764/CX-96: real QA findings, indexed by segment, from the view layer.
        self._findings: dict = {}
        # CX-96 item 5: the description is computed once per rebuild, not on every
        # data() call — the 10k-row scroll cost was the repeated lookups.
        self._descriptions: dict = {}
        self._update_palette()

    def _update_palette(self) -> None:
        colors = theme.tokens(style.current_theme())
        self._brush = {key: QBrush(style.qcolor(colors[key])) for key in (
            "text-muted", "text-secondary", "text-primary", "accent", "success", "warning")}
        self._untranslated = i18n.tr("（未翻译）")

    def rowCount(self, parent=QModelIndex()) -> int:  # noqa: N802
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent=QModelIndex()) -> int:  # noqa: N802
        return 0 if parent.isValid() else len(self._headers)

    def headerData(self, section, orientation, role=_Role.DisplayRole):  # noqa: N802
        if (orientation == Qt.Orientation.Horizontal and role == _Role.DisplayRole
                and 0 <= section < len(self._headers)):
            return i18n.tr(self._headers[section])
        if (orientation == Qt.Orientation.Vertical and 0 <= section < len(self._rows)):
            row = self._rows[section]
            # CX-96 / W-80: Qt's row header spoke only the bare number; the UIA
            # row node now carries 「第 N 段」 and the same state words the visual
            # marker and the cell description use.
            if role == _Role.AccessibleTextRole:
                return i18n.tr("第 {v0} 段", v0=row.index + 1)
            if role == _Role.AccessibleDescriptionRole:
                return self._descriptions.get(row.index) or i18n.tr_dynamic(row.status)
            if role == _Role.ToolTipRole:
                return self._descriptions.get(row.index) or None
        return super().headerData(section, orientation, role)

    def data(self, index, role=_Role.DisplayRole):
        if role not in _CELL_ROLES:
            return None
        position, column = index.row(), index.column()
        if not 0 <= position < len(self._rows) or not 0 <= column < len(self._headers):
            return None
        row = self._rows[position]
        if role == _Role.UserRole:
            return row.index
        if role == _Role.UserRole + 1:
            return row.segment_uid
        if role == _Role.AccessibleTextRole and column == 0:
            # W-80: a screen reader announces 「第 N 段」 for the row header, and the
            # full source/target text comes from the other two cells.
            return i18n.tr("第 {v0} 段", v0=row.index + 1)
        if role in (_Role.ToolTipRole, _Role.AccessibleDescriptionRole):
            if column != 0:
                return None
            # W-80: one short description, the same data the visual marker uses.
            return self.row_description(row) or i18n.tr_dynamic(row.status)
        if role in (_Role.DisplayRole, _Role.AccessibleTextRole):
            if column == 0:
                # #764: four states, each with its own glyph — colour is never the
                # only carrier.  🔒 locked, ⚠ QA-warning/stale draft, ★ hand-edited,
                # ✓ reviewed, ● draft pending.
                if row.readonly:
                    marker = "🔒 "
                elif self.has_qa_warning(row):
                    marker = "⚠ "
                elif row.has_draft:
                    marker = "●"
                elif row.reviewed or (row.human_edited
                                      and row.index not in self._pending_saved):
                    # ✓ means "already dealt with": reviewed, or hand-edited and
                    # its save acknowledged.  A pending save keeps the row blank
                    # until the write lands (test_save_acknowledgement_...).
                    marker = "✓ "
                else:
                    marker = ""
                note = "✎" if row.segment_uid in self._notes else ""
                return f"{marker}{row.index + 1}{note}"
            if column == 1:
                return row.source or ""
            target = (row.draft_text if row.has_draft else row.target) or ""
            return target if target.strip() else self._untranslated
        if role == _Role.ForegroundRole:
            if column == 0:
                key = "text-secondary"
                if row.readonly:
                    key = "text-muted"
                elif not row.excluded:
                    if row.human_edited:
                        key = "accent"
                    elif row.reviewed:
                        key = "success"
                    elif row.has_draft:
                        key = "warning"
                return self._brush[key]
            if column == 2:
                target = (row.draft_text if row.has_draft else row.target) or ""
                key = ("text-muted" if not target.strip() else
                       "text-secondary" if row.has_draft else "text-primary")
                return self._brush[key]
        return None

    def set_findings(self, findings_by_segment: dict) -> list[int]:
        """Attach the QA findings projection; return the row positions that changed.

        CX-98: callers must pass only *unresolved* findings (the review queue's
        rule), and a poll that resolves one finding must repaint just that row.
        """
        new = dict(findings_by_segment or {})
        old = self._findings
        if old == new:
            return []
        self._findings = new
        affected = {key for key in old.keys() | new.keys()
                    if old.get(key) != new.get(key)}
        self._refresh_descriptions(only=affected)
        return [position for position, row in enumerate(self._rows)
                if row.index in affected]

    def _refresh_descriptions(self, *, only: set | None = None) -> None:
        # CX-98 item 1: descriptions are built *after* the rows are in place, and
        # an incremental update refreshes only the rows it touched.
        if only is None:
            self._descriptions = {row.index: self.row_description(row)
                                  for row in self._rows}
            return
        for row in self._rows:
            if row.index in only:
                self._descriptions[row.index] = self.row_description(row)

    def has_qa_warning(self, row: WorkbenchRow) -> bool:
        """True when the review has an actionable finding for this segment.

        CX-96: this used to read ``row.stale_draft``, so a segment with a real
        finding was unmarked while a segment that merely had an outdated draft
        was announced as a QA warning.
        """
        return bool(self._findings.get(row.index))

    def row_description(self, row: WorkbenchRow) -> str:
        """Short state words for one row: 已审校 / 有 QA 告警 / 有批注 / 草稿过期.

        W-80 wants the accessible description and the visual marker to read the
        same data; this is that single source.
        """
        parts: list[str] = []
        if row.reviewed:
            parts.append(i18n.tr("已审校"))
        if self.has_qa_warning(row):
            parts.append(i18n.tr("有 QA 告警"))
        if row.segment_uid in self._notes:
            parts.append(i18n.tr("有批注"))
        if row.stale_draft:
            # an outdated draft is its own state, never dressed up as a QA finding
            parts.append(i18n.tr("草稿已过期"))
        return " · ".join(parts)

    def replace_rows(self, job_id: str, rows: list[WorkbenchRow],
                     notes: dict, pending_saved: dict) -> tuple[bool, list[int]]:
        """Report a reset and the data changes in the surviving rows."""
        previous = self._rows
        same_prefix = (job_id == self._job_id and len(previous) <= len(rows)
                       and all(old.segment_uid == new.segment_uid
                               for old, new in zip(previous, rows)))
        note_changes = self._notes.keys() ^ notes.keys()
        self._job_id = job_id
        self._notes = notes
        self._pending_saved = pending_saved
        self._refresh_descriptions()
        if not same_prefix:
            self.beginResetModel()
            self._rows = list(rows)
            self.endResetModel()
            return True, []
        changed = [i for i, (old, new) in enumerate(zip(previous, rows))
                   if old != new or new.segment_uid in note_changes]
        if len(previous) < len(rows):
            self.beginInsertRows(QModelIndex(), len(previous), len(rows) - 1)
            self._rows = list(rows)
            self.endInsertRows()
        else:
            self._rows = list(rows)
        self.notify_rows(changed)
        return False, changed

    def update_rows(self, rows: list[WorkbenchRow], positions: list[int]) -> None:
        for position in positions:
            self._rows[position] = rows[position]
        self.notify_rows(positions)

    def notify_rows(self, positions: list[int]) -> None:
        # A batch may consist of distant edits. Emit each contiguous range
        # once, so a gap does not invalidate thousands of unaffected cells.
        if not positions:
            return
        ordered = sorted(set(positions))
        if len(ordered) > 64:
            self._notify_range(ordered[0], ordered[-1])
            return
        first = last = ordered[0]
        for position in ordered[1:]:
            if position != last + 1:
                self._notify_range(first, last)
                first = position
            last = position
        self._notify_range(first, last)

    def _notify_range(self, first: int, last: int) -> None:
        self.dataChanged.emit(self.index(first, 0), self.index(last, len(self._headers) - 1))

    def refresh_appearance(self) -> None:
        self._update_palette()
        self.headerDataChanged.emit(Qt.Orientation.Horizontal, 0, len(self._headers) - 1)
        if self._rows:
            self._notify_range(0, len(self._rows) - 1)
