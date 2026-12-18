"""OC-106: preview fast paths must keep the existing decisions byte-for-byte.

Two independent optimizations are pinned here:

* ``partial_leak.findings_for_segment`` skips the target-script/line/ratio work
  for single-line Latin source when the target language allows Latin only.
* ``review_queues.classify`` reuses the risk report already computed by
  ``review_workbench_view`` for the same inputs, and scores each segment once.
"""
from __future__ import annotations

import copy
import random
import re

import pytest

from folith import partial_leak as pl
from folith import delivery, editorial_polish, review_queues, segment_risk, workbench_view
from folith.qt import _review_view


# ---------------------------------------------------------------------------
# partial_leak: reference copy of the pre-OC-106 decision path
# ---------------------------------------------------------------------------

def _reference_findings_for_segment(segment_index, source, target, target_lang,
                                    *, glossary=()):
    src = "" if source is None else str(source)
    tgt = "" if target is None else str(target)
    if not src.strip() or not tgt.strip():
        return []
    source_norm = pl._normal(src)
    target_norm = pl._normal(tgt)
    if not source_norm or source_norm.casefold() == target_norm.casefold():
        return []
    target_primary = pl._target_primary_script(tgt, target_lang)
    leaked_lines = []
    exempt_lines = []
    target_folded = target_norm.casefold()
    for raw_line in re.split(r"\r\n|\r|\n", src):
        line = pl._normal(raw_line)
        if not line or not pl._line_has_text(line):
            continue
        if pl._is_exempt(line, glossary):
            exempt_lines.append(line)
            continue
        if pl._primary_script(pl._strip_preserved(line)) == target_primary:
            continue
        if line.casefold() in target_folded:
            leaked_lines.append(line)
    if leaked_lines:
        shown = " / ".join(leaked_lines[:3])
        return [pl._finding(
            segment_index, src, tgt,
            summary="译文中有整行/整句仍是原文",
            reason=f"段内 {len(leaked_lines)} 行/句与原文相同：{shown}",
            detected_text="\n".join(leaked_lines[:3]),
            explanation=(
                "该段不是整段照抄，但其中若干行/句仍与原文完全相同；"
                "这些内容没有翻译，下一段解释的语言例证也可能因此对不上。"),
            recommendation=(
                "把仍是原文的行/句翻成目标语言；专有名词、代码、URL 与"
                "明确标记保留的内容可以保留。"),
        )]
    ratio_reason = pl._ratio_finding(src, tgt, target_lang, glossary, exempt_lines)
    if ratio_reason:
        return [pl._finding(
            segment_index, src, tgt,
            summary="译文里仍有较多源文片段",
            reason=ratio_reason,
            detected_text=target_norm[:160],
            explanation=(
                "译文同时含有目标语言文字和较大比例的源文文字；"
                "可能只翻译了部分句子，或把原文片段原样留在译文中。"),
            recommendation=(
                "对照原文补齐未翻译的片段；专有名词、代码与明确保留项可保留。"),
        )]
    return []


def test_partial_leak_fast_path_keeps_single_line_latin_exact():
    glossary = [{"source": "OpenAI", "target": "OpenAI",
                 "behavior": "preserve", "status": "locked"}]
    cases = [
        ("Source 0", "Target 0", "fr", ()),
        ("Source 0", "Target 0, with Source 0", "English", ()),
        ("Café société", "Société café", "fr", ()),
        ("OpenAI GPT-4o mini was released.", "OpenAI GPT-4o mini 已发布。",
         "简体中文", tuple(glossary)),
        ("The committee reviewed the proposal.", "The committee reviewed the proposal.",
         "fr", ()),
        ("See https://example.org/data", "Voir https://example.org/data", "fr", ()),
        ("12345", "67890", "fr", ()),
    ]
    for source, target, lang, entries in cases:
        expected = _reference_findings_for_segment(0, source, target, lang,
                                                   glossary=entries)
        assert pl.findings_for_segment(0, source, target, lang,
                                       glossary=entries) == expected, (source, target, lang)


