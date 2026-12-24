"""Qt review page: flagged segments show their risk signals and weights (#471)."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")


@pytest.fixture(scope="module")
def qtbot_free_app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


@pytest.fixture()
def panel(qtbot_free_app):
    from folith.qt.review_panel import ReviewPanel

    return ReviewPanel()


def _risk_reasons(code="term_violation", weight=0.34):
    return [{
        "code": code,
        "label": "术语违例",
        "weight": weight,
        "detail": "1 finding(s)",
        "reason": f"「术语违例」触发审校风险（权重 {weight:.2f}）",
    }]


def _item():
    return {
        "id": "finding:risk", "kind": "finding", "filter_group": "pending",
        "priority": 2, "segment_index": 2, "segment_number": 3,
        "finding_id": "risk", "core_finding": False,
        "requires_human_confirmation": False, "decidable": True,
        "severity": "actionable", "severity_label": "建议处理",
        "title": "第 3 段 · 术语违例", "summary": "术语未使用首选译名",
        "suggested_target": "", "finding_type": "check",
        "risk": {"flagged": True, "score": 0.34, "reasons": _risk_reasons()},
    }


def _view():
    return {
        "queue_items": [_item()],
        "filter_counts": {"all": 1, "pending": 1},
        "readiness": {"label": "待审校", "detail": "有未处理项"},
        "segment_risk": {
            "threshold": 0.25, "flagged_count": 1, "scored_count": 1,
            "skipped_count": 0,
            "flagged": [{
                "segment_index": 2, "segment_id": 2, "score": 0.34,
                "flagged": True, "skipped": "", "reasons": _risk_reasons(),
            }],
        },
    }


def test_review_page_shows_risk_reasons_and_weights(panel):
    panel.apply(_view())
    assert panel.risk_hint.isVisibleTo(panel)
    # 这一行只说有几段；是哪几段、为什么，在悬停提示和读屏描述里。
    assert "审校风险提示" in panel.risk_hint.text()
    hint = panel.risk_hint.toolTip()
    assert "第 3 段" in hint
    assert "术语违例" in hint
    assert "0.34" in hint
    body = panel.evidence_body.toPlainText()
    assert "风险原因" in body
    assert "术语违例" in body
    assert "0.34" in body


def test_review_page_localizes_risk_reasons(panel):
    from folith.qt import i18n

    previous = i18n.language()
    try:
        i18n.set_language("en")
        panel.apply(_view())
        assert "Review risk" in panel.risk_hint.text()
        hint = panel.risk_hint.toolTip()
        assert "Terminology violation" in hint
        assert "weight 0.34" in hint
        body = panel.evidence_body.toPlainText()
        assert "Risk reasons" in body
        assert "Terminology violation" in body
    finally:
        i18n.set_language(previous)


def test_review_page_hides_risk_hint_without_signals(panel):
    view = _view()
    view["queue_items"] = []
    view["segment_risk"] = {
        "threshold": 0.25, "flagged_count": 0, "scored_count": 1,
        "skipped_count": 0, "flagged": [],
    }
    view["filter_counts"] = {"all": 0}
    panel.apply(view)
    assert not panel.risk_hint.isVisibleTo(panel)
    assert panel.risk_hint.text() == ""
