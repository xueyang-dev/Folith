import json

import fitz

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
