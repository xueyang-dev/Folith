"""#1061: working-draft --format export and frozen snapshot list/detail."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import core  # noqa: E402
from folith.storage import job_repository  # noqa: E402


@pytest.fixture(autouse=True)
def _restore_output_dir():
    old = core.OUTPUT_DIR
    yield
    core.OUTPUT_DIR = old


def _env(data_dir: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT) + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["FOLITH_DESKTOP_DATA_DIR"] = str(data_dir)
    env.pop("FOLITH_OUTPUT_DIR", None)
    return env


def _cli(args: list[str], *, data_dir: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "folith.cli", *args],
        cwd=str(ROOT), env=_env(data_dir), capture_output=True, text=True,
        encoding="utf-8", check=False)


def _json(result: subprocess.CompletedProcess[str]) -> dict:
    assert result.returncode == 0, (result.stdout, result.stderr)
    lines = result.stdout.splitlines()
    assert len(lines) == 1, (lines, result.stderr)
    payload = json.loads(lines[0])
    assert payload["schema_version"] == 1
    return payload


def _seed(data_dir: Path, job_id: str = "job-format", *,
          filename: str = "book.txt", target: str = "你好，世界。",
          config: dict | None = None, source: bytes = b"Hello world.\n") -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    core.OUTPUT_DIR = data_dir
    state = core.new_job_state(filename)
    state.update({
        "target_lang": "English",
        "report_enabled": False,
        "enable_annotate": False,
        "p1_done": True,
        "p2_done": True,
        "delivery_status": "draft",
        "paras": ["Hello world."],
        "pairs": [{"source": "Hello world.", "target": target}],
        "findings": [],
        "glossary": [],
        "source_cleanup_done": True,
        "source_cleanup": {"changed": 0},
    })
    cfg = {key: False for key in core.DELIVERY_CONFIG_DEFAULTS}
    if config is None:
        cfg.update({
            "deliver_plain_docx": True, "deliver_bilingual_docx": True,
            "deliver_terms_xlsx": True, "deliver_evidence": True,
        })
    else:
        cfg.update(config)
    state["delivery_config"] = core.normalize_delivery_config(
        cfg, enable_report=False, enable_annotate=False)
    job_repository.save_job_state_atomic(job_id, state, output_dir=data_dir)
    core.save_source(job_id, source)


def _tree_hash(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): (
            "dir" if path.is_dir()
            else hashlib.sha256(path.read_bytes()).hexdigest())
        for path in sorted(root.rglob("*"))
    }


def test_working_format_selection_matches_dry_run_and_keeps_config(tmp_path):
    data_dir = tmp_path / "data"
    _seed(data_dir)
    state_before = (data_dir / "job-format" / "state.json").read_bytes()
    out = tmp_path / "selected output"
    formats = ["docx", "bilingual-docx", "tmx", "tbx", "jsonl"]
    expected = sorted([
        "book_bilingual.docx",
        "book_bilingual.jsonl",
        "book_delivery_manifest.json",
        "book_docx_export_report.json",
        "book_memory.tmx",
        "book_terms.tbx",
        "book_translation.docx",
    ])

    dry = _cli(["export", "job-format", "--working", "--format", ",".join(formats),
                "--dry-run", "--json", "--output", str(out),
                "--data-dir", str(data_dir)], data_dir=data_dir)
    assert dry.returncode == 0, (dry.stdout, dry.stderr)
    dry_payload = _json(dry)
    assert dry_payload["dry_run"] is True
    assert dry_payload["formats"] == formats
    assert sorted(item["name"] for item in dry_payload["files"]) == expected
    assert all(item["size"] is None for item in dry_payload["files"])
    assert not out.exists()
    assert (data_dir / "job-format" / "state.json").read_bytes() == state_before

    actual = _cli(["export", "job-format", "--working", "--format", ",".join(formats),
                   "--json", "--output", str(out), "--data-dir", str(data_dir)],
                  data_dir=data_dir)
    assert actual.returncode == 0, (actual.stdout, actual.stderr)
    payload = _json(actual)
    assert payload["dry_run"] is False
    assert payload["formats"] == formats
    assert sorted(item["name"] for item in payload["files"]) == expected
    assert all(Path(item["path"]).is_file() for item in payload["files"])
    assert sorted(path.name for path in out.iterdir()) == expected
    assert "book_terms.xlsx" not in [item["name"] for item in payload["files"]]
    assert "book_source_cleanup.json" not in [item["name"] for item in payload["files"]]

    manifest = json.loads(
        (out / "book_delivery_manifest.json").read_text(encoding="utf-8"))
    assert manifest["export_kind"] == "working"
    assert manifest["frozen"] is False and manifest["delivery_status"] == "draft"
    assert manifest["generated_assets"] == sorted([
        "bilingual.docx", "bilingual.jsonl", "delivery_manifest.json",
        "docx_export_report.json", "memory.tmx", "terms.tbx",
        "translation.docx",
    ])
    assert (data_dir / "job-format" / "state.json").read_bytes() == state_before
    core.OUTPUT_DIR = data_dir
    assert core.list_delivery_snapshots("job-format") == []

    before = _tree_hash(out)
    conflict = _cli(["export", "job-format", "--working", "--format", "docx",
                     "--json", "--output", str(out), "--data-dir", str(data_dir)],
                    data_dir=data_dir)
    assert conflict.returncode == 5
    assert json.loads(conflict.stdout)["error"]["code"] == "export_not_ready"
    assert _tree_hash(out) == before


def test_working_format_repeated_flags_and_explicit_rejections(tmp_path):
    data_dir = tmp_path / "data"
    _seed(data_dir)
    out = tmp_path / "repeat-out"
    repeated = _cli(["export", "job-format", "--working", "--format", "docx",
                     "--format", "tmx", "--dry-run", "--json",
                     "--output", str(out), "--data-dir", str(data_dir)],
                    data_dir=data_dir)
    assert repeated.returncode == 0, (repeated.stdout, repeated.stderr)
    payload = _json(repeated)
    assert payload["formats"] == ["docx", "tmx"]
    assert sorted(item["name"] for item in payload["files"]) == sorted([
        "book_translation.docx", "book_docx_export_report.json",
        "book_memory.tmx", "book_delivery_manifest.json",
    ])

    for args, expected_code in (
        (["--working", "--format", "mp3"], 2),
        (["--working", "--format", "original-pdf"], 2),
        (["--working", "--format", "original-docx"], 2),
    ):
        target = tmp_path / ("reject-" + str(abs(hash(tuple(args)))))
        result = _cli(["export", "job-format", *args, "--json",
                       "--output", str(target), "--data-dir", str(data_dir)],
                      data_dir=data_dir)
        assert result.returncode == expected_code, (args, result.stdout, result.stderr)
        error = json.loads(result.stdout)["error"]
        assert error["code"] == "invalid_arguments"
        assert error["message"] and error["hint"]
        assert not target.exists()
    assert _tree_hash(data_dir)["job-format/state.json"]


def test_snapshots_list_detail_export_and_integrity(tmp_path):
    data_dir = tmp_path / "data"
    _seed(data_dir, "job-snapshots", config={
        "deliver_plain_docx": True, "deliver_bilingual_docx": True,
        "deliver_jsonl": True, "deliver_tmx": True, "deliver_tbx": True,
    })
    core.OUTPUT_DIR = data_dir
    seeded = core.load_job_state("job-snapshots")
    seeded["pairs"][0].update(reviewed=True, review_status="approved")
    job_repository.save_job_state_atomic("job-snapshots", seeded,
                                         output_dir=data_dir)
    first, ok, errors = core.approve_delivery(
        "job-snapshots", note="第一版", actor="tester")
    assert ok, errors
    assert first.get("latest_delivery_snapshot_version") == 1
    changed = core.load_job_state("job-snapshots")
    changed["pairs"][0]["target"] = "第二版译文。"
    job_repository.save_job_state_atomic("job-snapshots", changed,
                                         output_dir=data_dir)
    second, ok, errors = core.approve_delivery(
        "job-snapshots", note="第二版", actor="tester")
    assert ok, errors
    assert second.get("latest_delivery_snapshot_version") == 2

    before = _tree_hash(data_dir)
    listing = _cli(["snapshots", "job-snapshots", "--json",
                    "--data-dir", str(data_dir)], data_dir=data_dir)
    assert listing.returncode == 0, (listing.stdout, listing.stderr)
    payload = _json(listing)
    assert payload["command"] == "snapshots"
    assert payload["count"] == 2 and payload["latest_version"] == 2
    rows = payload["snapshots"]
    assert [row["snapshot_version"] for row in rows] == [1, 2]
    assert all(row["created_at"] for row in rows)
    assert all(row["files"] and row["integrity"] for row in rows)
    assert rows[0]["latest"] is False and rows[1]["latest"] is True
    assert rows[0]["diverged"] is True
    assert rows[1]["diverged"] is False
    assert rows[0]["files"] != rows[1]["files"] or any(
        row["files"] for row in rows)
    assert _tree_hash(data_dir) == before

    for version in (1, 2):
        for extra in (["--version", str(version)], [str(version)]):
            detail = _cli(["snapshots", "job-snapshots", *extra, "--json",
                           "--data-dir", str(data_dir)], data_dir=data_dir)
            assert detail.returncode == 0, (detail.stdout, detail.stderr)
            entry = _json(detail)
            assert entry["snapshot_version"] == version
            assert entry["snapshot"]["snapshot_version"] == version
            assert entry["files"] and all(item["intact"] for item in entry["files"])
            assert entry["integrity"] is True and entry["approval"]
    assert _tree_hash(data_dir) == before

    out1 = tmp_path / "v1"
    out2 = tmp_path / "v2"
    exported1 = _cli(["export", "job-snapshots", "--snapshot", "1", "--json",
                      "--output", str(out1), "--data-dir", str(data_dir)],
                     data_dir=data_dir)
    exported2 = _cli(["export", "job-snapshots", "--snapshot", "2", "--json",
                      "--output", str(out2), "--data-dir", str(data_dir)],
                     data_dir=data_dir)
    assert exported1.returncode == 0, (exported1.stdout, exported1.stderr)
    assert exported2.returncode == 0, (exported2.stdout, exported2.stderr)
    files1 = {item["name"]: Path(item["path"]).read_bytes()
              for item in _json(exported1)["files"]}
    files2 = {item["name"]: Path(item["path"]).read_bytes()
              for item in _json(exported2)["files"]}
    assert files1["book_bilingual.jsonl"] != files2["book_bilingual.jsonl"]

    filtered = _cli(["export", "job-snapshots", "--snapshot", "1",
                     "--format", "jsonl", "--json", "--output",
                     str(tmp_path / "v1-filtered"), "--data-dir", str(data_dir)],
                    data_dir=data_dir)
    assert filtered.returncode == 0, (filtered.stdout, filtered.stderr)
    filtered_payload = _json(filtered)
    assert sorted(item["name"] for item in filtered_payload["files"]) == sorted([
        "book_bilingual.jsonl", "book_delivery_manifest.json"])
    assert Path(filtered_payload["files"][0]["path"]).read_bytes() == \
        files1["book_bilingual.jsonl"]

    missing = _cli(["snapshots", "job-snapshots", "--version", "99", "--json",
                    "--data-dir", str(data_dir)], data_dir=data_dir)
    assert missing.returncode == 5
    assert json.loads(missing.stdout)["error"]["code"] == "export_not_ready"

    # Corruption is reported, and export never falls back to the working draft.
    asset = Path(core.delivery_snapshot_asset_path(
        "job-snapshots", 1, "bilingual.jsonl"))
    asset.write_bytes(b"corrupted")
    corrupt_detail = _cli(["snapshots", "job-snapshots", "--version", "1",
                           "--json", "--data-dir", str(data_dir)],
                          data_dir=data_dir)
    assert corrupt_detail.returncode == 0, (corrupt_detail.stdout, corrupt_detail.stderr)
    corrupt_entry = _json(corrupt_detail)
    assert corrupt_entry["integrity"] is False
    assert any(item["name"] == "bilingual.jsonl" and not item["intact"]
               for item in corrupt_entry["files"])
    corrupt_out = tmp_path / "corrupt"
    corrupt_export = _cli(["export", "job-snapshots", "--snapshot", "1",
                           "--format", "jsonl", "--json",
                           "--output", str(corrupt_out), "--data-dir", str(data_dir)],
                          data_dir=data_dir)
    assert corrupt_export.returncode == 5
    assert json.loads(corrupt_export.stdout)["error"]["code"] == "export_not_ready"
    assert not corrupt_out.exists()


def test_frozen_snapshot_export_format_only_reads_existing_assets(tmp_path):
    data_dir = tmp_path / "data"
    _seed(data_dir, "job-frozen", config={"deliver_plain_docx": True})
    core.OUTPUT_DIR = data_dir
    state = core.load_job_state("job-frozen")
    manifest = core.create_delivery_snapshot(
        "job-frozen", state, target_lang="English")
    assets = {item["name"] for item in manifest["assets"]}
    assert "translation.docx" in assets and "bilingual.jsonl" not in assets

    updated = core.load_job_state("job-frozen")
    cfg = dict(updated["delivery_config"])
    cfg["deliver_jsonl"] = True
    updated["delivery_config"] = core.normalize_delivery_config(
        cfg, enable_report=False, enable_annotate=False)
    updated["pairs"][0]["target"] = "当前稿新译文。"
    job_repository.save_job_state_atomic("job-frozen", updated, output_dir=data_dir)

    rejected_out = tmp_path / "frozen-missing"
    rejected = _cli(["export", "job-frozen", "--snapshot", "1",
                     "--format", "jsonl", "--json", "--output", str(rejected_out),
                     "--data-dir", str(data_dir)], data_dir=data_dir)
    assert rejected.returncode == 5
    error = json.loads(rejected.stdout)["error"]
    assert error["code"] == "export_not_ready"
    assert "v1" in error["message"] and "bilingual.jsonl" in error["message"]
    assert not rejected_out.exists()

    accepted_out = tmp_path / "frozen-docx"
    accepted = _cli(["export", "job-frozen", "--snapshot", "1",
                     "--format", "docx", "--json", "--output", str(accepted_out),
                     "--data-dir", str(data_dir)], data_dir=data_dir)
    assert accepted.returncode == 0, (accepted.stdout, accepted.stderr)
    names = sorted(item["name"] for item in _json(accepted)["files"])
    assert names == sorted([
        "book_delivery_manifest.json", "book_docx_export_report.json",
        "book_translation.docx",
    ])
    assert (accepted_out / "book_translation.docx").read_bytes() == \
        Path(core.delivery_snapshot_asset_path(
            "job-frozen", 1, "translation.docx")).read_bytes()
