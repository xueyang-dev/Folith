"""Isolated worktrees for the two revisions under comparison.

Every measurement runs in its own ``git worktree`` under the system temporary
directory, so the operator's checkout is never touched and the two revisions
cannot share an import path, a data directory or a Qt settings file.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path


class RevisionError(RuntimeError):
    pass


def run_git(root: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(root), *args], check=check, capture_output=True,
        text=True, encoding="utf-8", errors="replace")


def repo_root(start: Path | None = None) -> Path:
    current = (start or Path(__file__).resolve()).resolve()
    for candidate in [current, *current.parents]:
        if (candidate / ".git").exists():
            return candidate
    raise RevisionError(f"not inside a git work tree: {current}")


def resolve_rev(root: Path, rev: str) -> str:
    result = run_git(root, "rev-parse", "--verify", f"{rev}^{{commit}}", check=False)
    if result.returncode != 0:
        raise RevisionError(
            f"cannot resolve revision {rev!r}: {result.stderr.strip()}")
    return result.stdout.strip()


def short_sha(root: Path, sha: str) -> str:
    result = run_git(root, "rev-parse", "--short=10", sha, check=False)
    return result.stdout.strip() or sha[:10]


def fetch(root: Path) -> None:
    run_git(root, "fetch", "origin", "--prune", check=False)


@dataclass
class Worktree:
    label: str
    rev: str
    sha: str
    path: Path
    frozen_app: Path | None = None

    @property
    def short(self) -> str:
        return self.sha[:10]


def create_worktree(root: Path, rev: str, base_dir: Path, label: str) -> Worktree:
    sha = resolve_rev(root, rev)
    path = Path(base_dir) / label
    if path.exists():
        shutil.rmtree(path, ignore_errors=True)
    result = run_git(root, "worktree", "add", "--detach", str(path), sha,
                     check=False)
    if result.returncode != 0:
        raise RevisionError(
            f"git worktree add failed for {rev!r}: {result.stderr.strip()}")
    return Worktree(label=label, rev=rev, sha=sha, path=path)


def remove_worktree(root: Path, path: Path) -> None:
    if not path.exists():
        return
    result = run_git(root, "worktree", "remove", "--force", str(path),
                     check=False)
    if result.returncode != 0:
        # A removed directory can leave a stale administrative entry; prune it
        # so a later run of the same kit can reuse the branch.
        shutil.rmtree(path, ignore_errors=True)
        run_git(root, "worktree", "prune", check=False)


class TempRoot:
    """A temporary directory that is removed unless the caller keeps it."""

    def __init__(self, *, keep: bool = False, prefix: str = "folith-uv-") -> None:
        self.path = Path(tempfile.mkdtemp(prefix=prefix))
        self.keep = keep

    def subdir(self, name: str) -> Path:
        path = self.path / name
        path.mkdir(parents=True, exist_ok=True)
        return path

    def cleanup(self) -> None:
        if self.keep:
            return
        shutil.rmtree(self.path, ignore_errors=True)


def safe_data_dir(path: Path, temp_root: Path) -> Path:
    """Refuse any data directory that is not under the kit's temporary root."""
    resolved = Path(path).expanduser().resolve()
    root = Path(temp_root).expanduser().resolve()
    if resolved != root and root not in resolved.parents:
        raise RevisionError(
            f"refusing data directory outside the kit temp root: {resolved}")
    forbidden = Path.home() / "Library" / "Application Support" / "Folith"
    if resolved == forbidden.resolve() or forbidden.resolve() in resolved.parents:
        raise RevisionError(
            f"refusing the operator's real Folith data directory: {resolved}")
    return resolved


def python_for(root: Path) -> Path:
    """The interpreter that can import this checkout's dependencies.

    Prefer the current interpreter; fall back to the repository venv when the
    kit was started with a bare ``python3``.
    """
    import sys

    candidates = [Path(sys.executable), Path(root) / "venv" / "bin" / "python",
                  Path(root) / "venv" / "Scripts" / "python.exe"]
    for candidate in candidates:
        if not candidate.exists():
            continue
        probe = subprocess.run(
            [str(candidate), "-c", "import PySide6, core"],
            cwd=str(root), capture_output=True, text=True,
            env=dict(os.environ, PYTHONPATH=str(root)))
        if probe.returncode == 0:
            return candidate
    raise RevisionError(
        "no Python interpreter can import PySide6 and core; run the kit with "
        "the repository venv (venv/bin/python scripts/uv/run_uv.py ...)")
