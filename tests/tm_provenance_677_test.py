"""#677 acceptance: context-conflict reference, tiered TM promotion, human edits."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import core
from folith import checkpoint, persistence_profiler
from folith.storage import job_repository as repo
from folith.translation_core.memory import project_memory_from_entries, reviewed_pairs

TARGET_LANG = "简体中文"


@pytest.fixture
def job_env(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    repo.invalidate_cache()
    persistence_profiler.disable()
    persistence_profiler.reset()
    core.reset_tm_dir_cache()
    try:
        yield tmp_path
    finally:
        repo.invalidate_cache()
        persistence_profiler.disable()
        persistence_profiler.reset()
        core.reset_tm_dir_cache()


def _prompts_llm(prompts: list[str], target: str = "模型按当前语境改写的新译文。"):
    def fake(_provider, _key, _model, system_prompt, user_prompt, **_kwargs):
        if "知识抽取" in (system_prompt or ""):
            return "[]"
        if "独立的翻译审校专家" in (system_prompt or ""):
            return json.dumps({"findings": [], "evidence_requests": []},
                              ensure_ascii=False)
        prompts.append(user_prompt)
        lines = [line.strip() for line in user_prompt.splitlines()
                 if line.strip() and line[0].isdigit()]
        if len(lines) <= 1:
            return json.dumps([target], ensure_ascii=False)
        return json.dumps([target for _ in lines], ensure_ascii=False)
    return fake


def _run_stage(job_id: str, sources: list[str], *, enable_review: bool,
               review_mode: str | None = None, target: str = "模型按当前语境改写的新译文。"):
    state = core.new_job_state("tm-provenance.docx")
    state.update(paras=list(sources), target_lang=TARGET_LANG, use_tm=True)
    core.save_job_state(job_id, state)
    prompts: list[str] = []
    original = core.call_llm
    core.call_llm = _prompts_llm(prompts, target=target)
    try:
        core.translate_stage(
            state, job_id, [], "DeepSeek", "k", "m", TARGET_LANG, "",
            enable_review=enable_review, use_tm=True, batch_size=8,
            translation_concurrency=1, knowledge_feedback=False,
            **({"review_mode": review_mode} if review_mode else {}),
        )
    finally:
        core.call_llm = original
    return core.load_job_state(job_id), prompts


def test_reviewed_pairs_accepts_the_current_keyword_without_typeerror():
    got = reviewed_pairs([
        {"source": "kept", "target": "保留", "reviewed": True},
        {"source": "draft", "target": "草稿", "reviewed": False},
        {"source": "missing", "target": "无状态"},
    ])
    assert [(item["source"], item["target"]) for item in got] == [("kept", "保留")]


def test_project_memory_entries_keyword_contract_still_works():
    memory = project_memory_from_entries(
        [], "hash",
        translation_memory=[{"source": "explicit", "target": "显式", "reviewed": True}],
        include_state_translation_memory=False,
        pairs=[{"source": "state", "target": "状态", "reviewed": True}],
    )
    assert [item["source"] for item in memory["knowledge"]["translation_memory"]] == [
        "explicit"]


def test_tm_context_conflict_uses_old_target_as_reference_not_verbatim(
        job_env: Path, monkeypatch):
    old_target = "共享句旧译。"
    tm = {}
    core.tm_put(tm, "The shared sentence.", old_target, TARGET_LANG,
                **core.tm_context_fields("Old previous paragraph.",
                                         "Old next paragraph."))
    core.save_tm(tm)

    state, prompts = _run_stage(
        "tm-conflict-reference",
        ["First line.", "The shared sentence.", "Last line."],
        enable_review=False, target="按当前语境重写的新译文。")

    shared = state["pairs"][1]
    assert shared["target"] == "按当前语境重写的新译文。"
    assert shared["target"] != old_target
    assert shared["tm_context_conflict"] is True
    assert shared["from_tm"] is False
    assert state.get("tm_conflict_count") == 1
    assert prompts and "The shared sentence." in prompts[0]
    assert old_target in prompts[0], "old TM target must be passed as explicit reference"
    record = core.load_tm(None)[core.tm_scope_key(TARGET_LANG, "The shared sentence.")]
    assert record["target"] == old_target
    assert record[core.TM_CONTEXT_PREV] == core.tm_context_fingerprint(
        "Old previous paragraph.")


def test_saved_human_edit_promotes_to_tm_with_human_provenance_and_keeps_legacy(
        job_env: Path):
    job_id = "human-edit-tm-provenance"
    state = core.new_job_state("edit.docx")
    state.update(
        paras=["Alpha source.", "Beta source."], target_lang=TARGET_LANG, use_tm=True,
        pairs=[
            {"source": "Alpha source.", "target": "旧甲", "reviewed": False,
             "target_provenance": "generated"},
            {"source": "Beta source.", "target": "旧乙", "reviewed": False,
             "target_provenance": "generated"},
        ])
    core.save_job_state(job_id, state)
    legacy = {"legacy source": {"target": "旧工具译文", "reviewed": True}}
    core.save_tm(legacy)

    core.save_translation_edit(job_id, 0, "人工改写后的译文。", actor="alice")

    tm = core.load_tm(None)
    assert "legacy source" in tm, "legacy unscoped memory must survive promotion"
    record = tm[core.tm_scope_key(TARGET_LANG, "Alpha source.")]
    assert record["target"] == "人工改写后的译文。"
    assert record["reviewed"] is True
    assert record["provenance"] == "human_edited"
    assert record["provenance_tier"] == "human_edited"
    assert record["human_edited"] is True
    assert record["target_lang"] == TARGET_LANG
    assert record[core.TM_CONTEXT_NEXT] == core.tm_context_fingerprint("Beta source.")


def test_failed_human_edit_state_save_leaves_tm_untouched(
        job_env: Path, monkeypatch):
    job_id = "human-edit-tm-failed-save"
    state = core.new_job_state("edit.docx")
    state.update(paras=["Alpha source."], target_lang=TARGET_LANG, use_tm=True,
                 pairs=[{"source": "Alpha source.", "target": "旧甲",
                         "reviewed": False, "target_provenance": "generated"}])
    core.save_job_state(job_id, state)
    tm_path = core.tm_path(None)
    assert not tm_path.exists()

    def boom(*args, **kwargs):
        raise RuntimeError("state save failed")

    monkeypatch.setattr(core, "save_job_state", boom)
    with pytest.raises(RuntimeError):
        core.save_translation_edit(job_id, 0, "人工改写后的译文。")
    assert not tm_path.exists(), "TM must not be written before the state save succeeds"


def test_context_conflict_recovery_does_not_overwrite_old_tm(job_env: Path):
    old_target = "共享句旧译。"
    tm = {}
    core.tm_put(tm, "The shared sentence.", old_target, TARGET_LANG,
                **core.tm_context_fields("Old previous paragraph.",
                                         "Old next paragraph."))
    core.save_tm(tm)

    state, _prompts = _run_stage(
        "conflict-recovery-old-tm",
        ["First line.", "The shared sentence.", "Last line."],
        enable_review=True, review_mode="always",
        target="按当前语境改写的新译文。")
    shared = state["pairs"][1]
    assert shared["review_status"] == "reviewed_context_conflict"
    assert shared["reviewed"] is True
    assert shared["target"] == "按当前语境改写的新译文。"

    current = core.load_tm(None)
    key = core.tm_scope_key(TARGET_LANG, "The shared sentence.")
    checkpoint.reconcile_translation_memory(
        current, state, core.job_dir("conflict-recovery-old-tm"),
        scope=lambda source, target: (
            core.tm_scope_key(TARGET_LANG, source),
            core.tm_record(target, TARGET_LANG)))
    record = current[key]
    assert record["target"] == old_target,         "recovery must not overwrite the old-context TM entry with the rewritten target"
    assert record[core.TM_CONTEXT_PREV] == core.tm_context_fingerprint(
        "Old previous paragraph.")


def test_manual_review_of_context_conflict_does_not_overwrite_old_tm(job_env: Path):
    source = "The shared sentence."
    old_target = "共享句旧译。"
    tm = {}
    core.tm_put(tm, source, old_target, TARGET_LANG,
                **core.tm_context_fields("Old previous paragraph.",
                                         "Old next paragraph."))
    core.save_tm(tm)
    job_id = "conflict-manual-review-old-tm"
    state = core.new_job_state("conflict-review.docx")
    state.update(
        paras=["Before line.", source, "After line."],
        target_lang=TARGET_LANG, use_tm=True, p1_done=True, p2_done=True,
        pairs=[
            {"source": "Before line.", "target": "前句译文。"},
            {"source": source, "target": "按当前语境改写的新译文。",
             "tm_context_conflict": True, "tm_match": "context_conflict",
             "tm_review_reason": "same_source_different_context",
             "target_provenance": "generated"},
            {"source": "After line.", "target": "后句译文。"},
        ])
    core.save_job_state(job_id, state)

    core.review_translation_segments(
        job_id, [1], "DeepSeek", "k", "m", TARGET_LANG,
        call_llm_fn=lambda *_args, **_kwargs: "[]")

    record = core.load_tm(None)[core.tm_scope_key(TARGET_LANG, source)]
    assert record["target"] == old_target
    assert record[core.TM_CONTEXT_PREV] == core.tm_context_fingerprint(
        "Old previous paragraph.")


def test_failed_human_edit_state_save_preserves_existing_tm(
        job_env: Path, monkeypatch):
    job_id = "human-edit-tm-existing-failed-save"
    state = core.new_job_state("edit.docx")
    state.update(
        paras=["Alpha source."], target_lang=TARGET_LANG, use_tm=True,
        pairs=[{"source": "Alpha source.", "target": "旧甲",
                "reviewed": False, "target_provenance": "generated"}])
    core.save_job_state(job_id, state)
    tm = {}
    core.tm_put(tm, "Alpha source.", "已确认旧译。", TARGET_LANG)
    core.save_tm(tm)
    tm_path = core.tm_path(None)
    before = tm_path.read_bytes()

    def boom(*args, **kwargs):
        raise RuntimeError("state save failed")

    monkeypatch.setattr(core, "save_job_state", boom)
    with pytest.raises(RuntimeError):
        core.save_translation_edit(job_id, 0, "人工改写后的译文。")
    assert tm_path.exists(), "failed edit must not delete the existing TM file"
    assert tm_path.read_bytes() == before,         "failed state save must leave existing confirmed TM untouched"


def test_reviewed_clean_batch_promotes_with_reviewed_clean_tier(job_env: Path):
    state, _prompts = _run_stage(
        "reviewed-clean-tier", ["A clean source sentence."],
        enable_review=True, review_mode="always", target="审校干净的译文。")
    assert state["pairs"][0]["review_status"] == "reviewed_clean"
    record = core.load_tm(None)[
        core.tm_scope_key(TARGET_LANG, "A clean source sentence.")]
    assert record["target"] == "审校干净的译文。"
    assert record["reviewed"] is True
    assert record["provenance"] == "reviewed_clean"
    assert record["provenance_tier"] == "reviewed_clean"


def test_no_review_and_skipped_batches_promote_generated_without_trusting(
        job_env: Path):
    source = "A clean source sentence."
    state, _prompts = _run_stage(
        "generated-tier-no-review", [source],
        enable_review=False, target="机器生成的干净译文。")
    assert state["pairs"][0]["review_status"] == "not_reviewed"
    tm = core.load_tm(None)
    record = tm[core.tm_scope_key(TARGET_LANG, source)]
    assert record["target"] == "机器生成的干净译文。"
    assert record["reviewed"] is False
    assert record["provenance"] == "generated"
    assert record["provenance_tier"] == "generated"
    hit, reason = core.tm_lookup(tm, source, target_lang=TARGET_LANG)
    assert hit is None and reason == "miss", "untrusted generated memory must not auto-reuse"

    skipped, _prompts2 = _run_stage(
        "generated-tier-skipped", [source],
        enable_review=True, review_mode="risk_selective",
        target="低风险跳审的译文。")
    assert skipped["pairs"][0]["review_status"] == "skipped_low_risk"
    record2 = core.load_tm(None)[core.tm_scope_key(TARGET_LANG, source)]
    assert record2["provenance"] == "generated"
    assert record2["reviewed"] is False
