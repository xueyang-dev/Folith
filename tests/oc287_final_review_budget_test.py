"""OC-287: budgeted whole-book final review and uncovered reporting (#676)."""
from __future__ import annotations

import json

import pytest

import core
from folith import book_consistency, usage
from folith.storage import job_repository as repo

TARGET_LANG = "简体中文"
REVIEWER = {"provider": "p", "api_key": "k", "model": "m", "base_url": None}


@pytest.fixture()
def outputs(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    repo.invalidate_cache()
    yield tmp_path
    repo.invalidate_cache()


def _risk_state(count: int) -> dict:
    state = core.new_job_state("final-review-budget.docx")
    sources = [f"Source sentence number {index} is here." for index in range(count)]
    pairs = [{"source": source, "target": f"译文 {index}。"}
             for index, source in enumerate(sources)]
    findings = [{
        "type": "entity_conflict", "severity": "actionable",
        "segment_id": index, "segment_index": index,
        "source": f"Entity {index}", "reason": "实体漂移",
    } for index in range(count)]
    state.update({
        "paras": sources, "pairs": pairs, "findings": findings,
        "p2_done": True, "target_lang": TARGET_LANG,
    })
    return state


def _reviewer(calls: list[int]):
    def call(*args, **kwargs):
        calls.append(1)
        return json.dumps({"findings": [], "evidence_requests": []})

    return call


def _uncovered(record: dict) -> list[int]:
    covered = set(record["reviewed_segment_ids"]) | set(record["failed_segment_ids"])
    return [item for item in record["segment_ids"] if item not in covered]


def test_risk_segments_beyond_default_budget_are_listed_uncovered(outputs, monkeypatch):
    state = _risk_state(12)
    core.save_job_state("oc287-default", state)
    calls: list[int] = []
    monkeypatch.setattr(core, "call_llm", _reviewer(calls))

    reviewed = core._run_targeted_final_review(
        "oc287-default", state, REVIEWER, TARGET_LANG, "", enable_review=True)
    record = reviewed["targeted_final_review"]
    assert record["status"] == "completed"
    # Every risk segment stays in the existing segment_ids list; reviewed/failed
    # are the covered outcomes and the rest are explicit uncovered entries.
    assert record["segment_ids"] == list(range(12))
    assert sorted(record["reviewed_segment_ids"]) == list(range(8))
    assert record["failed_segment_ids"] == []
    assert _uncovered(record) == list(range(8, 12))
    assert book_consistency.uncovered_segment_ids(record) == list(range(8, 12))
    assert record["reason"].startswith("budget_exhausted:")
    assert "segment_budget" in record["reason"]
    assert calls, "the eight selected risk segments should use the existing review path"
    assert any("未覆盖" in message for message in reviewed["warnings"])
    persisted = core.load_job_state("oc287-default")["targeted_final_review"]
    assert persisted == record


def test_zero_segment_budget_skips_review_and_lists_all_risks_uncovered(outputs, monkeypatch):
    state = _risk_state(12)
    state["targeted_final_review_budget"] = 0
    core.save_job_state("oc287-zero", state)

    def boom(*args, **kwargs):
        raise AssertionError("zero budget must not call the review model")

    monkeypatch.setattr(core, "call_llm", boom)
    reviewed = core._run_targeted_final_review(
        "oc287-zero", state, REVIEWER, TARGET_LANG, "", enable_review=True)
    record = reviewed["targeted_final_review"]
    assert record["status"] == "skipped"
    assert record["reason"].startswith("budget_exhausted:")
    assert "segment_budget" in record["reason"]
    assert record["segment_ids"] == list(range(12))
    assert record["reviewed_segment_ids"] == []
    assert record["failed_segment_ids"] == []
    assert _uncovered(record) == list(range(12))
    assert any("未覆盖" in message for message in reviewed["warnings"])


def test_token_budget_limits_reviewed_segments_and_marks_rest_uncovered(outputs, monkeypatch):
    state = _risk_state(12)
    token_cap = book_consistency.estimate_targeted_review_tokens(state, [0, 1])
    monkeypatch.setenv(book_consistency.TOKEN_BUDGET_ENV, str(token_cap))
    assert core._targeted_final_review_ids(state) == [0, 1]
    core.save_job_state("oc287-token", state)
    calls: list[int] = []
    monkeypatch.setattr(core, "call_llm", _reviewer(calls))

    reviewed = core._run_targeted_final_review(
        "oc287-token", state, REVIEWER, TARGET_LANG, "", enable_review=True)
    record = reviewed["targeted_final_review"]
    assert record["status"] == "completed"
    assert record["segment_ids"] == list(range(12))
    assert sorted(record["reviewed_segment_ids"]) == [0, 1]
    assert record["failed_segment_ids"] == []
    assert _uncovered(record) == list(range(2, 12))
    assert record["reason"].startswith("budget_exhausted:")
    assert "token_budget" in record["reason"]
    assert calls, "selected segments should still be reviewed through the existing path"
    assert any("token" in message and "未覆盖" in message
               for message in reviewed["warnings"])


def test_token_budget_zero_and_upper_cap_are_explicit(outputs, monkeypatch):
    state = _risk_state(12)
    monkeypatch.setenv(book_consistency.TOKEN_BUDGET_ENV, "0")
    assert core._targeted_final_review_ids(state) == []
    core.save_job_state("oc287-token-zero", state)

    def boom(*args, **kwargs):
        raise AssertionError("exhausted token budget must not call the review model")

    monkeypatch.setattr(core, "call_llm", boom)
    reviewed = core._run_targeted_final_review(
        "oc287-token-zero", state, REVIEWER, TARGET_LANG, "", enable_review=True)
    record = reviewed["targeted_final_review"]
    assert record["status"] == "skipped"
    assert "token_budget" in record["reason"]
    assert record["segment_ids"] == list(range(12))
    assert _uncovered(record) == list(range(12))

    monkeypatch.setenv(book_consistency.TOKEN_BUDGET_ENV, str(10 ** 9))
    cap, warnings = book_consistency.targeted_final_review_token_budget(state)
    assert cap == book_consistency.MAX_TOKEN_BUDGET
    assert warnings and "超过上限" in warnings[0]


def test_no_cross_book_risk_still_skipped_without_model_or_budget_calls(outputs, monkeypatch):
    state = core.new_job_state("no-risk.docx")
    state.update({
        "paras": ["One.", "Two."],
        "pairs": [{"source": "One.", "target": "一。"},
                  {"source": "Two.", "target": "二。"}],
        "findings": [{"type": "review", "severity": "actionable",
                      "segment_id": 1, "reason": "普通审校问题"}],
        "p2_done": True, "target_lang": TARGET_LANG,
    })
    # Even an exhausted configured budget must not turn a no-risk task into a
    # budget/uncovered record: no cross-book risk stays skipped.
    monkeypatch.setenv(book_consistency.TOKEN_BUDGET_ENV, "0")
    core.save_job_state("oc287-no-risk", state)

    def boom(*args, **kwargs):
        raise AssertionError("no-risk final review must not call the model")

    monkeypatch.setattr(core, "call_llm", boom)
    assert core._targeted_final_review_ids(state) == []
    reviewed = core._run_targeted_final_review(
        "oc287-no-risk", state, REVIEWER, TARGET_LANG, "", enable_review=True)
    assert reviewed["targeted_final_review"] == {
        "status": "skipped", "reason": "no_cross_book_risk",
        "segment_ids": [], "reviewed_segment_ids": [],
        "failed_segment_ids": [],
    }


def test_usage_ledger_merges_review_usage_without_losing_existing_entries(outputs, monkeypatch):
    state = _risk_state(4)
    ledger = state["llm_usage"]
    usage.record_call(
        ledger, role="translation", provider="p", model="m",
        system_prompt="sys", user_prompt="user", completion="译文",
        usage={"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120})
    baseline_translation = ledger["by_role"]["translation"]["total_tokens"]
    baseline_total = ledger["total_tokens"]
    core.save_job_state("oc287-usage", state)
    calls: list[int] = []
    monkeypatch.setattr(core, "call_llm", _reviewer(calls))

    reviewed = core._run_targeted_final_review(
        "oc287-usage", state, REVIEWER, TARGET_LANG, "", enable_review=True)
    merged = reviewed["llm_usage"]
    assert merged["by_role"]["translation"]["total_tokens"] == baseline_translation
    assert merged["total_tokens"] > baseline_total
    review_slot = merged["by_role"]["targeted_final_review"]
    assert review_slot["calls"] >= 1
    assert review_slot["total_tokens"] > 0
    persisted = core.load_job_state("oc287-usage")["llm_usage"]
    assert persisted["by_role"]["targeted_final_review"]["calls"] == review_slot["calls"]
    assert persisted["by_role"]["translation"]["total_tokens"] == baseline_translation


def test_full_review_includes_all_consistency_risks_but_respects_explicit_limits(monkeypatch):
    monkeypatch.delenv(book_consistency.BUDGET_ENV, raising=False)
    monkeypatch.delenv(book_consistency.TOKEN_BUDGET_ENV, raising=False)
    state = dict(_risk_state(40), review_mode="always")
    assert book_consistency.targeted_final_review_ids(state) == list(range(40))
    state["targeted_final_review_budget"] = 3
    assert book_consistency.targeted_final_review_ids(state) == [0, 1, 2]
