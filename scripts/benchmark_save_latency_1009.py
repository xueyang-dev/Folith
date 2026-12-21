#!/usr/bin/env python
"""#1009 · save-one-edit latency on a synthetic 10,016-segment task (offscreen Qt).

Reproduces the shape of the Windows probe in issue #1009: 10,016 translated
segments, 6,260 persisted findings and a ~20 MB ``state.json``.  It opens the
real ``MainWindow`` offscreen, then repeats "edit one segment and save" and
reports:

* ``persist_s`` -- submit -> the edit is durable on disk (``edits_pending`` false)
* ``settled_s`` -- submit -> the background review/delivery projection is applied
* ``max_gap_ms`` / ``>200ms`` -- longest gap between event-loop pumps while that
  happens (the UI's responsiveness)

Usage (from a source checkout):
    QT_QPA_PLATFORM=offscreen FOLITH_SKIP_ONBOARDING=1 \
        venv/bin/python scripts/benchmark_save_latency_1009.py --rounds 20
"""
from __future__ import annotations

import argparse
import json
import os
import random
import shutil
import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _percentile(values: list[float], fraction: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round(fraction * (len(ordered) - 1))))
    return ordered[index]


def _synthetic_state(segments: int, findings_count: int, text_len: int) -> dict:
    import core

    zh = ("的一是在不了有和人这中大为上个国我以要他时来用们生到作地于出"
          "就分对成会可也你说年双工义些与向体但政关被它者月日能后为多行"
          "自所三从因及第它之")
    vocab = [zh[i] + zh[(i * 7) % len(zh)] + zh[(i * 13) % len(zh)]
             for i in range(len(zh))]

    def text(seed: int, length: int) -> str:
        rng = random.Random(seed)
        parts, total = [], 0
        while total < length:
            word = rng.choice(vocab)
            parts.append(word)
            total += len(word)
        return "".join(parts)[:length]

    paras = [f"段{i:05d}" + text(i * 2 + 1, max(1, text_len - 6))
             for i in range(segments)]
    pairs = [{
        "segment_uid": f"seg-bench-{i:05d}",
        "source": paras[i],
        "target": f"译{i:05d}" + text(i * 2 + 2, max(1, text_len - 6)),
        "reviewed": i % 5 == 0,
        "review_status": "reviewed_clean" if i % 5 == 0 else "not_reviewed",
        "target_provenance": "generated",
    } for i in range(segments)]
    reason = ("生成的合成检查项：这一段的术语或数字与锁定规则不一致，需要在审校页确认后再交付，"
              "内容全部由脚本生成。")
    findings = [{
        "finding_id": f"syn-{i:06d}",
        "type": "check",
        "severity": "informational" if i % 9 else "actionable",
        "category": "terminology_consistency",
        "segment_index": (i * 37) % segments,
        "summary": "合成检查项标题",
        "reason": f"{reason} #{i}",
        "explanation": reason,
        "recommendation": "核对原文与当前译文，确认术语一致后解决本项。",
        "source_span": paras[(i * 37) % segments][:60],
        "target_span": pairs[(i * 37) % segments]["target"][:60],
        "detector": "Deterministic QA",
        "diagnostic_version": 1,
        "resolved": False,
        "status": "open",
        "confidence": None,
    } for i in range(findings_count)]
    state = core.new_job_state("synthetic-10016.docx")
    state.update(
        p1_done=True, p2_done=True, p3_done=False,
        paras=paras, pairs=pairs, findings=findings, delivery_status="draft",
        review_stats={
            "reviewed_segments": sum(1 for pair in pairs if pair["reviewed"]),
            "blocking": 0,
            "actionable": sum(1 for item in findings if item["severity"] == "actionable"),
            "informational": sum(1 for item in findings
                                 if item["severity"] == "informational"),
        },
        has_blocking=False,
    )
    return state


