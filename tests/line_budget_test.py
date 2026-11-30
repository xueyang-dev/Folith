"""四个巨型文件的行数棘轮（#458）—— 0.8.5 起只警告，不再阻断合入。

为什么需要它：0.8.2 的六天里，`core.py` / `views.py` / `adapter.py` / `window.py`
净增约 1,800 行（`core.py` 14,665 → 15,702）。2026-11-11 撤回独立重构版本之后，
没人再拦这件事，而文件越大越没人敢拆——增长是单向的。上限取 **0.8.2 发布提交
`e0e0a887`** 的实数，写死在下面，不在运行时算基线（否则它永远等于当前值，等于
没设上限）。

0.8.5 的提速（2026-11-30「精简方案」第 6 条，见 worker 收件箱与计划文档）把
「超预算就红」改成「超预算就报」：

- CI（`GITHUB_ACTIONS`）里额外发一条 GitHub Actions 注解
  ``::warning file=…,line=1::…``（由 `tests/conftest.py` 在 pytest 收尾时打印，
  再由 `scripts/run_regression.py` 转发；通过的文件不会展开标准输出），在 PR
  的 Files changed / job 日志里能直接看到；
- 本地 pytest 里用 `warnings.warn`，出现在 `-q` 的 warnings summary 里；
- 两种情况下都**不让测试失败**：行数不再阻断合入，监工复核 diff 时人工看是否把
  新逻辑塞进 `core.py`（PR 描述里写明，`CONTRIBUTING.md` 已同步）。

仍然会红的两件事（与「长高」无关，是棘轮本身不能失效）：

- 被检查的文件**改名/删除**却没同步 `LINE_BUDGETS`：否则棘轮会静默消失；
- 文件名单变化（`test_the_budget_covers_exactly_the_four_agreed_files`）。

`budget_violations()` 保留原样（消息拼装与单测仍用它）；增长判定改由
`over_budget()` + `over_budget_message()` 提供，增长报告由 `report_over_budget()`
发出。它不是代码风格检查：只数行，不看内容。真要拆文件时，把上限往下调即可
（棘轮只保证不长，不自动收紧）。

运行：`python -m pytest tests/line_budget_test.py -q`
"""
from __future__ import annotations

import warnings
from pathlib import Path
from typing import Mapping

import pytest

ROOT = Path(__file__).resolve().parent.parent

#: 上限 = 0.8.2 发布提交 ``e0e0a887`` 的行数（``wc -l``）。
#:
#: 抬这些数字只有一条合规路径：在 PR 描述里写明理由，并且新逻辑确实没法放进新模块。
#: 「这个 PR 需要多写几十行」不是理由——放到新模块再 import 进来。
#:
#: 2026-11-22 A-59 纯搬移后下调，保留 150 行余量。
LINE_BUDGETS = {
    "core.py": 15_702,
    "folith/qt/views.py": 7_587,
    "folith/qt/adapter.py": 6_705,
    "folith/qt/window.py": 4_850,
}

#: 提示里统一指向的落点，避免每个 PR 各写一套说法。
GUIDANCE = (
    "新逻辑放新模块：把新增的函数/类放到 folith/ 下职责对应的新文件，再从这四个文件 import 过来；"
    "确实无法拆分时才抬 tests/line_budget_test.py 里的 LINE_BUDGETS，并在 PR 描述里写明理由。"
)


class LineBudgetWarning(UserWarning):
    """超预算现在是警告而不是失败。

    单独一个类，便于单测精确捕获；同时带上文件名 / 当前行数 / 上限，
    让 `tests/conftest.py` 能在 CI 收尾时拼出带 ``file=`` 的注解
    （``github_annotation``）——pytest 不会为通过的文件展开标准输出。
    """

    def __init__(self, name: str, actual: int, budget: int) -> None:
        super().__init__(over_budget_message(name, actual, budget))
        self.budget_file = name
        self.actual = actual
        self.budget = budget

    @property
    def github_annotation(self) -> str:
        return (f"::warning file={self.budget_file},line=1,title=line budget::"
                f"{over_budget_message(self.budget_file, self.actual, self.budget)}")


def count_lines(path: Path) -> int:
    """物理行数，与 ``wc -l`` 一致（末行有换行时相同；没有时也算一行）。"""
    text = path.read_text(encoding="utf-8")
    if not text:
        return 0
    return text.count("\n") + (0 if text.endswith("\n") else 1)


def missing_budget_files(counts: Mapping[str, int]) -> list[str]:
    """预算里有、实际没数到的文件（改名或删除）。这不是「长高」，仍然算失败。"""
    return [name for name in LINE_BUDGETS if name not in counts]


def over_budget(counts: Mapping[str, int]) -> list[tuple[str, int, int]]:
    """按 ``LINE_BUDGETS`` 的顺序列出超预算的 ``(文件, 当前行数, 上限)``。"""
    found: list[tuple[str, int, int]] = []
    for name, budget in LINE_BUDGETS.items():
        actual = counts.get(name)
        if actual is not None and actual > budget:
            found.append((name, actual, budget))
    return found


def over_budget_message(name: str, actual: int, budget: int) -> str:
    return (f"{name} 现在 {actual:,} 行，上限 {budget:,} 行（超出 {actual - budget:,} 行）。"
            f"行数不再阻断合入（0.8.5 提速），但监工会复核 diff：不要为此把新逻辑塞进这个大文件。"
            f"{GUIDANCE}")


