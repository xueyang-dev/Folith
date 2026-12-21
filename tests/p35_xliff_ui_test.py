"""Bilingual UI entry points use TaskRunner and preserve dialect restrictions."""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["FOLITH_QT_NONINTERACTIVE"] = "1"

import pytest
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

import core
from folith.desktop import paths as desktop_paths
from folith.qt import adapter, delivery_panel, views, window, xliff_io


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def client(tmp_path, monkeypatch, app):
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("FOLITH_DESKTOP_DATA_DIR", str(data))
    monkeypatch.setenv("FOLITH_DESKTOP_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("FOLITH_OUTPUT_DIR", str(data))
    monkeypatch.setenv("FOLITH_QT_SETTINGS_DIR", str(tmp_path / "settings"))
    monkeypatch.setattr(core, "OUTPUT_DIR", data)
    main = window.MainWindow(adapter.EngineConfig(), desktop_paths.resolve_paths(), None)
    main.timer.stop()
    main.show()
    app.processEvents()
    yield main
    from PySide6.QtCore import QCoreApplication, QEvent
    from qt_workers import drain_job_workers

    drain_job_workers(core)
    main.runner.abandon()
    main.timer.stop()
    main._closing_accepted = True
    main.close()
    app.removeEventFilter(main)
    main.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


def wait_for(app, predicate, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return
        time.sleep(0.01)
    pytest.fail("timed out waiting for GUI background operation")


def test_bilingual_extensions_are_accepted_for_drop():
    for extension in ("xlf", "xliff", "sdlxliff", "mqxliff"):
        assert views.HomeView._importable(f"sample.{extension}")
    assert not views.HomeView._importable("sample.invalid")


def test_delivery_offers_writeback_only_for_verified_formats(app):
    panel = delivery_panel.DeliveryWorkspace()
    panel.show()
    panel.set_bilingual_dialect("xliff12")
    app.processEvents()
    assert panel.bilingual_original.isVisible()
    assert panel.bilingual_targets.isVisible()
    assert panel.bilingual_reason.text() == ""

    panel.set_bilingual_dialect("xliff20", roundtrip=True)
    app.processEvents()
    assert panel.bilingual_original.isVisible()
    assert panel.bilingual_targets.isVisible()
    assert "未经 Trados / memoQ 实机回读" in panel.bilingual_reason.text()
    assert "只支持原样导出" not in panel.bilingual_reason.text()

    panel.set_bilingual_dialect("sdlxliff", roundtrip=True)
    app.processEvents()
    assert panel.bilingual_original.isVisible()
    assert panel.bilingual_targets.isVisible()
    assert "经样本集验证的受限双向兼容，未经 Trados Studio 验证" in panel.bilingual_reason.text()

    panel.set_bilingual_dialect("mqxliff", roundtrip=True)
    app.processEvents()
    assert panel.bilingual_original.isVisible()
    assert panel.bilingual_targets.isVisible()
    assert "经样本验证的受限双向兼容，未经 memoQ 实机验证" in panel.bilingual_reason.text()
    assert "只支持原样导出" not in panel.bilingual_reason.text()

    for args in (("xliff20", None), ("xliff20", False), ("sdlxliff", None),
                 ("sdlxliff", False), ("mqxliff", None), ("mqxliff", False)):
        panel.set_bilingual_dialect(args[0], roundtrip=args[1])
        assert panel.bilingual_original.isVisible()
        assert panel.bilingual_targets.isHidden()
        assert "只支持原样导出" in panel.bilingual_reason.text()
        assert "经样本验证的受限双向兼容" not in panel.bilingual_reason.text()
    panel.set_bilingual_dialect("")
    assert panel.bilingual_actions.isHidden()
    panel.close()


def test_window_import_export_run_on_worker_threads(client, app, tmp_path, monkeypatch):
    source = tmp_path / "sample.xlf"
    source.write_bytes(b'''<?xml version="1.0" encoding="UTF-8"?>
<xliff version="1.2" xmlns="urn:oasis:names:tc:xliff:document:1.2">
<file original="a" source-language="en" target-language="fr"><body>
<trans-unit id="1"><source>Hello</source><target>Bonjour</target></trans-unit>
</body></file></xliff>''')
    gui_thread = threading.get_ident()
    calls = []
    real_import, real_export = xliff_io.import_file, xliff_io.export_file

    def importing(*args, **kwargs):
        calls.append(("import", threading.get_ident()))
        return real_import(*args, **kwargs)

    def exporting(*args, **kwargs):
        calls.append(("export", threading.get_ident()))
        return real_export(*args, **kwargs)

    monkeypatch.setattr(xliff_io, "import_file", importing)
    monkeypatch.setattr(xliff_io, "export_file", exporting)
    client.import_paths([str(source)], open_result=True)
    wait_for(app, lambda: client._current_job_id and not client._opening_job_id)
    job_id = client._current_job_id
    assert core.load_job_state(job_id)["xliff"]["dialect"] == "xliff12"
    assert not client.workbench.delivery.bilingual_actions.isHidden()
    assert client.workbench.start_button.isHidden()
    assert not client.workbench.retry_action.isVisible()
    output = tmp_path / "output.xlf"
    client.export_bilingual_file(False, str(output))
    wait_for(app, output.exists)
    assert output.read_bytes() == source.read_bytes()
    state = core.load_job_state(job_id)
    state["pairs"][0]["target"] = "Salut"
    core.save_job_state(job_id, state)
    updated = tmp_path / "updated.xlf"
    client.export_bilingual_file(True, str(updated))
    wait_for(app, updated.exists)
    assert b"Salut" in updated.read_bytes()
    assert [name for name, _ in calls] == ["import", "export", "export"]
    assert all(thread_id != gui_thread for _, thread_id in calls)


def test_mixed_drop_reports_all_results_once(client, app, tmp_path, monkeypatch):
    bilingual = str(tmp_path / "sample.xlf")
    ordinary = str(tmp_path / "ordinary.txt")
    monkeypatch.setattr(xliff_io, "import_files", lambda paths, **kwargs: [{
        "result": {"filename": "sample.xlf", "job_id": "a", "report": {}}, "error": ""}])
    monkeypatch.setattr(adapter, "import_documents", lambda paths, config, **kwargs: [
        SimpleNamespace(filename="ordinary.txt", job_id="b", created=True, ok=True, error="")])
    received = []
    client.import_paths([bilingual, ordinary], open_result=False, on_result=received.append)
    wait_for(app, lambda: bool(received))
    assert len(received) == 1
    assert {item.filename for item in received[0]} == {"sample.xlf", "ordinary.txt"}
    assert all(item.ok for item in received[0])


def test_mixed_drop_completion_survives_sync_home_refresh(client, app, tmp_path, monkeypatch):
    """A synchronous refresh during an async home read must not swallow the callback.

    The ordinary import schedules an async library read; the bilingual import's
    ``refresh_home()`` then bumps the generation before that read lands.  The
    pending mixed-drop result still has to be delivered once.
    """
    wait_for(app, lambda: not client.runner.busy, timeout=5)
    bilingual_started = threading.Event()
    release_bilingual = threading.Event()
    async_read_started = threading.Event()
    release_async_read = threading.Event()
    real_list_jobs = adapter.list_jobs

    def gated_list_jobs():
        if threading.current_thread() is not threading.main_thread():
            async_read_started.set()
            release_async_read.wait(5)
        return real_list_jobs()

    def gated_bilingual_import(paths, **kwargs):
        bilingual_started.set()
        release_bilingual.wait(5)
        return [{"result": {"filename": "sample.xlf", "job_id": "a", "report": {}}, "error": ""}]

    monkeypatch.setattr(adapter, "list_jobs", gated_list_jobs)
    monkeypatch.setattr(xliff_io, "import_files", gated_bilingual_import)
    monkeypatch.setattr(adapter, "import_documents", lambda paths, config, **kwargs: [
        SimpleNamespace(filename="ordinary.txt", job_id="b", created=True, ok=True, error="")])

    received = []
    client.import_paths([str(tmp_path / "sample.xlf"), str(tmp_path / "ordinary.txt")],
                        open_result=False, on_result=received.append)
    try:
        wait_for(app, bilingual_started.is_set, timeout=5)
        wait_for(app, async_read_started.is_set, timeout=5)
        release_bilingual.set()
        wait_for(app, lambda: bool(received), timeout=5)
        release_async_read.set()
        wait_for(app, lambda: not client.runner.busy, timeout=5)
    finally:
        release_bilingual.set()
        release_async_read.set()
    assert len(received) == 1
    assert {item.filename for item in received[0]} == {"sample.xlf", "ordinary.txt"}
    assert all(item.ok for item in received[0])


#: The release gate ("no stall above 500 ms for a 1,000-unit import and export")
#: is asserted on every *real machine*, on macOS and Windows alike.  A shared CI
#: runner is a 2-vCPU VM where two worker threads parsing the same document
#: contend with the GUI thread for the GIL, so the same product measured 560 ms
#: there without any regression.  CI therefore guards against a *regression*
#: with a looser bound and always prints the measured value; the 1500 ms CI
#: exception was approved by the user on 2026-11-16 and applies only when the
#: ``CI`` environment variable is set.
REAL_MACHINE_BUDGET_MS = 500.0
CI_REGRESSION_BUDGET_MS = 1500.0


def _jank_budget_ms() -> float:
    """500 ms off CI (both platforms), 1500 ms on CI, an explicit value wins."""
    override = os.environ.get("FOLITH_P35_JANK_BUDGET_MS", "").strip()
    if override:
        return float(override)
    if os.environ.get("CI"):
        return CI_REGRESSION_BUDGET_MS
    return REAL_MACHINE_BUDGET_MS


def test_jank_budget_does_not_depend_on_the_platform(monkeypatch):
    """Override wins; CI gets 1500 ms; a real machine gets 500 ms on both systems."""
    monkeypatch.delenv("FOLITH_P35_JANK_BUDGET_MS", raising=False)
    monkeypatch.delenv("CI", raising=False)
    for platform in ("darwin", "win32", "linux"):
        monkeypatch.setattr("sys.platform", platform)
        assert _jank_budget_ms() == 500.0, platform

    monkeypatch.setenv("CI", "true")
    for platform in ("darwin", "win32", "linux"):
        monkeypatch.setattr("sys.platform", platform)
        assert _jank_budget_ms() == 1500.0, platform

    monkeypatch.setenv("FOLITH_P35_JANK_BUDGET_MS", "800")
    assert _jank_budget_ms() == 800.0
    monkeypatch.delenv("CI", raising=False)
    assert _jank_budget_ms() == 800.0, "an explicit override wins in both environments"


def test_thousand_units_import_export_keep_gui_responsive(client, app, tmp_path):
    source = tmp_path / "thousand.xlf"
    units = "".join(f'<trans-unit id="{i}"><source>Source {i}</source>'
                    f'<target>Target {i}</target></trans-unit>' for i in range(1000))
    source.write_text('<?xml version="1.0" encoding="UTF-8"?>'
                      '<xliff version="1.2" xmlns="urn:oasis:names:tc:xliff:document:1.2">'
                      '<file original="a" source-language="en" target-language="fr"><body>'
                      + units + '</body></file></xliff>', encoding="utf-8")
    ticks = []
    timer = QTimer()
    timer.setInterval(10)
    timer.timeout.connect(lambda: ticks.append(time.monotonic()))
    timer.start()
    client.import_paths([str(source)], open_result=True)
    wait_for(app, lambda: client._current_job_id and not client._opening_job_id, timeout=60)
    output = tmp_path / "thousand-export.xlf"
    client.export_bilingual_file(True, str(output))
    wait_for(app, lambda: output.exists() and not client.runner.busy, timeout=60)
    app.processEvents()
    timer.stop()
    assert len(core.load_job_state(client._current_job_id)["pairs"]) == 1000
    assert len(ticks) > 2
    maximum_ms = max(b - a for a, b in zip(ticks, ticks[1:])) * 1000
    budget = _jank_budget_ms()
    print(f"1000-unit import/export: max event-loop interval {maximum_ms:.1f} ms "
          f"(budget {budget:.0f} ms), {len(ticks)} samples")
    assert maximum_ms < budget
    screenshot = os.environ.get("FOLITH_P35_SCREENSHOT")
    if screenshot:
        assert app.platformName() not in {"offscreen", "minimal"}
        client.workbench.tabs.setCurrentWidget(client.workbench._pages["deliver"])
        client.raise_()
        client.activateWindow()
        for _ in range(10):
            app.processEvents()
            time.sleep(0.05)
        image = client.screen().grabWindow(int(client.winId()))
        assert not image.isNull()
        assert image.save(screenshot)
        print(f"real-window screenshot: {screenshot}; Qt platform: {app.platformName()}")


def test_mqxliff_writeback_matches_roundtrip_flag_and_real_namespace(tmp_path, monkeypatch):
    """UI gate stays aligned with export: explicit roundtrip plus a real MQXliff declaration."""
    from folith.interop.mqxliff import MQ_NS

    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path / "outputs")
    real = (Path(__file__).resolve().parent / "fixtures" / "mqxliff" / "locked.mqxliff").read_bytes()
    imported = core.import_xliff_task("locked.mqxliff", real)
    state = core.load_job_state(imported["job_id"])
    assert state["xliff"]["roundtrip"] is True
    assert xliff_io.can_write_targets(state, imported["job_id"]) is True
    assert xliff_io.confirmed_roundtrip(state, imported["job_id"]) is True

    state["xliff"]["roundtrip"] = False
    assert xliff_io.can_write_targets(state, imported["job_id"]) is False
    state["xliff"].pop("roundtrip")
    assert xliff_io.confirmed_roundtrip(state, imported["job_id"]) is False

    spoof = (
        '<xliff version="1.2" xmlns="urn:oasis:names:tc:xliff:document:1.2">'
        '<file original="a.txt" source-language="en" target-language="ja"><body>'
        f'<trans-unit id="u1"><source>Hello</source><target>Alt</target><note>{MQ_NS}</note></trans-unit>'
        '</body></file></xliff>'
    ).encode()
    spoof_job = core.import_xliff_task("spoof.mqxliff", spoof, roundtrip=True)
    spoof_state = core.load_job_state(spoof_job["job_id"])
    assert spoof_job["roundtrip"] is False
    assert xliff_io.can_write_targets(spoof_state, spoof_job["job_id"]) is False
    spoof_state["xliff"]["roundtrip"] = True
    assert xliff_io.can_write_targets(spoof_state, spoof_job["job_id"]) is False
    assert xliff_io.confirmed_roundtrip(spoof_state, spoof_job["job_id"]) is False

    assert xliff_io.can_write_targets({"xliff": {"dialect": "xliff12"}}) is True
    assert xliff_io.can_write_targets({"xliff": {"dialect": "xliff20", "roundtrip": True}}) is True
    assert xliff_io.can_write_targets({"xliff": {"dialect": "xliff20"}}) is False
    assert xliff_io.can_write_targets({"xliff": {"dialect": "sdlxliff", "roundtrip": True}}) is True
    assert xliff_io.can_write_targets({"xliff": {"dialect": "sdlxliff"}}) is False
    assert xliff_io.can_write_targets({"xliff": {"dialect": "mqxliff", "roundtrip": True}}) is False


def _plain_xliff() -> bytes:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<xliff version="1.2" xmlns="urn:oasis:names:tc:xliff:document:1.2">'
        '<file original="a.txt" source-language="en" target-language="ja"><body>'
        '<trans-unit id="u1"><source>Hello</source><target>Hi</target></trans-unit>'
        '</body></file></xliff>'
    ).encode()


