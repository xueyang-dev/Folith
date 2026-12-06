"""Sidebar update notice: bounded launch check, resilient cache (#518/#622)."""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Callable

from packaging.version import InvalidVersion, Version

CACHE_SECONDS = 6 * 60 * 60
RETRY_SECONDS = 15 * 60
_STATES = ("newer", "current", "failed")


def _newer(latest: str, current: str) -> bool:
    """Same comparison the online path uses (``support.check_for_update``)."""
    try:
        return Version(str(latest or "").lstrip("v")) > Version(str(current or "").lstrip("v"))
    except InvalidVersion:
        return False


class UpdateNotice:
    """Read-only result of the launch-time GitHub Releases check."""

    def __init__(self, cache_dir: Path, *, now: Callable[[], float] = time.time,
                 checker: Callable[..., dict] | None = None) -> None:
        self._path = Path(cache_dir) / "update-notice.json"
        self._now = now
        if checker is None:
            from . import support
            checker = support.check_for_update
        self._checker = checker
        self.latest = ""
        self.url = ""
        self.notes = ""

    # -- cache ----------------------------------------------------------
    def _load(self) -> dict:
        try:
            payload = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return {}
        return payload if isinstance(payload, dict) else {}

    @staticmethod
    def _ttl(state: str) -> float:
        return CACHE_SECONDS if state == "newer" else RETRY_SECONDS

    def _fresh_payload(self) -> dict:
        """A cached payload whose state is valid and not past its TTL."""
        payload = self._load()
        state = payload.get("state")
        if state not in _STATES:
            return {}
        try:
            checked = float(payload.get("checked_at", 0))
        except (TypeError, ValueError, OverflowError):
            return {}
        age = self._now() - checked
        if age < 0 or age > self._ttl(str(state)):
            return {}
        latest = str(payload.get("latest", ""))
        if state == "newer" and not latest:
            return {}
        return payload

    def fresh(self) -> bool:
        """True when a cached result (any state) is still usable: no request."""
        return bool(self._fresh_payload())

    def cached(self, current: str = "") -> bool:
        """True when a fresh cached *newer* release should be displayed."""
        payload = self._fresh_payload()
        if payload.get("state") != "newer":
            return False
        latest = str(payload.get("latest", ""))
        # A cached 9.0.0 is irrelevant once 9.0.0/9.1.0 is installed.
        if not _newer(latest, current):
            return False
        self.latest = latest
        self.url = str(payload.get("url", ""))
        self.notes = str(payload.get("notes", ""))
        return True

    def remember(self, result: dict) -> None:
        """Persist a manual-check result so the next launch needs no request."""
        state = result.get("state")
        if state not in _STATES:
            return
        self._write({"checked_at": self._now(), "state": state,
                     "latest": str(result.get("latest", "")),
                     "url": str(result.get("url", "")),
                     "notes": str(result.get("notes", ""))})

    def _write(self, payload: dict) -> None:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._path.write_text(json.dumps(payload, ensure_ascii=False),
                                  encoding="utf-8")
        except OSError:
            pass

    # -- network --------------------------------------------------------
    def check(self, current: str) -> bool:
        """Return True when a newer release should be shown; never raises.

        A fresh cache of *any* state suppresses the request (CX-16: ``current``
        and ``failed`` used to be written and then ignored, so every launch hit
        GitHub).  Privacy Mode skips the request silently and writes nothing.
        """
        if self.cached(current):
            return True
        if self.fresh():
            return False
        from folith import privacy_mode
        if privacy_mode.privacy_mode_blocks("update_check"):
            return False
        try:
            result = self._checker(current)
        except Exception:  # noqa: BLE001 - offline / rate-limited: stay silent
            result = {"state": "failed"}
        if not isinstance(result, dict):
            result = {"state": "failed"}
        state = str(result.get("state") or "")
        if state not in _STATES:
            state = "failed"
        payload = {"checked_at": self._now(), "state": state,
                   "latest": str(result.get("latest", "")),
                   "url": str(result.get("url", "")),
                   "notes": str(result.get("notes", ""))}
        self._write(payload)
        if state != "newer":
            return False
        self.latest = str(payload["latest"])
        self.url = str(payload["url"])
        self.notes = str(payload["notes"])
        return bool(self.latest)
