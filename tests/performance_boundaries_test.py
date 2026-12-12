import json
import threading
import time

import core
from folith.performance import PipelineProfiler
from folith.trace import RunContext, TraceLevel, trace


def test_interval_union_distinguishes_concurrent_work(tmp_path):
    profiler = PipelineProfiler(tmp_path / "performance.json")
    stage = profiler.start_stage("concurrent")
    base = time.perf_counter()
    stage.item("a", base, finished_monotonic=base + 3)
    stage.item("b", base + 2, finished_monotonic=base + 5)
    stage.item("c", base + 6, finished_monotonic=base + 7)
    result = stage.finish()
    assert result["item_wall_sum_s"] == 7
    assert result["interval_union_s"] == 6


def test_run_snapshot_excludes_secrets_and_prompt_text(tmp_path):
    run = RunContext("snapshot", output_dir=tmp_path, level=TraceLevel.STANDARD)
    run.record_run_configuration({"batch_size": 4, "api_key": "secret",
        "style_rules": "private rules", "translator": {"provider": "DeepSeek", "model": "model",
                                                         "api_key": "secret"}}, resume=True)
    run.finish("cancelled")
    events = [json.loads(line) for line in run.requests_path.read_text(encoding="utf-8").splitlines()]
    assert events[0]["resume"]
    assert events[0]["configuration"]["batch_size"] == 4
    assert events[-1]["status"] == "cancelled"
    assert "secret" not in run.requests_path.read_text(encoding="utf-8")
    assert "private rules" not in run.requests_path.read_text(encoding="utf-8")


def test_annotation_boundaries_expose_ordered_commit_wait(tmp_path, monkeypatch):
    """批次提交严格按批次号串行，等待点在提交，而不在请求完成。

    旧断言要求 ``commit_started - result_ready`` 这段时间超过 50 毫秒。那段
    时间只包含"等前一批把结果写进 job state"，长度取决于机器负载、磁盘 fsync
    以及 worker 之间谁先跑完；Windows 上实测到过 28 毫秒，属于假红。这里改为
    检验同一个不变量的事件顺序：批次 2 的结果已经就绪（result_ready），但它
    的提交必须等到批次 1 提交完成（commit_finished）之后才开始。
    """
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(core, "ANNOT_BATCH_SIZE", 1)
    monkeypatch.setattr(core, "save_job_state", lambda *_: None)
    state = core.new_job_state("boundaries.txt")
    state["pairs"] = [{"source": f"Section {i} explains operational requirements.", "target": f"第{i}节解释运行要求。"} for i in range(2)]
    # 两个 worker：批次 2 可以在批次 1 还没返回时先完成，从而真的暴露"按序提交"。
    state["pipeline_config"] = {"translation_concurrency": 2, "annotation_scheduler": "c2"}
    second_ready = threading.Event()

    def response(pairs, *_):
        if "Section 0" in pairs[0]["source"]:
            # 只做顺序握手：让批次 1 的请求不返回，直到批次 2 记下自己的
            # result_ready。等的是事件而不是时间，机器快慢不影响判定；10s 是
            # 死锁保护（worker 退化成 1 时会在这里失败），不是性能阈值。
            assert second_ready.wait(10), "批次 2 从未记录 result_ready"
        return core.AnnotationBatchResult(status="empty")

    record_timing = core._batch_timing

    def timing(job_id, stage, batch_id, phase, **metadata):
        record_timing(job_id, stage, batch_id, phase, **metadata)
        if batch_id == 2 and phase == "result_ready":
            second_ready.set()

    monkeypatch.setattr(core, "annotate_batch", response)
    monkeypatch.setattr(core, "_batch_timing", timing)
    run = trace.start_run("boundaries", output_dir=tmp_path / "trace", level=TraceLevel.STANDARD)
    try:
        core.annotate_stage(state, "boundaries", [], "DeepSeek", "mock", "model", "简体中文")
    finally:
        trace.finish_run("boundaries")
    events = [json.loads(line) for line in run.requests_path.read_text(encoding="utf-8").splitlines()]
    # trace 的写入在同一把锁内完成，所以文件中的先后就是事件发生的先后。
    # 下面比较的是事件在流里的序号，不是时间戳，也不含任何时间差阈值。
    order = {}
    for index, event in enumerate(events):
        if event["event"] == "batch_timing":
            order.setdefault(event["batch_id"], {})[event["phase"]] = index
    first, second = order[1], order[2]
    for batch in (first, second):
        assert batch["queued"] < batch["worker_started"] < batch["result_ready"] < batch["commit_started"] < batch["commit_finished"]
    # 批次 2 的结果在批次 1 开始提交之前就已就绪（它本可以先提交）……
    assert second["result_ready"] < first["commit_started"]
    # ……但批次 2 的提交直到批次 1 提交完成之后才开始：等待发生在提交点。
    assert first["commit_finished"] < second["commit_started"]
    assert any(e.get("phase") == "annotation_complete" for e in events)


