"""Renaming a preferred term must not over-block or leave a blocked backlog.

Covers the 0.9.0 film findings (#487 follow-up): conforming translations are
not stale, true old renderings never escape, alias matches covered by a more
specific glossary entry are ignored, review passes clear the stale gate,
the review workbench groups stale rows into one term card, and the
consistency report names the stale term.
"""
from __future__ import annotations

import pytest

import core
from folith import consistency_report
from folith import models
from folith import terminology
from folith import workbench_view
from folith import workspace_presentation
from folith.storage import job_repository as repo


@pytest.fixture(autouse=True)
def _isolated_output(tmp_path, monkeypatch):
    output = tmp_path / "data"
    output.mkdir()
    monkeypatch.setattr(core, "OUTPUT_DIR", output)
    monkeypatch.setenv("FOLITH_OUTPUT_DIR", str(output))
    monkeypatch.setenv("FOLITH_DESKTOP_DATA_DIR", str(output))
    repo.invalidate_cache()
    yield output
    repo.invalidate_cache()


def _entry(source, preferred, *, entry_id, status="locked",
           aliases=(), forbidden=()):
    return models.normalize_glossary_entry({
        "id": entry_id,
        "source": source,
        "target": preferred,
        "preferred": preferred,
        "status": status,
        "behavior": "translate",
        "scope": "document",
        "source_aliases": list(aliases),
        "forbidden": list(forbidden),
    })


def _seed_rename(job_id, old_entries, new_entries, pairs, *,
                 target_lang="简体中文"):
    old_hash = models.glossary_hash(old_entries)
    old_frozen = {
        "version": 1,
        "glossary_hash": old_hash,
        "entries": old_entries,
        "frozen_at": "2026-12-23T00:00:00+00:00",
        "frozen_by": "test",
    }
    state = core.new_job_state("rename.docx")
    state.update({
        "p1_done": True,
        "p2_done": True,
        "target_lang": target_lang,
        "use_tm": False,
        "paras": [str(pair.get("source") or "") for pair in pairs],
        "pairs": [dict(pair, glossary_hash_used=old_hash)
                  for pair in pairs],
        "glossary": list(old_entries),
        "glossary_frozen": old_frozen,
        "glossary_versions": [old_frozen],
        "findings": [],
        "review_evidence": [],
    })
    core.save_job_state(job_id, state)
    after = core.freeze_glossary(job_id, entries=list(new_entries),
                                 frozen_by="test")
    return core.load_job_state(job_id) if after is None else after


def _stale_indexes(state):
    return [index for index, pair in enumerate(state.get("pairs") or [])
            if pair.get("stale_due_to_glossary")]


def _stale_findings(state):
    return [item for item in state.get("findings") or []
            if item.get("type") == "glossary_stale"
            and not item.get("resolved")]


def test_rename_keeps_old_remnants_stale_and_clears_already_conforming():
    old = _entry("Lycidas", "吕西达斯", entry_id="term-lycidas")
    new = _entry("Lycidas", "利西达斯", entry_id="term-lycidas")
    pairs = [
        # 0: old rendering remains
        {"source": "Lycidas appears.", "target": "吕西达斯出现。",
         "glossary_entry_ids": ["term-lycidas"]},
        # 1: already uses the new rendering; a previous review stays valid
        {"source": "Lycidas sings.", "target": "利西达斯歌唱。",
         "glossary_entry_ids": ["term-lycidas"],
         "reviewed": True, "review_status": "reviewed_clean",
         "accepted_target": "利西达斯歌唱。", "target_provenance": "reviewed"},
        # 2: old and new in the same segment -> still stale
        {"source": "Lycidas mixed.", "target": "利西达斯与吕西达斯并存。",
         "glossary_entry_ids": ["term-lycidas"]},
        # 3: locked/readonly segment with the old rendering -> still stale
        {"source": "Lycidas locked.", "target": "吕西达斯锁定。",
         "glossary_entry_ids": ["term-lycidas"],
         "readonly": True, "user_locked": True},
        # 4: human-edited segment with the old rendering -> still stale
        {"source": "Lycidas edited.", "target": "吕西达斯改写。",
         "glossary_entry_ids": ["term-lycidas"],
         "human_edited": True, "target_provenance": "human_edit"},
        # 5: neither old nor new -> cannot prove compliance, keep blocking
        {"source": "Lycidas unclear.", "target": "无关译文。",
         "glossary_entry_ids": ["term-lycidas"]},
        # 6: unrelated segment does not depend on the changed term
        {"source": "Other line.", "target": "另一行。",
         "glossary_entry_ids": []},
    ]
    state = _seed_rename("rename-core", [old], [new], pairs)

    assert _stale_indexes(state) == [0, 2, 3, 4, 5]
    assert state["pairs"][1]["reviewed"] is True
    assert state["pairs"][1].get("stale_due_to_glossary") is not True
    assert state["pairs"][0]["reviewed"] is False

    findings = _stale_findings(state)
    assert sorted(item["segment_index"] for item in findings) == [0, 2, 3, 4, 5]
    for item in findings:
        assert item["entry_id"] == "term-lycidas"
        assert item["source"] == "Lycidas"
        assert item["preferred_target"] == "利西达斯"
        assert item["previous_target"] == "吕西达斯"
        assert item["severity"] == "blocking"
    old_hash = state["glossary_versions"][0]["glossary_hash"]
    changes = terminology.glossary_changes_since(state, old_hash)
    assert terminology.glossary_changes_affect_segments(state, changes, [0])
    assert not terminology.glossary_changes_affect_segments(state, changes, [1])
    assert terminology.glossary_changes_affect_segments(state, changes, [2])


