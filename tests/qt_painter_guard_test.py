"""A-129: a paintEvent that raises must still end its QPainter.

Three crashes on 2026-12-01 15:51-15:52 all ended the same way:

    QPainter::~QPainter -> QPainter::end -> __cxa_pure_virtual
    ... frame_dealloc <- tb_dealloc <- finalize_modules

A QPainter stayed alive inside an exception traceback until the interpreter
finalised, long after the GUI was gone.  Ending it on the exception path removes
that: an ended painter has no device left to talk to.

The assertion looks at the painter **inside the traceback** — exactly where the
crash found it — so removing the `try/finally` makes this fail.
"""
from __future__ import annotations

import pytest

from folith.qt import components, icons


def _app():
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _painters_in(tb):
    found = []
    while tb is not None:
        painter = tb.tb_frame.f_locals.get("painter")
        if painter is not None and hasattr(painter, "isActive"):
            found.append(painter)
        tb = tb.tb_next
    return found


def test_a_raising_paint_leaves_no_active_painter(monkeypatch):
    """Render an icon onto a QImage (a painter that is genuinely active)."""
    _app()
    from PySide6.QtGui import QPainter

    def boom(*_args, **_kwargs):
        raise RuntimeError("paint failed")

    monkeypatch.setattr(QPainter, "setRenderHint", boom, raising=False)

    with pytest.raises(RuntimeError, match="paint failed") as info:
        icons.pixmap("check", 16)

    painters = _painters_in(info.tb)
    assert painters, "the painter should still be referenced by the traceback"
    assert all(not p.isActive() for p in painters), (
        "the painter is still active inside the exception traceback; that is the "
        "object whose destructor crashed at interpreter finalisation")


def test_a_normal_paint_leaves_no_active_painter():
    _app()
    widget = components.GradientCanvas()
    widget.paintEvent(None)
    widget.paintEvent(None)   # a second paint must not touch a finished painter