def test_delivery_export_has_separate_run_and_keeps_bytes(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(core, "_delivery_asset_bundle", lambda *_: {"translation.txt": b"same bytes"})
    assert core.build_delivery_assets("export", {"filename": "doc.txt"}) == {"translation.txt": b"same bytes"}
    streams = list((tmp_path / "export" / ".performance" / "runs").glob("*/requests.jsonl"))
    assert len(streams) == 1
    events = [json.loads(line) for line in streams[0].read_text(encoding="utf-8").splitlines()]
    assert events[-1]["status"] == "completed"
    assert events[-2]["phase"] == "delivery_assets_complete"


def test_prompt_components_include_system_and_user_exactly():
    cost = core._translation_prompt_cost(["source"], "instructions", "source / other", {"source_chars": 6}, 1, 0)
    assert sum(cost["category_chars"].values()) == cost["prompt_chars"]


def test_reconstruction_does_not_invent_usage_or_missing_waits():
    from scripts.report_request_trace import summarize
    report = summarize([
        {"event": "request_started", "logical_request_id": "unfinished", "started_monotonic": 1., "job_in_flight": 1},
        {"event": "batch_timing", "stage": "translation", "batch_id": 1, "phase": "queued", "monotonic": 1.},
    ])
    assert report["provider_tokens_observed"] is None
    assert report["logical_latency_s"] is None
    assert report["batch_waits"] == {}
    assert report["unclosed_logical_request_ids"] == ["unfinished"]
    assert not report["run_finished"]


def test_translation_failure_persists_closed_stages_without_hiding_error(tmp_path, monkeypatch):
    import pytest
    from folith.workflow_errors import WorkflowStopped

    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    def fail(*_args, **_kwargs):
        raise WorkflowStopped("controlled provider rejection", reason="provider_access")
    monkeypatch.setattr(core, "call_llm", fail)
    state = core.new_job_state("failure.txt")
    state["paras"] = ["This sentence describes operational requirements."]
    profiler = PipelineProfiler(tmp_path / "performance.json", run_id="failed-run")
    with pytest.raises(WorkflowStopped, match="controlled provider rejection"):
        core.translate_stage(state, "failed-boundary", [], "DeepSeek", "mock", "model", "简体中文", "",
                             enable_review=False, use_tm=False, profiler=profiler)
    result = json.loads((tmp_path / "performance.json").read_text(encoding="utf-8"))
    assert result["stages"]["translation_generation"]["status"] == "failed"
    assert result["stages"]["translation_generation"]["finished_monotonic"] is not None
    assert result["stages"]["knowledge_feedback"]["interval_union_s"] is None


def test_pipeline_does_not_claim_completion_before_final_save(tmp_path, monkeypatch):
    import pytest
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    state = core.new_job_state("cached.txt")
    state.update(p1_done=True, p2_done=True, paras=["This sentence explains operational requirements."],
                 pairs=[{"source": "This sentence explains operational requirements.", "target": "这句话解释运行要求。"}])
    monkeypatch.setattr(core, "load_job_state", lambda *_: state)
    monkeypatch.setattr(core, "_run_targeted_final_review", lambda _job, state, *_args, **_kwargs: state)
    monkeypatch.setattr(core._state_migration, "derive_stage", lambda *_: "final-save-test")
    def save(_job, current):
        if current.get("stage") == "final-save-test":
            raise OSError("controlled final save failure")
    monkeypatch.setattr(core, "save_job_state", save)
    try:
        with pytest.raises(OSError, match="controlled final save failure"):
            core.run_job_pipeline("final-save", "cached.txt", None, provider="DeepSeek", api_key="mock", model="model",
                                  target_lang="简体中文", translation_theory="", auto_term=False, enable_report=False, enable_review=False,
                                  enable_annotate=False, enable_understanding=False, enable_source_cleanup=False, use_tm=False)
        run = trace.get_active_run("final-save")
        assert run.finished_at is None
        trace.finish_run("final-save", status="failed")
        events = [json.loads(line) for line in run.requests_path.read_text(encoding="utf-8").splitlines()]
        assert not any(e.get("phase") == "automatic_pipeline_complete" for e in events)
        assert events[-1]["status"] == "failed"
    finally:
        trace.finish_run("final-save", status="failed")


def test_current_copy_export_plan_is_build_free(tmp_path, monkeypatch):
    """#829/#936: the GUI plan never builds; the worker owns the single build."""
    from folith.qt import adapter

    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    job_id = "export-plan-boundary"
    state = core.new_job_state("boundary.docx")
    state.update(
        p1_done=True, p2_done=True, target_lang="简体中文",
        paras=["Source sentence."],
        pairs=[{"source": "Source sentence.", "target": "译句。"}],
        delivery_config=core.normalize_delivery_config({
            "deliver_plain_docx": True,
            "deliver_bilingual_docx": False,
            "deliver_terms_xlsx": False,
            "deliver_evidence": False,
        }),
    )
    core.save_job_state(job_id, state)
    builds = []
    monkeypatch.setattr(
        core, "build_delivery_assets",
        lambda *args, **kwargs: builds.append(1) or {})
    plan = adapter.export_plan(job_id, tmp_path / "exported", None)
    assert builds == []
    assert plan["names"]
