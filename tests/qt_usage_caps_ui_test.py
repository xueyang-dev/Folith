"""Usage-cap UI, task defaults and raise-and-continue on real runs.

The panel only fills caps and the multiplier helps one task without changing
the estimate formula.  The real pipeline test runs against a local
deterministic fake model and checks that already-translated batches are not
translated again when the cap is raised.
"""
from __future__ import annotations

import io
import json
import os
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["FOLITH_QT_NONINTERACTIVE"] = "1"
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

pytest.importorskip("PySide6")

from PySide6.QtCore import QEvent, QObject  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel, QPushButton  # noqa: E402

import core  # noqa: E402
from folith import usage_caps  # noqa: E402
from folith.application import task_setup  # noqa: E402
from folith.qt import adapter, i18n, library_text, preferences  # noqa: E402
from folith.qt.usage_cap_ui import (  # noqa: E402
    UsageCapRaiseDialog, UsageCapUIController,
)


@pytest.fixture(scope="module")
def qt_app():
    app = QApplication.instance() or QApplication([])
    yield app
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    settings_dir = tmp_path / "settings"
    monkeypatch.setenv("FOLITH_OUTPUT_DIR", str(data_dir))
    monkeypatch.setenv("FOLITH_DESKTOP_DATA_DIR", str(data_dir))
    monkeypatch.setenv("FOLITH_QT_SETTINGS_DIR", str(settings_dir))
    monkeypatch.setattr(core, "OUTPUT_DIR", data_dir, raising=False)
    from folith.storage import job_repository
    job_repository.invalidate_cache()
    yield data_dir
    job_repository.invalidate_cache()
    core._workflow_errors.reset("")


def _docx(texts: list[str]) -> bytes:
    from docx import Document

    buffer = io.BytesIO()
    document = Document()
    for text in texts:
        document.add_paragraph(text)
    document.save(buffer)
    return buffer.getvalue()


def _import(data_dir: Path, name: str, texts: list[str], *,
            config: adapter.EngineConfig | None = None) -> str:
    source = data_dir.parent / name
    source.write_bytes(_docx(texts))
    return _import_file(source, config)


def _import_file(source: Path,
                 config: adapter.EngineConfig | None = None) -> str:
    config = config or adapter.EngineConfig(target_lang="简体中文")
    return adapter.import_documents([source], config)[0].job_id


