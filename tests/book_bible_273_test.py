"""OC-273 / #676: derived Book Bible, repair/retrospective consumption."""
from __future__ import annotations

import json

import pytest

import core
from folith import book_bible, concept_cards, consistency_repair, i18n, retrospective
from folith.application import workspace
from folith.entity_registry import EntityRegistry


def _concept_state(target="维奥莱特", *, keep=False):
    decisions = concept_cards.normalize_concept_decisions(None)
    decisions = concept_cards.record_concept_decision(
        decisions, member_keys=["violet"], preferred_target=target,
        keep_variants=keep)
    return decisions


def _state_with_concept(paras, pairs, target="维奥莱特"):
    return {
        "paras": paras,
        "pairs": pairs,
        "glossary": [{
            "id": "term-violet", "source": "Violet", "target": "",
            "preferred": "", "forbidden": ["紫罗兰"],
            "behavior": "translate", "status": "candidate",
            "source_aliases": [], "scope": "document",
        }],
        "concept_decisions": _concept_state(target),
    }


def test_confirmed_entries_merge_names_and_keep_candidates_pending():
    registry = EntityRegistry([])
    registry.lock("Mara Kestrel", "玛拉·凯斯特雷尔", entity_type="person")
    registry.lock("Kestrel", "凯斯特雷尔", entity_type="person")
    registry.observe("Undershaft", "安德沙夫特", segment_id=0)
    state = {
        "entity_registry": registry.to_list(),
        "glossary": [
            {"id": "term-strip", "source": "the Strip", "target": "河岸区",
             "preferred": "河岸区", "behavior": "translate", "status": "locked"},
            {"id": "term-draft", "source": "bad patch", "target": "坏区",
             "preferred": "坏区", "behavior": "translate", "status": "candidate"},
        ],
        "paras": [
            "Mara Kestrel crossed the Strip.",
            "Kestrel met Mara near the Strip.",
            "Undershaft lay beyond the Strip.",
        ],
        "pairs": [
            {"source": "Mara Kestrel crossed the Strip.", "target": "玛拉穿过河岸区。"},
            {"source": "Kestrel met Mara near the Strip.", "target": "凯斯特雷尔见到玛拉。"},
            {"source": "Undershaft lay beyond the Strip.", "target": "安德沙夫特在远处。"},
        ],
        "section_digests": [
            {"unit_id": f"u{i}", "status": "model", "key_entities": ["Undershaft"]}
            for i in range(4)
        ],
    }
    before = json.dumps(state, ensure_ascii=False, sort_keys=True)
    bible = book_bible.build_book_bible(state)
    assert json.dumps(state, ensure_ascii=False, sort_keys=True) == before

    mara = next(item for item in bible["confirmed"]
                if item["source"] == "Mara Kestrel")
    assert mara["occurrence_count"] == 2
    assert mara["segments"] == [0, 1]
    assert "Kestrel" in mara["aliases"]
    assert mara["origins"] == ["entity_registry"]

    strip = next(item for item in bible["confirmed"]
                 if item["source"] == "the Strip")
    assert strip["category"] == "term"
    assert strip["occurrence_count"] == 3

    assert all(item["confirmed"] for item in bible["confirmed"])
    assert all(not item["confirmed"] and item["status"] == "candidate"
               and item["preferred_target"] == ""
               and item["needs_verification"]
               for item in bible["candidates"])
    # Observed registry record is not a confirmed authority; digest candidate
    # stays pending and records its support without inventing a target.
    under = next(item for item in bible["candidates"]
                 if item["source"] == "Undershaft")
    assert under["origins"]
    assert set(under["origins"]) >= {"entity_observation", "section_entity"}
    assert under["digest_support"] >= 4
    assert under["proposed_target"] == "安德沙夫特"

    draft = next(item for item in bible["candidates"]
                 if item["source"] == "bad patch")
    assert draft["proposed_target"] == "坏区"
    assert draft["preferred_target"] == ""
    assert draft["locked"] is False


