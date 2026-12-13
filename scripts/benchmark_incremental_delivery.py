#!/usr/bin/env python3
"""Reproducible P50/P95 for the #821 incremental single-segment save path.

The workload is synthetic (no user data) and deterministic for a fixed seed.
Each mode gets its own temporary job directory so a warm cache does not leak
between the full and incremental runs.

Usage::

    venv/bin/python scripts/benchmark_incremental_delivery.py \
        --segments 1000,10000 --edits 20 --warmup 3 --mode both

P95 is the nearest-rank percentile: ``sorted(x)[ceil(0.95*n)-1]``.
The JSON includes sample/warmup counts, the machine, cache/state sizes and the
number of revalidated/reused segments.  The timed operation is the same
synchronous call the UI makes for one manual edit: ``core.save_translation_edit``.
"""
from __future__ import annotations

import argparse
import json
import math
import platform
import random
import shutil
import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import core  # noqa: E402
from folith import incremental_delivery as inc  # noqa: E402

WORDS = "the river moved slowly under a pale winter sky while the town slept".split()


def _sentence(rng, count):
    return " ".join(rng.choice(WORDS) for _ in range(count)).capitalize() + "."


def _p95(values):
    ordered = sorted(values)
    rank = max(1, math.ceil(0.95 * len(ordered)))
    return ordered[min(rank, len(ordered)) - 1]


def _make_job(job_id, segments, seed):
    rng = random.Random(seed)
    paras = [_sentence(rng, 18) + " " + _sentence(rng, 14)
             for _ in range(segments)]
    pairs = [
        {"source": source, "target": f"第 {index} 段译文：" + source[:40]}
        for index, source in enumerate(paras)
    ]
    state = core.new_job_state("incremental-benchmark.docx")
    state.update(
        p1_done=True, p2_done=True, target_lang="简体中文",
        paras=paras, pairs=pairs, glossary=[], report_enabled=False,
        delivery_status="draft",
    )
    core.save_job_state(job_id, state)
    return state


def _run_mode(segments, edits, warmup, mode, seed):
    tmp = Path(tempfile.mkdtemp(prefix=f"inc821-{mode}-"))
    old_output = core.OUTPUT_DIR
    core.OUTPUT_DIR = tmp
    job_id = f"inc821-{mode}-{segments}"
    real_incremental = inc.validate_delivery_translation_state_incremental
    try:
        state = _make_job(job_id, segments, seed)
        if mode == "incremental":
            inc.validate_delivery_translation_state_incremental(
                state, [0], job_id=job_id)
            core.save_job_state(job_id, state)
            core._job_repo.invalidate_cache()
        else:
            inc.validate_delivery_translation_state_incremental = (
                lambda current, _indexes=None, **_kwargs:
                core.validate_delivery_translation_state(current))
        rng = random.Random(seed + 7)
        for number in range(warmup):
            index = rng.randrange(segments)
            core.save_translation_edit(
                job_id, index, f"第 {index} 段预热 {number}。")
        samples = []
        for number in range(edits):
            index = rng.randrange(segments)
            started = time.perf_counter()
            core.save_translation_edit(
                job_id, index, f"第 {index} 段人工改译 {number}。")
            samples.append(time.perf_counter() - started)
        stats = inc.last_run_stats() if mode == "incremental" else {}
        state_path = core.job_dir(job_id) / "state.json"
        sidecar = inc.cache_path(job_id)
        return {
            "mode": mode,
            "segments": segments,
            "edits": len(samples),
            "warmup": warmup,
            "p50_s": round(statistics.median(samples), 4),
            "p95_s": round(_p95(samples), 4),
            "segments_revalidated": stats.get("segments_revalidated"),
            "segments_reused": stats.get("segments_reused"),
            "cache_bytes": stats.get("cache_bytes"),
            "state_bytes": state_path.stat().st_size if state_path.is_file() else None,
            "sidecar_bytes": sidecar.stat().st_size if sidecar.is_file() else 0,
        }
    finally:
        inc.validate_delivery_translation_state_incremental = real_incremental
        core.OUTPUT_DIR = old_output
        shutil.rmtree(tmp, ignore_errors=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--segments", default="1000,10000",
                        help="comma-separated segment counts")
    parser.add_argument("--edits", type=int, default=20,
                        help="timed single-segment saves per mode")
    parser.add_argument("--warmup", type=int, default=3,
                        help="untimed saves before sampling")
    parser.add_argument("--seed", type=int, default=821)
    parser.add_argument("--mode", choices=("both", "incremental", "full"),
                        default="both")
    args = parser.parse_args(argv)
    modes = ("full", "incremental") if args.mode == "both" else (args.mode,)
    results = []
    for segments in [int(item) for item in args.segments.split(",") if item.strip()]:
        for mode in modes:
            results.append(_run_mode(
                segments, args.edits, args.warmup, mode, args.seed))
    payload = {
        "machine": platform.platform(),
        "python": sys.version.split()[0],
        "p95": "nearest-rank: sorted(x)[ceil(0.95*n)-1]",
        "seed": args.seed,
        "results": results,
        "command": "venv/bin/python scripts/benchmark_incremental_delivery.py "
                   f"--segments {args.segments} --edits {args.edits} "
                   f"--warmup {args.warmup} --mode {args.mode}",
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
