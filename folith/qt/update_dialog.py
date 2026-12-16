"""Unified Update Dialog for #518 (sidebar pill + Settings → About).

One shared dialog mirrors the application-owned :class:`UpdateController`:
version metadata, Markdown release notes, live download progress, background
download (closing the dialog never cancels it), retry/cancel and restart.
"""
from __future__ import annotations

import html
from typing import Any, Callable, Optional

from PySide6.QtCore import QSize, Qt, QUrl
from PySide6.QtWidgets import (
    QDialog, QFrame, QHBoxLayout, QLabel, QProgressBar, QPushButton,
    QTextBrowser, QVBoxLayout, QWidget,
)

from . import branding, i18n, style as style_module, support, theme as theme_module
from . import update_notes


def _parent_of(widget: Any) -> Any:
    parent = getattr(widget, "parent", None)
    if callable(parent):
        try:
            return parent()
        except Exception:  # noqa: BLE001 - wrapper may be gone
            return None
    return None


def _host_for(widget: Any) -> Any:
    node, seen = widget, set()
    while node is not None and id(node) not in seen:
        seen.add(id(node))
        if hasattr(node, "updates"):
            return node
        node = _parent_of(node)
    window = getattr(widget, "window", None)
    if callable(window):
        try:
            return window()
        except Exception:  # noqa: BLE001
            pass
    return widget


def _home_for(widget: Any) -> Any:
    node, seen = widget, set()
    while node is not None and id(node) not in seen:
        seen.add(id(node))
        home = getattr(node, "home", None)
        if home is not None:
            return home
        node = _parent_of(node)
    return None


