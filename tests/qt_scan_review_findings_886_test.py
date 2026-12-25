"""#886: scanned PDF review page displays findings stats consistent with state.findings (including 0)."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import fitz
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["FOLITH_QT_NONINTERACTIVE"] = "1"

pytest.importorskip("PySide6")
from PySide6.QtWidgets import QApplication, QLabel  # noqa: E402

from folith import delivery  # noqa: E402
from folith.application.review_view import review_workbench_view  # noqa: E402
from folith.qt import i18n, style  # noqa: E402
from folith.qt.review_panel import ReviewPanel  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    style.apply_theme(app, "light")
    return app


@pytest.fixture(autouse=True)
def _zh(qapp):
    i18n.set_language("zh-CN")
    yield
    i18n.set_language("zh-CN")


def _two_page_scanned_pdf_bytes() -> bytes:
    """Create a 2-page PDF with rasterized images only (zero text layer)."""
    with fitz.open() as src:
        page_images = []
        for idx in (1, 2):
            p = src.new_page(width=400, height=300)
            p.insert_text((36, 80), f"Scanned Page {idx} body text.", fontsize=14)
            page_images.append(p.get_pixmap(alpha=False).tobytes("png"))
    with fitz.open() as scanned:
        for img in page_images:
            p = scanned.new_page(width=400, height=300)
            p.insert_image(p.rect, stream=img)
        assert all(not page.get_text().strip() for page in scanned)
        return scanned.tobytes()


def _review_event(index: int, *, decision: str = "clean", skip_reason: str = "") -> dict:
    from folith.translation_core import fingerprint

    is_skip = decision == "skipped_low_risk"
    event = {
        "phase": "formal_review",
        "review_scope": "current_translation",
        "review_event_id": f"ev-{index}",
        "segment_ids": [index],
        "decision": decision,
        "freshness_status": "current",
        "stale_segment_ids": [],
        "completion_receipt": {
            "status": decision if is_skip else "completed",
            "reviewed_segment_ids": [] if is_skip else [index],
        },
        "translation_core": {
            "final_consumed_input_fingerprint": fingerprint({"segment": index, "version": "v1"}),
        },
    }
    if skip_reason:
        event["skip_reason"] = skip_reason
    return event


def _task_state(
    filename: str,
    findings: list[dict],
    *,
    scanned: bool,
    review_evidence: list[dict] | None = None,
    review_required: bool = True,
) -> dict:
    extraction = {
        "format": "pdf" if scanned else "markdown",
        "status": "complete",
        "ocr_used": scanned,
    }
    if scanned:
        extraction["semantic_source"] = "vlm"
        extraction["ocr"] = {"paragraph_count": 2, "paragraph_confidences": [0.62, 0.91]}
    if review_evidence is None:
        review_evidence = [_review_event(0), _review_event(1)]
    return {
        "job_id": "job-886-scan" if scanned else "job-886-md",
        "filename": filename,
        "source_lang": "English",
        "target_lang": "简体中文",
        "p1_done": True,
        "p2_done": True,
        "ocr_used": scanned,
        "translation_core_review_required": review_required,
        "extraction_report": extraction,
        "source_paras": ["Scanned Page 1 body text.", "Scanned Page 2 body text."],
        "source_paragraphs": ["Scanned Page 1 body text.", "Scanned Page 2 body text."],
        "paras": ["Scanned Page 1 body text.", "Scanned Page 2 body text."],
        "pairs": [
            {"source": "Scanned Page 1 body text.", "target": "扫描第一页正文。",
             "segment_uid": "u0", "review_status": "reviewed_clean", "reviewed": True},
            {"source": "Scanned Page 2 body text.", "target": "扫描第二页正文。",
             "segment_uid": "u1", "review_status": "reviewed_clean", "reviewed": True},
        ],
        "review_evidence": list(review_evidence),
        "human_actions": [],
        "findings": list(findings),
        # Deliberately stale review_stats to confirm counts come from state.findings (#880)
        "review_stats": {"blocking": 0, "actionable": 0, "informational": 0},
        "has_blocking": False,
    }


def _visible_panel_texts(panel: ReviewPanel) -> list[str]:
    return [
        lbl.text()
        for lbl in panel.findChildren(QLabel)
        if lbl.isVisible() and lbl.text().strip()
    ]


def test_scanned_pdf_review_page_matches_markdown_findings_stats(qapp):
    """Acceptance #1: scanned PDF review page displays the same findings stats as Markdown."""
    pdf_bytes = _two_page_scanned_pdf_bytes()
    with fitz.open(stream=pdf_bytes, filetype="pdf") as doc:
        assert len(doc) == 2 and all(not page.get_text().strip() for page in doc)

    findings = [
        {"finding_id": "f-1", "type": "check", "severity": "blocking", "segment_index": 0,
         "resolved": None, "reason": "识别不确定段待核对"},
        {"finding_id": "f-2", "type": "check", "severity": "actionable", "segment_index": 1,
         "resolved": None, "reason": "建议润色表达"},
        {"finding_id": "f-3", "type": "check", "severity": "informational", "segment_index": 1,
         "resolved": None, "reason": "参考注释"},
    ]
    scan_state = _task_state("scan_2p.pdf", findings, scanned=True)
    md_state = _task_state("doc.md", findings, scanned=False)
    assert delivery.unresolved_counts(scan_state) == {"blocking": 1, "actionable": 1, "informational": 1}

    scan_panel = ReviewPanel()
    md_panel = ReviewPanel()
    try:
        for panel, state in ((scan_panel, scan_state), (md_panel, md_state)):
            panel.resize(1100, 720)
            panel.show()
            panel.apply(review_workbench_view(state, state["job_id"]))
            qapp.processEvents()

        expected = "告警统计：3 条（阻断 1 · 建议 1 · 参考 1）"
        assert scan_panel.findings_summary.text() == expected
        assert md_panel.findings_summary.text() == expected
        assert scan_panel.findings_summary.isVisible()
        assert expected in _visible_panel_texts(scan_panel)
    finally:
        scan_panel.close()
        md_panel.close()


