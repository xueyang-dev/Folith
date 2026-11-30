"""Unit tests for the UV kit's parsing and summary layers only.

The measurements themselves need two worktrees and a Qt window; what is
testable in CI is the contract that turns samples into a table and turns an
exported EPUB into three counts.
"""
from __future__ import annotations

import io
import json
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
UV = ROOT / "scripts" / "uv"
if str(UV) not in sys.path:
    sys.path.insert(0, str(UV))

import report  # noqa: E402
import uv_provider  # noqa: E402
import uv_stats  # noqa: E402
import uv_synth  # noqa: E402
import uv_worker  # noqa: E402


def test_distribution_reports_median_and_quartiles():
    dist = uv_stats.distribution([4, 1, 3, 2, 5])
    assert dist["n"] == 5
    assert dist["median"] == 3
    assert dist["min"] == 1 and dist["max"] == 5
    assert dist["q1"] == 2 and dist["q3"] == 4


def test_distribution_ignores_none_and_empty():
    assert uv_stats.distribution([None, 2, None])["n"] == 1
    assert uv_stats.distribution([])["median"] is None


def test_mann_whitney_detects_separated_samples():
    left = [100, 101, 102, 103, 104]
    right = [200, 201, 202, 203, 204]
    result = uv_stats.mann_whitney(left, right)
    assert result["u"] == 0
    assert result["z"] is not None and result["z"] < 0
    assert result["p"] < 0.05


def test_mann_whitney_overlapping_samples_is_not_significant():
    left = [10, 20, 30, 40, 50]
    right = [12, 22, 32, 42, 52]
    result = uv_stats.mann_whitney(left, right)
    assert result["p"] > 0.05


def test_ols_slope_recovers_a_line():
    fit = uv_stats.ols_slope([0, 1, 2, 3], [1, 3, 5, 7])
    assert fit["slope"] == pytest.approx(2.0)
    assert fit["intercept"] == pytest.approx(1.0)
    assert fit["r2"] == pytest.approx(1.0)


def test_window_slope_uses_only_the_tail():
    # First 100 samples are flat at 100 MB, the tail grows by 1 MB per sample.
    samples = [100.0] * 100 + [100.0 + index for index in range(10)]
    tail = uv_stats.window_slope(samples, sample_seconds=1.0,
                                 window_seconds=10.0)
    assert tail["samples"] == 10
    assert tail["slope_mb_per_s"] == pytest.approx(1.0)
    assert tail["slope_mb_per_hour"] == pytest.approx(3600.0)


def test_mb_per_round_is_robust_to_one_spike():
    samples = [100.0] * 20 + [500.0] + [102.0] * 20
    result = uv_stats.mb_per_round(samples, rounds=10)
    assert result["mb_per_round"] == pytest.approx(0.2)


def test_verdict_improved_only_when_threshold_is_met():
    base = [1000] * 10
    head = [600] * 10
    assert uv_stats.verdict(base, head, improvement_pct=30)["verdict"] == "improved"
    flat = uv_stats.verdict(base, [950] * 10, improvement_pct=30)["verdict"]
    assert flat == "flat"


def test_verdict_regressed_requires_median_and_minimum():
    base = [100, 110, 120]
    head = [150, 160, 170]
    assert uv_stats.verdict(base, head, regression_floor=20)["verdict"] == "regressed"
    # The median is worse, but the minimum is better: not a real regression.
    mixed = uv_stats.verdict([100, 110, 120], [90, 200, 210],
                             regression_floor=20)["verdict"]
    assert mixed == "flat"


def test_provider_parses_numbered_batch_prompts():
    user = (uv_provider.CURRENT_BATCH_HEADER + "\n"
            "1. First sentence.\n2. Second sentence.\n")
    assert uv_provider.segments_from_prompt(user) == [
        "First sentence.", "Second sentence."]
    assert uv_provider.fake_target("Keep [ID-1] and %s") == \
        "该段描述了宁静的河岸场景。 [ID-1] %s"


def test_provider_role_detection():
    assert uv_provider.role_for("你是独立的翻译审校专家", "") == "reviewer"
    assert uv_provider.role_for("你是学术翻译专家", "") == "translator"
    assert uv_provider.role_for("", "") == "other"


def test_synthetic_data_is_deterministic_and_quote_bearing():
    assert uv_synth.paragraphs(3) == uv_synth.paragraphs(3)
    glossary = uv_synth.glossary(2)
    assert [entry["source"] for entry in glossary] == ["UVTerm0", "UVTerm1"]
    parts = uv_synth.translate_body_parts(5)
    assert parts[-1] == "." and parts[0].endswith("（完）")
    assert uv_synth.count_quotes("他说：“走吧。”") == 2


