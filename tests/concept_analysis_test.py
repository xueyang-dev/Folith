"""#976 A8: on-demand concept context analysis (fake model calls only)."""
from __future__ import annotations

import copy
import json
from types import SimpleNamespace

import pytest

import core
from folith import concept_analysis as ca
from folith import concept_cards as cc
from folith import usage
from folith.entity_registry import EntityRegistry


@pytest.fixture()
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    monkeypatch.setenv("FOLITH_OUTPUT_DIR", str(tmp_path))
    monkeypatch.setenv("FOLITH_DESKTOP_DATA_DIR", str(tmp_path))
    yield tmp_path


def _card_with_evidence():
    options = []
    for variant_index, target in enumerate(["维奥莱特", "紫罗兰", "紫罗兰色", "花卉"]):
        evidence = []
        for example_index in range(6):
            segment = variant_index * 10 + example_index
            evidence.append({
                "segment_index": segment,
                "source": f"Violet context {variant_index} example {example_index}.",
                "target": f"{target} 例句 {example_index}。",
            })
        options.append({
            "target": target,
            "count": 6,
            "segment_indexes": [item["segment_index"] for item in evidence],
            "evidence": evidence,
        })
    return {
        "card_id": "concept-test",
        "members": ["Violet"],
        "member_keys": ["violet"],
        "options": options,
        "affected_segments": [0, 1, 2, 3],
    }


def _job_card(job_id: str = "analysis-job"):
    registry = EntityRegistry()
    pairs = []
    for index in range(5):
        pairs.append({
            "source": "Violet bloomed in the garden.",
            "target": f"维奥莱特在花园里盛开了{index}。",
            "target_provenance": "generated",
        })
        registry.observe("Violet", "维奥莱特", segment_id=index)
    for index in range(5, 10):
        pairs.append({
            "source": "Violet walked into the room.",
            "target": f"紫罗兰走进房间{index}。",
            "target_provenance": "generated",
        })
        registry.observe("Violet", "紫罗兰", segment_id=index)
    state = core.new_job_state("analysis.txt")
    state.update(
        p1_done=True, p2_done=True, pairs=pairs,
        paras=[row["source"] for row in pairs],
        entity_registry=registry.to_list(),
        concept_decisions=cc.normalize_concept_decisions({}),
    )
    core.save_job_state(job_id, state)
    saved = core.load_job_state(job_id)
    card = cc.build_concept_cards(saved["entity_registry"], saved["pairs"],
                                  saved["concept_decisions"])[0]
    return job_id, card


def test_build_concept_cards_stays_zero_model_calls(monkeypatch, isolated):
    job_id, card = _job_card("zero-model")
    state = core.load_job_state(job_id)
    monkeypatch.setattr(core, "call_llm",
                        lambda *a, **k: pytest.fail("build_concept_cards called model"))
    cards = cc.build_concept_cards(state["entity_registry"], state["pairs"],
                                   state["concept_decisions"])
    assert cards and cards[0]["options"]
    assert card["options"]


def test_example_selection_caps_four_per_variant_and_twelve_total():
    card = _card_with_evidence()
    examples = ca.select_context_examples(card)
    counts = {}
    for row in examples:
        counts[row["variant"]] = counts.get(row["variant"], 0) + 1
    assert len(examples) == 12
    assert max(counts.values()) <= 4
    assert set(counts) == {"维奥莱特", "紫罗兰", "紫罗兰色", "花卉"}
    assert all(value == 3 for value in counts.values())

    two = _card_with_evidence()
    two["options"] = two["options"][:2]
    selected = ca.select_context_examples(two)
    assert len(selected) == 8
    assert {row["variant"] for row in selected} == {"维奥莱特", "紫罗兰"}

    system, prompt = ca.analysis_prompt(card, examples)
    assert "split" in system and "unify" in system
    assert "逐字" in system
    assert "Violet bloomed" not in prompt
    # Only the twelve selected examples are sent.
    assert prompt.count("原文：") == 12
    assert "Violet context 0 example 0." in prompt
    assert "Violet context 0 example 3." not in prompt


