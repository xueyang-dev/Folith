"""Reuse/continue/new-task decisions for ``folith run`` (#1056).

When ``run`` resolves to an existing task, the effective configuration that
produced (or is producing) it can differ from the request: another model, a
different preset or style, different batching.  The old CLI compared only a
subset of fields and silently returned the old result, so a caller switching
models could not tell that the saved translation was still task A's.

This module keeps the decision, the effective-config diff and the disclosure
shape independent from the CLI entry point:

* :func:`snapshot_history` projects an existing task state into public,
  credential-free effective values (including roles and inferred preset/style);
* :func:`snapshot_requested` projects the requested contract and role report
  into the same shape;
* :func:`differences` lists only fields present on both sides that differ;
* :func:`evaluate_run` classifies the request as ``reuse`` / ``continue`` /
  ``new`` / ``conflict`` and never writes anything;
* :func:`variant_job_id` derives the deterministic id for an explicit new task
  without adding any field to the persisted state format.

Secrets never enter a snapshot: only public fields and sanitized base URLs are
projected.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Callable, Mapping, Optional

_MISSING = object()

_PRESET_KEYS = {"fast": "快速", "standard": "标准", "precise": "学术增强"}
_PRESET_FIELDS = (
    "auto_term", "use_tm", "enable_understanding", "enable_review",
    "strict_terminology_governance", "segmentation_mode",
    "translation_concurrency", "batch_size", "max_batch_chars",
    "knowledge_feedback",
)
_FIELD_ORDER = (
    "provider", "model", "base_url", "reasoning_effort",
    "preset", "style", "target_lang",
    "auto_term", "use_tm", "enable_understanding", "enable_review",
    "strict_terminology_governance", "segmentation_mode",
    "translation_concurrency", "batch_size", "max_batch_chars",
    "knowledge_feedback", "batch_strategy", "translation_theory",
    "ocr_mode", "ocr_engine", "ocr_language",
)
_FIELD_LABELS = {
    "provider": "提供商",
    "model": "模型",
    "base_url": "API 地址",
    "reasoning_effort": "推理强度",
    "preset": "预设",
    "style": "风格",
    "target_lang": "目标语言",
    "auto_term": "自动术语",
    "use_tm": "翻译记忆",
    "enable_understanding": "文档理解",
    "enable_review": "独立审校",
    "strict_terminology_governance": "严格术语治理",
    "segmentation_mode": "分段模式",
    "translation_concurrency": "并发数",
    "batch_size": "每批段数",
    "max_batch_chars": "每批字符上限",
    "knowledge_feedback": "知识反馈",
    "batch_strategy": "组批策略",
    "translation_theory": "翻译理论",
    "ocr_mode": "OCR 模式",
    "ocr_engine": "OCR 引擎",
    "ocr_language": "OCR 语言",
}
_ROLE_ORDER = ("reviewer", "auxiliary")
_ROLE_LABELS = {"translation": "翻译", "reviewer": "审校", "auxiliary": "辅助"}
_ROLE_VALUE_LABELS = {"provider": "提供商", "model": "模型", "base_url": "API 地址"}
_ROLE_VALUE_ORDER = ("provider", "model", "base_url")
_ACTION_LABELS = {
    "new": "新翻译",
    "continue": "继续未完成任务",
    "reuse": "复用已有结果",
    "conflict": "配置冲突（需显式选择）",
}


def _text(value: Any) -> str:
    return "" if value is None else str(value)


def _canonical_base_url(provider: Any, raw: Any) -> str:
    """Resolved, credential-free endpoint used for comparison and display."""
    from folith import model_roles  # noqa: PLC0415

    provider_text = _text(provider).strip()
    raw_text = _text(raw).strip()
    try:
        import core  # noqa: PLC0415
        resolved = core.resolve_openai_base_url(provider_text, raw_text or None) or ""
    except Exception:  # noqa: BLE001 - malformed URL is reported as-is, redacted
        resolved = raw_text
    return model_roles.public_base_url(resolved)


def _infer_style(style_rules: Any, *, target_lang: str = "", source_lang: str = "") -> Optional[str]:
    """Map saved style rules back to a profile id / default / custom."""
    if style_rules is None:
        return None
    text = _text(style_rules).strip()
    if not text:
        return None
    from folith import style_profile  # noqa: PLC0415
    from folith.application.settings import DEFAULT_STYLE_RULES  # noqa: PLC0415

    matches: list[tuple[int, str]] = []
    if DEFAULT_STYLE_RULES and DEFAULT_STYLE_RULES in text:
        matches.append((len(DEFAULT_STYLE_RULES), ""))
    for style_id, meta in style_profile.STYLE_PROFILES.items():
        base = "；".join(meta.get("rules") or []) + "。"
        if base and base in text:
            matches.append((len(base), style_id))
    if matches:
        return max(matches, key=lambda item: item[0])[1]
    return "custom"


def _infer_preset(values: Mapping[str, Any]) -> Optional[str]:
    if not all(key in values and values[key] is not None for key in _PRESET_FIELDS):
        return None
    from folith.application.task_setup import STRATEGY_PRESETS, batch_params  # noqa: PLC0415

    for key, label in _PRESET_KEYS.items():
        cfg = STRATEGY_PRESETS.get(label)
        if not isinstance(cfg, Mapping):
            continue
        batch_size, max_chars = batch_params(cfg)
        expected = {**cfg, "batch_size": batch_size, "max_batch_chars": max_chars}
        if all(values.get(field) == expected.get(field) for field in _PRESET_FIELDS):
            return key
    return "custom"


def _pick(saved: Mapping[str, Any], state: Mapping[str, Any],
          saved_key: str, state_keys: tuple[str, ...]) -> Any:
    if saved_key in saved:
        value = saved[saved_key]
        if value is not None:
            return value
    for key in state_keys:
        if key in state and state[key] is not None:
            return state[key]
    return _MISSING


def _role_snapshot(mapping: Any, *, provider: str = "", model: str = "") -> Optional[dict[str, str]]:
    if not isinstance(mapping, Mapping):
        if not provider and not model:
            return None
        mapping = {}
    role_provider = _text(mapping.get("provider") if "provider" in mapping else provider).strip()
    role_model = _text(mapping.get("model") if "model" in mapping else model).strip()
    if not role_provider and not role_model:
        return None
    result: dict[str, str] = {}
    if role_provider:
        result["provider"] = role_provider
    if role_model:
        result["model"] = role_model
    base_url = _canonical_base_url(role_provider or provider,
                                   mapping.get("base_url") if "base_url" in mapping else "")
    if base_url:
        result["base_url"] = base_url
    return result


def snapshot_history(state: Optional[Mapping[str, Any]]) -> dict[str, Any]:
    """Public effective values recorded by an existing task state."""
    if not isinstance(state, Mapping):
        return {}
    saved_raw = state.get("pipeline_config")
    saved: Mapping[str, Any] = saved_raw if isinstance(saved_raw, Mapping) else {}
    values: dict[str, Any] = {}

    def put(key: str, value: Any) -> None:
        if value is not _MISSING and value is not None:
            values[key] = value

    put("target_lang", _pick(saved, state, "target_lang", ("target_lang",)))
    put("auto_term", _pick(saved, state, "auto_term", ("auto_term",)))
    put("use_tm", _pick(saved, state, "use_tm", ("use_tm",)))
    put("enable_understanding", _pick(
        saved, state, "enable_understanding", ("enable_understanding",)))
    put("enable_review", _pick(saved, state, "enable_review", ("enable_review",)))
    put("strict_terminology_governance", _pick(
        saved, state, "strict_terminology_governance",
        ("strict_terminology_governance", "quality_mode")))
    put("segmentation_mode", _pick(
        saved, state, "segmentation_mode", ("segmentation_mode",)))
    put("translation_concurrency", _pick(
        saved, state, "translation_concurrency", ("translation_concurrency",)))
    put("batch_size", _pick(saved, state, "batch_size", ()))
    put("max_batch_chars", _pick(saved, state, "max_batch_chars", ()))
    put("knowledge_feedback", _pick(
        saved, state, "knowledge_feedback", ("knowledge_feedback",)))
    put("batch_strategy", _pick(saved, state, "batch_strategy", ("batch_strategy",)))
    put("translation_theory", _pick(
        saved, state, "translation_theory", ("translation_theory", "theory")))
    put("reasoning_effort", _pick(saved, state, "reasoning_effort", ()))
    # OCR choices are compared only when the existing task recorded them.  An
    # old task with an empty legacy language keeps its compatibility behavior
    # instead of being flagged against a newly derived default.
    saved_ocr = state.get("ocr_config") if isinstance(state.get("ocr_config"), Mapping) else {}
    for public, saved_key in (("ocr_mode", "ocr_mode"), ("ocr_engine", "ocr_backend"),
                              ("ocr_language", "ocr_language")):
        if saved_key in saved and saved.get(saved_key) is not None:
            value = saved.get(saved_key)
        elif saved_key in saved_ocr and saved_ocr.get(saved_key) is not None:
            value = saved_ocr.get(saved_key)
        elif saved_key in state and state.get(saved_key) is not None:
            value = state.get(saved_key)
        else:
            value = _MISSING
        if value is _MISSING or value is None or str(value).strip() == "":
            continue
        put(public, value)

    translator = saved.get("translator") if isinstance(saved.get("translator"), Mapping) else None
    state_translator = (state.get("translator_config")
                        if isinstance(state.get("translator_config"), Mapping) else None)
    legacy = saved if saved.get("provider") or saved.get("model") else (
        state if state.get("provider") or state.get("model") else None)
    source = next((
        item for item in (translator, state_translator, legacy)
        if isinstance(item, Mapping)
        and (_text(item.get("provider")).strip() or _text(item.get("model")).strip())
    ), {})
    translation_role = _role_snapshot(
        source,
        provider=_text(source.get("provider")).strip(),
        model=_text(source.get("model")).strip())
    if translation_role:
        for key in ("provider", "model"):
            if key in translation_role:
                values[key] = translation_role[key]
        if translation_role.get("base_url"):
            values["base_url"] = translation_role["base_url"]

    roles: dict[str, dict[str, str]] = {}
    if translation_role:
        roles["translation"] = dict(translation_role)
    reviewer = saved.get("reviewer") if isinstance(saved.get("reviewer"), Mapping) else (
        state.get("reviewer_config") if isinstance(state.get("reviewer_config"), Mapping) else None)
    if (isinstance(reviewer, Mapping)
            and (_text(reviewer.get("provider")).strip()
                 or _text(reviewer.get("model")).strip())):
        reviewer_role = _role_snapshot(reviewer)
    else:
        reviewer_role = dict(translation_role) if translation_role else None
    if reviewer_role:
        roles["reviewer"] = reviewer_role
    auxiliary = state.get("auxiliary_config") if isinstance(
        state.get("auxiliary_config"), Mapping) and state.get("auxiliary_config") else None
    if (isinstance(auxiliary, Mapping)
            and (_text(auxiliary.get("provider")).strip()
                 or _text(auxiliary.get("model")).strip())):
        auxiliary_role = _role_snapshot(auxiliary)
    else:
        auxiliary_role = dict(translation_role) if translation_role else None
    if auxiliary_role:
        roles["auxiliary"] = auxiliary_role
    if roles:
        values["roles"] = roles

    style_rules = _pick(saved, state, "style_rules", ("style_rules",))
    auto_style = state.get("style_rules_auto_literary")
    if (isinstance(auto_style, Mapping)
            and isinstance(auto_style.get("from"), str)
            and auto_style.get("from").strip()):
        style_rules = auto_style["from"]
    style = _infer_style(
        None if style_rules is _MISSING else style_rules,
        target_lang=_text(values.get("target_lang")),
        source_lang=_text(state.get("source_lang")))
    if style is not None:
        values["style"] = style
    preset = _infer_preset(values)
    if preset is not None:
        values["preset"] = preset
    return values


def snapshot_requested(contract: Any, *, preset: str, style_id: Optional[str],
                       role_report: Optional[Mapping[str, Any]] = None,
                       explicit_ocr: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
    """Public effective values requested by this invocation."""
    values: dict[str, Any] = {
        "provider": _text(getattr(contract, "provider", "")),
        "model": _text(getattr(contract, "model", "")),
        "base_url": _canonical_base_url(
            getattr(contract, "provider", ""),
            getattr(contract, "translator_base_url", "")),
        "reasoning_effort": _text(getattr(contract, "reasoning_effort", "")),
        "preset": _text(preset),
        "style": _text(style_id),
        "target_lang": _text(getattr(contract, "target_lang", "")),
        "auto_term": bool(getattr(contract, "auto_term", False)),
        "use_tm": bool(getattr(contract, "use_tm", False)),
        "enable_understanding": getattr(contract, "enable_understanding", None),
        "enable_review": bool(getattr(contract, "enable_review", False)),
        "strict_terminology_governance": bool(
            getattr(contract, "strict_terminology_governance", False)),
        "segmentation_mode": _text(getattr(contract, "segmentation_mode", "")),
        "translation_concurrency": int(
            getattr(contract, "translation_concurrency", 0) or 0),
        "batch_size": int(getattr(contract, "batch_size", 0) or 0),
        "max_batch_chars": int(getattr(contract, "max_batch_chars", 0) or 0),
        "knowledge_feedback": bool(getattr(contract, "knowledge_feedback", False)),
        "batch_strategy": _text(getattr(contract, "batch_strategy", "")),
        "translation_theory": _text(getattr(contract, "translation_theory", "")),
    }
    # Only explicitly supplied OCR options participate in the reuse diff, so
    # resuming without repeating them keeps the task's recorded choices.
    if isinstance(explicit_ocr, Mapping):
        for public, key in (("ocr_mode", "ocr_mode"), ("ocr_engine", "ocr_backend"),
                            ("ocr_language", "ocr_language")):
            if key in explicit_ocr and explicit_ocr.get(key) is not None:
                values[public] = _text(explicit_ocr.get(key))
    roles: dict[str, dict[str, str]] = {}
    report_roles = (role_report or {}).get("roles") if isinstance(role_report, Mapping) else {}
    if isinstance(report_roles, Mapping):
        for role in ("translation", "reviewer", "auxiliary"):
            info = report_roles.get(role)
            if not isinstance(info, Mapping):
                continue
            role_values: dict[str, str] = {}
            provider = _text(info.get("provider")).strip()
            model = _text(info.get("model")).strip()
            if provider:
                role_values["provider"] = provider
            if model:
                role_values["model"] = model
            base_url = _canonical_base_url(provider, info.get("base_url") or "")
            if base_url:
                role_values["base_url"] = base_url
            if role_values:
                roles[role] = role_values
    if "translation" not in roles and values["provider"] and values["model"]:
        roles["translation"] = {
            "provider": values["provider"],
            "model": values["model"],
            **({"base_url": values["base_url"]} if values["base_url"] else {}),
        }
    if roles:
        values["roles"] = roles
    return values


def _role_active(snapshot: Mapping[str, Any], role: str) -> bool:
    if role == "reviewer":
        return bool(snapshot.get("enable_review"))
    if role == "auxiliary":
        return any(bool(snapshot.get(key)) for key in (
            "auto_term", "enable_understanding", "knowledge_feedback",
            "strict_terminology_governance"))
    return True


def _same_role(left: Any, right: Any) -> bool:
    if not isinstance(left, Mapping) or not isinstance(right, Mapping):
        return not left and not right
    return all(left.get(key) == right.get(key) for key in _ROLE_VALUE_ORDER)


def _diff_entry(field: str, label: str, history: Any, requested: Any) -> dict[str, Any]:
    return {"field": field, "label": label, "history": history, "requested": requested}


def differences(history: Mapping[str, Any],
                requested: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Fields present on both sides whose effective values differ."""
    result: list[dict[str, Any]] = []
    for field in _FIELD_ORDER:
        if field not in history or field not in requested:
            continue
        if history.get(field) != requested.get(field):
            result.append(_diff_entry(
                field, _FIELD_LABELS.get(field, field),
                history.get(field), requested.get(field)))

    history_roles = history.get("roles") if isinstance(history.get("roles"), Mapping) else {}
    requested_roles = requested.get("roles") if isinstance(requested.get("roles"), Mapping) else {}
    for role in _ROLE_ORDER:
        if not (_role_active(history, role) or _role_active(requested, role)):
            continue
        old_role = history_roles.get(role)
        new_role = requested_roles.get(role)
        if not isinstance(old_role, Mapping) or not isinstance(new_role, Mapping):
            continue
        old_translation = history_roles.get("translation")
        new_translation = requested_roles.get("translation")
        if (_same_role(old_role, old_translation)
                and _same_role(new_role, new_translation)):
            continue
        for key in _ROLE_VALUE_ORDER:
            if key not in old_role or key not in new_role:
                continue
            if old_role.get(key) != new_role.get(key):
                result.append(_diff_entry(
                    f"{role}.{key}",
                    f"{_ROLE_LABELS.get(role, role)}{_ROLE_VALUE_LABELS[key]}",
                    old_role.get(key), new_role.get(key)))
    return result


