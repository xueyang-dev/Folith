"""OC-332 / #944: chief-editor approval UI on the three shared surfaces.

Offscreen Qt tests drive the real MainWindow and real #1142 write operations:
the panel is a read-only projection of persisted state, and every decision goes
through ``operations`` (which delegates to ``book_bible_approval_ops``).
"""
from __future__ import annotations

# ruff: noqa: F811 - pytest fixtures imported from the window suite
import copy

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
    assert first["kind_label"] == "称谓规则"
    assert first["speaker"] == "周衡" and first["addressee"] == "林岚"
    assert "周衡 → 林岚" in first["parts"]
    assert first["scope"] == "chapter:7"
    assert first["evidence"][0]["segment_index"] == 1
    assert first["exceptions"] == ["segment:3 · 林小姐"]
    assert first["needs_verification"] is False
    second = view["proposals"][1]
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
    strip = window.home.approval_strip
    assert strip is not None
    assert not strip.isVisible()
    assert not [t for t in _visible_texts(window.home) if APPROVAL_LABEL in t]
    open_job_and_wait(window, job_id)
    banner = window.workbench.approval_banner
    assert banner is not None and not banner.isVisible()
    assert not [t for t in _visible_texts(window) if APPROVAL_LABEL in t]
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


def test_three_surfaces_show_pending_and_share_one_panel(client):
    window = client["window"]
    app = client["app"]
    job_id = _seed_approval_job(client, name="shared.docx")
    submitted = _submit(client, job_id, _proposals())
    assert submitted["changed"] is True

    window.show_home()
    window.refresh_home()
    app.processEvents()
    strip = window.home.approval_strip
    assert strip.isVisible()
    assert job_id in strip.buttons
    home_button = strip.buttons[job_id]
    assert APPROVAL_LABEL in home_button.text()
    assert "待核实" in home_button.text()
    home_button.click()
    app.processEvents()
    panel = window.approval_ui.panel
    assert panel is not None and panel.isVisible()
    assert panel.job_id == job_id
    assert len(panel.proposals) == 2
    assert len(panel.evidence_buttons) == 2
    texts = "\n".join(_visible_texts(panel))
    for expected in ("称谓规则", "双方", "周衡", "林岚", "范围", "chapter:7",
                     "证据", "待核实", "严格术语"):
        assert expected in texts, f"missing {expected!r} in panel: {texts}"

    open_job_and_wait(window, job_id)
    banner = window.workbench.approval_banner
    assert banner.isVisible()
    assert APPROVAL_LABEL in banner.button.text()
    assert window.workbench._approval_projection["visible"] is True
    banner.button.click()
    app.processEvents()
    assert window.approval_ui.panel is panel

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
    assert APPROVAL_LABEL in studio_button.text()
    studio_button.click()
    app.processEvents()
    assert window.approval_ui.panel is panel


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


def test_approve_from_task_library_opens_task_and_starts_once(client, monkeypatch):
    window = client["window"]
    app = client["app"]
    core = client["core"]
    job_id = _seed_approval_job(client, name="from-home.docx")
    _submit(client, job_id, _proposals(include_needs_verify=False))
    window.show_home()
    window.refresh_home()
    app.processEvents()
    strip = window.home.approval_strip
    assert strip.isVisible() and job_id in strip.buttons
    starts = []
    monkeypatch.setattr(window, "start_or_resume",
                        lambda: starts.append("started"))
    strip.buttons[job_id].click()
    app.processEvents()
    panel = window.approval_ui.panel
    assert panel is not None and panel.isVisible()
    panel.approve_button.click()
    app.processEvents()
    # The approved task is opened and started once through the existing path.
    assert _pump(app, lambda: len(starts) == 1, timeout=10.0)
    assert starts == ["started"]
    assert window._current_job_id == job_id
    wo = core.load_job_state(job_id)["book_bible_approval"]["work_order"]
    assert wo["status"] == "approved"
    assert wo["started_version"] == wo["version"]
    # Library entry disappears after approval.
    window.show_home()
    window.refresh_home()
    app.processEvents()
    assert not window.home.approval_strip.isVisible()
