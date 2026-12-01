"""#470 不变量清单里本单（B-132）补测的四条；其余条目与状态见 docs/invariants.md。

只加测试，不改产品代码。编号与 docs/invariants.md 一一对应：

    INV-H4  一条人工改写只改它自己那一段（pairs / paras 的位置契约）
    INV-E4  双语导出按原顺序、逐段带自己的原文与当前译文
    INV-E5  文本类交付资产只取决于状态；重导出只允许时间戳字段不同
    INV-K4  交付产物里没有任何凭据材料

确定性：固定合成任务与固定输入，不依赖墙钟；INV-E5 用一个替换的时钟函数证明确实
只差时间戳，而不是「反正两次跑得快、看起来一样」。
"""
from __future__ import annotations

import json
import re

import pytest

import core
from folith import assets as assets_module
from folith.storage import job_repository as repo
from folith.storage import state_journal as journal

JOB_ID = "invariants-b132"
#: 交付产物里不能出现的凭据样子（合成值，不是任何真实密钥）。
CANARY = "sk-b132-canary-3f9a1c"
#: 只选没有墙钟字段的文本资产：bilingual.jsonl / segment_evidence.jsonl /
#: review_report.md / terms.tbx。DOCX/EPUB/PDF 的字节里带归档时间戳与 PDF ID，
#: 本就不是可复现的（冻结快照保的是存下来的那份字节），见 docs/invariants.md。
TEXT_ASSETS = ("bilingual.jsonl", "segment_evidence.jsonl", "review_report.md", "terms.tbx")
TRUTH_FIELDS = ("source", "target", "initial_target", "reviewed", "review_status",
                "target_provenance", "from_tm")


@pytest.fixture
def job_env(tmp_path):
    old_output = core.OUTPUT_DIR
    core.OUTPUT_DIR = tmp_path
    repo.invalidate_cache()
    journal.reset_dir_cache()
    try:
        yield tmp_path
    finally:
        core.OUTPUT_DIR = old_output
        repo.invalidate_cache()
        journal.reset_dir_cache()


def _seed(targets, *, source_name="invariants.docx"):
    """Write one synthetic job whose pairs carry *targets*, and return it."""
    state = core.new_job_state(source_name)
    state.update(
        p1_done=True, p2_done=True,
        paras=[f"Source sentence {index}." for index in range(len(targets))],
        pairs=[{"source": f"Source sentence {index}.", "target": text,
                "initial_target": f"初译{index}。", "reviewed": True,
                "review_status": "approved", "target_provenance": "reviewed",
                "from_tm": False}
               for index, text in enumerate(targets)],
        delivery_status="draft",
    )
    core.save_source(JOB_ID, b"synthetic source bytes")
    core.save_job_state(JOB_ID, state)
    return state


def _text_only_config():
    config = {key: False for key in core.DELIVERY_CONFIG_DEFAULTS}
    for key in ("deliver_jsonl", "deliver_tmx", "deliver_tbx",
                "deliver_evidence", "deliver_review_report"):
        config[key] = True
    return config


def _text_bundle():
    state = core.load_job_state(JOB_ID)
    state["delivery_config"] = _text_only_config()
    core.save_job_state(JOB_ID, state)
    return core.build_delivery_assets(JOB_ID, core.load_job_state(JOB_ID))


# ------------------------------------------------------------------- INV-H4
def test_an_edit_touches_only_its_own_segment(job_env):
    """人工改写第 1 段之后，其余段落的译文事实与 paras 必须逐字节不变。"""
    before = _seed(["译0。", "译1。", "译2。", "译3。"])
    after = core.save_translation_edit(JOB_ID, 1, "译1（人工修订）。")

    assert len(after["pairs"]) == len(before["pairs"]), "an edit must not add or drop segments"
    edited = after["pairs"][1]
    assert edited["target"] == "译1（人工修订）。"
    assert edited["human_edited"] is True
    assert edited["target_provenance"] == "human_edit"
    assert edited["reviewed"] is False, "an edit re-opens the segment's review"

    for index in (0, 2, 3):
        for field in TRUTH_FIELDS:
            assert after["pairs"][index].get(field) == before["pairs"][index].get(field), (
                f"editing segment 1 changed segment {index}'s {field}")
    assert after["paras"] == before["paras"], "an edit must not re-segment the document"


