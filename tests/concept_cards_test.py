"""Issue #96：概念级术语决策卡片、继承与上下文例外。

失败用例先行。运行方式（项目根目录）：python tests/concept_cards_test.py
"""
import json
import random
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from folith import consistency, state_migration, terminology
from folith import concept_cards as cc
from folith.entity_registry import EntityRegistry


# ---------------- fixture ----------------

PAIRS = [
    {"source": "Kafka was born in Prague.", "target": "卡夫卡出生在布拉格。"},
    {"source": "Kafka's project was unfinished.", "target": "Kafka 的项目没有完成。"},
    {"source": "He is the Franz Kafka of our time.", "target": "他是我们时代的弗朗茨·卡夫卡。"},
    {"source": "Kafka studied law.", "target": "卡夫卡学习法律。"},
]


def _registry():
    registry = EntityRegistry()
    registry.observe("Kafka", "卡夫卡", segment_id=0, provenance="reviewed")
    registry.observe("Kafka’s Project", "Kafka 的项目", segment_id=1,
                     provenance="generated_observation")
    registry.observe("Franz Kafka", "弗朗茨·卡夫卡", segment_id=2,
                     provenance="generated_observation")
    registry.observe("Kafka", "卡夫卡", segment_id=3)
    return registry


def _concept_registry():
    """同一概念的三种 surface form：人工先用 #95 的 merge 断言同一概念。

    （#95 防护栏：相似/包含字符串不会自动连成概念，必须人工合并。）
    """
    registry = _registry()
    registry.merge_variants(["Kafka", "Kafka’s Project", "Franz Kafka"],
                            note="同一概念")
    return registry


# ---------------- 卡片构建：一个概念一张卡 ----------------

def test_one_card_per_concept_combines_forms_and_translations():
    cards = cc.build_concept_cards(_concept_registry().to_list(), PAIRS)
    kafka_cards = [c for c in cards
                   if any("kafka" in k for k in c["member_keys"])]
    # 同一概念的 Kafka / Kafka’s Project / Franz Kafka 是一张卡（#95 聚类相连）
    assert len(kafka_cards) == 1
    card = kafka_cards[0]
    keys = " ".join(card["member_keys"])
    assert "kafka" in keys
    # 各译法作为选项，带频次与段号
    targets = {o["target"] for o in card["options"]}
    assert "卡夫卡" in targets and "Kafka 的项目" in targets
    top = max(card["options"], key=lambda o: o["count"])
    assert top["target"] == "卡夫卡" and top["count"] == 2
    assert set(top["segment_indexes"]) == {0, 3}
    # 证据可追溯：带段号与原文/译文
    row = top["evidence"][0]
    assert {"segment_index", "source", "target"} <= set(row)


def test_card_with_decision_is_resolved():
    state = {}
    cards = cc.build_concept_cards(_concept_registry().to_list(), PAIRS)
    card = next(c for c in cards if any(k == "kafka" for k in c["member_keys"]))
    cc.record_concept_decision(state, card=card, preferred_target="卡夫卡",
                               note="统一")
    rebuilt = cc.build_concept_cards(_concept_registry().to_list(), PAIRS, state)
    resolved = next(c for c in rebuilt
                    if c["card_id"] == card["card_id"])
    assert resolved["decision"] is not None
    assert resolved["decision"]["preferred_target"] == "卡夫卡"


# ---------------- 决策持久化与继承 ----------------

def test_decision_persists_and_inherits_across_surface_variants():
    state = {}
    cards = cc.build_concept_cards(_concept_registry().to_list(), PAIRS)
    card = next(c for c in cards if any(k == "kafka" for k in c["member_keys"]))
    cc.record_concept_decision(state, card=card, preferred_target="卡夫卡")

    # JSON roundtrip（重启）
    state = cc.normalize_concept_decisions(json.loads(json.dumps(state)))

    # 继承：任一 surface 变体（含后来出现的新形式）都解析到同一决策
    for form in ("Kafka", "Kafka’s Project", "Franz Kafka", "Franz  Kafka"):
        hit = cc.decision_for_form(state, form)
        assert hit is not None, form
        assert hit["preferred_target"] == "卡夫卡"
        assert hit["exception"] is False


def test_new_variant_maps_to_same_card_no_duplicate_cards():
    state = {}
    cards = cc.build_concept_cards(_concept_registry().to_list(), PAIRS)
    card = next(c for c in cards if any(k == "kafka" for k in c["member_keys"]))
    cc.record_concept_decision(state, card=card, preferred_target="卡夫卡")
    # 概念后来长出新变体：探测键与 member_keys 交集命中，不产生第二张卡
    hit = cc.decision_for_keys(state, ["franz kafka", "franz  kafka"])
    assert hit is not None and hit["preferred_target"] == "卡夫卡"


# ---------------- 上下文例外 / 多义 / 文字游戏 ----------------

