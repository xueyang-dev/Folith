"""Deterministic pre-review gating: unit rules and pipeline behaviour.

The gate exists so review tokens are spent only where review can add value.
These tests lock the two properties that matter:

* the rule itself (which signals force review, which batch may be skipped);
* the *provenance contract* — a skipped batch is never reported as reviewed,
  approved, or translation-memory eligible, in ``always`` mode nothing changes,
  and a resume never re-reviews or re-skips a committed batch.

Measured evidence for the policy lives in
``docs/review-efficiency-pass.md``; this module only pins the behaviour.
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Sequence

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from offline_provider import prompt_sources  # noqa: E402
import core  # noqa: E402
from folith import review_gate as _gate  # noqa: E402
from folith import translation_evidence as _evidence  # noqa: E402

TRANSLATOR_MARKER = "专业翻译人员"
REVIEW_MARKER = "独立的翻译审校专家"
KNOWLEDGE_MARKER = "翻译流知识抽取器"
REPAIR_MARKER = "问题清单"

REVIEW_CLEAN = json.dumps({"findings": [], "evidence_requests": []},
                          ensure_ascii=False)

SEGMENTS = [
    "Space has become an important component of economic development.",
    "Germany has emerged as one of Europe's leading space nations.",
    "The European Space Agency coordinates European space activities.",
    "Urban air mobility introduces new operational challenges.",
    "Battery capacity and weight trade off against each other.",
    "Vertiports are required for take-off and landing operations.",
    "Artemis is a lunar exploration programme led by NASA.",
    "The European Service Module supports propulsion and power.",
]
TARGETS = [
    "太空已成为经济发展的重要组成部分。",
    "德国已成为欧洲领先的航天国家之一。",
    "欧洲空间局负责协调欧洲的航天活动。",
    "城市空中交通带来了新的运营挑战。",
    "电池容量与重量之间存在权衡。",
    "垂直起降场是起降运行所必需的。",
    "阿尔忒弥斯计划是由美国国家航空航天局主导的月球探索项目。",
    "欧洲服务舱为推进与供电提供支持。",
]

LOCKED_TERM = {
    "id": "term-esa",
    "source": "European Space Agency",
    "target": "欧洲空间局",
    "preferred": "欧洲空间局",
    "forbidden": [],
    "behavior": "translate",
    "status": "locked",
    "scope": "global",
    "note": "",
}


class ScriptedProvider:
    """Deterministic provider; only the review role is interesting here."""

    def __init__(self, *, targets: Dict[str, str], review_payload: str = REVIEW_CLEAN,
                 review_after_batch: int = 0) -> None:
        self.targets = dict(targets)
        self.review_payload = review_payload
        self.review_after_batch = review_after_batch
        self.calls: List[Dict[str, Any]] = []
        self.review_calls = 0
        self.translation_batches = 0

    def classify(self, system_prompt: str, user_prompt: str) -> str:
        system_prompt = system_prompt or ""
        if REVIEW_MARKER in system_prompt:
            return "review"
        if KNOWLEDGE_MARKER in system_prompt:
            return "auxiliary"
        if REPAIR_MARKER in (user_prompt or ""):
            return "repair"
        if TRANSLATOR_MARKER in system_prompt:
            return "translation"
        return "unknown"

    def __call__(self, provider, api_key, model, system_prompt, user_prompt,
                 temperature=0.1, **kwargs):
        role = self.classify(system_prompt, user_prompt)
        self.calls.append({"role": role})
        if role == "review":
            self.review_calls += 1
            return self.review_payload
        if role == "auxiliary":
            return "[]"
        sources = prompt_sources(user_prompt)
        if role == "translation":
            self.translation_batches += 1
            return json.dumps(
                [self.targets.get(s, "") for s in sources], ensure_ascii=False)
        if role == "repair":
            return json.dumps(
                [self.targets.get(s, "") for s in sources], ensure_ascii=False)
        return json.dumps([], ensure_ascii=False)


def test_prompt_sources_preserves_real_list_numbers():
    assert prompt_sources("1. First\n2. Second") == ["First", "Second"]
    assert prompt_sources("【待译条目 1】\n3. First\n【待译条目 2】\nSecond") == [
        "3. First", "Second"]
    assert prompt_sources("【条目 1】\n原文：First\n译文：译文") == ["First"]


def _run(tmp_path: Path, *, provider: ScriptedProvider, review_mode: str,
         job_id: str = "gate-job", existing_state: Dict[str, Any] | None = None,
         enable_review: bool = True, batch_size: int = 2) -> Dict[str, Any]:
    core.OUTPUT_DIR = tmp_path
    state = existing_state if existing_state is not None \
        else core.new_job_state("gate.txt")
    if existing_state is None:
        state["paras"] = list(SEGMENTS)
        state["target_lang"] = "简体中文"
        state["pairs"] = []
        # A frozen glossary is what production freezes before translation; the
        # review-truth reconciler compares the persisted glossary hash against
        # the one each review event recorded.
        from folith import models as _models
        state["glossary_frozen"] = {
            "entries": [dict(LOCKED_TERM)],
            "glossary_hash": _models.glossary_hash(
                _models.normalize_glossary([dict(LOCKED_TERM)])),
        }
    state["review_mode"] = review_mode
    state["style_rules"] = ""
    original = core.call_llm
    core.call_llm = provider
    try:
        core.translate_stage(
            state, job_id, [dict(LOCKED_TERM)], "Benchmark", "key", "model",
            "简体中文", "", enable_review=enable_review, use_tm=True,
            batch_size=batch_size, max_batch_chars=100000,
            translation_concurrency=1, review_mode=review_mode)
    finally:
        core.call_llm = original
    return state


# --------------------------------------------------------------------------- #
# The rule itself
# --------------------------------------------------------------------------- #

def test_clean_batch_is_skipped():
    signals = _gate.batch_signals_from_context(
        findings=[{"severity": "informational"}],
        batch_pairs=[{"target": "译文", "from_tm": False}],
        segment_ids=[0, 1])
    assert _gate.should_run_independent_review(signals) == (False, "clean_deterministic")


def test_blocking_finding_forces_review():
    signals = _gate.batch_risk_signals(findings=[{"severity": "blocking"}])
    assert _gate.should_run_independent_review(signals) == (
        True, "blocking deterministic finding in batch")


def test_actionable_finding_forces_review():
    signals = _gate.batch_risk_signals(findings=[{"severity": "actionable"}])
    assert _gate.should_run_independent_review(signals)[0] is True


def test_terminology_conflict_forces_review():
    # A locked-term violation surfaces as an actionable deterministic finding.
    signals = _gate.batch_signals_from_context(
        findings=[{"severity": "actionable", "category": "terminology_consistency"}],
        batch_pairs=[{"target": "译文", "from_tm": False}],
        segment_ids=[0])
    assert _gate.should_run_independent_review(signals)[0] is True


def test_malformed_translation_forces_review():
    signals = _gate.batch_signals_from_context(
        batch_pairs=[{"target": "", "from_tm": False}], segment_ids=[0])
    assert _gate.should_run_independent_review(signals) == (
        True, "empty, truncated or structurally invalid target")


def test_repair_attempt_forces_review():
    signals = _gate.batch_risk_signals(repair_attempted=True)
    assert _gate.should_run_independent_review(signals) == (
        True, "deterministic repair changed this batch")


def test_protocol_failure_forces_review():
    signals = _gate.batch_risk_signals(protocol_failure=True)
    assert _gate.should_run_independent_review(signals)[0] is True


def test_entity_conflict_forces_review():
    signals = _gate.batch_signals_from_context(
        batch_pairs=[{"target": "译文", "from_tm": False}],
        findings_all=[{"type": "entity_conflict", "segment_id": 3}],
        segment_ids=[2, 3])
    assert _gate.should_run_independent_review(signals)[0] is True


def test_already_reviewed_tm_content_is_never_re_reviewed():
    signals = _gate.batch_signals_from_context(
        batch_pairs=[{"target": "已审校译文", "from_tm": True}], segment_ids=[0])
    assert _gate.should_run_independent_review(signals) == (
        False, "already_reviewed_tm")


@pytest.mark.default_review_mode
def test_unknown_review_mode_falls_back_to_default_risk_selective():
    assert _gate.DEFAULT_REVIEW_MODE == _gate.REVIEW_MODE_RISK_SELECTIVE
    assert _gate.resolve_review_mode() == _gate.REVIEW_MODE_RISK_SELECTIVE
    assert _gate.resolve_review_mode("nonsense") == _gate.REVIEW_MODE_RISK_SELECTIVE
    # A task that recorded ``always`` keeps it.
    assert _gate.resolve_review_mode(None, None, {"review_mode": "always"}) ==         _gate.REVIEW_MODE_ALWAYS
    assert _gate.resolve_review_mode(None, {"review_mode": "risk_selective"}) == \
        _gate.REVIEW_MODE_RISK_SELECTIVE
    assert _gate.resolve_review_mode(None, None, {"review_mode": "risk_selective"}) == \
        _gate.REVIEW_MODE_RISK_SELECTIVE
    assert _gate.resolve_review_mode("always", {"review_mode": "risk_selective"}) == \
        _gate.REVIEW_MODE_ALWAYS


# --------------------------------------------------------------------------- #
# Pipeline behaviour
# --------------------------------------------------------------------------- #

def test_always_mode_reviews_every_batch(tmp_path):
    provider = ScriptedProvider(targets=dict(zip(SEGMENTS, TARGETS)))
    state = _run(tmp_path, provider=provider, review_mode=_gate.REVIEW_MODE_ALWAYS)
    assert provider.translation_batches == 4
    assert provider.review_calls == 4
    assert state["review_stats"]["batches_reviewed"] == 4
    assert state["review_stats"].get("batches_skipped_low_risk", 0) == 0
    assert all(p["review_status"] == "reviewed_clean" for p in state["pairs"])


@pytest.mark.default_review_mode
def test_new_task_without_explicit_mode_defaults_to_selective(tmp_path):
    provider = ScriptedProvider(targets=dict(zip(SEGMENTS, TARGETS)))
    core.OUTPUT_DIR = tmp_path
    state = core.new_job_state("gate.txt")
    state["paras"] = list(SEGMENTS)
    state["target_lang"] = "简体中文"
    state["pairs"] = []
    state["style_rules"] = ""
    original = core.call_llm
    core.call_llm = provider
    try:
        core.translate_stage(
            state, "default-mode-job", [], "Benchmark", "key", "model",
            "简体中文", "", enable_review=True, use_tm=True, batch_size=2,
            max_batch_chars=100000, translation_concurrency=1)
    finally:
        core.call_llm = original
    assert state["review_mode"] == _gate.REVIEW_MODE_RISK_SELECTIVE
    assert provider.review_calls == 0
    assert all(p["review_status"] == _gate.SKIPPED_LOW_RISK for p in state["pairs"])
    assert all(p["reviewed"] is False for p in state["pairs"])


def test_selective_mode_skips_clean_batches_with_explicit_provenance(tmp_path):
    provider = ScriptedProvider(targets=dict(zip(SEGMENTS, TARGETS)))
    state = _run(tmp_path, provider=provider,
                 review_mode=_gate.REVIEW_MODE_RISK_SELECTIVE)
    assert provider.translation_batches == 4
    assert provider.review_calls == 0
    stats = state["review_stats"]
    assert stats["batches_reviewed"] == 0
    assert stats["batches_skipped_low_risk"] == 4
    assert stats["skipped_segments"] == len(SEGMENTS)
    # A skip is never presented as a review, and never earns TM eligibility.
    assert all(p["review_status"] == _gate.SKIPPED_LOW_RISK for p in state["pairs"])
    assert all(p["reviewed"] is False for p in state["pairs"])
    assert all(p.get("accepted_target") in (None, "") for p in state["pairs"])
    events = [e for e in state.get("review_evidence") or []
              if e.get("phase") == "risk_selective_skip"]
    assert len(events) == 4
    assert all(e["decision"] == _gate.SKIPPED_LOW_RISK for e in events)
    assert all(e["completion_receipt"]["status"] == _gate.SKIPPED_LOW_RISK
               for e in events)


def test_selective_mode_still_reviews_a_risky_batch(tmp_path):
    """A batch whose translation breaks a locked term must still be reviewed."""
    targets = dict(zip(SEGMENTS, TARGETS))
    targets[SEGMENTS[2]] = "该机构负责协调欧洲的航天活动。"  # drops 欧洲空间局
    provider = ScriptedProvider(targets=targets)
    state = _run(tmp_path, provider=provider,
                 review_mode=_gate.REVIEW_MODE_RISK_SELECTIVE)
    assert provider.review_calls >= 1
    reviewed = [p for p in state["pairs"]
                if p["review_status"] != _gate.SKIPPED_LOW_RISK]
    assert reviewed, "the batch carrying the terminology conflict must be reviewed"
    assert state["review_stats"]["batches_reviewed"] >= 1


def test_always_mode_marks_reviewed_batches_tm_eligible(tmp_path):
    provider = ScriptedProvider(targets=dict(zip(SEGMENTS, TARGETS)))
    state = _run(tmp_path, provider=provider, review_mode=_gate.REVIEW_MODE_ALWAYS)
    assert state["review_stats"]["reviewed_segments"] == len(SEGMENTS)
    assert all(p["target_provenance"] == "reviewed" for p in state["pairs"])


def test_selective_mode_never_promotes_skipped_batches_to_tm(tmp_path):
    provider = ScriptedProvider(targets=dict(zip(SEGMENTS, TARGETS)))
    state = _run(tmp_path, provider=provider,
                 review_mode=_gate.REVIEW_MODE_RISK_SELECTIVE)
    assert state["review_stats"]["reviewed_segments"] == 0
    assert all(p["target_provenance"] == "generated" for p in state["pairs"])


def test_selective_mode_preserves_order_and_targets(tmp_path):
    always = _run(tmp_path / "always",
                  provider=ScriptedProvider(targets=dict(zip(SEGMENTS, TARGETS))),
                  review_mode=_gate.REVIEW_MODE_ALWAYS, job_id="order-always")
    selective = _run(tmp_path / "selective",
                     provider=ScriptedProvider(targets=dict(zip(SEGMENTS, TARGETS))),
                     review_mode=_gate.REVIEW_MODE_RISK_SELECTIVE,
                     job_id="order-selective")
    assert [p["source"] for p in always["pairs"]] == \
        [p["source"] for p in selective["pairs"]]
    assert [p["target"] for p in always["pairs"]] == \
        [p["target"] for p in selective["pairs"]]


def test_resume_does_not_re_review_or_re_skip(tmp_path):
    provider = ScriptedProvider(targets=dict(zip(SEGMENTS, TARGETS)))
    state = _run(tmp_path, provider=provider,
                 review_mode=_gate.REVIEW_MODE_RISK_SELECTIVE, job_id="resume-job")
    first_review_calls = provider.review_calls
    resumed_provider = ScriptedProvider(targets=dict(zip(SEGMENTS, TARGETS)))
    resumed = _run(tmp_path, provider=resumed_provider,
                   review_mode=_gate.REVIEW_MODE_RISK_SELECTIVE,
                   job_id="resume-job", existing_state=json.loads(json.dumps(state)))
    assert resumed_provider.translation_batches == 0
    assert resumed_provider.review_calls == 0
    assert resumed["review_stats"]["batches_skipped_low_risk"] == 4
    assert first_review_calls == 0


def test_readiness_reports_skipped_segments_separately(tmp_path):
    provider = ScriptedProvider(targets=dict(zip(SEGMENTS, TARGETS)))
    state = _run(tmp_path, provider=provider,
                 review_mode=_gate.REVIEW_MODE_RISK_SELECTIVE)
    readiness = _evidence.translation_review_readiness(state)
    assert readiness["review_mode"] == _gate.REVIEW_MODE_RISK_SELECTIVE
    assert sorted(readiness["skipped_segment_ids"]) == list(range(len(SEGMENTS)))
    assert readiness["current_segment_ids"] == []
    assert readiness["missing_segment_ids"] == []
    assert readiness["ready"] is True
    assert readiness["reviewed_count"] == 0
    assert readiness["skipped_count"] == len(SEGMENTS)
    assert readiness["coverage_complete"] is False
    assert readiness["coverage_status"] == "skipped"
    assert readiness["skipped_reason_counts"] == {
        "clean_deterministic": len(SEGMENTS)}

    state["review_mode"] = _gate.REVIEW_MODE_ALWAYS
    assert not _evidence.translation_review_readiness(state)["ready"]


def test_readiness_in_always_mode_still_requires_every_segment(tmp_path):
    provider = ScriptedProvider(targets=dict(zip(SEGMENTS, TARGETS)))
    state = _run(tmp_path, provider=provider, review_mode=_gate.REVIEW_MODE_ALWAYS)
    readiness = _evidence.translation_review_readiness(state)
    assert readiness["skipped_segment_ids"] == []
    assert sorted(readiness["current_segment_ids"]) == list(range(len(SEGMENTS)))
    assert readiness["ready"] is True
    assert readiness["reviewed_count"] == len(SEGMENTS)
    assert readiness["skipped_count"] == 0
    assert readiness["coverage_complete"] is True
    assert readiness["coverage_status"] == "complete"


def _seed_tm() -> Dict[str, Any]:
    tm: Dict[str, Any] = {}
    for source, target in zip(SEGMENTS, TARGETS):
        core.tm_put(tm, source, target, "简体中文")
    return tm


def test_tm_approved_content_is_not_re_reviewed_in_selective_mode(tmp_path, monkeypatch):
    """Already-reviewed TM content must not pay for a second independent review."""
    tm = _seed_tm()
    monkeypatch.setattr(core, "load_tm", lambda *args, **kwargs: dict(tm))
    provider = ScriptedProvider(targets=dict(zip(SEGMENTS, TARGETS)))
    state = _run(tmp_path, provider=provider,
                 review_mode=_gate.REVIEW_MODE_RISK_SELECTIVE)
    assert provider.translation_batches == 0, "TM should serve every segment"
    assert provider.review_calls == 0
    assert state["review_stats"]["batches_skipped_low_risk"] == 4


def test_tm_approved_content_is_still_reviewed_in_always_mode(tmp_path, monkeypatch):
    """The default policy is unchanged: ``always`` reviews TM-served batches too."""
    tm = _seed_tm()
    monkeypatch.setattr(core, "load_tm", lambda *args, **kwargs: dict(tm))
    provider = ScriptedProvider(targets=dict(zip(SEGMENTS, TARGETS)))
    state = _run(tmp_path, provider=provider, review_mode=_gate.REVIEW_MODE_ALWAYS)
    assert provider.translation_batches == 0
    assert provider.review_calls == 4
    assert state["review_stats"]["batches_reviewed"] == 4


def _run_overlap(tmp_path: Path, *, provider: ScriptedProvider,
                 review_mode: str, job_id: str) -> Dict[str, Any]:
    """Same run, but through the reviewer-overlap scheduler path."""
    core.OUTPUT_DIR = tmp_path
    state = core.new_job_state("overlap.txt")
    state["paras"] = list(SEGMENTS)
    state["target_lang"] = "简体中文"
    state["pairs"] = []
    state["style_rules"] = ""
    from folith import models as _models
    state["glossary_frozen"] = {
        "entries": [dict(LOCKED_TERM)],
        "glossary_hash": _models.glossary_hash(
            _models.normalize_glossary([dict(LOCKED_TERM)])),
    }
    state["pipeline_config"] = {"review_overlap": True, "max_review_in_flight": 2}
    state["review_mode"] = review_mode
    original = core.call_llm
    core.call_llm = provider
    try:
        core.translate_stage(
            state, job_id, [dict(LOCKED_TERM)], "Benchmark", "key", "model",
            "简体中文", "", enable_review=True, use_tm=True,
            batch_size=2, max_batch_chars=100000, translation_concurrency=1,
            review_overlap=True, review_mode=review_mode)
    finally:
        core.call_llm = original
    return state


def test_overlap_path_honours_the_gate_in_both_modes(tmp_path):
    always = _run_overlap(
        tmp_path / "always",
        provider=ScriptedProvider(targets=dict(zip(SEGMENTS, TARGETS))),
        review_mode=_gate.REVIEW_MODE_ALWAYS, job_id="overlap-always")
    assert always["review_stats"]["batches_reviewed"] == 4
    assert {p["review_status"] for p in always["pairs"]} == {"reviewed_clean"}

    selective = _run_overlap(
        tmp_path / "selective",
        provider=ScriptedProvider(targets=dict(zip(SEGMENTS, TARGETS))),
        review_mode=_gate.REVIEW_MODE_RISK_SELECTIVE, job_id="overlap-selective")
    assert selective["review_stats"]["batches_reviewed"] == 0
    assert selective["review_stats"]["batches_skipped_low_risk"] == 4
    assert {p["review_status"] for p in selective["pairs"]} == {_gate.SKIPPED_LOW_RISK}
    assert all(p["reviewed"] is False for p in selective["pairs"])


def test_overlap_path_still_reviews_a_risky_batch(tmp_path):
    targets = dict(zip(SEGMENTS, TARGETS))
    targets[SEGMENTS[2]] = "该机构负责协调欧洲的航天活动。"
    provider = ScriptedProvider(targets=targets)
    state = _run_overlap(tmp_path, provider=provider,
                         review_mode=_gate.REVIEW_MODE_RISK_SELECTIVE,
                         job_id="overlap-risky")
    assert provider.review_calls >= 1
    assert state["review_stats"]["batches_reviewed"] >= 1
    assert any(p["review_status"] != _gate.SKIPPED_LOW_RISK for p in state["pairs"])


# --------------------------------------------------------------------------- #
# Blocked (quality-gated) segments: fix for over-review (#1232)
# --------------------------------------------------------------------------- #

def test_blocked_segments_do_not_trigger_malformed_output():
    """A batch where ALL translations were intentionally skipped by the quality
    gate must not raise malformed_output.

    Before the fix, blocked segments' empty target raised this signal, so every
    batch containing one went to review even when the rest was clean.
    This test FAILS on the old code and passes on the fixed code.
    """
    # Both pairs are at blocked indexes; their empty targets are expected.
    signals = _gate.batch_signals_from_context(
        batch_pairs=[{"target": "", "from_tm": False},
                     {"target": "", "from_tm": False}],
        blocked_local_indexes=[0, 1],
        segment_ids=[10, 11],
    )
    assert not signals["malformed_output"], (
        "empty target at a blocked index is expected, not a model failure")
    run_review, _ = _gate.should_run_independent_review(signals)
    assert not run_review, (
        "a batch with only quality-gated segments should be skipped, not reviewed")


def test_blocked_segments_do_not_raise_source_quality_flag():
    """source_quality_flag must be 0 regardless of how many blocked segments are
    in the batch.

    Blocked segments were already handled by the quality gate; reviewing them
    would find nothing.  This test FAILS on the old code.
    """
    signals = _gate.batch_signals_from_context(
        batch_pairs=[{"target": "", "from_tm": False}] * 4,
        blocked_local_indexes=[0, 1, 2, 3],
        segment_ids=[0, 1, 2, 3],
    )
    assert signals.get("source_quality_flag") == 0, (
        "blocked segments are intentionally skipped; they are not a review risk")


def test_pure_number_and_non_textual_pairs_do_not_trigger_malformed():
    """Intentionally non-translatable segments carry no model translation, so
    an empty target there is expected rather than a model failure.

    This test FAILS on the old code.
    """
    signals = _gate.batch_signals_from_context(
        batch_pairs=[
            {"source": "12", "target": "", "from_tm": False},
            {"source": "***", "target": "", "from_tm": False},
        ],
        segment_ids=[0, 1],
    )
    assert not signals["malformed_output"]
    assert _gate.should_run_independent_review(signals) == (
        False, "clean_deterministic")


def test_non_blocked_empty_target_still_triggers_malformed():
    """An empty translation from a segment that was NOT blocked by the quality
    gate is still a model failure and must trigger review."""
    # index 0 is blocked (expected empty), index 1 is NOT blocked but model
    # returned an empty target — that is a real failure.
    signals = _gate.batch_signals_from_context(
        batch_pairs=[{"target": "", "from_tm": False},
                     {"target": "", "from_tm": False}],
        blocked_local_indexes=[0],   # only index 0 is blocked
        segment_ids=[5, 6],
    )
    assert signals["malformed_output"], (
        "index 1 is not blocked; its empty target is a model failure")
    run_review, _ = _gate.should_run_independent_review(signals)
    assert run_review


def test_batch_with_blocked_and_real_risk_still_reviewed():
    """Even when some segments are blocked, other risk signals must still cause
    the batch to go to review."""
    # index 0 is blocked; there is also a blocking finding for the batch.
    signals = _gate.batch_signals_from_context(
        batch_pairs=[{"target": "", "from_tm": False},
                     {"target": "译文", "from_tm": False}],
        blocked_local_indexes=[0],
        findings=[{"severity": "blocking"}],
        segment_ids=[0, 1],
    )
    run_review, reason = _gate.should_run_independent_review(signals)
    assert run_review, "blocking finding must still trigger review"
    assert "blocking" in reason


def test_review_trigger_counts_recorded_in_stats(tmp_path):
    """When a batch is reviewed in risk_selective mode the trigger reason must
    be accumulated in review_stats['review_trigger_counts']."""
    targets = dict(zip(SEGMENTS, TARGETS))
    # Drop the locked term so the terminology check fires for batch 1.
    targets[SEGMENTS[2]] = "该机构负责协调欧洲的航天活动。"
    provider = ScriptedProvider(targets=targets)
    state = _run(tmp_path, provider=provider,
                 review_mode=_gate.REVIEW_MODE_RISK_SELECTIVE)
    stats = state["review_stats"]
    counts = stats.get("review_trigger_counts") or {}
    assert stats["batches_reviewed"] >= 1, "at least one batch should be reviewed"
    assert counts, "review_trigger_counts must be non-empty when batches are reviewed"
    assert sum(counts.values()) == stats["batches_reviewed"], (
        "trigger count total must equal batches_reviewed")


def _make_quality_gate_report(blocked_indexes):
    """Build a minimal source_quality_gate report that marks specific indexes."""
    return {
        "version": "1",
        "status": "ok",
        "checked_count": max(blocked_indexes, default=-1) + 1,
        "flagged_count": len(blocked_indexes),
        "flags": [
            {
                "segment_index": idx,
                "reason": "page_number",
                "text": str(idx),
            }
            for idx in blocked_indexes
        ],
        "clusters": [],
    }


def test_pipeline_blocked_fragments_do_not_review_clean_batches(tmp_path, monkeypatch):
    """Integration: a batch mixing a quality-gated page-number fragment with
    real translations must not be reviewed when nothing else is risky.

    Before the fix the blocked pair's empty target raised ``malformed_output``
    and its presence raised ``source_quality_flag``, so every mixed batch went
    to review.  The last batch has only blocked segments (nothing to review).
    """
    real_segs = SEGMENTS[:4]
    all_segs = [
        real_segs[0], real_segs[1], "1",
        real_segs[2], real_segs[3], "2",
        "3", "4",
    ]
    real_targets = dict(zip(SEGMENTS[:4], TARGETS[:4]))

    gate_report = _make_quality_gate_report([2, 5, 6, 7])
    monkeypatch.setattr(
        core, "_audit_source_quality_for_state",
        lambda state, **kwargs: gate_report)

    core.OUTPUT_DIR = tmp_path
    state = core.new_job_state("gate.txt")
    state["paras"] = list(all_segs)
    state["target_lang"] = "简体中文"
    state["pairs"] = []
    state["style_rules"] = ""
    state["review_mode"] = _gate.REVIEW_MODE_RISK_SELECTIVE
    from folith import models as _models
    state["glossary_frozen"] = {
        "entries": [dict(LOCKED_TERM)],
        "glossary_hash": _models.glossary_hash(
            _models.normalize_glossary([dict(LOCKED_TERM)])),
    }
    provider = ScriptedProvider(targets=real_targets)
    original = core.call_llm
    core.call_llm = provider
    try:
        core.translate_stage(
            state, "blocked-pipeline-job", [dict(LOCKED_TERM)], "Benchmark", "key",
            "model", "简体中文", "", enable_review=True, use_tm=True,
            batch_size=3, max_batch_chars=100000, translation_concurrency=1,
            review_mode=_gate.REVIEW_MODE_RISK_SELECTIVE)
    finally:
        core.call_llm = original

    stats = state["review_stats"]
    # Batches: [real, real, page], [real, real, page], [page, page].
    assert provider.review_calls == 0, (
        "blocked fragments must not send a clean batch to review")
    assert stats["batches_reviewed"] == 0
    assert stats["batches_skipped_low_risk"] == 3
    assert (stats.get("review_trigger_counts") or {}) == {}
    for index in (2, 5, 6, 7):
        assert state["pairs"][index]["review_status"] == "source_review_required"
    assert all(state["pairs"][index]["review_status"] == _gate.SKIPPED_LOW_RISK
               for index in (0, 1, 3, 4))
    # The skipped batches' audit trail proves neither removed signal fired.
    skip_events = [event for event in state.get("review_evidence") or []
                   if event.get("phase") == "risk_selective_skip"]
    assert len(skip_events) == 2
    assert all(event.get("skip_reason") == "clean_deterministic"
               for event in skip_events)
    for event in skip_events:
        signals = event.get("risk_signals") or {}
        assert signals.get("source_quality_flag") == 0
        assert signals.get("malformed_output") is False


def test_pipeline_blocked_fragment_with_real_risk_still_reviewed(tmp_path, monkeypatch):
    """A real risk signal in a mixed batch still sends the batch to review."""
    segs = [SEGMENTS[2], SEGMENTS[3], "1"]
    targets = {
        SEGMENTS[2]: "该机构负责协调欧洲的航天活动。",  # drops the locked term
        SEGMENTS[3]: TARGETS[3],
    }
    monkeypatch.setattr(
        core, "_audit_source_quality_for_state",
        lambda state, **kwargs: _make_quality_gate_report([2]))

    core.OUTPUT_DIR = tmp_path
    state = core.new_job_state("gate-risky.txt")
    state["paras"] = list(segs)
    state["target_lang"] = "简体中文"
    state["pairs"] = []
    state["style_rules"] = ""
    state["review_mode"] = _gate.REVIEW_MODE_RISK_SELECTIVE
    from folith import models as _models
    state["glossary_frozen"] = {
        "entries": [dict(LOCKED_TERM)],
        "glossary_hash": _models.glossary_hash(
            _models.normalize_glossary([dict(LOCKED_TERM)])),
    }
    provider = ScriptedProvider(targets=targets)
    original = core.call_llm
    core.call_llm = provider
    try:
        core.translate_stage(
            state, "blocked-risky-job", [dict(LOCKED_TERM)], "Benchmark", "key",
            "model", "简体中文", "", enable_review=True, use_tm=True,
            batch_size=3, max_batch_chars=100000, translation_concurrency=1,
            review_mode=_gate.REVIEW_MODE_RISK_SELECTIVE)
    finally:
        core.call_llm = original

    stats = state["review_stats"]
    assert provider.review_calls >= 1
    assert stats["batches_reviewed"] == 1
    counts = stats.get("review_trigger_counts") or {}
    assert counts and sum(counts.values()) == 1
    assert "actionable" in next(iter(counts))


def test_pipeline_blocked_fragment_with_empty_model_translation_still_reviews(
        tmp_path, monkeypatch):
    """A page-number fragment must not hide a real empty translation beside it."""
    segs = [SEGMENTS[0], SEGMENTS[1], "1"]
    targets = {SEGMENTS[1]: TARGETS[1]}
    monkeypatch.setattr(
        core, "_audit_source_quality_for_state",
        lambda state, **kwargs: _make_quality_gate_report([2]))

    core.OUTPUT_DIR = tmp_path
    state = core.new_job_state("gate-empty.txt")
    state["paras"] = list(segs)
    state["target_lang"] = "简体中文"
    state["pairs"] = []
    state["style_rules"] = ""
    state["review_mode"] = _gate.REVIEW_MODE_RISK_SELECTIVE
    from folith import models as _models
    state["glossary_frozen"] = {
        "entries": [],
        "glossary_hash": _models.glossary_hash(_models.normalize_glossary([])),
    }
    provider = ScriptedProvider(targets=targets)
    original = core.call_llm
    core.call_llm = provider
    try:
        core.translate_stage(
            state, "blocked-empty-job", [], "Benchmark", "key", "model",
            "简体中文", "", enable_review=True, use_tm=True,
            batch_size=3, max_batch_chars=100000,
            translation_concurrency=1,
            review_mode=_gate.REVIEW_MODE_RISK_SELECTIVE)
    finally:
        core.call_llm = original

    stats = state["review_stats"]
    assert provider.review_calls >= 1
    assert stats["batches_reviewed"] == 1
    assert state["pairs"][0]["target"] == ""
    assert state["pairs"][2]["review_status"] == "source_review_required"
    counts = stats.get("review_trigger_counts") or {}
    assert counts and sum(counts.values()) == 1


def test_pure_number_mixed_with_text_does_not_trigger_review(tmp_path):
    """A pure-number segment alone is no reason to review its whole batch."""
    core.OUTPUT_DIR = tmp_path
    state = core.new_job_state("numbers-mixed.txt")
    state["paras"] = ["12", SEGMENTS[0]]
    state["target_lang"] = "简体中文"
    state["pairs"] = []
    state["style_rules"] = ""
    state["review_mode"] = _gate.REVIEW_MODE_RISK_SELECTIVE
    from folith import models as _models
    state["glossary_frozen"] = {
        "entries": [],
        "glossary_hash": _models.glossary_hash(_models.normalize_glossary([])),
    }
    provider = ScriptedProvider(targets={SEGMENTS[0]: TARGETS[0]})
    original = core.call_llm
    core.call_llm = provider
    try:
        core.translate_stage(
            state, "numbers-mixed-job-1232", [], "Benchmark", "key", "model",
            "简体中文", "", enable_review=True, use_tm=False,
            batch_size=2, max_batch_chars=100000,
            translation_concurrency=1,
            review_mode=_gate.REVIEW_MODE_RISK_SELECTIVE)
    finally:
        core.call_llm = original
    stats = state["review_stats"]
    assert provider.review_calls == 0
    assert stats["batches_reviewed"] == 0
    assert stats["batches_skipped_low_risk"] == 1
    assert (stats.get("review_trigger_counts") or {}) == {}
    assert state["pairs"][0]["target"] == "12"


# --------------------------------------------------------------------------- #
# Synthetic benchmark: before/after review-share for a book of ~250 batches
# --------------------------------------------------------------------------- #

def test_benchmark_blocked_fragment_review_share(tmp_path, monkeypatch):
    """Measure review share on a synthetic book of 250 batches.

    185 batches mix one page-number fragment with a normal sentence (the shape
    of the real over-review), and 65 batches are clean sentences.  With no real
    risk signal, the fixed gate reviews 0/250 batches (0%).  Before the fix the
    185 mixed batches raised both signals and were reviewed (74%).
    """
    total_batches = 250
    n_mixed = 185
    batch_size = 2

    all_segs = []
    page_indexes = []
    real_targets = {}
    for batch in range(total_batches):
        real_sentence = (
            f"Regional office number {batch} filed its annual report on time.")
        real_target = f"第 {batch} 号地区办事处按时提交了年度报告。"
        real_targets[real_sentence] = real_target
        all_segs.append(real_sentence)
        if batch < n_mixed:
            page_indexes.append(len(all_segs))
            all_segs.append(str(batch + 1))
        else:
            second = f"Regional office number {batch}b filed its annual report."
            real_targets[second] = f"第 {batch}b 号地区办事处按时提交了年度报告。"
            all_segs.append(second)

    gate_report = _make_quality_gate_report(page_indexes)
    monkeypatch.setattr(
        core, "_audit_source_quality_for_state",
        lambda state, **kwargs: gate_report)

    core.OUTPUT_DIR = tmp_path
    state = core.new_job_state("bench.txt")
    state["paras"] = list(all_segs)
    state["target_lang"] = "简体中文"
    state["pairs"] = []
    state["style_rules"] = ""
    state["review_mode"] = _gate.REVIEW_MODE_RISK_SELECTIVE
    from folith import models as _models
    state["glossary_frozen"] = {
        "entries": [],
        "glossary_hash": _models.glossary_hash(_models.normalize_glossary([])),
    }
    provider = ScriptedProvider(targets=real_targets)
    original = core.call_llm
    core.call_llm = provider
    try:
        core.translate_stage(
            state, "bench-job-1232", [], "Benchmark", "key", "model",
            "简体中文", "", enable_review=True, use_tm=False,
            batch_size=batch_size, max_batch_chars=100000,
            translation_concurrency=1,
            review_mode=_gate.REVIEW_MODE_RISK_SELECTIVE)
    finally:
        core.call_llm = original

    stats = state["review_stats"]
    reviewed = stats["batches_reviewed"]
    skipped = stats.get("batches_skipped_low_risk", 0)
    assert provider.review_calls == 0, (
        f"review share after fix must be 0/250, got {reviewed}/250 reviewed "
        f"and {provider.review_calls} review calls")
    assert reviewed == 0
    assert skipped == total_batches
    assert (stats.get("review_trigger_counts") or {}) == {}
    assert len(state["pairs"]) == len(all_segs)
    assert len(page_indexes) == n_mixed


def test_every_review_reason_has_a_plain_label():
    from folith.review_gate import (RISK_RULES, REVIEW_REASON_LABELS, review_reason_label)
    assert {reason for _key, reason in RISK_RULES} | {"always_mode", "unknown"} \
        == set(REVIEW_REASON_LABELS)
    assert review_reason_label("some_new_token") == "未记录"


def test_review_trigger_counts_cover_always_mode(tmp_path):
    provider = ScriptedProvider(targets=dict(zip(SEGMENTS, TARGETS)))
    state = _run(tmp_path, provider=provider,
                 review_mode=_gate.REVIEW_MODE_ALWAYS)
    stats = state["review_stats"]
    counts = stats.get("review_trigger_counts") or {}
    assert counts and sum(counts.values()) == stats["batches_reviewed"] == 4
    assert set(counts) == {"always_mode"}


def test_review_trigger_counts_survive_overlap_path(tmp_path):
    targets = dict(zip(SEGMENTS, TARGETS))
    targets[SEGMENTS[2]] = "该机构负责协调欧洲的航天活动。"
    provider = ScriptedProvider(targets=targets)
    state = _run_overlap(tmp_path, provider=provider,
                         review_mode=_gate.REVIEW_MODE_RISK_SELECTIVE,
                         job_id="overlap-trigger")
    stats = state["review_stats"]
    counts = stats.get("review_trigger_counts") or {}
    assert stats["batches_reviewed"] >= 1
    assert counts and sum(counts.values()) == stats["batches_reviewed"]


def test_overlap_path_reviews_a_risky_batch_once(tmp_path):
    targets = dict(zip(SEGMENTS, TARGETS))
    targets[SEGMENTS[2]] = "该机构负责协调欧洲的航天活动。"
    provider = ScriptedProvider(targets=targets)
    state = _run_overlap(tmp_path, provider=provider,
                         review_mode=_gate.REVIEW_MODE_RISK_SELECTIVE,
                         job_id="overlap-once")
    assert provider.review_calls == 1
    assert state["review_stats"]["batches_reviewed"] == 1


def test_overlap_path_blocked_fragments_skip_without_review(tmp_path, monkeypatch):
    monkeypatch.setattr(
        core, "_audit_source_quality_for_state",
        lambda state, **kwargs: _make_quality_gate_report([0, 1]))
    provider = ScriptedProvider(targets=dict(zip(SEGMENTS, TARGETS)))
    state = _run_overlap(tmp_path, provider=provider,
                         review_mode=_gate.REVIEW_MODE_RISK_SELECTIVE,
                         job_id="overlap-blocked")
    stats = state["review_stats"]
    assert provider.review_calls == 0
    assert stats["batches_reviewed"] == 0
    assert stats["batches_skipped_low_risk"] == 4
    assert (stats.get("review_trigger_counts") or {}) == {}
    assert state["pairs"][0]["review_status"] == "source_review_required"
    assert state["pairs"][1]["review_status"] == "source_review_required"
    assert all(state["pairs"][index]["review_status"] == _gate.SKIPPED_LOW_RISK
               for index in range(2, len(SEGMENTS)))


def test_pure_number_only_batch_is_not_reviewed(tmp_path):
    core.OUTPUT_DIR = tmp_path
    state = core.new_job_state("numbers.txt")
    state["paras"] = ["1", "2"]
    state["target_lang"] = "简体中文"
    state["pairs"] = []
    state["style_rules"] = ""
    state["review_mode"] = _gate.REVIEW_MODE_RISK_SELECTIVE
    from folith import models as _models
    state["glossary_frozen"] = {
        "entries": [],
        "glossary_hash": _models.glossary_hash(_models.normalize_glossary([])),
    }
    provider = ScriptedProvider(targets={})
    original = core.call_llm
    core.call_llm = provider
    try:
        core.translate_stage(
            state, "numbers-job-1232", [], "Benchmark", "key", "model",
            "简体中文", "", enable_review=True, use_tm=True,
            batch_size=2, max_batch_chars=100000,
            translation_concurrency=1,
            review_mode=_gate.REVIEW_MODE_RISK_SELECTIVE)
    finally:
        core.call_llm = original
    stats = state["review_stats"]
    assert provider.review_calls == 0, "pure-number batch must not be reviewed"
    assert stats["batches_reviewed"] == 0
    assert (stats.get("review_trigger_counts") or {}) == {}
    assert all("." not in (p.get("target") or "") for p in state["pairs"])


def test_empty_model_translation_still_forces_review(tmp_path):
    targets = dict(zip(SEGMENTS, TARGETS))
    targets.pop(SEGMENTS[0])  # model returns an empty target for segment 0
    provider = ScriptedProvider(targets=targets)
    state = _run(tmp_path, provider=provider,
                 review_mode=_gate.REVIEW_MODE_RISK_SELECTIVE)
    stats = state["review_stats"]
    assert provider.review_calls >= 1, "an empty non-blocked target still needs review"
    assert stats["batches_reviewed"] >= 1
    counts = stats.get("review_trigger_counts") or {}
    assert counts and sum(counts.values()) == stats["batches_reviewed"]


def test_review_trigger_distribution_in_usage_and_status_json(tmp_path):
    """Finished-task CLI usage/status JSON exposes the same trigger counts."""
    from folith.application import inspection
    from folith.storage import job_repository

    core.OUTPUT_DIR = tmp_path
    job_id = "review-trigger-json"
    state = core.new_job_state("book.docx")
    state.update({
        "target_lang": "简体中文",
        "p1_done": True,
        "p2_done": True,
        "paras": list(SEGMENTS[:1]),
        "pairs": [{
            "source": SEGMENTS[0],
            "target": TARGETS[0],
            "review_status": _gate.SKIPPED_LOW_RISK,
        }],
        "findings": [],
        "review_stats": {
            "reviewed_segments": 0,
            "batches_reviewed": 3,
            "batches_skipped_low_risk": 2,
            "skipped_segments": 2,
            "blocking": 0, "actionable": 0, "informational": 0,
            "review_failed": 0,
            "review_trigger_counts": {
                "actionable deterministic finding in batch": 2,
                "always_mode": 1,
            },
        },
        "translation_core_review_required": False,
        "delivery_status": "draft",
        "delivery_config": core.default_delivery_config(),
    })
    job_repository.save_job_state_atomic(job_id, state, output_dir=tmp_path)
    (tmp_path / job_id / "runtime_state.json").write_text(json.dumps({
        "status": "completed", "phase": "completed",
        "worker": {"owner_pid": None, "worker_id": None},
    }), encoding="utf-8")

    expected = {
        "actionable deterministic finding in batch": 2,
        "always_mode": 1,
    }
    usage = inspection.job_usage_view(job_id, tmp_path)
    assert usage["review"]["review_trigger_counts"] == expected
    status = inspection.job_status_view(job_id, tmp_path)
    assert status["usage"]["review"]["review_trigger_counts"] == expected
    assert status["review"]["review_trigger_counts"] == expected
    assert status["review"]["batches_reviewed"] == 3
    assert status["review"]["batches_skipped_low_risk"] == 2
    show = inspection.job_show_view(job_id, tmp_path)
    assert show["usage"]["review"]["review_trigger_counts"] == expected
    from folith.engine.document_export import findings_report_md
    report = findings_report_md(state)
    assert "送审原因分布" in report
    assert "- 自动检查发现待处理问题：2 批次" in report
    assert "- 设置为全部送审：1 批次" in report
