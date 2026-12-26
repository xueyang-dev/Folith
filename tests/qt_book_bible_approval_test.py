"""OC-332 / #944: chief-editor approval UI on the two shared surfaces.

Offscreen Qt tests drive the real MainWindow and real #1142 write operations:
the panel is a read-only projection of persisted state, and every decision goes
through ``operations`` (which delegates to ``book_bible_approval_ops``).
"""
from __future__ import annotations

# ruff: noqa: F811 - pytest fixtures imported from the window suite
import copy
import ast
import json
from pathlib import Path

from qt_client_window_test import client, qt_app, _make_docx  # noqa: F401

from PySide6.QtWidgets import QPushButton, QLabel

from folith import book_bible_approval_state as approval_state
from folith.application import operations
from folith.qt import preferences
from folith.qt.book_bible_approval_panel import (
    APPROVAL_LABEL,
    approval_projection,
)
from folith.qt.selftest import open_job_and_wait


def _seed_approval_job(client, *, enabled=True, lock_glossary=False,
                       name="approval.docx"):
    core = client["core"]
    adapter = client["adapter"]
    tmp = client["tmp"]
    source = tmp / name
    source.write_bytes(_make_docx(["周衡称她为林小姐。", "第二段原文。"]))
    job_id = adapter.import_documents(
        [source], adapter.EngineConfig(target_lang="简体中文"))[0].job_id
    state = core.load_job_state(job_id) or {}
    state.update({
        "paras": ["周衡称她为林小姐。", "第二段原文。"],
        "pairs": [
            {"segment_uid": "seg-0", "source": "周衡称她为林小姐。",
             "target": "", "reviewed": False},
            {"segment_uid": "seg-1", "source": "第二段原文。",
             "target": "", "reviewed": False},
        ],
        "p1_done": True,
        "p2_done": False,
    })
    pipeline = dict(state.get("pipeline_config") or {})
    if enabled:
        pipeline["book_bible_approval_enabled"] = True
    else:
        pipeline.pop("book_bible_approval_enabled", None)
        pipeline.pop("book_bible_approval", None)
    state["pipeline_config"] = pipeline
    if lock_glossary:
        from folith import models
        locked = models.normalize_glossary_entry({
            "id": "locked-1", "source": "林岚", "target": "阿岚",
            "preferred": "阿岚", "behavior": "translate",
            "status": "locked", "scope": "document",
        })
        state["glossary"] = [locked]
        state["glossary_draft"] = [locked]
    core.save_job_state(job_id, state)
    return job_id


def _proposals(*, include_conflict=False, include_needs_verify=True):
    rows = [
        {
            "proposal_id": "p-address", "version": 1, "kind": "address_rule",
            "source": "林小姐", "aliases": ["林岚"], "target": "阿岚",
            "speaker": "周衡", "addressee": "林岚", "relation": None,
            "usage": "address", "scope": "chapter:7",
            "exceptions": [{"scope": "segment:3", "target": "林小姐"}],
            "evidence": [{
                "segment_uid": "seg-1", "quote": "周衡称她为林小姐。",
                "start": 4, "end": 7, "source_segment": 1,
            }],
            "inferred": True, "needs_verification": False,
            "origin": "model_extraction",
        },
        {
            "proposal_id": "p-term", "version": 1, "kind": "term",
            "source": "林小姐", "aliases": [], "target": "林岚",
            "usage": "address", "scope": "document",
            "evidence": [{
                "segment_uid": "seg-0", "quote": "周衡称她为林小姐。",
                "start": 0, "end": 3, "source_segment": 0,
            }],
            "inferred": True,
            "needs_verification": bool(include_needs_verify),
            "origin": "model_extraction",
        },
    ]
    if include_conflict:
        rows.append({
            "proposal_id": "p-conflict", "version": 1, "kind": "term",
            "source": "林岚", "aliases": [], "target": "小岚",
            "scope": "document",
            "evidence": [{
                "segment_uid": "seg-1", "quote": "周衡称她为林小姐。",
                "start": 0, "end": 2, "source_segment": 0,
            }],
            "inferred": True, "needs_verification": False,
            "origin": "model_extraction",
        })
    return rows


