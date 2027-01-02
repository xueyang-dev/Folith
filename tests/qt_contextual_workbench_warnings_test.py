"""A saved contextual split decision must clear false workbench terminology warnings."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["FOLITH_QT_NONINTERACTIVE"] = "1"

pytest.importorskip("PySide6")

import core  # noqa: E402
from folith import terminology  # noqa: E402
from folith.engine import concept_workflow  # noqa: E402
from folith.engine import glossary_ops  # noqa: E402
from folith.entity_registry import EntityRegistry  # noqa: E402
from folith.qt import adapter, term_highlight  # noqa: E402

SOURCES = [
    "The bank deposit was large.",
    "The river bank was quiet.",
    "The bank deposit failed.",
]
TARGETS = ["银行存款很多。", "河岸很安静。", "河岸存款失败。"]


@pytest.fixture
def bank_job(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    monkeypatch.setenv("FOLITH_OUTPUT_DIR", str(tmp_path))
    monkeypatch.setattr(core, "call_llm", lambda *a, **k: pytest.fail("No model calls"))
    registry = EntityRegistry()
    pairs = []
    for index, (source, target) in enumerate(zip(SOURCES, TARGETS)):
        pairs.append({"source": source, "target": target, "initial_target": target,
                      "segment_uid": f"s{index}", "target_provenance": "generated"})
        registry.observe("bank", target, segment_id=index)
    state = core.new_job_state("bank.txt")
    state.update({
        "p1_done": True, "p2_done": True, "pairs": pairs, "paras": list(SOURCES),
        "entity_registry": registry.to_list(), "source_lang": "en",
        "target_lang": "zh-CN",
        "glossary": [{
            "id": "g-bank", "source": "bank", "target": "银行", "preferred": "银行",
            "status": "locked", "behavior": "translate", "scope": "global",
        }],
    })
    core.assign_missing_segment_uids(state, job_id="bank-job")
    glossary_ops._refresh_segment_term_conflicts(state)
    core.save_job_state("bank-job", state)
    return "bank-job"


def _save_split(job):
    card = concept_workflow.view(job)["cards"][0]
    concept_workflow.save_decision(job, card, {
        "keep_variants": True,
        "contextual_variants": [
            {"target": "银行", "context_cues": ["deposit"]},
            {"target": "河岸", "context_cues": ["river"]},
        ],
        "note": "deposit vs river",
    })


def _unresolved(state, segment):
    return [item for item in state.get("findings") or []
            if isinstance(item, dict) and item.get("type") == "glossary"
            and not item.get("resolved")
            and item.get("segment_index", item.get("segment_id")) == segment]


def test_saved_contextual_decision_clears_stale_workbench_warnings(bank_job):
    before = core.load_job_state(bank_job)
    stale = _unresolved(before, 0) + _unresolved(before, 1)
    assert any("多种译法" in (item.get("summary") or item.get("reason") or "")
               or "首选译名" in (item.get("summary") or item.get("reason") or "")
               for item in stale), "fixture must start with the old false warnings"

    _save_split(bank_job)
    after = core.load_job_state(bank_job)
    assert _unresolved(after, 0) == [], "use matching its condition must not be flagged"
    assert _unresolved(after, 1) == []
    deviation = _unresolved(after, 2)
    assert deviation, "a use violating the saved condition must stay flagged"
    assert any(item.get("severity") == "actionable" for item in deviation)


def test_segment_terms_and_highlight_follow_the_contextual_decision(bank_job):
    _save_split(bank_job)
    state = core.load_job_state(bank_job)
    for index, expected_missing in ((0, False), (1, False), (2, True)):
        rows = adapter.segment_terms(state, index)
        term = next(row for row in rows if row["source"] == "bank")
        assert term["missing_preferred"] is expected_missing, (index, term)
        if expected_missing:
            assert term.get("missing_preferred_target") == "银行"

    concept = terminology._concept_input(None, state)
    entry = state["glossary"][0]
    rows = adapter.segment_rows(bank_job, state)
    focus = term_highlight.Focus(
        "bank", "银行", (), (),
        decision_for_row=lambda row: concept.for_entry(entry, segment_id=row.index))
    found = term_highlight.occurrences(rows, focus, lambda row: row.target)
    assert found.positions == [0, 1, 2]
    assert found.inconsistent == {2}
