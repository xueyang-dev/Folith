#!/usr/bin/env python3
"""Run one measurement *inside* a target revision's worktree.

The orchestrator starts this file with the kit's interpreter, but every module
that decides product behaviour (``core``, ``folith``) must come from the target
worktree.  That is why the target root is inserted at the front of ``sys.path``
before the first product import, and why the kit's helpers are prefixed
``uv_``: a target checkout cannot shadow them.

Subcommands: ``uv2`` (pipeline CPU + per-batch commit), ``uv3`` (request
capture for UV3/UV6) and ``uv5`` (20k export counts).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import zipfile
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

KIT_DIR = Path(__file__).resolve().parent
if str(KIT_DIR) not in sys.path:
    sys.path.append(str(KIT_DIR))

try:  # POSIX only; Windows has no ``resource`` module.
    import resource
except ImportError:  # pragma: no cover - exercised on Windows
    resource = None  # type: ignore[assignment]

import uv_provider  # noqa: E402
import uv_synth  # noqa: E402

XHTML = {"h": "http://www.w3.org/1999/xhtml"}
#: A blank immediately before closing punctuation (full-width or ASCII).
_EXTRA_SPACE_RE = re.compile(r"[ \t]+(?=[，。、；：！？）》」』”’…—]|[.,;:!?])")


def _prepare_target(target: Path) -> Path:
    target = Path(target).expanduser().resolve()
    if not (target / "core.py").is_file():
        raise SystemExit(f"not a Folith worktree: {target}")
    # Product code first; the kit directory stays available at the end.
    sys.path.insert(0, str(target / "scripts"))
    sys.path.insert(0, str(target))
    return target


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")


def _rusage_snapshot() -> dict:
    if resource is None:
        return {"user_s": 0.0, "sys_s": 0.0, "maxrss": 0}
    usage = resource.getrusage(resource.RUSAGE_SELF)
    return {"user_s": usage.ru_utime, "sys_s": usage.ru_stime,
            "maxrss": usage.ru_maxrss}


def _timing_points(core, storage: list[dict], lock) -> None:
    original = core._batch_timing

    def timing(job_id, stage, batch_id, phase, **metadata):
        if stage == "translation":
            with lock:
                storage.append({"batch": int(batch_id), "phase": str(phase),
                                "at": time.perf_counter(),
                                "metadata": metadata})
        return original(job_id, stage, batch_id, phase, **metadata)

    core._batch_timing = timing


def _group_batches(points: list[dict]) -> list[dict]:
    grouped: dict[int, dict[str, float]] = {}
    for point in points:
        grouped.setdefault(point["batch"], {})[point["phase"]] = point["at"]
    rows = []
    for batch in sorted(grouped):
        phases = grouped[batch]
        prepare = None
        if "worker_started" in phases and "result_ready" in phases:
            prepare = phases["result_ready"] - phases["worker_started"]
        commit = None
        if "commit_started" in phases and "commit_finished" in phases:
            commit = phases["commit_finished"] - phases["commit_started"]
        rows.append({"batch": batch,
                     "prepare_ms": None if prepare is None else prepare * 1000.0,
                     "commit_ms": None if commit is None else commit * 1000.0})
    return rows


def _series_stats(rows: list[dict], field: str, target_batch: int) -> dict:
    values = [(row["batch"], row[field]) for row in rows
              if row.get(field) is not None]
    by_batch = dict(values)
    ordered = [value for _, value in values]
    if not ordered:
        return {"count": 0, "batch_10_ms": None, "target_batch_ms": None,
                "early_median_ms": None, "late_median_ms": None,
                "slope_ms_per_batch": None}
    import statistics

    early = statistics.median(ordered[:50]) if len(ordered) >= 1 else None
    late = statistics.median(ordered[-50:]) if len(ordered) >= 1 else None
    # Least-squares slope over (batch index, value).
    xs = [batch for batch, _ in values]
    mean_x = sum(xs) / len(xs)
    mean_y = sum(ordered) / len(ordered)
    sxx = sum((x - mean_x) ** 2 for x in xs)
    sxy = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ordered))
    slope = (sxy / sxx) if sxx else None
    return {
        "count": len(ordered),
        "batch_10_ms": _round(by_batch.get(10)),
        "target_batch": target_batch,
        "target_batch_ms": _round(by_batch.get(target_batch)),
        "last_batch_ms": _round(ordered[-1]),
        "early_median_ms": _round(early),
        "late_median_ms": _round(late),
        "slope_ms_per_batch": None if slope is None else round(slope, 6),
        "p50_ms": _round(statistics.median(ordered)),
        "p95_ms": _round(_percentile(ordered, 0.95)),
        "max_ms": _round(max(ordered)),
    }


def _percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    if not ordered:
        return 0.0
    position = (len(ordered) - 1) * fraction
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    weight = position - lower
    return ordered[lower] * (1 - weight) + ordered[upper] * weight


def _round(value: float | None) -> float | None:
    return None if value is None else round(float(value), 3)


# --------------------------------------------------------------------------- #
# UV2 — 10k segments + 2000 terms, zero-latency pipeline
# --------------------------------------------------------------------------- #
def run_uv2(args: argparse.Namespace) -> int:
    import threading

    target = _prepare_target(Path(args.target))
    import core  # noqa: E402 - must resolve to the target worktree

    out_dir = Path(args.out_dir).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    core.OUTPUT_DIR = out_dir
    core.reset_tm_dir_cache()

    provider = uv_provider.RecordingProvider(record=False)
    core.call_llm = provider
    points: list[dict] = []
    lock = threading.Lock()
    _timing_points(core, points, lock)

    state = core.new_job_state("uv2-synthetic.docx")
    state["paras"] = uv_synth.paragraphs(args.segments)
    state["target_lang"] = "简体中文"
    state["source_lang"] = "English"
    glossary = uv_synth.glossary(args.terms)

    before = _rusage_snapshot()
    cpu_before = time.process_time()
    wall_started = time.perf_counter()
    result = core.translate_stage(
        state, "uv2-synthetic", glossary, "UVStub", "key", "stub-model",
        "简体中文", "", False,
        use_tm=False, batch_size=args.batch_size,
        max_batch_chars=1_000_000, translation_concurrency=1,
        knowledge_feedback=False, use_translation_cache=False,
        use_knowledge_cache=False,
    )
    wall = time.perf_counter() - wall_started
    cpu = time.process_time() - cpu_before
    after = _rusage_snapshot()

    rows = _group_batches(points)
    batches = int((result.get("batch_plan") or {}).get("batch_count") or 0)
    target_batch = min(2400, batches) if batches else 2400
    payload = {
        "ok": True,
        "uv": 2,
        "target": str(target),
        "segments": args.segments,
        "terms": args.terms,
        "batch_size": args.batch_size,
        "batches": batches,
        "pairs": len(result.get("pairs") or []),
        "wall_s": round(wall, 4),
        "cpu_s": round(cpu, 4),
        "cpu_rusage_s": round((after["user_s"] - before["user_s"])
                              + (after["sys_s"] - before["sys_s"]), 4),
        "process_maxrss_mb": round(after["maxrss"] / (1024 * 1024)
                                   if sys.platform == "darwin"
                                   else after["maxrss"] / 1024.0, 2),
        "commit": _series_stats(rows, "commit_ms", target_batch),
        "prepare": _series_stats(rows, "prepare_ms", target_batch),
        "commit_series": [[row["batch"], _round(row["commit_ms"])]
                          for row in rows if row.get("commit_ms") is not None],
        "prepare_series": [[row["batch"], _round(row["prepare_ms"])]
                           for row in rows if row.get("prepare_ms") is not None],
        "translation_failures": len(result.get("translation_failures") or []),
        "empty_targets": sum(not str(pair.get("target") or "").strip()
                             for pair in (result.get("pairs") or [])),
    }
    _write_json(Path(args.out), payload)
    print(json.dumps({"ok": True, "out": args.out, "batches": batches,
                      "cpu_s": payload["cpu_s"]}, ensure_ascii=False))
    return 0


# --------------------------------------------------------------------------- #
# UV3 / UV6 — capture every model request on a fixed chapter
# --------------------------------------------------------------------------- #
def run_uv3(args: argparse.Namespace) -> int:
    target = _prepare_target(Path(args.target))
    import core  # noqa: E402

    out_dir = Path(args.out_dir).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    core.OUTPUT_DIR = out_dir
    core.reset_tm_dir_cache()

    provider = uv_provider.RecordingProvider(record=True)
    core.call_llm = provider

    state = core.new_job_state("uv3-literary.txt")
    state["paras"] = uv_synth.literary_paragraphs()
    state["target_lang"] = "简体中文"
    state["source_lang"] = "English"
    if getattr(args, "strategy", "default") != "default":
        state["pipeline_config"] = {"batch_strategy": args.strategy}
    started = time.perf_counter()
    result = core.translate_stage(
        state, "uv3-literary", [], "UVStub", "key", "stub-model",
        "简体中文", "", bool(args.review),
        use_tm=False, batch_size=args.batch_size,
        max_batch_chars=2400, translation_concurrency=1,
        knowledge_feedback=bool(args.knowledge),
        use_translation_cache=False, use_knowledge_cache=False,
    )
    wall = time.perf_counter() - started
    calls = provider.snapshot()

    requests_path = Path(args.requests)
    requests_path.parent.mkdir(parents=True, exist_ok=True)
    with requests_path.open("w", encoding="utf-8") as handle:
        for call in calls:
            handle.write(json.dumps(call, ensure_ascii=False) + "\n")

    pairs = result.get("pairs") or []
    targets = [str(pair.get("target") or "") for pair in pairs]
    payload = {
        "ok": True,
        "uv": args.uv,
        "target": str(target),
        "chapter_paragraphs": len(state["paras"]),
        "batches": int((result.get("batch_plan") or {}).get("batch_count") or 0),
        "requests": len(calls),
        "requests_by_role": _count_by(calls, "role"),
        "wall_s": round(wall, 4),
        "pairs": len(pairs),
        "empty_targets": sum(not target.strip() for target in targets),
        "duplicate_targets": len(targets) - len(set(targets)),
        "pairs_payload": [{"source": pair.get("source"),
                           "target": pair.get("target")}
                          for pair in pairs],
        "request_digest": _digest(calls),
    }
    _write_json(Path(args.out), payload)
    print(json.dumps({"ok": True, "out": args.out, "requests": len(calls)},
                     ensure_ascii=False))
    return 0


def _count_by(items: list[dict], key: str) -> dict:
    counts: dict[str, int] = {}
    for item in items:
        value = str(item.get(key) or "")
        counts[value] = counts.get(value, 0) + 1
    return dict(sorted(counts.items()))


def _digest(calls: list[dict]) -> str:
    import hashlib

    digest = hashlib.sha256()
    for call in calls:
        digest.update(call["role"].encode("utf-8"))
        digest.update(b"\0")
        digest.update(call["system"].encode("utf-8"))
        digest.update(b"\0")
        digest.update(call["user"].encode("utf-8"))
        digest.update(b"\0")
    return digest.hexdigest()


# --------------------------------------------------------------------------- #
# UV5 — 20k-segment export counts
# --------------------------------------------------------------------------- #
def run_uv5(args: argparse.Namespace) -> int:
    target = _prepare_target(Path(args.target))
    import folith.epub as epub  # noqa: E402

    out_dir = Path(args.out_dir).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    source = uv_synth.build_epub(args.chapters, args.per_chapter)
    source_path = Path(args.source_out)
    source_path.parent.mkdir(parents=True, exist_ok=True)
    source_path.write_bytes(source)

    paragraphs, nodes, _media, warnings, _cover = epub._epub_source(source)
    node_by_ref = {node["ref"]: node for node in nodes
                   if node.get("kind") == "text"}
    pairs: list[dict] = []
    expected_quotes = 0
    body_index = 0
    for ref, text in enumerate(paragraphs):
        node = node_by_ref.get(ref) or {}
        role = str(node.get("role") or "body")
        if role == "heading" or uv_synth.is_contents_entry(text):
            parts = [uv_synth.translate_heading(text)]
        else:
            body_index += 1
            parts = uv_synth.translate_body_parts(body_index)
        expected_quotes += sum(uv_synth.count_quotes(part) for part in parts)
        for part in parts:
            pairs.append({"source": text, "target": part,
                          "epub_source_paragraphs": (ref,)})

    state = {
        "filename": "uv5-synthetic.epub",
        "book_title": "UV synthetic book",
        "target_lang": "简体中文",
        "source_lang": "English",
        "source_paras": list(paragraphs),
        "pairs": pairs,
    }
    started = time.perf_counter()
    data, report = epub.build_translation_epub(state, source)
    export_s = time.perf_counter() - started
    epub_path = Path(args.epub_out)
    epub_path.parent.mkdir(parents=True, exist_ok=True)
    epub_path.write_bytes(data)

    analysis = analyze_epub(data)
    exported_quotes = analysis["quote_count"]
    payload = {
        "ok": True,
        "uv": 5,
        "target": str(target),
        "chapters": args.chapters,
        "per_chapter": args.per_chapter,
        "source_paragraphs": len(paragraphs),
        "target_pairs": len(pairs),
        "export_s": round(export_s, 4),
        "epub_bytes": len(data),
        "warnings": list(warnings),
        "report": {key: report.get(key) for key in (
            "chapter_count", "linked_toc_count", "missing_translation_count",
            "unit_count", "paragraph_count", "heading_count") if key in report},
        "extra_space_before_punctuation": analysis["extra_spaces"],
        "extra_space_examples": analysis["extra_space_examples"],
        "expected_quotes": expected_quotes,
        "exported_quotes": exported_quotes,
        "dropped_quotes": max(0, expected_quotes - exported_quotes),
        "broken_links": analysis["broken_links"],
        "broken_link_examples": analysis["broken_link_examples"],
        "links_checked": analysis["links_checked"],
        "nav_entries": analysis["nav_entries"],
        "text_length": analysis["text_length"],
    }
    _write_json(Path(args.out), payload)
    print(json.dumps({"ok": True, "out": args.out,
                      "extra_spaces": payload["extra_space_before_punctuation"],
                      "dropped_quotes": payload["dropped_quotes"],
                      "broken_links": payload["broken_links"]},
                     ensure_ascii=False))
    return 0


def _xhtml_text(data: bytes) -> str:
    root = ET.fromstring(data)
    return "".join(root.itertext())


def analyze_epub(data: bytes) -> dict:
    """Count the three UV5 defects in an exported EPUB payload."""
    extra_spaces = 0
    extra_examples: list[str] = []
    quote_count = 0
    text_length = 0
    broken: list[str] = []
    links_checked = 0
    nav_entries = 0
    with zipfile.ZipFile(__import__("io").BytesIO(data)) as archive:
        names = set(archive.namelist())
        ids_by_file: dict[str, set[str]] = {}
        for name in names:
            if not name.endswith((".xhtml", ".html", ".htm")):
                continue
            try:
                root = ET.fromstring(archive.read(name))
            except ET.ParseError:
                continue
            ids_by_file[name] = {element.get("id") for element in root.iter()
                                 if element.get("id")}
        for name in sorted(names):
            if not name.endswith((".xhtml", ".html", ".htm")):
                continue
            root = ET.fromstring(archive.read(name))
            text = "".join(root.itertext())
            if name.rsplit("/", 1)[-1].startswith("chapter-"):
                text_length += len(text)
                quote_count += sum(text.count(char) for char in uv_synth.QUOTE_CHARS)
                for match in _EXTRA_SPACE_RE.finditer(text):
                    extra_spaces += 1
                    if len(extra_examples) < 5:
                        start = max(0, match.start() - 20)
                        extra_examples.append(text[start:match.end() + 10])
            for element in root.iter():
                if element.tag != f"{{{XHTML['h']}}}a":
                    continue
                href = element.get("href") or ""
                if not href or href.startswith(("http:", "https:", "mailto:")):
                    continue
                links_checked += 1
                if name.endswith("nav.xhtml"):
                    nav_entries += 1
                resolved = _resolve_href(name, href, names)
                if resolved is None:
                    if len(broken) < 10:
                        broken.append(f"{name}: {href}")
                    continue
                target_name, fragment = resolved
                if fragment and fragment not in ids_by_file.get(target_name, set()):
                    if len(broken) < 10:
                        broken.append(f"{name}: {href} (missing #{fragment})")
    return {
        "extra_spaces": extra_spaces,
        "extra_space_examples": extra_examples,
        "quote_count": quote_count,
        "text_length": text_length,
        "broken_links": len(broken),
        "broken_link_examples": broken,
        "links_checked": links_checked,
        "nav_entries": nav_entries,
    }


def _resolve_href(source_name: str, href: str, names: set[str]) -> tuple[str, str] | None:
    from urllib.parse import unquote, urlsplit

    parts = urlsplit(href)
    if parts.scheme or parts.netloc:
        return None
    base = source_name.rsplit("/", 1)[0] if "/" in source_name else ""
    if parts.path:
        target = _normalize_path(f"{base}/{parts.path}" if base else parts.path)
    else:
        target = source_name
    if target not in names:
        return None
    return target, unquote(parts.fragment)


def _normalize_path(path: str) -> str:
    parts: list[str] = []
    for piece in path.split("/"):
        if piece in ("", "."):
            continue
        if piece == "..":
            if parts:
                parts.pop()
            continue
        parts.append(piece)
    return "/".join(parts)


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="UV kit worker (target revision)")
    sub = parser.add_subparsers(dest="command", required=True)

    uv2 = sub.add_parser("uv2")
    uv2.add_argument("--target", required=True)
    uv2.add_argument("--out", required=True)
    uv2.add_argument("--out-dir", required=True)
    uv2.add_argument("--segments", type=int, default=10_000)
    uv2.add_argument("--terms", type=int, default=2_000)
    uv2.add_argument("--batch-size", type=int, default=4)

    uv3 = sub.add_parser("uv3")
    uv3.add_argument("--target", required=True)
    uv3.add_argument("--out", required=True)
    uv3.add_argument("--requests", required=True)
    uv3.add_argument("--out-dir", required=True)
    uv3.add_argument("--uv", type=int, default=3)
    uv3.add_argument("--batch-size", type=int, default=4)
    uv3.add_argument("--review", action="store_true")
    uv3.add_argument("--knowledge", action="store_true")
    uv3.add_argument("--strategy", default="default",
                     choices=("default", "sentence", "paragraph"))

    uv5 = sub.add_parser("uv5")
    uv5.add_argument("--target", required=True)
    uv5.add_argument("--out", required=True)
    uv5.add_argument("--out-dir", required=True)
    uv5.add_argument("--chapters", type=int, default=20)
    uv5.add_argument("--per-chapter", type=int, default=1_000)
    uv5.add_argument("--epub-out", required=True)
    uv5.add_argument("--source-out", required=True)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    os.environ.setdefault("FOLITH_QT_NONINTERACTIVE", "1")
    os.environ["FOLITH_QT_SETTINGS_DIR"] = str(
        Path(args.out_dir).expanduser().resolve() / "settings")
    if args.command == "uv2":
        return run_uv2(args)
    if args.command == "uv3":
        return run_uv3(args)
    if args.command == "uv5":
        return run_uv5(args)
    raise SystemExit(f"unknown command: {args.command}")


if __name__ == "__main__":
    sys.exit(main())