def test_partial_leak_fast_path_requires_source_scripts_subset_of_latin():
    for lang in ("fr", "English", "de"):
        for source, target in (
            ("Hello world 你好世界你好世界", "你好世界你好世界你好世界"),
            ("Hello world 你好世界你好世界", "Bonjour 你好世界你好世界你好世界"),
        ):
            expected = _reference_findings_for_segment(0, source, target, lang)
            assert expected and expected[0]["severity"] == "actionable"
            assert pl.findings_for_segment(0, source, target, lang) == expected


def test_partial_leak_fast_path_does_not_call_target_or_ratio_helpers(monkeypatch):
    def boom(*_a, **_k):
        raise AssertionError("fast path must not run the slow target/ratio path")

    monkeypatch.setattr(pl, "_target_primary_script", boom)
    monkeypatch.setattr(pl, "_ratio_finding", boom)
    assert pl.findings_for_segment(0, "Source 7", "Target 7", "fr") == []


def test_partial_leak_fast_path_equivalence_over_fuzz_cases():
    sources = [
        "The first line is translated.\nThe second line stays in English.",
        "Chapter One……… 1\nThe chapter explains the method.",
        "The committee reviewed the proposal, the budget, and the timeline in detail.",
        "The committee reviewed the proposal.\nThe budget stays in English.",
        "第一行已经翻译。\nThe second line stays in English.",
        "Ομήρου Οδύσσεια",
        "مرحبا بالعالم",
        "The URL https://example.org/a and email a@example.org stay.",
        "abc",
        "",
    ]
    targets = [
        "Target 0",
        "第一行已经翻译。\nThe second line stays in English.",
        "Le comité a examiné la proposition.",
        "委员会审阅了提案、预算以及 timeline in detail。",
        "第一行已经翻译。\n第二行也已经翻译。",
        "Η Οδύσσεια του Ομήρου",
        "مرحبا بالعالم",
        "https://example.org/a a@example.org",
        "中文 xxxxxxxxxxxxxxxxxxxx",
        "",
    ]
    langs = ("fr", "English", "de", "简体中文", "ja", "ar")
    glossary = [{"source": "OpenAI", "target": "OpenAI",
                 "behavior": "preserve", "status": "locked"}]
    for source in sources:
        for target in targets:
            for lang in langs:
                for entries in ((), glossary):
                    assert pl.findings_for_segment(
                        0, source, target, lang, glossary=entries
                    ) == _reference_findings_for_segment(
                        0, source, target, lang, glossary=entries
                    ), (source, target, lang, entries)


# ---------------------------------------------------------------------------
# review_queues: reference copy of the pre-OC-106 classification path
# ---------------------------------------------------------------------------

