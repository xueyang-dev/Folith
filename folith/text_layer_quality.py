"""PDF text-layer quality gate for the ingestion contract.

Why this exists
---------------
The ingestion path used to accept a text layer whenever PyMuPDF returned *any*
non-empty text (``paragraph_count > 0``).  The 1882 *علم الدين* scan proves that
assumption wrong: its Internet Archive text layer stores Arabic words in a
broken order (``فيرلا يف ةماقالل اهانزكذ`` for ``الريف في للقمامة ذكرناها``-like
text), so 59 mangled paragraphs were treated as the source and the (now fixed)
Arabic OCR chain was never reached.

This module answers a different question from "is there text?": **is the text
layer usable?**  It is a *quality* gate, not language identification: the
declared source language is an input, never an output, and no page or document
is ever re-labelled.

Sampling spreads up to ten body pages across the document, skipping obvious
covers and blanks.  For scanned documents with a Latin-script layer, a bounded
local Tesseract spot-check compares the embedded layer against a fresh reading
of the same pages; an unavailable comparison, or another script, degrades
cleanly to an explicit user choice when the layer is still uncertain.

Why the earlier signals missed a bad Latin scan layer: printable/control ratios
and density were all normal, the Arabic order checks do not apply, and the old
first/middle/last sample was skewed by an empty cover into a sparse "uncertain"
verdict which automatic mode treated as usable.  Body sampling removes that
skew, and the Tesseract word-error rate gives Latin scans a real error signal.
"""
from __future__ import annotations

import os
import re
import time
import unicodedata
from typing import Any, Dict, List, Optional, Sequence

from .textual import normalize_language

TEXT_LAYER_QUALITY_VERSION = 3

#: score >= ACCEPT and no hard reason -> accepted
ACCEPT_THRESHOLD = 0.70
#: score <= REJECT or any hard reason -> rejected
REJECT_THRESHOLD = 0.45
#: a usable layer needs at least this many characters on a median sampled page
MIN_MEDIAN_CHARS = 40
MIN_TOTAL_CHARS = 20

#: Order evidence is only meaningful once the sample really is Arabic script.
#: Measured on the routing benchmark: every clean Arabic sample reports
#: arabic_ratio >= 0.87, so this floor never excludes a usable Arabic layer,
#: while a Latin document (ratio 0.0) can never be judged by Arabic rules.
ARABIC_SCRIPT_MIN_LETTERS = 40
ARABIC_SCRIPT_MIN_RATIO = 0.5

#: Reversal is only declared when the script was *inferred* from the text.  Both
#: a floor on the number of mirrored dictionary words and a wide ratio are
#: required, because a two-word sample can reach an infinite ratio by accident.
#: Measured separation on the benchmark: clean Arabic tops out at 2 mirrored
#: words and a ratio of 0.05; the degraded scans start at 25 mirrored words and
#: a ratio of 8.33.
REVERSAL_MIN_HITS = 8
REVERSAL_MIN_RATIO = 2.5

#: The second, independent reversal signal: a line whose Arabic words run
#: left-to-right in the content stream is stored in visual order.  Measured on
#: the benchmark, clean Arabic reports 0 such lines on all 22 sampled pages and
#: the degraded scans report 12-19 with a ratio of 1.0, so it keeps its own
#: thresholds and does not depend on the dictionary evidence above.
VISUAL_ORDER_MIN_RATIO = 0.6
VISUAL_ORDER_MIN_LINES = 2

ARABIC_RANGES = (
    (0x0600, 0x06FF), (0x0750, 0x077F), (0x08A0, 0x08FF),
    (0xFB50, 0xFDFF), (0xFE70, 0xFEFF),
)
PRESENTATION_FORM_RANGES = ((0xFB50, 0xFDFF), (0xFE70, 0xFEFF))

#: Very common Arabic words.  A correctly extracted layer contains them in this
#: form; a character-reversed layer contains their mirror image instead.
_ARABIC_COMMON_WORDS = {
    "من", "في", "على", "الى", "إلى", "التي", "الذي", "هذا", "هذه", "ما", "لا",
    "ان", "أن", "إن", "كان", "بين", "عن", "مع", "كل", "هو", "هي", "ثم", "قد",
    "ولا", "اذا", "إذا", "عند", "غير", "بعد", "قبل", "حتى", "لكن", "او", "أو",
    "يا", "قال", "عليه", "عليها", "منه", "فيه", "بها", "ذلك", "تلك", "الا",
    "إلا", "هؤلاء", "هناك", "هنا", "ايضا", "أيضا", "به", "له", "لها",
}
_ARABIC_SCRIPT_LANGUAGES = {
    "arabic", "ara", "ar", "العربية", "arab", "modern standard arabic",
    "persian", "farsi", "fas", "fa", "فارسی", "urdu", "urd", "ur", "اردو",
    "pashto", "pus", "ps", "uyghur", "ug", "sindhi", "sd", "kurdish", "ckb",
    "per", "uig", "snd", "阿拉伯语", "现代标准阿拉伯语", "波斯语", "乌尔都语",
    "普什图语", "پښتو", "维吾尔语", "ئۇيغۇرچە",
}
_WORD_STRIP = ".,!?;:\"'()[]{}«»…،؛؟۔\u200f\u200e\u0640"

