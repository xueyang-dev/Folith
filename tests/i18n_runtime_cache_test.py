"""Runtime template cache must not fail when a test swaps the catalog."""
from __future__ import annotations

import folith.qt.i18n as i18n


def test_tr_dynamic_ignores_cached_templates_absent_from_the_live_catalog(monkeypatch):
    real = i18n._catalog("qt", "en")
    i18n._sorted_placeholder_templates("en", real)  # populate the per-language cache
    monkeypatch.setattr(i18n, "_catalog", lambda kind, code: {"hello": "Hello"} if kind == "qt" else {})
    monkeypatch.setattr(i18n, "_state", {"code": "en"})
    # A long runtime template is not in the fake catalog; the stale cache must
    # not raise KeyError.
    assert i18n.tr_dynamic("将把全部 {v0} 段发送给审校模型") == "将把全部 {v0} 段发送给审校模型"
