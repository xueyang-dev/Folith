"""Measured three-mode Bench evidence cited by the preparation page (#469).

Only numbers that exist in committed offline evidence are carried here.  The
latest three-mode measurement is the 2026-12-01 zero-delay OfflineProvider
cost benchmark on a synthetic 239-segment / 31,775-character book.  It measured
cost (batches, calls, input tokens), not translation-quality outcomes; the
quality gap is kept explicit instead of being filled with invented numbers.
"""
from __future__ import annotations

import copy
from typing import Any, Dict

BENCH_REPORT_PATH = "docs/evidence/0.8.5-647-estimates.md"

BENCH_REPORT: Dict[str, Any] = {
    "id": "0.8.5-647-estimates",
    "title": "面板成本预估：按段组批的基准重测",
    "path": BENCH_REPORT_PATH,
    "measured_on": "2026-12-01",
    "label": f"{BENCH_REPORT_PATH}（2026-12-01）",
    "workload": {
        "kind": "synthetic",
        "segments": 239,
        "chars": 31775,
        "batching": "paragraph",
        "provider": "OfflineProvider (zero-delay deterministic mock)",
    },
    "modes": {
        "快速": {
            "batches": 8,
            "calls": 9,
            "input_tokens": 12593,
            "translation_calls": 9,
            "auxiliary_calls": 0,
            "review_calls": 0,
        },
        "标准": {
            "batches": 16,
            "calls": 38,
            "input_tokens": 39645,
            "translation_calls": 17,
            "auxiliary_calls": 21,
            "review_calls": 0,
        },
        "学术增强": {
            "batches": 16,
            "calls": 39,
            "input_tokens": 41325,
            "translation_calls": 17,
            "auxiliary_calls": 21,
            "review_calls": 1,
        },
    },
    "workflow": {
        "快速": {
            "document_profile": False,
            "term_detection": False,
            "knowledge_feedback": False,
            "independent_review": False,
            "strict_terminology_governance": False,
        },
        "标准": {
            "document_profile": True,
            "term_detection": True,
            "knowledge_feedback": True,
            "independent_review": False,
            "strict_terminology_governance": False,
        },
        "学术增强": {
            "document_profile": True,
            "term_detection": True,
            "knowledge_feedback": True,
            "independent_review": True,
            "strict_terminology_governance": True,
            "review_mode": "risk_selective",
        },
    },
    "quality": {
        "measured": False,
        "reason": (
            "The latest three-mode Bench measured cost only; the fixed 20-segment "
            "offline replay Bench does not run the three modes. No per-mode "
            "quality comparison exists until the full human-annotated Bench "
            "corpus and metrics land."
        ),
        "missing": [
            "full Bench with the >=300 human-annotated corpus (#465)",
            "per-mode quality metrics and noise checks (#466)",
            "release Bench report under docs/evidence/bench/ and version comparison (#467)",
        ],
    },
}


def bench_report() -> Dict[str, Any]:
    """A copy of the cited Bench facts; callers cannot mutate the source."""
    return copy.deepcopy(BENCH_REPORT)
