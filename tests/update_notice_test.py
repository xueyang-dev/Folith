"""#518/CX-16: launch-time update check — cache, privacy, wiring and the pill."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from folith.qt.update_notice import (  # noqa: E402
    CACHE_SECONDS, RETRY_SECONDS, UpdateNotice, _newer,
)


class _Runner:
    """Runs the submitted work synchronously and records it."""

    def __init__(self) -> None:
        self.labels: list[str] = []

    def submit(self, work, *, on_done=None, on_error=None, label=""):  # noqa: ANN001
        self.labels.append(label)
        try:
            result = work()
        except Exception as exc:  # noqa: BLE001 - mirrors TaskRunner
            if on_error is not None:
                on_error(str(exc))
            return None
        if on_done is not None:
            on_done(result)
        return None


def _checker(calls, result):
    def check(current):
        calls.append(current)
        return dict(result)
    return check


def _write_cache(directory: Path, *, state: str, latest: str, age: float,
                 now: float = 1000.0) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "update-notice.json").write_text(json.dumps({
        "checked_at": now - age, "state": state, "latest": latest,
        "url": "https://example.invalid/r", "notes": "changes",
    }), encoding="utf-8")


def _fake_window(tmp_path):
    from folith.qt.views import HomeView

    return SimpleNamespace(home=HomeView(), paths=SimpleNamespace(data_dir=tmp_path))


@pytest.fixture(scope="module", autouse=True)
def _qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture()
def update_enabled(monkeypatch):
    """Tests exercise the wiring; the pytest guard is normally on."""
    from folith.qt import update_check

    monkeypatch.setattr(update_check, "disabled", lambda: False)
    return update_check


# ---------------------------------------------------------------------------
# cache states (CX-16: current/failed were written but never reused)
# ---------------------------------------------------------------------------
def test_fresh_current_cache_needs_no_request(tmp_path):
    calls = []
    _write_cache(tmp_path, state="current", latest="0.8.6", age=10)
    notice = UpdateNotice(tmp_path, now=lambda: 1000.0,
                          checker=_checker(calls, {"state": "newer", "latest": "9.9.9"}))
    assert notice.fresh() is True
    assert notice.cached("0.8.6") is False
    assert notice.check("0.8.6") is False
    assert calls == [], "a fresh current/failed cache must suppress the request"


def test_fresh_failed_cache_is_reused_until_ttl(tmp_path):
    calls = []
    _write_cache(tmp_path, state="failed", latest="", age=RETRY_SECONDS / 2)
    notice = UpdateNotice(tmp_path, now=lambda: 1000.0,
                          checker=_checker(calls, {"state": "failed"}))
    assert notice.check("0.8.6") is False
    assert calls == []
    # past the retry window it asks again
    _write_cache(tmp_path, state="failed", latest="", age=RETRY_SECONDS + 1)
    assert UpdateNotice(tmp_path, now=lambda: 1000.0,
                        checker=_checker(calls, {"state": "failed"})).check("0.8.6") is False
    assert calls == ["0.8.6"]


def test_expired_newer_cache_requests_again(tmp_path):
    calls = []
    _write_cache(tmp_path, state="newer", latest="0.9.0", age=CACHE_SECONDS + 1)
    notice = UpdateNotice(tmp_path, now=lambda: 1000.0,
                          checker=_checker(calls, {"state": "newer", "latest": "0.9.1"}))
    assert notice.check("0.8.6") is True
    assert calls == ["0.8.6"]
    assert notice.latest == "0.9.1"


def test_corrupted_cache_does_not_crash_and_requests_once(tmp_path):
    (tmp_path / "update-notice.json").write_text("{not json", encoding="utf-8")
    calls = []
    notice = UpdateNotice(tmp_path, now=lambda: 1000.0,
                          checker=_checker(calls, {"state": "failed"}))
    assert notice.fresh() is False
    assert notice.check("0.8.6") is False
    assert calls == ["0.8.6"]
    # the failed result is remembered; a second launch does not ask again
    assert UpdateNotice(tmp_path, now=lambda: 1000.0,
                        checker=_checker(calls, {"state": "failed"})).check("0.8.6") is False
    assert calls == ["0.8.6"]


def test_installed_version_hides_cached_notice_using_online_comparison(tmp_path):
    calls = []
    _write_cache(tmp_path, state="newer", latest="9.0.0", age=10)
    notice = UpdateNotice(tmp_path, now=lambda: 1000.0, checker=_checker(calls, {}))
    assert notice.cached("9.0.0") is False
    assert notice.cached("9.1.0") is False
    # packaging.Version considers 9.0 and 9.0.0 equal (the old local tuple did not)
    assert _newer("9.0", "9.0.0") is False
    assert _newer("9.0.0", "9.0") is False
    assert _newer("9.0.1", "9.0") is True
    assert calls == []


def test_newer_cache_is_shown_on_a_warm_launch_without_requests(tmp_path, update_enabled):
    _write_cache(tmp_path, state="newer", latest="9.9.9", age=10)
    from folith.qt import support

    def boom(*_a, **_k):
        raise AssertionError("a warm launch must not touch the network")

    original = support.check_for_update
    support.check_for_update = boom
    try:
        window = _fake_window(tmp_path)
        runner = _Runner()
        notice = UpdateNotice(tmp_path, now=lambda: 1000.0, checker=_checker([], {}))
        update_enabled.start(window, runner, notice=notice)
        assert runner.labels == []
        assert "9.9.9" in window.home.update_pill.text()
        assert not window.home.update_pill.isHidden()
    finally:
        support.check_for_update = original


def test_cold_launch_shows_the_pill_after_the_background_result(tmp_path, update_enabled,
                                                               monkeypatch):
    calls = []
    monkeypatch.setattr("folith.qt.support.check_for_update",
                        _checker(calls, {"state": "newer", "latest": "9.9.9",
                                         "url": "u", "notes": "n"}))
    window = _fake_window(tmp_path)
    runner = _Runner()
    update_enabled.start(window, runner)
    from folith.qt import support
    assert calls == [support.about_view()["version"]]
    assert "9.9.9" in window.home.update_pill.text()
    assert not window.home.update_pill.isHidden()


# ---------------------------------------------------------------------------
# privacy mode, explicit off switch, manual-check sync
# ---------------------------------------------------------------------------
def test_privacy_mode_skips_silently_without_cache_or_request(tmp_path, update_enabled,
                                                              monkeypatch):
    calls = []
    monkeypatch.setattr("folith.privacy_mode.privacy_mode_blocks",
                        lambda *_a, **_k: "隐私模式已拦截非本机请求。")
    notice = UpdateNotice(tmp_path, checker=_checker(calls, {"state": "newer", "latest": "9.9.9"}))
    assert notice.check("0.8.6") is False
    assert calls == []
    assert not (tmp_path / "update-notice.json").exists(), "a privacy skip writes no cache"

    window = _fake_window(tmp_path)
    runner = _Runner()
    update_enabled.start(window, runner)
    assert calls == [], "Privacy Mode must not issue the request"
    assert window.home.update_pill.isHidden()


def test_explicit_switch_disables_the_launch_check(tmp_path, monkeypatch):
    from folith.qt import update_check

    monkeypatch.setenv(update_check.DISABLE_ENV, "1")
    window = _fake_window(tmp_path)
    runner = _Runner()
    update_check.start(window, runner)
    assert runner.labels == []
    assert window.home.update_pill.isHidden()


def test_selftest_and_pytest_environments_are_off(tmp_path, monkeypatch):
    from folith.qt import update_check

    monkeypatch.delenv(update_check.DISABLE_ENV, raising=False)
    monkeypatch.setenv("FOLITH_SELFTEST", "1")
    assert update_check.disabled() is True
    monkeypatch.delenv("FOLITH_SELFTEST", raising=False)
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "tests/update_notice_test.py::x")
    assert update_check.disabled() is True


def test_manual_check_syncs_the_pill_and_the_cache(tmp_path, update_enabled):
    from PySide6.QtCore import QObject, Signal

    class _Controller(QObject):
        changed = Signal()

    window = _fake_window(tmp_path)
    controller = _Controller()
    controller.state, controller.latest = "newer", "9.8.7"
    controller.url, controller.notes = "https://example.invalid/r", "notes"
    update_enabled.sync_controller(window, controller)
    controller.changed.emit()
    assert "9.8.7" in window.home.update_pill.text()
    assert not window.home.update_pill.isHidden()
    cached = json.loads((tmp_path / "updates" / "update-notice.json").read_text())
    assert cached["state"] == "newer" and cached["latest"] == "9.8.7"


# ---------------------------------------------------------------------------
# the CX-16 blocker: a cached launch must construct the real window
# ---------------------------------------------------------------------------
def test_warm_cache_launch_constructs_the_real_window(tmp_path, monkeypatch,
                                                      update_enabled):
    from PySide6.QtWidgets import QApplication

    QApplication.instance() or QApplication([])
    from folith.desktop import paths as desktop_paths
    from folith.qt import adapter, window as window_module

    data = tmp_path / "data"
    data.mkdir()
    for key in ("FOLITH_OUTPUT_DIR", "FOLITH_DESKTOP_DATA_DIR"):
        monkeypatch.setenv(key, str(data))
    monkeypatch.setenv("FOLITH_DESKTOP_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("FOLITH_QT_SETTINGS_DIR", str(tmp_path / "settings"))
    monkeypatch.setenv("FOLITH_SKIP_ONBOARDING", "1")
    paths = desktop_paths.resolve_paths()
    import time as _time
    _write_cache(Path(paths.data_dir) / "updates", state="newer", latest="9.9.9",
                 age=10, now=_time.time())

    def boom(*_a, **_k):
        raise AssertionError("a warm launch must not touch the network")

    monkeypatch.setattr("folith.qt.support.check_for_update", boom)
    window = window_module.MainWindow(
        adapter.EngineConfig(provider="自定义中转站", model="stub-model",
                             api_key="k", target_lang="简体中文"),
        paths, None)
    try:
        assert not window.home.update_pill.isHidden(), "the cached notice must be shown"
        assert "9.9.9" in window.home.update_pill.text()
    finally:
        window.timer.stop()
        window._closing_accepted = True
        window.close()
        window.deleteLater()
        QApplication.processEvents()


def test_noninteractive_entries_never_request_or_show_a_pill(tmp_path, monkeypatch):
    """CX-101: soak preflight / desktop probes run with FOLITH_QT_NONINTERACTIVE."""
    from folith.qt import update_check

    monkeypatch.delenv(update_check.DISABLE_ENV, raising=False)
    monkeypatch.delenv("FOLITH_SELFTEST", raising=False)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setenv("FOLITH_QT_NONINTERACTIVE", "1")
    assert update_check.disabled() is True

    window = _fake_window(tmp_path)
    runner = _Runner()
    update_check.start(window, runner)
    assert runner.labels == []
    assert window.home.update_pill.isHidden()
    assert not (tmp_path / "updates" / "update-notice.json").exists()


def test_privacy_mode_hides_a_warm_cache_pill_and_keeps_the_cache(tmp_path, update_enabled,
                                                                 monkeypatch):
    """CX-101: privacy must be decided before a cached notice is displayed."""
    import time as _time

    _write_cache(tmp_path, state="newer", latest="9.9.9", age=10, now=_time.time())
    before = (tmp_path / "update-notice.json").read_text()
    monkeypatch.setattr("folith.privacy_mode.privacy_mode_blocks",
                        lambda *_a, **_k: "隐私模式已拦截非本机请求。")
    window = _fake_window(tmp_path)
    runner = _Runner()
    update_enabled.start(window, runner)
    assert runner.labels == [], "privacy must stop before the background work is queued"
    assert window.home.update_pill.isHidden()
    assert (tmp_path / "update-notice.json").read_text() == before


# ---------------------------------------------------------------------------
# CX-108: one gate for every scripted entry + explicit disable semantics
# ---------------------------------------------------------------------------
def _interactive(monkeypatch):
    """Pretend an interactive launch: no scripted context, no pytest marker."""
    from folith.qt import update_check

    monkeypatch.setattr(update_check, "scripted_context", lambda: False)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    for name in (update_check.NONINTERACTIVE_ENV, "FOLITH_SELFTEST",
                 "FOLITH_DISABLE_UPDATE_CHECK"):
        monkeypatch.delenv(name, raising=False)


def test_disable_value_semantics(monkeypatch):
    from folith.qt import update_check

    _interactive(monkeypatch)
    assert update_check.requested() is None
    assert update_check.disabled() is False, "an interactive launch checks by default"
    for value in ("0", "false", "no", "off", " FALSE "):
        monkeypatch.setenv(update_check.DISABLE_ENV, value)
        assert update_check.requested() is False
        assert update_check.disabled() is False, value
    for value in ("1", "true", "yes", "on", "2", "maybe"):
        monkeypatch.setenv(update_check.DISABLE_ENV, value)
        assert update_check.requested() is True
        assert update_check.disabled() is True, value
    # A scripted marker always wins over an inherited explicit "0".
    monkeypatch.setenv(update_check.DISABLE_ENV, "0")
    monkeypatch.setenv(update_check.NONINTERACTIVE_ENV, "1")
    monkeypatch.setattr(update_check, "scripted_context", lambda: True)
    assert update_check.disabled() is True


def test_scripted_entry_forces_off_even_with_inherited_zero(tmp_path, monkeypatch):
    from folith.qt import update_check

    monkeypatch.setenv(update_check.DISABLE_ENV, "0")
    monkeypatch.delenv(update_check.NONINTERACTIVE_ENV, raising=False)
    update_check.scripted_entry("startup_measure")
    assert update_check.disabled() is True
    window = _fake_window(tmp_path)
    runner = _Runner()
    update_check.start(window, runner)
    assert runner.labels == []
    assert window.home.update_pill.isHidden()


@pytest.mark.parametrize("entry,argv", [
    ("smoke", ["qt_client.py", "--smoke", "--allow-second-instance"]),
    ("selftest", ["qt_client.py", "--selftest"]),
    ("startup_measure", ["scripts/measure_startup_window.py"]),
    ("source_context_evidence", ["scripts/source_context_evidence.py"]),
    ("term_workflow_evidence", ["scripts/term_workflow_evidence.py"]),
    ("desktop_probe", ["scripts/qt_desktop_probe.py"]),
    ("soak_preflight", ["scripts/candidate_soak_preflight.py"]),
])
def test_every_scripted_entry_context_makes_zero_update_requests(
        tmp_path, monkeypatch, entry, argv):
    """All non-interactive entry points go through the same gate (CX-108)."""
    import sys

    from folith.qt import update_check

    for name in (update_check.NONINTERACTIVE_ENV, "FOLITH_SELFTEST",
                 update_check.DISABLE_ENV):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    # The failure mode CX-108 found: the launcher inherits an explicit "0".
    monkeypatch.setenv(update_check.DISABLE_ENV, "0")
    monkeypatch.setattr(sys, "argv", [str(ROOT / argv[0])] + list(argv[1:]))
    assert update_check.disabled() is True, entry

    def boom(*_a, **_k):
        raise AssertionError(f"{entry} must not call the update transport")

    monkeypatch.setattr("folith.qt.support.check_for_update", boom)
    window = _fake_window(tmp_path)
    runner = _Runner()
    update_check.start(window, runner)
    assert runner.labels == [], entry
    assert window.home.update_pill.isHidden(), entry
    assert not (tmp_path / "updates" / "update-notice.json").exists(), entry


# ---------------------------------------------------------------------------
# CX-114: the update marker must not touch dialog/automation markers
# ---------------------------------------------------------------------------
def test_scripted_entry_only_disables_updates_and_leaves_dialog_markers_alone(
        tmp_path, monkeypatch):
    """scripted_entry expresses only 'no startup update', nothing else."""
    from folith.qt import update_check

    for name in (update_check.NONINTERACTIVE_ENV, "FOLITH_SELFTEST",
                 "FOLITH_EXIT_FORCE_PROMPT", update_check.DISABLE_ENV):
        monkeypatch.delenv(name, raising=False)
    # The evidence script deliberately clears these to drive real dialogs.
    monkeypatch.setenv("FOLITH_UI_LANGUAGE", "zh-CN")
    update_check.scripted_entry("term_workflow_evidence")
    assert os.environ.get(update_check.DISABLE_ENV) == "1"
    assert os.environ.get(update_check.NONINTERACTIVE_ENV) is None
    assert os.environ.get("FOLITH_SELFTEST") is None
    assert os.environ.get("FOLITH_EXIT_FORCE_PROMPT") is None


def test_term_workflow_evidence_keeps_real_dialogs_and_zero_update_requests(
        tmp_path, monkeypatch):
    """CX-114: inherited disable=0 must not re-enable updates nor skip dialogs.

    The real script clears FOLITH_QT_NONINTERACTIVE to drive modal term
    editing/preview/replace dialogs.  A previous scripted_entry() re-set it to 1,
    which made window._automation() auto-answer everything and the 8 evidence
    assertions fail.  Running the entry in-process with a stubbed update
    transport and the inherited "0" must exit 0 with zero update calls.
    """
    import importlib.util

    from folith.qt import update_check

    monkeypatch.setenv(update_check.DISABLE_ENV, "0")
    for name in (update_check.NONINTERACTIVE_ENV, "FOLITH_SELFTEST",
                 "FOLITH_EXIT_FORCE_PROMPT"):
        monkeypatch.delenv(name, raising=False)

    calls = []
    monkeypatch.setattr("folith.qt.support.check_for_update",
                        lambda *a, **k: calls.append(1) or {"state": "failed"})

    script = ROOT / "scripts" / "term_workflow_evidence.py"
    spec = importlib.util.spec_from_file_location("_term_workflow_evidence", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    out = tmp_path / "evidence"
    work = tmp_path / "work"
    monkeypatch.setattr(sys, "argv", [str(script), "--offscreen",
                                     "--out", str(out), "--work", str(work)])
    try:
        code = module.main()
    except SystemExit as exc:  # pragma: no cover - main() returns int
        code = exc.code or 0
    assert code == 0, "term workflow evidence must complete with real dialogs"
    assert calls == [], "no startup update request on a scripted entry"
    evidence = json.loads((out / "evidence.json").read_text(encoding="utf-8"))
    assert evidence["verdict"] == "pass"
    steps = [item for item in evidence["steps"] if isinstance(item, dict)]
    assert len(steps) >= 8, "the dialog-driven steps must actually run"