def conflict_field_names(items: list[Mapping[str, Any]]) -> list[str]:
    names = [str(item.get("field") or "") for item in items if item.get("field")]
    if "style" in names and "style_rules" not in names:
        names.append("style_rules")
    return names


def variant_key(contract: Any, requested: Mapping[str, Any], *,
                preset: str, style_id: Optional[str]) -> str:
    """Stable public fingerprint for an explicitly separate task variant."""
    from folith.application.settings import SECRET_FIELDS  # noqa: PLC0415

    payload = dict(contract.to_dict()) if hasattr(contract, "to_dict") else {}
    for secret in SECRET_FIELDS:
        payload.pop(secret, None)
    payload["_preset"] = _text(preset)
    payload["_style"] = _text(style_id)
    payload["_roles"] = requested.get("roles") or {}
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                           separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def variant_job_id(core: Any, data: bytes, *, project_id: Optional[str],
                   target_lang: str, variant: str) -> str:
    """Deterministic job id for a separate task with the same content context."""
    base = core.task_job_id(data, project_id=project_id, target_lang=target_lang)
    context = core.task_context(project_id, target_lang, None)
    candidate = base
    for index in range(16):
        parts = [base, variant] + ([str(index)] if index else [])
        candidate = hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()[:16]
        state = core.load_job_state(candidate)
        if state is None or core.task_matches_context(state, context):
            return candidate
    return candidate