def _submit(client, job_id, proposals=None, **kwargs):
    return operations.submit_book_bible_approval(
        job_id, proposals if proposals is not None else _proposals(),
        actor="chief_editor", source=operations.SOURCE_CLI, **kwargs)


def _visible_texts(root):
    texts = []
    for cls in (QLabel, QPushButton):
        for widget in root.findChildren(cls):
            if widget.isVisible():
                text = widget.text() or ""
                if text:
                    texts.append(text)
    return texts


def _pump(app, predicate, timeout=3.0):
    import time
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    app.processEvents()
    return bool(predicate())


def test_projection_is_default_off_and_projects_every_proposal_field():
    state = {
        "pipeline_config": {},
        "paras": ["周衡称她为林小姐。"],
        "pairs": [{"segment_uid": "seg-0", "source": "周衡称她为林小姐。"}],
    }
    off = approval_projection(state)
    assert off["visible"] is False and off["proposals"] == []
    assert off["label"] == APPROVAL_LABEL

    state["pipeline_config"]["book_bible_approval_enabled"] = True
    probes = {
        "schema_version": approval_state.SCHEMA_VERSION,
        "seq": 1,
        "work_order": {
            "order_id": "bo-test", "version": 1,
            "status": "pending_approval",
            "proposal_ids": ["p-address", "p-term"],
            "proposal_hash": "hash", "source_signature": "sig",
            "strict_terms": {"glossary_draft_hash": "draft",
                             "included_entry_ids": ["term-1"],
                             "included_proposal_ids": ["p-address", "p-term"]},
        },
        "proposals": [
            {**_proposals()[0], "status": "pending_approval",
             "order_id": "bo-test", "order_version": 1},
            {**_proposals()[1], "status": "pending_approval",
             "order_id": "bo-test", "order_version": 1},
        ],
        "approved_rules": [],
    }
    state["book_bible_approval"] = approval_state.normalize_book_bible_approval(
        probes)
    view = approval_projection(state)
    assert view["visible"] is True and view["pending"] is True
    assert view["label"] == APPROVAL_LABEL
    assert view["count"] == 2 and view["needs_verification_count"] == 1
    first = view["proposals"][0]
    assert first["kind"] == "address_rule"
    assert first["kind_label"] == "称谓"
    assert first["speaker"] == "周衡" and first["addressee"] == "林岚"
    assert "周衡 → 林岚" in first["parts"]
    assert first["scope"] == "chapter:7"
    assert first["scope_label"] == "第 7 章"
    assert first["condition"] == (
        "周衡称呼林岚时 · 第 7 章 · 例外：第 4 段用「林小姐」")
    assert first["evidence"][0]["segment_index"] == 1
    assert first["exceptions"] == ["第 4 段用「林小姐」"]
    assert first["needs_verification"] is False
    second = view["proposals"][1]
    assert second["kind_label"] == "术语"
    assert second["scope_label"] == "全书"
    assert second["condition"] == "全书"
    assert second["needs_verification"] is True
    assert view["strict_terms"]["entry_count"] == 1
    # Feature-off hides even a pending work order.
    disabled = copy.deepcopy(state)
    disabled["pipeline_config"].pop("book_bible_approval_enabled")
    hidden = approval_projection(disabled)
    assert hidden["visible"] is False and hidden["proposals"] == []


