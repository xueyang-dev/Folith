"""Shared role-model resolution and egress disclosure for GUI and CLI (#1051).

The connection library stores three maps:

* ``connections`` -- saved connection profiles (credentials + endpoint);
* ``connection_roles`` -- role -> profile id (translation/reviewer/auxiliary/vision);
* ``connection_models`` -- role -> model override on top of that profile;
  it does not apply to another connection named on the command line.

A legacy top-level profile and top-level ``reviewer`` object remain supported.
Both the CLI and the application start path resolve roles through
``resolve_targets`` / ``build_role_report`` so dry-run, ``doctor``, saved task
configuration and actual worker kwargs cannot disagree.  Public projections
never contain an API key or a credential-bearing URL.
"""
from __future__ import annotations

from typing import Any, Mapping, Optional

from . import model_roles, privacy_mode
from .model_connections import connection_may_forward, environment_key

ROLE_ORDER = ("translation", "reviewer", "auxiliary", "vision")
ROLE_LABELS = {
    "translation": "翻译",
    "reviewer": "审校",
    "auxiliary": "辅助",
    "vision": "视觉/OCR",
}
ROLE_PURPOSES = {
    "translation": "translation",
    "reviewer": "review",
    "auxiliary": "auxiliary",
    "vision": "vision",
}
ROLE_CONDITIONS = {
    "translation": "总是启用（必需角色）",
    "reviewer": "任务启用独立审校时（--preset precise / enable_review=true / 任务已要求审校）",
    "auxiliary": "auto_term、enable_understanding、knowledge_feedback 或严格术语治理任一启用时",
    "vision": "仅 PDF 等可能扫描源且 OCR 后端为在线视觉理解时（条件性，未启用不拦截）",
}


class RoleResolutionError(ValueError):
    """Missing/incomplete saved role connection with CLI-compatible code."""

    def __init__(self, code: str, message: str, *, hint: str = "") -> None:
        super().__init__(message)
        self.code = str(code)
        self.hint = str(hint)


def _text(value: Any) -> str:
    return str(value or "").strip()


def _find_connection(profile: Mapping[str, Any], needle: str) -> Optional[Mapping[str, Any]]:
    needle = _text(needle)
    if not needle:
        return None
    for row in profile.get("connections") or []:
        if isinstance(row, Mapping) and (
                _text(row.get("id")) == needle or _text(row.get("name")) == needle):
            return row
    return None


def _resolved_url(provider: str, raw: str) -> str:
    if not provider:
        return _text(raw)
    try:
        import core
        return core.resolve_openai_base_url(provider, raw or None) or ""
    except Exception:  # noqa: BLE001 - malformed URL is reported as a value, not raised here
        return _text(raw)


def _target_from_profile(profile: Mapping[str, Any], role: str, *,
                         source: str, model_override: str = "",
                         top_profile: Optional[Mapping[str, Any]] = None) -> dict:
    provider = _text(profile.get("provider"))
    model = _text(model_override) or _text(profile.get("model"))
    label = _text(profile.get("name") or profile.get("id")) or f"{provider} · {model}"
    key = _text(profile.get("api_key"))
    if not key and provider:
        key = environment_key(provider)
    base_url = _text(profile.get("base_url"))
    return {
        "role": role,
        "provider": provider,
        "model": model,
        "api_key": key,
        "base_url": base_url,
        "resolved_base_url": _resolved_url(provider, base_url),
        "connection": label,
        "connection_id": _text(profile.get("id")),
        "source": source,
        "configured": True,
        "may_forward": connection_may_forward(profile),
        "reasoning_effort": _text(
            profile.get("reasoning_effort")
            or ((top_profile or {}).get("reasoning_effort")
                if role == "translation" else "")),
    }


def _fallback_target(translation: Mapping[str, Any], role: str, *, source: str = "same_as_translation") -> dict:
    return {
        **{key: translation.get(key) for key in (
            "provider", "model", "api_key", "base_url", "resolved_base_url",
            "connection", "connection_id", "may_forward", "reasoning_effort")},
        "role": role,
        "source": source,
        "configured": False,
    }


