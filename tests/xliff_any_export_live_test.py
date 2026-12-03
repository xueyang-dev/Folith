"""CX-79 blocker 1: the XLIFF entry unlocks on a same-session workbench refresh."""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["FOLITH_QT_NONINTERACTIVE"] = "1"

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402


@pytest.fixture(scope="module")
def qt_app():
    return QApplication.instance() or QApplication([])


@pytest.fixture()
def client(tmp_path, monkeypatch, qt_app):
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("FOLITH_DESKTOP_DATA_DIR", str(data_dir))
    monkeypatch.setenv("FOLITH_DESKTOP_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("FOLITH_OUTPUT_DIR", str(data_dir))

    import core

    monkeypatch.setattr(core, "OUTPUT_DIR", data_dir, raising=False)

    from folith.desktop import paths as desktop_paths
    from folith.qt import adapter, i18n, preferences
    from folith.qt import window as window_module
    from folith.storage import job_repository as repo

    monkeypatch.setenv(preferences.SETTINGS_DIR_ENV, str(tmp_path / "settings"))
    settings = preferences.settings()
    settings.remove("appearance/language")
    settings.sync()
    saved_language = i18n._state["code"]
    i18n.set_language("zh-CN")
    repo.invalidate_cache()

    config = adapter.EngineConfig(
        provider="自定义中转站", model="stub-model", api_key="stub-key",
        base_url="", target_lang="简体中文", enable_review=True,
        enable_report=False, enable_understanding=False,
        enable_source_cleanup=False)
    main = window_module.MainWindow(config, desktop_paths.resolve_paths(), None)
    main.show()
    qt_app.processEvents()
    try:
        yield {"window": main, "core": core, "app": qt_app}
    finally:
        from qt_workers import drain_job_workers

        drain_job_workers(core)
        i18n.set_language(saved_language)
        main.timer.stop()
        main._closing_accepted = True
        main.close()
        repo.invalidate_cache()


def _wait(app, predicate, timeout=20.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.02)
    return False


def _save_job(core, job_id: str, pairs) -> None:
    state = core.new_job_state("novel.docx")
    state.update(p1_done=True, p2_done=True, source_lang="English",
                 target_lang="简体中文", pairs=pairs,
                 paras=[pair["source"] for pair in pairs])
    core.save_job_state(job_id, state)


def test_xliff_export_entry_unlocks_after_same_session_refresh(client):
    """Open a 0-segment task, translate it, refresh — the entry must enable."""
    core = client["core"]
    window = client["window"]
    app = client["app"]
    job_id = "live-unlock"
    _save_job(core, job_id, [])

    window.open_job(job_id)
    assert _wait(app, lambda: window._current_job_id == job_id)
    panel = window.workbench.delivery
    assert not panel.any_xliff_export.isEnabled()
    assert "还没有可导出的译文段" in panel.any_xliff_reason.text()

    # The task finished translating in the same session: two segments now exist.
    state = core.load_job_state(job_id)
    state.update(p1_done=True, p2_done=True, source_lang="English",
                 target_lang="简体中文",
                 pairs=[{"uid": "u0", "source": "A.", "target": "甲。"},
                        {"uid": "u1", "source": "B.", "target": "乙。"}],
                 paras=["A.", "B."])
    core.save_job_state(job_id, state)

    window.refresh_workbench(force=True)
    assert _wait(app, lambda: panel.any_xliff_export.isEnabled())
    assert panel.any_xliff_reason.text() == ""
