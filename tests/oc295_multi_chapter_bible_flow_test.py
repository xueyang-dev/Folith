"""OC-295 / #676: multi-chapter Book Bible aggregation, pre-translation locks
and cross-chapter consistency on a synthetic three-chapter book.

The fake LLM covers profile, section digests, synopsis, auto-term extraction and
translation; no network or paid model is called.  The flow is:

section digests -> Book Bible aggregation -> manual/pre-translation locks and
entity hints -> translation -> whole-book consistency checks.
"""
from __future__ import annotations

import io
import json
import re
from pathlib import Path

import pytest
from docx import Document

import core
from folith.batch_alignment import numbered_prompt  # noqa: E402
from folith import book_bible, consistency_report, context, models, terminology
from folith import document_profile as document_profile_module
from folith.engine import book_bible_ops, glossary_ops
from folith.entity_registry import EntityRegistry

PROVIDER = "DeepSeek"
API_KEY = "test-key-not-a-real-secret"
MODEL = "test-model"
TARGET_LANG = "简体中文"

CHAPTERS = (
    {
        "section_id": "ch1",
        "start": 0,
        "end": 3,
        "topic": "港口",
        "paragraphs": [
            "Chapter 1: The Harbor",
            "Mara Kestrel's notebook described the tidal record and the tide gauge.",
            "Mara Kestrel left the tidal records beside the old tide gauges.",
            "At dawn Kestrel studied the tidal record before the harbor opened.",
        ],
    },
    {
        "section_id": "ch2",
        "start": 4,
        "end": 7,
        "topic": "新证人",
        "paragraphs": [
            "Chapter 2: The New Witness",
            "Elias Voss arrived with a second tidal record and a broken tide gauge.",
            "Elias Voss met Mara Kestrel near the harbor.",
            "Kestrel's letter mentioned Elias Voss and the tidal record.",
        ],
    },
    {
        "section_id": "ch3",
        "start": 8,
        "end": 11,
        "topic": "档案室",
        "paragraphs": [
            "Chapter 3: The Archive",
            "Mara Kestrel's tidal record was complete.",
            "Elias Voss returned; Kestrel met him at the archive.",
            "Mara Kestrel closed the tidal records and the tide gauge for the night.",
        ],
    },
)

NAME_TARGET = "玛拉·凯斯特雷尔"
NEW_NAME_TARGET = "伊莱亚斯·沃斯"
TERM_LOCKED_TARGET = "潮汐记录"
TERM_ACCEPTED_TARGET = "潮汐仪"


def _all_paragraphs() -> list[str]:
    return [text for chapter in CHAPTERS for text in chapter["paragraphs"]]


def _docx_bytes(paragraphs: list[str]) -> bytes:
    document = Document()
    for text in paragraphs:
        document.add_paragraph(text)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def _rows(prompt: str) -> list[str]:
    tail = numbered_prompt(prompt).rsplit("待翻译段落", 1)[-1]
    return [
        match.group(1).strip()
        for match in re.finditer(r"^\s*\d+\.\s+(.+?)\s*$", tail, re.M)
    ]


