#!/usr/bin/env python3
"""逐文件跑全量回归，并区分两类测试。

为什么不是直接 `pytest tests/`：本项目 Streamlit `AppTest` 会为每个文件构建完整
应用树，多文件串进一个 pytest 进程会撞内存峰值被 SIGTERM 137 杀掉 —— 那样得到的
"失败"是假阳性。逐文件独立进程天然规避，且单文件失败不污染后续结果。

两类测试（本脚本自动识别，不写死文件名）：

    pytest-style : 定义了 `def test_*` / `class Test*` 的文件
                   → <python> -m pytest <file> -q --no-header -p no:cacheprovider
    script-style : 没有 test 函数、但有 `if __name__ == "__main__"` 的文件
                   → <python> <file>
                   目前只有 tests/app_boot_test.py（整应用启动冒烟）。
                   **不要**把它改写成 pytest 风格：它的价值就是"整个应用能否起来"
                   这一个信号，拆成一堆用例反而丢掉它。

用法：

    python scripts/run_regression.py                 # 全量
    python scripts/run_regression.py -k project      # 只跑文件名含 project 的
    python scripts/run_regression.py --tsv out.tsv   # 同时落一份机器可读汇总
    python scripts/run_regression.py --shard 1/2     # 只跑第 1 片（共 2 片；2/2 是另一片）

沙箱 / 受限环境注意：某些沙箱会把 Python 的文件操作代理给宿主（例如 WorkBuddy 的
`sitecustomize` shim）。代理把 `mkdir(exist_ok=True)` 的 `EEXIST` 当成**致命错误**
抛出，而 pytest 的 basetemp 恰好是一个固定名 `$TMPDIR/pytest-of-<user>`：只要它已
存在，后续每个进程都会在 setup 阶段整片报错（退出码 1，没有 "N passed" 汇总行）。
这会让同一批测试"第一次跑全绿、第二次跑 26 个文件报错"，与环境有关而与代码无关。

因此本脚本**为每个测试文件分配一个全新的私有临时目录**，并显式指定 `--basetemp`
（`$TMPDIR` 亦指到该目录，覆盖测试代码里的其它临时文件用法）。这样 basetemp 永远不
是已存在路径，EEXIST 无从发生，也不需要调用方记得设置 `TMPDIR`：

    python scripts/run_regression.py          # 直接跑，无需额外的环境变量

同一个 shim 也会让大量文件 IO 的测试（本项目的 `AppTest`）明显变慢（实测 5–12 倍），
这是环境开销，不是被测代码的回归 —— 判断依据是纯逻辑测试的 pytest 内部耗时不变。

并行（`--jobs N`，仅 Linux）：隔离单位仍然是"一个文件一个进程"，只是同时跑 N 个。
它不放松上面任何一条隔离：每个文件仍有自己的 scratch / basetemp / TMPDIR，另外还会
得到自己的 HOME 与 XDG_* 目录 —— 因为部分 Qt 测试会写真实的
`QSettings("Folith","QtDesktop")`，串行时依赖"写完还原"，并行时必须物理隔离。
Windows（注册表）与 macOS（CFPreferences）上的 QSettings 不能靠环境变量隔离，所以
这两个平台拒绝 `--jobs > 1`，并明确打印出原因，而不是悄悄降级。

`EXCLUSIVE` 里的文件带有墙钟断言或独占资源（单实例 socket、启动超时），在负载下会
产生与代码无关的失败；它们在并行池结束之后逐个单独运行。

分片（`--shard INDEX/TOTAL`，1-based）：在 `-k` / `--only-from` 筛完文件之后、
真正执行之前，把 pooled（非 `EXCLUSIVE`）和 `EXCLUSIVE` **各自**按稳定顺序蛇形分到
`TOTAL` 片。顺序是：显式 `--split` 的文件在前，其次文件字节数降序，再文件名升序。
任意 `TOTAL >= 1` 下，`1..TOTAL` 各片是原文件集的精确划分（并集等于全集、两两不相交，
独占文件同样不遗漏、不重复，且每片独占文件数最多差 1）。某一片刚好没有文件时退出码
为 0。不传 `--shard` 时选择与执行都与不分片完全一致。

退出码：全部通过为 0，否则 1。script-style 以退出码判定，不解析输出。
`--shard` 写法不合法时退出码为 2；某一片刚好没有文件时退出码为 0（不是失败）。
"""
from __future__ import annotations

