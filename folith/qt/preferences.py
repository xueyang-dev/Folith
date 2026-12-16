"""Where the client's own preferences live, and how a probe redirects them.

The preferences are a *client* store: the interface language, the task defaults
a new task is created from, the delivery defaults, the last connection check.
They are deliberately not part of a task's data directory.

A probe has to be able to run without them.  ``QSettings(organization,
application)`` always uses the platform's native store -- ``setDefaultFormat``
does not apply to that constructor, and ``setPath`` is only honoured for
``IniFormat`` -- so redirecting means naming an explicit file.  With
``SETTINGS_DIR_ENV`` set, every reader and writer goes to that file instead,
which is what keeps a packaged-flow check evidence about the build rather than
about the machine it ran on.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from PySide6.QtCore import QSettings

ORGANIZATION = "Folith"
APPLICATION = "QtDesktop"

#: Directory a probe uses for its own preferences; unset in normal use.
SETTINGS_DIR_ENV = "FOLITH_QT_SETTINGS_DIR"


def redirected_dir() -> Path | None:
    """The probe's settings directory, or ``None`` for the platform's store."""
    value = os.environ.get(SETTINGS_DIR_ENV, "").strip()
    return Path(value).expanduser() if value else None


def settings() -> QSettings:
    """Open the client preferences (redirected while a probe is running)."""
    base = redirected_dir()
    if base is None:
        return QSettings(ORGANIZATION, APPLICATION)
    path = base / ORGANIZATION / f"{APPLICATION}.ini"
    path.parent.mkdir(parents=True, exist_ok=True)
    return QSettings(str(path), QSettings.Format.IniFormat)


#: Client preference: the delivery outputs picked last time (#759).  It is a
#: preference, not task data: a new task starts from it, an old task keeps its
#: own saved ``delivery_config``.
DELIVERY_SELECTION_KEY = "delivery/last_selection"


def delivery_selection() -> list[str] | None:
    """Keys the user picked last time, or ``None`` when nothing was recorded."""
    raw = settings().value(DELIVERY_SELECTION_KEY, "")
    if not raw:
        return None
    try:
        keys = json.loads(str(raw))
    except (TypeError, ValueError):
        return None
    if not isinstance(keys, list):
        return None
    return [str(key) for key in keys if str(key)]


def set_delivery_selection(keys) -> None:
    """Remember this selection for the next new task (empty selection keeps the old)."""
    values = sorted({str(key) for key in keys or [] if str(key)})
    if not values:
        return
    store = settings()
    store.setValue(DELIVERY_SELECTION_KEY, json.dumps(values))
    store.sync()


#: Client preference: check GitHub for a newer release once per launch (#518).
#: Enabled by default; Settings → General turns it off.  The launch gate in
#: ``update_check.disabled()`` reads this, and the releases notes disclose it.
UPDATE_CHECK_KEY = "update/check_on_launch"


def update_check_on_launch() -> bool:
    """Whether a launch may check GitHub for a newer release (default: yes)."""
    raw = settings().value(UPDATE_CHECK_KEY, True)
    if isinstance(raw, bool):
        return raw
    return str(raw).strip().lower() not in {"0", "false", "no", "off", ""}


def set_update_check_on_launch(enabled: bool) -> None:
    store = settings()
    store.setValue(UPDATE_CHECK_KEY, bool(enabled))
    store.sync()

#: Client preference: download a newer release automatically once found
#: (#518 Scope 6).  Off by default; installation/restart always needs the user.
AUTO_DOWNLOAD_KEY = "update/auto_download"


def auto_download_updates() -> bool:
    """Whether a detected update is downloaded automatically (default: no)."""
    raw = settings().value(AUTO_DOWNLOAD_KEY, False)
    if isinstance(raw, bool):
        return raw
    return str(raw).strip().lower() in {"1", "true", "yes", "on"}


def set_auto_download_updates(enabled: bool) -> None:
    store = settings()
    store.setValue(AUTO_DOWNLOAD_KEY, bool(enabled))
    store.sync()
