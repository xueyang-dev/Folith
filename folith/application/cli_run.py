"""CLI run/resume/export commands as thin application-layer wrappers.

Reuses the shared application commands, status view and delivery asset/snapshot
APIs; never freezes a version, accepts a risk, or imports Qt.
"""
from __future__ import annotations

import hashlib, json, math, os, re, sys, time, uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence

from folith.application.cli_export_formats import (
    finalize_selected_bundle, format_selection, parse_formats,
    snapshot_format_selection,
)
from folith.application import atomic_export as _atomic_export
from folith.application import cli_reuse
from folith.application.cli_state import worker_alive
from folith.application.commands import (
    ApplicationError, build_working_delivery_bundle, continue_job as continue_job_command,
    import_document, resume_job as resume_job_command, start_job, stop_job_for_exit,
)
from folith.application.inspection import (_usage_payload, job_status_view,
                                          pin_data_dir, wait_poll_context)
from folith.application.job_config import (
    DEFAULT_TARGET_LANG, MAX_SOURCE_BYTES, JobConfig, JobConfigError, source_suffix_problem,
)
from folith.application.read_models import get_job, get_job_runtime, job_has_live_worker
from folith.application.settings import (
    DEFAULT_STYLE_RULES, SettingsSources, resolve_effective_settings,
)
from folith.application.task_setup import STRATEGY_PRESETS, batch_params
from folith.application.working_export import working_export_plan
from folith.ebook_convert import EbookConvertError, import_bytes, imported_filename
from folith.job_ids import require_job_id
from folith.command_line import (
    connections_command, doctor_command, export_command, format_cli, jobs_command,
    resume_command, schema_command, show_command, status_command,
)

PRESET_KEYS = {"fast": "快速", "standard": "标准", "precise": "学术增强"}
_TERMINAL = frozenset({"completed", "failed", "cancelled", "interrupted", "paused",
                       "waiting_manual", "stalled", "idle_incomplete"})
_CFG_FIELDS = ("target_lang", "style_rules", "auto_term", "enable_review",
               "strict_terminology_governance",
               "enable_understanding", "use_tm", "translation_concurrency", "batch_size",
               "max_batch_chars", "segmentation_mode", "knowledge_feedback",
               "ocr_mode", "ocr_backend", "ocr_language")
_VALID_OCR_MODES = ("auto", "force", "off")
_UNSAFE = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')
_ASSETS = (("deliver_plain_docx", "translation.docx"), ("deliver_bilingual_docx", "bilingual.docx"),
           ("deliver_pdf", "translation.pdf"), ("deliver_original_pdf", "original_layout.pdf"),
           ("deliver_original_docx", "original_format.docx"), ("deliver_epub", "translation.epub"),
           ("deliver_bilingual_epub", "bilingual.epub"), ("deliver_terms_xlsx", "terms.xlsx"),
           ("deliver_evidence", "segment_evidence.jsonl"), ("deliver_tbx", "terms.tbx"),
           ("deliver_tmx", "memory.tmx"), ("deliver_jsonl", "bilingual.jsonl"),
           ("deliver_review_report", "review_report.md"))


from folith.page_scope import add_scope_fields, page_scope_for_state


class CliCommandError(ApplicationError):
    def __init__(self, code: str, message: str, *, hint: str = "",
                 next_command: str = "", exit_code: Optional[int] = None,
                 details: Optional[Mapping[str, Any]] = None,
                 extra: Optional[Mapping[str, Any]] = None) -> None:
        super().__init__(message)
        self.code, self.hint = str(code), str(hint)
        self.next_command, self.exit_code = str(next_command), exit_code
        self.details = dict(details or {})
        self.extra: Dict[str, Any] = dict(extra) if isinstance(extra, Mapping) else {}


def _core():
    import core  # noqa: PLC0415
    return core


def _fail(code: str, message: str, **kw: Any) -> CliCommandError:
    return CliCommandError(code, message, **kw)


_CAP_POSITIVE_RE = re.compile(r"^[0-9]+$")


def parse_usage_caps(max_calls: Any = None, max_tokens: Any = None,
                     max_usd: Any = None) -> tuple[Optional[int], Optional[int]]:
    """Validate ``--max-calls`` / ``--max-tokens``; refuse ``--max-usd`` (#468)."""
    if max_usd is not None:
        raise _fail(
            "invalid_arguments",
            "--max-usd 暂不支持：本版本只能按调用次数或 token 数设置上限。",
            hint="改用 --max-calls N 或 --max-tokens N（正整数）；按金额设上限等价格表就绪后再支持。",
            exit_code=2)
    return (_positive_cap("--max-calls", max_calls),
            _positive_cap("--max-tokens", max_tokens))


def _positive_cap(flag: str, value: Any) -> Optional[int]:
    if value is None:
        return None
    text = str(value).strip()
    number = 0
    if _CAP_POSITIVE_RE.match(text):
        try:
            number = int(text)
        except ValueError:  # absurdly long digit strings exceed int()'s limit
            number = 0
    if number <= 0:
        raise _fail(
            "invalid_arguments",
            f"{flag} 需要正整数；0、负数、小数和非数字都不接受（收到 {value!r}）。",
            hint=f"例如 {flag} 100。",
            exit_code=2)
    return number


def _apply_usage_caps(job_id: str, max_calls: Optional[int],
                      max_tokens: Optional[int], data_dir: Path) -> None:
    """Store the requested caps on the task before its worker starts."""
    if max_calls is None and max_tokens is None:
        return
    from folith import usage_caps  # noqa: PLC0415

    try:
        existing = usage_caps.status(job_id) or {}
    except usage_caps.UsageCapReachedError:
        existing = {}
    if not existing:
        try:
            saved = (_core().load_job_state(job_id) or {}).get("usage_caps")
        except Exception:  # noqa: BLE001 - state merge is best effort
            saved = None
        if isinstance(saved, Mapping):
            existing = dict(saved)
    wanted_calls = max_calls if max_calls is not None else existing.get("max_calls")
    wanted_tokens = max_tokens if max_tokens is not None else existing.get("max_tokens")
    try:
        saved = usage_caps.set_caps(job_id, max_calls=wanted_calls,
                                    max_tokens=wanted_tokens)
    except ValueError as exc:
        raise _fail("invalid_arguments", str(exc), exit_code=2) from exc
    except OSError as exc:
        raise _fail(
            "execution_failed",
            f"无法写入用量上限（{type(exc).__name__}）；未开始运行。",
            hint="检查数据目录权限后重试。",
            next_command=status_command(job_id, data_dir),
            extra={"job_id": job_id}) from exc
    if not saved:
        raise _fail(
            "execution_failed",
            "用量上限未能保存到任务状态，为避免未生效，未开始运行。",
            hint="稍后重试同一命令；已有进度不会丢失。",
            next_command=status_command(job_id, data_dir),
            extra={"job_id": job_id})


def _read_source(source: str, data_dir: Optional[Path] = None) -> tuple[Path, bytes]:
    recovery = schema_command("run", data_dir)
    text = str(source or "").strip()
    if not text:
        raise _fail("invalid_source", "缺少源文件路径。", next_command=recovery)
    path = Path(text).expanduser().resolve()
    try:
        if not path.is_file():
            raise _fail("invalid_source", f"找不到源文件：{path}", next_command=recovery)
        problem = source_suffix_problem(path.name)
        if problem:
            raise _fail("invalid_source", problem, next_command=recovery)
        data = path.read_bytes()
    except OSError as exc:
        raise _fail("invalid_source", f"无法读取源文件：{path}（{type(exc).__name__}）",
                    next_command=recovery) from exc
    if not data:
        raise _fail("invalid_source", f"{path.name} 是空文件，没有可翻译的内容。",
                    next_command=recovery)
    if len(data) > MAX_SOURCE_BYTES:
        raise _fail("invalid_source", f"{path.name} 超过 {MAX_SOURCE_BYTES // (1024 * 1024)} MB，请拆分后再导入。",
                    next_command=recovery)
    try:
        return path, import_bytes(path.name, data)
    except EbookConvertError as exc:
        raise _fail("invalid_source", f"{path.name}：{exc}", next_command=recovery) from exc


def _preset_values(name: str) -> Dict[str, Any]:
    label = PRESET_KEYS.get(str(name or "standard"))
    if label is None:
        raise _fail("invalid_arguments", f"未知预设：{name}（可选 fast / standard / precise）。")
    cfg = STRATEGY_PRESETS[label]
    bs, chars = batch_params(cfg)
    return {**{k: v for k, v in cfg.items() if k != "batch_profile"},
            "batch_size": bs, "max_batch_chars": chars}


def _source_language(value: Optional[str]) -> str:
    if value is None or not str(value).strip():
        return ""
    from folith import source_languages  # noqa: PLC0415

    matched = source_languages.match(str(value).strip())
    if not matched:
        raise _fail("invalid_arguments", f"未知原文语言：{value}。",
                    hint="例如 English / 简体中文 / 日本語；列表见 folith doctor。")
    return matched


def _style_rules(value: Optional[str], target_lang: str,
                 source_lang: str) -> tuple[str, str]:
    style = str(value or "").strip()
    if not style:
        return DEFAULT_STYLE_RULES, ""
    from folith import style_profile  # noqa: PLC0415

    style_id = style if style in style_profile.STYLE_PROFILES else style.casefold()
    if style_id not in style_profile.STYLE_PROFILES:
        options = " / ".join(style_profile.STYLE_PROFILES)
        raise _fail("invalid_arguments", f"未知风格：{value}（可选：{options}）。",
                    hint="例如 --style literary；省略则用默认风格。")
    return (style_profile.profile_to_rules(
        {"selected": style_id}, target_lang=target_lang,
        source_lang=source_lang), style_id)


def list_connections(data_dir: Path) -> list[dict[str, str]]:
    """Expose only saved selectors and the model settings used by --connection."""
    pin_data_dir(data_dir)
    profile = _core().load_provider_config() or {}
    from folith.model_connections import connection_may_forward  # noqa: PLC0415

    rows = []
    for row in profile.get("connections") or []:
        if not isinstance(row, Mapping):
            continue
        item = {
            "id": str(row.get("id") or ""),
            "name": str(row.get("name") or ""),
            "model": str(row.get("model") or ""),
            "reasoning_effort": str(row.get("reasoning_effort") or profile.get("reasoning_effort") or ""),
        }
        if connection_may_forward(row):
            item["may_forward"] = True
        rows.append(item)
    return rows


_ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_PROVIDER_CONFIG_KEYS = frozenset({
    "provider", "model", "api_key", "base_url", "reasoning_effort",
    "reviewer", "connections", "connection_roles", "connection_models",
    "connection_levels",
})


