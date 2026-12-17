"""#486 CLI vs GUI parity: same input/config/mocked model/human decisions.

The CLI side runs the real ``python -m folith.cli`` entry; the GUI side builds
the real offscreen ``MainWindow`` and drives its actual handlers (import, start,
edit, lock, review, freeze, export-copy, save-snapshot).  Both talk to the same
loopback deterministic stub, use temporary data directories, and never touch a
real model or user data.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
TESTS = Path(__file__).resolve().parent
for entry in (str(ROOT), str(TESTS), str(ROOT / "scripts")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["FOLITH_SKIP_ONBOARDING"] = "1"
os.environ["FOLITH_QT_NONINTERACTIVE"] = "1"
os.environ["FOLITH_EXIT_FORCE_PROMPT"] = "0"

pytest.importorskip("PySide6")

from PySide6.QtCore import QCoreApplication, QEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from docx import Document  # noqa: E402

import core  # noqa: E402
from folith.application.settings import DEFAULT_STYLE_RULES  # noqa: E402
from folith.qt.selftest import open_job_and_wait  # noqa: E402
from scripts.qt_desktop_probe import StubEndpoint  # noqa: E402

EDIT_TEXT = "人工校订：CLI 与 GUI 应当得到同一段译文。"
SOURCE_PARAGRAPHS = [
    "Ecological succession shapes the first paragraph. It mentions restoration.",
    "The second paragraph cites the protocol [12] and keeps it readable.",
    "The third paragraph discusses monitoring and repeats the term.",
]


def _pump(app: QApplication, timeout: float, predicate=None, interval: float = 0.02) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate is not None and predicate():
            return True
        time.sleep(interval)
    app.processEvents()
    return bool(predicate()) if predicate is not None else True


def _cli_env(data_dir: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT) + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["FOLITH_DESKTOP_DATA_DIR"] = str(data_dir)
    env.pop("FOLITH_OUTPUT_DIR", None)
    return env


def _run_cli(args: list[str], *, data_dir: Path, timeout: float = 300.0) -> dict:
    completed = subprocess.run(
        [sys.executable, "-m", "folith.cli", *args],
        cwd=str(ROOT), env=_cli_env(data_dir), capture_output=True, text=True,
        encoding="utf-8", timeout=timeout, check=False)
    assert completed.returncode == 0, (
        f"CLI failed: {args}\nstdout={completed.stdout[-2000:]}\n"
        f"stderr={completed.stderr[-2000:]}")
    lines = [line for line in completed.stdout.splitlines() if line.strip()]
    assert len(lines) == 1, (args, lines, completed.stderr[-1000:])
    return json.loads(lines[0])


def _write_provider(data_dir: Path, url: str) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "provider_config.json").write_text(json.dumps({
        "provider": "自定义中转站",
        "model": "stub-model",
        "api_key": "stub-key",
        "base_url": url,
        "connections": [{
            "id": "stub-conn", "name": "stub", "provider": "自定义中转站",
            "model": "stub-model", "api_key": "stub-key", "base_url": url,
        }],
        "connection_roles": {"translation": "stub-conn"},
    }, ensure_ascii=False), encoding="utf-8")


def _source_docx(path: Path) -> Path:
    document = Document()
    for paragraph in SOURCE_PARAGRAPHS:
        document.add_paragraph(paragraph)
    document.save(path)
    return path


def _parity_config(url: str):
    from folith.qt import adapter

    # Mirrors the CLI ``--preset standard`` contract (and its core defaults)
    # exactly, including the annotate/evidence defaults CLI resolves.
    return adapter.EngineConfig(
        provider="自定义中转站", model="stub-model", api_key="stub-key",
        base_url=url, target_lang="简体中文",
        auto_term=True, enable_review=False, use_tm=True,
        enable_understanding=True, enable_source_cleanup=None,
        translation_theory="", style_rules=DEFAULT_STYLE_RULES,
        segmentation_mode="sentence", translation_concurrency=4,
        enable_report=False, enable_annotate=True,
        deliver_plain_docx=True, deliver_bilingual_docx=True,
        deliver_pdf=False, deliver_original_pdf=False,
        deliver_original_docx=False, deliver_epub=False,
        deliver_bilingual_epub=False, deliver_terms_xlsx=True,
        deliver_evidence=True, deliver_review_report=False,
    )


@contextmanager
def _gui_session(app: QApplication, tmp: Path, data_dir: Path, config):
    """Build a real MainWindow pointed at ``data_dir`` and clean it up."""
    from folith.desktop import paths as desktop_paths
    from folith.qt import i18n, window as window_module
    from qt_workers import drain_job_workers

    old_env = {key: os.environ.get(key) for key in (
        "FOLITH_DESKTOP_DATA_DIR", "FOLITH_DESKTOP_LOG_DIR", "FOLITH_OUTPUT_DIR",
        "FOLITH_QT_SETTINGS_DIR", "FOLITH_REDUCE_MOTION")}
    old_output = core.OUTPUT_DIR
    old_language = i18n.language()
    settings_dir = tmp / "gui_settings"
    settings_dir.mkdir(parents=True, exist_ok=True)
    log_dir = tmp / f"{data_dir.name}_logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    os.environ["FOLITH_DESKTOP_DATA_DIR"] = str(data_dir)
    os.environ["FOLITH_DESKTOP_LOG_DIR"] = str(log_dir)
    os.environ["FOLITH_OUTPUT_DIR"] = str(data_dir)
    os.environ["FOLITH_QT_SETTINGS_DIR"] = str(settings_dir)
    os.environ["FOLITH_REDUCE_MOTION"] = "1"
    i18n.set_language("zh-CN")
    core.OUTPUT_DIR = data_dir
    core.reset_tm_dir_cache()
    window = None
    try:
        paths = desktop_paths.resolve_paths()
        assert Path(paths.data_dir).resolve() == data_dir.resolve()
        window = window_module.MainWindow(config, paths, None)
        window.show()
        app.processEvents()
        yield window
    finally:
        if window is not None:
            try:
                window.timer.stop()
                window._closing_accepted = True
                window.close()
                app.removeEventFilter(window)
                window.deleteLater()
                QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                app.processEvents()
                drain_job_workers(core)
            except Exception:
                pass
        i18n.set_language(old_language)
        core.OUTPUT_DIR = old_output
        core.reset_tm_dir_cache()
        for key, value in old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _settled_gui_run(adapter, window, job_id: str) -> bool:
    if window.runner.busy:
        return False
    state = adapter.load_state(job_id) or {}
    runtime = core.load_runtime_state(job_id) or {}
    if str(runtime.get("status") or "") in core.RUNTIME_ACTIVE_STATUSES:
        return False
    return bool(state.get("p1_done") and state.get("p2_done")
                and (not state.get("enable_annotate") or state.get("annotations_done")))


def _start_gui_job(app: QApplication, window, source: Path) -> str:
    from folith.qt import adapter

    window.import_paths([str(source)], autostart=False)
    assert _pump(app, 120, lambda: not window.runner.busy and bool(adapter.list_jobs())), (
        "GUI import did not complete", window.failures)
    rows = adapter.list_jobs()
    assert rows, "GUI import produced no job"
    job_id = rows[0].job_id
    open_job_and_wait(window, job_id)
    window.start_or_resume()
    assert _pump(app, 180, lambda: _settled_gui_run(adapter, window, job_id)), (
        "GUI run did not settle", window.failures)
    _pump(app, 1.0)
    assert not window.failures, window.failures
    return job_id


def _apply_human_decisions(app: QApplication, window, job_id: str) -> None:
    """Edit segment 1, lock segment 2, then review all — through GUI handlers."""
    from folith.qt import adapter

    open_job_and_wait(window, job_id)
    window.workbench.select_segment(1)
    app.processEvents()
    window.workbench.set_editor_text_for_test(EDIT_TEXT)
    app.processEvents()
    window.workbench.flush_draft()
    window.submit_edit(1)
    window.flush_edits_now()

    def edited() -> bool:
        state = adapter.load_state(job_id) or {}
        pairs = state.get("pairs") or []
        return (not window.runner.busy and not window.edits_pending()
                and len(pairs) > 1 and pairs[1].get("target") == EDIT_TEXT
                and bool(pairs[1].get("human_edited")))

    assert _pump(app, 60, edited), "GUI edit did not persist"

    window.workbench.lockRequested.emit(2)

    def locked() -> bool:
        state = adapter.load_state(job_id) or {}
        pairs = state.get("pairs") or []
        return len(pairs) > 2 and bool(pairs[2].get("readonly"))

    assert _pump(app, 30, locked), "GUI lock did not persist"

    window.review_all()
    _pump(app, 60, lambda: not window.runner.busy)
    _pump(app, 180, lambda: not window.runner.busy)
    _pump(app, 60, lambda: all(
        pair.get("reviewed")
        for pair in ((adapter.load_state(job_id) or {}).get("pairs") or [])))
    _pump(app, 5)
    assert not window.failures, window.failures


def _wait_export_copy(app: QApplication, window, job_id: str, target: Path,
                      timeout: float = 120.0) -> None:
    def done() -> bool:
        flow = getattr(window, "_export_copy_flow", None)
        return ((flow is None or not getattr(flow, "active", False))
                and not window.runner.busy
                and not window.workbench.operation_active(job_id)
                and (target / "delivery_manifest.json").is_file())

    # export_copy names files with the source stem; checking any manifest is
    # enough to prove the background write finished.
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        flow = getattr(window, "_export_copy_flow", None)
        if ((flow is None or not getattr(flow, "active", False))
                and not window.runner.busy
                and not window.workbench.operation_active(job_id)
                and list(target.glob("*delivery_manifest.json"))):
            return
        time.sleep(0.02)
    assert done(), f"GUI export_copy did not finish: {window.failures}"


def _wait_snapshot_delivery(app: QApplication, window, job_id: str,
                            target: Path | None, timeout: float = 180.0) -> None:
    from folith.qt import adapter

    def finished() -> bool:
        if window.runner.busy:
            return False
        state = adapter.load_state(job_id) or {}
        if state.get("delivery_status") != "final":
            return False
        snapshots = adapter.delivery_snapshots(job_id)
        if not snapshots:
            return False
        if target is not None:
            expected = len(snapshots[-1].get("assets") or [])
            if len(list(target.glob("*"))) < expected:
                return False
        return True

    assert _pump(app, timeout, finished, interval=0.05), (
        "GUI delivery did not finish", window.failures, adapter.delivery_snapshots(job_id))



def _read_manifest(root: Path) -> dict:
    path = next(root.glob("*delivery_manifest.json"))
    return json.loads(path.read_text(encoding="utf-8"))


def _normalize_manifest(manifest: dict) -> dict:
    data = json.loads(json.dumps(manifest, ensure_ascii=False, default=str))
    for key in ("created_at", "generated_at", "timestamp", "started_at",
                "finished_at", "updated_at"):
        data.pop(key, None)
    return data


def _docx_readable(path: Path) -> list[str]:
    document = Document(str(path))
    lines = [p.text for p in document.paragraphs if p.text.strip()]
    for table in document.tables:
        for row in table.rows:
            lines.extend(cell.text for cell in row.cells if cell.text.strip())
    return lines



def _frozen_snapshot_manifest_bytes(job_id: str) -> bytes:
    from folith import snapshots

    return snapshots.stored_manifest_bytes(Path(core.job_dir(job_id)), 1)


@pytest.fixture(scope="module")
def parity_env(tmp_path_factory):
    """One CLI job + one GUI job through their real entries plus GUI decisions."""
    tmp = tmp_path_factory.mktemp("cli_gui_parity")
    app = QApplication.instance() or QApplication([])
    stub = StubEndpoint(tmp / "stub")
    (tmp / "stub").mkdir(parents=True, exist_ok=True)
    url = stub.start()
    result: dict[str, Any] = {"tmp": tmp, "app": app, "error": None}
    try:
        source = _source_docx(tmp / "book.docx")
        cli_data, gui_data = tmp / "cli_data", tmp / "gui_data"
        _write_provider(cli_data, url)
        _write_provider(gui_data, url)

        # --- CLI entry: real `python -m folith.cli run` -------------------
        cli_payload = _run_cli([
            "run", str(source), "--target", "简体中文", "--preset", "standard",
            "--connection", "stub", "--json", "--data-dir", str(cli_data),
        ], data_dir=cli_data)
        cli_job = cli_payload["job_id"]
        result["cli_job"] = cli_job
        result["cli_run_state"] = json.loads(
            (cli_data / cli_job / "state.json").read_text(encoding="utf-8"))

        config = _parity_config(url)

        # --- GUI entry: real MainWindow handlers, same config ------------
        with _gui_session(app, tmp / "gui_session_run", gui_data, config) as window:
            gui_job = _start_gui_job(app, window, source)
            result["gui_job"] = gui_job
            result["gui_run_state"] = json.loads(
                (gui_data / gui_job / "state.json").read_text(encoding="utf-8"))

            # Same human decisions; freeze a version first, then export the
            # working copy from the already-final task (#1004/OC-146).
            _apply_human_decisions(app, window, gui_job)
            gui_snapshot = tmp / "gui_snapshot"
            window._choose_directory = lambda _title: str(gui_snapshot)
            window.deliver()
            _wait_snapshot_delivery(app, window, gui_job, gui_snapshot)
            result["gui_snapshot_dir"] = gui_snapshot
            result["gui_snapshot_before_working"] = _frozen_snapshot_manifest_bytes(gui_job)

            gui_working = tmp / "gui_working"
            window._choose_directory = lambda _title: str(gui_working)
            window.export_copy()
            _wait_export_copy(app, window, gui_job, gui_working)
            result["gui_working_dir"] = gui_working
            result["gui_snapshot_after_working"] = _frozen_snapshot_manifest_bytes(gui_job)
            result["gui_final_state"] = json.loads(
                (gui_data / gui_job / "state.json").read_text(encoding="utf-8"))

        # --- CLI-created job: same GUI decisions, freeze, then CLI exports ---
        with _gui_session(app, tmp / "cli_session_decisions", cli_data, config) as window:
            open_job_and_wait(window, cli_job)
            _apply_human_decisions(app, window, cli_job)
            window._choose_directory = lambda _title: ""
            window.deliver()
            _wait_snapshot_delivery(app, window, cli_job, None)
            result["cli_snapshot_before_working"] = _frozen_snapshot_manifest_bytes(cli_job)

            cli_working = tmp / "cli_working"
            _run_cli([
                "export", cli_job, "--working", "--json",
                "--output", str(cli_working), "--data-dir", str(cli_data),
            ], data_dir=cli_data)
            result["cli_working_dir"] = cli_working
            result["cli_snapshot_after_working"] = _frozen_snapshot_manifest_bytes(cli_job)
            result["cli_final_state"] = json.loads(
                (cli_data / cli_job / "state.json").read_text(encoding="utf-8"))

        cli_snapshot = tmp / "cli_snapshot"
        _run_cli([
            "export", cli_job, "--snapshot", "1", "--json",
            "--output", str(cli_snapshot), "--data-dir", str(cli_data),
        ], data_dir=cli_data)
        result["cli_snapshot_dir"] = cli_snapshot
        result["cli_snapshot_from_gui_job"] = None
        cli_snapshot_gui = tmp / "cli_snapshot_from_gui_job"
        _run_cli([
            "export", gui_job, "--snapshot", "1", "--json",
            "--output", str(cli_snapshot_gui), "--data-dir", str(gui_data),
        ], data_dir=gui_data)
        result["cli_snapshot_from_gui_job"] = cli_snapshot_gui
        result["ready"] = True
    except BaseException as exc:  # keep cleanup deterministic and surface in tests
        result["error"] = f"{type(exc).__name__}: {exc}"
        result["ready"] = False
        raise
    finally:
        try:
            from qt_workers import drain_job_workers
            drain_job_workers(core)
        except Exception:
            pass
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
        stub.stop()
    yield result


def test_same_input_configuration_and_source_segmentation_parity(parity_env):
    """Same input/config/mocks produce the same identity and source segmentation."""
    p = parity_env
    assert p["ready"] is True, p.get("error")
    assert p["cli_job"] == p["gui_job"]
    cli, gui = p["cli_run_state"], p["gui_run_state"]
    assert cli["pipeline_config"] == gui["pipeline_config"]
    assert cli["delivery_config"] == gui["delivery_config"]
    assert cli["paras"] == gui["paras"]
    assert cli.get("segmentation") == gui.get("segmentation")
    assert [pair["source"] for pair in cli["pairs"]] == [
        pair["source"] for pair in gui["pairs"]]
    assert len(cli["pairs"]) >= 3, cli["paras"]
    assert all(pair["source"].strip() for pair in cli["pairs"])


def test_translated_segments_parity(parity_env):
    """The CLI entry and the GUI entry produce identical translated segments."""
    p = parity_env
    assert p["ready"] is True, p.get("error")
    projection = lambda state: [
        (pair.get("source"), pair.get("target"), pair.get("initial_target"),
         pair.get("target_provenance"), pair.get("reviewed"),
         pair.get("review_status"), pair.get("from_tm"))
        for pair in state["pairs"]
    ]
    cli, gui = p["cli_run_state"], p["gui_run_state"]
    assert projection(cli) == projection(gui)
    assert all(pair.get("target", "").strip() for pair in cli["pairs"])
    assert cli.get("glossary") == gui.get("glossary")


def test_locks_parity(parity_env):
    """The same GUI lock decision lands identically on CLI- and GUI-created tasks."""
    p = parity_env
    assert p["ready"] is True, p.get("error")
    fields = ("readonly", "user_locked", "readonly_reason", "imported_locked",
              "lock_unlocked", "lock_baseline_target")
    cli_pairs = p["cli_final_state"]["pairs"]
    gui_pairs = p["gui_final_state"]["pairs"]
    assert [{key: pair.get(key) for key in fields} for pair in cli_pairs] == [
        {key: pair.get(key) for key in fields} for pair in gui_pairs]
    assert cli_pairs[2].get("readonly") is True
    assert cli_pairs[2].get("user_locked") is True
    assert not cli_pairs[0].get("readonly")
    assert not cli_pairs[1].get("readonly")


def test_review_and_manual_edit_parity(parity_env):
    """Same edit/lock/review decisions produce the same reviewed task state."""
    p = parity_env
    assert p["ready"] is True, p.get("error")
    cli, gui = p["cli_final_state"], p["gui_final_state"]
    fields = ("readonly", "user_locked", "reviewed", "review_status", "target",
              "review_failed", "human_edited", "human_accepted",
              "accepted_by_human", "target_provenance", "from_tm")
    cli_rows = [{key: pair.get(key) for key in fields} for pair in cli["pairs"]]
    gui_rows = [{key: pair.get(key) for key in fields} for pair in gui["pairs"]]
    assert cli_rows == gui_rows
    assert all(pair.get("reviewed") is True for pair in cli["pairs"])
    assert cli["pairs"][1]["target"] == EDIT_TEXT
    assert gui["pairs"][1]["target"] == EDIT_TEXT
    assert cli["pairs"][1].get("human_edited") is True
    assert cli["review_stats"] == gui["review_stats"]
    assert cli["findings"] == gui["findings"]
    assert cli["review_evidence"] == gui.get("review_evidence")


def test_working_export_manifest_parity(parity_env):
    """After a frozen version exists, CLI and GUI working exports match and mark draft."""
    p = parity_env
    assert p["ready"] is True, p.get("error")
    cli, gui = p["cli_working_dir"], p["gui_working_dir"]
    assert sorted(path.name for path in cli.iterdir()) == sorted(
        path.name for path in gui.iterdir())
    for label, root in (("CLI", cli), ("GUI", gui)):
        manifest = _read_manifest(root)
        assert manifest["delivery_status"] == "draft", (label, manifest)
        assert manifest["export_kind"] == "working", (label, manifest)
        assert manifest["frozen"] is False, (label, manifest)
    cli_manifest = _normalize_manifest(_read_manifest(cli))
    gui_manifest = _normalize_manifest(_read_manifest(gui))
    assert cli_manifest == gui_manifest
    # Exporting a working copy must not rewrite the task's own status or the
    # frozen snapshot manifest.
    assert p["cli_final_state"]["delivery_status"] == "final"
    assert p["gui_final_state"]["delivery_status"] == "final"
    assert p["cli_snapshot_before_working"] == p["cli_snapshot_after_working"]
    assert p["gui_snapshot_before_working"] == p["gui_snapshot_after_working"]


def test_snapshot_export_manifest_parity(parity_env):
    """CLI `export --snapshot 1` and GUI save-snapshot emit the same asset set/manifest."""
    p = parity_env
    assert p["ready"] is True, p.get("error")
    cli, gui = p["cli_snapshot_dir"], p["gui_snapshot_dir"]
    assert sorted(path.name for path in cli.iterdir()) == sorted(
        path.name for path in gui.iterdir())
    cli_manifest = _normalize_manifest(_read_manifest(cli))
    gui_manifest = _normalize_manifest(_read_manifest(gui))
    assert cli_manifest == gui_manifest

    # Same frozen task, both export entries: the only differences are timestamps.
    same_job_cli = _normalize_manifest(
        _read_manifest(p["cli_snapshot_from_gui_job"]))
    assert same_job_cli == gui_manifest


def test_readable_content_parity(parity_env):
    """Delivered readable content (DOCX bodies) matches for CLI and GUI exports."""
    p = parity_env
    assert p["ready"] is True, p.get("error")
    for label, cli_dir, gui_dir in (
            ("working", p["cli_working_dir"], p["gui_working_dir"]),
            ("snapshot", p["cli_snapshot_dir"], p["gui_snapshot_dir"])):
        cli_docs = {path.name: _docx_readable(path)
                    for path in sorted(cli_dir.glob("*.docx"))}
        gui_docs = {path.name: _docx_readable(path)
                    for path in sorted(gui_dir.glob("*.docx"))}
        assert cli_docs == gui_docs, f"{label} readable DOCX content differs"
        assert any("translation.docx" in name for name in cli_docs), label
        assert all(any(line.strip() for line in lines)
                   for lines in cli_docs.values()), label