def test_segment_exception_overrides_document_decision():
    state = {}
    cards = cc.build_concept_cards(_concept_registry().to_list(), PAIRS)
    card = next(c for c in cards if any(k == "kafka" for k in c["member_keys"]))
    cc.record_concept_decision(state, card=card, preferred_target="卡夫卡",
                               exceptions=[{"scope": "segment:2",
                                            "target": "弗朗茨·卡夫卡",
                                            "note": "修辞"}])
    hit = cc.decision_for_form(state, "Kafka", segment_id=2)
    assert hit["preferred_target"] == "弗朗茨·卡夫卡"
    assert hit["exception"] is True
    # 其他段落仍走文档级决策
    assert cc.decision_for_form(state, "Kafka", segment_id=0)["preferred_target"] \
        == "卡夫卡"


def test_keep_variants_decision_for_wordplay_and_polysemy():
    state = {}
    cards = cc.build_concept_cards(_concept_registry().to_list(), PAIRS)
    card = next(c for c in cards if any(k == "kafka" for k in c["member_keys"]))
    cc.record_concept_decision(state, card=card, keep_variants=True,
                               note="双关，各译法符合语境")
    hit = cc.decision_for_form(state, "Kafka")
    assert hit is not None and hit["keep_variants"] is True
    # keep 决策不再产出 finding
    findings = consistency.findings(_registry().to_list(), PAIRS, state)
    assert findings == []


# ---------------- 拆分 / 不同实体 ----------------

def test_split_creates_independent_mappings():
    state = {}
    cards = cc.build_concept_cards(_concept_registry().to_list(), PAIRS)
    card = next(c for c in cards if any(k == "kafka" for k in c["member_keys"]))
    cc.record_concept_decision(state, card=card, preferred_target="卡夫卡")
    # 人工拆分：Kafka’s Project 是不同概念
    cc.split_concept_card(state, "Kafka", "Kafka’s Project", note="不同实体")
    whole = cc.decision_for_form(state, "Kafka")
    project = cc.decision_for_form(state, "Kafka’s Project")
    assert whole["preferred_target"] == "卡夫卡"
    assert project is None  # 拆出去后不再继承整个概念的决策


def test_distinct_entities_with_similar_names_do_not_share_card():
    # 相似字符串、不同概念：各自有竞争译法时，各自成卡，绝不合并成一张
    records = EntityRegistry()
    records.observe("Stark", "斯塔克", segment_id=0)
    records.observe("Stark", "施塔克", segment_id=1)
    records.observe("Start", "起点", segment_id=2)
    records.observe("Start", "起始", segment_id=3)
    pairs = [
        {"source": "Stark spoke.", "target": "斯塔克说话。"},
        {"source": "Stark spoke again.", "target": "施塔克说话。"},
        {"source": "From the start.", "target": "从起点开始。"},
        {"source": "The start line.", "target": "起始线。"},
    ]
    cards = cc.build_concept_cards(records.to_list(), pairs)
    assert len(cards) == 2
    key_sets = [set(c["member_keys"]) for c in cards]
    assert key_sets[0] & key_sets[1] == set()


# ---------------- finding 集成：继承而非矛盾卡 ----------------

def test_findings_attach_inherited_decision_and_skip_resolved():
    state = {}
    cards = cc.build_concept_cards(_concept_registry().to_list(), PAIRS)
    card = next(c for c in cards if any(k == "kafka" for k in c["member_keys"]))
    cc.record_concept_decision(state, card=card, preferred_target="卡夫卡")

    # 基线对照：无决策时，多记录同名概念产出互相独立的 finding（旧行为）
    baseline = consistency.findings(_concept_registry().to_list(), PAIRS)
    assert len(baseline) >= 1

    inherited = consistency.findings(_concept_registry().to_list(), PAIRS, state)
    # 已决定概念：仍有漂移的 finding 带 concept_card_id + inherited_preferred
    assert inherited, "漂移存在时应产出带继承信息的 finding"
    for finding in inherited:
        assert finding.get("inherited_preferred") == "卡夫卡"
        assert finding.get("concept_card_id")


def test_findings_compatible_without_decisions():
    # decisions=None 时行为与历史完全一致
    legacy = consistency.findings(_registry().to_list(), PAIRS)
    assert legacy == consistency.findings(_registry().to_list(), PAIRS, None)


# ---------------- 状态持久化 ----------------

def test_normalize_and_state_migration():
    raw = {"cards": {"x": {"member_keys": ["A", "b"], "preferred_target": "译名",
                           "exceptions": [{"scope": "segment:3", "target": "例外"}]}},
           "log": "garbage"}
    decisions = cc.normalize_concept_decisions(raw)
    assert decisions["version"] == 1
    card = decisions["cards"]["x"]
    assert card["member_keys"] == ["a", "b"]
    assert card["preferred_target"] == "译名"
    assert decisions["log"] == []
    safe = cc.normalize_concept_decisions("garbage")
    assert safe["cards"] == {} and safe["disabled"] is False

    defaults = state_migration.migrate_state({})
    assert defaults["concept_decisions"] == cc.normalize_concept_decisions(None)
    migrated = state_migration.migrate_state({"concept_decisions": raw})
    assert migrated["concept_decisions"]["cards"]["x"]["member_keys"] == ["a", "b"]


def test_disabled_switch_keeps_decisions_and_registry_evidence():
    state = {}
    cards = cc.build_concept_cards(_concept_registry().to_list(), PAIRS)
    card = next(c for c in cards if any(k == "kafka" for k in c["member_keys"]))
    cc.record_concept_decision(state, card=card, preferred_target="卡夫卡")
    state["disabled"] = True
    assert cc.build_concept_cards(_registry().to_list(), PAIRS, state) == []
    assert cc.decision_for_form(state, "Kafka") is None
    assert state["cards"], "回滚不删决策"


