"""Tests for #489: local Ollama / LM Studio detection, keyless wiring, and 0-cost estimates."""
from __future__ import annotations

import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest

import core
from folith import cost_report, llm_transport, local_models
from folith.model_connections import auxiliary_pipeline_kwargs, effective_config
from folith.qt import adapter


def _unused_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture
def fake_ollama():
    """In-process Ollama HTTP stub (/api/tags, /api/show, /v1/chat/completions)."""
    state = {"calls": [], "delay": 0.0, "models": [
        {"name": "qwen3:8b", "details": {"parameter_size": "8B", "quantization_level": "Q4_K_M"}},
        {"name": "llama3.2:3b", "details": {"parameter_size": "3B", "quantization_level": "Q4_0"}},
        {"name": "custom-local:latest", "details": {}},
    ], "show": {
        "qwen3:8b": {"capabilities": ["completion", "thinking", "vision"]},
        "llama3.2:3b": {"capabilities": ["completion"]},
        "custom-local:latest": {},  # no capabilities advertised -> unknown
    }}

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
            if state["delay"]:
                time.sleep(state["delay"])
            state["calls"].append(("GET", self.path, self.headers.get("Authorization")))
            if self.path == "/api/tags":
                self._send({"models": list(state["models"])})
                return
            self._send({"error": "not found"}, 404)

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            state["calls"].append(("POST", self.path, self.headers.get("Authorization"), body))
            if self.path == "/api/show":
                name = body.get("name") or body.get("model") or ""
                if name in state["show"]:
                    self._send(state["show"][name])
                else:
                    self._send({"error": "missing"}, 404)
                return
            if self.path == "/v1/chat/completions":
                self._send({
                    "id": "ollama-mock",
                    "object": "chat.completion",
                    "model": body.get("model", ""),
                    "choices": [{"index": 0, "finish_reason": "stop",
                                 "message": {"role": "assistant", "content": "OK-OLLAMA"}}],
                })
                return
            self._send({"error": "not found"}, 404)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_port, state
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
        llm_transport.close_all_clients()


@pytest.fixture
def fake_lm_studio():
    """In-process LM Studio HTTP stub (/api/v0/models, /v1/models, /v1/chat/completions)."""
    state = {"calls": [], "v0_enabled": True, "v0_models": [
        {"id": "qwen2.5-14b-instruct", "type": "llm", "state": "loaded",
         "quantization": "Q4_K_M", "max_context_length": 32768},
        {"id": "qwen2.5-vl-7b", "type": "vlm", "state": "not-loaded",
         "capabilities": ["completion", "thinking"]},
        {"id": "text-embedding-nomic", "type": "embeddings", "state": "loaded"},
    ], "v1_models": [
        {"id": "mistral-7b-instruct"},
    ]}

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
            state["calls"].append(("GET", self.path, self.headers.get("Authorization")))
            if self.path == "/api/v0/models":
                if state["v0_enabled"]:
                    self._send({"data": list(state["v0_models"])})
                else:
                    self._send({"error": "not found"}, 404)
                return
            if self.path == "/v1/models":
                self._send({"data": list(state["v1_models"])})
                return
            self._send({"error": "not found"}, 404)

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            state["calls"].append(("POST", self.path, self.headers.get("Authorization"), body))
            if self.path == "/v1/chat/completions":
                self._send({
                    "id": "lmstudio-mock",
                    "object": "chat.completion",
                    "model": body.get("model", ""),
                    "choices": [{"index": 0, "finish_reason": "stop",
                                 "message": {"role": "assistant", "content": "OK-LMSTUDIO"}}],
                })
                return
            self._send({"error": "not found"}, 404)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_port, state
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
        llm_transport.close_all_clients()


def test_detect_ollama_models_and_thinking_capabilities(fake_ollama):
    port, _state = fake_ollama
    result = local_models.detect_ollama(port=port)
    assert result.running is True
    assert result.port == port
    assert result.base_url == f"http://127.0.0.1:{port}/v1"
    by_id = {m.id: m for m in result.models}
    assert set(by_id) == {"qwen3:8b", "llama3.2:3b", "custom-local:latest"}
    assert by_id["qwen3:8b"].thinking == local_models.THINKING_SUPPORTED
    assert by_id["qwen3:8b"].input_modalities == ("image", "text")
    assert by_id["qwen3:8b"].parameter_size == "8B"
    assert by_id["llama3.2:3b"].thinking == local_models.THINKING_UNSUPPORTED
    assert by_id["llama3.2:3b"].input_modalities == ("text",)
    assert by_id["custom-local:latest"].thinking == local_models.THINKING_UNKNOWN
    assert by_id["custom-local:latest"].input_modalities == ()


