"""#672 item 3: targeted retranslation must see the same context as the batch run.

Before this fix ``retranslate_segments`` called ``core.translate_batch`` with
``context_packet=None``: two neighbour sentences, the *entire* glossary (no
``section:`` / ``segment:`` scoping) and no document profile, synopsis, section
digest, previous accepted translation or entity hint.  The user's
``instruction`` was recorded as candidate metadata only and never reached the
model.  These tests drive the real entry point with a recording stub and assert
what the request actually contained.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import core  # noqa: E402
from folith import models, translation_cache  # noqa: E402

PARAS = [
    "The Meridian Institute opened the archive in 1998.",
    # 本段同时出现三个术语：global、本节（section-1）与另一节（section-2）；
    # 只有前两个允许进这次请求（#672：整份术语表不按 scope 过滤）。
    "The Meridian Institute catalogue covers the northern coast survey and the "
    "second wing, including [1].",
    "The second wing was added after the flood of 2003.",
    "Researchers still travel there every spring.",
    "The reading room closes at four.",
]


def _glossary():
    def entry(source, target, scope):
        return models.normalize_glossary_entry({
            "source": source, "target": target, "status": "locked",
            "scope": scope,
        })

    return [
        entry("Meridian Institute", "梅里迪安研究所", "global"),
        entry("northern coast", "北岸地区", "section:section-1"),
        # 同一份术语表里、属于另一节的术语：重译本段时不能注入。
        entry("second wing", "二号翼楼", "section:section-2"),
    ]


def _job_state(*, glossary):
    state = core.new_job_state("retranslation-context.docx")
    state.update({
        "p1_done": True,
        "p2_done": True,
        "paras": list(PARAS),
        "pairs": [
            {"source": PARAS[index],
             "target": f"已有译文 {index}。" if index < 2 else "",
             "reviewed": False, "review_status": "not_reviewed",
             "target_provenance": "generated", "from_tm": False}
            for index in range(len(PARAS))
        ],
        "glossary": list(glossary),
        "document_profile": {
            "domain": "历史档案",
            "sections": [{"section_id": "section-1", "topic": "北岸档案",
                          "start_segment": 0, "end_segment": 2}],
        },
        "document_synopsis": {"summary": "一本关于北岸档案与洪水后扩建的书。"},
        "section_digests": [{
            "unit_id": "unit-1", "start_segment": 0, "end_segment": 2,
            "summary": "本节介绍档案馆的建立与目录。",
            "translation_notes": ["年份与编号保持原样。"],
        }],
        "entity_registry": [{
            "source_form": "Meridian Institute",
            "preferred_target": "梅里迪安研究所",
            "entity_type": "机构", "status": "locked",
            "provenance": "human_locked",
        }],
    })
    return state


def _capture_retranslation(monkeypatch, tmp_path, *, job_id, index,
                           instruction="", glossary=None, state=None):
    """Save the job under the patched output dir, run the real entry point,
    and return the single request it sent."""
    import json

    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    if state is not None:
        core.save_job_state(job_id, state)
    requests = []

    def llm(provider, api_key, model, system, user, temperature=0.1, **extra):
        requests.append({"system": system, "user": user,
                         "temperature": temperature, **extra})
        # 把原文的保留项带进译文：否则确定性检查会触发一轮修复，请求就有两条。
        kept = " ".join(core.extract_preserved_tokens(PARAS[index]).keys())
        return json.dumps([f"候选译文（段 {index}）。{kept}".strip()],
                          ensure_ascii=False)

    monkeypatch.setattr(core, "call_llm", llm)
    core.retranslate_segments(
        job_id, [index], "DeepSeek", "k", "model", "简体中文",
        style_rules="", glossary=glossary, instruction=instruction)
    assert requests, "重译没有发出任何请求"
    return requests[0]


def test_retranslation_sends_the_document_context_not_just_neighbours(
        tmp_path, monkeypatch):
    """#672: profile, synopsis, section digest, previous target and entity hint."""
    job_id = "retranslation-context"
    glossary = _glossary()
    request = _capture_retranslation(
        monkeypatch, tmp_path, job_id=job_id, index=1, glossary=glossary,
        state=_job_state(glossary=glossary))
    prompt = request["user"]

    # 文档级与本节级上下文（批量管线一直有，重译此前丢失）。
    assert "一本关于北岸档案与洪水后扩建的书。" in prompt
    assert "本节介绍档案馆的建立与目录。" in prompt
    assert "年份与编号保持原样。" in prompt
    assert "北岸档案" in prompt
    # 前一段的已接受译文作为连续性上下文。
    assert "已有译文 0。" in prompt
    # 专名连续性提示。
    assert "梅里迪安研究所" in prompt
    # 后文原文邻居。
    assert "The second wing was added after the flood of 2003." in prompt


