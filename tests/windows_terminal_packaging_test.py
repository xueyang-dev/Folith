# -*- coding: utf-8 -*-
"""#1096: static contracts for the Windows console companion and PATH ownership."""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _text(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8-sig")


def test_gui_spec_keeps_windowed_exe_and_documents_shared_console_runtime():
    spec = _text("packaging/folith-qt.spec")
    assert "console=False" in spec
    assert "folith-console.spec" in spec and "folith-launcher.cs" in spec
    assert "_internal\\\\folith.exe" in spec or "_internal\\folith.exe" in spec


def test_console_spec_builds_console_subsystem_flat_runtime_sharing_internal():
    spec = _text("packaging/folith-console.spec")
    assert 'folith" / "desktop" / "terminal_command.py"' in spec
    assert "console=True" in spec
    assert 'name="folith"' in spec
    assert 'contents_directory="."' in spec
    assert '"PySide6"' in spec  # console CLI must not drag Qt into the runtime
    assert 'collect_submodules("folith"' in spec
    # CLI run/export need these: openai SDK, docx/pdf/xlsx exporters, pandas+pyarrow.
    for needed in ('"pandas"', '"pyarrow"', '"openai"', '"google.genai"', '"websockets"', '"pymupdf"', '"docx"', '"openpyxl"', '"xlsxwriter"'):
        assert needed in spec, needed
    # GUI/reporting-only extras are dropped to keep the second EXE small.
    for dropped in ('"pygments"', '"setuptools"', '"click"', '"jinja2"'):
        assert dropped in spec, dropped


def test_launcher_is_console_forwarder_with_create_no_window_and_exit_propagation():
    source = _text("packaging/folith-launcher.cs")
    for needle in ("CreateProcessW", "CREATE_NO_WINDOW", "GetExitCodeProcess",
                   "WaitForSingleObject", '"..", "_internal", "folith.exe"', "SetConsoleCtrlHandler",
                   "GetStdHandle", "SetHandleInformation", "STARTF_USESTDHANDLES",
                   "ConsoleCtrlDelegate", "SetConsoleCtrlHandler(ConsoleHandler, true)",
                   "CreateJobObjectW", "SetInformationJobObject", "AssignProcessToJobObject",
                   "JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE", "JOB_OBJECT_LIMIT_SILENT_BREAKAWAY_OK = 0x00001000",
                   "JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000",
                   "CREATE_SUSPENDED", "ResumeThread"):
        assert needle in source, needle
    assert "SetConsoleCtrlHandler(IntPtr.Zero, true)" not in source


def test_nsis_uses_own_program_for_path_and_removes_bin_on_uninstall():
    raw = (ROOT / "packaging" / "folith-windows.nsi").read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf"), "NSIS script must keep its UTF-8 BOM"
    nsi = raw.decode("utf-8-sig")
    install = nsi.split('Section "Folith" SecMain', 1)[1].split("SectionEnd", 1)[0]
    uninstall = nsi.split('Section "Uninstall"', 1)[1].split("SectionEnd", 1)[0]
    assert 'nsExec::ExecToStack \'"$INSTDIR\\bin\\folith.exe" terminal-path install --entry "$INSTDIR\\bin"\'' in install
    assert 'nsExec::ExecToStack \'"$INSTDIR\\bin\\folith.exe" terminal-path uninstall --entry "$INSTDIR\\bin"\'' in uninstall
    assert "Pop $0" in install and "Pop $0" in uninstall
    # The uninstaller must clean PATH while bin\folith.exe still exists.
    assert uninstall.index("terminal-path uninstall") < uninstall.index('Delete "$INSTDIR\\bin\\folith.exe"')
    assert 'Delete "$INSTDIR\\bin\\folith.exe"' in uninstall
    assert 'RMDir "$INSTDIR\\bin"' in uninstall
    assert 'RMDir /r "$INSTDIR\\bin"' not in uninstall
    # NSIS must never splice the long PATH itself.
    for forbidden in ("WriteRegExpandStr", "WriteRegStr HKCU \"Environment\"", "EnVar::", "SetEnv"):
        assert forbidden not in nsi
    # Existing narrow uninstall contract stays true.
    assert 'RMDir /r "$INSTDIR\\_internal"' in uninstall
    assert 'RMDir "$INSTDIR"' in uninstall


def test_build_script_builds_console_runtime_and_compiles_launcher():
    build = _text("scripts/build_qt_windows.ps1")
    for needle in ("folith-console.spec", "folith-launcher.cs", "csc.exe",
                   '_internal\\folith.exe', 'Join-Path $BundleDir "bin"',
                   '@("Folith.exe", "_internal", "bin")'):
        assert needle in build, needle
    assert 'console_exe = $ConsoleLauncher' in build


def test_artifact_check_knows_console_launcher_and_runtime():
    script = _text("scripts/check_windows_artifact.py")
    for needle in ('BUNDLE / "bin" / "folith.exe"', 'BUNDLE / "_internal" / "folith.exe"',
                   '"Folith/bin/folith.exe"', '"Folith/_internal/folith.exe"', "PE subsystem 3"):
        assert needle in script, needle
    roundtrip = _text("scripts/check_windows_installer_roundtrip.py")
    assert 'APP_FILES = ("Folith.exe", "_internal", "bin", "Uninstall.exe")' in roundtrip