def _reference_classify(state, *, job_id):
    from folith import translation_evidence
    state = state or {}
    readiness = translation_evidence.translation_review_readiness(state)
    pairs = state.get("pairs") or []
    current = set(review_queues._indexes(readiness.get("current_segment_ids")))
    skipped = set(review_queues._indexes(readiness.get("skipped_segment_ids")))
    missing = set(review_queues._indexes(readiness.get("missing_segment_ids")))
    stale = set(review_queues._indexes(readiness.get("stale_segment_ids")))
    failed = set(review_queues._indexes(readiness.get("failed_segment_ids")))
    skipped_reasons = readiness.get("skipped_segment_reasons") or {}
    expected = set(review_queues._indexes(readiness.get("expected_segment_ids")))
    if not expected:
        expected = {index for index, pair in enumerate(pairs)
                    if isinstance(pair, dict) and not pair.get("excluded")
                    and str(pair.get("target") or "").strip()}
    failed_segments = review_queues._failed_segments(state)
    findings = review_queues._risk_findings(state, pairs)
    for finding in findings:
        if isinstance(finding, dict):
            expected.update(review_queues._indexes(finding.get("segment_indexes")))
    expected.update(failed_segments)
    # #1020: a completed task must route source paragraphs with an empty target
    # to must-review even when review is not required.
    if state.get("p2_done"):
        expected.update(index for index, pair in enumerate(pairs)
                        if isinstance(pair, dict) and not pair.get("excluded")
                        and str(pair.get("source") or "").strip()
                        and not str(pair.get("target") or "").strip())
    if readiness.get("required"):
        expected.update(index for index, pair in enumerate(pairs)
                        if isinstance(pair, dict) and not pair.get("excluded")
                        and not str(pair.get("target") or "").strip())
    expected = {index for index in expected if 0 <= index < len(pairs)}
    glossary = review_queues._glossary(state)
    difficulty = state.get("editorial_difficulty")
    seed_job = str(job_id or state.get("job_id") or state.get("filename") or "")
    segments = {}
    sample_pool = {}
    for index in sorted(expected):
        pair = pairs[index] if isinstance(pairs[index], dict) else {}
        explicit = difficulty
        if isinstance(difficulty, dict):
            explicit = difficulty.get(index)
        elif isinstance(difficulty, (list, tuple)):
            explicit = difficulty[index] if index < len(difficulty) else None
        reasons = []
        if index in failed:
            reasons.append("review_failed")
        if index in stale:
            reasons.append("review_stale")
        if index in missing:
            reasons.append("review_missing")
        if not str(pair.get("target") or "").strip():
            reasons.append("malformed_output")
        if index in failed_segments:
            reasons.append("protocol_failure")
        low = segment_risk.segment_is_low_risk(
            pair, findings, index=index, glossary=glossary, difficulty=explicit)
        if not low and not reasons:
            risk = segment_risk.assess_segment(
                pair, index=index, findings=findings, glossary=glossary,
                difficulty=explicit)
            if risk.flagged:
                reasons.extend(signal.code for signal in risk.reasons)
            elif risk.skipped:
                reasons.append(risk.skipped)
            else:
                reasons.append("segment_risk")
        if reasons:
            queue = review_queues.MUST_REVIEW
        else:
            queue = review_queues.LOW_RISK
            if index in current:
                sample_pool[index] = pair
        segments[str(index)] = {
            "segment_index": index,
            "queue": queue,
            "reasons": reasons,
            "reviewed": index in current,
            "skipped": index in skipped,
        }
    for index in review_queues._sample_indexes(pairs, sample_pool, seed_job):
        row = segments[str(index)]
        row["queue"] = review_queues.SPOT_CHECK
        row["reasons"] = ["spot_sample"]
    for row in segments.values():
        if row["queue"] != review_queues.LOW_RISK:
            continue
        index = row["segment_index"]
        if index in skipped:
            row["reasons"] = [str(skipped_reasons.get(str(index))
                                   or "clean_deterministic")]
        elif index in current:
            row["reasons"] = ["review_current"]
        elif not readiness.get("required"):
            row["reasons"] = ["review_not_required"]
    counts = {queue: sum(row["queue"] == queue for row in segments.values())
              for queue in review_queues.QUEUE_ORDER}
    counts["all"] = len(segments)
    return {"counts": counts, "segments": segments,
            "rule_version": review_queues.RULE_VERSION,
            "spot_rate": review_queues.SPOT_SAMPLE_RATE}


def _clean_state(count=30):
    state = {
        "target_lang": "English",
        "translation_core_review_required": True,
        "p1_done": True,
        "p2_done": True,
        "pairs": [
            {"source": f"Source {index}", "target": f"译文-{index}"}
            for index in range(count)
        ],
        "findings": [],
        "review_evidence": [{
            "phase": "formal_review", "review_event_id": "ev-oc106",
            "segment_ids": list(range(count)), "decision": "pass",
        }],
    }
    return state


def _mixed_state():
    state = _clean_state(8)
    state["pairs"][1].update(tm_match="fuzzy", tm_score=0.72)
    state["pairs"][2].update(qe_score=0.2)
    state["pairs"][3]["readonly"] = True
    state["pairs"][4]["human_edited"] = True
    state["pairs"][5]["target"] = ""
    state["source_quality_gate"] = {"flags": [
        {"segment_index": 6, "text": "fragment"}]}
    state["findings"] = [{
        "severity": "blocking", "type": "check", "category": "semantic_accuracy",
        "summary": "problem", "status": "open", "segment_index": 7,
    }, {
        "severity": "actionable", "type": "review", "segment_id": 2,
        "category": "semantic_accuracy", "summary": "review opinion",
        "status": "open",
    }]
    state["translation_failures"] = [
        {"offset": 5, "segment_count": 1}]
    return state


