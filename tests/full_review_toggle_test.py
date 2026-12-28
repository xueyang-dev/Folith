"""#650 (D-7) · the "review every segment" switch.

Product decision: the switch exists, it is **off** by default (the runtime keeps
routing review by risk), and turning it on sets ``review_mode = "always"``.  The
switch travels with the task, the preparation panel says what it costs, the cost
estimate moves with it, and a task that never saw it behaves exactly as before.

The tests below drive the real surfaces — the contract, the runtime, the
estimate and the preparation panel — rather than re-asserting the literal.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("FOLITH_QT_NONINTERACTIVE", "1")

import core
from folith.batch_alignment import numbered_prompt  # noqa: E402
from folith import persistence_profiler
from folith import review_gate as _review_gate
from folith.application.job_config import JobConfig
from folith.application.settings import SettingsSources, resolve_effective_settings
from folith.qt import adapter
from folith.storage import job_repository as repo
from folith.storage import state_journal as journal

#: ``tests/conftest.py`` pins the review default to ``always`` for pipeline
#: tests; this module is about the *real* default, so it opts out.
pytestmark = pytest.mark.default_review_mode

TARGET_LANG = "简体中文"
BATCH_SIZE = 2
PARAGRAPHS = [
    "The first sentence records the northern archive.",
    "Nobody tells the keeper what happened that winter.",
    "The archive keeps every letter the keeper ever wrote.",
    "A clerk hands the wrong folder to the reader.",
    "The reading room closes early in the winter months.",
    "Outside the archive, the snow keeps falling.",
]


@pytest.fixture
def job_env(tmp_path: Path, monkeypatch):
    old_out = core.OUTPUT_DIR
    core.OUTPUT_DIR = tmp_path
    repo.invalidate_cache()
    journal.reset_dir_cache()
    persistence_profiler.disable()
    persistence_profiler.reset()
    core.reset_tm_dir_cache()
    monkeypatch.setenv("FOLIOTHREAD_STATE_SNAPSHOT_INTERVAL_S", "3600")
    try:
        yield tmp_path
    finally:
        core.OUTPUT_DIR = old_out
        repo.invalidate_cache()
        journal.reset_dir_cache()
        persistence_profiler.disable()
        persistence_profiler.reset()
        core.reset_tm_dir_cache()


def _fake_llm(_provider, _api_key, _model, system_prompt, user_prompt, **_kwargs):
    if "独立的翻译审校专家" in (system_prompt or ""):
        return json.dumps({"findings": [], "evidence_requests": []},
                          ensure_ascii=False)
    # A clean Chinese translation on purpose: no leftover source text and no
    # dropped digits, so the deterministic checks raise no risk signal and the
    # risk-routed default really does skip these batches.
    translated = []
    for line in numbered_prompt(user_prompt).splitlines():
        stripped = line.strip()
        if stripped and stripped[0].isdigit() and ". " in stripped:
            # One sentence per item: identical targets count as misalignment.
            detail = "雪灯信钟门窗"[len(translated) % 6]
            translated.append(f"这一段记录了北方档案馆在那年冬天关于{detail}的事。")
    return json.dumps(translated, ensure_ascii=False)


def _run(job_id: str, monkeypatch, *, review_mode=None, state_extra=None,
         resume=False):
    if resume:
        state = core.load_job_state(job_id)
        assert state is not None
    else:
        state = core.new_job_state("review-toggle.docx")
        state["paras"] = list(PARAGRAPHS)
        state["project_id"] = f"proj-{job_id}"
        state.update(state_extra or {})
        core.save_job_state(job_id, state)
    monkeypatch.setattr(core, "call_llm", _fake_llm)
    core.reset_tm_dir_cache()
    core.translate_stage(
        state, job_id, glossary=[], provider="DeepSeek", api_key="k", model="m",
        target_lang=TARGET_LANG, style_rules="", enable_review=True, use_tm=False,
        batch_size=BATCH_SIZE, translation_concurrency=1, review_mode=review_mode)
    return core.load_job_state(job_id) or state


# ---------------------------------------------------------------------------
# contract: default off, on means "always"
# ---------------------------------------------------------------------------
def test_the_contract_defaults_to_off_and_asks_for_no_review_mode():
    contract = JobConfig()
    assert contract.review_mode == ""
    assert contract.to_pipeline_kwargs()["review_mode"] is None, \
        "关闭时必须不表态，让任务原有的 review_mode 生效"


def test_turning_it_on_requests_always():
    kwargs = JobConfig(review_mode="always").to_pipeline_kwargs()
    assert kwargs["review_mode"] == "always"
    assert _review_gate.resolve_review_mode(
        kwargs["review_mode"], {}, {}) == _review_gate.REVIEW_MODE_ALWAYS


def test_the_resolver_keeps_risk_selective_when_nothing_is_set():
    assert _review_gate.resolve_review_mode(None, {}, {}) == \
        _review_gate.REVIEW_MODE_RISK_SELECTIVE


# ---------------------------------------------------------------------------
# runtime: what the switch actually changes
# ---------------------------------------------------------------------------
def test_default_routing_skips_batches_without_a_risk_signal(job_env, monkeypatch):
    state = _run("toggle-off", monkeypatch, review_mode=None)
    assert state["review_mode"] == _review_gate.REVIEW_MODE_RISK_SELECTIVE
    stats = state["review_stats"]
    assert stats["batches_skipped_low_risk"] == 3, stats
    assert stats["batches_reviewed"] == 0, stats


def test_every_batch_is_reviewed_when_the_switch_is_on(job_env, monkeypatch):
    state = _run("toggle-on", monkeypatch, review_mode="always")
    assert state["review_mode"] == _review_gate.REVIEW_MODE_ALWAYS
    stats = state["review_stats"]
    assert stats["batches_skipped_low_risk"] == 0, stats
    assert stats["batches_reviewed"] == 3, stats
    reviewed = [entry for entry in state["review_evidence"]
                if entry.get("decision") != _review_gate.SKIPPED_LOW_RISK]
    assert len(reviewed) == 3


def test_an_old_task_without_the_switch_keeps_its_recorded_routing(job_env, monkeypatch):
    """Resume of a task started before #650: nothing may change."""
    recorded = _run("toggle-legacy-record", monkeypatch, review_mode="always")
    assert recorded["review_mode"] == "always"
    # Second pass without the kwarg (how a resume arrives): the recorded mode wins.
    resumed = _run("toggle-legacy-record", monkeypatch, review_mode=None,
                   resume=True)
    assert resumed["review_mode"] == _review_gate.REVIEW_MODE_ALWAYS
    assert resumed["review_stats"]["batches_skipped_low_risk"] == 0


