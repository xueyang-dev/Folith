"""Unit tests for ``release_preflight.py --version`` (F-5).

Everything is stubbed: the tree is a temporary directory, ``gh`` is a fake
callable, and git is a fake rev-parse.  The real command is read-only.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts import release_preflight  # noqa: E402
from scripts import release_version_preflight as preflight  # noqa: E402


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _tree(tmp_path: Path, version: str = "0.8.5") -> Path:
    _write(tmp_path / "pyproject.toml", f'[project]\nversion = "{version}"\n')
    _write(tmp_path / "core.py", f'HEADERS = {{"User-Agent": "Folith/{version}"}}\n')
    _write(tmp_path / "folith" / "ocr_online.py",
           f'HEADERS = {{"User-Agent": "Folith/{version}"}}\n')
    _write(tmp_path / "tests" / "smoke_test.py",
           f'assert header == "Folith/{version}"\n')
    _write(tmp_path / "README.md", "# Folith\n\nNo version here.\n")
    _write(tmp_path / "CHANGELOG.md", f"## [{version}] - 待发布\n")
    _write(tmp_path / "docs" / "release" / "0.8.5-notes-draft.md",
           f"# Folith {version} 发布说明（草稿）\n")
    return tmp_path


def _fake_gh(payloads: dict[tuple[str, str], object], *,
             returncode: int = 0, stderr: str = ""):
    def runner(args, cwd):
        key = (args[0], args[1])
        if key not in payloads:
            return SimpleNamespace(returncode=returncode or 1, stdout="",
                                   stderr=stderr or "unknown command")
        return SimpleNamespace(returncode=returncode,
                               stdout=json.dumps(payloads[key]),
                               stderr=stderr)
    return runner


def _fake_git(sha: str = "a" * 40):
    def runner(args, cwd):
        return SimpleNamespace(returncode=0, stdout=sha + "\n", stderr="")
    return runner


# --------------------------------------------------------------------------- #
# version consistency
# --------------------------------------------------------------------------- #
def test_version_consistency_passes_when_every_site_matches(tmp_path: Path):
    check = preflight.check_version("0.8.5", _tree(tmp_path))
    assert check.status == "PASS", check
    assert "core User-Agent=0.8.5" in check.detail


def test_version_consistency_reports_each_mismatch(tmp_path: Path):
    root = _tree(tmp_path, version="0.8.4")
    check = preflight.check_version("0.8.5", root)
    assert check.status == "FAIL"
    assert "pyproject.toml" in check.detail
    assert "tests/smoke_test.py" in check.detail


def test_version_consistency_fails_when_required_site_missing(tmp_path: Path):
    root = _tree(tmp_path)
    (root / "core.py").unlink()
    check = preflight.check_version("0.8.5", root)
    assert check.status == "FAIL"
    assert "core.py" in check.detail


def test_notes_title_mismatch_is_a_failure(tmp_path: Path):
    root = _tree(tmp_path)
    _write(root / "docs" / "release" / "0.8.5-notes-draft.md",
           "# Folith 0.8.4 发布说明（草稿）\n")
    check = preflight.check_version("0.8.5", root)
    assert check.status == "FAIL"
    assert "release notes title" in check.detail


def test_version_consistency_warns_without_changelog_block(tmp_path: Path):
    root = _tree(tmp_path)
    _write(root / "CHANGELOG.md", "## [0.8.4] - old\n")
    check = preflight.check_version("0.8.5", root)
    assert check.status == "WARN"
    assert "0.8.5" in check.detail


# --------------------------------------------------------------------------- #
# G-UV evidence
# --------------------------------------------------------------------------- #
_PLAN = """\
| # | 改进 | 来源 | 验收 |
|---|---|---|---|
| UV1 | startup | #659（#679） | x |
| UV2 | commit | #656 | x |
| UV3 | literary | #644 | x |
| UV4 | soak | #654 | x |
| UV5 | export | #630 / #627 / #629 | x |
| UV6 | batching | #647 | x |
"""


def _evidence_tree(tmp_path: Path, names: list[str], *, empty: str = "") -> Path:
    for name in names:
        _write(tmp_path / "docs" / "evidence" / name,
               "" if name == empty else "evidence text\n")
    return tmp_path


def test_uv_evidence_warns_when_one_of_six_is_missing(tmp_path: Path):
    _write(tmp_path / "plan.md", _PLAN)
    _evidence_tree(tmp_path, ["0.8.5-659-a.md", "0.8.5-656-b.md",
                              "0.8.5-644-c.md", "0.8.5-uv5-export.md",
                              "0.8.5-647-d.md"])
    check = preflight.check_uv_evidence(tmp_path / "plan.md",
                                        tmp_path / "docs" / "evidence")
    assert check.status == "WARN"
    assert "5/6" in check.detail
    assert "UV4" in check.detail


def test_uv_evidence_fails_below_four(tmp_path: Path):
    _write(tmp_path / "plan.md", _PLAN)
    _evidence_tree(tmp_path, ["0.8.5-659-a.md", "0.8.5-656-b.md",
                              "0.8.5-644-c.md"])
    check = preflight.check_uv_evidence(tmp_path / "plan.md",
                                        tmp_path / "docs" / "evidence")
    assert check.status == "FAIL"
    assert "3/6" in check.detail


def test_uv_evidence_does_not_count_a_content_mention(tmp_path: Path):
    _write(tmp_path / "plan.md", _PLAN)
    _evidence_tree(tmp_path, ["0.8.5-659-a.md", "0.8.5-656-b.md",
                              "0.8.5-644-c.md", "0.8.5-uv5-export.md",
                              "0.8.5-647-d.md"])
    _write(tmp_path / "docs" / "evidence" / "0.8.5-656-b.md",
           "UV4 is #654's job\n")
    check = preflight.check_uv_evidence(tmp_path / "plan.md",
                                        tmp_path / "docs" / "evidence")
    assert check.status == "WARN"
    assert "UV4" in check.detail


def test_uv_evidence_fails_without_plan(tmp_path: Path):
    check = preflight.check_uv_evidence(tmp_path / "missing.md",
                                        tmp_path / "docs" / "evidence")
    assert check.status == "FAIL"
    assert "计划文件不存在" in check.detail


# --------------------------------------------------------------------------- #
# release-notes numbers
# --------------------------------------------------------------------------- #
def test_notes_numbers_pass_when_every_number_is_in_the_source(tmp_path: Path):
    _write(tmp_path / "docs" / "evidence" / "0.8.5-659-a.md", "1.513 s\n")
    _write(tmp_path / "notes.md", """
