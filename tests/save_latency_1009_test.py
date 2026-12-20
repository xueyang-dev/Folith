"""OC-268 / #1009: save projections reuse incremental validation without format changes."""
from __future__ import annotations

import copy
from pathlib import Path

import pytest

import core
from folith import incremental_delivery as inc
from folith import segment_risk
from folith import word_count
from folith.application import workspace
from folith.qt import adapter
from folith.storage import cold_state, job_repository as repo, state_journal


@pytest.fixture
def isolated(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    repo.invalidate_cache()
    state_journal.reset_dir_cache()
    cold_state.invalidate()
    try:
        yield tmp_path
    finally:
        repo.invalidate_cache()
        state_journal.reset_dir_cache()
        cold_state.invalidate()


def _state(count: int = 60) -> dict:
    paras = [f"Source paragraph {index} about the river and the town." for index in range(count)]
    pairs = [
        {"segment_uid": f"seg-{index}", "source": source,
         "target": f"第 {index} 段译文，河流与小镇。", "reviewed": index % 4 == 0}
        for index, source in enumerate(paras)
    ]
    state = core.new_job_state("latency-1009.docx")
    state.update(
        p1_done=True, p2_done=True, target_lang="简体中文",
        paras=paras, pairs=pairs, delivery_status="draft",
        review_stats={"reviewed_segments": sum(1 for pair in pairs if pair["reviewed"])},
    )
    return state


def test_preview_cache_makes_the_first_saved_edit_incremental(isolated):
    job_id = "preview-cache-1009"
    core.save_job_state(job_id, _state())
    state = core.load_job_state(job_id)
    signature = adapter.state_signature(job_id)

    preview = adapter.delivery_preview(job_id, None, state=state)

    assert inc.cache_path(job_id).is_file()
    assert inc.last_run_stats()["full_fallback"] is True
    clean = copy.deepcopy(state)
    clean.pop(inc.CACHE_KEY, None)
    assert preview["validation"] == core.validate_delivery_translation_state(clean)

    saved = adapter.submit_edit(
        job_id, 17, "第 17 段人工修改。", state=state, state_signature=signature)
    stats = inc.last_run_stats()
    assert stats["cache_hit"] is True
    assert stats["full_fallback"] is False
    assert stats["segments_revalidated"] == 1
    assert stats["segments_reused"] == len(state["pairs"]) - 1
    assert saved["pairs"][17]["target"] == "第 17 段人工修改。"


def test_unchanged_incremental_cache_hit_skips_rewriting_the_sidecar(isolated, monkeypatch):
    job_id = "cache-no-rewrite-1009"
    state = _state(30)
    core.save_job_state(job_id, state)
    inc.validate_delivery_translation_state_incremental(state, job_id=job_id)
    calls = []
    real_write = inc._write_cache

    def spy(*args, **kwargs):
        calls.append(1)
        return real_write(*args, **kwargs)

    monkeypatch.setattr(inc, "_write_cache", spy)
    report = inc.validate_delivery_translation_state_incremental(state, job_id=job_id)
    assert calls == []
    assert report == core.validate_delivery_translation_state(copy.deepcopy(state))

    state["pairs"][3]["target"] = "第 3 段人工修改。"
    inc.validate_delivery_translation_state_incremental(state, job_id=job_id)
    assert len(calls) == 1


def test_incremental_preview_does_not_recreate_a_deleted_job_directory(isolated):
    job_id = "deleted-preview-1009"
    core.save_job_state(job_id, _state(20))
    state = core.load_job_state(job_id)
    core.delete_job(job_id)
    assert not core.job_dir(job_id).exists()
    inc.validate_delivery_translation_state_incremental(state, job_id=job_id)
    assert not core.job_dir(job_id).exists()
    assert inc.CACHE_KEY not in state


def test_workbench_read_model_replaces_one_saved_segment_equivalently():
    state = _state(40)
    model = workspace.new_workbench_model()
    workspace.reset_workbench_model(model, state)
    updated = copy.deepcopy(state)
    updated["pairs"][7].update(
        target="第 7 段人工修改。", human_edited=True, reviewed=False)
    updated["pairs"][7]["review_status"] = "not_reviewed"
    assert model.replace_segment_from_state(updated, 7, drafts={}) is True
    fresh = workspace.new_workbench_model()
    workspace.reset_workbench_model(fresh, updated)
    assert model.rows == fresh.rows
    assert model.counts.as_document_count() == fresh.counts.as_document_count()
    assert model.previous_pair(7) == updated["pairs"][7]
    # A shape mismatch is rejected instead of silently corrupting the model.
    assert model.replace_segment_from_state(_state(41), 7) is False


def test_difficulty_cache_separates_quality_flag_and_glossary():
    from folith.editorial_polish import score_segment_difficulty

    source = ("This deliberately long academic sentence, with several clauses, "
              "discusses terminology, history and evidence in detail.")
    pair = {"segment_uid": "s", "source": source, "target": "译文。"}
    first = segment_risk.assess_segment(pair, index=0)
    again = segment_risk.assess_segment(dict(pair), index=0)
    assert first.score == again.score

    base = segment_risk._difficulty_value(pair, None, index=0, glossary=[])
    flagged = segment_risk._difficulty_value(
        {**pair, "source_quality_flag": True}, None, index=0, glossary=[])
    assert base["score"] != flagged["score"]

    glossary = [{"id": "t1", "source": "academic", "target": "学术",
                 "preferred": "学术", "behavior": "translate", "status": "locked"}]
    with_glossary = segment_risk._difficulty_value(
        pair, None, index=0, glossary=glossary)
    expected = score_segment_difficulty(
        {"segment_uid": "s", "source": source, "target": "译文。"},
        index=0, glossary=glossary, findings=())
    assert with_glossary.score == expected.score


def test_count_text_cache_returns_independent_dicts():
    first = word_count.count_text("When Nora Seed finds herself.")
    original = dict(first)
    first["words"] = 999
    first["chars"] = 999
    assert word_count.count_text("When Nora Seed finds herself.") == original
