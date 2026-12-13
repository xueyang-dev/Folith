"""Editorial Studio (Living Office Panorama <-> Full CAT Workbench) for Qt.

Pure-Python projections live in ``folith.qt.studios.projection``; the Qt
desktop layer is loaded lazily by :func:`open_workspace`.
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
    "open_workspace",
    "project",
    "project_studio",
    "project_studio_snapshot",
    "studio_snapshot",
]


def open_workspace(bench):
    """Attach the opt-in Editorial Studio view to the shared workbench."""
    from .. import preferences

    enabled = bench.settings.value(preferences.WORKSPACE_KEY) == "studio"
    if enabled and bench.studio is None:
        from .desk import StudioDesk

        from PySide6.QtWidgets import QGridLayout

        bench._body.removeWidget(bench.tabs)
        bench.workspace_grid = QGridLayout()
        bench._body.addLayout(bench.workspace_grid, 1)
        bench.workspace_grid.addWidget(bench.tabs, 0, 1)
        bench.workspace_grid.setColumnStretch(1, 1)
        bench.workspace_grid.setRowStretch(0, 1)
        bench.studio = StudioDesk(bench)
        bench._body.insertWidget(0, bench.studio)
    if bench.studio is not None:
        bench.studio.open_task(enabled)