@pytest.mark.parametrize("old_target,new_target,target,expected_stale", [
    # old is a substring of new: the old span is inside the new preferred span
    ("卡", "卡夫卡", "他是卡夫卡。", False),
    ("小卡", "卡", "这是小卡。", True),
    # new is a substring of old: using new as proof would miss the old form
    ("卡夫卡", "卡", "他是卡夫卡。", True),
    ("小卡", "卡", "这是卡。", False),
    # old and new both appear separately: old remnant remains
    ("卡", "卡夫卡", "卡夫卡与卡同时出现。", True),
])
def test_rename_handles_new_old_targets_that_are_substrings(
        old_target, new_target, target, expected_stale):
    old = _entry("Name", old_target, entry_id="term-name")
    new = _entry("Name", new_target, entry_id="term-name")
    state = _seed_rename(
        "rename-substring",
        [old], [new],
        [{"source": "Name here.", "target": target,
          "glossary_entry_ids": ["term-name"]}],
    )
    assert _stale_indexes(state) == ([0] if expected_stale else [])
    if expected_stale:
        assert _stale_findings(state)
    else:
        assert not _stale_findings(state)


def test_alias_match_covered_by_more_specific_entry_is_not_attributed():
    old_miss = _entry("Miss Bennet", "贝内特小姐", entry_id="miss",
                      aliases=["Bennet"])
    old_mr = _entry("Mr. Bennet", "贝内特先生", entry_id="mr")
    old_mrs = _entry("Mrs. Bennet", "贝内特太太", entry_id="mrs")
    new_miss = _entry("Miss Bennet", "班纳特小姐", entry_id="miss",
                      aliases=["Bennet"])
    entries_old = [old_miss, old_mr, old_mrs]
    entries_new = [new_miss, old_mr, old_mrs]
    pairs = [
        {"source": "Miss Bennet arrived.", "target": "贝内特小姐到了。",
         "glossary_entry_ids": ["miss"]},
        # Mr/Mrs are covered by their own, more specific entries; the bare
        # "Bennet" alias must not pull them into the Miss Bennet rename.
        {"source": "Mr. Bennet spoke.", "target": "贝内特先生说。",
         "glossary_entry_ids": ["miss", "mr"]},
        {"source": "Mrs. Bennet replied.", "target": "贝内特太太回答。",
         "glossary_entry_ids": ["miss", "mrs"]},
        {"source": "Mr. Bennet met Miss Bennet.",
         "target": "贝内特先生遇见贝内特小姐。",
         "glossary_entry_ids": ["miss", "mr"]},
        # A standalone Bennet is still covered by the alias.
        {"source": "Bennet arrived alone.", "target": "贝内特小姐独自来了。",
         "glossary_entry_ids": ["miss"]},
    ]
    state = _seed_rename("rename-alias", entries_old, entries_new, pairs)
    assert _stale_indexes(state) == [0, 3, 4]

    # Glossary selection uses the same coverage rule for future translations.
    selected, injected = terminology.select_glossary_for_segments(
        ["Mr. Bennet spoke."], entries_old)
    assert "miss" not in injected and "mr" in injected
    assert all(item["id"] != "miss" for item in selected)

    selected, injected = terminology.select_glossary_for_segments(
        ["Bennet arrived alone."], entries_old)
    assert "miss" in injected
    assert any(item["id"] == "miss" for item in selected)

    # Impact counts use the same rule rather than inflating the alias term.
    rows = {row["id"]: row for row in workspace_presentation.term_rows({
        "glossary": entries_old,
        "pairs": pairs,
        "paras": [pair["source"] for pair in pairs],
        "entity_registry": [],
    })}
    assert rows["miss"]["occurrences"] == [0, 3, 4]
    assert rows["mr"]["occurrences"] == [1, 3]
    assert rows["mrs"]["occurrences"] == [2]
    impact = workspace_presentation.term_impact(
        old_miss, "贝内特小姐", pairs, entries=entries_old)
    assert [item["index"] for item in impact["segments"]] == [0, 3, 4]
    assert terminology.check_glossary_compliance(
        "Mr. Bennet spoke.", "贝内特先生说话。", entries_new,
        segment_id=1) == []
    assert terminology.detect_glossary_conflicts(
        [{"source": "Mr. Bennet spoke.", "target": "贝内特先生说话。"}],
        entries_new) == []
    compiled_old = terminology.compiled_glossary(entries_old)
    assert not terminology.entry_source_hit(
        old_miss, "Mr. Bennet spoke.", compiled_old)
    assert terminology.entry_source_hit(
        old_miss, "Bennet arrived alone.", compiled_old)