def run(rounds: int, segments: int, findings_count: int, text_len: int,
        save_timing: bool = False) -> dict:
    workdir = Path(tempfile.mkdtemp(prefix="folith-bench-1009-"))
    data_dir = workdir / "data"
    data_dir.mkdir()
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    os.environ["FOLITH_SKIP_ONBOARDING"] = "1"
    os.environ["FOLITH_QT_NONINTERACTIVE"] = "1"
    os.environ["FOLITH_EXIT_FORCE_PROMPT"] = "0"
    os.environ["FOLITH_DESKTOP_DATA_DIR"] = str(data_dir)
    os.environ["FOLITH_DESKTOP_LOG_DIR"] = str(workdir / "logs")
    os.environ["FOLITH_OUTPUT_DIR"] = str(data_dir)
    os.environ["FOLITH_QT_SETTINGS_DIR"] = str(workdir / "settings")
    os.environ.pop("FOLITH_SAVE_TIMING", None)
    if save_timing:
        os.environ["FOLITH_SAVE_TIMING"] = "1"

    try:
        import core
        from folith.desktop import paths as desktop_paths
        from folith.qt import adapter, i18n, window as window_module
        from folith.qt.selftest import open_job_and_wait
        from PySide6.QtWidgets import QApplication

        core.OUTPUT_DIR = data_dir
        app = QApplication.instance() or QApplication([])
        i18n.set_language("zh-CN")
        job_id = "bench1009"
        state = _synthetic_state(segments, findings_count, text_len)
        seeded_at = time.perf_counter()
        core.save_job_state(job_id, state)
        seed_s = time.perf_counter() - seeded_at
        state_mb = core.job_state_path(job_id).stat().st_size / 1e6

        config = adapter.EngineConfig(
            provider="自定义中转站", model="stub-model", api_key="stub-key",
            base_url="", target_lang="简体中文", enable_review=True,
            enable_report=False, enable_understanding=False,
            enable_source_cleanup=False)
        window = window_module.MainWindow(config, desktop_paths.resolve_paths(), None)
        window.show()
        app.processEvents()
        opened_at = time.perf_counter()
        open_job_and_wait(window, job_id, timeout=180, wait_warmup=False)
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            app.processEvents()
            if (not window._state_load_in_flight and window._cached_models is not None
                    and not window._open_request):
                break
            time.sleep(0.01)
        open_s = time.perf_counter() - opened_at
        # The cancellable warm-up runs after the workbench is interactive:
        # measure it separately (and its event-loop gaps) before the first save.
        warmup_started = time.perf_counter()
        warmup_last = warmup_started
        warmup_gaps: list[float] = []
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            app.processEvents()
            now = time.perf_counter()
            warmup_gaps.append((now - warmup_last) * 1000.0)
            warmup_last = now
            if not getattr(window, "_warmup_in_flight", False):
                break
            time.sleep(0.002)
        warmup_s = time.perf_counter() - warmup_started
        # Let delayed post-open UI work (tips / outline) finish before timing.
        settle_until = time.perf_counter() + 1.5
        while time.perf_counter() < settle_until:
            app.processEvents()
            time.sleep(0.002)

        workbench = window.workbench
        results = []
        for round_no in range(rounds):
            index = (round_no * 131 + 42) % segments
            workbench.select_segment(index)
            app.processEvents()
            workbench.set_editor_text_for_test(f"人工修改第 {index} 段 round {round_no}")
            app.processEvents()
            started = time.perf_counter()
            last = started
            gaps: list[float] = []
            persisted = row_time = settled = None
            window.submit_edit(index)
            window.flush_edits_now()
            deadline = time.monotonic() + 120
            while time.monotonic() < deadline:
                app.processEvents()
                now = time.perf_counter()
                gaps.append((now - last) * 1000.0)
                last = now
                if persisted is None and not window.edits_pending():
                    persisted = now - started
                if row_time is None and workbench._rows_by_index[index].target.startswith(
                        "人工修改"):
                    row_time = now - started
                if (persisted is not None and not window._state_load_in_flight
                        and not window._save_projection_in_flight
                        and window._save_projection_pending is None):
                    settled = now - started
                    extra_end = time.perf_counter() + 0.2
                    while time.perf_counter() < extra_end:
                        app.processEvents()
                        now = time.perf_counter()
                        gaps.append((now - last) * 1000.0)
                        last = now
                        time.sleep(0.002)
                    break
                time.sleep(0.002)
            results.append({
                "round": round_no,
                "persist_s": persisted,
                "settled_s": settled,
                "row_s": row_time,
                "max_gap_ms": max(gaps) if gaps else 0.0,
                "gaps_over_200ms": sum(1 for gap in gaps if gap > 200.0),
            })

        window._closing_accepted = True
        window.timer.stop()
        window.close()
        app.processEvents()
        persist_vals = [item["persist_s"] for item in results if item["persist_s"] is not None]
        settled_vals = [item["settled_s"] for item in results if item["settled_s"] is not None]
        gap_vals = [item["max_gap_ms"] for item in results]
        warm_results = results[1:]
        warm_settled = [item["settled_s"] for item in warm_results
                        if item["settled_s"] is not None]
        warm_persist = [item["persist_s"] for item in warm_results
                        if item["persist_s"] is not None]
        report = {
            "segments": segments,
            "findings": findings_count,
            "state_mb": round(state_mb, 2),
            "seed_s": round(seed_s, 3),
            "open_s": round(open_s, 3),
            "warmup_s": round(warmup_s, 3),
            "warmup_max_gap_ms": round(max(warmup_gaps), 1) if warmup_gaps else None,
            "warmup_gaps_over_500ms": sum(1 for gap in warmup_gaps if gap > 500.0),
            "first_save": results[0] if results else None,
            "rounds": results,
            "persist_median_s": round(statistics.median(persist_vals), 3) if persist_vals else None,
            "persist_max_s": round(max(persist_vals), 3) if persist_vals else None,
            "settled_median_s": round(statistics.median(settled_vals), 3) if settled_vals else None,
            "settled_p95_s": round(_percentile(settled_vals, 0.95), 3) if settled_vals else None,
            "settled_max_s": round(max(settled_vals), 3) if settled_vals else None,
            "warm_settled_median_s": round(statistics.median(warm_settled), 3) if warm_settled else None,
            "warm_settled_max_s": round(max(warm_settled), 3) if warm_settled else None,
            "warm_persist_median_s": round(statistics.median(warm_persist), 3) if warm_persist else None,
            "max_gap_median_ms": round(statistics.median(gap_vals), 1) if gap_vals else None,
            "max_gap_max_ms": round(max(gap_vals), 1) if gap_vals else None,
        }
        if save_timing:
            log_path = workdir / "logs" / "qt-client.log"
            try:
                timing_text = log_path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                timing_text = ""
            summaries: list[str] = []
            totals: dict[str, float] = {}
            record_count = 0
            for line in timing_text.splitlines():
                if "[save-timing]" not in line:
                    continue
                record_count += 1
                if " summary " in line:
                    summaries.append(line)
                    continue
                fields: dict[str, str] = {}
                for token in line.split():
                    if "=" in token:
                        key, value = token.split("=", 1)
                        fields[key] = value
                if fields.get("gui") == "1" and "step" in fields and "ms" in fields:
                    try:
                        step = fields["step"]
                        elapsed = float(fields["ms"])
                    except ValueError:
                        continue
                    totals[step] = totals.get(step, 0.0) + elapsed
            top = sorted(totals.items(), key=lambda item: item[1], reverse=True)[:5]
            report["save_timing"] = {
                "records": record_count,
                "summaries": len(summaries),
                "top5_gui_total_ms": [
                    {"step": step, "total_ms": round(elapsed, 3)}
                    for step, elapsed in top
                ],
                "summary_lines": summaries,
            }
        return report
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--segments", type=int, default=10016)
    parser.add_argument("--findings", type=int, default=6260)
    parser.add_argument("--text-len", type=int, default=140)
    parser.add_argument(
        "--save-timing", action="store_true",
        help="enable FOLITH_SAVE_TIMING=1 and include the logged GUI-step top 5")
    parser.add_argument("--json-out", default="")
    args = parser.parse_args()
    report = run(args.rounds, args.segments, args.findings, args.text_len,
                 save_timing=args.save_timing)
    text = json.dumps(report, ensure_ascii=False, indent=2)
    print(text)
    if args.json_out:
        Path(args.json_out).write_text(text + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
