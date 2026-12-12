"""Reproducible measurement for #831 (PDF preview cache / cold paths).

This is the committed version of the probe used in the PR body: build a
synthetic multi-page PDF in a temporary data directory, then print and bound
the four steps that mattered.  Timing assertions are deliberately generous
(CI machines vary); the deterministic cache counters carry the real contract.
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["FOLITH_QT_NONINTERACTIVE"] = "1"

pytest.importorskip("PySide6")
fitz = pytest.importorskip("fitz")

import core  # noqa: E402
from folith import pdf_preview  # noqa: E402

PAGES = 120
JOB = "pdfperf831"
TEXT = "Unique sentence {page}-{line} stays on page {page} for the preview probe."


def _build_pdf(tmp_path) -> None:
    doc = fitz.open()
    for page_number in range(PAGES):
        page = doc.new_page(width=595, height=842)
        page.insert_text((60, 80), f"Chapter {page_number // 20} page {page_number}",
                         fontsize=11)
        for line in range(6):
            page.insert_text((60, 130 + line * 26),
                             TEXT.format(page=page_number, line=line), fontsize=11)
    core.save_source(JOB, doc.tobytes())
    doc.close()
    state = core.new_job_state("perf.pdf")
    state["paras"] = [TEXT.format(page=i, line=3) for i in range(PAGES)]
    state["pairs"] = [{"source": p, "target": f"T{i}"}
                      for i, p in enumerate(state["paras"])]
    core.save_job_state(JOB, state)


def _ms(start: float) -> float:
    return (time.perf_counter() - start) * 1000


def test_pdf_preview_steps_are_bounded_and_measurable(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    pdf_preview.clear_preview_caches()
    _build_pdf(tmp_path)
    assert pdf_preview.get_pdf_page_count(JOB) == PAGES

    from PySide6.QtWidgets import QApplication
    from folith.qt.pdf_panel import PdfPanel

    app = QApplication.instance() or QApplication([])
    panel = PdfPanel()
    panel.show()
    app.processEvents()

    # 1) load only enqueues the page count; it must return immediately.
    start = time.perf_counter()
    panel.load(JOB)
    enqueue_ms = _ms(start)
    assert enqueue_ms < 100, f"panel.load blocked the GUI for {enqueue_ms:.1f} ms"
    assert panel.wait_for_idle()

    # 2) first base image is cached; changing only the highlight does not re-render.
    misses_after_first = pdf_preview._IMAGE_CACHE_METRICS["misses"]
    show_times = []
    real_show = panel._show_render

    def timed_show(result):
        before = time.perf_counter()
        real_show(result)
        show_times.append(_ms(before))

    monkeypatch.setattr(panel, "_show_render", timed_show)
    start = time.perf_counter()
    panel.goto(0, [[60, 70, 400, 90]])
    highlight_enqueue_ms = _ms(start)
    assert panel.wait_for_idle()
    assert pdf_preview._IMAGE_CACHE_METRICS["misses"] == misses_after_first, \
        "changing the highlight must hit the base cache"
    assert highlight_enqueue_ms < 50

    # 3) a cold locate is enqueued quickly and completes on the meta pool.
    start = time.perf_counter()
    panel.locate(PAGES - 1)
    locate_enqueue_ms = _ms(start)
    assert locate_enqueue_ms < 100, f"locate blocked the GUI for {locate_enqueue_ms:.1f} ms"
    assert panel.wait_for_idle()
    assert panel.current_page() == PAGES - 1

    print(f"PDF831 pages={PAGES} load_enqueue={enqueue_ms:.2f}ms "
          f"highlight_enqueue={highlight_enqueue_ms:.2f}ms "
          f"locate_enqueue={locate_enqueue_ms:.2f}ms "
          f"show_render_max={max(show_times or [0]):.2f}ms "
          f"image_cache={len(pdf_preview._IMAGE_CACHE)} "
          f"bytes={pdf_preview._IMAGE_CACHE_BYTES}")
    panel.close()
    panel.deleteLater()
    pdf_preview.clear_preview_caches()
