# -*- mode: python ; coding: utf-8 -*-
"""Folith console command runtime — second PyInstaller executable (#1096).

This builds the actual console-subsystem Python runtime.  The build script
copies only the resulting ``folith.exe`` into the GUI bundle's shared
``_internal\\folith.exe``.  Because this EXE is built with
``contents_directory="."`` it looks for its Python DLLs and extension modules
in the directory containing the executable, i.e. the existing ``_internal``
folder created by ``folith-qt.spec``.  ``packaging\\folith-launcher.cs`` is
compiled into ``bin\\folith.exe`` as the tiny console forwarder required by
Windows' case-insensitive file names (``Folith.exe`` and ``folith.exe`` cannot
share the install root).

The CLI must keep working without PySide6; Qt is deliberately excluded so the
console runtime stays small and never opens a window.
"""
import json
import os
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

SPEC_DIR = Path(SPECPATH).resolve()
ROOT = SPEC_DIR.parent if (SPEC_DIR.parent / "folith").is_dir() else SPEC_DIR
if not (ROOT / "folith").is_dir():  # pragma: no cover - defensive
    raise SystemExit(f"cannot locate repository root from spec path {SPEC_DIR}")

OUT_DIR = Path(os.environ.get("FOLITH_QT_OUT_DIR", str(ROOT / "build" / "qt-windows")))
BUILD_INFO = Path(os.environ.get("FOLITH_BUILD_INFO", str(OUT_DIR / "desktop_build_info.json")))
APP_VERSION = "0.0.0"
if BUILD_INFO.exists():
    try:
        APP_VERSION = json.loads(BUILD_INFO.read_text(encoding="utf-8")).get("app_version", APP_VERSION)
    except Exception:
        pass


def _version_tuple(value):
    parts = []
    for token in str(value).split("."):
        digits = "".join(ch for ch in token if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    while len(parts) < 4:
        parts.append(0)
    return tuple(parts[:4])


_WIN_VERSION = None
if sys.platform == "win32":
    from PyInstaller.utils.win32.versioninfo import (
        FixedFileInfo, StringFileInfo, StringStruct, StringTable,
        VarFileInfo, VarStruct, VSVersionInfo,
    )

    _ver = _version_tuple(APP_VERSION)
    _WIN_VERSION = VSVersionInfo(
        ffi=FixedFileInfo(filevers=_ver, prodvers=_ver, mask=0x3F, flags=0x0,
                          OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)),
        kids=[
            StringFileInfo([StringTable("080404B0", [
                StringStruct("CompanyName", "Folith"),
                StringStruct("FileDescription", "Folith terminal command"),
                StringStruct("FileVersion", APP_VERSION),
                StringStruct("InternalName", "folith"),
                StringStruct("OriginalFilename", "folith.exe"),
                StringStruct("ProductName", "Folith"),
                StringStruct("ProductVersion", APP_VERSION),
            ])]),
            VarFileInfo([VarStruct("Translation", [0x0804, 0x04B0])]),
        ])

# The console runtime is a normal CLI program: no Qt, no Streamlit, no test
# suites.  Pure-Python modules are embedded in this EXE's PYZ; binary
# dependencies (python311.dll, _ssl.pyd, ...) stay in the shared _internal
# directory built by the GUI spec.  Keep this list to libraries the CLI
# actually imports: pandas/pyarrow stay because CLI export --format terms-xlsx
# uses pandas.DataFrame/ExcelWriter and pandas.compat.pyarrow reads
# pyarrow.__version__ at import.  google.genai + websockets remain for CLI
# connections using Gemini.  GUI-only/reporting extras (pygments, setuptools,
# click, jinja2) are excluded.  docx, openpyxl, xlsxwriter, pymupdf/fitz,
# defusedxml, openai and httpx remain so run/export/PDF commands keep working.
hiddenimports = ["core"]
hiddenimports += collect_submodules("folith", filter=lambda name: not name.startswith("folith.qt"))
hiddenimports += [
    "pymupdf", "fitz", "pandas", "pyarrow", "docx", "openpyxl", "xlsxwriter",
    "defusedxml", "openai", "google.genai", "websockets", "httpx",
]
excludes = [
    "PySide6", "PyQt5", "PyQt6", "shiboken6", "streamlit", "webview",
    "pywebview", "clr_loader", "pythonnet", "tkinter", "matplotlib", "IPython",
    "pytest", "unittest", "pydoc_data", "test", "tests",
    "paddle", "paddleocr", "paddlex", "pymupdf.layout", "pymupdf4llm",
    # Optional extras the CLI terminal workflow never imports at runtime.
    # pandas/numpy stay because the CLI export --format terms-xlsx path uses
    # pandas.DataFrame/ExcelWriter (document_export.glossary_to_excel).
    "pygments", "setuptools", "click", "jinja2",
]

a = Analysis(
    [str(ROOT / "folith" / "desktop" / "terminal_command.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=[],
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=None,
    noarchive=False,
)
pyz = PYZ(a.pure, a.zipped_data, cipher=None)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="folith",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    version=_WIN_VERSION,
    contents_directory=".",
)

# contents_directory="." produces the old flat onedir layout in a temporary
# directory.  Only folith.exe is copied into the GUI bundle's _internal folder;
# everything else it needs is already there from the GUI build.
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="folith-console",
    contents_directory=".",
)