class _DeliveryProbe:
    def __init__(self) -> None:
        self.dialect = None
        self.roundtrip = None
        self.segments = None

    def set_bilingual_dialect(self, dialect, *, roundtrip=None) -> None:
        self.dialect = dialect
        self.roundtrip = roundtrip

    def set_any_xliff_availability(self, segments, reason="") -> None:
        self.segments = segments


def test_warm_roundtrip_caches_namespace_until_source_bin_changes(tmp_path, monkeypatch):
    """A warmed MQXLIFF job must not read or parse source.bin again until it changes."""
    from folith.interop import xliff12

    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path / "outputs")
    real = (Path(__file__).resolve().parent / "fixtures" / "mqxliff" / "locked.mqxliff").read_bytes()
    imported = core.import_xliff_task("locked.mqxliff", real)
    job_id = imported["job_id"]
    state = core.load_job_state(job_id)
    assert xliff_io.warm_roundtrip(state, job_id) is True

    load_calls = {"n": 0}
    parse_calls = {"n": 0}
    real_load = core.load_source
    real_parse = xliff12.parse_xliff12

    def counting_load(job):
        load_calls["n"] += 1
        return real_load(job)

    def counting_parse(payload, *args, **kwargs):
        parse_calls["n"] += 1
        return real_parse(payload, *args, **kwargs)

    monkeypatch.setattr(core, "load_source", counting_load)
    monkeypatch.setattr(xliff12, "parse_xliff12", counting_parse)

    assert xliff_io.confirmed_roundtrip(state, job_id) is True
    assert xliff_io.can_write_targets(state, job_id) is True
    probe = _DeliveryProbe()
    xliff_io.sync_delivery_bilingual(probe, state, job_id)
    assert probe.dialect == "mqxliff" and probe.roundtrip is True
    assert probe.segments == len(state["pairs"])
    assert load_calls["n"] == 0
    assert parse_calls["n"] == 0

    source = core.job_dir(job_id) / "source.bin"
    before = source.stat()
    source.write_bytes(_plain_xliff())
    after = source.stat()
    assert (after.st_mtime_ns, after.st_size) != (before.st_mtime_ns, before.st_size)
    assert b"MQXliff" not in source.read_bytes()

    assert xliff_io.confirmed_roundtrip(state, job_id) is False
    assert load_calls["n"] == 1
    assert parse_calls["n"] == 1
    assert xliff_io.can_write_targets(state, job_id) is False
    assert load_calls["n"] == 1
    assert parse_calls["n"] == 1


