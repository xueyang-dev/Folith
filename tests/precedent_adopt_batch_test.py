"""Project judgments batch adoption: all-or-nothing, one locked write."""
from __future__ import annotations

import copy

import pytest

import core
from folith import terminology
from folith.application import precedents
from folith.engine import projects

SOURCE = "The beacon lit the harbour at dusk."


def _decisions(member, target, **extra):
    return {"cards": {f"c-{member}": {
        "member_keys": [member], "preferred_target": target,
        "decided_at": "2026-12-25T01:00:00", **extra}}}


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    created = projects.create_project("Demo", source_lang="en", target_lang="zh")
    states = {}
    saves = []

    def load(job_id):
        return copy.deepcopy(states.get(job_id))

    def save(job_id, state):
        saves.append(job_id)
        states[job_id] = copy.deepcopy(state)

    monkeypatch.setattr(core, "load_job_state", load)
    monkeypatch.setattr(core, "save_job_state", save)
    monkeypatch.setattr(core, "_job_execution_alive", lambda _job: False)

    def book(job_id, member, target, **extra):
        states[job_id] = {
            "project_id": created["project_id"], "filename": job_id + ".docx",
            "source_lang": "en", "target_lang": "zh",
            "pairs": [{"source": SOURCE, "target": ""}],
            "concept_decisions": _decisions(member, target), **extra}
        return states[job_id]

    book("book-1", "beacon", "灯塔")
    projects.promote_job_to_project("book-1", state=states["book-1"])
    book("book-3", "harbour", "港口")
    projects.promote_job_to_project("book-3", state=states["book-3"])
    book("book-2", "beacon", "")
    states["book-2"].pop("concept_decisions")
    return states, saves, book, created["project_id"]


def _prompt(state):
    selected, _ = terminology.select_glossary_for_segments(
        [SOURCE], [], segment_ids=[0], state=state)
    return terminology.glossary_block(selected, include_ids=False)


def test_adopt_many_writes_all_selected_in_one_save_and_reaches_prompt(world):
    states, saves, _book, _pid = world
    found = precedents.matches_for_task("book-2")
    assert {m["precedent"]["preferred_target"] for m in found} == {"灯塔", "港口"}
    keys = [m["key"] for m in found]
    saves.clear()
    adopted = precedents.adopt_many("book-2", keys, target_lang="zh",
                                    source_lang="en")
    assert adopted == keys
    assert saves == ["book-2"]
    assert precedents.matches_for_task("book-2") == []
    prompt = _prompt(states["book-2"])
    assert "beacon -> 灯塔" in prompt and "harbour -> 港口" in prompt


def test_adopt_many_is_atomic_when_any_selected_judgment_conflicts(world, monkeypatch):
    states, saves, _book, pid = world
    monkeypatch.setattr(core, "_job_execution_alive", lambda _job: False)
    projects.set_project_term(pid, "harbour", "港务所")
    states["book-2"].pop("concept_decisions", None)
    found = precedents.matches_for_task("book-2")
    by_word = {m["precedent"]["member_keys"][0]: m for m in found}
    assert by_word["harbour"]["term_conflicts"] == [("harbour", "港务所")]
    before = copy.deepcopy(states["book-2"])
    saves.clear()
    with pytest.raises(precedents.AdoptError) as caught:
        precedents.adopt_many(
            "book-2", [by_word["beacon"]["key"], by_word["harbour"]["key"]],
            target_lang="zh", source_lang="en")
    assert caught.value.code == "term_conflict"
    assert caught.value.key == by_word["harbour"]["key"]
    assert saves == []
    assert states["book-2"] == before


def test_adopt_many_is_atomic_when_a_key_is_missing(world):
    states, saves, _book, _pid = world
    keys = [m["key"] for m in precedents.matches_for_task("book-2")]
    before = copy.deepcopy(states["book-2"])
    saves.clear()
    with pytest.raises(precedents.AdoptError) as caught:
        precedents.adopt_many("book-2", [keys[0], "pj-missing"],
                              target_lang="zh", source_lang="en")
    assert caught.value.code == "missing"
    assert caught.value.key == "pj-missing"
    assert saves == []
    assert states["book-2"] == before


def test_adopt_many_refuses_two_judgments_for_the_same_word(world):
    states, saves, book, _pid = world
    book("book-4", "beacon", "信标")
    projects.promote_job_to_project("book-4", state=states["book-4"])
    found = precedents.matches_for_task("book-2")
    assert len(found) == 3
    before = copy.deepcopy(states["book-2"])
    saves.clear()
    with pytest.raises(precedents.AdoptError) as caught:
        precedents.adopt_many("book-2", [m["key"] for m in found],
                              target_lang="zh", source_lang="en")
    assert caught.value.code == "duplicate_word"
    assert saves == []
    assert states["book-2"] == before


def test_adopt_many_reports_save_failure_without_partial_state(world, monkeypatch):
    states, saves, _book, _pid = world
    keys = [m["key"] for m in precedents.matches_for_task("book-2")]
    before = copy.deepcopy(states["book-2"])

    def broken(job_id, state):
        raise OSError("disk full")

    monkeypatch.setattr(core, "save_job_state", broken)
    with pytest.raises(precedents.AdoptError) as caught:
        precedents.adopt_many("book-2", keys, target_lang="zh", source_lang="en")
    assert caught.value.code == "save_failed"
    assert caught.value.key == keys[0]
    assert states["book-2"] == before


def test_adopt_many_respects_selected_languages(world):
    states, saves, _book, _pid = world
    keys = [m["key"] for m in precedents.matches_for_task("book-2")]
    # The task state is zh, but the preparation page currently shows ja:
    # the explicit language wins, and no zh judgment is adopted.
    with pytest.raises(precedents.AdoptError) as caught:
        precedents.adopt_many("book-2", keys, target_lang="ja", source_lang="en")
    assert caught.value.code == "missing"
    assert saves == []
    assert "concept_decisions" not in states["book-2"]


def test_adopt_many_refuses_running_task(world, monkeypatch):
    states, saves, _book, _pid = world
    keys = [m["key"] for m in precedents.matches_for_task("book-2")]
    monkeypatch.setattr(core, "_job_execution_alive", lambda _job: True)
    with pytest.raises(precedents.AdoptError) as caught:
        precedents.adopt_many("book-2", keys, target_lang="zh", source_lang="en")
    assert caught.value.code == "running"
    assert saves == []
