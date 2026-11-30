"""Rebuilt rows must not leave Python wrappers for layout items.

``outer.addLayout(inner)`` with ``outer`` already on a widget makes PySide wrap every
item ``inner`` holds, parented to ``outer``.  When such a child later leaves, Qt deletes
the C++ ``QWidgetItem`` but the wrapper stays registered.  The next object allocated at
that address resolves to the wrong wrapper and the process dies with SIGSEGV at an
unrelated line (``QTextDocument()``, ``QTimer()``, ``QAction.setIcon``).

Whether it crashes depends on malloc reusing the address, so a test cannot assert the
crash.  The wrappers are the deterministic precondition, and rows that are rebuilt must
not create any: attach the sub-layout first, then fill it.
"""
from __future__ import annotations

import gc
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")

from PySide6.QtWidgets import (QApplication, QHBoxLayout, QLabel, QVBoxLayout,  # noqa: E402
                               QWidget, QWidgetItem)
from shiboken6 import Shiboken  # noqa: E402

from folith.qt.name_conflict import NameConflictWidget  # noqa: E402
from folith.qt.projects_view import ProjectsView  # noqa: E402


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


def _item_wrappers(host: QWidget | None = None) -> int:
    """Valid item wrappers; with ``host``, those for widgets anywhere in its subtree.

    A rebuilt box can recreate a component (``EmptyState``, ``StatusLabel``, ...) that
    owns its own child layouts.  Those seeds hang under the component, not directly on
    ``host``; filtering with ``obj.widget().parentWidget() is host`` missed them and let
    rebuild regressions look clean while every rebuild added a wrapper.
    """
    gc.collect()
    total = 0
    for obj in gc.get_objects():
        if type(obj) is not QWidgetItem or not Shiboken.isValid(obj):
            continue
        widget = obj.widget()
        if host is None or (widget is not None and host.isAncestorOf(widget)):
            total += 1
    return total


def test_attaching_before_filling_creates_no_item_wrappers(app):
    """The rule the fixes below rely on."""
    host = QWidget()
    outer = QVBoxLayout(host)
    before = _item_wrappers()
    inner = QHBoxLayout()
    outer.addLayout(inner)
    inner.addWidget(QLabel("a"))
    assert _item_wrappers() == before


def test_name_conflict_rebuild_creates_no_item_wrappers(app):
    widget = NameConflictWidget()
    item = {"source": "Lydia", "observed_targets": ["莉迪亚", "莉迪娅"]}
    widget.set_entity(item)
    before = _item_wrappers()
    # 自定义译法的输入框会从旧的一行挪走，再放进新的一行：这正是旧写法留下失效包装的地方。
    widget.set_entity(item)
    widget.set_entity(item)
    assert _item_wrappers() == before


def test_destroyed_workbench_leaves_no_layout_item_wrappers(app):
    from folith.qt.views import WorkbenchView

    def valid_item_ids():
        gc.collect()
        return {id(item) for item in gc.get_objects()
                if type(item) is QWidgetItem and Shiboken.isValid(item)}

    before = valid_item_ids()
    view = WorkbenchView()
    Shiboken.delete(view)
    assert valid_item_ids() <= before


def test_project_overview_rebuild_creates_no_item_wrappers(app):
    view = ProjectsView()
    view._detail = {"project": {"description": "说明", "target_lang": "简体中文"}}
    host = view.overview_box.parentWidget()
    before = _item_wrappers(host)
    view._fill_overview()
    assert _item_wrappers(host) == before


def test_term_detail_rebuild_creates_no_item_wrappers(app, monkeypatch):
    view = ProjectsView()
    term = {"origin_text": "手动添加", "origin_job": "", "domain": "医学", "forbidden": ["旧译"],
            "note": "备注", "used_tasks": [("a.docx", 2)]}
    monkeypatch.setattr(view, "selected_entry", lambda: {"kind": "confirmed", "term": term})
    before = _item_wrappers()
    view._term_selected()
    assert _item_wrappers() == before


def test_unsorted_terms_rebuild_creates_no_item_wrappers(app):
    """Repeated rebuilds must not recreate nested components' item wrappers.

    ``_fill_unsorted_terms`` recreates ``EmptyState`` on every call; its own
    ``column.addLayout(line)`` (style.py) used to leave one wrapper per rebuild, and the
    old host filter mistook the empty-state seed for a child of another widget.
    """
    view = ProjectsView()
    view._detail = {"review": {"collapsed": 1}, "tasks": []}
    host = view.unsorted_box.parentWidget()
    before = _item_wrappers(host)
    for _ in range(3):
        view._fill_unsorted_terms()
        assert _item_wrappers(host) == before, (
            "rebuilding the list recreated a nested component's item wrapper")