def test_candidate_limit_and_exclusion_happen_after_confirmed_filter():
    names = [f"Zeta{chr(97 + i // 26)}{chr(97 + i % 26)}" for i in range(36)]
    paras = []
    for name in names:
        for _ in range(3):
            paras.append(f"Then {name} met someone.")
    state = {
        "paras": paras,
        "pairs": [{"source": text, "target": text} for text in paras],
        "entity_registry": [
            {"id": "e1", "source_form": names[0],
             "preferred_target": "零", "status": "locked",
             "entity_type": "person", "observations": []},
        ],
    }
    bible = book_bible.build_book_bible(state)
    assert len(bible["candidates"]) == book_bible.CANDIDATE_LIMIT
    assert all(item["source"] != names[0] for item in bible["candidates"])
    assert book_bible.build_book_bible(state, limit=0)["candidates"] == []
    assert len(book_bible.build_book_bible(state, limit=3)["candidates"]) == 3
    assert [item["occurrence_count"] for item in bible["entries"]] == sorted(
        [item["occurrence_count"] for item in bible["entries"]], reverse=True)


def test_ambiguous_shared_name_is_not_merged_into_one_person():
    registry = EntityRegistry([])
    registry.lock("Alex Rivera", "亚历克斯·里维拉", entity_type="person")
    registry.lock("Alex Chen", "亚历克斯·陈", entity_type="person")
    registry.lock("Alex", "亚历克斯", entity_type="person")
    state = {"entity_registry": registry.to_list(), "paras": [], "pairs": []}
    records = book_bible.confirmed_entity_records(state)
    by_source = {item["source_form"]: item for item in records}
    assert set(by_source) == {"Alex Rivera", "Alex Chen", "Alex"}
    assert "Alex" not in by_source["Alex Rivera"]["aliases"]
    assert "Alex" not in by_source["Alex Chen"]["aliases"]


def test_relations_carry_evidence_and_concept_decision_is_confirmed():
    pairs = [
        {"source": "Violet met Mara near the archive.",
         "target": "维奥莱特在档案馆附近见到玛拉。"},
        {"source": "Mara is Violet's younger sister.",
         "target": "玛拉是维奥莱特的妹妹。"},
    ]
    state = _state_with_concept([pair["source"] for pair in pairs], pairs)
    bible = book_bible.build_book_bible(state)
    violet = next(item for item in bible["confirmed"]
                  if item["source"] == "Violet")
    assert violet["kind"] == "concept"
    assert violet["category"] == "concept"
    assert violet["preferred_target"] == "维奥莱特"
    assert violet["origins"] == ["concept_decision"]
    assert bible["relations"]
    relation = bible["relations"][0]
    assert relation["evidence_segment"] == 1
    assert "younger sister" in relation["evidence_quote"]

    markdown = book_bible.render_markdown(bible)
    assert "全书设定集" in markdown
    assert "维奥莱特" in markdown
    markdown_again = book_bible.render_markdown(bible)
    assert markdown_again == markdown
    data = json.loads(book_bible.render_json(bible))
    assert data["version"] == book_bible.BIBLE_VERSION
    assert data["document_type"] == "book_bible"


def test_repair_reads_concept_authority_but_ignores_pending_candidates():
    pairs = [
        {"source": "Violet walks into the archive.",
         "target": "紫罗兰走进档案馆。"},
    ]
    state = _state_with_concept([pairs[0]["source"]], pairs)
    items = consistency_repair.suggestions(state)
    assert len(items) == 1
    assert items[0]["changes"][0]["after"] == "维奥莱特走进档案馆。"

    keep_state = _state_with_concept([pairs[0]["source"]], pairs)
    keep_state["concept_decisions"] = _concept_state(keep=True)
    assert consistency_repair.suggestions(keep_state) == []


def test_retrospective_reads_book_bible_authority_and_is_idempotent():
    pairs = [{"source": "Violet walks into the archive.",
              "target": "《紫罗兰》走进档案馆。"}]
    state = _state_with_concept([pairs[0]["source"]], pairs)
    card_id = next(iter(state["concept_decisions"]["cards"]))
    finding = {
        "type": "glossary", "severity": "actionable", "conflict": True,
        "entry_id": card_id, "segment_id": 0,
        "target_span": "紫罗兰", "source_span": "Violet",
        "summary": "术语冲突",
    }
    counts = retrospective.observe_batch(
        state, findings=[finding], pairs=pairs, glossary=[], batch=0)
    assert counts["evidence_added"] == 1
    assert counts["suggestions_added"] == 1
    item = retrospective.suggestion_view(state)[0]
    assert item["proposed_target"] == "《维奥莱特》走进档案馆。"
    again = retrospective.observe_batch(
        state, findings=[finding], pairs=pairs, glossary=[], batch=0)
    assert again["evidence_added"] == 0 and again["suggestions_added"] == 0


