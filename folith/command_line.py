"""Shell-safe CLI command hints shared by the CLI and application layer.

Error recovery text is meant to be copied and run.  Paths can contain spaces
and Chinese characters, and the active data directory must survive from the
failing invocation into the suggested next command.  Keeping the quoting and
flag assembly in one tiny, stdlib-only module avoids drifting per error site.
"""
from __future__ import annotations

import os
import shlex
import subprocess
from typing import Any, Optional


def shell_token(value: Any, *, platform: Optional[str] = None) -> str:
    text = str(value)
    active = os.name if platform is None else platform
    if active == "nt":
        return subprocess.list2cmdline([text])
    return shlex.quote(text)


def format_cli(*args: Any, data_dir: Any = None,
               platform: Optional[str] = None) -> str:
    """Build a directly executable ``folith ...`` command string."""
    tokens = ["folith"]
    for arg in args:
        if arg is None:
            continue
        tokens.append(shell_token(arg, platform=platform))
    if data_dir is not None:
        tokens.extend(["--data-dir", shell_token(data_dir, platform=platform)])
    return " ".join(tokens)


def status_command(job_id: Any, data_dir: Any) -> str:
    return format_cli("status", job_id, "--json", data_dir=data_dir)


def jobs_command(data_dir: Any) -> str:
    return format_cli("jobs", "--json", data_dir=data_dir)


def show_command(job_id: Any, data_dir: Any) -> str:
    return format_cli("show", job_id, "--json", data_dir=data_dir)


def resume_command(job_id: Any, data_dir: Any, *, connection: Any = None) -> str:
    args = ["resume", job_id]
    if connection:
        args += ["--connection", connection]
    args.append("--json")
    return format_cli(*args, data_dir=data_dir)


def export_command(job_id: Any, data_dir: Any, *, working: bool = False,
                   snapshot: Optional[int] = None, output_dir: Any = "",
                   dry_run: bool = False) -> str:
    args = ["export", job_id]
    if working:
        args.append("--working")
    elif snapshot is not None:
        args += ["--snapshot", snapshot]
    if str(output_dir or "").strip():
        args += ["--output", output_dir]
    if dry_run:
        args.append("--dry-run")
    args.append("--json")
    return format_cli(*args, data_dir=data_dir)


def propose_command(job_id: Any, data_dir: Any, changes_path: Any, *,
                    dry_run: bool = False) -> str:
    args = ["propose", job_id, "--changes", changes_path]
    if dry_run:
        args.append("--dry-run")
    args.append("--json")
    return format_cli(*args, data_dir=data_dir)


def schema_command(command: Any = None, data_dir: Any = None) -> str:
    args = ["schema"]
    if command:
        args.append(command)
    args.append("--json")
    return format_cli(*args, data_dir=data_dir)


def connections_command(data_dir: Any) -> str:
    return format_cli("connections", "--json", data_dir=data_dir)


def doctor_command(data_dir: Any) -> str:
    return format_cli("doctor", "--json", data_dir=data_dir)


def segments_command(job_id: Any, data_dir: Any) -> str:
    return format_cli("segments", job_id, "--json", data_dir=data_dir)


def findings_command(job_id: Any, data_dir: Any) -> str:
    return format_cli("findings", job_id, "--json", data_dir=data_dir)