# ── Scan-detection / body-sampling constants ─────────────────────────────
#: Spread up to this many body pages evenly across the document.
BODY_SAMPLE_PAGES = 10
#: Skip the first N pages when the document is long enough; covers and title
#: pages are almost always blank and skew the quality score down.
COVER_SKIP_PAGES = 2
#: Pages with fewer characters than this are considered blank and replaced
#: when possible.
BLANK_PAGE_MIN_CHARS = 5
#: When at least this fraction of the sampled pages are full-page scan images,
#: the document is treated as a scanned book for the extra quality checks.
SCAN_FRACTION_THRESHOLD = 0.5
#: Only a file scanned (almost) throughout may have its whole layer rejected for a
#: bad scan reading; in a mixed file that would throw the good native pages away.
SCAN_REJECT_FRACTION = 0.8
#: Minimum Latin-letter population before the Tesseract comparison applies.
LATIN_MIN_LETTERS = 20
LATIN_MIN_RATIO = 0.5
#: Word error rate at or below this confirms a trustworthy scan layer.
TESSERACT_WER_ACCEPT = 0.06
#: Word error rate at or above this rejects the embedded scan layer.
TESSERACT_WER_THRESHOLD = 0.25
#: Bound the spot-check: at most this many pages within the shared time budget.
TESSERACT_MAX_PAGES = 2
TESSERACT_DPI = 150
TESSERACT_COMPARE_BUDGET_SECONDS = 2.0
TESSERACT_MIN_TOKENS = 5
SAMPLE_EXCERPT_CHARS = 180


def is_arabic_script_language(source_language: Any) -> bool:
    """Whether the declared language uses the Arabic script (never a guess)."""
    label = normalize_language(source_language)
    if not label:
        return False
    if label in _ARABIC_SCRIPT_LANGUAGES:
        return True
    parts = label.replace("_", "-").split("-")
    scripts = [part for part in parts[1:] if len(part) == 4 and part.isalpha()]
    if scripts:
        return scripts[0] == "arab"
    return parts[0] in _ARABIC_SCRIPT_LANGUAGES


def _in_ranges(char: str, ranges) -> bool:
    code = ord(char)
    return any(start <= code <= end for start, end in ranges)


def _is_arabic_letter(char: str) -> bool:
    return _in_ranges(char, ARABIC_RANGES)


def _is_latin_letter(char: str) -> bool:
    if not char.isalpha():
        return False
    try:
        return "LATIN" in unicodedata.name(char)
    except ValueError:
        return False


def _strip_token(token: str) -> str:
    # NFKC folds Arabic presentation forms (U+FE70..) to their base letters so
    # the order heuristics work on glyph-encoded layers too.
    folded = unicodedata.normalize("NFKC", str(token or ""))
    return folded.strip(_WORD_STRIP).strip()


def _arabic_order_evidence(tokens: Sequence[str]) -> Dict[str, Any]:
    """Detect character- and word-order reversal from the text itself.

    Two independent, dictionary-light signals:

    * **common-word mirroring** — a correctly extracted layer contains ``من`` /
      ``في`` / ``على``; a character-reversed layer contains ``نم`` / ``يف`` /
      ``ىلع`` instead.
    * **definite-article asymmetry** — ``ال`` is overwhelmingly a word *prefix*
      in Arabic.  A layer where ``ال`` is overwhelmingly a *suffix* is reversed.
    """
    forward_hits = reverse_hits = article_start = article_end = 0
    for raw in tokens:
        token = _strip_token(raw)
        if len(token) < 2 or not any(_is_arabic_letter(c) for c in token):
            continue
        if token in _ARABIC_COMMON_WORDS:
            forward_hits += 1
        elif token[::-1] in _ARABIC_COMMON_WORDS:
            reverse_hits += 1
        if len(token) > 3:
            if token.startswith("ال"):
                article_start += 1
            if token.endswith("ال"):
                article_end += 1
    total = forward_hits + reverse_hits
    common_score = (reverse_hits / total) if total else 0.0
    article_total = article_start + article_end
    article_score = (article_end / article_total) if article_total else 0.0
    return {
        "common_words_forward": forward_hits,
        "common_words_reversed": reverse_hits,
        "article_prefix": article_start,
        "article_suffix": article_end,
        "common_word_reversal_score": round(common_score, 4),
        "article_reversal_score": round(article_score, 4),
        "reversal_evidence_count": reverse_hits + article_end,
    }


