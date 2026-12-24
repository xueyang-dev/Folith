"""Settings panel for the macOS terminal command (``folith`` in /usr/local/bin)."""
from __future__ import annotations

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import (
    QApplication, QHBoxLayout, QLabel, QLineEdit, QPushButton, QSizePolicy, QVBoxLayout, QWidget,
)

from folith.desktop import terminal_command

from . import components, i18n, style as style_module
from . import theme as theme_module


class TerminalCommandPanel(QWidget):
    """One settings group: install/remove the terminal command, never elevate.

    All writes go through :mod:`folith.desktop.terminal_command` with an
    injectable ``link_dir``; the tests pass a temporary directory instead of
    touching the real ``/usr/local/bin``.
    """

    def __init__(self, parent: QWidget | None = None, *, link_dir=None, link_name=None,
                 app_path=None, executable=None, home=None, platform=None) -> None:
        super().__init__(parent)
        self._link_dir = link_dir
        self._link_name = link_name
        self._app_path = app_path
        self._executable = executable
        self._home = home
        self._platform = platform
        self._status: dict = {}
        self._feedback: tuple[str, str, str] | None = None

        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(theme_module.SPACE["sm"])

        self.group = components.FormGroup()
        self.install_button = QPushButton(i18n.tr('安装终端命令'))
        self.install_button.setAccessibleName(i18n.tr('安装终端命令'))
        style_module.set_button(self.install_button, "secondary", small=True)
        self.install_button.clicked.connect(self.install)
        self.remove_button = QPushButton(i18n.tr('移除'))
        self.remove_button.setAccessibleName(i18n.tr('移除终端命令'))
        style_module.set_button(self.remove_button, "secondary", small=True)
        self.remove_button.clicked.connect(self.remove)

        actions = QWidget()
        row = QHBoxLayout(actions)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(theme_module.SPACE["sm"])
        row.addWidget(self.install_button)
        row.addWidget(self.remove_button)

        shown_dir = str(link_dir if link_dir is not None else terminal_command.MACOS_LINK_DIR)
        self.row = components.FormRow(
            i18n.tr('终端命令'), actions,
            hint=i18n.tr(
                '在 {v0} 里建立指向 Folith.app 的 folith 命令；不会改动你的终端配置。',
                v0=shown_dir))
        self.group.add_row(self.row)

        self.status_label = QLabel("")
        self.status_label.setWordWrap(True)
        self.status_label.setObjectName("hint")
        self.status_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.group.add_row(self.status_label, line=False)

        self.command_row = QWidget()
        command_layout = QHBoxLayout(self.command_row)
        command_layout.setContentsMargins(0, 0, 0, 0)
        command_layout.setSpacing(theme_module.SPACE["sm"])
        self.manual_command = QLineEdit()
        self.manual_command.setReadOnly(True)
        self.manual_command.setObjectName("monoValue")
        self.manual_command.setAccessibleName(i18n.tr('手动执行的命令'))
        self.manual_command.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.copy_button = QPushButton(i18n.tr('复制命令'))
        self.copy_button.setAccessibleName(i18n.tr('复制命令'))
        style_module.set_button(self.copy_button, "secondary", small=True)
        self.copy_button.setIconSize(QSize(14, 14))
        self.copy_button.clicked.connect(self.copy_command)
        command_layout.addWidget(self.manual_command, 1)
        command_layout.addWidget(self.copy_button, 0)
        self.group.add_row(self.command_row, line=False)
        column.addWidget(self.group)

        self.refresh()

    # -- state / rendering ---------------------------------------------------
    def _status_kwargs(self) -> dict:
        return {
            "link_dir": self._link_dir,
            "link_name": self._link_name or terminal_command.MACOS_COMMAND_NAME,
            "app_path": self._app_path,
            "executable": self._executable,
            "home": self._home,
            "platform": self._platform,
        }

    def refresh(self) -> None:
        self._feedback = None
        self._status = terminal_command.macos_terminal_command_status(**self._status_kwargs())
        self._render()

    def _state_text(self, state: str) -> tuple[str, str]:
        link_path = str(self._status.get("link_path") or "")
        link_dir = str(self._status.get("link_dir") or "")
        if state == "installed":
            if self._status.get("points_to_current_app"):
                return i18n.tr('已安装：{v0} 指向当前 Folith 应用。', v0=link_path), "ok"
            existing = str(self._status.get("existing_target") or "")
            return i18n.tr(
                '已安装，但指向另一份 Folith 应用：{v0}。点「安装终端命令」可改为当前应用。',
                v0=existing), "muted"
        if state == "conflict":
            return i18n.tr('{v0} 已存在，且不是指向 Folith 的链接；没有覆盖。',
                           v0=link_path), "danger"
        if state == "move_to_applications":
            return i18n.tr(
                'Folith 正在临时位置运行。请先把 Folith.app 拖进「应用程序」文件夹，再安装终端命令。'), "muted"
        if state == "unavailable":
            if self._status.get("reason") == "platform":
                return i18n.tr('终端命令只适用于 macOS。'), "muted"
            return i18n.tr('终端命令只能在打包后的 Folith.app 里安装。'), "muted"
        if not self._status.get("writable"):
            return i18n.tr(
                '尚未安装。没有写入 {v0} 的权限；Folith 不会自行获取管理员权限，请复制下面的命令自行执行。',
                v0=link_dir), "muted"
        return i18n.tr('尚未安装。点「安装终端命令」会在 {v0} 建立链接。',
                       v0=link_path), "muted"

    def _render(self) -> None:
        state = str(self._status.get("state") or "unavailable")
        text, tone = self._state_text(state)
        manual = ""
        if self._feedback is not None:
            text, tone, manual = self._feedback
        elif not self._status.get("writable"):
            if state == "installed":
                if self._status.get("points_to_current_app"):
                    manual = str(self._status.get("manual_remove_command") or "")
                else:
                    manual = str(self._status.get("manual_install_command") or "")
            elif state == "not_installed":
                manual = str(self._status.get("manual_install_command") or "")
        self._set_status(text, tone)
        self.manual_command.setText(manual)
        self.manual_command.setToolTip(manual)
        self.command_row.setVisible(bool(manual))
        self.install_button.setEnabled(self._install_enabled(state))
        self.remove_button.setEnabled(self._remove_enabled(state))

    def _install_enabled(self, state: str) -> bool:
        if state in ("unavailable", "move_to_applications"):
            return False
        if state == "installed":
            return not bool(self._status.get("points_to_current_app"))
        return True

    def _remove_enabled(self, state: str) -> bool:
        if state == "installed":
            return True
        if state == "conflict":
            return False
        if state == "move_to_applications":
            return bool(self._status.get("is_folith_link"))
        return False

    def _set_status(self, text: str, tone: str = "muted") -> None:
        self.status_label.setText(text)
        self.status_label.setObjectName({"ok": "statusOk", "danger": "statusError"}.get(tone, "hint"))
        self.status_label.setVisible(bool(str(text).strip()))
        style_module.repolish(self.status_label)

    # -- actions -------------------------------------------------------------
    def install(self) -> dict:
        result = terminal_command.install_macos_terminal_command(**self._status_kwargs())
        self._status = terminal_command.macos_terminal_command_status(**self._status_kwargs())
        self._feedback = self._install_feedback(result)
        self._render()
        return result

    def remove(self) -> dict:
        result = terminal_command.uninstall_macos_terminal_command(**self._status_kwargs())
        self._status = terminal_command.macos_terminal_command_status(**self._status_kwargs())
        self._feedback = self._remove_feedback(result)
        self._render()
        return result

    def _install_feedback(self, result: dict) -> tuple[str, str, str]:
        link_path = str(result.get("link_path") or "")
        link_dir = str(result.get("link_dir") or "")
        action = str(result.get("action") or "")
        if result.get("ok"):
            if action == "unchanged":
                return i18n.tr('终端命令已经指向当前 Folith 应用：{v0}。', v0=link_path), "ok", ""
            if action == "updated":
                return i18n.tr('已更新终端命令：{v0} 现在指向当前 Folith 应用。', v0=link_path), "ok", ""
            return i18n.tr('已安装终端命令：{v0}。新开的终端窗口里可以用 folith。', v0=link_path), "ok", ""
        manual = str(result.get("manual_command") or "")
        if action == "permission_required":
            return i18n.tr(
                '没有写入 {v0} 的权限；Folith 不会自行获取管理员权限，请复制下面的命令自行执行。',
                v0=link_dir), "muted", manual
        if action == "conflict":
            return i18n.tr('没有覆盖 {v0}：它已存在，且不是指向 Folith 的链接。',
                           v0=link_path), "danger", ""
        if action == "move_to_applications":
            return i18n.tr(
                'Folith 正在临时位置运行。请先把 Folith.app 拖进「应用程序」文件夹，再安装终端命令。'), "muted", ""
        if action == "unavailable":
            return i18n.tr('终端命令只能在打包后的 Folith.app 里安装。'), "muted", ""
        return i18n.tr('无法更新 {v0}：{v1}', v0=link_path,
                       v1=str(result.get("message") or action)), "danger", ""

    def _remove_feedback(self, result: dict) -> tuple[str, str, str]:
        link_path = str(result.get("link_path") or "")
        link_dir = str(result.get("link_dir") or "")
        action = str(result.get("action") or "")
        if result.get("ok"):
            if action == "absent":
                return i18n.tr('没有需要移除的链接：{v0}。', v0=link_path), "muted", ""
            return i18n.tr('已移除终端命令：{v0}。', v0=link_path), "ok", ""
        manual = str(result.get("manual_command") or "")
        if action == "permission_required":
            return i18n.tr(
                '没有写入 {v0} 的权限；Folith 不会自行获取管理员权限，请复制下面的命令自行执行。',
                v0=link_dir), "muted", manual
        if action == "conflict":
            return i18n.tr('没有移除 {v0}：它不是指向 Folith 的链接。', v0=link_path), "danger", ""
        if action == "unavailable":
            return i18n.tr('终端命令只适用于 macOS。'), "muted", ""
        return i18n.tr('无法移除 {v0}：{v1}', v0=link_path,
                       v1=str(result.get("message") or action)), "danger", ""

    def copy_command(self) -> None:
        text = self.manual_command.text()
        if text:
            QApplication.clipboard().setText(text)
