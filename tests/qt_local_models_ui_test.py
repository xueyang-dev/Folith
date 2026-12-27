"""Qt UI tests for #489: Settings LocalModelsPanel, role assignment menus, and 0-cost display."""
from __future__ import annotations

import json
import os
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["FOLITH_QT_NONINTERACTIVE"] = "1"

pytest.importorskip("PySide6")
from PySide6.QtCore import QEventLoop, QPoint, QRect, QSettings, Qt, QTimer  # noqa: E402
from PySide6.QtGui import QAction, QDesktopServices  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication, QLabel, QPushButton, QStyle, QStyleOptionComboBox,
)

import core  # noqa: E402
from folith import llm_transport, local_models  # noqa: E402
from folith.qt import adapter, dialogs, i18n, preferences, style  # noqa: E402
from folith.qt.layout_direction import set_layout_direction  # noqa: E402
from folith.qt.local_models_panel import LocalModelsPanel  # noqa: E402
from folith.qt.setup_panel import TaskSetupPanel  # noqa: E402
from folith.qt.workers import TaskRunner  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _unused_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture
def isolated_env(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    store = QSettings(str(tmp_path / "prefs.ini"), QSettings.Format.IniFormat)
    monkeypatch.setattr(preferences, "settings", lambda: store)
    i18n.set_language("zh-CN")
    yield tmp_path
    i18n.set_language("zh-CN")


@pytest.fixture
def mock_ollama_server():
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, payload, status=200):
            encoded = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def do_GET(self):
            if self.path == "/api/tags":
                self._send({"models": [
                    {"name": "qwen3:8b", "details": {"parameter_size": "8B"}},
                    {"name": "mystery-model:latest", "details": {}},
                ]})
                return
            self._send({"error": "not found"}, 404)

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            if self.path == "/api/show":
                if body.get("name") == "qwen3:8b":
                    self._send({"capabilities": ["completion", "thinking"]})
                else:
                    self._send({})  # unknown thinking capability
                return
            self._send({"error": "not found"}, 404)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_port
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
        llm_transport.close_all_clients()


def test_background_detection_role_menus_and_offline_doc_link(
        app, isolated_env, mock_ollama_server, monkeypatch):
    dead_port = _unused_port()
    runner = TaskRunner()
    dlg = dialogs.EngineDialog(adapter.EngineConfig(), runner)
    try:
        panel = dlg.connection_library.local_models_panel
        assert panel.ports.isHidden()
        panel.port_toggle.click()
        panel.set_ports(ollama_port=mock_ollama_server, lm_studio_port=dead_port)

        loop = QEventLoop()
        finished_payload = {}
        panel.detectionFinished.connect(lambda res: (finished_payload.update(res), loop.quit()))
        QTimer.singleShot(5000, loop.quit)
        panel.detect()
        loop.exec()
        app.processEvents()

        assert finished_payload["ollama"].running is True
        assert finished_payload["lm_studio"].running is False

        # Unknown thinking capability is shown explicitly as 思考：未知.
        all_labels = [lbl.text() for lbl in panel.findChildren(QLabel)]
        assert any("思考：支持" in text for text in all_labels)
        assert any("思考：未知" in text for text in all_labels)
        # Offline LM Studio shows a 1-line reason + clickable doc link.
        assert any(str(dead_port) in text for text in all_labels)
        opened_urls = []
        monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened_urls.append(url.toString()) or True)
        doc_btn = panel.findChild(QPushButton, "localDocLink_lm_studio")
        assert doc_btn is not None
        doc_btn.click()
        assert opened_urls == [local_models.LOCAL_SERVICES["lm_studio"]["doc_url"]]

        assert not panel.ports.isHidden() and panel.ollama_port() == mock_ollama_server
        panel.port_toggle.click()
        assert panel.ports.isHidden()
        buttons = [b for b in panel.findChildren(QPushButton) if b.text() == "分配用途"]
        assert len(buttons) == len(finished_payload["ollama"].models)
        assert all(len(b.menu().actions()) == 3 for b in buttons)
        # Assign translation, reviewer, and auxiliary roles.
        for role, model_id in (
            ("translation", "qwen3:8b"),
            ("reviewer", "mystery-model:latest"),
            ("auxiliary", "qwen3:8b"),
        ):
            action = next(
                b for b in panel.findChildren(QAction, f"localAssign_ollama_{role}")
                if b.property("localModelId") == model_id
            )
            action.trigger()
            app.processEvents()

        lib = dlg.connection_library
        assert len(lib.profiles) == 1
        assert lib.profiles[0]["provider"] == "Local Gateway"
        assert lib.profiles[0]["api_key"] == ""
        assert lib.roles["translation"] == lib.profiles[0]["id"]
        assert lib.roles["reviewer"] == lib.profiles[0]["id"]
        assert lib.roles["auxiliary"] == lib.profiles[0]["id"]
        assert lib.role_models["translation"] == "qwen3:8b"
        assert lib.role_models["reviewer"] == "mystery-model:latest"
        assert lib.role_models["auxiliary"] == "qwen3:8b"
        assert "（本地）" in panel.feedback_label.text()
        assert any(label.text() == "翻译 · 辅助" for label in panel.findChildren(QLabel))

        # Reloaded EngineConfig preserves all three roles and needs no API key.
        reloaded = adapter.EngineConfig.load()
        assert reloaded.connection_problem() == ""
        assert reloaded.connection_roles["auxiliary"] == lib.profiles[0]["id"]
        assert reloaded.connection_models["auxiliary"] == "qwen3:8b"
    finally:
        dlg.close()


