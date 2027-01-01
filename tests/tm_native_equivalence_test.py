"""Differential checks against CPython, independent of final rounded top-K."""

import difflib
import itertools
import random

import pytest

from folith.engine import tm_native, tm_store

native = pytest.importorskip("folith_tm_native")


def verify(query, candidates):
    reference = difflib.SequenceMatcher(None, "", query)
    scorer = native.Scorer(query, reference.b2j)
    for candidate in candidates:
        reference.set_seq1(candidate)
        assert reference.ratio() == scorer.ratio(candidate), (query, candidate)
    return len(candidates)


def test_ratios():
    words = ["".join(chars) for n in range(7) for chars in itertools.product("ab", repeat=n)]
    count = sum(verify(query, words) for query in words)
    rng = random.Random(1211)
    for n in (0, 1, 19, 99, 199, 200, 201, 299, 300, 600):
        for alphabet in ("a", "ab", "a中語😀ßée\u0301 ", "aab" + "中" * 40, "abc" * 3 + "xyz"):
            query = "".join(rng.choices(alphabet, k=n))
            candidates = [query, query[::-1], "", "😀" + query, query[1:] + "a"]
            candidates += ["".join(rng.choices(alphabet, k=n)) for _ in range(10)]
            count += verify(query, candidates)
        # Rare anchors separated by popular runs, including ties at both ends.
        query = "中" * n + "α😀" + "中" * 10 + "β"
        count += verify(query, ["中" * n, "α😀β", query[3:], query[::-1]])
    print(count, "unrounded ratios identical")


def test_bounds_and_ranked_results(monkeypatch):
    words = ["", "abc", "abc  ", "abC", "ＡＢＣ", "é", "e\u0301", "中😀", "a" * 201, "b" * 201]
    for text in words:
        matcher = difflib.SequenceMatcher(None, "", text)
        for cutoff in (0, 0.5, 2 / 3, 0.745, 1):
            assert native.bounds(text, list(enumerate(words)), cutoff) == list(
                tm_store._tm_candidate_bounds(matcher, words, range(len(words)), cutoff)
            )
    words += [f"Repetitive sentence about translation number {i}." for i in range(6050)]
    tm = {
        f"zh␟{s}": dict(target=str(i), reviewed=True, target_lang="zh", ctx_prev="previous")
        for i, s in enumerate(words)
    }
    index = tm_store.tm_candidate_index(tm, "zh")
    for text in words[:10] + words[-2:] + ["Repetitive sentence about translation number 1?"]:

        def run(backend, text=text):
            monkeypatch.setattr(tm_native, "backend", backend)
            items = tm_store.tm_candidates({}, text, "zh", index=index, previous_source="other", limit=5)
            return (list(items), items.reason, items.scan_truncated, items.scanned, items.evaluated, items.window_size)

        assert run(native) == run(None)


def test_cached_long_queries(tmp_path, monkeypatch):
    """Measure the public hot path, including conversion and ranking."""
    import math
    import statistics
    import time

    import core
    import tm_fuzzy_performance_test as fixture
    from folith.engine.tm_snapshot import TmSnapshotCache

    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    tm = fixture._build_tm(50000, fixture._prose_sentence)
    core.save_tm(tm)
    queries = random.Random(1211).sample([core.tm_unscope_key(key)[1] for key in tm], 101)
    del tm
    cache = TmSnapshotCache()
    cache.candidates(None, fixture.TARGET_LANG, queries[0], limit=5)
    measurements = []
    assert tm_native.backend is native
    for _ in range(3):
        times = []
        for text in queries[1:]:
            start = time.perf_counter()
            cache.candidates(None, fixture.TARGET_LANG, text, limit=5)
            times.append(1000 * (time.perf_counter() - start))
        measurements.append(sorted(times)[math.ceil(0.95 * len(times)) - 1])
    assert cache.stats()["index_builds"] == 1
    assert statistics.median(measurements) <= 100, measurements


@pytest.mark.parametrize(("query_suffix", "candidate_suffix"), [("\ud800", "x"), ("x", "\udfff")])
def test_surrogate_falls_back_for_whole_query(monkeypatch, query_suffix, candidate_suffix):
    prefix = "Translation memory example "
    tm = {
        f"zh␟{prefix}{suffix}": dict(target=str(i), reviewed=True, target_lang="zh", ctx_prev="before")
        for i, suffix in enumerate(("a", candidate_suffix, "b"))
    }
    index = tm_store.tm_candidate_index(tm, "zh")

    def run(backend):
        monkeypatch.setattr(tm_native, "backend", backend)
        items = tm_store.tm_candidates({}, prefix + query_suffix, "zh", index=index, previous_source="other", limit=5)
        return (list(items), items.reason, items.scan_truncated, items.scanned, items.evaluated, items.window_size)

    expected = run(None)
    assert len(expected[0]) == 3
    assert run(native) == expected


def test_native_errors_other_than_encoding_propagate(monkeypatch):
    def fail(*args):
        raise ValueError("unexpected scoring error")

    monkeypatch.setattr(native, "bounds", fail)
    with pytest.raises(ValueError, match="unexpected scoring error"):
        tm_store.tm_candidates({"zh␟example": dict(target="例子", reviewed=True)}, "examples", "zh")
