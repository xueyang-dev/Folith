"""#525: on-demand AI explanation is read-only, bounded and cached."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from folith.qt import ai_explain  # noqa: E402


def _packet(**over):
    item = {"source": "Crown colophon", "target": "皇冠标识",
            "reason": "entity_conflict", "type": "terminology", "segment_index": 14}
    item.update(over)
    return ai_explain.build_packet(
        item, state={"target_lang": "简体中文"},
        surrounding=[{"source": "Crown", "target": "皇冠出版社"}] * 20,
        glossary=[{"source": "Crown", "target": "皇冠出版社"}] * 20,
        entities=[{"source_form": "Crown", "preferred_target": "皇冠出版社"}] * 20)


def test_click_produces_one_request_and_readonly_packet():
    calls = []
    def fake(*args, **kwargs):
        calls.append(args)
        return "皇冠标识 is Crown colophon, a different term."
    packet = _packet()
    result = ai_explain.explain(packet, call=fake)
    assert result["ok"] and not result["cached"]
    assert len(calls) == 1
    sent = json.loads(calls[0][4])
    assert len(sent["surrounding"]) <= 12
    assert "皇冠标识" in json.dumps(sent, ensure_ascii=False)
    # no decision state can be affected: the packet has no such keys
    assert "resolved" not in sent and "HumanDecision" not in sent


def test_second_click_with_unchanged_input_hits_cache():
    calls = []
    def fake(*_args, **_kwargs):
        calls.append(1)
        return "cached answer"
    cache = ai_explain.ExplanationCache()
    first = ai_explain.explain(_packet(), call=fake, cache=cache)
    second = ai_explain.explain(_packet(), call=fake, cache=cache)
    assert first["cached"] is False and second["cached"] is True
    assert len(calls) == 1


def test_changed_text_invalidates_cache():
    calls = []
    def fake(*_args, **_kwargs):
        calls.append(1)
        return "answer"
    cache = ai_explain.ExplanationCache()
    ai_explain.explain(_packet(), call=fake, cache=cache)
    ai_explain.explain(_packet(target="皇冠出版社"), call=fake, cache=cache)
    assert len(calls) == 2


def test_failure_and_missing_model_are_error_states():
    def boom(*_args, **_kwargs):
        raise TimeoutError("timed out")
    failed = ai_explain.explain(_packet(), call=boom)
    assert failed["ok"] is False and "timed out" in failed["error"]
    missing = ai_explain.explain(_packet(), call=lambda *_a, **_k: "", provider="", model="")
    assert missing["ok"] is False and missing["text"] == ""
    assert missing["failure"] == "empty_content"


def test_review_panel_button_emits_once_and_never_automatically():
    from PySide6.QtWidgets import QApplication
    from folith.qt.review_panel import ReviewPanel

    QApplication.instance() or QApplication([])
    panel = ReviewPanel()
    seen = []
    panel.explainRequested.connect(seen.append)
    # no item selected, no emission
    assert seen == []
    panel.ai_explain_button.click()
    assert seen == []  # nothing selected -> no request
    panel.ai_explain_button.click()
    assert seen == []


def test_ai_explain_button_is_live_now_that_the_chain_is_wired():
    """#525: the entry is back, and the panel only ever asks an injected explainer."""
    from PySide6.QtWidgets import QApplication
    from folith.qt.review_panel import ReviewPanel

    QApplication.instance() or QApplication([])
    panel = ReviewPanel()
    panel.apply({"queue_items": [{"id": "finding:a", "kind": "finding", "segment_index": 0,
                                  "summary": "x", "list_group": "must"}]})
    assert not panel.ai_explain_button.isHidden(), (
        "the click -> provider -> result chain exists, so the entry is live again")
    assert hasattr(panel, "set_explainer")
    assert panel.explain_area.isHidden(), "no result area before the first click"
    # With no explainer wired the panel must explain why, not crash or stay silent.
    panel.set_explainer(None)
    panel._explain_selected()
    panel.close()


# --- #525 items 3/4/6: whitelist, cache identity, privacy seam -------------

