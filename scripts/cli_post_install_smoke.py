#!/usr/bin/env python3
"""Installed-wheel CLI smoke for OC-239.

Exercises the documented CLI-only path from an empty HOME with no pre-created
data directory: init -> create a local mock connection -> paged translation ->
export.  The workspace path contains spaces and Chinese, and a synthetic API
key must never appear in stdout/stderr, JSON events, task state or logs.

Run with the installed environment's interpreter and console script:

    /path/to/venv/bin/python scripts/cli_post_install_smoke.py \
        --folith /path/to/venv/bin/folith

The mock model server reuses the repository's deterministic D0 endpoint; the
CLI itself is started from the installed console script in an isolated cwd and
environment with no PYTHONPATH.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

SECRET = "SYNTHETIC-POSTINSTALL-CONNECTION-239f0a"
KEY_ENV = "FOLITH_POST_INSTALL_SMOKE_KEY"
SOURCE_TEXT = (
    "Page {page}. Ecological succession shapes the first paragraph and describes "
    "how plant communities change over time after disturbance. It mentions "
    "restoration and monitoring across several decades of field observations. "
    "The second sentence adds context about soil nutrients and seed dispersal "
    "for the study area."
)


def _fail(message: str, result: subprocess.CompletedProcess[str] | None = None) -> None:
    detail = ""
    if result is not None:
        detail = f"\nrc={result.returncode}\nstdout={result.stdout}\nstderr={result.stderr}"
    raise SystemExit(f"POST-INSTALL CLI SMOKE FAILED: {message}{detail}")


def _tree_digest(root: Path) -> dict[str, str]:
    digest: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        if path.is_dir():
            digest[path.relative_to(root).as_posix() + "/"] = "dir"
        else:
            digest[path.relative_to(root).as_posix()] = hashlib.sha256(
                path.read_bytes()).hexdigest()
    return digest


def _run(env: dict[str, str], workdir: Path, cmd: list[str], args: list[str], *,
         expect: int = 0, timeout: float = 300.0) -> tuple[dict, str, str]:
    result = subprocess.run(
        [*cmd, *args], cwd=str(workdir), env=env, capture_output=True, text=True,
        encoding="utf-8", timeout=timeout, check=False)
    if result.returncode != expect:
        _fail(f"{cmd} {args} expected exit {expect}", result)
    combined = result.stdout + "\n" + result.stderr
    if SECRET in combined:
        _fail(f"secret leaked into CLI output/events for {args}", result)
    payload: dict = {}
    if "--json" in args or "--events" in args:
        lines = result.stdout.splitlines()
        if len(lines) != 1:
            _fail(f"{args} must print one JSON object on stdout", result)
        payload = json.loads(lines[0])
        if not isinstance(payload, dict):
            _fail(f"{args} JSON stdout was not an object", result)
    return payload, result.stdout, result.stderr


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folith", default=shutil.which("folith"),
                        help="installed folith console script")
    parser.add_argument("--workdir", default=None,
                        help="optional empty workspace directory (defaults to a temp dir)")
    args = parser.parse_args(argv)
    if not args.folith or not Path(args.folith).is_file():
        _fail("installed folith console script not found (pass --folith)")
    cli_cmd = [str(Path(args.folith))]
    workdir = (Path(args.workdir).resolve() if args.workdir else
               Path(tempfile.mkdtemp(prefix="folith-post-install-")).resolve())
    workdir.mkdir(parents=True, exist_ok=True)
    home = workdir / "空 白 HOME 用户"

    try:
        import pymupdf  # noqa: PLC0415
        from d0_fake_llm_server import serve  # noqa: PLC0415
    except Exception as exc:  # noqa: BLE001
        _fail(f"smoke harness dependencies unavailable: {exc}")

    env = dict(os.environ)
    for name in ("FOLITH_DESKTOP_DATA_DIR", "FOLITH_OUTPUT_DIR", "FOLITH_DESKTOP_LOG_DIR",
                 "XDG_DATA_HOME", "LOCALAPPDATA", "APPDATA", "PYTHONPATH"):
        env.pop(name, None)
    env["HOME"] = str(home)
    env["USERPROFILE"] = str(home)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["FOLITH_SKIP_ONBOARDING"] = "1"
    env[KEY_ENV] = SECRET
    env["NO_PROXY"] = "127.0.0.1,localhost"
    env["no_proxy"] = "127.0.0.1,localhost"

    server = serve(0, str(workdir / "gateway.jsonl"), 0.0)
    port = int(server.server_address[1])
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        help_result = subprocess.run(
            [*cli_cmd, "--help"], cwd=str(workdir), env=env, capture_output=True,
            text=True, encoding="utf-8", check=False, timeout=60)
        if help_result.returncode != 0 or "init" not in help_result.stdout:
            _fail("folith --help must exit 0 and list init", help_result)

        init_help = subprocess.run(
            [*cli_cmd, "init", "--help"], cwd=str(workdir), env=env,
            capture_output=True, text=True, encoding="utf-8", check=False, timeout=60)
        if init_help.returncode != 0 or "--data-dir" not in init_help.stdout:
            _fail("folith init --help must exit 0 and document --data-dir", init_help)

        schema, _, _ = _run(env, workdir, cli_cmd, ["schema", "--json"])
        if not any(entry.get("name") == "init" for entry in schema.get("commands") or []):
            _fail("schema must advertise the init command")

        doctor_before, _, _ = _run(env, workdir, cli_cmd, ["doctor", "--json"])
        check = doctor_before["checks"]["data_dir"]
        if check["ok"] is not False or not check["path"]:
            _fail("doctor before init must report the missing default data dir")
        default_dir = Path(check["path"])
        if default_dir.exists():
            _fail("doctor must not create the data directory")

        occupied = workdir / "占用 文件"
        occupied.write_text("plain file", encoding="utf-8")
        bad, _, _ = _run(env, workdir, cli_cmd,
                         ["init", "--data-dir", str(occupied), "--json"], expect=2)
        if bad.get("error", {}).get("code") != "data_dir_unusable":
            _fail("init with an occupied explicit path must fail data_dir_unusable")
        if "folith init" not in bad["error"].get("hint", ""):
            _fail("data_dir_unusable error must include an actionable repair hint")
        if default_dir.exists():
            _fail("explicit bad dir must not fall back to the default data dir")

        init_payload, _, _ = _run(env, workdir, cli_cmd,
                                  ["init", "--json", "--events", "jsonl"])
        if init_payload.get("command") != "init" or init_payload.get("created") is not True:
            _fail("first init must create the default data directory")
        if init_payload.get("data_dir") != str(default_dir) or not default_dir.is_dir():
            _fail("init did not create the doctor-reported default directory")
        again, _, _ = _run(env, workdir, cli_cmd, ["init", "--json"])
        if again.get("created") is not False or again.get("data_dir") != str(default_dir):
            _fail("repeated init must be idempotent")

        added, _, _ = _run(env, workdir, cli_cmd, [
            "connections", "add", "--name", "本地 模拟", "--provider", "Local Gateway",
            "--model", "demo", "--api-key-env", KEY_ENV,
            "--base-url", f"http://127.0.0.1:{port}/v1", "--json", "--events", "jsonl"])
        rows = added.get("connections") or []
        if len(rows) != 1 or rows[0].get("name") != "本地 模拟":
            _fail("connections add --json must return the saved public selector")
        listed, _, _ = _run(env, workdir, cli_cmd, ["connections", "--json"])
        if [row.get("name") for row in listed.get("connections") or []] != ["本地 模拟"]:
            _fail("connections --json must list the saved connection")

        source = workdir / "输入 目录" / "样 书.pdf"
        source.parent.mkdir(parents=True, exist_ok=True)
        document = pymupdf.open()
        try:
            for page_number in range(1, 5):
                page = document.new_page()
                page.insert_text((72, 72), SOURCE_TEXT.format(page=page_number))
            document.save(str(source))
        finally:
            document.close()

        ran, _, _ = _run(env, workdir, cli_cmd, [
            "run", str(source), "--pages", "2-3", "--target", "简体中文",
            "--preset", "fast", "--connection", "本地 模拟", "--json", "--events", "jsonl"])
        job_id = str(ran.get("job_id") or "")
        if not job_id or ran.get("status") != "completed":
            _fail("paged run did not complete the translation task")
        if ran.get("page_range") != "2-3" or not (ran.get("page_scope") or {}).get("partial"):
            _fail("run result must record the partial page range 2-3")

        shown, _, _ = _run(env, workdir, cli_cmd, ["show", job_id, "--json"])
        if shown.get("page_range") != "2-3" or shown.get("source_total_pages") != 4:
            _fail("show --json must retain the page range and source total pages")

        provider_config = default_dir / "provider_config.json"
        task_state = default_dir / job_id / "state.json"
        before_reinit = provider_config.read_bytes(), task_state.read_bytes()
        reinit, _, _ = _run(env, workdir, cli_cmd, ["init", "--json"])
        if reinit.get("created") is not False:
            _fail("repeated init after connection/task must report existing directory")
        if (provider_config.read_bytes(), task_state.read_bytes()) != before_reinit:
            _fail("repeated init must not overwrite saved connections or tasks")

        output_dir = workdir / "输出 目录"
        exported, _, _ = _run(env, workdir, cli_cmd, [
            "export", job_id, "--working", "--output", str(output_dir), "--json"])
        files = exported.get("files") or []
        if not files or any(not (output_dir / item["name"]).is_file() for item in files):
            _fail("export must write the working delivery files")
        if exported.get("page_range") != "2-3":
            _fail("export result must keep page_range 2-3")
    finally:
        server.shutdown()
        server.server_close()

    for path in sorted(workdir.rglob("*")):
        if not path.is_file() or path.name == "provider_config.json":
            continue
        if SECRET.encode("utf-8") in path.read_bytes():
            _fail(f"secret leaked into file {path}")
    if not (workdir / "gateway.jsonl").is_file():
        _fail("mock local gateway was not called")
    print(f"post-install CLI smoke: PASS ({workdir})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
