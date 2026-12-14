"""Editorial Studio (Living Office Panorama <-> Full CAT Workbench) for Qt."""


def open_workspace(bench):
    from .. import preferences

    enabled = bench.settings.value(preferences.WORKSPACE_KEY) == "studio"
    if enabled and bench.studio is None:
        from PySide6.QtWidgets import QGridLayout
        from .desk import StudioDesk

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
