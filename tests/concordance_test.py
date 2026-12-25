"""Acceptance tests for Issue #149: Concordance bilingual corpus search.

Criteria:
- Fixed corpus (TM + task pairs mixed) tests: keyword search, match set,
  origin annotations, sorting for both source and target directions;
- Zero model/LLM calls assertion;
- UI tests: toolbar entry and shortcut match platform_ui definition,
  navigation selects segment, insertion modifies editor only;
- Performance: >=50,000 corpus bounded response with recorded benchmark numbers.

Adapted from the original #214 draft: the workbench is a virtualized
``QTableView`` now, the panel renders theme-token highlights, and the rendered
result list is bounded (``RENDER_LIMIT``) while the engine still returns the
full hit set.
"""
from __future__ import annotations

import json
import os
import time
from typing import Any, Dict

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["FOLITH_QT_NONINTERACTIVE"] = "1"

import pytest
from PySide6.QtCore import QCoreApplication, Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import QApplication, QLabel

import core
from folith.concordance import ConcordanceItem, search_concordance
from folith.qt import adapter, platform_ui
from folith.qt.concordance_panel import RENDER_LIMIT, ConcordancePanel
from folith.qt.settings_pages import LOCAL_SHORTCUTS
from folith.qt.views import WorkbenchView


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _build_test_corpus() -> tuple[Dict[str, Any], Dict[str, Any]]:
    """Build a deterministic mixed corpus of project TM and task pairs."""
    tm: Dict[str, Any] = {}
    lang = "zh-CN"

    # TM Item 1: TMX import
    k1 = core.tm_put(tm, "Quantum decoherence in open systems",
                     "开放系统中的量子退相干", lang, origin="tmx_import")
    tm[k1]["updated_at"] = "2026-10-20 10:00:00"

    # TM Item 2: Reviewed from earlier task
    k2 = core.tm_put(tm, "Quantum entanglement represents non-local correlations",
                     "量子纠缠代表非局域关联", lang)
    tm[k2]["updated_at"] = "2026-10-22 14:30:00"

    # TM Item 3: Exact match candidate
    k3 = core.tm_put(tm, "Quantum error correction",
                     "量子纠错", lang)
    tm[k3]["updated_at"] = "2026-10-24 09:15:00"

    # Current Task state
    task_pairs = [
        {
            "source": "Introduction to Quantum Error Correction protocols.",
            "target": "量子纠错协议导论。",
            "reviewed": True,
            "review_status": "reviewed",
            "updated_at": "2026-10-25 08:00:00",
        },
        {
            "source": "Topological quantum computing relies on anyons.",
            "target": "拓扑量子计算依赖于任意子。",
            "reviewed": False,
            "review_status": "unreviewed",
            "updated_at": "2026-10-25 08:30:00",
        },
        {
            "source": "Classical algorithms cannot simulate quantum systems efficiently.",
            "target": "经典算法无法有效模拟量子系统。",
            "reviewed": True,
            "review_status": "reviewed",
            "updated_at": "2026-10-25 09:00:00",
        },
        {
            "source": "Quantum error correction",
            "target": "量子纠错（任务中）",
            "reviewed": True,
            "review_status": "reviewed",
            "updated_at": "2026-10-25 09:30:00",
        },
    ]

    state = {
        "job_id": "job-quantum-149",
        "task_name": "量子力学教程.pdf",
        "target_lang": lang,
        "project_id": "proj-quantum",
        "pairs": task_pairs,
    }

    return tm, state


def test_concordance_source_direction_search():
    """Given keyword in source direction, verify hits, highlights, origin, status and ranking."""
    tm, state = _build_test_corpus()

    # Search for "quantum error correction" (case-insensitive)
    results = search_concordance(
        "quantum error correction",
        direction="source",
        tm=tm,
        state=state,
        sort_by="relevance",
    )

    assert len(results) >= 3

    # Check the top hit: exact full match should score highest
    top = results[0]
    assert top.source == "Quantum error correction"
    assert top.direction == "source"
    assert len(top.source_highlights) == 1
    start, end = top.source_highlights[0]
    assert top.source[start:end].casefold() == "quantum error correction"

    # Check origins: TM import vs TM reviewed vs Task segment
    origins = {r.origin for r in results}
    origin_types = {r.origin_type for r in results}
    assert "项目 TM (审校入库)" in origins
    assert "量子力学教程.pdf #1" in origins
    assert "量子力学教程.pdf #4" in origins
    assert "tm_reviewed" in origin_types
    assert "task_pair" in origin_types

    # Check search for keyword that matches TMX import
    decoherence_results = search_concordance(
        "decoherence",
        direction="source",
        tm=tm,
        state=state,
    )
    assert len(decoherence_results) == 1
    hit = decoherence_results[0]
    assert hit.origin == "项目 TM (TMX 导入)"
    assert hit.origin_type == "tm_import"
    assert hit.reviewed is True
    assert hit.review_status == "reviewed"
    assert len(hit.source_highlights) == 1
    s, e = hit.source_highlights[0]
    assert hit.source[s:e].casefold() == "decoherence"


