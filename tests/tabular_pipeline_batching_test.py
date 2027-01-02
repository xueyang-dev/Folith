"""Tests for tabular translation batching, prefill, TM scoping, hints, and misalignment check (#1098)."""
from __future__ import annotations

import io
import json
import re

import openpyxl

import core
from folith import delivery, translation_evidence, translation_target
from folith.engine import delivery_state
from folith.tabular import batching as tab_batch
from folith.tabular import pipeline as tab_pipe


def _save_wb(wb) -> bytes:
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _parse_batch_sources(user_prompt: str) -> list[str]:
    from folith.batch_alignment import numbered_prompt

    user_prompt = numbered_prompt(user_prompt)
    marker = "【待翻译段落（按序号返回等长数组）】\n"
    idx = user_prompt.rfind(marker)
    assert idx != -1, f"Missing batch marker in prompt:\n{user_prompt[:400]}"
    block = user_prompt[idx + len(marker) :]
    items: list[str] = []
    for line in block.splitlines():
        m = re.match(r"^\d+\.\s+(.*)$", line)
        if m:
            items.append(m.group(1))
    return items


def _prepare_tabular_job(tmp_path, job_id: str, filename: str, raw: bytes, *, mapping=None, retranslate_existing: bool = False):
    paras, _, report = core.extract_document_paragraphs_with_report(filename, raw, tabular_mapping=mapping)
    state = core.new_job_state(filename)
    state["target_lang"] = "简体中文"
    state["extraction_report"] = report
    tab_pipe.apply_extraction_to_state(state, report)
    state["tabular"]["retranslate_existing"] = bool(retranslate_existing)
    segments, _ = core._apply_source_segmentation(state, paras)
    state["paras"] = segments
    state["p1_done"] = True
    core.save_source(job_id, raw)
    core.save_job_state(job_id, state)
    return state


