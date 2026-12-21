"""OC-296 review: human glossary rows survive locked-entity conflicts.

Human-authored rows (user/local_termbase/project_override evidence) must stay
in the persisted glossary even when they share a name with a manually locked
entity.  They are hidden from the current batch prompt instead of being
deleted.  Model/auto rows (auto_term_entries, origin=auto_frozen, or no
human-source evidence) are still filtered.  The auto-freeze path must preserve
the same separation.
"""
from __future__ import annotations

from pathlib import Path

import pytest

import core
from folith.engine import glossary_ops
from folith.entity_registry import EntityRegistry

TARGET_LANG = "简体中文"
NAME_TARGET = "玛拉·凯斯特雷尔"


@pytest.fixture
def pipeline_env(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    from folith.storage import job_repository as repository
    from folith.storage import state_journal
    from folith import terminology

    repository.invalidate_cache()
    state_journal.reset_dir_cache()
    terminology.reset_compiled_glossary_cache()
    terminology.reset_segment_matcher_cache()
    terminology.reset_term_pattern_cache()
    try:
        yield tmp_path
    finally:
        repository.invalidate_cache()
        state_journal.reset_dir_cache()
        terminology.reset_compiled_glossary_cache()
        terminology.reset_segment_matcher_cache()
        terminology.reset_term_pattern_cache()


# ---------------------------------------------------------------------------
# OC-296 review: human-authored glossary rows must survive locked-entity
# conflicts (never deleted); only model/auto rows are filtered, and conflicting
# human rows stay in state while being hidden from the current batch prompt.
# ---------------------------------------------------------------------------

def _locked_mara_registry() -> list[dict]:
    registry = EntityRegistry()
    record = registry.lock("Mara Kestrel", NAME_TARGET, entity_type="person",
                           note="人工锁定实体")
    record["aliases"] = ["Mara", "Kestrel"]
    return registry.to_list()


def _human_glossary_row(source: str, target: str, *, status: str,
                        evidence_type: str, entry_id: str) -> dict:
    return {
        "id": entry_id,
        "source": source,
        "target": target,
        "preferred": target,
        "proposed_target": target,
        "behavior": "translate",
        "status": status,
        "scope": "document",
        "evidence": [{
            "evidence_type": evidence_type,
            "source_name": {
                "user": "人工术语表",
                "local_termbase": "本地术语库",
                "project_override": "项目术语覆盖",
                "model_knowledge": "自动抽取",
            }.get(evidence_type, "来源"),
            "note": "人工来源证据",
        }],
    }


def _auto_glossary_row(source: str, target: str, *, status: str = "candidate",
                       origin: str = "", evidence_type: str | None = "model_knowledge",
                       entry_id: str = "") -> dict:
    row = {
        "source": source,
        "target": target,
        "preferred": target,
        "proposed_target": target,
        "behavior": "translate",
        "status": status,
        "scope": "document",
    }
    if entry_id:
        row["id"] = entry_id
    if origin:
        row["origin"] = origin
    if evidence_type:
        row["evidence"] = [{
            "evidence_type": evidence_type,
            "source_name": "自动抽取",
            "note": "模型自动抽取",
        }]
    return row


def test_conflicting_human_glossary_rows_are_preserved_and_hidden_from_batch(pipeline_env):
    job_id = "oc296-human-glossary"
    state = core.new_job_state("human_glossary.docx")
    state.update({
        "paras": ["Mara Kestrel crossed the harbor."] * 4,
        "pairs": [],
        "p1_done": True,
        "p2_done": False,
        "target_lang": TARGET_LANG,
        "entity_registry": _locked_mara_registry(),
    })
    human_rows = [
        # Ticket wording: user-evidenced confirmed row with same name as the
        # locked entity must not be deleted.
        _human_glossary_row("Mara Kestrel", "人工确认译名", status="confirmed",
                            evidence_type="user", entry_id="human-confirmed"),
        _human_glossary_row("Mara", "人工本地译名", status="provisional",
                            evidence_type="local_termbase", entry_id="human-local"),
        _human_glossary_row("Kestrel's", "人工项目译名", status="provisional",
                            evidence_type="project_override",
                            entry_id="human-project"),
        # Non-conflicting human row must stay visible to the batch as before.
        _human_glossary_row("Harbor", "港口", status="confirmed",
                            evidence_type="user", entry_id="human-harbor"),
    ]
    generated_conflicts = [
        _auto_glossary_row("Mara Kestrel", "模型冲突译名", status="candidate",
                           evidence_type="model_knowledge",
                           entry_id="auto-model"),
        # A generated row without user evidence is auto/model source too.
        _auto_glossary_row("Kestrel", "无证据自动译名", status="provisional",
                           evidence_type=None, entry_id="auto-no-evidence"),
        _auto_glossary_row("Kestrel's", "自动冻结冲突译名", status="locked",
                           origin="auto_frozen", evidence_type="user",
                           entry_id="auto-frozen"),
    ]
    state["glossary"] = human_rows + generated_conflicts
    # auto_term_entries are auto source even if their evidence is user-like.
    state["auto_term_entries"] = [
        _auto_glossary_row("Mara", "自动术语表译名", status="candidate",
                           evidence_type="user", entry_id="auto-term-user-evidence"),
    ]
    core.save_job_state(job_id, state)

    loaded = core.load_job_state(job_id)
    working = glossary_ops.prepare_working_glossary(
        job_id, loaded, [], strict_terminology_governance=False)
    core.save_job_state(job_id, loaded)
    persisted = core.load_job_state(job_id)["glossary"]

    # All human rows stay in persisted state; none are silently deleted.
    for row in human_rows:
        found = [item for item in persisted
                 if item["id"] == row["id"] and item["target"] == row["target"]]
        assert found, f"human glossary row disappeared: {row}"
        assert found[0]["evidence"][0]["evidence_type"] == \
            row["evidence"][0]["evidence_type"]

    # Generated/auto rows still conflict-filtered, including auto_term_entries,
    # origin=auto_frozen and no-evidence rows.
    persisted_targets = {item["target"] for item in persisted}
    for row in generated_conflicts:
        assert row["target"] not in persisted_targets, row
    assert "自动术语表译名" not in persisted_targets
    assert persisted_targets >= {"人工确认译名", "人工本地译名", "人工项目译名",
                                 "港口"}

    # Conflicting human rows are preserved in state but excluded from this
    # batch's returned working glossary (so they do not enter the prompt).
    working_targets = {item["target"] for item in working}
    assert "港口" in working_targets
    for target in ("人工确认译名", "人工本地译名", "人工项目译名"):
        assert target not in working_targets, target


def test_auto_freeze_keeps_conflicting_human_rows_and_filters_generated(pipeline_env):
    job_id = "oc296-auto-freeze-human"
    paras = [
        "The iGhetti gathered at the square.",
        "The iGhetti's elders remembered the treaty.",
        "Every iGhetti carried a lantern past the harbor.",
        "The Gauf brother met the iGhetti at the gate.",
        "Both iGhetti ships left before dawn.",
    ]
    state = core.new_job_state("auto_freeze_human.docx")
    state.update({
        "paras": paras,
        "pairs": [],
        "p1_done": True,
        "p2_done": False,
        "target_lang": TARGET_LANG,
        "entity_registry": _locked_mara_registry(),
        "glossary": [
            _human_glossary_row("Mara Kestrel", "人工确认保留", status="confirmed",
                                evidence_type="user", entry_id="freeze-human-user"),
            _human_glossary_row("Kestrel", "人工本地保留", status="provisional",
                                evidence_type="local_termbase",
                                entry_id="freeze-human-local"),
            _human_glossary_row("Mara", "人工项目保留", status="provisional",
                                evidence_type="project_override",
                                entry_id="freeze-human-project"),
            _auto_glossary_row("Mara Kestrel", "模型冲突译名", status="provisional",
                               evidence_type="model_knowledge",
                               entry_id="freeze-auto-conflict"),
            _auto_glossary_row("Kestrel", "自动冻结冲突译名", status="locked",
                               origin="auto_frozen", evidence_type="user",
                               entry_id="freeze-auto-frozen"),
            _auto_glossary_row("the iGhetti", "伊盖蒂人", status="candidate",
                               evidence_type="model_knowledge",
                               entry_id="freeze-promote"),
        ],
    })
    core.save_job_state(job_id, state)

    loaded = core.load_job_state(job_id)
    working = glossary_ops.prepare_working_glossary(
        job_id, loaded, [], strict_terminology_governance=False)
    core.save_job_state(job_id, loaded)
    final_state = core.load_job_state(job_id)
    persisted = final_state["glossary"]
    persisted_targets = {entry["target"] for entry in persisted}

    # Auto-freeze still promotes the high-frequency non-conflicting auto term
    # and records a version; human conflict rows survive in state and frozen
    # snapshot, while generated conflict rows are filtered.
    promoted = next(entry for entry in persisted if entry["source"] == "the iGhetti")
    assert promoted["status"] == "locked"
    assert promoted["origin"] == "auto_frozen"
    frozen = final_state["glossary_frozen"]
    assert frozen is not None
    frozen_targets = {entry["target"] for entry in frozen["entries"]}
    assert frozen_targets >= {"伊盖蒂人", "人工确认保留", "人工本地保留",
                              "人工项目保留"}
    assert "模型冲突译名" not in persisted_targets
    assert "模型冲突译名" not in frozen_targets
    assert "自动冻结冲突译名" not in persisted_targets
    assert "自动冻结冲突译名" not in frozen_targets

    working_targets = {entry["target"] for entry in working}
    assert "伊盖蒂人" in working_targets
    for target in ("人工确认保留", "人工本地保留", "人工项目保留"):
        assert target not in working_targets


def test_auto_freeze_direct_call_preserves_human_conflicts_but_hides_from_batch(pipeline_env):
    job_id = "oc296-direct-auto-freeze"
    state = core.new_job_state("direct_auto_freeze.docx")
    state.update({
        "paras": ["Harbor note."],
        "pairs": [],
        "p1_done": True,
        "p2_done": False,
        "target_lang": TARGET_LANG,
        "entity_registry": _locked_mara_registry(),
        "glossary": [],
    })
    working = [
        _human_glossary_row("Kestrel's", "人工直接保留", status="confirmed",
                            evidence_type="user", entry_id="direct-human-conflict"),
        _human_glossary_row("Harbor", "港口", status="provisional",
                            evidence_type="project_override",
                            entry_id="direct-human-visible"),
        _auto_glossary_row("Mara Kestrel", "直接模型冲突", status="provisional",
                           evidence_type="model_knowledge",
                           entry_id="direct-auto-conflict"),
    ]
    visible = glossary_ops.auto_freeze_core_glossary(
        job_id, state, working, state["paras"],
        strict_terminology_governance=False)
    persisted = state["glossary"]
    persisted_targets = {entry["target"] for entry in persisted}
    visible_targets = {entry["target"] for entry in visible}
    assert "人工直接保留" in persisted_targets
    assert "港口" in persisted_targets and "港口" in visible_targets
    assert "直接模型冲突" not in persisted_targets
    assert "人工直接保留" not in visible_targets
    assert "直接模型冲突" not in visible_targets
