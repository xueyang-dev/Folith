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
    assert result["saved"] is False
    assert result["label"] == "建议，未保存"
    assert result["recommendation"] == "split"
    assert result["preferred_target"] == ""
    variants = {row["target"]: row for row in result["variants"]}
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
    assert result["variants"][0]["context_cues"] == ["bloomed"]
    assert result["variants"][0]["rationale"] == "原文动词"


def test_analyze_concept_context_uses_one_injected_call_and_records_ledger():
    card = {
        "card_id": "c", "members": ["Violet"], "options": [
            {"target": "维奥莱特", "evidence": [
                {"segment_index": 0, "source": "Violet flower.",
                 "target": "维奥莱特花。"}], "segment_indexes": [0]},
        ], "affected_segments": [0],
    }
    state = {
        "pairs": [{"source": "Violet flower.", "target": "维奥莱特花。"}],
    }
    calls = []

    def fake_call(provider, api_key, model, system, prompt):
        calls.append((provider, api_key, model, system, prompt))
        return json.dumps({
            "recommendation": "unify", "preferred_target": "维奥莱特",
            "variants": [{"target": "维奥莱特", "context_cues": ["flower"],
                          "rationale": "原文是花"}],
        }, ensure_ascii=False)

    result = ca.analyze_concept_context(state, card, call_llm=fake_call)
    assert len(calls) == 1
    assert result["ok"] is True and result["saved"] is False
    assert result["recommendation"] == "unify"
    assert result["preferred_target"] == "维奥莱特"
    assert result["variants"][0]["context_cues"] == ["flower"]
    assert state["llm_usage"]["calls"] == 1
    assert state["llm_usage"]["total_tokens"] > 0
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
    assert result["saved"] is False
    assert result["label"] == "建议，未保存"
    assert result["recommendation"] == "split"
    assert {row["target"] for row in result["variants"]} == {
        "维奥莱特", "紫罗兰"}
    assert all(row["context_cues"] for row in result["variants"])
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


def test_state_dict_path_is_supported(isolated, monkeypatch):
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


# ---- Context analysis validation regressions --------------------------------
def _single_target_card(source: str, target: str, *, target_text: str = "",
                        segment_index=0):
    evidence = {"source": source, "target": target_text or target}
    if segment_index is not None:
        evidence["segment_index"] = segment_index
    card = {
        "card_id": "c", "members": ["Violet"], "member_keys": ["violet"],
        "options": [{"target": target, "evidence": [evidence],
                     "segment_indexes": ([segment_index]
                                         if segment_index is not None else [])}],
        "affected_segments": [0],
    }
    return card


def test_parse_accepts_only_source_cues_matching_term_spans_rules():
    from folith import terminology
    card = _single_target_card(
        "The partial bloom was early.", "紫罗兰",
        target_text="部分放贷的紫罗兰开得很早。")
    examples = ca.select_context_examples(card)
    raw = json.dumps({
        "recommendation": "unify", "preferred_target": "紫罗兰",
        "variants": [{"target": "紫罗兰",
                      "context_cues": ["bloom", "放贷", "art"],
                      "rationale": "只看原文"}],
    }, ensure_ascii=False)
    result = ca.parse_analysis_response(raw, examples, card=card)
    assert result["ok"] is True
    assert result["variants"][0]["context_cues"] == ["bloom"]

    try:
        from folith import contextual_terms
    except ImportError:  # A4 lives on its own branch in this worktree
        contextual_terms = None
    for variant in result["variants"]:
        for cue in variant["context_cues"]:
            matched_example = next(
                row["source"] for row in examples
                if terminology.term_spans(cue, row["source"]))
            assert terminology.term_spans(cue, matched_example)
            if contextual_terms is not None:
                matched = contextual_terms.match({
                    "contextual_variants": [{
                        "target": variant["target"],
                        "context_cues": [cue],
                    }]}, matched_example)
                assert matched == {"status": "matched",
                                   "variant": variant["target"],
                                   "cues": [cue]}


def test_parse_rejects_unify_without_a_registered_preferred_target():
    card = _single_target_card("Violet bloomed.", "维奥莱特")
    examples = ca.select_context_examples(card)
    raw = json.dumps({
        "recommendation": "unify", "preferred_target": "堤坝",
        "variants": [{"target": "维奥莱特", "context_cues": ["Violet"]}],
    }, ensure_ascii=False)
    result = ca.parse_analysis_response(raw, examples, card=card)
    assert result["ok"] is False
    assert "没有可用建议" in result["error"]
    assert result["variants"] == []
    assert result["recommendation"] == ""
    assert result["preferred_target"] == ""


def test_parse_rejects_split_when_validation_leaves_one_variant():
    card = {
        "card_id": "two", "members": ["Violet"], "options": [
            {"target": "维奥莱特", "evidence": [
                {"segment_index": 0, "source": "Violet bloomed.",
                 "target": "维奥莱特开了。"}]},
            {"target": "紫罗兰", "evidence": [
                {"segment_index": 1, "source": "Violet walked.",
                 "target": "紫罗兰走了。"}]},
        ],
        "affected_segments": [0, 1],
    }
    examples = ca.select_context_examples(card)
    raw = json.dumps({
        "recommendation": "split",
        "variants": [
            {"target": "维奥莱特", "context_cues": ["Violet"]},
            {"target": "紫罗兰", "context_cues": ["放贷"]},
        ],
    }, ensure_ascii=False)
    result = ca.parse_analysis_response(raw, examples, card=card)
    assert result["ok"] is False
    assert "没有可用建议" in result["error"]
    assert result["variants"] == []
    assert result["recommendation"] == ""


