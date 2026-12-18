"""#102/#524 review polish: long titles, localized group labels, keyboard headers/batch guidance."""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("FOLITH_QT_NONINTERACTIVE", "1")

pytest.importorskip("PySide6")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from folith.qt import i18n, style  # noqa: E402
from folith.qt.review_panel import ReviewPanel  # noqa: E402

CJK = re.compile(r"[\u4e00-\u9fff]")
LONG_TOKEN = "A" * 600


@pytest.fixture(scope="module")
def app():
    instance = QApplication.instance() or QApplication([])
    style.apply_theme(instance, "light")
    return instance


@pytest.fixture(autouse=True)
def _zh():
    i18n.set_language("zh-CN")
    yield
    i18n.set_language("zh-CN")


def _item(**overrides):
    base = {
        "id": "finding:a", "kind": "finding", "filter_group": "pending",
        "priority": 2, "segment_index": 0, "segment_number": 1,
        "finding_id": "a", "core_finding": True,
        "requires_human_confirmation": True, "decidable": True,
        "severity": "blocking", "severity_label": "必须处理",
        "category": "style", "identity_detail": "Long title",
        "title": "第 1 段 · Long title", "summary": "Problem",
        "reason": "Reason", "explanation": "Explanation",
        "recommendation": "Recommendation", "source": "Source",
        "target": "Target", "suggested_target": "",
        "source_span": "", "target_span": "", "finding_type": "check",
    }
    base.update(overrides)
    return base


def _view(*items, **extra):
    view = {
        "queue_items": list(items),
        "filter_counts": {"all": len(items)},
        "group_counts": extra.pop("group_counts", {}),
        "readiness": {"label": "待审校", "detail": "有未处理项"},
    }
    view.update(extra)
    return view


@pytest.mark.parametrize("lang", ["zh-CN", "en", "de", "ar"])
def test_long_unbroken_title_keeps_page_width_and_exposes_full_text(app, lang):
    i18n.set_language(lang)
    item = _item(identity_detail=LONG_TOKEN,
                 title="第 1 段 · " + LONG_TOKEN,
                 source=LONG_TOKEN, target=LONG_TOKEN,
                 suggested_target=LONG_TOKEN)
    panel = ReviewPanel()
    panel.resize(720, 760)
    panel.apply(_view(item))
    panel.show()
    app.processEvents()
    try:
        # An unbreakable title/token must not set a multi-thousand-pixel page minimum.
        assert panel.minimumSizeHint().width() <= 720, panel.minimumSizeHint().width()
        full_title = panel.item_title.text()
        assert LONG_TOKEN in full_title
        assert panel.item_title.toolTip() == full_title
        assert panel.item_title.accessibleName() == full_title
        assert panel.content_scroll.horizontalScrollBar().maximum() == 0
    finally:
        panel.close()
        panel.deleteLater()
        app.processEvents()


def _group_view():
    item = _item(category="number", identity_detail="Number mismatch",
                 title="Segment 1 · Number mismatch",
                 summary="Number mismatch", severity="actionable",
                 severity_label="Actionable", finding_group_id="fg-1",
                 finding_group_type="number", finding_group_token="131")
    group = {"group_id": "fg-1", "group_type": "number", "label": "数字",
             "token": "131", "occurrence_count": 2, "segment_count": 1}
    return _view(item, finding_groups=[group], qa_triage_enabled=True,
                 group_counts={"must": 0, "suggested": 1,
                               "reference": 0, "auto": 0},
                 filter_counts={"all": 1, "suggested": 1})


@pytest.mark.parametrize("lang,label", [
    ("en", "Number"), ("de", "Zahl"), ("es", "Número"),
    ("fr", "Nombre"), ("ru", "Число"), ("ar", "رقم"),
])
def test_finding_group_type_label_is_localized_and_does_not_leak_chinese(
        app, lang, label):
    i18n.set_language(lang)
    panel = ReviewPanel()
    panel.apply(_group_view())
    try:
        copy = panel._finding_group_copy(panel._items[0])
        assert label in copy
        assert "131" in copy
        assert not CJK.search(copy), copy
    finally:
        panel.close()
        panel.deleteLater()
        app.processEvents()


def test_finding_group_summary_keeps_default_chinese(app):
    panel = ReviewPanel()
    panel.apply(_group_view())
    try:
        copy = panel._finding_group_copy(panel._items[0])
        assert copy.startswith("数字组 131"), copy
        assert "出现 2 次" in copy and "影响 1 段" in copy
    finally:
        panel.close()
        panel.deleteLater()
        app.processEvents()


def test_group_headers_are_keyboard_focusable_and_announce_state(app):
    panel = ReviewPanel()
    panel.resize(980, 760)
    panel.apply(_view(_item(),
                      _item(id="finding:b", finding_id="b",
                            filter_group="suggested", severity="actionable",
                            severity_label="建议检查"),
                      group_counts={"must": 1, "suggested": 1,
                                    "reference": 0, "auto": 0}))
    panel.show()
    app.processEvents()
    try:
        header = panel._group_buttons["must"]
        assert header.focusPolicy() != Qt.FocusPolicy.NoFocus
        assert header.accessibleName() == header.text()
        assert header.accessibleDescription() == i18n.tr("已展开，按空格或回车收起")
        assert panel._expanded["must"] is True
        header.setFocus()
        app.processEvents()
        QTest.keyClick(header, Qt.Key.Key_Space)
        app.processEvents()
        assert panel._expanded["must"] is False
        header = panel._group_buttons["must"]
        assert header.accessibleDescription() == i18n.tr("已收起，按空格或回车展开")
    finally:
        panel.close()
        panel.deleteLater()
        app.processEvents()


def test_batch_unify_button_exposes_guidance_and_accessible_description(app):
    i18n.set_language("en")
    entities = [
        {"source": "Emily", "preferred_target": "艾米丽",
         "observed_targets": ["艾米丽", "艾米莉"], "occurrences": []},
        {"source": "Ella", "preferred_target": "埃拉",
         "observed_targets": ["埃拉", "艾拉"], "occurrences": []},
    ]
    panel = ReviewPanel()
    panel.apply(_view(entities=entities))
    try:
        assert not panel.batch_unify_button.isHidden()
        assert "2" in panel.batch_unify_button.text()
        guidance = panel.batch_unify_button.toolTip()
        assert guidance and "confirm" in guidance.lower()
        assert panel.batch_unify_button.accessibleDescription() == guidance
        assert not CJK.search(guidance)
    finally:
        panel.close()
        panel.deleteLater()
        app.processEvents()