class UpdateDialog(QDialog):
    def __init__(self, controller: Any, parent: Optional[QWidget] = None, *,
                 on_later: Optional[Callable[[str], None]] = None) -> None:
        super().__init__(parent)
        self.controller = controller
        self.on_later = on_later
        self._secondary_action = "close"
        self._primary_action = "close"
        self.setObjectName("updateDialog")
        self.setModal(False)
        self.setMinimumWidth(520)
        self.resize(560, 620)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(theme_module.SPACE["lg"], theme_module.SPACE["lg"],
                                  theme_module.SPACE["lg"], theme_module.SPACE["lg"])
        layout.setSpacing(theme_module.SPACE["md"])

        header = QHBoxLayout()
        layout.addLayout(header)
        header.setSpacing(theme_module.SPACE["md"])
        icon_label = QLabel()
        icon_label.setFixedSize(QSize(44, 44))
        icon_label.setPixmap(branding.app_icon().pixmap(QSize(44, 44)))
        header.addWidget(icon_label, 0, Qt.AlignmentFlag.AlignTop)
        titles = QVBoxLayout()
        header.addLayout(titles, 1)
        titles.setSpacing(theme_module.SPACE["xxs"])
        self.title_label = QLabel(i18n.tr('发现新版本'))
        style_module.set_text_role(self.title_label, "card-title")
        titles.addWidget(self.title_label)
        self.version_label = QLabel("")
        style_module.set_text_role(self.version_label, "name")
        titles.addWidget(self.version_label)
        self.metadata_label = QLabel("")
        style_module.set_text_role(self.metadata_label, "meta")
        self.metadata_label.setWordWrap(True)
        titles.addWidget(self.metadata_label)

        self.fallback_label = QLabel("")
        style_module.set_text_role(self.fallback_label, "meta")
        self.fallback_label.setObjectName("hint")
        self.fallback_label.setWordWrap(True)
        self.fallback_label.setVisible(False)
        layout.addWidget(self.fallback_label)

        self.progress_section = QFrame()
        self.progress_section.setObjectName("updateProgressSection")
        progress_layout = QVBoxLayout(self.progress_section)
        progress_layout.setContentsMargins(0, 0, 0, 0)
        progress_layout.setSpacing(theme_module.SPACE["xxs"])
        progress_row = QHBoxLayout()
        progress_layout.addLayout(progress_row)
        self.status_label = QLabel("")
        style_module.set_text_role(self.status_label, "name")
        progress_row.addWidget(self.status_label, 0)
        progress_row.addStretch(1)
        self.progress_label = QLabel("")
        self.progress_label.setObjectName("monoValue")
        style_module.set_text_role(self.progress_label, "meta")
        self.progress_label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        progress_row.addWidget(self.progress_label, 0)
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedHeight(8)
        progress_layout.addWidget(self.progress_bar)
        self.progress_hint = QLabel(i18n.tr('经由 GitHub · 关掉窗口也会继续下载'))
        style_module.set_text_role(self.progress_hint, "meta")
        self.progress_hint.setWordWrap(True)
        progress_layout.addWidget(self.progress_hint)
        self.progress_section.setVisible(False)
        layout.addWidget(self.progress_section)

        self.notes_title = QLabel(i18n.tr('更新说明'))
        style_module.set_text_role(self.notes_title, "label")
        layout.addWidget(self.notes_title)
        self.notes_view = QTextBrowser()
        self.notes_view.setObjectName("updateHighlights")
        self.notes_view.setOpenLinks(False)
        self.notes_view.setOpenExternalLinks(False)
        self.notes_view.setFrameShape(QFrame.Shape.NoFrame)
        self.notes_view.setMinimumHeight(200)
        self.notes_view.anchorClicked.connect(self._open_url)
        layout.addWidget(self.notes_view, 1)

        footer = QHBoxLayout()
        layout.addLayout(footer)
        footer.addStretch(1)
        self.secondary_button = QPushButton("")
        style_module.set_button(self.secondary_button, "secondary", small=True)
        self.secondary_button.clicked.connect(self._run_secondary)
        footer.addWidget(self.secondary_button, 0)
        self.primary_button = QPushButton("")
        style_module.set_button(self.primary_button, "primary", small=True)
        self.primary_button.clicked.connect(self._run_primary)
        footer.addWidget(self.primary_button, 0)
        self.action_button = self.primary_button
        self.cancel_button = self.secondary_button

        changed = getattr(controller, "changed", None)
        if changed is not None and hasattr(changed, "connect"):
            changed.connect(self.refresh)
        self.refresh()

    # -- state projection ------------------------------------------------
    def refresh(self) -> None:
        c = self.controller
        state = str(getattr(c, "state", "") or "idle")
        latest = str(getattr(c, "latest", "") or "")
        current = str((support.about_view() or {}).get("version") or "")
        manifest = getattr(c, "manifest", None)
        manifest = manifest if isinstance(manifest, dict) else None
        url = str(getattr(c, "url", "") or "")
        message = str(getattr(c, "message", "") or "")
        detail = str(getattr(c, "detail", "") or "")
        date = str(getattr(c, "date", "") or "")

        title = i18n.tr('发现新版本') if latest or state != "checking" \
            else i18n.tr('正在检查…')
        self.setWindowTitle(title)
        self.title_label.setText(title)
        self.version_label.setText(f"Folith {latest}" if latest else "")
        self.version_label.setVisible(bool(latest))
        meta = []
        if current:
            meta.append(i18n.tr('当前 {v0}', v0=current))
        if manifest and manifest.get("size"):
            meta.append(support.human_size(manifest.get("size")))
        if date:
            meta.append(date)
        self.metadata_label.setText(" · ".join(meta))
        self.metadata_label.setVisible(bool(meta))

        notes = str(getattr(c, "notes", "") or "")
        rendered = update_notes.markdown_html(notes) if notes else ""
        if not rendered:
            rendered = "<p>" + html.escape(
                i18n.tr('这次发布没有提供更新亮点，可以打开完整更新说明。')) + "</p>"
        self.notes_view.setHtml(rendered)

        progress_states = {"downloading", "cancelling", "ready"}
        show_progress = state in progress_states
        self.progress_section.setVisible(show_progress)
        if show_progress:
            total = int(getattr(c, "total", 0) or (manifest or {}).get("size") or 0)
            received = int(getattr(c, "received", 0) or (total if state == "ready" else 0))
            percent = 100 if state == "ready" else (
                max(0, min(100, round(received * 100 / total))) if total else 0)
            if state == "downloading":
                self.status_label.setText(i18n.tr('正在下载 {v0}%', v0=percent))
            elif state == "cancelling":
                self.status_label.setText(i18n.tr('正在取消下载…'))
            else:
                self.status_label.setText(i18n.tr('更新已下载并验证，重启后安装。'))
            self.progress_label.setText(
                f"{support.human_size(received)} / {support.human_size(total)}" if total else "")
            self.progress_bar.setValue(percent)
            self.progress_hint.setVisible(state in {"downloading", "cancelling"})

        reason = ""
        if state == "checking":
            reason = message
        elif state == "newer" and manifest is None:
            reason = message or i18n.tr('此版本尚未配置应用内更新。')
            if detail and detail not in reason:
                reason = f"{reason} {detail}"
        elif state in {"failed", "download-failed", "cancelled"}:
            reason = message or detail
            if detail and detail not in reason:
                reason = f"{reason} {detail}"
        elif state == "native":
            reason = message
        self.fallback_label.setText(reason)
        self.fallback_label.setVisible(bool(reason) and state not in progress_states)

        self._secondary_action, self._primary_action = "close", "close"
        self.secondary_button.setVisible(True)
        self.secondary_button.setEnabled(True)
        self.primary_button.setEnabled(True)
        in_app = manifest is not None
        if state == "checking":
            self._set_buttons(i18n.tr('稍后'), "later",
                              i18n.tr('正在检查…'), "none", primary_enabled=False)
        elif state in {"downloading", "cancelling"}:
            self._set_buttons(i18n.tr('取消下载'), "cancel",
                              i18n.tr('后台下载'), "background",
                              secondary_enabled=state == "downloading")
        elif state == "ready":
            self._set_buttons(i18n.tr('稍后重启'), "close",
                              i18n.tr('重启并更新'), "restart")
        elif state in {"download-failed", "cancelled"} and in_app:
            self._set_buttons(i18n.tr('打开下载页'), "open_page",
                              i18n.tr('重试下载'), "retry", secondary_enabled=bool(url))
        elif state == "newer" and in_app:
            self._set_buttons(i18n.tr('稍后提醒'), "later",
                              i18n.tr('下载并安装'), "download")
        elif state in {"newer", "failed", "download-failed", "cancelled", "native"}:
            if url:
                self._set_buttons(i18n.tr('稍后提醒'), "later",
                                  i18n.tr('打开下载页'), "open_page")
            else:
                self._set_buttons(i18n.tr('稍后提醒'), "later",
                                  i18n.tr('检查更新'), "check")
        else:
            self._set_buttons(i18n.tr('稍后'), "later",
                              i18n.tr('检查更新'), "check")

    def _set_buttons(self, secondary: str, secondary_action: str,
                     primary: str, primary_action: str, *,
                     secondary_enabled: bool = True,
                     primary_enabled: bool = True) -> None:
        self.secondary_button.setText(secondary)
        self.primary_button.setText(primary)
        self.secondary_button.setEnabled(bool(secondary_enabled))
        self.primary_button.setEnabled(bool(primary_enabled))
        self._secondary_action = secondary_action
        self._primary_action = primary_action

    # -- actions ---------------------------------------------------------
    def _run_primary(self) -> None:
        action = self._primary_action
        c = self.controller
        if action == "cancel":
            c.cancel()
        elif action == "background":
            self.close()
        elif action == "restart":
            signal = getattr(c, "restartRequested", None)
            if signal is not None and hasattr(signal, "emit"):
                signal.emit()
        elif action == "download":
            c.download()
        elif action == "retry":
            c.download()
        elif action == "open_page":
            self._open_url(QUrl(str(getattr(c, "url", "") or "")))
        elif action == "check":
            c.check()
        elif action == "later":
            self._later()
        self.refresh()

    def _run_secondary(self) -> None:
        action = self._secondary_action
        c = self.controller
        if action == "cancel":
            c.cancel()
        elif action == "open_page":
            self._open_url(QUrl(str(getattr(c, "url", "") or "")))
        elif action == "later":
            self._later()
        else:
            self.close()
        self.refresh()

    def _later(self) -> None:
        version = str(getattr(self.controller, "latest", "") or "")
        self.close()
        if self.on_later is not None:
            self.on_later(version)

    def _open_url(self, url: QUrl) -> bool:
        text = url.toString() if isinstance(url, QUrl) else str(url or "")
        if not text:
            return False
        from . import settings_pages
        return bool(settings_pages._open_url(text))