def test_feature_off_hides_all_entries_and_never_opens_panel(client):
    window = client["window"]
    app = client["app"]
    job_id = _seed_approval_job(client, enabled=False, name="off.docx")
    _submit(client, job_id)
    window.show_home()
    window.refresh_home()
    app.processEvents()
    assert not hasattr(window.home, "approval_strip")
    assert not [t for t in _visible_texts(window.home) if APPROVAL_LABEL in t]
    open_job_and_wait(window, job_id)
    banner = window.workbench.approval_banner
    assert banner is not None and not banner.isVisible()
    assert banner.label.text() == "" and banner.button.text() == ""
    assert not [t for t in _visible_texts(window) if APPROVAL_LABEL in t]
    assert not [t for t in _visible_texts(window) if "开工前有" in t]
    assert window.approval_ui.open_panel(job_id) is None

    settings = preferences.settings()
    settings.setValue(preferences.WORKSPACE_KEY, "studio")
    window.show_home()
    open_job_and_wait(window, job_id)
    app.processEvents()
    studio = window.workbench.studio
    assert studio is not None
    button = getattr(studio, "approval_button", None)
    assert button is not None and not button.isVisible()
    assert not [t for t in _visible_texts(window) if APPROVAL_LABEL in t]
    assert window.approval_ui.panel is None


def test_feature_off_ui_writes_no_approval_data(client):
    window = client["window"]
    app = client["app"]
    core = client["core"]
    job_id = _seed_approval_job(client, enabled=False, name="off-nowrite.docx")
    before = core.load_job_state(job_id)
    assert before.get("book_bible_approval") is None
    pipeline = before.get("pipeline_config") or {}
    assert "book_bible_approval_enabled" not in pipeline
    assert "book_bible_approval" not in pipeline

    window.show_home()
    window.refresh_home()
    open_job_and_wait(window, job_id)
    app.processEvents()
    assert not [t for t in _visible_texts(window) if APPROVAL_LABEL in t]

    settings = preferences.settings()
    settings.setValue(preferences.WORKSPACE_KEY, "studio")
    window.show_home()
    open_job_and_wait(window, job_id)
    app.processEvents()
    assert not [t for t in _visible_texts(window) if APPROVAL_LABEL in t]

    after = core.load_job_state(job_id)
    assert after.get("book_bible_approval") is None
    after_pipeline = after.get("pipeline_config") or {}
    assert "book_bible_approval_enabled" not in after_pipeline
    assert "book_bible_approval" not in after_pipeline


def test_two_surfaces_show_pending_and_share_one_panel(client):
    window = client["window"]
    app = client["app"]
    job_id = _seed_approval_job(client, name="shared.docx")
    submitted = _submit(client, job_id, _proposals())
    assert submitted["changed"] is True

    window.show_home()
    window.refresh_home()
    app.processEvents()
    assert not hasattr(window.home, "approval_strip")
    assert not [t for t in _visible_texts(window.home) if APPROVAL_LABEL in t]
    open_job_and_wait(window, job_id)
    app.processEvents()
    banner = window.workbench.approval_banner
    assert banner.isVisible()
    assert banner.label.text() == (
        "开工前有 2 条译法需要你确认，其中 1 条证据不足")
    assert banner.button.text() == "查看"
    assert banner.button.property("kind") == "secondary"
    assert APPROVAL_LABEL not in banner.button.text()
    assert window.workbench._approval_projection["visible"] is True
    banner.button.click()
    app.processEvents()
    panel = window.approval_ui.panel
    assert panel is not None and panel.isVisible()
    assert panel.job_id == job_id
    assert len(panel.proposals) == 2
    assert len(panel.evidence_buttons) == 2
    assert panel.objectName() == "promptDialog"
    assert panel.title_label.text() == "开工前确认译法"
    assert panel.title_label.property("textRole") == "card-title"
    assert panel.subtitle_label.text() == "共 2 条，其中 1 条证据不足"
    order_id = panel.projection["order_id"]
    version = panel.projection["version"]
    assert order_id not in panel.title_label.text()
    assert order_id in panel.title_label.toolTip()
    assert f"v{version}" in panel.title_label.toolTip()
    texts = "\n".join(_visible_texts(panel))
    for expected in ("开工前确认译法", "共 2 条，其中 1 条证据不足",
                     "林小姐 → 阿岚", "称谓", "术语", "待核实",
                     "周衡称呼林岚时 · 第 7 章 · 例外：第 4 段用「林小姐」",
                     "全书", "也作：林岚",
                     "周衡称她为林小姐。", "第 2 段", "第 1 段"):
        assert expected in texts, f"missing {expected!r} in panel: {texts}"
    for forbidden in ("双方：", "原文：", "译法：", "范围：", "chapter:7",
                      "类型：", "证据：", "点击跳到该段", "严格术语",
                      "待总编审批", order_id):
        assert forbidden not in texts, f"unexpected {forbidden!r} in panel: {texts}"
    assert [button.text() for button in panel.evidence_buttons] == [
        "第 2 段", "第 1 段"]
    assert not panel.strict_label.isVisible()

    evidence_button = next(
        button for button in panel.evidence_buttons
        if button.property("segment_index") == 1)
    evidence_button.click()
    assert _pump(app, lambda: window.workbench.current_index() == 1)

    settings = preferences.settings()
    settings.setValue(preferences.WORKSPACE_KEY, "studio")
    window.show_home()
    open_job_and_wait(window, job_id)
    app.processEvents()
    studio = window.workbench.studio
    assert studio is not None and studio.isVisible()
    studio_button = getattr(studio, "approval_button", None)
    assert studio_button is not None and studio_button.isVisibleTo(studio)
    assert studio_button.text() == "确认译法"
    assert studio_button.property("kind") == "secondary"
    assert "开工前有 2 条译法需要你确认，其中 1 条证据不足" in (
        studio_button.toolTip())
    assert APPROVAL_LABEL not in studio_button.text()
    studio_button.click()
    app.processEvents()
    assert window.approval_ui.panel is panel


