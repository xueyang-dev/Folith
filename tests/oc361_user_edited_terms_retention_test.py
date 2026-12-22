"""OC-361 / #676: human-edited terms survive locked-entity filtering."""
from __future__ import annotations

from pathlib import Path

import pytest

import core
from folith.engine import glossary_ops
from folith.entity_registry import EntityRegistry

TARGET_LANG = "简体中文"


@pytest.fixture
def work_env(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    from folith import terminology
    from folith.storage import job_repository as repository
    from folith.storage import state_journal

    repository.invalidate_cache()
    state_journal.reset_dir_cache()
    terminology.reset_compiled_glossary_cache()
    terminology.reset_segment_matcher_cache()
    terminology.reset_term_pattern_cache()
    try:
        yield tmp_path
    finally:
        repository.invalidate_cache()
        state_journal.reset_dir_cache()
        terminology.reset_compiled_glossary_cache()
        terminology.reset_segment_matcher_cache()
        terminology.reset_term_pattern_cache()


def _locked_mara() -> list[dict]:
    registry = EntityRegistry()
    record = registry.lock("Mara Kestrel", "玛拉·凯斯特雷尔",
                           entity_type="person")
    record["aliases"] = ["Mara", "Kestrel"]
    return registry.to_list()


def _base_state(entry: dict, *, with_entity: bool = True) -> dict:
    state = core.new_job_state("oc361.docx")
    state.update({
        "paras": ["Mara Kestrel arrived."] * 4,
        "pairs": [],
        "p1_done": True,
        "p2_done": False,
        "target_lang": TARGET_LANG,
        "entity_registry": _locked_mara() if with_entity else [],
        "glossary": core.normalize_glossary([entry]),
    })
    return state


def _auto_entry(entry_id="auto-mara", origin="auto_frozen",
                status="locked", target="自动译名"):
    return {
        "id": entry_id, "source": "Mara Kestrel", "target": target,
        "preferred": target, "proposed_target": target,
        "behavior": "translate", "status": status, "origin": origin,
        "scope": "document",
    }


def test_auto_frozen_user_edited_conflicting_entry_kept_in_persisted_glossary(
        work_env):
    job_id = "oc361-auto-edited"
    state = _base_state(_auto_entry())
    core.save_job_state(job_id, state)
    updated, ok, message = core.update_glossary_entry(
        job_id, "auto-mara", preferred="用户改译名")
    assert ok, message
    assert updated["glossary"][0]["origin"] == "auto_frozen"
    working = glossary_ops.prepare_working_glossary(
        job_id, updated, [], strict_terminology_governance=False)
    persisted = {entry["id"]: entry for entry in updated["glossary"]}
    assert persisted["auto-mara"]["preferred"] == "用户改译名"
    assert persisted["auto-mara"]["origin"] == "auto_frozen"
    assert "auto-mara" not in {entry.get("id") for entry in working}


def test_provisional_user_edited_conflicting_entry_kept_in_persisted_glossary(
        work_env):
    job_id = "oc361-provisional-edited"
    state = _base_state(_auto_entry(
        entry_id="prov-mara", origin="", status="provisional",
        target="旧译名"))
    core.save_job_state(job_id, state)
    updated, ok, message = core.update_glossary_entry(
        job_id, "prov-mara", preferred="用户改译名")
    assert ok, message
    working = glossary_ops.prepare_working_glossary(
        job_id, updated, [], strict_terminology_governance=False)
    persisted = {entry["id"]: entry for entry in updated["glossary"]}
    assert persisted["prov-mara"]["preferred"] == "用户改译名"
    assert persisted["prov-mara"]["status"] == "provisional"
    assert "prov-mara" not in {entry.get("id") for entry in working}


def test_auto_freeze_direct_call_filtering_preserves_human_edited_entry(
        work_env):
    job_id = "oc361-direct-filter"
    state = _base_state(_auto_entry(
        entry_id="auto-mara", origin="auto_frozen", status="locked",
        target="用户改译名"))
    state["human_actions"] = [{
        "action": "glossary_entry_updated",
        "finding_id": "glossary:auto-mara",
        "actor": "user", "actor_type": "human",
    }]
    visible = glossary_ops.auto_freeze_core_glossary(
        job_id, state, state["glossary"], state["paras"],
        strict_terminology_governance=False)
    assert visible == []
    persisted = {entry["id"]: entry for entry in state["glossary"]}
    assert persisted["auto-mara"]["preferred"] == "用户改译名"


def test_unchanged_auto_entry_is_still_filtered_by_locked_entity(work_env):
    job_id = "oc361-auto-unedited"
    state = _base_state(_auto_entry(entry_id="auto-mara",
                                    origin="auto_frozen", status="locked"))
    working = glossary_ops.prepare_working_glossary(
        job_id, state, [], strict_terminology_governance=False)
    assert "auto-mara" not in {entry.get("id") for entry in working}
    assert "auto-mara" not in {
        entry.get("id") for entry in state.get("glossary") or []}


@pytest.mark.parametrize("action", [
    {"action": "glossary_entry_updated", "finding_id": "glossary:auto-mara",
     "actor": "system", "actor_type": "human"},
    {"action": "glossary_entry_updated", "finding_id": "glossary:auto-mara",
     "actor": "model", "actor_type": "model"},
    {"action": "glossary_status_updated", "finding_id": "glossary:auto-mara",
     "actor": "auto", "actor_type": "human"},
])
def test_automatic_records_do_not_keep_generated_conflict_entry(
        work_env, action):
    job_id = "oc361-auto-record"
    state = _base_state(_auto_entry(entry_id="auto-mara",
                                    origin="auto_frozen", status="locked"))
    state["human_actions"] = [dict(action)]
    glossary_ops.prepare_working_glossary(
        job_id, state, [], strict_terminology_governance=False)
    assert "auto-mara" not in {
        entry.get("id") for entry in state.get("glossary") or []}


def test_user_edited_provisional_entry_is_not_relabelled_auto_frozen(
        work_env):
    job_id = "oc361-origin-preserve"
    state = _base_state(_auto_entry(
        entry_id="prov-mara", origin="model_extraction",
        status="provisional", target="用户改译名"),
        with_entity=False)
    state["human_actions"] = [{
        "action": "glossary_entry_updated",
        "finding_id": "glossary:prov-mara",
        "actor": "user", "actor_type": "human",
    }]
    glossary_ops.auto_freeze_core_glossary(
        job_id, state, state["glossary"], state["paras"],
        strict_terminology_governance=False)
    entry = next(item for item in state["glossary"]
                 if item["id"] == "prov-mara")
    assert entry["status"] == "locked"
    assert entry["origin"] == "model_extraction"
    assert entry["origin"] != "auto_frozen"


def test_unedited_provisional_entry_still_gets_auto_frozen_origin(work_env):
    job_id = "oc361-origin-control"
    state = _base_state(_auto_entry(
        entry_id="prov-mara", origin="model_extraction",
        status="provisional", target="伊盖蒂"),
        with_entity=False)
    state["paras"] = ["Mara Kestrel arrived."] * 4
    glossary_ops.auto_freeze_core_glossary(
        job_id, state, state["glossary"], state["paras"],
        strict_terminology_governance=False)
    entry = next(item for item in state["glossary"]
                 if item["id"] == "prov-mara")
    assert entry["status"] == "locked"
    assert entry["origin"] == "auto_frozen"


def _prepare_three_rounds(job_id: str):
    outcomes = []
    for _ in range(3):
        state = core.load_job_state(job_id)
        working = glossary_ops.prepare_working_glossary(
            job_id, state, [], strict_terminology_governance=False)
        core.save_job_state(job_id, state)
        outcomes.append((core.load_job_state(job_id), working))
    return outcomes


def _auto_term_source(entry_id="auto-mara", target="自动译名"):
    return {
        "id": entry_id, "source": "Mara Kestrel", "target": target,
        "preferred": target, "proposed_target": target,
        "behavior": "translate", "status": "provisional",
        "origin": "model_extraction", "scope": "document",
    }


def _panel_state(entry=None):
    state = core.new_job_state("oc361b.docx")
    state.update({
        "p1_done": True, "p2_done": False, "quality_mode": True,
        "stage": "TERMS_PREPARED", "target_lang": TARGET_LANG,
        "paras": ["Mara Kestrel arrived."] * 4, "pairs": [],
        "glossary": core.normalize_glossary([
            entry or _auto_entry(entry_id="auto-mara",
                                 origin="auto_frozen", status="locked",
                                 target="自动译名"),
        ]),
    })
    return state


def test_edit_then_delete_does_not_resurrect_from_auto_term_entries(work_env):
    job_id = "oc361b-delete"
    state = _base_state(_auto_entry())
    state["auto_term_entries"] = [_auto_term_source()]
    core.save_job_state(job_id, state)
    _state, ok, message = core.update_glossary_entry(
        job_id, "auto-mara", preferred="用户改名")
    assert ok, message
    _state, ok, message = core.delete_glossary_entry(job_id, "auto-mara")
    assert ok, message
    for saved, working in _prepare_three_rounds(job_id):
        assert "auto-mara" not in {
            entry.get("id") for entry in saved.get("glossary") or []}
        assert "auto-mara" not in {
            entry.get("id") for entry in working or []}


def test_panel_save_draft_records_changes_and_survives_locked_entity(work_env):
    from folith.application import workspace

    job_id = "oc361b-panel-draft"
    core.save_job_state(job_id, _panel_state())
    rows = workspace.glossary_view(job_id)["rows"]
    row = next(item for item in rows if item["id"] == "auto-mara")
    row["preferred"] = "面板保存译名"
    workspace.save_glossary_draft(job_id, rows)
    state = core.load_job_state(job_id)
    actions = [item for item in state.get("human_actions") or []
               if item.get("finding_id") == "glossary:auto-mara"
               and item.get("action") == "glossary_entry_updated"]
    assert len(actions) == 1
    assert actions[0]["actor"] == "user"
    assert actions[0]["actor_type"] == "human"
    workspace.save_glossary_draft(job_id, rows)
    state = core.load_job_state(job_id)
    assert len([item for item in state.get("human_actions") or []
                if item.get("finding_id") == "glossary:auto-mara"
                and item.get("action") == "glossary_entry_updated"]) == 1

    added_rows = workspace.glossary_view(job_id)["rows"] + [{
        "id": "", "source": "Blue Harbor", "preferred": "蓝港",
        "status": "provisional", "domain": "", "note": "",
    }]
    workspace.save_glossary_draft(job_id, added_rows)
    workspace.save_glossary_draft(job_id, added_rows)
    state = core.load_job_state(job_id)
    added = [item for item in state.get("human_actions") or []
             if item.get("action") == "glossary_entry_added"]
    assert len(added) == 1
    assert added[0]["finding_id"].startswith("glossary:")

    state = core.load_job_state(job_id)
    state["entity_registry"] = _locked_mara()
    core.save_job_state(job_id, state)
    for saved, working in _prepare_three_rounds(job_id):
        by_id = {entry["id"]: entry for entry in saved["glossary"]}
        assert by_id["auto-mara"]["preferred"] == "面板保存译名"
        assert "auto-mara" not in {entry.get("id") for entry in working}
    counts = [sum(1 for item in saved.get("human_actions") or []
                  if item.get("action") == "glossary_entry_updated")
              for saved, _ in _prepare_three_rounds(job_id)]
    assert counts == [1, 1, 1]


def test_panel_freeze_records_change_and_survives_locked_entity(work_env):
    from folith.application import workspace

    job_id = "oc361b-panel-freeze"
    core.save_job_state(job_id, _panel_state())
    rows = workspace.glossary_view(job_id)["rows"]
    row = next(item for item in rows if item["id"] == "auto-mara")
    row["preferred"] = "面板冻结译名"
    workspace.freeze_glossary(job_id, rows)
    state = core.load_job_state(job_id)
    actions = [item for item in state.get("human_actions") or []
               if item.get("finding_id") == "glossary:auto-mara"
               and item.get("action") == "glossary_entry_updated"]
    assert len(actions) == 1
    workspace.freeze_glossary(job_id, rows)
    state = core.load_job_state(job_id)
    assert len([item for item in state.get("human_actions") or []
                if item.get("finding_id") == "glossary:auto-mara"
                and item.get("action") == "glossary_entry_updated"]) == 1

    state["entity_registry"] = _locked_mara()
    core.save_job_state(job_id, state)
    for saved, working in _prepare_three_rounds(job_id):
        by_id = {entry["id"]: entry for entry in saved["glossary"]}
        assert by_id["auto-mara"]["preferred"] == "面板冻结译名"
        assert "auto-mara" not in {entry.get("id") for entry in working}


@pytest.mark.parametrize("auto_source", ["auto_term_entries", "auto_version"])
def test_legacy_panel_edit_without_actions_is_kept_but_not_confirmed(
        work_env, auto_source):
    from folith import book_bible

    job_id = f"oc361b-legacy-{auto_source}"
    state = _base_state(_auto_entry(
        entry_id="auto-mara", origin="auto_frozen", status="locked",
        target="手工译名"))
    source = _auto_term_source(target="自动译名")
    if auto_source == "auto_term_entries":
        state["auto_term_entries"] = [source]
    else:
        state["glossary_versions"] = [{
            "version": 1, "frozen_by": "auto",
            "entries": core.normalize_glossary([source]),
        }]
    core.save_job_state(job_id, state)
    for saved, working in _prepare_three_rounds(job_id):
        by_id = {entry["id"]: entry for entry in saved["glossary"]}
        assert by_id["auto-mara"]["preferred"] == "手工译名"
        assert "auto-mara" not in {entry.get("id") for entry in working}
        assert not [item for item in saved.get("human_actions") or []
                    if str(item.get("finding_id") or "").startswith("glossary:")]
        display_state = dict(saved)
        display_state["entity_registry"] = []
        bible = book_bible.build_book_bible(display_state)
        entry = next(item for item in bible["entries"]
                     if item.get("id") == "auto-mara")
        assert entry["confirmed"] is False
        assert entry["status"] == "auto_locked"


@pytest.mark.parametrize("auto_source", ["same", "missing"])
def test_legacy_unchanged_or_unknown_auto_entry_is_still_filtered(
        work_env, auto_source):
    job_id = f"oc361b-legacy-control-{auto_source}"
    state = _base_state(_auto_entry(
        entry_id="auto-mara", origin="auto_frozen", status="locked",
        target="自动译名"))
    if auto_source == "same":
        state["auto_term_entries"] = [_auto_term_source(target="自动译名")]
    core.save_job_state(job_id, state)
    state = core.load_job_state(job_id)
    working = glossary_ops.prepare_working_glossary(
        job_id, state, [], strict_terminology_governance=False)
    assert "auto-mara" not in {entry.get("id") for entry in working}
    assert "auto-mara" not in {
        entry.get("id") for entry in state.get("glossary") or []}


def test_auto_freeze_does_not_write_human_action_records(work_env):
    job_id = "oc361b-auto-no-record"
    state = _base_state(_auto_entry(
        entry_id="prov-mara", origin="model_extraction",
        status="provisional", target="用户译名"),
        with_entity=False)
    state["human_actions"] = []
    glossary_ops.auto_freeze_core_glossary(
        job_id, state, state["glossary"], state["paras"],
        strict_terminology_governance=False)
    entry = next(item for item in state["glossary"]
                 if item["id"] == "prov-mara")
    assert entry["status"] == "locked"
    assert entry["origin"] == "auto_frozen"
    assert state.get("human_actions") == []


def test_review_knowledge_candidate_does_not_duplicate_glossary_record(work_env):
    from folith import knowledge

    job_id = "oc361b-knowledge"
    state = core.new_job_state("knowledge.docx")
    state.update({
        "p1_done": True, "p2_done": True, "paras": ["The continuity matters."],
        "pairs": [{"source": "The continuity matters.",
                   "target": "连续性很重要。", "reviewed": True}],
        "glossary": [], "delivery_status": "draft",
        "knowledge_candidates": [{
            "source": "continuity", "observed_target": "连续性",
            "first_observed_segment": 0, "occurrences": [0],
            "observed_segments": [0], "status": "emergent_candidate",
            "origin": "translation_observation", "kind": "term",
            "confidence": 0.5,
        }],
    })
    core.save_job_state(job_id, state)
    candidate_id = knowledge.candidate_id(state["knowledge_candidates"][0])
    promoted, ok, message = core.review_knowledge_candidate(
        job_id, candidate_id, "project_term")
    assert ok, message
    actions = promoted.get("human_actions") or []
    assert [item["action"] for item in actions
            if item.get("action") in ("knowledge_project_term",
                                      "glossary_entry_updated",
                                      "glossary_entry_added")] == [
        "knowledge_project_term"]
