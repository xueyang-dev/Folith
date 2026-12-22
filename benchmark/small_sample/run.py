"""Offline small-sample Bench: fixed ≤20 segments through existing metrics (#467).

This is the small slice of issue #467 that can run on every pull request
without a model or a network call: it loads a fixed synthetic sample with
replay translations, builds the task-state shape the evaluation metrics already
consume, and prints a deterministic JSON report (schema version, sample hash,
existing metric blocks).  The full release Bench and `docs/evidence/bench/`
evidence are a later slice; see ``benchmark/small_sample/README.md``.

Usage::

    venv/bin/python benchmark/small_sample/run.py
    venv/bin/python benchmark/small_sample/run.py --json-out /tmp/bench.json
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SCHEMA_VERSION = 1
MAX_SEGMENTS = 20
SUITE_SMOKE = "smoke"
SUITE_ENTITY_CONSISTENCY = "entity_consistency"
DEFAULT_SUITE = SUITE_SMOKE
SUITES = (SUITE_SMOKE, SUITE_ENTITY_CONSISTENCY)
_SUITE_ALIASES = {
    SUITE_SMOKE: SUITE_SMOKE,
    SUITE_ENTITY_CONSISTENCY: SUITE_ENTITY_CONSISTENCY,
    "entity-consistency": SUITE_ENTITY_CONSISTENCY,
}
_SAMPLE_IDS = {
    "small-sample-467-v1": SUITE_SMOKE,
    "entity-consistency-479-v1": SUITE_ENTITY_CONSISTENCY,
}
DEFAULT_SAMPLE = Path(__file__).resolve().parent / "sample.json"
ENTITY_CONSISTENCY_SAMPLE = (
    Path(__file__).resolve().parent / "entity_consistency_sample.json"
)
SUITE_SAMPLES = {
    SUITE_SMOKE: DEFAULT_SAMPLE,
    SUITE_ENTITY_CONSISTENCY: ENTITY_CONSISTENCY_SAMPLE,
}


class SampleError(ValueError):
    """The sample fixture is missing required fields."""


class SampleLimitError(SampleError):
    """The sample has more segments than the small-sample Bench allows."""


def resolve_suite(suite: str | None = None) -> str:
    """Return the canonical Bench suite name or raise ``SampleError``."""
    name = str(suite or DEFAULT_SUITE).strip() or DEFAULT_SUITE
    canonical = _SUITE_ALIASES.get(name)
    if canonical is None:
        raise SampleError(
            f"未知的 Bench suite：{name!r}（可用：{'、'.join(SUITES)}）")
    return canonical


def sample_path(suite: str | None = None) -> Path:
    """Return the bundled sample path for a suite."""
    return SUITE_SAMPLES[resolve_suite(suite)]


def _infer_suite(sample: dict[str, Any]) -> str:
    sample_id = str(sample.get("sample_id") or "")
    if sample_id in _SAMPLE_IDS:
        return _SAMPLE_IDS[sample_id]
    if sample.get("entity_registry"):
        return SUITE_ENTITY_CONSISTENCY
    return SUITE_SMOKE


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))


def sample_sha256(sample: dict[str, Any]) -> str:
    """Stable hash of the parsed sample (formatting changes do not alter it)."""
    return hashlib.sha256(_canonical(sample).encode("utf-8")).hexdigest()


def _validate(sample: Any) -> dict[str, Any]:
    if not isinstance(sample, dict):
        raise SampleError("样本顶层必须是 JSON 对象")
    target_lang = sample.get("target_lang")
    if not isinstance(target_lang, str) or not target_lang.strip():
        raise SampleError("样本 target_lang 必须是非空字符串")
    glossary = sample.get("glossary", [])
    if not isinstance(glossary, list):
        raise SampleError("样本 glossary 必须是数组")
    for position, entry in enumerate(glossary, 1):
        if not isinstance(entry, dict):
            raise SampleError(f"术语表第 {position} 项不是对象")
        if not isinstance(entry.get("source"), str) or not entry["source"].strip():
            raise SampleError(f"术语表第 {position} 项缺少 source")
        if not isinstance(entry.get("target"), str):
            raise SampleError(f"术语表第 {position} 项的 target 必须是字符串")
        if "preferred" in entry and not isinstance(entry["preferred"], str):
            raise SampleError(f"术语表第 {position} 项的 preferred 必须是字符串")
        if "forbidden" in entry:
            forbidden = entry["forbidden"]
            if not isinstance(forbidden, list) or any(
                    not isinstance(item, str) for item in forbidden):
                raise SampleError(f"术语表第 {position} 项的 forbidden 必须是字符串数组")
    registry = sample.get("entity_registry", [])
    if not isinstance(registry, list):
        raise SampleError("样本 entity_registry 必须是数组")
    for position, record in enumerate(registry, 1):
        if not isinstance(record, dict):
            raise SampleError(f"实体注册表第 {position} 项不是对象")
        source = record.get("source_form") or record.get("source")
        if not isinstance(source, str) or not source.strip():
            raise SampleError(f"实体注册表第 {position} 项缺少 source_form")
        for key in ("preferred_target", "target", "observed_target",
                    "entity_type", "behavior", "status", "provenance",
                    "scope", "notes", "note"):
            if key in record and not isinstance(record[key], str):
                raise SampleError(
                    f"实体注册表第 {position} 项的 {key} 必须是字符串")
        for key in ("aliases", "occurrences", "observations", "conflicts",
                    "accepted_variants", "segment_exceptions"):
            if key in record and not isinstance(record[key], list):
                raise SampleError(
                    f"实体注册表第 {position} 项的 {key} 必须是数组")
        for obs in record.get("observations") or []:
            if not isinstance(obs, dict):
                raise SampleError(
                    f"实体注册表第 {position} 项的 observations 项必须是对象")
            target = obs.get("target") or obs.get("observed_target")
            if not isinstance(target, str) or not target.strip():
                raise SampleError(
                    f"实体注册表第 {position} 项的 observations 缺少 target")
    segments = sample.get("segments")
    if not isinstance(segments, list) or not segments:
        raise SampleError("样本至少需要 1 段")
    if len(segments) > MAX_SEGMENTS:
        raise SampleLimitError(
            f"样本有 {len(segments)} 段，超过小样上限 {MAX_SEGMENTS} 段")
    for position, segment in enumerate(segments, 1):
        if not isinstance(segment, dict):
            raise SampleError(f"第 {position} 段不是对象")
        if not isinstance(segment.get("source"), str) or not segment["source"].strip():
            raise SampleError(f"第 {position} 段缺少 source")
        if not isinstance(segment.get("replay_target"), str) \
                or not segment["replay_target"].strip():
            raise SampleError(f"第 {position} 段缺少 replay_target")
        if "chapter" in segment and (
                not isinstance(segment["chapter"], str)
                or not segment["chapter"].strip()):
            raise SampleError(f"第 {position} 段 chapter 必须是非空字符串")
    return sample


def load_sample(path: str | Path | None = None, *,
                suite: str | None = None) -> dict[str, Any]:
    target = Path(path) if path is not None else sample_path(suite)
    data = json.loads(target.read_text(encoding="utf-8"))
    return _validate(data)


def _findings_for(pairs: list[dict[str, Any]],
                  glossary: list[dict[str, Any]],
                  registry: list[dict[str, Any]],
                  target_lang: str,
                  concept_decisions: Any = None) -> list[dict[str, Any]]:
    """Compute the same read-only findings the replay state exposes."""
    import core
    from folith import consistency

    findings = core.check_translation_batch(
        [pair["source"] for pair in pairs],
        [pair["target"] for pair in pairs],
        glossary,
        target_lang,
    )
    if registry:
        known_state = {"glossary": glossary, "entity_registry": registry}
        known_forms = consistency.collect_known_forms(known_state)
        findings = list(findings) + list(consistency.findings(
            registry, pairs, concept_decisions, known_forms=known_forms))
    return findings


def replay_state(sample: dict[str, Any]) -> dict[str, Any]:
    """Build the state shape consumed by ``eval.metrics`` from replay values."""
    _validate(sample)
    from folith import models
    from folith.entity_registry import EntityRegistry

    segments = sample["segments"]
    pairs = []
    for segment in segments:
        target = str(segment["replay_target"])
        pairs.append({
            "source": str(segment["source"]),
            "target": target,
            "initial_target": str(segment.get("initial_target") or target),
            "reviewed": bool(segment.get("reviewed", True)),
            "from_tm": bool(segment.get("from_tm", False)),
            "human_edited": False,
            "chapter": str(segment.get("chapter") or ""),
        })
    glossary = models.normalize_glossary(sample.get("glossary") or [])
    registry = EntityRegistry(
        sample.get("entity_registry") or []).to_list()
    findings = _findings_for(
        pairs, glossary, registry, str(sample.get("target_lang") or ""),
        sample.get("concept_decisions"))
    return {
        "pairs": pairs,
        "glossary": glossary,
        "entity_registry": registry,
        "findings": findings,
        "target_lang": str(sample.get("target_lang") or ""),
        "concept_decisions": sample.get("concept_decisions"),
        "review_stats": {},
        "human_actions": [],
        "tm_used_count": sum(1 for pair in pairs if pair["from_tm"]),
        "delivery_status": "draft",
    }


def _consistency_summary(state: dict[str, Any]) -> dict[str, Any]:
    from folith import consistency_report

    report = consistency_report.build_report(state)
    summary = report.get("summary") or {}
    conflicts = []
    for item in report.get("conflicts") or []:
        conflicts.append({
            "source": str(item.get("source") or ""),
            "kind": str(item.get("kind") or ""),
            "category": str(item.get("category") or ""),
            "preferred_target": str(item.get("preferred_target") or ""),
            "repair_available": bool(item.get("repair_available")),
            "occurrence_count": int(item.get("occurrence_count") or 0),
            "changes_count": int(item.get("changes_count") or 0),
            "protected_count": int(item.get("protected_count") or 0),
            "manual_count": int(item.get("manual_count") or 0),
        })
    return {
        "total_conflicts": int(summary.get("total_conflicts") or 0),
        "repairable_conflicts": int(summary.get("repairable_conflicts") or 0),
        "unrepairable_conflicts": int(
            summary.get("unrepairable_conflicts") or 0),
        "by_category": dict(summary.get("by_category") or {}),
        "by_kind": dict(summary.get("by_kind") or {}),
        "conflicts": conflicts,
    }


def _apply_offline_repairs(state: dict[str, Any]) -> tuple:
    """Apply the existing #794/#479 repair previews in memory, offline.

    This is the Bench's after-repair arm: it asks the real read-only
    ``consistency_repair.suggestions`` projection for current repairable rows,
    copies the state, applies only those ``before -> after`` target rewrites,
    and recomputes findings.  It never writes a job directory and never calls
    a model; protected/manual rows are left untouched and reported in stats.
    """
    from folith import consistency_repair

    suggestions = consistency_repair.suggestions(state)
    repaired = copy.deepcopy(state)
    changed_indexes = set()
    applied_rows = 0
    for item in suggestions:
        for change in item.get("changes") or []:
            if not isinstance(change, dict):
                continue
            index = change.get("index")
            if not isinstance(index, int) or isinstance(index, bool)                     or not 0 <= index < len(repaired.get("pairs") or []):
                continue
            after = str(change.get("after") or "")
            pair = repaired["pairs"][index]
            if str(pair.get("target") or "") != after:
                pair["target"] = after
                changed_indexes.add(index)
                applied_rows += 1
    repaired["findings"] = _findings_for(
        repaired.get("pairs") or [],
        repaired.get("glossary") or [],
        repaired.get("entity_registry") or [],
        str(state.get("target_lang") or ""),
        state.get("concept_decisions"),
    )
    by_kind: dict[str, int] = {}
    items = []
    for item in suggestions:
        kind = str(item.get("kind") or "")
        by_kind[kind] = by_kind.get(kind, 0) + 1
        changes = item.get("changes") or []
        items.append({
            "repair_id": str(item.get("repair_id") or ""),
            "kind": kind,
            "source": str(item.get("source") or ""),
            "preferred_target": str(item.get("preferred_target") or ""),
            "changes_count": len(changes),
            "changed_indexes": sorted({
                int(change["index"]) for change in changes
                if isinstance(change, dict)
                and isinstance(change.get("index"), int)
                and not isinstance(change.get("index"), bool)
            }),
            "protected_count": len(item.get("protected") or []),
            "manual_count": len(item.get("manual") or []),
        })
    stats = {
        "suggestion_count": len(suggestions),
        "by_kind": dict(sorted(by_kind.items())),
        "changes_applied": applied_rows,
        "changed_segments": sorted(changed_indexes),
        "protected_rows": sum(len(item.get("protected") or [])
                              for item in suggestions),
        "manual_rows": sum(len(item.get("manual") or [])
                           for item in suggestions),
        "items": items,
    }
    return repaired, stats


def _rate_delta(before: Any, after: Any) -> float | None:
    if before is None or after is None:
        return None
    return round(float(after) - float(before), 4)


def _repair_comparison(state: dict[str, Any],
                       glossary: list[dict[str, Any]],
                       registry: list[dict[str, Any]]) -> dict[str, Any]:
    from eval.metrics.offline_bench import (
        compute_entity_consistency, compute_term_adherence,
    )

    repaired_state, stats = _apply_offline_repairs(state)
    before_terms = compute_term_adherence(state, glossary)
    after_terms = compute_term_adherence(repaired_state, glossary)
    before_entities = compute_entity_consistency(state, registry)
    after_entities = compute_entity_consistency(repaired_state, registry)
    before_consistency = _consistency_summary(state)
    after_consistency = _consistency_summary(repaired_state)
    return {
        "mode": "offline-preview-apply",
        "note": (
            "before = fixed replay sample; after = same sample with the "
            "existing consistency_repair suggestion rows applied in memory "
            "(no model call, no job directory written)"
        ),
        "repair": stats,
        "before": {
            "term_adherence": before_terms,
            "entity_consistency": before_entities,
            "consistency": before_consistency,
        },
        "after": {
            "term_adherence": after_terms,
            "entity_consistency": after_entities,
            "consistency": after_consistency,
        },
        "delta": {
            "term_adherence_rate": _rate_delta(
                before_terms.get("adherence_rate"),
                after_terms.get("adherence_rate")),
            "entity_adherence_rate": _rate_delta(
                before_entities.get("adherence_rate"),
                after_entities.get("adherence_rate")),
            "entity_consistency_rate": _rate_delta(
                before_entities.get("consistency_rate"),
                after_entities.get("consistency_rate")),
            "total_conflicts": (
                after_consistency["total_conflicts"]
                - before_consistency["total_conflicts"]),
        },
    }


def build_report(sample: dict[str, Any], *,
                 suite: str | None = None) -> dict[str, Any]:
    """Run the existing metric functions over the offline replay sample."""
    _validate(sample)
    resolved_suite = resolve_suite(suite) if suite is not None         else _infer_suite(sample)
    from eval.metrics.offline_bench import (
        compute_cost_metrics, compute_cross_chapter_consistency,
        compute_entity_consistency, compute_format_integrity,
        compute_term_adherence, compute_time_metrics,
    )
    from eval.metrics.qa_density import compute_qa_density
    from eval.metrics.terminology import compute_terminology_metrics
    from eval.metrics.workflow import compute_workflow_metrics

    state = replay_state(sample)
    glossary = sample.get("glossary") or []
    registry = sample.get("entity_registry") or []
    report = {
        "schema_version": SCHEMA_VERSION,
        "suite": resolved_suite,
        "sample_id": str(sample.get("sample_id") or ""),
        "sample_sha256": sample_sha256(sample),
        "segment_count": len(sample["segments"]),
        "max_segments": MAX_SEGMENTS,
        "target_lang": str(sample.get("target_lang") or ""),
        "mode": "offline-replay",
        "metrics": {
            "terminology": compute_terminology_metrics(state, glossary),
            "qa": compute_qa_density(state),
            "workflow": compute_workflow_metrics(state),
            "term_adherence": compute_term_adherence(state, glossary),
            "cross_chapter_consistency": compute_cross_chapter_consistency(
                state, glossary),
            "entity_consistency": compute_entity_consistency(state, registry),
            "format_integrity": compute_format_integrity(state),
            "cost": compute_cost_metrics(state),
            "time": compute_time_metrics(),
        },
    }
    if resolved_suite == SUITE_ENTITY_CONSISTENCY or registry:
        report["repair_comparison"] = _repair_comparison(
            state, glossary, registry)
    return report


def _metric_ranges(reports: list[dict[str, Any]]) -> dict[str, Any]:
    """Max-min of every scalar numeric metric over repeated runs."""
    ranges: dict[str, Any] = {}
    for block, values in (reports[0].get("metrics") or {}).items():
        if not isinstance(values, dict):
            continue
        for key, first in values.items():
            if isinstance(first, bool) or not isinstance(first, (int, float)):
                continue
            samples: list[float] = []
            for report in reports:
                value = (report.get("metrics") or {}).get(block, {}).get(key)
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    break
                samples.append(float(value))
            else:
                low, high = min(samples), max(samples)
                ranges[f"{block}.{key}"] = {
                    "min": round(low, 4),
                    "max": round(high, 4),
                    "range": round(high - low, 4),
                }
    return ranges


def build_repeat_report(sample: dict[str, Any], *, runs: int = 2,
                        timer=None, suite: str | None = None) -> dict[str, Any]:
    """Run the same offline configuration ``runs`` times and report noise range.

    Quality/cost scalar metrics are deterministic for the replay fixture; the
    first build is an untimed warm-up (lazy core/eval imports must not look
    like run-to-run noise).  The remaining local elapsed times are measured on
    this machine and their observed min/max range is reported instead of being
    hidden or treated as a quality signal.
    """
    if isinstance(runs, bool) or not isinstance(runs, int) or runs < 2:
        raise SampleError("--repeat-runs 必须是 >= 2 的整数")
    clock = timer or time.perf_counter
    def _build(sample_data: dict[str, Any]) -> dict[str, Any]:
        if suite is None:
            return build_report(sample_data)
        return build_report(sample_data, suite=suite)

    # Warm up lazy imports and caches outside the timed window (#466 B2).
    _build(sample)
    reports: list[dict[str, Any]] = []
    elapsed: list[float] = []
    for _ in range(runs):
        started = clock()
        report = _build(sample)
        elapsed.append(max(0.0, (clock() - started) * 1000.0))
        reports.append(report)
    rounded = [round(value, 4) for value in elapsed]
    report = reports[0]
    report["metrics"]["time"] = {
        "measured": True,
        "runs": runs,
        "warmup_runs": 1,
        "elapsed_ms": rounded,
        "min_ms": min(rounded),
        "max_ms": max(rounded),
        "mean_ms": round(sum(rounded) / runs, 4),
        "range_ms": round(max(rounded) - min(rounded), 4),
        "definition": (
            "one untimed warm-up build_report excludes lazy core/eval imports; "
            "elapsed_ms covers only the repeated warm runs"
        ),
    }
    report["noise_range"] = {
        "runs": runs,
        "warmup_runs": 1,
        "definition": (
            "one untimed warm-up then max-min across repeated runs of the same "
            "configuration; "
            "deterministic quality/cost metrics have range 0, local elapsed "
            "time is measured on this machine"
        ),
        "elapsed_ms": {
            "min": min(rounded),
            "max": max(rounded),
            "range": round(max(rounded) - min(rounded), 4),
        },
        "metrics": _metric_ranges(reports),
    }
    return report


def render_report(report: dict[str, Any]) -> str:
    return json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def _write_stdout(text: str) -> None:
    """Write UTF-8 with LF newlines regardless of platform text mode."""
    payload = text.encode("utf-8")
    buffer = getattr(sys.stdout, "buffer", None)
    if buffer is not None:
        buffer.write(payload)
        buffer.flush()
        return
    try:
        sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    except (AttributeError, ValueError):
        pass
    sys.stdout.write(text)


def _write_stderr(message: str) -> None:
    payload = (message + "\n").encode("utf-8", errors="replace")
    buffer = getattr(sys.stderr, "buffer", None)
    if buffer is not None:
        buffer.write(payload)
        buffer.flush()
        return
    try:
        sys.stderr.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
    sys.stderr.write(message + "\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", default=DEFAULT_SUITE,
                        help="Bench suite: smoke (default) or entity_consistency")
    parser.add_argument("--sample", default=None,
                        help="fixed sample JSON (default: the selected suite's bundled sample)")
    parser.add_argument("--json-out", default="", help="also write the JSON report here")
    parser.add_argument("--repeat-runs", type=int, default=1,
                        help="run the same offline configuration N times (>=1) "
                             "and report elapsed-time/metric noise range")
    args = parser.parse_args(argv)
    try:
        suite = resolve_suite(args.suite)
        sample = load_sample(args.sample, suite=suite)
        if args.repeat_runs < 1:
            raise SampleError("--repeat-runs 必须是 >= 1 的整数")
        if args.repeat_runs < 2:
            report = build_report(sample, suite=suite)
        else:
            report = build_repeat_report(sample, runs=args.repeat_runs,
                                         suite=suite)
        text = render_report(report)
        if args.json_out:
            Path(args.json_out).write_text(
                text, encoding="utf-8", newline="\n")
    except (SampleError, OSError, ValueError) as exc:
        _write_stderr(f"small-sample bench: {exc}")
        return 2
    _write_stdout(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
