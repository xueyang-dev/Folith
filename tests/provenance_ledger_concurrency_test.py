"""#656 / CX-57 · ``ProvenanceLedger`` and the findings index under concurrency.

The blocker CX-57 found in PR #683 was not the ledger's *equivalence* -- that is
pinned by ``tests/provenance_ledger_equivalence_test.py`` -- but its sharing: the
ledger is created once per stage and ``select()`` runs in a
``ThreadPoolExecutor`` worker, so two workers could interleave ``_extend`` /
``_rebuild`` and a batch would be handed a previous-target window from a
different place in the document (measured: a 1,500-segment lag on a 5,000-segment
resume with ``translation_concurrency=4``, plus out-of-range and duplicate
segment ids).

Two independent regressions:

* :func:`test_concurrent_select_matches_the_reference` drives the ledger from
  many threads with interleaved offsets -- the shape #686's section concurrency
  produces -- and compares every answer with ``select_target_context``.
* :func:`test_pipeline_review_context_is_identical_under_concurrency` runs the
  real pipeline with four workers and four batches in flight, and compares each
  batch's ``previous_target_context`` with the single-threaded reference.

Both shrink the interpreter switch interval so an unsynchronised implementation
loses the race within the first few hundred calls instead of "once in a while".
"""
from __future__ import annotations

import json
import random
import re
import sys
import threading
from pathlib import Path

import pytest

import core
from folith.batch_alignment import numbered_prompt  # noqa: E402
from folith import context as _context
from folith import persistence_profiler
from folith.engine import commit_index as _commit_index
from folith.storage import job_repository as repo
from folith.storage import state_journal as journal

TARGET_LANG = "简体中文"
REVIEW_LEVELS = {"human_accepted", "reviewed", "tm_approved"}


@pytest.fixture(autouse=True)
def _fast_thread_switching():
    """Force frequent thread switches so a race is not a once-a-minute event."""
    previous = sys.getswitchinterval()
    sys.setswitchinterval(1e-4)
    try:
        yield
    finally:
        sys.setswitchinterval(previous)


@pytest.fixture
def temp_job_env(tmp_path: Path, monkeypatch):
    old_out = core.OUTPUT_DIR
    core.OUTPUT_DIR = tmp_path
    repo.invalidate_cache()
    journal.reset_dir_cache()
    persistence_profiler.disable()
    persistence_profiler.reset()
    core.reset_tm_dir_cache()
    monkeypatch.setenv("FOLIOTHREAD_STATE_SNAPSHOT_INTERVAL_S", "3600")
    monkeypatch.delenv("FOLIOTHREAD_STATE_SNAPSHOT_EVERY", raising=False)
    monkeypatch.delenv("FOLITH_STATE_JOURNAL", raising=False)
    monkeypatch.delenv("FOLIOTHREAD_STATE_JOURNAL", raising=False)
    try:
        yield tmp_path
    finally:
        core.OUTPUT_DIR = old_out
        repo.invalidate_cache()
        journal.reset_dir_cache()
        persistence_profiler.disable()
        persistence_profiler.reset()
        core.reset_tm_dir_cache()


# --------------------------------------------------------------------------- #
# 1. the ledger itself, hammered from many threads
# --------------------------------------------------------------------------- #
def _pair(index: int, rng: random.Random) -> dict:
    shape = rng.randrange(0, 6)
    pair = {"source": f"source-{index}", "target": f"target-{index}"}
    if shape == 1:
        pair["reviewed"] = True
    elif shape == 2:
        pair["reviewed"] = True
        pair["from_tm"] = True
    elif shape == 3:
        pair["human_accepted"] = True
    elif shape == 4:
        pair["target_provenance"] = "reviewed"
    elif shape == 5:
        pair["accepted_target"] = f"accepted-{index}"
    return pair


