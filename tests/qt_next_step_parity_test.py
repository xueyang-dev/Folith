"""#940: one next-step decision for the task library, workbench and CLI."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["FOLITH_QT_NONINTERACTIVE"] = "1"

from PySide6.QtWidgets import QApplication  # noqa: E402

import core  # noqa: E402
from folith import task_overview, workbench_view, workspace_view  # noqa: E402
from folith.application import cli_review, inspection, read_models  # noqa: E402
from folith.application import delivery_precheck as precheck_module  # noqa: E402
from folith.qt import adapter, i18n, stage, views  # noqa: E402
from folith.storage import job_repository  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _save(data_dir: Path, job_id: str, *,
          review_required: bool = False,
          legacy_blocking: bool = False) -> dict:
    data_dir.mkdir(parents=True, exist_ok=True)
    old = core.OUTPUT_DIR
    core.OUTPUT_DIR = data_dir
    try:
        state = core.new_job_state("next-step.docx")
        state.update({
            "p1_done": True, "p2_done": True, "target_lang": "English",
            "paras": ["Source paragraph."],
            "pairs": [{"segment_uid": "seg-0",
                       "source": "Source paragraph.",
                       "target": "译文段落。"}],
            "translation_core_review_required": review_required,
            "findings": ([{
                "type": "check", "finding_id": "blocking-1",
                "severity": "blocking", "segment_index": 0,
                "summary": "需要处理的问题", "resolved": False,
            }] if legacy_blocking else []),
        })
        job_repository.save_job_state_atomic(job_id, state, output_dir=data_dir)
        return core.load_job_state(job_id)
    finally:
        core.OUTPUT_DIR = old


@pytest.mark.parametrize(("case", "target"), [
    ("awaiting_review", "review"),
    ("legacy_blocking", "review"),
    ("review_and_legacy", "review"),
    ("delivery_ready", "delivery"),
])
def test_task_library_workbench_and_cli_agree_on_the_next_step(
        app, tmp_path, case, target):
    data_dir = tmp_path / case
    job_id = f"parity-{case}"
    state = _save(
        data_dir, job_id,
        review_required=case in {"awaiting_review", "review_and_legacy"},
        legacy_blocking=case in {"legacy_blocking", "review_and_legacy"},
    )
    # CLI status + validate
    status = inspection.job_status_view(job_id, data_dir)
    validated = cli_review.validate_view(job_id, data_dir)
    assert status["next_action"] == validated["next_action"]
    assert status["next_action"] == f"gui:{job_id}/{target}"
    # GUI overview / workspace / stage + next_step payload
    overview = task_overview.derive_task_overview_state(state)
    workspace = workspace_view.project_workspace_state(state)
    preview = adapter.delivery_preview(job_id, state=state)
    review = workbench_view.review_workbench_view(state)
    staged = stage.stage_view(
        started=True, runtime={"status": "completed"}, state=state,
        review=review, delivery=preview, blocking=preview["blocking_count"])
    assert overview["next_step"]["target"] == target
    assert overview["primary_action"]["destination"] == target
    assert workspace["next_step"]["target"] == target
    assert workspace["next_action"]["target"] == target
    assert staged["next_step"]["target"] == target
    assert staged["action"]["target"] == ("deliver" if target == "delivery" else target)
    # Task library: both the continue CTA and the card expose the same target.
    summary = read_models.get_job(job_id, output_dir=data_dir)
    row = adapter._row_from_summary(summary)
    home = views.HomeView()
    try:
        home.set_projects([])
        home.set_rows([row])
        assert home.continue_button.property("nextTarget") == target
        assert home.continue_button.text() == i18n.tr(
            "继续审校" if target == "review" else "前往交付")
        opened = []
        home.openStepRequested.connect(
            lambda opened_job, page: opened.append((opened_job, page)))
        home.continue_button.click()
        assert opened == [(job_id, "review" if target == "review" else "deliver")]
        if job_id in home._cards:
            assert home._cards[job_id].property("nextTarget") == target
    finally:
        home.deleteLater()
        app.processEvents()


def test_gui_preview_and_cli_validate_share_the_delivery_precheck(
        app, tmp_path, monkeypatch):
    data_dir = tmp_path / "shared-validator"
    job_id = "shared-validator"
    state = _save(data_dir, job_id, legacy_blocking=True)
    calls = []
    original = precheck_module.delivery_precheck

    def spy(*args, **kwargs):
        calls.append((args, kwargs))
        return original(*args, **kwargs)

    monkeypatch.setattr(precheck_module, "delivery_precheck", spy)
    validated = cli_review.validate_view(job_id, data_dir)
    preview = adapter.delivery_preview(job_id, state=state)
    assert len(calls) >= 2
    assert validated["issues"] == preview["issues"]
    assert validated["blocking"] == preview["blocking"]
    assert validated["blocking_count"] == preview["blocking_count"]
    assert validated["can_deliver"] == preview["can_deliver"]
    assert validated["delivery"]["review_gate_required"] == preview["review_gate"]["required"]
    assert validated["delivery"]["review_gate_ready"] == preview["review_gate"]["ready"]
