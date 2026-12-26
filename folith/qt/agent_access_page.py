"""Settings for terminal commands (CLI) and AI agent access (MCP).

The page writes through :mod:`folith.mcp.access` (the same ``mcp_access.json`` the
server checks on every call) and reads history through :func:`folith.mcp.call_log.read_calls`.
Toggling the master switch takes effect immediately without a confirmation dialog; with the
switch on, project checkboxes, suggestions and the export folder are written at once too.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QApplication, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QScrollArea, QSizePolicy, QToolButton, QVBoxLayout, QWidget,
)

from folith.desktop.agent_access import (
    config_payload, config_text, is_transient_location as _is_transient_location,
    program_invocation,
)

from . import bootstrap, components, i18n, icons, platform_ui, style as style_module
from . import theme as theme_module
from .flow_layout import FlowRow
from .terminal_command_page import TerminalCommandPanel

__all__ = [
    "AgentAccessPage",
    "config_payload",
    "config_text",
    "program_invocation",
]

_CLIENTS: tuple[tuple[str, str], ...] = (
    ("claude", "Claude Desktop"),
    ("cursor", "Cursor"),
    ("cherry", "Cherry Studio"),
)

_TOOL_LABELS: dict[str, str] = {
    "list_projects": "查看项目",
    "list_tasks": "查看任务",
    "get_task_status": "查看任务状态",
    "get_segments": "读取段落",
    "get_findings": "读取问题",
    "lookup_terms": "查术语",
    "search_memory": "查翻译记忆",
    "get_style_guide": "查看风格指南",
    "export_review_copy": "导出审阅稿",
    "submit_suggestions": "提交修改建议",
}


def _format_time(stamp: Any, *, now: Optional[datetime] = None) -> str:
    raw = str(stamp or "").strip()
    if not raw:
        return "—"
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return raw[:64]
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=datetime.now().astimezone().tzinfo)
    local = parsed.astimezone()
    current = (now.astimezone() if now is not None and now.tzinfo is not None
               else (now if now is not None else datetime.now().astimezone()))
    today = current.date()
    if local.date() == today:
        return i18n.tr('今天 {v0}', v0=local.strftime("%H:%M"))
    if local.date() == today - timedelta(days=1):
        return i18n.tr('昨天 {v0}', v0=local.strftime("%H:%M"))
    return local.strftime("%Y-%m-%d %H:%M")


def _tool_label(tool: Any) -> str:
    key = str(tool or "")
    label = _TOOL_LABELS.get(key)
    return i18n.tr(label) if label else key


def _result_text(row: Mapping[str, Any]) -> str:
    code = str(row.get("result_code") or "")
    if code == "ok":
        try:
            count = max(0, int(row.get("count") or 0))
        except (TypeError, ValueError):
            count = 0
        tool = str(row.get("tool") or "")
        if tool == "get_segments":
            return i18n.tr_n('{v0} 段', count, v0=count)
        if tool == "list_projects":
            return i18n.tr_n('{v0} 个项目', count, v0=count)
        if tool == "list_tasks":
            return i18n.tr_n('{v0} 个任务', count, v0=count)
        if tool == "export_review_copy":
            return i18n.tr('{v0} 个文件', v0=count)
        return i18n.tr_n('{v0} 条结果', count, v0=count)
    if code == "error":
        return i18n.tr('出错')
    return i18n.tr('已拒绝')


def _result_denied(row: Mapping[str, Any]) -> bool:
    return str(row.get("result_code") or "") not in {"ok", "error"}


class _ProjectChoice(QWidget):
    """One project row: checkbox + task count."""

    def __init__(self, project_id: str, name: str, job_count: int,
                 checked: bool, toggled: Callable[[str, bool], None],
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.project_id = str(project_id)
        self._toggled = toggled
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(theme_module.SPACE["sm"])
        self.checkbox = style_module.CheckBox(name)
        self.checkbox.setToolTip(name)
        self.checkbox.setAccessibleName(i18n.tr('允许 AI Agent 访问项目 {v0}', v0=name))
        self.checkbox.setChecked(bool(checked))
        self.checkbox.toggled.connect(self._on_toggled)
        count = max(0, int(job_count))
        self.meta = QLabel(i18n.tr_n('{v0} 个任务', count, v0=count))
        self.meta.setObjectName("rowHint")
        self.meta.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        row.addWidget(self.checkbox, 1)
        row.addWidget(self.meta, 0, Qt.AlignmentFlag.AlignVCenter)

    def _on_toggled(self, checked: bool) -> None:
        self._toggled(self.project_id, bool(checked))


class _AccessCard(style_module.Surface):
    """One independent integration, with its controls beside the heading."""

    def __init__(self, icon: str, name: str, protocol: str, description: str):
        super().__init__(elevation="flat")
        space = theme_module.SPACE
        self.body = QVBoxLayout(self)
        pad = space["lg"]
        self.body.setContentsMargins(pad, pad, pad, pad)
        self.body.setSpacing(space["md"])
        self.heading = QHBoxLayout()
        self.body.addLayout(self.heading)
        self.heading.setSpacing(space["sm"])
        self.heading.addWidget(components.IconBadge(icon, size=34, icon_size=20))
        title = components.RowLabel(name)
        title.setWordWrap(True)
        style_module.set_text_role(title, "card-title")
        self.heading.addWidget(title)
        self.heading.addWidget(style_module.Chip(protocol), 0, Qt.AlignmentFlag.AlignVCenter)
        self.heading.addStretch(1)
        summary = components.RowLabel(description)
        summary.setObjectName("rowValue")
        summary.setWordWrap(True)
        self.body.addWidget(summary)


class _CommandExample(QFrame):
    """Copy a usage example without running it or installing the CLI."""

    def __init__(self):
        super().__init__()
        self.setObjectName("cliCommand")
        self.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        row = QHBoxLayout(self)
        space = theme_module.SPACE
        row.setContentsMargins(space["md"], space["xs"], space["xs"], space["xs"])
        row.setSpacing(space["sm"])
        prompt = QLabel("$")
        prompt.setObjectName("prompt")
        row.addWidget(prompt)
        self.command = QLabel("folith --help")
        self.command.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        row.addWidget(self.command, 1)
        self.copy_button = QToolButton()
        self.copy_button.setAccessibleName(i18n.tr('复制命令'))
        self.copy_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.copy_button.setFixedSize(32, 32)
        self.copy_button.clicked.connect(self._copy)
        self._restore()
        row.addWidget(self.copy_button)

    def _copy(self) -> None:
        QApplication.clipboard().setText(self.command.text())
        self.copy_button.setIcon(icons.icon("check", 16, "text-on-accent"))
        self.copy_button.setToolTip(i18n.tr('已复制'))
        QTimer.singleShot(1500, self, self._restore)

    def _restore(self) -> None:
        self.copy_button.setIcon(icons.icon("copy", 16, "text-on-accent"))
        self.copy_button.setToolTip(i18n.tr('复制命令'))


class AgentAccessPage(QWidget):
    """Settings page for the CLI and AI agent access via MCP."""

    openGeneralRequested = Signal()

    def __init__(self, parent: QWidget | None = None, *, data_dir: Any = None,
                 platform: Optional[str] = None, frozen: Optional[bool] = None,
                 executable: Any = None, app_path: Any = None, home: Any = None) -> None:
        super().__init__(parent)
        self._data_dir = Path(str(data_dir)).expanduser() if data_dir is not None else None
        self._platform = platform
        self._frozen = frozen
        self._executable = executable
        self._app_path = app_path
        self._home = home
        self._loading = True
        self._config = None
        self._privacy = False
        self._selected: set[str] = set()
        self._projects: list[dict[str, Any]] = []
        self._project_order: list[str] = []
        self._project_names: dict[str, str] = {}
        self.project_checks: dict[str, style_module.CheckBox] = {}
        self._project_choices: dict[str, _ProjectChoice] = {}
        self._recent_rows: list[dict[str, Any]] = []
        self._recent_expanded = False
        self._save_warning = ""
        self._project_row_height = 30

        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(theme_module.SPACE["lg"])

        cli = _AccessCard("terminal", i18n.tr('终端命令'), "CLI",
                          i18n.tr('在终端或脚本中用 folith 批量翻译，无需开启 AI Agent 访问。'))
        column.addWidget(cli)
        self.command_example = _CommandExample()
        cli.body.addWidget(self.command_example)
        self.terminal_command_panel = None
        if platform_ui.is_macos():
            self.terminal_command_panel = TerminalCommandPanel()
            cli.body.addWidget(self.terminal_command_panel)

        self.privacy_banner = style_module.NoticeStrip("", tone="warn", parent=self)
        self.privacy_banner.set_text(i18n.tr('隐私模式开着，AI Agent 不能访问 Folith。'))
        self.privacy_action = self.privacy_banner.action_button()
        self.privacy_action.setText(i18n.tr('去「通用」关闭'))
        self.privacy_action.setVisible(True)
        self.privacy_action.clicked.connect(self.openGeneralRequested.emit)
        self.privacy_banner.setVisible(False)
        column.addWidget(self.privacy_banner)

        self.master_group = _AccessCard(
            "network", i18n.tr('AI Agent 访问'), "MCP",
            i18n.tr('允许 Claude Desktop、Cursor 等客户端读取你勾选的项目。'))
        column.addWidget(self.master_group)
        self.master_switch = components.Switch()
        self.master_switch.setObjectName("agentAccessMasterSwitch")
        self.master_switch.setAccessibleName(i18n.tr('允许 AI Agent 访问 Folith'))
        self.master_switch.toggled.connect(self._master_toggled)
        self.master_group.heading.addWidget(self.master_switch)
        disclosure = style_module.Surface(elevation="flat", fill="bg-surface-sunken")
        self.master_group.body.addWidget(disclosure)
        note = QHBoxLayout(disclosure)
        pad = theme_module.SPACE["md"]
        note.setContentsMargins(pad, pad, pad, pad)
        note.setSpacing(theme_module.SPACE["sm"])
        note.addWidget(icons.IconLabel("shield", 18, "text-secondary"), 0, Qt.AlignmentFlag.AlignTop)
        self.master_note = QLabel(i18n.tr(
            '客户端可能把原文和译文发送到自己的服务器。密钥、日志和未勾选的项目不会共享。'))
        self.master_note.setObjectName("rowHint")
        self.master_note.setWordWrap(True)
        note.addWidget(self.master_note, 1)

        self.content = QWidget()
        content_layout = QVBoxLayout(self.content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(theme_module.SPACE["xl"])
        self.master_group.body.addWidget(self.content)

        # -- projects -------------------------------------------------------
        self.projects_group = components.FormGroup()
        self.projects_count = style_module.Chip("", "brand")
        self.projects_count.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        self.projects_group.add_header(i18n.tr('可以读取的项目'), self.projects_count)
        self.project_search = QLineEdit()
        self.project_search.setPlaceholderText(i18n.tr('搜索项目'))
        self.project_search.setAccessibleName(i18n.tr('搜索项目'))
        self.project_search.setClearButtonEnabled(True)
        self.project_search.textChanged.connect(self._apply_project_filter)
        self.project_search.setVisible(False)
        search_row = QWidget()
        search_layout = QHBoxLayout(search_row)
        search_layout.setContentsMargins(0, 0, 0, theme_module.SPACE["xs"])
        search_layout.addWidget(self.project_search, 1)
        self.projects_group.add_row(search_row, line=False)
        self.projects_scroll = QScrollArea()
        self.projects_scroll.setObjectName("agentProjectsScroll")
        self.projects_scroll.setWidgetResizable(True)
        self.projects_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.projects_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.projects_scroll.viewport().setAutoFillBackground(False)
        self.projects_host = QWidget()
        self.projects_grid = QGridLayout(self.projects_host)
        self.projects_grid.setContentsMargins(0, 0, theme_module.SPACE["sm"], 0)
        self.projects_grid.setHorizontalSpacing(theme_module.SPACE["lg"])
        self.projects_grid.setVerticalSpacing(theme_module.SPACE["xs"])
        self.projects_grid.setColumnStretch(0, 1)
        self.projects_grid.setColumnStretch(1, 1)
        self.projects_scroll.setWidget(self.projects_host)
        self.projects_group.add_row(self.projects_scroll, line=False)
        self.projects_empty = QLabel(i18n.tr('还没有项目。先新建项目，再回来勾选。'))
        self.projects_empty.setObjectName("rowHint")
        self.projects_empty.setWordWrap(True)
        self.projects_empty.setVisible(False)
        self.projects_group.add_row(self.projects_empty, line=False)
        content_layout.addWidget(self.projects_group)

        # -- permissions ----------------------------------------------------
        self.permissions_group = components.FormGroup(i18n.tr('可以做什么'))
        self.suggestions_switch = components.Switch()
        self.suggestions_switch.setObjectName("agentAccessSuggestionsSwitch")
        self.suggestions_switch.setAccessibleName(i18n.tr('提交修改建议'))
        self.suggestions_switch.toggled.connect(self._suggestions_toggled)
        self.permissions_group.add_row(components.FormRow(
            i18n.tr('提交修改建议'), self.suggestions_switch,
            hint=i18n.tr('建议先排进「待处理」，采不采纳由你决定')))
        self.export_row = components.FormRow(
            i18n.tr('导出审阅稿'),
            hint=i18n.tr('选好文件夹后才能导出'))
        self.permissions_group.add_row(self.export_row)
        self.permissions_group.add_row(self._build_export_controls(), line=False)
        content_layout.addWidget(self.permissions_group)

        # -- connection / copy config --------------------------------------
        self.access_group = components.FormGroup(i18n.tr('接入'))
        self.client_selector = style_module.SegmentedControl(
            [(key, label) for key, label in _CLIENTS])
        self.client_selector.setAccessibleName(i18n.tr('选择要粘贴配置的 Agent 软件'))
        self.client_selector.changed.connect(self._client_changed)
        self.copy_button = QPushButton(i18n.tr('复制配置'))
        self.copy_button.setAccessibleName(i18n.tr('复制配置'))
        self.copy_button.setIcon(icons.icon("copy", 14, "text-secondary"))
        self.copy_button.setIconSize(QSize(14, 14))
        style_module.set_button(self.copy_button, "secondary", small=True)
        self.copy_button.clicked.connect(self.copy_config)
        self.copy_row = QWidget()
        copy_column = QVBoxLayout(self.copy_row)
        copy_column.setContentsMargins(
            0, theme_module.SPACE["xs"] + 2, 0, theme_module.SPACE["xs"] + 2)
        copy_column.setSpacing(theme_module.SPACE["xs"])
        self.copy_title = components.RowLabel(
            i18n.tr('把配置粘贴到你的 Agent 软件'))
        self.copy_title.setObjectName("rowTitle")
        self.copy_title.setWordWrap(True)
        copy_column.addWidget(self.copy_title)
        self.copy_hint = components.RowLabel(i18n.tr('粘贴后重启那个软件'))
        self.copy_hint.setObjectName("rowHint")
        self.copy_hint.setWordWrap(True)
        copy_column.addWidget(self.copy_hint)
        self.copy_controls = QWidget()
        copy_layout = FlowRow(self.copy_controls, spacing=theme_module.SPACE["sm"], fill=False)
        copy_layout.setContentsMargins(0, theme_module.SPACE["xs"], 0, 0)
        copy_layout.addWidget(self.client_selector)
        copy_layout.addWidget(self.copy_button)
        copy_column.addWidget(self.copy_controls)
        self.access_group.add_row(self.copy_row)
        self.transient_banner = style_module.NoticeStrip(
            i18n.tr('Folith 正在临时位置运行。请先把它拖进「应用程序」文件夹，再复制配置。'),
            tone="warn", parent=self)
        self.transient_banner.setVisible(False)
        self.access_group.add_row(self.transient_banner, line=False)
        content_layout.addWidget(self.access_group)

        # -- recent calls ---------------------------------------------------
        self.recent_group = components.FormGroup()
        self.view_all_button = QPushButton(i18n.tr('查看全部'))
        self.view_all_button.setAccessibleName(i18n.tr('查看全部'))
        style_module.set_button(self.view_all_button, "plain", small=True)
        self.view_all_button.clicked.connect(self._toggle_all_recent)
        self.view_all_button.setVisible(False)
        self.recent_group.add_header(i18n.tr('最近访问'), self.view_all_button)
        self.recent_empty = QLabel(i18n.tr(
            '还没有访问记录。以后每次访问都会记下时间、软件和项目，不记正文。'))
        self.recent_empty.setObjectName("rowHint")
        self.recent_empty.setWordWrap(True)
        self.recent_holder = components.FormGroup()
        self.recent_group.add_row(self.recent_empty, line=False)
        self.recent_group.add_row(self.recent_holder, line=False)
        self.recent_limit_label = QLabel(i18n.tr('只显示最近 100 条'))
        self.recent_limit_label.setObjectName("rowHint")
        self.recent_limit_label.setWordWrap(True)
        self.recent_limit_label.setVisible(False)
        self.recent_group.add_row(self.recent_limit_label, line=False)
        content_layout.addWidget(self.recent_group)

        self.status_label = QLabel("")
        self.status_label.setObjectName("rowHint")
        self.status_label.setWordWrap(True)
        self.status_label.setVisible(False)
        column.addWidget(self.status_label)
        column.addStretch(1)
        self._loading = False
        self.refresh()

    # -- data / paths -------------------------------------------------------
    def _base_dir(self) -> Path:
        if self._data_dir is not None:
            return self._data_dir
        try:
            from folith.qt import support  # noqa: PLC0415

            return Path(support.data_dir())
        except Exception:  # noqa: BLE001 - fall back to the core path
            import core  # noqa: PLC0415

            return Path(core.OUTPUT_DIR)

    def _program(self) -> tuple[str, list[str]]:
        return program_invocation(
            platform=self._platform, frozen=self._frozen,
            executable=self._executable, app_path=self._app_path)

    def _transient(self) -> bool:
        return _is_transient_location(
            platform=self._platform, frozen=self._frozen,
            executable=self._executable, app_path=self._app_path, home=self._home)

    # -- rendering ----------------------------------------------------------
    def refresh(self) -> None:
        """Reload saved access settings, projects and recent calls."""
        from folith import privacy_mode  # noqa: PLC0415
        from folith.mcp import access  # noqa: PLC0415

        if self.terminal_command_panel is not None:
            self.terminal_command_panel.refresh()
        data_dir = self._base_dir()
        try:
            config = access.load_access(data_dir)
        except Exception:  # noqa: BLE001 - fail closed like the server
            config = access.AccessConfig.closed()
        self._config = config
        self._privacy = bool(privacy_mode.is_enabled()) or bool(
            access._privacy_enabled(data_dir))
        self._selected = set(config.project_ids)
        self._loading = True
        try:
            self.master_switch.setChecked(bool(config.enabled) and not self._privacy)
            self.suggestions_switch.setChecked(bool(config.allow_suggestions))
        finally:
            self._loading = False
        self.privacy_banner.setVisible(self._privacy)
        self.master_group.setEnabled(not self._privacy)
        self._render_export()
        self._save_warning = ""
        self._show_status("")
        if config.enabled and not self._privacy:
            self._set_projects(self._load_projects(data_dir))
            self._load_recent(expanded=False)
            self._sync_transient()
        else:
            self._clear_projects()
            self._clear_recent()
            self.transient_banner.setVisible(False)
        self._apply_content_visibility()

    def set_privacy_mode(self, enabled: bool) -> None:
        if bool(enabled) == self._privacy:
            return
        self._privacy = bool(enabled)
        self.privacy_banner.setVisible(self._privacy)
        self.master_group.setEnabled(not self._privacy)
        config = self._config
        self.master_switch.blockSignals(True)
        self.master_switch.setChecked(
            bool(getattr(config, "enabled", False)) and not self._privacy)
        self.master_switch.blockSignals(False)
        if self._privacy:
            self.content.setVisible(False)
        else:
            self.refresh()

    def _apply_content_visibility(self) -> None:
        enabled = bool(getattr(self._config, "enabled", False))
        self.content.setVisible(enabled and not self._privacy)

    def _sync_transient(self) -> None:
        transient = self._transient()
        self.transient_banner.setVisible(transient)
        self.copy_row.setVisible(not transient)

    def _render_export(self) -> None:
        directory = str(getattr(self._config, "export_dir", "") or "").strip()
        self.export_path_label.setText(directory)
        self.export_path_label.setToolTip(directory)
        self.export_path_label.setAccessibleName(directory or i18n.tr('导出文件夹'))
        self.export_path_label.setVisible(bool(directory))
        self.change_export_button.setVisible(bool(directory))
        self.choose_export_button.setVisible(not directory)
        self.export_row.set_hint(
            i18n.tr('每次新建一个文件夹，不覆盖旧文件') if directory
            else i18n.tr('选好文件夹后才能导出'))

    def _build_export_controls(self) -> QWidget:
        self.export_controls = QWidget()
        row = QHBoxLayout(self.export_controls)
        row.setContentsMargins(0, theme_module.SPACE["xs"], 0, 0)
        row.setSpacing(theme_module.SPACE["sm"])
        self.export_path_label = style_module.ElideLabel("", mode=Qt.TextElideMode.ElideMiddle)
        self.export_path_label.setObjectName("rowHint")
        self.export_path_label.setMinimumWidth(0)
        self.export_path_label.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.export_path_label.setVisible(False)
        self.change_export_button = QPushButton(i18n.tr('更改'))
        self.change_export_button.setAccessibleName(i18n.tr('更改导出文件夹'))
        style_module.set_button(self.change_export_button, "secondary", small=True)
        self.change_export_button.clicked.connect(self.choose_export_dir)
        self.change_export_button.setVisible(False)
        self.choose_export_button = QPushButton(i18n.tr('选择文件夹'))
        self.choose_export_button.setIcon(icons.icon("folder", 14, "text-secondary"))
        self.choose_export_button.setAccessibleName(i18n.tr('选择导出文件夹'))
        style_module.set_button(self.choose_export_button, "secondary", small=True)
        self.choose_export_button.clicked.connect(self.choose_export_dir)
        row.addWidget(self.export_path_label, 1)
        row.addWidget(self.change_export_button, 0)
        row.addWidget(self.choose_export_button, 0)
        row.addStretch(0)
        return self.export_controls

    def choose_export_dir(self) -> Optional[str]:
        if bootstrap.automation():
            return None
        current = str(getattr(self._config, "export_dir", "") or "").strip()
        start = current if current and Path(current).expanduser().is_dir() else str(Path.home())
        chosen = QFileDialog.getExistingDirectory(
            self, i18n.tr('选择导出文件夹'), start)
        if not chosen:
            return None
        return chosen if self.set_export_dir(chosen) else None

    def set_export_dir(self, path: Any) -> bool:
        cleaned = str(path or "").strip()
        if not self._save_config(export_dir=cleaned):
            return False
        self._render_export()
        return True

    # -- projects -----------------------------------------------------------
    def _load_projects(self, data_dir: Path) -> list[dict[str, Any]]:
        from folith import project as project_model  # noqa: PLC0415

        try:
            records = project_model.list_projects(data_dir)
        except Exception:  # noqa: BLE001 - keep the settings page usable
            records = []
        counts = self._job_counts(data_dir)
        rows: list[dict[str, Any]] = []
        for record in records:
            if project_model.is_system_project(record):
                continue
            project_id = str(record.get("project_id") or "").strip()
            if not project_id:
                continue
            name = str(record.get("name") or "").strip() or i18n.tr('未命名项目')
            rows.append({
                "project_id": project_id,
                "name": name,
                "job_count": int(counts.get(project_id, 0)),
            })
        return rows

    @staticmethod
    def _job_counts(data_dir: Path) -> dict[str, int]:
        from folith import project as project_model  # noqa: PLC0415

        counts: dict[str, int] = {}
        try:
            entries = list(data_dir.iterdir())
        except OSError:
            return counts
        for entry in entries:
            if not entry.is_dir():
                continue
            summary = entry / "summary.json"
            if not summary.is_file():
                continue
            try:
                payload = json.loads(summary.read_text(encoding="utf-8"))
            except (OSError, ValueError, UnicodeError):
                continue
            if not isinstance(payload, Mapping):
                continue
            raw = payload.get("project_id")
            if not isinstance(raw, str) or not raw.strip():
                continue
            project_id = project_model.canonical_project_id(raw.strip())
            counts[project_id] = counts.get(project_id, 0) + 1
        return counts

    def _clear_projects(self) -> None:
        for choice in list(self._project_choices.values()):
            self.projects_grid.removeWidget(choice)
            choice.hide()
            choice.setParent(None)
            choice.deleteLater()
        while self.projects_grid.count():
            item = self.projects_grid.takeAt(0)
            widget = item.widget() if item is not None else None
            if widget is not None:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()
        self.project_checks.clear()
        self._project_choices.clear()
        self._projects = []
        self._project_order = []
        self._project_names = {}
        self.project_search.setVisible(False)
        self.projects_scroll.setVisible(False)
        self.projects_empty.setVisible(False)
        self.projects_count.setText(i18n.tr('还没有勾选'))

    def _set_projects(self, projects: list[dict[str, Any]]) -> None:
        self._clear_projects()
        self._projects = list(projects)
        self._project_order = [row["project_id"] for row in projects]
        self._project_names = {row["project_id"]: row["name"] for row in projects}
        row_height = max(30, self.fontMetrics().height() + 14)
        self._project_row_height = row_height
        for project in projects:
            pid = project["project_id"]
            choice = _ProjectChoice(
                pid, project["name"], project["job_count"],
                pid in self._selected, self._project_toggled, self.projects_host)
            choice.setFixedHeight(row_height)
            self._project_choices[pid] = choice
            self.project_checks[pid] = choice.checkbox
        has_projects = bool(projects)
        self.projects_scroll.setVisible(has_projects)
        self.projects_empty.setVisible(not has_projects)
        show_search = len(projects) > 12
        self.project_search.setVisible(show_search)
        self._apply_project_filter(self.project_search.text())
        self._update_projects_count()

    def _apply_project_filter(self, text: str = "") -> None:
        query = str(text or "").strip().casefold()
        visible_choices: list[_ProjectChoice] = []
        for project in self._projects:
            pid = project["project_id"]
            choice = self._project_choices.get(pid)
            if choice is None:
                continue
            self.projects_grid.removeWidget(choice)
            visible = not query or query in str(project["name"]).casefold()
            choice.setVisible(visible)
            if visible:
                visible_choices.append(choice)
        for index, choice in enumerate(visible_choices):
            self.projects_grid.addWidget(choice, index // 2, index % 2)
        if self._projects:
            rows = max(1, (len(visible_choices) + 1) // 2)
            visible_rows = min(rows, 6)
            height = (visible_rows * self._project_row_height
                      + max(0, visible_rows - 1) * theme_module.SPACE["xs"])
            self.projects_scroll.setFixedHeight(height + 4)
        self.projects_grid.invalidate()

    def _update_projects_count(self) -> None:
        selected = sum(1 for project in self._projects
                       if project["project_id"] in self._selected)
        total = len(self._projects)
        self.projects_count.setText(
            i18n.tr('还没有勾选') if not selected else f"{selected} / {total}")

    def _project_ids_for_save(self) -> tuple[str, ...]:
        ordered = [pid for pid in self._project_order if pid in self._selected]
        extras = sorted(pid for pid in self._selected if pid not in self._project_order)
        return tuple(ordered + extras)

    def _project_toggled(self, project_id: str, checked: bool) -> None:
        if self._loading:
            return
        if checked:
            self._selected.add(project_id)
        else:
            self._selected.discard(project_id)
        if not self._save_config(project_toggle=(project_id, bool(checked))):
            if checked:
                self._selected.discard(project_id)
            else:
                self._selected.add(project_id)
            checkbox = self.project_checks.get(project_id)
            if checkbox is not None:
                checkbox.blockSignals(True)
                checkbox.setChecked(not checked)
                checkbox.blockSignals(False)
        self._update_projects_count()

    # -- controls -----------------------------------------------------------
    def _master_toggled(self, checked: bool) -> None:
        if self._loading:
            return
        if not self._save_config(enabled=bool(checked)):
            self.master_switch.blockSignals(True)
            self.master_switch.setChecked(not bool(checked))
            self.master_switch.blockSignals(False)
            return
        notice = self._save_warning
        self.refresh()
        if notice:
            self._save_warning = notice
            self._show_status(notice, "warn")

    def _suggestions_toggled(self, checked: bool) -> None:
        if self._loading:
            return
        if not self._save_config(allow_suggestions=bool(checked)):
            self.suggestions_switch.blockSignals(True)
            self.suggestions_switch.setChecked(not bool(checked))
            self.suggestions_switch.blockSignals(False)

    def _save_config(self, **changes: Any) -> bool:
        from folith.mcp import access  # noqa: PLC0415

        base = self._base_dir()
        fresh = access.load_access(base)
        if "project_toggle" in changes:
            toggled_id, toggled_on = changes["project_toggle"]
            project_ids = list(fresh.project_ids)
            if toggled_on:
                if toggled_id not in project_ids:
                    project_ids.append(str(toggled_id))
            else:
                project_ids = [pid for pid in project_ids if pid != toggled_id]
            candidate_ids = tuple(project_ids)
        elif "project_ids" in changes:
            candidate_ids = tuple(
                str(pid).strip() for pid in changes["project_ids"] if str(pid).strip())
        else:
            candidate_ids = tuple(fresh.project_ids)
        export_dir = str(changes.get("export_dir", fresh.export_dir) or "").strip()
        warning = ""
        if "export_dir" not in changes and export_dir:
            if access.export_dir_problem(base, export_dir):
                export_dir = ""
                warning = i18n.tr('导出文件夹已失效，请重新选择')
        candidate = access.AccessConfig(
            enabled=bool(changes.get("enabled", fresh.enabled)),
            project_ids=candidate_ids,
            allow_suggestions=bool(changes.get(
                "allow_suggestions", fresh.allow_suggestions)),
            export_dir=export_dir,
        )
        try:
            saved = access.save_access(base, candidate)
        except Exception as exc:  # noqa: BLE001 - surface the reason, keep old config
            reason = i18n.tr_dynamic(str(exc))
            self._show_status(
                i18n.tr('无法保存 AI Agent 访问设置：{v0}', v0=reason), "danger")
            return False
        self._config = saved
        self._selected = set(saved.project_ids)
        self._save_warning = warning
        for pid, checkbox in self.project_checks.items():
            wanted = pid in self._selected
            if checkbox.isChecked() != wanted:
                checkbox.blockSignals(True)
                checkbox.setChecked(wanted)
                checkbox.blockSignals(False)
        self._render_export()
        if warning:
            self._show_status(warning, "warn")
        else:
            self._show_status("")
        return True

    def _show_status(self, text: str, tone: str = "muted") -> None:
        self.status_label.setText(str(text or ""))
        self.status_label.setProperty("state", {"danger": "danger", "ok": "ok", "warn": "warn"}.get(tone, ""))
        self.status_label.setVisible(bool(str(text or "").strip()))
        style_module.repolish(self.status_label)

    # -- copy config --------------------------------------------------------
    def _client_changed(self, _value: str = "") -> None:
        self._restore_copy()

    def config_text(self, client: Optional[str] = None) -> str:
        del client  # all three clients accept the same mcpServers fragment
        command, args = self._program()
        return config_text(command, args)

    def copy_config(self) -> str:
        text = self.config_text(self.client_selector.value())
        QApplication.clipboard().setText(text)
        self.copy_button.setText(i18n.tr('已复制'))
        self.copy_button.setAccessibleName(i18n.tr('已复制'))
        self.copy_button.setIcon(icons.icon("check", 14, "success"))
        QTimer.singleShot(1800, self, self._restore_copy)
        return text

    def _restore_copy(self) -> None:
        if self.copy_button is None:
            return
        self.copy_button.setText(i18n.tr('复制配置'))
        self.copy_button.setAccessibleName(i18n.tr('复制配置'))
        self.copy_button.setIcon(icons.icon("copy", 14, "text-secondary"))

    # -- recent calls -------------------------------------------------------
    def _clear_recent(self) -> None:
        self.recent_holder.clear()
        self._recent_rows = []
        self.recent_holder.setVisible(False)
        self.recent_empty.setVisible(True)
        self.recent_limit_label.setVisible(False)
        self.view_all_button.setVisible(False)
        self.view_all_button.setText(i18n.tr('查看全部'))

    def _load_recent(self, *, expanded: bool) -> None:
        from folith.mcp import call_log  # noqa: PLC0415

        self._recent_expanded = bool(expanded)
        limit = 100 if expanded else 5
        try:
            rows = call_log.read_calls(self._base_dir(), limit=limit)
        except Exception:  # noqa: BLE001 - history is optional
            rows = []
        self._recent_rows = list(rows)
        self._render_recent()

    def _recent_project_text(self, row: Mapping[str, Any]) -> str:
        project_id = str(row.get("project_id") or "").strip()
        if not project_id:
            return i18n.tr('未指定项目')
        if _result_denied(row) and project_id not in self._selected:
            return i18n.tr('未授权的项目')
        return self._project_names.get(project_id) or (
            i18n.tr('未授权的项目') if _result_denied(row) else i18n.tr('未知项目'))

    def _render_recent(self) -> None:
        self.recent_holder.clear()
        rows = self._recent_rows if self._recent_expanded else self._recent_rows[:4]
        has_rows = bool(self._recent_rows)
        self.recent_holder.setVisible(has_rows)
        self.recent_empty.setVisible(not has_rows)
        self.recent_limit_label.setVisible(bool(self._recent_expanded and has_rows))
        self.view_all_button.setVisible(len(self._recent_rows) > 4)
        self.view_all_button.setText(
            i18n.tr('收起') if self._recent_expanded else i18n.tr('查看全部'))
        for row in rows:
            # Separate the operation and its result from the three context fields.
            entry = QWidget()
            grid = QGridLayout(entry)
            space = theme_module.SPACE
            grid.setContentsMargins(0, space["sm"], 0, space["sm"])
            grid.setHorizontalSpacing(space["sm"])
            grid.setVerticalSpacing(space["xs"])
            grid.setColumnStretch(0, 2)
            grid.setColumnStretch(1, 3)
            action = components.RowLabel(_tool_label(row.get("tool")))
            action.setObjectName("rowTitle")
            grid.addWidget(action, 0, 0, 1, 2)
            result = QLabel(_result_text(row))
            result.setObjectName("rowHint")
            result.setProperty("state", "ok" if row.get("result_code") == "ok" else "danger")
            grid.addWidget(result, 0, 2, Qt.AlignmentFlag.AlignTrailing)
            client = style_module.ElideLabel(str(row.get("client_name") or "—"))
            project = style_module.ElideLabel(self._recent_project_text(row))
            stamp = QLabel(_format_time(row.get("timestamp")))
            for label in (client, project, stamp):
                label.setObjectName("rowHint")
            grid.addWidget(client, 1, 0)
            grid.addWidget(project, 1, 1)
            grid.addWidget(stamp, 1, 2, Qt.AlignmentFlag.AlignTrailing)
            self.recent_holder.add_row(entry)

    def _toggle_all_recent(self) -> None:
        self._load_recent(expanded=not self._recent_expanded)
