"""Background update check wiring for the main window (#518/#622)."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from . import support, update_notice, update_pill

#: Explicit off switch for frozen self-tests, soak loops and tests.
DISABLE_ENV = "FOLITH_DISABLE_UPDATE_CHECK"


def disabled() -> bool:
    """True when this process must not touch the network for updates.

    * ``FOLITH_DISABLE_UPDATE_CHECK=1`` — launchers and soak loops set it;
    * ``FOLITH_SELFTEST=1`` — the frozen Beta self-test flow;
    * ``PYTEST_CURRENT_TEST`` — test processes never hit GitHub.

    The startup check is a background convenience, so disabling it is silent:
    no request, no cache write, no UI.
    """
    value = os.environ.get(DISABLE_ENV, "").strip().lower()
    if value in {"1", "true", "yes", "on"}:
        return True
    # Any non-interactive/scripted entry (soak preflight, desktop probes, smoke
    # runs) has nobody to read the pill: never queue a public request there.
    if os.environ.get("FOLITH_QT_NONINTERACTIVE"):
        return True
    return bool(os.environ.get("FOLITH_SELFTEST")) or "PYTEST_CURRENT_TEST" in os.environ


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
        _show(window, seen)
        return
    if seen.fresh():
        return  # fresh "current"/"failed": nothing to show, no request

    def work():
        return seen.check(version)

    def done(found: bool) -> None:
        if found:
            _show(window, seen)

    runner.submit(work, on_done=done, label="update-check")


def _show(window: Any, notice) -> None:
    home = getattr(window, "home", None)
    if home is None:  # window torn down before the callback arrived
        return
    update_pill.show(home, notice.latest, notice.url, notice.notes)


def sync_controller(window: Any, controller: Any, *, notice=None) -> None:
    """Mirror the Settings "check for updates" result into the sidebar pill.

    The About page keeps its own status line; the pill is the same truth in the
    sidebar (CX-16: ``show_manual_result`` had no production caller).  A newer
    result is also remembered so the next launch needs no request.
    """
    if disabled():
        return
    seen = notice or _notice(window)

    def changed() -> None:
        if str(getattr(controller, "state", "")) != "newer":
            return
        latest = str(getattr(controller, "latest", "") or "")
        if not latest:
            return
        seen.remember({"state": "newer", "latest": latest,
                       "url": str(getattr(controller, "url", "") or ""),
                       "notes": str(getattr(controller, "notes", "") or "")})
        seen.latest = latest
        _show(window, seen)

    controller.changed.connect(changed)


def attach(window: Any, runner: Any) -> None:
    """Wire the launch check plus the manual-check sync (one call from window)."""
    start(window, runner)
    controller = getattr(window, "updates", None)
    if controller is not None:
        sync_controller(window, controller)
