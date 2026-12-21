"""OC-324 / #944 实测：Book Bible 审批 → 开工 → 涟漪预览/应用 → 重启端到端。

Synthetic four-chapter book with a 林小姐→阿岚 address turning point, one
proposal conflicting with the human-locked 林岚→阿岚 glossary entry, a locked
sentence, a human-edited sentence and an unknown-speaker sentence.  The flow
uses the real CLI entry for approval submit/approve, workspace preview/apply
(#1137/#1139), and only existing persisted fields.
"""
from __future__ import annotations

import copy
import json

import pytest

import core
from folith import book_bible
from folith import book_bible_approval_gate as gate
from folith import book_bible_runtime as runtime
from folith import models
from folith.application import operations, workspace
from folith.cli import entry
from folith.storage import job_repository as repository
from folith.storage import state_journal

JOB_ID = "oc324-e2e-approval"
FILENAME = "four_chapters.docx"
OLD_RULE = {
    "rules": [{
        "status": "approved", "version": 1, "speaker": "周衡",
        "addressee": "林岚", "usage": "address", "scope": "book",
        "rendering": "林小姐",
    }],
}


@pytest.fixture()
def e2e_env(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    repository.invalidate_cache()
    state_journal.reset_dir_cache()
    yield tmp_path
    repository.invalidate_cache()
    state_journal.reset_dir_cache()


def _book_rows():
    """Four-chapter synthetic book rows: uid, source, target, chapter, extra."""
    return [
        (
            "c1",
            "第一章：周衡称林小姐为大小姐。",
            "第一章：周衡称林小姐为大姐。",
            1, {},
        ),
        (
            "c2",
            "第二章：周衡对林小姐说：请坐。",
            "第二章：周衡轻声对林小姐说：请坐。",
            2, {},
        ),
        (
            "c3",
            "第三章：周衡改口称林小姐为阿岚。",
            "第三章：周衡改口称她为林小姐。",
            3, {},
        ),
        (
            "c4",
            "第四章：周衡对林小姐说：请留步。",
            "第四章：周衡转头对林小姐说：请留步。",
            4, {},
        ),
        (
            "c5",
            "锁定：周衡称林小姐为阿岚。",
            "锁定：周衡称她为林小姐。",
            4, {"locked": True},
        ),
        (
            "c6",
            "手改：周衡称林小姐为阿岚。",
            "手改：周衡称她为林小姐。",
            4, {"human_edited": True},
        ),
        (
            "c7",
            "未知：有人低声说林小姐来了。",
            "未知：有人低声说“林小姐”来了。",
            4, {},
        ),
    ]


def _build_synthetic_book(job_id=JOB_ID):
    locked = models.normalize_glossary_entry({
        "id": "manual-lock-linlan",
        "source": "林岚", "target": "阿岚", "preferred": "阿岚",
        "status": "locked", "behavior": "translate", "scope": "document",
    })
    rows = _book_rows()
    pairs = []
    for uid, source, target, _chapter, extra in rows:
        pair = {
            "segment_uid": uid, "source": source, "target": target,
            "reviewed": False, "review_status": "not_reviewed",
            "target_provenance": "generated", "from_tm": False,
        }
        pair.update(extra)
        pairs.append(pair)
    profile = {
        "sections": [{
            "section_id": f"ch{chapter}",
            "start_segment": index, "end_segment": index,
            "chapter": chapter,
        } for index, (_uid, _source, _target, chapter, _extra)
            in enumerate(rows)],
    }
    state = core.new_job_state(FILENAME)
    state["pipeline_config"]["book_bible_approval_enabled"] = True
    state.update({
        "p1_done": True, "p2_done": True, "target_lang": "简体中文",
        "document_profile": profile,
        "paras": [pair["source"] for pair in pairs],
        "pairs": pairs, "findings": [], "review_stats": {},
        "glossary": [locked], "glossary_draft": [locked],
    })
    core.save_job_state(job_id, state)
    return core.load_job_state(job_id)


def _proposals(state):
    def evidence(uid):
        pair = next(p for p in state["pairs"] if p["segment_uid"] == uid)
        start = pair["source"].index("林小姐")
        index = state["pairs"].index(pair)
        return [{
            "segment_uid": uid, "quote": pair["source"],
            "start": start, "end": start + len("林小姐"),
            "source_segment": index,
        }]

    return [
        {
            "proposal_id": "p-keep", "version": 1, "kind": "address_rule",
            "source": "林岚", "aliases": ["林小姐"], "target": "林小姐",
            "speaker": "周衡", "addressee": "林岚", "usage": "address",
            "scope": "chapter:1-2", "evidence": evidence("c1"),
            "inferred": True, "needs_verification": False,
            "origin": "model_extraction",
        },
        {
            "proposal_id": "p-turn", "version": 1, "kind": "address_rule",
            "source": "林岚", "aliases": ["林小姐"], "target": "阿岚",
            "speaker": "周衡", "addressee": "林岚", "usage": "address",
            "scope": "chapter:3+", "evidence": evidence("c3"),
            "inferred": True, "needs_verification": False,
            "origin": "model_extraction",
        },
        {
            "proposal_id": "p-conflict", "version": 1, "kind": "term",
            "source": "林岚", "aliases": ["林小姐"], "target": "小岚",
            "scope": "document", "evidence": evidence("c3"),
            "inferred": False, "needs_verification": False,
            "origin": "model_extraction",
        },
    ]


def _occurrences(state):
    profile = state["document_profile"]
    chapter_by_index = {}
    for section in profile["sections"]:
        for index in range(section["start_segment"],
                            section["end_segment"] + 1):
            chapter_by_index[index] = section["chapter"]
    occurrences = []
    for index, pair in enumerate(state["pairs"]):
        uid = pair["segment_uid"]
        start = pair["source"].index("林小姐")
        occurrences.append({
            "segment_uid": uid,
            "start": start, "end": start + len("林小姐"),
            "surface": "林小姐",
            "speaker": "" if uid == "c7" else "周衡",
            "addressee": "林岚", "usage": "address",
            "status": "confirmed",
            "chapter": chapter_by_index[index], "paragraph": index,
        })
    return occurrences


def _cli(capsys, *args, data_dir):
    code = entry.main([
        *args, "--json", "--data-dir", str(data_dir),
    ])
    captured = capsys.readouterr()
    payload = json.loads(captured.out) if captured.out.strip() else {}
    return code, payload, captured


def test_e2e_approval_gate_cli_conflicts_start_once_ripple_apply_restart(
        e2e_env, capsys, monkeypatch):
    data_dir = e2e_env
    pending_seed = _build_synthetic_book()
    proposals_path = data_dir / "proposals.json"
    proposals_path.write_text(json.dumps(
        _proposals(pending_seed), ensure_ascii=False), encoding="utf-8")

    # 1) Submit proposals through the real CLI entry -> pending approval.
    code, submitted, _ = _cli(
        capsys, "approval", "submit", JOB_ID,
        "--proposals", str(proposals_path),
        "--actor", "chief_editor", data_dir=data_dir)
    assert code == 0
    assert submitted["command"] == "approval"
    assert submitted["changed"] is True
    assert submitted["reason"] == "submitted"
    assert submitted["version"] == 1
    assert submitted["order_id"] and submitted["proposal_hash"]
    assert submitted["source_signature"]

    pending_state = core.load_job_state(JOB_ID)
    approval = pending_state["book_bible_approval"]
    assert approval["work_order"]["status"] == "pending_approval"
    assert {row["status"] for row in approval["proposals"]} == {
        "pending_approval"}
    assert book_bible.approved_rule_records(pending_state) == []

    pending_gate = gate.evaluate_start_gate(pending_state)
    assert pending_gate.allowed is False
    assert pending_gate.reason == gate.PENDING_REASON
    assert pending_gate.status == gate.PENDING_CHIEF_APPROVAL
    assert pending_gate.label == gate.PENDING_LABEL

    # The real start-gate path blocks the pipeline before any model/TM/state
    # write; no LLM call is made and the task state bytes stay identical.
    state_path = core.job_state_path(JOB_ID)
    pending_bytes = state_path.read_bytes()
    model_calls = []
    monkeypatch.setattr(
        core, "call_llm", lambda *a, **k: model_calls.append("llm"))
    blocked = core.run_job_pipeline(
        JOB_ID, FILENAME, None, provider="mock", api_key="x", model="m",
        target_lang="简体中文", auto_term=True, enable_report=False,
        translation_theory="")
    assert blocked["status"] == gate.PENDING_CHIEF_APPROVAL
    assert blocked["status_label"] == gate.PENDING_LABEL
    assert model_calls == []
    assert state_path.read_bytes() == pending_bytes

    # 2) Unapproved proposals never enter the translation prompt; only the
    # human-locked glossary authority does.
    pending_prompt = runtime.render_runtime_constraints(
        pending_state, ["周衡称林岚为林小姐。"], segment_ids=[0])
    assert runtime.BOOK_BIBLE_CONSTRAINTS_TITLE in pending_prompt
    assert "使用「阿岚」" in pending_prompt
    assert "使用「林小姐」" not in pending_prompt
    assert "小岚" not in pending_prompt

    # 3) CLI approval requires --confirm; model actors are rejected; neither
    # writes task state.
    approve_args = [
        "approval", "approve", JOB_ID,
        "--version", str(submitted["version"]),
        "--proposal-hash", submitted["proposal_hash"],
        "--source-signature", submitted["source_signature"],
        "--actor", "chief_editor",
    ]
    code, error, _ = _cli(capsys, *approve_args, data_dir=data_dir)
    assert code != 0
    assert error["error"]["code"] == "invalid_operation"
    assert state_path.read_bytes() == pending_bytes

    model_args = [
        "approval", "approve", JOB_ID,
        "--version", str(submitted["version"]),
        "--proposal-hash", submitted["proposal_hash"],
        "--source-signature", submitted["source_signature"],
        "--actor", "model", "--confirm",
    ]
    code, error, _ = _cli(capsys, *model_args, data_dir=data_dir)
    assert code != 0
    assert "模型" in error["error"]["message"]
    assert state_path.read_bytes() == pending_bytes
    with pytest.raises((operations.OperationError,
                        operations.ConfirmationRequiredError)):
        operations.approve_book_bible_approval(
            JOB_ID, expected_version=submitted["version"],
            actor="model", confirmed=True, source=operations.SOURCE_CLI)
    assert state_path.read_bytes() == pending_bytes

    # 4) CLI approval with --confirm materializes approved rules once; the
    # conflict proposal against the locked 林岚→阿岚 entry is skipped and
    # reported in conflicts.
    code, approved, _ = _cli(
        capsys, *approve_args, "--confirm", data_dir=data_dir)
    assert code == 0
    assert approved["command"] == "approval"
    assert approved["changed"] is True
    assert approved["start_allowed"] is True
    assert approved["reason"] == "approved"
    assert approved["started_version"] == submitted["version"]
    assert approved["start_attempt_id"]
    assert approved["materialized"]["address_rules"] == 2
    assert approved["materialized"]["glossary_entries"] == 0
    assert len(approved["conflicts"]) == 1
    conflict = approved["conflicts"][0]
    assert conflict["entry_type"] == "glossary"
    assert conflict["source"] == "林岚"
    assert conflict["existing_target"] == conflict["old_target"] == "阿岚"
    assert conflict["proposed_target"] == conflict["new_target"] == "小岚"

    approved_state = core.load_job_state(JOB_ID)
    approval = approved_state["book_bible_approval"]
    work_order = approval["work_order"]
    assert work_order["status"] == "approved"
    assert work_order["approved_version"] == work_order["started_version"] \
        == submitted["version"]
    assert work_order["start_attempt_id"] == approved["start_attempt_id"]
    assert {row["status"] for row in approval["proposals"]} == {"approved"}
    rules = book_bible.approved_rule_records(approved_state)
    assert [row["source_proposal_id"] for row in rules] == [
        "p-keep", "p-turn"]
    assert [row["rendering"] for row in rules] == ["林小姐", "阿岚"]
    assert approved["conflicts"] == approved["materialized"]["conflicts"]

    locked_entries = [
        entry_row for entry_row in approved_state["glossary"]
        if entry_row["source"] == "林岚"
    ]
    assert len(locked_entries) == 1
    manual_lock = locked_entries[0]
    assert manual_lock["status"] == "locked"
    assert manual_lock["preferred"] == manual_lock["target"] == "阿岚"
    assert all(row.get("preferred") != "小岚"
               for row in approved_state["glossary"])

    approved_gate = gate.evaluate_start_gate(approved_state)
    assert approved_gate.allowed is True
    assert approved_gate.reason == "approved"

    chapter1_source = approved_state["pairs"][0]["source"]
    chapter3_source = approved_state["pairs"][2]["source"]
    prompt_ch1 = runtime.render_runtime_constraints(
        approved_state, [chapter1_source], segment_ids=[0])
    prompt_ch3 = runtime.render_runtime_constraints(
        approved_state, [chapter3_source], segment_ids=[2])
    assert runtime.BOOK_BIBLE_CONSTRAINTS_TITLE in prompt_ch1
    assert "使用「林小姐」" in prompt_ch1
    assert "使用「阿岚」" in prompt_ch3
    assert "小岚" not in prompt_ch1 and "小岚" not in prompt_ch3

    # 5) Repeating approval is idempotent: no second start claim, no write.
    approved_bytes = state_path.read_bytes()
    code, repeated, _ = _cli(
        capsys, *approve_args, "--confirm", data_dir=data_dir)
    assert code == 0
    assert repeated["changed"] is False
    assert repeated["start_allowed"] is False
    assert repeated["reason"] == "already_started"
    assert repeated["started_version"] == submitted["version"]
    assert repeated["start_attempt_id"] == approved["start_attempt_id"]
    assert state_path.read_bytes() == approved_bytes

    # 6) Read-only ripple preview via the workspace interface (#1137/#1139):
    # turning-point rows are applicable; locked/manual rows are protected;
    # unknown speaker needs review; read-only state bytes are untouched.
    occurrences = _occurrences(approved_state)
    preview = workspace.preview_book_bible_ripple(
        JOB_ID, old_rules=OLD_RULE, occurrences=occurrences)
    assert state_path.read_bytes() == approved_bytes
    assert core.load_job_state(JOB_ID).get("translation_candidates") in (None, [])
    assert preview["preview_id"].startswith("rb-")
    assert preview["current_rules_fingerprint"]
    assert preview["approval_fingerprint"]
    assert [row["segment_uid"] for row in preview["applicable"]] == [
        "c3", "c4"]
    assert [row["after"] for row in preview["rows"]] == [
        "第三章：周衡改口称她为阿岚。",
        "第四章：周衡转头对阿岚说：请留步。",
    ]
    protected = {row["segment_uid"]: row for row in preview["protected"]}
    assert set(protected) == {"c5", "c6"}
    assert protected["c5"]["reason"] == "protected:locked"
    assert protected["c6"]["reason"] == "protected:human_edited"
    review = {row["segment_uid"]: row for row in preview["needs_review"]}
    assert set(review) == {"c7"}
    assert review["c7"]["reason"] == "missing_speaker"
    already = {row["segment_uid"] for row in preview["already_ok"]}
    assert {"c1", "c2"} <= already

    # 7) Unconfirmed / model-actor apply is rejected with no write.
    with pytest.raises(operations.ConfirmationRequiredError):
        operations.apply_book_bible_ripple(
            JOB_ID, preview, actor="user", confirmed=False)
    with pytest.raises((operations.ConfirmationRequiredError,
                        operations.OperationError)):
        operations.apply_book_bible_ripple(
            JOB_ID, preview, actor="model", confirmed=True)
    assert state_path.read_bytes() == approved_bytes

    # 8) A failed save aborts the whole half-batch: no target/candidate/action/
    # operation-log/state bytes reach disk.
    before_fail_state = core.load_job_state(JOB_ID)
    before_fail_candidates = copy.deepcopy(
        before_fail_state.get("translation_candidates") or [])
    before_fail_actions = copy.deepcopy(
        before_fail_state.get("human_actions") or [])
    before_fail_log = copy.deepcopy(
        before_fail_state.get("operation_log") or [])

    def broken_save(*_args, **_kwargs):
        raise OSError("simulated disk full")

    with monkeypatch.context() as patch:
        patch.setattr(core, "save_job_state", broken_save)
        with pytest.raises(OSError, match="simulated disk full"):
            workspace.apply_book_bible_ripple(JOB_ID, preview)
    assert state_path.read_bytes() == approved_bytes
    repository.invalidate_cache()
    after_fail = core.load_job_state(JOB_ID)
    assert after_fail == before_fail_state
    assert (after_fail.get("translation_candidates") or []) == \
        before_fail_candidates
    assert (after_fail.get("human_actions") or []) == before_fail_actions
    assert (after_fail.get("operation_log") or []) == before_fail_log
    assert [pair["target"] for pair in after_fail["pairs"]] == [
        "第一章：周衡称林小姐为大姐。",
        "第二章：周衡轻声对林小姐说：请坐。",
        "第三章：周衡改口称她为林小姐。",
        "第四章：周衡转头对林小姐说：请留步。",
        "锁定：周衡称她为林小姐。",
        "手改：周衡称她为林小姐。",
        "未知：有人低声说“林小姐”来了。",
    ]

    # 9) Confirmed apply changes only the two applicable rows; locked/manual/
    # unknown rows and the locked glossary survive untouched.
    applied = workspace.apply_book_bible_ripple(JOB_ID, preview)
    assert applied["status"] == "applied"
    assert applied["saved"] is True
    assert [row["segment_index"] for row in applied["applied"]] == [2, 3]
    assert applied["changed_indexes"] == [2, 3]
    assert applied["skipped"] == []
    assert applied["warnings"] == []

    # 10) Simulated restart: reload from disk and verify every authority and
    # lock survived exactly, including no second start/turn of the work order.
    repository.invalidate_cache()
    state_journal.reset_dir_cache()
    reloaded = core.load_job_state(JOB_ID)
    reloaded_approval = reloaded["book_bible_approval"]
    assert reloaded_approval["approved_rules"] == \
        approved_state["book_bible_approval"]["approved_rules"]
    assert reloaded_approval["work_order"] == \
        approved_state["book_bible_approval"]["work_order"]
    assert reloaded_approval["proposals"] == \
        approved_state["book_bible_approval"]["proposals"]
    assert reloaded_approval["work_order"]["status"] == "approved"
    assert reloaded_approval["work_order"]["started_version"] == \
        submitted["version"]
    assert reloaded_approval["work_order"]["start_attempt_id"] == \
        approved["start_attempt_id"]
    assert reloaded["glossary"] == approved_state["glossary"]
    assert [row["source_proposal_id"] for row in
            book_bible.approved_rule_records(reloaded)] == [
        "p-keep", "p-turn"]
    assert reloaded["pairs"][4]["target"] == "锁定：周衡称她为林小姐。"
    assert reloaded["pairs"][4]["locked"] is True
    assert reloaded["pairs"][5]["target"] == "手改：周衡称她为林小姐。"
    assert reloaded["pairs"][5]["human_edited"] is True
    assert reloaded["pairs"][6]["target"] == "未知：有人低声说“林小姐”来了。"
    assert [pair["target"] for pair in reloaded["pairs"]] == [
        "第一章：周衡称林小姐为大姐。",
        "第二章：周衡轻声对林小姐说：请坐。",
        "第三章：周衡改口称她为阿岚。",
        "第四章：周衡转头对阿岚说：请留步。",
        "锁定：周衡称她为林小姐。",
        "手改：周衡称她为林小姐。",
        "未知：有人低声说“林小姐”来了。",
    ]
    assert gate.evaluate_start_gate(reloaded).allowed is True
    reloaded_prompt_ch1 = runtime.render_runtime_constraints(
        reloaded, [chapter1_source], segment_ids=[0])
    reloaded_prompt_ch3 = runtime.render_runtime_constraints(
        reloaded, [chapter3_source], segment_ids=[2])
    assert "使用「林小姐」" in reloaded_prompt_ch1
    assert "使用「阿岚」" in reloaded_prompt_ch3
