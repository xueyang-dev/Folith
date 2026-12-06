"""Workbench entry point for #151's identical-source propagation.

Classification and candidate work live in :mod:`folith.propagation`; this module
owns the menu action, preview, background transaction and progress feedback.
Keeping the logic here is deliberate: ``views.py`` must not grow for this feature.

Scope: preview → confirm → background adoption only. A batch cannot be undone as
a whole; the normal single-segment restore remains available.
"""
from __future__ import annotations

from PySide6.QtCore import QObject, Qt
from PySide6.QtWidgets import QMessageBox, QProgressDialog

from . import i18n

_PREVIEW_KEY = (
    "发现 {v0} 处可替换的相同原文段落：\n"
    "• 将更新：{v0} 处\n"
    "• 已是此译文：{v1} 处\n"
    "• 受保护/草稿跳过：{v2} 处\n"
    "• 已排除：{v3} 处\n"
    "本批无法整批撤销；需要回退请用单段「恢复原译」。\n"
    "是否确认应用？"
)


def _preview_text(preview: dict) -> str:
    text = i18n.tr(
        _PREVIEW_KEY,
        v0=len(preview.get("rows") or []),
        v1=len(preview.get("already_correct") or []),
        v2=len(preview.get("protected") or []),
        v3=len(preview.get("excluded") or []),
    )
    no_uid = sum(1 for reason in (preview.get("excluded_reasons") or {}).values()
                 if reason == "no_uid")
    if no_uid:
        text += "\n" + i18n.tr("其中 {v0} 段缺少稳定标识，未列入更新。", v0=no_uid)
    return text


class PropagationController(QObject):
    def __init__(self, view) -> None:
        super().__init__(view)
        self.view = view
        from .workers import TaskRunner

        self.runner = TaskRunner(self, max_threads=1)
        self._progress: QProgressDialog | None = None
        menu = view.segment_more_button.menu()
        if menu is None:
            return
        self.action = menu.addAction(i18n.tr("应用到相同原文段"))
        self.action.setToolTip(
            i18n.tr("把当前译文应用到文中所有相同原文段落（复用候选事务与保护）"))
        self.action.triggered.connect(self._start)

    def _start(self) -> None:
        from folith import propagation
        from folith.qt import adapter
        import core

        if self.view._current_index < 0:
            return
        self.view.flush_draft()
        state = adapter.load_state(self.view.job_id)
        pairs = state.get("pairs") or []
        index = self.view._current_index
        if not (0 <= index < len(pairs)):
            return
        pair = pairs[index]
        target = self.view.target_edit.toPlainText()
        if not str(target or "").strip():
            QMessageBox.information(self.view, i18n.tr("应用到相同原文段"),
                                    i18n.tr("当前段还没有译文。"))
            return
        drafts = core.load_translation_drafts(self.view.job_id) or {}
        draft_indexes = [
            i for i, pair in enumerate(pairs)
            if isinstance(pair, dict)
            and (str(pair.get("segment_uid") or "") in drafts
                 or str(i) in drafts)
        ]
        preview = propagation.preview_source_propagation(
            str(pair.get("source") or ""), target, pairs,
            current_index=index, draft_indexes=draft_indexes)
        if not preview["rows"]:
            message = i18n.tr("没有可替换的相同原文段落。")
            no_uid = sum(1 for reason in (preview.get("excluded_reasons") or {}).values()
                         if reason == "no_uid")
            if no_uid:
                message += "\n" + i18n.tr("其中 {v0} 段缺少稳定标识，未列入更新。", v0=no_uid)
            QMessageBox.information(self.view, i18n.tr("应用到相同原文段"), message)
            return
        answer = QMessageBox.question(
            self.view, i18n.tr("应用到相同原文段"), _preview_text(preview),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            return

        progress = QProgressDialog(
            i18n.tr("正在应用相同原文段…"), "", 0, 0, self.view)
        progress.setWindowTitle(i18n.tr("应用到相同原文段"))
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setCancelButton(None)
        progress.setMinimumDuration(0)
        progress.show()
        self._progress = progress

        source = str(pair.get("source") or "")
        job_id = self.view.job_id
        # Bind the confirmation to stable segment identities, not positions.
        confirmed_uids = [str(row["segment_uid"]) for row in preview["rows"]]

        def read():
            result = propagation.apply_source_propagation_exclusive(
                job_id, source, target, current_index=index,
                confirmed_uids=confirmed_uids)
            fresh = adapter.load_state(job_id)
            return result, fresh, adapter.segment_rows(job_id, fresh)

        def finish(result=None, error=None):
            self._close_progress()
            if error:
                message = str(error[0]) if isinstance(error, tuple) and error else str(error)
                QMessageBox.information(
                    self.view, i18n.tr("应用到相同原文段"),
                    message or i18n.tr("任务正忙，未修改任何段落。"))
                return
            if not result:
                QMessageBox.warning(
                    self.view, i18n.tr("应用到相同原文段"),
                    i18n.tr("应用失败，未修改任何段落。"))
                return
            payload, fresh, rows = result
            self.view.apply(job_id, fresh, rows,
                            getattr(self.view, "_last_runtime", {}),
                            getattr(self.view, "_snapshots", []))
            if payload.get("changed"):
                self.view.set_task_notice(
                    i18n.tr("已应用到 {v0} 个相同原文段落。", v0=payload["changed"]))
            if payload.get("skipped"):
                QMessageBox.information(
                    self.view, i18n.tr("应用到相同原文段"),
                    i18n.tr("已跳过 {v0} 个确认后发生变化的段落。",
                            v0=len(payload["skipped"])))

        self.runner.submit(
            read, on_done=finish, on_error=finish,
            label="propagation")

    def _close_progress(self) -> None:
        if self._progress is not None:
            self._progress.close()
            self._progress.deleteLater()
            self._progress = None


def install(view) -> None:
    view.propagation_controller = PropagationController(view)
    view.propagation_action = view.propagation_controller.action
