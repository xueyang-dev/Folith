"""学到的文风和单条停用怎样进入翻译提示词（#1223）。"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import core  # noqa: E402
from folith import context, project_style, project_style_assets, style_profile  # noqa: E402
from folith.application import learned_style_ops as ops, style_rule_ops as rules  # noqa: E402
from folith.engine import learned_style as engine  # noqa: E402
from folith.learned_style import prompt  # noqa: E402

BOOK = ("“灯还亮着，海上起雾了。”她说。\n\n他推开门，走到窗前，看了一眼海面，又把灯芯拨亮了些。\n\n"
        "“明早再来吧，那时雾就散了。”船长说。\n\n老人坐下来，点上烟，半天没有开口。\n\n") * 40
TASK = {"target_lang": "简体中文", "source_lang": "English"}


@pytest.fixture()
def pid(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path / "data")
    project = core.create_project("小说", source_lang="English", target_lang="简体中文")["project_id"]
    book = tmp_path / "旧译.txt"
    book.write_text(BOOK, encoding="utf-8")
    ops.add_sources(project, [ops.inspect_file(project, str(book))])
    return project


def _style(pid, **task):
    return core._project_memory_injection({"project_id": pid, **TASK, **task})[1]


def test_new_tasks_get_the_requirements_without_any_source_text(pid):
    text = _style(pid)
    assert prompt.HEADER in text and "优先用“说”" in text
    assert "灯芯" not in text and "起雾" not in text
    assert len(prompt.split(text)[1]) <= prompt.MAX_REQUIREMENT_CHARS
    assert _style(pid, target_lang="Français") == ""


def test_disabling_a_trait_or_a_source_or_everything_takes_it_out(pid):
    key = next(t["key"] for t in ops.view(pid)["traits"] if t["key"].startswith("zh.say"))
    ops.set_trait(pid, key, enabled=False)
    assert "优先用“说”" not in _style(pid)
    ops.set_trait(pid, key, enabled=True, requirement="引导词一律写“说道”。")
    assert "引导词一律写“说道”。" in _style(pid)
    rules.add_rule(pid, "长辈称“您”。")
    ops.set_enabled(pid, False)
    assert _style(pid) == "长辈称“您”。"
    ops.set_enabled(pid, True)
    ops.set_source_enabled(pid, ops.view(pid)["sources"][0]["id"], False)
    assert _style(pid) == "长辈称“您”。"


def test_learned_style_stays_last_in_every_merge(pid):
    rules.add_rule(pid, "长辈称“您”。")
    text = style_profile.merge_user_style_rules("通用要求", _style(pid))
    assert text.index("长辈称") < text.index("通用要求") < text.index(prompt.HEADER)
    literary = style_profile.merge_user_style_rules("基础。\n\n" + style_profile.LITERARY_ZH_BLOCK, _style(pid))
    assert literary.index(style_profile.LITERARY_ZH_BLOCK) < literary.index("长辈称") < literary.index(prompt.HEADER)
    guide = project_style.normalize_style_guide({"register": "克制"})
    resolved = project_style.effective_style_rules(
        {"style_rules": text, "project_memory": {"style_guide": guide}})
    assert resolved.index("【项目风格指南】") < resolved.index(prompt.HEADER)
    assert prompt.split(resolved)[1] == prompt.split(text)[1]


def test_a_full_rule_set_does_not_push_the_learned_style_out_of_the_request(pid):
    text = "规" * 1600 + "\n" + prompt.split(_style(pid))[1]
    packet = dict(document_profile={}, document_synopsis={}, section_digest={}, glossary_text="- a -> 甲",
                  previous_source=[], previous_target=[], next_source=[], current_batch=["x"], style_rules=text)
    body, _stats = context.render_context_packet_with_stats(
        context.compile_context_packet(**packet, context_budget_chars=12000))
    assert prompt.split(text)[1] in body and "- a -> 甲" in body
    small, _stats = context.render_context_packet_with_stats(
        context.compile_context_packet(**packet, context_budget_chars=5200))
    assert "- a -> 甲" in small


def test_reference_sentences_are_read_live_and_leave_with_the_source(pid):
    state = {"project_id": pid, **TASK}
    style = _style(pid)
    block = engine.reference_text(state, style)
    assert block.startswith(prompt.REFERENCE_HEADER) and len(block) <= prompt.MAX_REFERENCE_CHARS
    assert any(line[2:] in BOOK for line in block.splitlines()[2:])
    assert engine.reference_text(state, "任务开始时没有文风") == ""
    ops.remove_source(pid, ops.view(pid)["sources"][0]["id"])
    assert engine.reference_text(state, style) == ""


@pytest.mark.parametrize("legacy", [False, True])
def test_translate_batch_sends_the_reference_and_it_changes_the_request(legacy):
    # New tasks run on the older, tested prompt (legacy_policy) and must get it too.
    seen = []

    def fake(_provider, _key, _model, system, _user, **_kwargs):
        seen.append(system)
        return '["译文"]'
    for reference in ("", "【译者旧译参考】\n- 旧句"):
        core.translate_batch(["text"], [], [], "", "规则", "简体中文", "DeepSeek", "k", "m",
                             call_llm_fn=fake, style_reference=reference, legacy_policy=legacy)
    assert "旧句" not in seen[0] and seen[1].endswith("- 旧句")


def test_damaged_material_never_blocks_translation(pid):
    directory = core.OUTPUT_DIR / "projects" / pid / "style_sources"
    (directory / "index.json").write_text("{", encoding="utf-8")
    assert _style(pid) == ""


def test_single_rules_and_guide_fields_can_be_paused(pid):
    ops.set_enabled(pid, False)
    project = rules.add_rule(pid, "不用“进行”。")
    rule = project["style_rules"][0]
    with pytest.raises(ValueError, match="已经有"):
        rules.add_rule(pid, "不用“进行”。")
    project_style_assets.save(pid, {"register": "克制", "banned_words": ["予以"]})
    assert "不用“进行”" in _style(pid) and "克制" in _style(pid) and "予以" in _style(pid)
    rules.set_rule_enabled(pid, rule["rule_id"], False)
    rules.set_guide_field_enabled(pid, "banned_words", False)
    assert "进行" not in _style(pid) and "予以" not in _style(pid) and "克制" in _style(pid)
    meta = core._project_memory_injection({"project_id": pid, **TASK})[2]
    assert meta["style_guide"]["banned_words"] == []       # 确定性检查也不再报
    stored = core.load_project(pid)
    assert stored["style_guide"]["banned_words"] == ["予以"] and stored["style_rules"][0]["disabled"] is True
    edited = rules.edit_rule(pid, rule["rule_id"], "少用“进行”。")["style_rules"][0]
    assert edited["rule"] == "少用“进行”。" and edited["disabled"]
    rules.set_rule_enabled(pid, rule["rule_id"], True)
    assert "少用“进行”。" in _style(pid)


def test_rules_that_do_not_fit_are_refused_but_paused_ones_do_not_count(pid):
    first = rules.add_rule(pid, "甲" * 900)["style_rules"][0]["rule_id"]
    with pytest.raises(ValueError, match="1,200"):
        rules.add_rule(pid, "乙" * 400)
    rules.set_rule_enabled(pid, first, False)
    rules.add_rule(pid, "乙" * 400)
    with pytest.raises(ValueError, match="1,200"):
        rules.set_rule_enabled(pid, first, True)
