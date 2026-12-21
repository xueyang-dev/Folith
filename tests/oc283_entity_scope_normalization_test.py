"""OC-283 / #676: EntityRegistry hint scope filtering and name normalization."""
from __future__ import annotations

import json

import core
from folith import delivery
from folith.entity_registry import EntityRegistry


def _forms(registry: EntityRegistry, texts, **kwargs) -> set[str]:
    return {hint["source_form"] for hint in registry.hints_for(texts, **kwargs)}


def test_find_normalizes_possessive_and_edge_punctuation():
    registry = EntityRegistry()
    registry.observe("Smith", "史密斯", segment_id=0, entity_type="person")
    registry.observe("O'Brien", "奥布莱恩", segment_id=1, entity_type="person")
    for query in (
        "Smith's", "Smith’s", "Smith,", "Smith.", "Smith's,", "Smith’s.",
        "「Smith」", '"Smith"', "(Smith)", " Smith ",
    ):
        record = registry._find(query)
        assert record is not None and record["source_form"] == "Smith", query
    assert registry._find("O'Brien")["source_form"] == "O'Brien"
    assert registry._find("O'Brien's")["source_form"] == "O'Brien"
    assert registry._find("  ...  ") is None

    # Stored punctuation is normalized on the record side as well.
    legacy = EntityRegistry([{
        "source_form": "Smith,", "preferred_target": "史密斯",
        "entity_type": "person", "status": "observed",
    }])
    assert legacy._find("Smith")["source_form"] == "Smith,"

    # Aliases use the same normalization.
    aliased = EntityRegistry([{
        "source_form": "Black", "preferred_target": "布莱克",
        "aliases": ["Blackwood"], "entity_type": "person",
        "status": "observed",
    }])
    assert aliased._find("Blackwood's")["source_form"] == "Black"

    # Exact-case / usage disambiguation still works when punctuation is added.
    titles = EntityRegistry()
    titles.observe("Poetry", "《诗歌》", segment_id=0, entity_type="book")
    titles.observe("Poetry", "诗歌", segment_id=1, entity_type="named_concept")
    assert titles._find("Poetry,", usage="work_title")["preferred_target"] == "《诗歌》"
    assert titles._find("poetry's", usage="plain")["preferred_target"] == "诗歌"

    # Human locks/accepts resolve through the normalized lookup and update the
    # canonical record instead of creating a punctuation-only duplicate.
    locked = EntityRegistry()
    locked.observe("Smith", "史密斯", segment_id=0, entity_type="person")
    locked.lock("Smith's", "史密斯", entity_type="person")
    assert len(locked.records) == 1
    assert locked.records[0]["status"] == "locked"
    locked.accept("Smith,", "史密斯", entity_type="person")
    assert len(locked.records) == 1


def test_hints_for_filters_section_and_segment_scope_and_keeps_unscoped_compat():
    registry = EntityRegistry()
    registry.observe("Smith", "史密斯", segment_id=0, scope="section:s1")
    registry.observe("Jones", "琼斯", segment_id=1, scope="section:s2")
    registry.observe("Aster", "阿斯特", segment_id=3, scope="segment:3")
    registry.observe("Doc", "文档", segment_id=4, scope="document")
    registry.observe("Global", "全局", segment_id=5, scope="global")
    registry.observe("Region", "地区", segment_id=6, scope="region:x")
    texts = ["Smith Jones Aster Doc Global Region"]
    everything = {"Smith", "Jones", "Aster", "Doc", "Global", "Region"}

    # No range information: historical behavior returns every matching record.
    assert _forms(registry, texts) == everything

    assert _forms(registry, texts, section_id="s1") == {
        "Smith", "Doc", "Global"}
    assert _forms(registry, texts, section_id="s2") == {
        "Jones", "Doc", "Global"}
    assert _forms(registry, texts, segment_id=3) == {
        "Aster", "Doc", "Global"}
    assert _forms(registry, texts, section_id="s1", segment_id=3) == {
        "Smith", "Aster", "Doc", "Global"}

    # Convenience aliases and explicit scope strings.
    assert _forms(registry, texts, section="s2") == {
        "Jones", "Doc", "Global"}
    assert _forms(registry, texts, segment=3) == {
        "Aster", "Doc", "Global"}
    assert _forms(registry, texts, scope="section:s1") == {
        "Smith", "Doc", "Global"}
    assert _forms(registry, texts, scope="segment:3") == {
        "Aster", "Doc", "Global"}
    assert _forms(registry, texts, section_profile={"section_id": "s1"}) == {
        "Smith", "Doc", "Global"}

    profile = {"sections": [
        {"section_id": "s1", "start_segment": 0, "end_segment": 4, "topic": "一"},
        {"section_id": "s2", "start_segment": 5, "end_segment": 9, "topic": "二"},
    ]}
    assert _forms(registry, texts, document_profile=profile, segment_id=1) == {
        "Smith", "Doc", "Global"}
    assert _forms(registry, texts, document_profile=profile, segment_id=6) == {
        "Jones", "Doc", "Global"}


