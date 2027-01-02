"""#881 — a translation-memory hit may not override a locked term, and review
may not "repair" a hit into a forbidden one either.

Why these are integration tests rather than helper unit tests: the defect lived
in the batch pipeline (`core.translate_stage`), where a hit was written straight
into the pair as ``from_tm`` before glossary selection even ran.  Each test
therefore seeds a real ``tm.json`` in a throw-away output directory, loads it
through the real ``load_tm``/``translate_stage`` path with a fake LLM, and
inspects the committed pairs and audit state.  No paid API is contacted.

The four contracts (issue body):

* a hit whose target breaks a locked term is re-translated, never ``from_tm``;
* a hit still records the locked entries that applied to it;
* a reviewer suggestion that breaks a locked term is rejected and recorded;
* a clean run leaves no stale TM leak behind.
"""
from __future__ import annotations

import json
import re

import pytest

import core

TARGET = "简体中文"
LOCKED_SOURCE = "cloud archive"
LOCKED_TARGET = "云端档案"
FORBIDDEN = "云存档"
STALE_TARGET = f"旧译文：{FORBIDDEN}保存所有记录。"

P0 = "The cloud archive keeps every record."


def _glossary():
    return core.normalize_glossary([{
        "source": LOCKED_SOURCE,
        "target": LOCKED_TARGET,
        "preferred": LOCKED_TARGET,
        "forbidden": [FORBIDDEN],
        "behavior": "translate",
        "status": "locked",
    }])


def _locked_entry_id():
    return _glossary()[0]["id"]


def _paragraphs(count):
    return [P0] + [f"Archive entry {i} describes the cloud archive."
                   for i in range(1, count)]


def _translations(paragraphs):
    out = {P0: f"{LOCKED_TARGET}保存所有记录。"}
    for i, source in enumerate(paragraphs[1:], start=1):
        out[source] = f"第{i}条记录描述{LOCKED_TARGET}。"
    return out


def _numbered(user_prompt):
    """Sources of the numbered request lines (translation and repair prompts)."""
    sources = []
    tagged = re.findall(r"(?m)^【(?:条目|待译条目|待译项|ITEM-TAG)\s*\d+】\n([^\n]*)", user_prompt or "")
    if tagged:
        for line in tagged:
            if "原文：" in line:
                line = line.split("原文：", 1)[1]
            sources.append(line.strip())
        return sources
    for line in (user_prompt or "").splitlines():
        line = line.strip()
        if not re.match(r"^\d+\.\s", line):
            continue
        line = re.sub(r"^\d+\.\s*", "", line)
        if "原文：" in line:
            line = line.split("原文：", 1)[1]
        sources.append(line.strip())
    return sources


def _fake_llm(translations, review_findings=None, calls=None):
    def call(provider, api_key, model, system_prompt, user_prompt, **_kwargs):
        if calls is not None:
            calls.append({"system": system_prompt, "user": user_prompt})
        # The translator prompt also mentions "审校" (locked terms outrank it),
        # so identify the reviewer by its role sentence, not by that word.
        if "独立的翻译审校专家" in (system_prompt or ""):
            items = (review_findings(system_prompt, user_prompt)
                     if callable(review_findings) else review_findings)
            return json.dumps({"findings": list(items or []),
                               "evidence_requests": []}, ensure_ascii=False)
        output = []
        for source in _numbered(user_prompt):
            output.append(translations.get(
                source, f"{LOCKED_TARGET}记录第{len(output) + 1}条。"))
        return json.dumps(output, ensure_ascii=False)
    return call


def _seed_tm(targets):
    """Write real entries through the production TM writer, then re-read them."""
    tm = core.load_tm(None)
    for source, target in targets.items():
        key = core.tm_scope_key(TARGET, source)
        assert key, "test fixture needs a provable target language"
        tm[key] = core.tm_record(target, TARGET)
    core.save_tm(tm, None)
    assert core.load_tm(None), "the seeded TM must survive the loader's cleaning"
    return tm


def _run(job_id, paragraphs, glossary, *, review_mode="always", batch_size=5):
    state = core.new_job_state("tm-locked-terms.txt")
    state["paras"] = list(paragraphs)
    core.save_job_state(job_id, state)
    return core.translate_stage(
        state, job_id, glossary=glossary, provider="DeepSeek", api_key="fake-key",
        model="fake-model", target_lang=TARGET, style_rules="",
        enable_review=True, use_tm=True, batch_size=batch_size,
        translation_concurrency=1, review_mode=review_mode,
        use_knowledge_cache=False)


@pytest.fixture
def data_dir(tmp_path):
    """Isolated output dir: the real TM file lives here, never in user data."""
    previous = core.OUTPUT_DIR
    core.OUTPUT_DIR = tmp_path
    core.reset_tm_dir_cache()
    try:
        yield tmp_path
    finally:
        core.OUTPUT_DIR = previous
        core.reset_tm_dir_cache()


def test_tm_exact_hit_with_locked_term_mismatch_is_not_reused(data_dir, monkeypatch):
    paragraphs = _paragraphs(3)
    glossary = _glossary()
    _seed_tm({source: STALE_TARGET for source in paragraphs})
    calls = []
    monkeypatch.setattr(core, "call_llm", _fake_llm(_translations(paragraphs), calls=calls))

    state = _run("tm881-mismatch", paragraphs, glossary)

    stale = [p for p in state["pairs"] if FORBIDDEN in (p.get("target") or "")]
    assert stale == [], "a TM hit may not smuggle a forbidden term into the target"
    for pair in state["pairs"]:
        assert LOCKED_TARGET in pair["target"], pair["target"]
        assert pair["from_tm"] is False
        assert pair["target_provenance"] != "tm_approved"
    assert state["tm_used_count"] == 0
    translation_calls = [c for c in calls
                         if "独立的翻译审校专家" not in (c["system"] or "")]
    assert translation_calls, "rejected hits must be translated again, not skipped"


