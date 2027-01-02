"""Atomic export write invariants across CLI and workspace export paths (#1098).

Verifies:
1. New files inherit the active process umask without mutating global umask;
   overwrites preserve the existing file's POSIX mode.
2. Long UTF-8 / Chinese filenames near the 255-byte filesystem limit succeed
   because temporary files use a fixed short prefix and never a formal extension.
3. All 5 export write sites survive mid-write OSError(ENOSPC) without corrupting
   existing files, leaving half-written files, or leaving temp files behind, and
   multi-file partial failures name the failed file while keeping earlier files.
4. CLI non-overwrite protection rejects files created between pre-check and commit
   (TOCTOU race) without overwriting them.
5. Simulated Windows locked-file PermissionError reports a clear error while
   keeping the existing file intact and removing temp files.
"""
from __future__ import annotations

import errno
import json
import os
import re
import stat
import sys
from pathlib import Path
from typing import List

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import core  # noqa: E402
from folith.application import cli_run, commands, operations, workspace  # noqa: E402
from folith.application.cli_ops import CliCommandError  # noqa: E402
from folith.application.errors import AdapterError  # noqa: E402
from folith.tabular import pipeline as tab_pipe  # noqa: E402


def _make_translated_csv_job(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, job_id: str) -> tuple[Path, int]:
    data_dir = tmp_path / f"data_{job_id}"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("FOLITH_OUTPUT_DIR", str(data_dir))
    monkeypatch.setenv("FOLITH_DESKTOP_DATA_DIR", str(data_dir))
    monkeypatch.setattr(core, "OUTPUT_DIR", data_dir)

    raw = (
        "ID,Source,Target,Comment\n"
        "k0,Hello #0,,note0\n"
        "k1,Hello #1,,note1\n"
    ).encode("utf-8")
    mapping = {"has_header": True, "columns": {0: "id", 1: "source", 2: "target", 3: "comment"}}
    commands.import_document(
        "sample.csv",
        raw,
        {
            "target_lang": "简体中文",
            "deliver_original_tabular": True,
            "deliver_plain_docx": False,
            "deliver_bilingual_docx": False,
        },
        job_id=job_id,
    )
    state = core.load_job_state(job_id)
    assert isinstance(state, dict)
    state["tabular"] = {
        "version": 1,
        "format": "csv",
        "source_sha256": "",
        "mapping": mapping,
        "retranslate_existing": False,
        "unit_ids": [],
        "mapping_confirmed": True,
    }
    paras, _, report = core.extract_document_paragraphs_with_report(
        "sample.csv", raw, tabular_mapping=mapping
    )
    state["extraction_report"] = report
    tab_pipe.apply_extraction_to_state(state, report)
    segments, _ = core._apply_source_segmentation(state, paras)
    state["paras"] = segments
    state["p1_done"] = True
    state["p3_md"] = "# 审校报告\n\n这是完整的报告正文内容。\n" * 20
    dc = dict(state.get("delivery_config") or core.default_delivery_config())
    dc["deliver_original_tabular"] = True
    dc["deliver_plain_docx"] = False
    dc["deliver_bilingual_docx"] = False
    state["delivery_config"] = dc
    core.save_job_state(job_id, state)

    def fake_llm(_p, _k, _m, _sp, up, **_kw):
        from folith.batch_alignment import numbered_prompt

        up = numbered_prompt(up)
        marker = "【待翻译段落（按序号返回等长数组）】\n"
        idx = up.rfind(marker)
        srcs = [
            m.group(1)
            for line in up[idx + len(marker) :].splitlines()
            if (m := re.match(r"^\d+\.\s+(.*)$", line))
        ]
        return json.dumps([f"译文:{s}" for s in srcs], ensure_ascii=False)

    monkeypatch.setattr(core, "call_llm", fake_llm)
    fresh = core.load_job_state(job_id)
    core.translate_stage(
        fresh,
        job_id,
        [],
        "OpenAI",
        "sk-fake",
        "gpt-fake",
        "简体中文",
        "",
        False,
        batch_size=4,
        use_tm=False,
        use_translation_cache=False,
        knowledge_feedback=False,
        translation_concurrency=1,
    )
    fresh["p2_done"] = True
    core.save_job_state(job_id, fresh)
    snap = core.create_delivery_snapshot(
        job_id,
        core.load_job_state(job_id),
        target_lang="简体中文",
        provider="OpenAI",
        model="gpt-fake",
    )
    return data_dir, int(snap["snapshot_version"])