# ------------------------------------------------------------------- INV-E4
def test_the_bilingual_export_keeps_every_segment_in_order(job_env):
    """导出的每一行都属于同一位置的那一段：顺序、原文、当前译文都不许错位。"""
    state = _seed(["译0。", "", "译2。", "译3。"])
    bundle = _text_bundle()
    rows = [json.loads(line) for line in bundle["bilingual.jsonl"].decode("utf-8").splitlines()
            if line.strip()]

    pairs = state["pairs"]
    assert len(rows) == len(pairs), "one line per segment, including untranslated ones"
    assert [row["source"] for row in rows] == [pair["source"] for pair in pairs]
    assert [row["target"] for row in rows] == [pair["target"] for pair in pairs]
    assert len({row["segment_id"] for row in rows}) == len(rows), "segment ids must be unique"
    # The untranslated segment is exported as an empty target, not dropped or
    # merged into its neighbour: dropping it would renumber everything after it.
    assert rows[1]["target"] == ""
    assert rows[2]["source"] == "Source sentence 2."


# ------------------------------------------------------------------- INV-E5
def test_the_text_assets_depend_only_on_the_state(job_env, monkeypatch):
    """同一状态再导一次，文本产物逐字节相同；只有时间戳字段允许不同。"""
    _seed(["译0。", "译1。"])
    first = _text_bundle()

    # Move the clock the assets module reads for `created_at` / `creationdate`.
    # Everything else must be blind to it -- that is the invariant.
    monkeypatch.setattr(assets_module, "_now_iso", lambda: "2030-01-01T00:00:00+00:00")
    second = _text_bundle()

    for name in TEXT_ASSETS:
        assert first[name] == second[name], f"{name} changed although the state did not"

    first_manifest = json.loads(first["delivery_manifest.json"])
    second_manifest = json.loads(second["delivery_manifest.json"])
    assert first_manifest.pop("created_at") != second_manifest.pop("created_at"), (
        "the clock seam did not reach the manifest; this test would be vacuous")
    assert first_manifest == second_manifest
    strip_creation_date = lambda payload: re.sub(  # noqa: E731 - one-line helper
        rb'creationdate="[^"]*"', b'creationdate=""', payload)
    assert strip_creation_date(first["memory.tmx"]) == strip_creation_date(second["memory.tmx"])


# ------------------------------------------------------------------- INV-K4
def test_delivery_assets_carry_no_credential_material(job_env):
    """交付产物里不允许出现连接凭据：连接配置、URL 里的 userinfo、api_key 字段。"""
    state = _seed(["译0。"])
    state.update(
        translator_config={"api_key": CANARY, "model": "deepseek-chat",
                           "base_url": f"https://user:{CANARY}@example.com/v1"},
        reviewer_config={"api_key": CANARY, "model": "review-model"},
        auxiliary_config={"api_key": CANARY},
    )
    core.save_job_state(JOB_ID, state)
    bundle = _text_bundle()

    assert bundle, "the fixture must produce at least one asset"
    # The scan is over real content, not an empty bundle: the job id is
    # state-derived and does reach the manifest.
    assert JOB_ID.encode() in bundle["delivery_manifest.json"]
    for name, payload in bundle.items():
        assert CANARY.encode() not in payload, f"a credential reached {name}"
        if name.endswith((".json", ".jsonl", ".md")):
            assert "api_key" not in payload.decode("utf-8", "ignore"), (
                f"{name} names a credential field")
            assert "user:" not in payload.decode("utf-8", "ignore"), (
                f"{name} carries connection userinfo")
    manifest = json.loads(bundle["delivery_manifest.json"])
    assert manifest["translator"] and manifest["reviewer"], (
        "the manifest should still name who translated and reviewed")
