"""Zero-egress Privacy Mode (#491): loopback-only network enforcement and locality audit.

When Privacy Mode is enabled, ALL outbound HTTP/network traffic is blocked at
the shared egress layer unless the target host is literally a loopback address:
``127.0.0.0/8``, ``::1``, or ``localhost`` (no DNS resolution bypass, no LAN
or private-network IPs).

Do not reuse :func:`folith.llm_transport.is_local_endpoint` for this decision.
That helper also treats LAN, link-local and ``*.local`` hosts as local so the
app can bypass a system proxy, skip an API key, and mark the call as
zero-cost. A model on ``192.168.1.20`` can be "local" for cost and still
leave the machine; Privacy Mode must keep blocking it.

This module owns:
- Persistent privacy mode toggle (``OUTPUT_DIR / privacy_mode.json`` so both
  the GUI process and engine subprocesses observe changes immediately).
- Strict loopback URL verification (:func:`is_loopback_url`).
- Shared HTTP egress guards (:func:`guard_url`, :func:`httpx_request_hook`,
  :func:`guarded_httpx_client`, :func:`guarded_httpx_get`,
  :func:`guarded_urlopen`).
- The ``#525`` / cross-feature query interface :func:`privacy_mode_blocks`.
- Per-task locality auditing and ``fully local`` evaluation for task state and
  delivery manifests (marked ``fully local`` ONLY when the entire task ran and
  completed under Privacy Mode with zero non-loopback calls).
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import ipaddress
import json
import os
from pathlib import Path
import ssl
import threading
from typing import Any, Mapping
import urllib.request
from uuid import uuid4
from urllib.parse import urlsplit, urlunsplit

import httpx

from folith import store_lock
from folith.storage import atomic_file

PRIVACY_CONFIG_FILE = "privacy_mode.json"
GEMINI_API_BASE_URL = urlunsplit(("https", "generativelanguage.googleapis.com", "", "", ""))

#: Purposes that always target external hosts unless an explicit loopback URL is given.
ALWAYS_EXTERNAL_PURPOSES = frozenset({
    "update_check",
    "update_download",
    "telemetry",
    "external_link",
})

_MODEL_BATCH_PURPOSES = frozenset({"translation", "review", "repair", "targeted_final_review"})
_MODEL_BATCH_BLOCK_REASON = "隐私模式已拦截非本机模型请求。请改用本机地址，或关闭隐私模式。"

PURPOSE_LABELS: dict[str, str] = {
    "translation": "翻译",
    "review": "审校",
    "auxiliary": "辅助分析",
    "annotation": "标注",
    "ai_explain": "AI 解读",
    "vision": "视觉模型",
    "ocr_online": "在线 OCR",
    "model_catalog": "获取模型目录",
    "local_model_probe": "本地模型检测",
    "update_check": "检查更新",
    "update_download": "下载更新",
    "telemetry": "遥测请求",
    "external_link": "外链访问",
    "llm": "模型请求",
    "unknown": "模型请求",
    "network": "网络请求",
}

from folith.workflow_errors import WorkflowStopped


class PrivacyModeBlockedError(WorkflowStopped):
    """Raised when Privacy Mode blocks a non-loopback outbound request."""

    def __init__(self, reason: str, *, purpose: str = "network", url: str = "") -> None:
        super().__init__(reason, reason="privacy_mode_blocked")
        self.block_reason = reason
        self.purpose = str(purpose or "network")
        self.url = str(url or "")


_STATE_LOCK = threading.RLock()
_OVERRIDE: bool | None = None
_CACHE: dict[str, Any] = {"key": None, "mode": (False, "")}
_MODEL_REQUEST_JOB: ContextVar[str | None] = ContextVar("privacy_model_request_job", default=None)
_URLLIB_SSL_LOCK = threading.Lock()
_URLLIB_SSL_CONTEXT: ssl.SSLContext | None = None

# Per-job live audit accumulator flushed into state.json on checkpoints/completion.
_JOB_AUDIT_LOCK = threading.RLock()
_JOB_AUDITS: dict[str, dict[str, Any]] = {}


def _config_path() -> Path:
    import core
    return Path(core.OUTPUT_DIR) / PRIVACY_CONFIG_FILE


def _persisted_mode(path: Path, *, fresh: bool = False) -> tuple[bool, str]:
    """Read the mode under _STATE_LOCK, bypassing the stat cache at completion."""
    key = None
    if not fresh:
        try:
            stat = atomic_file.stat_shared(path)
            key = (path, stat.st_ino, stat.st_mtime_ns, stat.st_size)
        except OSError:
            return False, ""
        if _CACHE["key"] == key:
            return _CACHE["mode"]
    try:
        data = json.loads(atomic_file.read_shared_text(path))
        mode = (bool(data.get("enabled")), str(data.get("disable_id") or "")) \
            if isinstance(data, dict) else (False, "")
    except (OSError, ValueError):
        return False, ""
    if key is not None:
        _CACHE.update(key=key, mode=mode)
    return mode


def _mode_snapshot(*, fresh: bool = False) -> tuple[bool, str]:
    with _STATE_LOCK:
        enabled, disable_id = _persisted_mode(_config_path(), fresh=fresh)
        return (enabled if _OVERRIDE is None else _OVERRIDE), disable_id


def _privacy_change_lock(path: Path):
    # Only mode writes and publication of an eligible completion take this
    # lock. Request guards and per-attempt counters never take it.
    return store_lock.mutation_lock(path.with_suffix(".lock"), purpose="隐私模式状态")


def is_enabled() -> bool:
    """Return True when Zero-egress Privacy Mode is currently enabled."""
    return _mode_snapshot()[0]


def set_enabled(enabled: bool, *, persist: bool = True) -> bool:
    """Persist the toggle and keep each disable visible across process boundaries."""
    flag = bool(enabled)
    if not persist:
        global _OVERRIDE
        with _STATE_LOCK:
            _OVERRIDE = flag
        return flag
    path = _config_path()
    with _privacy_change_lock(path), _STATE_LOCK:
        _, disable_id = _persisted_mode(path, fresh=True)
        if not flag:
            disable_id = uuid4().hex
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"enabled": flag, "disable_id": disable_id}) + "\n",
                       encoding="utf-8")
        atomic_file.replace_file(tmp, path)
        _CACHE.update(key=None)
    return flag


@contextmanager
def privacy_mode_override(enabled: bool):
    """Temporarily override Privacy Mode in memory (for isolated tests)."""
    global _OVERRIDE
    with _STATE_LOCK:
        previous = _OVERRIDE
        _OVERRIDE = bool(enabled)
    try:
        yield
    finally:
        with _STATE_LOCK:
            _OVERRIDE = previous


def is_loopback_url(url: Any) -> bool:
    """Strict loopback-only URL check for Zero-egress Privacy Mode.

    Allows only ``http``/``https`` targets whose host is literal ``localhost``,
    ``127.0.0.0/8``, ``::1``, or an IPv4-mapped loopback. Never performs DNS
    resolution and never allows LAN / private / link-local addresses
    (``192.168.x.x``, ``10.x.x.x``, ``172.16.x.x``, ``*.local``, ``*.localhost``).
    A scheme-less host such as ``127.0.0.1:11434`` is rejected.

    Narrower than :func:`folith.llm_transport.is_local_endpoint`. That helper
    treats the same LAN and ``*.local`` hosts as local for proxy bypass, API-key
    exemption and zero-cost marking. Call sites that decide whether traffic may
    leave the machine belong here; proxy / key / cost call sites stay on
    ``is_local_endpoint``.
    """
    text = str(url or "").strip()
    if not text:
        return False
    try:
        parsed = urlsplit(text)
    except ValueError:
        return False
    if parsed.scheme.lower() not in {"http", "https"}:
        return False
    if not parsed.netloc:
        return False
    host = (parsed.hostname or "").strip().lower()
    if not host:
        return False
    if host == "localhost":
        return True
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        # Reject any other hostname (including *.local, *.localhost, DNS aliases).
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        return bool(addr.ipv4_mapped.is_loopback)
    return bool(addr.is_loopback)


def _purpose_label(purpose: str) -> str:
    key = str(purpose or "network").strip().lower()
    return PURPOSE_LABELS.get(key, str(purpose or "网络请求"))


def block_reason(purpose: str = "network", url: str = "") -> str:
    """One-line user-facing reason when Privacy Mode intercepts a request."""
    if str(purpose or "").strip().lower() in _MODEL_BATCH_PURPOSES:
        return _MODEL_BATCH_BLOCK_REASON
    label = _purpose_label(purpose)
    return f"隐私模式已开启，已拦截非本机出站请求（{label}）：仅允许本机地址（127.0.0.1 / ::1 / localhost）。"


def _resolve_provider_url(provider: str, base_url: str = "") -> str:
    provider = str(provider or "").strip()
    if not provider:
        return str(base_url or "").strip()
    import core
    cfg = core.PROVIDERS.get(provider) or {}
    if cfg.get("kind") == "gemini":
        return GEMINI_API_BASE_URL
    try:
        return core.resolve_openai_base_url(provider, base_url or None) or ""
    except ValueError:
        return ""


def _configured_url_for_purpose(purpose: str) -> str:
    import core

    key = str(purpose or "").strip().lower()
    if key in {"vision", "ocr_online"}:
        vision = core.load_ocr_online_config() or {}
        if vision.get("provider"):
            return _resolve_provider_url(str(vision.get("provider") or ""),
                                         str(vision.get("base_url") or ""))
    saved = core.load_provider_config() or {}
    if key == "review":
        reviewer = saved.get("reviewer") or {}
        if isinstance(reviewer, dict) and reviewer.get("provider"):
            return _resolve_provider_url(str(reviewer.get("provider") or ""),
                                         str(reviewer.get("base_url") or ""))
    if key == "auxiliary":
        from folith.model_connections import role_endpoint
        aux = role_endpoint(saved.get("connections"), saved.get("connection_roles"),
                            saved.get("connection_models"), "auxiliary")
        if aux:
            return _resolve_provider_url(aux["provider"], aux["base_url"])
    return _resolve_provider_url(str(saved.get("provider") or ""),
                                 str(saved.get("base_url") or ""))


def _configured_may_forward_for_purpose(purpose: str) -> bool:
    """Read the explicit forwarding marker of the connection used by *purpose*."""
    import core
    from folith.model_connections import connection_may_forward

    key = str(purpose or "").strip().lower()
    if key in {"vision", "ocr_online"}:
        return connection_may_forward(core.load_ocr_online_config() or {})
    saved = core.load_provider_config() or {}
    if key == "review":
        return connection_may_forward(saved.get("reviewer") or {})
    profiles = saved.get("connections") or []
    roles = saved.get("connection_roles") or {}
    role = "auxiliary" if key == "auxiliary" else "translation"
    selected = str(roles.get(role) or "")
    profile = next((item for item in profiles
                    if isinstance(item, dict) and item.get("id") == selected), None)
    if profile is not None:
        return connection_may_forward(profile)
    return connection_may_forward(saved)


def egress_assessment(provider: str = "", base_url: str = "", *,
                      may_forward: bool = False) -> dict:
    """Expose strict endpoint locality and explicit cloud-forwarding risk.

    ``endpoint_local`` is true only for a literal loopback URL (``localhost``,
    ``127.0.0.0/8``, ``::1``); provider names never make an address local and
    hostnames are never DNS-resolved.  ``online`` is conservative: a loopback
    endpoint may still be a forwarding gateway, so it is not a promise that
    data cannot leave the machine.  ``forwards_to_cloud`` records the explicit
    connection marker that makes Privacy Mode block even a loopback URL.
    """
    url = str(_resolve_provider_url(provider, base_url) or "").strip()
    endpoint_local = bool(url) and is_loopback_url(url)
    marked = bool(may_forward)
    if marked and endpoint_local:
        egress = "local_declared_forwarding"
        note = ("本机端点已标记为转发到云端：请求可能经本机网关发往外部模型，"
                "隐私模式会拦截。")
    elif endpoint_local:
        egress = "local_endpoint_unconfirmed"
        note = ("本机端点（回环地址）：Folith 无法确认它是否会把内容转发到外部服务，"
                "online 为真仅表示可能存在外发，不能声称「不会外发」；如确认转发请标记该连接。")
    elif url:
        egress = "external"
        note = "外部地址：请求会发往本机之外的服务。"
    else:
        egress = "unknown"
        note = "连接地址未知：无法确认请求是否会离开本机。"
    online = bool(marked or url or str(provider or "").strip())
    return {
        "online": online,
        "endpoint_local": endpoint_local,
        "may_forward": bool(marked or endpoint_local),
        "forwards_to_cloud": marked,
        "egress": egress,
        "egress_note": note,
    }


def privacy_mode_blocks(
    purpose: str = "network",
    *,
    url: str = "",
    provider: str = "",
    base_url: str = "",
    may_forward: bool = False,
    use_configured_marker: bool = True,
) -> str:
    """Return a 1-line block reason if Privacy Mode blocks *purpose*, else ``""``.

    Shared query interface (including #525 AI explain): callers can check
    ``if reason := privacy_mode_blocks("ai_explain"): ...``.  Callers that
    already resolved an explicit role target pass ``use_configured_marker=False``
    so a saved role marker cannot override the target's own marker.
    """
    if not is_enabled():
        return ""
    key = str(purpose or "network").strip().lower()
    target = str(url or "").strip() or _resolve_provider_url(provider, base_url)
    marked = bool(may_forward)
    if not marked and use_configured_marker:
        marked = _configured_may_forward_for_purpose(key)
    if key in ALWAYS_EXTERNAL_PURPOSES:
        if target and is_loopback_url(target) and not marked:
            return ""
        return block_reason(key, target)
    if not target and not (provider or base_url):
        target = _configured_url_for_purpose(key)
    if target and is_loopback_url(target) and not marked:
        return ""
    if marked and target and is_loopback_url(target):
        return ("隐私模式已开启，已拦截经本机网关转发的模型请求：该连接已标记为转发到云端；"
                "请改用纯本机连接或关闭隐私模式。")
    return block_reason(key, target)


def guard_url(url: Any, *, purpose: str = "network") -> None:
    """Enforce Privacy Mode on one concrete target URL before any network I/O."""
    if not is_enabled():
        return
    text = str(url or "").strip()
    if not is_loopback_url(text):
        raise PrivacyModeBlockedError(block_reason(purpose, text), purpose=purpose, url=text)


def httpx_request_hook(purpose: str = "network"):
    """Return an ``httpx`` request event hook that blocks non-loopback requests."""
    def _hook(request: httpx.Request) -> None:
        guard_url(str(request.url), purpose=purpose)
    return _hook


def merge_httpx_hooks(event_hooks: Mapping[str, Any] | None, *,
                      purpose: str = "network") -> dict[str, list[Any]]:
    """Attach the privacy egress guard as the first ``request`` hook on an httpx client."""
    hooks = {str(k): list(v or []) for k, v in (event_hooks or {}).items()}
    req_hooks = hooks.setdefault("request", [])
    req_hooks.insert(0, httpx_request_hook(purpose))
    return hooks


def guarded_httpx_client(*, purpose: str = "network",
                         event_hooks: Mapping[str, Any] | None = None,
                         **kwargs) -> httpx.Client:
    """Create an ``httpx.Client`` whose outgoing requests are guarded by Privacy Mode."""
    return httpx.Client(event_hooks=merge_httpx_hooks(event_hooks, purpose=purpose), **kwargs)


def guarded_httpx_get(url: str, *, purpose: str = "network", **kwargs) -> httpx.Response:
    """Shared guarded ``httpx.get`` egress.

    When Privacy Mode is disabled, delegates directly to ``httpx.get`` so
    transport behavior and caller monkeypatches remain identical to ``main``.
    """
    if not is_enabled():
        return httpx.get(url, **kwargs)
    guard_url(url, purpose=purpose)
    timeout = kwargs.pop("timeout", 20.0)
    trust_env = kwargs.pop("trust_env", True)
    follow_redirects = kwargs.pop("follow_redirects", False)
    with guarded_httpx_client(
        purpose=purpose, timeout=timeout, trust_env=trust_env,
        follow_redirects=follow_redirects,
    ) as client:
        return client.get(url, **kwargs)


def _build_urllib_ssl_context() -> ssl.SSLContext:
    """Build an SSLContext backed by certifi's CA bundle when available."""
    try:
        import certifi

        cafile = certifi.where()
    except Exception:
        cafile = ""
    if cafile and os.path.isfile(cafile):
        try:
            return ssl.create_default_context(cafile=cafile)
        except Exception:
            pass
    return ssl.create_default_context()


def default_ssl_context() -> ssl.SSLContext:
    """Return the cached default SSLContext for urllib egress (built once)."""
    global _URLLIB_SSL_CONTEXT
    ctx = _URLLIB_SSL_CONTEXT
    if ctx is not None:
        return ctx
    with _URLLIB_SSL_LOCK:
        if _URLLIB_SSL_CONTEXT is None:
            _URLLIB_SSL_CONTEXT = _build_urllib_ssl_context()
        return _URLLIB_SSL_CONTEXT


def guarded_urlopen(request_or_url: Any, *, purpose: str = "network",
                    opener=None, timeout: float | None = None):
    """Shared guarded ``urllib.request.urlopen`` egress."""
    if isinstance(request_or_url, urllib.request.Request):
        target_url = request_or_url.full_url
    else:
        target_url = str(request_or_url or "")
    guard_url(target_url, purpose=purpose)
    if opener is not None:
        if timeout is None:
            return opener(request_or_url)
        return opener(request_or_url, timeout=timeout)
    ctx = default_ssl_context()
    if timeout is None:
        return urllib.request.urlopen(request_or_url, context=ctx)
    return urllib.request.urlopen(request_or_url, timeout=timeout, context=ctx)


def is_privacy_blocked_error(exc: BaseException | None) -> PrivacyModeBlockedError | None:
    """Unwrap a chained exception to find a ``PrivacyModeBlockedError``, if any."""
    seen: set[int] = set()
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        if isinstance(cur, PrivacyModeBlockedError):
            return cur
        cur = cur.__cause__ or cur.__context__
    return None


# ---------------------------------------------------------------------------
# Per-task locality audit & delivery manifest `fully local` evaluation
# ---------------------------------------------------------------------------

@contextmanager
def model_request_job(job_id: str | None):
    """Bind OCR page workers to their task for the lifetime of a model request."""
    token = _MODEL_REQUEST_JOB.set(job_id)
    try:
        yield
    finally:
        _MODEL_REQUEST_JOB.reset(token)


def record_model_request(request: httpx.Request) -> None:
    """Count each guarded HTTP dispatch, including SDK retries."""
    from core import _runtime_job_id

    record_job_call_locality(_MODEL_REQUEST_JOB.get() or _runtime_job_id(),
                             url=str(request.url))


def _default_audit(*, enabled: bool, disable_id: str) -> dict[str, Any]:
    return {
        "privacy_mode_started": enabled,
        "privacy_mode_only": enabled,
        "disable_id": disable_id,
        "all_calls_local": True,
        "local_call_count": 0,
        "non_local_call_count": 0,
        "fully_local": False,
        "coverage_complete": True,
        "in_progress": True,
    }


def _observe_mode(audit: dict[str, Any], mode: tuple[bool, str]) -> None:
    enabled, disable_id = mode
    if not enabled or audit.get("disable_id") != disable_id:
        audit["privacy_mode_only"] = False
        audit["fully_local"] = False


def on_pipeline_start(job_id: str, state: dict[str, Any]) -> dict[str, Any]:
    """Start or resume auditing a task under the current persisted mode."""
    mode = _mode_snapshot()
    with _JOB_AUDIT_LOCK:
        live = _JOB_AUDITS.get(str(job_id))
        prior = live or state.get("privacy_audit")
        if isinstance(prior, Mapping):
            audit = dict(prior)
            _observe_mode(audit, mode)
            if prior.get("in_progress") and live is None:
                # A dead process may have dispatched more calls after its last checkpoint.
                audit["coverage_complete"] = False
        else:
            audit = _default_audit(enabled=mode[0], disable_id=mode[1])
            if state.get("pipeline_config") or state.get("pairs"):
                # An earlier pipeline with no audit cannot establish locality.
                audit["coverage_complete"] = False
        audit.update(in_progress=True, fully_local=False)
        _JOB_AUDITS[str(job_id)] = audit
        state["privacy_audit"] = dict(audit)
        return state["privacy_audit"]


def record_job_call_locality(job_id: str | None, *, url: str) -> None:
    """Classify an issued request by address independently of the mode toggle."""
    if not job_id:
        return
    mode = _mode_snapshot()
    local = is_loopback_url(url)
    with _JOB_AUDIT_LOCK:
        audit = _JOB_AUDITS.get(str(job_id))
        if audit is None:
            return
        _observe_mode(audit, mode)
        count_key = "local_call_count" if local else "non_local_call_count"
        audit[count_key] = int(audit.get(count_key) or 0) + 1
        if not local:
            audit["all_calls_local"] = False


def sync_job_audit_into_state(job_id: str, state: dict[str, Any]) -> None:
    """Include the current counters in the pipeline's normal checkpoints."""
    with _JOB_AUDIT_LOCK:
        audit = _JOB_AUDITS.get(str(job_id))
        if audit is not None:
            state["privacy_audit"] = dict(audit)


def _has_local_evidence(audit: Mapping[str, Any]) -> bool:
    return (
        isinstance(audit.get("disable_id"), str)
        and bool(audit.get("coverage_complete"))
        and bool(audit.get("privacy_mode_started"))
        and bool(audit.get("privacy_mode_only"))
        and bool(audit.get("all_calls_local"))
        and int(audit.get("local_call_count") or 0) > 0
        and int(audit.get("non_local_call_count") or 0) == 0
    )


def end_pipeline_audit(job_id: str, *, interrupted: bool = False) -> dict[str, Any] | None:
    """Detach the counters from an exiting pipeline, before saving its final state."""
    with _JOB_AUDIT_LOCK:
        audit = _JOB_AUDITS.pop(str(job_id), None)
    if audit is not None:
        _observe_mode(audit, _mode_snapshot(fresh=True))
        audit["in_progress"] = False
        if interrupted:
            # A cancelled SDK request may still be running on its helper thread.
            audit["coverage_complete"] = False
    return audit


def on_pipeline_complete(job_id: str, state: dict[str, Any]) -> dict[str, Any]:
    """Finalize the audit after the pipeline has finished making requests."""
    audit = end_pipeline_audit(job_id)
    if audit is not None:
        audit["fully_local"] = _has_local_evidence(audit)
        state["privacy_audit"] = audit
    record = delivery_privacy_record(state)
    state["privacy_mode_record"] = record
    return record


@contextmanager
def confirm_worker_completion(state: dict[str, Any]):
    """Keep an eligible audit current through publication of worker completion.

    The pipeline collects its final counters before the worker flushes runtime
    status. A GUI toggle in that window must still count against the task.
    """
    audit = state.get("privacy_audit")
    if not isinstance(audit, dict) or not audit.get("privacy_mode_only"):
        yield False
        return

    with _privacy_change_lock(_config_path()):
        _observe_mode(audit, _mode_snapshot(fresh=True))
        if audit["privacy_mode_only"]:
            yield False
            return
    # A later re-enable cannot recover eligibility. Release the mode lock
    # before asking the caller to rewrite the potentially large job snapshot.
    state["privacy_mode_record"] = delivery_privacy_record(state)
    yield True


def evaluate_job_fully_local(state: Mapping[str, Any] | None) -> bool:
    """Require a completed, continuously protected run with positive evidence."""
    audit = (state or {}).get("privacy_audit") if isinstance(state, Mapping) else None
    return (isinstance(audit, Mapping)
            and bool(audit.get("fully_local")) and _has_local_evidence(audit))


def delivery_privacy_record(state: Mapping[str, Any] | None) -> dict[str, Any]:
    """Structured privacy summary written to task state and delivery manifests."""
    fully_local = evaluate_job_fully_local(state)
    audit = (state or {}).get("privacy_audit") if isinstance(state, Mapping) else None
    audit = audit if isinstance(audit, Mapping) else {}
    return {
        "fully_local": fully_local,
        "label": "fully local" if fully_local else "standard",
        "privacy_mode_only": bool(audit.get("privacy_mode_only")),
        "local_call_count": int(audit.get("local_call_count") or 0),
        "non_local_call_count": int(audit.get("non_local_call_count") or 0),
    }
