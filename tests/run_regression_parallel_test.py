"""G-10：Windows/macOS 上按文件并行时，QSettings 与家目录必须按进程隔离。"""
from __future__ import annotations

import sys
import textwrap
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))

import run_regression


def _probe_tests(tmp_path: Path, shared: Path) -> Path:
    """两个测试文件，各自把「自己看到的 QSettings 目录」写进同一个共享文件。"""
    tests_dir = tmp_path / "tests"
    tests_dir.mkdir()
    for name in ("isolation_a_test.py", "isolation_b_test.py"):
        (tests_dir / name).write_text(textwrap.dedent(f"""\
            import os
            from pathlib import Path


            def test_settings_dir_is_private():
                value = os.environ.get("{run_regression.SETTINGS_DIR_ENV}")
                assert value, "并行进程必须在私有 QSettings 目录里跑"
                assert Path(value).is_dir()
                with open({str(shared)!r}, "a", encoding="utf-8") as handle:
                    handle.write(value + "\\n")
                assert os.environ.get("{run_regression.ISOLATED_FLAG_ENV}") == "1"
            """), encoding="utf-8")
    return tests_dir


def test_parallel_on_non_linux_requires_the_isolation_switch(tmp_path, monkeypatch, capsys):
    if sys.platform.startswith("linux"):
        pytest.skip("Linux 上 --jobs 一直可用，不需要开关")
    monkeypatch.setattr(run_regression, "TESTS", tmp_path / "tests")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "x_test.py").write_text("def test_x():\n    assert True\n")
    monkeypatch.setattr(sys, "argv", ["run_regression.py", "-j", "2", "-k", "x_test"])
    assert run_regression.main() == 2
    assert "--isolate-qsettings" in capsys.readouterr().err


def test_each_parallel_process_gets_its_own_settings_dir(tmp_path, monkeypatch):
    shared = tmp_path / "seen.txt"
    tests_dir = _probe_tests(tmp_path, shared)
    monkeypatch.setattr(run_regression, "ROOT", tmp_path)
    monkeypatch.setattr(run_regression, "TESTS", tests_dir)
    monkeypatch.setattr(run_regression, "LOGS", tmp_path / ".regression-logs")
    monkeypatch.setattr(sys, "argv", ["run_regression.py", "-j", "2",
                                      "--isolate-qsettings", "-k", "isolation_"])
    # Linux 上 -j 2 本来就允许；其它平台加了开关也允许。
    assert run_regression.main() == 0
    seen = [line for line in shared.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(seen) == 2
    assert len(set(seen)) == 2, "两个进程必须拿到不同的 QSettings 目录"


def test_the_isolation_switch_is_off_by_default(tmp_path, monkeypatch):
    """不开开关时不注入 FOLITH_QT_SETTINGS_DIR（串行/现有 CI 行为不变）。"""
    tests_dir = tmp_path / "tests"
    tests_dir.mkdir()
    (tests_dir / "solo_test.py").write_text(textwrap.dedent(f"""\
        import os


        def test_env_is_absent():
            assert "{run_regression.SETTINGS_DIR_ENV}" not in os.environ
            assert "{run_regression.ISOLATED_FLAG_ENV}" not in os.environ
        """), encoding="utf-8")
    monkeypatch.setattr(run_regression, "ROOT", tmp_path)
    monkeypatch.setattr(run_regression, "TESTS", tests_dir)
    monkeypatch.setattr(run_regression, "LOGS", tmp_path / ".regression-logs")
    monkeypatch.setattr(sys, "argv", ["run_regression.py", "-k", "solo_test"])
    assert run_regression.main() == 0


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
