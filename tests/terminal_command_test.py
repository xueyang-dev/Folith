# -*- coding: utf-8 -*-
"""#1096: Windows terminal command PATH management (isolated/fake registry only)."""
from __future__ import annotations

import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from folith.desktop import terminal_command as tc  # noqa: E402

PATH_KEY = tc.DEFAULT_PATH_KEY
MARKER_KEY = tc.DEFAULT_MARKER_KEY


def _long_value() -> str:
    parts = [r"%USERPROFILE%\AppData\Local\Microsoft\WindowsApps", r"C:\Tools\中文 路径\bin"]
    parts += ["C:\\Long Entries %03d\\" % i + ("segment" * 4) for i in range(55)]
    value = ";".join(parts)
    assert len(value) > 2000
    return value


def test_add_and_remove_keep_long_value_variables_and_neighbours():
    original = _long_value()
    entry = r"C:\Users\测试 用户\AppData\Local\Programs\Folith\bin"
    added = tc.add_path_entry(original, entry, platform="nt")
    assert len(added) > len(original) > 2000
    assert added.startswith(original + ";")
    assert tc.count_path_entries(added, entry, platform="nt") == 1
    assert tc.add_path_entry(added, entry, platform="nt") == added  # repeated install: no duplicate
    # Comparison expands variables, but the raw stored value never does.
    assert tc.path_contains(added, r"%USERPROFILE%\AppData\Local\Microsoft\WindowsApps", platform="nt")
    assert "%USERPROFILE%" in added
    # A sibling/prefix path must not be mistaken for our entry.
    assert not tc.path_contains(added, r"C:\Users\测试 用户\AppData\Local\Programs\Folith\bin-old", platform="nt")
    removed = tc.remove_path_entry(added, entry.upper(), platform="nt")
    assert removed == original
    assert "%USERPROFILE%" in removed


def test_trailing_separator_round_trips_exactly():
    original = r"%USERPROFILE%\bin;C:\Keep;"
    entry = r"C:\Folith\bin"
    added = tc.add_path_entry(original, entry, platform="nt")
    assert added == original + entry + ";"
    assert tc.remove_path_entry(added, entry, platform="nt") == original


def test_memory_backend_preserves_reg_expand_sz_and_upgrades_uninstalls():
    original = _long_value()
    backend = tc.MemoryRegistryBackend({
        (PATH_KEY, tc.DEFAULT_PATH_VALUE): (original, tc.REG_EXPAND_SZ),
    })
    old_entry = r"C:\Old\Folith\bin"
    first = tc.install_terminal_path(old_entry, backend=backend, platform="nt")
    assert first["ok"] and first["action"] == "added" and first["verified"]
    raw, reg_type = backend.read_value(PATH_KEY, tc.DEFAULT_PATH_VALUE)
    assert reg_type == tc.REG_EXPAND_SZ
    assert raw == original + ";" + old_entry
    assert "%USERPROFILE%" in raw and len(raw) > 2000
    path_writes = [w for w in backend.writes if w[0] == PATH_KEY]
    assert len(path_writes) == 1
    # Repeated install is a no-op on PATH (only the ownership marker may be rewritten).
    again = tc.install_terminal_path(old_entry, backend=backend, platform="nt")
    assert again["action"] == "unchanged" and not again["changed"]
    assert len([w for w in backend.writes if w[0] == PATH_KEY]) == 1
    raw2, reg_type2 = backend.read_value(PATH_KEY, tc.DEFAULT_PATH_VALUE)
    assert raw2 == raw and reg_type2 == tc.REG_EXPAND_SZ
    # Upgrade into another folder: PATH points at the new version only.
    new_entry = r"D:\Apps\Folith 0.9.1\bin"
    upgraded = tc.install_terminal_path(new_entry, backend=backend, platform="nt")
    assert upgraded["action"] == "updated" and upgraded["removed_old_entries"] == [old_entry]
    raw3, reg_type3 = backend.read_value(PATH_KEY, tc.DEFAULT_PATH_VALUE)
    assert reg_type3 == tc.REG_EXPAND_SZ
    assert raw3 == original + ";" + new_entry
    assert old_entry not in raw3 and tc.count_path_entries(raw3, new_entry, platform="nt") == 1
    # Uninstall removes only the owned entry and leaves the original value and type.
    removed = tc.uninstall_terminal_path(new_entry, backend=backend, platform="nt")
    assert removed["ok"] and removed["action"] == "removed" and removed["removed_entries"] == [new_entry]
    final, final_type = backend.read_value(PATH_KEY, tc.DEFAULT_PATH_VALUE)
    assert final == original and final_type == tc.REG_EXPAND_SZ
    assert backend.read_value(MARKER_KEY, tc.DEFAULT_MARKER_VALUE) is None
    assert tc.uninstall_terminal_path(new_entry, backend=backend, platform="nt")["action"] == "absent"