def test_decision_log_records_human_actions():
    state = {}
    cards = cc.build_concept_cards(_concept_registry().to_list(), PAIRS)
    card = next(c for c in cards if any(k == "kafka" for k in c["member_keys"]))
    cc.record_concept_decision(state, card=card, preferred_target="卡夫卡",
                               note="统一")
    cc.split_concept_card(state, "Kafka", "Kafka’s Project")
    actions = [(entry["action"], entry.get("card_id")) for entry in state["log"]]
    assert actions[0] == ("decide", card["card_id"])
    assert actions[1][0] == "split"


def test_registry_write_through_locks_preferred():
    registry = _concept_registry()
    state = {}
    cards = cc.build_concept_cards(registry.to_list(), PAIRS)
    card = next(c for c in cards if any(k == "kafka" for k in c["member_keys"]))
    cc.record_concept_decision(state, card=card, preferred_target="卡夫卡",
                               registry=registry)
    kafka = next(r for r in registry.records
                 if r["source_form"].casefold() == "kafka")
    assert kafka["status"] == "locked"
    assert kafka["preferred_target"] == "卡夫卡"


# ---------------- #976 可选字段（092-A1） ----------------

def test_old_task_loads_without_semantic_change():
    raw = {"cards": {"legacy": {
        "member_keys": ["Kafka", "Kafka’s Project"],
        "preferred_target": "卡夫卡",
        "keep_variants": False,
        "exceptions": [{"scope": "segment:2", "target": "弗朗茨·卡夫卡",
                        "note": "修辞"}],
        "decided_at": "2026-12-22T18:00:00+00:00",
        "note": "旧任务",
    }}}
    decisions = cc.normalize_concept_decisions(raw)
    card = decisions["cards"]["legacy"]
    assert set(card) == {
        "member_keys", "preferred_target", "keep_variants", "exceptions",
        "decided_at", "note",
    }
    assert card["member_keys"] == ["kafka", "kafka’s project"]
    assert card["preferred_target"] == "卡夫卡"
    assert card["keep_variants"] is False
    assert card["exceptions"][0]["target"] == "弗朗茨·卡夫卡"
    assert card["note"] == "旧任务"
    # Reading treats a missing status as confirmed without writing it back.
    hit = cc.decision_for_form(decisions, "Kafka")
    assert hit["preferred_target"] == "卡夫卡"
    assert hit["status"] == "confirmed"
    assert "status" not in card
    assert cc.decision_for_form(
        decisions, "Kafka", segment_id=2)["preferred_target"] == "弗朗茨·卡夫卡"
    # Round-tripping an old task does not materialize empty optional keys.
    assert cc.normalize_concept_decisions(
        json.loads(json.dumps(decisions)))["cards"]["legacy"] == card


def test_new_optional_fields_roundtrip_and_contextual_invariant():
    raw = {"cards": {"kafka": {
        "member_keys": ["Kafka", "Kafka’s Project"],
        "preferred_target": "不应保留",
        "keep_variants": False,
        "contextual_variants": [
            {"target": " 卡夫卡 ", "context_cues": ["lingering", "bank"],
             "sense_label": "人物", "rationale": "指作家本人",
             "evidence_segments": [0, 2, 2]},
            {"target": "卡夫卡的", "context_cues": ["project"],
             "sense_label": "所有格", "rationale": "指项目",
             "evidence_segments": ["3"]},
        ],
        "rejected_alternatives": [
            {"target": " 卡夫咖 ", "reason": "误译"}],
        "related_terms": ["metamorphosis", " 城堡 "],
        "scope_note": "小说段落",
        "evidence_anchors": ["Kafka was born"],
        "status": "confirmed",
    }}}
    normalized = cc.normalize_concept_decisions(raw)
    card = normalized["cards"]["kafka"]
    assert card["keep_variants"] is True
    assert card["preferred_target"] == ""
    assert card["contextual_variants"] == [
        {"target": "卡夫卡", "context_cues": ["lingering", "bank"],
         "sense_label": "人物", "rationale": "指作家本人",
         "evidence_segments": [0, 2, 2]},
        {"target": "卡夫卡的", "context_cues": ["project"],
         "sense_label": "所有格", "rationale": "指项目",
         "evidence_segments": [3]},
    ]
    assert card["rejected_alternatives"] == [
        {"target": "卡夫咖", "reason": "误译"}]
    assert card["related_terms"] == ["metamorphosis", "城堡"]
    assert card["scope_note"] == "小说段落"
    assert card["evidence_anchors"] == ["Kafka was born"]
    assert card["status"] == "confirmed"
    assert cc.normalize_concept_decisions(
        json.loads(json.dumps(normalized))) == normalized


