"""#659: heavy SDKs/parsers must stay off the ``import core`` startup path.

The audit runs in a clean subprocess: the pytest process itself has already
imported most of these libraries, so an in-process ``sys.modules`` check would
be meaningless.  A second subprocess verifies the legacy monkeypatch seams
(``core.OpenAI`` etc.) still resolve and remain replaceable on first use.
"""
import ast
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
HEAVY = ("pandas", "google.genai", "openai", "fitz", "numpy", "docx")


def _isolated(script, tmp_path):
    env = dict(os.environ, FOLITH_OUTPUT_DIR=str(tmp_path / "data"),
               FOLITH_DESKTOP_DATA_DIR=str(tmp_path / "data"))
    env.pop("PYTHONPATH", None)
    return subprocess.run([sys.executable, "-c", script], cwd=ROOT, env=env,
                          capture_output=True, text=True, timeout=120)


def test_import_core_does_not_eagerly_load_heavy_libraries(tmp_path):
    script = (
        "import sys; sys.path.insert(0, %r); import core; "
        "loaded = [m for m in %r if m in sys.modules]; "
        "assert not loaded, loaded; "
        "print('clean')" % (str(ROOT), HEAVY)
    )
    result = _isolated(script, tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "clean" in result.stdout


def test_lazy_names_are_readable_and_patchable(tmp_path):
    script = (
        "import sys; sys.path.insert(0, %r); import core; "
        "names = ('fitz', 'pd', 'Document', 'genai', 'OpenAI', 'DefaultHttpxClient'); "
        "assert all(n in dir(core) for n in names), dir(core); "
        "assert all(getattr(core, n) is not None for n in names); "
        "assert 'openai' in sys.modules and 'google.genai' in sys.modules; "
        "orig = core.OpenAI; Fake = type('Fake', (), {}); "
        "core.OpenAI = Fake; "
        "assert core.OpenAI is Fake; "
        "core.OpenAI = orig; "
        "print('seams')" % str(ROOT)
    )
    result = _isolated(script, tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "seams" in result.stdout


def test_explicit_none_patch_is_not_overwritten_by_lazy_loader(tmp_path):
    """A deliberate ``= None`` stub must survive; only *absence* means load."""
    script = (
        "import sys; sys.path.insert(0, %r); import core; "
        "from folith.engine import glossary_checks as gc; "
        "core.OpenAI = None; gc.pd = None; "
        "assert core._lazy('OpenAI') is None; "
        "assert gc._pd() is None; "
        "assert 'openai' not in sys.modules and 'pandas' not in sys.modules; "
        "print('none-seams')" % str(ROOT)
    )
    result = _isolated(script, tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "none-seams" in result.stdout


def test_eager_heavy_imports_absent_from_source():
    """Guard the three startup-critical modules against re-introduced imports."""
    for relative in ("core.py", "folith/engine/glossary_checks.py",
                     "folith/pdf_ingestion.py", "folith/rendered_qa.py",
                     "folith/engine/document_export.py"):
        tree = ast.parse((ROOT / relative).read_text(encoding="utf-8"))
        eager = []
        for node in tree.body:
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            for name in names:
                if any(name == h or name.startswith(h + ".") for h in HEAVY):
                    eager.append((node.lineno, name))
        assert not eager, (relative, eager)
