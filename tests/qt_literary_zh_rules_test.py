"""文学风格英译中规则：准备面板规则说明与界面语言。"""
from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from folith import style_profile  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


@pytest.fixture()
def panel(qapp, tmp_path, monkeypatch):
    monkeypatch.setenv("FOLITH_QT_SETTINGS_DIR", str(tmp_path / "settings"))
    from folith.qt.setup_panel import TaskSetupPanel

    panel = TaskSetupPanel()
    panel.resize(1100, 1200)
    panel.show()
    qapp.processEvents()
    yield panel
    panel.close()


def _set_source(panel, value: str) -> None:
    index = panel.source_box.findData(value)
    if index < 0:
        panel.source_box.addItem(value or "自动识别", value)
        index = panel.source_box.findData(value)
    panel.source_box.setCurrentIndex(index)


def test_rule_note_shows_only_for_literary_english_to_simplified_chinese(panel, qapp):
    from folith.qt import i18n

    i18n.set_language("zh-CN")
    panel.style_section.button.setChecked(True)
    panel.target_box.setEditText("简体中文")
    _set_source(panel, "English")
    panel._pick_style_card("literary")
    qapp.processEvents()

    assert not panel.style_rules_note.isHidden()
    note = panel.style_rules_note.text()
    assert style_profile.LITERARY_ZH_HEADING in note
    assert all(rule in note for rule in style_profile.LITERARY_ZH_RULES)
    payload_rules = panel.payload()["style_rules"]
    assert style_profile.LITERARY_ZH_BLOCK in payload_rules
    assert all(rule in payload_rules for rule in style_profile.LITERARY_ZH_RULES)

    # User custom rules remain after the 5 rules.
    panel.style_custom.setText("保持冷峻克制的叙事语气")
    assert panel.payload()["style_rules"].index(style_profile.LITERARY_ZH_RULES[-1]) \
        < panel.payload()["style_rules"].index("保持冷峻克制的叙事语气")

    panel.target_box.setEditText("繁體中文")
    qapp.processEvents()
    assert panel.style_rules_note.isHidden()
    assert style_profile.LITERARY_ZH_BLOCK not in panel.payload()["style_rules"]

    panel.target_box.setEditText("简体中文")
    _set_source(panel, "Japanese")
    panel._style_changed()
    qapp.processEvents()
    assert panel.style_rules_note.isHidden()
    assert style_profile.LITERARY_ZH_BLOCK not in panel.payload()["style_rules"]

    _set_source(panel, "English")
    panel.style_box.setCurrentIndex(panel.style_box.findData("academic"))
    qapp.processEvents()
    assert panel.style_rules_note.isHidden()
    assert style_profile.LITERARY_ZH_BLOCK not in panel.payload()["style_rules"]


def test_rule_note_uses_the_selected_interface_language(panel, qapp):
    from folith.qt import i18n

    panel.style_section.button.setChecked(True)
    panel.target_box.setEditText("简体中文")
    _set_source(panel, "English")
    panel._pick_style_card("literary")
    try:
        i18n.set_language("en")
        panel._sync_style_rules_note()
        qapp.processEvents()
        note = panel.style_rules_note.text()
        assert "Additional rules for translating into Chinese:" in note
        assert "1. When long attributive phrases" in note
        assert style_profile.LITERARY_ZH_HEADING not in note
    finally:
        i18n.set_language("zh-CN")
        panel._sync_style_rules_note()
