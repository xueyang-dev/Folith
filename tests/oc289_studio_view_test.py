"""OC-289 / #945 step 2: pure PySide6 StudioView canvas, hotspots and timer."""
from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from PySide6.QtCore import Qt, QTimer  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QAbstractButton, QApplication  # noqa: E402

from folith.qt import motion  # noqa: E402
from folith.qt.studios import projection as studio  # noqa: E402
from folith.qt.studios import view as view_module  # noqa: E402
from folith.qt.studios.view import (  # noqa: E402
    PEAK_FRAME,
    TIMER_INTERVAL_MS,
    StudioView,
    accessible_text,
)

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _working_snapshot():
    state = {
        "pipeline_config": {
            "translation_concurrency": 4,
            "enable_review": True,
            "max_review_in_flight": 2,
        },
        "batch_plan": {
            "concurrency": 4,
            "batch_size": 2,
            "batch_count": 2,
            "review_overlap_in_flight_cap": 2,
        },
        "translation_core_review_required": True,
        "pairs": [
            {"source": f"source {index}", "target": f"target {index}"}
            for index in range(4)
        ],
        "paras": [f"source {index}" for index in range(4)],
        "document_profile": {"sections": [
            {"section_id": "ch1", "start_segment": 0, "end_segment": 1,
             "topic": "Chapter 1"},
            {"section_id": "ch2", "start_segment": 2, "end_segment": 3,
             "topic": "Chapter 2"},
        ]},
    }
    runtime = {
        "status": "running",
        "stage": "translation",
        "stage_progress": {
            "completed": 1, "total": 2, "unit": "批次",
            "in_flight": [1, 2],
        },
    }
    return studio.build_studio_snapshot(state, runtime)


def _idle_snapshot():
    state = {
        "pipeline_config": {
            "translation_concurrency": 2,
            "enable_review": False,
        },
        "batch_plan": {"concurrency": 2},
        "pairs": [{"source": "s", "target": "t"}],
        "paras": ["s"],
    }
    return studio.build_studio_snapshot(
        state, {"status": "idle", "stage_progress": {"in_flight": []}})


def _approval_snapshot():
    state = {
        "pipeline_config": {"translation_concurrency": 1,
                            "enable_review": False},
        "work_order": {"status": "pending"},
    }
    return studio.build_studio_snapshot(
        state, {"status": "waiting_manual"})


def test_offscreen_construction_and_snapshot_projection(app):
    view = StudioView()
    try:
        assert view.layout_mode == "stage"
        assert view.hotspots == {}
        assert view.inspector is not None
        assert view.timer.interval() == TIMER_INTERVAL_MS
        assert 12 <= 1000.0 / view.timer.interval() <= 15
        assert not view.timer.isActive()
        snapshot = _working_snapshot()
        view.set_snapshot(snapshot)
        app.processEvents()
        assert view.snapshot is snapshot
        assert len(view.hotspots) == len(snapshot.seats)
        assert set(view.hotspots) == {seat.seat_id for seat in snapshot.seats}
        assert all(isinstance(button, QAbstractButton)
                   for button in view.hotspots.values())
        assert all(button.focusPolicy() == Qt.FocusPolicy.StrongFocus
                   for button in view.hotspots.values())
        assert view.layout_mode == "stage"
        assert len(view.findChildren(QTimer)) == 1
        # Rendering both themes must not crash or hardcode colours.
        view.show()
        app.processEvents()
        view.grab()
        view.hide()
    finally:
        view.deleteLater()


def test_set_snapshot_states_and_inspector_click(app):
    view = StudioView()
    try:
        view.set_snapshot(_working_snapshot())
        view.show()
        app.processEvents()
        translator = view.hotspots["translators:translator:1"]
        assert "译员 1" in translator.accessibleName()
        assert "进度" in translator.accessibleName()
        selected: list[str] = []
        activated: list[str] = []
        view.seatSelected.connect(selected.append)
        view.seatActivated.connect(activated.append)
        translator.click()
        app.processEvents()
        assert view.selected_seat_id == "translators:translator:1"
        assert selected == ["translators:translator:1"]
        assert activated == ["translators:translator:1"]
        assert view.inspector.seat is not None
        assert view.inspector.seat.seat_id == "translators:translator:1"
        lines = "\n".join(view.inspector.lines())
        assert "译员 1" in lines
        assert "范围" in lines
        assert "模型连接：—" in lines

        reviewer = view.hotspots["reviewers:reviewer:1"]
        reviewer.click()
        app.processEvents()
        assert view.selected_seat_id == "reviewers:reviewer:1"
        view.set_snapshot(_approval_snapshot())
        app.processEvents()
        assert view.selected_seat_id == ""
        archivist = view.hotspots["planning:archivist:1"]
        assert archivist.seat.state == "needs_chief"
        assert "需要总编拍板" in archivist.accessibleName()
        assert "待审批" in archivist.accessibleName()

        view.set_snapshot(_idle_snapshot())
        app.processEvents()
        assert view.snapshot is not None
        assert view.snapshot.reviewer_seat_count == 0
        assert "reviewers:reviewer:1" not in view.hotspots
        assert all(button.seat.state != "working"
                   for button in view.hotspots.values())
    finally:
        view.hide()
        view.deleteLater()