def test_detect_lm_studio_v0_and_v1_fallback(fake_lm_studio):
    port, state = fake_lm_studio
    result = local_models.detect_lm_studio(port=port)
    assert result.running is True
    by_id = {m.id: m for m in result.models}
    # Embedding models are excluded from chat/translation lists.
    assert "text-embedding-nomic" not in by_id
    assert set(by_id) == {"qwen2.5-14b-instruct", "qwen2.5-vl-7b"}
    assert by_id["qwen2.5-14b-instruct"].thinking == local_models.THINKING_UNKNOWN
    assert by_id["qwen2.5-14b-instruct"].input_modalities == ("text",)
    assert by_id["qwen2.5-14b-instruct"].loaded is True
    assert by_id["qwen2.5-vl-7b"].thinking == local_models.THINKING_SUPPORTED
    assert by_id["qwen2.5-vl-7b"].input_modalities == ("image", "text")

    # Fallback to OpenAI /v1/models when /api/v0/models is unavailable.
    state["v0_enabled"] = False
    fallback = local_models.detect_lm_studio(port=port)
    assert fallback.running is True
    assert [m.id for m in fallback.models] == ["mistral-7b-instruct"]
    assert fallback.models[0].thinking == local_models.THINKING_UNKNOWN


def test_detect_all_bypasses_system_proxy_and_reports_offline_and_timeout(
        fake_ollama, monkeypatch):
    port, state = fake_ollama
    dead_port = _unused_port()
    monkeypatch.setenv("HTTP_PROXY", f"http://127.0.0.1:{dead_port}")
    monkeypatch.setenv("HTTPS_PROXY", f"http://127.0.0.1:{dead_port}")

    results = local_models.detect_all(ollama_port=port, lm_studio_port=dead_port, timeout=1.0)
    assert results["ollama"].running is True
    assert results["lm_studio"].running is False
    assert results["lm_studio"].reason_key == "unreachable"
    assert str(dead_port) in results["lm_studio"].reason
    assert results["lm_studio"].doc_url.startswith("https://")

    # Slow server times out cleanly instead of hanging.
    state["delay"] = 0.6
    timed_out = local_models.detect_ollama(port=port, timeout=0.15)
    assert timed_out.running is False
    assert timed_out.reason_key == "timeout"


@pytest.mark.parametrize("detect", [local_models.detect_ollama, local_models.detect_lm_studio])
def test_connection_timeout_reports_the_service_is_unreachable(detect, monkeypatch):
    def connect_timeout(request):
        raise httpx.ConnectTimeout("loopback did not connect", request=request)

    monkeypatch.setattr(local_models, "_client", lambda _timeout: httpx.Client(
        transport=httpx.MockTransport(connect_timeout)))
    result = detect(port=11500)
    assert not result.running
    assert result.reason_key == "unreachable"
    assert "11500 无法连接" in result.reason