def test_retranslation_injects_only_the_glossary_entries_in_scope(
        tmp_path, monkeypatch):
    """Scoped terms from *another* section must not leak into this request."""
    job_id = "retranslation-scope"
    glossary = _glossary()
    request = _capture_retranslation(
        monkeypatch, tmp_path, job_id=job_id, index=1, glossary=glossary,
        state=_job_state(glossary=glossary))
    prompt = request["user"]

    assert "梅里迪安研究所" in prompt          # global
    assert "北岸地区" in prompt                # section:section-1（本段所在节）
    assert "二号翼楼" not in prompt, "另一节的术语不该进这次请求"
    # 选择逻辑与批量路径一致，但**不带**审计用的 entry ID：定点重译的提示词
    # 原本就没有 ID，界面/模型都不该多出 `（ID: t-…）`（E-8：main 全量红）。
    assert "（ID: " not in prompt, "重译提示词不该带 entry ID"


def test_retranslation_instruction_reaches_the_model_and_the_cache_key(
        tmp_path, monkeypatch):
    """#672: a non-empty instruction is prompted, and changes the fingerprint."""
    job_id = "retranslation-instruction"
    glossary = _glossary()
    state = _job_state(glossary=glossary)

    plain = _capture_retranslation(monkeypatch, tmp_path, job_id=job_id,
                                   index=1, glossary=glossary, state=state)
    instructed = _capture_retranslation(
        monkeypatch, tmp_path, job_id=job_id, index=1, glossary=glossary,
        instruction="保持书面语，不要意译。")

    assert "保持书面语，不要意译。" in instructed["user"]
    assert "保持书面语，不要意译。" not in plain["user"]

    def fingerprint(request):
        return translation_cache.prompt_fingerprint(
            provider="DeepSeek", model="model",
            system_prompt=request["system"], user_prompt=request["user"],
            temperature=request["temperature"],
            response_format=request.get("response_format"))

    assert fingerprint(plain) != fingerprint(instructed), \
        "instruction 改了请求就必须换指纹，否则会命中旧候选的缓存"


def test_retranslation_without_context_artifacts_still_renders(
        tmp_path, monkeypatch):
    """A task that never ran the understanding phase keeps working."""
    job_id = "retranslation-bare"
    state = core.new_job_state("bare.docx")
    state.update({"p1_done": True, "p2_done": True,
                  "paras": list(PARAS),
                  "pairs": [{"source": source, "target": f"旧译文 {index}。",
                             "target_provenance": "generated", "from_tm": False}
                            for index, source in enumerate(PARAS)]})
    request = _capture_retranslation(monkeypatch, tmp_path, job_id=job_id,
                                     index=1, glossary=[], state=state)
    assert "旧译文 0。" in request["user"]
    assert PARAS[1] in request["user"]


def test_instruction_survives_a_context_that_fills_the_budget():
    """CX-63 711-B1：富上下文超过预算时，用户要求不能被队尾截断丢掉。

    旧实现把 instruction 追加在 sections 末尾：画像 + 概要 + 摘要 + 术语 +
    文体把 7,200 字预算填满后，截断循环在到达它之前 `break`，要求 100% 静默
    丢失；而且渲染结果与「没有要求」逐字节相同，缓存指纹会撞键、复用旧候选。
    """
    from folith import context as _context

    def packet(instruction, budget=7200):
        return _context.compile_context_packet(
            document_profile={"domain": "历史档案", "genre": "学术专著",
                              "audience": "研究者", "register": "正式",
                              "style_constraints": "保持书面语" * 60},
            document_synopsis={"summary": "全文概要" * 600},
            section_digest={"summary": "本节摘要" * 320,
                            "translation_notes": ["术语按术语表"]},
            glossary_text="【术语】\n" + "- 术语条目 -> 译名\n" * 900,
            previous_source=["前文原文甲" * 20], previous_target=[],
            next_source=["后文原文丙" * 20], current_batch=["本批段一"],
            style_rules="正式克制" * 200,
            entity_hints=[{"source_form": "Meridian Institute",
                           "preferred_target": "梅里迪安研究所"}],
            context_budget_chars=budget, instruction=instruction)

    instruction = "请用更正式的学术书面语，不要意译。"
    for budget in (7200, 2400, 1200):
        plain, plain_stats = _context.render_context_packet_with_stats(packet("", budget))
        told, told_stats = _context.render_context_packet_with_stats(
            packet(instruction, budget))
        assert told_stats["context_truncated"] is True, budget
        assert instruction in told, f"instruction dropped at budget {budget}"
        assert told != plain, f"instruction did not change the prompt at {budget}"
        assert told_stats["context_prefix_chars"] <= budget, budget