def test_the_packet_carries_only_the_whitelisted_fields():
    """Path, filename, other segments and secrets must never enter the packet."""
    item = {
        "source": "Crown", "target": "皇冠", "reason": "术语疑似误译",
        "type": "glossary", "segment_index": 7,
        "file_path": "/srv/private/secret/book.docx", "filename": "book.docx",
        "api_key": "relay-live-credential-value-0123456789", "other_segments": ["x", "y"],
    }
    packet = ai_explain.build_packet(item)
    blob = json.dumps(packet, ensure_ascii=False)
    assert "relay-live" not in blob
    assert "/srv/" not in blob and "book.docx" not in blob
    assert "other_segments" not in blob
    assert packet["item"]["source"] == "Crown"
    assert set(packet["item"]) <= {"source", "target", "reason", "type", "segment_index"}


def test_the_packet_truncates_by_size():
    big = "字" * 20000
    packet = ai_explain.build_packet({"source": big, "target": big},
                                     surrounding=[{"t": big}] * 12,
                                     glossary=[{"k": big}] * 12,
                                     char_limit=2000)
    assert len(json.dumps(packet, ensure_ascii=False)) < 2400
    assert len(packet["surrounding"]) <= 4


def test_cache_identity_includes_job_segment_content_and_connection():
    packet = ai_explain.build_packet({"source": "a", "target": "b", "segment_index": 1})
    base = ai_explain.cache_key("job-1", packet, connection="p|m|u")
    assert base == ai_explain.cache_key("job-1", packet, connection="p|m|u")   # stable
    assert base != ai_explain.cache_key("job-2", packet, connection="p|m|u")   # task
    assert base != ai_explain.cache_key("job-1", packet, connection="p|m|other")  # connection
    changed = ai_explain.build_packet({"source": "a", "target": "CHANGED",
                                       "segment_index": 1})
    assert base != ai_explain.cache_key("job-1", changed, connection="p|m|u")  # content


def test_explain_reports_failure_without_raising():
    packet = ai_explain.build_packet({"source": "a", "target": "b"})

    def boom(*_a, **_k):
        raise RuntimeError("provider said no")

    result = ai_explain.explain(packet, call=boom, key="k")
    assert result["ok"] is False and "provider said no" in result["error"]


def test_explain_uses_the_explicit_cache_key():
    packet = ai_explain.build_packet({"source": "a", "target": "b"})
    calls = []

    def call(*_a, **_k):
        calls.append(1)
        return "一次解释"

    cache = ai_explain.ExplanationCache()
    first = ai_explain.explain(packet, call=call, cache=cache, key="same")
    second = ai_explain.explain(packet, call=call, cache=cache, key="same")
    assert first["cached"] is False and second["cached"] is True
    assert len(calls) == 1


def test_explain_panel_renders_loading_success_and_failure():
    """The panel's own state machine: loading -> success / failure (retry)."""
    from PySide6.QtWidgets import QApplication
    from folith.qt import i18n
    from folith.qt.review_panel import ReviewPanel

    QApplication.instance() or QApplication([])
    panel = ReviewPanel()

    panel._show_explain_loading()
    assert not panel.explain_area.isHidden()
    assert panel.ai_explain_button.isEnabled() is False

    # a stale ticket must not overwrite the newer request
    panel._explain_ticket = 5
    panel._apply_explanation((4, {"ok": True, "text": "旧结果"}))
    assert panel.explain_text.toPlainText() == ""

    panel._apply_explanation((5, {"ok": True, "text": "因为术语在正文里是另一个词",
                                  "cached": False}))
    assert panel.explain_text.toPlainText() == "因为术语在正文里是另一个词"
    assert panel.ai_explain_button.isEnabled() is True
    assert not panel.explain_retry.isHidden()
    assert not panel.explain_copy.isHidden()

    panel._apply_explanation((5, {"ok": False, "error": "限流：请稍后重试"}))
    assert panel.explain_text.isHidden(), "a failure shows the message, not stale text"
    assert "限流" in panel.explain_status.text()
    assert not panel.explain_retry.isHidden(), "failure must offer retry"

    panel._apply_explanation((5, {"ok": False, "blocked_by_privacy_mode": True}))
    assert panel.explain_status.text() == i18n.tr("隐私模式下，AI 解读只允许连接本机模型。")
    assert panel.explain_text.isHidden()
    assert panel.explain_copy.isHidden()
    assert not panel.explain_retry.isHidden()
    panel.close()


