"""#766 · the review page must fit a laptop screen and keep 「确认」 reachable.

The page used to stack the detail column directly in a non-scrolling layout, and
both the reading browser and the name-conflict preview *fixed* their own heights.
Qt therefore derived a page minimum of ~820 logical pixels from the content, the
`QMainWindow` minimum followed it, and on a 13"/14" MacBook the bottom action bar
— including 「确认」 — ended up under the Dock with no way to shrink the window.

These tests pin the fix by measuring the real thing: a `QMainWindow` hosting the
panel in a `QStackedWidget` (exactly how the workbench embeds it), a synthetic
name-conflict item with five candidate renderings and a long change preview.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")

from PySide6.QtCore import QPoint, Qt  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication, QMainWindow, QScrollArea, QStackedWidget, QWidget,
)

from folith.qt import i18n, style  # noqa: E402
from folith.qt.review_panel import ReviewPanel  # noqa: E402

LANGS = ("zh-CN", "en", "ar")
THEMES = ("light", "dark")

CONFLICT_ITEM = {
    "id": "conflict:1", "kind": "entity_conflict", "filter_group": "suggested",
    "priority": 5, "segment_index": 3, "segment_number": 4, "finding_id": "c1",
    "severity": "actionable", "severity_label": "建议检查", "category": "terminology",
    "identity_detail": "Nora",
    "title": "第 4 段 · 译名不一致：Nora",
    # Compact platform fonts (Linux) made this shorter after #524 removed the
    # footer legend; keep enough content that the page must scroll at 720
    # regardless of font metrics.
    "summary": "同一个专名在不同段落的译法不一致，" * 36,
    "reason": "译名漂移", "explanation": "同一个专名出现了多种译法。",
    "recommendation": "确认统一译名。", "source": "Nora opened the door.",
    "target": "诺拉推开了门。", "entity_source": "Nora",
}

FINDING_ITEM = {
    "id": "finding:a", "kind": "finding", "filter_group": "suggested",
    "priority": 4, "segment_index": 3, "segment_number": 4, "finding_id": "a",
    "core_finding": True, "requires_human_confirmation": True, "decidable": True,
    "severity": "actionable", "severity_label": "建议检查", "category": "style",
    "identity_detail": "长标题", "title": "第 4 段 · 长标题",
    "summary": "这句话可以更自然一些，" * 12, "reason": "语气不一致",
    "explanation": "说明文字" * 40, "recommendation": "建议改写。",
    "source": "A long source sentence." * 4, "target": "一段很长的译文。" * 4,
    "suggested_target": "更自然的建议译文。" * 3,
    "source_span": "", "target_span": "", "finding_type": "check",
}

#: Five observed renderings across twelve segments.
ENTITIES = [{
    "source": "Nora", "preferred_target": "诺拉",
    "occurrences": [
        {"index": index,
         "variants": [["诺拉"], ["娜拉"], ["諾拉"], ["诺娜"], ["挪拉"]][index % 5]}
        for index in range(12)],
    "observed_targets": ["诺拉", "娜拉", "諾拉", "诺娜", "挪拉"],
}]

#: A long change preview: eight segments, each with a long before/after line.
PREVIEW = [
    {"index": index,
     "before": "娜拉推开了那扇门，外面正在下雪。" * 4,
     "after": "诺拉推开了那扇门，外面正下着雪。" * 4}
    for index in range(8)
]


@pytest.fixture(scope="module")
def qt_app():
    app = QApplication.instance() or QApplication([])
    return app


@pytest.fixture(autouse=True)
def _zh(qt_app):
    i18n.set_language("zh-CN")
    style.apply_theme(qt_app, "light")
    yield
    i18n.set_language("zh-CN")


def _host(lang: str = "zh-CN", theme: str = "light", *, items=None,
          entities=None):
    """A main window with the review page in a stack, as the workbench does it."""
    app = QApplication.instance()
    i18n.set_language(lang)
    style.apply_theme(app, theme)
    panel = ReviewPanel()
    panel.apply({
        "queue_items": list(items or [CONFLICT_ITEM]),
        "entities": list(entities if entities is not None else ENTITIES),
        "filter_counts": {"all": 1, "suggested": 1},
        "readiness": {"label": "", "detail": ""},
    })
    window = QMainWindow()
    stack = QStackedWidget()
    stack.addWidget(QWidget())
    stack.addWidget(panel)
    window.setCentralWidget(stack)
    window.resize(1280, 800)
    window.show()
    _settle(app)
    return app, window, stack, panel


def _settle(app, rounds: int = 6) -> None:
    for _ in range(rounds):
        app.processEvents()


def _select_first_card(panel) -> None:
    for row in range(panel.list.count()):
        entry = panel.list.item(row)
        if entry.data(Qt.ItemDataRole.UserRole):
            panel.list.setCurrentRow(row)
            return
    raise AssertionError("队列里没有可选项")


def _open_conflict_item(app, lang="zh-CN", theme="light"):
    app, window, stack, panel = _host(lang, theme)
    stack.setCurrentWidget(panel)
    _select_first_card(panel)
    _settle(app)
    return app, window, stack, panel


def _on_screen(window, widget) -> bool:
    """True when ``widget`` is fully inside the window's visible area."""
    if widget is None or not widget.isVisible():
        return False
    top = widget.mapTo(window, QPoint(0, 0))
    return top.y() >= 0 and top.y() + widget.height() <= window.height()


# ---------------------------------------------------------------- #766 --------

