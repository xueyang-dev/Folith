"""Equivalence and reuse tests for incremental single-segment delivery QA (#821)."""
from __future__ import annotations

import copy
import json
import random
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import core  # noqa: E402
from folith import incremental_delivery as inc  # noqa: E402
from folith import delivery  # noqa: E402


def _state(count=120, *, registry=None):
    state = core.new_job_state("incremental.docx")
    paras = [f"Source paragraph {index} about the river and the town." for index in range(count)]
    pairs = [
        {"source": source, "target": f"第 {index} 段译文，河流与小镇。"}
        for index, source in enumerate(paras)
    ]
    state.update(
        p1_done=True, p2_done=True, target_lang="简体中文",
        paras=paras, pairs=pairs, glossary=[], report_enabled=False,
        delivery_status="draft",
    )
    if registry is not None:
        state["entity_registry"] = registry
    return state


def _full(state):
    return core.validate_delivery_translation_state(copy.deepcopy(state))


def _assert_equivalent(state):
    incremental = inc.validate_delivery_translation_state_incremental(state, [])
    full = core.validate_delivery_translation_state(copy.deepcopy(state))
    assert incremental == full
    return incremental


def test_incremental_report_equals_full_after_random_single_segment_edits():
    rng = random.Random(821)
    state = _state(120)
    _assert_equivalent(state)  # populate the cache via the full fallback

    replacements = [
        lambda index: f"第 {index} 段人工改译。",
        lambda index: '["transport wrapper"]',
        lambda index: "短",
        lambda index: "",
        lambda index: f"第 {index} 段人工改译，河流依旧。",
    ]
    for _ in range(20):
        index = rng.randrange(len(state["pairs"]))
        state["pairs"][index]["target"] = rng.choice(replacements)(index)
        _assert_equivalent(state)


def test_incremental_reuses_unchanged_segments_and_noop_is_a_cache_hit():
    state = _state(80)
    inc.validate_delivery_translation_state_incremental(state, [0])
    assert inc.last_run_stats()["full_fallback"] is True

    state["pairs"][7]["target"] = "第 7 段人工改译。"
    report = inc.validate_delivery_translation_state_incremental(state, [7])
    stats = inc.last_run_stats()
    assert stats["full_fallback"] is False
    assert stats["segments_revalidated"] == 1
    assert stats["segments_reused"] == len(state["pairs"]) - 1
    assert report == core.validate_delivery_translation_state(copy.deepcopy(state))

    unchanged = inc.validate_delivery_translation_state_incremental(state, [])
    stats = inc.last_run_stats()
    assert stats["segments_revalidated"] == 0
    assert stats["segments_reused"] == len(state["pairs"])
    assert unchanged == core.validate_delivery_translation_state(copy.deepcopy(state))


def test_incremental_resolves_cross_segment_entity_finding():
    registry = [{
        "source_form": "Alice",
        "preferred_target": "爱丽丝",
        "aliases": [],
        "observations": [
            {"target": "爱丽丝", "segment_id": 1},
            {"target": "艾丽丝", "segment_id": 5},
        ],
        "occurrences": [1, 5],
        "first_seen_segment": 1,
        "status": "locked",
    }]
    state = _state(20, registry=registry)
    state["pairs"][1].update(source="Alice went home.", target="爱丽丝回家了。")
    state["pairs"][5].update(source="Alice called later.", target="艾丽丝后来打了电话。")
    state["paras"][1] = "Alice went home."
    state["paras"][5] = "Alice called later."

    first = inc.validate_delivery_translation_state_incremental(state, [1])
    assert first["entity_findings"], "the two spellings are a real entity conflict"
    assert first == core.validate_delivery_translation_state(copy.deepcopy(state))

    # The recorded finding belongs to segment 1, but editing segment 5 fixes it.
    state["pairs"][5]["target"] = "爱丽丝后来打了电话。"
    resolved = inc.validate_delivery_translation_state_incremental(state, [5])
    assert inc.last_run_stats()["entity_recomputed"] is True
    assert resolved["entity_findings"] == []
    assert resolved == core.validate_delivery_translation_state(copy.deepcopy(state))


def test_incremental_document_profile_change_falls_back_to_full():
    state = _state(20)
    state["document_profile"] = {"domain": "计算机科学", "genre": "学术论文"}
    inc.validate_delivery_translation_state_incremental(state, [0])
    state["document_profile"] = {"domain": "文学", "genre": "长篇小说"}
    report = inc.validate_delivery_translation_state_incremental(state, [0])
    assert inc.last_run_stats()["full_fallback"] is True
    assert report == core.validate_delivery_translation_state(copy.deepcopy(state))


