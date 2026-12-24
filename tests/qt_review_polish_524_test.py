"""#524 / #945：审校页左栏的三行——名称、数量、选中，点一下只看那一组。

改版前是顶部一排带数字的筛选块；0.9.0 换成左栏的行（设计稿 pages-v3「审校」），
这里守的还是同一件事：数量看得见、不换行，点了就筛选，键盘能走到。
"""
from __future__ import annotations

import os
import re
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
    return {"id": item_id, "kind": "finding", "list_group": group,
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


@pytest.fixture()
def opened(app):
    panels = []

    def make(view, width=980):
        panel = ReviewPanel()
        panels.append(panel)
        panel.resize(width, 800)
        panel.apply(view)
        panel.show()
        app.processEvents()
        return panel

    yield make
    for panel in panels:
        panel.close()
        panel.deleteLater()
    app.processEvents()


def _shown_rows(panel):
    return [row for row in panel.nav.values() if row.isVisibleTo(panel)]


def test_rows_show_their_counts_and_the_open_group_is_checked(opened):
    panel = opened(_view(
        _item("must"), _item("suggested", "finding:b"),
        counts={"must": 3, "suggested": 44, "reference": 2, "auto": 1}))
    assert {key: panel.nav[key].count() for key in ("must", "suggested", "reference")} \
        == {"must": 3, "suggested": 44, "reference": 2}
    assert panel.nav["must"].isChecked()
    assert not panel.nav["suggested"].isChecked()
    # 读屏念得到数量，不只是画出来。
    assert "44" in panel.nav["suggested"].accessibleName()


def test_clicking_a_row_shows_only_that_group(opened):
    panel = opened(_view(_item("must"), _item("suggested", "finding:b"),
                         counts={"must": 1, "suggested": 1, "reference": 0, "auto": 0}))
    assert [item["id"] for item in panel._visible] == ["finding:a"]
    panel.nav["suggested"].click()
    assert panel.nav["suggested"].isChecked() and not panel.nav["must"].isChecked()
    assert [item["id"] for item in panel._visible] == ["finding:b"]
    assert panel.selected_item()["id"] == "finding:b", "右边跟着换到这一组的第一项"
    assert panel.list.count() == 1


def test_clicking_the_open_group_again_keeps_it_open(opened):
    """左栏总有一组是开着的：再点一次不会变成「什么都没选」。"""
    panel = opened(_view(_item("must"), counts={"must": 1, "suggested": 0,
                                                "reference": 0, "auto": 0}))
    panel.nav["must"].click()
    assert panel.nav["must"].isChecked()
    assert [item["id"] for item in panel._visible] == ["finding:a"]


def test_an_empty_group_says_so_instead_of_leaving_a_blank_list(opened):
    panel = opened(_view(_item("must"), counts={"must": 1, "suggested": 0,
                                                "reference": 0, "auto": 0}))
    panel.nav["suggested"].click()
    assert panel._visible == []
    assert panel.empty_label.isVisibleTo(panel) and panel.empty_label.text()
    assert not panel.action_bar.isVisibleTo(panel), "没有选中的项就没有底栏"


def test_rows_work_from_the_keyboard(opened, app):
    panel = opened(_view(_item("must"), _item("suggested", "finding:b"),
                         counts={"must": 1, "suggested": 1, "reference": 0, "auto": 0}))
    row = panel.nav["suggested"]
    assert row.focusPolicy() & Qt.FocusPolicy.TabFocus
    row.setFocus()
    QTest.keyClick(row, Qt.Key.Key_Space)
    app.processEvents()
    assert row.isChecked()
    assert [item["id"] for item in panel._visible] == ["finding:b"]


@pytest.mark.parametrize("lang", ["zh-CN", "en", "de", "ru", "ar"])
def test_labels_and_counts_do_not_collide_in_long_languages(opened, app, lang):
    previous = i18n.language()
    i18n.set_language(lang)
    try:
        panel = opened(_view(_item("must"), counts={"must": 3, "suggested": 4444,
                                                    "reference": 2, "auto": 0}))
        for width in (1180, 980, 684):
            panel.resize(width, 800)
            app.processEvents()
            rows = _shown_rows(panel)
            assert len(rows) == 3
            assert len({row.geometry().top() for row in rows}) == 3
            for row in rows:
                # 名称只用数量以外的宽度；放不下就省略，全名在提示里。
                assert row._label_room() > 60, (lang, width, row._label)
                assert row.height() == row.HEIGHT
    finally:
        i18n.set_language(previous)


def _qss_rule(qss, selector):
    match = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", qss)
    assert match, selector
    return match.group(1)


@pytest.mark.parametrize("theme_name", ("light", "dark"))
def test_review_page_is_two_flat_planes_without_cards(theme_name):
    """左栏浅灰、右边白底，和任务库、交付页同一对颜色；块与块之间只有发丝线。"""
    from folith.qt import style, theme

    qss = style.build_qss(theme_name)
    tokens = theme.tokens(theme_name)
    queue = _qss_rule(qss, "QFrame#qaQueue")
    assert f"background: {tokens['bg-shell']}" in queue
    workspace = _qss_rule(qss, "QWidget#reviewPage, QFrame#qaWorkspace, QWidget#qaReviewContent")
    assert f"background: {tokens['bg-library']}" in workspace
    evidence = _qss_rule(qss, "QFrame#qaEvidence, QFrame#qaExplain")
    assert "transparent" in evidence
    bar = _qss_rule(qss, "QFrame#qaActionBar")
    assert f"background: {tokens['bg-library']}" in bar
    assert f"border-top: 1px solid {tokens['library-line']}" in bar
    for rule in (queue, workspace, evidence):
        assert "border: none" in rule and "radius" not in rule