def _rich_state():
    state = _clean_state(12)
    state["editorial_difficulty"] = {0: 0.6, 1: 0.1}
    state["glossary_frozen"] = {"entries": [
        {"source": "Source 2", "target": "源 2", "status": "locked"}]}
    state["pairs"][2].update(tm_match="context_conflict",
                             tm_review_reason="same source")
    state["pairs"][3]["editorial_difficulty"] = 0.35
    state["source_quality_gate"] = {"flags": [
        {"segment_index": 4, "text": "fragment"}]}
    state["review_evidence"] = [{
        "phase": "formal_review", "review_event_id": "ev-oc106",
        "segment_ids": [0, 1, 2, 3, 4, 5, 6, 7, 8], "decision": "pass",
    }]
    state["findings"] = [{
        "severity": "actionable", "type": "glossary",
        "category": "terminology_consistency", "summary": "term",
        "status": "open", "segment_index": 8,
    }]
    return state


@pytest.mark.parametrize("state_factory", [_clean_state, _mixed_state, _rich_state])
def test_classify_is_equivalent_with_and_without_precomputed_risk(state_factory):
    state = state_factory()
    expected = _reference_classify(state, job_id="job-oc106")
    assert review_queues.classify(state, job_id="job-oc106") == expected

    captured = []
    workbench_view.review_workbench_view(state, risk_report_out=captured)
    assert len(captured) == 1 and captured[0].all_risks
    assert review_queues.classify(
        state, job_id="job-oc106", risk_report=captured[0]) == expected


