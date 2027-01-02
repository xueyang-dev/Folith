"""#794: targeted consistency repair suggestions need explicit human confirmation."""
from __future__ import annotations

import pytest

import core
from folith import models
from folith.entity_registry import EntityRegistry
from folith.storage import job_repository as repo


@pytest.fixture()
def outputs(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    repo.invalidate_cache()
    yield tmp_path
    repo.invalidate_cache()


def _entry(source, target, *, entry_id="", status="locked", forbidden=(), note="",
           scope="document", origin=""):
    raw = {
        "source": source, "target": target, "preferred": target,
        "status": status, "behavior": "translate", "scope": scope,
        "forbidden": list(forbidden), "note": note,
    }
    if entry_id:
        raw["id"] = entry_id
    entry = models.normalize_glossary_entry(raw)
    if origin:
        entry["origin"] = origin
    return entry


def _save(job_id, state):
    core.save_job_state(job_id, state)
    return job_id


def test_source_leak_suggestion_is_preview_only_until_confirmed(outputs):
    glossary = [_entry("iGhetti", "伊盖蒂人", entry_id="term-ighetti")]
    pairs = [
        {"source": "The iGhetti arrived at dawn.", "target": "iGhetti在黎明时到达。"},
        {"source": "The iGhetti left.", "target": "伊盖蒂人离开了。"},
        {"source": "The iGhetti sang.", "target": "iGhetti唱起歌来。"},
        {"source": "The iGhetti waited.", "target": "iGhetti等在门口。", "excluded": True},
    ]
    state = core.new_job_state("ighetti.docx")
    state.update(p2_done=True, glossary=glossary, paras=[p["source"] for p in pairs],
                 pairs=pairs, target_lang="简体中文")
    job_id = _save("repair-794-leak", state)

    loaded = core.load_job_state(job_id)
    items = core.consistency_repair_suggestions(loaded)
    assert len(items) == 1
    item = items[0]
    assert item["kind"] == "glossary_consistency"
    assert item["source"] == "iGhetti"
    assert item["preferred_target"] == "伊盖蒂人"
    assert [row["index"] for row in item["changes"]] == [0, 2]
    assert [row["after"] for row in item["changes"]] == [
        "伊盖蒂人在黎明时到达。", "伊盖蒂人唱起歌来。"]
    # The suggestion is a read-only projection: the working translation did not move.
    assert core.load_job_state(job_id)["pairs"][0]["target"] == "iGhetti在黎明时到达。"

    preview = core.preview_consistency_repair(loaded, item["repair_id"])
    assert preview == item
    result = core.apply_consistency_repair(job_id, preview, selected=[0])
    assert result["changed"] == 1 and result["indexes"] == [0]
    after = core.load_job_state(job_id)
    assert after["pairs"][0]["target"] == "伊盖蒂人在黎明时到达。"
    assert after["pairs"][2]["target"] == "iGhetti唱起歌来。", "未选中的段一字不改"
    assert after["pairs"][0]["human_edited"] is True
    assert after["terminology_replacement_history"][-1]["preferred"] == "伊盖蒂人"
    # The remaining leaked segment is still offered for confirmation.
    remaining = core.consistency_repair_suggestions(after)
    assert [row["index"] for row in remaining[0]["changes"]] == [2]


def test_stale_or_unreviewed_selection_is_refused(outputs):
    glossary = [_entry("Violet", "维奥莱特", entry_id="term-violet",
                       forbidden=["紫罗兰"])]
    pairs = [
        {"source": "Violet walks into the archive.", "target": "紫罗兰走进档案馆。"},
        {"source": "Violet finds the letter.", "target": "紫罗兰找到了信。"},
    ]
    state = core.new_job_state("violet.docx")
    state.update(p2_done=True, glossary=glossary, paras=[p["source"] for p in pairs],
                 pairs=pairs)
    job_id = _save("repair-794-forbidden", state)
    preview = core.consistency_repair_suggestions(core.load_job_state(job_id))[0]
    with pytest.raises(ValueError):
        core.apply_consistency_repair(job_id, preview, selected=[99])

    state = core.load_job_state(job_id)
    state["pairs"][1]["target"] = "维奥莱特找到了信。"
    core.save_job_state(job_id, state)
    with pytest.raises(ValueError, match="变化"):
        core.apply_consistency_repair(job_id, preview)
    assert core.load_job_state(job_id)["pairs"][0]["target"] == "紫罗兰走进档案馆。"


def test_core_concept_multitranslation_drift_gets_targeted_suggestion(outputs):
    glossary = [_entry(
        "Whiteness", "白性", entry_id="term-whiteness", status="provisional",
        note="核心概念（高频核心概念）：请确认译名后锁定")]
    pairs = [
        {"source": "Whiteness filled the room.", "target": "白性充满了房间。"},
        {"source": "The whiteness of the page.", "target": "书页的白色性。"},
        {"source": "Whiteness returned.", "target": "白度再次出现。"},
    ]
    findings = [
        {"type": "glossary", "severity": "actionable", "conflict": True,
         "category": "terminology_consistency", "entry_id": "term-whiteness",
         "segment_id": 1, "segment_index": 1, "source_span": "Whiteness",
         "target_span": "白色性", "preferred_target": "白性"},
        {"type": "glossary", "severity": "actionable", "conflict": True,
         "category": "terminology_consistency", "entry_id": "term-whiteness",
         "segment_id": 2, "segment_index": 2, "source_span": "Whiteness",
         "target_span": "白度", "preferred_target": "白性"},
    ]
    state = core.new_job_state("whiteness.docx")
    state.update(p2_done=True, glossary=glossary,
                 paras=[p["source"] for p in pairs], pairs=pairs, findings=findings)
    job_id = _save("repair-794-core", state)
    item = core.consistency_repair_suggestions(core.load_job_state(job_id))[0]
    assert item["kind"] == "glossary_consistency"
    assert [row["index"] for row in item["changes"]] == [1, 2]
    assert [row["after"] for row in item["changes"]] == [
        "书页的白性。", "白性再次出现。"]
    assert item["finding_ids"]


def test_same_source_title_and_concept_repairs_stay_separate_with_exception(outputs):
    glossary = [
        _entry("Poetry", "《诗歌》", entry_id="title-poetry",
               forbidden=["诗篇"],
               note="核心概念（书名/副标题）：请确认译名后锁定"),
        _entry("Poetry", "诗歌", entry_id="concept-poetry",
               forbidden=["诗"]),
    ]
    pairs = [
        {"source": "Poetry published three essays.", "target": "《诗篇》发表了三篇文章。"},
        {"source": "The poetry of the city felt heavy.", "target": "这座城市的诗显得沉重。"},
        {"source": "She wrote poetry every morning.", "target": "她每天清晨写诗。"},
    ]
    decisions = {
        "version": 1, "disabled": False,
        "cards": {
            "concept-poetry": {
                "member_keys": ["poetry"], "preferred_target": "诗歌",
                "keep_variants": False,
                "exceptions": [{"scope": "segment:2", "target": "诗", "note": "普通词"}],
                "decided_at": "2026-12-20T00:00:00+00:00", "note": "",
            },
        },
        "manual_splits": [], "log": [],
    }
    state = core.new_job_state("poetry.docx")
    state.update(p2_done=True, glossary=glossary,
                 paras=[p["source"] for p in pairs], pairs=pairs,
                 concept_decisions=decisions)
    job_id = _save("repair-794-title-concept", state)
    items = core.consistency_repair_suggestions(core.load_job_state(job_id))
    by_entry = {item["entry_id"]: item for item in items}
    assert set(by_entry) == {"title-poetry", "concept-poetry"}

    title = by_entry["title-poetry"]
    assert title["usage"] == "work_title"
    assert [row["index"] for row in title["changes"]] == [0]
    assert title["changes"][0]["after"] == "《诗歌》发表了三篇文章。"

    concept = by_entry["concept-poetry"]
    assert concept["usage"] == "plain"
    assert [row["index"] for row in concept["changes"]] == [1]
    assert concept["changes"][0]["after"] == "这座城市的诗歌显得沉重。"
    assert 2 not in [row["index"] for row in concept["changes"]], \
        "已批准的概念例外段落保持原译法"

    core.apply_consistency_repair(job_id, title)
    after = core.load_job_state(job_id)
    assert after["pairs"][0]["target"] == "《诗歌》发表了三篇文章。"
    assert after["pairs"][1]["target"] == "这座城市的诗显得沉重。"
    assert after["pairs"][2]["target"] == "她每天清晨写诗。"

    # Re-read the concept suggestion after the title repair; it must still be valid.
    concept = next(item for item in core.consistency_repair_suggestions(after)
                   if item["entry_id"] == "concept-poetry")
    core.apply_consistency_repair(job_id, concept)
    final = core.load_job_state(job_id)
    assert final["pairs"][1]["target"] == "这座城市的诗歌显得沉重。"
    assert final["pairs"][2]["target"] == "她每天清晨写诗。"


def test_metalinguistic_evidence_is_listed_protected_not_rewritten(outputs):
    glossary = [_entry("iGhetti", "伊盖蒂人", entry_id="term-ighetti")]
    pairs = [
        {"source": 'The word "iGhetti" is discussed here.',
         "target": '这里讨论 "iGhetti" 这个词。'},
        {"source": "The iGhetti arrived.", "target": "iGhetti到了。"},
    ]
    profile = {
        "metalinguistic_protection": True,
        "metalinguistic": [{"segment_index": 0, "text": "iGhetti",
                            "kind": "quoted_term", "reason": "被讨论的词"}],
    }
    state = core.new_job_state("example.docx")
    state.update(p2_done=True, glossary=glossary, paras=[p["source"] for p in pairs],
                 pairs=pairs, document_profile=profile)
    job_id = _save("repair-794-example", state)
    item = core.consistency_repair_suggestions(core.load_job_state(job_id))[0]
    assert [row["index"] for row in item["changes"]] == [1]
    assert [row["index"] for row in item["protected"]] == [0]
    assert item["protected"][0]["reason"] == "metalinguistic_evidence"


def test_human_and_readonly_segments_are_protected(outputs):
    glossary = [_entry("Violet", "维奥莱特", entry_id="term-violet",
                       forbidden=["紫罗兰"])]
    pairs = [
        {"source": "Violet walks into the archive.", "target": "紫罗兰走进档案馆。",
         "human_edited": True, "target_provenance": "human_edit"},
        {"source": "Violet finds the letter.", "target": "紫罗兰找到了信。",
         "readonly": True},
        {"source": "Violet leaves the archive.", "target": "紫罗兰离开档案馆。"},
    ]
    state = core.new_job_state("protected.docx")
    state.update(p2_done=True, glossary=glossary, paras=[p["source"] for p in pairs],
                 pairs=pairs)
    job_id = _save("repair-794-protected", state)
    item = core.consistency_repair_suggestions(core.load_job_state(job_id))[0]
    assert [row["index"] for row in item["changes"]] == [2]
    assert {(row["index"], row["reason"]) for row in item["protected"]} == {
        (0, "human_target"), (1, "readonly_segment")}


def _poetry_registry():
    registry = EntityRegistry()
    registry.observe("Poetry", "《诗歌》", segment_id=0, entity_type="book")
    registry.observe("Poetry", "《诗篇》", segment_id=0, entity_type="book")
    registry.observe("Poetry", "诗歌", segment_id=1, entity_type="named_concept")
    registry.observe("Poetry", "诗篇", segment_id=1, entity_type="named_concept")
    registry.lock("Poetry", "《诗歌》", entity_type="book",
                  usage="work_title")
    registry.lock("Poetry", "诗歌", entity_type="named_concept", usage="plain")
    return registry


def test_entity_title_and_concept_suggestions_use_the_right_referent(outputs):
    registry = _poetry_registry()
    pairs = [
        {"source": "Poetry published three essays.", "target": "《诗篇》发表了三篇文章。"},
        {"source": "The poetry of the city felt heavy.", "target": "这座城市的诗篇显得沉重。"},
    ]
    state = core.new_job_state("entity.docx")
    state.update(p2_done=True, source_lang="English", target_lang="简体中文",
                 paras=[p["source"] for p in pairs], pairs=pairs,
                 entity_registry=registry.to_list())
    job_id = _save("repair-794-entity", state)
    items = [item for item in core.consistency_repair_suggestions(
        core.load_job_state(job_id)) if item["kind"] == "entity_conflict"]
    by_usage = {item["usage"]: item for item in items}
    assert set(by_usage) == {"work_title", "plain"}
    assert [row["index"] for row in by_usage["work_title"]["changes"]] == [0]
    assert by_usage["work_title"]["changes"][0]["after"] == "《诗歌》发表了三篇文章。"
    assert [row["index"] for row in by_usage["plain"]["changes"]] == [1]
    assert by_usage["plain"]["changes"][0]["after"] == "这座城市的诗歌显得沉重。"

    core.apply_consistency_repair(job_id, by_usage["work_title"])
    after = core.load_job_state(job_id)
    assert after["pairs"][0]["target"] == "《诗歌》发表了三篇文章。"
    assert after["pairs"][1]["target"] == "这座城市的诗篇显得沉重。"
    queue = core.entity_consistency_queue(after)
    assert [(item["preferred_target"], item["segment_indexes"]) for item in queue] == [
        ("诗歌", [1])]
    remaining = [item for item in core.consistency_repair_suggestions(after)
                 if item["kind"] == "entity_conflict"]
    assert [item["usage"] for item in remaining] == ["plain"]
    core.apply_consistency_repair(job_id, remaining[0])
    final = core.load_job_state(job_id)
    assert final["pairs"][1]["target"] == "这座城市的诗歌显得沉重。"


def test_confirmed_repair_settles_revalidated_finding_without_touching_other_segments(outputs):
    glossary = [_entry("iGhetti", "伊盖蒂人", entry_id="term-ighetti")]
    pairs = [
        {"source": "The iGhetti arrived at dawn.", "target": "iGhetti在黎明时到达。"},
        {"source": "The iGhetti left.", "target": "伊盖蒂人离开了。"},
    ]
    state = core.new_job_state("ighetti-findings.docx")
    state.update(p2_done=True, glossary=glossary,
                 paras=[p["source"] for p in pairs], pairs=pairs,
                 target_lang="简体中文")
    job_id = _save("repair-794-findings", state)
    core.revalidate_terminology_conflicts(job_id)
    loaded = core.load_job_state(job_id)
    leaks = [f for f in loaded["findings"]
             if f.get("kind") == "glossary_source_leak" and not f.get("resolved")]
    assert len(leaks) == 1
    item = core.consistency_repair_suggestions(loaded)[0]
    assert item["finding_ids"]
    core.apply_consistency_repair(job_id, item)
    final = core.load_job_state(job_id)
    assert final["pairs"][0]["target"] == "伊盖蒂人在黎明时到达。"
    assert final["pairs"][1]["target"] == "伊盖蒂人离开了。"
    assert not [f for f in final["findings"]
                if f.get("category") == "terminology_consistency" and not f.get("resolved")]


def test_manual_terminology_replacement_respects_title_and_concept_senses(outputs):
    glossary = [
        _entry("Poetry", "《诗歌》", entry_id="title-poetry",
               note="核心概念（书名/副标题）：请确认译名后锁定"),
        _entry("Poetry", "诗歌", entry_id="concept-poetry"),
    ]
    pairs = [
        {"source": "Poetry published three essays.", "target": "《诗篇》发表了三篇文章。"},
        {"source": "The poetry of the city felt heavy.", "target": "这座城市的诗显得沉重。"},
    ]
    state = core.new_job_state("poetry-preview.docx")
    state.update(p2_done=True, glossary=glossary,
                 paras=[p["source"] for p in pairs], pairs=pairs)
    job_id = _save("repair-794-term-preview", state)

    title_preview = core.preview_terminology_replacement(
        core.load_job_state(job_id), "title-poetry", "诗篇")
    assert [change["index"] for change in title_preview["changes"]] == [0]
    assert title_preview["changes"][0]["after"] == "《诗歌》发表了三篇文章。"

    concept_preview = core.preview_terminology_replacement(
        core.load_job_state(job_id), "concept-poetry", "诗")
    assert [change["index"] for change in concept_preview["changes"]] == [1]
    assert concept_preview["changes"][0]["after"] == "这座城市的诗歌显得沉重。"


def test_keep_variants_decision_suppresses_repair_suggestions(outputs):
    glossary = [_entry("Violet", "维奥莱特", entry_id="term-violet",
                       forbidden=["紫罗兰"])]
    pairs = [{"source": "Violet walks into the archive.", "target": "紫罗兰走进档案馆。"}]
    state = core.new_job_state("keep.docx")
    state.update(
        p2_done=True, glossary=glossary,
        paras=[p["source"] for p in pairs], pairs=pairs,
        concept_decisions={
            "version": 1, "disabled": False,
            "cards": {"violet": {
                "member_keys": ["violet"], "preferred_target": "",
                "keep_variants": True,
                "exceptions": [], "decided_at": "", "note": ""}},
            "manual_splits": [], "log": [],
        })
    job_id = _save("repair-794-keep", state)
    assert core.consistency_repair_suggestions(core.load_job_state(job_id)) == []


def test_unknown_wrong_form_is_a_manual_suggestion_without_guessed_text(outputs):
    glossary = [_entry("Violet", "维奥莱特", entry_id="term-violet")]
    pairs = [
        {"source": "Violet walks into the archive.", "target": "维奥莱特走进档案馆。"},
        {"source": "A different sentence entirely.", "target": "花园里有紫罗兰。"},
        {"source": "Violet finds the letter.", "target": "她找到了那封信。"},
    ]
    state = core.new_job_state("ambiguous.docx")
    state.update(p2_done=True, glossary=glossary,
                 paras=[p["source"] for p in pairs], pairs=pairs)
    job_id = _save("repair-794-manual", state)
    items = core.consistency_repair_suggestions(core.load_job_state(job_id))
    assert len(items) == 1
    item = items[0]
    assert item["changes"] == [], "没有已知错误词形时不得凭空猜测替换文本"
    assert item["manual_indexes"] == [2]
    assert 1 not in item["manual_indexes"], "原文没有该术语的段落不进批量"


def _repeated_job(outputs, targets, *, forbidden=("莉齐", "小莉齐")):
    pairs = [{"source": f"Lizzy laughed and Lizzy ran, {index}.", "target": target}
             for index, target in enumerate(targets)]
    state = core.new_job_state("lizzy.docx")
    state.update(p2_done=True, pairs=pairs, paras=[p["source"] for p in pairs],
                 target_lang="简体中文",
                 glossary=[_entry("Lizzy", "丽萃", entry_id="term-lizzy", forbidden=forbidden)])
    return _save("repair-794-repeated", state)


def test_one_segment_may_repeat_and_mix_wrong_forms(outputs):
    """A paragraph usually names a person more than once; every hit is rewritten once."""
    from folith import consistency_report

    job_id = _repeated_job(outputs, [
        "莉齐笑了，莉齐跑开了。",
        "小莉齐笑了，莉齐跑开了，小莉齐又回来了。",
        "莉齐笑了。",
    ])
    state = core.load_job_state(job_id)
    report = consistency_report.build_report(state, job_id=job_id)
    assert report["summary"]["repairable_conflicts"] == 1

    preview = core.consistency_repair_suggestions(state)[0]
    assert [row["after"] for row in preview["changes"]] == [
        "丽萃笑了，丽萃跑开了。", "丽萃笑了，丽萃跑开了，丽萃又回来了。", "丽萃笑了。"]
    result = core.apply_consistency_repair(job_id, preview, selected=[0, 1])
    assert result["changed"] == 2
    assert [pair["target"] for pair in core.load_job_state(job_id)["pairs"]] == [
        "丽萃笑了，丽萃跑开了。", "丽萃笑了，丽萃跑开了，丽萃又回来了。", "莉齐笑了。"]


def test_manual_terminology_replacement_rewrites_every_hit_in_a_segment(outputs):
    job_id = _repeated_job(outputs, ["莉齐笑了，莉齐跑开了。"], forbidden=())
    preview = core.preview_terminology_replacement(
        core.load_job_state(job_id), "term-lizzy", "莉齐")
    assert [row["after"] for row in preview["changes"]] == ["丽萃笑了，丽萃跑开了。"]


def test_entity_suggestion_passes_document_source_forms_to_live_scan(monkeypatch):
    from folith import consistency, consistency_repair

    forms = {"North Station": ["北站"]}
    seen = []
    monkeypatch.setattr(consistency, "findings",
                        lambda *args, **kwargs: seen.append(kwargs["known_source_forms"]) or [])
    consistency_repair._entity_suggestion({"source_form": "North"}, {}, {}, [], forms)
    assert seen == [forms]
