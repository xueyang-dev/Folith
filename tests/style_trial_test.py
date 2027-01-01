"""试译对比：两版只差文风，不写任何东西（#1223）。"""
from __future__ import annotations

import json
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import core  # noqa: E402
from folith.application import learned_style_ops as ops, style_rule_ops as rules, style_trial  # noqa: E402
from folith.learned_style import prompt  # noqa: E402

BOOK = ("“灯还亮着，海上起雾了。”她说。\n\n他推开门，走到窗前，看了一眼海面，又把灯芯拨亮了些。\n\n"
        "“明早再来吧，那时雾就散了。”船长说。\n\n老人坐下来，点上烟，半天没有开口。\n\n") * 40


class Config:
    provider, model, api_key, style_rules, reasoning_effort = "DeepSeek", "m", "k", "", ""
    problem = ""

    def connection_problem(self):
        return self.problem

    def translator_base_url(self):
        return ""


@pytest.fixture()
def pid(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path / "data")
    project = core.create_project("小说", source_lang="English", target_lang="简体中文")["project_id"]
    book = tmp_path / "旧译.txt"
    book.write_text(BOOK, encoding="utf-8")
    ops.add_sources(project, [ops.inspect_file(project, str(book))])
    return project


@pytest.fixture()
def calls(monkeypatch):
    seen, lock = [], threading.Lock()

    def fake(_provider, _key, _model, system, user, **_kwargs):
        with lock:
            seen.append(system)
        return json.dumps(["“走吧。”他说。" if prompt.HEADER in system else "“走吧！”他喊道。"], ensure_ascii=False)
    monkeypatch.setattr(core, "call_llm", fake)
    return seen


def test_the_two_versions_differ_only_in_the_learned_style(pid, calls):
    rules.add_rule(pid, "长辈称“您”。")
    before = {p: p.read_bytes() for p in core.OUTPUT_DIR.rglob("*.json")}
    trial = style_trial.run(pid, "“Let's go,” he said.", Config())
    assert trial.styled == "“走吧。”他说。" and trial.plain == "“走吧！”他喊道。"
    styled, plain = sorted(calls, key=lambda text: prompt.HEADER not in text)
    assert prompt.REFERENCE_HEADER in styled and prompt.REFERENCE_HEADER not in plain
    assert prompt.HEADER not in plain and all("长辈称“您”" in text for text in calls)
    assert all("补充规则" in text for text in calls)          # 小说资料：和新任务一样用小说的写法
    assert {p: p.read_bytes() for p in core.OUTPUT_DIR.rglob("*.json")} == before
    say = next(d for d in trial.differences if d["key"] == "zh.say.high")
    assert [trial.styled[a:b] for a, b in say["styled"]] == ["说"] and say["plain"] == []


def test_one_trait_alone_keeps_the_other_traits_in_both(pid, calls):
    rows = {t["key"]: t for t in ops.view(pid)["traits"]}
    ops.set_trait(pid, "zh.say.high", enabled=False)
    style_trial.run(pid, "“Let's go,” he said.", Config(), "zh.say.high")
    say = rows["zh.say.high"]["requirement"]
    assert sum(say in text for text in calls) == 1
    others = [t["requirement"] for t in rows.values() if t["key"] != "zh.say.high"]
    assert others and all(text in call for text in others for call in calls)


def test_refusals_come_before_any_request(pid, calls):
    config = Config()
    config.problem = "请先连接模型。"
    for source, setup, match in (("x", config, "连接模型"), ("  \n", Config(), "选一段"), ("x" * 2001, Config(), "2,000")):
        with pytest.raises(ValueError, match=match):
            style_trial.run(pid, source, setup)
    for trait in ops.view(pid)["traits"]:
        ops.set_trait(pid, trait["key"], enabled=False)
    with pytest.raises(ValueError, match="没有启用"):
        style_trial.run(pid, "Hello there.", Config())
    assert calls == []


def test_differences_ignore_changes_against_the_requirement(pid):
    rows = ops.view(pid)["traits"]
    worse = style_trial.differences("“走！”他喊道。", "“走。”他说。", rows, "简体中文", "fiction")
    assert not {"zh.say.high", "any.exclamations.low"} & {d["key"] for d in worse}


def test_passages_come_from_segments_or_the_parsed_text(pid):
    state = core.new_job_state("书.docx")
    state.update(project_id=pid, paras=["short", "A long enough paragraph to try."])
    core.save_job_state("job", state)
    assert style_trial.task_passages("job") == {"name": "书.docx", "passages": ["A long enough paragraph to try."]}
