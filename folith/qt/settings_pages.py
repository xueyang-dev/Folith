"""设置窗口里新增的几页，以及侧栏的连接状态芯片。

* :class:`StoragePage`  —— 数据在哪、占多少、清理缓存、导出备份、卸载说明（8.3-3）；
* :class:`AboutPage`    —— 版本、项目主页 / 作者、报告问题、检查更新、诊断信息（D6、12-H）；
* :class:`ShortcutsDialog` —— 键盘快捷键一览（8.3-5），从菜单里**实际**的快捷键生成；
* :class:`ConnectionPanel` —— 翻译 / 审校 / 视觉三条连接的状态与「测试」（12-B）。

写状态的动作都交给 :mod:`folith.qt.support` / :mod:`folith.qt.connection_status`，
耗时的（遍历目录、打包、联网）都走 ``TaskRunner``。
"""
from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import QRectF, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QKeySequence, QPainter, QColor
from PySide6.QtWidgets import (
    QDialog, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QTableWidget,
    QTableWidgetItem, QHeaderView, QAbstractItemView, QVBoxLayout, QWidget, QProgressBar,
    QPlainTextEdit, QSizePolicy, QToolButton,
)

from . import components
from . import connection_status
from . import i18n, platform_ui, preferences
from . import icons
from . import prompts
from . import style as style_module
from . import support
from . import theme as theme_module
from .flow_layout import FlowRow
from .setting_rows import RowPicker

A65_SCOPE_NOTE = "也会清理各项目内的派生缓存；项目翻译记忆与任务正文保留。"


def _open_url(url: str) -> bool:
    """系统浏览器打开；脚本化运行、测试或隐私模式拦截外链时不打开任何东西。"""
    from folith import privacy_mode
    from . import bootstrap

    if privacy_mode.privacy_mode_blocks("external_link", url=url):
        return False
    if bootstrap.automation():
        return False
    return QDesktopServices.openUrl(QUrl(url))


def _link(text: str, icon: str = "external-link") -> QPushButton:
    button = QPushButton(text)
    style_module.set_button(button, "plain")
    button.setIcon(icons.icon(icon, 14, "accent"))
    button.setIconSize(QSize(14, 14))
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    return button


# =============================================================================
def cleanup_paths(data_dir: str | None = None, log_dir: str | None = None) -> list[str]:
    """The places to delete for a complete removal, as separate path values.

    The default data folder is listed by its application folder on macOS
    (``Application Support/Folith``, as before). A data folder the user moved
    elsewhere is listed as it is, so the list never names a folder that does
    not hold the user's data. Never newline-join (#590 / C-46): a directory
    name may contain a newline, and callers must not lose the plist line.
    """
    from folith.desktop import paths as desktop_paths

    default_data = desktop_paths.default_data_dir()
    data = Path(data_dir) if data_dir else default_data
    logs = Path(log_dir) if log_dir else desktop_paths.default_log_dir()
    is_default = data.resolve() == default_data.resolve()
    if sys.platform == "win32":
        settings = "HKEY_CURRENT_USER\\Software\\Folith\\QtDesktop"
    else:
        if is_default:
            data = default_data.parent
        settings = "~/Library/Preferences/com.folith.QtDesktop.plist"
    return [str(data), str(logs), settings]