def test_memory_backend_preserves_reg_sz():
    original = r"C:\Windows\System32;C:\Users\张三\bin"
    backend = tc.MemoryRegistryBackend({(PATH_KEY, tc.DEFAULT_PATH_VALUE): (original, tc.REG_SZ)})
    entry = r"C:\Program Files\Folith 中文\bin"
    tc.install_terminal_path(entry, backend=backend, platform="nt")
    raw, reg_type = backend.read_value(PATH_KEY, tc.DEFAULT_PATH_VALUE)
    assert reg_type == tc.REG_SZ and raw == original + ";" + entry
    tc.uninstall_terminal_path("", backend=backend, platform="nt")
    raw2, reg_type2 = backend.read_value(PATH_KEY, tc.DEFAULT_PATH_VALUE)
    assert raw2 == original and reg_type2 == tc.REG_SZ


def test_missing_path_is_created_with_expand_sz_and_removed_when_empty():
    backend = tc.MemoryRegistryBackend()
    entry = r"C:\Folith\bin"
    result = tc.install_terminal_path(entry, backend=backend, platform="nt")
    assert result["action"] == "added"
    assert backend.read_value(PATH_KEY, tc.DEFAULT_PATH_VALUE) == (entry, tc.REG_EXPAND_SZ)
    tc.uninstall_terminal_path(entry, backend=backend, platform="nt")
    assert backend.read_value(PATH_KEY, tc.DEFAULT_PATH_VALUE) == ("", tc.REG_EXPAND_SZ)


def test_duplicate_entries_are_removed_together_on_uninstall_only():
    entry = r"C:\Folith\bin"
    original = entry + r";C:\Keep;" + entry.upper()
    backend = tc.MemoryRegistryBackend({(PATH_KEY, tc.DEFAULT_PATH_VALUE): (original, tc.REG_EXPAND_SZ)})
    installed = tc.install_terminal_path(entry, backend=backend, platform="nt")
    assert installed["action"] == "unchanged"
    removed = tc.uninstall_terminal_path("", backend=backend, platform="nt")
    assert removed["removed_entries"] and backend.read_value(PATH_KEY, tc.DEFAULT_PATH_VALUE)[0] == r"C:\Keep"


def test_verification_failure_rolls_back_original_path_and_type():
    original = r"%USERPROFILE%\bin;C:\Keep"
    entry = r"C:\Folith\bin"

    class CorruptingBackend(tc.MemoryRegistryBackend):
        def __init__(self):
            super().__init__({(PATH_KEY, tc.DEFAULT_PATH_VALUE): (original, tc.REG_EXPAND_SZ)})
            self.corrupt = True

        def write_value(self, key_path, value_name, value, reg_type):
            if key_path == PATH_KEY and self.corrupt:
                # Simulate a broken writer that drops the original variable reference/type once.
                self.corrupt = False
                value, reg_type = "C:\\Corrupted", tc.REG_SZ
            super().write_value(key_path, value_name, value, reg_type)

    backend = CorruptingBackend()
    with pytest.raises(tc.TerminalPathError):
        tc.install_terminal_path(entry, backend=backend, platform="nt")
    # The failing first write was restored by the rollback write.
    assert backend.read_value(PATH_KEY, tc.DEFAULT_PATH_VALUE) == (original, tc.REG_EXPAND_SZ)
    assert backend.read_value(MARKER_KEY, tc.DEFAULT_MARKER_VALUE) is None