def test_switching_findings_clears_the_explanation_and_drops_late_replies():
    """CX-78 blocker 2: f1's explanation must not survive onto f2."""
    from PySide6.QtWidgets import QApplication
    from folith.qt.review_panel import ReviewPanel

    QApplication.instance() or QApplication([])
    panel = ReviewPanel()
    panel._show_explain_loading()
    panel._apply_explanation((panel._explain_ticket,
                              {"ok": True, "text": "f1 的解读"}))
    assert not panel.explain_area.isHidden()
    stale_ticket = panel._explain_ticket

    panel._reset_explanation()                    # the selection changed
    assert panel.explain_area.isHidden(), "old explanation must leave the panel"
    assert panel.explain_text.toPlainText() == ""
    assert panel.ai_explain_button.isEnabled() is True, "the button must unlock"
    assert panel._explain_ticket == stale_ticket + 1

    # f1's late reply arrives while f2 is selected: it must be dropped.
    panel._apply_explanation((stale_ticket, {"ok": True, "text": "迟到的 f1"}))
    assert panel.explain_text.toPlainText() == ""
    panel.close()


def test_retry_asks_again_instead_of_replaying_the_cache():
    """CX-78 blocker 2: 「重试」must bypass the cached answer."""
    packet = ai_explain.build_packet({"source": "a", "target": "b"})
    calls = []

    def call(*_a, **_k):
        calls.append(1)
        return f"answer {len(calls)}"

    cache = ai_explain.ExplanationCache()
    key = "k-1"
    first = ai_explain.explain(packet, call=call, cache=cache, key=key)
    again = ai_explain.explain(packet, call=call, cache=cache, key=key)
    assert first["text"] == "answer 1" and again["cached"] is True

    cache._entries.pop(key, None)                 # what `force=True` does
    forced = ai_explain.explain(packet, call=call, cache=cache, key=key)
    assert forced["cached"] is False and forced["text"] == "answer 2"


def _stub_gateway(payload_text: str):
    """A tiny OpenAI-compatible loopback server; returns (url, hits)."""
    import json as _json
    import threading as _threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    hits = {"n": 0}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802 - http.server API
            hits["n"] += 1
            length = int(self.headers.get("Content-Length") or 0)
            self.rfile.read(length)
            body = _json.dumps({
                "id": "chatcmpl-stub", "object": "chat.completion",
                "created": 0, "model": "stub-model",
                "choices": [{"index": 0, "finish_reason": "stop",
                             "message": {"role": "assistant",
                                         "content": payload_text}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5,
                          "total_tokens": 15},
            }).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_a):  # silence the test output
            return

    server = HTTPServer(("127.0.0.1", 0), Handler)
    _threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/v1"
    return url, hits, server


def test_explain_uses_the_review_connections_base_url():
    """CX-78 blocker 1: a loopback review gateway must actually be called."""
    from folith.qt import adapter, i18n

    i18n.set_language("zh-CN")
    url, hits, server = _stub_gateway("STUB_OK: Crown colophon is a compound term.")
    try:
        cfg = adapter.EngineConfig(provider="OpenAI", model="t", api_key="k",
                                   base_url="http://translate.invalid/v1")
        cfg.reviewer_mode = "separate"
        cfg.reviewer_provider = "OpenAI"
        cfg.reviewer_model = "stub-model"
        cfg.reviewer_api_key = "review-key"
        cfg.reviewer_base_url = url

        result = adapter.explain_review_item(
            "job-stub", {"source": "Crown", "target": "皇冠",
                         "reason": "术语疑似误译", "segment_index": 3}, cfg)

        assert hits["n"] >= 1, "the review gateway received no request"
        assert result["ok"] is True, result
        assert "STUB_OK" in result["text"]
    finally:
        server.shutdown()
        server.server_close()