def test_incremental_glossary_change_falls_back_to_full():
    state = _state(30)
    state["glossary"] = [{
        "source": "river", "target": "河流", "preferred": "河流",
        "behavior": "translate", "status": "locked", "scope": "document",
    }]
    inc.validate_delivery_translation_state_incremental(state, [0])
    state["glossary"][0]["preferred"] = "江水"
    report = inc.validate_delivery_translation_state_incremental(state, [0])
    assert inc.last_run_stats()["full_fallback"] is True
    assert report == core.validate_delivery_translation_state(copy.deepcopy(state))


def test_incremental_pair_count_change_falls_back_to_full():
    state = _state(10)
    inc.validate_delivery_translation_state_incremental(state, [0])
    state["paras"].append("Added source.")
    state["pairs"].append({"source": "Added source.", "target": "新增译文。"})
    report = inc.validate_delivery_translation_state_incremental(state, [10])
    assert inc.last_run_stats()["full_fallback"] is True
    assert report == core.validate_delivery_translation_state(copy.deepcopy(state))


def test_incremental_source_edit_recomputes_source_quality_component():
    state = _state(20)
    inc.validate_delivery_translation_state_incremental(state, [0])
    state["paras"][2] = "Source paragraph 2 about the river, updated."
    state["pairs"][2]["source"] = state["paras"][2]
    report = inc.validate_delivery_translation_state_incremental(state, [2])
    stats = inc.last_run_stats()
    assert stats["full_fallback"] is False
    assert stats["source_quality_recomputed"] is True
    assert report == core.validate_delivery_translation_state(copy.deepcopy(state))


def test_incremental_corrupt_cache_falls_back_to_full():
    state = _state(15)
    inc.validate_delivery_translation_state_incremental(state, [0])
    state[inc.CACHE_KEY] = {"version": 999, "segments": "broken"}
    report = inc.validate_delivery_translation_state_incremental(state, [0])
    assert inc.last_run_stats()["full_fallback"] is True
    assert report == core.validate_delivery_translation_state(copy.deepcopy(state))


def _finding_projection(state):
    return [
        (item.get("type"), item.get("segment_index"),
         item.get("invariant_code"), bool(item.get("resolved")))
        for item in state.get("findings") or []
        if isinstance(item, dict)
    ]


def test_incremental_reconciliation_matches_full_after_random_edits():
    rng = random.Random(867)
    incremental_state = _state(60)
    inc.validate_delivery_translation_state_incremental(incremental_state, [0])
    full_state = copy.deepcopy(incremental_state)
    core._record_delivery_validation_findings(
        incremental_state, core.validate_delivery_translation_state(
            copy.deepcopy(incremental_state)))
    core._record_delivery_validation_findings(
        full_state, core.validate_delivery_translation_state(copy.deepcopy(full_state)))

    replacements = [
        lambda index: f"第 {index} 段人工改译。",
        lambda index: '["transport wrapper"]',
        lambda index: "短",
        lambda index: "",
    ]
    for _ in range(12):
        index = rng.randrange(len(incremental_state["pairs"]))
        target = rng.choice(replacements)(index)
        incremental_state["pairs"][index]["target"] = target
        full_state["pairs"][index]["target"] = target

        incremental_report = inc.validate_delivery_translation_state_incremental(
            incremental_state, [index])
        full_report = core.validate_delivery_translation_state(
            copy.deepcopy(full_state))
        assert incremental_report == full_report

        core._record_delivery_validation_findings(
            incremental_state, incremental_report)
        core._record_delivery_validation_findings(full_state, full_report)
        assert _finding_projection(incremental_state) == _finding_projection(full_state)
        assert incremental_state.get("delivery_status") == full_state.get("delivery_status")
        assert incremental_state.get("review_stats") == full_state.get("review_stats")
        assert (incremental_state.get("delivery_validation") or {}).get("blocking") == \
            (full_state.get("delivery_validation") or {}).get("blocking")


def test_derived_cache_does_not_change_frozen_state_identity():
    from folith import snapshots

    state = _state(10)
    before = snapshots.state_identity(state)
    inc.validate_delivery_translation_state_incremental(state, [0])
    assert inc.CACHE_KEY in state
    assert snapshots.state_identity(state) == before


