"""#979 C3：新任务沿用项目里的翻译判断。"""
import copy

import pytest

import core
from folith import terminology
from folith.application import precedents
from folith.engine import projects

SOURCE = "The beacon was lit at dusk."


def _decisions(**card):
    return {"cards": {"c": {"member_keys": ["beacon"], "preferred_target": "灯塔",
                            "decided_at": "2026-12-25T01:00:00", **card}}}


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    created = projects.create_project("Demo", source_lang="en", target_lang="zh")
    states = {}
    monkeypatch.setattr(core, "load_job_state", lambda j: copy.deepcopy(states.get(j)))
    monkeypatch.setattr(core, "save_job_state", lambda j, s: states.__setitem__(j, copy.deepcopy(s)))
    monkeypatch.setattr(core, "_job_execution_alive", lambda j: False)

    def book(job, **extra):
        states[job] = {"project_id": created["project_id"], "filename": job,
                       "source_lang": "en", "target_lang": "zh",
                       "pairs": [{"source": SOURCE, "target": ""}], **extra}
        return states[job]

    book("book-1", concept_decisions=_decisions())
    projects.promote_job_to_project("book-1", state=states["book-1"])
    book("book-2")
    return states, book


def _prompt(state, glossary=()):
    selected, _ = terminology.select_glossary_for_segments(
        [SOURCE], list(glossary), segment_ids=[0], state=state)
    return terminology.glossary_block(selected, include_ids=False)


def test_looking_changes_nothing_and_adopting_reaches_the_prompt(world):
    states, _ = world
    before = copy.deepcopy(states["book-2"])
    found = precedents.matches_for_task("book-2")
    assert [(m["precedent"]["preferred_target"], m["segments"]) for m in found] == [("灯塔", [0])]
    assert states["book-2"] == before and _prompt(before) == ""
    precedents.adopt("book-2", found[0]["key"])
    assert "beacon -> 灯塔" in _prompt(states["book-2"])
    assert precedents.matches_for_task("book-2") == []


def test_an_adopted_judgment_is_not_promoted_again(world):
    states, _ = world
    precedents.adopt("book-2", precedents.matches_for_task("book-2")[0]["key"])
    project = projects.promote_job_to_project("book-2", state=states["book-2"])
    assert [e["source_job_id"] for e in project["concept_precedents"]] == ["book-1"]


def test_adopted_split_leaves_the_locked_section_but_not_the_glossary(world):
    states, book = world
    variants = [{"target": "灯塔", "context_cues": ["dusk"], "evidence_segments": [0]},
                {"target": "信标", "context_cues": ["signal"]}]
    book("book-3", concept_decisions=_decisions(
        preferred_target="", contextual_variants=variants))
    projects.promote_job_to_project("book-3", state=states["book-3"])
    split = next(m for m in precedents.matches_for_task("book-2")
                 if m["precedent"]["source_job_id"] == "book-3")
    glossary = [{"source": "beacon", "target": "灯塔", "status": "locked"}]
    original = copy.deepcopy(glossary)
    precedents.adopt("book-2", split["key"])
    text = _prompt(states["book-2"], glossary)
    assert "锁定术语" not in text and "倾向用「灯塔」" in text and glossary == original
    card = next(iter(states["book-2"]["concept_decisions"]["cards"].values()))
    assert all(not v.get("evidence_segments") for v in card["contextual_variants"])


def test_other_direction_and_running_tasks_are_refused(world, monkeypatch):
    states, book = world
    book("book-fr", target_lang="fr")
    assert precedents.matches_for_task("book-fr") == []
    key = precedents.matches_for_task("book-2")[0]["key"]
    monkeypatch.setattr(core, "_job_execution_alive", lambda j: True)
    with pytest.raises(ValueError):
        precedents.adopt("book-2", key)
    assert "concept_decisions" not in states["book-2"]
