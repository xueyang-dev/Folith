"""「批次大小」：滑块、预设与「适合多大上下文的模型」的说明。"""
from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from folith.application import batch_size, settings, task_setup  # noqa: E402
from tests.qt_task_setup_test import _new_task, _panel, data_env, qt_app  # noqa: E402,F401

PRESETS = task_setup.BATCH_PROFILES


def test_every_preset_sits_on_a_slider_step():
    for key, preset in PRESETS.items():
        chars = preset["max_batch_chars"]
        assert batch_size.clamp_chars(chars) == chars
        assert batch_size.profile_for_chars(chars, PRESETS) == key


def test_custom_size_becomes_engine_parameters():
    assert task_setup.batch_params({"batch_profile": "custom:3600"}) == (4, 3600)
    assert task_setup.batch_params({"batch_profile": "custom:8000"}) == (10, 8000)
    # 越界收到范围内；坏值退回「保守」，不让任务打不开。
    assert task_setup.batch_params({"batch_profile": "custom:999999"}) == (10, 8000)
    for bad in ("custom:", "custom:abc", "custom:-1", "custom:²", "没有这一档", "", None):
        assert task_setup.batch_params({"batch_profile": bad}) == (4, 2400), bad


@pytest.mark.parametrize("profile,expected", [
    ("custom:3600", (4, 3600)), ("快速", (8, 6400))])
def test_saved_size_reaches_the_effective_settings(profile, expected):
    state = {"batch_profile": profile}
    assert (settings._batch_profile_value(state, "batch_profile_size"),
            settings._batch_profile_value(state, "batch_profile_chars")) == expected


def test_context_advice_grows_with_the_batch_and_the_script():
    sizes = range(batch_size.MIN_CHARS, batch_size.MAX_CHARS + 1, batch_size.STEP_CHARS)
    for code in ("", "eng", "ara", "chi_sim"):
        advice = [batch_size.recommended_context_k(chars, code) for chars in sizes]
        assert advice == sorted(advice), code
    assert batch_size.recommended_context_k(2400, "eng") == 16
    # 中文原文一字约一个 token，同样字符数要更大的上下文。
    assert batch_size.recommended_context_k(2400, "chi_sim") \
        > batch_size.recommended_context_k(2400, "eng")


def test_slider_and_presets_stay_in_step(data_env, qt_app):  # noqa: F811
    panel = _panel(data_env, qt_app)
    try:
        control, seen = panel.batch_seg, []
        control.changed.connect(seen.append)
        control.slider.setValue((3600 - batch_size.MIN_CHARS) // batch_size.STEP_CHARS)
        assert panel.payload()["strategy"]["batch_profile"] == "custom:3600"
        assert not any(control.button(key).isChecked() for key in PRESETS)
        assert "3,600" in control.custom_button.text()
        control.slider.setValue((4800 - batch_size.MIN_CHARS) // batch_size.STEP_CHARS)
        assert panel.payload()["strategy"]["batch_profile"] == "均衡"
        assert control.button("均衡").isChecked()
        control.button("快速").click()
        assert control.chars() == 6400
        assert control.slider.value() == (6400 - batch_size.MIN_CHARS) // batch_size.STEP_CHARS
        assert seen == ["custom:3600", "均衡", "快速"]
    finally:
        panel.close()


def test_free_sizing_is_a_collapsed_second_level(data_env, qt_app):  # noqa: F811
    panel = _panel(data_env, qt_app)
    try:
        panel.advanced_toggle.setChecked(True)
        qt_app.processEvents()
        control = panel.batch_seg
        assert control.presets.isVisible()
        # 说明平时在悬停提示和读屏描述里，调滑块时才写在下面。
        assert not control.hint.isVisible()
        assert "16K" in control.toolTip() or "32K" in control.toolTip()
        assert control.presets.accessibleDescription() == control.toolTip()
        assert not control.slider.isVisible()
        # 收起时也读得到当前大小。
        assert "2,400" in control.custom_button.text()
        control.custom_button.click()
        qt_app.processEvents()
        assert control.slider.isVisible() and control.hint.isVisible()
        # 入口和预设在同一行，排在最后一个预设后面。
        last = control.button("快速")
        assert control.custom_button.mapTo(control, control.custom_button.rect().center()).x() \
            > last.mapTo(control, last.rect().center()).x()
        assert abs(control.custom_button.mapTo(control, control.custom_button.rect().center()).y()
                   - last.mapTo(control, last.rect().center()).y()) <= 2
    finally:
        panel.close()


def test_hint_follows_size_language_and_local_model(data_env, qt_app):  # noqa: F811
    panel = _panel(data_env, qt_app)
    try:
        panel.source_box.setCurrentIndex(panel.source_box.findData("English"))
        assert "16K" in panel.batch_hint.text()
        panel.source_box.setCurrentIndex(panel.source_box.findData("简体中文"))
        assert "32K" in panel.batch_hint.text()
        assert "本机模型" not in panel.batch_hint.text()
        panel.set_local_cost(True)
        assert "本机模型" in panel.batch_hint.text()
        panel.batch_seg.slider.setValue(panel.batch_seg.slider.maximum())
        assert "超时" in panel.batch_hint.text()
    finally:
        panel.close()


def test_custom_size_survives_save_and_reopen(data_env, qt_app):  # noqa: F811
    from folith.qt import adapter
    from folith.qt.setup_panel import TaskSetupPanel

    job_id = _new_task(data_env)
    panel = TaskSetupPanel()
    panel.set_choices(adapter.setup_choices())
    panel.load(adapter.task_setup_view(adapter.EngineConfig(), job_id))
    panel.batch_seg.slider.setValue((5600 - batch_size.MIN_CHARS) // batch_size.STEP_CHARS)
    adapter.apply_task_setup(adapter.EngineConfig(), job_id, panel.payload())
    panel.close()

    reopened = TaskSetupPanel()
    try:
        reopened.set_choices(adapter.setup_choices())
        reopened.load(adapter.task_setup_view(adapter.EngineConfig(), job_id))
        assert reopened.batch_seg.value() == "custom:5600"
        assert reopened.batch_seg.chars() == 5600
        effective = settings.resolve_effective_settings(
            settings.SettingsSources(job_state=adapter.load_state(job_id))).to_job_config()
        assert (effective.batch_size, effective.max_batch_chars) == (7, 5600)
    finally:
        reopened.close()
