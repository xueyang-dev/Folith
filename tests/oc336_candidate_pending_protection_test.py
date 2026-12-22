"""OC-336 (G944-3): staging a candidate only supersedes an old pending candidate
when the new candidate actually replaces it.

Background/automatic results (review suggestion, retrospective, deterministic
fix, ripple ...) must leave an existing candidate under review untouched and
mark themselves stale with ``pending_candidate_protected``.  Explicit user
revisions keep the historical supersede behavior for the same segment only.
No persisted field is added: the on-disk candidate record bytes match the
existing ``translation_candidates.add_record`` shape exactly.
"""
from __future__ import annotations

import copy
import json

import pytest

import core
from folith import translation_candidates as tc
from folith.application import operations
from folith.engine import candidates as engine_candidates
from folith.storage import job_repository as repo


BACKGROUND_ORIGINS = (
    tc.ORIGIN_REVIEW,
    tc.ORIGIN_RETROSPECTIVE,
    tc.ORIGIN_DETERMINISTIC_FIX,
    tc.ORIGIN_BOOK_BIBLE_RIPPLE,
    tc.ORIGIN_BATCH,
    "batch_replace",
    "book_bible",
    "ripple",
    "ripple_unify",
    "auto_rewrite",
)

EXPLICIT_ORIGINS = (
    tc.ORIGIN_TARGETED,
    tc.ORIGIN_INSTRUCTED,
    tc.ORIGIN_TERM,
    tc.ORIGIN_CONCEPT,
    tc.ORIGIN_CHANGESET,
)


