"""Data contract and loader for the capability rubric eval (#975).

Only schema, validation and synthetic samples live in Git.  Real source
documents, translations and judge transcripts belong in the ignored local
``eval/results/`` tree.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Tuple

SCHEMA_VERSION = "capability-eval-v1"

#: Seven capability slices from the issue scope (the issue body also mentions
#: nine in one acceptance bullet; the evaluator implements the seven named
#: capability slices and records that discrepancy in README.md).
CAPABILITIES: Tuple[Tuple[str, str], ...] = (
    ("contextual_sense", "语境分译"),
    ("terminology_traceability", "术语溯源与构词明示"),
    ("syntax_subject", "句法重组与主语保持"),
    ("contrast_limitation", "对照与限定逻辑"),
    ("cross_paragraph_imagery", "跨段意象呼应"),
    ("intertextual_attribution", "互文与引述归属"),
    ("modality_stance", "情态强度与评价立场"),
)
CAPABILITY_KEYS = tuple(key for key, _label in CAPABILITIES)
CAPABILITY_LABELS = dict(CAPABILITIES)

#: Four failure attribution buckets from #975.
FAILURE_ATTRIBUTIONS: Tuple[Tuple[str, str], ...] = (
    ("initial_translation_solvable", "初译可解"),
    ("needs_context_decision", "需语境决策"),
    ("needs_post_translation_review", "需译后回查"),
    ("needs_deep_semantic_review", "需深层语义审校"),
)
FAILURE_ATTRIBUTION_KEYS = tuple(key for key, _label in FAILURE_ATTRIBUTIONS)
FAILURE_ATTRIBUTION_LABELS = dict(FAILURE_ATTRIBUTIONS)

ASSERTION_TYPES = ("term_set", "determiner", "quotes", "entity")


class CapabilityItemError(ValueError):
    """A capability item does not satisfy the committed format contract."""

    def __init__(self, message: str, *, path: str = "") -> None:
        super().__init__(f"{path}: {message}" if path else message)
        self.path = path


def _text(value: Any) -> str:
    return str(value or "").strip()


def _require_str(obj: Mapping[str, Any], key: str, path: str, *, nonempty: bool = True) -> str:
    if key not in obj:
        raise CapabilityItemError(f"missing required field {key!r}", path=path)
    value = obj[key]
    if not isinstance(value, str) or (nonempty and not value.strip()):
        raise CapabilityItemError(f"{key!r} must be a{' non-empty' if nonempty else ''} string", path=path)
    return value


def _str_list(value: Any, path: str, *, nonempty: bool = True) -> List[str]:
    if not isinstance(value, list):
        raise CapabilityItemError("must be a list of strings", path=path)
    result: List[str] = []
    for index, item in enumerate(value):
        if not isinstance(item, str) or not item.strip():
            raise CapabilityItemError("must contain non-empty strings", path=f"{path}[{index}]")
        result.append(item)
    if nonempty and not result:
        raise CapabilityItemError("must not be empty", path=path)
    return result


def _quote_pairs(value: Any, path: str) -> List[Tuple[str, str]]:
    if not isinstance(value, list) or not value:
        raise CapabilityItemError("must be a non-empty list of [open, close] pairs", path=path)
    pairs: List[Tuple[str, str]] = []
    for index, pair in enumerate(value):
        if (not isinstance(pair, (list, tuple)) or len(pair) != 2
                or not all(isinstance(part, str) and part for part in pair)):
            raise CapabilityItemError("each quote pair must be two non-empty strings", path=f"{path}[{index}]")
        pairs.append((pair[0], pair[1]))
    return pairs


def _validate_terms(value: Any, path: str, *, kind: str) -> None:
    if kind == "term_set":
        terms = value.get("terms")
        if not isinstance(terms, list) or not terms:
            raise CapabilityItemError("term_set requires a non-empty 'terms' list", path=path)
    elif kind == "entity":
        terms = [value]
        # entity has direct allowed/forbidden or is a single term.
        if "name" in value and not isinstance(value.get("name"), str):
            raise CapabilityItemError("'name' must be a string", path=f"{path}.name")
    else:
        raise CapabilityItemError(f"unsupported kind {kind!r}", path=path)
    for index, term in enumerate(terms):
        term_path = f"{path}.terms[{index}]" if kind == "term_set" else path
        if not isinstance(term, Mapping):
            raise CapabilityItemError("must be an object", path=term_path)
        if "name" in term and not isinstance(term["name"], str):
            raise CapabilityItemError("'name' must be a string", path=f"{term_path}.name")
        _str_list(term.get("allowed"), f"{term_path}.allowed")
        if "forbidden" in term:
            _str_list(term["forbidden"], f"{term_path}.forbidden")
        if "required" in term and not isinstance(term["required"], bool):
            raise CapabilityItemError("'required' must be a boolean", path=f"{term_path}.required")


def _validate_assertion(assertion: Any, index: int, item_path: str) -> None:
    path = f"{item_path}.deterministic[{index}]"
    if not isinstance(assertion, Mapping):
        raise CapabilityItemError("assertion must be an object", path=path)
    kind = assertion.get("type")
    if kind not in ASSERTION_TYPES:
        raise CapabilityItemError(
            f"unknown assertion type {kind!r} (expected one of {', '.join(ASSERTION_TYPES)})",
            path=f"{path}.type")
    if "id" in assertion and not isinstance(assertion["id"], str):
        raise CapabilityItemError("'id' must be a string", path=f"{path}.id")
    if "failure_attribution" in assertion:
        if assertion["failure_attribution"] not in FAILURE_ATTRIBUTION_KEYS:
            raise CapabilityItemError(
                "invalid failure_attribution", path=f"{path}.failure_attribution")
    if kind in ("term_set", "entity"):
        _validate_terms(assertion, path, kind=kind)
    elif kind == "determiner":
        _str_list(assertion.get("allowed"), f"{path}.allowed")
        if "forbidden" in assertion:
            _str_list(assertion["forbidden"], f"{path}.forbidden")
        if "required" in assertion and not isinstance(assertion["required"], bool):
            raise CapabilityItemError("'required' must be a boolean", path=f"{path}.required")
    elif kind == "quotes":
        allowed_pairs = assertion.get("allowed_pairs")
        _quote_pairs(allowed_pairs, f"{path}.allowed_pairs")
        if "forbidden_pairs" in assertion:
            _quote_pairs(assertion["forbidden_pairs"], f"{path}.forbidden_pairs")
        required = assertion.get("required_quoted", [])
        if not isinstance(required, list):
            raise CapabilityItemError("'required_quoted' must be a list", path=f"{path}.required_quoted")
        for pos, entry in enumerate(required):
            entry_path = f"{path}.required_quoted[{pos}]"
            if not isinstance(entry, Mapping):
                raise CapabilityItemError("must be an object", path=entry_path)
            _str_list(entry.get("allowed_contents"), f"{entry_path}.allowed_contents")
            if "allowed_pairs" in entry:
                _quote_pairs(entry["allowed_pairs"], f"{entry_path}.allowed_pairs")


def validate_capability_item(item: Any, *, index: int | None = None) -> Dict[str, Any]:
    """Validate one item and return a shallow copy; raises CapabilityItemError."""
    label = f"item[{index}]" if index is not None else "item"
    if not isinstance(item, Mapping):
        raise CapabilityItemError("item must be an object", path=label)
    path = _text(item.get("id")) or label
    if item.get("schema_version") != SCHEMA_VERSION:
        raise CapabilityItemError(
            f"schema_version must be {SCHEMA_VERSION!r}", path=f"{path}.schema_version")
    _require_str(item, "id", path)
    capability = _require_str(item, "capability", path)
    if capability not in CAPABILITY_KEYS:
        raise CapabilityItemError(
            f"unknown capability {capability!r}", path=f"{path}.capability")
    _require_str(item, "source", path)
    if "context" in item and not isinstance(item["context"], Mapping):
        raise CapabilityItemError("'context' must be an object", path=f"{path}.context")
    if "group" in item and not isinstance(item["group"], str):
        raise CapabilityItemError("'group' must be a string", path=f"{path}.group")
    if "failure_attribution" in item:
        if item["failure_attribution"] not in FAILURE_ATTRIBUTION_KEYS:
            raise CapabilityItemError(
                "invalid failure_attribution", path=f"{path}.failure_attribution")
    deterministic = item.get("deterministic")
    if not isinstance(deterministic, list) or not deterministic:
        raise CapabilityItemError("requires a non-empty 'deterministic' list", path=path)
    for idx, assertion in enumerate(deterministic):
        _validate_assertion(assertion, idx, path)
    rubric = item.get("rubric")
    if not isinstance(rubric, list) or not rubric:
        raise CapabilityItemError("requires a non-empty 'rubric' list", path=path)
    seen: set[str] = set()
    for idx, criterion in enumerate(rubric):
        criterion_path = f"{path}.rubric[{idx}]"
        if not isinstance(criterion, Mapping):
            raise CapabilityItemError("must be an object", path=criterion_path)
        cid = _require_str(criterion, "criterion_id", criterion_path)
        if cid in seen:
            raise CapabilityItemError(f"duplicate criterion_id {cid!r}", path=criterion_path)
        seen.add(cid)
        _require_str(criterion, "description", criterion_path)
        if "required" in criterion and not isinstance(criterion["required"], bool):
            raise CapabilityItemError("'required' must be a boolean", path=f"{criterion_path}.required")
        if "failure_attribution" in criterion:
            if criterion["failure_attribution"] not in FAILURE_ATTRIBUTION_KEYS:
                raise CapabilityItemError(
                    "invalid failure_attribution", path=f"{criterion_path}.failure_attribution")
    return dict(item)


def validate_items(items: Iterable[Any]) -> List[Dict[str, Any]]:
    result: List[Dict[str, Any]] = []
    seen: set[str] = set()
    for index, item in enumerate(items):
        validated = validate_capability_item(item, index=index)
        item_id = str(validated["id"])
        if item_id in seen:
            raise CapabilityItemError(f"duplicate item id {item_id!r}", path=f"item[{index}].id")
        seen.add(item_id)
        result.append(validated)
    if not result:
        raise CapabilityItemError("no capability items found")
    return result


def _read_json_or_jsonl(path: Path) -> Any:
    raw = path.read_text(encoding="utf-8").strip()
    if not raw:
        raise CapabilityItemError("file is empty", path=str(path))
    if path.suffix.lower() == ".jsonl":
        return [json.loads(line) for line in raw.splitlines() if line.strip()]
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return [json.loads(line) for line in raw.splitlines() if line.strip()]


def load_items(path: str | Path) -> List[Dict[str, Any]]:
    """Load and validate an item JSON array/object or JSONL file."""
    p = Path(path)
    data = _read_json_or_jsonl(p)
    if isinstance(data, Mapping) and "items" in data:
        data = data["items"]
    if not isinstance(data, list):
        raise CapabilityItemError("items file must contain a list or {'items': [...]}", path=str(p))
    return validate_items(data)


def run_index_value(row: Mapping[str, Any], path: str = "") -> Any:
    """Read the canonical ``run_index`` field (0 when absent)."""
    if "run_index" not in row:
        return 0
    value = row["run_index"]
    if value is None or value == "":
        return 0
    if isinstance(value, bool):
        raise CapabilityItemError(
            "run_index must be a non-negative number or non-empty string",
            path=f"{path}.run_index" if path else "")
    if isinstance(value, int):
        if value < 0:
            raise CapabilityItemError(
                "run_index must be non-negative",
                path=f"{path}.run_index" if path else "")
        return value
    if isinstance(value, str) and value.strip():
        return value.strip()
    raise CapabilityItemError(
        "run_index must be a non-negative number or non-empty string",
        path=f"{path}.run_index" if path else "")


def run_sort_key(value: Any) -> Tuple[int, Any]:
    return (0, value) if isinstance(value, int) and not isinstance(value, bool) else (1, str(value))


def hypothesis_runs(entry: Any, item_id: str, *, path: str = "") -> List[Dict[str, Any]]:
    """Normalize one item's hypothesis entry (or run list) and reject duplicates."""
    if entry is None:
        return []
    raw: List[Any]
    default_group = ""
    if isinstance(entry, str):
        raw = [entry]
    elif isinstance(entry, Mapping):
        if "runs" in entry and isinstance(entry["runs"], list):
            raw = list(entry["runs"])
            default_group = str(entry.get("group") or "")
        else:
            raw = [entry]
    elif isinstance(entry, (list, tuple)):
        raw = list(entry)
    else:
        raise CapabilityItemError(
            f"hypothesis entry for item {item_id!r} must be an object, string, or list",
            path=path)
    runs: List[Dict[str, Any]] = []
    for position, item in enumerate(raw):
        if isinstance(item, str):
            candidate: Mapping[str, Any] = {"hypothesis": item}
        elif isinstance(item, Mapping):
            candidate = item
        else:
            raise CapabilityItemError(
                f"hypothesis run {position} for item {item_id!r} must be an object or string",
                path=path)
        hypothesis = candidate.get("hypothesis")
        if hypothesis is None:
            hypothesis = ""
        if not isinstance(hypothesis, str):
            raise CapabilityItemError(
                f"hypothesis for item {item_id!r} must be a string", path=path)
        group = candidate.get("group", default_group)
        if group is None:
            group = ""
        if not isinstance(group, str):
            raise CapabilityItemError(
                f"group for item {item_id!r} must be a string", path=path)
        runs.append({
            "hypothesis": hypothesis,
            "run_index": run_index_value(candidate, path),
            "group": group,
        })
    seen: set[str] = set()
    for run in runs:
        key = str(run["run_index"])
        if key in seen:
            raise CapabilityItemError(
                f"duplicate hypothesis for item {item_id!r} run {run['run_index']!r}",
                path=path)
        seen.add(key)
    runs.sort(key=lambda run: run_sort_key(run["run_index"]))
    return runs