def test_parse_response_drops_non_verbatim_clues_unknown_targets_and_bad_segments():
    card = {
        "card_id": "c", "members": ["Violet"], "member_keys": ["violet"],
        "options": [
            {"target": "维奥莱特", "evidence": [
                {"segment_index": 0, "source": "The violet flower bloomed.",
                 "target": "维奥莱特花开了。"}],
             "segment_indexes": [0]},
            {"target": "紫罗兰", "evidence": [
                {"segment_index": 3, "source": "Violet entered the room.",
                 "target": "紫罗兰走进房间。"}],
             "segment_indexes": [3]},
        ],
        "affected_segments": [0, 3],
    }
    examples = ca.select_context_examples(card)
    raw = json.dumps({
        "recommendation": "split",
        "reason": "花与人名用法不同",
        "variants": [
            {"target": "维奥莱特", "context_cues": ["flower", "fabricated cue"],
             "sense_label": "花", "rationale": "花的语境",
             "evidence_segments": [0, 99]},
            {"target": "紫罗兰", "context_cues": ["entered"],
             "sense_label": "人名", "rationale": "人名语境",
             "evidence_segments": [3]},
            {"target": "未知译名", "context_cues": ["flower"]},
            {"target": "紫罗兰", "context_cues": ["invented clue"]},
        ],
    }, ensure_ascii=False)
    result = ca.parse_analysis_response(raw, examples, card=card)
    assert result["ok"] is True
    assert result["saved"] is False and result["suggestion_only"] is True
    assert result["label"] == "建议，未保存"
    assert result["recommendation"] == "split"
    assert result["keep_variants"] is True
    assert result["preferred_target"] == ""
    variants = {row["target"]: row for row in result["contextual_variants"]}
    assert set(variants) == {"维奥莱特", "紫罗兰"}
    assert variants["维奥莱特"]["context_cues"] == ["flower"]
    assert variants["维奥莱特"]["sense_label"] == "花"
    assert variants["维奥莱特"]["rationale"] == "花的语境"
    assert variants["维奥莱特"]["evidence_segments"] == [0]
    assert variants["紫罗兰"]["context_cues"] == ["entered"]
    assert variants["紫罗兰"]["evidence_segments"] == [3]

    bad = ca.parse_analysis_response("not json", examples, card=card)
    assert bad["ok"] is False
    assert bad["variants"] == []
    assert bad["saved"] is False
    assert bad["label"] == "建议，未保存"


def test_analysis_prompt_and_parse_support_unify_and_fences():
    card = {
        "card_id": "u", "members": ["Violet"], "options": [
            {"target": "维奥莱特", "evidence": [
                {"segment_index": 1, "source": "Violet bloomed.",
                 "target": "维奥莱特开了。"}], "segment_indexes": [1]},
        ], "affected_segments": [1],
    }
    examples = ca.select_context_examples(card)
    raw = "```json\n" + json.dumps({
        "suggested_action": "统一",
        "preferred_target": "维奥莱特",
        "reason": "同一译名足够",
        "variants": [{"target": "维奥莱特", "clues": ["bloomed"],
                      "reason": "原文动词", "evidence_segments": [1]}],
    }, ensure_ascii=False) + "\n```"
    result = ca.parse_analysis_response(raw, examples, card=card)
    assert result["ok"] is True
    assert result["recommendation"] == "unify"
    assert result["preferred_target"] == "维奥莱特"
    assert result["contextual_variants"][0]["context_cues"] == ["bloomed"]
    assert result["contextual_variants"][0]["rationale"] == "原文动词"