def test_export_writes_markdown_and_json(tmp_path):
    state = {
        "paras": ["Mara crossed the Strip."],
        "pairs": [{"source": "Mara crossed the Strip.", "target": "玛拉穿过河岸区。"}],
        "glossary": [{"id": "t1", "source": "the Strip", "target": "河岸区",
                      "preferred": "河岸区", "behavior": "translate",
                      "status": "locked"}],
    }
    bible = book_bible.book_bible_view(state)
    md = book_bible.export_book_bible(bible, tmp_path / "book.md")
    js = book_bible.export_book_bible(state, tmp_path / "book.json", format="json")
    assert (tmp_path / "book.md").read_text(encoding="utf-8") == book_bible.render_markdown(bible)
    assert json.loads((tmp_path / "book.json").read_text(encoding="utf-8"))["entries"]
    assert md.endswith("book.md") and js.endswith("book.json")


def test_book_bible_ui_strings_are_translated_and_catalogs_stay_sorted():
    keys = (
        "全书设定集", "全书设定集…",
        "按出现次数排序的已确认、自动锁定人名、地名、术语与概念；"
        "自动锁定来自自动抽取，未经人工确认；待确认候选不会自动锁定。",
        "已确认 {v0} 条 · 自动锁定 {v1} 条 · 待确认 {v2} 条",
        "名称", "译名", "类别", "出现次数",
        "状态", "已确认", "自动锁定", "待确认", "人物关系", "原文依据", "第 {v0} 段：{v1}",
        "导出 Markdown…", "导出 JSON…", "导出全书设定集", "关闭",
        "导出失败：{v0}", "暂无已确认或自动锁定条目。", "暂无有依据的人物关系。",
        "正在读取全书设定集…", "已导出：{v0}",
    )
    for code, _label in i18n.available_languages():
        catalog = json.loads(i18n.catalog_path("qt", code).read_text(encoding="utf-8"))
        missing = [key for key in keys if key not in catalog]
        assert not missing, f"{code}: 缺全书设定集界面词条 {missing}"
        assert list(catalog) == sorted(catalog), f"{code}: 目录键未排序"


