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
from folith.engine import glossary_checks, migration_report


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
    assert results["xlsx"]["has_issues"] is False
    assert results["csv"]["has_issues"] is False
    assert results["tbx"]["has_issues"] is False
    assert results["md"]["has_issues"] is True  # register conflict
    for label in ("xlsx_bad", "csv_bad", "tbx_bad", "tmx_bad", "md_bad"):
        assert results[label]["counts"]["rejected"] >= 1, label
        assert results[label]["has_issues"] is True, label
        # Parseable files stay ok=true even when entries are rejected; only
        # the malformed XML sample fails to parse.
        assert results[label]["ok"] is (label != "tmx_bad"), label
        first = results[label]["rejected_details"][0]
        assert first["location"]["path"].endswith((
            ".xlsx" if label.startswith("xlsx") else
            ".csv" if label.startswith("csv") else
            ".tbx" if label.startswith("tbx") else
            ".tmx" if label.startswith("tmx") else ".md"))
        assert first["location"]["line"] >= 1
    assert results["md"]["rejected"] == 0
    assert results["md"]["added"] == 1  # person is added; register conflicts
    assert results["md"]["conflicts"] == 1
    assert results["md"]["conflict_details"][0]["location"]["line"] >= 1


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
        "total": 5, "added": 1, "conflicts": 2,
        "skipped": 1, "rejected": 1}
    assert preview["conflict_details"][0]["source"] == "Alpha"
    assert preview["conflict_details"][0]["location"]["line"] == 2
    assert preview["conflict_details"][0]["local"] == "阿尔法"
    assert preview["conflict_details"][0]["incoming"] == "阿尔法2"
    duplicate_conflict = preview["conflict_details"][1]
    assert duplicate_conflict["source"] == "Beta"
    assert duplicate_conflict["local"] == "贝塔"
    assert duplicate_conflict["incoming"] == "别的"
    assert duplicate_conflict["location"]["line"] == 5
    assert duplicate_conflict["first_location"]["line"] == 4
    assert preview["skipped_details"][0]["location"]["line"] == 3
    assert preview["rejected_details"][0]["reason"] == "missing_pair"
    assert preview["rejected_details"][0]["location"]["line"] == 6
    assert preview["added_entries"][0]["location"]["line"] == 4
    assert preview["added_entries"][0]["entry"]["source"] == "Beta"
    assert preview["conflicts"] == 2 and preview["skipped"] == 1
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
    assert rejected["location"]["line"] == 3 and rejected["location"]["row"] == 3
    # The third data row (Excel row 4) is an added entry; status stays
    # provisional in the displayed entry, not silently locked.
    added_by_source = {row["source"]: row for row in preview["added_entries"]}
    assert added_by_source["Three"]["location"]["line"] == 4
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
    assert reasons["language_mismatch"]["location"]["line"] == 6
    assert reasons["missing_pair"]["location"]["line"] == 10
    assert tbx_preview["added_entries"][0]["location"]["line"] == 2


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
    assert conflict["location"]["line"] == 5  # second <tu> in generated file
    rejected_reasons = {item["reason"]: item
                        for item in preview["rejected_details"]}
    assert rejected_reasons["ineligible"]["location"]["line"] == 6
    assert rejected_reasons["missing_pair"]["location"]["line"] == 7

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
    assert preview["ok"] is True and preview["has_issues"] is True
    assert preview["rejected_details"][0]["reason"] == "language_mismatch"
    assert preview["rejected_details"][0]["location"]["line"] >= 1
    broken = isolated / "broken.tmx"
    broken.write_text("<tmx><body><tu>", encoding="utf-8")
    before = _snapshot(isolated)
    bad = asset_import.preview_tm(broken, target_lang="简体中文")
    assert bad["rejected"] == 1
    assert bad["ok"] is False and bad["has_issues"] is True
    assert bad["rejected_details"][0]["reason"] == "parse_error"
    assert bad["rejected_details"][0]["location"]["line"] >= 1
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
    assert preview["conflict_details"][0]["location"]["line"] == 3
    assert preview["added_entries"][0]["location"]["line"] == 6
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
    assert bad["location"]["line"] == 6

    plain = _style_md(isolated / "plain.md", "just some prose\n")
    plain_preview = asset_import.preview_style(plain, project_id=pid)
    assert plain_preview["rejected"] == 1
    assert plain_preview["rejected_details"][0]["reason"] == \
        "no_recognized_sections"
    assert plain_preview["rejected_details"][0]["location"]["line"] == 1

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
    result = asset_import.preview_import(
        csv_path, project_id=project["project_id"], target_lang="简体中文")
    assert result["counts"]["added"] == 1
    for removed in ("preview_asset_import", "asset_import_preview",
                    "preview_asset", "preview"):
        assert not hasattr(asset_import, removed)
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


