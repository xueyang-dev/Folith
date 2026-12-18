"""Measure RoleEvent projection cost on a 10,000-segment task (#943).

Run on both checkouts with the same Python/Qt and ``--rounds``::

    QT_QPA_PLATFORM=offscreen python benchmarks/performance/role_events_g2.py \
        --repo <checkout> --rounds 8

The synthetic task carries 10,000 segments, 128 committed journal batches,
120 user progress events, a lifecycle history, five human decisions and one
delivery snapshot.  Unlike ``workbench_g3.py`` this measures the projection
path that loads role events, not only widget interactions.  It is an
offscreen relative A/B probe, not a native or frozen G2 gate measurement.
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path


def _stats(samples: list[float]) -> dict[str, float | int]:
    ordered = sorted(samples)
    return {
        "n": len(ordered),
        "p50_ms": round(statistics.median(ordered), 3),
        "p95_ms": round(ordered[min(len(ordered) - 1,
                                    max(0, int(0.95 * len(ordered)) - 1))], 3),
        "max_ms": round(max(ordered), 3),
    }


def _build_history(job_dir: Path, *, segments: int = 10_000) -> None:
    batches = 128
    records = []
    start = 0
    base, extra = divmod(segments, batches)
    for batch in range(batches):
        end = start + base + (1 if batch < extra else 0)
        ids = list(range(start, end))
        start = end
        records.append({
            "schema": 2, "mutation": "translation_batch_committed",
            "seq": batch + 1,
            "ts": f"2026-12-16T07:{batch // 60:02d}:{batch % 60:02d}+00:00",
            "batch": batch, "offset": ids[0] if ids else 0,
            "segment_ids": ids, "attempt": 1,
        })
    (job_dir / "state_journal.jsonl").write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in records),
        encoding="utf-8")
    runtime = [
        {
            "event": "llm_request_started",
            "timestamp": f"2026-12-16T07:00:{index % 60:02d}+00:00",
            "stage": "translation", "operation": "translation",
            "message": f"已向模型发送请求（正在翻译第 {index * 79 + 1}–"
                       f"{(index + 1) * 79} 段）",
            "visibility": "user", "category": "external_wait",
        }
        for index in range(120)
    ]
    runtime.extend({
        "event": "job_failed" if index == 5 else "pipeline_resumed",
        "timestamp": f"2026-12-16T07:10:{index:02d}+00:00",
        "stage": "translation", "operation": "translation_generation",
        "message": "lifecycle",
        "metadata": {"attempt": index + 1,
                     "operation_id": "translation_generation"},
        "visibility": "user", "category": "lifecycle",
    } for index in range(12))
    (job_dir / "runtime_events.jsonl").write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in runtime),
        encoding="utf-8")
    (job_dir / "runtime_state.json").write_text(json.dumps({
        "status": "idle", "attempt": 12,
        "updated_at": "2026-12-16T07:10:11+00:00",
    }), encoding="utf-8")


def measure(repo: Path, rounds: int) -> dict:
    sys.path.insert(0, str(repo))
    os.chdir(repo)
    with tempfile.TemporaryDirectory(prefix="folith-role-events-g2-") as folder:
        root = Path(folder)
        paths = {
            "HOME": "home", "USERPROFILE": "home", "APPDATA": "appdata",
            "LOCALAPPDATA": "localappdata", "FOLITH_OUTPUT_DIR": "outputs",
            "FOLITH_DESKTOP_DATA_DIR": "outputs",
            "FOLITH_DESKTOP_LOG_DIR": "logs",
            "FOLITH_QT_SETTINGS_DIR": "settings",
        }
        for variable, subdir in paths.items():
            target = root / subdir
            target.mkdir(parents=True, exist_ok=True)
            os.environ[variable] = str(target)
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        os.environ["FOLITH_QT_NONINTERACTIVE"] = "1"
        os.environ["FOLITH_SKIP_ONBOARDING"] = "1"
        os.environ["FOLITH_WORKBENCH_DELTA"] = "0"

        import core
        from PySide6.QtWidgets import QApplication
        from folith.qt import adapter, stage
        from folith.qt.activity_panel import ActivityPanel
        from folith.qt.stagebar import StageBar

        core.OUTPUT_DIR = root / "outputs"
        segments = 10_000
        sources = [
            f"Page {index + 1} records the condition of the illustrated archive. "
            "Each volume is checked before the archive opens."
            for index in range(segments)
        ]
        job_id = "g2-role-943"
        state = core.new_job_state("g2-book.txt")
        state.update({
            "p1_done": True, "p2_done": True, "p3_done": True,
            "stage": "REPORT_GENERATED", "paras": sources,
            "target_lang": "简体中文", "report_enabled": False,
            "pairs": [
                {"source": source,
                 "target": f"第 {index + 1} 页记录了插图档案的状况。",
                 "segment_uid": f"g2-{index}",
                 "target_provenance": "generated", "reviewed": True}
                for index, source in enumerate(sources)
            ],
            "human_actions": [
                {"finding_id": f"f-{index}", "action": "finding_resolved",
                 "note": "synthetic",
                 "timestamp": f"2026-12-16T08:00:{index:02d}+00:00",
                 "actor": "user"}
                for index in range(5)
            ],
            "delivery_snapshots": [{
                "version": 1, "created_at": "2026-12-16T08:05:00+00:00",
                "asset_count": 2,
            }],
        })
        core.save_job_state(job_id, state)
        job_dir = Path(core.job_dir(job_id))
        job_dir.mkdir(parents=True, exist_ok=True)
        _build_history(job_dir, segments=segments)

        app = QApplication.instance() or QApplication([])
        loaded = core.load_job_state(job_id)
        adapter.workbench_models(job_id, loaded, rows=[])
        model_times: list[float] = []
        activity_times: list[float] = []
        render_times: list[float] = []
        role_load_times: list[float] = []
        role_row_times: list[float] = []
        event_count = 0
        bar, panel = StageBar(), ActivityPanel()

        def activity(state_arg: dict | None = None):
            try:
                return adapter.activity_events(job_id, state=state_arg)
            except TypeError:
                return adapter.activity_events(job_id)

        def render(index: int, models: dict) -> None:
            kwargs = {
                "started": True,
                "runtime": {
                    "status": "running",
                    "operation_id": "translation_generation",
                    "attempt": 2,
                    "updated_at": "2026-12-16T07:10:11+00:00",
                },
                "state": loaded, "review": {}, "delivery": {}, "blocking": 0,
            }
            if models.get("role_events") is not None:
                kwargs["role_events"] = models.get("role_events")
            try:
                view = stage.stage_view(**kwargs)
            except TypeError:
                kwargs.pop("role_events", None)
                kwargs.pop("blocking", None)
                kwargs.pop("state", None)
                view = stage.stage_view(**kwargs)
            bar.set_stages(view)
            panel.set_rows((activity(loaded) or [])[-50:], signature=f"sig-{index}")

        try:
            render(999, models := adapter.workbench_models(job_id, loaded, rows=[]))
            for index in range(rounds):
                started = time.perf_counter()
                models = adapter.workbench_models(job_id, loaded, rows=[])
                app.processEvents()
                model_times.append((time.perf_counter() - started) * 1000)
                event_count = len(models.get("role_events") or ())
                started = time.perf_counter()
                activity(loaded)
                app.processEvents()
                activity_times.append((time.perf_counter() - started) * 1000)
                started = time.perf_counter()
                render(index, models)
                app.processEvents()
                render_times.append((time.perf_counter() - started) * 1000)
        finally:
            bar.deleteLater()
            panel.deleteLater()
            app.processEvents()

        try:
            from folith import role_events

            for _ in range(rounds):
                started = time.perf_counter()
                events = role_events.load_role_events(job_id, state=loaded)
                role_load_times.append((time.perf_counter() - started) * 1000)
                started = time.perf_counter()
                role_events.role_activity_rows(events)
                role_row_times.append((time.perf_counter() - started) * 1000)
        except ImportError:
            pass

        return {
            "segments": segments, "rounds": rounds,
            "role_events_count": event_count,
            "workbench_models_ms": _stats(model_times),
            "activity_events_ms": _stats(activity_times),
            "stage_activity_render_ms": _stats(render_times),
            "role_load_ms": _stats(role_load_times) if role_load_times else None,
            "role_rows_ms": _stats(role_row_times) if role_row_times else None,
        }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path,
                        default=Path(__file__).resolve().parents[2])
    parser.add_argument("--rounds", type=int, default=8)
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("--rounds must be positive")
    print(json.dumps(measure(args.repo.resolve(), args.rounds),
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
