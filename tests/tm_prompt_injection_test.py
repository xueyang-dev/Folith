"""#677: bounded fuzzy-TM references in the production translation prompt."""
from __future__ import annotations

import json

import core
from folith import context, tm_prompt
from folith.engine.tm_store import tm_candidate_index
from folith.translation_memory import tm_put

TARGET = "简体中文"
TITLE = "【模糊翻译记忆参考（仅参考，不可照抄；按当前原文调整）】"
GLOSSARY_TITLE = context.GLOSSARY_TITLE
CURRENT_TITLE = context.CURRENT_BATCH_TITLE

SOURCE = "The quick brown fox jumps over the lazy dog."
QUERY = SOURCE + "!"
VARIANTS = (
    ("The quick brown fox jumps over the lazy dog.", "敏捷的棕色狐狸跳过懒狗。"),
    ("The quick brown fox jumps over the lazy cat.", "敏捷的棕色狐狸跳过懒猫。"),
    ("The quick brown fox jumps over the lazy puppy.", "敏捷的棕色狐狸跳过懒小狗。"),
)

LOCKED = [{
    "id": "term-fox", "source": "fox", "target": "狐狸", "preferred": "狐狸",
    "forbidden": [], "behavior": "translate", "status": "locked",
}]


def _tm(*extra):
    tm = {}
    for source, target in VARIANTS:
        tm_put(tm, source, target, TARGET)
    for source, target in extra:
        tm_put(tm, source, target, TARGET)
    return tm


def _config(**overrides):
    values = {"enabled": True, "threshold": 70, "max_refs": 2,
              "budget_tokens": 1000}
    values.update(overrides)
    return tm_prompt.FuzzyTMPromptConfig(**values)


def _packet(tm, *, config=None, glossary=None):
    pipeline = {"fuzzy_tm_prompt": {
        "enabled": config.enabled,
        "threshold": config.threshold,
        "max_refs": config.max_refs,
        "budget_tokens": config.budget_tokens,
    }} if config else {}
    return context.compile_context_packet(
        {}, {}, {}, "fox -> 狐狸", [], [], [], [QUERY],
        tm=tm, tm_index=tm_candidate_index(tm, TARGET),
        target_lang=TARGET, glossary_entries=glossary or LOCKED,
        tm_segment_indexes=[7],
        pipeline_config=pipeline,
    )


def test_default_switch_is_off_and_emits_nothing():
    assert tm_prompt.resolve_config(None).enabled is False
    assert tm_prompt.resolve_config({}).enabled is False
    tm = _tm()
    assert tm_prompt.references_for_batch([QUERY], tm, TARGET) == []
    assert tm_prompt.build_index(tm, TARGET, {}) is None
    packet = _packet(tm)
    assert "tm_reference_context" not in packet
    assert TITLE not in context.render_context_packet(packet)


def test_nested_and_flat_config_parsing():
    nested = tm_prompt.resolve_config({"fuzzy_tm_prompt": {
        "enabled": True, "threshold": 82, "max_refs": 3,
        "budget_tokens": 240}})
    assert nested == tm_prompt.FuzzyTMPromptConfig(
        enabled=True, threshold=82, max_refs=3, budget_tokens=240)
    flat = tm_prompt.resolve_config({
        "fuzzy_tm_prompt_enabled": "yes",
        "fuzzy_tm_prompt_threshold": "65",
        "fuzzy_tm_prompt_max_refs": "1",
        "fuzzy_tm_prompt_budget_tokens": "120",
    })
    assert flat.enabled is True
    assert flat.threshold == 65 and flat.max_refs == 1 and flat.budget_tokens == 120
    invalid = tm_prompt.resolve_config({"fuzzy_tm_prompt": {
        "enabled": "maybe", "threshold": 999, "max_refs": -2,
        "budget_tokens": "bad"}})
    assert invalid.enabled is False
    assert invalid.threshold == 100 and invalid.max_refs == 0
    assert invalid.budget_tokens == tm_prompt.DEFAULT_BUDGET_TOKENS


def test_threshold_filters_candidates():
    tm = _tm()
    high = tm_prompt.references_for_batch(
        [QUERY], tm, TARGET, config=_config(threshold=95))
    assert high and all(ref["score"] >= 95 for ref in high)
    lower = tm_prompt.references_for_batch(
        [QUERY], tm, TARGET, config=_config(threshold=1))
    assert len(lower) > len(high)


