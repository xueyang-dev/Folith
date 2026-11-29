"""#652: Windows credential files carry an explicit owner-only DACL.

POSIX keeps the P11 0600 creation contract; Windows unit tests run on the
``windows-latest`` runner via the persistence risk regression in PR Fast Checks
and assert the *actual* SDDL, not a mock.  The real-machine cross-account
check (icacls/Get-Acl under %LOCALAPPDATA% and a custom D:\\ data dir) remains
a native acceptance item for W -- a CI VM cannot prove sibling-account
unreadability.  All data here is synthetic.
"""
from __future__ import annotations

import os
import pathlib
import re
import stat

import pytest

from folith.engine import credential_file

NEW_VALUE = "new-synthetic-key"
SYSTEM_SID = "S-1-5-18"
ADMINS_SID = "S-1-5-32-544"
FORBIDDEN_SIDS = (
    "S-1-1-0",  # Everyone
    "S-1-5-11",  # Authenticated Users
    "S-1-5-32-545",  # BUILTIN\\Users
)
# SDDL renders well-known SIDs as short aliases; normalise before asserting.
_SDDL_ALIASES = {
    "SY": "S-1-5-18",
    "BA": "S-1-5-32-544",
    "WD": "S-1-1-0",
    "AU": "S-1-5-11",
    "BU": "S-1-5-32-545",
}


def _ace_sids(sddl: str) -> set[str]:
    """Return the effective SIDs of every ACE (alias or full SID form)."""
    result = set()
    for ace in re.findall(r"\(([^)]*)\)", sddl):
        fields = ace.split(";")
        if len(fields) >= 6 and re.fullmatch(r"A[D]?", fields[0]):
            sid = fields[-1]
            result.add(_SDDL_ALIASES.get(sid, sid))
    return result


def _windows_sddl(path: pathlib.Path) -> str:
    """Read the file's DACL as SDDL using Win32 (no pywin32 dependency)."""
    import ctypes
    from ctypes import wintypes

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    advapi32.GetSecurityInfo.argtypes = [
        wintypes.HANDLE, ctypes.c_int, wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p)]
    advapi32.GetSecurityInfo.restype = wintypes.DWORD
    advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW.argtypes = [
        ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.DWORD)]
    advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW.restype = wintypes.BOOL
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p

    handle = kernel32.CreateFileW(
        str(path), 0x80000000, 0x1 | 0x2 | 0x4, None, 3, 0, None)
    if handle == wintypes.HANDLE(-1).value:  # INVALID_HANDLE_VALUE
        raise OSError(ctypes.get_last_error(), f"cannot open {path}")
    try:
        descriptor = ctypes.c_void_p()
        # OWNER | DACL so the SDDL starts with "O:" and shows the full DACL.
        info = 0x1 | 0x4
        error = advapi32.GetSecurityInfo(
            handle, 1, info, None, None, None, None, ctypes.byref(descriptor))
        if error or not descriptor.value:
            raise OSError(error or 5, "GetSecurityInfo failed")
        try:
            text = ctypes.c_void_p()
            if not advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW(
                    descriptor, 1, info, ctypes.byref(text), None):
                raise OSError(ctypes.get_last_error(), "SDDL conversion failed")
            if not text.value:
                raise OSError("SDDL conversion returned an empty string")
            sddl = ctypes.wstring_at(text.value)
            kernel32.LocalFree(text)
            return sddl
        finally:
            kernel32.LocalFree(descriptor)
    finally:
        kernel32.CloseHandle(handle)


