"""P0 regressions for the 2026-12-10 QA findings."""
from __future__ import annotations

import io
import os
import sys
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["FOLITH_QT_NONINTERACTIVE"] = "1"
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import core  # noqa: E402
from folith.application.settings import SettingsSources, resolve_effective_settings  # noqa: E402


@pytest.fixture()
def data_env(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("FOLITH_OUTPUT_DIR", str(data_dir))
    monkeypatch.setenv("FOLITH_QT_SETTINGS_DIR", str(tmp_path / "settings"))
    monkeypatch.setattr(core, "OUTPUT_DIR", data_dir, raising=False)
    return data_dir


def _make_docx(texts) -> bytes:
    from docx import Document

    buffer = io.BytesIO()
    document = Document()
    for text in texts:
        document.add_paragraph(text)
    document.save(buffer)
    return buffer.getvalue()


def test_ui_must_fix_count_comes_from_unresolved_findings():
    from folith import delivery
    from folith.workbench_view import review_workbench_view

    findings = [
        {"type": "glossary_stale", "severity": "blocking", "segment_index": 3,
         "resolved": None, "reason": "冻结术语表已变更"},
        {"type": "terminology_consistency", "severity": "blocking", "segment_index": 7,
         "resolved": None, "reason": "锁定术语未使用首选译名"},
    ]
    findings += [
        {"type": "check", "severity": "actionable", "segment_index": i,
         "resolved": None, "reason": "suggestion"}
        for i in range(8)
    ]
    state = {
        "findings": findings,
        "pairs": [{"source": f"s{i}", "target": "t"} for i in range(20)],
        "review_stats": {"blocking": 0, "actionable": 0, "informational": 0},
        "has_blocking": False,
    }
    counts = delivery.unresolved_counts(state)
    assert counts["blocking"] == 2
    assert counts["actionable"] == 8
    view = review_workbench_view(state)
    assert view["queue_counts"]["blocking"] == 2
    assert view["progress"]["blocking"] == 2
    assert view["group_counts"]["must"] >= 2

    # Resolving one blocking finding must drop the count everywhere.
    state["findings"][0]["resolved"] = True
    assert delivery.unresolved_counts(state)["blocking"] == 1
    assert review_workbench_view(state)["queue_counts"]["blocking"] == 1


def test_resolve_one_blocking_then_manifest_matches(data_env):
    from folith import assets, delivery

    job_id = "manifest-count"
    findings = [
        {"finding_id": "f-b1", "type": "glossary_stale", "severity": "blocking",
         "segment_index": 3, "resolved": None, "reason": "blocking one"},
        {"finding_id": "f-b2", "type": "terminology_consistency", "severity": "blocking",
         "segment_index": 7, "resolved": None, "reason": "blocking two"},
    ] + [
        {"finding_id": f"f-a{i}", "type": "check", "severity": "actionable",
         "segment_index": i, "resolved": None, "reason": "suggestion"}
        for i in range(8)
    ]
    state = {
        "job_id": job_id, "filename": "sample.docx", "target_lang": "简体中文",
        "findings": findings,
        "pairs": [{"source": f"s{i}", "target": "t", "segment_uid": f"u{i}"} for i in range(20)],
        "review_stats": {"blocking": 2, "actionable": 8, "informational": 0,
                         "reviewed_segments": 0, "total_segments": 20},
        "has_blocking": True, "p2_done": True, "delivery_status": "review_required",
        "delivery_config": {},
    }
    core.save_job_state(job_id, state)
    core.mark_findings_resolved(job_id, ["f-b1"], "human_fixed")
    state = core.load_job_state(job_id)
    manifest = assets.build_delivery_manifest(state, job_id, target_lang="简体中文")
    assert manifest["blocking"] == 1
    assert assets.validate_manifest(manifest, state) == []
