"""OC-297 / #944: approval state migration, limits and persistence round-trip."""
from __future__ import annotations

import copy
import json
import time

import pytest

import core
from folith import snapshots, state_migration
from folith import book_bible_approval_state as approval_state
from folith.storage import job_repository as repo


@pytest.fixture()
def outputs(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    repo.invalidate_cache()
    yield tmp_path
    repo.invalidate_cache()


def _proposal(pid: str, **overrides):
    row = {
        "proposal_id": pid,
        "version": 1,
        "kind": "address_rule",
        "source": "林小姐",
        "aliases": ["林岚"],
        "target": "阿岚",
        "entity_type": "",
        "speaker": "周衡",
        "addressee": "林岚",
        "relation": None,
        "usage": "address",
        "scope": "chapter:7",
        "exceptions": [],
        "evidence": [{
            "segment_uid": "seg-7", "quote": "周衡称她为林小姐。",
            "start": 6, "end": 9, "source_segment": 7,
        }],
        "inferred": True,
        "needs_verification": False,
        "status": "pending_approval",
        "order_id": "bo-full",
        "order_version": 2,
        "created_at": "2026-12-21T00:00:00+00:00",
        "decided_at": None,
        "decided_by": "",
        "decision_reason": "",
        "origin": "model_extraction",
    }
    row.update(overrides)
    return row


def _payload():
    return {
        "schema_version": 1,
        "seq": 7,
        "work_order": {
            "order_id": "bo-full",
            "version": 2,
            "status": "pending_approval",
            "proposal_ids": ["bp-1", "bp-2"],
            "proposal_hash": "hash-proposals",
            "source_signature": "hash-source",
            "submitted_at": "2026-12-21T00:00:00+00:00",
            "submitted_by": "model_extraction",
            "decided_at": None,
            "decided_by": "",
            "decision_note": "",
            "approved_version": None,
            "started_version": None,
            "start_attempt_id": None,
            "started_at": None,
            "started_by": "",
            "strict_terms": {
                "glossary_draft_hash": "hash-draft",
                "included_entry_ids": ["term-1"],
                "included_proposal_ids": ["bp-2"],
                "frozen_glossary_version": None,
                "frozen_glossary_hash": None,
            },
        },
        "proposals": [
            _proposal("bp-1"),
            _proposal("bp-2", kind="term", source="Skopos", target="目的论",
                      scope="document", order_id="bo-full", order_version=2),
        ],
        "approved_rules": [{
            "rule_id": "br-1",
            "version": 1,
            "status": "approved",
            "source": "林小姐",
            "aliases": ["林岚"],
            "speaker": "周衡",
            "addressee": "林岚",
            "relation": None,
            "usage": "address",
            "scope": "chapter:7",
            "rendering": "阿岚",
            "forbidden": [],
            "exceptions": [],
            "source_proposal_id": "bp-1",
            "source_segment": 7,
            "evidence": [{
                "segment_uid": "seg-7", "quote": "周衡称她为林小姐。",
                "start": 6, "end": 9, "source_segment": 7,
            }],
            "order_id": "bo-full",
            "order_version": 2,
        }],
    }


def test_old_task_missing_key_empty_key_and_null_are_empty_without_work_order():
    missing = state_migration.migrate_state({"paras": ["a"]})
    assert "book_bible_approval" in missing
    assert missing["book_bible_approval"] is None
    assert "warnings" not in missing

    for raw in ({}, None):
        migrated = state_migration.migrate_state({"book_bible_approval": raw})
        assert migrated["book_bible_approval"] is None
        view = approval_state.read_book_bible_approval(migrated)
        assert view.is_empty and view.work_order is None
        assert view.proposals == () and view.approved_rules == ()
        assert view.read_only is False and view.can_write is True
        assert view.can_approve is False

    assert state_migration.migrate_state(
        {"book_bible_approval": {"schema_version": 0, "work_order": {}}}
    )["book_bible_approval"] is None

    new_state = core.new_job_state("new.docx")
    assert "book_bible_approval" in new_state
    assert new_state["book_bible_approval"] is None
    # Migration is idempotent.
    once = state_migration.migrate_state({"book_bible_approval": _payload()})
    twice = state_migration.migrate_state(once)
    assert twice["book_bible_approval"] == once["book_bible_approval"]

    # Feature switch defaults off and is only explicitly enabled.
    assert approval_state.DEFAULT_FEATURE_ENABLED is False
    assert approval_state.approval_feature_enabled() is False
    assert approval_state.approval_feature_enabled({}) is False
    assert approval_state.approval_feature_enabled(
        {"pipeline_config": {"book_bible_approval_enabled": False}}) is False
    assert approval_state.approval_feature_enabled(
        {"pipeline_config": {"book_bible_approval_enabled": True}}) is True
    assert approval_state.approval_feature_enabled(
        {"pipeline_config": {"book_bible_approval": {"enabled": True}}}) is True
    assert approval_state.approval_feature_enabled(explicit=True) is True


def test_high_version_is_read_only_passthrough_and_refuses_decisions(outputs):
    future = {
        "schema_version": 2,
        "work_order": {"order_id": "future-order", "status": "pending_approval"},
        "proposals": [{"proposal_id": "future-p", "kind": "future_kind"}],
        "approved_rules": [{"rule_id": "future-r", "rendering": "未来"}],
        "future_extension": {"keep": [1, 2, 3]},
    }
    state = {"book_bible_approval": copy.deepcopy(future)}
    migrated = state_migration.migrate_state(state)
    assert migrated["book_bible_approval"] == future
    assert any("read-only" in message and "2" in message
               for message in migrated["warnings"])

    view = approval_state.read_book_bible_approval(migrated)
    assert view.read_only and view.passthrough
    assert view.schema_version == 2
    assert view.work_order is None
    assert view.proposals == () and view.approved_rules == ()
    assert view.can_approve is False and view.can_reject is False
    assert view.can_write is False

    before = copy.deepcopy(migrated["book_bible_approval"])
    approved = approval_state.approve_book_bible_approval(migrated)
    rejected = approval_state.reject_book_bible_approval(migrated)
    assert not approved.changed and not approved.start_allowed
    assert approved.reason == "read_only_high_version"
    assert not rejected.changed and rejected.reason == "read_only_high_version"
    assert migrated["book_bible_approval"] == before == future

    refused = approval_state.set_book_bible_approval(
        migrated, {"schema_version": 1, "seq": 1, "work_order": None,
                   "proposals": [], "approved_rules": []})
    assert not refused.ok and refused.reason == "read_only_high_version"
    assert migrated["book_bible_approval"] == before

    # Saving and reloading preserves the future object's data unchanged.
    job_id = "future-approval"
    full = core.new_job_state("future.docx")
    full["book_bible_approval"] = copy.deepcopy(future)
    core.save_job_state(job_id, full)
    loaded = core.load_job_state(job_id)
    assert loaded["book_bible_approval"] == future


def test_bad_entries_are_dropped_individually_with_warnings():
    payload = {
        "schema_version": 1,
        "seq": 3,
        "work_order": {
            "order_id": "bo-1", "version": 1, "status": "pending_approval",
            "proposal_ids": ["p1", "missing-id", "p2", "p3"],
        },
        "proposals": [
            _proposal("p1"),
            "not-an-object",
            {"kind": "term", "source": "无 ID"},
            _proposal("weird-kind", kind="not_a_kind"),
            _proposal("bad-status", status="approved-ish"),
            _proposal("p1"),
            _proposal("p2", evidence=[
                "bad-evidence",
                {"quote": "没有 segment_uid"},
                {"segment_uid": "s2", "quote": "有效引文"},
            ]),
            _proposal("p3", evidence="not-a-list"),
        ],
        "approved_rules": [
            _payload()["approved_rules"][0],
            {"rule_id": "no-status", "rendering": "x"},
            {"rule_id": "wrong-status", "status": "pending_approval",
             "rendering": "x"},
            _payload()["approved_rules"][0],
        ],
    }
    source = copy.deepcopy(payload)
    warnings: list[str] = []
    normalized = approval_state.normalize_book_bible_approval(
        payload, warnings=warnings)
    assert payload == source  # normalization never mutates caller input
    assert [row["proposal_id"] for row in normalized["proposals"]] == [
        "p1", "p2", "p3"]
    p2 = normalized["proposals"][1]
    assert [ev["segment_uid"] for ev in p2["evidence"]] == ["s2"]
    p3 = normalized["proposals"][2]
    assert p3["evidence"] == [] and p3["needs_verification"] is True
    assert normalized["work_order"]["proposal_ids"] == ["p1", "p2", "p3"]
    assert [row["rule_id"] for row in normalized["approved_rules"]] == ["br-1"]
    assert any("proposals[1] dropped" in msg for msg in warnings)
    assert any("proposals[2] dropped" in msg for msg in warnings)
    assert any("unknown kind" in msg for msg in warnings)
    assert any("invalid status" in msg for msg in warnings)
    assert any("duplicate proposal_id" in msg for msg in warnings)
    assert any("evidence[0] dropped" in msg for msg in warnings)
    assert any("missing segment_uid" in msg for msg in warnings)
    assert any("proposals[7].evidence is not a list" in msg
               for msg in warnings)
    assert any("unknown proposal id" in msg for msg in warnings)
    assert any("approved_rules[1] dropped" in msg for msg in warnings)
    assert any("status is not approved" in msg for msg in warnings)
    assert any("duplicate rule_id" in msg for msg in warnings)

    # Bad work_order is dropped with a warning rather than crashing migration.
    broken_order = approval_state.normalize_book_bible_approval({
        "schema_version": 1, "seq": 0,
        "work_order": {"order_id": "", "version": "x", "status": "weird"},
        "proposals": [], "approved_rules": [],
    })
    assert broken_order["work_order"] is None
    order_warnings = approval_state.validate_book_bible_approval({
        "schema_version": 1, "seq": 0,
        "work_order": {"order_id": "", "version": "x", "status": "weird"},
        "proposals": [], "approved_rules": [],
    })
    assert any("work_order dropped" in msg for msg in order_warnings)

    # Migration appends warnings to state["warnings"] once (deduplicated).
    migrated = state_migration.migrate_state(
        {"book_bible_approval": copy.deepcopy(payload)})
    assert migrated["book_bible_approval"]["proposals"]
    assert any("proposals[1] dropped" in msg
               for msg in migrated.get("warnings") or [])
    again = state_migration.migrate_state(migrated)
    assert again["warnings"].count(
        next(msg for msg in migrated["warnings"]
             if "proposals[1] dropped" in msg)) == 1


def test_limits_truncate_proposals_work_order_and_quotes():
    proposals = [
        _proposal(f"bp-{index:04d}", evidence=[{
            "segment_uid": "seg", "quote": "引文" * 300,
            "start": 0, "end": 2, "source_segment": 0,
        }])
        for index in range(2050)
    ]
    payload = {
        "schema_version": 1,
        "seq": 1,
        "work_order": {
            "order_id": "bo-limit", "version": 1,
            "status": "pending_approval",
            "proposal_ids": [row["proposal_id"] for row in proposals],
        },
        "proposals": proposals,
        "approved_rules": [{
            "rule_id": "br-limit", "version": 1, "status": "approved",
            "source": "S", "rendering": "T",
            "evidence": [{"segment_uid": "seg", "quote": "R" * 650}],
        }],
    }
    warnings: list[str] = []
    normalized = approval_state.normalize_book_bible_approval(
        payload, warnings=warnings)
    assert approval_state.MAX_PROPOSALS == 2000
    assert approval_state.MAX_WORK_ORDER_PROPOSALS == 300
    assert approval_state.MAX_QUOTE_CHARS == 500
    assert len(normalized["proposals"]) == 2000
    assert normalized["proposals"][0]["proposal_id"] == "bp-0000"
    assert normalized["proposals"][-1]["proposal_id"] == "bp-1999"
    assert len(normalized["work_order"]["proposal_ids"]) == 300
    assert normalized["work_order"]["proposal_ids"][-1] == "bp-0299"
    assert any("proposals truncated to 2000" in msg for msg in warnings)
    assert any("proposal_ids truncated" in msg and "300" in msg
               for msg in warnings)
    quote = normalized["proposals"][0]["evidence"][0]["quote"]
    assert len(quote) == 500 and quote == "引文" * 250
    rule_quote = normalized["approved_rules"][0]["evidence"][0]["quote"]
    assert len(rule_quote) == 500 and rule_quote == "R" * 500
    assert any("quote truncated to 500" in msg for msg in warnings)


def test_save_roundtrip_preserves_approval_payload(outputs):
    payload = _payload()
    state = core.new_job_state("roundtrip.docx")
    state["book_bible_approval"] = copy.deepcopy(payload)
    # A canonical payload survives save/load without loss (load may normalize
    # legacy state once; save itself stays on the O(1) check path).
    core.save_job_state("roundtrip-1", state)
    loaded = core.load_job_state("roundtrip-1")
    assert loaded["book_bible_approval"] == payload
    assert json.loads(json.dumps(loaded["book_bible_approval"])) == payload

    # A second save/load cycle is byte-stable in data terms.
    core.save_job_state("roundtrip-1", loaded)
    reloaded = core.load_job_state("roundtrip-1")
    assert reloaded["book_bible_approval"] == payload
    view = approval_state.read_book_bible_approval(reloaded)
    assert view.work_order is not None
    assert view.work_order.order_id == "bo-full"
    assert [item.id for item in view.proposals] == ["bp-1", "bp-2"]
    assert view.approved_rules[0]["rule_id"] == "br-1"
    assert view.can_approve is True and view.can_reject is True


def test_save_job_state_only_type_checks_and_load_normalizes(outputs):
    state = core.new_job_state("normalize-on-save.docx")
    state["book_bible_approval"] = {
        "schema_version": 1,
        "seq": 1,
        "work_order": None,
        "proposals": [
            "bad-row",
            _proposal("keep", status="proposed",
                      evidence=[{"segment_uid": "seg",
                                 "quote": "Q" * 700}]),
        ],
        "approved_rules": [],
    }
    core.save_job_state("normalize-on-save", state)
    # Save must not traverse or rewrite the approval payload.
    assert state["book_bible_approval"]["proposals"][0] == "bad-row"
    assert len(state["book_bible_approval"]["proposals"][1]
               ["evidence"][0]["quote"]) == 700
    # Loading migrates/normalizes once and records the dropped/truncated rows.
    loaded = core.load_job_state("normalize-on-save")
    record = loaded["book_bible_approval"]
    assert [row["proposal_id"] for row in record["proposals"]] == ["keep"]
    assert len(record["proposals"][0]["evidence"][0]["quote"]) == 500
    warnings = loaded.get("warnings") or []
    assert any("proposals[0] dropped" in message for message in warnings)
    assert any("quote truncated to 500" in message for message in warnings)

    # Wrong type is the one O(1) save-path warning; value is left untouched.
    bad = core.new_job_state("bad-type-on-save.docx")
    bad["book_bible_approval"] = "not-an-object"
    core.save_job_state("bad-type-on-save", bad)
    core.save_job_state("bad-type-on-save", bad)
    assert bad["book_bible_approval"] == "not-an-object"
    assert sum("value is not an object; left unchanged on save" in message
               for message in bad["warnings"]) == 1
    loaded_bad = core.load_job_state("bad-type-on-save")
    assert loaded_bad["book_bible_approval"] is None


def test_submit_and_decision_writers_normalize_and_enforce_limits(outputs):
    proposals = [
        _proposal(f"w-{index:04d}", status="proposed",
                  evidence=[{"segment_uid": "seg",
                             "quote": "W" * 650}])
        for index in range(305)
    ]
    state = core.new_job_state("write-limits.docx")
    written = approval_state.submit_book_bible_approval(state, {
        "schema_version": 1,
        "seq": 2,
        "work_order": {
            "order_id": "bo-write", "version": 1,
            "status": "pending_approval",
            "proposal_ids": [row["proposal_id"] for row in proposals],
        },
        "proposals": proposals,
        "approved_rules": [],
    })
    assert written.ok and written.reason == "ok"
    record = state["book_bible_approval"]
    assert len(record["proposals"]) == 305
    assert len(record["work_order"]["proposal_ids"]) == 300
    assert len(record["proposals"][0]["evidence"][0]["quote"]) == 500
    assert any("proposal_ids truncated" in msg
               for msg in state.get("warnings") or [])

    # approve/reject normalizes malformed pending input before writing.
    malformed = core.new_job_state("approve-normalize.docx")
    raw = copy.deepcopy(_payload())
    raw["proposals"].append("bad-row")
    raw["proposals"][0]["evidence"][0]["quote"] = "Q" * 700
    malformed["book_bible_approval"] = raw
    approved = approval_state.approve_book_bible_approval(
        malformed, actor="chief", at="2026-12-21T04:00:00+00:00")
    assert approved.changed and approved.start_allowed
    approved_record = malformed["book_bible_approval"]
    assert len(approved_record["proposals"]) == 2
    assert len(approved_record["proposals"][0]["evidence"][0]["quote"]) == 500
    assert any("proposals[2] dropped" in msg
               for msg in malformed.get("warnings") or [])
    assert any("quote truncated to 500" in msg
               for msg in malformed.get("warnings") or [])

    malformed_reject = core.new_job_state("reject-normalize.docx")
    raw_reject = copy.deepcopy(_payload())
    raw_reject["proposals"].append("bad-row")
    malformed_reject["book_bible_approval"] = raw_reject
    rejected = approval_state.reject_book_bible_approval(
        malformed_reject, actor="chief", at="2026-12-21T05:00:00+00:00")
    assert rejected.changed
    assert len(malformed_reject["book_bible_approval"]["proposals"]) == 2
    assert any("proposals[2] dropped" in msg
               for msg in malformed_reject.get("warnings") or [])


def test_save_hot_path_with_2000_proposals_matches_empty_key_cost(outputs):
    proposals = [
        _proposal(f"bp-{index:04d}", status="proposed",
                  evidence=[{"segment_uid": "seg", "quote": "q"}])
        for index in range(2000)
    ]
    payload = approval_state.normalize_book_bible_approval({
        "schema_version": 1,
        "seq": 1,
        "work_order": None,
        "proposals": proposals,
        "approved_rules": [],
    })
    assert payload is not None and len(payload["proposals"]) == 2000
    base = core.new_job_state("hot-base.docx")
    base["book_bible_approval"] = None
    # Serialising a 2000-proposal payload costs disk/JSON time no matter which
    # key holds it; give the baseline the same bytes under a neutral key so the
    # comparison isolates the extra normalize/copy work (the thing under test).
    import copy as _copy
    base["_hot_path_ballast"] = _copy.deepcopy(payload)
    heavy = core.new_job_state("hot-heavy.docx")
    heavy["book_bible_approval"] = payload
    # Warm up filesystem/page-cache paths equally.
    core.save_job_state("hot-base", base)
    core.save_job_state("hot-heavy", heavy)
    base_times: list[float] = []
    heavy_times: list[float] = []
    for index in range(10):
        if index % 2:
            t0 = time.perf_counter()
            core.save_job_state("hot-heavy", heavy)
            heavy_times.append((time.perf_counter() - t0) * 1000)
            t0 = time.perf_counter()
            core.save_job_state("hot-base", base)
            base_times.append((time.perf_counter() - t0) * 1000)
        else:
            t0 = time.perf_counter()
            core.save_job_state("hot-base", base)
            base_times.append((time.perf_counter() - t0) * 1000)
            t0 = time.perf_counter()
            core.save_job_state("hot-heavy", heavy)
            heavy_times.append((time.perf_counter() - t0) * 1000)
    # The save path does not normalize/copy the payload: same object survives.
    assert heavy["book_bible_approval"] is payload
    import statistics
    med_base = statistics.median(base_times)
    med_heavy = statistics.median(heavy_times)
    diff = med_heavy - med_base
    # Compare medians and allow max(15 ms, 30%) so CI jitter cannot flake this;
    # the real delta is ~0 once normalization is off the save path.
    limit = max(15.0, 0.30 * med_base)
    assert diff < limit, (
        f"save with 2000 proposals costs {diff:.2f} ms more per save "
        f"(heavy median {med_heavy:.2f} ms, base median {med_base:.2f} ms, limit {limit:.2f} ms)")


def test_approve_and_reject_update_persisted_state_via_state_machine(outputs):
    state = core.new_job_state("decision.docx")
    state["book_bible_approval"] = copy.deepcopy(_payload())
    accepted = approval_state.approve_book_bible_approval(
        state, actor="chief_editor", note="批准开工", expected_version=2,
        at="2026-12-21T01:00:00+00:00")
    assert accepted.changed and accepted.start_allowed
    assert accepted.reason == "approved"
    record = state["book_bible_approval"]
    work = record["work_order"]
    assert work["status"] == "approved"
    assert work["approved_version"] == work["started_version"] == 2
    assert work["decided_by"] == "chief_editor"
    assert work["decision_note"] == "批准开工"
    assert work["decided_at"] == "2026-12-21T01:00:00+00:00"
    assert work["started_at"] == "2026-12-21T01:00:00+00:00"
    assert {row["status"] for row in record["proposals"]} == {"approved"}
    assert {row["decided_at"] for row in record["proposals"]} == {
        "2026-12-21T01:00:00+00:00"}
    assert record["approved_rules"] == _payload()["approved_rules"]

    again = approval_state.approve_book_bible_approval(
        state, actor="chief_editor", at="2026-12-21T02:00:00+00:00")
    assert not again.changed and not again.start_allowed
    assert again.reason == "already_started"
    assert state["book_bible_approval"] == record

    rejected_after = approval_state.reject_book_bible_approval(state)
    assert not rejected_after.changed
    assert rejected_after.reason == "already_approved"
    assert state["book_bible_approval"] == record

    # Rejection of a fresh pending order updates work order and proposals.
    pending = core.new_job_state("reject.docx")
    pending["book_bible_approval"] = copy.deepcopy(_payload())
    rejected = approval_state.reject_book_bible_approval(
        pending, actor="chief", note="证据不足", expected_version=2,
        at="2026-12-21T03:00:00+00:00")
    assert rejected.changed and not rejected.start_allowed
    assert rejected.reason == "rejected"
    rejected_record = pending["book_bible_approval"]
    assert rejected_record["work_order"]["status"] == "rejected"
    assert rejected_record["work_order"]["decided_by"] == "chief"
    assert {row["status"] for row in rejected_record["proposals"]} == {
        "rejected"}
    repeat = approval_state.reject_book_bible_approval(pending)
    assert not repeat.changed and pending["book_bible_approval"] == rejected_record


def test_snapshot_identity_and_source_rollback_carry_approval_payload(outputs):
    legacy = state_migration.migrate_state(core.new_job_state("snapshot.docx"))
    for key in ("qa_triage_enabled", "finding_triage",
                "qa_escalation_enabled", "qa_escalation",
                "book_bible_approval"):
        legacy.pop(key, None)
    legacy_identity = snapshots.state_identity(legacy)
    migrated = state_migration.migrate_state(copy.deepcopy(legacy))
    assert migrated["book_bible_approval"] is None
    assert snapshots.state_matches_identity(migrated, legacy_identity)
    with_approval = dict(migrated,
                         book_bible_approval=copy.deepcopy(_payload()))
    assert snapshots.state_identity(with_approval) != legacy_identity
    assert not snapshots.state_matches_identity(with_approval, legacy_identity)

    # Source-update snapshot/rollback restores the approval decision with state.
    from folith.source_update.executor import (
        create_source_update_snapshot, rollback_source_update)
    job_id = "approval-rollback"
    state = core.new_job_state("rollback.docx")
    state.update(
        paras=["Paragraph 1."], p1_done=True,
        pairs=[{"source": "Paragraph 1.", "target": "段落一。",
                "segment_uid": "u1"}],
        book_bible_approval=copy.deepcopy(_payload()),
    )
    core.save_source(job_id, b"original source")
    core.save_job_state(job_id, state)
    manifest = create_source_update_snapshot(job_id, state)
    assert manifest["snapshot_id"] == "snap-0001"
    changed = core.load_job_state(job_id)
    changed["book_bible_approval"]["seq"] = 99
    changed["book_bible_approval"]["proposals"] = []
    core.save_job_state(job_id, changed)
    assert core.load_job_state(job_id)["book_bible_approval"]["seq"] == 99
    restored = rollback_source_update(job_id)
    assert restored["book_bible_approval"] == _payload()
    assert core.load_job_state(job_id)["book_bible_approval"] == _payload()
