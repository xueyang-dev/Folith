"""Table-driven regressions for unregistered person-name consistency."""
from __future__ import annotations

import copy
import json

import pytest

import core
from folith import consistency_repair, consistency_report


def _pairs(rows):
    return [{"source": source, "target": target} for source, target in rows]


def _build(pairs, *, glossary=(), registry=()):
    state = {
        "pairs": pairs,
        "paras": [pair["source"] for pair in pairs],
        "glossary": list(glossary),
        "entity_registry": list(registry),
    }
    before = json.dumps(state, ensure_ascii=False, sort_keys=True)
    report = consistency_report.build_report(state, job_id="job-names")
    assert json.dumps(state, ensure_ascii=False, sort_keys=True) == before
    return report, state


# (name, rows, expected_source, expected_observed, expected_indexes)
TRUE_POSITIVES = [
    ("en_barlasch", [
        ("Barlasch entered the room.", "巴拉斯克走进房间。"),
        ("Everyone trusted Barlasch.", "大家都信任巴尔拉什。"),
        ("Barlasch said nothing.", "巴巴拉什什么也没说。"),
    ], "Barlasch", {"巴尔拉什", "巴巴拉什"}, [0, 1, 2]),
    ("ru_declined_barlasch", [
        ("Барлаш вошёл в комнату.", "巴拉斯克走进房间。"),
        ("Все доверяли Барлашу.", "大家都信任巴尔拉什。"),
        ("Барлаша уже не было дома.", "巴巴拉什已经不在家了。"),
    ], "Барлаш", {"巴尔拉什", "巴巴拉什"}, [0, 1, 2]),
    ("classical_kongzi", [
        ("孔子曰學而時習之。", "孔子说学习并且按时温习。"),
        ("孔子曰溫故而知新。", "孔夫子说温故而知新。"),
        ("孔子曰三人行必有我師。", "孔子说几个人一起走必有我的老师。"),
    ], "孔子", {"孔夫子"}, [0, 1, 2]),
    ("zh_en_zhang_san", [
        ("张三说他要来了。", "Zhang San said he was coming."),
        ("张三问道这是什么。", "Chang San asked what this was."),
        ("张三说道明天见。", "Zhang San said see you tomorrow."),
    ], "张三", {"Chang San"}, [0, 1, 2]),
]


@pytest.mark.parametrize(
    "name,rows,expected_source,expected_observed,expected_indexes",
    TRUE_POSITIVES,
    ids=[case[0] for case in TRUE_POSITIVES],
)
def test_unregistered_name_variants_appear_in_book_report(
    name, rows, expected_source, expected_observed, expected_indexes,
):
    report, _state = _build(_pairs(rows))
    conflicts = [item for item in report["conflicts"]
                 if item["source"] == expected_source]
    assert len(conflicts) == 1, (name, report["conflicts"])
    conflict = conflicts[0]
    assert conflict["kind"] == "entity_conflict"
    assert conflict["severity"] == "actionable"
    assert expected_observed <= set(conflict["observed_targets"])
    assert [loc["segment_index"] for loc in conflict["locations"]] == expected_indexes
    assert conflict["repair_available"] is True
    assert conflict["repair_id"]


def test_weak_registered_record_gets_unrecorded_variant_reported():
    rows = [
        ("Barlasch entered the room.", "巴拉斯克走进房间。"),
        ("Everyone trusted Barlasch.", "大家都信任巴尔拉什。"),
        ("Barlasch said nothing.", "巴巴拉什什么也没说。"),
    ]
    registry = [{
        "id": "entity-barlasch",
        "source_form": "Barlasch",
        "preferred_target": "巴拉斯克",
        "observed_target": "巴拉斯克",
        "entity_type": "person",
        "status": "observed",
        "provenance": "generated_observation",
        "observations": [
            {"target": "巴拉斯克", "segment_id": 0,
             "provenance": "generated_observation"},
            {"target": "巴尔拉什", "segment_id": 1,
             "provenance": "generated_observation"},
        ],
        "occurrences": [0, 1],
    }]
    report, state = _build(_pairs(rows), registry=registry)
    conflict = next(item for item in report["conflicts"]
                    if item["source"] == "Barlasch")
    assert "巴巴拉什" in conflict["observed_targets"]
    assert [loc["segment_index"] for loc in conflict["locations"]] == [0, 1, 2]
    suggestion = consistency_repair.find(state, conflict["repair_id"])
    assert suggestion is not None
    assert sorted(row["index"] for row in suggestion["changes"]) == [1, 2]