def _leftover_temp_files(directory: Path) -> List[Path]:
    return [
        p
        for p in directory.iterdir()
        if p.name.startswith(".") or p.suffix in (".part", ".tmp")
    ]


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode/umask semantics")
def test_atomic_write_permissions_follow_umask_and_preserve_existing_without_calling_umask(
    tmp_path: Path, monkeypatch
):
    """New files must match normal open() permissions (not 0600) without mutating os.umask;
    overwrites must preserve the target's existing permission bits.
    """
    ref_file = tmp_path / "reference.txt"
    ref_file.write_bytes(b"reference")
    expected_new_mode = stat.S_IMODE(ref_file.stat().st_mode)

    def forbid_umask(*_a, **_kw):
        raise AssertionError("os.umask must never be called (unsafe in multithreaded processes)")

    monkeypatch.setattr(os, "umask", forbid_umask)

    # 1. Brand-new file follows current umask (e.g. 0644, not mkstemp's 0600)
    new_target = tmp_path / "exported_new.csv"
    workspace._write_bytes_atomically(new_target, b"hello,world\n")
    actual_new_mode = stat.S_IMODE(new_target.stat().st_mode)
    assert actual_new_mode == expected_new_mode, (
        f"Expected mode {oct(expected_new_mode)}, got {oct(actual_new_mode)}"
    )

    # 2. Overwriting an existing file preserves its custom mode (e.g. 0640)
    existing_target = tmp_path / "exported_existing.csv"
    existing_target.write_bytes(b"old")
    os.chmod(existing_target, 0o640)
    workspace._write_bytes_atomically(existing_target, b"new-content")
    assert existing_target.read_bytes() == b"new-content"
    assert stat.S_IMODE(existing_target.stat().st_mode) == 0o640


def test_atomic_write_handles_long_chinese_filename_near_255_byte_limit(
    tmp_path: Path, monkeypatch
):
    """Long Chinese (244 UTF-8 bytes) and 248-char filenames near the 255-byte/char limit
    must succeed because temp names use a fixed short prefix (never the full target name)
    and never carry a formal export extension.
    """
    seen_temp_names: List[str] = []
    real_open = os.open

    def spy_open(path, flags, mode=0o777, *a, **kw):
        p = Path(path)
        if p.parent.resolve() == tmp_path.resolve():
            seen_temp_names.append(p.name)
        return real_open(path, flags, mode, *a, **kw)

    monkeypatch.setattr(os, "open", spy_open)

    # 1. 80 Chinese chars + ".csv" = 244 UTF-8 bytes (on Linux ext4 old temp name would be 259 > 255)
    long_zh = ("长" * 80) + ".csv"
    assert len(long_zh.encode("utf-8")) == 244
    target_zh = tmp_path / long_zh
    payload = "编号,原文,译文\n1,hi,你好\n".encode("utf-8")
    workspace._write_bytes_atomically(target_zh, payload)
    assert target_zh.read_bytes() == payload

    # 2. 244 ASCII chars + ".csv" = 248 chars (fails on BOTH macOS APFS and Linux with old full-name temp)
    long_ascii = ("a" * 244) + ".csv"
    target_ascii = tmp_path / long_ascii
    workspace._write_bytes_atomically(target_ascii, payload)
    assert target_ascii.read_bytes() == payload

    assert len(seen_temp_names) >= 2
    for name in seen_temp_names:
        assert len(name.encode("utf-8")) <= 64, f"Temp filename too long: {name!r}"
        assert "长" not in name and "aaaa" not in name, f"Temp filename embeds target name: {name!r}"
        assert not name.endswith(".csv"), f"Temp filename must not use formal extension: {name!r}"
    assert _leftover_temp_files(tmp_path) == []


