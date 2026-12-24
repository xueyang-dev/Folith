"""Localized wrappers for Qt's simple input dialogs."""
from __future__ import annotations

from PySide6.QtWidgets import QDialog, QInputDialog

from . import i18n


def localize_buttons(dialog: QInputDialog) -> QInputDialog:
    """Match the dialog's confirm/cancel buttons to the active UI language."""
    dialog.setOkButtonText(i18n.tr('确定'))
    dialog.setCancelButtonText(i18n.tr('取消'))
    return dialog


def get_text(parent, title: str, label: str, *, text: str = "") -> tuple[str, bool]:
    dialog = QInputDialog(parent)
    dialog.setWindowTitle(title)
    dialog.setLabelText(label)
    dialog.setInputMode(QInputDialog.InputMode.TextInput)
    dialog.setTextValue(str(text or ""))
    localize_buttons(dialog)
    accepted = dialog.exec() == QDialog.DialogCode.Accepted
    value = dialog.textValue()
    dialog.deleteLater()
    return value, bool(accepted)


def get_int(parent, title: str, label: str, value: int,
            minimum: int, maximum: int) -> tuple[int, bool]:
    dialog = QInputDialog(parent)
    dialog.setWindowTitle(title)
    dialog.setLabelText(label)
    dialog.setInputMode(QInputDialog.InputMode.IntInput)
    dialog.setIntRange(int(minimum), int(maximum))
    dialog.setIntValue(int(value))
    localize_buttons(dialog)
    accepted = dialog.exec() == QDialog.DialogCode.Accepted
    value = dialog.intValue()
    dialog.deleteLater()
    return value, bool(accepted)
