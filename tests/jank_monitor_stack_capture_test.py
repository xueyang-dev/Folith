"""P2-21b 残留（CX-61）：后台采样线程默认不再 `sys._current_frames()` 抓 GUI 线程的栈。

CPython 3.11 没有「只取一个线程的帧」的接口：`sys._current_frames()` 每次都为**全进程**
的线程物化一份帧对象，采样线程再全部释放。P2-21 实测这条路径能让停在 C++ 里、已释放
GIL 的线程在 Windows 上 `0xC0000005`；#446 只关掉了对**别的线程**的遍历，GUI 线程自己的
栈仍来自同一个调用。所以：

- 默认（`FOLITH_JANK_STACK_CAPTURE` 未设/空）：不读任何帧。停顿照旧计数，事件带
  `stack_captured: false`，聚合进 `<stack not captured>`。
- `FOLITH_JANK_STACK_CAPTURE=1`：恢复抓栈（诊断用）。
- 显式值优先于 `FOLITH_JANK_OTHER_THREADS`；后者为 1 时隐含打开，保证已有的
  `FOLITH_JANK_OTHER_THREADS=1` 测量（门槛 7/8）栈仍是全的。
"""
from __future__ import annotations

import os
import sys
import time

import pytest

from folith.qt.jank_monitor import (
    ENV_OTHER_THREADS,
    ENV_STACK_CAPTURE,
    JankMonitor,
    capture_other_thread_frames,
    capture_thread_stack,
    gui_stack_getter,
    jank_stack_capture_enabled,
    other_threads_getter,
)


class _TimerStub:
    """Timer seam for tests that must not create a real Qt timer."""

    def __init__(self) -> None:
        self.started = None
        self.stopped = False

    def start(self, interval_ms: int) -> None:
        self.started = interval_ms

    def stop(self) -> None:
        self.stopped = True

    def deleteLater(self) -> None:  # noqa: N802 - mirrors the Qt API
        pass


def _clear(monkeypatch) -> None:
    monkeypatch.delenv(ENV_STACK_CAPTURE, raising=False)
    monkeypatch.delenv(ENV_OTHER_THREADS, raising=False)


# ------------------------------------------------------------------ the switch
def test_the_product_default_does_not_read_any_frames(monkeypatch) -> None:
    """判定门槛：默认不调 `sys._current_frames()`（别改回去）。"""
    _clear(monkeypatch)
    assert jank_stack_capture_enabled() is False
    assert gui_stack_getter() is not capture_thread_stack
    assert gui_stack_getter()(12345) == ()


def test_an_empty_value_means_the_default(monkeypatch) -> None:
    _clear(monkeypatch)
    monkeypatch.setenv(ENV_STACK_CAPTURE, "  ")
    assert jank_stack_capture_enabled() is False


def test_the_switch_turns_capture_on(monkeypatch) -> None:
    _clear(monkeypatch)
    for value in ("1", "true", "yes", "on", " ON "):
        monkeypatch.setenv(ENV_STACK_CAPTURE, value)
        assert jank_stack_capture_enabled() is True, value
        assert gui_stack_getter() is capture_thread_stack


def test_the_switch_turns_capture_off_explicitly(monkeypatch) -> None:
    """显式值优先：`STACK_CAPTURE=0` + `OTHER_THREADS=1` 是判别臂。"""
    _clear(monkeypatch)
    monkeypatch.setenv(ENV_OTHER_THREADS, "1")
    for value in ("0", "false", "off", "no", "disabled"):
        monkeypatch.setenv(ENV_STACK_CAPTURE, value)
        assert jank_stack_capture_enabled() is False, value
        assert gui_stack_getter() is not capture_thread_stack


def test_the_diagnostic_all_thread_mode_keeps_complete_stacks(monkeypatch) -> None:
    """`FOLITH_JANK_OTHER_THREADS=1` 的测量（门槛 7/8）不能突然只剩空栈。"""
    _clear(monkeypatch)
    monkeypatch.setenv(ENV_OTHER_THREADS, "1")
    assert jank_stack_capture_enabled() is True
    assert gui_stack_getter() is capture_thread_stack
    assert jank_stack_capture_enabled({ENV_STACK_CAPTURE: ""}) is False
    assert jank_stack_capture_enabled({ENV_OTHER_THREADS: "1"}) is True


