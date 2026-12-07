"""#673 items 3 & 4: schema-aligned prompts, Gemini thinking_config/structured output,
parse-retry feedback, 1-by-1 fallback sibling propagation, and intra-batch TM bridging.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import core
from folith import model_roles
from folith.engine import translation_retry_helpers as helpers


def test_openai_schema_mode_emits_matching_prompt_without_array_contradiction():
    captured: list[dict] = []

    def fake_call(provider, api_key, model, system_prompt, user_prompt,
                  temperature=0.1, response_format=None):
        captured.append({
            "provider": provider,
            "system": system_prompt,
            "user": user_prompt,
            "response_format": response_format,
        })
        if isinstance(response_format, dict) and response_format.get("type") == "json_schema":
            return json.dumps({"translations": [{"index": 0, "text": "译文一"}, {"index": 1, "text": "译文二"}]})
        return json.dumps(["译文一", "译文二"])

    out_openai = core.translate_batch(
        ["One", "Two"], [], [], "", "", "简体中文",
        "OpenAI", "test-key", "gpt-4o", call_llm_fn=fake_call,
    )
    assert out_openai == ["译文一", "译文二"]
    assert captured[0]["response_format"]["type"] == "json_schema"
    assert "JSON Schema" in captured[0]["system"]
    assert "JSON 字符串数组" not in captured[0]["system"]

    # Non-schema provider keeps JSON string array instruction.
    out_ds = core.translate_batch(
        ["One", "Two"], [], [], "", "", "简体中文",
        "DeepSeek", "test-key", "deepseek-flash", call_llm_fn=fake_call,
    )
    assert out_ds == ["译文一", "译文二"]
    assert captured[1]["response_format"] is None
    assert "JSON 字符串数组" in captured[1]["system"]

    # repair_batch also aligns prompt with active json_schema for OpenAI.
    repaired = core.repair_batch(
        ["One", "Two"], ["一", "错"],
        [{"segment_index": 1, "severity": "actionable", "reason": "fix"}],
        "", "", "简体中文", "OpenAI", "test-key", "gpt-4o", call_llm_fn=fake_call,
    )
    assert repaired == ["译文一", "译文二"]
    assert captured[2]["response_format"]["type"] == "json_schema"
    assert "JSON Schema" in captured[2]["system"]
    assert "JSON 字符串数组" not in captured[2]["system"]
    assert "JSON 字符串数组" not in captured[2]["user"]


def test_gemini_capabilities_structured_output_and_thinking_config(monkeypatch):
    caps = model_roles.provider_capabilities(core.PROVIDERS, "Gemini", "gemini-2.5-flash")
    assert caps.get("supports_response_format") is True
    assert caps.get("supports_json_object") is True
    assert not caps.get("plain_text_only")
    assert core._native_translation_response_format("Gemini", "gemini-2.5-flash", 2) == {
        "type": "json_object",
    }

    seen_configs: list[dict] = []

    class FakeThinkingConfig:
        def __init__(self, *, thinking_budget):
            self.thinking_budget = thinking_budget

    class FakeGenerateContentConfig:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            seen_configs.append(kwargs)

    class FakeModels:
        def generate_content(self, *, model, contents, config):
            return SimpleNamespace(text='["你好"]', usage_metadata=None, request_id="req-1")

    class FakeClient:
        def __init__(self, api_key="", http_options=None):
            self.models = FakeModels()

        def close(self):
            pass

    fake_genai = SimpleNamespace(
        Client=FakeClient,
        types=SimpleNamespace(
            ThinkingConfig=FakeThinkingConfig,
            GenerateContentConfig=FakeGenerateContentConfig,
            HttpOptions=lambda **kw: kw,
            HttpRetryOptions=lambda **kw: kw,
        ),
    )
    monkeypatch.setattr(core, "_lazy", lambda name: fake_genai if name == "genai" else None)

    out = core._call_llm_transport(
        core.PROVIDERS["Gemini"], "Gemini", "test-gemini-key", "gemini-2.5-flash",
        "sys", "user",
        response_format={"type": "json_object"},
        reasoning_effort="low",
    )
    assert out == '["你好"]'
    assert seen_configs[0]["response_mime_type"] == "application/json"
    assert isinstance(seen_configs[0]["thinking_config"], FakeThinkingConfig)
    assert seen_configs[0]["thinking_config"].thinking_budget == 1024

    # reasoning_mode="off" sets thinking_budget=0.
    core._call_llm_transport(
        core.PROVIDERS["Gemini"], "Gemini", "test-gemini-key", "gemini-2.5-flash",
        "sys", "user", reasoning_mode="off",
    )
    assert seen_configs[1]["thinking_config"].thinking_budget == 0


def test_parse_failure_retry_includes_sanitized_feedback_while_transport_retry_does_not():
    prompts: list[str] = []
    attempt = {"n": 0}

    def flaky_protocol(provider, api_key, model, system_prompt, user_prompt,
                       temperature=0.1, response_format=None):
        prompts.append(user_prompt)
        attempt["n"] += 1
        if attempt["n"] == 1:
            return '["only-one-item-secret-leak-token"]'  # count mismatch for 2 segments
        return '["第一段", "第二段"]'

    res = core.translate_batch(
        ["First", "Second"], [], [], "", "", "简体中文",
        "DeepSeek", "dummy-key-for-test", "deepseek-flash", call_llm_fn=flaky_protocol,
    )
    assert res == ["第一段", "第二段"]
    assert len(prompts) == 2
    assert "格式纠正提示" not in prompts[0]
    assert "格式纠正提示" in prompts[1]
    assert "wrong_item_count" in prompts[1]
    assert "2" in prompts[1]
    # Never echoes raw model output or secrets into retry prompt.
    assert "secret-leak-token" not in prompts[1]
    assert "dummy-key-for-test" not in prompts[1]

    # Non-protocol transport error does not append format feedback.
    t_prompts: list[str] = []
    t_attempt = {"n": 0}

    def flaky_transport(provider, api_key, model, system_prompt, user_prompt,
                        temperature=0.1, response_format=None):
        t_prompts.append(user_prompt)
        t_attempt["n"] += 1
        if t_attempt["n"] == 1:
            raise ConnectionError("temporary reset")
        return '["第一段"]'

    assert core.translate_batch(
        ["First"], [], [], "", "", "简体中文",
        "DeepSeek", "test-key", "deepseek-flash", call_llm_fn=flaky_transport,
    ) == ["第一段"]
    assert t_prompts[0] == t_prompts[1]


def test_one_by_one_fallback_propagates_sibling_targets_and_bridges_tm_gaps():
    batch = [
        "Chapter 1: The Archive",   # 0: TM hit
        "He entered the room.",     # 1: to_translate
        "---",                      # 2: passthrough
        "She followed him inside.", # 3: to_translate
        "They spoke quietly.",      # 4: to_translate
    ]
    batch_pairs = [
        {"source": batch[0], "target": "第一章：档案馆", "target_provenance": "tm_approved"},
        None,
        {"source": batch[2], "target": "---", "target_provenance": "reviewed"},
        None,
        None,
    ]
    to_translate = [(1, batch[1]), (3, batch[3]), (4, batch[4])]

    # Intra-batch bridging adds resolved TM/passthrough segments before the last LLM item.
    earlier_entry = {"segment_index": 0, "level": "reviewed", "source": "Earlier line.", "target": "更早的译文。"}
    bridged_prev_src, bridged_prev_tgt = helpers.bridge_intrabatch_context(
        ["Earlier line."], [earlier_entry], batch_pairs, to_translate, offset=10,
    )
    assert "Chapter 1: The Archive" in bridged_prev_src
    assert any(item["target"] == "第一章：档案馆" and item["segment_index"] == 10 for item in bridged_prev_tgt)
    assert "---" in bridged_prev_src

    # Quarantined source_review_required rows must NOT leak into bridged context.
    q_pairs = [
        {"source": "Corrupted OCR", "target": "", "target_provenance": "source_review_required"},
        None,
    ]
    q_src, q_tgt = helpers.bridge_intrabatch_context(["Prev"], [earlier_entry], q_pairs, [(1, "Good")], offset=20)
    assert q_src == ["Prev"] and q_tgt == [earlier_entry]

    # 1-by-1 fallback feeds freshly translated siblings into subsequent segments
    # in the exact dict schema accepted by context.render_context_packet.
    from folith import context as ctx_mod

    seen_packets: list[dict] = []
    reply_map = {
        batch[1]: "他走进房间。",
        batch[3]: "她跟着他走了进去。",
        batch[4]: "他们低声交谈。",
    }
    base_packet = {
        "previous_source_context": ["Earlier line."],
        "previous_accepted_target_context": [earlier_entry],
        "next_source_context": ["After batch."],
    }

    def fake_single(src, pkt, prev_src, next_src):
        rendered, _ = ctx_mod.render_context_packet_with_stats(pkt)
        assert rendered
        seen_packets.append(pkt)
        return reply_map[src]

    out = helpers.translate_one_by_one_fallback(
        to_translate, batch, batch_pairs, base_packet,
        ["Earlier line."], ["After batch."],
        translate_single_fn=fake_single,
        cancel_check=lambda: False,
        offset=10,
    )
    assert out == ["他走进房间。", "她跟着他走了进去。", "他们低声交谈。"]
    # Segment 1 sees TM hit from index 0.
    assert any(item["target"] == "第一章：档案馆" for item in seen_packets[0]["previous_accepted_target_context"])
    # Segment 3 sees freshly translated segment 1 AND passthrough index 2.
    assert any(item["target"] == "他走进房间。" for item in seen_packets[1]["previous_accepted_target_context"])
    assert "He entered the room." in seen_packets[1]["previous_source_context"]
    assert any(item["target"] == "---" for item in seen_packets[1]["previous_accepted_target_context"])
    # Segment 4 sees both freshly translated siblings (1 and 3).
    assert any(item["target"] == "他走进房间。" for item in seen_packets[2]["previous_accepted_target_context"])
    assert any(item["target"] == "她跟着他走了进去。" for item in seen_packets[2]["previous_accepted_target_context"])
