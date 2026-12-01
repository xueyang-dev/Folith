"""CX-61 第 2 项：客户端的每个 ``QThreadPool`` 都从同一个入口建，默认不回收线程。

Qt 的 ``expiryTimeout`` 默认 30 000 ms：线程空闲满 30 s 就被池销毁。CPython 3.11 +
PySide6 下，那条线程刚跑过 Python ``QRunnable``，销毁时在它自己身上拆 ``PyThreadState``
和 Shiboken 包装；CX-61 测到的 Windows 崩溃恰好固定在启动后 ``t ≈ 30.4 s``（与跑了
6 轮还是 12 轮无关），正是这种按墙钟走的固定时钟，而不是按轮数累积的负载
（`.audit/2026-12-01-cx61`）。

所以：``new_thread_pool()`` 默认 ``setExpiryTimeout(-1)``（不过期），并保留
``FOLITH_QTHREADPOOL_EXPIRY_MS`` 覆盖，让 Windows 侧还能不改代码做
「30 s / 5 s / -1」三臂对照。
"""
from __future__ import annotations

import ast
import logging
from pathlib import Path

import pytest

from folith.qt.thread_pools import (
    DEFAULT_EXPIRY_MS,
    ENV_EXPIRY_MS,
    expiry_timeout_ms,
    new_thread_pool,
)

ROOT = Path(__file__).resolve().parents[1]


# ------------------------------------------------------------------ the value
def test_the_default_is_no_expiry() -> None:
    assert DEFAULT_EXPIRY_MS == -1
    assert expiry_timeout_ms({}) == -1
    assert expiry_timeout_ms({ENV_EXPIRY_MS: ""}) == -1
    assert expiry_timeout_ms({ENV_EXPIRY_MS: "   "}) == -1


def test_the_environment_can_restore_a_finite_expiry() -> None:
    """判别实验要能跑：30 s（Qt 默认）与 5 s（看崩溃是否前移）。"""
    assert expiry_timeout_ms({ENV_EXPIRY_MS: "30000"}) == 30000
    assert expiry_timeout_ms({ENV_EXPIRY_MS: "5000"}) == 5000
    assert expiry_timeout_ms({ENV_EXPIRY_MS: " 0 "}) == 0
    for value in ("-1", "-42"):
        assert expiry_timeout_ms({ENV_EXPIRY_MS: value}) == -1


@pytest.mark.parametrize("value", ["soon", "1.5", "0x10", "true"])
def test_an_unparsable_override_falls_back_with_a_warning(value, caplog) -> None:
    with caplog.at_level(logging.WARNING, logger="folith.qt.thread_pools"):
        assert expiry_timeout_ms({ENV_EXPIRY_MS: value}) == -1
    assert ENV_EXPIRY_MS in caplog.text


# ------------------------------------------------------------------- the pool
def test_a_pool_is_built_with_no_expiry() -> None:
    pytest.importorskip("PySide6")
    pool = new_thread_pool()
    try:
        assert pool.expiryTimeout() == -1
        assert pool.parent() is None
        # Unset bounds keep Qt's own defaults (the caller asks for a bound).
        assert pool.maxThreadCount() > 1
    finally:
        pool.waitForDone(1000)


def test_the_pool_takes_the_bounds_and_the_name() -> None:
    pytest.importorskip("PySide6")
    pool = new_thread_pool(max_threads=1, name="TestPool")
    try:
        assert pool.maxThreadCount() == 1
        assert pool.objectName() == "TestPool"
    finally:
        pool.waitForDone(1000)
    # A zero/negative bound would make every submit wait forever; clamp to 1.
    clamped = new_thread_pool(max_threads=0)
    try:
        assert clamped.maxThreadCount() == 1
    finally:
        clamped.waitForDone(1000)


def test_the_environment_reaches_a_real_pool(monkeypatch) -> None:
    pytest.importorskip("PySide6")
    monkeypatch.setenv(ENV_EXPIRY_MS, "1234")
    pool = new_thread_pool()
    try:
        assert pool.expiryTimeout() == 1234
    finally:
        pool.waitForDone(1000)


def test_the_task_runner_pool_is_covered(monkeypatch) -> None:
    """`TaskRunner` 是最忙的池（翻译 worker 回调），它的过期限必须也是 -1。"""
    pytest.importorskip("PySide6")
    monkeypatch.delenv(ENV_EXPIRY_MS, raising=False)
    from folith.qt.workers import TaskRunner

    runner = TaskRunner(max_threads=2)
    try:
        assert runner.pool.expiryTimeout() == -1
        assert runner.pool.maxThreadCount() == 2
        # #363: the pool stays parentless so its destructor never joins on the GUI thread.
        assert runner.pool.parent() is None
    finally:
        runner.pool.waitForDone(1000)
        runner.pool = None


# ---------------------------------------------------- the guard on new pools
def test_no_module_builds_a_pool_of_its_own() -> None:
    """新增池必须走 `new_thread_pool()`，否则 Qt 的 30 s 过期限又悄悄回来了。"""
    offenders: list[str] = []
    for path in sorted((ROOT / "folith").rglob("*.py")):
        if path.name == "thread_pools.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = (func.id if isinstance(func, ast.Name)
                    else func.attr if isinstance(func, ast.Attribute) else "")
            if name != "QThreadPool":
                continue
            offenders.append(f"{path.relative_to(ROOT)}:{node.lineno}")
    assert offenders == [], (
        "route these through folith.qt.thread_pools.new_thread_pool(): "
        + ", ".join(offenders))