def test_setup_panel_labels_only_translation_as_local(app, isolated_env):
    panel = TaskSetupPanel()
    panel.set_choices(adapter.setup_choices())
    try:
        panel._size_job = "job-local"
        panel._source_size_ready("job-local", {"segments": 24, "chars": 4800, "approximate": False})
        assert "翻译使用本地连接" not in panel.mode_summary.text()

        panel.set_local_cost(True)
        assert "翻译使用本地连接" in panel.mode_summary.text()
        standard_estimate = panel.mode_selector.button("标准").estimate()
        assert "翻译使用本地连接" in standard_estimate
        assert "0 费用" not in standard_estimate + panel.mode_summary.text()
    finally:
        panel.close()


@pytest.mark.parametrize("language", ("zh-CN", "en", "ar"))
def test_settings_show_full_effort_choices_and_connection_summary(
        app, isolated_env, monkeypatch, language):
    monkeypatch.setattr(i18n, "_PLACEHOLDER_ORDER_CACHE", {})
    i18n.set_language(language)
    previous_direction = app.layoutDirection()
    set_layout_direction(app, Qt.LayoutDirection.RightToLeft if language == "ar"
                           else Qt.LayoutDirection.LeftToRight)
    style.apply_theme(app, style.current_theme())
    monkeypatch.setattr(LocalModelsPanel, "ensure_detected", lambda _self: None)

    profile = {
        "id": "local", "name": "Ollama (11500)", "provider": "Local Gateway",
        "model": "llama3.2:3b", "models": ["llama3.2:3b", "qwen3:8b"], "api_key": "",
        "base_url": "http://127.0.0.1:11500/v1",
    }
    config = adapter.EngineConfig(
        connections=[profile], connection_roles={"translation": "local"})
    dialog = dialogs.EngineDialog(config, TaskRunner())
    try:
        dialog.show_page("models")
        dialog.resize(700, 620)
        dialog.show()
        app.processEvents()
        library = dialog.connection_library
        viewport = dialog.pages["models"].viewport()
        for role, box in library.level_selectors.items():
            # 「和翻译一样」的那一行没有自己的档位，不显示这一格。
            if not box.isVisible():
                continue
            option = QStyleOptionComboBox()
            box.initStyleOption(option)
            field = box.style().subControlRect(QStyle.ComplexControl.CC_ComboBox, option,
                                               QStyle.SubControl.SC_ComboBoxEditField, box)
            assert field.width() >= box.fontMetrics().horizontalAdvance(box.currentText())
            left = box.mapTo(viewport, QPoint()).x()
            assert 0 <= left and left + box.width() <= viewport.width()

        summary = library.list_group.findChild(QLabel, "connectionSummary")
        assert profile["model"] in summary.text()
        assert summary.wordWrap()
        contents = summary.contentsRect()
        painted = summary.fontMetrics().boundingRect(
            QRect(0, 0, contents.width(), 1000), Qt.TextFlag.TextWordWrap, summary.text())
        assert painted.width() <= contents.width() and painted.height() <= contents.height()
    finally:
        dialog.close()
        set_layout_direction(app, previous_direction)

@pytest.fixture(autouse=True)
def _isolate_qt_settings(tmp_path, monkeypatch):
    """CX-94: prepare-page loads read client delivery preferences; isolate them."""
    monkeypatch.setenv("FOLITH_QT_SETTINGS_DIR", str(tmp_path / "settings"))


def test_panel_reads_and_writes_the_settings_store(app, tmp_path, monkeypatch):
    store = QSettings(str(tmp_path / "prefs.ini"), QSettings.Format.IniFormat)
    store.setValue("localModels/ollamaPort", 11501)
    store.setValue("localModels/lmStudioPort", 2345)
    monkeypatch.setattr(preferences, "settings", lambda: store)
    panel = LocalModelsPanel(TaskRunner())
    try:
        assert panel.ollama_port() == 11501
        assert panel.lm_studio_port() == 2345
        panel.set_ports(ollama_port=11434, lm_studio_port=1234)
        assert int(store.value("localModels/ollamaPort")) == 11434
        assert int(store.value("localModels/lmStudioPort")) == 1234
    finally:
        panel.deleteLater()