def _read_provider_config_raw(core: Any, data_dir: Optional[Path] = None) -> tuple[Optional[dict[str, Any]], Path]:
    """Read the existing config preserving unknown fields; refuse corrupt input.

    ``core.load_provider_config`` normalizes and drops unknown keys (and
    returns ``None`` for malformed JSON), so ``connections add`` must inspect
    the raw file before changing it.  A missing file is the only writable
    fresh state; any existing but unreadable/unrecognized file is left
    byte-for-byte untouched.
    """
    path = Path(core.provider_config_path())
    recovery = (connections_command(data_dir) if data_dir is not None
                else "folith connections --json")
    if not path.exists():
        return None, path
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001 - never echo raw config contents
        raise _fail(
            "invalid_arguments",
            "已有模型连接配置无法解析，未改动 provider_config.json；请先备份并修复后再试。",
            hint="恢复或备份 provider_config.json 后重试；本命令不会覆盖损坏配置。",
            next_command=recovery) from exc
    if not isinstance(raw, dict) or not any(key in raw for key in _PROVIDER_CONFIG_KEYS):
        raise _fail(
            "invalid_arguments",
            "已有 provider_config.json 不是可识别的模型连接配置，未改动该文件。",
            hint="请先备份并恢复 provider_config.json 后再重试。",
            next_command=recovery)
    connections = raw.get("connections")
    if connections is not None and (
            not isinstance(connections, list)
            or any(not isinstance(row, Mapping) for row in connections)):
        raise _fail(
            "invalid_arguments",
            "已有 provider_config.json 的 connections 列表格式损坏，未改动该文件。",
            hint="请先备份并修复 provider_config.json 后再重试。",
            next_command=recovery)
    for key in ("connection_roles", "connection_models", "connection_levels",
                "reviewer"):
        value = raw.get(key)
        if value is not None and not isinstance(value, Mapping):
            raise _fail(
                "invalid_arguments",
                f"已有 provider_config.json 的 {key} 格式损坏，未改动该文件。",
                hint="请先备份并修复 provider_config.json 后再重试。",
                next_command=recovery)
    return raw, path


def add_connection(data_dir: Path, *, name: Optional[str] = None,
                   provider: Optional[str] = None, model: Optional[str] = None,
                   api_key_env: Optional[str] = None,
                   base_url: Optional[str] = None,
                   may_forward: bool = False) -> dict[str, str]:
    """Create a saved model connection without accepting a key on argv.

    The API key is read from the environment variable named by
    ``api_key_env`` (never from the command line); only the public selector
    fields are returned.  Existing provider_config.json content, including
    legacy top-level defaults and unknown fields, is preserved; corrupt or
    unrecognized files are refused without writing.
    """
    resolved, core = pin_data_dir(data_dir), _core()
    _conn = connections_command(resolved)
    _schema_conn = schema_command("connections", resolved)
    clean_name = str(name or "").strip()
    clean_provider = str(provider or "").strip()
    clean_model = str(model or "").strip()
    env_name = str(api_key_env or "").strip() if api_key_env is not None else ""
    clean_base = str(base_url or "").strip()
    if not clean_name:
        raise _fail("invalid_arguments", "缺少连接名称 --name。",
                    hint="例如 --name 译者。", next_command=_schema_conn)
    if not clean_provider:
        raise _fail("invalid_arguments", "缺少提供商 --provider。",
                    hint="例如 --provider OpenAI。", next_command=_schema_conn)
    if not clean_model:
        raise _fail("invalid_arguments", "缺少模型 --model。",
                    hint="例如 --model gpt-5。", next_command=_schema_conn)
    providers = getattr(core, "PROVIDERS", {})
    provider_entry = providers.get(clean_provider) if isinstance(providers, Mapping) else None
    if not isinstance(provider_entry, Mapping):
        raise _fail("invalid_arguments", f"未知的提供商：{clean_provider}。",
                    hint="请用 folith schema connections --json 查看受支持的连接参数。",
                    next_command=_schema_conn)
    if api_key_env is not None and not env_name:
        raise _fail("invalid_arguments", "--api-key-env 不能为空。",
                    hint="请传入环境变量名，例如 --api-key-env OPENAI_API_KEY；密钥值不要放进命令行。",
                    next_command=_schema_conn)
    if env_name and not _ENV_NAME_RE.match(env_name):
        raise _fail("invalid_arguments",
                    "API Key 环境变量名格式无效（只会是字母、数字、下划线，且不以数字开头）。",
                    hint="例如 --api-key-env OPENAI_API_KEY；不要把密钥值放进命令行。",
                    next_command=_schema_conn)
    key = ""
    if env_name:
        key = str(os.environ.get(env_name) or "").strip()
        if not key:
            raise _fail("connection_missing",
                        "指定的 API Key 环境变量未设置或为空，未保存连接。",
                        hint="先设置该环境变量后重试（环境变量名和值不会回显）。",
                        next_command=_schema_conn)
    if clean_provider != "Local Gateway" and not key:
        raise _fail("invalid_arguments",
                    "缺少 API 密钥来源：请用 --api-key-env 指定保存密钥的环境变量名。",
                    hint="例如 --api-key-env OPENAI_API_KEY；不要把密钥值直接放进命令行。",
                    next_command=_schema_conn)
    if clean_base:
        try:
            clean_base = core.normalize_openai_base_url(clean_base)
            core.resolve_openai_base_url(clean_provider, clean_base)
        except Exception as exc:  # noqa: BLE001 - never echo a URL that may carry credentials
            raise _fail("invalid_arguments", "API 地址无效或格式不受支持。",
                        hint="请检查 --base-url。",
                        next_command=_schema_conn) from exc
    elif provider_entry.get("custom_base_url"):
        raise _fail("invalid_arguments", f"提供商 {clean_provider} 需要 --base-url。",
                    hint="请填写 OpenAI 兼容的 API 地址。",
                    next_command=_schema_conn)
    raw, path = _read_provider_config_raw(core, resolved)
    fresh = raw is None
    payload = dict(raw) if raw is not None else {}
    connections = [dict(row) for row in (payload.get("connections") or [])]         if not fresh else []
    roles_raw = payload.get("connection_roles")
    roles = dict(roles_raw) if isinstance(roles_raw, Mapping) else {}
    models_raw = payload.get("connection_models")
    models = dict(models_raw) if isinstance(models_raw, Mapping) else {}
    levels_raw = payload.get("connection_levels")
    levels = dict(levels_raw) if isinstance(levels_raw, Mapping) else {}
    conn_id = uuid.uuid4().hex
    profile = {
        "id": conn_id,
        "name": clean_name,
        "provider": clean_provider,
        "provider_id": "",
        "custom": bool(provider_entry.get("custom_base_url")),
        "model": clean_model,
        "models": [clean_model],
        "api_key": key,
        "base_url": clean_base,
        "protocol": str(provider_entry.get("kind") or "openai_compat"),
        "model_modalities": {},
        "reasoning_effort": "",
        "may_forward": bool(may_forward),
    }
    connections.append(profile)
    legacy_default = bool(raw is not None and any(
        str(raw.get(key_name) or "").strip()
        for key_name in ("provider", "model", "api_key", "base_url")))
    role_default = str(roles.get("translation") or "").strip()
    connections_existed = bool(raw is not None and raw.get("connections"))
    make_default = fresh or (
        not legacy_default and not role_default and not connections_existed)
    payload["connections"] = connections
    if make_default:
        payload["provider"] = clean_provider
        payload["model"] = clean_model
        payload["api_key"] = key
        payload["base_url"] = clean_base
        payload.setdefault("reasoning_effort", "")
        roles["translation"] = conn_id
        models["translation"] = clean_model
        payload["connection_roles"] = roles
        payload["connection_models"] = models
        payload.setdefault("connection_levels", levels)
    try:
        from folith.engine.credential_file import write_credential_json  # noqa: PLC0415

        write_credential_json(path, payload)
    except Exception as exc:  # noqa: BLE001 - only the type, never a credential-bearing message
        raise _fail("internal_error", f"无法保存连接配置（{type(exc).__name__}）。",
                    hint="请检查数据目录权限后重试。",
                    next_command=_conn, exit_code=1) from exc
    rows = list_connections(resolved)
    return next((row for row in rows if row["id"] == conn_id),
                {"id": conn_id, "name": clean_name, "model": clean_model,
                 "reasoning_effort": ""})

def _load_saved_profile() -> Dict[str, Any]:
    profile = _core().load_provider_config() or {}
    return dict(profile) if isinstance(profile, Mapping) else {}


def _role_overrides(connection: Optional[str] = None,
                    reviewer_connection: Optional[str] = None,
                    auxiliary_connection: Optional[str] = None,
                    vision_connection: Optional[str] = None) -> Dict[str, Optional[str]]:
    return {
        "translation": connection or None,
        "reviewer": reviewer_connection or None,
        "auxiliary": auxiliary_connection or None,
        "vision": vision_connection or None,
    }


def _resolve_role_targets(*, connection: Optional[str] = None,
                          reviewer_connection: Optional[str] = None,
                          auxiliary_connection: Optional[str] = None,
                          vision_connection: Optional[str] = None,
                          data_dir: Optional[Path] = None) -> Dict[str, Dict[str, Any]]:
    from folith import role_resolution  # noqa: PLC0415

    profile = _load_saved_profile()
    try:
        ocr_profile = _core().load_ocr_online_config() or {}
    except Exception:  # noqa: BLE001 - malformed OCR profile is "not configured"
        ocr_profile = {}
    try:
        return role_resolution.resolve_targets(
            profile,
            overrides=_role_overrides(
                connection, reviewer_connection,
                auxiliary_connection, vision_connection),
            ocr_profile=ocr_profile)
    except role_resolution.RoleResolutionError as exc:
        recovery = (connections_command(data_dir) if data_dir is not None
                    else "folith connections --json")
        raise _fail(exc.code, str(exc), hint=exc.hint,
                    next_command=recovery) from exc


def _connection_view(targets: Mapping[str, Mapping[str, Any]]) -> Dict[str, Any]:
    from folith import role_resolution  # noqa: PLC0415

    translation = targets["translation"]
    return {
        "values": role_resolution.translation_provider_values(translation),
        "label": translation.get("connection") or "",
        "provider": translation.get("provider") or "",
        "model": translation.get("model") or "",
        "id": str(translation.get("connection_id") or ""),
        "name": str(translation.get("connection") or ""),
        "reasoning_effort": str(translation.get("reasoning_effort") or ""),
        "may_forward": bool(translation.get("may_forward")),
        "targets": targets,
    }


def _resolve_connection(connection: Optional[str], *,
                        data_dir: Optional[Path] = None) -> Dict[str, Any]:
    return _connection_view(_resolve_role_targets(
        connection=connection, data_dir=data_dir))


def _public_url(value: Any) -> str:
    from folith import model_roles  # noqa: PLC0415
    return model_roles.public_base_url(str(value or ""))


def _contract(sources: SettingsSources) -> JobConfig:
    try:
        return JobConfig.from_settings(resolve_effective_settings(sources.with_state({})))
    except JobConfigError as exc:
        raise _fail("config_conflict", str(exc), hint="检查预设、目标语言与连接配置。") from exc


