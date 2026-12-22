"""Sidebar update notice card and release popover (#518).

The bottom-left reminder card is intentionally lightweight: when a newer stable
release is found, it appears above the Settings row with:
- version title + an inline ``×`` close button to dismiss this version;
- a ``查看详情`` action that expands the full :class:`UpdateDialog` (or the
  compact highlights popover when no dialog callback is wired);
- a ``开始更新`` / ``重启更新`` action that kicks off download or restart
  directly without forcing a modal window open.

All persistence lives in :class:`folith.qt.update_notice.UpdateNotice`; this
module only renders the card and delegates decisions through callbacks.
"""
from __future__ import annotations

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QProgressBar, QPushButton, QSizePolicy,
    QTextBrowser, QToolButton, QVBoxLayout, QWidget,
)

from . import i18n, icons, motion, style as style_module, theme as theme_module, update_notes


class UpdateNoticeCard(QFrame):
    """Compact, refined bottom-left update reminder card (API-compatible with the legacy pill)."""

    def __init__(self, *, on_detail, on_action, on_close, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("updatePill")
        self.setVisible(False)
        self._on_detail = on_detail
        self._on_action = on_action
        self._on_close = on_close
        self._full_text = ""

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 9, 10, 9)
        root.setSpacing(8)

        # Top row: crisp icon + title + version badge + stretch + subtle "×" close
        top = QHBoxLayout()
        root.addLayout(top)
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(6)

        self.icon_label = QLabel()
        self.icon_label.setObjectName("updateCardIcon")
        self.icon_label.setFixedSize(QSize(14, 14))
        self.icon_label.setPixmap(icons.icon("sparkles", 14, "accent").pixmap(QSize(14, 14)))
        top.addWidget(self.icon_label, 0, Qt.AlignmentFlag.AlignVCenter)

        self.title_label = QLabel("")
        self.title_label.setObjectName("updateCardTitle")
        self.title_label.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        top.addWidget(self.title_label, 0, Qt.AlignmentFlag.AlignVCenter)

        self.version_badge = QLabel("")
        self.version_badge.setObjectName("updateCardVersion")
        self.version_badge.setVisible(False)
        top.addWidget(self.version_badge, 0, Qt.AlignmentFlag.AlignVCenter)

        top.addStretch(1)

        self.pct_label = QLabel("")
        self.pct_label.setObjectName("updateCardPct")
        self.pct_label.setVisible(False)
        top.addWidget(self.pct_label, 0, Qt.AlignmentFlag.AlignVCenter)

        self.close_button = QToolButton()
        self.close_button.setObjectName("updateCardClose")
        self.close_button.setIcon(icons.icon("x", 12, "text-muted"))
        self.close_button.setIconSize(QSize(12, 12))
        self.close_button.setFixedSize(QSize(20, 20))
        self.close_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.close_button.setToolTip(i18n.tr("关闭提示"))
        self.close_button.setAccessibleName(i18n.tr("关闭提示"))
        self.close_button.clicked.connect(on_close)
        top.addWidget(self.close_button, 0, Qt.AlignmentFlag.AlignVCenter)

        # Smooth 4px progress bar (only visible while downloading / cancelling)
        self.progress_bar = QProgressBar()
        self.progress_bar.setObjectName("updateCardProgress")
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setFixedHeight(4)
        self.progress_bar.setVisible(False)
        root.addWidget(self.progress_bar)

        # Bottom row: either balanced 50/50 buttons ("查看详情" | "开始更新")
        # or downloading metadata ("82.0 / 274.5 MB" + "查看详情").
        self._actions_layout = QHBoxLayout()
        root.addLayout(self._actions_layout)
        self._actions_layout.setContentsMargins(0, 0, 0, 0)
        self._actions_layout.setSpacing(6)

        self.meta_label = QLabel("")
        self.meta_label.setObjectName("updateCardMeta")
        self.meta_label.setVisible(False)
        self._actions_layout.addWidget(self.meta_label, 1, Qt.AlignmentFlag.AlignVCenter)

        self.detail_button = QPushButton(i18n.tr("查看详情"))
        style_module.set_button(self.detail_button, "secondary", small=True)
        self.detail_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.detail_button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.detail_button.clicked.connect(on_detail)
        self._actions_layout.addWidget(self.detail_button, 1)

        self.action_button = QPushButton(i18n.tr("开始更新"))
        style_module.set_button(self.action_button, "secondary", small=True)
        self.action_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.action_button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.action_button.clicked.connect(on_action)
        self._actions_layout.addWidget(self.action_button, 1)

    def set_header(self, title: str, *, version: str = "", icon_name: str = "sparkles",
                   icon_tone: str = "accent", pct_text: str = "") -> None:
        self.icon_label.setPixmap(icons.icon(icon_name, 14, icon_tone).pixmap(QSize(14, 14)))
        self.title_label.setText(title)
        self.version_badge.setText(version)
        self.version_badge.setVisible(bool(version))
        self.pct_label.setText(pct_text)
        self.pct_label.setVisible(bool(pct_text))
        parts = [p for p in (title, version, pct_text) if p]
        self._full_text = " ".join(parts)

    def set_compact_link_mode(self, link_mode: bool) -> None:
        """Switch bottom row between equal 50/50 buttons and meta + inline link."""
        style_module.set_button(self.detail_button, "plain" if link_mode else "secondary", small=True)
        self.detail_button.setSizePolicy(
            QSizePolicy.Policy.Fixed if link_mode else QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Fixed,
        )
        self._actions_layout.setStretch(0, 1 if link_mode else 0)
        self._actions_layout.setStretch(1, 0 if link_mode else 1)
        self._actions_layout.setStretch(2, 0 if link_mode else 1)

    # -- Compatibility helpers for callers/tests expecting a QToolButton pill --
    def text(self) -> str:
        return self._full_text or self.title_label.text()

    def setText(self, text: str) -> None:
        self.title_label.setText(text)
        self.version_badge.setVisible(False)
        self.pct_label.setVisible(False)
        self._full_text = text

    def click(self) -> None:
        self._on_detail()


