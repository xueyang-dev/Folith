"""#794/OC-269: consistency repair wired through the #484 operation layer.

Covers the GUI/CLI wiring and the operation journal for internally generated
candidates.  All fixtures are synthetic and temporary.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import core
from folith import models
from folith import operation_log
from folith import translation_candidates as candidates
from folith.application import operations
from folith.storage import job_repository as repo

ROOT = Path(__file__).resolve().parent.parent
STAMP = "2026-12-20T00:00:00+00:00"


@pytest.fixture()
def outputs(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    repo.invalidate_cache()
    yield tmp_path
    repo.invalidate_cache()


def _entry(source, target, *, entry_id="", status="locked"):
    entry = models.normalize_glossary_entry({
        "id": entry_id or "term-1", "source": source, "target": target,
        "preferred": target, "status": status, "behavior": "translate",
        "scope": "document", "forbidden": [],
    })
    return entry


def _seed_job(job_id="repair-wire"):
    state = core.new_job_state("repair.docx")
    pairs = [
        {"segment_uid": "uid-0", "source": "The iGhetti arrived at dawn.",
         "target": "iGhetti在黎明时到达。"},
        {"segment_uid": "uid-1", "source": "The iGhetti left.",
         "target": "伊盖蒂人离开了。"},
        {"segment_uid": "uid-2", "source": "The iGhetti sang.",
         "target": "iGhetti唱起歌来。"},
    ]
    state.update({
        "project_id": "proj-repair", "target_lang": "简体中文",
        "created_at": STAMP, "updated_at": STAMP,
        "paras": [pair["source"] for pair in pairs], "pairs": pairs,
        "p1_done": True, "p2_done": True,
        "glossary": [_entry("iGhetti", "伊盖蒂人", entry_id="term-ighetti")],
    })
    repo.save_job_state_atomic(job_id, state, output_dir=core.OUTPUT_DIR)
    return job_id


def _tree(root: Path) -> dict[str, str]:
    out = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if rel == ".locks" or rel.startswith(".locks/"):
            continue
        out[rel] = "dir" if path.is_dir() else hashlib.sha256(path.read_bytes()).hexdigest()
    return out


def _env(data_dir: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT) + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["FOLITH_DESKTOP_DATA_DIR"] = str(data_dir)
    env.pop("FOLITH_OUTPUT_DIR", None)
    return env


def test_repair_operations_require_confirmation_to_rewrite_and_journal(outputs):
    job_id = _seed_job()
    before = _tree(outputs)
    suggestions = operations.consistency_repair_suggestions(job_id)
    assert suggestions and suggestions[0]["source"] == "iGhetti"
    preview = operations.preview_consistency_repair(job_id, suggestions[0]["repair_id"])
    assert preview == suggestions[0]
    assert _tree(outputs) == before, "reading suggestions/preview must stay read-only"

    with pytest.raises(operations.ConfirmationRequiredError):
        operations.apply_consistency_repair(job_id, preview, [0], actor="tester")
    assert core.load_job_state(job_id)["pairs"][0]["target"] == "iGhetti在黎明时到达。"

    result = operations.apply_consistency_repair(
        job_id, preview, [0], actor="tester", confirmed=True)
    assert result["changed"] == 1 and result["indexes"] == [0]
    saved = core.load_job_state(job_id)
    assert saved["pairs"][0]["target"] == "伊盖蒂人在黎明时到达。"
    assert saved["pairs"][2]["target"] == "iGhetti唱起歌来。"
    entry = saved["operation_log"][-1]
    assert entry["operation"] == "consistency_repair"
    assert entry["permission"] == operations.Permission.DANGEROUS.value
    assert entry["origin"] == preview["repair_id"]
    assert entry["author"] == "tester"
    assert entry["created_count"] == 0 and entry["candidate_ids"] == []
    assert entry["schema_version"] == operation_log.OPERATION_LOG_VERSION


def test_cli_findings_shows_suggestions_and_propose_applies_selected_rows(outputs):
    job_id = _seed_job()
    from folith.application import cli_propose, cli_review

    before = _tree(outputs)
    found = cli_review.findings_view(job_id, outputs)
    assert found["suggestion_count"] == 1
    suggestion = found["repair_suggestions"][0]
    assert suggestion["repair_id"] == operations.consistency_repair_suggestions(job_id)[0]["repair_id"]
    assert _tree(outputs) == before

    preview = cli_propose.propose_repair(
        job_id, outputs, suggestion["repair_id"], selected="0", dry_run=True)
    assert preview["mode"] == "consistency_repair" and preview["dry_run"] is True
    assert preview["changed"] == 0
    assert [row["index"] for row in preview["would_change"]] == [0]
    assert _tree(outputs) == before

    applied = cli_propose.propose_repair(
        job_id, outputs, suggestion["repair_id"], selected="2")
    assert applied["changed"] == 1 and applied["indexes"] == [2]
    saved = core.load_job_state(job_id)
    assert saved["pairs"][0]["target"] == "iGhetti在黎明时到达。", "未选段不改"
    assert saved["pairs"][2]["target"] == "伊盖蒂人唱起歌来。"
    entry = saved["operation_log"][-1]
    assert entry["operation"] == "consistency_repair"
    assert entry["source"] == "cli"
    assert entry["permission"] == operations.Permission.DANGEROUS.value
    assert entry["origin"] == suggestion["repair_id"]


def test_cli_propose_repair_id_is_reachable_from_the_command_line(outputs):
    job_id = _seed_job()
    result = subprocess.run(
        [sys.executable, "-m", "folith.cli", "findings", job_id, "--json",
         "--data-dir", str(outputs)],
        cwd=str(ROOT), env=_env(outputs), capture_output=True, text=True,
        encoding="utf-8", check=False)
    assert result.returncode == 0, (result.stdout, result.stderr)
    payload = json.loads(result.stdout.strip())
    repair_id = payload["repair_suggestions"][0]["repair_id"]
    result = subprocess.run(
        [sys.executable, "-m", "folith.cli", "propose", job_id, "--repair-id",
         repair_id, "--segments", "0", "--dry-run", "--json",
         "--data-dir", str(outputs)],
        cwd=str(ROOT), env=_env(outputs), capture_output=True, text=True,
        encoding="utf-8", check=False)
    assert result.returncode == 0, (result.stdout, result.stderr)
    dry = json.loads(result.stdout.strip())
    assert dry["mode"] == "consistency_repair" and dry["dry_run"] is True
    assert dry["preview"]["repair_id"] == repair_id
    assert core.load_job_state(job_id)["pairs"][0]["target"] == "iGhetti在黎明时到达。"


def test_gui_workspace_repair_entries_delegate_through_operations(monkeypatch):
    calls: list[tuple[str, tuple, dict]] = []

    def spy(name, result):
        def _spy(*args, **kwargs):
            calls.append((name, args, kwargs))
            return result
        return _spy

    monkeypatch.setattr(operations, "consistency_repair_suggestions",
                        spy("consistency_repair_suggestions", [{"repair_id": "r1"}]))
    monkeypatch.setattr(operations, "preview_consistency_repair",
                        spy("preview_consistency_repair", {"repair_id": "r1"}))
    monkeypatch.setattr(operations, "apply_consistency_repair",
                        spy("apply_consistency_repair", {"changed": 1, "indexes": [0]}))
    from folith.application import workspace
    from folith.qt import adapter

    assert workspace.consistency_repair_suggestions("job-x") == [{"repair_id": "r1"}]
    assert workspace.preview_consistency_repair("job-x", "r1") == {"repair_id": "r1"}
    assert workspace.apply_consistency_repair("job-x", {"repair_id": "r1"}, [0]) == {
        "changed": 1, "indexes": [0]}
    assert [name for name, _args, _kwargs in calls] == [
        "consistency_repair_suggestions", "preview_consistency_repair",
        "apply_consistency_repair"]
    by_name = {name: kwargs for name, _args, kwargs in calls}
    assert all(item["source"] == operations.SOURCE_GUI for item in by_name.values())
    assert by_name["apply_consistency_repair"]["confirmed"] is True
    apply_args = next(args for name, args, _kwargs in calls
                      if name == "apply_consistency_repair")
    assert apply_args[1] == {"repair_id": "r1"} and apply_args[2] == [0]
    assert adapter.consistency_repair_suggestions is operations.consistency_repair_suggestions or \
        callable(adapter.consistency_repair_suggestions)


def test_retranslate_segments_journals_its_internal_candidate_write(outputs, monkeypatch):
    job_id = "retranslate-journal"
    state = core.new_job_state("retranslate.docx")
    source = "The squadron prepared for the long-range mission. " * 4
    state.update({
        "p1_done": True, "p2_done": True, "target_lang": "简体中文",
        "paras": [source],
        "pairs": [{"segment_uid": "uid-0", "source": source,
                   "target": "旧译文。", "target_provenance": "generated"}],
    })
    core.save_job_state(job_id, state)

    def llm(provider, api_key, model, system_prompt, user_prompt, temperature=0.1):
        if "专业翻译人员" in system_prompt:
            return json.dumps(["中队已经为远程任务做好了充分准备。"])
        return "[]"

    monkeypatch.setattr(core, "call_llm", llm)
    saved, created = core.retranslate_segments(
        job_id, [0], "DeepSeek", "k", "model", "简体中文", glossary=[])
    assert created == [0]
    entry = saved["operation_log"][-1]
    assert entry["operation"] == "retranslate_segments"
    assert entry["permission"] == operations.Permission.WRITE.value
    assert entry["source"] == operations.SOURCE_GUI
    assert entry["created_count"] == 1
    records = candidates.pending_records(saved)
    assert entry["candidate_ids"] == [records[0]["candidate_id"]]
    assert entry["changes"][0]["segment_uid"] == "uid-0"
    assert entry["schema_version"] == operation_log.OPERATION_LOG_VERSION
    assert entry["sequence"] == len(saved["operation_log"])


def test_stage_term_revision_journals_through_the_operation_layer(outputs):
    job_id = _seed_job()
    state = core.load_job_state(job_id)
    result = core.stage_term_revision(
        job_id, "iGhetti", "iGhetti", "伊盖蒂人", actor="tester")
    assert result["created"]
    saved = result["state"]
    entry = saved["operation_log"][-1]
    assert entry["operation"] == "stage_term_revision"
    assert entry["permission"] == operations.Permission.WRITE.value
    assert entry["author"] == "tester"
    assert entry["created_count"] == len(result["created"])
    assert saved["pairs"][0]["target"] == state["pairs"][0]["target"], \
        "staging stays candidate-only"


def test_review_panel_exposes_the_consistency_repair_entry():
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    _ = app
    from folith.qt.review_panel import ReviewPanel
    panel = ReviewPanel()
    try:
        panel.apply({"job_id": "job-x", "queue_items": []})
        seen = []
        panel.consistencyRepairRequested.connect(lambda: seen.append(True))
        assert panel.consistency_repair_action.isEnabled()
        assert panel.consistency_repair_action.toolTip()
        panel.consistency_repair_action.trigger()
        assert seen == [True]
    finally:
        panel.close()


def test_dialog_requires_explicit_segment_selection_and_show_helpers():
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    _ = app
    from folith.qt.consistency_repair_dialog import ConsistencyRepairDialog

    suggestion = {
        "repair_id": "cr-test", "kind": "glossary_consistency",
        "source": "iGhetti", "preferred_target": "伊盖蒂人",
        "observed_targets": ["iGhetti"], "usage": "",
        "segment_indexes": [0, 2],
        "changes": [
            {"index": 0, "uid": "uid-0", "source": "The iGhetti arrived at dawn.",
             "before": "iGhetti在黎明时到达。", "after": "伊盖蒂人在黎明时到达。"},
            {"index": 2, "uid": "uid-2", "source": "The iGhetti sang.",
             "before": "iGhetti唱起歌来。", "after": "伊盖蒂人唱起歌来。"},
        ],
        "protected": [], "manual": [], "summary": "", "finding_ids": [],
    }
    dialog = ConsistencyRepairDialog([suggestion])
    try:
        assert dialog.selected_repairs()[0]["selected"] == [0, 2]
        top = dialog.tree.topLevelItem(0)
        dialog.tree.expandItem(top)
        dialog._on_expanded(top)
        assert top.childCount() == 2
        from PySide6.QtCore import Qt
        child = top.child(0)
        child.setCheckState(0, Qt.CheckState.Unchecked)
        assert dialog.selected_repairs()[0]["selected"] == [2]
        dialog._select_none()
        assert dialog.selected_repairs() == []
        assert not dialog.apply_btn.isEnabled()
    finally:
        dialog.close()
        dialog.deleteLater()
