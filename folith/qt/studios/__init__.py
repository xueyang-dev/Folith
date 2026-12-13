"""Editorial Studio navigation for the shared Qt workbench."""


def open_workspace(bench):
    from .. import preferences

    enabled = bench.settings.value(preferences.WORKSPACE_KEY) == "studio"
    if enabled and bench.studio is None:
        from .desk import StudioDesk

        bench.studio = StudioDesk(bench)
        bench._body.insertWidget(0, bench.studio)
    if bench.studio is not None:
        bench.studio.open_task(enabled)