import argparse
import concurrent.futures
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TESTS = ROOT / "tests"
LOGS = ROOT / ".regression-logs"
PYTEST_STYLE = "pytest"
SCRIPT_STYLE = "script"
# 有墙钟/性能断言或独占资源的文件：并行模式下放到并行池之后串行执行。
#: 单个测试超过这么久，pytest 会把所有线程的栈打印出来（不会杀掉它）。
FAULTHANDLER_SECONDS = 600

EXCLUSIVE = frozenset({
    "app_boot_test.py",
    "desktop_single_instance_test.py",
    "pdf_pipeline_performance_test.py",
    "performance_boundaries_test.py",
    "performance_trace_test.py",
    "red_team_acceptance_test.py",
    "web_ui_hotpath_test.py",
    # Runs a real 45-second S5 measurement and asserts millisecond p95
    # budgets; alongside the parallel pool its p95 degenerates to max for the
    # sparse operations (#899).  Run it on its own, budgets unchanged.
    "runtime_baseline_runner_g3_test.py",
    # Starts a real HTTP server and asserts exact served-request lists and
    # latencies; under the parallel pool a dropped connection turns a timing
    # assertion into a count mismatch (seen once on #411's Linux run).
    "replay_latency_gateway_test.py",
})


#: 并行时给每个进程一个私有 QSettings 目录（G-10）。
#:
#: 产品代码里只有 `folith.qt.preferences.settings()` 构造 QSettings，它认这个环境变量
#: 并改用 `IniFormat` 文件——于是 Windows 的注册表与 macOS 的 CFPreferences 都不再是
#: 跨进程共享状态，Windows 全量才可能像 Linux 一样按文件并行。测试里自己 new 的
#: `QSettings(..., IniFormat)` 早就是 tmp 文件，不受影响。
SETTINGS_DIR_ENV = "FOLITH_QT_SETTINGS_DIR"
#: 并行隔离生效时给测试一个显式信号（目前只有诊断用途）。
ISOLATED_FLAG_ENV = "FOLITH_TEST_QSETTINGS_ISOLATED"

#: 已知 flake 的机械隔离名单（`tests/flaky_watch.txt`，G-8）。
#:
#: 每行 `nodeid | 来源证据 | 负责人 | 加入日期`；`#` 开头与空行忽略。名单上的用例在
#: main 全量里被 `--deselect` 掉（`--deselect-from`），再由一个 `continue-on-error`
#: 的 flaky-watch job 用 `--only-from` 单独跑——照常可见，但不挡门。
FLAKY_WATCH = TESTS / "flaky_watch.txt"


def load_flaky_watch(path: Path) -> dict[str, list[str]]:
    """读名单：文件路径 → 该文件里被隔离的 nodeid 列表。文件不存在或为空时返回 {}。"""
    if not path.is_file():
        return {}
    mapping: dict[str, list[str]] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("|", 1)[0].strip()
        if not line or line.startswith("#"):
            continue
        file_part = line.split("::", 1)[0].strip()
        if not file_part:
            continue
        mapping.setdefault(file_part, []).append(line)
    return mapping


