"""Tests for #491: Zero-egress Privacy Mode network interception, pause/resume, and fully-local manifest."""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import core
from folith import llm_transport, local_models, model_roles, ocr_online, privacy_mode
from folith.desktop import updates
from folith.qt import adapter, ai_explain, support


@pytest.fixture
def isolated_privacy(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    privacy_mode.set_enabled(False)
    llm_transport.close_all_clients()
    yield tmp_path
    privacy_mode.set_enabled(False)
    llm_transport.close_all_clients()


@pytest.fixture
def loopback_llm():
    """In-process loopback OpenAI + Ollama mock server on 127.0.0.1."""
    calls = []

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
            calls.append(("GET", self.path))
            if self.path == "/api/tags":
                self._send({"models": [{"name": "local-qwen:8b"}]})
                return
            if self.path == "/v1/models":
                self._send({"data": [{"id": "local-qwen:8b"}]})
                return
            self._send({"error": "not found"}, 404)

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            calls.append(("POST", self.path, body))
            if self.path == "/api/show":
                self._send({"capabilities": ["completion"]})
                return
            if self.path == "/v1/chat/completions":
                user_msg = body["messages"][-1]["content"]
                if isinstance(user_msg, list):
                    content = "VISION-LOCAL-OK"
                else:
                    content = "LOCAL-OK"
                self._send({
                    "id": "local-mock",
                    "object": "chat.completion",
                    "model": body.get("model", "local-qwen:8b"),
                    "choices": [{"index": 0, "finish_reason": "stop",
                                 "message": {"role": "assistant", "content": content}}],
                })
                return
            self._send({"error": "not found"}, 404)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_port, calls
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
        llm_transport.close_all_clients()


def test_loopback_check_accepts_only_loopback_and_rejects_lan_and_dns():
    # Allowed literal loopback targets
    for url in (
        "http://127.0.0.1:11434/v1",
        "http://127.0.1.5:1234/v1",
        "http://[::1]:11434/v1",
        "http://localhost:1234/v1",
        "https://localhost:8443/v1",
    ):
        assert privacy_mode.is_loopback_url(url) is True, url

    # Rejected: external, LAN/private, link-local, 0.0.0.0, .local, DNS aliases
    for url in (
        "",
        "https://api.openai.com/v1",
        "https://api.deepseek.com/v1",
        "http://192.168.1.20:11434/v1",
        "http://10.0.0.5:1234/v1",
        "http://172.16.0.2:1234/v1",
        "http://169.254.1.10:1234/v1",
        "http://0.0.0.0:11434/v1",
        "http://macbook.local:11434/v1",
        "http://sub.localhost:11434/v1",
        "http://localtest.me:11434/v1",  # DNS alias resolving to 127.0.0.1 must be rejected
        "ftp://127.0.0.1/file",
    ):
        assert privacy_mode.is_loopback_url(url) is False, url


def test_local_endpoint_and_loopback_url_disagree_on_lan_and_mdns():
    """Proxy/key/cost "local" is wider than Privacy Mode's loopback allow-list.

    ``is_local_endpoint`` (LAN, ``*.local``) must not be used as the privacy
    gate. ``is_loopback_url`` rejects those same hosts.
    """
    # (url, is_local_endpoint, is_loopback_url)
    cases = (
        ("http://127.0.0.1:11434/v1", True, True),
        ("http://localhost:11434/v1", True, True),
        ("http://[::1]:11434/v1", True, True),
        ("http://192.168.1.10:11434/v1", True, False),
        ("http://10.0.0.5:11434/v1", True, False),
        ("http://macstudio.local:11434/v1", True, False),
        ("https://api.openai.com/v1", False, False),
    )
    for url, local, loopback in cases:
        assert llm_transport.is_local_endpoint(url) is local, url
        assert privacy_mode.is_loopback_url(url) is loopback, url
    lan = "http://192.168.1.10:11434/v1"
    assert llm_transport.is_local_endpoint(lan) is not privacy_mode.is_loopback_url(lan)


def test_review_explanation_checks_the_selected_connection_before_cache(
        isolated_privacy, loopback_llm, monkeypatch):
    port, calls = loopback_llm
    local_base = f"http://127.0.0.1:{port}/v1"
    remote_base = "https://review.example.invalid/v1"
    config = adapter.EngineConfig(provider="Local Gateway", model="local",
                                  base_url=local_base)
    config.reviewer_mode = "separate"
    config.reviewer_provider = "OpenAI"
    config.reviewer_model = "remote-reviewer"
    config.reviewer_api_key = "synthetic-key"
    config.reviewer_base_url = remote_base

    provider_calls = []
    real_call = core.call_llm

    def call(provider, key, model, system, user, *, base_url):
        provider_calls.append(base_url)
        if base_url == remote_base:
            return "remote explanation"
        return real_call(provider, key, model, system, user, base_url=base_url)

    monkeypatch.setattr(core, "call_llm", call)
    item = {"source": "Crown", "target": "皇冠", "segment_index": 3}
    cache = ai_explain.ExplanationCache()
    assert adapter.explain_review_item("job", item, config, cache=cache)["text"] == "remote explanation"
    assert adapter.explain_review_item("job", item, config, cache=cache)["cached"] is True

    privacy_mode.set_enabled(True)
    blocked = adapter.explain_review_item("job", item, config, cache=cache)
    assert blocked["ok"] is False and blocked["blocked_by_privacy_mode"] is True
    assert "AI 解读" in blocked["error"] and "text" not in blocked
    assert provider_calls == [remote_base]
    assert calls == []

    config.reviewer_provider = "Local Gateway"
    config.reviewer_model = "local-qwen:8b"
    config.reviewer_api_key = ""
    config.reviewer_base_url = local_base
    local = adapter.explain_review_item("job", item, config, cache=cache)
    assert local["ok"] is True and local["text"] == "LOCAL-OK"
    assert provider_calls == [remote_base, local_base]
    assert [(method, path) for method, path, _ in calls] == [
        ("POST", "/v1/chat/completions")
    ]


def test_every_non_local_egress_category_is_blocked_while_loopback_works(
        isolated_privacy, loopback_llm, monkeypatch):
    port, calls = loopback_llm
    local_base = f"http://127.0.0.1:{port}/v1"
    privacy_mode.set_enabled(True)

    # 1. Translation (OpenAI, Gemini, and LAN Local Gateway)
    with pytest.raises(privacy_mode.PrivacyModeBlockedError):
        core.call_llm("OpenAI", "sk-test", "gpt-5", "sys", "hello")
    with pytest.raises(privacy_mode.PrivacyModeBlockedError):
        core.call_llm("Gemini", "gem-key", "gemini-2.5-flash", "sys", "hello")
    with pytest.raises(privacy_mode.PrivacyModeBlockedError):
        core.call_llm("Local Gateway", "", "m", "sys", "hello",
                      base_url="http://192.168.1.50:11434/v1")

    # 2. Reviewer (bound non-local role call)
    reviewer_call = model_roles.make_role_call(
        core.call_llm,
        {"provider": "DeepSeek", "model": "deepseek-v4-flash",
         "api_key": "k", "base_url": "https://api.deepseek.com"},
    )
    with pytest.raises(privacy_mode.PrivacyModeBlockedError):
        reviewer_call("DeepSeek", "k", "deepseek-v4-flash", "sys", "review")

    # 3. AI Explain (#525 privacy_mode_blocks(purpose))
    assert privacy_mode.privacy_mode_blocks("ai_explain", provider="OpenAI")
    assert not privacy_mode.privacy_mode_blocks(
        "ai_explain", provider="Local Gateway", base_url=local_base)
    explain_calls = []
    packet = ai_explain.build_packet(
        {"source": "term", "target": "术语", "reason": "conflict", "type": "terminology"})
    blocked_res = ai_explain.explain(
        packet, call=lambda *a, **_k: explain_calls.append(a) or "x",
        provider="OpenAI", model="gpt-5")
    assert blocked_res["ok"] is False
    assert blocked_res["blocked_by_privacy_mode"] is True
    assert explain_calls == []
    allowed_res = ai_explain.explain(
        packet, call=lambda *a, **_k: explain_calls.append(a) or "local explain",
        provider="Local Gateway", model="local-qwen:8b", base_url=local_base)
    assert allowed_res["ok"] is True and len(explain_calls) == 1

    # 4. Online OCR / Vision model
    cloud_ocr = ocr_online.OnlineOCRConfig(
        provider="OpenAI", base_url="https://api.openai.com/v1",
        model="gpt-4o", api_key="sk-test")
    with pytest.raises(privacy_mode.PrivacyModeBlockedError):
        ocr_online.OnlineOCRBackend(cloud_ocr).read_image(b"png-bytes")
    lan_ocr = ocr_online.OnlineOCRConfig(
        provider="Local Gateway", base_url="http://10.0.0.9:1234/v1",
        model="vlm", api_key="")
    with pytest.raises(privacy_mode.PrivacyModeBlockedError):
        ocr_online.OnlineOCRBackend(lan_ocr).read_image(b"png-bytes")

    # 5. Model catalog fetch
    ok, _, msg, _ = core.fetch_provider_models("OpenAI", "sk-test")
    assert not ok and "隐私模式" in msg
    ok_g, _, msg_g, _ = core.fetch_provider_models("Gemini", "gem-key")
    assert not ok_g and "隐私模式" in msg_g

    # 6. Update check & update download (opener must NEVER be called)
    opener_calls = []
    def fail_opener(*args, **kwargs):
        opener_calls.append(args)
        raise AssertionError("network opener must not be called in privacy mode")

    upd = support.check_for_update("0.8.5", opener=fail_opener)
    assert upd["state"] == "failed" and upd.get("blocked_by_privacy_mode") is True
    with pytest.raises(privacy_mode.PrivacyModeBlockedError):
        updates.fetch_manifest("0.8.6", key="dummy", opener=fail_opener)
    with pytest.raises(privacy_mode.PrivacyModeBlockedError):
        updates.download(
            {"version": "0.8.6", "size": 10, "sha256": "0" * 64,
             "url": f"{updates.REPO}/releases/download/v0.8.6/Folith-Setup-0.8.6-windows-x64.exe"},
            isolated_privacy, cancel=threading.Event(), opener=fail_opener)
    assert opener_calls == []

    # 7. Telemetry / external link / raw guarded HTTP egress
    assert privacy_mode.privacy_mode_blocks("telemetry")
    assert privacy_mode.privacy_mode_blocks("external_link", url="https://github.com/xueyang-dev/Folith")
    with pytest.raises(privacy_mode.PrivacyModeBlockedError):
        privacy_mode.guarded_httpx_get("https://telemetry.example/ping", purpose="telemetry")
    with pytest.raises(privacy_mode.PrivacyModeBlockedError):
        privacy_mode.guarded_urlopen("https://example.com/doc", purpose="external_link")

    # 8. Local loopback endpoints STILL WORK cleanly while privacy mode is ON
    assert core.call_llm("Local Gateway", "", "local-qwen:8b", "sys", "hi",
                         base_url=local_base) == "LOCAL-OK"
    ok_l, models_l, _, _ = core.fetch_provider_models("Local Gateway", "", local_base)
    assert ok_l and models_l == ["local-qwen:8b"]
    local_ocr = ocr_online.OnlineOCRConfig(
        provider="Local Gateway", base_url=local_base, model="local-qwen:8b", api_key="")
    res_ocr = ocr_online.OnlineOCRBackend(local_ocr)._attempt(b"png-bytes", "sys")
    assert res_ocr["text"] == "VISION-LOCAL-OK"
    det = local_models.detect_ollama(port=port)
    assert det.running is True and [m.id for m in det.models] == ["local-qwen:8b"]
    # Non-loopback host passed to local detector is also blocked!
    lan_det = local_models.detect_ollama(port=port, host="192.168.1.99")
    assert lan_det.running is False


@pytest.mark.parametrize("blocked_role", ["translation", "review"])
def test_non_loopback_model_pauses_real_batch(
        isolated_privacy, loopback_llm, monkeypatch, blocked_role):
    from folith.qt import i18n, views

    port, calls = loopback_llm
    lan_base = "http://192.0.2.20:11501/v1"
    local_base = f"http://127.0.0.1:{port}/v1"
    job_id = f"privacy-{blocked_role}"
    filename = "sample.txt"
    state = core.new_job_state(filename)
    state.update({"p1_done": True, "paras": ["A synthetic sentence."],
                  "source_paras": ["A synthetic sentence."]})
    core.save_job_state(job_id, state)
    privacy_mode.set_enabled(True)
    kwargs = {
        "provider": "Local Gateway", "model": "test-model", "api_key": "",
        "translator_base_url": lan_base if blocked_role == "translation" else local_base,
        "reviewer_provider": "Local Gateway", "reviewer_model": "test-model",
        "reviewer_base_url": lan_base, "target_lang": "法语", "auto_term": False,
        "enable_report": False, "enable_understanding": False, "enable_annotate": False,
        "enable_review": blocked_role == "review", "use_tm": False,
        "translation_theory": "", "style_rules": "",
    }
    # Force formal review rather than relying on the synthetic text's risk score.
    monkeypatch.setattr(core._review_gate, "should_run_independent_review", lambda _signals: True)
    assert core.start_job_worker(job_id, filename, b"A synthetic sentence.", kwargs)
    deadline = time.monotonic() + 8
    while core.is_job_worker_alive(job_id) and time.monotonic() < deadline:
        time.sleep(0.02)
    assert not core.is_job_worker_alive(job_id)

    runtime = adapter.runtime_view(job_id)
    assert runtime["status"] == "paused"
    error = runtime["runtime"]["error"]
    assert error["type"] == "PrivacyModeBlockedError"
    assert error["message"] == runtime["detail"]
    assert "本机地址" in runtime["detail"] and "关闭隐私模式" in runtime["detail"]
    assert "empty_response" not in runtime["detail"]
    assert bool(calls) == (blocked_role == "review")

    previous_language = i18n.language()
    try:
        i18n.set_language("en")
        tone, line = views.run_status_view(
            runtime, note=i18n.tr("已暂停"), running=False,
            completed=0, total=1, unit="")
        assert tone == "paused"
        assert line == "Privacy Mode blocked a non-local model request. Use a loopback address or turn off Privacy Mode."
    finally:
        i18n.set_language(previous_language)


def test_desktop_blocks_lan_translation_before_start(isolated_privacy, monkeypatch):
    from folith.qt import i18n

    started = []
    monkeypatch.setattr(adapter._commands, "start_job",
                        lambda *args, **kwargs: started.append(args) or True)
    config = adapter.EngineConfig(
        provider="Local Gateway", model="test-model",
        base_url="http://192.0.2.20:11501/v1")
    privacy_mode.set_enabled(True)
    previous_language = i18n.language()
    try:
        i18n.set_language("en")
        with pytest.raises(adapter.AdapterError, match="Privacy Mode blocked"):
            adapter.start_job("job", "sample.txt", b"Synthetic", config)
        assert started == []
        config.base_url = "http://127.0.0.1:11501/v1"
        assert adapter.start_job("job", "sample.txt", b"Synthetic", config)
        assert len(started) == 1
    finally:
        i18n.set_language(previous_language)


def test_evidence_review_preserves_privacy_block_without_worker_latch(isolated_privacy):
    from folith.translation_evidence import TranslationEvidenceIndex, review_translation_batch_with_evidence

    privacy_mode.set_enabled(True)
    reviewer_call = model_roles.make_role_call(
        core.call_llm, {"provider": "Local Gateway", "model": "test-model",
                        "base_url": "http://192.0.2.20:11501/v1"})
    sources, targets = ["Synthetic."], ["Synthétique."]
    index = TranslationEvidenceIndex(sources, [{"target": targets[0]}], [])
    with core.llm_call_purpose("审校", operation_id="review"):
        with pytest.raises(privacy_mode.PrivacyModeBlockedError, match="关闭隐私模式"):
            review_translation_batch_with_evidence(
                sources, targets, "", "", "法语", "Local Gateway",
                "", "test-model", index, call_llm=reviewer_call)


def test_task_pauses_gracefully_when_blocked_and_resumes_without_losing_progress(
        isolated_privacy, monkeypatch):
    job_id = "job-privacy-resume"
    state = core.new_job_state("sample.txt")
    state["paras"] = ["First paragraph.", "Second paragraph."]
    state["source_paras"] = ["First paragraph.", "Second paragraph."]
    state["p1_done"] = True
    core.save_job_state(job_id, state)
    core.save_source(job_id, b"First paragraph.\n\nSecond paragraph.")

    attempts = {"count": 0}

    def fake_run_pipeline(jid, filename, file_bytes, **kwargs):
        attempts["count"] += 1
        st = core.load_job_state(jid)
        privacy_mode.on_pipeline_start(jid, st)
        if attempts["count"] == 1:
            # First paragraph already saved before hitting a non-local call!
            st["pairs"] = [{"source": "First paragraph.", "target": "第一段。"}]
            core.save_job_state(jid, st)
            # Trigger the real network-layer privacy block!
            privacy_mode.guard_url("https://api.openai.com/v1/chat/completions", purpose="translation")
        # Resumed run preserves first paragraph and finishes second!
        assert st["pairs"] == [{"source": "First paragraph.", "target": "第一段。"}]
        st["pairs"].append({"source": "Second paragraph.", "target": "第二段。"})
        st["p2_done"] = True
        st["stage"] = "review"
        privacy_mode.on_pipeline_complete(jid, st)
        core.save_job_state(jid, st)
        return st

    monkeypatch.setattr(core, "run_job_pipeline", fake_run_pipeline)

    # Enable privacy mode: task hits non-local call -> pauses cleanly with 1-line reason, keeps progress!
    privacy_mode.set_enabled(True)
    kwargs = {"provider": "OpenAI", "api_key": "sk-test", "model": "gpt-5", "target_lang": "简体中文"}
    assert core.start_job_worker(job_id, "sample.txt", b"First paragraph.\n\nSecond paragraph.", kwargs)
    deadline = time.monotonic() + 5.0
    while core.is_job_worker_alive(job_id) and time.monotonic() < deadline:
        time.sleep(0.05)

    runtime = core.get_job_runtime_status(job_id)
    assert runtime["status"] == "paused"
    assert runtime["phase_label"] == "隐私模式已暂停"
    assert "隐私模式" in (runtime.get("error") or {}).get("message", "")
    # Progress from before the block was NOT lost!
    saved_mid = core.load_job_state(job_id)
    assert saved_mid["pairs"] == [{"source": "First paragraph.", "target": "第一段。"}]

    # Switch privacy mode OFF and resume: completes without losing progress, NOT marked fully local!
    privacy_mode.set_enabled(False)
    assert core.resume_job(job_id, "sample.txt", kwargs)
    deadline = time.monotonic() + 5.0
    while core.is_job_worker_alive(job_id) and time.monotonic() < deadline:
        time.sleep(0.05)

    done_runtime = core.get_job_runtime_status(job_id)
    assert done_runtime["status"] == "completed"
    final_state = core.load_job_state(job_id)
    assert len(final_state["pairs"]) == 2
    assert privacy_mode.evaluate_job_fully_local(final_state) is False


def test_fully_local_task_record_and_delivery_manifest_semantics(isolated_privacy):
    # Case A: Entire task runs and finishes under Privacy Mode with only loopback calls -> fully local!
    job_a = "job-fully-local"
    state_a = core.new_job_state("local_book.txt")
    privacy_mode.set_enabled(True)
    privacy_mode.on_pipeline_start(job_a, state_a)
    state_a["target_lang"] = "简体中文"
    state_a["paras"] = ["Hello"]
    state_a["source_paras"] = ["Hello"]
    state_a["pairs"] = [{"source": "Hello", "target": "你好"}]
    state_a["p1_done"] = True
    state_a["p2_done"] = True
    state_a["delivery_status"] = "ready"
    privacy_mode.record_job_call_locality(job_a, url="http://127.0.0.1:11434/v1")
    privacy_mode.on_pipeline_complete(job_a, state_a)
    core.save_job_state(job_a, state_a)

    assert privacy_mode.evaluate_job_fully_local(state_a) is True
    assert state_a["privacy_mode_record"]["label"] == "fully local"

    manifest_a = core.create_delivery_snapshot(job_a, state_a)
    assert manifest_a["fully_local"] is True
    assert manifest_a["privacy_mode"] == "fully local"

    details_a = adapter.task_details(adapter.EngineConfig(provider="Local Gateway", model="qwen3:8b"),
                                     job_a, state_a)
    model_rows = dict(next(g["rows"] for g in details_a if g["title"] == "模型"))
    assert "fully local" in model_rows.get("隐私模式", "")

    # Case B: Task ran with privacy mode OFF at start, even if turned ON before completion -> NOT fully local!
    job_b = "job-mixed-mode"
    state_b = core.new_job_state("mixed_book.txt")
    privacy_mode.set_enabled(False)
    privacy_mode.on_pipeline_start(job_b, state_b)
    state_b["target_lang"] = "简体中文"
    state_b["paras"] = ["Hello"]
    state_b["source_paras"] = ["Hello"]
    state_b["pairs"] = [{"source": "Hello", "target": "你好"}]
    state_b["p1_done"] = True
    state_b["p2_done"] = True
    state_b["delivery_status"] = "ready"
    privacy_mode.record_job_call_locality(job_b, url="http://127.0.0.1:11434/v1")
    # Later turn privacy mode ON before finish: must STILL NOT claim fully local!
    privacy_mode.set_enabled(True)
    privacy_mode.on_pipeline_complete(job_b, state_b)
    core.save_job_state(job_b, state_b)

    assert privacy_mode.evaluate_job_fully_local(state_b) is False
    manifest_b = core.create_delivery_snapshot(job_b, state_b)
    assert manifest_b["fully_local"] is False
    assert manifest_b["privacy_mode"] != "fully local"


def test_complete_privacy_audit_requires_positive_evidence(isolated_privacy):
    privacy_mode.set_enabled(True)
    state = core.new_job_state("no-model-requests.txt")
    privacy_mode.on_pipeline_start("no-model-requests", state)
    record = privacy_mode.on_pipeline_complete("no-model-requests", state)
    assert record["local_call_count"] == 0
    assert record["fully_local"] is False
    # Even an old result claiming fully_local must satisfy the current rule.
    state["privacy_audit"]["fully_local"] = True
    assert privacy_mode.evaluate_job_fully_local(state) is False


def test_unfinished_audit_after_process_loss_cannot_certify_resume(isolated_privacy):
    privacy_mode.set_enabled(True)
    state = core.new_job_state("interrupted.txt")
    privacy_mode.on_pipeline_start("interrupted", state)
    privacy_mode.record_job_call_locality("interrupted", url="http://127.0.0.1/v1")
    privacy_mode.sync_job_audit_into_state("interrupted", state)
    # A child crash leaves the last checkpoint but loses the live counters.
    privacy_mode.end_pipeline_audit("interrupted")
    privacy_mode.on_pipeline_start("interrupted", state)
    privacy_mode.record_job_call_locality("interrupted", url="http://127.0.0.1/v1")
    record = privacy_mode.on_pipeline_complete("interrupted", state)
    assert record["local_call_count"] == 2
    assert record["privacy_mode_only"] is True
    assert record["fully_local"] is False


def test_guarded_httpx_get_is_transparent_when_privacy_mode_is_off(isolated_privacy, monkeypatch):
    import httpx

    seen = []

    def fake_get(url, **kwargs):
        seen.append((url, kwargs))
        return httpx.Response(200, request=httpx.Request("GET", url), json={"data": []})

    monkeypatch.setattr(core.httpx, "get", fake_get)
    privacy_mode.set_enabled(False)
    resp = privacy_mode.guarded_httpx_get(
        "https://relay.example.com/v1/models",
        purpose="model_catalog",
        headers={"Accept": "application/json"},
        timeout=20.0,
    )
    assert resp.status_code == 200
    assert seen == [("https://relay.example.com/v1/models",
                     {"headers": {"Accept": "application/json"}, "timeout": 20.0})]

    privacy_mode.set_enabled(True)
    with pytest.raises(privacy_mode.PrivacyModeBlockedError):
        privacy_mode.guarded_httpx_get(
            "https://relay.example.com/v1/models",
            purpose="model_catalog",
        )
    assert len(seen) == 1


def test_guarded_urlopen_uses_cached_certifi_ssl_context(isolated_privacy, monkeypatch):
    import ssl
    import urllib.request
    import certifi

    privacy_mode.set_enabled(False)
    monkeypatch.setattr(privacy_mode, "_URLLIB_SSL_CONTEXT", None)

    created = []
    real_create = ssl.create_default_context

    def spy_create_default_context(*args, **kwargs):
        ctx = real_create(*args, **kwargs)
        created.append((args, kwargs, ctx))
        return ctx

    monkeypatch.setattr(ssl, "create_default_context", spy_create_default_context)

    captured = []

    def fake_urlopen(req, **kwargs):
        captured.append((req, kwargs))
        return "ok"

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    assert privacy_mode.guarded_urlopen("https://api.github.com/repos/xueyang-dev/Folith/releases/latest",
                                        purpose="update_check", timeout=8.0) == "ok"
    assert privacy_mode.guarded_urlopen("https://api.github.com/repos/xueyang-dev/Folith/releases/latest",
                                        purpose="update_check") == "ok"

    assert len(created) == 1
    assert created[0][1] == {"cafile": certifi.where()}
    expected_ctx = created[0][2]
    assert len(captured) == 2
    assert captured[0][1] == {"timeout": 8.0, "context": expected_ctx}
    assert captured[1][1] == {"context": expected_ctx}


def test_default_ssl_context_falls_back_when_certifi_unavailable(monkeypatch, tmp_path):
    import ssl
    import sys
    import certifi

    calls = []
    real_create = ssl.create_default_context

    def spy_create_default_context(*args, **kwargs):
        calls.append(kwargs)
        return real_create(*args, **kwargs)

    monkeypatch.setattr(ssl, "create_default_context", spy_create_default_context)

    # Case 1: certifi.where() points to a missing file -> fallback without cafile
    monkeypatch.setattr(privacy_mode, "_URLLIB_SSL_CONTEXT", None)
    monkeypatch.setattr(certifi, "where", lambda: str(tmp_path / "missing-cacert.pem"))
    ctx_missing = privacy_mode.default_ssl_context()
    assert isinstance(ctx_missing, ssl.SSLContext)
    assert calls[-1] == {}

    # Case 2: certifi.where() raises -> fallback without cafile
    monkeypatch.setattr(privacy_mode, "_URLLIB_SSL_CONTEXT", None)
    monkeypatch.setattr(certifi, "where", lambda: (_ for _ in ()).throw(OSError("broken bundle")))
    ctx_error = privacy_mode.default_ssl_context()
    assert isinstance(ctx_error, ssl.SSLContext)
    assert calls[-1] == {}

    # Case 3: importing certifi fails -> fallback without cafile
    monkeypatch.setattr(privacy_mode, "_URLLIB_SSL_CONTEXT", None)
    monkeypatch.setitem(sys.modules, "certifi", None)
    ctx_no_module = privacy_mode.default_ssl_context()
    assert isinstance(ctx_no_module, ssl.SSLContext)
    assert calls[-1] == {}


def test_guarded_urlopen_blocks_before_connect_and_leaves_custom_opener_untouched(
        isolated_privacy, monkeypatch):
    import ssl
    import urllib.request

    monkeypatch.setattr(privacy_mode, "_URLLIB_SSL_CONTEXT", None)
    ssl_calls = []
    urlopen_calls = []
    monkeypatch.setattr(ssl, "create_default_context",
                        lambda *a, **k: ssl_calls.append((a, k)))
    monkeypatch.setattr(urllib.request, "urlopen",
                        lambda *a, **k: urlopen_calls.append((a, k)))

    # Privacy Mode ON blocks non-loopback targets before building context or connecting.
    privacy_mode.set_enabled(True)
    with pytest.raises(privacy_mode.PrivacyModeBlockedError):
        privacy_mode.guarded_urlopen(
            "https://api.github.com/repos/xueyang-dev/Folith/releases/latest",
            purpose="update_check",
            timeout=8.0,
        )
    assert ssl_calls == []
    assert urlopen_calls == []

    # Custom opener receives no injected context kwarg.
    privacy_mode.set_enabled(False)
    opener_calls = []

    def custom_opener(req, **kwargs):
        opener_calls.append((req, kwargs))
        return "stub-response"

    assert privacy_mode.guarded_urlopen("https://example.com/a", opener=custom_opener) == "stub-response"
    assert privacy_mode.guarded_urlopen("https://example.com/b", opener=custom_opener, timeout=5.0) == "stub-response"
    assert opener_calls == [
        ("https://example.com/a", {}),
        ("https://example.com/b", {"timeout": 5.0}),
    ]
    assert ssl_calls == []
    assert urlopen_calls == []