def test_duplicate_glossary_source_same_target_skipped_different_target_conflicts(
        isolated):
    project = core.create_project("重复术语项目", target_lang="简体中文")
    same = isolated / "same.csv"
    same.write_text("Source,Target\nCrew,机组\nCrew,机组\n", encoding="utf-8")
    same_preview = asset_import.preview_glossary(
        same, project_id=project["project_id"], target_lang="简体中文")
    assert same_preview["ok"] is True and same_preview["has_issues"] is False
    assert same_preview["counts"] == {
        "total": 2, "added": 1, "conflicts": 0, "skipped": 1, "rejected": 0}
    assert same_preview["skipped_details"][0]["reason"] == "duplicate_source"
    assert same_preview["skipped_details"][0]["location"]["line"] == 3
    real_same = workspace.import_wizard_run(
        same, project_id=project["project_id"], target_lang="简体中文")
    assert real_same["store"]["written"] == 1
    assert real_same["store"]["skipped_existing"] == 1
    assert same_preview["skipped"] == \
        real_same["report"]["counts"]["skipped_conflict"] == 1

    project2 = core.create_project("重复冲突项目", target_lang="简体中文")
    diff = isolated / "diff.csv"
    diff.write_text("Source,Target\nCrew,机组\nCrew,船员\n", encoding="utf-8")
    preview = asset_import.preview_glossary(
        diff, project_id=project2["project_id"], target_lang="简体中文")
    assert preview["ok"] is True and preview["has_issues"] is True
    assert preview["counts"] == {
        "total": 2, "added": 1, "conflicts": 1, "skipped": 0, "rejected": 0}
    conflict = preview["conflict_details"][0]
    assert conflict["source"] == "Crew"
    assert conflict["local"] == "机组" and conflict["incoming"] == "船员"
    assert conflict["location"]["line"] == 3
    assert conflict["first_location"]["line"] == 2
    # Confirmed real C3 behaviour: the wizard writes the first occurrence and
    # silently skips the second (counted skipped_conflict), so the preview's
    # conflict classification intentionally differs and is left for C3.
    real_diff = workspace.import_wizard_run(
        diff, project_id=project2["project_id"], target_lang="简体中文")
    assert real_diff["store"]["written"] == 1
    assert real_diff["store"]["skipped_existing"] == 1
    assert real_diff["report"]["counts"]["skipped_conflict"] == 1
    terms = core.load_project(project2["project_id"])["glossary"]
    assert [(item["source"], item["target"]) for item in terms] == [("Crew", "机组")]


def test_tmx_reimport_same_target_is_skipped_not_conflict(isolated):
    path = isolated / "repeat.tmx"
    path.write_bytes(_tmx_bytes([_tu("Alpha", "阿尔法"), _tu("Beta", "贝塔")]))
    first = core.import_tmx(
        io.BytesIO(path.read_bytes()), target_lang="简体中文", report=True)
    assert first["added"] == 2

    preview = asset_import.preview_tm(path, target_lang="简体中文")
    assert preview["ok"] is True and preview["has_issues"] is False
    assert preview["counts"] == {
        "total": 2, "added": 0, "conflicts": 0, "skipped": 2, "rejected": 0}
    assert {row["source"] for row in preview["skipped_details"]} == {"Alpha", "Beta"}
    assert all(row["reason"] == "already_exists"
               for row in preview["skipped_details"])
    assert [row["location"]["line"] for row in preview["skipped_details"]] == [4, 5]
    assert preview["report_counts"]["skipped_conflict"] == 2
    with pytest.raises(migration_report.ImportReportError) as real_again:
        core.import_tmx(io.BytesIO(path.read_bytes()),
                        target_lang="简体中文", report=True)
    assert preview["report_counts"] == real_again.value.report["counts"]

    different = isolated / "different.tmx"
    different.write_bytes(_tmx_bytes([
        _tu("Alpha", "另一译名"), _tu("Beta", "贝塔")]))
    mixed = asset_import.preview_tm(different, target_lang="简体中文")
    assert mixed["ok"] is True and mixed["has_issues"] is True
    assert mixed["counts"] == {
        "total": 2, "added": 0, "conflicts": 1, "skipped": 1, "rejected": 0}
    conflict = mixed["conflict_details"][0]
    assert conflict["source"] == "Alpha"
    assert conflict["local"] == "阿尔法" and conflict["incoming"] == "另一译名"
    assert conflict["location"]["line"] == 4
    assert mixed["skipped_details"][0]["source"] == "Beta"
    assert mixed["skipped_details"][0]["reason"] == "already_exists"
    assert mixed["skipped_details"][0]["location"]["line"] == 5
    assert mixed["report_counts"]["skipped_conflict"] == 2