def test_opposite_instructions_survive_a_full_budget(tmp_path, monkeypatch):
    """CX-97 阻断 2：预算吃紧时，两条只差结尾的要求不能变成同一个请求。

    旧实现把 instruction 的预留量当成「可用正文块的下限」再去附省略号与分隔符，
    前缀因此超预算，最后 `prefix_text[:budget]` 把追加在队尾的用户要求切掉——
    两次点重译发出的请求逐字节相同，动作都没送出，缓存指纹也撞在一起。
    """
    job_id = "retranslation-opposite"
    glossary = _glossary()

    def rich_state():
        """长到足以触发截断的富上下文：满额概要 + 本节摘要 + 大术语表。

        重译用的预算取自 `effective_max_chars * 3`（下限 5,200、上限 12,000）；
        这里把静态段堆到明显超过 7,200，逼出「必须裁掉一些段」的分支——CX-97
        的复现正是这个分支上把追加在队尾的指令裁掉的。
        """
        state = _job_state(glossary=glossary)
        state["document_synopsis"] = {"summary": "全文概要" * 700}
        state["section_digests"] = [{
            "unit_id": "unit-1", "start_segment": 0, "end_segment": 2,
            "summary": "本节摘要" * 500,
            "translation_notes": ["年份与编号保持原样。"],
        }]
        state["document_profile"] = {
            "domain": "历史档案",
            "style_constraints": "保持书面语" * 80,
            "sections": [{"section_id": "section-1", "topic": "北岸档案",
                          "start_segment": 0, "end_segment": 2}],
        }
        # 术语表与前后文也要够大，否则 7,200 根本用不完、走不到截断分支。
        filler = [models.normalize_glossary_entry({
            "source": f"Filler term {index}", "target": f"占位译名 {index}",
            "status": "locked"})
            for index in range(60)]
        state["glossary"] = list(glossary) + filler
        state["paras"] = [text * 20 for text in PARAS]
        state["pairs"] = [
            {**pair, "source": pair["source"] * 20,
             "target": (pair["target"] * 10) if pair["target"] else ""}
            for pair in state["pairs"]
        ]
        return state

    # 460 字符左右：CX-97 的复现用的就是 461 字符的指令。
    tail = "请按下面的要求处理本段的附注与括注：" + "细节说明" * 110
    first = _capture_retranslation(
        monkeypatch, tmp_path, job_id=job_id, index=1, glossary=glossary,
        state=rich_state(), instruction=tail + "删去附注。")
    # 第二次必须用落盘后的状态：`snapshot_revision` 已经变了，拿旧对象再存会被
    # 状态守卫拒绝（"任务状态已更新"）。
    second = _capture_retranslation(
        monkeypatch, tmp_path, job_id=job_id, index=1, glossary=glossary,
        state=core.load_job_state(job_id), instruction=tail + "保留附注。")

    assert "删去附注。" in first["user"], "用户要求被截断"
    assert "保留附注。" in second["user"], "用户要求被截断"
    assert first["user"] != second["user"], "两条相反的指令变成了同一个请求"
    def fingerprint(request):
        return translation_cache.prompt_fingerprint(
            provider="DeepSeek", model="model",
            system_prompt=request["system"], user_prompt=request["user"],
            temperature=request["temperature"])

    assert fingerprint(first) != fingerprint(second), \
        "缓存指纹撞键，第二条会复用第一条的结果"
