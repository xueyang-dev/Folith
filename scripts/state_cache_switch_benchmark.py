#!/usr/bin/env python3
"""#654: how expensive is a task switch with the two-entry state cache?

Builds two synthetic 200-paragraph tasks (same shape the endurance run uses),
then times: (a) first open of each task (cold parse), (b) switching back and
forth between the two (cache hits), (c) opening a third task that evicts one.
Only synthetic data in a temporary directory; nothing touches a real data dir.
"""
from __future__ import annotations

import statistics
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import core  # noqa: E402
from folith.storage import job_repository as repo  # noqa: E402


def _make_task(root: Path, name: str, paragraphs: int = 2000) -> str:
    state = core.new_job_state(name)
    state["pairs"] = [
        {"source": f"Sentence {index} about terminology and machines.",
         "target": f"第 {index} 句，关于术语与机器翻译。", "status": "translated"}
        for index in range(paragraphs)
    ]
    core.save_job_state(name, state)
    return name


def _time_load(job_id: str) -> float:
    start = time.perf_counter()
    core.load_job_state(job_id)
    return (time.perf_counter() - start) * 1000.0


def main() -> int:
    old = core.OUTPUT_DIR
    with tempfile.TemporaryDirectory(prefix="cache-bench-") as tmp:
        core.OUTPUT_DIR = Path(tmp)
        repo.invalidate_cache()
        try:
            first = _make_task(Path(tmp), "bench-one")
            second = _make_task(Path(tmp), "bench-two")
            third = _make_task(Path(tmp), "bench-three")
            cold = [_time_load(job) for job in (first, second)]
            repo.invalidate_cache()
            cold = [_time_load(job) for job in (first, second)]
            hits = []
            for _ in range(6):
                for job in (first, second):
                    hits.append(_time_load(job))
            _time_load(third)  # evicts the oldest entry
            after_evict = _time_load(first)
        finally:
            core.OUTPUT_DIR = old
            repo.invalidate_cache()
    print(f"cold open (first read): {statistics.median(cold):.1f} ms "
          f"(samples: {', '.join(f'{value:.1f}' for value in cold)})")
    print(f"switch between the two cached tasks: {statistics.median(hits):.1f} ms "
          f"(max {max(hits):.1f} ms, n={len(hits)})")
    print(f"first open after the third task evicted the older entry: {after_evict:.1f} ms")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