def test_concordance_target_direction_search():
    """Given keyword in target direction, verify hits, highlights, origin, status and ranking."""
    tm, state = _build_test_corpus()

    # Search in target for "量子纠错"
    results = search_concordance(
        "量子纠错",
        direction="target",
        tm=tm,
        state=state,
        sort_by="relevance",
    )

    assert len(results) >= 3
    # Check that all hits contain the keyword in target
    for item in results:
        assert item.direction == "target"
        assert len(item.target_highlights) >= 1
        for start, end in item.target_highlights:
            assert item.target[start:end] == "量子纠错"

    # Search for "任意子" (present only in unreviewed task pair)
    anyon_results = search_concordance(
        "任意子",
        direction="target",
        tm=tm,
        state=state,
    )
    assert len(anyon_results) == 1
    anyon_hit = anyon_results[0]
    assert anyon_hit.origin == "量子力学教程.pdf #2"
    assert anyon_hit.origin_type == "task_pair"
    assert anyon_hit.reviewed is False
    assert anyon_hit.review_status == "unreviewed"
    assert anyon_hit.segment_index == 1


def test_concordance_zero_model_calls(monkeypatch):
    """Assert zero model or network calls are made during search."""
    tm, state = _build_test_corpus()

    def _fail_on_call(*_args, **_kwargs):
        pytest.fail("Network or LLM call occurred during concordance search!")

    # Intercept potential LLM/API boundaries
    monkeypatch.setattr(core, "call_llm", _fail_on_call, raising=False)
    monkeypatch.setattr(core, "_call_gemini", _fail_on_call, raising=False)

    # Perform searches in both directions
    res1 = search_concordance("quantum", direction="source", tm=tm, state=state)
    res2 = search_concordance("量子", direction="target", tm=tm, state=state)

    assert len(res1) > 0
    assert len(res2) > 0


def test_concordance_sort_by_time():
    """Verify sorting by updated_at time descending."""
    tm, state = _build_test_corpus()

    results = search_concordance(
        "quantum",
        direction="source",
        tm=tm,
        state=state,
        sort_by="time",
    )

    assert len(results) >= 4
    # Ensure chronological order descending
    timestamps = [r.updated_at for r in results if r.updated_at]
    assert timestamps == sorted(timestamps, reverse=True)


def test_ui_shortcut_and_tooltip_consistency(app):
    """Verify entry and shortcut hint match platform_ui unified definition."""
    expected_shortcut = platform_ui.shortcut("concordance")
    expected_text = platform_ui.shortcut_text("concordance")

    assert expected_shortcut == QKeySequence("F3")
    assert expected_text == "F3"

    # Verify LOCAL_SHORTCUTS in settings contains the action
    shortcut_map = dict(LOCAL_SHORTCUTS)
    assert "concordance" in shortcut_map
    assert "语料检索" in shortcut_map["concordance"]

    # Verify WorkbenchView toolbar button and shortcut
    workbench = WorkbenchView()
    assert workbench.concordance_button is not None
    assert expected_text in workbench.concordance_button.toolTip()
    # #765：省略号只留给会打开对话框的动作；语料检索展开的是左栏面板。
    assert workbench.concordance_button.text() == "语料检索"
    assert workbench._concordance_shortcut.shortcut() == expected_shortcut
    workbench.deleteLater()