def test_hints_for_batch_segment_ids_scope_each_text_independently():
    registry = EntityRegistry()
    registry.observe("Smith", "史密斯", segment_id=0, scope="section:s1")
    registry.observe("Aster", "阿斯特", segment_id=5, scope="segment:5")
    profile = {"sections": [
        {"section_id": "s1", "start_segment": 0, "end_segment": 5, "topic": "一"},
        {"section_id": "s2", "start_segment": 6, "end_segment": 10, "topic": "二"},
    ]}
    # Text 0 is in section s2 (Smith must not match); text 1 is segment 5.
    assert _forms(
        registry, ["Smith appears.", "Aster appears."],
        document_profile=profile, segment_ids=[6, 5]) == {"Aster"}
    assert _forms(
        registry, ["Smith appears.", "Aster appears."],
        document_profile=profile, segment_ids=[1, 5]) == {"Smith", "Aster"}


def test_retranslation_context_packet_passes_scope_to_hints():
    registry = EntityRegistry()
    registry.observe("Smith", "史密斯", segment_id=0, scope="section:s1")
    registry.observe("Jones", "琼斯", segment_id=1, scope="section:s2")
    state = {
        "paras": ["Smith speaks.", "Jones speaks."],
        "pairs": [
            {"source": "Smith speaks.", "target": "史密斯说话。"},
            {"source": "Jones speaks.", "target": "琼斯说话。"},
        ],
        "document_profile": {"sections": [
            {"section_id": "s1", "start_segment": 0, "end_segment": 0, "topic": "一"},
            {"section_id": "s2", "start_segment": 1, "end_segment": 1, "topic": "二"},
        ]},
        "section_digests": [],
        "knowledge_candidates": [],
    }
    request = delivery._retranslation_request(state, 0, "简体中文")
    section_profile, _glossary, packet = delivery._retranslation_context_packet(
        state, request, [], "", "", registry)
    assert section_profile["section_id"] == "s1"
    assert [hint["source_form"] for hint in packet.get("entity_hints") or []] == [
        "Smith"]
    request = delivery._retranslation_request(state, 1, "简体中文")
    _section, _glossary, packet = delivery._retranslation_context_packet(
        state, request, [], "", "", registry)
    assert [hint["source_form"] for hint in packet.get("entity_hints") or []] == [
        "Jones"]


def test_translate_stage_filters_scoped_entity_hints_in_prompts(tmp_path, monkeypatch):
    old_output = core.OUTPUT_DIR
    core.OUTPUT_DIR = tmp_path
    prompts = []
    try:
        def llm(provider, api_key, model, system, user, temperature=0.1, **_kwargs):
            prompts.append((system, user))
            if "专业翻译人员" in system:
                count = user.split("【待翻译段落（按序号返回等长数组）】", 1)[-1]
                return json.dumps(["译文。" for _ in range(
                    max(1, count.count("\n") - 1))], ensure_ascii=False)
            return "[]"

        monkeypatch.setattr(core, "call_llm", llm)
        registry = EntityRegistry()
        registry.observe("Smith", "史密斯", segment_id=0, scope="section:s1")
        registry.observe("Jones", "琼斯", segment_id=1, scope="section:s2")
        state = core.new_job_state("scope.docx")
        state.update(
            p1_done=True,
            paras=["Smith speaks.", "Jones speaks."],
            document_profile={"sections": [
                {"section_id": "s1", "start_segment": 0, "end_segment": 0,
                 "topic": "一"},
                {"section_id": "s2", "start_segment": 1, "end_segment": 1,
                 "topic": "二"},
            ]},
            entity_registry=registry.to_list(),
        )
        core.translate_stage(
            state, "scope-job", [], "DeepSeek", "key", "model", "简体中文", "",
            enable_review=False, use_tm=False, batch_size=1,
            knowledge_feedback=False, use_translation_cache=False,
            use_knowledge_cache=False)
        translation_prompts = [user for system, user in prompts
                               if "专业翻译人员" in system]
        assert len(translation_prompts) == 2
        assert "史密斯" in translation_prompts[0]
        assert "琼斯" not in translation_prompts[0]
        assert "琼斯" in translation_prompts[1]
        assert "史密斯" not in translation_prompts[1]
    finally:
        core.OUTPUT_DIR = old_output