def missing_file_message(name: str) -> str:
    return (
        f"{name} 不在被检查的文件里（被改名或删除？）。"
        f"如果是搬迁，请同步更新 tests/line_budget_test.py 的 LINE_BUDGETS；{GUIDANCE}")


def budget_violations(counts: dict[str, int]) -> list[str]:
    """把「超预算」与「文件不见了」变成可以直接贴进 PR 的信息。

    保留这个入口是为了消息只有一处：``over_budget()`` / ``missing_budget_files()``
    给它提供数据，单测仍然按「一条问题一行字」来断言。
    """
    problems = [over_budget_message(*item) for item in over_budget(counts)]
    problems += [missing_file_message(name) for name in missing_budget_files(counts)]
    return problems


def report_over_budget(counts: Mapping[str, int]) -> list[str]:
    """报告超预算：本地 ``warnings.warn``，CI 再加一行 ``::warning`` 注解。

    返回发出的消息，方便单测断言；没有超预算时返回空列表且不产生任何输出。
    """
    messages: list[str] = []
    for name, actual, budget in over_budget(counts):
        warning = LineBudgetWarning(name, actual, budget)
        messages.append(str(warning))
        warnings.warn(warning, stacklevel=2)
    return messages


def test_the_four_files_stay_within_their_release_line_budget():
    counts = {name: count_lines(ROOT / name) for name in LINE_BUDGETS if (ROOT / name).is_file()}
    missing = missing_budget_files(counts)
    assert not missing, "\n".join(missing_file_message(name) for name in missing)
    # 超预算只警告，不再断言（0.8.5「精简方案」第 6 条）。
    report_over_budget(counts)


def test_the_budget_covers_exactly_the_four_agreed_files():
    """棘轮只管这四个文件；名单变了要一起改预算，不能悄悄多管或少管。"""
    assert set(LINE_BUDGETS) == {
        "core.py",
        "folith/qt/views.py",
        "folith/qt/adapter.py",
        "folith/qt/window.py",
    }
    # 可选模式、近期没动过：按 #458 明确排除。
    assert "folith/academic_writer.py" not in LINE_BUDGETS


def test_a_file_over_budget_names_the_file_and_says_where_new_logic_goes():
    problems = budget_violations({"core.py": LINE_BUDGETS["core.py"] + 19,
                                  **{n: 1 for n in LINE_BUDGETS if n != "core.py"}})
    assert len(problems) == 1
    message = problems[0]
    assert "core.py" in message
    assert "15,721" in message and "15,702" in message
    assert "超出 19 行" in message
    assert "新逻辑放新模块" in message


def test_a_file_exactly_at_the_budget_passes():
    assert budget_violations({n: b for n, b in LINE_BUDGETS.items()}) == []


def test_a_missing_file_is_reported_as_a_rename_not_as_a_pass():
    """删掉/改名不能让棘轮静默失效。"""
    counts = {n: b for n, b in LINE_BUDGETS.items() if n != "folith/qt/window.py"}
    problems = budget_violations(counts)
    assert len(problems) == 1
    assert "folith/qt/window.py" in problems[0]
    assert "改名或删除" in problems[0]


def test_over_budget_warns_but_does_not_fail_locally():
    """本地 pytest：只有 warning，没有断言失败。"""
    counts = {"core.py": LINE_BUDGETS["core.py"] + 7,
              **{n: 1 for n in LINE_BUDGETS if n != "core.py"}}
    with pytest.warns(LineBudgetWarning) as caught:
        messages = report_over_budget(counts)
    assert len(messages) == 1
    assert "core.py" in messages[0]
    assert f"{LINE_BUDGETS['core.py'] + 7:,}" in messages[0]
    assert caught[0].category is LineBudgetWarning


def test_the_warning_carries_a_github_actions_annotation_with_numbers():
    """CI 注解里文件、当前行数、预算齐全（conftest 收尾时打印它）。"""
    budget = LINE_BUDGETS["folith/qt/views.py"]
    warning = LineBudgetWarning("folith/qt/views.py", budget + 3, budget)
    annotation = warning.github_annotation
    assert annotation.startswith("::warning file=folith/qt/views.py,line=1,")
    assert f"{budget + 3:,}" in annotation and f"{budget:,}" in annotation
    assert annotation.count("::warning") == 1
    assert annotation.endswith(str(warning))


def test_within_budget_emits_nothing():
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        assert report_over_budget({n: b for n, b in LINE_BUDGETS.items()}) == []
    assert not [w for w in caught if issubclass(w.category, LineBudgetWarning)]


def test_a_renamed_file_still_fails_even_though_growth_only_warns():
    """收窄的只是「长高」：棘轮本身消失仍然要红，否则等于删掉了检查。"""
    counts = {n: 1 for n in LINE_BUDGETS if n != "core.py"}
    assert missing_budget_files(counts) == ["core.py"]
    assert budget_violations(counts) == [missing_file_message("core.py")]


def test_line_count_matches_wc_style_for_both_trailing_newline_cases(tmp_path: Path):
    with_newline = tmp_path / "a.py"
    with_newline.write_text("one\ntwo\n", encoding="utf-8")
    without_newline = tmp_path / "b.py"
    without_newline.write_text("one\ntwo", encoding="utf-8")
    empty = tmp_path / "c.py"
    empty.write_text("", encoding="utf-8")
    assert count_lines(with_newline) == 2
    assert count_lines(without_newline) == 2
    assert count_lines(empty) == 0