def test_one_click_assignment_reuses_connection_and_runs_keyless(
        fake_ollama, fake_lm_studio, monkeypatch):
    ollama_port, ollama_state = fake_ollama
    lm_port, lm_state = fake_lm_studio
    monkeypatch.setenv("OPENAI_API_KEY", "must-not-leak")

    detected = local_models.detect_all(ollama_port=ollama_port, lm_studio_port=lm_port)
    profiles: list[dict] = []
    roles: dict[str, str] = {}
    role_models: dict[str, str] = {}

    profiles, roles, role_models, p1 = local_models.assign_local_model_role(
        profiles, roles, role_models, detected["ollama"], "qwen3:8b", "translation")
    profiles, roles, role_models, p2 = local_models.assign_local_model_role(
        profiles, roles, role_models, detected["ollama"], "llama3.2:3b", "auxiliary")
    profiles, roles, role_models, p3 = local_models.assign_local_model_role(
        profiles, roles, role_models, detected["lm_studio"], "qwen2.5-14b-instruct", "reviewer")

    # Same Ollama base URL reused; LM Studio created as a second profile.
    assert p1["id"] == p2["id"]
    assert len(profiles) == 2
    assert p1["api_key"] == "" and p3["api_key"] == ""
    assert roles == {"translation": p1["id"], "auxiliary": p1["id"], "reviewer": p3["id"]}
    assert role_models == {
        "translation": "qwen3:8b",
        "auxiliary": "llama3.2:3b",
        "reviewer": "qwen2.5-14b-instruct",
    }

    cfg = effective_config(
        adapter.EngineConfig(connection_models=role_models), profiles, roles)
    assert cfg.connection_problem() == ""
    assert local_models.config_uses_local_model(cfg, "translation") is True
    assert local_models.config_uses_local_model(cfg, "reviewer") is True
    assert local_models.config_uses_local_model(cfg, "auxiliary") is True

    aux = auxiliary_pipeline_kwargs(cfg)
    assert aux == {
        "auxiliary_provider": "Local Gateway",
        "auxiliary_model": "llama3.2:3b",
        "auxiliary_api_key": "",
        "auxiliary_base_url": f"http://127.0.0.1:{ollama_port}/v1",
    }
    kwargs = adapter.pipeline_kwargs(cfg, {})
    assert kwargs["auxiliary_model"] == "llama3.2:3b"
    assert kwargs["auxiliary_base_url"] == f"http://127.0.0.1:{ollama_port}/v1"

    # Both endpoints actually serve keyless chat completions through core.call_llm.
    assert core.call_llm("Local Gateway", "", "qwen3:8b", "sys", "hi",
                         base_url=cfg.base_url) == "OK-OLLAMA"
    assert core.call_llm("Local Gateway", "", "qwen2.5-14b-instruct", "sys", "hi",
                         base_url=cfg.reviewer_base_url) == "OK-LMSTUDIO"
    assert ollama_state["calls"][-1][2] is None
    assert lm_state["calls"][-1][2] is None


def test_local_cost_estimates_and_cost_report_mark_zero_cost():
    size = {"segments": 40, "chars": 6000, "approximate": False}
    local_est = adapter.strategy_estimates(size, is_local=True)
    assert local_est["标准"]["local"] is True
    assert local_est["标准"]["cost_usd"] == 0.0

    review_est = adapter.review_cost_estimate(
        {"pairs": [{"source": "Hello world", "target": "你好世界"}]}, [0], is_local=True)
    assert review_est["local"] is True and review_est["cost_usd"] == 0.0

    report = cost_report.build_cost_report([
        {"event": "model_call", "provider": "Local Gateway", "model": "qwen3:8b",
         "role": "translation", "status": "success", "duration_s": 0.4,
         "prompt_tokens": 120, "completion_tokens": 80, "total_tokens": 200},
    ])
    assert report["pricing"]["local"] is True
    assert report["pricing"]["amount"] == 0.0
    group = adapter._cost_report_group(report)
    rows = dict(group["rows"])
    assert rows["金额"] == "本地（0 费用）"


class _ProbeClient:
    def __init__(self, action):
        self._action = action

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def get(self, url):
        return self._action(url)


@pytest.mark.parametrize("detect", [local_models.detect_ollama, local_models.detect_lm_studio])
def test_privacy_block_is_reported_separately_from_probe_failures(detect, monkeypatch):
    from folith.privacy_mode import PrivacyModeBlockedError

    def blocked(url):
        raise PrivacyModeBlockedError(
            "隐私模式已拦截本地模型检测。", purpose="local_model_probe", url=url)

    monkeypatch.setattr(local_models, "_client", lambda _timeout: _ProbeClient(blocked))
    result = detect(port=11434)
    assert result.running is False
    assert result.reason_key == "privacy_blocked"
    assert "隐私模式" in result.reason

    def bug(url):
        raise RuntimeError("probe bug")

    monkeypatch.setattr(local_models, "_client", lambda _timeout: _ProbeClient(bug))
    with pytest.raises(RuntimeError, match="probe bug"):
        detect(port=11434)


