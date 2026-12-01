"""G-8：文档合入不再取消 main 全量 + 已知 flake 的机械隔离。

两件事各有一组断言：

1. `full-regression.yml` 的 `paths-ignore` **只在 push** 上（每晚与 Release Validation
   照旧全量），且纯文档 PR 的 `docs` 档要选中会读文档的测试与品牌/冒烟不变式；
2. `tests/flaky_watch.txt` + `run_regression.py --deselect-from/--only-from`：
   门禁排除名单里的用例，`flaky-watch` job 单独跑且不挡门；名单为空时行为不变。
"""
from __future__ import annotations

import importlib.util
import re
import sys
import textwrap
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))

import run_regression


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


ci_changes = _load("ci_changes_flaky", REPO / "scripts" / "ci_changes.py")


def _workflow(name: str) -> str:
    return (REPO / ".github" / "workflows" / name).read_text(encoding="utf-8")


# --- 名单解析 ---------------------------------------------------------------

def test_the_list_parses_nodeid_and_ignores_prose(tmp_path: Path):
    path = tmp_path / "flaky.txt"
    path.write_text(textwrap.dedent("""\
        # 注释与空行都不算条目

        tests/a_test.py::test_one | 证据 | 负责人 | 2026-12-01
        tests/b_test.py::test_two[param] | 证据 | 负责人 | 2026-12-02
        """), encoding="utf-8")
    assert run_regression.load_flaky_watch(path) == {
        "tests/a_test.py": ["tests/a_test.py::test_one"],
        "tests/b_test.py": ["tests/b_test.py::test_two[param]"],
    }


def test_an_empty_or_missing_list_changes_nothing(tmp_path: Path):
    empty = tmp_path / "empty.txt"
    empty.write_text("# 只有注释\n\n", encoding="utf-8")
    assert run_regression.load_flaky_watch(empty) == {}
    assert run_regression.load_flaky_watch(tmp_path / "missing.txt") == {}
    command = run_regression._command(REPO / "tests" / "smoke_test.py", "pytest",
                                      tmp_path / "scratch")
    assert not any(arg.startswith("--deselect") for arg in command)


def test_the_checked_in_list_is_wellformed():
    """名单里的每个 nodeid 都要指向一个真实的测试文件（改名/删除后必须更新名单）。"""
    entries = run_regression.load_flaky_watch(REPO / "tests" / "flaky_watch.txt")
    assert entries, "首批至少要有 jank_monitor 那一条"
    lines = [line for line in (REPO / "tests" / "flaky_watch.txt").read_text(encoding="utf-8").splitlines()
             if line.strip() and not line.lstrip().startswith("#")]
    for file_part, nodeids in entries.items():
        assert (REPO / file_part).is_file(), f"名单里的文件不存在：{file_part}"
        for nodeid in nodeids:
            assert nodeid.split("::", 1)[0] == file_part
    # 每条都要有「来源证据 | 负责人 | 加入日期」三列，否则以后不敢删。
    for line in lines:
        assert len(line.split("|")) == 4, line


def test_the_first_batch_is_the_jank_monitor_case():
    entries = run_regression.load_flaky_watch(REPO / "tests" / "flaky_watch.txt")
    assert entries == {"tests/jank_monitor_test.py": [
        "tests/jank_monitor_test.py::test_attribute_frame_names_a_busy_loop_even_inside_a_library_call"]}


# --- run_regression 接线 ----------------------------------------------------