def test_panel_settings_errors_are_not_swallowed(app, monkeypatch):
    """OSError is a store failure; programming errors must still propagate."""
    from pathlib import Path

    import folith.qt.local_models_panel as panel_module

    source = Path(panel_module.__file__).read_text(encoding="utf-8")
    assert "except Exception" not in source

    def crash():
        raise RuntimeError("settings bug")

    monkeypatch.setattr(preferences, "settings", crash)
    with pytest.raises(RuntimeError, match="settings bug"):
        LocalModelsPanel(TaskRunner())

    def unreadable():
        raise OSError("settings dir")

    monkeypatch.setattr(preferences, "settings", unreadable)
    panel = LocalModelsPanel(TaskRunner())
    try:
        assert panel.ollama_port() == local_models.DEFAULT_OLLAMA_PORT
        assert panel.lm_studio_port() == local_models.DEFAULT_LM_STUDIO_PORT
    finally:
        panel.deleteLater()


def test_port_persistence_keeps_disk_errors_and_raises_the_rest(app, monkeypatch):
    class Store:
        def __init__(self):
            self.values = {}
            self.write_error = None

        def value(self, key, default):
            return self.values.get(key, default)

        def setValue(self, key, value):
            if self.write_error is not None:
                raise self.write_error
            self.values[key] = value

    store = Store()
    monkeypatch.setattr(preferences, "settings", lambda: store)
    panel = LocalModelsPanel(TaskRunner())
    try:
        store.write_error = OSError("disk full")
        panel.set_ports(ollama_port=11500)
        assert panel.ollama_port() == 11500
        store.write_error = RuntimeError("settings bug")
        with pytest.raises(RuntimeError, match="settings bug"):
            panel.set_ports(lm_studio_port=2345)
    finally:
        panel.deleteLater()


_LOOPBACK_HINT = "隐私模式只放行本机回环（localhost / 127.0.0.1），局域网地址会被拦截。"
_PRIVACY_BLOCKED_REASON = (
    "隐私模式已拦截：只放行本机回环（localhost / 127.0.0.1），局域网地址会被拦截。"
)


def _service(**overrides) -> local_models.ServiceDetection:
    fields = dict(
        service_id="ollama",
        name="Ollama",
        host="127.0.0.1",
        port=11434,
        base_url="http://127.0.0.1:11434/v1",
        doc_url=local_models.LOCAL_SERVICES["ollama"]["doc_url"],
        running=False,
        reason_key="unreachable",
        reason="",
    )
    fields.update(overrides)
    return local_models.ServiceDetection(**fields)


def test_panel_explains_privacy_loopback_and_blocks_lan(app, isolated_env):
    """The local-models panel states the loopback/LAN privacy boundary."""
    panel = LocalModelsPanel(TaskRunner())
    try:
        panel.show()
        app.processEvents()
        hint = panel.findChild(QLabel, "localPrivacyLoopbackHint")
        assert hint is not None and hint.isVisible()
        assert hint.text() == _LOOPBACK_HINT

        panel.set_results({"ollama": _service(
            host="192.168.1.10",
            base_url="http://192.168.1.10:11434/v1",
            reason_key="privacy_blocked",
            reason="隐私模式已拦截本地模型检测。",
        )})
        app.processEvents()
        hint = panel.findChild(QLabel, "localPrivacyLoopbackHint")
        assert hint is not None and hint.isVisible() and hint.text() == _LOOPBACK_HINT
        reason = panel.findChild(QLabel, "localServiceReason_ollama")
        assert reason is not None and reason.text() == _PRIVACY_BLOCKED_REASON
        assert "localhost" in reason.text() and "127.0.0.1" in reason.text()
        assert "局域网" in reason.text()
        assert "未检测到运行中的" not in reason.text()
        texts = [label.text() for label in panel.findChildren(QLabel)]
        assert "隐私模式已拦截" in texts
        assert "未启动" not in texts

        panel.set_results({"lm_studio": _service(
            service_id="lm_studio",
            name="LM Studio",
            port=1234,
            base_url="http://127.0.0.1:1234/v1",
            doc_url=local_models.LOCAL_SERVICES["lm_studio"]["doc_url"],
            reason_key="unreachable",
        )})
        app.processEvents()
        offline = panel.findChild(QLabel, "localServiceReason_lm_studio")
        assert offline is not None
        assert "无法连接" in offline.text()
        assert _PRIVACY_BLOCKED_REASON not in offline.text()
        assert panel.findChild(QLabel, "localPrivacyLoopbackHint").text() == _LOOPBACK_HINT
    finally:
        panel.close()
        panel.deleteLater()