def test_100_rows_mixed_existing_locked_resume_and_tm_exclusion(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)

    # 100 rows: 30 existing translations, 10 locked (digits/vars only), 60 translatable
    lines = ["ID,Source,Target,Comment,Context,Max Length\n"]
    for i in range(100):
        if i < 30:
            lines.append(f"id_{i},Existing source {i},已有译文{i},Note {i},Menu,40\n")
        elif i < 40:
            lines.append(f"id_{i},{10000 + i},,Digits only,Meta,10\n")
        else:
            lines.append(f"id_{i},Translatable item {i},,Row comment {i},HUD,30\n")
    csv_raw = "".join(lines).encode("utf-8")

    # Run 1: full uninterrupted run
    state_full = _prepare_tabular_job(tmp_path, "tab-100-full", "hundred.csv", csv_raw)
    sent_sources_full: list[str] = []
    review_calls_full: list[str] = []

    def fake_llm_full(provider, api_key, model, sys_prompt, user_prompt, **kwargs):
        if "【待翻译段落（按序号返回等长数组）】" not in user_prompt:
            review_calls_full.append(user_prompt)
            return json.dumps({"findings": [], "decision": "pass"}, ensure_ascii=False)
        sources = _parse_batch_sources(user_prompt)
        sent_sources_full.extend(sources)
        return json.dumps([f"中译第{s.split()[-1]}项" for s in sources], ensure_ascii=False)

    monkeypatch.setattr(core, "call_llm", fake_llm_full)
    core.translate_stage(
        state_full,
        "tab-100-full",
        [],
        "fake",
        "k",
        "m",
        "简体中文",
        "",
        False,
        use_tm=True,
        knowledge_feedback=False,
        translation_concurrency=1,
        batch_size=25,
    )

    # Model received EXACTLY the 60 translatable rows (30 existing + 10 locked skipped!)
    assert len(sent_sources_full) == 60
    assert all(s.startswith("Translatable item ") for s in sent_sources_full)
    assert len(state_full["pairs"]) == 100

    # Verify external_id on EVERY pair + provenance/review flags
    for idx, pair in enumerate(state_full["pairs"]):
        assert pair["external_segment"]["external_id"] == f"r{idx + 1}"
        if idx < 30:
            assert pair["target"] == f"已有译文{idx}"
            assert pair["target_provenance"] == "imported_existing"
            assert pair["reviewed"] is False
            assert pair["review_status"] == "not_reviewed"
        elif idx < 40:
            assert pair["target"] == ""
            assert pair["readonly"] is True
            assert pair["readonly_reason"] == "non_translatable_only"
        else:
            assert pair["target"] == f"中译第{idx}项"

    # Existing translations must NOT appear in TM and must NOT count as reviewed
    tm_project = core.tm_project_id(state_full)
    tm_data = core.load_tm(tm_project)
    for idx in range(30):
        hit, match = core.tm_lookup(tm_data, f"Existing source {idx}", target_lang="简体中文")
        assert hit is None and match == "miss"
    assert state_full["review_stats"]["reviewed_segments"] == 0

    # Locked empty rows must NOT count as missing translation or block delivery, and are counted separately
    state_full["p2_done"] = True
    val_rep = delivery_state.validate_delivery_translation_state(state_full)
    assert val_rep["locked_empty_count"] == 10
    assert val_rep["blocking"] is False
    assert delivery.unresolved_blocking(state_full) == []
    readiness = translation_evidence.translation_review_readiness(state_full)
    assert readiness["ready"] is True

    # Run 2: interrupt mid-way (after 2 batches) and resume -> identical result!
    state_res = _prepare_tabular_job(tmp_path, "tab-100-resume", "hundred.csv", csv_raw)
    call_counter = {"n": 0}
    sent_sources_res: list[str] = []

    def fake_llm_interrupt(provider, api_key, model, sys_prompt, user_prompt, **kwargs):
        call_counter["n"] += 1
        if call_counter["n"] == 2:
            raise RuntimeError("任务已请求取消")
        sources = _parse_batch_sources(user_prompt)
        sent_sources_res.extend(sources)
        return json.dumps([f"中译第{s.split()[-1]}项" for s in sources], ensure_ascii=False)

    monkeypatch.setattr(core, "call_llm", fake_llm_interrupt)
    try:
        core.translate_stage(
            state_res,
            "tab-100-resume",
            [],
            "fake",
            "k",
            "m",
            "简体中文",
            "",
            False,
            use_tm=False,
            use_translation_cache=False,
            knowledge_feedback=False,
            translation_concurrency=1,
            batch_size=25,
        )
    except RuntimeError as exc:
        assert "取消" in str(exc)

    # Partial progress persisted, NOT pre-filled to 100
    reloaded = core.load_job_state("tab-100-resume")
    assert 0 < len(reloaded["pairs"]) < 100

    # Resume with working fake LLM
    def fake_llm_resume(provider, api_key, model, sys_prompt, user_prompt, **kwargs):
        sources = _parse_batch_sources(user_prompt)
        sent_sources_res.extend(sources)
        return json.dumps([f"中译第{s.split()[-1]}项" for s in sources], ensure_ascii=False)

    monkeypatch.setattr(core, "call_llm", fake_llm_resume)
    core.translate_stage(
        reloaded,
        "tab-100-resume",
        [],
        "fake",
        "k",
        "m",
        "简体中文",
        "",
        False,
        use_tm=False,
        use_translation_cache=False,
        knowledge_feedback=False,
        translation_concurrency=1,
        batch_size=25,
    )

    assert len(reloaded["pairs"]) == 100
    assert [(p["source"], p["target"], p.get("readonly"), p.get("target_provenance"), p["external_segment"])
            for p in reloaded["pairs"]] == [
        (p["source"], p["target"], p.get("readonly"), p.get("target_provenance"), p["external_segment"])
        for p in state_full["pairs"]
    ]


