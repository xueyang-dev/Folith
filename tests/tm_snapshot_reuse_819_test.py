"""#819: reuse a project TM snapshot + candidate index across segment switches.

The workbench used to call ``core.load_tm(project)`` and build a fresh
``TmCandidateIndex`` on every selected segment, which repeats an O(n) disk read
and an O(n) index build for a 50k-entry project.  These tests pin the cache's
contract:

* same project/language/revision → one load, one index build;
* project, language and file revision changes → a fresh snapshot;
* TM re-save/delete/withdrawal (mtime+size+inode changes) → the next query sees
  the new file;
* candidate order, scores, truncation/empty state and context flags are
  byte-for-byte what ``tm_candidates`` returns directly;
* concurrent queries share one build and never observe a half-updated index.
"""
from __future__ import annotations

import concurrent.futures
import gc
import threading
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import core  # noqa: E402
from folith.engine import tm_snapshot, tm_store  # noqa: E402
from folith.translation_memory import tm_record, tm_scope_key  # noqa: E402

LANG = "简体中文"


@pytest.fixture(autouse=True)
def _temp_output(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    yield


def _write_tm(project: str, entries: list[tuple[str, str]], *, lang: str = LANG) -> None:
    tm = {tm_scope_key(lang, source): tm_record(target, lang)
          for source, target in entries}
    core.save_tm(tm, project)


def _direct(project: str, source: str, *, lang: str = LANG,
            previous: str | None = None, following: str | None = None,
            limit: int = 5):
    return tm_store.tm_candidates(
        core.load_tm(project), source, lang, previous_source=previous,
        next_source=following, limit=limit)


def _count_builds(monkeypatch):
    counts = {"loads": 0, "builds": 0}
    original_load = core.load_tm
    original_build = tm_store.tm_candidate_index

    def load(project_id=None):
        counts["loads"] += 1
        return original_load(project_id)

    def build(tm, target_lang=None):
        counts["builds"] += 1
        return original_build(tm, target_lang)

    monkeypatch.setattr(core, "load_tm", load)
    monkeypatch.setattr(tm_store, "tm_candidate_index", build)
    return counts


def test_same_project_and_language_reuse_one_snapshot(monkeypatch):
    project = "reuse-project"
    _write_tm(project, [("Alpha sentence one.", "甲一。"),
                        ("Beta sentence two.", "乙二。"),
                        ("Gamma sentence three.", "丙三。")])
    counts = _count_builds(monkeypatch)
    cache = tm_snapshot.TmSnapshotCache()

    first = cache.candidates(project, LANG, "Alpha sentence one.")
    second = cache.candidates(project, LANG, "Beta sentence two.")
    third = cache.candidates(project, LANG, "Gamma sentence three.")

    assert first[0]["target"] == "甲一。"
    assert second[0]["target"] == "乙二。"
    assert third[0]["target"] == "丙三。"
    assert counts == {"loads": 1, "builds": 1}
    stats = cache.stats()
    assert stats["loads"] == 1 and stats["index_builds"] == 1
    assert stats["hits"] == 2 and stats["misses"] == 1
    assert stats["entries"] == 1 and stats["bytes"] > 0


def test_project_and_language_are_separate_snapshots(monkeypatch):
    _write_tm("project-a", [("Only in A.", "甲。")])
    _write_tm("project-b", [("Only in B.", "乙。")])
    _write_tm("project-fr", [("Only in French.", "FR.")], lang="French")
    counts = _count_builds(monkeypatch)
    cache = tm_snapshot.TmSnapshotCache(max_entries=3)

    assert cache.candidates("project-a", LANG, "Only in A.")[0]["target"] == "甲。"
    assert cache.candidates("project-b", LANG, "Only in B.")[0]["target"] == "乙。"
    assert cache.candidates("project-fr", "French", "Only in French.")[0]["target"] == "FR."
    assert counts["loads"] == 3 and counts["builds"] == 3

    # A repeat of each key is a hit, not another build.
    cache.candidates("project-a", LANG, "Only in A.")
    cache.candidates("project-b", LANG, "Only in B.")
    cache.candidates("project-fr", "French", "Only in French.")
    assert counts["loads"] == 3 and counts["builds"] == 3


def test_external_tm_update_is_seen_by_the_next_query(monkeypatch):
    project = "update-project"
    _write_tm(project, [("Old source.", "旧译。")])
    counts = _count_builds(monkeypatch)
    cache = tm_snapshot.TmSnapshotCache()
    assert cache.candidates(project, LANG, "New source.") == []

    _write_tm(project, [("Old source.", "旧译。"), ("New source.", "新译。")])
    found = cache.candidates(project, LANG, "New source.")
    assert found and found[0]["target"] == "新译。"
    assert counts["loads"] == 2 and counts["builds"] == 2


def test_tm_delete_and_withdrawal_change_the_snapshot(monkeypatch):
    project = "delete-project"
    _write_tm(project, [("Withdraw me.", "保留。")])
    cache = tm_snapshot.TmSnapshotCache()
    assert cache.candidates(project, LANG, "Withdraw me.")[0]["target"] == "保留。"

    # A review withdrawal is a re-save with reviewed=False; load_tm keeps the
    # record but the candidate index must stop offering it.
    key = tm_scope_key(LANG, "Withdraw me.")
    core.save_tm({key: {"target": "保留。", "reviewed": False,
                        "target_lang": LANG,
                        "withdrawn_reason": "术语版本变化"}}, project)
    assert cache.candidates(project, LANG, "Withdraw me.") == []

    # Deleting the TM file itself also invalidates the cached snapshot.
    _write_tm(project, [("Withdraw me.", "保留。")])
    assert cache.candidates(project, LANG, "Withdraw me.")
    core.save_tm({}, project)
    assert cache.candidates(project, LANG, "Withdraw me.") == []


def test_cached_candidates_match_the_direct_path(monkeypatch):
    project = "parity-project"
    _write_tm(project, [
        ("The monitoring station documented the sediment budget.", "监测站记录了泥沙预算。"),
        ("The monitoring station documented the sediment budget (2024).", "监测站记录了 2024 年泥沙预算。"),
        ("A completely different paragraph.", "完全不同的段落。"),
        ("No newline\nformatting.", "无换行格式。"),
    ])
    cache = tm_snapshot.TmSnapshotCache()
    previous, following = "Previous paragraph.", "Following paragraph."

    for source in (
        "The monitoring station documented the sediment budget.",
        "The monitoring station documented the sediment budget (2025).",
        "No newline formatting.",
        "No such paragraph at all.",
    ):
        for limit in (None, 0, 2, 5):
            assert cache.candidates(project, LANG, source,
                                    previous_source=previous,
                                    next_source=following, limit=limit) == \
                _direct(project, source, previous=previous,
                        following=following, limit=limit)


def test_zero_budget_scan_state_survives_the_cache(monkeypatch):
    project = "truncated-project"
    _write_tm(project, [("The station record mentions the budget.", "记录提到预算。"),
                        ("The station record omits the budget.", "记录省略预算。")])
    cache = tm_snapshot.TmSnapshotCache()
    monkeypatch.setenv("FOLITH_TM_FUZZY_MAX_EVALS", "0")
    try:
        cached = cache.candidates(project, LANG, "The station record covers the budget.",
                                  limit=5)
        direct = _direct(project, "The station record covers the budget.", limit=5)
    finally:
        monkeypatch.delenv("FOLITH_TM_FUZZY_MAX_EVALS", raising=False)
    assert cached == direct
    assert cached.scan_truncated == direct.scan_truncated
    assert cached.reason == direct.reason
    assert cached.evaluated == direct.evaluated


def test_concurrent_queries_share_one_build(monkeypatch):
    project = "concurrent-project"
    _write_tm(project, [(f"Source paragraph {index}.", f"译文 {index}。")
                        for index in range(50)])
    counts = _count_builds(monkeypatch)
    cache = tm_snapshot.TmSnapshotCache()
    barrier = threading.Barrier(8)

    def query(index: int):
        barrier.wait(timeout=5)
        return cache.candidates(project, LANG, f"Source paragraph {index % 50}.")

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(query, range(8)))
    assert all(result and result[0]["target"].startswith("译文") for result in results)
    assert counts == {"loads": 1, "builds": 1}