def load_hypotheses(path: str | Path) -> Dict[str, Any]:
    """Load candidate outputs keyed by item id; keep every ``run_index``.

    A single run per item is returned as its entry object (legacy shape);
    repeated runs are returned as a list ordered by ``run_index``.  Only the
    canonical ``run_index`` key is recognized; duplicate
    ``(item_id, run_index)`` rows are rejected by the same normalizer used by
    the scorer.
    """
    p = Path(path)
    data = _read_json_or_jsonl(p)
    grouped: Dict[str, Any] = {}
    if isinstance(data, Mapping):
        if "hypotheses" in data and isinstance(data["hypotheses"], list):
            raw_by_item: Dict[str, List[Any]] = {}
            for index, row in enumerate(data["hypotheses"]):
                row_path = f"{p}.hypotheses[{index}]"
                if not isinstance(row, Mapping):
                    raise CapabilityItemError("hypothesis row must be an object", path=row_path)
                item_id = _require_str(row, "item_id", row_path)
                raw_by_item.setdefault(item_id, []).append(row)
            for item_id, entries in raw_by_item.items():
                grouped[item_id] = entries
        else:
            for item_id, value in data.items():
                key = str(item_id)
                if isinstance(value, list):
                    entries: List[Any] = []
                    for index, row in enumerate(value):
                        row_path = f"{p}.{key}[{index}]"
                        if not isinstance(row, (Mapping, str)):
                            raise CapabilityItemError(
                                "hypothesis row must be an object", path=row_path)
                        if isinstance(row, Mapping) and "item_id" in row:
                            declared = _require_str(row, "item_id", row_path)
                            if declared != key:
                                raise CapabilityItemError(
                                    "item_id does not match mapping key", path=row_path)
                        entries.append(row)
                    grouped[key] = entries
                else:
                    if isinstance(value, Mapping) and "item_id" in value:
                        declared = _require_str(value, "item_id", f"{p}.{key}")
                        if declared != key:
                            raise CapabilityItemError(
                                "item_id does not match mapping key", path=f"{p}.{key}")
                    grouped[key] = value
    elif isinstance(data, list):
        raw_by_item = {}
        for index, row in enumerate(data):
            row_path = f"{p}[{index}]"
            if not isinstance(row, Mapping):
                raise CapabilityItemError("hypothesis row must be an object", path=row_path)
            item_id = _require_str(row, "item_id", row_path)
            raw_by_item.setdefault(item_id, []).append(row)
        grouped = raw_by_item
    else:
        raise CapabilityItemError("hypotheses must be a JSON object or list", path=str(p))

    result: Dict[str, Any] = {}
    for item_id, entry in grouped.items():
        runs = hypothesis_runs(entry, item_id, path=str(p))
        if not runs:
            result[item_id] = []
        else:
            result[item_id] = runs[0] if len(runs) == 1 else runs
    return result
