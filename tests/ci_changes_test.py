"""Change classification for the tiered CI (scripts/ci_changes.py)."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent

_SPEC = importlib.util.spec_from_file_location(
    "ci_changes", Path(__file__).resolve().parent.parent / "scripts" / "ci_changes.py")
ci_changes = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(ci_changes)


def test_documentation_only_runs_the_tests_that_read_docs():
    result = ci_changes.classify(["docs/guide.md", "README.md", "promo/x.html"])
    assert result["code"] == "false" and result["risk"] == "false"
    assert "readme_sync_test.py" in result["docs_tests"].split(",")


def test_shared_code_runs_the_full_pr_tier_without_risk():
    result = ci_changes.classify(["folith/qt/views.py"])
    assert (result["code"], result["risk"], result["packaging"]) == ("true", "false", "false")


def test_persistence_recovery_and_concurrency_paths_need_the_risk_regression():
    for path in ("folith/state_migration.py", "folith/store_lock.py",
                 "folith/review_scheduler.py", "tests/workflow_recovery_test.py"):
        assert ci_changes.classify([path])["risk"] == "true", path


def test_ci_changes_exercise_everything_and_unknown_paths_count_as_code():
    assert ci_changes.classify([".github/workflows/pr-checks.yml"])["risk"] == "true"
    assert ci_changes.classify(["some/new/thing.txt"])["code"] == "true"
    assert ci_changes.classify([])["code"] == "true"


def test_packaging_inputs_request_release_validation():
    for path in ("packaging/folith-windows.nsi", "requirements.txt",
                 "scripts/build_qt_dmg.sh", "scripts/qt_release_checks.py"):
        assert ci_changes.classify([path])["packaging"] == "true", path


def test_async_knowledge_commits_are_checked_on_windows():
    filename = "knowledge_async_commit_test.py"
    result = ci_changes.classify([f"tests/{filename}"])
    assert result["risk"] == "true"
    assert any(needle in filename for needle in result["risk_tests"].split(","))


def _needles(path: str) -> list[str]:
    return ci_changes.classify([path])["tests"].split(",")


def test_every_code_pr_starts_with_the_smoke_and_invariant_tests():
    for path in ("core.py", "folith/qt/dialogs.py", "packaging/folith-windows.nsi"):
        needles = _needles(path)
        for expected in ("smoke", "agents_rules", "brand_regression",
                         "line_budget", "ci_changes"):
            assert expected in needles, (path, expected)
        assert "" not in needles


def test_a_small_module_change_runs_the_tests_that_reference_it():
    """17 个测试 import 了 dialogs；区域集（全部 qt_*）是 137 个，不该用。"""
    result = ci_changes.classify(["folith/qt/dialogs.py"])
    needles = result["tests"].split(",")
    assert 0 < int(result["selected_tests"]) <= 60
    assert "qt_settings_dialog_ui_test.py" in needles
    assert "qt_" not in needles, "有引用集的时候不应该退回整片 qt 区域"


def test_a_hub_module_runs_its_area_instead_of_the_full_suite():
    """core.py 被 320 个测试 import：按引用集选等于全量，改跑 core 区域。"""
    result = ci_changes.classify(["core.py"])
    needles = result["tests"].split(",")
    assert "state_" in needles and "engine_" in needles
    total = len(ci_changes._test_names())
    assert 0 < int(result["selected_tests"]) < total // 2


def test_a_changed_test_file_runs_itself():
    needles = _needles("tests/state_journal_test.py")
    assert "state_journal_test.py" in needles


def test_ci_inputs_run_the_selector_and_runner_tests():
    needles = _needles(".github/workflows/pr-checks.yml")
    assert "ci_changes" in needles and "run_regression" in needles
    assert _needles("scripts/ci_changes.py") == needles


def test_packaging_inputs_run_the_packaging_tests():
    needles = _needles("packaging/folith-windows.nsi")
    assert "brand_assets" in needles and "desktop_app_identity" in needles


def test_an_unmapped_module_falls_back_to_an_area_not_the_full_suite():
    result = ci_changes.classify(["folith/zz_never_referenced_module.py"])
    assert "state_" in result["tests"].split(",")
    assert 0 < int(result["selected_tests"]) < len(ci_changes._test_names()) // 2


def test_no_pr_tier_is_the_complete_regression():
    total = len(ci_changes._test_names())
    for path in ("core.py", "folith/__init__.py", "folith/qt/__init__.py",
                 "folith/qt/adapter.py", "qt_client.py", "tests/conftest.py"):
        selected = int(ci_changes.classify([path])["selected_tests"])
        assert 0 < selected < total * 0.5, (path, selected, total)


def test_an_empty_change_list_still_selects_the_smoke_tier():
    """空 -k 会让 run_regression.py 退回全量；选择器永远不能给出空列表。"""
    result = ci_changes.classify([])
    assert result["code"] == "true"
    assert "smoke" in result["tests"].split(",")
    assert int(result["selected_tests"]) > 0


def test_documentation_only_prs_select_no_code_tier():
    result = ci_changes.classify(["docs/guide.md", "README.zh-CN.md"])
    assert result["code"] == "false"
    assert result["selected_tests"] == "0"


def test_the_selected_needles_all_match_at_least_one_test_file():
    """拼错的片段会被 run_regression.py 静默忽略（选不到文件就只剩冒烟）。"""
    for path in ("core.py", "folith/qt/dialogs.py", "packaging/folith-windows.nsi",
                 ".github/workflows/pr-checks.yml", "pyproject.toml"):
        needles = _needles(path)
        unmatched = [n for n in needles if not ci_changes.matched_tests([n])]
        assert not unmatched, (path, unmatched)


def test_an_engine_module_runs_the_tests_that_use_its_public_names():
    """`tm_store` 大多经 `core` 间接被调：只按 import 反查会漏掉 `tm_*`（G-4）。"""
    needless = _needles("folith/engine/tm_store.py")
    assert "tm_fuzzy_matching_test.py" in needless
    assert "tm_context_scope_test.py" in needless
    assert 0 < int(ci_changes.classify(["folith/engine/tm_store.py"])["selected_tests"]) < 100


def test_engine_runtime_state_selects_the_runtime_tests():
    needless = _needles("folith/engine/runtime_state.py")
    assert "runtime_state_test.py" in needless
    assert any(n.startswith("runtime_") for n in needless)


def test_engine_glossary_checks_selects_the_glossary_tests():
    needless = _needles("folith/engine/glossary_checks.py")
    assert "glossary_tm_preservation_test.py" in needless


def test_a_private_engine_helper_falls_back_to_the_engine_area():
    """没有公开名（`_link.py` 这种）时退回 engine 区域集，而不是什么都不跑。"""
    needless = _needles("folith/engine/_link.py")
    for expected in ("delivery_", "glossary_", "tm_", "runtime_state", "worker_"):
        assert expected in needless, expected


def test_every_engine_module_selects_tests_and_never_the_whole_suite():
    """新增 engine 模块不能悄悄变成「PR 上什么都不跑」，也不能变成全量。"""
    total = len(ci_changes._test_names())
    modules = sorted(path.name for path in (REPO / "folith" / "engine").glob("*.py")
                     if path.name != "__init__.py")
    assert len(modules) >= 20
    for name in modules:
        needless = ci_changes.tests_for([f"folith/engine/{name}"])
        selected = len(ci_changes.matched_tests(needless))
        assert 0 < selected < total * 0.5, (name, selected, total)


def test_windows_risk_runs_only_the_risk_tests_that_touch_the_change():
    """17 分钟的全风险集只在 main 的 Windows 全量里；PR 上取交集。"""
    result = ci_changes.classify(["folith/store_lock.py"])
    needles = result["risk_tests"].split(",")
    assert needles == ["state_mutation_lock_test.py"]
    assert len(needles) < len(ci_changes.RISK_TESTS)


def test_an_unmapped_risk_change_runs_the_fixed_small_smoke_set():
    result = ci_changes.classify(["folith/zz_new_lock_module.py"])
    assert result["risk"] == "true"
    assert set(result["risk_tests"].split(",")) == set(ci_changes.RISK_SMOKE_TESTS)


def test_the_risk_selection_is_a_subset_of_the_risk_universe():
    universe = set(ci_changes.matched_tests(list(ci_changes.RISK_TESTS)))
    for path in ("folith/store_lock.py", "core.py", "tests/state_journal_test.py",
                 "folith/engine/runtime_state.py"):
        chosen = set(ci_changes.classify([path])["risk_tests"].split(","))
        assert chosen <= universe, (path, sorted(chosen - universe)[:3])


def test_qt_ui_is_only_true_when_the_qt_interface_can_change():
    for path, expected in (
            ("folith/qt/views.py", "true"),
            ("qt_client.py", "true"),
            ("packaging/folith-windows.nsi", "true"),
            ("folith/resources/locales/en.json", "true"),
            ("tests/qt_window_migration_test.py", "true"),
            ("pyproject.toml", "true"),
            ("tests/conftest.py", "true"),
            (".github/workflows/pr-checks.yml", "true"),
            ("folith/engine/runtime_state.py", "false"),
            ("core.py", "false"),
            ("docs/guide.md", "false")):
        assert ci_changes.classify([path])["qt_ui"] == expected, path


def test_shared_qt_jobs_are_gated_by_the_qt_ui_output():
    """工作流必须真的接上 qt_ui，否则上面那项只是算着好看。"""
    workflow = (REPO / ".github" / "workflows" / "pr-checks.yml").read_text(encoding="utf-8")
    assert "needs.changes.outputs.qt_ui == 'true'" in workflow
    assert "qt_ui: ${{ steps.classify.outputs.qt_ui }}" in workflow


def test_changing_a_risk_test_file_selects_only_itself_in_the_risk_slice():
    """改一个风险测试文件时，windows-risk 只跑它自己（不回退到冒烟集）。"""
    needles = ci_changes.classify(["tests/state_journal_test.py"])["risk_tests"].split(",")
    assert needles == ["state_journal_test.py"]


def _full_regression_workflow() -> str:
    return (REPO / ".github" / "workflows" / "full-regression.yml").read_text(encoding="utf-8")


def test_main_full_regression_cancels_only_superseded_pushes():
    """连推三次不能并发跑三份全量：push 分组只保最新，其它事件各自成组不取消。"""
    workflow = _full_regression_workflow()
    assert "group: full-regression-${{ github.ref }}-${{ github.event_name }}" in workflow
    assert "cancel-in-progress: ${{ github.event_name == 'push' }}" in workflow


def test_main_full_regression_keeps_the_nightly_and_release_triggers():
    """限并发不能顺手改触发面：每晚与 Release Validation（workflow_call）还在。"""
    workflow = _full_regression_workflow()
    assert "branches: [main]" in workflow
    assert "schedule:" in workflow and "workflow_call:" in workflow


# --- G-9：带 Windows 分支的测试/模块必须上 Windows 切片 -------------------------

def test_a_changed_test_file_with_windows_branches_joins_the_windows_slice():
    """#709 的写集：`ui_health.py` + `ui_watchdog_test.py`（含 `sys.platform != "win32"`）。

    当时它的名字不在风险名单里，Windows 上一次都没跑；复核在 Windows 实测 4/4 失败。
    """
    result = ci_changes.classify(["folith/qt/ui_health.py", "tests/ui_watchdog_test.py"])
    assert result["risk"] == "true"
    needles = result["risk_tests"].split(",")
    assert "ui_watchdog_test.py" in needles
    assert int(result["selected_tests"]) <= 10, "只加相交的文件，别把整片风险集搬上 Windows"


def test_a_windows_branch_test_file_alone_pulls_the_windows_job():
    result = ci_changes.classify(["tests/ui_watchdog_test.py"])
    assert result["risk"] == "true"
    assert result["risk_tests"].split(",") == ["ui_watchdog_test.py"]


def test_a_linux_only_change_adds_no_windows_tests():
    """纯 Linux、无 Windows 分支的改动不能因此多跑一遍 Windows。"""
    result = ci_changes.classify(["folith/translation_core/memory.py"])
    assert result["risk"] == "false"
    assert set(result["risk_tests"].split(",")) == set(ci_changes.RISK_SMOKE_TESTS)


def test_a_module_with_windows_branches_pulls_the_tests_that_reference_it():
    result = ci_changes.classify(["folith/desktop/paths.py"])
    assert result["risk"] == "true"
    needles = set(result["risk_tests"].split(","))
    assert "desktop_single_instance_test.py" in needles
    total = len(ci_changes._test_names())
    assert 0 < int(result["selected_tests"]) < total // 3


def test_hub_modules_keep_the_narrow_risk_slice():
    """core.py 有 320 个引用：带 Windows 分支也不能整片上 Windows（否则 PR 必超 5 分钟）。"""
    result = ci_changes.classify(["core.py"])
    assert result["risk"] == "false"
    total = len(ci_changes._test_names())
    assert int(result["selected_tests"]) < total // 5


def test_windows_branch_detection_covers_the_static_forms():
    samples = {
        'tests/a_test.py': 'if sys.platform != "win32":\n    pass\n',
        'tests/b_test.py': "import pytest\n\n@pytest.mark.windows\ndef test_x():\n    pass\n",
        'tests/c_test.py': 'import os\n\nif os.name == "nt":\n    pass\n',
        'tests/d_test.py': "def test_windows_only_gate():\n    assert True\n",
        'tests/e_test.py': 'import pytest\n\n@pytest.mark.skipif(sys.platform == "win32", reason="x")\ndef test_y():\n    pass\n',
        'tests/f_test.py': "def test_linux_only():\n    assert True\n",
    }
    for name, text in samples.items():
        matched = ci_changes.WINDOWS_BRANCH.search(text) is not None
        assert matched == (name != "tests/f_test.py"), name


def test_terminology_changes_always_run_the_retrospective_consistency_tests():
    """#1125 改了术语屈折匹配却没跑回溯一致性测试，main 上留下 2 个失败。"""
    result = ci_changes.classify(["folith/terminology.py"])
    assert "retrospective" in result["tests"].split(",")


@pytest.mark.parametrize("source, tests", [
    ("folith/application/batch.py", {"batch_run_test.py"}),
    ("folith/usage_caps.py", {"usage_caps_test.py", "cli_usage_caps_test.py"}),
])
def test_batch_and_usage_cap_changes_run_their_tests_on_windows(source, tests):
    result = ci_changes.classify([source])
    assert result["risk"] == "true"
    assert tests <= set(result["risk_tests"].split(","))