def _existing_view(job_id: str, state: Optional[Mapping[str, Any]],
                   summary: Any, snapshot: Mapping[str, Any],
                   complete: bool) -> dict[str, Any]:
    view: dict[str, Any] = {
        "job_id": job_id,
        "status": str(getattr(summary, "status", "") or ""),
        "status_label": str(getattr(summary, "status_label", "") or ""),
        "complete": bool(complete),
    }
    if isinstance(state, Mapping):
        view["filename"] = _text(state.get("filename"))
    for field in _FIELD_ORDER:
        if field in snapshot:
            view[field] = snapshot[field]
    if snapshot.get("roles"):
        view["roles"] = snapshot["roles"]
    return view


def _action(*, new_task: bool, target_exists: bool, existing_present: bool,
            existing_complete: bool, has_differences: bool,
            reuse_existing: bool) -> str:
    if new_task:
        if not target_exists:
            return "new"
        if has_differences:
            return "conflict"
        return "reuse" if existing_complete else "continue"
    if not existing_present:
        return "new"
    if existing_complete:
        if not has_differences or reuse_existing:
            return "reuse"
        return "conflict"
    if not has_differences or reuse_existing:
        return "continue"
    return "conflict"


def evaluate_run(*, core: Any, data: bytes, data_dir: Any,
                 project_id: Optional[str], target_lang: str,
                 contract: Any, preset: str, style_id: Optional[str],
                 role_report: Optional[Mapping[str, Any]] = None,
                 reuse_existing: bool = False, new_task: bool = False,
                 is_complete: Optional[Callable[[str], bool]] = None,
                 explicit_ocr: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
    """Resolve identity + reuse decision without writing or calling a model."""
    from folith.application.read_models import get_job  # noqa: PLC0415

    def complete(job_id: str) -> bool:
        if is_complete is None:
            return False
        try:
            return bool(is_complete(job_id))
        except Exception:  # noqa: BLE001 - a liveness probe never blocks the plan
            return False

    default_id = core.resolve_task_id(
        data, project_id=project_id, target_lang=target_lang)
    default_state = core.load_job_state(default_id)
    default_summary = get_job(default_id, output_dir=data_dir)
    default_present = isinstance(default_state, Mapping) or default_summary is not None

    requested = snapshot_requested(
        contract, preset=preset, style_id=style_id, role_report=role_report,
        explicit_ocr=explicit_ocr)
    variant = ""
    target_id = default_id
    if new_task and default_present:
        variant = variant_key(contract, requested, preset=preset, style_id=style_id)
        target_id = variant_job_id(
            core, data, project_id=project_id, target_lang=target_lang, variant=variant)
    target_state = default_state if target_id == default_id else core.load_job_state(target_id)
    target_summary = default_summary if target_id == default_id else get_job(
        target_id, output_dir=data_dir)
    target_present = isinstance(target_state, Mapping) or target_summary is not None
    preserved_id = (default_id if new_task and target_id != default_id and default_present
                    else None)

    if new_task and target_id != default_id and not target_present:
        history_id, history_state, history_summary = default_id, default_state, default_summary
    else:
        history_id, history_state, history_summary = target_id, target_state, target_summary
    existing_present = isinstance(history_state, Mapping) or history_summary is not None
    history = snapshot_history(history_state) if isinstance(history_state, Mapping) else {}
    diffs = differences(history, requested) if existing_present and history else []
    existing_complete = complete(history_id) if existing_present else False

    action = _action(
        new_task=new_task, target_exists=target_present,
        existing_present=existing_present, existing_complete=existing_complete,
        has_differences=bool(diffs), reuse_existing=reuse_existing)
    source_id = history_id if action in {"reuse", "continue"} else None
    resolution: dict[str, Any] = {
        "action": action,
        "action_label": _ACTION_LABELS[action],
        "requires_choice": action == "conflict",
        "will_call_model": action in {"new", "continue"},
        "target_job_id": target_id,
        "source_job_id": source_id,
        "existing_job_id": history_id if existing_present else None,
        "preserved_job_id": preserved_id,
        "existing_complete": bool(existing_complete) if existing_present else False,
        "existing_task": (_existing_view(
            history_id, history_state, history_summary, history, existing_complete)
            if existing_present else None),
        "requested": requested,
        "differences": diffs,
        "conflict_fields": conflict_field_names(diffs),
        "choices": ["--reuse-existing", "--new-task"] if action == "conflict" else [],
    }
    return {
        "default_job_id": default_id,
        "target_job_id": target_id,
        "variant": variant,
        "target_state": target_state,
        "target_summary": target_summary,
        "resolution": resolution,
    }


def format_value(field: str, value: Any) -> str:
    """Human-readable rendering for one effective-config value."""
    if field == "preset":
        key = _text(value)
        return {"fast": "快速 (fast)", "standard": "标准 (standard)",
                "precise": "精细 (precise)", "custom": "自定义"}.get(key, key or "-")
    if field == "style":
        key = _text(value)
        if key == "":
            return "默认"
        if key == "custom":
            return "自定义"
        try:
            from folith import style_profile  # noqa: PLC0415
            name = (style_profile.STYLE_PROFILES.get(key) or {}).get("name") or ""
        except Exception:  # noqa: BLE001
            name = ""
        return f"{key}（{name}）" if name else key
    if isinstance(value, bool):
        return "是" if value else "否"
    if value is None or value == "":
        return "（未记录）"
    return str(value)
