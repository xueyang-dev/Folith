"""Frozen acceptance probe. The external runner creates a disposable data root."""
import json
import os
import shutil
from pathlib import Path
from time import perf_counter as now
from contextlib import contextmanager

LANG = "简体中文"


@contextmanager
def scoring(module, backend):
    previous = module.backend
    module.backend = backend
    try:
        yield
    finally:
        module.backend = previous


def run():
    from folith.engine import tm_native
    import core

    root = Path(os.environ["FOLITH_OUTPUT_DIR"])
    core.OUTPUT_DIR = root
    queries = json.loads((root / "queries.json").read_bytes())
    native = tm_native.backend
    if native is None:
        raise RuntimeError("native TM extension missing")
    calls = [0, 0]

    class Checked:
        @staticmethod
        def bounds(*args):
            calls[0] += 1
            return native.bounds(*args)

        class Scorer:
            def __init__(self, *args):
                self.inner = native.Scorer(*args)

            def ratio(self, text):
                calls[1] += 1
                return self.inner.ratio(text)

    with scoring(tm_native, Checked):
        paint = gui(root, queries)
    if not all(calls):
        raise RuntimeError("native scoring path not exercised")
    (root / "result.json").write_text(json.dumps(dict(calls=calls, paint=paint)))


def gui(root, queries):
    import core
    from PySide6.QtCore import QObject, QEvent, QTimer, QEventLoop
    from PySide6.QtWidgets import QApplication
    from folith.qt import adapter, views
    from folith.engine import tm_snapshot, tm_native
    from docx import Document

    app = QApplication([])
    config = adapter.EngineConfig(target_lang=LANG)
    path = root / "probe.docx"
    doc = Document()
    for q in queries:
        doc.add_paragraph(q)
    doc.save(path)
    job = adapter.import_documents([path], config)[0].job_id
    state = core.load_job_state(job)
    state["paras"] = queries
    state["pairs"] = [dict(source=q, target="测试", segment_uid=f"s{i}") for i, q in enumerate(queries)]
    state["p1_done"] = state["p2_done"] = True
    core.save_job_state(job, state)
    dest = core.tm_path(core.tm_project_id(state))
    if dest != core.tm_path(None):
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(core.tm_path(None), dest)
    view = views.WorkbenchView()
    cache = tm_snapshot.TmSnapshotCache()
    view._tm_snapshot = cache
    view.resize(1250, 810)
    box = view.tm_box
    loop = QEventLoop()
    timer = QTimer()
    timer.setSingleShot(True)
    timer.timeout.connect(loop.quit)
    readings = {}
    observed = []

    class Watch(QObject):
        def eventFilter(self, obj, event):
            if (
                event.type() == QEvent.Type.Paint
                and box._matches
                and obj is box._matches[0][0]
                and obj.isVisible()
                and "ready" in readings
                and "paint" not in readings
            ):
                readings["paint"] = now()
                QTimer.singleShot(0, loop, loop.quit)
            return False

    watcher = Watch()
    update = box.set_candidates

    def render(items, **kwargs):
        update(items, **kwargs)
        if items:
            readings["ready"] = now()
            box._matches[0][0].installEventFilter(watcher)

    box.set_candidates = render
    view.show()
    view.load(job, config, adapter.load_state(job), adapter.segment_rows(job), [])
    view.show_page("translate")
    for index in range(len(queries)):
        if index:
            QTimer.singleShot(60, loop, loop.quit)
            loop.exec()
            readings.clear()
            start = now()
            if not view.select_segment(index):
                raise RuntimeError("selection failed")
        timer.start(6000)
        loop.exec()
        timer.stop()
        if "paint" not in readings:
            raise RuntimeError((index, len(box.candidates()), box.isVisible(), cache.stats()))
        if not index:
            ready, paint = [], []
            continue
        if view._tm_request_key[2] != index or not box.candidates():
            raise AssertionError(f"incorrect selection at {index}")
        observed.append((box.candidates(), not box.truncated_label.isHidden()))
        ready.append(1000 * (readings["ready"] - start))
        paint.append(1000 * (readings["paint"] - start))
    view.hide()
    view.deleteLater()
    app.processEvents()
    # Verify after timing, using the same neighboring context as WorkbenchView.
    with scoring(tm_native, None):
        oracle = tm_snapshot.TmSnapshotCache()
        for i, displayed in enumerate(observed, 1):
            expected = oracle.candidates(
                None,
                LANG,
                queries[i],
                previous_source=queries[i - 1],
                next_source=queries[i + 1] if i + 1 < len(queries) else None,
                limit=5,
            )
            if displayed != (list(expected), expected.scan_truncated):
                raise AssertionError(f"card mismatch at {i}")
    return paint
