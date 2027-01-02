"""Tests for over-length tabular translation compression candidates (#1098).

Covers:
- Dry-run planning (counts, estimated calls, skip reasons, 0 model calls)
- 100 over-length items -> exact 7 calls (15/batch, 0 auto-retries)
- Prompt preservation instructions (negation, numbers, variables, proper nouns)
- Usage cap hit on 3rd batch persists batches 1-2 candidates then re-raises UsageCapReachedError
- Cancellation before 3rd batch persists batches 1-2 candidates then re-raises WorkflowStopped
- Protection: locked, readonly, human-edited, human-accepted, existing pending candidate (never staled),
  and untouched imported_existing (skipped by default, included when explicitly selected via --segments)
- Deterministic gates: still-over-length, broken placeholder, dropped number, modified locked term, unchanged
- Working targets never modified; adopting candidates resolves length checks cleanly
- CLI `folith propose JOB --compress-overlong --dry-run --json` end-to-end contract
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import core  # noqa: E402
from folith import (  # noqa: E402
    book_bible_guard,
    translation_candidates as _candidates,
    usage_caps,
    workflow_errors,
)
from folith.application import cli_propose, operations as _operations  # noqa: E402
from folith.engine import candidates as engine_candidates  # noqa: E402
from folith.tabular import compress as tab_compress, export as tab_export, pipeline as tab_pipe  # noqa: E402


def _make_csv_job(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    job_id: str,
    rows: List[Tuple[str, str, str, str]],
    *,
    pair_overrides: Dict[int, Dict[str, Any]] | None = None,
    glossary: List[Dict[str, Any]] | None = None,
) -> Tuple[Path, bytes]:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("FOLITH_OUTPUT_DIR", str(data_dir))
    monkeypatch.setenv("FOLITH_DESKTOP_DATA_DIR", str(data_dir))
    monkeypatch.setattr(core, "OUTPUT_DIR", data_dir)

    lines = ["id,source,target,max_length"]
    for row_id, src, existing_tgt, max_len in rows:
        lines.append(f"{row_id},{src},{existing_tgt},{max_len}")
    csv_bytes = ("\n".join(lines) + "\n").encode("utf-8")
    mapping = {"has_header": True, "columns": {0: "id", 1: "source", 2: "target", 3: "max_length"}}

    paras, _, facts = tab_pipe.extract_tabular_source("ui.csv", csv_bytes, mapping=mapping)
    tab = tab_pipe.build_tabular_state(facts)
    state = core.new_job_state("ui.csv")
    state["paras"] = list(paras)
    state["source_paragraphs"] = list(paras)
    state["tabular"] = tab
    state["p1_done"] = True
    state["p2_done"] = True
    state["target_lang"] = "简体中文"
    if glossary:
        state["glossary"] = list(glossary)

    recomputed = tab_pipe.recompute_units(state, csv_bytes)
    pairs: List[Dict[str, Any]] = []
    for idx, unit in enumerate(recomputed["units"]):
        pair: Dict[str, Any] = {
            "source": unit.source,
            "target": unit.target if unit.target else f"这是一段明显超过长度上限的初始译文内容 {idx} {{0}}" if "{0}" in unit.source else f"这是一段明显超过长度上限的初始译文内容 {idx}",
            "initial_target": unit.target,
            "reviewed": False,
            "review_status": "not_reviewed",
            "external_segment": {"external_id": unit.unit_id},
        }
        if unit.locked:
            pair["target"] = ""
            pair["readonly"] = True
            pair["readonly_reason"] = unit.lock_reason
            pair["target_provenance"] = "tabular_locked"
        elif unit.target.strip():
            pair["target_provenance"] = "imported_existing"
            pair["human_edited"] = False
        if pair_overrides and idx in pair_overrides:
            pair.update(pair_overrides[idx])
        pairs.append(pair)
    state["pairs"] = pairs
    core.assign_missing_segment_uids(state, job_id=job_id)
    core.save_source(job_id, csv_bytes)
    core.save_job_state(job_id, state)
    return data_dir, csv_bytes


def test_100_overlong_items_uses_7_calls_preserves_targets_and_adoption_passes_length_qa(tmp_path, monkeypatch):
    rows = [(f"k{i}", "Save item {0} file", "", "8") for i in range(100)]
    _data_dir, csv_bytes = _make_csv_job(tmp_path, monkeypatch, "job-100", rows)
    orig_state = core.load_job_state("job-100")
    orig_targets = [p["target"] for p in orig_state["pairs"]]

    calls: List[Tuple[str, str]] = []

    def fake_llm(provider, api_key, model, sys_prompt, user_prompt, **kwargs):
        calls.append((sys_prompt, user_prompt))
        req = json.loads(user_prompt)
        out_items = []
        for item in req["items"]:
            out_items.append({"id": item["id"], "target": "保存 {0}"})
        return json.dumps({"items": out_items}, ensure_ascii=False)

    res = tab_compress.compress_overlong_segments(
        "job-100",
        provider="stub",
        api_key="k",
        model="m",
        call_llm_fn=fake_llm,
    )
    assert len(calls) == 7
    assert res["llm_calls"] == 7
    assert res["over_length_total"] == 100
    assert res["eligible_count"] == 100
    assert res["created_count"] == 100
    assert res["still_over_length_count"] == 0

    # Prompt must explicitly forbid dropping negation, numbers, variables, proper nouns
    sys_prompt0 = calls[0][0]
    assert "否定" in sys_prompt0
    assert "数字" in sys_prompt0
    assert "变量" in sys_prompt0
    assert "专有名词" in sys_prompt0
    assert "宁可返回原译文" in sys_prompt0

    # Working targets MUST NOT have changed at all
    after_state = core.load_job_state("job-100")
    assert [p["target"] for p in after_state["pairs"]] == orig_targets
    pending = _candidates.pending_records(after_state)
    assert len(pending) == 100
    assert all(r["origin"] == _candidates.ORIGIN_LENGTH_COMPRESS for r in pending)

    # Adopting all 100 candidates makes deterministic tabular length QA pass with 0 findings
    cids = [r["candidate_id"] for r in pending]
    adopt_res = engine_candidates.adopt_translation_candidates("job-100", cids)
    assert len(adopt_res["committed"]) == 100
    assert adopt_res["skipped"] == []
    adopted_state = core.load_job_state("job-100")
    qa = tab_export.check_tabular_pairs(adopted_state, csv_bytes)
    assert [f for f in qa if f.get("reason") == "tabular_exceeds_max_length"] == []


def test_usage_cap_on_third_batch_persists_first_two_batches_and_reraises(tmp_path, monkeypatch):
    rows = [(f"k{i}", "Press button {0} now", "", "8") for i in range(50)]
    _data_dir, _csv = _make_csv_job(tmp_path, monkeypatch, "job-cap", rows)
    orig_targets = [p["target"] for p in core.load_job_state("job-cap")["pairs"]]

    usage_caps.set_caps("job-cap", max_calls=2, max_tokens=None)
    calls = 0

    def fake_llm(provider, api_key, model, sys_prompt, user_prompt, **kwargs):
        nonlocal calls
        calls += 1
        req = json.loads(user_prompt)
        return json.dumps(
            {"items": [{"id": it["id"], "target": "按下 {0}"} for it in req["items"]]},
            ensure_ascii=False,
        )

    with pytest.raises(usage_caps.UsageCapReachedError):
        tab_compress.compress_overlong_segments(
            "job-cap",
            provider="stub",
            api_key="k",
            model="m",
            call_llm_fn=fake_llm,
        )

    # Exactly 2 batches ran before batch 3 hit max_calls=2 -> 30 candidates persisted, targets untouched
    assert calls == 2
    state = core.load_job_state("job-cap")
    assert [p["target"] for p in state["pairs"]] == orig_targets
    pending = _candidates.pending_records(state)
    assert len(pending) == 30


def test_cancellation_before_third_batch_persists_first_two_batches_and_reraises(tmp_path, monkeypatch):
    rows = [(f"k{i}", "Click item {0} now", "", "8") for i in range(50)]
    _data_dir, _csv = _make_csv_job(tmp_path, monkeypatch, "job-cancel", rows)
    orig_targets = [p["target"] for p in core.load_job_state("job-cancel")["pairs"]]

    calls = 0

    def fake_llm(provider, api_key, model, sys_prompt, user_prompt, **kwargs):
        nonlocal calls
        calls += 1
        req = json.loads(user_prompt)
        return json.dumps(
            {"items": [{"id": it["id"], "target": "点击 {0}"} for it in req["items"]]},
            ensure_ascii=False,
        )

    monkeypatch.setattr(core, "_runtime_cancel_requested", lambda jid: jid == "job-cancel" and calls >= 2)

    with pytest.raises(workflow_errors.WorkflowStopped):
        tab_compress.compress_overlong_segments(
            "job-cancel",
            provider="stub",
            api_key="k",
            model="m",
            call_llm_fn=fake_llm,
        )

    assert calls == 2
    state = core.load_job_state("job-cancel")
    assert [p["target"] for p in state["pairs"]] == orig_targets
    assert len(_candidates.pending_records(state)) == 30


def test_protection_skips_locked_readonly_human_pending_and_default_imported_existing(tmp_path, monkeypatch):
    rows = [
        ("k0", "Normal overlong text", "", "6"),
        ("k1", "Locked pair text", "", "6"),
        ("k2", "Readonly pair text", "", "6"),
        ("k3", "Human edited text", "", "6"),
        ("k4", "Human accepted text", "", "6"),
        ("k5", "Has pending candidate", "", "6"),
        ("k6", "Imported existing text", "这是一段源文件自带的很长的已有译文", "6"),
    ]
    overrides = {
        1: {"locked": True},
        2: {"readonly": True},
        3: {"human_edited": True},
        4: {"human_accepted": True},
    }
    data_dir, _csv = _make_csv_job(tmp_path, monkeypatch, "job-prot", rows, pair_overrides=overrides)

    # Add an existing pending candidate on segment 5
    state = core.load_job_state("job-prot")
    p5 = state["pairs"][5]
    _operations.submit_candidates(
        "job-prot",
        [{
            "segment_index": 5,
            "segment_uid": p5[_candidates.SEGMENT_UID_FIELD],
            "source": p5["source"],
            "baseline": _candidates.pair_signature(p5),
            "candidate_target": "已有审校候选",
            "origin": _candidates.ORIGIN_TARGETED,
        }],
        actor="user",
        source=_operations.SOURCE_GUI,
        operation="stage_candidates",
        origin=_candidates.ORIGIN_TARGETED,
    )

    # 1. Dry-run without --segments: only segment 0 is eligible, 0 model calls
    dry = cli_propose.propose_compress_overlong("job-prot", data_dir, dry_run=True)
    assert dry["mode"] == "compress_overlong"
    assert dry["dry_run"] is True
    assert dry["over_length_total"] == 7
    assert dry["eligible_count"] == 1
    assert dry["estimated_calls"] == 1
    assert dry["llm_calls"] == 0
    assert dry["skipped_by_reason"] == {
        "existing_pending_candidate": 1,
        "human_protected": 2,
        "imported_existing": 1,
        "locked": 1,
        "readonly": 1,
    }

    # 2. Run without --segments: existing pending candidate on seg 5 stays PENDING (never stale)
    seen_ids: List[str] = []

    def fake_llm(provider, api_key, model, sys_prompt, user_prompt, **kwargs):
        req = json.loads(user_prompt)
        seen_ids.extend(it["id"] for it in req["items"])
        return json.dumps({"items": [{"id": it["id"], "target": "简短译文"} for it in req["items"]]}, ensure_ascii=False)

    res = cli_propose.propose_compress_overlong("job-prot", data_dir, call_llm_fn=fake_llm)
    assert seen_ids == ["r1"]
    assert res["created_count"] == 1
    fresh = core.load_job_state("job-prot")
    p5_recs = _candidates.records_for_uid(fresh, fresh["pairs"][5][_candidates.SEGMENT_UID_FIELD])
    assert len(p5_recs) == 1
    assert p5_recs[0]["status"] == _candidates.STATUS_PENDING
    assert p5_recs[0]["candidate_target"] == "已有审校候选"

    # Also verify guard protects existing pending candidate even at storage layer
    assert book_bible_guard.preserve_pending_candidate(
        {"status": "pending", "candidate_target": "已有"},
        {"origin": _candidates.ORIGIN_LENGTH_COMPRESS},
    ) is True

    # 3. Explicitly selecting segment 6 (--segments 6) DOES compress untouched imported_existing
    seen_ids.clear()
    res_sel = cli_propose.propose_compress_overlong("job-prot", data_dir, selected="6", call_llm_fn=fake_llm)
    assert seen_ids == ["r7"]
    assert res_sel["created_count"] == 1


def test_deterministic_gates_discard_overlong_broken_var_dropped_number_and_changed_locked_term(tmp_path, monkeypatch):
    glossary = [{"source": "Folith", "target": "墨线", "status": "locked", "behavior": "translate"}]
    rows = [
        ("k0", "Still too long item", "", "4"),
        ("k1", "Broken var {0} item", "", "8"),
        ("k2", "Buy 42 apples today", "", "8"),
        ("k3", "Open Folith editor", "", "8"),
        ("k4", "Good Folith 42 {0}", "", "10"),
    ]
    overrides = {
        2: {"target": "今天一定要立即购买 42 个新鲜苹果"},
        3: {"target": "现在请打开墨线桌面端编辑器窗口"},
        4: {"target": "请立即打开好用的墨线 42 版本 {0}"},
    }
    _data_dir, _csv = _make_csv_job(
        tmp_path, monkeypatch, "job-gates", rows, pair_overrides=overrides, glossary=glossary
    )

    replies = {
        "r1": "压缩后还是明显太长",      # still over 4 chars -> still_over_length
        "r2": "坏变量",                 # missing {0} -> broken_placeholders
        "r3": "买苹果",                 # dropped number 42 -> deterministic_qa_regression
        "r4": "打开工具",               # changed locked term 墨线 -> deterministic_qa_regression
        "r5": "墨线 42 {0}",            # valid: <=10, keeps term, number, var
    }
    call_count = 0

    def fake_llm(provider, api_key, model, sys_prompt, user_prompt, **kwargs):
        nonlocal call_count
        call_count += 1
        req = json.loads(user_prompt)
        return json.dumps(
            {"items": [{"id": it["id"], "target": replies[it["id"]]} for it in req["items"]]},
            ensure_ascii=False,
        )

    res = tab_compress.compress_overlong_segments(
        "job-gates",
        provider="stub",
        api_key="k",
        model="m",
        call_llm_fn=fake_llm,
    )
    # 0 auto retries -> exactly 1 call
    assert call_count == 1
    assert res["created_count"] == 1
    assert res["still_over_length_count"] == 1
    assert res["still_over_length_unit_ids"] == ["r1"]
    assert res["rejected_by_reason"] == {
        "broken_placeholders": 1,
        "deterministic_qa_regression": 2,
        "still_over_length": 1,
    }

    # Only the 1 valid candidate (r5) was written to translation_candidates
    state = core.load_job_state("job-gates")
    pending = _candidates.pending_records(state)
    assert len(pending) == 1
    assert pending[0]["candidate_target"] == "墨线 42 {0}"


def test_cli_propose_compress_overlong_dry_run_end_to_end(tmp_path, monkeypatch):
    rows = [("k0", "Save {0}", "", "4"), ("k1", "Quit", "", "4")]
    data_dir, _csv = _make_csv_job(tmp_path, monkeypatch, "job-cli", rows)

    env = dict(os.environ)
    env["FOLITH_OUTPUT_DIR"] = str(data_dir)
    env["FOLITH_DESKTOP_DATA_DIR"] = str(data_dir)
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "folith.cli",
            "propose",
            "job-cli",
            "--compress-overlong",
            "--dry-run",
            "--json",
            "--data-dir",
            str(data_dir),
        ],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    payload = json.loads(proc.stdout)
    assert payload["command"] == "propose"
    assert payload["mode"] == "compress_overlong"
    assert payload["dry_run"] is True
    assert payload["over_length_total"] == 2
    assert payload["eligible_count"] == 2
    assert payload["estimated_calls"] == 1
    assert payload["llm_calls"] == 0


@pytest.mark.parametrize("exc_factory", [
    lambda: KeyboardInterrupt("ctrl-c"),
    lambda: SystemExit(130),
])
def test_keyboard_interrupt_and_system_exit_persist_completed_batches_without_masking(
    tmp_path, monkeypatch, exc_factory
):
    rows = [(f"k{i}", "Press button {0} now", "", "8") for i in range(50)]
    job_id = f"job-int-{type(exc_factory()).__name__.lower()}"
    _data_dir, _csv = _make_csv_job(tmp_path, monkeypatch, job_id, rows)
    orig_targets = [p["target"] for p in core.load_job_state(job_id)["pairs"]]
    calls = 0

    def fake_llm(provider, api_key, model, sys_prompt, user_prompt, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 3:
            raise exc_factory()
        req = json.loads(user_prompt)
        return json.dumps(
            {"items": [{"id": it["id"], "target": "按下 {0}"} for it in req["items"]]},
            ensure_ascii=False,
        )

    expected_type = type(exc_factory())
    with pytest.raises(expected_type):
        tab_compress.compress_overlong_segments(
            job_id,
            provider="stub",
            api_key="k",
            model="m",
            call_llm_fn=fake_llm,
        )

    assert calls == 3
    state = core.load_job_state(job_id)
    assert [p["target"] for p in state["pairs"]] == orig_targets
    assert len(_candidates.pending_records(state)) == 30


def test_commit_failure_during_interrupt_does_not_mask_original_exception(tmp_path, monkeypatch):
    rows = [(f"k{i}", "Press button {0} now", "", "8") for i in range(40)]
    _data_dir, _csv = _make_csv_job(tmp_path, monkeypatch, "job-mask", rows)
    calls = 0

    def fake_llm(provider, api_key, model, sys_prompt, user_prompt, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise KeyboardInterrupt("original-ctrl-c")
        req = json.loads(user_prompt)
        return json.dumps(
            {"items": [{"id": it["id"], "target": "按下 {0}"} for it in req["items"]]},
            ensure_ascii=False,
        )

    flush_attempted = 0

    def _failing_submit(*a, **kw):
        nonlocal flush_attempted
        flush_attempted += 1
        raise OSError("disk full during flush")

    monkeypatch.setattr(_operations, "submit_candidates", _failing_submit)

    with pytest.raises(KeyboardInterrupt, match="original-ctrl-c"):
        tab_compress.compress_overlong_segments(
            "job-mask",
            provider="stub",
            api_key="k",
            model="m",
            call_llm_fn=fake_llm,
        )
    assert flush_attempted == 1


def test_propose_compress_overlong_raises_when_connection_missing_without_calling_model(tmp_path, monkeypatch):
    from folith.application.cli_run import CliCommandError

    rows = [(f"k{i}", "Save item {0} file", "", "8") for i in range(4)]
    data_dir, _csv = _make_csv_job(tmp_path, monkeypatch, "job-noconn", rows)
    # Persist provider & model on state (as a real finished job has) while NO connection exists
    st = core.load_job_state("job-noconn")
    st["provider"] = "OpenAI"
    st["model"] = "gpt-4o"
    core.save_job_state("job-noconn", st)

    # Point settings/profiles to an empty isolated temp dir so no real host connection is loaded
    monkeypatch.setenv("FOLITH_QT_SETTINGS_DIR", str(tmp_path / "empty_settings"))
    monkeypatch.setattr(
        "folith.application.cli_run._resolve_role_targets",
        lambda **kw: (_ for _ in ()).throw(CliCommandError("connection_missing", "未配置可用连接")),
    )
    called = 0

    def _forbidden_call(*a, **kw):
        nonlocal called
        called += 1
        raise AssertionError("Model must not be called when connection is missing")

    monkeypatch.setattr(core, "call_llm", _forbidden_call)

    with pytest.raises(CliCommandError) as exc_info:
        cli_propose.propose_compress_overlong("job-noconn", data_dir, dry_run=False)
    assert exc_info.value.code == "connection_missing"
    assert called == 0

    # Keyless local connection ("Local Gateway") still passes through existing resolution
    monkeypatch.setattr(
        "folith.application.cli_run._resolve_role_targets",
        lambda **kw: {},
    )
    monkeypatch.setattr(
        "folith.application.cli_run._connection_view",
        lambda targets: {
            "values": {
                "provider": "Local Gateway",
                "api_key": "",
                "model": "qwen2.5:7b",
                "translator_base_url": "http://127.0.0.1:11434/v1",
            }
        },
    )
    prov, key, mdl = cli_propose._resolve_compress_connection(st, data_dir)
    assert prov == "Local Gateway" and key == "" and mdl == "qwen2.5:7b"


def test_llm_calls_counts_failed_attempt_but_not_cap_blocked_attempt(tmp_path, monkeypatch):
    rows = [(f"k{i}", "Save item {0} file", "", "8") for i in range(50)]
    _data_dir, _csv = _make_csv_job(tmp_path, monkeypatch, "job-count", rows)

    actual_calls = 0

    def flaky_llm(provider, api_key, model, sys_prompt, user_prompt, **kwargs):
        nonlocal actual_calls
        actual_calls += 1
        if actual_calls == 2:
            raise RuntimeError("transient 500 error")
        req = json.loads(user_prompt)
        return json.dumps(
            {"items": [{"id": it["id"], "target": "保存 {0}"} for it in req["items"]]},
            ensure_ascii=False,
        )

    res = tab_compress.compress_overlong_segments(
        "job-count",
        provider="stub",
        api_key="k",
        model="m",
        call_llm_fn=flaky_llm,
    )
    assert actual_calls == 4
    assert res["llm_calls"] == 4
    assert res["created_count"] == 35  # 50 - 15 (failed batch 2)
    assert res["rejected_by_reason"].get("llm_error") == 15