def test_related_terms_and_evidence_anchors_only_keep_nonempty_strings():
    raw = {"cards": {"kafka": {
        "member_keys": ["Kafka"],
        "related_terms": ["metamorphosis", "", "  ", 3, None,
                          {"term": "castle"}, ["x"], " 城堡 "],
        "evidence_anchors": ["Kafka was born", "", 1, {"segment": 2},
                             ["quote"], "Franz Kafka"],
    }}}
    card = cc.normalize_concept_decisions(raw)["cards"]["kafka"]
    assert card["related_terms"] == ["metamorphosis", "城堡"]
    assert card["evidence_anchors"] == ["Kafka was born", "Franz Kafka"]
    state = {}
    cc.record_concept_decision(
        state, member_keys=["Kafka"], related_terms=["a", 1, "", {"x": 1}],
        evidence_anchors=["quote", 2, None, "  "])
    recorded = state["cards"][cc.card_id(["kafka"])]
    assert recorded["related_terms"] == ["a"]
    assert recorded["evidence_anchors"] == ["quote"]


def test_record_decision_old_params_restore_defaults_and_only_new_fields_preserve():
    state = {}
    cc.record_concept_decision(
        state, member_keys=["Kafka"], preferred_target="卡夫卡",
        keep_variants=False, exceptions=[{"scope": "segment:1",
                                          "target": "弗兰茨", "note": "例外"}],
        note="首次")
    entry_id = cc.card_id(["kafka"])
    first = state["cards"][entry_id]
    assert set(first) == {
        "member_keys", "preferred_target", "keep_variants", "exceptions",
        "decided_at", "note",
    }
    # Old parameters rebuild with their original defaults when omitted.
    cc.record_concept_decision(state, member_keys=["Kafka"],
                               preferred_target="新译名")
    second = state["cards"][entry_id]
    assert second["preferred_target"] == "新译名"
    assert second["keep_variants"] is False
    assert second["exceptions"] == []
    assert second["note"] == ""
    assert set(second) == set(first)


def test_record_decision_preserves_omitted_new_fields_and_clears_explicitly():
    state = {}
    cc.record_concept_decision(
        state, member_keys=["Kafka"],
        contextual_variants=[{
            "target": "卡夫卡", "context_cues": ["writer"],
            "sense_label": "人物", "rationale": "作者",
            "evidence_segments": [0]}],
        rejected_alternatives=[{"target": "卡夫咖", "reason": "误译"}],
        related_terms=["metamorphosis"], scope_note="小说",
        evidence_anchors=["Kafka was born"], status="confirmed",
        exceptions=[{"scope": "segment:1", "target": "弗兰茨",
                     "note": "例外"}],
        note="首次")
    entry_id = cc.card_id(["kafka"])
    first = state["cards"][entry_id]
    assert first["keep_variants"] is True and first["preferred_target"] == ""
    assert first["contextual_variants"][0]["target"] == "卡夫卡"
    assert first["rejected_alternatives"][0]["target"] == "卡夫咖"
    assert first["related_terms"] == ["metamorphosis"]
    assert first["scope_note"] == "小说"
    assert first["evidence_anchors"] == ["Kafka was born"]
    assert first["status"] == "confirmed"
    assert first["exceptions"][0]["target"] == "弗兰茨"

    # Omitting the new fields keeps their existing values; old parameters use
    # their original defaults (exceptions reset, note replaced).
    cc.record_concept_decision(state, card=first, note="更新")
    updated = state["cards"][entry_id]
    for field in ("contextual_variants", "rejected_alternatives",
                  "related_terms", "scope_note", "evidence_anchors",
                  "status"):
        assert updated[field] == first[field], field
    assert updated["exceptions"] == []
    assert updated["note"] == "更新"
    assert updated["keep_variants"] is True
    assert updated["preferred_target"] == ""

    # Explicit empty values clear each new field; explicit [] also unlocks
    # changing contextual decisions into one unified target.
    cc.record_concept_decision(
        state, card=updated, preferred_target="卡夫卡",
        keep_variants=False, contextual_variants=[],
        rejected_alternatives=[], related_terms=[], scope_note="",
        evidence_anchors=[], status="", exceptions=[], note="")
    cleared = state["cards"][entry_id]
    assert cleared["contextual_variants"] == []
    assert cleared["rejected_alternatives"] == []
    assert cleared["related_terms"] == []
    assert cleared["scope_note"] == ""
    assert cleared["evidence_anchors"] == []
    assert cleared["status"] == ""
    assert cleared["exceptions"] == []
    assert cleared["preferred_target"] == "卡夫卡"
    assert cleared["keep_variants"] is False


def test_unified_target_conflicts_with_existing_contextual_variants():
    state = {}
    cc.record_concept_decision(
        state, member_keys=["Kafka"], contextual_variants=[
            {"target": "卡夫卡", "context_cues": ["writer"]},
            {"target": "卡夫卡的", "context_cues": ["project"]},
        ])
    before = json.loads(json.dumps(state))
    with pytest.raises(ValueError, match=r"contextual_variants=\[\]"):
        cc.record_concept_decision(
            state, member_keys=["Kafka"], preferred_target="卡夫卡统一")
    assert state == before
    assert state["cards"][cc.card_id(["kafka"])]["contextual_variants"]

    cc.record_concept_decision(
        state, member_keys=["Kafka"], preferred_target="卡夫卡统一",
        contextual_variants=[])
    card = state["cards"][cc.card_id(["kafka"])]
    assert card["preferred_target"] == "卡夫卡统一"
    assert card["keep_variants"] is False
    assert card["contextual_variants"] == []