class _PipelineProvider:
    """Deterministic fake LLM for every prompt in this staged pipeline."""

    def __init__(self) -> None:
        self.calls = {"profile": 0, "digest": 0, "synopsis": 0,
                      "terms": 0, "translate": 0}
        self.translation_prompts: list[tuple[str, str]] = []

    def __call__(self, provider, api_key, model, system_prompt, user_prompt,
                 temperature=0.1, **kwargs):
        system = str(system_prompt or "")
        if "文档画像" in system:
            self.calls["profile"] += 1
            return json.dumps({
                "domain": "文学",
                "subdomain": "小说",
                "genre": "长篇小说",
                "audience": "大众读者",
                "register": "文学书面语",
                "style_constraints": "称呼、术语和译文风格全书一致。",
                "confidence": 0.9,
                "sections": [
                    {
                        "section_id": chapter["section_id"],
                        "start_segment": chapter["start"],
                        "end_segment": chapter["end"],
                        "topic": chapter["topic"],
                        "domain": "文学",
                        "style": "小说",
                    }
                    for chapter in CHAPTERS
                ],
            }, ensure_ascii=False)
        if "文档理解器" in system:
            self.calls["digest"] += 1
            entities = ["Mara Kestrel", "Kestrel"]
            if "Elias Voss" in user_prompt:
                entities.append("Elias Voss")
            return json.dumps({
                "summary": "章节中的人物与潮汐记录。",
                "key_entities": entities,
                "key_terms": ["tidal record", "tide gauge"],
                "open_threads": [],
                "translation_notes": [],
            }, ensure_ascii=False)
        if "全书理解器" in system:
            self.calls["synopsis"] += 1
            return json.dumps({
                "summary": "三个人物围绕潮汐记录与潮汐仪的港口故事。",
                "document_arc": "从港口到档案室。",
                "themes": ["记忆"],
                "entities": ["Mara Kestrel", "Elias Voss"],
                "terms": ["tidal record", "tide gauge"],
                "translation_notes": [],
            }, ensure_ascii=False)
        if "术语编辑" in system:
            self.calls["terms"] += 1
            return json.dumps([
                {"Source": "tidal record", "Target": "潮汐档案"},
                {"Source": "tide gauge", "Target": TERM_ACCEPTED_TARGET},
                {"Source": "Mara Kestrel", "Target": "玛拉·K"},
            ], ensure_ascii=False)
        if "知识抽取器" in system:
            return "[]"
        if "专业翻译人员" in system:
            self.calls["translate"] += 1
            self.translation_prompts.append((system, user_prompt))
            return json.dumps(self._translate(user_prompt), ensure_ascii=False)
        if "审校专家" in system:
            return json.dumps({"findings": [], "evidence_requests": []},
                              ensure_ascii=False)
        return "[]"

    def _translate(self, prompt: str) -> list[str]:
        sources = _rows(prompt)
        return [self._sentence(source, prompt) for source in sources]

    @staticmethod
    def _sentence(source: str, prompt: str) -> str:
        heading = re.match(r"^Chapter\s+(\d+):", source)
        if heading:
            return f"第{heading.group(1)}章"
        parts: list[str] = []
        if re.search(r"(?i)\b(?:Mara|Kestrel)\b", source):
            parts.append(NAME_TARGET if NAME_TARGET in prompt else "马拉")
        if re.search(r"(?i)\b(?:Elias|Voss)\b", source):
            parts.append(NEW_NAME_TARGET if NEW_NAME_TARGET in prompt else "埃利亚斯")
        tidal_count = len(re.findall(r"(?i)\btidal\s+records?\b", source))
        if tidal_count:
            target = TERM_LOCKED_TARGET if TERM_LOCKED_TARGET in prompt else "潮汐档案"
            parts.extend([target] * tidal_count)
        gauge_count = len(re.findall(r"(?i)\btide\s+gauges?\b", source))
        if gauge_count:
            target = TERM_ACCEPTED_TARGET if TERM_ACCEPTED_TARGET in prompt else "潮汐规"
            parts.extend([target] * gauge_count)
        return "译文：" + "、".join(parts) + "。" if parts else "译文：本段内容。"


def _locked_term(source: str, target: str, *, entry_id: str) -> dict:
    entry = models.normalize_glossary_entry({
        "id": entry_id,
        "source": source,
        "target": target,
        "preferred": target,
        "proposed_target": target,
        "behavior": "translate",
        "status": "locked",
        "scope": "document",
        "evidence": [{
            "evidence_type": "user",
            "note": "人工锁定项",
            "quote": "",
            "url": "",
        }],
    })
    assert entry is not None
    return entry


