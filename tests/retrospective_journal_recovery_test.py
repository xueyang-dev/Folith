"""#656 · retrospective evidence must survive a crash *through the journal*.

Before #656 every batch that produced retrospective evidence took an immediate
full ``state.json`` snapshot.  The evidence now travels in the batch's journal
record instead, which is what removes the multi-megabyte mid-run write.  That
trade is only acceptable if a crash still recovers the evidence, so this module
crashes the run at the first snapshot and replays the journal.

It also pins the other half of the bargain: when a bounded-cap prune makes the
delta un-describable as an append, the batch falls back to the authoritative
snapshot rather than journaling something unfaithful.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import core
from folith import models
from folith import persistence_profiler
from folith.storage import job_repository as repo
from folith.storage import state_journal as journal

TARGET_LANG = "简体中文"

SOURCES = [
    "The Life of Violet begins in the northern archive.",
    "Nobody tells Violet what happened in the archive that winter.",
    "Violet asks again about the letter she lost in the archive.",
    "The archive keeps every letter Violet ever wrote.",
]
TARGETS = [
    "《紫罗兰》的故事从北方档案馆开始。",
    "没有人告诉维奥莱特那个冬天档案馆里发生了什么。",
    "紫罗兰再次询问她在档案馆里丢失的那封信。",
    "档案馆保存着维奥莱特写过的每一封信。",
]


@pytest.fixture
def temp_job_env(tmp_path: Path, monkeypatch):
    old_out = core.OUTPUT_DIR
    core.OUTPUT_DIR = tmp_path
    repo.invalidate_cache()
    journal.reset_dir_cache()
    persistence_profiler.disable()
    persistence_profiler.reset()
    core.reset_tm_dir_cache()
    monkeypatch.setenv("FOLIOTHREAD_STATE_SNAPSHOT_INTERVAL_S", "3600")
    monkeypatch.delenv("FOLIOTHREAD_STATE_SNAPSHOT_EVERY", raising=False)
    monkeypatch.delenv("FOLITH_STATE_JOURNAL", raising=False)
    monkeypatch.delenv("FOLIOTHREAD_STATE_JOURNAL", raising=False)
    try:
        yield tmp_path
    finally:
        core.OUTPUT_DIR = old_out
        repo.invalidate_cache()
        journal.reset_dir_cache()
        persistence_profiler.disable()
        persistence_profiler.reset()
        core.reset_tm_dir_cache()


def _glossary():
    return [models.normalize_glossary_entry({
        "id": "term-violet", "source": "Violet", "target": "维奥莱特",
        "preferred": "维奥莱特", "forbidden": ["紫罗兰"],
        "behavior": "translate", "status": "locked"})]


def _fake_llm(_provider, _api_key, _model, system_prompt, user_prompt, **_kwargs):
    if "独立的翻译审校专家" in (system_prompt or ""):
        return json.dumps({"findings": [], "evidence_requests": []},
                          ensure_ascii=False)
    translated = []
    for line in user_prompt.splitlines():
        stripped = line.strip()
        if not stripped or not stripped[0].isdigit():
            continue
        _, _, source = stripped.partition(". ")
        position = SOURCES.index(source.strip()) if source.strip() in SOURCES else -1
        translated.append(TARGETS[position] if position >= 0 else "译文。")
    return json.dumps(translated, ensure_ascii=False)


def _seed(job_id: str):
    state = core.new_job_state("violet.docx")
    state["paras"] = list(SOURCES)
    state["project_id"] = f"proj-{job_id}"
    core.save_job_state(job_id, state)
    return state


def _crash_run(job_id: str) -> None:
    """Run a translation whose snapshot write always fails once pairs exist."""
    state = _seed(job_id)
    real_save = core.save_job_state
    real_llm = core.call_llm

    def exploding_save(_job_id, _state):
        if not _state.get("pairs"):
            # The one baseline snapshot taken before the first batch commits.
            return real_save(_job_id, _state)
        raise OSError("simulated crash: snapshot write failed")

    core.save_job_state = exploding_save
    core.call_llm = _fake_llm
    try:
        # The simulated crash is an OSError raised by the snapshot writer; the
        # workflow may re-raise it directly or wrap it in a RuntimeError.
        with pytest.raises((OSError, RuntimeError)):
            core.translate_stage(
                state, job_id, glossary=_glossary(), provider="DeepSeek",
                api_key="k", model="m", target_lang=TARGET_LANG, style_rules="",
                enable_review=False, use_tm=False, batch_size=2,
                translation_concurrency=1)
    finally:
        core.save_job_state = real_save
        core.call_llm = real_llm
    repo.invalidate_cache()


def test_crash_recovery_keeps_retrospective_evidence(temp_job_env: Path):
    job_id = "retro-crash"
    _crash_run(job_id)
    records = journal.read_mutations(job_id)
    assert len(records) >= 2, "the crash never reached the journaled window"

    recovered = core.load_job_state(job_id)
    assert recovered is not None
    evidence = recovered.get("retrospective_evidence") or []
    assert evidence, "retrospective evidence was lost across the crash"
    # Segments 0 and 2 used the forbidden rendering; both are pinned as evidence.
    assert {item["segment_index"] for item in evidence} == {0, 2}
    assert all(item["preferred_target"] == "维奥莱特" for item in evidence)
    assert "retrospective_stats" in recovered
    # The delta was describable: no batch had to fall back to a snapshot.
    assert (recovered.get("state_journal") or {}).get("unusable_batches", 0) == 0


def test_the_evidence_travels_in_the_batch_record(temp_job_env: Path):
    job_id = "retro-record"
    _crash_run(job_id)
    records = journal.read_mutations(job_id)
    extended = [record for record in records
                if "retrospective_evidence" in (record.get("extend") or {})]
    assert extended, [sorted(record.get("extend") or {}) for record in records]
    for record in extended:
        entry = record["extend"]["retrospective_evidence"]
        assert isinstance(entry.get("base"), int)
        assert isinstance(entry.get("items"), list) and entry["items"]


def test_a_pruned_list_falls_back_to_a_snapshot(monkeypatch, temp_job_env: Path):
    """A rewrite that is not an append must take the old snapshot path."""
    from folith import retrospective as _retrospective

    monkeypatch.setattr(_retrospective, "MAX_EVIDENCE", 1)
    job_id = "retro-prune"
    _crash_run(job_id)
    records = journal.read_mutations(job_id)
    with_delta = [record for record in records
                  if (record.get("extend") or {}).get("retrospective_evidence")]
    # Batch 1 appended (faithful delta).  Batch 2 hit the cap, pruned the list,
    # and therefore journaled *nothing* for it and took a full snapshot instead.
    assert len(with_delta) == 1, [sorted(record.get("extend") or {})
                                 for record in records]
    recovered = core.load_job_state(job_id)
    assert recovered is not None
    evidence = recovered.get("retrospective_evidence") or []
    assert len(evidence) == 1
    assert evidence[0]["segment_index"] == 0
