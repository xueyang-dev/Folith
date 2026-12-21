"""OC-323 / #944: approval proposal producer from existing extraction results."""
from __future__ import annotations

import copy
import json

import pytest

import core
from folith import book_bible_approval_gate as gate
from folith import book_bible_proposal_producer as producer
from folith.application import operations
from folith.engine import glossary_ops
from folith.storage import job_repository as repo


@pytest.fixture()
def outputs(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    repo.invalidate_cache()
    yield tmp_path
    repo.invalidate_cache()


def _base_state(*, enabled=True):
    paras = [
        "林小姐来到港口。",
        "周衡称她为林小姐，林岚回头。",
        "潮汐记录在桌上。",
    ]
    state = core.new_job_state("proposal-book.docx")
    state.update({
        "p1_done": True,
        "p2_done": False,
        "source_cleanup_done": True,
        "segmentation": {"mode": "sentence", "locked": True},
        "profile_done": True,
        "understanding_done": True,
        "understanding_status": "success",
        "document_profile": {"sections": [{
            "section_id": "ch1", "start_segment": 0, "end_segment": 2,
            "chapter": 1,
        }]},
        "paras": paras,
        "pairs": [
            {"segment_uid": "u0", "source": paras[0], "target": ""},
            {"segment_uid": "u1", "source": paras[1], "target": ""},
            {"segment_uid": "u2", "source": paras[2], "target": ""},
        ],
        "section_digests": [{
            "unit_id": "s1", "status": "model",
            "key_entities": ["林岚", "周衡"],
            "key_terms": ["潮汐记录"],
        }],
        "glossary": [],
        "glossary_draft": [],
        "auto_term_entries": [
            {"source": "林小姐", "target": "阿岚", "preferred": "阿岚",
             "status": "candidate", "usage": "address",
             "speaker": "周衡", "addressee": "林岚",
             "scope": "chapter:1"},
        ],
        "entity_registry": [{
            "id": "ent-zhou", "source_form": "周衡",
            "preferred_target": "周衡", "entity_type": "person",
            "status": "observed", "provenance": "generated_continuity",
            "scope": "document", "aliases": [],
        }],
        "pipeline_config": {
            "book_bible_approval_enabled": bool(enabled),
        },
        "warnings": [],
    })
    return state


def test_feature_off_does_not_touch_candidates_state_or_operations(
        outputs, monkeypatch):
    job_id = "producer-off"
    state = _base_state(enabled=False)
    core.save_job_state(job_id, state)
    before = copy.deepcopy(state)
    serialized_before = json.dumps(state, sort_keys=True)
    bytes_before = core.job_state_path(job_id).read_bytes()
    calls = []

    def forbidden(name):
        def _raise(*args, **kwargs):
            calls.append(name)
            raise AssertionError(f"{name} must not be called when disabled")
        return _raise

    monkeypatch.setattr(producer, "_book_bible_candidates",
                        forbidden("candidates"))
    monkeypatch.setattr(producer, "_address_proposals",
                        forbidden("address_candidates"))
    monkeypatch.setattr(producer, "_collect_proposals",
                        forbidden("collect"))
    monkeypatch.setattr(operations, "submit_book_bible_approval",
                        forbidden("submit"))
    assert producer.enabled(state) is False
    assert producer.produce_if_enabled(job_id, state) is None
    result = producer.produce(job_id, state)
    assert result["changed"] is False and result["reason"] == "feature_disabled"
    assert calls == []
    assert state == before
    assert json.dumps(state, sort_keys=True) == serialized_before
    assert core.job_state_path(job_id).read_bytes() == bytes_before
    assert core.load_job_state(job_id).get("book_bible_approval") is None


def test_enabled_pipeline_generates_pending_proposals_and_gate_blocks(
        outputs, monkeypatch):
    job_id = "producer-enabled-pipeline"
    state = _base_state(enabled=True)
    core.save_job_state(job_id, state)
    from folith.engine import book_bible_ops

    freeze_calls = []

    def fake_prepare(*args, **kwargs):
        freeze_calls.append("prepare")
        raise AssertionError("auto freeze/prepare must not run before approval")

    monkeypatch.setattr(glossary_ops, "prepare_working_glossary", fake_prepare)
    monkeypatch.setattr(book_bible_ops, "accept_candidates",
                        lambda *a, **k: (_ for _ in ()).throw(
                            AssertionError("accept_candidates ran before approval")))

    def no_llm(*args, **kwargs):
        raise AssertionError("proposal production must not call a model")

    monkeypatch.setattr(core, "call_llm", no_llm)
    result = core.run_job_pipeline(
        job_id, "proposal-book.docx", None, provider="mock", api_key="x",
        model="m", target_lang="Chinese", auto_term=False,
        enable_report=False, translation_theory="", enable_understanding=False)
    assert result.status == "pending_chief_approval"
    assert result["status"] == "pending_chief_approval"
    assert freeze_calls == []
    runtime = core.load_runtime_state(job_id)
    assert runtime["status"] == "pending_chief_approval"
    loaded = core.load_job_state(job_id)
    assert loaded.get("glossary_frozen") is None
    assert loaded.get("p2_done") is False
    approval = loaded["book_bible_approval"]
    work_order = approval["work_order"]
    assert work_order["status"] == "pending_approval"
    assert work_order["version"] == 1
    assert loaded["pipeline_config"]["book_bible_approval_enabled"] is True
    assert 0 < len(work_order["proposal_ids"]) <= 300
    proposals = approval["proposals"]
    assert proposals
    by_source = {row["source"]: row for row in proposals if row["source"]}
    # Existing address candidate keeps supplied speaker/addressee; no invented
    # relation or time point.
    address = next(row for row in proposals if row["kind"] == "address_rule")
    assert address["source"] == "林小姐"
    assert address["target"] == "阿岚"
    assert address["speaker"] == "周衡" and address["addressee"] == "林岚"
    assert address["usage"] == "address"
    assert address["relation"] is None
    # Digest-only key term gets no invented translation and is marked pending.
    term = by_source["潮汐记录"]
    assert term["kind"] == "term" and term["target"] == ""
    assert term["inferred"] is True and term["needs_verification"] is True
    entity = by_source["周衡"]
    assert entity["kind"] == "entity"
    assert entity["inferred"] is True and entity["needs_verification"] is True
    valid_uids = {"u0", "u1", "u2"}
    for proposal in proposals:
        assert proposal["evidence"], proposal
        evidence = proposal["evidence"][0]
        assert evidence["segment_uid"] in valid_uids
        assert evidence["segment_uid"] and evidence["quote"]
        assert len(evidence["quote"]) <= 500
        assert proposal["inferred"] is True
        assert proposal["needs_verification"] is True

    gate_result = gate.evaluate_start_gate(loaded)
    assert gate_result.allowed is False
    assert gate_result.reason == gate.PENDING_REASON
    assert gate_result.status == "pending_chief_approval"

    # Re-entering/running again continues the same work order without creating
    # a new version, proposal or save.
    bytes_before = core.job_state_path(job_id).read_bytes()
    again = producer.produce_if_enabled(job_id, loaded)
    assert again is not None and again.status == "pending_chief_approval"
    assert core.job_state_path(job_id).read_bytes() == bytes_before
    reloaded = core.load_job_state(job_id)
    assert reloaded["book_bible_approval"]["work_order"]["version"] == 1
    assert reloaded["book_bible_approval"]["proposals"] == proposals


def test_repeated_production_is_idempotent(outputs, monkeypatch):
    job_id = "producer-idempotent"
    state = _base_state(enabled=True)
    core.save_job_state(job_id, state)
    first = producer.produce(job_id, state)
    assert first["changed"] is True and first["submitted"] is True
    loaded = core.load_job_state(job_id)
    before = core.job_state_path(job_id).read_bytes()
    submitted_calls = []
    monkeypatch.setattr(
        operations, "submit_book_bible_approval",
        lambda *a, **k: submitted_calls.append("submit") or {})
    second = producer.produce(job_id, loaded)
    assert second["changed"] is False and second["reason"] == "unchanged"
    assert submitted_calls == []
    assert core.job_state_path(job_id).read_bytes() == before
    assert core.load_job_state(job_id)["book_bible_approval"]["work_order"][
        "version"] == 1


def test_apply_pipeline_config_writes_toggle_only_when_explicitly_enabled():
    off_state = {"pipeline_config": {}}
    serialized = json.dumps(off_state, sort_keys=True)
    off_pipeline = {"target_lang": "Chinese"}
    producer.apply_pipeline_config(
        off_state, off_state["pipeline_config"], off_pipeline)
    assert "book_bible_approval_enabled" not in off_pipeline
    assert json.dumps(off_state, sort_keys=True) == serialized

    explicit_false = {
        "pipeline_config": {
            "book_bible_approval_enabled": False,
            "target_lang": "Chinese",
        },
    }
    serialized_false = json.dumps(explicit_false, sort_keys=True)
    false_pipeline = {"target_lang": "Chinese"}
    producer.apply_pipeline_config(
        explicit_false, explicit_false["pipeline_config"], false_pipeline)
    assert "book_bible_approval_enabled" not in false_pipeline
    assert json.dumps(explicit_false, sort_keys=True) == serialized_false

    explicit_true = {
        "pipeline_config": {"book_bible_approval_enabled": True},
    }
    true_pipeline = {}
    producer.apply_pipeline_config(
        explicit_true, explicit_true["pipeline_config"], true_pipeline)
    assert true_pipeline["book_bible_approval_enabled"] is True

    nested_true = {
        "pipeline_config": {"book_bible_approval": {"enabled": True}},
    }
    nested_pipeline = {}
    producer.apply_pipeline_config(
        nested_true, nested_true["pipeline_config"], nested_pipeline)
    assert nested_pipeline["book_bible_approval_enabled"] is True
    assert nested_pipeline["book_bible_approval"] == {"enabled": True}


def test_enabled_pipeline_uses_entries_from_the_extraction_stage(
        outputs, monkeypatch):
    job_id = "producer-after-extraction"
    state = _base_state(enabled=True)
    state["auto_term_entries"] = []
    from folith import models, terminology

    def fake_extract(paragraphs, target_lang, provider, api_key, model, **kwargs):
        entry = models.normalize_glossary_entry({
            "source": "林小姐", "target": "阿岚", "preferred": "阿岚",
            "status": "candidate", "scope": "chapter:1",
            "usage": "address", "speaker": "周衡", "addressee": "林岚",
        })
        return [entry], []

    monkeypatch.setattr(terminology, "extract_auto_terms_v2", fake_extract)
    core.save_job_state(job_id, state)
    result = core.run_job_pipeline(
        job_id, "proposal-book.docx", None, provider="mock", api_key="x",
        model="m", target_lang="Chinese", auto_term=True,
        enable_report=False, translation_theory="", enable_understanding=False)
    assert result.status == "pending_chief_approval"
    loaded = core.load_job_state(job_id)
    assert loaded["auto_term_entries"]
    proposals = loaded["book_bible_approval"]["proposals"]
    assert any(row["source"] == "林小姐" and row["target"] == "阿岚"
               and row["kind"] in {"term", "address_rule"}
               for row in proposals)
    assert loaded.get("glossary_frozen") is None
    assert loaded.get("glossary") == []


def test_produced_conflict_candidate_is_skipped_by_approval(outputs):
    job_id = "producer-lock-conflict"
    state = _base_state(enabled=True)
    state["paras"].insert(0, "林岚来了。")
    state["pairs"].insert(0, {"segment_uid": "u-lock",
                              "source": "林岚来了。", "target": ""})
    state["document_profile"]["sections"][0]["end_segment"] = 3
    # Human lock: 林岚 -> 阿岚. Existing extraction candidate: 林岚 -> 小岚.
    from folith import models
    locked = models.normalize_glossary_entry({
        "id": "locked-lin", "source": "林岚", "target": "阿岚",
        "preferred": "阿岚", "status": "locked", "scope": "document",
        "behavior": "translate",
    })
    state["glossary"] = [locked]
    state["glossary_draft"] = [locked]
    state["auto_term_entries"].append({
        "source": "林岚", "target": "小岚", "preferred": "小岚",
        "status": "candidate", "scope": "document",
    })
    core.save_job_state(job_id, state)
    produced = producer.produce(job_id, state)
    assert produced["changed"] is True
    proposal = next(row for row in core.load_job_state(job_id)[
        "book_bible_approval"]["proposals"] if row["source"] == "林岚")
    assert proposal["target"] == "小岚"

    approved = operations.approve_book_bible_approval(
        job_id, expected_version=produced["version"],
        proposal_hash=produced["proposal_hash"],
        source_signature=produced["source_signature"],
        actor="chief_editor", confirmed=True, source=operations.SOURCE_CLI)
    assert approved["changed"] is True and approved["start_allowed"] is True
    assert len(approved["conflicts"]) == 1
    conflict = approved["conflicts"][0]
    assert conflict["entry_type"] == "glossary"
    assert conflict["source"] == "林岚"
    assert conflict["existing_target"] == "阿岚"
    assert conflict["proposed_target"] == "小岚"
    loaded = core.load_job_state(job_id)
    entries = [row for row in loaded["glossary"] if row["source"] == "林岚"]
    assert entries and all(row["preferred"] == "阿岚" for row in entries)
    assert any(row["status"] == "locked" and row["preferred"] == "阿岚"
               for row in entries)


def test_producer_limits_2000_proposals_300_order_and_500_quote(
        outputs, monkeypatch):
    job_id = "producer-limits"
    sources = [f"词{index:04d}" for index in range(2005)]
    paragraph = ("背景说明。" * 100) + " ".join(sources)
    state = _base_state(enabled=True)
    state["paras"] = [paragraph]
    state["pairs"] = [{"segment_uid": "u-limit", "source": paragraph,
                       "target": ""}]
    state["section_digests"] = []
    state["auto_term_entries"] = []
    state["entity_registry"] = []
    state["glossary"] = []
    state["glossary_draft"] = []
    monkeypatch.setattr(producer, "_book_bible_candidates", lambda _s: [
        {"source": source, "kind": "term", "proposed_target": f"译{index:04d}",
         "aliases": [], "entity_type": "", "scope": "document",
         "segments": [0], "origins": ["glossary_candidate"], "note": ""}
        for index, source in enumerate(sources)
    ])
    core.save_job_state(job_id, state)
    result = producer.produce(job_id, state)
    assert result["changed"] is True
    loaded = core.load_job_state(job_id)
    approval = loaded["book_bible_approval"]
    assert len(approval["proposals"]) == 2000
    assert len(approval["work_order"]["proposal_ids"]) == 300
    assert len(approval["proposals"][0]["evidence"][0]["quote"]) <= 500
    assert any(len(row["evidence"][0]["quote"]) == 500
               for row in approval["proposals"])
    warnings = " ".join(loaded.get("warnings") or [])
    assert "proposals truncated to 2000" in warnings
    assert "proposal_ids truncated" in warnings
    bound = set(approval["work_order"]["proposal_ids"])
    statuses = {row["proposal_id"]: row["status"]
                for row in approval["proposals"]}
    assert all(statuses[pid] == "pending_approval" for pid in bound)
    assert any(status == "proposed" for pid, status in statuses.items()
               if pid not in bound)
    assert result["warnings"]
