"""Windows: ending the program while it replaces a saved file must keep the file.

``ReplaceFileW`` left a moment without the file in about 3% of reads, and a
process ended in that moment lost the task: ``state.json`` was gone and the task
read as "does not exist" (batch resume after a kill, 2026-12-25).  A POSIX
rename can still hide the name for a moment, once in tens of thousands of
replacements, but Windows completes it after the process is ended.
"""
from __future__ import annotations

import os
from pathlib import Path
import random
import subprocess
import sys
import time

import pytest

from folith.storage import atomic_file

ROOT = Path(__file__).resolve().parent.parent
windows_only = pytest.mark.skipif(os.name != "nt", reason="Windows replacement semantics")

_REPLACE_FOREVER = """
import sys
from pathlib import Path
from folith.storage.atomic_file import replace_file
target = Path(sys.argv[1])
number = 0
while True:
    number += 1
    temp = target.with_name(f"next-{number % 4}.tmp")
    temp.write_bytes(b"%08d" % number * 512)
    replace_file(temp, target)
    if number == 1:
        print("ready", flush=True)
"""


def _writer(target: Path) -> subprocess.Popen:
    process = subprocess.Popen(
        [sys.executable, "-c", _REPLACE_FOREVER, str(target)], cwd=str(ROOT),
        stdout=subprocess.PIPE, text=True)
    assert process.stdout.readline().strip() == "ready"
    return process


def _whole(data: bytes) -> bool:
    return len(data) == 4096 and data == data[:8] * 512


@windows_only
def test_a_kill_while_the_file_is_missing_keeps_it(tmp_path):
    target = tmp_path / "state.json"
    target.write_bytes(b"00000000" * 512)
    process = _writer(target)
    reads = gaps = 0
    try:
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            try:
                with atomic_file._shared_reader(target, "rb") as stream:
                    data = stream.read()
            except FileNotFoundError:
                process.kill()
                process.wait(timeout=30)
                gaps += 1
                assert target.exists(), "ended while the file was missing: it is lost"
                assert _whole(target.read_bytes())
                # A two-step replacement shows a gap within a few dozen reads.
                assert gaps <= 5, f"{gaps} gaps in {reads} reads"
                process = _writer(target)
                continue
            except OSError:
                continue  # briefly refused, but still there
            reads += 1
            assert _whole(data)
        assert process.poll() is None, "the writer stopped early"
    finally:
        process.kill()
        process.wait(timeout=30)
    assert reads > 100


@windows_only
def test_a_volume_without_posix_rename_still_saves(tmp_path, monkeypatch):
    source, target = tmp_path / "next.tmp", tmp_path / "state.json"
    source.write_bytes(b"new")
    target.write_bytes(b"old")

    def unsupported(_source, _destination):
        raise atomic_file._win_os_error(87)

    monkeypatch.setattr(atomic_file, "_posix_rename_windows", unsupported)
    atomic_file.replace_file(source, target)
    assert target.read_bytes() == b"new" and not source.exists()


@windows_only
def test_names_outside_ascii_and_a_new_file(tmp_path):
    source, target = tmp_path / "下一个.tmp", tmp_path / "书 名.json"
    for content in (b"first", b"second"):  # new destination, then an existing one
        source.write_bytes(content)
        atomic_file._posix_rename_windows(source, target)
        assert target.read_bytes() == content and not source.exists()


@windows_only
def test_a_kill_during_replacement_keeps_the_file(tmp_path):
    chance = random.Random(20261225)
    lost = []
    for round_number in range(40):
        folder = tmp_path / str(round_number)
        folder.mkdir()
        target = folder / "state.json"
        target.write_bytes(b"00000000" * 512)
        process = _writer(target)
        time.sleep(chance.uniform(0.0, 0.05))
        process.kill()
        process.wait(timeout=30)
        if not target.exists():
            lost.append(sorted(path.name for path in folder.iterdir()))
        else:
            assert _whole(target.read_bytes())
    assert not lost, f"{len(lost)} of 40 kills lost the file: {lost[:3]}"
