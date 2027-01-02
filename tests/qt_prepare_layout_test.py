"""准备页的排版控件：翻译范围细条、两列设置项、标题行上的小块。"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
pytest.importorskip("PySide6")

from PySide6.QtCore import QPoint, QSize, Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel, QVBoxLayout, QWidget  # noqa: E402

from folith.qt.pair_grid import PairGrid, TitleChips  # noqa: E402
from folith.qt.prepare_entries import EntrySection  # noqa: E402
from folith.qt.prepare_side import (  # noqa: E402
    ScopeEntry, planned_ranges, scope_parts, scope_text,
)


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _nodes(*counts, kind="chapter"):
    start, nodes = 0, []
    for index, count in enumerate(counts):
        nodes.append({"title": f"C{index}", "kind": kind, "para_start": start, "para_count": count})
        start += count
    return nodes


def test_scope_text_counts_only_parts_that_have_text():
    nodes = _nodes(3, 0, 5, 2)
    assert scope_text(scope_parts(nodes, []), "chapter") == "全书"
    parts = scope_parts(nodes, [(0, 3)])
    assert [on for _title, _count, on in parts] == [False, True, True]
    assert scope_text(parts, "chapter") == "2 / 3 章"
    assert scope_text(parts, "page") == "2 / 3 页"
    # 只排除了半章：这一章仍有要翻译的内容，不能算不译。
    assert all(on for _title, _count, on in scope_parts(nodes, [(0, 2)]))
    assert scope_text([], "") == "全书"


def test_planned_ranges_ignores_unreadable_entries():
    state = {"scope_exclusion_plan": {"entries": [
        {"para_start": 2, "para_end": 5}, {"para_start": 5, "para_end": 5}, "x", {}]}}
    assert planned_ranges(state) == [(2, 5)]
    assert planned_ranges(None) == [] and planned_ranges({"scope_exclusion_plan": []}) == []


def test_scope_entry_says_what_is_left_out_and_opens_from_the_keyboard(app):
    entry = ScopeEntry()
    entry.set_outline(_nodes(3, 5, 2))
    entry.set_excluded([(3, 8)])
    assert entry.value() == "2 / 3 章"
    assert "C1" in entry.accessibleDescription() and "C1" in entry.toolTip()
    assert "翻译范围" in entry.accessibleName()
    opened = []
    entry.clicked.connect(lambda: opened.append(True))
    entry.show()
    QTest.keyClick(entry, Qt.Key.Key_Return)
    assert opened == [True]
    # 几百章也画得出来，不会一章一条缝。
    entry.set_outline(_nodes(*[1] * 400))
    assert len(entry._runs(168)[1]) == 2 or len(entry._runs(168)[1]) == 3
    entry.grab()
    entry.close()


class _Cell(QWidget):
    def __init__(self, width: int, height: int) -> None:
        super().__init__()
        self._hint = QSize(width, height)
        self.setMinimumSize(self._hint)

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt API
        return self._hint


def _cell(width: int, height: int = 30) -> QWidget:
    return _Cell(width, height)


def test_pair_grid_goes_from_two_columns_to_one_without_gaps_for_hidden_items(app):
    grid = PairGrid(gap=40, row_gap=10)
    first, second, third, last = (grid.add(_cell(100)) for _ in range(4))
    grid.resize(400, 200)
    grid.show()
    app.processEvents()
    assert first.y() == second.y() and second.x() == 220
    assert third.y() == last.y() == 40
    assert grid.heightForWidth(400) == 70
    second.hide()
    app.processEvents()
    assert third.y() == 0 and third.x() == 220 and last.pos() == QPoint(0, 40)
    second.show()
    # 一项太宽：它自己占整行；两项太宽：全部一列。
    third.setMinimumWidth(300)
    app.processEvents()
    assert grid.columns() == 2 and third.width() == 400
    last.setMinimumWidth(300)
    app.processEvents()
    assert grid.columns() == 1
    assert [w.y() for w in grid.cells()] == [0, 40, 80, 120]
    grid.close()


def test_title_chips_drop_below_the_title_when_the_line_is_full(app):
    line = TitleChips(QLabel("标题"), gap=8)
    chips = [line.add(_cell(120, 26)) for _ in range(3)]
    line.show()
    line.resize(500, 40)
    app.processEvents()
    assert {chip.y() for chip in chips} == {chips[0].y()}
    assert chips[-1].geometry().right() == 499
    line.resize(260, 120)
    app.processEvents()
    assert chips[0].x() == 0 and chips[0].y() > line.title_label.y()
    assert chips[2].y() > chips[0].y()
    line.close()


def test_header_entry_opens_its_section_and_reads_out_the_value(app):
    holder = QWidget()
    section = EntrySection("术语库", "book")
    column = QVBoxLayout(holder)
    column.addWidget(section.button)
    column.addWidget(section)
    holder.show()
    section.set_summary("未使用")
    assert section.button.accessibleName() == "术语库 · 未使用"
    assert section.isHidden() and not section.button.is_active()
    QTest.keyClick(section.button, Qt.Key.Key_Space)
    assert section.is_expanded() and not section.isHidden()
    section.set_summary("2 本", active=True)
    assert section.summary() == "2 本" and section.button.is_active()
    holder.close()
