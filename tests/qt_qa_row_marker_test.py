"""#780: row-level QA warning marker in the workbench translation table.

The marker follows the review queue's attention rule: only unresolved
actionable/blocking findings; informational/resolved never count.  Both update
paths must apply it and notify only the affected rows.
"""
from __future__ import annotations

import time

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from folith.qt import adapter, qa_row_marker, style, views
from folith.qt.segment_table import SegmentTableModel
from folith.workbench_rows import WorkbenchRow


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    style.apply_theme(app, "light")
    yield app


def _row(index: int, target: str = "译文") -> WorkbenchRow:
    return WorkbenchRow(
        index=index, segment_uid=f"uid-{index}", source=f"Source {index}",
        target=target, status="pending_review", reviewed=False,
        human_edited=False, excluded=False)


def _state(findings=(), segments=6) -> dict:
    return {
        "filename": "qa.docx",
        "pairs": [{"source": f"Source {i}", "target": f"译文 {i}"}
                  for i in range(segments)],
        "paras": [f"Source {i}" for i in range(segments)],
        "findings": list(findings),
    }


def test_projection_counts_only_unresolved_actionable_and_blocking():
    findings = [
        {"segment_index": 1, "severity": "blocking"},
        {"segment_index": 1, "severity": "actionable"},
        {"segment_index": 2, "severity": "informational"},
        {"segment_index": 3, "severity": "blocking", "resolved": True},
        {"segment_index": 4, "severity": "informational", "resolved": False},
        {"segment_index": 5, "severity": "actionable", "resolved": True},
        {"segment_index": None, "severity": "blocking"},
    ]
    assert qa_row_marker.segment_qa_counts(findings) == {1: 2}


def test_model_marks_marker_description_and_header(qapp):
    model = SegmentTableModel(("序号", "原文", "译文"))
    rows = [_row(index) for index in range(4)]
    model.replace_rows("job", rows, {}, {})
    changed = model.set_qa_marks({1: 2, 3: 1})
    assert changed == [1, 3]
    assert "⚠ 2" in model.data(model.index(1, 0), Qt.ItemDataRole.DisplayRole)
    assert "⚠ 4" in model.data(model.index(3, 0), Qt.ItemDataRole.DisplayRole)
    assert model.data(model.index(0, 0), Qt.ItemDataRole.DisplayRole) == "1"
    description = model.headerData(1, Qt.Orientation.Vertical, Qt.ItemDataRole.AccessibleDescriptionRole)
    assert "有 QA 告警（2 项）" in description
    assert "有 QA 告警" in model.data(model.index(1, 0), Qt.ItemDataRole.AccessibleDescriptionRole)
    # glyph + words, not colour only; warning tone is the theme token
    color = model.data(model.index(1, 0), Qt.ItemDataRole.ForegroundRole)
    assert color.color() == style.qcolor(style.theme_module.tokens("light")["warning"])


def test_marker_updates_notify_only_affected_rows(qapp):
    model = SegmentTableModel(("序号", "原文", "译文"))
    model.replace_rows("job", [_row(index) for index in range(6)], {}, {})
    model.set_qa_marks({0: 1})
    emitted: list[tuple[int, int]] = []
    model.dataChanged.connect(lambda first, last, roles=None: emitted.append(
        (first.row(), last.row())))
    headers: list[tuple[int, int]] = []
    model.headerDataChanged.connect(lambda orientation, first, last: headers.append(
        (first, last)))
    changed = model.set_qa_marks({0: 1, 4: 2})
    assert changed == [4]
    assert emitted and all(first <= 4 <= last and first == 4 for first, last in emitted)
    assert headers == [(4, 4)]
    # a resolved/Informational-only change is a no-op
    assert model.set_qa_marks({0: 1}) == [4]
    assert model.set_qa_marks({0: 1}) == []


