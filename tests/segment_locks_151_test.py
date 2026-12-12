"""#151 AC3: explicit unlock, 「已锁定」 filter and lock-preserving export."""
from __future__ import annotations

from pathlib import Path

import pytest

import core
from folith import segment_locks
from folith.qt import adapter, segment_lock_ui, xliff_io

FIXTURES = Path(__file__).resolve().parent / "fixtures"

SYNTHETIC = b'''<?xml version="1.0" encoding="UTF-8"?>
<xliff version="1.2" xmlns="urn:oasis:names:tc:xliff:document:1.2">
  <file original="chapter.xlf" source-language="en" target-language="zh-CN" datatype="plaintext">
    <body>
      <trans-unit id="u1"><source>One</source><target>Uno</target></trans-unit>
      <trans-unit id="u2" translate="no"><source>Two</source><target>Dos</target></trans-unit>
    </body>
  </file>
</xliff>
'''


LOCKED_ATTR = b'''<?xml version="1.0" encoding="UTF-8"?>
<xliff version="1.2" xmlns="urn:oasis:names:tc:xliff:document:1.2">
  <file original="attr.xlf" source-language="en" target-language="zh-CN" datatype="plaintext">
    <body>
      <trans-unit id="u1"><source>One</source><target>Uno</target></trans-unit>
      <trans-unit id="u2" locked="true"><source>Two</source><target>Dos</target></trans-unit>
    </body>
  </file>
</xliff>
'''


@pytest.fixture
def env(tmp_path, monkeypatch):
    from folith.storage import job_repository as repo

    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path / "outputs", raising=False)
    repo.invalidate_cache()
    yield tmp_path
    repo.invalidate_cache()


def _job(job_id: str, pairs: list[dict], filename: str = "doc.xlf") -> str:
    state = core.new_job_state(filename)
    state.update({
        "p1_done": True,
        "p2_done": True,
        "source_lang": "English",
        "target_lang": "简体中文",
        "paras": [pair["source"] for pair in pairs],
        "pairs": pairs,
    })
    core.save_job_state(job_id, state)
    return job_id


def _import(env, *, roundtrip=True) -> str:
    return core.import_xliff_task(
        "locked.xlf", SYNTHETIC, roundtrip=roundtrip)["job_id"]


def _pair(job_id: str, index: int) -> dict:
    return (core.load_job_state(job_id) or {})["pairs"][index]


def test_locked_filter_covers_imported_readonly_and_user_locks():
    pairs = [
        {"source": "a", "target": "A", "readonly": True,
         "readonly_reason": "locked",
         "external_segment": {"locked": True}},
        {"source": "b", "target": "B", "readonly": True,
         "readonly_reason": "user", "user_locked": True},
        {"source": "c", "target": "C"},
        {"source": "d", "target": "D", "readonly": True,
         "readonly_reason": "comment_or_pi_in_target"},
        {"source": "e", "target": "E", "imported_locked": True,
         "lock_unlocked": True},
    ]
    state = {"pairs": pairs}
    assert core.translation_visible_indexes(state, status_filter="已锁定") == [0, 1, 3]
    assert core.translation_visible_indexes(state) == [0, 1, 2, 3, 4]
    assert core.translation_visible_indexes(
        state, search="b", status_filter="已锁定") == [1]


def test_unlock_enables_editing_marker_and_relock_restores_the_gate(env):
    job_id = _import(env)
    assert _pair(job_id, 1)["readonly"] is True

    segment_locks.unlock_segment(job_id, 1)
    unlocked = _pair(job_id, 1)
    assert unlocked["readonly"] is False
    assert segment_locks.is_unlocked_imported(unlocked) is True
    assert adapter.segment_rows(job_id)[1].status == "已解锁（原锁定）"
    adapter.submit_edit(job_id, 1, "Dos nuevo")

    segment_locks.lock_segment(job_id, 1)
    relocked = _pair(job_id, 1)
    assert relocked["readonly"] is True
    assert relocked["readonly_reason"] == "locked"
    assert relocked["lock_unlocked"] is False
    assert adapter.segment_rows(job_id)[1].status == "已锁定"
    # R5-3: re-locking closes the editing gate but does not erase the edit made
    # while unlocked; it stays an "originally locked segment modified" for
    # export and for the user-facing count.
    assert segment_locks.modified_original_lock(relocked) is True
    assert segment_locks.writable_after_unlock(relocked) is True
    assert segment_locks.modified_original_locked_count(
        core.load_job_state(job_id)["pairs"]) == 1
    with pytest.raises(adapter.AdapterError):
        adapter.submit_edit(job_id, 1, "no")


