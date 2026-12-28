"""Main-window actions kept out of ``window.py``: terminology replacement and connection repair."""
from __future__ import annotations

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QDialog

from . import adapter, dialogs, i18n


class _WindowActionsMixin:
    def preview_terminology_replacement(self, entry_id: str, old: str, indexes) -> None:
        job_id = self._current_job_id
        if not job_id:
            return
        if self.workbench.has_unsaved_editor_text() or self.edits_pending():
            self._failure(i18n.tr('无法替换术语'), i18n.tr('请先保存或放弃正在编辑的译文。'))
            return

        def ready(preview):
            # Let the preview operation finish before starting another operation.
            QTimer.singleShot(0, self,
                              lambda: self._confirm_terminology_replacement(job_id, preview))

        self._run_with_busy(i18n.tr('术语替换预览'), i18n.tr('正在计算替换预览…'),
                            adapter.preview_terminology_replacement, job_id, entry_id, old,
                            indexes, on_done=ready)

    def _confirm_terminology_replacement(self, job_id: str, preview: dict) -> None:
        if job_id != self._current_job_id:
            return
        parent = self.workbench.terms_panel.window()
        dialog = dialogs.TerminologyReplacementPreview(preview, parent)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        if self.workbench.has_unsaved_editor_text() or self.edits_pending():
            self._failure(i18n.tr('无法替换术语'), i18n.tr('请先保存或放弃正在编辑的译文。'))
            return
        self.toast.dismiss_actions()
        self._run_with_busy(i18n.tr('术语替换'), i18n.tr('正在应用术语替换…'),
                            adapter.apply_terminology_replacement, job_id, preview,
                            on_done=lambda count: self._terminology_replaced(job_id, count))

    def _terminology_replaced(self, job_id, count):
        def undo():
            if self._current_job_id == job_id and self.stack.currentWidget() is self.workbench:
                self.undo_terminology_replacement()

        self._notice(i18n.tr('已替换 {v0} 段中的术语', v0=count), job_id=job_id,
                     tone="success", action=i18n.tr("撤销") if count else "", on_action=undo)

    def undo_terminology_replacement(self) -> None:
        job_id = self._current_job_id
        if not job_id:
            return
        if self.workbench.has_unsaved_editor_text() or self.edits_pending():
            self._failure(i18n.tr('无法撤销术语替换'), i18n.tr('请先保存或放弃正在编辑的译文。'))
            return
        self.toast.dismiss_actions()
        self._run_with_busy(i18n.tr('撤销术语替换'), i18n.tr('正在撤销术语替换…'),
                            adapter.undo_terminology_replacement, job_id,
                            on_done=lambda count: self._notice(
                                i18n.tr('已恢复 {v0} 段；审校状态需要重新确认。', v0=count), job_id=job_id))

    def _repair_setup_connection(self) -> None:
        self.open_settings("models")
        library = self._settings_window.connection_library
        if library.editor.isVisible():
            library.editor.raise_()
            return
        role, field, reason = self.config.connection_issue()
        if not role:
            return
        key = library.dialog.config.connection_roles.get(role, "")
        if not any(p["id"] == key for p in library.profiles):
            key = ""
        library.open_editor(key, repair=(field, reason))