def test_scanned_pdf_review_page_explicitly_shows_zero_when_no_findings(qapp):
    """Acceptance #2: zero findings must explicitly show 0 instead of disappearing."""
    scan_state = _task_state("scan_clean.pdf", [], scanned=True)
    assert delivery.unresolved_counts(scan_state) == {"blocking": 0, "actionable": 0, "informational": 0}

    panel = ReviewPanel()
    try:
        panel.resize(1100, 720)
        panel.show()
        panel.apply(review_workbench_view(scan_state, scan_state["job_id"]))
        qapp.processEvents()

        expected = "告警统计：0 条（阻断 0 · 建议 0 · 参考 0）"
        assert panel.findings_summary.text() == expected
        visible = "\n".join(_visible_panel_texts(panel))
        assert expected in visible, visible
    finally:
        panel.close()


def test_empty_queue_with_unreceipted_state_findings_still_shows_real_count(qapp):
    """Even when queue_items is empty, state.findings counts still surface accurately (#880/#886)."""
    scan_state = _task_state(
        "scan_unreceipted.pdf",
        [
            {"finding_id": "f-legacy", "type": "review", "severity": "blocking",
             "segment_index": 0, "input_fingerprint": "stale-fp", "review_event_id": "missing-ev",
             "resolved": None, "reason": "未定位阻断项"},
        ],
        scanned=True,
    )
    assert delivery.unresolved_counts(scan_state) == {"blocking": 1, "actionable": 0, "informational": 0}

    panel = ReviewPanel()
    try:
        panel.resize(1100, 720)
        panel.show()
        panel.apply(review_workbench_view(scan_state, scan_state["job_id"]))
        qapp.processEvents()

        expected = "告警统计：1 条（阻断 1 · 建议 0 · 参考 0）"
        assert panel.findings_summary.text() == expected
        visible = "\n".join(_visible_panel_texts(panel))
        assert expected in visible, visible
    finally:
        panel.close()


def test_unreviewed_task_does_not_display_zero_findings(qapp):
    """Unreviewed task (not_run) must not display '告警统计：0 条' next to '尚未审校'."""
    state = _task_state("scan_unreviewed.pdf", [], scanned=True, review_evidence=[])
    view = review_workbench_view(state, state["job_id"])
    assert view["readiness"]["status"] == "not_run"

    panel = ReviewPanel()
    try:
        panel.resize(1100, 720)
        panel.show()
        panel.apply(view)
        qapp.processEvents()

        assert panel.findings_summary.text() == ""
        assert not panel.findings_summary.isVisible()
        visible = "\n".join(_visible_panel_texts(panel))
        assert "0 条" not in visible, visible
    finally:
        panel.close()


def test_partially_reviewed_task_hides_zero_but_shows_real_findings(qapp):
    """Partial review (missing or policy-skipped) hides 0 count, but still shows >0 findings."""
    for evidence, expected_status in (
        ([_review_event(0)], "missing"),
        ([_review_event(0), _review_event(1, decision="skipped_low_risk",
                                          skip_reason="clean_deterministic")], "current"),
    ):
        state = _task_state("scan_partial.pdf", [], scanned=True, review_evidence=evidence)
        view = review_workbench_view(state, state["job_id"])
        assert view["readiness"]["status"] == expected_status
        assert not view["readiness"]["coverage_complete"]

        panel = ReviewPanel()
        try:
            panel.resize(1100, 720)
            panel.show()
            panel.apply(view)
            qapp.processEvents()

            assert panel.findings_summary.text() == ""
            assert not panel.findings_summary.isVisible()
            visible = "\n".join(_visible_panel_texts(panel))
            assert "0 条" not in visible, visible
        finally:
            panel.close()

    # Partial review that already recorded an unresolved finding still reports the count.
    partial_with_finding = _task_state(
        "scan_partial_warn.pdf",
        [{"finding_id": "f-p1", "type": "check", "severity": "blocking", "segment_index": 0,
          "resolved": None, "reason": "识别漏字"}],
        scanned=True,
        review_evidence=[_review_event(0)],
    )
    panel = ReviewPanel()
    try:
        panel.resize(1100, 720)
        panel.show()
        panel.apply(review_workbench_view(partial_with_finding, partial_with_finding["job_id"]))
        qapp.processEvents()

        expected = "告警统计：1 条（阻断 1 · 建议 0 · 参考 0）"
        assert panel.findings_summary.text() == expected
        assert panel.findings_summary.isVisible()
    finally:
        panel.close()