def _require_complete(target: Mapping[str, Any], role: str) -> None:
    label = ROLE_LABELS[role]
    provider = _text(target.get("provider"))
    model = _text(target.get("model"))
    if not provider or not model or (
            provider != "Local Gateway" and not _text(target.get("api_key"))):
        connection = _text(target.get("connection")) or f"{provider} · {model}"
        raise RoleResolutionError(
            "connection_missing",
            f"{label}角色连接 {connection} 不完整：缺少提供商、模型或 API Key。",
            hint="在桌面端补全该连接，或用该角色对应的 --*-connection 重新选择。")


def resolve_targets(profile: Optional[Mapping[str, Any]], *,
                    overrides: Optional[Mapping[str, Optional[str]]] = None,
                    ocr_profile: Optional[Mapping[str, Any]] = None) -> dict[str, dict]:
    """Resolve all four roles from saved connections/profile and CLI overrides."""
    profile = profile if isinstance(profile, Mapping) else {}
    overrides = overrides if isinstance(overrides, Mapping) else {}
    roles = profile.get("connection_roles")
    roles = roles if isinstance(roles, Mapping) else {}
    role_models = profile.get("connection_models")
    role_models = role_models if isinstance(role_models, Mapping) else {}

    def select(role: str, override_name: Optional[str]) -> Optional[Mapping[str, Any]]:
        if override_name:
            picked = _find_connection(profile, str(override_name))
            if picked is None:
                raise RoleResolutionError(
                    "connection_missing",
                    f"找不到已保存连接：{override_name}（角色：{ROLE_LABELS[role]}）。",
                    hint="用 folith connections --json 查看已保存连接，或检查角色连接参数。")
            return picked
        selected_id = _text(roles.get(role))
        if selected_id:
            return _find_connection(profile, selected_id)
        return None

    def role_model(role: str) -> str:
        # The saved model belongs to the connection saved for that role.  Another
        # connection named on the command line brings its own model.
        name = overrides.get(role)
        picked = _find_connection(profile, str(name)) if name else None
        if name and _text((picked or {}).get("id")) != _text(roles.get(role)):
            return ""
        return _text(role_models.get(role))

    export: dict[str, dict] = {}
    translation_override = overrides.get("translation")
    selected = select("translation", translation_override)
    if selected is not None:
        source = ("cli:--connection" if translation_override
                  else "saved:connection_roles.translation")
        translation = _target_from_profile(
            selected, "translation", source=source,
            model_override=role_model("translation"),
            top_profile=profile)
    elif (not translation_override and _text(profile.get("provider"))
          and _text(profile.get("model"))):
        translation = _target_from_profile(
            profile, "translation", source="saved:legacy_profile",
            model_override=role_model("translation"),
            top_profile=profile)
    else:
        raise RoleResolutionError(
            "connection_missing",
            "尚未配置翻译模型连接；请用 --connection 指定已保存连接，或在桌面端保存连接。",
            hint="CLI 不会自行决定匿名/公共网络连接。")
    _require_complete(translation, "translation")
    export["translation"] = translation

    # Reviewer: explicit role override > saved reviewer role > legacy reviewer
    # > same endpoint/model as translation.
    reviewer_override = overrides.get("reviewer")
    selected = select("reviewer", reviewer_override)
    if selected is not None:
        source = ("cli:--reviewer-connection" if reviewer_override
                  else "saved:connection_roles.reviewer")
        reviewer = _target_from_profile(
            selected, "reviewer", source=source,
            model_override=role_model("reviewer"))
    elif not reviewer_override and isinstance(profile.get("reviewer"), Mapping) \
            and _text(profile["reviewer"].get("provider")) \
            and _text(profile["reviewer"].get("model")):
        reviewer = _target_from_profile(
            profile["reviewer"], "reviewer", source="saved:legacy_reviewer",
            model_override=role_model("reviewer"))
    else:
        reviewer = _fallback_target(translation, "reviewer")
    if reviewer["configured"]:
        _require_complete(reviewer, "reviewer")
    export["reviewer"] = reviewer

    # Auxiliary: explicit override > saved auxiliary role > translation fallback.
    aux_override = overrides.get("auxiliary")
    selected = select("auxiliary", aux_override)
    if selected is not None:
        source = ("cli:--auxiliary-connection" if aux_override
                  else "saved:connection_roles.auxiliary")
        auxiliary = _target_from_profile(
            selected, "auxiliary", source=source,
            model_override=role_model("auxiliary"))
    else:
        auxiliary = _fallback_target(translation, "auxiliary")
    if auxiliary["configured"]:
        _require_complete(auxiliary, "auxiliary")
    export["auxiliary"] = auxiliary

    # Vision/OCR: explicit override > saved vision role > saved OCR profile >
    # translation fallback (conditional role; disabled tasks don't block).
    vision_override = overrides.get("vision")
    selected = select("vision", vision_override)
    if selected is not None:
        source = ("cli:--vision-connection" if vision_override
                  else "saved:connection_roles.vision")
        vision = _target_from_profile(
            selected, "vision", source=source,
            model_override=role_model("vision"))
    elif not vision_override and isinstance(ocr_profile, Mapping) \
            and _text(ocr_profile.get("provider")) and _text(ocr_profile.get("model")):
        vision = _target_from_profile(
            ocr_profile, "vision", source="saved:ocr_profile",
            model_override=role_model("vision"))
    else:
        vision = _fallback_target(translation, "vision")
    if vision["configured"]:
        _require_complete(vision, "vision")
    export["vision"] = vision
    return export