def test_marker_is_required_to_identify_owned_entry_for_upgrade():
    original = r"C:\Other\tool\bin"
    backend = tc.MemoryRegistryBackend({(PATH_KEY, tc.DEFAULT_PATH_VALUE): (original, tc.REG_EXPAND_SZ)})
    # A marker written by an older install points at an old version.
    backend.write_value(MARKER_KEY, tc.DEFAULT_MARKER_VALUE, r"C:\OldFolth\bin", tc.REG_SZ)
    result = tc.install_terminal_path(r"C:\NewFolith\bin", backend=backend, platform="nt")
    raw = backend.read_value(PATH_KEY, tc.DEFAULT_PATH_VALUE)[0]
    assert result["removed_old_entries"] == []  # old path was not in PATH; only add new
    assert raw == original + r";C:\NewFolith\bin"


@pytest.mark.skipif(os.name != "nt", reason="Windows registry test")
def test_isolated_registry_key_preserves_raw_expand_sz_and_real_path_is_untouched():
    import winreg

    real_before = winreg.QueryValueEx(winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment"), "Path")[0]
    test_key = rf"Software\Folith-W136-Test-{uuid.uuid4().hex}"
    marker_key = test_key + r"\Marker"
    winreg.CloseKey(winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, test_key, 0, winreg.KEY_READ | winreg.KEY_SET_VALUE))

    def cleanup():
        for key_path in (marker_key, test_key):
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE) as k:
                    while True:
                        try:
                            name, _value, _type = winreg.EnumValue(k, 0)
                        except OSError:
                            break
                        winreg.DeleteValue(k, name)
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key_path)
            except OSError:
                pass

    try:
        original = _long_value()
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, test_key, 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, "Path", 0, winreg.REG_EXPAND_SZ, original)
        backend = tc.WindowsRegistryBackend()
        entry = r"C:\Program Files\Folith 中文 空格\bin"
        first = tc.install_terminal_path(entry, backend=backend, path_key=test_key,
                                         marker_key=marker_key)
        assert first["ok"] and first["action"] == "added" and first["reg_type"] == "REG_EXPAND_SZ"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, test_key, 0, winreg.KEY_READ) as k:
            raw, reg_type = winreg.QueryValueEx(k, "Path")
        assert int(reg_type) == winreg.REG_EXPAND_SZ
        assert raw == original + ";" + entry and "%USERPROFILE%" in raw and len(raw) > 2000
        again = tc.install_terminal_path(entry, backend=backend, path_key=test_key, marker_key=marker_key)
        assert again["action"] == "unchanged"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, test_key, 0, winreg.KEY_READ) as k:
            assert winreg.QueryValueEx(k, "Path")[0] == raw
        new_entry = r"D:\新版 本\Folith\bin"
        up = tc.install_terminal_path(new_entry, backend=backend, path_key=test_key, marker_key=marker_key)
        assert up["action"] == "updated"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, test_key, 0, winreg.KEY_READ) as k:
            raw2, reg_type2 = winreg.QueryValueEx(k, "Path")
        assert int(reg_type2) == winreg.REG_EXPAND_SZ and raw2 == original + ";" + new_entry
        tc.uninstall_terminal_path(new_entry, backend=backend, path_key=test_key, marker_key=marker_key)
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, test_key, 0, winreg.KEY_READ) as k:
            raw3, reg_type3 = winreg.QueryValueEx(k, "Path")
        assert raw3 == original and int(reg_type3) == winreg.REG_EXPAND_SZ
        assert backend.read_value(marker_key, tc.DEFAULT_MARKER_VALUE) is None
    finally:
        cleanup()
    real_after = winreg.QueryValueEx(winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment"), "Path")[0]
    assert real_after == real_before


def test_module_cli_version_runs_without_qt(tmp_path):
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["QT_QPA_PLATFORM"] = "offscreen"
    result = subprocess.run([sys.executable, "-m", "folith.desktop.terminal_command", "--version"],
                            cwd=str(ROOT), env=env, capture_output=True, text=True, encoding="utf-8", timeout=30, check=False)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert result.stdout.strip().startswith("folith ")
    assert "PySide6" not in result.stderr