def test_contextual_limits_refuse_save_without_truncating():
    state = {}
    max_variants = [
        {"target": f"译名{i}", "context_cues": ["x" * 80] * 8}
        for i in range(6)]
    rejected = [{"target": f"排除{i}", "reason": "不用"} for i in range(20)]
    cc.record_concept_decision(
        state, member_keys=["Kafka"], contextual_variants=max_variants,
        rejected_alternatives=rejected)
    card = state["cards"][cc.card_id(["kafka"])]
    assert len(card["contextual_variants"]) == 6
    assert len(card["rejected_alternatives"]) == 20
    assert len(card["contextual_variants"][0]["context_cues"]) == 8
    assert len(card["contextual_variants"][0]["context_cues"][0]) == 80

    before = json.loads(json.dumps(state))
    bad_cases = (
        ({"contextual_variants": [{"target": f"T{i}"} for i in range(7)]}, "6"),
        ({"contextual_variants": [{"target": "T", "context_cues": ["c"] * 9}]}, "8"),
        ({"contextual_variants": [{"target": "T", "context_cues": ["x" * 81]}]}, "80"),
        ({"rejected_alternatives": [{"target": f"R{i}"} for i in range(21)]}, "20"),
    )
    for kwargs, marker in bad_cases:
        with pytest.raises(ValueError, match=marker):
            cc.record_concept_decision(state, member_keys=["Kafka"], **kwargs)
        assert state == before

    # Two contextual variants plus five rejected alternatives stay within the
    # separate limits (6 contextual, 20 rejected), and preferred_target is not
    # counted as a contextual variant.
    fresh = {}
    cc.record_concept_decision(
        fresh, member_keys=["Kafka"],
        contextual_variants=[{"target": f"分译{i}", "context_cues": ["cue"]}
                             for i in range(2)],
        rejected_alternatives=[{"target": f"排除{i}", "reason": "不用"}
                               for i in range(5)])
    fresh_card = fresh["cards"][cc.card_id(["kafka"])]
    assert len(fresh_card["contextual_variants"]) == 2
    assert len(fresh_card["rejected_alternatives"]) == 5

    # The loader keeps what is on disk; it never silently truncates either.
    raw = {"cards": {"kafka": {
        "member_keys": ["Kafka"],
        "contextual_variants": [{"target": f"T{i}"} for i in range(7)],
        "rejected_alternatives": [{"target": f"R{i}"} for i in range(21)]}}}
    loaded = cc.normalize_concept_decisions(raw)["cards"]["kafka"]
    assert len(loaded["contextual_variants"]) == 7
    assert len(loaded["rejected_alternatives"]) == 21


def test_evidence_anchors_limits_refuse_save_without_truncating():
    state = {}
    max_anchors = [f"{i}" + "引" * 199 for i in range(8)]
    cc.record_concept_decision(
        state, member_keys=["Kafka"], evidence_anchors=max_anchors)
    card = state["cards"][cc.card_id(["kafka"])]
    assert len(card["evidence_anchors"]) == 8
    assert all(len(anchor) == 200 for anchor in card["evidence_anchors"])

    before = json.loads(json.dumps(state))
    for bad, marker in (
        ([f"q{i}" for i in range(9)], "8"),
        (["x" * 201], "200"),
    ):
        with pytest.raises(ValueError, match=marker):
            cc.record_concept_decision(
                state, member_keys=["Kafka"], evidence_anchors=bad)
        assert state == before

    # Loader keeps legacy/over-limit data intact and does not truncate.
    raw = {"cards": {"kafka": {
        "member_keys": ["Kafka"],
        "evidence_anchors": [f"引文{i}" for i in range(8)] + ["长" * 201],
    }}}
    loaded = cc.normalize_concept_decisions(raw)["cards"]["kafka"]
    assert len(loaded["evidence_anchors"]) == 9
    assert loaded["evidence_anchors"][-1] == "长" * 201


def test_split_after_extension_removes_card_stored_under_old_id():
    state = {}
    cc.record_concept_decision(
        state, member_keys=["Alpha"], preferred_target="甲", note="先记")
    cc.record_concept_decision(
        state, member_keys=["Alpha", "Beta"], preferred_target="甲", note="扩展")
    old_id = cc.card_id(["alpha"])
    assert state["cards"][old_id]["member_keys"] == ["alpha", "beta"]

    cc.split_concept_card(state, "Beta", "Alpha", note="Alpha 是不同概念")
    assert set(state["cards"]) == {cc.card_id(["beta"])}
    assert cc.decision_for_form(state, "Alpha") is None
    hit = cc.decision_for_form(state, "Beta")
    assert hit is not None
    assert hit["preferred_target"] == "甲"
    assert hit["member_keys"] == ["beta"]


