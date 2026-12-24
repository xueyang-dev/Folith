"""全书设定集：查看已确认实体/术语/概念，确认候选并导出（#676 / OC-273）。"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QFileDialog, QHBoxLayout, QHeaderView,
    QInputDialog, QLabel, QMessageBox, QPushButton, QTreeWidget,
    QTreeWidgetItem, QVBoxLayout,
)

from folith import book_bible

from . import i18n
from .workers import TaskRunner


_CATEGORY_KEYS = {
    "term": "术语",
    "concept": "概念",
    "named_concept": "概念",
    "person": "人物",
    "place": "地点",
    "organization": "机构",
    "artwork": "作品",
    "book": "书籍",
    "article": "文章",
    "film": "影视",
    "project": "项目",
    "entity": "专名",
    "named_object": "专名",
    "other_proper": "专名",
    "proper_noun": "专名",
    "other_proper_noun": "专名",
}


def _display_category(entry: dict) -> str:
    raw = str(
        entry.get("category") or entry.get("kind") or entry.get("entity_type") or ""
    ).strip()
    key = _CATEGORY_KEYS.get(raw.casefold())
    return i18n.tr(key) if key else raw


#: Notes the engine writes itself; anything else is the user's or the model's text.
_ENGINE_NOTES = frozenset((
    "待核实：候选译名尚未经人工确认",
    "待核实：尚无依据译名",
    "译名待核实：核心概念（书名/副标题），未编造译名；请人工填写译名后锁定。",
    "译名待核实：来自章节摘要，未编造译名；请人工填写译名后锁定。",
    "译名待核实：来自全文专名扫描，未编造译名；请人工填写译名后锁定。",
))
_VERIFY_SUFFIX = "；待核实"


def _display_note(entry: dict) -> str:
    note = str(entry.get("note") or "")
    if note in _ENGINE_NOTES:
        return i18n.tr(note)
    if note.endswith(_VERIFY_SUFFIX):
        head = note[:-len(_VERIFY_SUFFIX)]
        return f"{_display_note({'note': head})} · {i18n.tr('待核实')}"
    return note


def _is_candidate(entry: dict) -> bool:
    return not bool(entry.get("confirmed")) \
        and not book_bible.is_auto_locked_entry(entry)


def _row_values(entry):
    target = (str(entry.get("proposed_target") or "")
              if _is_candidate(entry)
              else str(entry.get("preferred_target") or ""))
    if entry.get("confirmed"):
        status = i18n.tr("已确认")
    elif book_bible.is_auto_locked_entry(entry):
        status = i18n.tr("自动锁定")
    else:
        status = i18n.tr("待确认")
    return [
        str(entry.get("source") or ""),
        target,
        _display_category(entry),
        str(int(entry.get("occurrence_count") or 0)),
        status,
        _display_note(entry),
    ]


def _fit_columns(tree: QTreeWidget, count: int) -> None:
    """Size the first *count* columns to their header and cell text."""
    for column in range(count):
        tree.header().setSectionResizeMode(
            column, QHeaderView.ResizeMode.ResizeToContents)


class BookBibleDialog(QDialog):
    """Display a derived Book Bible, accept candidates and export it."""

    def __init__(self, bible: dict, parent=None, job_id: str = "") -> None:
        super().__init__(parent)
        self._bible = dict(bible or {})
        self._job_id = str(job_id or "")
        self._busy = False
        self._runner = TaskRunner(self, max_threads=1)
        self.setWindowTitle(i18n.tr("全书设定集"))
        self.resize(1080, 680)
        if i18n.is_rtl():
            self.setLayoutDirection(Qt.LayoutDirection.RightToLeft)

        self.hint_label = QLabel(i18n.tr(
            "按出现次数排序的已确认、自动锁定人名、地名、术语与概念；"
            "自动锁定来自自动抽取，未经人工确认；待确认候选不会自动锁定。"))
        self.hint_label.setWordWrap(True)
        self.hint_label.setProperty("role", "muted")
        self.summary_label = QLabel("")

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels([
            i18n.tr("名称"), i18n.tr("译名"), i18n.tr("类别"),
            i18n.tr("出现次数"), i18n.tr("状态"), i18n.tr("说明"),
        ])
        self.tree.setRootIsDecorated(False)
        self.tree.setAlternatingRowColors(True)
        self.tree.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection)
        self.tree.setEditTriggers(
            QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tree.header().setStretchLastSection(True)
        _fit_columns(self.tree, 5)
        self.tree.itemDoubleClicked.connect(self._begin_edit)
        self.tree.currentItemChanged.connect(self._update_actions)
        self.status_label = QLabel("")
        self.status_label.setWordWrap(True)

        self.relations_label = QLabel(i18n.tr("人物关系"))
        self.relations_tree = QTreeWidget()
        self.relations_tree.setHeaderLabels([
            i18n.tr("人物关系"), i18n.tr("原文依据"),
        ])
        self.relations_tree.setRootIsDecorated(False)
        _fit_columns(self.relations_tree, 1)

        self.edit_btn = QPushButton(i18n.tr("修改译名…"))
        self.edit_btn.clicked.connect(self._edit_selected_target)
        self.accept_selected_btn = QPushButton(i18n.tr("接受所选"))
        self.accept_selected_btn.clicked.connect(self._accept_selected)
        self.accept_all_btn = QPushButton(i18n.tr("接受全部"))
        self.accept_all_btn.clicked.connect(self._accept_all)
        self.export_md_btn = QPushButton(i18n.tr("导出 Markdown…"))
        self.export_md_btn.clicked.connect(lambda: self._choose_export("md"))
        self.export_json_btn = QPushButton(i18n.tr("导出 JSON…"))
        self.export_json_btn.clicked.connect(lambda: self._choose_export("json"))
        self.close_btn = QPushButton(i18n.tr("关闭"))
        self.close_btn.clicked.connect(self.accept)

        layout = QVBoxLayout(self)
        layout.addWidget(self.hint_label)
        layout.addWidget(self.summary_label)
        layout.addWidget(self.tree, 2)
        layout.addWidget(self.relations_label)
        layout.addWidget(self.relations_tree, 1)
        layout.addWidget(self.status_label)
        buttons = QHBoxLayout()
        layout.addLayout(buttons)
        buttons.addWidget(self.edit_btn)
        buttons.addWidget(self.accept_selected_btn)
        buttons.addWidget(self.accept_all_btn)
        buttons.addStretch()
        buttons.addWidget(self.export_md_btn)
        buttons.addWidget(self.export_json_btn)
        buttons.addWidget(self.close_btn)
        self._populate(self._bible)

    def _populate(self, bible: dict) -> None:
        self._bible = dict(bible or {})
        stats = self._bible.get("stats") or {}
        auto_locked_count = int(stats.get("auto_locked") or 0)
        if "auto_locked" not in stats:
            auto_locked_count = sum(
                1 for item in self._bible.get("entries") or []
                if isinstance(item, dict)
                and not item.get("confirmed")
                and book_bible.is_auto_locked_entry(item))
        self.summary_label.setText(i18n.tr(
            "已确认 {v0} 条 · 自动锁定 {v1} 条 · 待确认 {v2} 条",
            v0=int(stats.get("confirmed") or 0),
            v1=auto_locked_count,
            v2=int(stats.get("candidates") or 0)))
        self.tree.clear()
        rows = [item for item in self._bible.get("entries") or []
                if isinstance(item, dict)]
        for entry in rows:
            item = QTreeWidgetItem(_row_values(entry))
            item.setData(0, Qt.ItemDataRole.UserRole, dict(entry))
            item.setToolTip(5, _display_note(entry))
            if _is_candidate(entry):
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsEditable)
                item.setToolTip(
                    1, i18n.tr("双击或点「修改译名…」编辑候选译名"))
            self.tree.addTopLevelItem(item)
        if not rows:
            self.status_label.setText(i18n.tr("暂无已确认或自动锁定条目。"))
        self.relations_tree.clear()
        relations = [item for item in self._bible.get("relations") or []
                     if isinstance(item, dict)]
        for relation in relations:
            text = "{subject} → {object}：{relation}".format(
                subject=str(relation.get("subject") or ""),
                object=str(relation.get("object") or ""),
                relation=str(relation.get("relation") or ""))
            quote = str(relation.get("evidence_quote")
                        or relation.get("quote") or "")
            segment = relation.get("evidence_segment", relation.get("segment"))
            evidence = (i18n.tr("第 {v0} 段：{v1}", v0=int(segment) + 1, v1=quote)
                        if isinstance(segment, int) else quote)
            self.relations_tree.addTopLevelItem(
                QTreeWidgetItem([text, evidence]))
        if not relations:
            self.relations_tree.addTopLevelItem(
                QTreeWidgetItem([i18n.tr("暂无有依据的人物关系。"), ""]))
        self._update_actions()

    def _candidate_item(self):
        item = self.tree.currentItem()
        if item is None:
            return None
        entry = item.data(0, Qt.ItemDataRole.UserRole)
        if not isinstance(entry, dict) or not _is_candidate(entry):
            return None
        return item

    def _has_candidates(self) -> bool:
        for index in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(index)
            entry = item.data(0, Qt.ItemDataRole.UserRole)
            if isinstance(entry, dict) and _is_candidate(entry):
                return True
        return False

    def _update_actions(self, *_args) -> None:
        candidate = self._candidate_item() if not self._busy else None
        self.edit_btn.setEnabled(candidate is not None)
        self.accept_selected_btn.setEnabled(
            candidate is not None and bool(self._job_id))
        self.accept_all_btn.setEnabled(
            bool(self._job_id) and not self._busy and self._has_candidates())

    def _set_busy(self, busy: bool) -> None:
        self._busy = bool(busy)
        self.tree.setEnabled(not self._busy)
        self.edit_btn.setEnabled(False)
        self.accept_selected_btn.setEnabled(False)
        self.accept_all_btn.setEnabled(False)
        if not self._busy:
            self.tree.setEnabled(True)
            self._update_actions()

    def _begin_edit(self, item, _column) -> None:
        entry = item.data(0, Qt.ItemDataRole.UserRole)
        if self._busy or not isinstance(entry, dict) or not _is_candidate(entry):
            return
        self.tree.editItem(item, 1)

    def _edit_selected_target(self) -> None:
        item = self._candidate_item()
        if item is None or self._busy:
            return
        editor = QInputDialog(self)
        editor.setWindowTitle(i18n.tr("修改候选译名"))
        editor.setLabelText(i18n.tr("候选译名"))
        editor.setTextValue(item.text(1).strip())
        editor.setOkButtonText(i18n.tr("确定"))
        editor.setCancelButtonText(i18n.tr("取消"))
        if editor.exec() != QDialog.DialogCode.Accepted:
            return
        item.setText(1, str(editor.textValue() or "").strip())
        self._update_actions()

    def _payload(self, item) -> dict:
        entry = dict(item.data(0, Qt.ItemDataRole.UserRole) or {})
        entry["target"] = item.text(1).strip()
        return entry

    def _accept_selected(self) -> None:
        item = self._candidate_item()
        if item is None or self._busy or not self._job_id:
            return
        row = self._payload(item)
        if not row.get("target"):
            self.status_label.setText(i18n.tr("请先为候选填写译名。"))
            return
        self._start_accept([row], 0)

    def _accept_all(self) -> None:
        if self._busy or not self._job_id:
            return
        rows = []
        skipped = 0
        for index in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(index)
            entry = item.data(0, Qt.ItemDataRole.UserRole)
            if not isinstance(entry, dict) or not _is_candidate(entry):
                continue
            row = self._payload(item)
            if not row.get("target"):
                skipped += 1
                continue
            rows.append(row)
        if not rows:
            self.status_label.setText(i18n.tr("请先为候选填写译名。"))
            return
        self._start_accept(rows, skipped)

    def _start_accept(self, rows: list[dict], skipped: int) -> None:
        job_id = self._job_id
        self._set_busy(True)
        self.status_label.setText(i18n.tr("正在接受候选译名…"))
        from . import adapter

        def work(payload_rows: list[dict]):
            message = adapter.accept_book_bible_candidates(
                job_id, payload_rows)
            bible = adapter.book_bible_view(job_id)
            return message, bible

        def done(result) -> None:
            self._set_busy(False)
            if not isinstance(result, tuple) or len(result) != 2:
                return
            message, bible = result
            text = str(message or "")
            if skipped:
                skipped_text = i18n.tr(
                    "已跳过 {v0} 条未填译名的候选。", v0=skipped)
                text = f"{text}；{skipped_text}" if text else skipped_text
            self._populate(bible)
            self.status_label.setText(text)

        def failed(message: str, detail: str) -> None:
            self._set_busy(False)
            self.status_label.setText(
                i18n.tr("接受失败：{v0}", v0=message or detail))
            QMessageBox.warning(
                self, i18n.tr("全书设定集"), self.status_label.text())

        self._runner.submit(
            work, rows, on_done=done, on_error=failed,
            label="book-bible-accept")

    def _choose_export(self, fmt: str) -> None:
        suffix = ".json" if fmt == "json" else ".md"
        path, _selected = QFileDialog.getSaveFileName(
            self, i18n.tr("导出全书设定集"),
            "book-bible" + suffix,
            "JSON (*.json)" if fmt == "json" else "Markdown (*.md)")
        if not path:
            return
        try:
            saved = book_bible.export_book_bible(
                self._bible, path, format=fmt)
        except (OSError, ValueError) as exc:
            self.status_label.setText(
                i18n.tr("导出失败：{v0}", v0=str(exc)))
            QMessageBox.warning(self, i18n.tr("全书设定集"),
                                self.status_label.text())
            return
        self.status_label.setText(i18n.tr("已导出：{v0}", v0=saved))


def open_book_bible_dialog(window, job_id: str | None = None) -> None:
    """Read the derived summary off the UI thread and show the dialog."""
    if not hasattr(window, "_run_with_busy"):
        host = window.parent() if hasattr(window, "parent") else None
        if host is not None and hasattr(host, "_run_with_busy"):
            window = host
    job_id = str(job_id or getattr(window, "_current_job_id", "") or "")
    if not job_id:
        return
    from . import adapter

    def load(requested_job_id: str):
        return adapter.book_bible_view(requested_job_id)

    def opened(result, request_job: str = job_id) -> None:
        if getattr(window, "_current_job_id", job_id) != request_job:
            return
        if not isinstance(result, dict):
            return
        dialog = BookBibleDialog(result, parent=window, job_id=request_job)
        dialog.exec()
        dialog.deleteLater()

    if hasattr(window, "_run_with_busy"):
        window._run_with_busy(
            i18n.tr("全书设定集"), i18n.tr("正在读取全书设定集…"),
            load, job_id, on_done=opened, for_job=job_id)
    else:
        try:
            opened(load(job_id))
        except Exception as exc:  # noqa: BLE001 - surface adapter refusal
            QMessageBox.warning(
                window, i18n.tr("全书设定集"),
                i18n.tr("无法读取全书设定集：{v0}", v0=str(exc)))