def test_panel_shows_strict_terms_only_when_present(client):
    window = client["window"]
    app = client["app"]
    job_id = _seed_approval_job(client, lock_glossary=True,
                                name="strict-terms.docx")
    _submit(client, job_id, _proposals())
    open_job_and_wait(window, job_id)
    app.processEvents()
    window.workbench.approval_banner.button.click()
    app.processEvents()
    panel = window.approval_ui.panel
    assert panel is not None and panel.isVisible()
    assert panel.projection["strict_terms"]["entry_count"] == 1
    assert panel.strict_label.isVisible()
    assert panel.strict_label.text() == "同时确认 1 条术语"


def test_approve_reports_conflicts_and_starts_exactly_once(client, monkeypatch):
    window = client["window"]
    app = client["app"]
    core = client["core"]
    job_id = _seed_approval_job(client, lock_glossary=True, name="conflict.docx")
    submitted = _submit(client, job_id, _proposals(include_conflict=True))
    open_job_and_wait(window, job_id)
    app.processEvents()
    starts = []
    monkeypatch.setattr(window, "start_or_resume",
                        lambda: starts.append("started"))
    window.workbench.approval_banner.button.click()
    app.processEvents()
    panel = window.approval_ui.panel
    assert panel is not None and panel.isVisible()
    assert panel.approve_button.isVisible()
    panel.approve_button.click()
    app.processEvents()
    assert starts == ["started"]
    result_text = panel.result_label.text()
    assert "已批准" in result_text
    conflicts_text = panel.conflicts_label.text()
    assert panel.conflicts_label.isVisible()
    assert "冲突" in conflicts_text and "跳过" in conflicts_text
    assert "林岚" in conflicts_text and "阿岚" in conflicts_text
    assert "小岚" in conflicts_text
    loaded = core.load_job_state(job_id)
    wo = loaded["book_bible_approval"]["work_order"]
    assert wo["status"] == "approved"
    assert wo["approved_version"] == submitted["version"]
    assert wo["started_version"] == submitted["version"]
    # Locked glossary survives the conflict; conflict proposal skipped.
    locked = [row for row in loaded["glossary"] if row["source"] == "林岚"]
    assert len(locked) == 1 and locked[0]["preferred"] == "阿岚"
    assert locked[0]["status"] == "locked"
    # A repeated approve is idempotent: no second freeze, no second start and
    # the displayed conflict report stays visible.
    actions_before = len([row for row in loaded.get("human_actions") or []
                          if row.get("action") == "book_bible_work_order_approved"])
    repeat = panel.approve()
    app.processEvents()
    assert repeat["changed"] is False and repeat["start_allowed"] is False
    assert repeat["reason"] == "already_started"
    assert starts == ["started"]
    assert "冲突" in panel.conflicts_label.text()
    reloaded = core.load_job_state(job_id)
    assert len([row for row in reloaded.get("human_actions") or []
                if row.get("action") == "book_bible_work_order_approved"]) \
        == actions_before
    assert reloaded["book_bible_approval"]["work_order"]["started_version"] \
        == submitted["version"]


