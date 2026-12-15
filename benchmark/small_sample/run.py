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
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SCHEMA_VERSION = 1
MAX_SEGMENTS = 20
DEFAULT_SAMPLE = Path(__file__).resolve().parent / "sample.json"


class SampleError(ValueError):
    """The sample fixture is missing required fields."""


class SampleLimitError(SampleError):
    """The sample has more segments than the small-sample Bench allows."""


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
    return sample


def load_sample(path: str | Path = DEFAULT_SAMPLE) -> dict[str, Any]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return _validate(data)


def replay_state(sample: dict[str, Any]) -> dict[str, Any]:
    """Build the state shape consumed by ``eval.metrics`` from replay values."""
    _validate(sample)
    import core
    from folith import models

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
        })
    glossary = models.normalize_glossary(sample.get("glossary") or [])
    findings = core.check_translation_batch(
        [pair["source"] for pair in pairs],
        [pair["target"] for pair in pairs],
        glossary,
        str(sample.get("target_lang") or ""),
    )
    return {
        "pairs": pairs,
        "findings": findings,
        "review_stats": {},
        "human_actions": [],
        "tm_used_count": sum(1 for pair in pairs if pair["from_tm"]),
        "delivery_status": "draft",
    }


def build_report(sample: dict[str, Any]) -> dict[str, Any]:
    """Run the existing metric functions over the offline replay sample."""
    _validate(sample)
    from eval.metrics.qa_density import compute_qa_density
    from eval.metrics.terminology import compute_terminology_metrics
    from eval.metrics.workflow import compute_workflow_metrics

    state = replay_state(sample)
    return {
        "schema_version": SCHEMA_VERSION,
        "sample_id": str(sample.get("sample_id") or ""),
        "sample_sha256": sample_sha256(sample),
        "segment_count": len(sample["segments"]),
        "max_segments": MAX_SEGMENTS,
        "target_lang": str(sample.get("target_lang") or ""),
        "mode": "offline-replay",
        "metrics": {
            "terminology": compute_terminology_metrics(
                state, sample.get("glossary") or []),
            "qa": compute_qa_density(state),
            "workflow": compute_workflow_metrics(state),
        },
    }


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
    parser.add_argument("--sample", default=str(DEFAULT_SAMPLE),
                        help="fixed sample JSON (default: bundled sample)")
    parser.add_argument("--json-out", default="", help="also write the JSON report here")
    args = parser.parse_args(argv)
    try:
        sample = load_sample(args.sample)
        text = render_report(build_report(sample))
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