def process_env(scratch: Path, *, isolate_home: bool,
                isolate_settings: bool) -> dict[str, str]:
    """一个测试进程的环境变量。

    `isolate_home`（并行时总是开）把 HOME / XDG 指向该进程的 scratch；Windows 上
    `Path.home()` 看 `USERPROFILE`、Qt/Python 的缓存看 `APPDATA`/`LOCALAPPDATA`，
    所以这几个一起改，只改 HOME 等于没隔离。

    `isolate_settings`（`--isolate-qsettings`）再给一个私有的
    `FOLITH_QT_SETTINGS_DIR`：产品里唯一构造 QSettings 的入口
    `folith.qt.preferences.settings()` 认它并改用 IniFormat 文件——这是 Windows 全量
    能按文件并行的前提（G-10）。
    """
    env = dict(os.environ, TMPDIR=str(scratch))
    if isolate_home:
        home = scratch / "home"
        for sub in ("", ".config", ".local/share", ".cache"):
            (home / sub).mkdir(parents=True, exist_ok=True)
        env.update(HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"),
                   XDG_DATA_HOME=str(home / ".local/share"),
                   XDG_CACHE_HOME=str(home / ".cache"),
                   USERPROFILE=str(home),
                   APPDATA=str(home / "AppData" / "Roaming"),
                   LOCALAPPDATA=str(home / "AppData" / "Local"),
                   TEMP=str(scratch), TMP=str(scratch))
    if isolate_settings:
        settings_dir = scratch / "qsettings"
        settings_dir.mkdir(parents=True, exist_ok=True)
        env[SETTINGS_DIR_ENV] = str(settings_dir)
        env[ISOLATED_FLAG_ENV] = "1"
    return env


def _classify(path: Path) -> str:
    """按文件内容分类，避免把文件名写死。"""
    src = path.read_text(encoding="utf-8", errors="replace")
    if re.search(r"^(def test_|class Test)", src, re.M):
        return PYTEST_STYLE
    if '__name__ == "__main__"' in src:
        return SCRIPT_STYLE
    # 既没有 test 函数也没有 main：仍然是 pytest 风格（交给 pytest 收集，
    # 收集为空会以退出码 5 暴露出来，而不是被静默跳过）。
    return PYTEST_STYLE


def _command(path: Path, kind: str, scratch: Path,
             nodes: list[str] | None = None,
             extra: tuple[str, ...] = ()) -> list[str]:
    """构造单文件命令。scratch 必须是一个**尚不存在**的路径。

    `--basetemp` 指向不存在的路径时 pytest 只做一次 mkdir，不会触发 shim 的
    `EEXIST` 致命错误；同一次运行里每个文件一个独立 scratch，彼此不干扰。
    """
    if kind == SCRIPT_STYLE:
        return [sys.executable, str(path)]
    targets = nodes if nodes else [str(path)]
    return [sys.executable, "-m", "pytest", *targets,
            "-q", "--no-header", "-p", "no:cacheprovider",
            # A test that hangs prints every thread's stack after this long, so a
            # cancelled CI job leaves evidence of where it was stuck.
            "-o", f"faulthandler_timeout={FAULTHANDLER_SECONDS}",
            *extra,
            "--basetemp", str(scratch / "pytest-base")]


def _split_nodes(path: Path, parts: int) -> list[list[str]]:
    """把一个文件的用例按收集顺序切成 parts 段连续的块（每块一个独立进程）。

    连续切分保留文件内的相对顺序；每块仍然是全新进程 + 私有 scratch/HOME，
    隔离只会更细，不会更粗。收集失败时返回空列表，调用方退回整文件运行。
    """
    proc = subprocess.run([sys.executable, "-m", "pytest", str(path), "--collect-only",
                           "-q", "-p", "no:cacheprovider"], cwd=ROOT,
                          capture_output=True, text=True)
    nodes = [line.strip() for line in proc.stdout.splitlines() if "::" in line]
    if proc.returncode != 0 or len(nodes) < parts:
        return []
    size, extra = divmod(len(nodes), parts)
    chunks, start = [], 0
    for i in range(parts):
        end = start + size + (1 if i < extra else 0)
        chunks.append(nodes[start:end])
        start = end
    return chunks


def _result_line(kind: str, code: int, output: str) -> str:
    if kind == SCRIPT_STYLE:
        return f"exit={code}"
    matches = re.findall(r"\d+ (?:passed|failed|error|skipped|xfailed)", output)
    return ", ".join(matches) if matches else f"exit={code}"


