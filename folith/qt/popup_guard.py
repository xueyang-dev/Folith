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

Popovers asked to open while the app is backgrounded, or while their owner
window is minimised/hidden or the anchor is hidden, are not shown; they
register their pending open here and resume once both the foreground and the
owner/anchor availability return.  Minimising or hiding an owner preserves
pending requests for that restore; closing the owner drops them.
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
    QEvent.Type.Show,
    QEvent.Type.Hide,
    QEvent.Type.Close,
    QEvent.Type.WindowStateChange,
)


def _headless(app: QApplication | None = None) -> bool:
    app = app if app is not None else QApplication.instance()
    if app is None:
        return True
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


def owner_available(anchor) -> bool:
    """Whether a Popover may be shown for ``anchor`` right now.

    The anchor must be visible and its top-level window visible and not
    minimised.  A never-shown headless test host (some component tests build a
    HomeView without calling ``show()``) counts as available; an explicitly
    hidden or minimised window does not.
    """
    if not isinstance(anchor, QWidget):
        return False
    try:
        if not isValid(anchor):
            return False
        window = anchor.window()
        if window is None or not isValid(window):
            return False
        if window.isMinimized() or (
                window.windowState() & Qt.WindowState.WindowMinimized):
            return False
        if not window.isVisible():
            if not _headless() or window.testAttribute(
                    Qt.WidgetAttribute.WA_WState_ExplicitShowHide):
                return False
            return not anchor.isHidden()
        return bool(anchor.isVisible())
    except RuntimeError:
        return False


class PopupGuard(QObject):
    """Application-wide popup closer; one instance per QApplication."""

    foregroundChanged = Signal(bool)

    def __init__(self, app: QApplication) -> None:
        super().__init__(app)
        self._app = app
        self._foreground = True if _headless(app) else (
            app.applicationState() == Qt.ApplicationState.ApplicationActive)
        self._pending: "weakref.WeakSet[QWidget]" = weakref.WeakSet()
        self._popovers: "weakref.WeakSet[QWidget]" = weakref.WeakSet()
        self._tooltips: "set[QWidget]" = set()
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
        if kind in (QEvent.Type.Show, QEvent.Type.Hide) and isinstance(watched, QWidget):
            try:
                if (watched.windowType() & Qt.WindowType.WindowType_Mask
                        ) == Qt.WindowType.ToolTip:
                    if kind == QEvent.Type.Show:
                        self._tooltips.add(watched)
                    else:
                        self._tooltips.discard(watched)
                    return False
            except RuntimeError:
                pass
        if kind not in _OWNER_EVENTS:
            return False
        if not _is_owner_window(watched):
            return False
        if kind == QEvent.Type.WindowStateChange:
            if watched.windowState() & Qt.WindowState.WindowMinimized:
                self.dismiss_transient_windows()
            else:
                self._resume_pending()
            return False
        if kind == QEvent.Type.Show:
            self._resume_pending()
            return False
        if kind == QEvent.Type.Close:
            self.dismiss_transient_windows()
            self._drop_pending_for(watched)
            return False
        # Move / Hide: close visible popups.  Hide preserves pending requests so
        # a tip/update popover can reappear when the window is restored.
        self.dismiss_transient_windows()
        return False

    def defer(self, popover) -> None:
        """Remember a Popover whose open was refused in the background."""
        self._pending.add(popover)

    def forget(self, popover) -> None:
        self._pending.discard(popover)

    def track_popover(self, popover) -> None:
        self._popovers.add(popover)

    def untrack_popover(self, popover) -> None:
        self._popovers.discard(popover)

    def _resume_pending(self) -> None:
        for popover in list(self._pending):
            if not isValid(popover):
                self._pending.discard(popover)
                continue
            try:
                popover._resume_pending_open()  # noqa: SLF001 - same-package seam
            except (RuntimeError, AttributeError):
                continue

    def _drop_pending_for(self, owner) -> None:
        """Drop pending popovers owned by a closing window; other owners stay."""
        for popover in list(self._pending):
            if not isValid(popover):
                self._pending.discard(popover)
                continue
            try:
                pending_owner = popover._pending_owner()  # noqa: SLF001
            except (RuntimeError, AttributeError):
                pending_owner = None
            if pending_owner is None or pending_owner is owner:
                popover._forget_pending_open()  # noqa: SLF001

    def dismiss_transient_windows(self) -> None:
        """Close active popups (nested menus included) and hide tooltips now."""
        app = self._app
        QToolTip.hideText()
        # QToolTip.hideText() is a no-op on the offscreen platform (and may race
        # the native hatch elsewhere); hide tracked ToolTip labels directly.
        tooltips, self._tooltips = list(self._tooltips), set()
        for widget in tooltips:
            try:
                if isValid(widget) and widget.isVisible():
                    widget.hide()
            except RuntimeError:
                pass

        seen: set[int] = set()
        for _ in range(_MAX_CLOSE_ROUNDS):
            popup = app.activePopupWidget()
            if popup is None or id(popup) in seen:
                break
            seen.add(id(popup))
            self._dismiss(popup)

        for popover in list(self._popovers):
            if id(popover) in seen:
                continue
            if not isValid(popover):
                self._popovers.discard(popover)
                continue
            seen.add(id(popover))
            self._dismiss(popover)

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