def test_ok_means_parsed_and_has_issues_flags_problems(isolated):
    good = isolated / "good.csv"
    good.write_text("Source,Target\nCrew,机组\n", encoding="utf-8")
    good_preview = asset_import.preview_glossary(good, target_lang="简体中文")
    assert good_preview["ok"] is True and good_preview["has_issues"] is False

    missing = isolated / "missing.csv"
    missing.write_text("Source,Target\nCrew,\n", encoding="utf-8")
    missing_preview = asset_import.preview_glossary(missing, target_lang="简体中文")
    assert missing_preview["ok"] is True and missing_preview["has_issues"] is True

    empty = isolated / "empty.csv"
    empty.write_bytes(b"")
    empty_preview = asset_import.preview_glossary(empty, target_lang="简体中文")
    assert empty_preview["ok"] is False and empty_preview["has_issues"] is True


def test_tmx_line_numbers_ignore_decoy_tags_in_comments_and_cdata(isolated):
    commented = isolated / "comments.tmx"
    commented.write_text("\n".join([
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<tmx version="1.4">',
        '  <!-- <tu>comment decoy</tu> -->',
        '  <header srclang="en"/>',
        '  <body>',
        '    <!-- another <tu> decoy -->',
        '    ' + _tu("Alpha", "阿尔法"),
        '    <!-- decoy <tu> between -->',
        '    ',
        '    <!-- decoy <tu> again -->',
        '    ' + _tu("Beta", "贝塔"),
        '  </body>',
        '</tmx>',
        '',
    ]), encoding="utf-8")
    comment_preview = asset_import.preview_tm(
        commented, target_lang="简体中文")
    assert [row["location"]["line"]
            for row in comment_preview["added_entries"]] == [7, 11]

    cdata = isolated / "cdata.tmx"
    cdata.write_text("\n".join([
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<tmx version="1.4">',
        '  <header srclang="en"/>',
        '  <body>',
        '    <tu><tuv xml:lang="en"><seg><![CDATA[Use <tu> literally]]></seg>'
        '</tuv><tuv xml:lang="zh-CN"><seg>使用标签</seg></tuv></tu>',
        '    ' + _tu("Second", "第二"),
        '  </body>',
        '</tmx>',
        '',
    ]), encoding="utf-8")
    cdata_preview = asset_import.preview_tm(cdata, target_lang="简体中文")
    assert [row["location"]["line"]
            for row in cdata_preview["added_entries"]] == [5, 6]


def test_tmx_and_tbx_utf16_line_numbers_and_tbx_comments_cdata(isolated):
    tmx = isolated / "utf16.tmx"
    tmx.write_bytes("\n".join([
        '<?xml version="1.0" encoding="UTF-16"?>',
        '<tmx version="1.4">',
        '  <header srclang="en"/>',
        '  <body>',
        '    ' + _tu("Alpha", "阿尔法"),
        '    ' + _tu("Beta", "贝塔"),
        '  </body>',
        '</tmx>',
        '',
    ]).encode("utf-16"))
    tmx_preview = asset_import.preview_tm(tmx, target_lang="简体中文")
    assert [row["location"]["line"]
            for row in tmx_preview["added_entries"]] == [5, 6]

    tbx = isolated / "utf16.tbx"
    tbx.write_bytes("\n".join([
        '<?xml version="1.0" encoding="UTF-16"?>',
        '<martif type="TBX" xml:lang="en"><text><body>',
        '<!-- <termEntry> decoy -->',
        '<termEntry id="a"><langSet xml:lang="en"><term>'
        '<![CDATA[Good <termEntry>]]></term></langSet>'
        '<langSet xml:lang="zh-CN"><term>好</term></langSet></termEntry>',
        '<termEntry id="b"><langSet xml:lang="en"><term>Wrong</term>'
        '</langSet></termEntry>',
        '</body></text></martif>',
        '',
    ]).encode("utf-16"))
    tbx_preview = asset_import.preview_glossary(
        tbx, target_lang="简体中文")
    assert tbx_preview["ok"] is True and tbx_preview["has_issues"] is True
    assert tbx_preview["added_entries"][0]["location"]["line"] == 4
    assert tbx_preview["rejected_details"][0]["reason"] == "missing_pair"
    assert tbx_preview["rejected_details"][0]["location"]["line"] == 5


