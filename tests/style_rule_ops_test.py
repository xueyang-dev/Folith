"""#478 D2：风格规则候选由人确认后进入项目。"""
import pytest

import core
from folith import project as project_core
from folith.application import style_rule_ops as ops
from folith.engine import projects


@pytest.fixture
def task(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    created = projects.create_project("Demo")
    pairs = [{"target": f"请问你{x}吗？", "human_edited": True,
              "_translation_edit_restore": {"target": f"请问您{x}吗？"}}
             for x in ("来了", "吃了", "看过")]
    state = {"project_id": created["project_id"], "filename": "book.txt", "pairs": pairs}
    monkeypatch.setattr(core, "load_job_state", lambda job_id: state)
    return created["project_id"]


def _project(pid):
    return projects.load_project(pid)


def _rules(pid):
    return project_core.injection_for(_project(pid))["style_rules"]


def _confirm(key_candidate, text="称呼读者用“你”。", actor_type="human"):
    return ops.confirm_candidate("job-1", key_candidate[1], text, "译者",
                                 actor_type=actor_type)


def test_nothing_reaches_prompts_until_a_human_confirms(task):
    found = ops.candidates_for_task("job-1")
    assert len(found) == 1 and _rules(task) == ""
    with pytest.raises(ValueError):
        _confirm(found[0], actor_type="model")
    assert _rules(task) == ""
    _confirm(found[0])
    assert "称呼读者用“你”。" in _rules(task)
    rule = _project(task)["style_rules"][0]
    assert [s["index"] for s in rule["source_segments"]] == [0, 1, 2]
    assert ops.candidates_for_task("job-1") == []


def test_removed_and_dismissed_candidates_do_not_return(task):
    found = ops.candidates_for_task("job-1")
    _confirm(found[0])
    ops.remove_rule(task, _project(task)["style_rules"][0]["rule_id"])
    assert _rules(task) == "" and ops.candidates_for_task("job-1") == []


def test_dismissing_writes_no_rule(task):
    ops.dismiss_candidate("job-1", ops.candidates_for_task("job-1")[0][1])
    assert _rules(task) == "" and ops.candidates_for_task("job-1") == []


def test_a_rule_that_does_not_fit_is_refused(task):
    found = ops.candidates_for_task("job-1")
    with pytest.raises(ValueError, match="1,200"):
        _confirm(found[0], "长" * 1300)
    assert _project(task)["style_rules"] == []
    assert ops.candidates_for_task("job-1")


def test_confirming_rule_refuses_when_rules_plus_style_guide_exceed_budget(
    task, monkeypatch,
):
    from folith import project_style_assets

    guide = project_style_assets.save(task, {
        "register": "正式、克制",
        "punctuation": "全角中文标点",
        "banned_words": ["进行"],
        "free_notes": "规" * 500,
    })
    first_pairs = [{"target": f"请问你{x}吗？", "human_edited": True,
                    "_translation_edit_restore": {"target": f"请问您{x}吗？"}}
                   for x in ("来了", "吃了", "看过")]
    second_pairs = [{"target": f"他说「{x}」。", "human_edited": True,
                     "_translation_edit_restore": {"target": f"他说\"{x}\"。"}}
                    for x in ("好", "不", "走")]
    state = {"project_id": task, "filename": "book.txt", "pairs": first_pairs}
    monkeypatch.setattr(core, "load_job_state", lambda job_id: state)

    first = ops.candidates_for_task("job-1")[0]
    _confirm(first, "称呼读者用“你”。")
    before = _project(task)
    before_prompt = _rules(task)
    assert "称呼读者用“你”。" in before_prompt
    assert "【项目风格指南】" in before_prompt
    assert "已截断" not in before_prompt

    state["pairs"] = second_pairs
    second = ops.candidates_for_task("job-1")[0]
    # Rule alone fits well within 1,200 chars, but combined with the style guide it overflows.
    with pytest.raises(ValueError, match="风格指南.*1,200|1,200.*风格指南"):
        _confirm(second, "引" * 600)

    after = _project(task)
    assert after["style_guide"] == guide
    assert after["style_rules"] == before["style_rules"]
    assert _rules(task) == before_prompt
    assert "已截断" not in _rules(task)
    assert ops.candidates_for_task("job-1")


def test_confirming_rule_refuses_when_existing_guide_already_exceeds_budget(task):
    from folith import project_style_assets

    guide = project_style_assets.save(task, {"free_notes": "规" * 1300})
    found = ops.candidates_for_task("job-1")
    with pytest.raises(ValueError, match="1,200"):
        _confirm(found[0], "称呼读者用“你”。")
    after = _project(task)
    assert after["style_guide"] == guide
    assert after["style_rules"] == []
    assert ops.candidates_for_task("job-1")


def test_confirming_rule_from_incompatible_direction_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    created = projects.create_project("ZhProj", source_lang="en", target_lang="zh")
    pid = created["project_id"]
    pairs = [{"target": f"Il dit « {x} ».", "human_edited": True,
              "_translation_edit_restore": {"target": f'Il dit "{x}".'}}
             for x in ("oui", "non", "merci")]
    state_fr = {"project_id": pid, "filename": "fr.txt",
                "source_lang": "en", "target_lang": "fr", "pairs": pairs}
    monkeypatch.setattr(core, "load_job_state", lambda job_id: state_fr)

    found = ops.candidates_for_task("job-fr")
    assert found
    path = project_core.project_path(tmp_path, pid)
    before_bytes = path.read_bytes()
    with pytest.raises(ValueError, match="语言方向"):
        _confirm(found[0], "法语使用书名号 « »。")
    assert path.read_bytes() == before_bytes
    assert _project(pid)["style_rules"] == []


def test_hitting_40_rule_limit_with_style_guide_reports_count_not_chars(task):
    from folith import project_style_assets

    project_style_assets.save(task, {"register": "正式"})
    project = _project(task)
    project["style_rules"] = [
        {"rule_id": f"s-{i:02d}", "rule": f"r{i:02d}", "status": "confirmed"}
        for i in range(project_core.DEFAULT_STYLE_RULE_LIMIT)
    ]
    projects.save_project(project)
    found = ops.candidates_for_task("job-1")
    with pytest.raises(ValueError, match="40 条") as exc_info:
        _confirm(found[0], "称呼用你。")
    assert "字符" not in str(exc_info.value)
    assert len(_project(task)["style_rules"]) == project_core.DEFAULT_STYLE_RULE_LIMIT
