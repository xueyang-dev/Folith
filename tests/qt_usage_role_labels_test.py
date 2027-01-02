"""Usage details must translate every internal stage name and hide unknown ids."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["FOLITH_QT_NONINTERACTIVE"] = "1"

pytest.importorskip("PySide6")
from PySide6.QtWidgets import QApplication, QLabel  # noqa: E402

from folith import task_usage  # noqa: E402
from folith.qt import adapter, i18n  # noqa: E402
from folith.qt.task_details_panel import TaskDetailsPanel  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def chinese():
    i18n.set_language("zh-CN")
    yield
    i18n.set_language("zh-CN")


def _entry(role, calls=1):
    return {"role": role, "calls": calls, "failures": 0,
            "tokens": {"prompt_tokens": {"total": 10, "calls_reported": calls,
                                         "calls_total": calls, "complete": True},
                       "completion_tokens": {"total": 5, "calls_reported": calls,
                                             "calls_total": calls, "complete": True}}}


def _report():
    roles = ["translation", "vision", "review", "auxiliary", "annotation",
             "concept_analysis", "targeted_final_review", "mystery_stage"]
    return {"available": True, "calls": len(roles), "successes": len(roles),
            "failures": 0, "tokens": {}, "by_role": [_entry(role) for role in roles],
            "by_model": [], "pricing": {"local": True}}


def test_usage_ledger_roles_use_catalog_labels_not_internal_ids():
    view = task_usage.usage_view({"calls": 2, "by_role": {
        "targeted_final_review": {"calls": 1, "total_tokens": 10},
        "mystery_stage": {"calls": 1, "total_tokens": 5},
    }})
    labels = {row["role"]: row["label"] for row in view["roles"]}
    assert labels["targeted_final_review"] == "定向终审"
    assert labels["mystery_stage"] == "其他阶段"


@pytest.mark.parametrize("language,expected", [
    ("zh-CN", ("定向终审", "其他阶段")),
    ("en", ("Targeted final review", "Other stage")),
    ("es", ("Revisión final dirigida", "Otra etapa")),
    ("ru", ("Целевая финальная проверка", "Другой этап")),
    ("ar", ("مراجعة نهائية موجّهة", "مرحلة أخرى")),
    ("fr", ("Révision finale ciblée", "Autre étape")),
    ("de", ("Gezielte Abschlussprüfung", "Andere Phase")),
])
def test_task_details_usage_rows_translate_every_stage(app, language, expected):
    group = adapter._cost_report_group(_report())
    assert group is not None
    labels = [label for label, _value in group["rows"]]
    assert "targeted_final_review" not in labels
    assert "mystery_stage" not in labels
    assert "定向终审" in labels and "其他阶段" in labels
    i18n.set_language(language)
    panel = TaskDetailsPanel()
    try:
        panel.apply([group], {}, "")
        texts = [label.text() for label in panel.findChildren(QLabel)]
        assert expected[0] in texts, (language, texts)
        assert expected[1] in texts, (language, texts)
        assert not any("targeted_final_review" in text or "mystery_stage" in text
                       for text in texts)
    finally:
        panel.deleteLater()