def create_pill(on_click, *, on_action=None, on_close=None) -> UpdateNoticeCard:
    return UpdateNoticeCard(
        on_detail=on_click,
        on_action=on_action or on_click,
        on_close=on_close or (lambda: None),
    )


def install(view, footer_layout) -> None:
    """Create the compact reminder card (hidden) above the settings row."""
    view._update_state = {"version": "", "url": "", "notes": "", "date": ""}
    view._update_popover = None
    view._update_on_dismiss = None
    view._update_on_open = None
    view._update_on_action = None
    view._update_motion = motion.Motion(view)
    view.update_pill = create_pill(
        lambda: _on_detail_clicked(view),
        on_action=lambda: _on_action_clicked(view),
        on_close=lambda: dismiss(view),
    )
    # Directly above the settings row (the privacy control stays above it).
    footer_layout.insertWidget(max(0, footer_layout.count() - 1), view.update_pill)


def _on_detail_clicked(view) -> None:
    on_open = getattr(view, "_update_on_open", None)
    if on_open is not None:
        on_open()
        return
    toggle(view)


def _on_action_clicked(view) -> None:
    on_action = getattr(view, "_update_on_action", None)
    if on_action is not None:
        on_action()
        return
    if getattr(view, "_update_on_open", None) is not None:
        view._update_on_open()
        return
    open_release(view)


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
         on_dismiss=None, on_open=None, on_action=None) -> None:
    """Show the compact bottom-left reminder card for one release."""
    view._update_state = {"version": str(version or ""), "url": str(url or ""),
                          "notes": update_notes.highlights(notes),
                          "date": str(date or "")}
    view._update_on_dismiss = on_dismiss
    view._update_on_open = on_open
    view._update_on_action = on_action
    card = view.update_pill
    was_hidden = card.isHidden()
    card.set_header(i18n.tr("发现新版本"), version=str(version or ""),
                    icon_name="sparkles", icon_tone="accent")
    card.setToolTip(i18n.tr("发现新版本 {v0}", v0=version))
    card.close_button.setVisible(True)
    card.progress_bar.setVisible(False)
    card.meta_label.setVisible(False)
    card.set_compact_link_mode(False)
    card.detail_button.setText(i18n.tr("查看详情"))
    card.detail_button.setVisible(True)
    card.action_button.setText(i18n.tr("开始更新"))
    card.action_button.setVisible(True)
    card.setVisible(True)
    if was_hidden:
        # Subtle entrance; Motion jumps straight to the end under reduced motion.
        view._update_motion.reveal("updatePill", card)
    if view._update_popover is not None:
        view._update_popover.close()


def set_status_text(
    view,
    text: str,
    *,
    on_open=None,
    on_action=None,
    progress: int | None = None,
    meta: str = "",
    action_text: str = "",
    icon_name: str | None = None,
    icon_tone: str | None = None,
    dismissible: bool = False,
) -> None:
    """Update the compact card for live background download / ready / error states."""
    card = getattr(view, "update_pill", None)
    if card is None:
        return
    if on_open is not None:
        view._update_on_open = on_open
    if on_action is not None:
        view._update_on_action = on_action
    was_hidden = card.isHidden()
    if progress is not None:
        pct = max(0, min(100, int(progress)))
        card.set_header(i18n.tr("正在下载更新"), icon_name="download",
                        icon_tone="accent", pct_text=f"{pct}%")
        card.progress_bar.setRange(0, 100)
        card.progress_bar.setValue(pct)
        card.progress_bar.setVisible(True)
    else:
        resolved_icon = icon_name or ("check-circle" if action_text else "download")
        resolved_tone = icon_tone or ("success" if action_text else "accent")
        card.set_header(text, icon_name=resolved_icon, icon_tone=resolved_tone)
        card.progress_bar.setVisible(False)
    card.setToolTip(text)
    card.close_button.setVisible(dismissible)
    card.meta_label.setText(meta)
    card.meta_label.setVisible(bool(meta))
    card.detail_button.setText(i18n.tr("查看详情"))
    card.detail_button.setVisible(True)
    if action_text:
        card.set_compact_link_mode(False)
        card.action_button.setText(action_text)
        card.action_button.setVisible(True)
    else:
        card.set_compact_link_mode(True)
        card.action_button.setVisible(False)
    card.setVisible(True)
    if was_hidden and getattr(view, "_update_motion", None) is not None:
        view._update_motion.reveal("updatePill", card)


def hide(view) -> None:
    """Remove the card (dismissed, or the window is going away)."""
    pill = getattr(view, "update_pill", None)
    if pill is not None:
        pill.setVisible(False)
    popover = getattr(view, "_update_popover", None)
    if popover is not None:
        popover.close()


def toggle(view) -> None:
    pill = getattr(view, "update_pill", None)
    if pill is None or pill.isHidden():
        return
    popover = _ensure_popover(view)
    if popover.isVisible():
        popover.close()
        return
    _refresh(view)
    popover.open_at(pill, align="left")


def dismiss(view) -> None:
    """「× / 稍后」: hide this version and remember the decision."""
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
