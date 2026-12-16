"""文学风格英译中规则：生效条件、旧任务保护与缓存键。"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import core  # noqa: E402
from folith import context, style_profile  # noqa: E402
from folith import translation_cache  # noqa: E402
from folith.application.settings import DEFAULT_STYLE_RULES  # noqa: E402
from folith.engine import quality_tuning  # noqa: E402

RULES = (
    "1. 长定语、从句层层叠加时，先抓主干，再按中文语序拆成分句；条件、否定、范围不得丢。原作刻意写长的句子保留节奏。",
    "2. 被动句和抽象名词作主语的句子，优先写成「谁做了什么」；原文没说是谁做的，不要补。",
    "3. 代词所指不清时改用原词；多义词按上下文定义，不取最常见义。",
    "4. 习语和比喻先弄清意思；形象在中文里说得通就保留，说不通就换成意思相当的说法，不加解释。",
    "5. 有意的重复、反讽、粗俗和口语保留原有力度，不拔高，不改成书面语。",
)
HEADING = "译入中文时的补充规则："
BLOCK = HEADING + "\n" + "\n".join(RULES)


def test_five_rules_are_exact_and_base_profile_is_unchanged():
    assert style_profile.LITERARY_ZH_RULES == RULES
    assert style_profile.LITERARY_ZH_HEADING == HEADING
    assert style_profile.LITERARY_ZH_BLOCK == BLOCK
    base = style_profile.STYLE_PROFILES["literary"]["rules"]
    assert base == [
        "保留原文叙事语气、人物口吻与意象",
        "对话保持自然，不做不必要的书面化处理",
        "人名与地名优先采用通行译法",
    ]
    assert all(rule not in "；".join(base) for rule in RULES)


def test_english_to_simplified_chinese_literary_prompt_has_the_five_rules():
    old_rules = style_profile.profile_to_rules({"selected": "literary"})
    rules = style_profile.profile_to_rules(
        {"selected": "literary"}, target_lang="简体中文", source_lang="English")
    assert rules.startswith(old_rules.rstrip("。"))
    assert rules.index(old_rules.rstrip("。")) < rules.index(BLOCK)
    assert all(rule in rules for rule in RULES)

    old_prompt = quality_tuning.build_translator_system(
        "", old_rules, "简体中文", source_text="Hello world.")
    prompt = quality_tuning.build_translator_system(
        "", rules, "简体中文", source_text="Hello world.")
    assert prompt == old_prompt + "\n\n" + BLOCK
    assert all(rule in prompt for rule in RULES)

    by_source_lang = quality_tuning.build_translator_system(
        "", old_rules, "简体中文", source_text="Hello world.", source_lang="English")
    assert by_source_lang == prompt

    # Language aliases resolve to the same direction.
    assert style_profile.profile_to_rules(
        {"selected": "literary"}, target_lang="zh-CN", source_lang="en"
    ) == rules
    assert style_profile.profile_to_rules(
        {"selected": "literary"}, target_lang="简体中文", source_lang="英语"
    ) == rules


def test_negative_directions_styles_and_unknown_source_are_byte_identical():
    cases = [
        ("literary", "繁體中文", "English"),
        ("literary", "English", "English"),
        ("literary", "简体中文", "Japanese"),
        ("literary", "简体中文", ""),
        ("literary", "简体中文", "unknown-language"),
        ("academic", "简体中文", "English"),
        ("technical", "简体中文", "English"),
        ("professional", "简体中文", "English"),
        ("legal", "简体中文", "English"),
        ("publicity", "简体中文", "English"),
        ("general", "简体中文", "English"),
    ]
    for style_id, target_lang, source_lang in cases:
        old_rules = style_profile.profile_to_rules({"selected": style_id})
        new_rules = style_profile.profile_to_rules(
            {"selected": style_id}, target_lang=target_lang, source_lang=source_lang)
        assert new_rules == old_rules, (style_id, target_lang, source_lang)
        old_prompt = quality_tuning.build_translator_system(
            "", old_rules, target_lang, source_text="Hello world.")
        new_prompt = quality_tuning.build_translator_system(
            "", new_rules, target_lang, source_text="Hello world.",
            source_lang=source_lang)
        assert new_prompt == old_prompt
        assert BLOCK not in new_prompt
        assert all(rule not in new_prompt for rule in RULES)


def test_user_custom_rules_follow_the_five_rules_and_fully_custom_rule_is_untouched():
    rules = style_profile.profile_to_rules(
        {"selected": "literary",
         "recommended_rules": ["脚注跟随原书"],
         "adjustments": {"formality": 70}},
        target_lang="简体中文", source_lang="English",
    )
    assert rules.index(BLOCK) < rules.index("脚注跟随原书")
    assert rules.index(BLOCK) < rules.index("表达正式度：70/100")

    custom = "保持冷峻克制的叙事语气。"
    full_custom = style_profile.apply_literary_zh_rules(
        custom, target_lang="简体中文", source_lang="English")
    assert full_custom == custom
    old_prompt = quality_tuning.build_translator_system(
        "", custom, "简体中文", source_text="Hello world.")
    new_prompt = quality_tuning.build_translator_system(
        "", custom, "简体中文", source_text="Hello world.", source_lang="English")
    assert new_prompt == old_prompt
    assert BLOCK not in new_prompt


def test_selection_payload_puts_custom_rules_after_the_five_rules():
    from folith.qt import adapter

    selection = {
        "selected": "literary", "source": "user_override",
        "adjustments": {"formality": 60},
        "custom_rules": "人名保留原文",
        "target_lang": "简体中文",
        "source_lang": "English",
    }
    rules = adapter.style_rules_from_selection(selection)
    assert BLOCK in rules
    assert rules.endswith("人名保留原文。")
    assert rules.index(RULES[-1]) < rules.index("人名保留原文")
    assert rules.index(BLOCK) < rules.index("表达正式度：60/100")

    negative = dict(selection, target_lang="繁體中文")
    assert BLOCK not in adapter.style_rules_from_selection(negative)


def test_context_packet_contains_the_rules_only_for_the_eligible_direction():
    rules = style_profile.profile_to_rules(
        {"selected": "literary"}, target_lang="简体中文", source_lang="English")
    packet = context.compile_context_packet(
        None, None, None, "", [], [], [], ["Hello world."],
        style_rules=rules, target_lang="简体中文")
    assert BLOCK in context.render_context_packet(packet)

    old_rules = style_profile.profile_to_rules({"selected": "literary"})
    old_packet = context.compile_context_packet(
        None, None, None, "", [], [], [], ["Hello world."],
        style_rules=old_rules, target_lang="繁體中文")
    assert BLOCK not in context.render_context_packet(old_packet)


def test_auto_literary_switch_adds_rules_for_new_task_and_keeps_resume_and_old_tasks():
    profile = {"domain": "文学", "genre": "长篇小说"}
    old_literary = style_profile.profile_to_rules({"selected": "literary"})
    fresh = {"document_profile": profile, "pairs": [],
             "target_lang": "简体中文", "source_lang": "English"}
    rules = core._resolve_auto_literary_style(fresh, DEFAULT_STYLE_RULES)
    assert BLOCK in rules and all(rule in rules for rule in RULES)
    assert fresh[style_profile.AUTO_STYLE_STATE_KEY]["to"] == rules
    assert core._resolve_auto_literary_style(fresh, DEFAULT_STYLE_RULES) == rules

    old_record = {"document_profile": profile, "pairs": [],
                  "target_lang": "简体中文", "source_lang": "English",
                  style_profile.AUTO_STYLE_STATE_KEY: {
                      "from": DEFAULT_STYLE_RULES, "to": old_literary}}
    assert core._resolve_auto_literary_style(old_record, DEFAULT_STYLE_RULES) == old_literary

    started = {"document_profile": profile,
               "pairs": [{"source": "Hello", "target": "你好"}],
               "target_lang": "简体中文", "source_lang": "English"}
    assert core._resolve_auto_literary_style(started, old_literary) == old_literary

    saved = {"document_profile": profile, "pairs": [],
             "target_lang": "简体中文", "source_lang": "English",
             "pipeline_config": {"style_rules": old_literary}}
    assert core._resolve_auto_literary_style(saved, old_literary) == old_literary

    started_flag = {"document_profile": profile, "pairs": [], "p1_done": True,
                    "target_lang": "简体中文", "source_lang": "English"}
    assert core._resolve_auto_literary_style(started_flag, old_literary) == old_literary

    explicit_new = {"document_profile": profile, "pairs": [],
                    "target_lang": "简体中文", "source_lang": "English"}
    compiled = core._resolve_auto_literary_style(explicit_new, old_literary)
    assert BLOCK in compiled and all(rule in compiled for rule in RULES)


@pytest.mark.parametrize("target_lang,source_lang", [
    ("繁體中文", "English"), ("English", "English"),
    ("简体中文", "Japanese"), ("简体中文", ""),
])
def test_auto_literary_switch_skips_non_eligible_directions(target_lang, source_lang):
    old_literary = style_profile.profile_to_rules({"selected": "literary"})
    state = {"document_profile": {"domain": "文学", "genre": "长篇小说"},
             "pairs": [], "target_lang": target_lang, "source_lang": source_lang}
    assert core._resolve_auto_literary_style(state, DEFAULT_STYLE_RULES) == old_literary


@pytest.mark.parametrize("markers", [
    {"p1_done": True},
    {"pipeline_config": {"style_rules": DEFAULT_STYLE_RULES}},
    {"p1_done": True, "pipeline_config": {"style_rules": DEFAULT_STYLE_RULES}},
])
def test_started_old_task_with_default_rules_never_gets_the_five_rules(markers):
    old_literary = style_profile.profile_to_rules({"selected": "literary"})
    state = {
        "document_profile": {"domain": "文学", "genre": "长篇小说"},
        "pairs": [], "target_lang": "简体中文", "source_lang": "English",
        **markers,
    }
    rules = core._resolve_auto_literary_style(state, DEFAULT_STYLE_RULES)
    assert rules == old_literary
    assert BLOCK not in rules and all(rule not in rules for rule in RULES)
    old_prompt = quality_tuning.build_translator_system(
        "", old_literary, "简体中文", source_text="Hello world.")
    assert quality_tuning.build_translator_system(
        "", rules, "简体中文", source_text="Hello world.") == old_prompt


PROJECT_STYLE = "保持第一人称叙述"


def _run_literary_project_style_pipeline(tmp_path, monkeypatch, *, style_rules,
                                         profile=None, target_lang="简体中文",
                                         source_lang="English"):
    sys.path.insert(0, str(ROOT / "tests"))
    from offline_provider import OfflineProvider

    captured = []
    offline = OfflineProvider()

    def llm(provider, api_key, model, system_prompt, user_prompt, *args, **kwargs):
        if "专业翻译人员" in (system_prompt or ""):
            captured.append((system_prompt or "", user_prompt or ""))
        return offline(provider, api_key, model, system_prompt, user_prompt,
                       *args, **kwargs)

    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(core, "call_llm", llm)
    monkeypatch.setattr(
        core, "_project_memory_injection",
        lambda state, target_lang=None: ([], PROJECT_STYLE, {}))
    if profile is not None:
        from folith import document_profile as doc_profile
        monkeypatch.setattr(
            doc_profile, "profile_document",
            lambda *args, **kwargs: (profile, []))
    job = "literary-project-style"
    state = core.new_job_state("story.md")
    state.update(target_lang=target_lang, source_lang=source_lang)
    core.save_source(job, b"Hello world.\n")
    core.save_job_state(job, state)
    result = core.run_job_pipeline(
        job, "story.md", core.load_source(job), provider="DeepSeek",
        api_key="k", model="m", target_lang=target_lang, auto_term=False,
        enable_report=False, translation_theory="", user_glossary=[],
        style_rules=style_rules, enable_review=False, enable_annotate=False,
        use_tm=False, enable_understanding=profile is not None,
        enable_source_cleanup=False, delivery_config={"deliver_report": False})
    assert captured, "pipeline did not capture a translation request"
    return result, "\n".join(captured[0])


def test_project_style_follows_the_five_rules_for_explicit_literary(
        tmp_path, monkeypatch):
    rules = style_profile.profile_to_rules(
        {"selected": "literary"}, target_lang="简体中文", source_lang="English")
    saved, prompt = _run_literary_project_style_pipeline(
        tmp_path, monkeypatch, style_rules=rules)
    assert BLOCK in prompt and all(rule in prompt for rule in RULES)
    assert BLOCK in saved["style_rules"]
    assert saved["style_rules"].index(BLOCK) < saved["style_rules"].index(PROJECT_STYLE)
    assert prompt.index(RULES[-1]) < prompt.index(PROJECT_STYLE)


def test_project_style_does_not_disable_the_five_rules_for_auto_literary(
        tmp_path, monkeypatch):
    saved, prompt = _run_literary_project_style_pipeline(
        tmp_path, monkeypatch, style_rules=DEFAULT_STYLE_RULES,
        profile={"domain": "文学", "genre": "长篇小说"})
    assert BLOCK in prompt and all(rule in prompt for rule in RULES)
    assert BLOCK in saved["style_rules"]
    assert saved["style_rules"].index(BLOCK) < saved["style_rules"].index(PROJECT_STYLE)
    assert prompt.index(RULES[-1]) < prompt.index(PROJECT_STYLE)


@pytest.mark.parametrize("profile,target_lang,source_lang", [
    ({"domain": "计算机科学", "genre": "学术专著"}, "简体中文", "English"),
    ({"domain": "计算机科学", "genre": "技术手册"}, "简体中文", "English"),
    ({"domain": "文学", "genre": "长篇小说"}, "繁體中文", "English"),
    ({"domain": "文学", "genre": "长篇小说"}, "简体中文", "Japanese"),
])
def test_project_style_with_default_rules_keeps_baseline_for_ineligible_auto_profile(
        tmp_path, monkeypatch, profile, target_lang, source_lang):
    saved, prompt = _run_literary_project_style_pipeline(
        tmp_path, monkeypatch, style_rules=DEFAULT_STYLE_RULES,
        profile=profile, target_lang=target_lang, source_lang=source_lang)
    expected = f"{PROJECT_STYLE}；{DEFAULT_STYLE_RULES}"
    assert saved["style_rules"] == expected
    assert style_profile.AUTO_STYLE_STATE_KEY not in saved
    assert BLOCK not in prompt and all(rule not in prompt for rule in RULES)
    assert expected in prompt


def test_cache_key_changes_when_the_five_rules_apply():
    old_rules = style_profile.profile_to_rules({"selected": "literary"})
    new_rules = style_profile.profile_to_rules(
        {"selected": "literary"}, target_lang="简体中文", source_lang="English")
    old_system = quality_tuning.build_translator_system(
        "", old_rules, "简体中文", source_text="Hello world.")
    new_system = quality_tuning.build_translator_system(
        "", new_rules, "简体中文", source_text="Hello world.")
    old_key = translation_cache.prompt_fingerprint(
        provider="p", model="m", system_prompt=old_system,
        user_prompt="Hello world.", temperature=0.5)
    new_key = translation_cache.prompt_fingerprint(
        provider="p", model="m", system_prompt=new_system,
        user_prompt="Hello world.", temperature=0.5)
    assert old_key != new_key