def test_analyze_card_context_uses_one_injected_call_and_records_ledger():
    card = {
        "card_id": "c", "members": ["Violet"], "options": [
            {"target": "维奥莱特", "evidence": [
                {"segment_index": 0, "source": "Violet flower.",
                 "target": "维奥莱特花。"}], "segment_indexes": [0]},
        ], "affected_segments": [0],
    }
    calls = []
    ledger = usage.empty_usage()

    def fake_call(provider, api_key, model, system, prompt):
        calls.append((provider, api_key, model, system, prompt))
        return json.dumps({
            "recommendation": "split",
            "variants": [{"target": "维奥莱特", "context_cues": ["flower"],
                          "rationale": "原文是花"}],
        }, ensure_ascii=False)

    result = ca.analyze_card_context(
        card, call_llm=fake_call, provider="fake", api_key="k",
        model="fake-model", ledger=ledger)
    assert len(calls) == 1
    assert result["ok"] is True and result["saved"] is False
    assert result["recommendation"] == "split"
    assert result["contextual_variants"][0]["context_cues"] == ["flower"]
    assert ledger["calls"] == 1
    assert ledger["total_tokens"] > 0
    assert result["usage"]["calls"] == 1


def test_job_analysis_persists_only_usage_ledger_and_marks_suggestion(
        isolated, monkeypatch):
    job_id, card = _job_card("job-analyze")
    before = core.load_job_state(job_id)
    calls = []

    def fake_call(provider, api_key, model, system, prompt, **kwargs):
        calls.append(kwargs)
        from folith.llm_response import ResponseText
        usage.capture_provider_usage("", {
            "prompt_tokens": 42, "completion_tokens": 18, "total_tokens": 60,
        })
        return ResponseText(json.dumps({
            "recommendation": "split",
            "reason": "花园与人名语境不同",
            "variants": [
                {"target": "维奥莱特", "context_cues": ["bloomed"],
                 "sense_label": "花", "rationale": "花园语境",
                 "evidence_segments": [0]},
                {"target": "紫罗兰", "context_cues": ["walked"],
                 "sense_label": "人名", "rationale": "人物语境",
                 "evidence_segments": [5]},
            ],
        }, ensure_ascii=False))

    monkeypatch.setattr(core, "call_llm", fake_call)
    config = SimpleNamespace(
        provider="OpenAI", api_key="synthetic-key", model="fake-model",
        connection_problem=lambda: "",
        translator_base_url=lambda: "http://127.0.0.1:9/v1")
    result = ca.analyze_concept_context(job_id, card, config)
    assert len(calls) == 1
    assert result["ok"] is True
    assert result["saved"] is False and result["suggestion_only"] is True
    assert result["label"] == "建议，未保存"
    assert result["recommendation"] == "split"
    assert {row["target"] for row in result["contextual_variants"]} == {
        "维奥莱特", "紫罗兰"}
    assert all(row["context_cues"] for row in result["contextual_variants"])
    after = core.load_job_state(job_id)
    assert after["pairs"] == before["pairs"]
    assert after["entity_registry"] == before["entity_registry"]
    assert after["concept_decisions"] == before["concept_decisions"]
    ledger = after["llm_usage"]
    assert ledger["calls"] == 1
    assert ledger["failures"] == 0
    assert ledger["prompt_tokens"] == 42
    assert ledger["completion_tokens"] == 18
    assert ledger["total_tokens"] == 60
    assert ledger["exact_token_calls"] == 1
    assert ledger["by_role"][ca.ANALYSIS_ROLE]["calls"] == 1
    assert result["usage"]["calls"] == 1
    assert result["usage_persisted"] is True


