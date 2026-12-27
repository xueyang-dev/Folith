"""Regression cases for the long-book audit, no provider access."""
import json

import pytest

import core
from folith import context, repair, repair_stage, terminology
from folith.engine.glossary_checks import check_number_structure


@pytest.mark.parametrize("source,good,bad", [
    ("150 million francs", "1.5亿法郎", "150亿法郎"),
    ("90 million", "9000万", "90亿"),
    ("90 million", "90,000,000", "9000"),
    ("-90 million", "负9000万", "9000万"),
    ("150 million dollars", "1.5亿美元", "150亿美元"),
    ("5 Swiss francs", "5瑞士法郎", "5法国法郎"),
    ("90 million and 90 million", "9000万和9000万", "9000万"),
])
def test_counts(source, good, bad):
    assert not check_number_structure(source, good, "简体中文")
    assert check_number_structure(source, bad, "简体中文")


@pytest.mark.parametrize("source,good,bad,language", [
    ("7 million", "7 millones", "8 millones", "Español"),
    ("1.7 billion users", "1,7 milliard d’utilisateurs", "17 milliards d’utilisateurs", "Français"),
    ("7 million", "7 миллионов", "70 миллионов", "Русский"),
    ("7 million", "٧ ملايين", "٨ ملايين", "العربية"),
    ("2 trillion", "2 Billionen", "3 Billionen", "Deutsch"),
    ("-5 degrees", "零下 5 度", "5 度", "简体中文"),
    ("90 million", "9000 万", "90", "简体中文"),
    ("90 million", "9000 万", "90 个", "简体中文"),
])
def test_counts_keep_scale_words_of_other_languages(source, good, bad, language):
    assert not check_number_structure(source, good, language)
    assert check_number_structure(source, bad, language)


def test_acronym_count_and_prompt():
    terms = [dict(source="AI", target="人工智能", locked=True,
                  preferred="人工智能", behavior="translate", status="locked")]
    check = terminology.check_glossary_compliance
    assert not check("Ai Weiwei talks about AI", "艾未未谈人工智能", terms)
    assert check("AI", "电脑", terms)
    assert not terminology.segment_matcher(terms).matching_terms("Ai Weiwei")
    assert context.prompt_item(0, "6. Note").endswith("\n6. Note")


def test_chunks_preserve_sentences():
    rows = [{"segment_index": i} for i in range(9)]
    assert [len(c) for c in repair_stage.repair_chunks(rows, [[i] for i in range(9)])] == [8, 1]
    assert [len(c) for c in repair_stage.repair_chunks(rows, [[i] for i in range(7)] + [[7, 8]])] == [7, 2]


@pytest.mark.parametrize("groups,failed,expected", [
    ([[0], [1]], False, ["new1", "old2"]),
    ([[0, 1]], False, ["old1", "old2"]),
    ([[0], [1]], True, ["old1", "old2"]),
])
def test_local_blind_failure(groups, failed, expected):
    overlay = repair.create_overlay(
        ["old1", "old2"], ["new1", "new2"], [], "deterministic",
        repair_decisions=[dict(segment_index=i, status="accepted") for i in range(2)])
    repair.evaluate_overlay(overlay, [], [dict(segment_id=46, severity="actionable")],
                            blind_failed=failed, groups=groups, offset=45)
    assert repair.promoted_targets(overlay) == expected


@pytest.mark.parametrize("overlap", [False, True])
def test_blind_finding_survives_commit(tmp_path, monkeypatch, overlap):
    def llm(provider, key, model, system, user, **kwargs):
        if "这是盲审" in system:
            return json.dumps({"findings": [dict(
                segment_id=1, category="semantic_accuracy", severity="actionable",
                summary="meaning", explanation="wrong meaning", recommendation="revise",
                detector="Semantic QA", suggested_target="欣然承认。", evidence_refs=[])],
                "evidence_requests": []})
        if "专业翻译人员" in system:
            return json.dumps(["保留 %s。" if "问题清单" in user else "保留。", "欢愉。"])
        return "[]"

    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(core, "call_llm", llm)
    monkeypatch.setattr(core, "reset_tm_dir_cache", lambda: None)
    state = core.new_job_state("audit.docx")
    state["paras"] = ["Keep %s.", "Joyfully assume."]
    result = core.translate_stage(
        state, "audit", [], "p", "k", "m", "简体中文", "",
        enable_review=True, use_tm=False, review_overlap=overlap,
        knowledge_feedback=False, use_translation_cache=False, batch_size=2)
    assert result["pairs"][0]["target"] == "保留 %s。"
    rows = [f for f in core.load_job_state("audit")["findings"] if f.get("detector") == "Blind review"]
    assert [(f["segment_id"], f["suggested_target"]) for f in rows] == [(1, "欣然承认。")]
    assert not result["pairs"][1]["reviewed"]
    from folith.translation_evidence import mark_runtime_review_stale
    state = core.load_job_state("audit")
    mark_runtime_review_stale(state, [1], "edit", dependency_change=True)
    assert next(f for f in state["findings"] if f.get("detector") == "Blind review")["status"] == "stale"