def test_race_during_first_build_rebuilds_and_caches_the_stable_snapshot(monkeypatch):
    """B1a: a write after the first load must not cache its old index."""
    project = "race-project"
    _write_tm(project, [("Old source.", "旧译。")])
    cache = tm_snapshot.TmSnapshotCache()
    original_build = tm_snapshot.TmSnapshotCache._build
    builds = {"count": 0}

    def build(self, project_id, target_lang, *, tm=None):
        builds["count"] += 1
        index = original_build(self, project_id, target_lang, tm=tm)
        if builds["count"] == 1:
            # External write after the load+build, before the post-read stat.
            _write_tm(project, [("Old source.", "旧译。"),
                                ("New source.", "新译。")])
        return index

    monkeypatch.setattr(tm_snapshot.TmSnapshotCache, "_build", build)
    found = cache.candidates(project, LANG, "New source.")
    assert builds["count"] == 2
    assert found and found[0]["target"] == "新译。"
    assert cache.stats()["loads"] == 2
    assert cache.stats()["entries"] == 1
    # The stable snapshot is the new file; a repeat is a hit, not a rebuild.
    assert cache.candidates(project, LANG, "New source.")[0]["target"] == "新译。"
    assert builds["count"] == 2


def test_a_file_changing_on_every_build_is_never_cached(monkeypatch):
    project = "constantly-changing-project"
    _write_tm(project, [("Source 0.", "译文 0。")])
    cache = tm_snapshot.TmSnapshotCache(max_attempts=3)
    original_build = tm_snapshot.TmSnapshotCache._build
    builds = {"count": 0}

    def build(self, project_id, target_lang, *, tm=None):
        builds["count"] += 1
        index = original_build(self, project_id, target_lang, tm=tm)
        _write_tm(project, [(f"Source {builds['count']}.", f"译文 {builds['count']}。")])
        return index

    monkeypatch.setattr(tm_snapshot.TmSnapshotCache, "_build", build)
    # The unstable build holds Source 0, but the direct fallback must query the
    # current file (Source 3) instead of returning that stale index.
    found = cache.candidates(project, LANG, "Source 0.")
    assert found and all(item["source"] != "Source 0." for item in found)
    assert any(item["source"].startswith("Source 3.") for item in found)
    assert builds["count"] == 3
    assert cache.stats()["unstable"] == 1
    assert cache.stats()["entries"] == 0
    # No cached entry: the next query builds again instead of reusing a stale one.
    cache.candidates(project, LANG, "Source 0.")
    assert builds["count"] == 6


