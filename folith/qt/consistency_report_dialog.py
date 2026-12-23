"""全书一致性报告对话框（#479）。

把跨章节的术语冲突与实体名冲突按严重度/出现次数汇总成一张卡，展开可看
逐段定位与依据；每条可回修的冲突提供「预览并统一…」入口，复用 #794 的
逐段预览与显式确认回修，报告本身不写任务状态、不调用模型。
"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QFileDialog, QHBoxLayout, QLabel, QMessageBox,
    QPushButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout,
)

from . import i18n, style as _style
from .workers import TaskRunner
from .layout_direction import set_layout_direction

_SEVERITY_KEYS = {
    "blocking": "必须处理",
    "actionable": "建议处理",
    "informational": "仅供参考",
}
_CATEGORY_KEYS = {"terminology": "术语", "entity": "实体名"}
_ACTION_KEYS = {
    "rewrite": "可统一",
    "protected": "受保护，不自动修改",
    "manual": "需人工确认",
    "finding": "已记录冲突",
}
_MAX_CHILDREN = 200


def _clip(value, limit: int = 120) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _severity_label(value: str) -> str:
    return i18n.tr(_SEVERITY_KEYS.get(str(value or ""), "仅供参考"))


def _category_label(value: str) -> str:
    return i18n.tr(_CATEGORY_KEYS.get(str(value or ""), "术语"))


def _action_label(value: str) -> str:
    return i18n.tr(_ACTION_KEYS.get(str(value or ""), "已记录冲突"))


class ConsistencyReportDialog(QDialog):
    """View the whole-book consistency report and open #794 previews."""

    def __init__(self, report: dict, job_id: str = "", parent=None,
                 host=None) -> None:
        super().__init__(parent)
        self._report = dict(report or {})
        self._job_id = str(job_id or "")
        self._host = host if host is not None else parent
        self._busy = False
        self._populated_ids: set[str] = set()
        self._runner = TaskRunner(self, max_threads=1)
        self._top_items: dict[str, QTreeWidgetItem] = {}

        self.setWindowTitle(i18n.tr("全书一致性报告"))
        self.resize(1120, 680)
        if i18n.is_rtl():
            set_layout_direction(self, Qt.LayoutDirection.RightToLeft)

        self.hint_label = QLabel(i18n.tr(
            "按严重度和出现次数汇总跨章节的术语与实体名冲突；"
            "展开查看段落定位与依据，仅在预览中确认后才会改写译文。"))
        self.hint_label.setWordWrap(True)
        self.hint_label.setProperty("role", "muted")
        self.summary_label = QLabel("")
        self.summary_label.setWordWrap(True)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels([
            i18n.tr("严重度"), i18n.tr("冲突（名称）"), i18n.tr("首选译名"),
            i18n.tr("出现段落"), i18n.tr("回修状态"), i18n.tr("依据"),
        ])
        self.tree.setRootIsDecorated(True)
        self.tree.setAlternatingRowColors(True)
        self.tree.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection)
        self.tree.setEditTriggers(
            QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tree.setColumnWidth(0, 96)
        self.tree.setColumnWidth(1, 260)
        self.tree.setColumnWidth(2, 140)
        self.tree.setColumnWidth(3, 90)
        self.tree.setColumnWidth(4, 150)
        self.tree.header().setStretchLastSection(True)

        self.preview_btn = QPushButton(i18n.tr("预览并统一…"))
        _style.set_button(self.preview_btn, "primary")
        self.preview_btn.clicked.connect(self._preview_selected)
        self.export_md_btn = QPushButton(i18n.tr("导出 Markdown…"))
        self.export_md_btn.clicked.connect(lambda: self._choose_export("md"))
        self.export_json_btn = QPushButton(i18n.tr("导出 JSON…"))
        self.export_json_btn.clicked.connect(lambda: self._choose_export("json"))
        self.close_btn = QPushButton(i18n.tr("关闭"))
        self.close_btn.clicked.connect(self.accept)
        self.status_label = QLabel("")
        self.status_label.setWordWrap(True)

        layout = QVBoxLayout(self)
        layout.addWidget(self.hint_label)
        layout.addWidget(self.summary_label)
        layout.addWidget(self.tree, 1)
        layout.addWidget(self.status_label)
        buttons = QHBoxLayout()
        layout.addLayout(buttons)
        buttons.addWidget(self.preview_btn)
        buttons.addStretch(1)
        buttons.addWidget(self.export_md_btn)
        buttons.addWidget(self.export_json_btn)
        buttons.addWidget(self.close_btn)

        self.tree.itemExpanded.connect(self._on_expanded)
        self.tree.currentItemChanged.connect(self._selection_changed)
        self._populate(self._report)

    def _populate(self, report: dict) -> None:
        self._report = dict(report or {})
        summary = self._report.get("summary") or {}
        self.summary_label.setText(i18n.tr(
            "冲突 {v0} 项 · 涉及段落 {v1} 段 · 可预览并统一 {v2} 项",
            v0=int(summary.get("total_conflicts") or 0),
            v1=int(summary.get("total_segments") or 0),
            v2=int(summary.get("repairable_conflicts") or 0)))
        self._top_items = {}
        self._populated_ids = set()
        self.tree.blockSignals(True)
        self.tree.clear()
        conflicts = [item for item in self._report.get("conflicts") or []
                     if isinstance(item, dict)]
        for conflict in conflicts:
            severity = str(conflict.get("severity") or "actionable")
            category = str(conflict.get("category") or "terminology")
            source = str(conflict.get("source") or "")
            preferred = str(conflict.get("preferred_target") or "")
            count = int(conflict.get("occurrence_count") or 0)
            available = bool(conflict.get("repair_available")
                             and conflict.get("repair_id"))
            top = QTreeWidgetItem(self.tree)
            top.setData(0, Qt.ItemDataRole.UserRole, dict(conflict))
            top.setText(0, _severity_label(severity))
            top.setText(1, f"{_category_label(category)}「{source}」")
            top.setText(2, preferred)
            top.setText(3, i18n.tr("{v0} 段", v0=count))
            top.setText(4, i18n.tr("可预览并统一") if available
                        else i18n.tr("需人工处理"))
            top.setText(5, _clip(conflict.get("reason") or conflict.get("basis")))
            top.setToolTip(5, str(conflict.get("basis") or conflict.get("reason") or ""))
            # 子行只在展开时创建，全书级定位（可能上万段）不会卡住界面。
            placeholder = QTreeWidgetItem(top)
            placeholder.setText(1, i18n.tr("展开查看段落定位与依据…"))
            placeholder.setData(0, Qt.ItemDataRole.UserRole, ("placeholder",))
            cid = str(conflict.get("conflict_id") or "")
            if cid:
                self._top_items[cid] = top
        self.tree.blockSignals(False)
        if not conflicts:
            self.status_label.setText(i18n.tr("未发现跨章节的术语或实体名冲突。"))
        self._selection_changed()

    def _on_expanded(self, top: QTreeWidgetItem) -> None:
        if top.childCount() != 1:
            return
        placeholder = top.child(0)
        data = placeholder.data(0, Qt.ItemDataRole.UserRole)
        if not (isinstance(data, tuple) and data[:1] == ("placeholder",)):
            return
        conflict = top.data(0, Qt.ItemDataRole.UserRole)
        if not isinstance(conflict, dict):
            return
        cid = str(conflict.get("conflict_id") or "")
        if cid and cid in self._populated_ids:
            return
        if cid:
            self._populated_ids.add(cid)
        locations = [row for row in conflict.get("locations") or []
                     if isinstance(row, dict)]
        self.tree.blockSignals(True)
        top.takeChildren()
        for location in locations[:_MAX_CHILDREN]:
            child = QTreeWidgetItem(top)
            number = location.get("segment_number")
            if not isinstance(number, int):
                index = location.get("segment_index")
                number = index + 1 if isinstance(index, int) else 0
            section = str(location.get("section_id") or "")
            place = i18n.tr("第 {v0} 段", v0=number)
            if section:
                place += f" · {section}"
            action = str(location.get("action") or "finding")
            child.setText(0, _action_label(action))
            child.setText(1, place)
            child.setText(2, _clip(location.get("source")))
            target = str(location.get("target") or "")
            after = str(location.get("after") or "")
            child.setText(3, _clip(f"{target} → {after}" if after else target))
            child.setText(4, " / ".join(
                str(value) for value in location.get("variants") or []))
            reason = str(location.get("reason") or "")
            child.setText(5, _clip(reason))
            child.setToolTip(2, str(location.get("source") or ""))
            child.setToolTip(3, target if not after else f"{target} → {after}")
            child.setToolTip(5, reason)
        if len(locations) > _MAX_CHILDREN:
            extra = QTreeWidgetItem(top)
            extra.setText(1, i18n.tr(
                "仅显示前 {v0} 段，完整报告请导出查看。",
                v0=_MAX_CHILDREN))
        self.tree.blockSignals(False)

    def _selected_conflict(self):
        item = self.tree.currentItem()
        if item is None:
            return None
        conflict = item.data(0, Qt.ItemDataRole.UserRole)
        if isinstance(conflict, dict):
            return conflict
        parent = item.parent()
        if parent is not None:
            data = parent.data(0, Qt.ItemDataRole.UserRole)
            if isinstance(data, dict):
                return data
        return None

    def _selection_changed(self, *_args) -> None:
        conflict = self._selected_conflict()
        available = bool(conflict
                         and conflict.get("repair_available")
                         and conflict.get("repair_id"))
        self.preview_btn.setEnabled(available and not self._busy)

    def _set_busy(self, busy: bool) -> None:
        self._busy = bool(busy)
        self.tree.setEnabled(not self._busy)
        self.export_md_btn.setEnabled(not self._busy)
        self.export_json_btn.setEnabled(not self._busy)
        self.preview_btn.setEnabled(
            not self._busy and self._preview_available())
        self.close_btn.setEnabled(not self._busy)

    def _preview_available(self) -> bool:
        conflict = self._selected_conflict()
        return bool(conflict and conflict.get("repair_available")
                    and conflict.get("repair_id"))

    def _preview_selected(self) -> None:
        conflict = self._selected_conflict()
        if not conflict or not conflict.get("repair_available"):
            self.status_label.setText(
                i18n.tr("请选择一条可预览统一的一致性问题。"))
            return
        repair_id = str(conflict.get("repair_id") or "")
        if not repair_id:
            return
        from .consistency_repair_dialog import open_consistency_repair_dialog

        self.status_label.setText(i18n.tr("正在打开预览…"))
        open_consistency_repair_dialog(
            self._host, repair_id=repair_id, job_id=self._job_id,
            on_applied=self._reload_report)

    def _reload_report(self) -> None:
        if not self._job_id:
            return
        from . import adapter

        job_id = self._job_id
        self._set_busy(True)
        self.status_label.setText(i18n.tr("正在刷新全书一致性报告…"))

        def work():
            return adapter.consistency_report_view(job_id)

        def done(result) -> None:
            self._set_busy(False)
            if not isinstance(result, dict):
                return
            self._populate(result)
            self.status_label.setText(i18n.tr("已刷新全书一致性报告。"))

        def failed(message: str, _detail: str) -> None:
            self._set_busy(False)
            self.status_label.setText(
                i18n.tr("无法读取全书一致性报告：{v0}", v0=message))

        self._runner.submit(
            work, on_done=done, on_error=failed,
            label=i18n.tr("全书一致性报告"))

    def _choose_export(self, fmt: str) -> None:
        suffix = ".json" if fmt == "json" else ".md"
        path, _selected = QFileDialog.getSaveFileName(
            self, i18n.tr("导出全书一致性报告"),
            "consistency-report" + suffix,
            "JSON (*.json)" if fmt == "json" else "Markdown (*.md)")
        if not path:
            return
        from . import adapter

        try:
            saved = adapter.export_consistency_report(
                self._job_id, path, format=fmt, report=self._report)
        except (adapter.AdapterError, OSError, ValueError) as exc:
            self.status_label.setText(
                i18n.tr("导出失败：{v0}", v0=str(exc)))
            QMessageBox.warning(
                self, i18n.tr("全书一致性报告"), self.status_label.text())
            return
        self.status_label.setText(i18n.tr("已导出：{v0}", v0=saved))


def open_consistency_report_dialog(window, job_id: str | None = None) -> None:
    """Read the report off the UI thread and show the dialog."""
    if not hasattr(window, "_run_with_busy"):
        host = window.parent() if hasattr(window, "parent") else None
        if host is not None and hasattr(host, "_run_with_busy"):
            window = host
    job_id = str(job_id or getattr(window, "_current_job_id", "") or "")
    if not job_id:
        return
    from . import adapter

    def load(requested_job_id: str):
        return adapter.consistency_report_view(requested_job_id)

    def opened(result, request_job: str = job_id) -> None:
        if getattr(window, "_current_job_id", job_id) != request_job:
            return
        if not isinstance(result, dict):
            return
        dialog = ConsistencyReportDialog(
            result, job_id=request_job, parent=window, host=window)
        dialog.exec()
        dialog.deleteLater()

    if hasattr(window, "_run_with_busy"):
        window._run_with_busy(
            i18n.tr("全书一致性报告"),
            i18n.tr("正在生成全书一致性报告…"),
            load, job_id, on_done=opened, for_job=job_id)
    else:
        try:
            opened(load(job_id))
        except Exception as exc:  # noqa: BLE001 - surface adapter refusal
            QMessageBox.warning(
                window, i18n.tr("全书一致性报告"),
                i18n.tr("无法读取全书一致性报告：{v0}", v0=str(exc)))