def _delivery_manifest(names):
    return {"created_at": "2026-11-07T08:00:00+00:00", "snapshot_version": 1,
            "assets": [{"name": name, "size": 100 + index, "sha256": "0" * 64}
                       for index, name in enumerate(names)]}


def test_delivery_workspace_builds_and_rebuilds_without_item_wrappers(app):
    """交付页：每次冻结后的刷新都会销毁并重建分组卡片。

    2026-11-07 CI 的 macOS 冻结 App 在「冻结交付 v1」之后的几毫秒里随机段错误（连续两次，
    每次崩在不同的扫描用例）。崩溃点在交付页刷新之后；分组卡片与页头原先都是
    「先往子布局里填控件、再 addLayout」，每次重建都留下失效的 QWidgetItem 包装器。
    """
    from folith.qt import delivery_panel

    workspace = delivery_panel.DeliveryWorkspace()
    workspace.resize(1040, 900)
    before = _item_wrappers()
    manifests = (["translation.docx", "bilingual.docx", "terms.xlsx",
                  "delivery_manifest.json"],
                 ["translation.docx", "terms.xlsx", "delivery_manifest.json"],
                 ["translation.docx", "bilingual.docx", "delivery_manifest.json"])
    for names in manifests * 2:
        workspace.set_model(delivery_panel.build_model(_delivery_manifest(names)))
        gc.collect()
    assert _item_wrappers() == before
    workspace.deleteLater()


def test_unchanged_theme_does_not_repolish_the_whole_widget_tree(app, monkeypatch):
    """#651: a no-op theme change must not reassign the application stylesheet.

    Both recorded Linux CI SIGSEGVs died inside ``app.setStyleSheet`` on the last
    step of ``test_window_theme_preference_round_trips``: the effective theme had
    not changed, yet Qt re-polished every live widget and dereferenced stale
    PySide layout-item wrappers.  Reapplying an identical stylesheet has no
    visual effect; the wrapper walk it triggers does.
    """
    from folith.qt import style

    app.setStyleSheet("")
    calls = []
    real = app.setStyleSheet

    def count(qss):
        calls.append(qss)
        return real(qss)

    monkeypatch.setattr(app, "setStyleSheet", count)
    try:
        style.apply_theme(app, "light")
        assert len(calls) == 1
        # Same effective theme: no second assignment, no full re-polish.
        style.apply_theme(app, "light")
        assert len(calls) == 1
        # A real change still applies.
        style.apply_theme(app, "dark")
        assert len(calls) == 2
    finally:
        style.apply_theme(app, "light")


def test_real_theme_switches_repolish_safely(app):
    """#651: a real theme change must still re-polish and stay alive.

    The mitigation above only avoids a *redundant* stylesheet assignment; a
    real light/dark change must still reach Qt.  Drive that path repeatedly so
    a teardown/layout regression cannot hide behind the unchanged-QSS guard.
    """
    from folith.qt import style

    seen = []
    for _ in range(3):
        for name in ("light", "dark", "light"):
            style.apply_theme(app, name)
            app.processEvents()
            seen.append(app.styleSheet())
    # Real changes happened (both palettes were installed), and the process
    # survived all nine full re-polishes.
    assert any("themeCard" in qss for qss in seen)
    assert len({qss for qss in seen}) >= 2
    assert style.current_theme() == "light"
    style.apply_theme(app, "light")


def test_pdf_panel_builds_and_rewraps_without_item_wrappers(app):
    """原页面板：构造时先挂后填，折行搬工具按钮时也不制造/连累包装器。

    32149301 给 PdfPanel 加了「工具行折行」：窄宽度下把缩放、定位从翻页行搬到第二行，
    Qt 会删掉被搬控件的旧 QWidgetItem。构造时若还是「先填后挂」，那次搬移就会把构造留
    下的包装器变成野指针，之后新对象落到同一地址即崩溃
    （SignalManager::retrieveMetaObject ← Sbk_QObject_Init）。所以这里先断言构造本身
    不产生包装器，再断言搬移与 resize 也不会新增。
    """
    from folith.qt.pdf_panel import PdfPanel

    before = _item_wrappers()
    panel = PdfPanel()
    assert _item_wrappers() == before
    # 折行/并行的两条路径在真实窗口里由 resizeEvent 按宽度触发，这里直接驱动。
    for wrapped in (True, False, True, False):
        panel._place_tools(wrapped)
        gc.collect()
    assert _item_wrappers() == before
    for width in (320, 1000, 320, 1000):
        panel.resize(width, 700)
        app.processEvents()
    assert _item_wrappers() == before
    panel.deleteLater()
