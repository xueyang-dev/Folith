"""Thin lazy-import proxies used to keep heavy SDKs/parsers off the startup path.

The proxies resolve the real module (or a named attribute of it) on first use
and then cache it.  They exist so call sites written against the old eager
imports (``fitz.open``, ``pd.DataFrame``, ``Document()``, ...) keep working
verbatim while the import itself happens on first real use. (#659)

Assigning to the module-level name still replaces the proxy, so monkeypatch
seams remain usable.
"""
from __future__ import annotations

import importlib
from typing import Any


class LazyModule:
    """Module proxy: resolves ``importlib.import_module(name)`` on first use."""

    __slots__ = ("_module_name", "_resolved")

    def __init__(self, module_name: str):
        object.__setattr__(self, "_module_name", module_name)
        object.__setattr__(self, "_resolved", None)

    def _module(self):
        module = object.__getattribute__(self, "_resolved")
        if module is None:
            module = importlib.import_module(object.__getattribute__(self, "_module_name"))
            object.__setattr__(self, "_resolved", module)
        return module

    def __getattr__(self, name: str) -> Any:
        return getattr(self._module(), name)

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(self._module(), name, value)

    def __repr__(self) -> str:
        return f"<LazyModule {object.__getattribute__(self, '_module_name')!r}>"


class LazyAttribute(LazyModule):
    """Callable/attribute proxy for ``module.attr`` (e.g. ``docx.Document``)."""

    __slots__ = ("_attr_name",)

    def __init__(self, module_name: str, attr_name: str):
        super().__init__(module_name)
        object.__setattr__(self, "_attr_name", attr_name)

    def _target(self):
        return getattr(self._module(), object.__getattribute__(self, "_attr_name"))

    def __getattr__(self, name: str) -> Any:
        return getattr(self._target(), name)

    def __call__(self, *args, **kwargs):
        return self._target()(*args, **kwargs)

    def __repr__(self) -> str:
        module = object.__getattribute__(self, "_module_name")
        attr = object.__getattribute__(self, "_attr_name")
        return f"<LazyAttribute {module}.{attr}>"
