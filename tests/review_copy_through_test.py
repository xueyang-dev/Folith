"""#883: whole-segment copy-through must be repaired or block delivery.

The Run 002 evaluation found English reference segments returned verbatim by the
translator: deterministic QA recorded ``translation_completion`` /
``source_language_residue``, independent review only reported them (no
``suggested_target``), the batch was still treated as reviewed-with-findings,
and the copied source reached the final delivery.  A ``risk_selective`` batch
served from TM could even skip review entirely because ``all_from_tm`` won over
the deterministic finding.

These tests pin the two requested contracts:

* copy-through enters the existing deterministic repair, or (when repair does
  not fix it) blocks delivery until a human explicitly preserves it;
* ``risk_selective`` never treats a batch with a deterministic completion /
  source-residue finding as low risk.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import core  # noqa: E402
from folith import delivery  # noqa: E402
from folith import review_gate as _gate  # noqa: E402

TRANSLATOR_MARKER = "专业翻译人员"
REVIEW_MARKER = "独立的翻译审校专家"
KNOWLEDGE_MARKER = "翻译流知识抽取器"
REPAIR_MARKER = "问题清单"

CLEAN_REVIEW = json.dumps({"findings": [], "evidence_requests": []},
                          ensure_ascii=False)

SEGMENTS = [
    "Space has become an important component of economic development.",
    "Germany has emerged as one of Europe's leading space nations.",
    "The European Space Agency coordinates European space activities.",
    "Urban air mobility introduces new operational challenges.",
]
TARGETS = [
    "太空已成为经济发展的重要组成部分。",
    "德国已成为欧洲领先的航天国家之一。",
    "欧洲空间局负责协调欧洲的航天活动。",
    "城市空中交通带来了新的运营挑战。",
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


class CopyThroughProvider:
    """Translate correctly, or copy the source; repair may fix it."""

    def __init__(self, *, copy_indexes=(), repair_targets=None,
                 review_payload=CLEAN_REVIEW) -> None:
        self.copy_indexes = set(copy_indexes)
        self.repair_targets = dict(repair_targets or {})
        self.review_payload = review_payload
        self.review_calls = 0
        self.translation_batches = 0
        self.repair_calls = 0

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
        if role == "review":
            self.review_calls += 1
            return self.review_payload
        if role == "auxiliary":
            return "[]"
        sources = self._sources(user_prompt)
        if role == "translation":
            self.translation_batches += 1
            return json.dumps([
                source if index in self.copy_indexes
                else TARGETS[SEGMENTS.index(source)]
                for index, source in enumerate(sources)
            ], ensure_ascii=False)
        if role == "repair":
            self.repair_calls += 1
            return json.dumps([
                self.repair_targets.get(source, source)
                for source in sources
            ], ensure_ascii=False)
        return json.dumps([], ensure_ascii=False)

    @staticmethod
    def _sources(user_prompt: str) -> List[str]:
        out: List[str] = []
        for line in (user_prompt or "").splitlines():
            stripped = line.strip()
            head, sep, rest = stripped.partition(". ")
            if sep and head.isdigit():
                rest = rest.strip()
                if rest.startswith("原文："):
                    rest = rest[len("原文："):]
                out.append(rest)
            elif stripped.startswith("原文："):
                out.append(stripped[len("原文："):])
        return out


def _run(tmp_path: Path, *, provider: CopyThroughProvider,
         review_mode: str = _gate.REVIEW_MODE_RISK_SELECTIVE,
         job_id: str = "copy-through-job", batch_size: int = 2) -> Dict[str, Any]:
    core.OUTPUT_DIR = tmp_path
    state = core.new_job_state("copy-through.txt")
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
    state["review_mode"] = review_mode
    original = core.call_llm
    core.call_llm = provider
    try:
        core.translate_stage(
            state, job_id, [dict(LOCKED_TERM)], "Benchmark", "key", "model",
            "简体中文", "", enable_review=True, use_tm=True,
            batch_size=batch_size, max_batch_chars=100000,
            translation_concurrency=1, review_mode=review_mode)
    finally:
        core.call_llm = original
    return state


def _copy_through_findings(state: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [
        finding for finding in state.get("findings") or []
        if isinstance(finding, dict)
        and finding.get("category") in {"translation_completion",
                                        "source_language_residue"}
    ]


# ---------------------------------------------------------------------------
# The gate must not let informational residue inflate TM review volume
# ---------------------------------------------------------------------------
def test_an_informational_completion_finding_does_not_force_review():
    signals = _gate.batch_signals_from_context(
        findings=[{"severity": "informational", "category": "translation_completion"}],
        batch_pairs=[{"target": "同形汉字段", "from_tm": True}],
        segment_ids=[0])
    assert signals["completeness_findings"] == 0
    assert _gate.should_run_independent_review(signals) == (
        False, "already_reviewed_tm")


def test_informational_proper_name_residue_does_not_force_tm_review():
    """B2: an informational capitalized name is not a copy-through signal."""
    from folith.engine.glossary_checks import find_residuals

    residuals = find_residuals("Einstein", "Einstein", "简体中文")
    assert residuals == [("Einstein", "informational")]
    signals = _gate.batch_signals_from_context(
        findings=[{"severity": "informational",
                   "category": "source_language_residue"}],
        batch_pairs=[{"target": "Einstein", "from_tm": True}],
        segment_ids=[0])
    assert signals["completeness_findings"] == 0
    assert _gate.should_run_independent_review(signals) == (
        False, "already_reviewed_tm")


def test_an_actionable_completion_finding_still_forces_review():
    signals = _gate.batch_signals_from_context(
        findings=[{"severity": "actionable", "category": "translation_completion"}],
        batch_pairs=[{"target": "Space has become important.", "from_tm": False}],
        segment_ids=[0])
    assert signals["completeness_findings"] == 1
    assert _gate.should_run_independent_review(signals) == (
        True, "actionable deterministic finding in batch")


def test_tm_served_copy_through_is_not_skipped_as_reviewed():
    signals = _gate.batch_signals_from_context(
        findings=[{"severity": "actionable", "category": "translation_completion"}],
        batch_pairs=[{"target": "Space has become important.", "from_tm": True}],
        segment_ids=[0])
    assert signals["all_from_tm"] is True
    assert _gate.should_run_independent_review(signals)[0] is True


# ---------------------------------------------------------------------------
# Pipeline: repair the copy-through where deterministic repair can, else block
# ---------------------------------------------------------------------------
def test_a_copy_through_batch_is_reviewed_instead_of_skipped(tmp_path):
    provider = CopyThroughProvider(copy_indexes={0, 2})
    state = _run(tmp_path, provider=provider)
    findings = _copy_through_findings(state)
    assert findings, "the copied segments must be detected deterministically"
    assert provider.review_calls >= 1, "a flagged batch must never be skipped"
    flagged = {f.get("segment_index") for f in findings}
    for index in flagged:
        pair = state["pairs"][index]
        assert pair["review_status"] != _gate.SKIPPED_LOW_RISK
        assert pair["target"] == pair["source"]


def test_deterministic_repair_of_copy_through_goes_to_review(tmp_path):
    # #857: a repair that drops every Latin word is not auto-adopted; the
    # copy-through finding stays visible so delivery remains blocked.
    provider = CopyThroughProvider(
        copy_indexes={0, 2}, repair_targets=dict(zip(SEGMENTS, TARGETS)))
    state = _run(tmp_path, provider=provider)
    assert provider.repair_calls >= 1, "copy-through must enter the repair pass"
    for index in (0, 2):
        assert state["pairs"][index]["target"] == state["pairs"][index]["source"]
    assert any(item.get("status") == "needs_review"
               for item in state.get("repair_overlays") or [])
    assert {f.get("segment_index") for f in _copy_through_findings(state)
            if f.get("segment_index") in (0, 2)} == {0, 2}


def test_a_tm_served_copy_through_batch_is_reviewed(tmp_path, monkeypatch):
    """TM provenance must not outrank a deterministic completion finding."""
    tm: Dict[str, Any] = {}
    for source in SEGMENTS:
        core.tm_put(tm, source, source, "简体中文")
    monkeypatch.setattr(core, "load_tm", lambda *args, **kwargs: dict(tm))
    provider = CopyThroughProvider(copy_indexes=set())
    state = _run(tmp_path, provider=provider, job_id="copy-through-tm")
    assert provider.review_calls >= 1, "the TM shortcut must not hide the finding"
    assert all(p["review_status"] != _gate.SKIPPED_LOW_RISK
               for p in state["pairs"])


def test_unrepaired_copy_through_blocks_delivery(tmp_path):
    provider = CopyThroughProvider(copy_indexes=set(range(len(SEGMENTS))))
    state = _run(tmp_path, provider=provider, job_id="copy-through-blocked")
    state["p2_done"] = True
    blockers = delivery.unresolved_blocking(state)
    assert {f.get("segment_index") for f in blockers} == set(range(len(SEGMENTS)))
    assert all(f.get("severity") == "blocking" for f in blockers)
    # A segment may also carry another blocking finding (e.g. a locked-term
    # inconsistency); ``unresolved_blocking`` intentionally reports those too.
    # What this test must prove is that every copied segment has its own
    # copy-through blocker, independent of unrelated rows.
    copy_blockers = [f for f in blockers
                     if f.get("delivery_blocker") == "copy_through"]
    assert {f.get("segment_index") for f in copy_blockers} == set(range(len(SEGMENTS)))
    assert delivery.unresolved_counts(state)["blocking"] >= len(SEGMENTS)
    delivery.refresh_review_state(state)
    assert state["has_blocking"] is True
    assert core.task_status_label(state) == "待审校", "the block must be user-visible"
    assert delivery.compute_delivery_status(state) == "review_required"
    _approved, ok, errors = delivery.approve_delivery(state)
    assert ok is False
    assert any("blocking" in error for error in errors)


def test_delivery_validation_and_cli_export_block_copy_through(tmp_path):
    """The hard gate must see the delivery-boundary promotion, not only UI state."""
    from folith.application import cli_run

    provider = CopyThroughProvider(copy_indexes=set(range(len(SEGMENTS))))
    state = _run(tmp_path, provider=provider, job_id="copy-through-validation")
    state["p2_done"] = True
    validation = core.validate_delivery_translation_state(state)
    assert validation["blocking"] is True
    assert any(finding.get("delivery_blocker") == "copy_through"
               for finding in validation["blocking_findings"])
    core.save_job_state("copy-through-validation", state)
    out = tmp_path / "exported"
    with pytest.raises(cli_run.ApplicationError) as excinfo:
        cli_run.export_job("copy-through-validation", tmp_path, working=True,
                           output_dir=str(out))
    assert excinfo.value.code == "export_not_ready"
    assert not out.exists() or not any(out.iterdir())


def test_review_must_propose_a_replacement_for_copy_through(tmp_path):
    """Run 002: the reviewer saw the completion finding but gave no new target."""
    class ProposalProvider(CopyThroughProvider):
        def __call__(self, provider, api_key, model, system_prompt,
                     user_prompt, temperature=0.1, **kwargs):
            if self.classify(system_prompt, user_prompt) != "review":
                return super().__call__(provider, api_key, model, system_prompt,
                                        user_prompt, temperature, **kwargs)
            self.review_calls += 1
            prompt = system_prompt or ""
            if "这是盲审" in prompt:
                return CLEAN_REVIEW
            finding = {
                "segment_id": 0, "category": "translation_completion",
                "severity": "actionable", "summary": "译文仍保留整段源文",
                "explanation": "目标语字符为 0", "recommendation": "请翻译该段",
                "source_span": None, "target_span": None, "confidence": 0.99,
                "detector": "Semantic QA",
            }
            if ("translation_completion" in prompt
                    and "source_language_residue" in prompt
                    and "suggested_target" in prompt
                    and "不得只记录发现" in prompt):
                finding["suggested_target"] = TARGETS[0]
            return json.dumps({"findings": [finding], "evidence_requests": []},
                              ensure_ascii=False)

    provider = ProposalProvider(copy_indexes={0})
    state = _run(tmp_path, provider=provider, job_id="copy-through-proposal")
    assert state["pairs"][0]["target"] == TARGETS[0]


def test_explicit_preserve_marker_unblocks_the_copy_through(tmp_path):
    """A human "preserved" decision is the explicit keep-the-original marker."""
    provider = CopyThroughProvider(copy_indexes=set(range(len(SEGMENTS))))
    state = _run(tmp_path, provider=provider, job_id="copy-through-preserved")
    state["p2_done"] = True
    blockers = delivery.unresolved_blocking(state)
    assert blockers
    delivery.mark_findings(
        state, [delivery.finding_id(f) for f in blockers], "preserved",
        note="参考文献原题保留原文", actor="user")
    assert delivery.unresolved_blocking(state) == []
    assert delivery.compute_delivery_status(state) != "review_required"
    assert any(action.get("action") == "preserved"
               for action in state.get("human_actions") or [])


def test_frozen_preserve_entry_is_an_explicit_marker():
    """A locked preserve term marks the copied text as deliberately kept."""
    from folith import copy_through

    source = ("The instrument, a LiCOR-7500 analyser, was calibrated "
              "before each campaign.")
    state = {
        "target_lang": "简体中文",
        "pairs": [{"source": source, "target": source}],
        "glossary_frozen": {"entries": [{
            "source": "LiCOR-7500 analyser",
            "target": "LiCOR-7500 analyser",
            "preferred": "LiCOR-7500 analyser",
            "behavior": "preserve",
            "status": "locked",
        }]},
    }
    finding = {"segment_index": 0, "severity": "actionable",
               "category": "translation_completion", "status": "open"}
    assert copy_through.is_copy_through_pair(state["pairs"][0], "简体中文") is True
    assert copy_through.is_unresolved_copy_through(state, finding) is False


@pytest.mark.parametrize("text", [
    "Albert Einstein",
    "World Health Organization",
    "The European Space Agency",
    "University of Oxford",
    "Ludwig van Beethoven",
    "iPhone",
    "NASA",
    "print(x)",
    "getValue()",
    "foo_bar",
    "x = y",
])
def test_proper_names_and_code_are_not_copy_through(text):
    """B1: a kept proper name/code segment is not a missed translation."""
    from folith import copy_through

    assert copy_through.is_copy_through_pair(
        {"source": text, "target": text}, "简体中文") is False
    state = {
        "target_lang": "简体中文",
        "pairs": [{"source": text, "target": text}],
        "findings": [{
            "segment_index": 0,
            "severity": "actionable",
            "category": "translation_completion",
            "status": "open",
        }],
    }
    finding = state["findings"][0]
    assert copy_through.is_unresolved_copy_through(state, finding) is False
    assert delivery.unresolved_blocking(state) == []


@pytest.mark.parametrize("text", [
    "Space has become an important component of economic development.",
    "European Space Agency coordinates European space activities.",
    "A full English reference title stays as it is.",
    "A Full English Reference Title Stays As It Is",
    "This Study Has Limitations.",
    "IMPORTANT NOTICE",
    "This Is A Test",
    "The Cat Sat",
    "A Short English Title",
    "The Study",
    "The ratio a/b = 2.",
    "WORLD HEALTH ORGANIZATION",
])
def test_true_copied_sentence_still_blocks(text):
    """B1: narrowing the guard must not exempt a real copied sentence."""
    from folith import copy_through

    assert copy_through.is_copy_through_pair(
        {"source": text, "target": text}, "简体中文") is True
    state = {
        "target_lang": "简体中文",
        "pairs": [{"source": text, "target": text}],
        "findings": [{
            "segment_index": 0,
            "severity": "actionable",
            "category": "translation_completion",
            "status": "open",
        }],
    }
    finding = state["findings"][0]
    assert copy_through.is_unresolved_copy_through(state, finding) is True
    blockers = delivery.unresolved_blocking(state)
    assert blockers and blockers[0].get("delivery_blocker") == "copy_through"


@pytest.mark.parametrize("target_lang,source,target", [
    ("简体中文", "A full English reference title stays as it is.", "A full English reference title stays as it is."),
    ("English", "这是一段本应翻译成英文的中文原文。", "这是一段本应翻译成英文的中文原文。"),
])
def test_copy_through_guard_is_target_language_aware(target_lang, source, target):
    from folith import copy_through

    assert copy_through.is_copy_through_pair(
        {"source": source, "target": target}, target_lang) is True
    # Same-script content is not claimed as copy-through by this guard.
    assert copy_through.is_copy_through_pair(
        {"source": "Hello world.", "target": "Hello world."}, "English") is False


def test_all_caps_phrase_in_glossary_is_explicitly_allowed():
    """The all-caps rule has one explicit override: a whole glossary term."""
    from folith import copy_through

    source = "IMPORTANT NOTICE"
    entries = [{
        "source": source,
        "target": "重要通知",
        "preferred": "重要通知",
        "behavior": "translate",
        "status": "locked",
    }]
    state = {
        "target_lang": "简体中文",
        "pairs": [{"source": source, "target": source}],
        "glossary_frozen": {"entries": entries},
        "findings": [{
            "segment_index": 0,
            "severity": "actionable",
            "category": "translation_completion",
            "status": "open",
        }],
    }
    finding = state["findings"][0]
    assert copy_through.is_copy_through_pair(
        state["pairs"][0], "简体中文", glossary_entries=entries) is False
    assert copy_through.is_unresolved_copy_through(state, finding) is False
    assert delivery.unresolved_blocking(state) == []


def test_sentence_shaped_capitalization_is_not_a_proper_noun():
    """Short Title Case / all-caps sentences must not bypass the delivery block."""
    from folith import copy_through

    for text in ("This Study Has Limitations.", "This Is A Test",
                 "The Cat Sat", "IMPORTANT NOTICE"):
        pair = {"source": text, "target": text}
        assert copy_through.is_copy_through_pair(pair, "简体中文") is True, text
        state = {
            "target_lang": "简体中文",
            "pairs": [pair],
            "findings": [{
                "segment_index": 0,
                "severity": "actionable",
                "category": "translation_completion",
                "status": "open",
            }],
        }
        blockers = delivery.unresolved_blocking(state)
        assert blockers and blockers[0].get("delivery_blocker") == "copy_through", text