def test_split_concept_card_preserves_new_fields_without_materializing_missing():
    state = {}
    cc.record_concept_decision(
        state, member_keys=["Alpha", "Beta"],
        contextual_variants=[{
            "target": "甲", "context_cues": ["alpha cue"],
            "sense_label": "人物", "rationale": "说明",
            "evidence_segments": [0, 1]}],
        rejected_alternatives=[{"target": "乙", "reason": "不适用"}],
        related_terms=["Gamma"], scope_note="范围",
        evidence_anchors=["anchor"], status="confirmed", note="保留")
    cc.split_concept_card(state, "Alpha", "Beta", note="拆分")
    remaining = state["cards"][cc.card_id(["alpha"])]
    assert remaining["member_keys"] == ["alpha"]
    assert remaining["contextual_variants"][0]["target"] == "甲"
    assert remaining["contextual_variants"][0]["context_cues"] == ["alpha cue"]
    assert remaining["contextual_variants"][0]["evidence_segments"] == [0, 1]
    assert remaining["rejected_alternatives"] == [
        {"target": "乙", "reason": "不适用"}]
    assert remaining["related_terms"] == ["Gamma"]
    assert remaining["scope_note"] == "范围"
    assert remaining["evidence_anchors"] == ["anchor"]
    assert remaining["status"] == "confirmed"
    assert cc.decision_for_form(state, "Beta") is None

    old_state = {}
    cc.record_concept_decision(old_state, member_keys=["Alpha", "Beta"],
                               preferred_target="甲")
    cc.split_concept_card(old_state, "Alpha", "Beta")
    old_remaining = old_state["cards"][cc.card_id(["alpha"])]
    for field in ("contextual_variants", "rejected_alternatives",
                  "related_terms", "scope_note", "evidence_anchors",
                  "status"):
        assert field not in old_remaining

if __name__ == "__main__":
    test_one_card_per_concept_combines_forms_and_translations()
    test_card_with_decision_is_resolved()
    test_decision_persists_and_inherits_across_surface_variants()
    test_new_variant_maps_to_same_card_no_duplicate_cards()
    test_segment_exception_overrides_document_decision()
    test_keep_variants_decision_for_wordplay_and_polysemy()
    test_split_creates_independent_mappings()
    test_distinct_entities_with_similar_names_do_not_share_card()
    test_findings_attach_inherited_decision_and_skip_resolved()
    test_findings_compatible_without_decisions()
    test_normalize_and_state_migration()
    test_disabled_switch_keeps_decisions_and_registry_evidence()
    test_decision_log_records_human_actions()
    test_registry_write_through_locks_preferred()
    test_old_task_loads_without_semantic_change()
    test_new_optional_fields_roundtrip_and_contextual_invariant()
    test_related_terms_and_evidence_anchors_only_keep_nonempty_strings()
    test_record_decision_old_params_restore_defaults_and_only_new_fields_preserve()
    test_record_decision_preserves_omitted_new_fields_and_clears_explicitly()
    test_unified_target_conflicts_with_existing_contextual_variants()
    test_contextual_limits_refuse_save_without_truncating()
    test_evidence_anchors_limits_refuse_save_without_truncating()
    test_split_after_extension_removes_card_stored_under_old_id()
    test_split_concept_card_preserves_new_fields_without_materializing_missing()
    print("\n全部通过 ✅")


def test_contextual_split_decision_keeps_single_variant_card_visible():
    records = [{
        "id": "bank-1", "source_form": "bank", "aliases": [],
        "preferred_target": "银行", "observed_target": "银行",
        "status": "reviewed", "provenance": "generated_observation",
        "observations": [{"target": "银行", "segment_id": 0}],
        "occurrences": [0],
    }]
    pairs = [{"source": "The bank deposit was large.",
              "target": "银行存款很多。"}]
    decisions = {}
    cc.record_concept_decision(
        decisions, member_keys=["bank"], contextual_variants=[
            {"target": "银行", "context_cues": ["deposit"],
             "evidence_segments": [0]},
            {"target": "河岸", "context_cues": ["river"],
             "evidence_segments": [0]},
        ])
    cards = cc.build_concept_cards(records, pairs, decisions)
    assert len(cards) == 1
    assert cards[0]["decision"]["contextual_variants"]

    plain = {}
    cc.record_concept_decision(plain, member_keys=["bank"], keep_variants=True)
    assert cc.build_concept_cards(records, pairs, plain) == []
    assert cc.build_concept_cards(records, pairs, {}) == []


def test_contextual_split_card_does_not_increase_pending_attention_count():
    from folith.application import task_attention

    records = [{
        "id": "bank-1", "source_form": "bank", "aliases": [],
        "preferred_target": "银行", "observed_target": "银行",
        "status": "reviewed", "provenance": "generated_observation",
        "observations": [{"target": "银行", "segment_id": 0}],
        "occurrences": [0],
    }]
    pairs = [{"source": "The bank deposit was large.",
              "target": "银行存款很多。"}]
    decisions = {}
    cc.record_concept_decision(
        decisions, member_keys=["bank"], contextual_variants=[
            {"target": "银行", "context_cues": ["deposit"],
             "evidence_segments": [0]},
            {"target": "河岸", "context_cues": ["river"],
             "evidence_segments": [0]},
        ])
    state = {
        "pairs": pairs, "paras": [pairs[0]["source"]],
        "entity_registry": records, "concept_decisions": decisions,
        "findings": [], "document_profile": {},
    }
    assert cc.build_concept_cards(records, pairs, decisions)
    facts = task_attention.state_facts(state)
    assert facts["entities"] == []
    assert facts["attention_count"] == 0


# ---------------- 建卡提速：字面预筛必须与全量词形匹配逐项一致 ----------------

