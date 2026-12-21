"""OC-272: cross-batch retrospective consistency and budgeted final review."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication

import core
from folith import book_consistency
from folith import models
from folith import retrospective as retro
from folith.application import operations, workspace
from folith.qt.task_details_panel import TaskDetailsPanel
from folith.storage import job_repository as repo

TARGET_LANG = "简体中文"


@pytest.fixture()
def outputs(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    repo.invalidate_cache()
    yield tmp_path
    repo.invalidate_cache()


def _glossary():
    return [
        models.normalize_glossary_entry({
            "id": "term-violet", "source": "Violet", "target": "维奥莱特",
            "preferred": "维奥莱特", "forbidden": ["紫罗兰"],
            "behavior": "translate", "status": "locked"}),
        models.normalize_glossary_entry({
            "id": "term-violet-university", "source": "Violet University",
            "target": "紫罗兰大学", "preferred": "紫罗兰大学",
            "behavior": "translate", "status": "locked"}),
    ]


def _pair(source, target, **extra):
    pair = {"source": source, "target": target}
    pair.update(extra)
    return pair


def test_boundary_safe_replacement_preserves_longer_known_form():
    pairs = [_pair(
        "Violet University is near the northern Violet archive before dawn.",
        "紫罗兰大学靠近北方的紫罗兰档案馆。")]
    state = {"pairs": pairs}
    counts = retro.observe_batch(
        state,
        findings=[{
            "type": "glossary", "severity": "actionable", "conflict": True,
            "entry_id": "term-violet", "segment_id": 0,
            "target_span": "紫罗兰", "source_span": "Violet",
            "preferred_target": "维奥莱特",
        }],
        pairs=pairs, glossary=_glossary(), batch=0)
    assert counts["suggestions_added"] == 1
    view = retro.suggestion_view(state)
    assert view[0]["proposed_target"] == "紫罗兰大学靠近北方的维奥莱特档案馆。"


def test_boundary_safe_replacement_skips_ascii_substring():
    glossary = [models.normalize_glossary_entry({
        "id": "term-gauf", "source": "Gauf", "target": "戈夫",
        "preferred": "戈夫", "forbidden": ["Gauf"],
        "behavior": "translate", "status": "locked"})]
    pairs = [_pair(
        "The Gauf brothers walked along the old river road at sunset.",
        "Gaufs walked along the road with Gauf at sunset.")]
    state = {"pairs": pairs}
    retro.observe_batch(
        state,
        findings=[{
            "type": "glossary", "severity": "actionable", "conflict": True,
            "entry_id": "term-gauf", "segment_id": 0,
            "target_span": "Gauf", "source_span": "Gauf",
            "preferred_target": "戈夫",
        }],
        pairs=pairs, glossary=glossary, batch=0)
    proposed = retro.suggestion_view(state)[0]["proposed_target"]
    assert proposed == "Gaufs walked along the road with 戈夫 at sunset."


def test_cross_batch_conflict_reaches_retrospective_and_confirmed_repair(outputs, monkeypatch):
    sources = [
        "Violet walks into the northern archive before dawn.",
        "Violet asks about the missing letter again.",
        "Violet finds the old letter hidden in the archive.",
        "Violet leaves the archive before the bell rings.",
        "Violet meets the archivist near the wooden door.",
        "Violet reads the note left on the reading table.",
        "Violet closes the heavy door quietly behind her.",
        "Violet waits for the archivist in the silent hall.",
    ]
    targets = [
        f"紫罗兰在北方档案馆里行动，第 {index} 段。" if index < 4
        else f"维奥莱特在北方档案馆里行动，第 {index} 段。"
        for index in range(8)
    ]
    job_id = "oc272-cross-batch"
    state = core.new_job_state("cross-batch.docx")
    state.update({
        "paras": sources,
        "p1_done": True,
        "p2_done": False,
        "target_lang": TARGET_LANG,
        "glossary": _glossary(),
        "semantic_units": [
            {"unit_id": "unit-1", "start_segment": 0, "end_segment": 3},
            {"unit_id": "unit-2", "start_segment": 4, "end_segment": 7},
        ],
    })
    core.save_job_state(job_id, state)

    def llm(*args, **kwargs):
        prompt = args[4]
        if "【待翻译段落（按序号返回等长数组）】" in prompt:
            content = prompt.split("【待翻译段落（按序号返回等长数组）】")[-1]
        elif "以下译文未通过检查" in prompt:
            content = prompt.split("问题清单：")[0]
        else:
            return "{}"
        selected = [targets[index] for line in content.splitlines()
                    for index, source in enumerate(sources) if line.endswith(source)]
        assert selected
        return json.dumps(selected, ensure_ascii=False)

    monkeypatch.setattr(core, "call_llm", llm)
    core.translate_stage(
        state, job_id, glossary=_glossary(), provider="DeepSeek", api_key="k",
        model="m", target_lang=TARGET_LANG, style_rules="",
        enable_review=False, use_tm=False, knowledge_feedback=False,
        batch_size=2, translation_concurrency=1,
        use_translation_cache=False, use_knowledge_cache=False)
    repo.invalidate_cache()
    reopened = core.load_job_state(job_id)

    assert [pair["target"] for pair in reopened["pairs"]] == targets
    assert {item["segment_index"] for item in reopened[retro.EVIDENCE_KEY]} == {0, 1, 2, 3}
    suggestions = core.retrospective_suggestions(state=reopened)
    assert [item["segment_index"] for item in suggestions] == [0, 1, 2, 3]
    assert all("维奥莱特" in item["proposed_target"] for item in suggestions)

    repairs = core.consistency_repair_suggestions(reopened)
    assert len(repairs) == 1
    preview = core.preview_consistency_repair(reopened, repairs[0]["repair_id"])
    assert preview["kind"] == "glossary_consistency"
    assert [row["index"] for row in preview["changes"]] == [0, 1, 2, 3]
    assert all(row["after"].startswith("维奥莱特") for row in preview["changes"])

    with pytest.raises(operations.ConfirmationRequiredError):
        operations.apply_consistency_repair(job_id, preview, [0], actor="tester")
    assert core.load_job_state(job_id)["pairs"][0]["target"] == targets[0]

    result = operations.apply_consistency_repair(
        job_id, preview, [0], actor="tester", confirmed=True)
    assert result["changed"] == 1 and result["indexes"] == [0]
    saved = core.load_job_state(job_id)
    assert saved["pairs"][0]["target"].startswith("维奥莱特")
    assert saved["pairs"][1]["target"] == targets[1]
    stale = [item for item in saved[retro.SUGGESTIONS_KEY]
             if item["segment_index"] == 0]
    assert stale and stale[0]["status"] == retro.STATUS_STALE


def test_book_batch_marker_record_reaches_gui_facts_and_repair(outputs):
    """``BOOK_BATCH`` (-1) is a marker, never an index into the batches."""
    QApplication.instance() or QApplication([])
    pairs = [_pair("Violet walks into the northern archive before dawn.",
                   "紫罗兰走进北方档案馆。")]
    state = core.new_job_state("marker.docx")
    state.update({"paras": [pairs[0]["source"]], "pairs": pairs,
                  "glossary": _glossary(), "target_lang": TARGET_LANG})
    retro.observe_book(
        state,
        findings=[{
            "type": "glossary", "severity": "actionable", "conflict": True,
            "entry_id": "term-violet", "segment_id": 0,
            "target_span": "紫罗兰", "source_span": "Violet",
        }],
        pairs=pairs, glossary=_glossary())
    core.save_job_state("marker", state)
    repo.invalidate_cache()
    reopened = core.load_job_state("marker")
    assert [item["batch"] for item in reopened[retro.EVIDENCE_KEY]] == [retro.BOOK_BATCH]

    facts = workspace.run_facts(reopened)["retrospective"]
    assert (facts["evidence"], facts["pending"]) == (1, 1)
    panel = TaskDetailsPanel()
    panel._apply_retrospective(facts)
    assert "1" in panel.retrospective_label.text()
    panel.deleteLater()

    repairs = core.consistency_repair_suggestions(reopened)
    preview = core.preview_consistency_repair(reopened, repairs[0]["repair_id"])
    result = operations.apply_consistency_repair(
        "marker", preview, [0], actor="tester", confirmed=True)
    assert result["indexes"] == [0]
    assert core.load_job_state("marker")["pairs"][0]["target"].startswith("维奥莱特")


def _entity_risk_state(count: int):
    state = core.new_job_state("budget.docx")
    sources = [f"Source sentence number {index} is here." for index in range(count)]
    pairs = [{"source": source, "target": f"译文 {index}。"}
             for index, source in enumerate(sources)]
    findings = [
        {"type": "entity_conflict", "severity": "actionable",
         "segment_id": index, "segment_index": index, "source": f"Entity {index}",
         "reason": "实体漂移"}
        for index in range(count)
    ]
    state.update({"paras": sources, "pairs": pairs, "findings": findings,
                  "p2_done": True, "target_lang": TARGET_LANG})
    return state


def test_targeted_final_review_budget_replaces_hard_cap():
    state = _entity_risk_state(12)
    assert core._targeted_final_review_ids(state) == list(range(8))
    state["targeted_final_review_budget"] = 12
    assert core._targeted_final_review_ids(state) == list(range(12))
    state["targeted_final_review_budget"] = 99
    budget, warnings = book_consistency.targeted_final_review_budget(state)
    assert budget == book_consistency.MAX_BUDGET and warnings
    state["targeted_final_review_budget"] = 0
    assert core._targeted_final_review_ids(state) == []


def test_targeted_final_review_budget_env_override(monkeypatch):
    state = _entity_risk_state(12)
    monkeypatch.setenv(book_consistency.BUDGET_ENV, "3")
    assert core._targeted_final_review_ids(state) == [0, 1, 2]


def test_targeted_final_review_prefers_deterministic_conflicts(outputs, monkeypatch):
    glossary = _glossary()
    pairs = [
        _pair("Violet walks into the northern archive before dawn.",
              "紫罗兰走进北方档案馆。"),
        _pair("Violet asks about the missing letter again.",
              "紫罗兰再次询问那封信。"),
        _pair("Violet finds the old letter hidden in the archive.",
              "维奥莱特找到了那封信。"),
    ]
    findings = [
        {"type": "glossary", "severity": "actionable", "conflict": True,
         "category": "terminology_consistency", "entry_id": "term-violet",
         "segment_id": index, "segment_index": index,
         "target_span": "紫罗兰" if index < 2 else "维奥莱特",
         "preferred_target": "维奥莱特"}
        for index in range(3)
    ]
    state = core.new_job_state("deterministic.docx")
    state.update({"paras": [pair["source"] for pair in pairs], "pairs": pairs,
                  "findings": findings, "glossary": glossary,
                  "p2_done": True, "target_lang": TARGET_LANG})
    core.save_job_state("deterministic", state)
    assert core._targeted_final_review_ids(state) == []
    assert core.consistency_repair_suggestions(state)

    def boom(*args, **kwargs):
        raise AssertionError("deterministic conflicts must not spend a model call")

    monkeypatch.setattr(core, "call_llm", boom)
    reviewed = core._run_targeted_final_review(
        "deterministic", state,
        {"provider": "p", "api_key": "k", "model": "m", "base_url": None},
        TARGET_LANG, "", enable_review=True)
    assert reviewed["targeted_final_review"]["status"] == "skipped"
    assert reviewed["targeted_final_review"]["reason"] == "deterministic_only"


def test_targeted_final_review_reports_increased_budget_calls(outputs, monkeypatch):
    calls = []

    def reviewer(*args, **kwargs):
        calls.append(1)
        return json.dumps({"findings": [], "evidence_requests": []})

    monkeypatch.setattr(core, "call_llm", reviewer)
    default_state = _entity_risk_state(12)
    core.save_job_state("budget-default", default_state)
    reviewed = core._run_targeted_final_review(
        "budget-default", default_state,
        {"provider": "p", "api_key": "k", "model": "m", "base_url": None},
        TARGET_LANG, "", enable_review=True)
    default_record = reviewed["targeted_final_review"]
    assert default_record["segment_ids"] == list(range(12))
    assert len(default_record["reviewed_segment_ids"]) == 8
    assert default_record["failed_segment_ids"] == []
    uncovered = set(default_record["segment_ids"]) - set(
        default_record["reviewed_segment_ids"]) - set(default_record["failed_segment_ids"])
    assert uncovered == set(range(8, 12))
    assert default_record["reason"].startswith("budget_exhausted")
    default_calls = len(calls)

    calls.clear()
    raised_state = _entity_risk_state(12)
    raised_state["targeted_final_review_budget"] = 12
    core.save_job_state("budget-raised", raised_state)
    raised = core._run_targeted_final_review(
        "budget-raised", raised_state,
        {"provider": "p", "api_key": "k", "model": "m", "base_url": None},
        TARGET_LANG, "", enable_review=True)
    assert len(raised["targeted_final_review"]["segment_ids"]) == 12
    assert len(raised["targeted_final_review"]["reviewed_segment_ids"]) == 12
    assert "reason" not in raised["targeted_final_review"]
    assert len(calls) > default_calls
    assert any("预算" in message and "默认 8" in message
               for message in raised.get("warnings") or [])
