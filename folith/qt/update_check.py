"""Background update check wiring for the main window (#518/#622)."""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

from . import i18n, support, update_notes, update_notice, update_pill

#: Explicit off switch for scripted runs and soak loops.
DISABLE_ENV = "FOLITH_DISABLE_UPDATE_CHECK"
#: Any non-interactive launcher sets this; nobody is there to read a pill.
NONINTERACTIVE_ENV = "FOLITH_QT_NONINTERACTIVE"

#: Values that explicitly *allow* the check (needed for controlled tests).
_ALLOW_TOKENS = {"0", "false", "no", "off"}
#: Values that explicitly disable it; anything unrecognised also disables
#: (fail-safe: a typo must not silently turn network access on).
_DISABLE_TOKENS = {"1", "true", "yes", "on"}


def requested() -> bool | None:
    """Parse ``FOLITH_DISABLE_UPDATE_CHECK``.

    * unset / empty  -> ``None`` (default: enabled in an interactive launch);
    * ``0/false/no/off`` -> ``False`` (explicitly allowed);
    * anything else   -> ``True`` (disabled; unknown values fail safe).
    """
    raw = os.environ.get(DISABLE_ENV)
    if raw is None or not raw.strip():
        return None
    token = raw.strip().lower()
    if token in _ALLOW_TOKENS:
        return False
    return True


def scripted_context() -> bool:
    """True for non-interactive entry points that can build a real window.

    Covers ``--smoke`` / ``--selftest`` invocations of ``qt_client.py`` and the
    repo scripts under ``scripts/`` (soak drivers, desktop/startup probes,
    evidence generators).  Those may deliberately clear the non-interactive
    marker (to drive native dialogs) or inherit ``FOLITH_DISABLE_UPDATE_CHECK=0``,
    so a central check is the only reliable place.
    """
    if os.environ.get("FOLITH_SELFTEST"):
        return True
    if os.environ.get(NONINTERACTIVE_ENV):
        return True
    if "PYTEST_CURRENT_TEST" in os.environ:
        return True
    argv = list(getattr(sys, "argv", []) or [])
    if not argv:
        return False
    flags = {str(arg).split("=", 1)[0] for arg in argv[1:]}
    try:
        entry = Path(argv[0]).resolve()
    except (OSError, ValueError):
        entry = Path(str(argv[0]))
    if entry.parent.name in {"scripts", "tests"}:
        return True
    if entry.name in {"qt_client.py", "qt_client"} and flags & {"--smoke", "--selftest"}:
        return True
    return "pytest" in entry.name


def environment_disabled() -> bool:
    """The explicit/scripted gates, without the user's launch preference.

    ``sync_controller`` uses this one: the preference switches off the
    *automatic launch* check only, while an About-page manual check must still
    mirror its result into the pill and the cache (CX-16) exactly as it does
    when the preference is on.
    """
    return requested() is True or scripted_context()


def disabled() -> bool:
    """The single gate every launch entry consults: check for updates now?

    An explicit ``0/false`` allows the check only for interactive launches; a
    scripted context always disables it.  This keeps smoke runs independent of
    whatever disable value the caller happens to inherit.  The user's
    "Check for updates on launch" preference (#518, on by default) is the last
    word: turning it off needs no environment variable.
    """
    if environment_disabled():
        return True
    from . import preferences
    return not preferences.update_check_on_launch()


def scripted_entry(kind: str = "") -> None:
    """Only switch OFF the launch update check for a scripted entry.

    CX-114: this helper expresses exactly one thing — "do not check for updates
    at startup".  It must NOT touch ``FOLITH_QT_NONINTERACTIVE``,
    ``FOLITH_SELFTEST`` or any dialog/automation marker: launchers own those and
    some evidence scripts deliberately keep real modal interaction (e.g.
    ``term_workflow_evidence.py`` clears the non-interactive flag to drive
    dialogs).  Forcing the update-disable flag is enough — ``requested()`` is
    read first in :func:`disabled`, so an inherited ``=0`` cannot re-enable it.
    ``kind`` is documentation only.
    """
    os.environ[DISABLE_ENV] = "1"


def _notice(window: Any) -> update_notice.UpdateNotice:
    return update_notice.UpdateNotice(Path(window.paths.data_dir) / "updates")