def test_ui_navigation_and_editor_insertion(app):
    """UI test: navigation locates segment; insertion changes editor only without modifying truth."""
    tm, state = _build_test_corpus()

    workbench = WorkbenchView()
    rows = adapter.segment_rows(state["job_id"], state=state)

    workbench.load(state["job_id"], adapter.EngineConfig(), state, rows, [])

    # 1. Test ConcordancePanel navigation
    workbench.set_concordance_open(True)
    assert workbench.concordance_open() is True
    panel = workbench.concordance_panel
    panel.set_context(state=state, tm=tm)
    panel.set_query("任意子", direction="target")
    panel.search(sync=True)

    items = panel.items()
    assert len(items) == 1
    assert items[0].segment_index == 1

    # Trigger navigateRequested signal
    panel.navigateRequested.emit(items[0].job_id, items[0].segment_index)
    assert workbench.current_index() == 1

    # 2. Test insertion into target editor
    # Currently segment 1 is selected; active editor is open
    initial_state_target = state["pairs"][1]["target"]

    inserted_snippet = "【已插入的测试译文】"
    panel.insertRequested.emit(inserted_snippet)

    # Assert: editor text contains the inserted text
    current_editor_text = workbench.target_edit.toPlainText()
    assert inserted_snippet in current_editor_text

    # Assert: state pairs truth is UNCHANGED (pure editor edit, no truth bypass)
    assert state["pairs"][1]["target"] == initial_state_target

    workbench.deleteLater()


def test_concordance_benchmark_50k_bounded_and_responsive(app):
    """Performance test: >=50,000 corpus bounded response and non-freezing."""
    # Synthesize 50,000 corpus items
    count = 50000
    tm: Dict[str, Any] = {}
    lang = "zh-CN"

    for i in range(count):
        tm[f"{lang}\u241fSegment {i} with specific technical terms and terminology."] = {
            "target": f"包含特定技术术语和术语表的第 {i} 段译文。",
            "reviewed": i % 2 == 0,
            "updated_at": f"2026-10-01 12:{i % 60:02d}:00",
        }

    # Best of three: a real slowdown hits every run, a busy CI runner only some.
    elapsed_ms = float("inf")
    for _ in range(3):
        t0 = time.perf_counter()
        results = search_concordance(
            "Segment 4999",
            direction="source",
            tm=tm,
            sort_by="relevance",
        )
        elapsed_ms = min(elapsed_ms, (time.perf_counter() - t0) * 1000)

    print(f"\n[Concordance Benchmark] Searched {count} items in {elapsed_ms:.2f} ms; hits={len(results)}")

    # Response must be bounded: 50,000 items in memory should finish well under 500 ms
    assert elapsed_ms < 500.0, f"Search took {elapsed_ms:.2f} ms (expected < 500 ms)"
    assert len(results) >= 1
    assert "Segment 4999" in results[0].source

    # Test ConcordancePanel async non-blocking behavior
    panel = ConcordancePanel()
    panel.set_context(tm=tm)
    panel.set_query("Segment 4999")
    # Async search submission does not freeze GUI
    panel.search(sync=False)
    # Drain worker pool
    assert panel._runner.wait_for_done(timeout_ms=5000) is True
    QCoreApplication.processEvents()
    assert len(panel.items()) >= 1
    panel.deleteLater()


def test_out_of_order_results_and_task_switch_are_ignored(app, monkeypatch):
    panel = ConcordancePanel()
    callbacks = []
    def queue(fn, *args, on_done, on_error, **kwargs):
        callbacks.append((fn, args, on_done, on_error))
    monkeypatch.setattr(panel._runner, "submit", queue)
    panel.set_context(state={"job_id": "old", "pairs": []}, tm={})
    panel.set_query("old")
    panel.search()
    panel.set_query("new")
    panel.search()
    callbacks[1][2]([ConcordanceItem(source="new result", target="x")])
    callbacks[0][2]([ConcordanceItem(source="old result", target="x")])
    assert panel.items()[0].source == "new result"
    panel.search()
    pending = callbacks[-1]
    panel.set_context(state={"job_id": "new job", "pairs": []}, tm={})
    pending[2]([ConcordanceItem(source="old task result", target="x")])
    assert not panel.items()
    assert pending[1][-1]["state"]["job_id"] == "old"
    panel.deleteLater()


def test_highlight_uses_the_theme_tokens():
    """高亮用主题 token（亮/暗各一套），不是写死的琥珀色。"""
    from folith.qt import style as style_module, theme as theme_module

    panel = ConcordancePanel()
    tokens = theme_module.tokens(style_module.current_theme())
    item = ConcordanceItem(source="Quantum error correction", target="量子纠错",
                           source_highlights=[(0, 7)])
    card = panel._create_result_card(item, tokens)
    texts = [child.text() for child in card.findChildren(QLabel)
             if child.textFormat() == Qt.TextFormat.RichText]
    html = "".join(texts)
    assert tokens["highlight-bg"] in html
    assert "Quantum" in html and "error correction" in html
    # 高亮只包住命中区间，不把整段染色。
    assert html.index(tokens["highlight-bg"]) < html.index("error correction")
    panel.deleteLater()


