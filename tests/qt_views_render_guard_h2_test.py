"""H-2: the workbench render wall must not swallow programming errors into a blank page.

Expected data / IO / adapter failures are logged and shown on the panel that
failed. The next successful render of that slot hides the line. ``RuntimeError``
and other defects propagate, and the translation page stays up.
"""
from __future__ import annotations

import json
import logging
import os
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")

import core  # noqa: E402
from folith.qt import adapter, render_guard, views  # noqa: E402
from folith.storage.cold_state import ColdStateError  # noqa: E402


def _boom(exc: BaseException):
    def raise_it(*_args, **_kwargs):
        raise exc
    return raise_it


def _ok(value):
    def return_it(*_args, **_kwargs):
        return value
    return return_it


def _install(monkeypatch, mapping: dict) -> None:
    for name, fn in mapping.items():
        monkeypatch.setattr(adapter, name, fn)


def _banner_text(panel) -> str:
    banner = render_guard.placeholder(panel)
    assert banner is not None, type(panel).__name__
    assert not banner.isHidden()
    assert panel.layout().indexOf(banner) == 0
    # Visible as soon as this panel itself is shown, even if a parent drawer is closed.
    assert banner.isVisibleTo(panel)
    text = banner.text()
    assert render_guard.PLACEHOLDER_TEXT in text
    return text


def _banner_hidden(panel) -> None:
    banner = render_guard.placeholder(panel)
    assert banner is not None
    assert banner.isHidden()
    assert not banner.isVisibleTo(panel)


def _wait_activity(view, timeout: float = 5.0) -> None:
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if app is not None:
            app.processEvents()
        loader = getattr(view, "_activity_loader", None)
        if loader is None or not loader.busy:
            if app is not None:
                app.processEvents()
            return
        time.sleep(0.005)
    raise AssertionError("activity background read did not finish")


@pytest.fixture()
def bench(monkeypatch, tmp_path):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    view = views.WorkbenchView()
    view.set_academic_mode(True)
    view.job_id = "h2-render-guard"
    view.config = adapter.EngineConfig()
    view._state = {"filename": "note.docx", "pairs": [], "paras": []}
    view.show()
    view.show_page("translate")
    return view


def _open_details(view) -> None:
    view.details_popover.show()
    if not view.details_popover.isVisible():
        # Offscreen popups sometimes stay hidden; the render guard only checks
        # the Python-visible flag, which is what the workbench calls.
        view.details_popover.isVisible = lambda: True  # type: ignore[method-assign]


def _qa_index(view) -> int:
    return view.tabs.indexOf(view.qa_panel)


def _secret_oserror() -> OSError:
    exc = OSError(13, "Permission denied")
    exc.filename = "/tmp/folith-secret/source.bin"
    return exc


