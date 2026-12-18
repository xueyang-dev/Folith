"""HIR / miss-rate measurement and threshold calibration for review routing (#475).

This is an offline, fixture-only measurement harness built on top of the
existing ``eval/metrics/review_evidence.py`` annotated sample and the shipped
``folith.review_queues`` / ``folith.segment_risk`` routing code.  It does not
call a model, use the network, or invent numbers:

* **HIR proxy**: human review interventions required by the routing queues
  (``must_review`` + ``spot_check`` segments), reported as segments,
  segments-per-1000 and rate.  The offline fixture has no real click/decision
  log, so this is explicitly a queue-level proxy, not the #290 action-log HIR.
* **Miss rate**: annotated serious errors whose segment is routed to
  ``low_risk`` (no human review / spot check) divided by all annotated serious
  errors.  The fixture calls them serious errors; they are **not** human MQM
  labels.
* **Calibration sweep**: evaluates a grid of ``segment_risk`` thresholds and
  ``review_queues`` spot-sample rates on both the full-review arm (reviewer
  findings present) and the risk-selective arm (skipped batches have no
  reviewer findings), so a future labeled Bench can run the same sweep.

The committed fixture is 18 synthetic segments (12 serious-error samples, 6
clean controls) and is not a real book corpus.  No acceptance claim is made
here; see ``acceptance`` in the report for the measured gaps.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from eval.metrics import review_evidence as evidence  # noqa: E402
from folith import review_queues, segment_risk  # noqa: E402

SCHEMA_VERSION = 1
KIND = "review_routing_calibration"
RESULT_JSON = "review-routing-calibration-fixture-v1.json"
RESULT_MD = "review-routing-calibration-fixture-v1.md"

#: Calibration grid.  Includes the shipped threshold (0.25) and spot rate
#: (0.10) plus zero (full manual routing) and higher thresholds/spot rates.
DEFAULT_THRESHOLDS: Tuple[float, ...] = (
    0.0, 0.10, 0.20, 0.25, 0.28, 0.32, 0.33, 0.36, 0.48, 0.50,
)
DEFAULT_SPOT_RATES: Tuple[float, ...] = (0.10, 0.20, 0.50)
ARMS: Tuple[str, ...] = ("always", "risk_selective")


def _count_missed(samples: Sequence[Mapping[str, Any]],
                  routes: Mapping[str, Any]) -> Tuple[List[Dict[str, Any]], int]:
    by_index = {int(key): row for key, row in (routes.get("segments") or {}).items()}
    missed: List[Dict[str, Any]] = []
    serious_total = 0
    for index, sample in enumerate(samples):
        queue = str((by_index.get(index) or {}).get("queue") or "")
        for error in sample.get("serious_errors") or []:
            serious_total += 1
            if queue == review_queues.LOW_RISK:
                missed.append({
                    "sample": str(sample.get("id") or ""),
                    "domain": str(sample.get("domain") or ""),
                    "segment_index": index,
                    "error": str(error.get("id") or ""),
                    "category": str(error.get("category") or ""),
                    "note": str(error.get("note") or ""),
                    "queue": queue,
                })
    return missed, serious_total


def summarize_routing(state: Mapping[str, Any],
                      samples: Sequence[Mapping[str, Any]], *,
                      threshold: Optional[float],
                      spot_rate: Optional[float],
                      job_id: str,
                      include_details: bool = True) -> Dict[str, Any]:
    """Measure one routing configuration against the annotated sample."""
    effective_threshold = (segment_risk.RISK_THRESHOLD if threshold is None
                           else float(threshold))
    effective_spot = (review_queues.SPOT_SAMPLE_RATE if spot_rate is None
                      else max(0.0, min(1.0, float(spot_rate))))
    routes = review_queues.classify(
        state, job_id=job_id, threshold=effective_threshold,
        spot_rate=effective_spot)
    counts = dict(routes["counts"])
    missed, serious_total = _count_missed(samples, routes)
    segments = int(counts.get("all") or 0)
    human_review_segments = int(
        counts.get(review_queues.MUST_REVIEW, 0)
        + counts.get(review_queues.SPOT_CHECK, 0))
    by_index = {int(key): row for key, row in (routes.get("segments") or {}).items()}
    clean_total = clean_human = 0
    for index, sample in enumerate(samples):
        if sample.get("serious_errors"):
            continue
        clean_total += 1
        queue = str((by_index.get(index) or {}).get("queue") or "")
        if queue in (review_queues.MUST_REVIEW, review_queues.SPOT_CHECK):
            clean_human += 1
    result: Dict[str, Any] = {
        "threshold": round(effective_threshold, 4),
        "spot_rate": round(effective_spot, 4),
        "counts": {
            review_queues.MUST_REVIEW: int(counts.get(review_queues.MUST_REVIEW, 0)),
            review_queues.SPOT_CHECK: int(counts.get(review_queues.SPOT_CHECK, 0)),
            review_queues.LOW_RISK: int(counts.get(review_queues.LOW_RISK, 0)),
            "all": segments,
        },
        "segments": segments,
        "serious_total": serious_total,
        "serious_missed": len(missed),
        "serious_miss_rate": (
            round(len(missed) / serious_total, 4) if serious_total else None),
        "zero_serious_misses": len(missed) == 0,
        "missed_by_category": _count_by(missed, "category"),
        "human_review_segments": human_review_segments,
        "human_review_rate": (
            round(human_review_segments / segments, 4) if segments else None),
        "human_reviews_per_1000_segments": (
            round(human_review_segments * 1000.0 / segments, 4)
            if segments else None),
        "clean_segments": clean_total,
        "clean_segments_human_reviewed": clean_human,
        "hir_proxy_definition": (
            "one human review per must_review/spot_check segment; offline "
            "fixture has no real click/decision log, so this is a queue-level "
            "proxy, not the #290 human_actions HIR"),
    }
    if include_details:
        result["missed_details"] = missed
    return result


def _count_by(items: Iterable[Mapping[str, Any]], key: str) -> Dict[str, int]:
    counts: Dict[str, int] = {}
    for item in items:
        value = str(item.get(key) or "unknown")
        counts[value] = counts.get(value, 0) + 1
    return dict(sorted(counts.items()))


def _compact_row(row: Mapping[str, Any]) -> Dict[str, Any]:
    return {
        key: row[key] for key in (
            "threshold", "spot_rate", "counts", "segments", "serious_total",
            "serious_missed", "serious_miss_rate", "zero_serious_misses",
            "missed_by_category", "human_review_segments", "human_review_rate",
            "human_reviews_per_1000_segments",
        ) if key in row
    }


def _arm_state(samples: Sequence[Mapping[str, Any]],
               glossary: Sequence[Mapping[str, Any]], mode: str) -> Dict[str, Any]:
    arm = evidence._run_arm(
        samples, glossary, mode=mode, batch_size=1,
        job_id=f"review-routing-eval-{mode}")
    return arm["state"]


def build_report(*,
                 thresholds: Sequence[float] = DEFAULT_THRESHOLDS,
                 spot_rates: Sequence[float] = DEFAULT_SPOT_RATES) -> Dict[str, Any]:
    """Run the real offline pipeline and measure both routing arms."""
    samples, glossary, meta = evidence.load_dataset()
    dataset_sha = evidence._sha256(evidence.DATA_DIR / "samples.jsonl")
    annotation_sha = evidence._sha256(evidence.DATA_DIR / "annotations.json")
    report: Dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "kind": KIND,
        "fixture": {
            "name": "eval/review_evidence",
            "samples": len(samples),
            "serious_error_samples": sum(
                1 for item in samples if item.get("serious_errors")),
            "serious_errors": sum(
                len(item.get("serious_errors") or []) for item in samples),
            "clean_controls": sum(
                1 for item in samples if not item.get("serious_errors")),
            "dataset_sha256": dataset_sha,
            "annotation_sha256": annotation_sha,
            "annotation_provenance": meta.get("annotation"),
            "fixture_only": True,
            "mqm_major_or_worse_labels": False,
        },
        "definitions": {
            "serious_error": (
                "annotated serious error in eval/review_evidence/samples.jsonl; "
                "synthetic, not human MQM major-or-worse labels"),
            "miss_rate": (
                "annotated serious errors on segments routed to low_risk / "
                "all annotated serious errors"),
            "hir_proxy": (
                "must_review + spot_check segments / total segments; a "
                "queue-level proxy because the offline fixture has no human "
                "click/decision log"),
            "spot_sampling": (
                "every final low_risk segment is in the spot-sample pool "
                "(#1017); ceil(10% of pool), at least one, seeded by job id"),
            "zero_miss_objective": (
                "serious_missed == 0 (surrogate for zero misses of "
                "MQM major-or-worse errors; MQM labels are not available)"),
        },
        "arms": {},
        "calibration": {},
    }
    for mode in ARMS:
        state = _arm_state(samples, glossary, mode)
        job_id = f"review-routing-{mode}"
        current = summarize_routing(
            state, samples, threshold=None, spot_rate=None,
            job_id=job_id)
        rows = []
        for threshold in thresholds:
            for spot_rate in spot_rates:
                row = summarize_routing(
                    state, samples, threshold=threshold, spot_rate=spot_rate,
                    job_id=job_id,
                    include_details=False)
                rows.append(_compact_row(row))
        feasible = [row for row in rows if row["zero_serious_misses"]]
        best = min(
            feasible,
            key=lambda row: (
                row["human_review_segments"],
                -row["threshold"], -row["spot_rate"]),
        ) if feasible else None
        report["arms"][mode] = current
        report["calibration"][mode] = {
            "thresholds": [float(item) for item in thresholds],
            "spot_rates": [float(item) for item in spot_rates],
            "grid": rows,
            "zero_miss_configs": len(feasible),
            "best_zero_miss": _compact_row(best) if best else None,
        }
    always = report["arms"]["always"]
    selective = report["arms"]["risk_selective"]
    report["acceptance"] = {
        "acceptance_claimed": False,
        "zero_misses_of_mqm_major_or_worse": {
            "status": "not_measurable",
            "reason": (
                "the available fixture has synthetic serious_errors only; no "
                "human-annotated MQM major-or-worse labels exist"),
        },
        "same_miss_rate_hir_reduction_vs_0_8_x": {
            "status": "not_measurable",
            "reason": (
                "no historical 0.8.x HIR baseline and no labeled Bench are "
                "available in this offline fixture"),
        },
        "current_risk_selective": {
            "serious_missed": selective["serious_missed"],
            "serious_total": selective["serious_total"],
            "serious_miss_rate": selective["serious_miss_rate"],
            "hir_proxy_rate": selective["human_review_rate"],
        },
        "current_always": {
            "serious_missed": always["serious_missed"],
            "serious_total": always["serious_total"],
            "serious_miss_rate": always["serious_miss_rate"],
            "hir_proxy_rate": always["human_review_rate"],
        },
        "gaps": [
            "No real MQM-labeled Bench (>=300 human-annotated segments, #465) or full release Bench (#467) is available offline.",
            "The 18-segment eval/review_evidence fixture is synthetic and agent-authored; its numbers are fixture results, not quality conclusions.",
            "No executable 0.8.x baseline HIR is available on the same Bench; the >=30% lower HIR acceptance cannot be measured or claimed.",
            "Zero misses of MQM major-or-worse errors cannot be measured without MQM labels; the synthetic risk_selective arm misses 3/12 serious errors (omission/mistranslation) with no deterministic signal.",
        ],
    }
    report["limits"] = [
        "Offline only: scripted translation/reviewer provider, no real model calls, no network.",
        "HIR is a queue-level proxy (must_review + spot_check segments), not real human clicks/decisions.",
        "The calibration grid is measured on the synthetic fixture; no production threshold or spot rate is changed by this report.",
    ]
    return report


def render_markdown(report: Mapping[str, Any]) -> str:
    fixture = report["fixture"]
    arms = report["arms"]
    lines = [
        "# Review routing HIR / miss-rate measurement (#475)",
        "",
        "**Fixture-only measurement — not an acceptance claim.** "
        "No real MQM labels, full Bench or 0.8.x baseline are available offline.",
        "",
        "## Fixture",
        "",
        f"- Dataset: `{fixture['name']}` — {fixture['samples']} synthetic segments "
        f"({fixture['serious_error_samples']} with serious errors, "
        f"{fixture['serious_errors']} annotated serious errors, "
        f"{fixture['clean_controls']} clean controls).",
        f"- dataset sha256: `{fixture['dataset_sha256'][:16]}…`; "
        f"annotation sha256: `{fixture['annotation_sha256'][:16]}…`",
        "- Human MQM major-or-worse labels present: "
        f"**{fixture['mqm_major_or_worse_labels']}**.",
        "- Definitions: " + "; ".join(
            f"{key} = {value}" for key, value in report["definitions"].items()) + ".",
        "",
        "## Current routing arms",
        "",
        "| arm | queue counts (must/spot/low) | serious missed | miss rate | "
        "human reviews (proxy) | HIR proxy |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for mode in ARMS:
        arm = arms[mode]
        counts = arm["counts"]
        lines.append(
            f"| {mode} | {counts[review_queues.MUST_REVIEW]}/"
            f"{counts[review_queues.SPOT_CHECK]}/{counts[review_queues.LOW_RISK]} "
            f"| {arm['serious_missed']}/{arm['serious_total']} "
            f"| {arm['serious_miss_rate']} "
            f"| {arm['human_review_segments']}/{arm['segments']} "
            f"| {arm['human_review_rate']} |")
    lines.extend([
        "",
        "## Calibration sweep (fixture only; no production default changed)",
        "",
    ])
    for mode in ARMS:
        calibration = report["calibration"][mode]
        best = calibration["best_zero_miss"]
        lines.append(
            f"- **{mode}**: {calibration['zero_miss_configs']} zero-miss grid cells; "
            f"best zero-miss by proxy HIR = "
            + (f"threshold={best['threshold']}, spot={best['spot_rate']}, "
               f"HIR={best['human_review_rate']}, missed={best['serious_missed']}"
               if best else "none"))
    lines.extend([
        "",
        "## Acceptance status (#475)",
        "",
        f"- acceptance_claimed: **{report['acceptance']['acceptance_claimed']}**",
        f"- Zero misses of MQM major-or-worse: "
        f"**{report['acceptance']['zero_misses_of_mqm_major_or_worse']['status']}** "
        "— " + report["acceptance"]["zero_misses_of_mqm_major_or_worse"]["reason"],
        f"- Same miss rate, HIR >=30% lower than 0.8.x: "
        f"**{report['acceptance']['same_miss_rate_hir_reduction_vs_0_8_x']['status']}** "
        "— " + report["acceptance"]["same_miss_rate_hir_reduction_vs_0_8_x"]["reason"],
        "",
        "### Gaps",
        "",
    ])
    lines.extend(f"- {gap}" for gap in report["acceptance"]["gaps"])
    lines.extend(["", "### Limits", ""])
    lines.extend(f"- {item}" for item in report["limits"])
    return "\n".join(lines) + "\n"


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out-dir", default="",
                        help="write the JSON + Markdown fixture report here")
    args = parser.parse_args(argv)
    report = build_report()
    markdown = render_markdown(report)
    print(markdown)
    if args.out_dir:
        out_dir = Path(args.out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / RESULT_JSON).write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8", newline="\n")
        (out_dir / RESULT_MD).write_text(
            markdown, encoding="utf-8", newline="\n")
        print(f"wrote {out_dir / RESULT_JSON}")
        print(f"wrote {out_dir / RESULT_MD}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