def test_rendered_results_are_bounded_but_the_count_is_complete():
    """命中很多时只渲染前 RENDER_LIMIT 条，状态行说清总数与显示数。"""
    from folith.qt.style import Card

    panel = ConcordancePanel()
    items = [ConcordanceItem(source=f"分段 {i}", target=f"第 {i} 段译文",
                             origin="当前任务 #1", origin_type="task_pair",
                             segment_index=i) for i in range(RENDER_LIMIT + 25)]
    panel._on_search_done(items, "分段")
    cards = [panel.results_layout.itemAt(i).widget()
             for i in range(panel.results_layout.count())]
    rendered = [card for card in cards if isinstance(card, Card)]
    assert len(rendered) == RENDER_LIMIT
    assert len(panel.items()) == RENDER_LIMIT + 25, "引擎的命中集合不被渲染上限裁掉"
    assert str(RENDER_LIMIT) in panel.status_label.text()
    assert str(RENDER_LIMIT + 25) in panel.status_label.text()
    panel.deleteLater()


def test_invalidating_an_in_flight_search_restores_the_idle_ui():
    """CX-81 blocker 3：在途检索期间切任务/改输入，按钮与状态行不能永久卡死。"""
    from folith.qt import i18n
    from folith.qt.concordance_panel import IDLE_HINT

    panel = ConcordancePanel()
    queued = []

    def queue(fn, *args, on_done, on_error, **kwargs):
        queued.append((fn, args, on_done, on_error))

    panel._runner.submit = queue
    panel.set_context(state={"job_id": "task-a", "pairs": []}, tm={})
    panel.set_query("quantum")
    panel.search()
    assert panel.search_button.isEnabled() is False
    assert panel.status_label.text() == i18n.tr('正在检索语料…')

    # The user switches task while the worker is still running.
    panel.set_context(state={"job_id": "task-b", "pairs": []}, tm={})
    assert panel.search_button.isEnabled() is True, "作废后按钮必须恢复可用"
    assert panel.status_label.text() == i18n.tr(IDLE_HINT)
    assert panel.items() == []

    # The stale worker then finishes: nothing is written and the UI stays idle.
    stale = queued[-1]
    stale[2]([ConcordanceItem(source="过期结果", target="x")])
    assert panel.items() == []
    assert panel.search_button.isEnabled() is True
    assert panel.status_label.text() == i18n.tr(IDLE_HINT)

    # Editing the query mid-flight has the same effect.
    panel.set_query("quantum error correction")
    panel.search()
    assert panel.search_button.isEnabled() is False
    panel.query_edit.setText("quantum e")
    assert panel.search_button.isEnabled() is True
    assert panel.status_label.text() == i18n.tr(IDLE_HINT)
    panel.deleteLater()


def test_more_than_the_limit_reports_the_true_total():
    """CX-81 blocker 4：命中 2,000 条时状态行不能只报 500。"""
    from folith import concordance as engine

    tm: Dict[str, Any] = {}
    for index in range(600):
        core.tm_put(tm, f"Quantum error correction note {index}",
                    f"量子纠错说明 {index}", "简体中文")
    report = engine.search_concordance_report(
        "quantum error correction", tm=tm,
        state={"job_id": "big", "target_lang": "简体中文"})
    assert report.total == 600, "引擎必须回报截断前的真实命中数"
    assert len(report.items) == 500
    assert report.truncated is True

    panel = ConcordancePanel()
    panel._on_search_done(report, "quantum error correction")
    status = panel.status_label.text()
    assert "600" in status, status
    assert panel.result_count() == 600
    assert len(panel.items()) == 500, "渲染用的是 limit 之内的命中"
    panel.deleteLater()

    # The list API keeps its old shape for CLI/tests.
    assert len(engine.search_concordance(
        "quantum error correction", tm=tm, state={"job_id": "big"})) == 500