def test_save_translation_edit_uses_incremental_cache_and_keeps_gate_equivalent(tmp_path):
    old_output = core.OUTPUT_DIR
    core.OUTPUT_DIR = tmp_path
    try:
        job_id = "incremental-821"
        state = _state(40)
        core.save_job_state(job_id, state)
        inc.validate_delivery_translation_state_incremental(
            state, [0], job_id=job_id)
        core._record_delivery_validation_findings(state, _full(state))
        core.save_job_state(job_id, state)

        edited = core.save_translation_edit(job_id, 11, "第 11 段人工改译。")
        stats = inc.last_run_stats()
        assert stats["full_fallback"] is False
        assert stats["segments_revalidated"] == 1
        assert stats["segments_reused"] == 39
        incremental = inc.validate_delivery_translation_state_incremental(
            copy.deepcopy(edited), [11])
        full = _full(edited)
        assert incremental == full
        assert edited["delivery_validation"]["blocking"] == full["blocking"]
        assert edited["delivery_status"] == delivery.compute_delivery_status(edited)
        assert "delivery_validation_cache" in edited
    finally:
        core.OUTPUT_DIR = old_output

def _populate(state, job_id=None):
    inc.validate_delivery_translation_state_incremental(
        state, [0], job_id=job_id)


def _sidecar(job_id):
    return inc.cache_path(job_id)


def _rewrite_sidecar(job_id, mutate):
    path = _sidecar(job_id)
    data = json.loads(path.read_text(encoding="utf-8"))
    mutate(data)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def test_geometry_only_change_recomputes_source_quality(monkeypatch):
    state = _state(20)
    state["extraction_report"] = {
        "document_ir": {"blocks": [{"block_id": "b1", "bbox": [0, 0, 10, 10]}]}}

    def fake_audit(current):
        bbox = (((current.get("extraction_report") or {}).get("document_ir") or {})
                .get("blocks") or [{}])[0].get("bbox")
        return {"version": 1, "status": "passed", "flags": [], "clusters": [],
                "marker": json.dumps(bbox)}

    monkeypatch.setattr(core, "_audit_source_quality_for_state", fake_audit)
    _populate(state)
    assert inc.last_run_stats()["full_fallback"] is True

    state["extraction_report"]["document_ir"]["blocks"][0]["bbox"] = [0, 0, 20, 20]
    report = inc.validate_delivery_translation_state_incremental(state, [])
    stats = inc.last_run_stats()
    assert stats["full_fallback"] is False
    assert stats["source_quality_recomputed"] is True
    assert report["source_quality_gate"]["marker"] == "[0, 0, 20, 20]"
    assert report == core.validate_delivery_translation_state(copy.deepcopy(state))