def test_max_refs_caps_each_segment():
    refs = tm_prompt.references_for_batch(
        [QUERY], _tm(), TARGET, config=_config(max_refs=1))
    assert len(refs) == 1
    assert refs[0]["score"] >= 90


def test_budget_truncates_deterministically():
    tm = _tm()
    assert tm_prompt.references_for_batch(
        [QUERY], tm, TARGET, config=_config(budget_tokens=10)) == []
    one = tm_prompt.references_for_batch(
        [QUERY], tm, TARGET, config=_config(budget_tokens=30))
    assert len(one) == 1
    both = tm_prompt.references_for_batch(
        [QUERY], tm, TARGET, config=_config(budget_tokens=1000))
    assert len(both) == 2


def test_locked_term_beats_tm_reference():
    tm = _tm(("The quick brown fox jumps over the lazy dog!!",
              "敏捷的棕色野猫跳过懒狗。"))
    refs = tm_prompt.references_for_batch(
        [QUERY], tm, TARGET, config=_config(),
        glossary_entries=LOCKED)
    assert refs
    assert all("狐狸" in ref["target"] for ref in refs)
    assert all("野猫" not in ref["target"] for ref in refs)


def test_context_renders_reference_after_glossary_and_before_batch():
    packet = _packet(_tm(), config=_config())
    rendered = context.render_context_packet(packet)
    assert TITLE in rendered
    assert rendered.index(GLOSSARY_TITLE) < rendered.index(TITLE) < rendered.index(CURRENT_TITLE)
    assert "不可照抄" in rendered
    assert "参考译文" in rendered
    assert "段 7" in rendered


def test_reference_section_is_dynamic_and_does_not_move_static_prefix():
    with_refs = context.render_context_packet(_packet(_tm(), config=_config()))
    without_refs = context.render_context_packet(
        _packet(_tm(), config=_config(enabled=False)))
    prefix_with = with_refs.split(TITLE, 1)[0]
    prefix_without = without_refs.split(CURRENT_TITLE, 1)[0]
    assert prefix_with == prefix_without
    assert with_refs.rstrip().endswith(QUERY)


def test_translate_batch_sends_references_to_the_provider():
    packet = _packet(_tm(), config=_config())
    seen = {}

    def fake(provider, key, model, system, user, temperature=0.1, **kwargs):
        seen["user"] = user
        return json.dumps(["一只敏捷的棕色狐狸跳过懒狗。"], ensure_ascii=False)

    core.translate_batch(
        [QUERY], [], [], "", "", TARGET, "DeepSeek", "k", "m",
        context_packet=packet, call_llm_fn=fake)
    assert TITLE in seen["user"]
    assert "参考译文" in seen["user"]
    assert seen["user"].index(TITLE) < seen["user"].index(CURRENT_TITLE)


def test_translate_stage_injects_fuzzy_reference_into_real_prompt(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    project = "fuzzy-prompt-project"
    tm = {}
    core.tm_put(tm, VARIANTS[0][0], VARIANTS[0][1], TARGET)
    core.save_tm(tm, core.tm_project_id({"project_id": project}))
    seen = {}

    def fake(provider, key, model, system, user, temperature=0.1, **kwargs):
        seen["user"] = user
        return json.dumps(["敏捷的棕色狐狸跳过懒狗！"], ensure_ascii=False)

    monkeypatch.setattr(core, "call_llm", fake)
    state = core.new_job_state("fuzzy-prompt.docx")
    state.update(
        paras=[QUERY], target_lang=TARGET, project_id=project, use_tm=True,
        pipeline_config={"fuzzy_tm_prompt": {
            "enabled": True, "threshold": 70, "max_refs": 2,
            "budget_tokens": 180}},
    )
    core.save_job_state("fuzzy-prompt-job", state)
    core.translate_stage(
        state, "fuzzy-prompt-job", [], "DeepSeek", "k", "m", TARGET, "",
        enable_review=False, use_tm=True, batch_size=1,
        translation_concurrency=1, knowledge_feedback=False)
    assert TITLE in seen["user"]
    assert "参考译文" in seen["user"]
    assert seen["user"].index(TITLE) < seen["user"].index(CURRENT_TITLE)
