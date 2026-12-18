"""#1009 / OC-220: cheaper save path without weakening durability or atomicity."""
from __future__ import annotations

import gc
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

import core
from folith import delivery, job_lock, snapshots
from folith.qt import adapter
from folith.storage import cold_state, job_repository as repo, save_gc, state_journal

ROOT = Path(__file__).resolve().parents[1]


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
    # A fresh task computes the compat identity once so the persisted field
    # contract is unchanged; ordinary subsequent draft saves reuse it.
    assert calls == [1]
    raw = json.loads(core.job_state_path("draft-no-snapshot").read_text(encoding="utf-8"))
    assert isinstance(raw["translation_state_identity"], str)
    assert raw["translation_state_identity"]
    summary = json.loads(
        (core.job_dir("draft-no-snapshot") / "summary.json").read_text(encoding="utf-8"))
    assert summary["translation_state_identity"] == raw["translation_state_identity"]
    assert not (core.job_dir("draft-no-snapshot") / snapshots.SNAPSHOT_DIR).exists()
    calls.clear()
    state["pairs"][1]["target"] = "draft-second-save"
    core.save_job_state("draft-no-snapshot", state)
    assert calls == []
    raw2 = json.loads(core.job_state_path("draft-no-snapshot").read_text(encoding="utf-8"))
    assert raw2["translation_state_identity"] == raw["translation_state_identity"]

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


def test_finding_id_cache_distinguishes_json_number_types_and_bool():
    cases = [
        {"type": "check", "segment_index": 1, "reason": "x", "review_event_id": "e"},
        {"type": "check", "segment_index": True, "reason": "x", "review_event_id": "e"},
        {"type": "check", "segment_index": 1.0, "reason": "x", "review_event_id": "e"},
        {"type": "check", "segment_index": 0.0, "reason": "x", "review_event_id": "e"},
        {"type": "check", "segment_index": -0.0, "reason": "x", "review_event_id": "e"},
        {"type": "check", "segment_index": 0, "reason": "x", "review_event_id": False},
        {"type": "check", "segment_index": 0, "reason": "x", "review_event_id": 0},
    ]
    uncached = [delivery._uncached_finding_id(case) for case in cases]
    assert len({uncached[0], uncached[1], uncached[2]}) == 3
    assert uncached[3] != uncached[4]
    # 0/False both fall back to the same identity in the legacy reference.
    assert uncached[5] == uncached[6]
    # Both call orders must return the same, uncached, per-input IDs.
    for case, expected in zip(cases, uncached, strict=True):
        assert delivery.finding_id(case) == expected
    for case, expected in zip(reversed(cases), reversed(uncached), strict=True):
        assert delivery.finding_id(case) == expected
    assert delivery.finding_id(cases[0]) != delivery.finding_id(cases[1])
    assert delivery.finding_id(cases[1]) != delivery.finding_id(cases[2])


def test_normalize_state_findings_preserves_alias_count_and_int_duplicate_type():
    shared = {
        "type": "check", "severity": "blocking", "segment_index": 0,
        "reason": "alias", "review_event_id": "evt-alias",
    }
    state = {"findings": [shared, shared, shared]}
    normalized = delivery.normalize_state_findings(state)
    assert len(normalized["findings"]) == 1
    assert normalized["findings"][0]["duplicate_count"] == 3

    float_count = {
        "type": "check", "severity": "blocking", "segment_index": 1,
        "reason": "float-count", "duplicate_count": 1.0,
    }
    normalized = delivery.normalize_state_findings({"findings": [float_count]})
    assert normalized["findings"][0]["duplicate_count"] == 1
    assert type(normalized["findings"][0]["duplicate_count"]) is int

    # bool/int segment indexes are different JSON findings and must not merge.
    state = {"findings": [
        {"type": "check", "severity": "blocking", "segment_index": 1, "reason": "one"},
        {"type": "check", "severity": "blocking", "segment_index": True, "reason": "one"},
    ]}
    normalized = delivery.normalize_state_findings(state)
    assert len(normalized["findings"]) == 2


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


