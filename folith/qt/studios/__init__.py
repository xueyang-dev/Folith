"""Pure-Python projections for the Living Editorial Studio (#945).

The package deliberately contains no Qt imports, painting or windows.  The
drawing layer will consume :class:`StudioSnapshot` from
``folith.qt.studios.projection``.
"""
from __future__ import annotations

from .projection import (
    CHIEF_SEATS,
    DELIVERY_SEATS,
    HINT_BLOCKING,
    HINT_DELIVERY_BLOCKED,
    HINT_DELIVERY_READY,
    HINT_FAILED,
    HINT_NONE,
    HINT_PENDING_APPROVAL,
    HINT_REVIEW_NEEDED,
    HINT_TERMS_CONFLICT,
    HINT_TERMS_PENDING,
    HINT_TERMS_LOCKED,
    PLANNING_SEATS,
    REVIEW_DISABLED_NOTICE,
    REVIEWER_MAX_SEATS,
    ROLE_ARCHIVIST,
    ROLE_CHIEF,
    ROLE_DELIVERER,
    ROLE_REVIEWER,
    ROLE_TERMINOLOGIST,
    ROLE_TRANSLATOR,
    STATE_IDLE,
    STATE_NEEDS_CHIEF,
    STATE_WORKING,
    StudioSeat,
    StudioSnapshot,
    StudioZone,
    TRANSLATOR_MAX_SEATS,
    ZONE_CHIEF,
    ZONE_DELIVERY,
    ZONE_ORDER,
    ZONE_PLANNING,
    ZONE_REVIEWERS,
    ZONE_TRANSLATORS,
    build_snapshot,
    build_studio_snapshot,
    project,
    project_studio,
    project_studio_snapshot,
    studio_snapshot,
)

__all__ = [
    "CHIEF_SEATS",
    "DELIVERY_SEATS",
    "HINT_BLOCKING",
    "HINT_DELIVERY_BLOCKED",
    "HINT_DELIVERY_READY",
    "HINT_FAILED",
    "HINT_NONE",
    "HINT_PENDING_APPROVAL",
    "HINT_REVIEW_NEEDED",
    "HINT_TERMS_CONFLICT",
    "HINT_TERMS_LOCKED",
    "HINT_TERMS_PENDING",
    "PLANNING_SEATS",
    "REVIEWER_MAX_SEATS",
    "REVIEW_DISABLED_NOTICE",
    "ROLE_ARCHIVIST",
    "ROLE_CHIEF",
    "ROLE_DELIVERER",
    "ROLE_REVIEWER",
    "ROLE_TERMINOLOGIST",
    "ROLE_TRANSLATOR",
    "STATE_IDLE",
    "STATE_NEEDS_CHIEF",
    "STATE_WORKING",
    "StudioSeat",
    "StudioSnapshot",
    "StudioView",
    "StudioZone",
    "TRANSLATOR_MAX_SEATS",
    "ZONE_CHIEF",
    "ZONE_DELIVERY",
    "ZONE_ORDER",
    "ZONE_PLANNING",
    "ZONE_REVIEWERS",
    "ZONE_TRANSLATORS",
    "build_snapshot",
    "build_studio_snapshot",
    "project",
    "project_studio",
    "project_studio_snapshot",
    "studio_snapshot",
]


def __getattr__(name: str):
    """Lazily expose the PySide6 view without importing Qt for projection users."""
    if name == "StudioView":
        from .view import StudioView
        return StudioView
    raise AttributeError(name)