def test_reject_whole_work_order_without_starting_or_freezing(client, monkeypatch):
    window = client["window"]
    app = client["app"]
    core = client["core"]
    job_id = _seed_approval_job(client, name="reject.docx")
    _submit(client, job_id, _proposals())
    before = core.load_job_state(job_id)
    open_job_and_wait(window, job_id)
    app.processEvents()
    starts = []
    monkeypatch.setattr(window, "start_or_resume",
                        lambda: starts.append("started"))
    window.workbench.approval_banner.button.click()
    app.processEvents()
    panel = window.approval_ui.panel
    assert panel is not None and panel.isVisible()
    panel.reject_button.click()
    app.processEvents()
    assert starts == []
    assert "拒绝" in panel.result_label.text()
    loaded = core.load_job_state(job_id)
    wo = loaded["book_bible_approval"]["work_order"]
    assert wo["status"] == "rejected"
    assert wo["approved_version"] is None and wo["started_version"] is None
    assert loaded.get("glossary_frozen") is None
    assert loaded["glossary"] == before["glossary"]
    assert loaded["book_bible_approval"]["approved_rules"] == []
    assert not [t for t in _visible_texts(window.workbench)
                if APPROVAL_LABEL in t and "工单" not in t]


def test_workbench_refresh_signal_replaces_method_wrappers(client):
    """All four refresh entries reach ``_render_runtime`` without setattr wrappers."""
    window = client["window"]
    app = client["app"]
    adapter = client["adapter"]
    core = client["core"]
    job_id = _seed_approval_job(client, name="signal-refresh.docx")
    open_job_and_wait(window, job_id)
    app.processEvents()
    bench = window.workbench
    controller = window.approval_ui
    for name in ("apply", "apply_projection", "apply_runtime", "apply_delta"):
        assert name not in vars(bench), f"{name} must not be a per-instance closure"
    assert not hasattr(controller, "_wrap_refresh")
    banner = bench.approval_banner
    assert not banner.isVisible()

    _submit(client, job_id)
    state = core.load_job_state(job_id)
    rows = adapter.segment_rows(job_id, state)
    runtime = adapter.runtime_view(job_id, state)
    snapshots = adapter.delivery_snapshots(job_id)
    calls: list[str] = []
    bench.runtimeRendered.connect(lambda: calls.append("rendered"))

    bench.apply_projection(job_id, state, runtime, snapshots)
    assert calls == ["rendered"]
    app.processEvents()
    assert banner.isVisible()
    assert banner.label.text() == (
        "开工前有 2 条译法需要你确认，其中 1 条证据不足")

    calls.clear()
    bench.apply(job_id, state, rows, runtime, snapshots,
                defer_projections=True)
    assert calls == ["rendered"]
    calls.clear()
    bench.apply_runtime(runtime)
    assert calls == ["rendered"]
    calls.clear()
    assert bench.apply_delta(job_id, [], [], runtime=runtime) is True
    assert calls == ["rendered"]
    calls.clear()
    bench.apply_runtime(runtime)
    assert calls == ["rendered"]


