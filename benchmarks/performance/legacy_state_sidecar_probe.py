"""Reproduce the downgrade limitation on the 0.8.5 candidate at 9462e0a8.

Run from the legacy checkout with that root in PYTHONPATH. The probe exclusively
uses the existing synthetic PDF fixture and its own temporary task store.
"""
from copy import deepcopy
import json
from pathlib import Path
import runpy
from tempfile import TemporaryDirectory

import core
from folith.epub import EpubExportError, build_translation_epub
from folith.storage import job_repository, state_journal

def verify():
    fixture = runpy.run_path("tests/epub_export_test.py")
    source, original = fixture["visual_pdf_state"]()
    document = original["extraction_report"]["document_ir"]

    core.save_job_state("control", deepcopy(original))
    control = core.load_job_state("control")
    assert control["extraction_report"]["document_ir"] == document
    book, report = build_translation_epub(control, source)
    fixture["validate_package"](book)
    assert report["image_count"] == 1
    print("legacy complete snapshot: IR matches, EPUB valid, 1 image")

    split = deepcopy(original)
    split["extraction_report"].pop("document_ir")
    split["extraction_report"]["document_ir_sidecar"] = "state-cold.json"
    core.save_job_state("split", split)
    sidecar = core.job_dir("split") / "state-cold.json"
    sidecar.write_text(json.dumps({"document_ir": document}, ensure_ascii=False), encoding="utf-8")
    loaded = core.load_job_state("split")
    assert loaded["pairs"] == control["pairs"]
    assert "document_ir" not in loaded["extraction_report"]
    try:
        build_translation_epub(loaded, source)
    except EpubExportError as exc:
        assert "缺少已识别正文的文档结构" in str(exc), str(exc)
        print(f"independent sidecar: legacy reads pairs but cannot export EPUB ({exc})")
    else:
        raise AssertionError("legacy unexpectedly exported EPUB")

    state_journal.append_mutation("split", {
        "schema": state_journal.JOURNAL_SCHEMA_VERSION,
        "seq": 1,
        "mutation": state_journal.MUTATION_TRANSLATION_BATCH,
        "offset": 0,
        "pairs": [],
        "set": {"extraction_report": control["extraction_report"]},
    })
    recovered = core.load_job_state("split")
    assert recovered["extraction_report"]["document_ir"] == document
    assert recovered["journal_cursor"] == 1
    book, _ = build_translation_epub(recovered, source)
    fixture["validate_package"](book)
    snapshot = job_repository.get_job_state_path("split")
    assert "document_ir" not in json.loads(snapshot.read_text())["extraction_report"]
    print("existing journal set: EPUB works when full IR is replayed; state.json alone lacks it")
    core.save_job_state("split", recovered)
    assert not state_journal.journal_path("split").exists()
    assert json.loads(snapshot.read_text())["extraction_report"]["document_ir"] == document
    print("legacy compaction: journal retires and full IR returns to state.json")


if __name__ == "__main__":
    with TemporaryDirectory(prefix="folith-legacy-sidecar-") as root:
        core.OUTPUT_DIR = Path(root)
        verify()
