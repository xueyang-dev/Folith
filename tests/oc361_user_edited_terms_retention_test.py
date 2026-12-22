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