def test_rename_stale_rows_merge_into_one_term_card():
    old = _entry("Lycidas", "吕西达斯", entry_id="term-lycidas")
    new = _entry("Lycidas", "利西达斯", entry_id="term-lycidas")
    pairs = [
        {"source": f"Lycidas stanza {index}.", "target": "吕西达斯诗节。",
         "glossary_entry_ids": ["term-lycidas"]}
        for index in range(3)
    ]
    state = _seed_rename("rename-card", [old], [new], pairs)
    view = workbench_view.review_workbench_view(state)
    cards = [item for item in view["queue_items"] if item.get("term_card")]
    assert len(cards) == 1
    card = cards[0]
    assert card["term_entry_id"] == "term-lycidas"
    assert card["term_source"] == "Lycidas"
    assert card["term_target"] == "利西达斯"
    assert card["term_previous_target"] == "吕西达斯"
    assert card["term_segment_total"] == 3
    assert card["affected_segment_ids"] == [0, 1, 2]
    assert len(card["finding_ids"]) == 3
    assert [row["uses_frozen"] for row in card["term_segments"]] == [
        False, False, False]
    # One confirmation on that card resolves every grouped stale finding.
    confirmed = core.mark_findings_resolved(
        "rename-card", [card["finding_id"]], "human_fixed",
        note="已统一新译名")
    assert not _stale_findings(confirmed)
    assert not [
        item for item in workbench_view.review_workbench_view(
            confirmed)["queue_items"]
        if item.get("term_card")
    ]


def test_review_pass_clears_stale_gate_but_old_rendering_stays_blocked():
    old = _entry("Lycidas", "吕西达斯", entry_id="term-lycidas")
    new = _entry("Lycidas", "利西达斯", entry_id="term-lycidas")
    pairs = [
        {"source": "Lycidas appears.", "target": "吕西达斯出现。",
         "glossary_entry_ids": ["term-lycidas"]},
        {"source": "Lycidas sings.", "target": "吕西达斯歌唱。",
         "glossary_entry_ids": ["term-lycidas"]},
    ]
    state = _seed_rename("rename-review", [old], [new], pairs)
    assert _stale_indexes(state) == [0, 1]

    # Fix only segment 1 to the current preferred rendering, leave 0 old.
    core.save_translation_edit("rename-review", 1, "利西达斯歌唱。", actor="user")
    before = core.load_job_state("rename-review")
    assert before["pairs"][1].get("stale_due_to_glossary") is True

    def clean_reviewer(*_args, **_kwargs):
        return "[]"

    reviewed, result = core.review_translation_segments(
        "rename-review", [0, 1], "p", "k", "m", "简体中文",
        call_llm_fn=clean_reviewer)
    assert result["reviewed_segment_ids"] == [1]
    assert result["failed_segment_ids"] == []
    assert reviewed["pairs"][1]["reviewed"] is True
    assert reviewed["pairs"][1].get("stale_due_to_glossary") is not True
    assert reviewed["pairs"][0].get("stale_due_to_glossary") is True
    assert reviewed["pairs"][0]["reviewed"] is False
    assert [item["segment_index"] for item in _stale_findings(reviewed)] == [0]
    # The conforming reviewed segment no longer blocks delivery.
    assert reviewed["pairs"][1].get("reviewed") is True


def test_consistency_report_names_the_glossary_stale_term():
    old = _entry("Lycidas", "吕西达斯", entry_id="term-lycidas")
    new = _entry("Lycidas", "利西达斯", entry_id="term-lycidas")
    state = _seed_rename(
        "rename-report", [old], [new],
        [{"source": "Lycidas appears.", "target": "吕西达斯出现。",
          "glossary_entry_ids": ["term-lycidas"]}],
    )
    report = consistency_report.build_report(state, job_id="rename-report")
    stale_conflicts = [
        item for item in report["conflicts"]
        if any("glossary_stale" in str(fid) for fid in item.get("finding_ids") or [])
        or "glossary_stale" in str(item.get("kind") or "")
        or item.get("source") == "Lycidas"
    ]
    assert stale_conflicts, report
    conflict = stale_conflicts[0]
    assert conflict["source"] == "Lycidas"
    assert conflict["preferred_target"] == "利西达斯"
    markdown = consistency_report.render_markdown(report)
    assert "术语「Lycidas」" in markdown
    assert "术语「」" not in markdown
