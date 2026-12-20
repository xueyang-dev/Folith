"""全书设定集：查看已确认实体/术语/概念并导出 Markdown 或 JSON（#676 / OC-273）。"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog, QFileDialog, QHBoxLayout, QLabel, QMessageBox, QPushButton,
    QTreeWidget, QTreeWidgetItem, QVBoxLayout,
)

from folith import book_bible

from . import i18n


def _row_values(entry):
    return [
        str(entry.get("source") or ""),
        str(entry.get("preferred_target") or ""),
        str(entry.get("kind") or ""),
        str(int(entry.get("occurrence_count") or 0)),
        i18n.tr("已确认") if entry.get("confirmed") else i18n.tr("待确认"),
    ]


class BookBibleDialog(QDialog):
    """Display a derived Book Bible and export it to a user-chosen path."""

    def __init__(self, bible: dict, parent=None, job_id: str = "") -> None:
        super().__init__(parent)
        self._bible = dict(bible or {})
        self._job_id = str(job_id or "")
        self.setWindowTitle(i18n.tr("全书设定集"))
        self.resize(980, 660)
        if i18n.is_rtl():
            self.setLayoutDirection(Qt.LayoutDirection.RightToLeft)

        self.hint_label = QLabel(i18n.tr(
            "按出现次数排序的已确认人名、地名、术语与概念；待确认候选不会自动锁定。"))
        self.hint_label.setWordWrap(True)
        self.hint_label.setProperty("role", "muted")
        stats = self._bible.get("stats") or {}
        self.summary_label = QLabel(i18n.tr(
            "已确认 {v0} 条 · 待确认 {v1} 条",
            v0=int(stats.get("confirmed") or 0),
            v1=int(stats.get("candidates") or 0)))

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels([
            i18n.tr("名称"), i18n.tr("译名"), i18n.tr("类别"),
            i18n.tr("出现次数"), i18n.tr("状态"),
        ])
        self.tree.setRootIsDecorated(False)
        self.tree.setAlternatingRowColors(True)
        self.tree.header().setStretchLastSection(True)
        entries = [item for item in self._bible.get("entries") or []
                   if isinstance(item, dict)]
        for entry in entries:
            self.tree.addTopLevelItem(QTreeWidgetItem(_row_values(entry)))
        if not entries:
            self.status_label = QLabel(i18n.tr("暂无已确认条目。"))
        else:
            self.status_label = QLabel("")
        self.status_label.setWordWrap(True)

        self.relations_label = QLabel(i18n.tr("人物关系"))
        self.relations_tree = QTreeWidget()
        self.relations_tree.setHeaderLabels([
            i18n.tr("人物关系"), i18n.tr("原文依据"),
        ])
        self.relations_tree.setRootIsDecorated(False)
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
        buttons.addWidget(self.export_md_btn)
        buttons.addWidget(self.export_json_btn)
        buttons.addStretch()
        buttons.addWidget(self.close_btn)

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
            QMessageBox.warning(window, i18n.tr("全书设定集"),
                                i18n.tr("导出失败：{v0}", v0=str(exc)))