# One expected failure per entry inside L5456–5870 (the old BLE001 wall).
# The second mapping is the following successful render, which must clear the line.
_SPECS = (
    {
        "slot": "report",
        "panel": "report_panel",
        "reset": lambda view: setattr(view, "_report_key", ()),
        "call": lambda view: view._render_report(),
        "fail": {"report_view": _boom(ValueError("bad report"))},
        "ok": {"report_view": _ok({})},
        "show": True,
    },
    {
        "slot": "cases",
        "panel": "cases_panel",
        "reset": lambda view: setattr(view, "_cases_key", ()),
        "call": lambda view: view._render_cases(),
        "fail": {"case_views": _boom(KeyError("cases")), "translation_truth": _ok({})},
        "ok": {"case_views": _ok([]), "translation_truth": _ok({})},
    },
    {
        "slot": "qa",
        "panel": "qa_panel",
        "reset": lambda view: setattr(view, "_qa_key", ()),
        "call": lambda view: view._render_qa(),
        "fail": {"qa_view": _boom(TypeError("qa shape"))},
        "ok": {"qa_view": _ok({})},
    },
    {
        "slot": "qa-sync",
        "panel": "qa_panel",
        "reset": lambda view: None,
        "call": lambda view: view._tab_changed(_qa_index(view)),
        "fail": {"qa_view": _boom(ColdStateError("damaged snapshot"))},
        "ok": {"qa_view": _ok({"sync_needed": False})},
    },
    {
        "slot": "followup",
        "panel": "followup_panel",
        "reset": lambda view: setattr(view, "_followup_key", ()),
        "call": lambda view: view._render_followup(),
        "fail": {"followup_view": _boom(adapter.AdapterError("follow-up unreadable"))},
        "ok": {"followup_view": _ok({})},
    },
    {
        "slot": "details",
        "panel": "details_panel",
        "reset": lambda view: (
            setattr(view, "_details_key", ()), _open_details(view)),
        "call": lambda view: view._render_details(),
        "fail": {"task_details": _boom(ValueError("bad concurrency")), "run_facts": _ok({})},
        "ok": {"task_details": _ok([]), "run_facts": _ok({})},
    },
    {
        "slot": "details-facts",
        "panel": "details_panel",
        "reset": lambda view: (
            setattr(view, "_details_key", ()), _open_details(view)),
        "call": lambda view: view._render_details(),
        "fail": {"task_details": _ok([]), "run_facts": _boom(TypeError("bad ledger"))},
        "ok": {"task_details": _ok([]), "run_facts": _ok({})},
    },
    {
        "slot": "activity",
        "panel": "activity_panel",
        "reset": lambda view: view.activity_panel.set_rows([], signature=""),
        "call": lambda view: view._render_activity(),
        "fail": {"activity_events": _boom(
            UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte"))},
        "ok": {"activity_events": _ok([])},
    },
    {
        "slot": "terms",
        "panel": "terms_panel",
        "reset": lambda view: setattr(view, "_terms_key", ()),
        "call": lambda view: view._render_terms(),
        "fail": {"glossary_view": _boom(KeyError("glossary"))},
        "ok": {"glossary_view": _ok({})},
    },
    {
        "slot": "review",
        "panel": "review_panel",
        "reset": lambda view: setattr(view, "_review_key", ()),
        "call": lambda view: view._render_review(),
        "fail": {"review_queue": _boom(TypeError("review shape"))},
        "ok": {"review_queue": _ok({})},
    },
    {
        "slot": "pdf",
        "panel": "pdf_panel",
        "reset": lambda view: None,
        "call": lambda view: view._load_pdf(view.job_id),
        "fail": {
            "pdf_available": _boom(_secret_oserror()),
            "source_context_available": _ok(False),
        },
        "ok": {"pdf_available": _ok(False), "source_context_available": _ok(False)},
    },
    {
        "slot": "source",
        "panel": "source_panel",
        "reset": lambda view: None,
        "call": lambda view: view._load_pdf(view.job_id),
        "fail": {
            "pdf_available": _ok(False),
            "source_context_available": _boom(OSError(13, "Permission denied")),
        },
        "ok": {"pdf_available": _ok(False), "source_context_available": _ok(False)},
    },
)


def test_render_failures_are_the_data_io_and_adapter_set():
    assert OSError in render_guard.RENDER_FAILURES
    assert json.JSONDecodeError in render_guard.RENDER_FAILURES
    assert UnicodeDecodeError in render_guard.RENDER_FAILURES
    assert ValueError in render_guard.RENDER_FAILURES
    assert KeyError in render_guard.RENDER_FAILURES
    assert TypeError in render_guard.RENDER_FAILURES
    assert adapter.AdapterError in render_guard.RENDER_FAILURES
    assert ColdStateError in render_guard.RENDER_FAILURES
    assert RuntimeError not in render_guard.RENDER_FAILURES
    assert NameError not in render_guard.RENDER_FAILURES
    assert AttributeError not in render_guard.RENDER_FAILURES


def test_expected_failures_log_a_visible_line_and_the_next_success_clears_it(
        bench, monkeypatch, caplog):
    caplog.set_level(logging.WARNING, logger="folith.qt.render_guard")
    translate = bench.current_page_id()
    assert translate == "translate"
    for spec in _SPECS:
        caplog.clear()
        review_slot = spec["slot"] == "review"
        if review_slot:
            bench.show_page("review")
        spec["reset"](bench)
        _install(monkeypatch, spec["fail"])
        spec["call"](bench)
        if spec["slot"] == "activity":
            _wait_activity(bench)
        panel = getattr(bench, spec["panel"])
        text = _banner_text(panel)
        assert "/tmp/folith-secret" not in text
        messages = [record.getMessage() for record in caplog.records
                    if record.name == "folith.qt.render_guard"]
        assert any(spec["slot"] in message for message in messages), messages
        assert all("/tmp/folith-secret" not in message for message in messages)
        if not review_slot:
            assert bench.current_page_id() == "translate"
        assert bench.segment_list is not None
        if spec.get("show"):
            bench.show_page("report")
            assert render_guard.placeholder(panel).isVisible()
            bench.show_page("translate")
            assert bench.current_page_id() == "translate"
        # No cache reset here: a failed render must not stick its skip key.
        _install(monkeypatch, spec["ok"])
        spec["call"](bench)
        if spec["slot"] == "activity":
            _wait_activity(bench)
        _banner_hidden(panel)
        if review_slot:
            bench.show_page("translate")
            assert bench.current_page_id() == "translate"


def test_programming_errors_propagate_and_do_not_paint_a_placeholder(bench, monkeypatch):
    runtime = (
        ("report", lambda view: view._render_report(), {"report_view": _boom(RuntimeError("bug"))},
         lambda view: setattr(view, "_report_key", ())),
        ("review", lambda view: view._render_review(), {"review_queue": _boom(RuntimeError("bug"))},
         lambda view: setattr(view, "_review_key", ())),
        ("terms", lambda view: view._render_terms(), {"glossary_view": _boom(NameError("missing"))},
         lambda view: setattr(view, "_terms_key", ())),
        ("pdf", lambda view: view._load_pdf(view.job_id),
         {"pdf_available": _boom(RuntimeError("bug")), "source_context_available": _ok(False)},
         lambda view: None),
        ("followup", lambda view: view._render_followup(),
         {"followup_view": _boom(AttributeError("state"))},
         lambda view: setattr(view, "_followup_key", ())),
    )
    for slot, call, patches, reset in runtime:
        if slot == "review":
            bench.show_page("review")
        reset(bench)
        _install(monkeypatch, patches)
        with pytest.raises((RuntimeError, NameError, AttributeError)):
            call(bench)
        banner = render_guard.placeholder(getattr(bench, {
            "report": "report_panel",
            "review": "review_panel",
            "terms": "terms_panel",
            "pdf": "pdf_panel",
            "followup": "followup_panel",
        }[slot]))
        assert banner is None or banner.isHidden()
        if slot == "review":
            bench.show_page("translate")
        assert bench.current_page_id() == "translate"


def test_the_render_region_no_longer_swallows_exception():
    text = (ROOT / "folith" / "qt" / "views.py").read_text(encoding="utf-8")
    start = text.index("    def _render_report")
    end = text.index("    def show_source_location")
    region = text[start:end]
    assert "# noqa: BLE001" not in region
    assert "except Exception" not in region
    for name in (
            "_render_report", "_render_cases", "_render_qa", "_tab_changed",
            "_render_followup", "_render_details", "_render_activity",
            "_render_terms", "_render_review", "_load_pdf"):
        assert f"def {name}" in region