def test_user_lock_round_trip_has_no_imported_marker(env):
    job_id = _job("locks-user", [{"source": "a", "target": "A"}])
    segment_locks.lock_segment(job_id, 0)
    assert _pair(job_id, 0)["readonly"] is True
    assert _pair(job_id, 0)["readonly_reason"] == "user"
    assert adapter.segment_rows(job_id)[0].status == "已锁定"
    segment_locks.unlock_segment(job_id, 0)
    assert _pair(job_id, 0)["readonly"] is False
    assert segment_locks.lock_marker(_pair(job_id, 0)) == ""


def test_unlock_confirmation_defaults_to_cancel_and_escape_rejects(env):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    pair = {"readonly": True, "readonly_reason": "locked",
            "external_segment": {"locked": True}}
    dialog = segment_lock_ui.unlock_confirmation(None, 3, pair)
    try:
        assert dialog.no_button.isDefault()
        assert not dialog.yes_button.isDefault()
        assert dialog.no_button.text() == "取消"
        assert dialog.yes_button.text() == "解锁"
        assert "原 CAT 工具" in segment_lock_ui.unlock_message(3, pair)
        QTest.keyClick(dialog, Qt.Key.Key_Escape)
        app.processEvents()
        assert dialog.accepted_by_user is False
    finally:
        dialog.deleteLater()
        app.processEvents()


def test_xliff_roundtrip_preserves_lock_and_reports_modified_count(env):
    job_id = _import(env)
    segment_locks.unlock_segment(job_id, 1)
    adapter.submit_edit(job_id, 1, "Dos nuevo")

    out = env / "out.xlf"
    result = core.export_xliff_task(job_id, out, write_targets=True)
    assert result["modified_locked_count"] == 1
    assert result["report"]["modified_original_locked_units"] == 1
    assert segment_lock_ui.export_notice(result).endswith("1 个原锁定段被修改。")
    data = out.read_bytes()
    assert b'translate="no"' in data
    assert "<target>Dos nuevo</target>".encode() in data

    reopened = xliff_io.import_file(str(out), roundtrip=True)
    reopened_pair = _pair(reopened["job_id"], 1)
    assert reopened_pair["readonly"] is True
    assert reopened_pair["target"] == "Dos nuevo"


def test_xliff_plan_export_also_writes_an_explicitly_unlocked_segment(env):
    job_id = core.import_xliff_task(
        "attr.xlf", LOCKED_ATTR, roundtrip=False)["job_id"]
    assert len(core.load_job_state(job_id)["pairs"]) == 2
    segment_locks.unlock_segment(job_id, 1)
    adapter.submit_edit(job_id, 1, "Dos plan")

    out = env / "plan.xlf"
    result = core.export_xliff_task(job_id, out, write_targets=True)
    assert result["modified_locked_count"] == 1
    data = out.read_bytes()
    assert b'locked="true"' in data
    assert b"Dos plan" in data


