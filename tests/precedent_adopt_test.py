"""#979 C3：新任务沿用项目里的翻译判断。"""
import copy
import threading

import pytest

import core
from folith import terminology
from folith.application import precedents
from folith.engine import projects
from folith.engine.locks import _serialized_job_mutation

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


def test_an_edit_made_while_adopting_is_not_lost(world, monkeypatch):
    states, _ = world

    @_serialized_job_mutation
    def edit(job_id):
        state = core.load_job_state(job_id)
        state["pairs"][0]["target"] = "黄昏时分点亮。"
        core.save_job_state(job_id, state)

    other = threading.Thread(target=edit, args=("book-2",))
    real = core._invalidate_final_delivery_state

    def while_adopting(state):
        other.start()
        other.join(0.5)  # 锁住时它只能等
        real(state)

    key = precedents.matches_for_task("book-2")[0]["key"]
    monkeypatch.setattr(core, "_invalidate_final_delivery_state", while_adopting)
    precedents.adopt("book-2", key)
    other.join(10)
    assert states["book-2"]["pairs"][0]["target"] == "黄昏时分点亮。"
    assert states["book-2"]["concept_decisions"]["cards"]


@pytest.mark.parametrize("from_task", [True, False])
def test_a_conflicting_locked_term_refuses_and_writes_nothing(world, from_task):
    states, _ = world
    term = {"source": "beacon", "target": "信标", "status": "locked"}
    if from_task:
        states["book-2"]["glossary"] = [term]
    else:  # 任务还没有术语表：开跑时会注入项目的
        project = projects.load_project(states["book-2"]["project_id"])
        projects.set_project_term(project["project_id"], "beacon", "信标")
    before = copy.deepcopy(states["book-2"])
    found = precedents.matches_for_task("book-2")[0]
    assert found["term_conflicts"] == [("beacon", "信标")]
    with pytest.raises(ValueError, match="锁定为 信标"):
        precedents.adopt("book-2", found["key"])
    assert states["book-2"] == before


@pytest.mark.parametrize("from_task", [True, False])
@pytest.mark.parametrize("locked_target", ["灯塔", "烽火"])
def test_split_judgment_with_locked_term_refuses_and_writes_nothing(
    world, from_task, locked_target,
):
    states, book = world
    variants = [{"target": "灯塔", "context_cues": ["dusk"], "evidence_segments": [0]},
                {"target": "信标", "context_cues": ["signal"]}]
    book("book-3", concept_decisions=_decisions(
        member_keys=["beacon", "beacons"],
        preferred_target="", contextual_variants=variants))
    projects.promote_job_to_project("book-3", state=states["book-3"])
    project_id = states["book-2"]["project_id"]
    if from_task:
        states["book-2"]["glossary"] = [
            {"source": "beacon", "target": locked_target, "status": "locked"}]
    else:
        projects.set_project_term(project_id, "beacon", locked_target)
    before_state = copy.deepcopy(states["book-2"])
    before_project = copy.deepcopy(projects.load_project(project_id))

    split = next(m for m in precedents.matches_for_task("book-2")
                 if m["precedent"]["source_job_id"] == "book-3")
    assert split["term_conflicts"] == [("beacon", locked_target)]
    with pytest.raises(ValueError, match=f"锁定为 {locked_target}"):
        precedents.adopt("book-2", split["key"])
    assert states["book-2"] == before_state
    assert projects.load_project(project_id)["glossary"] == before_project["glossary"]


def test_split_judgment_with_locked_preserve_term_refuses(world):
    states, book = world
    variants = [{"target": "灯塔", "context_cues": ["dusk"]},
                {"target": "信标", "context_cues": ["signal"]}]
    book("book-3", concept_decisions=_decisions(
        preferred_target="", contextual_variants=variants))
    projects.promote_job_to_project("book-3", state=states["book-3"])
    states["book-2"]["glossary"] = [
        {"source": "beacon", "target": "", "status": "locked", "behavior": "preserve"}]
    before_state = copy.deepcopy(states["book-2"])
    split = next(m for m in precedents.matches_for_task("book-2")
                 if m["precedent"]["source_job_id"] == "book-3")
    assert split["term_conflicts"] == [("beacon", "保留原文")]
    with pytest.raises(ValueError, match="保留原文"):
        precedents.adopt("book-2", split["key"])
    assert states["book-2"] == before_state


