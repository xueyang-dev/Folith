"""#479/OC-279: whole-book consistency report (pure, CLI, operations)."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

import core
from folith import consistency_report
from folith import models
from folith.application import operations, workspace
from folith.entity_registry import EntityRegistry
from folith.storage import job_repository as repo

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
from cli_contract_test import _assert_matches_schema  # noqa: E402
from folith.cli.schema import COMMANDS  # noqa: E402

STAMP = "2026-12-20T00:00:00+00:00"


def _entry(source, target, *, entry_id="term-1", forbidden=()):
    return models.normalize_glossary_entry({
        "id": entry_id, "source": source, "target": target,
        "preferred": target, "status": "locked", "behavior": "translate",
        "scope": "document", "forbidden": list(forbidden),
    })


def _conflict_state():
    registry = EntityRegistry()
    registry.observe("Mara", "马拉", segment_id=1, entity_type="person")
    registry.observe("Mara", "玛拉", segment_id=2, entity_type="person")
    registry.lock("Mara", "玛拉", entity_type="person")
    pairs = [
        {"source": "The iGhetti arrived.", "target": "iGhetti在黎明时到达。"},
        {"source": "Mara greeted the iGhetti.", "target": "马拉向伊盖蒂人问好。"},
        {"source": "Mara left the iGhetti.", "target": "玛拉离开伊盖蒂人。"},
        {"source": "The iGhetti sang.", "target": "iGhetti唱起歌来。",
         "human_edited": True, "target_provenance": "human_edit"},
    ]
    findings = [
        {"type": "glossary", "severity": "blocking",
         "kind": "glossary_source_leak",
         "category": "terminology_consistency",
         "entry_id": "term-ighetti", "segment_index": 0,
         "source_span": "iGhetti", "target_span": "iGhetti",
         "preferred_target": "伊盖蒂人", "reason": "锁定术语残留原文",
         "explanation": "术语表要求使用首选译名「伊盖蒂人」。"},
        {"type": "glossary", "severity": "blocking",
         "kind": "glossary_source_conflict",
         "category": "terminology_consistency",
         "entry_id": "term-ghost", "segment_index": 1,
         "source_span": "Ghost", "target_span": "鬼",
         "preferred_target": "幽灵", "reason": "未解决的术语冲突",
         "explanation": "术语表中缺少可回修条目。"},
        {"type": "glossary", "severity": "informational",
         "category": "terminology_consistency",
         "entry_id": "term-note", "segment_index": 2,
         "source_span": "Note", "preferred_target": "注记",
         "reason": "提示级记录", "explanation": "仅供参考。"},
    ]
    state = {
        "paras": [pair["source"] for pair in pairs],
        "pairs": pairs,
        "glossary": [_entry("iGhetti", "伊盖蒂人", entry_id="term-ighetti")],
        "entity_registry": registry.to_list(),
        "findings": findings,
        "document_profile": {
            "sections": [
                {"section_id": "ch1", "start_segment": 0,
                 "end_segment": 1, "topic": "开篇"},
                {"section_id": "ch2", "start_segment": 2,
                 "end_segment": 3, "topic": "结尾"},
            ],
        },
    }
    return state


def _json_state(state):
    return json.dumps(state, ensure_ascii=False, sort_keys=True)


def test_report_aggregates_sorted_conflicts_with_locations_and_evidence(monkeypatch):
    state = _conflict_state()
    before = _json_state(state)

    def no_model(*_args, **_kwargs):
        raise AssertionError("consistency report must not call a model")

    monkeypatch.setattr(core, "call_llm", no_model)
    report = consistency_report.build_report(state, job_id="job-report")
    assert _json_state(state) == before, "building the report must stay read-only"
    assert report["document_type"] == "consistency_report"
    assert report["version"] == consistency_report.REPORT_VERSION
    assert report["job_id"] == "job-report"

    summary = report["summary"]
    assert summary["total_conflicts"] == 4
    assert summary["by_severity"] == {
        "blocking": 2, "actionable": 1, "informational": 1}
    assert summary["by_category"] == {"terminology": 3, "entity": 1}
    assert summary["repairable_conflicts"] == 2
    assert summary["unrepairable_conflicts"] == 2
    assert summary["segment_count"] == 4

    conflicts = report["conflicts"]
    # severity first (blocking -> actionable -> informational), then occurrence
    # count descending, then source name.
    assert [(item["severity"], item["occurrence_count"], item["source"])
            for item in conflicts] == [
        ("blocking", 2, "iGhetti"),
        ("blocking", 1, "Ghost"),
        ("actionable", 1, "Mara"),
        ("informational", 1, "Note"),
    ]

    ighetti = conflicts[0]
    assert ighetti["category"] == "terminology"
    assert ighetti["kind"] == "glossary_consistency"
    assert ighetti["preferred_target"] == "伊盖蒂人"
    assert ighetti["repair_available"] is True
    assert ighetti["repair_id"].startswith("cr-")
    assert ighetti["changes_count"] == 1
    assert ighetti["protected_count"] == 1
    assert ighetti["manual_count"] == 0
    assert ighetti["reason"] == "锁定术语残留原文"
    assert "伊盖蒂人" in ighetti["basis"]
    assert ighetti["finding_ids"]
    locations = ighetti["locations"]
    assert [row["segment_index"] for row in locations] == [0, 3]
    rewrite, protected = locations
    assert rewrite["segment_number"] == 1
    assert rewrite["segment_id"] == "seg-job-report-0000"
    assert rewrite["section_id"] == "ch1"
    assert rewrite["action"] == "rewrite"
    assert rewrite["before"] == "iGhetti在黎明时到达。"
    assert rewrite["after"] == "伊盖蒂人在黎明时到达。"
    assert rewrite["variants"] == ["iGhetti"]
    assert rewrite["reason"] == "锁定术语残留原文"
    assert protected["segment_number"] == 4
    assert protected["section_id"] == "ch2"
    assert protected["action"] == "protected"
    assert "人工" in protected["reason"]

    mara = conflicts[2]
    assert mara["category"] == "entity"
    assert mara["kind"] == "entity_conflict"
    assert mara["preferred_target"] == "玛拉"
    assert mara["observed_targets"] == ["马拉"]
    assert mara["repair_available"] is True
    assert mara["locations"][0]["action"] == "rewrite"
    assert mara["locations"][0]["after"] == "玛拉向伊盖蒂人问好。"
    assert mara["locations"][0]["reason"]

    ghost = conflicts[1]
    assert ghost["repair_available"] is False and ghost["repair_id"] == ""
    assert ghost["finding_ids"]
    assert ghost["locations"][0]["action"] == "finding"
    assert "缺少可回修条目" in ghost["basis"] or ghost["basis"]

    # Deterministic: same state produces byte-identical JSON and Markdown.
    assert consistency_report.render_json(report) == consistency_report.render_json(
        consistency_report.build_report(state, job_id="job-report"))
    markdown = consistency_report.render_markdown(report)
    assert markdown == consistency_report.render_markdown(report)
    assert markdown.startswith("# 全书一致性报告")
    assert "## 冲突（按严重度、出现次数排序）" in markdown
    assert markdown.index("「iGhetti」") < markdown.index("「Ghost」") \
        < markdown.index("「Mara」") < markdown.index("「Note」")
    assert "第 1 段 · ch1（开篇） [可统一]" in markdown
    assert "第 4 段 · ch2（结尾） [受保护，不自动修改]" in markdown
    assert "修改后：伊盖蒂人在黎明时到达。" in markdown
    assert "依据：" in markdown
    assert ighetti["repair_id"] in markdown
    assert json.loads(consistency_report.render_json(report)) == report


def test_report_keeps_manual_rows_and_handles_a_clean_book():
    manual_state = {
        "paras": ["Violet walks into the archive."],
        "pairs": [{"source": "Violet walks into the archive.",
                   "target": "她走进档案馆。"}],
        "glossary": [_entry("Violet", "维奥莱特", entry_id="term-violet")],
    }
    report = consistency_report.build_report(manual_state)
    assert report["summary"]["total_conflicts"] == 1
    conflict = report["conflicts"][0]
    assert conflict["repair_available"] is True
    assert conflict["changes_count"] == 0
    assert conflict["manual_count"] == 1
    assert conflict["locations"][0]["action"] == "manual"
    assert "人工确认" in conflict["locations"][0]["reason"]
    assert "需人工确认 1 段" in consistency_report.render_markdown(report)

    clean = {
        "paras": ["Hello."],
        "pairs": [{"source": "Hello.", "target": "你好。"}],
    }
    empty = consistency_report.build_report(clean)
    assert empty["conflicts"] == []
    assert empty["summary"]["total_conflicts"] == 0
    assert "未发现跨章节的术语或实体名冲突" in consistency_report.render_markdown(empty)


def test_export_writes_only_the_selected_markdown_or_json_path(tmp_path):
    report = consistency_report.build_report(_conflict_state(), job_id="job-export")
    md_path = tmp_path / "chosen" / "report.md"
    json_path = tmp_path / "chosen" / "report.json"
    md_path.parent.mkdir()
    before = sorted(path.relative_to(tmp_path).as_posix()
                    for path in tmp_path.rglob("*"))
    written_md = consistency_report.export_report(report, md_path)
    written_json = consistency_report.export_report(report, json_path)
    assert written_md == str(md_path)
    assert written_json == str(json_path)
    assert sorted(path.relative_to(tmp_path).as_posix()
                  for path in tmp_path.rglob("*")) == sorted(
        before + ["chosen/report.md", "chosen/report.json"])
    assert md_path.read_text(encoding="utf-8") == consistency_report.render_markdown(report)
    assert json_path.read_text(encoding="utf-8") == consistency_report.render_json(report)
    assert b"\r\n" not in md_path.read_bytes() and b"\r\n" not in json_path.read_bytes()
    # Explicit format overrides the suffix and unsupported formats write nothing.
    override = tmp_path / "chosen" / "override.md"
    consistency_report.export_report(report, override, format="json")
    assert json.loads(override.read_text(encoding="utf-8"))["document_type"] == \
        "consistency_report"
    with pytest.raises(ValueError, match="不支持的导出格式"):
        consistency_report.export_report(report, tmp_path / "chosen" / "bad.txt",
                                         format="pdf")
    assert not (tmp_path / "chosen" / "bad.txt").exists()


@pytest.fixture()
def outputs(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setattr(core, "OUTPUT_DIR", data_dir)
    repo.invalidate_cache()
    yield data_dir
    repo.invalidate_cache()


def _save_report_job(job_id="report-cli"):
    state = core.new_job_state("book.docx")
    state.update({
        "project_id": "proj-report", "target_lang": "简体中文",
        "created_at": STAMP, "updated_at": STAMP,
        "p1_done": True, "p2_done": True,
        **_conflict_state(),
    })
    core.save_job_state(job_id, state)
    return job_id


def _tree(root: Path) -> dict[str, str]:
    out = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if rel == ".locks" or rel.startswith(".locks/"):
            continue
        out[rel] = "dir" if path.is_dir() else hashlib.sha256(path.read_bytes()).hexdigest()
    return out


def _env(data_dir: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT) + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["FOLITH_DESKTOP_DATA_DIR"] = str(data_dir)
    env.pop("FOLITH_OUTPUT_DIR", None)
    return env


def test_cli_consistency_is_read_only_and_exports_explicit_paths(outputs, tmp_path):
    job_id = _save_report_job()
    before = _tree(outputs)
    result = subprocess.run(
        [sys.executable, "-m", "folith.cli", "consistency", job_id, "--json",
         "--data-dir", str(outputs)],
        cwd=str(ROOT), env=_env(outputs), capture_output=True, text=True,
        encoding="utf-8", check=False)
    assert result.returncode == 0, (result.stdout, result.stderr)
    payload = json.loads(result.stdout.strip())
    assert payload["command"] == "consistency"
    assert payload["schema_version"] == 1
    _assert_matches_schema(payload, COMMANDS["consistency"]["result_schema"])
    assert payload["count"] == 4
    assert payload["exported_path"] == ""
    assert [item["source"] for item in payload["report"]["conflicts"]] == [
        "iGhetti", "Ghost", "Mara", "Note"]
    assert _tree(outputs) == before, "read-only report must not write the data dir"

    human = subprocess.run(
        [sys.executable, "-m", "folith.cli", "consistency", job_id,
         "--data-dir", str(outputs)],
        cwd=str(ROOT), env=_env(outputs), capture_output=True, text=True,
        encoding="utf-8", check=False)
    assert human.returncode == 0, (human.stdout, human.stderr)
    assert human.stdout.startswith("# 全书一致性报告")
    assert "第 1 段 · ch1（开篇） [可统一]" in human.stdout

    export_dir = tmp_path / "user-selected"
    export_dir.mkdir()
    md_path = export_dir / "consistency.md"
    md = subprocess.run(
        [sys.executable, "-m", "folith.cli", "consistency", job_id,
         "--output", str(md_path), "--json", "--data-dir", str(outputs)],
        cwd=str(ROOT), env=_env(outputs), capture_output=True, text=True,
        encoding="utf-8", check=False)
    assert md.returncode == 0, (md.stdout, md.stderr)
    md_payload = json.loads(md.stdout.strip())
    _assert_matches_schema(md_payload, COMMANDS["consistency"]["result_schema"])
    assert md_payload["export_format"] == "md"
    assert md_payload["exported_path"] == str(md_path.resolve())
    assert md_path.read_text(encoding="utf-8").startswith("# 全书一致性报告")

    json_path = export_dir / "consistency.json"
    exported = subprocess.run(
        [sys.executable, "-m", "folith.cli", "consistency", job_id,
         "--output", str(json_path), "--format", "json", "--json",
         "--data-dir", str(outputs)],
        cwd=str(ROOT), env=_env(outputs), capture_output=True, text=True,
        encoding="utf-8", check=False)
    assert exported.returncode == 0, (exported.stdout, exported.stderr)
    exported_payload = json.loads(exported.stdout.strip())
    assert exported_payload["export_format"] == "json"
    assert json.loads(json_path.read_text(encoding="utf-8"))[
        "document_type"] == "consistency_report"
    assert sorted(path.name for path in export_dir.iterdir()) == [
        "consistency.json", "consistency.md"]
    assert _tree(outputs) == before, "explicit export writes only the chosen path"

    bad = subprocess.run(
        [sys.executable, "-m", "folith.cli", "consistency", job_id,
         "--output", str(export_dir / "bad.txt"), "--format", "pdf", "--json",
         "--data-dir", str(outputs)],
        cwd=str(ROOT), env=_env(outputs), capture_output=True, text=True,
        encoding="utf-8", check=False)
    assert bad.returncode == 2
    assert json.loads(bad.stdout.strip())["error"]["code"] == "invalid_arguments"
    assert not (export_dir / "bad.txt").exists()


def test_workspace_and_operations_expose_read_only_report(outputs, monkeypatch):
    job_id = _save_report_job("report-workspace")
    calls = []

    def spy(operation_job_id="", state=None, *, source=operations.SOURCE_GUI):
        calls.append((operation_job_id, source))
        return {"document_type": "consistency_report", "conflicts": []}

    monkeypatch.setattr(operations, "consistency_report", spy)
    assert workspace.consistency_report_view(job_id) == {
        "document_type": "consistency_report", "conflicts": []}
    assert calls == [(job_id, operations.SOURCE_GUI)]

    exported = Path(core.OUTPUT_DIR) / "selected.md"
    result = workspace.export_consistency_report(
        job_id, str(exported), format="md",
        report={"document_type": "consistency_report", "version": 1,
                "job_id": job_id, "summary": {}, "conflicts": []})
    assert result == str(exported)
    assert exported.read_text(encoding="utf-8").startswith("# 全书一致性报告")


def test_report_generation_scales_to_ten_thousand_segments():
    count = 10_000
    pairs = [
        {"source": f"The iGhetti met Mara at dawn {index}.",
         "target": f"iGhetti见到马拉，天亮了。{index}"}
        for index in range(count)
    ]
    state = {
        "paras": [pair["source"] for pair in pairs],
        "pairs": pairs,
        "glossary": [_entry("iGhetti", "伊盖蒂人", entry_id="term-ighetti")],
        "document_profile": {"sections": [
            {"section_id": f"ch{index + 1}",
             "start_segment": index * 1000,
             "end_segment": index * 1000 + 999,
             "topic": f"第 {index + 1} 章"}
            for index in range(10)
        ]},
    }
    started = time.perf_counter()
    report = consistency_report.build_report(state, job_id="job-10k")
    elapsed = time.perf_counter() - started
    assert report["summary"]["segment_count"] == count
    assert report["summary"]["total_conflicts"] == 1
    conflict = report["conflicts"][0]
    assert conflict["occurrence_count"] == count
    assert len(conflict["locations"]) == count
    assert conflict["locations"][0]["section_id"] == "ch1"
    assert conflict["locations"][-1]["section_id"] == "ch10"
    assert elapsed < 15.0, f"10k-segment deterministic report took {elapsed:.2f}s"
