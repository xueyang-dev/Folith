"""项目术语（scope="project"）要进提示词，也要进事后检查（#1062）。"""
import contextlib
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import core  # noqa: E402
from folith import consistency_repair, entity_registry, terminology  # noqa: E402
from folith.engine import glossary_ops  # noqa: E402
from folith import project as project_model  # noqa: E402
from folith.application.asset_import import apply_glossary  # noqa: E402
from scripts import d0_fake_llm_server as fake  # noqa: E402

SOURCE, TARGET = "harbour clock", "港口时钟"
TEXT = b"We repaired the harbour clock yesterday.\n\nShe counted 12 bells.\n"


def _entry(scope):
    return {"id": "a", "source": SOURCE, "target": TARGET, "preferred": TARGET,
            "status": "locked", "behavior": "translate", "scope": scope}


@pytest.mark.parametrize("scope", ["", "global", "document", "project"])
def test_book_wide_scopes_are_selected_and_checked(scope):
    picked, _ids = terminology.select_glossary_for_segments(
        ["The harbour clock."], [_entry(scope)])
    assert [e["source"] for e in picked] == [SOURCE]
    assert terminology._scope_applies(_entry(scope), 0, None)
    assert consistency_repair._scope_applies(_entry(scope), 0, None)
    assert consistency_repair._scope_key(_entry(scope)) == "document"
    assert entity_registry._scope_allows(scope, None, None)


def test_unknown_scope_is_still_left_out():
    picked, _ids = terminology.select_glossary_for_segments(
        ["The harbour clock."], [_entry("chapter:1")])
    assert picked == []
    assert not terminology._scope_applies(_entry("chapter:1"), 0, None)
    assert not entity_registry._scope_allows("chapter:1", None, None)


@pytest.fixture
def gateway(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path / "data")
    monkeypatch.setenv("FOLITH_OUTPUT_DIR", str(tmp_path / "data"))
    seen = []
    build = fake.build_content

    def capture(body):
        messages = body.get("messages") or []
        seen.append(fake._system_text(messages) + "\n" + fake._last_user(messages))
        return build(body)

    monkeypatch.setattr(fake, "build_content", capture)
    server = fake.serve(0, str(tmp_path / "log.jsonl"), 0.0)
    thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
    thread.start()
    with contextlib.ExitStack() as stack:
        stack.callback(server.server_close)
        stack.callback(server.shutdown)
        yield f"http://127.0.0.1:{server.server_port}/v1", seen


def _run(url, project_id, user_glossary=None, name="book"):
    job_id = f"job-{name}"
    state = core.new_job_state(f"{name}.txt")
    state["project_id"] = project_id
    core.save_job_state(job_id, state)
    core.run_job_pipeline(
        job_id, f"{name}.txt", TEXT, provider="自定义中转站", api_key="k",
        model="d0-stub-model", target_lang="简体中文", auto_term=False,
        enable_report=False, translation_theory="", translator_base_url=url,
        user_glossary=user_glossary, enable_review=True, enable_annotate=False,
        use_tm=False)
    return job_id, core.load_job_state(job_id)


def _translator(seen):
    """只看翻译 / 重译 / 修复请求：审校请求本来就带整张术语表。"""
    return [text for text in seen if "审校专家" not in text]


def _project(target="简体中文"):
    return core.create_project("P", source_lang="English", target_lang=target)["project_id"]


def _add(how, pid, tmp_path):
    if how == "manual":
        core.save_project(project_model.set_term(core.load_project(pid), SOURCE, TARGET))
    elif how == "import":
        path = tmp_path / "g.csv"
        path.write_text(f"source,target,status\n{SOURCE},{TARGET},approved\n", "utf-8")
        apply_glossary(path, project_id=pid, apply=True, data_dir=tmp_path / "data")
    else:
        state = core.new_job_state("old.txt")
        state["project_id"] = pid
        state["glossary"] = [dict(_entry(""), source_status="approved")]
        core.save_job_state("job-old", state)
        core.promote_term_to_project("job-old", SOURCE)


@pytest.mark.parametrize("how", ["manual", "import", "promote"])
def test_project_term_reaches_translation_retranslation_and_checks(how, gateway, tmp_path):
    url, seen = gateway
    pid = _project()
    _add(how, pid, tmp_path)
    job_id, state = _run(url, pid)
    assert any(TARGET in text and "harbour clock yesterday" in text
               for text in _translator(seen))
    assert state["glossary_injection_log"][0]["entry_ids"]
    findings = [f for f in state["findings"] if SOURCE in str(f)]
    assert findings, "假模型不用项目译名，合规检查应报出来"
    seen.clear()
    core.retranslate_segments(
        job_id, [0], "自定义中转站", "k", "d0-stub-model", "简体中文",
        glossary=state["glossary"], translator_base_url=url)
    assert any(TARGET in text for text in _translator(seen))