def test_judgments_stay_within_their_language_direction(world):
    states, book = world
    project_id = states["book-2"]["project_id"]
    project = projects.load_project(project_id)
    project.update(source_lang="", target_lang="")
    projects.save_project(project)
    book("book-fr", target_lang="fr")
    assert precedents.matches_for_task("book-fr") == []
    assert precedents.matches_for_task("book-2")
    project = projects.load_project(project_id)
    saved = project["concept_precedents"][0]
    assert (saved["source_lang"], saved["target_lang"]) == ("en", "zh")
    saved.update(source_lang="", target_lang="")  # 旧记录没有语言
    projects.save_project(project)
    assert precedents.matches_for_task("book-fr")


def test_unknown_target_lang_refuses_directed_judgment_but_setup_selection_allows_adopt(world):
    states, book = world
    project_id = states["book-2"]["project_id"]
    project = projects.load_project(project_id)
    project.update(source_lang="", target_lang="")
    projects.save_project(project)

    # Unstarted task whose state has no target_lang yet: must NOT adopt en->zh blindly.
    book("book-unset", source_lang="en", target_lang="")
    assert precedents.matches_for_task("book-unset") == []
    book2_key = precedents.matches_for_task("book-2")[0]["key"]
    with pytest.raises(ValueError):
        precedents.adopt("book-unset", book2_key)
    assert "concept_decisions" not in states["book-unset"]

    # Setup page selected zh (not started yet, same direction) -> CAN list and adopt.
    found = precedents.matches_for_task("book-unset", target_lang="zh")
    assert len(found) == 1
    precedents.adopt("book-unset", found[0]["key"], target_lang="zh")
    assert "beacon -> 灯塔" in _prompt(states["book-unset"])

    # Setup page selected fr (different direction) -> refused even if state had zh.
    assert precedents.matches_for_task("book-2", target_lang="fr") == []
    with pytest.raises(ValueError):
        precedents.adopt("book-2", book2_key, target_lang="fr")


def test_locked_preserve_term_allows_unified_judgment_equal_to_source(world):
    states, book = world
    book("book-keep", concept_decisions=_decisions(preferred_target="beacon"))
    projects.promote_job_to_project("book-keep", state=states["book-keep"])
    states["book-2"]["glossary"] = [
        {"source": "beacon", "target": "", "status": "locked", "behavior": "preserve"}]
    matches = precedents.matches_for_task("book-2")
    same_as_source = next(m for m in matches
                          if m["precedent"]["source_job_id"] == "book-keep")
    translated = next(m for m in matches
                      if m["precedent"]["source_job_id"] == "book-1")
    assert same_as_source["term_conflicts"] == []
    assert translated["term_conflicts"] == [("beacon", "保留原文")]
    precedents.adopt("book-2", same_as_source["key"])
    assert states["book-2"]["concept_decisions"]["cards"]


def test_adopt_serializes_with_concurrent_project_term_lock(world, monkeypatch):
    states, _ = world
    project_id = states["book-2"]["project_id"]
    key = precedents.matches_for_task("book-2")[0]["key"]

    # Case 1: adopt holds project_mutation_lock -> job_state_mutation_lock, so a
    # concurrent set_project_term cannot interleave mid-adopt.
    other = threading.Thread(
        target=projects.set_project_term, args=(project_id, "beacon", "信标"))
    real = core._invalidate_final_delivery_state
    waited = []

    def while_adopting(state):
        other.start()
        other.join(0.3)
        waited.append(other.is_alive())
        real(state)

    monkeypatch.setattr(core, "_invalidate_final_delivery_state", while_adopting)
    precedents.adopt("book-2", key)
    other.join(10)
    monkeypatch.setattr(core, "_invalidate_final_delivery_state", real)
    assert waited == [True]
    assert states["book-2"]["concept_decisions"]["cards"]

    # Case 2: set_project_term holds project_mutation_lock first -> adopt waits,
    # then sees the newly locked term under the lock and refuses cleanly.
    states["book-2"].pop("concept_decisions", None)
    projects.remove_project_term(project_id, "beacon")
    entered = threading.Event()
    release = threading.Event()

    def lock_first():
        with projects.project_mutation_lock(project_id):
            entered.set()
            release.wait(timeout=5)
            projects.set_project_term(project_id, "beacon", "信标")

    t = threading.Thread(target=lock_first)
    t.start()
    assert entered.wait(timeout=5)
    err = []

    def try_adopt():
        try:
            precedents.adopt("book-2", key)
        except ValueError as exc:
            err.append(str(exc))

    adopter = threading.Thread(target=try_adopt)
    adopter.start()
    adopter.join(0.2)
    assert adopter.is_alive()
    release.set()
    t.join(10)
    adopter.join(10)
    assert err and "锁定为 信标" in err[0]
    assert "concept_decisions" not in states["book-2"]
