"""概念决策一变，增量交付校验的逐段缓存就得作废（#1062）。"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import core  # noqa: E402
from folith import incremental_delivery as inc  # noqa: E402

SOURCE, TARGET = "harbour clock", "港口时钟"


def _decisions(**fields):
    card = {"member_keys": [SOURCE], "preferred_target": "", "keep_variants": False,
            "exceptions": [], "decided_at": "2026-12-24T00:00:00+00:00", "note": "",
            "card_id": "concept-a", **fields}
    return {"cards": {"concept-a": card}}


KEEP = _decisions(keep_variants=True)
PREFER = _decisions(preferred_target=TARGET)
EXCEPTION = _decisions(preferred_target=TARGET,
                       exceptions=[{"scope": "segment:0", "target": SOURCE}])


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    value = core.new_job_state("book.txt")
    value.update(
        target_lang="简体中文",
        glossary=[{"id": "a", "source": SOURCE, "target": TARGET, "preferred": TARGET,
                   "status": "locked", "behavior": "translate", "scope": "document"}],
        paras=["The harbour clock struck.", "It was noon."],
        pairs=[{"source": "The harbour clock struck.", "target": "那座 harbour clock 敲响了。",
                "segment_uid": "s0"},
               {"source": "It was noon.", "target": "正是中午。", "segment_uid": "s1"}],
        p1_done=True, p2_done=True)
    core.save_job_state("job", value)
    return value


def _blocked(state, decisions):
    state["concept_decisions"] = decisions
    return inc.validate_delivery_translation_state_incremental(state, job_id="job")["blocking"]


@pytest.mark.parametrize("allowing", [KEEP, EXCEPTION], ids=["keep", "exception"])
@pytest.mark.parametrize("withdrawn", [None, {"cards": {}}, PREFER],
                         ids=["removed", "emptied", "changed"])
def test_allowing_and_withdrawing_both_take_effect(state, allowing, withdrawn):
    assert _blocked(state, None)
    assert not _blocked(state, allowing)
    assert _blocked(state, withdrawn)


def test_unchanged_decisions_still_use_the_cache(state):
    for decisions in (None, KEEP):
        first = _blocked(state, decisions)
        assert _blocked(state, decisions) == first
        assert inc._LAST_RUN["cache_hit"] and not inc._LAST_RUN["segments_revalidated"]


@pytest.mark.parametrize("allowing", [KEEP, EXCEPTION], ids=["keep", "exception"])
def test_withdrawal_is_seen_when_the_cache_was_built_while_allowed(state, allowing):
    assert not _blocked(state, allowing)
    assert _blocked(state, None)
