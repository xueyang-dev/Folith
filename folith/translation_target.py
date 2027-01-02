"""Deterministic acceptance checks for translation targets and deliveries."""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Sequence


_MODEL_PREFIX = re.compile(
    r"^(?:以下是(?:译文|翻译)|下面是(?:译文|翻译)|译文如下|"
    r"here(?:'s| is) the translation|translation)\s*[:：]",
    re.IGNORECASE,
)
_FENCE = re.compile(r"^\s*```[^\n]*(?:\n|$)", re.IGNORECASE)


def _issue(code: str, message: str, *, segment_index: Any = None) -> Dict[str, Any]:
    result = {"code": code, "message": message, "severity": "blocking"}
    if isinstance(segment_index, int) and not isinstance(segment_index, bool):
        result["segment_index"] = segment_index
    return result


def _carries_text(value: Any) -> bool:
    """A transport form carries the translation as a string somewhere inside it."""
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, dict):
        return bool(value) and (any(_carries_text(item) for item in value.values())
                                or any(str(key).strip() for key in value))
    if isinstance(value, list):
        return any(_carries_text(item) for item in value)
    return False


def _json_transport(value: str) -> bool:
    candidate = value.strip()
    if not candidate or candidate[0] not in "[{":
        return False
    try:
        parsed = json.loads(candidate)
    except (TypeError, ValueError):
        return False
    # 「[1]」「[12, 13]」是脚注编号，不是模型把译文包在 JSON 里：没有文字的数组不算。
    # 空的 {} / [] 仍然算（模型没给出任何东西）。
    return isinstance(parsed, (list, dict)) and (not parsed or _carries_text(parsed))


def is_translation_transport_wrapper(value: Any) -> bool:
    """Return whether a value is an unprocessed JSON/Markdown transport form."""
    if not isinstance(value, str):
        return True
    candidate = value.strip()
    if _FENCE.match(candidate):
        return True
    return _json_transport(candidate)


def validate_translation_target(
    source: Any,
    target: Any,
    *,
    segment_index: Any = None,
    allow_json: bool = False,
    allow_empty: bool = False,
) -> Dict[str, Any]:
    """Validate one ordinary prose target without invoking a model."""
    source_text = "" if source is None else str(source)
    target_text = "" if target is None else str(target)
    issues: List[Dict[str, Any]] = []
    if source_text.strip() and target is not None and not isinstance(target, str):
        issues.append(_issue("invalid_target_type", "正文段落译文必须是字符串",
                             segment_index=segment_index))
    elif not target_text.strip() and source_text.strip():
        issue = _issue("empty_target", "该段尚无译文，导出时译文留空" if allow_empty
                       else "正文段落译文不能为空",
                       segment_index=segment_index)
        if allow_empty:
            issue["severity"] = "actionable"
        issues.append(issue)
    elif (not allow_json and target_text.strip() != source_text.strip()
          and is_translation_transport_wrapper(target_text)):
        # 与原文一字不差的不是包装：原文本身就长这样（脚注编号、代码、数据行）。
        issues.append(_issue(
            "transport_wrapper",
            "译文仍是 JSON/Markdown transport wrapper，不能作为普通正文交付",
            segment_index=segment_index))
    elif not allow_json and _MODEL_PREFIX.match(target_text.strip()):
        issues.append(_issue(
            "model_explanation_prefix",
            "译文包含模型解释前缀，可能不是纯目标文本",
            segment_index=segment_index))
    blocking = any(issue["severity"] == "blocking" for issue in issues)
    return {"ok": not blocking, "blocking": blocking, "issues": issues}


def validate_translation_pairs(
    pairs: Sequence[Dict[str, Any]], *, allow_json: bool = False,
    allow_empty: bool = False,
) -> Dict[str, Any]:
    """Validate all pairs and return a serializable report with segment reasons."""
    from folith.tabular.pipeline import is_tabular_locked_pair  # noqa: PLC0415

    issues: List[Dict[str, Any]] = []
    locked_empty_count = 0
    for index, pair in enumerate(pairs or []):
        if not isinstance(pair, dict):
            issues.append(_issue("invalid_pair", "双语段落记录不是对象",
                                 segment_index=index))
            continue
        if is_tabular_locked_pair(pair) and not str(pair.get("target") or "").strip():
            locked_empty_count += 1
            continue
        report = validate_translation_target(
            pair.get("source"), pair.get("target"), segment_index=index,
            allow_json=allow_json or bool(pair.get("target_is_json")),
            allow_empty=allow_empty)
        issues.extend(report["issues"])
    result: Dict[str, Any] = {
        "ok": not any(issue["severity"] == "blocking" for issue in issues),
        "blocking": any(issue["severity"] == "blocking" for issue in issues),
        "issues": issues,
        "checked_pairs": len(pairs or []),
    }
    if locked_empty_count:
        result["locked_empty_count"] = locked_empty_count
    return result


def target_invariant_findings(report: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Convert a validation report into the project's review-queue shape."""
    findings = []
    for issue in report.get("issues") or []:
        index = issue.get("segment_index")
        findings.append({
            "segment_id": index,
            "segment_index": index,
            "type": "delivery_invariant",
            "severity": issue.get("severity", "blocking"),
            "category": "format_integrity",
            "summary": issue.get("message") or "译文未通过交付 invariant",
            "source_span": None,
            "target_span": None,
            "explanation": issue.get("message") or "目标文本不符合普通 prose 交付协议。",
            "recommendation": ("可以补译本段；当前导出会保留空白译文。"
                               if issue.get("code") == "empty_target" else
                               "重新解析或重新翻译该段；不要把模型原始 transport 响应写入交付产物。"),
            "confidence": None,
            "detector": "Translation Target Invariant",
            "diagnostic_version": 1,
            "reason": issue.get("message") or issue.get("code"),
            "invariant_code": issue.get("code"),
        })
    return findings