def _reversal_mode(order: Dict[str, Any], *, declared: bool) -> Optional[str]:
    """Decide whether the order evidence is decisive, and on what grounds.

    Two evidence levels, one verdict.  When the caller *declared* an Arabic-script
    language we already know what to expect, so a sample whose common words are
    mostly mirrored is enough.  When the script was *inferred* from the text
    itself we have no such prior and demand both a floor on the number of
    mirrored dictionary words and a wide ratio — a two-word sample must never
    reject a layer just because its ratio is infinite.

    Returns the mode name, or ``None`` when the evidence is not decisive.
    """
    reversed_hits = int(order.get("common_words_reversed") or 0)
    forward_hits = int(order.get("common_words_forward") or 0)
    if declared:
        if (order.get("common_word_reversal_score", 0.0) > 0.5
                and int(order.get("reversal_evidence_count") or 0) >= 3):
            return "declared_language"
        return None
    if (reversed_hits >= REVERSAL_MIN_HITS
            and reversed_hits / max(forward_hits, 1) >= REVERSAL_MIN_RATIO):
        return "detected_script"
    return None


def _visual_order_evidence(words: Sequence[Sequence[Any]]) -> Dict[str, Any]:
    """Detect text stored in visual (left-to-right) order.

    PyMuPDF returns words in content-stream order.  For a logically ordered RTL
    layer the x-coordinate decreases along a line; a layer whose x-coordinate
    increases monotonically is stored in visual order and would come out
    reversed downstream.
    """
    lines: Dict[Any, List[float]] = {}
    for word in words or []:
        try:
            # PyMuPDF get_text("words") -> (x0, y0, x1, y1, text, block, line, word)
            x0 = float(word[0])
            text = str(word[4] or "")
            block, line = word[5], word[6]
        except (IndexError, TypeError, ValueError):
            continue
        if not any(_is_arabic_letter(c) for c in text):
            continue
        lines.setdefault((block, line), []).append(x0)
    increasing = decreasing = 0
    for xs in lines.values():
        if len(xs) < 4:
            continue
        up = sum(1 for a, b in zip(xs, xs[1:]) if b > a)
        down = sum(1 for a, b in zip(xs, xs[1:]) if b < a)
        if up >= len(xs) - 1:
            increasing += 1
        elif down >= len(xs) - 1:
            decreasing += 1
    total = increasing + decreasing
    return {
        "visual_order_lines": increasing,
        "logical_order_lines": decreasing,
        "visual_order_ratio": round(increasing / total, 4) if total else 0.0,
    }


