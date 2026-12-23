"""逐段预览并确认应用一致性回修建议（#794）。

The dialog is the GUI review surface for ``core.consistency_repair_suggestions``
and ``core.apply_consistency_repair``.  Suggestions are read on a worker thread
through the typed operation layer; nothing is rewritten until the user expands
a suggestion, reviews its per-segment before/after rows, selects rows and
presses the apply button.  Applying revalidates the whole preview under the
task lock, so a stale preview is refused instead of overwriting newer text.
"""
from __future__ import annotations

import weakref
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QPushButton, QTreeWidget, QTreeWidgetItem,
    QVBoxLayout,
)
from shiboken6 import Shiboken

from . import i18n, style as _style
from .layout_direction import set_layout_direction


_PROTECTED_COPY = {
    "human_target": "人工改写过或确认过的译文，批量回修不会覆盖",
    "readonly_segment": "只读段落，需要逐段处理",
    "excluded_segment": "已排除段落，不进入译文与交付",
    "concept_exception": "已批准的概念段落例外，保留原译法",
    "metalinguistic_evidence": "正文语言例证或被讨论词形，修改会破坏论证证据",
}


def _changed_count(suggestion: dict) -> int:
    return len([row for row in suggestion.get("changes") or []
                if isinstance(row, dict) and isinstance(row.get("index"), int)])


