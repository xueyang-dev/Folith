"""#479/OC-279: GUI report dialog, preview entry, background load and wording."""
from __future__ import annotations

import json
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402

from folith import i18n  # noqa: E402
from folith.qt import adapter  # noqa: E402
from folith.qt import consistency_report_dialog as report_dialog_module  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def _location(index, *, action="rewrite", reason="锁定术语残留原文"):
    return {
        "segment_index": index,
        "segment_number": index + 1,
        "segment_id": f"seg-job-{index:04d}",
        "section_id": f"ch{(index // 100) + 1}",
        "section_topic": "章节",
        "source": f"The iGhetti arrived {index}.",
        "target": f"iGhetti在黎明时到达。{index}",
        "before": f"iGhetti在黎明时到达。{index}",
        "after": f"伊盖蒂人在黎明时到达。{index}",
        "action": action,
        "reason": reason,
        "reason_code": "preview_rewrite" if action == "rewrite" else action,
        "variants": ["iGhetti"],
        "finding_ids": ["f-1"],
    }


def _conflict(conflict_id, *, repair_available, locations,
              severity="blocking"):
    return {
        "conflict_id": conflict_id,
        "kind": "glossary_consistency",
        "category": "terminology",
        "severity": severity,
        "source": "iGhetti",
        "preferred_target": "伊盖蒂人",
        "observed_targets": ["iGhetti"],
        "usage": "",
        "occurrence_count": len(locations),
        "repair_available": repair_available,
        "repair_id": "cr-repair-1" if repair_available else "",
        "changes_count": len(locations) if repair_available else 0,
        "protected_count": 0,
        "manual_count": 0,
        "reason": "锁定术语残留原文",
        "basis": "术语表要求使用首选译名「伊盖蒂人」。",
        "finding_ids": ["f-1"],
        "locations": locations,
    }


def _report(conflicts):
    return {
        "version": 1,
        "document_type": "consistency_report",
        "job_id": "job-report",
        "summary": {
            "total_conflicts": len(conflicts),
            "total_occupancies": 0,
            "total_occurrences": sum(item["occurrence_count"] for item in conflicts),
            "total_segments": sum(item["occurrence_count"] for item in conflicts),
            "repairable_conflicts": sum(1 for item in conflicts
                                        if item["repair_available"]),
            "unrepairable_conflicts": sum(1 for item in conflicts
                                          if not item["repair_available"]),
            "segment_count": 500,
            "by_severity": {"blocking": len(conflicts), "actionable": 0,
                            "informational": 0},
            "by_category": {"terminology": len(conflicts), "entity": 0},
            "by_kind": {"glossary_consistency": len(conflicts)},
        },
        "conflicts": conflicts,
    }


def test_report_dialog_shows_conflicts_lazily_and_previews_selected(
        qapp, monkeypatch):
    report = _report([
        _conflict("cf-repairable", repair_available=True,
                  locations=[_location(index) for index in range(250)]),
        _conflict("cf-manual", repair_available=False, severity="actionable",
                  locations=[_location(0, action="manual",
                                       reason="缺少可确定的旧译法")]),
    ])
    dialog = report_dialog_module.ConsistencyReportDialog(
        report, job_id="job-report")
    try:
        assert dialog.tree.columnCount() == 6
        assert "冲突 2 项" in dialog.summary_label.text()
        assert "可预览并统一 1 项" in dialog.summary_label.text()
        assert dialog.tree.topLevelItemCount() == 2
        first = dialog.tree.topLevelItem(0)
        second = dialog.tree.topLevelItem(1)
        assert first.text(0) == "必须处理"
        assert first.text(3) == "250 段"
        assert first.text(4) == "可预览并统一"
        assert second.text(4) == "需人工处理"

        dialog.tree.setCurrentItem(second)
        assert not dialog.preview_btn.isEnabled()
        dialog.tree.setCurrentItem(first)
        assert dialog.preview_btn.isEnabled()

        # Only a placeholder is created before expansion: a 10k-segment book
        # never creates thousands of child widgets on the UI thread.
        assert first.childCount() == 1
        dialog.tree.expandItem(first)
        dialog._on_expanded(first)
        assert first.childCount() == 201  # 200 bounded rows + explicit note
        assert "第 1 段" in first.child(0).text(1)
        assert "ch1" in first.child(0).text(1)
        assert first.child(0).text(0) == "可统一"
        assert "锁定术语残留原文" in first.child(0).text(5)
        assert "仅显示前 200 段" in first.child(200).text(1)

        dialog.tree.expandItem(second)
        dialog._on_expanded(second)
        assert second.childCount() == 1
        assert second.child(0).text(0) == "需人工确认"
        assert "缺少可确定的旧译法" in second.child(0).text(5)

        calls = []
        monkeypatch.setattr(
            "folith.qt.consistency_repair_dialog.open_consistency_repair_dialog",
            lambda host, **kwargs: calls.append((host, kwargs)))
        dialog.tree.setCurrentItem(first)
        dialog.preview_btn.click()
        assert len(calls) == 1
        _host, kwargs = calls[0]
        assert kwargs["repair_id"] == "cr-repair-1"
        assert kwargs["job_id"] == "job-report"
        assert callable(kwargs["on_applied"])
        assert "正在打开预览" in dialog.status_label.text()
    finally:
        dialog.close()
        dialog.deleteLater()