### 1. Startup
`import core` **1.513 s**.
出处：`docs/evidence/0.8.5-659-a.md`.
""")
    check = preflight.check_notes_numbers(tmp_path / "notes.md", tmp_path)
    assert check.status == "PASS", check


def test_notes_numbers_flag_a_number_missing_from_the_source(tmp_path: Path):
    _write(tmp_path / "docs" / "evidence" / "0.8.5-659-a.md", "1.513 s\n")
    _write(tmp_path / "notes.md", """
### 1. Startup
`import core` **1.513 s**, memory **999 MiB**.
出处：`docs/evidence/0.8.5-659-a.md`.
""")
    check = preflight.check_notes_numbers(tmp_path / "notes.md", tmp_path)
    assert check.status == "FAIL"
    assert "999" in "\n".join(check.lines)


def test_notes_numbers_require_a_source_line(tmp_path: Path):
    _write(tmp_path / "notes.md", """
## 3. CI
PR wait is **128 s**.
""")
    check = preflight.check_notes_numbers(tmp_path / "notes.md", tmp_path)
    assert check.status == "FAIL"
    assert "128" in "\n".join(check.lines)
    assert "没有出处" in "\n".join(check.lines)


def test_notes_numbers_handle_commas_versions_issues_and_ranges():
    text = "20,000 段；0.8.5；#679；4–8 倍；±2 句；+20 %；100 %"
    assert preflight._section_numbers([text]) == [
        "20000", "4", "8", "2", "20", "100"]


# --------------------------------------------------------------------------- #
# milestone / main / flaky
# --------------------------------------------------------------------------- #
def test_milestone_lists_open_items_as_a_warning():
    runner = _fake_gh({
        ("issue", "list"): [{"number": 1, "title": "x", "url": "u"}],
        ("pr", "list"): [{"number": 2, "title": "y", "url": "u"}],
    })
    check = preflight.check_milestone("0.8.5", runner)
    assert check.status == "WARN"
    assert "#1 x" in check.lines and "#2 y" in check.lines


def test_milestone_passes_when_empty():
    runner = _fake_gh({("issue", "list"): [], ("pr", "list"): []})
    assert preflight.check_milestone("0.8.5", runner).status == "PASS"


def test_milestone_fails_when_gh_fails():
    runner = _fake_gh({}, returncode=1, stderr="not logged in")
    check = preflight.check_milestone("0.8.5", runner)
    assert check.status == "FAIL"
    assert "not logged in" in check.detail


def _main_runner(conclusion: str, status: str = "completed"):
    return _fake_gh({("run", "list"): [{
        "databaseId": 1, "status": status, "conclusion": conclusion,
        "headSha": "a" * 40, "createdAt": "2026-12-01T00:00:00Z",
        "url": "https://example/1"}]})


def test_main_full_passes_on_success():
    check = preflight.check_main_full(_main_runner("success"),
                                      _fake_git("a" * 40))
    assert check.status == "PASS"


def test_main_full_fails_on_failure():
    check = preflight.check_main_full(_main_runner("failure"), _fake_git("a" * 40))
    assert check.status == "FAIL"


def test_main_full_warns_while_running():
    check = preflight.check_main_full(_main_runner("", "in_progress"),
                                      _fake_git("a" * 40))
    assert check.status == "WARN"


def test_main_full_notes_a_moved_main():
    check = preflight.check_main_full(_main_runner("success"), _fake_git("b" * 40))
    assert any("origin/main" in line for line in check.lines)


def test_flaky_count_ignores_comments(tmp_path: Path):
    _write(tmp_path / "tests" / "flaky_watch.txt",
           "# comment\n\ntests/a.py::test_a | e | o | d\n"
           "tests/b.py::test_b | e | o | d\n")
    check = preflight.check_flaky(tmp_path)
    assert check.status == "PASS"
    assert "2" in check.detail


# --------------------------------------------------------------------------- #
# whole run
# --------------------------------------------------------------------------- #
def test_run_passes_with_a_clean_tree(tmp_path: Path):
    root = _tree(tmp_path)
    _write(root / "plan.md", _PLAN)
    for name in ("0.8.5-659-a.md", "0.8.5-656-b.md", "0.8.5-644-c.md",
                 "0.8.5-uv5-export.md", "0.8.5-647-d.md"):
        _write(root / "docs" / "evidence" / name, "1.513\n")
    _write(root / "notes.md", """
