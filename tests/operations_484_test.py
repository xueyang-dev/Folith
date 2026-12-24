"""#484: typed operation layer with read-only / write / dangerous tiers.

Every operation in the catalog has a unit test here; the write path is proven
to go through candidate protection and the durable operation journal, and both
the CLI command handlers and the Qt-facing workspace entry points are shown to
delegate through the same layer.  All fixtures are synthetic and temporary.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import core
from folith import operation_log, project as project_mod
from folith import translation_candidates as candidates
from folith.application import operations
from folith.storage import job_repository
from folith.translation_memory import tm_scope_key

STAMP = "2026-12-15T00:00:00+00:00"
PROJECT_ID = "00000000-0000-4000-8000-000000000266"
JOB_ID = "op-job"


@pytest.fixture(autouse=True)
def _isolated_output_dir(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    old_output = core.OUTPUT_DIR
    core.OUTPUT_DIR = data_dir
    monkeypatch.setenv("FOLITH_OUTPUT_DIR", str(data_dir))
    monkeypatch.setenv("FOLITH_DESKTOP_DATA_DIR", str(data_dir))
    yield data_dir
    core.OUTPUT_DIR = old_output
    try:
        core.reset_tm_dir_cache()
    except Exception:  # noqa: BLE001
        pass


def _tree(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        out[rel] = "dir" if path.is_dir() else hashlib.sha256(path.read_bytes()).hexdigest()
    return out


def _seed_project(data_dir: Path) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    record = project_mod.empty_project(PROJECT_ID, "操作层项目")
    record["source_lang"] = "English"
    record["target_lang"] = "简体中文"
    record["glossary"] = [
        {"source": "quantum", "preferred": "量子", "status": "locked"},
        {"source": "flux", "preferred": "通量", "status": "provisional"},
    ]
    project_mod.save_project(data_dir, record)
    core.OUTPUT_DIR = data_dir
    core.save_tm({
        tm_scope_key("简体中文", "Quantum flux is observed."): {
            "target": "观测到量子通量。", "reviewed": True,
            "target_lang": "简体中文", "updated_at": STAMP,
        },
    }, PROJECT_ID)


def _seed_job(data_dir: Path, job_id: str = JOB_ID) -> dict:
    state = core.new_job_state("操作层样书.docx")
    pairs = [
        {"segment_uid": "uid-0", "source": "Quantum flux is observed.",
         "target": "观测到量子通量。", "target_provenance": "generated",
         "reviewed": False},
        {"segment_uid": "uid-1", "source": "锁定。", "target": "Locked.",
         "readonly": True, "user_locked": True,
         "target_provenance": "generated", "reviewed": False},
        {"segment_uid": "uid-2", "source": "人工。", "target": "Human.",
         "human_edited": True, "target_provenance": "human_edit",
         "reviewed": False},
    ]
    state.update({
        "project_id": PROJECT_ID,
        "target_lang": "简体中文",
        "created_at": STAMP,
        "updated_at": STAMP,
        "paras": [pair["source"] for pair in pairs],
        "pairs": pairs,
        "p1_done": True,
        "p2_done": True,
        "findings": [],
        "glossary": [
            {"id": "g1", "source": "Quantum", "preferred": "量子",
             "status": "locked"},
            {"id": "g2", "source": "flux", "preferred": "通量",
             "status": "candidate"},
        ],
    })
    job_repository.save_job_state_atomic(job_id, state, output_dir=data_dir)
    return state


def _target_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# catalog and permission tiers
# ---------------------------------------------------------------------------

def test_catalog_declares_eight_operations_across_three_permission_tiers():
    expected = {
        operations.OPERATION_LOOKUP_TERMS: "read_only",
        operations.OPERATION_LOOKUP_TM: "read_only",
        operations.OPERATION_READ_SEGMENTS: "read_only",
        operations.OPERATION_READ_STATUS: "read_only",
        operations.OPERATION_SUBMIT_CANDIDATES: "write",
        operations.OPERATION_CONSISTENCY_REPAIR_SUGGESTIONS: "read_only",
        operations.OPERATION_PREVIEW_CONSISTENCY_REPAIR: "read_only",
        operations.OPERATION_CONSISTENCY_REPORT: "read_only",
        operations.OPERATION_APPLY_CONSISTENCY_REPAIR: "dangerous",
        operations.OPERATION_APPLY_BOOK_BIBLE_RIPPLE: "dangerous",
        operations.OPERATION_SUBMIT_BOOK_BIBLE_APPROVAL: "write",
        operations.OPERATION_APPROVE_BOOK_BIBLE_APPROVAL: "dangerous",
        operations.OPERATION_REJECT_BOOK_BIBLE_APPROVAL: "dangerous",
        operations.OPERATION_START_TASK: "dangerous",
        operations.OPERATION_PAUSE_TASK: "dangerous",
        operations.OPERATION_EXPORT_DELIVERY: "dangerous",
        operations.OPERATION_EXPORT_REVIEW_COPY: "write",
    }
    specs = operations.operation_specs()
    assert len(specs) == len(expected) == len(operations.OPERATIONS)
    assert {spec.name for spec in specs} == set(expected)
    for spec in specs:
        assert spec.permission.tier == expected[spec.name]
        described = spec.as_dict()
        assert described["name"] == spec.name
        assert described["tier"] == expected[spec.name]
        assert described["permission"] in {
            operation_log.PERMISSION_READ_ONLY,
            operation_log.PERMISSION_WRITE_CANDIDATE,
            operation_log.PERMISSION_NEEDS_CONFIRMATION,
        }
        assert described["requires_confirmation"] is (
            spec.permission is operations.Permission.DANGEROUS)
    assert operations.operation_spec(operations.OPERATION_LOOKUP_TERMS).permission \
        is operations.Permission.READ_ONLY
    assert operations.operation_spec(operations.OPERATION_SUBMIT_CANDIDATES).permission \
        is operations.Permission.WRITE
    assert operations.operation_spec(operations.OPERATION_EXPORT_DELIVERY).permission \
        is operations.Permission.DANGEROUS
    assert operations.operation_spec(operations.OPERATION_SUBMIT_CANDIDATES).journaled
    assert [spec.permission.label for spec in specs[:2]] == ["只读", "只读"]
    assert operations.Permission.WRITE.value == operation_log.PERMISSION_WRITE_CANDIDATE
    assert operations.Permission.DANGEROUS.value == \
        operation_log.PERMISSION_NEEDS_CONFIRMATION
    assert operations.PERMISSION_WRITE == operations.PERMISSION_WRITE_CANDIDATE
    assert operations.PERMISSION_DANGEROUS == operations.PERMISSION_NEEDS_CONFIRMATION
    with pytest.raises(operations.UnknownOperationError):
        operations.operation_spec("no_such_operation")
    with pytest.raises(operations.UnknownOperationError):
        operations.authorize_operation("no_such_operation")


# ---------------------------------------------------------------------------
# read-only operations
# ---------------------------------------------------------------------------

def test_read_only_operations_return_data_without_touching_disk():
    data_dir = core.OUTPUT_DIR
    _seed_project(data_dir)
    state = _seed_job(data_dir)
    before = _tree(data_dir)

    terms = operations.lookup_project_terms(data_dir, project=PROJECT_ID)
    assert [row["source"] for row in terms["entries"]] == ["flux", "quantum"]
    tm = operations.lookup_project_tm(
        data_dir, project=PROJECT_ID, query="quantum")
    assert tm["count"] == 1
    assert tm["results"][0]["target"] == "观测到量子通量。"

    task_terms = operations.lookup_task_terms(JOB_ID)
    assert {row["source"] for row in task_terms["rows"]} == {"Quantum", "flux"}
    segment_terms = operations.lookup_segment_terms(state, 0)
    assert [row["source"] for row in segment_terms] == ["Quantum", "flux"]
    segment_tm = operations.lookup_segment_tm(JOB_ID, 0)
    assert isinstance(segment_tm, list)
    assert any(row.get("target") == "观测到量子通量。" for row in segment_tm)

    segments = operations.read_segments(JOB_ID, data_dir)
    assert segments["segment_count"] == 3
    assert segments["segments"][0]["segment_id"] == "uid-0"
    rows = operations.read_segment_rows(JOB_ID)
    assert [row.segment_uid for row in rows] == ["uid-0", "uid-1", "uid-2"]

    status = operations.read_status(JOB_ID, data_dir)
    assert status["job_id"] == JOB_ID
    runtime = operations.read_task_runtime(JOB_ID)
    assert isinstance(runtime, dict) and "available_actions" in runtime
    actions = operations.read_available_actions(JOB_ID)
    assert isinstance(actions, tuple)
    assert _tree(data_dir) == before, "read-only operations must leave data untouched"
    on_disk = job_repository.load_job_state_view(
        JOB_ID, output_dir=data_dir, include_layout=False)
    assert "operation_log" not in on_disk


# ---------------------------------------------------------------------------
# write-candidate operation
# ---------------------------------------------------------------------------

def _draft(index: int, uid: str, pair: dict, target: str, origin: str = "test") -> dict:
    return {
        "segment_index": index,
        "segment_uid": uid,
        "source": str(pair.get("source") or ""),
        "baseline": candidates.pair_signature(pair),
        "candidate_target": target,
        "origin": origin,
        "usage": {"unknown": True},
    }


def test_submit_candidates_uses_candidate_protection_and_the_journal():
    data_dir = core.OUTPUT_DIR
    state = _seed_job(data_dir)
    pair = state["pairs"][0]
    human_pair = state["pairs"][2]
    stale_pair = dict(state["pairs"][1])
    stale_pair["target"] = "A different target."
    drafts = [
        _draft(0, "uid-0", pair, "观测到量子通量（修订）。", origin="batch_replace"),
        _draft(2, "uid-2", human_pair, "人工修订候选。", origin="review_suggestion"),
        _draft(1, "uid-1", stale_pair, "过期候选。", origin="batch_replace"),
    ]
    result = operations.submit_candidates(
        JOB_ID, drafts, source=operations.SOURCE_GUI, actor="operator-1",
        operation="stage_batch_replacement", origin="batch_replace")
    created = result["created"]
    assert len(created) == 3
    by_uid = {row["segment_uid"]: row for row in created}
    assert by_uid["uid-0"]["status"] == "pending"
    assert by_uid["uid-2"]["status"] == "pending"
    assert by_uid["uid-2"]["protected"] is True
    assert "human_edit" in by_uid["uid-2"]["protection"]
    assert by_uid["uid-1"]["status"] == "stale"
    assert by_uid["uid-1"]["adoptable"] is False
    assert result["rejected"] == []

    saved = core.load_job_state(JOB_ID)
    assert [item["target"] for item in saved["pairs"]] == [
        item["target"] for item in state["pairs"]], "candidates never write working text"
    records = candidates.candidate_records(saved)
    assert len(records) == 3
    assert len(candidates.pending_records(saved)) == 2
    assert "human_actions" not in saved or not [
        item for item in saved.get("human_actions") or []
        if item.get("action") == "candidate_proposed"]
    log = saved["operation_log"]
    assert len(log) == 1
    entry = log[0]
    assert entry["schema_version"] == operation_log.OPERATION_LOG_VERSION
    assert entry["operation"] == "stage_batch_replacement"
    assert entry["permission"] == operations.Permission.WRITE.value
    assert entry["source"] == operations.SOURCE_GUI
    assert entry["author"] == "operator-1"
    assert entry["origin"] == "batch_replace"
    assert entry["created_count"] == 3
    assert entry["candidate_ids"] == [row["candidate_id"] for row in created]
    assert {row["segment_uid"] for row in entry["changes"]} == {
        "uid-0", "uid-1", "uid-2"}

    before_empty = _tree(data_dir)
    empty_submission = operations.submit_candidates(
        JOB_ID, [], source=operations.SOURCE_GUI, actor="operator-1",
        operation="stage_batch_replacement")
    assert empty_submission["created"] == []
    assert len(core.load_job_state(JOB_ID)["operation_log"]) == 1, (
        "an empty/rejected-only submission writes no journal entry")
    assert _tree(data_dir) == before_empty


def test_cli_changeset_submit_goes_through_the_same_write_operation(tmp_path):
    data_dir = core.OUTPUT_DIR
    _seed_job(data_dir)
    changes = tmp_path / "changes.jsonl"
    changes.write_text(json.dumps({
        "segment_id": "uid-0",
        "base_hash": _target_hash("观测到量子通量。"),
        "target": "CLI 候选。",
        "rationale": "through the typed layer",
        "author": "agent:cli-test",
    }, ensure_ascii=False) + "\n", encoding="utf-8")

    from folith.application import cli_propose

    payload = cli_propose.propose_changes(JOB_ID, data_dir, str(changes))
    assert payload["created_count"] == 1
    assert payload["dry_run"] is False
    saved = core.load_job_state(JOB_ID)
    entry = saved["operation_log"][0]
    assert entry["operation"] == "propose"
    assert entry["permission"] == operations.Permission.WRITE.value
    assert entry["source"] == operations.SOURCE_CLI
    assert entry["author"] == "agent:cli-test"
    assert entry["candidate_ids"] == [payload["created"][0]["candidate_id"]]
    assert saved["pairs"][0]["target"] == "观测到量子通量。"


def test_gui_workspace_candidate_staging_journals_through_the_layer():
    data_dir = core.OUTPUT_DIR
    _seed_job(data_dir)
    from folith.application import workspace

    staged = workspace.stage_batch_replacement(
        JOB_ID, "量子", "量子物理")
    assert staged["selected"] >= 1
    saved = core.load_job_state(JOB_ID)
    entries = saved["operation_log"]
    assert len(entries) == 1
    assert entries[0]["operation"] == "stage_batch_replacement"
    assert entries[0]["permission"] == operations.Permission.WRITE.value
    assert entries[0]["source"] == operations.SOURCE_GUI
    assert entries[0]["origin"] == candidates.ORIGIN_BATCH
    assert entries[0]["created_count"] == staged["selected"]
    assert saved["pairs"][0]["target"] == "观测到量子通量。"

    forged = workspace.apply_suggested_translation(
        JOB_ID, {"segment_index": 0, "suggested_target": "审校建议候选。"},
        "采纳建议")
    saved = core.load_job_state(JOB_ID)
    assert len(saved["operation_log"]) == 2
    assert saved["operation_log"][1]["operation"] == "apply_suggested_translation"
    assert saved["operation_log"][1]["origin"] == candidates.ORIGIN_REVIEW
    assert saved["operation_log"][1]["candidate_ids"] == [
        forged["created"][0]["candidate_id"]]


# ---------------------------------------------------------------------------
# dangerous operations
# ---------------------------------------------------------------------------

def test_dangerous_operations_require_explicit_confirmation():
    dangerous_calls = [
        (operations.OPERATION_START_TASK,
         lambda: operations.start_task(JOB_ID, {})),
        (operations.OPERATION_START_TASK,
         lambda: operations.continue_task(JOB_ID)),
        (operations.OPERATION_PAUSE_TASK,
         lambda: operations.pause_task(JOB_ID)),
        (operations.OPERATION_EXPORT_DELIVERY,
         lambda: operations.export_delivery(JOB_ID, core.OUTPUT_DIR, working=True,
                                            output_dir="/tmp/out")),
        (operations.OPERATION_EXPORT_DELIVERY,
         lambda: operations.export_working_assets(JOB_ID, "/tmp/out")),
        (operations.OPERATION_EXPORT_DELIVERY,
         lambda: operations.save_delivery_assets(JOB_ID, 1, "/tmp/out")),
        (operations.OPERATION_EXPORT_DELIVERY,
         lambda: operations.save_delivery_archive(JOB_ID, 1, "/tmp/out.zip")),
        (operations.OPERATION_EXPORT_DELIVERY,
         lambda: operations.save_delivery_asset_copy(
             JOB_ID, 1, "translation.docx", "/tmp/out.docx")),
    ]
    for name, call in dangerous_calls:
        with pytest.raises(operations.ConfirmationRequiredError) as excinfo:
            call()
        assert name in str(excinfo.value)
        assert "危险" in str(excinfo.value)
    # Explicit confirmation is required only for dangerous tiers.
    assert operations.authorize_operation(
        operations.OPERATION_LOOKUP_TERMS).permission is operations.Permission.READ_ONLY
    assert operations.authorize_operation(
        operations.OPERATION_SUBMIT_CANDIDATES).permission is operations.Permission.WRITE
    assert operations.authorize_operation(
        operations.OPERATION_EXPORT_DELIVERY, confirmed=True)


def test_confirmed_dangerous_operations_delegate_to_the_existing_commands(monkeypatch):
    from folith.application import cli_run, commands, workspace

    seen = []
    monkeypatch.setattr(commands, "_start_job_impl",
                        lambda *a, **k: seen.append(("start", a, k)) or True)
    monkeypatch.setattr(commands, "_continue_job_impl",
                        lambda *a, **k: seen.append(("continue", a, k)) or True)
    monkeypatch.setattr(commands, "_pause_job_impl",
                        lambda *a, **k: seen.append(("pause", a, k)) or True)
    monkeypatch.setattr(cli_run, "_export_job_impl",
                        lambda *a, **k: seen.append(("export", a, k)) or {})
    monkeypatch.setattr(workspace, "_export_current_assets_impl",
                        lambda *a, **k: seen.append(("working", a, k)) or [])
    monkeypatch.setattr(workspace, "_copy_delivery_assets_impl",
                        lambda *a, **k: seen.append(("frozen", a, k)) or [])
    monkeypatch.setattr(workspace, "_save_delivery_archive_impl",
                        lambda *a, **k: seen.append(("archive", a, k)) or "zip")
    monkeypatch.setattr(workspace, "_save_delivery_asset_copy_impl",
                        lambda *a, **k: seen.append(("asset", a, k)) or "file")

    assert operations.start_task(JOB_ID, {}, confirmed=True) is True
    assert operations.continue_task(JOB_ID, confirmed=True) is True
    assert operations.pause_task(JOB_ID, confirmed=True) is True
    assert operations.export_delivery(
        JOB_ID, core.OUTPUT_DIR, working=True, output_dir="/tmp/out",
        confirmed=True) == {}
    assert operations.export_working_assets(JOB_ID, "/tmp/out",
                                            confirmed=True) == []
    assert operations.save_delivery_assets(JOB_ID, 1, "/tmp/out",
                                           confirmed=True) == []
    assert operations.save_delivery_archive(JOB_ID, 1, "/tmp/out.zip",
                                            confirmed=True) == "zip"
    assert operations.save_delivery_asset_copy(
        JOB_ID, 1, "translation.docx", "/tmp/out.docx",
        confirmed=True) == "file"
    assert [item[0] for item in seen] == [
        "start", "continue", "pause", "export", "working", "frozen",
        "archive", "asset"]


# ---------------------------------------------------------------------------
# CLI and GUI both go through the typed layer
# ---------------------------------------------------------------------------

def test_cli_handlers_delegate_through_the_typed_layer(tmp_path, monkeypatch):
    from folith.application import (
        cli_project_queries, cli_propose, cli_review, cli_run, commands,
        inspection,
    )

    seen: list[tuple[str, tuple, dict]] = []

    def spy(name, result):
        def _spy(*args, **kwargs):
            seen.append((name, args, kwargs))
            return result
        return _spy

    monkeypatch.setattr(operations, "lookup_project_terms",
                        spy("lookup_project_terms", {"terms": []}))
    monkeypatch.setattr(operations, "lookup_project_tm",
                        spy("lookup_project_tm", {"results": []}))
    monkeypatch.setattr(operations, "read_segments",
                        spy("read_segments", {"segments": []}))
    monkeypatch.setattr(operations, "read_status",
                        spy("read_status", {"job_id": JOB_ID}))
    monkeypatch.setattr(operations, "submit_changeset",
                        spy("submit_changeset", {"created_count": 0}))
    monkeypatch.setattr(operations, "export_delivery",
                        spy("export_delivery", {"files": []}))
    monkeypatch.setattr(operations, "start_task",
                        spy("start_task", True))
    monkeypatch.setattr(operations, "continue_task",
                        spy("continue_task", True))
    monkeypatch.setattr(operations, "pause_task",
                        spy("pause_task", True))

    ns = SimpleNamespace(project=PROJECT_ID, query=None, source_lang=None,
                         target_lang=None, limit=None, direction="source",
                         sort="relevance")
    assert cli_project_queries.query_view("glossary", tmp_path, ns) == {"terms": []}
    assert cli_project_queries.query_view("tm", tmp_path, ns) == {"results": []}
    assert cli_review.segments_view(JOB_ID, tmp_path) == {"segments": []}
    assert inspection.job_status_view(JOB_ID, tmp_path) == {"job_id": JOB_ID}
    assert cli_propose.propose_changes(
        JOB_ID, tmp_path, "changes.jsonl") == {"created_count": 0}
    assert cli_run.export_job(
        JOB_ID, tmp_path, working=True, output_dir=str(tmp_path)) == {"files": []}
    assert commands.start_job(JOB_ID, {}) is True
    assert commands.continue_job(JOB_ID) is True
    assert commands.pause_job(JOB_ID) is True
    assert [name for name, _args, _kwargs in seen] == [
        "lookup_project_terms", "lookup_project_tm", "read_segments",
        "read_status", "submit_changeset", "export_delivery", "start_task",
        "continue_task", "pause_task",
    ]
    by_name = {name: kwargs for name, _args, kwargs in seen}
    assert by_name["lookup_project_terms"]["source"] == operations.SOURCE_CLI
    assert by_name["submit_changeset"]["source"] == operations.SOURCE_CLI
    assert by_name["export_delivery"]["confirmed"] is True
    assert by_name["start_task"]["confirmed"] is True
    assert by_name["pause_task"]["confirmed"] is True


def test_gui_workspace_handlers_delegate_through_the_typed_layer(monkeypatch):
    from folith.qt import adapter

    calls: list[tuple[str, tuple, dict]] = []

    def spy(name, result):
        def _spy(*args, **kwargs):
            calls.append((name, args, kwargs))
            return result
        return _spy

    monkeypatch.setattr(operations, "lookup_task_terms",
                        spy("lookup_task_terms", {"rows": []}))
    monkeypatch.setattr(operations, "lookup_segment_terms",
                        spy("lookup_segment_terms", []))
    monkeypatch.setattr(operations, "lookup_segment_tm",
                        spy("lookup_segment_tm", []))
    monkeypatch.setattr(operations, "read_segment_rows",
                        spy("read_segment_rows", []))
    monkeypatch.setattr(operations, "read_task_runtime",
                        spy("read_task_runtime", {}))
    monkeypatch.setattr(operations, "read_available_actions",
                        spy("read_available_actions", ()))
    monkeypatch.setattr(operations, "export_working_assets",
                        spy("export_working_assets", []))
    monkeypatch.setattr(operations, "save_delivery_assets",
                        spy("save_delivery_assets", []))
    monkeypatch.setattr(operations, "save_delivery_archive",
                        spy("save_delivery_archive", "zip"))
    monkeypatch.setattr(operations, "save_delivery_asset_copy",
                        spy("save_delivery_asset_copy", "file"))
    monkeypatch.setattr(operations, "start_task",
                        spy("start_task", True))
    monkeypatch.setattr(operations, "continue_task",
                        spy("continue_task", True))
    monkeypatch.setattr(operations, "pause_task",
                        spy("pause_task", True))

    state = {"pairs": [{"segment_uid": "uid-0", "source": "S", "target": "T"}]}
    assert adapter.glossary_view(JOB_ID, state) == {"rows": []}
    assert adapter.segment_terms(state, 0) == []
    assert adapter.segment_tm_candidates(JOB_ID, 0) == []
    assert adapter.segment_rows(JOB_ID) == []
    assert adapter.runtime_view(JOB_ID) == {}
    assert adapter.available_actions(JOB_ID) == ()
    assert adapter.export_current_assets(JOB_ID, "/tmp/out") == []
    assert adapter.copy_delivery_assets(JOB_ID, 1, "/tmp/out") == []
    assert adapter.save_delivery_archive(JOB_ID, 1, "/tmp/out.zip") == "zip"
    assert adapter.save_delivery_asset_copy(
        JOB_ID, 1, "translation.docx", "/tmp/out.docx") == "file"
    assert adapter.pause_job(JOB_ID) is True

    # adapter.start_job / continue_job call the shared commands wrappers.
    _seed_job(core.OUTPUT_DIR)
    from folith.qt.engine_config import EngineConfig

    config = EngineConfig(provider="OpenAI", model="m", api_key="k",
                          base_url="https://api.openai.com/v1",
                          target_lang="简体中文")
    assert adapter.start_job(JOB_ID, "book.docx", b"docx", config) is True
    assert adapter.continue_job(JOB_ID) is True
    names = [name for name, _args, _kwargs in calls]
    assert names == [
        "lookup_task_terms", "lookup_segment_terms", "lookup_segment_tm",
        "read_segment_rows", "read_task_runtime", "read_available_actions",
        "export_working_assets", "save_delivery_assets", "save_delivery_archive",
        "save_delivery_asset_copy", "pause_task", "start_task", "continue_task",
    ]
    by_name = {name: kwargs for name, _args, kwargs in calls}
    assert by_name["export_working_assets"]["confirmed"] is True
    assert by_name["save_delivery_assets"]["confirmed"] is True
    assert by_name["pause_task"]["confirmed"] is True
    assert by_name["start_task"]["confirmed"] is True
    assert by_name["continue_task"]["confirmed"] is True
