"""Review receipts stay current, and span-level fixes become full targets."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from folith import models  # noqa: E402
from folith.translation_evidence import (  # noqa: E402
    TranslationEvidenceIndex,
    build_runtime_review_packet,
    reconcile_runtime_review_truth,
    register_runtime_review_event,
    review_translation_batch_with_evidence,
)

SOURCE = "The harbour office logged every tide table and every ferry."
TARGET = "海港办公室登记了每一份潮汐表和每一艘渡轮。"


def _term(source, target, status):
    return models.normalize_glossary_entry(
        {"source": source, "target": target, "preferred": target, "status": status})


def _state(with_frozen=True):
    locked = _term("harbour office", "港务处", "locked")
    candidate = _term("tide table", "潮汐表", "candidate")
    rejected = _term("ferry", "摆渡船", "rejected")
    state = {
        "paras": [SOURCE],
        "pairs": [{"source": SOURCE, "target": TARGET}],
        "glossary": [locked, candidate, rejected],
        "review_evidence": [],
    }
    if with_frozen:
        state["glossary_frozen"] = {"entries": [dict(locked)]}
    return state


def _review(state, findings):
    seen = []

    def call(provider, key, model, system, user, **kwargs):
        seen.append(system)
        return json.dumps({"findings": findings, "evidence_requests": []}, ensure_ascii=False)

    packet = build_runtime_review_packet(
        state, state["pairs"], [0], state["glossary"],
        review_context={"target_language": "简体中文"})
    result = review_translation_batch_with_evidence(
        [SOURCE], [state["pairs"][0]["target"]], "", "", "简体中文", "p", "k", "m",
        TranslationEvidenceIndex(state["paras"], state["pairs"], state["glossary"]),
        call_llm=call, segment_ids=[0], translation_core_packet=packet)
    return packet, result, seen[0]


def test_receipt_is_current_right_after_review_and_stales_when_frozen_terms_change():
    state = _state()
    _, (_, failed, trace), _ = _review(state, [])
    assert not failed
    register_runtime_review_event(state, trace, [], "event-1", [0])
    assert reconcile_runtime_review_truth(state)["events"] == 0

    changed = _term("harbour office", "港务局", "locked")
    state["glossary_frozen"] = {"entries": [changed]}
    assert reconcile_runtime_review_truth(state)["events"] == 1


def test_unconfirmed_terms_are_advice_and_do_not_enter_the_receipt_hash():
    packet, _, prompt = _review(_state(), [])
    assert packet["advisory_terms"] == [{"source": "tide table", "target": "潮汐表"}]
    assert "advisory_terms" in prompt and "潮汐表" in prompt
    assert "摆渡船" not in prompt
    without = _state()
    without["glossary"] = without["glossary"][:1]
    plain, _, plain_prompt = _review(without, [])
    assert plain["glossary"]["glossary_hash"] == packet["glossary"]["glossary_hash"]
    assert "advisory_terms" not in plain and "advisory_terms" not in plain_prompt


def test_job_without_frozen_terms_keeps_the_full_glossary():
    packet, _, _ = _review(_state(with_frozen=False), [])
    assert "advisory_terms" not in packet
    assert "tide table" in {entry["source"] for entry in packet["glossary"]["entries"]}


def _finding(**extra):
    return {"segment_id": 0, "severity": "actionable", "summary": "译名不一致",
            "explanation": "术语未采用确定译名", "recommendation": "改用确定译名", **extra}


def _suggested(target=TARGET, **extra):
    state = _state()
    state["pairs"][0]["target"] = target
    _, (findings, failed, _), _ = _review(state, [_finding(**extra)])
    assert not failed and len(findings) == 1
    return findings[0].get("suggested_target")


def test_span_replacement_becomes_the_complete_target():
    assert _suggested(target_span="海港办公室", replacement_text="港务处") == \
        "港务处登记了每一份潮汐表和每一艘渡轮。"


def test_ambiguous_missing_or_conflicting_replacements_are_not_applied():
    assert _suggested(target_span="每一", replacement_text="各") is None
    assert _suggested(target_span="不存在", replacement_text="各") is None
    assert _suggested(replacement_text="港务处") is None
    assert _suggested(target_span="海港办公室", replacement_text="港务处",
                      suggested_target="另一份完整译文。") is None


def test_blank_replacement_does_not_hide_a_complete_suggestion():
    assert _suggested(replacement_text="", suggested_target="完整译文。") == "完整译文。"
