"""Scanned PDF text-layer quality: body sampling, OCR error rate, user choice.

Synthetic PDFs are built with PyMuPDF so the tests do not depend on a book
fixture.  A scanned page is a full-page raster image with an invisible text
layer over it; the local Tesseract spot-check is skipped only when Tesseract is
not installed.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import pymupdf
import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import core  # noqa: E402
from folith import text_layer_quality as quality  # noqa: E402

LINES = (
    "The morning light fell across the quiet valley and the river moved slowly.",
    "Farmers gathered near the old stone bridge to discuss the coming harvest.",
    "Children carried baskets along the narrow path beside the yellow fields.",
    "A cool wind came down from the hills and stirred the leaves of the trees.",
    "Everyone agreed that the season had been generous and the stores were full.",
)


def _bad_lines(fraction: float = 0.35) -> tuple[str, ...]:
    result = []
    for line in LINES:
        words = []
        for index, word in enumerate(line.split()):
            if len(word) > 3 and (index * 7 + len(word)) % 100 < fraction * 100:
                word = word[0] + "x" + word[2:]
            words.append(word)
        result.append(" ".join(words))
    return tuple(result)


def _text_page(document, lines=LINES, *, fontname: str = "helv",
               render_mode: int = 0) -> None:
    page = document.new_page(width=595, height=842)
    for index, line in enumerate(lines):
        page.insert_text((60, 100 + index * 30), line, fontsize=14,
                         fontname=fontname, render_mode=render_mode)


def _digital_pdf(pages: int = 8, lines=LINES) -> bytes:
    document = pymupdf.open()
    for _ in range(pages):
        _text_page(document, lines)
    data = document.tobytes()
    document.close()
    return data


def _scan_pdf(lines=LINES, *, body_pages: int = 1, blank_cover: bool = False,
              fontname: str = "helv") -> bytes:
    source = pymupdf.open()
    for _ in range(body_pages):
        _text_page(source, LINES, fontname=fontname)
    result = pymupdf.open()
    if blank_cover:
        result.new_page(width=595, height=842)
    for page in source:
        png = page.get_pixmap(dpi=100, alpha=False).tobytes("png")
        scan = result.new_page(width=595, height=842)
        scan.insert_image(scan.rect, stream=png)
        for index, line in enumerate(lines):
            scan.insert_text((60, 100 + index * 30), line, fontsize=14,
                             fontname=fontname, render_mode=3)
    data = result.tobytes()
    source.close()
    result.close()
    return data


def _repeated_scan_pdf(pages: int, lines=LINES, *, sparse_page: int | None = None,
                       blank_cover: bool = False) -> bytes:
    source = pymupdf.open()
    _text_page(source, LINES)
    png = source[0].get_pixmap(dpi=100, alpha=False).tobytes("png")
    source.close()
    result = pymupdf.open()
    if blank_cover:
        result.new_page(width=595, height=842)
    for index in range(pages):
        scan = result.new_page(width=595, height=842)
        scan.insert_image(scan.rect, stream=png)
        page_index = index + (1 if blank_cover else 0)
        if sparse_page is not None and page_index == sparse_page:
            scan.insert_text((60, 100), "Page heading only", fontsize=14,
                             render_mode=3)
            continue
        for line_index, line in enumerate(lines):
            scan.insert_text((60, 100 + line_index * 30), line, fontsize=14,
                             render_mode=3)
    data = result.tobytes()
    result.close()
    return data


def _require_tesseract() -> None:
    if not core._find_tesseract():
        pytest.skip("local Tesseract is not installed")


def test_cover_and_bad_layer_is_not_accepted_after_body_sampling():
    data = _scan_pdf(_bad_lines(), body_pages=11, blank_cover=True)
    report = quality.assess_pdf_text_layer(data, source_language="English")

    sampled = report["sampled_pages"]
    assert 0 not in sampled, "the blank cover must not be sampled"
    assert len(sampled) > 3, "the sampler must cover more than the old three pages"
    assert report["scan_detected"] is True
    assert report["status"] in {"rejected", "uncertain"}, report
    if (report.get("tesseract") or {}).get("available"):
        assert report["status"] == "rejected"
        assert "scan_text_layer_error_rate" in report["reasons"]
        assert report["scan_choice_required"] is False
    else:
        assert report["status"] == "uncertain"
        assert report["scan_choice_required"] is True
        assert report["scan_layer_sample"]


def test_301_page_cover_and_sparse_middle_is_not_accepted():
    """The reported shape: empty cover, sparse middle page, dense bad body."""
    data = _repeated_scan_pdf(300, _bad_lines(), sparse_page=150,
                              blank_cover=True)
    report = quality.assess_pdf_text_layer(data, source_language="English")
    assert report["sampled_pages"] == [2, 31, 61, 91, 121, 151, 181, 211, 241,
                                       271]
    assert 0 not in report["sampled_pages"]
    assert report["status"] in {"rejected", "uncertain"}, report
    if (report.get("tesseract") or {}).get("available"):
        assert report["status"] == "rejected"
        assert report["tesseract"]["wer"] >= quality.TESSERACT_WER_THRESHOLD
    else:
        assert report["status"] == "uncertain"
        assert report["scan_choice_required"] is True


def test_good_digital_pdf_stays_on_the_native_text_path(monkeypatch):
    data = _digital_pdf()
    report = quality.assess_pdf_text_layer(data, source_language="English")
    assert report["status"] == "accepted", report
    assert report["scan_detected"] is False
    assert report["scan_choice_required"] is False
    assert "tesseract" not in report
    assert len(report["sampled_pages"]) > 3

    calls = []
    monkeypatch.setattr(
        core, "_ocr_pdf_text_with_warnings",
        lambda *args, **kwargs: calls.append("ocr") or ("", [], {}))
    _paragraphs, _warnings, extraction = core.extract_document_paragraphs_with_report(
        "digital.pdf", data, ocr_backend="tesseract", ocr_mode="auto",
        source_language="English")
    assert extraction["ocr_trigger"] == "text_layer_accepted"
    assert extraction["ocr_used"] is False
    assert calls == []


def test_core_records_the_scan_choice_and_samples(monkeypatch):
    monkeypatch.setattr(core, "_find_tesseract", lambda: "")
    data = _scan_pdf(body_pages=2)
    _paragraphs, warnings, extraction = core.extract_document_paragraphs_with_report(
        "scan.pdf", data, ocr_backend="tesseract", ocr_mode="auto",
        source_language="English")
    assert extraction["pdf_text_layer_quality"] == "uncertain"
    assert extraction["ocr_trigger"] == "text_layer_uncertain"
    assert any("重新识别" in warning for warning in warnings)
    scan = extraction["pdf_text_layer_scan"]
    assert scan["scan_choice_required"] is True
    assert scan["layer_sample"]


def test_good_scanned_layer_is_confirmed_by_tesseract():
    _require_tesseract()
    report = quality.assess_pdf_text_layer(
        _scan_pdf(body_pages=2), source_language="English")
    assert report["scan_detected"] is True
    assert report["status"] == "accepted", report
    assert report["scan_choice_required"] is False
    tesseract = report["tesseract"]
    assert tesseract["available"] is True
    assert tesseract["wer"] <= quality.TESSERACT_WER_ACCEPT
    assert tesseract["compared_pages"]


def test_missing_tesseract_degrades_to_an_explicit_choice(monkeypatch):
    monkeypatch.setattr(core, "_find_tesseract", lambda: "")
    report = quality.assess_pdf_text_layer(
        _scan_pdf(body_pages=2), source_language="English")
    assert report["status"] == "uncertain"
    assert report["scan_choice_required"] is True
    assert report["tesseract"]["available"] is False
    assert report["tesseract"]["reason"] == "not_installed"
    assert report["scan_layer_sample"]
    assert report["scan_ocr_sample"] == ""
    summary = quality.scan_summary(report)
    assert summary["scan_choice_required"] is True
    assert summary["layer_sample"] == report["scan_layer_sample"]


def test_non_latin_scan_skips_tesseract_and_still_asks_when_uncertain(monkeypatch):
    called = []

    def forbidden(*args, **kwargs):
        called.append(True)
        raise AssertionError("Tesseract must not run for a non-Latin layer")

    monkeypatch.setattr(quality, "_compare_with_tesseract", forbidden)
    long_lines = (
        "这是一个干净的扫描文字层，用于检查非拉丁文字不会调用本机英文识别。",
        "每一页都有足够的中文正文，因此文本层本身的字符检查应当通过。",
        "第二行继续说明扫描页上的文字识别结果与原始页面内容保持一致。",
    )
    accepted = quality.assess_pdf_text_layer(
        _scan_pdf(long_lines, body_pages=2, fontname="china-s"),
        source_language="简体中文")
    assert accepted["status"] == "accepted", accepted
    assert accepted["scan_detected"] is True
    assert "tesseract" not in accepted
    assert called == []

    short_lines = ("扫描页中文文字太少，字符中位数不足，因此质量判断不确定。",)
    uncertain = quality.assess_pdf_text_layer(
        _scan_pdf(short_lines, body_pages=2, fontname="china-s"),
        source_language="简体中文")
    assert uncertain["status"] == "uncertain"
    assert uncertain["scan_choice_required"] is True
    assert uncertain["scan_layer_sample"]
    assert uncertain["scan_ocr_sample"] == ""
    assert called == []


def test_very_short_files_are_handled():
    single = quality.assess_pdf_text_layer(
        _digital_pdf(pages=1), source_language="English")
    assert single["status"] == "accepted"
    assert single["sampled_pages"] == [0]

    blank = pymupdf.open()
    blank.new_page(width=595, height=842)
    blank_bytes = blank.tobytes()
    blank.close()
    empty = quality.assess_pdf_text_layer(blank_bytes, source_language="English")
    assert empty["status"] == "absent"
    assert empty["sampled_pages"] == []

    two = quality.assess_pdf_text_layer(
        _scan_pdf(body_pages=1, blank_cover=True), source_language="English")
    assert two["status"] != "absent"
    assert 0 not in two["sampled_pages"]


def test_300_page_timing_bound():
    data = _digital_pdf(pages=300)
    started = time.perf_counter()
    report = quality.assess_pdf_text_layer(data, source_language="English")
    elapsed = time.perf_counter() - started
    assert report["status"] == "accepted"
    assert len(report["sampled_pages"]) == quality.BODY_SAMPLE_PAGES
    assert elapsed < 3.0, f"assessment took {elapsed:.2f}s on 300 pages"


def test_300_page_scan_timing_bound():
    _require_tesseract()
    data = _repeated_scan_pdf(300)
    started = time.perf_counter()
    report = quality.assess_pdf_text_layer(data, source_language="English")
    elapsed = time.perf_counter() - started
    assert report["scan_detected"] is True
    assert report["status"] == "accepted", report
    assert (report.get("tesseract") or {}).get("available") is True
    assert elapsed < 3.0, f"scanned assessment took {elapsed:.2f}s on 300 pages"
