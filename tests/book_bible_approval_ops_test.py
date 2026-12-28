"""OC-314 / #944 §4: Book Bible approval write operations."""
from __future__ import annotations

import copy
import json

import pytest

import core
from folith import concept_cards, entity_registry, models
from folith.application import operations
from folith.storage import job_repository as repo


@pytest.fixture()
def outputs(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    monkeypatch.setenv("FOLITH_OUTPUT_DIR", str(tmp_path))
    repo.invalidate_cache()
    yield tmp_path
    repo.invalidate_cache()


def _seed(job_id: str, *, draft_terms=None, extra_pairs=None):
    state = core.new_job_state("approval-book.docx")
    pairs = [{
        "segment_uid": "u1", "source": "周衡称她为林小姐。",
        "target": "周衡称她为林小姐。", "reviewed": False,
        "review_status": "not_reviewed", "target_provenance": "generated",
    }]
    if extra_pairs:
        pairs.extend(extra_pairs)
    state.update({
        "p1_done": True,
        "p2_done": False,
        "paras": [pair["source"] for pair in pairs],
        "pairs": pairs,
        "findings": [],
        "glossary_draft": list(draft_terms or []),
        "glossary": list(draft_terms or []),
        "delivery_status": "draft",
    })
    core.save_job_state(job_id, state)
    return state


def _proposals():
    return [
        {
            "proposal_id": "p-address", "version": 1, "kind": "address_rule",
            "source": "林小姐", "aliases": ["林岚"], "target": "阿岚",
            "speaker": "周衡", "addressee": "林岚", "relation": None,
            "usage": "address", "scope": "chapter:7",
            "exceptions": [{"scope": "segment:3", "target": "林小姐"}],
            "evidence": [{
                "segment_uid": "u1", "quote": "周衡称她为林小姐。",
                "start": 4, "end": 7, "source_segment": 0,
            }],
            "inferred": True, "needs_verification": False,
            "origin": "model_extraction",
        },
        {
            "proposal_id": "p-term", "version": 1, "kind": "term",
            "source": "林小姐", "aliases": ["林岚"], "target": "林岚",
            "usage": "address", "scope": "document",
            "evidence": [{
                "segment_uid": "u1", "quote": "周衡称她为林小姐。",
                "start": 4, "end": 7, "source_segment": 0,
            }],
            "inferred": False, "needs_verification": False,
            "origin": "model_extraction",
        },
        {
            "proposal_id": "p-entity", "version": 1, "kind": "entity",
            "source": "周衡", "target": "周衡", "entity_type": "person",
            "scope": "document",
            "evidence": [{
                "segment_uid": "u1", "quote": "周衡称她为林小姐。",
                "start": 0, "end": 2, "source_segment": 0,
            }],
            "inferred": True, "needs_verification": False,
            "origin": "model_extraction",
        },
    ]


def _submit(job_id: str, proposals=None, **kwargs):
    return operations.submit_book_bible_approval(
        job_id, proposals if proposals is not None else _proposals(),
        actor=kwargs.pop("actor", "chief_editor"),
        source=operations.SOURCE_CLI, **kwargs)


def _approve(job_id: str, submitted, **kwargs):
    params = {
        "order_id": submitted["order_id"],
        "expected_version": submitted["version"],
        "proposal_hash": submitted["proposal_hash"],
        "source_signature": submitted["source_signature"],
        "actor": "chief_editor",
        "confirmed": True,
        "source": operations.SOURCE_CLI,
    }
    params.update(kwargs)
    return operations.approve_book_bible_approval(job_id, **params)


def test_submit_approve_is_idempotent_and_materializes_once(outputs, monkeypatch):
    job_id = "approval-idempotent"
    _seed(job_id, draft_terms=[{
        "id": "term-draft", "source": "旧译法", "target": "旧译法",
        "preferred": "旧译法", "status": "candidate", "scope": "document",
    }])
    real_save = core.save_job_state
    saves: list[str] = []

    def counting_save(jid, payload):
        saves.append(jid)
        return real_save(jid, payload)

    monkeypatch.setattr(core, "save_job_state", counting_save)
    submitted = _submit(job_id)
    assert submitted["changed"] is True and submitted["start_allowed"] is False
    assert submitted["reason"] == "submitted"
    assert submitted["order_id"].startswith("bo-")
    assert len(saves) == 1

    first = _approve(job_id, submitted, note="批准开工")
    assert first["changed"] is True and first["start_allowed"] is True
    assert first["reason"] == "approved"
    assert len(saves) == 2
    assert first["started_version"] == submitted["version"]
    assert first["start_attempt_id"].startswith("start-")
    assert first["frozen_glossary_version"] == 1
    assert first["frozen_glossary_hash"]
    assert first["materialized"]["glossary_entries"] >= 1
    assert first["materialized"]["entity_records"] >= 1
    assert first["materialized"]["address_rules"] == 1

    loaded = core.load_job_state(job_id)
    approval = loaded["book_bible_approval"]
    work_order = approval["work_order"]
    assert work_order["status"] == "approved"
    assert work_order["approved_version"] == work_order["started_version"] == 1
    assert work_order["start_attempt_id"] == first["start_attempt_id"]
    assert {row["status"] for row in approval["proposals"]} == {"approved"}
    assert len(approval["approved_rules"]) == 1
    rule = approval["approved_rules"][0]
    assert rule["rule_id"].startswith("br-")
    assert rule["rendering"] == "阿岚"
    assert rule["source_proposal_id"] == "p-address"
    assert rule["order_id"] == submitted["order_id"]
    assert rule["order_version"] == 1

    # Approved term/entity proposals materialize into existing locked fields;
    # proposals themselves remain as decision history.
    glossary = loaded["glossary"]
    term = next(row for row in glossary if row["source"] == "林小姐")
    assert term["status"] == "locked" and term["preferred"] == "林岚"
    assert loaded["glossary_draft"] == loaded["glossary"]
    assert loaded["glossary_frozen"]["entries"] == loaded["glossary"]
    entities = {row["source_form"]: row for row in loaded["entity_registry"]}
    assert entities["周衡"]["status"] == "locked"
    assert entities["周衡"]["preferred_target"] == "周衡"
    assert len(approval["proposals"]) == 3

    # human_actions stores only IDs/action/actor/hashes — never quotes or note.
    actions = [row for row in loaded["human_actions"]
               if row.get("action") == "book_bible_work_order_approved"]
    assert len(actions) == 1
    action = actions[0]
    assert action["order_id"] == submitted["order_id"]
    assert action["order_version"] == 1
    assert action["proposal_hash"] == submitted["proposal_hash"]
    assert action["source_signature"] == submitted["source_signature"]
    serialized = json.dumps(action, ensure_ascii=False)
    assert "周衡称她为林小姐" not in serialized
    assert "批准开工" not in serialized
    assert "note" not in action

    # Repeating approval of the same version short-circuits with no save, no
    # second human action and no second freeze/claim.
    repeat = _approve(job_id, submitted)
    assert repeat["changed"] is False and repeat["start_allowed"] is False
    assert repeat["reason"] == "already_started"
    assert repeat["start_attempt_id"] == first["start_attempt_id"]
    assert len(saves) == 2
    after_repeat = core.load_job_state(job_id)
    assert after_repeat["glossary_frozen"] == loaded["glossary_frozen"]
    assert len(after_repeat["glossary_versions"]) == len(loaded["glossary_versions"])
    assert len([row for row in after_repeat["human_actions"]
                if row.get("action") == "book_bible_work_order_approved"]) == 1
    assert len(after_repeat["book_bible_approval"]["approved_rules"]) == 1


def test_restart_continues_the_same_work_order(outputs):
    job_id = "approval-restart"
    _seed(job_id)
    submitted = _submit(job_id)
    repo.invalidate_cache()
    reloaded = core.load_job_state(job_id)
    pending = reloaded["book_bible_approval"]["work_order"]
    assert pending["status"] == "pending_approval"
    assert pending["order_id"] == submitted["order_id"]
    assert pending["version"] == submitted["version"]
    assert pending["proposal_hash"] == submitted["proposal_hash"]
    assert pending["source_signature"] == submitted["source_signature"]
    # No auto freeze/start claim while waiting for the chief editor.
    assert reloaded["glossary_frozen"] is None
    assert pending["started_version"] is None
    assert not [row for row in reloaded.get("human_actions") or []
                if str(row.get("action") or "").startswith(
                    "book_bible_work_order_")]
    repo.invalidate_cache()
    approved = _approve(job_id, submitted)
    assert approved["changed"] is True and approved["start_allowed"] is True


def test_stale_version_proposal_hash_and_source_conflicts_write_nothing(outputs, monkeypatch):
    job_id = "approval-stale"
    _seed(job_id)
    submitted = _submit(job_id)
    before = core.job_state_path(job_id).read_bytes()
    real_save = core.save_job_state
    saves: list[str] = []
    monkeypatch.setattr(core, "save_job_state",
                        lambda jid, payload: saves.append(jid) or real_save(jid, payload))

    version_conflict = _approve(job_id, submitted, expected_version=99)
    assert version_conflict["changed"] is False
    assert version_conflict["start_allowed"] is False
    assert version_conflict["reason"] == "stale_version"
    assert saves == [] and core.job_state_path(job_id).read_bytes() == before

    hash_conflict = _approve(job_id, submitted, proposal_hash="wrong-hash")
    assert hash_conflict["changed"] is False and hash_conflict["reason"] == "stale_proposal_hash"
    assert saves == [] and core.job_state_path(job_id).read_bytes() == before

    source_conflict = _approve(job_id, submitted, source_signature="wrong-source")
    assert source_conflict["changed"] is False and source_conflict["reason"] == "stale_source"
    assert saves == [] and core.job_state_path(job_id).read_bytes() == before

    # Editing a proposal or the source after submit invalidates the stored
    # content hashes even when the caller does not resend them.
    changed = core.load_job_state(job_id)
    changed["book_bible_approval"]["proposals"][0]["target"] = "别的译名"
    real_save(job_id, changed)
    edited = _approve(job_id, submitted)
    assert edited["changed"] is False and edited["reason"] == "stale_proposal_hash"
    assert saves == []

    _seed("approval-stale-source")
    submitted2 = _submit("approval-stale-source")
    changed_source = core.load_job_state("approval-stale-source")
    changed_source["pairs"][0]["source"] = "原文已改变。"
    changed_source["paras"][0] = "原文已改变。"
    real_save("approval-stale-source", changed_source)
    saves.clear()
    source = _approve("approval-stale-source", submitted2)
    assert source["changed"] is False and source["reason"] == "stale_source"
    assert saves == []
    pending = core.load_job_state("approval-stale-source")["book_bible_approval"]["work_order"]
    assert pending["status"] == "pending_approval"
    assert pending["started_version"] is None


def test_save_failure_does_not_claim_start_or_materialize(outputs, monkeypatch):
    job_id = "approval-save-failure"
    _seed(job_id)
    submitted = _submit(job_id)
    before = core.job_state_path(job_id).read_bytes()
    real_save = core.save_job_state

    def broken_save(*_args, **_kwargs):
        raise OSError("simulated disk full")

    monkeypatch.setattr(core, "save_job_state", broken_save)
    with pytest.raises(OSError, match="simulated disk full"):
        _approve(job_id, submitted)

    assert core.job_state_path(job_id).read_bytes() == before
    monkeypatch.setattr(core, "save_job_state", real_save)
    loaded = core.load_job_state(job_id)
    pending = loaded["book_bible_approval"]["work_order"]
    assert pending["status"] == "pending_approval"
    assert pending["approved_version"] is None
    assert pending["started_version"] is None
    assert not pending.get("start_attempt_id")
    assert loaded.get("glossary_frozen") is None
    assert loaded.get("glossary") == []
    assert not loaded.get("entity_registry")
    assert loaded.get("book_bible_approval")["approved_rules"] == []
    assert not [row for row in loaded.get("human_actions") or []
                if str(row.get("action") or "").startswith("book_bible_work_order_")]


def test_model_actor_and_confirmation_are_rejected_without_writes(outputs):
    job_id = "approval-permissions"
    _seed(job_id)
    before = core.job_state_path(job_id).read_bytes()
    for action, kwargs in (
        ("submit_book_bible_approval", {"proposals": _proposals(), "actor": "model"}),
        ("submit_book_bible_approval", {"proposals": _proposals(), "actor": "llm"}),
        ("approve_book_bible_approval", {"actor": "model", "confirmed": True}),
        ("reject_book_bible_approval", {"actor": "model", "confirmed": True}),
    ):
        with pytest.raises(operations.OperationError):
            getattr(operations, action)(job_id, source=operations.SOURCE_CLI, **kwargs)
        assert core.job_state_path(job_id).read_bytes() == before

    _submit(job_id)
    before = core.job_state_path(job_id).read_bytes()
    with pytest.raises(operations.ConfirmationRequiredError):
        operations.approve_book_bible_approval(
            job_id, expected_version=1, actor="chief_editor",
            source=operations.SOURCE_CLI)
    with pytest.raises(operations.ConfirmationRequiredError):
        operations.reject_book_bible_approval(
            job_id, expected_version=1, actor="chief_editor",
            source=operations.SOURCE_CLI)
    with pytest.raises(operations.OperationError):
        operations.approve_book_bible_approval(
            job_id, expected_version=1, actor="", confirmed=True,
            source=operations.SOURCE_CLI)
    with pytest.raises(operations.OperationError):
        operations.authorize_operation(
            operations.OPERATION_APPROVE_BOOK_BIBLE_APPROVAL,
            actor="model", confirmed=True, source=operations.SOURCE_CLI)
    assert operations.operation_spec(
        operations.OPERATION_APPROVE_BOOK_BIBLE_APPROVAL).requires_confirmation
    assert operations.operation_spec(
        operations.OPERATION_REJECT_BOOK_BIBLE_APPROVAL).requires_confirmation
    assert operations.operation_spec(
        operations.OPERATION_SUBMIT_BOOK_BIBLE_APPROVAL).permission \
        is operations.Permission.WRITE
    assert core.job_state_path(job_id).read_bytes() == before
    assert core.load_job_state(job_id)["book_bible_approval"]["work_order"][
        "status"] == "pending_approval"


def test_limits_normalize_proposals_work_order_and_quotes(outputs):
    job_id = "approval-limits"
    _seed(job_id)
    proposals = [{
        "proposal_id": f"p-{index:04d}", "version": 1, "kind": "term",
        "source": f"词{index}", "target": f"译{index}",
        "scope": "document",
        "evidence": [{"segment_uid": "u1", "quote": "Q" * 700}],
    } for index in range(2005)]
    submitted = _submit(job_id, proposals)
    assert submitted["changed"] is True
    assert len(submitted["proposal_ids"]) == 300
    assert len(submitted["warnings"]) >= 2
    assert any("proposals truncated to 2000" in message
               for message in submitted["warnings"])
    assert any("proposal_ids truncated" in message
               for message in submitted["warnings"])
    assert any("quote truncated to 500" in message
               for message in submitted["warnings"])
    loaded = core.load_job_state(job_id)
    approval = loaded["book_bible_approval"]
    assert len(approval["proposals"]) == 2000
    assert len(approval["work_order"]["proposal_ids"]) == 300
    bound = set(approval["work_order"]["proposal_ids"])
    statuses = {row["proposal_id"]: row["status"] for row in approval["proposals"]}
    assert all(statuses[pid] == "pending_approval" for pid in bound)
    assert all(status == "proposed" for pid, status in statuses.items()
               if pid not in bound)
    assert len(approval["proposals"][0]["evidence"][0]["quote"]) == 500
    assert any("proposals truncated to 2000" in message
               for message in loaded.get("warnings") or [])


def test_degraded_high_version_is_read_only_for_all_three_operations(outputs):
    job_id = "approval-future"
    _seed(job_id)
    future = {
        "schema_version": 2,
        "work_order": {
            "order_id": "future-order", "version": 1,
            "status": "pending_approval",
        },
        "proposals": [{"proposal_id": "future-p", "kind": "term"}],
        "approved_rules": [{"rule_id": "future-r", "rendering": "未来"}],
    }
    state = core.load_job_state(job_id)
    state["book_bible_approval"] = copy.deepcopy(future)
    core.save_job_state(job_id, state)
    before = core.job_state_path(job_id).read_bytes()
    real_save = core.save_job_state
    saves = []

    def spy(jid, payload):
        saves.append(jid)
        return real_save(jid, payload)

    core.save_job_state = spy
    try:
        assert _submit(job_id)["reason"] == "read_only_high_version"
        assert operations.approve_book_bible_approval(
            job_id, expected_version=1, actor="chief_editor", confirmed=True,
            source=operations.SOURCE_CLI)["reason"] == "read_only_high_version"
        assert operations.reject_book_bible_approval(
            job_id, expected_version=1, actor="chief_editor", confirmed=True,
            source=operations.SOURCE_CLI)["reason"] == "read_only_high_version"
    finally:
        core.save_job_state = real_save
    assert saves == []
    assert core.job_state_path(job_id).read_bytes() == before
    assert core.load_job_state(job_id)["book_bible_approval"] == future


def test_reject_marks_only_work_order_and_proposals_without_freezing(outputs):
    job_id = "approval-reject"
    _seed(job_id, draft_terms=[{
        "id": "term-draft", "source": "旧译法", "target": "旧译法",
        "preferred": "旧译法", "status": "candidate", "scope": "document",
    }])
    state_before = core.load_job_state(job_id)
    submitted = _submit(job_id)
    before_save = core.load_job_state(job_id)
    before_bytes = core.job_state_path(job_id).read_bytes()
    real_save = core.save_job_state
    saves: list[str] = []

    def counting_save(jid, payload):
        saves.append(jid)
        return real_save(jid, payload)

    core.save_job_state = counting_save
    try:
        rejected = operations.reject_book_bible_approval(
            job_id, order_id=submitted["order_id"], expected_version=1,
            proposal_hash=submitted["proposal_hash"],
            source_signature=submitted["source_signature"],
            actor="chief_editor", note="证据不足",
            confirmed=True, source=operations.SOURCE_CLI)
        assert rejected["changed"] is True
        assert rejected["start_allowed"] is False
        assert rejected["reason"] == "rejected"
        assert len(saves) == 1
        repeat = operations.reject_book_bible_approval(
            job_id, expected_version=1, actor="chief_editor", confirmed=True,
            source=operations.SOURCE_CLI)
        assert repeat["changed"] is False
        assert repeat["start_allowed"] is False
        assert repeat["reason"] == "already_rejected"
        assert len(saves) == 1
        after_reject = operations.approve_book_bible_approval(
            job_id, expected_version=1, actor="chief_editor", confirmed=True,
            source=operations.SOURCE_CLI)
        assert after_reject["changed"] is False
        assert after_reject["reason"] == "rejected"
        assert len(saves) == 1
    finally:
        core.save_job_state = real_save
    loaded = core.load_job_state(job_id)
    wo = loaded["book_bible_approval"]["work_order"]
    assert wo["status"] == "rejected"
    assert wo["decided_by"] == "chief_editor"
    assert wo["decision_note"] == "证据不足"
    assert wo["approved_version"] is None and wo["started_version"] is None
    assert {row["status"] for row in loaded["book_bible_approval"]["proposals"]} == {
        "rejected"}
    assert loaded["glossary"] == state_before["glossary"]
    assert loaded["glossary_draft"] == state_before["glossary_draft"]
    assert loaded.get("glossary_frozen") is None
    assert loaded.get("entity_registry") == state_before.get("entity_registry")
    assert loaded["book_bible_approval"]["approved_rules"] == []
    rejected_actions = [row for row in loaded["human_actions"]
                        if row.get("action") == "book_bible_work_order_rejected"]
    assert len(rejected_actions) == 1
    assert "证据不足" not in json.dumps(rejected_actions[0], ensure_ascii=False)
    assert loaded["book_bible_approval"]["work_order"]["proposal_hash"] == \
        before_save["book_bible_approval"]["work_order"]["proposal_hash"]
    assert core.job_state_path(job_id).read_bytes() != before_bytes


def test_strict_terms_hash_is_validated_on_submit_and_approval(outputs):
    job_id = "approval-strict-hash"
    _seed(job_id, draft_terms=[{
        "id": "term-draft", "source": "林小姐", "target": "林小姐",
        "preferred": "林小姐", "status": "candidate", "scope": "document",
    }])
    wrong = _submit(job_id, strict_terms={"glossary_draft_hash": "bad-hash"})
    assert wrong["changed"] is False
    assert wrong["reason"] == "stale_strict_terms"
    assert core.load_job_state(job_id)["book_bible_approval"] is None

    submitted = _submit(job_id)
    changed = core.load_job_state(job_id)
    changed["glossary_draft"][0]["status"] = "provisional"
    core.save_job_state(job_id, changed)
    before = core.job_state_path(job_id).read_bytes()
    conflict = _approve(job_id, submitted)
    assert conflict["changed"] is False
    assert conflict["reason"] == "stale_strict_terms"
    assert core.job_state_path(job_id).read_bytes() == before


def test_cli_approval_submit_and_approve_round_trip(outputs, capsys, tmp_path):
    job_id = "approval-cli"
    _seed(job_id)
    proposals = tmp_path / "proposals.json"
    proposals.write_text(json.dumps(_proposals(), ensure_ascii=False),
                         encoding="utf-8")
    from folith.cli import entry

    code = entry.main([
        "approval", "submit", job_id, "--proposals", str(proposals),
        "--actor", "chief_editor", "--json", "--data-dir", str(outputs),
    ])
    assert code == 0
    submitted = json.loads(capsys.readouterr().out)
    assert submitted["command"] == "approval"
    assert submitted["changed"] is True
    assert submitted["reason"] == "submitted"
    assert submitted["order_id"]
    assert submitted["proposal_hash"]

    code = entry.main([
        "approval", "approve", job_id,
        "--version", str(submitted["version"]),
        "--proposal-hash", submitted["proposal_hash"],
        "--source-signature", submitted["source_signature"],
        "--actor", "chief_editor", "--confirm", "--json",
        "--data-dir", str(outputs),
    ])
    assert code == 0
    approved = json.loads(capsys.readouterr().out)
    assert approved["command"] == "approval"
    assert approved["changed"] is True
    assert approved["start_allowed"] is True
    assert approved["reason"] == "approved"
    assert approved["started_version"] == submitted["version"]
    # Missing --confirm is refused with no state change.
    code = entry.main([
        "approval", "reject", job_id, "--version", "1",
        "--actor", "chief_editor", "--json", "--data-dir", str(outputs),
    ])
    assert code != 0
    error = json.loads(capsys.readouterr().out)
    assert error["error"]["code"] == "invalid_operation"
    assert core.load_job_state(job_id)["book_bible_approval"]["work_order"][
        "status"] == "approved"


def _lock_glossary(job_id: str, source: str, target: str):
    state = core.load_job_state(job_id)
    locked = models.normalize_glossary_entry({
        "id": "locked-term-1", "source": source, "target": target,
        "preferred": target, "behavior": "translate", "status": "locked",
        "scope": "document",
    })
    state["glossary"] = [locked]
    state["glossary_draft"] = [locked]
    core.save_job_state(job_id, state)


def _lock_entity(job_id: str, source: str, target: str):
    state = core.load_job_state(job_id)
    registry = entity_registry.EntityRegistry(state.get("entity_registry") or [])
    registry.lock(source, target, entity_type="person", scope="document")
    state["entity_registry"] = registry.to_list()
    core.save_job_state(job_id, state)


def _conflict_proposal(kind: str, source: str, target: str) -> dict:
    proposal_id = f"p-{kind}-conflict"
    row = {
        "proposal_id": proposal_id, "version": 1, "kind": kind,
        "source": source, "target": target, "scope": "document",
        "evidence": [{
            "segment_uid": "u1", "quote": "周衡称她为林小姐。",
            "start": 0, "end": 2, "source_segment": 0,
        }],
    }
    if kind == "entity":
        row["entity_type"] = "person"
    return row


def test_locked_glossary_conflict_is_skipped_and_reported(outputs):
    job_id = "approval-conflict-glossary"
    _seed(job_id)
    _lock_glossary(job_id, "林岚", "阿岚")
    submitted = _submit(
        job_id, [_conflict_proposal("term", "林岚", "小岚")])
    approved = _approve(job_id, submitted)
    assert approved["changed"] is True and approved["start_allowed"] is True
    assert len(approved["conflicts"]) == 1
    conflict = approved["conflicts"][0]
    assert conflict["entry_type"] == "glossary"
    assert conflict["type"] == "glossary" and conflict["kind"] == "glossary"
    assert conflict["source"] == "林岚"
    assert conflict["existing_target"] == conflict["old_target"] == "阿岚"
    assert conflict["proposed_target"] == conflict["new_target"] == "小岚"
    assert approved["materialized"]["glossary_entries"] == 0

    loaded = core.load_job_state(job_id)
    entries = loaded["glossary"]
    assert len(entries) == 1
    assert entries[0]["source"] == "林岚"
    assert entries[0]["preferred"] == "阿岚"
    assert entries[0]["status"] == "locked"
    assert loaded["glossary_frozen"]["entries"][0]["preferred"] == "阿岚"
    # The proposal remains in decision history even though materialization was
    # skipped to protect the human lock.
    proposal = loaded["book_bible_approval"]["proposals"][0]
    assert proposal["status"] == "approved"
    assert loaded["book_bible_approval"]["work_order"]["status"] == "approved"


def test_locked_entity_conflict_is_skipped_and_reported(outputs):
    job_id = "approval-conflict-entity"
    _seed(job_id)
    _lock_entity(job_id, "林岚", "阿岚")
    submitted = _submit(
        job_id, [_conflict_proposal("entity", "林岚", "小岚")])
    approved = _approve(job_id, submitted)
    assert approved["changed"] is True and approved["start_allowed"] is True
    assert len(approved["conflicts"]) == 1
    conflict = approved["conflicts"][0]
    assert conflict["entry_type"] == "entity"
    assert conflict["source"] == "林岚"
    assert conflict["existing_target"] == conflict["old_target"] == "阿岚"
    assert conflict["proposed_target"] == conflict["new_target"] == "小岚"
    assert approved["materialized"]["entity_records"] == 0

    loaded = core.load_job_state(job_id)
    records = [row for row in loaded["entity_registry"]
               if row.get("source_form") == "林岚"]
    assert len(records) == 1
    assert records[0]["preferred_target"] == "阿岚"
    assert records[0]["status"] == "locked"


def test_same_locked_target_is_idempotent_not_a_conflict(outputs):
    glossary_job = "approval-same-target-glossary"
    _seed(glossary_job)
    _lock_glossary(glossary_job, "林岚", "阿岚")
    glossary_submit = _submit(
        glossary_job, [_conflict_proposal("term", "林岚", "阿岚")])
    glossary_result = _approve(glossary_job, glossary_submit)
    assert glossary_result["conflicts"] == []
    glossary_state = core.load_job_state(glossary_job)
    assert len(glossary_state["glossary"]) == 1
    assert glossary_state["glossary"][0]["preferred"] == "阿岚"

    entity_job = "approval-same-target-entity"
    _seed(entity_job)
    _lock_entity(entity_job, "林岚", "阿岚")
    entity_submit = _submit(
        entity_job, [_conflict_proposal("entity", "林岚", "阿岚")])
    entity_result = _approve(entity_job, entity_submit)
    assert entity_result["conflicts"] == []
    entity_state = core.load_job_state(entity_job)
    records = [row for row in entity_state["entity_registry"]
               if row.get("source_form") == "林岚"]
    assert len(records) == 1 and records[0]["preferred_target"] == "阿岚"


def test_cli_approval_prints_conflicts_in_human_and_json_output(
        outputs, capsys, tmp_path):
    from folith.cli import entry

    proposals = tmp_path / "conflict-proposals.json"
    proposals.write_text(json.dumps(
        [_conflict_proposal("term", "林岚", "小岚")], ensure_ascii=False),
        encoding="utf-8")
    json_job = "approval-cli-conflict-json"
    _seed(json_job)
    _lock_glossary(json_job, "林岚", "阿岚")
    assert entry.main([
        "approval", "submit", json_job, "--proposals", str(proposals),
        "--actor", "chief_editor", "--json", "--data-dir", str(outputs),
    ]) == 0
    submitted = json.loads(capsys.readouterr().out)
    assert entry.main([
        "approval", "approve", json_job,
        "--version", str(submitted["version"]),
        "--proposal-hash", submitted["proposal_hash"],
        "--source-signature", submitted["source_signature"],
        "--actor", "chief_editor", "--confirm", "--json",
        "--data-dir", str(outputs),
    ]) == 0
    approved = json.loads(capsys.readouterr().out)
    assert approved["conflicts"][0]["entry_type"] == "glossary"
    assert approved["conflicts"][0]["existing_target"] == "阿岚"

    human_job = "approval-cli-conflict-human"
    _seed(human_job)
    _lock_glossary(human_job, "林岚", "阿岚")
    submitted2 = _submit(
        human_job, [_conflict_proposal("term", "林岚", "小岚")])
    assert entry.main([
        "approval", "approve", human_job,
        "--version", str(submitted2["version"]),
        "--proposal-hash", submitted2["proposal_hash"],
        "--source-signature", submitted2["source_signature"],
        "--actor", "chief_editor", "--confirm",
        "--data-dir", str(outputs),
    ]) == 0
    text = capsys.readouterr().out
    assert "冲突" in text
    assert "林岚" in text and "阿岚" in text and "小岚" in text


def test_approved_concept_replaces_keep_variants_with_target(outputs):
    job_id = "approval-concept-unify"
    _seed(job_id)
    state = core.load_job_state(job_id)
    state["concept_decisions"] = {
        "version": 1, "disabled": False, "manual_splits": [], "log": [],
        "cards": {"legacy-card": {
            "member_keys": ["林小姐"], "preferred_target": "",
            "keep_variants": True,
            "exceptions": [{"scope": "segment:0", "target": "旧例外",
                            "note": "旧记录"}],
            "decided_at": "2026-12-22T18:00:00+00:00",
            "note": "旧任务保留变体",
        }},
    }
    core.save_job_state(job_id, state)
    proposal = {
        "proposal_id": "p-concept", "version": 1, "kind": "concept",
        "source": "林小姐", "aliases": ["林岚"], "target": "林岚",
        "scope": "document",
        "evidence": [{
            "segment_uid": "u1", "quote": "周衡称她为林小姐。",
            "start": 4, "end": 7, "source_segment": 0,
        }],
    }
    submitted = _submit(job_id, [proposal])
    assert submitted["reason"] == "submitted"
    approved = _approve(job_id, submitted)
    assert approved["reason"] == "approved"
    assert approved["materialized"]["concept_decisions"] == 1

    loaded = core.load_job_state(job_id)
    hit = concept_cards.decision_for_form(
        loaded["concept_decisions"], "林小姐")
    assert hit["preferred_target"] == "林岚"
    assert hit["keep_variants"] is False
    assert hit["exceptions"] == []
    stored = loaded["concept_decisions"]["cards"][
        concept_cards.card_id(["林小姐"])]
    assert stored["preferred_target"] == "林岚"
    assert stored["keep_variants"] is False
    for field in ("contextual_variants", "rejected_alternatives",
                  "related_terms", "scope_note", "evidence_anchors",
                  "status"):
        assert field not in stored


def test_approval_concept_with_contextual_variants_refuses_silent_unify(outputs):
    job_id = "approval-concept-contextual"
    _seed(job_id)
    state = core.load_job_state(job_id)
    state["concept_decisions"] = {
        "version": 1, "disabled": False, "manual_splits": [], "log": [],
        "cards": {"context-card": {
            "member_keys": ["林小姐"], "preferred_target": "",
            "keep_variants": True, "exceptions": [],
            "decided_at": "2026-12-22T18:00:00+00:00", "note": "分译",
            "contextual_variants": [
                {"target": "林小姐", "context_cues": ["正式称呼"],
                 "sense_label": "称呼", "rationale": "旁白",
                 "evidence_segments": [0]},
                {"target": "阿岚", "context_cues": ["熟人"],
                 "sense_label": "称呼", "rationale": "对话",
                 "evidence_segments": [0]},
            ],
        }},
    }
    core.save_job_state(job_id, state)
    proposal = {
        "proposal_id": "p-concept", "version": 1, "kind": "concept",
        "source": "林小姐", "aliases": ["林岚"], "target": "林岚",
        "scope": "document",
        "evidence": [{
            "segment_uid": "u1", "quote": "周衡称她为林小姐。",
            "start": 4, "end": 7, "source_segment": 0,
        }],
    }
    submitted = _submit(job_id, [proposal])
    before = core.job_state_path(job_id).read_bytes()
    with pytest.raises(ValueError, match="先在概念卡里取消分译") as error:
        _approve(job_id, submitted)
    message = str(error.value)
    assert "contextual_variants" not in message
    assert "或在审批单里去掉这一条" in message
    assert core.job_state_path(job_id).read_bytes() == before
    loaded = core.load_job_state(job_id)
    assert loaded["book_bible_approval"]["work_order"]["status"] == "pending_approval"
    assert loaded["concept_decisions"]["cards"]["context-card"][
        "contextual_variants"][0]["target"] == "林小姐"