def test_real_unlink_invalidates_the_snapshot(monkeypatch):
    project = "unlink-project"
    _write_tm(project, [("Unlink me.", "删除我。")])
    counts = _count_builds(monkeypatch)
    cache = tm_snapshot.TmSnapshotCache()
    assert cache.candidates(project, LANG, "Unlink me.")[0]["target"] == "删除我。"

    tm_store.tm_path(project).unlink()
    assert cache.candidates(project, LANG, "Unlink me.") == []
    assert counts["loads"] == 2

    _write_tm(project, [("Unlink me.", "重新出现。")])
    assert cache.candidates(project, LANG, "Unlink me.")[0]["target"] == "重新出现。"
    assert counts["loads"] == 3


def test_undo_after_a_terminology_replacement_rebuilds_the_snapshot(monkeypatch):
    """B1c: apply withdraws TM, undo re-saves it; both must invalidate the cache."""
    job_id = "snapshot-undo-job"
    source, old_target = "草の墓標", "旧墓碑在这里"
    state = core.new_job_state("book.docx")
    state.update(
        p2_done=True, target_lang=LANG,
        glossary=core.normalize_glossary([{
            "source": source, "preferred": "草之墓碑",
            "target": "草之墓碑", "status": "locked"}]),
        pairs=[{"source": source, "target": old_target, "reviewed": True}],
        paras=[source])
    core.save_job_state(job_id, state)
    project = core.tm_project_id(state)
    tm = core.load_tm(project)
    core.tm_put(tm, source, old_target, LANG)
    core.save_tm(tm, project)

    cache = tm_snapshot.TmSnapshotCache()
    assert cache.candidates(project, LANG, source)
    loads = cache.stats()["loads"]

    preview = core.preview_terminology_replacement(
        state, state["glossary"][0]["id"], "旧墓碑")
    core.apply_terminology_replacement(job_id, preview)
    assert cache.candidates(project, LANG, source) == []
    assert cache.stats()["loads"] == loads + 1

    core.undo_terminology_replacement(job_id)
    assert cache.candidates(project, LANG, source) == []
    assert cache.stats()["loads"] == loads + 2

    # Re-instating the reviewed record (the manual re-review after undo) is a
    # new file revision; the next query must see it.
    tm = core.load_tm(project)
    core.tm_put(tm, source, old_target, LANG)
    core.save_tm(tm, project)
    assert cache.candidates(project, LANG, source)[0]["target"] == old_target
    assert cache.stats()["loads"] == loads + 3


def _short_50k_tm():
    return {tm_scope_key(LANG, f"Source paragraph {i}."):
            tm_record(f"t{i}", LANG) for i in range(50_000)}