def test_failures_timeouts_and_bad_format_do_not_touch_existing_data(
        isolated, monkeypatch):
    job_id, card = _job_card("job-failures")
    before = core.load_job_state(job_id)
    config = SimpleNamespace(
        provider="OpenAI", api_key="synthetic-key", model="fake-model",
        connection_problem=lambda: "",
        translator_base_url=lambda: "http://127.0.0.1:9/v1")

    def boom(*_args, **_kwargs):
        raise RuntimeError("provider down")

    monkeypatch.setattr(core, "call_llm", boom)
    failed = ca.analyze_concept_context(job_id, card, config)
    assert failed["ok"] is False
    assert failed["saved"] is False
    assert failed["variants"] == []
    assert "provider down" in failed["error"]
    after_fail = core.load_job_state(job_id)
    assert after_fail["pairs"] == before["pairs"]
    assert after_fail["entity_registry"] == before["entity_registry"]
    assert after_fail["concept_decisions"] == before["concept_decisions"]
    assert after_fail["llm_usage"]["calls"] == 1
    assert after_fail["llm_usage"]["failures"] == 1

    monkeypatch.setattr(core, "call_llm",
                        lambda *a, **k: (_ for _ in ()).throw(TimeoutError("timed out")))
    timed_out = ca.analyze_concept_context(job_id, card, config)
    assert timed_out["ok"] is False and timed_out["saved"] is False
    assert "timed out" in timed_out["error"]
    after_timeout = core.load_job_state(job_id)
    assert after_timeout["pairs"] == before["pairs"]
    assert after_timeout["concept_decisions"] == before["concept_decisions"]
    assert after_timeout["llm_usage"]["calls"] == 2
    assert after_timeout["llm_usage"]["failures"] == 2

    monkeypatch.setattr(core, "call_llm", lambda *a, **k: "not a json object")
    bad_format = ca.analyze_concept_context(job_id, card, config)
    assert bad_format["ok"] is False and bad_format["saved"] is False
    assert bad_format["variants"] == []
    assert bad_format["error"]
    after_format = core.load_job_state(job_id)
    assert after_format["pairs"] == before["pairs"]
    assert after_format["entity_registry"] == before["entity_registry"]
    assert after_format["concept_decisions"] == before["concept_decisions"]
    assert after_format["llm_usage"]["calls"] == 3
    assert after_format["llm_usage"]["failures"] == 2


def test_timeout_parameter_aborts_wait_without_touching_data(isolated,
                                                              monkeypatch):
    import time
    job_id, card = _job_card("job-timeout")
    before = core.load_job_state(job_id)

    def slow_call(*_args, **_kwargs):
        time.sleep(0.15)
        return json.dumps({"recommendation": "split", "variants": []})

    monkeypatch.setattr(core, "call_llm", slow_call)
    result = ca.analyze_concept_context(job_id, card, timeout=0.01)
    assert result["ok"] is False
    assert "超时" in result["error"]
    assert result["saved"] is False
    after = core.load_job_state(job_id)
    assert after["pairs"] == before["pairs"]
    assert after["concept_decisions"] == before["concept_decisions"]
    assert after["llm_usage"]["calls"] == 1
    assert after["llm_usage"]["failures"] == 1


def test_state_dict_path_and_aliases_are_supported(isolated, monkeypatch):
    state = {
        "pairs": [{"source": "Violet bloomed.", "target": "维奥莱特开了。"}],
        "entity_registry": [], "concept_decisions": {},
    }
    card = {
        "card_id": "alias", "members": ["Violet"], "options": [
            {"target": "维奥莱特", "evidence": [
                {"segment_index": 0, "source": "Violet bloomed.",
                 "target": "维奥莱特开了。"}], "segment_indexes": [0]},
        ], "affected_segments": [0],
    }
    before = copy.deepcopy(state)
    monkeypatch.setattr(core, "call_llm", lambda *a, **k: json.dumps({
        "recommendation": "unify", "preferred_target": "维奥莱特",
        "variants": [{"target": "维奥莱特", "context_cues": ["bloomed"],
                      "rationale": "唯一译名"}],
    }, ensure_ascii=False))
    result = ca.analyze_concept_context(state, card)
    assert result["ok"] is True and result["saved"] is False
    assert result["recommendation"] == "unify"
    assert state["pairs"] == before["pairs"]
    assert state["llm_usage"]["calls"] == 1
