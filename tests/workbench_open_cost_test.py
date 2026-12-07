"""#454: the three hotspots must stay off the GUI-thread open path.

Each test fails if the fix is reverted:

* the whole-document word count runs *inside* ``WorkbenchView.load`` again;
* the delivery preview (which fingerprints every finding) runs inside ``load``;
* hiding the floating editor is allowed to re-enter the row pipeline through the
  focus change.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["FOLITH_QT_NONINTERACTIVE"] = "1"

import pytest  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

pytest.importorskip("PySide6")

import core  # noqa: E402
from folith import word_count as word_count_module  # noqa: E402
from folith.qt import adapter, style, views  # noqa: E402


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    from PySide6.QtWidgets import QApplication

    output = tmp_path_factory.mktemp("open-cost")
    core.OUTPUT_DIR = output
    application = QApplication.instance() or QApplication([])
    style.apply_theme(application, "light")
    return application


def _state(segments: int = 400) -> dict:
    state = core.new_job_state("archive.txt")
    state.update(p1_done=True, p2_done=True)
    state["paras"] = [f"The illustrated archive contains page {index}."
                      for index in range(segments)]
    state["pairs"] = [{"source": source, "target": f"档案第 {index} 页",
                       "segment_uid": f"s{index}"}
                      for index, source in enumerate(state["paras"])]
    return state


def _open(app, state: dict, job_id: str = "open-cost"):
    """Persist once and hand back the *persisted* state (the revision moves)."""
    core.save_job_state(job_id, state)
    state = core.load_job_state(job_id)
    view = views.WorkbenchView()
    view.resize(1200, 800)
    view.show()
    app.processEvents()
    rows = adapter.segment_rows(job_id, state)
    return view, rows, state, job_id


def test_the_word_count_is_not_built_inside_open(app, monkeypatch):
    JOB = "open-cost-word"
    state = _state()
    view, rows, state, job_id = _open(app, state, JOB)
    calls = []
    original = word_count_module.document_count
    monkeypatch.setattr(word_count_module, "document_count",
                        lambda all_rows: calls.append(len(all_rows)) or original(all_rows))
    try:
        view.load(job_id, adapter.EngineConfig(target_lang="简体中文"),
                  state, rows, [])
        assert calls == [], "整份字数统计又回到打开路径里了"
        app.processEvents()
        assert calls, "延迟统计没有跑，底栏字数永远不更新"
        assert view._word_count is not None
    finally:
        view.close()


def test_the_delivery_preview_is_not_built_inside_open(app, monkeypatch):
    JOB = "open-cost-delivery"
    state = _state()
    view, rows, state, job_id = _open(app, state, JOB)
    calls = []
    original = adapter.delivery_preview
    monkeypatch.setattr(adapter, "delivery_preview",
                        lambda job_id, config=None, **kwargs:
                        calls.append(job_id) or original(job_id, config, **kwargs))
    try:
        view.load(job_id, adapter.EngineConfig(target_lang="简体中文"),
                  state, rows, [])
        assert calls == [], "交付预检（含逐条指纹）又同步跑在打开路径里了"
        app.processEvents()
        assert calls, "延迟的交付预检没有跑，交付页会是空的"
    finally:
        view.close()


def test_hiding_the_editor_never_re_enters_the_row_pipeline(app):
    JOB = "open-cost-hide"
    state = _state()
    view, rows, state, job_id = _open(app, state, JOB)
    selected = []
    original = view._row_selected
    view._row_selected = lambda position, **kwargs: (
        selected.append(position), original(position, **kwargs))[1]
    try:
        view.load(job_id, adapter.EngineConfig(target_lang="简体中文"),
                  state, rows, [])
        app.processEvents()
        selected.clear()
        view.target_edit.setFocus()
        app.processEvents()
        view._hide_inline_editor()
        app.processEvents()
        assert selected == [], f"hide_all 又重入了一次行长渲染：{selected}"
    finally:
        view.close()
