"""「试译对比」页：先盲选再揭晓，离开后的结果丢弃，不写项目（#1223）。"""
from __future__ import annotations

import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
pytest.importorskip("PySide6")

from folith.application import style_trial  # noqa: E402
from tests.qt_learned_style_panel_test import _add, _open, _wait, app, page, project  # noqa: E402,F401

STYLED, PLAIN = "“走吧。”他说。", "“走吧！”他喊道。"
TRIAL = style_trial.Trial("“Let's go,” he said.", STYLED, PLAIN, "", (
    {"key": "zh.say.high", "title": "引导词以“说”为主", "styled": [[6, 7]], "plain": [], "gap": 1.0},))


@pytest.fixture()
def opened(app, page, project, tmp_path):  # noqa: F811
    _add(project, tmp_path)
    _open(app, page, project, {"tasks": [{"job_id": "j1", "name": "海港来信"}]})
    return page


def _texts(trial):
    return [version.text.text() for version in trial.versions]


def test_the_answer_is_hidden_until_a_choice(app, opened, monkeypatch):  # noqa: F811
    seen = []
    monkeypatch.setattr(style_trial, "run", lambda *args: seen.append(args) or TRIAL)
    opened.trial_button.click()
    trial = opened.trial
    assert opened.stack.currentWidget() is trial and opened.head.isHidden()
    assert not trial.run_button.isEnabled()
    trial.source_edit.setPlainText("x" * (style_trial.MAX_SOURCE_CHARS + 1))
    assert not trial.run_button.isEnabled()
    trial.source_edit.setPlainText(TRIAL.source)
    trial.run_button.click()
    assert not trial.run_button.isEnabled()                    # 译的时候不能再点一次
    _wait(app, lambda: trial.stack.currentWidget() is trial.result_page)
    assert len(seen) == 1 and seen[0][1:] == (TRIAL.source, None, "")
    for version in trial.versions:
        assert not version.role.fullText() and version.chosen.isHidden() and not version.button.isHidden()
    assert trial.outcome.isHidden() and "background-color" not in "".join(_texts(trial))

    trial.show_trial(TRIAL, styled_first=False)
    trial.versions[1].button.click()
    assert [version.role.fullText() for version in trial.versions] == ["仅用自定规则", "使用学到的文风"]
    assert trial.versions[0].chosen.isHidden() and not trial.versions[1].chosen.isHidden()
    assert "background-color" in _texts(trial)[1] and "background-color" not in _texts(trial)[0]
    trial.again_button.click()
    assert trial.outcome.isHidden() and not trial.versions[0].role.fullText()
    trial.vote_buttons["same"].click()
    assert "差不多" in trial.outcome_title.text() and trial.versions[1].chosen.isHidden()


def test_the_order_is_random(app, opened):  # noqa: F811
    opened.open_trial()
    orders = set()
    for _ in range(60):
        opened.trial.show_trial(TRIAL)
        orders.add(opened.trial.styled_first)
    assert orders == {True, False}


def test_leaving_drops_a_late_result_and_an_error_keeps_the_text(app, opened, monkeypatch):  # noqa: F811
    gate = threading.Event()

    def slow(*_args):
        gate.wait(5)
        return TRIAL
    monkeypatch.setattr(style_trial, "run", slow)
    opened.open_trial()
    trial = opened.trial
    trial.source_edit.setPlainText(TRIAL.source)
    trial.start()
    trial.back_button.click()
    assert opened.stack.currentWidget() is opened.main and not opened.head.isHidden()
    gate.set()
    trial._runner.wait_for_done()
    app.processEvents()
    assert trial.trial is None and opened.stack.currentWidget() is opened.main

    def broken(*_args):
        raise ValueError("请先填写 API Key。")
    monkeypatch.setattr(style_trial, "run", broken)
    opened.open_trial()
    trial.start()
    _wait(app, lambda: not trial.problem.isHidden())
    assert "API Key" in trial.problem.text() and trial.source_edit.toPlainText() == TRIAL.source
    assert trial.run_button.isEnabled()


def test_one_trait_alone_and_back_to_its_evidence(app, opened, monkeypatch):  # noqa: F811
    seen = []
    monkeypatch.setattr(style_trial, "run", lambda *args: seen.append(args) or TRIAL)
    opened.pick("zh.say.high")
    opened.detail.trial_button.click()
    trial = opened.trial
    assert "说" in trial.intro.text()
    trial.source_edit.setPlainText(TRIAL.source)
    trial.start()
    _wait(app, lambda: trial.trial is not None)
    assert seen[0][3] == "zh.say.high"
    trial.show_trial(TRIAL, styled_first=True)
    trial.choose("a")
    assert trial.versions[0].role.fullText() == "用了这条特点"
    chip = trial.chip_row.itemAt(0).widget()
    chip.click()
    assert opened.stack.currentWidget() is opened.main and opened._selected == "zh.say.high"


def test_passages_come_from_the_chosen_task(app, opened, monkeypatch):  # noqa: F811
    from folith.qt.style_trial_panel import PassageDialog

    monkeypatch.setattr(style_trial, "task_passages", lambda job: {"name": f"《{job}》", "passages": ["A long passage."]})
    opened.open_trial()
    trial = opened.trial
    dialog = PassageDialog(trial._tasks, trial._runner, trial)
    dialog.show()
    dialog._load()
    _wait(app, lambda: dialog.list.count())
    dialog.list.setCurrentRow(0)
    assert dialog.use.isEnabled() and dialog.passage() == "A long passage."
    trial.use_passage(dialog.passage(), dialog.name)
    dialog.close()
    assert trial.subtitle.fullText() == "《j1》"
    trial.source_edit.setPlainText("Something else entirely.")
    assert trial.subtitle.fullText() == ""