def test_incremental_projection_applies_qa_marks(qapp):
    state_a = _state(findings=[{"segment_index": 1, "severity": "actionable"}])
    view = views.WorkbenchView()
    try:
        view.apply("job-qa", state_a, adapter.segment_rows("job-qa", state_a), {}, [])
        model = view._segment_model
        assert "⚠" in model.data(model.index(1, 0), Qt.ItemDataRole.DisplayRole)
        state_b = dict(state_a)
        state_b["findings"] = [
            {"segment_index": 4, "severity": "blocking"},
            {"segment_index": 1, "severity": "actionable", "resolved": True},
        ]
        emitted: list[tuple[int, int]] = []
        model.dataChanged.connect(lambda first, last, roles=None: emitted.append(
            (first.row(), last.row())))
        view.apply_projection("job-qa", state_b, {}, [])
        assert "⚠ 5" in model.data(model.index(4, 0), Qt.ItemDataRole.DisplayRole)
        assert "⚠" not in model.data(model.index(1, 0), Qt.ItemDataRole.DisplayRole)
        assert emitted, "the incremental path must notify the changed rows"
        assert all(first in (1, 4) and last in (1, 4) for first, last in emitted)
    finally:
        view.deleteLater()


def test_full_snapshot_apply_notifies_changed_rows(qapp):
    state_a = _state(findings=[{"segment_index": 2, "severity": "blocking"}])
    view = views.WorkbenchView()
    try:
        view.apply("job-qa", state_a, adapter.segment_rows("job-qa", state_a), {}, [])
        state_b = dict(state_a)
        state_b["findings"] = [{"segment_index": 5, "severity": "actionable"}]
        emitted: list[tuple[int, int]] = []
        view._segment_model.dataChanged.connect(
            lambda first, last, roles=None: emitted.append((first.row(), last.row())))
        view.apply("job-qa", state_b, adapter.segment_rows("job-qa", state_b), {}, [])
        model = view._segment_model
        assert "⚠ 6" in model.data(model.index(5, 0), Qt.ItemDataRole.DisplayRole)
        assert "⚠" not in model.data(model.index(2, 0), Qt.ItemDataRole.DisplayRole)
        assert emitted, "full-snapshot path must notify the QA marker change"
        assert all(first in (2, 5) and last in (2, 5) for first, last in emitted)
    finally:
        view.deleteLater()


def test_ten_thousand_rows_incremental_marker_stays_fast(qapp):
    model = SegmentTableModel(("序号", "原文", "译文"))
    rows = [_row(index) for index in range(10_000)]
    model.replace_rows("job-10k", rows, {}, {})
    model.set_qa_marks({10: 1, 9000: 1})
    started = time.perf_counter()
    changed = model.set_qa_marks({5000: 2})
    elapsed = time.perf_counter() - started
    assert changed == [10, 5000, 9000]
    assert elapsed < 0.5, f"incremental QA marker took {elapsed:.3f}s on 10k rows"
    assert "⚠ 5001" in model.data(model.index(5000, 0), Qt.ItemDataRole.DisplayRole)


def test_marker_is_readable_in_both_themes(qapp):
    """The glyph always carries the meaning; the token keeps contrast in dark."""
    model = SegmentTableModel(("序号", "原文", "译文"))
    model.replace_rows("job", [_row(0), _row(1)], {}, {})
    style.apply_theme(qapp, "dark")
    try:
        model.refresh_appearance()
        model.set_qa_marks({0: 1})
        color = model.data(model.index(0, 0), Qt.ItemDataRole.ForegroundRole)
        tokens = style.theme_module.tokens("dark")
        assert color.color() == style.qcolor(tokens["warning"])
        assert "⚠ 1" in model.data(model.index(0, 0), Qt.ItemDataRole.DisplayRole)
        assert "有 QA 告警" in model.headerData(
            0, Qt.Orientation.Vertical, Qt.ItemDataRole.AccessibleDescriptionRole)
    finally:
        style.apply_theme(qapp, "light")


