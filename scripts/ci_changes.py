#!/usr/bin/env python3
"""Classify a pull request's changed files for the tiered CI (PR Fast Checks).

Writes ``key=value`` lines to ``$GITHUB_OUTPUT`` (or stdout) and a short
explanation to ``$GITHUB_STEP_SUMMARY``:

    code       true when anything other than documentation changed; the full
               Linux regression, the shared Qt platform checks and the package
               smoke then run.
    risk       true when persistence, task recovery, state migration, locking or
               concurrency code changed; the Windows risk regression then runs.
    risk_tests the risk tests this change touches (the intersection with the risk
               suite; the full 17-minute risk regression lives in main's Windows
               full run). A changed test/module that carries Windows-only branches
               joins the slice even if its name is not on the risk list (G-9).
               Falls back to a fixed ~3-minute smoke set.
    qt_ui      true when the change can affect the Qt interface or its packaging:
               only then do the two shared Qt platform jobs run.
    packaging  true when the desktop bundle, DMG or Windows installer inputs
               changed; Release Validation then runs on the pull request too.
    docs_tests the ``-k`` needles for a documentation-only PR: every test file
               that reads ``docs/`` or a README (and the always-on brand/smoke
               invariants, see DOC_ALWAYS_TESTS) — main no longer runs the full
               regression for a docs-only merge.
    tests      the ``run_regression.py -k`` needles for a code PR: the tests that
               actually reference the changed modules, plus the always-on smoke
               and invariant tests. A hub module (``core.py`` is imported by 300+
               tests) falls back to its area set instead of the full suite — the
               complete regression lives on main and in the nightly run.

The classifier only ever widens what runs: an unknown path counts as code, and a
change to the CI itself (workflows, this script, the regression runner) counts as
both code and risk so the new pipeline exercises every branch it defines.

Usage: ``python scripts/ci_changes.py <base-sha> <head-sha>``
       ``python scripts/ci_changes.py --files a.py docs/b.md``  (local check)
"""
from __future__ import annotations

import ast
import functools
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

DOC_PATTERNS = (
    re.compile(r"^docs/"),
    re.compile(r"^promo/"),
    re.compile(r"^[^/]+\.md$"),
    re.compile(r"^LICENSE"),
    re.compile(r"^\.gitignore$"),
)

CI_PATTERNS = (
    re.compile(r"^\.github/"),
    re.compile(r"^scripts/run_regression\.py$"),
    re.compile(r"^scripts/ci_changes\.py$"),
)

PACKAGING_PATH = re.compile(
    r"^(packaging/|requirements[^/]*\.txt$|pyproject\.toml$|folith/resources/brand/|"
    r"scripts/(build_qt_|build_app_icon|check_release_archives|check_windows_|"
    r"qt_(desktop|dmg)_probe|qt_ocr_baseline_runner|qt_release_checks|"
    r"qt_acceptance_kit|release_preflight|stage_tesseract_payload|"
    r"write_desktop_build_info|write_release_checksums|create_update_manifest|fetch_sparkle|embed_macos_updater|prepare_macos_update)|"
    r"folith/(desktop/(updates\.py|install-update\.ps1)|qt/(updater|sparkle)\.py))"
)

#: 改动这些 = 可能影响用户在 Windows/macOS 上看到的 Qt 界面或它的安装形态，两个
#: 平台的共享 Qt 检查才跑。其它改动（引擎、存储、状态机）由 PR 的 Linux 层覆盖。
QT_UI_PATH = re.compile(
    r"^(folith/qt/|qt_client\.py|packaging/|tests/qt_|"
    r"scripts/(build_qt_|build_app_icon|qt_|render_brand_assets|check_qt_)|"
    r"folith/resources/(brand|locales)/|folith/desktop/updates\.py)")

#: 改动这些等于改「Qt 作业本身怎么跑/怎么装」：共享 Qt 检查仍然要跑，否则改了
#: conftest 或依赖表、Qt 作业红在 main 上才被发现。
QT_HARNESS_PATH = re.compile(
    r"^(\.github/|pyproject\.toml|requirements[^/]*\.txt$|"
    r"scripts/(run_regression|ci_changes)\.py$|"
    r"tests/(conftest|optional_deps)\.py$)")

