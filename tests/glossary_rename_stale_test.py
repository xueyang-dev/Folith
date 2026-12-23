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
           aliases=(), forbidden=(), behavior="translate"):
    return models.normalize_glossary_entry({
        "id": entry_id,
        "source": source,
        "target": preferred,
        "preferred": preferred,
        "status": status,
        "behavior": behavior,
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
    # A matcher alone cannot know entry statuses, so it must not guess coverage.
    assert terminology.entry_source_hit(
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
    assert card["term_not_using_target_total"] == 3
    assert [row["uses_frozen"] for row in card["term_segments"]] == [
        False, False, False]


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


# ---------------- OC-402 rework: independent constraints, history, scope ----

def test_same_update_rename_and_new_locked_term_keep_both_blocking():
    from folith.engine import glossary_ops

    old_a = _entry("Lycidas", "吕西达斯", entry_id="ly")
    old_b = _entry("Orpheus", "奥菲斯", entry_id="or", status="provisional")
    new_a = _entry("Lycidas", "利西达斯", entry_id="ly")
    new_b = _entry("Orpheus", "俄耳甫斯", entry_id="or", status="locked")
    pairs = [{
        "source": "Lycidas met Orpheus.", "target": "利西达斯遇见奥菲斯。",
        # Only A was injected before this update; B is newly enforced now.
        "glossary_entry_ids": ["ly"],
    }]
    state = _seed_rename("same-update-both", [old_a, old_b],
                         [new_a, new_b], pairs)
    assert _stale_indexes(state) == [0]
    # Even a (possibly erroneous) reviewed=True must not clear B's blockage.
    state["pairs"][0]["reviewed"] = True
    glossary_ops._clear_reviewed_glossary_staleness(state)
    assert state["pairs"][0].get("stale_due_to_glossary") is True
    assert _stale_findings(state)


def test_consecutive_renames_keep_intermediate_old_rendering_stale():
    v1 = _entry("Lycidas", "吕西达斯", entry_id="ly")
    v2 = _entry("Lycidas", "利希达斯", entry_id="ly")
    v3 = _entry("Lycidas", "丽西达斯", entry_id="ly")
    pairs = [
        {"source": "Lycidas appears.", "target": "丽西达斯与利希达斯。",
         "glossary_entry_ids": ["ly"]},
        {"source": "Lycidas sings.", "target": "丽西达斯歌唱。",
         "glossary_entry_ids": ["ly"]},
    ]
    state = _seed_rename("rename-chain", [v1], [v2], pairs)
    # Keep pair 0 on v1 (its translated version) then freeze v3.
    state = core.load_job_state("rename-chain")
    pair = state["pairs"][0]
    pair["glossary_hash_used"] = state["glossary_versions"][0]["glossary_hash"]
    state["pairs"][1]["glossary_hash_used"] = state["glossary_versions"][0]["glossary_hash"]
    core.save_job_state("rename-chain", state)
    core.freeze_glossary("rename-chain", entries=[v3], frozen_by="test")
    final = core.load_job_state("rename-chain")
    assert _stale_indexes(final) == [0]
    assert _stale_findings(final)


def test_mark_findings_only_resolves_explicit_ids_not_whole_term_card():
    old = _entry("Lycidas", "吕西达斯", entry_id="term-lycidas")
    new = _entry("Lycidas", "利西达斯", entry_id="term-lycidas")
    pairs = [
        {"source": f"Lycidas stanza {index}.", "target": "吕西达斯诗节。",
         "glossary_entry_ids": ["term-lycidas"]}
        for index in range(3)
    ]
    state = _seed_rename("rename-card-scope", [old], [new], pairs)
    view = workbench_view.review_workbench_view(state)
    card = next(item for item in view["queue_items"] if item.get("term_card"))
    assert len(card["finding_ids"]) == 3
    one = core.mark_findings_resolved(
        "rename-card-scope", [card["finding_ids"][0]], "human_fixed",
        note="仅确认一段")
    assert len(_stale_findings(one)) == 2, "one id must only resolve one segment"
    resolved = {f.get("segment_index") for f in one["findings"]
                if f.get("type") == "glossary_stale" and f.get("resolved")}
    assert len(resolved) == 1
    all_resolved = core.mark_findings_resolved(
        "rename-card-scope", card["finding_ids"], "human_fixed",
        note="整张术语卡确认")
    assert not _stale_findings(all_resolved)


def test_rejected_entry_does_not_cover_alias():
    entry = _entry("Elizabeth", "伊丽莎白", entry_id="e",
                   aliases=["Bennet"])
    rejected = _entry("Mr. Bennet", "先生", entry_id="mr",
                      status="rejected")
    enabled = _entry("Mr. Bennet", "先生", entry_id="mr")

    rejected_matcher = terminology.compiled_glossary([entry, rejected])
    assert terminology.entry_matches(
        entry, "Mr. Bennet came.", rejected_matcher) is True
    assert terminology.entry_source_hit(
        entry, "Mr. Bennet came.", rejected_matcher) is True
    assert terminology.entry_matches(
        entry, "Mr. Bennet came.", rejected_matcher,
        entries=[entry, rejected]) is True

    # Without entries the matcher cannot tell status: no coverage guessing.
    enabled_matcher = terminology.compiled_glossary([entry, enabled])
    assert terminology.entry_matches(
        entry, "Mr. Bennet came.", enabled_matcher) is True
    # With entries, only enabled longer entries cover the alias.
    assert terminology.entry_matches(
        entry, "Mr. Bennet came.", enabled_matcher,
        entries=[entry, enabled]) is False
    # A rejected longer entry must not suppress the alias during selection.
    selected, injected = terminology.select_glossary_for_segments(
        ["Mr. Bennet came."], [entry, rejected])
    assert "e" in injected
    assert any(item["id"] == "e" for item in selected)
    assert terminology.check_glossary_compliance(
        "Mr. Bennet came.", "无关译文。", [entry, rejected],
        segment_id=0) != []


def test_glossary_changes_respects_occurrences_unless_fully_covered():
    old = _entry("Lycidas", "吕西达斯", entry_id="ly")
    new = _entry("Lycidas", "利西达斯", entry_id="ly")
    state = {
        "pairs": [{"source": "He sang.", "target": "他唱。"}],
        "paras": ["He sang."],
        "glossary": [new],
        "glossary_frozen": {"entries": [new]},
        "glossary_versions": [{"glossary_hash": models.glossary_hash([new]),
                               "entries": [new]}],
    }
    changes = [dict(old, occurrences=[0]), dict(new, occurrences=[0])]
    assert terminology.glossary_changes_affect_segments(
        state, changes, [0]) is True

    miss = _entry("Miss Bennet", "班纳特小姐", entry_id="miss",
                  aliases=["Bennet"])
    miss_old = _entry("Miss Bennet", "贝内特小姐", entry_id="miss",
                      aliases=["Bennet"])
    mr = _entry("Mr. Bennet", "班纳特先生", entry_id="mr")
    covered_state = {
        "pairs": [{"source": "Mr. Bennet spoke.",
                   "target": "班纳特先生说话。"}],
        "paras": ["Mr. Bennet spoke."],
        "glossary": [miss, mr],
        "glossary_frozen": {"entries": [miss, mr]},
        "glossary_versions": [{"glossary_hash": models.glossary_hash([miss, mr]),
                               "entries": [miss, mr]}],
    }
    covered_changes = [
        dict(miss_old, occurrences=[0]),
        dict(miss, occurrences=[0]),
    ]
    assert terminology.glossary_changes_affect_segments(
        covered_state, covered_changes, [0]) is False


def test_term_card_pending_count_uses_all_segments_not_preview():
    old = _entry("Lycidas", "吕西达斯", entry_id="ly")
    new = _entry("Lycidas", "利西达斯", entry_id="ly")
    pairs = [
        {"source": f"Lycidas {index}.", "target": "吕西达斯。",
         "glossary_entry_ids": ["ly"]}
        for index in range(105)
    ]
    state = _seed_rename("rename-preview", [old], [new], pairs)
    view = workbench_view.review_workbench_view(state)
    card = next(item for item in view["queue_items"] if item.get("term_card"))
    assert card["term_segment_total"] == 105
    assert len(card["term_segments"]) == 100
    assert card["term_not_using_target_total"] == 105


# ---------------- OC-402 item 8: randomized differential vs v0.9.0-rc.1 ----

def _old_v090_stale_segments(state):
    """Verbatim-ish pre-OC-398 stale rule for differential comparison."""
    pairs = state.get("pairs") or []
    frozen = state.get("glossary_frozen") or {}
    versions = [v for v in (state.get("glossary_versions") or [])
                if isinstance(v, dict)]
    current = models.normalize_glossary(frozen.get("entries") or [])
    cur_by_source = {e["source"].casefold(): e for e in current}
    ver_by_hash = {
        v.get("glossary_hash"): models.normalize_glossary(v.get("entries") or [])
        for v in versions
    }
    previous = models.normalize_glossary(versions[-2].get('entries') or []) \
        if len(versions) >= 2 else None
    previous_by_source = {e['source'].casefold(): e for e in previous or []}
    legacy_changed = [
        (old, cur_by_source[key])
        for key, old in previous_by_source.items()
        if key in cur_by_source
        and terminology._semantic_entry_key(old)
        != terminology._semantic_entry_key(cur_by_source[key])
    ]
    cur_matcher = terminology.compiled_glossary(current)
    ver_matchers = {
        digest: terminology.compiled_glossary(entries)
        for digest, entries in ver_by_hash.items()
    }
    version_source_maps = {
        digest: {e['source'].casefold(): e for e in entries}
        for digest, entries in ver_by_hash.items()
    }
    stale = []
    for index, pair in enumerate(pairs):
        used_hash = pair.get("glossary_hash_used")
        used = ver_by_hash.get(used_hash) if used_hash else previous
        used_by_source = (version_source_maps.get(used_hash, {})
                          if used_hash else previous_by_source)
        used_matcher = (ver_matchers.get(used_hash) if used_hash
                        else None)
        src = pair.get("source") or ""
        affected = bool(not used_hash
                        and pair.get("stale_due_to_glossary"))
        if not used_hash and used is not None and not affected:
            for old_entry, new_entry in legacy_changed:
                if terminology.entry_matches(old_entry, src) \
                        or terminology.entry_matches(new_entry, src):
                    affected = True
                    break
        if used is not None:
            used_id_map = {e["id"]: e for e in used}
            for uid in set(pair.get("glossary_entry_ids") or []):
                ue = used_id_map.get(uid)
                if ue is None:
                    continue
                if used_matcher is None or not terminology.entry_matches(
                        ue, src, used_matcher):
                    continue
                ce = cur_by_source.get(ue["source"].casefold())
                if ce is None:
                    ce = next((entry for entry in current
                               if ue['source'].casefold() in
                               {form.casefold()
                                for form in terminology.source_forms(entry)}),
                              None)
                if ce is None:
                    continue
                if terminology._semantic_entry_key(ue) \
                        != terminology._semantic_entry_key(ce):
                    affected = True
                    break
        if not affected:
            for key, ce in cur_by_source.items():
                old = used_by_source.get(key)
                old_enforced = bool(
                    old and (old["behavior"] == "preserve"
                             or old["status"] == "locked"))
                new_enforced = ce["behavior"] == "preserve" \
                    or ce["status"] == "locked"
                if new_enforced and not old_enforced \
                        and terminology.entry_matches(ce, src, cur_matcher):
                    affected = True
                    break
        if affected:
            stale.append(index)
    return stale


def test_randomized_old_v090_blocks_are_justified_when_new_allows():
    import random
    import re

    rng = random.Random(402)
    exemptions = 0
    for trial in range(90):
        tokens = ["Alpha", "Beta", "Gamma", "Delta"]
        sources = ["Miss Alpha", "Mr. Alpha", "Mrs. Alpha"]
        sources += rng.sample(tokens, 2)
        rng.shuffle(sources)
        count = rng.randint(2, 3)
        chosen = sources[:count]
        old_entries = []
        for index, source in enumerate(chosen):
            aliases = ["Alpha"] if source == "Miss Alpha" else []
            old_entries.append(_entry(
                source, f"旧译{index}", entry_id=f"e{index}",
                aliases=aliases))
        rename_index = rng.randrange(len(old_entries))
        chosen_rename = old_entries[rename_index]
        old_pref = chosen_rename["preferred"]
        # Distinct (non-substring) renderings keep the differential assertion
        # about "contains the new and no old spelling" unambiguous.
        new_pref = f"新译{rename_index}号"
        intermediate = (f"中译{rename_index}号"
                        if rng.random() < 0.4 else None)
        histories = [old_entries]
        if intermediate:
            mid_entries = [dict(entry) for entry in old_entries]
            mid_entries[rename_index] = _entry(
                chosen_rename["source"], intermediate,
                entry_id=chosen_rename["id"],
                aliases=chosen_rename.get("source_aliases") or ())
            histories.append(mid_entries)
        new_entries = [dict(entry) for entry in old_entries]
        new_entries[rename_index] = _entry(
            chosen_rename["source"], new_pref,
            entry_id=chosen_rename["id"],
            aliases=chosen_rename.get("source_aliases") or ())
        # Sometimes the more-specific Mr. Alpha is rejected: it must not cover.
        if any(entry["source"] == "Mr. Alpha" for entry in new_entries) \
                and rng.random() < 0.35:
            new_entries = [
                dict(entry, status="rejected")
                if entry["source"] == "Mr. Alpha" else entry
                for entry in new_entries
            ]
        versions = []
        for version_index, entries in enumerate(
                histories + [new_entries]):
            versions.append({
                "version": version_index + 1,
                "glossary_hash": models.glossary_hash(entries),
                "entries": entries,
            })
        old_hash = versions[0]["glossary_hash"]
        pairs = []
        for _pair_index in range(rng.randint(3, 6)):
            source = rng.choice([
                "Miss Alpha appears.", "Mr. Alpha spoke.",
                "The Alpha spoke.", "Beta and Gamma met.",
                "Delta is here.", "He sang.",
            ])
            roll = rng.random()
            if roll < 0.35:
                target = f"{old_pref}出现。"
            elif roll < 0.7:
                target = f"{new_pref}出现。"
            elif roll < 0.8:
                target = f"{old_pref}与{new_pref}并存。"
            elif roll < 0.9 and intermediate:
                target = f"{intermediate}出现。"
            else:
                target = "无关译文。"
            matched_ids = [
                entry["id"] for entry in old_entries
                if terminology.entry_matches(entry, source)
            ]
            if rng.random() < 0.5 and matched_ids:
                ids = rng.sample(matched_ids,
                                 rng.randint(1, len(matched_ids)))
            elif rng.random() < 0.5:
                ids = [chosen_rename["id"]]
            else:
                ids = []
            pair = {"source": source, "target": target,
                    "glossary_entry_ids": ids}
            if rng.random() < 0.85:
                pair["glossary_hash_used"] = old_hash
            else:
                pair["stale_due_to_glossary"] = True
            pairs.append(pair)
        state = {
            "pairs": pairs,
            "paras": [pair["source"] for pair in pairs],
            "glossary": new_entries,
            "glossary_frozen": {
                "version": len(versions),
                "glossary_hash": versions[-1]["glossary_hash"],
                "entries": new_entries,
            },
            "glossary_versions": versions,
        }
        old_stale = set(_old_v090_stale_segments(state))
        new_stale = set(terminology.stale_segments_for_glossary(state))

        def raw_hits(text, form):
            return [(match.start(), match.end()) for match in re.finditer(
                r"(?<![A-Za-z0-9_])" + re.escape(form)
                + r"(?![A-Za-z0-9_])", text, re.IGNORECASE)]

        old_forms = [old_pref]
        if intermediate:
            old_forms.append(intermediate)
        forbidden = list(chosen_rename.get("forbidden") or [])
        for entry in new_entries:
            forbidden.extend(entry.get("forbidden") or [])
        changed_forms = list(terminology.matching_source_forms(
            _entry(chosen_rename["source"], old_pref,
                   entry_id=chosen_rename["id"],
                   aliases=chosen_rename.get("source_aliases") or ())))

        def fully_covered(pair, changed=changed_forms,
                          entries=list(new_entries),
                          rename_id=chosen_rename["id"]):
            raw_spans = [span for form in changed
                         for span in raw_hits(pair["source"], form)]
            if not raw_spans:
                return False
            other_spans = []
            for entry in entries:
                if entry["id"] == rename_id \
                        or entry["status"] == "rejected":
                    continue
                for form in terminology.matching_source_forms(entry):
                    other_spans.extend(raw_hits(pair["source"], form))
            return all(
                any(cs <= start and end <= ce
                    and (ce - cs) > (end - start)
                    for cs, ce in other_spans)
                for start, end in raw_spans
            )

        for index in old_stale - new_stale:
            exemptions += 1
            target = pairs[index]["target"]
            conforms = (
                new_pref.casefold() in target.casefold()
                and not any(form.casefold() in target.casefold()
                            for form in old_forms)
                and not any(form.casefold() in target.casefold()
                            for form in forbidden)
            )
            assert conforms or fully_covered(pairs[index]), (
                f"trial {trial} segment {index} escaped without justification: "
                f"source={pairs[index]['source']!r} target={target!r} "
                f"old={old_stale} new={new_stale}")
    assert exemptions > 0


def test_review_clear_only_computes_candidate_segments(monkeypatch):
    from folith.engine import glossary_ops

    old = _entry("ZetaOmega402", "旧Zeta402", entry_id="zeta402")
    new = _entry("ZetaOmega402", "新Zeta402", entry_id="zeta402")
    pairs = [
        {"source": "ZetaOmega402 appears.", "target": "旧Zeta402出现。",
         "glossary_entry_ids": ["zeta402"]},
        {"source": "ZetaOmega402 also.", "target": "旧Zeta402也出现。",
         "glossary_entry_ids": ["zeta402"]},
    ]
    state = _seed_rename("clear-cache-scope", [old], [new], pairs)
    state["pairs"][0]["reviewed"] = True
    state["pairs"][1]["reviewed"] = False
    calls = []
    original = terminology._compute_pair_glossary_stale_details

    def spy(i, *args, **kwargs):
        calls.append(i)
        return original(i, *args, **kwargs)

    monkeypatch.setattr(terminology, "_compute_pair_glossary_stale_details", spy)
    glossary_ops._clear_reviewed_glossary_staleness(state)
    assert calls == [0]
    assert state["pairs"][0].get("stale_due_to_glossary") is True


# ---------------- OC-404: no-entry-ids scope and pure forbidden additions ----

@pytest.mark.parametrize("status", ["candidate", "provisional"])
def test_no_entry_ids_candidate_or_provisional_rename_is_not_stale(status):
    old = _entry("Lycidas", "吕西达斯", entry_id="ly", status=status)
    new = _entry("Lycidas", "利西达斯", entry_id="ly", status=status)
    pairs = [{"source": "Lycidas appears.", "target": "吕西达斯出现。"}]
    state = _seed_rename(f"no-ids-{status}", [old], [new], pairs)
    assert _stale_indexes(state) == []
    assert not _stale_findings(state)


def test_no_entry_ids_locked_downgrade_to_candidate_is_not_stale():
    old = _entry("Lycidas", "吕西达斯", entry_id="ly", status="locked")
    new = _entry("Lycidas", "吕西达斯", entry_id="ly", status="candidate")
    pairs = [{"source": "Lycidas appears.", "target": "吕西达斯出现。"}]
    state = _seed_rename("no-ids-downgrade", [old], [new], pairs)
    assert _stale_indexes(state) == []
    assert not _stale_findings(state)


def test_no_entry_ids_locked_pure_forbidden_addition_unused_is_not_stale():
    old = _entry("Lycidas", "吕西达斯", entry_id="ly", status="locked")
    new = _entry("Lycidas", "吕西达斯", entry_id="ly", status="locked",
                 forbidden=("吕达斯",))
    pairs = [{"source": "Lycidas appears.", "target": "吕西达斯出现。"}]
    state = _seed_rename("no-ids-forbidden-unused", [old], [new], pairs)
    assert _stale_indexes(state) == []
    assert not _stale_findings(state)


def test_no_entry_ids_locked_pure_forbidden_addition_used_is_stale():
    old = _entry("Lycidas", "吕西达斯", entry_id="ly", status="locked")
    new = _entry("Lycidas", "吕西达斯", entry_id="ly", status="locked",
                 forbidden=("吕达斯",))
    pairs = [{"source": "Lycidas appears.", "target": "吕达斯出现。"}]
    state = _seed_rename("no-ids-forbidden-used", [old], [new], pairs)
    assert _stale_indexes(state) == [0]
    assert _stale_findings(state)


def test_no_entry_ids_locked_rename_still_blocks_unfollowed_target():
    old = _entry("Lycidas", "吕西达斯", entry_id="ly", status="locked")
    new = _entry("Lycidas", "利西达斯", entry_id="ly", status="locked")
    pairs = [{"source": "Lycidas appears.", "target": "吕西达斯出现。"}]
    state = _seed_rename("no-ids-locked-rename", [old], [new], pairs)
    assert _stale_indexes(state) == [0]
    assert _stale_findings(state)


def test_no_entry_ids_locked_rename_with_followed_target_is_not_stale():
    old = _entry("Lycidas", "吕西达斯", entry_id="ly", status="locked")
    new = _entry("Lycidas", "利西达斯", entry_id="ly", status="locked")
    pairs = [{"source": "Lycidas appears.", "target": "利西达斯出现。"}]
    state = _seed_rename("no-ids-locked-rename-ok", [old], [new], pairs)
    assert _stale_indexes(state) == []
    assert not _stale_findings(state)


def test_no_entry_ids_preserve_entry_change_stays_stale():
    old = _entry("Lycidas", "吕西达斯", entry_id="ly", status="candidate",
                 behavior="preserve")
    new = _entry("Lycidas", "利西达斯", entry_id="ly", status="candidate",
                 behavior="preserve")
    pairs = [{"source": "Lycidas appears.", "target": "吕西达斯出现。"}]
    state = _seed_rename("no-ids-preserve", [old], [new], pairs)
    assert _stale_indexes(state) == [0]
    assert _stale_findings(state)