@pytest.mark.parametrize("name,fixture,attribute,tag", [
    ("mqxliff", "mqxliff/locked.mqxliff", 'mq:locked="locked"', "Moment mal"),
    ("sdlxliff", "sdlxliff/QuotesSample.docx.sdlxliff", 'locked="true"', "Midnight Cowboy"),
])
def test_sdl_and_mq_roundtrip_keep_original_lock_attributes(
        env, name, fixture, attribute, tag):
    payload = (FIXTURES / fixture).read_bytes()
    job_id = core.import_xliff_task(Path(fixture).name, payload)["job_id"]
    state = core.load_job_state(job_id)
    index = next(i for i, pair in enumerate(state["pairs"])
                 if pair.get("readonly_reason") == "locked")
    original = str(state["pairs"][index]["target"])
    segment_locks.unlock_segment(job_id, index)
    adapter.submit_edit(job_id, index, original + " Änderung")

    out = env / f"out.{name}"
    result = core.export_xliff_task(job_id, out, write_targets=True)
    assert result["modified_locked_count"] == 1
    data = out.read_bytes()
    assert attribute.encode() in data
    assert b" \xc3\x84nderung" in data
    reopened = core.import_xliff_task(Path(fixture).name, data)["job_id"]
    reopened_pair = _pair(reopened, index)
    assert reopened_pair["readonly"] is True
    assert reopened_pair["target"].endswith(" Änderung")


def test_generated_xliff_keeps_lock_semantics_and_counts_modifications(env):
    job_id = _import(env)
    segment_locks.unlock_segment(job_id, 1)
    adapter.submit_edit(job_id, 1, "Dos generado")

    out = env / "generated.xlf"
    result = xliff_io.export_any_file(job_id, str(out))
    assert result["modified_locked_count"] == 1
    data = out.read_bytes()
    assert b'translate="no"' in data
    assert b"Dos generado" in data
    reopened = xliff_io.import_file(str(out), roundtrip=True)
    assert _pair(reopened["job_id"], 1)["readonly"] is True


def test_modified_original_lock_ignores_the_current_lock_state():
    relocked = {
        "readonly": True, "readonly_reason": "locked",
        "imported_locked": True, "lock_unlocked": False,
        "lock_baseline_target": "Dos", "target": "Dos nuevo",
        "external_segment": {"locked": True},
    }
    unchanged = dict(relocked, target="Dos")
    assert segment_locks.modified_original_lock(relocked) is True
    assert segment_locks.writable_after_unlock(relocked) is True
    assert segment_locks.modified_original_locked_count([relocked]) == 1
    assert segment_locks.modified_original_lock(unchanged) is False
    assert segment_locks.writable_after_unlock(unchanged) is False
    assert segment_locks.modified_original_locked_count([unchanged]) == 0


def test_relocked_xliff_roundtrip_export_writes_target_and_counts(env):
    job_id = _import(env)
    segment_locks.unlock_segment(job_id, 1)
    adapter.submit_edit(job_id, 1, "Dos re-locked")
    segment_locks.lock_segment(job_id, 1)
    relocked = _pair(job_id, 1)
    assert relocked["readonly"] is True
    assert relocked["lock_unlocked"] is False
    assert relocked["lock_baseline_target"] == "Dos"
    assert segment_locks.modified_original_locked_count(
        core.load_job_state(job_id)["pairs"]) == 1

    out = env / "relocked-roundtrip.xlf"
    result = core.export_xliff_task(job_id, out, write_targets=True)
    assert result["modified_locked_count"] == 1
    assert result["report"]["modified_original_locked_units"] == 1
    data = out.read_bytes()
    assert b'translate="no"' in data
    assert b"<target>Dos re-locked</target>" in data
    reopened = xliff_io.import_file(str(out), roundtrip=True)
    reopened_pair = _pair(reopened["job_id"], 1)
    assert reopened_pair["readonly"] is True
    assert reopened_pair["target"] == "Dos re-locked"


