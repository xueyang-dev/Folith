#!/usr/bin/env python3
"""交单前的机械化自检（G-5）：一条命令，一分钟内告诉你这一单能不能交。

为什么需要它：0.8.5 的提速里最快的一条损耗是「带着已知红灯交单」——#683 带着 ruff
B017 交单，退回去改，一小时后同一条还红。写进收件箱的要求靠人记得，命令靠工具执行。
这个脚本不发明新规则，只把**已经在 CI 里跑的四件事**按顺序跑一遍，最后一次说清：

    1. 写集：相对 base 改了哪些文件，四个巨型文件各自净增/净减多少行（只打印；行数门禁在
       `tests/line_budget_test.py`，涨一行就红）；
    2. `scripts/check_ruff_baseline.py`（冻结基线，新违例即失败）；
    3. 用 `scripts/ci_changes.py` 选出本单相关测试，再用 `scripts/run_regression.py -k`
       跑一遍（一文件一进程，与 PR 上的 Linux 层同一条命令）；
    4. 新增行里有没有本机绝对路径（`/Users/<name>`、`/home/<name>`、`C:\\Users\\<name>`，
       复用 `scripts/release_preflight.py` 的模式表）——这类内容不会让任何测试变红；
    5. **PR 有没有新增图片或一次性探针脚本**（`*.png` / `*.jpg` / `*.gif`、
       `scripts/shot_*` / `scripts/qt_probe_*` / `scripts/evidence_*`）：仓库不是证据库，
       截图贴 PR，本地证据留 `.loop-evidence/`（已忽略）。只查新增，已有文件不追溯。

用法::

    python scripts/pre_pr_check.py                     # 与 origin/main 比
    python scripts/pre_pr_check.py --base origin/main  # 同上，显式
    python scripts/pre_pr_check.py --no-tests          # 只做静态项（几十秒）
    python scripts/pre_pr_check.py --quiet             # 只打印失败项与最后摘要

退出码：0 = 全部 PASS（WARN 不影响）；1 = 至少一项 FAIL。

它**不**替代 CI，也不判断「该不该合」：CI 里仍然跑同样的检查，评审仍然看 diff。
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from release_preflight import HOME_PATH_PATTERNS  # noqa: E402  (同一目录的脚本)

#: 行数棘轮盯着的四个巨型文件：净增行数只打印（硬门禁在 tests/line_budget_test.py）。
BIG_FILES = ("core.py", "folith/qt/views.py", "folith/qt/adapter.py", "folith/qt/window.py")

#: PR 里**不该新增**的东西（H-1）：仓库不是证据库。截图贴到 PR/issue，一次性探针脚本
#: 留在本地（`.loop-evidence/` 已忽略）。只查新增文件，已有文件不追溯。
FORBIDDEN_NEW_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif")
FORBIDDEN_NEW_SCRIPT = re.compile(r"^scripts/(?:shot_|qt_probe_|evidence_)[^/]*\.py$")
#: Shipped UI artwork (e.g. the Editorial Studio room backdrops) is a product
#: resource, not PR evidence.  Screenshots still live outside the repo.
PRODUCT_RESOURCE_PREFIX = "folith/resources/"

#: 单条命令的墙钟上限：自检不该自己变成瓶颈。
TEST_TIMEOUT_SECONDS = 1800


@dataclass
class Step:
    """一个检查项的结果，够拼出能直接贴进发件箱/PR 的一行。"""

    name: str
    ok: bool
    seconds: float
    detail: str = ""

    def line(self) -> str:
        status = "PASS" if self.ok else "FAIL"
        suffix = f" — {self.detail}" if self.detail else ""
        return f"[{status}] {self.name} ({self.seconds:.1f}s){suffix}"


def _git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True,
                          check=False)


def _python(script: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(ROOT / script), *args], cwd=ROOT,
                          capture_output=True, text=True, check=False)


def merge_base(base: str) -> str:
    """分支点；取不到就用 base 本身（浅克隆的 origin/main 有时没有合并基）。"""
    result = _git("merge-base", base, "HEAD")
    return result.stdout.strip() if result.returncode == 0 and result.stdout.strip() else base


def changed_files(base: str) -> list[str]:
    """相对 base 的写集：已提交的 + 工作区/暂存区的 + 新增未跟踪的。"""
    point = merge_base(base)
    names: set[str] = set()
    for args in (("diff", "--name-only", "--diff-filter=ACMR", point),
                 ("ls-files", "--others", "--exclude-standard")):
        result = _git(*args)
        names.update(line.strip() for line in result.stdout.splitlines() if line.strip())
    return sorted(names)


def parse_numstat(text: str) -> list[tuple[int, int, str]]:
    """`git diff --numstat` 的行：二进制文件是 `-\\t-\\tpath`，按 0 计。"""
    rows: list[tuple[int, int, str]] = []
    for line in text.splitlines():
        parts = line.split("\t")
        if len(parts) != 3:
            continue
        added, deleted, path = parts
        rows.append((int(added) if added.isdigit() else 0,
                     int(deleted) if deleted.isdigit() else 0,
                     path))
    return rows


def big_file_deltas(rows: list[tuple[int, int, str]]) -> dict[str, int]:
    """四个巨型文件的净增行数（正数=变长）。只统计写集里出现的。"""
    deltas: dict[str, int] = {}
    for added, deleted, path in rows:
        if path in BIG_FILES:
            deltas[path] = deltas.get(path, 0) + added - deleted
    return deltas


def home_path_hits(text: str) -> list[tuple[int, str, str]]:
    """一段文本里的本机绝对路径：``(行号, 类别, 命中的片段)``。"""
    hits: list[tuple[int, str, str]] = []
    for pattern, label in HOME_PATH_PATTERNS:
        for match in re.finditer(pattern, text):
            line = text[:match.start()].count("\n") + 1
            hits.append((line, label, match.group(0)))
    return sorted(hits)


def added_lines_with_paths(diff_text: str) -> list[str]:
    """从 `git diff` 里只挑新增行来扫路径（历史里的旧路径不该拦住这一单）。"""
    found: list[str] = []
    current = ""
    for line in diff_text.splitlines():
        if line.startswith("+++ b/"):
            current = line[6:]
            continue
        if not line.startswith("+") or line.startswith("+++"):
            continue
        hits = home_path_hits(line[1:])
        if hits:
            found.append(f"{current}: {hits[0][2]}（{hits[0][1]}）")
    return found


def ruff_step() -> Step:
    """冻结基线：新增一条 bug 类违例就失败，并指出文件与那一行。"""
    begin = time.time()
    result = _python("scripts/check_ruff_baseline.py")
    output = (result.stdout + result.stderr).strip().splitlines()
    detail = ""
    for line in output:
        if line.startswith("NEW"):
            detail = line.strip()
            break
    if result.returncode != 0 and not detail:
        detail = output[-1].strip() if output else f"退出码 {result.returncode}"
    return Step("ruff 冻结基线", result.returncode == 0, time.time() - begin, detail)


def tests_step(files: list[str]) -> Step:
    """`ci_changes.py` 选出的相关测试，用 PR 上同一条 `run_regression.py -k` 跑。"""
    begin = time.time()
    if not files:
        return Step("相关测试", True, 0.0, "写集为空，跳过")
    selected = _python("scripts/ci_changes.py", "--files", *files)
    needles = ""
    for line in selected.stdout.splitlines():
        if line.startswith("tests="):
            needles = line.split("=", 1)[1]
            break
    if not needles:
        # 选择器自己坏了要冒烟 ALARM，而不是「没东西要跑」。
        return Step("相关测试", False, time.time() - begin,
                    f"ci_changes.py 没有给出 tests=（退出码 {selected.returncode}）")
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "run_regression.py"), "-k", needles],
        cwd=ROOT, capture_output=True, text=True, check=False,
        timeout=TEST_TIMEOUT_SECONDS)
    output = result.stdout + result.stderr
    counts = re.findall(r"有效失败文件\s*:\s*(\d+)", output)
    detail = f"{len(needles.split(','))} 个 -k 片段"
    if counts:
        detail += f"，失败文件 {counts[-1]}"
    if result.returncode != 0:
        failures = [line for line in output.splitlines() if line.startswith("失败文件：")]
        detail = failures[0] if failures else detail
    return Step("相关测试", result.returncode == 0, time.time() - begin, detail)


def paths_step(files: list[str], base: str) -> Step:
    """新增行里的本机绝对路径。"""
    begin = time.time()
    if not files:
        return Step("本机绝对路径", True, 0.0, "写集为空，跳过")
    point = merge_base(base)
    diff = _git("diff", "--unified=0", point, "--", *files)
    hits = added_lines_with_paths(diff.stdout)
    # 未跟踪的新文件不在 `git diff` 里：整份扫。
    tracked = set(_git("ls-files", "--", *files).stdout.split())
    for path in files:
        if path in tracked:
            continue
        candidate = ROOT / path
        try:
            text = candidate.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for number, _label, snippet in home_path_hits(text):
            hits.append(f"{path}:{number}: {snippet}")
    if not hits:
        return Step("本机绝对路径", True, time.time() - begin)
    return Step("本机绝对路径", False, time.time() - begin,
                "；".join(hits[:3]) + (f"；另有 {len(hits) - 3} 处" if len(hits) > 3 else ""))


def added_files(base: str) -> list[str]:
    """相对 base **新增**的文件（含尚未 git add 的未跟踪文件）。"""
    point = merge_base(base)
    tracked = _git("diff", "--name-only", "--diff-filter=A", point).stdout.split()
    untracked = _git("ls-files", "--others", "--exclude-standard").stdout.split()
    return sorted({path for path in (*tracked, *untracked) if path})


def forbidden_additions(paths: list[str]) -> list[str]:
    """新增图片 / 一次性探针脚本 → 直接贴给人看的问题清单。"""
    problems: list[str] = []
    for path in paths:
        lowered = path.lower()
        if lowered.endswith(FORBIDDEN_NEW_SUFFIXES) and not path.startswith(PRODUCT_RESOURCE_PREFIX):
            problems.append(f"{path}（新增图片：截图贴 PR/issue，不要入库）")
        elif FORBIDDEN_NEW_SCRIPT.match(path):
            problems.append(f"{path}（新增一次性探针脚本：留在本地证据目录）")
    return problems


def assets_step(base: str, files: list[str] | None = None) -> Step:
    """门禁：PR 不该新增图片或一次性探针脚本（H-1 第 4 条）。"""
    begin = time.time()
    candidates = added_files(base) if files is None else files
    problems = forbidden_additions(candidates)
    if not problems:
        return Step("新增图片/探针脚本", True, time.time() - begin)
    detail = "；".join(problems[:3])
    if len(problems) > 3:
        detail += f"；另有 {len(problems) - 3} 个"
    return Step("新增图片/探针脚本", False, time.time() - begin, detail)


def write_set_step(base: str) -> tuple[Step, list[str], list[str]]:
    """第 1 项：写集清单 + 四个巨型文件的净增行数（只打印，不拦）。"""
    begin = time.time()
    files = changed_files(base)
    point = merge_base(base)
    rows = parse_numstat(_git("diff", "--numstat", point, "--", *files).stdout)
    deltas = big_file_deltas(rows)
    details = [f"{path} {delta:+d} 行" for path, delta in deltas.items()]
    if not files:
        return Step("写集", True, time.time() - begin, "相对 base 没有改动"), [], details
    detail = f"{len(files)} 个文件"
    if details:
        detail += f"；巨型文件净增：{'，'.join(details)}"
    return Step("写集", True, time.time() - begin, detail), files, details


def summary_lines(steps: list[Step], files: list[str], base: str, head: str) -> list[str]:
    """可直接贴进发件箱/PR 描述的摘要。"""
    total = sum(step.seconds for step in steps)
    verdict = "PASS" if all(step.ok for step in steps) else "FAIL"
    lines = [f"pre_pr_check {verdict}（{len(steps)} 项，{total:.1f}s）· head {head[:12]} · base {base}",
             f"写集：{len(files)} 个文件"]
    lines += [f"- {step.line()}" for step in steps if step.name != "写集"]
    return lines


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default="origin/main", help="对比的基准 ref（默认 origin/main）")
    parser.add_argument("--no-tests", action="store_true", help="跳过相关测试（只做静态项）")
    parser.add_argument("--quiet", action="store_true", help="只打印失败项与最后摘要")
    args = parser.parse_args(argv)

    steps: list[Step] = []
    write_step, files, deltas = write_set_step(args.base)
    steps.append(write_step)
    if not args.quiet:
        print(f"\n写集（相对 {args.base}）：{len(files)} 个文件")
        for name in files[:40]:
            print(f"  {name}")
        if len(files) > 40:
            print(f"  … 另有 {len(files) - 40} 个")
        for line in deltas:
            print(f"  行数（只打印；硬门禁在 tests/line_budget_test.py）：{line}")

    steps.append(ruff_step())
    steps.append(paths_step(files, args.base))
    steps.append(assets_step(args.base))
    if args.no_tests:
        steps.append(Step("相关测试", True, 0.0, "按 --no-tests 跳过"))
    else:
        steps.append(tests_step(files))

    if not args.quiet:
        print()
        for step in steps:
            if step.name != "写集":
                print(step.line())
    failed = [step for step in steps if not step.ok]
    print()
    head = _git("rev-parse", "HEAD").stdout.strip()
    for line in summary_lines(steps, files, args.base, head):
        print(line)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