_RANDOM_POOL = [
    # 大小写 / 专名 / 冠词剥离 / 所有格
    ("Kafka", ["Kafka’s Project", "Franz Kafka"], "person", ["卡夫卡", "Kafka 的项目"]),
    ("Violet", ["Violets"], "person", ["维奥莱特", "薇奥莱特"]),
    ("the Strip", ["Strip"], "place", ["长街", "商业街"]),
    ("Poetry", ["Poetry Quarterly"], "book", ["《诗歌》", "《诗刊》"]),
    # 词形变化
    ("city", [], "place", ["城市", "都会"]),
    ("box", [], "named_object", ["箱子", "盒"]),
    ("church", [], "place", ["教堂", "礼拜堂"]),
    ("carry", [], "named_concept", ["携带", "搬运"]),
    ("tokenize", [], "named_concept", ["分词", "切分"]),
    ("algorithm", [], "named_concept", ["算法", "演算法"]),
    ("category", [], "named_concept", ["类别", "种类"]),
    ("cat", [], "named_object", ["猫", "猫咪"]),
    ("Gauf brothers", ["the Gauf brothers"], "organization", ["高夫兄弟", "高夫兄弟会"]),
    # 多词术语
    ("Franz Kafka", [], "person", ["弗朗茨·卡夫卡", "弗兰兹·卡夫卡"]),
    ("Board of Trade", [], "organization", ["贸易委员会", "商务局"]),
    ("New York City", [], "place", ["纽约市", "纽约城"]),
    ("on duty", [], "named_concept", ["值班", "值守"]),
    ("the Office", [], "organization", ["办公室", "办事处"]),
    ("AI", [], "named_concept", ["人工智能", "AI"]),
    # 非拉丁文字 / 大小写折叠边界
    ("术语", ["术语表"], "named_concept", ["术语译", "术语甲"]),
    ("模型", [], "named_concept", ["模型甲", "模型乙"]),
    ("大模型", [], "named_concept", ["大模型甲", "大模型乙"]),
    ("Москва", ["москва"], "place", ["莫斯科", "莫斯科城"]),
    ("القاهرة", ["قاهره"], "place", ["开罗", "开罗城"]),
    ("Αθήνα", [], "place", ["雅典", "雅典城"]),
    ("café", [], "place", ["咖啡馆", "咖啡店"]),
    ("Straße", ["straße"], "place", ["街道", "大街"]),
    ("İstanbul", ["istanbul"], "place", ["伊斯坦布尔", "伊斯坦堡"]),
    ("Yıldız", ["Yildiz"], "place", ["耶尔德兹", "伊尔迪兹"]),
    ("Topkapı Palace", ["Topkapi Palace"], "place", ["托普卡帕宫", "老皇宫"]),
]


def _random_concept_inputs(seed):
    rng = random.Random(seed)
    by_name = {item[0]: item for item in _RANDOM_POOL}
    chosen = rng.sample(_RANDOM_POOL, 12)
    names = {item[0] for item in chosen}
    for required in ("Kafka", "city", "Franz Kafka", "术语", "Москва",
                     "القاهرة", "Poetry", "Straße",
                     "Yıldız", "Topkapı Palace"):
        if required not in names:
            chosen.append(by_name[required])
    records = []
    for index, (source, aliases, entity_type, targets) in enumerate(chosen):
        record = {
            "id": f"rec-{seed}-{index}", "source_form": source,
            "aliases": list(aliases), "preferred_target": "",
            "observed_target": "", "entity_type": entity_type,
            "behavior": "translate", "status": "reviewed",
            "provenance": "generated_observation",
            "observations": [
                {"target": targets[0], "segment_id": index * 2},
                {"target": targets[1], "segment_id": index * 2 + 1},
            ],
            "occurrences": [index * 2, index * 2 + 1],
        }
        if rng.random() < 0.2:
            record["segment_exceptions"] = [{
                "segment_id": index * 2 + 1,
                "forms": [targets[0] + "长"],
            }]
        records.append(record)
    words = ["morning", "harbour", "keeper", "letter", "quiet", "river",
             "old", "road", "light", "stone"]
    pairs = []
    for _ in range(90):
        pieces = []
        target_parts = []
        for record in rng.sample(records, rng.choice([0, 0, 1, 1, 1, 2])):
            form = rng.choice([record["source_form"], *record["aliases"]])
            if any("\u4e00" <= ch <= "\u9fff" for ch in form):
                surface = form + ("的" if rng.random() < 0.2 else "")
            else:
                surface = rng.choice(terminology.morphological_source_forms(form))
                style = rng.choice(["keep", "lower", "upper", "title", "poss",
                                    "glue", "apos"])
                if style == "lower":
                    surface = surface.lower()
                elif style == "upper":
                    surface = surface.upper()
                elif style == "title":
                    surface = surface.title()
                elif style == "poss":
                    surface = surface + rng.choice(["'s", "’s"])
                elif style == "glue":
                    surface = "pre" + surface + "post"
                elif style == "apos":
                    surface = surface + "’"
            pieces.append(surface)
            if rng.random() < 0.6:
                target_parts.append(rng.choice(record["observations"])["target"])
        context = " ".join(rng.choice(words) for _ in range(rng.randint(0, 4)))
        pair = {
            "source": " ".join(part for part in (context, *pieces, context) if part),
            "target": "".join(target_parts) or rng.choice(["填充", "普通句子"]),
        }
        if rng.random() < 0.08:
            pair["excluded"] = True
        if rng.random() < 0.08:
            pair["readonly"] = True
        pairs.append(pair)
    filler = ("ordinary words with no registered name repeated over and over "
              "and over again ")
    while len(pairs) < 180:
        pairs.append({"source": filler * 3 + str(len(pairs)), "target": "填充"})
    return records, pairs