def test_enospc_mid_write_all_5_export_sites_keep_old_files_intact_and_clean_temps(
    tmp_path: Path, monkeypatch
):
    """Injecting OSError(ENOSPC) halfway through writing at all 5 export sites must:
    - keep existing files byte-for-byte intact (where overwriting),
    - never leave a half-written target file or leftover temp file,
    - report the failing filename in the appropriate error type (AdapterError / CliCommandError).
    """
    job_id = "enospc-5sites"
    data_dir, version = _make_translated_csv_job(tmp_path, monkeypatch, job_id)
    old_bytes = b"ORIGINAL_INTACT_EXPORT_CONTENT_DO_NOT_TRUNCATE\n"

    # Helper: simulate ENOSPC halfway through writing bytes via os.fdopen / Path.write_bytes / shutil.copy2
    class _HalfWriteEnospcStream:
        def __init__(self, real_fh):
            self._real = real_fh

        def write(self, b):
            data = bytes(b)
            self._real.write(data[: max(1, len(data) // 2)])
            self._real.flush()
            raise OSError(errno.ENOSPC, "No space left on device")

        def flush(self):
            return self._real.flush()

        def fileno(self):
            return self._real.fileno()

        def close(self):
            return self._real.close()

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            self._real.close()
            return False

    def _patch_half_write_enospc(monkeypatch_ctx: pytest.MonkeyPatch, target_dir: Path, fail_on_call: int = 1):
        calls = {"n": 0}
        real_fdopen = os.fdopen
        real_write_bytes = Path.write_bytes
        import shutil as _shutil

        real_copy2 = _shutil.copy2
        target_dir_res = target_dir.resolve()

        def fake_fdopen(fd, mode="r", *a, **kw):
            fh = real_fdopen(fd, mode, *a, **kw)
            if "w" in mode:
                calls["n"] += 1
                if calls["n"] == fail_on_call:
                    return _HalfWriteEnospcStream(fh)
            return fh

        def fake_write_bytes(self: Path, data: bytes):
            if self.resolve().parent == target_dir_res:
                calls["n"] += 1
                if calls["n"] == fail_on_call:
                    half = bytes(data)[: max(1, len(data) // 2)]
                    with open(self, "wb") as fh:
                        fh.write(half)
                        fh.flush()
                    raise OSError(errno.ENOSPC, "No space left on device")
            return real_write_bytes(self, data)

        def fake_copy2(src, dst, *a, **kw):
            if Path(dst).resolve().parent == target_dir_res:
                calls["n"] += 1
                if calls["n"] == fail_on_call:
                    data = Path(src).read_bytes()
                    with open(dst, "wb") as fh:
                        fh.write(data[: max(1, len(data) // 2)])
                        fh.flush()
                    raise OSError(errno.ENOSPC, "No space left on device")
            return real_copy2(src, dst, *a, **kw)

        monkeypatch_ctx.setattr(os, "fdopen", fake_fdopen)
        monkeypatch_ctx.setattr(Path, "write_bytes", fake_write_bytes)
        monkeypatch_ctx.setattr(_shutil, "copy2", fake_copy2)

    # --- Site 1: workspace.export_report ---
    dir1 = tmp_path / "site1_report"
    dir1.mkdir()
    report_target = dir1 / "my_report.md"
    report_target.write_bytes(old_bytes)
    with monkeypatch.context() as mp:
        _patch_half_write_enospc(mp, dir1, fail_on_call=1)
        with pytest.raises(AdapterError) as exc1:
            workspace.export_report(job_id, "md", str(report_target))
    assert "my_report.md" in str(exc1.value)
    assert report_target.read_bytes() == old_bytes
    assert _leftover_temp_files(dir1) == []

    # --- Site 2: workspace._copy_delivery_assets_impl (operations.save_delivery_assets) ---
    dir2 = tmp_path / "site2_copy_delivery"
    dir2.mkdir()
    plan2 = workspace.delivery_save_plan(job_id, version, dir2)
    assert len(plan2["planned"]) >= 2
    first_target2 = plan2["planned"][0][2]
    second_target2 = plan2["planned"][1][2]
    first_target2.write_bytes(old_bytes)
    second_target2.write_bytes(old_bytes)
    with monkeypatch.context() as mp:
        # Fail on 2nd file: 1st file must be complete new content, 2nd must remain intact old_bytes
        _patch_half_write_enospc(mp, dir2, fail_on_call=2)
        with pytest.raises(AdapterError) as exc2:
            operations.save_delivery_assets(
                job_id, version, str(dir2), overwrite=True, confirmed=True, source=operations.SOURCE_GUI
            )
    assert second_target2.name in str(exc2.value)
    assert first_target2.read_bytes() == plan2["planned"][0][1].read_bytes()
    assert second_target2.read_bytes() == old_bytes
    assert _leftover_temp_files(dir2) == []

    # --- Site 3: workspace._export_current_assets_impl (operations.export_working_assets) ---
    dir3 = tmp_path / "site3_working"
    dir3.mkdir()
    plan3 = workspace.export_plan(job_id, dir3)
    assert len(plan3["names"]) >= 2
    target3_first = dir3 / plan3["names"][0]
    target3_second = dir3 / plan3["names"][1]
    target3_first.write_bytes(old_bytes)
    target3_second.write_bytes(old_bytes)
    with monkeypatch.context() as mp:
        _patch_half_write_enospc(mp, dir3, fail_on_call=2)
        with pytest.raises(AdapterError) as exc3:
            operations.export_working_assets(
                job_id, str(dir3), overwrite=True, confirmed=True, source=operations.SOURCE_GUI
            )
    assert target3_second.name in str(exc3.value)
    assert target3_first.read_bytes() != old_bytes and len(target3_first.read_bytes()) > 0
    assert target3_second.read_bytes() == old_bytes
    assert _leftover_temp_files(dir3) == []

    # --- Site 4: cli_run.export_job (working=True) ---
    dir4 = tmp_path / "site4_cli_working"
    dir4.mkdir()
    with monkeypatch.context() as mp:
        # Multi-file export: fail on 2nd file
        _patch_half_write_enospc(mp, dir4, fail_on_call=2)
        with pytest.raises(CliCommandError) as exc4:
            cli_run.export_job(
                job_id, data_dir, working=True, output_dir=str(dir4), formats=["original-tabular"]
            )
    # 1st file complete, 2nd file must NOT exist as a half-written file, error names the failed file
    written4 = sorted(p.name for p in dir4.iterdir())
    assert len(written4) == 1, f"Expected only 1 complete file, got: {written4}"
    assert _leftover_temp_files(dir4) == []
    assert any(tok in str(exc4.value) for tok in (".json", ".csv"))

    # --- Site 5: cli_run.export_job (snapshot=version) ---
    dir5 = tmp_path / "site5_cli_snapshot"
    dir5.mkdir()
    with monkeypatch.context() as mp:
        _patch_half_write_enospc(mp, dir5, fail_on_call=2)
        with pytest.raises(CliCommandError) as exc5:
            cli_run.export_job(
                job_id, data_dir, snapshot=version, output_dir=str(dir5), formats=["original-tabular"]
            )
    written5 = sorted(p.name for p in dir5.iterdir())
    assert len(written5) == 1, f"Expected only 1 complete file, got: {written5}"
    assert _leftover_temp_files(dir5) == []
    assert any(tok in str(exc5.value) for tok in (".json", ".csv"))


def test_cli_export_refuses_file_created_between_precheck_and_write(tmp_path: Path, monkeypatch):
    """TOCTOU guard: a same-name file appearing between pre-check and write must never be overwritten."""
    job_id = "toctou-cli"
    data_dir, version = _make_translated_csv_job(tmp_path, monkeypatch, job_id)
    sentinel = b"RACED_FILE_MUST_NOT_BE_OVERWRITTEN\n"

    for mode in ("working", "snapshot"):
        out_dir = tmp_path / f"toctou_{mode}"
        out_dir.mkdir()
        raced_name = "sample_translation.csv"
        injected = {"done": False}
        real_mkdir = Path.mkdir

        def race_create_file(
            self: Path,
            *a,
            _out_dir: Path = out_dir,
            _raced_name: str = raced_name,
            _injected: dict = injected,
            _real_mkdir=real_mkdir,
            **kw,
        ):
            res = _real_mkdir(self, *a, **kw)
            if not _injected["done"] and self.resolve() == _out_dir.resolve():
                _injected["done"] = True
                (_out_dir / _raced_name).write_bytes(sentinel)
            return res

        with monkeypatch.context() as mp:
            mp.setattr(Path, "mkdir", race_create_file)
            with pytest.raises(CliCommandError) as exc:
                if mode == "working":
                    cli_run.export_job(
                        job_id, data_dir, working=True, output_dir=str(out_dir), formats=["original-tabular"]
                    )
                else:
                    cli_run.export_job(
                        job_id, data_dir, snapshot=version, output_dir=str(out_dir), formats=["original-tabular"]
                    )
        assert exc.value.code == "export_not_ready"
        assert raced_name in str(exc.value)
        assert (out_dir / raced_name).read_bytes() == sentinel
        assert _leftover_temp_files(out_dir) == []


def test_windows_locked_target_permission_error_reports_clear_error_and_keeps_old_file(
    tmp_path: Path, monkeypatch
):
    """Simulated Windows PermissionError (WinError 32 / file in use) during os.replace must
    keep the existing file intact, clean up temp files, and raise a clear error.
    """
    job_id = "winlock-export"
    data_dir, version = _make_translated_csv_job(tmp_path, monkeypatch, job_id)
    old_bytes = b"OPEN_IN_EXCEL_DO_NOT_CORRUPT\n"

    def raise_win_locked(_src, _dst):
        err = PermissionError(errno.EACCES, "The process cannot access the file because it is being used by another process")
        err.winerror = 32
        raise err

    # 1. Workspace overwrite path (export_report)
    rep_dir = tmp_path / "win_rep"
    rep_dir.mkdir()
    rep_file = rep_dir / "locked_report.md"
    rep_file.write_bytes(old_bytes)
    with monkeypatch.context() as mp:
        mp.setattr(os, "replace", raise_win_locked)
        with pytest.raises(AdapterError) as exc_ws:
            workspace.export_report(job_id, "md", str(rep_file))
    assert "locked_report.md" in str(exc_ws.value)
    assert any(word in str(exc_ws.value) for word in ("占用", "权限"))
    assert rep_file.read_bytes() == old_bytes
    assert _leftover_temp_files(rep_dir) == []

    # 2. Workspace batch overwrite path (save_delivery_assets)
    batch_dir = tmp_path / "win_batch"
    batch_dir.mkdir()
    plan = workspace.delivery_save_plan(job_id, version, batch_dir)
    first_target = plan["planned"][0][2]
    first_target.write_bytes(old_bytes)
    with monkeypatch.context() as mp:
        mp.setattr(os, "replace", raise_win_locked)
        with pytest.raises(AdapterError) as exc_batch:
            operations.save_delivery_assets(
                job_id, version, str(batch_dir), overwrite=True, confirmed=True, source=operations.SOURCE_GUI
            )
    assert first_target.name in str(exc_batch.value)
    assert any(word in str(exc_batch.value) for word in ("占用", "权限"))
    assert first_target.read_bytes() == old_bytes
    assert _leftover_temp_files(batch_dir) == []


def test_non_overwrite_falls_back_on_any_link_oserror_and_uses_rename_on_windows(
    tmp_path: Path, monkeypatch
):
    """Non-overwrite commits must succeed when os.link raises EINVAL/EPERM/ENOTSUP
    (e.g. FAT32/exFAT/SMB), and on Windows must use os.rename directly without
    clobbering an existing file.
    """
    from folith.application import atomic_export

    # 1. POSIX: os.link raising EINVAL, EPERM, ENOTSUP all fall back cleanly
    for err_code in (errno.EINVAL, errno.EPERM, errno.ENOTSUP):
        sub = tmp_path / f"link_err_{err_code}"
        sub.mkdir()
        target = sub / "out.csv"

        def fail_link(_src, _dst, _code=err_code):
            raise OSError(_code, "hard link unsupported")

        with monkeypatch.context() as mp:
            mp.setattr(os, "link", fail_link)
            atomic_export.write_bytes_atomically(target, b"ok-data", overwrite=False)
        assert target.read_bytes() == b"ok-data"
        assert _leftover_temp_files(sub) == []

    # 2. Windows branch: uses os.rename directly; existing target raises FileExistsError and stays intact
    win_dir = tmp_path / "win_branch"
    win_dir.mkdir()
    existing = win_dir / "existing.csv"
    old_bytes = b"WINDOWS_EXISTING_DO_NOT_OVERWRITE\n"
    existing.write_bytes(old_bytes)
    fresh = win_dir / "fresh.csv"
    rename_calls: List[tuple[str, str]] = []

    def windows_like_rename(src, dst):
        rename_calls.append((str(src), str(dst)))
        if Path(dst).exists():
            raise FileExistsError(errno.EEXIST, "Cannot create a file when that file already exists", str(dst))
        os.replace(src, dst)

    def forbid_link(*_a, **_kw):
        raise AssertionError("Windows non-overwrite path must use os.rename, not os.link")

    with monkeypatch.context() as mp:
        mp.setattr(atomic_export, "_WINDOWS", True)
        mp.setattr(os, "rename", windows_like_rename)
        mp.setattr(os, "link", forbid_link)
        # Skip the pre-check once to verify os.rename itself prevents TOCTOU overwrite on Windows
        real_exists = Path.exists
        check_count = {"n": 0}

        def race_exists(self: Path):
            if self == existing and check_count["n"] < 2:
                check_count["n"] += 1
                return False
            return real_exists(self)

        mp.setattr(Path, "exists", race_exists)
        with pytest.raises(FileExistsError):
            atomic_export.write_bytes_atomically(existing, b"new-data", overwrite=False)
        assert existing.read_bytes() == old_bytes
        assert _leftover_temp_files(win_dir) == []
        assert len(rename_calls) == 1

        # Fresh file on Windows commits via os.rename
        atomic_export.write_bytes_atomically(fresh, b"fresh-win", overwrite=False)
        assert fresh.read_bytes() == b"fresh-win"
        assert _leftover_temp_files(win_dir) == []
        assert len(rename_calls) == 2


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink semantics")
def test_overwrite_symlink_preserves_symlink_and_updates_real_target(tmp_path: Path):
    """Overwriting a symlink target must keep the symlink intact and atomically
    replace the real target file in its own directory.
    """
    from folith.application import atomic_export

    real_dir = tmp_path / "real_dir"
    link_dir = tmp_path / "link_dir"
    real_dir.mkdir()
    link_dir.mkdir()
    real_file = real_dir / "actual.csv"
    real_file.write_bytes(b"old-real-content")
    link_file = link_dir / "export_link.csv"
    link_file.symlink_to(real_file)

    atomic_export.write_bytes_atomically(link_file, b"new-real-content", overwrite=True)

    assert link_file.is_symlink(), "Symlink was replaced by a regular file instead of updating target"
    assert link_file.resolve() == real_file.resolve()
    assert real_file.read_bytes() == b"new-real-content"
    assert link_file.read_bytes() == b"new-real-content"
    assert _leftover_temp_files(real_dir) == []
    assert _leftover_temp_files(link_dir) == []


@pytest.mark.skipif(os.name == "nt", reason="POSIX fchmod semantics")
def test_fchmod_failure_is_best_effort_and_does_not_fail_export(tmp_path: Path, monkeypatch):
    """If fchmod raises ENOTSUP on a mounted volume, overwrite must still succeed."""
    from folith.application import atomic_export

    target = tmp_path / "mounted.csv"
    target.write_bytes(b"old-data")
    os.chmod(target, 0o640)

    def fail_fchmod(_fd, _mode):
        raise OSError(errno.ENOTSUP, "Operation not supported")

    monkeypatch.setattr(os, "fchmod", fail_fchmod)
    atomic_export.write_bytes_atomically(target, b"updated-data", overwrite=True)
    assert target.read_bytes() == b"updated-data"
    assert _leftover_temp_files(tmp_path) == []


def test_fsync_called_ignores_unsupported_and_propagates_enospc_eio(tmp_path: Path, monkeypatch):
    """os.fsync must be called before closing; EINVAL/ENOTSUP are ignored while
    ENOSPC/EIO fail the export and leave the previous file intact.
    """
    from folith.application import atomic_export

    # 1. Normal write calls os.fsync
    fsync_calls: List[int] = []
    real_fsync = os.fsync

    def spy_fsync(fd):
        fsync_calls.append(fd)
        return real_fsync(fd)

    t1 = tmp_path / "normal.csv"
    with monkeypatch.context() as mp:
        mp.setattr(os, "fsync", spy_fsync)
        atomic_export.write_bytes_atomically(t1, b"synced", overwrite=True)
    assert len(fsync_calls) == 1
    assert t1.read_bytes() == b"synced"

    # 2. Unsupported fsync (EINVAL, ENOTSUP) is ignored
    for err_code in (errno.EINVAL, errno.ENOTSUP):
        t_unsup = tmp_path / f"unsup_{err_code}.csv"

        def fail_unsup(_fd, _code=err_code):
            raise OSError(_code, "fsync unsupported")

        with monkeypatch.context() as mp:
            mp.setattr(os, "fsync", fail_unsup)
            atomic_export.write_bytes_atomically(t_unsup, b"still-ok", overwrite=True)
        assert t_unsup.read_bytes() == b"still-ok"
        assert _leftover_temp_files(tmp_path) == []

    # 3. Fatal fsync errors (ENOSPC, EIO) propagate and preserve old file
    for err_code in (errno.ENOSPC, errno.EIO):
        t_fatal = tmp_path / f"fatal_{err_code}.csv"
        old = b"INTACT_BEFORE_FSYNC_ERROR\n"
        t_fatal.write_bytes(old)

        def fail_fatal(_fd, _code=err_code):
            raise OSError(_code, "disk failure")

        with monkeypatch.context() as mp:
            mp.setattr(os, "fsync", fail_fatal)
            with pytest.raises(OSError) as exc:
                atomic_export.write_bytes_atomically(t_fatal, b"new-content", overwrite=True)
        assert exc.value.errno == err_code
        assert t_fatal.read_bytes() == old
        assert _leftover_temp_files(tmp_path) == []