def test_report_dialog_exports_only_the_chosen_path(qapp, monkeypatch):
    report = _report([_conflict("cf-1", repair_available=True,
                                locations=[_location(0)])])
    dialog = report_dialog_module.ConsistencyReportDialog(
        report, job_id="job-report")
    try:
        chosen = "/tmp/user-chosen-report.md"
        monkeypatch.setattr(
            report_dialog_module.QFileDialog, "getSaveFileName",
            staticmethod(lambda *_args, **_kwargs: (chosen, "Markdown (*.md)")))
        imported = []

        def fake_export(job_id, path, format=None, report=None):
            imported.append((job_id, path, format, report))
            return path

        monkeypatch.setattr(adapter, "export_consistency_report", fake_export)
        dialog._choose_export("md")
        assert imported == [("job-report", chosen, "md", report)]
        assert chosen in dialog.status_label.text()

        def fail_export(*_args, **_kwargs):
            raise adapter.AdapterError("disk full")

        monkeypatch.setattr(adapter, "export_consistency_report", fail_export)
        from folith.qt import consistency_report_dialog as module

        monkeypatch.setattr(module.QMessageBox, "warning",
                            staticmethod(lambda *_args, **_kwargs: None))
        dialog._choose_export("json")
        assert "导出失败" in dialog.status_label.text()
        assert "disk full" in dialog.status_label.text()
    finally:
        dialog.close()
        dialog.deleteLater()


def test_open_report_dialog_uses_background_host_path(qapp, monkeypatch):
    report = _report([])
    calls = []

    def fake_view(job_id):
        calls.append(job_id)
        return report

    monkeypatch.setattr(adapter, "consistency_report_view", fake_view)
    opened = []
    runner_calls = []

    class Host:
        _current_job_id = "job-bg"

        def _run_with_busy(self, label, message, fn, *args, **kwargs):
            runner_calls.append((label, message, fn, args, kwargs))

    class FakeDialog:
        def __init__(self, result, job_id="", parent=None, host=None):
            opened.append((result, job_id, parent, host))

        def exec(self):
            return 0

        def deleteLater(self):
            return None

    monkeypatch.setattr(report_dialog_module, "ConsistencyReportDialog", FakeDialog)
    host = Host()
    report_dialog_module.open_consistency_report_dialog(host, "job-bg")
    assert calls == [], "report generation must be submitted, not run synchronously"
    assert len(runner_calls) == 1
    label, message, fn, args, kwargs = runner_calls[0]
    assert label == "全书一致性报告"
    assert message == "正在生成全书一致性报告…"
    assert args == ("job-bg",)
    assert kwargs["for_job"] == "job-bg"
    result = fn(*args)
    assert calls == ["job-bg"]
    kwargs["on_done"](result)
    assert opened == [(report, "job-bg", host, host)]
    # A result for a job the window has left is dropped.
    host._current_job_id = "job-other"
    kwargs["on_done"](result)
    assert len(opened) == 1


