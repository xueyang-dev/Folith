"""H-7：`run_regression.py --shard INDEX/TOTAL` 是精确划分，不是抽样。

Linux 全量回归把同一套测试文件切成两片并行跑。这里钉住三件事：解析拒绝非法
下标；任意片数下 pooled 与 `EXCLUSIVE` 都是不相交的全集划分；workflow 仍保留
Python 3.10/3.11/3.12，并且把分片写进命令和 artifact 名字。
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import run_regression  # noqa: E402  (scripts/ 不在默认导入路径上)

WORKFLOW = ROOT / ".github" / "workflows" / "full-regression.yml"
# 与 full-regression.yml 的 linux 作业同一组 --split，平衡数字才是 CI 会跑的那一版。
CI_SPLITS = {
    "qt_client_window_test.py": 4,
    "qt_theme_follow_system_test.py": 3,
}


def _suite_files() -> list[Path]:
    files = sorted((ROOT / "tests").glob("*_test.py"))
    assert files, "tests/ 里应该有 *_test.py"
    return files


def _shards(files: list[Path], total: int, splits: dict[str, int] | None) -> list[list[Path]]:
    return [
        run_regression.select_shard_files(
            files, index, total, splits=splits, exclusive=run_regression.EXCLUSIVE)
        for index in range(1, total + 1)
    ]


@pytest.mark.parametrize("spec, expected", [
    ("1/2", (1, 2)),
    ("2/2", (2, 2)),
    ("1/1", (1, 1)),
])
def test_parse_shard_accepts_a_one_based_index(spec: str, expected: tuple[int, int]):
    assert run_regression.parse_shard(spec) == expected


@pytest.mark.parametrize("spec", ["0/2", "3/2", "1/0", "-1/2", "bad"])
def test_parse_shard_rejects_an_illegal_spec(spec: str):
    with pytest.raises(run_regression.ShardSpecError):
        run_regression.parse_shard(spec)


def test_shards_are_an_exact_partition_of_the_real_suite():
    """total = 1..4：并集是全集，两两不相交；EXCLUSIVE 自己也是，且每片最多差 1 个。"""
    files = _suite_files()
    exclusive = [path for path in files if path.name in run_regression.EXCLUSIVE]
    assert exclusive, "EXCLUSIVE 里至少有一个当前还在 tests/ 的文件"
    for splits in (None, CI_SPLITS):
        for total in (1, 2, 3, 4):
            parts = _shards(files, total, splits)
            names = [path.name for part in parts for path in part]
            assert sorted(names) == sorted(path.name for path in files)
            assert len(names) == len(set(names))
            for left in range(total):
                for right in range(left + 1, total):
                    assert set(parts[left]).isdisjoint(parts[right])
            exclusive_parts = [
                [path for path in part if path.name in run_regression.EXCLUSIVE]
                for part in parts
            ]
            exclusive_names = [path.name for part in exclusive_parts for path in part]
            assert sorted(exclusive_names) == sorted(path.name for path in exclusive)
            counts = [len(part) for part in exclusive_parts]
            assert max(counts) - min(counts) <= 1


def test_shard_assignment_is_deterministic():
    files = _suite_files()
    first = run_regression.select_shard_files(
        files, 1, 2, splits=CI_SPLITS, exclusive=run_regression.EXCLUSIVE)
    second = run_regression.select_shard_files(
        files, 1, 2, splits=CI_SPLITS, exclusive=run_regression.EXCLUSIVE)
    reversed_input = run_regression.select_shard_files(
        list(reversed(files)), 1, 2, splits=CI_SPLITS, exclusive=run_regression.EXCLUSIVE)
    assert [path.as_posix() for path in first] == [path.as_posix() for path in second]
    assert [path.as_posix() for path in first] == [path.as_posix() for path in reversed_input]


def test_two_shards_balance_file_counts_and_bytes():
    files = _suite_files()
    parts = _shards(files, 2, CI_SPLITS)
    counts = [len(part) for part in parts]
    sizes = [sum(path.stat().st_size for path in part) for part in parts]
    assert min(counts) > 0 and min(sizes) > 0
    assert max(counts) / min(counts) <= 1.25
    assert max(sizes) / min(sizes) <= 1.25


def test_cli_rejects_shard_zero_of_two():
    proc = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "run_regression.py"), "--shard", "0/2"],
        cwd=ROOT, capture_output=True, text=True, check=False)
    assert proc.returncode != 0
    assert "0/2" in proc.stderr


def test_an_empty_shard_exits_zero_without_running(tmp_path: Path, monkeypatch):
    tests_dir = tmp_path / "tests"
    tests_dir.mkdir()
    (tests_dir / "only_one_test.py").write_text(
        "def test_ok():\n    assert True\n", encoding="utf-8")
    summary = tmp_path / "summary.md"
    monkeypatch.setattr(run_regression, "TESTS", tests_dir)
    monkeypatch.setattr(run_regression, "ROOT", tmp_path)
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setattr(sys, "argv", ["run_regression.py", "--shard", "2/2", "-k", "only_one"])
    assert run_regression.main() == 0
    text = summary.read_text(encoding="utf-8")
    assert "shard 2/2" in text


def test_an_empty_shard_prints_the_shard_and_does_not_fail(tmp_path: Path, monkeypatch, capsys):
    tests_dir = tmp_path / "tests"
    tests_dir.mkdir()
    (tests_dir / "only_one_test.py").write_text(
        "def test_ok():\n    assert True\n", encoding="utf-8")
    monkeypatch.setattr(run_regression, "TESTS", tests_dir)
    monkeypatch.setattr(run_regression, "ROOT", tmp_path)
    monkeypatch.setattr(sys, "argv", ["run_regression.py", "--shard", "2/2", "-k", "only_one"])
    assert run_regression.main() == 0
    out = capsys.readouterr().out
    assert "分片 2/2" in out
    assert "0 个测试文件" in out
    assert "正常结束" in out
    assert "[ok" not in out


def test_linux_full_regression_keeps_three_pythons_and_two_shards():
    text = WORKFLOW.read_text(encoding="utf-8")
    linux = text.split("\n  linux:", 1)[1].split("\n  windows:", 1)[0]
    assert 'python-version: ["3.10", "3.11", "3.12"]' in linux
    assert "shard: [1, 2]" in linux
    assert "pytest (Python ${{ matrix.python-version }}, shard ${{ matrix.shard }}/2)" in linux
    assert "--shard ${{ matrix.shard }}/2" in linux
    assert "-j 4" in linux
    assert "--deselect-from tests/flaky_watch.txt" in linux
    assert "--split qt_client_window_test.py=4" in linux
    assert "--split qt_theme_follow_system_test.py=3" in linux
    assert "--tsv release-regression.tsv" in linux
    assert "regression-python-${{ matrix.python-version }}-shard-${{ matrix.shard }}" in linux
    assert "matrix.python-version == '3.11' && matrix.shard == 1" in linux
    assert "timeout-minutes: 90" in linux
    assert text.count("--shard ${{ matrix.shard }}/2") == 1
    gate = text.split("\n  gate:", 1)[1]
    assert "needs: [linux, windows, shared-qt-macos, package]" in gate
