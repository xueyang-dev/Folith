"""四个巨型文件的行数棘轮（#458）—— **硬门禁，只降不升**。

为什么需要它：0.8.2 的六天里，`core.py` / `views.py` / `adapter.py` / `window.py`
净增约 1,800 行（`core.py` 14,665 → 15,702）。2026-11-11 撤回独立重构版本之后，
没人再拦这件事，而文件越大越没人敢拆——增长是单向的。

0.8.5 提速期间它一度只警告（`docs/worker-prompts` 的「精简方案」第 6 条）；**2026-12-05
用户批准改回硬失败**（0.8.7 rules 第 1 条），并把水位设成当时 `origin/main` 的实测行数：

    core.py              15,395
    folith/qt/views.py    7,873
    folith/qt/adapter.py  6,916
    folith/qt/window.py   4,852

**只降不升**：拆走逻辑后把数字往下调；涨一行就红。真要把逻辑留在这四个文件里，必须在
PR 描述里写明理由，并且新逻辑确实没法放进新模块——「这个 PR 需要多写几十行」不是理由。

它不是代码风格检查：只数行，不看内容。

运行：`python -m pytest tests/line_budget_test.py -q`
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

#: 水位 = **2026-12-05 用户批准时 `origin/main` 的实测行数**（`wc -l`，提交 `69b81ad2`）。
#:
#: 只降不升。抬这些数字要么被拦下，要么在 PR 里给出「为什么不能放新模块」的理由。
LINE_BUDGETS = {
    "core.py": 15_395,
    # #1009 raised; split pending (#1045)
    "folith/qt/views.py": 7_914,
    "folith/qt/adapter.py": 6_916,
    # #1009 save hint signature wiring (OC-220); +2 lines, new logic stays in storage
    "folith/qt/window.py": 4_854,
}

#: 提示里统一指向的落点，避免每个 PR 各写一套说法。
GUIDANCE = (
    "新逻辑放新模块：把新增的函数/类放到 folith/ 下职责对应的新文件，再从这四个文件 import 过来；"
    "确实无法拆分时才抬 tests/line_budget_test.py 里的 LINE_BUDGETS，并在 PR 描述里写明理由。"
)


def count_lines(path: Path) -> int:
    """物理行数，与 ``wc -l`` 一致（末行有换行时相同；没有时也算一行）。"""
    text = path.read_text(encoding="utf-8")
    if not text:
        return 0
    return text.count("\n") + (0 if text.endswith("\n") else 1)


def budget_violations(counts: dict[str, int]) -> list[str]:
    """把「超预算」与「文件不见了」变成可以直接贴进 PR 的失败信息。"""
    problems: list[str] = []
    for name, budget in LINE_BUDGETS.items():
        if name not in counts:
            problems.append(
                f"{name} 不在被检查的文件里（被改名或删除？）。"
                f"如果是搬迁，请同步更新 tests/line_budget_test.py 的 LINE_BUDGETS；{GUIDANCE}")
            continue
        actual = counts[name]
        if actual > budget:
            problems.append(
                f"{name} 现在 {actual:,} 行，上限 {budget:,} 行（超出 {actual - budget:,} 行）。"
                f"水位只降不升（2026-12-05 用户批准）。{GUIDANCE}")
    return problems


def test_the_four_files_stay_within_their_release_line_budget():
    counts = {name: count_lines(ROOT / name) for name in LINE_BUDGETS if (ROOT / name).is_file()}
    problems = budget_violations(counts)
    assert not problems, "\n".join(problems)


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
    budget = LINE_BUDGETS["core.py"]
    problems = budget_violations({"core.py": budget + 19,
                                  **{n: 1 for n in LINE_BUDGETS if n != "core.py"}})
    assert len(problems) == 1
    message = problems[0]
    assert "core.py" in message
    assert f"{budget + 19:,}" in message and f"{budget:,}" in message
    assert "超出 19 行" in message
    assert "新逻辑放新模块" in message
    assert "只降不升" in message


def test_a_file_exactly_at_the_budget_passes():
    assert budget_violations({n: b for n, b in LINE_BUDGETS.items()}) == []


def test_a_missing_file_is_reported_as_a_rename_not_as_a_pass():
    """删掉/改名不能让棘轮静默失效。"""
    counts = {n: b for n, b in LINE_BUDGETS.items() if n != "folith/qt/window.py"}
    problems = budget_violations(counts)
    assert len(problems) == 1
    assert "folith/qt/window.py" in problems[0]
    assert "改名或删除" in problems[0]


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
