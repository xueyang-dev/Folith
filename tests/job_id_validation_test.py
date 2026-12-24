"""Task IDs are identifiers, never filesystem paths.

Covers the shared validator, every CLI JOB argument (read and write commands),
the typed operations layer, the MCP/Agent access boundary, legacy/Chinese IDs
and a zero-filesystem-access assertion for a UNC-shaped ID.
"""
from __future__ import annotations

import builtins
import contextlib
import functools
import hashlib
import io
import json
import os
from pathlib import Path

import pytest

import core
from folith import privacy_mode
from folith.application import inspection, operations
from folith.application.commands import JobNotFoundError
from folith.cli import entry
from folith.desktop import paths as desktop_paths  # noqa: F401 - import before FS guards
from folith.job_ids import InvalidJobIdError, is_valid_job_id
from folith.mcp import access, server
from folith.storage import job_repository

SECRET_FILENAME = "SECRET_OUTSIDE_TASK.docx"
STAMP = "2026-12-23T00:00:00+00:00"
MODERN = "2026-07-28"


def _tree(root: Path) -> dict[str, str]:
    entries: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        entries[rel] = ("dir" if path.is_dir()
                        else hashlib.sha256(path.read_bytes()).hexdigest())
    return entries


def _run_cli(args: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = entry.main(args)
    return code, out.getvalue(), err.getvalue()


def _bad_ids(outside: Path) -> list[str]:
    return [
        "",
        ".",
        "..",
        "../outside",
        "..\\outside",
        "sub/child",
        str(outside),
        "C:\\outside",
        "C:outside",
        "\\\\server\\share\\outside",
        "//server/share/outside",
        "outside\x00name",
        "NUL",
        "com1.txt",
        "...",
        ". .",
        "a.",
    ]


@pytest.fixture()
def env(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    state = core.new_job_state(SECRET_FILENAME)
    state.update({
        "pairs": [{"source": "outside source", "target": "outside target"}],
        "paras": ["outside source"],
        "p1_done": True,
        "p2_done": True,
        "created_at": STAMP,
        "updated_at": STAMP,
    })
    (outside / "state.json").write_text(
        json.dumps(state, ensure_ascii=False), encoding="utf-8")
    (outside / "summary.json").write_text(
        json.dumps({"job_id": "outside", "filename": SECRET_FILENAME},
                   ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(core, "OUTPUT_DIR", data_dir)
    monkeypatch.setattr(privacy_mode, "_OVERRIDE", None)
    monkeypatch.setenv("FOLITH_OUTPUT_DIR", str(data_dir))
    monkeypatch.setenv("FOLITH_DESKTOP_DATA_DIR", str(data_dir))
    monkeypatch.setenv("FOLITH_APP_VERSION", "test-version")
    job_repository.invalidate_cache()
    yield {"tmp": tmp_path, "data": data_dir, "outside": outside}
    job_repository.invalidate_cache()


def _cli_commands(bad: str, env: dict) -> list[tuple[str, list[str]]]:
    data = str(env["data"])
    out_dir = env["tmp"] / "export-out"
    commands: list[tuple[str, list[str]]] = [
        ("status", ["status", bad, "--json", "--data-dir", data]),
        ("show", ["show", bad, "--json", "--data-dir", data]),
        ("usage", ["usage", bad, "--json", "--data-dir", data]),
        ("segments", ["segments", bad, "--json", "--data-dir", data]),
        ("findings", ["findings", bad, "--json", "--data-dir", data]),
        ("consistency", ["consistency", bad, "--json", "--data-dir", data]),
        ("names", ["names", bad, "--json", "--data-dir", data]),
        ("validate", ["validate", bad, "--json", "--data-dir", data]),
        ("snapshots", ["snapshots", bad, "--json", "--data-dir", data]),
        ("candidates", ["candidates", bad, "--json", "--data-dir", data]),
        ("logs", ["logs", bad, "--json", "--data-dir", data]),
        ("watch", ["watch", bad, "--timeout", "0.05", "--json",
                   "--data-dir", data]),
        ("wait", ["wait", bad, "--timeout", "0.05", "--json",
                  "--data-dir", data]),
        ("bible preview", ["bible", "preview", bad, "--json",
                           "--data-dir", data]),
        ("resume", ["resume", bad, "--json", "--data-dir", data]),
        ("export", ["export", bad, "--working", "--output", str(out_dir),
                    "--json", "--data-dir", data]),
        ("propose", ["propose", bad, "--changes",
                     str(env["tmp"] / "changes.jsonl"), "--json",
                     "--data-dir", data]),
        ("propose repair", ["propose", bad, "--repair-id", "r1", "--json",
                            "--data-dir", data]),
        ("approval submit", ["approval", "submit", bad, "--proposals",
                             str(env["tmp"] / "proposals.json"), "--json",
                             "--data-dir", data]),
        ("approval approve", ["approval", "approve", bad, "--confirm",
                              "--json", "--data-dir", data]),
        ("approval reject", ["approval", "reject", bad, "--confirm",
                             "--json", "--data-dir", data]),
        ("pause", ["pause", bad, "--json", "--data-dir", data]),
        ("cancel", ["cancel", bad, "--json", "--data-dir", data]),
        ("retry", ["retry", bad, "--json", "--data-dir", data]),
        ("bible apply", ["bible", "apply", bad, "--confirm", "--json",
                         "--data-dir", data]),
    ]
    return commands


def test_every_bad_id_is_rejected_for_cli_read_and_write_commands(env):
    outside = env["outside"]
    (env["tmp"] / "changes.jsonl").write_text(
        json.dumps({"segment_id": "uid-0", "base_hash": "0" * 64,
                    "target": "x", "author": "agent:test"}) + "\n",
        encoding="utf-8")
    (env["tmp"] / "proposals.json").write_text("[]", encoding="utf-8")
    before = _tree(outside)
    out_dir = env["tmp"] / "export-out"

    for bad in _bad_ids(outside):
        for label, args in _cli_commands(bad, env):
            code, stdout, stderr = _run_cli(args)
            assert code == 2, (label, bad, code, stdout, stderr)
            payload = json.loads(stdout)
            assert payload["error"]["code"] == "job_not_found", (label, bad)
            assert SECRET_FILENAME not in stdout + stderr, (label, bad)
            assert _tree(outside) == before, (label, bad)
            assert not out_dir.exists(), (label, bad)


def test_operations_layer_rejects_bad_ids_before_touching_paths(env):
    outside, data = env["outside"], env["data"]
    tmp = env["tmp"]
    out_dir = tmp / "op-out"
    before = _tree(outside)

    for bad in _bad_ids(outside):
        partial = functools.partial
        calls = (
            partial(inspection.job_show_view, bad, data),
            partial(inspection.job_usage_view, bad, data),
            partial(operations.read_status, bad, data),
            partial(operations.read_segments, bad, data),
            partial(operations.read_task_runtime, bad),
            partial(operations.read_available_actions, bad),
            partial(operations.lookup_task_terms, bad),
            partial(operations.consistency_report, bad),
            partial(operations.submit_changeset, bad, data, content=[]),
            partial(operations.submit_candidates, bad, []),
            partial(operations.start_task, bad, {}, confirmed=True),
            partial(operations.continue_task, bad, confirmed=True),
            partial(operations.pause_task, bad, confirmed=True),
            partial(operations.export_delivery, bad, data, working=True,
                    output_dir=str(out_dir), confirmed=True),
            partial(operations.export_review_copy, bad, data,
                    export_dir=str(out_dir)),
            partial(operations.export_working_assets, bad, out_dir,
                    confirmed=True),
            partial(operations.save_delivery_assets, bad, 1, out_dir,
                    confirmed=True),
            partial(operations.save_delivery_archive, bad, 1,
                    out_dir / "a.zip", confirmed=True),
            partial(operations.save_delivery_asset_copy, bad, 1,
                    "translation.docx", out_dir / "x", confirmed=True),
            partial(operations.submit_book_bible_approval, bad, []),
            partial(operations.approve_book_bible_approval, bad,
                    confirmed=True),
            partial(operations.reject_book_bible_approval, bad,
                    confirmed=True),
            partial(operations.apply_consistency_repair, bad, [], [],
                    confirmed=True),
            partial(operations.apply_book_bible_ripple, bad, {}, [],
                    confirmed=True),
        )
        for call in calls:
            with pytest.raises(JobNotFoundError):
                call()
        with pytest.raises(access.AccessDenied) as denied:
            access.authorize_task(data, bad)
        assert denied.value.code == access.ERROR_JOB_NOT_FOUND
        assert _tree(env["outside"]) == before
        assert not out_dir.exists()


def test_unc_id_performs_zero_filesystem_access(env, monkeypatch):
    unc = "\\\\server\\share\\outside"
    data = env["data"]
    # Warm argparse/gettext once; the assertion below covers the CLI/API code
    # path for an invalid ID, not Python's one-time locale module import.
    entry.build_parser()

    def forbidding(real):
        def guard(*args, **kwargs):
            # argparse looks up its message catalogues on every parser build.
            if args and str(args[0]).endswith(".mo"):
                return real(*args, **kwargs)
            raise AssertionError("filesystem access for an invalid job ID")
        return guard

    with monkeypatch.context() as patch:
        for name in ("open", "scandir", "stat", "listdir"):
            patch.setattr(os, name, forbidding(getattr(os, name)))
        for name in ("open", "exists", "is_dir", "is_file", "stat",
                     "iterdir", "read_text", "read_bytes"):
            patch.setattr(Path, name, forbidding(getattr(Path, name)))
        patch.setattr(builtins, "open", forbidding(builtins.open))

        with pytest.raises(JobNotFoundError):
            operations.read_status(unc, data)
        with pytest.raises(JobNotFoundError):
            operations.submit_changeset(unc, data, content=[])
        with pytest.raises(JobNotFoundError):
            operations.export_delivery(
                unc, data, working=True,
                output_dir=str(env["tmp"] / "unc-out"), confirmed=True)
        with pytest.raises(InvalidJobIdError):
            core.job_dir(unc)
        with pytest.raises(access.AccessDenied) as denied:
            access.authorize_task(data, unc)
        assert denied.value.code == access.ERROR_JOB_NOT_FOUND

        code, stdout, stderr = _run_cli(
            ["status", unc, "--json", "--data-dir", str(data)])
        mcp = server.MCPServer(data_dir=data)
        mcp_result = mcp._call_tool_result(
            "get_task_status", {"task_id": unc}, True)

    assert code == 2, (stdout, stderr)
    assert json.loads(stdout)["error"]["code"] == "job_not_found"
    assert mcp_result["isError"] is True
    mcp_payload = json.loads(mcp_result["content"][0]["text"])
    assert mcp_payload["error"]["code"] == "job_not_found"


def test_valid_legacy_hex_and_chinese_job_ids_still_work(env):
    data = env["data"]
    valid_ids = ("0123456789abcdef", "job-导出 1")
    for job_id in valid_ids:
        state = core.new_job_state("样书.docx")
        state.update({
            "pairs": [{"source": "Hello", "target": "你好"}],
            "paras": ["Hello"],
            "p1_done": True,
            "p2_done": True,
            "created_at": STAMP,
            "updated_at": STAMP,
        })
        job_repository.save_job_state_atomic(job_id, state, output_dir=data)

    for job_id in valid_ids:
        assert is_valid_job_id(job_id)
        assert core.job_dir(job_id) == data / job_id
        status = operations.read_status(job_id, data)
        assert status["job_id"] == job_id
        code, stdout, stderr = _run_cli(
            ["status", job_id, "--json", "--data-dir", str(data)])
        assert code == 0, (job_id, stdout, stderr)
        assert json.loads(stdout)["job_id"] == job_id
        code, stdout, stderr = _run_cli(
            ["show", job_id, "--json", "--data-dir", str(data)])
        assert code == 0, (job_id, stdout, stderr)
        assert json.loads(stdout)["job_id"] == job_id


def test_mcp_tool_rejects_path_task_ids_without_reading_outside(env):
    outside, data = env["outside"], env["data"]
    before = _tree(outside)
    meta = {
        "io.modelcontextprotocol/protocolVersion": MODERN,
        "io.modelcontextprotocol/clientCapabilities": {},
    }
    srv = server.MCPServer(data_dir=data)
    for bad in ("../outside", str(outside), "\\\\server\\share\\outside",
                "...", ". .", "a."):
        response = srv.handle_message({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "_meta": meta,
                "name": "get_task_status",
                "arguments": {"task_id": bad},
            },
        })
        result = response["result"]
        assert result["isError"] is True
        payload = json.loads(result["content"][0]["text"])
        assert payload["error"]["code"] == "job_not_found"
        assert SECRET_FILENAME not in json.dumps(payload, ensure_ascii=False)
    assert _tree(outside) == before
