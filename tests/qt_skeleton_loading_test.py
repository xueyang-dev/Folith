"""#516: shared skeleton loading for the task library and the workbench.

The skeleton is one component (``components.SkeletonView`` + page-level
``SkeletonPanel``): neutral theme-token blocks, a gentle opacity pulse, a
150 ms show delay, a 300 ms minimum, a 200 ms cross-fade, and a static /
instant path when reduced motion is on.  No page re-implements it and nothing
paints synchronously from a worker callback.
"""
from __future__ import annotations

import gc
import os
import sys
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["FOLITH_QT_NONINTERACTIVE"] = "1"

pytest.importorskip("PySide6")

from PySide6.QtCore import QVariantAnimation, Qt  # noqa: E402
from PySide6.QtGui import QAccessible  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

from qt_shell_previews_test import app, window  # noqa: F401,F811,E402

from folith.qt import components, i18n, style, theme  # noqa: E402
from folith.qt.selftest import open_job_and_wait  # noqa: E402


def _pump(application, seconds: float, predicate=None) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        application.processEvents()
        if predicate is not None and predicate():
            return True
        time.sleep(0.01)
    application.processEvents()
    return bool(predicate()) if predicate is not None else True


def test_skeleton_uses_theme_tokens_and_is_static_with_reduced_motion(app, monkeypatch):  # noqa: F811
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "1")
    host = QWidget()
    host.resize(720, 420)
    host.show()
    view = components.SkeletonView(components.HOME_LIST_SKELETON, host)
    view.setGeometry(host.rect())
    view.show()
    app.processEvents()

    token = theme.tokens(style.current_theme())["border-subtle"]
    assert view.block_colour().rgba() == theme.qcolor(token).rgba()
    assert view._breath.state() != QVariantAnimation.State.Running
    assert view._pulse == 1.0
    view.hide()


def test_skeleton_breathes_when_motion_is_allowed(app, monkeypatch):  # noqa: F811
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "0")
    host = QWidget()
    host.resize(720, 420)
    host.show()
    view = components.SkeletonView(components.HOME_LIST_SKELETON, host)
    view.setGeometry(host.rect())
    view.show()
    try:
        assert _pump(app, 0.4, lambda: view._breath.state()
                     == QVariantAnimation.State.Running)
        first = view._pulse
        _pump(app, 0.4)
        assert view._pulse != first, "the placeholder must actually breathe"
        assert 0.5 <= view._pulse <= 1.0
    finally:
        view.hide()


def test_skeleton_accessible_name_description_and_theme_switch(app):  # noqa: F811
    from folith.qt import style, theme

    host = QWidget()
    host.resize(720, 420)
    host.show()
    name, description = "正在加载任务库…", "请稍候，内容正在加载。"
    view = components.SkeletonView(
        components.HOME_LIST_SKELETON, host,
        accessible_name=name, accessible_description=description)
    try:
        iface = QAccessible.queryAccessibleInterface(view)
        assert iface is not None
        assert iface.text(QAccessible.Text.Name) == name
        assert iface.text(QAccessible.Text.Description) == description
        assert view.focusPolicy() == Qt.FocusPolicy.NoFocus
        assert not view.findChildren(QWidget), "no placeholder child widgets"

        previous = style.current_theme()
        other = "dark" if previous != "dark" else "light"
        try:
            style.apply_theme(app, other)
            app.processEvents()
            expected = theme.tokens(other)["border-subtle"]
            assert view.block_colour().rgba() == theme.qcolor(expected).rgba()
        finally:
            style.apply_theme(app, previous)
    finally:
        view.hide()


def test_skeleton_panel_never_flashes_for_fast_loads(app, monkeypatch):  # noqa: F811
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "1")
    host = QWidget()
    host.resize(720, 420)
    host.show()
    panel = components.SkeletonPanel(host, components.HOME_LIST_SKELETON)
    panel.begin()
    assert not panel.visible()
    _pump(app, 0.05)
    assert not panel.visible()
    panel.finish()
    _pump(app, 0.3)
    assert not panel.visible(), "loads under the 150 ms delay must not flash"


def test_skeleton_panel_keeps_the_minimum_visible_time_then_fades(app, monkeypatch):  # noqa: F811
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "0")
    host = QWidget()
    host.resize(720, 420)
    host.show()
    panel = components.SkeletonPanel(host, components.HOME_LIST_SKELETON)
    panel.begin()
    assert _pump(app, 0.4, panel.visible)
    started = time.monotonic()
    panel.finish()
    _pump(app, 0.12)
    assert panel.visible(), "the skeleton must stay for at least ~300 ms"
    assert _pump(app, 0.6, lambda: not panel.visible())
    assert time.monotonic() - started >= 0.2, "finish must not hide instantly"
    assert panel._ghost is not None, "the switch uses a short cross-fade"


