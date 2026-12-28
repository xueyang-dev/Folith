"""#647 evidence: sectioned scheduling — continuity and wall time.

Synthetic multi-section document + deterministic provider mock. Two runs of the
same real ``core.translate_stage`` path:

* ``window`` — the pre-#647 scheduling, reproduced exactly by forcing a single
  section group (the code falls back to the historic ``concurrency * 2`` batch
  prefetch);
* ``sectioned`` — the new scheduler: sections in parallel, batches inside a
  section sequential.

For every request the mock records which previous targets the rendered prompt
carried, so "did batch N+1 see batch N's translation?" is a fact, not a
narrative.  The provider sleeps a fixed amount per call, so wall time reflects
scheduling rather than model variance.

Run: ``venv/bin/python scripts/evidence_647_batching.py``
"""
from __future__ import annotations

import json
import re
import statistics
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import core  # noqa: E402
from folith.batch_alignment import numbered_prompt  # noqa: E402
from folith.engine import section_scheduler as scheduler  # noqa: E402

#: Document shapes: (sections, segments per section).  ``6`` is the worst case
#: for the scheduling tail (fewer sections than ``2 * concurrency``); 12 and 24
#: are realistic chapter counts.
SHAPES = ((6, 10), (6, 20), (12, 10), (24, 10))
BATCH_SIZE = 4
CONCURRENCY = 4
PROVIDER_DELAY_S = 0.30
REPEATS = 3

_CURRENT = "【待翻译段落（按序号返回等长数组）】"
_PREVIOUS = "【前文已接受译文连续性】"


def _paragraphs(sections, per_section):
    return [f"第{index}段：这是用于 #647 证据的合成原文，编号 {index}。"
            for index in range(sections * per_section)]


def _units(sections, per_section):
    return [{"unit_id": f"unit-{number + 1}",
             "start_segment": number * per_section,
             "end_segment": (number + 1) * per_section - 1}
            for number in range(sections)]


def _current_indexes(prompt, paragraphs):
    body = numbered_prompt(prompt).split(_CURRENT, 1)[-1]
    sources = [line.split(". ", 1)[1].strip() for line in body.splitlines()
               if re.match(r"^\d+\. ", line.strip())]
    return [paragraphs.index(source) for source in sources if source in paragraphs]


def _previous_indexes(prompt):
    if _PREVIOUS not in prompt:
        return []
    body = numbered_prompt(prompt).split(_PREVIOUS, 1)[1].split("【后文原文上下文】", 1)[0]
    return [int(index) for index in re.findall(r"段 (\d+) \[[a-z_]+\]", body)]


class RecordingProvider:
    def __init__(self, paragraphs):
        self.paragraphs = paragraphs
        self.requests = []
        self._lock = threading.Lock()

    def __call__(self, provider, api_key, model, system_prompt, user_prompt, **kwargs):
        started = time.perf_counter()
        current = _current_indexes(user_prompt, self.paragraphs)
        previous = _previous_indexes(user_prompt)
        if current:
            time.sleep(PROVIDER_DELAY_S)
        finished = time.perf_counter()
        with self._lock:
            self.requests.append({"current": current, "previous": previous,
                                  "started": started, "finished": finished})
        return json.dumps([f"译文 {index}" for index in current])


def _force_window_path(monkeypatch_target):
    """Reproduce the pre-#647 scheduling: one group ⇒ the windowed prefetch."""
    original = monkeypatch_target.plan_section_groups

    def _single_group(batches, sections, *, start_batch=0):
        return [scheduler.SectionGroup(None, tuple(range(start_batch, len(batches))))]

    monkeypatch_target.plan_section_groups = _single_group
    return original