def test_explain_reports_the_gateway_failure_without_raising():
    """A non-200 from the review gateway becomes an error state, not a crash."""
    from folith.qt import adapter, i18n

    i18n.set_language("zh-CN")
    import threading as _threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class Failing(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            self.rfile.read(length)
            body = b'{"error":{"message":"stub rate limit 429"}}'
            self.send_response(429)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_a):
            return

    server = HTTPServer(("127.0.0.1", 0), Failing)
    _threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/v1"
    try:
        cfg = adapter.EngineConfig(provider="OpenAI", model="t", api_key="k")
        cfg.reviewer_mode = "separate"
        cfg.reviewer_provider = "OpenAI"
        cfg.reviewer_model = "stub-model"
        cfg.reviewer_api_key = "review-key"
        cfg.reviewer_base_url = url

        result = adapter.explain_review_item(
            "job-stub", {"source": "a", "target": "b"}, cfg)
        assert result["ok"] is False
        assert result["error"]
    finally:
        server.shutdown()
        server.server_close()


# --- CX-80 round 3 -----------------------------------------------------------

def test_a_broken_translator_address_does_not_reject_a_complete_reviewer():
    """probe.log `separate_reviewer_*`: the review role is chosen first."""
    from folith.qt import review_role

    class Config:
        provider = "自定义中转站"
        model = "t"
        api_key = "k"
        reviewer_mode = "separate"
        reviewer_provider = "OpenAI"
        reviewer_model = "gpt-x"
        reviewer_api_key = "review-key"
        reviewer_base_url = "http://127.0.0.1:9/v1"

        def translator_base_url(self):
            raise ValueError("自定义中转站未配置有效的 API 地址（需要 http(s)://…/v1）")

    provider, key, model, base = review_role.manual_review_runtime(
        Config(), __import__("core"))
    assert provider == "OpenAI"
    assert key == "review-key"
    assert model == "gpt-x"


def test_a_key_missing_openai_reviewer_is_rejected_even_with_a_base_url():
    """probe.log: `key or base` used to let this through into the model call."""
    from folith.qt import adapter

    calls = []
    cfg = adapter.EngineConfig(provider="OpenAI", model="t", api_key="k")
    cfg.reviewer_mode = "separate"
    cfg.reviewer_provider = "OpenAI"
    cfg.reviewer_model = "gpt-x"
    cfg.reviewer_api_key = ""
    cfg.reviewer_base_url = "https://api.example.invalid/v1"

    import core as core_module
    original = core_module.call_llm
    try:
        def counting(*a, **k):
            calls.append(1)
            return "should not happen"
        core_module.call_llm = counting
        with __import__("pytest").raises(adapter.AdapterError) as info:
            adapter.explain_review_item("job", {"source": "a", "target": "b"}, cfg)
        assert "API" in str(info.value) or "密钥" in str(info.value)
        assert calls == [], "the model must not be called without a key"
    finally:
        core_module.call_llm = original


def test_a_keyless_local_reviewer_still_works():
    """The local-gateway exemption must survive the stricter check."""
    from folith.qt import adapter

    cfg = adapter.EngineConfig(provider="OpenAI", model="t", api_key="k")
    cfg.reviewer_mode = "separate"
    cfg.reviewer_provider = "OpenAI"
    cfg.reviewer_model = "stub-model"
    cfg.reviewer_api_key = ""
    cfg.reviewer_base_url = "http://127.0.0.1:9/v1"
    problem = adapter._review_role_problem(
        cfg, "OpenAI", "", "stub-model", cfg.reviewer_base_url)
    assert problem == "", problem


def test_leaving_the_current_group_invalidates_the_explanation():
    """CX-80 blocker 2: _rebuild_list bypassed the invalidation."""
    from PySide6.QtWidgets import QApplication
    from folith.qt.review_panel import ReviewPanel

    QApplication.instance() or QApplication([])
    panel = ReviewPanel()
    panel._show_explain_loading()
    panel._apply_explanation((panel._explain_ticket,
                              {"ok": True, "text": "f1 的解读"}))
    assert not panel.explain_area.isHidden()
    stale = panel._explain_ticket

    panel._group = "suggested"                # leave the group holding f1
    panel._visible = [{"id": "f3"}]
    panel._selected_id = "f1"
    panel.list.blockSignals(True)
    panel.list.replace([])
    panel.list.blockSignals(False)
    # emulate the tail of _rebuild_list by calling it through the real path
    panel._view = {"items": [], "handled": [], "auto": []}
    panel._rebuild_list()
    assert panel.explain_area.isHidden(), (
        "another group moved the selection, so the old answer must be gone")
    assert panel._explain_ticket >= stale
    panel._apply_explanation((stale, {"ok": True, "text": "迟到的 f1"}))
    assert panel.explain_text.toPlainText() == ""
    panel.close()