# --------------------------------------------------- a stall without any frames
def test_a_stall_is_counted_and_names_no_function(monkeypatch) -> None:
    """关掉抓栈之后：停顿数、`blocked_ms`、事件形态都保留，只是没有函数名。"""
    _clear(monkeypatch)
    calls = []
    real_current_frames = sys._current_frames
    monkeypatch.setattr(
        sys, "_current_frames",
        lambda: calls.append(1) or real_current_frames())
    monitor = JankMonitor(pulse_interval_ms=20.0, poll_interval_ms=10.0,
                          stack_getter=gui_stack_getter(),
                          threads_getter=other_threads_getter())
    monitor.start(_TimerStub())
    try:
        monitor.mark_pulse()
        time.sleep(0.12)  # longer than capture_after_s (2 periods = 40 ms)
        event = monitor.mark_pulse()
    finally:
        summary = monitor.stop()

    assert event is not None
    assert event["severity"] == "slow"
    assert event["stack_captured"] is False
    assert event["stack"] == []
    assert event["blocked_ms"] > 0
    assert summary["slow_count"] == 1
    assert summary["longest"] is not None
    assert [row["stack"] for row in summary["top_stacks"]] == [[]]  # `<stack not captured>`
    assert summary["stack_capture"]["attempts"] >= 1
    assert summary["stack_capture"]["succeeded"] == 0
    assert calls == []  # the whole point: no frame object was ever materialised


def test_the_gui_health_monitor_uses_the_gated_getters(monkeypatch) -> None:
    """组合根（`ui_health`）必须传入受开关控制的 getter，而不是库里的默认值。"""
    pytest.importorskip("PySide6")
    _clear(monkeypatch)
    from folith.qt import ui_health

    captured = {}

    class _FakeMonitor:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        def start(self, timer=None):
            pass

        def stop(self):
            return {}

    monkeypatch.setattr(ui_health, "JankMonitor", _FakeMonitor)
    health = ui_health.UiHealthMonitor(app=None, window=None, paths=None)
    try:
        assert health._start_jank() is not None
    finally:
        health._stop_jank()

    assert captured["stack_getter"] is not capture_thread_stack
    assert captured["stack_getter"](12345) == ()
    assert captured["threads_getter"] is not None
    assert captured["threads_getter"](None) == ({}, False)


def test_the_library_seam_still_defaults_to_full_capture() -> None:
    """`JankMonitor` 默认仍是完整抓栈：组合根选，测试注入，别在库里偷偷改口径。"""
    monitor = JankMonitor(clock=lambda: 0.0, wall_clock=lambda: 0.0)
    assert monitor._stack_getter is capture_thread_stack
    # An explicit injection always wins, which is how the product gates it.
    gated = JankMonitor(clock=lambda: 0.0, wall_clock=lambda: 0.0,
                        stack_getter=gui_stack_getter())
    assert gated._stack_getter is not capture_thread_stack


def test_the_switch_does_not_change_other_threads(monkeypatch) -> None:
    """两个开关独立：关 GUI 抓栈不影响 `FOLITH_JANK_OTHER_THREADS` 的语义。"""
    _clear(monkeypatch)
    monkeypatch.setenv(ENV_STACK_CAPTURE, "0")
    assert jank_stack_capture_enabled() is False
    assert other_threads_getter()(None) == ({}, False)
    monkeypatch.setenv(ENV_OTHER_THREADS, "1")
    assert jank_stack_capture_enabled() is False  # explicit 0 still wins
    assert other_threads_getter() is capture_other_thread_frames


def test_import_time_environment_is_not_required(monkeypatch) -> None:
    """开关按调用时读环境，和 `jank_monitor_enabled` 一致（进程内可切换）。"""
    _clear(monkeypatch)
    assert jank_stack_capture_enabled() is False
    monkeypatch.setenv(ENV_STACK_CAPTURE, "1")
    assert jank_stack_capture_enabled() is True
    monkeypatch.setenv(ENV_STACK_CAPTURE, "0")
    assert jank_stack_capture_enabled() is False
    assert os.environ.get(ENV_STACK_CAPTURE) == "0"