def start(window: Any, runner: Any, *, notice=None) -> None:
    """Kick off one non-blocking launch check; results go to the sidebar pill.

    Must run *after* ``window.home`` exists: both the cache-hit path and the
    background callback update a widget owned by HomeView (CX-16: showing before
    HomeView construction made a warm-cache launch fail).
    """
    if disabled():
        return
    # CX-101: Privacy Mode is decided before any cached notice is displayed —
    # a warm cache must not surface a pill that the mode says must stay local.
    from folith import privacy_mode
    if privacy_mode.privacy_mode_blocks("update_check"):
        return
    seen = notice or _notice(window)
    version = str(support.about_view().get("version") or "")
    if seen.cached(version):
        _present_launch_notice(window, seen)
        return
    if seen.fresh():
        return  # fresh "current"/"failed": nothing to show, no request

    def work():
        return seen.check(version)

    def done(found: bool) -> None:
        if found:
            _present_launch_notice(window, seen)

    runner.submit(work, on_done=done, label="update-check")


def _present_launch_notice(window: Any, notice) -> None:
    from folith import privacy_mode
    if privacy_mode.privacy_mode_blocks("update_check"):
        return
    _show(window, notice)
    controller = getattr(window, "updates", None)
    if controller is None:
        return
    from . import preferences
    if not preferences.update_auto_download():
        return
    from folith.desktop import updates as desktop_updates
    if not desktop_updates.windows_available():
        return
    raw_notes = getattr(notice, "raw_notes", "") or getattr(notice, "notes", "")
    controller.seed_from_notice(
        notice.latest,
        getattr(notice, "url", ""),
        raw_notes,
        date=getattr(notice, "date", ""),
        auto_download=True,
    )


def open_dialog(window: Any, *, notice=None, seed: bool = True):
    """Open or focus the dedicated UpdateDialog for ``window.updates`` (#518)."""
    controller = getattr(window, "updates", None)
    if controller is None:
        return None
    if seed and notice is not None and getattr(notice, "latest", ""):
        raw_notes = getattr(notice, "raw_notes", "") or getattr(notice, "notes", "")
        controller.seed_from_notice(
            notice.latest,
            getattr(notice, "url", ""),
            raw_notes,
            date=getattr(notice, "date", ""),
        )
    dialog = getattr(window, "_update_dialog", None)
    if dialog is None:
        from .update_dialog import UpdateDialog
        parent = window if hasattr(window, "winId") else None
        dialog = UpdateDialog(controller, parent=parent)
        window._update_dialog = dialog

    def _dismiss_from_dialog(version: str) -> None:
        home = getattr(window, "home", None)
        if home is not None:
            update_pill.hide(home)
        if notice is not None:
            _dismiss(notice, version)

    dialog.set_on_dismiss(_dismiss_from_dialog)
    dialog.present()
    return dialog


def start_update(window: Any, *, notice=None):
    """Kick off update directly from the bottom-left reminder card (#518).

    - When a verified package is ready, emits ``restartRequested``.
    - When a signed manifest is ready (or available on Windows), downloads in
      the background without forcing the full dialog open.
    - Otherwise opens :class:`UpdateDialog` so the user sees the reason and
      fallback download link.
    """
    controller = getattr(window, "updates", None)
    if controller is None:
        home = getattr(window, "home", None)
        if home is not None:
            update_pill.open_release(home)
        return None
    state = str(getattr(controller, "state", "") or "")
    if state == "ready":
        controller.restartRequested.emit()
        return None
    if state in {"downloading", "cancelling"}:
        return open_dialog(window, notice=notice)
    if getattr(controller, "manifest", None):
        controller.download()
        return None
    from folith.desktop import updates as desktop_updates
    if state == "native" and desktop_updates.macos_available():
        controller.check()  # brings Sparkle's own window back
        return None
    if notice is not None and getattr(notice, "latest", ""):
        raw_notes = getattr(notice, "raw_notes", "") or getattr(notice, "notes", "")
        if desktop_updates.windows_available() or desktop_updates.macos_available():
            controller.seed_from_notice(
                notice.latest,
                getattr(notice, "url", ""),
                raw_notes,
                date=getattr(notice, "date", ""),
                auto_download=True,
                explicit_download=True,
                on_manifest_error=lambda: open_dialog(window, notice=notice, seed=False),
            )
            return None
    return open_dialog(window, notice=notice)


def _show(window: Any, notice) -> None:
    home = getattr(window, "home", None)
    if home is None:  # window torn down before the callback arrived
        return
    has_controller = getattr(window, "updates", None) is not None
    on_open = (lambda: open_dialog(window, notice=notice)) if has_controller else None
    on_action = (lambda: start_update(window, notice=notice)) if has_controller else None
    update_pill.show(home, notice.latest, notice.url, notice.notes,
                     date=getattr(notice, "date", ""),
                     on_dismiss=lambda version: _dismiss(notice, version),
                     on_open=on_open,
                     on_action=on_action)