@pytest.mark.parametrize("lang", LANGS)
@pytest.mark.parametrize("theme", THEMES)
def test_the_conflict_item_no_longer_sets_a_tall_page_minimum(lang, theme):
    """Five candidates + a long preview must not decide the window's minimum."""
    app, window, _stack, panel = _open_conflict_item(app=None, lang=lang, theme=theme)
    try:
        assert panel.conflict.isVisible(), "译名冲突视图必须真的打开了"
        assert panel.conflict.options(), "候选项为空，这条用例就没测到东西"
        assert len(panel.conflict.options()) >= 5
        height = window.minimumSizeHint().height()
        assert height <= 700, f"{lang}/{theme}: 主窗口最小高度 {height}px"
        # The detail column is what used to blow up: it must be scrollable.
        assert isinstance(panel.content_scroll, QScrollArea)
        assert panel.content_scroll.widgetResizable()
        assert panel.content_scroll.horizontalScrollBarPolicy() == \
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
    finally:
        window.close()


@pytest.mark.parametrize("lang", LANGS)
def test_the_window_really_shrinks_to_720(lang):
    app, window, _stack, panel = _open_conflict_item(app=None, lang=lang)
    try:
        window.resize(1280, 720)
        _settle(app)
        assert window.height() == 720, "720px 高必须能真的缩到"
        # 内容比视口高：页面靠滚动区承载，而不是把窗口撑大（fixture 长度
        # 保证在紧凑字体/Linux 下仍溢出，不依赖具体字体行高）。
        assert panel.content_scroll.verticalScrollBar().maximum() > 0
    finally:
        window.close()


@pytest.mark.parametrize("lang", LANGS)
def test_the_confirm_action_is_reachable_at_720(lang):
    """Either pinned in the action bar or reachable by scrolling the detail area."""
    app, window, _stack, panel = _open_conflict_item(app=None, lang=lang)
    try:
        window.resize(1280, 720)
        _settle(app)
        if _on_screen(window, panel.conflict.confirm_button):
            return
        # Not visible yet: scrolling the detail column must bring it into view.
        bar = panel.content_scroll.verticalScrollBar()
        bar.setValue(bar.maximum())
        _settle(app)
        assert _on_screen(window, panel.conflict.confirm_button), \
            f"{lang}: 滚到底部后仍看不到译名冲突的「确认」"
    finally:
        window.close()


def test_the_plain_finding_action_bar_stays_at_the_bottom():
    """A normal finding keeps its confirm/apply row visible without scrolling."""
    app, window, stack, panel = _host(lang="zh-CN", theme="light", items=[FINDING_ITEM],
                                      entities=[])
    try:
        window.resize(1280, 720)
        stack.setCurrentWidget(panel)
        _select_first_card(panel)
        _settle(app)
        assert window.minimumSizeHint().height() <= 700
        for button in (panel.apply_button, panel.confirm_button):
            assert _on_screen(window, button), \
                "动作栏必须固定在可视区底部，「确认」不需要滚动就能点"
    finally:
        window.close()


def test_switching_to_the_review_page_does_not_raise_the_window_minimum():
    app, window, stack, panel = _host(lang="zh-CN", theme="light")
    try:
        before = window.minimumSizeHint().height()
        stack.setCurrentWidget(panel)
        _select_first_card(panel)
        _settle(app)
        after = window.minimumSizeHint().height()
        # The requirement is that the review page never *raises* the window's
        # minimum; a page that is shorter than the one before it is fine.
        assert after <= before, f"切到审校页后最小高度从 {before} 变成 {after}"
        assert after <= 700
    finally:
        window.close()


def test_the_change_preview_is_not_clipped_at_the_bottom():
    """The last line of the diff preview used to be cut in half (#766)."""
    app, _window, _stack, panel = _open_conflict_item(app=None)
    try:
        # The workbench answers `previewRequested` with the computed diff; here
        # the test hands it over directly.
        panel.conflict.set_preview(PREVIEW)
        _settle(app)
        view = panel.conflict.preview_view
        assert view.isVisible()
        document = view.document()
        assert view.height() >= document.size().height(), (
            f"预览框 {view.height()}px 比文档 {document.size().height():.0f}px 矮，最后一行会被裁掉")
        assert view.verticalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOff
    finally:
        _window.close()


def test_the_reading_browser_no_longer_has_its_own_scrollbar():
    app, window, _stack, panel = _open_conflict_item(app=None)
    try:
        body = panel.item_body
        assert body.verticalScrollBar().maximum() == 0, \
            "正文框自己滚动会和整页滚动打架"
        assert body.height() >= body.document().size().height()
    finally:
        window.close()


def test_the_change_preview_is_re_measured_after_the_window_shrinks():
    """CX-84 blocker: the diff was locked to the width it arrived at.

    At 1440×900 the same eight-segment preview needs ~548px; at 980×720 the text
    re-wraps to ~852px.  The height used to stay at the old value with its inner
    scrollbar switched off, so 286px of the preview was unreachable.
    """
    app, window, _stack, panel = _open_conflict_item(app=None)
    try:
        window.resize(1440, 900)
        _settle(app)
        panel.conflict.set_preview(PREVIEW)
        _settle(app)
        view = panel.conflict.preview_view
        wide_height = view.height()
        assert view.height() >= view.document().size().height()

        window.resize(980, 720)
        _settle(app, rounds=10)
        content = view.document().size().height()
        assert view.height() >= content, (
            f"缩窗后预览高 {view.height()}px < 内容 {content:.0f}px，尾部会被裁掉")
        assert view.verticalScrollBar().maximum() == 0, \
            "预览自己绝不能有看不见的滚动范围"
        # The whole page carries the extra height instead.
        assert panel.content_scroll.verticalScrollBar().maximum() > 0
        assert view.height() >= wide_height, "窄窗里同样的文字只会更高，不会更矮"
    finally:
        window.close()
