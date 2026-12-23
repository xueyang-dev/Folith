"""Local model service detection and one-click connection helpers (#489).

Detects locally running Ollama and LM Studio services over loopback HTTP with
short timeouts and system-proxy bypass, probes per-model capabilities when the
service exposes them (reporting ``"unknown"`` when not advertised), and maps
detected models onto Folith's existing multi-connection / role schema.

:func:`is_local_connection` uses the wide local-network check
(:func:`folith.llm_transport.is_local_endpoint`): loopback, LAN and ``*.local``
count as local for zero-cost display and keyless connections. That is not the
Privacy Mode gate. Zero-egress Privacy Mode allows only strict loopback
(:func:`folith.privacy_mode.is_loopback_url`), so a LAN address such as
``192.168.1.20`` can show as a local model and still be blocked.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import json
import time
from typing import Any, Mapping, Sequence
from urllib.parse import urlunsplit
import uuid

import httpx

from folith import llm_transport

DEFAULT_HOST = "127.0.0.1"
DEFAULT_OLLAMA_PORT = 11434
DEFAULT_LM_STUDIO_PORT = 1234
DEFAULT_TIMEOUT_S = 1.5
CAPABILITY_PROBE_TIMEOUT_S = 0.6
MAX_CAPABILITY_PROBES = 24

THINKING_SUPPORTED = "supported"
THINKING_UNSUPPORTED = "unsupported"
THINKING_UNKNOWN = "unknown"

LOCAL_PROVIDER = "Local Gateway"

LOCAL_SERVICES: dict[str, dict[str, Any]] = {
    "ollama": {
        "id": "ollama",
        "name": "Ollama",
        "default_port": DEFAULT_OLLAMA_PORT,
        "doc_url": "https://ollama.com/download",
    },
    "lm_studio": {
        "id": "lm_studio",
        "name": "LM Studio",
        "default_port": DEFAULT_LM_STUDIO_PORT,
        "doc_url": "https://lmstudio.ai/docs",
    },
}

ASSIGNABLE_ROLES = ("translation", "reviewer", "auxiliary")


@dataclass(frozen=True)
class DetectedModel:
    """One model discovered from a running local inference server."""

    id: str
    thinking: str = THINKING_UNKNOWN
    input_modalities: tuple[str, ...] = ()
    parameter_size: str = ""
    quantization: str = ""
    context_length: int | None = None
    loaded: bool | None = None


@dataclass(frozen=True)
class ServiceDetection:
    """Status snapshot for one local model service."""

    service_id: str
    name: str
    host: str
    port: int
    base_url: str
    doc_url: str
    running: bool
    models: tuple[DetectedModel, ...] = ()
    reason_key: str = ""
    reason: str = ""
    probe_ms: int = 0


def validate_port(value: Any, default: int) -> int:
    """Return a valid TCP port (1..65535) or *default*."""
    try:
        port = int(str(value).strip())
    except (TypeError, ValueError):
        return default
    return port if 1 <= port <= 65535 else default


def openai_base_url(port: int, host: str = DEFAULT_HOST) -> str:
    """OpenAI-compatible ``/v1`` base URL for a local service."""
    return urlunsplit(("http", f"{host}:{int(port)}", "/v1", "", ""))


def service_root_url(port: int, host: str = DEFAULT_HOST) -> str:
    return urlunsplit(("http", f"{host}:{int(port)}", "", "", ""))


def is_local_connection(provider: Any = "", base_url: Any = "") -> bool:
    """True when the connection is a local gateway or a local-network endpoint.

    Uses :func:`folith.llm_transport.is_local_endpoint` (loopback, LAN and
    ``*.local``) for zero-cost display and keyless connections. Not the
    Privacy Mode gate: that allows only loopback via
    :func:`folith.privacy_mode.is_loopback_url`.
    """
    if str(provider or "").strip() == LOCAL_PROVIDER:
        return True
    return llm_transport.is_local_endpoint(base_url)


def config_uses_local_model(config: Any, role: str = "translation") -> bool:
    """True when *role* on *config* resolves to a local connection.

    Callers pass an ``EngineConfig`` dataclass (``folith.qt.engine_config``) or a
    stub with the same fields: ``provider``, ``base_url``, ``reviewer_mode``,
    ``reviewer_provider``, ``reviewer_base_url``, ``connection_roles``,
    ``connections``. Missing fields raise ``AttributeError`` instead of being
    treated as empty.
    """
    if config is None:
        return False
    from folith.model_connections import connection_may_forward  # noqa: PLC0415

    if role == "reviewer":
        if config.reviewer_mode == "separate" and config.reviewer_provider:
            if getattr(config, "reviewer_may_forward", False):
                return False
            return is_local_connection(config.reviewer_provider, config.reviewer_base_url)
        role = "translation"
    if role == "auxiliary":
        roles = config.connection_roles or {}
        selected = roles.get("auxiliary")
        if selected:
            profiles = config.connections or []
            profile = next((p for p in profiles if p.get("id") == selected), None)
            if profile:
                if connection_may_forward(profile):
                    return False
                return is_local_connection(profile.get("provider", ""),
                                           profile.get("base_url", ""))
        role = "translation"
    if getattr(config, "may_forward", False):
        return False
    roles = getattr(config, "connection_roles", None) or {}
    selected = roles.get("translation")
    if selected:
        profile = next((p for p in (config.connections or [])
                        if p.get("id") == selected), None)
        if profile is not None and connection_may_forward(profile):
            return False
    return is_local_connection(config.provider, config.base_url)


def _client(timeout: float) -> httpx.Client:
    from folith import privacy_mode
    connect = min(float(timeout), 0.8)
    return privacy_mode.guarded_httpx_client(
        purpose="local_model_probe",
        trust_env=False,
        follow_redirects=False,
        timeout=httpx.Timeout(float(timeout), connect=connect),
    )


# Network / HTTP / JSON / OS failures from a local probe. Privacy-mode blocks are
# a RuntimeError subclass and must be handled before this tuple.
_LOCAL_PROBE_ERRORS = (
    httpx.HTTPError,
    json.JSONDecodeError,
    UnicodeDecodeError,
    OSError,
)


def _failed_service(
    meta: Mapping[str, Any],
    *,
    host: str,
    port: int,
    base_url: str,
    started: float,
    reason_key: str,
    reason: str,
) -> ServiceDetection:
    return ServiceDetection(
        service_id=str(meta["id"]),
        name=str(meta["name"]),
        host=host,
        port=port,
        base_url=base_url,
        doc_url=str(meta["doc_url"]),
        running=False,
        models=(),
        reason_key=reason_key,
        reason=reason,
        probe_ms=int((time.monotonic() - started) * 1000),
    )


def _offline_reason(service_name: str, port: int, exc: Exception) -> tuple[str, str]:
    # A connect timeout never established a connection, just like a refusal.
    # Keep "timeout" for a service that accepted the connection but did not respond.
    if isinstance(exc, httpx.TimeoutException) and not isinstance(exc, httpx.ConnectTimeout):
        return (
            "timeout",
            f"连接超时：端口 {port} 无响应，请确认 {service_name} 已启动。",
        )
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        return (
            "http_error",
            f"{service_name} 返回 HTTP {code}（端口 {port}），请检查服务状态或端口设置。",
        )
    return (
        "unreachable",
        f"未检测到运行中的 {service_name}（端口 {port} 无法连接）。",
    )


def _parse_capabilities_thinking(capabilities: Any) -> str:
    if not isinstance(capabilities, list) or not capabilities:
        return THINKING_UNKNOWN
    lowered = {str(item).strip().lower() for item in capabilities if str(item).strip()}
    if not lowered:
        return THINKING_UNKNOWN
    if "thinking" in lowered or "reasoning" in lowered:
        return THINKING_SUPPORTED
    return THINKING_UNSUPPORTED


def _parse_capabilities_modalities(capabilities: Any) -> tuple[str, ...]:
    if not isinstance(capabilities, list) or not capabilities:
        return ()
    lowered = {str(item).strip().lower() for item in capabilities if str(item).strip()}
    if not lowered:
        return ()
    if "vision" in lowered or "image" in lowered:
        return ("image", "text")
    return ("text",)


def _probe_ollama_model(client: httpx.Client, root: str, model_id: str,
                        timeout: float) -> tuple[str, tuple[str, ...]]:
    """Query Ollama ``/api/show`` for declared capabilities; never guesses."""
    try:
        resp = client.post(
            f"{root}/api/show",
            json={"name": model_id},
            timeout=httpx.Timeout(timeout, connect=min(timeout, 0.5)),
        )
        if resp.status_code >= 400:
            return THINKING_UNKNOWN, ()
        payload = resp.json()
    except (httpx.HTTPError, ValueError):
        return THINKING_UNKNOWN, ()
    if not isinstance(payload, dict):
        return THINKING_UNKNOWN, ()
    capabilities = payload.get("capabilities")
    thinking = _parse_capabilities_thinking(capabilities)
    modalities = _parse_capabilities_modalities(capabilities)
    return thinking, modalities


def detect_ollama(
    port: int = DEFAULT_OLLAMA_PORT,
    *,
    host: str = DEFAULT_HOST,
    timeout: float = DEFAULT_TIMEOUT_S,
    probe_capabilities: bool = True,
) -> ServiceDetection:
    """Detect a local Ollama server and its downloaded models."""
    from folith.privacy_mode import PrivacyModeBlockedError

    meta = LOCAL_SERVICES["ollama"]
    resolved_port = validate_port(port, DEFAULT_OLLAMA_PORT)
    root = service_root_url(resolved_port, host)
    base_url = openai_base_url(resolved_port, host)
    started = time.monotonic()
    try:
        with _client(timeout) as client:
            resp = client.get(f"{root}/api/tags")
            if resp.status_code == 404:
                # Fallback for OpenAI-only Ollama proxies that do not expose /api/tags.
                resp = client.get(f"{base_url}/models")
            resp.raise_for_status()
            payload = resp.json()
            raw_models = payload.get("models") if isinstance(payload, dict) else None
            is_native_tags = isinstance(raw_models, list)
            if not is_native_tags and isinstance(payload, dict):
                raw_models = payload.get("data")
            if not isinstance(raw_models, list):
                raw_models = []

            detected: list[DetectedModel] = []
            seen: set[str] = set()
            for index, item in enumerate(raw_models):
                if isinstance(item, str):
                    model_id = item.strip()
                    details: dict[str, Any] = {}
                elif isinstance(item, dict):
                    model_id = str(item.get("name") or item.get("model") or item.get("id") or "").strip()
                    details = item.get("details") if isinstance(item.get("details"), dict) else {}
                else:
                    continue
                if not model_id or model_id in seen:
                    continue
                seen.add(model_id)
                thinking = THINKING_UNKNOWN
                modalities: tuple[str, ...] = ()
                if probe_capabilities and is_native_tags and index < MAX_CAPABILITY_PROBES:
                    thinking, modalities = _probe_ollama_model(
                        client, root, model_id, min(timeout, CAPABILITY_PROBE_TIMEOUT_S))
                detected.append(DetectedModel(
                    id=model_id,
                    thinking=thinking,
                    input_modalities=modalities,
                    parameter_size=str(details.get("parameter_size") or ""),
                    quantization=str(details.get("quantization_level") or ""),
                ))
    except PrivacyModeBlockedError as exc:
        # Not an offline probe: the panel must say loopback-only, not "not running".
        return _failed_service(
            meta, host=host, port=resolved_port, base_url=base_url, started=started,
            reason_key="privacy_blocked", reason=str(exc),
        )
    except _LOCAL_PROBE_ERRORS as exc:
        key, reason = _offline_reason(meta["name"], resolved_port, exc)
        return _failed_service(
            meta, host=host, port=resolved_port, base_url=base_url, started=started,
            reason_key=key, reason=reason,
        )

    detected.sort(key=lambda item: item.id.casefold())
    reason_key = "no_models" if not detected else ""
    reason = "Ollama 服务运行中，但尚未下载可用模型。" if not detected else ""
    return ServiceDetection(
        service_id="ollama",
        name=meta["name"],
        host=host,
        port=resolved_port,
        base_url=base_url,
        doc_url=meta["doc_url"],
        running=True,
        models=tuple(detected),
        reason_key=reason_key,
        reason=reason,
        probe_ms=int((time.monotonic() - started) * 1000),
    )


def _lm_studio_thinking(row: Mapping[str, Any]) -> str:
    capabilities = row.get("capabilities")
    if isinstance(capabilities, list):
        return _parse_capabilities_thinking(capabilities)
    if isinstance(capabilities, dict):
        if "thinking" in capabilities or "reasoning" in capabilities:
            val = capabilities.get("thinking", capabilities.get("reasoning"))
            if isinstance(val, bool):
                return THINKING_SUPPORTED if val else THINKING_UNSUPPORTED
    for field in ("supports_thinking", "thinking", "reasoning"):
        if isinstance(row.get(field), bool):
            return THINKING_SUPPORTED if row[field] else THINKING_UNSUPPORTED
    return THINKING_UNKNOWN


def _lm_studio_modalities(row: Mapping[str, Any]) -> tuple[str, ...]:
    model_type = str(row.get("type") or "").strip().lower()
    if model_type == "vlm":
        return ("image", "text")
    if model_type == "llm":
        return ("text",)
    inputs = row.get("input_modalities")
    if not inputs and isinstance(row.get("architecture"), dict):
        inputs = row["architecture"].get("input_modalities")
    if isinstance(inputs, list) and inputs:
        return tuple(sorted({str(v).strip().lower() for v in inputs if str(v).strip()}))
    return ()


def detect_lm_studio(
    port: int = DEFAULT_LM_STUDIO_PORT,
    *,
    host: str = DEFAULT_HOST,
    timeout: float = DEFAULT_TIMEOUT_S,
) -> ServiceDetection:
    """Detect a local LM Studio server and its available models."""
    from folith.privacy_mode import PrivacyModeBlockedError

    meta = LOCAL_SERVICES["lm_studio"]
    resolved_port = validate_port(port, DEFAULT_LM_STUDIO_PORT)
    root = service_root_url(resolved_port, host)
    base_url = openai_base_url(resolved_port, host)
    started = time.monotonic()
    try:
        with _client(timeout) as client:
            # Prefer LM Studio REST API v0 for rich metadata (type/state/quantization),
            # falling back to standard OpenAI /v1/models when unavailable.
            resp = client.get(f"{root}/api/v0/models")
            if resp.status_code in (404, 405):
                resp = client.get(f"{base_url}/models")
            resp.raise_for_status()
            payload = resp.json()
    except PrivacyModeBlockedError as exc:
        # Not an offline probe: the panel must say loopback-only, not "not running".
        return _failed_service(
            meta, host=host, port=resolved_port, base_url=base_url, started=started,
            reason_key="privacy_blocked", reason=str(exc),
        )
    except _LOCAL_PROBE_ERRORS as exc:
        key, reason = _offline_reason(meta["name"], resolved_port, exc)
        return _failed_service(
            meta, host=host, port=resolved_port, base_url=base_url, started=started,
            reason_key=key, reason=reason,
        )

    rows = payload.get("data") if isinstance(payload, dict) else payload
    if not rows and isinstance(payload, dict):
        rows = payload.get("models")
    if not isinstance(rows, list):
        rows = []

    detected: list[DetectedModel] = []
    seen: set[str] = set()
    for row in rows:
        if isinstance(row, str):
            model_id = row.strip()
            meta_row: Mapping[str, Any] = {}
        elif isinstance(row, dict):
            if str(row.get("type") or "").strip().lower() == "embeddings":
                continue
            model_id = str(row.get("id") or row.get("model") or row.get("name") or "").strip()
            meta_row = row
        else:
            continue
        if not model_id or model_id in seen:
            continue
        seen.add(model_id)
        ctx = meta_row.get("max_context_length") or meta_row.get("loaded_context_length")
        try:
            context_length = int(ctx) if ctx is not None else None
        except (TypeError, ValueError):
            context_length = None
        state_val = str(meta_row.get("state") or "").strip().lower()
        loaded = True if state_val == "loaded" else (False if state_val == "not-loaded" else None)
        detected.append(DetectedModel(
            id=model_id,
            thinking=_lm_studio_thinking(meta_row),
            input_modalities=_lm_studio_modalities(meta_row),
            quantization=str(meta_row.get("quantization") or ""),
            context_length=context_length,
            loaded=loaded,
        ))

    detected.sort(key=lambda item: (0 if item.loaded else 1, item.id.casefold()))
    reason_key = "no_models" if not detected else ""
    reason = "LM Studio 服务运行中，但尚未加载或下载可用语言模型。" if not detected else ""
    return ServiceDetection(
        service_id="lm_studio",
        name=meta["name"],
        host=host,
        port=resolved_port,
        base_url=base_url,
        doc_url=meta["doc_url"],
        running=True,
        models=tuple(detected),
        reason_key=reason_key,
        reason=reason,
        probe_ms=int((time.monotonic() - started) * 1000),
    )


def detect_all(
    *,
    ollama_port: int = DEFAULT_OLLAMA_PORT,
    lm_studio_port: int = DEFAULT_LM_STUDIO_PORT,
    host: str = DEFAULT_HOST,
    timeout: float = DEFAULT_TIMEOUT_S,
    probe_capabilities: bool = True,
) -> dict[str, ServiceDetection]:
    """Detect Ollama and LM Studio concurrently with short timeouts."""
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="folith-local-detect") as pool:
        f_ollama = pool.submit(
            detect_ollama, ollama_port, host=host, timeout=timeout,
            probe_capabilities=probe_capabilities,
        )
        f_lm = pool.submit(
            detect_lm_studio, lm_studio_port, host=host, timeout=timeout,
        )
        return {
            "ollama": f_ollama.result(),
            "lm_studio": f_lm.result(),
        }


def connection_display_name(service: ServiceDetection) -> str:
    """Readable connection name; appends the port when non-default."""
    default_port = int((LOCAL_SERVICES.get(service.service_id) or {}).get("default_port") or 0)
    if default_port and service.port != default_port:
        return f"{service.name} ({service.port})"
    return service.name


def build_connection_profile(
    service: ServiceDetection,
    model_id: str,
    existing_profiles: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """Create or update a keyless ``Local Gateway`` profile for *service* + *model_id*."""
    model_id = str(model_id or "").strip()
    if not model_id:
        raise ValueError("Model ID is required")
    normalized_base = service.base_url.rstrip("/")
    existing = next(
        (dict(p) for p in existing_profiles
         if str(p.get("provider") or "") == LOCAL_PROVIDER
         and str(p.get("base_url") or "").rstrip("/") == normalized_base),
        None,
    )
    detected_ids = [m.id for m in service.models]
    existing_models = list((existing or {}).get("models") or [])
    merged_models = list(dict.fromkeys([model_id, *detected_ids, *existing_models]))

    modalities = dict((existing or {}).get("model_modalities") or {})
    thinking = dict((existing or {}).get("model_thinking") or {})
    for item in service.models:
        if item.input_modalities:
            modalities[item.id] = list(item.input_modalities)
        thinking[item.id] = item.thinking

    profile: dict[str, Any] = {
        **(existing or {}),
        "id": (existing or {}).get("id") or uuid.uuid4().hex,
        "name": (existing or {}).get("name") or connection_display_name(service),
        "provider_id": "",
        "custom": False,
        "provider": LOCAL_PROVIDER,
        "model": (existing or {}).get("model") or model_id,
        "models": merged_models,
        "api_key": "",
        "base_url": normalized_base,
        "protocol": "openai_compat",
        "local_service": service.service_id,
        "model_modalities": {m: v for m, v in modalities.items() if m in merged_models},
        "model_thinking": {m: v for m, v in thinking.items() if m in merged_models},
    }
    return profile


def assign_local_model_role(
    profiles: Sequence[Mapping[str, Any]],
    roles: Mapping[str, str],
    role_models: Mapping[str, str],
    service: ServiceDetection,
    model_id: str,
    role: str,
) -> tuple[list[dict[str, Any]], dict[str, str], dict[str, str], dict[str, Any]]:
    """One-click create/reuse a local connection and bind it to *role*.

    Reuses the existing multi-connection / role schema (``connections``,
    ``connection_roles``, ``connection_models``) without creating a parallel
    configuration format.
    """
    if role not in ASSIGNABLE_ROLES:
        raise ValueError(f"Unsupported local model role: {role!r}")
    profile = build_connection_profile(service, model_id, profiles)
    next_profiles = [dict(p) for p in profiles]
    replaced = False
    for idx, item in enumerate(next_profiles):
        if item.get("id") == profile["id"]:
            next_profiles[idx] = profile
            replaced = True
            break
    if not replaced:
        next_profiles.append(profile)
    next_roles = dict(roles)
    next_role_models = dict(role_models)
    next_roles[role] = profile["id"]
    next_role_models[role] = model_id
    if role == "translation":
        profile["model"] = model_id
    return next_profiles, next_roles, next_role_models, profile
