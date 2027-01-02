"""Interrupt-and-resume resilience tests across all 7 tabular/KV formats (#1098).

Uses synthetic files, deterministic fake models, temporary data directories, and
real application/CLI entry points.

Covers:
1. All 7 formats interrupted at:
   - right after Batch 2 returns / before Batch 2 state save
   - right after Batch 2 state save (via cancel & via usage cap)
   - real OS SIGKILL of a child subprocess mid-translation
   - mid-export file write via real OS SIGKILL
2. Post-resume invariants:
   - external_id alignment preserved (never positional drift)
   - zero duplicate translations of already-persisted segments
   - locked segments stay empty/readonly
   - pre-existing translations in bilingual files remain untouched
   - final exported deliverable is byte-for-byte identical to an uninterrupted run
3. Mid-export kill invariant:
   - existing export file stays either 100% intact old bytes or 100% complete new bytes
     (never truncated or half-written)
4. Pre-resume tampering rejection:
   - replaced source.bin or altered column mapping raises explicit alignment error
"""
from __future__ import annotations

import io
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import openpyxl
import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import core  # noqa: E402
from folith import usage_caps, workflow_errors  # noqa: E402
from folith.application import cli_run, commands  # noqa: E402
from folith.tabular import (  # noqa: E402
    document,
    export as tab_export,
    pipeline as tab_pipe,
)

ALL_FORMATS = ("csv", "tsv", "json", "po", "rpy", "yaml", "xlsx")


def _parse_batch_sources(user_prompt: str) -> List[str]:
    from folith.batch_alignment import numbered_prompt

    user_prompt = numbered_prompt(user_prompt)
    marker = "【待翻译段落（按序号返回等长数组）】\n"
    idx = user_prompt.rfind(marker)
    assert idx != -1, f"Missing batch marker in prompt: {user_prompt[:200]!r}"
    block = user_prompt[idx + len(marker) :]
    items: List[str] = []
    for line in block.splitlines():
        m = re.match(r"^\d+\.\s+(.*)$", line)
        if m:
            items.append(m.group(1))
    return items


def _deterministic_translate(source: str) -> str:
    """Pure deterministic translation preserving all placeholders and identifying index."""
    m = re.search(r"#(\d+)", source)
    tag = m.group(1) if m else "X"
    if "{0}" in source:
        return f"译文{tag} {{0}}"
    if "%s" in source:
        return f"译文{tag} %s"
    if "[name]" in source:
        return f"译文{tag} [name]"
    return f"译文{tag}"