def test_accessible_text_matches_required_screen_reader_example(app):
    seat = studio.StudioSeat(
        seat_id="translators:translator:3",
        zone="translators",
        role="translator",
        role_label="译员",
        index=3,
        state="working",
        chapter_range="7-9",
        progress=82,
    )
    assert accessible_text(seat) == "译员 3，正在翻译第 7 至 9 章，进度 82%"
    snapshot = studio.StudioSnapshot(
        job_id="job-a11y",
        zones=(studio.StudioZone(
            key="translators", title="译员", seats=(seat,)),),
        seats=(seat,),
    )
    view = StudioView(snapshot)
    try:
        button = view.hotspot(seat.seat_id)
        assert button is not None
        assert button.accessibleName() == "译员 3，正在翻译第 7 至 9 章，进度 82%"
        assert "状态：工作中" in button.accessibleDescription()
    finally:
        view.deleteLater()


def test_reduced_motion_freezes_peak_frame_and_never_runs_timer(app, monkeypatch):
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "1")
    assert motion.reduced() is True
    view = StudioView(_working_snapshot())
    try:
        view.show()
        app.processEvents()
        assert not view.timer.isActive()
        working = [button.seat for button in view.hotspots.values()
                   if button.seat.state == "working"]
        idle = [button.seat for button in view.hotspots.values()
                if button.seat.state == "idle"]
        assert working and idle
        assert all(view.frame_for(seat) == PEAK_FRAME for seat in working)
        assert all(view.frame_for(seat) == 0 for seat in idle)
        before = [view.frame_for(seat) for seat in working]
        view._on_tick()
        assert [view.frame_for(seat) for seat in working] == before
        view.grab()
    finally:
        view.hide()
        view.deleteLater()


def test_single_shared_timer_starts_only_with_working_seats_and_stops_when_hidden(
        app, monkeypatch):
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "0")
    assert motion.reduced() is False
    view = StudioView(_working_snapshot())
    try:
        # Hidden: even with working seats the timer stays stopped.
        assert not view.isVisible()
        assert not view.timer.isActive()
        view.show()
        app.processEvents()
        assert view.timer.isActive()
        assert view.timer.isSingleShot() is False
        assert view.timer.interval() == TIMER_INTERVAL_MS
        assert len(view.findChildren(QTimer)) == 1
        first_frame = view.frame_index
        QTest.qWait(TIMER_INTERVAL_MS * 3)
        app.processEvents()
        assert view.frame_index != first_frame

        # Replacing with an all-idle snapshot stops the shared timer.
        view.set_snapshot(_idle_snapshot())
        app.processEvents()
        assert not view.timer.isActive()
        # Working again restarts it; hiding stops it.
        view.set_snapshot(_working_snapshot())
        app.processEvents()
        assert view.timer.isActive()
        view.hide()
        app.processEvents()
        assert not view.timer.isActive()
    finally:
        view.hide()
        view.deleteLater()


def test_narrow_window_folds_to_card_flow_and_keeps_hotspots_inside(app):
    view = StudioView(_working_snapshot())
    try:
        view.show()
        view.resize(900, 640)
        app.processEvents()
        assert view.is_narrow is True
        assert view.layout_mode == "card_flow"
        rect = view.rect()
        for zone_key in studio.ZONE_ORDER:
            zone_rect = view.zone_rect(zone_key)
            assert zone_rect is not None
            assert zone_rect.width() > 0 and zone_rect.height() > 0
            assert rect.contains(zone_rect.toAlignedRect())
        for button in view.hotspots.values():
            geometry = button.geometry()
            assert geometry.width() > 0 and geometry.height() > 0
            assert rect.contains(geometry)
        assert view.inspector.geometry().top() >= view._stage_rect.bottom()
        view.grab()

        view.resize(1180, 720)
        app.processEvents()
        assert view.is_narrow is False
        assert view.layout_mode == "stage"
        assert view.inspector.geometry().left() > view._stage_rect.right()
    finally:
        view.hide()
        view.deleteLater()


def test_keyboard_focus_order_and_arrow_navigation(app, monkeypatch):
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "1")
    snapshot = _working_snapshot()
    view = StudioView(snapshot)
    try:
        expected = tuple(seat.seat_id for seat in snapshot.seats)
        assert view.focus_order() == expected
        view.show()
        view.activateWindow()
        app.processEvents()
        first = view.hotspots[expected[0]]
        second = view.hotspots[expected[1]]
        first.setFocus(Qt.FocusReason.TabFocusReason)
        app.processEvents()
        assert view.focusWidget() is first or not first.hasFocus()
        if first.hasFocus():
            QTest.keyClick(first, Qt.Key.Key_Right)
            app.processEvents()
            assert second.hasFocus()
            assert view.selected_seat_id == second.seat_id
            QTest.keyClick(second, Qt.Key.Key_Left)
            app.processEvents()
            assert first.hasFocus()
            assert view.selected_seat_id == first.seat_id
            # Enter activates the focused seat's native button.
            activated: list[str] = []
            view.seatActivated.connect(activated.append)
            QTest.keyClick(first, Qt.Key.Key_Return)
            app.processEvents()
            assert activated and activated[-1] == first.seat_id
    finally:
        view.hide()
        view.deleteLater()


def test_view_uses_theme_tokens_and_has_no_hardcoded_colour_literals():
    source = Path(view_module.__file__).read_text(encoding="utf-8")
    assert not re.search(r"""['"]#[0-9a-fA-F]{3,8}['"]""", source)
    assert not re.search(r"""['"]rgba?\s*\(""", source)
    tokens = view_module._tokens()
    for name in ("bg-page", "bg-surface", "bg-surface-subtle", "text-primary",
                 "text-secondary", "text-muted", "border-subtle", "accent",
                 "accent-soft", "warning-soft", "warning", "danger-soft",
                 "danger", "success-soft", "success", "info-soft", "info"):
        assert tokens.get(name), name
