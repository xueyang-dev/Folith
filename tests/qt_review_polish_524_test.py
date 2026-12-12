"""#524 polish: counted filter chips stay on one line (no wrap)."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from folith.qt import i18n  # noqa: E402
from folith.qt.review_panel import ReviewPanel  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _item(group="must", item_id="finding:a"):
    return {"id": item_id, "kind": "finding", "filter_group": group,
            "priority": 2, "segment_index": 0, "finding_id": item_id.split(":")[-1],
            "core_finding": False, "requires_human_confirmation": False,
            "decidable": True, "severity": "blocking", "severity_label": "必须处理",
            "title": "第 1 段 · x", "summary": "问题", "suggested_target": "",
            "finding_type": "check"}


def _view(*items, counts=None):
    return {"queue_items": list(items),
            "filter_counts": {"all": len(items), "pending": len(items)},
            "group_counts": counts or {},
            "readiness": {"label": "待审校", "detail": "有未处理项"}}


def test_filter_chips_show_inline_counts_and_stay_on_one_row(app):
    panel = ReviewPanel()
    panel.resize(980, 800)
    panel.apply(_view(
        _item("must"), _item("suggested", "finding:b"),
        counts={"must": 3, "suggested": 44, "reference": 2, "auto": 1}))
    panel.show()
    app.processEvents()
    try:
        assert panel._filter_chips["must"].text().endswith("3")
        assert panel._filter_chips["suggested"].text().endswith("44")
        assert panel._filter_chips["reference"].text().endswith("2")
        tops = {chip.geometry().top() for chip in panel._filter_chips.values()
                if chip.isVisibleTo(panel)}
        assert len(tops) == 1, tops
        assert panel._filter_chips["must"].isChecked()
        assert not panel._filter_chips["suggested"].isChecked()
    finally:
        panel.close()
        panel.deleteLater()
        app.processEvents()


def test_filter_chip_click_still_filters_the_queue(app):
    panel = ReviewPanel()
    panel.apply(_view(_item("must"), _item("suggested", "finding:b"),
                      counts={"must": 1, "suggested": 1,
                              "reference": 0, "auto": 0}))
    try:
        panel._filter_chips["suggested"].click()
        assert panel._expanded["suggested"] is True
        assert panel._expanded["must"] is False
        assert panel.selected_item().get("id") in ("finding:a", "finding:b")
    finally:
        panel.close()
        panel.deleteLater()
        app.processEvents()


def test_clicking_the_active_chip_again_clears_the_group_filter(app):
    panel = ReviewPanel()
    panel.resize(980, 800)
    panel.apply(_view(_item("must"), _item("suggested", "finding:b"),
                      counts={"must": 1, "suggested": 1,
                              "reference": 0, "auto": 0}))
    panel.show()
    app.processEvents()
    try:
        assert panel._filter_chips["must"].isChecked()
        panel._filter_chips["must"].click()          # active -> clear filter
        assert panel._filter_key == ""
        assert all(panel._expanded.values()), "clear shows every group"
        assert not any(chip.isChecked() for chip in panel._filter_chips.values()
                       if chip.isVisibleTo(panel))
        assert {item["id"] for item in panel._visible} == {"finding:a", "finding:b"}
        # selecting a group filters again
        panel._filter_chips["suggested"].click()
        assert panel._filter_key == "suggested"
        assert panel._filter_chips["suggested"].isChecked()
        panel._filter_chips["suggested"].click()      # clear again
        assert panel._filter_key == ""
    finally:
        panel.close()
        panel.deleteLater()
        app.processEvents()


def test_the_active_chip_exposes_the_clear_action_to_accessibility(app):
    panel = ReviewPanel()
    panel.apply(_view(_item("must"), counts={"must": 1, "suggested": 0,
                                              "reference": 0, "auto": 0}))
    try:
        chip = panel._filter_chips["must"]
        assert chip.isChecked()
        assert i18n.tr("再次点击清除筛选，显示全部分组") in chip.accessibleDescription()
        panel._filter_chips["must"].click()
        assert chip.accessibleDescription() == ""
        assert not chip.isChecked()
    finally:
        panel.close()
        panel.deleteLater()
        app.processEvents()


def test_the_filter_can_be_cleared_from_the_keyboard(app):
    panel = ReviewPanel()
    panel.resize(980, 800)
    panel.apply(_view(_item("must"), counts={"must": 1, "suggested": 0,
                                              "reference": 0, "auto": 0}))
    panel.show()
    app.processEvents()
    try:
        chip = panel._filter_chips["must"]
        chip.setFocus()
        app.processEvents()
        QTest.keyClick(chip, Qt.Key.Key_Space)
        app.processEvents()
        assert panel._filter_key == ""
        assert all(panel._expanded.values())
    finally:
        panel.close()
        panel.deleteLater()
        app.processEvents()


def test_counts_survive_the_minimum_width_and_a_long_locale(app):
    previous = i18n.language()
    i18n.set_language("de")
    panel = ReviewPanel()
    panel.resize(684, 800)
    panel.apply(_view(_item("must"), counts={"must": 3, "suggested": 44,
                                              "reference": 2, "auto": 0}))
    panel.show()
    app.processEvents()
    try:
        chips = [chip for chip in panel._filter_chips.values()
                 if chip.isVisibleTo(panel)]
        assert len(chips) == 3
        assert len({chip.geometry().top() for chip in chips}) == 1
        assert [chip.count() for chip in chips] == [3, 44, 2]
    finally:
        panel.close()
        panel.deleteLater()
        app.processEvents()
        i18n.set_language(previous)