def test_relocked_xliff_plan_export_writes_target_and_counts(env):
    job_id = core.import_xliff_task(
        "attr.xlf", LOCKED_ATTR, roundtrip=False)["job_id"]
    segment_locks.unlock_segment(job_id, 1)
    adapter.submit_edit(job_id, 1, "Dos plan re-locked")
    segment_locks.lock_segment(job_id, 1)
    assert segment_locks.modified_original_locked_count(
        core.load_job_state(job_id)["pairs"]) == 1

    out = env / "relocked-plan.xlf"
    result = core.export_xliff_task(job_id, out, write_targets=True)
    assert result["modified_locked_count"] == 1
    data = out.read_bytes()
    assert b'locked="true"' in data
    assert b"Dos plan re-locked" in data


@pytest.mark.parametrize("name,fixture,attribute", [
    ("mqxliff", "mqxliff/locked.mqxliff", 'mq:locked="locked"'),
    ("sdlxliff", "sdlxliff/QuotesSample.docx.sdlxliff", 'locked="true"'),
])
def test_sdl_and_mq_relocked_edit_still_writes_and_counts(env, name, fixture, attribute):
    payload = (FIXTURES / fixture).read_bytes()
    job_id = core.import_xliff_task(Path(fixture).name, payload)["job_id"]
    state = core.load_job_state(job_id)
    index = next(i for i, pair in enumerate(state["pairs"])
                 if pair.get("readonly_reason") == "locked")
    original = str(state["pairs"][index]["target"])
    segment_locks.unlock_segment(job_id, index)
    adapter.submit_edit(job_id, index, original + " Re-locked")
    segment_locks.lock_segment(job_id, index)
    assert segment_locks.modified_original_locked_count(
        core.load_job_state(job_id)["pairs"]) == 1

    out = env / f"relocked.{name}"
    result = core.export_xliff_task(job_id, out, write_targets=True)
    assert result["modified_locked_count"] == 1
    data = out.read_bytes()
    assert attribute.encode() in data
    assert b" Re-locked" in data
    reopened = core.import_xliff_task(Path(fixture).name, data)["job_id"]
    reopened_pair = _pair(reopened, index)
    assert reopened_pair["readonly"] is True
    assert reopened_pair["target"].endswith(" Re-locked")


def test_relocked_generated_xliff_writes_target_and_counts(env):
    job_id = _import(env)
    segment_locks.unlock_segment(job_id, 1)
    adapter.submit_edit(job_id, 1, "Dos generado re-locked")
    segment_locks.lock_segment(job_id, 1)
    assert segment_locks.modified_original_locked_count(
        core.load_job_state(job_id)["pairs"]) == 1

    out = env / "relocked-generated.xlf"
    result = xliff_io.export_any_file(job_id, str(out))
    assert result["modified_locked_count"] == 1
    data = out.read_bytes()
    assert b'translate="no"' in data
    assert b"Dos generado re-locked" in data
    reopened = xliff_io.import_file(str(out), roundtrip=True)
    reopened_pair = _pair(reopened["job_id"], 1)
    assert reopened_pair["readonly"] is True
    assert reopened_pair["target"] == "Dos generado re-locked"


def test_relocked_without_edit_counts_zero_and_does_not_rewrite(env):
    job_id = _import(env)
    segment_locks.unlock_segment(job_id, 1)
    segment_locks.lock_segment(job_id, 1)
    assert segment_locks.modified_original_locked_count(
        core.load_job_state(job_id)["pairs"]) == 0

    out = env / "relocked-no-edit.xlf"
    result = core.export_xliff_task(job_id, out, write_targets=True)
    assert result["modified_locked_count"] == 0
    data = out.read_bytes()
    assert b'translate="no"' in data
    assert b"<target>Dos</target>" in data

    plan_job = core.import_xliff_task(
        "attr.xlf", LOCKED_ATTR, roundtrip=False)["job_id"]
    segment_locks.unlock_segment(plan_job, 1)
    segment_locks.lock_segment(plan_job, 1)
    assert segment_locks.modified_original_locked_count(
        core.load_job_state(plan_job)["pairs"]) == 0
    plan_out = env / "relocked-plan-no-edit.xlf"
    plan_result = core.export_xliff_task(plan_job, plan_out, write_targets=True)
    assert plan_result["modified_locked_count"] == 0
    assert b'locked="true"' in plan_out.read_bytes()
    assert b"<target>Dos</target>" in plan_out.read_bytes()