def _dismiss_later(home: Any, version: str) -> None:
    from . import update_pill
    callback = getattr(home, "_update_on_dismiss", None)
    update_pill.hide(home)
    if callback is not None:
        callback(version)


def open_for(parent_widget: Any, controller: Any = None, *,
             view_state: Optional[dict] = None,
             on_later: Optional[Callable[[str], None]] = None) -> UpdateDialog:
    """Open (or re-show) the one shared update dialog for a window."""
    host = _host_for(parent_widget)
    if controller is None:
        controller = getattr(host, "updates", None) or getattr(parent_widget, "updater", None)
    if controller is None:
        raise RuntimeError("no update controller is available")
    home = _home_for(parent_widget) or getattr(host, "home", None)
    if on_later is None and home is not None:
        on_later = lambda version: _dismiss_later(home, version)  # noqa: E731
    existing = getattr(host, "_update_dialog", None)
    dialog = existing
    if dialog is None or getattr(dialog, "controller", None) is not controller:
        dialog = UpdateDialog(controller, host if isinstance(host, QWidget) else None,
                              on_later=on_later)
        try:
            setattr(host, "_update_dialog", dialog)
        except Exception:  # noqa: BLE001
            pass
    elif on_later is not None:
        dialog.on_later = on_later
    if view_state and not str(getattr(controller, "latest", "") or ""):
        version = str(view_state.get("version") or "")
        if version:
            if hasattr(controller, "adopt"):
                controller.adopt(version, view_state.get("url", ""),
                                 view_state.get("notes", ""), view_state.get("date", ""))
            else:
                controller.latest = version
                controller.url = str(view_state.get("url") or "")
                controller.notes = str(view_state.get("notes") or "")
                controller.date = str(view_state.get("date") or "")
                controller.state = "newer"
    ensure = getattr(controller, "ensure_manifest", None)
    if callable(ensure):
        ensure()
    dialog.refresh()
    dialog.show()
    dialog.raise_()
    dialog.activateWindow()
    return dialog
