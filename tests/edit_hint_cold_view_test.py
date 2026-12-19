"""A layout-less workbench view bound as a save hint must not break manual edits.

Regression from #1009: the window's cached state can be a workbench view that
omits source layout.  Reusing it as the edit's base state made the storage
guard refuse the save ("不能保存省略布局数据的工作台视图或原始快照"), so the
person's edit was rejected.  The edit must fall back to the authoritative state.
"""
from __future__ import annotations

from pathlib import Path

import pytest

import core
from folith.storage import cold_state, job_repository as repo, state_hint, state_journal


@pytest.fixture
def isolated(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    repo.invalidate_cache()
    state_journal.reset_dir_cache()
    cold_state.invalidate()
    try:
        yield tmp_path
    finally:
        repo.invalidate_cache()
        state_journal.reset_dir_cache()
        cold_state.invalidate()


def test_edit_ignores_a_bound_view_hint_and_saves_from_disk(isolated):
    state = core.new_job_state("view.pdf")
    state.update(p1_done=True, p2_done=True, paras=["a", "b"], delivery_status="draft",
                 pairs=[{"segment_uid": "s0", "source": "a", "target": "A"},
                        {"segment_uid": "s1", "source": "b", "target": "B"}])
    job_id = "viewjob"
    core.save_job_state(job_id, state)
    signature = core._state_signature_text(repo.state_signature(job_id))

    view = core.load_job_state(job_id)
    view[cold_state.VIEW_KEY] = True  # what the workbench caches for layout-heavy jobs
    state_hint.remember(view, job_id, signature)

    saved = core.save_translation_edit(job_id, 1, "B edited", state_hint=view,
                                       state_signature=signature)

    assert saved["pairs"][1]["target"] == "B edited"
    on_disk = core.load_job_state(job_id)
    assert on_disk["pairs"][1]["target"] == "B edited"
    assert on_disk["pairs"][1]["human_edited"] is True
    assert cold_state.VIEW_KEY not in on_disk


def test_view_detector_covers_every_marker():
    assert not cold_state.is_view_or_cold({"pairs": []})
    for key in (cold_state.VIEW_KEY, cold_state.VERSION_KEY, cold_state.REFERENCE_KEY):
        assert cold_state.is_view_or_cold({key: 1})