class ConsistencyRepairDialog(QDialog):
    """List consistency repair suggestions with per-segment preview rows."""

    applyRequested = Signal(list)

    def __init__(self, suggestions: list[dict], parent=None) -> None:
        super().__init__(parent)
        self._suggestions = [dict(item) for item in suggestions or []
                             if isinstance(item, dict)]
        self._is_busy = False
        self._syncing = False
        self._selection: dict[int, set[int]] = {}
        self._top_items: dict[str, QTreeWidgetItem] = {}
        self._children_loaded: set[int] = set()
        for row_idx, item in enumerate(self._suggestions):
            self._selection[row_idx] = {
                int(change["index"]) for change in item.get("changes") or []
                if isinstance(change, dict) and isinstance(change.get("index"), int)
            }

        self.setWindowTitle(i18n.tr("一致性回修"))
        self.resize(1080, 620)
        if i18n.is_rtl():
            set_layout_direction(self, Qt.LayoutDirection.RightToLeft)

        self.hint_label = QLabel(i18n.tr(
            "展开查看每一段的修改前/后预览，勾选要回修的段落后再确认。"
            "确认前不会改写任何译文；受保护的段落只列出、不自动修改。"))
        self.hint_label.setWordWrap(True)
        self.hint_label.setProperty("role", "muted")

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels([
            "", i18n.tr("回修建议"), i18n.tr("建议译法"),
            i18n.tr("可修改段"), i18n.tr("观察到的旧译法"),
        ])
        self.tree.setRootIsDecorated(True)
        self.tree.setColumnWidth(0, 56)
        self.tree.setColumnWidth(1, 330)
        self.tree.setColumnWidth(2, 150)
        self.tree.setColumnWidth(3, 90)
        self.tree.header().setStretchLastSection(True)
        self.tree.setAlternatingRowColors(True)

        self.select_all_btn = QPushButton(i18n.tr("全选"))
        self.select_none_btn = QPushButton(i18n.tr("全不选"))
        self.apply_btn = QPushButton(i18n.tr("回修所选（{v0} 项，{v1} 段）", v0=0, v1=0))
        _style.set_button(self.apply_btn, "primary")
        self.close_btn = QPushButton(i18n.tr("关闭"))
        self.status_label = QLabel(
            i18n.tr("没有需要回修的一致性冲突。") if not self._suggestions else "")
        self.status_label.setWordWrap(True)

        layout = QVBoxLayout(self)
        layout.addWidget(self.hint_label)
        layout.addWidget(self.tree, 1)
        layout.addWidget(self.status_label)
        buttons = QHBoxLayout()
        layout.addLayout(buttons)
        buttons.addWidget(self.select_all_btn)
        buttons.addWidget(self.select_none_btn)
        buttons.addStretch()
        buttons.addWidget(self.apply_btn)
        buttons.addWidget(self.close_btn)

        self._populate_tree()
        self.tree.itemExpanded.connect(self._on_expanded)
        self.tree.itemChanged.connect(self._on_item_changed)
        self.select_all_btn.clicked.connect(self._select_all)
        self.select_none_btn.clicked.connect(self._select_none)
        self.apply_btn.clicked.connect(self._emit_apply)
        self.close_btn.clicked.connect(self.reject)
        self._sync()

    def _populate_tree(self) -> None:
        self.tree.blockSignals(True)
        for row_idx, item in enumerate(self._suggestions):
            change_count = _changed_count(item)
            top = QTreeWidgetItem(self.tree)
            top.setData(0, Qt.ItemDataRole.UserRole, ("suggestion", row_idx))
            top.setFlags(top.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            top.setCheckState(0, Qt.CheckState.Checked if change_count
                              else Qt.CheckState.Unchecked)
            summary = i18n.tr(
                "按已确认译名「{v0}」回修「{v1}」",
                v0=str(item.get("preferred_target") or ""),
                v1=str(item.get("source") or ""))
            top.setText(1, summary)
            top.setText(2, str(item.get("preferred_target") or ""))
            extra = []
            protected = len(item.get("protected") or [])
            manual = len(item.get("manual") or [])
            if protected:
                extra.append(i18n.tr("保留 {v0} 段", v0=protected))
            if manual:
                extra.append(i18n.tr("需人工确认 {v0} 段", v0=manual))
            top.setText(3, i18n.tr("{v0} 段", v0=change_count)
                        + ("（" + "，".join(extra) + "）" if extra else ""))
            top.setText(4, " / ".join(str(value) for value in
                                      item.get("observed_targets") or []))
            self._top_items[str(item.get("repair_id") or "")] = top
            if change_count or protected or manual:
                placeholder = QTreeWidgetItem(top)
                placeholder.setText(1, i18n.tr("展开查看逐段修改预览…"))
                placeholder.setData(0, Qt.ItemDataRole.UserRole, ("placeholder", row_idx))
        self.tree.blockSignals(False)

    def _on_expanded(self, top: QTreeWidgetItem) -> None:
        if top.childCount() != 1:
            return
        data = top.data(0, Qt.ItemDataRole.UserRole)
        if not (isinstance(data, tuple) and data[0] == "suggestion"):
            return
        row_idx = int(data[1])
        placeholder = top.child(0)
        pdata = placeholder.data(0, Qt.ItemDataRole.UserRole)
        if not (isinstance(pdata, tuple) and pdata[0] == "placeholder"):
            return
        if row_idx in self._children_loaded:
            return
        self._children_loaded.add(row_idx)
        item = self._suggestions[row_idx]
        self.tree.blockSignals(True)
        top.takeChildren()
        for change in item.get("changes") or []:
            if not isinstance(change, dict) or not isinstance(change.get("index"), int):
                continue
            index = int(change["index"])
            child = QTreeWidgetItem(top)
            child.setFlags(child.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            child.setData(0, Qt.ItemDataRole.UserRole, ("change", row_idx, index))
            child.setCheckState(0, Qt.CheckState.Checked
                                if index in self._selection.get(row_idx, set())
                                else Qt.CheckState.Unchecked)
            child.setText(1, i18n.tr(
                "第 {v0} 段：{v1} → {v2}", v0=index + 1,
                v1=str(change.get("before") or ""),
                v2=str(change.get("after") or "")))
            child.setText(2, str(change.get("after") or ""))
            child.setText(4, str(change.get("before") or ""))
        for protected in item.get("protected") or []:
            if not isinstance(protected, dict):
                continue
            reason = str(protected.get("reason") or "")
            child = QTreeWidgetItem(top)
            child.setData(0, Qt.ItemDataRole.UserRole, ("protected", row_idx))
            label = i18n.tr(_PROTECTED_COPY.get(reason, "受保护段落，不自动修改"))
            child.setText(1, i18n.tr(
                "第 {v0} 段（保留）：{v1} · {v2}", v0=int(protected.get("index") or 0) + 1,
                v1=label, v2=str(protected.get("before") or "")))
        for manual in item.get("manual") or []:
            if not isinstance(manual, dict):
                continue
            child = QTreeWidgetItem(top)
            child.setData(0, Qt.ItemDataRole.UserRole, ("manual", row_idx))
            child.setText(1, i18n.tr(
                "第 {v0} 段（需人工确认）：{v1}", v0=int(manual.get("index") or 0) + 1,
                v1=str(manual.get("before") or "")))
        self.tree.blockSignals(False)
        self._set_top_state(row_idx)

    def _set_top_state(self, row_idx: int) -> None:
        item = self._suggestions[row_idx]
        top = self._top_items.get(str(item.get("repair_id") or ""))
        if top is None:
            return
        all_indexes = {int(change["index"]) for change in item.get("changes") or []
                       if isinstance(change, dict)
                       and isinstance(change.get("index"), int)}
        selected = self._selection.get(row_idx, set())
        self.tree.blockSignals(True)
        if all_indexes and selected == all_indexes:
            top.setCheckState(0, Qt.CheckState.Checked)
        elif selected:
            top.setCheckState(0, Qt.CheckState.PartiallyChecked)
        else:
            top.setCheckState(0, Qt.CheckState.Unchecked)
        self.tree.blockSignals(False)

    def _on_item_changed(self, item: QTreeWidgetItem, _column: int) -> None:
        if self._syncing:
            return
        self._syncing = True
        try:
            data = item.data(0, Qt.ItemDataRole.UserRole)
            if not (isinstance(data, tuple) and data):
                return
            if data[0] == "suggestion":
                row_idx = int(data[1])
                checked = item.checkState(0) == Qt.CheckState.Checked
                indexes = {int(change["index"])
                           for change in self._suggestions[row_idx].get("changes") or []
                           if isinstance(change, dict)
                           and isinstance(change.get("index"), int)}
                self._selection[row_idx] = indexes if checked else set()
                if row_idx in self._children_loaded:
                    self.tree.blockSignals(True)
                    for pos in range(item.childCount()):
                        child = item.child(pos)
                        cdata = child.data(0, Qt.ItemDataRole.UserRole)
                        if isinstance(cdata, tuple) and cdata[:1] == ("change",):
                            child.setCheckState(
                                0, Qt.CheckState.Checked if checked
                                else Qt.CheckState.Unchecked)
                    self.tree.blockSignals(False)
            elif data[0] == "change":
                row_idx, index = int(data[1]), int(data[2])
                selected = self._selection.setdefault(row_idx, set())
                if item.checkState(0) == Qt.CheckState.Checked:
                    selected.add(index)
                else:
                    selected.discard(index)
                self._set_top_state(row_idx)
            self._sync()
        finally:
            self._syncing = False

    def _select_all(self) -> None:
        for row_idx, item in enumerate(self._suggestions):
            self._selection[row_idx] = {
                int(change["index"]) for change in item.get("changes") or []
                if isinstance(change, dict) and isinstance(change.get("index"), int)}
            self._set_top_state(row_idx)
        self._sync()

    def _select_none(self) -> None:
        for row_idx in range(len(self._suggestions)):
            self._selection[row_idx] = set()
            self._set_top_state(row_idx)
        self._sync()

    def selected_repairs(self) -> list[dict]:
        result = []
        for row_idx, item in enumerate(self._suggestions):
            indexes = sorted(self._selection.get(row_idx, set()))
            if indexes:
                result.append({
                    "repair_id": str(item.get("repair_id") or ""),
                    "preview": item,
                    "selected": indexes,
                })
        return result

    def _sync(self) -> None:
        chosen = self.selected_repairs()
        count = sum(len(entry["selected"]) for entry in chosen)
        self.apply_btn.setText(i18n.tr(
            "回修所选（{v0} 项，{v1} 段）", v0=len(chosen), v1=count))
        self.apply_btn.setEnabled(bool(chosen) and not self._is_busy)
        self.select_all_btn.setEnabled(not self._is_busy and bool(self._suggestions))
        self.select_none_btn.setEnabled(not self._is_busy and bool(self._suggestions))
        self.close_btn.setEnabled(not self._is_busy)
        self.tree.setEnabled(not self._is_busy)

    def set_busy(self, busy: bool) -> None:
        self._is_busy = bool(busy)
        self._sync()

    def set_status(self, text: str) -> None:
        self.status_label.setText(text)

    def mark_applied(self, repair_id: str) -> None:
        top = self._top_items.pop(str(repair_id or ""), None)
        if top is not None:
            pos = self.tree.indexOfTopLevelItem(top)
            if pos >= 0:
                self.tree.takeTopLevelItem(pos)
        for row_idx, item in enumerate(self._suggestions):
            if str(item.get("repair_id") or "") == str(repair_id or ""):
                self._selection[row_idx] = set()
        self._sync()

    def _emit_apply(self) -> None:
        chosen = self.selected_repairs()
        if chosen and not self._is_busy:
            self.applyRequested.emit(chosen)

    def reject(self) -> None:
        if not self._is_busy:
            super().reject()


def _load_suggestions(job_id: str) -> list[dict]:
    from . import adapter
    return adapter.consistency_repair_suggestions(job_id)


def open_consistency_repair_dialog(window, *, repair_id: str | None = None,
                                   job_id: str | None = None,
                                   on_applied=None) -> None:
    """Open the review-page consistency repair dialog for the active task."""
    active_job = str(job_id or getattr(window, "_current_job_id", "") or "")
    if not active_job:
        return

    def load(requested_job_id: str) -> list[dict]:
        suggestions = _load_suggestions(requested_job_id)
        wanted = str(repair_id or "")
        if wanted:
            suggestions = [item for item in suggestions
                           if str(item.get("repair_id") or "") == wanted]
        return suggestions

    def opened(result) -> None:
        if active_job != getattr(window, "_current_job_id", active_job):
            return
        dialog = ConsistencyRepairDialog(list(result or []), parent=window)
        dialog_ref = weakref.ref(dialog)

        def live():
            candidate = dialog_ref()
            if candidate is None or not Shiboken.isValid(candidate):
                return None
            return candidate

        def run_applies(selections: list[dict]) -> None:
            active = live()
            if active is None or not selections:
                return
            active.set_busy(True)
            active.set_status(i18n.tr("正在回修所选段落…"))
            from . import adapter

            results: list[dict] = []

            def finish() -> None:
                target = live()
                if target is None:
                    return
                ok = [item for item in results if item["ok"]]
                failed = [item for item in results if not item["ok"]]
                changed = sum(int(item.get("changed") or 0) for item in ok)
                if failed:
                    detail = "；".join(
                        f"{item['repair_id']}（{item['error']}）" for item in failed)
                    status = i18n.tr(
                        "已回修 {v0} 项（{v1} 段），失败 {v2} 项：{v3}",
                        v0=len(ok), v1=changed, v2=len(failed), v3=detail)
                else:
                    status = i18n.tr("已回修 {v0} 项（{v1} 段）。",
                                     v0=len(ok), v1=changed)
                target.set_busy(False)
                target.set_status(status)
                if ok:
                    if on_applied is not None:
                        on_applied()
                    if hasattr(window, "refresh_workbench"):
                        window.refresh_workbench(force=True)

            def apply_next(remaining: list[dict]) -> None:
                active_now = live()
                if active_now is None:
                    return
                if not remaining:
                    finish()
                    return
                entry = remaining[0]
                rest = remaining[1:]

                def on_ok(result, _entry=entry) -> None:
                    results.append({
                        "repair_id": _entry["repair_id"], "ok": True, "error": "",
                        "changed": int((result or {}).get("changed") or 0),
                        "indexes": list((result or {}).get("indexes") or []),
                        "skipped": int((result or {}).get("skipped") or 0),
                    })
                    target = live()
                    if target is not None:
                        target.mark_applied(_entry["repair_id"])
                    apply_next(rest)

                def on_fail(error: str, _detail: str, _entry=entry) -> None:
                    results.append({
                        "repair_id": _entry["repair_id"], "ok": False,
                        "error": str(error), "changed": 0,
                    })
                    apply_next(rest)

                window.runner.submit(
                    adapter.apply_consistency_repair, active_job,
                    entry["preview"], entry["selected"],
                    on_done=on_ok, on_error=on_fail,
                    label=i18n.tr("一致性回修"),
                )

            apply_next(selections)

        dialog.applyRequested.connect(run_applies)
        dialog.exec()
        dialog.deleteLater()

    window._run_with_busy(
        i18n.tr("一致性回修"),
        i18n.tr("正在读取一致性回修建议…"),
        load,
        active_job,
        on_done=opened,
        for_job=active_job,
    )
