"""用户可见品牌回归：新品牌必须完整出现，旧品牌只能留在显式兼容边界。

扫描范围只覆盖**用户能看到的文件**（2026-11-30 收窄，0.8.5 提速）：

- ``folith/`` 源码与 ``folith/resources/locales/`` 翻译目录（界面字符串），以及
  根目录的产品模块 ``core.py`` / ``qt_client.py``（它们的提示语直接进界面）；
- 根目录 ``README*``；
- 发布说明：``docs/qt-beta/release-notes.md`` 与 ``docs/release-notes-*.md``；
- 打包元数据：``pyproject.toml``、``packaging/``。

**不扫**证据文档（``docs/evidence/``）、worker 派单（``docs/worker-prompts/``）、
审查报告、``.audit/``、``reports/``、``research*/``、历史设计文档与脚本：那些文件
引用旧包名、旧路径或旧的绝对路径是**记录事实**，不是品牌表述。以前这些文件靠
逐文件 allowlist 才不红，现在整类不再扫描，对应条目也一并删掉——扫描面更小，
每一条例外都对着一个真正用户可见的兼容边界。

仓库里仍有包名、环境变量、项目格式和历史资源文件不能改名。因此范围内仍然采用
逐文件/逐行 allowlist，而不是对目录做粗暴忽略：新出现在用户可见文件里的旧品牌
命中会先在本测试失败，再由维护者把它归入真实兼容边界或改掉。
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from folith import brand

ROOT = Path(__file__).resolve().parent.parent
TOKENS = (
    "FolioThread",
    "Foliothread",
    "Folio Thread",
    "foliothread",
    "FOLIOTHREAD",
    "folio_thread",
    "folio-thread",
    "transpraxis",
    "TransPraxis",
    "TRANSPRAXIS",
)
TEXT_SUFFIXES = {
    ".bat", ".command", ".css", ".html", ".js", ".json", ".md", ".py",
    ".sh", ".svg", ".toml", ".ts", ".tsx", ".txt", ".yml", ".yaml",
}

#: 递归扫描的目录（仓库相对路径，带结尾 ``/``）。只有用户可见的东西在这里面。
SCAN_PREFIXES = ("folith/", "packaging/")
#: 根目录的 README 家族（``README.md`` / ``README.zh-CN.md`` / …）。
SCAN_ROOT_GLOB = "README*"
#: 根目录的产品模块：核心提示语会直接显示在界面上。
SCAN_ROOT_MODULES = ("core.py", "qt_client.py")
#: 发布说明：Qt beta 那份固定的 + 每个版本一份的。
SCAN_FIXED_DOCS = ("docs/qt-beta/release-notes.md", "pyproject.toml")
SCAN_DOC_GLOB = "docs/release-notes-*.md"

# These files are historical evidence or technical compatibility contracts. They are
# named individually so a newly created public file is scanned by default.
LEGACY_ALLOWLIST_FILES = {
    # 旧品牌常量就定义在这里（`LEGACY_BRAND` / `LEGACY_PACKAGE`），逐行豁免没有意义。
    "folith/brand.py",
}

# Current docs and source files may mention a legacy token only when the whole line is
# an explicit package, path, environment variable, schema, or published-repo reference.
LEGACY_LINE_ALLOWLIST = {
    # 已发布的 PyPI 项目名与兼容命令名：包名契约，改名会断掉现有安装。
    "pyproject.toml": ('name = "foliothread"', 'foliothread = "folith.qt.app:main"'),
    # 四份 README 里同一句「PyPI 上的 foliothread 不是推荐安装方式」。
    "README.md": ("`foliothread`",),
    "README.en.md": ("`foliothread`",),
    "README.zh-CN.md": ("`foliothread`",),
    "README.ru.md": ("`foliothread`",),
    "README.es.md": ("`foliothread`",),
    "docs/qt-beta/release-notes.md": ("兼容别名 `foliothread`",),
    "core.py": ("FOLIOTHREAD_",),
    # 保留的旧前缀环境变量（docs/brand.md 的兼容边界）。
    "folith/application/settings.py": ("FOLIOTHREAD_",),
    "folith/document_understanding.py": ("FOLIOTHREAD_",),
    "folith/engine/ocr_config.py": ("FOLIOTHREAD_",),
    "folith/engine/source_quality.py": ("FOLIOTHREAD_",),
    "folith/finding_groups.py": ("FOLIOTHREAD_",),
    "folith/llm_transport.py": ("FOLIOTHREAD_",),
    "folith/mcp/call_log.py": ("FOLIOTHREAD_",),
    "folith/mcp/server.py": ("FOLIOTHREAD_",),
    "folith/ocr_paddle.py": ("FOLIOTHREAD_",),
    "folith/request_control.py": ("FOLIOTHREAD_",),
    "folith/retrospective.py": ("FOLIOTHREAD_",),
    "folith/section_scheduler.py": ("FOLIOTHREAD_",),
    "folith/store_lock.py": ("FOLIOTHREAD_",),
    "folith/trace.py": ("FOLIOTHREAD_",),
    # 项目格式 / schema id：读写两边都靠这些字符串兼容旧工程。
    "folith/project.py": (
        "foliothread-project-v1",
        "foliothread-sys",
        "foliothread-project-memory",
    ),
    "folith/source_cleanup.py": ("foliothread_source_cleanup",),
    "folith/translation_core/memory.py": ('"foliothread_state"',),
    # 本机 worktree 目录名出现在一条「路径被裁掉」的注释里，不是品牌表述。
    "folith/qt/dialogs.py": ("~/Dev/FolioThread/",),
    # 已安装发行版的版本探测（editable 安装）与随包的 Tesseract 环境变量。
    "folith/desktop/paths.py": ('version("foliothread")', "FOLIOTHREAD_"),
}


def _relative(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


def _scanned_files() -> list[Path]:
    """用户可见、需要扫旧品牌的文件（排序固定，失败信息稳定）。"""
    files: list[Path] = []
    for prefix in SCAN_PREFIXES:
        base = ROOT / prefix
        if base.is_dir():
            files += [path for path in base.rglob("*") if path.is_file()]
    files += [path for path in ROOT.glob(SCAN_ROOT_GLOB) if path.is_file()]
    files += [ROOT / name for name in SCAN_ROOT_MODULES]
    docs = [ROOT / name for name in SCAN_FIXED_DOCS]
    docs += sorted(ROOT.glob(SCAN_DOC_GLOB))
    files += docs
    return sorted({path for path in files if path.is_file()})


def _iter_text_files():
    for path in _scanned_files():
        if path.suffix.lower() not in TEXT_SUFFIXES:
            continue
        # 旧产品名的素材本身由 brand_assets_test 断言必须不存在；这里不逐个报。
        if _relative(path).startswith("folith/resources/brand/foliothread-"):
            continue
        yield path


def _legacy_hits() -> list[str]:
    hits: list[str] = []
    for path in _iter_text_files():
        rel = _relative(path)
        if rel in LEGACY_ALLOWLIST_FILES:
            continue
        allowed = LEGACY_LINE_ALLOWLIST.get(rel, ())
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            found = [token for token in TOKENS if token in line]
            if not found:
                continue
            if allowed and any(marker in line for marker in allowed):
                continue
            hits.append(f"{rel}:{number}: {line.strip()}")
    return hits


def test_public_brand_constants_are_canonical():
    assert brand.APP_NAME == "Folith"
    assert brand.APP_NAME_ZH == "译页"
    assert brand.WORDMARK == "Folith · 译页"
    assert brand.TAGLINE == "Agentic Translation Workspace"
    assert brand.TAGLINE_ZH == "智能体翻译工作台"

    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert 'description = "Folith · 译页 — Agentic Translation Workspace"' in pyproject
    assert "Folith · 译页" in readme
    assert "Make every creation global." in readme


def test_legacy_brand_hits_are_allowlisted():
    hits = _legacy_hits()
    assert not hits, "发现未归类的旧品牌命中：\n" + "\n".join(hits)


def test_technical_allowlist_does_not_allow_product_brand_prose(tmp_path, monkeypatch):
    path = tmp_path / "folith" / "ocr_paddle.py"
    path.parent.mkdir()
    path.write_text('device = "FOLIOTHREAD_OCR_DEVICE"\n# Welcome to FolioThread\n')
    monkeypatch.setattr(sys.modules[__name__], "ROOT", tmp_path)
    assert _legacy_hits() == ["folith/ocr_paddle.py:2: # Welcome to FolioThread"]


def test_a_new_legacy_brand_line_in_the_interface_sources_still_fails(tmp_path, monkeypatch):
    """收窄范围不等于放松用户可见文件：`folith/qt/` 里新加一行旧品牌仍然会红。"""
    path = tmp_path / "folith" / "qt" / "panel.py"
    path.parent.mkdir(parents=True)
    path.write_text('TITLE = "Folith · 译页"\nSUBTITLE = "FolioThread 翻译工作台"\n')
    monkeypatch.setattr(sys.modules[__name__], "ROOT", tmp_path)
    assert _legacy_hits() == ["folith/qt/panel.py:2: SUBTITLE = \"FolioThread 翻译工作台\""]


def test_user_visible_docs_are_still_scanned(tmp_path, monkeypatch):
    """README、发布说明、打包元数据都在范围内——这些正是用户读到的品牌。"""
    for rel in ("README.md", "README.zh-CN.md", "pyproject.toml",
                "docs/qt-beta/release-notes.md", "docs/release-notes-0.8.5.md",
                "core.py", "qt_client.py"):
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("FolioThread 旧品牌\n", encoding="utf-8")
    monkeypatch.setattr(sys.modules[__name__], "ROOT", tmp_path)
    hits = _legacy_hits()
    assert {hit.split(":")[0] for hit in hits} == {
        "README.md", "README.zh-CN.md", "pyproject.toml",
        "docs/qt-beta/release-notes.md", "docs/release-notes-0.8.5.md",
        "core.py", "qt_client.py",
    }


def test_evidence_and_reports_are_out_of_scope(tmp_path, monkeypatch):
    """证据、派单、审查报告、临时研究材料引用旧名称是记录事实，不再扫描。"""
    for rel in ("docs/evidence/0.8.5-x.md", "docs/worker-prompts/g.md",
                ".audit/report.md", "reports/weekly.md", "research/notes.md",
                "research-bench/notes.md", "docs/issue-99-retrospective.md",
                "scripts/probe.py"):
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("FolioThread 旧品牌出现在证据里\n", encoding="utf-8")
    monkeypatch.setattr(sys.modules[__name__], "ROOT", tmp_path)
    assert _legacy_hits() == []


def test_brand_assets_are_still_scanned_inside_folith(tmp_path, monkeypatch):
    """`folith/resources/locales/` 的翻译目录属于用户可见文案，必须扫。"""
    path = tmp_path / "folith" / "resources" / "locales" / "en.json"
    path.parent.mkdir(parents=True)
    path.write_text('{"app.name": "FolioThread"}\n', encoding="utf-8")
    monkeypatch.setattr(sys.modules[__name__], "ROOT", tmp_path)
    assert _legacy_hits() == ['folith/resources/locales/en.json:1: {"app.name": "FolioThread"}']


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"  ✓ {name}")
