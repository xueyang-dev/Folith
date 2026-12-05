"""G-10：Windows/macOS 上按文件并行时，QSettings 与家目录必须按进程隔离。

这里只测 `run_regression.process_env()`（纯函数）与两件事实：非 Linux 上并行必须显式
开开关、产品侧 QSettings 的入口认那个变量。**不要在测试里嵌套调用 `main()`**：那会在
全量回归里再起一层 runner，慢且会被外层隔离环境干扰（第一次试跑就是这么红的）。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))

import run_regression


def test_default_process_env_is_unchanged(tmp_path, monkeypatch):
    """不开并行隔离时不*新增*重定向——串行与现有 CI 行为不变。

    注意环境是继承的：如果外层（例如一次 `--isolate-qsettings` 的父 runner）已经设了
    `FOLITH_QT_SETTINGS_DIR`，这里看到它是对的；不该出现的是「未开开关却改了指向」。
    """
    monkeypatch.delenv(run_regression.SETTINGS_DIR_ENV, raising=False)
    monkeypatch.delenv(run_regression.ISOLATED_FLAG_ENV, raising=False)
    env = run_regression.process_env(tmp_path / "scratch", isolate_home=False,
                                     isolate_settings=False)
    assert env["TMPDIR"] == str(tmp_path / "scratch")
    assert run_regression.SETTINGS_DIR_ENV not in env
    assert run_regression.ISOLATED_FLAG_ENV not in env


def test_isolation_gives_each_process_a_private_settings_dir(tmp_path):
    first = run_regression.process_env(tmp_path / "a", isolate_home=False,
                                       isolate_settings=True)
    second = run_regression.process_env(tmp_path / "b", isolate_home=False,
                                        isolate_settings=True)
    for env in (first, second):
        directory = Path(env[run_regression.SETTINGS_DIR_ENV])
        assert directory.is_dir(), "settings 目录必须预先建好"
        assert env[run_regression.ISOLATED_FLAG_ENV] == "1"
    assert first[run_regression.SETTINGS_DIR_ENV] != second[run_regression.SETTINGS_DIR_ENV]


def test_isolation_also_redirects_the_home_style_variables(tmp_path):
    """Windows 上 `Path.home()` 看 USERPROFILE、Qt 缓存看 APPDATA/LOCALAPPDATA。"""
    env = run_regression.process_env(tmp_path / "s", isolate_home=True,
                                     isolate_settings=True)
    scratch = str(tmp_path / "s")
    for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP"):
        assert env[name].startswith(scratch), name
    assert Path(env["HOME"]).is_dir()


def test_parallel_on_non_linux_requires_the_isolation_switch(tmp_path, monkeypatch, capsys):
    if sys.platform.startswith("linux"):
        pytest.skip("Linux 上 --jobs 一直可用，不需要开关")
    tests_dir = tmp_path / "tests"
    tests_dir.mkdir()
    (tests_dir / "x_test.py").write_text("def test_x():\n    assert True\n", encoding="utf-8")
    monkeypatch.setattr(run_regression, "TESTS", tests_dir)
    monkeypatch.setattr(sys, "argv", ["run_regression.py", "-j", "2", "-k", "x_test"])
    # 不带开关时在跑任何测试之前就拒绝，退出码 2。
    assert run_regression.main() == 2
    assert "--isolate-qsettings" in capsys.readouterr().err


def test_the_product_preferences_follow_the_redirect(tmp_path, monkeypatch):
    """产品侧唯一构造 QSettings 的入口认这个变量（G-10 的依据）。"""
    pytest.importorskip("PySide6")
    monkeypatch.setenv(run_regression.SETTINGS_DIR_ENV, str(tmp_path / "probe"))
    from folith.qt import preferences

    store = preferences.settings()
    target = (tmp_path / "probe" / preferences.ORGANIZATION
              / f"{preferences.APPLICATION}.ini").resolve()
    assert Path(store.fileName()).resolve() == target
    store.setValue("task/enable_report", True)
    store.sync()
    assert target.is_file()


def test_no_product_module_constructs_qsettings_behind_that_entry():
    """绕过 `preferences.settings()` 直接 new QSettings 的地方会让隔离失效。"""
    offenders = []
    for path in REPO.joinpath("folith").rglob("*.py"):
        text = path.read_text(encoding="utf-8", errors="replace")
        if "QSettings(" in text and path.name != "preferences.py":
            offenders.append(path.relative_to(REPO).as_posix())
    assert offenders == [], f"这些模块绕过了 preferences.settings()：{offenders}"