def translation_provider_values(target: Mapping[str, Any]) -> dict[str, Any]:
    """SettingsSources provider_profile layer for the resolved translation role."""
    return {
        "provider": _text(target.get("provider")),
        "model": _text(target.get("model")),
        "api_key": _text(target.get("api_key")),
        "translator_base_url": target.get("base_url") or None,
        "reasoning_effort": _text(target.get("reasoning_effort")),
    }


def contract_explicit_values(targets: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """Reviewer/auxiliary/vision values for the shared JobConfig/worker path."""
    values: dict[str, Any] = {}
    reviewer = targets["reviewer"]
    if reviewer.get("configured"):
        values.update({
            "reviewer_mode": "separate",
            "reviewer_provider": reviewer["provider"],
            "reviewer_model": reviewer["model"],
            "reviewer_api_key": reviewer["api_key"],
            "reviewer_base_url": reviewer.get("base_url") or "",
        })
    else:
        values["reviewer_mode"] = "same"
    auxiliary = targets["auxiliary"]
    if auxiliary.get("configured"):
        values.update({
            "auxiliary_provider": auxiliary["provider"],
            "auxiliary_model": auxiliary["model"],
            "auxiliary_api_key": auxiliary["api_key"],
            "auxiliary_base_url": auxiliary.get("base_url") or "",
        })
    vision = targets["vision"]
    if vision.get("configured"):
        resolved = vision.get("resolved_base_url") or vision.get("base_url") or ""
        if resolved:
            values["ocr_online"] = {
                "provider": vision["provider"],
                "model": vision["model"],
                "base_url": resolved,
            }
    return values


def auxiliary_kwargs_from_explicit(explicit: Optional[Mapping[str, Any]]) -> dict[str, Any]:
    """Read role-resolved auxiliary kwargs from a settings explicit layer."""
    explicit = explicit if isinstance(explicit, Mapping) else {}
    mapping = (
        ("auxiliary_provider", "auxiliary_provider"),
        ("auxiliary_model", "auxiliary_model"),
        ("auxiliary_api_key", "auxiliary_api_key"),
        ("auxiliary_base_url", "auxiliary_base_url"),
    )
    if not any(explicit.get(src) for src in (
            "auxiliary_provider", "auxiliary_model", "auxiliary_base_url")):
        return {}
    return {
        dst: explicit[src] for src, dst in mapping
        if src in explicit and explicit.get(src) is not None
    }


def _condition_values(contract: Any, state: Optional[Mapping[str, Any]]) -> dict[str, Any]:
    state = state if isinstance(state, Mapping) else {}
    saved = state.get("pipeline_config")
    saved = saved if isinstance(saved, Mapping) else {}

    def value(name: str, default: Any) -> Any:
        raw = getattr(contract, name, None) if contract is not None else None
        if raw is not None:
            return raw
        if name in saved:
            return saved[name]
        if name in state:
            return state[name]
        return default

    review_required = bool(
        value("enable_review", False)
        or state.get("translation_core_review_required")
        or saved.get("translation_core_review_required"))
    review_enabled = bool(value("enable_review", False)) or review_required
    auto_term = bool(value("auto_term", True))
    understanding_raw = value("enable_understanding", None)
    if understanding_raw is None:
        understanding = bool(state.get("profile_done") or state.get("understanding_done")
                             or state.get("quality_mode") or saved.get("enable_understanding"))
    else:
        understanding = bool(understanding_raw)
    knowledge = bool(value("knowledge_feedback", True))
    strict = bool(value("strict_terminology_governance", False))
    aux_enabled = bool(auto_term or understanding or knowledge or strict)
    ocr_backend = str(value("ocr_backend", "online") or "online").lower()
    ocr_mode = str(value("ocr_mode", "auto") or "auto").lower()
    return {
        "translation": True,
        "reviewer": review_enabled,
        "auxiliary": aux_enabled,
        "vision": False,  # source-dependent, filled by build_role_report
        "_ocr_backend": ocr_backend,
        "_ocr_mode": ocr_mode,
    }


def build_role_report(targets: Mapping[str, Mapping[str, Any]], *,
                      contract: Any = None,
                      state: Optional[Mapping[str, Any]] = None,
                      source_kind: str = "",
                      features: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
    """Public, secret-free role disclosure with egress/privacy status."""
    conditions = _condition_values(contract, state)
    if isinstance(features, Mapping):
        conditions.update({role: bool(features[role]) for role in ROLE_ORDER
                           if role in features})
        if "enable_review" in features:
            conditions["reviewer"] = bool(features["enable_review"])
        aux_features = (
            "auto_term", "enable_understanding",
            "knowledge_feedback", "strict_terminology_governance",
        )
        if any(name in features for name in aux_features):
            conditions["auxiliary"] = any(
                bool(features.get(name, False)) for name in aux_features)
        for key in ("_ocr_backend", "_ocr_mode"):
            if key in features:
                conditions[key] = features[key]
    filename = source_kind or str((state or {}).get("filename") or "")
    is_pdf = str(filename).lower().endswith(".pdf")
    ocr_enabled = bool(
        is_pdf and conditions.get("_ocr_backend", "online") != "tesseract"
        and conditions.get("_ocr_mode", "auto") != "off")
    enabled_map = {
        "translation": True,
        "reviewer": bool(conditions["reviewer"]),
        "auxiliary": bool(conditions["auxiliary"]),
        "vision": ocr_enabled,
    }
    roles: dict[str, dict[str, Any]] = {}
    for role in ROLE_ORDER:
        target = targets.get(role) or {}
        provider = _text(target.get("provider"))
        model = _text(target.get("model"))
        configured = bool(target.get("configured"))
        if provider and model:
            egress = privacy_mode.egress_assessment(
                provider, target.get("base_url") or "",
                may_forward=bool(target.get("may_forward")))
        else:
            egress = {
                "online": False, "endpoint_local": False, "may_forward": False,
                "forwards_to_cloud": False, "egress": "unknown",
                "egress_note": "角色未解析出可用连接。",
            }
        enabled = enabled_map[role]
        reason = ""
        if enabled and provider and model:
            reason = privacy_mode.privacy_mode_blocks(
                ROLE_PURPOSES[role], provider=provider,
                base_url=target.get("base_url") or "",
                may_forward=bool(target.get("may_forward")),
                use_configured_marker=False)
        roles[role] = {
            "role": role,
            "label": ROLE_LABELS[role],
            "enabled": enabled,
            "required": enabled,
            "condition": ROLE_CONDITIONS[role],
            "configured": configured,
            "connection": _text(target.get("connection")),
            "provider": provider,
            "model": model,
            "base_url": model_roles.public_base_url(
                target.get("resolved_base_url") or target.get("base_url") or ""),
            "source": _text(target.get("source")),
            "credential_configured": bool(
                target.get("api_key") or provider == "Local Gateway"),
            "online": bool(egress["online"]) if (provider or model) else False,
            "network_required": bool(enabled and egress["online"]),
            "endpoint_local": bool(egress["endpoint_local"]),
            "may_forward": bool(egress["may_forward"]),
            "forwards_to_cloud": bool(egress["forwards_to_cloud"]),
            "egress": str(egress["egress"]),
            "egress_note": str(egress["egress_note"]),
            "privacy_blocked": bool(reason),
            "privacy_reason": reason,
        }
    active = [roles[role] for role in ROLE_ORDER
              if roles[role]["enabled"] and (roles[role]["provider"] or roles[role]["model"])]
    enabled_roles = [role for role in ROLE_ORDER if enabled_map[role]]
    blocked_roles = [role for role in enabled_roles if roles[role]["privacy_blocked"]]
    online_roles = [role for role in enabled_roles if roles[role]["network_required"]]
    online = any(info["online"] for info in active)
    endpoint_local = bool(active) and all(info["endpoint_local"] for info in active)
    may_forward = any(info["may_forward"] for info in active)
    forwards = any(info["forwards_to_cloud"] for info in active)
    egress_values = [info["egress"] for info in active]
    if "external" in egress_values:
        egress = "external"
    elif "local_declared_forwarding" in egress_values:
        egress = "local_declared_forwarding"
    elif egress_values and all(value == "local_endpoint_unconfirmed" for value in egress_values):
        egress = "local_endpoint_unconfirmed"
    else:
        egress = "unknown"
    if len(active) == 1:
        egress_note = active[0]["egress_note"]
    else:
        notes = [
            f"{info['label']}（{info['egress']}）"
            for info in active
            if info["egress"] in {"external", "local_declared_forwarding",
                                  "local_endpoint_unconfirmed"}
        ]
        egress_note = (
            "按角色披露外发目标：" + "、".join(notes)
            + "。本机端点无法确认是否转发到外部，已标记转发的本机网关"
              "也不得解读为「不会外发」。"
            if notes else "按角色披露：各启用角色的地址见 roles。"
        )
    reasons = list(dict.fromkeys(
        roles[role]["privacy_reason"] for role in blocked_roles
        if roles[role]["privacy_reason"]))
    privacy_reason = "；".join(reasons)
    if blocked_roles and privacy_reason:
        labels = "、".join(ROLE_LABELS[role] for role in blocked_roles)
        privacy_reason = f"隐私模式已开启，必需角色受阻（{labels}）：{privacy_reason}"
    return {
        "roles": roles,
        "enabled_roles": enabled_roles,
        "blocked_roles": blocked_roles,
        "online_roles": online_roles,
        "online": bool(online),
        "online_required": bool(online),
        "endpoint_local": endpoint_local,
        "may_forward": bool(may_forward),
        "forwards_to_cloud": bool(forwards),
        "egress": egress,
        "egress_note": egress_note,
        "privacy_blocked": bool(blocked_roles),
        "privacy_reason": privacy_reason,
    }


def report_for_saved_profile(profile: Optional[Mapping[str, Any]], *,
                             ocr_profile: Optional[Mapping[str, Any]] = None,
                             features: Optional[Mapping[str, Any]] = None,
                             overrides: Optional[Mapping[str, Optional[str]]] = None,
                             source_kind: str = "") -> dict[str, Any]:
    """Convenience: resolve saved roles and build a disclosure report."""
    targets = resolve_targets(profile, overrides=overrides, ocr_profile=ocr_profile)
    return build_role_report(
        targets, features=features, source_kind=source_kind)