@pytest.mark.parametrize("skeleton_visible", [False, True])
def test_skeleton_panel_is_silent_while_a_collected_host_is_destroyed(
        app, monkeypatch, skeleton_visible):  # noqa: F811
    errors: list[BaseException] = []
    monkeypatch.setattr(sys, "excepthook", lambda _type, value, _tb: errors.append(value))
    monkeypatch.setattr(sys, "unraisablehook", lambda hook: errors.append(hook.exc_value))
    host = QWidget()
    host.resize(720, 420)
    host.show()
    panel = components.SkeletonPanel(host, components.HOME_LIST_SKELETON)
    if skeleton_visible:
        panel._show()
        host.resize(800, 500)
        app.processEvents()
        assert panel._view.size() == host.size(), "the skeleton follows the host"
    # Dropping the last reference destroys the shown host: PySide clears the
    # child's attributes first, then Qt still sends the host its hide events.
    del panel, host
    gc.collect()
    app.processEvents()
    assert not errors


def test_begin_does_not_paint_synchronously(app, monkeypatch):  # noqa: F811
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "1")
    host = QWidget()
    host.resize(720, 420)
    host.show()
    panel = components.SkeletonPanel(host, components.HOME_LIST_SKELETON)
    calls = {"paints": 0}
    real = QWidget.repaint
    monkeypatch.setattr(QWidget, "repaint",
                        lambda self, *a, **k: calls.__setitem__("paints", calls["paints"] + 1)
                        or real(self, *a, **k))
    panel.begin()
    assert calls["paints"] == 0
    panel.finish()


def test_home_shows_the_skeleton_until_the_first_rows_arrive(app, monkeypatch):  # noqa: F811
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "1")
    from folith.qt import views

    home = views.HomeView()
    home.resize(1100, 720)
    home.show()
    home.begin_loading()
    try:
        assert _pump(app, 0.5, home._skeleton.visible)
        assert home._skeleton.visible()
        assert home._skeleton._view.accessibleName() == i18n.tr("正在载入任务…")
        home.set_rows([])
        assert _pump(app, 0.8, lambda: not home._skeleton.visible())
        assert not home._skeleton.visible()
    finally:
        home.close()


def _seed_job(client, texts):
    from docx import Document

    path = client["tmp"] / "skeleton-open.docx"
    document = Document()
    for text in texts:
        document.add_paragraph(text)
    document.save(path)
    job_id = client["adapter"].import_documents([path], client["config"])[0].job_id
    state = client["core"].load_job_state(job_id) or {}
    state["paras"] = list(texts)
    state["pairs"] = [
        {"source": text, "target": f"T{index}", "reviewed": True,
         "segment_uid": f"sk{index}"} for index, text in enumerate(texts)
    ]
    state["p1_done"] = state["p2_done"] = True
    client["core"].save_job_state(job_id, state)
    return job_id


def test_workbench_open_shows_a_workbench_skeleton_before_the_heavy_work(window):  # noqa: F811
    import threading

    client = window
    main, adapter = client["window"], client["adapter"]
    application = QApplication.instance()
    job_id = _seed_job(client, ["第一段。", "第二段。"])
    entered, release = threading.Event(), threading.Event()
    real_read = adapter.load_workbench_state

    def blocked(*args, **kwargs):
        entered.set()
        assert release.wait(10)
        return real_read(*args, **kwargs)

    adapter.load_workbench_state = blocked
    try:
        main.open_job(job_id)
        assert _pump(application, 5, lambda: entered.is_set()
                     and main._loading_overlay.isVisible())
        overlay = main._loading_overlay
        assert overlay._skeleton is not None and overlay._skeleton.isVisible()
        assert overlay._skeleton._spec is components.WORKBENCH_SKELETON
        assert overlay._skeleton.accessibleName() == i18n.tr("正在打开任务…")
        assert overlay._label.text() == "正在打开任务…"
        overlay.set_progress(1, 3)
        assert overlay._track.maximum() == 3
        release.set()
        assert _pump(application, 10, lambda: not main._open_request)
        assert main._current_job_id == job_id
        assert not overlay.isVisible()
        assert not overlay._skeleton.isVisible()
    finally:
        release.set()
        adapter.load_workbench_state = real_read


def test_workbench_open_still_works_with_reduced_motion(window):  # noqa: F811
    client = window
    main = client["window"]
    job_id = _seed_job(client, ["甲。", "乙。"])
    open_job_and_wait(main, job_id)
    assert main._current_job_id == job_id
    assert not main._loading_overlay.isVisible()