def test_namespace_check_does_not_cache_a_patched_load_without_source_bin(tmp_path, monkeypatch):
    """Monkeypatching load_source with no source.bin must not stick the first answer."""
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path / "outputs")
    real = (Path(__file__).resolve().parent / "fixtures" / "mqxliff" / "locked.mqxliff").read_bytes()
    payloads = [real, _plain_xliff()]
    calls = {"n": 0}

    def fake_load(_job_id):
        calls["n"] += 1
        return payloads[calls["n"] - 1]

    monkeypatch.setattr(core, "load_source", fake_load)
    state = {"xliff": {"dialect": "mqxliff", "roundtrip": True}}
    job_id = "no-disk-mqxliff"
    assert (core.job_dir(job_id) / "source.bin").is_file() is False
    assert xliff_io.confirmed_roundtrip(state, job_id) is True
    assert xliff_io.can_write_targets(state, job_id) is False
    assert calls["n"] == 2


def test_open_job_warms_mqxliff_namespace_off_the_gui_thread(client, app, tmp_path, monkeypatch):
    """Opening and exporting must not read or parse the MQXLIFF on the GUI thread."""
    import sys

    from folith.interop import xliff12

    source = tmp_path / "locked.mqxliff"
    source.write_bytes(
        (Path(__file__).resolve().parent / "fixtures" / "mqxliff" / "locked.mqxliff").read_bytes())
    warm_on_gui: list[bool] = []
    real_warm = xliff_io.warm_roundtrip

    def spy_warm(state, job_id=None):
        warm_on_gui.append(threading.current_thread() is threading.main_thread())
        return real_warm(state, job_id)

    monkeypatch.setattr(xliff_io, "warm_roundtrip", spy_warm)

    gui_reads: list[tuple] = []
    real_load = core.load_source
    real_parse = xliff12.parse_xliff12

    def _via_xliff_io() -> bool:
        frame = sys._getframe(1)
        while frame is not None:
            if frame.f_code.co_filename.replace("\\", "/").endswith("/folith/qt/xliff_io.py"):
                return True
            frame = frame.f_back
        return False

    def counting_load(job_id):
        if threading.current_thread() is threading.main_thread() and _via_xliff_io():
            gui_reads.append(("load", job_id))
        return real_load(job_id)

    def counting_parse(payload, *args, **kwargs):
        if threading.current_thread() is threading.main_thread() and _via_xliff_io():
            gui_reads.append(("parse", len(payload)))
        return real_parse(payload, *args, **kwargs)

    monkeypatch.setattr(core, "load_source", counting_load)
    monkeypatch.setattr(xliff12, "parse_xliff12", counting_parse)

    client.import_paths([str(source)], open_result=True)
    wait_for(app, lambda: client._current_job_id and not client._opening_job_id, timeout=30)
    panel = client.workbench.delivery
    assert warm_on_gui and not any(warm_on_gui)
    assert panel.bilingual_targets.isVisibleTo(panel)
    assert "经样本验证的受限双向兼容，未经 memoQ 实机验证" in panel.bilingual_reason.text()
    assert gui_reads == []

    output = tmp_path / "warm-export.mqxliff"
    client.export_bilingual_file(True, str(output))
    wait_for(app, lambda: output.exists() and not client.runner.busy, timeout=30)
    assert gui_reads == []