# (name, rows, expected_conflict_count)
FALSE_POSITIVES = [
    ("en_ordinary_capitalised_words", [
        ("Meeting ended early.", "会议提前结束。"),
        ("Meeting was noisy.", "集会十分吵闹。"),
        ("The Weather changed.", "天气变了。"),
        ("The Weather stayed.", "天气没变。"),
        ("English is easy to learn.", "英语容易学。"),
        ("English is widely used.", "英文使用很广。"),
    ], 0),
    ("en_sentence_start_words", [
        ("Morning came slowly.", "清晨慢慢到来。"),
        ("Morning felt cold.", "早晨很冷。"),
        ("Suddenly the door opened.", "突然门开了。"),
        ("Suddenly the room went quiet.", "忽然房间安静下来。"),
    ], 0),
    ("en_different_people_shared_surname", [
        ("John Smith arrived.", "约翰·史密斯到了。"),
        ("Mary Smith left.", "玛丽·斯密斯离开了。"),
        ("John Smith spoke.", "约翰·史密斯发言了。"),
        ("Mary Smith smiled.", "玛丽·斯密斯微笑了。"),
    ], 0),
    ("en_title_shared_surname", [
        ("Mr. Barlasch arrived.", "巴拉斯克先生到了。"),
        ("Mrs. Barlasch left.", "巴拉斯克太太离开了。"),
        ("Mr. Barlasch spoke.", "巴拉斯克先生发言了。"),
        ("Mrs. Barlasch smiled.", "巴拉斯克太太微笑了。"),
    ], 0),
    ("en_consistent_with_possessive", [
        ("Barlasch came home.", "巴拉斯克回到家。"),
        ("Barlasch's hat was old.", "巴拉斯克的帽子很旧。"),
        ("People trusted Barlasch.", "大家信任巴拉斯克。"),
    ], 0),
    ("ru_consistent_declined_name", [
        ("Барлаш вошёл в комнату.", "巴拉斯克走进房间。"),
        ("Все доверяли Барлашу.", "大家都信任巴拉斯克。"),
        ("Барлаша уже не было дома.", "巴拉斯克已经不在家了。"),
    ], 0),
    ("classical_ordinary_noun", [
        ("先生曰學而時習之。", "老师说学习并且按时温习。"),
        ("先生曰溫故而知新。", "老师又说温故而知新。"),
    ], 0),
    ("ru_ordinary_words_near_a_capital", [
        ("Зина взяла чашку.", "季娜拿起一杯茶。"),
        ("Тогда Зина ушла.", "季娜带走了一张纸。"),
        ("Все ждали, и Зина пришла.", "大家等着，季娜买来一切。"),
    ], 0),
    ("en_suffix_and_neighbouring_words", [
        ("He flew with Ilan.", "他和伊兰已经起飞。"),
        ("Then Ilan spoke.", "然后伊兰当众发言。"),
        ("They met Ilan again.", "他们又遇见伊兰打球。"),
        ("The Californians left.", "加利福尼亚人走了。"),
        ("The Californians stayed.", "加利福尼亚原住民留下。"),
    ], 0),
    ("zh_en_ordinary_noun", [
        ("老师说他要来了。", "The teacher said he was coming."),
        ("老师问道这是什么。", "The teacher asked what this was."),
    ], 0),
]


@pytest.mark.parametrize(
    "name,rows,expected_conflicts", FALSE_POSITIVES,
    ids=[case[0] for case in FALSE_POSITIVES],
)
def test_unregistered_name_scan_avoids_noise(name, rows, expected_conflicts):
    report, _state = _build(_pairs(rows))
    assert report["summary"]["total_conflicts"] == expected_conflicts, (
        name, report["conflicts"])


def test_preview_and_approval_never_automatic(tmp_path, monkeypatch):
    from folith.storage import job_repository as repo

    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    repo.invalidate_cache()
    try:
        pairs = _pairs([
            ("Barlasch entered the room.", "巴拉斯克走进房间。"),
            ("Everyone trusted Barlasch.", "大家都信任巴尔拉什。"),
            ("Barlasch said nothing.", "巴巴拉什什么也没说。"),
        ])
        state = core.new_job_state("barlasch.docx")
        state.update(pairs=copy.deepcopy(pairs),
                     paras=[pair["source"] for pair in pairs],
                     target_lang="简体中文")
        core.save_job_state("barlasch-job", state)
        stored = core.load_job_state("barlasch-job")
        report = consistency_report.build_report(stored, job_id="barlasch-job")
        conflict = next(item for item in report["conflicts"]
                        if item["source"] == "Barlasch")

        # Previewing and listing suggestions never writes the task state.
        before = json.dumps(stored, ensure_ascii=False, sort_keys=True)
        preview = consistency_repair.preview(stored, conflict["repair_id"])
        suggestions = consistency_repair.suggestions(stored)
        assert json.dumps(stored, ensure_ascii=False, sort_keys=True) == before
        assert suggestions and preview["source"] == "Barlasch"
        assert [row["index"] for row in preview["changes"]] == [1, 2]

        applied = core.apply_consistency_repair(
            "barlasch-job", preview, [2])
        assert applied["changed"] == 1
        persisted = core.load_job_state("barlasch-job")
        assert [pair["target"] for pair in persisted["pairs"]] == [
            "巴拉斯克走进房间。",
            "大家都信任巴尔拉什。",
            "巴拉斯克什么也没说。",
        ]
        assert any(record.get("source_form") == "Barlasch"
                   and record.get("status") == "locked"
                   for record in persisted["entity_registry"])
    finally:
        repo.invalidate_cache()


def test_names_in_other_scripts_get_distinct_ids():
    from folith import consistency
    pairs = [{"source": f"Вчера {name} пришёл домой. Потом Наташа увидела, что {name} спит.",
              "target": f"Yesterday {form} came home. Then {form} slept."}
             for name, form in (("Раскольников", "Raskolnikov"), ("Раскольников", "Raskolnikoff"),
                                ("Свидригайлов", "Svidrigailov"), ("Свидригайлов", "Svidrigaylov"))]
    found = consistency.unregistered_name_conflicts({"pairs": pairs})
    ids = [item["id"] for item in found]
    assert all(len(item) > len("unregistered-") for item in ids)
    assert len(ids) == len(set(ids))