def test_an_old_risk_routed_task_stays_risk_routed(job_env, monkeypatch):
    state = _run("toggle-legacy-risk", monkeypatch, review_mode=None,
                 state_extra={"review_mode": _review_gate.REVIEW_MODE_RISK_SELECTIVE})
    assert state["review_mode"] == _review_gate.REVIEW_MODE_RISK_SELECTIVE
    assert state["review_stats"]["batches_skipped_low_risk"] == 3


# ---------------------------------------------------------------------------
# the estimate must move with the switch
# ---------------------------------------------------------------------------
def _strategy(**extra):
    base = {
        "auto_term": True, "use_tm": True, "enable_understanding": True,
        "enable_review": True, "full_review": False,
        "strict_terminology_governance": True, "segmentation_mode": "sentence",
        "translation_concurrency": 4, "batch_profile": "保守",
        "knowledge_feedback": True, "batch_strategy": "paragraph",
    }
    base.update(extra)
    return base


def test_the_estimate_grows_when_every_batch_is_reviewed():
    off = adapter.strategy_estimate(_strategy(), 1000, 60000)
    on = adapter.strategy_estimate(_strategy(full_review=True), 1000, 60000)
    assert on["calls"] > off["calls"], (off, on)
    assert on["input_tokens"] > off["input_tokens"], (off, on)
    assert on["minutes"] > off["minutes"], (off, on)


def test_the_estimate_without_the_switch_is_the_historical_number():
    """``full_review`` absent must equal ``full_review`` False."""
    without = _strategy()
    without.pop("full_review")
    assert (adapter.strategy_estimate(without, 1000, 60000)
            == adapter.strategy_estimate(_strategy(full_review=False), 1000, 60000))