def _run_once(label, *, window_path: bool, sections: int, per_section: int):
    paragraphs = _paragraphs(sections, per_section)
    units = _units(sections, per_section)
    job_id = f"evidence-647-{label}-{int(time.time() * 1000)}"
    output_dir = Path(tempfile.mkdtemp(prefix=f"folith-647-{label}-"))
    core.OUTPUT_DIR = output_dir

    state = core.new_job_state("synthetic-647.docx")
    state.update({"paras": paragraphs, "pairs": [], "p1_done": True,
                  "p2_done": False, "target_lang": "简体中文",
                  "semantic_units": units})
    core.save_job_state(job_id, state)

    provider = RecordingProvider(paragraphs)
    core.call_llm = provider

    original = None
    if window_path:
        original = _force_window_path(scheduler)
    started = time.perf_counter()
    try:
        result = core.translate_stage(
            state, job_id, glossary=[], provider="DeepSeek", api_key="k",
            model="m", target_lang="简体中文", style_rules="",
            enable_review=False, use_tm=False, knowledge_feedback=False,
            batch_size=BATCH_SIZE, translation_concurrency=CONCURRENCY,
            use_translation_cache=False,
        )
    finally:
        if original is not None:
            scheduler.plan_section_groups = original
    wall = time.perf_counter() - started

    batches = []
    offset = 0
    for batch in core.make_batches(paragraphs, BATCH_SIZE,
                                   core.TRANSLATION_MAX_BATCH_CHARS, semantic_units=units):
        batches.append((offset, offset + len(batch) - 1))
        offset += len(batch)

    by_first = {}
    for request in provider.requests:
        if request["current"]:
            by_first[request["current"][0]] = request

    rows = []
    for number, (start, end) in enumerate(batches):
        request = by_first.get(start)
        previous = tuple(request["previous"]) if request else ()
        rows.append({"batch": number, "segments": [start, end],
                     "previous_targets": list(previous)})

    # Continuity: does a batch see the *previous* batch's last segment when both
    # belong to the same section?
    def section_of(index):
        return index // per_section

    checked = 0
    visible = 0
    gaps = []
    for number in range(1, len(batches)):
        start, _ = batches[number]
        previous_start, previous_end = batches[number - 1]
        if section_of(start) != section_of(previous_start):
            continue
        checked += 1
        request = by_first.get(start)
        previous = tuple(request["previous"]) if request else ()
        if previous_end in previous:
            visible += 1
        else:
            gaps.append({"batch": number, "expected_previous_segment": previous_end,
                         "saw": list(previous)})

    scheduling = (result.get("batch_plan") or {}).get("scheduling") or {}
    return {
        "label": label,
        "sections_planned": sections,
        "segments_per_section": per_section,
        "mode": scheduling.get("mode", "window_prefetch"),
        "sections": scheduling.get("sections"),
        "lanes": scheduling.get("lanes"),
        "batches": len(batches),
        "requests": len(provider.requests),
        "wall_seconds": round(wall, 3),
        "continuity_checked": checked,
        "continuity_visible": visible,
        "continuity_gaps": gaps,
        "batch_rows": rows,
        "commit_order_ok": [event["batch"] for event in
                            core._checkpoint.read_events(core.job_dir(job_id))
                            if event.get("phase") == "state_commit_done"]
                           == list(range(len(batches))),
    }


def main():
    report = {"config": {"shapes": SHAPES, "batch_size": BATCH_SIZE,
                         "concurrency": CONCURRENCY,
                         "provider_delay_s": PROVIDER_DELAY_S, "repeats": REPEATS},
              "shapes": {}}
    for sections, per_section in SHAPES:
        shape = f"{sections}x{per_section}"
        results = {}
        for mode, window_path in (("window", True), ("sectioned", False)):
            runs = [_run_once(f"{mode}-{shape}", window_path=window_path,
                              sections=sections, per_section=per_section)
                    for _ in range(REPEATS)]
            representative = runs[0]
            representative["wall_seconds_all"] = [run["wall_seconds"] for run in runs]
            representative["wall_seconds_median"] = round(
                statistics.median(run["wall_seconds"] for run in runs), 3)
            results[mode] = representative
        window, sectioned = results["window"], results["sectioned"]
        report["shapes"][shape] = {
            "summary": {mode: {key: run[key] for key in (
                "mode", "sections", "lanes", "batches", "requests",
                "wall_seconds_median", "continuity_checked", "continuity_visible",
                "commit_order_ok")}
                for mode, run in results.items()},
            "wall_ratio": round(sectioned["wall_seconds_median"]
                                / window["wall_seconds_median"], 3),
            "gaps": {mode: run["continuity_gaps"] for mode, run in results.items()},
            "batches": {mode: run["batch_rows"] for mode, run in results.items()},
        }
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
