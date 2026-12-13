"""#887: an empty AI explanation must name a cause and offer a next step."""
from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

from folith.qt import ai_explain, i18n


def _packet():
    return ai_explain.build_packet(
        {"source": "Crown colophon", "target": "皇冠标识",
         "reason": "entity_conflict", "type": "terminology", "segment_index": 14},
        state={"target_lang": "简体中文"})


def _openai_response(content="", *, finish_reason="stop",
                     reasoning_content=None, refusal=None):
    return SimpleNamespace(choices=[SimpleNamespace(
        finish_reason=finish_reason,
        message=SimpleNamespace(
            content=content, reasoning_content=reasoning_content,
            refusal=refusal))])


def _explain_response(response, *, cache=None):
    from folith import llm_transport

    raw = llm_transport.openai_response_text(response)
    return ai_explain.explain(
        _packet(), call=lambda *_a, **_k: raw, cache=cache, key="empty-887")


def test_empty_content_is_a_named_failure_not_an_empty_success():
    result = _explain_response(_openai_response(""))
    assert result["ok"] is False
    assert result["failure"] == "empty_content"
    assert result["response_chars"] == 0
    assert result["text"] == ""


def test_reasoning_only_response_names_the_reasoning_case():
    result = _explain_response(
        _openai_response(None, reasoning_content="The term is a compound..."))
    assert result["ok"] is False
    assert result["failure"] == "reasoning_only"
    assert result["reasoning_chars"] > 0


def test_finish_reason_length_names_the_truncation_case():
    result = _explain_response(_openai_response("", finish_reason="length"))
    assert result["ok"] is False
    assert result["failure"] == "length"
    assert result["finish_reason"] == "length"


def test_filtered_response_names_the_filter_case():
    for response in (
        _openai_response("", finish_reason="content_filter"),
        _openai_response(None, finish_reason="stop", refusal="I cannot help"),
    ):
        result = _explain_response(response)
        assert result["ok"] is False
        assert result["failure"] == "filtered"
        assert result["filtered"] is True


def test_gemini_blocked_response_is_a_filtered_failure_not_an_exception():
    from folith import llm_transport

    class Blocked:
        @property
        def text(self):
            raise ValueError("blocked by safety")

        candidates = []
        prompt_feedback = SimpleNamespace(block_reason="SAFETY")

    raw = llm_transport.gemini_response_text(Blocked())
    result = ai_explain.explain(
        _packet(), call=lambda *_a, **_k: raw, key="gemini-blocked-887")
    assert result["ok"] is False
    assert result["failure"] == "filtered"
    assert result["filtered"] is True


def test_gemini_filtered_and_length_finish_reasons_are_classified():
    from folith import llm_transport
    from folith.qt import explain_outcome

    def response(finish_reason):
        return SimpleNamespace(
            text="", candidates=[SimpleNamespace(finish_reason=finish_reason)],
            prompt_feedback=None)

    for reason in ("SAFETY", "RECITATION", "SPII", "BLOCKLIST"):
        raw = llm_transport.gemini_response_text(response(reason))
        assert raw.filtered is True, reason
        assert explain_outcome.classify(raw) == "filtered", reason
    length = llm_transport.gemini_response_text(response("MAX_TOKENS"))
    assert explain_outcome.classify(length) == "length"
    empty = llm_transport.gemini_response_text(response("STOP"))
    assert explain_outcome.classify(empty) == "empty_content"


def test_normal_answer_is_unchanged():
    result = _explain_response(
        _openai_response("皇冠标识 is a different compound term."))
    assert result["ok"] is True
    assert result["text"] == "皇冠标识 is a different compound term."
    assert result["failure"] == ""


def test_empty_failures_are_logged_with_length_and_finish_reason(caplog):
    with caplog.at_level(logging.WARNING, logger="folith.qt.ai_explain"):
        _explain_response(_openai_response("", finish_reason="length"))
    text = caplog.text
    assert "ai_explain" in text
    assert "response_chars=0" in text
    assert "finish_reason='length'" in text


def test_empty_failure_is_not_cached():
    cache = ai_explain.ExplanationCache()
    calls = []

    def call(*_args, **_kwargs):
        from folith import llm_transport
        calls.append(1)
        return llm_transport.openai_response_text(_openai_response(""))

    first = ai_explain.explain(_packet(), call=call, cache=cache, key="no-cache-887")
    second = ai_explain.explain(_packet(), call=call, cache=cache, key="no-cache-887")
    assert first["ok"] is False and second["ok"] is False
    assert first["cached"] is False and second["cached"] is False
    assert len(calls) == 2


@pytest.mark.parametrize("code,needle", [
    ("empty_content", "没有返回内容"),
    ("reasoning_only", "推理过程"),
    ("length", "长度上限"),
    ("filtered", "过滤"),
])
def test_panel_shows_cause_and_retry(code, needle):
    from PySide6.QtWidgets import QApplication

    QApplication.instance() or QApplication([])
    i18n.set_language("zh-CN")
    panel = ReviewPanelForTest()
    try:
        panel._apply_explanation((panel._explain_ticket, {
            "ok": False, "failure": code, "text": "", "error": ""}))
        status = panel.explain_status.text()
        assert needle in status, status
        assert panel.explain_text.isHidden()
        assert not panel.explain_retry.isHidden()
        assert "重试" in status or "重试" in panel.explain_retry.text()
    finally:
        panel.close()


def ReviewPanelForTest():
    from folith.qt.review_panel import ReviewPanel

    return ReviewPanel()