def _privacy_detail(contract: JobConfig, *, may_forward: bool = False) -> Dict[str, Any]:
    from folith import privacy_mode  # noqa: PLC0415
    assessment = privacy_mode.egress_assessment(
        contract.provider, contract.translator_base_url or "",
        may_forward=bool(may_forward))
    reason = privacy_mode.privacy_mode_blocks(
        "translation", provider=contract.provider,
        base_url=contract.translator_base_url or "",
        may_forward=bool(may_forward))
    return {
        **assessment,
        "privacy_reason": reason,
        "privacy_mode": bool(privacy_mode.is_enabled()),
        "privacy_blocked": bool(reason),
    }


def _privacy(contract: JobConfig, *, may_forward: bool = False) -> tuple[bool, str, bool]:
    detail = _privacy_detail(contract, may_forward=may_forward)
    return (bool(detail["online"]), str(detail["privacy_reason"]),
            bool(detail["privacy_mode"]))


def _busy(job_id: str, resolved: Path) -> bool:
    if get_job(job_id, output_dir=resolved) is None:
        return False
    if job_has_live_worker(job_id):
        return True
    try:
        return bool(_core()._worker_lock_held(job_id))
    except Exception:  # noqa: BLE001 - liveness probe must never block on status
        return False


def _complete(job_id: str, resolved: Path) -> bool:
    with wait_poll_context("run"):
        payload = job_status_view(job_id, resolved)
    return (str(payload.get("status") or "") == "completed"
            and not job_has_live_worker(job_id))


def _wait_status_view(job_id: str, resolved: Path) -> Dict[str, Any]:
    with wait_poll_context("run"):
        return job_status_view(job_id, resolved)


