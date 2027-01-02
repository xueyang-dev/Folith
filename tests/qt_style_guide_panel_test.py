"""Qt project page: style-guide tab, editing, import/export signals, 7 locales (#477)."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("FOLITH_QT_NONINTERACTIVE", "1")

pytest.importorskip("PySide6")

from tests.qt_delivery_supplement_test import env  # noqa: E402,F401  (fixture)


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def test_panel_roundtrips_every_field(app):
    from folith.qt.style_guide_panel import StyleGuidePanel

    panel = StyleGuidePanel()
    guide = {
        "register": "正式", "person": "第三人称", "punctuation": "全角",
        "numbers_units": "千分位", "citation": "APA",
        "banned_words": ["进行", "一个"], "free_notes": "作者原注。",
    }
    panel.load(guide)
    assert {key: panel.guide()[key] for key in guide} == guide


def test_panel_emits_save_import_and_export_signals(app):
    from folith.qt.style_guide_panel import StyleGuidePanel

    panel = StyleGuidePanel()
    saved, imported, exported = [], [], []
    panel.saveRequested.connect(saved.append)
    panel.importRequested.connect(imported.append)
    panel.exportRequested.connect(lambda: exported.append(True))
    panel.register_edit.setText("正式")
    panel.save_button.click()
    panel.import_md_button.click()
    panel.import_docx_button.click()
    panel.export_button.click()
    assert saved and saved[0]["register"] == "正式"
    assert imported == ["markdown", "docx"]
    assert exported == [True]


def test_form_opens_for_a_field_and_stays_open_with_unsaved_text(app):
    from folith.qt.style_guide_panel import StyleGuidePanel

    panel = StyleGuidePanel()
    panel.load({"register": "正式"})
    assert panel.guide_host.isHidden()
    panel.edit_guide("punctuation")
    assert not panel.guide_host.isHidden()
    panel.punctuation_edit.setText("全角")
    panel.close_button.click()
    assert not panel.guide_host.isHidden() and not panel.warning.isHidden()
    panel.discard_unsaved_changes()
    assert panel.guide_host.isHidden() and panel.punctuation_edit.text() == ""
    panel.set_warning("有无法识别的内容")      # 导入留下的提醒要看得见
    assert not panel.guide_host.isHidden()


def test_panel_labels_follow_the_ui_language(app):
    from folith.qt import i18n
    from folith.qt.style_guide_panel import StyleGuidePanel

    previous = i18n.language()
    try:
        i18n.set_language("en")
        panel = StyleGuidePanel()
        assert panel.save_button.text() == "Save style guide"
        assert panel.import_md_button.text() == "Import Markdown"
        assert panel.export_button.text() == "Export Markdown"
    finally:
        i18n.set_language(previous)


def test_project_page_exposes_the_style_tab_and_saves(env, app):  # noqa: F811
    from folith import project_style_assets as style_assets
    from folith.qt.projects_view import ProjectsView
    from tests.project_language_fixture import build

    adapter, core = env["adapter"], env["core"]
    ids = build(core)
    project_id = ids["device"]
    style_assets.save(project_id, {
        "register": "正式", "banned_words": ["进行"],
    })
    view = ProjectsView()
    view.apply_overview(adapter.projects_overview())
    view._selected = project_id
    view.apply_detail(adapter.project_detail(project_id))
    assert view.tab_bar.button("style") is not None
    view.tab_bar.button("style").click()
    assert view.pages.currentWidget() is view.page_learned_style
    assert view.page_learned_style.guide is view.page_style
    assert view.page_style.register_edit.text() == "正式"
    assert view.page_style.banned_edit.toPlainText() == "进行"

    reloaded = []
    view.reloadRequested.connect(lambda: reloaded.append(True))
    view.page_style.register_edit.setText("正式、克制")
    view.page_style.save_button.click()
    assert style_assets.load(project_id)["register"] == "正式、克制"
    assert reloaded == [True]


def test_unsorted_page_has_no_style_tab(env, app):  # noqa: F811
    from folith.qt.projects_view import ProjectsView
    from tests.project_language_fixture import build

    adapter, core = env["adapter"], env["core"]
    build(core)
    view = ProjectsView()
    view.apply_overview(adapter.projects_overview())
    view._selected = "unsorted"
    view.apply_detail(adapter.unsorted_detail())
    assert view.tab_bar.button("style") is None