@pytest.mark.parametrize("fail_last", [False, True])
def test_large_batch_is_repaired_in_order(tmp_path, monkeypatch, fail_last):
    requests = []

    def llm(provider, key, model, system, user, **kwargs):
        if "问题清单" in user:
            n = user.count("原文：")
            if fail_last and n == 1:
                raise RuntimeError("second chunk unavailable")
            requests.append(n)
            first = sum(requests[:-1])
            return json.dumps([f"保留 %s 第{i}项。" for i in range(first, first+n)])
        return json.dumps([f"保留第{i}项。" for i in range(9)])

    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(core, "call_llm", llm)
    monkeypatch.setattr(core, "reset_tm_dir_cache", lambda: None)
    state = core.new_job_state("notes.docx")
    state["paras"] = [f"Keep %s in item {i} here." for i in range(9)]
    result = core.translate_stage(
        state, "notes", [], "p", "k", "m", "简体中文", "",
        enable_review=False, use_tm=False, translation_concurrency=1,
        knowledge_feedback=False, use_translation_cache=False, batch_size=9)
    assert requests == ([8] if fail_last else [8, 1])
    expected = [f"保留 %s 第{i}项。" for i in range(9)]
    if fail_last:
        expected[-1] = "保留第8项。"
    assert [p["target"] for p in result["pairs"]] == expected


def test_rejected_candidate_only_stays_in_evidence():
    finding = dict(segment_id=5, target_span="150亿", severity="blocking")
    overlay = dict(source="deterministic", shadow_targets=["150亿法郎"],
                   blind_findings=[finding])
    assert not list(repair.blind_followups([overlay], [dict(target="1.5亿法郎")], 5, []))
    assert overlay["blind_findings"] == [finding]


def test_missing_preferred_does_not_prove_multiple_translations():
    terms = [dict(source="AI", target="人工智能", status="locked", behavior="translate")]
    pairs = [dict(source="AI", target="机器智能")] * 2
    assert not terminology.detect_glossary_conflicts(pairs, terms)
    assert terminology.check_glossary_compliance("AI", "机器智能", terms)


@pytest.mark.parametrize("source,good,bad", [
    ("500 Milliarden US-Dollar", "5000亿美元", "500亿美元"),
    ("5,5 Milliarden Euro", "55亿欧元", "5.5亿欧元"),
    ("78 Millionen Zugvögel", "7800万只候鸟", "78亿只候鸟"),
    ("300 Milliarden US-Dollar bei 110 000 Mitarbeitern", "3000亿美元，员工11万人", "3000亿美元，员工110人"),
    ("5,1 Prozent", "5.1%", "51%"),
    ("1,5 Billionen Euro", "1.5万亿欧元", "15亿欧元"),
    ("rund 2 Billionen Zellen", "约2万亿个细胞", "约20亿个细胞"),
])
def test_german_counts(source, good, bad):
    assert not check_number_structure(source, good, "简体中文")
    assert check_number_structure(source, bad, "简体中文")


def test_german_footnote_and_abbreviations():
    from folith import segmentation, copy_through
    from folith.engine.glossary_checks import is_incomplete_translation
    line = "[4] Jan Beispiel, 30. Okt. 2012, https://example.org/"
    assert segmentation._split_sentences(line, language="Deutsch") == [line]
    assert not is_incomplete_translation(
        "Nimm ein leichtes Werkzeug (z. B. eine kleine Säge kaufen, einen Hammer leihen).",
        "拿一件轻便工具（如买小锯、借锤子）。")
    for token in ("[12] https://example.org/", "AR ∙ CB", "«"):
        assert not copy_through.is_copy_through_pair(dict(source=token, target=token), "简体中文")
    assert copy_through.is_copy_through_pair(dict(source="Please read this.", target="Please read this."), "简体中文")


def test_acronym_expansion_is_optional_only_for_provisional_terms():
    terms = [dict(source="HQI", target="HQI（港口质量指数）", status="provisional", behavior="translate")]
    pairs = [dict(source="HQI", target=t) for t in ("HQI（港口质量指数）", "HQI", "HQI")]
    assert not terminology.detect_glossary_conflicts(pairs, terms)
    terms[0]["status"] = "locked"
    assert terminology.detect_glossary_conflicts(pairs, terms)