# Source paths whose changes can corrupt or lose user data, or break resuming a
# task: state files and journals, storage and locks, migrations, recovery and
# resume, schedulers and workers, atomic writes.
RISK_PATH = re.compile(
    r"(state|journal|persist|storage|store_lock|job_lock|migrat|recover|resume|"
    r"checkpoint|snapshot|atomic|concurren|schedul|worker|runtime|lock|"
    r"knowledge_cache|ocr_cache|desktop/|qt/app\.py|application/batch\.py|usage_caps\.py)",
    re.I,
)
RISK_TESTS = (
    "state_", "journal", "persistence", "storage", "migration", "recovery",
    "resume", "runtime_", "lock", "atomic", "concurrency", "scheduler",
    "worker", "checkpoint", "snapshot", "task_overview_state", "knowledge_async",
    # Lifecycle / threading regressions: destroying a busy TaskRunner and
    # re-entering the import wizard are the two ways a background job can be
    # left running behind the UI. Both must be exercised on Windows too.
    "task_runner", "exit_fallback", "import_reentrancy",
    # E-2c/E-2d: process spawning has Windows-only failure modes (see the
    # unbounded communicate() after a timeout) that only the Windows runner can
    # exercise, so a change here must select the Windows risk job.
    "subprocess", "subprocess_bounds",
    # The supervisor and the lifecycle probe are where a Windows-only teardown
    # race lives (E-6q): the probe's own regression test only ever ran in the
    # 150-minute full regression, which is why it stayed red on main for hours.
    "engine_supervisor", "lifecycle_probe", "engine_cold_start",
    # M-1: deleting a task first asks the engine to stop, and that request is a
    # cross-process ``runtime_state`` write.  On Windows its lock retries in
    # whole seconds and pushed a 3 s delete to 7.06 s — a 150-minute full
    # regression found it once in seven runs, so the delete paths only ever got
    # a signal from the job that takes longest to say anything.
    "task_delete", "project_delete",
    # Batch records, the batch lock and the usage counter are replaced and
    # locked across processes; both lost counts only ever showed up on Windows.
    "batch_run_test", "usage_caps_test", "cli_usage_caps_test",
    # Task ID validation guards CLI/operations/MCP against path escapes.
    "job_id_validation",
)

#: 没有映射到具体风险测试的改动跑的固定小冒烟（Windows 上实测合计约 193s，
#: 取最近 8 次 windows-risk 的逐文件耗时）。覆盖：journal/状态、引擎监督、子进程
#: 边界、持久化、锁与删除、运行时状态、原子写。
RISK_SMOKE_TESTS = (
    "state_journal_test.py",
    "engine_supervisor_test.py",
    "subprocess_bounds_test.py",
    "persistence_phase_a_test.py",
    "task_delete_active_engine_test.py",
    "state_mutation_lock_test.py",
    "windows_atomic_file_test.py",
    "runtime_state_test.py",
    "runtime_write_lock_bound_test.py",
    "checkpoint_event_append_test.py",
    "annotation_concurrency_test.py",
    "job_lock_test.py",
)

#: 「这段代码有 Windows 分支」的静态特征（G-9）。
#:
#: 为什么需要：`#709` 改了带 `sys.platform != "win32"` 断言的
#: `tests/ui_watchdog_test.py`，它不叫 `*_state_*` / `*_journal*`，风险名单没选中它，
#: Windows 上一次都没跑；复核在 Windows 上实测 4/4 失败，合入就会打红 main 的 Windows
#: 全量。静态扫一遍比给每个测试挂标记可靠（标记会忘），成本只是读几 KB 文本。
WINDOWS_BRANCH = re.compile(
    r"""sys\.platform\s*(?:==|!=)\s*["']win32["']"""
    r"""|sys\.platform\.startswith\(\s*["']win"""
    r"""|os\.name\s*(?:==|!=)\s*["']nt["']"""
    r"""|platform\.system\(\)\s*(?:==|!=)\s*["']Windows"""
    r"""|skipif\([^\n]*\b(?:win32|windows)\b"""
    r"""|@pytest\.mark\.(?:windows|win32)\b"""
    r"""|def test_[a-z0-9_]*win(?:32|dows)""",
    re.IGNORECASE)


