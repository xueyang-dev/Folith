"""Non-blocking hint when translator and reviewer share a model family (#473).

The hint is a courtesy: it never blocks a run, never edits a selection and never
changes a default.  Both the settings page and the preparation page embed this
one widget so the wording, tone and hiding rules cannot drift between them.
"""
from __future__ import annotations

from PySide6.QtWidgets import QWidget

from . import i18n
from .components import StatusLabel
from .. import model_family as _model_family


class ReviewFamilyHint(StatusLabel):
    """Warning-toned, dotless sentence shown only when the families match."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("", "attention", parent, wrap=True)
        self.dot.hide()
        self.setVisible(False)
        self._key: tuple = ()

    def set_hint(self, hint: dict) -> None:
        """Re-render from a :func:`folith.model_family.review_family_hint` payload."""
        suggestion = (hint or {}).get("suggestion") or {}
        key = (
            bool((hint or {}).get("show")),
            str((hint or {}).get("family") or ""),
            str(suggestion.get("provider") or ""),
            str(suggestion.get("model") or ""),
            str(suggestion.get("label") or ""),
        )
        if key == self._key:
            return
        self._key = key
        if not key[0]:
            self.setVisible(False)
            self.setToolTip("")
            return
        family = (str((hint or {}).get("family_label") or "")
                  or _model_family.family_label(key[1]))
        if suggestion.get("model"):
            text = i18n.tr(
                '审校模型与翻译模型同属 {v0} 家族，同源模型互评可能放大偏差；'
                '建议改用 {v1}（{v2}）做审校。',
                v0=family,
                v1=str(suggestion.get("label") or suggestion.get("provider") or ""),
                v2=str(suggestion.get("model") or ""),
            )
        else:
            text = i18n.tr(
                '审校模型与翻译模型同属 {v0} 家族，同源模型互评可能放大偏差；'
                '当前已配置的模型里没有其他家族可选，可先添加一个不同家族的连接。',
                v0=family)
        self.set_status(text, "attention")
        self.setToolTip(i18n.tr('这只是提醒：不阻断当前设置，也不会自动修改默认模型。'))
        self.setVisible(True)

    def clear(self) -> None:
        self._key = ()
        self.setText("")
        self.setToolTip("")
        self.setVisible(False)


__all__ = ["ReviewFamilyHint"]
