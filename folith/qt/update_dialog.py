"""Focused in-app update dialog (#518).

Presents version metadata, transparent download progress with explicit
background-download reassurance, a Markdown-rendered release notes card, and a
consistent two-button footer.  Closing the dialog during a download never
cancels it: :class:`folith.qt.updater.UpdateController` is owned by the main
window and keeps running in the background.
"""
from __future__ import annotations

from typing import Callable

from PySide6.QtCore import QSize, Qt, QUrl
from PySide6.QtWidgets import (
    QDialog, QFrame, QHBoxLayout, QLabel, QProgressBar, QPushButton,
    QSizePolicy, QTextBrowser, QVBoxLayout, QWidget,
)

from . import branding, i18n, style as style_module, support, theme as theme_module, update_notes


class UpdateDialog(QDialog):
    """Non-modal focused update dialog synced live to ``UpdateController``."""

    def __init__(
        self,
        controller,
        parent: QWidget | None = None,
        *,
        on_dismiss: Callable[[str], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.controller = controller
        self._on_dismiss = on_dismiss
        self._current_version = str(support.about_view().get("version") or "")
        self._last_notes_key: tuple[str, str] | None = None

        self.setObjectName("updateDialog")
        self.setWindowTitle(i18n.tr("发现新版本"))
        self.setModal(False)
        self.setMinimumWidth(440)
        self.resize(468, 540)

        root = QVBoxLayout(self)
        root.setContentsMargins(
            theme_module.SPACE["lg"], theme_module.SPACE["lg"],
            theme_module.SPACE["lg"], theme_module.SPACE["lg"],
        )
        root.setSpacing(theme_module.SPACE["md"])

        # ---- 1. Title ---------------------------------------------------------
        self.title_label = QLabel(i18n.tr("发现新版本"))
        self.title_label.setObjectName("updateDialogTitle")
        style_module.set_text_role(self.title_label, "page-title")
        root.addWidget(self.title_label)

        # ---- 2. Identity & metadata header ------------------------------------
        header = QHBoxLayout()
        root.addLayout(header)
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(theme_module.SPACE["md"])

        self.logo_label = QLabel()
        self.logo_label.setObjectName("updateDialogLogo")
        self.logo_label.setPixmap(branding.app_icon().pixmap(QSize(52, 52)))
        self.logo_label.setFixedSize(QSize(52, 52))
        self.logo_label.setAccessibleName(i18n.tr("Folith 应用图标"))
        header.addWidget(self.logo_label, 0, Qt.AlignmentFlag.AlignVCenter)

        identity = QVBoxLayout()
        header.addLayout(identity, 1)
        identity.setContentsMargins(0, 0, 0, 0)
        identity.setSpacing(theme_module.SPACE["xxs"])
        self.version_label = QLabel("")
        self.version_label.setObjectName("updateDialogVersion")
        style_module.set_text_role(self.version_label, "card-title")
        identity.addWidget(self.version_label)

        self.meta_label = QLabel("")
        self.meta_label.setObjectName("updateDialogMeta")
        style_module.set_text_role(self.meta_label, "meta")
        self.meta_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        identity.addWidget(self.meta_label)

        # ---- 3. Progress / status section -------------------------------------
        self.progress_block = QFrame()
        self.progress_block.setObjectName("updateProgressBlock")
        progress_layout = QVBoxLayout(self.progress_block)
        progress_layout.setContentsMargins(0, 0, 0, 0)
        progress_layout.setSpacing(theme_module.SPACE["xs"])

        progress_header = QHBoxLayout()
        progress_layout.addLayout(progress_header)
        progress_header.setContentsMargins(0, 0, 0, 0)
        progress_header.setSpacing(theme_module.SPACE["sm"])
        self.progress_status = QLabel("")
        self.progress_status.setObjectName("updateProgressStatus")
        style_module.set_text_role(self.progress_status, "label")
        progress_header.addWidget(self.progress_status, 1)

        self.progress_bytes = QLabel("")
        self.progress_bytes.setObjectName("updateProgressBytes")
        style_module.set_text_role(self.progress_bytes, "meta")
        self.progress_bytes.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        progress_header.addWidget(self.progress_bytes, 0)

        self.progress_bar = QProgressBar()
        self.progress_bar.setObjectName("updateDialogProgress")
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setFixedHeight(6)
        progress_layout.addWidget(self.progress_bar)

        self.progress_hint = QLabel("")
        self.progress_hint.setObjectName("updateDialogHint")
        self.progress_hint.setWordWrap(True)
        style_module.set_text_role(self.progress_hint, "meta")
        progress_layout.addWidget(self.progress_hint)

        root.addWidget(self.progress_block)

        # ---- 4. Release notes card --------------------------------------------
        self.notes_heading = QLabel(i18n.tr("更新内容"))
        self.notes_heading.setObjectName("updateNotesHeading")
        style_module.set_text_role(self.notes_heading, "meta")
        root.addWidget(self.notes_heading)

        self.notes_view = QTextBrowser()
        self.notes_view.setObjectName("updateNotesCard")
        self.notes_view.setReadOnly(True)
        self.notes_view.setOpenExternalLinks(False)
        self.notes_view.setOpenLinks(False)
        self.notes_view.setFrameShape(QFrame.Shape.NoFrame)
        self.notes_view.setAccessibleName(i18n.tr("更新内容"))
        self.notes_view.anchorClicked.connect(self._open_link)
        self.notes_view.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding,
        )
        root.addWidget(self.notes_view, 1)

        # ---- 5. Two-button footer ---------------------------------------------
        footer = QHBoxLayout()
        root.addLayout(footer)
        footer.setContentsMargins(0, theme_module.SPACE["xs"], 0, 0)
        footer.setSpacing(theme_module.SPACE["sm"])

        self.secondary_button = QPushButton("")
        style_module.set_button(self.secondary_button, "secondary")
        self.secondary_button.setMinimumHeight(36)
        self.secondary_button.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed,
        )
        self.secondary_button.clicked.connect(self._on_secondary)

        self.primary_button = QPushButton("")
        style_module.set_button(self.primary_button, "primary")
        self.primary_button.setMinimumHeight(36)
        self.primary_button.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed,
        )
        self.primary_button.clicked.connect(self._on_primary)

        footer.addWidget(self.secondary_button, 1)
        footer.addWidget(self.primary_button, 1)

        self.controller.changed.connect(self.refresh)
        self.refresh()

    def set_on_dismiss(self, callback: Callable[[str], None] | None) -> None:
        self._on_dismiss = callback

    def present(self) -> None:
        """Show and focus the dialog without blocking the main window."""
        self.refresh()
        self.show()
        self.raise_()
        self.activateWindow()

    def _one_click(self) -> bool:
        return bool(getattr(self.controller, "manifest", None)
                    or getattr(self.controller, "one_click", False))

    def _package_size(self) -> int:
        manifest = getattr(self.controller, "manifest", None)
        if isinstance(manifest, dict) and manifest.get("size"):
            return int(manifest["size"])
        return int(getattr(self.controller, "total", 0) or 0)

    def _notes_palette(self) -> dict[str, str]:
        return {
            "code_bg": style_module.html_color("bg-surface-sunken"),
            "code_fg": style_module.html_color("text-primary"),
            "link_fg": style_module.html_color("accent"),
            "heading_fg": style_module.html_color("text-primary"),
        }

    def _render_notes(self) -> None:
        raw = str(getattr(self.controller, "notes", "") or "").strip()
        theme_key = style_module.html_color("accent")
        cache_key = (raw, theme_key)
        if cache_key == self._last_notes_key:
            return
        self._last_notes_key = cache_key
        if raw:
            html_body = update_notes.render_html(raw, colors=self._notes_palette())
        else:
            fallback = i18n.tr("这次发布没有提供更新说明，可以打开 GitHub 查看。")
            html_body = f'<p style="margin:0; line-height:1.55;">{fallback}</p>'
        self.notes_view.setHtml(html_body)

    def refresh(self) -> None:
        update = self.controller
        state = str(getattr(update, "state", "idle") or "idle")
        latest = str(getattr(update, "latest", "") or "")
        date = str(getattr(update, "date", "") or "")
        size = self._package_size()

        # Title & identity
        app_name = branding.wordmark(i18n.language())[0]
        if latest:
            self.version_label.setText(f"{app_name} {latest}")
        else:
            self.version_label.setText(app_name)

        meta_parts: list[str] = []
        if self._current_version:
            meta_parts.append(i18n.tr("当前 {v0}", v0=self._current_version))
        if size > 0:
            meta_parts.append(update_notes.format_bytes(size))
        if date:
            # Leading LRM keeps ISO date literal in RTL locales.
            meta_parts.append("\u200e" + date)
        self.meta_label.setText(" · ".join(meta_parts))
        self.meta_label.setVisible(bool(meta_parts))

        # Progress & status block
        received = int(getattr(update, "received", 0) or 0)
        total = int(getattr(update, "total", 0) or 0) or size
        pct = int(received * 100 / total) if total > 0 else 0
        pct = max(0, min(100, pct))

        self.progress_hint.setProperty("alert", "false")
        if state == "downloading":
            self.progress_block.setVisible(True)
            self.progress_status.setVisible(True)
            self.progress_status.setText(i18n.tr("正在下载 {v0}%", v0=pct))
            self.progress_bytes.setVisible(total > 0)
            self.progress_bytes.setText(
                f"{update_notes.format_bytes(received)} / {update_notes.format_bytes(total)}"
                if total > 0 else ""
            )
            self.progress_bar.setVisible(True)
            self.progress_bar.setRange(0, 100 if total > 0 else 0)
            if total > 0:
                self.progress_bar.setValue(pct)
            self.progress_hint.setVisible(True)
            self.progress_hint.setText(i18n.tr("经由 GitHub · 关掉窗口也会继续下载"))
        elif state == "cancelling":
            self.progress_block.setVisible(True)
            self.progress_status.setVisible(True)
            self.progress_status.setText(i18n.tr("正在取消下载…"))
            self.progress_bytes.setVisible(total > 0)
            self.progress_bytes.setText(
                f"{update_notes.format_bytes(received)} / {update_notes.format_bytes(total)}"
                if total > 0 else ""
            )
            self.progress_bar.setVisible(True)
            self.progress_bar.setRange(0, 100)
            self.progress_bar.setValue(pct)
            self.progress_hint.setVisible(True)
            self.progress_hint.setText(i18n.tr("正在停止下载，当前版本不受影响。"))
        elif state == "ready":
            self.progress_block.setVisible(True)
            self.progress_status.setVisible(True)
            self.progress_status.setText(i18n.tr("已下载并验证 100%"))
            self.progress_bytes.setVisible(total > 0)
            self.progress_bytes.setText(
                f"{update_notes.format_bytes(total)} / {update_notes.format_bytes(total)}"
                if total > 0 else ""
            )
            self.progress_bar.setVisible(True)
            self.progress_bar.setRange(0, 100)
            self.progress_bar.setValue(100)
            self.progress_hint.setVisible(True)
            self.progress_hint.setText(i18n.tr("经由 GitHub · 校验通过，重启后安装"))
        elif state in {"download-failed", "failed"}:
            self.progress_block.setVisible(True)
            self.progress_status.setVisible(False)
            self.progress_bytes.setVisible(False)
            self.progress_bar.setVisible(False)
            self.progress_hint.setVisible(True)
            self.progress_hint.setProperty("alert", "true")
            msg = str(getattr(update, "message", "") or i18n.tr("更新下载失败，请重试。"))
            self.progress_hint.setText(msg)
            self.progress_hint.setToolTip(str(getattr(update, "detail", "") or ""))
        elif state == "cancelled":
            self.progress_block.setVisible(True)
            self.progress_status.setVisible(False)
            self.progress_bytes.setVisible(False)
            self.progress_bar.setVisible(False)
            self.progress_hint.setVisible(True)
            self.progress_hint.setText(i18n.tr("下载已取消，可随时重试。"))
        elif state == "newer" and not self._one_click():
            self.progress_block.setVisible(True)
            self.progress_status.setVisible(False)
            self.progress_bytes.setVisible(False)
            self.progress_bar.setVisible(False)
            self.progress_hint.setVisible(True)
            self.progress_hint.setText(i18n.tr("此版本尚未配置应用内更新，可前往 GitHub 下载。"))
        else:
            self.progress_block.setVisible(False)

        self.progress_hint.style().unpolish(self.progress_hint)
        self.progress_hint.style().polish(self.progress_hint)

        # Release notes
        self._render_notes()

        # Footer buttons
        self.secondary_button.setEnabled(True)
        self.primary_button.setEnabled(True)
        self.primary_button.setVisible(True)
        self.secondary_button.setVisible(True)

        if state == "downloading":
            self.secondary_button.setText(i18n.tr("取消下载"))
            self.primary_button.setText(i18n.tr("后台下载"))
        elif state == "cancelling":
            self.secondary_button.setText(i18n.tr("正在取消…"))
            self.secondary_button.setEnabled(False)
            self.primary_button.setText(i18n.tr("后台下载"))
        elif state == "ready":
            self.secondary_button.setText(i18n.tr("稍后重启"))
            self.primary_button.setText(i18n.tr("重启并更新"))
        elif state in {"download-failed", "cancelled"}:
            self.secondary_button.setText(i18n.tr("打开下载页"))
            self.secondary_button.setEnabled(bool(getattr(update, "url", "")))
            if self._one_click():
                self.primary_button.setText(i18n.tr("重试下载"))
            else:
                self.primary_button.setVisible(False)
        elif state == "newer":
            self.secondary_button.setText(i18n.tr("稍后提醒"))
            if self._one_click():
                self.primary_button.setText(i18n.tr("下载并安装"))
            else:
                self.primary_button.setText(i18n.tr("打开下载页"))
                self.primary_button.setEnabled(bool(getattr(update, "url", "")))
        else:
            self.secondary_button.setText(i18n.tr("关闭"))
            if state == "failed":
                self.primary_button.setText(i18n.tr("重试"))
            else:
                self.primary_button.setVisible(False)

    def _open_link(self, url: QUrl) -> None:
        target = url.toString() if isinstance(url, QUrl) else str(url or "")
        if not target:
            return
        from .settings_pages import _open_url
        _open_url(target)

    def _open_release_page(self) -> None:
        url = str(getattr(self.controller, "url", "") or "")
        if url:
            from .settings_pages import _open_url
            _open_url(url)

    def _on_secondary(self) -> None:
        state = str(getattr(self.controller, "state", "idle") or "idle")
        if state == "downloading":
            self.controller.cancel()
        elif state in {"download-failed", "cancelled"}:
            self._open_release_page()
        elif state == "newer":
            version = str(getattr(self.controller, "latest", "") or "")
            if self._on_dismiss is not None and version:
                self._on_dismiss(version)
            self.close()
        else:
            self.close()

    def _on_primary(self) -> None:
        state = str(getattr(self.controller, "state", "idle") or "idle")
        if state in {"downloading", "cancelling"}:
            # Explicit background download: close the window, keep downloading.
            self.close()
        elif state == "ready":
            self.close()
            self.controller.restartRequested.emit()
        elif state in {"download-failed", "cancelled"}:
            self.controller.download()
        elif state == "newer":
            if self._one_click():
                if not getattr(self.controller, "manifest", None):
                    self.close()  # macOS continues in Sparkle's own window
                self.controller.download()
            else:
                self._open_release_page()
        elif state == "failed":
            self.controller.check()
