"""Qt's own translations: text-field context menus follow the interface language."""
from __future__ import annotations

import os
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["FOLITH_QT_NONINTERACTIVE"] = "1"

pytest.importorskip("PySide6")
from PySide6.QtWidgets import QApplication, QLineEdit  # noqa: E402

from folith.qt import i18n, qt_translator  # noqa: E402

LABELS = {
    "zh-CN": "剪切",
    "en": "Cut",
    "es": "Cortar",
    "ru": "Вырезать",
    "ar": "قصّ",
    "fr": "Couper",
    "de": "Ausschneiden",
}


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def restore(app):
    yield
    i18n.set_language("zh-CN")
    qt_translator.install(app, "zh-CN")


def _menu_labels() -> list[str]:
    edit = QLineEdit()
    edit.setText("sample")
    menu = edit.createStandardContextMenu()
    return [action.text().replace("&", "").split("\t")[0]
            for action in menu.actions() if action.text()]


def test_every_interface_language_loads_its_qtbase_catalog(app):
    for code in LABELS:
        i18n.set_language(code)
        assert qt_translator.translation_file(code) is not None, code
        assert qt_translator.install(app, code) is True, code
        labels = _menu_labels()
        assert any(LABELS[code] in label for label in labels), (code, labels)


def test_switching_language_replaces_the_previous_translator(app):
    assert qt_translator.install(app, "zh-CN")
    assert any("剪切" in label for label in _menu_labels())
    assert qt_translator.install(app, "de")
    labels = _menu_labels()
    assert any("Ausschneiden" in label for label in labels)
    assert not any("剪切" in label for label in labels)
    assert len(qt_translator.installed_translators()) == 1


def test_missing_qt_catalog_falls_back_without_an_old_translator(app, tmp_path, monkeypatch):
    assert qt_translator.install(app, "zh-CN")
    with monkeypatch.context() as patch:
        patch.setattr(qt_translator, "_translation_dirs", lambda: (tmp_path,))
        assert qt_translator.install(app, "fr") is False
    assert not qt_translator.installed_translators()
    labels = _menu_labels()
    assert any("Cut" in label for label in labels)
    assert not any("剪切" in label for label in labels)


def test_install_runs_inside_the_gc_pause_guard(app, monkeypatch):
    calls = []
    real = qt_translator.gc_paused

    @contextmanager
    def spy():
        calls.append(True)
        with real():
            yield

    monkeypatch.setattr(qt_translator, "gc_paused", spy)
    assert qt_translator.install(app, "de")
    assert calls


def test_frozen_build_bundles_all_qtbase_catalogs():
    spec = (ROOT / "packaging" / "folith-qt.spec").read_text(encoding="utf-8")
    assert "qtbase_" in spec
    assert "folith/resources/qt-translations" in spec
    assert "QLibraryInfo" in spec
    for locale in qt_translator.QT_LOCALES.values():
        assert f'"{locale}"' in spec, locale
