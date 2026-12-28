"""End-to-end pipeline tests for section-aware batch scheduling (#647).

These tests drive the real ``core.translate_stage`` (not the scheduler in
isolation) with a deterministic provider mock, because the acceptance criterion
is about what the *request* contains: under ``translation_concurrency > 1`` the
next batch of a section must see the previous batch's freshly produced
translation as ``recent_target_context``, while commits and the journal stay in
global batch order.

The synthetic document has three semantic units (sections) of four segments
each, ``batch_size=2`` — so two batches per section — and a mock that records,
for every request, which previous targets the prompt actually carried.
"""
from __future__ import annotations

import json
import re
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import core  # noqa: E402

SECTIONS = 3
SEGMENTS_PER_SECTION = 4
BATCH_SIZE = 2

_PREVIOUS_SECTION = "【前文已接受译文连续性】"
_CURRENT_SECTION = "【待翻译段落（按序号返回等长数组）】"


def _paragraphs():
    return [f"Source segment {index} of the synthetic book." for index in
            range(SECTIONS * SEGMENTS_PER_SECTION)]


def _semantic_units():
    return [
        {"unit_id": f"unit-{number + 1}",
         "start_segment": number * SEGMENTS_PER_SECTION,
         "end_segment": number * SEGMENTS_PER_SECTION + SEGMENTS_PER_SECTION - 1}
        for number in range(SECTIONS)
    ]


def _previous_target_indexes(user_prompt: str):
    """Segment indexes the prompt carried in the previous-target continuity block."""
    if _PREVIOUS_SECTION not in user_prompt:
        return []
    body = user_prompt.split(_PREVIOUS_SECTION, 1)[1]
    body = body.split("【后文原文上下文】", 1)[0]
    return [int(index) for index in re.findall(r"段 (\d+) \[[a-z_]+\]", body)]


def _current_indexes(user_prompt: str, paragraphs):
    """Global segment indexes of the batch this request is translating."""
    body = user_prompt.split(_CURRENT_SECTION, 1)[-1]
    sources = re.findall(r"(?m)^【(?:条目|待译条目|待译项|ITEM-TAG)\s*\d+】\n([^\n]*)", body)
    if not sources:
        sources = [line.split(". ", 1)[1].strip() for line in body.splitlines()
                   if re.match(r"^\d+\. ", line.strip())]
    return [paragraphs.index(source.strip()) for source in sources if source.strip() in paragraphs]


class _RecordingProvider:
    """Deterministic provider that records the previous-target block per request."""

    def __init__(self, paragraphs, *, delay=0.0, fail_at=None):
        self.paragraphs = paragraphs
        self.delay = delay
        self.fail_at = fail_at
        self.requests = []          # (current_indexes, previous_indexes)
        self._lock = threading.Lock()

    def __call__(self, provider, api_key, model, system_prompt, user_prompt, **kwargs):
        current = _current_indexes(user_prompt, self.paragraphs)
        previous = _previous_target_indexes(user_prompt)
        with self._lock:
            self.requests.append((tuple(current), tuple(previous)))
        if self.delay:
            time.sleep(self.delay)
        if self.fail_at is not None and current and current[0] == self.fail_at:
            raise RuntimeError("mock provider failure")
        return json.dumps([f"译文 {index}" for index in current])

    def by_first_index(self):
        return {current[0]: previous for current, previous in self.requests if current}


def _new_state(job_id, *, semantic_units=True, pairs=None):
    state = core.new_job_state("sections.docx")
    state.update({
        "paras": _paragraphs(),
        "pairs": list(pairs or []),
        "p1_done": True,
        "p2_done": False,
        "target_lang": "简体中文",
    })
    if semantic_units:
        state["semantic_units"] = _semantic_units()
    core.save_job_state(job_id, state)
    return state


def _run(job_id, state, provider, *, concurrency=3, batch_size=BATCH_SIZE):
    return core.translate_stage(
        state, job_id, glossary=[], provider="DeepSeek", api_key="k",
        model="m", target_lang="简体中文", style_rules="",
        enable_review=False, use_tm=False, knowledge_feedback=False,
        batch_size=batch_size, translation_concurrency=concurrency,
        # The result cache is keyed by project, and these tests reuse the same
        # synthetic filename across two job ids; keep every request real.
        use_translation_cache=False,
    )


def _commit_events(job_id):
    events = core._checkpoint.read_events(core.job_dir(job_id))
    return [event for event in events if event.get("phase") == "state_commit_done"]


# ---------------------------------------------------------------------------
# scheduling
# ---------------------------------------------------------------------------