def _dismiss(notice, version: str) -> None:
    """「稍后」 persisted by the notice (the pill hides itself)."""
    notice.dismiss(version)


def sync_controller(window: Any, controller: Any, *, notice=None) -> None:
    """Mirror the Settings "check for updates" result into the sidebar pill.

    The About page keeps its own status line; the pill is the same truth in the
    sidebar (CX-16: ``show_manual_result`` had no production caller).  A newer
    result is also remembered so the next launch needs no request.  Active
    background downloads and ready-to-restart states also keep the pill visible
    so closing the update dialog never loses the entry point.
    """
    if environment_disabled():
        return
    seen = notice or _notice(window)

    def changed() -> None:
        state = str(getattr(controller, "state", ""))
        home = getattr(window, "home", None)
        if state == "downloading":
            if home is not None:
                received = int(getattr(controller, "received", 0) or 0)
                total = int(getattr(controller, "total", 0) or 0)
                pct = max(0, min(100, int(received * 100 / total))) if total > 0 else 0
                meta = (
                    f"{update_notes.format_bytes(received)} / {update_notes.format_bytes(total)}"
                    if total > 0 else ""
                )
                update_pill.set_status_text(
                    home,
                    i18n.tr("正在下载更新 {v0}%", v0=pct),
                    on_open=lambda: open_dialog(window, notice=seen),
                    progress=pct,
                    meta=meta,
                    dismissible=False,
                )
            return
        if state == "cancelling":
            if home is not None:
                update_pill.set_status_text(
                    home,
                    i18n.tr("正在取消下载…"),
                    on_open=lambda: open_dialog(window, notice=seen),
                    dismissible=False,
                )
            return
        if state == "ready":
            if home is not None:
                update_pill.set_status_text(
                    home,
                    i18n.tr("更新已就绪 · 点击重启"),
                    on_open=lambda: open_dialog(window, notice=seen),
                    on_action=lambda: start_update(window, notice=seen),
                    action_text=i18n.tr("重启更新"),
                    dismissible=True,
                )
            return
        if state == "download-failed":
            if home is not None:
                has_manifest = getattr(controller, "manifest", None) is not None
                update_pill.set_status_text(
                    home,
                    i18n.tr("更新下载失败，请重试。"),
                    on_open=lambda: open_dialog(window, notice=seen, seed=False),
                    on_action=(lambda: start_update(window, notice=seen)) if has_manifest else None,
                    action_text=i18n.tr("重试下载") if has_manifest else "",
                    icon_name="alert",
                    icon_tone="danger",
                    dismissible=True,
                )
            return
        if state == "cancelled":
            if home is not None:
                has_manifest = getattr(controller, "manifest", None) is not None
                update_pill.set_status_text(
                    home,
                    i18n.tr("下载已取消。"),
                    on_open=lambda: open_dialog(window, notice=seen, seed=False),
                    on_action=(lambda: start_update(window, notice=seen)) if has_manifest else None,
                    action_text=i18n.tr("重试下载") if has_manifest else "",
                    icon_name="info",
                    icon_tone="text-muted",
                    dismissible=True,
                )
            return
        if state != "newer":
            return
        latest = str(getattr(controller, "latest", "") or "")
        if not latest:
            return
        raw_notes = str(getattr(controller, "notes", "") or "")
        seen.remember({"state": "newer", "latest": latest,
                       "url": str(getattr(controller, "url", "") or ""),
                       "notes": raw_notes,
                       "date": str(getattr(controller, "date", "") or "")})
        seen.latest = latest
        seen.url = str(getattr(controller, "url", "") or "")
        seen.raw_notes = raw_notes
        seen.notes = update_notes.highlights(raw_notes)
        seen.date = str(getattr(controller, "date", "") or "")
        if seen.dismisses(latest):
            return  # 「稍后」 also covers a manual check of the same version
        _show(window, seen)

    controller.changed.connect(changed)


def attach(window: Any, runner: Any) -> None:
    """Wire the launch check plus the manual-check sync (one call from window).

    Both paths must share one :class:`UpdateNotice` instance: the instance
    caches ``dismissed`` in memory when it is constructed, so a second instance
    would persist its stale empty value over a 「稍后」 the user just chose
    (launch pill → Later → manual check of the same release resurrected it).
    """
    notice = _notice(window)
    controller = getattr(window, "updates", None)
    if controller is not None:
        sync_controller(window, controller, notice=notice)
    start(window, runner, notice=notice)
