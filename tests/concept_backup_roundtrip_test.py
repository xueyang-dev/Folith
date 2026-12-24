"""#976 A2：旧版本（0.9.1）读写一次任务，分译字段不丢。

``fixtures/concept_cards_v091.py`` 是 ``git show 9f87af5f:folith/concept_cards.py``
的原样拷贝，用它当旧版的归一化与记录决策代码。
"""
import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402

import core  # noqa: E402
from folith import concept_cards as cc, state_migration  # noqa: E402

spec = importlib.util.spec_from_file_location(
    "folith._concept_cards_v091", ROOT / "tests/fixtures/concept_cards_v091.py")
old = importlib.util.module_from_spec(spec)
spec.loader.exec_module(old)

VARIANTS = [{"target": "银行", "context_cues": ["money"]},
            {"target": "河岸", "context_cues": ["river"]}]
NEW = {"contextual_variants": VARIANTS,
       "rejected_alternatives": [{"target": "堤", "reason": "太窄"}],
       "related_terms": ["shore"], "scope_note": "仅本书",
       "evidence_anchors": ["p1"], "status": "confirmed"}


def _new_saves(tmp_path, monkeypatch, members=("bank",)):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    monkeypatch.setenv("FOLITH_OUTPUT_DIR", str(tmp_path))
    state = core.new_job_state("a.txt")
    decisions = state["concept_decisions"] or {}
    cc.record_concept_decision(decisions, member_keys=list(members), **NEW)
    state["concept_decisions"] = decisions
    core.save_job_state("job", state)


def _old_reads_and_writes(tmp_path, change=None):
    path = tmp_path / "job" / "state.json"
    state = json.loads(path.read_text(encoding="utf-8"))
    decisions = old.normalize_concept_decisions(state["concept_decisions"])
    if change:
        change(decisions)
    state["concept_decisions"] = decisions
    path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")


def _cards(tmp_path):
    return core.load_job_state("job")["concept_decisions"]["cards"]


def test_old_version_round_trip_keeps_new_fields(tmp_path, monkeypatch):
    _new_saves(tmp_path, monkeypatch)
    before = _cards(tmp_path)
    _old_reads_and_writes(tmp_path)
    stripped = json.loads((tmp_path / "job/state.json").read_text("utf-8"))
    assert "contextual_variants" not in next(
        iter(stripped["concept_decisions"]["cards"].values()))
    assert _cards(tmp_path) == before
    # 新版再存一次，恢复后的内容落盘，副本仍在。
    core.save_job_state("job", core.load_job_state("job"))
    saved = json.loads((tmp_path / "job/state.json").read_text("utf-8"))
    assert saved["concept_decisions"]["cards"] == before
    assert saved["concept_decisions_backup"]["cards"]


def test_decision_made_in_old_version_is_not_overwritten(tmp_path, monkeypatch):
    _new_saves(tmp_path, monkeypatch)
    _old_reads_and_writes(tmp_path, lambda d: old.record_concept_decision(
        d, member_keys=["bank"], preferred_target="银行"))
    card = next(iter(_cards(tmp_path).values()))
    assert card["preferred_target"] == "银行"
    assert not any(field in card for field in NEW)


def test_split_in_old_version_keeps_fields_on_the_remaining_card(tmp_path, monkeypatch):
    _new_saves(tmp_path, monkeypatch, members=("bank", "banks"))
    _old_reads_and_writes(tmp_path, lambda d: old.split_concept_card(d, "bank", "banks"))
    card = next(iter(_cards(tmp_path).values()))
    assert card["member_keys"] == ["bank"]
    assert card["contextual_variants"][0]["target"] == "银行"


def test_cleared_fields_stay_cleared_and_old_tasks_get_no_backup(tmp_path, monkeypatch):
    _new_saves(tmp_path, monkeypatch)
    state = core.load_job_state("job")
    cc.record_concept_decision(
        state["concept_decisions"], member_keys=["bank"], preferred_target="银行",
        **{field: ([] if isinstance(value, list) else "") for field, value in NEW.items()})
    core.save_job_state("job", state)
    assert not _cards(tmp_path)[cc.card_id(["bank"])].get("contextual_variants")
    plain = core.new_job_state("b.txt")
    core.save_job_state("plain", plain)
    assert "concept_decisions_backup" not in core.load_job_state("plain")


def _stripped_card():
    return {"member_keys": ["bank"], "preferred_target": "", "keep_variants": True,
            "exceptions": [], "decided_at": "t1", "note": ""}


def _copy(**fields):
    return {"cards": {"x": {"member_keys": ["bank"], "decided_at": "t1", **fields}}}


@pytest.mark.parametrize("backup", [
    "junk", {"cards": ["a"]}, {"cards": {"x": "junk"}},
    {"cards": {"x": {"member_keys": 3, "decided_at": "t1"}}},
    {"cards": {"x": {"member_keys": [["bank"]], "decided_at": "t1"}}},
    _copy(contextual_variants="junk"), _copy(contextual_variants=[None]),
    _copy(rejected_alternatives=7, related_terms=5, evidence_anchors=9,
          scope_note=["a"], status={"a": 1}),
    _copy(contextual_variants=[{"target": "银行", "context_cues": 4,
                                "evidence_segments": 2}]),
])
def test_damaged_backup_never_breaks_loading(backup):
    state = state_migration.migrate_state({
        "concept_decisions": {"cards": {"x": _stripped_card()}},
        "concept_decisions_backup": backup})
    decisions = state["concept_decisions"]
    assert cc.normalize_concept_decisions(decisions) == decisions


def test_restored_fields_are_new_objects():
    backup = _copy(related_terms=["shore"])
    decisions = cc.restore_decisions_from_backup(
        cc.normalize_concept_decisions({"cards": {"x": _stripped_card()}}), backup)
    decisions["cards"]["x"]["related_terms"].append("edge")
    assert backup["cards"]["x"]["related_terms"] == ["shore"]
