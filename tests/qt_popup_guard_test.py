"""#102: transient Qt popups must not linger above another application.

Popovers, QMenus (popup + exec, nested submenus), QComboBox dropdown lists and
QToolTips are top-level popup windows.  When Folith leaves the foreground—or
its owner window is minimised, hidden, closed or moved—they close immediately
and tooltips hide.  Dialogs keep their content and stay open.
"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("FOLITH_SKIP_ONBOARDING", "1")

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QSettings, Qt, QTimer  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication, QComboBox, QDialog, QLabel, QLineEdit, QMainWindow, QMenu,
    QPushButton, QToolTip, QVBoxLayout, QWidget,
)

from folith.qt import components, onboarding, popup_guard, update_pill  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture()
def guard(app):
    current = popup_guard.install(app)
    app.applicationStateChanged.emit(Qt.ApplicationState.ApplicationActive)
    yield current
    app.applicationStateChanged.emit(Qt.ApplicationState.ApplicationActive)
    current.dismiss_transient_windows()
    app.processEvents()
    assert not current._pending


@pytest.fixture()
def host(app):
    window = QMainWindow()
    window.resize(480, 360)
    window.show()
    app.processEvents()
    yield window
    window.close()
    window.deleteLater()
    app.processEvents()


def _anchor(window: QWidget, app) -> QPushButton:
    anchor = QPushButton("anchor", window)
    anchor.setGeometry(20, 20, 100, 28)
    anchor.show()
    app.processEvents()
    return anchor


def _open_popover(window: QWidget, app, monkeypatch, *, tether: bool = False):
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "1")
    anchor = _anchor(window, app)
    popup = components.Popover("Details", QLabel("content"), window)
    closed: list[bool] = []
    popup.closed.connect(lambda: closed.append(True))
    assert popup.open_at(anchor, tether=tether) is True
    app.processEvents()
    assert popup.isVisible()
    return popup, anchor, closed


def test_popover_closes_immediately_without_animation_when_foreground_is_lost(
        app, guard, host, monkeypatch):
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "0")
    anchor = _anchor(host, app)
    popup = components.Popover("Details", QLabel("content"), host)
    closed: list[bool] = []
    popup.closed.connect(lambda: closed.append(True))
    assert popup.open_at(anchor, tether=True) is True
    app.processEvents()
    assert popup.isVisible() and popup._motion.running("popup")
    assert anchor.property("tethered") is True

    app.applicationStateChanged.emit(Qt.ApplicationState.ApplicationInactive)

    # No close animation, no waiting for the event loop.
    assert not popup.isVisible()
    assert not popup._motion.running("popup")
    assert closed == [True]
    assert anchor.property("tethered") is False
    assert guard.foreground is False
    # A repeated inactive notification does not emit closed again.
    app.applicationStateChanged.emit(Qt.ApplicationState.ApplicationInactive)
    assert closed == [True]


def test_owner_window_move_minimise_hide_and_close_dismiss_the_popover(
        app, guard, host, monkeypatch):
    popup, _anchor_widget, closed = _open_popover(host, app, monkeypatch)
    host.move(host.x() + 40, host.y() + 30)
    app.processEvents()
    assert not popup.isVisible() and closed == [True]

    popup2, _anchor_widget2, closed2 = _open_popover(host, app, monkeypatch)
    host.showMinimized()
    app.processEvents()
    assert not popup2.isVisible() and closed2 == [True]
    host.showNormal()
    app.processEvents()

    popup3, _anchor_widget3, closed3 = _open_popover(host, app, monkeypatch)
    host.hide()
    app.processEvents()
    assert not popup3.isVisible() and closed3 == [True]
    host.show()
    app.processEvents()

    popup4, _anchor_widget4, closed4 = _open_popover(host, app, monkeypatch)
    host.close()
    app.processEvents()
    assert not popup4.isVisible() and closed4 == [True]


def test_background_defers_onboarding_tip_until_foreground_returns(
        app, guard, host, tmp_path, monkeypatch):
    monkeypatch.setattr(onboarding, "_automatic", lambda: False)
    settings = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    anchor = _anchor(host, app)
    marks = onboarding.CoachMarks(settings, host)
    app.applicationStateChanged.emit(Qt.ApplicationState.ApplicationInactive)
    assert guard.foreground is False

    assert marks.offer("prepare", anchor) is False
    assert marks.showing() == ""
    popup = marks._popover
    assert popup is not None and not popup.isVisible() and popup.pending_open()

    app.applicationStateChanged.emit(Qt.ApplicationState.ApplicationActive)
    app.processEvents()
    assert popup.isVisible() and marks.showing() == "prepare"
    marks.close()
    app.processEvents()


def test_background_defers_update_popover_until_foreground_returns(
        app, guard, monkeypatch):
    from folith.qt.views import HomeView

    home = HomeView()
    try:
        update_pill.show(home, "9.9.9", "https://example.invalid/r", "- x", date="")
        app.applicationStateChanged.emit(Qt.ApplicationState.ApplicationInactive)
        update_pill.toggle(home)
        popover = home._update_popover
        assert popover is not None and not popover.isVisible() and popover.pending_open()

        app.applicationStateChanged.emit(Qt.ApplicationState.ApplicationActive)
        app.processEvents()
        assert popover.isVisible()
        assert "9.9.9" in popover.title_label.text()
    finally:
        update_pill.hide(home)
        home.close()
        app.processEvents()


def test_popover_requested_in_background_does_not_show_and_resumes(
        app, guard, host, monkeypatch):
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "1")
    anchor = _anchor(host, app)
    popup = components.Popover("Details", QLabel("body"), host)
    app.applicationStateChanged.emit(Qt.ApplicationState.ApplicationInactive)
    assert popup.open_at(anchor) is False
    assert not popup.isVisible() and popup.pending_open()
    app.applicationStateChanged.emit(Qt.ApplicationState.ApplicationActive)
    app.processEvents()
    assert popup.isVisible() and not popup.pending_open()
    popup.close()
    app.processEvents()


def test_popover_refuses_minimised_or_hidden_owner_and_resumes_on_restore(
        app, guard, host, monkeypatch):
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "1")
    anchor = _anchor(host, app)
    popup = components.Popover("Details", QLabel("body"), host)
    host.showMinimized()
    app.processEvents()
    assert popup.open_at(anchor) is False
    assert not popup.isVisible() and popup.pending_open()
    host.showNormal()
    app.processEvents()
    assert popup.isVisible() and not popup.pending_open()
    popup.close()
    app.processEvents()

    popup2 = components.Popover("Details", QLabel("body"), host)
    host.hide()
    app.processEvents()
    assert popup2.open_at(anchor) is False
    assert not popup2.isVisible() and popup2.pending_open()
    host.show()
    app.processEvents()
    assert popup2.isVisible() and not popup2.pending_open()
    popup2.close()
    app.processEvents()


def test_background_pending_waits_for_owner_restore_after_foreground_returns(
        app, guard, host, monkeypatch):
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "1")
    anchor = _anchor(host, app)
    popup = components.Popover("Details", QLabel("body"), host)
    app.applicationStateChanged.emit(Qt.ApplicationState.ApplicationInactive)
    assert popup.open_at(anchor) is False and popup.pending_open()
    host.showMinimized()
    app.processEvents()
    app.applicationStateChanged.emit(Qt.ApplicationState.ApplicationActive)
    app.processEvents()
    assert not popup.isVisible() and popup.pending_open()
    host.showNormal()
    app.processEvents()
    assert popup.isVisible() and not popup.pending_open()
    popup.close()
    app.processEvents()

    popup2 = components.Popover("Details", QLabel("body"), host)
    app.applicationStateChanged.emit(Qt.ApplicationState.ApplicationInactive)
    assert popup2.open_at(anchor) is False and popup2.pending_open()
    host.hide()
    app.processEvents()
    app.applicationStateChanged.emit(Qt.ApplicationState.ApplicationActive)
    app.processEvents()
    assert not popup2.isVisible() and popup2.pending_open()
    host.show()
    app.processEvents()
    assert popup2.isVisible() and not popup2.pending_open()
    popup2.close()
    app.processEvents()


def test_closing_owner_drops_pending_popover(app, guard, host, monkeypatch):
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "1")
    anchor = _anchor(host, app)
    popup = components.Popover("Details", QLabel("body"), host)
    app.applicationStateChanged.emit(Qt.ApplicationState.ApplicationInactive)
    assert popup.open_at(anchor) is False and popup.pending_open()
    host.close()
    app.processEvents()
    assert not popup.pending_open()
    assert not guard._pending
    app.applicationStateChanged.emit(Qt.ApplicationState.ApplicationActive)
    app.processEvents()
    assert not popup.isVisible()


def test_coach_marks_offer_defers_in_minimised_and_hidden_owners(
        app, guard, host, tmp_path, monkeypatch):
    monkeypatch.setattr(onboarding, "_automatic", lambda: False)
    settings = QSettings(str(tmp_path / "tips.ini"), QSettings.Format.IniFormat)
    anchor = _anchor(host, app)
    marks = onboarding.CoachMarks(settings, host)
    host.showMinimized()
    app.processEvents()
    assert marks.offer("prepare", anchor) is False
    assert marks.showing() == ""
    popup = marks._popover
    assert popup is not None and not popup.isVisible() and popup.pending_open()
    host.showNormal()
    app.processEvents()
    assert popup.isVisible() and marks.showing() == "prepare"
    marks.close()
    app.processEvents()

    marks2 = onboarding.CoachMarks(settings, host)
    host.hide()
    app.processEvents()
    assert marks2.offer("pdf", anchor) is False
    assert marks2.showing() == ""
    popup2 = marks2._popover
    assert popup2 is not None and not popup2.isVisible() and popup2.pending_open()
    host.show()
    app.processEvents()
    assert popup2.isVisible() and marks2.showing() == "pdf"
    marks2.close()
    app.processEvents()


def test_update_prompt_defers_in_minimised_home_and_resumes(
        app, guard, monkeypatch):
    from folith.qt.views import HomeView

    home = HomeView()
    home.resize(460, 360)
    home.show()
    app.processEvents()
    try:
        update_pill.show(home, "9.9.9", "https://example.invalid/r", "- x", date="")
        home.showMinimized()
        app.processEvents()
        update_pill.toggle(home)
        popover = home._update_popover
        assert popover is not None and not popover.isVisible() and popover.pending_open()
        home.showNormal()
        app.processEvents()
        assert popover.isVisible()
        update_pill.hide(home)
        app.processEvents()
    finally:
        update_pill.hide(home)
        home.close()
        home.deleteLater()
        app.processEvents()


def test_menu_popup_closes_on_foreground_loss_without_triggering(
        app, guard, host):
    menu = QMenu(host)
    action = menu.addAction("Do something")
    fired: list[bool] = []
    action.triggered.connect(lambda: fired.append(True))
    hidden: list[bool] = []
    menu.aboutToHide.connect(lambda: hidden.append(True))
    menu.popup(host.mapToGlobal(QPoint(20, 20)))
    app.processEvents()
    assert menu.isVisible() and app.activePopupWidget() is menu

    app.applicationStateChanged.emit(Qt.ApplicationState.ApplicationInactive)
    app.processEvents()

    assert not menu.isVisible()
    assert app.activePopupWidget() is None
    assert fired == []
    assert hidden == [True]
    assert menu.isEnabled()  # closing is a cancel, not a state change


def test_menu_exec_returns_none_and_triggers_no_action_when_foreground_lost(
        app, guard, host):
    menu = QMenu(host)
    action = menu.addAction("Do something")
    fired: list[bool] = []
    action.triggered.connect(lambda: fired.append(True))
    hidden: list[bool] = []
    menu.aboutToHide.connect(lambda: hidden.append(True))
    timer = QTimer()
    timer.setSingleShot(True)
    timer.timeout.connect(
        lambda: app.applicationStateChanged.emit(Qt.ApplicationState.ApplicationInactive))
    timer.start(20)
    # If the guard fails to cancel the modal menu (old code), close it so the
    # regression test fails quickly instead of hanging the suite.
    safety_fired: list[bool] = []
    safety = QTimer()
    safety.setSingleShot(True)

    def _safety_close():
        safety_fired.append(True)
        menu.close()

    safety.timeout.connect(_safety_close)
    safety.start(400)

    result = menu.exec(host.mapToGlobal(QPoint(20, 20)))
    if safety.isActive():
        safety.stop()

    assert result is None
    assert fired == []
    assert hidden == [True]
    assert safety_fired == []
    assert not menu.isVisible()


def test_nested_submenu_closes_together_with_the_parent_menu(
        app, guard, host):
    top = QMenu(host)
    submenu = top.addMenu("More")
    action = submenu.addAction("Nested")
    fired: list[bool] = []
    action.triggered.connect(lambda: fired.append(True))
    top_hidden: list[bool] = []
    sub_hidden: list[bool] = []
    top.aboutToHide.connect(lambda: top_hidden.append(True))
    submenu.aboutToHide.connect(lambda: sub_hidden.append(True))
    top.popup(host.mapToGlobal(QPoint(20, 20)))
    app.processEvents()
    submenu.popup(host.mapToGlobal(QPoint(80, 40)))
    app.processEvents()
    assert top.isVisible() and submenu.isVisible()

    app.applicationStateChanged.emit(Qt.ApplicationState.ApplicationInactive)
    app.processEvents()

    assert not top.isVisible() and not submenu.isVisible()
    assert app.activePopupWidget() is None
    assert fired == []
    assert top_hidden == [True] and sub_hidden == [True]


def test_combobox_dropdown_closes_and_keeps_its_current_value(
        app, guard, host):
    combo = QComboBox(host)
    combo.addItems(["one", "two", "three"])
    combo.setCurrentIndex(1)
    combo.show()
    app.processEvents()
    activated: list[int] = []
    combo.activated.connect(activated.append)
    combo.showPopup()
    app.processEvents()
    assert app.activePopupWidget() is not None

    app.applicationStateChanged.emit(Qt.ApplicationState.ApplicationInactive)
    app.processEvents()

    assert app.activePopupWidget() is None
    assert not combo.view().isVisible()
    assert combo.currentIndex() == 1
    assert combo.currentText() == "two"
    assert activated == []


def test_tooltip_hides_when_foreground_is_lost(app, guard, host):
    QToolTip.showText(host.mapToGlobal(QPoint(20, 20)), "context tip", host)
    app.processEvents()
    assert QToolTip.isVisible()

    app.applicationStateChanged.emit(Qt.ApplicationState.ApplicationInactive)
    app.processEvents()

    assert not QToolTip.isVisible()


def test_dialog_stays_open_and_keeps_its_content_when_foreground_is_lost(
        app, guard, host):
    dialog = QDialog(host)
    layout = QVBoxLayout(dialog)
    editor = QLineEdit("unsaved draft", dialog)
    layout.addWidget(editor)
    dialog.show()
    editor.setFocus()
    editor.selectAll()
    app.processEvents()
    assert dialog.isVisible()

    app.applicationStateChanged.emit(Qt.ApplicationState.ApplicationInactive)
    app.processEvents()

    assert dialog.isVisible()
    assert editor.text() == "unsaved draft"
    assert editor.selectedText() == "unsaved draft"
    dialog.close()
    app.processEvents()


def test_repeated_open_close_leaves_no_pending_callbacks(
        app, guard, host, monkeypatch):
    monkeypatch.setenv("FOLITH_REDUCE_MOTION", "1")
    anchor = _anchor(host, app)
    popup = components.Popover("Details", QLabel("body"), host)
    closed: list[bool] = []
    popup.closed.connect(lambda: closed.append(True))
    for _ in range(20):
        assert popup.open_at(anchor) is True
        app.processEvents()
        assert popup.isVisible()
        popup.close()
        app.processEvents()
        assert not popup.isVisible()
    assert len(closed) == 20
    assert not guard._pending

    # A background request that is cancelled by closing must not resurrect.
    app.applicationStateChanged.emit(Qt.ApplicationState.ApplicationInactive)
    assert popup.open_at(anchor) is False
    assert popup.pending_open()
    popup.close()
    app.processEvents()
    assert not popup.pending_open()
    assert not guard._pending
    app.applicationStateChanged.emit(Qt.ApplicationState.ApplicationActive)
    app.processEvents()
    assert not popup.isVisible()

    # A pending popover that is destroyed drops out of the weak registry.
    app.applicationStateChanged.emit(Qt.ApplicationState.ApplicationInactive)
    doomed = components.Popover("x", QLabel("body"), host)
    assert doomed.open_at(anchor) is False
    doomed.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()
    app.applicationStateChanged.emit(Qt.ApplicationState.ApplicationActive)
    app.processEvents()
    assert not guard._pending


def test_reveal_log_button_inside_activity_popover_still_works(app, guard):
    from folith.qt import views

    bench = views.WorkbenchView()
    bench.resize(1000, 700)
    bench.show()
    app.processEvents()
    try:
        revealed: list[str] = []
        bench.revealLogRequested.connect(revealed.append)
        bench.show_page("activity")
        app.processEvents()
        assert bench.activity_popover.isVisible()
        bench.activity_panel.log_button.click()
        app.processEvents()
        assert len(revealed) == 1
    finally:
        bench.activity_popover.close()
        bench.close()
        app.processEvents()


def test_build_application_installs_the_popup_guard_directly(app):
    """The startup wiring in window.build_application is the real install."""
    from folith.qt import window as window_module

    existing = getattr(app, "_folith_popup_guard", None)
    if existing is not None:
        try:
            app.applicationStateChanged.disconnect(
                existing._on_application_state_changed)
        except (RuntimeError, TypeError):
            pass
        app.removeEventFilter(existing)
        del app._folith_popup_guard
        existing.deleteLater()
        app.processEvents()
    assert getattr(app, "_folith_popup_guard", None) is None

    built = window_module.build_application([])

    installed = getattr(built, "_folith_popup_guard", None)
    assert isinstance(installed, popup_guard.PopupGuard)
    assert popup_guard.install(built) is installed


def _forbid_top_level_widgets(monkeypatch):
    def forbidden():
        raise AssertionError("popup guard must not walk topLevelWidgets()")
    monkeypatch.setattr(QApplication, "topLevelWidgets", staticmethod(forbidden))


def test_owner_move_hide_and_close_do_not_walk_top_level_widgets(
        app, guard, host, monkeypatch):
    _forbid_top_level_widgets(monkeypatch)
    popup, _anchor_widget, closed = _open_popover(host, app, monkeypatch)
    host.move(host.x() + 40, host.y() + 30)
    app.processEvents()
    assert not popup.isVisible() and closed == [True]

    popup2, _anchor_widget2, closed2 = _open_popover(host, app, monkeypatch)
    host.hide()
    app.processEvents()
    assert not popup2.isVisible() and closed2 == [True]
    host.show()
    app.processEvents()

    popup3, _anchor_widget3, closed3 = _open_popover(host, app, monkeypatch)
    host.close()
    app.processEvents()
    assert not popup3.isVisible() and closed3 == [True]


def test_foreground_loss_closes_popover_menu_dropdown_and_tooltip_without_walk(
        app, guard, host, monkeypatch):
    _forbid_top_level_widgets(monkeypatch)

    popup, _anchor_widget, closed = _open_popover(host, app, monkeypatch)
    app.applicationStateChanged.emit(Qt.ApplicationState.ApplicationInactive)
    assert not popup.isVisible() and closed == [True]
    app.applicationStateChanged.emit(Qt.ApplicationState.ApplicationActive)
    app.processEvents()

    menu = QMenu(host)
    menu.addAction("Do something")
    menu.popup(host.mapToGlobal(QPoint(20, 20)))
    app.processEvents()
    assert menu.isVisible()
    app.applicationStateChanged.emit(Qt.ApplicationState.ApplicationInactive)
    app.processEvents()
    assert not menu.isVisible() and app.activePopupWidget() is None
    app.applicationStateChanged.emit(Qt.ApplicationState.ApplicationActive)
    app.processEvents()

    combo = QComboBox(host)
    combo.addItems(["one", "two"])
    combo.show()
    app.processEvents()
    combo.showPopup()
    app.processEvents()
    assert app.activePopupWidget() is not None
    app.applicationStateChanged.emit(Qt.ApplicationState.ApplicationInactive)
    app.processEvents()
    assert app.activePopupWidget() is None and not combo.view().isVisible()
    app.applicationStateChanged.emit(Qt.ApplicationState.ApplicationActive)
    app.processEvents()

    QToolTip.showText(host.mapToGlobal(QPoint(20, 20)), "context tip", host)
    app.processEvents()
    assert QToolTip.isVisible()
    app.applicationStateChanged.emit(Qt.ApplicationState.ApplicationInactive)
    app.processEvents()
    assert not QToolTip.isVisible()
    app.applicationStateChanged.emit(Qt.ApplicationState.ApplicationActive)
    app.processEvents()