def test_parse_reports_no_usable_suggestion_when_all_clues_are_fabricated():
    card = _single_target_card("Violet bloomed.", "维奥莱特")
    examples = ca.select_context_examples(card)
    raw = json.dumps({
        "recommendation": "split",
        "variants": [{"target": "维奥莱特",
                      "context_cues": ["放贷", "fabricated"]}],
    }, ensure_ascii=False)
    result = ca.parse_analysis_response(raw, examples, card=card)
    assert result["ok"] is False
    assert "没有可用建议" in result["error"]
    assert result["variants"] == []
    assert result["recommendation"] == ""
    assert result["preferred_target"] == ""


def test_examples_without_segment_number_do_not_borrow_pair_position():
    card = _single_target_card(
        "The river bed was dry.", "河床",
        target_text="河床干了。", segment_index=None)
    pairs = [{"source": "Chapter one.", "target": "第一章。"}]
    examples = ca.select_context_examples(card, pairs)
    assert len(examples) == 1
    assert examples[0].get("segment_index") is None
    assert examples[0]["source"] == "The river bed was dry."
    assert examples[0]["target"] == "河床干了。"
    _system, prompt = ca.analysis_prompt(card, examples=examples)
    assert "Chapter one." not in prompt
    assert "段 0" not in prompt and "段 None" not in prompt


def test_task_usage_cap_blocks_analysis_before_model_call(isolated, monkeypatch):
    from folith import usage_caps
    job_id, card = _job_card("analysis-cap")
    state = core.load_job_state(job_id)
    state["llm_usage"] = usage.empty_usage()
    state["llm_usage"]["calls"] = 1
    core.save_job_state(job_id, state)
    usage_caps.set_caps(job_id, max_calls=1)
    calls = []

    def fake_call(*args, **kwargs):
        calls.append(1)
        return json.dumps({"recommendation": "split", "variants": []})

    monkeypatch.setattr(core, "call_llm", fake_call)
    config = SimpleNamespace(
        provider="OpenAI", api_key="synthetic-key", model="fake-model",
        connection_problem=lambda: "",
        translator_base_url=lambda: "http://127.0.0.1:9/v1")
    result = ca.analyze_concept_context(job_id, card, config)
    assert calls == []
    assert result["ok"] is False
    assert "上限" in result["error"]
    assert result["variants"] == []
    assert core.load_job_state(job_id)["llm_usage"]["calls"] == 1


def test_model_error_text_is_redacted_for_the_interface(isolated, monkeypatch):
    job_id, card = _job_card("analysis-redaction")
    secret = "fixture" + "-secret-" + "value-1234567890"
    home_path = "/" + "Users" + "/" + "fixtureuser" + "/private/key.txt"
    config = SimpleNamespace(
        provider="OpenAI", api_key=secret, model="fake-model",
        connection_problem=lambda: "",
        translator_base_url=lambda: "http://127.0.0.1:9/v1")

    def failing_call(*args, **kwargs):
        raise RuntimeError(f"provider rejected key {secret} at {home_path}")

    monkeypatch.setattr(core, "call_llm", failing_call)
    result = ca.analyze_concept_context(job_id, card, config)
    assert result["ok"] is False
    assert secret not in result["error"]
    assert home_path not in result["error"]
    assert "<redacted>" in result["error"]


def test_module_stays_within_the_reviewed_line_budget():
    from pathlib import Path
    lines = Path(ca.__file__).read_text(encoding="utf-8").splitlines()
    assert len(lines) <= 450


def test_task_usage_cap_limits_real_analysis_calls(isolated, monkeypatch):
    from folith import usage_caps
    job_id, card = _job_card("analysis-real-cap")
    usage_caps.set_caps(job_id, max_calls=1)
    calls = []

    def fake_call(*args, **kwargs):
        calls.append(1)
        return json.dumps({
            "recommendation": "unify", "preferred_target": "维奥莱特",
            "variants": [{"target": "维奥莱特", "context_cues": ["Violet"],
                          "rationale": "唯一译名"}],
        }, ensure_ascii=False)

    monkeypatch.setattr(core, "call_llm", fake_call)
    first = ca.analyze_concept_context(job_id, card, None)
    assert first["ok"] is True
    assert len(calls) == 1
    second = ca.analyze_concept_context(job_id, card, None)
    assert second["ok"] is False
    assert "用量上限" in second["error"]
    assert len(calls) == 1
    assert second["calls"] == 0


def test_corrupted_usage_cap_file_returns_error_without_model_call(
        isolated, monkeypatch):
    from folith import usage_caps
    job_id, card = _job_card("analysis-corrupt-cap")
    usage_caps.set_caps(job_id, max_calls=2)
    (core.job_dir(job_id) / usage_caps.COUNTER_FILE).write_text(
        "{broken", encoding="utf-8")
    calls = []
    monkeypatch.setattr(core, "call_llm",
                        lambda *a, **k: calls.append(1) or "{}")
    result = ca.analyze_concept_context(job_id, card, None)
    assert calls == []
    assert result["ok"] is False
    assert "用量上限记录已损坏" in result["error"]
    assert result["variants"] == []
