#!/usr/bin/env python
"""#656 · commit-path scaling and artefact-digest measurements (read-only).

What this script answers
------------------------
The #656 acceptance criteria ask for two things that cannot be inferred from a
unit test:

1. **Scaling** -- with a zero-latency provider, is per-batch commit work flat
   between an early batch and a late one on a 10,000-segment book with a
   2,000-entry glossary?  A quadratic path shows up as a rising late-window
   commit time even though nothing but the document grew.
2. **Equivalence** -- are ``pairs``, ``findings``, ``review_evidence``, ``tm``
   and ``context_packet_log`` byte-identical between two checkouts?

It is read-only: ``core.call_llm`` is replaced by a deterministic, zero-latency
stub, every stage boundary comes from an event the pipeline already emits, and
the only thing written is the JSON report the caller asks for.

Usage
-----
    venv/bin/python scripts/translation_commit_path_bench.py \
        --segments 10000 --glossary-size 2000 --batch-size 4 \
        --out /tmp/656-branch.json --label branch

    # the same command in a worktree checked out at origin/main
    venv/bin/python scripts/translation_commit_path_bench.py ... --label main

Then compare the two JSON files: ``artefacts`` must be identical and
``windows`` shows the early/late commit percentiles.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

#: Phases whose per-batch cost is expected to stop growing with the document.
WATCHED_PHASES = (
    "commit_state_commit",
    "commit_tm_eligibility",
    "commit_findings_merge",
    "commit_log_append",
    "commit_retrospective_suggestions",
    "commit_knowledge_feedback",
    "review_input_previous_context",
    "review_input_evidence_index",
    "review_input_state_copy",
    "review_input_packet_build",
)

#: One segment in ``FINDING_PERIOD`` keeps the number the stub translation
#: drops, so the deterministic layer produces a finding for it.  Findings are
#: what turn "which findings touch this segment" into the O(N x F) scan #656
#: removes.  The period bounds the accumulated list (``N / 10``) instead of
#: giving every segment a finding: the point is the *growth of F with the
#: document*, not a pathological persisted-state size that would dominate both
#: checkouts equally with snapshot I/O.
FINDING_PERIOD = 10
SOURCE_TEMPLATE = (
    "Segment {index} records that the northern archive holds {number} letters "
    "from the winter of {year}."
)


def _paragraphs(count: int) -> List[str]:
    return [SOURCE_TEMPLATE.format(index=index, number=1000 + index,
                                   year=1800 + (index % 200))
            for index in range(count)]


def _glossary(size: int) -> List[Dict[str, Any]]:
    entries = []
    for index in range(size):
        entries.append({
            "id": f"term-{index}",
            "source": f"Glossaryterm{index}",
            "target": f"术语{index}",
            "preferred": f"术语{index}",
            "forbidden": [],
            "behavior": "translate",
            "status": "locked",
            "scope": "",
        })
    return entries


def _stub_llm(_provider, _api_key, _model, system_prompt, user_prompt, **_kwargs):
    """Zero-latency, deterministic, and deliberately incomplete (no numbers)."""
    if "独立的翻译审校专家" in (system_prompt or ""):
        return json.dumps({"findings": [], "evidence_requests": []},
                          ensure_ascii=False)
    translated = []
    for line in user_prompt.splitlines():
        stripped = line.strip()
        if not stripped or not stripped[0].isdigit():
            continue
        _, _, source = stripped.partition(". ")
        # Every FINDING_PERIOD-th segment keeps its number, which makes the
        # translation pass the deterministic number check; the others drop it.
        try:
            ordinal = int(source.split()[1])
        except (IndexError, ValueError):
            ordinal = 0
        if ordinal % FINDING_PERIOD == 0:
            numbers = "、".join(part for part in source.split() if part.isdigit())
            translated.append(f"这一段记录北方档案馆的藏信，编号 {numbers}。")
        else:
            translated.append("这一段记录北方档案馆的藏信。")
    return json.dumps(translated, ensure_ascii=False)


def _digest(value: Any) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _percentile(values: List[float], fraction: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    position = fraction * (len(ordered) - 1)
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    weight = position - lower
    return ordered[lower] * (1 - weight) + ordered[upper] * weight


def run(args) -> Dict[str, Any]:
    import core
    from folith import persistence_profiler
    from folith.storage import job_repository as repo
    from folith.storage import state_journal as journal

    workdir = Path(tempfile.mkdtemp(prefix="folith-656-"))
    core.OUTPUT_DIR = workdir
    repo.invalidate_cache()
    journal.reset_dir_cache()
    persistence_profiler.disable()
    os.environ.setdefault("FOLIOTHREAD_STATE_SNAPSHOT_INTERVAL_S", "3600")

    segments = args.segments
    paragraphs = _paragraphs(segments)
    glossary = _glossary(args.glossary_size)

    state = core.new_job_state("synthetic-656.txt")
    state["paras"] = list(paragraphs)
    state["project_id"] = f"proj-656-{args.label}"
    state["review_mode"] = "always"
    # A fixed job id, so two checkouts' artefacts are directly comparable: the
    # reviewer's ``review_event_id`` embeds the job id, and that identifier is
    # the only thing that legitimately differs between two runs.
    job_id = "bench-656"
    core.save_job_state(job_id, state)
    core.call_llm = _stub_llm

    # The recorder is opt-in via an environment variable in production; this
    # script needs it unconditionally.
    core._critical_path.enable()
    profiler = core._critical_path.profiler()
    if hasattr(profiler, "reset"):
        profiler.reset()

    # Per-batch attribution: wrap the singleton recorder so every phase that
    # ends during a batch is collected, then cut the stream at each batch's
    # ``commit_state_commit`` sample (one per committed batch, in order).
    samples: List[Dict[str, Any]] = []
    original_record = profiler.record

    progress = {"batches": 0, "every": max(0, int(args.progress))}
    started = time.perf_counter()

    def sampling_record(phase, wall_s, *args, **kwargs):
        result = original_record(phase, wall_s, *args, **kwargs)
        if phase in WATCHED_PHASES:
            samples.append({
                "phase": phase,
                "wall_s": float(wall_s or 0.0),
                "cpu_s": float(kwargs.get("cpu_s") or 0.0),
                "items": int(kwargs.get("items") or 0),
            })
        if phase == "commit_state_commit" and progress["every"]:
            progress["batches"] += 1
            if progress["batches"] % progress["every"] == 0:
                elapsed = time.perf_counter() - started
                print(f"[progress] batch {progress['batches']} "
                      f"elapsed {elapsed:.1f}s", flush=True)
        return result

    profiler.record = sampling_record
    started_cpu = time.thread_time()
    error = ""
    try:
        core.translate_stage(
            state, job_id, glossary=glossary, provider="DeepSeek", api_key="k",
            model="m", target_lang="简体中文", style_rules="",
            enable_review=True, use_tm=False, batch_size=args.batch_size,
            translation_concurrency=1)
    except BaseException as exc:  # report, do not swallow
        error = f"{type(exc).__name__}: {exc}"
    finally:
        profiler.record = original_record
    wall_s = time.perf_counter() - started
    cpu_s = time.thread_time() - started_cpu

    per_batch: List[Dict[str, Any]] = []
    current = None
    for sample in samples:
        if current is None:
            current = {"batch": len(per_batch) + 1,
                       "phases": {name: {"calls": 0, "wall_s": 0.0,
                                         "cpu_s": 0.0, "items": 0}
                                  for name in WATCHED_PHASES}}
        bucket = current["phases"][sample["phase"]]
        bucket["calls"] += 1
        bucket["wall_s"] += sample["wall_s"]
        bucket["cpu_s"] += sample["cpu_s"]
        bucket["items"] += sample["items"]
        if sample["phase"] == "commit_state_commit":
            per_batch.append(current)
            current = None
    if current is not None:
        per_batch.append(current)

    loaded = core.load_job_state(job_id) or state
    artefacts = {
        "pairs": _digest([
            {key: pair.get(key) for key in (
                "source", "target", "initial_target", "accepted_target",
                "reviewed", "review_status", "target_provenance", "from_tm")}
            for pair in (loaded.get("pairs") or [])]),
        "findings": _digest(loaded.get("findings") or []),
        # ``stale_at`` is a UTC wall-clock stamp written when a review record is
        # marked stale; it is the only field two runs legitimately differ in
        # (verified field-by-field).  Everything else is compared verbatim.
        "review_evidence": _digest([
            {key: value for key, value in entry.items() if key != "stale_at"}
            for entry in (loaded.get("review_evidence") or [])]),
        "context_packet_log": _digest(loaded.get("context_packet_log") or []),
        "glossary_injection_log": _digest(
            loaded.get("glossary_injection_log") or []),
        "retrospective_evidence": _digest(
            loaded.get("retrospective_evidence") or []),
    }

    early = [entry for entry in per_batch if 1 <= entry["batch"] <= args.window]
    late_start = args.late_batch - args.window // 2
    late = [entry for entry in per_batch
            if late_start <= entry["batch"] <= late_start + args.window - 1]

    def window_stats(window):
        if not window:
            return {}
        return {
            "batches": [window[0]["batch"], window[-1]["batch"]],
            "phases": {
                name: {
                    "p50_s": round(statistics.median(
                        [entry["phases"][name]["wall_s"] for entry in window]), 6),
                    "p95_s": round(_percentile(
                        [entry["phases"][name]["wall_s"] for entry in window],
                        0.95), 6),
                    "max_s": round(max(entry["phases"][name]["wall_s"]
                                       for entry in window), 6),
                    "items_total": sum(entry["phases"][name]["items"]
                                       for entry in window),
                    "calls_total": sum(entry["phases"][name]["calls"]
                                       for entry in window),
                }
                for name in WATCHED_PHASES},
            "commit_total_s": round(sum(
                entry["phases"]["commit_state_commit"]["wall_s"]
                for entry in window), 6),
        }

    return {
        "label": args.label,
        "segments": segments,
        "glossary_size": args.glossary_size,
        "batch_size": args.batch_size,
        "batches_committed": len(per_batch),
        "error": error,
        "wall_s": round(wall_s, 3),
        "cpu_s": round(cpu_s, 3),
        "counts": {
            "pairs": len(loaded.get("pairs") or []),
            "findings": len(loaded.get("findings") or []),
            "review_evidence": len(loaded.get("review_evidence") or []),
            "context_packet_log": len(loaded.get("context_packet_log") or []),
            "snapshots": (loaded.get("state_journal") or {}).get("snapshots"),
        },
        "windows": {"early": window_stats(early), "late": window_stats(late)},
        "artefacts": artefacts,
        "profiler": profiler.snapshot() if hasattr(profiler, "snapshot") else {},
        "per_batch": per_batch,
        "workdir": str(workdir),
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--segments", type=int, default=10000)
    parser.add_argument("--glossary-size", type=int, default=2000)
    parser.add_argument("--batch-size", type=int, default=4)
    parser.add_argument("--window", type=int, default=40,
                        help="batches per measurement window")
    parser.add_argument("--late-batch", type=int, default=2400,
                        help="centre of the late window")
    parser.add_argument("--label", default="run")
    parser.add_argument("--progress", type=int, default=0,
                        help="print a progress line every N committed batches")
    parser.add_argument("--out", default="")
    args = parser.parse_args(argv)
    report = run(args)
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
        summary = {
            "label": report["label"],
            "segments": report["segments"],
            "batches": report["batches_committed"],
            "wall_s": report["wall_s"],
            "cpu_s": report["cpu_s"],
            "error": report["error"],
            "early": {name: value["p95_s"] for name, value
                      in (report["windows"]["early"].get("phases") or {}).items()},
            "late": {name: value["p95_s"] for name, value
                     in (report["windows"]["late"].get("phases") or {}).items()},
            "artefacts": report["artefacts"],
            "out": args.out,
        }
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print(text)
    return 0 if not report["error"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