def test_toggle_lock_confirms_first_and_persists_the_choice(env):
    job_id = _import(env)
    seen = {"confirm": 0, "answer": False, "notices": [], "refreshed": 0}

    class FakeWorkbench:
        def reload_current_segment(self, *, force=False):
            pass

    class FakeWindow:
        _current_job_id = job_id
        workbench = FakeWorkbench()

        def _confirm(self, title, message, yes=None, no=None, *, tone="info"):
            seen["confirm"] += 1
            seen["title"] = title
            seen["message"] = message
            seen["tone"] = tone
            return seen["answer"]

        def _notice(self, message, **kwargs):
            seen["notices"].append(message)

        def _failure(self, title, message, detail="", **kwargs):
            seen["failure"] = (title, message)

        def refresh_workbench(self, *, force=False):
            seen["refreshed"] += 1

    window = FakeWindow()
    segment_lock_ui.toggle_lock(window, 1)
    assert seen["confirm"] == 1
    assert seen["tone"] == "danger"
    assert "原 CAT 工具" in seen["message"]
    assert _pair(job_id, 1)["readonly"] is True
    assert seen["refreshed"] == 0

    seen["answer"] = True
    segment_lock_ui.toggle_lock(window, 1)
    assert _pair(job_id, 1)["readonly"] is False
    assert seen["refreshed"] == 1
    assert "已解锁" in seen["notices"][-1]

    segment_lock_ui.toggle_lock(window, 1)
    assert _pair(job_id, 1)["readonly"] is True
    assert seen["confirm"] == 2          # locking itself needs no confirmation
    assert "已锁定" in seen["notices"][-1]


def test_unlocking_one_task_does_not_touch_another(env):
    job_a = _job("locks-a", [
        {"source": "a", "target": "A", "readonly": True,
         "readonly_reason": "locked", "external_segment": {"locked": True}},
    ])
    job_b = _job("locks-b", [
        {"source": "b", "target": "B", "readonly": True,
         "readonly_reason": "locked", "external_segment": {"locked": True}},
    ], filename="other.xlf")
    segment_locks.unlock_segment(job_a, 0)
    assert _pair(job_a, 0)["readonly"] is False
    assert _pair(job_b, 0)["readonly"] is True
    assert "lock_unlocked" not in _pair(job_b, 0)
    segment_locks.unlock_segment(job_b, 0)
    assert _pair(job_a, 0)["readonly"] is False
    assert _pair(job_b, 0)["readonly"] is False


def test_workbench_status_filter_switches_tasks_without_mixing_rows(env):
    from PySide6.QtWidgets import QApplication
    from folith.qt import views

    app = QApplication.instance() or QApplication([])
    job_a = _job("filter-a", [
        {"source": "a", "target": "A", "readonly": True,
         "readonly_reason": "locked", "external_segment": {"locked": True}},
        {"source": "b", "target": "B"},
    ])
    job_b = _job("filter-b", [
        {"source": "c", "target": "C"},
        {"source": "d", "target": "D"},
    ], filename="plain.xlf")
    view = views.WorkbenchView()
    try:
        view.load(job_a, adapter.EngineConfig(target_lang="简体中文"),
                  core.load_job_state(job_a), adapter.segment_rows(job_a), [])
        view.set_status_filter("已锁定")
        assert view.visible_segment_count() == 1
        view._select_only(0)
        view._render_segment_detail()
        assert view._segment_lock_action.text() == "解锁本段…"

        view.load(job_b, adapter.EngineConfig(target_lang="简体中文"),
                  core.load_job_state(job_b), adapter.segment_rows(job_b), [])
        view.set_status_filter("已锁定")
        assert view.visible_segment_count() == 0
        assert all(row.readonly is False for row in view._all_rows)
    finally:
        view.hide()
        view.deleteLater()
        app.processEvents()
