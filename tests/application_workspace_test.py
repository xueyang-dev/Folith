"""#488: generic commands and read models live in folith.application.

The Qt adapter stays a thin desktop-facing facade: it maps ``EngineConfig`` and
desktop paths, but the generic workspace operations are defined once in
``folith.application.workspace``.  The application module must stay importable
without any Qt or Streamlit frontend.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_the_adapter_reexports_workspace_entry_points_without_duplicates():
    from folith.application import workspace
    from folith.qt import adapter

    moved = (
        "load_state", "available_actions", "segment_rows", "save_draft",
        "submit_edit", "review_queue", "glossary_view", "project_rows",
        "deliver", "delivery_preview", "export_plan", "import_wizard_preflight",
    )
    for name in moved:
        assert getattr(adapter, name) is getattr(workspace, name), name
        assert name in workspace.__all__, name


def test_desktop_mapping_and_shared_errors_stay_on_the_adapter_boundary():
    from folith.application import errors, workspace
    from folith.qt import adapter

    for name in (
        "EngineConfig", "job_config_values", "settings_sources",
        "pipeline_kwargs", "start_job", "reveal_in_finder",
        "diagnostics_report",
    ):
        assert hasattr(adapter, name), name
    assert not hasattr(workspace, "EngineConfig")
    assert adapter.AdapterError is errors.AdapterError
    assert workspace.AdapterError is errors.AdapterError


def test_application_workspace_runs_without_qt_or_streamlit():
    script = """
import json, sys

BLOCKED = {"streamlit", "PySide6", "PySide2", "shiboken6"}


class _BlockFrontends:
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split(".")[0] in BLOCKED:
            raise ImportError("blocked by the headless contract test: " + fullname)
        return None


sys.meta_path.insert(0, _BlockFrontends())
sys.path.insert(0, __ROOT__)

from folith.application import workspace

print(json.dumps({
    "split": list(workspace.split_parts("Head\\nTail")),
    "file_name": workspace.delivery_file_name("book.docx", "bilingual.docx"),
    "profile": workspace.profile_summary({"domain": "Risk", "genre": "Report"}),
    "frontends_loaded": sorted(
        name for name in sys.modules if name.split(".")[0] in BLOCKED),
}))
""".replace("__ROOT__", repr(str(ROOT)))
    completed = subprocess.run(
        [sys.executable, "-c", script], cwd=str(ROOT), capture_output=True,
        text=True, timeout=120)
    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout.strip().splitlines()[-1])
    assert payload["split"] == ["Head", "Tail"]
    assert payload["file_name"] == "book_bilingual.docx"
    assert payload["profile"] == "Risk · Report"
    assert payload["frontends_loaded"] == []
