"""Release-version comparison for the update channel (#518).

``packaging.version`` is authoritative for ordering.  The update channel adds
one policy on top: a GitHub **pre-release** (``0.9.0-rc1``) is never offered as
an update to a stable build.  The launch cache (:mod:`folith.qt.update_notice`)
and the network check (:func:`folith.qt.support.check_for_update`) both call
:func:`is_newer_release`, so they cannot disagree about what "newer" means.
"""
from __future__ import annotations

from packaging.version import InvalidVersion, Version


def parse(value: str) -> Version | None:
    """``Version`` for an optional-``v`` release string, or ``None``."""
    text = str(value or "").strip().lstrip("vV").strip()
    if not text:
        return None
    try:
        return Version(text)
    except InvalidVersion:
        return None


def is_prerelease(value: str) -> bool:
    """True for a release candidate / dev tag such as ``0.9.0-rc1``."""
    version = parse(value)
    return bool(version and (version.is_prerelease or version.is_devrelease))


def is_newer_release(latest: str, current: str) -> bool:
    """True when ``latest`` is a *stable* release newer than ``current``.

    Invalid input is never "newer": a malformed tag must not put a pill in the
    sidebar.  A stable release still beats the pre-release it supersedes
    (``0.8.0`` > ``0.8.0rc1``), which is what an installed RC should see.
    """
    candidate = parse(latest)
    installed = parse(current)
    if candidate is None or installed is None:
        return False
    if candidate.is_prerelease or candidate.is_devrelease:
        return False
    return candidate > installed