def _log_stem(name: str) -> str:
    """`foo_test.py[2/3]` -> `foo_test-2of3`（日志文件名里不能有 `/`）。"""
    base, _, part = name.partition("[")
    stem = Path(base).stem
    return f"{stem}-{part.rstrip(']').replace('/', 'of')}" if part else stem


#: CI 里逐个失败文件展开的**行数上限**。完整输出永远写进 `.regression-logs/<stem>.log`
#: 并作为 artifact 上传；这里只是展开的那一段，避免把整个 job 日志刷爆。
FAILURE_EXCERPT_LINES = 200


def failure_excerpt(output: str, limit: int = FAILURE_EXCERPT_LINES) -> str:
    """挑出失败文件输出里**说到失败原因**的那一段。

    以前只打最后 80 行：对一个 33 个用例的文件，末尾全是状态字典的尾巴，
    断言行被截掉了（#441 就是这么丢的证据）。pytest 把断言放在
    `=== FAILURES ===` 之后，所以从那一行开始截取；找不到就从头截。
    """
    lines = output.splitlines()
    if len(lines) <= limit:
        return output
    start = 0
    for index, line in enumerate(lines):
        if line.startswith("=== FAILURES") or "Traceback (most recent call last)" in line:
            start = max(0, index - 2)
            break
    excerpt = lines[start:start + limit]
    remaining = len(lines) - start - limit
    if remaining > 0:
        excerpt.append(f"... （另有 {remaining} 行，完整输出见 artifact "
                       f".regression-logs/）")
    return "\n".join(excerpt)


class ShardSpecError(ValueError):
    """`--shard` 不是合法的 `INDEX/TOTAL`（1-based，且 `1 <= INDEX <= TOTAL`）。"""


_SHARD_RE = re.compile(r"^(-?\d+)/(-?\d+)$")


def parse_shard(spec: str) -> tuple[int, int]:
    """解析 `INDEX/TOTAL`。合法时返回 1-based `(index, total)`，否则抛 `ShardSpecError`。

    `total >= 1` 且 `1 <= index <= total`。`0/2`、`3/2`、`1/0`、`-1/2`、`bad`
    都是非法的。调用方负责把异常变成非零退出码。
    """
    text = (spec or "").strip()
    match = _SHARD_RE.fullmatch(text)
    if match is None:
        raise ShardSpecError(
            f"--shard 需要 INDEX/TOTAL（1-based，例如 1/2），收到 {spec!r}")
    index, total = int(match.group(1)), int(match.group(2))
    if total < 1 or not 1 <= index <= total:
        raise ShardSpecError(
            f"--shard {spec}: 需要 1 <= INDEX <= TOTAL 且 TOTAL >= 1，"
            f"收到 index={index} total={total}")
    return index, total


def _shard_order(files: list[Path], splits: dict[str, int]) -> list[Path]:
    """稳定权重：显式切分文件最前，其次字节数降序，再文件名升序。"""
    def key(path: Path) -> tuple:
        return (path.name not in splits, -path.stat().st_size, path.name)
    return sorted(files, key=key)


def _snake_buckets(ordered: list[Path], total: int) -> list[list[Path]]:
    """蛇形：`0,1,...,k-1,k-1,...,0`，再重复。每一片的文件数最多差 1。"""
    buckets: list[list[Path]] = [[] for _ in range(total)]
    pattern = list(range(total)) + list(range(total - 1, -1, -1))
    for offset, path in enumerate(ordered):
        buckets[pattern[offset % len(pattern)]].append(path)
    return buckets