def test_concurrent_select_matches_the_reference():
    rng = random.Random(20261201)
    pairs = [_pair(index, rng) for index in range(200)]
    ledger = _context.ProvenanceLedger(pairs)

    offsets = list(range(1, len(pairs) + 1))
    results = {}
    errors = []
    threads_seen: set = set()
    lock = threading.Lock()

    def worker(worker_index: int):
        local = random.Random(worker_index)
        order = offsets[:]
        local.shuffle(order)
        for before in order:
            try:
                got = ledger.select(before, 2)
            except BaseException as exc:  # noqa: BLE001 - reported, then asserted
                with lock:
                    errors.append(("raised", before, repr(exc)))
                continue
            expected = _context.select_target_context(pairs, before, limit=2)
            with lock:
                threads_seen.add(threading.get_ident())
                if got != expected:
                    errors.append(("mismatch", before, got, expected))
                indexes = [item["segment_index"] for item in got or []]
                if any(index < 0 or index >= before for index in indexes):
                    errors.append(("out_of_bounds_index", before, indexes))
                if len(set(indexes)) != len(indexes):
                    errors.append(("duplicate_indexes", before, indexes))
                previous = results.get(before)
                if previous is not None and previous != got:
                    errors.append(("unstable_between_calls", before, got, previous))
                results[before] = got

    threads = [threading.Thread(target=worker, args=(index,), name=f"ledger-{index}")
               for index in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(threads_seen) > 1, "the test never ran on two threads"
    assert not errors, errors[:5]
    assert len(results) == len(offsets)


def test_concurrent_select_while_pairs_are_appended():
    """The real shape: the commit thread grows the list while workers read."""
    rng = random.Random(7)
    pairs = [_pair(index, rng) for index in range(120)]
    ledger = _context.ProvenanceLedger(pairs)
    errors = []
    lock = threading.Lock()
    total = 400

    def reader():
        local = random.Random(threading.get_ident())
        for _ in range(300):
            with lock:
                available = len(pairs)
            before = local.randrange(1, available + 1)
            got = ledger.select(before, 2)
            expected = _context.select_target_context(pairs, before, limit=2)
            if got != expected:
                with lock:
                    errors.append((before, got, expected))

    def writer():
        local = random.Random(99)
        while True:
            with lock:
                if len(pairs) >= total:
                    return
                pairs.append(_pair(len(pairs), local))

    threads = [threading.Thread(target=reader) for _ in range(4)]
    writer_thread = threading.Thread(target=writer)
    for thread in threads:
        thread.start()
    writer_thread.start()
    writer_thread.join()
    for thread in threads:
        thread.join()
    assert not errors, errors[:3]


def test_findings_index_lookup_survives_concurrent_appends():
    """The other shared index: ``by_segment`` must not read a half-synced index."""
    findings = [{"segment_id": index % 40, "segment_index": index % 40,
                 "n": index} for index in range(200)]
    index = _commit_index.FindingsBySegment(findings, mode=_commit_index.KEY_MODE_ANY)
    errors = []
    lock = threading.Lock()
    stop = threading.Event()

    def reader():
        while not stop.is_set():
            for segment in range(40):
                with lock:
                    snapshot = len(findings)
                got = index.by_segment(segment)
                # Two sound invariants under a concurrent append:
                #   1. everything that already existed when the call started is
                #      in the answer (a half-synced index would drop one);
                #   2. the answer is an in-order prefix of the final matching
                #      list (no reordering, no duplicates, no future entries).
                settled = [finding for finding in findings[:snapshot]
                           if finding.get("segment_index") == segment
                           or finding.get("segment_id") == segment]
                expected = [finding for finding in list(findings)
                            if finding.get("segment_index") == segment
                            or finding.get("segment_id") == segment]
                if got[:len(settled)] != settled or got != expected[:len(got)]:
                    with lock:
                        errors.append((segment, len(got), len(settled),
                                       len(expected)))

    def writer():
        for extra in range(200, 1200):
            findings.append({"segment_id": extra % 40, "segment_index": extra % 40,
                             "n": extra})

    readers = [threading.Thread(target=reader) for _ in range(3)]
    for thread in readers:
        thread.start()
    writer_thread = threading.Thread(target=writer)
    writer_thread.start()
    writer_thread.join()
    stop.set()
    for thread in readers:
        thread.join()
    assert not errors, errors[:3]


# --------------------------------------------------------------------------- #
# 2. the real pipeline with several batches in flight
# --------------------------------------------------------------------------- #
#: 40 segments / batch 4 = 10 batches, i.e. more waves than the four workers:
#: later batches are prepared while earlier ones are already committed, which is
#: the only shape in which the ledger is extended from more than one thread.
_SENTENCES = (
    "The first paragraph records the northern archive.",
    "Nobody tells the keeper what happened that winter.",
    "The second paragraph asks again about the lost letter.",
    "The archive keeps every letter the keeper ever wrote.",
    "A clerk hands the wrong folder to the reader.",
    "The reading room closes early in the winter months.",
    "Outside the archive, the snow keeps falling.",
    "The river freezes over before the new year arrives.",
    "A lamp burns late in the eastern corridor.",
    "The catalogue lists every box by its shelf mark.",
)
SOURCES = [f"{sentence} Part {index}." for index in range(4) for sentence in _SENTENCES]


def _fake_llm(_provider, _api_key, _model, system_prompt, user_prompt, **_kwargs):
    if "独立的翻译审校专家" in (system_prompt or ""):
        return json.dumps({"findings": [], "evidence_requests": []},
                          ensure_ascii=False)
    translated = []
    for line in numbered_prompt(user_prompt).splitlines():
        stripped = line.strip()
        if not stripped or not stripped[0].isdigit():
            continue
        ordinal, _, body = stripped.partition(".")
        part = re.search(r"Part\s+(\d+)", body)
        suffix = f"（Part {part.group(1)}）" if part else ""
        translated.append(f"第{ordinal}段：这一段记录北方档案馆的藏信{suffix}。")
    return json.dumps(translated, ensure_ascii=False)


def _run(job_id: str, monkeypatch, *, concurrency: int):
    state = core.new_job_state("concurrency.docx")
    state["paras"] = list(SOURCES)
    state["project_id"] = f"proj-{job_id}"
    state["review_mode"] = "always"
    core.save_job_state(job_id, state)
    monkeypatch.setattr(core, "call_llm", _fake_llm)

    captured = []
    capture_lock = threading.Lock()
    original = core._runtime_review_context

    def capturing_runtime(state_arg, offset, batch_len, glossary_text,
                          style_rules, target_lang, provenance=None):
        # ``_runtime_review_context`` now runs in the batch-preparation worker
        # threads, while the commit loop appends to ``state["pairs"]`` and the
        # executor prepares later batches ahead of earlier commits.  So the
        # committed prefix a call may legitimately answer for is any prefix
        # between the length at entry and the length at exit -- the windowed
        # executor deliberately prepares a batch before all its predecessors
        # are committed (see the serial-vs-parallel note at the bottom of this
        # file).  Recording both lengths keeps the comparison exact: the answer
        # must byte-equal the single-threaded reference for *some* committed
        # prefix in that interval, never a looser shape.
        entry_pairs = list(state_arg.get("pairs") or [])
        result = original(state_arg, offset, batch_len, glossary_text,
                          style_rules, target_lang, provenance=provenance)
        exit_pairs = list(state_arg.get("pairs") or [])
        got = result.get("previous_target_context")
        low = min(int(offset or 0), len(entry_pairs))
        high = min(int(offset or 0), len(exit_pairs))
        candidates = [
            [
                dict(item) for item in _context.select_target_context(
                    exit_pairs[:prefix], offset, limit=2)
                if item.get("level") in REVIEW_LEVELS]
            for prefix in range(low, high + 1)
        ]
        with capture_lock:
            captured.append((offset, threading.get_ident(), got, candidates))
        return result

    monkeypatch.setattr(core, "_runtime_review_context", capturing_runtime)
    core.reset_tm_dir_cache()
    core.translate_stage(
        state, job_id, glossary=[], provider="DeepSeek", api_key="k", model="m",
        target_lang=TARGET_LANG, style_rules="", enable_review=True, use_tm=False,
        batch_size=4, translation_concurrency=concurrency)
    loaded = core.load_job_state(job_id) or state
    return captured, loaded


def test_pipeline_review_context_is_identical_under_concurrency(
        temp_job_env: Path, monkeypatch):
    captured, _state = _run("conc-4", monkeypatch, concurrency=4)
    assert captured, "the pipeline recorded no review context"
    threads = {item[1] for item in captured}
    assert len(threads) > 1, "the run never used more than one worker thread"
    mismatches = [(offset, got, candidates)
                  for offset, _thread, got, candidates in captured
                  if not any(got == candidate for candidate in candidates)]
    assert not mismatches, mismatches[:3]
    # Not vacuous: once a few batches have committed, the reviewer must actually
    # be handed a non-empty previous-target window, and the ledger -- not the
    # fallback path -- must be the one that produced it.
    populated = [offset for offset, _thread, got, _candidates in captured if got]
    assert populated, [offset for offset, *_rest in captured]
    assert min(populated) >= 4


def test_concurrent_run_keeps_the_same_final_document(
        temp_job_env: Path, monkeypatch):
    """Four workers must not change the committed document or the findings.

    The *timing* of a batch's previous-target window legitimately differs from a
    serial run (a parallel batch is prepared earlier, so fewer of its
    predecessors are committed); what must not differ is the committed truth.
    The per-call correctness of those windows is the assertion above.
    """
    _serial_contexts, serial_state = _run("conc-serial", monkeypatch,
                                          concurrency=1)
    _parallel_contexts, parallel_state = _run("conc-parallel", monkeypatch,
                                              concurrency=4)
    assert len(serial_state["pairs"]) == len(SOURCES)
    assert len(parallel_state["pairs"]) == len(SOURCES)
    for left, right in zip(serial_state["pairs"], parallel_state["pairs"]):
        assert left.get("source") == right.get("source")
        assert left.get("target") == right.get("target")
        assert left.get("review_status") == right.get("review_status")
        assert left.get("target_provenance") == right.get("target_provenance")
    assert serial_state.get("findings") == parallel_state.get("findings")


def test_reference_must_track_the_committed_prefix_not_the_later_list():
    """The 0.8.6 CI flake: a commit lands between the call and the reference.

    A windowed-executor worker prepares batch ``offset=24`` while no pairs are
    committed yet, so the correct window is empty.  The commit loop then lands
    batch 0 (segments 2 and 3 reviewed) before the capture computes its
    reference.  Comparing against that longer list would report a product bug
    that does not exist; the answer is the reference for the prefix at call
    time.  Conversely a window that matches *no* committed prefix is still a
    failure -- the candidate set below is narrow and byte-exact.
    """
    pairs = []
    ledger = _context.ProvenanceLedger(pairs)
    assert ledger.select(24, 2) == []
    entry_len = len(pairs)

    pairs.extend([
        {"source": "source-0", "target": "target-0"},
        {"source": "source-1", "target": "target-1"},
        {"source": "source-2", "target": "target-2", "reviewed": True,
         "target_provenance": "reviewed"},
        {"source": "source-3", "target": "target-3", "reviewed": True,
         "target_provenance": "reviewed"},
    ])
    later_reference = [
        dict(item) for item in _context.select_target_context(pairs, 24, limit=2)
        if item.get("level") in REVIEW_LEVELS]
    assert later_reference, "the later list does contain reviewed context"

    low = min(24, entry_len)
    high = min(24, len(pairs))
    candidates = [
        [dict(item) for item in _context.select_target_context(
            pairs[:prefix], 24, limit=2)
         if item.get("level") in REVIEW_LEVELS]
        for prefix in range(low, high + 1)]
    assert candidates[0] == [], "the entry prefix has no committed context yet"
    assert candidates[-1] == later_reference, "the later list is not a valid answer"
    assert [] in candidates, "the empty window is the answer for the entry prefix"
