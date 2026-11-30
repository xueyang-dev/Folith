"""Change classification for the tiered CI (scripts/ci_changes.py)."""
from __future__ import annotations

import importlib.util
from pathlib import Path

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
