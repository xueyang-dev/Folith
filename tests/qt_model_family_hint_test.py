"""#473: the same-family review hint widget (Qt, offscreen)."""

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from folith import model_family  # noqa: E402
from folith.qt import i18n  # noqa: E402


def _app():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def _same_family_payload():
    return model_family.review_family_hint(
        {"provider": "DeepSeek", "model": "deepseek-v4.1-flash"},
        {"provider": "DeepSeek", "model": "deepseek-chat"},
        [{"provider": "Qwen", "model": "qwen-max", "label": "Qwen connection",
          "base_url": ""}])


def test_widget_shows_family_and_suggestion_and_hides_for_unknown():
    _app()
    from folith.qt.model_family_hint import ReviewFamilyHint

    from PySide6.QtWidgets import QWidget
    container = QWidget()
    hint = ReviewFamilyHint(container)
    hint.set_hint(_same_family_payload())
    assert not hint.isHidden()
    assert "DeepSeek" in hint.text()
    assert "qwen-max" in hint.text()
    assert "不阻断" in hint.toolTip()

    hint.set_hint(model_family.review_family_hint(
        {"provider": "Custom", "model": "house-model"},
        {"provider": "Custom", "model": "house-model"}))
    assert hint.isHidden()


def test_widget_explains_when_no_cross_family_model_is_configured():
    _app()
    from folith.qt.model_family_hint import ReviewFamilyHint

    from PySide6.QtWidgets import QWidget
    container = QWidget()
    hint = ReviewFamilyHint(container)
    hint.set_hint(model_family.review_family_hint(
        {"provider": "DeepSeek", "model": "deepseek-v4.1-flash"},
        {"provider": "DeepSeek", "model": "deepseek-chat"},
        [{"provider": "DeepSeek", "model": "deepseek-chat", "label": "DeepSeek"}]))
    assert "没有其他家族" in hint.text()


def test_widget_uses_the_locale_catalog():
    _app()
    from folith.qt.model_family_hint import ReviewFamilyHint

    i18n._catalog.cache_clear()
    i18n.set_language("en")
    try:
        from PySide6.QtWidgets import QWidget
        container = QWidget()
        hint = ReviewFamilyHint(container)
        hint.set_hint(_same_family_payload())
        assert "family" in hint.text()
        assert "Qwen connection" in hint.text()
        assert "does not block" in hint.toolTip()
    finally:
        i18n.set_language("zh-CN")
        i18n._catalog.cache_clear()


def _family_config():
    from folith.qt.engine_config import EngineConfig
    return EngineConfig(
        provider="DeepSeek", model="deepseek-v4.1-flash",
        connections=[
            {"id": "ds", "provider": "DeepSeek", "model": "deepseek-v4.1-flash",
             "models": ["deepseek-chat"], "name": "DeepSeek"},
            {"id": "q", "provider": "Qwen", "model": "qwen-max",
             "models": ["qwen-plus"], "name": "Qwen"},
        ],
        connection_roles={"translation": "ds", "reviewer": ""},
        connection_models={"translation": "deepseek-v4.1-flash"},
    )


def test_settings_page_shows_and_clears_the_hint_with_the_role_selection():
    _app()
    from folith.qt import dialogs
    from folith.qt.workers import TaskRunner

    dialog = dialogs.EngineDialog(_family_config(), TaskRunner())
    hint = dialog.connection_library.review_family_hint
    assert not hint.isHidden()
    assert "DeepSeek" in hint.text()
    assert "qwen-max" in hint.text()

    selector = dialog.connection_library.selectors["reviewer"]
    selector.setCurrentIndex(selector.findData("q"))
    assert hint.isHidden()


def test_preparation_page_embeds_the_same_hint():
    _app()
    from folith.qt.setup_panel import TaskSetupPanel

    panel = TaskSetupPanel()
    panel.set_review_family_hint(_family_config())
    assert not panel.review_family_hint.isHidden()
    assert "DeepSeek" in panel.review_family_hint.text()
    assert "qwen-max" in panel.review_family_hint.text()