def test_batch_timing_groups_prepare_and_commit():
    points = []
    for batch in (1, 2):
        points += [
            {"batch": batch, "phase": "worker_started", "at": 10.0 * batch},
            {"batch": batch, "phase": "result_ready", "at": 10.0 * batch + 0.5},
            {"batch": batch, "phase": "commit_started", "at": 10.0 * batch + 0.6},
            {"batch": batch, "phase": "commit_finished", "at": 10.0 * batch + 0.9},
        ]
    rows = uv_worker._group_batches(points)
    assert [row["batch"] for row in rows] == [1, 2]
    assert rows[0]["prepare_ms"] == pytest.approx(500.0)
    assert rows[0]["commit_ms"] == pytest.approx(300.0)
    stats = uv_worker._series_stats(rows, "commit_ms", 2)
    assert stats["batch_10_ms"] is None
    assert stats["target_batch_ms"] == pytest.approx(300.0)


def _mini_epub(body: str, nav: str = "") -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("mimetype", "application/epub+zip")
        archive.writestr(
            "META-INF/container.xml",
            '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            '<rootfiles><rootfile full-path="EPUB/content.opf"/></rootfiles>'
            '</container>')
        archive.writestr(
            "EPUB/chapter-0001.xhtml",
            '<html xmlns="http://www.w3.org/1999/xhtml"><body>'
            + body + '</body></html>')
        if nav:
            archive.writestr(
                "EPUB/nav.xhtml",
                '<html xmlns="http://www.w3.org/1999/xhtml"><body>'
                + nav + '</body></html>')
    return buffer.getvalue()


def test_analyze_epub_counts_extra_spaces_and_broken_links():
    data = _mini_epub(
        '<p id="unit-1">（完） .</p>'
        '<p><a href="chapter-0001.xhtml#unit-1">ok</a></p>'
        '<p><a href="chapter-0001.xhtml#missing">bad</a></p>',
        nav='<nav><a href="chapter-0001.xhtml">c1</a>'
            '<a href="chapter-0002.xhtml">missing file</a></nav>')
    result = uv_worker.analyze_epub(data)
    assert result["extra_spaces"] == 1
    assert result["broken_links"] == 2
    assert result["links_checked"] == 4
    assert result["nav_entries"] == 2


def test_analyze_epub_counts_quotes():
    data = _mini_epub('<p>他说：“走吧。”</p>')
    result = uv_worker.analyze_epub(data)
    assert result["quote_count"] == 2
    assert result["extra_spaces"] == 0


def test_href_resolution_rejects_remote_and_accepts_fragment():
    names = {"EPUB/chapter-0001.xhtml"}
    assert uv_worker._resolve_href(
        "EPUB/chapter-0001.xhtml", "https://example.com/x", names) is None
    assert uv_worker._resolve_href(
        "EPUB/chapter-0001.xhtml", "#unit-1", names) == (
            "EPUB/chapter-0001.xhtml", "unit-1")


def test_report_renders_uv1_and_uv5_tables():
    uv1 = {
        "uv": 1, "base": {"rev": "v0.8.4", "sha": "a" * 40},
        "head": {"rev": "main", "sha": "b" * 40}, "mode": "source",
        "platform": "offscreen", "rss_method": "libproc", "rounds": 2,
        "summary": {
            "smoke_ms": {
                "label": "启动到窗口", "unit": "ms", "verdict": "improved",
                "base": {"n": 2, "median": 1000.0, "min": 900.0, "max": 1100.0},
                "head": {"n": 2, "median": 600.0, "min": 550.0, "max": 650.0},
                "change": {"pct": 40.0, "delta": -400.0, "better": True},
                "base_values": [900, 1100], "head_values": [550, 650],
            }
        },
    }
    text = report.render(uv1, None)
    assert "| 启动到窗口 |" in text
    assert "改善" in text

    uv5 = {
        "uv": 5,
        "base": {"rev": "v0.8.4", "sha": "a" * 40,
                 "source_paragraphs": 20000, "target_pairs": 24000,
                 "epub_bytes": 1000},
        "head": {"rev": "main", "sha": "b" * 40},
        "summary": {
            "extra_space_before_punctuation": {
                "label": "标点前多余空格", "base": 3, "head": 0, "delta": -3,
                "verdict": "improved"},
        },
        "verdict": "improved",
    }
    text = report.render(uv5, None)
    assert "标点前多余空格" in text and "| 3 | 0 |" in text


def test_report_json_is_written(tmp_path):
    payload = {"uv": 2, "base": {"rev": "v0.8.4", "sha": "a" * 40},
               "head": {"rev": "main", "sha": "b" * 40}}
    json_path, md_path = report.write(tmp_path, payload, None)
    assert json.loads(json_path.read_text(encoding="utf-8"))["uv"] == 2
    assert md_path.read_text(encoding="utf-8").startswith("# UV2")
