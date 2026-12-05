"""Workbench entry point for #151's identical-source propagation.

All classification and candidate work lives in :mod:`folith.propagation`; this
module only wires the existing segment-actions menu to a preview/confirm dialog.
Keeping it here is deliberate: ``views.py`` must not grow for this feature.
"""
from __future__ import annotations

from PySide6.QtWidgets import QMessageBox

from . import i18n


def _preview_text(preview: dict) -> str:
    return i18n.tr(
        "发现 {v0} 处相同原文段落可更新：\n"
        "• 可替换：{v1} 处\n"
        "• 已是此译文：{v2} 处\n"
        "• 受保护跳过：{v3} 处\n"
        "是否确认应用？",
        v0=preview.get("source_occurrences", 0),
        v1=len(preview.get("rows") or []),
        v2=len(preview.get("already_correct") or []),
        v3=len(preview.get("protected") or []),
    )


def _apply(view) -> None:
    from folith import propagation

    if view._current_index < 0:
        return
    view.flush_draft()
    state = view._state or {}
    pairs = state.get("pairs") or []
    if not (0 <= view._current_index < len(pairs)):
        return
    pair = pairs[view._current_index]
    target = view.target_edit.toPlainText()
    if not str(target or "").strip():
        QMessageBox.information(view, i18n.tr("应用到相同原文段"),
                                i18n.tr("当前段还没有译文。"))
        return
    preview = propagation.preview_source_propagation(
        str(pair.get("source") or ""), target, pairs,
        current_index=view._current_index)
    if not preview["rows"]:
        QMessageBox.information(
            view, i18n.tr("应用到相同原文段"),
            i18n.tr("没有可替换的相同原文段落。"))
        return
    answer = QMessageBox.question(
        view, i18n.tr("应用到相同原文段"), _preview_text(preview),
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        QMessageBox.StandardButton.No)
    if answer != QMessageBox.StandardButton.Yes:
        return
    result = propagation.apply_source_propagation(
        view.job_id, str(pair.get("source") or ""), target,
        current_index=view._current_index)
    from folith.qt import adapter

    new_state = adapter.load_state(view.job_id)
    view.apply(view.job_id, new_state, adapter.segment_rows(view.job_id, new_state),
               getattr(view, "_last_runtime", {}), getattr(view, "_snapshots", []))
    if result.get("changed"):
        view.set_task_notice(
            i18n.tr("已应用到 {v0} 个相同原文段落。", v0=result["changed"]))


def install(view) -> None:
    """Add the propagation command to the existing segment-actions menu."""
    menu = view.segment_more_button.menu()
    if menu is None:
        return
    action = menu.addAction(i18n.tr("应用到相同原文段"))
    action.setToolTip(i18n.tr("把当前译文应用到文中所有相同原文段落（复用候选事务与保护）"))
    action.triggered.connect(lambda _checked=False: _apply(view))
    view.propagation_action = action