@pytest.fixture()
def job_env(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    repo.invalidate_cache()
    yield tmp_path
    repo.invalidate_cache()


def _pairs():
    return [
        {
            "segment_uid": "uid-0",
            "source": "第一段原文足够长以通过完整性检查。",
            "target": "第一段旧译文。",
            "target_provenance": "generated",
            "reviewed": False,
            "review_status": "not_reviewed",
            "from_tm": False,
        },
        {
            "segment_uid": "uid-1",
            "source": "第二段原文足够长以通过完整性检查。",
            "target": "第二段旧译文。",
            "target_provenance": "generated",
            "reviewed": False,
            "review_status": "not_reviewed",
            "from_tm": False,
        },
    ]


def _make_job(job_id, *, pairs=None, records=None):
    pairs = copy.deepcopy(pairs if pairs is not None else _pairs())
    state = core.new_job_state("oc336.docx")
    state.update({
        "p1_done": True,
        "p2_done": True,
        "paras": [pair["source"] for pair in pairs],
        "pairs": pairs,
        "findings": [],
        "review_stats": {},
        "translation_candidates": copy.deepcopy(records or []),
    })
    core.save_job_state(job_id, state)
    return core.load_job_state(job_id)


def _draft(index, pair, target, origin, *, baseline=None):
    return {
        "segment_index": index,
        "segment_uid": pair["segment_uid"],
        "source": pair["source"],
        "candidate_target": target,
        "origin": origin,
        "baseline": baseline if baseline is not None else tc.pair_signature(pair),
        "finding_ids": ["f-1"],
    }


def _record(candidate_id, index, pair, target, origin):
    return tc.make_record(
        candidate_id=candidate_id,
        segment_uid=pair["segment_uid"],
        segment_index=index,
        pair=pair,
        candidate_target=target,
        origin=origin,
        finding_ids=["f-old"],
    )


@pytest.mark.parametrize("origin", BACKGROUND_ORIGINS)
def test_background_result_never_overwrites_candidate_under_review(
        job_env, origin):
    job_id = f"oc336-bg-{origin}"
    old_pair = _pairs()[0]
    old = _record("cand-old", 0, old_pair, "人工待审稿。", tc.ORIGIN_TARGETED)
    state = _make_job(job_id, records=[old])
    before_old = copy.deepcopy(tc.by_id(state, "cand-old"))
    before_pairs = copy.deepcopy(state["pairs"])

    result = operations.submit_candidates(
        job_id, [_draft(0, before_pairs[0], "后台新结果。", origin)],
        operation="oc336_background", origin=origin)

    created = result["created"]
    assert len(created) == 1
    assert created[0]["status"] == tc.STATUS_STALE
    assert created[0]["adoptable"] is False

    reloaded = core.load_job_state(job_id)
    protected = tc.by_id(reloaded, created[0]["candidate_id"])
    assert protected["status"] == tc.STATUS_STALE
    assert protected["conflict"] == "pending_candidate_protected"
    assert protected["note"] == "已有在审候选受保护，后台结果不覆盖"
    assert tc.by_id(reloaded, "cand-old") == before_old
    assert tc.by_id(reloaded, "cand-old")["status"] == tc.STATUS_PENDING
    assert [record["candidate_id"] for record in tc.pending_records(reloaded)] \
        == ["cand-old"]
    assert reloaded["pairs"] == before_pairs


@pytest.mark.parametrize("origin", EXPLICIT_ORIGINS)
def test_explicit_submission_supersedes_only_the_same_segment_pending(
        job_env, origin):
    job_id = f"oc336-explicit-{origin}"
    pairs = _pairs()
    old = _record("cand-old", 0, pairs[0], "旧显式候选。", tc.ORIGIN_TARGETED)
    other = _record("cand-other", 1, pairs[1], "另一段候选。",
                    tc.ORIGIN_TERM)
    state = _make_job(job_id, records=[old, other])
    before_other = copy.deepcopy(tc.by_id(state, "cand-other"))

    result = operations.submit_candidates(
        job_id, [_draft(0, state["pairs"][0], "新的显式候选。", origin)],
        operation="oc336_explicit", origin=origin)

    new_id = result["created"][0]["candidate_id"]
    reloaded = core.load_job_state(job_id)
    superseded = tc.by_id(reloaded, "cand-old")
    assert superseded["status"] == tc.STATUS_STALE
    assert superseded["note"] == "同一段新生成了候选，旧候选不再可采用"
    assert tc.by_id(reloaded, new_id)["status"] == tc.STATUS_PENDING
    # A pending candidate on another segment is unrelated and stays as-is.
    assert tc.by_id(reloaded, "cand-other") == before_other
    assert tc.by_id(reloaded, "cand-other")["status"] == tc.STATUS_PENDING


def test_unrelated_pending_from_other_source_and_segment_are_untouched(
        job_env):
    job_id = "oc336-unrelated"
    pairs = _pairs()
    same_segment_other_source = _record(
        "cand-term", 0, pairs[0], "术语修订候选。", tc.ORIGIN_TERM)
    other_segment = _record(
        "cand-review", 1, pairs[1], "另一段审校候选。", tc.ORIGIN_REVIEW)
    state = _make_job(job_id, records=[same_segment_other_source, other_segment])
    before_term = copy.deepcopy(tc.by_id(state, "cand-term"))
    before_review = copy.deepcopy(tc.by_id(state, "cand-review"))

    operations.submit_candidates(
        job_id,
        [_draft(0, state["pairs"][0], "后台结果。", tc.ORIGIN_REVIEW)],
        operation="oc336_unrelated", origin=tc.ORIGIN_REVIEW)

    reloaded = core.load_job_state(job_id)
    assert tc.by_id(reloaded, "cand-term") == before_term
    assert tc.by_id(reloaded, "cand-review") == before_review
    assert sorted(tc.by_id(reloaded, cid)["status"]
                  for cid in ("cand-term", "cand-review")) == [
        tc.STATUS_PENDING, tc.STATUS_PENDING]


def test_human_confirmed_entry_and_adopted_record_are_not_modified(job_env):
    job_id = "oc336-human-confirmed"
    pairs = _pairs()
    pairs[0].update({
        "target": "人工确认过的译文。",
        "target_provenance": "human_confirmed",
        "human_confirmed": True,
        "confirmed": True,
        "reviewed": True,
        "review_status": "reviewed_clean",
    })
    adopted = _record("cand-adopted", 0, pairs[0], "人工确认译文。",
                      tc.ORIGIN_TARGETED)
    adopted.update({
        "status": tc.STATUS_ADOPTED,
        "resolved_at": "2026-12-01T00:00:00+00:00",
        "resolved_by": "chief_editor",
        "note": "人工确认",
    })
    pending_other = _record("cand-other", 1, pairs[1], "待处理。",
                            tc.ORIGIN_REVIEW)
    state = _make_job(job_id, pairs=pairs,
                      records=[adopted, pending_other])
    before_pair = copy.deepcopy(state["pairs"][0])
    before_adopted = copy.deepcopy(tc.by_id(state, "cand-adopted"))
    before_other = copy.deepcopy(tc.by_id(state, "cand-other"))

    operations.submit_candidates(
        job_id,
        [_draft(0, state["pairs"][0], "后台结果。", tc.ORIGIN_RETROSPECTIVE)],
        operation="oc336_human_confirmed",
        origin=tc.ORIGIN_RETROSPECTIVE)

    reloaded = core.load_job_state(job_id)
    assert reloaded["pairs"][0] == before_pair
    assert tc.by_id(reloaded, "cand-adopted") == before_adopted
    assert tc.by_id(reloaded, "cand-adopted")["status"] == tc.STATUS_ADOPTED
    assert tc.by_id(reloaded, "cand-other") == before_other


def test_stale_incoming_candidate_does_not_supersede_valid_pending(job_env):
    job_id = "oc336-stale-incoming"
    pairs = _pairs()
    old = _record("cand-old", 0, pairs[0], "当前待审候选。",
                  tc.ORIGIN_TARGETED)
    state = _make_job(job_id, records=[old])
    before_old = copy.deepcopy(tc.by_id(state, "cand-old"))
    stale_baseline = dict(tc.pair_signature(state["pairs"][0]))
    stale_baseline["target"] = "已经过时的基线译文。"

    # User explicitly submits, but its baseline no longer matches the segment:
    # it becomes stale itself and must not close the valid pending candidate.
    result = operations.submit_candidates(
        job_id,
        [_draft(0, state["pairs"][0], "过期的新候选。", tc.ORIGIN_TERM,
                baseline=stale_baseline)],
        operation="oc336_stale_incoming", origin=tc.ORIGIN_TERM)

    reloaded = core.load_job_state(job_id)
    stale = tc.by_id(reloaded, result["created"][0]["candidate_id"])
    assert stale["status"] == tc.STATUS_STALE
    assert stale["conflict"] == tc.CONFLICT_TARGET_CHANGED
    assert tc.by_id(reloaded, "cand-old") == before_old
    assert tc.by_id(reloaded, "cand-old")["status"] == tc.STATUS_PENDING


def test_protected_persistence_bytes_match_existing_record_format(
        job_env, monkeypatch):
    job_id = "oc336-bytes"
    pairs = _pairs()
    old = _record("cand-old", 0, pairs[0], "人工待审稿。", tc.ORIGIN_TARGETED)
    state = _make_job(job_id, records=[old])
    monkeypatch.setattr(tc, "now_iso",
                        lambda: "2026-12-21T00:00:00+00:00")

    draft = _draft(0, state["pairs"][0], "后台结果。", tc.ORIGIN_REVIEW)
    engine_state = copy.deepcopy(state)
    created, rejected = engine_candidates._stage_drafts_in_state(
        engine_state, job_id, [draft])
    assert rejected == [] and len(created) == 1

    legacy_state = copy.deepcopy(state)
    core.assign_missing_segment_uids(legacy_state, job_id=job_id)
    pair = legacy_state["pairs"][0]
    legacy_record = tc.make_record(
        candidate_id=tc.next_candidate_id(legacy_state, job_id),
        segment_uid=pair["segment_uid"],
        segment_index=0,
        pair=pair,
        baseline=tc.pair_signature(pair),
        candidate_target=draft["candidate_target"],
        origin=draft["origin"],
        instruction="",
        author="",
        provider="",
        model="",
        candidate_source="",
        rationale="",
        base_hash="",
        change_hash="",
        usage=None,
        finding_ids=draft["finding_ids"],
        truth_version=int((legacy_state.get("translation_truth") or {}).get(
            "version") or 0),
        checks=None,
    )
    tc.add_record(legacy_state, legacy_record)

    # Persist both working copies with the real snapshot writer in separate
    # directories using the same job id and frozen clock: the serialized bytes
    # of the protected candidate and state must be identical.
    out_engine = job_env / "engine"
    out_legacy = job_env / "legacy"
    repo.save_job_state_atomic(job_id, engine_state, output_dir=out_engine)
    repo.save_job_state_atomic(job_id, legacy_state, output_dir=out_legacy)
    raw_engine = (out_engine / job_id / "state.json").read_bytes()
    raw_legacy = (out_legacy / job_id / "state.json").read_bytes()
    assert raw_engine == raw_legacy
    assert raw_engine == repo.encode_state_bytes(
        json.loads(raw_engine.decode("utf-8")))
    assert b"\n" not in raw_engine and b"\r" not in raw_engine

    # Every record keeps the exact existing field set (plus the already
    # existing conditional ``conflict`` key on rejected candidates).
    encoded = json.loads(raw_engine.decode("utf-8"))
    expected_keys = set(legacy_record)
    expected_keys.add("conflict")
    for record in encoded["translation_candidates"]:
        assert set(record) <= expected_keys
    assert encoded["translation_candidates"][0] == old