def test_deleted_job_is_not_resurrected_by_missing_or_stale_signature(isolated):
    job = "deleted-hint"
    core.save_job_state(job, _state())
    hint = core.load_job_state(job)
    old_signature = adapter.state_signature(job)
    core.delete_job(job)
    assert not core.job_dir(job).exists()
    for signature in ("missing", old_signature):
        with pytest.raises(adapter.AdapterError, match="找不到任务"):
            adapter.submit_edit(
                job, 0, "resurrect", state=hint, state_signature=signature)
        assert not core.job_dir(job).exists()
        with pytest.raises(ValueError, match="找不到任务"):
            core.save_translation_edit(
                job, 0, "resurrect", state_hint=hint, state_signature=signature)
        assert not core.job_dir(job).exists()
    adapter.save_draft(job, "s0", "late draft")
    assert not core.job_dir(job).exists()


def test_deleted_job_draft_save_does_not_create_directory_or_files(isolated):
    job = "deleted-drafts"
    core.save_job_state(job, _state())
    core.delete_job(job)
    assert not core.job_dir(job).exists()
    for drafts in ({}, {"s0": {"text": "late"}}):
        assert core.save_translation_drafts(job, drafts) is None
        assert not core.job_dir(job).exists()
        assert not core.translation_drafts_path(job).exists()
    core.clear_translation_drafts(job)
    assert not core.job_dir(job).exists()


def test_deleted_job_update_runtime_state_does_not_create_directory_or_files(isolated):
    job = "deleted-runtime"
    core.save_job_state(job, _state())
    core.delete_job(job)
    target = core.job_dir(job)
    assert not target.exists()
    for policy in ("raise", "skip", "retry"):
        core.update_runtime_state(
            job, status="running", phase="translation", event="late",
            on_timeout=policy)
        assert not target.exists()
        assert not (target / ".runtime-write.lock").exists()
        assert not (target / "runtime_state.json").exists()
        assert not (target / "runtime_events.jsonl").exists()
    core._append_runtime_technical_log(job, "late technical log")
    try:
        raise RuntimeError("late diagnostic")
    except RuntimeError as exc:
        core._write_runtime_technical_log(job, exc)
    core._submit_runtime_status(
        job, status="running", phase="translation", event="late status",
        event_name="translation_generation")
    core.flush_runtime_status(job)
    core.reset_runtime_status(job)
    assert not target.exists()


def test_lock_acquire_without_parent_creation_keeps_deleted_dir_missing(isolated):
    missing = isolated / "gone" / ".runtime-write.lock"
    with pytest.raises(FileNotFoundError):
        job_lock.acquire(missing, blocking=False)
    assert not missing.parent.exists()
    explicit = isolated / "gone-explicit" / ".lock"
    with pytest.raises(FileNotFoundError):
        job_lock.acquire(explicit, blocking=False, create_parent=False)
    assert not explicit.parent.exists()


def test_saved_state_signature_survives_done_race_and_cannot_resurrect(isolated):
    job = "done-race"
    core.save_job_state(job, _state())
    hint = core.load_job_state(job)
    signature = adapter.state_signature(job)
    saved = core.save_translation_edit(
        job, 0, "edit-1", state_hint=hint, state_signature=signature)
    saved_signature = adapter.saved_state_signature(job, saved)
    assert saved_signature == adapter.state_signature(job)
    assert saved_signature != "missing"
    core.delete_job(job)
    # The window's done callback may read the transaction-captured signature
    # after another operation deleted the job; it must not turn into a
    # "missing" hint that recreates the folder on the next save.
    assert adapter.saved_state_signature(job, saved) == saved_signature
    with pytest.raises(adapter.AdapterError, match="找不到任务"):
        adapter.submit_edit(
            job, 0, "edit-2", state=saved, state_signature=saved_signature)
    assert not core.job_dir(job).exists()


def test_external_write_between_save_and_remember_forces_authoritative_reload(
        isolated, monkeypatch):
    job = "lost-update"
    core.save_job_state(job, _state())
    hint = core.load_job_state(job)
    signature = adapter.state_signature(job)
    real_atomic = repo.save_job_state_atomic
    injected = []

    def atomic_then_external_writer(job_id, state, output_dir=None):
        result = real_atomic(job_id, state, output_dir=output_dir)
        if not injected:
            injected.append(True)
            # Another writer lands after our atomic save but before
            # save_translation_edit remembers its state hint.
            current = core.load_job_state(job_id)
            current["pairs"][1]["target"] = "external-1"
            real_atomic(job_id, current, output_dir=output_dir)
        return result

    monkeypatch.setattr(repo, "save_job_state_atomic", atomic_then_external_writer)
    saved = adapter.submit_edit(
        job, 0, "edit-0", state=hint, state_signature=signature)
    assert injected == [True]
    saved_signature = adapter.saved_state_signature(job, saved)
    # The hint remains bound to the revision we wrote, not the later writer's.
    assert saved_signature != adapter.state_signature(job)
    next_saved = adapter.submit_edit(
        job, 0, "edit-0b", state=saved, state_signature=saved_signature)
    assert next_saved["pairs"][0]["target"] == "edit-0b"
    assert next_saved["pairs"][1]["target"] == "external-1"
    raw = json.loads(core.job_state_path(job).read_text(encoding="utf-8"))
    assert [p["target"] for p in raw["pairs"]] == ["edit-0b", "external-1"]