@pytest.mark.skipif(os.name != "nt", reason="real Windows DACL assertion")
def test_windows_dacl_owner_only_and_preserved(tmp_path):
    """Fresh and replaced credential files have no inherited/foreign ACEs."""
    path = tmp_path / "provider_config.json"
    credential_file.write_credential_json(path, {"api_key": NEW_VALUE})
    first = _windows_sddl(path)
    assert first.startswith("O:"), first
    assert "D:P" in first, first  # protected: inheritance disabled
    effective = _ace_sids(first)
    assert SYSTEM_SID in effective and ADMINS_SID in effective, (first, effective)
    assert not (effective & set(FORBIDDEN_SIDS)), (first, effective)
    assert "FA" in first or "(F)" in first, first  # GENERIC_ALL

    credential_file.write_credential_json(path, {"api_key": "second-synthetic-key"})
    second = _windows_sddl(path)
    assert second == first, (first, second)
    assert "second-synthetic-key" in path.read_text(encoding="utf-8")
    assert not list(tmp_path.glob("*.tmp"))


def test_posix_mode_unchanged(tmp_path):
    """POSIX keeps 0600 creation and never imports the Windows boundary."""
    if os.name != "posix":
        pytest.skip("POSIX mode assertion")
    path = tmp_path / "ocr_online_config.json"
    credential_file.write_credential_json(path, {"api_key": NEW_VALUE})
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert NEW_VALUE in path.read_text(encoding="utf-8")


def test_stale_loose_tmp_never_receives_new_value(tmp_path):
    path = tmp_path / "provider_config.json"
    stale = pathlib.Path(str(path) + ".tmp")
    stale.write_text("old", encoding="utf-8")
    stale.chmod(0o644)
    credential_file.write_credential_json(path, {"api_key": NEW_VALUE})
    assert NEW_VALUE in path.read_text(encoding="utf-8")
    assert stale.read_text(encoding="utf-8") == "old"


def test_dacl_failure_fails_closed_and_cleans_temp(tmp_path, monkeypatch):
    """A DACL error must abort the write, keep the old file and leave no tmp."""
    path = tmp_path / "provider_config.json"
    path.write_text('{"api_key": "original"}', encoding="utf-8")

    def broken_dacl(_path):
        raise OSError("simulated DACL failure")

    import sys
    import types

    module = types.ModuleType("folith.storage.windows_credential_dacl")
    module.apply_owner_only_dacl = broken_dacl
    monkeypatch.setitem(sys.modules,
                        "folith.storage.windows_credential_dacl", module)
    monkeypatch.setattr(credential_file, "_WINDOWS", True)
    with pytest.raises(OSError, match="simulated DACL failure"):
        credential_file.write_credential_json(path, {"api_key": NEW_VALUE})
    assert path.read_text(encoding="utf-8") == '{"api_key": "original"}'
    assert not list(tmp_path.glob("*.tmp"))


def test_replace_failure_keeps_original_and_cleans_new_temp(tmp_path, monkeypatch):
    path = tmp_path / "provider_config.json"
    path.write_text('{"api_key": "original"}', encoding="utf-8")
    real_replace = pathlib.Path.replace

    def failing_replace(self, target):
        if self.name != path.name and str(self).endswith(".tmp"):
            raise OSError("simulated replace failure")
        return real_replace(self, target)

    monkeypatch.setattr(pathlib.Path, "replace", failing_replace)
    with pytest.raises(OSError, match="simulated"):
        credential_file.write_credential_json(path, {"api_key": NEW_VALUE})
    assert path.read_text(encoding="utf-8") == '{"api_key": "original"}'
    assert not list(tmp_path.glob("*.tmp"))


def test_both_save_entries_use_the_helper(monkeypatch):
    import core
    from folith.engine import ocr_config

    called = []
    monkeypatch.setattr(credential_file, "write_credential_json",
                        lambda p, payload: called.append(p.name))
    monkeypatch.setattr(core, "load_provider_config", lambda: {})
    monkeypatch.setattr(core, "_ensure_output_dir", lambda: None)
    core.save_provider_config("p", "m", "k")
    ocr_config.save_ocr_online_config(provider="p", model="m", api_key="k")
    assert called == ["provider_config.json", "ocr_online_config.json"]