def test_the_idle_hint_after_an_invalidated_search_is_translated():
    """E-10 / CX-83：英文界面上「检索失效」的恢复提示不能漏成中文。

    两条失效入口（切任务、改查询）都要走 `i18n.tr(IDLE_HINT)`；之前切任务那条
    直接显示 `IDLE_HINT` 原文，英文界面会冒出中文。
    """
    from folith.qt import i18n
    from folith.qt.concordance_panel import IDLE_HINT

    previous_language = i18n.language()
    i18n.set_language("en")
    panel = ConcordancePanel()
    try:
        english_hint = i18n.tr(IDLE_HINT)
        assert english_hint != IDLE_HINT, "英文目录必须有这条译文"

        def queue(fn, *args, on_done, on_error, **kwargs):
            pass

        panel._runner.submit = queue

        # 入口 1：在途检索期间切任务。
        panel.set_context(state={"job_id": "task-a", "pairs": []}, tm={})
        panel.set_query("quantum")
        panel.search()
        panel.set_context(state={"job_id": "task-b", "pairs": []}, tm={})
        assert panel.status_label.text() == english_hint
        assert panel.status_label.text() != IDLE_HINT

        # 入口 2：在途检索期间改查询。
        panel.set_query("quantum error correction")
        panel.search()
        panel.query_edit.setText("quantum e")
        assert panel.status_label.text() == english_hint

        # 清空查询走的是同一条提示，也必须是英文。
        panel.query_edit.setText("")
        panel.search()
        assert panel.status_label.text() == english_hint
    finally:
        panel.deleteLater()
        i18n.set_language(previous_language)


def _pair_state() -> Dict[str, Any]:
    return {
        "job_id": "job-warn",
        "target_lang": "zh-CN",
        "pairs": [{
            "source": "Quantum error correction",
            "target": "量子纠错",
            "reviewed": True,
        }],
    }


def test_corrupt_tm_file_is_a_visible_warning_and_search_continues(monkeypatch, tmp_path, app):
    """A damaged memory file must not look like an empty project TM."""
    from folith import concordance as engine

    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    (tmp_path / "translation_memory.json").write_bytes(b"{not json")
    report = engine.search_concordance_report("quantum", state=_pair_state())
    assert report.warnings, "损坏的 TM 必须出现在报告 warnings 里"
    assert engine.TM_UNREADABLE_WARNING in report.warnings[0]
    assert "translation_memory.json" in report.warnings[0]
    assert report.total == 1, "任务句对仍应可检索"
    assert report.items[0].origin_type == "task_pair"

    panel = ConcordancePanel()
    panel._on_search_done(report, "quantum")
    assert engine.TM_UNREADABLE_WARNING in panel.status_label.text()
    assert "1" in panel.status_label.text()
    panel.deleteLater()


@pytest.mark.parametrize("payload", [b"[]", b"\xff", b""])
def test_unreadable_tm_shapes_warn_instead_of_raising(monkeypatch, tmp_path, payload):
    from folith import concordance as engine

    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    (tmp_path / "translation_memory.json").write_bytes(payload)
    report = engine.search_concordance_report("quantum", state=_pair_state())
    assert report.warnings and engine.TM_UNREADABLE_WARNING in report.warnings[0]
    assert report.total == 1


def test_missing_or_caller_supplied_tm_does_not_warn(monkeypatch, tmp_path):
    from folith import concordance as engine

    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    missing = engine.search_concordance_report("quantum", state=_pair_state())
    assert missing.warnings == []
    assert missing.total == 1

    (tmp_path / "translation_memory.json").write_bytes(b"{not json")
    supplied = engine.search_concordance_report(
        "quantum", tm={}, state=_pair_state())
    assert supplied.warnings == []


def test_readable_tm_file_is_searched_without_a_warning(monkeypatch, tmp_path):
    from folith import concordance as engine

    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    memory: Dict[str, Any] = {}
    core.tm_put(memory, "Quantum memory entry", "量子记忆", "zh-CN")
    (tmp_path / "translation_memory.json").write_text(
        json.dumps(memory), encoding="utf-8")
    report = engine.search_concordance_report(
        "quantum memory", state={"target_lang": "zh-CN"})
    assert report.warnings == []
    assert report.total == 1
    assert report.items[0].origin_type == "tm_reviewed"


