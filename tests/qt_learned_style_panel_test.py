"""项目「风格」页：首次使用、资料、特点列表、改写、添加与删除窗口（#1223）。"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("FOLITH_QT_NONINTERACTIVE", "1")

pytest.importorskip("PySide6")

import core  # noqa: E402
from folith.application import learned_style_ops as ops  # noqa: E402

BOOK = ("“灯还亮着。”她说。\n\n他推开门，走到窗前，看了一眼海面，又把灯芯拨亮了些。\n\n"
        "“明早再来吧，那时雾就散了。”船长说。\n\n老人坐下来，点上烟，半天没有开口。\n\n") * 40


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


@pytest.fixture()
def project(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path / "data")
    return core.create_project("小说", source_lang="English", target_lang="简体中文")["project_id"]


def _wait(app, condition, seconds=10.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        if condition():
            return
        time.sleep(0.01)
    raise AssertionError("timed out")


def _add(project, tmp_path, name="旧译.txt", text=BOOK):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    ops.add_sources(project, [ops.inspect_file(project, str(path))])


@pytest.fixture()
def page(app, project):
    from folith.qt.learned_style_panel import LearnedStylePage
    from folith.qt.style_guide_panel import StyleGuidePanel

    widget = LearnedStylePage(StyleGuidePanel())
    widget.resize(900, 640)
    widget.show()
    yield widget
    widget._runner.wait_for_done() if hasattr(widget._runner, "wait_for_done") else None
    widget.clear_project()
    widget.hide()
    widget.deleteLater()


def _open(app, page, project, detail=None):
    page.apply_project(project, detail or {})
    _wait(app, lambda: page._loaded)


def _trait(project, key):
    return next(t for t in ops.view(project)["traits"] if t["key"] == key)


def test_first_use_until_there_is_material_and_rules_stay_reachable(app, page, project, tmp_path):
    _open(app, page, project, {"style_guide": {"register": "正式", "banned_words": []}})
    assert page.stack.currentWidget() is page.first_use
    assert page.head.isHidden() and "1" in page.rules_link.text()
    page.rules_link.click()
    assert page.stack.currentWidget() is page.main and page.guide.isVisible()
    assert page.detail.isHidden()
    page.show_tab("traits")
    _add(project, tmp_path)
    page.reload()
    _wait(app, lambda: page.trait_rows)
    assert page.stack.currentWidget() is page.main and page.detail.isVisible()
    assert [card.source["name"] for card in page.source_cards] == ["旧译"]


def test_ticking_a_trait_and_a_source_is_saved(app, page, project, tmp_path):
    _add(project, tmp_path)
    _open(app, page, project)
    key = page.trait_rows[0].key
    page.trait_rows[0].check.click()
    _wait(app, lambda: not page.trait_rows[0].check.isChecked() and page.trait_rows[0].value.text() == "已停用")
    assert _trait(project, key)["enabled"] is False
    page.source_cards[0].check.click()
    _wait(app, lambda: not page.trait_rows)
    assert page.bodies.currentWidget() is page.nothing and page.detail.isHidden()


def test_switch_pauses_but_sources_can_still_be_removed(app, page, project, tmp_path):
    _add(project, tmp_path)
    _open(app, page, project)
    page.switch.click()
    _wait(app, lambda: "已暂停" in page.switch_hint.text())
    assert ops.view(project)["enabled"] is False
    card = page.source_cards[0]
    assert not card.check.isEnabled() and card.more.isEnabled()


def test_rewrite_save_restore_and_guard_against_losing_text(app, page, project, tmp_path):
    _add(project, tmp_path)
    _open(app, page, project)
    first, second = page.trait_rows[0].key, page.trait_rows[1].key
    notes = []
    page.messageRequested.connect(notes.append)
    page.detail.edit_button.click()
    page.detail.editor.setPlainText("一律用“说”。")
    assert page.has_unsaved_changes()
    page.pick(second)
    page.search.setText("没有这个词")
    assert page.detail.trait["key"] == first and notes
    assert page.detail.editor.toPlainText() == "一律用“说”。"
    page.search.clear()
    page.detail.save_button.click()
    _wait(app, lambda: page.detail.trait["rewritten"])
    assert _trait(project, first)["requirement"] == "一律用“说”。"
    assert not page.has_unsaved_changes() and page.detail.reset_button.isVisible()
    page.detail.reset_button.click()
    _wait(app, lambda: not page.detail.trait["rewritten"])
    assert _trait(project, first)["rewritten"] is False


def test_filter_search_and_examples(app, page, project, tmp_path):
    _add(project, tmp_path)
    _open(app, page, project)
    everything = len(page.trait_rows)
    page.search.setText("说")
    assert 0 < len(page.trait_rows) < everything
    page.search.clear()
    page.set_filter("off")
    assert not page.trait_rows
    page.set_filter("all")
    page.pick("zh.say.high")
    _wait(app, lambda: page.detail.quotes.count() > 0)
    before = page.detail.quotes.count()
    page.detail.all_button.click()
    _wait(app, lambda: page.detail.quotes.count() > before)


def test_late_result_of_another_project_is_ignored(app, page, project, tmp_path):
    _add(project, tmp_path)
    other = core.create_project("另一个", source_lang="English", target_lang="简体中文")["project_id"]
    page.apply_project(project, {})
    page.apply_project(other, {})
    _wait(app, lambda: page._loaded)
    for _ in range(20):
        app.processEvents()
        time.sleep(0.01)
    assert page.stack.currentWidget() is page.first_use and not page.source_cards


def test_add_dialog_selects_usable_files_and_explains_the_rest(app, project, tmp_path):
    from folith.qt.learned_style_dialogs import AddSourcesDialog

    good, short = tmp_path / "旧译.txt", tmp_path / "短.txt"
    good.write_text(BOOK, encoding="utf-8")
    short.write_text("太短了。", encoding="utf-8")
    dialog = AddSourcesDialog([ops.inspect_file(project, str(p)) for p in (good, short)])
    assert [c.name for c in dialog.selected()] == ["旧译"]
    assert not dialog.checks[1].isEnabled() and "1" in dialog.add_button.text()
    dialog.checks[0].click()
    assert not dialog.add_button.isEnabled()


def test_remove_dialog_offers_keeping_the_file(app):
    from folith.qt.learned_style_dialogs import RemoveSourceDialog

    dialog = RemoveSourceDialog("旧译", ["少用“被”字句"], in_use=True)
    dialog.keep_button.click()
    assert dialog.only_disable and not dialog.accepted_by_user
    dialog = RemoveSourceDialog("旧译", [], in_use=False)
    assert dialog.keep_button is None
    dialog.yes_button.click()
    assert dialog.accepted_by_user and not dialog.only_disable


def test_excerpt_escapes_text_and_keeps_the_hit():
    from folith.qt import learned_style_text as wording

    text = "<b>" + "前" * 200 + "她说" + "后" * 200
    shown = wording.excerpt(text, 204, 205)
    assert "<b>" not in shown and ">说</span>" in shown and shown.startswith("…") and shown.endswith("…")
    assert wording.excerpt("<i>她说。", 4, 5).startswith("&lt;i&gt;她")