def test_sections_run_in_parallel_and_batches_inside_a_section_are_sequential(
        tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    paragraphs = _paragraphs()
    provider = _RecordingProvider(paragraphs, delay=0.05)
    monkeypatch.setattr(core, "call_llm", provider)
    job_id = "sectioned-parallel"
    state = _new_state(job_id)

    result = _run(job_id, state, provider, concurrency=3)

    assert result["batch_plan"]["batch_count"] == 6
    scheduling = result["batch_plan"]["scheduling"]
    assert scheduling["mode"] == "section_pipeline"
    assert scheduling["sections"] == SECTIONS
    assert scheduling["lanes"] == 3

    # One request per batch (no repair round): the deterministic checks pass.
    by_batch = provider.by_first_index()
    assert sorted(by_batch) == [0, 2, 4, 6, 8, 10]
    # Batch N+1 of a section carries batch N's just-produced translation;
    # the first batch of a section starts from the frozen resume baseline
    # (empty for a fresh job), never from a race with another section.
    assert by_batch[0] == ()
    assert by_batch[2] == (0, 1)
    assert by_batch[4] == ()
    assert by_batch[6] == (4, 5)
    assert by_batch[8] == ()
    assert by_batch[10] == (8, 9)

    # Commit order is still the global batch order.
    assert [event["batch"] for event in _commit_events(job_id)] == list(range(6))
    assert [pair["source"] for pair in result["pairs"]] == paragraphs
    assert [pair["target"] for pair in result["pairs"]] == [
        f"译文 {index}" for index in range(len(paragraphs))]


def test_a_single_section_keeps_the_windowed_batch_prefetch(tmp_path, monkeypatch):
    """No parallel unit to schedule: the historic prefetch path stays in charge."""
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    paragraphs = _paragraphs()
    provider = _RecordingProvider(paragraphs)
    monkeypatch.setattr(core, "call_llm", provider)
    job_id = "sectioned-single"
    state = _new_state(job_id)
    state["semantic_units"] = [{"unit_id": "only",
                                "start_segment": 0,
                                "end_segment": len(paragraphs) - 1}]
    core.save_job_state(job_id, state)

    result = _run(job_id, state, provider, concurrency=3)

    assert "scheduling" not in result["batch_plan"]
    assert result["batch_plan"]["concurrency"] == 3
    assert [event["batch"] for event in _commit_events(job_id)] == list(range(6))


def test_legacy_policy_tasks_keep_the_historic_window_prefetch(tmp_path, monkeypatch):
    """An already-started 0.8.4 task keeps its old requests (#644 / CX-49).

    Its prompt, temperature and context window are pinned by ``legacy_policy``;
    swapping the scheduler under a resumed task would change which translations
    the next batch sees.  It therefore stays on the windowed prefetch even when
    the document has several sections.
    """
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    paragraphs = _paragraphs()
    provider = _RecordingProvider(paragraphs)
    monkeypatch.setattr(core, "call_llm", provider)
    job_id = "sectioned-legacy"
    # Half-translated task without a recorded policy: the 0.8.4 branch.
    state = _new_state(job_id, pairs=[{"source": paragraph, "target": "旧译文"}
                                      for paragraph in paragraphs[:5]])
    result = _run(job_id, state, provider, concurrency=3)

    assert "scheduling" not in result["batch_plan"]
    assert core._translation_policy(result) == "0.8.4"
    assert [pair["source"] for pair in result["pairs"]] == paragraphs
    events = [event["batch"] for event in _commit_events(job_id)]
    assert events == sorted(events) and events, events
    assert events[-1] == 5, events


# ---------------------------------------------------------------------------
# resume after a crash in the middle of a section
# ---------------------------------------------------------------------------

def test_resume_after_a_mid_section_failure_continues_with_the_committed_prefix(
        tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    paragraphs = _paragraphs()
    failing = _RecordingProvider(paragraphs, fail_at=6)
    monkeypatch.setattr(core, "call_llm", failing)
    job_id = "sectioned-resume"
    state = _new_state(job_id)

    with pytest.raises(RuntimeError):
        _run(job_id, state, failing, concurrency=3)

    crashed = core.load_job_state(job_id)
    committed = [pair["source"] for pair in crashed["pairs"]]
    # Batch order is global: everything before the failing batch is committed,
    # nothing after it is.
    assert committed == paragraphs[:6]
    assert [event["batch"] for event in _commit_events(job_id)] == [0, 1, 2]

    resumed = core.load_job_state(job_id)
    provider = _RecordingProvider(paragraphs)
    monkeypatch.setattr(core, "call_llm", provider)
    result = _run(job_id, resumed, provider, concurrency=3)

    assert [pair["source"] for pair in result["pairs"]] == paragraphs
    # The resumed run starts at batch 3 (segment 6) and its first request sees
    # the committed prefix as the frozen baseline — the same context a
    # sequential run would have had.
    assert provider.by_first_index()[6] == (4, 5)
    assert result["batch_plan"]["scheduling"]["mode"] == "section_pipeline"
    assert [event["batch"] for event in _commit_events(job_id)] == [
        0, 1, 2, 3, 4, 5]


def test_resume_keeps_the_same_requests_for_the_untranslated_sections(
        tmp_path, monkeypatch):
    """A resumed sectioned job asks the same questions as an uninterrupted one."""
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    paragraphs = _paragraphs()

    clean_provider = _RecordingProvider(paragraphs)
    monkeypatch.setattr(core, "call_llm", clean_provider)
    clean_job = "sectioned-clean"
    clean_state = _new_state(clean_job)
    _run(clean_job, clean_state, clean_provider, concurrency=3)
    clean_requests = dict(clean_provider.by_first_index())

    failing = _RecordingProvider(paragraphs, fail_at=6)
    monkeypatch.setattr(core, "call_llm", failing)
    resume_job = "sectioned-resume-same"
    resume_state = _new_state(resume_job)
    with pytest.raises(RuntimeError):
        _run(resume_job, resume_state, failing, concurrency=3)

    provider = _RecordingProvider(paragraphs)
    monkeypatch.setattr(core, "call_llm", provider)
    _run(resume_job, core.load_job_state(resume_job), provider, concurrency=3)
    resumed_requests = dict(provider.by_first_index())

    # Batches 0-2 were already committed by the crashed run; the resumed run
    # must produce exactly the same context for batches 3-5 as the clean run.
    for first_index in (6, 8, 10):
        assert resumed_requests[first_index] == clean_requests[first_index]


def test_the_scheduling_marker_is_persisted_before_the_first_batch(tmp_path, monkeypatch):
    """A hard crash before the first cadence snapshot must still resume sectioned.

    ``translate_stage`` takes one ``journal_baseline`` snapshot before the first
    batch; journal replay restores only what that snapshot held.  The scheduling
    marker therefore has to be written *before* it, otherwise a killed worker
    resumes into the windowed prefetch and quietly changes the requests (CX-57
    observation).
    """
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    paragraphs = _paragraphs()
    provider = _RecordingProvider(paragraphs)
    monkeypatch.setattr(core, "call_llm", provider)
    job_id = "sectioned-marker"
    state = _new_state(job_id)

    scheduling_at_save = []
    original_save = core.save_job_state

    def capture_save(target_job_id, job_state, *args, **kwargs):
        if target_job_id == job_id:
            scheduling_at_save.append(
                dict(((job_state or {}).get("batch_plan") or {}).get("scheduling") or {}))
        return original_save(target_job_id, job_state, *args, **kwargs)

    monkeypatch.setattr(core, "save_job_state", capture_save)
    _run(job_id, state, provider, concurrency=3)

    assert scheduling_at_save, "the stage never persisted its state"
    assert scheduling_at_save[0].get("mode") == "section_pipeline", scheduling_at_save[0]
    assert all(item.get("mode") == "section_pipeline" for item in scheduling_at_save)


def test_uneven_chapters_keep_each_sections_own_previous_targets(tmp_path, monkeypatch):
    """#657: dynamic lane claiming must not leak another section into the prompt.

    Six chapters of 10/8/6/4/2/2 segments (batch_size 2, concurrency 4) exercise
    the uneven-chapter path: lanes claim chapters dynamically and the in-flight
    window widens.  Each batch must still see only its own chapter's earlier
    translations, and commits stay in global batch order.
    """
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    sizes = [10, 8, 6, 4, 2, 2]
    sections, start = [], 0
    for number, size in enumerate(sizes):
        sections.append({"unit_id": f"unit-{number + 1}",
                         "start_segment": start, "end_segment": start + size - 1})
        start += size
    paragraphs = [f"Source segment {index} of the uneven book."
                  for index in range(sum(sizes))]
    provider = _RecordingProvider(paragraphs, delay=0.01)
    monkeypatch.setattr(core, "call_llm", provider)
    job_id = "sectioned-uneven"
    state = core.new_job_state("uneven.docx")
    state.update({"paras": paragraphs, "pairs": [], "p1_done": True,
                  "p2_done": False, "target_lang": "简体中文",
                  "semantic_units": sections})
    core.save_job_state(job_id, state)

    result = _run(job_id, state, provider, concurrency=4, batch_size=2)

    assert result["batch_plan"]["scheduling"]["mode"] == "section_pipeline"
    assert result["batch_plan"]["scheduling"]["sections"] == len(sizes)
    owner = {}
    for number, section in enumerate(sections):
        for index in range(section["start_segment"], section["end_segment"] + 1):
            owner[index] = number
    by_batch = provider.by_first_index()
    assert sorted(by_batch) == list(range(0, len(paragraphs), 2))
    for first, previous in by_batch.items():
        section = owner[first]
        assert all(owner[index] == section for index in previous), (first, previous)
        if first > sections[section]["start_segment"]:
            assert {first - 2, first - 1} <= set(previous), (first, previous)
        else:
            assert previous == (), (first, previous)
    assert [event["batch"] for event in _commit_events(job_id)] == list(range(16))
    assert [pair["target"] for pair in result["pairs"]] == [
        f"译文 {index}" for index in range(len(paragraphs))]
