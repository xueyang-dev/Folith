"""Regression guards for old PDF tasks after extraction-rule changes."""
from __future__ import annotations

import fitz

import core
from folith import assets
from folith.qt import adapter


def _old_pdf() -> bytes:
    doc = fitz.open()
    page = doc.new_page(width=400, height=600)
    page.insert_text((50, 80), "Old body paragraph before the caption.", fontsize=11)
    page.insert_text((50, 100), "Old continuation after the caption.", fontsize=11)
    data = doc.tobytes()
    doc.close()
    return data


def _paragraph_state(filename: str = "old.pdf") -> dict:
    old_paras = [
        "Old body paragraph before the caption.",
        "Old continuation after the caption.",
    ]
    state = core.new_job_state(filename)
    state.update({
        "filename": filename,
        "target_lang": "简体中文",
        "p1_done": True,
        "p2_done": False,
        "source_paras": list(old_paras),
        "paras": list(old_paras),
        "source_cleanup_done": True,
        "segmentation": {
            "mode": "paragraph",
            "input_paragraph_count": 2,
            "split_paragraph_count": 0,
            "preserved_paragraph_count": 2,
            "output_segment_count": 2,
            "paragraph_ranges": [
                {"paragraph_index": i, "start": i, "end": i + 1, "separators": []}
                for i in range(2)
            ],
        },
        "pairs": [
            {
                "source": text, "target": f"旧译文{i + 1}。",
                "initial_target": f"旧译文{i + 1}。",
                "reviewed": True, "review_status": "reviewed",
                "segment_uid": f"old-seg-{i + 1}",
            }
            for i, text in enumerate(old_paras)
        ],
        "extraction_report": {"semantic_source": "native_pdf", "status": "complete"},
        "delivery_config": core.normalize_delivery_config({"deliver_plain_docx": True}),
    })
    return state


def _pipeline_kwargs() -> dict:
    return dict(
        provider="DeepSeek", api_key="offline", model="fixture",
        target_lang="简体中文", auto_term=False, enable_report=False,
        translation_theory="", user_glossary=[], enable_review=False,
        enable_annotate=False, use_tm=False, enable_understanding=False,
        enable_source_cleanup=False, delivery_config={"deliver_report": False},
    )


def test_old_pdf_task_resume_and_reexport_do_not_resegment(tmp_path, monkeypatch):
    from offline_provider import OfflineProvider

    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(core, "call_llm", OfflineProvider())
    job_id = "old-pdf-notes"
    old = _old_pdf()
    state = _paragraph_state()
    core.save_source(job_id, old)
    core.save_job_state(job_id, state)

    def no_extract(*_args, **_kwargs):
        raise AssertionError("old task must not re-extract source text")

    def no_resegment(*_args, **_kwargs):
        raise AssertionError("old task must not re-segment paragraphs")

    monkeypatch.setattr(core, "extract_document_paragraphs_with_report", no_extract)
    monkeypatch.setattr(core, "segment_source_paragraphs", no_resegment)

    resumed = core.run_job_pipeline(job_id, "old.pdf", None, **_pipeline_kwargs())
    assert resumed["paras"] == state["paras"]
    assert [pair["source"] for pair in resumed["pairs"]] == state["paras"]
    assert resumed["pairs"][0]["target"] == "旧译文1。"
    assert resumed["pairs"][1]["target"] == "旧译文2。"

    before_pairs = [dict(pair) for pair in core.load_job_state(job_id)["pairs"]]
    bundle = core.build_delivery_assets(job_id, core.load_job_state(job_id))
    assert "translation.docx" in bundle
    exported = assets.export_all(
        core.load_job_state(job_id), job_id, target_lang="简体中文",
        provider="DeepSeek", model="fixture", source_filename="old.pdf",
        source_bin=old,
    )
    assert "bilingual.jsonl" in exported
    after = core.load_job_state(job_id)
    assert after["paras"] == state["paras"]
    assert after["pairs"] == before_pairs


def test_old_pdf_task_source_update_keeps_old_translations_aligned(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    job_id = "old-pdf-update"
    old = _old_pdf()
    state = _paragraph_state()
    state.update(p1_done=True, p2_done=True, delivery_status="delivered")
    core.save_source(job_id, old)
    core.save_job_state(job_id, state)

    revised = fitz.open()
    page = revised.new_page(width=400, height=600)
    page.insert_text((50, 80), "Old body paragraph before the caption.", fontsize=11)
    page.insert_text((50, 100), "Revised continuation after the caption.", fontsize=11)
    revised_path = tmp_path / "revised.pdf"
    revised_path.write_bytes(revised.tobytes())
    revised.close()

    payload = adapter.prepare_source_update(job_id, str(revised_path))
    assert payload["context"]["paragraphs"] == [
        "Old body paragraph before the caption.",
        "Revised continuation after the caption.",
    ]
    from folith.source_update import Classification, Resolution

    for entry in payload["plan"].entries:
        if entry.classification == Classification.SUSPECTED_CHANGED:
            payload["plan"].resolve(entry.entry_id, Resolution.CONFIRM_RETRANSLATE)
    assert not payload["plan"].has_unresolved_suspected
    updated = adapter.execute_source_update(job_id, payload)
    assert updated["pairs"][0]["source"] == "Old body paragraph before the caption."
    assert updated["pairs"][0]["target"] == "旧译文1。"
    assert updated["pairs"][0]["reviewed"] is True
    assert updated["pairs"][1]["source"] == "Revised continuation after the caption."
    assert updated["pairs"][1]["target"] == "旧译文2。"
    assert updated["pairs"][1]["human_accepted"] is True
    assert updated["pairs"][1]["retranslation_required"] is True
    assert updated["pairs"][1]["previous_source"] == "Old continuation after the caption."
