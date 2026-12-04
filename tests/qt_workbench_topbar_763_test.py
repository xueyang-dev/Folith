"""#763: the workbench top bar is decluttered; cancel lives behind "more".

The destructive ``取消任务`` action used to sit next to ``暂停`` as an identical
capsule, and the native title bar repeated the book filename (with extension)
right above the top bar that already shows the book name.
"""
from __future__ import annotations

import json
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

from PySide6.QtWidgets import QApplication, QPushButton, QToolButton  # noqa: E402

LONG_NAME = ("The-Complete-Works-of-Somebody-With-A-Really-Long-Book-Title-"
             "Volume-Three.docx")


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
    window = window_module.MainWindow(config, desktop_paths.resolve_paths(), None)
    window.resize(1280, 860)
    window.show()
    qt_app.processEvents()
    try:
        yield {"window": window, "core": core, "adapter": adapter, "app": qt_app}
    finally:
        from qt_workers import drain_job_workers

        drain_job_workers(core)
        i18n.set_language(saved_language)
        window.timer.stop()
        window._closing_accepted = True
        window.close()
        repo.invalidate_cache()


@pytest.mark.parametrize("lang", ["zh-CN", "en", "ar"])
@pytest.mark.parametrize("width", [980, 1280, 1440])
def test_stage_names_are_readable_at_every_width(client, lang, width):
    """Step names stay word-like at 980–1440; no ``Pre…``/``ال…`` fragments."""
    from folith.qt import i18n, stage

    window, app = client["window"], client["app"]
    saved = i18n.language()
    try:
        _open_stalled_task(client)
        window.workbench.show_page("translate")
        i18n.set_language(lang)
        window.setFixedWidth(width)
        app.processEvents()
        bar = window.workbench.stage_bar
        bar.set_stages(stage.stage_view(
            started=True, runtime={"status": "running"},
            state={"p2_done": True, "pairs": [{}, {}]}, review={}, delivery={}))
        bar.set_active_page("translate")
        app.processEvents()
        for step_id, button in bar.steps.items():
            visible = button.visible_label()
            assert visible, (lang, width, step_id)
            assert "…" not in visible, (lang, width, step_id, visible)
            if button._compact and not button.is_active():
                assert visible == str(button.number), (lang, width, step_id, visible)
            else:
                assert visible == button._label, (lang, width, step_id, visible, button._label)
            # The full, untruncated name is still available to assistive tech.
            assert button._full_label in button.toolTip()
            assert button._full_label in button.accessibleName()
    finally:
        window.setMinimumWidth(0)
        window.setMaximumWidth(16777215)
        i18n.set_language(saved)


def _wait(app, predicate, timeout=20.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.02)
    return False


def _open_stalled_task(client, filename=LONG_NAME) -> str:
    """Open one synthetic task whose runtime says "no signal".

    A stalled run is a real state the top bar must handle: the core offers
    ``retry`` and ``cancel`` for it (``RUNTIME_ACTIONS["stalled"]``), so both
    menu entries are genuinely available -- no presentation-level faking.
    """
    core = client["core"]
    window = client["window"]
    job_id = f"topbar-{time.monotonic_ns()}"
    state = core.new_job_state(filename)
    state.update(p1_done=True, p2_done=True, source_lang="English",
                 target_lang="简体中文",
                 pairs=[{"uid": "u0", "source": "A.", "target": "甲。"}],
                 paras=["A."])
    core.save_job_state(job_id, state)
    Path(core.runtime_state_path(job_id)).write_text(json.dumps({
        "status": "stalled", "completed_units": 12, "total_units": 40,
        "stage": "translate", "last_event": "暂无运行信号"}), encoding="utf-8")
    window.open_job(job_id)
    assert _wait(client["app"],
                 lambda: window.workbench.title_label.text() not in ("", "—")
                 and window._opening_job_id == "")
    window.refresh_workbench(force=True)
    _wait(client["app"], lambda: not window._opening_job_id)
    return job_id


def test_cancel_is_not_a_top_bar_button_and_stays_confirmed(client, monkeypatch):
    window = client["window"]
    adapter = client["adapter"]
    _open_stalled_task(client)
    bench = window.workbench

    # 1) The destructive action is not a top-bar capsule any more: no visible
    #    取消任务/取消 button inside the run-control row or the whole header.
    assert not hasattr(bench, "cancel_button")
    header_texts = [button.text() for button in
                    bench.header_actions_bar.findChildren(QPushButton)]
    assert "取消任务" not in header_texts
    header_tools = [button.text() for button in
                    bench.header_actions_bar.findChildren(QToolButton)]
    assert "取消任务" not in header_tools
    # 2) It is available, through the "more" menu.
    assert bench.header_more_button.isVisible()
    actions = [action.text() for action in bench.header_more_menu.actions()]
    assert "取消任务" in actions
    assert bench.cancel_action.isVisible() and bench.cancel_action.isEnabled()

    # 3) The confirmation is still the only way through: refusing it must not
    #    call the adapter at all.
    calls = []
    monkeypatch.setattr(adapter, "cancel_job", lambda job_id: calls.append(job_id) or True)
    monkeypatch.setattr(window, "_confirm", lambda *args, **kwargs: False)
    bench.cancel_action.trigger()
    assert calls == [], "cancel must be confirmed before anything is cancelled"


def test_book_name_keeps_its_width_at_1280(client):
    _open_stalled_task(client)
    bench = client["window"].workbench
    client["window"].resize(1280, 860)
    _wait(client["app"], lambda: client["window"].width() == 1280)
    text = bench.title_label.text()
    # With 取消任务/重试 no longer occupying the same row, 1280px keeps a readable
    # prefix of a book-length filename (pre-fix it elided to 14 characters at
    # this width; the threshold here is deliberately conservative).
    assert len(text) >= 18, f"title elided too aggressively at 1280px: {text!r}"
    assert bench.title_label.width() >= 180, bench.title_label.width()


def test_native_window_title_has_no_filename_and_does_not_repeat_the_top_bar(client):
    _open_stalled_task(client)
    window = client["window"]
    bench = window.workbench
    title = window.windowTitle()
    assert ".docx" not in title, "the native title must not carry the file extension"
    assert LONG_NAME not in title, "the native title must not repeat the book filename"
    assert title != bench.title_label.text(), (
        "the native title and the top bar must not show the same text twice")
    assert title == window._app_title()
