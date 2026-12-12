"""#831: split base-page caching from highlight drawing and measure the sync paths.

The base raster is keyed by source signature/page/DPI only; highlights are
composed over it.  Page count and cold segment location leave the GUI thread,
the current page returns before neighbour warmup, and stale results are dropped.
"""
from __future__ import annotations

import os
import sys
import threading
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
from folith.qt import adapter  # noqa: E402

JOB = "pdfcache8310001"
TEXT = "The quick brown fox jumps over the lazy dog near the river bank."


def _pdf(pages: int = 2, *, rotation: int = 0, crop=None) -> bytes:
    doc = fitz.open()
    for page_number in range(pages):
        page = doc.new_page(width=400, height=600)
        page.insert_text((50, 100), TEXT, fontsize=12)
        if rotation:
            page.set_rotation(rotation)
        if crop is not None:
            page.set_cropbox(fitz.Rect(*crop))
    data = doc.tobytes()
    doc.close()
    return data


@pytest.fixture()
def pdf_job(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    pdf_preview.clear_preview_caches()
    state = core.new_job_state("cache.pdf")
    state.update(p1_done=True, p2_done=True, paras=[TEXT, TEXT],
                 pairs=[{"source": TEXT, "target": "敏捷的棕色狐狸。"},
                        {"source": TEXT, "target": "敏捷的棕色狐狸。"}])
    core.save_job_state(JOB, state)
    core.save_source(JOB, _pdf(3))
    yield JOB
    pdf_preview.clear_preview_caches()


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def test_base_cache_key_ignores_highlight_rectangles(pdf_job):
    base = pdf_preview.render_pdf_page_image(pdf_job, 0, dpi=100)
    after_base = dict(pdf_preview._IMAGE_CACHE_METRICS)
    highlighted = pdf_preview.render_pdf_page_image(
        pdf_job, 0, highlight_rects=[[60, 85, 400, 110]], dpi=100)
    assert highlighted == base, "高亮变化不能重新渲染底图"
    assert pdf_preview._IMAGE_CACHE_METRICS["misses"] == after_base["misses"]
    assert len(pdf_preview._IMAGE_CACHE) == 1
    key = next(iter(pdf_preview._IMAGE_CACHE))
    assert key[0] == pdf_job and key[2] == 0 and key[3] == 100
    assert pdf_preview.source_signature(pdf_job) in key


def test_display_rects_follow_page_rotation_and_crop(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    for rotation in (0, 90, 180, 270):
        job = f"rotation{rotation}"
        core.save_source(job, _pdf(1, rotation=rotation))
        doc = fitz.open(stream=_pdf(1, rotation=rotation), filetype="pdf")
        page = doc[0]
        rect = page.search_for(TEXT)[0]
        expected = rect * page.rotation_matrix
        got = pdf_preview.display_rects([list(rect)], rotation,
                                        page.rect.width, page.rect.height)[0]
        assert got == pytest.approx([expected.x0, expected.y0, expected.x1,
                                     expected.y1], abs=0.02)
        doc.close()

    job = "cropped"
    core.save_source(job, _pdf(1, crop=(20, 20, 398, 580)))
    doc = fitz.open(stream=_pdf(1, crop=(20, 20, 398, 580)), filetype="pdf")
    page = doc[0]
    rect = page.search_for(TEXT)[0]
    expected = rect  # crop-relative search coordinates are already display space
    got = pdf_preview.display_rects([list(rect)], 0,
                                    page.rect.width, page.rect.height)[0]
    assert got == pytest.approx([expected.x0, expected.y0, expected.x1,
                                 expected.y1], abs=0.02)
    doc.close()


def test_panel_composes_highlights_without_rendering_the_base_again(qapp, pdf_job):
    from folith.qt.pdf_panel import PdfPanel

    panel = PdfPanel()
    panel.show()
    panel.load(pdf_job)
    assert panel.wait_for_idle()
    base = panel.image.pixmap().toImage()
    misses = pdf_preview._IMAGE_CACHE_METRICS["misses"]
    panel.goto(0, [[60, 85, 400, 110]])
    assert panel.wait_for_idle()
    highlighted = panel.image.pixmap().toImage()
    assert highlighted != base, "高亮必须叠加在显示图上"
    assert pdf_preview._IMAGE_CACHE_METRICS["misses"] == misses, "底图应命中缓存"
    # A pixel inside the rectangle is warm yellow in the composed image.
    x = int((60 + 300 * 0.25) * (highlighted.width() / 400.0))
    y = int((85 + 25 * 0.25) * (highlighted.height() / 600.0))
    colour = highlighted.pixelColor(x, y)
    base_colour = base.pixelColor(x, y)
    assert colour != base_colour, "选中位置必须叠上高亮色"
    assert colour.red() >= colour.green() > colour.blue(), colour
    panel.close()
    panel.deleteLater()


def test_reimport_invalidates_page_count_and_base_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    job = "reimport831"
    core.save_source(job, _pdf(2))
    assert pdf_preview.get_pdf_page_count(job) == 2
    first = pdf_preview.render_pdf_page_image(job, 1, dpi=72)
    assert first
    signature = pdf_preview.source_signature(job)
    core.save_source(job, _pdf(4))
    assert pdf_preview.source_signature(job) != signature
    assert pdf_preview.get_pdf_page_count(job) == 4, "重新导入后页数必须失效"
    assert pdf_preview.render_pdf_page_image(job, 3, dpi=72), "新源的第 4 页可渲染"


def test_page_count_and_locate_run_off_the_gui_thread(qapp, pdf_job, monkeypatch):
    from PySide6.QtCore import QThread
    from folith.qt.pdf_panel import PdfPanel

    main_thread = qapp.thread()
    seen = []

    real_count = adapter.pdf_page_count
    real_locate = adapter.segment_pdf_location

    def counting(job_id):
        seen.append(("count", QThread.currentThread() is main_thread))
        return real_count(job_id)

    def locating(*args, **kwargs):
        seen.append(("locate", QThread.currentThread() is main_thread))
        return real_locate(*args, **kwargs)

    monkeypatch.setattr(adapter, "pdf_page_count", counting)
    monkeypatch.setattr(adapter, "segment_pdf_location", locating)
    panel = PdfPanel()
    panel.show()
    panel.load(pdf_job)
    assert panel.wait_for_idle()
    panel.locate(0)
    assert panel.wait_for_idle()
    assert seen and all(off_gui is False for _kind, off_gui in seen), seen
    panel.close()
    panel.deleteLater()


def test_manual_page_turn_drops_a_pending_locate(qapp, pdf_job, monkeypatch):
    from folith.qt.pdf_panel import PdfPanel

    panel = PdfPanel()
    panel.show()
    panel.load(pdf_job)
    assert panel.wait_for_idle()
    entered, release = threading.Event(), threading.Event()
    real = adapter.segment_pdf_location

    def slow(*args, **kwargs):
        entered.set()
        assert release.wait(10)
        return real(*args, **kwargs)

    monkeypatch.setattr(adapter, "segment_pdf_location", slow)
    panel.set_segment(0)
    panel.locate(0)
    assert entered.wait(5)
    panel.goto(2)  # user turns the page while the cold locate is still running
    release.set()
    time.sleep(0.2)
    assert panel.wait_for_idle()
    assert panel.current_page() == 2, "迟到的定位不能把用户翻回去"
    panel.close()
    panel.deleteLater()


def test_switching_job_drops_the_old_page_count(qapp, tmp_path, monkeypatch):
    from folith.qt.pdf_panel import PdfPanel

    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    first, second = "countslow831a", "countslow831b"
    core.save_source(first, _pdf(2))
    core.save_source(second, _pdf(5))
    entered, release = threading.Event(), threading.Event()
    real = adapter.pdf_page_count

    def slow(job_id):
        if job_id == first:
            entered.set()
            assert release.wait(10)
        return real(job_id)

    monkeypatch.setattr(adapter, "pdf_page_count", slow)
    panel = PdfPanel()
    panel.show()
    panel.load(first)
    assert entered.wait(5)
    panel.load(second)
    release.set()
    assert panel.wait_for_idle()
    assert panel.job_id == second and panel._pages == 5
    panel.close()
    panel.deleteLater()


def test_current_page_renders_before_neighbour_prewarm(qapp, pdf_job, monkeypatch):
    from folith.qt.pdf_panel import PdfPanel

    calls = []
    real = adapter.pdf_page_render

    def recording(job_id, page, dpi=150):
        calls.append(int(page))
        return real(job_id, page, dpi=dpi)

    monkeypatch.setattr(adapter, "pdf_page_render", recording)
    panel = PdfPanel()
    panel.show()
    panel.load(pdf_job)
    assert panel.wait_for_idle()
    assert calls and calls[0] == 0, f"当前页必须先回：{calls}"
    # Neighbours are warmed on the low-priority pool, after the current page.
    assert panel._warm_pool is not panel._pool
    panel.close()
    panel.deleteLater()


def test_panel_composes_highlights_on_a_rotated_page(qapp, tmp_path, monkeypatch):
    """A /Rotate 90 page: the highlight follows the rotated raster, not page space."""
    from folith.qt.pdf_panel import PdfPanel

    monkeypatch.setattr(core, "OUTPUT_DIR", tmp_path)
    pdf_preview.clear_preview_caches()
    job = "rotatedpanel831"
    core.save_source(job, _pdf(1, rotation=90))
    state = core.new_job_state("rotated.pdf")
    state.update(p1_done=True, p2_done=True, paras=[TEXT],
                 pairs=[{"source": TEXT, "target": "翻译"}])
    core.save_job_state(job, state)
    panel = PdfPanel()
    panel.show()
    panel.load(job)
    assert panel.wait_for_idle()
    assert panel._geometry and panel._geometry[2] == 90
    panel.set_segment(0)
    panel.locate(0)
    assert panel.wait_for_idle()
    assert panel._rects, "旋转页仍应有行级高亮矩形"
    width, height, rotation = panel._geometry
    box = pdf_preview.display_rects(panel._rects, rotation, width, height)[0]
    image = panel.image.pixmap().toImage()
    scale = image.width() / width
    x = int(((box[0] + box[2]) / 2) * scale)
    y = int(((box[1] + box[3]) / 2) * scale)
    colour = image.pixelColor(x, y)
    assert colour.red() >= colour.green() > colour.blue(), colour
    panel.close()
    panel.deleteLater()
    pdf_preview.clear_preview_caches()
