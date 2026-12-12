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
    assert cache.stats() == {"loads": 1, "index_builds": 1, "hits": 2, "misses": 1}


def test_project_and_language_are_separate_snapshots(monkeypatch):
    _write_tm("project-a", [("Only in A.", "甲。")])
    _write_tm("project-b", [("Only in B.", "乙。")])
    _write_tm("project-fr", [("Only in French.", "FR.")], lang="French")
    counts = _count_builds(monkeypatch)
    cache = tm_snapshot.TmSnapshotCache()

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