def test_appending_a_row_builds_its_header_description(qapp):
    """CX-131: appended rows are outside zip(previous, rows) and need describing."""
    model = SegmentTableModel(("序号", "原文", "译文"))
    model.replace_rows("job", [_row(index) for index in range(12)], {}, {})
    model.set_qa_marks({12: 1})          # count is known before the row exists
    headers: list[tuple[int, int]] = []
    model.headerDataChanged.connect(
        lambda orientation, first, last: headers.append((first, last)))
    moved, changed = model.replace_rows(
        "job", [_row(index) for index in range(13)], {}, {})
    assert moved is False and changed == []
    assert headers and any(first <= 12 <= last for first, last in headers), headers
    assert "⚠ 13" in model.data(model.index(12, 0), Qt.ItemDataRole.DisplayRole)
    assert "有 QA 告警（1 项）" in model.headerData(
        12, Qt.Orientation.Vertical, Qt.ItemDataRole.AccessibleDescriptionRole)


@pytest.fixture()
def full_poll_client(tmp_path, monkeypatch, qapp):
    """A real MainWindow with its own isolated stores (for the full poll path)."""
    import core

    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("FOLITH_DESKTOP_DATA_DIR", str(data_dir))
    monkeypatch.setenv("FOLITH_DESKTOP_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("FOLITH_OUTPUT_DIR", str(data_dir))
    monkeypatch.setenv("FOLITH_QT_SETTINGS_DIR", str(tmp_path / "settings"))
    monkeypatch.setattr(core, "OUTPUT_DIR", data_dir, raising=False)

    from folith.desktop import paths as desktop_paths
    from folith.qt import i18n as i18n_module
    from folith.qt import window as window_module

    i18n_module.set_language("zh-CN")
    paths = desktop_paths.resolve_paths()
    config = adapter.EngineConfig(
        provider="自定义中转站", model="stub-model", api_key="stub-key",
        base_url="", target_lang="简体中文", enable_review=True,
        enable_report=False, enable_understanding=False,
        enable_source_cleanup=False)
    window = window_module.MainWindow(config, paths, None)
    window.timer.stop()
    window.show()
    qapp.processEvents()
    try:
        yield {"window": window, "adapter": adapter, "core": core, "app": qapp}
    finally:
        from qt_workers import drain_job_workers
        window._closing_accepted = True
        window.close()
        drain_job_workers(core)


def test_full_poll_append_row_with_new_blocking_finding(full_poll_client):
    """CX-131 reproduction: `_poll_workbench_full()` appends row 13 + a finding."""
    client = full_poll_client
    core = client["core"]
    window = client["window"]
    app = client["app"]
    job_id = "qa-poll-append"
    state = core.new_job_state("poll.docx")
    state["pairs"] = [{"source": f"Source {index}", "target": f"译文 {index}"}
                      for index in range(12)]
    state["paras"] = [f"Source {index}" for index in range(12)]
    state["p1_done"] = True
    state["p2_done"] = True
    core.save_job_state(job_id, state)
    from folith.qt.selftest import open_job_and_wait
    open_job_and_wait(window, job_id)
    app.processEvents()

    state = core.load_job_state(job_id)
    state["pairs"].append({"source": "Source 12", "target": "译文 12"})
    state["paras"].append("Source 12")
    state["findings"] = [{"segment_index": 12, "severity": "blocking",
                          "type": "delivery_invariant", "reason": "译文疑似截断"}]
    core.save_job_state(job_id, state)

    window._poll_workbench_full(force=True)
    deadline = time.monotonic() + 10
    model = window.workbench._segment_model
    while time.monotonic() < deadline and model.rowCount() < 13:
        app.processEvents()
        time.sleep(0.02)
    assert model.rowCount() == 13
    assert "⚠ 13" in model.data(model.index(12, 0), Qt.ItemDataRole.DisplayRole)
    assert "有 QA 告警（1 项）" in model.headerData(
        12, Qt.Orientation.Vertical, Qt.ItemDataRole.AccessibleDescriptionRole)
