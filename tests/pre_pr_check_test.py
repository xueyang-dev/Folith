"""交单自检脚本（scripts/pre_pr_check.py）的解析与汇总部分。"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

_SPEC = importlib.util.spec_from_file_location(
    "pre_pr_check", REPO / "scripts" / "pre_pr_check.py")
pre_pr_check = importlib.util.module_from_spec(_SPEC)
# dataclass() 会回头查 sys.modules[cls.__module__]，先登记再执行。
sys.modules["pre_pr_check"] = pre_pr_check
_SPEC.loader.exec_module(pre_pr_check)


def test_numstat_counts_binary_rows_as_zero():
    rows = pre_pr_check.parse_numstat(
        "12\t3\tcore.py\n-\t-\tfolith/resources/brand/folith-mark.png\n\n")
    assert rows == [(12, 3, "core.py"), (0, 0, "folith/resources/brand/folith-mark.png")]


def test_big_file_delta_is_reported_but_never_blocks():
    """行数棘轮 0.8.5 起只警告：这里只算净增，交给监工看。"""
    rows = [(15_710, 15_702, "core.py"), (10, 4, "README.md")]
    assert pre_pr_check.big_file_deltas(rows) == {"core.py": 8}


# 本文件要被 pre_pr_check 自己扫一遍（它扫新增行里的本机绝对路径），所以示例路径
# 拆开拼——否则这条自检会被自己的夹具命中。
_AT = "/" + "Users" + "/"
_TMP = "/" + "var" + "/folders" + "/"
_WIN = "C" + ":" + "\\" + "Users" + "\\"


def test_home_paths_are_found_with_line_numbers():
    text = ("ok\nrepo: " + _AT + "alice/Dev/Folith\n"
            "cache: " + _TMP + "ab/cd/\n"
            "win: " + _WIN + "bob\\x\n")
    hits = pre_pr_check.home_path_hits(text)
    labels = {label for _line, label, _snippet in hits}
    assert {"macOS 家目录", "macOS 临时目录", "Windows 家目录"} <= labels
    assert (2, "macOS 家目录", _AT + "alice") in hits


def test_only_added_lines_are_scanned():
    """历史里的旧绝对路径不该拦住这一单；新加的那一行才拦。"""
    diff = "\n".join([
        "--- a/docs/x.md",
        "+++ b/docs/x.md",
        "@@ -1,2 +1,2 @@",
        "-旧路径 " + _AT + "alice/old",
        "+新路径 " + _AT + "bob/new",
        "+无关的一行",
    ])
    hits = pre_pr_check.added_lines_with_paths(diff)
    assert hits == ["docs/x.md: " + _AT + "bob（macOS 家目录）"]


def test_summary_is_paste_ready():
    steps = [
        pre_pr_check.Step("ruff 冻结基线", True, 0.4),
        pre_pr_check.Step("相关测试", False, 12.3, "失败文件：foo_test.py"),
    ]
    lines = pre_pr_check.summary_lines(steps, ["core.py"], "origin/main", "abcdef1234567890")
    assert lines[0].startswith("pre_pr_check FAIL（2 项，12.7s）· head abcdef123456 · base origin/main")
    assert lines[1] == "写集：1 个文件"
    assert "- [PASS] ruff 冻结基线 (0.4s)" in lines
    assert "- [FAIL] 相关测试 (12.3s) — 失败文件：foo_test.py" in lines


def test_a_failing_step_makes_the_command_exit_non_zero(monkeypatch, capsys, tmp_path):
    """B017 那种「带红灯交单」必须在这里就非零退出。"""
    monkeypatch.setattr(pre_pr_check, "ROOT", tmp_path)
    monkeypatch.setattr(pre_pr_check, "changed_files", lambda base: ["core.py"])
    monkeypatch.setattr(pre_pr_check, "write_set_step",
                        lambda base: (pre_pr_check.Step("写集", True, 0.1, "1 个文件"),
                                      ["core.py"], []))
    monkeypatch.setattr(pre_pr_check, "ruff_step",
                        lambda: pre_pr_check.Step("ruff 冻结基线", False, 0.2, "NEW B017 x.py"))
    monkeypatch.setattr(pre_pr_check, "paths_step", lambda files, base: pre_pr_check.Step(
        "本机绝对路径", True, 0.0))
    monkeypatch.setattr(pre_pr_check, "tests_step",
                        lambda files: pre_pr_check.Step("相关测试", True, 1.0))
    monkeypatch.setattr(pre_pr_check, "_git",
                        lambda *args: type("R", (), {"stdout": "deadbeefcafe\n", "returncode": 0})())

    assert pre_pr_check.main(["--base", "origin/main"]) == 1
    out = capsys.readouterr().out
    assert "pre_pr_check FAIL" in out
    assert "NEW B017" in out


def test_everything_green_exits_zero(monkeypatch, tmp_path):
    monkeypatch.setattr(pre_pr_check, "ROOT", tmp_path)
    monkeypatch.setattr(pre_pr_check, "write_set_step",
                        lambda base: (pre_pr_check.Step("写集", True, 0.1), [], []))
    monkeypatch.setattr(pre_pr_check, "ruff_step",
                        lambda: pre_pr_check.Step("ruff 冻结基线", True, 0.2))
    monkeypatch.setattr(pre_pr_check, "paths_step", lambda files, base: pre_pr_check.Step(
        "本机绝对路径", True, 0.0))
    monkeypatch.setattr(pre_pr_check, "tests_step", lambda files: pre_pr_check.Step(
        "相关测试", True, 0.0, "写集为空，跳过"))
    monkeypatch.setattr(pre_pr_check, "_git",
                        lambda *args: type("R", (), {"stdout": "deadbeefcafe\n", "returncode": 0})())
    assert pre_pr_check.main(["--base", "origin/main", "--quiet"]) == 0


def test_paths_step_scans_untracked_new_files(tmp_path, monkeypatch):
    """新文件不在 `git diff` 里：整份扫，否则带着 /Users/… 交单都发现不了。"""
    monkeypatch.setattr(pre_pr_check, "ROOT", tmp_path)
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "new.md").write_text("path: " + _AT + "alice/x\n", encoding="utf-8")
    monkeypatch.setattr(pre_pr_check, "_git", lambda *args: type(
        "R", (), {"stdout": "", "returncode": 0})())
    step = pre_pr_check.paths_step(["docs/new.md"], "origin/main")
    assert step.ok is False
    assert "docs/new.md:1" in step.detail


# --- H-1：PR 不该新增图片 / 一次性探针脚本 -------------------------------------

def test_added_images_and_probe_scripts_are_rejected():
    problems = pre_pr_check.forbidden_additions([
        "docs/evidence/shot-1.png",
        "docs/flow.jpg",
        "docs/anim.jpeg",
        "docs/clip.gif",
        "scripts/shot_tables.py",
        "scripts/qt_probe_relay.py",
        "scripts/evidence_round2.py",
    ])
    assert len(problems) == 7
    assert any("shot-1.png" in problem and "新增图片" in problem for problem in problems)
    assert any("shot_tables.py" in problem and "探针脚本" in problem for problem in problems)


def test_existing_style_assets_are_not_flagged():
    """只查新增：品牌 SVG、已有构建脚本、产品资源与普通测试都不拦。"""
    assert pre_pr_check.forbidden_additions([
        "folith/resources/brand/folith-mark.svg",
        "folith/resources/studio/room_light.jpg",
        "folith/resources/studio/translate_sheet.png",
        "scripts/build_qt_dmg.sh",
        "tests/some_test.py",
        "docs/evidence/0.8.5-note.md",
    ]) == []


def test_the_assets_step_reports_the_offending_paths(monkeypatch):
    monkeypatch.setattr(pre_pr_check, "added_files",
                        lambda base: ["docs/shot-2.png", "scripts/evidence_x.py"])
    step = pre_pr_check.assets_step("origin/main")
    assert step.ok is False
    assert "shot-2.png" in step.detail and "evidence_x.py" in step.detail


def test_the_assets_step_passes_with_no_added_assets(monkeypatch):
    monkeypatch.setattr(pre_pr_check, "added_files", lambda base: ["core.py"])
    assert pre_pr_check.assets_step("origin/main").ok is True