### 1. Startup
`import core` **1.513 s**.
出处：`docs/evidence/0.8.5-659-a.md`.
""")
    _write(root / "tests" / "flaky_watch.txt", "tests/a.py::test_a | e | o | d\n")
    runner = _fake_gh({("issue", "list"): [], ("pr", "list"): [],
                       ("run", "list"): [{
                           "databaseId": 1, "status": "completed",
                           "conclusion": "success", "headSha": "a" * 40,
                           "createdAt": "2026-12-01T00:00:00Z", "url": "u"}]})
    code = preflight.run("0.8.5", root=root, plan=root / "plan.md",
                         notes=root / "notes.md",
                         evidence_dir=root / "docs" / "evidence",
                         gh_runner=runner, git_runner=_fake_git("a" * 40),
                         quiet=True)
    assert code == 0


def test_run_fails_on_a_version_mismatch(tmp_path: Path):
    root = _tree(tmp_path, version="0.8.4")
    _write(root / "plan.md", _PLAN)
    _write(root / "notes.md", "# no numbers\n")
    _write(root / "tests" / "flaky_watch.txt", "")
    runner = _fake_gh({("issue", "list"): [], ("pr", "list"): [],
                       ("run", "list"): []})
    code = preflight.run("0.8.5", root=root, plan=root / "plan.md",
                         notes=root / "notes.md",
                         evidence_dir=root / "docs" / "evidence",
                         gh_runner=runner, git_runner=_fake_git("a" * 40),
                         quiet=True)
    assert code == 1


def test_run_rejects_a_bad_version_string(tmp_path: Path):
    assert preflight.run("latest", root=_tree(tmp_path), quiet=True) == 2


def test_release_preflight_dispatches_version_mode(tmp_path: Path, monkeypatch):
    calls: list[tuple[str, dict]] = []

    def fake_run(version: str, **kwargs):
        calls.append((version, kwargs))
        return 0

    monkeypatch.setitem(sys.modules, "release_version_preflight",
                        SimpleNamespace(run=fake_run))
    code = release_preflight.main([
        "--version", "0.8.5",
        "--plan", str(tmp_path / "plan.md"),
        "--notes", str(tmp_path / "notes.md"),
        "--evidence-dir", str(tmp_path / "evidence"),
        "--gh", "gh-stub",
    ])
    assert code == 0
    assert calls[0][0] == "0.8.5"
    assert calls[0][1]["gh_executable"] == "gh-stub"