def test_xml_line_tracking_work_is_linear_in_entry_count(isolated, monkeypatch):
    original = asset_import._LineTrackingTreeBuilder.start
    counts = {"starts": 0}

    def counted(self, tag, attrs):
        counts["starts"] += 1
        return original(self, tag, attrs)

    monkeypatch.setattr(asset_import._LineTrackingTreeBuilder, "start", counted)

    def parse_n(count):
        counts["starts"] = 0
        path = isolated / f"linear-{count}.tmx"
        path.write_bytes(_tmx_bytes([
            _tu(f"Source {index}", f"译文 {index}")
            for index in range(count)]))
        preview = asset_import.preview_tm(path, target_lang="简体中文")
        assert preview["ok"] is True and preview["added"] == count
        return counts["starts"]

    base = parse_n(0)
    small = parse_n(50)
    large = parse_n(200)
    assert small > base
    # Four times the entries -> exactly four times the start-tag work.
    assert large - base == 4 * (small - base)


def test_xml_previews_keep_defusedxml_entity_protection(isolated):
    tmx = isolated / "entity.tmx"
    tmx.write_text(
        '<?xml version="1.0"?>'
        '<!DOCTYPE tmx [<!ENTITY bomb "boom">]>'
        '<tmx version="1.4"><header srclang="en"/><body>'
        '<tu><tuv xml:lang="en"><seg>&bomb;</seg></tuv>'
        '<tuv xml:lang="zh-CN"><seg>爆炸</seg></tuv></tu>'
        '</body></tmx>', encoding="utf-8")
    tmx_preview = asset_import.preview_tm(tmx, target_lang="简体中文")
    assert tmx_preview["ok"] is False and tmx_preview["has_issues"] is True
    assert tmx_preview["rejected_details"][0]["reason"] == "parse_error"

    tbx = isolated / "entity.tbx"
    tbx.write_text(
        '<?xml version="1.0"?>'
        '<!DOCTYPE martif [<!ENTITY bomb "boom">]>'
        '<martif type="TBX" xml:lang="en"><text><body>'
        '<termEntry id="a"><langSet xml:lang="en"><term>&bomb;</term></langSet>'
        '<langSet xml:lang="zh-CN"><term>爆炸</term></langSet></termEntry>'
        '</body></text></martif>', encoding="utf-8")
    tbx_preview = asset_import.preview_glossary(
        tbx, target_lang="简体中文")
    assert tbx_preview["ok"] is False and tbx_preview["has_issues"] is True
    assert tbx_preview["rejected_details"][0]["reason"] == "parse_error"


def test_file_size_is_checked_before_reading_and_style_has_limit(
        isolated, monkeypatch):
    term_path = isolated / "big.csv"
    term_path.write_bytes(b"Source,Target\nA,B\n")
    style_path = isolated / "big.md"
    style_path.write_bytes(b"# Title\n\n## Register\nformal and long\n")
    monkeypatch.setattr(asset_import, "MAX_TERMBASE_BYTES", 8)
    monkeypatch.setattr(asset_import, "MAX_STYLE_BYTES", 8)
    reads = []
    original = Path.read_bytes

    def tracked(self):
        reads.append(self)
        if self in {term_path, style_path}:
            raise AssertionError("oversized file must not be read")
        return original(self)

    monkeypatch.setattr(Path, "read_bytes", tracked)
    with pytest.raises(ValueError):
        asset_import.preview_import(term_path)
    with pytest.raises(ValueError):
        asset_import.preview_import(style_path)
    assert term_path not in reads and style_path not in reads


def test_removed_aliases_and_redundant_fields_are_absent(isolated):
    path = isolated / "normal.csv"
    path.write_text("Source,Target\nCrew,机组\nCrew,船员\n", encoding="utf-8")
    preview = asset_import.preview_import(path, target_lang="简体中文")
    for removed in ("summary", "conflicts_detail", "skipped_detail",
                    "rejected_detail"):
        assert removed not in preview
    for removed in ("preview_asset_import", "asset_import_preview",
                    "preview_asset", "preview"):
        assert not hasattr(asset_import, removed)
        assert removed not in asset_import.__all__
    assert not hasattr(glossary_checks, "plan_tmx_unit")
    detail = preview["conflict_details"][0]
    for forbidden in ("file", "path", "line", "row", "column",
                      "source_line", "source_row"):
        assert forbidden not in detail
    assert {"path", "name", "line", "row"} <= set(detail["location"])