def test_external_journal_write_before_remember_forces_authoritative_reload(
        isolated, monkeypatch):
    job = "lost-update-journal"
    core.save_job_state(job, _state())
    hint = core.load_job_state(job)
    signature = adapter.state_signature(job)
    real_remember = core._state_hint.remember
    injected = []

    def remember_after_external_journal(state, job_id, saved_signature):
        if not injected:
            injected.append(True)
            state_journal.append_mutation(job_id, {
                "schema": state_journal.JOURNAL_SCHEMA_VERSION,
                "mutation": state_journal.MUTATION_TRANSLATION_BATCH,
                "seq": 1,
                "offset": 1,
                "pairs": [{"segment_uid": "s1", "source": "source-1",
                           "target": "external-1"}],
                "segment_ids": ["s1"],
            })
        return real_remember(state, job_id, saved_signature)

    monkeypatch.setattr(core._state_hint, "remember", remember_after_external_journal)
    saved = adapter.submit_edit(
        job, 0, "edit-0", state=hint, state_signature=signature)
    assert injected == [True]
    saved_signature = adapter.saved_state_signature(job, saved)
    assert saved_signature != adapter.state_signature(job)
    next_saved = adapter.submit_edit(
        job, 0, "edit-0b", state=saved, state_signature=saved_signature)
    assert next_saved["pairs"][0]["target"] == "edit-0b"
    assert next_saved["pairs"][1]["target"] == "external-1"
    raw = json.loads(core.job_state_path(job).read_text(encoding="utf-8"))
    assert [p["target"] for p in raw["pairs"]] == ["edit-0b", "external-1"]


def test_foreign_job_hint_is_rejected_and_cannot_overwrite_target(isolated):
    core.save_job_state("foreign-a", _state("a-0", "a-1"))
    core.save_job_state("foreign-b", _state("b-0", "b-1"))
    hint_a = core.load_job_state("foreign-a")
    signature_b = adapter.state_signature("foreign-b")
    saved = adapter.submit_edit(
        "foreign-b", 0, "b-edited", state=hint_a, state_signature=signature_b)
    assert saved["pairs"][0]["target"] == "b-edited"
    raw_a = json.loads(core.job_state_path("foreign-a").read_text(encoding="utf-8"))
    raw_b = json.loads(core.job_state_path("foreign-b").read_text(encoding="utf-8"))
    assert raw_a["pairs"][0]["target"] == "a-0"
    assert raw_b["pairs"][0]["target"] == "b-edited"
    assert raw_b["pairs"][1]["target"] == "b-1"


