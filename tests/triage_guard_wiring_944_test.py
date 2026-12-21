"""#944 G944-1/G944-2: guard wiring on the deterministic auto-resolution path.

Only the existing QA triage switch activates the wiring; with the switch off
the transaction returns exactly the old results and leaves state.json bytes
untouched.  No persisted field is added.
"""
from __future__ import annotations

import pytest

import core
from folith import finding_triage as ft
from folith import workbench_view
from folith.engine import triage_guard
from folith.engine import triage_resolution as tr
from folith.storage import job_repository as repo

SRC = "In 131 the war began."
TGT_WRONG = "In 132 the war began."
TGT_FIXED = "In 131 the war began."


@pytest.fixture(autouse=True)
def _clear_env(monkeypatch):
    monkeypatch.delenv(ft.ENV_SWITCH, raising=False)


@pytest.fixture
def job(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    repo.invalidate_cache()
    yield tmp_path
    repo.invalidate_cache()


def _state(job_id, *, enabled=True, extra=None, pair_extra=None):
    state = core.new_job_state("num.docx")
    pair = {"source": SRC, "target": TGT_WRONG, "initial_target": TGT_WRONG}
    pair.update(pair_extra or {})
    state["pairs"] = [pair]
    state["glossary"] = []
    state["target_lang"] = "简体中文"
    findings = [f for f in core.check_translation_batch(
        [SRC], [TGT_WRONG], [], "简体中文") if f.get("kind") == "number"]
    assert findings
    finding = dict(findings[0])
    finding["segment_index"] = 0
    finding["segment_id"] = 0
    state["findings"] = [finding]
    if extra:
        state["findings"].append(dict(extra))
    state["qa_triage_enabled"] = bool(enabled)
    core.save_job_state(job_id, state)
    return state, finding


def _reload(job_id):
    return core.load_job_state(job_id)


def _bytes(job_id):
    return core.job_state_path(job_id).read_bytes()


def _number_extra(token="999", finding_id="f-extra-number"):
    return {
        "finding_id": finding_id,
        "type": "check",
        "detector": "Deterministic QA",
        "severity": "actionable",
        "segment_index": 0,
        "segment_id": 0,
        "kind": "number",
        "group_type": "number",
        "group_token": token,
        "detected_text": token,
        "source_span": token,
        "target_span": "",
        "reason": f"数字「{token}」在译文中缺失",
        "summary": f"数字「{token}」在译文中缺失",
    }


def test_switch_off_returns_exactly_old_results_and_keeps_bytes(job):
    _state("off", enabled=False)
    loaded_before = _reload("off")
    key = tr.triage_key(loaded_before["findings"][0])
    before = _bytes("off")

    assert tr.stage_auto_resolution("off", key) == {
        "staged": False, "reason": "triage_disabled", "candidate_id": ""}
    assert tr.commit_auto_resolution("off", key) == {
        "committed": False, "step": "disabled", "reason": "triage_disabled"}
    assert tr.revert_auto_resolution("off", key) == {
        "reverted": False, "reason": "triage_disabled"}
    # A model actor is not treated differently on the off path: the switch-off
    # behaviour is byte-for-byte main's.
    assert tr.stage_auto_resolution("off", key, actor="model") == {
        "staged": False, "reason": "triage_disabled", "candidate_id": ""}
    assert _bytes("off") == before
    assert _reload("off") == loaded_before


def test_env_kill_switch_off_returns_old_results_and_keeps_bytes(job, monkeypatch):
    _state("envoff", enabled=True)
    key = tr.triage_key(_reload("envoff")["findings"][0])
    before = _bytes("envoff")
    monkeypatch.setenv(ft.ENV_SWITCH, "0")

    assert tr.stage_auto_resolution("envoff", key) == {
        "staged": False, "reason": "triage_disabled", "candidate_id": ""}
    assert tr.commit_auto_resolution("envoff", key) == {
        "committed": False, "step": "disabled", "reason": "triage_disabled"}
    assert tr.revert_auto_resolution("envoff", key) == {
        "reverted": False, "reason": "triage_disabled"}
    assert _bytes("envoff") == before


@pytest.mark.parametrize("actor", ["model", "llm:assistant", "agent:model"])
def test_model_actor_cannot_stage_or_commit_and_changes_nothing(job, actor):
    _state("model")
    key = tr.triage_key(_reload("model")["findings"][0])
    before = _bytes("model")

    stage = tr.stage_auto_resolution("model", key, actor=actor)
    assert stage["staged"] is False and stage["reason"] == "model_forbidden"
    assert stage["queue"] == "human" and stage["requires_human"] is True
    assert _bytes("model") == before
    state = _reload("model")
    assert (state.get("translation_candidates") or []) == []
    assert (state.get("finding_triage") or {}) == {}

    assert tr.stage_auto_resolution("model", key)["staged"] is True
    staged_bytes = _bytes("model")
    commit = tr.commit_auto_resolution("model", key, actor=actor)
    assert commit["committed"] is False
    assert commit["step"] == "model_forbidden"
    assert commit["queue"] == "human" and commit["manual_queue"] is True
    assert _bytes("model") == staged_bytes
    state = _reload("model")
    assert state["pairs"][0]["target"] == TGT_WRONG
    assert ft.validate_state(state) == []


def test_locked_entry_blocks_stage_and_commit_without_touching_text(job):
    _state("locked", pair_extra={"locked": True})
    key = tr.triage_key(_reload("locked")["findings"][0])
    before = _bytes("locked")

    blocked = tr.stage_auto_resolution("locked", key)
    assert blocked["staged"] is False
    assert blocked["reason"] == "protected:locked"
    assert "locked" in blocked["protection"]
    assert _bytes("locked") == before
    state = _reload("locked")
    assert state["pairs"][0]["target"] == TGT_WRONG
    assert (state.get("translation_candidates") or []) == []
    assert (state.get("finding_triage") or {}) == {}
    assert ft.validate_state(state) == []

    # Locking after a candidate was staged still refuses the adoption: text and
    # the pending candidate stay exactly as they were.
    _state("locked_late")
    key = tr.triage_key(_reload("locked_late")["findings"][0])
    assert tr.stage_auto_resolution("locked_late", key)["staged"] is True
    state = _reload("locked_late")
    state["pairs"][0]["locked"] = True
    core.save_job_state("locked_late", state)
    candidate_before = {
        c["candidate_id"]: (c["status"], c["candidate_target"])
        for c in state["translation_candidates"]
    }
    result = tr.commit_auto_resolution("locked_late", key)
    assert result["committed"] is False and result["step"] == "protection"
    assert result["queue"] == "human" and result["manual_queue"] is True
    after = _reload("locked_late")
    assert after["pairs"][0]["target"] == TGT_WRONG
    assert after["pairs"][0]["locked"] is True
    assert {
        c["candidate_id"]: (c["status"], c["candidate_target"])
        for c in after["translation_candidates"]
    } == candidate_before


def test_locked_glossary_and_entity_entries_stay_untouched(job):
    state, finding = _state("locked_terms")
    state["glossary"] = [{
        "source": "war", "target": "战争", "status": "locked",
        "preferred": "战争", "behavior": "translate", "scope": "book",
    }]
    state["entity_registry"] = [{
        "source_form": "war", "preferred_target": "战争",
        "status": "locked", "aliases": [], "observations": [],
    }]
    core.save_job_state("locked_terms", state)
    before = _bytes("locked_terms")
    key = tr.triage_key(_reload("locked_terms")["findings"][0])

    result = tr.stage_auto_resolution("locked_terms", key)
    assert result["staged"] is True
    state = _reload("locked_terms")
    assert state["glossary"][0]["status"] == "locked"
    assert state["glossary"][0]["target"] == "战争"
    assert state["entity_registry"][0]["status"] == "locked"
    assert state["entity_registry"][0]["preferred_target"] == "战争"
    assert _bytes("locked_terms") != before  # only the normal candidate/record write
    assert tr.commit_auto_resolution("locked_terms", key)["committed"] is True
    after = _reload("locked_terms")
    assert after["glossary"][0]["status"] == "locked"
    assert after["glossary"][0]["target"] == "战争"
    assert after["entity_registry"][0]["status"] == "locked"
    assert after["entity_registry"][0]["preferred_target"] == "战争"


def test_one_issue_is_auto_rewritten_at_most_once(job):
    _state("once")
    key = tr.triage_key(_reload("once")["findings"][0])
    first = tr.stage_auto_resolution("once", key)
    assert first["staged"] is True and first["committed"] is False
    assert first["queue"] == "human" and first["manual_queue"] is True
    assert first["finding_ids"] == [key]
    state = _reload("once")
    candidates = state["translation_candidates"]
    assert len(candidates) == 1
    assert candidates[0]["finding_ids"] == [key]

    after_first = _bytes("once")
    second = tr.stage_auto_resolution("once", key)
    assert second["staged"] is False
    assert second["reason"] == "already_rewritten"
    assert second["queue"] == "human" and second["manual_queue"] is True
    assert _bytes("once") == after_first
    assert len(_reload("once")["translation_candidates"]) == 1

    # Even after a committed repair the issue is not rewritten a second time.
    assert tr.commit_auto_resolution("once", key)["committed"] is True
    assert _reload("once")["pairs"][0]["target"] == TGT_FIXED
    after_commit = _bytes("once")
    third = tr.stage_auto_resolution("once", key)
    assert third["staged"] is False and third["reason"] == "already_rewritten"
    assert _bytes("once") == after_commit
    assert len(_reload("once")["translation_candidates"]) == 1
    assert ft.validate_state(_reload("once")) == []


def test_same_segment_same_baseline_aggregates_all_finding_ids(job):
    _state("agg", extra=_number_extra())
    state = _reload("agg")
    target_key = tr.triage_key(state["findings"][0])
    other_key = "f-extra-number"

    result = tr.stage_auto_resolution("agg", target_key)
    assert result["staged"] is True
    assert result["finding_ids"] == [target_key, other_key]
    assert result["queue"] == "human" and result["manual_queue"] is True

    state = _reload("agg")
    candidates = state["translation_candidates"]
    assert len(candidates) == 1
    assert candidates[0]["finding_ids"] == [target_key, other_key]
    assert ft.validate_state(state) == []

    # The sibling issue is linked to that one rewrite and cannot start another.
    before = _bytes("agg")
    sibling = tr.stage_auto_resolution("agg", other_key)
    assert sibling["staged"] is False
    assert sibling["reason"] == "already_rewritten"
    assert _bytes("agg") == before
    assert len(_reload("agg")["translation_candidates"]) == 1


def test_uncommitted_candidate_enters_manual_human_queue_then_commits(job):
    _state("queue")
    key = tr.triage_key(_reload("queue")["findings"][0])

    staged = tr.stage_auto_resolution("queue", key)
    assert staged["staged"] is True
    assert staged["committed"] is False
    assert staged["queue"] == "human"
    assert staged["manual_queue"] is True
    assert staged["requires_human"] is True
    assert staged["disposition"]["committed"] is False
    assert staged["disposition"]["queue"] == "human"
    state = _reload("queue")
    assert state["finding_triage"][key]["committed"] is False
    # No new persisted field is introduced: the existing triage/candidate shapes
    # are kept exactly.
    assert set(state["finding_triage"][key]) == {
        "actor_type", "auto_resolution", "candidate_id", "committed",
        "created_at", "disposition", "evidence", "finding_id",
        "input_fingerprint", "revoke_reason", "revoked_at", "snapshot",
    }
    assert set(state["translation_candidates"][0]) == {
        "adopted_revision", "adopted_truth_version", "author", "base_hash",
        "baseline", "baseline_truth_version", "candidate_id",
        "candidate_source", "candidate_target", "change_hash", "checks",
        "finding_ids", "generated_at", "instruction", "model", "note",
        "origin", "provider", "rationale", "resolved_at", "resolved_by",
        "segment_index", "segment_uid", "source", "status", "usage",
    }
    view = workbench_view.review_workbench_view(state)
    queue_keys = {item.get("triage_record_key")
                  for item in view["queue_items"]
                  if item.get("kind") == "finding"}
    assert key in queue_keys
    assert view["auto_handled_items"] == []

    committed = tr.commit_auto_resolution("queue", key)
    assert committed["committed"] is True
    assert committed["queue"] == "auto"
    assert committed["manual_queue"] is False
    assert committed["requires_human"] is False
    assert _reload("queue")["pairs"][0]["target"] == TGT_FIXED
    view = workbench_view.review_workbench_view(_reload("queue"))
    assert [item.get("triage_record_key")
            for item in view["auto_handled_items"]] == [key]
    assert key not in {item.get("triage_record_key")
                       for item in view["queue_items"]
                       if item.get("kind") == "finding"}


def test_failed_commit_routes_result_to_manual_queue(job):
    _state("fail")
    key = tr.triage_key(_reload("fail")["findings"][0])
    assert tr.stage_auto_resolution("fail", key)["staged"] is True
    state = _reload("fail")
    state["pairs"][0]["human_edited"] = True
    core.save_job_state("fail", state)

    failed = tr.commit_auto_resolution("fail", key)
    assert failed["committed"] is False and failed["step"] == "protection"
    assert failed["queue"] == "human"
    assert failed["manual_queue"] is True
    assert failed["requires_human"] is True
    assert failed["disposition"]["queue"] == "human"
    assert _reload("fail")["pairs"][0]["target"] == TGT_WRONG


def test_revert_candidate_routes_to_manual_queue_and_blocks_model_actor(job):
    _state("revert")
    key = tr.triage_key(_reload("revert")["findings"][0])
    assert tr.stage_auto_resolution("revert", key)["staged"] is True
    assert tr.commit_auto_resolution("revert", key)["committed"] is True

    blocked = tr.revert_auto_resolution("revert", key, actor="model")
    assert blocked["reverted"] is False
    assert blocked["reason"] == "model_forbidden"
    assert not _reload("revert")["finding_triage"][key].get("revoked_at")

    reverted = tr.revert_auto_resolution("revert", key)
    assert reverted["reverted"] is True
    assert reverted["committed"] is False
    assert reverted["queue"] == "human"
    assert reverted["manual_queue"] is True
    assert reverted["requires_human"] is True
    assert reverted["candidate_id"]
    assert ft.validate_state(_reload("revert")) == []


def test_guard_helpers_are_the_existing_guard_primitives():
    """The bridge calls book_bible_guard, not a parallel rule set."""
    assert triage_guard.enabled({"qa_triage_enabled": True}) is True
    assert triage_guard.enabled({}) is False
    assert triage_guard.actor_forbidden("qa_triage") is False
    assert triage_guard.actor_forbidden("model") is True
    routed = triage_guard.routed_fields(
        False, finding_ids=["f1"], segment_uid="s1", candidate_id="c1")
    assert routed["queue"] == "human"
    assert routed["manual_queue"] is True
    assert routed["finding_ids"] == ["f1"]