def test_healthy_nonempty_tm_is_parsed_once(monkeypatch, tmp_path):
    """A readable memory must not be opened and decoded a second time."""
    from folith import concordance as engine
    from folith.storage import json_codec

    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    memory: Dict[str, Any] = {}
    core.tm_put(memory, "Quantum memory entry", "量子记忆", "zh-CN")
    (tmp_path / "translation_memory.json").write_text(
        json.dumps(memory), encoding="utf-8")

    loads = {"n": 0}
    real_loads = json_codec.loads

    def counting_loads(payload, *, utf8_only=False):
        loads["n"] += 1
        return real_loads(payload, utf8_only=utf8_only)

    def probe_must_not_run(project_id=None):
        raise AssertionError("healthy non-empty TM must not be re-read")

    monkeypatch.setattr(json_codec, "loads", counting_loads)
    monkeypatch.setattr(engine, "_unreadable_tm_warning", probe_must_not_run)
    report = engine.search_concordance_report(
        "quantum memory", state={"target_lang": "zh-CN"})
    assert report.warnings == []
    assert report.total == 1
    assert report.items[0].origin_type == "tm_reviewed"
    assert loads["n"] == 1, "健康 TM 只应 json 解析一次，损坏探测不得再读盘"


def test_oserror_warning_does_not_leak_absolute_path(monkeypatch, tmp_path):
    """``OSError`` text includes ``filename``; the status line must not."""
    from folith import concordance as engine
    from folith.storage import atomic_file

    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    tm_file = tmp_path / "translation_memory.json"
    tm_file.write_bytes(b"{}")

    def denied(path, *args, **kwargs):
        raise OSError(13, "Permission denied", str(tm_file))

    monkeypatch.setattr(atomic_file, "read_shared_bytes", denied)
    report = engine.search_concordance_report("quantum", state=_pair_state())
    assert report.warnings
    warning = report.warnings[0]
    assert engine.TM_UNREADABLE_WARNING in warning
    assert tm_file.name in warning
    assert "Permission denied" in warning
    assert str(tmp_path) not in warning
    assert str(tm_file) not in warning


def test_attribute_error_on_readable_tm_still_propagates(monkeypatch, tmp_path):
    """AttributeError is a probe only for a non-object file, not a blanket catch."""
    from folith import concordance as engine

    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    (tmp_path / "translation_memory.json").write_text("{}", encoding="utf-8")

    def boom_load(project_id=None):
        raise AttributeError("tm loader bug")

    monkeypatch.setattr(core, "load_tm", boom_load)
    with pytest.raises(AttributeError, match="tm loader bug"):
        engine.search_concordance_report("quantum", state={"target_lang": "en"})


def test_unexpected_tm_errors_propagate(monkeypatch, tmp_path):
    """RuntimeError is a programming error and must not be swallowed."""
    from folith import concordance as engine

    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    (tmp_path / "translation_memory.json").write_text("{}", encoding="utf-8")

    def boom_load(project_id=None):
        raise RuntimeError("tm loader bug")

    monkeypatch.setattr(core, "load_tm", boom_load)
    with pytest.raises(RuntimeError, match="tm loader bug"):
        engine.search_concordance_report("quantum", state={"target_lang": "en"})

    from folith.engine import tm_store

    def boom_project(state):
        raise RuntimeError("project id bug")

    real_project = tm_store.tm_project_id
    monkeypatch.setattr(tm_store, "tm_project_id", boom_project)
    with pytest.raises(RuntimeError, match="project id bug"):
        engine.search_concordance_report("quantum", state={"target_lang": "en"})
    monkeypatch.setattr(tm_store, "tm_project_id", real_project)

    def boom_lang(state, fallback=None):
        raise RuntimeError("lang bug")

    monkeypatch.setattr(tm_store, "state_target_lang", boom_lang)
    with pytest.raises(RuntimeError, match="lang bug"):
        engine.search_concordance_report("quantum", state={"project_id": "kept-id"})


def test_resolve_shape_errors_fall_back_to_state_fields(monkeypatch, tmp_path):
    from folith import concordance as engine

    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)

    def bad_project(state):
        raise ValueError("bad project shape")

    def bad_lang(state, fallback=None):
        raise TypeError("bad language shape")

    monkeypatch.setattr("folith.engine.tm_store.tm_project_id", bad_project)
    monkeypatch.setattr("folith.engine.tm_store.state_target_lang", bad_lang)
    report = engine.search_concordance_report("quantum", state=_pair_state())
    assert report.total == 1
    assert report.warnings == []


def test_concordance_does_not_swallow_exception():
    from pathlib import Path
    text = (Path(__file__).resolve().parents[1] / "folith" / "concordance.py").read_text(
        encoding="utf-8")
    assert "except Exception" not in text