def test_deselect_and_only_args_are_wired(tmp_path: Path, monkeypatch):
    """`--deselect-from` 把 nodeid 交给对应文件，`--only-from` 只跑这些 nodeid。"""
    tests_dir = tmp_path / "tests"
    tests_dir.mkdir()
    for name in ("probe_a_test.py", "probe_b_test.py"):
        (tests_dir / name).write_text(textwrap.dedent("""\
            def test_kept():
                assert True

            def test_flaky_one():
                assert True
            """), encoding="utf-8")
    flaky = tmp_path / "flaky.txt"
    flaky.write_text("tests/probe_a_test.py::test_flaky_one | 证据 | 负责人 | 2026-12-01\n",
                     encoding="utf-8")

    monkeypatch.setattr(run_regression, "ROOT", tmp_path)
    monkeypatch.setattr(run_regression, "TESTS", tests_dir)
    monkeypatch.setattr(run_regression, "LOGS", tmp_path / ".regression-logs")
    monkeypatch.setattr(sys, "argv", ["run_regression.py", "-k", "probe_",
                                      "--deselect-from", str(flaky),
                                      "--tsv", str(tmp_path / "out.tsv")])
    assert run_regression.main() == 0
    rows = [line.split("\t") for line in (tmp_path / "out.tsv").read_text().splitlines()[1:]]
    by_file = {row[2]: row[4] for row in rows}
    # probe_a 的 2 个用例里 deselect 掉 1 个 → 只剩 1 个；probe_b 不受影响。
    assert by_file["probe_a_test.py"].startswith("1 passed")
    assert by_file["probe_b_test.py"].startswith("2 passed")

    monkeypatch.setattr(sys, "argv", ["run_regression.py", "--only-from", str(flaky)])
    assert run_regression.main() == 0


def test_only_from_a_file_with_no_entries_fails_loudly(tmp_path: Path, monkeypatch):
    """名单为空时 flaky-watch job 应该明确说「没东西可跑」，而不是静默成功。"""
    tests_dir = tmp_path / "tests"
    tests_dir.mkdir()
    (tests_dir / "probe_test.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    empty = tmp_path / "empty.txt"
    empty.write_text("# 空\n", encoding="utf-8")
    monkeypatch.setattr(run_regression, "ROOT", tmp_path)
    monkeypatch.setattr(run_regression, "TESTS", tests_dir)
    monkeypatch.setattr(run_regression, "LOGS", tmp_path / ".regression-logs")
    monkeypatch.setattr(sys, "argv", ["run_regression.py", "--only-from", str(empty)])
    assert run_regression.main() == 1


# --- 工作流接线 -------------------------------------------------------------

def test_docs_are_ignored_only_on_the_push_trigger():
    workflow = _workflow("full-regression.yml")
    on_block = workflow.split("on:", 1)[1].split("permissions:", 1)[0]
    push_block = on_block.split("schedule:", 1)[0]
    assert "paths-ignore:" in push_block
    assert '"docs/**"' in push_block and '"**/*.md"' in push_block
    # schedule / workflow_call / workflow_dispatch 不在 push 块里，也就没有 paths-ignore
    for trigger in ("schedule:", "workflow_call:", "workflow_dispatch:"):
        tail = on_block.split(trigger, 1)[1]
        assert "paths-ignore" not in tail, trigger


def test_the_full_runs_deselect_the_known_flakes():
    """每个全量 job 都要 deselect：linux、windows，以及手动开关的 windows-parallel。"""
    workflow = _workflow("full-regression.yml")
    assert workflow.count("--deselect-from tests/flaky_watch.txt") >= 2
    segments = re.split(r"\n  (?=[A-Za-z])", workflow)
    for job in ("linux", "windows", "windows-parallel"):
        block = next((seg for seg in segments if seg.startswith(f"{job}:")), "")
        assert "--deselect-from tests/flaky_watch.txt" in block, job


def test_the_flaky_watch_job_never_gates():
    workflow = _workflow("full-regression.yml")
    job = workflow.split("flaky-watch:", 1)[1].split("shared-qt-macos:", 1)[0]
    assert "continue-on-error: true" in job
    assert "--only-from tests/flaky_watch.txt" in job
    gate = workflow.split("gate:", 1)[1]
    assert "flaky-watch" not in gate.split("steps:", 1)[0]


def test_a_docs_only_pr_still_runs_the_tests_that_read_docs():
    """纯文档 PR 不再跑全量，所以文档档必须自己带上会读文档的测试与不变式。"""
    result = ci_changes.classify(["docs/evidence/0.8.5-x.md", "README.md"])
    assert result["code"] == "false"
    docs_tier = set(result["docs_tests"].split(","))
    for expected in ("brand_regression_test.py", "brand_assets_test.py",
                     "brand_compatibility_test.py", "readme_sync_test.py",
                     "agents_rules_test.py", "a65_privacy_test.py",
                     "smoke_test.py", "line_budget_test.py", "ci_changes_test.py"):
        assert expected in docs_tier, expected
