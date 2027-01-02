"""Blind packets must use the translation units recorded by both arms."""
import csv

import pytest

from eval.run_ab import _finalize


def _state(sources):
    return {"pairs": [{"source": s, "target": f"译文 {s}"} for s in sources]}


@pytest.mark.parametrize("other", [["First."], ["Second.", "First."]])
def test_unaligned_arms_keep_metrics_but_do_not_issue_packets(tmp_path, other):
    states = {"A": _state(["First.", "Second."]), "B": _state(other)}
    report = _finalize(tmp_path, states, [], {}, seed=42)
    assert report["runs"]["B"]["workflow"]["total_segments"] == len(other)
    review = report["human_review"]
    assert review["status"] == "unaligned"
    assert review["segments"] == 0
    assert review["packet"] is review["packet_v2"] is None
    assert not (tmp_path / "blind_review").exists()


def test_report_only_pairs_use_actual_source_even_without_corpus_jsonl(tmp_path):
    sources = ["First.", "Second."]
    states = {"A": _state(sources), "B": _state(sources)}
    report = _finalize(tmp_path, states, [], {}, seed=42)
    for key in ("packet", "packet_v2"):
        with open(report["human_review"][key], encoding="utf-8", newline="") as f:
            rows = list(csv.DictReader(f))
        assert len(rows) == len(sources)
        for row in rows:
            assert row["source"] == sources[int(row["segment_id"])]
            assert row["candidate_a"] == row["candidate_b"] == f"译文 {row['source']}"
