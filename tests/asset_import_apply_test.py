"""#1062 C3: atomic asset import apply (glossary, TM, style) + CLI."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import core  # noqa: E402
from folith import project_style_assets  # noqa: E402
from folith.application import asset_import, cli_project_queries  # noqa: E402


@pytest.fixture()
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    monkeypatch.setenv("FOLITH_OUTPUT_DIR", str(tmp_path))
    monkeypatch.setenv("FOLITH_DESKTOP_DATA_DIR", str(tmp_path))
    core.reset_tm_dir_cache()
    try:
        yield tmp_path
    finally:
        core.reset_tm_dir_cache()


def _project(name: str = "导入项目") -> str:
    project = core.create_project(name, source_lang="English",
                                  target_lang="简体中文")
    return project["project_id"]


def _snapshot(root: Path) -> dict[str, str]:
    entries: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if path.is_dir():
            entries[rel + "/"] = "dir"
        else:
            entries[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
    return entries


def _csv(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


def _tbx(path: Path, entries: list[tuple[str, str]]) -> Path:
    body = []
    for source, target in entries:
        body.append(
            "<termEntry id=\"e\">"
            f"<langSet xml:lang=\"en\"><term>{source}</term>"
            f"<term>{source} alias</term></langSet>"
            f"<langSet xml:lang=\"zh-CN\"><term>{target}</term></langSet>"
            "</termEntry>")
    path.write_text(
        "<?xml version=\"1.0\" encoding=\"UTF-8\"?>"
        "<martif type=\"TBX\" xml:lang=\"en\"><text><body>"
        + "".join(body) + "</body></text></martif>", encoding="utf-8")
    return path


def _tmx(path: Path, items: list[tuple[str, str]], *, target: str = "zh-CN") -> Path:
    units = "".join(
        f"<tu><tuv xml:lang=\"en\"><seg>{source}</seg></tuv>"
        f"<tuv xml:lang=\"{target}\"><seg>{target_text}</seg></tuv></tu>"
        for source, target_text in items)
    path.write_text(
        "<?xml version=\"1.0\" encoding=\"UTF-8\"?>"
        "<tmx version=\"1.4\"><header srclang=\"en\"/><body>"
        + units + "</body></tmx>", encoding="utf-8")
    return path


def _style_md(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


def _env(data_dir: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT) + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["QT_QPA_PLATFORM"] = "offscreen"
    env["FOLITH_SKIP_ONBOARDING"] = "1"
    env["CI"] = "1"
    env["FOLITH_OUTPUT_DIR"] = str(data_dir)
    env["FOLITH_DESKTOP_DATA_DIR"] = str(data_dir)
    return env


def _run_cli(args: list[str], data_dir: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "folith.cli", *args],
        cwd=str(ROOT), env=_env(data_dir), capture_output=True, text=True,
        encoding="utf-8", check=False)


def _json(result: subprocess.CompletedProcess[str]) -> dict:
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    assert len(lines) == 1, (lines, result.stderr)
    return json.loads(lines[0])


def test_glossary_preview_fields_and_atomic_apply_then_duplicate(
        isolated, tmp_path):
    pid = _project("术语导入")
    core.set_project_term(pid, "Locked", "旧锁定")
    path = _csv(tmp_path / "terms.csv", (
        "Source,Target,Status,Forbidden,SourceAliases,Domain\n"
        "Crew,机组,locked,全体船员,team,航海\n"
        "Crew,船只,,,\n"
        "Glossary,术语,provisional,,,\n"
        "NoStatus,未定,,,,\n"
        "Same,同样,locked,,,\n"
        "Same,同样,locked,,,\n"
        "Locked,新锁定,locked,,,\n"
        "Missing,\n"))
    before = _snapshot(isolated)
    preview = asset_import.apply_import(
        path, project_id=pid, target_lang="简体中文", kind="glossary")
    assert preview["dry_run"] is True and preview["applied"] is False
    assert preview["changed"] is False
    assert preview["counts"] == {
        "total": 8, "added": 4, "conflicts": 2, "skipped": 1, "rejected": 1}
    assert _snapshot(isolated) == before

    applied = asset_import.apply_import(
        path, project_id=pid, target_lang="简体中文", kind="glossary",
        apply=True)
    assert applied["dry_run"] is False and applied["applied"] is True
    assert applied["changed"] is True and applied["written"] == 4
    assert applied["counts"] == preview["counts"]
    project = core.load_project(pid)
    terms = {row["source"]: row for row in project["glossary"]}
    assert terms["Locked"]["target"] == "旧锁定" and terms["Locked"]["status"] == "locked"
    crew = terms["Crew"]
    assert crew["target"] == "机组" and crew["preferred"] == "机组"
    assert crew["status"] == "locked"
    assert crew["forbidden"] == ["全体船员"]
    assert crew["source_aliases"] == ["team"]
    assert crew["domain"] == "航海"
    assert terms["Glossary"]["status"] == "provisional"
    assert terms["NoStatus"]["status"] == "provisional"
    assert terms["Same"]["target"] == "同样"
    assert project["glossary_versions"], "one glossary version should be recorded"
    assert any(conflict.get("source") == "Locked"
               for conflict in project.get("pending_conflicts") or [])
    assert any(conflict.get("source") == "Crew" and conflict.get("incoming") == "船只"
               for conflict in project.get("pending_conflicts") or [])

    # The same imported data is visible through the read-only project query
    # used by UI/CLI surfaces.
    visible = cli_project_queries.glossary_list_view(isolated, project=pid)
    rows = {row["source"]: row for row in visible["entries"]}
    assert rows["Crew"]["target"] == "机组"
    assert rows["Crew"]["status"] == "locked"
    assert rows["Crew"]["forbidden"] == ["全体船员"]
    assert rows["Crew"]["source_aliases"] == ["team"]
    assert rows["NoStatus"]["status"] == "provisional"

    after_first = _snapshot(isolated)
    again = asset_import.apply_import(
        path, project_id=pid, target_lang="简体中文", kind="glossary",
        apply=True)
    assert again["applied"] is True
    assert again["changed"] is False and again["written"] == 0
    assert again["counts"]["added"] == 0
    assert _snapshot(isolated) == after_first


def test_glossary_save_failure_keeps_old_project_and_tm_failure_keeps_old_tm(
        isolated, tmp_path, monkeypatch):
    pid = _project("失败项目")
    core.set_project_term(pid, "Keep", "保留")
    project_path = core.OUTPUT_DIR / "projects" / pid / "project.json"
    old_project = project_path.read_bytes()
    terms = _csv(tmp_path / "terms.csv",
                 "Source,Target\nNew,新增\nOther,另一个\n")

    def fail_save(*_args, **_kwargs):
        raise OSError("simulated power loss")

    real_save = core.save_project
    monkeypatch.setattr(core, "save_project", fail_save)
    with pytest.raises(OSError, match="simulated power loss"):
        asset_import.apply_glossary(terms, project_id=pid,
                                    target_lang="简体中文", apply=True)
    assert project_path.read_bytes() == old_project
    monkeypatch.setattr(core, "save_project", real_save)
    assert {row["source"] for row in core.load_project(pid)["glossary"]} == {"Keep"}

    # TM save failure must likewise leave the old memory intact.
    tmx = _tmx(tmp_path / "memory.tmx", [("Alpha sentence.", "甲句。")])
    first = asset_import.apply_tm(tmx, project_id=pid, target_lang="简体中文",
                                  apply=True)
    assert first["applied"] is True and first["written"] == 1
    tm_path = core.tm_path(pid)
    old_tm = tm_path.read_bytes()
    second_file = _tmx(tmp_path / "memory2.tmx", [("Beta sentence.", "乙句。")])
    from folith.engine import tm_persistence

    real_write = tm_persistence._write_merged_mapping
    monkeypatch.setattr(tm_persistence, "_write_merged_mapping", fail_save)
    with pytest.raises(OSError, match="simulated power loss"):
        asset_import.apply_tm(second_file, project_id=pid, target_lang="简体中文",
                              apply=True)
    assert tm_path.read_bytes() == old_tm
    assert not list(tm_path.parent.glob("*.tmp"))
    monkeypatch.setattr(tm_persistence, "_write_merged_mapping", real_write)
    assert len(core.load_tm(pid)) == 1


def test_glossary_5000_entries_saved_exactly_once(isolated, tmp_path,
                                                   monkeypatch):
    pid = _project("大术语库")
    lines = ["Source,Target"]
    lines.extend(f"Term {index},术语 {index}" for index in range(5000))
    path = _csv(tmp_path / "big.csv", "\n".join(lines) + "\n")
    calls = []
    real_save = core.save_project

    def counting_save(project):
        calls.append(project.get("project_id"))
        return real_save(project)

    monkeypatch.setattr(core, "save_project", counting_save)
    result = asset_import.apply_glossary(path, project_id=pid,
                                         target_lang="简体中文", apply=True)
    assert result["counts"]["added"] == 5000
    assert result["written"] == 5000
    assert calls == [pid]
    project = core.load_project(pid)
    assert len(project["glossary"]) == 5000
    assert project["glossary"][0]["status"] == "provisional"


def _run_parallel(commands: list[list[str]], data_dir: Path) -> list[dict]:
    procs = [
        subprocess.Popen(
            [sys.executable, "-m", "folith.cli", *args],
            cwd=str(ROOT), env=_env(data_dir), stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, encoding="utf-8")
        for args in commands
    ]
    outputs = []
    for proc in procs:
        out, err = proc.communicate(timeout=30)
        assert proc.returncode == 0, (out, err)
        outputs.append(json.loads(out))
    return outputs


def test_two_processes_import_glossary_and_tm_without_losing_entries(
        isolated, tmp_path):
    pid = _project("并发导入")
    first_csv = _csv(tmp_path / "first.csv", "Source,Target\nOne,一\nTwo,二\n")
    second_csv = _csv(tmp_path / "second.csv", "Source,Target\nThree,三\nFour,四\n")
    results = _run_parallel([
        ["glossary", "import", str(first_csv), "--project", pid,
         "--target-lang", "简体中文", "--apply", "--json"],
        ["glossary", "import", str(second_csv), "--project", pid,
         "--target-lang", "简体中文", "--apply", "--json"],
    ], isolated)
    assert all(item["applied"] for item in results)
    sources = {row["source"] for row in core.load_project(pid)["glossary"]}
    assert {"One", "Two", "Three", "Four"} <= sources

    first_tmx = _tmx(tmp_path / "first.tmx", [("First source.", "第一句。")])
    second_tmx = _tmx(tmp_path / "second.tmx", [("Second source.", "第二句。")])
    results = _run_parallel([
        ["tm", "import", str(first_tmx), "--project", pid,
         "--target-lang", "简体中文", "--apply", "--json"],
        ["tm", "import", str(second_tmx), "--project", pid,
         "--target-lang", "简体中文", "--apply", "--json"],
    ], isolated)
    assert all(item["applied"] for item in results)
    tm = core.load_tm(pid)
    sources = {core.tm_unscope_key(key)[1] for key in tm}
    assert {"First source.", "Second source."} <= sources


def test_tm_duplicate_reimport_succeeds_with_added_zero_and_conflicts_keep_local(
        isolated, tmp_path):
    pid = _project("记忆导入")
    path = _tmx(tmp_path / "memory.tmx", [
        ("Alpha sentence.", "甲句。"),
        ("Beta sentence.", "乙句。"),
    ])
    first = asset_import.apply_tm(path, project_id=pid, target_lang="简体中文",
                                  apply=True)
    assert first["added"] == 2 and first["applied"] is True
    tm_path = core.tm_path(pid)
    before = tm_path.read_bytes()
    again = asset_import.apply_tm(path, project_id=pid, target_lang="简体中文",
                                  apply=True)
    assert again["applied"] is True
    assert again["ok"] is True
    assert again["changed"] is False and again["written"] == 0
    assert again["counts"]["added"] == 0 and again["counts"]["skipped"] == 2
    assert tm_path.read_bytes() == before

    conflict_file = _tmx(tmp_path / "conflict.tmx", [
        ("Alpha sentence.", "另一句。"),
        ("Gamma sentence.", "丙句。"),
    ])
    mixed = asset_import.apply_tm(conflict_file, project_id=pid,
                                  target_lang="简体中文", apply=True)
    assert mixed["counts"]["added"] == 1
    assert mixed["counts"]["conflicts"] == 1
    stored = core.load_tm(pid)
    alpha_key = core.tm_scope_key("简体中文", "Alpha sentence.")
    assert stored[alpha_key]["target"] == "甲句。"
    assert stored[core.tm_scope_key("简体中文", "Gamma sentence.")]["target"] == "丙句。"


def test_apply_tm_never_overwrites_concurrent_user_confirmed_translation(
        isolated, tmp_path, monkeypatch):
    pid = _project("时序项目")
    path = _tmx(tmp_path / "race.tmx", [("Race source.", "导入译文。")])
    key = core.tm_scope_key("简体中文", "Race source.")
    real_preview = asset_import.preview_tm
    fired = []

    def racing_preview(file_arg, **kwargs):
        result = real_preview(file_arg, **kwargs)
        if not fired:
            fired.append(True)
            # Another writer commits a user-confirmed translation after the
            # preview read the old (empty) memory but before apply writes.
            current = core.load_tm(pid)
            current[key] = core.tm_record("用户确认译文。", "简体中文")
            core.save_tm(current, pid)
        return result

    monkeypatch.setattr(asset_import, "preview_tm", racing_preview)
    result = asset_import.apply_tm(path, project_id=pid, target_lang="简体中文",
                                   apply=True)
    assert result["applied"] is True
    assert result["written"] == 0 and result["changed"] is False
    assert result["counts"]["added"] == 0
    assert result["counts"]["conflicts"] == 1
    assert result["conflict_details"][-1]["local"] == "用户确认译文。"
    assert result["conflict_details"][-1]["incoming"] == "导入译文。"
    assert core.load_tm(pid)[key]["target"] == "用户确认译文。"

    # Same-target race lands in skipped (not conflict) and is still not lost.
    same_path = _tmx(tmp_path / "same-race.tmx", [("Same race.", "相同译文。")])
    same_key = core.tm_scope_key("简体中文", "Same race.")
    fired.clear()

    def same_racing_preview(file_arg, **kwargs):
        result = real_preview(file_arg, **kwargs)
        if not fired:
            fired.append(True)
            current = core.load_tm(pid)
            current[same_key] = core.tm_record("相同译文。", "简体中文")
            core.save_tm(current, pid)
        return result

    monkeypatch.setattr(asset_import, "preview_tm", same_racing_preview)
    same = asset_import.apply_tm(same_path, project_id=pid,
                                 target_lang="简体中文", apply=True)
    assert same["written"] == 0 and same["counts"]["added"] == 0
    assert same["counts"]["skipped"] == 1 and same["counts"]["conflicts"] == 0
    assert core.load_tm(pid)[same_key]["target"] == "相同译文。"

    # A different key committed in the gap must be preserved while our own
    # missing key is appended.
    other_key = core.tm_scope_key("简体中文", "Other writer.")
    own_path = _tmx(tmp_path / "own.tmx", [("Own new.", "自己的译文。")])
    own_key = core.tm_scope_key("简体中文", "Own new.")
    fired.clear()

    def other_racing_preview(file_arg, **kwargs):
        result = real_preview(file_arg, **kwargs)
        if not fired:
            fired.append(True)
            current = core.load_tm(pid)
            current[other_key] = core.tm_record("别的译文。", "简体中文")
            core.save_tm(current, pid)
        return result

    monkeypatch.setattr(asset_import, "preview_tm", other_racing_preview)
    own = asset_import.apply_tm(own_path, project_id=pid,
                                target_lang="简体中文", apply=True)
    assert own["written"] == 1
    assert own["counts"]["added"] == 1
    stored = core.load_tm(pid)
    assert stored[other_key]["target"] == "别的译文。"
    assert stored[own_key]["target"] == "自己的译文。"


def test_alias_and_forbidden_splitting_keeps_slash_and_comma_in_aliases(
        isolated, tmp_path):
    pid = _project("别名拆分")
    path = _csv(tmp_path / "aliases.csv", (
        "Source,Target,SourceAliases,Forbidden\n"
        "Router,路由器,\"TCP/IP; Smith, John\",\"禁用/词|别, 其他；第三\"\n"))
    result = asset_import.apply_glossary(path, project_id=pid,
                                         target_lang="简体中文", apply=True)
    assert result["counts"]["added"] == 1
    entry = core.load_project(pid)["glossary"][0]
    assert entry["source_aliases"] == ["TCP/IP", "Smith, John"]
    assert entry["forbidden"] == ["禁用/词|别", "其他", "第三"]


def test_style_default_keeps_existing_and_replace_backs_up_old(isolated,
                                                               tmp_path):
    pid = _project("风格导入")
    project_style_assets.save(pid, {
        "register": "口语。", "banned_words": ["进行"],
    })
    style = _style_md(tmp_path / "style.md", (
        "# 项目风格指南\n\n"
        "## 语域\n正式、克制。\n\n"
        "## 人称\n第三人称。\n\n"
        "## 禁用词\n- 进行\n- 一个\n"))
    before = _snapshot(isolated)
    preview = asset_import.apply_style(style, project_id=pid)
    assert preview["dry_run"] is True
    assert preview["counts"] == {
        "total": 4, "added": 2, "conflicts": 1, "skipped": 1, "rejected": 0}
    assert _snapshot(isolated) == before

    merged = asset_import.apply_style(style, project_id=pid, apply=True)
    assert merged["applied"] is True and merged["changed"] is True
    assert merged["counts"] == preview["counts"]
    assert merged["backup_path"] is None
    guide = project_style_assets.load(pid)
    assert guide["register"] == "口语。"          # existing not overwritten
    assert guide["person"] == "第三人称。"        # additive new field
    assert guide["banned_words"] == ["进行", "一个"]
    assert cli_project_queries.style_show_view(
        isolated, project=pid)["guide"]["person"] == "第三人称。"

    after_merge = _snapshot(isolated)
    again = asset_import.apply_style(style, project_id=pid, apply=True)
    assert again["changed"] is False and again["written"] == 0
    assert _snapshot(isolated) == after_merge

    preview_replace = asset_import.apply_style(
        style, project_id=pid, replace=True)
    assert preview_replace["dry_run"] is True
    assert preview_replace["backup_path"] is None
    assert _snapshot(isolated) == after_merge

    old_guide = project_style_assets.load(pid)
    replaced = asset_import.apply_style(style, project_id=pid, apply=True,
                                        replace=True)
    assert replaced["applied"] is True and replaced["replaced"] is True
    assert replaced["changed"] is True
    assert "backup" not in replaced and "backup_file" not in replaced
    backup = Path(replaced["backup_path"])
    assert backup.is_file()
    assert json.loads(backup.read_text(encoding="utf-8")) == old_guide
    new_guide = project_style_assets.load(pid)
    assert new_guide["register"] == "正式、克制。"
    assert new_guide["banned_words"] == ["进行", "一个"]


def test_style_replace_save_failure_keeps_old_guide(isolated, tmp_path,
                                                    monkeypatch):
    pid = _project("风格失败")
    project_style_assets.save(pid, {"register": "旧语域。"})
    style = _style_md(tmp_path / "style.md",
                      "# 项目风格指南\n\n## 语域\n新语域。\n")

    def fail_save(*_args, **_kwargs):
        raise OSError("simulated power loss")

    real_save = core.save_project
    monkeypatch.setattr(core, "save_project", fail_save)
    with pytest.raises(OSError, match="simulated power loss"):
        asset_import.apply_style(style, project_id=pid, apply=True, replace=True)
    monkeypatch.setattr(core, "save_project", real_save)
    assert project_style_assets.load(pid)["register"] == "旧语域。"


def test_cli_import_preview_apply_errors_and_query_visibility(isolated,
                                                             tmp_path):
    pid = _project("CLI 导入")
    csv_path = _csv(tmp_path / "cli-terms.csv",
                    "Source,Target,Status,Forbidden,SourceAliases\n"
                    "CLI,命令行,provisional,命令,cli\n")
    before = _snapshot(isolated)
    preview = _run_cli([
        "glossary", "import", str(csv_path), "--project", pid,
        "--target", "简体中文", "--json",
    ], isolated)
    # argparse accepts duplicate aliases; --target is the existing alias.
    assert preview.returncode == 0, (preview.stdout, preview.stderr)
    payload = _json(preview)
    assert payload["command"] == "glossary" and payload["action"] == "import"
    assert payload["dry_run"] is True and payload["applied"] is False
    assert payload["counts"]["added"] == 1
    assert _snapshot(isolated) == before
    human = _run_cli([
        "glossary", "import", str(csv_path), "--project", pid,
        "--target-lang", "简体中文",
    ], isolated)
    assert human.returncode == 0, (human.stdout, human.stderr)
    assert "预览" in human.stdout and "未写入" in human.stdout
    assert "加上 --apply 才写入" in human.stdout
    assert "去掉 --apply" not in human.stdout
    assert _snapshot(isolated) == before

    applied = _run_cli([
        "glossary", "import", "--file", str(csv_path), "--project", pid,
        "--target-lang", "简体中文", "--apply", "--json",
    ], isolated)
    assert applied.returncode == 0, (applied.stdout, applied.stderr)
    result = _json(applied)
    assert result["applied"] is True and result["written"] == 1
    assert result["counts"]["added"] == 1
    listed = _run_cli(["glossary", "list", "--project", pid, "--json"], isolated)
    assert listed.returncode == 0, listed.stderr
    rows = {row["source"]: row for row in _json(listed)["entries"]}
    assert rows["CLI"]["target"] == "命令行"
    assert rows["CLI"]["forbidden"] == ["命令"]
    assert rows["CLI"]["source_aliases"] == ["cli"]

    tmx_path = _tmx(tmp_path / "cli.tmx", [("Cli source.", "命令行来源。")])
    tm_result = _run_cli([
        "tm", "import", str(tmx_path), "--project", pid,
        "--target-lang", "简体中文", "--apply", "--json",
    ], isolated)
    assert tm_result.returncode == 0, (tm_result.stdout, tm_result.stderr)
    tm_payload = _json(tm_result)
    assert tm_payload["applied"] is True and tm_payload["added"] == 1
    searched = _run_cli([
        "tm", "search", "--project", pid, "--query", "Cli source.", "--json",
    ], isolated)
    assert searched.returncode == 0, searched.stderr
    assert any(row["target"] == "命令行来源。"
               for row in _json(searched)["results"])

    style_path = _style_md(tmp_path / "cli-style.md",
                           "# 项目风格指南\n\n## 语域\n简洁。\n")
    style_result = _run_cli([
        "style", "import", str(style_path), "--project", pid,
        "--apply", "--json",
    ], isolated)
    assert style_result.returncode == 0, (style_result.stdout, style_result.stderr)
    assert _json(style_result)["applied"] is True
    human_style = _run_cli([
        "style", "import", str(style_path), "--project", pid,
        "--apply", "--json",
    ], isolated)
    assert _json(human_style)["counts"]["added"] == 0
    shown = _run_cli(["style", "show", "--project", pid, "--json"], isolated)
    assert shown.returncode == 0, shown.stderr
    assert _json(shown)["style_guide"]["register"] == "简洁。"

    missing_project = _run_cli([
        "glossary", "import", str(csv_path), "--project", "missing-project",
        "--json",
    ], isolated)
    assert missing_project.returncode == 2
    assert _json(missing_project)["error"]["code"] == "project_not_found"
    missing_file = _run_cli([
        "glossary", "import", str(tmp_path / "missing.csv"), "--project", pid,
        "--json",
    ], isolated)
    assert missing_file.returncode == 2
    assert _json(missing_file)["error"]["code"] == "invalid_source"
    no_project = _run_cli([
        "glossary", "import", str(csv_path), "--json",
    ], isolated)
    assert no_project.returncode == 2
    assert _json(no_project)["error"]["code"] == "invalid_arguments"
    for bad_args in (
        ["glossary", "import", "--input", str(csv_path), "--project", pid, "--json"],
        ["style", "import", str(style_path), "--project", pid,
         "--replace-style", "--json"],
        ["style", "import", str(style_path), "--project", pid,
         "--replace-existing", "--json"],
    ):
        rejected = _run_cli(bad_args, isolated)
        assert rejected.returncode == 2, (bad_args, rejected.stdout, rejected.stderr)
        assert _json(rejected)["error"]["code"] == "invalid_arguments"
    schema = _json(_run_cli(["schema", "--json"], isolated))
    by_name = {row["name"]: row for row in schema["commands"]}
    glossary_args = [arg["name"] for arg in by_name["glossary"]["arguments"]]
    style_args = [arg["name"] for arg in by_name["style"]["arguments"]]
    assert "--input" not in glossary_args and "--file" in glossary_args
    assert "--replace" in style_args
    assert "--replace-style" not in style_args and "--replace-existing" not in style_args
    # TM import can target the global/system memory without --project.
    global_tm = _tmx(tmp_path / "global.tmx", [("Global source.", "全局来源。")])
    global_result = _run_cli([
        "tm", "import", str(global_tm), "--target-lang", "简体中文",
        "--apply", "--json",
    ], isolated)
    assert global_result.returncode == 0, (global_result.stdout, global_result.stderr)
    assert _json(global_result)["applied"] is True
    assert any(core.tm_unscope_key(key)[1] == "Global source."
               for key in core.load_tm(None))


def test_glossary_and_tbx_aliases_are_preserved(isolated, tmp_path):
    pid = _project("TBX 导入")
    path = _tbx(tmp_path / "terms.tbx", [("Alpha", "阿尔法")])
    result = asset_import.apply_glossary(path, project_id=pid,
                                         target_lang="简体中文", apply=True)
    assert result["counts"]["added"] == 1
    entry = core.load_project(pid)["glossary"][0]
    assert entry["source"] == "Alpha" and entry["target"] == "阿尔法"
    assert entry["source_aliases"] == ["Alpha alias"]
    assert entry["status"] == "provisional"