def select_shard_files(
    files: list[Path],
    index: int,
    total: int,
    *,
    splits: dict[str, int] | None = None,
    exclusive: frozenset[str] | set[str] | None = None,
) -> list[Path]:
    """返回第 `index` 片（1-based）的文件。pooled 与 exclusive 各自蛇形，再按文件名排序。

    对固定的 `files` / `splits` / `exclusive`，`index in 1..total` 的结果是
    `files` 的精确不相交划分：并集等于原集合，两两交集为空。`exclusive` 默认是
    `EXCLUSIVE`；传入的集合只按文件名匹配。不修改 `files`。
    """
    if total < 1 or not 1 <= index <= total:
        raise ShardSpecError(
            f"分片下标不合法：需要 1 <= index <= total 且 total >= 1，"
            f"收到 index={index} total={total}")
    split_map = dict(splits or {})
    exclusive_names = EXCLUSIVE if exclusive is None else frozenset(exclusive)
    pooled = [path for path in files if path.name not in exclusive_names]
    owned = [path for path in files if path.name in exclusive_names]
    pooled_buckets = _snake_buckets(_shard_order(pooled, split_map), total)
    owned_buckets = _snake_buckets(_shard_order(owned, split_map), total)
    chosen = pooled_buckets[index - 1] + owned_buckets[index - 1]
    chosen.sort(key=lambda path: path.name)
    return chosen


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-k", dest="pattern", default="",
                        help="只跑文件名包含该子串的测试；可用逗号分隔多个子串")
    parser.add_argument("--tsv", dest="tsv", default="",
                        help="把逐文件结果写成 TSV")
    parser.add_argument("--jobs", "-j", type=int, default=1,
                        help="同时运行的测试文件进程数（Linux 直接可用；Windows/macOS 需要"
                             " --isolate-qsettings；默认 1 = 串行）")
    parser.add_argument("--isolate-qsettings", action="store_true",
                        help="并行时给每个测试进程一个私有的 QSettings 目录与 HOME/APPDATA"
                             "（G-10：Windows 全量并行靠它）")
    parser.add_argument("--split", action="append", default=[], metavar="FILE=N",
                        help="把一个特别慢的 pytest 文件按收集顺序切成 N 个独立进程"
                             "（需要 --jobs > 1），可重复")
    parser.add_argument("--deselect-from", default="", metavar="FILE",
                        help="flaky 名单（默认格式见 load_flaky_watch）：把这些 nodeid 从"
                             "对应文件的运行里 deselect 掉")
    parser.add_argument("--only-from", default="", metavar="FILE",
                        help="只跑名单里的这些 nodeid（flaky-watch job 用）")
    parser.add_argument("--file-timeout", type=int, default=0, metavar="SECONDS",
                        help="单个进程的墙钟上限，超时即杀掉并记为失败；0 = 自动"
                             "（并行 1200 秒，串行 3000 秒，都高于最慢的合法单元）")
    parser.add_argument("--shard", default="", metavar="INDEX/TOTAL",
                        help="只跑第 INDEX 片（1-based，共 TOTAL 片），例如 1/2。"
                             "不传时与不分片完全一致；某一片没有文件时以 0 退出")
    args = parser.parse_args()
    shard: tuple[int, int] | None = None
    if args.shard:
        try:
            shard = parse_shard(args.shard)
        except ShardSpecError as exc:
            print(str(exc), file=sys.stderr)
            return 2

    files = sorted(TESTS.glob("*_test.py"))
    if args.pattern:
        needles = [n.strip() for n in args.pattern.split(",") if n.strip()]
        files = [f for f in files if any(n in f.name for n in needles)]
    deselect = load_flaky_watch(Path(args.deselect_from)) if args.deselect_from else {}
    only = load_flaky_watch(Path(args.only_from)) if args.only_from else None
    if only is not None:
        files = [f for f in files if f.relative_to(ROOT).as_posix() in only]
        if not files:
            print(f"--only-from 的名单里没有可跑的测试文件：{args.only_from}", file=sys.stderr)
            return 1
    if not files:
        print("没有匹配的测试文件", file=sys.stderr)
        return 1

    jobs = max(1, args.jobs)
    file_timeout = args.file_timeout or (1200 if jobs > 1 else 3000)
    if jobs > 1 and not sys.platform.startswith("linux") and not args.isolate_qsettings:
        print(f"--jobs {jobs} 在 {sys.platform} 上需要 --isolate-qsettings：注册表 / "
              "CFPreferences 里的 QSettings 默认跨进程共享，并行会让 Qt 测试互相污染。"
              "改用 --jobs 1，或加 --isolate-qsettings。", file=sys.stderr)
        return 2
    isolate_home = jobs > 1
    isolate_settings = jobs > 1 and args.isolate_qsettings
    splits: dict[str, int] = {}
    for item in args.split:
        name, _, count = item.partition("=")
        splits[name] = int(count)
    if splits and jobs == 1:
        print("--split 只在 --jobs > 1 时生效", file=sys.stderr)
        return 2
    if shard is not None:
        shard_index, shard_total = shard
        # 文件级过滤（-k / --only-from）已经做完；--deselect-from 只去掉文件内的
        # nodeid，不改变这一片要跑哪些文件。
        files = select_shard_files(
            files, shard_index, shard_total, splits=splits, exclusive=EXCLUSIVE)
        if not files:
            print(f"分片 {shard_index}/{shard_total}：0 个测试文件，"
                  "本分片无事可跑，正常结束", flush=True)
            summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
            if summary_path:
                with open(summary_path, "a", encoding="utf-8") as fh:
                    fh.write(f"### 回归：shard {shard_index}/{shard_total} "
                             "没有分配到测试文件，正常跳过\n")
            return 0
        print(f"分片 {shard_index}/{shard_total}：本片 {len(files)} 个测试文件",
              flush=True)

    rows: list[tuple[int, str, str, int, str]] = []
    failures: list[str] = []
    started = time.time()
    # 每个文件一个私有 scratch：basetemp 与 TMPDIR 都指向它，保证从不撞已存在路径。
    scratch_root = Path(tempfile.mkdtemp(prefix="folio-regression-")).resolve()

    def run_one(path: Path, nodes: list[str] | None = None,
                label: str = "") -> tuple[int, str, str, int, str, str]:
        kind = _classify(path)
        name = path.name + label
        scratch = scratch_root / (path.stem + label.replace("/", "of"))
        scratch.mkdir(parents=True, exist_ok=True)
        env = process_env(scratch, isolate_home=isolate_home,
                          isolate_settings=isolate_settings)
        rel = path.relative_to(ROOT).as_posix()
        if only is not None:
            nodes = only.get(rel)
        extra = tuple(f"--deselect={node}" for node in deselect.get(rel, ()))
        begin = time.time()
        try:
            proc = subprocess.run(_command(path, kind, scratch, nodes, extra), cwd=ROOT,
                                  capture_output=True, text=True, env=env,
                                  timeout=file_timeout)
        except subprocess.TimeoutExpired as exc:
            # 一个卡死的文件不能拖到整个 CI 任务被取消：记为失败并保留它的输出。
            def _text(value) -> str:
                return value.decode("utf-8", "replace") if isinstance(value, bytes) else (value or "")
            output = (_text(exc.stdout) + _text(exc.stderr)
                      + f"\nTIMEOUT: killed after {file_timeout}s\n")
            return (124, kind, name, int(time.time() - begin),
                    f"TIMEOUT after {file_timeout}s", output)
        elapsed = int(time.time() - begin)
        output = (proc.stdout or "") + (proc.stderr or "")
        return (proc.returncode, kind, name, elapsed,
                _result_line(kind, proc.returncode, output), output)

    def record(result: tuple[int, str, str, int, str, str]) -> None:
        code, kind, name, elapsed, line, output = result
        rows.append((code, kind, name, elapsed, line))
        if code != 0:
            failures.append(name)
            # 完整输出（不是片段）：`.regression-logs/` 是各工作流的 artifact 路径，
            # CI 上能下载到整份，本地也能直接看。
            LOGS.mkdir(parents=True, exist_ok=True)
            (LOGS / f"{_log_stem(name)}.log").write_text(output, encoding="utf-8")
        mark = "ok  " if code == 0 else "FAIL"
        print(f"[{mark}] {kind:<6} {name:<48} {elapsed:>4}s  {line}", flush=True)

    try:
        if jobs == 1:
            for path in files:
                record(run_one(path))
        else:
            pooled = [f for f in files if f.name not in EXCLUSIVE]
            exclusive = [f for f in files if f.name in EXCLUSIVE]
            # 大文件先跑（近似"最长任务优先"），避免慢文件最后才开始拖长总时间。
            # 显式切分的文件是已知最慢的，排最前；其余大文件先跑（近似"最长任务优先"）。
            pooled.sort(key=lambda f: (f.name not in splits, -f.stat().st_size))
            units: list[tuple[Path, list[str] | None, str]] = []
            for f in pooled:
                chunks = _split_nodes(f, splits[f.name]) if splits.get(f.name, 1) > 1 else []
                if chunks:
                    units += [(f, c, f"[{i}/{len(chunks)}]") for i, c in enumerate(chunks, 1)]
                else:
                    if f.name in splits:
                        print(f"{f.name}: 无法切分，整文件运行", flush=True)
                    units.append((f, None, ""))
            print(f"并行 {jobs} 个进程：{len(pooled)} 个文件（{len(units)} 个进程单元）；"
                  f"之后串行 {len(exclusive)} 个独占文件", flush=True)
            with concurrent.futures.ThreadPoolExecutor(max_workers=jobs) as pool:
                for future in concurrent.futures.as_completed(
                        [pool.submit(run_one, *u) for u in units]):
                    record(future.result())
            for path in exclusive:
                record(run_one(path))
    finally:
        shutil.rmtree(scratch_root, ignore_errors=True)
    rows.sort(key=lambda r: r[2])

    total = int(time.time() - started)
    pytest_files = sum(1 for r in rows if r[1] == PYTEST_STYLE)
    script_files = sum(1 for r in rows if r[1] == SCRIPT_STYLE)
    passed_cases = 0
    for row in rows:
        found = re.search(r"(\d+) passed", row[4])
        if found:
            passed_cases += int(found.group(1))

    print("\n" + "=" * 72)
    print(f"测试文件总数        : {len(rows)}")
    print(f"  pytest 风格       : {pytest_files}")
    print(f"  脚本式 smoke      : {script_files}")
    print(f"pytest cases 通过   : {passed_cases}")
    print(f"有效失败文件        : {len(failures)}")
    print(f"总耗时              : {total // 60}m{total % 60}s")
    if shard is not None:
        print(f"分片                : {shard[0]}/{shard[1]}")
    if failures:
        print("失败文件：" + ", ".join(failures))
        print(f"失败日志：" + str(LOGS))

    if failures and os.environ.get("GITHUB_ACTIONS"):
        # 在 CI 日志里直接展开失败文件的末尾输出，不必先下载 artifact。
        for name in sorted(failures):
            log = (LOGS / f"{_log_stem(name)}.log").read_text(encoding="utf-8")
            print(f"::group::FAIL {name}（失败片段；完整输出见 artifact "
                  f".regression-logs/{_log_stem(name)}.log）")
            print(failure_excerpt(log))
            print("::endgroup::")
            print(f"::error title=regression failure::{name}")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        slow = sorted(rows, key=lambda r: r[3], reverse=True)[:10]
        scope = f"jobs={jobs}"
        if shard is not None:
            scope += f"，shard {shard[0]}/{shard[1]}"
        lines = [f"### 回归：{len(rows)} 个文件，{passed_cases} 个用例通过，"
                 f"{len(failures)} 个失败文件，{total // 60}m{total % 60}s（{scope}）", ""]
        if failures:
            lines += ["**失败文件**：" + ", ".join(f"`{n}`" for n in sorted(failures)), ""]
        lines += ["| 最慢文件 | 秒 | 结果 |", "|---|---:|---|"]
        lines += [f"| {r[2]} | {r[3]} | {r[4]} |" for r in slow]
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")

    if args.tsv:
        lines = ["exit_code\tkind\tfile\tseconds\tresult"]
        lines += [f"{c}\t{k}\t{n}\t{s}\t{r}" for c, k, n, s, r in rows]
        Path(args.tsv).write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(f"TSV 写入 {args.tsv}")

    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