def test_the_estimate_needs_review_on_to_react_to_the_switch():
    off = adapter.strategy_estimate(_strategy(enable_review=False), 1000, 60000)
    on = adapter.strategy_estimate(
        _strategy(enable_review=False, full_review=True), 1000, 60000)
    assert on == off, "审校关着时这个开关不该改变预估"


# ---------------------------------------------------------------------------
# the preparation panel
# ---------------------------------------------------------------------------
class _Panel:
    """Minimal task + panel, the same shape ``qt_task_setup_test`` uses."""

    def __init__(self, tmp_path: Path):
        from PySide6.QtWidgets import QApplication

        from folith.qt.setup_panel import TaskSetupPanel

        self._app = QApplication.instance() or QApplication([])
        job_id = "setup-toggle"
        state = core.new_job_state("setup.docx")
        state["paras"] = list(PARAGRAPHS)
        core.save_job_state(job_id, state)
        self.job_id = job_id
        self.panel = TaskSetupPanel()
        self.panel.set_choices(adapter.setup_choices())
        self.panel.load(adapter.task_setup_view(adapter.EngineConfig(), job_id))

    def close(self):
        self.panel.deleteLater()
        self._app.processEvents()


@pytest.fixture
def panel(job_env, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", job_env)
    built = _Panel(job_env)
    try:
        yield built
    finally:
        built.close()


def test_the_panel_ships_the_switch_off_and_disabled_without_review(panel):
    widget = panel.panel
    assert widget.review_box.isChecked() is False
    assert widget.full_review_box.isChecked() is False
    assert widget.full_review_box.isEnabled() is False, \
        "没开审校时这个开关没有意义，应当置灰"


def test_the_panel_enables_the_switch_only_when_review_is_on(panel):
    widget = panel.panel
    widget.review_box.setChecked(True)
    assert widget.full_review_box.isEnabled() is True
    widget.review_box.setChecked(False)
    assert widget.full_review_box.isEnabled() is False
    assert widget.full_review_box.isChecked() is False, "关掉审校时也要把它关掉"


def test_the_panel_payload_carries_the_switch(panel):
    widget = panel.panel
    widget.review_box.setChecked(True)
    widget.full_review_box.setChecked(True)
    assert widget.payload()["strategy"]["full_review"] is True
    widget.review_box.setChecked(False)
    assert widget.payload()["strategy"]["full_review"] is False


def test_the_panel_estimate_grows_when_the_switch_is_on(panel):
    """The cost line under the mode cards must move with the switch (#703)."""
    widget = panel.panel
    widget._size = {"segments": 1000, "chars": 60000, "approximate": False}
    widget.review_box.setChecked(True)
    widget.full_review_box.setChecked(False)
    widget._sync_mode_summary()
    off = widget.mode_summary.text()
    widget.full_review_box.setChecked(True)
    widget._sync_mode_summary()
    on = widget.mode_summary.text()
    assert off and on and off != on, (off, on)


def test_the_switch_is_saved_with_the_task_and_reads_back(panel):
    widget = panel.panel
    widget.review_box.setChecked(True)
    widget.full_review_box.setChecked(True)
    adapter.apply_task_setup(adapter.EngineConfig(), panel.job_id, widget.payload())

    state = core.load_job_state(panel.job_id)
    assert state["review_mode"] == "always"
    contract = JobConfig.from_settings(resolve_effective_settings(
        SettingsSources(explicit={}, job_state=state)))
    assert contract.review_mode == "always"
    assert contract.to_pipeline_kwargs()["review_mode"] == "always"


def test_a_task_that_never_saw_the_switch_resolves_to_off(panel):
    state = core.load_job_state(panel.job_id)
    state.pop("review_mode", None)
    contract = JobConfig.from_settings(resolve_effective_settings(
        SettingsSources(explicit={}, job_state=state)))
    assert contract.review_mode == ""
    assert contract.to_pipeline_kwargs()["review_mode"] is None

@pytest.fixture(autouse=True)
def _isolate_qt_settings(tmp_path, monkeypatch):
    """CX-93: a pending task seeds delivery from client preferences — keep that
    out of the developer's real QSettings."""
    monkeypatch.setenv("FOLITH_QT_SETTINGS_DIR", str(tmp_path / "settings"))
