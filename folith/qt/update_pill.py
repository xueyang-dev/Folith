"""Sidebar update pill and its release popover (#518).

The pill is only a signpost: it appears when the launch check (or a manual
check) found a newer stable release, and expanding it shows the release's
highlights plus a link to the full notes.  All state lives in
:class:`folith.qt.update_notice.UpdateNotice`; this module only renders it and
hands the "Later" decision back through the callback it was given.
"""
from __future__ import annotations

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QPushButton, QTextBrowser, QToolButton, QVBoxLayout, QWidget,
)

from . import i18n, motion, style as style_module, theme as theme_module, update_notes


def create_pill(on_click) -> QToolButton:
    pill = QToolButton()
    pill.setObjectName("updatePill")
    pill.setVisible(False)
    pill.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
    pill.setCursor(Qt.CursorShape.PointingHandCursor)
    pill.clicked.connect(on_click)
    return pill


def install(view, footer_layout) -> None:
    """Create the pill (hidden) and place it above the settings row."""
    view._update_state = {"version": "", "url": "", "notes": "", "date": ""}
    view._update_popover = None
    view._update_on_dismiss = None
    view._update_motion = motion.Motion(view)
    view.update_pill = create_pill(lambda: toggle(view))
    # Directly above the settings row (the privacy control stays above it).
    footer_layout.insertWidget(max(0, footer_layout.count() - 1), view.update_pill)


def _ensure_popover(view):
    """Build the popover once; its labels are refreshed on every open."""
    if view._update_popover is not None:
        return view._update_popover
    from . import components

    body = QWidget()
    layout = QVBoxLayout(body)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(theme_module.SPACE["sm"])

    date_label = QLabel("")
    date_label.setObjectName("hint")
    date_label.setVisible(False)
    notes = QTextBrowser()
    notes.setObjectName("updateHighlights")
    notes.setOpenExternalLinks(False)
    notes.setReadOnly(True)
    notes.setFrameShape(QFrame.Shape.NoFrame)
    notes.setMinimumHeight(150)
    layout.addWidget(date_label)
    layout.addWidget(notes, 1)

    actions = QHBoxLayout()
    actions.setContentsMargins(0, 0, 0, 0)
    actions.setSpacing(theme_module.SPACE["sm"])
    link = QPushButton(i18n.tr("查看完整更新说明"))
    style_module.set_button(link, "plain")
    from . import icons
    link.setIcon(icons.icon("external-link", 14, "accent"))
    link.clicked.connect(lambda: open_release(view))
    later = QPushButton(i18n.tr("稍后"))
    style_module.set_button(later, "secondary", small=True)
    later.clicked.connect(lambda: dismiss(view))
    actions.addWidget(link)
    actions.addStretch(1)
    actions.addWidget(later)
    layout.addLayout(actions)

    view._update_date_label = date_label
    view._update_notes_view = notes
    view._update_link_button = link
    view._update_later_button = later
    view._update_popover = components.Popover(
        i18n.tr("发现新版本 {v0}", v0=""), body, view, size=QSize(420, 330))
    return view._update_popover


def _refresh(view) -> None:
    state = view._update_state or {}
    version = str(state.get("version") or "")
    popover = view._update_popover
    if popover is not None:
        popover.title_label.setText(i18n.tr("发现新版本 {v0}", v0=version))
    date = str(state.get("date") or "")
    # An ISO date in an RTL paragraph is reordered by the bidi algorithm
    # (2026-12-10 → 10-12-2026); a leading LRM keeps it literal.
    view._update_date_label.setText(
        i18n.tr("发布于 {v0}", v0="\u200e" + date) if date else "")
    view._update_date_label.setVisible(bool(date))
    view._update_notes_view.setPlainText(
        str(state.get("notes") or i18n.tr("这次发布没有提供更新亮点，可以打开完整更新说明。")))
    view._update_link_button.setEnabled(bool(state.get("url")))


def show(view, version: str, url: str, notes: str = "", *, date: str = "",
         on_dismiss=None) -> None:
    """Show the pill for one release; ``on_dismiss(version)`` persists 「稍后」."""
    view._update_state = {"version": str(version or ""), "url": str(url or ""),
                          "notes": update_notes.highlights(notes),
                          "date": str(date or "")}
    view._update_on_dismiss = on_dismiss
    was_hidden = view.update_pill.isHidden()
    view.update_pill.setText(i18n.tr("发现新版本 {v0}", v0=version))
    view.update_pill.setToolTip(view.update_pill.text())
    view.update_pill.setVisible(True)
    if was_hidden:
        # Subtle entrance; Motion jumps straight to the end under reduced motion.
        view._update_motion.reveal("updatePill", view.update_pill)
    if view._update_popover is not None:
        view._update_popover.close()


def hide(view) -> None:
    """Remove the pill (dismissed, or the window is going away)."""
    pill = getattr(view, "update_pill", None)
    if pill is not None:
        pill.setVisible(False)
    popover = getattr(view, "_update_popover", None)
    if popover is not None:
        popover.close()


def show_progress(view, version: str, state: str, received: int = 0,
                  total: int = 0) -> None:
    """Reflect an active download/ready state on the sidebar indicator."""
    pill = getattr(view, "update_pill", None)
    if pill is None or pill.isHidden():
        return
    version = str(version or (view._update_state or {}).get("version") or "")
    base = i18n.tr("可更新 {v0}", v0=version)
    if state == "downloading":
        percent = max(0, min(100, round(int(received or 0) * 100 / int(total))))
        text = f"{base} · {percent}%" if total else base
    elif state == "cancelling":
        text = f"{base} · …"
    elif state == "ready":
        text = f"{base} · ✓"
    elif state == "reset":
        text = i18n.tr("发现新版本 {v0}", v0=version)
    else:
        text = base
    pill.setText(text)
    pill.setToolTip(text)


def toggle(view) -> None:
    pill = getattr(view, "update_pill", None)
    if pill is None or pill.isHidden():
        return
    try:
        owner = view.window()
    except Exception:  # noqa: BLE001 - detached test view
        owner = None
    controller = getattr(owner, "updates", None)
    if controller is not None:
        from . import update_dialog
        state = getattr(view, "_update_state", {}) or {}

        def _later(version: str) -> None:
            callback = getattr(view, "_update_on_dismiss", None)
            hide(view)
            if callback is not None:
                callback(version)

        update_dialog.open_for(owner, controller, view_state=state, on_later=_later)
        return
    popover = _ensure_popover(view)
    if popover.isVisible():
        popover.close()
        return
    _refresh(view)
    popover.open_at(pill, align="left")


def dismiss(view) -> None:
    """「稍后」: hide this version and remember the decision."""
    version = str((view._update_state or {}).get("version") or "")
    callback = view._update_on_dismiss
    hide(view)
    if callback is not None:
        callback(version)


def open_release(view) -> bool:
    """Open the full release notes through the shared external-link guard."""
    url = str((view._update_state or {}).get("url") or "")
    if not url:
        return False
    from .settings_pages import _open_url
    return _open_url(url)
