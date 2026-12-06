"""Workbench entry point for #151's read-only identical-source preview.

Classification and protection checks live in :mod:`folith.propagation`; this
module owns only the menu action and the read-only preview dialog. Keeping the
logic here avoids growing ``views.py``.

Scope: read-only preview only (reports replaceable, already-correct, protected/
draft, and excluded/no-UID counts without modifying state or candidates).
Background batch adoption is split into a separate transaction PR.
"""
from __future__ import annotations

from PySide6.QtCore import QObject
from PySide6.QtWidgets import QMessageBox

from . import i18n

_PREVIEW_KEY = (
    "发现 {v0} 处可替换的相同原文段落：\n"
    "• 可替换：{v0} 处\n"
    "• 已是此译文：{v1} 处\n"
    "• 受保护/草稿跳过：{v2} 处\n"
    "• 已排除：{v3} 处\n"
    "当前仅提供只读预览，未修改任何段落或候选。"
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
        menu = view.segment_more_button.menu()
        if menu is None:
            return
        self.action = menu.addAction(i18n.tr("预览相同原文段"))
        self.action.setToolTip(
            i18n.tr("只读预览文中可替换的相同原文段落与保护情况（本单不含批量应用）"))
        self.action.triggered.connect(self._start)

    def _start(self) -> None:
        from folith import propagation
        from folith.qt import adapter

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
            QMessageBox.information(self.view, i18n.tr("预览相同原文段"),
                                    i18n.tr("当前段还没有译文。"))
            return
        preview = propagation.preview_job_source_propagation(
            self.view.job_id, str(pair.get("source") or ""), target,
            current_index=index)
        if not preview["rows"]:
            message = i18n.tr("没有可替换的相同原文段落。")
            no_uid = sum(1 for reason in (preview.get("excluded_reasons") or {}).values()
                         if reason == "no_uid")
            if no_uid:
                message += "\n" + i18n.tr("其中 {v0} 段缺少稳定标识，未列入更新。", v0=no_uid)
            QMessageBox.information(self.view, i18n.tr("预览相同原文段"), message)
            return
        QMessageBox.information(
            self.view, i18n.tr("预览相同原文段"), _preview_text(preview))


def install(view) -> None:
    view.propagation_controller = PropagationController(view)
    view.propagation_action = view.propagation_controller.action