def test_shared_cache_retains_short_50k_within_the_budget():
    """B3 r3: measure the bytes the shared cache actually retains, not index-only."""
    import tracemalloc

    project = "short-50k-project"
    _write_tm(project, [])  # ensure the project directory exists
    core.save_tm(_short_50k_tm(), project)
    tm_snapshot.reset_shared_cache()
    cache = tm_snapshot.shared_cache()
    tracemalloc.start()
    try:
        cache.candidates(project, LANG, "Source paragraph 0.")
        gc.collect()
        actual, _peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    stats = cache.stats()
    assert stats["entries"] == 1
    assert actual <= tm_snapshot.DEFAULT_MAX_INDEX_BYTES, actual
    assert stats["bytes"] >= actual, (stats["bytes"], actual)


def test_prose_50k_fits_the_default_cache_and_avoids_rebuilds():
    """Measure the actual loaded snapshot including its candidate metadata."""
    import tracemalloc
    import tm_fuzzy_performance_test as perf

    project = "prose-50k"
    core.save_tm(perf._build_tm(50_000, perf._prose_sentence), project)
    cache = tm_snapshot.TmSnapshotCache()
    tracemalloc.start()
    try:
        index = cache.snapshot(project, LANG)
        gc.collect()
        actual, _peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert len(index) == 50_000
    assert actual <= cache.stats()["bytes"] <= 64 * 1024 * 1024
    for pos in (0, 999, 49_999):
        assert cache.candidates(project, LANG, index.sources[pos], limit=1)[0]["score"] == 100
    assert cache.stats()["hits"] == 3
    assert cache.stats()["loads"] == cache.stats()["index_builds"] == 1


def test_compact_index_preserves_original_keys_and_normalization_collisions():
    from folith.translation_memory import TM_SCOPE_SEP, tm_context_fingerprint

    # An unscoped key with a declared language and an empty prefix are distinct.
    keys = ["Alpha beta", TM_SCOPE_SEP + "Alpha  beta",
            tm_scope_key(LANG, "Ａlpha beta"), tm_scope_key(LANG, "Alpha beta")]
    tm = {key: tm_record(str(i), LANG, source="tmx_import",
                         ctx_prev=tm_context_fingerprint("before"))
          for i, key in enumerate(keys)}
    index = tm_store.tm_candidate_index(tm, LANG)
    items = tm_store.tm_candidates({}, "Alpha beta", LANG, index=index,
                                   previous_source="other", fuzzy=False)
    assert [item["key"] for item in items] == [keys[0], keys[3], keys[1], keys[2]]
    assert [item["kind"] for item in items] == ["exact", "exact", "normalized", "normalized"]
    assert all(item["context_conflict"] and item["provenance"] == "tmx_import"
               and item["target"] == tm[item["key"]]["target"] for item in items)


def test_oversize_index_is_not_cached():
    project = "oversize-project"
    _write_tm(project, [("Oversize source.", "超大。")])
    cache = tm_snapshot.TmSnapshotCache(max_bytes=1)
    assert cache.candidates(project, LANG, "Oversize source.")
    assert cache.stats()["oversize"] == 1
    assert cache.stats()["entries"] == 0
    # Direct path still answers, but it is not reused.
    assert cache.candidates(project, LANG, "Oversize source.")
    assert cache.stats()["loads"] == 2


def test_hit_path_rechecks_the_signature_before_returning_an_entry(monkeypatch):
    """B1a r2: a write after the signature read but before the locked hit."""
    project = "hit-race-project"
    _write_tm(project, [("Old source.", "旧译。")])
    cache = tm_snapshot.TmSnapshotCache()
    assert cache.candidates(project, LANG, "Old source.")[0]["target"] == "旧译。"
    cache.reset_stats()

    original_signature = tm_snapshot._signature
    calls = {"count": 0}

    def racing_signature(path):
        value = original_signature(path)
        calls["count"] += 1
        if calls["count"] == 1:
            # The caller's first stat succeeded on S1; write S2 before it can
            # return the S1 entry from the lock.
            _write_tm(project, [("Old source.", "旧译。"),
                                ("New source.", "新译。")])
        return value

    monkeypatch.setattr(tm_snapshot, "_signature", racing_signature)
    found = cache.candidates(project, LANG, "New source.")
    assert found and found[0]["target"] == "新译。"
    assert cache.stats()["hits"] == 0
    assert cache.stats()["misses"] >= 1


def test_public_snapshot_getter_uses_the_process_cache():
    project = "public-snapshot-project"
    _write_tm(project, [("Public source.", "公开。")])
    tm_snapshot.reset_shared_cache()
    first = tm_snapshot.snapshot_for(project, LANG)
    second = tm_snapshot.snapshot_for(project, LANG)
    assert first is second
    assert len(first) == 1
    assert tm_snapshot.shared_cache().stats()["loads"] == 1
