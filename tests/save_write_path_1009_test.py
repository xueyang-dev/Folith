"""#1009 / OC-220: cheaper save path without weakening durability or atomicity."""
from __future__ import annotations

import gc
import json
from pathlib import Path

import pytest

import core
from folith import delivery, snapshots
from folith.qt import adapter
from folith.storage import cold_state, job_repository as repo, save_gc, state_journal


@pytest.fixture
def isolated(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    repo.invalidate_cache()
    state_journal.reset_dir_cache()
    cold_state.invalidate()
    try:
        yield tmp_path
    finally:
        repo.invalidate_cache()
        state_journal.reset_dir_cache()
        cold_state.invalidate()


def _state(target0="old-0", target1="old-1"):
    state = core.new_job_state("save.docx")
    state.update(
        p1_done=True, p2_done=True,
        paras=["source-0", "source-1"],
        pairs=[
            {"segment_uid": "s0", "source": "source-0", "target": target0},
            {"segment_uid": "s1", "source": "source-1", "target": target1},
        ],
        delivery_status="draft",
    )
    return state


def test_draft_save_skips_canonical_identity_until_a_snapshot_exists(isolated, monkeypatch):
    calls = []
    real_identity = snapshots.state_identity

    def counting(state):
        calls.append(1)
        return real_identity(state)

    monkeypatch.setattr(snapshots, "state_identity", counting)
    state = _state()
    core.save_job_state("draft-no-snapshot", state)
    assert calls == []
    raw = json.loads(core.job_state_path("draft-no-snapshot").read_text(encoding="utf-8"))
    assert "translation_state_identity" not in raw
    assert not (core.job_dir("draft-no-snapshot") / snapshots.SNAPSHOT_DIR).exists()

    # Once a frozen delivery exists the canonical identity is required to
    # detect divergence; the next edit still computes and reports it.
    snapshots.create_snapshot(
        core.job_dir("draft-no-snapshot"), "draft-no-snapshot", state,
        {"delivery_manifest.json": b"{}\n"}, {}, {})
    state["pairs"][0]["target"] = "edited-after-freeze"
    core.save_job_state("draft-no-snapshot", state)
    assert calls and state["translation_state_identity"] == real_identity(state)
    assert core.delivery_snapshot_status(
        "draft-no-snapshot", core.load_job_state("draft-no-snapshot"))["diverged"] is True


def test_finding_id_cache_matches_reference_including_edge_cases():
    cases = [
        {"finding_id": "custom-1"},
        {"id": "legacy", "review_event_id": "evt", "reason": "why"},
        {"type": "check", "segment_id": 3, "reason": "missing",
         "evidence_refs": ["b", 2], "evidence_ids": ["a", None],
         "detected_text": "x", "suggested_target": "y", "review_detail": "z"},
        {"type": "check", "segment_index": 0, "reason": {"legacy": "dict"},
         "review_event_id": "evt-dict"},
        {"type": "check", "segment_index": 1, "reason": "no identity",
         "evidence_refs": 0, "evidence_ids": ""},
    ]
    for finding in cases:
        expected = delivery._uncached_finding_id(finding)
        assert delivery.finding_id(finding) == expected
        assert delivery.finding_id(dict(finding)) == expected

    finding = {
        "type": "check", "segment_index": 2, "reason": "first",
        "review_event_id": "evt-mut", "evidence_refs": ["e1"],
    }
    first = delivery.finding_id(finding)
    assert delivery.finding_id(finding) == first
    finding["reason"] = "second"
    assert delivery.finding_id(finding) != first
    finding["evidence_refs"] = ["e2"]
    assert delivery.finding_id(finding) == delivery._uncached_finding_id(finding)


def test_valid_hint_reuses_state_copy_without_mutating_or_reloading(isolated, monkeypatch):
    core.save_job_state("hint-valid", _state())
    hint = core.load_job_state("hint-valid")
    signature = adapter.state_signature("hint-valid")
    before_hint = json.loads(json.dumps(hint, ensure_ascii=False))

    monkeypatch.setattr(
        core, "load_job_state",
        lambda _job: (_ for _ in ()).throw(AssertionError("save must reuse the verified hint")))
    saved = adapter.submit_edit(
        "hint-valid", 0, "new-0", state=hint, state_signature=signature)
    assert saved["pairs"][0]["target"] == "new-0"
    assert json.loads(json.dumps(hint, ensure_ascii=False)) == before_hint
    raw = json.loads(core.job_state_path("hint-valid").read_text(encoding="utf-8"))
    assert raw["pairs"][0]["target"] == "new-0"


def test_stale_hint_signature_falls_back_to_authoritative_state(isolated):
    core.save_job_state("hint-stale", _state())
    hint = core.load_job_state("hint-stale")
    old_signature = adapter.state_signature("hint-stale")
    core.save_translation_edit("hint-stale", 1, "external-1")

    saved = adapter.submit_edit(
        "hint-stale", 0, "local-0", state=hint, state_signature=old_signature)
    assert saved["pairs"][0]["target"] == "local-0"
    assert saved["pairs"][1]["target"] == "external-1"
    raw = json.loads(core.job_state_path("hint-stale").read_text(encoding="utf-8"))
    assert [p["target"] for p in raw["pairs"]] == ["local-0", "external-1"]


def test_stale_hint_cannot_bypass_a_newly_readonly_segment(isolated):
    core.save_job_state("hint-locked", _state())
    hint = core.load_job_state("hint-locked")
    old_signature = adapter.state_signature("hint-locked")

    def lock(state):
        state["pairs"][0]["readonly"] = True

    core.mutate_job_state("hint-locked", lock)
    with pytest.raises(adapter.AdapterError, match="已锁定"):
        adapter.submit_edit(
            "hint-locked", 0, "must-not-land", state=hint, state_signature=old_signature)
    raw = json.loads(core.job_state_path("hint-locked").read_text(encoding="utf-8"))
    assert raw["pairs"][0]["target"] == "old-0"


def test_failed_atomic_replace_keeps_old_snapshot_and_hint_intact(isolated, monkeypatch):
    job = "hint-atomic"
    core.save_job_state(job, _state())
    old_bytes = core.job_state_path(job).read_bytes()
    hint = core.load_job_state(job)
    signature = adapter.state_signature(job)
    real_replace = repo.replace_file

    def interrupted(source, destination):
        if Path(destination).name == "state.json":
            raise OSError("simulated interruption before commit")
        return real_replace(source, destination)

    monkeypatch.setattr(repo, "replace_file", interrupted)
    with pytest.raises(OSError, match="simulated interruption"):
        adapter.submit_edit(job, 0, "not-committed", state=hint, state_signature=signature)
    assert core.job_state_path(job).read_bytes() == old_bytes
    assert hint["pairs"][0]["target"] == "old-0"
    assert not list(core.job_dir(job).glob("state.json.*.tmp"))

    monkeypatch.setattr(repo, "replace_file", real_replace)
    saved = adapter.submit_edit(job, 0, "committed", state=hint, state_signature=signature)
    assert saved["pairs"][0]["target"] == "committed"
    raw = json.loads(core.job_state_path(job).read_text(encoding="utf-8"))
    assert raw["pairs"][0]["target"] == "committed"


def test_pause_cycles_restores_gc_and_collects_once(monkeypatch):
    was_enabled = gc.isenabled()
    gc.enable()
    calls = []
    real_collect = gc.collect

    def collect(*args, **kwargs):
        calls.append(args)
        return real_collect()

    monkeypatch.setattr(gc, "collect", collect)
    try:
        with save_gc.pause_cycles():
            assert gc.isenabled() is False
            with save_gc.pause_cycles():
                assert gc.isenabled() is False
        assert gc.isenabled() is True
        assert calls == [()]

        calls.clear()
        with pytest.raises(RuntimeError):
            with save_gc.pause_cycles():
                raise RuntimeError("boom")
        assert gc.isenabled() is True
        assert calls == [()]

        gc.disable()
        with save_gc.pause_cycles():
            pass
        assert gc.isenabled() is False
        assert calls == [()]
    finally:
        if was_enabled:
            gc.enable()
        else:
            gc.disable()
