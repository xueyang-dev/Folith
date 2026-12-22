"""P3-6 / G5 item 3: the UI export, walked through in a real window.

The kernel proofs already live in ``xliff12_schema_validation_test.py``. This
file covers what those cannot: a real window imports an SDLXLIFF and an
MQXLIFF, the locked rows are visible and read-only, a verified dialect exposes
bounded target write-back plus its support-boundary notice, a read-only
MQXLIFF does not, and the unchanged export is byte-identical to the file the
user picked.

``FOLITH_P36_SCREENSHOT_DIR`` turns on the screenshot step; without it the test
still asserts everything, so CI does not need a display server.
"""
from __future__ import annotations

import os
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["FOLITH_QT_NONINTERACTIVE"] = "1"

from io import BytesIO

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402

import core  # noqa: E402
from folith.desktop import paths as desktop_paths  # noqa: E402
from folith.interop.mqxliff import MQ_NS  # noqa: E402
from folith.qt import adapter, window as window_module  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures"
#: One SDLXLIFF with subsegment locks and one MQXLIFF with unit locks.
DIALECTS = (
    ("sdlxliff", FIXTURES / "sdlxliff" / "QuotesSample.docx.sdlxliff"),
    ("mqxliff", FIXTURES / "mqxliff" / "locked.mqxliff"),
)


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture()
def client(tmp_path, monkeypatch, app):
    from PySide6.QtCore import QCoreApplication, QEvent

    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("FOLITH_DESKTOP_DATA_DIR", str(data))
    monkeypatch.setenv("FOLITH_DESKTOP_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("FOLITH_OUTPUT_DIR", str(data))
    monkeypatch.setenv("FOLITH_QT_SETTINGS_DIR", str(tmp_path / "settings"))
    monkeypatch.setattr(core, "OUTPUT_DIR", data)
    main = window_module.MainWindow(adapter.EngineConfig(), desktop_paths.resolve_paths(), None)
    main.timer.stop()
    main.show()
    app.processEvents()
    yield main
    from qt_workers import drain_job_workers

    drain_job_workers(core)
    main.runner.abandon()
    main._closing_accepted = True
    main.close()
    app.removeEventFilter(main)
    main.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


def _wait(app, predicate, timeout=120.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return
        time.sleep(0.01)
    pytest.fail("timed out waiting for the window to finish")


def _screenshot(app, client, path: Path) -> None:
    client.raise_()
    client.activateWindow()
    for _ in range(12):
        app.processEvents()
        time.sleep(0.05)
    image = client.screen().grabWindow(int(client.winId()))
    assert not image.isNull()
    assert image.save(str(path))


@pytest.mark.parametrize("dialect,source", DIALECTS, ids=[item[0] for item in DIALECTS])
def test_dialect_import_is_read_only_and_exports_the_original(client, app, tmp_path,
                                                             dialect, source):
    original = source.read_bytes()
    client.import_paths([str(source)], open_result=True)
    _wait(app, lambda: client._current_job_id and not client._opening_job_id)
    app.processEvents()

    job_id = client._current_job_id
    state = core.load_job_state(job_id)
    assert state["xliff"]["dialect"] == dialect
    # Both SDLXLIFF and MQXLIFF (Slice B) keep locked/comment-anchored rows read-only
    # while unlocking editable rows for constrained round-trip write-back.
    readonly_rows = [pair for pair in state["pairs"] if pair.get("readonly")]
    editable_rows = [pair for pair in state["pairs"] if not pair.get("readonly")]
    assert readonly_rows and editable_rows

    # Verified SDLXLIFF and MQXLIFF expose bounded write-back plus the support-boundary notice.
    panel = client.workbench.delivery
    assert panel.bilingual_original.isVisibleTo(panel)
    if dialect == "sdlxliff":
        assert panel.bilingual_targets.isVisibleTo(panel)
        assert "经样本集验证的受限双向兼容，未经 Trados Studio 验证" in panel.bilingual_reason.text()
    elif dialect == "mqxliff":
        assert state["xliff"].get("roundtrip") is True
        assert panel.bilingual_targets.isVisibleTo(panel)
        assert "经样本验证的受限双向兼容，未经 memoQ 实机验证" in panel.bilingual_reason.text()
        assert "只支持原样导出" not in panel.bilingual_reason.text()
    else:
        assert not panel.bilingual_targets.isVisibleTo(panel)

    # A locked row shows the file's own target and cannot be edited.
    workbench = client.workbench
    workbench.select_segment(0)
    app.processEvents()
    assert workbench.target_edit.isReadOnly()
    assert not workbench.submit_button.isEnabled()
    assert not workbench.retranslate_button.isEnabled()
    assert workbench.target_edit.toPlainText() == (state["pairs"][0].get("target") or "")

    directory = os.environ.get("FOLITH_P36_SCREENSHOT_DIR")
    if directory:
        os.makedirs(directory, exist_ok=True)
        workbench.tabs.setCurrentWidget(workbench._pages["translate"])
        app.processEvents()
        _screenshot(app, client, Path(directory) / f"g5-{dialect}-workbench.png")
        workbench.tabs.setCurrentWidget(workbench._pages["deliver"])
        app.processEvents()
        _screenshot(app, client, Path(directory) / f"g5-{dialect}-delivery.png")

    # The unchanged export goes through the same signal the button emits.
    output = tmp_path / f"{dialect}-export{source.suffix}"
    client.export_bilingual_file(False, str(output))
    _wait(app, lambda: output.exists() and not client.runner.busy)
    assert output.read_bytes() == original, "dialect export must be byte-identical"


def test_generic_export_from_the_ui_matches_the_kernel_export(client, app, tmp_path):
    """P3-6 spot check: what the UI writes validates like the kernel's own export."""
    from lxml import etree

    source = FIXTURES / "xliff12" / "validators.en.xlf"
    client.import_paths([str(source)], open_result=True)
    _wait(app, lambda: client._current_job_id and not client._opening_job_id)
    job_id = client._current_job_id

    state = core.load_job_state(job_id)
    state["pairs"][0]["target"] = "This value should be false. [p3-6]"
    core.save_job_state(job_id, state)

    output = tmp_path / "ui-export.xlf"
    client.export_bilingual_file(True, str(output))
    _wait(app, lambda: output.exists() and not client.runner.busy)
    exported = output.read_bytes()

    # Same bytes the core produces for the same state: the UI adds no writer.
    kernel_copy = tmp_path / "kernel-export.xlf"
    core.export_xliff_task(job_id, kernel_copy, write_targets=True)
    assert exported == kernel_copy.read_bytes()

    # And it validates the way the kernel export does: the edited text changed,
    # no new schema error appeared, and the untouched units are identical.
    schema_dir = FIXTURES / "xliff12" / "schema"

    class _LocalXmlNamespace(etree.Resolver):
        def resolve(self, url, pubid, context):
            if url.endswith("xml.xsd"):
                return self.resolve_filename(str(schema_dir / "xml.xsd"), context)
            if url.startswith(("http://", "https://")):
                raise AssertionError(f"schema validation must not reach the network: {url}")
            return None

    def _load(filename: str):
        parser = etree.XMLParser(no_network=True)
        parser.resolvers.add(_LocalXmlNamespace())
        return etree.XMLSchema(etree.parse(str(schema_dir / filename), parser))

    def _issues(schema, data: bytes):
        schema.validate(etree.parse(BytesIO(data)))
        return [(item.line, item.column, item.message) for item in schema.error_log]

    for label, filename in (("strict", "xliff-core-1.2-strict.xsd"),
                            ("transitional", "xliff-core-1.2-transitional.xsd")):
        schema = _load(filename)
        before = _issues(schema, source.read_bytes())
        after = _issues(schema, exported)
        assert not [item for item in after if item not in before], label


def test_sdlxliff_target_writeback_from_ui_matches_kernel_export(client, app, tmp_path):
    source = FIXTURES / "sdlxliff" / "TTSExample.docx.sdlxliff"
    client.import_paths([str(source)], open_result=True)
    _wait(app, lambda: client._current_job_id and not client._opening_job_id)
    job_id = client._current_job_id

    panel = client.workbench.delivery
    assert panel.bilingual_targets.isVisibleTo(panel)
    assert "经样本集验证的受限双向兼容，未经 Trados Studio 验证" in panel.bilingual_reason.text()

    state = core.load_job_state(job_id)
    state["pairs"][0]["target"] = "Ziel und Umfang [SliceC]"
    core.save_job_state(job_id, state)

    output = tmp_path / "ui-export.sdlxliff"
    client.export_bilingual_file(True, str(output))
    _wait(app, lambda: output.exists() and not client.runner.busy)

    kernel_copy = tmp_path / "kernel-export.sdlxliff"
    core.export_xliff_task(job_id, kernel_copy, write_targets=True)
    assert output.read_bytes() == kernel_copy.read_bytes()


def test_readonly_legacy_sdlxliff_without_roundtrip_key_hides_writeback_ui(client, app, tmp_path):
    """CX-126: a legacy/read-only SDLXLIFF task missing 'roundtrip' must not advertise writeback."""
    source = FIXTURES / "sdlxliff" / "TTSExample.docx.sdlxliff"
    original = source.read_bytes()
    client.import_paths([str(source)], open_result=True)
    _wait(app, lambda: client._current_job_id and not client._opening_job_id)
    job_id = client._current_job_id

    state = core.load_job_state(job_id)
    state["xliff"].pop("roundtrip", None)
    core.save_job_state(job_id, state)

    client.open_job(job_id)
    _wait(app, lambda: not client._opening_job_id)
    app.processEvents()

    panel = client.workbench.delivery
    assert panel.bilingual_original.isVisibleTo(panel)
    assert not panel.bilingual_targets.isVisibleTo(panel)
    assert "只支持原样导出" in panel.bilingual_reason.text()
    assert "经样本集验证" not in panel.bilingual_reason.text()

    blocked_out = tmp_path / "blocked.sdlxliff"
    blocked_out.write_bytes(b"keep-blocked")
    client.export_bilingual_file(True, str(blocked_out))
    app.processEvents()
    assert blocked_out.read_bytes() == b"keep-blocked"

    orig_out = tmp_path / "legacy-orig.sdlxliff"
    client.export_bilingual_file(False, str(orig_out))
    _wait(app, lambda: orig_out.exists() and not client.runner.busy)
    assert orig_out.read_bytes() == original


def _mq_doc(body: str, *, xmlns: bool = True) -> bytes:
    root = f' xmlns:mq="{MQ_NS}"' if xmlns else ""
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<xliff version="1.2" xmlns="urn:oasis:names:tc:xliff:document:1.2"{root}>'
        '<file original="sample.txt" source-language="en" target-language="de" datatype="plaintext">'
        f'<header></header><body>{body}</body></file></xliff>'
    ).encode()


def test_mqxliff_target_writeback_from_ui_matches_kernel_export(client, app, tmp_path):
    source = FIXTURES / "mqxliff" / "locked.mqxliff"
    client.import_paths([str(source)], open_result=True)
    _wait(app, lambda: client._current_job_id and not client._opening_job_id)
    job_id = client._current_job_id

    panel = client.workbench.delivery
    assert panel.bilingual_targets.isVisibleTo(panel)
    assert "经样本验证的受限双向兼容，未经 memoQ 实机验证" in panel.bilingual_reason.text()

    state = core.load_job_state(job_id)
    editable = next(pair for pair in state["pairs"] if not pair.get("readonly"))
    editable["target"] = "Der Gletscher [SliceC]"
    core.save_job_state(job_id, state)

    output = tmp_path / "ui-export.mqxliff"
    client.export_bilingual_file(True, str(output))
    _wait(app, lambda: output.exists() and not client.runner.busy)

    kernel_copy = tmp_path / "kernel-export.mqxliff"
    core.export_xliff_task(job_id, kernel_copy, write_targets=True)
    assert output.read_bytes() == kernel_copy.read_bytes()


def test_readonly_spoof_mqxliff_hides_writeback_ui(client, app, tmp_path):
    """A .mqxliff whose only MQXliff string is note text stays read-only."""
    source = tmp_path / "spoof.mqxliff"
    payload = (
        '<xliff version="1.2" xmlns="urn:oasis:names:tc:xliff:document:1.2">'
        '<file original="a.txt" source-language="en" target-language="ja"><body>'
        f'<trans-unit id="u1"><source>Hello</source><target>Alt</target><note>{MQ_NS}</note></trans-unit>'
        '</body></file></xliff>'
    ).encode()
    source.write_bytes(payload)
    client.import_paths([str(source)], open_result=True)
    _wait(app, lambda: client._current_job_id and not client._opening_job_id)
    job_id = client._current_job_id
    state = core.load_job_state(job_id)
    assert state["xliff"]["dialect"] == "mqxliff"
    assert state["xliff"].get("roundtrip") is not True

    panel = client.workbench.delivery
    assert panel.bilingual_original.isVisibleTo(panel)
    assert not panel.bilingual_targets.isVisibleTo(panel)
    assert "只支持原样导出" in panel.bilingual_reason.text()
    assert "经样本验证" not in panel.bilingual_reason.text()

    blocked_out = tmp_path / "blocked.mqxliff"
    blocked_out.write_bytes(b"keep-blocked")
    client.export_bilingual_file(True, str(blocked_out))
    app.processEvents()
    assert blocked_out.read_bytes() == b"keep-blocked"

    orig_out = tmp_path / "spoof-orig.mqxliff"
    client.export_bilingual_file(False, str(orig_out))
    _wait(app, lambda: orig_out.exists() and not client.runner.busy)
    assert orig_out.read_bytes() == payload


def test_spoof_mqxliff_with_forced_roundtrip_still_hides_writeback(client, app, tmp_path):
    """Tampering the flag cannot advertise write-back without a real namespace declaration."""
    source = tmp_path / "spoof.mqxliff"
    payload = (
        '<xliff version="1.2" xmlns="urn:oasis:names:tc:xliff:document:1.2">'
        '<file original="a.txt" source-language="en" target-language="ja"><body>'
        '<trans-unit id="u1"><source>Hello</source><target>Alt</target></trans-unit>'
        '</body></file></xliff>'
    ).encode()
    source.write_bytes(payload)
    client.import_paths([str(source)], open_result=True)
    _wait(app, lambda: client._current_job_id and not client._opening_job_id)
    job_id = client._current_job_id

    state = core.load_job_state(job_id)
    state["xliff"]["roundtrip"] = True
    core.save_job_state(job_id, state)
    client.open_job(job_id)
    _wait(app, lambda: not client._opening_job_id)
    app.processEvents()

    panel = client.workbench.delivery
    assert panel.bilingual_original.isVisibleTo(panel)
    assert not panel.bilingual_targets.isVisibleTo(panel)
    assert "只支持原样导出" in panel.bilingual_reason.text()
    assert "经样本验证" not in panel.bilingual_reason.text()

    blocked_out = tmp_path / "blocked.mqxliff"
    blocked_out.write_bytes(b"keep-blocked")
    client.export_bilingual_file(True, str(blocked_out))
    app.processEvents()
    assert blocked_out.read_bytes() == b"keep-blocked"


def test_readonly_legacy_mqxliff_without_roundtrip_key_hides_writeback_ui(client, app, tmp_path):
    source = FIXTURES / "mqxliff" / "locked.mqxliff"
    original = source.read_bytes()
    client.import_paths([str(source)], open_result=True)
    _wait(app, lambda: client._current_job_id and not client._opening_job_id)
    job_id = client._current_job_id

    state = core.load_job_state(job_id)
    state["xliff"].pop("roundtrip", None)
    core.save_job_state(job_id, state)
    client.open_job(job_id)
    _wait(app, lambda: not client._opening_job_id)
    app.processEvents()

    panel = client.workbench.delivery
    assert panel.bilingual_original.isVisibleTo(panel)
    assert not panel.bilingual_targets.isVisibleTo(panel)
    assert "只支持原样导出" in panel.bilingual_reason.text()
    assert "经样本验证" not in panel.bilingual_reason.text()

    blocked_out = tmp_path / "blocked.mqxliff"
    blocked_out.write_bytes(b"keep-blocked")
    client.export_bilingual_file(True, str(blocked_out))
    app.processEvents()
    assert blocked_out.read_bytes() == b"keep-blocked"

    orig_out = tmp_path / "legacy-orig.mqxliff"
    client.export_bilingual_file(False, str(orig_out))
    _wait(app, lambda: orig_out.exists() and not client.runner.busy)
    assert orig_out.read_bytes() == original


def test_rejected_mq_extension_does_not_open_a_writable_task(client, app, tmp_path):
    source = tmp_path / "unknown.mqxliff"
    source.write_bytes(_mq_doc(
        '<trans-unit id="1"><source>Hi</source><mq:unknown-block/></trans-unit>'
    ))
    client.import_paths([str(source)], open_result=True)
    _wait(app, lambda: client._imports_active == 0 and not client.runner.busy)
    app.processEvents()
    assert not client._current_job_id
    panel = client.workbench.delivery
    assert not panel.bilingual_targets.isVisibleTo(panel)
    assert "经样本验证" not in panel.bilingual_reason.text()
    assert client.failures