def test_tm_hit_is_recorded_in_glossary_injection_log(data_dir, monkeypatch):
    paragraphs = [P0]
    glossary = _glossary()
    _seed_tm({P0: f"{LOCKED_TARGET}保存所有记录。"})
    monkeypatch.setattr(core, "call_llm", _fake_llm(_translations(paragraphs)))

    state = _run("tm881-injection-log", paragraphs, glossary)

    pair = state["pairs"][0]
    assert pair["from_tm"] is True, "a compliant hit is still reused"
    logs = state.get("glossary_injection_log") or []
    assert len(logs) == 1
    entry_id = _locked_entry_id()
    assert entry_id in logs[0]["entry_ids"], (
        "a TM hit must record the locked entry that applied to it")
    assert pair["glossary_entry_ids"] == logs[0]["entry_ids"], (
        "the batch log and the per-segment audit must agree")


def test_reviewer_suggestion_cannot_replace_locked_term(data_dir, monkeypatch):
    paragraphs = [P0]
    glossary = _glossary()
    original = f"{LOCKED_TARGET}保存所有记录。"
    _seed_tm({P0: original})
    violating = f"旧译：{FORBIDDEN}保存所有记录。"
    findings = [{
        "segment_id": 0,
        "severity": "actionable",
        "summary": "译文可以更贴切",
        "explanation": "审校认为旧译更贴近原文语气。",
        "recommendation": "改用旧译。",
        "suggested_target": violating,
    }]
    calls = []
    monkeypatch.setattr(core, "call_llm",
                        _fake_llm(_translations(paragraphs), findings, calls=calls))

    state = _run("tm881-reviewer", paragraphs, glossary)

    pair = state["pairs"][0]
    assert pair["target"] == original, "a locked-term-breaking suggestion must not land"
    assert FORBIDDEN not in pair["target"]
    rejections = [f for f in state.get("findings") or []
                  if f.get("locked_term_rejection")]
    assert rejections, "the rejected suggestion must be logged as a finding"
    rejection = rejections[0]
    assert rejection["segment_id"] == 0
    assert rejection["suggested_target"] == violating
    assert rejection["entry_id"] == _locked_entry_id()
    assert LOCKED_SOURCE in (rejection.get("reason") or "") or \
        LOCKED_SOURCE in (rejection.get("summary") or "")
    assert any("独立的翻译审校专家" in (c["system"] or "") for c in calls), \
        "review must have run"


def test_clean_arm_run_has_no_stale_tm_leak(data_dir, monkeypatch):
    paragraphs = _paragraphs(20)
    glossary = _glossary()
    _seed_tm({source: STALE_TARGET for source in paragraphs})
    monkeypatch.setattr(core, "call_llm", _fake_llm(_translations(paragraphs)))

    first = _run("tm881-clean-1", paragraphs, glossary, batch_size=4)

    assert first["tm_used_count"] == 0
    assert all(p["from_tm"] is False for p in first["pairs"])
    assert all(LOCKED_TARGET in p["target"] for p in first["pairs"])

    # The clean run promotes compliant translations, so the same isolated arm
    # may hit TM again -- but only with a target that still uses the locked term.
    second = _run("tm881-clean-2", paragraphs, glossary, batch_size=4)

    assert any(p["from_tm"] for p in second["pairs"]), \
        "a clean run should leave reusable memory behind"
    for pair in second["pairs"]:
        assert LOCKED_TARGET in pair["target"], pair["target"]
        assert FORBIDDEN not in pair["target"]
    for source, record in core.load_tm(None).items():
        assert "云存档" not in record.get("target", ""), source


def test_reviewer_can_repair_a_tm_hit_that_uses_locked_term(data_dir, monkeypatch):
    """The other half of #881: review must be able to fix a stale hit."""
    paragraphs = [P0]
    glossary = _glossary()
    original = f"{LOCKED_TARGET}保存所有记录。"
    repaired = f"{LOCKED_TARGET}保存全部记录。"
    _seed_tm({P0: original})
    suggestion = [{
        "segment_id": 0,
        "severity": "actionable",
        "summary": "表达可以更准确",
        "explanation": "「全部」比「所有」更贴近原文。",
        "recommendation": "改用更准确的译法。",
        "suggested_target": repaired,
    }]

    def findings_for(system_prompt, user_prompt):
        # The blind review sees the candidate target, not a formal finding list.
        return [] if "这是盲审" in (system_prompt or "") else suggestion

    calls = []
    monkeypatch.setattr(core, "call_llm",
                        _fake_llm(_translations(paragraphs), findings_for, calls=calls))

    state = _run("tm881-review-repair", paragraphs, glossary)

    pair = state["pairs"][0]
    assert pair["target"] == repaired, "a compliant suggestion must repair the hit"
    assert pair["from_tm"] is False, "a repaired target is no longer a TM hit"
    assert pair["target_provenance"] == "reviewed"
    assert pair["reviewed"] is True
    stored = core.load_tm(None)
    key = core.tm_scope_key(TARGET, P0)
    assert stored[key]["target"] == repaired, "the repair must reach translation memory"