@pytest.fixture
def pipeline_env(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    from folith.storage import job_repository as repository
    from folith.storage import state_journal

    repository.invalidate_cache()
    state_journal.reset_dir_cache()
    terminology.reset_compiled_glossary_cache()
    terminology.reset_segment_matcher_cache()
    terminology.reset_term_pattern_cache()
    try:
        yield tmp_path
    finally:
        repository.invalidate_cache()
        state_journal.reset_dir_cache()
        terminology.reset_compiled_glossary_cache()
        terminology.reset_segment_matcher_cache()
        terminology.reset_term_pattern_cache()


def test_multi_chapter_section_digests_populate_bible_lock_hints_and_consistent_translation(
        pipeline_env, monkeypatch):
    job_id = "oc295-three-chapters"
    provider = _PipelineProvider()
    monkeypatch.setattr(core, "call_llm", provider)
    paragraphs = _all_paragraphs()
    extracted, warnings, report = core.extract_document_paragraphs_with_report(
        "three_chapters.docx", _docx_bytes(paragraphs))
    assert warnings == [] and report["status"] != "failed"
    assert extracted == paragraphs

    # 1) 章节摘要：真实画像 + 语义单元摘要阶段，只走假 LLM。
    profile, profile_warnings = document_profile_module.profile_document(
        extracted, PROVIDER, API_KEY, MODEL, TARGET_LANG, call_llm=provider)
    assert profile is not None and not profile_warnings
    assert [section["section_id"] for section in profile["sections"]] == [
        "ch1", "ch2", "ch3"]
    job_root = core.job_dir(job_id)
    job_root.mkdir(parents=True, exist_ok=True)
    units, digests, synopsis, understanding_warnings = \
        context.build_document_understanding(
            extracted, profile, PROVIDER, API_KEY, MODEL, TARGET_LANG,
            call_llm=provider, checkpoint_dir=job_root)
    assert not understanding_warnings and len(units) == len(digests) == 3
    assert all(digest["status"] == "model" for digest in digests)
    assert "Elias Voss" not in digests[0]["key_entities"]
    assert "Elias Voss" in digests[1]["key_entities"]
    assert "Elias Voss" in digests[2]["key_entities"]
    for digest in digests:
        assert {"tidal record", "tide gauge"} <= set(digest["key_terms"])
    assert provider.calls["digest"] == 3

    # 2) 聚合原始候选：同一人物全名/短名/所有格归一，第二章新名字和跨章术语
    #    都由章节摘要/全文专名扫描进入候选，不退化为互不相干的 Kestrel's。
    direct = terminology.build_document_term_candidates(extracted, digests)
    by_source = {candidate["source"]: candidate for candidate in direct}
    mara = by_source["Mara Kestrel"]
    assert {"Mara", "Kestrel"} <= set(mara["source_aliases"])
    assert "Kestrel's" not in by_source
    assert "Mara's" not in by_source
    assert 1 in mara["occurrences"] and 2 in mara["occurrences"]
    assert 6 in mara["occurrences"] and 9 in mara["occurrences"]
    assert 7 in mara["occurrences"]
    assert {"Elias", "Voss"} <= set(by_source["Elias Voss"]["source_aliases"])
    assert by_source["Elias Voss"]["occurrences"]
    assert "section_term" in by_source["tide gauge"]["origins"]
    assert by_source["tide gauge"]["digest_support"] >= 3
    assert "section_term" in by_source["tidal record"]["origins"]
    assert by_source["tidal record"]["digest_support"] >= 3

    state = core.new_job_state("three_chapters.docx")
    state.update({
        "paras": extracted,
        "pairs": [],
        "p1_done": True,
        "p2_done": False,
        "target_lang": TARGET_LANG,
        "profile_done": True,
        "document_profile": profile,
        "semantic_units": units,
        "section_digests": digests,
        "document_synopsis": synopsis,
        "understanding_done": True,
        "glossary": [
            _locked_term("tidal record", TERM_LOCKED_TARGET,
                         entry_id="term-tidal-locked"),
        ],
        "entity_registry": [],
    })
    core.save_job_state(job_id, state)

    # 3) 设定集聚合：人工锁定的 tidal record 保留为已确认权威，不落入候选；
    #    Book Bible 候选含 Mara Kestrel（全名/短名/所有格同人）、Elias Voss、
    #    tide gauge；不含被所有格拆出来的 Kestrel's/Mara's。
    discovery = book_bible.build_book_bible(core.load_job_state(job_id))
    confirmed = {item["source"]: item for item in discovery["confirmed"]}
    candidates = {item["source"]: item for item in discovery["candidates"]}
    assert confirmed["tidal record"]["preferred_target"] == TERM_LOCKED_TARGET
    assert confirmed["tidal record"]["confirmed"] is True
    assert "tidal record" not in candidates
    assert "Mara Kestrel" in candidates
    assert {"Mara", "Kestrel"} <= set(candidates["Mara Kestrel"]["source_aliases"])
    assert not any("Kestrel's" in name or "Mara's" in name for name in candidates)
    assert "Elias Voss" in candidates
    assert {"Elias", "Voss"} <= set(candidates["Elias Voss"]["source_aliases"])
    assert "tide gauge" in candidates
    assert "section_term" in candidates["tide gauge"]["origins"]
    assert candidates["tide gauge"]["digest_support"] >= 3

    # 4) 翻译前锁定：人工锁定实体 Mara Kestrel（保留候选里合并出的全名/短名
    #    变体），再显式接受第二章新名字 Elias Voss 与跨章术语 tide gauge。
    manual_state = core.load_job_state(job_id)
    registry = EntityRegistry(manual_state.get("entity_registry") or [])
    record = registry.lock(
        "Mara Kestrel", NAME_TARGET, entity_type="person", note="总编人工锁定")
    record["aliases"] = sorted(set(record.get("aliases") or []) | {
        "Mara", "Kestrel"})
    manual_state["entity_registry"] = registry.to_list()
    core.save_job_state(job_id, manual_state)

    accepted_state, accepted, message = book_bible_ops.accept_candidates(
        job_id,
        [
            {
                "id": candidates["Elias Voss"]["id"],
                "source": "Elias Voss",
                "target": NEW_NAME_TARGET,
                "kind": "entity",
                "entity_type": "person",
                "aliases": candidates["Elias Voss"]["source_aliases"],
            },
            {
                "id": candidates["tide gauge"]["id"],
                "source": "tide gauge",
                "target": TERM_ACCEPTED_TARGET,
                "kind": "term",
                "aliases": [],
            },
        ],
    )
    assert accepted is True and "已接受 2 条" in message
    locked_state = core.load_job_state(job_id)
    glossary_locked = {
        entry["source"]: entry for entry in locked_state["glossary"]
        if entry["status"] == "locked"
    }
    assert glossary_locked["tidal record"]["preferred"] == TERM_LOCKED_TARGET
    assert glossary_locked["tide gauge"]["preferred"] == TERM_ACCEPTED_TARGET
    # 人工锁定项未被接受/聚合改写。
    locked_entities = {
        record["source_form"]: record
        for record in locked_state["entity_registry"]
        if record["status"] == "locked"
    }
    assert locked_entities["Mara Kestrel"]["preferred_target"] == NAME_TARGET
    assert set(locked_entities["Mara Kestrel"]["aliases"]) >= {"Kestrel", "Mara"}
    assert locked_entities["Elias Voss"]["preferred_target"] == NEW_NAME_TARGET
    assert set(locked_entities["Elias Voss"]["aliases"]) >= {"Elias", "Voss"}

    # 模型抽取仍尝试用冲突译名覆盖 tidal record / Mara Kestrel；保留源集合保护
    # 人工锁定项，且准备术语表不得把冲突的 Mara 候选冻结/注入。
    auto_entries, auto_warnings = terminology.extract_auto_terms_v2(
        extracted, TARGET_LANG, PROVIDER, API_KEY, MODEL,
        section_digests=digests,
        reserved_sources=["tidal record", "tide gauge"],
        call_llm=provider,
    )
    assert not auto_warnings
    assert not any(entry["source"] == "tidal record" for entry in auto_entries)
    assert not any(entry["source"] == "tide gauge" for entry in auto_entries)
    assert any(entry["source"] == "Mara Kestrel"
               and entry["target"] == "玛拉·K" for entry in auto_entries)
    locked_state["auto_term_entries"] = auto_entries
    locked_state["auto_terms"] = {
        entry["source"]: entry["target"] for entry in auto_entries
        if str(entry.get("target") or "").strip()
    }
    core.save_job_state(job_id, locked_state)
    working_draft = core.load_job_state(job_id)
    working = glossary_ops.prepare_working_glossary(
        job_id, working_draft, [], strict_terminology_governance=False)
    working_by_source = {entry["source"]: entry for entry in working}
    assert working_by_source["tidal record"]["preferred"] == TERM_LOCKED_TARGET
    assert working_by_source["tide gauge"]["preferred"] == TERM_ACCEPTED_TARGET
    assert all(
        entry.get("preferred") != "玛拉·K" and entry.get("target") != "玛拉·K"
        for entry in working)
    assert all(
        entry["source"] != "Mara Kestrel" for entry in working
    ), "人工锁定实体已裁决的名字不应再被自动术语候选注入/覆盖"
    working_draft["glossary"] = working
    core.save_job_state(job_id, working_draft)

    # 5) 翻译阶段（batch_size=1 逐段核对提示词实体/术语注入），全部假 LLM。
    translation_state = core.load_job_state(job_id)
    core.translate_stage(
        translation_state, job_id, working, PROVIDER, API_KEY, MODEL,
        TARGET_LANG, "", enable_review=False, use_tm=False,
        document_profile=profile, batch_size=1, knowledge_feedback=False,
        translation_concurrency=1, use_translation_cache=False,
        use_knowledge_cache=False,
    )
    final_state = core.load_job_state(job_id)
    pairs = final_state["pairs"]
    assert len(pairs) == len(extracted)
    assert provider.calls["translate"] == len(extracted)

    # 提示词必须包含对应实体/锁定术语；所有格/短名所在段也要命中同一实体。
    prompts_by_source = {
        _rows(user)[0]: user for _system, user in provider.translation_prompts
        if _rows(user)
    }
    assert len(prompts_by_source) == len(extracted)
    for index, source in enumerate(extracted):
        prompt = prompts_by_source[source]
        if re.search(r"(?i)\b(?:Mara|Kestrel)\b", source):
            assert NAME_TARGET in prompt, source
            assert "Mara Kestrel -> " + NAME_TARGET in prompt, source
        if re.search(r"(?i)\b(?:Elias|Voss)\b", source):
            assert NEW_NAME_TARGET in prompt, source
            assert "Elias Voss -> " + NEW_NAME_TARGET in prompt, source
        else:
            assert "Elias Voss -> " not in prompt, source
        if "tidal record" in source.lower() or "tidal records" in source.lower():
            assert TERM_LOCKED_TARGET in prompt, source
            assert "潮汐档案" not in prompt, source
        if "tide gauge" in source.lower() or "tide gauges" in source.lower():
            assert TERM_ACCEPTED_TARGET in prompt, source
        if index in (1, 2, 7, 9, 11):
            assert "Kestrel's" in source or "Mara Kestrel" in source

    # 6) 全书译名/术语一致（含所有格、短名、第二章新名字与跨章术语）。
    for index, (pair, source) in enumerate(zip(pairs, extracted)):
        target = pair["target"]
        heading = re.match(r"^Chapter\s+(\d+):", source)
        if heading:
            assert target == f"第{heading.group(1)}章"
            continue
        if re.search(r"(?i)\b(?:Mara|Kestrel)\b", source):
            assert target.count(NAME_TARGET) == 1, (index, target)
        if re.search(r"(?i)\b(?:Elias|Voss)\b", source):
            assert target.count(NEW_NAME_TARGET) == 1, (index, target)
        else:
            assert NEW_NAME_TARGET not in target
        tidal_count = len(re.findall(r"(?i)\btidal\s+records?\b", source))
        gauge_count = len(re.findall(r"(?i)\btide\s+gauges?\b", source))
        assert target.count(TERM_LOCKED_TARGET) == tidal_count, (index, target)
        assert target.count(TERM_ACCEPTED_TARGET) == gauge_count, (index, target)
        entries_findings = terminology.check_glossary_compliance(
            source, target, working, segment_id=index,
            section_profile=next(sec for sec in profile["sections"]
                                 if sec["start_segment"] <= index <= sec["end_segment"]))
        assert entries_findings == [], (index, entries_findings)

    sections = profile["sections"]
    assert terminology.detect_glossary_conflicts(
        pairs, working, sections=sections) == []
    summary = terminology.terminology_consistency_summary(
        pairs, working, sections=sections)
    assert summary["inconsistent_segments"] == 0
    report = consistency_report.build_report(final_state, job_id=job_id)
    assert report["conflicts"] == []
    assert report["summary"]["total_conflicts"] == 0
    entity_registry = EntityRegistry(final_state.get("entity_registry") or [])
    assert entity_registry.consistency_findings(
        pairs, final_state.get("concept_decisions")) == []
    # 三章内所有出现都使用同一实体/术语译名，且人工锁定项保持原样。
    locked_glossary = {entry["source"]: entry for entry in final_state["glossary"]
                       if entry["status"] == "locked"}
    assert locked_glossary["tidal record"]["preferred"] == TERM_LOCKED_TARGET
    assert locked_glossary["tide gauge"]["preferred"] == TERM_ACCEPTED_TARGET
    final_entities = {record["source_form"]: record
                      for record in final_state["entity_registry"]
                      if record["status"] == "locked"}
    assert final_entities["Mara Kestrel"]["preferred_target"] == NAME_TARGET
    assert final_entities["Elias Voss"]["preferred_target"] == NEW_NAME_TARGET
    assert all("玛拉·K" not in entry.get("preferred", "") for entry in final_state["glossary"])