class StorageBar(QWidget):
    """The legend and bar use the same order and theme colors."""

    categories = (("jobs", "任务", "#437BFA"), ("projects", "项目、术语与翻译记忆", "#D47AE9"),
                  ("caches", "缓存（可清理）", "#FF842D"), ("logs", "日志", "#F6BC21"),
                  ("other", "其他", "#39BD77"))

    def __init__(self):
        super().__init__()
        self.setFixedHeight(40)
        self.sizes = []
        self.setMouseTracking(True)

    def set_usage(self, view):
        self.setToolTip("")
        self.sizes = [(view.get(key, 0), color) for key, _, color in self.categories]
        self.update()

    def _segments(self):
        """Share the painted bounds with hit testing, including gaps and RTL."""
        total = sum(size for size, _ in self.sizes)
        count = sum(size > 0 for size, _ in self.sizes)
        if not total or self.width() < count:
            return
        gap = min(3, (self.width() - count) // max(1, count - 1))
        # Keep even a very small non-empty category visible.
        space = self.width() - gap * (count - 1)
        minimum = min(3, space // count)
        available = space - minimum * count
        used = start = 0
        for (_, label, _), (size, color) in zip(self.categories, self.sizes):
            if not size:
                continue
            width = minimum + round(available * (used + size) / total) - round(available * used / total)
            x = self.width() - start - width if self.isRightToLeft() else start
            yield QRectF(x, 0, width, self.height()), color, label, size, total
            start += width + gap
            used += size

    @staticmethod
    def summary(label, size, total):
        text = f"{i18n.tr(label)} · {support.human_size(size)}"
        if not total:
            return text
        share = "<0.1%" if 0 < size / total < 0.001 else f"{size / total:.1%}"
        return f"{text} · {share}"

    def mouseMoveEvent(self, event):  # noqa: N802
        for rect, _, label, size, total in self._segments():
            if rect.left() <= event.position().x() < rect.right():
                self.setToolTip(self.summary(label, size, total))
                return
        self.setToolTip("")

    def paintEvent(self, event):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        if not any(size for size, _ in self.sizes):
            colors = theme_module.tokens(style_module.current_theme())
            p.setBrush(theme_module.qcolor(colors["bg-surface-sunken"]))
            p.drawRoundedRect(QRectF(self.rect()), 7, 7)
        for rect, color, *_ in self._segments():
            p.setBrush(QColor(color))
            radius = min(7, rect.width() / 3)
            p.drawRoundedRect(rect, radius, radius)
        p.end()


class StoragePage(QWidget):
    """存储：数据目录的位置与占用、清理缓存、导出全部数据、卸载说明。"""

    revealRequested = Signal(str)

    def __init__(self, runner, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        from .dialogs import _panel

        self.runner = runner
        self._view: dict = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        sp = theme_module.SPACE
        layout.setSpacing(sp["lg"])
        usage = style_module.Surface(elevation="flat")
        layout.addWidget(usage)
        usage_body = QVBoxLayout(usage)
        usage.RADIUS = 18
        usage_body.setContentsMargins(20, 16, 20, 18)
        usage_body.setSpacing(sp["md"])
        header = QHBoxLayout()
        usage_body.addLayout(header)
        heading = QLabel(i18n.tr("占用空间"))
        heading.setObjectName("sectionTitle")
        heading.setWordWrap(True)
        header.addWidget(heading, 1)
        total = QLabel(i18n.tr("计算中…"))
        total.setObjectName("storageTotal")
        total.setAlignment(Qt.AlignmentFlag.AlignAbsolute | (
            Qt.AlignmentFlag.AlignRight if self.isRightToLeft() else Qt.AlignmentFlag.AlignLeft))
        usage_body.addWidget(total)
        self.usage_bar = StorageBar()
        usage_body.addWidget(self.usage_bar)
        legend = FlowRow(spacing=8, fill=False)
        usage_body.addLayout(legend)
        self.usage_values = {"total": total}
        self.usage_chips = {}
        for key, label, color in self.usage_bar.categories:
            chip = QFrame()
            chip.setObjectName("storageChip")
            legend.addWidget(chip)
            row = QHBoxLayout(chip)
            row.setContentsMargins(11, 6, 11, 6)
            row.setSpacing(6)
            dot = QFrame()
            dot.setFixedSize(9, 9)
            dot.setStyleSheet(f"background: {color}; border: none; border-radius: 2px;")
            row.addWidget(dot)
            short_label = {"projects": "项目", "caches": "缓存"}.get(key, label)
            name = QLabel(i18n.tr(short_label))
            row.addWidget(name)
            value = QLabel(i18n.tr("计算中…"))
            value.setObjectName("rowHint")
            row.addWidget(value)
            self.usage_chips[key] = chip
            chip.setToolTip(i18n.tr(label))
            self.usage_values[key] = value
        self.clear_button = QPushButton(i18n.tr('清理缓存…'))
        self.clear_button.setObjectName("storageClear")
        self.clear_button.setToolTip(i18n.tr(
            '删除翻译缓存、知识缓存与扫描件画像缓存。不影响任何任务、译文、术语或翻译记忆；'
            '以后遇到相同内容时会重新调用模型。') + ' ' + i18n.tr(A65_SCOPE_NOTE))
        self.clear_button.clicked.connect(self._clear)
        self.clear_button.setEnabled(False)
        header.addWidget(self.clear_button)
        self.cache_status = style_module.NoticeStrip()
        usage_body.addWidget(self.cache_status)
        where, where_body = _panel(
            i18n.tr('数据位置'),
            i18n.tr('任务、术语、翻译记忆都保存在这台{v0}上；API 密钥只在本机，不会上传。', v0=platform_ui.device_name()))
        from .style import ElideLabel
        self.path_label = ElideLabel("", mode=Qt.TextElideMode.ElideMiddle)
        self.path_label.setObjectName("monoValue")
        self.path_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.reveal_button = QPushButton(i18n.tr('在 {v0} 中显示', v0=platform_ui.file_manager_name()))
        self.reveal_button.setIcon(icons.icon("folder", 16))
        self.reveal_button.setIconSize(QSize(16, 16))
        self.reveal_button.clicked.connect(
            lambda: self.revealRequested.emit(self._view.get("data_dir") or ""))
        where_body.addWidget(self.path_label)
        self.change_button = QPushButton(i18n.tr('更改位置…'))
        self.change_button.clicked.connect(self._change_location)
        self.reset_button = QPushButton(i18n.tr('恢复默认位置'))
        self.reset_button.clicked.connect(self._reset_location)
        self.reset_button.setEnabled(False)
        row = FlowRow(fill=False, spacing=sp["sm"])  # 长语言里放不下就折行，不把整页撑宽
        where_body.addLayout(row)
        row.addWidget(self.reveal_button)
        row.addWidget(self.change_button)
        row.addWidget(self.reset_button)
        self.status = style_module.NoticeStrip()
        where_body.addWidget(self.status)
        layout.addWidget(where)

        self.export_button = QPushButton(i18n.tr('导出全部数据…'))
        self.export_button.setToolTip(i18n.tr(
            '打成一个 zip 备份包；不含模型与视觉连接的配置文件，也不含可能记录了'
            '服务商原始回包的取证文件；备份属于私有数据，边界详见包内 README；'
            '在新机器上恢复后需重新填写连接。'))
        self.export_button.clicked.connect(self._export)
        self.export_button.setIcon(icons.icon("download", 16))
        self.export_button.setIconSize(QSize(16, 16))
        for button in (self.reveal_button, self.change_button, self.reset_button,
                       self.clear_button, self.export_button):
            style_module.set_button(button, large=True)
        layout.addWidget(components.FormRow(
            i18n.tr("数据备份"), self.export_button,
            hint=i18n.tr("导出为 ZIP 文件，不含模型连接配置。")))
        self.backup_status = style_module.NoticeStrip()
        layout.addWidget(self.backup_status)

        from .setup_panel import DisclosureSection
        uninstall = DisclosureSection(i18n.tr("卸载"))
        uninstall_body = uninstall.body_layout
        if sys.platform == "win32":
            retention = i18n.tr(
                '在「设置 → 应用」中卸载 Folith 只移除应用本身；任务、术语、'
                '翻译记忆和设置都会保留，重新安装后原样可见。')
            cleanup = i18n.tr(
                '如需完全清除：先退出 Folith，再删除下面两处与注册表项。删除前请先导出需要保留的译文与 TMX/TBX，'
                '或用上面的「导出全部数据…」做一份备份。')
        else:
            retention = i18n.tr(
                '把 Folith.app 拖到废纸篓只移除应用本身；任务、术语、翻译记忆和设置都会保留，'
                '重新安装后原样可见。')
            cleanup = i18n.tr(
                '如需完全清除：先退出 Folith，再删除下面三处。删除前请先导出需要保留的译文与 TMX/TBX，'
                '或用上面的「导出全部数据…」做一份备份。')
        steps = QLabel(retention + "\n" + cleanup)
        steps.setWordWrap(True)
        steps.setObjectName("hint")
        uninstall_body.addWidget(steps)
        # Refilled from the folders actually in use (apply): the data folder may
        # have been moved, and fixed default paths would then point elsewhere.
        # C-37：每条路径一个 ElideLabel——三行各自中间省略、各自tooltip是完整路径；
        # 以前合成一个多行标签会被当成一行省略，日志/plist 两条直接消失。
        self.cleanup_path_labels: list[ElideLabel] = []
        for line in cleanup_paths():
            label = ElideLabel(line, mode=Qt.TextElideMode.ElideMiddle)
            label.setObjectName("monoValue")
            label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            uninstall_body.addWidget(label)
            self.cleanup_path_labels.append(label)
        layout.addWidget(uninstall)
        layout.addStretch(1)

    def refresh(self) -> None:
        self.path_label.setText(str(support.data_dir()))
        if self.runner is None:
            self.apply(support.storage_view())
            return
        self.runner.submit(support.storage_view, on_done=self.apply,
                           on_error=lambda message, _d: self.cache_status.show_feedback(
                               i18n.tr_dynamic(message), "danger", action=i18n.tr("重试"),
                               on_action=self.refresh),
                           label="storage-view")

    def apply(self, view: dict) -> None:
        if self.cache_status.action_button().text():
            self.cache_status.show_feedback("")
        self._view = dict(view or {})
        self.path_label.setText(self._view.get("data_dir") or "")
        from .storage_location import saved_data_dir

        self.usage_bar.set_usage(self._view)
        total = sum(size for size, _ in self.usage_bar.sizes)
        for key, name, _ in self.usage_bar.categories:
            chip = self.usage_chips[key]
            summary = self.usage_bar.summary(name, self._view.get(key, 0), total)
            chip.setToolTip(summary)
            chip.setAccessibleName(summary)
        for key, label in self.usage_values.items():
            value = support.human_size(self._view.get(key, 0))
            if key == "jobs":
                value = i18n.tr('{v0} 个 · {v1}', v0=self._view.get("job_count", 0), v1=value)
            label.setText(value)
        self.clear_button.setEnabled(bool(self._view.get("caches")))

        lines = cleanup_paths(
            self._view.get("data_dir"), self._view.get("log_dir"))
        for index, label in enumerate(self.cleanup_path_labels):
            if index < len(lines):
                label.setText(lines[index])
                label.setVisible(True)

        self.reset_button.setEnabled(bool(saved_data_dir()))

    def _change_location(self) -> None:
        from . import bootstrap
        from .storage_location import inside_application_dir, set_saved_data_dir

        if bootstrap.automation():
            return
        if self.runner is not None and getattr(self.runner, "busy", False):
            self.status.show_feedback(i18n.tr('任务运行时不能更改数据位置。'), "danger")
            return
        current = self._view.get("data_dir") or str(support.data_dir())
        chosen = QFileDialog.getExistingDirectory(
            self, i18n.tr('选择数据与输出文件夹'), str(current))
        if not chosen:
            return
        if inside_application_dir(chosen):
            # Upgrading or replacing the application rewrites its own folder.
            self.status.show_feedback(i18n.tr('不能把数据放在 Folith 应用文件夹里：升级或替换应用时会被覆盖。'
                               '请选择应用文件夹以外的位置。'), "danger")
            return
        set_saved_data_dir(chosen)
        self.path_label.setText(chosen)
        self.reset_button.setEnabled(True)
        self.status.show_feedback(i18n.tr('数据与输出位置已改为 {v0}，重启 Folith 后生效；'
                           '现有任务仍保留在原位置。', v0=chosen), "ok")

    def _reset_location(self) -> None:
        from .storage_location import clear_saved_data_dir

        if self.runner is not None and getattr(self.runner, "busy", False):
            self.status.show_feedback(i18n.tr('任务运行时不能更改数据位置。'), "danger")
            return
        clear_saved_data_dir()
        self.path_label.setText(str(support.data_dir()))
        self.reset_button.setEnabled(False)
        self.status.show_feedback(i18n.tr('已恢复默认数据与输出位置，重启 Folith 后生效。'), "ok")

    def _clear(self) -> None:
        size = support.human_size(self._view.get("caches", 0))
        if not prompts.ConfirmDialog.ask(
                self, i18n.tr('清理缓存'),
                i18n.tr('将删除约 {v0} 的派生缓存。任务、译文、术语与翻译记忆都不受影响；'
                        '以后遇到相同内容时会重新调用模型。', v0=size) + ' ' + i18n.tr(A65_SCOPE_NOTE),
                yes=i18n.tr('清理'), no=i18n.tr('取消'), tone="warn"):
            return

        self.clear_button.setEnabled(False)
        self.cache_status.show_feedback(i18n.tr("正在清理缓存…"))

        def done(freed: int) -> None:
            self.cache_status.show_feedback(
                i18n.tr("已释放 {v0}。", v0=support.human_size(freed)), "ok")
            self.refresh()

        def failed(message: str, _detail: str) -> None:
            self.clear_button.setEnabled(True)
            self.cache_status.show_feedback(i18n.tr_dynamic(message), "danger")

        self.runner.submit(support.clear_caches, on_done=done,
                           on_error=failed, label="clear-caches")

    def _export(self) -> None:
        from datetime import date

        from . import bootstrap

        if bootstrap.automation():
            return
        suggested = str(Path.home() / "Desktop" / f"Folith-备份-{date.today():%Y%m%d}.zip")
        path, _filter = QFileDialog.getSaveFileName(
            self, i18n.tr('导出全部数据'), suggested, "Zip (*.zip)")
        if not path:
            return
        self.export_button.setEnabled(False)
        self.backup_status.show_feedback(i18n.tr('正在打包…'))

        def done(result: dict) -> None:
            self.export_button.setEnabled(True)
            skipped = len(result.get("skipped_snapshot_versions") or ())
            note = (i18n.tr('；已跳过 {v0} 个含当前密钥的交付快照版本', v0=skipped)
                    if skipped else '')
            archive = str(result["path"])
            self.backup_status.show_feedback(
                i18n.tr('已导出 {v0} 个文件（{v1}）：{v2}{v3}',
                        v0=result["files"], v1=support.human_size(result["bytes"]),
                        v2=Path(archive).name, v3=note),
                "warn" if skipped else "ok", action=i18n.tr("打开文件夹"),
                on_action=lambda: self.revealRequested.emit(archive))
            self.backup_status.action_button().setToolTip(archive)

        def failed(message: str, _detail: str) -> None:
            self.export_button.setEnabled(True)
            self.backup_status.show_feedback(i18n.tr('导出失败：{v0}', v0=i18n.tr_dynamic(message)), "danger")

        self.runner.submit(support.export_all_data, path, on_done=done, on_error=failed,
                           label="export-all-data")


# =============================================================================
class AboutPage(QWidget):
    """关于：品牌与更新、链接磁贴、诊断信息、开源注脚（#783 重做，替代 #519 核心目标）。"""

    diagnosticsRequested = Signal()
    preferencesChanged = Signal()

    def __init__(self, runner, parent: QWidget | None = None, *, updater=None) -> None:
        super().__init__(parent)
        from .dialogs import _set_status

        self.runner = runner
        self._set_status = _set_status
        self._view = support.about_view()
        if updater is None:
            from .updater import UpdateController
            from PySide6.QtCore import QStandardPaths
            updater = UpdateController(runner, cache_dir=Path(QStandardPaths.writableLocation(
                QStandardPaths.StandardLocation.CacheLocation)) / "updates", parent=self)
        self.updater = updater

        from . import branding

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(theme_module.SPACE["lg"])

        # ---- 1. 顶部品牌与更新 -------------------------------------------------
        hero = QFrame()
        hero.setObjectName("aboutHero")
        hero_layout = QVBoxLayout(hero)
        hero_layout.setContentsMargins(0, 0, 0, 0)
        hero_layout.setSpacing(theme_module.SPACE["sm"])
        # 按钮只和名字同一行；说明和版本号在下面占满整行，窄窗口里不和按钮抢宽度。
        top = QGridLayout()
        hero_layout.addLayout(top)          # attach before filling
        top.setHorizontalSpacing(theme_module.SPACE["md"])
        top.setVerticalSpacing(theme_module.SPACE["xxs"])
        top.setColumnStretch(1, 1)

        logo = QLabel()
        logo.setPixmap(branding.app_icon().pixmap(QSize(56, 56)))
        logo.setFixedSize(QSize(56, 56))
        logo.setAccessibleName(i18n.tr('Folith 应用图标'))
        top.addWidget(logo, 0, 0, 3, 1, Qt.AlignmentFlag.AlignTop)

        name_row = QHBoxLayout()
        top.addLayout(name_row, 0, 1)       # attach before filling
        name_row.setSpacing(theme_module.SPACE["xs"])
        name = QLabel(branding.wordmark(i18n.language())[0])
        style_module.set_text_role(name, "card-title")
        name_row.addWidget(name, 0)
        self.update_badge = QLabel("")
        self.update_badge.setObjectName("aboutUpdateBadge")
        self.update_badge.setVisible(False)
        name_row.addWidget(self.update_badge, 0)
        name_row.addStretch(1)

        subtitle = QLabel(i18n.tr('面向长文档的本地优先翻译工作台'))
        subtitle.setWordWrap(True)
        style_module.set_text_role(subtitle, "meta")
        top.addWidget(subtitle, 1, 1, 1, 2)

        version_row = QHBoxLayout()
        top.addLayout(version_row, 2, 1, 1, 2)      # attach before filling
        version_row.setSpacing(theme_module.SPACE["xxs"])
        self.version_label = QLabel()
        style_module.set_text_role(self.version_label, "meta")
        self.version_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        version_row.addWidget(self.version_label, 0)
        self.copy_version_button = QToolButton()
        self.copy_version_button.setObjectName("aboutCopyVersion")
        self.copy_version_button.setIcon(icons.icon("copy", 14, "text-secondary"))
        self.copy_version_button.setIconSize(QSize(14, 14))
        self.copy_version_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.copy_version_button.setToolTip(i18n.tr('复制版本信息'))
        self.copy_version_button.setAccessibleName(i18n.tr('复制版本信息'))
        self.copy_version_button.clicked.connect(self._copy_version)
        version_row.addWidget(self.copy_version_button, 0)
        version_row.addStretch(1)

        # 右侧更新操作区
        actions = QHBoxLayout()
        top.addLayout(actions, 0, 2)
        actions.setSpacing(theme_module.SPACE["xs"])
        self.update_button = QPushButton(i18n.tr('检查更新'))
        style_module.set_button(self.update_button, "secondary", small=True)
        self.update_button.setToolTip(i18n.tr('检查新版本；下载和重启安装由你决定。'))
        self.update_button.clicked.connect(self.check_update)
        self.install_button = QPushButton(i18n.tr('下载更新'))
        style_module.set_button(self.install_button, "primary", small=True)
        self.install_button.clicked.connect(self._update_action)
        self.cancel_update_button = QPushButton(i18n.tr('取消下载'))
        style_module.set_button(self.cancel_update_button, "secondary", small=True)
        self.cancel_update_button.clicked.connect(self.updater.cancel)
        self.update_dialog_button = QPushButton(i18n.tr('查看更新…'))
        style_module.set_button(self.update_dialog_button, "secondary", small=True)
        self.update_dialog_button.clicked.connect(self.open_update_dialog)
        self.update_dialog_button.setVisible(False)
        actions.addWidget(self.install_button, 0)
        actions.addWidget(self.cancel_update_button, 0)
        actions.addWidget(self.update_dialog_button, 0)
        actions.addWidget(self.update_button, 0)
        self._update_dialog = None

        # 折叠更新抽屉：默认零占位
        self.update_drawer = QFrame()
        self.update_drawer.setObjectName("aboutUpdateDrawer")
        drawer = QVBoxLayout(self.update_drawer)
        drawer.setContentsMargins(0, theme_module.SPACE["sm"], 0, 0)
        drawer.setSpacing(theme_module.SPACE["xs"])
        self.update_status = QLabel("")
        self.update_status.setWordWrap(True)
        style_module.set_text_role(self.update_status, "meta")
        drawer.addWidget(self.update_status)
        self.update_progress = QProgressBar()
        drawer.addWidget(self.update_progress)
        self.download_link = _link(i18n.tr('打开下载页'))
        self.download_link.clicked.connect(lambda: _open_url(self._download_url))
        drawer.addWidget(self.download_link, 0, Qt.AlignmentFlag.AlignLeft)
        self.release_notes = QPlainTextEdit()
        self.release_notes.setReadOnly(True)
        self.release_notes.setMaximumHeight(120)
        self.release_notes.setAccessibleName(i18n.tr('更新说明'))
        drawer.addWidget(self.release_notes)
        self.update_drawer.setVisible(False)
        hero_layout.addWidget(self.update_drawer)
        layout.addWidget(hero)
        layout.addWidget(self._update_preferences())

        # ---- 2. 五枚品牌磁贴 -----------------------------------------------------
        tiles_title = QLabel(i18n.tr('链接与反馈'))
        tiles_title.setObjectName("groupHeader")
        layout.addWidget(tiles_title)
        tiles = FlowRow(spacing=theme_module.SPACE["sm"])
        layout.addLayout(tiles)             # attach before filling

        self.website_link = self._tile(tiles, "globe", i18n.tr('官网'), "folith.de",
                                       support.WEBSITE_URL)
        self.project_link = self._tile(tiles, "github", "GitHub", i18n.tr('源码与发行版'),
                                       support.PROJECT_URL)
        self.x_link = self._tile(tiles, "x-brand", "X", "@xueyang2216", support.X_URL)
        self.x_link.setToolTip(support.X_URL)
        self.email_link = self._tile(tiles, "mail", i18n.tr('邮件'), "xydev@outlook.sa",
                                     "mailto:xydev@outlook.sa")
        self.issue_link = self._tile(tiles, "bug", i18n.tr('报告问题'), i18n.tr('在 GitHub 提交'),
                                     None)
        self.issue_link.setToolTip(i18n.tr(
            '只预填版本号与{v0}版本，不带任何文档内容或密钥。', v0=platform_ui.system_name()))
        self.issue_link.clicked.connect(lambda: _open_url(support.issue_url(self._view)))
        for tile in (self.website_link, self.project_link, self.x_link,
                     self.email_link, self.issue_link):
            tiles.addWidget(tile)

        # ---- 3. 诊断信息卡 -------------------------------------------------------
        diag = components.FormGroup()
        diag.setObjectName("aboutDiagnostics")
        self.diagnostics_button = QPushButton(i18n.tr('查看诊断…'))
        style_module.set_button(self.diagnostics_button, "secondary", small=True)
        self.diagnostics_button.setToolTip(i18n.tr('版本、系统与运行事实，不含 API 密钥与文档正文。'))
        self.diagnostics_button.clicked.connect(self.diagnosticsRequested.emit)
        self.diagnostics_button.setSizePolicy(QSizePolicy.Policy.Fixed,
                                              QSizePolicy.Policy.Fixed)
        diag.add_row(components.FormRow(i18n.tr('诊断信息'), self.diagnostics_button,
                                        hint=i18n.tr('版本、系统与运行事实，不含 API 密钥与文档正文')))
        layout.addWidget(diag)

        # ---- 4. 页脚 -------------------------------------------------------------
        footer = FlowRow(spacing=theme_module.SPACE["xs"], fill=False)
        layout.addLayout(footer)            # attach before filling
        # #783: the sentence is the i18n template; only the name is a link, and the
        # link colour comes from the token palette (the default blue ignores themes).
        author = QLabel()
        author.setTextFormat(Qt.TextFormat.RichText)
        author.setText(i18n.tr('由 {v0} 维护', v0=(
            f'<a href="{support.AUTHOR_URL}" style="color:{style_module.html_color("accent")}; '
            f'text-decoration:underline">xueyang-dev</a>')))
        author.setOpenExternalLinks(False)
        author.linkActivated.connect(lambda _u: _open_url(support.AUTHOR_URL))
        style_module.set_text_role(author, "meta")
        author.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        footer.addWidget(author)
        dot = QLabel("·")
        style_module.set_text_role(dot, "meta")
        footer.addWidget(dot)
        self.license_link = QLabel()
        self.license_link.setTextFormat(Qt.TextFormat.RichText)
        self.license_link.setText(
            f'<a href="{support.LICENSE_URL}" '
            f'style="color:{style_module.html_color("accent")}; text-decoration:underline">'
            f'{i18n.tr("MIT 开源许可")}</a>')
        self.license_link.setOpenExternalLinks(False)
        self.license_link.linkActivated.connect(lambda _u: _open_url(support.LICENSE_URL))
        self.license_link.setAccessibleName(i18n.tr('MIT 开源许可'))
        style_module.set_text_role(self.license_link, "meta")
        # the license text is short and must never collapse; only the author label
        # and the promise may elide at 720 px
        self.license_link.setSizePolicy(QSizePolicy.Policy.Fixed,
                                        QSizePolicy.Policy.Fixed)
        footer.addWidget(self.license_link)
        dot = QLabel("·")
        style_module.set_text_role(dot, "meta")
        footer.addWidget(dot)
        promise = QLabel(i18n.tr('本地优先 · 无账号 · 无遥测'))
        style_module.set_text_role(promise, "meta")
        promise.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        footer.addWidget(promise)
        layout.addSpacing(theme_module.SPACE["sm"])

        self.author_link = author
        layout.addStretch(1)

        self.updater.changed.connect(self._render_update)
        self._download_url = ""
        self._render_update()

    def _update_preferences(self) -> components.FormGroup:
        update_group = components.FormGroup(i18n.tr('软件更新'))
        self.update_check_switch = components.Switch()
        self.update_check_switch.setObjectName("settingsUpdateCheckSwitch")
        self.update_check_switch.setAccessibleName(i18n.tr('启动时检查更新'))
        self.update_check_switch.setChecked(preferences.update_check_on_launch())
        update_group.add_row(components.FormRow(
            i18n.tr('启动时检查更新'), self.update_check_switch, hint=i18n.tr(
                '启动时在后台向 GitHub 查询新版本。关闭后仍可手动检查，隐私模式下不会联网。')))

        self.update_auto_download_switch = components.Switch()
        self.update_auto_download_switch.setObjectName("settingsUpdateAutoDownloadSwitch")
        self.update_auto_download_switch.setAccessibleName(i18n.tr('自动下载更新'))
        self.update_auto_download_switch.setChecked(preferences.update_auto_download())
        auto_download_row = components.FormRow(
            i18n.tr('自动下载更新'), self.update_auto_download_switch, hint=i18n.tr(
                '发现可用更新后自动在后台下载安装包；安装与重启仍需你确认。隐私模式下不会联网。'))
        update_group.add_row(auto_download_row)
        # macOS updates download in Sparkle's own window after one click.
        auto_download_row.setVisible(not platform_ui.is_macos())

        self.update_check_switch.toggled.connect(preferences.set_update_check_on_launch)
        self.update_auto_download_switch.toggled.connect(preferences.set_update_auto_download)
        self.update_check_switch.toggled.connect(self.preferencesChanged)
        self.update_auto_download_switch.toggled.connect(self.preferencesChanged)
        return update_group

    def _tile(self, parent_layout, icon_name: str, title: str, caption: str,
              url: str | None) -> QToolButton:
        """One equal-width brand tile: icon above a title and a caption (#783)."""
        tile = QToolButton()
        tile.setObjectName("aboutTile")
        tile.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
        tile.setText(f"{title}\n{caption}")
        tile.setIcon(icons.icon(icon_name, 22, "text-secondary"))
        tile.setIconSize(QSize(22, 22))
        tile.setCursor(Qt.CursorShape.PointingHandCursor)
        tile.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        tile.setFixedHeight(76)     # 图标字形高低不一，磁贴自己一样高
        tile.setAccessibleName(f"{title} {caption}")
        if url:
            tile.clicked.connect(lambda: _open_url(url))
        return tile

    def _copy_version(self) -> None:
        from PySide6.QtWidgets import QApplication
        QApplication.clipboard().setText(support.version_copy_text(self._view))
        self.copy_version_button.setIcon(icons.icon("check", 14, "success"))
        self.copy_version_button.setToolTip(i18n.tr('已复制'))
        # context object: the callback dies with the page, not with the process
        QTimer.singleShot(1500, self, self._restore_copy)

    def _restore_copy(self) -> None:
        self.copy_version_button.setIcon(icons.icon("copy", 14, "text-secondary"))
        self.copy_version_button.setToolTip(i18n.tr('复制版本信息'))

    def check_update(self) -> None:
        self.updater.check()

    def open_update_dialog(self):
        """Open or focus the dedicated UpdateDialog synced to ``self.updater``."""
        from .update_dialog import UpdateDialog
        if self._update_dialog is None:
            self._update_dialog = UpdateDialog(self.updater, parent=self.window())
        self._update_dialog.present()
        return self._update_dialog

    def _update_action(self):
        if self.updater.state == "ready":
            self.updater.restartRequested.emit()
        else:
            self.updater.download()

    def _render_update(self):
        update = self.updater
        busy = update.state in {"checking", "downloading", "cancelling"}
        version = str(self._view["version"] or "—")
        build = str(self._view["build"] or i18n.tr('未知'))
        self.version_label.setText(
            i18n.tr('版本 {v0}', v0=version) + " · " + i18n.tr('构建 {v0}', v0=build))
        self.update_button.setEnabled(not busy and update.state != "ready")
        self._set_status(self.update_status, update.message,
                         "danger" if "failed" in update.state else "muted")
        self.update_status.setToolTip(update.detail)
        self._download_url = update.url
        one_click = bool(getattr(update, "manifest", None) or getattr(update, "one_click", False))
        self.download_link.setVisible(update.state == "newer" and not one_click)
        self.install_button.setVisible(update.state == "ready" or (
            update.state in {"newer", "download-failed", "cancelled"} and one_click))
        self.install_button.setText(i18n.tr('重启并更新') if update.state == "ready" else i18n.tr('下载更新'))
        self.cancel_update_button.setVisible(update.state == "downloading")
        show_dialog_btn = update.state in {
            "newer", "downloading", "cancelling", "ready", "download-failed", "cancelled",
        }
        self.update_dialog_button.setVisible(show_dialog_btn)
        self.update_dialog_button.setText(
            i18n.tr('查看下载进度…') if update.state in {"downloading", "cancelling"}
            else i18n.tr('查看更新…')
        )
        self.update_progress.setVisible(update.state in {"downloading", "cancelling"})
        self.update_progress.setRange(0, 100)
        self.update_progress.setValue(int(update.received * 100 / update.total) if update.total else 0)
        self.release_notes.setPlainText(update.notes)
        self.release_notes.setVisible(bool(update.notes))
        # 抽屉：只在有内容时展开，静止态零占位
        newer = bool(update.latest and update.latest != version)
        drawer = (busy or update.state in {"newer", "download-failed", "cancelled", "ready"}
                  or bool(update.message) or newer)
        self.update_drawer.setVisible(drawer)
        if newer:
            self.update_badge.setText(i18n.tr('可更新 {v0}', v0=update.latest))
            self.update_badge.setVisible(True)
        elif update.state == "latest":
            self.update_badge.setText(i18n.tr('已是最新'))
            self.update_badge.setVisible(True)
        else:
            self.update_badge.setVisible(False)


# =============================================================================
#: 工作台里不在菜单上的快捷键（编辑框、检查与修复、网格）。
LOCAL_SHORTCUTS = (
    ("save_next", "保存当前段并进入下一个待处理的段"),
    ("source", "展开 / 收起原页或原位置"),
    ("concordance", "展开 / 收起语料检索"),
    ("escape", "编辑框：把焦点还给段落网格；检查与修复：收起面板"),
    ("previous_segment", "段落网格：上一段"),
    ("next_segment", "段落网格：下一段"),
    *((action, f"审校：{label}") for action, label in platform_ui.REVIEW_ACTIONS)
)


def _menu_shortcut_sequences(menu_bar) -> list[tuple[str, str, QKeySequence]]:
    rows = []
    for top in menu_bar.actions():
        menu = top.menu()
        if menu is None:
            continue
        for action in menu.actions():
            sequence = action.shortcut()
            if sequence.isEmpty() or action.isSeparator():
                continue
            rows.append((top.text().replace("&", ""), action.text().replace("&", ""),
                         QKeySequence(sequence)))
    return rows


def menu_shortcuts(menu_bar) -> list[tuple[str, str, str]]:
    """``(菜单, 动作, 快捷键)``：从菜单栏里**现有**的动作读，不手抄一份会过期的表。"""
    return [(menu, action, sequence.toString(QKeySequence.SequenceFormat.NativeText))
            for menu, action, sequence in _menu_shortcut_sequences(menu_bar)]


class ShortcutsDialog(QDialog):
    def __init__(self, menu_bar, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(i18n.tr('键盘快捷键'))
        self.resize(520, 460)
        menu_rows = _menu_shortcut_sequences(menu_bar)
        local_rows = [(i18n.tr('工作台'), i18n.tr(text), action)
                      for action, text in LOCAL_SHORTCUTS]
        rows = [(menu, action, sequence.toString(QKeySequence.SequenceFormat.NativeText))
                for menu, action, sequence in menu_rows]
        rows += [(_, text, components.key_hint_text(action))
                  for _, text, action in local_rows]
        self.table = QTableWidget(len(rows), 3, self)
        self.table.setHorizontalHeaderLabels([i18n.tr('位置'), i18n.tr('操作'), i18n.tr('快捷键')])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.table.setShowGrid(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        for row, values in enumerate(rows):
            for column, value in enumerate(values):
                self.table.setItem(row, column, QTableWidgetItem(value))
            if row < len(menu_rows):
                keycap = components.KeyHint(menu_rows[row][2], rows[row][1])
            else:
                keycap = components.KeyHint(local_rows[row - len(menu_rows)][2],
                                            rows[row][1])
            self.table.setCellWidget(row, 2, keycap)
        self.rows = rows
        close = QPushButton(i18n.tr('完成'))
        close.clicked.connect(self.accept)
        close.setDefault(True)
        layout = QVBoxLayout(self)
        layout.addWidget(self.table, 1)
        # Attach before filling: see tests/qt_layout_item_wrapper_test.py (SIGSEGV).
        buttons = QHBoxLayout()
        layout.addLayout(buttons)
        buttons.addStretch(1)
        buttons.addWidget(close)


# =============================================================================
class ConnectionPanel(QWidget):
    """侧栏的模型连接小卡（阶段 1 画布）。

    每个**不同的**连接一行：圆点 · 连接名 · 状态，下面一行「模型 · 用到它的用途」；
    和翻译一样、或与别的用途完全相同的连接合并成一行。下面是今天的 token 用量，
    最后是「测试」「设置…」两个小按钮。没有标题和关闭按钮：点外面就关。
    """

    settingsRequested = Signal(str)          # 设置窗口里要打开的页："models"
    changed = Signal()

    STATE_TEXT = {"ok": "已连接", "failed": "连接失败", "untested": "未测试",
                  "missing": "未配置", "inherited": "和翻译一样"}
    STATE_TONE = {"ok": "done", "failed": "error", "untested": "attention",
                  "missing": "attention", "inherited": "idle"}
    ROLE_SHORT = {"translation": "翻译", "reviewer": "审校", "vision": "视觉"}

    def __init__(self, runner, config_getter, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.runner = runner
        self.config_getter = config_getter
        self._busy: set[str] = set()
        self._rows: dict[str, dict] = {}
        self._groups: dict[str, list[str]] = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(theme_module.SPACE["xs"], theme_module.SPACE["xs"],
                                  theme_module.SPACE["xs"], 0)
        layout.setSpacing(theme_module.SPACE["md"])
        # Attach before filling: see tests/qt_layout_item_wrapper_test.py (SIGSEGV).
        rows = QVBoxLayout()
        layout.addLayout(rows)
        rows.setSpacing(theme_module.SPACE["sm"])
        for role in connection_status.ROLES:
            dot = QLabel()
            dot.setObjectName("engineDot")
            dot.setFixedSize(8, 8)
            title = style_module.ElideLabel("", mode=Qt.TextElideMode.ElideRight)
            style_module.set_text_role(title, "name")
            state = QLabel("")
            style_module.set_text_role(state, "status")
            message = style_module.ElideLabel("", mode=Qt.TextElideMode.ElideRight)
            style_module.set_text_role(message, "meta")
            container = QWidget()
            block = QVBoxLayout(container)
            block.setContentsMargins(0, 0, 0, 0)
            block.setSpacing(0)
            # Attach before filling: see tests/qt_layout_item_wrapper_test.py (SIGSEGV).
            head = QHBoxLayout()
            block.addLayout(head)
            head.setSpacing(theme_module.SPACE["sm"])
            head.addWidget(dot, 0, Qt.AlignmentFlag.AlignVCenter)
            head.addWidget(title, 1)
            head.addWidget(state, 0)
            message_row = QHBoxLayout()
            block.addLayout(message_row)
            message_row.setContentsMargins(8 + theme_module.SPACE["sm"], 0, 0, 0)
            message_row.addWidget(message)
            rows.addWidget(container)
            self._rows[role] = {"dot": dot, "title": title, "state": state,
                                "message": message, "container": container}
        rule = QFrame()
        rule.setObjectName("statSeparator")
        rule.setFixedHeight(1)
        rule.setStyleSheet("max-width: 10000px;")
        layout.addWidget(rule)
        usage_row = QHBoxLayout()
        layout.addLayout(usage_row)
        usage_row.setSpacing(theme_module.SPACE["sm"])
        self.usage = QLabel("")
        self.usage.setTextFormat(Qt.TextFormat.RichText)
        self.usage_note = QLabel("")
        self.usage_note.setObjectName("hint")
        usage_row.addWidget(self.usage)
        usage_row.addStretch(1)
        usage_row.addWidget(self.usage_note)
        buttons = QHBoxLayout()
        layout.addLayout(buttons)
        buttons.setSpacing(theme_module.SPACE["sm"])
        self.test_button = QPushButton(i18n.tr('测试'))
        style_module.set_button(self.test_button, "secondary", small=True)
        self.test_button.clicked.connect(self.test_all)
        self.settings_button = QPushButton(i18n.tr('设置…'))
        style_module.set_button(self.settings_button, "secondary", small=True)
        self.settings_button.clicked.connect(lambda: self.settingsRequested.emit("models"))
        buttons.addWidget(self.test_button)
        buttons.addWidget(self.settings_button)
        buttons.addStretch(1)
        self.refresh()

    @staticmethod
    def _identity(role: str, config) -> dict | None:
        target = connection_status.endpoint(role, config)
        if not target:
            return None
        identity = dict(target)
        from folith.model_connections import connection_base_url
        try:
            identity["base_url"] = connection_base_url(identity["provider"], identity["base_url"])
        except ValueError:
            pass  # 配置不完整时保持原样，状态行会说「未配置」
        return identity

    @staticmethod
    def _connection_name(role: str, config, provider: str) -> str:
        selected = (config.connection_roles or {}).get(role)
        profile = next((p for p in config.connections or [] if p.get("id") == selected), None)
        return str((profile or {}).get("name") or provider or "")

    def refresh(self) -> dict:
        config = self.config_getter()
        overview = connection_status.overview(config)
        groups: list[tuple[str, dict | None, list[str]]] = []
        for row in overview["rows"]:
            role = row["role"]
            if row["state"] == "inherited" and groups:
                groups[0][2].append(role)          # 和翻译一样：并进翻译那一行
                continue
            identity = self._identity(role, config)
            owner = next((group for group in groups
                          if identity is not None and group[1] == identity), None)
            if owner is not None:
                owner[2].append(role)              # 与别的用途完全相同的连接
            else:
                groups.append((role, identity, [role]))
        self._groups = {lead: roles for lead, _identity, roles in groups}
        rows = {row["role"]: row for row in overview["rows"]}
        for role, widgets in self._rows.items():
            widgets["container"].setVisible(role in self._groups)
        for lead, identity, roles in groups:
            widgets, row = self._rows[lead], rows[lead]
            target = connection_status.endpoint(lead, config) or {}
            name = self._connection_name(lead, config, target.get("provider", ""))
            widgets["title"].setText(name or i18n.tr(row["label"]))
            state = row["state"]
            busy = lead in self._busy
            state_text = i18n.tr('正在测试…') if busy else i18n.tr(self.STATE_TEXT[state])
            tone = "active" if busy else self.STATE_TONE[state]
            widgets["state"].setText(state_text)
            widgets["state"].setStyleSheet(
                f"color: {style_module.text_color(theme_module.STATUS_TONES[tone])};")
            widgets["dot"].setProperty("state", {"done": "ok", "error": "error",
                                                 "attention": "warn"}.get(tone, "muted"))
            style_module.repolish(widgets["dot"])
            uses = "、".join(i18n.tr(self.ROLE_SHORT[r]) for r in roles)
            model = target.get("model") or ""
            widgets["message"].setText(f"{model} · {uses}" if model else uses)
            tip = i18n.tr_dynamic(row["message"])
            if row["at"]:
                tip = i18n.tr('{v0} · 上次测试 {v1}', v0=tip, v1=row["at"].replace("T", " ")[:16])
            widgets["container"].setToolTip(tip)
        testable = [lead for lead in self._groups
                    if rows[lead]["state"] not in ("missing", "inherited")]
        self.test_button.setText(i18n.tr('全部测试') if len(testable) > 1 else i18n.tr('测试'))
        self.test_button.setEnabled(bool(testable) and not self._busy)
        self._sync_usage()
        return overview

    def _sync_usage(self) -> None:
        from folith import usage as usage_module

        today = usage_module.today_usage()
        total, estimated = today["total_tokens"], today["estimated_tokens"]
        number = f"<b>{total:,}</b> tokens"
        self.usage.setText(i18n.tr('今天 {v0}', v0=number))
        if not total:
            note = ""
        elif estimated >= total:
            note = i18n.tr('全部为估算')
        elif estimated:
            note = i18n.tr('约 {v0} 为估算', v0=f"{estimated:,}")
        else:
            note = i18n.tr('全部为实际用量')
        self.usage_note.setText(note)
        self.usage_note.setVisible(bool(note))

    def test_all(self) -> None:
        rows = {row["role"]: row for row in connection_status.overview(self.config_getter())["rows"]}
        for lead in list(self._groups):
            if rows[lead]["state"] not in ("missing", "inherited"):
                self.test(lead)

    def test(self, role: str) -> None:
        config = self.config_getter()
        self._busy.add(role)
        self.refresh()

        def done(result) -> None:
            ok, message = result
            connection_status.record(role, config, ok, message)
            self._busy.discard(role)
            self.refresh()
            self.changed.emit()

        def failed(message: str, _detail: str) -> None:
            connection_status.record(role, config, False, message)
            self._busy.discard(role)
            self.refresh()
            self.changed.emit()

        self.runner.submit(connection_status.test, role, config, on_done=done,
                           on_error=failed, label=f"test-{role}")


# =============================================================================
# 阅读排版（F6，2026-11-04 UI 审查）：阅读字体做成设置项，行距是规则不是开关
# =============================================================================
#: 候选阅读字体族。**只是候选**：实际只列出本机装了的族；默认值是"跟随界面字体"，
#: 一个平台字体名都不写死。西文衬线在前（长文阅读的首选），随后是带拉丁字形的
#: 中文字体、阿拉伯字体——它们决定中文 / RTL 排版能不能回退。
READING_FONT_CANDIDATES = (
    # 西文衬线
    "Georgia", "Charter", "Iowan Old Style", "Times New Roman", "Cambria",
    "Literata", "Noto Serif", "Source Serif Pro",
    # 中文衬线（同时带拉丁字形）
    "Songti SC", "Source Han Serif SC", "Noto Serif CJK SC", "Noto Serif SC",
    # 中文黑体
    "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", "Source Han Sans SC",
    "Noto Sans CJK SC", "Noto Sans SC",
    # 阿拉伯文与通用无衬线
    "Geeza Pro", "Noto Naskh Arabic", "Noto Sans Arabic", "Atkinson Hyperlegible",
    "Helvetica Neue", "Segoe UI", "Arial", "Verdana",
)


def reading_font_choices(current: str = "") -> list[str]:
    """本机装了的候选族（保持候选顺序）；当前值不在候选里时排在前面。"""
    from PySide6.QtGui import QFontDatabase

    available = set(QFontDatabase.families())
    families = [name for name in READING_FONT_CANDIDATES if name in available]
    if current and current not in families:
        families.insert(0, current)
    return families


class ReadingPreview(QWidget):
    """设置 · 阅读的预览：两段样例按阅读行距（中文 1.7 / 拉丁 1.5）排。

    Qt 的 ``QLabel`` 没有行距，所以这里直接用 ``QTextDocument`` 画；行距与字体
    的口径和阅读区的绘制方（``style.set_reading_line_height`` /
    ``style.reading_line_height``）是同一处，预览不会撒谎。
    """

    SAMPLES = (
        ("原文", "同一个术语在第二章是一种译法、到第九章又换成另一种，"
                 "读者每次都得停下来猜：作者是不是在说两件不同的事。"),
        ("译文", "A term that is rendered one way in chapter two and another way "
                 "in chapter nine forces every reader to stop and wonder whether "
                 "the author meant two different things."),
    )
    CAPTION_GAP = 6
    COLUMN_GAP = 20

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("readingPreview")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self._family = ""
        self._cache_key = None
        self._cache: list = []
        self.setMinimumHeight(140)

    # ---- 字体与文档 ---------------------------------------------------------
    def reading_font(self):
        """预览用的字体：与应用字体同族，字号取阅读档；选了族时追加回退链。"""
        from PySide6.QtGui import QFont

        font = QFont(style_module.font_for(style_module.current_theme()))
        font.setPixelSize(theme_module.FONT_SIZES["reading"])
        if self._family:
            font.setFamilies(list(dict.fromkeys([self._family, *font.families()])))
        return font

    def set_family(self, family: str) -> None:
        self._family = str(family or "")
        self._cache_key = None
        self.updateGeometry()
        self.update()

    def column_width(self) -> int:
        pad = theme_module.SPACE["md"]
        usable = max(80, self.width() - 2 * pad)
        return max(80, (usable - self.COLUMN_GAP) // 2)

    def documents(self) -> list:
        from PySide6.QtGui import QTextCharFormat, QTextCursor, QTextDocument

        key = (self.column_width(), self._family, style_module.current_theme())
        if self._cache_key == key:
            return self._cache
        font = self.reading_font()
        tokens = theme_module.tokens(style_module.current_theme())
        width = self.column_width()
        documents = []
        for _caption, text in self.SAMPLES:
            document = QTextDocument()
            document.setDefaultFont(font)
            document.setDocumentMargin(0)
            document.setPlainText(text)
            style_module.set_reading_line_height(
                document, style_module.reading_line_height(text))
            cursor = QTextCursor(document)
            cursor.select(QTextCursor.SelectionType.Document)
            char = QTextCharFormat()
            char.setForeground(theme_module.qcolor(tokens["text-primary"]))
            cursor.mergeCharFormat(char)
            document.setTextWidth(width)
            documents.append(document)
        self._cache_key = key
        self._cache = documents
        return documents

    # ---- 尺寸与绘制 ---------------------------------------------------------
    def _caption_font(self):
        from PySide6.QtGui import QFont

        font = QFont(self.font())
        font.setPixelSize(theme_module.FONT_SIZES["micro"])
        font.setWeight(QFont.Weight.DemiBold)
        return font

    def sizeHint(self):  # noqa: N802 - Qt 命名
        from PySide6.QtCore import QSize
        from PySide6.QtGui import QFontMetrics

        caption = QFontMetrics(self._caption_font()).height() + self.CAPTION_GAP
        height = max((document.size().height() for document in self.documents()), default=0)
        return QSize(self.width(), int(height + caption + 2 * theme_module.SPACE["md"]) + 4)

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt 命名
        from PySide6.QtCore import QPointF, QRectF
        from PySide6.QtGui import QFontMetrics, QPainter, QPen

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        tokens = theme_module.tokens(style_module.current_theme())
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        painter.setPen(QPen(theme_module.qcolor(tokens["border-hairline"]), 1))
        painter.setBrush(theme_module.qcolor(tokens["bg-surface"]))
        painter.drawRoundedRect(rect, theme_module.RADIUS["md"], theme_module.RADIUS["md"])

        caption_font = self._caption_font()
        painter.setFont(caption_font)
        painter.setPen(theme_module.qcolor(tokens["text-muted"]))
        pad = theme_module.SPACE["md"]
        baseline = pad + QFontMetrics(caption_font).ascent()
        x = pad
        top = pad + QFontMetrics(caption_font).height() + self.CAPTION_GAP
        for (caption, _text), document in zip(self.SAMPLES, self.documents()):
            painter.drawText(QPointF(x, baseline), caption)
            painter.save()
            painter.translate(x, top)
            document.drawContents(painter)
            painter.restore()
            x += self.column_width() + self.COLUMN_GAP
        painter.end()


class ReadingPage(QWidget):
    """设置 · 阅读：只放**一个**可选设置——阅读字体（F6）。

    行距不是设置项：拉丁 1.5 / 中文 1.7 是排版规则（``theme.READING_LINE_HEIGHT``），
    不是口味。字体默认"跟随界面字体"，不写死任何平台的字体；选中的族后面仍接着
    中文 / 阿拉伯文回退链（``theme.reading_font_stack``）。
    """

    changed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        from .dialogs import _panel

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(theme_module.SPACE["xl"])

        self.current_family = style_module.load_reading_font()
        self.font_box = RowPicker()
        self.font_box.addItem(i18n.tr('跟随界面字体'), "")
        for family in reading_font_choices(self.current_family):
            self.font_box.addItem(family, family)
        index = self.font_box.findData(self.current_family)
        self.font_box.setCurrentIndex(index if index >= 0 else 0)
        self.font_box.setAccessibleName(i18n.tr('阅读字体'))
        self.font_box.currentIndexChanged.connect(self._font_changed)
        fonts = components.FormGroup()
        fonts.add_row(components.FormRow(i18n.tr('阅读字体'), self.font_box))
        layout.addWidget(fonts)

        card, body = _panel(i18n.tr('预览'))
        self.preview = ReadingPreview()
        body.addWidget(self.preview)
        self.note = QLabel(i18n.tr('没安装的字体会自动回退到界面字体与中文字体。'))
        self.note.setObjectName("rowHint")
        self.note.setWordWrap(True)
        body.addWidget(self.note)
        self._sync_preview()
        layout.addWidget(card)
        layout.addStretch(1)

    def set_family(self, family: str) -> None:
        """外部（窗口 / 测试）把当前阅读字体带进来，不改偏好。"""
        self.current_family = str(family or "")
        index = self.font_box.findData(self.current_family)
        if index >= 0 and index != self.font_box.currentIndex():
            self.font_box.blockSignals(True)
            self.font_box.setCurrentIndex(index)
            self.font_box.blockSignals(False)
        self._sync_preview()

    def _sync_preview(self) -> None:
        from PySide6.QtGui import QFontDatabase

        self.preview.set_family(self.current_family)
        self.note.setVisible(bool(self.current_family) and self.current_family not in QFontDatabase.families())

    def _font_changed(self, _index: int) -> None:
        from PySide6.QtWidgets import QApplication

        family = str(self.font_box.currentData() or "")
        self.current_family = style_module.apply_reading_font(
            QApplication.instance(), family)
        self._sync_preview()
        self.changed.emit()
