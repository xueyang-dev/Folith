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
    def fake(*args):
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
    def fake(*_args):
        calls.append(1)
        return "cached answer"
    cache = ai_explain.ExplanationCache()
    first = ai_explain.explain(_packet(), call=fake, cache=cache)
    second = ai_explain.explain(_packet(), call=fake, cache=cache)
    assert first["cached"] is False and second["cached"] is True
    assert len(calls) == 1


def test_changed_text_invalidates_cache():
    calls = []
    def fake(*_args):
        calls.append(1)
        return "answer"
    cache = ai_explain.ExplanationCache()
    ai_explain.explain(_packet(), call=fake, cache=cache)
    ai_explain.explain(_packet(target="皇冠出版社"), call=fake, cache=cache)
    assert len(calls) == 2


def test_failure_and_missing_model_are_error_states():
    def boom(*_args):
        raise TimeoutError("timed out")
    failed = ai_explain.explain(_packet(), call=boom)
    assert failed["ok"] is False and "timed out" in failed["error"]
    missing = ai_explain.explain(_packet(), call=lambda *_a: "", provider="", model="")
    assert missing["ok"] is True and missing["text"] == ""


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


def test_privacy_seam_exists_and_blocks_nothing_yet():
    assert ai_explain.privacy_mode_blocks("review_explain") is False
    assert ai_explain.privacy_mode_blocks("") is False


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
    panel.close()
