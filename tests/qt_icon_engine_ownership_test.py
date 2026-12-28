"""Themed icons survive garbage collection inside a reference cycle.

``QIcon(python_engine)`` makes the engine a child of the Python wrapper. When the
cycle collector clears that wrapper, PySide frees the engine and the QIcon frees
it again: heap corruption that shows up at exit on Windows.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_SCRIPT = """
import gc, sys
sys.path.insert(0, sys.argv[1])
gc.disable()
from PySide6.QtWidgets import QApplication
app = QApplication([])
from folith.qt import icons, language_picker
class Holder:
    pass
for make in (lambda: icons.icon("x"), lambda: language_picker._badge("English")):
    for _ in range(300):
        icon = make()
        holder = Holder()
        holder.me = holder
        holder.icon = icon
        del holder, icon
    gc.collect()
print("SURVIVED", flush=True)
"""


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def test_icon_wrappers_do_not_own_their_python_engine(app):
    import shiboken6

    from folith.qt import icons, language_picker

    for icon in (icons.icon("x"), language_picker._badge("English")):
        assert not icon.isNull()
        assert "children" not in shiboken6.dump(icon)
        assert not icon.pixmap(22, 22).isNull()


def test_icons_in_a_reference_cycle_can_be_collected():
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", MallocScribble="1",
               MallocPreScribble="1", MALLOC_PERTURB_="85")
    done = subprocess.run([sys.executable, "-c", _SCRIPT, str(ROOT)], cwd=str(ROOT),
                          env=env, capture_output=True, text=True, encoding="utf-8",
                          timeout=120, check=False)
    assert done.returncode == 0 and "SURVIVED" in done.stdout, (done.returncode, done.stderr[-2000:])
