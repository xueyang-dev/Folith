"""#1062 C4: project asset export and round-trip (glossary/TM/style)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import core  # noqa: E402
from folith import assets, project_style_assets  # noqa: E402
from folith.application import asset_export, asset_import  # noqa: E402
from folith.engine import tm_persistence  # noqa: E402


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


def _project(name: str = "导出项目") -> str:
    project = core.create_project(name, source_lang="English",
                                  target_lang="简体中文")
    return project["project_id"]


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


def _seed_glossary(pid: str) -> None:
    project = core.load_project(pid)
    project["glossary"] = [
        {
            "source": "Router", "target": "路由器", "preferred": "路由器",
            "proposed_target": "路由器", "behavior": "translate",
            "status": "locked", "forbidden": ["禁用/词|别", "其他"],
            "domain": "网络", "scope": "project", "note": "网络设备",
            "source_aliases": ["TCP/IP", "Smith, John"],
            "confidence": 0.9, "occurrences": [0, 2],
            "evidence": [{"evidence_type": "user", "source_name": "审校",
                          "note": "确认", "quote": "", "url": "",
                          "confidence": 1.0}],
        },
        {
            "source": "Keep Source", "target": "Keep Source",
            "preferred": "Keep Source", "behavior": "preserve",
            "status": "provisional", "scope": "project",
        },
    ]
    core.save_project(project)


def test_glossary_export_xlsx_roundtrip_and_unsupported_fields(isolated,
                                                                tmp_path):
    pid = _project("术语导出")
    _seed_glossary(pid)
    out = tmp_path / "glossary.xlsx"
    result = asset_export.export_glossary(
        project_id=pid, output=str(out), format="xlsx", data_dir=isolated)
    assert out.is_file() and out.stat().st_size > 0
    assert result["kind"] == "glossary" and result["format"] == "xlsx"
    assert result["count"] == 2 and result["exported"] is True
    assert result["path"] == str(out)
    assert "evidence" in result["unsupported_fields"]
    assert "occurrences" in result["unsupported_fields"]
    assert "confidence" in result["unsupported_fields"]
    assert result["omitted_fields"] == result["unsupported_fields"]
    assert result["warnings"]

    target_pid = _project("术语导入新项目")
    applied = asset_import.apply_glossary(
        out, project_id=target_pid, target_lang="简体中文", apply=True)
    assert applied["counts"]["added"] == 2
    entries = {entry["source"]: entry
               for entry in core.load_project(target_pid)["glossary"]}
    router = entries["Router"]
    assert router["target"] == "路由器" and router["preferred"] == "路由器"
    assert router["status"] == "locked" and router["behavior"] == "translate"
    assert router["forbidden"] == ["禁用/词|别", "其他"]
    assert router["source_aliases"] == ["TCP/IP", "Smith, John"]
    assert router["domain"] == "网络" and router["note"] == "网络设备"
    assert entries["Keep Source"]["behavior"] == "preserve"
    assert entries["Keep Source"]["status"] == "provisional"


def test_glossary_export_tbx_roundtrip_preserves_aliases_and_forbidden(
        isolated, tmp_path):
    pid = _project("TBX 导出")
    _seed_glossary(pid)
    out = tmp_path / "glossary.tbx"
    result = asset_export.export_glossary(
        project_id=pid, output=str(out), format="tbx", data_dir=isolated)
    assert result["format"] == "tbx" and result["count"] == 2
    xml = out.read_bytes()
    assert assets.validate_tbx(xml, expected_entries=2) == []
    text = xml.decode("utf-8")
    assert 'xml:lang="en"' in text and 'xml:lang="zh-CN"' in text
    assert "TCP/IP" in text and "Smith, John" in text
    assert "禁用/词|别" in text and "其他" in text
    root = ET.fromstring(xml)
    term_entry = root.find(".//termEntry")
    source_lang_set = next(
        item for item in term_entry.findall("langSet")
        if item.get("{http://www.w3.org/XML/1998/namespace}lang") == "en")
    tigs = source_lang_set.findall("tig")
    assert [tig.find("term").text for tig in tigs] == [
        "Router", "TCP/IP", "Smith, John"]
    assert all(len(tig.findall("term")) == 1 for tig in tigs)

    target_pid = _project("TBX 导入新项目")
    applied = asset_import.apply_glossary(
        out, project_id=target_pid, target_lang="简体中文", apply=True)
    assert applied["counts"]["added"] == 2
    entries = {entry["source"]: entry
               for entry in core.load_project(target_pid)["glossary"]}
    router = entries["Router"]
    assert router["target"] == "路由器"
    assert router["forbidden"] == ["禁用/词|别", "其他"]
    assert router["source_aliases"] == ["TCP/IP", "Smith, John"]
    assert router["status"] == "locked"
    assert router["domain"] == "网络" and router["note"] == "网络设备"
    kept = entries["Keep Source"]
    assert kept["behavior"] == "preserve"
    assert kept["status"] == "provisional"
    assert "evidence" in result["unsupported_fields"]


def test_tm_export_tmx_uses_language_tag_and_roundtrips_language(isolated,
                                                                 tmp_path):
    pid = _project("记忆导出")
    tm = {}
    core.tm_put(tm, "Hello world.", "你好世界。", "简体中文")
    core.tm_put(tm, "Second sentence.", "第二句。", "简体中文")
    key = next(iter(tm))
    tm[key]["source"] = "unit-test"
    tm[key]["ctx_prev"] = "previous fingerprint"
    core.save_tm(tm, pid)
    out = tmp_path / "memory.tmx"
    result = asset_export.export_tm(
        project_id=pid, output=str(out), format="tmx", data_dir=isolated)
    assert result["count"] == 2 and result["format"] == "tmx"
    assert "source" in result["unsupported_fields"]
    assert "ctx_prev" in result["unsupported_fields"]
    xml = out.read_bytes()
    assert assets.validate_tmx(xml, expected_tus=2) == []
    text = xml.decode("utf-8")
    assert 'xml:lang="zh-CN"' in text and 'srclang="en"' in text

    target_pid = _project("记忆导入新项目")
    applied = asset_import.apply_tm(
        out, project_id=target_pid, target_lang="简体中文", apply=True)
    assert applied["counts"]["added"] == 2
    imported = core.load_tm(target_pid)
    zh, _index = core.tm_lookup(imported, "Hello world.",
                                target_lang="简体中文")
    assert zh and zh["target"] == "你好世界。"
    assert zh["target_lang"] == "简体中文"
    assert all(record.get("target_lang") == "简体中文"
               for record in imported.values())


def test_style_export_markdown_roundtrip_and_refuses_overwrite(isolated,
                                                               tmp_path):
    pid = _project("风格导出")
    project_style_assets.save(pid, {
        "register": "正式、克制。", "person": "第三人称。",
        "banned_words": ["进行", "一个"], "free_notes": "保留注释。",
    })
    project = core.load_project(pid)
    project["style_rules"] = [{"rule": "保持简洁", "status": "confirmed"}]
    core.save_project(project)
    out = tmp_path / "style.md"
    result = asset_export.export_style(
        project_id=pid, output=str(out), format="markdown", data_dir=isolated)
    assert result["count"] >= 4
    assert "style_rules" in result["unsupported_fields"]
    text = out.read_text(encoding="utf-8")
    assert "## 语域" in text and "正式、克制。" in text
    assert "- 进行" in text and "- 一个" in text
    before = out.read_bytes()

    with pytest.raises(Exception) as excinfo:
        asset_export.export_style(
            project_id=pid, output=str(out), data_dir=isolated)
    assert getattr(excinfo.value, "code", "") == "export_not_ready"
    assert out.read_bytes() == before

    target_pid = _project("风格导入新项目")
    applied = asset_import.apply_style(out, project_id=target_pid, apply=True)
    assert applied["applied"] is True
    guide = core.load_project(target_pid)["style_guide"]
    assert guide["register"] == "正式、克制。"
    assert guide["person"] == "第三人称。"
    assert guide["banned_words"] == ["进行", "一个"]
    assert guide["free_notes"] == "保留注释。"


def test_style_export_markdown_path_for_ui_overwrites_existing(isolated,
                                                              tmp_path):
    pid = _project("界面风格导出")
    out = tmp_path / "style.md"
    out.write_text("旧内容", encoding="utf-8")
    project_style_assets.save(pid, {"register": "新语域。"})
    text = project_style_assets.export_markdown_path(pid, str(out))
    assert out.read_text(encoding="utf-8") == text
    assert "新语域。" in out.read_text(encoding="utf-8")
    assert "旧内容" not in out.read_text(encoding="utf-8")


def test_style_cli_export_refuses_existing_and_keeps_content(isolated,
                                                            tmp_path):
    pid = _project("CLI 风格覆盖")
    project_style_assets.save(pid, {"register": "新语域。"})
    out = tmp_path / "existing.md"
    out.write_bytes(b"keep this content\n")
    result = _run_cli([
        "style", "export", "--project", pid, "--output", str(out), "--json",
    ], isolated)
    assert result.returncode == 5
    assert _json(result)["error"]["code"] == "export_not_ready"
    assert out.read_bytes() == b"keep this content\n"


def test_tbx_status_aggregation_matches_existing_parser(isolated, tmp_path):
    from folith.engine import glossary_checks

    def _tbx(statuses):
        tigs = "".join(
            f"<tig><term>目标</term><termNote type=\"termStatus\">{value}"
            "</termNote></tig>" for value in statuses)
        return (
            "<?xml version=\"1.0\" encoding=\"UTF-8\"?>"
            "<martif type=\"TBX\" xml:lang=\"en\"><text><body>"
            "<termEntry id=\"e1\">"
            "<langSet xml:lang=\"en\"><tig><term>Source</term>"
            "<termNote type=\"termStatus\">provisional</termNote></tig></langSet>"
            f"<langSet xml:lang=\"zh-CN\">{tigs}</langSet>"
            "</termEntry></body></text></martif>"
        )

    cases = {
        "locked-first": ("locked", "provisional"),
        "approved": ("approved", "provisional"),
        "confirmed": ("confirmed", "provisional"),
    }
    for name, statuses in cases.items():
        xml = _tbx(statuses)
        root = ET.fromstring(xml)
        term_entry = next(
            node for node in root.iter() if node.tag == "termEntry")
        assert glossary_checks._tbx_entry_status(term_entry) == "locked"
        path = tmp_path / f"{name}.tbx"
        path.write_bytes(xml.encode("utf-8"))
        preview = asset_import.preview_glossary(
            path, target_lang="简体中文")
        assert preview["counts"]["added"] == 1
        entry = preview["added_entries"][0]["entry"]
        assert entry["status"] == "locked"


def test_cli_asset_export_actions_schema_and_errors(isolated, tmp_path):
    pid = _project("CLI 导出")
    _seed_glossary(pid)
    tm = {}
    core.tm_put(tm, "Cli source.", "命令行来源。", "简体中文")
    core.save_tm(tm, pid)
    project_style_assets.save(pid, {"register": "简洁。"})

    glossary_out = tmp_path / "cli-terms.xlsx"
    result = _run_cli([
        "glossary", "export", "--project", pid, "--output", str(glossary_out),
        "--format", "xlsx", "--json",
    ], isolated)
    assert result.returncode == 0, (result.stdout, result.stderr)
    payload = _json(result)
    assert payload["command"] == "glossary" and payload["action"] == "export"
    assert payload["format"] == "xlsx" and payload["count"] == 2
    assert "unsupported_fields" in payload and glossary_out.is_file()

    conflicting_output = _run_cli([
        "glossary", "export", str(tmp_path / "one.xlsx"), "--project", pid,
        "--output", str(tmp_path / "two.xlsx"), "--json",
    ], isolated)
    assert conflicting_output.returncode == 2
    assert _json(conflicting_output)["error"]["code"] == "invalid_arguments"

    tbx_out = tmp_path / "cli-terms.tbx"
    tbx_result = _run_cli([
        "glossary", "export", str(tbx_out), "--project", pid,
        "--format", "tbx", "--json",
    ], isolated)
    assert tbx_result.returncode == 0, (tbx_result.stdout, tbx_result.stderr)
    assert _json(tbx_result)["format"] == "tbx" and tbx_out.is_file()

    tm_out = tmp_path / "cli-memory.tmx"
    tm_result = _run_cli([
        "tm", "export", "--project", pid, "--output", str(tm_out), "--json",
    ], isolated)
    assert tm_result.returncode == 0, (tm_result.stdout, tm_result.stderr)
    tm_payload = _json(tm_result)
    assert tm_payload["command"] == "tm" and tm_payload["action"] == "export"
    assert tm_payload["format"] == "tmx" and tm_out.is_file()

    style_out = tmp_path / "cli-style.md"
    style_result = _run_cli([
        "style", "export", "--project", pid, "--output", str(style_out), "--json",
    ], isolated)
    assert style_result.returncode == 0, (style_result.stdout, style_result.stderr)
    style_payload = _json(style_result)
    assert style_payload["command"] == "style"
    assert style_payload["action"] == "export" and style_out.is_file()

    # Existing files are never overwritten.
    before = style_out.read_bytes()
    conflict = _run_cli([
        "style", "export", "--project", pid, "--output", str(style_out), "--json",
    ], isolated)
    assert conflict.returncode == 5
    assert _json(conflict)["error"]["code"] == "export_not_ready"
    assert style_out.read_bytes() == before

    missing_project = _run_cli([
        "glossary", "export", "--project", "missing", "--output",
        str(tmp_path / "x.xlsx"), "--json",
    ], isolated)
    assert missing_project.returncode == 2
    assert _json(missing_project)["error"]["code"] == "project_not_found"
    missing_output = _run_cli([
        "glossary", "export", "--project", pid, "--json",
    ], isolated)
    assert missing_output.returncode == 2
    assert _json(missing_output)["error"]["code"] == "invalid_arguments"
    bad_format = _run_cli([
        "glossary", "export", "--project", pid, "--output",
        str(tmp_path / "x.csv"), "--format", "csv", "--json",
    ], isolated)
    assert bad_format.returncode == 2
    assert _json(bad_format)["error"]["code"] == "invalid_arguments"

    schema = _json(_run_cli(["schema", "--json"], isolated))
    by_name = {row["name"]: row for row in schema["commands"]}
    for command in ("glossary", "tm", "style"):
        names = [arg["name"] for arg in by_name[command]["arguments"]]
        assert "--output" in names and "--format" in names
    props = by_name["glossary"]["result_schema"]["properties"]
    assert "unsupported_fields" in props and "output" in props


def test_unused_tm_alias_was_removed():
    assert not hasattr(tm_persistence, "add_tm_entries")