def test_accept_candidates_locks_terms_and_entities_in_one_batch(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    job_id = "bookbible273accept01"
    state = core.new_job_state("book.docx")
    state.update(
        p1_done=True, p2_done=True, stage="GLOSSARY_FROZEN",
        paras=[
            "The bad patch is near Undershaft.",
            "Undershaft Hall stands by the bad patch.",
        ],
        pairs=[
            {"source": "The bad patch is near Undershaft.",
             "target": "坏区在安德沙夫特附近。"},
            {"source": "Undershaft Hall stands by the bad patch.",
             "target": "安德沙夫特礼堂在坏区旁。"},
        ],
        glossary=core.normalize_glossary([{
            "id": "term-bad", "source": "bad patch", "target": "坏区",
            "preferred": "坏区", "proposed_target": "坏区",
            "forbidden": ["坏区"], "behavior": "translate",
            "status": "candidate", "source_aliases": ["bad patches"],
            "scope": "section:s1",
        }]),
        entity_registry=[{
            "id": "ent-undershaft", "source_form": "Undershaft",
            "preferred_target": "", "observed_target": "安德沙夫特",
            "entity_type": "place", "aliases": ["Under"],
            "occurrences": [0, 1], "status": "observed",
            "scope": "section:s1",
            "provenance": "generated_observation",
            "observations": [{"target": "安德沙夫特", "segment_id": 0,
                              "provenance": "generated_observation"}],
        }],
    )
    core.save_job_state(job_id, state)
    before = core.load_job_state(job_id)
    versions_before = len(before.get("glossary_versions") or [])
    bible = book_bible.build_book_bible(before)
    bad = next(item for item in bible["candidates"]
               if item["source"] == "bad patch")
    under = next(item for item in bible["candidates"]
                 if item["source"] == "Undershaft")
    assert bad["kind"] == "term" and under["kind"] == "entity"

    message = workspace.accept_book_bible_candidates(job_id, [
        {"id": bad["id"], "source": "bad patch", "target": "坏补丁",
         "kind": "term", "aliases": ["bad patches", "补丁"]},
        {"id": under["id"], "source": "Undershaft", "target": "安德沙夫特",
         "kind": "entity", "entity_type": "place",
         "aliases": ["Undershaft Hall"]},
        {"source": "no target", "target": "   "},
    ])
    assert "已接受 2 条" in message and "已跳过 1 条" in message
    after = core.load_job_state(job_id)
    entries = [entry for entry in after["glossary"]
               if entry["source"] == "bad patch"]
    assert len(entries) == 1 and entries[0]["id"] == "term-bad"
    assert entries[0]["status"] == "locked"
    assert entries[0]["preferred"] == "坏补丁"
    assert entries[0]["target"] == "坏补丁"
    assert entries[0]["scope"] == "document"
    assert set(entries[0]["source_aliases"]) == {"bad patches", "补丁"}
    assert entries[0]["forbidden"] == ["坏区"]
    assert len(after.get("glossary_versions") or []) == versions_before + 1
    entity = next(record for record in after["entity_registry"]
                  if record["source_form"] == "Undershaft")
    assert entity["status"] == "locked"
    assert entity["preferred_target"] == "安德沙夫特"
    assert entity["entity_type"] == "place"
    assert entity["scope"] == "document"
    assert set(entity["aliases"]) == {"Under", "Undershaft Hall"}
    assert [(pair["source"], pair["target"]) for pair in after["pairs"]] \
        == [(pair["source"], pair["target"]) for pair in before["pairs"]]
    assert after["pairs"][0].get("stale_due_to_glossary") is True

    rebuilt = book_bible.build_book_bible(after)
    confirmed = {item["source"]: item for item in rebuilt["confirmed"]}
    assert confirmed["bad patch"]["preferred_target"] == "坏补丁"
    assert confirmed["bad patch"]["occurrences"] >= 1
    assert confirmed["Undershaft"]["category"] == "place"
    assert "Undershaft Hall" in confirmed["Undershaft"]["aliases"]
    assert all(item["source"] not in {"bad patch", "Undershaft"}
               for item in rebuilt["candidates"])
    repairs = consistency_repair.suggestions(after)
    assert any("坏补丁" in change["after"]
               for item in repairs for change in item.get("changes") or [])

    workspace.accept_book_bible_candidates(job_id, [{
        "source": "New Term", "target": "新术语", "kind": "term",
        "aliases": ["NT"],
    }])
    added = next(entry for entry in core.load_job_state(job_id)["glossary"]
                 if entry["source"] == "New Term")
    assert added["status"] == "locked"
    assert added["source_aliases"] == ["NT"]

    with pytest.raises(workspace.AdapterError):
        workspace.accept_book_bible_candidates(
            job_id, [{"source": "empty", "target": ""}])


def test_model_reviewed_entity_is_not_reported_as_human_confirmed():
    """#1052 follow-up: entity status=reviewed is model review, not human confirmation."""
    state = {
        "paras": ["Alan met Bella."],
        "pairs": [{"source": "Alan met Bella.", "target": "艾伦遇见了贝拉。"}],
        "entity_registry": [
            {"id": "ent-alan", "source_form": "Alan", "preferred_target": "艾伦",
             "status": "reviewed", "provenance": "reviewed", "entity_type": "person"},
            {"id": "ent-bella", "source_form": "Bella", "preferred_target": "贝拉",
             "status": "human_accepted", "provenance": "human_accepted",
             "entity_type": "person"},
        ],
    }
    bible = book_bible.build_book_bible(state)
    confirmed_sources = {entry["source"] for entry in bible["confirmed"]}
    assert "Bella" in confirmed_sources
    assert "Alan" not in confirmed_sources
    reviewed = next(entry for entry in bible["candidates"]
                    if entry["source"] == "Alan")
    assert reviewed["confirmed"] is False
    assert reviewed["status"] == "candidate"
    assert reviewed["proposed_target"] == "艾伦"
    assert [record["source_form"]
            for record in book_bible.confirmed_entity_records(state)] == ["Bella"]
    assert bible["stats"]["confirmed"] == 1


def test_honorifics_are_not_pending_candidates():
    state = {
        "paras": ["Mr. Bennet arrived at Longbourn.",
                  "Mr. Bennet spoke to the housekeeper.",
                  "Mr. Bennet left before dinner."],
        "pairs": [],
    }
    bible = book_bible.build_book_bible(state)
    sources = {entry["source"] for entry in bible["candidates"]}
    assert "Mr" not in sources
    assert all(entry["source"] != "Mr" for entry in bible["entries"])