def test_attach_reuses_precomputed_risk_without_reassessing(monkeypatch):
    state = _clean_state(30)
    expected = _reference_classify(state, job_id="job-oc106")
    view = _review_view.review_workbench_view(state, "job-oc106")
    assert "_risk_report" in view
    calls = []

    def boom(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("attach must reuse the view's risk report")

    monkeypatch.setattr(segment_risk, "assess_segment", boom)
    review_queues.attach(view, state, job_id="job-oc106")
    assert calls == []
    assert "_risk_report" not in view
    assert view["review_queues"]["counts"] == expected["counts"]


def test_attach_view_output_matches_reference_on_mixed_state():
    state = _mixed_state()
    expected = _reference_classify(state, job_id="job-oc106")
    view = _review_view.review_workbench_view(state, "job-oc106")
    review_queues.attach(view, state, job_id="job-oc106")
    assert "_risk_report" not in view
    assert view["review_queues"] == {
        "counts": expected["counts"],
        "rule_version": expected["rule_version"],
        "spot_rate": expected["spot_rate"],
    }
    by_segment = {int(key): row for key, row in expected["segments"].items()}
    for item in [*(view.get("queue_items") or []),
                 *(view.get("auto_handled_items") or [])]:
        assert item.get("review_queue") == review_queues.queue_for_item(item, by_segment)
    assert view["segment_risk"] == workbench_view.review_workbench_view(
        state)["segment_risk"]


def test_risk_report_reuse_falls_back_when_pairs_change_in_place():
    state = _clean_state(3)
    view = _review_view.review_workbench_view(state, "job-cache")
    report = view["_risk_report"]
    state["pairs"][0]["readonly"] = True
    state["pairs"][1].update(tm_match="fuzzy", tm_score=0.99)
    expected = _reference_classify(state, job_id="job-cache")
    assert expected["counts"][review_queues.MUST_REVIEW] == 2
    assert review_queues.classify(
        state, job_id="job-cache", risk_report=report) == expected


def test_risk_report_reuse_falls_back_when_findings_or_threshold_change():
    state = _clean_state(3)
    view = _review_view.review_workbench_view(state, "job-cache")
    report = view["_risk_report"]
    state["findings"] = [{
        "severity": "blocking", "type": "check",
        "category": "semantic_accuracy", "summary": "problem",
        "status": "open", "segment_indexes": [1],
    }]
    expected = _reference_classify(state, job_id="job-cache")
    assert expected["counts"][review_queues.MUST_REVIEW] == 1
    assert review_queues.classify(
        state, job_id="job-cache", risk_report=report) == expected

    other = _clean_state(3)
    other["pairs"][1].update(tm_match="fuzzy", tm_score=0.99)
    bad_report = segment_risk.assess_segments(other["pairs"], threshold=0.99)
    expected_other = _reference_classify(other, job_id="job-cache")
    assert expected_other["counts"][review_queues.MUST_REVIEW] == 1
    assert review_queues.classify(
        other, job_id="job-cache", risk_report=bad_report) == expected_other


def test_report_dict_shape_remains_stable_with_all_risks_retained():
    report = segment_risk.assess_segments(
        [{"source": "a", "target": "b"}, {"source": "c", "target": "d"}],
        findings=[])
    assert len(report.all_risks) == 2
    assert set(report.to_dict()) == {
        "threshold", "flagged_count", "scored_count", "skipped_count", "flagged"}



def test_risk_cache_hits_with_canonical_inputs_on_rich_state(monkeypatch):
    state = _rich_state()
    expected = _reference_classify(state, job_id="job-cache-rich")
    view = _review_view.review_workbench_view(state, "job-cache-rich")
    report = view["_risk_report"]
    assert report is not None and report.input_signature
    calls = []

    def boom(*args, **kwargs):
        calls.append(("assess", args, kwargs))
        raise AssertionError("cache hit must not re-score segments")

    monkeypatch.setattr(segment_risk, "assess_segment", boom)
    monkeypatch.setattr(segment_risk, "assess_segments", boom)
    assert review_queues.classify(
        state, job_id="job-cache-rich", risk_report=report) == expected
    assert calls == [], "canonical risk report must be reused without rescoring"
    assert report.input_signature == segment_risk.risk_input_signature(
        state["pairs"], review_queues._risk_findings(state, state["pairs"]),
        review_queues._glossary(state),
        difficulty=state.get("editorial_difficulty"))


@pytest.mark.parametrize("mutation", ["content", "glossary", "difficulty"])
def test_risk_cache_invalidates_when_content_glossary_or_difficulty_changes(mutation):
    state = _rich_state()
    report = _review_view.review_workbench_view(
        state, "job-cache-mutate")["_risk_report"]
    mutated = copy.deepcopy(state)
    if mutation == "content":
        mutated["pairs"][0]["target"] = "另一个完全不同的译文。"
    elif mutation == "glossary":
        mutated["glossary_frozen"]["entries"][0]["target"] = "另一个锁定译名"
    else:
        mutated["editorial_difficulty"][0] = 0.95
    mutated_signature = segment_risk.risk_input_signature(
        mutated["pairs"], review_queues._risk_findings(mutated, mutated["pairs"]),
        review_queues._glossary(mutated),
        difficulty=mutated.get("editorial_difficulty"))
    assert mutated_signature != report.input_signature
    expected = review_queues.classify(mutated, job_id="job-cache-mutate")
    calls = []
    original = segment_risk.assess_segment

    def counting(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(segment_risk, "assess_segment", counting)
        got = review_queues.classify(
            mutated, job_id="job-cache-mutate", risk_report=report)
    assert calls, "changed inputs must invalidate the cached risk report"
    assert got == expected

def _randomized_state(seed: int) -> dict:
    rng = random.Random(seed)
    count = rng.randint(1, 30)
    pairs = []
    for index in range(count):
        pair = {"source": f"Source {index}", "target": f"译文-{index}"}
        if rng.random() < 0.85:
            pair["segment_id"] = rng.choice(
                [index, str(index), f" {index} ", (index * 7) % (count + 5)])
        if rng.random() < 0.08:
            pair["target"] = ""
        if rng.random() < 0.08:
            pair["readonly"] = True
        if rng.random() < 0.08:
            pair.update(tm_match="fuzzy", tm_score=rng.uniform(0.5, 0.9))
        if rng.random() < 0.08:
            pair["qe_score"] = rng.uniform(0.1, 0.4)
        pairs.append(pair)
    segment_ids = [pair["segment_id"] for pair in pairs
                   if pair.get("segment_id") is not None]
    locations = list(range(count))
    raw_locations = locations + [str(index) for index in locations]
    if count > 1:
        raw_locations.append(f" {rng.randrange(count)} ")
    findings = []
    for serial in range(rng.randint(0, count * 2)):
        finding = {
            "type": rng.choice(["check", "glossary", "entity_conflict",
                                "review", "source_quality_gate"]),
            "severity": rng.choice(["blocking", "actionable", "critical",
                                    "informational"]),
            "category": rng.choice(["semantic_accuracy",
                                    "terminology_consistency",
                                    "entity_conflict"]),
            "status": rng.choice(["open", "open", "open", "resolved", "ignored",
                                  "closed", "dismissed", "stale"]),
            "summary": f"finding-{serial}",
        }
        location = rng.choice([
            "segment_index", "segment_indexes", "affected_segment_ids",
            "segment_id", "segment_index+segment_id"])
        if location == "segment_index":
            finding["segment_index"] = rng.choice(raw_locations)
        elif location == "segment_indexes":
            finding["segment_indexes"] = [
                rng.choice(raw_locations)
                for _ in range(rng.randint(1, 3))]
        elif location == "affected_segment_ids":
            finding["affected_segment_ids"] = [
                rng.choice(raw_locations)
                for _ in range(rng.randint(1, 3))]
        elif location == "segment_id":
            finding["segment_id"] = (
                rng.choice(segment_ids) if segment_ids and rng.random() < 0.7
                else rng.choice([rng.randrange(-1, count + 4),
                                 str(rng.randrange(count)), "not-a-number"]))
        else:
            finding["segment_index"] = rng.choice(raw_locations)
            finding["segment_id"] = (rng.choice(segment_ids) if segment_ids
                                     else rng.randrange(count))
        if finding["status"] == "resolved":
            finding["resolved"] = True
        elif finding["status"] == "dismissed":
            finding["dismissed"] = True
        if rng.random() < 0.1:
            finding["type"] = "glossary"
            finding["detector"] = "Terminology QA"
        findings.append(finding)
    flags = []
    for _ in range(rng.randint(0, 3)):
        flags.append({
            "segment_index": rng.choice(raw_locations),
            "text": "fragment",
            **({"confirmed": True} if rng.random() < 0.2 else {}),
            **({"resolved": True} if rng.random() < 0.2 else {}),
        })
    reviewed = [index for index in range(count) if rng.random() < 0.7]
    state = {
        "target_lang": "English",
        "translation_core_review_required": rng.random() < 0.7,
        "p1_done": True,
        "p2_done": True,
        "pairs": pairs,
        "findings": findings,
        "source_quality_gate": {"flags": flags},
        "review_evidence": [{
            "phase": "formal_review", "review_event_id": "ev-random",
            "segment_ids": reviewed, "decision": "pass",
        }],
    }
    if rng.random() < 0.3:
        state["glossary_frozen"] = {"entries": [
            {"source": f"Source {rng.randrange(count)}", "target": "术语"}]}
    if rng.random() < 0.3:
        state["editorial_difficulty"] = {
            index: rng.uniform(0.0, 0.7) for index in range(count)
            if rng.random() < 0.3}
    return state


@pytest.mark.parametrize("seed", range(100))
def test_classify_matches_reference_on_randomized_findings(seed):
    state = _randomized_state(seed)
    expected = _reference_classify(state, job_id=f"random-{seed}")
    assert review_queues.classify(
        state, job_id=f"random-{seed}") == expected


def test_classify_scales_linearly_with_segments_and_findings(monkeypatch):
    def state(count):
        return {
            "pairs": [{"segment_id": index, "source": f"Source {index}",
                       "target": f"译文-{index}"}
                      for index in range(count)],
            "findings": [{"type": "check", "severity": "blocking",
                          "segment_index": index, "status": "open",
                          "summary": "problem"}
                         for index in range(0, count, 10)],
        }

    def processed(count):
        calls = 0
        original = segment_risk._is_active

        def counting(finding):
            nonlocal calls
            calls += 1
            return original(finding)

        with monkeypatch.context() as patch:
            patch.setattr(segment_risk, "_is_active", counting)
            review_queues.classify(state(count), job_id="scale")
        return calls

    small = processed(2000)
    large = processed(4000)
    assert large <= 3 * small, (small, large)


# ---------------------------------------------------------------------------
# review_workbench_view: one review_evidence index for finding contexts
# ---------------------------------------------------------------------------

_REAL_FINDING_CONTEXT = delivery.finding_context


def _reference_finding_context(state, finding):
    """Old per-finding full scan of review_evidence, used as the oracle."""
    index = delivery._segment_index(finding)
    event_id = finding.get("review_event_id") or finding.get("finding_instance_id")
    matched = []
    for entry in state.get("review_evidence") or []:
        if not ((event_id and entry.get("review_event_id") == event_id)
                or (not event_id and finding.get("type") == "review"
                    and not entry.get("review_event_id"))):
            continue
        segment_ids = entry.get("segment_ids") or []
        if index in segment_ids or str(index) in {str(x) for x in segment_ids}:
            matched.append(entry)
    reduced = dict(state)
    reduced["review_evidence"] = matched
    return _REAL_FINDING_CONTEXT(reduced, dict(finding))


def _reference_review_workbench_view(state):
    def scanning(context_state, finding, **kwargs):
        return _reference_finding_context(context_state, finding)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(delivery, "finding_context", scanning)
        return workbench_view.review_workbench_view(state)


def _random_review_context_state(seed: int) -> dict:
    rng = random.Random(seed)
    count = rng.randint(1, 10)
    pairs = [
        {"source": f"Source {index}", "target": f"译文-{index}",
         "segment_id": rng.choice([index, str(index)])}
        for index in range(count)
    ]
    events = []
    for serial in range(rng.randint(0, 8)):
        pool = [*range(count), *[str(index) for index in range(count)],
                None, "ghost", f" {rng.randrange(count)} "]
        segments = [rng.choice(pool) for _ in range(rng.randint(0, 4))]
        if segments and rng.random() < 0.3:
            segments.append(segments[0])
        event = {
            "phase": rng.choice(["formal_review", "translation_review", "other"]),
            "review_event_id": rng.choice(
                [f"ev-{serial}", f"ev-{serial}", "", None]),
            "decision": rng.choice(["pass", "findings", "failed"]),
            "segment_ids": segments,
        }
        if rng.random() < 0.5:
            event["evidence_ids"] = [f"ref-{serial}-0", f"ref-{serial}-1"]
        if rng.random() < 0.5:
            event["requests"] = [{"evidence_id": f"ref-{serial}-0", "payload": "x"}]
        if rng.random() < 0.4:
            event["completion_receipt"] = {
                "reviewed_segment_ids": list(rng.sample(
                    range(count), min(count, rng.randint(0, 2))))}
        events.append(event)
    event_ids = [event.get("review_event_id") for event in events] + [
        "missing-ev", "", None]
    findings = []
    for serial in range(rng.randint(0, 15)):
        kind = rng.choice(
            ["check", "review", "glossary", "entity_conflict", "source_quality_gate"])
        finding = {
            "finding_id": f"f-{seed}-{serial}", "type": kind,
            "severity": rng.choice(["blocking", "actionable", "informational"]),
            "category": rng.choice(
                ["semantic_accuracy", "terminology_consistency", "style"]),
            "summary": f"summary-{serial}", "reason": "reason",
            "explanation": "explanation", "recommendation": "recommendation",
            "status": rng.choice(["open", "open", "resolved", "dismissed"]),
        }
        if finding["status"] == "resolved":
            finding["resolved"] = True
        if rng.random() < 0.85:
            if rng.random() < 0.5:
                finding["segment_index"] = rng.choice(
                    [*range(count), str(rng.randrange(count)), None])
            if rng.random() < 0.5:
                finding["segment_id"] = rng.choice(
                    [*range(count), str(rng.randrange(count)), None])
        if rng.random() < 0.75:
            finding[rng.choice(["review_event_id", "finding_instance_id"])] = \
                rng.choice(event_ids)
        if kind == "review" and rng.random() < 0.4:
            finding["input_fingerprint"] = f"fp-{serial}"
        if rng.random() < 0.7:
            finding["evidence_refs"] = [
                f"ref-{rng.randrange(max(1, len(events)))}-{rng.randint(0, 1)}"
                for _ in range(rng.randint(0, 2))]
        if rng.random() < 0.3:
            finding["suggested_target"] = "suggestion"
        findings.append(finding)
    return {
        "pairs": pairs, "findings": findings, "review_evidence": events,
        "target_lang": "简体中文",
        "translation_core_review_required": rng.random() < 0.7,
    }


@pytest.mark.parametrize("seed", range(60))
def test_review_finding_context_and_workbench_match_reference_on_randomized_states(seed):
    state = _random_review_context_state(seed)
    for finding in state["findings"]:
        assert delivery.finding_context(state, dict(finding)) == \
            _reference_finding_context(state, dict(finding)), (seed, finding)
    assert workbench_view.review_workbench_view(state) == \
        _reference_review_workbench_view(state), seed


class _CountingEvidence(list):
    def __init__(self, values=()):
        super().__init__(values)
        self.iterations = 0
        self.yielded = 0

    def __iter__(self):
        self.iterations += 1
        for value in super().__iter__():
            self.yielded += 1
            yield value


def _workbench_scale_state(count):
    events = _CountingEvidence(
        {
            "phase": "formal_review", "review_event_id": f"ev-{index}",
            "segment_ids": [index], "decision": "pass",
            "evidence_ids": [f"ref-{index}"], "requests": [],
        }
        for index in range(count))
    return {
        "pairs": [{"segment_id": index, "source": f"Source {index}",
                   "target": f"译文-{index}"} for index in range(count)],
        "findings": [{
            "finding_id": f"f-{index}", "type": "check",
            "severity": "actionable", "category": "semantic_accuracy",
            "summary": "problem", "status": "open", "segment_index": index,
            "review_event_id": f"ev-{index}", "evidence_refs": [f"ref-{index}"],
        } for index in range(count)],
        "review_evidence": events,
        "target_lang": "简体中文",
        "translation_core_review_required": True,
    }


def test_review_workbench_indexes_review_evidence_once_for_findings():
    def yielded(count):
        state = _workbench_scale_state(count)
        workbench_view.review_workbench_view(state)
        return state["review_evidence"].yielded

    small = yielded(200)
    large = yielded(400)
    assert large <= 3 * small, (small, large, large / small)


# ---------------------------------------------------------------------------
# editorial_polish.TermHitsIndex: glossary term hits precomputed once
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("seed", range(80))
def test_term_hits_index_matches_reference_count(seed):
    rng = random.Random(seed)
    alphabet = "abAB fO"
    terms = []
    for _ in range(rng.randint(0, 10)):
        value = "".join(rng.choice(alphabet)
                        for _ in range(rng.randint(0, 6)))
        terms.append(rng.choice([
            value, value.upper(), f"  {value}  ",
            {"source": value}, {"term": value}, {"text": value},
        ]))
    source = "".join(rng.choice(alphabet)
                     for _ in range(rng.randint(0, 25)))
    expected = editorial_polish._term_hits(source, terms)
    assert editorial_polish.TermHitsIndex(terms).hits(source) == expected


class _CountingTerm:
    calls = 0

    def __init__(self, value):
        self.value = value

    def __bool__(self):
        return True

    def __str__(self):
        type(self).calls += 1
        return self.value


def test_term_hits_index_scales_linearly_with_segments_and_glossary():
    def stringified(count):
        _CountingTerm.calls = 0
        state = {
            "target_lang": "简体中文",
            "pairs": [{
                "source": f"Segment {index} has a source sentence with words",
                "target": f"译文 {index}",
            } for index in range(count)],
            "glossary_frozen": {
                "entries": [_CountingTerm(f"term-{index}")
                            for index in range(count)],
            },
        }
        review_queues.classify(state, job_id="scale")
        return _CountingTerm.calls

    small = stringified(200)
    large = stringified(400)
    assert large <= 3 * small, (small, large, large / small)