def _wait(app, predicate, timeout: float = 8.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        app.processEvents()
        time.sleep(0.02)
    return predicate()


def _task_state(job_id: str, *, pairs: int = 4) -> dict:
    state = core.new_job_state("cap-book.docx")
    state.update({
        "p1_done": True, "p2_done": False,
        "paras": [f"Segment {i}." for i in range(pairs)],
        "pairs": [{"segment_uid": f"u{i}", "source": f"Segment {i}.",
                   "target": "译文" if i < 2 else ""} for i in range(pairs)],
        "target_lang": "简体中文",
    })
    return state


# --------------------------------------------------------------------------
# policy / defaults
# --------------------------------------------------------------------------

def test_multiplier_rounds_up_and_adds_a_call_floor():
    assert task_setup.calls_cap_for_multiplier(38, 1.5) == 57
    assert task_setup.calls_cap_for_multiplier(8, 1.5) == 20
    assert task_setup.calls_cap_for_multiplier(2, 1.5) == 14
    assert task_setup.calls_cap_for_multiplier(38, 2) == 76
    assert task_setup.calls_cap_for_multiplier(0, 1.5) is None
    assert task_setup.calls_cap_for_multiplier(5, 2) == 17
    assert task_setup.calls_cap_for_multiplier(18, 1.5) == 30
    assert task_setup.calls_cap_for_multiplier(200, 1.5) == 300


def test_no_estimate_multiplier_stays_unlimited_with_a_reason():
    resolved = task_setup.resolve_usage_cap_default({"mode": "1.5"}, 0)
    assert (resolved["max_calls"], resolved["max_tokens"]) == (None, None)
    assert resolved["reason"] == "no_estimate"
    fixed = task_setup.resolve_usage_cap_default(
        {"mode": "fixed", "fixed": 20}, 0)
    assert (fixed["max_calls"], fixed["reason"]) == (20, "")


def test_old_tasks_without_caps_are_untouched(isolated):
    job_id = _import(isolated, "plain.docx", ["A sentence."])
    state = core.load_job_state(job_id)
    assert "usage_caps" not in state and "usage_cap_default" not in state
    view = adapter.task_setup_view(adapter.EngineConfig(), job_id)
    assert view["usage_caps"] is None and view["usage_cap_default"] is None
    adapter.apply_task_setup(adapter.EngineConfig(), job_id, {
        "target_lang": "简体中文", "strategy": {}, "delivery": {}})
    after = core.load_job_state(job_id)
    assert "usage_caps" not in after and "usage_cap_default" not in after
    assert usage_caps.status(job_id) is None
    assert not (core.job_dir(job_id) / usage_caps.COUNTER_FILE).exists()


def test_default_cap_only_applies_to_new_tasks(isolated):
    first_cfg = adapter.EngineConfig(
        target_lang="简体中文", usage_cap_default_mode="1.5")
    first = _import(isolated, "first.docx", ["First document sentence."],
                    config=first_cfg)
    state = core.load_job_state(first)
    assert state["usage_cap_default"] == {"mode": "1.5"}
    assert "usage_caps" not in state

    fixed_cfg = adapter.EngineConfig(
        target_lang="简体中文", usage_cap_default_mode="fixed",
        usage_cap_default_fixed=17)
    second = _import(isolated, "second.docx", ["Second document sentence."],
                     config=fixed_cfg)
    assert core.load_job_state(second)["usage_caps"] == {
        "max_calls": 17, "max_tokens": None}
    # Re-importing an old task (same content/context) keeps its own defaults.
    # Same file on disk: regenerating a docx changes its zip timestamps.
    again = _import_file(isolated.parent / "first.docx", config=fixed_cfg)
    assert again == first
    assert core.load_job_state(first).get("usage_caps") is None


def test_settings_default_cap_is_persisted_and_read_by_engine_config(qt_app):
    from folith.qt.dialogs import EngineDialog
    from folith.qt.workers import TaskRunner

    dialog = EngineDialog(adapter.EngineConfig(
        usage_cap_default_mode="1.5"), TaskRunner())
    try:
        dialog.show_page("defaults")
        dialog.resize(860, 600)
        dialog.show()
        qt_app.processEvents()
        assert dialog.usage_cap_title.text() == "新任务自动带上的上限"
        assert dialog.usage_cap_hint.text() == "到 80% 提醒，到上限停下，译好的都保留"
        assert dialog.usage_cap_example.text() == "例：预计 38 次的书，上限会填 57 次。"
        assert dialog.usage_cap_example.isVisible()
        assert (dialog.usage_cap_mode.mapTo(
            dialog.usage_cap_block, dialog.usage_cap_mode.rect().topLeft()).y()
            >= dialog.usage_cap_hint.mapTo(
                dialog.usage_cap_block,
                dialog.usage_cap_hint.rect().bottomLeft()).y())
        assert not dialog.usage_cap_fixed_row.isVisible()
        dialog.usage_cap_mode.button("off").click()
        assert dialog.usage_cap_hint.isHidden() and dialog.usage_cap_example.isHidden()
        dialog.usage_cap_mode.button("2").click()
        assert dialog.usage_cap_hint.isVisible()
        qt_app.processEvents()
        assert dialog.usage_cap_example.text() == "例：预计 38 次的书，上限会填 76 次。"
        assert dialog.usage_cap_example.isVisible()
        dialog.usage_cap_mode.button("fixed").click()
        assert dialog.usage_cap_fixed_row.isVisible()
        assert dialog.usage_cap_example.isHidden()
        dialog.usage_cap_fixed_edit.setText("37")
        dialog.flush_preferences()
        collected = dialog._collect()
        assert collected.usage_cap_default_mode == "fixed"
        assert collected.usage_cap_default_fixed == 37
    finally:
        dialog.close()
    assert preferences.usage_cap_default() == ("fixed", 37)
    loaded = adapter.EngineConfig.load()
    assert (loaded.usage_cap_default_mode, loaded.usage_cap_default_fixed) == (
        "fixed", 37)
    # The factory default remains "off".
    settings = preferences.settings()
    settings.clear()
    settings.sync()
    assert preferences.usage_cap_default() == ("off", 50)


def test_fixed_count_options_in_all_seven_languages():
    labels = ['2 倍', '不设', '固定次数', '预计的 1.5 倍', '用量上限',
              '失败重试也算次数。', '预计约 {v0} 次',
              '例：预计 38 次的书，上限会填 {v0} 次。',
              '用量到上限已暂停',
              '译好的部分不会重译，也不会再占次数。']
    for code, _label in i18n.available_languages():
        path = i18n.catalog_path("qt", code)
        data = json.loads(path.read_text(encoding="utf-8"))
        for text in labels:
            assert data.get(text), (code, text)
        if code != "zh-CN":
            assert data["固定次数"] != "固定次数", code
            assert data["用量到上限已暂停"] != "用量到上限已暂停", code


# --------------------------------------------------------------------------
# prepare page row + small panel
# --------------------------------------------------------------------------

def _panel_for(qt_app, job_id: str, *, config=None):
    from folith.qt.setup_panel import TaskSetupPanel

    config = config or adapter.EngineConfig(target_lang="简体中文")
    panel = TaskSetupPanel()
    panel.set_choices(adapter.setup_choices())
    panel.load(adapter.task_setup_view(config, job_id))
    assert _wait(qt_app, lambda: bool(panel._size)), "source size did not load"
    qt_app.processEvents()
    return panel


def _pick_cap(panel, value):
    """Pick an entry the way a user does: the change is an ``activated``."""
    box = panel.usage_cap_choice
    index = box.findData(value)
    box.setCurrentIndex(index)
    box.activated.emit(index)


def test_prepare_row_opens_panel_and_multiplier_fills_calls_only(qt_app, isolated):
    job_id = _import(isolated, "row.docx", ["A sentence."])
    panel = _panel_for(qt_app, job_id)
    try:
        assert panel.usage_cap_choice.accessibleName() == "用量上限"
        assert panel.usage_cap_summary() == "不限"
        assert panel.usage_cap_panel.isHidden()
        _pick_cap(panel, "fixed")
        qt_app.processEvents()
        assert not panel.usage_cap_panel.isHidden()
        assert panel.usage_cap_panel.calls_edit.text() == ""
        assert panel.usage_cap_panel.tokens_edit.text() == ""
        assert "次" in panel.usage_cap_panel.hint_label.text()
        # The rule is in the tooltip and the screen-reader text, not on the page.
        assert "失败重试也算次数。" not in panel.usage_cap_panel.hint_label.text()
        assert "失败重试也算次数。" in panel.usage_cap_row.toolTip()
        # 38 estimated calls -> max(ceil(57), 43) = 57 calls, tokens stay blank.
        panel.usage_cap_panel.set_estimate(38)
        assert panel.usage_cap_panel.apply_multiplier() is True
        assert panel.usage_cap_panel.calls_edit.text() == "57"
        assert panel.usage_cap_panel.tokens_edit.text() == ""
        assert panel.usage_cap_panel.caps == {
            "max_calls": 57, "max_tokens": None}
        panel.usage_cap_panel.tokens_edit.setText("1500")
        panel.usage_cap_panel.set_estimate(8)
        assert panel.usage_cap_panel.apply_multiplier() is True
        assert panel.usage_cap_panel.calls_edit.text() == "20"
        assert panel.usage_cap_panel.tokens_edit.text() == "1500"
        assert panel.usage_cap_panel.caps == {
            "max_calls": 20, "max_tokens": 1500}
        assert "usage_caps" in panel._dirty
        assert panel.payload()["usage_caps"] == {
            "max_calls": 20, "max_tokens": 1500}
        # No money is rendered anywhere in the new panel/row.
        texts = []
        widgets = [panel.usage_cap_panel]
        for widget_type in (QLabel, QPushButton):
            widgets.extend(panel.usage_cap_panel.findChildren(widget_type))
        for widget in widgets:
            if isinstance(widget, (QLabel, QPushButton)):
                texts.append(widget.text())
            texts += [widget.toolTip(), widget.accessibleName(),
                      widget.accessibleDescription()]
        joined = "\n".join(str(t) for t in texts if t)
        for symbol in ("¥", "$", "€", "£", "元", "金额", "费用", "price", "cost"):
            assert symbol not in joined, symbol
        _pick_cap(panel, "")
        qt_app.processEvents()
        assert panel.usage_cap_panel.caps is None
        assert panel.usage_cap_panel.isHidden()
        assert panel.payload()["usage_caps"] is None
    finally:
        panel.close()
        panel.deleteLater()


def test_cap_by_estimate_follows_the_mode_until_a_number_is_typed(qt_app, isolated):
    job_id = _import(isolated, "follow.docx", ["A sentence about harbours."] * 60)
    panel = _panel_for(qt_app, job_id)
    try:
        def expected():
            return task_setup.calls_cap_for_multiplier(
                int(panel._current_estimate().get("calls") or 0), 1.5)

        _pick_cap(panel, "estimate")
        first = panel.usage_cap_panel.caps["max_calls"]
        assert first == expected()
        assert f"{first:,}" in panel.usage_cap_panel.hint_label.text()
        panel.mode_selector.button("快速").click()
        qt_app.processEvents()
        assert expected() != first
        assert panel.usage_cap_panel.caps["max_calls"] == expected()
        # A typed number is the user's own: it no longer follows the estimate.
        panel.usage_cap_panel.calls_edit.setText("77")
        assert panel.usage_cap_choice.value() == "fixed"
        panel.mode_selector.button("标准").click()
        qt_app.processEvents()
        assert panel.usage_cap_panel.caps == {"max_calls": 77, "max_tokens": None}
    finally:
        panel.close()
        panel.deleteLater()


def test_multiplier_without_estimate_does_not_fill_zero():
    from folith.qt.setup_panel import TaskSetupPanel

    panel = TaskSetupPanel()
    try:
        panel.load({
            "job_id": "", "filename": "scan.pdf", "started": False,
            "strategy": dict(task_setup.STRATEGY_PRESETS["标准"]),
            "strategy_preset": "标准", "delivery": {},
            "usage_caps": None, "usage_cap_default": {"mode": "1.5"},
        })
        panel.open_usage_cap_panel()
        assert panel.usage_cap_panel.calls_edit.text() == ""
        assert "没有预估" in panel.usage_cap_panel.note_label.text()
        assert "没有预估" in panel.usage_cap_summary()
        panel.usage_cap_panel.apply_multiplier()
        assert panel.usage_cap_panel.calls_edit.text() == ""
        assert panel.usage_cap_panel.caps is None
        assert panel.payload()["usage_caps"] is None
    finally:
        panel.close()
        panel.deleteLater()


def test_default_factor_resolves_from_estimate_on_prepare_page(qt_app, isolated):
    config = adapter.EngineConfig(
        target_lang="简体中文", usage_cap_default_mode="1.5")
    job_id = _import(isolated, "default.docx",
                     ["A sentence about harbours."] * 10, config=config)
    panel = _panel_for(qt_app, job_id, config=config)
    try:
        calls = int(panel._size.get("segments") or 0)
        assert calls > 0
        estimate = int(panel._current_estimate().get("calls") or 0)
        expected = task_setup.calls_cap_for_multiplier(estimate, 1.5)
        assert panel.usage_cap_panel.caps == {
            "max_calls": expected, "max_tokens": None}
        assert panel.usage_cap_summary() == f"{expected:,} 次"
        state = core.load_job_state(job_id)
        assert state["usage_caps"] == {
            "max_calls": expected, "max_tokens": None}
    finally:
        panel.close()
        panel.deleteLater()


def test_panel_caps_roundtrip_and_refuse_after_start(qt_app, isolated):
    job_id = _import(isolated, "roundtrip.docx", ["A sentence."])
    panel = _panel_for(qt_app, job_id)
    try:
        _pick_cap(panel, "fixed")
        panel.usage_cap_panel.calls_edit.setText("12")
        panel.usage_cap_panel.tokens_edit.setText("900")
        adapter.apply_task_setup(adapter.EngineConfig(target_lang="简体中文"),
                                 job_id, panel.payload())
    finally:
        panel.close()
        panel.deleteLater()
    assert core.load_job_state(job_id)["usage_caps"] == {
        "max_calls": 12, "max_tokens": 900}
    assert usage_caps.status(job_id)["max_calls"] == 12
    reopened = _panel_for(qt_app, job_id)
    try:
        assert reopened.usage_cap_panel.caps == {
            "max_calls": 12, "max_tokens": 900}
        assert reopened.usage_cap_summary() == "12 次 · 900 token"
    finally:
        reopened.close()
        reopened.deleteLater()
    state = core.load_job_state(job_id)
    state["p1_done"] = True
    core.save_job_state(job_id, state)
    state_file = core.job_state_path(job_id)
    before = state_file.read_bytes()
    with pytest.raises(adapter.AdapterError):
        adapter.apply_task_setup(
            adapter.EngineConfig(target_lang="简体中文"), job_id,
            {"target_lang": "简体中文", "strategy": {}, "delivery": {},
             "usage_caps": {"max_calls": 99, "max_tokens": None}})
    assert state_file.read_bytes() == before


# --------------------------------------------------------------------------
# status, banner and raise dialog
# --------------------------------------------------------------------------

def test_library_status_distinguishes_cap_stop_from_paused():
    row = adapter.JobRow(
        job_id="j", filename="book.docx", project_id=None,
        target_lang="简体中文", status_label="已暂停", progress_label="",
        runtime_status="paused", segment_count=10, updated_at="", active=False,
        runtime={"status": "paused",
                 "error": {"type": "UsageCapReachedError",
                           "message": "已到本任务的用量上限"}})
    status = library_text.status_of(row)
    assert status.text == "已到用量上限"
    assert status.tone == "warn"
    paused = adapter.JobRow(
        job_id="j", filename="book.docx", project_id=None,
        target_lang="简体中文", status_label="已暂停", progress_label="",
        runtime_status="paused", segment_count=10, updated_at="", active=False,
        runtime={"status": "paused", "error": None})
    assert library_text.status_of(paused).text == "已暂停"


class _FakeWindow:
    def __init__(self, current_job_id=None):
        self.resumed = 0
        self.refreshed = 0
        if current_job_id is not None:
            self._current_job_id = current_job_id

    def start_or_resume(self):
        self.resumed += 1

    def refresh_workbench(self, **_kwargs):
        self.refreshed += 1


class _FakeBench:
    def __init__(self, parent=None):
        from PySide6.QtWidgets import QVBoxLayout, QWidget
        self.widget = QWidget(parent)
        self._body = QVBoxLayout(self.widget)
        self.job_id = ""
        self._state = {}
        self._last_runtime = {}


def test_banner_warns_once_dismisses_and_cap_dialog_raises(qt_app, isolated):
    job_id = "bannerjob000001"
    state = _task_state(job_id, pairs=10)
    state["llm_usage"] = {"calls": 8, "total_tokens": 0}
    core.save_job_state(job_id, state)
    usage_caps.set_caps(job_id, max_calls=10)
    bench = _FakeBench()
    bench.job_id = job_id
    bench._state = core.load_job_state(job_id)
    bench._last_runtime = {"status": "running"}
    window = _FakeWindow()
    controller = UsageCapUIController(window)
    controller.install_workbench(bench.widget)
    # The fake bench needs the attributes the controller reads.
    bench.widget.job_id = job_id
    bench.widget._state = bench._state
    bench.widget._last_runtime = bench._last_runtime
    controller.workbench = bench.widget
    snapshot = controller.sync_workbench(bench.widget, bench._state)
    assert snapshot["warning"] is True
    assert controller.banner.mode == "warning"
    assert "8 / 10" in controller.banner.detail_label.text()
    assert controller.banner.action_button.text() == "调整上限"
    assert not controller.banner.progress.isHidden()
    assert controller.banner.progress.value() == 80
    # A later poll updates the numbers in place instead of returning early.
    state = core.load_job_state(job_id)
    state["llm_usage"] = {"calls": 9, "total_tokens": 0}
    core.save_job_state(job_id, state)
    usage_caps.set_caps(job_id, max_calls=10)
    bench._state = core.load_job_state(job_id)
    bench.widget._state = bench._state
    controller.sync_workbench(bench.widget, bench._state)
    assert controller.banner.mode == "warning"
    assert "9 / 10" in controller.banner.detail_label.text()
    assert controller.banner.progress.value() == 90
    controller.banner.dismiss_button.click()
    qt_app.processEvents()
    assert controller.banner.isHidden()
    controller.sync_workbench(bench.widget, bench._state)
    assert controller.banner.isHidden()

    # Cap reached: persistent banner with the primary raise action.
    state = core.load_job_state(job_id)
    state["llm_usage"] = {"calls": 10, "total_tokens": 0}
    core.save_job_state(job_id, state)
    usage_caps.set_caps(job_id, max_calls=10)
    bench._state = core.load_job_state(job_id)
    bench._last_runtime = {
        "status": "paused",
        "runtime": {"status": "paused",
                    "error": {"type": "UsageCapReachedError"}}}
    bench.widget._state = bench._state
    bench.widget._last_runtime = bench._last_runtime
    controller.sync_workbench(bench.widget, bench._state)
    assert controller.banner.mode == "cap"
    assert controller.banner.title_label.text() == "已到用量上限"
    assert controller.banner.action_button.text() == "调高并继续"
    assert controller.banner.dismiss_button.isHidden()
    assert controller.banner.progress.isHidden()
    controller.banner.action_button.click()
    qt_app.processEvents()
    dialog = controller.dialog
    assert isinstance(dialog, UsageCapRaiseDialog)
    assert dialog.isModal() is False
    assert dialog.isVisible()
    assert dialog.calls_edit.text() == "15"
    assert dialog.tokens_edit.text() == ""
    assert "40" not in dialog.windowTitle()
    texts = [dialog.title_label.text(), dialog.summary_label.text(),
             dialog.note_label.text(), dialog.confirm_button.text(),
             dialog.cancel_button.text()]
    assert not any(symbol in "\n".join(texts)
                   for symbol in ("¥", "$", "€", "£", "元", "金额", "费用"))
    with pytest.raises(ValueError):
        dialog.calls_edit.setText("abc")
        dialog.values()
    dialog.calls_edit.setText("11")
    dialog.confirm_button.click()
    qt_app.processEvents()
    assert controller.dialog is None or not controller.dialog.isVisible()
    assert window.resumed == 1
    assert usage_caps.status(job_id)["max_calls"] == 11
    assert controller.banner.isHidden()
    dialog.close()


# --------------------------------------------------------------------------
# real pipeline: cap stop -> raise -> continue -> finish, no retranslation
# --------------------------------------------------------------------------

def test_real_pipeline_cap_stop_raise_continue_does_not_retranslate(isolated):
    from scripts.d0_fake_llm_server import build_content
    from scripts.local_http_server import LocalThreadingHTTPServer

    requests: list[dict] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            return

        def do_POST(self):  # noqa: N802 - stdlib naming
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            user = "\n".join(str(m.get("content") or "") for m in
                             body.get("messages", [])
                             if m.get("role") == "user")
            content, kind = build_content(body)
            requests.append({"kind": kind, "user": user})
            payload = json.dumps({
                "id": "chatcmpl-cap", "object": "chat.completion",
                "created": int(time.time()), "model": body.get("model") or "m",
                "choices": [{"index": 0, "message": {"role": "assistant",
                                                     "content": content},
                             "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 0, "completion_tokens": 0,
                          "total_tokens": 0},
            }, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    server = LocalThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, args=(0.02,),
                              daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}/v1"
    texts = [f"Section {i:02d} marker{i:02d} describes a unique observation "
             f"about harbour tides and coastal restoration." for i in range(1, 61)]
    try:
        config = adapter.EngineConfig(
            provider="自定义中转站", model="d0-fake-model",
            api_key="sk-test", base_url=url, target_lang="简体中文",
            enable_review=False, auto_term=False,
            enable_understanding=False, use_tm=False)
        job_id = _import(isolated, "pipeline.docx", texts, config=config)
        view = adapter.task_setup_view(config, job_id)
        setup = dict(view)
        setup["strategy"] = dict(task_setup.STRATEGY_PRESETS["快速"])
        setup["strategy_preset"] = "快速"
        setup["strategy"]["knowledge_feedback"] = False
        setup["strategy"]["translation_concurrency"] = 1
        setup["delivery"] = dict(setup["delivery"])
        setup["usage_caps"] = {"max_calls": 1, "max_tokens": None}
        adapter.apply_task_setup(config, job_id, setup)

        source = core.load_source(job_id)
        assert adapter.start_job(job_id, "pipeline.docx", source, config)
        assert _wait_until_not_alive(job_id)
        runtime = core.load_runtime_state(job_id)
        assert runtime["status"] == "paused"
        assert runtime["error"]["type"] == "UsageCapReachedError"
        state = core.load_job_state(job_id)
        done_first = sum(1 for pair in state["pairs"]
                         if str(pair.get("target") or "").strip())
        assert 0 < done_first < len(texts)
        stage_progress = runtime.get("stage_progress") or {}
        assert stage_progress.get("total")
        assert round(100 * int(stage_progress.get("completed") or 0)
                     / int(stage_progress["total"])) == round(
                         100 * done_first / len(texts))
        row = next(row for row in adapter.list_jobs() if row.job_id == job_id)
        assert library_text.status_of(row).text == "已到用量上限"

        first_batch = _current_batch_markers(requests)
        assert first_batch and sum(map(len, first_batch)) == done_first
        assert len(requests) == 1

        class ResumeWindow:
            def __init__(self):
                self.resumed = 0

            def start_or_resume(self):
                self.resumed += 1
                st = core.load_job_state(job_id)
                assert adapter.start_job(job_id, str(st.get("filename") or
                                                     "pipeline.docx"),
                                         None, config)

        window = ResumeWindow()
        controller = UsageCapUIController(window)
        assert controller.raise_and_continue(
            job_id, 200, None, at_cap=True) is True
        assert window.resumed == 1
        assert _wait_until_not_alive(job_id)
        assert core.load_runtime_state(job_id)["status"] == "completed"
        final = core.load_job_state(job_id)
        assert sum(1 for pair in final["pairs"]
                   if str(pair.get("target") or "").strip()) == len(texts)
        assert len(requests) >= 2
        # Already translated current batches must never be requested again;
        # every segment is translated exactly once in the current-batch slot.
        batch_markers = _current_batch_markers(requests)
        seen: dict[str, int] = {}
        for markers in batch_markers:
            for marker in markers:
                seen[marker] = seen.get(marker, 0) + 1
        assert set(seen) == {f"marker{i:02d}" for i in range(1, 61)}
        assert all(count == 1 for count in seen.values()), seen
        assert set().union(*first_batch).isdisjoint(
            set().union(*batch_markers[1:]))
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _wait_until_not_alive(job_id: str, timeout: float = 60.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not adapter.job_is_alive(job_id):
            return True
        time.sleep(0.05)
    return not adapter.job_is_alive(job_id)


def _current_batch_markers(requests: list[dict]) -> list[list[str]]:
    batches: list[list[str]] = []
    for request in requests:
        user = str(request.get("user") or "")
        if "待翻译段落" not in user:
            continue
        current = user.rsplit("【待翻译段落", 1)[-1]
        batches.append(re.findall(r"marker\d\d", current))
    return batches


def test_start_path_applies_a_pending_default_cap_without_waiting_for_the_panel(
        isolated, monkeypatch):
    from types import SimpleNamespace

    from folith.qt import setup_launch

    config = adapter.EngineConfig(
        target_lang="简体中文", usage_cap_default_mode="1.5")
    job_id = _import(isolated, "start-default.docx",
                     ["A sentence about a harbour."] * 10, config=config)
    state = core.load_job_state(job_id)
    assert state.get("usage_caps") is None
    window = SimpleNamespace(config=config)
    panel = SimpleNamespace(_dirty_job=job_id,
                            source_size=lambda: {"segments": 10, "chars": 310})
    setup_launch._persist_pending_usage_cap(window, job_id, state, panel)
    saved = core.load_job_state(job_id)
    estimate = adapter.strategy_estimate(
        dict(adapter.task_setup_view(config, job_id)["strategy"]), 10, 310)["calls"]
    assert saved["usage_caps"] == {
        "max_calls": task_setup.calls_cap_for_multiplier(estimate, 1.5),
        "max_tokens": None}

    # No estimate -> the pending rule stays uncapped and never becomes zero.
    no_estimate = _import(isolated, "start-empty.docx", ["Another sentence."],
                          config=config)
    empty_state = core.load_job_state(no_estimate)
    monkeypatch.setattr(adapter, "source_size", lambda _job_id: {})
    setup_launch._persist_pending_usage_cap(
        window, no_estimate, empty_state,
        SimpleNamespace(_dirty_job=no_estimate, source_size=lambda: {}))
    assert core.load_job_state(no_estimate).get("usage_caps") is None


def _panel_without_estimate(qt_app, config, job_id):
    from folith.qt.setup_panel import TaskSetupPanel

    panel = TaskSetupPanel()
    panel.set_choices(adapter.setup_choices())
    panel._request_source_size = lambda _job_id: None
    panel.load(adapter.task_setup_view(config, job_id))
    qt_app.processEvents()
    assert panel._size == {}
    assert panel.usage_cap_panel.caps is None
    return panel


def test_default_multiplier_cap_survives_start_before_estimate(qt_app, isolated):
    from types import SimpleNamespace

    from folith.qt import setup_launch

    config = adapter.EngineConfig(
        target_lang="简体中文", usage_cap_default_mode="1.5")
    expected_size = None

    for name, path in (("top", "top-default.docx"),
                       ("panel", "panel-default.docx")):
        marker = f"{name} sentence"
        job_id = _import(isolated, path,
                         [f"A {marker} about the harbour."] * 10, config=config)
        state = core.load_job_state(job_id)
        assert state.get("usage_caps") is None
        assert state.get("usage_cap_default") == {"mode": "1.5"}
        panel = _panel_without_estimate(qt_app, config, job_id)
        assert "usage_caps" not in panel.payload()
        window = SimpleNamespace(
            config=config,
            workbench=SimpleNamespace(setup_panel=panel),
            _coach=None,
            _failure=lambda *args, **kwargs: None,
            refresh_workbench=lambda *args, **kwargs: None)
        try:
            # The user edits another preparation field before the async
            # estimate returns; the untouched cap must not be cleared.
            panel._dirty.add("project")
            if path == "top-default.docx":
                assert setup_launch.persist_pending_setup(window, job_id)
            else:
                setup_launch.apply_setup_and_dismiss_prepare_tip(
                    window, job_id, panel.payload())
                assert setup_launch.persist_pending_setup(window, job_id)
        finally:
            panel.close()
            panel.deleteLater()
        saved = core.load_job_state(job_id)
        size = adapter.source_size(job_id)
        strategy = dict(adapter.task_setup_view(config, job_id)["strategy"])
        calls = adapter.strategy_estimate(
            strategy, size.get("segments", 0), size.get("chars", 0))["calls"]
        expected = task_setup.calls_cap_for_multiplier(calls, 1.5)
        expected_size = expected
        assert saved.get("usage_cap_default") == {"mode": "1.5"}, name
        assert saved.get("usage_caps") == {
            "max_calls": expected, "max_tokens": None}, name
    assert expected_size


def test_raise_dialog_closes_on_task_switch_and_never_starts_the_new_task(
        qt_app, isolated):
    job_a = "switchjob000000a"
    job_b = "switchjob000000b"
    state_a = _task_state(job_a, pairs=8)
    state_a["llm_usage"] = {"calls": 10, "total_tokens": 0}
    core.save_job_state(job_a, state_a)
    usage_caps.set_caps(job_a, max_calls=10)
    state_b = _task_state(job_b, pairs=8)
    core.save_job_state(job_b, state_b)

    window = _FakeWindow(current_job_id=job_a)
    controller = UsageCapUIController(window)
    dialog = controller.open_raise_dialog(job_a, True)
    assert dialog is not None and dialog.isVisible()
    assert dialog.job_id == job_a

    # Switching the window to B closes the dialog at once.
    window._current_job_id = job_b
    controller.on_task_switched(job_b)
    qt_app.processEvents()
    assert dialog.isHidden()

    # Even a racing submit for A must not start the current task B.
    dialog.calls_edit.setText("15")
    dialog.confirm_button.click()
    qt_app.processEvents()
    assert window.resumed == 0
    assert "已切换" in controller.last_error
    assert "已切换" in dialog.error_label.text()
    assert "usage_caps" not in core.load_job_state(job_b)
    assert usage_caps.status(job_a)["max_calls"] == 10
    dialog.close()


def test_raise_submit_is_refused_when_window_switched_without_close_hook(
        qt_app, isolated):
    job_a = "switchrace00000a"
    job_b = "switchrace00000b"
    state_a = _task_state(job_a, pairs=8)
    state_a["llm_usage"] = {"calls": 10, "total_tokens": 0}
    core.save_job_state(job_a, state_a)
    usage_caps.set_caps(job_a, max_calls=10)
    core.save_job_state(job_b, _task_state(job_b, pairs=4))

    window = _FakeWindow(current_job_id=job_a)
    controller = UsageCapUIController(window)
    dialog = controller.open_raise_dialog(job_a, True)
    window._current_job_id = job_b
    assert dialog.confirm() is True  # emitted; controller refuses the submit
    assert window.resumed == 0
    assert "已切换" in controller.last_error
    assert "usage_caps" not in core.load_job_state(job_b)
    dialog.close()


def test_invalid_usage_cap_input_blocks_both_start_buttons(qt_app, isolated):
    from PySide6.QtGui import QIntValidator
    from types import SimpleNamespace

    from folith.qt import setup_launch

    config = adapter.EngineConfig(target_lang="简体中文")
    job_id = _import(isolated, "invalid-cap.docx", ["A sentence."],
                     config=config)
    panel = _panel_for(qt_app, job_id, config=config)
    panel.show()
    panel.activateWindow()
    qt_app.processEvents()
    try:
        assert isinstance(panel.usage_cap_panel.calls_edit.validator(),
                          QIntValidator)
        assert isinstance(panel.usage_cap_panel.tokens_edit.validator(),
                          QIntValidator)
        panel.open_usage_cap_panel()
        panel.usage_cap_panel.calls_edit.setText("50次")
        qt_app.processEvents()
        assert panel.usage_cap_panel.invalid()
        assert panel.usage_cap_panel.invalid_field() == "calls"
        emitted = []
        panel.startRequested.connect(emitted.append)
        panel.start_button.click()
        qt_app.processEvents()
        assert emitted == []
        assert panel.usage_cap_panel.calls_edit.hasFocus()
        assert "usage_caps" not in core.load_job_state(job_id)

        # "0" is rejected too and the tokens field can be the invalid one.
        panel.usage_cap_panel.calls_edit.setText("")
        panel.usage_cap_panel.tokens_edit.setText("0")
        qt_app.processEvents()
        assert panel.usage_cap_panel.invalid_field() == "tokens"
        panel.start_button.click()
        qt_app.processEvents()
        assert emitted == []
        assert panel.usage_cap_panel.tokens_edit.hasFocus()

        # The top-bar path refuses the same invalid state and does not save.
        window = SimpleNamespace(
            config=config,
            workbench=SimpleNamespace(setup_panel=panel),
            _coach=None,
            _failure=lambda *args, **kwargs: None,
            refresh_workbench=lambda *args, **kwargs: None)
        panel._dirty.add("project")
        before = core.load_job_state(job_id)
        assert not setup_launch.persist_pending_setup(window, job_id)
        setup_launch.apply_setup_and_dismiss_prepare_tip(
            window, job_id, panel.payload())
        after = core.load_job_state(job_id)
        assert after.get("usage_caps") == before.get("usage_caps")
        assert after.get("usage_cap_default") == before.get("usage_cap_default")
        assert panel.usage_cap_panel.tokens_edit.hasFocus()
    finally:
        panel.close()
        panel.deleteLater()


def test_cap_input_unit_columns_align_in_panel_and_dialog(qt_app, isolated):
    job_id = _import(isolated, "align-cap.docx", ["A sentence."])
    panel = _panel_for(qt_app, job_id)
    panel.show()
    panel.open_usage_cap_panel()
    qt_app.processEvents()
    try:
        panel.usage_cap_panel.calls_edit.setText("12")
        panel.usage_cap_panel.tokens_edit.setText("34")
        qt_app.processEvents()
        calls_geo = panel.usage_cap_panel.calls_edit.geometry()
        tokens_geo = panel.usage_cap_panel.tokens_edit.geometry()
        assert calls_geo.x() == tokens_geo.x()
        assert calls_geo.width() == tokens_geo.width()
    finally:
        panel.close()
        panel.deleteLater()

    window = _FakeWindow(current_job_id=job_id)
    controller = UsageCapUIController(window)
    dialog = controller.open_raise_dialog(job_id, True)
    dialog.show()
    qt_app.processEvents()
    try:
        dialog.calls_edit.setText("12")
        dialog.tokens_edit.setText("34")
        qt_app.processEvents()
        calls_geo = dialog.calls_edit.geometry()
        tokens_geo = dialog.tokens_edit.geometry()
        assert calls_geo.x() == tokens_geo.x()
        assert calls_geo.width() == tokens_geo.width()
    finally:
        dialog.close()


def test_cap_inputs_stay_aligned_at_every_width(qt_app):
    from folith.qt.usage_cap_panel import UsageCapEditor

    editor = UsageCapEditor()
    try:
        editor.tokens_field.setMinimumWidth(300)
        editor.show()
        for width in (320, 500, 600, 640, 700, 900):
            editor.resize(width, 160)
            qt_app.processEvents()
            calls, tokens = editor.calls_edit.geometry(), editor.tokens_edit.geometry()
            assert (calls.x(), calls.width()) == (tokens.x(), tokens.width()), width
    finally:
        editor.close()
        editor.deleteLater()


def test_cap_stop_keeps_resume_button_hidden_across_renders(qt_app, isolated):
    from folith.qt import views

    class Shows(QObject):
        count = 0

        def eventFilter(self, _obj, event):  # noqa: N802 - Qt naming
            if event.type() == QEvent.Type.Show:
                self.count += 1
            return False

    job_id = "capflicker00001"
    state = _task_state(job_id, pairs=4)
    state["llm_usage"] = {"calls": 10, "total_tokens": 0}
    core.save_job_state(job_id, state)
    usage_caps.set_caps(job_id, max_calls=10)
    bench = views.WorkbenchView()
    controller = UsageCapUIController(_FakeWindow())
    controller.install_workbench(bench)
    bench.job_id = job_id
    bench._state = core.load_job_state(job_id)
    bench._last_runtime = {
        "status": "paused", "available_actions": ["resume"],
        "runtime": {"status": "paused", "error": {"type": "UsageCapReachedError"}}}
    bench.show()
    watcher = Shows()
    bench.start_button.installEventFilter(watcher)
    for _ in range(5):
        bench._render_runtime()
        qt_app.processEvents()
    assert controller.banner.mode == "cap"
    assert watcher.count == 0 and bench.start_button.isHidden()

    usage_caps.set_caps(job_id, max_calls=20)
    bench._last_runtime = {"status": "paused", "available_actions": ["resume"]}
    bench._render_runtime()
    qt_app.processEvents()
    assert not bench.start_button.isHidden()
    bench._last_runtime = {"status": "running", "available_actions": []}
    bench._render_runtime()
    qt_app.processEvents()
    assert bench.start_button.isHidden()
    bench.close()


def test_token_cap_above_ten_million_can_be_raised(qt_app, isolated):
    dialog = UsageCapRaiseDialog()
    dialog.set_state("bigtokenjob0001", {
        "configured": True, "calls": 1, "tokens": 8_000_000,
        "max_calls": None, "max_tokens": 8_000_000}, done=1, total=4, at_cap=True)
    assert dialog.tokens_edit.text() == "12000000"
    assert dialog.tokens_edit.hasAcceptableInput()
    sent: list[tuple] = []
    dialog.submitted.connect(lambda *args: sent.append(args))
    assert dialog.confirm() is True
    assert sent[0][2] == 12_000_000
    dialog.close()


def test_both_limits_show_their_own_usage_and_clear_on_reuse(qt_app):
    dialog = UsageCapRaiseDialog()
    try:
        dialog.set_state("job", dict(calls=24, max_calls=50, tokens=8000000,
                                     max_tokens=8000000), done=18, total=22, at_cap=True)
        dialog.show()
        qt_app.processEvents()
        for label, edit, numbers in (
                (dialog.calls_usage, dialog.calls_edit, "24 / 50"),
                (dialog.tokens_usage, dialog.tokens_edit, "8,000,000 / 8,000,000")):
            assert label.isVisible() and numbers in label.text()
            assert edit.accessibleDescription() == label.text()
        dialog.set_state("other", dict(calls=10, max_calls=10), done=8, total=11, at_cap=True)
        assert dialog.tokens_usage.isHidden()
        assert not dialog.tokens_edit.accessibleDescription()
    finally:
        dialog.close()
