"""#469: preparation mode cards cite measured Bench cost and state quality gap.

The only committed three-mode measurement is the offline cost benchmark in
``docs/evidence/0.8.5-647-estimates.md``.  No per-mode translation-quality
comparison exists yet, so the cards must cite the measured cost numbers and
explicitly report that quality gains have not been measured.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("FOLITH_SKIP_ONBOARDING", "1")

pytest.importorskip("PySide6")


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


@pytest.fixture()
def isolated_data(tmp_path, monkeypatch):
    import core

    old = core.OUTPUT_DIR
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("FOLITH_DESKTOP_DATA_DIR", str(data))
    monkeypatch.setenv("FOLITH_OUTPUT_DIR", str(data))
    monkeypatch.setattr(core, "OUTPUT_DIR", data, raising=False)
    yield data
    core.OUTPUT_DIR = old


def test_cited_numbers_come_from_the_committed_mode_bench_report():
    from folith.application import mode_bench

    report = mode_bench.bench_report()
    assert report["path"] == "docs/evidence/0.8.5-647-estimates.md"
    assert report["measured_on"] == "2026-12-01"
    assert report["workload"]["segments"] == 239
    assert report["workload"]["chars"] == 31775
    assert report["workload"]["batching"] == "paragraph"
    assert report["quality"]["measured"] is False
    assert any("#465" in item for item in report["quality"]["missing"])
    assert any("#466" in item for item in report["quality"]["missing"])
    assert any("#467" in item for item in report["quality"]["missing"])

    text = (ROOT / report["path"]).read_text(encoding="utf-8")
    for expected in (
        "| 按段（新默认） | 快速 | 8 | 9 | 0 | 0 | 9 | 12,593 |",
        "| 按段 | 标准 | 16 | 17 | 21 | 0 | 38 | 39,645 |",
        "| 按段 | 学术增强 | 16 | 17 | 21 | 1 | 39 | 41,325 |",
    ):
        assert expected in text
    for key, expected in {
        "快速": (8, 9, 12593),
        "标准": (16, 38, 39645),
        "学术增强": (16, 39, 41325),
    }.items():
        row = report["modes"][key]
        assert (row["batches"], row["calls"], row["input_tokens"]) == expected
    # A caller mutating its copy cannot rewrite the source cited by the UI.
    report["modes"]["快速"]["calls"] = 999
    assert mode_bench.bench_report()["modes"]["快速"]["calls"] == 9
    assert report["quality"]["measured"] is False


def test_setup_choices_expose_mode_bench_without_fake_quality_metrics(
        isolated_data, qapp):
    from folith.application import mode_bench
    from folith.qt import adapter

    choices = adapter.setup_choices()
    assert choices["mode_bench"] == mode_bench.bench_report()
    assert "quality_scores" not in choices["mode_bench"]
    assert choices["mode_bench"]["quality"]["measured"] is False
    for item in choices["strategy_presets"]:
        assert item["key"] in choices["mode_bench"]["modes"]
        assert item["description"]


def test_mode_cards_and_preparation_page_cite_the_latest_mode_bench(
        isolated_data, qapp):
    from folith.application import mode_bench
    from folith.qt import adapter
    from folith.qt.setup_panel import TaskSetupPanel

    panel = TaskSetupPanel()
    try:
        panel.set_choices(adapter.setup_choices())
        caption = panel.mode_bench_note
        assert not caption.isHidden() or caption.text()
        text = caption.text()
        assert "Bench" in text
        assert mode_bench.BENCH_REPORT["path"] in text
        assert "2026-12-01" in text
        for token in ("9", "12,593", "38", "39,645", "39", "41,325"):
            assert token in text, (token, text)
        # Quality mechanisms are described, but no unmeasured quality gain is claimed.
        assert "质量机制" in text and "尚无 Bench 实测" in text
        assert "%" not in text and "提升" not in text
        tip = caption.toolTip()
        assert "只测成本" in tip and "译文质量" in tip
        assert "#465" in tip and "#466" in tip and "#467" in tip
        assert "20 段" in tip and "不区分" in tip

        for key, (calls, tokens, batches) in {
            "快速": (9, "12,593", 8),
            "标准": (38, "39,645", 16),
            "学术增强": (39, "41,325", 16),
        }.items():
            card = panel.mode_selector.button(key)
            note = card.bench_note()
            assert "Bench 2026-12-01" in note
            assert f"{calls} 次调用" in note
            assert f"{tokens} token" in note
            assert f"{batches} 批" in note
            assert "质量收益未实测" in note
            assert note in card.toolTip()
            assert note in card.accessibleDescription()
            # Existing quality-mechanism description remains on the same card.
            assert card._description.text()
            assert card._description.text() in card.toolTip()
    finally:
        panel.deleteLater()


def test_custom_choices_without_mode_bench_hide_the_citation(
        isolated_data, qapp):
    from folith.qt.setup_panel import TaskSetupPanel

    panel = TaskSetupPanel()
    try:
        panel.set_choices({
            "strategy_presets": [
                {"key": "快速", "label": "快速", "description": "只翻译", "config": {}},
            ],
            "batch_profiles": [],
            "projects": [],
        })
        assert panel.mode_bench_note.text() == ""
        assert panel.mode_bench_note.isHidden()
        assert panel.mode_selector.button("快速").bench_note() == ""
    finally:
        panel.deleteLater()
