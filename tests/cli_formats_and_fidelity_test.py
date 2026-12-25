"""Tests for AG-20: `folith formats --json` and `folith validate JOB --fidelity` (#1097)."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import core  # noqa: E402
from cli_contract_test import _assert_matches_schema  # noqa: E402
from folith.application.cli_export_formats import FORMAT_SPECS  # noqa: E402
from folith.cli.schema import COMMANDS  # noqa: E402
from folith.format_capabilities import FORMAT_CAPABILITIES  # noqa: E402
from format_identity_roundtrip_1097_test import (  # noqa: E402
    _SYNTHETIC_MARKDOWN,
    _identity_state,
)


def _run_cli(args: list[str], *, data_dir: Path | None = None) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    if data_dir is not None:
        env["FOLITH_DESKTOP_DATA_DIR"] = str(data_dir)
        env.pop("FOLITH_OUTPUT_DIR", None)
    return subprocess.run(
        [sys.executable, "-m", "folith.cli", *args],
        cwd=str(ROOT), env=env, capture_output=True, text=True, encoding="utf-8", check=False,
    )


def _tree_hashes(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not root.exists():
        return out
    for path in sorted(root.rglob("*")):
        if path.is_file():
            out[str(path.relative_to(root))] = hashlib.sha256(path.read_bytes()).hexdigest()
    return out


def _seed_markdown_job(data_dir: Path, job_id: str, *, freeze_delivery: bool = True) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    old = core.OUTPUT_DIR
    core.OUTPUT_DIR = data_dir
    try:
        src = _SYNTHETIC_MARKDOWN.encode("utf-8")
        state = _identity_state("doc.md", src, mode="paragraph")
        state["delivery_config"]["deliver_markdown"] = True
        state["delivery_config"]["deliver_plain_docx"] = False
        core.save_job_state(job_id, state)
        core.save_source(job_id, src)
        if freeze_delivery:
            core.create_delivery_snapshot(job_id, state)
    finally:
        core.OUTPUT_DIR = old


def _seed_pdf_job(data_dir: Path, job_id: str) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    old = core.OUTPUT_DIR
    core.OUTPUT_DIR = data_dir
    try:
        state = core.new_job_state("paper.pdf")
        state["source_paras"] = ["Abstract text."]
        state["paras"] = ["Abstract text."]
        state["pairs"] = [{"source": "Abstract text.", "target": "摘要文本。", "reviewed": True}]
        state["p1_done"] = True
        state["p2_done"] = True
        core.save_job_state(job_id, state)
        core.save_source(job_id, b"%PDF-1.4\n%%EOF\n")
    finally:
        core.OUTPUT_DIR = old


def test_formats_command_schema_and_lock_with_cli_export_formats():
    res = _run_cli(["formats", "--json"])
    assert res.returncode == 0, res.stderr
    payload = json.loads(res.stdout)
    _assert_matches_schema(payload, COMMANDS["formats"]["result_schema"], path="$.formats")
    assert payload["command"] == "formats"

    # Single capability table stays 1-to-1 with cli_export_formats.FORMAT_SPECS
    by_export = {
        row["export_format"]: row
        for row in FORMAT_CAPABILITIES
        if row.get("export_format") is not None
    }
    assert set(by_export.keys()) == set(FORMAT_SPECS.keys())
    for token, spec in FORMAT_SPECS.items():
        cap = by_export[token]
        assert cap["can_write"] is True
        assert tuple(cap["assets"]) == tuple(spec["assets"])
        assert tuple(cap["reports"]) == tuple(spec["reports"])
        assert cap["source_required"] == spec.get("source")

    # Output rows match FORMAT_CAPABILITIES in exact order
    assert [row["id"] for row in payload["formats"]] == [row["id"] for row in FORMAT_CAPABILITIES]

    # original-docx does not claim full emphasis preservation (untagged translated emphasis drops)
    by_id = {row["id"]: row for row in payload["formats"]}
    assert "emphasis" not in by_id["original-docx"]["preserves"]
    assert "emphasis" in by_id["original-docx"]["partially_preserves"]
    from folith.fidelity import STRUCTURE_KINDS

    for row in payload["formats"]:
        p = set(row["preserves"])
        pp = set(row["partially_preserves"])
        d = set(row["does_not_preserve"])
        assert not (p & pp) and not (p & d) and not (pp & d), row["id"]
        assert (p | pp | d) == set(STRUCTURE_KINDS), row["id"]


def test_validate_without_fidelity_is_unchanged_and_with_fidelity_is_read_only(tmp_path):
    data_dir = tmp_path / "data"
    _seed_markdown_job(data_dir, "md-job", freeze_delivery=True)
    before_hashes = _tree_hashes(data_dir)

    plain_a = _run_cli(["validate", "md-job", "--json", "--data-dir", str(data_dir)], data_dir=data_dir)
    assert plain_a.returncode == 0, plain_a.stderr
    plain_payload = json.loads(plain_a.stdout)
    assert "fidelity" not in plain_payload
    _assert_matches_schema(plain_payload, COMMANDS["validate"]["result_schema"], path="$.validate")

    # With --fidelity: passes schema, checks exported snapshot read-only, leaves data dir untouched.
    fid_res = _run_cli(
        ["validate", "md-job", "--fidelity", "--json", "--data-dir", str(data_dir)],
        data_dir=data_dir,
    )
    assert fid_res.returncode == 0, fid_res.stderr
    fid_payload = json.loads(fid_res.stdout)
    _assert_matches_schema(fid_payload, COMMANDS["validate"]["result_schema"], path="$.validate")
    assert fid_payload["fidelity"]["checked"] is True
    assert fid_payload["fidelity"]["ok"] is True
    assert all(r["status"] == "preserved" for r in fid_payload["fidelity"]["rows"])
    assert _tree_hashes(data_dir) == before_hashes

    # Without --fidelity after running --fidelity: output is byte-identical.
    plain_b = _run_cli(["validate", "md-job", "--json", "--data-dir", str(data_dir)], data_dir=data_dir)
    assert plain_b.stdout == plain_a.stdout


def test_validate_fidelity_bad_job_missing_export_and_unsupported_format(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)

    # 1. Bad/missing job -> follows validate's existing job_not_found exit code (2)
    bad = _run_cli(
        ["validate", "no-such-job", "--fidelity", "--json", "--data-dir", str(data_dir)],
        data_dir=data_dir,
    )
    assert bad.returncode == 2
    bad_payload = json.loads(bad.stdout)
    assert bad_payload["error"]["code"] == "job_not_found"

    # 2. Job with no exported files -> missing_output, ok=False, exit code follows validate (0)
    _seed_markdown_job(data_dir, "md-no-export", freeze_delivery=False)
    no_exp = _run_cli(
        ["validate", "md-no-export", "--fidelity", "--json", "--data-dir", str(data_dir)],
        data_dir=data_dir,
    )
    assert no_exp.returncode == 0, no_exp.stderr
    no_exp_payload = json.loads(no_exp.stdout)
    _assert_matches_schema(no_exp_payload, COMMANDS["validate"]["result_schema"], path="$.validate")
    assert no_exp_payload["fidelity"]["status"] == "missing_output"
    assert no_exp_payload["fidelity"]["ok"] is False

    # 3. Unsupported format (PDF) -> not_checked, ok=False, exit code follows validate (0)
    _seed_pdf_job(data_dir, "pdf-job")
    pdf_res = _run_cli(
        ["validate", "pdf-job", "--fidelity", "--json", "--data-dir", str(data_dir)],
        data_dir=data_dir,
    )
    assert pdf_res.returncode == 0, pdf_res.stderr
    pdf_payload = json.loads(pdf_res.stdout)
    _assert_matches_schema(pdf_payload, COMMANDS["validate"]["result_schema"], path="$.validate")
    assert pdf_payload["fidelity"]["status"] == "not_checked"
    assert pdf_payload["fidelity"]["checked"] is False
    assert pdf_payload["fidelity"]["ok"] is False

    # 4. Tampered artifact via --artifact -> reports missing structure, exit code follows validate (0)
    tampered = tmp_path / "tampered.md"
    tampered.write_text("# Heading One\n\n## Heading Two\n\n## Heading Three\n", encoding="utf-8")
    tamp_res = _run_cli(
        [
            "validate", "md-no-export", "--fidelity",
            "--artifact", str(tampered), "--json", "--data-dir", str(data_dir),
        ],
        data_dir=data_dir,
    )
    assert tamp_res.returncode == 0, tamp_res.stderr
    tamp_payload = json.loads(tamp_res.stdout)
    assert tamp_payload["fidelity"]["ok"] is False
    by_k = {r["kind"]: r for r in tamp_payload["fidelity"]["rows"]}
    assert by_k["code_block"]["status"] == "pending"
    assert by_k["link"]["status"] == "pending"
