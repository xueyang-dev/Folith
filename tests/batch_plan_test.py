"""OC-374 / #1064: read-only ``folith batch plan`` preview."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from folith.cli.schema import COMMANDS  # noqa: E402
from folith.cli import entry, registry  # noqa: E402

SYNTHETIC_KEY = "SYNTHETIC-BATCH-KEY-7a3c9"
FAKE_SCRIPT = r'''
import sys
import core
import folith.application.cli_run as cli_run
from folith.cli import main

INCOMPLETE = "--incomplete" in sys.argv

def _mark(job_id, filename="book.txt"):
    st = core.load_job_state(job_id) or core.new_job_state(filename)
    st.update({
        "p1_done": True, "p2_done": not INCOMPLETE,
        "report_enabled": False, "enable_annotate": False,
        "target_lang": st.get("target_lang") or "English",
        "paras": ["Hello world.", "This is the second sentence."],
        "pairs": [{"source": "Hello world.", "target": "你好，世界。"},
                  {"source": "This is the second sentence.", "target": "这是第二句。"}],
        "pipeline_config": {
            "target_lang": st.get("target_lang") or "English",
            "auto_term": True, "enable_review": False,
            "strict_terminology_governance": False, "use_tm": True,
            "enable_understanding": True, "translation_concurrency": 4,
            "batch_size": 4, "max_batch_chars": 2400,
            "segmentation_mode": "sentence", "knowledge_feedback": True,
        },
    })
    core.save_job_state(job_id, st)
    try:
        (core.job_dir(job_id) / "runtime_state.json").unlink()
    except OSError:
        pass
    return True

def fake_start(job_id, values, **kwargs):
    kwargs_ok = dict(kwargs)
    return _mark(job_id, kwargs_ok.get("filename") or "book.txt")

if INCOMPLETE:
    sys.argv.remove("--incomplete")
cli_run.start_job = fake_start
sys.exit(main(sys.argv[1:]))
'''


def _env(data_dir: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT) + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["QT_QPA_PLATFORM"] = "offscreen"
    env["FOLITH_SKIP_ONBOARDING"] = "1"
    env["CI"] = "1"
    env["FOLITH_DESKTOP_DATA_DIR"] = str(data_dir)
    env.pop("FOLITH_OUTPUT_DIR", None)
    return env


def _run(args: list[str], *, data_dir: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, "-m", "folith.cli", *args],
                          cwd=str(ROOT), env=_env(data_dir),
                          capture_output=True, text=True, encoding="utf-8",
                          check=False)


def _run_stub(args: list[str], *, data_dir: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, "-c", FAKE_SCRIPT, *args],
                          cwd=str(ROOT), env=_env(data_dir),
                          capture_output=True, text=True, encoding="utf-8",
                          check=False)


def _json(result: subprocess.CompletedProcess[str]) -> dict:
    lines = result.stdout.splitlines()
    assert len(lines) == 1, (lines, result.stderr)
    payload = json.loads(lines[0])
    assert isinstance(payload, dict)
    return payload


def _write_provider(data_dir: Path) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "provider_config.json").write_text(json.dumps({
        "provider": "OpenAI", "model": "gpt-5", "api_key": SYNTHETIC_KEY,
        "base_url": "http://127.0.0.1:9/v1",
    }, ensure_ascii=False), encoding="utf-8")


def _tree_hash(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): (
            "dir" if path.is_dir() else hashlib.sha256(path.read_bytes()).hexdigest())
        for path in sorted(root.rglob("*"))
    }


def _item_by_name(payload: dict) -> dict[str, dict]:
    return {item["name"]: item for item in payload["files"]}


def _edit_text(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_batch_is_registered_and_schema_covers_args():
    assert registry.COMMAND_MODULES["batch"] == "folith.cli.batch_command"
    assert registry.REGISTERED_COMMANDS["batch"].COMMAND == COMMANDS["batch"]
    assert "batch" in entry.IMPLEMENTED_COMMANDS
    parsed = entry.build_parser().parse_args([
        "batch", "plan", "folder", "one.txt", "--target", "English",
        "--output", "out", "--json"])
    assert parsed.command == "batch" and parsed.action == "plan"
    assert parsed.paths == ["folder", "one.txt"]
    assert parsed.target == "English" and parsed.output == "out"
    arg_names = [arg["name"] for arg in COMMANDS["batch"]["arguments"]]
    assert "--target" in arg_names and "--output" in arg_names
    assert "--json" in arg_names and "--data-dir" in arg_names


def test_batch_plan_folder_lists_every_file_without_requests_or_writes(tmp_path):
    data_dir = tmp_path / "data"
    _write_provider(data_dir)
    folder = tmp_path / "混排 书稿"
    _edit_text(folder / "alpha.txt", "Hello world.\nSecond sentence.\n")
    _edit_text(folder / "alpha.md", "Different body.\nAnother sentence.\n")
    _edit_text(folder / "Café.txt", "Un accent texte.\n")
    _edit_text(folder / "Cafe.txt", "Sans accent texte.\n")
    _edit_text(folder / "same1.txt", "Identical body.\n")
    _edit_text(folder / "same2.txt", "Identical body.\n")
    _edit_text(folder / "broken.docx", "not a docx zip")
    (folder / "empty.txt").write_bytes(b"")
    (folder / "image.png").write_bytes(b"png bytes")
    output_root = tmp_path / "batch-out"
    before = _tree_hash(data_dir)

    result = _run(["batch", "plan", str(folder), "--target", "English",
                   "--output", str(output_root), "--json"], data_dir=data_dir)
    assert result.returncode == 0, (result.stdout, result.stderr)
    payload = _json(result)
    assert payload["schema_version"] == 1
    assert payload["command"] == "batch" and payload["action"] == "plan"
    assert payload["dry_run"] is True and payload["requests_sent"] == 0
    assert payload["target_lang"] == "English"
    assert payload["output_root"] == str(output_root.resolve())
    assert _tree_hash(data_dir) == before
    assert not output_root.exists(), "preview must not create output folders"
    assert SYNTHETIC_KEY not in result.stdout + result.stderr

    items = _item_by_name(payload)
    assert set(items) == {
        "alpha.txt", "alpha.md", "Café.txt", "Cafe.txt", "same1.txt",
        "same2.txt", "broken.docx", "empty.txt", "image.png",
    }
    assert items["broken.docx"]["status"] == "bad"
    assert items["broken.docx"]["status_label"] == "坏文件"
    assert items["broken.docx"]["reason"]
    assert items["empty.txt"]["status"] == "bad" and items["empty.txt"]["reason"]
    assert items["image.png"]["status"] == "bad"
    assert "暂不支持" in items["image.png"]["reason"]
    assert items["image.png"]["output_dir"] is None
    assert payload["counts"]["bad"] == 3
    assert payload["counts"]["new"] == 6
    assert payload["counts"]["total"] == 9

    # Same-name files (including case/accent variants) all translate/deliver
    # into distinct folders, never silently skipped.
    for name in ("alpha.txt", "alpha.md"):
        assert items[name]["status"] == "new"
        assert items[name]["output_dir"]
    alpha_dirs = sorted(Path(items[name]["output_dir"]).name
                        for name in ("alpha.txt", "alpha.md"))
    assert alpha_dirs == ["alpha", "alpha-2"]
    cafe_dirs = sorted(Path(items[name]["output_dir"]).name
                       for name in ("Café.txt", "Cafe.txt"))
    assert cafe_dirs == ["Cafe", "Cafe-2"]
    assert len({items[name]["output_dir"] for name in
                ("alpha.txt", "alpha.md", "Café.txt", "Cafe.txt")}) == 4
    assert len(payload["same_name_groups"]) == 2

    # Identical content shares one task id, is translated once and delivered
    # to both output folders; the preview says so.
    assert items["same1.txt"]["job_id"] == items["same2.txt"]["job_id"]
    assert items["same1.txt"]["status"] == items["same2.txt"]["status"] == "new"
    assert items["same1.txt"]["output_dir"] != items["same2.txt"]["output_dir"]
    assert len(payload["duplicate_content_groups"]) == 1
    group = payload["duplicate_content_groups"][0]
    assert group["translate_once"] is True
    assert set(group["files"]) == {items["same1.txt"]["path"], items["same2.txt"]["path"]}
    assert set(group["output_dirs"]) == {
        items["same1.txt"]["output_dir"], items["same2.txt"]["output_dir"]}
    assert "只译一次" in group["note"] and "2 处都交付" in group["note"]
    assert "只译一次" in items["same1.txt"]["note"]
    assert payload["counts"]["unique_jobs"] == 5
    assert payload["counts"]["duplicate_files"] == 1
    assert len(payload["jobs"]) == 5
    same_job = next(job for job in payload["jobs"]
                    if items["same1.txt"]["path"] in job["files"])
    assert len(same_job["files"]) == 2 and len(same_job["output_dirs"]) == 2

    for item in payload["files"]:
        if item["status"] == "new":
            assert item["plan"]["target_lang"] == "English"
            assert item["estimated_usage"]["segment_count"] >= 1
            assert item["estimated_usage"]["estimated_calls"] >= 1
            assert item["estimated_usage"]["estimated_tokens"] >= 1
            assert Path(item["output_dir"]).parent == output_root.resolve()
    # Totals count each unique translated task exactly once.
    assert payload["estimated_usage"]["estimated_calls"] > 0
    assert payload["estimated_calls"] == payload["estimated_usage"]["estimated_calls"]
    assert payload["estimated_tokens"] == payload["estimated_usage"]["estimated_tokens"]

    human = _run(["batch", "plan", str(folder), "--target", "English",
                  "--output", str(output_root)], data_dir=data_dir)
    assert human.returncode == 0, (human.stdout, human.stderr)
    for needle in ("新译", "坏文件", "只译一次", "输出目录", "预计用量", str(output_root.resolve())):
        assert needle in human.stdout
    assert _tree_hash(data_dir) == before
    assert not output_root.exists()


def test_batch_plan_classifies_completed_continue_and_explicit_list(tmp_path):
    data_dir = tmp_path / "data"
    _write_provider(data_dir)
    done = _edit_text(tmp_path / "done.txt", "Hello world.\nThis is the second sentence.\n")
    todo = _edit_text(tmp_path / "todo.txt", "Hello todo.\nThis is another sentence.\n")
    fresh = _edit_text(tmp_path / "fresh.txt", "Fresh content.\n")
    done_result = _run_stub(["run", str(done), "--target", "English", "--json"],
                            data_dir=data_dir)
    assert done_result.returncode == 0, (done_result.stdout, done_result.stderr)
    done_job = _json(done_result)["job_id"]
    todo_result = _run_stub(["run", str(todo), "--target", "English", "--incomplete",
                             "--json"], data_dir=data_dir)
    assert todo_result.returncode in (0, 3), (todo_result.stdout, todo_result.stderr)
    events = [json.loads(line) for line in todo_result.stderr.splitlines()
              if line.startswith("{")]
    todo_job = next(event["job_id"] for event in events if event.get("type") == "started")
    output_root = tmp_path / "explicit-out"
    before = _tree_hash(data_dir)

    result = _run(["batch", "plan", str(done), str(todo), str(fresh),
                   "--target", "English", "--output", str(output_root), "--json"],
                  data_dir=data_dir)
    assert result.returncode == 0, (result.stdout, result.stderr)
    payload = _json(result)
    items = _item_by_name(payload)
    assert items["done.txt"]["status"] == "completed"
    assert items["done.txt"]["status_label"] == "已完成"
    assert items["done.txt"]["action"] == "reuse"
    assert items["done.txt"]["job_id"] == done_job
    assert items["done.txt"]["will_call_model"] is False
    assert Path(items["done.txt"]["output_dir"]).name == "done"
    assert items["todo.txt"]["status"] == "continue"
    assert items["todo.txt"]["status_label"] == "续译"
    assert items["todo.txt"]["action"] == "continue"
    assert items["todo.txt"]["job_id"] == todo_job
    assert items["todo.txt"]["will_call_model"] is True
    assert items["fresh.txt"]["status"] == "new"
    assert items["fresh.txt"]["action"] == "new"
    assert items["fresh.txt"]["will_call_model"] is True
    assert payload["counts"] == {
        "total": 3, "new": 1, "continue": 1, "completed": 1, "bad": 0,
        "conflict": 0, "unique_jobs": 3, "duplicate_files": 0,
    }
    # Aggregate usage is only for work that will call the model.
    expected_calls = items["todo.txt"]["estimated_calls"] + items["fresh.txt"]["estimated_calls"]
    assert payload["estimated_usage"]["estimated_calls"] == expected_calls
    assert _tree_hash(data_dir) == before
    assert not output_root.exists()

    human = _run(["batch", "plan", str(done), str(todo), str(fresh),
                  "--target", "English", "--output", str(output_root)],
                 data_dir=data_dir)
    assert human.returncode == 0, (human.stdout, human.stderr)
    assert "已完成" in human.stdout and "续译" in human.stdout and "新译" in human.stdout
    assert _tree_hash(data_dir) == before


def test_batch_plan_validation_errors_are_structured_and_read_only(tmp_path):
    data_dir = tmp_path / "data"
    _write_provider(data_dir)
    book = _edit_text(tmp_path / "book.txt", "Hello.\n")
    before = _tree_hash(data_dir)

    for args, code in (
        (["batch", "plan", str(book), "--target", "English", "--json"], "invalid_arguments"),
        (["batch", "plan", "--target", "English", "--output", str(tmp_path / "out"),
          "--json"], "invalid_arguments"),
        (["batch", "plan", str(tmp_path / "missing.txt"), "--target", "English",
          "--output", str(tmp_path / "out"), "--json"], "invalid_source"),
    ):
        result = _run(args, data_dir=data_dir)
        assert result.returncode == 2, (args, result.stdout, result.stderr)
        error = _json(result)["error"]
        assert error["code"] == code
        assert error["hint"] and error["next_command"]
    assert _tree_hash(data_dir) == before

    missing_data = tmp_path / "no-such-data"
    result = _run(["batch", "plan", str(book), "--target", "English",
                   "--output", str(tmp_path / "out"), "--json",
                   "--data-dir", str(missing_data)], data_dir=missing_data)
    assert result.returncode == 2
    assert _json(result)["error"]["code"] == "data_dir_unusable"
    assert not missing_data.exists()

    # A bad explicit file is still a successful preview entry with a reason.
    bad = _edit_text(tmp_path / "bad.bin", "raw")
    result = _run(["batch", "plan", str(bad), "--target", "English",
                   "--output", str(tmp_path / "out"), "--json"], data_dir=data_dir)
    assert result.returncode == 0, (result.stdout, result.stderr)
    payload = _json(result)
    assert payload["counts"]["bad"] == 1 and payload["files"][0]["status"] == "bad"
    assert payload["files"][0]["reason"]