def test_controller_has_no_python_callback_during_teardown(client):
    from shiboken6 import delete, isValid

    from PySide6.QtCore import Signal
    from PySide6.QtWidgets import QWidget

    from folith.qt.book_bible_approval_panel import ApprovalUIController

    class _Bench(QWidget):
        runtimeRendered = Signal()

    app = client["app"]
    host = QWidget()
    bench = _Bench()
    controller = ApprovalUIController(host)
    calls: list[str] = []
    controller.sync_workbench = lambda *_args: calls.append("sync")
    controller.install_workbench(bench)
    bench.runtimeRendered.emit()
    assert calls == ["sync"]
    calls.clear()
    delete(bench)
    app.processEvents()
    assert calls == []
    assert not isValid(bench)
    delete(host)
    app.processEvents()


def test_module_tr_strings_exist_in_every_qt_catalog():
    root = Path(__file__).resolve().parents[1]
    path = root / "folith" / "qt" / "book_bible_approval_panel.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    strings: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(
            func, "id", "")
        if name not in ("tr", "tr_n", "tr_dynamic") or not node.args:
            continue
        first = node.args[0]
        if isinstance(first, ast.Constant) and isinstance(first.value, str):
            if first.value not in strings:
                strings.append(first.value)
    assert strings
    from folith.qt import i18n

    for code, _label in i18n.available_languages():
        catalog = json.loads(
            i18n.catalog_path("qt", code).read_text(encoding="utf-8"))
        missing = [text for text in strings if text not in catalog]
        assert not missing, f"{code}: {len(missing)} missing: {missing[:5]}"


def test_large_conflict_report_scrolls_without_moving_actions(qt_app):
    from folith.qt.book_bible_approval_panel import BookBibleApprovalPanel

    panel = BookBibleApprovalPanel()
    proposals = [dict(source=f"Name {i}", target="周恒") for i in range(35)]
    panel.set_view("book", dict(visible=True, count=len(proposals), proposals=proposals))
    panel.show()
    try:
        qt_app.processEvents()
        initial_height = panel.height()
        bar = panel.scroll.verticalScrollBar()
        bar.setValue(bar.maximum())
        panel._show_approved(dict(ok=True, changed=True, conflicts=[
            dict(entry_type="glossary", source=row["source"], existing_target="周衡",
                 proposed_target=row["target"]) for row in proposals]))
        qt_app.processEvents()
        assert panel.height() == initial_height
        assert bar.value() == 0 < bar.maximum()
        assert panel.result_label.visibleRegion().boundingRect() == panel.result_label.rect()
        assert "Name 34" in panel.conflicts_label.text()
        assert panel.close_button.visibleRegion().boundingRect() == panel.close_button.rect()
    finally:
        panel.close()


def test_small_window_grows_for_the_result_and_keeps_a_dragged_height(qt_app):
    from folith.qt.book_bible_approval_panel import BookBibleApprovalPanel

    panel = BookBibleApprovalPanel()
    proposal = dict(source="Name", target="周恒")
    conflict = dict(entry_type="glossary", source="Name", existing_target="周衡",
                    proposed_target="周恒")
    panel.set_view("book", dict(visible=True, count=1, proposals=[proposal]))
    panel.show()
    try:
        qt_app.processEvents()
        small = panel.height()
        assert small < 400
        panel._show_approved(dict(ok=True, changed=True, conflicts=[conflict]))
        qt_app.processEvents()
        assert small < panel.height() <= 620
        assert panel.scroll.verticalScrollBar().maximum() == 0

        panel.hide()
        panel.set_view("other", dict(visible=True, count=1, proposals=[proposal]))
        panel.show()
        qt_app.processEvents()
        assert panel.height() == small

        panel.resize(panel.width(), 500)
        panel.hide()
        panel.show()
        qt_app.processEvents()
        panel._show_approved(dict(ok=True, changed=True, conflicts=[conflict]))
        qt_app.processEvents()
        assert panel.height() == 500
    finally:
        panel.close()
