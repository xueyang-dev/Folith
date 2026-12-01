#!/usr/bin/env python3
"""``release_preflight.py --version 0.8.5``: read-only release readiness checks.

Five checks, one summary line each:

1. the version literal is the same in the packaging config, the HTTP
   User-Agent constants, the test that asserts that header, and the release
   notes title;
2. every UV row in the plan has an evidence file under ``docs/evidence/``;
3. every number in the release-notes draft appears in the evidence file(s)
   the same section cites;
4. open issues and pull requests still on the version milestone (listed, never
   changed);
5. the latest ``Main Full Regression`` run on main, plus the number of entries
   in ``tests/flaky_watch.txt``.

Nothing here writes, tags, publishes, or reads a credential.  ``gh`` is used
only for read-only listing.  The module is importable so the checks can be
unit-tested with a stub ``gh`` and a temporary tree.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Sequence

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PLAN = ROOT / "docs" / "worker-prompts" / "0.8.5-plan.md"
DEFAULT_NOTES = ROOT / "docs" / "release" / "0.8.5-notes-draft.md"
DEFAULT_EVIDENCE = ROOT / "docs" / "evidence"
DEFAULT_FLAKY = ROOT / "tests" / "flaky_watch.txt"
WORKFLOW = "full-regression.yml"
_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
_NUMBER_RE = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)(?![\w.])")
_SOURCE_RE = re.compile(r"`(docs/evidence/[^`]+)`")

#: (relative path, regex with one capture group, required, label)
VERSION_SITES: tuple[tuple[str, str, bool, str], ...] = (
    ("pyproject.toml", r'(?m)^version\s*=\s*"([^"]+)"', True, "project version"),
    ("core.py", r'"User-Agent":\s*"Folith/([^"]+)"', True, "core User-Agent"),
    ("folith/ocr_online.py", r'"User-Agent":\s*"Folith/([^"]+)"', True,
     "OCR User-Agent"),
    ("tests/smoke_test.py", r'"Folith/([^"]+)"', True,
     "smoke test expectation"),
    ("docs/release/0.8.5-notes-draft.md",
     r'(?m)^#\s*Folith\s+([0-9]+\.[0-9]+\.[0-9]+)', True,
     "release notes title"),
)


@dataclass
class Check:
    name: str
    status: str
    detail: str = ""
    lines: list[str] = field(default_factory=list)

    def fail_lines(self) -> list[str]:
        return self.lines if self.status != "PASS" else []


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _default_gh(args: Sequence[str], cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run(["gh", *args], cwd=str(cwd), capture_output=True,
                          text=True, encoding="utf-8", errors="replace")


def _default_git(args: Sequence[str], cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=str(cwd), capture_output=True,
                          text=True, encoding="utf-8", errors="replace")


# Keep the default runners visible to tests that monkeypatch the module.
DEFAULT_GH = _default_gh
DEFAULT_GIT = _default_git


def _gh_json(runner: Callable[[Sequence[str], Path], subprocess.CompletedProcess],
             args: Sequence[str], cwd: Path) -> tuple[object | None, str]:
    result = runner(args, cwd)
    if result.returncode != 0:
        return None, (result.stderr or result.stdout or "").strip()[:500]
    try:
        return json.loads(result.stdout or ""), ""
    except ValueError as exc:
        return None, f"gh returned non-JSON: {exc}"


# --------------------------------------------------------------------------- #
# 1. version consistency
# --------------------------------------------------------------------------- #
def check_version(version: str, root: Path = ROOT) -> Check:
    mismatches: list[str] = []
    warnings: list[str] = []
    seen: list[str] = []
    missing_required: list[str] = []
    for rel, pattern, required, label in VERSION_SITES:
        path = root / rel
        if not path.is_file():
            if required:
                missing_required.append(f"{rel} 不存在")
            else:
                warnings.append(f"{rel} 不存在（可选）")
            continue
        found = re.findall(pattern, _read(path))
        if not found:
            if required:
                missing_required.append(f"{rel} 里找不到版本字面量")
            else:
                warnings.append(f"{rel} 里找不到版本字面量（可选）")
            continue
        seen.append(f"{label}={found[0]}")
        for value in found:
            if value != version:
                (mismatches if required else warnings).append(
                    f"{rel}（{label}）是 {value}，不是 {version}")
    readme = root / "README.md"
    if readme.is_file():
        for value in re.findall(r"Folith\s+v?(\d+\.\d+\.\d+)", _read(readme)):
            if value != version:
                mismatches.append(f"README.md 写的是 {value}")
    changelog = root / "CHANGELOG.md"
    changelog_note = ""
    if changelog.is_file():
        headings = re.findall(r"(?m)^##\s+\[([^\]]+)\]", _read(changelog))
        if version not in headings:
            changelog_note = f"CHANGELOG.md 没有 `[{version}]` 区块（发布前需补）"
    if missing_required:
        return Check("版本号一致", "FAIL", "；".join(missing_required + mismatches),
                     seen)
    if mismatches:
        return Check("版本号一致", "FAIL", "；".join(mismatches), seen)
    if warnings or changelog_note:
        return Check("版本号一致", "WARN",
                     "；".join(warnings + ([changelog_note] if changelog_note else [])),
                     seen)
    return Check("版本号一致", "PASS", "；".join(seen), [])


# --------------------------------------------------------------------------- #
# 2. G-UV evidence
# --------------------------------------------------------------------------- #
def _plan_rows(text: str) -> list[tuple[str, str, str]]:
    rows: list[tuple[str, str, str]] = []
    for line in text.splitlines():
        if not re.match(r"^\|\s*UV\d+\s*\|", line):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) < 3:
            continue
        rows.append((cells[0], cells[1], cells[2]))
    return rows


def _evidence_matches(uv: str, source: str, evidence: Path) -> bool:
    """A dedicated evidence file, judged by its filename.

    Content mentions are deliberately not enough: a document that says
    "UV4 belongs to #654" is not UV4 evidence.  Filenames carry the issue
    number (``0.8.5-659-…``) or the UV number (``0.8.5-uv5-export.md``).
    """
    name = evidence.name.lower()
    if f"uv{uv[2:].lower()}" in name:
        return True
    issues = re.findall(r"#(\d+)", source)
    return any(issue in name for issue in issues)


def check_uv_evidence(plan: Path, evidence_dir: Path) -> Check:
    if not plan.is_file():
        return Check("G-UV 证据", "FAIL",
                     f"计划文件不存在：{plan}（用 --plan 指定）")
    rows = _plan_rows(_read(plan))
    if not rows:
        return Check("G-UV 证据", "FAIL", "计划里没有 UV 表行")
    if not evidence_dir.is_dir():
        return Check("G-UV 证据", "FAIL", f"证据目录不存在：{evidence_dir}")
    files = sorted(path for path in evidence_dir.glob("*.md") if path.stat().st_size)
    found: list[str] = []
    missing: list[str] = []
    for uv, _label, source in rows:
        matches = [path for path in files if _evidence_matches(uv, source, path)]
        if matches:
            found.append(f"{uv} -> {matches[0].name}")
        else:
            missing.append(uv)
    detail = f"{len(found)}/{len(rows)} 项有证据"
    if missing:
        detail += "；缺 " + "、".join(missing)
    if len(found) < 4:
        return Check("G-UV 证据", "FAIL", detail, found + [
            f"门槛要求至少 4 项，当前 {len(found)} 项"])
    if missing:
        return Check("G-UV 证据", "WARN", detail, found)
    return Check("G-UV 证据", "PASS", detail, found)


# --------------------------------------------------------------------------- #
# 3. every number in the release notes
# --------------------------------------------------------------------------- #
def _sections(text: str) -> list[tuple[str, list[str]]]:
    sections: list[tuple[str, list[str]]] = []
    title: str | None = None
    body: list[str] = []
    for raw in text.splitlines():
        line = raw.rstrip()
        heading = re.match(r"^(##|###)\s+(.*)$", line)
        if heading:
            if title is not None:
                sections.append((title, body))
            title = heading.group(2).strip()
            body = []
        elif line.strip() == "---":
            if title is not None:
                sections.append((title, body))
                title, body = None, []
        elif title is not None:
            body.append(line)
    if title is not None:
        sections.append((title, body))
    return sections


def _section_numbers(body: Iterable[str]) -> list[str]:
    text = "\n".join(body)
    text = re.sub(r"`[^`]*`", " ", text)
    text = re.sub(r"#\d+", " ", text)
    text = re.sub(r"\b0\.8\.\d+\b", " ", text)
    text = re.sub(r"\b\d{4}-\d{2}-\d{2}\b", " ", text)
    text = re.sub(r"(?<=\d),(?=\d{3}\b)", "", text)
    return _NUMBER_RE.findall(text)


def _contains_number(text: str, number: str) -> bool:
    haystack = re.sub(r"(?<=\d),(?=\d{3}\b)", "", text)
    token = number.replace(",", "")
    pattern = rf"(?<![\d.]){re.escape(token)}(?![\d.])"
    return re.search(pattern, haystack) is not None


def check_notes_numbers(notes: Path, root: Path = ROOT) -> Check:
    if not notes.is_file():
        return Check("发布说明数字", "FAIL", f"发布说明不存在：{notes}")
    failures: list[str] = []
    verified_sections = 0
    checked_numbers = 0
    for title, body in _sections(_read(notes)):
        numbers = _section_numbers(body)
        if not numbers:
            continue
        sources = sorted(set(_SOURCE_RE.findall("\n".join(body))))
        if not sources:
            failures.append(
                f"§{title}: 有 {len(numbers)} 个数字但没有出处："
                + "、".join(sorted(set(numbers), key=float)))
            continue
        texts: list[str] = []
        for source in sources:
            path = root / source
            if not path.is_file():
                failures.append(f"§{title}: 出处文件不存在 {source}")
                continue
            texts.append(_read(path))
        if not texts:
            continue
        missing = [number for number in numbers
                   if not any(_contains_number(text, number) for text in texts)]
        checked_numbers += len(numbers)
        if missing:
            failures.append(
                f"§{title}: 找不到 " + "、".join(sorted(set(missing), key=float))
                + f"（{', '.join(sources)}）")
        else:
            verified_sections += 1
    if failures:
        return Check("发布说明数字", "FAIL",
                     f"{len(failures)} 节有找不到的数字", failures)
    if not verified_sections:
        return Check("发布说明数字", "WARN", "没有带数字的小节可核对")
    return Check("发布说明数字", "PASS",
                 f"{verified_sections} 节 / {checked_numbers} 个数字都能在出处中找到",
                 [])


# --------------------------------------------------------------------------- #
# 4. milestone + main regression + flaky count
# --------------------------------------------------------------------------- #
def check_milestone(version: str, gh_runner=DEFAULT_GH) -> Check:
    issues, error = _gh_json(
        gh_runner, ["issue", "list", "--milestone", version, "--state", "open",
                    "--limit", "100", "--json", "number,title,url"], ROOT)
    if error:
        return Check("里程碑 0.8.5", "FAIL", f"gh issue list 失败：{error}")
    prs, error = _gh_json(
        gh_runner, ["pr", "list", "--search", f"milestone:{version}",
                    "--state", "open", "--limit", "100",
                    "--json", "number,title,url"], ROOT)
    if error:
        return Check("里程碑 0.8.5", "FAIL", f"gh pr list 失败：{error}")
    items = list(issues or []) + list(prs or [])
    if not items:
        return Check("里程碑 0.8.5", "PASS", "没有打开的 issue / PR")
    lines = [f"#{item.get('number')} {item.get('title')}" for item in items
             if isinstance(item, dict)]
    return Check("里程碑 0.8.5", "WARN",
                 f"{len(items)} 个开放项（只列，不改）", lines)


def check_main_full(gh_runner=DEFAULT_GH, git_runner=DEFAULT_GIT) -> Check:
    data, error = _gh_json(
        gh_runner, ["run", "list", "--workflow", WORKFLOW, "--branch", "main",
                    "--limit", "10", "--json",
                    "databaseId,status,conclusion,headSha,createdAt,url"], ROOT)
    if error:
        return Check("main 全量", "FAIL", f"gh run list 失败：{error}")
    runs = data if isinstance(data, list) else []
    if not runs:
        return Check("main 全量", "WARN", "没有找到 main 上的 full-regression run")
    latest = runs[0]
    status = str(latest.get("status") or "")
    conclusion = str(latest.get("conclusion") or "")
    head = str(latest.get("headSha") or "")[:12]
    if status != "completed":
        return Check("main 全量", "WARN",
                     f"最近一次还在 {status} @ {head}", [str(latest.get("url") or "")])
    if conclusion == "success":
        detail = f"success @ {head}（{latest.get('createdAt')}）"
        result = Check("main 全量", "PASS", detail, [str(latest.get("url") or "")])
    else:
        result = Check("main 全量", "FAIL",
                       f"{conclusion or 'unknown'} @ {head}（{latest.get('createdAt')}）",
                       [str(latest.get("url") or "")])
    current = git_runner(["rev-parse", "origin/main"], ROOT)
    if current.returncode == 0:
        current_sha = (current.stdout or "").strip()
        if current_sha and not current_sha.startswith(head[:7]):
            result.lines.append(
                f"注意：origin/main 现在是 {current_sha[:12]}，全量跑的是 {head}")
    return result


def check_flaky(root: Path = ROOT) -> Check:
    path = root / "tests" / "flaky_watch.txt"
    if not path.is_file():
        return Check("flaky 条目", "FAIL", f"{path} 不存在")
    count = sum(1 for line in _read(path).splitlines()
                if line.strip() and not line.lstrip().startswith("#"))
    return Check("flaky 条目", "PASS", f"{count} 条已知 flake")


# --------------------------------------------------------------------------- #
# run / render
# --------------------------------------------------------------------------- #
def render(checks: list[Check], version: str, root: Path, quiet: bool = False) -> None:
    if not quiet:
        print(f"发布前预检 {version} — {root}")
    for check in checks:
        if quiet and check.status == "PASS":
            continue
        suffix = f" — {check.detail}" if check.detail else ""
        print(f"[{check.status}] {check.name}{suffix}")
        for line in check.fail_lines():
            if line:
                print(f"       {line}")
    failures = sum(check.status == "FAIL" for check in checks)
    warnings = sum(check.status == "WARN" for check in checks)
    print(f"结果：{failures} 项 FAIL，{warnings} 项 WARN")


def run(version: str, *, root: Path = ROOT, plan: Path | None = None,
        notes: Path | None = None, evidence_dir: Path | None = None,
        gh_executable: str = "gh",
        gh_runner: Callable[[Sequence[str], Path], subprocess.CompletedProcess] | None = None,
        git_runner: Callable[[Sequence[str], Path], subprocess.CompletedProcess] | None = None,
        quiet: bool = False) -> int:
    if not _VERSION_RE.fullmatch(version):
        print(f"FAIL  版本号格式不对：{version!r}（应为 X.Y.Z）")
        return 2
    plan = plan or root / "docs" / "worker-prompts" / "0.8.5-plan.md"
    notes = notes or root / "docs" / "release" / "0.8.5-notes-draft.md"
    evidence_dir = evidence_dir or root / "docs" / "evidence"
    if gh_runner is None:
        def gh_runner(args, cwd):  # noqa: ANN001 - small local adapter
            return subprocess.run([gh_executable, *args], cwd=str(cwd),
                                  capture_output=True, text=True,
                                  encoding="utf-8", errors="replace")
    if git_runner is None:
        git_runner = DEFAULT_GIT
    checks = [
        check_version(version, root),
        check_uv_evidence(plan, evidence_dir),
        check_notes_numbers(notes, root),
        check_milestone(version, gh_runner),
        check_main_full(gh_runner, git_runner),
        check_flaky(root),
    ]
    render(checks, version, root, quiet=quiet)
    return 1 if any(check.status == "FAIL" for check in checks) else 0


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Folith release readiness checks")
    parser.add_argument("version")
    parser.add_argument("--plan", type=Path, default=DEFAULT_PLAN)
    parser.add_argument("--notes", type=Path, default=DEFAULT_NOTES)
    parser.add_argument("--evidence-dir", type=Path, default=DEFAULT_EVIDENCE)
    parser.add_argument("--quiet", action="store_true")
    arguments = parser.parse_args()
    sys.exit(run(arguments.version, plan=arguments.plan,
                 notes=arguments.notes, evidence_dir=arguments.evidence_dir,
                 quiet=arguments.quiet))