def test_concurrent_hint_and_plain_saves_keep_both_edits(isolated):
    for round_index in range(4):
        job = f"concurrent-hint-{round_index}"
        core.save_job_state(job, _state())
        hint = core.load_job_state(job)
        signature = adapter.state_signature(job)
        barrier = threading.Barrier(2)
        errors = []

        def save_hint(round_value=round_index, job_id=job, gate=barrier,
                      hint_state=hint, hint_signature=signature, errors_list=errors):
            try:
                gate.wait(5)
                adapter.submit_edit(
                    job_id, 0, f"hint-{round_value}",
                    state=hint_state, state_signature=hint_signature)
            except BaseException as exc:  # noqa: BLE001
                errors_list.append(exc)

        def save_plain(round_value=round_index, job_id=job, gate=barrier,
                       errors_list=errors):
            try:
                gate.wait(5)
                adapter.submit_edit(job_id, 1, f"plain-{round_value}")
            except BaseException as exc:  # noqa: BLE001
                errors_list.append(exc)

        threads = [threading.Thread(target=save_hint),
                   threading.Thread(target=save_plain)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        assert not any(thread.is_alive() for thread in threads)
        assert not errors, errors
        raw = json.loads(core.job_state_path(job).read_text(encoding="utf-8"))
        assert [p["target"] for p in raw["pairs"]] == [
            f"hint-{round_index}", f"plain-{round_index}"]


def test_killed_subprocess_leaves_old_snapshot_intact_and_readable(isolated, tmp_path):
    job = "killed-child"
    core.save_job_state(job, _state())
    old_bytes = core.job_state_path(job).read_bytes()
    marker = tmp_path / "replace-started"
    child_code = r"""
import os, sys, time
from pathlib import Path
repo_root, data_dir, marker, job = sys.argv[1:5]
os.chdir(repo_root)
sys.path.insert(0, repo_root)
import core
from folith.qt import adapter
from folith.storage import job_repository as repo
core.OUTPUT_DIR = Path(data_dir)
def blocked(source, destination):
    Path(marker).write_text(str(source), encoding="utf-8")
    time.sleep(60)
repo.replace_file = blocked
hint = core.load_job_state(job)
sig = adapter.state_signature(job)
adapter.submit_edit(job, 0, "from-killed-child", state=hint, state_signature=sig)
"""
    env = dict(os.environ)
    env.update({"PYTHONDONTWRITEBYTECODE": "1", "FOLITH_SKIP_ONBOARDING": "1",
                "QT_QPA_PLATFORM": "offscreen"})
    proc = subprocess.Popen(
        [sys.executable, "-c", child_code, str(ROOT), str(core.OUTPUT_DIR),
         str(marker), job],
        cwd=str(ROOT), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and not marker.exists():
            if proc.poll() is not None:
                pytest.fail(f"child exited before replace window: {proc.returncode}")
            time.sleep(0.02)
        assert marker.exists(), "child never reached the temp-write window"
        proc.kill()
        proc.wait(timeout=10)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)
    assert core.job_state_path(job).read_bytes() == old_bytes
    repo.invalidate_cache()
    cold_state.invalidate()
    loaded = core.load_job_state(job)
    assert loaded is not None
    assert loaded["pairs"][0]["target"] == "old-0"
    assert json.loads(old_bytes)["pairs"][0]["target"] == "old-0"

    hint = core.load_job_state(job)
    signature = adapter.state_signature(job)
    saved = adapter.submit_edit(job, 0, "after-kill", state=hint, state_signature=signature)
    assert saved["pairs"][0]["target"] == "after-kill"
    raw = json.loads(core.job_state_path(job).read_text(encoding="utf-8"))
    assert raw["pairs"][0]["target"] == "after-kill"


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
    assert gc.isenabled() is True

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

        calls.clear()
        gc.disable()
        with save_gc.pause_cycles():
            pass
        assert gc.isenabled() is False
        assert calls == []
    finally:
        if was_enabled:
            gc.enable()
        else:
            gc.disable()


def test_pause_cycles_nested_across_threads_collects_once(monkeypatch):
    was_enabled = gc.isenabled()
    gc.enable()
    calls = []
    real_collect = gc.collect

    def collect(*args, **kwargs):
        calls.append(args)
        return real_collect()

    monkeypatch.setattr(gc, "collect", collect)
    entered = [threading.Event(), threading.Event()]
    release = threading.Event()
    errors = []

    def worker(slot):
        try:
            with save_gc.pause_cycles():
                entered[slot].set()
                release.wait(5)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    try:
        threads = [threading.Thread(target=worker, args=(slot,)) for slot in (0, 1)]
        for thread in threads:
            thread.start()
        assert entered[0].wait(5) and entered[1].wait(5)
        assert gc.isenabled() is False
        release.set()
        for thread in threads:
            thread.join(10)
        assert not errors
        assert calls == [()]
        assert gc.isenabled() is True
    finally:
        release.set()
        if was_enabled:
            gc.enable()
        else:
            gc.disable()


def test_pause_cycles_restores_enabled_when_collect_raises(monkeypatch):
    was_enabled = gc.isenabled()
    gc.enable()

    def broken(*args, **kwargs):
        raise RuntimeError("collect failed")

    monkeypatch.setattr(gc, "collect", broken)
    try:
        with pytest.raises(RuntimeError, match="collect failed"):
            with save_gc.pause_cycles():
                pass
        assert gc.isenabled() is True
    finally:
        if was_enabled:
            gc.enable()
        else:
            gc.disable()
