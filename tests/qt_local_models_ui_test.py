"""Qt UI tests for #489: Settings LocalModelsPanel, one-click role binding, and 0-cost display."""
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
from PySide6.QtCore import QEventLoop, QSettings, QTimer  # noqa: E402
from PySide6.QtGui import QDesktopServices  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel, QPushButton  # noqa: E402

import core  # noqa: E402
from folith import llm_transport, local_models  # noqa: E402
from folith.qt import adapter, dialogs, i18n, preferences  # noqa: E402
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


def test_background_detection_one_click_roles_and_offline_doc_link(
        app, isolated_env, mock_ollama_server, monkeypatch):
    dead_port = _unused_port()
    runner = TaskRunner()
    dlg = dialogs.EngineDialog(adapter.EngineConfig(), runner)
    try:
        panel = dlg.connection_library.local_models_panel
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

        # One-click assign translation, reviewer, and auxiliary roles.
        for role, model_id in (
            ("translation", "qwen3:8b"),
            ("reviewer", "mystery-model:latest"),
            ("auxiliary", "qwen3:8b"),
        ):
            btn = next(
                b for b in panel.findChildren(QPushButton, f"localAssign_ollama_{role}")
                if b.property("localModelId") == model_id
            )
            btn.click()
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
        assert "本地 · 0 费用" in panel.feedback_label.text()

        # Reloaded EngineConfig preserves all three roles and needs no API key.
        reloaded = adapter.EngineConfig.load()
        assert reloaded.connection_problem() == ""
        assert reloaded.connection_roles["auxiliary"] == lib.profiles[0]["id"]
        assert reloaded.connection_models["auxiliary"] == "qwen3:8b"
    finally:
        dlg.close()


def test_setup_panel_displays_local_zero_cost_when_local_model_active(app, isolated_env):
    panel = TaskSetupPanel()
    panel.set_choices(adapter.setup_choices())
    try:
        panel._size_job = "job-local"
        panel._source_size_ready("job-local", {"segments": 24, "chars": 4800, "approximate": False})
        assert "本地（0 费用）" not in panel.mode_summary.text()

        panel.set_local_cost(True)
        assert "本地（0 费用）" in panel.mode_summary.text()
        standard_estimate = panel.mode_selector.button("标准").estimate()
        assert "本地（0 费用）" in standard_estimate
    finally:
        panel.close()