def _build_fixture(fmt: str) -> Tuple[str, bytes, Optional[Dict[str, Any]], bytes]:
    """Return ``(filename, source_bytes, mapping, tampered_source_bytes)`` for *fmt*.

    Each file contains 10 translatable units (4 batches at batch_size=3),
    at least 1 locked unit (digits-only / formula), and (for bilingual formats)
    1 pre-existing translation that must stay untouched.
    """
    if fmt in ("csv", "tsv"):
        delim = "\t" if fmt == "tsv" else ","
        ext = ".tsv" if fmt == "tsv" else ".csv"
        lines = [delim.join(["ID", "Source", "Target", "Comment"])]
        for i in range(10):
            lines.append(delim.join([f"k{i}", f"Hello {{0}} #{i}", "", f"note_{i}"]))
        lines.append(delim.join(["k_exist", "Keep existing #{99}", "保留已有译文", "existing"]))
        lines.append(delim.join(["k_lock", "99999", "", "locked_digits"]))
        raw = ("\n".join(lines) + "\n").encode("utf-8")
        tampered = raw.replace(b"Hello {0} #0", b"TAMPERED {0} #0", 1)
        mapping = {"has_header": True, "columns": {0: "id", 1: "source", 2: "target", 3: "comment"}}
        return f"sample{ext}", raw, mapping, tampered

    if fmt == "json":
        obj: Dict[str, Any] = {"version": 1}
        for i in range(10):
            obj[f"msg_{i}"] = f"Hello {{0}} #{i}"
        obj["locked_num"] = "99999"
        raw = (json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        tampered = raw.replace(b"Hello {0} #0", b"TAMPERED {0} #0", 1)
        return "sample.json", raw, None, tampered

    if fmt == "yaml":
        lines = ["# Header", "version: 1", "ui:"]
        for i in range(10):
            lines.append(f'  msg_{i}: "Hello {{0}} #{i}"')
        lines.append('  locked_num: "99999"')
        raw = ("\n".join(lines) + "\n").encode("utf-8")
        tampered = raw.replace(b"Hello {0} #0", b"TAMPERED {0} #0", 1)
        return "sample.yaml", raw, None, tampered

    if fmt == "po":
        blocks = ['msgid ""\nmsgstr "Content-Type: text/plain; charset=UTF-8\\n"']
        for i in range(10):
            blocks.append(f'#. note_{i}\nmsgid "Hello %s #{i}"\nmsgstr ""')
        blocks.append('#. existing\nmsgid "Keep existing #99"\nmsgstr "保留已有译文"')
        blocks.append('#. locked\nmsgid "99999"\nmsgstr ""')
        raw = ("\n\n".join(blocks) + "\n").encode("utf-8")
        tampered = raw.replace(b"Hello %s #0", b"TAMPERED %s #0", 1)
        return "sample.po", raw, None, tampered

    if fmt == "rpy":
        lines = ["# Ren'Py strings", "translate zh strings:"]
        for i in range(10):
            lines.append(f'    old "Hello [name] #{i}"')
            lines.append('    new ""')
        lines.append('    old "Keep existing #99"')
        lines.append('    new "保留已有译文"')
        lines.append('    old "99999"')
        lines.append('    new ""')
        raw = ("\n".join(lines) + "\n").encode("utf-8")
        tampered = raw.replace(b"Hello [name] #0", b"TAMPERED [name] #0", 1)
        return "sample.rpy", raw, None, tampered

    if fmt == "xlsx":
        def _make_wb(first_src: str) -> bytes:
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = "UI"
            ws.append(["ID", "Source", "Target", "Comment"])
            for i in range(10):
                s = first_src if i == 0 else f"Hello {{0}} #{i}"
                ws.append([f"k{i}", s, "", f"note_{i}"])
            ws.append(["k_exist", "Keep existing #99", "保留已有译文", "existing"])
            ws.append(["k_lock", "99999", "", "locked_digits"])
            ws.append(["k_formula", "Formula target #88", '=IF(1>0,"OK","NO")', "locked_formula"])
            buf = io.BytesIO()
            wb.save(buf)
            return buf.getvalue()

        raw = _make_wb("Hello {0} #0")
        tampered = _make_wb("TAMPERED {0} #0")
        mapping = {
            "format": "xlsx",
            "sheets": {
                "UI": {"has_header": True, "columns": {0: "id", 1: "source", 2: "target", 3: "comment"}}
            },
        }
        return "sample.xlsx", raw, mapping, tampered

    raise ValueError(fmt)


def _init_prepared_job(
    data_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    filename: str,
    raw: bytes,
    mapping: Optional[Dict[str, Any]],
    job_id: str,
) -> Dict[str, Any]:
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("FOLITH_OUTPUT_DIR", str(data_dir))
    monkeypatch.setenv("FOLITH_DESKTOP_DATA_DIR", str(data_dir))
    monkeypatch.setattr(core, "OUTPUT_DIR", data_dir)

    imported = commands.import_document(
        filename,
        raw,
        {"target_lang": "简体中文", "deliver_original_tabular": True,
         "deliver_plain_docx": False, "deliver_bilingual_docx": False},
        job_id=job_id,
    )
    assert imported.job_id == job_id
    state = core.load_job_state(job_id)
    assert isinstance(state, dict)
    if mapping is not None:
        state["tabular"] = {
            "version": 1,
            "format": document.detect_format(filename, raw),
            "source_sha256": "",
            "mapping": dict(mapping),
            "retranslate_existing": False,
            "unit_ids": [],
            "mapping_confirmed": True,
        }
    paras, _, report = core.extract_document_paragraphs_with_report(
        filename, raw, tabular_mapping=mapping
    )
    state["extraction_report"] = report
    tab_pipe.apply_extraction_to_state(state, report)
    segments, _ = core._apply_source_segmentation(state, paras)
    state["paras"] = segments
    state["p1_done"] = True
    dc = dict(state.get("delivery_config") or core.default_delivery_config())
    dc["deliver_original_tabular"] = True
    dc["deliver_plain_docx"] = False
    dc["deliver_bilingual_docx"] = False
    state["delivery_config"] = dc
    core.save_job_state(job_id, state)
    return core.load_job_state(job_id)


def _run_translate_stage(state: Dict[str, Any], job_id: str) -> None:
    core.translate_stage(
        state,
        job_id,
        [],
        "OpenAI",
        "sk-fake",
        "gpt-fake",
        "简体中文",
        "",
        False,
        batch_size=3,
        use_tm=False,
        use_translation_cache=False,
        knowledge_feedback=False,
        translation_concurrency=1,
    )
    state["p2_done"] = True
    core.save_job_state(job_id, state)


def _export_via_cli_app(job_id: str, data_dir: Path, out_dir: Path, filename: str) -> bytes:
    res = cli_run.export_job(
        job_id,
        data_dir,
        working=True,
        output_dir=str(out_dir),
        formats=["original-tabular"],
    )
    stem = Path(filename).stem.lower()
    ext = Path(filename).suffix.lower()
    expected_name = f"{stem}_translation{ext}"
    matched = [f for f in res["files"] if str(f["name"]).lower() == expected_name]
    assert len(matched) == 1, f"Expected {expected_name!r} in {res['files']}"
    return Path(matched[0]["path"]).read_bytes()


def _assert_post_resume_invariants(
    fmt: str,
    job_id: str,
    data_dir: Path,
    out_dir: Path,
    filename: str,
    raw: bytes,
    baseline_bytes: bytes,
    all_called_sources: List[str],
    *,
    expect_zero_duplicates: bool = True,
) -> None:
    state = core.load_job_state(job_id)
    assert isinstance(state, dict)
    recomputed = tab_pipe.recompute_units(state, raw)
    units = recomputed["units"]
    unit_by_id = recomputed["unit_by_id"]
    pairs = state["pairs"]
    assert len(pairs) == len(units)

    # 1. Alignment by external_id, locked units empty, pre-existing unchanged
    for idx, (u, p) in enumerate(zip(units, pairs)):
        ext_id = (p.get("external_segment") or {}).get("external_id")
        assert ext_id == u.unit_id, f"[{fmt}] misalignment at {idx}: {ext_id!r} != {u.unit_id!r}"
        assert p["source"] == u.source, f"[{fmt}] source drifted at {idx}"
        if u.locked:
            assert p.get("readonly") is True
            assert p.get("target") == ""
        elif bool(recomputed["bilingual"]) and u.target.strip():
            assert p["target"] == u.target
            assert p.get("target_provenance") == "imported_existing"
        else:
            assert p["target"] == _deterministic_translate(u.source), (
                f"[{fmt}] wrong target for {u.unit_id}: {p['target']!r}"
            )

    # 2. No duplicate translations of already-persisted segments
    if expect_zero_duplicates:
        assert len(all_called_sources) == len(set(all_called_sources)), (
            f"[{fmt}] duplicate LLM translation calls detected: {all_called_sources}"
        )
        # Pre-existing and locked sources must never have been sent to LLM
        for s in all_called_sources:
            assert "Keep existing" not in s and s != "99999" and "Formula target" not in s

    # 3. Exported deliverable is byte-for-byte identical to uninterrupted baseline
    out_bytes = _export_via_cli_app(job_id, data_dir, out_dir, filename)
    assert out_bytes == baseline_bytes, f"[{fmt}] resumed export bytes differ from uninterrupted baseline"

    # 4. Recompute unit_by_id consistency check
    assert set(unit_by_id.keys()) == {u.unit_id for u in units}


@pytest.mark.parametrize("fmt", ALL_FORMATS)
def test_interrupt_and_resume_before_save_after_save_cancel_and_usage_cap(fmt: str, tmp_path: Path, monkeypatch):
    filename, raw, mapping, _tampered = _build_fixture(fmt)

    # 0. Uninterrupted baseline
    base_dir = tmp_path / "base_data"
    base_state = _init_prepared_job(base_dir, monkeypatch, filename, raw, mapping, f"base-{fmt}")
    monkeypatch.setattr(
        core,
        "call_llm",
        lambda p, k, m, sp, up, **kw: json.dumps(
            [_deterministic_translate(s) for s in _parse_batch_sources(up)], ensure_ascii=False
        ),
    )
    _run_translate_stage(base_state, f"base-{fmt}")
    baseline_bytes = _export_via_cli_app(f"base-{fmt}", base_dir, tmp_path / "base_out", filename)

    # A. Interrupt RIGHT AFTER Batch 2 returns (at result_ready, BEFORE saving Batch 2)
    dir_a = tmp_path / "after_batch2_return"
    job_a = f"after-b2-ret-{fmt}"
    state_a = _init_prepared_job(dir_a, monkeypatch, filename, raw, mapping, job_a)
    batch_num = 0
    called_before_abort: List[str] = []
    called_after_resume: List[str] = []
    real_batch_timing = core._batch_timing
    abort_fired = False

    def llm_a(p, k, m, sp, up, **kw):
        nonlocal batch_num
        batch_num += 1
        srcs = _parse_batch_sources(up)
        if not abort_fired:
            called_before_abort.extend(srcs)
        else:
            called_after_resume.extend(srcs)
        return json.dumps([_deterministic_translate(s) for s in srcs], ensure_ascii=False)

    def timing_interrupt_on_batch2_return(jid, stage, batch_id, phase, **meta):
        nonlocal abort_fired
        if (
            not abort_fired
            and jid == job_a
            and stage == "translation"
            and batch_id == 2
            and phase == "result_ready"
        ):
            abort_fired = True
            raise workflow_errors.WorkflowStopped(
                "simulated interrupt right after batch 2 returned", reason="cancelled"
            )
        return real_batch_timing(jid, stage, batch_id, phase, **meta)

    monkeypatch.setattr(core, "call_llm", llm_a)
    monkeypatch.setattr(core, "_batch_timing", timing_interrupt_on_batch2_return)
    with pytest.raises(workflow_errors.WorkflowStopped):
        _run_translate_stage(state_a, job_a)

    # Restore real timing hook and resume from disk state
    monkeypatch.setattr(core, "_batch_timing", real_batch_timing)
    resumed_a = core.load_job_state(job_a)
    assert len(resumed_a.get("pairs") or []) == 3  # Only Batch 1 was persisted
    _run_translate_stage(resumed_a, job_a)
    # Batch 1 sources must NOT be re-translated on resume
    batch1_sources = set(called_before_abort[:3])
    assert batch1_sources.isdisjoint(called_after_resume), (
        f"[{fmt}] Batch 1 segments were re-translated after resume: "
        f"{batch1_sources.intersection(called_after_resume)}"
    )
    _assert_post_resume_invariants(
        fmt, job_a, dir_a, tmp_path / "out_a", filename, raw, baseline_bytes,
        list(called_before_abort[:3]) + list(called_after_resume),
    )

    # B. Interrupt AFTER saving Batch 2 via cancellation
    dir_b = tmp_path / "after_save_cancel"
    job_b = f"cancel-{fmt}"
    state_b = _init_prepared_job(dir_b, monkeypatch, filename, raw, mapping, job_b)
    called_b: List[str] = []
    b_batches = 0
    cancel_active = False

    def llm_b(p, k, m, sp, up, **kw):
        nonlocal b_batches, cancel_active
        b_batches += 1
        srcs = _parse_batch_sources(up)
        called_b.extend(srcs)
        if b_batches == 2:
            cancel_active = True
        return json.dumps([_deterministic_translate(s) for s in srcs], ensure_ascii=False)

    monkeypatch.setattr(core, "call_llm", llm_b)
    monkeypatch.setattr(core, "_runtime_cancel_requested", lambda jid: cancel_active and jid == job_b)
    with pytest.raises((workflow_errors.WorkflowStopped, RuntimeError)):
        _run_translate_stage(state_b, job_b)

    cancel_active = False
    monkeypatch.setattr(core, "_runtime_cancel_requested", lambda jid: False)
    resumed_b = core.load_job_state(job_b)
    assert len(resumed_b.get("pairs") or []) == 6  # Batches 1 & 2 persisted
    _run_translate_stage(resumed_b, job_b)
    _assert_post_resume_invariants(
        fmt, job_b, dir_b, tmp_path / "out_b", filename, raw, baseline_bytes, called_b
    )

    # C. Interrupt AFTER saving Batch 2 via usage cap (max_calls=2)
    dir_c = tmp_path / "usage_cap"
    job_c = f"cap-{fmt}"
    _init_prepared_job(dir_c, monkeypatch, filename, raw, mapping, job_c)
    usage_caps.set_caps(job_c, max_calls=2, max_tokens=None)
    state_c = core.load_job_state(job_c)
    called_c: List[str] = []

    def llm_c(p, k, m, sp, up, **kw):
        srcs = _parse_batch_sources(up)
        called_c.extend(srcs)
        return json.dumps([_deterministic_translate(s) for s in srcs], ensure_ascii=False)

    # core.py already wraps call_llm with usage_caps; pass plain llm_c so real cap fires on Batch 3
    monkeypatch.setattr(core, "call_llm", llm_c)
    with pytest.raises(usage_caps.UsageCapReachedError):
        _run_translate_stage(state_c, job_c)

    # Remove cap and resume
    usage_caps.set_caps(job_c, max_calls=None, max_tokens=None)
    monkeypatch.setattr(core, "call_llm", llm_c)
    resumed_c = core.load_job_state(job_c)
    assert len(resumed_c.get("pairs") or []) == 6  # Batches 1 & 2 persisted
    _run_translate_stage(resumed_c, job_c)
    _assert_post_resume_invariants(
        fmt, job_c, dir_c, tmp_path / "out_c", filename, raw, baseline_bytes, called_c
    )


_SUBPROCESS_SIGKILL_SCRIPT = r"""
import json, os, re, signal, sys, time
from pathlib import Path

root_dir, kill_dir, job_id, mode, marker_path, log_path = sys.argv[1:7]
sys.path.insert(0, root_dir)
import core
from folith.storage import state_journal

core.OUTPUT_DIR = Path(kill_dir)
marker = Path(marker_path)
log_file = Path(log_path)
batch_n = 0

def parse_srcs(up):
    from folith.batch_alignment import numbered_prompt
    up = numbered_prompt(up)
    m_pos = up.rfind("【待翻译段落（按序号返回等长数组）】\n")
    out = []
    for ln in up[m_pos:].splitlines()[1:]:
        m = re.match(r"^\d+\.\s+(.*)$", ln)
        if m:
            out.append(m.group(1))
    return out

def det_tr(src):
    m = re.search(r"#(\d+)", src)
    tag = m.group(1) if m else "X"
    if "{0}" in src:
        return f"译文{tag} {{0}}"
    if "%s" in src:
        return f"译文{tag} %s"
    if "[name]" in src:
        return f"译文{tag} [name]"
    return f"译文{tag}"

def fake_llm(p, k, m, sp, up, **kw):
    global batch_n
    batch_n += 1
    if mode == "after_save" and batch_n == 3:
        # Batch 2 has ALREADY been saved to disk; signal parent and wait for SIGKILL
        marker.write_text("ready", encoding="utf-8")
        time.sleep(30)
    srcs = parse_srcs(up)
    with log_file.open("a", encoding="utf-8") as fh:
        for s in srcs:
            fh.write(json.dumps(s, ensure_ascii=False) + "\n")
    return json.dumps([det_tr(s) for s in srcs], ensure_ascii=False)

if mode == "before_save":
    orig_append = state_journal.append_mutation
    def kill_before_batch2_save(jid, record):
        if jid == job_id and record.get("batch") == 1:
            # Batch 2 returned and is about to be persisted; wait for parent SIGKILL
            marker.write_text("ready", encoding="utf-8")
            time.sleep(30)
        return orig_append(jid, record)
    state_journal.append_mutation = kill_before_batch2_save

core.call_llm = fake_llm
st = core.load_job_state(job_id)
core.translate_stage(
    st, job_id, [], "OpenAI", "sk-fake", "gpt-fake", "简体中文", "", False,
    batch_size=3, use_tm=False, use_translation_cache=False,
    knowledge_feedback=False, translation_concurrency=1,
)
"""


@pytest.mark.parametrize("mode", ["before_save", "after_save"])
@pytest.mark.parametrize("fmt", ALL_FORMATS)
def test_subprocess_sigkill_mid_translation_and_resume_all_7_formats(
    fmt: str, mode: str, tmp_path: Path, monkeypatch
):
    filename, raw, mapping, _tampered = _build_fixture(fmt)

    # Baseline uninterrupted bytes
    base_dir = tmp_path / "base"
    base_state = _init_prepared_job(base_dir, monkeypatch, filename, raw, mapping, f"base-kill-{fmt}")
    monkeypatch.setattr(
        core,
        "call_llm",
        lambda p, k, m, sp, up, **kw: json.dumps(
            [_deterministic_translate(s) for s in _parse_batch_sources(up)], ensure_ascii=False
        ),
    )
    _run_translate_stage(base_state, f"base-kill-{fmt}")
    baseline_bytes = _export_via_cli_app(f"base-kill-{fmt}", base_dir, tmp_path / "base_out", filename)

    # Prepare job in isolated data dir for child process
    kill_dir = tmp_path / "kill_data"
    job_id = f"sigkill-{mode}-{fmt}"
    _init_prepared_job(kill_dir, monkeypatch, filename, raw, mapping, job_id)
    marker_file = tmp_path / f"barrier_{mode}_{fmt}.flag"
    called_log = tmp_path / f"child_calls_{mode}_{fmt}.jsonl"

    env = dict(os.environ)
    env["FOLITH_OUTPUT_DIR"] = str(kill_dir)
    env["FOLITH_DESKTOP_DATA_DIR"] = str(kill_dir)
    proc = subprocess.Popen(
        [
            sys.executable,
            "-c",
            _SUBPROCESS_SIGKILL_SCRIPT,
            str(ROOT),
            str(kill_dir),
            job_id,
            mode,
            str(marker_file),
            str(called_log),
        ],
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        deadline = time.monotonic() + 15.0
        while not marker_file.exists() and time.monotonic() < deadline:
            assert proc.poll() is None, f"Child exited early: {proc.stderr.read().decode()}"
            time.sleep(0.02)
        assert marker_file.exists(), f"Child never reached {mode} barrier"
        proc.kill()  # Real OS SIGKILL
        rc = proc.wait(timeout=5.0)
        assert rc != 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5.0)

    # Resume in parent process after SIGKILL
    monkeypatch.setattr(core, "OUTPUT_DIR", kill_dir)
    monkeypatch.setenv("FOLITH_OUTPUT_DIR", str(kill_dir))
    monkeypatch.setenv("FOLITH_DESKTOP_DATA_DIR", str(kill_dir))
    child_sources = [
        json.loads(line)
        for line in called_log.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    resumed_sources: List[str] = []

    def resume_llm(p, k, m, sp, up, **kw):
        srcs = _parse_batch_sources(up)
        resumed_sources.extend(srcs)
        return json.dumps([_deterministic_translate(s) for s in srcs], ensure_ascii=False)

    monkeypatch.setattr(core, "call_llm", resume_llm)
    resumed_state = core.load_job_state(job_id)
    assert isinstance(resumed_state, dict)
    expected_persisted = 3 if mode == "before_save" else 6
    assert len(resumed_state.get("pairs") or []) == expected_persisted
    _run_translate_stage(resumed_state, job_id)
    persisted_child_sources = child_sources[:expected_persisted]
    _assert_post_resume_invariants(
        fmt, job_id, kill_dir, tmp_path / "kill_out", filename, raw, baseline_bytes,
        persisted_child_sources + resumed_sources,
    )


@pytest.mark.parametrize("fmt", ALL_FORMATS)
def test_resume_rejects_replaced_source_or_changed_mapping_all_7_formats(fmt: str, tmp_path: Path, monkeypatch):
    filename, raw, mapping, tampered_raw = _build_fixture(fmt)
    data_dir = tmp_path / f"tamper_{fmt}"
    job_id = f"tamper-{fmt}"
    _init_prepared_job(data_dir, monkeypatch, filename, raw, mapping, job_id)

    # Complete 2 batches then stop via cap
    usage_caps.set_caps(job_id, max_calls=2, max_tokens=None)
    state = core.load_job_state(job_id)
    monkeypatch.setattr(
        core,
        "call_llm",
        lambda p, k, m, sp, up, **kw: json.dumps(
            [_deterministic_translate(s) for s in _parse_batch_sources(up)], ensure_ascii=False
        ),
    )
    with pytest.raises(usage_caps.UsageCapReachedError):
        _run_translate_stage(state, job_id)
    usage_caps.set_caps(job_id, max_calls=None, max_tokens=None)

    # 1. Replace source.bin on disk before resuming -> MUST raise explicit TabularAlignmentError
    core.save_source(job_id, tampered_raw)
    st_after_src = core.load_job_state(job_id)
    with pytest.raises(tab_pipe.TabularAlignmentError) as exc_src:
        _run_translate_stage(st_after_src, job_id)
    assert exc_src.value.details.get("code") == "source_sha256_mismatch"

    # Restore original source.bin
    core.save_source(job_id, raw)

    # 2. For column-mapped formats (csv/tsv/xlsx), alter column mapping before resuming -> MUST raise
    if fmt in ("csv", "tsv", "xlsx"):
        st_bad_map = core.load_job_state(job_id)
        if fmt == "xlsx":
            st_bad_map["tabular"]["mapping"]["sheets"]["UI"]["columns"] = {
                0: "id", 1: "comment", 2: "target", 3: "source"
            }
        else:
            st_bad_map["tabular"]["mapping"]["columns"] = {
                0: "id", 1: "comment", 2: "target", 3: "source"
            }
        core.save_job_state(job_id, st_bad_map)
        st_loaded = core.load_job_state(job_id)
        with pytest.raises(tab_pipe.TabularAlignmentError):
            _run_translate_stage(st_loaded, job_id)


def _prepare_translated_csv_for_export_kill(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, job_id: str):
    data_dir = tmp_path / "exp_data"
    filename, raw, mapping, _tampered = _build_fixture("csv")
    state = _init_prepared_job(data_dir, monkeypatch, filename, raw, mapping, job_id)
    monkeypatch.setattr(
        core,
        "call_llm",
        lambda p, k, m, sp, up, **kw: json.dumps(
            [_deterministic_translate(s) for s in _parse_batch_sources(up)], ensure_ascii=False
        ),
    )
    _run_translate_stage(state, job_id)
    fresh = core.load_job_state(job_id)
    expected_new_bytes, _rep, _asset = tab_export.export_tabular_bytes(fresh, raw)
    snap_meta = core.create_delivery_snapshot(
        job_id, fresh, target_lang="简体中文", provider="OpenAI", model="gpt-fake"
    )
    version = int(snap_meta["snapshot_version"])
    env = dict(os.environ)
    env["FOLITH_OUTPUT_DIR"] = str(data_dir)
    env["FOLITH_DESKTOP_DATA_DIR"] = str(data_dir)
    return data_dir, version, expected_new_bytes, env


def test_export_mid_write_killed_cli_export_job(tmp_path: Path, monkeypatch):
    """Killing cli_run.export_job mid-write must never leave a partial/corrupt CSV file."""
    job_id = "exp-atomic-cli"
    data_dir, _version, expected_new_bytes, env = _prepare_translated_csv_for_export_kill(
        tmp_path, monkeypatch, job_id
    )
    cli_out_dir = tmp_path / "cli_out"
    cli_out_dir.mkdir(parents=True, exist_ok=True)
    child_cli = r"""
import os, signal, sys
from pathlib import Path
root_dir, data_dir, job_id, out_dir_s = sys.argv[1:5]
sys.path.insert(0, root_dir)
import core
from folith.application import cli_run
core.OUTPUT_DIR = Path(data_dir)

orig_write_bytes = Path.write_bytes
orig_open = os.open
orig_fdopen = os.fdopen
out_dir = Path(out_dir_s).resolve()
temp_fds = set()

def sigkill_halfway_write(self, data):
    resolved = self.resolve()
    if resolved.parent == out_dir and resolved.suffix.lower() == ".csv":
        half = bytes(data)[: max(1, len(data) // 2)]
        with open(resolved, "wb") as fh:
            fh.write(half)
            fh.flush()
        os.kill(os.getpid(), signal.SIGKILL)
    return orig_write_bytes(self, data)

def track_open(path, flags, mode=0o777, *a, **kw):
    fd = orig_open(path, flags, mode, *a, **kw)
    if Path(path).resolve().parent == out_dir:
        temp_fds.add(fd)
    return fd

def sigkill_halfway_fdopen(fd, mode="r", *a, **kw):
    fh = orig_fdopen(fd, mode, *a, **kw)
    if fd in temp_fds and "w" in mode:
        temp_fds.discard(fd)
        class _HalfKillStream:
            def write(self, data):
                raw = bytes(data)
                if b"Hello {0}" in raw:
                    fh.write(raw[: max(1, len(raw) // 2)])
                    fh.flush()
                    os.kill(os.getpid(), signal.SIGKILL)
                return fh.write(raw)
            def flush(self): return fh.flush()
            def fileno(self): return fh.fileno()
            def __enter__(self): return self
            def __exit__(self, *e): fh.close(); return False
        return _HalfKillStream()
    return fh

Path.write_bytes = sigkill_halfway_write
os.open = track_open
os.fdopen = sigkill_halfway_fdopen
cli_run.export_job(job_id, Path(data_dir), working=True, output_dir=str(out_dir), formats=["original-tabular"])
"""
    proc = subprocess.run(
        [sys.executable, "-c", child_cli, str(ROOT), str(data_dir), job_id, str(cli_out_dir)],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        timeout=15,
    )
    assert proc.returncode != 0
    for p in cli_out_dir.glob("*.csv"):
        actual = p.read_bytes()
        assert actual == expected_new_bytes, (
            f"Half-written CSV left on disk by cli_run.export_job ({len(actual)}/{len(expected_new_bytes)} bytes): "
            f"{p.name}"
        )


def test_export_mid_write_killed_save_delivery_asset_copy(tmp_path: Path, monkeypatch):
    """Killing save_delivery_asset_copy mid-write keeps the existing export intact (atomic replace)."""
    job_id = "exp-atomic-copy"
    data_dir, version, expected_new_bytes, env = _prepare_translated_csv_for_export_kill(
        tmp_path, monkeypatch, job_id
    )
    old_bytes = b"OLD_COMPLETE_EXPORT_DO_NOT_CORRUPT\n"
    target_copy = tmp_path / "saved_copy.csv"
    target_copy.write_bytes(old_bytes)
    child_copy = r"""
import os, signal, sys
from pathlib import Path
root_dir, data_dir, job_id, version_s, target_s = sys.argv[1:6]
sys.path.insert(0, root_dir)
import core
from folith.application import operations
core.OUTPUT_DIR = Path(data_dir)

def kill_before_replace(src, dst):
    os.kill(os.getpid(), signal.SIGKILL)

os.replace = kill_before_replace
operations.save_delivery_asset_copy(
    job_id, int(version_s), "translation.csv", target_s,
    overwrite=True, confirmed=True, source=operations.SOURCE_GUI,
)
"""
    proc = subprocess.run(
        [sys.executable, "-c", child_copy, str(ROOT), str(data_dir), job_id, str(version), str(target_copy)],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        timeout=15,
    )
    assert proc.returncode != 0
    assert target_copy.read_bytes() in (old_bytes, expected_new_bytes)


def test_export_mid_write_killed_save_delivery_assets(tmp_path: Path, monkeypatch):
    """Killing save_delivery_assets(overwrite=True) mid-copy must keep old or complete new export."""
    job_id = "exp-atomic-batch"
    data_dir, version, expected_new_bytes, env = _prepare_translated_csv_for_export_kill(
        tmp_path, monkeypatch, job_id
    )
    old_bytes = b"OLD_COMPLETE_EXPORT_DO_NOT_CORRUPT\n"
    batch_out = tmp_path / "batch_overwrite"
    batch_out.mkdir(parents=True, exist_ok=True)
    from folith.application import workspace as _ws

    plan = _ws.delivery_save_plan(job_id, version, batch_out)
    csv_targets = [t for _n, _s, t in plan["planned"] if t.suffix.lower() == ".csv"]
    assert len(csv_targets) == 1
    old_target = csv_targets[0]
    old_target.write_bytes(old_bytes)

    child_batch = r"""
import os, shutil, signal, sys
from pathlib import Path
root_dir, data_dir, job_id, version_s, batch_out_s, target_s = sys.argv[1:7]
sys.path.insert(0, root_dir)
import core
from folith.application import operations
core.OUTPUT_DIR = Path(data_dir)
target_path = Path(target_s).resolve()

orig_copy2 = shutil.copy2
orig_open = os.open
orig_fdopen = os.fdopen
batch_dir = Path(batch_out_s).resolve()
temp_fds = set()

def sigkill_halfway_copy(src, dst, *a, **kw):
    if Path(dst).resolve() == target_path:
        data = Path(src).read_bytes()
        with open(dst, "wb") as fh:
            fh.write(data[: max(1, len(data) // 2)])
            fh.flush()
        os.kill(os.getpid(), signal.SIGKILL)
    return orig_copy2(src, dst, *a, **kw)

def track_open(path, flags, mode=0o777, *a, **kw):
    fd = orig_open(path, flags, mode, *a, **kw)
    if Path(path).resolve().parent == batch_dir:
        temp_fds.add(fd)
    return fd

def sigkill_halfway_fdopen(fd, mode="r", *a, **kw):
    fh = orig_fdopen(fd, mode, *a, **kw)
    if fd in temp_fds and "w" in mode:
        temp_fds.discard(fd)
        class _HalfKillStream:
            def write(self, data):
                raw = bytes(data)
                if b"Hello {0}" in raw:
                    fh.write(raw[: max(1, len(raw) // 2)])
                    fh.flush()
                    os.kill(os.getpid(), signal.SIGKILL)
                return fh.write(raw)
            def flush(self): return fh.flush()
            def fileno(self): return fh.fileno()
            def __enter__(self): return self
            def __exit__(self, *e): fh.close(); return False
        return _HalfKillStream()
    return fh

shutil.copy2 = sigkill_halfway_copy
os.open = track_open
os.fdopen = sigkill_halfway_fdopen
operations.save_delivery_assets(
    job_id, int(version_s), batch_out_s,
    overwrite=True, confirmed=True, source=operations.SOURCE_GUI,
)
"""
    proc = subprocess.run(
        [
            sys.executable, "-c", child_batch,
            str(ROOT), str(data_dir), job_id, str(version), str(batch_out), str(old_target),
        ],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        timeout=15,
    )
    assert proc.returncode != 0
    got = old_target.read_bytes()
    assert got in (old_bytes, expected_new_bytes), (
        f"Half-written file corrupted old export in save_delivery_assets ({len(got)} bytes; "
        f"old={len(old_bytes)}, new={len(expected_new_bytes)})"
    )