def test_task_term_wins_and_other_direction_is_not_injected(gateway, tmp_path):
    url, seen = gateway
    pid = _project()
    _add("manual", pid, tmp_path)
    _run(url, pid, [dict(_entry("document"), target="任务钟", preferred="任务钟")])
    assert any("任务钟" in text for text in seen)
    assert not any(TARGET in text for text in seen)
    seen.clear()
    other = core.create_project("Q", source_lang="简体中文",
                                target_lang="English")["project_id"]
    core.save_project(project_model.set_term(core.load_project(other), SOURCE, TARGET))
    _run(url, other, name="other")
    assert not any(TARGET in text for text in seen)


def test_book_wide_scopes_conflict_with_each_other():
    state = {"glossary": [
        dict(_entry("project"), id="a", source="harbour clock", preferred="港口时钟"),
        dict(_entry("document"), id="b", source="harbour-clock", preferred="码头钟"),
    ], "pairs": [{"source": "The harbour clock."}]}
    glossary_ops._refresh_duplicate_term_conflicts(state)
    assert [f["type"] for f in state["findings"]] == ["glossary_duplicate_conflict"]


RESIDUE = "那座 harbour clock 敲响了。"


def _old_task(tmp_path, pid):
    """升级前翻完的任务：译文里残留了项目术语的原文。"""
    from folith.qt import adapter as workspace
    config = workspace.EngineConfig(target_lang="简体中文", deliver_epub=False)
    source = tmp_path / "book.txt"
    source.write_text("The harbour clock struck.\\n\\nIt was noon.\\n", "utf-8")
    job_id = workspace.import_documents([source], config)[0].job_id
    state = core.load_job_state(job_id)
    state["project_id"] = pid
    state["glossary"] = [_entry("project")]
    state["paras"] = ["The harbour clock struck.", "It was noon."]
    state["pairs"] = [
        {"source": s, "target": t, "reviewed": True, "segment_uid": f"s{i}"}
        for i, (s, t) in enumerate(zip(state["paras"], (RESIDUE, "正是中午。")))]
    state["p1_done"] = state["p2_done"] = True
    core.save_job_state(job_id, state)
    return job_id, config


def test_delivered_task_stays_delivered(gateway, tmp_path, monkeypatch):
    from folith.qt import adapter as workspace
    from folith.engine import delivery_state
    pid = _project()
    _add("manual", pid, tmp_path)
    job_id, config = _old_task(tmp_path, pid)
    with monkeypatch.context() as old_gate:
        # 按升级前的行为交付：那时项目术语不参与检查。
        old_gate.setattr(terminology.models, "is_book_wide_scope",
                         lambda scope: str(scope or "") in ("", "global", "document"))
        version = workspace.deliver(job_id, config)["version"]
    path = core.job_dir(job_id) / "state.json"
    before = path.read_bytes()

    assert any("harbour clock" in issue
               for issue in workspace.delivery_preview(job_id, config)["issues"])
    assert path.read_bytes() == before
    assert workspace.copy_delivery_assets(job_id, version, tmp_path / "saved")
    with pytest.raises(workspace.AdapterError, match="第 1 段.*harbour clock"):
        workspace.add_delivery_outputs(job_id, ["deliver_epub"], config)
    status = delivery_state.delivery_snapshot_status(job_id)
    assert status["current"] and not status["diverged"]
    assert core.load_job_state(job_id)["delivery_status"] == "final"


def test_blocked_task_is_cleared_by_editing_that_segment(gateway, tmp_path):
    from folith.qt import adapter as workspace
    _url, seen = gateway
    pid = _project()
    _add("manual", pid, tmp_path)
    job_id, config = _old_task(tmp_path, pid)
    preview = workspace.delivery_preview(job_id, config)
    assert not preview["can_deliver"] and not preview["can_accept_risk"]
    assert any("第 1 段" in i and "harbour clock" in i for i in preview["issues"])
    workspace.submit_edit(job_id, 0, "港口时钟敲响了。")
    assert workspace.delivery_preview(job_id, config)["can_deliver"]
    assert seen == []
