"""Workbench entry point for #151's identical-source preview and adoption.

Classification lives in :mod:`folith.propagation`; the single-transaction
adoption lives in :mod:`folith.propagation_adopt`.  This module owns only the
menu actions, the confirmation preview, the background task and its busy
handling.  Keeping the logic here avoids growing ``views.py``.

Scope: the apply action feeds the existing preview → confirm → background
adoption transaction (execution lock, fresh draft re-check, atomic state
write).  It does not add a second write-back path or a whole-batch undo
surface; #784 deliberately scoped batch undo out.
"""
from __future__ import annotations

from PySide6.QtCore import QObject, Qt
from PySide6.QtWidgets import QMessageBox, QProgressDialog

from . import components
from . import i18n, platform_ui

_PREVIEW_KEY = (
    "发现 {v0} 处可替换的相同原文段落：\n"
    "• 可替换：{v0} 处\n"
    "• 已是此译文：{v1} 处\n"
    "• 受保护/草稿跳过：{v2} 处\n"
    "• 已排除：{v3} 处\n"
    "当前仅提供只读预览，未修改任何段落或候选。"
)

_APPLY_PREVIEW_KEY = (
    "发现 {v0} 处可替换的相同原文段落：\n"
    "• 将更新：{v0} 处\n"
    "• 已是此译文：{v1} 处\n"
    "• 受保护/草稿跳过：{v2} 处\n"
    "• 已排除：{v3} 处\n"
    "是否确认应用？"
)

_TITLE = "应用到相同原文段"
_BUSY_TITLE = "正在应用"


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


def _no_uid_text(preview: dict) -> str:
    no_uid = sum(1 for reason in (preview.get("excluded_reasons") or {}).values()
                 if reason == "no_uid")
    return ("\n" + i18n.tr("其中 {v0} 段缺少稳定标识，未列入更新。", v0=no_uid)
            if no_uid else "")


def _apply_preview_text(preview: dict) -> str:
    return i18n.tr(
        _APPLY_PREVIEW_KEY,
        v0=len(preview.get("rows") or []),
        v1=len(preview.get("already_correct") or []),
        v2=len(preview.get("protected") or []),
        v3=len(preview.get("excluded") or []),
    ) + _no_uid_text(preview)


def _confirm_apply(view, preview: dict) -> bool:
    """Ask before writing; the default is the safe choice (cancel)."""
    box = QMessageBox(view)
    box.setWindowTitle(i18n.tr(_TITLE))
    box.setIcon(QMessageBox.Icon.Question)
    box.setText(_apply_preview_text(preview))
    apply_button = box.addButton(
        i18n.tr("应用"), QMessageBox.ButtonRole.AcceptRole)
    cancel_button = box.addButton(
        i18n.tr("取消"), QMessageBox.ButtonRole.RejectRole)
    # Safe default: Enter/Escape must not rewrite a batch of segments.
    box.setDefaultButton(cancel_button)
    box.setEscapeButton(cancel_button)
    box.exec()
    return box.clickedButton() is apply_button


def _skip_reason_is_manual(reason: str) -> bool:
    return str(reason or "") in {"draft_added", "protected"}


