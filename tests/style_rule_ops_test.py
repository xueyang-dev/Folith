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
