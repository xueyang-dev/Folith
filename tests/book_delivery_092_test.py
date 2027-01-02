import json

import fitz
import pytest

import core
from folith import terminology, review_gate, pdf_ingestion
from folith.engine import candidates, glossary_ops


def test_sample_scope_is_not_a_section(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    profile = {"sections": [
        {"section_id": name, "start_segment": i, "end_segment": i}
        for i, name in enumerate(["intro", "main"])]}
    sample = {"source": "consumer society", "target": "消费社会", "scope": "section:0-1"}
    sources = ["A consumer society.", "In a consumer society."]
    entries, _ = terminology.extract_auto_terms_v2(
        sources, "zh", "offline", "", "test", document_profile=profile,
        call_llm=lambda *args, **kwargs: json.dumps([sample]))
    assert entries[0]["scope"] == "document"
    old = dict(entries[0], scope=sample["scope"], status="locked", origin="auto_frozen")
    user = dict(old, source="elsewhere", id="manual", scope="section:main", origin="user")
    state = {"document_profile": profile, "paras": sources}
    glossary_ops._freeze_glossary_state("scope", state, [old, user])
    saved = state["glossary_frozen"]["entries"]
    assert [x["scope"] for x in saved] == ["document", "section:main"]
    assert terminology.match_entry_ids_per_segment(
        sources, saved, document_profile=profile) == [[old["id"]], [old["id"]]]


def test_recheck_candidate_losses():
    state = {"pairs": [{"source": "A consumer society in 1997."}],
             "glossary": [{"source": "consumer society", "target": "消费社会", "status": "locked"}]}
    check = candidates._candidate_regression
    before = "1997年的消费社会〔3〕"
    assert "术语" in check(state, 0, before, "1997年的消费者社会〔3〕")
    assert "数字" in check(state, 0, before, "消费社会〔3〕")
    assert "注号" in check(state, 0, before, "1997年的消费社会")
    assert not check(state, 0, before, "1997年的消费社会。〔3〕")


def test_index_title_and_continuation():
    block = {"page_number": 2, "role": "body", "font_size": 10,
             "lines": [{"x0": 10, "text": "Alpha, 1,"}, {"x0": 25, "text": "2, 3"},
                       {"x0": 10, "text": "Beta, 4"}]}
    heading = {"page_number": 2, "role": "heading", "text": "Index"}
    title, a, b, c = pdf_ingestion._index_layout([block, heading])
    assert title == heading
    assert [x["continuation"] for x in [a, b, c]] == [False, True, False]


def _index_pdf(letter_size, letter_indent):
    document = fitz.open()
    page = document.new_page()
    page.insert_text((72, 60), "The last remarks of the closing chapter end here.", fontsize=11)
    page.insert_text((72, 110), "Index", fontsize=20)
    for x, groups in ((72, "AB"), (320, "CD")):
        y = 150
        for letter in groups:
            page.insert_text((x + letter_indent, y), letter, fontsize=letter_size)
            for n in range(1, 6):
                y += 15
                page.insert_text((x, y), f"{letter}lpha{n} topic, {n}, {n + 20},", fontsize=10)
                y += 13
                page.insert_text((x + 14, y), f"{n + 40}, {n + 60}", fontsize=10)
            y += 32
    data = document.tobytes()
    document.close()
    return data


@pytest.mark.parametrize("letter_size,letter_indent", [(15, 0), (15, 60), (10, 0), (10, 60)])
def test_index_letters_stay_above_their_entries(letter_size, letter_indent):
    paragraphs, _, _ = core.extract_document_paragraphs_with_report(
        "index.pdf", _index_pdf(letter_size, letter_indent))
    text = "\n".join(paragraphs)
    expected = ["closing chapter", "Index"]
    for letter in "ABCD":
        expected.append(f"\n{letter}\n")
        expected += [f"{letter}lpha{n} topic, {n}, {n + 20}, {n + 40}, {n + 60}" for n in range(1, 6)]
    positions = [text.find(item) for item in expected]
    assert -1 not in positions, text
    assert positions == sorted(positions), text


def test_reflow_notes_survive_and_do_not_duplicate():
    pairs = [{"source": "One.", "target": "One."}, {"source": "Two.", "target": "Two.〔82〕"}]
    state = {"segment_source_marks": [[{"text": n}] for n in ("81", "82")]}
    data = core.translations_to_pdf(pairs, state=state)
    with fitz.open(stream=data, filetype="pdf") as doc:
        text = doc[0].get_text()
        assert text.count("81") == text.count("82") == 1


def test_polysemy_after_rejoining_sentence():
    pair = {"source": "Different orders arrived, machinery was the standard of order.",
            "target": "不同的秩序降临，机器是秩序的标准。"}
    assert "polysemy_context" in review_gate.semantic_risk_reasons(pair)
    pair["target"] = "不同的订单送达，机器是秩序的标准。"
    assert not review_gate.semantic_risk_reasons(pair)


def test_reconcile_only_stales_receipts_that_saw_the_old_target():
    from folith.translation_evidence import reconcile_runtime_review_truth
    old, new = [{"phase": "formal_review", "segment_ids": [i], "review_event_id": str(i),
                 "dependency_segment_ids": [0, 1],
                 "translation_core": {"dependency_truth": [
                     {"segment_id": 0, "source": "A", "target": t}]}}
                for i, t in enumerate(["旧译", "新译"])]
    state = {"pairs": [{"source": "A", "target": "新译"}], "review_evidence": [old, new]}
    assert reconcile_runtime_review_truth(state)["events"] == 1
    assert old["freshness_status"] == "stale"
    assert "stale_segment_ids" not in new


def test_blind_candidate_has_no_unseen_sibling_targets():
    from folith.translation_evidence import build_runtime_review_packet
    packet = build_runtime_review_packet(
        {"paras": ["A", "B"], "pairs": []}, [{"source": "B", "target": "乙"}],
        [1], [], candidate_targets={1: "新译"}, blind=True,
        review_context={"_dependency_segment_ids": [0, 1],
                        "_dependency_target_segment_ids": [0, 1], "target_language": "zh"})
    assert packet["dependency_target_segment_ids"] == [1]


def test_high_frequency_cross_window_phrase_is_sent_to_extractor():
    assert "collective memory" in terminology._frequent_phrases(
        [f"Collective memory {i}" for i in range(8)])


def test_multi_issue_proposals_are_combined_before_blind_review():
    from folith.formal_review import _complete_semantic_repairs
    drafts = [dict(category="semantic_accuracy", severity="actionable", segment_id=8,
                   suggested_target=text, reason=reason)
              for text, reason in [("身处其中，目的地", "主语"), ("其存在，目的", "词义")]]
    def combine(provider, key, model, system, user, **kw):
        assert len(json.loads(user)[0]["issues"]) == 2
        return '{"8":"身处其中，目的"}'

    for mock, expected in [(lambda *a, **k: "{}", 2), (combine, 1)]:
        findings = [dict(x) for x in drafts]
        _complete_semantic_repairs(findings, [{"source": "Presence", "target": "其存在，目的地"}],
                                   8, "中文", dict(provider="p", api_key="", model="m"), mock)
        assert len(findings) == expected
        if expected == 2:
            assert all("suggested_target" not in f for f in findings)
        else:
            assert findings[0]["suggested_target"] == "身处其中，目的"
            assert len(findings[0]["component_findings"]) == 2


def test_quoted_prefix_is_not_an_organization_but_acronym_is():
    from folith.consistency import current_occurrences
    record = dict(source_form="UN", entity_type="organization", preferred_target="联合国")
    rows = current_occurrences(record, [
        dict(source="The preﬁx ‘un’ signals negation.", target="前缀“un”表示否定。"),
        dict(source="The UN met.", target="UN召开会议。")])
    assert [row["index"] for row in rows] == [1]


def test_original_title_gloss_after_question_mark():
    from folith.consistency import current_occurrences
    record = dict(source_form="welfare state", preferred_target="福利国家")
    rows = current_occurrences(record, [
        dict(source="Against the welfare state?", target="《反对福利国家？》（Against the welfare state?）")])
    assert rows[0]["variants"] == ["福利国家"]


def test_quote_continuation_and_nested_quotes():
    from folith.book_consistency import cross_segment_quotes, targeted_final_review_ids
    pairs = [dict(source="He said ‘Once.", target="他说：“从前。"),
             dict(source="It was ‘‘hard’’.", target="那时‘很难’。"),
             dict(source="Then it ended’.", target="后来结束了。")]
    assert targeted_final_review_ids({"pairs": pairs}) == [2]
    pairs[2]["target"] += "”"
    assert list(cross_segment_quotes(pairs)) == []


def test_complete_semantic_repairs_handles_transport_error_and_fenced_json():
    from folith.formal_review import _complete_semantic_repairs
    drafts = [dict(category="semantic_accuracy", severity="actionable", segment_id=4,
                   suggested_target="A", reason="原因一"),
              dict(category="semantic_accuracy", severity="actionable", segment_id=4,
                   suggested_target="B", reason="原因二")]
    cfg = dict(provider="p", api_key="", model="m")
    pairs = [{"source": "Text", "target": "旧译"}]

    def boom(*a, **k):
        raise RuntimeError("transient timeout")

    errored = [dict(x) for x in drafts]
    _complete_semantic_repairs(errored, pairs, 4, "中文", cfg, boom)
    assert len(errored) == 2
    assert all("suggested_target" not in f for f in errored)

    fenced = [dict(x) for x in drafts]
    _complete_semantic_repairs(
        fenced, pairs, 4, "中文", cfg,
        lambda *a, **k: '```json\n{"4": "合并后的完整译文"}\n```',
    )
    assert len(fenced) == 1
    assert fenced[0]["suggested_target"] == "合并后的完整译文"


def test_source_analysis_transient_error_does_not_fail_review_batch():
    from folith import translation_evidence as te
    calls = []

    def fake_call(provider, api_key, model, system_prompt, user_prompt, **kw):
        calls.append(system_prompt)
        if len(calls) == 1:
            raise RuntimeError("temporary analysis error")
        return "[]"

    findings, failed, trace = te.review_translation_batch_with_evidence(
        ["It is not without risk."], ["这并非没有风险。"], "", "", "简体中文",
        "p", "", "m", {}, call_llm=fake_call, segment_ids=[0], source_analysis=True,
    )
    assert not failed
    assert findings == []
    assert len(calls) == 2
    assert "source_analysis_ids" not in trace


def test_reconcile_runtime_review_truth_stales_legacy_event_alongside_keyed_event():
    from folith import translation_evidence as te
    state = {
        "pairs": [
            {"source": "A", "target": "A-new"},
            {"source": "B", "target": "B-new"},
        ],
        "review_evidence": [
            {
                "review_event_id": "evt-1",
                "event_type": "translation_review",
                "review_scope": "current_translation",
                "phase": "formal_review",
                "stage": "review",
                "status": "completed",
                "freshness_status": "current",
                "segment_ids": [0],
                "translation_core": {
                    "review_truth": [{"segment_id": 0, "source": "A", "target": "A-old"}],
                },
            },
            {
                "event_type": "translation_review",
                "review_scope": "current_translation",
                "phase": "formal_review",
                "stage": "review",
                "status": "completed",
                "freshness_status": "current",
                "segment_ids": [1],
                "translation_core": {
                    "review_truth": [{"segment_id": 1, "source": "B", "target": "B-old"}],
                },
            },
        ],
    }
    te.reconcile_runtime_review_truth(state)
    assert state["review_evidence"][0]["freshness_status"] == "stale"
    assert state["review_evidence"][1]["freshness_status"] == "stale"


def test_sparse_index_lines_and_none_pdf_pair_do_not_crash():
    from folith.engine.document_export import translations_to_pdf
    from folith.pdf_ingestion import _index_layout

    blocks = [
        {"page_number": 1, "role": "heading", "text": "Index", "y0": 10},
        {"page_number": 1, "role": "body", "font_size": 10, "y0": 30, "lines": [
            {"text": "Alpha, 12", "x0": None, "y0": None},
            {"text": None, "x0": 20, "y0": 42},
            {"text": "Beta, 34", "x0": 10, "y0": 54},
        ]},
    ]
    rows = list(_index_layout(blocks))
    assert rows and rows[0]["text"] == "Index"

    pdf_bytes = translations_to_pdf([None, {"source": "Hello", "target": "你好"}], target_lang="简体中文")
    assert isinstance(pdf_bytes, bytes) and pdf_bytes.startswith(b"%PDF")


def test_regression_guard_blocks_review_candidate_but_allows_explicit_term_revision():
    from folith import translation_candidates as tc

    def make_state(origin, new_target):
        pair = {"source": "A consumer society in 1997.", "target": "1997年的消费社会。", "segment_uid": "s0"}
        record = {
            "candidate_id": "c-1",
            "segment_index": 0,
            "segment_uid": "s0",
            "source": pair["source"],
            "baseline_target": pair["target"],
            "candidate_target": new_target,
            "baseline": tc.pair_signature(pair),
            "origin": origin,
            "status": tc.STATUS_PENDING,
        }
        return {
            "pairs": [pair],
            "glossary": [{"source": "consumer society", "target": "消费社会", "status": "locked"}],
            "translation_candidates": [record],
        }

    review_state = make_state(tc.ORIGIN_REVIEW, "1997年的消费者社会。")
    res_review, dirty_review = candidates.apply_candidate_in_state(review_state, "j1", "c-1")
    assert not dirty_review and res_review["conflict"] == "candidate_regression"

    term_state = make_state(tc.ORIGIN_TERM, "1997年的消费者社会。")
    res_term, dirty_term = candidates.apply_candidate_in_state(term_state, "j1", "c-1")
    assert dirty_term and res_term["committed"] is True
    assert term_state["pairs"][0]["target"] == "1997年的消费者社会。"


def test_review_candidate_cannot_drop_another_number_or_change_a_unit():
    check = candidates._candidate_regression
    state = {"target_lang": "简体中文", "pairs": [
        {"source": "We recruited 24 patients and 24 volunteers."},
        {"source": "The mean distance was 15 km."},
    ]}
    partial = "招募了24名患者和若干志愿者。"
    assert "数字" in check(state, 0, partial, "招募了患者和志愿者。")
    assert not check(state, 0, partial, "我们招募了24名患者和若干志愿者。")
    assert not check(state, 0, partial, "招募了24名患者和24名志愿者。")
    assert "15" in check(state, 1, "平均距离为15公里。", "平均距离为15米。")
    assert "15" in check(state, 1, "平均距离为15公里。", "平均距离未知。")


def test_review_candidate_distinguishes_context_hint_from_wrong_sense():
    from folith import concept_cards

    decisions = {}
    concept_cards.record_concept_decision(
        decisions, member_keys=["bank"], contextual_variants=[
            {"target": "银行", "context_cues": ["deposit"], "sense_label": "机构"},
            {"target": "河岸", "context_cues": ["river"], "sense_label": "地形"},
        ])
    state = {"pairs": [{"source": "The bank deposit was large."}],
             "glossary": [{"source": "bank", "target": "银行", "status": "locked"}],
             "concept_decisions": decisions}
    check = candidates._candidate_regression
    assert not check(state, 0, "银行存款很多。", "金融机构存款很多。")
    assert "术语" in check(state, 0, "金融机构存款很多。", "河岸存款很多。")
