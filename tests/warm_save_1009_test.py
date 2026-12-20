"""OC-271 / #1009: background warm-up cache is chunked, cancellable and reusable."""
from __future__ import annotations

import copy
from pathlib import Path

import pytest

import core
from folith import incremental_delivery as inc
from folith.application import workspace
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


def _state(count: int = 80) -> dict:
    paras = [f"Source paragraph {index} about the river and the town." for index in range(count)]
    pairs = [
        {"segment_uid": f"seg-{index}", "source": source,
         "target": f"第 {index} 段译文，河流与小镇。", "reviewed": index % 4 == 0}
        for index, source in enumerate(paras)
    ]
    state = core.new_job_state("warm-1009.docx")
    state.update(
        p1_done=True, p2_done=True, target_lang="简体中文",
        paras=paras, pairs=pairs, delivery_status="draft",
        review_stats={"reviewed_segments": sum(1 for pair in pairs if pair["reviewed"])},
    )
    return state


def test_warm_cache_is_equivalent_chunked_and_cancellable(isolated, monkeypatch):
    job_id = "warm-chunked-1009"
    state = _state()
    core.save_job_state(job_id, state)
    before = core.job_state_path(job_id).read_bytes()
    seen: list[int] = []
    real_segment = inc._segment_result

    def spy_segment(index, *args, **kwargs):
        seen.append(index)
        return real_segment(index, *args, **kwargs)

    monkeypatch.setattr(inc, "_segment_result", spy_segment)
    checks: list[int] = []

    def should_cancel() -> bool:
        checks.append(len(seen))
        return False

    original = copy.deepcopy(state)
    snapshot = dict(state)
    report = inc.warm_delivery_validation_cache(
        snapshot, job_id=job_id, should_cancel=should_cancel,
        chunk_size=7, yield_seconds=0)
    assert report == core.validate_delivery_translation_state(copy.deepcopy(state))
    assert inc.cache_path(job_id).is_file()
    assert len(checks) >= len(state["pairs"]) // 7
    for previous, current in zip(checks, checks[1:]):
        assert current - previous <= 7, (previous, current)
    assert core.job_state_path(job_id).read_bytes() == before
    # Only the derived cache reference on the caller's snapshot may change.
    assert state == original
    assert snapshot["pairs"] == original["pairs"]
    assert snapshot["findings"] == original["findings"]
    assert inc.CACHE_KEY in snapshot
    assert inc.CACHE_KEY not in state

    # Cancellation before completion writes nothing and returns None.
    cancelled_job = "warm-cancelled-1009"
    core.save_job_state(cancelled_job, _state(30))
    count = [0]

    def cancel_after_chunk() -> bool:
        return count[0] >= 7

    def counting_segment(index, *args, **kwargs):
        count[0] += 1
        return real_segment(index, *args, **kwargs)

    monkeypatch.setattr(inc, "_segment_result", counting_segment)
    result = inc.warm_delivery_validation_cache(
        dict(_state(30)), job_id=cancelled_job,
        should_cancel=cancel_after_chunk, chunk_size=7, yield_seconds=0)
    assert result is None
    assert not inc.cache_path(cancelled_job).exists()


def test_sidecar_from_warmup_makes_the_first_save_incremental(isolated):
    job_id = "warm-first-save-1009"
    state = _state(50)
    core.save_job_state(job_id, state)
    # Warm-up runs on a snapshot and never persists state.json.
    snapshot = dict(state)
    inc.warm_delivery_validation_cache(
        snapshot, job_id=job_id, chunk_size=16, yield_seconds=0)
    assert inc.CACHE_KEY in snapshot
    loaded = core.load_job_state(job_id)
    assert inc.CACHE_KEY not in loaded

    saved = workspace.submit_edit(
        job_id, 17, "第 17 段人工修改。", state=loaded,
        state_signature=workspace.state_signature(job_id))
    stats = inc.last_run_stats()
    assert stats["cache_hit"] is True
    assert stats["full_fallback"] is False
    assert stats["segments_revalidated"] == 1
    assert stats["segments_reused"] == len(state["pairs"]) - 1
    assert saved["pairs"][17]["target"] == "第 17 段人工修改。"
    assert inc.validate_delivery_translation_state_incremental(
        copy.deepcopy(saved), [17], job_id=job_id
    ) == core.validate_delivery_translation_state(copy.deepcopy(saved))


def test_warm_save_baseline_is_read_only(isolated):
    job_id = "warm-baseline-1009"
    state = _state(20)
    core.save_job_state(job_id, state)
    before = core.job_state_path(job_id).read_bytes()
    assert workspace.warm_save_baseline(job_id, dict(state)) is True
    assert core.job_state_path(job_id).read_bytes() == before