def test_all_locked_file_makes_zero_model_calls_and_retranslate_existing_flag(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)

    # 1. All-locked file -> 0 LLM calls (even with enable_review=True)
    locked_csv = b"ID,Source,Target\nk1,12345,\nk2,{only_var},\nk3,https://example.com,\n"
    state_locked = _prepare_tabular_job(tmp_path, "tab-all-locked", "locked.csv", locked_csv)

    calls = []

    def fail_if_called(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("LLM must NOT be called for an all-locked tabular file")

    monkeypatch.setattr(core, "call_llm", fail_if_called)
    core.translate_stage(
        state_locked,
        "tab-all-locked",
        [],
        "fake",
        "k",
        "m",
        "简体中文",
        "",
        True,
        use_tm=True,
        knowledge_feedback=True,
        translation_concurrency=1,
    )
    assert calls == []
    assert len(state_locked["pairs"]) == 3
    assert all(p["readonly"] is True and p["target"] == "" for p in state_locked["pairs"])
    t_rep = translation_target.validate_translation_pairs(state_locked["pairs"])
    assert t_rep["ok"] is True and t_rep["locked_empty_count"] == 3

    # 2. retranslate_existing=True sends existing translations to model
    exist_csv = "ID,Source,Target\nk1,Hello world,旧译\n".encode("utf-8")
    state_re = _prepare_tabular_job(
        tmp_path, "tab-retranslate", "exist.csv", exist_csv, retranslate_existing=True
    )
    sent = []

    def fake_re(provider, api_key, model, sys_prompt, user_prompt, **kwargs):
        srcs = _parse_batch_sources(user_prompt)
        sent.extend(srcs)
        return json.dumps(["新译文" for _ in srcs], ensure_ascii=False)

    monkeypatch.setattr(core, "call_llm", fake_re)
    core.translate_stage(
        state_re,
        "tab-retranslate",
        [],
        "fake",
        "k",
        "m",
        "简体中文",
        "",
        False,
        use_tm=False,
        use_translation_cache=False,
        knowledge_feedback=False,
        translation_concurrency=1,
    )
    assert sent == ["Hello world"]
    assert state_re["pairs"][0]["target"] == "新译文"


def test_sheet_boundary_batching_prompt_hints_clipping_and_tm_unit_context(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)

    # Multi-sheet XLSX: SheetA (2 rows) + SheetB (2 rows) -> NEVER mixed in one batch
    wb = openpyxl.Workbook()
    ws1 = wb.active
    ws1.title = "SheetA"
    ws1.append(["ID", "Source", "Target", "Comment", "Context", "Max Length"])
    ws1.append(["a1", "Save", "", "A" * 260, "Menu" + "X" * 260, "12"])
    ws1.append(["a2", "No hints here", "", "", "", ""])

    ws2 = wb.create_sheet("SheetB")
    ws2.append(["ID", "Source", "Target", "Comment", "Context", "Max Length"])
    ws2.append(["b1", "Save", "", "Battle heal note", "Combat", "20"])
    ws2.append(["b2", "Quit game", "", "", "", ""])
    xlsx_raw = _save_wb(wb)

    state = _prepare_tabular_job(tmp_path, "tab-sheets", "sheets.xlsx", xlsx_raw)

    # Pre-seed TM with ("Save" under Menu/A*260) -> SheetA!B2 matches exact, SheetB!B2 gets context_conflict!
    tm_project = core.tm_project_id(state)
    tm_store = {}
    core.tm_put(
        tm_store,
        "Save",
        "保存菜单",
        "简体中文",
        **core.tm_context_fields("Menu" + "X" * 260, "A" * 260),
    )
    core.save_tm(tm_store, tm_project)

    prompts_seen: list[str] = []
    batches_seen: list[list[str]] = []

    def fake_llm(provider, api_key, model, sys_prompt, user_prompt, **kwargs):
        if "【待翻译段落（按序号返回等长数组）】" not in user_prompt:
            return json.dumps([], ensure_ascii=False)
        prompts_seen.append(user_prompt)
        srcs = _parse_batch_sources(user_prompt)
        batches_seen.append(srcs)
        mapping = {"No hints here": "此处无提示", "Save": "战斗救援", "Quit game": "退出游戏"}
        return json.dumps([mapping.get(s, "中文译文") for s in srcs], ensure_ascii=False)

    monkeypatch.setattr(core, "call_llm", fake_llm)
    core.translate_stage(
        state,
        "tab-sheets",
        [],
        "fake",
        "k",
        "m",
        "简体中文",
        "",
        False,
        use_tm=True,
        knowledge_feedback=False,
        translation_concurrency=1,
        batch_size=30,
    )

    # Batch 1 came from SheetA only (a1 hit exact TM, so only a2 went to LLM -> NO hints section!)
    # Batch 2 came from SheetB only (b1 got TM context_conflict because Combat != Menu, plus b2)
    assert batches_seen == [["No hints here"], ["Save", "Quit game"]]
    assert state["pairs"][0]["target"] == "保存菜单"
    assert state["pairs"][0]["from_tm"] is True
    assert state["pairs"][2]["target"] == "战斗救援"
    assert state["tm_conflict_count"] == 1

    # Batch 1 had no hints -> hints section omitted!
    assert "【单元格注释、上下文与长度限制】" not in prompts_seen[0]
    # Batch 2 had hints on item [1] only (not [2])
    assert "【单元格注释、上下文与长度限制】" in prompts_seen[1]
    assert "[1] 上下文=Combat | 注释=Battle heal note | 上限=20字" in prompts_seen[1]
    assert "[2]" not in prompts_seen[1].split("【单元格注释、上下文与长度限制】", 1)[1].split("【", 1)[0]

    # Verify 200-char clipping directly via runtime helper
    rt = tab_batch.prepare_runtime(state, "tab-sheets", core.load_source)
    pkt: dict = {}
    rt.attach_prompt_hints(pkt, [(0, "Save")], 0)
    line = pkt["tabular_hints"][0]["line"]
    assert ("A" * 200) in line and ("A" * 201) not in line
    assert ("Menu" + "X" * 196) in line and ("Menu" + "X" * 197) not in line


def test_batch_misalignment_unique_match_retries_at_most_once_and_blocks(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)

    # Pure detection unit test: unique match flagged; ambiguous/no-token NOT flagged
    assert len(tab_batch.detect_batch_misalignment(
        ["Hello {user}", "Score {points}"],
        ["得分 {points}", "你好 {user}"],
        "csv",
    )) == 2
    assert tab_batch.detect_batch_misalignment(
        ["Hello {a}", "World {a}", "Third {b}"],
        ["你好 {a}", "世界 {a}", "第三 {a}"],  # matches TWO sources -> not unique -> not misalignment
        "csv",
    ) == []
    assert tab_batch.detect_batch_misalignment(
        ["Hello {user}", "Score {points}"],
        ["你好", "得分 {points}"],  # dropped token, no token matching other -> not misalignment
        "csv",
    ) == []

    # End-to-end: model keeps returning swapped variables -> retried AT MOST ONCE (2 calls total),
    # and blocking finding recorded in state["findings"]
    csv_raw = b"ID,Source,Target\nk1,Hello {user},\nk2,Score {points},\n"
    state = _prepare_tabular_job(tmp_path, "tab-misalign", "m.csv", csv_raw)
    llm_calls = {"translate": 0, "repair": 0}

    def always_swapped(provider, api_key, model, sys_prompt, user_prompt, **kwargs):
        if "【待翻译段落（按序号返回等长数组）】" in user_prompt:
            llm_calls["translate"] += 1
        else:
            llm_calls["repair"] += 1
        return json.dumps(["得分 {points}", "你好 {user}"], ensure_ascii=False)

    monkeypatch.setattr(core, "call_llm", always_swapped)
    core.translate_stage(
        state,
        "tab-misalign",
        [],
        "fake",
        "k",
        "m",
        "简体中文",
        "",
        False,
        use_tm=False,
        use_translation_cache=False,
        knowledge_feedback=False,
        translation_concurrency=1,
    )
    # Exactly 1 initial translation + 1 misalignment retry = 2 calls (never infinite retry!)
    assert llm_calls["translate"] == 2
    align_findings = [
        f for f in state["findings"]
        if f.get("reason") == "tabular_batch_misaligned" and f.get("severity") == "blocking"
    ]
    assert len(align_findings) == 2
    assert state["has_blocking"] is True


def test_existing_translation_not_sent_to_model_review_or_tm_when_review_enabled(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    csv_raw = (
        "ID,Source,Target\n"
        "k1,Existing entry,已有旧译\n"
        "k2,Fresh entry,\n"
        "k3,99999,\n"
    ).encode("utf-8")
    state = _prepare_tabular_job(tmp_path, "tab-review-skip", "rev.csv", csv_raw)

    review_prompts: list[str] = []

    def fake_llm(provider, api_key, model, sys_prompt, user_prompt, **kwargs):
        if "【待翻译段落（按序号返回等长数组）】" in user_prompt:
            srcs = _parse_batch_sources(user_prompt)
            assert srcs == ["Fresh entry"]
            return json.dumps(["全新译文"], ensure_ascii=False)
        review_prompts.append(user_prompt)
        return json.dumps({"findings": [], "decision": "pass"}, ensure_ascii=False)

    monkeypatch.setattr(core, "call_llm", fake_llm)
    core.translate_stage(
        state,
        "tab-review-skip",
        [],
        "fake",
        "k",
        "m",
        "简体中文",
        "",
        True,
        use_tm=True,
        knowledge_feedback=False,
        review_mode="always",
        translation_concurrency=1,
    )

    # Review LLM saw ONLY Fresh entry, never Existing entry or locked 99999
    assert len(review_prompts) >= 1
    assert all("Existing entry" not in p and "已有旧译" not in p and "99999" not in p for p in review_prompts)

    # Existing entry stays unreviewed, imported_existing, NOT in TM, NOT counted in reviewed_segments
    p0, p1, p2 = state["pairs"]
    assert p0["target_provenance"] == "imported_existing"
    assert p0["reviewed"] is False and p0["review_status"] == "not_reviewed"
    assert p1["target"] == "全新译文" and p1["reviewed"] is True
    assert p2["readonly"] is True and p2["target"] == ""
    assert state["review_stats"]["reviewed_segments"] == 1

    tm_data = core.load_tm(core.tm_project_id(state))
    assert core.tm_lookup(tm_data, "Existing entry", target_lang="简体中文")[0] is None
    assert core.tm_lookup(tm_data, "Fresh entry", target_lang="简体中文")[0] is not None

    state["p2_done"] = True
    assert translation_evidence.translation_review_readiness(state)["ready"] is True
