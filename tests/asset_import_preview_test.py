"""#1062 C1: read-only asset import previews with classified counts/locations."""
from __future__ import annotations

import hashlib
import io
from pathlib import Path

import pandas as pd
import pytest

import core
from folith import project_style_assets
from folith.application import asset_import, workspace


@pytest.fixture()
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    core.reset_tm_dir_cache()
    try:
        yield tmp_path
    finally:
        core.reset_tm_dir_cache()


def _snapshot(root: Path) -> dict:
    """Every directory and every file's bytes hash under *root*."""
    entries: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if path.is_dir():
            entries[rel + "/"] = "dir"
        else:
            entries[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
    return entries


def _csv(path: Path, header: list[str], rows: list[list[str]]) -> Path:
    lines = [",".join(header)]
    lines.extend(",".join(row) for row in rows)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _xlsx(path: Path, header: list[str], rows: list[list[object]]) -> Path:
    pd.DataFrame(rows, columns=header).to_excel(path, index=False)
    return path


def _tbx(path: Path, entries: list[str], *, target: str = "zh-CN") -> Path:
    body = []
    for entry in entries:
        body.append(
            "<termEntry id=\"e\">"
            "<langSet xml:lang=\"en\"><term>" + entry + "</term></langSet>"
            f"<langSet xml:lang=\"{target}\"><term>译文</term></langSet>"
            "</termEntry>")
    path.write_text(
        "<?xml version=\"1.0\" encoding=\"UTF-8\"?>"
        "<martif type=\"TBX\" xml:lang=\"en\"><text><body>"
        + "".join(body) + "</body></text></martif>",
        encoding="utf-8")
    return path


def _tmx_bytes(items: list[str], *, srclang: str = "en") -> bytes:
    return (
        "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n"
        f"<tmx version=\"1.4\"><header srclang=\"{srclang}\"/>\n"
        "<body>\n" + "\n".join(items) + "\n</body></tmx>\n"
    ).encode("utf-8")


def _tu(source: str, target: str, *, lang: str = "zh-CN",
        extra: str = "") -> str:
    return (
        f"<tu{extra}>"
        f"<tuv xml:lang=\"en\"><seg>{source}</seg></tuv>"
        f"<tuv xml:lang=\"{lang}\"><seg>{target}</seg></tuv>"
        "</tu>")


def _normal_tmx(path: Path) -> Path:
    items = [
        _tu("Alpha", "阿尔法"),
        "<tu><tuv xml:lang=\"en\"><seg>Beta</seg></tuv></tu>",
    ]
    path.write_bytes(_tmx_bytes(items))
    return path


def _error_tmx(path: Path) -> Path:
    path.write_text("<tmx><body><tu><tuv><seg>broken", encoding="utf-8")
    return path


def _style_md(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


def test_normal_and_error_samples_all_formats_are_zero_write(isolated):
    project = core.create_project("预览项目", target_lang="简体中文")
    pid = project["project_id"]
    core.set_project_term(pid, "Alpha", "阿尔法")
    tm = core.load_tm()
    tm[core.tm_scope_key("简体中文", "Alpha")] = core.tm_record("阿尔法", "简体中文")
    core.save_tm(tm)
    files = {
        "xlsx": _xlsx(isolated / "normal.xlsx", ["Source", "Target"],
                      [["Beta", "贝塔"]]),
        "xlsx_bad": _xlsx(isolated / "bad.xlsx", ["Source", "Target"],
                          [["MissingTarget", ""]]),
        "csv": _csv(isolated / "normal.csv", ["Source", "Target"],
                    [["Beta", "贝塔"]]),
        "csv_bad": _csv(isolated / "bad.csv", ["Source", "Target"],
                        [["MissingTarget", ""]]),
        "tbx": _tbx(isolated / "normal.tbx", ["Beta"]),
        "tbx_bad": _tbx(isolated / "bad.tbx", ["Beta"], target="zh-TW"),
        "tmx": _normal_tmx(isolated / "normal.tmx"),
        "tmx_bad": _error_tmx(isolated / "bad.tmx"),
        "md": _style_md(isolated / "normal.md",
                        "# 项目风格指南\n\n## 语域\n正式。\n\n## 人称\n第三人称。\n"),
        "md_bad": _style_md(isolated / "bad.md", "not a style guide\n"),
    }
    # Put the style files in a project with existing content for conflict path.
    core.save_project({
        **core.load_project(pid),
        "style_guide": {
            **project_style_assets.load(pid),
            "register": "口语。",
        },
    })
    before = _snapshot(isolated)
    results = {}
    for label, path in files.items():
        preview = asset_import.preview_import(
            path,
            project_id=pid if label.startswith(("xlsx", "csv", "tbx", "md")) else None,
            target_lang="简体中文")
        results[label] = preview
    assert _snapshot(isolated) == before, "preview must not write any byte"

    # Every format has a normal sample with added content and an error sample
    # with at least one rejected line carrying a source location.
    for label in ("xlsx", "csv", "tbx", "md"):
        assert results[label]["counts"]["added"] >= 1, label
        assert results[label]["counts"]["rejected"] == 0, label
        assert results[label]["ok"] is True, label
    for label in ("xlsx_bad", "csv_bad", "tbx_bad", "tmx_bad", "md_bad"):
        assert results[label]["counts"]["rejected"] >= 1, label
        assert results[label]["ok"] is False, label
        first = results[label]["rejected_details"][0]
        assert first["location"]["path"].endswith((
            ".xlsx" if label.startswith("xlsx") else
            ".csv" if label.startswith("csv") else
            ".tbx" if label.startswith("tbx") else
            ".tmx" if label.startswith("tmx") else ".md"))
        assert first["line"] >= 1
    assert results["md"]["rejected"] == 0
    assert results["md"]["added"] == 1  # person is added; register conflicts
    assert results["md"]["conflicts"] == 1
    assert results["md"]["conflict_details"][0]["line"] >= 1


def test_glossary_conflicts_skipped_rejected_and_locations(isolated):
    project = core.create_project("术语项目", target_lang="简体中文")
    pid = project["project_id"]
    core.set_project_term(pid, "Alpha", "阿尔法")
    core.set_project_term(pid, "Same", "同样")
    csv_path = isolated / "terms.csv"
    csv_path.write_text(
        "Source,Target\n"
        "Alpha,阿尔法2\n"       # line 2: conflict
        "Same,同样\n"           # line 3: skipped (same target)
        "Beta,贝塔\n"           # line 4: added
        "Beta,别的\n"           # line 5: duplicate source -> skipped
        "MissingTarget,\n",     # line 6: rejected
        encoding="utf-8")
    preview = asset_import.preview_glossary(
        csv_path, project_id=pid, target_lang="简体中文")
    assert preview["counts"] == {
        "total": 5, "added": 1, "conflicts": 1,
        "skipped": 2, "rejected": 1}
    assert preview["conflict_details"][0]["source"] == "Alpha"
    assert preview["conflict_details"][0]["line"] == 2
    assert preview["conflict_details"][0]["local"] == "阿尔法"
    assert preview["conflict_details"][0]["incoming"] == "阿尔法2"
    assert preview["skipped_details"][0]["line"] == 3
    assert preview["rejected_details"][0]["reason"] == "missing_pair"
    assert preview["rejected_details"][0]["line"] == 6
    assert preview["added_entries"][0]["line"] == 4
    assert preview["added_entries"][0]["entry"]["source"] == "Beta"
    assert preview["conflicts"] == 1 and preview["skipped"] == 2
    assert preview["issues"][0]["location"]["line"] == 2


def test_xlsx_and_tbx_locations_and_language_rejection(isolated):
    project = core.create_project("表格术语", target_lang="简体中文")
    pid = project["project_id"]
    xlsx_path = isolated / "terms.xlsx"
    _xlsx(xlsx_path, ["Source", "Target", "Status"], [
        ["One", "一", "locked"],
        ["Two", "", "locked"],
        ["Three", "三", ""],
    ])
    preview = asset_import.preview_glossary(
        xlsx_path, project_id=pid, target_lang="简体中文")
    assert preview["added"] == 2
    assert preview["rejected"] == 1
    rejected = preview["rejected_details"][0]
    assert rejected["reason"] == "missing_pair"
    assert rejected["line"] == 3 and rejected["row"] == 3
    # The third data row (Excel row 4) is an added entry; status stays
    # provisional in the displayed entry, not silently locked.
    added_by_source = {row["source"]: row for row in preview["added_entries"]}
    assert added_by_source["Three"]["line"] == 4
    assert added_by_source["Three"]["entry"]["status"] == "provisional"

    tbx_path = isolated / "terms.tbx"
    tbx_path.write_text(
        "<?xml version=\"1.0\" encoding=\"UTF-8\"?>"
        "<martif type=\"TBX\" xml:lang=\"en\"><text><body>\n"
        "<termEntry id=\"a\">\n"
        "  <langSet xml:lang=\"en\"><term>Good</term></langSet>\n"
        "  <langSet xml:lang=\"zh-CN\"><term>好</term></langSet>\n"
        "</termEntry>\n"
        "<termEntry id=\"b\">\n"
        "  <langSet xml:lang=\"en\"><term>Wrong</term></langSet>\n"
        "  <langSet xml:lang=\"zh-TW\"><term>錯</term></langSet>\n"
        "</termEntry>\n"
        "<termEntry id=\"c\">\n"
        "  <langSet xml:lang=\"en\"><term>Single</term></langSet>\n"
        "</termEntry>\n"
        "</body></text></martif>\n",
        encoding="utf-8")
    tbx_preview = asset_import.preview_glossary(
        tbx_path, project_id=pid, target_lang="简体中文")
    assert tbx_preview["added"] == 1
    assert tbx_preview["rejected"] == 2
    reasons = {row["reason"]: row for row in tbx_preview["rejected_details"]}
    assert reasons["language_mismatch"]["line"] == 6
    assert reasons["missing_pair"]["line"] == 10
    assert tbx_preview["added_entries"][0]["line"] == 2


def test_tmx_preview_counts_match_real_import_and_include_conflict_locations(
        isolated):
    tm = core.load_tm()
    tm[core.tm_scope_key("简体中文", "Existing entry")] = \
        core.tm_record("已有条目", "简体中文")
    core.save_tm(tm)
    path = isolated / "memory.tmx"
    items = [
        _tu("New entry", "新条目"),
        _tu("Existing entry", "冲突译文"),
        "<tu><tuv xml:lang=\"en\"><seg>###</seg></tuv>"
        "<tuv xml:lang=\"zh-CN\"><seg>装饰</seg></tuv></tu>",
        "<tu><tuv xml:lang=\"en\"><seg>Only source</seg></tuv></tu>",
    ]
    path.write_bytes(_tmx_bytes(items))
    before = _snapshot(isolated)
    preview = asset_import.preview_tm(
        path, target_lang="简体中文")
    assert _snapshot(isolated) == before
    assert preview["added"] == 1
    assert preview["conflicts"] == 1
    assert preview["rejected"] == 2
    assert preview["counts"]["total"] == 4
    conflict = preview["conflict_details"][0]
    assert conflict["source"] == "Existing entry"
    assert conflict["local"] == "已有条目"
    assert conflict["incoming"] == "冲突译文"
    assert conflict["line"] == 5  # second <tu> in the generated file
    rejected_reasons = {item["reason"]: item
                        for item in preview["rejected_details"]}
    assert rejected_reasons["ineligible"]["line"] == 6
    assert rejected_reasons["missing_pair"]["line"] == 7

    real = core.import_tmx(
        io.BytesIO(path.read_bytes()), target_lang="简体中文", report=True)
    report_counts = real["report"]["counts"]
    assert preview["added"] == report_counts["imported"] == real["added"]
    assert preview["conflicts"] == report_counts["skipped_conflict"]
    assert preview["rejected"] == (
        report_counts["skipped_ineligible"]
        + report_counts["skipped_unsupported_inline"]
        + report_counts["skipped_missing_pair"]
        + report_counts["skipped_language_mismatch"]
        + report_counts["skipped_language_unknown"])
    assert preview["counts"]["total"] == report_counts["total"]
    assert preview["legacy_skipped"] == real["skipped"]
    assert preview["equivalent_import"] == {
        "added": real["added"], "skipped": real["skipped"]}
    assert core.load_tm()[core.tm_scope_key("简体中文", "Existing entry")][
        "target"] == "已有条目"


def test_tmx_language_mismatch_and_parse_error_are_read_only(isolated):
    path = isolated / "mismatch.tmx"
    path.write_bytes(_tmx_bytes([_tu("A", "甲", lang="zh-TW")]))
    preview = asset_import.preview_tm(path, target_lang="简体中文")
    assert preview["rejected"] == 1
    assert preview["rejected_details"][0]["reason"] == "language_mismatch"
    assert preview["rejected_details"][0]["line"] >= 1
    broken = isolated / "broken.tmx"
    broken.write_text("<tmx><body><tu>", encoding="utf-8")
    before = _snapshot(isolated)
    bad = asset_import.preview_tm(broken, target_lang="简体中文")
    assert bad["rejected"] == 1
    assert bad["rejected_details"][0]["reason"] == "parse_error"
    assert bad["rejected_details"][0]["line"] >= 1
    assert _snapshot(isolated) == before
    assert core.load_tm() == {}


def test_termbase_preview_numbers_match_real_wizard_import(isolated):
    project = core.create_project("对照项目", target_lang="简体中文")
    pid = project["project_id"]
    csv_path = isolated / "terms.csv"
    csv_path.write_text(
        "Source,Target\nOne,一\nTwo,二\nBad,\n", encoding="utf-8")
    preview = asset_import.preview_glossary(
        csv_path, project_id=pid, target_lang="简体中文")
    assert preview["added"] == 2 and preview["rejected"] == 1
    real = workspace.import_wizard_run(
        csv_path, project_id=pid, target_lang="简体中文")
    assert preview["added"] == real["store"]["written"]
    assert preview["counts"]["total"] == real["report"]["counts"]["total"]
    assert preview["rejected"] == real["report"]["counts"]["skipped_missing_pair"]
    assert preview["conflicts"] == 0 and preview["skipped"] == 0

    project2 = core.create_project("TBX 对照", target_lang="简体中文")
    tbx_path = _tbx(isolated / "terms.tbx", ["One", "Two"])
    tbx_preview = asset_import.preview_glossary(
        tbx_path, project_id=project2["project_id"], target_lang="简体中文")
    tbx_real = workspace.import_wizard_run(
        tbx_path, project_id=project2["project_id"], target_lang="简体中文")
    assert tbx_preview["added"] == tbx_real["store"]["written"]
    assert tbx_preview["rejected"] == 0
    assert tbx_preview["counts"]["total"] == \
        tbx_real["report"]["counts"]["total"]


def test_style_preview_conflicts_skipped_added_rejected_and_real_import(
        isolated):
    project = core.create_project("风格项目", target_lang="简体中文")
    pid = project["project_id"]
    project_style_assets.save(pid, {
        "register": "口语。", "banned_words": ["进行"],
    })
    style_path = _style_md(
        isolated / "style.md",
        "# 项目风格指南\n\n"
        "## 语域\n正式、克制。\n\n"       # line 3 conflict
        "## 人称\n第三人称。\n\n"         # line 6 added
        "## 禁用词\n- 进行\n- 一个\n",    # line 9: skipped + added
    )
    before = _snapshot(isolated)
    preview = asset_import.preview_style(style_path, project_id=pid)
    assert _snapshot(isolated) == before
    assert preview["added"] == 2       # person + new banned word
    assert preview["conflicts"] == 1   # register differs
    assert preview["skipped"] == 1     # existing banned word
    assert preview["rejected"] == 0
    assert preview["conflict_details"][0]["field"] == "register"
    assert preview["conflict_details"][0]["line"] == 3
    assert preview["added_entries"][0]["line"] == 6
    assert preview["guide"]["register"] == "正式、克制。"

    # Unknown sections are reported with their source line; a plain-text file
    # with no recognised section is rejected with a location.
    unknown = _style_md(
        isolated / "unknown.md",
        "# 项目风格指南\n\n## 语域\n正式。\n\n## 未知章节\n内容。\n")
    unknown_preview = asset_import.preview_style(unknown, project_id=pid)
    assert unknown_preview["rejected"] == 1
    bad = unknown_preview["rejected_details"][0]
    assert bad["reason"] == "unrecognized_section"
    assert bad["line"] == 6

    plain = _style_md(isolated / "plain.md", "just some prose\n")
    plain_preview = asset_import.preview_style(plain, project_id=pid)
    assert plain_preview["rejected"] == 1
    assert plain_preview["rejected_details"][0]["reason"] == \
        "no_recognized_sections"
    assert plain_preview["rejected_details"][0]["line"] == 1

    # Fresh project: preview added count equals the number of populated
    # fields/words written by the real style importer.
    fresh = core.create_project("风格真导入", target_lang="简体中文")
    normal = _style_md(
        isolated / "normal.md",
        "# 项目风格指南\n\n## 语域\n正式。\n\n## 禁用词\n- 进行\n- 一个\n")
    fresh_preview = asset_import.preview_style(
        normal, project_id=fresh["project_id"])
    imported = project_style_assets.import_from_path(
        fresh["project_id"], str(normal))
    populated = sum(1 for key in ("register", "person", "punctuation",
                                  "numbers_units", "citation", "free_notes")
                    if imported["guide"].get(key))
    populated += len(imported["guide"].get("banned_words") or [])
    assert fresh_preview["added"] == populated
    assert fresh_preview["guide"] == imported["guide"]


def test_preview_entry_points_and_errors(isolated):
    project = core.create_project("入口项目", target_lang="简体中文")
    csv_path = _csv(isolated / "normal.csv", ["Source", "Target"], [["A", "甲"]])
    for func in (asset_import.preview_import,
                 asset_import.preview_asset_import,
                 asset_import.asset_import_preview,
                 asset_import.preview):
        result = func(csv_path, project_id=project["project_id"],
                      target_lang="简体中文")
        assert result["counts"]["added"] == 1
    with pytest.raises(ValueError):
        asset_import.preview_import(isolated / "normal.json")
    with pytest.raises(ValueError):
        asset_import.preview_import(csv_path, kind="tm")
    with pytest.raises(ValueError):
        asset_import.preview_import(csv_path, kind="unknown")
    with pytest.raises(FileNotFoundError):
        asset_import.preview_import(isolated / "missing.csv")
    with pytest.raises(ValueError):
        asset_import.preview_glossary(
            csv_path, project_id="missing-project", target_lang="简体中文")