def _job_result(job_id: str, p: Mapping[str, Any], reused: bool,
                resolution: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    result = {"job_id": job_id, "status": str(p.get("status") or ""),
              "status_label": str(p.get("status_label") or ""), "stage": str(p.get("stage") or ""),
              "progress": p.get("progress") or {"done": None, "total": None, "percent": None},
              "active": bool(p.get("active")),
              "blocking_count": int(p.get("blocking_count") or 0),
              "can_deliver": bool(p.get("can_deliver")),
              "next_action": str(p.get("next_action") or ""),
              "error": str(p.get("error") or ""),
              "usage": p.get("usage") or _usage_payload({}, job_id=job_id),
              "last_model_error": p.get("last_model_error"),
              "reused": bool(reused), "dry_run": False, "plan": None}
    if resolution is not None:
        result["resolution"] = dict(resolution)
    result.update({key: p[key] for key in ("missing_review_segments", "review_hint")
                   if key in p})
    add_scope_fields(result, p.get("page_scope"))
    return result

def _dry_result(job_id: str, plan: Dict[str, Any], reused: bool) -> Dict[str, Any]:
    result = {"job_id": job_id, "status": "dry_run", "status_label": "预演（未运行）", "stage": "",
              "progress": {"done": None, "total": None, "percent": None}, "active": False,
              "blocking_count": 0, "can_deliver": False, "next_action": f"gui:{job_id}/workbench",
              "error": "", "usage": _usage_payload({}, job_id=job_id), "reused": bool(reused),
              "dry_run": True, "plan": plan}
    add_scope_fields(result, plan.get("page_scope"))
    return result


def _plan(path: Path, contract: JobConfig, conn: Mapping[str, Any], preset: str,
          project_id: Optional[str], online: bool, blocked: bool, privacy_on: bool,
          conflict: list[str], figures: Optional[Mapping[str, Any]] = None,
          egress: Optional[Mapping[str, Any]] = None,
          *, source_lang: str = "", style: str = "",
          page_range: Optional[str] = None,
          page_scope: Optional[Mapping[str, Any]] = None,
          resolution: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    figures = figures or {}
    plan = {"source": str(path), "preset": preset, "target_lang": contract.target_lang,
            "source_lang": source_lang, "style": style,
            "project_id": project_id, "connection": str(conn.get("label") or ""),
            "provider": str(contract.provider or ""), "model": str(contract.model or ""),
            "base_url": _public_url(contract.translator_base_url or ""), "online": bool(online),
            "endpoint_local": bool((egress or {}).get("endpoint_local")),
            "may_forward": bool((egress or {}).get("may_forward")),
            "forwards_to_cloud": bool((egress or {}).get("forwards_to_cloud")),
            "egress": str((egress or {}).get("egress") or ""),
            "egress_note": str((egress or {}).get("egress_note") or ""),
            "roles": {
                str(role): dict(info)
                for role, info in ((egress or {}).get("roles") or {}).items()
                if isinstance(info, Mapping)},
            "enabled_roles": list((egress or {}).get("enabled_roles") or []),
            "blocked_roles": list((egress or {}).get("blocked_roles") or []),
            "privacy_blocked_roles": list((egress or {}).get("blocked_roles") or []),
            "online_roles": list((egress or {}).get("online_roles") or []),
            "privacy_reason": str((egress or {}).get("privacy_reason") or ""),
            "privacy_mode": bool(privacy_on), "privacy_blocked": bool(blocked),
            "segment_count": figures.get("segment_count"),
            "estimated_calls": figures.get("estimated_calls"),
            "estimated_tokens": figures.get("estimated_tokens"),
            "conflict_fields": list(conflict),
            "resolution": dict(resolution) if resolution is not None else None,
            "ocr_mode": str(contract.ocr_mode or ""),
            "ocr_engine": str(contract.ocr_backend or ""),
            "ocr_language": str(contract.ocr_language or ""),
            "effective_config": {n: getattr(contract, n) for n in _CFG_FIELDS}}
    scope = page_scope or page_range
    if scope:
        from folith.page_scope import add_scope_fields, build_page_scope  # noqa: PLC0415

        if not isinstance(scope, Mapping):
            scope = build_page_scope(page_range)
        add_scope_fields(plan, scope)
        if page_range and not plan.get("page_range"):
            plan["page_range"] = page_range
    return plan

_PAGE_RANGE_RE = re.compile(r"^\s*(\d+)\s*(?:-\s*(\d+))?\s*$")


def _parse_page_range(spec: Optional[str], data_dir: Optional[Path] = None) -> tuple[int, int, str]:
    recovery = schema_command("run", data_dir)
    text = str(spec or "").strip()
    match = _PAGE_RANGE_RE.match(text) if text else None
    if not match:
        raise _fail("invalid_arguments", "--pages 需要页码范围，例如 69-163。",
                    hint="仅 PDF 支持 --pages；单页可写 N，范围写 N-M（含首尾）。",
                    next_command=recovery)
    start = int(match.group(1))
    end = int(match.group(2) or start)
    if start < 1 or end < start:
        raise _fail("invalid_arguments", f"页码范围无效：{text}（需要 1 <= 起始 <= 结束）。",
                    hint="例如 --pages 69-163。", next_command=recovery)
    return start, end, f"{start}-{end}"


def _select_pdf_pages(path: Path, data: bytes,
                      pages: Optional[str], data_dir: Optional[Path] = None) -> tuple[bytes, Optional[dict[str, Any]]]:
    """Crop a PDF to the inclusive page range before it enters import.

    Applying the range before task identity/import means only those pages are
    extracted and stored.  The returned scope records the selected range,
    original total pages and omitted ranges so the delivery contract cannot
    present a partial import as a complete book.
    """
    if pages is None:
        return data, None
    start, end, normalized = _parse_page_range(pages, data_dir)
    recovery = schema_command("run", data_dir)
    if path.suffix.lower() != ".pdf":
        raise _fail("invalid_arguments", "--pages 仅支持 PDF 源文件。",
                    hint="DOCX/TXT/EPUB 等格式不支持按页选择。",
                    next_command=recovery)
    try:
        import pymupdf as fitz  # noqa: PLC0415 - the old ``fitz`` name prints to stdout
    except Exception as exc:  # noqa: BLE001
        raise _fail("internal_error", "无法加载 PDF 页码支持。",
                    hint="请确认 PyMuPDF 已安装。",
                    next_command=recovery, exit_code=1) from exc
    from folith.page_scope import build_page_scope  # noqa: PLC0415

    try:
        with fitz.open(stream=data, filetype="pdf") as source:
            count = int(source.page_count)
            if count <= 0:
                raise _fail("invalid_source", "PDF 不包含任何页面，无法选择页码范围。",
                            hint="请检查源文件是否完整。")
            if end > count:
                raise _fail("invalid_arguments",
                            f"页码范围 {normalized} 超出 PDF 总页数 {count}。",
                            hint=f"请使用 1 到 {count} 之间的页码。",
                            next_command=recovery)
            out = fitz.open()
            try:
                out.insert_pdf(source, from_page=start - 1, to_page=end - 1)
                # PyMuPDF otherwise writes a fresh random /ID on every save;
                # deterministic bytes keep dry-run and reruns on the same page
                # range on the same task id.
                selected = out.tobytes(no_new_id=True)
            finally:
                out.close()
    except CliCommandError:
        raise
    except Exception as exc:  # noqa: BLE001 - don't echo PDF internals/paths
        raise _fail("invalid_source", f"无法读取 PDF 页码范围（{type(exc).__name__}）。",
                    hint="请确认文件是未加密且完整的 PDF。") from exc
    if not selected:
        raise _fail("invalid_source", "PDF 页码范围没有产生可导入的内容。",
                    hint="请检查源文件与页码。")
    scope = build_page_scope(normalized, count)
    return selected, scope


def _record_page_range(core: Any, job_id: str, page_scope: Optional[Mapping[str, Any]]) -> None:
    if not page_scope or not page_scope.get("page_range"):
        return
    page_range = str(page_scope["page_range"])
    desired = {
        "page_range": page_range,
        "source_total_pages": page_scope.get("source_total_pages"),
        "omitted_page_ranges": list(page_scope.get("omitted_page_ranges") or []),
        "omitted_page_count": page_scope.get("omitted_page_count"),
    }
    lock = core.job_state_mutation_lock(job_id)
    with lock:
        state = core.load_job_state(job_id)
        if not isinstance(state, Mapping):
            return
        if all(state.get(key) == value for key, value in desired.items()):
            return
        state = dict(state)
        state.update(desired)
        core.save_job_state(job_id, state)


def _plan_figures(path: Path, data: bytes, contract: JobConfig) -> Dict[str, Any]:
    """Read-only rough segment/call/token estimate for an offline dry-run plan."""
    try:
        core = _core()
        paragraphs, _warnings, _report = core.extract_document_paragraphs_with_report(
            imported_filename(path.name), data, ocr_mode="off", ocr_max_pages=0)
        paragraphs = [str(item).strip() for item in paragraphs if str(item).strip()]
        if not paragraphs:
            return {}
        segments, _meta = core.segment_source_paragraphs(
            paragraphs, mode=getattr(contract, "segmentation_mode", None))
        segments = [str(item) for item in segments if str(item).strip()]
        if not segments:
            return {}
        segment_count = len(segments)
        chars = sum(len(item) for item in segments)
        batches = max(segment_count / max(1, int(contract.batch_size or 4)),
                      chars / max(1, int(contract.max_batch_chars or 2400)), 1.0)
        calls = math.ceil(batches)
        tokens = int(round(calls * 400 + chars * 0.3))
        if contract.enable_understanding:
            extra = max(2, math.ceil(chars / 12000))
            calls += extra
            tokens += int(round(chars * 0.3 + extra * 350))
        if contract.auto_term:
            calls += 1
            tokens += 800
        if contract.knowledge_feedback or contract.strict_terminology_governance:
            feedback = math.ceil(batches * 0.9)
            calls += feedback
            tokens += feedback * 500
        if contract.enable_review:
            review_calls = max(1, math.ceil(batches * 0.1))
            calls += review_calls
            tokens += int(round(chars * 0.4))
        return {"segment_count": segment_count,
                "estimated_calls": int(calls),
                "estimated_tokens": int(tokens)}
    except Exception:  # noqa: BLE001 - estimates must never block an offline plan
        return {}


def _usage_cap_paused(payload: Mapping[str, Any]) -> bool:
    if str(payload.get("status") or "") != "paused":
        return False
    caps = ((payload.get("usage") or {}).get("caps") or {})
    if caps.get("exceeded") or caps.get("corrupt"):
        return True
    runtime = payload.get("runtime") or {}
    texts = (
        str(payload.get("error") or ""),
        str(runtime.get("detail") or ""),
        str(runtime.get("message") or ""),
        str(payload.get("status_label") or ""),
    )
    return any("用量上限" in text or "用量到上限" in text for text in texts)


def _wait(job_id: str, resolved: Path, on_started: Optional[Callable[[str, bool], None]],
          reused: bool, on_progress: Optional[Callable[[Dict[str, Any]], None]] = None,
          *, connection: Optional[str] = None,
          resolution: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    if on_started is not None:
        on_started(job_id, reused)
    last_seen = None
    try:
        while True:
            payload = _wait_status_view(job_id, resolved)
            if on_progress is not None and payload != last_seen:
                on_progress(payload)
                last_seen = payload
            if (str(payload.get("status") or "") in _TERMINAL
                    and not job_has_live_worker(job_id)):
                break
            time.sleep(0.05)
    except KeyboardInterrupt:
        try:
            stop_job_for_exit(job_id)
        except Exception:  # noqa: BLE001
            pass
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline and job_has_live_worker(job_id):
            time.sleep(0.05)
        error = _fail("interrupted", f"运行已中断，进度已保存（任务 {job_id}）。",
                      hint="用 folith resume 继续该任务。",
                      next_command=resume_command(job_id, resolved,
                                                  connection=connection))
        error.ctrl_c = True  # type: ignore[attr-defined]
        raise error from None
    payload = _wait_status_view(job_id, resolved)
    status = str(payload.get("status") or "")
    detail = str(payload.get("error") or (payload.get("runtime") or {}).get("detail") or "")
    if status == "failed":
        raise _fail("execution_failed", f"任务执行失败：{detail or status}",
                    hint="用 folith status 查看任务，或在桌面端打开任务处理。",
                    next_command=status_command(job_id, resolved))
    if status in {"interrupted", "cancelled", "stalled"}:
        raise _fail("interrupted", f"任务未完成（{status}），进度已保存。",
                    hint="用 folith resume 继续该任务。",
                    next_command=resume_command(job_id, resolved, connection=connection))
    if status == "paused" and ("隐私" in detail or "Privacy" in detail):
        raise _fail("privacy_blocked", detail or "隐私模式阻止了非本机请求，任务已暂停。",
                    hint="改用本机连接或关闭隐私模式后再恢复；先用 doctor 查看隐私与连接状态。",
                    next_command=doctor_command(resolved))
    if _usage_cap_paused(payload):
        try:
            full = job_status_view(job_id, resolved)
        except Exception:  # noqa: BLE001 - keep the polling payload on read failure
            full = payload
        full_detail = str(full.get("error")
                          or (full.get("runtime") or {}).get("detail") or detail)
        caps = ((full.get("usage") or {}).get("caps") or {})
        raise _fail(
            "usage_cap_reached",
            full_detail or "本任务用量已达上限，已暂停；调高上限后可继续。"
                           "调高上限会增加费用，AI Agent 应先征得用户同意。",
            hint="用 folith resume <任务ID> --max-calls N 或 --max-tokens N "
                 "调高上限后继续；已完成的译文不会重做。"
                 "调高上限会增加费用，AI Agent 应先征得用户同意。",
            next_command=resume_command(job_id, resolved, connection=connection),
            exit_code=3,
            extra={"job_id": job_id},
            details={"job_id": job_id, "usage_caps": caps})
    if status in {"paused", "waiting_manual", "idle_incomplete"}:
        raise _fail("needs_human", detail or "任务已保存进度并等待人工确认或继续。",
                    hint="在桌面端确认，或用 folith resume 继续。",
                    next_command=f"gui:{job_id}/workbench")
    return _job_result(job_id, payload, reused=reused, resolution=resolution)


def _run_project_id(core, project_id: Optional[str]) -> Optional[str]:
    """Validate an explicit project selector before any source/state/model work.

    Omitted values and the system workspace keep their historical "unclassified"
    representation (``None``).  A non-empty project that no longer has a record
    is a hard error instead of silently clearing the task's ownership.
    """
    from folith import project as project_model  # noqa: PLC0415

    raw = str(project_id or "").strip()
    if not raw or project_model.is_system_project_id(raw):
        return None
    project = core.load_project(raw)
    if project is None:
        raise _fail(
            "project_not_found",
            f"项目不存在或已删除：{raw}",
            hint="用 folith projects list --json 查看真实项目 ID；省略 --project 表示未分类。",
            next_command="folith projects list --json",
            exit_code=2,
        )
    return str(project["project_id"])


def _conflict_error(resolution: Mapping[str, Any], resolved: Path) -> CliCommandError:
    differences = list(resolution.get("differences") or [])
    existing_id = str(resolution.get("existing_job_id") or "")
    fields_text = "、".join(
        str(item.get("label") or item.get("field") or "")
        for item in differences if isinstance(item, Mapping)) \
        or "、".join(str(name) for name in resolution.get("conflict_fields") or [])
    message = (f"同一内容/项目/目标语言的任务 {existing_id or '（已有）'} 已存在，"
               f"配置不同：{fields_text}。")
    hint = ("不会静默覆盖或替换已有结果；复用旧结果请加 --reuse-existing（不调用模型），"
            "另建任务用新配置请加 --new-task（保留旧任务），或在桌面端打开原任务。")
    details = {
        "existing_job": resolution.get("existing_task"),
        "differences": differences,
        "resolution": dict(resolution),
    }
    extra = {
        "existing_job_id": existing_id or None,
        "conflict_fields": list(resolution.get("conflict_fields") or []),
        "differences": differences,
        "choices": list(resolution.get("choices") or ["--reuse-existing", "--new-task"]),
    }
    next_command = (show_command(existing_id, resolved) if existing_id
                    else schema_command("run", resolved))
    return _fail("config_conflict", message, hint=hint, next_command=next_command,
                 details=details, extra=extra)


def _prepare_tabular_mapping(
    path: Path,
    data: bytes,
    mapping_path: Optional[str],
    data_dir: Optional[Path] = None,
) -> Optional[Dict[str, Any]]:
    """Validate/resolve tabular mapping before any model call; stop with exit 3 if undecided."""
    from folith.command_line import shell_token  # noqa: PLC0415
    from folith.tabular import common as tab_common, document as tab_doc, pipeline as tab_pipe  # noqa: PLC0415

    if not tab_pipe.is_tabular_filename(path.name):
        if mapping_path is not None and str(mapping_path).strip():
            raise _fail(
                "invalid_arguments",
                f"--mapping 仅适用于表格/键值文件，不适用于 {path.name}。",
                hint="去掉 --mapping 后重试。",
                next_command=schema_command("run", data_dir),
                exit_code=2,
            )
        return None

    explicit_mapping: Optional[Dict[str, Any]] = None
    if mapping_path is not None and str(mapping_path).strip():
        mp = Path(str(mapping_path).strip()).expanduser().resolve()
        try:
            raw_json = json.loads(mp.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            raise _fail(
                "invalid_arguments",
                f"无法读取列映射文件 {mp}：{type(exc).__name__}",
                hint="请提供合法的 UTF-8 JSON 列映射文件。",
                next_command=schema_command("run", data_dir),
                exit_code=2,
            ) from exc
        if not isinstance(raw_json, dict):
            raise _fail(
                "invalid_arguments",
                "列映射文件顶层必须是 JSON 对象。",
                hint="请检查 --mapping 文件格式。",
                next_command=schema_command("run", data_dir),
                exit_code=2,
            )
        explicit_mapping = tab_pipe._normalize_mapping_for_open(raw_json)

    try:
        opened = tab_doc.open_document(path.name, data, mapping=explicit_mapping)
    except (tab_common.EditConflictError, tab_common.ParseError) as exc:
        raise _fail(
            "invalid_arguments",
            f"表格文件或列映射无效：{exc}",
            hint="请检查列索引、角色名与表头设置后重试。",
            next_command=schema_command("run", data_dir),
            exit_code=2,
        ) from exc

    if opened.get("needs_mapping"):
        suggested = opened.get("suggested_mapping") or {}
        next_cmd = f"folith run {shell_token(str(path))} --mapping mapping.json --json"
        raise _fail(
            "needs_human",
            f"表格文件 {path.name} 存在未定列，尚未调用任何模型；请先确认列映射。",
            hint="请将确认后的列映射保存为 JSON 文件，再用 --mapping <文件> 指定后重新运行。",
            next_command=next_cmd,
            exit_code=3,
            details={"format": opened.get("format"), "suggested_mapping": suggested},
            extra={"format": opened.get("format"), "suggested_mapping": suggested},
        )
    return opened


def _tabular_locked_summary(tab_opened: Mapping[str, Any]) -> Dict[str, Any]:
    """Build structured pre-translation locked-unit summary from *tab_opened*."""
    locked_by_reason = {
        str(k): int(v)
        for k, v in sorted((tab_opened.get("locked_by_reason") or {}).items())
        if int(v) > 0
    }
    fully_locked = [
        {
            "sheet": str(item.get("sheet") or ""),
            "unit_count": int(item.get("unit_count") or 0),
            "reasons": {
                str(rk): int(rv)
                for rk, rv in sorted((item.get("reasons") or {}).items())
                if int(rv) > 0
            },
        }
        for item in (tab_opened.get("fully_locked_sheets") or ())
        if isinstance(item, Mapping)
    ]
    return {
        "locked_count": sum(locked_by_reason.values()),
        "locked_by_reason": locked_by_reason,
        "fully_locked_sheets": fully_locked,
    }


def _format_tabular_locked_notices(summary: Mapping[str, Any]) -> List[str]:
    """Render concise human notices for locked rows and fully-locked worksheets."""
    lines: List[str] = []
    locked_count = int(summary.get("locked_count") or 0)
    by_reason = summary.get("locked_by_reason") or {}
    if locked_count > 0 and isinstance(by_reason, Mapping):
        parts = "、".join(f"{k}: {int(v)}" for k, v in sorted(by_reason.items()) if int(v) > 0)
        lines.append(f"锁定行统计（不送模型、原样保留）：共 {locked_count} 条（{parts}）")
    for item in summary.get("fully_locked_sheets") or ():
        if not isinstance(item, Mapping):
            continue
        sheet = str(item.get("sheet") or "")
        cnt = int(item.get("unit_count") or 0)
        reasons = item.get("reasons") or {}
        r_text = "、".join(f"{k}: {int(v)}" for k, v in sorted(reasons.items()) if int(v) > 0)
        lines.append(
            f"提示：工作表「{sheet}」全部 {cnt} 行均已锁定（原因：{r_text}），不会调用模型翻译该表。"
        )
    return lines


def _emit_pre_translation_tabular_notices(tab_opened: Optional[Mapping[str, Any]]) -> None:
    """Print locked-row counts and fully-locked sheet warnings to stderr before any model call."""
    if not isinstance(tab_opened, Mapping):
        return
    notices = _format_tabular_locked_notices(_tabular_locked_summary(tab_opened))
    for line in notices:
        print(line, file=sys.stderr, flush=True)


def _record_tabular_mapping(core: Any, job_id: str, tab_opened: Mapping[str, Any]) -> None:
    """Persist confirmed tabular mapping and enable original-tabular delivery before start."""
    with core.job_state_mutation_lock(job_id):
        state = core.load_job_state(job_id)
        if not isinstance(state, dict):
            return
        existing = state.get("tabular") if isinstance(state.get("tabular"), dict) else {}
        if not existing.get("mapping_confirmed"):
            state["tabular"] = {
                "version": 1,
                "format": str(tab_opened.get("format") or ""),
                "source_sha256": str(tab_opened.get("source_sha256") or ""),
                "mapping": dict(tab_opened.get("mapping") or {}),
                "retranslate_existing": bool(existing.get("retranslate_existing", False)),
                "unit_ids": list(existing.get("unit_ids") or []),
                "mapping_confirmed": True,
            }
        dc = dict(state.get("delivery_config") or core.default_delivery_config())
        dc["deliver_original_tabular"] = True
        state["delivery_config"] = dc
        core.save_job_state(job_id, state)


def _ocr_choices() -> str:
    from folith import ocr_backends as _ocr_backends  # noqa: PLC0415

    return " / ".join(_ocr_backends.SUPPORTED_BACKENDS)


def _ocr_explicit_settings(ocr_mode: Optional[str], ocr_engine: Optional[str],
                            source_value: Optional[str], resolved: Optional[Any] = None
                            ) -> Dict[str, Any]:
    """Validate OCR choices and build the explicit settings entries.

    Raises CliCommandError for an invalid mode or an unknown engine name.
    Availability is checked separately once the connection contract exists.
    A declared source language also becomes the default OCR language so an
    English scan is not silently read as Simplified Chinese plus English.
    """
    extra: Dict[str, Any] = {}
    recovery = (schema_command("run", resolved) if resolved is not None
                else "folith schema run --json")
    if ocr_mode is not None:
        mode = str(ocr_mode).strip().lower()
        if mode not in _VALID_OCR_MODES:
            raise _fail(
                "invalid_arguments",
                f"--ocr-mode 取值无效：{ocr_mode}（可选 {' / '.join(_VALID_OCR_MODES)}）。",
                hint="auto 自动判断是否需要 OCR；force 强制 OCR；off 禁用 OCR 仅用文本层。",
                next_command=recovery, exit_code=2)
        extra["ocr_mode"] = mode
    if ocr_engine is not None:
        from folith import ocr_backends as _ocr_backends  # noqa: PLC0415
        from folith.ocr_backends import OCRUnavailable  # noqa: PLC0415

        engine_raw = str(ocr_engine).strip()
        choices = _ocr_choices()
        try:
            normalized = _ocr_backends.normalize_backend(engine_raw)
        except OCRUnavailable as exc:
            raise _fail(
                "invalid_arguments",
                f"--ocr-engine 取值无效：{engine_raw}（可选 {choices}）。",
                hint="auto 自动选择；tesseract / paddle 本机 OCR；online 调用视觉模型（需配置视觉连接）。",
                next_command=recovery, exit_code=2) from exc
        extra["ocr_backend"] = normalized
    code = _source_ocr_language(source_value)
    if code:
        extra["ocr_language"] = code
    return extra


def _source_ocr_language(source_value: Optional[str]) -> str:
    """The OCR language a declared source language defaults to."""
    if not source_value:
        return ""
    from folith import source_languages  # noqa: PLC0415

    return str(source_languages.ocr_code(source_value) or "")


def _ocr_engine_unavailable_reason(engine: str, contract: JobConfig, core: Any) -> str:
    language = str(contract.ocr_language or "eng")
    if engine == "tesseract":
        if not core._find_tesseract():
            return "未找到本机 Tesseract 可执行文件"
        return ""
    if engine == "paddle":
        try:
            status = core.ocr_engine_status("paddle", language)
        except Exception as exc:  # noqa: BLE001 - report the real reason, not a trace
            return f"{type(exc).__name__}: {exc}"
        if not status.get("ok"):
            return str(status.get("message") or status.get("state") or "PaddleOCR 不可用")
        return ""
    if engine == "online":
        try:
            ocr_profile = core.load_ocr_online_config()
        except Exception:  # noqa: BLE001 - malformed profile counts as absent
            ocr_profile = None
        if ocr_profile:
            status = core.ocr_engine_status("online")
            if not status.get("ok"):
                return str(status.get("message") or "线上 OCR 未配置")
            return ""
        problem = contract.connection_problem()
        if not problem:
            return ""
        status = core.ocr_engine_status("online")
        if status.get("ok"):
            return ""
        return str(status.get("message") or problem or "线上 OCR 未配置")
    if engine == "auto":
        if core._find_tesseract():
            return ""
        try:
            status = core.ocr_engine_status("paddle", language)
        except Exception as exc:  # noqa: BLE001
            return f"未找到 Tesseract，且 PaddleOCR 不可用（{type(exc).__name__}: {exc}）"
        if status.get("ok"):
            return ""
        return ("未找到 Tesseract，且 PaddleOCR 不可用"
                f"（{status.get('message') or status.get('state') or '未安装'}）")
    return "未知的 OCR 引擎"


def _validate_ocr_engine_available(engine: Optional[str], contract: JobConfig,
                                   resolved: Optional[Path] = None) -> None:
    """Refuse an explicitly chosen engine that cannot run on this machine."""
    if not engine:
        return
    core = _core()
    reason = _ocr_engine_unavailable_reason(str(engine), contract, core)
    if not reason:
        return
    choices = _ocr_choices()
    raise _fail(
        "invalid_arguments",
        f"OCR 引擎不可用：{engine}（{reason}）；可选值：{choices}。",
        hint="先运行 folith doctor --json 查看本机 OCR 资源，或改用可用的引擎（"
             f"{choices}）。",
        next_command=doctor_command(resolved), exit_code=2)


def _scan_choice_next_command(source: Any, data_dir: Path, *,
                              target_lang: Optional[str] = None,
                              preset: str = "standard",
                              source_lang: Optional[str] = None,
                              style: Optional[str] = None,
                              project_id: Optional[str] = None,
                              connection: Optional[str] = None,
                              reviewer_connection: Optional[str] = None,
                              auxiliary_connection: Optional[str] = None,
                              vision_connection: Optional[str] = None,
                              pages: Optional[str] = None,
                              reuse_existing: bool = False,
                              new_task: bool = False,
                              detach: bool = False,
                              ocr_engine: Optional[str] = None,
                              max_calls: Any = None,
                              max_tokens: Any = None,
                              ocr_mode: str = "force") -> str:
    args: list[Any] = ["run", str(source)]
    for flag, value in (
            ("--target", target_lang),
            ("--preset", preset if preset != "standard" else None),
            ("--source", source_lang),
            ("--style", style),
            ("--project", project_id),
            ("--connection", connection),
            ("--reviewer-connection", reviewer_connection),
            ("--auxiliary-connection", auxiliary_connection),
            ("--vision-connection", vision_connection),
            ("--pages", pages),
            ("--max-calls", max_calls),
            ("--max-tokens", max_tokens),
            ("--ocr-engine", ocr_engine)):
        if value is not None and str(value) != "":
            args += [flag, value]
    if reuse_existing:
        args.append("--reuse-existing")
    if new_task:
        args.append("--new-task")
    if detach:
        args.append("--detach")
    args += ["--ocr-mode", ocr_mode, "--json"]
    return format_cli(*args, data_dir=data_dir)


def _ensure_scan_choice(path: Path, data: bytes, *, source_language: Any,
                        ocr_mode: Optional[str], next_command: str) -> None:
    """Ask for an explicit choice when a scanned layer cannot be verified."""
    if ocr_mode is not None or path.suffix.lower() != ".pdf":
        return
    try:
        from folith import text_layer_quality as _quality  # noqa: PLC0415
        report = _quality.assess_pdf_text_layer(
            data, source_language=source_language)
    except Exception:  # noqa: BLE001 - the extraction gate still runs later
        return
    if not report.get("scan_choice_required"):
        return
    layer = str(report.get("scan_layer_sample") or "").strip()[:160]
    ocr = str(report.get("scan_ocr_sample") or "").strip()[:160]
    lines = ["扫描件的内嵌文字层可能有错字，无法自动确认。"]
    if layer:
        lines.append(f"内嵌文字：{layer}")
    reason = str((report.get("tesseract") or {}).get("reason") or "")
    if ocr:
        lines.append(f"本机 OCR：{ocr}")
    elif reason == "not_installed":
        lines.append("本机 OCR：未安装 Tesseract，无法生成对照。")
    else:
        lines.append("本机 OCR：不可用，无法生成对照。")
    raise _fail(
        "needs_human", "\n".join(lines),
        hint="请对照两种识别结果，选择使用内嵌文字（--ocr-mode auto）或重新识别（--ocr-mode force）后重试。",
        next_command=next_command, exit_code=3)


def run_job(source: str, data_dir: Path, *, target_lang: Optional[str] = None,
            preset: str = "standard", project_id: Optional[str] = None,
            connection: Optional[str] = None, source_lang: Optional[str] = None,
            reviewer_connection: Optional[str] = None,
            auxiliary_connection: Optional[str] = None,
            vision_connection: Optional[str] = None,
            style: Optional[str] = None, dry_run: bool = False,
            pages: Optional[str] = None,
            mapping: Optional[str] = None,
            reuse_existing: bool = False, new_task: bool = False,
            max_calls: Any = None, max_tokens: Any = None, max_usd: Any = None,
            on_started: Optional[Callable[[str, bool], None]] = None,
            on_progress: Optional[Callable[[Dict[str, Any]], None]] = None,
            ocr_mode: Optional[str] = None,
            ocr_engine: Optional[str] = None) -> Dict[str, Any]:
    max_calls, max_tokens = parse_usage_caps(max_calls, max_tokens, max_usd)
    resolved, core = pin_data_dir(data_dir), _core()
    _ocr_explicit_settings(ocr_mode, ocr_engine, None, resolved)
    if reuse_existing and new_task:
        raise _fail("invalid_arguments", "--reuse-existing 与 --new-task 不能同时使用。",
                    hint="只选一个：复用已有结果不调用模型，或另建任务按请求配置运行。",
                    next_command=schema_command("run", resolved))
    proj = _run_project_id(core, project_id)
    path, data = _read_source(source, resolved)
    data, page_scope = _select_pdf_pages(path, data, pages, resolved)
    tab_opened = _prepare_tabular_mapping(path, data, mapping, resolved)
    page_range = str(page_scope["page_range"]) if page_scope else None
    from folith import privacy_mode, role_resolution  # noqa: PLC0415
    targets = _resolve_role_targets(
        connection=connection, reviewer_connection=reviewer_connection,
        auxiliary_connection=auxiliary_connection,
        vision_connection=vision_connection, data_dir=resolved)
    conn = _connection_view(targets)
    target = str(target_lang).strip() if str(target_lang or "").strip() else DEFAULT_TARGET_LANG
    source_value = _source_language(source_lang)
    from folith import source_languages  # noqa: PLC0415
    effective_source = source_value or source_languages.detect_from_bytes(
        imported_filename(path.name), data)
    style_rules, style_id = _style_rules(style, target, effective_source)
    ocr_extra = _ocr_explicit_settings(ocr_mode, ocr_engine, source_value, resolved)
    explicit = {**_preset_values(preset), "target_lang": target,
                "style_rules": style_rules,
                **role_resolution.contract_explicit_values(targets),
                **ocr_extra}
    if source_value:
        explicit["source_lang"] = source_value
    sources = SettingsSources(explicit=explicit,
                              provider_profile=dict(conn["values"]))
    contract = _contract(sources)
    _validate_ocr_engine_available(ocr_extra.get("ocr_backend"), contract, resolved)
    if contract.connection_problem():
        raise _fail("connection_missing", f"连接不可用：{contract.connection_problem()}",
                    hint="在桌面端补全连接后重试。",
                    next_command=connections_command(resolved))
    role_report = role_resolution.build_role_report(
        targets, contract=contract, source_kind=path.name)
    online = bool(role_report["online"])
    reason = str(role_report["privacy_reason"]) if role_report["privacy_blocked"] else ""
    privacy_on = bool(privacy_mode.is_enabled())
    decision = cli_reuse.evaluate_run(
        core=core, data=data, data_dir=resolved, project_id=proj,
        target_lang=target, contract=contract, preset=preset, style_id=style_id,
        role_report=role_report, reuse_existing=bool(reuse_existing),
        new_task=bool(new_task), is_complete=lambda jid: _complete(jid, resolved),
        explicit_ocr=ocr_extra)
    job_id = str(decision["target_job_id"])
    resolution = dict(decision["resolution"])
    conflict = list(resolution.get("conflict_fields") or [])
    summary = decision["target_summary"]
    if summary is not None and _busy(job_id, resolved):
        raise _fail("job_busy", f"任务 {job_id} 正在运行（由 GUI 或另一个进程占用）。",
                    hint="等待当前运行结束，或用 folith status 查看进度。",
                    next_command=status_command(job_id, resolved))
    if resolution.get("action") == "new":
        _ensure_scan_choice(
            path, data, source_language=effective_source, ocr_mode=ocr_mode,
            next_command=_scan_choice_next_command(
                path, resolved, target_lang=target_lang, preset=preset,
                source_lang=source_lang, style=style, project_id=project_id,
                connection=connection, reviewer_connection=reviewer_connection,
                auxiliary_connection=auxiliary_connection,
                vision_connection=vision_connection, pages=pages,
                reuse_existing=reuse_existing, new_task=new_task,
                max_calls=max_calls, max_tokens=max_tokens, ocr_engine=ocr_engine))
    if dry_run:
        figures = _plan_figures(path, data, contract)
        plan_obj = _plan(path, contract, conn, preset, str(proj or "") or None,
                         online, bool(reason), privacy_on, conflict,
                         figures=figures,
                         egress=role_report,
                         source_lang=effective_source, style=style_id,
                         page_range=page_range, page_scope=page_scope,
                         resolution=resolution)
        if tab_opened is not None:
            locked_sum = _tabular_locked_summary(tab_opened)
            plan_obj["tabular_mapping"] = dict(tab_opened.get("mapping") or {})
            plan_obj["tabular_locked_summary"] = locked_sum
        dry_res = _dry_result(job_id, plan_obj, resolution.get("action") in {"reuse", "continue"})
        if tab_opened is not None:
            dry_res["tabular_mapping"] = dict(tab_opened.get("mapping") or {})
            dry_res["tabular_locked_summary"] = _tabular_locked_summary(tab_opened)
        return dry_res
    if reason:
        raise _fail("privacy_blocked", reason,
                    hint="关闭隐私模式，或改用本机连接（127.0.0.1 / ::1 / localhost）后重试；先用 doctor 查看状态。",
                    exit_code=3,
                    next_command=doctor_command(resolved))
    if resolution.get("action") == "conflict":
        raise _conflict_error(resolution, resolved)
    reused = summary is not None
    file_bytes = None
    if not reused:
        imported = import_document(imported_filename(path.name), data, sources, project_id=proj,
                                   source_path=str(path), job_id=job_id)
        job_id, reused = imported.job_id, not imported.created
        file_bytes = data if imported.created else None
        if job_id != resolution.get("target_job_id"):
            resolution["target_job_id"] = job_id
        if _busy(job_id, resolved):
            raise _fail("job_busy", f"任务 {job_id} 正在运行（由 GUI 或另一个进程占用）。",
                        hint="等待当前运行结束。", next_command=status_command(job_id, resolved))
    if reused:
        restore_missing_source(job_id, data)
    if page_scope:
        _record_page_range(core, job_id, page_scope)
    if tab_opened is not None:
        _record_tabular_mapping(core, job_id, tab_opened)
    _apply_usage_caps(job_id, max_calls, max_tokens, resolved)
    if reused and summary is not None and _complete(job_id, resolved):
        if on_started is not None:
            on_started(job_id, True)
        res_done = _job_result(job_id, job_status_view(job_id, resolved), reused=True,
                               resolution=resolution)
        if tab_opened is not None:
            res_done["tabular_mapping"] = dict(tab_opened.get("mapping") or {})
            res_done["tabular_locked_summary"] = _tabular_locked_summary(tab_opened)
        return res_done
    _emit_pre_translation_tabular_notices(tab_opened)
    try:
        start_job(job_id, sources, filename=imported_filename(path.name), file_bytes=file_bytes,
                  project_id=proj, target_lang=target)
    except ApplicationError as exc:
        raise _fail("execution_failed", str(exc), hint="查看任务状态或在桌面端打开任务。",
                    next_command=status_command(job_id, resolved)) from exc
    final_res = _wait(job_id, resolved, on_started, reused,
                      on_progress=on_progress, connection=connection,
                      resolution=resolution)
    if tab_opened is not None:
        final_res["tabular_mapping"] = dict(tab_opened.get("mapping") or {})
        final_res["tabular_locked_summary"] = _tabular_locked_summary(tab_opened)
    return final_res


def restore_missing_source(job_id: str, data: bytes) -> bool:
    """Give a half-imported task its source back.

    An interrupted import could leave state.json without source.bin.  Only
    bytes that resolve to this very task are accepted.
    """
    core = _core()
    with core.job_state_mutation_lock(job_id):
        state = core.load_job_state(job_id)
        if (not state or state.get("p1_done") or state.get("source_paras")
                or core.load_source(job_id)):
            return False
        if job_id not in {core.resolve_task_id(
                data, project_id=state.get("project_id"),
                target_lang=state.get("target_lang"), source_lang=source_lang)
                for source_lang in (None, state.get("source_lang"))}:
            return False
        core.save_source(job_id, data)
    return True


def resume_job(job_id: str, data_dir: Path, *, connection: Optional[str] = None,
               reviewer_connection: Optional[str] = None,
               auxiliary_connection: Optional[str] = None,
               vision_connection: Optional[str] = None,
               max_calls: Any = None, max_tokens: Any = None, max_usd: Any = None,
               source_bytes: Optional[bytes] = None,
               on_started: Optional[Callable[[str, bool], None]] = None,
               on_progress: Optional[Callable[[Dict[str, Any]], None]] = None) -> Dict[str, Any]:
    max_calls, max_tokens = parse_usage_caps(max_calls, max_tokens, max_usd)
    job_id = require_job_id(job_id)
    resolved, core = pin_data_dir(data_dir), _core()
    summary, state = get_job(job_id, output_dir=resolved), (core.load_job_state(job_id) if job_id else None)
    if summary is None or not isinstance(state, Mapping):
        raise _fail("job_not_found", f"任务 {job_id} 不存在。", hint="用 folith jobs --json 找回任务 ID。",
                    next_command=jobs_command(resolved), exit_code=2)
    if "xliff" in state:
        raise _fail("invalid_source", "双语文件任务暂不支持启动或续跑整篇翻译。",
                    hint="双语文件请在桌面端按双语工作流处理。",
                    next_command=schema_command("resume", resolved))
    runtime = get_job_runtime(job_id, state)
    live = worker_alive(job_id)
    paused_live = live and runtime.status in {"paused", "pausing"}
    if live and not paused_live:
        raise _fail("job_busy", f"任务 {job_id} 正在运行（由 GUI 或另一个进程占用）。",
                    hint="等待当前运行结束，或用 folith status 查看进度。",
                    next_command=status_command(job_id, resolved))
    if not paused_live and _busy(job_id, resolved):
        raise _fail("job_busy", f"任务 {job_id} 正在运行（由 GUI 或另一个进程占用）。",
                    hint="等待当前运行结束，或用 folith status 查看进度。",
                    next_command=status_command(job_id, resolved))
    from folith import role_resolution  # noqa: PLC0415
    targets = _resolve_role_targets(
        connection=connection, reviewer_connection=reviewer_connection,
        auxiliary_connection=auxiliary_connection,
        vision_connection=vision_connection, data_dir=resolved)
    conn = _connection_view(targets)
    explicit = role_resolution.contract_explicit_values(targets)
    sources = SettingsSources(
        explicit=explicit, provider_profile=dict(conn["values"]),
        job_state=dict(state))
    contract = _contract(sources)
    if contract.connection_problem():
        raise _fail("connection_missing", f"连接不可用：{contract.connection_problem()}",
                    hint="在桌面端补全连接后重试。",
                    next_command=connections_command(resolved))
    role_report = role_resolution.build_role_report(
        targets, contract=contract, state=state,
        source_kind=str(state.get("filename") or ""))
    reason = (str(role_report["privacy_reason"])
              if role_report["privacy_blocked"] else "")
    if not state.get("p2_done") and reason:
        raise _fail("privacy_blocked", reason,
                    hint="关闭隐私模式，或改用本机连接后再恢复；先用 doctor 查看隐私与连接状态。",
                    exit_code=3,
                    next_command=doctor_command(resolved))
    _apply_usage_caps(job_id, max_calls, max_tokens, resolved)
    if source_bytes:
        restore_missing_source(job_id, source_bytes)
    if paused_live:
        try:
            continued = continue_job_command(job_id, sources)
        except ApplicationError as exc:
            raise _fail("execution_failed", str(exc), hint="查看任务状态或在桌面端打开任务。",
                        next_command=status_command(job_id, resolved)) from exc
        if not continued:
            raise _fail("job_busy", f"任务 {job_id} 的暂停 worker 未能继续。",
                        hint="用 folith status 查看任务后重试。",
                        next_command=status_command(job_id, resolved))
        return _wait(job_id, resolved, on_started, reused=True,
                     on_progress=on_progress, connection=connection)
    if _complete(job_id, resolved):
        if on_started is not None:
            on_started(job_id, True)
        return _job_result(job_id, job_status_view(job_id, resolved), reused=True)
    try:
        resume_job_command(job_id, sources)
    except ApplicationError as exc:
        half = not (state.get("p1_done") or state.get("source_paras")
                    or core.load_source(job_id))
        hint = ("用 folith run 原文件 重新运行即可恢复。" if half
                else "查看任务状态或在桌面端打开任务。")
        raise _fail("execution_failed", str(exc), hint=hint,
                    next_command=status_command(job_id, resolved)) from exc
    return _wait(job_id, resolved, on_started, reused=True,
                 on_progress=on_progress, connection=connection)


def _filename(source_name: str, asset_name: str) -> str:
    asset = Path(str(asset_name or "").replace("\\", "/")).name
    stem = _UNSAFE.sub("_", Path(str(source_name or "").replace("\\", "/")).stem).strip(" ._")
    return f"{stem}_{asset}" if stem and asset else asset


def _mapped_export_plan(plan: Mapping[str, Any], destination: Path,
                        source_name: str) -> Dict[str, Any]:
    """Attach final filenames/target paths to a pure working-export plan."""
    entries = []
    for entry in plan.get("files") or []:
        if not isinstance(entry, Mapping):
            continue
        raw = str(entry.get("name") or "")
        final = _filename(source_name, raw)
        entries.append({
            "raw_name": raw,
            "name": final,
            "path": str((destination / final).resolve()),
            "status": str(entry.get("status") or "definite"),
            "reason": str(entry.get("reason") or ""),
        })
    potential = [item for item in entries if item["status"] != "impossible"]
    definite = [item["name"] for item in entries if item["status"] == "definite"]
    conditional = [item["name"] for item in entries if item["status"] == "conditional"]
    impossible = [item["name"] for item in entries if item["status"] == "impossible"]
    return {
        "entries": entries,
        "potential": potential,
        "definite_files": sorted(definite),
        "conditional_files": sorted(conditional),
        "impossible_files": sorted(impossible),
        "conditional_reasons": {item["name"]: item["reason"] for item in entries
                                if item["status"] == "conditional"},
        "impossible_reasons": {item["name"]: item["reason"] for item in entries
                               if item["status"] == "impossible"},
    }


def _export_plan_details(plan: Mapping[str, Any], mapped: Mapping[str, Any],
                         *, dry_run: bool, conflicts: list[str],
                         extra: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    details = {
        "dry_run": bool(dry_run),
        "exportable": bool(plan.get("exportable")),
        "validation_status": str(plan.get("validation_status") or ""),
        "blockers": list(plan.get("blockers") or []),
        "reason_codes": list(plan.get("reason_codes") or []),
        "conflicts": list(conflicts),
        "definite_files": list(mapped["definite_files"]),
        "conditional_files": list(mapped["conditional_files"]),
        "impossible_files": list(mapped["impossible_files"]),
        "conditional_reasons": dict(mapped["conditional_reasons"]),
        "impossible_reasons": dict(mapped["impossible_reasons"]),
        "file_plan": [dict(item) for item in mapped["entries"]],
        "files": [{**item, "size": None, "sha256": ""}
                  for item in mapped["potential"]],
    }
    if plan.get("untranslated"):
        details["untranslated"] = dict(plan["untranslated"])
    if extra:
        details.update(dict(extra))
    return details


def _export_locked(core, job_id: str, destination: Path, *, working: bool,
                   snapshot: Optional[int], dry_run: bool,
                   formats: Optional[Sequence[str]] = None) -> Dict[str, Any]:
    state = core.load_job_state(job_id)
    if not isinstance(state, Mapping):
        raise _fail("export_not_ready", f"任务 {job_id} 的状态不可读，不能导出。")
    source_name = str(state.get("filename") or "")
    plan = None
    mapped = None
    if working:
        source, frozen, version = "working", False, None
        selection = (format_selection(state, job_id, formats)
                     if formats is not None else None)
        plan_state = dict(state)
        if selection is not None:
            plan_state["delivery_config"] = selection["delivery_config"]
            plan_state["report_enabled"] = bool(
                selection["delivery_config"].get("enable_report"))
            plan_state["enable_annotate"] = bool(
                selection["delivery_config"].get("enable_annotate"))
        plan = working_export_plan(job_id, plan_state)
        if selection is not None:
            allowed = set(selection["expected_names"])
            plan = {
                **plan,
                "files": [item for item in plan.get("files") or []
                          if isinstance(item, Mapping)
                          and str(item.get("name") or "") in allowed],
            }
        mapped = _mapped_export_plan(plan, destination, source_name)
        conflicts = sorted(item["name"] for item in mapped["potential"]
                           if (destination / item["name"]).exists())
        if not plan.get("exportable"):
            if not state.get("p2_done"):
                message = "这个任务还没有可导出的译文。"
                hint = "先完成翻译再导出工作稿。"
            else:
                messages = [(f"第 {item['segment']} 段" if item.get("segment") else "")
                            + str(item.get("message") or "")
                            for item in plan.get("blockers") or []
                            if isinstance(item, Mapping)
                            and str(item.get("message") or "").strip()]
                message = ("导出条件未满足：译文未通过交付检查"
                           + ("：" + "；".join(messages) if messages else "。"))
                hint = "处理阻塞项或检查任务配置后重试。"
            raise _fail(
                "export_not_ready", message, hint=hint,
                details=_export_plan_details(plan, mapped, dry_run=dry_run,
                                             conflicts=conflicts))
        if dry_run:
            files = [{**item, "size": None, "sha256": ""}
                     for item in mapped["entries"]]
            result = {
                "job_id": job_id, "source": source, "frozen": frozen,
                "snapshot_version": version, "output_dir": str(destination),
                "files": files, "conflicts": conflicts, "dry_run": True,
                "formats": list(formats) if formats is not None else None,
                "exportable": True,
                "validation_status": str(plan.get("validation_status") or ""),
                "blockers": [], "reason_codes": [],
                "definite_files": list(mapped["definite_files"]),
                "conditional_files": list(mapped["conditional_files"]),
                "impossible_files": list(mapped["impossible_files"]),
                "conditional_reasons": dict(mapped["conditional_reasons"]),
                "impossible_reasons": dict(mapped["impossible_reasons"]),
                "file_plan": [dict(item) for item in mapped["entries"]],
            }
            if plan.get("untranslated"):
                result["untranslated"] = dict(plan["untranslated"])
            scope = page_scope_for_state(state)
            if scope:
                add_scope_fields(result, scope)
            return result
        try:
            bundle = build_working_delivery_bundle(
                job_id, state,
                target_lang=str(state.get("target_lang") or ""),
                provider=str(state.get("provider") or ""),
                model=str(state.get("model") or ""),
                delivery_config=(selection["delivery_config"]
                                 if selection is not None else None))
        except RuntimeError as exc:
            details = _export_plan_details(
                plan, mapped, dry_run=False, conflicts=conflicts,
                extra={"build_error": f"{type(exc).__name__}: {exc}"})
            raise _fail("export_not_ready", f"导出条件未满足：{exc}",
                        hint="处理阻塞项或检查任务配置后重试。",
                        details=details) from exc
        if selection is not None:
            bundle, _missing = finalize_selected_bundle(
                bundle, selection["expected_names"], source_name)
        missing = sorted(_filename(source_name, n) for n, d in bundle.items() if d is None)
        if missing:
            details = _export_plan_details(
                plan, mapped, dry_run=False, conflicts=conflicts,
                extra={"missing_files": missing})
            raise _fail("export_not_ready",
                        "以下文件没有生成，未导出任何内容：" + "、".join(missing),
                        hint="检查任务配置后重试。", details=details)
        entry_by_raw = {item["raw_name"]: item for item in mapped["entries"]}
        planned = sorted((_filename(source_name, n), d) for n, d in bundle.items())
        conflicts = sorted(n for n, _data in planned if (destination / n).exists())
        if conflicts:
            raise _fail(
                "export_not_ready",
                "目标文件夹已有同名文件，未覆盖：" + "、".join(conflicts),
                hint="换一个空文件夹，或先在桌面端确认覆盖。",
                details=_export_plan_details(plan, mapped, dry_run=False,
                                             conflicts=conflicts))
        actual_files = []
        for name, data in planned:
            # The final name is prefixed; match the raw plan entry by suffix.
            entry = next((value for key, value in entry_by_raw.items()
                          if _filename(source_name, key) == name), None)
            status = str((entry or {}).get("status") or "definite")
            reason = str((entry or {}).get("reason") or "")
            actual_files.append({
                "name": name, "path": str((destination / name).resolve()),
                "size": len(data or b""), "sha256": hashlib.sha256(data or b"").hexdigest(),
                "status": status, "reason": reason,
            })
        skipped_assets: Dict[str, str] = {}
        try:
            manifest_data = bundle.get("delivery_manifest.json")
            if manifest_data:
                manifest = json.loads(bytes(manifest_data).decode("utf-8"))
                if isinstance(manifest, Mapping):
                    skipped_assets = {
                        str(key): str(value)
                        for key, value in (manifest.get("skipped_assets") or {}).items()
                    }
        except (UnicodeDecodeError, ValueError, TypeError):
            skipped_assets = {}
        skipped_files = [
            {"name": _filename(source_name, key), "reason": value,
             "status": "conditional"}
            for key, value in sorted(skipped_assets.items())
        ]
        result = {
            "job_id": job_id, "source": source, "frozen": frozen,
            "snapshot_version": version, "output_dir": str(destination),
            "files": actual_files, "conflicts": [], "dry_run": False,
            "formats": list(formats) if formats is not None else None,
            "exportable": True,
            "validation_status": str(plan.get("validation_status") or ""),
            "blockers": [], "reason_codes": [],
            "definite_files": list(mapped["definite_files"]),
            "conditional_files": list(mapped["conditional_files"]),
            "impossible_files": list(mapped["impossible_files"]),
            "conditional_reasons": dict(mapped["conditional_reasons"]),
            "impossible_reasons": dict(mapped["impossible_reasons"]),
            "file_plan": [dict(item) for item in mapped["entries"]],
            "skipped_files": skipped_files,
            "skipped_assets": skipped_assets,
        }
        if plan.get("untranslated"):
            result["untranslated"] = dict(plan["untranslated"])
        destination.mkdir(parents=True, exist_ok=True)
        planned_map = dict(planned)
        written_names: List[str] = []
        for item in actual_files:
            name = item["name"]
            try:
                _atomic_export.write_bytes_atomically(
                    destination / name,
                    planned_map[name] or b"",
                    overwrite=False,
                )
            except FileExistsError as exc:
                raise _fail(
                    "export_not_ready",
                    f"目标文件夹已有同名文件，未覆盖：{name}",
                    hint="换一个空文件夹，或先在桌面端确认覆盖。",
                    details=_export_plan_details(
                        plan, mapped, dry_run=False, conflicts=[name],
                        extra={"written_files": list(written_names)},
                    ),
                ) from exc
            except OSError as exc:
                raise _fail(
                    "execution_failed",
                    _atomic_export.format_write_error(
                        name, exc, written_names=written_names),
                    details={"failed_file": name, "written_files": list(written_names)},
                ) from exc
            written_names.append(name)
        scope = page_scope_for_state(state)
        if scope:
            add_scope_fields(result, scope)
        return result
    else:
        try:
            wanted = int(snapshot)  # type: ignore[arg-type]
        except (TypeError, ValueError) as exc:
            raise _fail("invalid_arguments", f"快照版本必须是整数：{snapshot!r}。") from exc
        source, frozen, version = "snapshot", True, wanted
        manifest = next((m for m in core.list_delivery_snapshots(job_id)
                         if int(m.get("snapshot_version") or 0) == wanted), None)
        if manifest is None:
            raise _fail("export_not_ready", f"找不到 v{wanted} 的冻结交付快照。",
                        hint="先在桌面端生成交付，再导出。")
        selection = (snapshot_format_selection(
            state, job_id, wanted, formats, manifest.get("assets") or [])
            if formats is not None else None)
        allowed = (set(selection["allowed_names"])
                   if selection is not None else None)
        assets = core.delivery_snapshot_assets(job_id, wanted)
        missing, corrupt, built = [], [], {}
        for item in manifest.get("assets") or []:
            name = str(item.get("name") or "")
            if not name:
                continue
            data = assets.get(name)
            if data is None:
                missing.append(name)
            elif str(item.get("sha256") or "") != hashlib.sha256(data).hexdigest():
                corrupt.append(name)
            elif allowed is None or name in allowed:
                built[_filename(source_name, name)] = data
        if missing or corrupt:
            raise _fail("export_not_ready", f"交付快照{'缺少文件' if missing else '校验失败'}：" + "、".join(missing or corrupt),
                        hint="重新生成交付后再导出。")
        planned = sorted(built.items())
    conflicts = sorted(n for n, _ in planned if (destination / n).exists())
    if conflicts and not dry_run:
        raise _fail("export_not_ready", "目标文件夹已有同名文件，未覆盖：" + "、".join(conflicts),
                    hint="换一个空文件夹，或先在桌面端确认覆盖。")
    files = []
    written_names: List[str] = []
    if not dry_run:
        destination.mkdir(parents=True, exist_ok=True)
    for name, data in planned:
        data = data if isinstance(data, bytes) else b""
        target = (destination / name).resolve()
        if not dry_run:
            try:
                _atomic_export.write_bytes_atomically(target, data, overwrite=False)
            except FileExistsError as exc:
                raise _fail(
                    "export_not_ready",
                    f"目标文件夹已有同名文件，未覆盖：{name}",
                    hint="换一个空文件夹，或先在桌面端确认覆盖。",
                    details={"conflicts": [name], "written_files": list(written_names)},
                ) from exc
            except OSError as exc:
                raise _fail(
                    "execution_failed",
                    _atomic_export.format_write_error(
                        name, exc, written_names=written_names),
                    details={"failed_file": name, "written_files": list(written_names)},
                ) from exc
            written_names.append(name)
        files.append({"name": name, "path": str(target),
                      "size": None if dry_run else len(data),
                      "sha256": hashlib.sha256(data).hexdigest() if not dry_run else ""})
    result = {"job_id": job_id, "source": source, "frozen": frozen,
              "snapshot_version": version, "output_dir": str(destination),
              "files": files, "conflicts": conflicts, "dry_run": bool(dry_run),
              "formats": list(formats) if formats is not None else None}
    scope = page_scope_for_state(state)
    if scope:
        add_scope_fields(result, scope)
    return result

def export_job(job_id: str, data_dir: Path, *, working: bool = False,
               snapshot: Optional[int] = None, output_dir: str,
               dry_run: bool = False,
               formats: Optional[Sequence[str]] = None) -> Dict[str, Any]:
    """Export through the typed operation layer (#484)."""
    from folith.application import operations as _operations  # noqa: PLC0415

    return _operations.export_delivery(
        job_id, data_dir, working=working, snapshot=snapshot,
        output_dir=output_dir, dry_run=dry_run, formats=formats,
        confirmed=True, source=_operations.SOURCE_CLI)


def _export_job_impl(job_id: str, data_dir: Path, *, working: bool = False,
                     snapshot: Optional[int] = None, output_dir: str,
                     dry_run: bool = False,
                     formats: Optional[Sequence[str]] = None) -> Dict[str, Any]:
    job_id = require_job_id(job_id)
    resolved, core = pin_data_dir(data_dir), _core()
    from folith.store_lock import StoreLockTimeout  # noqa: PLC0415
    schema_recovery = schema_command("export", resolved)
    if bool(working) == (snapshot is not None):
        raise _fail("invalid_arguments", "必须且只能指定 --working 或 --snapshot N。",
                    hint="例如 folith export JOB --working --output 目录 --json。",
                    next_command=schema_recovery)
    if not str(output_dir or "").strip():
        raise _fail("invalid_arguments", "缺少输出目录（--output）。",
                    hint="例如 --output ./delivery。", next_command=schema_recovery)
    parsed_formats = parse_formats(formats)
    destination = Path(str(output_dir)).expanduser().resolve()
    if get_job(job_id, output_dir=resolved) is None:
        raise _fail("job_not_found", f"任务 {job_id} 不存在。", hint="用 folith jobs --json 找回任务 ID。",
                    next_command=jobs_command(resolved), exit_code=2)
    status_recovery = status_command(job_id, resolved)
    if destination.exists() and not destination.is_dir():
        raise _fail("export_not_ready", f"输出位置不是文件夹：{destination}。",
                    hint="请指定一个目录作为 --output。",
                    next_command=status_recovery)
    try:
        with core.job_state_mutation_lock(job_id, timeout=0):
            try:
                return _export_locked(core, job_id, destination, working=working,
                                      snapshot=snapshot, dry_run=dry_run,
                                      formats=parsed_formats)
            except CliCommandError as exc:
                if not exc.next_command:
                    exc.next_command = (schema_recovery
                                        if exc.code == "invalid_arguments"
                                        else status_recovery)
                raise
    except StoreLockTimeout as exc:
        raise _fail(
            "lock_timeout", "任务状态被另一个进程占用，未读取半写入状态。",
            hint="稍后重试同一导出命令；不会重新翻译任务。",
            next_command=export_command(
                job_id, resolved, working=working, snapshot=snapshot,
                output_dir=destination, dry_run=dry_run)) from exc
def bench_job(suite: str = "smoke", repeat_runs: int = 1) -> Dict[str, Any]:
    """Run one isolated offline Bench suite and return its report + actual dirs.

    ``repeat_runs >= 2`` uses the small-sample runner's warmed repeat mode and
    adds measured local elapsed times plus the run-to-run noise range.
    """
    import tempfile
    from benchmark.small_sample import run as small_sample

    name = str(suite or "").strip()
    try:
        canonical = small_sample.resolve_suite(name)
    except small_sample.SampleError:
        raise _fail(
            "unknown_suite",
            f"未知的 Bench suite：{name!r}（可用：smoke、entity_consistency）。",
            hint="用法：folith bench --suite smoke --json",
            next_command="folith bench --suite smoke --json") from None
    if isinstance(repeat_runs, bool) or not isinstance(repeat_runs, int) \
            or repeat_runs < 1:
        raise _fail(
            "invalid_arguments",
            "--repeat-runs 必须是 >= 1 的整数（>=2 时预热后测量耗时与 noise_range）。",
            hint="用法：folith bench --suite smoke --json --repeat-runs 2",
            next_command="folith bench --suite smoke --json --repeat-runs 2")
    try:
        sample = small_sample.load_sample(suite=canonical)
        if repeat_runs < 2:
            report = small_sample.build_report(sample, suite=canonical)
        else:
            report = small_sample.build_repeat_report(
                sample, runs=repeat_runs, suite=canonical)
    except (small_sample.SampleError, OSError, ValueError) as exc:
        raise _fail("invalid_arguments", f"Bench 小样不可用：{exc}",
                    hint="检查 benchmark/small_sample/ 下的固定样本。",
                    next_command="folith bench --suite smoke --json") from exc
    try:
        work_dir = Path(tempfile.mkdtemp(
            prefix=f"folith-bench-{canonical}-")).resolve()
        (work_dir / "sample.json").write_text(
            small_sample.sample_path(canonical).read_text(encoding="utf-8"),
            encoding="utf-8", newline="\n")
        (work_dir / "report.json").write_text(
            small_sample.render_report(report), encoding="utf-8", newline="\n")
    except OSError as exc:
        raise _fail("internal_error", f"无法准备 Bench 工作目录：{type(exc).__name__}",
                    hint="检查临时目录权限与磁盘空间。",
                    next_command="folith bench --suite smoke --json", exit_code=1) from exc
    return {**report, "suite": canonical, "data_dir": str(work_dir),
            "work_dir": str(work_dir)}