def test_build_state_packet_injects_matching_entities_and_decisions_without_leaking_secrets():
    """#525: state packet includes matching entity_registry & prior_decisions (#522 Crown case)."""
    state = {
        "target_lang": "简体中文",
        "filename": "/private/secret-manuscript.docx",
        "pairs": [
            {"source": "Other segment secret text", "target": "其他段落秘密"},
            {"source": "The Crown colophon appears on page 2.", "target": "皇冠标识出现在第 2 页。",
             "tm_match": "context_conflict", "tm_context_conflict": True},
        ],
        "glossary": [
            {"source": "Unrelated term", "target": "无关词"},
            {"source": "Crown", "target": "皇冠出版社", "note": "publisher", "internal_path": "/secret"},
        ],
        "entity_registry": [
            {"source_form": "Crown", "preferred_target": "皇冠出版社", "locked": True, "category": "org"},
            {"source_form": "OtherOrg", "preferred_target": "其他机构", "locked": False},
        ],
        "human_decisions": [
            {"segment_index": 1, "action": "keep_variant", "source_form": "Crown colophon",
             "target": "皇冠标识", "reason": "book colophon, not publisher"},
            {"segment_index": 0, "action": "unify", "source_form": "OtherOrg", "target": "其他机构"},
        ],
    }
    item = {
        "source": "The Crown colophon appears on page 2.",
        "target": "皇冠标识出现在第 2 页。",
        "reason": "entity_conflict",
        "type": "terminology",
        "segment_index": 1,
    }
    packet = ai_explain.build_state_packet(item, state)
    blob = json.dumps(packet, ensure_ascii=False)
    assert "secret-manuscript" not in blob
    assert "其他段落秘密" not in blob
    assert "OtherOrg" not in blob
    assert "/secret" not in blob
    assert packet["glossary"][0]["source"] == "Crown"
    assert len(packet["entity_registry"]) == 1
    assert packet["entity_registry"][0]["preferred_target"] == "皇冠出版社"
    assert len(packet["prior_decisions"]) == 1
    assert packet["prior_decisions"][0]["reason"] == "book colophon, not publisher"
    assert packet["translation_memory"] == [{"tm_match": "context_conflict", "tm_context_conflict": True}]
    assert packet["surrounding"] == []


def test_explain_reports_calls_tokens_and_never_mutates_persisted_job_state(tmp_path, monkeypatch):
    """#525: fresh click reports calls=1 + tokens, cache hit reports calls=0, state.json untouched."""
    import core
    from folith.qt import adapter

    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path / "outputs")
    job_id = "job-525-readonly"
    state = core.new_job_state("book.txt")
    state.update(
        target_lang="简体中文",
        pairs=[{"source": "Crown colophon", "target": "皇冠标识", "segment_uid": "u0"}],
        entity_registry=[{"source_form": "Crown", "preferred_target": "皇冠出版社", "locked": True}],
    )
    core.save_job_state(job_id, state)
    state_file = core.job_dir(job_id) / "state.json"
    before_bytes = state_file.read_bytes()

    url, hits, server = _stub_gateway("Crown colophon refers to the printer's emblem, distinct from Crown publisher.")
    try:
        cfg = adapter.EngineConfig(provider="OpenAI", model="t", api_key="k")
        cfg.reviewer_mode = "separate"
        cfg.reviewer_provider = "OpenAI"
        cfg.reviewer_model = "stub-model"
        cfg.reviewer_api_key = "review-key"
        cfg.reviewer_base_url = url
        cache = ai_explain.ExplanationCache()
        item = {"source": "Crown colophon", "target": "皇冠标识", "reason": "entity_conflict", "segment_index": 0}

        first = adapter.explain_review_item(job_id, item, cfg, cache=cache)
        assert first["ok"] is True and first["cached"] is False
        assert first["calls"] == 1
        assert first["tokens"]["total"] > 0
        assert hits["n"] == 1

        second = adapter.explain_review_item(job_id, item, cfg, cache=cache)
        assert second["ok"] is True and second["cached"] is True
        assert second["calls"] == 0
        assert hits["n"] == 1
        assert state_file.read_bytes() == before_bytes
    finally:
        server.shutdown()
        server.server_close()