@pytest.mark.parametrize("detect", [local_models.detect_ollama, local_models.detect_lm_studio])
def test_json_and_os_probe_errors_stay_offline(detect, monkeypatch):
    def bad_json(url):
        return httpx.Response(200, content=b"{", request=httpx.Request("GET", url))

    monkeypatch.setattr(local_models, "_client", lambda _timeout: _ProbeClient(bad_json))
    broken = detect(port=11434)
    assert broken.running is False
    assert broken.reason_key == "unreachable"

    def os_error(url):
        raise OSError("network down")

    monkeypatch.setattr(local_models, "_client", lambda _timeout: _ProbeClient(os_error))
    offline = detect(port=11434)
    assert offline.running is False
    assert offline.reason_key == "unreachable"
    assert "11434" in offline.reason


def test_config_uses_local_model_reads_explicit_fields():
    from types import SimpleNamespace

    stub = SimpleNamespace(
        provider="OpenAI",
        base_url="https://api.openai.com/v1",
        reviewer_mode="separate",
        reviewer_provider="Local Gateway",
        reviewer_base_url="http://127.0.0.1:11434/v1",
        connection_roles={"auxiliary": "aux"},
        connections=[{
            "id": "aux", "provider": "Local Gateway",
            "base_url": "http://127.0.0.1:1234/v1",
        }],
    )
    assert local_models.config_uses_local_model(stub, "translation") is False
    assert local_models.config_uses_local_model(stub, "reviewer") is True
    assert local_models.config_uses_local_model(stub, "auxiliary") is True
    assert local_models.config_uses_local_model(None, "translation") is False

    bare = SimpleNamespace(provider="Local Gateway", base_url="http://127.0.0.1:1/v1")
    assert local_models.config_uses_local_model(bare, "translation") is True
    with pytest.raises(AttributeError):
        local_models.config_uses_local_model(bare, "reviewer")


def test_local_probe_handlers_do_not_swallow_exception():
    from pathlib import Path
    text = Path(local_models.__file__).read_text(encoding="utf-8")
    assert "except Exception" not in text


def test_offline_reason_classifies_connect_timeout_as_unreachable():
    import httpx
    connect_key, _ = local_models._offline_reason(
        "LM Studio", 1234, httpx.ConnectTimeout("timed out"))
    read_key, _ = local_models._offline_reason(
        "Ollama", 11434, httpx.ReadTimeout("timed out"))
    assert connect_key == "unreachable"
    assert read_key == "timeout"


def test_config_uses_local_model_rejects_forwarding_gateway():
    from types import SimpleNamespace

    forwarding = SimpleNamespace(
        provider="Local Gateway", base_url="http://127.0.0.1:3425/v1",
        may_forward=True, reviewer_mode="same", connection_roles={}, connections=[])
    assert local_models.config_uses_local_model(forwarding, "translation") is False

    local = SimpleNamespace(
        provider="Local Gateway", base_url="http://127.0.0.1:3425/v1",
        may_forward=False, reviewer_mode="same", connection_roles={}, connections=[])
    assert local_models.config_uses_local_model(local, "translation") is True

    separate = SimpleNamespace(
        provider="OpenAI", base_url="https://api.openai.com/v1",
        may_forward=False, reviewer_mode="separate",
        reviewer_provider="Local Gateway", reviewer_base_url="http://127.0.0.1:3425/v1",
        reviewer_may_forward=True, connection_roles={}, connections=[])
    assert local_models.config_uses_local_model(separate, "reviewer") is False

    aux = SimpleNamespace(
        provider="OpenAI", base_url="https://api.openai.com/v1", may_forward=False,
        reviewer_mode="same",
        connection_roles={"auxiliary": "aux"},
        connections=[{"id": "aux", "provider": "Local Gateway",
                      "base_url": "http://127.0.0.1:1234/v1", "may_forward": True}])
    assert local_models.config_uses_local_model(aux, "auxiliary") is False

    selected = SimpleNamespace(
        provider="Local Gateway", base_url="http://127.0.0.1:3425/v1",
        may_forward=False, reviewer_mode="same",
        connection_roles={"translation": "tr"},
        connections=[{"id": "tr", "provider": "Local Gateway",
                      "base_url": "http://127.0.0.1:3425/v1", "may_forward": True}])
    assert local_models.config_uses_local_model(selected, "translation") is False