class PropagationController(QObject):
    def __init__(self, view) -> None:
        super().__init__(view)
        self.view = view
        from .workers import TaskRunner

        self.runner = TaskRunner(self, max_threads=1)
        self._progress: QProgressDialog | None = None
        self._progress_dismissed = False
        self._shortcut_guard = None
        menu = view.segment_more_button.menu()
        if menu is None:
            return
        self.action = menu.addAction(i18n.tr(_TITLE))
        self.action.setToolTip(
            i18n.tr("把当前译文应用到文中所有相同原文段落（复用候选事务与保护）"))
        self._bind_shortcut()
        self.action.triggered.connect(self._start)
        self.preview_action = menu.addAction(i18n.tr("预览相同原文段"))
        self.preview_action.setToolTip(
            i18n.tr("只读预览文中可替换的相同原文段落与保护情况"))
        self.preview_action.triggered.connect(self._preview)

    def _bind_shortcut(self) -> None:
        sequence = platform_ui.shortcut("propagation_apply")
        if sequence.isEmpty():
            return
        self.action.setShortcut(sequence)
        self.action.setShortcutContext(
            Qt.ShortcutContext.WidgetWithChildrenShortcut)
        hint = components.KeyHint.html("propagation_apply")
        if hint:
            self.action.setToolTip(
                self.action.toolTip() + " · " + i18n.tr("快捷键") + " " + hint)
        editor = getattr(self.view, "target_edit", None)
        if editor is None:
            return
        editor.addAction(self.action)
        self._shortcut_guard = platform_ui.install_shortcut_guard(
            editor, self.action)

    def _job_busy(self) -> bool:
        """Read-only probe of the task's execution lock.

        ``core._worker_lock_held`` opens the lock file only when it already
        exists, so a busy hint on a task that never ran a worker leaves no
        ``.worker.lock`` behind.
        """
        from folith.qt import adapter

        try:
            return bool(adapter.core._worker_lock_held(self.view.job_id))
        except Exception:  # noqa: BLE001 - a probe must not block the action
            return False

    def _current_source_target(self):
        from folith.qt import adapter

        if self.view._current_index < 0:
            return None
        # Pure read: adapter.load_state() also runs source-update recovery, which
        # a preview (and a pre-confirm check) must never trigger (CX-124).
        state = adapter.core.load_job_state(self.view.job_id) or {}
        pairs = state.get("pairs") or []
        index = self.view._current_index
        if not (0 <= index < len(pairs)) or not isinstance(pairs[index], dict):
            return None
        pair = pairs[index]
        return index, str(pair.get("source") or ""), self.view.target_edit.toPlainText()

    def _preview(self) -> None:
        from folith import propagation

        current = self._current_source_target()
        if current is None:
            return
        index, source, target = current
        if not str(target or "").strip():
            QMessageBox.information(self.view, i18n.tr("预览相同原文段"),
                                    i18n.tr("当前段还没有译文。"))
            return
        preview = propagation.preview_job_source_propagation(
            self.view.job_id, source, target, current_index=index)
        if not preview["rows"]:
            QMessageBox.information(
                self.view, i18n.tr("预览相同原文段"),
                i18n.tr("没有可替换的相同原文段落。") + _no_uid_text(preview))
            return
        QMessageBox.information(
            self.view, i18n.tr("预览相同原文段"), _preview_text(preview))

    def _start(self) -> None:
        from folith import propagation

        if self.view._current_index < 0:
            return
        job_id = self.view.job_id
        # Busy hints must never write text, drafts, state or candidates.
        if self.runner.busy:
            QMessageBox.information(self.view, i18n.tr(_BUSY_TITLE),
                                    i18n.tr("正在应用，请稍候…"))
            return
        if self._job_busy():
            QMessageBox.information(
                self.view, i18n.tr(_TITLE),
                i18n.tr("任务正在后台处理，请等待完成后重试。"))
            return
        current = self._current_source_target()
        if current is None:
            return
        index, source, target = current
        if not str(target or "").strip():
            QMessageBox.information(self.view, i18n.tr(_TITLE),
                                    i18n.tr("当前段还没有译文。"))
            return
        preview = propagation.preview_job_source_propagation(
            self.view.job_id, source, target, current_index=index)
        if not preview["rows"]:
            QMessageBox.information(
                self.view, i18n.tr(_TITLE),
                i18n.tr("没有可替换的相同原文段落。") + _no_uid_text(preview))
            return
        if not _confirm_apply(self.view, preview):
            return

        uids = [str(row.get("segment_uid") or "")
                for row in preview["rows"]
                if str(row.get("segment_uid") or "")]
        if not uids:
            return
        progress = QProgressDialog(
            i18n.tr("正在应用相同原文段…"), "", 0, 0, self.view)
        progress.setWindowTitle(i18n.tr(_TITLE))
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setCancelButton(None)
        progress.setMinimumDuration(0)
        progress.canceled.connect(self._progress_dismissed_by_user)
        progress.finished.connect(self._progress_dismissed_by_user)
        self._progress_dismissed = False
        progress.show()
        self._progress = progress

        def work():
            from folith import propagation_adopt
            from folith.qt import adapter

            result = propagation_adopt.adopt_identical_source_exclusive(
                job_id, source, target,
                current_index=index, confirmed_uids=uids)
            fresh = adapter.load_state(job_id) or {}
            return result, fresh, adapter.segment_rows(job_id, fresh)

        def done(result):
            self._finish(job_id, result)

        def failed(message, _detail):
            self._finish(job_id, None, message)

        self.runner.submit(
            work, on_done=done, on_error=failed, label="propagation_adopt")

    def _progress_dismissed_by_user(self, *_args) -> None:
        """Closing the progress window ignores the result, not the transaction.

        The background transaction still completes and saves; the workbench
        simply stops waiting and will show the new text when the task is
        reopened.  This keeps the dialog closeable on every platform without a
        fake cancel path.
        """
        self._progress_dismissed = True

    def _close_progress(self) -> None:
        progress = self._progress
        self._progress = None
        if progress is None:
            return
        for signal in (progress.canceled, progress.finished):
            try:
                signal.disconnect(self._progress_dismissed_by_user)
            except (RuntimeError, TypeError):
                pass
        progress.close()
        progress.deleteLater()

    def _finish(self, job_id: str, result=None, error_message: str = "") -> None:
        dismissed = self._progress_dismissed
        self._close_progress()
        # A background result belongs to the task it was started for.  If the
        # user switched tasks, discard the UI update: the transaction already
        # saved the old task, and the new task must never receive old rows.
        if self.view.job_id != job_id or dismissed:
            return
        if error_message or not result:
            if "后台处理" in str(error_message or ""):
                QMessageBox.information(
                    self.view, i18n.tr(_TITLE),
                    i18n.tr("任务正在后台处理，请等待完成后重试。"))
                return
            QMessageBox.warning(self.view, i18n.tr(_TITLE),
                                i18n.tr("应用失败，未修改任何段落。"))
            return
        payload, fresh, rows = result
        self.view.apply(
            job_id, fresh, rows,
            getattr(self.view, "_last_runtime", {}),
            getattr(self.view, "_snapshots", []))
        changed = int(payload.get("changed") or 0)
        skipped = payload.get("skipped") or []
        manual = [item for item in skipped
                  if _skip_reason_is_manual(item.get("reason"))]
        if changed:
            message = i18n.tr("已应用到 {v0} 个相同原文段落。", v0=changed)
            if manual:
                message += " " + i18n.tr(
                    "有 {v0} 个段落因已人工修改或受保护而跳过。", v0=len(manual))
            self.view.set_task_notice(message)
            return
        message = i18n.tr("没有可替换的相同原文段落。")
        if manual:
            message += " " + i18n.tr(
                "有 {v0} 个段落因已人工修改或受保护而跳过。", v0=len(manual))
        QMessageBox.information(self.view, i18n.tr(_TITLE), message)


def install(view) -> None:
    view.propagation_controller = PropagationController(view)
    # Keep the pre-existing attribute pointing at the read-only preview; the
    # apply entry is a separate action so #784's read-only contract (and its
    # tests) stay intact.
    view.propagation_action = view.propagation_controller.preview_action
    view.propagation_apply_action = view.propagation_controller.action
