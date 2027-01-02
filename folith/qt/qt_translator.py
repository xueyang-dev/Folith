"""Load Qt's own translations for standard controls (text-field context menus…).

Folith translates its interface through the JSON catalogs, but QLineEdit's
right-click menu (Undo, Cut, Copy, Paste…) is built by Qt and only localised
when a ``qtbase`` QTranslator is installed.  The matching file is loaded once
at startup and re-installed whenever the interface language changes; a
language Qt ships no file for simply keeps Qt's built-in strings.
"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QLibraryInfo, QTranslator

from folith.desktop.paths import resource_path

from .gc_pause import gc_paused
from . import i18n

#: Interface language code → Qt catalog suffix (Qt uses underscores).
QT_LOCALES = {
    "zh-CN": "zh_CN",
    "en": "en",
    "es": "es",
    "ru": "ru",
    "ar": "ar",
    "fr": "fr",
    "de": "de",
}
BUNDLE_DIR = ("folith", "resources", "qt-translations")

#: Keep Python references alive: Qt does not own Python wrappers.
_translators: list[QTranslator] = []
_installed: tuple[str, str] | None = None


def qt_locale(code: str) -> str:
    code = str(code or "").strip()
    return QT_LOCALES.get(code, code.replace("-", "_"))


def _translation_dirs() -> tuple[Path, ...]:
    roots = [resource_path(*BUNDLE_DIR),
             Path(QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath))]
    return tuple(dict.fromkeys(roots))


def translation_file(code: str) -> Path | None:
    """The ``qtbase_*.qm`` for *code*, or ``None`` when Qt has no file for it."""
    locale = qt_locale(code)
    if not locale:
        return None
    name = f"qtbase_{locale}.qm"
    for directory in _translation_dirs():
        candidate = directory / name
        if candidate.is_file():
            return candidate
    return None


def install(app=None, code: str | None = None) -> bool:
    """Replace any previous Qt translator with *code*'s; return whether loaded.

    Qt emits events across the widget tree while translators change, the same
    way styles do, so the change runs inside :func:`gc_paused`.
    """
    from PySide6.QtWidgets import QApplication

    app = app if app is not None else QApplication.instance()
    if app is None:
        return False
    language = i18n.normalize(code if code is not None else i18n.language())
    path = translation_file(language)
    with gc_paused():
        for old in _translators:
            app.removeTranslator(old)
        _translators.clear()
        global _installed
        _installed = (language, str(path) if path is not None else "")
        if path is None:
            return False
        translator = QTranslator(app)
        if not translator.load(str(path)):
            return False
        app.installTranslator(translator)
        _translators.append(translator)
    return True


def installed() -> tuple[str, str] | None:
    """``(language, path)`` of the last attempt; tests and diagnostics read it."""
    return _installed


def installed_translators() -> tuple[QTranslator, ...]:
    return tuple(_translators)
