"""PDFs without footnotes or captions must stay byte-for-byte stable.

The baseline digests were refreshed after merging main's 0.9.2 PDF layout
fixes and are compared over 200 seeded, randomly generated native-text PDFs.
"""
from __future__ import annotations

import hashlib
import json
import random
from pathlib import Path

import fitz

import core
from folith import pdf_ingestion as pi

BASELINE = Path(__file__).parent / "fixtures" / "pdf_notes_parity_baseline.json"

_WORDS = (
    "harbour", "morning", "letter", "keeper", "signal", "quay", "vessel",
    "archive", "ledger", "beacon", "passage", "window", "island", "tide",
    "captain", "record", "winter", "notice", "station", "platform",
)


def _paragraph(rng: random.Random) -> str:
    words = " ".join(rng.choice(_WORDS) for _ in range(rng.randint(8, 16)))
    return words[:1].upper() + words[1:] + rng.choice([".", ".", ".", ""])


def _parity_pdf(seed: int) -> bytes:
    rng = random.Random(20261226 + seed)
    doc = fitz.open()
    pages = rng.randint(2, 4)
    title = f"Random Report {seed}"
    width, height = 520, 720
    for pno in range(pages):
        page = doc.new_page(width=width, height=height)
        if rng.random() < 0.6:
            page.insert_text((40, 40), title, fontsize=9, fontname="helv")
        y = 100.0
        for i in range(rng.randint(1, 4)):
            kind = rng.choices(
                ["body", "heading", "bibliography"], weights=[7, 2, 1],
            )[0]
            if kind == "heading":
                text = f"Section {seed}-{pno}-{i}"
                size = 15.0
            elif kind == "bibliography":
                text = f"[{i + 1}] Author {seed}, Journal of Tests {pno}, 2026."
                size = 10.5
            else:
                text = _paragraph(rng)
                size = rng.choice([10.5, 11.0, 11.0, 11.5])
            page.insert_text((40, y), text, fontsize=size, fontname="helv")
            y += rng.choice([24, 28, 34, 42])
            if y > height - 120:
                break
        if rng.random() < 0.5:
            page.insert_text((40, height - 28), str(pno + 1),
                             fontsize=9, fontname="helv")
    data = doc.tobytes()
    doc.close()
    return data


def _parity_digest(seed: int) -> str:
    data = _parity_pdf(seed)
    blocks = pi.classify_blocks(pi.extract_layout_blocks(data))
    text_blocks = [b for b in blocks if b.get("block_type") == "text"]
    records = pi.reconstruct_paragraph_records(blocks)
    paragraphs, warnings, report = core.extract_document_paragraphs_with_report(
        "parity.pdf", data, ocr_mode="off")
    ir = report.get("document_ir") or {}
    by_id = {b["block_id"]: b for b in ir.get("blocks") or []}
    translation = []
    for bid in ir.get("translation_block_ids") or []:
        block = by_id[bid]
        translation.append([
            block.get("type"), block.get("text"),
            [s.get("page_id") for s in
             (block.get("source_anchor") or {}).get("source_spans") or []],
        ])
    payload = {
        "blocks": [
            [b.get("page_number"), b.get("role"), b.get("text"), b.get("block_id")]
            for b in text_blocks
        ],
        "records": [
            [r.get("role"), r.get("text"), r.get("page_numbers"), r.get("block_ids")]
            for r in records
        ],
        "paragraphs": [str(p) for p in paragraphs],
        "warnings": [str(w) for w in warnings],
        "status": report.get("status"),
        "semantic_source": report.get("semantic_source"),
        "unsupported": report.get("unsupported"),
        "translation": translation,
    }
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()


def test_200_random_pdfs_without_footnotes_or_captions_match_prechange_bytes():
    baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
    assert len(baseline) == 200
    for seed in range(200):
        blocks = pi.classify_blocks(pi.extract_layout_blocks(_parity_pdf(seed)))
        roles = {b.get("role") for b in blocks if b.get("block_type") == "text"}
        assert "footnote" not in roles and "caption" not in roles, seed
        assert _parity_digest(seed) == baseline[str(seed)], seed