def test_terms_panel_exposes_the_report_entry(qapp, monkeypatch):
    from folith.qt.terms_panel import TermsPanel

    panel = TermsPanel()
    try:
        assert panel.consistency_report_button.text() == "全书一致性报告…"
        calls = []
        monkeypatch.setattr(
            "folith.qt.consistency_report_dialog.open_consistency_report_dialog",
            lambda host, job_id=None: calls.append((host, job_id)))
        panel._job_id = "job-panel"
        panel._open_consistency_report()
        assert calls == [(panel.window() or panel, "job-panel")]
    finally:
        panel.close()
        panel.deleteLater()


def test_open_repair_dialog_can_filter_to_one_report_conflict(monkeypatch):
    from folith.qt import consistency_repair_dialog as repair_module

    suggestions = [
        {"repair_id": "r1", "kind": "glossary_consistency", "source": "A",
         "preferred_target": "甲", "observed_targets": [], "usage": "",
         "segment_indexes": [], "changes": [], "protected": [], "manual": [],
         "summary": "", "finding_ids": []},
        {"repair_id": "r2", "kind": "glossary_consistency", "source": "B",
         "preferred_target": "乙", "observed_targets": [], "usage": "",
         "segment_indexes": [], "changes": [], "protected": [], "manual": [],
         "summary": "", "finding_ids": []},
    ]
    monkeypatch.setattr(repair_module, "_load_suggestions", lambda job_id: suggestions)
    seen = []

    class FakeSignal:
        def connect(self, _slot):
            return None

    class FakeDialog:
        def __init__(self, items, parent=None):
            seen.append(items)
            self.applyRequested = FakeSignal()

        def exec(self):
            return 0

        def deleteLater(self):
            return None

    monkeypatch.setattr(repair_module, "ConsistencyRepairDialog", FakeDialog)

    class Host:
        _current_job_id = "job-report"

        def _run_with_busy(self, label, message, fn, *args, **kwargs):
            self.label = label
            kwargs["on_done"](fn(*args))

        def refresh_workbench(self, **_kwargs):
            return None

    host = Host()
    repair_module.open_consistency_repair_dialog(
        host, repair_id="r2", job_id="job-report")
    assert [[item["repair_id"] for item in rows] for rows in seen] == [["r2"]]


NEW_UI_KEYS = (
    "全书一致性报告",
    "全书一致性报告…",
    "按严重度和出现次数汇总跨章节的术语与实体名冲突；展开查看段落定位与依据，仅在预览中确认后才会改写译文。",
    "预览并统一…",
    "冲突 {v0} 项 · 涉及段落 {v1} 段 · 可预览并统一 {v2} 项",
    "正在打开预览…",
    "正在刷新全书一致性报告…",
    "导出全书一致性报告",
    "正在生成全书一致性报告…",
    "严重度",
    "冲突（名称）",
    "出现段落",
    "回修状态",
    "展开查看段落定位与依据…",
    "未发现跨章节的术语或实体名冲突。",
    "仅显示前 {v0} 段，完整报告请导出查看。",
    "请选择一条可预览统一的一致性问题。",
    "已刷新全书一致性报告。",
    "无法读取全书一致性报告：{v0}",
    "可预览并统一",
    "需人工处理",
    "实体名",
    "可统一",
    "受保护，不自动修改",
    "需人工确认",
    "已记录冲突",
)


def test_report_ui_strings_are_translated_and_catalogs_stay_sorted():
    for code, _label in i18n.available_languages():
        catalog = json.loads(
            i18n.catalog_path("qt", code).read_text(encoding="utf-8"))
        missing = [key for key in NEW_UI_KEYS if key not in catalog]
        assert not missing, f"{code}: 缺全书一致性报告界面词条 {missing}"
        assert list(catalog) == sorted(catalog), f"{code}: 目录键未排序"
        if code != "zh-CN":
            untranslated = [key for key in NEW_UI_KEYS if catalog[key] == key]
            assert not untranslated, f"{code}: 未翻译 {untranslated}"
