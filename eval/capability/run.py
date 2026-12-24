"""Offline-capable runner for the capability rubric eval (#975).

Usage:
    python eval/capability/run.py validate --items <items.jsonl>
    python eval/capability/run.py score --items <items.jsonl> \
        --hypotheses <hypotheses.jsonl> [--judge-responses <replay.json>]

The CLI never performs network calls.  Live E3 runs inject a transport into
``scoring.score_items``; the CLI replay path is for offline tests and
reproducible scoring tables.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Sequence

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from eval.capability.contract import (  # noqa: E402
    CAPABILITY_KEYS, FAILURE_ATTRIBUTION_KEYS, CapabilityItemError,
    load_hypotheses, load_items,
)
from eval.capability.judges import DEFAULT_JUDGE_SPECS  # noqa: E402
from eval.capability.scorer import score_items  # noqa: E402


def _response_map(path: str | Path) -> Dict[str, Dict[str, Any]]:
    raw = Path(path).read_text(encoding="utf-8")
    data = json.loads(raw)
    if not isinstance(data, Mapping):
        raise ValueError("judge responses must be a JSON object keyed by item id")
    result: Dict[str, Dict[str, Any]] = {}
    for item_id, responses in data.items():
        if not isinstance(responses, Mapping):
            raise ValueError(f"judge responses for {item_id!r} must be an object")
        result[str(item_id)] = {str(key): value for key, value in responses.items()}
    return result


def _replay_transport(responses: Mapping[str, Mapping[str, Any]],
                      items: Sequence[Mapping[str, Any]],
                      hypotheses: Mapping[str, Any]):
    lookup = {}
    for item in items:
        item_id = str(item.get("id") or "")
        entry = hypotheses.get(item_id)
        entries = entry if isinstance(entry, list) else [entry]
        for run in entries:
            if isinstance(run, Mapping):
                hypothesis = run.get("hypothesis") or ""
                run_index = run.get("run_index", 0)
            else:
                hypothesis = run or ""
                run_index = 0
            lookup[(
                str(item.get("source") or ""),
                str(hypothesis),
                str(run_index),
            )] = item_id

    def _vendor_response(rows: Any, spec: Mapping[str, str]) -> Any:
        if not isinstance(rows, Mapping):
            return None
        for key in (spec.get("judge_id"), spec.get("vendor")):
            if key and key in rows:
                return rows[key]
        return None

    def transport(spec, _system: str, user: str, run_index: Any = 0):
        payload = json.loads(user)
        item_id = lookup.get((
            str(payload.get("source") or ""),
            str(payload.get("hypothesis") or ""),
            str(run_index),
        ))
        if item_id is None:
            raise KeyError("no matching item/run for judge replay")
        rows = None
        for key in (item_id, f"{item_id}#{run_index}", f"{item_id}:{run_index}"):
            candidate = responses.get(key)
            if isinstance(candidate, Mapping):
                rows = candidate
                break
        if not isinstance(rows, Mapping):
            raise KeyError(f"no judge responses for {item_id!r} run {run_index!r}")
        direct = _vendor_response(rows, spec)
        if direct is not None:
            return direct
        nested = rows.get(str(run_index))
        nested_response = _vendor_response(nested, spec)
        if nested_response is not None:
            return nested_response
        raise KeyError(
            f"no response for judge {spec.get('judge_id')!r} on {item_id!r} "
            f"run {run_index!r}")
    return transport


def _emit(payload: Mapping[str, Any], output: Optional[str]) -> None:
    text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if output:
        Path(output).parent.mkdir(parents=True, exist_ok=True)
        Path(output).write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Capability rubric eval (#975)")
    sub = parser.add_subparsers(dest="command", required=True)
    validate = sub.add_parser("validate", help="validate an item file against the contract")
    validate.add_argument("--items", required=True)
    score = sub.add_parser("score", help="score hypotheses with deterministic checks and replay judges")
    score.add_argument("--items", required=True)
    score.add_argument("--hypotheses", required=True)
    score.add_argument("--judge-responses", default=None)
    score.add_argument("--expected-runs", type=int, default=3)
    score.add_argument("--output", default=None)
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        items = load_items(args.items)
        if args.command == "validate":
            counts = {key: 0 for key in CAPABILITY_KEYS}
            attributions = {key: 0 for key in FAILURE_ATTRIBUTION_KEYS}
            for item in items:
                counts[str(item["capability"])] += 1
                attribution = str(item.get("failure_attribution") or "")
                if attribution in attributions:
                    attributions[attribution] += 1
            _emit({"ok": True, "item_count": len(items),
                   "capabilities": counts,
                   "failure_attributions": attributions}, None)
            return 0
        hypotheses = load_hypotheses(args.hypotheses)
        transport = None
        judge_specs = None
        if args.judge_responses:
            responses = _response_map(args.judge_responses)
            judge_specs = list(DEFAULT_JUDGE_SPECS)
            transport = _replay_transport(responses, items, hypotheses)
        scored = score_items(items, hypotheses, judge_specs=judge_specs,
                             transport=transport,
                             expected_runs=args.expected_runs)
        _emit(scored, args.output)
        return 0
    except (CapabilityItemError, ValueError, OSError, KeyError, json.JSONDecodeError) as exc:
        _emit({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, None)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