@functools.lru_cache(maxsize=1024)
def has_windows_branches(path: str) -> bool:
    """这个文件里有没有 Windows 分支。文件不存在（比如刚删掉）→ False。"""
    try:
        text = (ROOT / path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return bool(WINDOWS_BRANCH.search(text))


def windows_extra_tests(path: str, sources: dict[str, str]) -> set[str]:
    """带 Windows 分支的模块要拉上 Windows 的测试。

    中心模块（引用数 ≥ ``HUB_REFERENCE_LIMIT``，例如 ``core.py`` 有 320 个）不算：
    把它整片引用的测试都搬上 Windows 会让每个 core 改动多跑十几分钟，而它的 Windows
    行为由 main 的 Windows 全量兜底。这条边界保证 PR 的中位等待仍在 5 分钟内。
    """
    if not has_windows_branches(path):
        return set()
    referencing = set(_tests_referencing(path, sources))
    if len(referencing) >= HUB_REFERENCE_LIMIT:
        return set()
    return referencing


def windows_slice_matters(files: list[str]) -> bool:
    """这次改动里有没有「只有 Windows 能验证」的东西（G-9）。"""
    sources: dict[str, str] | None = None
    for path in files:
        if not path.endswith(".py") or _is_doc(path):
            continue
        if path.startswith("tests/"):
            if has_windows_branches(path):
                return True
            continue
        if sources is None:
            sources = _test_sources()
        if windows_extra_tests(path, sources):
            return True
    return False


DOC_TEST_MARKERS = re.compile(r'"docs"|docs/|README|release-notes')

#: 每个 PR 都跑：整个应用的冒烟 + 三条不变式，合计不到 10 秒。
SMOKE_TESTS = ("smoke", "agents_rules", "brand_regression", "line_budget", "ci_changes")

#: 纯文档 PR **一定**要跑的测试（G-8 之后 main 不再为纯文档改动跑全量，所以这些必须在
#: PR 档跑到）：
#:
#: - 会读 ``docs/`` 或 README 内容的：``brand_regression``（README/发布说明里的旧品牌）、
#:   ``brand_assets``（README 引用的资产路径）、``readme_sync``（四份 README 结构一致）；
#:   ``_docs_tests()`` 会按需自动发现这类测试，这里列出来是兜底；
#: - 加上 code PR 常跑的冒烟与不变式（``SMOKE_TESTS``）。``brand_compatibility`` /
#:   ``agents_rules`` / ``a65_privacy`` 不读文档，但都在秒级、且是「文档改动后仍应成立」
#:   的产品不变式——纯文档 PR 不再有别的门，带上它们成本可以忽略。
DOC_ALWAYS_TESTS = ("brand_regression", "brand_assets", "readme_sync",
                    "brand_compatibility", "agents_rules", "a65_privacy") + SMOKE_TESTS

#: 一个模块被这么多测试直接引用时，它就是「中心模块」：``core.py`` 被 320 个测试
#: import、``folith/__init__.py`` 424 个，按引用集选出来几乎等于全量。这种改动改跑
#: 它的区域集（``qt/__init__.py`` 194 个也被归到这一类：区域集更窄且有代表性）。
HUB_REFERENCE_LIMIT = 150

#: ``core.py`` 这类中心模块的区域集：状态机、运行态、任务生命周期、引擎、
#: 导入导出与交付。
CORE_AREA = ("state_", "runtime_", "task_", "engine_", "import_", "export_",
             "pipeline", "translation", "quality_", "delivery_")

#: ``folith/engine/`` 的区域集。这些模块大多只经 ``core`` 一层被间接调用（测试
#: 只 ``import core``），光靠模块路径反查会漏掉一大片；区域集覆盖这些测试家族。
#: 前六条是原有条目，其余是 #G-4 用数据补的（``delivery_``/``glossary_``/``tm_``/
#: ``triage_``/``candidate``/``runtime_state``/``sm_b``/``worker_``/
#: ``translation_quality`` 等，每个家族实测 ≤ 11 个文件）。
ENGINE_AREA = (
    "engine_", "ocr_", "pdf_", "typst_", "segmentation", "source_quality",
    "delivery_", "glossary_", "tm_", "triage_", "candidate", "runtime_state",
    "sm_b", "worker_", "translation_quality", "quality_", "document_",
    "project_", "lock", "owner", "llm_", "redact", "migration_", "reasoning_",
    "concept_", "effort_", "credential",
)

#: 一个公开函数/类名在这么多测试文件里都出现时，它太通用了（``preview``、
#: ``observe``、``main``），不能当作「这个模块被哪些测试测」的证据。
GENERIC_NAME_LIMIT = 150

#: 兜底：既没有区域规则、也没有任何测试引用它的文件（新脚本、新 module）。
DEFAULT_AREA = ("import_", "application_", "runtime_", "state_")

#: 改动路径 → 该区域在 PR 上要跑的测试文件名片段（交给 ``run_regression.py -k``）。
#: 顺序即优先级：第一个命中的就是该文件的区域。命中不到任何一条的源文件用
#: ``CORE_AREA`` 兜底，**任何情况下都不退回全量**。
AREA_TESTS = (
    (re.compile(r"^\.github/"),
     ("ci_changes", "run_regression", "line_budget", "agents_rules")),
    (re.compile(r"^scripts/(ci_changes|run_regression)\.py$"),
     ("ci_changes", "run_regression", "line_budget", "agents_rules")),
    (re.compile(r"^scripts/pre_pr_check\.py$"), ("pre_pr_check",)),
    (re.compile(r"^(pyproject\.toml|requirements[^/]*\.txt)$"),
     ("optional_deps", "d0_stub_import", "release_blockers")),
    (re.compile(r"^packaging/"),
     ("brand_assets", "desktop_app_identity", "desktop_release_plumbing",
      "qt_release_plumbing", "release_")),
    (re.compile(r"^core\.py$"), CORE_AREA),
    (re.compile(r"^qt_client\.py$"), ("qt_", "app_")),
    (re.compile(r"^folith/qt/"), ("qt_",)),
    (re.compile(r"^folith/engine/"), ENGINE_AREA),
    (re.compile(r"^folith/application/"), ("application_", "settings", "commands")),
    (re.compile(r"^folith/desktop/"), ("desktop_", "d0_", "d1_", "paths")),
    # 包内其它模块（含以后新增的）统一按 core 区域兜底；逐模块引用集优先。
    (re.compile(r"^folith/"), CORE_AREA),
)


#: 不管引用反查选出什么，这些源文件改动都要额外跑的测试片段。术语匹配改动会影响
#: 回溯一致性、设定集与一致性修复：#1125 改了屈折匹配却没跑 retrospective_consistency_test，
#: main 上因此留下 2 个失败。
ALWAYS_WITH = (
    (re.compile(r"^folith/terminology(_variants)?\.py$"),
     ("terminology", "retrospective", "glossary", "entity_registry",
      "book_bible", "consistency", "oc282")),
)


def _area_tests(path: str) -> tuple[str, ...]:
    for pattern, needles in AREA_TESTS:
        if pattern.search(path):
            return needles
    return ()


@functools.lru_cache(maxsize=1)
def _test_sources() -> dict[str, str]:
    """测试文件名 → 源码；读一次就复用（一次 classify 里会被反查上百次）。"""
    return {path.name: path.read_text(encoding="utf-8", errors="replace")
            for path in sorted((ROOT / "tests").glob("*_test.py"))}


def _reference_patterns(path: str) -> list[re.Pattern[str]]:
    """一个源文件的模块路径在测试里可能的写法。"""
    module = Path(path)
    if module.suffix != ".py":
        return []
    parts = list(module.with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    if not parts:
        return []
    patterns = [re.escape(".".join(parts))]
    name = parts[-1]
    if len(parts) == 1:
        patterns += [rf"^\s*import\s+{re.escape(name)}\b",
                     rf"^\s*from\s+{re.escape(name)}\b"]
    else:
        parent = ".".join(parts[:-1])
        patterns.append(rf"from\s+{re.escape(parent)}\s+import\s+[^\n]*\b{re.escape(name)}\b")
    return [re.compile(pattern, re.M) for pattern in patterns]


def _tests_referencing(path: str, sources: dict[str, str]) -> list[str]:
    patterns = _reference_patterns(path)
    if not patterns:
        return []
    return [name for name, text in sources.items()
            if any(pattern.search(text) for pattern in patterns)]


def _module_public_names(path: Path) -> list[str]:
    """模块顶层的公开函数/类名（去掉私有的、太短的）。

    这些名字是测试断言里真实出现的东西（``tm_path``、``runtime_state_path``、
    ``parse_termbase``…），用来补「只 import core、不 import 具体模块」的漏网。
    """
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError):
        return []
    names: list[str] = []
    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if node.name.startswith("_") or len(node.name) < 6:
            continue
        names.append(node.name)
    return names


def _engine_tests(path: str, sources: dict[str, str]) -> list[str]:
    """``folith/engine/`` 模块的测试：import 反查 + 公开名反查 + 模块名前缀。

    例：改 ``folith/engine/tm_store.py``，测试大多不 import 它，但会断言
    ``tm_path()`` / ``tm_normalize()`` 或落在 ``tm_*_test.py`` 里——三条路并集，
    一条都没命中才退回 ``ENGINE_AREA``。这比「整片 engine 区域」窄，比只有 import
    反查全（G-4）。
    """
    selected = set(_tests_referencing(path, sources))
    for name in _module_public_names(ROOT / path):
        # 先做子串预筛：478 个测试文件 × 每个模块十来个名字，直接跑正则太慢。
        hits = {test for test, text in sources.items()
                if name in text and re.search(rf"\b{re.escape(name)}\b", text)}
        if len(hits) > GENERIC_NAME_LIMIT:
            continue
        selected |= hits
    token = Path(path).stem.split("_")[0]
    if len(token) >= 2:
        selected |= {test for test in sources if f"{token}_" in test}
    if not selected:
        # 还是空的：交给区域集（作为片段，让 -k 一次覆盖整个家族）。
        return list(ENGINE_AREA)
    return sorted(selected)


#: Risk tests that reach their module only through a subprocess, so the import
#: lookup cannot find them.
RISK_TESTS_FOR_SOURCE = {"folith/application/batch.py": "batch_run_test.py"}


def risk_tests_for(files: list[str]) -> list[str]:
    """windows-risk 在 PR 上跑的测试：**只跑与改动相交的风险测试**。

    风险测试全集（``RISK_TESTS``，Windows 上实测约 17 分钟 / 77 个文件）留在 main
    的 Windows 全量里；PR 上取交集，取不到就退固定小冒烟（``RISK_SMOKE_TESTS``，
    实测约 3 分钟）。``folith/engine/`` 的模块按 G-4 的公开名反查算候选，否则漏。
    """
    universe = set(matched_tests(list(RISK_TESTS)))
    if not universe:
        return []
    sources = _test_sources()
    chosen: set[str] = set()
    for path in files:
        if path.startswith("tests/") and path.endswith("_test.py"):
            # 风险名单里的照跑；不在名单里但**自带 Windows 分支**的也要跑（G-9）。
            if Path(path).name in universe or has_windows_branches(path):
                chosen.add(Path(path).name)
            continue
        if not path.endswith(".py"):
            continue
        if path.startswith("folith/engine/"):
            candidates = set(_engine_tests(path, sources))
            # 区域兜底返回的是片段（`state_` 这种），摊成具体文件再取交集。
            area = [c for c in candidates if c in ENGINE_AREA]
            if area:
                candidates |= set(matched_tests(area, sorted(sources)))
        else:
            candidates = set(_tests_referencing(path, sources))
        if path in RISK_TESTS_FOR_SOURCE:
            candidates.add(RISK_TESTS_FOR_SOURCE[path])
        extra = windows_extra_tests(path, sources)
        if extra:
            # 模块本身有 Windows 分支（`ui_health.py`、`folith/desktop/*` …）：引用它的
            # 测试全上 Windows，而不是只上风险名单里那几个（G-9）。
            chosen |= candidates
        else:
            chosen |= candidates & universe
    if not chosen:
        chosen = set(matched_tests(list(RISK_SMOKE_TESTS)))
    return sorted(chosen)


def _test_names() -> list[str]:
    return sorted(path.name for path in (ROOT / "tests").glob("*_test.py"))


def matched_tests(needles: list[str], names: list[str] | None = None) -> list[str]:
    """``-k`` 片段实际会选中哪些测试文件（``run_regression.py`` 按文件名片段匹配）。"""
    names = names if names is not None else _test_names()
    return [name for name in names if any(needle in name for needle in needles)]


def tests_for(files: list[str]) -> list[str]:
    """PR 上该跑的测试（``run_regression.py -k`` 的 needles）。

    规则（详见 AREA_TESTS / SMOKE_TESTS）：

    - 冒烟与不变式永远跑；
    - 改了某个测试文件 → 跑它自己；
    - 改了源文件 → 跑引用它的测试；引用它的超过 ``HUB_REFERENCE_LIMIT`` 个
      （中心模块）或一个都没有时，跑该区域的测试集；
    - 不认识的路径按 ``DEFAULT_AREA`` 兜底。不会退回全量：全量在 main 与每晚。
    """
    selected: set[str] = set(SMOKE_TESTS)
    sources: dict[str, str] = {}
    for path in files:
        if path.startswith("tests/") and path.endswith("_test.py"):
            selected.add(Path(path).name)
            continue
        area = _area_tests(path)
        for _pattern, _extra in ALWAYS_WITH:
            if _pattern.search(path):
                selected |= set(_extra)
        if not path.endswith(".py"):
            # 打包/CI/依赖这类非 Python 输入只有区域规则（引用反查对它们没意义）。
            selected |= set(area)
            continue
        if not sources:
            sources = _test_sources()
        if path.startswith("folith/engine/"):
            # 引擎模块经 core 间接被调，单靠 import 反查会漏（G-4）。
            selected |= set(_engine_tests(path, sources))
            continue
        references = _tests_referencing(path, sources)
        if len(references) >= HUB_REFERENCE_LIMIT or not references:
            selected |= set(area or DEFAULT_AREA)
        else:
            selected |= set(references)
    return sorted(selected)


def _is_doc(path: str) -> bool:
    return any(p.search(path) for p in DOC_PATTERNS)


def _docs_tests() -> list[str]:
    discovered = [
        f.name for f in (ROOT / "tests").glob("*_test.py")
        if DOC_TEST_MARKERS.search(f.read_text(encoding="utf-8", errors="replace"))
    ]
    return sorted(set(discovered) | set(matched_tests(list(DOC_ALWAYS_TESTS))))


def classify(files: list[str]) -> dict[str, str]:
    ci = any(p.search(f) for f in files for p in CI_PATTERNS)
    code = ci or any(not _is_doc(f) for f in files) or not files
    risk = ci or any(
        RISK_PATH.search(f) for f in files
        if f.endswith(".py") and not f.startswith("tests/") and not _is_doc(f)
    ) or any(
        f.startswith("tests/") and any(n in Path(f).name for n in RISK_TESTS)
        for f in files
    ) or windows_slice_matters(files)
    selected = tests_for(files)
    qt_ui = bool(files) and any(QT_UI_PATH.search(f) or QT_HARNESS_PATH.search(f) for f in files)
    return {
        "code": str(code).lower(),
        "risk": str(risk).lower(),
        "packaging": str(any(PACKAGING_PATH.search(f) for f in files)).lower(),
        "qt_ui": str(qt_ui).lower(),
        "risk_tests": ",".join(risk_tests_for(files)),
        "docs_tests": ",".join(_docs_tests()),
        "tests": ",".join(selected),
        "selected_tests": str(len(matched_tests(selected)) if code else 0),
        "ci": str(ci).lower(),
    }


def main(argv: list[str]) -> int:
    if argv[:1] == ["--files"]:
        files = argv[1:]
    elif len(argv) == 2:
        out = subprocess.run(["git", "diff", "--name-only", f"{argv[0]}...{argv[1]}"],
                             cwd=ROOT, check=True, capture_output=True, text=True)
        files = [line for line in out.stdout.splitlines() if line]
    else:
        print(__doc__, file=sys.stderr)
        return 2

    result = classify(files)
    lines = [f"{k}={v}" for k, v in result.items()]
    target = os.environ.get("GITHUB_OUTPUT")
    if target:
        with open(target, "a", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
    print("\n".join(lines))

    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        mode = "code" if result["code"] == "true" else "documentation only"
        shown = "\n".join(f"- `{f}`" for f in files[:40])
        more = f"\n- … {len(files) - 40} more" if len(files) > 40 else ""
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(f"### Change classification: {mode}\n\n"
                     f"risk regression: **{result['risk']}**, CI changed: "
                     f"**{result['ci']}**, {len(files)} file(s)\n\n{shown}{more}\n")
            if result["code"] == "true":
                fh.write(f"\nPR tier: **{result['selected_tests']}** test file(s) "
                         f"selected by `scripts/ci_changes.py` "
                         f"(the complete regression runs on main and nightly).\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