def assess_text_layer_sample(samples: Sequence[Dict[str, Any]],
                             source_language: Any = None) -> Dict[str, Any]:
    """Judge a text-layer sample. Pure function, no PDF access.

    ``samples`` items: ``{"page_index": int, "text": str, "words": [...]}``.
    Returns ``status`` ∈ {absent, accepted, rejected, uncertain} plus the score,
    reasons and the evidence used to reach it.
    """
    arabic = is_arabic_script_language(source_language)
    arabic_text = False
    sampled = [s for s in (samples or []) if isinstance(s, dict)]
    pages_with_text = sum(1 for s in sampled if str(s.get("text") or "").strip())
    texts = [str(s.get("text") or "") for s in sampled]
    joined = "\n".join(texts)
    chars = len(joined)
    letters = sum(1 for c in joined if c.isalpha())
    arabic_letters = sum(1 for c in joined if _is_arabic_letter(c))
    latin_letters = sum(1 for c in joined if _is_latin_letter(c))
    replacements = joined.count("\ufffd")
    controls = sum(1 for c in joined
                   if (ord(c) < 32 and c not in "\t\n\r") or 0xD800 <= ord(c) <= 0xDFFF)
    presentation = sum(1 for c in joined if _in_ranges(c, PRESENTATION_FORM_RANGES))
    printable = sum(1 for c in joined if c.isprintable() or c in "\t\n\r")

    tokens: List[str] = []
    for s in sampled:
        tokens.extend(str(s.get("text") or "").split())
    order = _arabic_order_evidence(tokens)
    visual: Dict[str, Any] = {"visual_order_lines": 0, "logical_order_lines": 0,
                              "visual_order_ratio": 0.0}
    for s in sampled:
        part = _visual_order_evidence(s.get("words") or [])
        visual["visual_order_lines"] += part["visual_order_lines"]
        visual["logical_order_lines"] += part["logical_order_lines"]
    vtotal = visual["visual_order_lines"] + visual["logical_order_lines"]
    visual["visual_order_ratio"] = round(
        visual["visual_order_lines"] / vtotal, 4) if vtotal else 0.0

    per_page_chars = sorted(len(t.strip()) for t in texts) or [0]
    median_chars = per_page_chars[len(per_page_chars) // 2]

    ratios = {
        "printable_ratio": round(printable / chars, 4) if chars else 0.0,
        "letter_ratio": round(letters / chars, 4) if chars else 0.0,
        "arabic_ratio": round(arabic_letters / letters, 4) if letters else 0.0,
        "latin_ratio": round(latin_letters / letters, 4) if letters else 0.0,
        "replacement_ratio": round(replacements / chars, 6) if chars else 0.0,
        "control_ratio": round(controls / chars, 6) if chars else 0.0,
        "presentation_form_ratio": round(presentation / chars, 6) if chars else 0.0,
    }
    # The script is read from the text, never guessed from nothing: a sample
    # needs a real Arabic-letter population before Arabic order rules apply.
    arabic_text = (arabic_letters >= ARABIC_SCRIPT_MIN_LETTERS
                   and ratios["arabic_ratio"] >= ARABIC_SCRIPT_MIN_RATIO)
    latin_text = (latin_letters >= LATIN_MIN_LETTERS
                  and ratios["latin_ratio"] >= LATIN_MIN_RATIO)
    evidence = {
        "version": TEXT_LAYER_QUALITY_VERSION,
        "sampled_pages": [s.get("page_index") for s in sampled],
        "pages_with_text": pages_with_text,
        "chars": chars,
        "median_page_chars": median_chars,
        "arabic_letters": arabic_letters,
        "latin_letters": latin_letters,
        "arabic_text_detected": arabic_text,
        "latin_text_detected": latin_text,
        **ratios, **order, **visual,
    }

    if not sampled or pages_with_text == 0 or chars == 0:
        return {"status": "absent", "score": 0.0,
                "reasons": ["no_text_layer"], "evidence": evidence,
                "scan_choice_required": False,
                "source_language_script": "arabic" if arabic else "other"}

    reasons: List[str] = []
    hard: List[str] = []
    score = 1.0
    if replacements:
        hard.append("replacement_characters")
        score -= 0.5
    if controls:
        hard.append("control_characters")
        score -= 0.4
    if ratios["printable_ratio"] < 0.90:
        reasons.append("low_printable_ratio")
        score -= 0.3
    if ratios["letter_ratio"] < 0.35:
        reasons.append("low_text_density")
        score -= 0.25
    if presentation:
        # Presentation forms are a compatibility-encoding smell, not proof of a
        # broken order: many generators emit logical-order U+FE70.. glyph forms.
        # Penalise but do not reject on this alone; the order signals below
        # decide whether the layer is actually unusable.
        reasons.append("arabic_presentation_forms")
        score -= 0.20
    if median_chars < MIN_MEDIAN_CHARS:
        reasons.append("text_layer_sparse")
        score -= 0.35
    if arabic:
        if ratios["arabic_ratio"] < 0.50:
            hard.append("arabic_script_mismatch")
            score -= 0.5
    # The order checks run whenever the sample *is* Arabic script, not only when
    # the language was declared.  A mirrored layer is unusable regardless of
    # what the caller said the document was, and requiring a declaration left
    # the strongest corruption signal switched off for every job that did not
    # declare one — a 1920s scan with 25 mirrored common words against 3 correct
    # ones was accepted at score 1.0 and fed to translation as trusted source.
    # Detecting the script is not language identification: nothing here relabels
    # a document, and `arabic_script_mismatch` above stays tied to the
    # declaration because only a declaration can contradict observed reality.
    if arabic or arabic_text:
        mode = _reversal_mode(order, declared=arabic)
        evidence["reversal_check"] = {
            "mode": mode,
            "declared_language": arabic,
            "detected_script": arabic_text,
            "ratio": round(
                order["common_words_reversed"]
                / max(order["common_words_forward"], 1), 4),
            "min_hits": REVERSAL_MIN_HITS,
            "min_ratio": REVERSAL_MIN_RATIO,
        }
        if mode:
            hard.append("arabic_letter_order_reversed")
            score -= 0.8
        if (visual["visual_order_ratio"] > VISUAL_ORDER_MIN_RATIO
                and visual["visual_order_lines"] >= VISUAL_ORDER_MIN_LINES):
            hard.append("arabic_word_order_reversed")
            score -= 0.6

    score = max(0.0, min(1.0, score))
    if hard:
        status = "rejected"
    elif score >= ACCEPT_THRESHOLD:
        status = "accepted"
    elif score <= REJECT_THRESHOLD:
        status = "rejected"
    else:
        status = "uncertain"
    return {
        "status": status,
        "score": round(score, 4),
        "reasons": hard + reasons,
        "hard_reasons": hard,
        "evidence": evidence,
        "scan_choice_required": False,
        "source_language_script": "arabic" if arabic else "other",
    }


def _locate_tesseract() -> str:
    """Return the installed Tesseract path using the app's one locator."""
    try:
        import core as _core  # noqa: PLC0415 - lazy; avoids a circular import at load
        finder = getattr(_core, "_find_tesseract", None)
        if callable(finder):
            return str(finder() or "")
    except Exception:  # noqa: BLE001 - a missing locator means "not installed"
        pass
    return ""


def _is_scan_page(page) -> bool:
    """True when a full-page raster image covers most of the page."""
    from . import pdf_ingestion as _pdf_ingestion  # noqa: PLC0415
    rect = page.rect
    page_area = float(rect.width) * float(rect.height)
    if page_area <= 0:
        return False
    try:
        images = page.get_image_info()
    except Exception:  # noqa: BLE001 - unreadable image list is not a scan proof
        return False
    for info in images:
        bbox = info.get("bbox")
        if not bbox or len(bbox) < 4:
            continue
        ix0 = max(float(rect.x0), min(float(bbox[0]), float(bbox[2])))
        iy0 = max(float(rect.y0), min(float(bbox[1]), float(bbox[3])))
        ix1 = min(float(rect.x1), max(float(bbox[0]), float(bbox[2])))
        iy1 = min(float(rect.y1), max(float(bbox[1]), float(bbox[3])))
        if ix1 > ix0 and iy1 > iy0:
            if ((ix1 - ix0) * (iy1 - iy0)) / page_area >= _pdf_ingestion.FULL_PAGE_IMAGE_AREA:
                return True
    return False


def _scan_fraction(samples: Sequence[Dict[str, Any]]) -> float:
    """Fraction of sampled pages that are full-page scan images."""
    values = [bool(s.get("is_scan")) for s in samples or [] if isinstance(s, dict)]
    return sum(values) / len(values) if values else 0.0


def _word_tokens(text: str) -> List[str]:
    folded = unicodedata.normalize("NFKC", str(text or "")).casefold()
    return re.findall(r"[^\W_]+(?:['’][^\W_]+)?", folded, flags=re.UNICODE)


def _word_error_rate(layer_text: str, ocr_text: str) -> Optional[float]:
    """Normalised word-level Levenshtein distance (OCR reading as reference)."""
    reference = _word_tokens(ocr_text)[:400]
    hypothesis = _word_tokens(layer_text)[:400]
    if len(reference) < TESSERACT_MIN_TOKENS:
        return None
    if not hypothesis:
        return 1.0
    previous = list(range(len(hypothesis) + 1))
    for i, ref_token in enumerate(reference, 1):
        current = [i] + [0] * len(hypothesis)
        for j, hyp_token in enumerate(hypothesis, 1):
            current[j] = min(
                previous[j] + 1,
                current[j - 1] + 1,
                previous[j - 1] + (0 if ref_token == hyp_token else 1),
            )
        previous = current
    return round(min(1.0, previous[-1] / len(reference)), 4)


def _sample_excerpt(text: str) -> str:
    compact = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(compact) <= SAMPLE_EXCERPT_CHARS:
        return compact
    cut = compact[:SAMPLE_EXCERPT_CHARS]
    space = cut.rfind(" ")
    if space >= SAMPLE_EXCERPT_CHARS * 0.6:
        cut = cut[:space]
    return cut.rstrip() + "…"


def _resolve_tesseract_language(source_language: Any, layer_text: str) -> str:
    try:
        from . import source_languages  # noqa: PLC0415
        code = source_languages.ocr_code(source_language)
        if code:
            return code
        detected = source_languages.detect(layer_text)
        code = source_languages.ocr_code(detected)
        if code:
            return code
    except Exception:  # noqa: BLE001
        pass
    return "eng" if _word_tokens(layer_text) else ""


def _compare_with_tesseract(file_bytes, page_indices: Sequence[int], *,
                            source_language: Any = None,
                            layer_texts: Optional[Dict[int, str]] = None,
                            budget_seconds: float = TESSERACT_COMPARE_BUDGET_SECONDS
                            ) -> Dict[str, Any]:
    """Compare the embedded OCR layer with a fresh bounded Tesseract reading.

    At most :data:`TESSERACT_MAX_PAGES` pages are rendered and recognised inside
    a shared :data:`TESSERACT_COMPARE_BUDGET_SECONDS` wall-clock budget.  The
    result never raises; missing Tesseract, missing language data and timeouts
    are reported as ``available=False`` with a ``reason``.
    """
    result: Dict[str, Any] = {
        "available": False,
        "reason": "not_installed",
        "wer": None,
        "language": "",
        "compared_pages": [],
        "layer_sample": "",
        "ocr_sample": "",
        "elapsed_seconds": 0.0,
    }
    tess_path = _locate_tesseract()
    if not tess_path:
        return result

    indices = []
    for value in page_indices or []:
        try:
            index = int(value)
        except (TypeError, ValueError):
            continue
        if index >= 0 and index not in indices:
            indices.append(index)
    indices = indices[:TESSERACT_MAX_PAGES]
    if not indices:
        result["reason"] = "no_pages"
        return result

    started = time.monotonic()
    deadline = started + max(0.1, float(budget_seconds))
    result["reason"] = "timeout"
    layers: List[str] = []
    ocr_texts: List[str] = []
    try:
        import tempfile  # noqa: PLC0415
        import pymupdf as fitz  # noqa: PLC0415
        from .desktop.process import hidden_console_kwargs  # noqa: PLC0415
        from .subprocess_bounds import run_bounded  # noqa: PLC0415

        with fitz.open(stream=file_bytes, filetype="pdf") as doc:
            for index in indices:
                if index >= doc.page_count:
                    continue
                remaining = deadline - time.monotonic()
                if remaining <= 0.05:
                    break
                page = doc[index]
                layer_text = None
                if isinstance(layer_texts, dict):
                    layer_text = layer_texts.get(index)
                if layer_text is None:
                    layer_text = page.get_text("text") or ""
                if len(_word_tokens(layer_text)) < TESSERACT_MIN_TOKENS:
                    result["reason"] = "insufficient_text"
                    continue
                language = _resolve_tesseract_language(source_language, layer_text)
                if not language:
                    result["reason"] = "unsupported_language"
                    break
                result["language"] = language

                zoom = float(TESSERACT_DPI) / 72.0
                try:
                    png_bytes = page.get_pixmap(
                        matrix=fitz.Matrix(zoom, zoom), alpha=False).tobytes("png")
                except Exception:  # noqa: BLE001
                    result["reason"] = "render_failed"
                    continue
                remaining = deadline - time.monotonic()
                if remaining <= 0.05:
                    break

                with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as handle:
                    image_path = handle.name
                    handle.write(png_bytes)
                try:
                    proc = run_bounded(
                        [tess_path, image_path, "stdout", "-l", language, "--psm", "3"],
                        capture_output=True, text=True, encoding="utf-8",
                        errors="replace", timeout=max(0.05, remaining),
                        kill_grace=0.2, **hidden_console_kwargs())
                finally:
                    try:
                        os.unlink(image_path)
                    except OSError:
                        pass
                if int(proc.returncode or 0) != 0:
                    result["reason"] = "language_unavailable"
                    break
                ocr_text = str(proc.stdout or "").strip()
                if len(_word_tokens(ocr_text)) < TESSERACT_MIN_TOKENS:
                    result["reason"] = "empty_ocr"
                    continue
                layers.append(layer_text)
                ocr_texts.append(ocr_text)
                result["compared_pages"].append(index)
                result["layer_sample"] = _sample_excerpt(" ".join(layers))
                result["ocr_sample"] = _sample_excerpt(" ".join(ocr_texts))
    except Exception as exc:  # noqa: BLE001 - never gate ingestion on this probe
        reason = "timeout" if "TimeoutExpired" in type(exc).__name__ else "failed"
        result["reason"] = reason
    finally:
        result["elapsed_seconds"] = round(time.monotonic() - started, 3)

    if layers:
        wer = _word_error_rate(" ".join(layers), " ".join(ocr_texts))
        if wer is None:
            result["available"] = False
            result["reason"] = "insufficient_text"
        else:
            result["available"] = True
            result["reason"] = ""
            result["wer"] = wer
    return result


def sample_pdf_text_pages(file_bytes, max_pages: int = BODY_SAMPLE_PAGES) -> List[Dict[str, Any]]:
    """Sample representative body pages from a PDF text layer.

    Spreads up to *max_pages* pages evenly across the document body, skipping
    the first :data:`COVER_SKIP_PAGES` pages on a book-sized file, drops blank
    pages and fills their slots from nearby non-blank pages when possible.
    Never raises.
    """
    import pymupdf as fitz  # noqa: PLC0415
    if max_pages is not None and max_pages <= 0:
        return []
    samples: List[Dict[str, Any]] = []
    text_cache: Dict[int, str] = {}

    def page_text(document, index: int) -> str:
        if index not in text_cache:
            try:
                text_cache[index] = str(document[index].get_text("text") or "")
            except Exception:  # noqa: BLE001
                text_cache[index] = ""
        return text_cache[index]

    def has_text(document, index: int) -> bool:
        return len(page_text(document, index).strip()) >= BLANK_PAGE_MIN_CHARS

    try:
        with fitz.open(stream=file_bytes, filetype="pdf") as document:
            count = document.page_count
            if count <= 0:
                return []

            if max_pages is None or max_pages >= count:
                candidates = list(range(count))
            else:
                skip = COVER_SKIP_PAGES if count > COVER_SKIP_PAGES * 3 else 0
                start = min(skip, count - 1)
                body_len = count - start
                n = min(max_pages, body_len)
                step = body_len / n
                candidates = sorted({
                    min(count - 1, start + int(i * step))
                    for i in range(n)
                })

            selected: List[int] = [index for index in candidates
                                   if has_text(document, index)]
            needed = min(max_pages, len(candidates)) - len(selected)
            if needed > 0:
                taken = set(selected)
                start = min(COVER_SKIP_PAGES if count > COVER_SKIP_PAGES * 3 else 0,
                            count - 1)
                for index in candidates:
                    if needed <= 0:
                        break
                    if index in taken:
                        continue
                    for delta in range(1, 25):
                        found = False
                        for alt in (index - delta, index + delta):
                            if (start <= alt < count and alt not in taken
                                    and has_text(document, alt)):
                                selected.append(alt)
                                taken.add(alt)
                                needed -= 1
                                found = True
                                break
                        if found:
                            break
            indices = sorted(set(selected))[:max_pages]

            for index in indices:
                page = document[index]
                text = page_text(document, index)
                try:
                    words = [list(w) for w in page.get_text("words")]
                except Exception:  # noqa: BLE001 - sampling must never raise
                    words = []
                try:
                    is_scan = _is_scan_page(page)
                except Exception:  # noqa: BLE001
                    is_scan = False
                samples.append({
                    "page_index": index,
                    "text": text,
                    "words": words,
                    "is_scan": is_scan,
                })
    except Exception:  # noqa: BLE001 - an unreadable PDF has no usable layer
        return []
    return samples


def _set_hard_reason(report: Dict[str, Any], reason: str, *, score_cap: float = 0.2) -> None:
    reasons = list(report.get("reasons") or [])
    if reason not in reasons:
        reasons.append(reason)
    report["reasons"] = reasons
    hard = list(report.get("hard_reasons") or [])
    if reason not in hard:
        hard.append(reason)
    report["hard_reasons"] = hard
    report["score"] = round(min(float(report.get("score") or 0.0), score_cap), 4)
    report["status"] = "rejected"


def _add_reason(report: Dict[str, Any], reason: str) -> None:
    reasons = list(report.get("reasons") or [])
    if reason not in reasons:
        reasons.append(reason)
    report["reasons"] = reasons


def _mark_uncertain(report: Dict[str, Any], reason: str = "") -> None:
    if reason:
        _add_reason(report, reason)
    score = float(report.get("score") or 0.0)
    report["score"] = round(
        min(ACCEPT_THRESHOLD - 0.01, max(REJECT_THRESHOLD + 0.01, score)), 4)
    report["status"] = "uncertain"


def assess_pdf_text_layer(file_bytes, *, source_language: Any = None,
                          max_pages: int = BODY_SAMPLE_PAGES,
                          _page_dict_cache=None) -> Dict[str, Any]:
    """Sample a PDF text layer and judge whether it is usable.

    The sample spreads across the document body and records which pages are
    full-page scans.  For scanned documents with a Latin-script layer, up to
    two sampled pages are compared against a bounded local Tesseract reading:
    a high word error rate rejects the layer, a low rate confirms it, and an
    unavailable or inconclusive comparison leaves it ``uncertain`` with
    ``scan_choice_required=True`` and side-by-side samples for the caller.
    """
    samples = sample_pdf_text_pages(file_bytes, max_pages=max_pages)
    report = assess_text_layer_sample(samples, source_language=source_language)
    report["sampled_pages"] = [s.get("page_index") for s in samples]
    scan_fraction = _scan_fraction(samples)
    report["scan_fraction"] = round(scan_fraction, 4)
    scan_detected = scan_fraction >= SCAN_FRACTION_THRESHOLD
    report["scan_detected"] = scan_detected
    report["scan_choice_required"] = bool(report.get("scan_choice_required"))

    status = str(report.get("status") or "")
    if scan_detected and status in {"accepted", "uncertain"}:
        scan_samples = [
            s for s in samples
            if isinstance(s, dict) and s.get("is_scan")
            and len(_word_tokens(str(s.get("text") or ""))) >= TESSERACT_MIN_TOKENS
        ]
        fallback = next((s for s in scan_samples if s.get("text")), None) \
            or next((s for s in samples if str(s.get("text") or "").strip()), None)
        layer_sample = _sample_excerpt(fallback.get("text") if fallback else "")
        report["scan_layer_sample"] = layer_sample
        report["scan_ocr_sample"] = ""
        if not bool((report.get("evidence") or {}).get("latin_text_detected")):
            if status == "uncertain":
                report["scan_choice_required"] = True
                _add_reason(report, "scan_text_layer_unverified")
        else:
            scan_indices = [int(s["page_index"]) for s in scan_samples[:TESSERACT_MAX_PAGES]]
            layer_texts = {int(s["page_index"]): str(s.get("text") or "")
                           for s in scan_samples}
            comparison = _compare_with_tesseract(
                file_bytes, scan_indices, source_language=source_language,
                layer_texts=layer_texts)
            report["tesseract"] = {
                key: comparison.get(key) for key in
                ("available", "reason", "language", "wer", "compared_pages",
                 "elapsed_seconds")
            }
            layer_sample = comparison.get("layer_sample") or layer_sample
            ocr_sample = comparison.get("ocr_sample") or ""
            report["scan_layer_sample"] = layer_sample
            report["scan_ocr_sample"] = ocr_sample
            wer = comparison.get("wer")
            if comparison.get("available") and wer is not None:
                if (wer >= TESSERACT_WER_THRESHOLD
                        and scan_fraction >= SCAN_REJECT_FRACTION):
                    _set_hard_reason(report, "scan_text_layer_error_rate")
                elif wer <= TESSERACT_WER_ACCEPT:
                    report["status"] = "accepted"
                    report["score"] = round(
                        max(float(report.get("score") or 0.0), ACCEPT_THRESHOLD), 4)
                else:
                    _mark_uncertain(report, "scan_text_layer_suspect")
                    report["scan_choice_required"] = True
            else:
                _mark_uncertain(report, "scan_text_layer_unverified")
                report["scan_choice_required"] = True

    if report.get("status") in {"accepted", "uncertain"}:
        try:
            from folith.pdf_ingestion import superscript_marker_census
            report["superscript_markers"] = superscript_marker_census(
                file_bytes, _page_dict_cache=_page_dict_cache)
        except Exception:  # noqa: BLE001 - reporting must never gate ingestion
            report["superscript_markers"] = {"status": "unavailable"}
    if report.get("status") == "rejected":
        report["scan_choice_required"] = False
    return report


def scan_summary(text_layer_report: Any) -> Dict[str, Any]:
    """Compact scan/choice evidence safe to store in the extraction report."""
    report = text_layer_report if isinstance(text_layer_report, dict) else {}
    tesseract = report.get("tesseract")
    ask = bool(report.get("scan_choice_required"))
    return {
        "scan_detected": bool(report.get("scan_detected")),
        "scan_choice_required": ask,
        # Samples are for the prepare-page question only; do not keep book text
        # in task state for scans that were accepted or rejected outright.
        "layer_sample": str(report.get("scan_layer_sample") or "") if ask else "",
        "ocr_sample": str(report.get("scan_ocr_sample") or "") if ask else "",
        "tesseract": dict(tesseract) if isinstance(tesseract, dict) else {},
    }


__all__ = [
    "ACCEPT_THRESHOLD", "ARABIC_SCRIPT_MIN_LETTERS", "ARABIC_SCRIPT_MIN_RATIO",
    "BLANK_PAGE_MIN_CHARS", "BODY_SAMPLE_PAGES", "COVER_SKIP_PAGES",
    "MIN_MEDIAN_CHARS", "REJECT_THRESHOLD", "REVERSAL_MIN_HITS",
    "REVERSAL_MIN_RATIO", "SCAN_FRACTION_THRESHOLD",
    "TESSERACT_COMPARE_BUDGET_SECONDS", "TESSERACT_DPI", "TESSERACT_MAX_PAGES",
    "TESSERACT_WER_ACCEPT", "TESSERACT_WER_THRESHOLD",
    "TEXT_LAYER_QUALITY_VERSION", "VISUAL_ORDER_MIN_LINES", "VISUAL_ORDER_MIN_RATIO",
    "assess_pdf_text_layer", "assess_text_layer_sample",
    "is_arabic_script_language", "sample_pdf_text_pages", "scan_summary",
]
