"""OC-304 / #944 §5: approval startup gate integration tests."""
from __future__ import annotations

import copy
import json
import time

import pytest

import core
from folith import book_bible_approval_gate as gate
from folith import book_bible_approval_state as approval_state
from folith.storage import job_repository as repo


@pytest.fixture()
def outputs(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    repo.invalidate_cache()
    yield tmp_path
    repo.invalidate_cache()


def _proposal(pid="bp-1", *, status="pending_approval",
              needs_verification=False, kind="address_rule"):
    return {
        "proposal_id": pid,
        "version": 1,
        "kind": kind,
        "source": "林小姐",
        "aliases": ["林岚"],
        "target": "阿岚",
        "speaker": "周衡",
        "addressee": "林岚",
        "usage": "address",
        "scope": "chapter:7",
        "exceptions": [],
        "evidence": [{
            "segment_uid": "seg-7", "quote": "周衡称她为林小姐。",
            "start": 6, "end": 9, "source_segment": 7,
        }],
        "inferred": True,
        "needs_verification": needs_verification,
        "status": status,
        "order_id": "bo-gate",
        "order_version": 2,
        "origin": "model_extraction",
    }


def _payload(status="pending_approval", *, started_version=None,
             approved_version=None, start_attempt_id=None,
             proposals=None):
    return {
        "schema_version": 1,
        "seq": 7,
        "work_order": {
            "order_id": "bo-gate",
            "version": 2,
            "status": status,
            "proposal_ids": ["bp-1", "bp-2"],
            "proposal_hash": "hash-proposals",
            "source_signature": "hash-source",
            "submitted_at": "2026-12-21T00:00:00+00:00",
            "submitted_by": "model_extraction",
            "approved_version": approved_version,
            "started_version": started_version,
            "start_attempt_id": start_attempt_id,
            "strict_terms": {
                "glossary_draft_hash": "hash-draft",
                "included_entry_ids": ["term-1"],
                "included_proposal_ids": ["bp-2"],
                "frozen_glossary_version": None,
                "frozen_glossary_hash": None,
            },
        },
        "proposals": proposals if proposals is not None else [
            _proposal("bp-1"),
            _proposal("bp-2", needs_verification=True, kind="term"),
        ],
        "approved_rules": [],
    }


def _state(filename="gate.docx", *, payload=None, enabled=True,
           pipeline_config=None, normalize=True):
    state = core.new_job_state(filename)
    state["pipeline_config"] = dict(pipeline_config or {})
    if enabled:
        state["pipeline_config"]["book_bible_approval_enabled"] = True
    if payload is not None:
        value = copy.deepcopy(payload)
        if normalize:
            value = approval_state.normalize_book_bible_approval(value)
        state["book_bible_approval"] = value
    return state


def _save(job_id, state):
    repo.save_job_state_atomic(job_id, state, output_dir=core.OUTPUT_DIR)
    repo.invalidate_cache()


def test_default_feature_off_allows_and_never_touches_state(outputs):
    assert approval_state.DEFAULT_FEATURE_ENABLED is False
    payload = _payload()
    state = _state(payload=payload, enabled=False)
    before = copy.deepcopy(state)
    result = gate.evaluate_start_gate(state)
    assert result.allowed is True and result.blocked is False
    assert result.reason == "feature_disabled"
    assert result["status"] == "feature_disabled"
    assert result.projection["allowed"] is True
    assert state == before
    # Explicit task switch turns the same state into a strict gate.
    explicit_state = copy.deepcopy(state)
    explicit_state["pipeline_config"]["book_bible_approval_enabled"] = True
    blocked = gate.evaluate_start_gate(explicit_state)
    assert blocked.allowed is False
    assert blocked.reason == gate.PENDING_REASON
    assert blocked.status == gate.PENDING_CHIEF_APPROVAL
    assert blocked.label == "待总编审批"
    assert blocked["pending_proposals"] == 2
    assert blocked["needs_verification"] == 1
    assert blocked["can_approve"] is True
    assert blocked["requires_approval"] is True


def test_default_feature_off_pipeline_reaches_same_next_step_without_writes(
        outputs, monkeypatch):
    job_id = "off-pipeline"
    state = _state("off.txt", payload=_payload(), enabled=False)
    state.update(paras=["Hello."], p1_done=True, p2_done=True)
    _save(job_id, state)
    called = []
    previous = core.trace.start_run_for_state

    def sentinel(*args, **kwargs):
        called.append("trace_start")
        raise RuntimeError("STOP_AFTER_GATE")

    monkeypatch.setattr(core.trace, "start_run_for_state", sentinel)
    try:
        with pytest.raises(RuntimeError, match="STOP_AFTER_GATE"):
            core.run_job_pipeline(
                job_id, "off.txt", None, provider="mock", api_key="x",
                model="m", target_lang="Chinese", auto_term=True,
                enable_report=False, translation_theory="")
    finally:
        monkeypatch.setattr(core.trace, "start_run_for_state", previous)
    assert called == ["trace_start"]
    # The gate did not publish a blocked runtime state, rewrite job state,
    # freeze terms, call a model, or write TM.
    assert not core.load_runtime_state(job_id).get("status") == gate.PENDING_CHIEF_APPROVAL
    reloaded = core.load_job_state(job_id)
    assert reloaded.get("translation_failures", []) == []
    assert reloaded.get("auto_terms", {}) == {}
    assert reloaded.get("glossary_frozen") is None
    assert reloaded["book_bible_approval"] == state["book_bible_approval"]


def test_default_feature_off_start_worker_path_is_unchanged(outputs,
                                                              monkeypatch):
    job_id = "off-worker"
    state = _state("off.txt", payload=_payload(), enabled=False)
    _save(job_id, state)
    started = []
    monkeypatch.setattr(
        core, "run_job_pipeline",
        lambda *args, **kwargs: started.append("pipeline") or state)
    # Gate allows the worker spawn; use a fake thread so no real pipeline runs.
    class FakeThread:
        def __init__(self, *args, **kwargs):
            self.args = args
            self.name = kwargs.get("name", "")

        def start(self):
            started.append("thread_started")

        def is_alive(self):
            return False

    monkeypatch.setattr(core.threading, "Thread", FakeThread)
    assert core.start_job_worker(job_id, "off.txt", None,
                                 {"provider": "mock"}) is True
    assert started == ["thread_started"]
    assert core.load_runtime_state(job_id).get("status") == "queued"


def test_pending_approval_pipeline_blocks_before_any_side_effect(outputs,
                                                                  monkeypatch):
    job_id = "pending-pipe"
    state = _state("pending.txt", payload=_payload())
    state.update(paras=["Hello."], p1_done=True, p2_done=True)
    _save(job_id, state)
    calls = []

    def forbidden(name):
        def _raise(*args, **kwargs):
            calls.append(name)
            raise AssertionError(f"{name} must not be called before approval")
        return _raise

    monkeypatch.setattr(core, "call_llm", forbidden("call_llm"))
    from folith import terminology as _terminology
    monkeypatch.setattr(_terminology, "extract_auto_terms_v2",
                        forbidden("extract_auto_terms"))
    monkeypatch.setattr(core, "freeze_glossary", forbidden("freeze_glossary"))
    monkeypatch.setattr(core, "save_tm", forbidden("save_tm"))
    state_path = core.job_dir(job_id) / "state.json"
    before_bytes = state_path.read_bytes()

    result = core.run_job_pipeline(
        job_id, "pending.txt", None, provider="mock", api_key="x", model="m",
        target_lang="Chinese", auto_term=True, enable_report=False,
        translation_theory="")
    assert result["status"] == "pending_chief_approval"
    assert result.status == "pending_chief_approval"
    assert result["status_label"] == "待总编审批"
    assert result["book_bible_approval"] == state["book_bible_approval"]
    assert state_path.read_bytes() == before_bytes
    assert calls == []
    runtime = core.load_runtime_state(job_id)
    assert runtime["status"] == "pending_chief_approval"
    assert runtime["phase_label"] == "待总编审批"
    assert runtime.get("worker", {}).get("owner_pid") is None
    # Recoverable: the task state is untouched and can be loaded/retried.
    reloaded = core.load_job_state(job_id)
    assert reloaded.get("translation_failures", []) == []
    assert reloaded.get("auto_terms", {}) == {}
    assert reloaded.get("glossary_frozen") is None
    assert reloaded["book_bible_approval"]["work_order"]["status"] == "pending_approval"
    assert core.job_is_active(job_id) is False


def test_pending_approval_worker_spawn_is_refused_without_worker_lock(outputs,
                                                                       monkeypatch):
    job_id = "pending-worker"
    state = _state("pending.txt", payload=_payload())
    _save(job_id, state)
    pipeline_calls = []
    monkeypatch.setattr(
        core, "run_job_pipeline",
        lambda *args, **kwargs: pipeline_calls.append("pipeline") or state)
    assert core.start_job_worker(job_id, "pending.txt", None,
                                 {"provider": "mock"}) is False
    assert pipeline_calls == []
    assert core.is_job_worker_alive(job_id) is False
    assert core.job_is_active(job_id) is False
    runtime = core.load_runtime_state(job_id)
    assert runtime["status"] == "pending_chief_approval"
    assert runtime["phase_label"] == "待总编审批"
    assert not (core.job_dir(job_id) / ".worker.lock").exists() or \
        not core.job_is_active(job_id)
    # No job state write / failure / freeze / TM was produced by the gate.
    reloaded = core.load_job_state(job_id)
    assert reloaded["book_bible_approval"] == state["book_bible_approval"]
    assert reloaded.get("translation_failures", []) == []
    assert reloaded.get("glossary_frozen") is None


def test_approved_order_allows_start_and_repeat_is_idempotent(outputs,
                                                                monkeypatch):
    job_id = "approved-start"
    payload = _payload(status="approved", approved_version=2,
                       started_version=2,
                       proposals=[_proposal("bp-1", status="approved"),
                                  _proposal("bp-2", status="approved")])
    state = _state("approved.txt", payload=payload)
    _save(job_id, state)
    allowed = gate.evaluate_start_gate(state)
    assert allowed.allowed is True and allowed.reason == "approved"
    assert allowed["already_started"] is True

    # Approved but not yet claimed (started_version unset) is allowed too.
    not_started = _state(
        "approved2.txt",
        payload=_payload(status="approved", approved_version=2))
    assert gate.evaluate_start_gate(not_started).allowed is True

    # Existing worker lock/liveness keeps a repeated start from spawning a
    # second worker; the approval state is not re-opened or re-frozen.
    started = []
    release = __import__("threading").Event()
    entered = __import__("threading").Event()

    def fake_pipeline(*args, **kwargs):
        started.append("pipeline")
        entered.set()
        release.wait(2.0)
        return core.load_job_state(job_id)

    monkeypatch.setattr(core, "run_job_pipeline", fake_pipeline)
    old_thread = core.threading.Thread

    def make_worker_thread(*args, **kwargs):
        return old_thread(*args, **kwargs)

    monkeypatch.setattr(core.threading, "Thread", make_worker_thread)
    assert core.start_job_worker(job_id, "approved.txt", None,
                                 {"provider": "mock"}) is True
    assert entered.wait(2.0)
    assert core.start_job_worker(job_id, "approved.txt", None,
                                 {"provider": "mock"}) is False
    assert started == ["pipeline"]
    release.set()
    deadline = time.monotonic() + 2.0
    while core.is_job_worker_alive(job_id) and time.monotonic() < deadline:
        time.sleep(0.01)
    assert core.is_job_worker_alive(job_id) is False
    reloaded = core.load_job_state(job_id)
    assert reloaded["book_bible_approval"]["work_order"]["status"] == "approved"


def test_rejected_malformed_high_version_and_empty_projection():
    rejected = gate.evaluate_start_gate(
        _state(payload=_payload(status="rejected")))
    assert rejected.allowed is False
    assert rejected.reason == "work_order_rejected"
    assert rejected["status"] == "work_order_rejected"

    stale = gate.evaluate_start_gate(
        _state(payload=_payload(status="stale")))
    assert stale.allowed is False
    assert stale.reason == "work_order_not_approved"

    unapproved = gate.evaluate_start_gate(
        _state(payload=_payload(status="approved", approved_version=1)))
    assert unapproved.allowed is False
    assert unapproved.reason == "work_order_not_approved"

    # Missing/null/empty and no work order stay compatible/allowed.
    empty = gate.evaluate_start_gate(_state())
    assert empty.allowed is True and empty.reason == "no_work_order"
    assert gate.evaluate_start_gate(
        _state(payload=None, enabled=True)).reason == "no_work_order"

    # A newer schema is read-only passthrough: allowed, never blocked/rewritten.
    future = {"schema_version": 99, "work_order": {"status": "pending_approval"}}
    future_state = _state(payload=future)
    before = copy.deepcopy(future_state)
    high = gate.evaluate_start_gate(future_state)
    assert high.allowed is True and high.reason == "no_work_order"
    assert high["read_only"] is True and high["warnings"]
    assert future_state == before

    # Present but corrupt work order blocks conservatively.
    corrupt = {"schema_version": 1, "seq": 0,
               "work_order": {"order_id": "", "version": "x",
                              "status": "weird"},
               "proposals": [], "approved_rules": []}
    malformed = gate.evaluate_start_gate(_state(payload=corrupt,
                                               normalize=False))
    assert malformed.allowed is False
    assert malformed.reason == gate.PENDING_REASON
    assert malformed["corrupt"] is True

    # The same corruption collapsed to work_order=null by state migration
    # still blocks conservatively via the migration warning.
    migrated_corrupt = _state(payload=corrupt, normalize=False)
    from folith import state_migration as _migration
    migrated = _migration.migrate_state(migrated_corrupt)
    assert migrated["book_bible_approval"]["work_order"] is None
    assert any("work_order dropped" in str(msg)
               for msg in migrated.get("warnings") or [])
    conservative = gate.evaluate_start_gate(migrated)
    assert conservative.allowed is False
    assert conservative.reason == gate.PENDING_REASON
    assert conservative["corrupt"] is True


def test_approval_state_reexports_gate_and_runtime_projection(outputs):
    payload = _payload()
    state = _state(payload=payload)
    assert approval_state.evaluate_start_gate(state).allowed is False
    assert approval_state.start_gate(state) == (
        False, gate.PENDING_REASON)
    assert approval_state.start_gate_projection(state)["status"] == \
        gate.PENDING_CHIEF_APPROVAL
    blocked = gate.blocked_pipeline_state(
        state, gate.evaluate_start_gate(state))
    assert blocked["status"] == "pending_chief_approval"
    assert blocked["status_label"] == "待总编审批"
    assert blocked["book_bible_approval"] == state["book_bible_approval"]
    assert "status" not in dict(blocked)  # virtual only; no new persisted field
    assert json.dumps(dict(blocked)) == json.dumps(state)


def test_blocked_pipeline_state_saves_and_serializes_without_virtual_keys(outputs):
    """Virtual status/phase/gate keys stay out of state.json and JSON dumps."""
    job_id = "blocked-save"
    state = _state("blocked.txt", payload=_payload())
    state.update(paras=["Hello."], p1_done=True)
    _save(job_id, state)
    result = core.run_job_pipeline(
        job_id, "blocked.txt", None, provider="mock", api_key="x", model="m",
        target_lang="Chinese", auto_term=True, enable_report=False,
        translation_theory="")
    assert isinstance(result, gate.BlockedPipelineState)
    virtual = set(result._virtual())
    assert all(key in result for key in virtual)
    assert not (virtual & set(dict(result)))

    serialized = json.loads(json.dumps(result))
    assert not (virtual & set(serialized))
    assert set(serialized) == set(dict(result))

    # Passing the blocked return value straight to save_job_state must write
    # only the real state keys, with no virtual status/phase/gate fields.
    core.save_job_state(job_id, result)
    raw = json.loads((core.job_dir(job_id) / "state.json").read_text(
        encoding="utf-8"))
    assert not (virtual & set(raw))
    assert raw["book_bible_approval"]["work_order"]["status"] == "pending_approval"
    assert result["status"] == gate.PENDING_CHIEF_APPROVAL
    assert "status" not in dict(result)


def _corrupt_state(filename="corrupt-recover.docx"):
    corrupt = {"schema_version": 1, "seq": 0,
               "work_order": {"order_id": "", "version": "x",
                              "status": "weird"},
               "proposals": [], "approved_rules": []}
    state = _state(filename, payload=corrupt, normalize=False)
    from folith import state_migration as _migration
    return _migration.migrate_state(state)


def test_corrupt_work_order_gate_releases_after_reproposal(outputs):
    state = _corrupt_state("repropose.docx")
    blocked = gate.evaluate_start_gate(state)
    assert blocked.allowed is False and blocked["corrupt"] is True
    assert any("work_order dropped" in str(message)
               for message in state.get("warnings") or [])

    new_payload = _payload(status="pending_approval")
    new_payload["work_order"]["order_id"] = "bo-gate-v3"
    new_payload["work_order"]["version"] = 3
    for row in new_payload["proposals"]:
        row["order_version"] = 3
    written = approval_state.set_book_bible_approval(state, new_payload)
    assert written.ok
    assert not any("work_order dropped" in str(message)
                   for message in state.get("warnings") or [])
    pending = gate.evaluate_start_gate(state)
    assert pending.allowed is False and pending["corrupt"] is False
    assert pending.reason == gate.PENDING_REASON
    approved = approval_state.approve_book_bible_approval(
        state, expected_version=3)
    assert approved.changed and approved.start_allowed
    allowed = gate.evaluate_start_gate(state)
    assert allowed.allowed is True and allowed.reason == "approved"

    # Re-proposing a valid approved work order also releases the old marker.
    direct = _corrupt_state("repropose-approved.docx")
    approved_payload = _payload(
        status="approved", approved_version=2, started_version=2,
        proposals=[_proposal("bp-1", status="approved"),
                   _proposal("bp-2", status="approved")])
    written2 = approval_state.set_book_bible_approval(direct, approved_payload)
    assert written2.ok
    assert gate.evaluate_start_gate(direct).allowed is True


def test_corrupt_work_order_gate_releases_after_explicit_reject(outputs):
    for filename, normalize in (("reject-migrated.docx", True),
                                ("reject-raw.docx", False)):
        if normalize:
            state = _corrupt_state(filename)
        else:
            corrupt = {"schema_version": 1, "seq": 0,
                       "work_order": {"order_id": "", "version": "x",
                                      "status": "weird"},
                       "proposals": [], "approved_rules": []}
            state = _state(filename, payload=corrupt, normalize=False)
        blocked = gate.evaluate_start_gate(state)
        assert blocked.allowed is False and blocked["corrupt"] is True

        rejected = approval_state.reject_book_bible_approval(state)
        assert rejected.changed and rejected.start_allowed
        assert rejected.reason == "rejected"
        assert not any("work_order dropped" in str(message)
                       for message in state.get("warnings") or [])
        allowed = gate.evaluate_start_gate(state)
        assert allowed.allowed is True
        assert allowed.reason == "no_work_order"
        assert allowed["corrupt"] is False
        assert state["book_bible_approval"] is None or isinstance(
            state["book_bible_approval"], dict)
        if isinstance(state["book_bible_approval"], dict):
            assert state["book_bible_approval"].get("work_order") is None
        # Repeating the reject is a no-op and leaves the gate open.
        again = approval_state.reject_book_bible_approval(state)
        assert not again.changed
        assert gate.evaluate_start_gate(state).allowed is True