def test_nested_corrupt_sidecar_falls_back_without_raising(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    job_id = "corrupt-821"

    def corrupt_gate(data):
        data["source_quality_gate"] = "broken"

    def corrupt_qa(data):
        data["segments"][1]["qa"].append(None)

    def corrupt_issues(data):
        data["segments"][1]["issues"].append(None)

    def corrupt_entities(data):
        data["entity_findings"] = "broken"

    def corrupt_sig(data):
        data["segments"][2]["sig"] = [1, 2, 3]

    def corrupt_entity_missing_source(data):
        data["entity_findings"] = [{}]

    def corrupt_cluster(data):
        data["source_quality_gate"]["clusters"] = [["bad"]]

    def corrupt_entity_partial(data):
        data["entity_findings"] = [{"source": "Alice"}]

    for number, mutate in enumerate((
            corrupt_gate, corrupt_qa, corrupt_issues, corrupt_entities,
            corrupt_sig, corrupt_entity_missing_source, corrupt_cluster,
            corrupt_entity_partial)):
        job_id = f"corrupt-821-{number}"
        state = _state(20)
        core.save_job_state(job_id, state)
        _populate(state, job_id=job_id)
        assert _sidecar(job_id).is_file()
        _rewrite_sidecar(job_id, mutate)
        report = inc.validate_delivery_translation_state_incremental(
            state, [], job_id=job_id)
        assert inc.last_run_stats()["full_fallback"] is True
        assert report == core.validate_delivery_translation_state(copy.deepcopy(state))
        # The save path must survive the fallback and reconcile the clean report.
        core._record_delivery_validation_findings(state, report)


def test_missing_sidecar_falls_back_and_is_recreated(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    job_id = "missing-821"
    state = _state(20)
    core.save_job_state(job_id, state)
    _populate(state, job_id=job_id)
    _sidecar(job_id).unlink()
    report = inc.validate_delivery_translation_state_incremental(
        state, [], job_id=job_id)
    assert inc.last_run_stats()["full_fallback"] is True
    assert report == core.validate_delivery_translation_state(copy.deepcopy(state))
    assert _sidecar(job_id).is_file()


def test_task_load_does_not_read_the_sidecar(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    job_id = "load-ref-821"
    state = _state(20)
    core.save_job_state(job_id, state)
    _populate(state, job_id=job_id)
    core.save_job_state(job_id, state)
    _sidecar(job_id).unlink()
    core._job_repo.invalidate_cache()
    loaded = core.load_job_state(job_id)
    assert inc.CACHE_KEY in loaded
    assert "segments" not in loaded[inc.CACHE_KEY]


def test_rule_fingerprint_change_invalidates_cache(monkeypatch):
    state = _state(20)
    monkeypatch.setattr(inc, "_rules_fingerprint", lambda: "rules-a")
    _populate(state)
    monkeypatch.setattr(inc, "_rules_fingerprint", lambda: "rules-b")
    report = inc.validate_delivery_translation_state_incremental(state, [])
    assert inc.last_run_stats()["full_fallback"] is True
    assert report == core.validate_delivery_translation_state(copy.deepcopy(state))


def test_glossary_locked_behavior_and_scope_changes_fall_back():
    state = _state(20)
    state["glossary"] = [{
        "source": "river", "target": "河流", "preferred": "河流",
        "behavior": "translate", "status": "locked", "scope": "document",
    }]
    _populate(state)
    for key, value in (("status", "provisional"),
                       ("behavior", "preserve"),
                       ("scope", "global")):
        state["glossary"][0][key] = value
        report = inc.validate_delivery_translation_state_incremental(state, [])
        assert inc.last_run_stats()["full_fallback"] is True
        assert report == core.validate_delivery_translation_state(
            copy.deepcopy(state))


def test_source_links_and_target_is_json_changes_are_equivalent():
    state = _state(20)
    state["extraction_report"] = {"source_links": {"a": "https://a.example"}}
    _populate(state)
    state["extraction_report"]["source_links"]["a"] = "https://b.example"
    report = inc.validate_delivery_translation_state_incremental(state, [])
    assert inc.last_run_stats()["full_fallback"] is True
    assert report == core.validate_delivery_translation_state(copy.deepcopy(state))

    state = _state(20)
    _populate(state)
    state["pairs"][3]["target_is_json"] = True
    report = inc.validate_delivery_translation_state_incremental(state, [3])
    assert inc.last_run_stats()["full_fallback"] is False
    assert inc.last_run_stats()["segments_revalidated"] == 1
    assert report == core.validate_delivery_translation_state(copy.deepcopy(state))


def test_paragraph_reorder_is_equivalent():
    state = _state(20)
    _populate(state)
    state["pairs"][0], state["pairs"][1] = state["pairs"][1], state["pairs"][0]
    state["paras"][0], state["paras"][1] = state["paras"][1], state["paras"][0]
    report = inc.validate_delivery_translation_state_incremental(state, [0, 1])
    assert report == core.validate_delivery_translation_state(copy.deepcopy(state))


def test_oversize_cache_is_not_persisted(monkeypatch):
    state = _state(20)
    monkeypatch.setattr(inc, "MAX_CACHE_BYTES", 64)
    report = inc.validate_delivery_translation_state_incremental(state, [0])
    assert inc.CACHE_KEY not in state
    assert report == core.validate_delivery_translation_state(copy.deepcopy(state))
    again = inc.validate_delivery_translation_state_incremental(state, [0])
    assert inc.last_run_stats()["full_fallback"] is True
    assert again == report


def test_state_stores_only_a_small_cache_reference(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    job_id = "ref-821"
    state = _state(20)
    core.save_job_state(job_id, state)
    _populate(state, job_id=job_id)
    ref = state[inc.CACHE_KEY]
    assert isinstance(ref, dict)
    assert "segments" not in ref
    assert ref["ref"] == inc.CACHE_FILENAME
    assert len(json.dumps(ref, ensure_ascii=False)) < 500
    assert _sidecar(job_id).is_file()
    leftovers = [path.name for path in _sidecar(job_id).parent.iterdir()
                 if path.name.startswith(inc.CACHE_FILENAME + ".")]
    assert leftovers == []

def test_validation_rule_modules_include_all_reviewed_qa_rules():
    assert {
        "folith.terminology",
        "folith.list_markers",
        "folith.script_leak",
        "folith.engine.delivery_state",
    } <= set(inc.VALIDATION_RULE_MODULES)
    assert inc._rules_fingerprint()


def test_delete_job_removes_the_sidecar(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    job_id = "delete-821"
    state = _state(10)
    core.save_job_state(job_id, state)
    _populate(state, job_id=job_id)
    sidecar = _sidecar(job_id)
    assert sidecar.is_file()
    assert core.delete_job(job_id) is True
    assert not sidecar.exists()