def test_randomized_build_and_occurrences_match_full_scan(monkeypatch):
    """固定种子随机对照：字面预筛结果与逐段全量词形匹配完全一致。"""
    from folith import consistency

    for seed in (0, 1, 7, 42, 20261225):
        records, pairs = _random_concept_inputs(seed)
        decisions = {}
        cc.record_concept_decision(
            decisions, member_keys=[records[0]["source_form"]],
            preferred_target="统一译名")
        filtered_cards = cc.build_concept_cards(records, pairs, decisions)
        filtered_rows = [
            (record, {
                (include_exceptions, usage): consistency.current_occurrences(
                    record, pairs, include_exceptions=include_exceptions,
                    usage=usage)
                for include_exceptions in (True, False)
                for usage in (None, "plain", "work_title")
            })
            for record in records
        ]
        with monkeypatch.context() as patch:
            patch.setattr(consistency, "_literal_source_hit",
                          lambda _specs, _text: True)
            full_cards = cc.build_concept_cards(records, pairs, decisions)
            assert filtered_cards == full_cards, seed
            assert len(filtered_cards) >= 1, seed
            for record, filtered in filtered_rows:
                for include_exceptions in (True, False):
                    for usage in (None, "plain", "work_title"):
                        full_rows = consistency.current_occurrences(
                            record, pairs, include_exceptions=include_exceptions,
                            usage=usage)
                        assert filtered[(include_exceptions, usage)] == full_rows, (
                            seed, record["id"], include_exceptions, usage)


def test_occurrence_scan_skips_impossible_segments_before_morphology(monkeypatch):
    from folith import consistency

    record = {
        "id": "rec-kafka", "source_form": "Kafka", "aliases": [],
        "preferred_target": "卡夫卡", "observed_target": "",
        "entity_type": "person", "behavior": "translate",
        "status": "reviewed", "provenance": "generated_observation",
        "observations": [{"target": "卡夫卡", "segment_id": 0},
                         {"target": "卡夫卡", "segment_id": 1}],
        "occurrences": [0, 1],
    }
    pairs = [
        {"source": "Kafka wrote Metamorphosis.", "target": "卡夫卡写了变形记。"},
        {"source": "A quiet morning in the harbour.", "target": "港口安静的早晨。"},
    ]
    while len(pairs) < 120:
        pairs.append({"source": f"ordinary filler sentence {len(pairs)}",
                      "target": "填充"})
    calls = []
    original = consistency.terminology.term_spans

    def counting(term, text, *args, **kwargs):
        calls.append((term, text))
        return original(term, text, *args, **kwargs)

    monkeypatch.setattr(consistency.terminology, "term_spans", counting)
    rows = consistency.current_occurrences(record, pairs)
    assert [row["index"] for row in rows] == [0]
    assert calls == [("Kafka", "Kafka wrote Metamorphosis.")]


@pytest.mark.parametrize("term,text", [
    ("istanbul", "Back in İstanbul."),
    ("Istanbul", "Back in ıstanbul."),
    ("ice", "Thin ıce."),
])
def test_prefilter_keeps_dotted_and_dotless_i(term, text):
    from folith import consistency, terminology

    assert terminology.term_matches(term, text)
    specs = consistency._literal_source_specs((term,))
    assert consistency._literal_source_hit(specs, text)


@pytest.mark.parametrize("term", ["Yıldız", "Topkapı Palace", "Işık", "İzmir"])
def test_prefilter_folds_term_and_text_alike(term):
    plain = term.replace("ı", "i").replace("İ", "I")
    specs = consistency._literal_source_specs((term,))
    for written in (term, term.upper(), plain, plain.lower()):
        text = f"Then {written} came home."
        if terminology.term_matches(term, text):
            assert consistency._literal_source_hit(specs, text), text
    assert terminology.term_matches(term, f"Then {term} came home.")


def test_prefilter_covers_every_case_insensitive_letter_pair():
    cased = [chr(i) for i in range(sys.maxunicode + 1)
             if chr(i).isalpha()
             and (chr(i).lower() != chr(i) or chr(i).upper() != chr(i))]
    groups = {}
    for ch in cased:
        for key in {ch.casefold(), ch.lower(), ch.upper().lower()}:
            groups.setdefault(key, set()).add(ch)
    for extra in ("iIİı", "sSſ", "kK\\u212a"):
        groups[extra] = set(extra)
    missed = []
    pairs = {(a, b) for group in groups.values() for a in group for b in group}
    for a, b in pairs:
        term, text = f"xq{a}zv", f"go xq{b}zv now"
        if terminology.term_matches(term, text) and not consistency._literal_source_hit(
                consistency._literal_source_specs((term,)), text):
            missed.append((term, text))
    assert not missed, missed[:10]
