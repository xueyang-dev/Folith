"""The shared, on-demand model behind the Workbench's bilingual table."""
from __future__ import annotations

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt
from PySide6.QtGui import QBrush

from folith.workbench_rows import WorkbenchRow

from . import i18n, qa_row_marker, style, theme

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
        #: segment index -> unresolved actionable/blocking finding count (#780)
        self._qa_counts: dict[int, int] = {}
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
                if self._qa_counts.get(row.index):
                    # #780: a QA warning is independent of the review/draft
                    # state; it always wins the glyph so the row is visible at
                    # a glance.  Words live in the tooltip/accessible text.
                    marker = f"{qa_row_marker.QA_MARKER_GLYPH} "
                elif row.readonly:
                    marker = "🔒 "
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
                if self._qa_counts.get(row.index):
                    key = "warning"
                elif row.readonly:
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

    def _refresh_descriptions(self, *, only: set | None = None) -> None:
        """(Re)build the per-row descriptions from the rows currently installed.

        CX-99: this must run *after* the rows are in place — computing it before a
        rebuild left the header description reading 「待审校」 — and an incremental
        update refreshes only the rows it touched.
        """
        if only is None:
            self._descriptions = {row.index: self.row_description(row)
                                  for row in self._rows}
            return
        for row in self._rows:
            if row.index in only:
                self._descriptions[row.index] = self.row_description(row)

    def row_description(self, row: WorkbenchRow) -> str:
        """Short state words for one row: 已审校 / 有批注 / 草稿已过期.

        W-80 wants the accessible description and the visual marker to read the
        same data; this is that single source.
        """
        parts: list[str] = []
        count = self._qa_counts.get(row.index, 0)
        if count:
            parts.append(qa_row_marker.description(count))
        if row.reviewed:
            parts.append(i18n.tr("已审校"))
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
        if not same_prefix:
            self.beginResetModel()
            self._rows = list(rows)
            # CX-99: descriptions are derived from the *installed* rows; building
            # them before the swap left every header reading 「待审校」.
            self._refresh_descriptions()
            self.endResetModel()
            return True, []
        changed = [i for i, (old, new) in enumerate(zip(previous, rows))
                   if old != new or new.segment_uid in note_changes]
        new_positions = (list(range(len(previous), len(rows)))
                         if len(previous) < len(rows) else [])
        if new_positions:
            self.beginInsertRows(QModelIndex(), new_positions[0], new_positions[-1])
            self._rows = list(rows)
            self.endInsertRows()
        else:
            self._rows = list(rows)
        # CX-131: appended rows were not in the zip() above, so their header
        # description (QA warning + state words) was never built.  Generate it
        # after the rows are installed, together with the surviving rows that
        # changed, and notify only the inserted range on top of them.
        touched = set(changed) | set(new_positions)
        self._refresh_descriptions(only={self._rows[p].index for p in touched})
        self.notify_rows(changed)
        if new_positions:
            self._notify_header_rows(new_positions)
        return False, changed

    def update_rows(self, rows: list[WorkbenchRow], positions: list[int]) -> None:
        for position in positions:
            self._rows[position] = rows[position]
        self._refresh_descriptions(only={self._rows[p].index for p in positions
                                         if 0 <= p < len(self._rows)})
        self.notify_rows(positions)

    def append_rows(self, rows: list[WorkbenchRow]) -> None:
        """Append rows that were added at the end by an incremental delta."""
        if not rows:
            return
        start = len(self._rows)
        self.beginInsertRows(QModelIndex(), start, start + len(rows) - 1)
        try:
            for row in rows:
                self._rows.append(row)
                self._descriptions[row.index] = self.row_description(row)
        finally:
            self.endInsertRows()
        self._notify_header_rows(list(range(start, len(self._rows))))

    def update_note(self, segment_uid: str, note: dict | None) -> None:
        """Update one row's note marker without rebuilding the table (#820)."""
        if note:
            self._notes[str(segment_uid)] = dict(note)
        else:
            self._notes.pop(str(segment_uid), None)
        for position, row in enumerate(self._rows):
            if row.segment_uid != segment_uid:
                continue
            self._refresh_descriptions(only={row.index})
            self.notify_rows([position])
            self._notify_header_rows([position])
            return

    def qa_count(self, row_index: int) -> int:
        return int(self._qa_counts.get(row_index, 0))

    def set_qa_marks(self, counts: dict[int, int] | None) -> list[int]:
        """Install the QA projection and refresh only the rows it changed.

        Called by both update paths (#780): the incremental ``apply_projection``
        and the full ``WorkbenchView.apply``.  Returns the changed positions so
        callers/tests can assert that unaffected rows are not repainted.
        """
        previous = self._qa_counts
        self._qa_counts = {int(index): int(value) for index, value in (counts or {}).items()
                           if int(value) > 0}
        changed = [position for position, row in enumerate(self._rows)
                   if previous.get(row.index, 0) != self._qa_counts.get(row.index, 0)]
        if not changed:
            return []
        self._refresh_descriptions(only={self._rows[p].index for p in changed})
        self.notify_rows(changed)
        self._notify_header_rows(changed)
        return changed

    def _notify_header_rows(self, positions: list[int]) -> None:
        """Refresh the row header (accessibility text/description) for rows."""
        ordered = sorted(set(positions))
        if not ordered:
            return
        first = last = ordered[0]
        for position in ordered[1:]:
            if position != last + 1:
                self.headerDataChanged.emit(Qt.Orientation.Vertical, first, last)
                first = position
            last = position
        self.headerDataChanged.emit(Qt.Orientation.Vertical, first, last)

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
