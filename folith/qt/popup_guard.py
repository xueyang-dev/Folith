"""Foreground guard for transient Qt popup windows (#102).

QMenu, QComboBox's popup list, QToolTip and Folith's own ``Popover``
(``Qt.Popup``) are top-level windows.  Windows keeps them above other
applications even after Folith's main window is covered, deactivated,
minimised, hidden, moved or closed.  One guard installed on QApplication closes
all active popups and hides tooltips when that happens.  QDialogs are
deliberately never touched: they can hold unsaved input and stay owned by their
parent window.

"Foreground" on real platforms is
``QGuiApplication.applicationState() == ApplicationActive``.  Headless
platforms (``offscreen``/``minimal``) and scripted runs have no competing
foreground app and Qt starts them inactive; treating that as background would
make every popup test unable to open.  The guard therefore starts foregrounded
there while still following explicit ``applicationStateChanged`` transitions so
tests can simulate losing and regaining the foreground.

Popovers asked to open while background are not shown; they register their
pending open here and resume when the foreground returns.
"""
from __future__ import annotations

import weakref

from PySide6.QtCore import QEvent, QObject, Qt, Signal
from PySide6.QtWidgets import QApplication, QToolTip, QWidget
from shiboken6 import isValid

from . import bootstrap

#: Bound on the activePopupWidget close loop: closing a nested submenu can make
#: the parent menu the active popup again, but a misbehaving popup that refuses
#: to close must not spin forever.
_MAX_CLOSE_ROUNDS = 32

_HEADLESS_PLATFORMS = frozenset({"offscreen", "minimal"})
_OWNER_EVENTS = (
    QEvent.Type.Move,
    QEvent.Type.Hide,
    QEvent.Type.Close,
    QEvent.Type.WindowStateChange,
)


def _headless(app: QApplication) -> bool:
    return app.platformName() in _HEADLESS_PLATFORMS or bootstrap.automation()


def _is_owner_window(watched) -> bool:
    if not isinstance(watched, QWidget):
        return False
    try:
        if not watched.isWindow():
            return False
        kind = watched.windowType() & Qt.WindowType.WindowType_Mask
    except RuntimeError:
        return False
    # A plain top-level window (MainWindow or a test host), never a popup,
    # tooltip, dialog, tool or sheet.
    return kind == Qt.WindowType.Window


class PopupGuard(QObject):
    """Application-wide popup closer; one instance per QApplication."""

    foregroundChanged = Signal(bool)

    def __init__(self, app: QApplication) -> None:
        super().__init__(app)
        self._app = app
        self._foreground = True if _headless(app) else (
            app.applicationState() == Qt.ApplicationState.ApplicationActive)
        self._pending: "weakref.WeakSet[QWidget]" = weakref.WeakSet()
        app.applicationStateChanged.connect(self._on_application_state_changed)
        app.installEventFilter(self)

    @property
    def foreground(self) -> bool:
        return self._foreground

    def _on_application_state_changed(self, state) -> None:
        self._set_foreground(state == Qt.ApplicationState.ApplicationActive)

    def _set_foreground(self, active: bool) -> None:
        was = self._foreground
        self._foreground = bool(active)
        if not active:
            self.dismiss_transient_windows()
        elif not was:
            self._resume_pending()
            self.foregroundChanged.emit(True)

    def eventFilter(self, watched, event) -> bool:  # noqa: N802 - Qt naming
        kind = event.type()
        if kind not in _OWNER_EVENTS:
            return False
        if not _is_owner_window(watched):
            return False
        if kind == QEvent.Type.WindowStateChange and not (
                watched.windowState() & Qt.WindowState.WindowMinimized):
            return False
        self.dismiss_transient_windows()
        return False

    def defer(self, popover) -> None:
        """Remember a Popover whose open was refused in the background."""
        self._pending.add(popover)

    def forget(self, popover) -> None:
        self._pending.discard(popover)

    def _resume_pending(self) -> None:
        pending = list(self._pending)
        self._pending.clear()
        for popover in pending:
            if not isValid(popover):
                continue
            try:
                popover._resume_pending_open()  # noqa: SLF001 - same-package seam
            except (RuntimeError, AttributeError):
                continue

    def dismiss_transient_windows(self) -> None:
        """Close active popups (nested menus included) and hide tooltips now."""
        app = self._app
        QToolTip.hideText()
        # QToolTip.hideText() is a no-op on the offscreen platform (and may race
        # the native hatch elsewhere); hiding the visible ToolTip labels makes
        # loss of focus deterministic.
        for widget in list(app.topLevelWidgets()):
            try:
                if not widget.isVisible():
                    continue
                kind = widget.windowType() & Qt.WindowType.WindowType_Mask
                if kind == Qt.WindowType.ToolTip:
                    widget.hide()
            except RuntimeError:
                continue

        seen: set[int] = set()
        for _ in range(_MAX_CLOSE_ROUNDS):
            popup = app.activePopupWidget()
            if popup is None or id(popup) in seen:
                break
            seen.add(id(popup))
            self._dismiss(popup)

        # Fallback for a visible Qt.Popup that is not reported as the active
        # popup (for example a Popover whose owner was hidden mid-show).
        for widget in list(app.topLevelWidgets()):
            if id(widget) in seen:
                continue
            try:
                if not widget.isVisible():
                    continue
                kind = widget.windowType() & Qt.WindowType.WindowType_Mask
                if kind == Qt.WindowType.Popup:
                    self._dismiss(widget)
            except RuntimeError:
                continue

    @staticmethod
    def _dismiss(popup) -> None:
        try:
            dismiss = getattr(popup, "dismiss_immediately", None)
            if callable(dismiss):
                dismiss()
            else:
                popup.close()
        except RuntimeError:
            pass


def install(app: QApplication | None = None) -> "PopupGuard | None":
    """Install the single guard on ``app`` (idempotent)."""
    app = app if app is not None else QApplication.instance()
    if app is None:
        return None
    existing = getattr(app, "_folith_popup_guard", None)
    if existing is not None:
        try:
            if isValid(existing):
                return existing
        except RuntimeError:
            pass
    guard = PopupGuard(app)
    app._folith_popup_guard = guard
    return guard


def guard(app: QApplication | None = None) -> "PopupGuard | None":
    """Return the installed guard, installing it on first use."""
    app = app if app is not None else QApplication.instance()
    if app is None:
        return None
    existing = getattr(app, "_folith_popup_guard", None)
    if existing is not None:
        try:
            if isValid(existing):
                return existing
        except RuntimeError:
            pass
    return install(app)


def is_foreground(app: QApplication | None = None) -> bool:
    """Whether Folith may show proactive popovers right now."""
    current = guard(app)
    return True if current is None else current.foreground
