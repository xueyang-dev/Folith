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
WORKSPACE_KEY = "appearance/workspace"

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


#: Client preference: the default usage cap a *new* task starts with.  The
#: value is copied onto the task when it is created so changing it later never
#: rewrites an existing task.
USAGE_CAP_DEFAULT_MODE_KEY = "task/usage_cap_default_mode"
USAGE_CAP_DEFAULT_FIXED_KEY = "task/usage_cap_default_fixed"
USAGE_CAP_DEFAULT_MODES = ("off", "1.5", "2", "fixed")
DEFAULT_USAGE_CAP_FIXED = 50


def usage_cap_default() -> tuple[str, int]:
    """Stored ``(mode, fixed)`` default cap choice (factory default: off)."""
    store = settings()
    mode = str(store.value(USAGE_CAP_DEFAULT_MODE_KEY, "off") or "off").strip()
    if mode not in USAGE_CAP_DEFAULT_MODES:
        mode = "off"
    try:
        fixed = int(store.value(USAGE_CAP_DEFAULT_FIXED_KEY,
                                DEFAULT_USAGE_CAP_FIXED))
    except (TypeError, ValueError):
        fixed = DEFAULT_USAGE_CAP_FIXED
    if fixed <= 0:
        fixed = DEFAULT_USAGE_CAP_FIXED
    return mode, fixed


def set_usage_cap_default(mode: str, fixed: int = DEFAULT_USAGE_CAP_FIXED) -> None:
    """Persist the new-task default cap choice."""
    value = str(mode or "off").strip()
    if value not in USAGE_CAP_DEFAULT_MODES:
        value = "off"
    try:
        count = int(fixed)
    except (TypeError, ValueError):
        count = DEFAULT_USAGE_CAP_FIXED
    if count <= 0:
        count = DEFAULT_USAGE_CAP_FIXED
    store = settings()
    store.setValue(USAGE_CAP_DEFAULT_MODE_KEY, value)
    store.setValue(USAGE_CAP_DEFAULT_FIXED_KEY, count)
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


#: Client preference: automatically download a verified update package in the
#: background once discovered (#518).  Disabled by default; installation and
#: restart always stay user-confirmed.
UPDATE_AUTO_DOWNLOAD_KEY = "update/auto_download"


def update_auto_download() -> bool:
    """Whether a discovered update downloads automatically in the background (default: no)."""
    raw = settings().value(UPDATE_AUTO_DOWNLOAD_KEY, False)
    if isinstance(raw, bool):
        return raw
    return str(raw).strip().lower() in {"1", "true", "yes", "on"}


def set_update_auto_download(enabled: bool) -> None:
    store = settings()
    store.setValue(UPDATE_AUTO_DOWNLOAD_KEY, bool(enabled))
    store.sync()
