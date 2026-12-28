"""Folith 核心逻辑层（与 Streamlit UI 解耦，便于测试）。

职责：大模型路由、文档清洗、术语抽取、双语翻译、报告生成、任务进度持久化。
"""
import contextvars
import copy
import hashlib
import io
import json
import csv
import inspect
from collections.abc import MutableMapping
from functools import wraps
from contextlib import contextmanager
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from concurrent.futures import TimeoutError as FutureTimeoutError
import base64
import os
import queue
import re
import shutil
import struct
import subprocess
import sys
import threading
import tempfile
import unicodedata
import time
import traceback
import uuid
import zipfile
import zlib
from datetime import datetime, timedelta, timezone
from html import escape as html_escape
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Set, Tuple
from urllib.parse import urlparse

import importlib as _importlib
import httpx
from defusedxml import ElementTree as ET

# #659: heavy SDKs/parsers load on first real use, not at import time.
# ``__getattr__`` caches each resolved value into ``globals()`` on first read,
# so legacy monkeypatch seams (``core.OpenAI = Fake``,
# ``monkeypatch.setattr(core.genai, 'Client', ...)``, ``core.fitz.open``)
# keep working exactly as before: once a name is read, it is a real module
# attribute that tests can replace/assign.  ``__dir__`` keeps the names
# visible before first use so ``dir(core)`` never loses a public name.
_LAZY_IMPORTS = {
    "fitz": ("fitz", None),             # PyMuPDF; PDF parsing/export
    "pd": ("pandas", None),             # termbase Excel import
    "Document": ("docx", "Document"),   # DOCX import/export
    "genai": ("google.genai", None),    # Gemini SDK
    "OpenAI": ("openai", "OpenAI"),     # OpenAI-compatible SDK
    "DefaultHttpxClient": ("openai", "DefaultHttpxClient"),
}


_UNLOADED = object()


def __getattr__(name):
    spec = _LAZY_IMPORTS.get(name)
    if spec is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr = spec
    module = _importlib.import_module(module_name)
    value = module if attr is None else getattr(module, attr)
    globals()[name] = value
    return value


def __dir__():
    return sorted(set(globals()) | set(_LAZY_IMPORTS))


def _lazy(name):
    """Resolve a lazy name, honouring monkeypatch assignments on ``core``."""
    value = globals().get(name, _UNLOADED)
    return value if value is not _UNLOADED else globals()["__getattr__"](name)


from folith import models as _models
from folith.credential_files import PROVIDER_CONFIG_FILE
from folith import state_migration as _state_migration
from folith import book_bible_approval_state as _book_bible_approval_state
from folith import book_bible_proposal_producer as _book_bible_proposal_producer
from folith.book_bible_proposal_producer import book_prompt_context as _book_prompt_context
from folith import operation_log as _operation_log
from folith import context as _context
from folith import delivery as _delivery
from folith import knowledge as _knowledge
from folith import repair as _repair
from folith import repair_stage as _repair_stage
from folith import privacy_mode as _privacy_mode
from folith import translation_evidence as _translation_evidence
from folith import checkpoint as _checkpoint
from folith import snapshots as _snapshots
from folith import entity_registry as _entity_registry
from folith import dynamic_context as _dynamic_context
from folith import request_control as _request_control
from folith import model_roles as _model_roles
from folith import pdf_ingestion as _pdf_ingestion
from folith import source_cleanup as _source_cleanup
from folith import segmentation as _segmentation, line_break_review as _line_break
from folith import source_quality as _source_quality
from folith import document_ir as _document_ir
from folith import translation_protocol as _translation_protocol
from folith import persistence_profiler as _persistence_profiler
from folith import critical_path as _critical_path
from folith.storage import job_repository as _job_repo
from folith.storage import state_hint as _state_hint
from folith.storage.save_gc import suspend_cycles as _suspend_save_cycles
from folith.storage import state_journal as _state_journal
from folith.storage import atomic_file as _atomic_file
from folith.storage import json_codec as _storage_json
from folith.engine import tm_persistence as _tm_persistence
from folith import translation_target as _translation_target
from folith import finalization as _finalization
from folith import rendered_qa as _rendered_qa
from folith import project as _project
from folith import project_style as _project_style
from folith import translation_memory as _tm_scope
from folith import tm_promotion as _tm_promotion
from folith import concordance as _concordance
from folith import retrospective as _retrospective
from folith import book_consistency as _book_consistency
from folith import finding_groups as _finding_groups
from folith import review_export as _review_export
from folith import translation_cache as _translation_cache
from folith import knowledge_cache as _knowledge_cache_module
from folith import usage as _usage
from folith import usage_caps as _usage_caps
from folith import llm_transport as _llm_transport
from folith import request_control as _request_control
from folith import workflow_errors as _workflow_errors
from folith import numerals as _numerals, partial_leak as _partial_leak
from folith import delivery_notes as _delivery_notes
from folith import job_lock as _job_lock
from folith import store_lock as _store_lock
from folith import review_scheduler as _review_scheduler
from folith import review_gate as _review_gate
from folith import ocr_backends as _ocr_backends
from folith import ocr_language as _ocr_language
from folith import ocr_models as _ocr_models
from folith import ocr_online as _ocr_online
from folith import text_layer_quality as _text_layer_quality
from folith.desktop.process import hidden_console_kwargs as _hidden_console_kwargs
from folith.subprocess_bounds import run_bounded as _run_bounded
from folith.ocr_cache import (
    OCRPageCache as _OCRPageCache,
    OCRPageIdentity as _OCRPageIdentity,
    OCR_PREPROCESSING_VERSION as _OCR_PREPROCESSING_VERSION,
    read_legacy_checkpoint_pages as _read_legacy_ocr_pages,
)
from folith.performance import PipelineProfiler
from folith.textual import has_textual_content, normalize_language, text_direction
from folith.textual import is_english_language
from folith.trace import trace, TraceLevel, RunContext

# ================= 常量 =================
# 任务进度与过程文件的本地存储目录（已加入 .gitignore）
OUTPUT_DIR = Path(os.environ.get("FOLITH_OUTPUT_DIR") or os.environ.get("FOLIOTHREAD_OUTPUT_DIR", "outputs"))

DELIVERY_CONFIG_DEFAULTS = {
    "enable_annotate": False,
    "enable_report": False,
    "deliver_plain_docx": True,
    "deliver_bilingual_docx": True,
    "deliver_pdf": False,
    "deliver_original_pdf": False,
    "deliver_original_docx": False,
    "deliver_epub": False,
    "deliver_bilingual_epub": False,
    "deliver_terms_xlsx": True,
    "deliver_tbx": False,
    "deliver_tmx": False,
    "deliver_jsonl": False,
    "deliver_evidence": True,
    "deliver_cases": False,
    "deliver_academic_workspace": False,
    "deliver_review_report": False,
}


def default_delivery_config():
    return dict(DELIVERY_CONFIG_DEFAULTS)


def normalize_delivery_config(config, *, enable_report=None, enable_annotate=None):
    normalized = default_delivery_config()
    if isinstance(config, dict):
        normalized.update({key: bool(config[key]) for key in normalized if key in config})
    if enable_report is not None:
        normalized["enable_report"] = bool(enable_report)
    if enable_annotate is not None:
        normalized["enable_annotate"] = bool(enable_annotate)
    return normalized

# 提供商注册表：kind=openai_compat 走 OpenAI SDK 兼容接口（官方与中转站通用）。
# base_url 为 None 表示使用官方 SDK 默认路由；custom_base_url 表示地址由用户在
# UI 中填写（通用中转站）。OpenCode Go 只列出官方标记为
# /chat/completions 的模型；/messages 与 /responses 模型不走此路由。
PROVIDERS = {
    "OpenCode Go": {
        "kind": "openai_compat",
        "base_url": "https://opencode.ai/zen/go/v1",
        "proxy_bypass": True,
        "default_model": "glm-5.2",
        "models": [
            "glm-5.2", "glm-5.1",
            "deepseek-v4.1-flash", "deepseek-v4-pro", "deepseek-v4-flash",
            "kimi-k3", "kimi-k2.7-code", "kimi-k2.6",
            "mimo-v2.5-pro", "mimo-v2.5", "hy3", "grok-4.5",
        ],
    },
    "DeepSeek": {
        "kind": "openai_compat",
        "base_url": "https://api.deepseek.com",
        "default_model": "deepseek-flash",
        "models": ["deepseek-flash", "deepseek-v4-flash", "deepseek-v4-pro"],
    },
    "OpenAI": {
        "kind": "openai",
        # Keep the stable general models and expose current reasoning families
        # so the conditional reasoning-effort control has a real target.
        "models": [
            "gpt-4o-mini", "gpt-4o", "gpt-4.1-mini", "gpt-4.1",
            "gpt-5.2", "gpt-5.1", "gpt-5", "gpt-5-mini", "o3", "o4-mini",
        ],
        "capabilities": {
            "supports_json_schema": True,
            "supports_json_object": True,
            "supports_response_format": True,
        },
    },
    "Gemini": {
        "kind": "gemini",
        "default_model": "gemini-3.6-flash",
        "models": ["gemini-3.6-flash", "gemini-3.5-flash",
                   "gemini-3.5-flash-lite", "gemini-2.5-flash", "gemini-2.5-pro"],
        "capabilities": {"supports_json_object": True, "supports_response_format": True},
    },
    "OpenRouter": {
        "kind": "openai_compat",
        "base_url": "https://openrouter.ai/api/v1",
        "models": [],
        "model_hint": "如 anthropic/claude-sonnet-4、openai/gpt-5、google/gemini-3-flash",
    },
    "SiliconFlow": {
        "kind": "openai_compat",
        "base_url": "https://api.siliconflow.cn/v1",
        "models": [],
        "model_hint": "如 Qwen/Qwen3-235B-A22B、deepseek-ai/DeepSeek-V3.2",
    },
    "Moonshot (Kimi)": {
        "kind": "openai_compat",
        "base_url": "https://api.moonshot.cn/v1",
        "models": [],
        "model_hint": "如 kimi-k2.5、moonshot-v1-8k",
    },
    "Zhipu (GLM)": {
        "kind": "openai_compat",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "models": [],
        "model_hint": "如 glm-4.5、glm-5",
    },
    "Qwen (DashScope)": {
        "kind": "openai_compat",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "models": [],
        "model_hint": "如 qwen-max、qwen3-235b-a22b",
    },
    "自定义中转站": {
        "kind": "openai_compat",
        "base_url": None,
        "custom_base_url": True,
        "models": [],
        "model_hint": "填写中转站提供的模型名（OpenAI /chat/completions 兼容）",
    },
    "Local Gateway": {
        # 本机/局域网的 OpenAI 兼容网关：地址必填、不校验密钥、不声明推理档位。
        "kind": "openai_compat",
        "base_url": None,
        "custom_base_url": True,
        "models": [],
        "model_hint": "OpenAI-compatible model ID",
    },
}

# 兼容旧引用：仅保留 模型名 -> 列表 的视图
MODELS = {name: cfg["models"] for name, cfg in PROVIDERS.items()}

# 会话线程级中转地址：自定义中转站的 base_url 由 UI 写入，call_llm 自动优先使用。
# 每个 Streamlit 会话线程独立，多设备同时使用不会互相串扰。
_LLM_CTX = threading.local()

# 角色在没有更具体用途标注时的兜底文案（#167）：运行时事件里的
# 「已发送模型请求」至少要说清这次调用服务于哪个环节。
_ROLE_PURPOSE_LABELS = {
    "translation": "翻译",
    "review": "审校",
    "annotation": "标注",
    "auxiliary": "辅助分析",
}


@contextmanager
def llm_call_purpose(label, operation_id=None):
    """为当前线程随后发起的模型调用标注用途（#167 / Phase 3）。

    标注只影响运行时遥测的展示文案与机器标识（事件消息、阶段标签、``metadata.purpose``、
    ``operation_id``），不进入任何模型请求、缓存键或用量账本。线程本地生效：并发批次
    工作线程各自设置各自的用途，互不可见。离开作用域恢复外层值，不向下游泄漏。
    """
    previous = getattr(_LLM_CTX, "purpose", None)
    prev_op = getattr(_LLM_CTX, "operation_id", None)
    _LLM_CTX.purpose = str(label or "").strip() or None
    _LLM_CTX.operation_id = str(operation_id or "").strip() or None
    try:
        yield
    finally:
        _LLM_CTX.purpose = previous
        _LLM_CTX.operation_id = prev_op


def _infer_operation_id(purpose, role):
    purpose = str(purpose or "").strip()
    role = str(role or "").strip().lower()
    if "标注" in purpose:
        return "annotation"
    # More specific operations first: "翻译修复" must not be read as translation.
    if "修复" in purpose:
        return "repair"
    if "审校" in purpose:
        return "review"
    if "翻译" in purpose:
        return "translation"
    if "术语" in purpose:
        return "terminology"
    if "画像" in purpose or "理解" in purpose:
        return "understanding"
    if "知识" in purpose:
        return "knowledge"
    if role in {"annotation", "translation", "review", "auxiliary"}:
        return role
    return role or "unknown"


def _current_llm_operation_id():
    """这次模型调用的机器操作标识；无显式标注时从用途和角色推导。"""
    op = getattr(_LLM_CTX, "operation_id", None)
    if op:
        return op
    return _infer_operation_id(_current_llm_purpose(), _usage.CURRENT_ROLE.get())


def _current_llm_purpose():
    """这次模型调用的用途文案；无显式标注时退回角色兜底标签。"""
    return (getattr(_LLM_CTX, "purpose", None)
            or _ROLE_PURPOSE_LABELS.get(_usage.CURRENT_ROLE.get()))

# Runtime status is deliberately file-backed: the UI can poll it while the
# worker is inside a blocking provider request, and a browser refresh does not
# erase the last known activity.
#
# The *bindings* below (job id, annotation fail-stop) are carried by a context
# variable, not by a thread-local.  Provider requests run on a ``folith-request``
# helper thread created by ``folith/request_control.py``; that thread inherits
# the caller's context variables through ``contextvars.copy_context()`` and
# nothing else.  With a ``threading.local`` carrier the fail-stop latch read on
# that thread was always ``None``, so the "no dispatch after a peer's storage
# failure" check was a no-op exactly where the SDK retry is sent (P0-2).
_RUNTIME_STATE: contextvars.ContextVar[Optional[Dict[str, Any]]] = contextvars.ContextVar(
    "folith_runtime_state", default=None)


def _runtime_state() -> Dict[str, Any]:
    """Runtime bindings visible in this context; never mutate the result."""
    state = _RUNTIME_STATE.get()
    return state if state is not None else {}


class _RuntimeStateView(MutableMapping):
    """``_RUNTIME_CTX.__dict__`` — live mapping over this context's bindings.

    The carrier used to be a ``threading.local`` whose ``__dict__`` was a real
    dict and cleanup code pops/clears keys through it.  Storage is a context
    variable now, so the view applies the same copy-on-write rule as the
    attribute API instead of handing out the stored dict.
    """

    __slots__ = ()

    def __getitem__(self, name):
        return _runtime_state()[name]

    def __setitem__(self, name, value):
        _RUNTIME_STATE.set({**_runtime_state(), name: value})

    def __delitem__(self, name):
        state = dict(_runtime_state())
        del state[name]
        _RUNTIME_STATE.set(state)

    def __iter__(self):
        return iter(_runtime_state())

    def __len__(self):
        return len(_runtime_state())

    def __repr__(self):
        return repr(dict(_runtime_state()))

    def copy(self):
        return dict(_runtime_state())

    def clear(self):
        _RUNTIME_STATE.set(None)


class _RuntimeContext:
    """Attribute-style runtime bindings carried by a context variable.

    Inside one thread this is indistinguishable from the ``threading.local`` it
    replaces: set/get/delete and ``__dict__`` see the bindings made on that
    thread, and a freshly started thread begins empty.  Across threads it
    differs in the one way that matters: a context copied with
    ``contextvars.copy_context()`` carries the bindings to the helper thread
    that issues provider requests, so the annotation fail-stop latch is read
    there instead of silently disabling the dispatch guard.

    Writes are copy-on-write *within the current context*: a helper thread's
    ``set`` never reaches back into its caller.  State that must be visible on
    another thread has to be bound on that thread's own context, or shared as a
    thread-safe object — which is what ``AnnotationFailStop`` already is.
    """

    __slots__ = ()

    def __getattr__(self, name):
        try:
            return _runtime_state()[name]
        except KeyError:
            raise AttributeError(name) from None

    def __setattr__(self, name, value):
        _RUNTIME_STATE.set({**_runtime_state(), name: value})

    def __delattr__(self, name):
        state = dict(_runtime_state())
        try:
            del state[name]
        except KeyError:
            raise AttributeError(name) from None
        _RUNTIME_STATE.set(state)

    @property
    def __dict__(self):
        return _RuntimeStateView()

    def clear(self):
        """Drop every binding in this context (worker cleanup, test isolation)."""
        _RUNTIME_STATE.set(None)

    def __repr__(self):
        return f"<runtime context {dict(_runtime_state())!r}>"


_RUNTIME_CTX = _RuntimeContext()
_RUNTIME_LOCK = threading.RLock()
_RUNTIME_WORKERS = {}
_RUNTIME_WORKERS_LOCK = threading.RLock()

#: job_id -> {"token", "pid", "registered_at"} for the engine *child process*
#: this GUI process spawned for that job (Architecture Phase 5).  This is the
#: ownership token of an out-of-process worker: it exists so the five GUI
#: action gates can answer "is this task being executed right now?" without
#: guessing from a pid on disk (`os.kill(pid, 0)` cannot tell a live child from
#: a recycled pid), and so the supervisor can release exactly the child it
#: registered — a release with a stale token is ignored.
#:
#: Empty in every in-process run, which is what keeps `FOLITH_ENGINE_PROCESS=0`
#: behaviourally identical to before this registry existed.
_RUNTIME_ENGINE_OWNERS = {}
_RUNTIME_ENGINE_OWNERS_LOCK = threading.RLock()


_REASONING_EFFORT_VALUES = ("none", "minimal", "low", "medium", "high", "xhigh", "max")


def _runtime_job_id():
    return getattr(_RUNTIME_CTX, "job_id", None)


def _runtime_worker_job_id():
    """The job a pipeline worker is running on this thread, if any.

    Direct stage calls (manual review, retranslation) also bind the job so
    their state saves are allowed, but they are not a run: model calls made
    there must not pause, cancel or rewrite the task's runtime status.
    """
    job_id = _runtime_job_id()
    if job_id and _direct_execution_active(job_id):
        return None
    return job_id


# ================= 权威状态的跨进程事务锁 =================
# `state.json` / `project.json` 的原子替换只保证"文件不会被写坏"，不保证
# "读 → 改 → 写"整体是一个事务：两个进程可以各自读到同一版本，然后互相覆盖
# （丢失更新）。这里提供唯一的、按存储对象划分的跨进程事务锁；锁文件命名、
# 语义、锁序与超时行为集中在 `folith/store_lock.py` 里说明。
#
# 锁序只有一种：**state 锁 → project 锁**。worker 不参与该锁（它的独占性由
# `.worker.lock` 提供），因此不会出现反向的 project → state 嵌套。


def _annotation_fail_stop_check():
    failure = getattr(_RUNTIME_CTX, "annotation_fail_stop", None)
    if failure is not None:
        failure.check()


def _runtime_cancel_requested(job_id):
    _annotation_fail_stop_check()
    _workflow_errors.check(job_id)
    return bool((load_runtime_state(job_id) or {}).get("cancel_requested"))


def _runtime_exit_requested(job_id):
    """True when the app is quitting and asked this task to stop.

    Distinct from a user cancel: the worker stops and releases its lock, but the
    task is published as ``interrupted`` (resumable) rather than ``cancelled`` so
    the contract "quit keeps committed batches, reopen offers resume" is honest.
    """
    if not job_id:
        return False
    return bool((load_runtime_state(job_id) or {}).get("exit_requested"))


class _WorkerRestartRequested(BaseException):
    """Internal signal: a paused worker was asked to restart on a new connection.

    Derives from ``BaseException`` (not ``Exception``) on purpose: the pipeline
    body has many broad ``except Exception`` blocks for provider/parse failures,
    and none of them may swallow this control-flow signal.  It is caught and
    handled inside :func:`_run_job_worker`, which re-enters the pipeline with the
    new connection while keeping the committed pages/translations.
    """


#: job_id -> {"filename", "kwargs", "base_url"} for a pause-then-continue that
#: must restart the live worker because the connection changed.  Kept in memory
#: only: the resolved kwargs carry the API key, which must never be persisted.
_RUNTIME_PENDING_RESTART = {}
_RUNTIME_PENDING_RESTART_LOCK = threading.RLock()


def _conn_text(value):
    return "" if value is None else str(value).strip()


def _conn_base(value):
    return _conn_text(value).rstrip("/")


def _connection_role_signature(provider, model, base_url):
    """The comparable identity of one role, with URL credentials kept out of it.

    ``runtime_state.json`` records this signature and the backup export ships
    that file, so the raw URL must not be here (#637 cleans the *public* role
    copies; this one is a different path).  ``connection_endpoint_signature``
    drops userinfo/credential query parameters and contributes only a short
    fingerprint for them, so a credential-only edit still reads as a change.
    """
    signature = {"provider": _conn_text(provider), "model": _conn_text(model)}
    signature.update(_model_roles.connection_endpoint_signature(base_url))
    return signature


def _api_key_fingerprint(value):
    """A comparable, non-reversible marker for a credential (never the key)."""
    if not value:
        return ""
    try:
        return str(_llm_transport.api_key_fingerprint(value) or "")
    except Exception:  # noqa: BLE001 - a hashing failure must not block a restart
        return "present"


def _connection_signature_from_kwargs(kwargs):
    """The public connection identity of one resolved pipeline configuration.

    Includes provider/model/endpoint, a credential *fingerprint* and the
    reasoning mode/effort, so an API-key-only change is detected without ever
    persisting the key itself.
    """
    kwargs = kwargs if isinstance(kwargs, dict) else {}
    separate = bool(kwargs.get("reviewer_provider") and kwargs.get("reviewer_model"))
    translator = _connection_role_signature(
        kwargs.get("provider"), kwargs.get("model"), kwargs.get("translator_base_url"))
    translator["api_key_fp"] = _api_key_fingerprint(kwargs.get("api_key"))
    if separate:
        reviewer = _connection_role_signature(
            kwargs.get("reviewer_provider"), kwargs.get("reviewer_model"),
            kwargs.get("reviewer_base_url"))
        reviewer["api_key_fp"] = _api_key_fingerprint(kwargs.get("reviewer_api_key"))
    else:
        reviewer = _connection_role_signature("", "", "")
        reviewer["api_key_fp"] = ""
    return {
        "translator": translator,
        "reviewer": reviewer,
        "reasoning_effort": _conn_text(kwargs.get("reasoning_effort")).lower(),
    }


def _connection_label_from_kwargs(kwargs):
    """A short human label ("Provider · model") for one resolved configuration."""
    kwargs = kwargs if isinstance(kwargs, dict) else {}
    translator = " · ".join(x for x in (_conn_text(kwargs.get("provider")),
                                        _conn_text(kwargs.get("model"))) if x)
    reviewer = ""
    if kwargs.get("reviewer_provider") and kwargs.get("reviewer_model"):
        reviewer = " · ".join(x for x in (_conn_text(kwargs.get("reviewer_provider")),
                                          _conn_text(kwargs.get("reviewer_model"))) if x)
    parts = [p for p in (translator, f"审校 {reviewer}" if reviewer else "") if p]
    return "；".join(parts)


def _worker_connection_changed(job_id, kwargs):
    """True when ``kwargs`` differs from the connection the live worker started with.

    ``None``/missing recorded signature means "cannot prove a change" (a task
    started before this feature existed), and is treated as "no change".
    """
    stored = (load_runtime_state(job_id) or {}).get("worker_connection")
    if not isinstance(stored, dict) or not stored:
        return False
    try:
        return stored != _connection_signature_from_kwargs(kwargs)
    except Exception:  # noqa: BLE001 - worst case we do a plain continue
        return False


def _take_pending_restart(job_id):
    with _RUNTIME_PENDING_RESTART_LOCK:
        return _RUNTIME_PENDING_RESTART.pop(job_id, None)


def _pending_restart_exists(job_id):
    with _RUNTIME_PENDING_RESTART_LOCK:
        return job_id in _RUNTIME_PENDING_RESTART


def inject_pending_restart(job_id, *, filename=None, kwargs=None, base_url=None):
    """Hand a freshly resolved connection to the live worker (memory only).

    This is the **only** supported way to ask a running worker to re-enter its
    pipeline on a new connection.  ``_runtime_pause_checkpoint`` raises
    :class:`_WorkerRestartRequested` at the next batch boundary,
    ``_run_job_worker`` consumes the payload, and the committed pages and
    translations are kept.  The payload carries the API key, so it is never
    serialised: it lives in this process's memory and nowhere else.

    Callers: :func:`continue_job` (in-process) and the engine subprocess's
    control line (*out-of-process* — the payload travels on the pipe and is
    written back here, inside the process that owns the worker).

    Returns ``False`` when there is no job to restart.
    """
    if not job_id:
        return False
    payload = {
        "filename": filename or (load_job_state(job_id) or {}).get("filename")
        or "当前任务",
        "kwargs": dict(kwargs or {}),
        "base_url": base_url,
    }
    with _RUNTIME_PENDING_RESTART_LOCK:
        _RUNTIME_PENDING_RESTART[job_id] = payload
    update_runtime_state(
        job_id, on_timeout="raise", pause_requested=False, exit_requested=False, restart_requested=True,
        status="running", phase="running",
        event="连接已更改，正在用新连接重新启动任务；已识别的页面与译文会保留"
              "（换模型后部分页面可能按新模型重新读取）",
        event_name="connection_changed_restart",
        event_visibility="user", event_category="lifecycle")
    return True


def _runtime_pause_checkpoint(job_id, paused_message=None):
    """Pause cooperatively between operations; keep in-memory results and lease.

    ``paused_message``：暂停的原因（例如连续超时的建议），作为「已暂停」的最新状态；
    缺省是通用的「任务已暂停」。

    A pause request may be paired with a *restart* request (the connection was
    changed while the task was paused).  When that happens the worker unwinds to
    :func:`_run_job_worker`, which re-enters the pipeline with the new
    connection instead of resuming with the old one.
    """
    _annotation_fail_stop_check()
    if not job_id:
        return
    runtime = load_runtime_state(job_id)
    if runtime.get("restart_requested") and not runtime.get("cancel_requested") \
            and _pending_restart_exists(job_id):
        raise _WorkerRestartRequested("连接已更改，正在用新连接重新启动任务")
    if not runtime.get("pause_requested"):
        return
    previous = runtime
    update_runtime_state(job_id, on_timeout="skip", status="paused", phase="paused",
                         event=paused_message or "任务已暂停，可继续处理",
                         event_name="job_paused",
                         event_visibility="user", event_category="lifecycle")
    while load_runtime_state(job_id).get("pause_requested"):
        if _runtime_cancel_requested(job_id):
            raise RuntimeError("任务已请求取消")
        current = load_runtime_state(job_id)
        if current.get("restart_requested") and not current.get("cancel_requested") \
                and _pending_restart_exists(job_id):
            raise _WorkerRestartRequested("连接已更改，正在用新连接重新启动任务")
        with _RUNTIME_LOCK:
            current = load_runtime_state(job_id)
            if current.get("pause_requested") and not current.get("cancel_requested") \
                    and current.get("status") in {"stalled", "pausing"}:
                # This thread has already reached the pause boundary. Restore
                # its actual state if a stale observer/heartbeat changed the
                # label; otherwise the UI loses its Continue action forever.
                update_runtime_state(job_id, on_timeout="skip", status="paused", phase="paused",
                                     phase_label=paused_message or "任务已暂停，可继续处理")
        time.sleep(0.25)
    if load_runtime_state(job_id).get("restart_requested") \
            and not load_runtime_state(job_id).get("cancel_requested") \
            and _pending_restart_exists(job_id):
        raise _WorkerRestartRequested("连接已更改，正在用新连接重新启动任务")
    if _runtime_cancel_requested(job_id):
        raise RuntimeError("任务已请求取消")
    update_runtime_state(job_id, on_timeout="skip", status="running", phase=previous.get("phase") or "running",
                         phase_label=previous.get("phase_label") or "正在执行",
                         event="任务已继续", event_name="job_continued",
                         event_visibility="user", event_category="lifecycle")


def request_job_pause(job_id):
    if not (is_job_worker_alive(job_id) or _job_execution_alive(job_id)):
        return False
    note = "已请求暂停；当前正在进行的请求会先用原连接完成，随后暂停"
    update_runtime_state(job_id, on_timeout="raise", pause_requested=True, status="pausing",
                         event=note, event_name="pause_requested",
                         event_visibility="user", event_category="lifecycle")
    return True


def continue_job(job_id, *, restart_kwargs=None, base_url=None, filename=None):
    """Continue a paused task; restart it transparently if the connection changed.

    ``restart_kwargs`` is the caller's *currently resolved* pipeline configuration
    (the settings the user has now).  When it differs from the connection the live
    worker started with, the worker is asked to unwind to its pause boundary and
    re-enter the pipeline with these kwargs — committed pages and translations are
    kept, so the change takes effect without cancelling the task.

    The gate accepts an out-of-process owner too: with the pipeline in an engine
    child, ``is_job_worker_alive`` is false here while the task really is
    executing, and the flags below are exactly how the child learns to resume.
    """
    if not (is_job_worker_alive(job_id) or _job_execution_alive(job_id)):
        return False
    if restart_kwargs is not None and _worker_connection_changed(job_id, restart_kwargs):
        return inject_pending_restart(job_id, filename=filename,
                                      kwargs=restart_kwargs, base_url=base_url)
    update_runtime_state(job_id, on_timeout="raise", pause_requested=False, exit_requested=False,
                         restart_requested=False,
                         status="running", phase="running",
                         event="正在继续任务", event_name="continue_requested",
                         event_visibility="user", event_category="lifecycle")
    return True


# ================= 基础工具函数 =================


def _llm_cancel_check():
    """Cancellation probe bound to the job currently running on this thread."""
    job_id = _runtime_worker_job_id()
    failure = getattr(_RUNTIME_CTX, "annotation_fail_stop", None)
    if not job_id and failure is None:
        return None
    def check():
        if failure is not None:
            failure.check()
        return _runtime_cancel_requested(job_id) if job_id else False
    return check


# Per-thread provider accounting. One translation batch runs entirely on one
# worker thread, so a before/after delta gives that batch's real API latency,
# request count and failure count without any cross-thread bookkeeping.
_LLM_LATENCY_CTX = threading.local()


# ================= PDF 确定性段落提取 =================
# 经验（来自 localize-anything 与全书实测）：分段/清洗必须确定性，不能交给 LLM。
# 旧流程把 ~2500 字符的任意文本块交给模型"清洗"，导致两类系统性缺陷：
#   1. 块边界落在句中 -> 句子被拦腰截断（"…pecking at" / "crumbs and bones…"）；
#   2. 模型自由裁量 -> 对白、引语被随意拆分或合并，分段结果不可复现。
# 新流程直接读 PDF 版面：块(block)->行(line)->首行缩进判定段落，连字符修复、
# 跨页段落合并、页眉页脚/页码剔除全部确定完成。

# 句末终结符（用于判断段落是否未完结、需要与下一段合并）
_SENTENCE_TERMINAL = set('.!?"”’…:;)')

# 纯装饰符号行（章节分隔花饰等），无字母/数字，不是正文
_ORNAMENT_RE = re.compile(r"^[\s*•·▪◦‣❦❧—–\-]{1,12}$")

# 常见缩写（句点不计入句界）
_ABBREV_RE = re.compile(
    r"\b(?:Lt|Col|Gen|Maj|Capt|Sgt|Brig|Mr|Mrs|Ms|Dr|St|No|Vol|pp|"
    r"e\.g|i\.e|vs|etc|a\.m|p\.m|U\.S|A\.F|B\.C|A\.D)\.", re.IGNORECASE)



#: Set by extract_document_paragraphs_with_report for one extraction: the bytes
#: being read, the page-dict cache, and (filled in below) the layout blocks the
#: text-layer pass built, so native_pdf_document need not parse the PDF again.
_PDF_LAYOUT_SHARE = contextvars.ContextVar("folith_pdf_layout_share", default=None)


def extract_pdf_paragraphs(file_bytes):
    """Compatibility API backed by the layout-aware PDF ingestion module."""
    share = _PDF_LAYOUT_SHARE.get()
    if share is None or share.get("data") is not file_bytes:
        return _pdf_ingestion.extract_pdf_paragraphs(file_bytes)
    layouts = _pdf_ingestion.classify_blocks(_pdf_ingestion.extract_layout_blocks(
        file_bytes, _page_dict_cache=share.get("page_cache")))
    share["layouts"] = layouts
    return _pdf_ingestion.extract_pdf_paragraphs(file_bytes, _layouts=layouts)


def _find_tesseract():
    """Find Tesseract even when the app was launched from Finder/Explorer.

    GUI launchers often receive a smaller PATH than an interactive shell.  The
    explicit environment variable is useful for portable installs and takes
    precedence over the usual PATH/Homebrew/Windows locations.
    """
    configured = os.environ.get("FOLIOTHREAD_TESSERACT_CMD", "").strip()
    candidates = [configured, shutil.which("tesseract")]
    if os.name == "nt":
        candidates.extend([
            r"C:\Program Files\Tesseract-OCR\tesseract.exe",
            r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
        ])
    else:
        candidates.extend([
            "/opt/homebrew/bin/tesseract",
            "/usr/local/bin/tesseract",
            "/usr/bin/tesseract",
        ])
    for candidate in candidates:
        if not candidate:
            continue
        path = Path(candidate)
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
    return ""


# LibreOffice stays optional: it is only used for the render QA.  GUI launchers
# receive a small PATH, so the standard install locations are checked explicitly
# (roadmap §3.4/§14: "补 Applications / Windows 安装位置发现并验证桌面 PATH").
_SOFFICE_CANDIDATES = (
    "/Applications/LibreOffice.app/Contents/MacOS/soffice",
    "/Applications/LibreOffice.app/Contents/MacOS/libreoffice",
    r"C:\Program Files\LibreOffice\program\soffice.exe",
    r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
    "/usr/bin/soffice",
    "/usr/bin/libreoffice",
    "/usr/local/bin/soffice",
    "/snap/bin/libreoffice",
)


def _find_soffice():
    """Find LibreOffice even when the app was launched from Finder/Explorer.

    Missing LibreOffice must stay an accurate NOT_RUN; this function never
    invents an engine, it only reports what is actually installed.
    """
    configured = os.environ.get("FOLIOTHREAD_SOFFICE_CMD", "").strip()
    candidates = [configured, shutil.which("soffice"), shutil.which("libreoffice")]
    candidates.extend(_SOFFICE_CANDIDATES)
    for candidate in candidates:
        if not candidate:
            continue
        path = Path(candidate)
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
    return ""


def _tesseract_languages(command):
    """Return installed OCR languages, ignoring Tesseract control models."""
    try:
        # Bounded (E-2c): a missing Tesseract must cost 15 s at most, even when
        # the launcher is a wrapper that leaves a descendant holding the pipes.
        proc = _run_bounded(
            [command, "--list-langs"], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=15,
            **_hidden_console_kwargs(),
        )
    except Exception:  # noqa: BLE001 - diagnostics must not block OCR
        return []
    if proc.returncode != 0:
        return []
    languages = []
    for line in (proc.stdout or "").splitlines():
        value = line.strip()
        if value and re.fullmatch(r"[A-Za-z0-9_]+", value):
            languages.append(value)
    return languages



def _runtime_int_option(explicit, saved, env_name, default, *, minimum=1, maximum=32):
    value = explicit
    if value is None:
        value = saved
    if value is None:
        value = os.environ.get(env_name, "")
    try:
        value = int(value)
    except (TypeError, ValueError):
        value = int(default)
    return max(minimum, min(value, maximum))


def _runtime_float_option(explicit, saved, env_name, default, *, minimum=0.0, maximum=300.0):
    value = explicit
    if value is None:
        value = saved
    if value is None:
        value = os.environ.get(env_name, "")
    try:
        value = float(value)
    except (TypeError, ValueError):
        value = float(default)
    return max(minimum, min(value, maximum))



def installed_ocr_languages():
    """Installed Tesseract packs, for the visible language-pack validation."""
    command = _find_tesseract()
    return _tesseract_languages(command) if command else []



# Stable internal entry points used by existing tests/benchmarks.
from folith.ocr_tesseract import (
    _ocr_join_lines, _order_line_words, _iter_tesseract_tsv_rows,
    _parse_tesseract_tsv, _ocr_page_with_tesseract,
)
from folith.engine.runtime_telemetry import (  # noqa: F401  (re-export: core keeps its public surface)
    _RuntimeTelemetryCoalescer,
    _runtime_telemetry_coalescer,
    _runtime_telemetry_request_failed,
    flush_runtime_telemetry,
    reset_runtime_persistence_stats,
    reset_runtime_telemetry,
    runtime_persistence_stats,
    runtime_telemetry_stats,
)
from folith.engine.ocr_config import (  # noqa: F401  (re-export: core keeps its public surface)
    DEFAULT_OCR_MODE,
    OCR_CHECKPOINT_VERSION,
    OCR_CONFIDENCE_THRESHOLD_DEFAULT,
    OCR_DPI_BASELINE,
    OCR_MODES,
    OCR_ONLINE_CONFIG_FILE,
    OCR_ONLINE_CREDENTIAL_LABELS,
    OCR_ONLINE_CREDENTIAL_SOURCES,
    OCR_ONLINE_DEFAULT_MAX_TOKENS,
    OCR_ONLINE_MAX_MAX_TOKENS,
    OCR_ONLINE_MIN_MAX_TOKENS,
    OCR_ONLINE_REASONING_EFFORTS,
    OCR_ONLINE_REASONING_MODES,
    OCR_PROFILE_CACHE_DIRNAME,
    OCR_QUEUE_SIZE_DEFAULT,
    OCR_WORKERS_DEFAULT,
    _OCR_BACKEND_VERSION_CACHE,
    _OCR_MODE_ALIASES,
    _OCR_PAGE_NUMBER_RE,
    _effective_ocr_config,
    _effective_ocr_source,
    _legacy_select_tesseract_language,
    _ocr_cache_dir,
    _ocr_checkpoint_path,
    _ocr_pdf_text,
    _ocr_queue_size_default,
    _ocr_runtime_metadata,
    _ocr_text_to_paragraphs,
    _ocr_workers_default,
    _resolve_ocr_language_config,
    _resolve_online_ocr_base_url,
    _select_tesseract_language,
    normalize_ocr_mode,
    ocr_backend_report,
    ocr_engine_status,
    ocr_language_options,
    ocr_language_status,
    ocr_mode_options,
    ocr_online_config_path,
    ocr_online_status,
    ocr_paddle_model_status,
    ocr_profile_cache_dir,
    ocr_quality_dpi,
    ocr_quality_options,
    ocr_source_label,
    ocr_source_options,
    paddle_model_options,
    resolve_ocr_online_config,
    follow_connection_thinking as _follow_connection_thinking,
    follow_connection_effort as _follow_connection_effort,
    default_vision_reasoning as _default_vision_reasoning,
    default_vision_effort as _default_vision_effort,
    vision_connection_conflict,
    vision_connection_label,
    credential_for_endpoint,
    save_ocr_online_config,
)
from folith.engine.document_export import (  # noqa: F401  (re-export: core keeps its public surface)
    _add_formatted_runs,
    _add_markdown_table,
    _apply_doc_fonts,
    _apply_paragraph_direction,
    _apply_run_fonts,
    _colored_cell,
    _docx_part_texts,
    _docx_unsupported_parts,
    _expand_span_end,
    _find_span,
    _is_latin_word_char,
    _markdown_table_row,
    dict_to_excel,
    findings_report_md,
    glossary_to_excel,
    markdown_to_word,
    pairs_to_word,
    paragraphs_to_word,
    translations_to_pdf,
    translations_to_word,
)
from folith.engine import commit_index as _commit_index  # #656: incremental commit-path indexes
from folith.engine import reasoning_catalog as _reasoning_catalog  # noqa: F401  (#540: dispatch + unified level field)
from folith.engine import section_scheduler as _section_scheduler  # #647: 章节并行 / 节内顺序
from folith.engine.redaction import redact_error_text  # CX-06 §3: model errors are redacted before they persist
from folith.engine.llm_provider import (  # noqa: F401  (re-export: core keeps its public surface)
    _fetch_gemini_models,
    _llm_request_controller,
    _plain_identifier,
    _provider_error_payload,
    _record_llm_thread_stats,
    _trace_http_request,
    _trace_http_response,
    clean_xml_chars,
    effective_request_route,
    is_rate_limited,
    llm_thread_stats,
    llm_thread_stats_delta,
    normalize_openai_base_url,
    parse_json_array,
    parse_translation_array,
    provider_error_detail,
    provider_error_is_remote,
    provider_error_message,
    provider_error_status,
    reasoning_effort_options,
    reset_llm_clients,
    resolve_openai_base_url,
    set_llm_base_url,
    set_llm_reasoning_effort,
    set_llm_reasoning_modes,
    resolve_reasoning_mode as _resolve_reasoning_mode,
    normalize_reasoning_mode as _normalize_reasoning_mode,
    thinking_control_options,
    connection_thinking_mode as _connection_thinking_mode,
    connection_reasoning_effort as _connection_reasoning_effort,
    job_reasoning_modes as _job_reasoning_modes,
)
from folith.engine import link_integrity as _link_integrity
from folith.script_leak import leaked_scripts as _leaked_scripts
from folith.engine.glossary_checks import (  # noqa: F401  (re-export: core keeps its public surface)
    _count_sentences,
    _deterministic_finding,
    _globalize_batch_findings,
    _local_name,
    _termbase_df_to_entries,
    _SHORT_HAN_THRESHOLD,
    check_glossary_compliance,
    check_token_structure,
    extract_auto_terms,
    extract_preserved_tokens,
    find_residuals,
    glossary_block,
    glossary_to_terms,
    import_tmx,
    is_incomplete_translation,
    is_no_translation_needed,
    is_simplified_chinese_target,
    _qualifies_for_han_check,
    _non_simplified_chars,
    _content_len_for_threshold,
    normalize_glossary,
    parse_termbase,
    parse_termbase_csv,
    parse_termbase_tbx,
)
from folith.engine.tm_store import (  # noqa: F401  (re-export: core keeps its public surface)
    _TranslationMemory,
    _ensure_tm_dir,
    _migrate_legacy_system_tm,
    _tm_eligible,
    _tm_hit,
    _write_tm_bytes,
    copy_system_tm_to_project,
    knowledge_cache_path,
    state_target_lang,
    tm_index,
    tm_normalize,
    tm_path,
    tm_project_id,
    translation_cache_path,
)
from folith.engine import locked_term_guard as _locked_terms
from folith import book_bible_runtime as _book_bible_runtime
from folith.engine.locks import (  # noqa: F401  (re-export: core keeps its public surface)
    _direct_execution_active,
    _exclusive_job_execution,
    _serialized_job_mutation,
    _serialized_project_mutation,
    job_state_lock_path,
    job_state_mutation_lock,
    mutate_job_state,
    project_lock_path,
    project_mutation_lock,
)
from folith.engine.projects import (  # noqa: F401  (re-export: core keeps its public surface)
    _create_project_record,
    _project_backup_dir,
    _project_memory_injection,
    _project_now_iso,
    archive_project,
    assign_job_to_project,
    assign_jobs_to_project,
    copy_default_tm_to_project,
    create_project,
    default_project_view,
    delete_project,
    ensure_default_project,
    ensure_system_project,
    export_project_memory,
    find_project_by_name,
    import_project_memory,
    is_system_project,
    is_system_project_id,
    list_active_project_options,
    list_active_projects,
    list_project_conflicts,
    list_project_jobs,
    list_projects,
    list_unassigned_jobs,
    load_project,
    move_jobs_to_project,
    preview_move_jobs,
    project_direction,
    promote_term_to_project,
    remove_project_term,
    set_project_direction,
    set_project_term,
    suggest_project_for_direction,
    project_for_job,
    project_injection,
    project_memory_view,
    project_name_for_id,
    project_sections,
    project_summary,
    promote_job_to_project,
    rename_project,
    require_project,
    resolve_all_project_conflicts,
    resolve_project_conflict,
    resolve_project_ref,
    resolved_project_id,
    restore_project,
    save_project,
    system_project_id,
    system_project_view,
    task_project_id_for_new_job,
    update_project,
    validate_project_name,
)
from folith.engine.source_quality import (  # noqa: F401  (re-export: core keeps its public surface)
    _apply_source_quality_admissions,
    _block_bbox,
    _body_text_bbox,
    _build_extraction_report,
    _confirmed_source_quality_indexes,
    _filter_confirmed_source_quality,
    _grounded_block_index,
    _segment_source_quality_evidence,
    _source_quality_dispositions,
    _source_quality_finding,
    _source_quality_gate_enabled,
    _source_segmentation_mode,
    _text_layer_decision,
    audit_source_quality,
    cleanup_source_paragraphs,
    cleanup_constraints as _cleanup_constraints,
    confirm_source_quality_segment,
    extract_document_paragraphs,
    extraction_failure_detail,
    friendly_extraction_reason,
    segment_source_paragraphs,
)
from folith.engine.consistency_repair import (  # noqa: F401  (re-export: core keeps its public surface)
    apply_consistency_repair,
    consistency_repair_suggestions,
    preview_consistency_repair,
)
from folith.engine.glossary_ops import (  # noqa: F401  (re-export: core keeps its public surface)
    _apply_glossary_staleness,
    _glossary_mutation_note,
    _refresh_entity_consistency,
    accept_entity_variants,
    add_glossary_entry,
    apply_entity_repair,
    apply_terminology_replacement,
    bypass_freeze,
    confirm_translation_style_rule,
    delete_glossary_entry,
    entity_consistency_queue,
    freeze_glossary,
    load_context_artifacts,
    merge_glossary_entries,
    preview_entity_repair,
    revalidate_terminology_conflicts,
    preview_terminology_replacement,
    review_knowledge_candidate,
    save_document_profile,
    save_glossary_draft,
    set_entity_translation,
    set_glossary_entry_status,
    unfreeze_glossary,
    undo_terminology_replacement,
    update_glossary_entry,
    write_profile_artifacts,
)
from folith.engine.segments import (  # noqa: F401  (re-export: core keeps its public surface)
    restore_translation_edit,
    _auto_exclude_non_translatable_segments,
    _drop_segment_at,
    _excluded_segment_record,
    _excluded_segments_md,
    _exclusion_restore_index,
    _non_translatable_exclusions,
    _recheck_delivery_invariants_for_segments,
    _reconcile_translation_failures,
    _recount_reviewed_segments,
    _segment_source_list,
    _shift_paragraph_ranges,
    active_pair_indexes,
    assign_missing_segment_uids,
    can_undo_translation_segment_structure,
    check_positional_invariants,
    clear_translation_drafts,
    excluded_segment_records,
    excluded_segments_manifest,
    excluded_segments_summary,
    is_excluded,
    load_translation_drafts,
    load_translation_drafts_for_write,
    mutate_translation_segments,
    next_segment_uid,
    repair_positional_columns,
    save_translation_drafts,
    segment_uid,
    translation_drafts_path,
    translation_scope_tree,
    translation_terms_for_pair,
    translation_visible_indexes,
    undo_translation_segment_structure,
)
from folith.engine.segments import (  # noqa: F401  (re-export: core keeps its public surface)
    exclude_translation_scope,
    restore_translation_scope,
)
from folith.engine.segments import apply_scope_exclusion_plan  # noqa: F401
from folith.engine.segments import scope_plan_totals  # noqa: F401
from folith.engine.delivery_state import (  # noqa: F401  (re-export: core keeps its public surface)
    _academic_workspace_archive,
    _delivery_timing,
    _finalization_artifacts,
    _invalidate_final_delivery_state,
    _invalidate_translation_reviews,
    _is_pdf_source,
    invalidate_tm_for_segments,
    _mark_translation_truth_changed,
    _reconcile_final_delivery_snapshot,
    _record_delivery_validation_findings,
    _reset_final_qa,
    academic_status_label,
    approve_delivery,
    create_delivery_snapshot,
    current_translation_hash,
    delivery_snapshot_archive,
    delivery_snapshot_assets,
    delivery_snapshot_status,
    delivery_snapshot_status_light,
    delivery_status_label,
    dependency_impact_view,
    list_delivery_snapshots,
    original_format_docx_applicable,
    original_layout_pdf_applicable,
    progress_label,
    recovery_summary,
    task_status_label,
    translation_truth_view,
    validate_delivery_translation_state,
    validate_translation_pairs,
    validate_translation_target,
)
from folith.engine.candidates import (  # noqa: F401  (re-export: core keeps its public surface)
    adopt_translation_candidate,
    adopt_translation_candidates,
    candidate_status,
    candidate_view,
    commit_candidates,
    discard_translation_candidate,
    pending_candidate_count,
    stage_concept_revision,
    stage_term_revision,
)
from folith.source_update import (  # noqa: F401  (re-export: core keeps its public surface)
    align_source_paragraphs,
    align_docx_units,
    create_source_update_plan,
    apply_source_update_plan,
    create_source_update_snapshot,
    rollback_source_update,
    recover_source_update,
    retranslate_incremental,
    calculate_source_update_savings,
    SourceUpdatePlan,
    SourceUpdateEntry,
    Classification as SourceUpdateClassification,
    Resolution as SourceUpdateResolution,
)



def _ocr_backend_version(backend, command=""):
    """The real engine version, part of the OCR cache identity.

    A silent Tesseract upgrade changes glyph output, so a cached page produced
    by another version must not be reused.  When the version cannot be probed we
    record ``unknown`` rather than pretending it is stable.
    """
    key = (str(backend or ""), str(command or ""))
    if key in _OCR_BACKEND_VERSION_CACHE:
        return _OCR_BACKEND_VERSION_CACHE[key]
    version = ""
    if str(backend or "") == "tesseract" and command:
        try:
            # Bounded (E-2c): the version probe may not delay an OCR run.
            proc = _run_bounded(
                [command, "--version"], capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=15,
                **_hidden_console_kwargs())
            lines = (proc.stdout or proc.stderr or "").splitlines()
            if lines:
                match = re.search(r"(\d+\.\d+\.\d+)", lines[0])
                version = match.group(1) if match else lines[0].strip()[:40]
        except Exception:  # noqa: BLE001 - version probing must not block OCR
            version = ""
    _OCR_BACKEND_VERSION_CACHE[key] = version or "unknown"
    return _OCR_BACKEND_VERSION_CACHE[key]


# ================= OCR 来源：线上 OCR 配置 =================



def load_ocr_online_config():
    """Credential-bearing OCR connection profile; never enters a task snapshot."""
    try:
        path = ocr_online_config_path()
        if not path.exists():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return None
        return {
            "provider": str(data.get("provider") or ""),
            "model": str(data.get("model") or ""),
            "api_key": str(data.get("api_key") or ""),
            "base_url": normalize_openai_base_url(data.get("base_url")) or "",
            "max_tokens": int(data.get("max_tokens") or _ocr_online.DEFAULT_MAX_TOKENS),
            "temperature": float(data.get("temperature") or 0.0),
            "reasoning_mode": str(data.get("reasoning_mode") or "provider_default"),
            "reasoning_effort": str(data.get("reasoning_effort") or ""),
            "timeout_s": float(data.get("timeout_s") or _ocr_online.DEFAULT_TIMEOUT_S),
            "max_retries": int(data.get("max_retries") or _ocr_online.DEFAULT_MAX_RETRIES),
        }
    except Exception:  # noqa: BLE001 - a damaged profile is "not configured"
        return None



def resolve_paddle_model(model_id):
    """Resolve a task-level Paddle model selection, failing on an unknown id."""
    return _ocr_models.try_resolve(model_id)



def _ocr_pdf_text_with_warnings(
    file_bytes, max_pages=None, on_progress=None, *, workers=None, queue_size=None,
    checkpoint_dir=None, cancel_check=None, profiler=None, return_details=False,
    dpi=None, backend=None, profile_cache_dir=None,
    ocr_language=None, ocr_psm=None, paddle_model=None, online_config=None,
):
    """OCR a scanned PDF with the local backend and return ``(text, warnings)``.

    ``max_pages=3`` is used by the quick-profile preview.  ``None`` means all
    pages and is used by the actual translation pipeline.  The function never
    sends page images or OCR text anywhere; it only invokes the local engine.

    ``ocr_language`` is the **user-selected** OCR language (a Tesseract code or
    registry key, optionally a ``ara+eng`` combination).  It is never inferred
    from the installed packs or the document.  When it names a pack that is not
    installed the function fails visibly and returns no text, because OCR run
    with the wrong pack produces plausible-looking text that poisons every later
    stage.  ``None`` is only for legacy tasks and is handled with an explicit
    warning.

    Durable caching is page-granular (``ocr_cache/manifest.json`` plus one file
    per page).  Because a page is keyed by *page index* rather than by the
    requested index set, the three representative pages produced by the
    quick-profile pass are reused by the full run instead of being OCR'd twice.

    ``profile_cache_dir`` adds a second, **read-only** cache root.  It exists
    because the quick profile runs before a job exists, so its pages cannot live
    in the job directory; it writes to the shared content-addressed profile
    cache instead, and the formal run reads that root in addition to its own
    job-scoped cache.  A page is only reused when its full identity matches, so
    a different DPI / backend / version / document still recomputes.
    """
    warnings = []
    command = _find_tesseract()
    requested_engine = _ocr_backends.normalize_backend(backend)
    try:
        effective_psm = int(ocr_psm) if ocr_psm is not None else _ocr_language.DEFAULT_PSM
    except (TypeError, ValueError):
        effective_psm = _ocr_language.DEFAULT_PSM
    version = _ocr_backend_version("tesseract", command) if command else ""
    try:
        resolved_backend, backend_warnings = _ocr_backends.resolve_backend(
            requested_engine, tesseract_command=command, tesseract_version=version,
            page_ocr=_ocr_page_with_tesseract, language=ocr_language or "eng",
            psm=effective_psm, paddle_model=paddle_model,
            online_config=online_config)
    except _ocr_backends.OCRUnavailable as exc:
        result = ("", [str(exc)], {"ocr_error": exc.code,
                  "requested_engine": requested_engine, "actual_engine": None,
                  "ocr_source": requested_engine})
        return result if return_details else result[:2]
    warnings.extend(backend_warnings)
    installed = []
    if resolved_backend.name == "tesseract":
        if not command:
            result = ("", ["未找到本机 Tesseract OCR。请安装 Tesseract，或设置 FOLIOTHREAD_TESSERACT_CMD。"],
                      {"ocr_error": "runtime_missing", "requested_engine": requested_engine})
            return result if return_details else result[:2]
        installed = _tesseract_languages(command)
        resolved_language, language_warnings, language_error = _resolve_ocr_language_config(ocr_language, installed)
        if language_error is not None:
            details = {**{k: v for k, v in language_error.items() if k not in {"error", "message"}},
                "ocr_error": language_error["error"], "installed_languages": list(installed or []),
                "installed_language_available": False, "ocr_backend": "tesseract", "requested_engine": requested_engine}
            result = ("", [language_error["message"]], details)
            return result if return_details else result[:2]
        warnings.extend(language_warnings)
    else:
        try:
            resolved_language = _ocr_language.resolve_ocr_language(ocr_language or "eng")
        except ValueError as exc:
            result = ("", [str(exc)], {"ocr_error": "unsupported", "requested_engine": requested_engine})
            return result if return_details else result[:2]
    language = resolved_language.engine_code
    text_direction_value = resolved_language.direction
    workers = max(1, min(int(workers or _ocr_workers_default()), resolved_backend.max_workers))
    queue_size = max(1, min(int(queue_size or _ocr_queue_size_default(workers)), 32))
    runtime_metadata = resolved_backend.runtime_info(language).to_dict()
    runtime_metadata.update(requested_engine=requested_engine, actual_engine=resolved_backend.name,
        ocr_source=resolved_backend.name,
        workers=workers, fallbacks=backend_warnings, confidence_kind=resolved_backend.capabilities()["confidence_kind"])
    configured_device = str(os.environ.get("FOLIOTHREAD_OCR_DEVICE", "auto")).lower()
    if resolved_backend.name == "tesseract" and configured_device not in {"", "auto", "cpu"}:
        warnings.append(f"OCR 配置请求 device={configured_device}，但当前 Tesseract runtime 实际使用 CPU。")
    backend_name = resolved_backend.name
    backend_model = runtime_metadata["model"]
    backend_version = runtime_metadata["backend_version"]
    if runtime_metadata.get("model_version") == "models_not_installed":
        try:
            if cancel_check and cancel_check():
                raise RuntimeError("任务已请求取消")
            resolved_backend.load(on_progress, cancel_check=cancel_check)
            runtime_metadata.update(resolved_backend.runtime_info(language).to_dict())
        except _ocr_backends.OCRUnavailable as exc:
            result = ("", [str(exc)], {**runtime_metadata, "ocr_error": exc.code})
            resolved_backend.close()
            return result if return_details else result[:2]
    model_version = runtime_metadata.get("model_version") or ""
    cache_backend_version = backend_version
    if model_version:
        cache_backend_version += "|models=" + model_version
    if runtime_metadata.get("inference_config"):
        cache_backend_version += "|config=" + runtime_metadata["inference_config"]
    # Backend-specific, secret-free configuration that changes the bytes of a
    # page: the Paddle model set, or the online target/model/prompt/parameters.
    # It is empty for the historical Tesseract default, so pages cached before
    # this contract existed stay reusable.
    cache_backend_options = _ocr_backends.backend_options(backend_name, runtime_metadata)
    runtime_metadata["backend_options"] = cache_backend_options
    if resolved_backend.capabilities().get("geometry") is False:
        warnings.append("该 OCR 来源只返回文字、不返回行框；原页对照只能定位页面，无法按坐标高亮。")
    base_dpi = max(72, int(dpi or OCR_DPI_BASELINE))
    language_metadata = {
        **resolved_language.to_dict(),
        "ocr_language_label": resolved_language.label,
        "ocr_language_engine_code": runtime_metadata.get("engine_language", language),
        "ocr_text_direction": text_direction_value,
        "ocr_direction": text_direction_value,
        "ocr_dpi": base_dpi,
        "ocr_psm": effective_psm,
        "ocr_backend": backend_name,
        "ocr_source": backend_name,
        "ocr_config_version": _ocr_language.OCR_CONFIG_VERSION,
        "installed_languages": list(installed or []),
        "installed_language_available": True,
        "explicit_ocr_language": bool(str(ocr_language or "").strip()),
    }
    runtime_metadata = {**runtime_metadata, **language_metadata}
    source_hash = hashlib.sha256(file_bytes or b"").hexdigest()
    cache = _OCRPageCache(_ocr_cache_dir(checkpoint_dir))
    # Read-only secondary cache holding the quick-profile representative pages.
    # It lives outside the job directory because profiling happens before a job
    # exists.  A page found here is byte-identical to what this run would
    # produce (the identity match proves it), so it is reused rather than
    # recomputed.  Nothing is ever written to it from here.
    _profile_dir = Path(profile_cache_dir) if profile_cache_dir else None
    _profile_cache_root = _ocr_cache_dir(_profile_dir) if _profile_dir else None
    if _profile_cache_root is not None and _profile_cache_root == _ocr_cache_dir(checkpoint_dir):
        _profile_cache_root = None
    profile_cache = (_OCRPageCache(_profile_cache_root)
                     if _profile_cache_root is not None else None)
    legacy_path = _ocr_checkpoint_path(checkpoint_dir)

    def _identity(index, dpi_value):
        return _OCRPageIdentity(
            source_sha256=source_hash, page_index=int(index),
            backend=backend_name, model=backend_model,
            backend_version=cache_backend_version, language=language,
            dpi=int(dpi_value), preprocessing_version=_OCR_PREPROCESSING_VERSION,
            psm=effective_psm, direction=text_direction_value,
            ocr_config_version=_ocr_language.OCR_CONFIG_VERSION,
            backend_options=cache_backend_options)

    def _load_cached(loader_dpi):
        records, _manifest = cache.load(
            source_sha256=source_hash, indices=indices, language=language,
            backend=backend_name, model=backend_model,
            backend_version=cache_backend_version, dpi=int(loader_dpi),
            psm=effective_psm, direction=text_direction_value,
            ocr_config_version=_ocr_language.OCR_CONFIG_VERSION,
            backend_options=cache_backend_options)
        if profile_cache is not None:
            missing = [index for index in indices if str(index) not in records]
            if missing:
                extra, _ = profile_cache.load(
                    source_sha256=source_hash, indices=missing, language=language,
                    backend=backend_name, model=backend_model,
                    backend_version=cache_backend_version, dpi=int(loader_dpi),
                    psm=effective_psm, direction=text_direction_value,
                    ocr_config_version=_ocr_language.OCR_CONFIG_VERSION,
                    backend_options=cache_backend_options)
                for key, record in extra.items():
                    records.setdefault(key, record)
        return records

    try:
        with _lazy("fitz").open(stream=file_bytes, filetype="pdf") as doc:
            count = doc.page_count
            if count == 0:
                result = ("", ["PDF 不包含任何页面，无法执行 OCR。"], {})
                return result if return_details else result[:2]
            if max_pages is None:
                indices = list(range(count))
            else:
                indices = sorted({0, count // 2, count - 1})[:max_pages]
            # Lookup order is best-evidence-first: a page already computed at
            # the current DPI beats a legacy checkpoint (adopted only when its
            # identity matches exactly).
            page_records = {}
            dpi_by_page = {}
            for key, record in _load_cached(base_dpi).items():
                page_records[key] = record
                dpi_by_page[key] = base_dpi
            legacy_pages = _read_legacy_ocr_pages(
                None if model_version else legacy_path, source_sha256=source_hash, indices=indices,
                language=language, backend=backend_name, model=backend_model,
                dpi=base_dpi, psm=effective_psm, direction=text_direction_value,
                ocr_config_version=_ocr_language.OCR_CONFIG_VERSION)
            for key, record in legacy_pages.items():
                if key not in page_records:
                    page_records[key] = record
                    dpi_by_page[key] = base_dpi
            cached_pages = len(page_records)
            failed_pages = []
            render_stage = profiler.start_stage(
                "rasterize", concurrency=1, page_count=len(indices),
                metadata={"dpi": base_dpi, "baseline_dpi": base_dpi,
                          "queue_size": queue_size,
                          "cached_pages": cached_pages},
            ) if profiler is not None else None
            ocr_stage = profiler.start_stage(
                "ocr", concurrency=workers, page_count=len(indices),
                metadata={**runtime_metadata, "queue_size": queue_size,
                          "cached_pages": cached_pages, "dpi": base_dpi},
            ) if profiler is not None else None
            page_lock = threading.RLock()
            queue_lock = threading.RLock()
            stop_event = threading.Event()
            worker_errors = []
            completed_pages = cached_pages
            failure_count = 0
            retried_pages = 0
            dpi_used_by_page = {}
            page_timings = {}
            page_requests = {}
            # Constant-size run record: written once when the run starts so a
            # crash leaves evidence of what was in flight, then once at the end.
            cache.write_manifest(
                source_sha256=source_hash, indices=indices, language=language,
                backend=backend_name, model=backend_model,
                backend_version=cache_backend_version, dpi=base_dpi, status="running",
                completed_pages=cached_pages,
                psm=effective_psm, direction=text_direction_value,
                ocr_config_version=_ocr_language.OCR_CONFIG_VERSION,
                backend_options=cache_backend_options,
                extra={"baseline_dpi": base_dpi, **language_metadata})

            def check_cancel():
                if cancel_check and cancel_check():
                    raise RuntimeError("任务已请求取消")

            def progress_source_label():
                """Name the source that is *actually* reading the pages."""
                if backend_name == "online":
                    return f"线上 OCR API · {runtime_metadata.get('model') or ''}".strip()
                model_label = str(runtime_metadata.get("model_label") or "")
                if backend_name == "paddleocr" and runtime_metadata.get(
                        "model_id") not in {None, "", "official"} and model_label:
                    return f"{resolved_backend.display_name} · {model_label}"
                return resolved_backend.display_name

            def emit_page_progress():
                if not on_progress:
                    return
                with queue_lock:
                    current = completed_pages
                    failed = failure_count
                    retried = retried_pages
                detail = ""
                if failed:
                    detail += f"，失败 {failed} 页"
                if retried:
                    detail += f"，重试 {retried} 次"
                try:
                    on_progress(
                        f"【阶段一】扫描 PDF OCR（{current}/{len(indices)} 页；"
                        f"{progress_source_label()} · {resolved_language.label}{detail}）…"
                    )
                except Exception:  # noqa: BLE001 - UI progress is optional
                    pass

            def run_pass(pass_indices, pass_dpi):
                """Bounded worker fan-out at one DPI; returns failed (page, error)."""
                nonlocal completed_pages
                if not pass_indices:
                    return []
                check_cancel()
                resolved_backend.load(on_progress, cancel_check=cancel_check)
                runtime_metadata.update(resolved_backend.runtime_info(language).to_dict())
                if ocr_stage is not None:
                    ocr_stage.record["metadata"].update(runtime_metadata)
                work_queue = queue.Queue(maxsize=queue_size)
                local_failed = []
                pass_completed = 0

                def ocr_worker():
                    nonlocal completed_pages, pass_completed, failure_count, retried_pages
                    while True:
                        task = work_queue.get()
                        try:
                            if task is None:
                                return
                            idx, png_bytes, enqueued_at, page_width, page_height = task
                            check_cancel()
                            started = time.perf_counter()
                            evidence = resolved_backend.recognize_page(
                                png_bytes, page_index=idx, page_number=idx + 1,
                                language=language, dpi=pass_dpi)
                            error = evidence.error
                            page_timings[str(idx)] = evidence.timings
                            if getattr(evidence, "request", None):
                                with page_lock:
                                    page_requests[str(idx)] = dict(evidence.request)
                                    if int(evidence.request.get("attempt_count") or 1) > 1:
                                        retried_pages += int(evidence.request["attempt_count"]) - 1
                            finished = time.perf_counter()
                            if error:
                                with page_lock:
                                    local_failed.append((idx + 1, error))
                                    failure_count += 1
                            else:
                                record = evidence.to_record(page_width, page_height)
                                with page_lock:
                                    page_records[str(idx)] = record
                                    dpi_by_page[str(idx)] = pass_dpi
                                    dpi_used_by_page[str(idx)] = pass_dpi
                                    # Page-granular durability: this write holds
                                    # only the page that just finished.
                                    stored = cache.store_page(_identity(idx, pass_dpi), record)
                                    if cache.directory is not None and stored is None:
                                        message = "OCR 页面缓存写入失败；检查可用磁盘空间，恢复时该页需重新识别。"
                                        if message not in warnings:
                                            warnings.append(message)
                            with queue_lock:
                                pass_completed += 1
                                completed_pages += 1
                            if ocr_stage is not None:
                                ocr_stage.item(
                                    f"page-{idx + 1}", started,
                                    finished_monotonic=finished,
                                    queue_wait_s=max(0.0, started - enqueued_at),
                                    status="completed" if not error else "failed",
                                    metadata={"kind": "page", "page_number": idx + 1,
                                              "dpi": pass_dpi},
                                )
                            emit_page_progress()
                        except BaseException as exc:  # noqa: BLE001 - propagate cancel
                            worker_errors.append(exc)
                            stop_event.set()
                        finally:
                            work_queue.task_done()

                threads = [threading.Thread(target=ocr_worker,
                                            name=f"ocr-worker-{i}", daemon=True)
                           for i in range(workers)]
                try:
                    for thread in threads:
                        thread.start()
                    for idx in pass_indices:
                        check_cancel()
                        if stop_event.is_set():
                            break
                        started = time.perf_counter()
                        pix = doc[idx].get_pixmap(dpi=pass_dpi, alpha=False)
                        png_bytes = pix.tobytes("png")
                        rendered_at = time.perf_counter()
                        queued_at = rendered_at
                        while True:
                            try:
                                page_width = float(doc[idx].rect.width)
                                page_height = float(doc[idx].rect.height)
                                work_queue.put(
                                    (idx, png_bytes, queued_at, page_width, page_height),
                                    timeout=0.2,
                                )
                                queued_at = time.perf_counter()
                                break
                            except queue.Full:
                                check_cancel()
                                if stop_event.is_set():
                                    break
                        if render_stage is not None:
                            render_stage.item(
                                f"page-{idx + 1}", started,
                                finished_monotonic=queued_at,
                                queue_wait_s=max(0.0, queued_at - rendered_at),
                                metadata={"kind": "page", "page_number": idx + 1,
                                          "dpi": pass_dpi},
                            )
                        if stop_event.is_set():
                            break
                    while not stop_event.is_set() and pass_completed < len(pass_indices):
                        check_cancel()
                        time.sleep(0.1)
                    if worker_errors:
                        raise worker_errors[0]
                finally:
                    if worker_errors:
                        stop_event.set()
                    if stop_event.is_set():
                        resolved_backend.close()
                    for _ in threads:
                        while True:
                            try:
                                work_queue.put(None, timeout=0.2)
                                break
                            except queue.Full:
                                if not any(thread.is_alive() for thread in threads):
                                    break
                    for thread in threads:
                        thread.join(timeout=10)
                return list(local_failed)

            cancelled = False
            try:
                emit_page_progress()
                failed_pages.extend(run_pass(
                    [index for index in indices if str(index) not in page_records],
                    base_dpi))
            except BaseException:
                cancelled = True
                stop_event.set()
                raise
            finally:
                if render_stage is not None:
                    render_stage.finish(status="cancelled" if cancelled else "completed")
                if ocr_stage is not None:
                    ocr_stage.finish(status="cancelled" if cancelled else "completed")
                cache.write_manifest(
                    source_sha256=source_hash, indices=indices, language=language,
                    backend=backend_name, model=backend_model,
                    backend_version=cache_backend_version, dpi=base_dpi,
                    status="cancelled" if cancelled else "completed",
                    completed_pages=sum(1 for index in indices
                                        if str(index) in page_records),
                    failed_pages=len(failed_pages),
                    psm=effective_psm, direction=text_direction_value,
                    ocr_config_version=_ocr_language.OCR_CONFIG_VERSION,
                    backend_options=cache_backend_options,
                    extra={"baseline_dpi": base_dpi,
                           **language_metadata,
                           "dpi_used_by_page": {
                               key: dpi_used_by_page[key]
                               for key in sorted(dpi_used_by_page)}})

            if failed_pages:
                sample = "；".join(f"第 {page} 页：{detail}" for page, detail in failed_pages[:3])
                more = f"（另有 {len(failed_pages) - 3} 页失败）" if len(failed_pages) > 3 else ""
                warnings.append(f"OCR 部分页面失败：{sample}{more}")
            postprocess_started = time.perf_counter()
            paragraph_confidences = []
            chunks = []
            repeated = {}
            all_blocks = []
            for idx in indices:
                record = page_records.get(str(idx)) or {}
                height = float(record.get("page_height") or 0)
                for block in record.get("blocks") or []:
                    text = re.sub(r"\s+", " ", str(block.get("text") or "").strip())
                    if not text:
                        continue
                    normalized = re.sub(r"\d+", "#", text).casefold()
                    repeated[normalized] = repeated.get(normalized, 0) + 1
                    all_blocks.append((idx, height, block, text, normalized))
            repeat_threshold = max(2, int((len(indices) * 0.2) + 0.999)) if len(indices) > 1 else 99
            by_page = {}
            geometry_pages = 0
            coordinate_less_pages = 0
            for idx, height, block, text, normalized in all_blocks:
                mapped = block.get("bbox_pdf")
                # A block whose geometry is explicitly unknown must never be
                # treated as "at the top of the page": that would silently drop
                # repeated body lines as if they were running heads.
                known = bool(block.get("geometry_known", True)) and bool(mapped)
                top = float(mapped[1] if mapped else block.get("top") or 0)
                bottom = float(mapped[3] if mapped else block.get("bottom") or 0)
                is_edge = known and (top < height * 0.12 or bottom > height * 0.88)
                if known:
                    geometry_pages += 1
                if _OCR_PAGE_NUMBER_RE.fullmatch(text) and is_edge:
                    continue
                if repeated.get(normalized, 0) >= repeat_threshold and is_edge:
                    continue
                by_page.setdefault(idx, []).append((text, block.get("confidence")))
            for record in page_records.values():
                if record.get("geometry_known") is False:
                    coordinate_less_pages += 1
            for idx in indices:
                page_chunks = by_page.get(idx) or []
                if not page_chunks:
                    continue
                chunks.append("\n\n".join(text for text, _ in page_chunks))
                paragraph_confidences.extend(conf for _, conf in page_chunks)
            valid_confidences = [float(value) for value in paragraph_confidences
                                 if value is not None]
            completed_indices = [index for index in indices
                                 if str(index) in page_records]
            usage_totals = {"reported": False, "prompt_tokens": None,
                            "completion_tokens": None, "reasoning_tokens": None,
                            "total_tokens": None, "amount": None}
            usage_unknown_pages = []
            for key in sorted(page_requests, key=lambda value: int(value)):
                record = page_requests[key].get("usage") or {}
                if not record.get("reported"):
                    usage_unknown_pages.append(int(key) + 1)
                    continue
                usage_totals["reported"] = True
                for field in ("prompt_tokens", "completion_tokens",
                              "reasoning_tokens", "total_tokens", "amount"):
                    current = usage_totals[field]
                    reported = record.get(field)
                    if reported is None:
                        continue
                    usage_totals[field] = (current or 0) + reported
            details = {
                **runtime_metadata,
                "page_count": len(indices),
                "completed_pages": len(completed_indices),
                "page_order": [index + 1 for index in completed_indices],
                "failed_pages": len(failed_pages),
                # Never let a partly recognised book be reported as complete.
                "all_pages_completed": len(completed_indices) == len(indices),
                "checkpoint_file": str(cache.manifest_path) if cache.manifest_path else "",
                "ocr_cache_dir": str(cache.directory) if cache.directory else "",
                "ocr_cache_stats": cache.stats(),
                "ocr_cache_bytes_written": cache.bytes_written(),
                "ocr_dpi_baseline": base_dpi,
                "ocr_dpi_used_by_page": {key: dpi_by_page[key]
                                         for key in sorted(dpi_by_page)},
                "ocr_cached_pages": cached_pages,
                "ocr_geometry_blocks": geometry_pages,
                "ocr_pages_without_geometry": coordinate_less_pages,
                "ocr_usage": usage_totals,
                "ocr_usage_unknown_pages": usage_unknown_pages,
                "ocr_retried_requests": int(retried_pages),
                "ocr_page_requests": {key: page_requests[key]
                                      for key in sorted(page_requests, key=lambda v: int(v))},
                "paragraph_confidences": paragraph_confidences,
                "mean_confidence": (
                    sum(valid_confidences) / len(valid_confidences)
                    if valid_confidences else None
                ),
                "confidence_threshold": OCR_CONFIDENCE_THRESHOLD_DEFAULT if backend_name == "tesseract" else None,
                "postprocessing_s": time.perf_counter() - postprocess_started,
                "model_load_s": getattr(resolved_backend, "load_seconds", 0.0),
                "page_timings": page_timings,
                "evidence_version": 1,
                "raw_evidence_directory": str(cache.pages_dir) if cache.pages_dir else "",
                "cache_identity": _identity(0, base_dpi).to_dict(),
                "page_failures": [{"page_number": n, "error": e} for n, e in failed_pages],
            }
            text = "\n\n".join(chunks)
            if not text:
                warnings.append("OCR 未识别到有效文本。")
            result = (text, warnings, details)
            return result if return_details else result[:2]
    except _ocr_backends.OCRUnavailable as exc:
        result = ("", [str(exc)], {**runtime_metadata, "ocr_error": exc.code})
        return result if return_details else result[:2]
    except Exception as exc:  # noqa: BLE001 - caller can show a recoverable warning
        if "任务已请求取消" in str(exc):
            raise
        # 同样是"给用户看的第一句"：把已知失败模式（加密/损坏/不完整）翻译成
        # 可执行的中文，技术原文仍写进运行时技术日志。
        result = ("", [f"OCR 处理 PDF 失败："
                       f"{friendly_extraction_reason(str(exc)[:240])}"], {})
        return result if return_details else result[:2]

    finally:
        resolved_backend.close()



EXTRACTION_REPORT_VERSION = 1
_W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_A_NS = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_M_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/math}"



def _pdf_extraction_facts(file_bytes):
    """Page/image facts for the import report (never raises)."""
    facts = {"pages": None, "images": 0, "text_pages": 0, "empty_pages": 0}
    try:
        with _lazy("fitz").open(stream=file_bytes, filetype="pdf") as document:
            facts["pages"] = document.page_count
            for page in document:
                if str(page.get_text() or "").strip():
                    facts["text_pages"] += 1
                else:
                    facts["empty_pages"] += 1
                try:
                    facts["images"] += len(page.get_images(full=True))
                except Exception:  # noqa: BLE001
                    continue
    except Exception:  # noqa: BLE001
        return facts
    return facts


_GENERIC_EXTRACTION_WARNING = "OCR 未生成可用段落"


#: 已知的提取失败模式 -> 用户能照着做的中文说明。技术原文仍然保留在警告里
#: （写进运行时技术日志与诊断包），但**呈现给用户的第一句**必须是他能行动的内容：
#: 之前损坏的 DOCX 会把 zipfile 的英文异常原样抛到界面上（"There is no item named
#: '[Content_Types].xml' …"），加密 PDF 则显示 "document closed or encrypted"。
_EXTRACTION_FAILURE_HINTS = (
    ("encrypt", "这个 PDF 已加密，无法读取；请先解除密码保护再导入。"),
    ("password", "这个 PDF 已加密，无法读取；请先解除密码保护再导入。"),
    ("content_types", "无法读取这个 DOCX：文件可能损坏，或它不是真正的 Word 文档。"),
    ("there is no item named 'word/document.xml'", "无法读取这个 DOCX：文件可能损坏，或它不是真正的 Word 文档。"),
    ("not a zip file", "无法读取这个 DOCX：文件可能损坏，或它不是真正的 Word 文档。"),
    ("failed to open stream", "无法读取这个 PDF：文件可能损坏，或它不是真正的 PDF。"),
    ("no objects found", "无法读取这个 PDF：文件可能损坏，或它不是真正的 PDF。"),
    ("cannot open", "无法读取这个文件：它可能已损坏，或不是支持的文档格式。"),
    ("eof marker", "无法读取这个 PDF：文件不完整（可能没有下载或复制完整）。"),
    ("syntax error", "无法解析这个 PDF：文件可能已损坏。"),
)

#: 文档里确实没有文本（不是错误，而是没有可翻译的内容）。
_NO_TEXT_REASON = ("文档里没有可翻译的文本：可能是空文档，或内容都在图片/表格里；"
                   "扫描件请在设置里启用 OCR 后重新导入。")



def _vlm_runtime(understanding_provider=None, spatial_engine=None, *,
                 ocr_online_config=None, cancel_check=None, source_language=None,
                 ocr_language=None, ocr_psm=None, trace_job_id=None, usage_ledger=None):
    """视觉理解路径的读页 provider 与本地定位引擎（缺省时按配置构建）。"""
    from folith.document_understanding import VLMDocumentProvider
    from folith.spatial_index import SpatialTextIndex
    if trace_job_id is None:
        # Page reads run on worker threads; the job id is how each attempt finds
        # the task's trace run and usage ledger (#231).
        trace_job_id = _runtime_worker_job_id()
    if understanding_provider is None:
        config = ocr_online_config
        if config is None or isinstance(config, dict):
            config, error = resolve_ocr_online_config(config)
            if error:
                raise ValueError(error["message"])
        from folith import source_languages as _source_languages
        understanding_provider = VLMDocumentProvider(
            config, cancel_check=cancel_check,
            language=_source_languages.english_name(source_language),
            trace_job_id=trace_job_id, usage_ledger=usage_ledger)
    else:
        attach = getattr(understanding_provider, "attach_trace_context", None)
        if callable(attach):
            attach(trace_job_id=trace_job_id, usage_ledger=usage_ledger)
    if spatial_engine is None:
        command = _find_tesseract()
        def spatial_engine(page):
            index = SpatialTextIndex(page.page_id)
            if not command:
                index.error = "Local spatial engine unavailable"
                return index
            # Single cheap recognition pass. No quality retries,
            # OCR repair, or dependency on installed language packs.
            blocks, error = _ocr_page_with_tesseract(
                command, page.image, ocr_language or "eng", psm=ocr_psm)
            if error:
                index.error = str(error)
                return index
            return SpatialTextIndex.from_ocr(page, blocks or [],
                                            image_width=page.image_width,
                                            image_height=page.image_height)
    return understanding_provider, spatial_engine


class _LazyPDFPageCache:
    """Call-scoped, lazily-built cache of per-page ``get_text("dict")`` results.

    A single instance is created per extraction call and passed to every
    consumer.  The underlying :func:`~folith.pdf_ingestion.build_page_dict_cache`
    call only happens the first time a consumer iterates the cache; for PDFs
    whose text layer is rejected the census is never called and the cache is
    never materialised.

    Supports ``bool()``, ``len()``, iteration, and integer indexing so
    existing consumers can treat it exactly like the plain list it wraps.
    Call :meth:`release` once the last consumer has finished so the dicts are
    freed before heavy downstream work starts.
    """
    __slots__ = ("_file_bytes", "_data")

    def __init__(self, file_bytes: bytes) -> None:
        self._file_bytes: Optional[bytes] = file_bytes
        self._data: Optional[list] = None

    def _ensure(self) -> list:
        if self._data is None:
            if self._file_bytes is None:
                return []
            self._data = _pdf_ingestion.build_page_dict_cache(self._file_bytes)
        return self._data

    def __bool__(self) -> bool:
        # Truthy as long as the holder hasn't been released so that
        # ``if _page_dict_cache:`` guards in consumers pass correctly.
        return self._file_bytes is not None

    def __len__(self) -> int:
        return len(self._ensure())

    def __iter__(self):
        return iter(self._ensure())

    def __getitem__(self, index: int):
        return self._ensure()[index]

    def release(self) -> None:
        """Drop the cache data and the reference to file_bytes."""
        self._data = None
        self._file_bytes = None


def _pdf_scan_page_indices(file_bytes, *, include_ocr_overlay=True,
                           _page_dict_cache=None):
    """扫描页：带图片且没有文字，或文字是盖在扫描图上的隐形 OCR 层。

    Pass ``_page_dict_cache`` (from
    :func:`folith.pdf_ingestion.build_page_dict_cache`) to reuse
    already-parsed page dicts and avoid a redundant ``fitz.open`` call.
    """
    if _page_dict_cache:
        result = []
        for i, (page_dict, w, h, has_images, plain_text) in enumerate(_page_dict_cache):
            if has_images and (
                not plain_text.strip()
                or (include_ocr_overlay
                    and _pdf_ingestion._page_is_ocr_overlay(page_dict))
            ):
                result.append(i)
        return len(_page_dict_cache), result
    with _lazy("fitz").open(stream=file_bytes, filetype="pdf") as pdf:
        return len(pdf), [
            i for i, p in enumerate(pdf)
            if p.get_images() and (
                not p.get_text().strip()
                or (include_ocr_overlay
                    and _pdf_ingestion._page_is_ocr_overlay(
                        _pdf_ingestion.page_text_dict(p))))]


def extract_document_paragraphs_with_report(filename, file_bytes, *,
                                            ocr_max_pages=3, on_progress=None,
                                            profiler=None, checkpoint_dir=None,
                                            ocr_workers=None, ocr_queue_size=None,
                                            cancel_check=None,
                                            profile_cache_dir=None,
                                            ocr_language=None, ocr_dpi=None,
                                            ocr_psm=None, ocr_mode=None, ocr_backend=None,
                                            ocr_paddle_model=None, ocr_online_config=None,
                                            source_language=None,
                                            understanding_provider=None, spatial_engine=None):
    """Extract paragraphs together with an import-scope report.

    Returns ``(paragraphs, warnings, report)``.  The report is what makes the
    import honest: it states how much text was read, which parts of the
    document were *not* included in translation, and that the export is a
    regenerated translation document rather than a format-faithful round trip.

    ``ocr_language`` / ``ocr_dpi`` / ``ocr_psm`` are the user's OCR
    configuration; they are forwarded to the OCR stage and recorded in the
    extraction report.

    ``ocr_mode`` (``auto`` / ``force`` / ``off``) and ``source_language``
    implement the ingestion contract: a PDF text layer is used only when the
    quality gate accepts it, ``force`` always OCRs, and ``off`` never does.  The
    declared source language feeds the gate; it is never used to re-detect or
    override the user's language.
    """
    resolved_ocr_mode = normalize_ocr_mode(ocr_mode)
    warnings = []
    paragraphs = []
    unsupported = []
    facts = {}
    ocr_used = False
    text_layer_report = {}
    ocr_trigger = ""
    _pdf_layouts = None  # set during text-layer extraction; reused by native_pdf_document
    name = (filename or "").lower()
    try:
        if name.endswith(".pdf"):
            classify_stage = profiler.start_stage(
                "pdf_classify", concurrency=1, metadata={"backend": "PyMuPDF"}
            ) if profiler is not None else None
            facts = _pdf_extraction_facts(file_bytes)
            if classify_stage is not None:
                classify_stage.record["item_count"] = int(facts.get("pages") or 0)
                classify_stage.record["page_count"] = int(facts.get("pages") or 0)
                classify_stage.finish(
                    status="completed", text_pages=int(facts.get("text_pages") or 0),
                    empty_pages=int(facts.get("empty_pages") or 0),
                )
            # Lazy cache: per-page text dicts built on first consumer access.
            # For PDFs whose text layer is rejected the census is never called
            # and the cache is never materialised, so scanned / rejected-layer
            # PDFs pay zero extra parsing cost.
            _pdf_page_cache = _LazyPDFPageCache(file_bytes)
            # Text existence is not text quality: judge the layer before
            # trusting it, and let the user's ocr_mode override the verdict.
            text_layer_report = _text_layer_quality.assess_pdf_text_layer(
                file_bytes, source_language=source_language, max_pages=3,
                _page_dict_cache=_pdf_page_cache)
            # Sampling is deliberately shallow (first/middle/last).  If those
            # pages are empty but the document does have text pages elsewhere,
            # the layer is partial, not absent — do not silently force OCR on a
            # real digital document because its first/last page happens to be a
            # cover.
            if (text_layer_report.get("status") == "absent"
                    and int(facts.get("text_pages") or 0) > 0):
                text_layer_report = {
                    **text_layer_report, "status": "uncertain",
                    "reasons": [*(text_layer_report.get("reasons") or []),
                                "text_layer_partial_sampling"],
                }
            use_text_layer, ocr_trigger, mode_warning = _text_layer_decision(
                text_layer_report, resolved_ocr_mode)
            if mode_warning:
                warnings.append(mode_warning)
            layout_stage = profiler.start_stage(
                "layout_recovery", concurrency=1,
                metadata={"backend": "PyMuPDF", "page_count": facts.get("pages"),
                          "ocr_mode": resolved_ocr_mode,
                          "text_layer_quality": text_layer_report.get("status")},
            ) if profiler is not None else None
            # Computed lazily; stored so native_pdf_document can reuse it.
            _pdf_layouts = None
            if use_text_layer:
                # extract_pdf_paragraphs stays the patchable entry point; inside
                # this call it records the layout it built so native_pdf_document
                # below does not parse the PDF a second time.
                share = {"data": file_bytes, "page_cache": _pdf_page_cache}
                share_token = _PDF_LAYOUT_SHARE.set(share)
                try:
                    paragraphs = [clean_xml_chars(p)
                                  for p in extract_pdf_paragraphs(file_bytes)]
                finally:
                    _PDF_LAYOUT_SHARE.reset(share_token)
                _pdf_layouts = share.get("layouts")
                if not paragraphs and resolved_ocr_mode != "off":
                    # The gate accepted the layer but extraction produced
                    # nothing usable; fall through to OCR instead of shipping an
                    # empty document.
                    use_text_layer = False
                    ocr_trigger = "text_layer_empty_after_extraction"
                    _pdf_layouts = None  # discard layout; not needed for OCR path
            if layout_stage is not None:
                layout_stage.record["item_count"] = len(paragraphs)
                layout_stage.record["page_count"] = int(facts.get("pages") or 0)
                layout_stage.finish(status="completed")
            ocr_details = {}
            visual_indices = []
            vlm_available = (understanding_provider is not None
                             or ocr_backend is None
                             or _ocr_backends.normalize_backend(ocr_backend) == "online")
            if use_text_layer and resolved_ocr_mode != "off":
                # 扫描页：没有文字的图片页，或者整页图片上盖着一层隐形 OCR 文字
                # 的页（扫描仪 / Internet Archive / OCRmyPDF 自带的识别结果）。
                # 后者的文字是别人的 OCR，不是原生文本：同样交给视觉理解。
                page_count, visual_indices = _pdf_scan_page_indices(
                    file_bytes, include_ocr_overlay=vlm_available,
                    _page_dict_cache=_pdf_page_cache)
                if visual_indices and len(visual_indices) == page_count:
                    # 整本都是扫描件：走纯视觉路径，不再保留第三方 OCR 文本。
                    visual_indices = []
                    use_text_layer = False
                    ocr_trigger = "scanned_ocr_overlay"
                    warnings.append("PDF 的文字是扫描图上的隐形 OCR 层，已改用视觉理解识别全文。")
            # Release the page-dict cache: all consumers (census, extract_layout_blocks,
            # _pdf_scan_page_indices) have finished.  Dropping the reference now keeps
            # peak RSS low during the remaining heavy work (VLM / OCR / document_ir).
            _pdf_page_cache.release()
            _pdf_page_cache = None
            if (not use_text_layer or visual_indices) and vlm_available:
                from folith.document_understanding import understand_visual_pdf, understand_mixed_pdf
                understanding_provider, spatial_engine = _vlm_runtime(
                    understanding_provider, spatial_engine,
                    ocr_online_config=ocr_online_config, cancel_check=cancel_check,
                    source_language=source_language, ocr_language=ocr_language,
                    ocr_psm=ocr_psm)
                understand = understand_mixed_pdf if visual_indices else understand_visual_pdf
                args = (filename, file_bytes, visual_indices, understanding_provider) if visual_indices else (filename, file_bytes, understanding_provider)
                paragraphs, document = understand(
                    *args, spatial_engine=spatial_engine, max_pages=ocr_max_pages, dpi=150,
                    on_progress=on_progress, cancel_check=cancel_check, checkpoint_dir=checkpoint_dir)
                report = _build_extraction_report(filename, paragraphs, facts=facts, warnings=warnings)
                report.update({"semantic_source":"mixed" if visual_indices else "vlm", "document_ir":document,
                               "ocr_used":False, "ocr_mode":resolved_ocr_mode,
                               "ocr_trigger":ocr_trigger, "pdf_text_layer_quality":text_layer_report.get("status"),
                               # The routing decision must be explainable in the
                               # same shape as the native path: this branch is
                               # exactly where a rejected layer ends up.
                               "pdf_text_layer_quality_score":text_layer_report.get("score"),
                               "pdf_text_layer_rejection_reasons":list(text_layer_report.get("reasons") or []),
                               "pdf_text_layer_evidence":text_layer_report.get("evidence") or {},
                               "page_diagnostics":document["provenance"]["page_diagnostics"]})
                if (ocr_max_pages is not None and len(document["provenance"]["page_diagnostics"])
                        < (len(visual_indices) if visual_indices else len(document["pages"]))):
                    report["status"] = "partial"
                return paragraphs, warnings, report
            if not use_text_layer:
                scope = "全文" if ocr_max_pages is None else "前/中/后代表页"
                if ocr_trigger == "ocr_mode_force":
                    warnings.append(f"已按「强制 OCR」忽略文本层，正在 OCR {scope}…")
                elif ocr_trigger == "text_layer_quality_rejected":
                    warnings.append(
                        f"PDF 文本层质量检测未通过（{'、'.join(text_layer_report.get('reasons') or []) or 'quality'}），"
                        f"正在改用 OCR {scope}…")
                else:
                    warnings.append(f"PDF 无可用文本层，正在自动 OCR {scope}…")
                ocr_fn = _ocr_pdf_text_with_warnings
                ocr_kwargs = {
                    "max_pages": ocr_max_pages,
                    "on_progress": on_progress,
                }
                supports_kwargs = False
                try:
                    parameters = inspect.signature(ocr_fn).parameters
                    supports_kwargs = any(
                        parameter.kind == inspect.Parameter.VAR_KEYWORD
                        for parameter in parameters.values()
                    )
                    optional_ocr_kwargs = {
                        "workers": ocr_workers,
                        "queue_size": ocr_queue_size,
                        "checkpoint_dir": checkpoint_dir,
                        "cancel_check": cancel_check,
                        "profiler": profiler,
                        "return_details": True,
                        "profile_cache_dir": profile_cache_dir,
                        "ocr_language": ocr_language,
                        "dpi": ocr_dpi,
                        "ocr_psm": ocr_psm,
                        "backend": ocr_backend,
                        "paddle_model": ocr_paddle_model,
                        "online_config": ocr_online_config,
                    }
                    for key, value in optional_ocr_kwargs.items():
                        if supports_kwargs or key in parameters:
                            ocr_kwargs[key] = value
                except (TypeError, ValueError):
                    optional_ocr_kwargs = {}
                ocr_result = ocr_fn(file_bytes, **ocr_kwargs)
                if isinstance(ocr_result, tuple) and len(ocr_result) >= 3:
                    ocr_text, ocr_warnings, ocr_details = ocr_result[:3]
                else:
                    ocr_text, ocr_warnings = ocr_result
                warnings.extend(ocr_warnings)
                paragraphs = _ocr_text_to_paragraphs(
                    ocr_text,
                    direction=str((ocr_details or {}).get("ocr_text_direction")
                                  or "ltr"))
                ocr_used = True
                if not paragraphs:
                    # A blocking OCR error (missing language pack, no engine,
                    # unreadable pages) already carries the precise reason; a
                    # generic follow-up would become the surfaced message and
                    # hide it from the user.
                    if not (ocr_details or {}).get("ocr_error"):
                        warnings.append(
                            "OCR 未生成可用段落；请安装语言包或手动选择风格")
            unsupported = _pdf_ingestion.readable_omissions(_pdf_layouts or [], paragraphs)
            warnings.extend(f"{item['detail']}" for item in unsupported)
            images = int(facts.get("images") or 0)
            if images:
                unsupported.append({
                    "kind": "image", "label": "图片", "count": images,
                    "detail": f"{images} 张图片里的文字不在文本层内，不参与翻译",
                    "sample": ""})
            empty_pages = int(facts.get("empty_pages") or 0)
            if empty_pages and not ocr_used:
                unsupported.append({
                    "kind": "page", "label": "无文本层页面",
                    "count": empty_pages,
                    "detail": f"{empty_pages} 页没有文本层（可能是扫描图），"
                              "其内容未进入翻译",
                    "sample": ""})
                warnings.append(
                    f"{empty_pages} 页没有文本层；如需翻译请重新导入并允许 OCR。")
        elif name.endswith(".docx"):
            from folith.docx_roundtrip import inspect_docx_package, TrackChangesPendingError
            try:
                inspect_docx_package(file_bytes)
            except TrackChangesPendingError as exc:
                raise ValueError(str(exc)) from exc
            doc_word = _lazy("Document")(io.BytesIO(file_bytes))
            for p in doc_word.paragraphs:
                for sub_p in re.split(r"\n+", clean_xml_chars(p.text)):
                    t = sub_p.strip()
                    if len(t) > 1 and not _ORNAMENT_RE.match(t):
                        paragraphs.append(t)
            unsupported = _docx_unsupported_parts(doc_word)
        elif name.endswith((".epub", ".txt", ".md", ".markdown")):
            from folith.text_import import extract_text_source
            paragraphs, unsupported, facts = extract_text_source(filename, file_bytes)
            paragraphs = [clean_xml_chars(item) for item in paragraphs]
        else:
            warnings.append("不支持的文档格式，无法自动画像")
    except Exception as exc:  # noqa: BLE001
        if "任务已请求取消" in str(exc):
            raise
        reason = (f"无法读取 {Path(name).suffix.lstrip('.').upper()}：{exc}"
                  if name.endswith((".epub", ".txt", ".md", ".markdown"))
                  else friendly_extraction_reason(exc))
        warnings.append(f"预提取失败：{reason}")
        facts["extraction_error"] = reason
        if hasattr(exc, "diagnostics"):
            facts["understanding_failure"] = exc.diagnostics
    report = _build_extraction_report(
        filename, paragraphs, ocr_used=ocr_used, unsupported=unsupported,
        facts=facts, warnings=warnings,
        excluded_blocks=(_pdf_ingestion.excluded_text_blocks(_pdf_layouts)
                         if _pdf_layouts and not ocr_used else None))
    if name.endswith(".epub"):
        report["extracted"]["chapters"] = facts.get("chapters", 0)
        report["notes"].append("按 EPUB 主阅读顺序提取正文；目录及未列入主阅读顺序的资源不纳入翻译。")
    if facts.get("extraction_error"):
        report["status"] = "failed"
        report["error"] = facts["extraction_error"]
        if facts.get("understanding_failure"):
            report["page_diagnostics"] = [facts["understanding_failure"]]
    # Why did this document (not) go through OCR?  Recorded as durable evidence
    # so the UI, the audit trail and the benchmark can all answer it.
    report["pdf_text_layer_present"] = bool(
        (text_layer_report.get("evidence") or {}).get("pages_with_text"))
    report["pdf_text_layer_quality"] = text_layer_report.get("status")
    report["pdf_text_layer_quality_score"] = text_layer_report.get("score")
    report["pdf_text_layer_rejection_reasons"] = list(
        text_layer_report.get("reasons") or [])
    report["pdf_text_layer_evidence"] = text_layer_report.get("evidence") or {}
    report["ocr_mode"] = resolved_ocr_mode
    report["ocr_trigger"] = ocr_trigger or (
        "ocr_used" if ocr_used else "text_layer_accepted")
    report["ocr_used"] = bool(ocr_used)
    if ocr_used:
        report["ocr"] = dict(ocr_details or {})
        report["ocr"]["paragraph_count"] = len(paragraphs)
        report["ocr"]["paragraph_confidences"] = list(
            report["ocr"].get("paragraph_confidences") or []
        )
    if name.endswith(".pdf") and not ocr_used and paragraphs and facts.get("pages"):
        from folith.document_understanding import native_pdf_document
        # Pass pre-computed layouts (set during text-layer extraction above)
        # to avoid a second full-document parse inside native_pdf_document.
        report["document_ir"] = native_pdf_document(
            filename, file_bytes, paragraphs,
            layouts=_pdf_layouts)
        report["semantic_source"] = "native_pdf"
    return paragraphs, warnings, report


def _apply_source_segmentation(state, cleaned_paragraphs, *, mode=None, cleanup_meta=None):
    """Persist paragraph structure and replace only the translation units."""
    source_paragraphs = [str(item or "").strip() for item in cleaned_paragraphs]
    segments, metadata = segment_source_paragraphs(
        source_paragraphs, state=state, mode=mode)
    previous_segmentation = state.get("segmentation") or {}
    if isinstance(previous_segmentation, dict) and previous_segmentation.get("locked"):
        metadata["locked"] = True
    state["source_paragraphs"] = list(source_paragraphs)
    state["segmentation"] = metadata
    from folith.document_ir import segment_spans
    document = (state.get("extraction_report") or {}).get("document_ir")
    if document:
        spans = segment_spans(
            document, source_paragraphs, segments, metadata,
            output_input_indices=(cleanup_meta or {}).get("output_input_indices"),
        )
        state["segment_source_spans"] = spans
        from folith.document_ir import segment_marks
        state["segment_source_marks"] = segment_marks(document, spans, segments)
    else:
        state.pop("segment_source_spans", None)
        state.pop("segment_source_marks", None)
    return segments, metadata



# Extraction provenances that produce trusted semantic blocks rather than rough
# OCR.  Note that in `mixed` only the scanned pages were read by the VLM: the
# native pages keep their text layer, whose line breaks are repaired by source
# cleanup (see ``cleanup_constraints``).
_VLM_SEMANTIC_SOURCES = frozenset({"vlm", "mixed"})



def _audit_source_quality_for_state(state, *, apply_admissions=True):
    paragraphs = (state or {}).get("paras") or []
    if not _source_quality_gate_enabled(state):
        semantic_source = ((state or {}).get("extraction_report") or {}).get(
            "semantic_source")
        return {
            "version": _source_quality.VERSION,
            "status": "disabled",
            "reason": ("vlm_semantic_source"
                       if semantic_source in _VLM_SEMANTIC_SOURCES
                       else "not_pdf_source"),
            "checked_count": len(paragraphs),
            "flagged_count": 0,
            "flags": [],
            "clusters": [],
        }
    report = _filter_confirmed_source_quality(
        audit_source_quality(paragraphs), state, paragraphs)

    # Also audit the pre-cleanup PDF rows. A cleanup join can turn many short,
    # obviously suspect OCR fragments into one long string which no longer
    # matches the short-fragment rules. Preserve those findings through the
    # cleanup output map and paragraph-to-segment ranges.
    raw_paragraphs = (state or {}).get("source_paras") or []
    cleanup = (state or {}).get("source_cleanup") or {}
    segmentation = (state or {}).get("segmentation") or {}
    output_inputs = cleanup.get("output_input_indices")
    paragraph_ranges = segmentation.get("paragraph_ranges") or []
    if not raw_paragraphs or not paragraph_ranges:
        return (_apply_source_quality_admissions(state, report)
                if apply_admissions else report)
    if not isinstance(output_inputs, list):
        # Safe for old jobs only when the stored raw and cleaned paragraph
        # arrays still have a direct one-to-one relationship.
        if len(raw_paragraphs) == len((state or {}).get("source_paragraphs") or []):
            output_inputs = [[index] for index in range(len(raw_paragraphs))]
        else:
            return (_apply_source_quality_admissions(state, report)
                    if apply_admissions else report)

    segments_by_paragraph = {}
    for row in paragraph_ranges:
        if not isinstance(row, dict):
            continue
        paragraph_index = row.get("paragraph_index")
        start, end = row.get("start"), row.get("end")
        if (isinstance(paragraph_index, int) and isinstance(start, int)
                and isinstance(end, int) and 0 <= start <= end <= len(paragraphs)):
            segments_by_paragraph[paragraph_index] = list(range(start, end))

    existing = {
        int(flag.get("segment_index")): flag
        for flag in report.get("flags") or []
        if isinstance(flag, dict) and isinstance(flag.get("segment_index"), int)
    }
    raw_report = audit_source_quality(raw_paragraphs)
    outputs_by_raw = {}
    for output_index, source_indices in enumerate(output_inputs):
        if isinstance(source_indices, list):
            for source_index in dict.fromkeys(
                    item for item in source_indices if isinstance(item, int)):
                outputs_by_raw.setdefault(source_index, []).append(output_index)
    lineage_flags = []
    for raw_flag in raw_report.get("flags") or []:
        raw_index = raw_flag.get("segment_index")
        if not isinstance(raw_index, int):
            continue
        output_indices = outputs_by_raw.get(raw_index, [])
        affected = [
            segment_index
            for output_index in output_indices
            for segment_index in segments_by_paragraph.get(output_index, [])
        ]
        if not affected:
            continue
        raw_text = str(raw_flag.get("text") or "").strip()
        cleaned_paragraphs = (state or {}).get("source_paragraphs") or []
        excused = False
        for output_index in output_indices:
            cleaned_p = ""
            if output_index < len(cleaned_paragraphs):
                cleaned_p = str(cleaned_paragraphs[output_index] or "")
            if not cleaned_p:
                segment_indexes = segments_by_paragraph.get(output_index, [])
                row = next((item for item in paragraph_ranges
                            if isinstance(item, dict)
                            and item.get("paragraph_index") == output_index), None)
                separators = (row or {}).get("separators")
                if separators:
                    # Exact reconstruction from the recorded boundary
                    # separators; the old " ".join() guess silently rewrote
                    # the paragraph whenever the original spacing differed.
                    cleaned_p = _segmentation.reconstruct_source_paragraph(
                        [str(paragraphs[si] or "") for si in segment_indexes],
                        list(separators))
                else:
                    cleaned_p = " ".join(
                        str(paragraphs[si] or "") for si in segment_indexes)

            if _source_quality.is_integrated_numeric_fragment(raw_text, cleaned_p):
                excused = True
                break

            previous_is_mapped = raw_index > 0 and (raw_index - 1 in output_inputs[output_index])
            if previous_is_mapped and _source_quality.is_integrated_line_continuation(
                    raw_text, raw_paragraphs[raw_index - 1], cleaned_p):
                excused = True
                break

            raw_reasons_set = set(raw_flag.get("reasons") or [])
            if (raw_reasons_set <= {"含未配对的闭合括号", "小写开头的疑似残片或 OCR 杂质", "与相邻可疑片段形成连续异常", "小写且未闭合的短片段"}
                    and not _source_quality._has_unmatched_bracket(cleaned_p)
                    and not _source_quality._reasons(cleaned_p)
                    and raw_text and raw_text.casefold() in cleaned_p.casefold()):
                excused = True
                break

            if (len(cleaned_p) >= 50
                    and re.search(r"[.!?。！？]$", cleaned_p)
                    and not _source_quality._has_unmatched_bracket(cleaned_p)
                    and not _source_quality._reasons(cleaned_p)
                    and raw_text and raw_text.casefold() in cleaned_p.casefold()
                    and (raw_index == 0 or (raw_index - 1) not in output_inputs[output_index]
                         or not re.search(r"[.!?。！？]$", raw_paragraphs[raw_index - 1]))
                    and not (raw_reasons_set & {
                        "孤立数字行，疑似页码或批注", "含未配对的闭合括号",
                        "短片段含异常空格连字符", "孤立字母数字杂质",
                    })):
                excused = True
                break


        if excused:
            continue

        exact = [index for index in affected
                 if raw_text and raw_text.casefold() in
                 str(paragraphs[index] or "").casefold()]
        target_segments = exact if exact else affected
        for segment_index in target_segments:
            if _source_quality.is_integrated_numeric_fragment(
                    raw_text, str(paragraphs[segment_index] or "")):
                continue
            previous_is_mapped = raw_index > 0 and any(
                raw_index - 1 in output_inputs[output_index]
                and segment_index in segments_by_paragraph.get(output_index, [])
                for output_index in output_indices)
            if previous_is_mapped and _source_quality.is_integrated_line_continuation(
                    raw_text, raw_paragraphs[raw_index - 1],
                    str(paragraphs[segment_index] or "")):
                continue
            current = existing.get(segment_index)
            if current is None:
                current = {
                    "segment_index": segment_index,
                    "text": str(paragraphs[segment_index] or ""),
                    "reasons": [],
                    "severity": "blocking",
                    "adjacent_flagged_segments": 1,
                }
                existing[segment_index] = current
                report.setdefault("flags", []).append(current)
            reasons = current.setdefault("reasons", [])
            for reason in raw_flag.get("reasons") or []:
                note = f"清洗前片段「{raw_text[:80]}」：{reason}"
                if note not in reasons:
                    reasons.append(note)
            source_indices = current.setdefault("source_input_indices", [])
            if raw_index not in source_indices:
                source_indices.append(raw_index)
            lineage_flags.append({
                "segment_index": segment_index,
                "source_input_index": raw_index,
                "text": raw_text,
                "reasons": list(raw_flag.get("reasons") or []),
            })
    report["flags"].sort(key=lambda item: int(item.get("segment_index", -1)))
    report["flagged_count"] = len(report["flags"])
    if report["flags"]:
        report["status"] = "blocked"
    report["source_lineage_flags"] = lineage_flags
    report = _filter_confirmed_source_quality(report, state, paragraphs)
    if apply_admissions:
        report = _apply_source_quality_admissions(state, report)
    return report



def call_llm(provider, api_key, model, system_prompt, user_prompt,
             temperature=0.1, base_url=None, response_format=None,
             reasoning_effort=None, reasoning_mode=None, max_attempts=None):
    """底层大模型统一路由（超时 150 秒，模型可配置）。

    支持官方接口与 OpenAI /chat/completions 兼容中转站：
    base_url 显式传入 > 提供商默认 base_url > 会话线程级自定义中转地址。

    传输层 client 按 provider / base_url / proxy 模式 / 超时配置复用
    （见 :mod:`folith.llm_transport`），不再每个请求重建连接池；
    API Key 只以不可逆指纹参与复用键，不进入日志、cache key 明文或性能产物。
    运行时遥测走可合并通道，见 :func:`_runtime_telemetry_request_started`。
    """
    _annotation_fail_stop_check()
    cfg = PROVIDERS.get(provider)
    if not cfg:
        return ""
    runtime_job_id = _runtime_worker_job_id()
    if runtime_job_id:
        _runtime_pause_checkpoint(runtime_job_id)
        if _runtime_cancel_requested(runtime_job_id):
            raise RuntimeError("任务已请求取消")
        _runtime_telemetry_request_started(
            runtime_job_id,
            purpose=_current_llm_purpose(),
            operation_id=_current_llm_operation_id(),
        )
    _llm_started = time.perf_counter()
    _request_run = trace.get_active_run(runtime_job_id)
    if _request_run:
        _request_run.begin_model_request(
            provider, model, role=_usage.CURRENT_ROLE.get(),
            operation_id=_current_llm_operation_id(),
            purpose=_current_llm_purpose(),
            batch_id=getattr(_LLM_CTX, "batch_id", None),
            prompt_cost=getattr(_LLM_CTX, "prompt_cost", None),
            system_chars=len(system_prompt or ""),
            user_chars=len(user_prompt or ""),
            segment_count=(getattr(_LLM_CTX, "prompt_cost", None) or {}).get(
                "segment_count", getattr(_LLM_CTX, "input_segments", None)),
        )
    try:
        _annotation_fail_stop_check()
        result = _call_llm_transport(
            cfg, provider, api_key, model, system_prompt, user_prompt,
            temperature=temperature, base_url=base_url,
            response_format=response_format, reasoning_effort=reasoning_effort,
            reasoning_mode=reasoning_mode,
            runtime_job_id=runtime_job_id, started_at=_llm_started,
            **({"max_attempts": max_attempts} if max_attempts is not None else {}))
    except BaseException as exc:
        if not isinstance(exc, _workflow_errors.AnnotationStagingError):
            try:
                _workflow_errors.raise_if_fatal(exc, runtime_job_id)
            except _workflow_errors.WorkflowStopped as stopped:
                exc = stopped
        _llm_dur = time.perf_counter() - _llm_started
        _record_llm_thread_stats(_llm_dur, failed=True)
        # CX-11 §1：模型异常只留结构化诊断（状态码/错误类/请求 ID），原始回包文本不落盘。
        detail = provider_error_detail(exc, stage="model_request", known_secrets=(str(api_key or ""),))
        run = trace.get_active_run(runtime_job_id)
        if run:
            run.record_model_call(
                provider=provider, model=model, duration_s=_llm_dur,
                input_chars=len(system_prompt or "") + len(user_prompt or ""),
                status="error", error_type=type(exc).__name__,
                metadata={"usage_available": False},
            )
            run.record_error(
                stage="model_request", operation=model,
                error_type=type(exc).__name__,
                message=detail,
            )
        if runtime_job_id:
            # 失败必须立即持久化：既让 UI 不再停在"等待模型"，也保证崩溃恢复
            # 看到的是真实结果而不是一个永远不会结束的在途请求。
            _runtime_telemetry_request_failed(
                runtime_job_id, error=detail,
                purpose=_current_llm_purpose(),
                operation_id=_current_llm_operation_id(),
            )
        raise exc
    finally:
        if _request_run:
            _request_run.end_model_request()
    _record_llm_thread_stats(time.perf_counter() - _llm_started, failed=False)
    if runtime_job_id:
        _runtime_telemetry_request_finished(
            runtime_job_id,
            purpose=_current_llm_purpose(),
            operation_id=_current_llm_operation_id(),
            reasoning_level=_reasoning_catalog.level_record(
                provider, model,
                mode=_resolve_reasoning_mode(reasoning_mode),
                effort=_reasoning_catalog.resolve_effort(
                    provider, model, reasoning_effort,
                    getattr(_LLM_CTX, "reasoning_effort", None))),
        )
        if _runtime_cancel_requested(runtime_job_id):
            raise RuntimeError("任务已请求取消")
    return result



def _acquire_openai_compat_client(cfg, provider, api_key, base_url=None):
    """取一个池化的 OpenAI 兼容 client，返回 (resolved_base, client)。

    正式翻译请求、连接测试和「测试视觉」共用这一条获取路径（代理例外、
    连接池、跟踪钩子都一致），不会出现「测试能连、正式请求连不上」的分叉。
    """
    kwargs = {"api_key": api_key, "timeout": _llm_transport.OPENAI_TIMEOUT,
              "max_retries": _llm_transport.OPENAI_MAX_RETRIES}
    if provider == "Local Gateway" and not api_key:
        from openai import Omit
        # Some SDK versions require a nonempty constructor key. Omit the
        # resulting header so unauthenticated gateways receive no credential.
        kwargs["api_key"] = "local-gateway"
        kwargs["default_headers"] = {"Authorization": Omit()}
    resolved_base = resolve_openai_base_url(provider, base_url)
    from folith import privacy_mode as _privacy_mode
    _privacy_mode.guard_url(resolved_base, purpose=_current_llm_operation_id() or "llm")
    if resolved_base:
        kwargs["base_url"] = resolved_base
    proxy_bypass = _llm_transport.proxy_bypass_for(cfg.get("proxy_bypass"), resolved_base)

    def _build_openai_client():
        build_kwargs = dict(kwargs)
        # Keep SDK defaults on the ordinary route and the existing bypass
        # transport on the proxy-free route; hooks never inspect bodies/headers.
        client_type = httpx.Client if proxy_bypass else _lazy("DefaultHttpxClient")
        client_kwargs = {"timeout": _llm_transport.OPENAI_TIMEOUT,
                         "event_hooks": _privacy_mode.merge_httpx_hooks(
                             {"request": [_trace_http_request, _privacy_mode.record_model_request],
                              "response": [_trace_http_response]},
                             purpose="llm")}
        if proxy_bypass:
            client_kwargs["trust_env"] = False
        bypass_client = client_type(**client_kwargs)
        build_kwargs["http_client"] = bypass_client
        try:
            return _lazy("OpenAI")(**build_kwargs)
        except BaseException:
            if bypass_client is not None:
                bypass_client.close()
            raise

    client = _llm_transport.get_registry().acquire(
        _llm_transport.build_openai_identity(
            provider=provider, base_url=resolved_base, proxy_bypass=proxy_bypass,
            api_key=api_key),
        _build_openai_client)
    return resolved_base, client


def _request_cancel_check(job_id):
    """Cancel probe for one in-flight request: a cancel gives the request up at once."""
    return (lambda: _runtime_cancel_requested(job_id)) if job_id else None


def _call_llm_transport(cfg, provider, api_key, model, system_prompt, user_prompt,
                        *, temperature=0.1, base_url=None, response_format=None,
                        reasoning_effort=None, reasoning_mode=None,
                        runtime_job_id=None, started_at=None, max_attempts=None):
    """Perform one provider request on a pooled transport client."""
    if cfg["kind"] == "gemini":
        from folith import privacy_mode as _privacy_mode
        _gemini_url = _privacy_mode.GEMINI_API_BASE_URL
        _privacy_mode.guard_url(_gemini_url, purpose=_current_llm_operation_id() or "llm")
        def _build_gemini_client():
            try:
                return _lazy("genai").Client(
                    api_key=api_key,
                    http_options=_lazy("genai").types.HttpOptions(
                        timeout=_llm_transport.GEMINI_TIMEOUT_MS,
                        client_args={"event_hooks": _privacy_mode.merge_httpx_hooks(
                            {"request": [_privacy_mode.record_model_request]}, purpose="llm")}))
            except (AttributeError, TypeError):
                return _lazy("genai").Client(api_key=api_key)

        client = _llm_transport.get_registry().acquire(
            _llm_transport.build_gemini_identity(provider=provider, api_key=api_key),
            _build_gemini_client)
        config_kwargs = {"temperature": temperature, "system_instruction": system_prompt}
        if max_attempts is not None:
            config_kwargs["http_options"] = _lazy("genai").types.HttpOptions(
                retry_options=_lazy("genai").types.HttpRetryOptions(attempts=max_attempts))
        if response_format and cfg.get("capabilities", {}).get("supports_response_format"):
            config_kwargs["response_mime_type"] = "application/json"
        from folith.engine import translation_retry_helpers as _retry_helpers
        _retry_helpers.apply_gemini_thinking_config(
            config_kwargs, _lazy("genai").types,
            reasoning_effort=reasoning_effort, reasoning_mode=reasoning_mode)
        try:
            res = _request_control.call_cancellable(
                lambda: client.models.generate_content(
                    model=model,
                    contents=user_prompt,
                    config=_lazy("genai").types.GenerateContentConfig(**config_kwargs),
                ), _request_cancel_check(runtime_job_id))
            out_text = _llm_transport.gemini_response_text(res)
            usage = getattr(res, "usage_metadata", None)
            run = trace.get_active_run(runtime_job_id)
            if run and started_at is not None:
                run.record_model_call(
                    provider=provider,
                    model=model,
                    duration_s=time.perf_counter() - started_at,
                    request_id=getattr(res, "request_id", None),
                    input_chars=len(system_prompt or "") + len(user_prompt or ""),
                    output_chars=len(out_text),
                    prompt_tokens=getattr(usage, "prompt_token_count", None),
                    completion_tokens=getattr(usage, "candidates_token_count", None),
                    cached_tokens=getattr(usage, "cached_content_token_count", None),
                    total_tokens=getattr(usage, "total_token_count", None),
                    # Gemini reports thinking tokens separately; None if absent.
                    reasoning_tokens=getattr(usage, "thoughts_token_count", None),
                    ttft_s=None,
                    metadata={"usage_available": usage is not None},
                )
        finally:
            if not _llm_transport.client_pool_enabled():
                # Escape hatch: without a pool nobody owns the client, so this
                # request must release it instead of leaking one per call.
                _llm_transport.close_client(client)
        return _usage.capture_provider_usage(out_text, usage)

    # OpenAI 官方与所有 OpenAI 兼容接口共用 SDK 路由
    resolved_base, client = _acquire_openai_compat_client(cfg, provider, api_key, base_url)
    if max_attempts is not None:
        client = client.with_options(max_retries=max(0, int(max_attempts) - 1))
    resolved_reasoning = _reasoning_catalog.resolve_effort(
        provider, model, reasoning_effort, getattr(_LLM_CTX, "reasoning_effort", None))
    resolved_reasoning_mode = _resolve_reasoning_mode(reasoning_mode)
    request = {
        "model": model,
        "messages": [{"role": "system", "content": system_prompt},
                     {"role": "user", "content": user_prompt}],
    }
    # The verified reasoning controls are data in reasoning_catalog; applying
    # a chosen level to the wire request happens there, not in these branches.
    _reasoning_catalog.apply_to_request(
        request, provider, model,
        effort=resolved_reasoning, mode=resolved_reasoning_mode, temperature=temperature)
    if response_format and cfg.get("capabilities", {}).get(
            "supports_response_format"):
        request["response_format"] = response_format
    elif response_format and provider == "Local Gateway":
        raise ValueError("Local Gateway does not advertise structured-output support")
    if provider == "OpenCode Go":
        session_id = runtime_job_id or getattr(_LLM_CTX, "opencode_session", None)
        if not session_id:
            session_id = str(uuid.uuid4())
            _LLM_CTX.opencode_session = session_id
        request["extra_headers"] = {
            "User-Agent": "Folith/0.9.1",
            "x-opencode-session": str(session_id),
        }
    if provider == "Local Gateway" and not api_key:
        # 本地网关不校验密钥：逐个请求显式省略 Authorization，而不是编一个假 key。
        from openai import Omit
        request.setdefault("extra_headers", {})["Authorization"] = Omit()
    try:
        from folith import privacy_mode as _privacy_mode
        _privacy_mode.guard_url(resolved_base, purpose=_current_llm_operation_id() or "llm")
        res = _request_control.call_cancellable(
            lambda: client.chat.completions.create(**request),
            _request_cancel_check(runtime_job_id))
        out_text = _llm_transport.openai_response_text(res)
        usage = getattr(res, "usage", None)
        pt_details = getattr(usage, "prompt_tokens_details", None) if usage else None
        ct_details = getattr(usage, "completion_tokens_details", None) if usage else None
        message = res.choices[0].message
        reasoning_text = getattr(message, "reasoning_content", None)
        run = trace.get_active_run(runtime_job_id)
        if run and started_at is not None:
            run.record_model_call(
                provider=provider,
                model=model,
                duration_s=time.perf_counter() - started_at,
                request_id=getattr(res, "id", None),
                input_chars=len(system_prompt or "") + len(user_prompt or ""),
                output_chars=len(out_text),
                # Fields the provider did not return stay None (unknown), never 0.
                prompt_tokens=getattr(usage, "prompt_tokens", None),
                completion_tokens=getattr(usage, "completion_tokens", None),
                cached_tokens=getattr(pt_details, "cached_tokens", None),
                total_tokens=getattr(usage, "total_tokens", None),
                reasoning_tokens=getattr(ct_details, "reasoning_tokens", None),
                reasoning_chars=(len(reasoning_text) if isinstance(reasoning_text, str) else None),
                ttft_s=None,
                metadata={"usage_available": usage is not None,
                          **{_reasoning_catalog.LEVEL_FIELD: _reasoning_catalog.level_record(
                              provider, model,
                              mode=resolved_reasoning_mode, effort=resolved_reasoning)}},
            )
    finally:
        if not _llm_transport.client_pool_enabled():
            # Escape hatch: without a pool nobody owns the client, so this
            # request must release it instead of leaking one per call.
            _llm_transport.close_client(client)
    return _usage.capture_provider_usage(out_text, usage)


def _proxy_hint(provider, base_url, exc):
    """连不上且系统开着代理时，点明代理可能是原因（502 / 407 / 代理错误）。"""
    proxy = _llm_transport.system_proxy()
    text = f"{type(exc).__name__} {exc}"
    if not proxy or not any(mark in text for mark in ("502", "407", "Proxy", "proxy")):
        return ""
    try:
        resolved = resolve_openai_base_url(provider, base_url)
    except ValueError:
        resolved = base_url
    if _llm_transport.is_local_endpoint(resolved):
        return ""
    return (f"（检测到系统代理 {proxy}：如果模型服务可以直连，"
            "请把它的地址加入代理的例外列表，或者暂时关闭代理再试。）")


def test_provider(provider, api_key, model, base_url=None):
    """连通性测试：发送一个最小请求，返回 (ok, message)。"""
    t0 = time.time()
    try:
        out = call_llm(provider, api_key, model,
                       "你是连接测试助手。", "请只回复两个字：OK",
                       temperature=0.0, base_url=base_url)
    except Exception as exc:
        return False, provider_error_message(exc) + _proxy_hint(provider, base_url, exc)
    elapsed = time.time() - t0
    if not (out or "").strip():
        return False, "返回内容为空（请检查 API Key / 模型名 / 余额）"
    return True, f"响应「{(out or '').strip()[:24]}」· 耗时 {elapsed:.1f}s"



def _probe_image_png(size=16):
    """「测试视觉」用的极小 PNG：一张纯红色方块（程序生成，无素材依赖）。"""
    raw = b"".join(b"\x00" + b"\xff\x00\x00" * size for _ in range(size))

    def chunk(kind, data):
        return (struct.pack(">I", len(data)) + kind + data +
                struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))

    header = struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)  # 8-bit truecolor
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) +
            chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def test_provider_vision(provider, api_key, model, base_url=None):
    """「测试视觉」：给模型发一张极小的纯色方块图，验证它能否接收图像输入（#48）。

    这是一次**付费**请求，只允许用户点按钮触发，任何自动流程都不得调用。
    判断只依据这一次请求的真实反应：接口拒绝图像内容即不支持；模型说出方块
    的颜色才算通过；答非所问按「未验证通过」如实返回。不查、不猜任何内置
    模型清单。
    """
    cfg = PROVIDERS.get(provider)
    if not cfg or cfg.get("kind") not in ("openai", "openai_compat"):
        return False, "该服务商不是 OpenAI 兼容接口，应用不会通过它发送图像。"
    try:
        _resolved_base, client = _acquire_openai_compat_client(cfg, provider, api_key, base_url)
    except ValueError as exc:
        return False, str(exc)
    image_part = {"type": "image_url",
                  "image_url": {"url": "data:image/png;base64,"
                                       + base64.b64encode(_probe_image_png()).decode("ascii")}}
    t0 = time.time()
    try:
        response = client.chat.completions.create(
            model=model,
            messages=[{"role": "system", "content": "你是连接测试助手。"},
                      {"role": "user", "content": [
                          image_part,
                          {"type": "text", "text": "图里是一个纯色方块。它是什么颜色？只回答颜色名。"},
                      ]}])
    except Exception as exc:  # noqa: BLE001 - the user sees the reason
        return False, provider_error_message(exc, "图像输入测试失败") + _proxy_hint(provider, base_url, exc)
    elapsed = time.time() - t0
    choices = getattr(response, "choices", None) or []
    message = getattr(choices[0], "message", None) if choices else None
    reply = str(getattr(message, "content", None) or "").strip()
    if reply and any(word in reply.lower() for word in ("红", "red", "赤")):
        return True, f"支持图像输入：模型认出了图里的颜色（回复「{reply[:12]}」）· 耗时 {elapsed:.1f}s"
    if not reply:
        return False, "模型返回了空内容，图像输入未验证通过。"
    return False, f"模型回复了但没认出图里的颜色（「{reply[:24]}」），图像输入未验证通过。"



def fetch_provider_models(provider, api_key, base_url=None):
    """获取服务商的文本生成模型目录，返回 (ok, models, message, modalities)。

    ``modalities`` 只放服务商**自己声明**过输入类型的模型（例如 OpenRouter 的
    ``input_modalities``）：``{"模型名": ["text", "image"]}``，仅文本就是
    ``["text"]``。目录里没声明的模型不进字典——那是「未知」，不是「仅文本」，
    界面按 #48 用显式未知态 + 用户触发的「测试视觉」处理，绝不猜测。
    """
    cfg = PROVIDERS.get(provider) or {}
    if cfg.get("kind") == "gemini":
        return _fetch_gemini_models(api_key)
    if cfg.get("kind") not in ("openai", "openai_compat"):
        return False, [], "当前服务商不支持 OpenAI 兼容模型目录", {}
    if not (api_key or "").strip() and provider not in ("OpenCode Go", "OpenRouter", "Local Gateway"):
        return False, [], "请先填写 API Key", {}
    try:
        # 本地网关的地址永远来自调用方；不能退回注册表里的默认地址。
        resolved_base = resolve_openai_base_url(
            provider, (base_url or "") if provider == "Local Gateway" else base_url)
    except ValueError as exc:
        return False, [], str(exc), {}
    if not resolved_base and provider == "OpenAI":
        resolved_base = "https://api.openai.com/v1"
    if not resolved_base:
        return False, [], "请先填写 API 地址", {}
    try:
        headers = {"Accept": "application/json"}
        if (api_key or "").strip():
            headers["Authorization"] = f"Bearer {api_key.strip()}"
        transport = ({"trust_env": False}
                     if _llm_transport.proxy_bypass_for(cfg.get("proxy_bypass"), resolved_base)
                     else {})
        directory_url = f"{resolved_base}/models"
        if provider == "SiliconFlow":
            directory_url += "?sub_type=chat"
        from folith import privacy_mode as _privacy_mode
        response = _privacy_mode.guarded_httpx_get(
            directory_url, purpose="model_catalog", headers=headers,
            timeout=20.0, **transport,
        )
        response.raise_for_status()
        payload = response.json()
    except _privacy_mode.PrivacyModeBlockedError as exc:
        return False, [], str(exc), {}
    except httpx.HTTPStatusError as exc:
        if provider == "Local Gateway" and exc.response.status_code in (404, 405):
            return False, [], "模型目录不受支持或 API 地址不兼容；可手动填写模型。", {}
        if provider == "Local Gateway" and 300 <= exc.response.status_code < 400:
            return False, [], "API 地址返回重定向；请直接配置最终地址。", {}
        return False, [], provider_error_message(exc, "获取模型失败"), {}
    except httpx.HTTPError as exc:
        return False, [], provider_error_message(exc, "获取模型失败"), {}
    except ValueError:
        return False, [], "获取模型失败：服务商返回了无法解析的响应。", {}

    rows = payload.get("data") if isinstance(payload, dict) else payload
    if not rows and isinstance(payload, dict):
        rows = payload.get("models")
    if not isinstance(rows, list):
        return False, [], "模型目录为空或返回格式不受支持", {}
    models = []
    modalities = {}
    for row in rows or []:
        inputs = None
        if isinstance(row, dict):
            architecture = row.get("architecture") or {}
            inputs = row.get("input_modalities", architecture.get("input_modalities"))
            outputs = row.get("output_modalities", architecture.get("output_modalities"))
            if (inputs is not None and "text" not in inputs) or (outputs is not None and "text" not in outputs):
                continue
        model_id = row if isinstance(row, str) else (
            row.get("id") or row.get("model") or row.get("name")
            if isinstance(row, dict) else None)
        if model_id and str(model_id).strip():
            model_id = str(model_id).strip()
            models.append(model_id)
            if isinstance(inputs, list) and inputs:
                modalities[model_id] = sorted({
                    str(item).strip().lower() for item in inputs if str(item).strip()})
    if provider == "OpenAI":
        models = [model for model in models if model.startswith(("gpt-", "chatgpt-", "o1", "o3", "o4", "ft:gpt-", "ft:o"))
                  and not any(part in model for part in (
                      "audio", "realtime", "transcribe", "tts", "image", "codex", "-pro", "deep-research"))]
    if provider == "OpenCode Go":
        # Go's public catalog has IDs but no endpoint metadata. These documented
        # families use chat/completions; Responses/Messages need separate adapters.
        models = [model for model in models if model.startswith((
            "deepseek-", "glm-", "kimi-", "longcat-", "mimo-", "hy", "space-bunny-"))]
    models = sorted(set(models), key=str.casefold)
    if not models:
        return False, [], "模型目录为空或返回格式不受支持", {}
    return True, models, f"已获取 {len(models)} 个可用模型", modalities



# ================= 确定性检查（对齐 localize-anything 的机械检查）=================
PRESERVE_RE = re.compile(
    r'(?P<placeholder>%[sd]|%1\$[sd]|\{[A-Za-z_][A-Za-z0-9_]*\}|\{\{[A-Za-z_][A-Za-z0-9_]*\}\})'
    rf'|(?P<url>{_numerals.URL_PATTERN})'
    rf'|(?P<email>{_numerals.EMAIL_PATTERN})'
    rf'|(?P<doi>{_numerals.DOI_PATTERN})'
    r'|(?P<citation>\[\d+(?:[-,]\s*\d+)*\])',
    re.IGNORECASE,
)

PRESERVE_SEVERITY = {
    "placeholder": "blocking",   # 占位符损坏 = 结构破坏，绝不可自动放行
    "url": "actionable",
    "email": "actionable",
    "doi": "actionable",
    "citation": "actionable",
}

#: Machine identifiers keep every character, digits included; other preserved
#: tokens (citation markers) may write their digits as the target's numerals.
_VERBATIM_PRESERVE_KINDS = frozenset({"url", "email", "doi"})

# A dot-leader run as it appears in headings and tables of contents: two or
# more typographic leader characters (… ‥ ⋯), or three or more ASCII or
# fullwidth dots.  #220 D3 treats such a line as real text for the
# copy-through check; it deliberately does not try to classify anything else.
_DOT_LEADER_RUN = re.compile(r"(?:…|‥|⋯){2,}|[.．]{3,}")



def check_translation_batch(sources, targets, glossary, target_lang,
                            section_profile=None, source_links=None, *,
                            concept_decisions=None, state=None, segment_offset=0,
                            segment_ids=None, document_profile=None):
    """确定性检查一批译文：空译、保留项丢失、源语残留、锁定术语合规（scope 感知）。

    ``source_links`` is the extraction report's source-link metadata (EPUB
    ``<a href>``).  When present, the URL check compares against the real
    destination instead of the visible text; it never rewrites either string.
    """
    findings = []
    # Phase 8 §9：术语表的 normalize + 已编译视图在批次内只派生一次。以前
    # `check_glossary_compliance` 每个 segment 都自己 `normalize_glossary(glossary)`，
    # 一批 4 段就是 4 次 O(G) 归一化 + 4 轮全表术语扫描。这里显式预派生（同内容同
    # revision 会命中已编译视图缓存），结果与逐段自行派生完全一致。
    normalized_glossary = normalize_glossary(glossary)
    from folith.engine import quality_tuning as _qt
    from folith.terminology import compiled_glossary as _compiled_glossary, _concept_input, _section_id_for_segment
    from folith.terminology import mask_preserved_terms
    glossary_matcher = _compiled_glossary(normalized_glossary)
    concept_resolver = _concept_input(concept_decisions, state)
    english_target = is_english_language(target_lang)
    from folith import copy_through as _copy_through
    from folith.engine.glossary_checks import (
        cross_segment_reordering_evidence, document_length_ratio_baseline,
    )
    doc_ratio_baseline = document_length_ratio_baseline(sources, targets)
    for i, (src, tgt) in enumerate(zip(sources, targets)):
        raw_src, raw_tgt = src, tgt
        src = "" if src is None else str(src)
        tgt = "" if tgt is None else str(tgt)
        if not tgt.strip():
            findings.append(_deterministic_finding(
                i, "blocking", "completeness", "译文为空",
                "原文存在，但当前段落没有任何译文内容，无法确认信息是否被完整传达。",
                "补译本段后，检查是否覆盖原文的全部句子、限制条件和专有名词。",
                source_span=src, target_span=""))
            continue
        target_report = _translation_target.validate_translation_target(
            raw_src, raw_tgt, segment_index=i)
        for issue in target_report["issues"]:
            findings.append(_deterministic_finding(
                i, "blocking", "format_integrity",
                issue["message"],
                "目标文本仍带有模型 transport 或解释包装，不能作为普通正文交付。",
                "重新解析或重新翻译本段，只保留最终目标文本后再检查。",
                source_span=src, target_span=tgt,
                reason=issue["message"], kind="translation_target_invariant",
                invariant_code=issue["code"]))
        # 完整性检查：拦截截断译文。
        # 实测根因：审校/修复环节的整段替换把长段译文换成了一句修正。
        if is_incomplete_translation(src, tgt):
            reordering = cross_segment_reordering_evidence(
                sources, targets, i, doc_median_ratio=doc_ratio_baseline)
            if reordering is not None:
                nb = reordering["neighbor_index"]
                lo_seg, hi_seg = (nb + 1, i + 1) if nb < i else (i + 1, nb + 1)
                baseline_note = (
                    f"，全文中位比 {reordering['baseline_ratio']}"
                    if reordering["baseline_ratio"] is not None else "")
                reason = (
                    f"疑似跨段语序调整：单段原文 {reordering['segment_src_len']} 字符、"
                    f"译文 {reordering['segment_tgt_len']} 字符；相邻第 {nb + 1} 段未结句且译文"
                    f"占比偏高（{reordering['neighbor_ratio']}{baseline_note}），"
                    f"连读第 {lo_seg}–{hi_seg} 段为 {reordering['combined_src_len']} 字符/"
                    f"{reordering['combined_tgt_len']} 字符（{reordering['combined_ratio']}）"
                )
                findings.append(_deterministic_finding(
                    i, "actionable", "completeness", "译文疑似跨段语序调整，请连读确认",
                    "本段单独看译文偏短，但与相邻未闭合片段连读后长度与句数恢复正常，且相邻段译文"
                    "未收束并承载了更多篇幅。这可能是翻译时按目标语语序跨段前移或后移修饰成分，而非漏译。",
                    f"请连读第 {lo_seg}–{hi_seg} 段确认语义是否完整；若仍有内容遗漏，请补齐后复验。",
                    source_span=src, target_span=tgt, reason=reason,
                    kind="cross_segment_reordering"))
            else:
                reason = (f"疑似漏译/截断：原文 {len(src)} 字符/{_count_sentences(src)} 句，"
                          f"译文仅 {len(tgt.strip())} 字符/{_count_sentences(tgt)} 句")
                findings.append(_deterministic_finding(
                    i, "blocking", "completeness", "译文疑似遗漏或被截断",
                    "原文长度和句子数量与当前译文不匹配，译文可能没有覆盖完整内容。",
                    "对照原文逐句补齐缺失内容，并确认修复后的译文通过完整性复验。",
                    source_span=src, target_span=tgt, reason=reason))
        source_words = re.findall(r"[A-Za-z]+", src or "")
        # Not tied to a language pair: a Latin source needs two words (a lone
        # word is often a name), any other script needs a few letters of its
        # own (kana, hangul, Cyrillic, Arabic... digits and dot leaders do not count).
        source_letters = sum(1 for ch in (src or "")
                             if ch.isalpha() and not ("A" <= ch <= "z"))
        # #220 D3: a short heading / TOC line with dot leaders is real text, so
        # one word or a couple of letters beside a leader run is enough.  The
        # leaders themselves carry nothing translatable — digits never did —
        # so the line still needs at least one letter of its own.
        leader_line = bool(_DOT_LEADER_RUN.search(src or "")) \
            and bool(source_words or source_letters)
        source_has_text = (len(source_words) >= 2 or source_letters >= 4
                           or leader_line)
        leak_target = mask_preserved_terms(
            src, tgt, normalized_glossary, glossary_matcher, i, section_profile)
        source_left = mask_preserved_terms(
            src, src, normalized_glossary, glossary_matcher, i, section_profile)
        whole_source_preserved = source_left != src and not any(map(str.isalnum, source_left))
        if not english_target and source_has_text \
                and re.sub(r"\s+", " ", src or "").strip().casefold() \
                == re.sub(r"\s+", " ", tgt or "").strip().casefold() \
                and not whole_source_preserved \
                and not is_no_translation_needed(src):
            src_norm = re.sub(r"\s+", " ", src or "").strip()
            if is_simplified_chinese_target(target_lang) and _qualifies_for_han_check(src_norm):
                # Han-aware branch: codec-based non-simplified character detection.
                non_simp = _non_simplified_chars(src_norm)
                if non_simp:
                    # Actionable: specific chars that are not in Simplified Chinese.
                    char_list = "、".join(non_simp)
                    findings.append(_deterministic_finding(
                        i, "actionable", "translation_completion",
                        "源文包含非简体汉字",
                        f"译文与源文完全相同，但源文含有非简体中文字符「{char_list}」，"
                        "可能未完成转换。",
                        "请将上列非简体字符改为对应简体字后重新检查，"
                        "或确认为项目规定的保留形式。",
                        source_span=src, target_span=tgt,
                        reason=f"非简体汉字「{char_list}」未转换",
                        kind="han_not_simplified"))
                elif (
                    _content_len_for_threshold(src_norm) <= _SHORT_HAN_THRESHOLD
                    and not leader_line
                ):
                    # Informational: short, all chars already valid Simplified/shared,
                    # and NOT a dot-leader line (those are real text that must be
                    # flagged even when short).
                    findings.append(_deterministic_finding(
                        i, "informational", "translation_completion",
                        "译文仍保留整段源文",
                        "当前译文与原文完全相同，字符均为简体字形，"
                        "但该段可能因汉字共用而与源文字面相同；建议人工确认是否属于保留项。",
                        "若该段是故意保留的姓名、地名或专有词，可忽略；否则请补译。",
                        source_span=src, target_span=tgt,
                        reason="同形汉字段（短），降级为信息性提示"))
                else:
                    # Long and unchanged — keep original actionable finding.
                    findings.append(_deterministic_finding(
                        i, "actionable", "translation_completion", "译文仍保留整段源文",
                        "当前译文与原文完全相同，除非这是明确的保留项，否则可能尚未完成翻译。",
                        "确认该段是否属于项目规定的保留内容；若不是，请重新翻译并保留专有名词的必要形式。",
                        source_span=src, target_span=tgt,
                        reason="译文与源段完全相同，疑似整段未翻译"))
            else:
                next_src = str(sources[i + 1] or "") if i + 1 < len(sources) else ""
                surname = _copy_through.author_initials_context(src, next_source=next_src)
                if surname is not None:
                    findings.append(_deterministic_finding(
                        i, "informational", "translation_completion",
                        "译文保留作者姓名首字母缩写",
                        f"本段仅含（可选编号与）大写姓名首字母缩写，且下一段以「{surname}」开头，"
                        "符合跨段拆分的作者姓名体例，通常无需翻译；仍建议人工确认。",
                        "核对下一段作者姓氏；确属按体例保留的姓名缩写即可忽略。",
                        source_span=src, target_span=tgt,
                        reason=f"与后段「{surname}」构成作者姓名首字母缩写，按体例保留原形",
                        kind="author_initials_kept"))
                elif _copy_through.looks_like_bibliography_entry(src):
                    findings.append(_deterministic_finding(
                        i, "actionable", "translation_completion",
                        "译文仍保留整段源文",
                        "当前译文与原文完全相同，且原文符合书目著录结构（作者、出版年、书名或出版信息）。"
                        "这可能是按学术体例保留外文书目，也可能是漏译或与同章已译书目体例不一致。",
                        "请核对全书书目体例：确需保留原文请点击「保留原文」确认；否则补译并保持体例一致。",
                        source_span=src, target_span=tgt,
                        reason="书目著录段与源文完全相同，需确认是否为按体例保留原文",
                        kind="bibliography_copy_through"))
                else:
                    findings.append(_deterministic_finding(
                        i, "actionable", "translation_completion", "译文仍保留整段源文",
                        "当前译文与原文完全相同，除非这是明确的保留项，否则可能尚未完成翻译。",
                        "确认该段是否属于项目规定的保留内容；若不是，请重新翻译并保留专有名词的必要形式。",
                        source_span=src, target_span=tgt,
                        reason="译文与源段完全相同，疑似整段未翻译"))
        leaked = {} if whole_source_preserved else _leaked_scripts(src, tgt, target_lang)
        if leaked:
            names = "、".join(f"{script} {count} 个字" for script, count in sorted(leaked.items()))
            findings.append(_deterministic_finding(
                i, "actionable", "translation_completion", "译文里还残留着源文的文字",
                f"译文中仍有目标语言不使用的文字（{names}），而原文里有这种文字，可能没有翻完。",
                "把残留的原文文字翻成目标语言；专有名词、引文标题确需保留时再保留。",
                source_span=src, target_span=tgt,
                reason=f"译文残留源文文字：{names}", kind="script_leak"))
        findings.extend(_qt.check_preserved_tokens(
            src, tgt, target_lang, i, source_links=source_links))
        findings.extend(_qt.check_source_residuals(src, leak_target, target_lang, i, document_profile))
        findings.extend(_partial_leak.safe_findings(i, src, tgt, target_lang, normalized_glossary, findings))
        # #101: numbers / units / markup tags are mechanical structure checks.
        # They only add findings; grouping and handling live in finding_groups.
        findings.extend(check_token_structure(src, tgt, target_lang, i))
        findings.extend(_qt.check_quality_rules(
            src, tgt, target_lang, i,
            preserve_re=PRESERVE_RE,
            section_profile=section_profile,
            document_profile=document_profile,
            whole_source_preserved=whole_source_preserved,
            glossary=glossary,
        ))
        global_seg_id = (
            int(segment_ids[i])
            if segment_ids is not None and i < len(segment_ids)
            else int(segment_offset or 0) + i
        )
        resolved_section = _section_id_for_segment(document_profile, section_profile, global_seg_id)
        effective_section = (
            section_profile if section_profile is not None
            else ({"section_id": resolved_section} if resolved_section else None)
        )
        findings.extend(check_glossary_compliance(
            src, tgt, glossary, segment_id=global_seg_id, section_profile=effective_section,
            entries=normalized_glossary, matcher=glossary_matcher,
            concept_decisions=concept_resolver,
            concept_section_id=(resolved_section if concept_resolver is not None else None),
            document_profile=document_profile))
    from folith import batch_alignment as _batch_alignment
    alignment_report = _batch_alignment.detect_batch_alignment_issues(
        sources, targets, target_lang=target_lang)
    findings.extend(alignment_report["findings"])
    # Defaults are applied once after the segment loop: the previous placement
    # was inside it, making every batch O(segments x findings) (with #101's
    # extra structure findings that showed up as +170 µs/segment on 2 000
    # segments).  Same result, linear pass.
    # Normalize check_glossary_compliance's global segment_id back to batch-local
    # index so callers that add `offset` never double-shift.
    local_map = {}
    if segment_ids is not None:
        local_map = {int(gid): li for li, gid in enumerate(segment_ids)}
    elif segment_offset:
        local_map = {int(segment_offset) + li: li for li in range(len(sources))}
    for f in findings:
        raw_sid = f.get("segment_id")
        if local_map and f.get("type") == "glossary" and raw_sid in local_map:
            f["segment_id"] = local_map[raw_sid]
        if "segment_index" not in f:
            f["segment_index"] = f.get("segment_id", 0)
        if "segment_id" not in f or f.get("segment_id") is None:
            f["segment_id"] = f.get("segment_index", 0)
    return findings



# ================= 语义批次（对齐 localize-anything 的上下文批次）=================
BATCH_SIZE = 4
MAX_BATCH_CHARS = 1600
TRANSLATION_MAX_BATCH_CHARS = 2400

#: 调用方**未提供**并发值时的回退：串行，跨批连续性上下文精确。
#: 这不是产品默认值——共享契约总是显式下发 ``job_config`` 的 4，三个预设下发
#: 快速 6 / 标准 4 / 精细 4。不要把本值当成"系统并发"改小或改大：改它会改变
#: 未声明并发的调用方的连续性语义，属于行为改动（#23）。
DEFAULT_TRANSLATION_CONCURRENCY = 1

# ================= 权威快照节奏（translation hot path）=================
# `state.json` 始终是唯一的权威完整快照；这里只决定自动翻译过程中**多久**把它
# 落一次盘。每批一次全量重写会让累计写入量随文档长度平方增长（5000 段实测
# 655× 写放大），而崩溃时最多只会重算"尚未落盘的批次"。
#
# 上界由两个触发器**先到者**决定：
#   * 每 N 个批次（every_batches）；
#   * 距上次落盘超过 T 秒（max_interval_s）。
# 因此最坏崩溃窗口 = min(N 个批次, T 秒) 内完成的工作，是一个**硬上限**，
# 而不是"可能丢掉几十分钟"。
#
# 以下事件**永远**立即落盘，不受节奏影响：取消、致命失败、阶段结束、进入/离开
# 审校、人工编辑、术语冻结/变更、交付与定稿、显式保存、worker 交接/退出。
STATE_SNAPSHOT_EVERY_BATCHES = 8
STATE_SNAPSHOT_MAX_INTERVAL_S = 3.0
#: Replay budget, not a batch count.  With the journal carrying every committed
#: batch, a crash costs *replay* rather than *re-translation*, so the cadence no
#: longer has to bound model work -- it only has to bound how much journal a
#: recovery reads.  That is a byte budget, and using one is what decouples the
#: snapshot count from the segment count: the old batch-count cadence produced
#: O(segments) full snapshots, each of size O(segments).
STATE_SNAPSHOT_JOURNAL_BYTES = 8 * 1024 * 1024
#: The part that actually flattens the curve.  A *constant* replay budget gives
#: a *constant* number of snapshots per byte of journal -- and the journal is
#: O(document) -- so the snapshot count stays O(document) and the amplification
#: stays O(document), just with a smaller constant.  Measured: 8 MiB fixed gave
#: 1 / 3 / 10 / 48 snapshots at 1k / 5k / 10k / 20k segments, i.e. still linear.
#:
#: Making the budget a multiple of the snapshot's own size fixes the shape: the
#: snapshot grows with the document, so the budget does too, and the number of
#: snapshots grows only logarithmically.  Replay memory stays O(document) --
#: which is what the state already costs to hold -- so this bounds the thing the
#: budget existed to bound, without reintroducing the original O(n^2) writes.
STATE_SNAPSHOT_JOURNAL_FRACTION = 4.0
#: The second half of the fix, and the half that actually binds.
#:
#: Scaling the byte budget alone changed nothing measurable: measured with the
#: fraction budget but the 3s interval still live, the snapshot counts were
#: 1 / 3 / 11 / 64 at 1k / 5k / 10k / 20k -- *worse* than the constant budget's
#: 1 / 3 / 10 / 48, and still linear.  The reason is that the wall-clock trigger
#: was the binding one all along: 64 snapshots over a 209s run is one snapshot
#: every 3.3s, and 11 over 32.5s is one every 3.0s.  Run time is O(document), so
#: a fixed-interval trigger makes the snapshot count O(document) no matter what
#: the byte budget says.
#:
#: The interval trigger is a leftover from the pre-journal design, where the
#: only way to bound lost work was to bound *time* -- a crash could only be
#: repaired by re-translating, so the snapshot had to be fresh in seconds.  With
#: the journal every committed batch is already fsync'd, so a crash loses zero
#: committed work and the snapshot's only remaining job is to compact the
#: journal.  Compaction is a function of the journal's *size*, not of elapsed
#: time, so with the journal on the time trigger is disabled by default and the
#: cadence becomes purely byte-driven -- which is what makes it O(1).
#:
#: ``0.0`` means "no wall-clock trigger".  An explicit
#: ``FOLIOTHREAD_STATE_SNAPSHOT_INTERVAL_S`` still wins, so the old behaviour
#: stays reachable for benchmarks and for the pre-journal regression tests.
STATE_SNAPSHOT_JOURNAL_MAX_INTERVAL_S = 0.0


def state_journal_enabled():
    """Whether the translation hot path journals its commits.

    Off restores the bounded batch-count cadence verbatim, which is the
    pre-journal behaviour and is always correct -- just more expensive.
    """
    raw = os.environ.get("FOLITH_STATE_JOURNAL")
    if raw is None:
        raw = os.environ.get("FOLIOTHREAD_STATE_JOURNAL")
    if raw is None:
        return True
    return str(raw).strip().lower() not in {"0", "off", "false", "no"}


def state_snapshot_cadence(total_batches=None, journal=None):
    """Resolve the automatic-snapshot cadence (env overridable for benchmarks).

    Two triggers exist and whichever fires first wins:

    ``every_batches``
        The bounded batch-count cadence.  ``0`` means "no batch-count trigger",
        which is the default once the journal is on.  It is additionally capped
        at ~10% of the document, so a crash on a *short* job cannot throw away a
        large fraction of it.
    ``journal_bytes``
        Snapshot once this many bytes of un-applied journal have accumulated.
        ``0`` means "no byte trigger", which is the default when the journal is
        off.

    Keeping both means the old behaviour is exactly recoverable (journal off, or
    an explicit ``FOLIOTHREAD_STATE_SNAPSHOT_EVERY``), which is what makes the
    change auditable rather than a leap of faith.
    """
    if journal is None:
        journal = state_journal_enabled()
    every = STATE_SNAPSHOT_EVERY_BATCHES
    interval = STATE_SNAPSHOT_MAX_INTERVAL_S
    journal_bytes = STATE_SNAPSHOT_JOURNAL_BYTES
    raw = os.environ.get("FOLIOTHREAD_STATE_SNAPSHOT_EVERY")
    if raw:
        try:
            every = max(1, int(raw))
        except (TypeError, ValueError):
            pass
    else:
        # No explicit cadence: the journal, when present, replaces the
        # batch-count trigger entirely.
        every = 0 if journal else STATE_SNAPSHOT_EVERY_BATCHES
    raw = os.environ.get("FOLIOTHREAD_STATE_SNAPSHOT_INTERVAL_S")
    if raw:
        try:
            interval = max(0.0, float(raw))
        except (TypeError, ValueError):
            pass
    elif journal:
        # The journal makes the time trigger redundant *and* harmful: it is the
        # one trigger whose firing rate is proportional to run time, i.e. to
        # document length.  See STATE_SNAPSHOT_JOURNAL_MAX_INTERVAL_S.
        interval = STATE_SNAPSHOT_JOURNAL_MAX_INTERVAL_S
    fraction = STATE_SNAPSHOT_JOURNAL_FRACTION
    raw = os.environ.get("FOLITH_STATE_SNAPSHOT_JOURNAL_BYTES")
    if raw is None:
        raw = os.environ.get("FOLIOTHREAD_STATE_SNAPSHOT_JOURNAL_BYTES")
    if raw:
        try:
            journal_bytes = max(0, int(raw))
        except (TypeError, ValueError):
            pass
    raw = os.environ.get("FOLITH_STATE_SNAPSHOT_JOURNAL_FRACTION")
    if raw is None:
        raw = os.environ.get("FOLIOTHREAD_STATE_SNAPSHOT_JOURNAL_FRACTION")
    if raw:
        try:
            fraction = max(0.0, float(raw))
        except (TypeError, ValueError):
            pass
    if not journal:
        journal_bytes = 0
        fraction = 0.0
    every = max(0, int(every))
    if every and total_batches:
        every = max(1, min(every, -(-int(total_batches) // 10)))
    return {
        "every_batches": every,
        "max_interval_s": float(interval),
        "journal_bytes": int(journal_bytes),
        "journal_fraction": float(fraction),
    }


def state_snapshot_crash_window(batch_size=None, total_batches=None):
    """Worst-case segments a crash can force back through the pipeline.

    Two regimes, and the number is honest about which one is active:

    * with the journal, a crash forces **zero** re-translation -- recovery
      replays committed batches from ``state_journal.jsonl`` without calling a
      model, so the window is bounded in journal bytes, not segments;
    * without it, the bounded cadence still applies: at most ``every_batches``
      batches of committed-but-unsnapshotted translation.

    Reported in the benchmark output and asserted by the persistence tests.
    """
    cadence = state_snapshot_cadence(total_batches=total_batches)
    if not cadence["every_batches"]:
        return 0
    return max(1, int(batch_size or BATCH_SIZE)) * cadence["every_batches"]


# ---------------------------------------------------------------------------
# State journal: the per-batch delta of the translation hot path
# ---------------------------------------------------------------------------
# The record shape is fixed and named.  It is deliberately *not* a diff: the
# three collections below are the only ones the translation commit touches, and
# each is described in the way it actually changes.
#
#   set     -- whole-value changes (replaced, or mutated in place inside the
#              batch).  Compared against a pre-batch snapshot of just these keys.
#   extend  -- append-only lists.  The pre-append length travels with the items
#              so a double application is detected instead of duplicating.
#   candidates -- the knowledge-candidate queue, as ``{base, update, append}``.
#              It only grows or has fields refined in place, and it is large, so
#              it is journaled as a delta.  ``translation_continuity`` is a copy
#              of it and is derived on replay, never written.
#   patch   -- in-place updates to items earlier records already carried, keyed
#              by the item's own identity.  Produced by the mutator itself.
_JOURNAL_SET_KEYS = (
    "translation_truth", "dependency_impact", "academic_state", "final_qa",
    "p3_done", "p3_md", "p3_sections", "delivery_status",
    "delivery_approved_by_human", "delivery_approval", "stage",
    "review_stats", "entity_registry", "knowledge_feedback_policy",
    "knowledge_feedback_failures", "has_blocking",
    "terminology_variant_decisions", "concept_decisions",
    # #656: the retrospective counters now travel with the batch that produced
    # them instead of forcing a full snapshot.
    "retrospective_stats",
)
_JOURNAL_EXTEND_KEYS = (
    "findings", "review_evidence", "repair_overlays", "human_actions",
    "knowledge_events", "context_packet_log", "glossary_injection_log",
    # #656: retrospective evidence/suggestions are append-only between prunes,
    # so the batch delta describes them exactly like the other accumulators.
    # Pruning (bounded caps) falls back to an immediate snapshot for that batch.
    "retrospective_evidence", "retrospective_suggestions",
)


def new_journal_patches():
    """Collector for the typed in-place patches one batch applies."""
    return {}


def journal_baseline(state):
    """Capture the named hot-path fields before one batch commits.

    A deep copy is required for the keys that are mutated in place (for example
    ``review_stats`` and ``knowledge_feedback_policy``); a shallow one would
    alias the live object and report "unchanged" forever.
    """
    return {
        "set": {key: copy.deepcopy(state[key])
                for key in _JOURNAL_SET_KEYS if key in state},
        "len": {key: len(state.get(key) or []) for key in _JOURNAL_EXTEND_KEYS},
        "candidates": copy.deepcopy(state.get("knowledge_candidates")),
    }


def build_batch_journal_record(state, baseline, patches, *, batch, offset,
                               segment_ids, pairs):
    """Build one ``translation_batch_committed`` record, or ``None``.

    ``None`` means the delta cannot be described faithfully -- an unaddressable
    item, or a list a normalizer shrank mid-batch.  The caller then takes an
    immediate snapshot instead.  That fallback is the whole safety argument for
    this optimisation: an undescribable delta costs performance, never
    durability.
    """
    if not baseline or patches.get("incomplete"):
        return None
    record = {
        "schema": _state_journal.JOURNAL_SCHEMA_VERSION,
        "mutation": _state_journal.MUTATION_TRANSLATION_BATCH,
        "mutation_id": uuid.uuid4().hex,
        "ts": _finalization.now_iso(),
        "batch": int(batch),
        "offset": int(offset),
        "segment_ids": list(segment_ids),
        "pairs": list(pairs),
    }
    set_values = {}
    for key in _JOURNAL_SET_KEYS:
        if key not in state:
            continue
        current = state[key]
        if key in baseline["set"] and current == baseline["set"][key]:
            continue
        set_values[key] = current
    if set_values:
        record["set"] = set_values
    extend_values = {}
    for key in _JOURNAL_EXTEND_KEYS:
        items = state.get(key)
        start = baseline["len"][key]
        if items is None and start == 0:
            # Absent and empty are the same accumulator (old tasks predate a
            # key); there is nothing to describe.
            continue
        if not isinstance(items, list):
            return None
        if len(items) < start:
            return None
        if len(items) > start:
            extend_values[key] = {"base": start, "items": items[start:]}
    if extend_values:
        record["extend"] = extend_values
    candidates = _state_journal.candidate_delta(
        baseline.get("candidates"), state.get("knowledge_candidates"))
    if candidates is False:
        return None
    if candidates:
        record["candidates"] = candidates
    patch_values = {key: value for key, value in patches.items()
                    if value and key != "incomplete"}
    if patch_values:
        record["patch"] = patch_values
    return record


def make_batches(paragraphs, batch_size=BATCH_SIZE, max_chars=MAX_BATCH_CHARS,
                 semantic_units=None):
    """把段落聚成批次；提供 semantic_units 时不跨单元边界。"""
    if semantic_units:
        batches = []
        ranges = []
        for unit in semantic_units:
            if not isinstance(unit, dict):
                continue
            try:
                start = int(unit.get("start_segment"))
                end = int(unit.get("end_segment"))
            except (TypeError, ValueError):
                continue
            if 0 <= start <= end < len(paragraphs):
                ranges.append((start, end))
        for start, end in sorted(ranges):
            batches.extend(make_batches(paragraphs[start:end + 1], batch_size, max_chars))
        covered = {index for start, end in ranges for index in range(start, end + 1)}
        range_size = sum(end - start + 1 for start, end in ranges)
        if batches and len(covered) == len(paragraphs) and range_size == len(paragraphs):
            return batches
    batches, cur, n = [], [], 0
    for p in paragraphs:
        if cur and (len(cur) >= batch_size or n + len(p) > max_chars):
            batches.append(cur)
            cur, n = [], 0
        cur.append(p)
        n += len(p)
    if cur:
        batches.append(cur)
    return batches


#: 「按自然段组批」：一批装若干个完整自然段，原文合计不超过这么多字符、这么多句。
#: 每批固定开销（系统指令 + 上下文约 1800 字符）不随批次大小变，所以批次越接近
#: 这个上限，每个原文字符分摊的开销越低；条数上限限制一次错位/重试的代价。
PARAGRAPH_BATCH_MAX_CHARS = 2000
PARAGRAPH_BATCH_MAX_ITEMS = 20
#: 按段组批时，一次请求能装下的句数是按句批配置的这么多倍（下限见上）。
#: 一次请求的字符上限不变，变的只是「整段不拆」——所以档位越大批次越大这条
#: 在按段组批下依然成立。
PARAGRAPH_ITEMS_PER_SENTENCE_BATCH = 5
BATCH_STRATEGIES = ("sentence", "paragraph")


#: 新任务的默认组批方式。实测（《午夜图书馆》正文 490 句，同一模型）：按段组批的
#: 输入约少 54%，引号错误 59 → 2 处、人名译法不再前后不一。
DEFAULT_BATCH_STRATEGY = "paragraph"


def _batch_strategy(state=None, explicit=None, default="sentence"):
    """组批策略：显式参数 > 任务配置 > 环境变量 FOLIOTHREAD_BATCH_STRATEGY > ``default``。

    新任务的默认值（按段）由 :func:`run_job_pipeline` 在开跑时写进任务配置；没有记录
    的状态（老任务、直接调用翻译阶段）沿用每批 4 句，批次划分不会无声改变。
    """
    config = (state or {}).get("pipeline_config") or {}
    for candidate in (explicit, config.get("batch_strategy"),
                      os.environ.get("FOLIOTHREAD_BATCH_STRATEGY")):
        value = str(candidate or "").strip().lower()
        if value in BATCH_STRATEGIES:
            return value
    return default


def _resolve_entry_batch_strategy(saved_strategy=None, explicit_strategy=None,
                                  has_pairs=False, has_batch_args=False):
    """任务开跑时组批方式的显式裁决（Phase 3 合同化）。

    优先级固定为：任务已保存的策略 > 已经开译的任务的推断 > 入口显式给的策略 >
    兼容推断 > 核心新任务默认。兼容推断保留旧行为——已经开译（``has_pairs``）或
    调用方给了批次大小（``has_batch_args``，桌面合同总会给）的老任务/直接调用
    沿用每批 4 句。非法**已保存**值按未提供处理而不是落到新任务默认：一个配置
    损坏的既有任务不能因此被静默切换到按段组批；显式传入的非法值仍由
    :class:`JobConfig` 合同层拒绝。

    **已开译、却没有记录过组批方式的任务（0.8.3 / 早期 0.8.4）必须在入口默认
    之前定为 ``sentence``**：它的批次划分就是按句做的，而桌面入口现在会补一个
    默认 ``paragraph`` 当显式策略传进来（#647）。让入口默认压过 ``has_pairs``
    会改写批次边界，``translate_stage`` 对齐断点时就会截断并重译已有译文
    （CX-57）。这里和「已保存策略」同级，不允许被入口默认覆盖。
    """
    saved = str(saved_strategy or "").strip().lower()
    if saved not in BATCH_STRATEGIES:
        saved = None
    if saved is None and has_pairs:
        return "sentence"
    return _batch_strategy(
        None,
        saved or explicit_strategy
        or ("sentence" if has_pairs or has_batch_args else None),
        default=DEFAULT_BATCH_STRATEGY)


def batch_strategy_diagnostics(state=None):
    """组批策略的只读诊断读数：``configured``（任务记录）与 ``effective``（实际生效）。

    按段组批的批次计划显式记录 ``strategy``；按句组批的计划沿用历史格式、省略
    该键，此时以任务配置记录的策略为准（翻译阶段读的正是同一字段）。两者都无
    法确认时保持 ``None``——诊断不用默认值冒充事实。
    """
    state = state if isinstance(state, Mapping) else {}
    config = state.get("pipeline_config")
    config = config if isinstance(config, Mapping) else {}
    configured = str(config.get("batch_strategy") or "").strip().lower()
    if configured not in BATCH_STRATEGIES:
        configured = None
    plan = state.get("batch_plan")
    plan = plan if isinstance(plan, Mapping) else {}
    effective = plan.get("strategy")
    if effective not in BATCH_STRATEGIES:
        effective = configured if plan.get("batch_count") else None
    return {"configured": configured, "effective": effective}


def workflow_readiness(state=None):
    """三维就绪读模型聚合（Phase 3）：初译、翻译与增强交付就绪度。"""
    from folith.readiness import workflow_readiness as _wr
    return _wr(state)


def draft_readiness(state=None):
    """初译完成度与合法结构读模型（Phase 3）。"""
    from folith.readiness import draft_readiness as _dr
    return _dr(state)


def translation_readiness(state=None):
    """翻译质量与审校门禁读模型（Phase 3）。"""
    from folith.readiness import translation_readiness as _tr
    return _tr(state)


def enhanced_delivery_readiness(state=None):
    """选定增强产物（标注、报告）读模型（Phase 3）。"""
    from folith.readiness import enhanced_delivery_readiness as _edr
    return _edr(state)


def _paragraph_labels(segment_count, paragraph_ranges):
    """每个翻译单元所属的自然段编号；不在任何区间里的单元各自成段。"""
    labels = [None] * segment_count
    for row in paragraph_ranges or []:
        try:
            start, end, index = int(row["start"]), int(row["end"]), int(row["paragraph_index"])
        except (KeyError, TypeError, ValueError):
            continue
        for position in range(max(0, start), min(end, segment_count)):
            labels[position] = index
    for position, label in enumerate(labels):
        if label is None:
            labels[position] = f"solo-{position}"
    return labels


def make_paragraph_batches(segments, paragraph_ranges, *,
                           max_chars=PARAGRAPH_BATCH_MAX_CHARS,
                           max_items=PARAGRAPH_BATCH_MAX_ITEMS, semantic_units=None,
                           structured_list_cap=False):
    """按自然段装箱：整段不拆，只有单段超过上限时才在段内切开。

    提供 ``semantic_units`` 时不跨语义单元（与 :func:`make_batches` 相同的约束）：
    边识别边翻译按窗口追加单元，已翻部分的批次划分因此保持不变。
    """
    segments = list(segments)
    labels = _paragraph_labels(len(segments), paragraph_ranges)
    spans = []
    if semantic_units:
        for unit in semantic_units:
            try:
                start, end = int(unit.get("start_segment")), int(unit.get("end_segment"))
            except (AttributeError, TypeError, ValueError):
                continue
            if 0 <= start <= end < len(segments):
                spans.append((start, end + 1))
        spans.sort()
        covered = sum(end - start for start, end in spans)
        if covered != len(segments) or any(
                a[1] != b[0] for a, b in zip(spans, spans[1:])) or (spans and spans[0][0] != 0):
            spans = []
    if not spans:
        spans = [(0, len(segments))] if segments else []
    batches = []
    for start, end in spans:
        # 单元内按自然段分组。
        groups, current, label = [], [], object()
        for position in range(start, end):
            if current and labels[position] != label:
                groups.append(current)
                current = []
            label = labels[position]
            current.append(segments[position])
        if current:
            groups.append(current)
        batch, chars = [], 0
        for group in groups:
            size = sum(len(item) for item in group)
            if batch and (chars + size > max_chars or len(batch) + len(group) > max_items):
                batches.append(batch)
                batch, chars = [], 0
            if size > max_chars or len(group) > max_items:
                # 超长的单段：段内贪心切开，接着装。
                for item in group:
                    if batch and (chars + len(item) > max_chars or len(batch) >= max_items):
                        batches.append(batch)
                        batch, chars = [], 0
                    batch.append(item)
                    chars += len(item)
                continue
            batch.extend(group)
            chars += size
        if batch:
            batches.append(batch)
    if structured_list_cap:
        from folith import batch_alignment as _batch_alignment
        batches = _batch_alignment.split_structured_group_batches(batches)
    return batches


def _translation_evidence_index(
    paras, pairs, batch_pairs, glossary, document_profile,
    document_synopsis, section_digests, findings_all, blind=False,
    candidate_targets=None, blocked_source_indexes=None, findings_index=None,
):
    # #656: this used to materialise `list(pairs) + list(batch_pairs)`, a full
    # masked copy of the paragraphs and a filtered copy of the findings -- on
    # every formal review, repair shadow review and blind validation -- and
    # ``TranslationEvidenceIndex.__init__`` then copied all three again.  The
    # cost was a function of document length, not batch length.
    #
    # It is now a read-only view: lengths are frozen here, elements are read
    # lazily, and ``blocked_source_indexes`` masking happens in ``__getitem__``.
    # The reviewer therefore sees the byte-identical sequence it saw before, and
    # the phase costs O(1).  Index re-use is safe because the findings index
    # freezes its own visible count.
    with _critical_path.phase("review_input_evidence_index") as _index_sink:
        blocked = {int(index) for index in (blocked_source_indexes or set())
                   if isinstance(index, int) and not isinstance(index, bool)}
        # Four view objects, nothing proportional to the document.
        _index_sink.traversed(4)
        _index_sink.materialized(4)
        paras_view = _commit_index.ParagraphsView(paras, blocked)
        pairs_view = _commit_index.PairsView(pairs, batch_pairs, blocked)
        findings_view = _commit_index.FindingsView(
            findings_all, blocked, index=findings_index)
        return _translation_evidence.TranslationEvidenceIndex(
            paras_view, pairs_view, glossary, document_profile,
            document_synopsis, section_digests, findings_view,
            blind=blind, candidate_targets=candidate_targets, owned=True)


def _review_finding_record(finding, review_event_id):
    """Project a Translation Core finding onto the existing persisted surface."""
    segment_id = finding.get("segment_id")
    severity = finding.get("severity")
    return {
        **finding,
        "segment_id": segment_id, "segment_index": segment_id,
        "severity": severity, "type": "review",
        "category": finding.get("category") or "semantic_accuracy",
        "summary": str(finding.get("summary") or finding.get("reason") or
                       "审校发现问题"),
        "source_span": finding.get("source_span"),
        "target_span": finding.get("target_span"),
        "explanation": finding.get("explanation"),
        "recommendation": finding.get("recommendation"),
        "confidence": finding.get("confidence"),
        "detector": finding.get("detector") or "Semantic QA",
        "diagnostic_version": finding.get("diagnostic_version"),
        "reason": str(finding.get("reason") or finding.get("summary") or
                      "审校发现问题"),
        "evidence_refs": list(finding.get("evidence_refs") or []),
        "review_event_id": review_event_id,
    }


def _runtime_review_context(
    state, offset, batch_len, glossary_text, style_rules, target_lang,
    provenance=None,
):
    # Phase 7 (§5) verified this call site rather than rewrote it.  It must keep
    # ``select_target_context``: ``limit=2`` really does truncate here, so the
    # level-priority rule is load-bearing, and ``recent_target_context`` (the
    # generation-side fast path) would silently change which previous targets
    # the reviewer sees.  The contract is therefore still *committed / reviewed*
    # context: ``state["pairs"]`` filtered by the caller below to
    # ``human_accepted | reviewed | tm_approved`` -- never provisional output.
    #
    # Phase 5 removed the prefix materialisation from the helper and #656
    # removed the remaining O(offset) walk: ``provenance`` is a
    # ``context.ProvenanceLedger`` bound to ``state["pairs"]`` that classifies
    # each committed pair once, in order, and answers the same question in
    # constant time.  It declines (returns ``None``) when it cannot promise
    # identity, and the reference implementation takes over -- see
    # docs/evidence/0.8.5-656-commit-path.md.
    with _critical_path.phase("review_input_previous_context") as _ctx_sink:
        paras = state.get("paras") or []
        pairs = state.get("pairs") or []
        profile = state.get("document_profile") or {}
        digests = state.get("section_digests") or []
        previous_target = None
        # Items this phase actually dereferenced.  With the ledger that is the
        # amortised per-batch increment; without it, the historical O(offset)
        # walk is still what happens and still what gets reported.
        _traversed = max(0, int(offset or 0))
        if provenance is not None:
            previous_target = provenance.select(offset, 2)
            if previous_target is not None:
                _traversed = provenance.last_scanned
        _ctx_sink.traversed(_traversed)
        if previous_target is None:
            previous_target = _context.select_target_context(pairs, offset, limit=2)
        dependency_ids = _runtime_review_dependency_ids(
            state, offset, batch_len, previous_target)
        target_dependency_ids = set(range(
            max(0, offset), max(0, offset) + max(0, batch_len)))
        target_dependency_ids.update(
            int(item["segment_index"])
            for item in previous_target or []
            if isinstance(item, dict)
            and isinstance(item.get("segment_index"), int)
            and not isinstance(item.get("segment_index"), bool)
        )
        adjacent_ids, adjacent_target = _adjacent_review_targets(
            pairs, offset, batch_len)
        target_dependency_ids.update(adjacent_ids)
        return {
            "adjacent_target_context": adjacent_target,
            "document_profile": profile,
            "document_synopsis": state.get("document_synopsis") or {},
            "section_profile": _batch_section_profile(profile, offset, batch_len) or {},
            "section_digest": _context.digest_for_segment(digests, offset) or {},
            "previous_source_context": list(paras[max(0, offset - 2):offset]),
            "previous_target_context": [
                dict(item) for item in previous_target
                if item.get("level") in {"human_accepted", "reviewed", "tm_approved"}
            ],
            "next_source_context": list(
                paras[offset + batch_len:offset + batch_len + 2]),
            "target_language": target_lang,
            "style_constraints": style_rules or "",
            "advisory_terminology_context": glossary_text or "",
            "_dependency_segment_ids": dependency_ids,
            "_dependency_target_segment_ids": sorted(target_dependency_ids),
        }


#: How many segments on each side of a review batch carry their current
#: translation into the review as alignment context.
ADJACENT_REVIEW_TARGET_SPAN = 2


def _adjacent_review_targets(pairs, offset, batch_len, span=ADJACENT_REVIEW_TARGET_SPAN):
    """Current translations of the segments just before and after a review batch.

    Translation sees neighbouring targets, so a sentence split across segments
    may have its content moved across the boundary.  ``previous_target_context``
    only carries reviewed targets and nothing after the batch, which made the
    reviewer report the same move as an omission on one side and an addition on
    the other.  These targets are *alignment context only*, whatever their
    review state: the reviewer is told not to judge them.

    Returns ``(segment_ids, items)``.  Only targets that exist are returned --
    the caller makes each one a target dependency, and an empty target that is
    filled in later must not stale the review it never informed.  Items carry
    ``relation``/``distance`` rather than a segment id: the reviewer may only
    cite the batch's own ids, and a finding on any other id fails the review.
    """
    start = max(0, int(offset or 0))
    end = start + max(0, int(batch_len or 0))
    ids, items = [], []
    for index, relation, distance in [
            *((index, "previous", start - index)
              for index in range(max(0, start - span), min(start, len(pairs)))),
            *((index, "next", index - end + 1)
              for index in range(end, min(len(pairs), end + span)))]:
        pair = pairs[index]
        if not isinstance(pair, dict):
            continue
        target = str(pair.get("accepted_target") or pair.get("target") or "")
        if not target.strip():
            continue
        ids.append(index)
        items.append({
            "relation": relation,
            "distance": distance,
            "source": str(pair.get("source") or ""),
            "target": target,
            "reviewed": bool(pair.get("reviewed")),
        })
    return ids, items


def _runtime_review_dependency_ids(state, offset, batch_len, previous_target=None):
    """Return segment IDs whose source/target can appear in review context."""
    paragraphs = state.get("paras") or []
    ids = set(range(max(0, offset), max(0, offset) + max(0, batch_len)))
    ids.update(range(max(0, offset - 2), max(0, offset)))
    ids.update(range(
        max(0, offset) + max(0, batch_len),
        min(len(paragraphs), max(0, offset) + max(0, batch_len) + 2),
    ))
    ids.update(
        int(item["segment_index"])
        for item in previous_target or []
        if isinstance(item, dict)
        and isinstance(item.get("segment_index"), int)
        and not isinstance(item.get("segment_index"), bool)
    )
    return sorted(ids)


def _batch_section_profile(document_profile, offset, batch_len):
    """按全局段区间匹配 section profile（用于相关术语的 section:<id> scope）。"""
    if not document_profile:
        return None
    for sec in document_profile.get("sections") or []:
        if not isinstance(sec, dict):
            continue
        try:
            start = int(sec.get("start_segment"))
            end = int(sec.get("end_segment"))
        except (TypeError, ValueError):
            continue
        if start <= offset and offset + batch_len - 1 <= end:
            return sec
    return None


# ================= 翻译记忆（对齐 localize-anything 的 TM：仅收录审校通过段落）=================
DEFAULT_TARGET_LANG = "简体中文"



# ---------------- 翻译记忆的作用域键 ----------------
# 一条翻译记忆的身份是「目标语言 + 原文」，**不是**「原文」。
# 同一段原文在 Français 与简体中文任务里的正确译文不同；只用原文当键，一种
# 语言的译文就会串进另一种语言的任务，并以"已审校"的名义静默通过交付检查。
# 因此作用域键是结构性的：不给出目标语言就**无法**命中任何条目。
# 定义放在 `folith.translation_memory`，核心层与展示层共用同一份格式。
TM_SCOPE_SEP = _tm_scope.TM_SCOPE_SEP
tm_scope_key = _tm_scope.tm_scope_key
tm_unscope_key = _tm_scope.tm_unscope_key
tm_record_language = _tm_scope.tm_record_language
tm_record = _tm_scope.tm_record
tm_put = _tm_scope.tm_put
tm_discard = _tm_scope.tm_discard
tm_withdraw = _tm_scope.tm_withdraw
tm_legacy_keys = _tm_scope.tm_legacy_keys
tm_context_fingerprint = _tm_scope.tm_context_fingerprint
tm_context_fields = _tm_scope.tm_context_fields
tm_context_status = _tm_scope.tm_context_status
TM_CONTEXT_PREV = _tm_scope.TM_CONTEXT_PREV
ConcordanceItem = _concordance.ConcordanceItem
search_concordance = _concordance.search_concordance
TM_CONTEXT_NEXT = _tm_scope.TM_CONTEXT_NEXT
_promote_human_reviewed_segment = _tm_promotion.promote_human_reviewed_segment
_write_tm_promotions = _tm_promotion.write_tm_promotions


# 归一化只做**可证明等价**的处理：同一段文字在不同来源下的排版差异。
# 刻意不做语义近似（编辑距离、词序、同义替换）：翻译记忆是错误放大器，
# 一次错配会复制到整篇文档，所以匹配必须是"同一句话"而不是"相似的话"。
_TM_CHAR_MAP = str.maketrans({
    "\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"',
    "\u2013": "-", "\u2014": "-", "\u2212": "-", "\u00ad": "",
    "\u2026": "...", "\u00a0": " ", "\u3000": " ",
})
_TM_SPACE_RE = re.compile(r"\s+")



def tm_lookup(tm, source, index=None, *, target_lang=None, context=None,
              legacy_index=None):
    """查找翻译记忆条目，返回 ``(记录, 原因)``。

    **必须显式给出目标语言**：语言未知（旧条目没有语言标注）或目标语言不同
    -> 不命中。这是发布阻断级的正确性约束，不是可选过滤。

    先精确匹配，再退到归一化匹配。归一化命中是"同一段文字的排版差异"，
    不涉及语义猜测，因此可以安全复用译文；命中方式会被记录，便于审计。

    ``context``（``(前一段原文, 后一段原文)``）用于 #107 的语境校验：
    记录里写有前后文指纹且与当前不一致时，返回 ``context_conflict``——
    原文相同但语境不同，不能直接当已审校译文复用，只能作为建议。

    第二个返回值是稳定的机器可读原因（#108），不是只有"命中/未命中"：

    * ``exact`` / ``normalized``：命中；
    * ``context_conflict``：命中但语境不符，必须人工确认；
    * ``legacy_unscoped``：原文存在于语言未知的旧条目里，永不自动复用；
    * ``no_target_language``：目标语言无法证明，不可能命中；
    * ``miss``：确实没有可用条目。

    ``legacy_index`` 是预计算的语言未知原文集合（规范化后），由调用方在
    一次运行里建一次，避免每次查询都扫描整个 TM。
    """
    language = normalize_language(target_lang)
    if not language:
        return None, "no_target_language"
    cleaned = str(source or "").replace("\n", " ")
    hit = None
    kind = ""
    for key in (tm_scope_key(target_lang, cleaned), cleaned):
        if not key:
            continue
        if _tm_hit((tm or {}).get(key), language, key):
            hit, kind = (tm or {}).get(key), "exact"
            break
    if hit is None:
        normalized = tm_normalize(cleaned)
        if normalized:
            scoped_index = index if index is not None else tm_index(tm, target_lang)
            raw_key = scoped_index.get(normalized)
            if raw_key is not None and raw_key != cleaned:
                record = (tm or {}).get(raw_key)
                if _tm_hit(record, language, raw_key):
                    hit, kind = record, "normalized"
    if hit is not None:
        if context is not None:
            previous_source, next_source = context
            if tm_context_status(hit, previous_source, next_source) == "conflict":
                return hit, "context_conflict"
        return hit, kind
    # 没有命中时把"为什么没有"说清楚：旧条目的原文存在 -> 它是被保留但
    # 语言未知的条目，不是"这篇文档没有记忆"。
    normalized = tm_normalize(cleaned)
    if normalized:
        if legacy_index is not None:
            legacy_present = normalized in legacy_index
        else:
            legacy_present = any(
                tm_normalize(tm_unscope_key(key)[1]) == normalized
                for key in tm_legacy_keys(tm))
        if legacy_present:
            return None, "legacy_unscoped"
    return None, "miss"



def load_tm(project_id=None):
    """加载指定项目的翻译记忆并自清洗：非法条目直接丢弃。

    翻译记忆是错误放大器（一次错译会复制到全书），因此加载即消毒，
    防止旧版本或异常写入留下的污染条目继续命中。

    语言无法证明的旧条目**保留在文件里**（不丢用户数据），但不会被
    `tm_lookup` 命中：证明不了目标语言的记忆不能自动复用。可用
    `tm_legacy_keys` 把它们单独列出来。

    因术语版本变化撤销审校资格的条目也保留原文和译文；只有重新审校后
    才可再次用于自动匹配。

    `project_id=None` 表示默认项目（即历史的全局记忆）。
    """
    p = tm_path(project_id)
    # Shared reader: Windows lets a concurrent save replace the destination.
    try:
        raw = _storage_json.loads(
            _atomic_file.read_shared_bytes(p), utf8_only=True)
    except Exception as exc:
        return _tm_persistence.load_failed_tm(exc)
    return _TranslationMemory(_tm_persistence.clean_tm_entries(raw))


#: Parent directories whose TM file we have already created in this process.
#: ``mkdir(parents=True, exist_ok=True)`` still costs a syscall when the
#: directory exists, and the promotion path used to pay it once per batch.
_TM_DIR_READY = set()
_TM_DIR_LOCK = threading.Lock()



def reset_tm_dir_cache():
    """Forget the directory hint (tests that delete/repoint ``OUTPUT_DIR``)."""
    with _TM_DIR_LOCK:
        _TM_DIR_READY.clear()


def save_tm(tm, project_id=None):
    """持久化项目翻译记忆。

    `tm.json` 是**派生的物化缓存**，不是权威真值：`checkpoint.reconcile_translation_memory`
    会在每次 `translate_stage` 开始时用 `state["pairs"]`（已审校段落）加上尚未确认的
    `tm_promotion_pending` 事件把它重建出来。因此这个函数的写路径可以独立优化，
    而不会改变权威边界。

    写路径与 `state.json` 共用同一个紧凑序列化器与"编码一次再写 bytes"的做法；
    目录创建也只在进程内做一次。
    """
    _tm_persistence.save_tm(tm, project_id)



# ================= Project：跨任务复用的已确认项目记忆 =================
# Project 层本身是领域模块（folith/project.py，显式接收 root）；
# 这里只是把它接到本地 OUTPUT_DIR，并负责"任务属于哪个项目"的读写。
#
# 身份模型（v0.5 定死）：
#   - 每个项目都有不可变 UUID；display name 只是标签，不是主键，也不进路由；
#   - 系统工作区「未分类」是**真实项目**（真实 UUID + is_system=true），承载
#     所有没有 project_id 的任务；它不能重命名 / 归档 / 删除；
#   - 字符串 "default" 只是历史别名，任何入口都先归一到系统项目 UUID。

SYSTEM_PROJECT_ID = _project.SYSTEM_PROJECT_ID
SYSTEM_PROJECT_NAME = _project.SYSTEM_PROJECT_NAME
# 向后兼容别名：值现在是系统项目的真实 UUID，不再是字符串 "default"。
DEFAULT_PROJECT_ID = _project.DEFAULT_PROJECT_ID
DEFAULT_PROJECT_NAME = _project.DEFAULT_PROJECT_NAME
# 任务归属「未分类」时写进 state["project_id"] 的值就是系统项目 UUID。
UNCLASSIFIED_PROJECT_ID = SYSTEM_PROJECT_ID



# ---- CRUD：创建 / 读取 / 更新 / 归档 / 删除 ----

PROJECT_DESCRIPTION_LIMIT = 600
PROJECT_NAME_LIMIT = 80



# 任务正在运行的状态：此时它已经读取过一个项目的记忆，改归属会让同一个任务
# 在两套记忆之间漂移，因此这些状态一律拒绝移动。
# 集合只有一个来源：`RUNTIME_ACTIVE_STATUSES`（历史上这里曾有一份逐字重复的副本）。
def job_is_active(job_id, state=None):
    """任务是否正在运行（不可改归属）。"""
    # Direct manual review/retranslation owns the same execution lock as a
    # pipeline worker, even when runtime_state still describes the last run.
    # Preserve delete/project guards while those model calls are in flight.
    path = job_dir(job_id) / ".worker.lock"
    if path.is_file():
        execution_lock = _job_lock.acquire(path, blocking=False)
        if execution_lock is None:
            return True
        execution_lock.close()
    try:
        view = build_job_runtime_view(job_id, state)
        status = view.get("runtime_status") or view.get("status")
    except Exception:  # 运行状态不可读时不阻止用户操作，由后续流程兜底
        return False
    return (status in RUNTIME_ACTIVE_STATUSES
            and (status != "paused" or _job_execution_alive(job_id)))



# ================= 翻译 / 修复 / 审校（对齐 localize-anything 的三通道）=================
def _translation_policy(state):
    """Which translator request policy this task uses.

    ``"0.8.4"`` for a task that was already translating when the adaptive prompt
    and sampling landed: its next batch keeps the old prompt, temperature and
    window so a resume does not change behaviour behind the user's back (CX-49).
    New tasks, and tasks that had not started, use ``"0.8.5"`` and record it, so a
    later resume of that task stays on the policy it started with.
    """
    state = state if isinstance(state, dict) else {}
    recorded = str(state.get("translation_policy") or "")
    if recorded in {"0.8.4", "0.8.5"}:
        return recorded
    started = bool(state.get("p1_done")) or any(
        str(pair.get("target") or "").strip() for pair in (state.get("pairs") or [])
        if isinstance(pair, dict))
    return "0.8.4" if started else "0.8.5"


def _translator_system(glossary_text, style_rules, target_lang, *, source_text="",
                       legacy=False, response_format_mode="array"):
    from folith.engine import quality_tuning as _qt
    if legacy:
        return _qt.legacy_translator_system(glossary_text, style_rules, target_lang)
    return _qt.build_translator_system(
        glossary_text, style_rules, target_lang, source_text=source_text,
        response_format_mode=response_format_mode)


def _invoke_llm(call_fn, provider, api_key, model, system_prompt, user_prompt,
                temperature, response_format=None):
    """Call old and new provider/test doubles through one compatibility gate."""
    kwargs = {"temperature": temperature}
    if response_format is not None:
        kwargs["response_format"] = response_format
    try:
        return call_fn(provider, api_key, model, system_prompt, user_prompt, **kwargs)
    except TypeError:
        try:
            return call_fn(provider, api_key, model, system_prompt, user_prompt,
                           temperature=temperature)
        except TypeError:
            return call_fn(provider, api_key, model, system_prompt, user_prompt)


def _native_translation_response_format(provider, model, expected):
    capabilities = _model_roles.provider_capabilities(PROVIDERS, provider, model)
    if capabilities.get("supports_json_schema") and capabilities.get(
            "supports_response_format"):
        return _translation_protocol.json_schema_for_translations(expected)
    if capabilities.get("supports_json_object") and capabilities.get(
            "supports_response_format"):
        return {"type": "json_object"}
    return None


def translate_batch(segments, ctx_prev, ctx_next, glossary_text, style_rules, target_lang,
                    provider, api_key, model, context_packet=None, call_llm_fn=None,
                    prompt_stats=None, result_cache=None, legacy_policy=False,
                    rendered_prompt=None, enforce_alignment=False, max_attempts=3):
    """翻译一个语义批次，返回与 segments 等长的译文列表；失败抛出 RuntimeError。

    ``prompt_stats`` (optional list) collects one compact cost record per real
    provider request: counts and a key fingerprint only, never prompt text.

    ``result_cache`` (optional ``folith.translation_cache.TranslationResultCache``)
    reuses an identical, already-paid computation.  The identity is the rendered
    request itself plus where it goes, so any change that would change what the
    model sees or which model answers — source, glossary, context, style, model,
    endpoint, generation settings — is a miss by construction.  A cache hit
    skips the provider call only; ordering, TM, review and persistence are
    untouched.
    """
    from folith import batch_alignment as _batch_alignment
    from folith.engine import quality_tuning as _qt, translation_retry_helpers as _retry_helpers
    item_label = _batch_alignment.choose_item_tag_label(segments)
    numbered = "\n".join(_context.prompt_item(i, s, label=item_label) for i, s in enumerate(segments))
    source_sample = "\n".join(str(s or "") for s in segments)
    response_format = _native_translation_response_format(provider, model, len(segments))
    fmt_mode = _retry_helpers.format_mode_for_response(response_format)
    render_stats = {}
    if context_packet is not None:
        sys_prompt = _translator_system("", "", target_lang, source_text=source_sample,
                                         legacy=legacy_policy, response_format_mode=fmt_mode)
        if rendered_prompt is not None:
            user_prompt, render_stats = rendered_prompt
        else:
            user_prompt, render_stats = _context.render_context_packet_with_stats(context_packet)
    else:
        sys_prompt = _translator_system(glossary_text, style_rules, target_lang,
                                         source_text=source_sample, legacy=legacy_policy,
                                         response_format_mode=fmt_mode)
        context = ""
        if ctx_prev:
            context += "【前文上下文】：\n" + "\n".join(f"- {s}" for s in ctx_prev) + "\n\n"
        if ctx_next:
            context += "【后文上下文】：\n" + "\n".join(f"- {s}" for s in ctx_next) + "\n\n"
        batch_header = (
            "待翻译段落（按【条目】顺序返回 translations 对象）："
            if fmt_mode == "json_schema"
            else "待翻译段落（按序号返回等长译文数组）："
        )
        if item_label != _batch_alignment.ITEM_TAG_LABEL:
            batch_header += f"\n（控制标签【{item_label} N】仅用于对齐，勿写入译文。）"
        user_prompt = f"{context}{batch_header}\n{numbered}"
        render_stats = {
            "category_chars": {
                "glossary": len(glossary_text or ""),
                "style": len(style_rules or ""),
                "neighbor_context": len(context),
            },
            "source_chars": len(numbered),
        }
    if legacy_policy:
        temp = _qt.LEGACY_TRANSLATION_TEMPERATURE
    else:
        temp = _qt.translation_temperature(
            style_rules or ((context_packet or {}).get("style_rules") if isinstance(context_packet, dict) else ""),
            (context_packet or {}).get("document_profile") if isinstance(context_packet, dict) else None,
        )
    call_fn = call_llm_fn or call_llm
    request_target = getattr(call_fn, "request_target", {})
    cache_key = None
    if result_cache is not None:
        cache_key = _translation_cache.prompt_fingerprint(
            provider=provider, model=model, system_prompt=sys_prompt,
            user_prompt=user_prompt, temperature=temp,
            response_format=response_format,
            route={**effective_request_route(provider, model, role="translation"),
                   # 网关按地址 + 凭据计费与限流：同一模型名换个端点就是另一个服务。
                   **({"base_url": request_target.get("base_url") or effective_request_route(provider, model, role="translation").get("base_url", ""),
                       "credential": _llm_transport.api_key_fingerprint(request_target.get("api_key", api_key))}
                      if provider == "Local Gateway" else {})})
        cached = result_cache.get(cache_key)
        if cached is not None and len(cached) == len(segments) \
                and all(str(item or "").strip() for item in cached):
            cached_report = _batch_alignment.detect_batch_alignment_issues(
                segments, cached, target_lang=target_lang,
                check_cross_segment=bool(enforce_alignment),
                check_ordinal_echo=bool(enforce_alignment))
            if cached_report["ok"]:
                if prompt_stats is not None:
                    prompt_stats.append(_translation_prompt_cost(
                        segments=segments, system_prompt=sys_prompt,
                        user_prompt=user_prompt, render_stats=render_stats,
                        attempt=0, output_chars=sum(len(item) for item in cached),
                        cache="hit"))
                # Older cache entries predate the digit rule.
                return _numerals.normalize_targets(list(cached), target_lang)
    # Rate limiting is handled by the shared provider controller: it paces
    # request starts and pushes one cooldown every worker observes, instead of
    # each worker sleeping a fixed 15 s and then stampeding the provider.
    controller = _llm_request_controller(provider, model, request_target.get("api_key", api_key),
                                         base_url=request_target.get("base_url") or None)
    cancel_check = _llm_cancel_check()
    last_err = None
    attempt_limit = max(1, int(max_attempts or 3))
    attempts_used = 0
    for _attempt in range(attempt_limit):
        attempts_used = _attempt + 1
        if _attempt and _runtime_worker_job_id():
            update_runtime_state(
                _runtime_worker_job_id(), on_timeout="skip",
                event=f"翻译请求未完成，正在重试（第 {_attempt + 1}/{attempt_limit} 次尝试）",
                event_name="translation_retry", event_visibility="user",
                event_category="external_wait", phase="retry",
                phase_label=f"正在重试翻译请求（第 {_attempt + 1}/{attempt_limit} 次尝试）",
                operation_id="translation_retry",
                operation_label=f"正在重试翻译请求（第 {_attempt + 1}/{attempt_limit} 次尝试）",
            )
        try:
            with trace.span("model_wait", operation="provider_gate", job_id=_runtime_job_id()):
                controller.acquire(cancel_check)
            previous_cost = getattr(_LLM_CTX, "prompt_cost", None)
            _LLM_CTX.prompt_cost = _translation_prompt_cost(
                segments, sys_prompt, user_prompt, render_stats, _attempt + 1, 0)
            attempt_prompt = _retry_helpers.retry_user_prompt(
                user_prompt, last_err, len(segments), response_format=response_format)
            try:
                res = _invoke_llm(
                    call_fn, provider, api_key, model, sys_prompt, attempt_prompt,
                    temperature=temp, response_format=response_format)
            finally:
                _LLM_CTX.prompt_cost = previous_cost
            controller.note_success()
            targets = _numerals.normalize_targets(
                _translation_protocol.parse_translation_response(
                    res, len(segments), allow_empty_items=True,
                    sources=segments, target_lang=target_lang,
                    check_cross_segment=bool(enforce_alignment),
                    check_ordinal_echo=bool(enforce_alignment)),
                target_lang)
            if result_cache is not None and cache_key is not None \
                    and all(str(item or "").strip() for item in targets):
                # Only a fully parsed, count-matching, alignment-clean batch is
                # cacheable.  A partial, malformed, or misaligned reply never
                # reaches this line.
                result_cache.put(cache_key, targets)
            if prompt_stats is not None:
                prompt_stats.append(_translation_prompt_cost(
                    segments=segments, system_prompt=sys_prompt,
                    user_prompt=user_prompt, render_stats=render_stats,
                    attempt=_attempt + 1, output_chars=len(str(res or "")),
                    cache="miss"))
            return targets
        except Exception as e:
            _workflow_errors.raise_if_fatal(e, _runtime_worker_job_id())
            if "任务已请求取消" in str(e):
                raise
            last_err = e
            backoff = controller.note_rate_limited() if is_rate_limited(e) else 0.0
            # Multi-segment alignment failures fail fast after 2 attempts
            # (1 initial + 1 corrective retry) so translate_stage can recover
            # only the affected scope instead of re-billing the whole batch.
            err_code = getattr(e, "code", "")
            is_multi_align = (
                len(segments) > 1
                and err_code in _batch_alignment.ALIGNMENT_ERROR_CODES
            )
            if _attempt + 1 < attempt_limit and not (is_multi_align and _attempt >= 1):
                trace.record_retry("translation", "translate_batch", _attempt + 2,
                                   backoff, type(e).__name__,
                                   error_kind=_retry_error_kind(e),
                                   job_id=_runtime_job_id())
            elif is_multi_align:
                break

    if prompt_stats is not None:
        prompt_stats.append(_translation_prompt_cost(
            segments=segments, system_prompt=sys_prompt, user_prompt=user_prompt,
            render_stats=render_stats, attempt=attempts_used, output_chars=0, failed=True))
    if last_err is None:
        summary = "模型返回格式异常或数量不匹配"
    elif (provider_error_is_remote(last_err)
            # 内部协议错误自带稳定的 code：走结构化（excerpt 里是回包预览，
            # 绝不落盘）。
            or _plain_identifier(getattr(last_err, "code", None), 64,
                                 (str(api_key or ""),))):
        # CX-11 §1：远端回包绝不字符串化——回显的密钥、正文和路径随之会进入
        # 任务状态/事件/日志/trace。结构化诊断取而代之；异常对象只留在内存。
        # CX-15：本次连接的凭据即使长得像 code/request_id 也不进诊断。
        summary = provider_error_detail(
            last_err, known_secrets=(str(api_key or ""),))
    else:
        # 纯内部异常（模拟故障、我们自己的断言文本）没见过任何回包：保留
        # 原文，按本次连接的已知凭据脱敏（CX-12：普通自定义凭据没有形状）。
        summary = redact_error_text(
            str(last_err), known_secrets=(str(api_key or ""),))[:500]
    raised = RuntimeError(f"批次翻译失败（{len(segments)} 段）：{summary}")
    if getattr(last_err, "code", "") in _batch_alignment.ALIGNMENT_ERROR_CODES:
        raised.error_code = str(last_err.code)
        raised.affected_indexes = tuple(getattr(last_err, "affected_indexes", ()))
        raised.localized = bool(getattr(last_err, "localized", False))
        raised.parsed_items = getattr(last_err, "parsed_items", None)
        raised.attempts_used = attempts_used
    raise raised


DYNAMIC_CONTEXT_RECORD_LIMIT = 600


def _record_dynamic_context_batch(state, batch_index, offset, segment_count, packet):
    """Append one compact experimental record for a dynamic_v2 batch.

    Counts, candidate ids and provenance only: never prompt text, never secrets.
    Bounded so an experimental run cannot bloat persisted job state.
    """
    diagnostics = (packet or {}).get("dynamic_diagnostics") or {}
    if not diagnostics:
        return None
    try:
        rendered, render_stats = _context.render_context_packet_with_stats(packet)
        prompt_chars = len(rendered)
        category_chars = dict(render_stats.get("category_chars") or {})
    except Exception:
        prompt_chars = 0
        category_chars = {}
    try:
        source_chars = sum(len(str(item or ""))
                           for item in (packet or {}).get("current_batch") or [])
    except Exception:
        source_chars = 0
    record = {
        "batch": int(batch_index),
        "offset": int(offset),
        "segment_count": int(segment_count),
        "experiment_id": diagnostics.get("experiment_id") or "",
        "context_mode": "dynamic_v2",
        "context_budget_tokens": int(diagnostics.get("context_budget_tokens") or 0),
        "offline": bool(diagnostics.get("offline")),
        "ablations": list(diagnostics.get("ablations") or []),
        "candidate_counts": dict(diagnostics.get("candidate_counts") or {}),
        "selected_ids": list(diagnostics.get("selected_ids") or []),
        "selected_by_source": {
            key: list(value) for key, value
            in (diagnostics.get("selected_by_source") or {}).items()},
        "selected_tokens_by_source": dict(
            diagnostics.get("selected_tokens_by_source") or {}),
        "total_selected_tokens": int(diagnostics.get("selected_tokens_total") or 0),
        "rejected_count": int(diagnostics.get("rejected_count") or 0),
        "mandatory_over_budget": bool(diagnostics.get("mandatory_over_budget")),
        "dedupe_removed_count": int(diagnostics.get("dedupe_removed_count") or 0),
        "fallback": bool(diagnostics.get("fallback")),
        "fallback_reason": str(diagnostics.get("fallback_reason") or ""),
        "distant_stats": dict(diagnostics.get("distant_stats") or {}),
        "distant_retrieved": int(diagnostics.get("distant_retrieved") or 0),
        "distant_selected": int(diagnostics.get("distant_selected") or 0),
        "selected_scores": dict(diagnostics.get("selected_scores") or {}),
        "profile": dict(diagnostics.get("profile") or {}),
        "source_chars": int(source_chars),
        "context_chars": int(render_stats.get("context_prefix_chars") or 0)
        if prompt_chars else 0,
        "prompt_chars": int(prompt_chars),
        "prompt_tokens_estimate": _usage_estimate(prompt_chars),
        "source_tokens_estimate": _usage_estimate(source_chars),
        "batch_source_tokens": _usage_estimate(source_chars),
        "wall_s": 0.0,
        "category_chars": category_chars,
    }
    records = state.setdefault("dynamic_context_records", [])
    if not isinstance(records, list):
        records = []
        state["dynamic_context_records"] = records
    records.append(record)
    if len(records) > DYNAMIC_CONTEXT_RECORD_LIMIT:
        del records[:len(records) - DYNAMIC_CONTEXT_RECORD_LIMIT]
    return record


def _usage_estimate(chars):
    """ceil(chars / 4) using the shared usage-ledger estimator."""
    try:
        return int(_usage.estimate_tokens(chars))
    except Exception:
        return 0


def _translation_prompt_cost(segments, system_prompt, user_prompt, render_stats,
                             attempt, output_chars, failed=False, cache="miss"):
    """One compact, text-free prompt cost record for a translation request.

    Counts only.  The prompt text itself is never stored or logged here, so this
    stays usable under the existing privacy/debug conventions.
    """
    category_chars = dict((render_stats or {}).get("category_chars") or {})
    system_chars = len(str(system_prompt or ""))
    user_chars = len(str(user_prompt or ""))
    categories = {
        "instructions": system_chars,
        "source": int((render_stats or {}).get("source_chars") or 0),
    }
    for name, chars in category_chars.items():
        if name == "source":
            continue
        categories[name] = categories.get(name, 0) + int(chars or 0)
    accounted = sum(categories.values()) - system_chars
    if user_chars > accounted:
        categories["other"] = categories.get("other", 0) + (user_chars - accounted)
    return {
        "segment_count": len(segments),
        "source_chars": sum(len(str(item or "")) for item in segments),
        "prompt_chars": system_chars + user_chars,
        "output_chars": int(output_chars or 0),
        "category_chars": categories,
        "attempt": int(attempt),
        "failed": bool(failed),
        "cache": cache,
    }


def _record_translation_prompt_cost(state, records):
    """Aggregate per-request prompt cost into the job state (counts only).

    Callers hold the stage's commit lock, so this stays a plain accumulation.
    """
    records = [item for item in (records or []) if isinstance(item, dict)]
    if not records:
        return
    sink = state.setdefault("translation_prompt_cost", {
        "requests": 0, "failed_requests": 0, "segments": 0,
        "prompt_chars": 0, "output_chars": 0, "source_chars": 0,
        "cache_hits": 0, "cache_misses": 0,
        "category_chars": {}, "requests_by_segment_count": {},
    })
    for item in records:
        sink["requests"] = int(sink.get("requests") or 0) + 1
        if item.get("failed"):
            sink["failed_requests"] = int(sink.get("failed_requests") or 0) + 1
        if str(item.get("cache") or "") == "hit":
            sink["cache_hits"] = int(sink.get("cache_hits") or 0) + 1
        else:
            sink["cache_misses"] = int(sink.get("cache_misses") or 0) + 1
        for key in ("segments", "prompt_chars", "output_chars", "source_chars"):
            source_key = "segment_count" if key == "segments" else key
            sink[key] = int(sink.get(key) or 0) + int(item.get(source_key) or 0)
        for name, chars in (item.get("category_chars") or {}).items():
            bucket = sink.setdefault("category_chars", {})
            bucket[name] = int(bucket.get(name) or 0) + int(chars or 0)
        counts = sink.setdefault("requests_by_segment_count", {})
        size = str(int(item.get("segment_count") or 0))
        counts[size] = int(counts.get(size) or 0) + 1


def repair_batch(sources, targets, findings, glossary_text, style_rules, target_lang,
                 provider, api_key, model, call_llm_fn=None, *,
                 context_packet=None, ctx_prev=None, ctx_next=None,
                 legacy_policy=False, enforce_alignment=False):
    """根据确定性检查发现的问题自动修复一批译文；返回与 sources 等长的译文列表。"""
    from folith.engine import quality_tuning as _qt, translation_retry_helpers as _retry_helpers
    response_format = _native_translation_response_format(provider, model, len(sources))
    fmt_mode = _retry_helpers.format_mode_for_response(response_format)
    sys_prompt = _translator_system(
        glossary_text, style_rules, target_lang,
        source_text="\n".join(str(s or "") for s in sources),
        legacy=legacy_policy, response_format_mode=fmt_mode)
    repair_ctx = "" if legacy_policy else _qt.format_repair_context(
        context_packet=context_packet, ctx_prev=ctx_prev, ctx_next=ctx_next)
    user_prompt = _retry_helpers.build_repair_user_prompt(
        sources, targets, findings, repair_ctx, fmt_mode)
    call_fn = call_llm_fn or call_llm
    controller = _llm_request_controller(provider, model)
    cancel_check = _llm_cancel_check()
    last_err = None
    for _attempt in range(3):
        try:
            with trace.span("model_wait", operation="provider_gate", job_id=_runtime_job_id()):
                controller.acquire(cancel_check)
            attempt_prompt = _retry_helpers.retry_user_prompt(
                user_prompt, last_err, len(sources), response_format=response_format)
            with llm_call_purpose("翻译修复", operation_id="repair"):
                res = _invoke_llm(
                    call_fn, provider, api_key, model, sys_prompt, attempt_prompt,
                    temperature=0.2, response_format=response_format)
            controller.note_success()
            arr = _translation_protocol.parse_translation_response(
                res, len(sources), sources=sources, target_lang=target_lang,
                check_cross_segment=bool(enforce_alignment),
                check_ordinal_echo=bool(enforce_alignment))
            return [_numerals.normalize_digits(clean_xml_chars(item).strip(), target_lang)
                    for item in arr]
        except Exception as e:
            if _privacy_mode.is_privacy_blocked_error(e) or "任务已请求取消" in str(e) \
                    or getattr(e, "reason", None) == "usage_cap_reached":
                raise
            last_err = e
            if is_rate_limited(e):
                controller.note_rate_limited()
    raise RuntimeError("自动修复失败：模型返回格式异常")


def review_translation_batch(sources, targets, glossary_text, style_rules, target_lang,
                             provider, api_key, model):
    """独立审校一个批次（与翻译分离的 prompt/上下文），返回 (findings, failed)。"""
    numbered = "\n".join(
        f"{i + 1}. 原文：{s}\n   译文：{t}" for i, (s, t) in enumerate(zip(sources, targets)))
    sys_prompt = (f"你是一位独立的翻译审校专家，负责审查机器译文。请检查：语义准确性、术语一致性、"
                  f"漏译/增译、目标语言自然度与风格。只报告真实存在的问题，"
                  f"不要为低风险或主观偏好制造 finding。\n"
                  f"severity 只允许以下三种：blocking（结构/占位符/语义严重错误）、"
                  f"actionable（应修正的问题）、informational（建议）。\n"
                  "如果整批译文没有问题，请严格返回空数组 []，不要输出任何 informational 备注。\n"
                  f"{glossary_text}\n"
                  f"{style_rules}\n"
                  '请严格输出 JSON 数组，每项格式：{"segment_index": 0, "severity": "actionable", '
                  '"reason": "问题说明", "suggested_target": "可选：修正后的译文"}')
    user_prompt = f"待审校段落（目标语言：{target_lang}）：\n{numbered}"
    controller = _llm_request_controller(provider, model)
    cancel_check = _llm_cancel_check()
    for _attempt in range(3):
        try:
            with trace.span("model_wait", operation="provider_gate", job_id=_runtime_job_id()):
                controller.acquire(cancel_check)
            res = call_llm(provider, api_key, model, sys_prompt, user_prompt, temperature=0.2)
            controller.note_success()
            arr = parse_json_array(res)
            if arr is None:
                return [], True
            return arr, False
        except Exception as e:
            if _privacy_mode.is_privacy_blocked_error(e) or "任务已请求取消" in str(e):
                raise
            if is_rate_limited(e):
                controller.note_rate_limited()
            else:
                break
    return [], True


# ================= 自动标注（三色学习重点）=================
# 红=生僻词/难词；黄=专业名词（特殊译法）；青绿=翻译难点句（特别译法）。
ANNOT_BATCH_SIZE = 10
ANNOTATION_TEMPERATURE = 0.2
ANNOT_MAX_PER_SEG = {"rare": 3, "domain": 3, "hard": 2}

# 常用英语词表（en_50k 字幕语料前 14000 词），用于把 LLM 滥标的"生僻词"挡回去
_DATA_DIR = Path(_models.__file__).resolve().parent / "resources"
_COMMON_WORDS = None


def _common_words():
    global _COMMON_WORDS
    if _COMMON_WORDS is None:
        try:
            _COMMON_WORDS = set(
                _DATA_DIR.joinpath("en_common.txt").read_text(encoding="utf-8").splitlines())
        except OSError:
            _COMMON_WORDS = set()
    return _COMMON_WORDS


_INFLECTION_SUFFIXES = (("ily", "y"), ("ness", ""), ("ment", ""), ("tion", ""),
                        ("sion", ""), ("ing", ""), ("ed", ""), ("er", ""),
                        ("est", ""), ("es", ""), ("ly", ""), ("s", ""))


def _base_form(word):
    """词形还原（一次）：grinning->grin、speedily->speedy、boxes->box。"""
    w = word
    for suffix, repl in _INFLECTION_SUFFIXES:
        if w.endswith(suffix) and len(w) > len(suffix) + 2:
            w = w[:-len(suffix)] + repl
            break
    if len(w) > 3 and w[-1] == w[-2] and w[-1] not in "eio":
        w = w[:-1]  # grinning -> grinn -> grin
    return w


def _is_common_word(token):
    """token 或其词形还原是否在常用词表内。"""
    common = _common_words()
    if not common:
        return False
    w = token.lower().strip('"\'(),;:!?')
    if not w:
        return True
    if w in common:
        return True
    base = _base_form(w)
    return base != w and base in common


_KINSHIP_TITLE_RE = re.compile(
    r"^(?:grandma|grandpa|grandmother|grandfather|aunt|uncle|mr|mrs|ms|dr|sir|lady|lord|"
    r"mother|father|mom|dad|brother|sister|captain|colonel|major|general|rabbi|"
    r"professor|doctor)\b", re.IGNORECASE)


def _rare_ok(span_text, token_freq):
    """生僻词门槛：单 token、非常用词（含词形还原）、全书出现次数少。"""
    span = (span_text or "").strip()
    if not span or " " in span or "\u00a0" in span:
        return False  # 只接受单词（可带连字符），短语/名句一律不要
    w = span.lower().strip('"\'(),;:!?')
    if len(w) < 4:
        return False
    if _is_common_word(w):
        return False
    if token_freq.get(w, 0) >= 8:
        return False  # 全书反复出现的词不算生僻
    return True


_COMMON_STOP_TERMS = {
    # 常见国家名
    "germany", "france", "china", "japan", "united states", "usa", "uk",
    "united kingdom", "russia", "italy", "spain", "canada", "australia",
    "india", "brazil", "egypt", "israel", "syria", "jordan", "lebanon",
    "iran", "iraq", "saudi arabia", "turkey", "greece", "poland", "ukraine",
    "sweden", "norway", "finland", "denmark", "netherlands", "belgium",
    "switzerland", "austria", "portugal", "mexico", "argentina", "korea",
    "vietnam", "thailand", "singapore",
    # 洲与大区
    "europe", "asia", "america", "africa", "middle east", "latin america",
    # 常见城市与通识地理实体
    "beijing", "shanghai", "berlin", "paris", "london", "tokyo",
    "new york", "washington", "jerusalem", "tel aviv", "cairo", "damascus",
    "amman", "beirut", "baghdad", "tehran", "rome", "athens", "moscow",
    "california", "texas", "sinai", "negev",
    # 通识宗教/神学通用词
    "god", "lord",
}

_COMMON_FIRST_NAMES = {
    # 常用英美/希伯来/国际人名
    "sarah", "yaakov", "david", "john", "michael", "mary", "james", "robert",
    "william", "joseph", "charles", "thomas", "daniel", "matthew", "anthony",
    "mark", "paul", "andrew", "joshua", "george", "edward", "brian", "kevin",
    "ronald", "timothy", "jason", "jeffrey", "ryan", "jacob", "gary", "nicholas",
    "eric", "jonathan", "stephen", "larry", "justin", "scott", "brandon",
    "benjamin", "samuel", "gregory", "alexander", "patrick", "frank", "jack",
    "adam", "peter", "henry", "ethan", "jeremy", "walter", "christian", "noah",
    "arthur", "jesse", "dylan", "bryan", "joe", "alan", "philip", "louis",
    "nadav", "moran", "ralik", "anat", "haggai", "ora", "avsha", "esti", "maya",
    "antoine", "evan", "gordon", "mageni", "ze’ev", "ze'ev", "raz", "oron",
    "yarden", "ilan", "ramon", "udi", "ben-amitai", "chemi", "ami", "yossik",
    "patchi", "uri", "yotam", "dan", "shuki", "danni", "yossi", "gabi", "moti",
}

_CHINESE_KINSHIP_TITLES = (
    "爷爷", "奶奶", "姥爷", "姥姥", "叔叔", "阿姨", "伯父", "伯母", "舅舅", "舅妈",
    "父亲", "母亲", "爸爸", "妈妈", "哥哥", "弟弟", "姐姐", "妹妹",
    "先生", "女士", "夫人", "小姐", "神父", "拉比", "牧师", "教授", "医生"
)

_NON_PERSON_SUFFIXES = (
    "节", "日", "市", "省", "州", "国", "湖", "山", "海", "洋", "岛", "湾",
    "条约", "协定", "行动", "计划", "公司", "战", "战争", "军", "队", "法案",
    "书", "篇", "卷", "号", "机", "弹", "炮", "服", "路", "桥", "门", "网", "图"
)

_GENERIC_CLASSIFIERS = {
    "kibbutz", "mount", "mt", "lake", "river", "sea", "fort", "port",
    "cape", "saint", "st", "valley", "bay", "camp", "gulf"
}


def _is_person_name(src_text, tgt_text=""):
    """判断是否为人物姓名或称谓（严禁作为专业术语标注）。"""
    s = (src_text or "").strip()
    t = (tgt_text or "").strip()
    if not s and not t:
        return False
    # 1. 英语称谓前缀（如 Grandpa Yaakov, Grandma Sarah, Mr. Smith）
    if _KINSHIP_TITLE_RE.search(s):
        return True
    # 2. 中文称谓后缀/包含（如 雅科夫爷爷、萨拉奶奶）
    if any(k in t for k in _CHINESE_KINSHIP_TITLES):
        return True
    # 3. 中文音译人名（由 2-4 个音译段用·或•连接，如“莎拉·马格尼”、“泽埃夫·拉兹”、“伊兰·拉蒙”、“乌迪·本-阿米泰”）
    if t and "《" not in t and "》" not in t:
        if not any(t.endswith(sfx) for sfx in _NON_PERSON_SUFFIXES):
            if re.fullmatch(r"[\u4e00-\u9fa5]{1,4}(?:[·•][\u4e00-\u9fa5\-]{1,5}){1,3}", t):
                return True
    # 4. 英文人名库匹配（1-3个词，包含人名库词汇且非军事/装备术语）
    toks = re.findall(r"[A-Za-z]+(?:['’\-][A-Za-z]+)*", s.lower())
    if toks and len(toks) <= 3:
        if any(tok in _COMMON_FIRST_NAMES for tok in toks):
            if not any(tok in {"war", "operation", "air", "missile", "jet", "force", "army", "corps", "wing", "squadron"} for tok in toks):
                return True
    return False


def _is_split_proper_noun(src_span, src_text):
    """检测标注片段是否为一个复合专名/地名短语的一部分（如 Kibbutz Geva 中仅标了 Kibbutz）。"""
    if not src_span or not src_text:
        return False
    s_start, s_end = src_span
    span_str = src_text[s_start:s_end].strip()
    if span_str.lower() in _GENERIC_CLASSIFIERS:
        after = src_text[s_end:]
        m_after = re.match(r"^\s+([A-Z][a-z]+)", after)
        before = src_text[:s_start]
        m_before = re.search(r"([A-Z][a-z]+)\s+$", before)
        if m_after or m_before:
            return True
    return False


_PRONOUN_OR_CONVERSATIONAL = {
    "you", "i", "we", "my", "your", "our", "ours", "them", "us", "me",
    "don't", "doesn't", "didn't", "won't", "can't", "please", "shall"
}


def _domain_ok(span_text, tgt_text=""):
    """专业名词门槛：称谓+人名、通识地名、全常用词短语、过长标题/句子不算专业名词。"""
    span = (span_text or "").strip()
    if not span:
        return False
    if span.lower() in _COMMON_STOP_TERMS:
        return False
    if _is_person_name(span, tgt_text):
        return False
    tokens = re.findall(r"[A-Za-z]+(?:['’\-][A-Za-z]+)*", span)
    if not tokens:
        return False
    if len(tokens) > 5 or len(span) > 40:
        return False  # 术语不应是长句或整行标题
    if any(t.lower().replace("’", "'") in _PRONOUN_OR_CONVERSATIONAL for t in tokens):
        return False  # 包含人称代词或祈使口语的句子/标题严禁标为术语
    if all(_is_common_word(t) for t in tokens):
        return False  # Translation from Hebrew 之类全是常用词
    return True


def _hard_ok(span_text, full_source_text):
    """难点句门槛：
    1. 必须是具体有特殊句式/翻译技巧的短语或分句，严禁将整段长文粗暴全量标记；
    2. 片段长度不能过长（超过 120 字符的整段/长句染色失去重点意义）。
    """
    span = (span_text or "").strip()
    if not span:
        return False
    full = (full_source_text or "").strip()
    if len(full) > 35 and len(span) >= len(full) * 0.8:
        return False
    if len(span) > 120:
        return False
    return True


def _normalize_annotations(annotations):
    """标注字典键归一化：JSON 落盘后键变字符串，统一回 int；越界/非列表值丢弃。

    这是本项目反复踩过的坑（标注渲染、过滤、续跑三处各自处理过一次），
    统一入口避免再次各修各的。
    """
    out = {}
    for k, v in (annotations or {}).items():
        try:
            gi = int(k)
        except (TypeError, ValueError):
            continue
        if isinstance(v, list):
            out[gi] = v
    return out


def _clean_annotations(annotations, pairs):
    """过滤 + 去重 + 数量上限；术语表覆盖与模型识别统一经过门槛控制。"""
    token_freq = {}
    for pr in pairs:
        for tok in re.findall(r"[A-Za-z]+", pr["source"].lower()):
            token_freq[tok] = token_freq.get(tok, 0) + 1
    cleaned = {}
    term_counts = {}
    for gi, items in _normalize_annotations(annotations).items():
        if not (0 <= gi < len(pairs)):
            continue  # 段已被删除等场景：越界键丢弃
        src_text = pairs[gi]["source"]
        seen, kept, counts = set(), [], {"rare": 0, "domain": 0, "hard": 0}
        for it in items:
            atype = it["type"]
            s_span = it.get("src_span")
            t_span = it.get("tgt_span")
            span_text = src_text[s_span[0]:s_span[1]] if s_span else ""
            tgt_text = pairs[gi]["target"][t_span[0]:t_span[1]] if t_span and 0 <= t_span[0] < t_span[1] <= len(pairs[gi]["target"]) else ""
            overlay = atype == "domain" and str(it.get("note", "")).startswith("术语：")
            if atype == "rare" and not _rare_ok(span_text, token_freq):
                continue
            if atype == "domain":
                term_from_note = ""
                if overlay:
                    term_from_note = str(it.get("note", "")).split("->")[0].replace("术语：", "").strip().lower()
                if span_text.strip().lower() in _COMMON_STOP_TERMS or term_from_note in _COMMON_STOP_TERMS:
                    continue
                if not _domain_ok(span_text, tgt_text):
                    continue
                if overlay and term_from_note and not _domain_ok(term_from_note, tgt_text):
                    continue
                if _is_split_proper_noun(s_span, src_text):
                    continue
                tokens = re.findall(r"[A-Za-z]+(?:['’\-][A-Za-z]+)*", span_text)
                if len(tokens) > 5 or len(span_text) > 40:
                    continue
                term_key = (term_from_note or span_text).strip().lower()
                if term_counts.get(term_key, 0) >= 2:
                    continue
            if atype == "hard" and not _hard_ok(span_text, src_text):
                continue
            key = (atype, tuple(s_span) if s_span else None,
                   tuple(it["tgt_span"]) if it.get("tgt_span") else None)
            if key in seen:
                continue
            seen.add(key)
            if counts[atype] >= ANNOT_MAX_PER_SEG[atype]:
                continue
            counts[atype] += 1
            if atype == "domain":
                term_key = span_text.strip().lower()
                term_counts[term_key] = term_counts.get(term_key, 0) + 1
            kept.append(it)
        if kept:
            cleaned[gi] = kept
    return cleaned


def _annotator_system(target_lang):
    return (f"你是一位翻译教学专家与专业的双语对照审阅专家。请从下列{target_lang}双语对照中，极为克制地标注三类学习与审阅重点（宁缺毋滥，每段若无真正亮点则不标）：\n"
            "1. rare：极度低频的生僻词（英语母语者也罕见的单词，最多一个带连字符复合词，如 chicory、cacophony）。"
            "严禁标注任何常用词或短语。\n"
            "2. domain：高价值核心专业术语（译文采用了行业规范/约定俗成的专名译法）。"
            "仅限 1-4 个单词的行业核心术语短语（如 Urban Air Mobility、propulsion systems、anti-aircraft guns）；"
            "【特别警告】：严禁标注任何人物姓名或亲属称谓（如 Grandpa Yaakov、Grandma Sarah、Ze'ev Raz 等人物名字一律严禁标为术语）；"
            "严禁标注常见国家/城市/行政区地名（如 Egypt、Germany、Paris、California）；"
            "严禁将专名短语/复合实体截断只标一半（例如当原文为具体地名、机构或专名如 Kibbutz Geva 时，严禁仅挑出 Kibbutz 等通用词素导致实体被切断）；"
            "严禁标注普通短语、整句标题或常用词。\n"
            "3. hard：采用了精妙翻译技巧的具体短语或从句（如后置定语分词前置、主动被动转换、倒装语序重组）。"
            "【特别警告】：hard 必须是具体的短语或分句（不超过 15 个英文单词），严禁标注整个长句，严禁标注整段文字！"
            "如果是词汇层面的普通选词，严禁标为 hard！普通直译句一律不标。\n"
            "规则：\n"
            "- 严格追求高质量与少而精：绝大多数普通段落应该返回空，每个段落最多 1 个 rare、1 个 domain、1 个 hard；\n"
            "- src 必须是原文中完整词或短语片段（严禁截断单词，西文字词必须包含完整单词边界），tgt 必须是对应译文中的完整字符串片段；\n"
            "- note 用一句话简短说明标注理由或所用译法；\n"
            '严格输出 JSON 数组，每项格式：{"seg": 1, "type": "rare", "src": "...", '
            '"tgt": "...", "note": "..."}。seg 为段落序号（从 1 开始）。不要输出任何解释文字。')


class AnnotationBatchResult(list):
    """An empty successful response differs from an unavailable annotation."""
    def __init__(self, items=(), *, status="success", error=""):
        super().__init__(items)
        self.status = status
        self.error = error


def _annotation_prompts(pairs_slice, target_lang):
    numbered = "\n\n".join(
        f"--- 段落 {i + 1} ---\n原文：{p['source']}\n译文：{p['target']}"
        for i, p in enumerate(pairs_slice))
    return _annotator_system(target_lang), f"待标注双语段落：\n{numbered}"


def _annotation_request_fingerprint(pairs, indexes, target_lang, provider, model):
    from folith.annotation_staging import compute_batch_fingerprint
    prompts = _annotation_prompts([pairs[i] for i in indexes], target_lang)
    return compute_batch_fingerprint(
        pairs, target_lang, model, eligible_indexes=indexes,
        request_context={"provider": provider,
                         "route": effective_request_route(provider, model, role="annotation"),
                         "prompts": prompts, "temperature": ANNOTATION_TEMPERATURE})


def annotate_batch(pairs_slice, target_lang, provider, api_key, model):
    """标注一个批次，返回 [{seg, type, src, tgt, note}]（seg 为 0 基）。"""
    sys_prompt, user_prompt = _annotation_prompts(pairs_slice, target_lang)
    controller = _llm_request_controller(provider, model)
    cancel_check = _llm_cancel_check()
    for _attempt in range(3):
        try:
            with trace.span("model_wait", operation="provider_gate", job_id=_runtime_job_id()):
                controller.acquire(cancel_check)
            _annotation_fail_stop_check()
            res = _usage.capped(call_llm)(provider, api_key, model, sys_prompt, user_prompt,
                           temperature=ANNOTATION_TEMPERATURE,
                           base_url=getattr(_LLM_CTX, "annotation_base_url", None))
            controller.note_success()
            arr = parse_json_array(res)
            if arr is None:
                return AnnotationBatchResult(status="parse_failed", error="模型未返回标注数组")
            out = []
            for item in arr:
                if not isinstance(item, dict):
                    continue
                seg = item.get("seg")
                if not isinstance(seg, int) or not (1 <= seg <= len(pairs_slice)):
                    continue
                atype = item.get("type")
                if atype not in ANNOTATION_COLORS:
                    continue
                src = str(item.get("src") or "").strip()
                tgt = str(item.get("tgt") or "").strip()
                note = str(item.get("note") or "").strip()
                if not src:
                    continue
                out.append({"seg": seg - 1, "type": atype, "src": src,
                            "tgt": tgt, "note": note})
            if arr and not out:
                return AnnotationBatchResult(status="parse_failed", error="标注字段或段落索引无效")
            return AnnotationBatchResult(out, status="success" if out else "empty")
        except Exception as e:
            _workflow_errors.raise_if_fatal(e, _runtime_worker_job_id())
            if "请求取消" in str(e):
                raise
            if is_rate_limited(e):
                # Shared provider cooldown instead of a local fixed sleep, so
                # annotation retries cannot stampede alongside translation.
                backoff = controller.note_rate_limited()
                if _attempt < 2:
                    trace.record_retry("annotation", "annotate_batch", _attempt + 2,
                                       backoff, type(e).__name__,
                                       error_kind=_retry_error_kind(e),
                                       job_id=_runtime_job_id())
                continue
            # CX-20: no raw exception text into annotation state (a relay reply
            # can echo credentials/document text). Classified provider copy, else
            # the exception class name.
            try:
                _status = provider_error_status(e)
                _detail = (_status.get("message")
                           if _status.get("status") != "unknown"
                           else type(e).__name__)
            except Exception:  # noqa: BLE001 - diagnosis must never raise
                _detail = type(e).__name__
            return AnnotationBatchResult(status="request_failed",
                                         error=str(_detail or type(e).__name__)[:500])
    return AnnotationBatchResult(status="request_failed", error="请求限流，重试次数已用尽")


def _compose_spans(spans, text_len):
    """按边界切分 + 优先级（rare>domain>hard）覆盖，返回互不重叠的 (start,end,type) 列表。

    难点句常覆盖整段，词级标注嵌在其中：切到所有起点/终点后，每段取覆盖它的最高优先级。
    """
    priority = {"rare": 0, "domain": 1, "hard": 2}
    clipped = []
    for s, e, t in spans:
        s = max(0, min(int(s), text_len))
        e = max(s, min(int(e), text_len))
        if s < e:
            clipped.append((s, e, t))
    if not clipped:
        return []
    bounds = sorted({0, text_len} | {x for s, e, _ in clipped for x in (s, e)})
    composed = []
    for a, b in zip(bounds, bounds[1:]):
        if a >= b:
            continue
        mid = (a + b) / 2
        covering = [(priority[t], t) for s, e, t in clipped if s <= mid < e]
        if covering:
            composed.append((a, b, min(covering)[1]))
    return composed


def _batch_timing(job_id, stage, batch_id, phase, **metadata):
    run = trace.get_active_run(job_id)
    if run:
        run.record_point("batch_timing", stage=stage, batch_id=batch_id, phase=phase, **metadata)


def _release_dead_pool_clients():
    """Close pooled LLM clients owned by executor threads that have exited.

    Clients are pooled per thread, and a ``ThreadPoolExecutor`` worker never
    runs the per-worker cleanup, so call this once a pool has shut down
    (its threads joined) or every run would leave its workers' sockets open.
    """
    try:
        _llm_transport.get_registry().prune_dead_threads()
    except Exception:  # noqa: BLE001 - cleanup must not mask the run's outcome
        pass


def _annotation_results(tasks, job_id, provider, api_key, model, target_lang, workers,
                        *, capacity=4, ordered_refill=False, base_url=None):
    """Bounded requests with durable ready staging (Phase 3 P1a).

    * Workers are strictly bounded (active workers <= workers <= 2);
    * Outstanding capacity (active + uncommitted ready) is bounded (default 4);
    * Completed worker results are durably staged to disk before yielding;
    * On restart/resume, valid staged results matching current inputs are reused
      without issuing duplicate LLM calls;
    * Yields sequentially to the consumer for ordered, durable commit.
    """
    from folith.annotation_staging import (
        AnnotationFailStop,
        load_staged_annotation,
        save_staged_annotation,
    )

    inherited_base = getattr(_LLM_CTX, "base_url", None)
    inherited_reasoning = getattr(_LLM_CTX, "reasoning_effort", None)
    inherited_modes = getattr(_LLM_CTX, "reasoning_modes", None)
    endpoint = (resolve_openai_base_url(provider, base_url) if
                (PROVIDERS.get(provider) or {}).get("kind") != "gemini" else None)
    failure = AnnotationFailStop()

    def request(task):
        bi, offset, pairs, indexes = task
        _RUNTIME_CTX.job_id = job_id
        _RUNTIME_CTX.annotation_fail_stop = failure
        _LLM_CTX.base_url = inherited_base
        _LLM_CTX.annotation_base_url = endpoint
        _LLM_CTX.reasoning_effort = inherited_reasoning
        _LLM_CTX.reasoning_modes = inherited_modes
        _LLM_CTX.batch_id = bi + 1
        _LLM_CTX.input_segments = len(indexes)
        token = _usage.CURRENT_ROLE.set("annotation")
        _batch_timing(job_id, "annotation", bi + 1, "worker_started", segment_count=len(pairs))
        try:
            if job_id:
                _runtime_pause_checkpoint(job_id)
                if _runtime_cancel_requested(job_id):
                    raise RuntimeError("任务已请求取消")

            snapshot_pairs = [dict(pair) for pair in pairs]
            fingerprint = _annotation_request_fingerprint(
                snapshot_pairs, indexes, target_lang, provider, model)
            if job_id and indexes:
                staged = load_staged_annotation(job_id, offset, fingerprint)
                if staged is not None:
                    _batch_timing(job_id, "annotation", bi + 1, "result_ready", staged_replay=True)
                    staged.input_fingerprint = fingerprint
                    return task, staged

            with trace.span("annotation", operation="batch", job_id=job_id,
                            metadata={"batch_id": bi + 1, "offset": offset, "segment_count": len(pairs)}):
                # 用途标注（#167 / Phase 3）：标注批次在事件里与翻译批次区分开。
                with llm_call_purpose(f"自动标注批次 #{bi + 1}", operation_id="annotation"):
                    items = annotate_batch([snapshot_pairs[i] for i in indexes], target_lang, provider, api_key, model) if indexes else None

            if items is not None:
                if not isinstance(items, AnnotationBatchResult):
                    items = AnnotationBatchResult(items, status="success" if items else "empty")
                items.input_fingerprint = fingerprint
                if job_id and indexes and items.status in {"success", "empty"}:
                    if not save_staged_annotation(job_id, offset, bi, items, fingerprint):
                        raise _workflow_errors.AnnotationStagingError(
                            OSError("暂存写入未确认，请检查磁盘后重试"))

            _batch_timing(job_id, "annotation", bi + 1, "result_ready")
            return task, items
        except BaseException as exc:
            if isinstance(exc, _workflow_errors.AnnotationStagingError):
                failure.fail(exc)
            _batch_timing(job_id, "annotation", bi + 1, "worker_failed", error_type=type(exc).__name__)
            failure.check()
            raise
        finally:
            _usage.CURRENT_ROLE.reset(token)
            _RUNTIME_CTX.__dict__.clear()
            _LLM_CTX.__dict__.clear()

    workers = max(1, min(2, int(workers or 2)))
    capacity = max(workers, min(4, int(capacity or 4)))
    pending = {}
    ready = {}
    submitted = 0
    committed = 0

    previous_failure = getattr(_RUNTIME_CTX, "annotation_fail_stop", None)
    previous_endpoint = getattr(_LLM_CTX, "annotation_base_url", None)
    _RUNTIME_CTX.annotation_fail_stop = failure
    _LLM_CTX.annotation_base_url = endpoint
    try:
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="ft-annot") as executor:
            if ordered_refill:
                # Explicit rollback to the original ordered consumer/refill
                # algorithm. Staging and commit acknowledgement stay enabled.
                ordered_pending = {}
                def submit_ordered(i):
                    if job_id:
                        _runtime_pause_checkpoint(job_id)
                        if _runtime_cancel_requested(job_id):
                            raise RuntimeError("任务已请求取消")
                    _batch_timing(job_id, "annotation", tasks[i][0] + 1, "queued")
                    ordered_pending[i] = executor.submit(request, tasks[i])
                try:
                    for i in range(min(workers, len(tasks))):
                        submit_ordered(i)
                    for i in range(len(tasks)):
                        if job_id:
                            _runtime_pause_checkpoint(job_id)
                            if _runtime_cancel_requested(job_id):
                                raise RuntimeError("任务已请求取消")
                        yield ordered_pending.pop(i).result()
                        next_i = i + workers
                        if next_i < len(tasks):
                            submit_ordered(next_i)
                finally:
                    for future in ordered_pending.values():
                        future.cancel()
                return

            def fill():
                nonlocal submitted
                while (submitted < len(tasks)
                       and len(pending) < workers
                       and (submitted - committed) < capacity):
                    if job_id:
                        _runtime_pause_checkpoint(job_id)
                        if _runtime_cancel_requested(job_id):
                            raise RuntimeError("任务已请求取消")
                    t = tasks[submitted]
                    _batch_timing(job_id, "annotation", t[0] + 1, "queued")
                    fut = executor.submit(request, t)
                    pending[fut] = submitted
                    submitted += 1

            try:
                fill()
                while committed < len(tasks):
                    if job_id:
                        _runtime_pause_checkpoint(job_id)
                        if _runtime_cancel_requested(job_id):
                            raise RuntimeError("任务已请求取消")
                    if committed in ready:
                        yield ready.pop(committed)
                        committed += 1
                        fill()
                        continue
                    done, _ = wait(pending, return_when=FIRST_COMPLETED)
                    for future in done:
                        idx = pending.pop(future)
                        ready[idx] = future.result()
                    fill()
                    if committed in ready:
                        yield ready.pop(committed)
                        committed += 1
                        fill()
            finally:
                for future in list(pending.keys()):
                    future.cancel()
    except BaseException:
        # A user cancel or a secondary peer exception may race the first
        # storage failure. After executor join, preserve that original failure.
        failure.check()
        raise
    finally:
        try:
            _release_dead_pool_clients()
        finally:
            if previous_failure is None:
                _RUNTIME_CTX.__dict__.pop("annotation_fail_stop", None)
            else:
                _RUNTIME_CTX.annotation_fail_stop = previous_failure
            if previous_endpoint is None:
                _LLM_CTX.__dict__.pop("annotation_base_url", None)
            else:
                _LLM_CTX.annotation_base_url = previous_endpoint


def _normalize_annotation_scheduler(value):
    mode = str(value or "c2").strip().lower()
    if mode not in {"ordered", "c2", "c4"}:
        raise ValueError("annotation_scheduler 必须是 ordered、c2 或 c4")
    return mode


def annotate_stage(state, job_id, glossary, provider, api_key, model, target_lang,
                   on_caption=None, *, base_url=None):
    """三色自动标注：LLM 识别 + 术语表确定性覆盖（专业名词=黄色必标）。"""
    from folith.annotation_staging import cleanup_staged_temporaries
    if job_id:
        cleanup_staged_temporaries(job_id)
    pairs = state["pairs"]
    quality_report = _audit_source_quality_for_state(state)
    state["source_quality_gate"] = quality_report
    blocked_source_indexes = {
        item.get("segment_index")
        for item in quality_report.get("flags") or []
        if isinstance(item, dict) and isinstance(item.get("segment_index"), int)
    }
    annotations = _normalize_annotations(state.get("annotations"))
    for index in blocked_source_indexes:
        annotations.pop(index, None)
    batch_results = state.setdefault("annotation_batches", {})
    failed_offsets = {int(key) for key, result in batch_results.items()
                      if result.get("status") in {"request_failed", "parse_failed", "stale"}}
    if state.get("annotations_done") and not failed_offsets:
        if blocked_source_indexes:
            state["annotations"] = annotations
            save_job_state(job_id, state)
        return state
    batches = make_batches([p["source"] for p in pairs], batch_size=ANNOT_BATCH_SIZE,
                           max_chars=2600)
    # 断点按“已标注段数”记录（而非批次号），避免批大小调整后续跑错位
    done_offset = state.get("annotations_done_offset") or 0
    start_bi = next((bi for bi, b in enumerate(batches)
                     if sum(len(x) for x in batches[:bi]) >= done_offset), len(batches))
    if done_offset:
        if on_caption:
            on_caption(f"↩️ 从第 {done_offset + 1} 段（批次 {start_bi + 1}/{len(batches)}）继续标注...")
    if job_id:
        update_runtime_state(
            job_id, on_timeout="skip", heartbeat=True, stage="annotation", stage_id="annotation",
            operation="正在标注", operation_id="annotation", operation_label="正在标注",
            stage_progress={"completed": done_offset, "total": len(pairs), "unit": "段"}
        )

    tasks = []
    offset = 0
    for bi, batch in enumerate(batches):
        batch_offset = offset
        offset += len(batch)
        if bi < start_bi and batch_offset not in failed_offsets:
            continue
        slice_pairs = pairs[batch_offset:offset]
        indexes = [i for i in range(len(slice_pairs)) if batch_offset + i not in blocked_source_indexes]
        tasks.append((bi, batch_offset, slice_pairs, indexes))
    workers = min(2, max(1, int((state.get("pipeline_config") or {}).get("translation_concurrency", 2))))
    scheduler = _normalize_annotation_scheduler(
        (state.get("pipeline_config") or {}).get("annotation_scheduler"))
    capacity = 4 if scheduler == "c4" else workers
    run = trace.get_active_run(job_id)
    if run:
        run.record_point("annotation_plan", concurrency=workers, capacity=capacity,
                         scheduler=scheduler, batch_count=len(batches),
                         pending_batch_count=len(tasks), segment_count=len(pairs), batch_size=ANNOT_BATCH_SIZE)
    try:
        options = {"capacity": capacity}
        if base_url is not None:
            options["base_url"] = base_url
        if scheduler == "ordered":
            options["ordered_refill"] = True
        results = _annotation_results(tasks, job_id, provider, api_key, model, target_lang, workers,
                                      **options)
    except TypeError:
        results = _annotation_results(tasks, job_id, provider, api_key, model, target_lang, workers)
    # 1) LLM 标注：请求有界并发，按原批次顺序保存。
    try:
        for (bi, offset, slice_pairs, eligible_local_indexes), items in results:
            if job_id:
                _runtime_pause_checkpoint(job_id)
                if _runtime_cancel_requested(job_id):
                    raise RuntimeError("任务已请求取消")
            if on_caption and bi % 10 == 0:
                on_caption(f"自动标注第 {offset + 1}-{offset + len(slice_pairs)} 段"
                           f"（共 {len(pairs)} 段，批次 {bi + 1}/{len(batches)}）...")
            # The pipeline owns the job lifetime lock. Revalidate the exact
            # request immediately before mutating authoritative annotation state.
            if items is not None and getattr(items, "input_fingerprint", None):
                current_pairs = state["pairs"][offset:offset + len(slice_pairs)]
                current_fingerprint = _annotation_request_fingerprint(
                    current_pairs, eligible_local_indexes, target_lang, provider, model)
                if current_fingerprint != items.input_fingerprint:
                    raise RuntimeError("标注输入已改变，请重新生成当前批次")
            _batch_timing(job_id, "annotation", bi + 1, "commit_started")
            if items is None:
                state["annotations"] = annotations
                state["annotations_done_offset"] = offset + len(slice_pairs)
                save_job_state(job_id, state)
                _batch_timing(job_id, "annotation", bi + 1, "commit_finished")
                continue
            batch_results[str(offset)] = {
                "status": getattr(items, "status", "success" if items else "empty"),
                "error": getattr(items, "error", ""),
                "segment_count": len(slice_pairs),
            }
            if batch_results[str(offset)]["status"] in {"success", "empty"}:
                for gi in range(offset, offset + len(slice_pairs)):
                    annotations.pop(gi, None)
            for item in items:
                local_index = item.get("seg")
                if (not isinstance(local_index, int)
                        or not 0 <= local_index < len(eligible_local_indexes)):
                    continue
                gi = offset + eligible_local_indexes[local_index]
                src, tgt, atype, note = item["src"], item["tgt"], item["type"], item["note"]
                src_span = _find_span(pairs[gi]["source"], src)
                tgt_span = _find_span(pairs[gi]["target"], tgt) if tgt else None
                # 原文片段必须能精确匹配定位，绝不允许整段粗暴兜底；译文未定位时不强制整段染色
                if src_span is None:
                    continue
                annotations.setdefault(gi, []).append(
                    {"type": atype, "src_span": list(src_span),
                     "tgt_span": list(tgt_span) if tgt_span else None, "note": note})
            # 每批落盘：断点粒度 = 一个批次
            state["annotations"] = annotations
            state["annotations_done_offset"] = max(done_offset, offset + len(slice_pairs))
            save_job_state(job_id, state)
            _batch_timing(job_id, "annotation", bi + 1, "commit_finished")
            if job_id:
                from folith.annotation_staging import confirm_staged_annotation
                confirm_staged_annotation(job_id, offset)
                update_runtime_state(
                    job_id, on_timeout="skip", heartbeat=True,
                    stage_progress={"completed": min(offset + len(slice_pairs), len(pairs)),
                                    "total": len(pairs), "unit": "段"}
                )
    finally:
        results.close()

    # 2) 术语表确定性覆盖：专业名词（特殊译法）-> 黄色（受停用词、长度和全文频次控制）
    term_counts = {}
    for gi, pr in enumerate(pairs):
        if gi in blocked_source_indexes:
            continue
        for entry in glossary:
            term = (entry.get("source") or "").strip()
            tgt_term = (entry.get("target") or "").strip()
            term_lower = term.lower()
            if len(term) < 2 or term not in pr["source"]:
                continue
            if not _domain_ok(term, tgt_term):
                continue
            tokens = re.findall(r"[A-Za-z]+(?:['’\-][A-Za-z]+)*", term)
            if len(tokens) > 5 or len(term) > 40:
                continue
            if term_counts.get(term_lower, 0) >= 2:
                continue
            span = _find_span(pr["source"], term)
            tgt_span = _find_span(pr["target"], tgt_term) if tgt_term else None
            if not span or not tgt_span:
                continue
            if _is_split_proper_noun(span, pr["source"]):
                continue
            term_counts[term_lower] = term_counts.get(term_lower, 0) + 1
            annotations.setdefault(gi, []).append(
                {"type": "domain", "src_span": list(span),
                 "tgt_span": list(tgt_span),
                 "note": f"术语：{term} -> {tgt_term}"})

    # 3) 确定性过滤（常用词/称谓/全常用词短语）+ 去重 + 数量上限
    cleaned = _clean_annotations(annotations, pairs)
    state["annotations"] = cleaned
    failed_batches = sum(result.get("status") in {"request_failed", "parse_failed", "stale"}
                         for result in batch_results.values())
    state["annotations_done"] = failed_batches == 0
    state["annotations_status"] = "partial" if failed_batches else "success"
    state["annotations_failed_batches"] = failed_batches
    save_job_state(job_id, state)
    if state.get("annotations_done") and job_id:
        from folith.annotation_staging import clear_all_staged_annotations
        clear_all_staged_annotations(job_id)
    run = trace.get_active_run(job_id)
    if run:
        run.record_point("milestone", phase="annotation_complete")
    if job_id:
        update_runtime_state(
            job_id, on_timeout="skip", heartbeat=True,
            stage_progress={"completed": len(pairs), "total": len(pairs), "unit": "段"}
        )
    if on_caption:
        total = sum(len(v) for v in cleaned.values())
        on_caption(f"{'自动标注部分完成' if failed_batches else '自动标注完成'}："
                   f"{total} 处（失败批次 {failed_batches}/{len(batches)}；可继续处理补跑失败批次）")
    return state


DEFAULT_REVIEW_OVERLAP = False
DEFAULT_MAX_REVIEW_IN_FLIGHT = 2
DEFAULT_REVIEW_OVERLAP_STRATEGY = "generated"


def review_overlap_enabled(review_overlap=None, pipeline_config=None) -> bool:
    """Return whether review overlap is enabled.

    Priority:
    1. review_overlap parameter (if explicitly given)
    2. pipeline_config["review_overlap"] / pipeline_config["review_overlap_enabled"]
    3. env FOLITH_REVIEW_OVERLAP / FOLIOTHREAD_REVIEW_OVERLAP
    4. False (default)
    """
    if review_overlap is not None:
        return bool(review_overlap)
    if isinstance(pipeline_config, dict):
        if "review_overlap" in pipeline_config:
            return bool(pipeline_config["review_overlap"])
        if "review_overlap_enabled" in pipeline_config:
            return bool(pipeline_config["review_overlap_enabled"])
    env_val = os.getenv("FOLITH_REVIEW_OVERLAP") or os.getenv("FOLIOTHREAD_REVIEW_OVERLAP")
    if env_val is not None:
        return env_val.strip().lower() in ("1", "true", "yes", "on")
    return DEFAULT_REVIEW_OVERLAP


def review_overlap_max_in_flight(max_in_flight=None, pipeline_config=None) -> int:
    """Return maximum in-flight reviews for review overlap."""
    if max_in_flight is not None:
        try:
            return max(1, min(8, int(max_in_flight)))
        except (TypeError, ValueError):
            pass
    if isinstance(pipeline_config, dict) and pipeline_config.get("max_review_in_flight") is not None:
        try:
            return max(1, min(8, int(pipeline_config["max_review_in_flight"])))
        except (TypeError, ValueError):
            pass
    env_val = os.getenv("FOLITH_MAX_REVIEW_IN_FLIGHT") or os.getenv("FOLIOTHREAD_MAX_REVIEW_IN_FLIGHT")
    if env_val is not None:
        try:
            return max(1, min(8, int(env_val)))
        except (TypeError, ValueError):
            pass
    return DEFAULT_MAX_REVIEW_IN_FLIGHT


def review_overlap_strategy_mode(strategy=None, pipeline_config=None) -> str:
    """Return review overlap strategy mode ('generated' or 'stable')."""
    val = strategy
    if not val and isinstance(pipeline_config, dict):
        val = pipeline_config.get("review_overlap_strategy")
    if not val:
        val = os.getenv("FOLITH_REVIEW_OVERLAP_STRATEGY") or os.getenv("FOLIOTHREAD_REVIEW_OVERLAP_STRATEGY")
    val = str(val or "").strip().lower()
    return val if val in ("generated", "stable") else DEFAULT_REVIEW_OVERLAP_STRATEGY


_ISOLATABLE_REVIEW_FAILURE_KINDS = frozenset({
    "non_json_response",
    "invalid_findings_schema",
    "invalid_segment_id",
    "invalid_evidence_refs",
    "invalid_diagnostics",
    "invalid_evidence_requests",
    "evidence_round_exhausted",
})


def _review_batch_with_isolation(
    *,
    state_ref: Dict[str, Any],
    batch_pairs: Sequence[Dict[str, Any]],
    batch_sources: Sequence[str],
    batch_targets: Sequence[str],
    offset: int,
    formal_segment_ids: Sequence[int],
    deterministic_checks: Sequence[Dict[str, Any]],
    glossary: Sequence[Dict[str, Any]],
    glossary_text: str,
    style_rules: str,
    target_lang: str,
    reviewer_config: Dict[str, Any],
    reviewer_call: Callable,
    evidence_index: Any,
    review_context: Dict[str, Any],
    formal_packet: Optional[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """Run formal batch review; isolate non-fatal schema failures by halving once.

    Transport errors, packet/language mismatches, privacy blocks, usage caps and
    fatal provider failures are never split-retried.  Healthy batches make the
    exact single call they always made.
    """
    ids = list(formal_segment_ids)
    sources = [batch_sources[sid - offset] for sid in ids]
    targets = [batch_targets[sid - offset] for sid in ids]
    rfindings, failed, review_trace = (
        _translation_evidence.review_translation_batch_with_evidence(
            sources, targets, glossary_text, style_rules, target_lang,
            reviewer_config["provider"], reviewer_config["api_key"],
            reviewer_config["model"], evidence_index, call_llm=reviewer_call,
            segment_ids=ids, translation_core_packet=formal_packet,
        )
    )
    single_outcome = {
        "segment_ids": ids,
        "findings": rfindings,
        "failed": bool(failed),
        "trace": review_trace,
    }
    if not failed or len(ids) <= 1:
        return [single_outcome], None
    failure_kind = str((review_trace or {}).get("failure_kind") or "")
    error_text = str((review_trace or {}).get("error") or "")
    if (
        failure_kind not in _ISOLATABLE_REVIEW_FAILURE_KINDS
        or _workflow_errors.fatal_reason(RuntimeError(error_text))
    ):
        return [single_outcome], None

    mid = len(ids) // 2
    parent_id_set = set(ids)
    sub_outcomes: List[Dict[str, Any]] = []
    for part_ids in (ids[:mid], ids[mid:]):
        part_pairs = [batch_pairs[sid - offset] for sid in part_ids]
        part_sources = [batch_sources[sid - offset] for sid in part_ids]
        part_targets = [batch_targets[sid - offset] for sid in part_ids]
        part_id_set = set(part_ids)
        part_checks = [
            f for f in deterministic_checks
            if isinstance(f, dict)
            and (f.get("segment_id", f.get("segment_index")) in part_id_set)
        ]
        # Exclude uncommitted sibling segments from the split half's dependency
        # truth so committing the parent batch does not immediately stale both halves.
        part_context = dict(review_context or {})
        for dep_key in ("_dependency_segment_ids", "_dependency_target_segment_ids"):
            if dep_key in part_context:
                part_context[dep_key] = sorted(
                    {
                        d for d in (part_context.get(dep_key) or [])
                        if isinstance(d, int) and not isinstance(d, bool)
                        and (d not in parent_id_set or d in part_id_set)
                    } | part_id_set
                )
        part_packet = _translation_evidence.build_runtime_review_packet(
            state_ref, part_pairs, part_ids, glossary,
            deterministic_checks=part_checks,
            review_context=part_context,
        ) if formal_packet is not None else None
        p_findings, p_failed, p_trace = (
            _translation_evidence.review_translation_batch_with_evidence(
                part_sources, part_targets, glossary_text, style_rules,
                target_lang, reviewer_config["provider"],
                reviewer_config["api_key"], reviewer_config["model"],
                evidence_index, call_llm=reviewer_call,
                segment_ids=part_ids, translation_core_packet=part_packet,
            )
        )
        sub_outcomes.append({
            "segment_ids": part_ids,
            "findings": p_findings,
            "failed": bool(p_failed),
            "trace": p_trace,
        })
    return sub_outcomes, review_trace


def _execute_batch_review(
    snapshot: _review_scheduler.BatchReviewSnapshot,
    reviewer_call: Callable,
    reviewer_config: Dict[str, Any],
    job_id: str,
    enable_review: bool,
) -> _review_scheduler.ReviewResult:
    """Worker task that executes semantic review & suggestion verification on an immutable snapshot.

    Operates strictly on snapshot data; performs zero shared state mutations.
    """
    preserve_lines = _line_break.preserve_lines(snapshot.state_ref)
    _llm_before = llm_thread_stats()
    started_at = time.perf_counter()
    if not enable_review:
        return _review_scheduler.ReviewResult(
            batch_index=snapshot.batch_index,
            offset=snapshot.offset,
            review_succeeded=False,
            review_failed=False,
            rfindings=[],
            review_trace=None,
            review_event_id=None,
            formal_records=[],
            promoted_review_events=[],
            repair_overlays=[],
            review_evidence=[],
            accepted_suggestions={},
            started_at_s=started_at,
            finished_at_s=time.perf_counter(),
            total_wall_s=0.0,
        )
    if not snapshot.formal_segment_ids:
        return _review_scheduler.ReviewResult(
            batch_index=snapshot.batch_index,
            offset=snapshot.offset,
            review_succeeded=True,
            review_failed=False,
            rfindings=[],
            review_trace=None,
            review_event_id=None,
            formal_records=[],
            promoted_review_events=[],
            repair_overlays=[],
            review_evidence=[],
            accepted_suggestions={},
            started_at_s=started_at,
            finished_at_s=time.perf_counter(),
            total_wall_s=0.0,
        )
    if snapshot.review_gate_skip:
        # Deterministic gating decided this batch does not need independent
        # review.  Report it as skipped with explicit provenance: no review
        # happened, so nothing is marked reviewed, approved or TM-eligible.
        skip_event_id = (
            f"translation-review-{job_id}-{snapshot.batch_index}-skipped-low-risk")
        skip_trace = {
            "blind": False,
            "segment_ids": list(snapshot.formal_segment_ids),
            "rounds": [],
            "requests": [],
            "evidence_ids": [],
            "decision": _review_gate.SKIPPED_LOW_RISK,
            "review_identity": {},
            "review_mode": _review_gate.REVIEW_MODE_RISK_SELECTIVE,
            "skip_reason": snapshot.review_gate_reason,
            "risk_signals": dict(snapshot.review_gate_signals or {}),
            "completion_receipt": {
                "status": _review_gate.SKIPPED_LOW_RISK,
                "reviewed_segment_ids": [],
                "reviewed_unit_count": 0,
                "finding_count": 0,
                "evidence_ids": [],
                "review_identity": {},
            },
        }
        return _review_scheduler.ReviewResult(
            batch_index=snapshot.batch_index,
            offset=snapshot.offset,
            review_succeeded=False,
            review_failed=False,
            rfindings=[],
            review_trace=skip_trace,
            review_event_id=skip_event_id,
            formal_records=[],
            promoted_review_events=[],
            repair_overlays=[],
            review_evidence=[],
            accepted_suggestions={},
            review_skipped=True,
            review_skip_reason=snapshot.review_gate_reason,
            review_skip_trace=skip_trace,
            started_at_s=started_at,
            finished_at_s=time.perf_counter(),
            total_wall_s=0.0,
        )

    rfindings = []
    review_failed = False
    review_succeeded = False
    review_trace = None
    review_event_id = None
    formal_records = []
    promoted_review_events = []
    repair_overlays = []
    review_evidence = []
    accepted_suggestions = {}

    formal_event_base = (
        f"translation-review-{job_id}-{snapshot.batch_index}-formal-"
        f"{snapshot.base_evidence_count}"
    )
    raw_outcomes, parent_failed_trace = _review_batch_with_isolation(
        state_ref=snapshot.state_ref,
        batch_pairs=snapshot.batch_pairs,
        batch_sources=snapshot.source_texts,
        batch_targets=snapshot.generated_targets,
        offset=snapshot.offset,
        formal_segment_ids=snapshot.formal_segment_ids,
        deterministic_checks=_globalize_batch_findings(
            [
                f for f in snapshot.deterministic_findings
                if f.get("segment_index") not in snapshot.blocked_local_indexes
            ],
            snapshot.offset,
        ),
        glossary=snapshot.glossary,
        glossary_text=snapshot.glossary_text,
        style_rules=snapshot.style_rules,
        target_lang=snapshot.target_lang,
        reviewer_config=reviewer_config,
        reviewer_call=reviewer_call,
        evidence_index=snapshot.evidence_index,
        review_context=snapshot.review_context,
        formal_packet=snapshot.formal_packet,
    )
    is_split = len(raw_outcomes) > 1
    if is_split and parent_failed_trace is not None:
        parent_failed_trace["review_event_id"] = f"{formal_event_base}-split-parent"
    split_outcomes: List[Dict[str, Any]] = []
    review_event_id = formal_event_base
    review_trace = raw_outcomes[0]["trace"] if not is_split else None
    rfindings = []
    global_to_local = {
        snapshot.offset + index: index for index in range(len(snapshot.batch_pairs))
    }
    for part_idx, outcome in enumerate(raw_outcomes):
        part_event_id = (
            f"{formal_event_base}-split-{part_idx}" if is_split else formal_event_base
        )
        part_trace = outcome["trace"]
        if part_trace is not None:
            part_trace["review_event_id"] = part_event_id
        part_records: List[Dict[str, Any]] = []
        if outcome["failed"]:
            review_failed = True
        else:
            review_succeeded = True
            rfindings.extend(outcome["findings"])
            for rf in outcome["findings"]:
                sev = rf.get("severity")
                if sev not in ("blocking", "actionable", "informational"):
                    continue
                segment_id = rf.get("segment_id")
                idx = global_to_local.get(segment_id)
                if idx is None:
                    continue
                record = _review_finding_record(rf, part_event_id)
                if (
                    sev == "actionable"
                    and rf.get("suggested_target")
                    and idx not in snapshot.blocked_local_indexes
                    and not snapshot.batch_pairs[idx].get("from_tm")
                ):
                    suggested = _segmentation.target_line_text(
                        snapshot.source_texts[idx],
                        clean_xml_chars(rf["suggested_target"]),
                        preserve_lines=preserve_lines,
                    ).strip()
                    if suggested:
                        old_target = snapshot.generated_targets[idx]
                        overlay = _repair.create_overlay(
                            [old_target],
                            [suggested],
                            [rf],
                            "review_suggested",
                            sources=[snapshot.source_texts[idx]],
                            finding_segment_ids=[segment_id],
                        )
                        recheck = _globalize_batch_findings(
                            check_translation_batch(
                                [snapshot.source_texts[idx]],
                                [suggested],
                                snapshot.glossary,
                                snapshot.target_lang,
                                section_profile=snapshot.section_profile,
                                document_profile=snapshot.document_profile,
                                source_links=_link_integrity.source_links_from_state(snapshot.state_ref) or None,
                                concept_decisions=snapshot.state_ref.get("concept_decisions"),
                            ),
                            segment_id,
                        )
                        blind_trace = None
                        blind_findings = []
                        blind_failed = False
                        if not any(f["severity"] in ("blocking", "actionable") for f in recheck):
                            blind_index = _translation_evidence_index(
                                snapshot.paras,
                                snapshot.committed_pairs,
                                snapshot.batch_pairs,
                                snapshot.glossary,
                                snapshot.document_profile,
                                snapshot.document_synopsis,
                                snapshot.section_digests,
                                snapshot.findings_all,
                                blind=True,
                                candidate_targets={segment_id: suggested},
                            )
                            suggested_packet = _translation_evidence.build_runtime_review_packet(
                                snapshot.state_ref,
                                [snapshot.batch_pairs[idx]],
                                [segment_id],
                                snapshot.glossary,
                                deterministic_checks=recheck,
                                review_context=snapshot.review_context,
                                candidate_targets={segment_id: suggested},
                                blind=True,
                            )
                            blind_findings, blind_failed, blind_trace = (
                                _translation_evidence.review_translation_batch_with_evidence(
                                    [snapshot.source_texts[idx]],
                                    [suggested],
                                    snapshot.glossary_text,
                                    snapshot.style_rules,
                                    snapshot.target_lang,
                                    reviewer_config["provider"],
                                    reviewer_config["api_key"],
                                    reviewer_config["model"],
                                    blind_index,
                                    call_llm=reviewer_call,
                                    blind=True,
                                    segment_ids=[segment_id],
                                    review_identity={
                                        "input_hash": overlay["input_hash"],
                                        "candidate_hash": overlay["candidate_hash"],
                                    },
                                    translation_core_packet=suggested_packet,
                                )
                            )
                        overlay = _repair.evaluate_overlay(
                            overlay,
                            recheck,
                            blind_findings,
                            blind_failed,
                            review_identity=(blind_trace or {}).get("review_identity"),
                        )
                        repair_overlays.append({
                            "batch": snapshot.batch_index,
                            "offset": snapshot.offset,
                            "batch_local_ordinal": idx,
                            "segment_id": segment_id,
                            **overlay,
                            "blind_trace": blind_trace,
                        })
                        if overlay["status"] == "accepted":
                            accepted_suggestions[idx] = suggested
                            if not _line_break.is_mismatch(
                                    snapshot.source_texts[idx], suggested) and blind_trace:
                                promoted_review_events.append((
                                    blind_trace,
                                    f"translation-review-{job_id}-{snapshot.batch_index}-suggested-"
                                    f"{segment_id}-{len(promoted_review_events)}",
                                    segment_id,
                                ))
                        else:
                            record["suggested_target"] = suggested
                            part_records.append(record)
                            if blind_trace:
                                review_evidence.append({
                                    "batch": snapshot.batch_index,
                                    "phase": "suggested_shadow_review",
                                    **blind_trace,
                                })
                        continue
                part_records.append(record)
        formal_records.extend(part_records)
        if is_split:
            split_outcomes.append({
                "segment_ids": list(outcome["segment_ids"]),
                "failed": bool(outcome["failed"]),
                "trace": part_trace,
                "event_id": part_event_id,
                "records": part_records,
            })

    finished_at = time.perf_counter()
    _llm_delta = llm_thread_stats_delta(_llm_before)
    return _review_scheduler.ReviewResult(
        batch_index=snapshot.batch_index,
        offset=snapshot.offset,
        review_succeeded=review_succeeded,
        review_failed=review_failed,
        rfindings=rfindings,
        review_trace=review_trace,
        review_event_id=review_event_id,
        formal_records=formal_records,
        promoted_review_events=promoted_review_events,
        repair_overlays=repair_overlays,
        review_evidence=review_evidence,
        accepted_suggestions=accepted_suggestions,
        split_outcomes=split_outcomes,
        parent_failed_trace=parent_failed_trace,
        api_latency_s=float(_llm_delta.get("api_latency_s", 0.0) or 0.0),
        llm_requests=int(_llm_delta.get("requests", 0) or 0),
        llm_failures=int(_llm_delta.get("failures", 0) or 0),
        started_at_s=started_at,
        finished_at_s=finished_at,
        total_wall_s=finished_at - started_at,
    )


@_exclusive_job_execution(1)
def translate_stage(state, job_id, glossary, provider, api_key, model, target_lang,
                    style_rules, enable_review, use_tm=True, document_profile=None,
                    on_status=None, on_caption=None, translator_config=None,
                    reviewer_config=None, batch_size=None, max_batch_chars=None,
                    auxiliary_config=None, knowledge_feedback_interval=None,
                    knowledge_feedback=True,
                    translation_concurrency=None, profiler=None,
                    review_overlap=None, max_review_in_flight=None,
                    review_overlap_strategy=None, use_translation_cache=True,
                    review_mode=None, use_knowledge_cache=True,
                    context_mode=None, context_budget_tokens=None,
                    context_ablations=None, context_offline=None):
    """阶段二：语义批次翻译 + 确定性检查/修复 + 独立审校 + 翻译记忆。

    对齐 localize-anything 经验：
    - 语义批次：≤4 段一组，携带前后文，保留每批落盘的断点粒度；
    - 概念化术语表：锁定术语强制首选译名/禁止译名，保留项强制原样；
    - 确定性检查：占位符/URL/引用等保留项、残留原文、锁定术语合规，问题自动修复一轮；
    - 独立审校：actionable 建议经确定性复验后应用，blocking 记录给用户确认；
    - 翻译记忆：仅审校通过的段落入库，精确命中直接复用。

    ``context_mode`` 选择上下文装配路径。**生产默认是 ``"fixed"``**：

    - ``"fixed"``（``PRODUCTION_CONTEXT_MODE``，生产/稳定/默认）：现有
      ``compile_context_packet`` 装配，渲染结果与历史版本逐字节一致；
    - ``"dynamic_v2"``（``EXPERIMENTAL_CONTEXT_MODE``，实验/研究/显式选择）：
      ``folith.dynamic_context`` 的多源检索装配，只改变注入的上下文，不改变
      批次、提示词骨架、审校、TM 或状态语义。**未推广，不再扩展**；
      见 ``docs/dynamic-context-v2-adr.md``。

    缺失、未知或非法取值一律回落到 ``"fixed"``——实验路径只能由显式的
    ``"dynamic_v2"`` 进入，不可能因为配置漂移而变成隐式路径。

    ``translation_policy`` 固定本任务的请求策略：0.8.4 已在译的任务续跑沿用原提示、
    温度与窗口（CX-49）；新任务记录 0.8.5，之后续跑沿用它。
    """
    legacy_policy = _translation_policy(state) == "0.8.4"
    preserve_lines = _line_break.preserve_lines(state)
    if not legacy_policy and not str(state.get("translation_policy") or ""):
        state["translation_policy"] = "0.8.5"
    # 上一轮的批次计划（含调度方式）。续跑时据此保持批次划分与调度：
    # 已开译的任务换上限会合并批次、对齐断点时截断既有译文（CX-57 场景 2）；
    # 换调度会让它的请求与上一轮不同（见下面的分节调度分支）。
    previous_batch_plan = dict(state.get("batch_plan") or {})
    previous_scheduling = dict(previous_batch_plan.get("scheduling") or {})
    state["translation_core_review_required"] = bool(enable_review)
    # ---- context selector resolution (production default: fixed) -------------
    # Resolved once per stage.  This is the ONLY place the mode is decided, so
    # "is the experiment on?" has exactly one answer per run.
    effective_context_mode = _dynamic_context.resolve_context_mode(context_mode, state)
    try:
        effective_context_budget = int(
            context_budget_tokens if context_budget_tokens is not None
            else state.get("context_budget_tokens")
            or _dynamic_context.DEFAULT_CONTEXT_BUDGET_TOKENS)
    except (TypeError, ValueError):
        effective_context_budget = _dynamic_context.DEFAULT_CONTEXT_BUDGET_TOKENS
    effective_context_budget = max(1, effective_context_budget)
    if context_ablations is None:
        context_ablations = state.get("context_ablations") or ()
    effective_context_ablations = tuple(
        name for name in (context_ablations or ())
        if name in _dynamic_context.ABLATION_NAMES)
    if context_offline is None:
        context_offline = bool(state.get("context_offline"))
    effective_context_offline = bool(context_offline)
    # Persist the experiment configuration only when the experiment is active:
    # a production `fixed` job's state must stay byte-identical to before, and
    # `pipeline_config` (the serialized task configuration) never carries these
    # keys at all.
    if effective_context_mode != _dynamic_context.PRODUCTION_CONTEXT_MODE:
        state["context_mode"] = effective_context_mode
        state["context_budget_tokens"] = effective_context_budget
        state["context_ablations"] = list(effective_context_ablations)
        state["context_offline"] = effective_context_offline
    # Review policy: ``risk_selective`` (the default for new tasks:
    # deterministic pre-review gating) or ``always``.  A mode already recorded
    # on the task state or pipeline_config is kept; unrecognised values fall
    # back to the default.
    effective_review_mode = _review_gate.resolve_review_mode(
        review_mode, state.get("pipeline_config"), state)
    state["review_mode"] = effective_review_mode
    # 严格术语治理门禁：存在待审核候选术语且未冻结（且未显式跳过）时，
    # 任何入口都禁止开始翻译。导入的锁定术语视为已固定，不构成阻塞。
    pending = [e for e in (glossary or [])
               if (e.get("status") or "").lower() == "candidate"]
    if state.get("quality_mode") and pending \
            and not state.get("glossary_frozen") \
            and not state.get("quality_bypass"):
        raise RuntimeError(
            "严格术语治理：仍有候选术语未审核（术语表尚未冻结），"
            "禁止开始翻译（请在术语审核面板冻结后继续）")
    translator_config = _model_roles.normalize_role_config(
        translator_config, fallback_provider=provider, fallback_model=model,
        fallback_api_key=api_key)
    reviewer_config = _model_roles.normalize_role_config(
        reviewer_config, fallback_provider=provider, fallback_model=model,
        fallback_api_key=api_key)
    auxiliary_config = _model_roles.normalize_role_config(
        auxiliary_config, fallback_provider=provider, fallback_model=model,
        fallback_api_key=api_key)
    usage_ledger = state.setdefault("llm_usage", _usage.empty_usage())
    translator_call = _model_roles.make_role_call(
        _usage.tracked_call(call_llm, usage_ledger, role="translation"),
        translator_config, job_id=job_id)
    reviewer_call = _model_roles.make_role_call(
        _usage.tracked_call(call_llm, usage_ledger, role="review"),
        reviewer_config, job_id=job_id)
    auxiliary_call = _model_roles.make_role_call(
        _usage.tracked_call(call_llm, usage_ledger, role="auxiliary"),
        auxiliary_config, job_id=job_id)
    _tm_project = tm_project_id(state)
    # 目标语言是 TM 作用域的一部分：没有它就不建立任何命中路径（fail closed）。
    _tm_lang = str(target_lang or "").strip() or str(state.get("target_lang") or "").strip()
    _tm_language_known = bool(normalize_language(_tm_lang))
    _tm_enabled = bool(use_tm) and _tm_language_known
    # #108：TM 没有参与，和"参与了但没命中"是两件事。关闭、语言无法证明都
    # 只在运行级别记录一次原因，并且**不再**为每段伪造一条 miss。
    _tm_legacy_index = set()
    _tm_prompt_index = None
    if not use_tm:
        trace.record_tm_lookup(hit_type="disabled", job_id=job_id)
        state["tm_status"] = "disabled"
        tm = {}
        tm_norm_index = {}
    elif not _tm_language_known:
        trace.record_tm_lookup(hit_type="no_target_language", job_id=job_id)
        state["tm_status"] = "no_target_language"
        tm = {}
        tm_norm_index = {}
    else:
        tm = load_tm(_tm_project)
        tm_norm_index = tm_index(tm, _tm_lang)
        state["tm_status"] = "active"
        legacy_keys = tm_legacy_keys(tm)
        # 旧条目保留但不参与复用（语言无法证明）；把数量与原文索引留给
        # 调用方展示 `legacy_unscoped`，避免逐段扫描整个 TM。
        _tm_legacy_index = {tm_normalize(tm_unscope_key(key)[1])
                            for key in legacy_keys}
        state["tm_legacy_unused"] = len(legacy_keys)

        def _tm_scope(source, target):
            """把目标语言编进记忆键；语言无法证明时不恢复任何记忆。"""
            key = tm_scope_key(_tm_lang, source)
            if not key:
                return None
            return key, tm_record(target, _tm_lang)

        recovered, pending_events = _checkpoint.reconcile_translation_memory(
            tm, state, job_dir(job_id), scope=_tm_scope)
        if recovered:
            save_tm(tm, _tm_project)
            state["tm_recovered_count"] = state.get("tm_recovered_count", 0) + pending_events
            save_job_state(job_id, state)
        _tm_prompt_index = _context.build_tm_prompt_index(
            tm, _tm_lang, state.get("pipeline_config"))
    # Exact execution cache.  Separate from TM on purpose: TM is reviewed
    # linguistic memory, this is "the same request was already paid for".
    # Losing it costs API calls, never correctness, so it fails open and is
    # written on the same cadence as the state snapshot.
    _result_cache = (_translation_cache.load(translation_cache_path(_tm_project))
                     if use_translation_cache
                     else _translation_cache.TranslationResultCache())
    # Knowledge-feedback observation reuse.  Same project scoping as TM and the
    # exact translation cache: the remote extraction is a pure function of the
    # rendered request, so a repeated batch must not be paid for twice.  The
    # local merge always re-runs, so this can never skip state reconstruction.
    _knowledge_cache = (_knowledge_cache_module.load(
        knowledge_cache_path(_tm_project)) if use_knowledge_cache
        else _knowledge_cache_module.KnowledgeObservationCache())
    paras = state["paras"]
    pairs = state["pairs"]
    _source_links = _link_integrity.source_links_from_state(state) or None
    # Source cleanup repairs text, but a repair pass cannot prove that every
    # OCR item is a real paragraph.  Quarantine short/structurally suspicious
    # items before they can become model translation requests.
    source_quality_gate = _audit_source_quality_for_state(state)
    state["source_quality_gate"] = source_quality_gate
    blocked_source_indexes = {
        int(item["segment_index"]): item
        for item in source_quality_gate.get("flags") or []
        if isinstance(item, dict) and isinstance(item.get("segment_index"), int)
    }
    truncated_indexes = []

    # Bounded snapshot cadence for automatic translation generation.  A full
    # authoritative snapshot per batch makes cumulative writes grow with the
    # square of the document length; deferring to a bounded window keeps
    # `state.json` authoritative while cutting that growth by the cadence
    # factor.  The crash window is a hard cap (see state_snapshot_crash_window).
    # `_cadence` is filled in once the batch plan is known (the cap is a
    # fraction of the document).
    _cadence = {"every_batches": 1, "max_interval_s": STATE_SNAPSHOT_MAX_INTERVAL_S,
                "journal_bytes": 0, "journal_fraction": 0.0}
    _pending_snapshot_batches = 0
    _last_snapshot_at = time.perf_counter()
    _snapshot_stats = {"taken": 0, "deferred": 0}
    # The journal carries every committed batch, so a crash is repaired by
    # replay instead of re-translation.  Sequence numbers continue from the
    # snapshot's cursor, which keeps them monotonic across the rotations that
    # follow each snapshot.
    _journal_enabled = state_journal_enabled()
    # A record replay could not apply stays in the file with a seq above the
    # cursor; continuing from the cursor would reuse that seq, and the next
    # replay would interleave the stale record with this run's (#74).
    _journal_seq = _state_journal.cursor(state)
    if state_journal_enabled():
        _journal_seq = max(_journal_seq, _state_journal.max_seq(job_id))
    _journal_retire_pending = False
    _journal_bytes_written = _state_journal.size(job_id) if _journal_enabled else 0
    _journal_stats = {"records": 0, "bytes": 0, "unusable": 0, "budget_bytes": 0}
    # Replay budget: a floor for small documents, otherwise a multiple of the
    # snapshot's own size.  Recomputed at every flush (see `_refresh_budget`),
    # never per batch -- a `stat` per batch would be a syscall on the hot path
    # for a number that only changes when a snapshot is written.
    _journal_budget_bytes = _cadence["journal_bytes"]

    def _refresh_budget():
        """Resize the replay budget against the snapshot that just landed."""
        nonlocal _journal_budget_bytes
        floor = _cadence["journal_bytes"]
        fraction = _cadence.get("journal_fraction") or 0.0
        if not floor:
            _journal_budget_bytes = 0
            return
        if not fraction:
            _journal_budget_bytes = floor
            return
        try:
            snapshot_bytes = job_state_path(job_id).stat().st_size
        except OSError:
            snapshot_bytes = 0
        _journal_budget_bytes = max(floor, int(snapshot_bytes * fraction))
        _journal_stats["budget_bytes"] = _journal_budget_bytes
    # TM promotions ride the same window as the state snapshot.  `tm.json` is a
    # derived cache (see `save_tm`), so its write cadence is a performance knob
    # rather than a truth knob -- but it must stay *consistent* with the
    # snapshot, which is why the two flush together instead of on independent
    # schedules.  State is written first: that keeps the snapshot ahead of the
    # cache, which is the direction recovery can repair from.
    _pending_tm_entries = []
    _pending_tm_window = {"batch": None, "offset": 0}

    def _flush_result_cache():
        """Persist cache entries added since the last flush.

        Only writes when there is something new; the file is a derived side
        cache, so a failed write is a missed optimisation, never an error.
        """
        if not use_translation_cache or not _result_cache.dirty():
            return
        started = time.perf_counter()
        started_cpu = time.thread_time()
        _translation_cache.save(_result_cache, translation_cache_path(_tm_project))
        finished = time.perf_counter()
        _critical_path.profiler().record(
            "commit_translation_cache_flush", finished - started,
            cpu_s=time.thread_time() - started_cpu)
        _critical_path.count("translation_cache_flush_count")

    def _flush_knowledge_cache():
        """Persist extraction results added since the last flush.

        A derived side cache: a failed write is a missed optimisation, never an
        error, and the merge path does not depend on it.
        """
        if not use_knowledge_cache or not _knowledge_cache.dirty():
            return
        started = time.perf_counter()
        started_cpu = time.thread_time()
        _knowledge_cache_module.save(_knowledge_cache,
                                     knowledge_cache_path(_tm_project))
        finished = time.perf_counter()
        _critical_path.profiler().record(
            "commit_knowledge_cache_flush", finished - started,
            cpu_s=time.thread_time() - started_cpu)
        _critical_path.count("knowledge_cache_flush_count")

    def _flush_tm_promotions():
        """Persist accumulated promotions, paired with their evidence events.

        The `tm_promotion_pending` / `tm_promotion_done` pair is emitted around
        the actual write, so a crash can still distinguish "promoted" from
        "merely intended" -- the same contract as one-write-per-batch, just
        with a coarser granularity.
        """
        if not _pending_tm_entries:
            return
        entries = list(_pending_tm_entries)
        _pending_tm_entries.clear()
        batch_index = _pending_tm_window["batch"]
        offset = _pending_tm_window["offset"]
        safe_append_event({
            "batch": batch_index, "offset": offset,
            "phase": "tm_promotion_pending", "entries": entries,
        })
        started = time.perf_counter()
        started_cpu = time.thread_time()
        save_tm(tm, _tm_project)
        finished = time.perf_counter()
        _record_batch_stage(
            "tm_commit", batch_index if batch_index is not None else 0,
            (started, finished), tm_entry_count=len(entries))
        _critical_path.profiler().record(
            "commit_tm_promotion_flush", finished - started,
            cpu_s=time.thread_time() - started_cpu)
        _critical_path.count("tm_promotion_flush_count")
        safe_append_event({
            "batch": batch_index, "offset": offset,
            "phase": "tm_promotion_done", "entries": entries,
        })

    def _flush_state_snapshot(reason):
        """Write the authoritative snapshot now and reset the cadence window.

        Order is fixed and load-bearing.  The cursor is stamped onto the state
        *before* the snapshot is written, so the snapshot that reaches the disk
        always claims exactly the journal records it contains -- never fewer
        (which would replay them twice) and never more (which would drop them).
        The journal is retired only after the atomic replace has succeeded.
        """
        nonlocal _pending_snapshot_batches, _last_snapshot_at
        nonlocal _journal_bytes_written, _journal_retire_pending
        stopped = _workflow_errors.failure(job_id)
        if stopped is not None and stopped.reason == "disk_full":
            raise stopped
        if _journal_seq:
            _state_journal.set_cursor(state, _journal_seq)
        # `save_job_state` performs the compaction step (it retires the journal
        # once the snapshot provably contains every record).  Compaction order
        # is fixed: new snapshot -> temp -> atomic replace -> retire journal.
        save_job_state(job_id, state)
        if _journal_retire_pending:
            _state_journal.rotate(job_id)
            _journal_retire_pending = False
            _journal_bytes_written = 0
        if _journal_enabled:
            _journal_bytes_written = _state_journal.size(job_id)
            _refresh_budget()
        _flush_tm_promotions()
        _flush_result_cache()
        _flush_knowledge_cache()
        _pending_snapshot_batches = 0
        _last_snapshot_at = time.perf_counter()
        _snapshot_stats["taken"] += 1
        _critical_path.count("state_snapshot_taken")
        safe_append_event({
            "batch": None, "offset": len(pairs), "phase": "state_snapshot",
            "reason": reason, "pairs_count": len(pairs),
        })

    def _commit_translation_batch(batch_pairs, offset, bi, baseline, patches,
                                  segment_ids, after_pairs_commit=None):
        nonlocal truncated_indexes, _pending_snapshot_batches, _cadence
        nonlocal _journal_seq, _journal_bytes_written, _journal_enabled
        nonlocal _journal_retire_pending
        nonlocal _translated_pair_count
        pairs.extend(batch_pairs)
        _translated_pair_count += sum(bool(str(pair.get("target") or "").strip())
                                      for pair in batch_pairs)
        changed_indexes = list(range(offset, offset + len(batch_pairs)))
        if changed_indexes:
            # Measured separately from the save itself: recording the truth
            # mutation is real per-batch work that the opaque ``state_commit``
            # stage used to hide.
            with _persistence_profiler.phase("truth_marking"):
                _mark_translation_truth_changed(
                    job_id, state, changed_indexes,
                    "翻译流水线写入 CURRENT_TRANSLATION；记录该批次影响范围",
                    actor="pipeline", action="translation_batch",
                    stale_translation_reviews=False, patches=patches)
        truncated_indexes = []
        # #99 / #656: retrospective terminology evidence is produced here, after
        # the batch's pairs are committed (it needs the committed targets) and
        # *before* the journal record is built, so its delta is described by the
        # same record as the rest of the batch instead of forcing an
        # out-of-cadence full ``state.json`` rewrite on every hit.
        _retro_wants_snapshot = False
        if after_pairs_commit is not None:
            _retro_wants_snapshot = bool(after_pairs_commit())
        # The record is built here, after every state mutation for this batch and
        # before the cadence decision, so it describes the committed batch
        # exactly and is on disk before the window that may swallow it.
        record = None
        if _journal_enabled:
            record = build_batch_journal_record(
                state, baseline, patches, batch=bi, offset=offset,
                segment_ids=segment_ids, pairs=batch_pairs)
        if record is not None:
            _journal_seq += 1
            record["seq"] = _journal_seq
            try:
                _, _written = _state_journal.append_mutation(job_id, record)
            except OSError as exc:
                _workflow_errors.raise_if_fatal(exc, job_id)
                _written = None
            if _written is None:
                record = None
                _journal_seq -= 1
            else:
                _journal_bytes_written += _written
                _journal_stats["records"] += 1
                _journal_stats["bytes"] += _written
                try:
                    _job_repo.update_job_summary_progress(
                        job_id, state, _translated_pair_count)
                except OSError:
                    # The journal is durable; a derived card refresh must not
                    # discard that commit. The next batch/snapshot refreshes it.
                    pass
        # Only a *missing* record while the journal is on is a problem.  With the
        # journal off there is nothing to describe, and the bounded cadence is
        # the durability mechanism -- exactly as before this round.
        fallback = record is None and _journal_enabled
        if fallback:
            _journal_stats["unusable"] += 1
        _pending_snapshot_batches += 1
        elapsed = time.perf_counter() - _last_snapshot_at
        due = False
        if _cadence["every_batches"] \
                and _pending_snapshot_batches >= _cadence["every_batches"]:
            due = True
        elif _cadence["max_interval_s"] \
                and elapsed >= _cadence["max_interval_s"]:
            # 0.0 disables the trigger outright; without this guard a 0.0 would
            # mean "snapshot on every batch", the opposite of the intent.
            due = True
        elif _journal_budget_bytes \
                and _journal_bytes_written >= _journal_budget_bytes:
            due = True
        if _retro_wants_snapshot:
            # The retrospective accumulators were pruned rather than appended
            # to; their delta cannot be described as an append, so this batch
            # takes the authoritative snapshot now (exactly what every
            # retrospective hit used to do).
            due = True
        if fallback:
            # Preserve the old durable journal until the complete replacement
            # snapshot succeeds, including when another cadence trigger fired.
            due = True
            _journal_enabled = False
            _journal_retire_pending = True
            _cadence = state_snapshot_cadence(
                total_batches=len(batches), journal=False)
            _refresh_budget()
            safe_append_event({
                "batch": bi, "offset": offset,
                "phase": "state_journal_disabled",
                "reason": "unusable_batch_delta",
            })
        if due:
            _flush_state_snapshot("cadence")
        else:
            _snapshot_stats["deferred"] += 1

    def _save_translation_failure():
        nonlocal truncated_indexes
        if truncated_indexes:
            _mark_translation_truth_changed(
                job_id, state, truncated_indexes,
                "断点恢复截断未完成批次；CURRENT_TRANSLATION 已改变",
                actor="pipeline", action="translation_checkpoint_truncate")
            truncated_indexes = []
        # A truncated/failed batch is a mandatory immediate snapshot: it must
        # not wait for the cadence window.
        _flush_state_snapshot("translation_failure")

    # 批次大小直接影响调用次数与耗时（本仓库 82 段文档实测：4/2400 → 32 批，
    # 6/4800 → 17 批）。默认沿用模块常量以保持既有行为，只有显式配置时才改变。
    effective_batch_size = int(batch_size or BATCH_SIZE)
    effective_max_chars = int(max_batch_chars or TRANSLATION_MAX_BATCH_CHARS)
    state["batch_plan"] = {
        "batch_size": effective_batch_size,
        "max_batch_chars": effective_max_chars,
    }
    batch_strategy = _batch_strategy(state)
    paragraph_ranges = (state.get("segmentation") or {}).get("paragraph_ranges") or []
    if batch_strategy == "paragraph":
        # 段落批的规模：新任务跟着任务带来的批次参数走（桌面预设 保守 4/2400、
        # 均衡 6/4800、快速 8/6400）——一次请求的字符上限照用调用方给的值，
        # 条数上限按 5 倍放大、下限 20 段，整段不拆，同时「快速」的批次仍然
        # 明显大于「标准」（更少调用）；没有显式批次参数（直接调用）时保持
        # 模块常量，与 490 段对照实验一致。
        #
        # 已经开译、且上一轮就是段落批的任务（升级前开的 20/2000 段落任务）
        # 必须沿用上一轮记录的批次计划：上限一变，批次边界就跟着变，断点对齐
        # 会截断已提交的译文并整段重译（CX-57 场景 2）。新上限只给新任务。
        paragraph_items = PARAGRAPH_BATCH_MAX_ITEMS
        paragraph_chars = PARAGRAPH_BATCH_MAX_CHARS
        resumed_paragraph_plan = previous_batch_plan if (
            pairs and str(previous_batch_plan.get("strategy") or "") == "paragraph"
        ) else None
        if resumed_paragraph_plan is not None:
            paragraph_items = int(resumed_paragraph_plan.get("batch_size")
                                  or paragraph_items)
            paragraph_chars = int(resumed_paragraph_plan.get("max_batch_chars")
                                  or paragraph_chars)
            use_structured_cap = bool(resumed_paragraph_plan.get("structured_list_cap"))
        else:
            if batch_size:
                paragraph_items = max(paragraph_items,
                                      int(batch_size) * PARAGRAPH_ITEMS_PER_SENTENCE_BATCH)
            if max_batch_chars:
                paragraph_chars = int(max_batch_chars)
            use_structured_cap = True
        batches = make_paragraph_batches(
            paras, paragraph_ranges,
            max_chars=paragraph_chars, max_items=paragraph_items,
            semantic_units=state.get("semantic_units")
            or state.get("section_digests") or None,
            structured_list_cap=use_structured_cap)
        state["batch_plan"].update(
            strategy="paragraph", max_batch_chars=paragraph_chars,
            batch_size=paragraph_items, structured_list_cap=use_structured_cap)
        segment_paragraph = _paragraph_labels(len(paras), paragraph_ranges)
    else:
        batches = make_batches(
            paras, batch_size=effective_batch_size, max_chars=effective_max_chars,
            semantic_units=state.get("semantic_units")
            or state.get("section_digests") or None)
        segment_paragraph = None
    state["batch_plan"]["batch_count"] = len(batches)
    # The snapshot cadence is bounded by a fraction of the document, so it can
    # only be resolved once the batch plan exists.
    _cadence = state_snapshot_cadence(
        total_batches=len(batches), journal=_journal_enabled)
    _refresh_budget()
    state["batch_plan"]["snapshot_cadence"] = {
        "every_batches": _cadence["every_batches"],
        "max_interval_s": _cadence["max_interval_s"],
        "journal_enabled": bool(_journal_enabled),
        "journal_bytes": _cadence["journal_bytes"],
        "journal_fraction": _cadence["journal_fraction"],
        "journal_budget_bytes": _journal_budget_bytes,
        "crash_window_segments": state_snapshot_crash_window(
            batch_size=effective_batch_size, total_batches=len(batches)),
    }
    # Knowledge extraction is a continuity aid, not a second translation pass.
    # Its per-batch cost is bounded by a deterministic local trigger rather than
    # by the review mode: a batch is observed when it carries a name-like form
    # the project does not already hold, plus a periodic checkpoint that bounds
    # staleness for term hints.  Measured on the committed workload this keeps
    # 100% of proper-name continuity knowledge and 88.5% of prompt-injected
    # items at 42.6% of the calls.  An explicit ``knowledge_feedback_interval``
    # of 1 (or strict ``quality_mode``) restores the mandatory every-batch path.
    if knowledge_feedback_interval is None:
        feedback_interval = _knowledge.KNOWLEDGE_FEEDBACK_INTERVAL
    else:
        try:
            feedback_interval = max(1, int(knowledge_feedback_interval))
        except (TypeError, ValueError):
            feedback_interval = 1
    force_knowledge_feedback = bool(
        state.get("quality_mode") or feedback_interval <= 1)
    # 快速 switches per-batch feedback off (``knowledge_feedback=False``).  Strict
    # terminology governance still requires it, so it wins over the switch.
    knowledge_feedback_off = not knowledge_feedback and not force_knowledge_feedback
    # Extractions that were submitted but not merged when a previous run was
    # interrupted; they are re-derived from the committed pairs below.
    _resumed_knowledge_pending = [
        dict(item) for item in
        ((state.get("knowledge_feedback_policy") or {}).get("pending") or [])
        if isinstance(item, dict)
    ]
    state["knowledge_feedback_policy"] = {
        "interval": feedback_interval,
        "force_every_batch": force_knowledge_feedback,
        "disabled": knowledge_feedback_off,
        "batch_count": len(batches),
        "observed_batches": [],
        "skipped_batches": [],
        "skip_reasons": {},
        "signal_batches": [],
        "cache_hits": 0,
        "cache_misses": 0,
        "pending": [],
    }
    registry = _entity_registry.EntityRegistry(state.get("entity_registry") or [])

    # 断点：从第一个未完成批次继续；若中间批次不完整则截断重译
    cum_end, start_batch = 0, 0
    for bi, b in enumerate(batches):
        prev_end = cum_end
        cum_end += len(b)
        if cum_end > len(pairs):
            if len(pairs) > prev_end:
                truncated_indexes = list(range(prev_end, len(pairs)))
                del pairs[prev_end:]
            start_batch = bi
            break
    else:
        start_batch = len(batches)

    stats = state.setdefault("review_stats", {
        "reviewed_segments": 0, "batches_reviewed": 0,
        "batches_skipped_low_risk": 0, "skipped_segments": 0,
        "blocking": 0, "actionable": 0, "informational": 0, "review_failed": 0,
        "review_failed_segments": 0, "review_failure_reasons": {},
    })
    findings_all = state.setdefault("findings", [])
    existing_source_gate_indexes = {
        int(item.get("segment_index"))
        for item in findings_all
        if isinstance(item, dict)
        and item.get("type") == "source_quality_gate"
        and isinstance(item.get("segment_index"), int)
    }
    for segment_index, flag in blocked_source_indexes.items():
        if segment_index in existing_source_gate_indexes:
            continue
        findings_all.append(_source_quality_finding(flag))
    from folith.terminology import (
        detect_glossary_conflicts as _detect_conflicts,
        glossary_block as _glossary_block,
        select_glossary_for_segments as _select_glossary,
    )
    frozen_hash = (state.get("glossary_frozen") or {}).get("glossary_hash")
    sections = (document_profile or {}).get("sections") or []
    # #647 分节调度的章节来源：语义单元是最完整的分区（覆盖全部段落、首尾相接），
    # 其次是画像阶段的 section 摘要，最后才是画像的 sections。没有它们时整篇算
    # 一个分组，调度器会回退到原有的批次窗口。
    section_units = (state.get("semantic_units") or state.get("section_digests")
                     or sections)
    section_digests = state.get("section_digests") or []
    document_synopsis = state.get("document_synopsis") or {}
    _document_entities, _character_relations = _book_prompt_context(
        paras, section_digests)

    # #656: the commit path and the review-input builder used to re-derive the
    # same whole-document facts per batch.  Both indices are created here, after
    # the resume truncation above, and are bound to the lists that live for the
    # rest of the stage:
    #   * ``_findings_index`` answers "findings for this segment" in O(1) instead
    #     of scanning every accumulated finding for every pair in the batch;
    #   * ``_provenance_ledger`` classifies each committed pair once instead of
    #     re-walking the whole prefix per batch.
    # See docs/evidence/0.8.5-656-commit-path.md.
    _findings_index = _commit_index.FindingsBySegment(findings_all)
    # The evidence surface asks "either field names this segment", which is not
    # the commit path's question, so it gets its own incremental index rather
    # than a per-call rebuild.
    _evidence_findings_index = _commit_index.FindingsBySegment(
        findings_all, mode=_commit_index.KEY_MODE_ANY)
    _provenance_ledger = _context.ProvenanceLedger(pairs)
    # Casefolded "forms the project already knows" for the knowledge trigger.
    _knowledge_known_forms = _commit_index.KnownFormsIndex(glossary)

    offsets = []
    _cur_offset = 0
    for b in batches:
        offsets.append(_cur_offset)
        _cur_offset += len(b)

    effective_concurrency = _runtime_int_option(
        translation_concurrency,
        (state.get("pipeline_config") or {}).get("translation_concurrency"),
        "FOLIOTHREAD_TRANSLATION_CONCURRENCY",
        DEFAULT_TRANSLATION_CONCURRENCY,
        minimum=1,
        maximum=16,
    )
    effective_concurrency = max(1, min(int(effective_concurrency), max(1, len(batches) - start_batch)))
    state["batch_plan"]["concurrency"] = effective_concurrency
    run = trace.get_active_run(job_id)
    if run:
        run.record_point("translation_plan", concurrency=effective_concurrency,
                         batch_count=len(batches), resume_start_batch=start_batch + 1,
                         segment_count=len(paras))

    checkpoint_lock = threading.RLock()
    commit_lock = threading.RLock()
    active_batches = set()
    runtime_batches_saved = [start_batch]

    def _translation_runtime(operation_id, label, *, saved=False):
        if not (on_status or on_caption):
            return
        with commit_lock:
            if saved:
                runtime_batches_saved[0] += 1
            # 批次进度是展示状态，不是业务真值：合并写（见
            # ``_RuntimeStatusWriter``）。取消/暂停的覆盖规则由真正的
            # ``update_runtime_state`` 在落盘时执行，所以语义不变。
            _submit_runtime_status(
                job_id, status="running", stage="translation", stage_id="translation",
                operation=operation_id, operation_id=operation_id, operation_label=label,
                phase=operation_id, phase_label=label, progress=True,
                stage_progress={"completed": runtime_batches_saved[0], "total": len(batches),
                                "unit": "批次", "in_flight": [i + 1 for i in sorted(active_batches)]},
                event=label, event_name=operation_id,
                event_visibility="user", event_category="progress")

    # Translation-phase instrumentation. Same vocabulary as the PDF stages: one
    # stage per real sub-phase, wall time and item counts only. Recording a
    # timing never changes whether a batch succeeds, fails or is resumed.
    _translation_stages = {}
    _telemetry_start = runtime_persistence_stats()
    if profiler is not None:
        for _stage_name, _stage_meta in (
            ("translation_generation", {"phase": "generation"}),
            ("translation_deterministic_qa", {"phase": "deterministic_qa"}),
            ("translation_repair", {"phase": "repair"}),
            ("translation_semantic_review", {"phase": "semantic_review"}),
            ("knowledge_feedback", {"phase": "knowledge_feedback"}),
            ("state_commit", {"phase": "state_commit"}),
            ("tm_commit", {"phase": "tm_commit"}),
            ("runtime_telemetry", {"phase": "runtime_telemetry"}),
        ):
            _translation_stages[_stage_name] = profiler.start_stage(
                _stage_name, concurrency=effective_concurrency,
                batch_count=len(batches), metadata=_stage_meta)

    def _record_batch_stage(stage_name, bi, timing, **extra_metadata):
        stage = _translation_stages.get(stage_name)
        if stage is None or not timing:
            return
        started, finished = timing
        stage.item(
            f"batch-{bi + 1}", started, finished_monotonic=finished,
            queue_wait_s=float(extra_metadata.pop("queue_wait_s", 0.0) or 0.0),
            api_latency_s=float(extra_metadata.pop("api_latency_s", 0.0) or 0.0),
            retry_count=int(extra_metadata.pop("retry_count", 0) or 0),
            metadata={"kind": "batch", "batch_index": bi + 1, **extra_metadata},
        )


    def safe_append_event(event):
        with checkpoint_lock:
            try:
                _checkpoint.append_event(job_dir(job_id), event)
            except OSError as exc:
                _workflow_errors.raise_if_fatal(exc, job_id)
                raise

    # ---- experimental context selector runtime (dynamic_v2 only) ------------
    # Nothing in this block exists for the production `fixed` path: no index, no
    # lock, no candidate generation, no dynamic budget.  `_dynamic_runtime` stays
    # None unless the run explicitly opted into the experiment, which makes the
    # isolation observable rather than merely intended.
    _dynamic_runtime = (
        {"index": None, "index_ready": False}
        if effective_context_mode == _dynamic_context.EXPERIMENTAL_CONTEXT_MODE
        else None
    )
    _dynamic_index_lock = threading.Lock() if _dynamic_runtime is not None else None

    def _dynamic_distant_index():
        if _dynamic_runtime is None:  # production path never reaches this
            return None
        if _dynamic_runtime["index_ready"]:
            return _dynamic_runtime["index"]
        with _dynamic_index_lock:
            if not _dynamic_runtime["index_ready"]:
                try:
                    index = _dynamic_context.DistantIndex.build(
                        paras,
                        document_profile=document_profile,
                        glossary_entries=glossary,
                        entity_records=registry.to_list(),
                    )
                except Exception:
                    # A broken index must not break translation: dynamic_v2 then
                    # simply contributes no distant candidates.
                    index = None
                _dynamic_runtime["index"] = index
                _dynamic_runtime["index_ready"] = True
        return _dynamic_runtime["index"]

    inherited_base_url = getattr(_LLM_CTX, "base_url", None)
    inherited_reasoning = getattr(_LLM_CTX, "reasoning_effort", None)
    inherited_modes = getattr(_LLM_CTX, "reasoning_modes", None)
    inherited_job_id = getattr(_RUNTIME_CTX, "job_id", job_id)

    def _process_batch_payload(bi, run_review=True, effective_pairs=None):
        _LLM_CTX.batch_id = bi + 1
        if inherited_base_url is not None:
            _LLM_CTX.base_url = inherited_base_url
        if inherited_reasoning is not None:
            _LLM_CTX.reasoning_effort = inherited_reasoning
        if inherited_modes is not None:
            _LLM_CTX.reasoning_modes = inherited_modes
        if inherited_job_id is not None:
            _RUNTIME_CTX.job_id = inherited_job_id

        if _runtime_cancel_requested(job_id):
            raise RuntimeError("任务已请求取消")
        batch = batches[bi]
        offset = offsets[bi]
        safe_append_event({
            "batch": bi, "offset": offset, "phase": "generation_started",
            "segment_count": len(batch),
        })
        # Phase timers. `_mark(name)` closes the interval that started at the
        # previous mark, so every stage below reports its own wall time.
        timings = {}
        _phase_mark = [time.perf_counter()]
        _llm_before = llm_thread_stats()

        def _mark(name):
            now = time.perf_counter()
            timings[name] = (_phase_mark[0], now)
            _phase_mark[0] = now

        with commit_lock:
            active_batches.add(bi)
        if on_caption:
            active_str = " ".join(f"#{i + 1}" for i in sorted(active_batches))
            on_caption(f"正在翻译第 {offset + 1}-{offset + len(batch)} 段（并发批次 {active_str}，共 {len(paras)} 段）...")
        _translation_runtime("context_build", f"正在构建第 {bi + 1} 批翻译上下文")

        try:
            from folith.engine import quality_tuning as _qt
            # #649: short lines widen the window up to the character budget; a
            # task still on the 0.8.4 policy keeps the historic ±2 so its next
            # batch renders the same prompt it always would (CX-49 / CX-54).
            _neighbor_max = 2 if legacy_policy else None
            ctx_prev = _qt.select_neighbor_source_context(
                paras, offset, offset + len(batch),
                direction="prev", blocked=blocked_source_indexes,
                max_items=_neighbor_max)
            ctx_next = _qt.select_neighbor_source_context(
                paras, offset, offset + len(batch),
                direction="next", blocked=blocked_source_indexes,
                max_items=_neighbor_max)
            with commit_lock:
                pairs_to_query = pairs if effective_pairs is None else effective_pairs
                recent_targets = (2 if legacy_policy
                                  else _qt.RECENT_TARGET_CONTEXT_COUNT)
                previous_target = _context.recent_target_context(
                    pairs_to_query, offset, recent_targets,
                    exclude_indexes=blocked_source_indexes)
            section_digest = _context.digest_for_segment(section_digests, offset)

            # 1) 翻译记忆精确命中直接复用；但命中若破坏锁定术语则视为未命中
            batch_pairs = [None] * len(batch)
            to_translate = []  # (index, clean_source)
            tm_conflict_references = {}
            blocked_local_indexes = set()
            _paras_all = paras
            section_profile = _batch_section_profile(document_profile, offset, len(batch))
            _locked_guard = _locked_terms.LockedTermGuard(glossary, concept_decisions=state.get("concept_decisions"))
            for i, para in enumerate(batch):
                clean_src = _segmentation.source_line_text(para, preserve_lines=preserve_lines)
                source_index = offset + i
                source_flag = blocked_source_indexes.get(source_index)
                if source_flag is not None:
                    blocked_local_indexes.add(i)
                    batch_pairs[i] = {
                        "source": clean_src, "target": "",
                        "initial_target": "",
                        "target_provenance": "source_review_required",
                        "reviewed": False,
                        "review_status": "source_review_required",
                        "from_tm": False,
                        "source_quality": dict(source_flag),
                    }
                    continue
                if _tm_enabled:
                    prev_src = (_paras_all[source_index - 1].replace('\n', ' ')
                                if source_index > 0 else None)
                    next_src = (_paras_all[source_index + 1].replace('\n', ' ')
                                if source_index + 1 < len(_paras_all) else None)
                    _tm_t0 = time.perf_counter()
                    hit, tm_match = tm_lookup(
                        tm, clean_src, tm_norm_index, target_lang=_tm_lang,
                        context=(prev_src, next_src),
                        legacy_index=_tm_legacy_index)
                    _tm_dur_ms = (time.perf_counter() - _tm_t0) * 1000.0
                    trace.record_tm_lookup(hit_type=tm_match,
                                           duration_ms=_tm_dur_ms,
                                           job_id=job_id)
                else:
                    # #108：TM 没启用/语言未知时不再逐段伪造一条 miss。
                    hit, tm_match = None, "miss"
                if hit and tm_match in {"exact", "normalized"} and \
                        _locked_guard.allows_tm_hit(clean_src, hit["target"], source_index, section_profile):
                    pair = _line_break.tm_approved_pair(
                        clean_src, hit["target"], tm_match,
                        preserve_lines=preserve_lines)
                    batch_pairs[i] = pair
                    with commit_lock:
                        key = ("tm_line_break_review_count"
                               if pair.get("line_break_review_required") else "tm_used_count")
                        state[key] = int(state.get(key) or 0) + 1
                elif hit and tm_match == "context_conflict":
                    # #677：原文相同、语境不同时不把旧译预填后跳过模型；
                    # 放进 to_translate，把旧译作为显式参考让模型按当前语境
                    # 改写（仍保留冲突标记，不能当作已审校复用）。
                    with commit_lock:
                        state["tm_conflict_count"] = state.get("tm_conflict_count", 0) + 1
                    to_translate.append((i, clean_src))
                    if _locked_guard.allows_tm_hit(
                            clean_src, hit["target"], source_index, section_profile):
                        tm_conflict_references[i] = {
                            "source": clean_src,
                            "target": str(hit.get("target") or ""),
                        }
                elif not has_textual_content(clean_src):
                    batch_pairs[i] = {"source": clean_src, "target": clean_src,
                                      "initial_target": clean_src,
                                      "accepted_target": clean_src,
                                      "target_provenance": "reviewed",
                                      "reviewed": True, "review_status": "reviewed_clean",
                                      "from_tm": False}
                else:
                    from folith import batch_alignment as _batch_alignment
                    if _batch_alignment.is_pure_number_segment(clean_src):
                        num_target = _numerals.normalize_digits(clean_src, target_lang)
                        batch_pairs[i] = {"source": clean_src, "target": num_target,
                                          "initial_target": num_target,
                                          "accepted_target": num_target,
                                          "target_provenance": "reviewed",
                                          "reviewed": True, "review_status": "reviewed_clean",
                                          "from_tm": False}
                    else:
                        to_translate.append((i, clean_src))

            from folith.engine import translation_retry_helpers as _retry_helpers
            ctx_prev, previous_target = _retry_helpers.bridge_intrabatch_context(
                ctx_prev, previous_target, batch_pairs, to_translate, offset=offset)
            texts = [t for _, t in to_translate]
            with commit_lock:
                provisional_hints = _knowledge.provisional_hints(
                    state.get("knowledge_candidates") or [],
                    authoritative_entries=glossary, sources=texts)
                entity_hints = registry.hints_for(
                    texts, glossary_entries=glossary, limit=12,
                    document_profile=document_profile or state.get("document_profile"),
                    section_profile=section_profile,
                    segment_ids=[offset + i for i, _ in to_translate])
            _term_t0 = time.perf_counter()
            selected, injected_ids = _select_glossary(
                texts, glossary + provisional_hints,
                document_profile, section_profile,
                segment_ids=[offset + i for i, _ in to_translate], concept_decisions=state.get("concept_decisions"))
            injected_ids = _locked_guard.merge_injected_ids(injected_ids, batch_pairs, offset, section_profile)
            _term_dur_ms = (time.perf_counter() - _term_t0) * 1000.0
            trace.record_terminology_lookup(matches=len(selected), duration_ms=_term_dur_ms, job_id=job_id)
            glossary_text = _glossary_block(selected)
            glossary_text = _book_bible_runtime.prompt_glossary_text(
                state, glossary_text, texts, segment_ids=[offset + i for i, _ in to_translate])
            _dynamic_batch_record = None
            _dynamic_batch_started = 0.0
            with trace.span("translation", operation="context_build", job_id=job_id, items_in=len(texts)):
                if effective_context_mode == _dynamic_context.EXPERIMENTAL_CONTEXT_MODE:
                    # EXPERIMENTAL / RESEARCH / OPT-IN ONLY (not promoted):
                    # same packet shape/renderer/protocol; only the injected
                    # context differs.
                    context_packet = _dynamic_context.build_dynamic_packet(
                        current_batch=texts,
                        offset=offset,
                        total_segments=len(paras),
                        previous_source=ctx_prev,
                        next_source=ctx_next,
                        previous_target=previous_target,
                        glossary_entries=selected,
                        entity_hints=entity_hints,
                        knowledge_hints=provisional_hints,
                        tm=tm,
                        tm_lang=_tm_lang,
                        document_profile=document_profile,
                        document_synopsis=document_synopsis,
                        section_digest=section_digest,
                        document_entities=_document_entities,
                        character_relations=_character_relations,
                        section_profile=section_profile,
                        style_rules=style_rules,
                        entity_records=registry.to_list(),
                        source_segments=paras,
                        pairs=pairs_to_query,
                        blocked_segment_ids=sorted(blocked_source_indexes),
                        local_segment_ids=sorted(
                            list(range(max(0, offset - 2), offset))
                            + list(range(offset + len(batch),
                                         min(len(paras), offset + len(batch) + 2)))),
                        distant_index=_dynamic_distant_index(),
                        token_budget=effective_context_budget,
                        ablations=effective_context_ablations,
                        offline=effective_context_offline,
                        experiment_id=str(state.get("experiment_id") or ""),
                    )
                    _dynamic_batch_record = _record_dynamic_context_batch(
                        state, bi, offset, len(texts), context_packet)
                    _dynamic_batch_started = time.perf_counter()
                else:
                    context_packet = _context.compile_context_packet(
                        document_profile=document_profile,
                        document_synopsis=document_synopsis,
                        section_digest=section_digest,
                        glossary_text=glossary_text,
                        previous_source=ctx_prev,
                        previous_target=previous_target,
                        next_source=ctx_next,
                        current_batch=texts,
                        style_rules=style_rules,
                        entity_hints=entity_hints,
                        context_budget_chars=max(5200, min(12000, effective_max_chars * 3)),
                        glossary_entries=selected, tm=tm, tm_index=_tm_prompt_index,
                        tm_segment_indexes=[offset + i for i, _ in to_translate],
                        target_lang=_tm_lang, pipeline_config=state.get("pipeline_config"),
                        document_entities=_document_entities,
                        character_relations=_character_relations,
                    )
                    if segment_paragraph is not None:
                        # 按自然段组批：告诉模型哪些句子同属一段（渲染时分段显示）。
                        context_packet["current_paragraphs"] = [
                            segment_paragraph[offset + i] for i, _ in to_translate]
            if tm_conflict_references:
                context_packet["tm_conflict_reference_context"] = [
                    {"segment_index": offset + i, **reference}
                    for i, reference in tm_conflict_references.items()]
            # #656: render this packet exactly once.  The prompt is built here and
            # both the provider request and the commit-path audit record consume
            # this result, instead of the commit path re-rendering the same
            # packet.  Rendering is a pure function of the packet.
            _rendered_prompt = None
            try:
                _rendered_text, _rendered_stats = \
                    _context.render_context_packet_with_stats(context_packet)
                _rendered_prompt = (_rendered_text, _rendered_stats)
            except Exception:
                # A packet the renderer rejects must fail the same way it did
                # before: inside translate_batch, not here.  Defer it.
                _rendered_prompt = None
            review_context = _runtime_review_context(
                state, offset, len(batch), glossary_text, style_rules, target_lang,
                provenance=_provenance_ledger)

            # 2) 未命中段落批次翻译
            _mark("_setup")
            empty_target_local_indexes: set[int] = set()
            if to_translate:
                _translation_runtime("translation_generation", f"正在翻译第 {offset + 1}–{offset + len(batch)} 段")
                # Per-request prompt cost, aggregated by the caller after the
                # batch commits.  Counts only: the prompt text never leaves the
                # request assembly.
                batch_prompt_cost = []
                try:
                    # 用途标注（#167）：事件里"已发送模型请求"要能对上这批段。
                    with llm_call_purpose(
                            f"正在翻译第 {offset + 1}–{offset + len(batch)} 段", operation_id="translation"):
                        targets = translate_batch(texts, ctx_prev, ctx_next, glossary_text, style_rules,
                                                  target_lang, translator_config["provider"],
                                                  translator_config["api_key"],
                                                  translator_config["model"],
                                                  context_packet=context_packet,
                                                  call_llm_fn=translator_call,
                                                  prompt_stats=batch_prompt_cost,
                                                  legacy_policy=legacy_policy,
                                                  result_cache=_result_cache,
                                                  rendered_prompt=_rendered_prompt,
                                                  enforce_alignment=not legacy_policy)
                except RuntimeError as batch_error:
                    _workflow_errors.raise_if_fatal(batch_error, job_id)
                    if "任务已请求取消" in str(batch_error):
                        raise
                    from folith import batch_alignment as _batch_alignment
                    err_code = str(getattr(batch_error, "error_code", "") or "")
                    bad_positions = list(getattr(batch_error, "affected_indexes", ()) or ())
                    localized_err = bool(getattr(batch_error, "localized", False))
                    prev_items = getattr(batch_error, "parsed_items", None)
                    global_affected = [
                        offset + to_translate[pos][0]
                        for pos in bad_positions
                        if isinstance(pos, int) and 0 <= pos < len(to_translate)
                    ]
                    failure = {
                        "batch": bi, "offset": offset, "segment_count": len(texts),
                        "reason": str(batch_error)[:500], "recovered": False,
                    }
                    if err_code:
                        failure["error_code"] = err_code
                    if global_affected:
                        failure["affected_indexes"] = global_affected
                    with commit_lock:
                        state.setdefault("translation_failures", []).append(failure)
                    safe_append_event({
                        "batch": bi, "offset": offset,
                        "phase": "translation_protocol_failed",
                        "reason": str(batch_error)[:240],
                        **({"error_code": err_code} if err_code else {}),
                    })
                    if len(texts) == 1:
                        if err_code in _batch_alignment.ALIGNMENT_ERROR_CODES and prev_items and len(prev_items) == 1:
                            # Keep bounded unrecovered alignment failure visible for blocking QA.
                            failure["recovery_mode"] = "retained_with_blocking_finding"
                            targets = list(prev_items)
                        else:
                            with commit_lock:
                                _save_translation_failure()
                            raise
                    elif localized_err and prev_items and len(prev_items) == len(texts) and bad_positions:
                        # Scoped recovery: keep unaffected items untouched and
                        # retry only the affected entries one-by-one (bounded).
                        failure["recovery_mode"] = "scoped_single_retry"
                        if on_caption:
                            on_caption(f"批次 {bi + 1} 局部条目异常，仅重译受影响条目...")
                        targets = list(prev_items)
                        all_ok = True
                        for pos in bad_positions:
                            if not (0 <= pos < len(to_translate)):
                                continue
                            if _runtime_cancel_requested(job_id):
                                raise RuntimeError("任务已请求取消")
                            local_i, single_src = to_translate[pos]
                            s_prev = [
                                str(batch[p]) for p in range(max(0, local_i - 2), local_i)
                            ] or list(ctx_prev)
                            s_next = [
                                str(batch[p]) for p in range(local_i + 1, min(len(batch), local_i + 3))
                            ] or list(ctx_next)
                            try:
                                retried_one = translate_batch(
                                    [single_src], s_prev, s_next, glossary_text, style_rules,
                                    target_lang, translator_config["provider"],
                                    translator_config["api_key"], translator_config["model"],
                                    context_packet=None, call_llm_fn=translator_call,
                                    prompt_stats=batch_prompt_cost,
                                    result_cache=_result_cache, legacy_policy=legacy_policy,
                                    enforce_alignment=not legacy_policy, max_attempts=2)[0]
                                if str(retried_one or "").strip():
                                    targets[pos] = retried_one
                            except RuntimeError as single_error:
                                _workflow_errors.raise_if_fatal(single_error, job_id)
                                if "任务已请求取消" in str(single_error):
                                    raise
                                single_code = str(getattr(single_error, "error_code", "") or "")
                                single_prev = getattr(single_error, "parsed_items", None)
                                if single_code in _batch_alignment.ALIGNMENT_ERROR_CODES and single_prev and len(single_prev) == 1:
                                    targets[pos] = single_prev[0]
                                    all_ok = False
                                else:
                                    failure["reason"] = str(single_error)[:500]
                                    with commit_lock:
                                        _save_translation_failure()
                                    raise
                        failure["recovered"] = all_ok
                    else:
                        failure["recovery_mode"] = "one_by_one"
                        if on_caption:
                            on_caption(f"批次 {bi + 1} 翻译返回格式或对齐异常，降级为逐段翻译...")
                        try:
                            partial_ok = [True]

                            def _single_recover(src, pkt, p_src, n_src):
                                try:
                                    return translate_batch(
                                        [src], p_src, n_src, glossary_text, style_rules, target_lang,
                                        translator_config["provider"], translator_config["api_key"],
                                        translator_config["model"], context_packet=pkt,
                                        call_llm_fn=translator_call, prompt_stats=batch_prompt_cost,
                                        result_cache=_result_cache, legacy_policy=legacy_policy,
                                        enforce_alignment=not legacy_policy, max_attempts=2)[0]
                                except RuntimeError as s_err:
                                    _workflow_errors.raise_if_fatal(s_err, job_id)
                                    if "任务已请求取消" in str(s_err):
                                        raise
                                    s_code = str(getattr(s_err, "error_code", "") or "")
                                    s_prev = getattr(s_err, "parsed_items", None)
                                    if s_code in _batch_alignment.ALIGNMENT_ERROR_CODES and s_prev and len(s_prev) == 1:
                                        partial_ok[0] = False
                                        return s_prev[0]
                                    raise

                            targets = _retry_helpers.translate_one_by_one_fallback(
                                to_translate, batch, batch_pairs, context_packet, ctx_prev, ctx_next,
                                offset=offset,
                                translate_single_fn=_single_recover,
                                cancel_check=lambda: _runtime_cancel_requested(job_id))
                        except Exception as single_error:
                            failure["reason"] = str(single_error)[:500]
                            with commit_lock:
                                _save_translation_failure()
                            raise
                        failure["recovered"] = partial_ok[0]
                empty_positions = [
                    position for position, target in enumerate(targets)
                    if not str(target or "").strip()]
                if empty_positions:
                    # A model can occasionally return an empty string for a
                    # short heading inside an otherwise valid batch.  Retry
                    # those segments once, then leave any still-empty target
                    # in place for the blocking finding/review gate instead of
                    # silently treating the paragraph as translated.
                    retry_sources = [
                        to_translate[position][1] for position in empty_positions]
                    retry_targets = None
                    try:
                        retry_targets = translate_batch(
                            retry_sources, ctx_prev, ctx_next, glossary_text,
                            style_rules, target_lang,
                            translator_config["provider"],
                            translator_config["api_key"],
                            translator_config["model"],
                            context_packet=None,
                            call_llm_fn=translator_call,
                            prompt_stats=batch_prompt_cost,
                            legacy_policy=legacy_policy,
                            enforce_alignment=not legacy_policy,
                            max_attempts=2)
                    except Exception as retry_error:
                        if _privacy_mode.is_privacy_blocked_error(retry_error) \
                                or "任务已请求取消" in str(retry_error):
                            raise
                        retry_targets = None
                    if retry_targets and len(retry_targets) == len(empty_positions):
                        for position, retried in zip(empty_positions, retry_targets):
                            if str(retried or "").strip():
                                targets[position] = retried
                    for position in empty_positions:
                        if not str(targets[position] or "").strip():
                            empty_target_local_indexes.add(
                                to_translate[position][0])
                with commit_lock:
                    _record_translation_prompt_cost(state, batch_prompt_cost)
                for (i, src), tgt in zip(to_translate, targets):
                    batch_pairs[i] = _line_break.generated_pair(
                        src, clean_xml_chars(tgt), preserve_lines=preserve_lines)
                    if i in empty_target_local_indexes:
                        batch_pairs[i]["empty_target_retry_exhausted"] = True
                    if i in tm_conflict_references:
                        batch_pairs[i].update(
                            tm_context_conflict=True, tm_match="context_conflict",
                            tm_review_reason="same_source_different_context")

            batch_sources = [p["source"] for p in batch_pairs]
            batch_targets = [p["target"] for p in batch_pairs]
            if _dynamic_batch_record is not None:
                # Stamp the real generation wall time on the experimental record
                # now that the batch's provider work is finished.
                _dynamic_batch_record["wall_s"] = round(
                    time.perf_counter() - _dynamic_batch_started, 3)
            from folith.terminology import (
                build_segment_glossary_evidence as _build_glossary_evidence,
                match_entry_ids_per_segment as _match_entry_ids_per_segment,
                surviving_glossary_entry_ids as _surviving_glossary_ids,
            )
            prompt_glossary_source = (
                _rendered_prompt[0] if _rendered_prompt is not None
                else _context._clip_glossary_lines(glossary_text, _context.GLOSSARY_CHARS_LIMIT)
            )
            _prompt_entry_ids = _surviving_glossary_ids(prompt_glossary_source, selected)
            if not _prompt_entry_ids and selected and not glossary_text.strip():
                _prompt_entry_ids = []
            _dropped_entry_ids = sorted(set(injected_ids) - set(_prompt_entry_ids) - (
                _locked_guard.locked_ids if not to_translate else set()))
            _batch_global_ids = [offset + i for i in range(len(batch_pairs))]
            _per_seg_matched_ids = _match_entry_ids_per_segment(
                batch_sources, glossary,
                document_profile=document_profile,
                section_profile=section_profile,
                segment_ids=_batch_global_ids,
            )
            _prompt_id_set = set(_prompt_entry_ids)
            for i, p in enumerate(batch_pairs):
                if i in blocked_local_indexes:
                    p.update(glossary_entry_ids=[], glossary_hash_used=frozen_hash)
                    continue
                if p.get("from_tm"):
                    seg_ids = [eid for eid in _per_seg_matched_ids[i]
                               if eid in _locked_guard.locked_ids]
                else:
                    seg_ids = [eid for eid in _per_seg_matched_ids[i]
                               if eid in _prompt_id_set]
                p.update(glossary_entry_ids=seg_ids, glossary_hash_used=frozen_hash)
            safe_append_event({
                "batch": bi, "offset": offset, "phase": "generation_done",
            })
            _mark("translation_generation")
            _translation_runtime("translation_qa", f"正在检查第 {bi + 1} 批译文")
            findings = [
                finding for finding in check_translation_batch(
                    batch_sources, batch_targets, glossary, target_lang,
                    section_profile=section_profile,
                    document_profile=document_profile,
                    source_links=_source_links,
                    concept_decisions=state.get("concept_decisions"),
                    segment_offset=offset)
                if finding.get("segment_index") not in blocked_local_indexes
            ]
            _mark("translation_deterministic_qa")

            # 3) 确定性问题自动修复（一轮）
            reviewable_local_indexes = [
                index for index in range(len(batch_pairs))
                if index not in blocked_local_indexes
            ]
            reviewable_segment_ids = [offset + index
                                      for index in reviewable_local_indexes]
            findings.extend(_project_style.check_state_batch(
                batch_sources, batch_targets, state))
            repair = _repair_stage.run_deterministic_repair(
                bi=bi, offset=offset, batch_pairs=batch_pairs,
                batch_sources=batch_sources, batch_targets=batch_targets,
                findings=findings, blocked_local_indexes=blocked_local_indexes,
                empty_target_local_indexes=empty_target_local_indexes,
                reviewable_local_indexes=reviewable_local_indexes,
                reviewable_segment_ids=reviewable_segment_ids,
                glossary=glossary, glossary_text=glossary_text,
                style_rules=style_rules, target_lang=target_lang,
                translator_config=translator_config,
                translator_call=translator_call,
                context_packet=context_packet, ctx_prev=ctx_prev, ctx_next=ctx_next,
                legacy_policy=legacy_policy, preserve_lines=preserve_lines,
                is_incomplete_translation=is_incomplete_translation,
                state=state, committed_pairs=pairs, paras=paras,
                document_profile=document_profile,
                document_synopsis=document_synopsis,
                section_digests=section_digests, findings_all=findings_all,
                enable_review=enable_review, reviewer_config=reviewer_config,
                reviewer_call=reviewer_call, review_context=review_context,
                section_profile=section_profile, source_links=_source_links,
                blocked_source_indexes=blocked_source_indexes,
                evidence_findings_index=_evidence_findings_index,
                on_caption=on_caption)
            findings = repair["findings"]
            fixable = repair["fixable"]
            batch_targets = repair["batch_targets"]
            repair_overlays_to_record = repair["repair_overlays"]
            review_evidence_to_record = repair["review_evidence"]
            usage_cap_stop = repair["cap_stop"]
            safe_append_event({
                "batch": bi, "offset": offset, "phase": "deterministic_qa_done",
            })
            _mark("translation_repair")

            # 4) 独立审校
            review_succeeded = False
            rfindings = []
            review_failed = False
            review_trace = None
            review_event_id = None
            formal_records = []
            promoted_review_events = []
            formal_segment_ids = reviewable_segment_ids
            evidence_index = None
            formal_packet = None
            # Deterministic pre-review gate.  In ``always`` mode this is a
            # no-op; in ``risk_selective`` mode a batch with no deterministic
            # risk signal is recorded as skipped instead of reviewed.  The
            # decision is made here, before any review input is built, so a
            # skipped batch pays neither the packet nor the request.
            review_skipped = False
            review_skip_reason = ""
            review_signals = None
            split_outcomes: List[Dict[str, Any]] = []
            parent_failed_trace = None
            if enable_review and effective_review_mode == _review_gate.REVIEW_MODE_RISK_SELECTIVE \
                    and formal_segment_ids:
                review_signals = _review_gate.batch_signals_from_context(
                    findings=findings,
                    fixable=fixable,
                    repair_attempted=bool(repair_overlays_to_record),
                    batch_pairs=batch_pairs,
                    blocked_local_indexes=blocked_local_indexes,
                    protocol_failure=any(
                        isinstance(item, dict) and item.get("batch") == bi
                        for item in (state.get("translation_failures") or [])),
                    findings_all=findings_all,
                    segment_ids=formal_segment_ids,
                    previous_source=(paras[offset - 1] if offset > 0 else ""),
                )
                run_review, review_skip_reason = \
                    _review_gate.should_run_independent_review(review_signals)
                review_skipped = not run_review
            if usage_cap_stop is None and run_review and enable_review and not review_skipped:
                _translation_runtime("translation_review", f"正在审校第 {bi + 1} 批译文")
                if formal_segment_ids:
                    with _critical_path.phase("review_input_state_copy") as _copy_sink:
                        # #656: no prefix copy; see _translation_evidence_index.
                        current_pairs = pairs
                        current_findings_all = findings_all
                        _copy_sink.traversed(2)
                    _critical_path.count("reviewer_calls_formal")
                    evidence_index = _translation_evidence_index(
                        paras, current_pairs, batch_pairs, glossary, document_profile,
                        document_synopsis, section_digests, current_findings_all,
                        blocked_source_indexes=blocked_source_indexes,
                        findings_index=_evidence_findings_index)
                    reviewable_pairs = [batch_pairs[index]
                                        for index in reviewable_local_indexes]
                    review_findings = [
                        finding for finding in findings
                        if finding.get("segment_index") not in blocked_local_indexes
                    ]
                    global_review_findings = _globalize_batch_findings(
                        review_findings, offset)
                    formal_packet = _translation_evidence.build_runtime_review_packet(
                        state, reviewable_pairs, formal_segment_ids, glossary,
                        deterministic_checks=global_review_findings,
                        review_context=review_context,
                    )
                    try:
                        raw_outcomes, parent_failed_trace = _review_batch_with_isolation(
                            state_ref=state,
                            batch_pairs=batch_pairs,
                            batch_sources=batch_sources,
                            batch_targets=batch_targets,
                            offset=offset,
                            formal_segment_ids=formal_segment_ids,
                            deterministic_checks=global_review_findings,
                            glossary=glossary,
                            glossary_text=glossary_text,
                            style_rules=style_rules,
                            target_lang=target_lang,
                            reviewer_config=reviewer_config,
                            reviewer_call=reviewer_call,
                            evidence_index=evidence_index,
                            review_context=review_context,
                            formal_packet=formal_packet,
                        )
                    except Exception as review_error:
                        if not _usage_caps.is_cap_stop(review_error):
                            raise
                        usage_cap_stop = review_error
                        raw_outcomes = [{
                            "segment_ids": list(formal_segment_ids),
                            "findings": [],
                            "failed": False,
                            "trace": None,
                        }]
                        parent_failed_trace = None
                    formal_event_base = (
                        f"translation-review-{job_id}-{bi}-formal-"
                        f"{len(state.get('review_evidence') or []) + len(review_evidence_to_record)}")
                    review_event_id = formal_event_base
                    is_split = len(raw_outcomes) > 1
                    if is_split and parent_failed_trace is not None:
                        parent_failed_trace["review_event_id"] = (
                            f"{formal_event_base}-split-parent")
                    review_trace = raw_outcomes[0]["trace"] if not is_split else None
                    failed_seg_set = set()
                    global_to_local = {
                        offset + index: index for index in range(len(batch_pairs))
                    }
                    for part_idx, outcome in enumerate(raw_outcomes):
                        part_event_id = (
                            f"{formal_event_base}-split-{part_idx}"
                            if is_split else formal_event_base
                        )
                        part_trace = outcome["trace"]
                        if part_trace is not None:
                            part_trace["review_event_id"] = part_event_id
                        part_records = []
                        if outcome["failed"]:
                            review_failed = True
                            failed_seg_set.update(outcome["segment_ids"])
                        elif usage_cap_stop is None:
                            review_succeeded = True
                            rfindings.extend(outcome["findings"])
                        for rf in outcome["findings"]:
                            sev = rf.get("severity")
                            if sev not in ("blocking", "actionable", "informational"):
                                continue
                            segment_id = rf.get("segment_id")
                            idx = global_to_local.get(segment_id)
                            if idx is None:
                                continue
                            record = _review_finding_record(rf, part_event_id)
                            if usage_cap_stop is not None:
                                part_records.append(record)
                                continue
                            _rejected = _locked_guard.rejected_suggestion_records(
                                record, batch_sources[idx], rf.get("suggested_target"),
                                segment_id, part_event_id, section_profile)
                            if _rejected:
                                part_records.extend(_rejected)
                                continue
                            if sev == "actionable" and rf.get("suggested_target") \
                                    and idx not in blocked_local_indexes:
                                with _critical_path.phase("reviewer_suggestion_overlay"):
                                    suggested = _segmentation.target_line_text(batch_sources[idx], clean_xml_chars(rf["suggested_target"]), preserve_lines=preserve_lines).strip()
                                    if suggested:
                                        old_target = batch_pairs[idx]["target"]
                                        overlay = _repair.create_overlay(
                                            [old_target], [suggested], [rf], "review_suggested",
                                            sources=[batch_sources[idx]],
                                            finding_segment_ids=[segment_id])
                                        recheck = _globalize_batch_findings(check_translation_batch(
                                            [batch_sources[idx]], [suggested], glossary, target_lang,
                                            section_profile=section_profile,
                                            document_profile=document_profile,
                                            source_links=_source_links, concept_decisions=state.get("concept_decisions")), segment_id)
                                        blind_trace = None
                                        blind_findings = []
                                        blind_failed = False
                                        if not any(f["severity"] in ("blocking", "actionable")
                                                   for f in recheck):
                                            with _critical_path.phase("review_input_state_copy") as _copy_sink:
                                                # #656: no prefix copy.
                                                cur_pairs = pairs
                                                cur_f_all = findings_all
                                                _copy_sink.traversed(2)
                                            blind_index = _translation_evidence_index(
                                                paras, cur_pairs, batch_pairs, glossary, document_profile,
                                                document_synopsis, section_digests, cur_f_all,
                                                blind=True, candidate_targets={segment_id: suggested},
                                                blocked_source_indexes=blocked_source_indexes,
                                                findings_index=_evidence_findings_index)
                                            suggested_packet = \
                                                _translation_evidence.build_runtime_review_packet(
                                                    state, [batch_pairs[idx]], [segment_id], glossary,
                                                    deterministic_checks=recheck,
                                                    review_context=review_context,
                                                    candidate_targets={segment_id: suggested},
                                                    blind=True,
                                                )
                                            try:
                                                with _critical_path.phase("reviewer_blind_validation"):
                                                    blind_findings, blind_failed, blind_trace = \
                                                        _translation_evidence.review_translation_batch_with_evidence(
                                                            [batch_sources[idx]], [suggested], glossary_text,
                                                            style_rules, target_lang,
                                                            reviewer_config["provider"],
                                                            reviewer_config["api_key"],
                                                            reviewer_config["model"], blind_index,
                                                            call_llm=reviewer_call, blind=True,
                                                            segment_ids=[segment_id], review_identity={
                                                                "input_hash": overlay["input_hash"],
                                                                "candidate_hash": overlay["candidate_hash"],
                                                            }, translation_core_packet=suggested_packet)
                                            except Exception as blind_error:
                                                if not _usage_caps.is_cap_stop(blind_error):
                                                    raise
                                                usage_cap_stop = blind_error
                                                part_records.append(record)
                                                break
                                            _critical_path.count("reviewer_calls_blind")
                                        overlay = _repair.evaluate_overlay(
                                            overlay, recheck, blind_findings, blind_failed,
                                            review_identity=(blind_trace or {}).get("review_identity"))
                                        repair_overlays_to_record.append({
                                            "batch": bi, "offset": offset,
                                            "batch_local_ordinal": idx,
                                            "segment_id": segment_id, **overlay,
                                            "blind_trace": blind_trace,
                                        })
                                        if overlay["status"] == "accepted":
                                            _locked_terms.apply_reviewer_target(batch_pairs[idx], suggested)
                                            if not _line_break.mark_if_mismatch(
                                                    batch_pairs[idx], batch_sources[idx],
                                                    suggested) and blind_trace:
                                                promoted_review_events.append((
                                                    blind_trace,
                                                    f"translation-review-{job_id}-{bi}-suggested-"
                                                    f"{segment_id}-{len(promoted_review_events)}",
                                                    segment_id,
                                                ))
                                        else:
                                            record["suggested_target"] = suggested
                                            part_records.append(record)
                                            if blind_trace:
                                                review_evidence_to_record.append({
                                                    "batch": bi, "phase": "suggested_shadow_review",
                                                    **blind_trace,
                                                })
                                        continue
                            part_records.append(record)
                        formal_records.extend(part_records)
                        if is_split:
                            split_outcomes.append({
                                "segment_ids": list(outcome["segment_ids"]),
                                "failed": bool(outcome["failed"]),
                                "trace": part_trace,
                                "event_id": part_event_id,
                                "records": part_records,
                            })
                    if failed_seg_set:
                        for local_idx, pair in enumerate(batch_pairs):
                            if (offset + local_idx in failed_seg_set
                                    and not pair.get("from_tm")
                                    and pair.get("target_provenance")
                                    != "source_review_required"):
                                pair["review_status"] = "review_failed"

                else:
                    review_succeeded = True
                _mark("translation_semantic_review")
            elif enable_review and review_skipped and formal_segment_ids:
                # Explicit skip provenance.  The batch is *not* reviewed, *not*
                # approved and *not* TM-eligible; the audit trail records the
                # deterministic signal set that justified the decision.
                review_event_id = (
                    f"translation-review-{job_id}-{bi}-skipped-low-risk")
                review_trace = {
                    "blind": False,
                    "segment_ids": list(formal_segment_ids),
                    "rounds": [],
                    "requests": [],
                    "evidence_ids": [],
                    "decision": _review_gate.SKIPPED_LOW_RISK,
                    "review_identity": {},
                    "review_mode": effective_review_mode,
                    "skip_reason": review_skip_reason,
                    "risk_signals": dict(review_signals or {}),
                    "completion_receipt": {
                        "status": _review_gate.SKIPPED_LOW_RISK,
                        "reviewed_segment_ids": [],
                        "reviewed_unit_count": 0,
                        "finding_count": 0,
                        "evidence_ids": [],
                        "review_identity": {},
                    },
                }
                _mark("translation_semantic_review_skipped")
            elif not run_review and enable_review and formal_segment_ids and not review_skipped:
                # #656: no prefix copy.  ``effective_pairs`` is an explicit
                # override from the caller and is used as-is.
                current_pairs = pairs if effective_pairs is None else effective_pairs
                current_findings_all = findings_all
                evidence_index = _translation_evidence_index(
                    paras, current_pairs, batch_pairs, glossary, document_profile,
                    document_synopsis, section_digests, current_findings_all,
                    blocked_source_indexes=blocked_source_indexes,
                    findings_index=_evidence_findings_index)
                reviewable_pairs = [batch_pairs[index]
                                    for index in reviewable_local_indexes]
                formal_packet = _translation_evidence.build_runtime_review_packet(
                    state, reviewable_pairs, formal_segment_ids, glossary,
                    deterministic_checks=_globalize_batch_findings(findings, offset),
                    review_context=review_context,
                )

            return {
                "bi": bi,
                "offset": offset,
                "batch": batch,
                "timings": timings,
                "llm_stats": llm_thread_stats_delta(_llm_before),
                "batch_pairs": batch_pairs,
                "batch_sources": batch_sources,
                "injected_ids": injected_ids,
                "prompt_entry_ids": _prompt_entry_ids,
                "dropped_entry_ids": _dropped_entry_ids,
                "entity_hints": entity_hints,
                "context_packet": context_packet,
                "context_render": _rendered_prompt,
                "section_digest": section_digest,
                "section_profile": section_profile,
                "blocked_local_indexes": blocked_local_indexes,
                "review_succeeded": review_succeeded,
                "review_skipped": review_skipped,
                "review_skip_reason": review_skip_reason,
                "review_signals": review_signals,
                "rfindings": rfindings,
                "review_failed": review_failed,
                "review_trace": review_trace,
                "review_event_id": review_event_id,
                "split_outcomes": split_outcomes,
                "parent_failed_trace": parent_failed_trace,
                "formal_records": formal_records,
                "promoted_review_events": promoted_review_events,
                "formal_segment_ids": formal_segment_ids,
                "repair_overlays": repair_overlays_to_record,
                "review_evidence": review_evidence_to_record,
                "findings": findings,
                "review_context": review_context,
                "glossary_text": glossary_text,
                "evidence_index": evidence_index,
                "formal_packet": formal_packet,
                "usage_cap_stop": usage_cap_stop is not None,
                "usage_cap_message": str(usage_cap_stop or ""),
            }
        finally:
            with commit_lock:
                active_batches.discard(bi)

    # Knowledge extraction only feeds hints to *later* batches, so its provider
    # round trip runs on a small pool and is folded in, in batch order, at a
    # later commit (or at the end of the stage).  Only the deterministic merge
    # runs on the serial commit path.  ``policy["pending"]`` records what has
    # been submitted but not merged, in the same state mutation that applies the
    # merge, so an interrupted run re-derives exactly those extractions.
    _knowledge_pool = ThreadPoolExecutor(
        max_workers=max(1, min(effective_concurrency, 4)),
        thread_name_prefix="ft-know")
    _knowledge_max_pending = max(2, _knowledge_pool._max_workers * 2)
    _knowledge_pending = []
    _knowledge_dirty = [False]
    # With one translation lane the next batch is translated only after this
    # commit, so merging here keeps its hints fresh (the sequential contract the
    # overlap strategies are measured against).  With several lanes the next
    # batches are already in flight, so nothing is lost by merging later.
    _knowledge_async = effective_concurrency > 1

    def _knowledge_extract_job(bi, sources, targets, segment_ids):
        _LLM_CTX.batch_id = bi + 1
        if inherited_base_url is not None:
            _LLM_CTX.base_url = inherited_base_url
        if inherited_reasoning is not None:
            _LLM_CTX.reasoning_effort = inherited_reasoning
        if inherited_modes is not None:
            _LLM_CTX.reasoning_modes = inherited_modes
        if inherited_job_id is not None:
            _RUNTIME_CTX.job_id = inherited_job_id
        # 用途标注（#167）：知识抽取与翻译/标注在事件里区分开。
        with llm_call_purpose("提取术语与知识", operation_id="knowledge"):
            return _knowledge.extract_batch(
                sources, targets, auxiliary_config["provider"],
                auxiliary_config["api_key"], auxiliary_config["model"],
                call_llm=auxiliary_call, segment_ids=segment_ids,
                cache=_knowledge_cache)

    def _submit_knowledge(bi, offset, segment_ids, provenance, sources, targets,
                          paragraphs, pair_context, reason="resumed"):
        _knowledge_pending.append({
            "batch": bi, "offset": offset, "reason": reason, "segment_ids": list(segment_ids),
            "provenance": provenance, "sources": list(sources),
            "paragraphs": paragraphs, "pairs": pair_context,
            "future": _knowledge_pool.submit(
                _knowledge_extract_job, bi, list(sources), list(targets),
                list(segment_ids)),
        })
        state["knowledge_feedback_policy"].setdefault("pending", []).append({
            "batch": bi, "offset": offset, "segment_ids": list(segment_ids),
            "provenance": provenance,
        })

    def _await_knowledge(entry):
        future = entry["future"]
        while True:
            try:
                return future.result(timeout=0.5)
            except FutureTimeoutError:
                if _runtime_cancel_requested(job_id):
                    raise RuntimeError("任务已请求取消")

    def _drain_knowledge(final=False):
        """Merge finished extractions in batch order; wait only under back-pressure."""
        candidates = state.get("knowledge_candidates") or []
        events, warnings = [], []
        policy = state["knowledge_feedback_policy"]
        while _knowledge_pending:
            head = _knowledge_pending[0]
            if not (final or head["future"].done()
                    or len(_knowledge_pending) > _knowledge_max_pending):
                break
            extraction = _await_knowledge(head)
            _knowledge_pending.pop(0)
            candidates, batch_events, warning = _knowledge.merge_extraction(
                extraction, head["paragraphs"], head["pairs"], glossary,
                existing_candidates=candidates,
                observation_provenance=head["provenance"],
                document_profile=document_profile,
                sections=sections,
                concept_decisions=state.get("concept_decisions"))
            for event in batch_events:
                event["batch"] = head["batch"]
            events.extend(batch_events)
            if warning:
                warnings.append((head["batch"], head["offset"], warning))
            policy["pending"] = [
                item for item in policy.get("pending") or []
                if item.get("batch") != head["batch"]]
            if not extraction.aborted:
                _critical_path.count("knowledge_observe_batch_calls")
            if extraction.cache_hit:
                _critical_path.count("knowledge_feedback_cache_hit")
                policy["cache_hits"] = policy.get("cache_hits", 0) + 1
                phase_name = "knowledge_feedback_cache_hit"
            else:
                policy["cache_misses"] = policy.get("cache_misses", 0) + 1
                phase_name = "knowledge_feedback_done"
            safe_append_event({
                "batch": head["batch"], "offset": head["offset"],
                "phase": phase_name, "candidate_count": len(candidates),
                "reason": head.get("reason"),
            })
        return candidates, events, warnings

    def _apply_knowledge_results(knowledge_candidates, knowledge_events,
                                 knowledge_warnings):
        for event in knowledge_events:
            offset = offsets[event.get("batch", 0)]
            state.setdefault("knowledge_events", []).append(event)
            if event.get("type") == "entity_observation":
                provenance = event.get("provenance") or "generated_observation"
                registry.observe(
                    event.get("source"), event.get("observed_target"),
                    entity_type=_entity_registry.entity_type_from_kind(
                        event.get("kind")),
                    segment_id=event.get("segment_id"), provenance=provenance,
                    confidence=0.7 if provenance == "reviewed" else 0.35,
                    behavior=event.get("behavior") or "translate")
            if event.get("type") == "target_conflict":
                segment_id = event.get("segment_id", offset)
                findings_all.append({
                    "segment_id": segment_id, "segment_index": segment_id,
                    "severity": "actionable",
                    "type": "knowledge_conflict",
                    "category": "terminology_consistency",
                    "summary": "观察到的译法与锁定术语不一致",
                    "source_span": event.get("source"),
                    "target_span": event.get("observed_target"),
                    "explanation": "翻译流中观察到的译法与项目锁定术语的首选译名不同，可能造成术语漂移。",
                    "recommendation": "核对当前语境是否构成合理例外；若不是，请统一为锁定术语的首选译名。",
                    "confidence": None, "detector": "Knowledge QA",
                    "diagnostic_version": 1,
                    "reason": event.get("reason") or "翻译流观察译法与锁定术语不一致",
                    "source": event.get("source"),
                    "observed_target": event.get("observed_target"),
                    "preferred_target": event.get("preferred_target"),
                    "entry_id": event.get("entry_id") or None,
                    "term_status": event.get("term_status") or "locked",
                    "scope": event.get("scope") or "document",
                })
        state["knowledge_candidates"] = knowledge_candidates
        state["translation_continuity"] = list(knowledge_candidates)
        state["entity_registry"] = registry.to_list()
        for warn_bi, warn_offset, knowledge_warning in knowledge_warnings:
            state["knowledge_feedback_failures"] = \
                state.get("knowledge_feedback_failures", 0) + 1
            state.setdefault("knowledge_events", []).append({
                "type": "extract_failed", "batch": warn_bi, "offset": warn_offset,
                "reason": knowledge_warning,
            })

    def _resume_knowledge_pending():
        for item in _resumed_knowledge_pending:
            ids = [i for i in item.get("segment_ids") or [] if isinstance(i, int)]
            if not ids or max(ids) >= len(pairs):
                continue  # the batch was truncated for re-translation
            _submit_knowledge(
                int(item.get("batch", 0)), int(item.get("offset", 0)), ids,
                item.get("provenance") or "generated_continuity",
                [pairs[i]["source"] for i in ids],
                [pairs[i]["target"] for i in ids],
                _knowledge_source_context(), _knowledge_pair_context())

    def _knowledge_source_context():
        return ["" if index in blocked_source_indexes else source
                for index, source in enumerate(paras)]

    def _knowledge_pair_context():
        return [
            {**pair, "source": "", "target": "", "initial_target": "",
             "accepted_target": ""}
            if index in blocked_source_indexes and isinstance(pair, dict)
            else pair
            for index, pair in enumerate(pairs)
        ]

    def _commit_batch(bundle):
        bi = bundle["bi"]
        _LLM_CTX.batch_id = bi + 1
        offset = bundle["offset"]
        # Captured before anything in this batch touches state: the journal
        # describes the delta against exactly this baseline, and no save happens
        # between here and the record being built, so the baseline cannot drift.
        _journal_patches = new_journal_patches()
        _journal_before = journal_baseline(state) if _journal_enabled else None
        batch = bundle["batch"]
        batch_pairs = bundle["batch_pairs"]
        batch_sources = bundle["batch_sources"]
        injected_ids = bundle["injected_ids"]
        context_packet = bundle["context_packet"]
        section_profile = bundle["section_profile"]
        blocked_local_indexes = bundle["blocked_local_indexes"]
        review_succeeded = bundle["review_succeeded"]
        review_skipped = bool(bundle.get("review_skipped"))
        review_skip_reason = str(bundle.get("review_skip_reason") or "")
        usage_cap_stop = bool(bundle.get("usage_cap_stop"))
        rfindings = bundle["rfindings"]
        review_failed = bundle["review_failed"]
        review_trace = bundle["review_trace"]
        review_event_id = bundle["review_event_id"]
        split_outcomes = list(bundle.get("split_outcomes") or [])
        parent_failed_trace = bundle.get("parent_failed_trace")
        formal_records = bundle["formal_records"]
        promoted_review_events = bundle["promoted_review_events"]
        formal_segment_ids = bundle["formal_segment_ids"]
        if split_outcomes:
            failed_segment_ids = {
                sid
                for part in split_outcomes
                if part.get("failed")
                for sid in part.get("segment_ids") or []
            }
            succeeded_segment_ids = {
                sid
                for part in split_outcomes
                if not part.get("failed")
                for sid in part.get("segment_ids") or []
            }
        else:
            failed_segment_ids = set(formal_segment_ids) if review_failed else set()
            succeeded_segment_ids = set(formal_segment_ids) if review_succeeded else set()

        # Record this batch's translation-phase timings. Provider latency and
        # request/failure counts come from the worker thread's own accounting,
        # so retries are visible per batch rather than inferred.
        _llm_delta = bundle.get("llm_stats") or {}
        _segment_count = len(bundle.get("batch") or [])
        with _critical_path.phase("commit_timing_record"):
            for _stage_name, _stage_timing in (bundle.get("timings") or {}).items():
                if str(_stage_name).startswith("_"):
                    continue
                _record_batch_stage(
                    _stage_name, bi, _stage_timing,
                    api_latency_s=(_llm_delta.get("api_latency_s") or 0.0)
                    if _stage_name == "translation_generation" else 0.0,
                    retry_count=int(_llm_delta.get("failures") or 0)
                    if _stage_name == "translation_generation" else 0,
                    segment_count=_segment_count,
                    llm_requests=int(_llm_delta.get("requests") or 0),
                    llm_failures=int(_llm_delta.get("failures") or 0),
                )
        _batch_timings = bundle.get("timings") or {}
        _gen_timing = _batch_timings.get("translation_generation")
        _batch_dur_ms = 0.0
        if _gen_timing:
            _batch_dur_ms = max(0.0, (_gen_timing[1] - _gen_timing[0]) * 1000.0)
        trace.record_batch(
            batch_id=bi + 1,
            segment_count=_segment_count,
            source_chars=sum(len(p.get("source", "")) for p in (bundle.get("batch_pairs") or [])),
            duration_ms=_batch_dur_ms,
            tm_hits=sum(1 for p in (bundle.get("batch_pairs") or []) if p.get("from_tm")),
            model_called=bool(bundle.get("to_translate")),
            job_id=job_id,
        )

        with _critical_path.phase("commit_log_append") as _log_sink:
            # #656: the batch already rendered this packet to build the prompt;
            # reuse it instead of rendering the whole prompt a second time.
            _context_render = bundle.get("context_render") or (None, None)
            if _context_render[0] is None or _context_render[1] is None:
                _context_metadata = _context.context_metadata(context_packet)
            else:
                _context_metadata = _context.context_metadata(
                    context_packet,
                    rendered_len=len(_context_render[0]),
                    render_stats=_context_render[1])
            state.setdefault("context_packet_log", []).append({
                "batch": bi,
                "offset": offset,
                **_context_metadata,
            })
            state.setdefault("glossary_injection_log", []).append(
                _locked_terms.glossary_injection_record(injected_ids, bundle, state, bi, offset))
            if bundle.get("repair_overlays"):
                state.setdefault("repair_overlays", []).extend(bundle["repair_overlays"])
            if bundle.get("review_evidence"):
                state.setdefault("review_evidence", []).extend(bundle["review_evidence"])
            _log_sink.traversed(len(state.get("context_packet_log") or []))

        # Follow-ups refer to the retained translation. Attach them to its
        # existing receipt so edits and later reviews supersede them normally.
        blind_rows = list(_repair.blind_followups(
            bundle.get("repair_overlays") or [], batch_pairs, offset, formal_records))
        formal_input = ((review_trace or {}).get("translation_core") or {}).get(
            "final_consumed_input_fingerprint")
        for row in blind_rows:
            if review_succeeded and formal_input and row["segment_id"] in formal_segment_ids:
                row["input_fingerprint"] = formal_input
                formal_records.append(_review_finding_record(row, review_event_id))
            else:
                findings_all.append(row)

        if enable_review and usage_cap_stop:
            for rec in formal_records:
                findings_all.append(rec)
            safe_append_event({
                "batch": bi, "offset": offset,
                "phase": "semantic_review_skipped_usage_cap",
            })
        elif enable_review and review_skipped:
            # Skipped by deterministic gating: record explicit provenance and
            # count it separately from both "reviewed" and "not reviewed".
            stats["batches_skipped_low_risk"] = \
                stats.get("batches_skipped_low_risk", 0) + 1
            stats["skipped_segments"] = (
                stats.get("skipped_segments", 0) + len(formal_segment_ids))
            if review_trace and review_event_id:
                _translation_evidence.register_runtime_review_event(
                    state, {"batch": bi, **review_trace}, [],
                    review_event_id, formal_segment_ids,
                    phase="risk_selective_skip", patches=_journal_patches)
            safe_append_event({
                "batch": bi, "offset": offset,
                "phase": "semantic_review_skipped_low_risk",
                "reason": review_skip_reason,
            })
        elif enable_review:
            stats["batches_reviewed"] += 1
            if split_outcomes:
                if parent_failed_trace:
                    state.setdefault("review_evidence", []).append({
                        "batch": bi,
                        "phase": "formal_review_split_parent",
                        **parent_failed_trace,
                    })
                for part in split_outcomes:
                    if not part.get("failed"):
                        for rec in part.get("records") or []:
                            findings_all.append(rec)
                    if part.get("trace") and part.get("event_id"):
                        _translation_evidence.register_runtime_review_event(
                            state, {"batch": bi, **part["trace"]},
                            part.get("records") or [],
                            part["event_id"], part["segment_ids"],
                            patches=_journal_patches)
                if review_failed:
                    stats["review_failed"] += 1
                    stats["review_failed_segments"] = (
                        stats.get("review_failed_segments", 0) + len(failed_segment_ids))
                    reason_counts = stats.setdefault("review_failure_reasons", {})
                    for part in split_outcomes:
                        if part.get("failed"):
                            kind = str((part.get("trace") or {}).get("failure_kind") or "unknown_failure")
                            reason_counts[kind] = reason_counts.get(kind, 0) + 1
            elif review_failed:
                stats["review_failed"] += 1
                stats["review_failed_segments"] = (
                    stats.get("review_failed_segments", 0) + len(failed_segment_ids))
                reason_counts = stats.setdefault("review_failure_reasons", {})
                kind = str((review_trace or {}).get("failure_kind") or "unknown_failure")
                reason_counts[kind] = reason_counts.get(kind, 0) + 1
                if review_trace and review_event_id:
                    _translation_evidence.register_runtime_review_event(
                        state, {"batch": bi, **review_trace}, formal_records,
                        review_event_id, formal_segment_ids,
                        patches=_journal_patches)
            else:
                for rec in formal_records:
                    findings_all.append(rec)
                if review_trace and review_event_id:
                    _translation_evidence.register_runtime_review_event(
                        state, {"batch": bi, **review_trace}, formal_records,
                        review_event_id, formal_segment_ids,
                        patches=_journal_patches)
            for promoted_trace, promoted_event_id, promoted_segment_id in \
                    promoted_review_events:
                _translation_evidence.register_runtime_review_event(
                    state, {"batch": bi, **promoted_trace}, [],
                    promoted_event_id, [promoted_segment_id],
                    phase="suggested_shadow_review", patches=_journal_patches)
            safe_append_event({
                "batch": bi, "offset": offset, "phase": "semantic_review_done",
            })
        else:
            safe_append_event({
                "batch": bi, "offset": offset, "phase": "semantic_review_skipped",
            })

        # 审校可能修改过译文：对最终译文整体复验一次确定性检查
        with _critical_path.phase("commit_recheck_deterministic") as _chk_sink:
            _chk_sink.traversed(len(batch_sources) + len(glossary))
            findings = [
                finding for finding in check_translation_batch(
                    batch_sources, [p["target"] for p in batch_pairs], glossary,
                    target_lang, section_profile=section_profile,
                    document_profile=document_profile,
                    source_links=_source_links,
                    concept_decisions=state.get("concept_decisions"),
                    segment_offset=offset)
                if finding.get("segment_index") not in blocked_local_indexes
            ]
            from folith.terminology import (
                build_segment_glossary_evidence as _build_glossary_evidence,
                compiled_glossary as _compiled_glossary_fn,
            )
            _ev_norm = normalize_glossary(glossary)
            _ev_matcher = _compiled_glossary_fn(_ev_norm)
            _ev_prompt_ids = (
                bundle["prompt_entry_ids"] if "prompt_entry_ids" in bundle
                else injected_ids
            )
            for idx, pair in enumerate(batch_pairs):
                pair["glossary_evidence"] = _build_glossary_evidence(
                    batch_sources[idx], pair.get("target") or "", _ev_norm,
                    segment_id=offset + idx,
                    document_profile=document_profile,
                    section_profile=section_profile,
                    prompt_entry_ids=(() if idx in blocked_local_indexes else _ev_prompt_ids),
                    checked=(idx not in blocked_local_indexes),
                    concept_decisions=state.get("concept_decisions"),
                    glossary_hash=str(frozen_hash or ""),
                    entries=_ev_norm,
                    matcher=_ev_matcher,
                )
            findings.extend(_project_style.check_state_batch(
                batch_sources, [p["target"] for p in batch_pairs], state))

        # 批内冲突检测（跨段同术语多译法）——在 TM 入库前执行
        with _critical_path.phase("commit_conflict_detection") as _cf_sink:
            safe_batch_pairs = []
            for index, pair in enumerate(batch_pairs):
                if index not in blocked_local_indexes:
                    safe_batch_pairs.append(pair)
                else:
                    safe_batch_pairs.append({**pair, "source": "", "target": ""})
            _cf_sink.traversed(len(glossary) * len(safe_batch_pairs))
            _batch_conflict_findings = []
            for cf in _detect_conflicts(safe_batch_pairs, glossary, sections=sections,
                                        concept_decisions=state.get("concept_decisions"),
                                        segment_offset=offset):
                cf["segment_index"] = cf["segment_id"]
                findings_all.append(cf)
                _batch_conflict_findings.append(cf)

        # 记录仍未解决的确定性问题
        with _critical_path.phase("commit_findings_merge") as _merge_sink:
            for f in findings:
                if f["severity"] in ("blocking", "actionable", "informational"):
                    segment_id = offset + f["segment_index"]
                    record = dict(f)
                    record.update({"segment_id": segment_id,
                                   "segment_index": segment_id,
                                   "severity": f["severity"], "type": "check",
                                   "detector": f.get("detector") or "Deterministic QA"})
                    findings_all.append(record)
            _merge_sink.traversed(len(findings_all))

        # 5) 批后知识反馈：只进入 candidate queue，不改变 frozen glossary.
        _knowledge_started = time.perf_counter()
        _knowledge_started_cpu = time.thread_time()
        accepted_for_knowledge = []
        review_bad_segments = {
            finding.get("segment_id")
            for finding in (rfindings if enable_review and review_succeeded else [])
            if finding.get("severity") in ("blocking", "actionable")
        }
        review_bad_segments.update(row["segment_id"] for row in blind_rows)
        for j, pair in enumerate(batch_pairs):
            if j in blocked_local_indexes:
                continue
            local_findings = [
                finding for finding in findings
                if finding.get("segment_index") == j
                and finding.get("severity") in ("blocking", "actionable")
            ]
            if (not pair.get("from_tm") and not local_findings
                    and offset + j not in review_bad_segments):
                accepted_for_knowledge.append(j)
        # Everything the project already knows about a name-like form: the
        # frozen glossary, the entity registry (including aliases) and the
        # provisional candidate queue.  #656: maintained incrementally -- the
        # glossary is fixed for the stage and both collections only grow, so
        # only the in-flight extraction set is re-derived per batch.
        _knowledge_known_forms.refresh_candidates(
            state.get("knowledge_candidates") or [])
        _knowledge_known_forms.refresh_records(registry.records)
        # A name queued in a still-unmerged extraction is already being
        # observed; do not pay for it again while that call is in flight.
        _knowledge_known_forms.set_pending([
            form.casefold()
            for _pending in _knowledge_pending
            for _source in _pending["sources"]
            for form in _knowledge.named_source_forms(_source)
        ])
        if knowledge_feedback_off:
            knowledge_due, knowledge_reason = False, "disabled_by_strategy"
        else:
            knowledge_due, knowledge_reason = _knowledge.should_run_knowledge_feedback(
                batch_index=bi, batch_count=len(batches),
                interval=feedback_interval,
                sources=[batch_sources[j] for j in accepted_for_knowledge],
                known_forms=_knowledge_known_forms,
                accepted_count=len(accepted_for_knowledge),
                force_every_batch=force_knowledge_feedback,
            )
        if usage_cap_stop:
            knowledge_due, knowledge_reason = False, "usage_cap_reached"
        if knowledge_due:
            _policy = state["knowledge_feedback_policy"]
            _policy["observed_batches"].append(bi)
            if knowledge_reason == "new_named_entity":
                _policy["signal_batches"].append(bi)
            knowledge_segment_ids = [offset + j for j in accepted_for_knowledge]
            # The provider call runs off the commit path (see
            # ``_submit_knowledge``); only submission and the in-order merge of
            # finished extractions are timed here, so this phase now measures
            # how long commit actually waited on the auxiliary model.
            with _critical_path.phase("commit_knowledge_llm") as _kb_sink:
                _submit_knowledge(
                    bi, offset, knowledge_segment_ids,
                    "reviewed" if review_succeeded else "generated_continuity",
                    [batch_sources[j] for j in accepted_for_knowledge],
                    [batch_pairs[j]["target"] for j in accepted_for_knowledge],
                    _knowledge_source_context(), _knowledge_pair_context(),
                    reason=knowledge_reason)
                _kb_sink.traversed(len(knowledge_segment_ids))
                _kb_sink.received(sum(len(batch_sources[j])
                                      for j in accepted_for_knowledge))
        else:
            state["knowledge_feedback_policy"]["skipped_batches"].append(bi)
            reasons = state["knowledge_feedback_policy"].setdefault(
                "skip_reasons", {})
            reasons[knowledge_reason] = reasons.get(knowledge_reason, 0) + 1
        with _critical_path.phase("commit_knowledge_llm"):
            knowledge_candidates, knowledge_events, knowledge_warnings = \
                _drain_knowledge(final=not _knowledge_async)
        _apply_knowledge_results(
            knowledge_candidates, knowledge_events, knowledge_warnings)
        # Provenance distinguishes three outcomes: a live model call, a replay
        # of an identical already-paid request, and a batch the policy skipped.
        # None of them is ever recorded as one of the others.  The first two
        # are recorded when their extraction is merged (``_drain_knowledge``).
        if not knowledge_due:
            safe_append_event({
                "batch": bi, "offset": offset, "phase": "knowledge_feedback_skipped",
                "reason": knowledge_reason,
            })
        _knowledge_finished = time.perf_counter()
        _record_batch_stage("knowledge_feedback", bi,
                            (_knowledge_started, _knowledge_finished),
                            candidate_count=len(knowledge_candidates),
                            segment_count=len(batch_pairs))
        # Same interval, recorded on the critical-path timeline so it can be
        # compared against the other commit buckets without re-reading stages.
        _critical_path.profiler().record(
            "commit_knowledge_feedback", _knowledge_finished - _knowledge_started,
            cpu_s=time.thread_time() - _knowledge_started_cpu)

        # 6) 审校通过的段落 -> 翻译记忆
        if enable_review and not usage_cap_stop:
            with _critical_path.phase("commit_tm_eligibility") as _tm_sink:
                # #656: "which findings touch this segment" is now an O(1) index
                # lookup (``commit_index.FindingsBySegment``) instead of a scan
                # of every accumulated finding for every pair in the batch.  The
                # index's own cost is only the findings appended since the last
                # batch, counted here so this phase's items stay honest.
                _tm_sink.traversed(len(batch_pairs) + _findings_index.sync())
                for j, p in enumerate(batch_pairs):
                    if j in blocked_local_indexes:
                        continue
                    if _line_break.status_guard(p, p.get("source"), p.get("target")):
                        continue
                    segment_id = offset + j
                    prev_src = (paras[segment_id - 1].replace('\n', ' ')
                                if segment_id > 0 else None)
                    next_src = (paras[segment_id + 1].replace('\n', ' ')
                                if segment_id + 1 < len(paras) else None)
                    seg_findings = _findings_index.by_segment(segment_id)
                    if not p.get("from_tm"):
                        if review_skipped:
                            # Not independently reviewed: explicit, and never
                            # promoted to TM or presented as reviewed/approved.
                            p["review_status"] = _review_gate.SKIPPED_LOW_RISK
                            p["reviewed"] = False
                        elif segment_id in failed_segment_ids or (
                                not split_outcomes and not review_succeeded):
                            p["review_status"] = "review_failed"
                            p["reviewed"] = False
                        elif seg_findings:
                            p["review_status"] = "reviewed_with_findings"
                            p["reviewed"] = False
                        else:
                            p["review_status"] = "reviewed_clean"
                    if p.get("tm_context_conflict"):
                        # #107：语境冲突把命中从"直接复用"降级为"建议 + 独立
                        # 审校"。只有本次审校真的通过，才成为可交付的译文；
                        # 它保留独立状态，方便工作台与审计说明"为什么没直接复用"。
                        if review_skipped:
                            p["review_status"] = _review_gate.SKIPPED_LOW_RISK
                            p["reviewed"] = False
                        elif segment_id in failed_segment_ids or (
                                not split_outcomes and not review_succeeded):
                            p["review_status"] = "review_failed"
                            p["reviewed"] = False
                        elif seg_findings or not _tm_eligible(p["source"], p["target"]):
                            p["review_status"] = "reviewed_with_findings"
                            p["reviewed"] = False
                        else:
                            p["reviewed"] = True
                            p["review_status"] = "reviewed_context_conflict"
                            p["accepted_target"] = p["target"]
                            p["target_provenance"] = "tm_context_conflict_reviewed"
                            stats["reviewed_segments"] += 1
                    if segment_id in succeeded_segment_ids and not review_skipped \
                            and not seg_findings \
                            and not p["from_tm"] \
                            and not p.get("tm_context_conflict") \
                            and _tm_eligible(p["source"], p["target"]):
                        p["reviewed"] = True
                        p["accepted_target"] = p["target"]
                        p["target_provenance"] = "tm_approved" if p.get("from_tm") else "reviewed"
                        if use_tm:
                            _key = tm_put(
                                tm, p["source"], p["target"], _tm_lang,
                                **{**tm_context_fields(prev_src, next_src),
                                   **_tm_promotion.tm_provenance_fields(
                                       _tm_promotion.TM_PROVENANCE_REVIEWED_CLEAN)})
                            if _key:
                                _norm = tm_normalize(p["source"])
                                if _norm and _norm not in tm_norm_index:
                                    tm_norm_index[_norm] = _key
                        stats["reviewed_segments"] += 1

        # #99: accumulate the terminology evidence this batch already produced
        # and prepare suggestions for earlier segments.  Pure local work, no
        # model call; it never writes pairs, review state or findings.  #656 runs
        # it inside the state commit, after the pairs land and before the journal
        # record is built, so the evidence travels with the batch delta instead
        # of forcing a full snapshot.
        def _observe_retrospective():
            with _critical_path.phase("commit_retrospective_suggestions") as _retro_sink:
                _evidence_key = _retrospective.EVIDENCE_KEY
                _suggestions_key = _retrospective.SUGGESTIONS_KEY
                _before_evidence = len(state.get(_evidence_key) or [])
                _before_suggestions = len(state.get(_suggestions_key) or [])
                _retro_counts = _retrospective.observe_batch(
                    state, findings=_batch_conflict_findings,
                    pairs=state.get("pairs") or [], glossary=glossary, batch=bi,
                    sections=sections)
                _retro_sink.traversed(len(_batch_conflict_findings))
                state["retrospective_stats"] = _retro_counts
                _after_evidence = len(state.get(_evidence_key) or [])
                _after_suggestions = len(state.get(_suggestions_key) or [])
                _pure_append = (
                    _after_evidence - _before_evidence
                    == _retro_counts.get("evidence_added")
                    and _after_suggestions - _before_suggestions
                    == _retro_counts.get("suggestions_added"))
                if _pure_append:
                    return False
                # Bounded-cap pruning rewrote the list; describe nothing and let
                # the commit take an authoritative snapshot for this batch.
                if _journal_before is not None:
                    _journal_before["len"][_evidence_key] = _after_evidence
                    _journal_before["len"][_suggestions_key] = _after_suggestions
                return True

        _translation_runtime("state_commit", f"正在写入第 {bi + 1} 批译文")
        _snapshot_taken_before = _snapshot_stats["taken"]
        _state_commit_started = time.perf_counter()
        _state_commit_started_cpu = time.thread_time()
        _commit_translation_batch(
            batch_pairs, offset, bi, _journal_before, _journal_patches,
            [_finalization.segment_id(job_id, offset + index, pair)
             for index, pair in enumerate(batch_pairs)],
            after_pairs_commit=_observe_retrospective)
        _state_commit_finished = time.perf_counter()
        _translation_runtime("state_commit_done", f"已保存第 {bi + 1} 批译文", saved=True)
        _critical_path.profiler().record(
            "commit_state_commit", _state_commit_finished - _state_commit_started,
            cpu_s=time.thread_time() - _state_commit_started_cpu)
        _record_batch_stage("state_commit", bi,
                            (_state_commit_started, _state_commit_finished),
                            segment_count=len(batch_pairs),
                            snapshot_taken=(
                                _snapshot_stats["taken"] > _snapshot_taken_before))
        safe_append_event({
            "batch": bi, "offset": offset, "phase": "state_commit_done",
            "pairs_count": len(pairs),
        })
        tm_entries = _tm_promotion.batch_promotion_entries(
            batch_pairs, offset=offset, paras=paras,
            enable_review=enable_review, use_tm=use_tm,
            review_succeeded=review_succeeded, review_failed=review_failed,
            review_skipped=review_skipped,
            blocked_local_indexes=blocked_local_indexes, findings=findings)
        if tm_entries:
            _tm_promotion.apply_entries_to_tm(tm, tm_entries, _tm_lang)
            # Accumulate onto the snapshot window instead of rewriting the whole
            # project TM once per batch.  Recovery does not depend on this
            # write: `checkpoint.reconcile_translation_memory` rebuilds the
            # cache from `state["pairs"]` plus any unacknowledged
            # `tm_promotion_pending` event.
            _pending_tm_entries.extend(tm_entries)
            _pending_tm_window["batch"] = bi
            _pending_tm_window["offset"] = offset


    def _prepare_batch(bi, run_review=True, effective_pairs=None, *, already_queued=False):
        if not already_queued:
            _batch_timing(job_id, "translation", bi + 1, "queued")
        _batch_timing(job_id, "translation", bi + 1, "worker_started", review_in_worker=run_review)
        try:
            bundle = _process_batch_payload(bi, run_review, effective_pairs)
            _batch_timing(job_id, "translation", bi + 1, "result_ready", review_in_worker=run_review)
            return bundle
        except BaseException as exc:
            _batch_timing(job_id, "translation", bi + 1, "worker_failed", error_type=type(exc).__name__)
            raise

    def _submit_batch(executor, bi):
        _batch_timing(job_id, "translation", bi + 1, "queued")
        return executor.submit(_prepare_batch, bi, already_queued=True)

    def _commit_batch_with_timing(bundle):
        bi = bundle["bi"]
        _batch_timing(job_id, "translation", bi + 1, "commit_started")
        status = "failed"
        try:
            _commit_batch(bundle)
            status = "completed"
        finally:
            _batch_timing(job_id, "translation", bi + 1, "commit_finished", status=status)

    overlap_active = (
        review_overlap_enabled(review_overlap, state.get("pipeline_config"))
        and bool(enable_review)
        and effective_concurrency <= 1
    )
    state["batch_plan"]["review_overlap_enabled"] = bool(overlap_active)

    # #647 分节调度：并行单位换成章节，章节之间并行、章节内批次顺序执行。
    # 已开译、且上一次运行不是分节调度的任务继续走历史窗口预提交——它之前发出
    # 的请求是按窗口组装的，续跑时不该换（#644/CX-49 的「旧任务请求不变」同样
    # 适用于调度）；分节任务自己续跑则继续分节（请求与一次跑完逐条相同）。
    # 还没开译的任务没有「原来的请求」，直接用它。
    #
    # 规划与 ``batch_plan.scheduling`` 标记必须在 ``journal_baseline`` 快照之前
    # 落盘：硬崩溃发生在第一个 cadence 快照之前时，日志回放只恢复到最后一次
    # 快照里有的字段，晚写的标记会丢，续跑就会静默退回旧调度。
    section_groups = _section_scheduler.plan_section_groups(
        batches, section_units, start_batch=start_batch)
    use_section_pipeline = (
        effective_concurrency > 1
        and (len(batches) - start_batch) > 1
        and len(section_groups) > 1
        and (start_batch == 0
             or previous_scheduling.get("mode") == "section_pipeline")
    )
    if use_section_pipeline:
        state["batch_plan"]["scheduling"] = {
            "mode": "section_pipeline", "sections": len(section_groups)}

    # The journal describes each batch against the state as it is *now*, but
    # replay applies it to the last snapshot on disk.  Everything this function
    # changed before the first batch (source-quality findings, the quality gate,
    # review stats, truncated pairs) is in neither, so the first record's
    # ``extend.base`` would not match and replay would stop after one batch.
    # One baseline snapshot per run closes that hole; it is not per-batch.
    if _journal_enabled and start_batch < len(batches):
        _flush_state_snapshot("journal_baseline")

    _translated_pair_count = sum(bool(str(pair.get("target") or "").strip())
                                 for pair in pairs)
    # #647 分节调度的上下文基线：阶段开始时已提交的译文冻结在这里（恢复点），
    # 之后只追加本章节刚产出的批次。一个批次的提示词因此只取决于它自己的章节
    # 和恢复点，与其它章节「此刻提交到哪」无关——并行的章节不会让同一份输入
    # 生成不同的请求。
    _stage_base_pairs = list(pairs)

    def _section_pair_context(bi, staged, group):
        staged_by_index = {}
        for prev_bi, prev_pairs in staged:
            prev_offset = offsets[prev_bi]
            for position, pair in enumerate(prev_pairs):
                staged_by_index[prev_offset + position] = pair
        # 只把本章节的段落当作「前文」：并行章节之间没有先后关系，跨章节的
        # 已提交译文若混进来，同一份输入的请求就会随线程时序变化。章节区间取
        # 完整的段范围（不是本组批次覆盖的部分），断点续跑时才能看到本节已提交
        # 的前几批。
        last_bi = group.batch_indexes[-1]
        start = (group.start_segment if group.start_segment is not None
                 else offsets[group.batch_indexes[0]])
        end = (group.end_segment if group.end_segment is not None
               else offsets[last_bi] + len(batches[last_bi]) - 1)
        return _section_scheduler.BatchPairContext(
            _stage_base_pairs, staged_by_index, offsets[bi], start=start, end=end)

    try:
        _resume_knowledge_pending()
        if overlap_active and (len(batches) - start_batch) > 1:
            in_flight_cap = review_overlap_max_in_flight(
                max_review_in_flight, state.get("pipeline_config")
            )
            strategy_mode = review_overlap_strategy_mode(
                review_overlap_strategy, state.get("pipeline_config")
            )
            state["batch_plan"]["review_overlap_in_flight_cap"] = in_flight_cap
            state["batch_plan"]["review_overlap_strategy"] = strategy_mode
            scheduler = _review_scheduler.ReviewScheduler(
                max_in_flight=in_flight_cap, reviewer_workers=in_flight_cap
            )
            staged_batches = {}
            staged_pairs = {}
            gen_timings = {}
            next_commit = start_batch
            cap_stop_box = [None]

            def _drain_one_commit(target_bi):
                bundle = staged_batches.pop(target_bi)
                if not bundle.get("_review_submitted"):
                    if bundle.get("usage_cap_stop") or cap_stop_box[0] is not None:
                        bundle["usage_cap_stop"] = True
                    _commit_batch_with_timing(bundle)
                    staged_pairs.pop(target_bi, None)
                    return
                idle_wait_start = time.perf_counter()
                try:
                    rev_res = scheduler.wait_for_batch(target_bi)
                except Exception as review_error:
                    if not _usage_caps.is_cap_stop(review_error):
                        raise
                    if cap_stop_box[0] is None:
                        cap_stop_box[0] = review_error
                    bundle["usage_cap_stop"] = True
                    bundle["usage_cap_message"] = str(review_error)
                    _commit_batch_with_timing(bundle)
                    staged_pairs.pop(target_bi, None)
                    return
                idle_wait = time.perf_counter() - idle_wait_start
                if idle_wait > 0.0001:
                    scheduler.record_translator_idle(idle_wait)

                overlap_s = 0.0
                for g_bi, (g_start, g_end) in gen_timings.items():
                    if g_bi > target_bi:
                        overlap_interval = max(
                            0.0,
                            min(rev_res.finished_at_s, g_end) - max(rev_res.started_at_s, g_start),
                        )
                        overlap_s += overlap_interval
                overlap_s = min(rev_res.total_wall_s, overlap_s)
                exposed_s = max(0.0, rev_res.total_wall_s - overlap_s)
                scheduler.record_hidden_latency(overlap_s)
                scheduler.record_exposed_latency(exposed_s)

                bundle["review_succeeded"] = rev_res.review_succeeded
                bundle["review_skipped"] = bool(rev_res.review_skipped)
                bundle["review_skip_reason"] = str(rev_res.review_skip_reason or "")
                bundle["rfindings"] = rev_res.rfindings
                bundle["review_failed"] = rev_res.review_failed
                bundle["review_trace"] = rev_res.review_trace
                bundle["review_event_id"] = rev_res.review_event_id
                bundle["split_outcomes"] = list(rev_res.split_outcomes or [])
                bundle["parent_failed_trace"] = rev_res.parent_failed_trace
                bundle["formal_records"] = rev_res.formal_records
                bundle["promoted_review_events"] = rev_res.promoted_review_events
                bundle["repair_overlays"].extend(rev_res.repair_overlays)
                bundle["review_evidence"].extend(rev_res.review_evidence)

                if rev_res.review_failed:
                    failed_ids_for_overlap = (
                        {
                            sid
                            for part in rev_res.split_outcomes
                            if part.get("failed")
                            for sid in part.get("segment_ids") or []
                        }
                        if rev_res.split_outcomes
                        else set(bundle["formal_segment_ids"])
                    )
                    for local_idx, pair in enumerate(bundle["batch_pairs"]):
                        if (bundle["offset"] + local_idx in failed_ids_for_overlap
                                and not pair.get("from_tm")
                                and pair.get("target_provenance")
                                != "source_review_required"):
                            pair["review_status"] = "review_failed"

                if rev_res.accepted_suggestions:
                    for idx, suggested in rev_res.accepted_suggestions.items():
                        pair = bundle["batch_pairs"][idx]
                        pair["target"] = suggested
                        _line_break.mark_if_mismatch(
                            pair, bundle["batch_sources"][idx], suggested)

                bundle["timings"]["translation_semantic_review"] = (
                    rev_res.started_at_s, rev_res.finished_at_s
                )
                bundle["llm_stats"]["api_latency_s"] = (
                    bundle["llm_stats"].get("api_latency_s", 0.0) + rev_res.api_latency_s
                )
                bundle["llm_stats"]["requests"] = (
                    bundle["llm_stats"].get("requests", 0) + rev_res.llm_requests
                )
                bundle["llm_stats"]["failures"] = (
                    bundle["llm_stats"].get("failures", 0) + rev_res.llm_failures
                )

                _commit_batch_with_timing(bundle)
                staged_pairs.pop(target_bi, None)

            try:
                for bi in range(start_batch, len(batches)):
                    if cap_stop_box[0] is not None:
                        break
                    try:
                        _runtime_pause_checkpoint(job_id)
                        cancelled = _runtime_cancel_requested(job_id)
                    except Exception as checkpoint_error:
                        if not _usage_caps.is_cap_stop(checkpoint_error):
                            raise
                        cap_stop_box[0] = checkpoint_error
                        break
                    if cancelled:
                        scheduler.cancel()
                        raise RuntimeError("任务已请求取消")

                    if strategy_mode == "stable":
                        while next_commit < bi:
                            _drain_one_commit(next_commit)
                            next_commit += 1
                            if cap_stop_box[0] is not None:
                                break
                        if cap_stop_box[0] is not None:
                            break

                    effective_pairs = list(pairs)
                    for prev_bi in sorted(staged_pairs.keys()):
                        if prev_bi < bi:
                            effective_pairs.extend(staged_pairs[prev_bi])

                    gen_start = time.perf_counter()
                    try:
                        bundle = _prepare_batch(
                            bi, run_review=False, effective_pairs=effective_pairs
                        )
                    except Exception as prepare_error:
                        if not _usage_caps.is_cap_stop(prepare_error):
                            raise
                        cap_stop_box[0] = prepare_error
                        break
                    gen_end = time.perf_counter()
                    gen_timings[bi] = (gen_start, gen_end)

                    staged_batches[bi] = bundle
                    staged_pairs[bi] = [dict(p) for p in bundle["batch_pairs"]]
                    if bundle.get("usage_cap_stop"):
                        if cap_stop_box[0] is None:
                            cap_stop_box[0] = _usage_caps.cap_error(
                                bundle.get("usage_cap_message"))
                        break

                    # Drain ready prior batches (< bi) or when backpressure requires it
                    while next_commit < bi and (
                        scheduler.in_flight_count() >= in_flight_cap
                        or scheduler.has_result(next_commit)
                    ):
                        _drain_one_commit(next_commit)
                        next_commit += 1
                        if cap_stop_box[0] is not None:
                            break
                    if cap_stop_box[0] is not None:
                        break

                    snapshot = _review_scheduler.BatchReviewSnapshot.create(
                        batch_index=bi,
                        offset=bundle["offset"],
                        batch_pairs=bundle["batch_pairs"],
                        glossary=glossary,
                        glossary_text=bundle.get("glossary_text") or "",
                        glossary_ids=bundle["injected_ids"],
                        glossary_hash=frozen_hash or "",
                        style_rules=style_rules,
                        target_lang=target_lang,
                        section_profile=bundle["section_profile"],
                        deterministic_findings=bundle["findings"],
                        blocked_local_indexes=bundle["blocked_local_indexes"],
                        review_context=bundle["review_context"],
                        formal_segment_ids=bundle["formal_segment_ids"],
                        evidence_index=bundle["evidence_index"],
                        formal_packet=bundle["formal_packet"],
                        translator_model=str(translator_config.get("model") or ""),
                        paras=paras,
                        committed_pairs=list(pairs),
                        findings_all=list(findings_all),
                        document_profile=document_profile or {},
                        document_synopsis=document_synopsis or {},
                        section_digests=section_digests or [],
                        state_ref=state,
                        base_evidence_count=(
                            len(state.get("review_evidence") or [])
                            + len(bundle.get("review_evidence") or [])
                        ),
                        review_gate_skip=bool(bundle.get("review_skipped")),
                        review_gate_reason=str(bundle.get("review_skip_reason") or ""),
                        review_gate_signals=bundle.get("review_signals"),
                    )
                    scheduler.submit(
                        snapshot,
                        lambda s: _execute_batch_review(
                            s, reviewer_call, reviewer_config, job_id, enable_review
                        ),
                    )
                    bundle["_review_submitted"] = True

                while next_commit in staged_batches:
                    if cap_stop_box[0] is None and _runtime_cancel_requested(job_id):
                        scheduler.cancel()
                        raise RuntimeError("任务已请求取消")
                    _drain_one_commit(next_commit)
                    next_commit += 1
                if cap_stop_box[0] is not None:
                    raise cap_stop_box[0]
            finally:
                scheduler.shutdown(wait=False)
                overlap_stats = scheduler.stats_snapshot()
                metrics = _review_scheduler.compute_overlap_metrics(overlap_stats)
                state["review_overlap"] = metrics
                if profiler is not None and "translation_semantic_review" in _translation_stages:
                    _translation_stages["translation_semantic_review"].record["metadata"][
                        "review_overlap"
                    ] = metrics
        elif effective_concurrency <= 1 or (len(batches) - start_batch) <= 1:
            for bi in range(start_batch, len(batches)):
                _runtime_pause_checkpoint(job_id)
                if _runtime_cancel_requested(job_id):
                    raise RuntimeError("任务已请求取消")
                bundle = _prepare_batch(bi)
                _commit_batch_with_timing(bundle)
                if bundle.get("usage_cap_stop"):
                    raise _usage_caps.cap_error(bundle.get("usage_cap_message"))
        else:
            # #647：分节调度（判定与 plan 上面已经算好，登记也已在
            # journal_baseline 之前落盘，崩溃回放才能接着用分节调度）。
            if use_section_pipeline:
                pipeline = _section_scheduler.SectionBatchPipeline(
                    section_groups,
                    prepare=lambda bi, previous: _prepare_batch(
                        bi, effective_pairs=previous),
                    commit=_commit_batch_with_timing,
                    concurrency=effective_concurrency,
                    pair_context=_section_pair_context,
                    pause_check=lambda: _runtime_pause_checkpoint(job_id),
                    cancel_check=lambda: _runtime_cancel_requested(job_id),
                )
                state["batch_plan"]["scheduling"].update(pipeline.run())
            else:
                from folith import cap_drain as _cap_drain
                _cap_drain.run_pool_batches(
                    start_batch=start_batch, total_batches=len(batches),
                    concurrency=effective_concurrency,
                    submit=lambda executor, bi: _submit_batch(executor, bi),
                    commit=_commit_batch_with_timing,
                    pause_check=lambda: _runtime_pause_checkpoint(job_id),
                    cancel_check=lambda: _runtime_cancel_requested(job_id))
        # Every submitted extraction is merged before the stage ends, so the
        # final batch is observed and nothing is left pending.
        if _knowledge_pending:
            _apply_knowledge_results(*_drain_knowledge(final=True))
            _knowledge_dirty[0] = True
    finally:
        # Abandon extractions still in flight on cancel/failure: they stay in
        # ``policy["pending"]`` and are re-derived on resume.
        _knowledge_pool.shutdown(wait=False, cancel_futures=True)
        # The ft-trans pool (if any) has joined its workers by now.
        _release_dead_pool_clients()
        # Mandatory immediate snapshot on leaving the loop: normal completion,
        # user cancellation and fatal failure all converge here, so a committed
        # batch can never be left sitting inside the deferred cadence window.
        # The TM check matters on its own: the last batch's promotions are only
        # accumulated *after* the cadence decision, so a final cadence flush can
        # leave them pending with `_pending_snapshot_batches` already back to 0.
        if _pending_snapshot_batches or _pending_tm_entries \
                or _knowledge_dirty[0] \
                or (_journal_enabled
                    and _journal_seq > _state_journal.cursor(state)):
            _flush_state_snapshot("loop_exit")
        if sys.exc_info()[1] is not None and profiler is not None:
            error = sys.exc_info()[1]
            status = "cancelled" if "请求取消" in str(error) else "failed"
            try:
                for stage in _translation_stages.values():
                    stage.finish(status=status, persist=False)
                profiler.persist()
            except Exception:
                pass  # Keep the original workflow/storage failure authoritative.

    # 全局冲突检测（跨批次），与批内结果去重
    batch_conflict_keys = {(f.get("type"), f.get("entry_id"),
                            f.get("segment_index"), True)
                           for f in findings_all if f.get("conflict")}
    safe_pairs = []
    for index, pair in enumerate(pairs):
        if index not in blocked_source_indexes:
            safe_pairs.append(pair)
        else:
            safe_pairs.append({**pair, "source": "", "target": ""})
    global_conflict_findings = []
    for cf in _detect_conflicts(safe_pairs, glossary, sections=sections, concept_decisions=state.get("concept_decisions")):
        cf["segment_index"] = cf["segment_id"]
        key = (cf.get("type"), cf.get("entry_id"), cf.get("segment_index"), True)
        if key not in batch_conflict_keys:
            findings_all.append(cf)
            global_conflict_findings.append(cf)
    if global_conflict_findings:
        _retrospective.observe_book(
            state, findings=global_conflict_findings,
            pairs=state.get("pairs") or [], glossary=glossary, sections=sections)
    state["entity_registry"] = registry.to_list()
    existing_entity_conflicts = {
        (item.get("type"), item.get("segment_index"), item.get("source"))
        for item in findings_all
    }
    for conflict in entity_consistency_queue(state):
        key = (conflict.get("type"), conflict.get("segment_index"),
               conflict.get("source"))
        if key not in existing_entity_conflicts:
            findings_all.append(conflict)
            existing_entity_conflicts.add(key)

    state["state_journal"] = {
        "enabled": bool(_journal_enabled),
        "records": _journal_stats["records"],
        "bytes": _journal_stats["bytes"],
        "unusable_batches": _journal_stats["unusable"],
        "budget_bytes": _journal_budget_bytes,
        "cursor": _state_journal.cursor(state),
        "snapshots": _snapshot_stats["taken"],
        "deferred_batches": _snapshot_stats["deferred"],
    }
    _delivery.record_finding_counts(state, findings_all, stats)

    # Runtime-telemetry cost for this run: how much wall time the (now
    # coalesced) runtime persistence actually consumed.  Recorded as a stage so
    # it can be compared against generation/review without touching the state
    # machine.
    if profiler is not None and _translation_stages:
        with _critical_path.phase("commit_telemetry"):
            _telemetry_end = runtime_persistence_stats()
            _critical_path.count("telemetry_state_writes",
                                 _telemetry_end["state_writes"]
                                 - _telemetry_start["state_writes"])
            _critical_path.count("telemetry_event_appends",
                                 _telemetry_end["event_appends"]
                                 - _telemetry_start["event_appends"])
            _critical_path.count("telemetry_fsyncs",
                                 _telemetry_end["fsyncs"]
                                 - _telemetry_start["fsyncs"])
        _telemetry_stage = _translation_stages.get("runtime_telemetry")
        if _telemetry_stage is not None:
            _telemetry_stage.record["metadata"].update({
                "state_writes": int(_telemetry_end["state_writes"]
                                    - _telemetry_start["state_writes"]),
                "event_appends": int(_telemetry_end["event_appends"]
                                     - _telemetry_start["event_appends"]),
                "fsyncs": int(_telemetry_end["fsyncs"]
                              - _telemetry_start["fsyncs"]),
                "state_write_seconds": round(
                    _telemetry_end["state_write_seconds"]
                    - _telemetry_start["state_write_seconds"], 6),
                "event_append_seconds": round(
                    _telemetry_end["event_append_seconds"]
                    - _telemetry_start["event_append_seconds"], 6),
                "batch_count": len(batches),
            })
            _telemetry_stage.finish(status="completed", persist=False)
        for _stage_name, _stage in _translation_stages.items():
            if _stage_name != "runtime_telemetry":
                _stage.finish(status="completed", persist=False)
        # One artifact write for the whole translation phase instead of one per
        # stage: the stages share a single performance.json, so closing them
        # together must not re-serialize every prior stage eight times.
        profiler.persist()
    if use_translation_cache:
        with commit_lock:
            _flush_result_cache()
            state["translation_cache"] = _result_cache.stats()
    if use_knowledge_cache:
        with commit_lock:
            _flush_knowledge_cache()
            state["knowledge_cache"] = _knowledge_cache.stats()
    if global_conflict_findings:
        _flush_state_snapshot("retrospective_global")
    return state



# ================= 文档/表格生成 =================
EN_FONT = "Times New Roman"
CN_FONT = "宋体"

# 自动标注三色：生僻词=红、专业名词（特殊译法）=黄、翻译难点句=青绿
ANNOTATION_COLORS = {"rare": "C00000", "domain": "BF8F00", "hard": "008080"}
ANNOTATION_LABELS = {"rare": "生僻词/难词", "domain": "专业名词（特殊译法）",
                     "hard": "翻译难点句（特别译法）"}



def _is_markdown_table_separator(line):
    cells = _markdown_table_row(line)
    return bool(cells) and all(re.fullmatch(r":?-{3,}:?", cell) for cell in cells)



# ================= 任务持久化（真正的断点续传）=================
def _ensure_output_dir():
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)


def is_onboarded():
    """首次使用引导标记：成功配置并测试通过 AI 引擎后置位。"""
    return (OUTPUT_DIR / ".onboarded").exists()


def mark_onboarded():
    _ensure_output_dir()
    (OUTPUT_DIR / ".onboarded").touch()


def provider_config_path():
    return OUTPUT_DIR / PROVIDER_CONFIG_FILE


def save_provider_config(provider, model, api_key, base_url=None, reviewer=None,
                         reasoning_effort=None, connections=None, connection_roles=None,
                         connection_models=None, connection_levels=None,
                         may_forward=None):
    """把 AI 引擎配置落盘（本地单机工具，0600 权限），重启后自动加载。"""
    from folith.engine.connection_settings_persistence import save_provider_config as _save
    return _save(
        provider, model, api_key, base_url=base_url, reviewer=reviewer,
        reasoning_effort=reasoning_effort, connections=connections,
        connection_roles=connection_roles, connection_models=connection_models,
        connection_levels=connection_levels, may_forward=may_forward)


def load_provider_config():
    """读取已保存的 AI 引擎配置；文件缺失或损坏时返回 None。"""
    try:
        path = provider_config_path()
        if not path.exists():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not (data.get("provider") or data.get("connections")):
            return None
        result = {
            "provider": str(data.get("provider", "")),
            "model": str(data.get("model", "") or ""),
            "api_key": str(data.get("api_key", "") or ""),
            "base_url": normalize_openai_base_url(data.get("base_url"))
            if data.get("base_url") else "",
            "reasoning_effort": str(data.get("reasoning_effort", "") or "")
            .strip().lower(),
        }
        if data.get("may_forward"):
            result["may_forward"] = True
        if result["reasoning_effort"] not in _REASONING_EFFORT_VALUES:
            result["reasoning_effort"] = ""
        reviewer = data.get("reviewer")
        if isinstance(reviewer, dict) and reviewer.get("provider"):
            result["reviewer"] = {
                "provider": str(reviewer.get("provider", "")),
                "model": str(reviewer.get("model", "") or ""),
                "api_key": str(reviewer.get("api_key", "") or ""),
                "base_url": normalize_openai_base_url(reviewer.get("base_url"))
                if reviewer.get("base_url") else "",
            }
            if reviewer.get("may_forward"):
                result["reviewer"]["may_forward"] = True
        result["connections"] = data.get("connections", [])
        result["connection_roles"] = data.get("connection_roles", {})
        result["connection_models"] = data.get("connection_models", {})
        result["connection_levels"] = data.get("connection_levels", {})
        return result
    except Exception:  # noqa: BLE001 - 配置文件损坏时按未保存处理
        return None


def job_dir(job_id):
    return _job_repo.job_dir(OUTPUT_DIR, job_id)


def job_state_path(job_id):
    return job_dir(job_id) / "state.json"


RUNTIME_SCHEMA_VERSION = "2"
RUNTIME_STATE_FILE = "runtime_state.json"
RUNTIME_EVENTS_FILE = "runtime_events.jsonl"
RUNTIME_TECHNICAL_LOG = "runtime_technical.log"
RUNTIME_HEARTBEAT_SECONDS = 5
RUNTIME_LEASE_SECONDS = 60
RUNTIME_STALL_SECONDS = 45
RUNTIME_ACTIVE_STATUSES = {
    "resume_requested", "queued", "starting", "running",
    "waiting_external", "cancelling", "pausing", "paused",
}

#: Active statuses that record a user's *request for a run*, not the existence
#: of one (E-6a).  ``request_job_pause`` / ``request_job_cancel`` /
#: ``request_job_exit`` write them from the GUI process while an engine child
#: is still in its cold start: from the GUI's side the task is owned by the
#: engine-owner token (E-3), so the request is legitimate, while
#: ``runtime_state`` still holds the *previous* run's terminal status and no
#: ``worker_id``.  A run that starts inside that window must not read the label
#: as "another run owns this task and the request is stale": with
#: ``.worker.lock`` just acquired nothing else is executing, and the request is
#: addressed to the run being created.  It must honour the request instead.
REQUEST_ONLY_STATUSES = frozenset({"pausing", "cancelling"})

_RUNTIME_EVENT_META = {
    "resume_requested": ("user", "lifecycle"),
    "pipeline_resumed": ("user", "progress"),
    "llm_request_started": ("user", "external_wait"),
    "llm_response_received": ("user", "progress"),
    "job_completed": ("user", "lifecycle"),
    "job_failed": ("user", "error"),
    "job_cancelled": ("user", "lifecycle"),
    "cancel_requested": ("user", "lifecycle"),
    "interrupted": ("user", "error"),
    "stalled": ("user", "error"),
    "retry_requested": ("user", "lifecycle"),
    "job_queued": ("technical", "orchestration"),
    "worker_started": ("technical", "orchestration"),
    "worker_released": ("technical", "orchestration"),
    "job_checkpointed": ("technical", "checkpoint"),
    "checkpoint_saved": ("technical", "checkpoint"),
    "state_flushed": ("technical", "checkpoint"),
    "lease_acquired": ("technical", "orchestration"),
    "lease_renewed": ("technical", "orchestration"),
    "evidence": ("user", "progress"),
    "literature_evidence": ("user", "progress"),
    "research_model": ("user", "progress"),
    "literature_claims": ("user", "progress"),
    "argument_plan": ("user", "progress"),
    "selected_cases": ("user", "progress"),
    "outline": ("user", "progress"),
    "sections": ("user", "progress"),
    "validation": ("user", "progress"),
    "review": ("user", "progress"),
    "quality_repair": ("user", "progress"),
    "academic_quality": ("user", "progress"),
}


# --- runtime state read/write: implementation moved to folith/engine (#356) ---
# Pure move: core re-exports the names so call sites and tests are unchanged.
from folith.engine.runtime_state import (  # noqa: E402 - late by design
    runtime_state_path as runtime_state_path,
    runtime_events_path as runtime_events_path,
    runtime_technical_log_path as runtime_technical_log_path,
    _runtime_defaults as _runtime_defaults,
    load_runtime_state as load_runtime_state,
    _runtime_event_code as _runtime_event_code,
    _runtime_event_meta as _runtime_event_meta,
    _append_runtime_event as _append_runtime_event,
    _runtime_event_lines_reverse as _runtime_event_lines_reverse,
    read_runtime_events as read_runtime_events,
    _runtime_status_writer as _runtime_status_writer,
    flush_runtime_status as flush_runtime_status,
    # 0.8.5 state machine (B1): shared names + receipt type + skeleton.  No
    # production caller switches to ``apply_runtime_transition`` until B2.
    STATE_ACTIVE as STATE_ACTIVE,
    STATE_REQUEST_ONLY as STATE_REQUEST_ONLY,
    STATE_TERMINAL as STATE_TERMINAL,
    STATE_IDLE as STATE_IDLE,
    TransitionResult as TransitionResult,
    TRANSITIONS as TRANSITIONS,
    QUEUEABLE_FROM as QUEUEABLE_FROM,
    OWNER_ALIVE as OWNER_ALIVE,
    OWNER_RELEASED as OWNER_RELEASED,
    OWNER_UNKNOWN as OWNER_UNKNOWN,
    apply_runtime_transition as apply_runtime_transition,
    reset_runtime_status as reset_runtime_status,
    runtime_status_stats as runtime_status_stats,
    _submit_runtime_status as _submit_runtime_status,
    _runtime_telemetry_request_started as _runtime_telemetry_request_started,
    _runtime_telemetry_request_finished as _runtime_telemetry_request_finished,
)






def _utc_now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
















# ================= 运行时遥测合并（高并发下的写放大治理）=================
# 背景：`call_llm` 过去对**每个请求**做两次 `update_runtime_state`，每次都是
# 「读全量 runtime_state.json → 合并 → 整文件重写」，并在 append runtime event
# 时 flush + fsync。并发 4 时，一次批次循环就能产生几十次全量重写和 fsync，
# 而这些写入里没有一个是业务真值。
#
# 现在把「在途请求状态」这类高频、非真值遥测改为**前缘立即 + 尾缘合并**：
#   * 前缘：窗口内第一次更新立即落盘（UI 马上能看到"等待模型响应"）；
#   * 尾缘：窗口内后续更新合并成一次写入（默认 350 ms，落在 250–500 ms 区间）；
#   * 在途请求数归零时立即落盘（UI 立刻回到"处理中/完成"）；
#   * 失败立即落盘（不能把失败藏在一个还没到期的窗口里）。
#
# 业务真值不受影响：取消、失败、worker lease、阶段边界和业务 checkpoint 仍然
# 直接调用 `update_runtime_state`，走原有同步持久化路径。
RUNTIME_TELEMETRY_FLUSH_SECONDS = 0.35

_RUNTIME_PERSIST_LOCK = threading.RLock()
_RUNTIME_PERSIST_STATS = {
    "state_writes": 0,
    "event_appends": 0,
    "fsyncs": 0,
    "state_write_seconds": 0.0,
    "event_append_seconds": 0.0,
}



_TELEMETRY_LOCK = threading.RLock()
_TELEMETRY_COALESCERS = {}
_TELEMETRY_COALESCER_STATS = {"created": 0}



# ================= 运行时状态合并（批次进度的写放大治理）=================
# 背景：批次进度（"正在翻译第 40–52 段"、"正在保存第 7 批译文"）是**展示状态**，
# 不是业务真值——译文在 ``state.json`` 和 journal 里。但它过去走的是与业务真值
# 相同的持久化路径：每一次都「读全量 runtime_state.json → 合并 → 整文件原子
# 替换」，并且每次都追加一条 fsync 过的事件记录。
#
# 实测（400 段文档、40 秒运行）：批次阶段一共触发 2276 次全量重写、2267 次
# fsync，累计 29.3 秒 CPU——是同一段时间里真正翻译工作量的数倍。这些写入持有
# GIL（json.dumps 是 C 扩展，全程不释放），桌面端感受到的"后台任务把整个应用
# 拖慢"主要就是它们。
#
# 这里把**批次进度**改成合并写：窗口内的多次状态更新合并成一次落盘。取消、
# 暂停、worker 租约、阶段边界和终态仍然走原来的同步路径——它们的正确性不能
# 依赖一个还没到期的窗口。
RUNTIME_STATUS_FLUSH_SECONDS = 0.4

#: States a task cannot come back from.  A status update that arrives after
#: one of them must not revive the task.
_RUNTIME_TERMINAL_STATUSES = frozenset({"completed", "failed", "cancelled"})

#: Status phases that are published to disk immediately: they announce that a
#: translation batch was written (or is being written).  The progress counter
#: and the run log both show them, and the counter must advance one batch at
#: a time and only after the corresponding batch was saved.  The other phases
#: ("building the context", "translating", "checking") are transient chatter
#: and are merged inside the window.
_RUNTIME_DURABLE_PHASES = frozenset({"state_commit", "state_commit_done"})

_RUNTIME_STATUS_LOCK = threading.RLock()
_RUNTIME_STATUS_WRITERS = {}
_RUNTIME_STATUS_STATS = {"submits": 0, "flushes": 0, "coalesced": 0,
                          "dropped_terminal": 0}


class _RuntimeStatusWriter:
    """Merge high-frequency runtime *status* updates into one durable write.

    The status channel answers "what is the task doing right now".  It is not
    business truth: the translated pairs live in ``state.json`` and the
    journal, and everything a crash recovery or a cancellation decision
    depends on is written synchronously by its own caller.

    What this writer guarantees:

    * the merged state on disk is never older than ``flush_interval``;
    * every queued event still reaches ``runtime_events.jsonl`` (the activity
      log keeps its history -- only the *state file* is coalesced);
    * :meth:`flush` is synchronous, so a terminal state is never left behind a
      pending window.
    """

    def __init__(self, job_id, *, flush_interval=None):
        self.job_id = job_id
        self.flush_interval = max(
            0.0, float(flush_interval if flush_interval is not None
                       else RUNTIME_STATUS_FLUSH_SECONDS))
        self._lock = threading.RLock()
        self._pending = {}
        self._pending_events = []
        self._last_flush = 0.0
        self._timer = None
        self._closed = False

    # -- public API -------------------------------------------------------
    def submit(self, *, event=None, event_name=None, event_metadata=None,
               event_visibility=None, event_category=None, progress=False,
               **changes):
        """Merge one status update; write it out at most once per window.

        Two kinds of update are published immediately, because the user reads
        them and they must not be skipped:

        * a **durable phase** -- "writing batch N" / "batch N saved".  The
          progress counter advances one batch at a time and only after the
          corresponding batch was written;
        * a **stage progress counter that moved** -- the number of finished
          units is the progress bar.

        Everything else ("building the context", "translating", "checking",
        the in-flight caption) is merged inside the window.
        """
        with self._lock:
            if self._closed:
                return {}
            _RUNTIME_STATUS_STATS["submits"] += 1
            now = time.monotonic()
            counter = _stage_progress_counter(changes.get("stage_progress"))
            pending_counter = _stage_progress_counter(
                self._pending.get("stage_progress"))
            durable = str(changes.get("operation_id") or "") in _RUNTIME_DURABLE_PHASES
            if durable or (counter is not None and pending_counter is not None
                           and counter != pending_counter):
                for key, value in changes.items():
                    if value is not None:
                        self._pending[key] = value
                if progress:
                    self._pending["_progress"] = True
                if event:
                    message = str(event).strip()
                    if message:
                        self._pending_events.append({
                            "message": message,
                            "event_name": event_name,
                            "event_metadata": event_metadata,
                            "event_visibility": event_visibility,
                            "event_category": event_category,
                        })
                self._flush_locked(now)
                return self._pending
            for key, value in changes.items():
                if value is not None:
                    self._pending[key] = value
            if progress:
                self._pending["_progress"] = True
            if event:
                message = str(event).strip()
                if message:
                    self._pending_events.append({
                        "message": message,
                        "event_name": event_name,
                        "event_metadata": event_metadata,
                        "event_visibility": event_visibility,
                        "event_category": event_category,
                    })
            if self._last_flush <= 0.0 or (now - self._last_flush) >= self.flush_interval:
                # The very first update of a task is published at once (the
                # user must see that something started); later updates wait
                # for the trailing edge of the window.
                self._flush_locked(now)
                return self._pending
            _RUNTIME_STATUS_STATS["coalesced"] += 1
            self._schedule_locked(now)
            return self._pending

    def flush(self):
        with self._lock:
            self._flush_locked(time.monotonic())

    def close(self):
        with self._lock:
            self._closed = True
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            self._flush_locked(time.monotonic())

    def pending(self) -> bool:
        with self._lock:
            return bool(self._pending or self._pending_events)

    def _terminal_state_reached(self) -> bool:
        """Has this task already reached a state it cannot come back from?"""
        try:
            current = load_runtime_state(self.job_id) or {}
        except Exception:  # noqa: BLE001 - an unreadable state is not terminal
            return False
        return str(current.get("status") or "") in _RUNTIME_TERMINAL_STATUSES

    # -- internals --------------------------------------------------------
    def _schedule_locked(self, now):
        if self._timer is not None:
            return
        delay = max(0.01, self.flush_interval - (now - self._last_flush))
        timer = threading.Timer(delay, self._flush_from_timer)
        timer.daemon = True
        self._timer = timer
        timer.start()

    def _flush_from_timer(self):
        with self._lock:
            self._timer = None
            if self._closed:
                return
            self._flush_locked(time.monotonic())

    def _flush_locked(self, now):
        if not self._pending and not self._pending_events:
            self._last_flush = now
            return
        changes = dict(self._pending)
        self._pending.clear()
        progress = bool(changes.pop("_progress", False))
        events = list(self._pending_events)
        self._pending_events.clear()
        self._last_flush = now
        if self._terminal_state_reached():
            # A terminal state is authoritative.  A status that arrives after it
            # (a straggler from a batch that was still in flight) must not
            # revive the task as "running".
            _RUNTIME_STATUS_STATS["dropped_terminal"] += 1
            return
        _RUNTIME_STATUS_STATS["flushes"] += 1
        # The activity log keeps every event; only the state file is merged.
        for item in events:
            _append_runtime_event(
                self.job_id,
                {"event": item.get("event_name"), "message": item.get("message")},
                stage=changes.get("stage_id") or changes.get("stage"),
                operation=changes.get("operation_id") or changes.get("operation"),
                metadata=item.get("event_metadata"),
                visibility=item.get("event_visibility"),
                category=item.get("event_category"),
                sync=False,
                event_name=item.get("event_name"))
        last = events[-1] if events else {}
        # Progress side (E-6u): a contended lock drops this window only — the
        # activity events above were already appended to the jsonl, and the next
        # coalesced window publishes the newest status.  ``on_timeout="skip"``
        # turns the E-6t ``JobLockTimeout`` into that drop, counted and logged,
        # instead of an exception a caller might mistake for a failed batch.
        try:
            update_runtime_state(
                self.job_id, on_timeout="skip",
                event=last.get("message"),
                event_name=last.get("event_name"),
                event_metadata=last.get("event_metadata"),
                event_visibility=last.get("event_visibility"),
                event_category=last.get("event_category"),
                progress=progress,
                event_logged=bool(events),
                **changes)
        except Exception:  # noqa: BLE001 - a status write must never break a batch
            pass










def _stage_progress_counter(stage_progress):
    """The "how many units are done" number of a stage progress payload."""
    if not isinstance(stage_progress, dict):
        return None
    counter = stage_progress.get("completed")
    try:
        return int(counter)
    except (TypeError, ValueError):
        return None








# ---------------------------------------------------------------------------
# E-6u: what a runtime write means when the bounded lock is not available
# ---------------------------------------------------------------------------
#
# E-6t made every ``update_runtime_state`` wait at most two seconds for
# ``.runtime-write.lock`` and then raise :class:`folith.job_lock.JobLockTimeout`
# instead of parking the caller (``flock`` on POSIX, ``msvcrt.locking`` for ten
# whole seconds on Windows).  That closed a real hang, but it also invented one
# failure surface for every caller.  ``update_runtime_state`` has 44 of them and
# they mean very different things:
#
# * a user waiting on a delete/cancel/pause/continue/launch must learn that the
#   write did not land — swallowing it would make the UI lie;
# * a periodic progress/heartbeat tick only has to try again next tick — an
#   antivirus scan holding the lock must never fail the translation;
# * a terminal state (completed / interrupted / failed / cancelled /
#   idle_incomplete) that is dropped leaves the task looking "running" forever,
#   so it gets bounded retries and, if every attempt fails, an explicit record.
#
# The caller therefore *declares* which of the three it is, instead of every one
# of the 44 sites repeating its own try/except.

#: How a runtime write treats ``folith.job_lock.JobLockTimeout``.
#:
#: ``"raise"`` (default) keeps the historical contract: the timeout travels to
#: the caller, which is how a GUI action reports "please retry later".
#: ``"skip"`` drops only this tick and returns :data:`RUNTIME_WRITE_SKIPPED`;
#: ``"retry"`` keeps trying for a bounded number of attempts and then raises.
RUNTIME_WRITE_TIMEOUT_POLICIES = ("raise", "skip", "retry")

#: Total attempts of a ``"retry"`` write (the first one included).  Every
#: attempt already waits up to two seconds for the lock, so the worst case is
#: ``4 x 2 s + 3 x 0.5 s`` (~9.5 s) for a terminal state — long enough to
#: outlive a short scan, still bounded instead of an unbounded park.
RUNTIME_WRITE_RETRY_ATTEMPTS = 4

#: Backoff between two ``"retry"`` attempts.  Small on purpose: the contention
#: is another process's millisecond-scale read/merge/replace, and a long sleep
#: would make a stuck lock feel like a hang again.
RUNTIME_WRITE_RETRY_PAUSE_SECONDS = 0.5

#: Returned by an ``on_timeout="skip"`` write instead of the merged state.  A
#: caller that must retry the *content* on the next tick (not just the next
#: periodic tick) can compare identity against it.
RUNTIME_WRITE_SKIPPED = object()

#: How many times each policy path was taken; exposed for diagnostics/tests.
_RUNTIME_WRITE_STATS = {"skipped": 0, "retried": 0, "lost": 0}
_RUNTIME_WRITE_STATS_LOCK = threading.Lock()

#: De-bounce for the "progress tick skipped" technical-log line: a scan can hold
#: the lock for minutes, and one line every few seconds would bury the log.
_RUNTIME_WRITE_SKIP_LOG_SECONDS = 30.0
_RUNTIME_WRITE_SKIP_LOGGED_AT: Dict[str, float] = {}
_RUNTIME_WRITE_SKIP_LOG_LOCK = threading.Lock()


def runtime_write_timeout_stats():
    """Counter snapshot of what happened when the bounded write lock timed out."""
    with _RUNTIME_WRITE_STATS_LOCK:
        return dict(_RUNTIME_WRITE_STATS)


def _count_runtime_write_outcome(counter):
    with _RUNTIME_WRITE_STATS_LOCK:
        _RUNTIME_WRITE_STATS[counter] += 1


def _log_runtime_write_skip(job_id, error):
    """Log a dropped progress tick once per ``RUNTIME_WRITE_SKIP_LOG_SECONDS``."""
    # Keyed by the task *directory* as well as the id: a test (or a second
    # output root) reusing a job id must not inherit another log's de-bounce.
    key = f"{job_dir(job_id)}|{job_id}" if job_id else ""
    now = time.monotonic()
    with _RUNTIME_WRITE_SKIP_LOG_LOCK:
        last = _RUNTIME_WRITE_SKIP_LOGGED_AT.get(key)
        if last is not None and now - last < _RUNTIME_WRITE_SKIP_LOG_SECONDS:
            return
        _RUNTIME_WRITE_SKIP_LOGGED_AT[key] = now
    _append_runtime_technical_log(
        job_id,
        f"runtime state write skipped on this tick: JobLockTimeout ({error}); "
        "the next progress/heartbeat tick writes the newest values")


def _skip_runtime_write(job_id, error):
    """The ``on_timeout="skip"`` outcome: count it, leave a trace, keep going."""
    _count_runtime_write_outcome("skipped")
    _log_runtime_write_skip(job_id, error)
    return RUNTIME_WRITE_SKIPPED


def _record_runtime_write_retry(job_id, attempt):
    """A terminal write that needed more than one attempt (rare, worth a trace)."""
    _count_runtime_write_outcome("retried")
    _append_runtime_technical_log(
        job_id,
        f"runtime state write needed {attempt} bounded attempts: "
        "JobLockTimeout was retried instead of dropping the update")


def _record_runtime_write_loss(job_id, error):
    """A terminal write that timed out on every bounded attempt.  Never silent."""
    _count_runtime_write_outcome("lost")
    _append_runtime_technical_log(
        job_id,
        f"runtime state write lost after {RUNTIME_WRITE_RETRY_ATTEMPTS} bounded "
        f"attempts: JobLockTimeout ({error}); the task keeps its last published "
        "state until an observer or the next run reports it")


def _runtime_write_timeout_policy(writer):
    """Apply the caller-declared ``on_timeout`` policy around one runtime write.

    ``update_runtime_state`` is wrapped instead of every call site: the merge
    body stays in one place, the default behaviour is unchanged, and a caller
    states its intent with one keyword.  ``on_timeout`` is consumed here, so the
    wrapped function still receives only its own parameters.
    """
    @wraps(writer)
    def write_with_policy(*args, **kwargs):
        policy = kwargs.pop("on_timeout", "raise")
        if policy not in RUNTIME_WRITE_TIMEOUT_POLICIES:
            raise ValueError(
                f"unknown on_timeout policy {policy!r}; "
                f"expected one of {RUNTIME_WRITE_TIMEOUT_POLICIES}")
        job_id = args[0] if args else kwargs.get("job_id")
        if policy == "raise":
            try:
                return writer(*args, **kwargs)
            except FileNotFoundError:
                return _runtime_defaults()
        if policy == "skip":
            try:
                return writer(*args, **kwargs)
            except FileNotFoundError:
                return _runtime_defaults()
            except _job_lock.JobLockTimeout as error:
                return _skip_runtime_write(job_id, error)
        last_error = None
        for attempt in range(1, RUNTIME_WRITE_RETRY_ATTEMPTS + 1):
            try:
                state = writer(*args, **kwargs)
            except FileNotFoundError:
                return _runtime_defaults()
            except _job_lock.JobLockTimeout as error:
                last_error = error
                if attempt < RUNTIME_WRITE_RETRY_ATTEMPTS:
                    time.sleep(RUNTIME_WRITE_RETRY_PAUSE_SECONDS)
                continue
            if attempt > 1:
                _record_runtime_write_retry(job_id, attempt)
            return state
        _record_runtime_write_loss(job_id, last_error)
        raise last_error

    return write_with_policy


def _write_terminal_runtime_state(job_id, *, what, **changes):
    """Publish a terminal state with bounded retries; report the loss if it fails.

    This is for the two places that cannot let a ``JobLockTimeout`` travel:
    the worker thread (where the outer ``BaseException`` handler would rebrand a
    finished job as ``failed``) and the engine supervisor's monitor thread
    (which must never die noisily).  A terminal state is still never dropped
    silently: a final failure is counted in ``runtime_write_timeout_stats()``
    and written to the durable ``runtime_technical.log``, and the caller gets
    ``None`` so it can re-raise its own exception instead of masking it.
    """
    try:
        return update_runtime_state(job_id, on_timeout="retry", **changes)
    except _job_lock.JobLockTimeout:
        _append_runtime_technical_log(
            job_id,
            f"terminal runtime state ({what}) could not be published; the task "
            "keeps its last published state and will be reported as interrupted "
            "by the next launch/observer")
        return None


#: Returned by an ``update_runtime_state(decide=...)`` callback to write nothing.
_RUNTIME_SKIP = object()


def _runtime_replace_sharing_violation(exc, *, platform_name=None) -> bool:
    """True when a Windows replace failed for a reason that a retry can clear.

    ``winerror`` 5 (access denied), 32 (in use by another process) and 33 (lock
    violation) are the transient sharing conflicts ``atomic_file.replace_file``
    already retried internally; anything else — and every non-Windows platform —
    must raise so the caller never mistakes a lost write for a published one.

    This is the single source of the classification: 0.8.4 inlined the same
    condition in ``update_runtime_state``, and the state-machine work needs it
    in more places than one.
    """
    return ((platform_name or os.name) == "nt"
            and getattr(exc, "winerror", None) in {5, 32, 33})


@_runtime_write_timeout_policy
def update_runtime_state(job_id, *, event=None, progress=False, heartbeat=False,
                         event_name=None, event_metadata=None,
                         event_visibility=None, event_category=None,
                         event_logged=False, require_replace=False,
                         expect_launch_token=None, decide=None, **changes):
    """Atomically merge a worker status update into runtime_state.json.

    ``event_logged=True`` says the event has already been appended to
    ``runtime_events.jsonl`` by the caller (the merged status writer does
    that, so the activity log keeps every event while the state file is
    written once per window).

    ``on_timeout`` (E-6u) declares how a ``JobLockTimeout`` from the bounded
    ``.runtime-write.lock`` acquire is treated: ``"raise"`` (default) lets it
    travel to the caller — the GUI paths that a user is waiting on; ``"skip"``
    drops this tick, returns :data:`RUNTIME_WRITE_SKIPPED` and keeps the task
    alive — the periodic progress/heartbeat paths; ``"retry"`` makes a bounded
    number of attempts and then raises, recording the loss first — the terminal
    states.  Every call site states its intent explicitly; see
    ``RUNTIME_WRITE_TIMEOUT_POLICIES``.

    ``expect_launch_token`` (0.8.5 state machine, B2) is a cross-launch guard:
    after the in-lock read, if the state records a *different* non-empty launch
    token, this write is superseded and returns ``None`` without touching a
    byte.  A record with no token (an older file) is allowed through **once** —
    the caller that consumes it is the one holding the execution lock; the
    record then carries the new token.

    ``decide`` (0.8.5 state machine, B2) is an optional callable invoked **inside
    the write lock** with the freshly read state.  It returns a dict of extra
    changes, or :data:`_RUNTIME_SKIP` to write nothing (the caller then gets
    ``None``).  It exists so one entry point can make the whole decision — token
    guard, owner evidence, terminal kind — from a single read; callers must not
    read the state themselves and pass the answer in.
    """
    if not job_id:
        return _runtime_defaults()
    target_dir = job_dir(job_id)
    if not target_dir.is_dir():
        # Deleted task: reject/no-op without creating the job folder or lock.
        return _runtime_defaults()
    now = _utc_now_iso()
    # Bounded acquire (E-6t). On Windows the blocking primitive is
    # ``msvcrt.locking(LK_LOCK)``: it retries in whole seconds and gives up only
    # after ten, so one slow foreign writer used to park this caller for
    # 4-10 s (M-1: 4.063 s = 4 s + 63 ms inside the delete path). The wait is
    # now an explicit deadline; the lock, the merge and the atomic replace are
    # unchanged, and a timed-out update writes nothing instead of half-writing.
    # The ``on_timeout`` wrapper above decides whether that timeout raises
    # (GUI action), is retried (terminal state) or is skipped (progress tick).
    with _RUNTIME_LOCK, _job_lock.exclusive(
            target_dir / ".runtime-write.lock",
            timeout=_job_lock.DEFAULT_TIMEOUT_SECONDS):
        if not target_dir.is_dir():
            return _runtime_defaults()
        current = load_runtime_state(job_id)
        if expect_launch_token is not None:
            recorded = ((current.get("launch") or {}).get("token") or "")
            if recorded and str(recorded) != str(expect_launch_token):
                # A newer launch owns this run: write nothing, not even the
                # worker block (CX-26).
                return None
        if decide is not None:
            verdict = decide(current)
            if verdict is _RUNTIME_SKIP:
                return None
            if verdict:
                changes = {**changes, **verdict}
        # ``None`` is normally omitted so optional status fields do not erase
        # an existing value accidentally.  ``error`` is different: callers
        # pass ``error=None`` when a retry or a successful checkpoint clears a
        # stale failure from an earlier attempt.  Keep that explicit clear
        # while retaining the omission behavior for other optional fields.
        cancel_active = current.get("cancel_requested") and changes.get("cancel_requested") is not False
        if cancel_active and changes.get("status") in {"running", "waiting_external"}:
            changes = {**changes, "status": "cancelling", "phase": "cancelling",
                       "phase_label": "正在取消"}
        if current.get("pause_requested") and changes.get("pause_requested") is not False and changes.get("status") in {"running", "waiting_external"}:
            changes = {**changes, "status": current.get("status") if current.get("status") == "paused" else "pausing"}
        if changes.get("operation_label") and changes["operation_label"] != current.get("operation_label"):
            changes["operation_started_at"] = now
        if changes.get("phase") and changes["phase"] != current.get("phase"):
            changes["phase_started_at"] = now
        if changes.get("status") in {"completed", "cancelled", "failed"}:
            changes["finished_at"] = now
        current.update({key: value for key, value in changes.items()
                        if value is not None or key == "error"})
        if heartbeat:
            current["last_heartbeat_at"] = now
            worker = dict(current.get("worker") or {})
            if worker.get("worker_id"):
                worker["lease_expires_at"] = (
                    datetime.now(timezone.utc) + timedelta(seconds=RUNTIME_LEASE_SECONDS)
                ).isoformat(timespec="seconds")
                current["worker"] = worker
        if progress:
            current["last_progress_at"] = now
        if event:
            message = str(event).strip()
            if message:
                event_name = event_name or _runtime_event_code(message)
                visibility, category = _runtime_event_meta(
                    event_name, event_visibility, event_category)
                current["last_activity_at"] = now
                inline = {
                    "stage": current.get("stage_id") or current.get("stage"),
                    "operation": current.get("operation_id") or current.get("operation"),
                    "at": now, "timestamp": now, "event": event_name,
                    "message": message, "visibility": visibility,
                    "category": category,
                }
                if event_metadata:
                    inline["metadata"] = event_metadata
                duplicate = visibility == "user" and bool(current.get("events")) \
                    and current["events"][-1].get("event") == event_name \
                    and current["events"][-1].get("message") == message \
                    and current["events"][-1].get("metadata") == event_metadata
                if visibility == "user":
                    current["last_event"] = message
                    if not duplicate:
                        current["events"] = (current.get("events") or []) + [inline]
                        current["events"] = current["events"][-24:]
                else:
                    current["last_technical_event"] = message
                directory = job_dir(job_id)
                if not directory.is_dir():
                    return _runtime_defaults()
                if not duplicate and not event_logged:
                    _append_runtime_event(
                        job_id,
                        {"event": event_name, "message": message,
                         "pipeline": current.get("pipeline")},
                        stage=current.get("stage_id") or current.get("stage"),
                        operation=current.get("operation_id") or current.get("operation"),
                        metadata=event_metadata, visibility=visibility, category=category)
        directory = job_dir(job_id)
        if not directory.is_dir():
            return _runtime_defaults()
        tmp = directory / f"{RUNTIME_STATE_FILE}.{uuid.uuid4().hex}.tmp"
        started = time.perf_counter()
        try:
            tmp.write_text(json.dumps(current, ensure_ascii=False, indent=2),
                           encoding="utf-8")
            _atomic_file.replace_file(tmp, runtime_state_path(job_id))
        except OSError as exc:
            _workflow_errors.raise_if_fatal(exc, job_id)
            if require_replace or not _runtime_replace_sharing_violation(exc):
                raise
            # A status checkpoint must not abort an already-paid translation.
            # The event stream is appended separately, and the next heartbeat
            # or progress update rewrites the full state.
            try:
                _append_runtime_technical_log(
                    job_id,
                    f"runtime_state write skipped after retries: "
                    f"{type(exc).__name__} winerror={getattr(exc, 'winerror', None)}; "
                    f"will retry on the next update")
            except OSError:
                pass
            return current
        finally:
            tmp.unlink(missing_ok=True)
        with _RUNTIME_PERSIST_LOCK:
            _RUNTIME_PERSIST_STATS["state_writes"] += 1
            _RUNTIME_PERSIST_STATS["state_write_seconds"] += (
                time.perf_counter() - started)
        return current


def _runtime_pid_alive(pid):
    if not isinstance(pid, int) or pid <= 0:
        return False
    if os.name == "nt":
        from folith.desktop.process import pid_alive
        return pid_alive(pid)
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _runtime_parse_time(value):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def _runtime_worker_registered(job_id, worker_id=None):
    with _RUNTIME_WORKERS_LOCK:
        worker = _RUNTIME_WORKERS.get(job_id)
        return bool(worker and worker.is_alive() and (
            worker_id is None or getattr(worker, "worker_id", None) == worker_id))


def _annotation_blocks_completion(state):
    """标注是否仍然阻止"业务完成"。

    只有**显式要求**标注（`enable_annotate is True`）且尚未完成时才阻止。
    缺失该字段不能当作"要求标注"：产品自身的默认是关闭
    （`DELIVERY_CONFIG_DEFAULTS["enable_annotate"] = False`），而旧任务里往往
    根本没有这个键。把它当作 True 会让一个已经完成的任务被报成
    `idle_incomplete`，于是概览一边说"可以准备交付"、一边渲染出「继续处理」。
    """
    if not isinstance(state, dict):
        return False
    return state.get("enable_annotate") is True and (
        not state.get("annotations_done") or workflow_outcomes(state)["annotation"]["status"] == "partial")


def _runtime_business_complete(state):
    return bool(state and state.get("p1_done") and state.get("p2_done") and (
        state.get("p3_done") or not state.get("report_enabled", True)) and not
        _annotation_blocks_completion(state))


def _lost_worker_message(runtime, state, *, stalled=False):
    """中断/停滞时给用户一个有信息量的原因。

    以前这里只有一句笼统的"上次运行已中断"，用户无法判断是模型卡住了、还是应用
    被关掉了。现在带上：中断时正在做什么、已经提交了多少段、能否从断点继续。
    """
    label = str(runtime.get("phase_label") or runtime.get("operation_label")
                or runtime.get("phase") or "").strip()
    pairs = len((state or {}).get("pairs") or [])
    paras = len((state or {}).get("paras") or [])
    if stalled:
        parts = ["超过预期时间没有收到运行信号"]
    else:
        parts = ["上次运行的进程已退出（应用被关闭或中断），翻译线程随之终止"]
    if label:
        parts.append(f"中断时正在：{label}")
    if paras:
        parts.append(f"已完成 {pairs}/{paras} 段，可从断点继续")
    return "；".join(parts)


def _runtime_mark_lost(job_id, status, message):
    """Publish a lost/stalled status. **Writes** — never call it from a read.

    Only write paths call this: :func:`publish_lost_runtime_state` (the
    launcher that holds ``.worker.lock``) and the supervisor's terminal
    boundary.  :func:`get_job_runtime_status` returns
    :func:`_runtime_stopped_view` instead (E-4e).
    """
    worker = load_runtime_state(job_id).get("worker") or {}
    # GUI/action side (E-6u): the only caller today is ``start_job_worker`` (the
    # user is waiting on "Start") plus the delete/launch observers.  A verdict
    # that cannot be written must fail that action with a retriable message, not
    # park it for the terminal retry budget; nothing is written on failure.
    return update_runtime_state(
        job_id, on_timeout="raise", status=status, phase=status, phase_label=message,
        worker=worker if _job_execution_alive(job_id) else {
            "owner_pid": None, "worker_id": None, "lease_expires_at": None},
        event=message, event_name=status)


# --- engine-owner registry: implementation moved to folith/engine (#356) ---
# Pure move: core re-exports the names so call sites and tests are unchanged.
from folith.engine.owners import (  # noqa: E402 - late by design
    register_engine_owner as register_engine_owner,
    release_engine_owner as release_engine_owner,
    engine_owner as engine_owner,
    _engine_owner_alive as _engine_owner_alive,
    _job_execution_alive as _job_execution_alive,
)


def _worker_lock_held(job_id):
    """True while *something* holds ``.worker.lock`` (read-only probe, E-4e).

    The OS lock is the ownership evidence a pid cannot give: a pipeline worker,
    an engine child, an external save and a direct segment operation all take
    ``.worker.lock`` before touching the task, and the OS releases it when that
    owner dies — including the cold-start window in which the child has not
    written ``worker.owner_pid`` yet.  Absence of a pid is therefore not
    absence of an owner.

    The probe leaves no trace on disk: the file is only opened when it already
    exists, and an acquirable (i.e. unheld) lock is closed immediately.
    """
    if not job_id:
        return False
    path = job_dir(job_id) / ".worker.lock"
    try:
        if not path.is_file():
            return False
        lock = _job_lock.acquire(path, blocking=False)
    except OSError:
        return False
    if lock is None:
        return True
    lock.close()
    return False



def _runtime_live_state(runtime):
    """Recover an old false-stall label without losing cancel/pause intent."""
    if runtime.get("cancel_requested"):
        status, label = "cancelling", "正在取消"
    elif runtime.get("pause_requested"):
        status, label = "pausing", "正在暂停"
    else:
        status, label = "running", runtime.get("operation_label") or "正在处理"
    return {"status": status, "phase": status, "phase_label": label}


def _runtime_stopped_view(runtime, status, message, *, executing=False):
    """Project liveness without writing to disk (E-4e).

    The durable transition belongs to a writer that observed the end: the
    worker's heartbeat, the engine supervisor's ``_publish_terminal_state``, or
    :func:`publish_lost_runtime_state` for a launcher that holds
    ``.worker.lock``.  ``executing`` keeps the recorded owner block for a
    stalled-but-alive run (the pid is still the truthful owner).
    """
    if status == "interrupted" and runtime.get("status") == "paused":
        # The worker ended, but its last checkpoint was explicitly paused.
        status, message = "paused", runtime.get("phase_label")
    worker = runtime.get("worker") or {}
    return {
        **runtime,
        "status": status,
        "phase": status,
        "phase_label": message,
        "worker": dict(worker) if executing else {
            "owner_pid": None, "worker_id": None, "lease_expires_at": None},
        "measured": False,
    }


def get_job_runtime_status(job_id, state=None):
    """Return the runtime status as a view. **A read must never write** (E-4e).

    A dead owner is reported as ``status="interrupted"``/``"stalled"`` with
    ``measured: False`` (:func:`_runtime_stopped_view`) instead of being
    persisted here; publishing is the job of
    :func:`publish_lost_runtime_state` and of the owners themselves.
    """
    state = state if isinstance(state, dict) else _job_repo.load_job_state_view(job_id)
    runtime = load_runtime_state(job_id)
    failure = _workflow_errors.failure(job_id)
    if failure is not None and failure.reason == "disk_full":
        return {**runtime, "status": "failed", "phase": "failed", "phase_label": "磁盘空间不足",
                "error": {"type": "WorkflowStopped", "message": "磁盘空间不足，任务已停止发起新请求；请释放空间后重试。"}}
    status = runtime.get("status") or "idle"
    if status == "completed" and state and _annotation_blocks_completion(state):
        return {**runtime, "status": "idle_incomplete", "phase": "idle_incomplete",
                "phase_label": "正文已完成，标注仍有失败批次"}
    if status == "stalled" and is_job_worker_alive(job_id):
        # Old clients could publish stalled while this very thread kept running.
        # Reconcile the view immediately; its heartbeat repairs durable state.
        return {**runtime, **_runtime_live_state(runtime)}
    if status == "paused" and (runtime.get("error") or {}).get("type") == "PrivacyModeBlockedError":
        return runtime
    if status in RUNTIME_ACTIVE_STATUSES:
        worker = runtime.get("worker") or {}
        pid = worker.get("owner_pid")
        worker_id = worker.get("worker_id")
        lease = _runtime_parse_time(worker.get("lease_expires_at"))
        heartbeat = _runtime_parse_time(runtime.get("last_heartbeat_at"))
        last_progress = _runtime_parse_time(runtime.get("last_progress_at"))
        now = datetime.now(timezone.utc)
        registered = _runtime_worker_registered(job_id, worker_id)
        transition_age = (now - last_progress).total_seconds() if last_progress else None
        if status == "resume_requested" and not pid \
                and transition_age is not None and transition_age <= RUNTIME_STALL_SECONDS:
            return runtime
        # Ownership evidence comes *before* the pid (E-4e).  ``worker.owner_pid``
        # is written only after the engine child has imported ``core``, so a
        # refresh inside that window used to read ``None`` and declare a live
        # run lost.  "No pid yet" is not "no owner": a thread in this process,
        # this process's engine token, and a held ``.worker.lock`` each prove
        # an execution that a pid cannot.
        owned = (registered or is_job_worker_alive(job_id)
                 or _job_execution_alive(job_id))
        pid_alive = _runtime_pid_alive(pid)
        if not owned:
            # Cross-process tier, probed only when nothing cheaper answered:
            # the lock outlives a pid-less cold start and the OS drops it when
            # its owner dies.
            owned = _worker_lock_held(job_id)
        # A live local execution is stronger evidence than a delayed heartbeat.
        # CPU-heavy extraction and temporary file access failures are not proof
        # that a worker stopped. Progress also proves a foreign owner is active.
        if registered or is_job_worker_alive(job_id):
            return runtime
        if not pid_alive:
            if owned:
                # Cold start: the owner exists (token/thread/lock) but has not
                # published its pid yet.  Report the launch/request status.
                return runtime
            return _runtime_stopped_view(
                runtime, "interrupted", _lost_worker_message(runtime, state))
        if last_progress and (now - last_progress).total_seconds() <= RUNTIME_STALL_SECONDS:
            return runtime
        if lease and lease < now or heartbeat and (
                now - heartbeat).total_seconds() > RUNTIME_STALL_SECONDS:
            if owned:
                return _runtime_stopped_view(
                    runtime, "stalled",
                    _lost_worker_message(runtime, state, stalled=True),
                    executing=True)
            return _runtime_stopped_view(
                runtime, "interrupted", _lost_worker_message(runtime, state))
        if not registered and pid == os.getpid():
            # Streamlit can re-execute the app module while a worker thread
            # from the same process is still handling a long model request.
            # A module reload recreates the in-memory registry, but the durable
            # lease and heartbeat still prove that this process owns the run.
            # Do not turn that live request into a false "interrupted" state.
            fresh_heartbeat = heartbeat and (
                now - heartbeat).total_seconds() <= RUNTIME_STALL_SECONDS
            lease_valid = not lease or lease >= now
            if fresh_heartbeat and lease_valid:
                return runtime
            if status in {"queued", "starting"} \
                    and transition_age is not None and transition_age <= RUNTIME_STALL_SECONDS:
                return runtime
            return _runtime_stopped_view(
                runtime, "interrupted", _lost_worker_message(runtime, state))
        return runtime
    if status == "idle":
        inferred = "completed" if _runtime_business_complete(state) else "idle_incomplete"
        if inferred != status:
            # 只影响本次读取的返回值，**不落盘**：读取不应有写副作用。
            # 此前的实现会在这里 update_runtime_state，于是"看一眼任务"就会给
            # 从未运行过的任务写出 runtime_state.json。真实状态由 worker 在任务
            # 运行时写入；这里的推断每次都能重新得出同样结果，不需要持久化。
            return {**runtime, "status": inferred, "phase": inferred,
                    "phase_label": "已完成" if inferred == "completed" else "尚未完成"}
    return runtime


def publish_lost_runtime_state(job_id, state=None, *, owns_execution_lock=False):
    """**Write** the lost-run verdict that :func:`get_job_runtime_status` only reports.

    Reads must not publish (E-4e): a workbench refresh inside the engine
    child's cold-start window used to persist ``interrupted`` from a missing
    ``owner_pid``, turning the user's pause request into "the last run exited".
    The durable transition therefore belongs to a caller that has *evidence*
    the run ended:

    * the engine supervisor's terminal boundary (``_publish_terminal_state``)
      when its child exits;
    * :func:`start_job_worker` — it holds ``.worker.lock`` and passes
      ``owns_execution_lock=True``.  Holding the lock proves no other execution
      exists, so a leftover active status belongs to a dead run, and the task
      can start as a resumable one instead of being refused forever (the old
      launch gate only worked because the read path had healed the file);
    * any other observer that watched the owner stop.

    The evidence is re-checked here, so a stale verdict can never overwrite a
    live run.  Returns ``True`` when a transition was written.
    """
    if not job_id:
        return False
    if _job_execution_alive(job_id):
        return False
    if not owns_execution_lock and _worker_lock_held(job_id):
        return False
    runtime = load_runtime_state(job_id)
    if str(runtime.get("status") or "") not in RUNTIME_ACTIVE_STATUSES:
        return False
    state = state if isinstance(state, dict) else load_job_state(job_id)
    _runtime_mark_lost(job_id, "interrupted", _lost_worker_message(runtime, state))
    return True


#: Canonical runtime-action policy: one status -> the actions a user may take.
#: Every product surface (Qt workbench, Streamlit runtime strip, CLI) renders
#: from this table instead of re-deriving legality from status literals.
#: ``pause``/``continue`` are runtime capabilities (``request_job_pause`` /
#: ``continue_job``), not presentation choices, which is why they live here.
RUNTIME_ACTIONS = {
    "resume_requested": ("details",),
    "queued": ("cancel", "details"),
    "starting": ("cancel", "details"),
    "running": ("pause", "cancel", "details"),
    "waiting_external": ("pause", "cancel", "details"),
    "stalled": ("retry", "cancel", "details"),
    "interrupted": ("resume", "retry", "details"),
    "failed": ("retry", "resume", "details"),
    "pausing": ("cancel", "details"),
    "paused": ("continue", "resume", "cancel", "details"),
    "cancelling": ("details",),
    "cancelled": ("resume", "details"),
    "idle_incomplete": ("resume",),
    "waiting_manual": ("view",),
    "completed": ("view",),
}

#: The single action a surface should emphasise for a status (or ``None``).
PRIMARY_RUNTIME_ACTIONS = {
    "idle_incomplete": "resume", "interrupted": "resume",
    "cancelled": "resume", "failed": "retry", "stalled": "retry",
}


def runtime_actions_for_status(status):
    """Return the canonical user actions for one runtime status.

    Read-only and side-effect free: it is the policy shared by every frontend,
    so it must not depend on the caller or on presentation concerns.
    """
    return list(RUNTIME_ACTIONS.get(str(status or ""), ()))


def primary_runtime_action_for_status(status):
    """Return the emphasised action for a status, or ``None``."""
    return PRIMARY_RUNTIME_ACTIONS.get(str(status or ""))


def runtime_actions_for_job(job_id, status):
    """Apply execution ownership to the status-only action policy."""
    actions = runtime_actions_for_status(status)
    if status == "paused" and not _job_execution_alive(job_id):
        actions.remove("continue")
    elif status != "paused" and {"retry", "resume"}.intersection(actions) \
            and _job_execution_alive(job_id):
        actions = [action for action in actions if action not in {"retry", "resume"}]
    return actions


def _active_connection_view(state):
    """The connection the task is actually running on, for the run header.

    Reads the task's own ``pipeline_config`` (written when the worker started),
    so it shows what the running worker is talking to — not what the settings
    dialog merely has selected now.  Returns ``None`` for a task that never
    started, or whose connection was not recorded.
    """
    state = state if isinstance(state, dict) else {}
    config = state.get("pipeline_config")
    config = config if isinstance(config, dict) else {}
    translator = config.get("translator")
    translator = translator if isinstance(translator, dict) else {}
    reviewer = config.get("reviewer")
    reviewer = reviewer if isinstance(reviewer, dict) else {}
    provider = _conn_text(translator.get("provider") or state.get("provider"))
    model = _conn_text(translator.get("model") or state.get("model"))
    if not (provider or model):
        return None
    label = " · ".join(part for part in (provider, model) if part)
    reviewer_label = ""
    if reviewer.get("provider") and reviewer.get("model"):
        reviewer_label = " · ".join(
            part for part in (_conn_text(reviewer.get("provider")),
                              _conn_text(reviewer.get("model"))) if part)
    roles = ["翻译"]
    if reviewer_label:
        roles.append("审校")
    return {
        "label": label,
        "provider": provider,
        "model": model,
        "reviewer_label": reviewer_label,
        "roles": roles,
        "reasoning_effort": _conn_text(config.get("reasoning_effort")),
    }


def build_job_runtime_view(job_id, state=None):
    """Canonical user-facing runtime view shared by every product surface."""
    state = state if isinstance(state, dict) else _job_repo.load_job_state_view(job_id)
    runtime = get_job_runtime_status(job_id, state)
    status = runtime.get("status") or "idle_incomplete"
    if status == "idle" and not _runtime_business_complete(state):
        status = "idle_incomplete"
    if status == "idle_incomplete" and state and \
            state.get("stage") == "TERMS_PREPARED" and state.get("quality_mode") \
            and state.get("glossary") is not None and not state.get("glossary_frozen") \
            and not state.get("quality_bypass"):
        status = "waiting_manual"
    labels = {
        "resume_requested": "正在恢复任务", "queued": "正在恢复任务",
        "starting": "正在恢复任务", "running": "正在运行",
        "waiting_external": "正在运行",
        "stalled": "暂无运行信号", "interrupted": "上次运行已中断",
        "pausing": "正在暂停", "paused": "已暂停", "failed": "当前步骤失败", "cancelling": "正在取消", "cancelled": "任务已取消",
        "completed": "已完成", "idle_incomplete": "未完成",
        "waiting_manual": "待术语确认", "pending_chief_approval": "待总编审批",
    }
    events = read_runtime_events(job_id, 5, visibility="user") \
        or runtime.get("events") or []
    completed, total = int(runtime.get("completed_units") or 0), \
        int(runtime.get("total_units") or 0)
    academic_present = bool(state and ((state.get("academic_state") or {}).get("artifacts")
                                       or (state.get("academic_state") or {}).get(
                                           "current_stage") not in {None, "", "not_started"}))
    if not runtime.get("segment_operation") and state and state.get("p2_done") and (
            state.get("report_enabled", True) or academic_present):
        completed, total = _academic_runtime_progress(job_id, state)
    if status == "completed" and total:
        completed = total
    progress = (completed, total) if total else None
    operation = runtime.get("operation_label") or ""
    is_report = bool(state and state.get("p2_done") and (
        state.get("report_enabled", True) or academic_present))
    surface_label = "实践报告" if is_report else "任务处理"
    if is_report and (not operation or operation in {"准备工作流", "准备任务", "继续处理"}):
        operation = _academic_resume_context(state, runtime)["operation_label"]
    if status in {"resume_requested", "queued", "starting"}:
        detail = "正在读取最近检查点…"
        if not operation or operation in {"准备工作流", "准备任务"}:
            operation = "正在从最近检查点继续学术写作" if is_report \
                else "正在从最近进度继续处理"
    elif status == "waiting_external":
        detail = "正在等待模型响应"
    elif status == "pausing":
        # 暂停请求的理由（例如"在途请求会先用原连接完成"）比一句"正在暂停"更有用。
        detail = runtime.get("last_event") or "正在暂停"
    elif status == "running":
        detail = runtime.get("phase_label") or "已恢复 · 正在执行"
    elif status == "interrupted":
        detail = "当前进度已安全保存，可以继续处理。"
    elif status == "stalled":
        detail = "暂时没有新的运行信号，可以重试当前步骤。"
    elif status == "idle_incomplete":
        detail = "当前进度已保存，可以继续处理。"
        if state and workflow_outcomes(state)["annotation"]["status"] == "partial":
            detail = "正文已完成；标注部分失败，可在审校工作台补跑。"
    elif status == "failed":
        error = runtime.get("error") or {}
        detail = error.get("message") if isinstance(error, dict) else str(error)
    elif status == "paused" and (runtime.get("error") or {}).get("type") == "PrivacyModeBlockedError":
        detail = runtime["error"].get("message") or runtime.get("phase_label") or ""
    else:
        detail = runtime.get("phase_label") or ""
    actions = runtime_actions_for_job(job_id, status)
    primary_action = primary_runtime_action_for_status(status)
    if primary_action not in actions:
        primary_action = None
    if status == "stalled" and "retry" not in actions:
        detail = "后台任务仍在运行，正在等待新的运行信号；请等待当前步骤结束或取消任务。"
    return {
        "status": status,
        "workflow_outcomes": workflow_outcomes(state or {}),
        "status_label": labels.get(status, status),
        "runtime_status": status,
        "headline_status": labels.get(status, status),
        "badge": status,
        "surface_label": surface_label,
        "headline": operation or surface_label,
        "detail": detail,
        "current_operation": operation,
        "operation_id": runtime.get("operation_id") or runtime.get("operation") or "",
        "progress": progress,
        "progress_completed": completed,
        "progress_total": total,
        "stage_progress": runtime.get("stage_progress") or {},
        "active_connection": _active_connection_view(state),
        "available_actions": actions,
        "primary_action": primary_action,
        "show_no_worker_warning": status in {
            "idle_incomplete", "interrupted", "cancelled"},
        "last_activity": events[-1].get("message") if events else "",
        "last_activity_at": events[-1].get("timestamp") if events else None,
        "user_events": events,
        "events": events,
        "runtime": runtime,
    }


def _append_runtime_technical_log(job_id, text):
    """向技术日志追加一行。

    进程被直接杀掉时不会有机会写任何东西，所以关键节点必须**主动**留痕：
    worker 启动/释放都记一条，这样"有启动、没有释放"本身就说明了中断方式。
    """
    try:
        path = runtime_technical_log_path(job_id)
        if not path.parent.is_dir():
            return
        with path.open("a", encoding="utf-8") as stream:
            stream.write(f"[{_utc_now_iso()}] {text}\n")
            stream.flush()
    except OSError:
        pass  # 日志失败不得影响任务本身


def _write_runtime_technical_log(job_id, exc, known_secrets=()):
    path = runtime_technical_log_path(job_id)
    if not path.parent.is_dir():
        return
    try:
        stream = path.open("a", encoding="utf-8")
    except OSError:
        return
    with stream:
        # CX-06 §3：异常字符串与 traceback 末行都带原始消息（可能含回显的
        # 密钥与本机路径），整段先脱敏；源码位置的相对信息保留给排障。
        # CX-15：调用方手里的短凭据没有 sk- 形状，必须一并传进来。
        stream.write(f"[{_utc_now_iso()}] {type(exc).__name__}: "
                     f"{redact_error_text(str(exc), known_secrets=known_secrets)}\n")
        stream.write(redact_error_text(traceback.format_exc(),
                                        known_secrets=known_secrets))
        stream.write("\n")
        stream.flush()


def _runtime_stage_info(label):
    """Extract the human-facing stage contract from existing status labels."""
    text = str(label or "").strip()

    def nested_progress(value):
        """Parse durable item progress without inventing an ETA."""
        batch_match = re.search(r"批次\s*(\d+)\s*/\s*(\d+)", value)
        page_match = re.search(r"(\d+)\s*/\s*(\d+)\s*页", value)
        sentence_match = re.search(r"(\d+)\s*/\s*(\d+)\s*句", value)
        match = batch_match or page_match or sentence_match
        if not match:
            return {}
        unit = "批次" if batch_match else ("页" if page_match else "句")
        completed, total = int(match.group(1)), int(match.group(2))
        progress = {
            "unit": unit,
            "completed": max(0, completed),
            "total": max(0, total),
            "in_flight": [],
        }
        active_match = re.search(r"处理中\s+((?:#\d+\s*)+)", value)
        if active_match:
            progress["in_flight"] = [
                int(item[1:]) for item in active_match.group(1).split()
                if item.startswith("#") and item[1:].isdigit()
            ]
        return progress

    def operation_without_progress(value):
        operation = re.sub(r"^.*?】\s*", "", value).strip(" .…") or value
        operation = re.sub(
            r"\s*[（(](?=[^）)]*(?:批次|页|句)[^）)]*[）)])[^）)]*[）)]?", "",
            operation,
        )
        # The expression above deliberately handles the normal full-width
        # parenthesis form; keep a small fallback for labels using ASCII
        # parentheses so an individual provider cannot pollute the headline.
        operation = re.sub(r"\s*\([^()]*?(?:批次|页|句)[^()]*\)", "", operation)
        return operation.strip(" .…") or value

    stage_progress = nested_progress(text)
    operation_label = operation_without_progress(text)
    if "扫描 PDF OCR" in text or "OCR" in text and "页" in text:
        return {
            "stage": "document_processing",
            "stage_id": "ocr",
            "operation": "ocr",
            "operation_id": "ocr",
            "operation_label": operation_label,
            "stage_progress": stage_progress,
        }
    if "LLM 原文纠错" in text or "原文纠错与断行" in text:
        return {
            "stage": "document_processing",
            "stage_id": "llm_cleanup",
            "operation": "llm_cleanup",
            "operation_id": "llm_cleanup",
            "operation_label": operation_label,
            "stage_progress": stage_progress,
        }
    if "按句构建" in text or "翻译单元" in text:
        return {
            "stage": "document_processing",
            "stage_id": "segment_build",
            "operation": "segment_build",
            "operation_id": "segment_build",
            "operation_label": operation_label,
            "stage_progress": stage_progress,
        }
    match = re.search(r"学术写作\s+(\d+)\s*/\s*(\d+)", text)
    if match:
        index, total = int(match.group(1)), int(match.group(2))
        section_match = re.search(r"第\s*([\w.-]+)\s*节", text)
        stage_id = "academic_writing"
        for needle, candidate in (
                ("证据库", "evidence"), ("研究问题", "research_model"),
                ("论点", "argument_plan"), ("案例", "selected_cases"),
                ("提纲", "outline"), ("撰写正文", "sections"),
                ("确定性", "validation"), ("审稿", "review"),
                ("修订", "quality_repair"), ("质量", "academic_quality")):
            if needle in text:
                stage_id = candidate
                break
        return {
            "stage": "academic_writing",
            "stage_id": stage_id,
            "stage_index": index,
            "stage_total": total,
            "operation": stage_id,
            "operation_id": "section_rewrite" if section_match else stage_id,
            "operation_label": operation_label,
            "section_id": section_match.group(1) if section_match else None,
            "stage_progress": stage_progress,
        }
    if "文档" in text or "排版" in text:
        stage = "document_processing"
    elif "翻译" in text:
        stage = "translation"
    elif "术语" in text:
        stage = "terminology"
    elif "标注" in text:
        stage = "annotation"
    elif "报告" in text or "学术" in text:
        stage = "academic_writing"
    else:
        stage = "pipeline"
    return {
        "stage": stage,
        "stage_id": stage,
        "operation": stage,
        "operation_id": stage,
        "operation_label": operation_label,
        "stage_progress": stage_progress,
    }


def _runtime_overall_progress(stage_info, state):
    """Return a conservative progress estimate; only completion may be 1.0."""
    if not isinstance(state, dict):
        return 0.0
    if state.get("p1_done") and state.get("p2_done") \
            and (state.get("p3_done") or not state.get("report_enabled", True)) \
            and not _annotation_blocks_completion(state):
        return 1.0
    return None


def _academic_runtime_progress(job_id, state):
    """Count only durable academic artifact checkpoints; no estimated percent."""
    if not isinstance(state, dict):
        return 0, 0
    academic = state.get("academic_state") or {}
    artifacts = academic.get("artifacts") or {}
    names = ("evidence", "research_model", "argument_plan", "selected_cases",
             "outline", "sections", "validation", "review",
             "literature_support_review", "academic_quality", "report")
    completed = sum(1 for name in names if (artifacts.get(name) or {}).get("file"))
    return completed, len(names)


_ACADEMIC_RESUME_META = {
    "evidence": (1, "evidence", "继续构建学术证据"),
    "literature_evidence": (2, "literature_evidence", "继续整理文献证据"),
    "research_model": (3, "research_model", "继续建立研究模型"),
    "literature_claims": (4, "literature_claims", "继续整理文献主张"),
    "argument_plan": (5, "argument_plan", "继续规划论点"),
    "case_analysis": (6, "outline", "继续规划案例分析"),
    "outline": (6, "outline", "继续生成学术提纲"),
    "writing": (7, "sections", "继续撰写报告章节"),
    "validation": (8, "validation", "继续验证报告"),
    "review": (9, "review", "继续执行学术复核"),
    "repair": (10, "quality_repair", "继续修订受影响章节"),
    "academic_quality": (11, "academic_quality", "继续评估学术质量"),
}


def _academic_resume_context(state, runtime=None):
    academic = (state or {}).get("academic_state") or {}
    current_stage = str(academic.get("current_stage") or "")
    index, operation, label = _ACADEMIC_RESUME_META.get(
        current_stage, (1, "academic_writing", "继续学术写作"))
    runtime = runtime or {}
    section_id = runtime.get("section_id")
    if current_stage == "repair" and section_id:
        operation = "section_rewrite"
        label = f"继续重新生成第 {section_id} 节"
    return {
        "pipeline": "academic_writing",
        "stage": "academic_writing",
        "stage_id": operation,
        "stage_index": index,
        "stage_total": 11,
        "operation": operation,
        "operation_id": operation,
        "operation_label": label,
        "stage_progress": {},
        "section_id": section_id or "",
    }


def _runtime_heartbeat_loop(job_id, stop_event, worker_id=None):
    """Renew the worker lease on every tick until the worker's stop event fires.

    Two layers keep this thread from dying silently (E-6u):

    * the per-tick guard logs once per failure episode and keeps going — a
      locked/failed write only costs this tick;
    * the outermost guard wraps the whole loop, so even an exception raised
      outside a tick (from ``stop_event.wait`` or from logging itself) leaves a
      durable technical-log line instead of an unexplained dead heartbeat.

    A ``JobLockTimeout`` never reaches either: the write declares
    ``on_timeout="skip"``, which drops only this tick and lets the next one
    publish the newest heartbeat (the lease is renewed from the same state, so
    a skipped tick cannot extend it either).
    """
    failure_logged = False
    try:
        while not stop_event.wait(RUNTIME_HEARTBEAT_SECONDS):
            try:
                _workflow_errors.check(job_id)
                with _RUNTIME_LOCK:
                    current = load_runtime_state(job_id)
                    owner_id = (current.get("worker") or {}).get("worker_id")
                    if worker_id and owner_id and owner_id != worker_id:
                        return
                    if current.get("status") not in RUNTIME_ACTIVE_STATUSES | {"stalled"}:
                        # A transient read can return idle defaults. Only the parent
                        # worker's stop event determines this thread's lifetime.
                        # Terminal states must never be resurrected by a heartbeat.
                        if current.get("status") == "idle" and not failure_logged:
                            _append_runtime_technical_log(job_id, "heartbeat state unavailable; will retry")
                            failure_logged = True
                        continue
                    changes = _runtime_live_state(current) if current.get("status") == "stalled" else {}
                    update_runtime_state(job_id, on_timeout="skip", heartbeat=True, **changes)
                if failure_logged:
                    _append_runtime_technical_log(job_id, "heartbeat update recovered")
                    failure_logged = False
            except _workflow_errors.WorkflowStopped:
                return
            except Exception as exc:  # heartbeat failure must not silently kill monitoring
                if not failure_logged:
                    frames = traceback.extract_tb(exc.__traceback__)
                    location = " -> ".join(f"{Path(frame.filename).name}:{frame.lineno}:{frame.name}"
                                           for frame in frames)
                    _append_runtime_technical_log(
                        job_id, f"heartbeat update failed: {type(exc).__name__}"
                        f" errno={getattr(exc, 'errno', None)} winerror={getattr(exc, 'winerror', None)}"
                        f" at {location}; will retry")
                    failure_logged = True
    except BaseException as exc:  # noqa: BLE001 - the thread must never die unexplained
        try:
            _append_runtime_technical_log(
                job_id, f"heartbeat thread stopped unexpectedly: {type(exc).__name__}: {exc}")
        except BaseException:  # noqa: BLE001 - logging must not re-raise out of the thread
            pass


def _runtime_status_callback(job_id, state, label):
    _runtime_pause_checkpoint(job_id)
    stage_info = _runtime_stage_info(label)
    current = load_runtime_state(job_id)
    operation = stage_info.get("operation") or current.get("operation")
    operation_started_at = current.get("operation_started_at")
    if operation != current.get("operation") or not operation_started_at:
        operation_started_at = _utc_now_iso()
    saved_state = load_job_state(job_id)
    state = saved_state or (state if isinstance(state, dict) else {})
    changes = dict(stage_info)
    completed_units, total_units = (_academic_runtime_progress(job_id, state)
                                    if stage_info.get("stage") == "academic_writing" else (0, 0))
    changes.update({
        "operation": operation,
        "operation_id": stage_info.get("operation_id") or operation,
        "operation_label": stage_info.get("operation_label"),
        "stage_progress": stage_info.get("stage_progress") or {},
        "section_id": stage_info.get("section_id") or "",
        "operation_started_at": operation_started_at,
        "overall_progress": _runtime_overall_progress(stage_info, state),
        "status": "running",
        "phase": "running",
        "phase_label": "正在处理",
        "completed_units": completed_units,
        "total_units": total_units,
    })
    update_runtime_state(job_id, on_timeout="skip", progress=True, event=label,
                         event_name=stage_info.get("stage_id") or operation,
                         event_visibility="user", event_category="progress",
                         **changes)
    if _runtime_cancel_requested(job_id):
        raise RuntimeError("任务已请求取消")


def _runtime_caption_callback(job_id, text):
    message = str(text or "").strip()
    if not message:
        return
    _runtime_pause_checkpoint(job_id)
    stage_info = _runtime_stage_info(message)
    changes = {"operation_label": message, "phase_label": message}
    if stage_info["stage"] != "pipeline":
        changes.update({key: stage_info[key] for key in (
            "stage", "stage_id", "operation", "operation_id", "operation_label")})
    # 字幕是展示状态：合并写，落盘时仍然由 ``update_runtime_state`` 执行
    # 取消/暂停的覆盖规则。
    _submit_runtime_status(job_id, progress=True, event=message, status="running",
                           event_visibility="user", event_category="progress", **changes)
    if _runtime_cancel_requested(job_id):
        raise RuntimeError("任务已请求取消")


# --- worker lifecycle: implementation moved to the engine package (#356) ---
# Pure move: the logic lives in folith/engine/worker_runtime.py and the names are
# re-bound here so every call site (and every test) keeps working unchanged.
# Behaviour must not change in this PR.
from folith.engine.worker_runtime import (  # noqa: E402 - late by design
    _run_job_worker as _run_job_worker,
    start_segment_worker as start_segment_worker,
    is_job_worker_alive as is_job_worker_alive,
    request_job_cancel as request_job_cancel,
    request_job_exit as request_job_exit,
    resume_job as resume_job,
    start_job_worker as start_job_worker,
)


def retry_job_step(job_id):
    """Invalidate only the failed academic operation and its downstream work."""
    if _job_execution_alive(job_id):
        return False
    runtime = get_job_runtime_status(job_id)
    if runtime.get("status") not in {"failed", "stalled", "interrupted", "cancelled"}:
        return False
    operation = runtime.get("operation_id") or runtime.get("operation") or ""
    scopes = {
        "validation": "validation", "review": "review",
        "literature_support_review": "literature_review",
        "academic_quality": "quality", "quality_repair": "quality",
        "section_rewrite": "section", "sections": "writer", "repair": "writer",
        "outline": "planning",
        "argument_plan": "planning", "selected_cases": "planning",
        "research_model": "planning", "evidence": "all",
    }
    state = load_job_state(job_id)
    if state and (runtime.get("stage") == "academic_writing" or
                  operation in scopes):
        error_message = str((runtime.get("error") or {}).get("message") or "")
        scope = "case_analysis" if operation == "section_rewrite" and \
            "missing case target subsection" in error_message else \
            scopes.get(operation, "writer")
        invalidate_academic_report(job_id, scope, runtime.get("section_id"))
    update_runtime_state(
        job_id, on_timeout="raise", status="idle_incomplete", phase="retry_ready", phase_label="等待重试",
        cancel_requested=False, error=None, event="已准备重试当前步骤",
        event_name="retry_requested", worker={"owner_pid": None, "worker_id": None,
                                               "lease_expires_at": None})
    return True



def compliance_profile_view(job_id, state=None):
    """Evaluate source-backed compliance and explicit project constraints."""
    state = state if state is not None else load_job_state(job_id) or {}
    from folith import compliance
    artifacts = {
        name: load_academic_artifact(job_id, name)
        for name in ("evidence", "report", "validation", "outline",
                     "selected_cases", "literature_sources",
                     "final_docx_validation")
    }
    profile_id = str(state.get("compliance_profile_id") or
                     compliance.DEFAULT_PROFILE_ID)
    profile = compliance.compliance_profile(profile_id)
    result = compliance.evaluate_compliance(
        state, artifacts, profile, state.get("p3_md") or "")
    language = compliance.evaluate_language_constraints(
        state, state.get("p3_md") or "")
    result["language_constraints"] = language
    language_constraints = language.get("constraints") or []
    result["counts"]["pass"] += sum(
        item.get("status") == "pass" for item in language_constraints)
    result["counts"]["fail"] += len(language.get("failures") or [])
    result["counts"]["manual_review"] += sum(
        item.get("status") == "manual_review" for item in language_constraints)
    project = result.setdefault("project_constraints", {})
    project.setdefault("failures", []).extend(
        f"language:{item.get('kind')}:{item.get('value')}"
        for item in language.get("failures") or [])
    if language.get("failures"):
        project["status"] = "fail"
        result["status"] = "fail"
    if language.get("status") == "manual_review" and \
            result.get("status") != "fail":
        result["status"] = "manual_review"
    return result



@_serialized_job_mutation
def generate_report_qa(job_id, state=None, *, save_file=False):
    """Build the concise QA report and bind it to current artifact hashes."""
    from folith import academic_evidence, academic_writer
    state = state or load_job_state(job_id) or {}
    if save_file:
        _check_snapshot_revision(job_id, state)
    report_record = load_academic_artifact(job_id, "report") or {}
    render_record = load_academic_artifact(job_id, "libreoffice_render") or {}
    final_docx = load_academic_artifact(job_id, "final_docx_validation") or {}
    compliance = compliance_profile_view(job_id, state)
    case_review = _finalization.case_review_gate(
        state, load_academic_artifact(job_id, "selected_cases"))
    final_qa = _finalization.normalize_final_qa(state.get("final_qa"))
    final_qa["structural_qa"] = "PASS" if final_docx.get("status") in {
        "pass", "pass_with_warnings"} else "FAIL" if final_docx.get(
        "status") == "fail" else "NOT_RUN"
    translation_hash = current_translation_hash(state)
    report_hash = str(report_record.get("content_hash") or "")
    docx_hash = str(render_record.get("source_docx_hash") or
                    final_docx.get("source_docx_hash") or "")
    markdown = _rendered_qa.render_qa_markdown(
        translation_hash=translation_hash, report_hash=report_hash,
        docx_hash=docx_hash, render_record=render_record,
        pdf_qa=render_record.get("analysis") or {}, compliance=compliance,
        case_review=case_review, final_qa=final_qa,
        placeholders=next((x.get("actual") or [] for x in compliance.get(
            "rules") or [] if x.get("rule_id") == "author_placeholders"), []))
    value = {
        "schema_version": _rendered_qa.VERSION,
        "generated_at": _finalization.now_iso(),
        "translation_truth_hash": translation_hash,
        "report_content_hash": report_hash,
        "source_docx_hash": docx_hash,
        "rendered_pdf_hash": render_record.get("rendered_pdf_hash"),
        "final_qa": final_qa,
        "compliance_status": compliance.get("status"),
        "case_review_status": case_review.get("status"),
        "content_hash": academic_evidence.stable_hash({
            "translation": translation_hash, "report": report_hash,
            "docx": docx_hash, "pdf": render_record.get("rendered_pdf_hash"),
            "compliance": compliance.get("status"),
            "case_review": case_review.get("status"), "final_qa": final_qa,
        }),
        "markdown": markdown,
    }
    if save_file:
        academic_writer._save_artifact(
            state, job_dir(job_id), "report_qa", value, str(value["content_hash"]),
            _rendered_qa.VERSION,
            input_artifact_ids=["report", "final_docx_validation",
                                "libreoffice_render"],
            input_segment_ids=[])
        (job_dir(job_id) / "report-qa.md").write_text(markdown, encoding="utf-8")
        save_job_state(job_id, state)
    return value


@_serialized_job_mutation
def save_compliance_record(job_id, state=None):
    """Persist the current compliance and language-constraint artifacts."""
    from folith import academic_evidence, academic_writer, compliance
    state = state or load_job_state(job_id) or {}
    _check_snapshot_revision(job_id, state)
    result = compliance_profile_view(job_id, state)
    academic = state.get("academic_state") or {}
    records = academic.get("artifacts") or {}
    compliance_dependency = academic_evidence.stable_hash({
        "profile_id": result.get("profile_id"),
        "report": (records.get("report") or {}).get("content_hash"),
        "evidence": (records.get("evidence") or {}).get("content_hash"),
        "selected_cases": (records.get("selected_cases") or {}).get("content_hash"),
        "literature_sources": (records.get("literature_sources") or {}).get(
            "content_hash"),
        "outline": (records.get("outline") or {}).get("content_hash"),
    })
    academic_writer._save_artifact(
        state, job_dir(job_id), "compliance", result,
        compliance_dependency, compliance.compliance_profile(
            str(state.get("compliance_profile_id") or compliance.DEFAULT_PROFILE_ID)
        ).get("schema_version"),
        input_artifact_ids=["report", "evidence", "selected_cases",
                            "literature_sources"])
    language = result.get("language_constraints") or {}
    settings = state.get("research_settings") or {}
    language_dependency = academic_evidence.stable_hash({
        "report": (records.get("report") or {}).get("content_hash"),
        "language_constraints": {
            key: settings.get(key) for key in (
                "forbidden_report_phrases", "allowed_theory_labels",
                "required_terminology", "protected_names",
                "protected_work_titles")
        },
    })
    academic_writer._save_artifact(
        state, job_dir(job_id), "language_constraints", language,
        language_dependency, compliance.VERSION,
        input_artifact_ids=["report"])
    state["compliance_record"] = result
    state["language_constraint_record"] = language
    save_job_state(job_id, state)
    return result


def _case_artifact_case(job_id, case_id):
    selected = load_academic_artifact(job_id, "selected_cases") or {}
    case = next((item for item in selected.get("cases") or []
                 if str(item.get("case_id")) == str(case_id)), None)
    return selected, case


def _mark_case_downstream_stale(job_id, state, case_id, reason, *, actor="user",
                                action="case_changed", root_stale=True):
    from folith import academic_writer
    root_id = f"case:{case_id}"
    before_root = dict((state.get("academic_state") or {}).get(
        "artifacts", {}).get(root_id) or {})
    propagated = academic_writer.propagate_artifact_staleness(
        state, input_artifact_ids=[f"case:{case_id}"])
    if not root_stale and before_root:
        academic = state.setdefault("academic_state", {})
        academic.setdefault("artifacts", {})[root_id] = before_root
        academic_writer._write_status_mirror(academic, root_id, before_root)
    enriched = dict(state)
    enriched["_finalization_artifacts"] = _finalization_artifacts(job_id)
    impact = _finalization.build_dependency_impact(
        enriched, job_id, [], reason, changed_case_ids=[str(case_id)])
    state["dependency_impact"] = impact
    stale_names = [item.get("id") for item in impact.get("affected") or []
                   if item.get("kind") == "artifact"]
    academic = state.setdefault("academic_state", {})
    # The old fallback is retained only for pre-Stage-2 records. Canonical
    # records are invalidated by their case direct edge and reverse traversal.
    if not propagated and stale_names:
        academic_writer._invalidate_names(state, stale_names, reason)
    if propagated and any(name in propagated for name in {"sections", "report"}):
        state["p3_done"] = False
        academic["status"] = "stale"
    _reset_final_qa(state, reason)
    _invalidate_final_delivery_state(state)
    state.setdefault("human_actions", []).append({
        "finding_id": f"case:{case_id}", "action": action, "note": reason,
        "timestamp": _finalization.now_iso(), "actor": actor,
    })
    return state


@_serialized_job_mutation
def review_academic_case(job_id, case_id, status, note="", actor="user"):
    """Record one author decision without changing provenance or content."""
    state = load_job_state(job_id)
    if state is None:
        return None, False, "任务不存在"
    selected, case = _case_artifact_case(job_id, case_id)
    if case is None:
        return state, False, "找不到案例"
    from folith import case_provenance
    normalized = case_provenance.with_provenance(case)
    review_status = str(status or "").strip().lower()
    if review_status not in case_provenance.REVIEW_STATUSES:
        return state, False, "案例审校状态无效"
    state.setdefault("case_reviews", {})[str(case_id)] = {
        "review_status": review_status,
        "case_origin": normalized.get("case_origin"),
        "text_role": dict(normalized.get("text_role") or {}),
        "review_reason": str(note or "")[:700],
        "note": str(note or "")[:700],
        "reviewed_at": _finalization.now_iso(),
        "updated_at": _finalization.now_iso(),
        "actor": actor,
        "translation_truth_version": int(
            (state.get("translation_truth") or {}).get("version") or 0),
        "content_stale": False,
        "stale_reason": None,
        "stale_at": None,
    }
    state.setdefault("human_actions", []).append({
        "finding_id": f"case:{case_id}",
        "action": "case_approved" if review_status == "approved"
        else "case_excluded",
        "note": "批准案例纳入学术分析" if review_status == "approved"
        else f"排除案例：{str(note or '人工排除')[:180]}",
        "timestamp": _finalization.now_iso(),
        "actor": actor,
    })
    _mark_case_downstream_stale(
        job_id, state, str(case_id),
        "作者更新案例审核状态，需重组案例相关写作下游",
        actor=actor, action="case_review_changed", root_stale=False)
    save_job_state(job_id, state)
    return state, True, "已保存案例审校状态"


@_serialized_job_mutation
def replace_rejected_case(job_id, case_id, *, actor="user"):
    """Replace one author-rejected case from the already validated pool."""
    from folith import academic_writer, academic_quality, case_provenance
    state = load_job_state(job_id)
    if state is None:
        return None, False, ["任务不存在"]
    selected, old_case = _case_artifact_case(job_id, case_id)
    if selected is None or old_case is None:
        return state, False, ["找不到案例"]
    review = (state.get("case_reviews") or {}).get(str(case_id)) or {}
    if str(review.get("review_status")) != "rejected":
        return state, False, ["只能替换已被作者排除的案例"]
    selected_ids = {str(x.get("case_id")) for x in selected.get("cases") or []}
    reviews = state.get("case_reviews") or {}
    overrides = state.get("case_review_overrides") or {}
    candidates = []
    if case_provenance.is_synthetic(old_case):
        synthetic = load_academic_artifact(job_id, "synthetic_validation") or {}
        for candidate in synthetic.get("items") or []:
            cid = str(candidate.get("case_id") or "")
            validation = candidate.get("validation") or {}
            review_record = reviews.get(cid) if isinstance(reviews, dict) else None
            override = overrides.get(cid) if isinstance(overrides, dict) else None
            if not cid or cid in selected_ids or candidate is old_case:
                continue
            if review_record and review_record.get("review_status") == "rejected":
                continue
            if override and override.get("baseline_status") == "rejected":
                continue
            if not validation.get("academic_case_eligible"):
                continue
            difficulty = candidate.get("difficulty") or {}
            evidence = candidate.get("synthetic_evidence") or {}
            old_group = str(old_case.get("difficulty_group") or "")
            target_match = bool(old_group and str(difficulty.get("group") or "") == old_group)
            candidates.append((not target_match,
                               difficulty.get("academic_value") != "high",
                               difficulty.get("confidence") != "high",
                               evidence.get("material_difference") != "pass",
                               candidate.get("segment_index", 0), candidate))
    else:
        evidence_artifact = load_academic_artifact(job_id, "evidence") or {}
        argument_plan = load_academic_artifact(job_id, "argument_plan") or {}
        candidate = academic_quality.select_replacement_case(
            str(case_id), list(old_case.get("supports_claims") or []),
            selected, argument_plan, evidence_artifact)
        if candidate:
            candidates.append((False, False, False, False,
                               candidate.get("segment_index", 0), candidate))
    candidates.sort(key=lambda item: item[:-1])
    if not candidates:
        return state, False, ["没有可用的已验证替换候选；请保持该案例排除并调整案例数量"]
    candidate = case_provenance.with_provenance(dict(candidates[0][-1]))
    candidate.update({
        "supports_claims": sorted(set(old_case.get("supports_claims") or [])),
        "research_questions": sorted(set(old_case.get("research_questions") or [])),
        "argument_role": old_case.get("argument_role", "supporting"),
        "difficulty_group": old_case.get("difficulty_group") or
        candidate.get("difficulty_group"),
        "difficulty_subsection": old_case.get("difficulty_subsection"),
        "strategy_subsection": old_case.get("strategy_subsection"),
        "target_subsection": old_case.get("target_subsection"),
        "review_status": "unreviewed",
        "replacement_of": str(case_id),
        "selection_rationale": f"replacement of rejected {case_id}: existing validated pool",
    })
    selected["cases"] = [
        candidate if str(x.get("case_id")) == str(case_id)
        else x for x in selected.get("cases") or []
    ]
    record = academic_writer.artifact_record(state, "selected_cases")
    academic_writer._save_artifact(
        state, job_dir(job_id), "selected_cases", selected,
        str(record.get("dependency_hash") or ""),
        str(record.get("version") or "case-review-v1"))
    _mark_case_downstream_stale(
        job_id, state, str(candidate.get("case_id")),
        "作者排除案例后从已验证候选池替换，需重组其写作下游",
        actor=actor, action="case_replaced", root_stale=False)
    state.setdefault("case_reviews", {})[str(candidate.get("case_id"))] = {
        "review_status": "unreviewed",
        "case_origin": candidate.get("case_origin"),
        "text_role": dict(candidate.get("text_role") or {}),
        "review_reason": "替换被排除案例；需作者重新终审",
        "reviewed_at": _finalization.now_iso(),
        "updated_at": _finalization.now_iso(),
        "actor": actor,
        "translation_truth_version": int(
            (state.get("translation_truth") or {}).get("version") or 0),
        "content_stale": False,
    }
    state.setdefault("human_actions", []).append({
        "finding_id": f"case:{candidate.get('case_id')}",
        "action": "case_replaced",
        "note": f"从已验证候选池替换 {case_id}",
        "timestamp": _finalization.now_iso(),
        "actor": actor,
    })
    save_job_state(job_id, state)
    return state, True, [str(candidate.get("case_id"))]


@_serialized_job_mutation
def update_synthetic_baseline(job_id, case_id, text, *, status="modified", note="", actor="user"):
    """Modify or reject a synthetic baseline; never mutate translation truth."""
    state = load_job_state(job_id)
    if state is None:
        return None, False, "任务不存在"
    _selected, case = _case_artifact_case(job_id, case_id)
    if case is None:
        return state, False, "找不到案例"
    from folith import case_provenance
    if not case_provenance.is_synthetic(case):
        return state, False, "只有合成对照案例可以修改或拒绝模拟初译"
    if status not in {"modified", "rejected", "approved"}:
        return state, False, "模拟初译状态无效"
    record = dict((state.setdefault("case_review_overrides", {}).get(str(case_id)) or {}))
    if status == "modified":
        text = str(text or "").strip()
        if not text:
            return state, False, "模拟初译不能为空"
        record["synthetic_baseline_text"] = text
    record.update({
        "baseline_status": status,
        "note": str(note or "")[:700],
        "updated_at": _finalization.now_iso(),
        "actor": actor,
    })
    state["case_review_overrides"][str(case_id)] = record
    reason = ("修改模拟初译，需重跑该案例下游"
              if status == "modified" else "拒绝模拟初译，需替换或重新确认该案例")
    _finalization.mark_case_reviews_stale(state, [str(case_id)], reason)
    _mark_case_downstream_stale(
        job_id, state, str(case_id), reason, actor=actor,
        action="synthetic_baseline_modified" if status == "modified"
        else "synthetic_baseline_rejected")
    save_job_state(job_id, state)
    return state, True, "已保存模拟初译决定"


@_serialized_job_mutation
def record_final_qa(job_id, field, status, note="", actor="user"):
    """Persist one of the four independent final-QA facts."""
    if field not in _finalization.QA_FIELDS:
        raise ValueError(f"未知最终 QA 项：{field}")
    state = load_job_state(job_id)
    if state is None:
        return None
    allowed = {"PASS", "FAIL", "NOT_RUN"} if field in {
        "structural_qa", "libreoffice_render"} else {"CONFIRMED", "NOT_CONFIRMED"}
    if status not in allowed:
        raise ValueError(f"{field} 状态无效：{status}")
    qa = _finalization.normalize_final_qa(state.get("final_qa"))
    qa[field] = status
    qa["translation_truth_version"] = int(
        (state.get("translation_truth") or {}).get("version") or 0)
    notes = dict(qa.get("notes") or {})
    if note:
        notes[field] = str(note)[:700]
    qa["notes"] = notes
    qa["updated_at"] = _finalization.now_iso()
    state["final_qa"] = qa
    save_job_state(job_id, state)
    return state


@_serialized_job_mutation
def run_libreoffice_render_qa(job_id, state=None):
    """Render through LibreOffice, then run separate deterministic PDF QA."""
    state = state or load_job_state(job_id)
    if state is None:
        raise ValueError(f"找不到任务 {job_id}")
    _check_snapshot_revision(job_id, state)
    docx = report_docx_bytes(job_id, state)
    document_kind = "report"
    if docx is None:
        report_record = (state.get("academic_state") or {}).get(
            "artifacts", {}).get("report") or {}
        if state.get("report_enabled") and state.get("p3_done") and \
                report_record.get("status") in {"stale", "missing", "failed"}:
            raise RuntimeError("当前实践报告 artifact 已 stale，请先按影响范围重建报告")
        try:
            docx = build_delivery_assets(job_id, state).get("translation.docx")
            document_kind = "translation"
        except Exception as exc:
            raise RuntimeError(f"当前 DOCX 不可生成：{str(exc)[:180]}") from exc
    if not docx:
        raise RuntimeError("当前没有可渲染的 DOCX")
    previous_render = load_academic_artifact(job_id, "libreoffice_render") or {}
    current_qa = _finalization.normalize_final_qa(state.get("final_qa"))
    if (previous_render.get("rendered_pdf_hash") or
            previous_render.get("qa_status") == "PASS" or
            current_qa.get("author_visual_review") == "CONFIRMED" or
            current_qa.get("word_final_review") == "CONFIRMED"):
        _reset_final_qa(state, "LibreOffice render rerun; author and Word reviews reset")
        if current_qa.get("structural_qa") in {"PASS", "FAIL"}:
            state["final_qa"]["structural_qa"] = current_qa["structural_qa"]
    soffice = _find_soffice()
    if not soffice:
        qa = _finalization.normalize_final_qa(state.get("final_qa"))
        qa.update({"libreoffice_render": "NOT_RUN", "rendered_at": None,
                   "page_count": None, "source_docx_hash": _rendered_qa.sha256(docx),
                   "rendered_pdf_hash": None,
                   "updated_at": _finalization.now_iso(),
                   "translation_truth_version": int(
                       (state.get("translation_truth") or {}).get("version") or 0)})
        qa.setdefault("notes", {})["libreoffice_render"] = \
            "LibreOffice not installed; render NOT_RUN"
        state["final_qa"] = qa
        from folith import academic_writer
        academic_writer._save_artifact(
            state, job_dir(job_id), "libreoffice_render", {
                "schema_version": _rendered_qa.VERSION,
                "status": "not_run", "qa_status": "NOT_RUN",
                "render_engine": "libreoffice", "render_engine_version": None,
                "source_docx_hash": _rendered_qa.sha256(docx),
                "rendered_pdf_hash": None, "rendered_at": None, "page_count": None,
                "stale_reason": "LibreOffice unavailable; render was not run",
                "analysis": {"warnings": [], "manual_reviews": [{
                    "type": "libreoffice_unavailable", "severity": "manual_review"}]},
            }, "no-engine", _rendered_qa.VERSION,
            input_artifact_ids=["final_docx_validation"], status="missing")
        generate_report_qa(job_id, state, save_file=True)
        save_job_state(job_id, state)
        return state, qa
    from folith import academic_evidence, academic_writer
    # Bounded (E-2c): LibreOffice's launcher can leave a long-lived descendant
    # behind, and an unbounded wait on its pipes would stall the whole job.
    version_result = _run_bounded([soffice, "--version"], capture_output=True,
                                  text=True, timeout=10, check=False,
                                  **_hidden_console_kwargs())
    engine_version = (version_result.stdout or version_result.stderr or "").strip()
    with tempfile.TemporaryDirectory(prefix=f"folith-lo-{job_id}-") as tmp:
        tmp_path = Path(tmp)
        source_path = tmp_path / "current.docx"
        source_path.write_bytes(docx)
        profile = tmp_path / "profile"
        profile.mkdir()
        command = [soffice, "--headless", "-env:UserInstallation=file://"
                   + str(profile), "--convert-to", "pdf", "--outdir", tmp,
                   str(source_path)]
        result = _run_bounded(command, capture_output=True, text=True,
                              timeout=120, check=False,
                              **_hidden_console_kwargs())
        pdf_path = tmp_path / "current.pdf"
        if result.returncode != 0 or not pdf_path.is_file():
            detail = (result.stderr or result.stdout or "未知 LibreOffice 错误").strip()
            qa = _finalization.normalize_final_qa(state.get("final_qa"))
            qa.update({"libreoffice_render": "FAIL",
                       "rendered_at": _finalization.now_iso(),
                       "translation_truth_version": int(
                           (state.get("translation_truth") or {}).get("version") or 0),
                       "updated_at": _finalization.now_iso()})
            qa.setdefault("notes", {})["libreoffice_render"] = detail[:700]
            state["final_qa"] = qa
            render_value = {
                "status": "fail", "qa_status": "FAIL", "document_kind": document_kind,
                "detail": detail[:700],
                "render_engine": "libreoffice", "render_engine_version": engine_version,
                "source_docx_hash": _rendered_qa.sha256(docx),
                "rendered_pdf_hash": None,
                "rendered_at": _finalization.now_iso(), "page_count": None,
                "stale_reason": {"code": "render_failed",
                                 "source_type": "artifact",
                                 "source_id": "final_docx_validation"},
            }
            academic_writer._save_artifact(
                state, job_dir(job_id), "libreoffice_render", render_value,
                academic_evidence.stable_hash({
                    "final_docx_validation": (state.get("academic_state") or {}).get(
                        "artifacts", {}).get("final_docx_validation", {}).get(
                            "content_hash"),
                    "version": _finalization.VERSION,
                }), _finalization.VERSION,
                input_artifact_ids=["final_docx_validation"], status="failed",
                stale_reason={"code": "render_failed", "source_type": "artifact",
                              "source_id": "final_docx_validation"})
            generate_report_qa(job_id, state, save_file=True)
            save_job_state(job_id, state)
            raise RuntimeError(f"LibreOffice 渲染失败：{detail[:180]}")
        pdf_bytes = pdf_path.read_bytes()
    output = job_dir(job_id) / "libreoffice-render.pdf"
    output.write_bytes(pdf_bytes)
    analysis = _rendered_qa.analyze_pdf(pdf_bytes)
    page_count = int(analysis.get("page_count") or 0)
    page_metrics = analysis.get("pages") or []
    render_status = "PASS" if page_count and not analysis.get(
        "definite_failures") else "FAIL"
    qa = _finalization.normalize_final_qa(state.get("final_qa"))
    qa.update({
        "libreoffice_render": render_status,
        "rendered_at": _finalization.now_iso(),
        "page_count": page_count,
        "source_docx_hash": _rendered_qa.sha256(docx),
        "rendered_pdf_hash": _rendered_qa.sha256(pdf_bytes),
        "translation_truth_version": int(
            (state.get("translation_truth") or {}).get("version") or 0),
        "updated_at": _finalization.now_iso(),
    })
    qa.setdefault("notes", {})["document_kind"] = document_kind
    qa["page_metrics"] = page_metrics
    state["final_qa"] = qa
    render_value = _rendered_qa.build_render_record(
        document_kind=document_kind, source_docx=docx, rendered_pdf=pdf_bytes,
        engine="libreoffice", engine_version=engine_version, analysis=analysis)
    render_value["qa_status"] = render_status
    render_value["status"] = "pass" if render_status == "PASS" else "fail"
    academic_writer._save_artifact(
        state, job_dir(job_id), "libreoffice_render", render_value,
        academic_evidence.stable_hash({
            "final_docx_validation": (state.get("academic_state") or {}).get(
                "artifacts", {}).get("final_docx_validation", {}).get("content_hash"),
            "version": _finalization.VERSION,
        }), _finalization.VERSION,
        input_artifact_ids=["final_docx_validation"],
        status="valid" if qa["libreoffice_render"] == "PASS" else "failed")
    generate_report_qa(job_id, state, save_file=True)
    save_job_state(job_id, state)
    return state, qa



def new_job_state(filename):
    state = {
        "filename": filename,
        "p1_done": False,
        "p2_done": False,
        "p3_done": False,
        "report_enabled": False,
        "paras": [],
        "pairs": [],
        "auto_terms": {},
        "findings": [],
        "review_stats": {
            "reviewed_segments": 0, "batches_reviewed": 0,
            "batches_skipped_low_risk": 0, "skipped_segments": 0,
            "blocking": 0, "actionable": 0, "informational": 0, "review_failed": 0,
        },
        "tm_used_count": 0,
        "has_blocking": False,
        "p3_md": "",
        "p3_sections": [],
        "theory": "",
        "warnings": [],
        "annotations": {},
        "annotations_done": False,
        "annotations_done_offset": 0,
    }
    # 术语治理 / 交付门禁新增字段（默认值集中在 state_migration，保持单一来源）
    state.update(_state_migration._default_new_fields())
    return state


def _dataset_info_from_state(state, file_bytes=None):
    """The run's real dataset numbers for ``performance.md`` (#220 E1).

    The trace recorder starts with ``page_count``/``source_chars``/``…`` at 0
    and only ``file_size_bytes`` was ever passed, so real tasks showed
    "0 bytes, 0 source chars, 0 segments".  This derives the numbers the report
    prints from what the job already recorded:

    * the importer's own extraction report (``extracted.characters`` /
      ``extracted.paragraphs`` / ``extracted.pages``) when present;
    * otherwise the paragraph list in the state (``source_paragraphs`` / ``paras``).

    ``segment_count`` is the translation-unit count: the committed pairs once
    translation started, else the segments built by segmentation.  ``source_words``
    counts whitespace-separated tokens of the source paragraphs.  Unknowns are
    left out rather than written as a guessed number.
    """
    state = state or {}
    report = state.get("extraction_report") or {}
    extracted = report.get("extracted") if isinstance(report, dict) else None
    extracted = extracted if isinstance(extracted, dict) else {}
    paragraphs = state.get("source_paragraphs") or state.get("paras") or []
    paragraphs = [str(item or "") for item in paragraphs]

    source_chars = _safe_positive_int(extracted.get("characters"))
    if source_chars is None:
        source_chars = sum(len(text) for text in paragraphs)
    paragraph_count = _safe_positive_int(extracted.get("paragraphs"))
    if paragraph_count is None:
        paragraph_count = len(paragraphs)

    pairs = state.get("pairs") or []
    segments = pairs if pairs else (state.get("paras") or [])
    info = {
        "source_chars": int(source_chars),
        "source_words": sum(len(text.split()) for text in paragraphs),
        "paragraph_count": int(paragraph_count),
        "segment_count": len(segments),
    }
    pages = _safe_positive_int(extracted.get("pages"))
    if pages is not None:
        info["page_count"] = int(pages)
    if file_bytes is not None:
        info["file_size_bytes"] = len(file_bytes) if file_bytes else 0
    return info


def _safe_positive_int(value):
    """Positive integer, else ``None`` (a zero/unknown stays unknown)."""
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _retry_error_kind(error):
    """``protocol`` / ``transport`` / ``other`` for a text-path retry (#220 B1).

    The retry record already keeps ``type(error).__name__``; this makes the
    split explicit at the call site while the exception object is still at hand.
    A malformed reply raises :class:`TranslationProtocolError`; anything that
    came out of the transport keeps the SDK's own class name.
    """
    if isinstance(error, _translation_protocol.TranslationProtocolError):
        return "protocol"
    name = type(error).__name__
    module = str(type(error).__module__ or "")
    if module.startswith(("openai", "httpx", "httpcore")):
        return "transport"
    if any(marker in name for marker in ("Connection", "Timeout", "RateLimit",
                                         "Status", "Transport", "HTTP", "Proxy")):
        return "transport"
    return "other"


def _state_signature_text(signature):
    """Stable text key for a repository signature (includes the job id)."""
    return ":".join(str(value) for value in signature) if signature is not None else "missing"


def bind_state_hint(job_id, state, signature):
    """Bind a freshly loaded/adopted state dict to its observed disk signature."""
    _state_hint.remember(state, job_id, _state_signature_text(signature)
                         if not isinstance(signature, str) else signature)


def saved_state_signature(job_id, state):
    """Signature returned by the atomic write that produced *state*, if bound."""
    return _state_hint.signature_for(state, job_id)


def load_job_state(job_id):
    """加载任务状态。使用文件签名缓存（mtime/size）消除重复反序列化，并返回安全深拷贝。"""
    before = _job_repo.state_signature(job_id)
    state = _job_repo.load_job_state_cached(job_id)
    if isinstance(state, dict) and before is not None             and before == _job_repo.state_signature(job_id):
        _state_hint.remember(state, job_id, _state_signature_text(before))
    return state


def load_job_state_for_write(job_id):
    """严格读取：缺失为新任务，读失败或损坏报错且原文件不变。"""
    return _job_repo.load_job_state_for_write(job_id, loader=load_job_state)


def _check_snapshot_revision(job_id, state):
    """Reject a snapshot another transaction has already superseded."""
    current = _job_repo.snapshot_revision(job_id)
    if current is None:
        # Preserve the existing directory-loss recovery contract: when there
        # is no persisted snapshot, the caller's state can recreate it.
        return int(state.get("snapshot_revision") or 0)
    if int(state.get("snapshot_revision") or 0) != current:
        raise RuntimeError("任务状态已更新，请重新读取后重试。")
    return current


# A worker writes its terminal runtime status before it closes ``.worker.lock``.
# A save that lands in that gap used to be refused even though nothing was
# running any more — the intermittent "任务正在后台处理" failure that shows up
# on slow machines.  When the run is already terminal, wait this long for the
# teardown to finish; a genuinely active run is still refused immediately.
WORKER_LOCK_SETTLE_SECONDS = 2.0


def _acquire_save_worker_lock(job_id, runtime):
    """Take ``.worker.lock`` for an external save, waiting out a teardown.

    One rule, shared with the direct-stage path (:func:`folith.engine.locks.
    acquire_worker_lock_or_settle`): an active run refuses at once, a terminal one
    gets ``WORKER_LOCK_SETTLE_SECONDS`` for the worker thread to let go.
    """
    from folith.engine.locks import acquire_worker_lock_or_settle

    return acquire_worker_lock_or_settle(
        job_id, status=runtime.get("status"))


@_serialized_job_mutation
def save_job_state(job_id, state):
    """原子写入（先写临时文件再替换），避免中断写坏 state.json，并同步派生 summary.json。

    写完快照后是同一次 compaction：只要这份快照已经包含 journal 里的每一条记录，
    journal 就没有剩余职责。判断交给 ``rotate_if_applied``——它按 ``journal_cursor``
    复核，因此「把落后于 journal 的内存状态写盘」这种合法调用永远不会丢掉快照里
    没有的记录。
    """
    # External saves share the worker lifetime lock: a worker cannot start
    # between the ownership check and the atomic snapshot replacement.
    execution_lock = None
    saved_signature = None
    if _runtime_job_id() != job_id:
        runtime = load_runtime_state(job_id)
        if runtime.get("segment_operation") and runtime.get("status") in RUNTIME_ACTIVE_STATUSES:
            raise RuntimeError("所选段落正在后台处理，请等待完成后保存；草稿可以保留。")
        execution_lock = _acquire_save_worker_lock(job_id, runtime)
        if execution_lock is None:
            raise RuntimeError("任务正在后台处理，请等待完成后保存；草稿可以保留。")
    try:
        _book_bible_approval_state.check_book_bible_approval_on_save(state)
        revision = _check_snapshot_revision(job_id, state)
        _reconcile_translation_failures(state)
        _privacy_mode.sync_job_audit_into_state(job_id, state)
        had_revision = "snapshot_revision" in state
        state["snapshot_revision"] = revision + 1
        try:
            save_result = _job_repo.save_job_state_atomic(job_id, state)
        except BaseException as exc:
            if had_revision:
                state["snapshot_revision"] = revision
            else:
                state.pop("snapshot_revision", None)
            if isinstance(exc, OSError):
                _workflow_errors.raise_if_fatal(exc, job_id)
            raise
        if isinstance(save_result, tuple) and len(save_result) == 2:
            durable, saved_signature = save_result
        else:
            # Compatibility with old/monkeypatched bool-returning writers:
            # without an atomic written signature we deliberately do not bind a
            # save hint and let the next edit reload authoritative state.
            durable, saved_signature = save_result, None
        _operation_log.flush_after_save(job_id, state)
        if durable is not False:
            try:
                _state_journal.rotate_if_applied(job_id, state)
            except OSError:
                pass
    finally:
        if execution_lock is not None:
            execution_lock.close()
    return saved_signature



# ================= 未保存译文草稿的持久化 =================
# 草稿**不是**文档状态的一部分：它不进 state.json、不改 reviewed/review_status、
# 不进入交付资产。它只回答一个问题——"用户敲进去但还没点保存的内容"，在会话被
# 重建（刷新、关标签页、进程重启）之后还在不在。此前它只活在 st.session_state 里，
# 刷新即丢；会话会重置这件事我们改不了，但"草稿只存在会话里"是可以改的。
TRANSLATION_DRAFTS_VERSION = 1
TRANSLATION_DRAFTS_FILE = "translation_drafts.json"



# ================= 段落身份 / 排除 / 结构快照 =================
# `pairs` 与 `paras` 是贯穿流水线的位置契约：审校发现、检查点、交付资产全部按
# index 引用同一条记录。拆分、合并、插入、删除会改变**每一个后续 index 的含义**，
# 而界面需要"同一段在结构操作之后仍然是同一段"（编辑框、选中态、Agent 候选都不
# 能跟着旧索引漂移）。`segment_uid` 只为界面身份服务，数据契约保持按索引不变。
SEGMENT_UID_FIELD = "segment_uid"
_UID_SEQ_FIELD = "segment_uid_seq"

SEGMENT_STRUCTURE_OPERATION_LABELS = {
    "source_edit": "修改原文",
    "split": "拆分段落",
    "merge": "合并段落",
    "insert": "插入空段",
    "delete": "删除空段",
    "exclude": "排除段落",
    "include": "恢复段落",
    "scope_exclude": "翻译范围已更新",
    "scope_include": "翻译范围已更新",
}



@_serialized_job_mutation
@_suspend_save_cycles
def save_translation_edit(job_id, index, target, actor="user", *,
                          state_hint=None, state_signature=None):
    """Save one human translation edit through the state/business layer.

    A manual edit is a new working translation: it preserves the paragraph
    identity, clears segment review, removes TM reuse provenance, and invalidates
    mutable final approval while leaving historical frozen snapshots untouched.

    ``state_hint`` is only an optimisation: it must be an unmodified state bound
    to this job + current on-disk signature (see ``bind_state_hint``/save
    returns).  Any mismatch/deleted task falls back to the authoritative load;
    a deleted task can never be recreated from a stale hint.
    """
    from folith import delivery as _delivery

    state = None
    if isinstance(state_hint, dict) and state_signature:
        current = _job_repo.state_signature(job_id)
        # Only a live, registry-bound state matching the current on-disk
        # signature may be reused; a deleted job (current is None) can never be
        # resurrected from a stale hint or a "missing" signature.
        if current is not None:
            current_signature = _state_signature_text(current)
            if (current_signature == str(state_signature)
                    and _state_hint.matches(state_hint, job_id, current_signature)
                    and not _job_repo.cold_state.is_view_or_cold(state_hint)):
                state = _job_repo._isolated_copy(state_hint)
    if state is None:
        state = load_job_state(job_id)
    if state is None:
        raise ValueError(f"找不到任务 {job_id}")
    pairs = state.get("pairs") or []
    if not (0 <= index < len(pairs)):
        raise IndexError(f"段落索引超出范围：{index}")
    pair = pairs[index]
    if is_excluded(pair):
        raise ValueError("该段落已被排除，不会进入翻译与交付；请先恢复本段再编辑译文。")
    if pair.get("readonly"):
        raise ValueError("此段已锁定，不能修改或重新生成。")
    if pair.get("locked"):
        raise ValueError("请先解锁段落再编辑译文。")
    assign_missing_segment_uids(state, job_id=job_id)
    new_target = str(target or "").strip()
    if not pair.get("human_edited"):
        pair["_translation_edit_restore"] = {
            "target": pair.get("target") or "",
            "reviewed": bool(pair.get("reviewed")),
            "review_status": pair.get("review_status", "not_reviewed"),
            "target_provenance": pair.get("target_provenance", "generated"),
            "from_tm": bool(pair.get("from_tm")),
            # A rewrite replaces the accepted text; keep what it replaced so an
            # undo can put the acceptance back instead of silently dropping it.
            "accepted_target": pair.get("accepted_target"),
            "human_accepted": pair.get("human_accepted"),
            "accepted_by_human": pair.get("accepted_by_human"),
        }
    pair["target"] = new_target
    from folith.source_update.retranslation import mark_segment_resolved
    mark_segment_resolved(state, pair)
    pair["human_edited"] = True
    pair["reviewed"] = False
    pair["review_status"] = "not_reviewed"
    pair["target_provenance"] = "human_edit"
    pair["from_tm"] = False
    # #672 point 2: every consumer of target continuity reads
    # ``accepted_target or target``, so a stale acceptance silently shadowed the
    # text the human just wrote (TM-approved segments, and any segment whose
    # review was not invalidated, kept the pre-edit string).  The other two
    # human-rewrite paths (entity-consistency repair, candidate adoption) already
    # drop all three; do the same here.
    for _stale in ("accepted_target", "human_accepted", "accepted_by_human"):
        pair.pop(_stale, None)
    _recount_reviewed_segments(state)

    _mark_translation_truth_changed(
        job_id, state, [index], "人工修改 CURRENT_TRANSLATION；相关案例与学术下游需要重建",
        actor=actor, action="translation_edit", defer_tm=True)
    _recheck_delivery_invariants_for_segments(state, [index], actor=actor, job_id=job_id)
    from folith.engine.glossary_ops import _refresh_segment_term_conflicts
    _refresh_segment_term_conflicts(state, indexes=[index])
    saved_signature = save_job_state(job_id, state)
    invalidate_tm_for_segments(
        state, [index], "人工修改 CURRENT_TRANSLATION；相关案例与学术下游需要重建")
    _tm_promotion.promote_human_edit(state, job_id, index, actor=actor)
    # Use the signature captured by the atomic write itself, never a fresh stat
    # after the transaction: another writer landing in between must invalidate
    # this hint (next edit reloads authoritative state) instead of having its
    # update bound to our older state object and overwritten.
    if saved_signature is not None:
        signature_text = (saved_signature if isinstance(saved_signature, str)
                          else _state_signature_text(saved_signature))
        _state_hint.remember(state, job_id, signature_text)
    return state



def list_jobs():
    """列出本地任务。**纯读取**：目录不存在时返回空列表，不创建它。"""
    jobs = []
    if not OUTPUT_DIR.is_dir():
        return jobs
    for d in sorted(OUTPUT_DIR.iterdir()):
        if not d.is_dir():
            continue
        s = _job_repo.load_job_state_cached(d.name)
        if s is not None:
            jobs.append({"job_id": d.name, "state": s})
    return jobs


def list_job_summaries():
    """列出本地任务的轻量级摘要（派生读取模型）。"""
    return _job_repo.list_job_summaries()


def read_runtime_view(job_id):
    """读取任务的轻量级运行时视图，避免每次轮询读取并解析完整 state.json。"""
    return _job_repo.read_runtime_view(job_id)


def delete_job(job_id, *, allow_active=False):
    """永久删除一个翻译任务（含其输出目录）。

    正在运行的任务默认拒绝删除：worker 还在往这个目录写状态，删掉会留下一个
    半写状态并让运行时报错。返回是否真的删除。

    The removal happens under the task's state transaction lock, so a concurrent
    ``save_job_state`` from another surface can neither be lost nor resurrect the
    deleted task directory (the atomic replace would otherwise re-create it).
    """
    if not str(job_id or "").strip():
        return False
    d = job_dir(job_id)
    if not d.exists():
        return False
    if not allow_active and job_is_active(job_id):
        raise ValueError("任务正在运行，无法删除；请先取消或等它结束。")
    with job_state_mutation_lock(job_id):
        if not d.exists():
            return False
        shutil.rmtree(d)
        _job_repo.invalidate_cache(job_id)
    return True


def file_job_id(file_bytes):
    """**文档身份**：文件内容哈希。同一份文档重传得到同一个值。

    注意：这**不是任务身份**。同一份文档在不同项目 / 不同目标语言下是彼此
    独立的本地化任务，内容哈希无法区分它们——用内容哈希当任务 ID 会让
    "同一个文件、另一个项目、另一种目标语言"静默打开旧任务。任务身份见
    `task_job_id` / `resolve_task_id`。
    """
    return hashlib.sha256(file_bytes).hexdigest()[:16]


# 任务身份 = 文档身份 + 本地化上下文（项目 + 目标语言 + 源语言）。
# 文档内容相同不等于本地化任务相同：项目决定注入哪一套项目记忆与术语，
# 目标语言决定译文本身。把它们丢掉，就等于让内容哈希替用户决定
# "这两个语义不同的活是同一个活"。
_TASK_ID_FIELDS = ("project_id", "target_lang", "source_lang")


def task_context(project_id=None, target_lang=None, source_lang=None):
    """本地化上下文的规范化三元组（用于任务身份与"是否同一个任务"的比较）。"""
    return {
        "project_id": resolved_project_id({"project_id": project_id}),
        "target_lang": normalize_language(target_lang),
        "source_lang": normalize_language(source_lang),
    }


def task_context_of(state):
    """一个已存在任务记录的本地化上下文（缺字段按"未指定"处理）。"""
    state = state or {}
    return task_context(state.get("project_id"), state.get("target_lang"),
                        state.get("source_lang"))


def _task_id_digest(document_id, context, alternate=0):
    parts = [document_id] + [context[field] for field in _TASK_ID_FIELDS]
    if alternate:
        parts.append(f"#{alternate}")
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()[:16]


def task_job_id(file_bytes, *, project_id=None, target_lang=None,
                source_lang=None):
    """**任务身份**：文档身份 + 本地化上下文，确定性推导，不读磁盘。"""
    context = task_context(project_id, target_lang, source_lang)
    return _task_id_digest(file_job_id(file_bytes), context)


def task_matches_context(state, context):
    """已存在的任务此刻是否仍是 `context` 这个活。

    任务 ID 在创建时由上下文推导，但译前准备可以改项目和目标语言，ID 不随之
    变化——所以"ID 存在"不能证明"上下文一致"，必须核对任务记录本身。
    只比较任务**记录了**的字段：译前准备只会写入、不会清空它们，没记录就
    说明从创建起没改过，ID 推导时的上下文仍然成立。请求没指定源语言（导入时
    总是如此）也不比较源语言：源语言由「准备」页选择或智能画像识别后写进
    任务，它不改变"这是哪个活"。
    """
    actual = task_context_of(state)
    return all(actual[field] == context[field] for field in _TASK_ID_FIELDS
               if actual[field]
               and (field != "source_lang" or context.get("source_lang")))


#: 推导 ID 被一个改过上下文的任务占用时，最多再试几个确定性的备选 ID 去找
#: 这个上下文的任务；找不到才在第一个空位新建。
_TASK_ID_ALTERNATES = 8


def resolve_scoped_task_id(document_id, context, legacy_id=None):
    """按文档身份 + 上下文找该打开的任务 ID（GUI 与命令行共用的规则）。

    1. 推导 ID（及其备选 ID）上的任务仍是这个上下文 -> 续做它；
    2. 否则，以**文档身份**命名的旧任务存在且上下文可证明一致 -> 沿用；
    3. 否则在第一个空着的推导 / 备选 ID 上新建。

    备选 ID 的存在理由：译前把任务改成另一种语言后，它仍占着原语言推导出的
    ID。不核对就会"按英文重新导入，打开的却是阿拉伯语任务"；核对后原 ID 被
    占，又需要一个确定的新位置——下次同样导入还得落回同一个任务。
    """
    first_free = None
    alternate = 0
    while True:
        job_id = _task_id_digest(document_id, context, alternate)
        state = load_job_state(job_id)
        if state is None:
            first_free = first_free or job_id
        elif task_matches_context(state, context):
            return job_id
        alternate += 1
        if alternate > _TASK_ID_ALTERNATES and first_free:
            break
    if legacy_id and legacy_id != first_free:
        legacy_state = load_job_state(legacy_id)
        if legacy_state is not None and task_context_of(legacy_state) == context:
            return legacy_id
    return first_free


def resolve_task_id(file_bytes, *, project_id=None, target_lang=None,
                    source_lang=None):
    """这份文档在**这个本地化上下文**下应当打开的任务 ID。

    三条规则，顺序即优先级（见 `resolve_scoped_task_id`）：

    1. 按上下文推导出的任务存在、且它记录的上下文**仍然**一致 -> 续做它
       （"同一个文件、同一个项目、同一种目标语言"就是同一个任务，重传即续传）；
    2. 否则，若历史版本留下的、以**内容哈希**命名的旧任务存在，且它记录的
       项目 / 目标语言与请求的上下文**可证明一致** -> 沿用它（旧任务不因
       这次修复而失联）；
    3. 否则 -> 用推导出的新 ID 建一个独立任务。

    规则 2 里的"可证明一致"是关键：旧任务没有目标语言记录时**不会**被认领，
    宁可让用户重建一个任务，也不把另一种语言的旧任务当成这个活。
    """
    document_id = file_job_id(file_bytes)
    return resolve_scoped_task_id(
        document_id, task_context(project_id, target_lang, source_lang),
        legacy_id=document_id)


def resolve_job_id(job_ref):
    """根据任务 ID 或短哈希/短编码解析出确切已存在的 job_id。

    - 精确匹配：磁盘存在该任务且能成功加载状态 -> 直接返回；
    - 短哈希前缀匹配：长度 >= 4，大小写无关匹配本地任务目录；
      若有匹配且状态有效，按最近修改时间返回最匹配的合法任务 ID；
    - 未找到返回 None。
    """
    token = str(job_ref or "").strip()
    if not token:
        return None
    if load_job_state(token) is not None:
        return token
    if len(token) >= 4 and OUTPUT_DIR.is_dir():
        token_lower = token.casefold()
        matches = []
        for d in sorted(OUTPUT_DIR.iterdir(),
                        key=lambda p: p.stat().st_mtime if p.is_dir() else 0,
                        reverse=True):
            if d.is_dir() and d.name.casefold().startswith(token_lower):
                if load_job_state(d.name) is not None:
                    matches.append(d.name)
        if matches:
            return matches[0]
    return None


def save_source(job_id, file_bytes):
    """留存源文件，刷新页面后即使不重新上传也能继续（如重做阶段一）。

    **原子写入**：`write_bytes` 会先截断再写，而读取方（另一个 worker、启动前的
    `load_source`、OCR 阶段）可能正好落在截断与写入之间，读到 0 字节的"空源文件"
    ——随后 `fitz.open(stream=b"")` 只会报 "Cannot open empty stream"，把一次并发
    读写变成一次无法解释的提取失败（实测出现过）。临时文件 + `replace` 让读者要么
    看到旧内容、要么看到完整新内容。
    """
    d = job_dir(job_id)
    d.mkdir(parents=True, exist_ok=True)
    target = d / "source.bin"
    payload = bytes(file_bytes or b"")
    temp = d / f".source.bin.{uuid.uuid4().hex}.tmp"
    temp.write_bytes(payload)
    _atomic_file.replace_file(temp, target)


def load_source(job_id):
    return _atomic_file.read_shared_bytes_or_none(job_dir(job_id) / "source.bin")


@_serialized_job_mutation
def ensure_source_outline(job_id, state=None):
    """#28：开始翻译前把本地原文结构（#27）的解析结果落进任务状态。

    幂等且只往前走：任务已开始（范围树来自工作列表）、或已有大纲时原样返回。
    源文件不在盘上、格式读不出结构时同样原样返回——范围接口随后如实报
    ``available=False``，绝不猜结构。只有真正解析出结构这一次才写盘。
    """
    # 重新读取锁内真值；对话框传入的快照可能早于一次后台状态更新。
    state = load_job_state(job_id)
    if not isinstance(state, dict):
        return state
    if state.get("paras") or state.get("pairs") or state.get("p1_done"):
        return state
    outline = state.get("source_outline")
    if isinstance(outline, dict) and outline.get("nodes"):
        return state
    data = load_source(job_id)
    if not data:
        return state
    from folith import outline_anchor
    from folith.source_outline import parse_source_outline
    parsed = parse_source_outline(str(state.get("filename") or ""), data)
    if not parsed.get("nodes"):
        return state
    outline_anchor.store_outline(job_id, parsed, data=data)
    state["source_outline"] = parsed
    save_job_state(job_id, state)
    return state


@_serialized_job_mutation
def save_report_template(job_id, filename, template_bytes):
    """Parse and persist the uploaded DOCX template before academic stages run."""
    from folith import report_template

    raw = _bytes(template_bytes)
    contract = report_template.parse_docx_template(filename, raw)
    directory = job_dir(job_id)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "report-template.docx").write_bytes(raw)
    (directory / "template-contract.json").write_text(
        json.dumps(contract, ensure_ascii=False, indent=2), encoding="utf-8")
    state = load_job_state(job_id)
    if state is not None:
        identity = contract.get("template_identity") or {}
        state["report_template"] = {
            "filename": identity.get("filename"),
            "template_id": identity.get("template_id"),
            "template_hash": identity.get("sha256"),
            "schema_version": contract.get("schema_version"),
            "status": "parsed",
        }
        state["report_template_contract"] = contract
        settings = dict(state.get("research_settings") or {})
        settings["report_template_contract"] = contract
        state["research_settings"] = settings
        save_job_state(job_id, state)
    return contract


@_serialized_job_mutation
def clear_report_template(job_id):
    """Remove the saved report template and its contract from a task."""
    directory = job_dir(job_id)
    for name in ("report-template.docx", "template-contract.json"):
        path = directory / name
        if path.is_file():
            path.unlink()
    state = load_job_state(job_id)
    if state is not None:
        state["report_template"] = None
        state["report_template_contract"] = None
        settings = dict(state.get("research_settings") or {})
        settings.pop("report_template_contract", None)
        settings.pop("template_contract", None)
        state["research_settings"] = settings
        save_job_state(job_id, state)
    return state


def load_report_template(job_id):
    """Load the persisted DOCX bytes and canonical contract, if configured."""
    from folith import report_template

    directory = job_dir(job_id)
    docx_path = directory / "report-template.docx"
    contract_path = directory / "template-contract.json"
    # Most tasks have no template; the workbench asks on every refresh, and
    # loading the state is a full copy of it (#75).
    if not docx_path.is_file():
        return None
    state = load_job_state(job_id)
    contract = None
    if contract_path.is_file():
        try:
            value = json.loads(contract_path.read_text(encoding="utf-8"))
            contract = value if isinstance(value, dict) else None
        except (OSError, ValueError):
            contract = None
    if contract is None and state:
        contract = state.get("report_template_contract") or \
            (state.get("research_settings") or {}).get("report_template_contract")
    if not contract:
        return None
    raw = docx_path.read_bytes()
    return {
        "bytes": raw,
        "contract": contract,
        "metadata": state.get("report_template") if state else None,
        "summary": report_template.contract_summary(contract),
    }


def _bytes(value):
    return value.getvalue() if hasattr(value, "getvalue") else bytes(value)


@_serialized_job_mutation
def report_docx_bytes(job_id, state=None, frozen_assets=None):
    """Render the structured report with its template, or use the legacy fallback."""
    if frozen_assets and frozen_assets.get("stage3_report.docx"):
        return frozen_assets["stage3_report.docx"]
    state = state or load_job_state(job_id) or {}
    _check_snapshot_revision(job_id, state)
    report = state.get("p3_md")
    if not report:
        return None
    template = load_report_template(job_id)
    if template:
        from folith import academic_evidence, academic_writer, compliance
        from folith import final_docx, report_template
        artifact = load_academic_artifact(job_id, "report")
        report_record = academic_writer.artifact_record(state, "report")
        if isinstance((state.get("academic_state") or {}).get("artifacts", {}).get(
                "report"), dict) and report_record.get("status") != "valid":
            return None
        if not artifact:
            raise report_template.TemplateParseError(
                "模板化报告缺少结构化 report artifact，请重新生成报告。")
        if artifact.get("report_status") not in {
                "generated", "review_required", "literature_required"} or artifact.get(
                "template_compliance") not in {"pass", "pass_with_warnings"}:
            return None
        rendered = _bytes(report_template.render_report_docx(
            artifact, template["bytes"], template["contract"]))
        source_docx_hash = _rendered_qa.sha256(rendered)
        previous_docx = academic_writer.artifact_record(
            state, "final_docx_validation")
        previous_qa = _finalization.normalize_final_qa(state.get("final_qa"))
        previous_docx_hash = str(
            previous_docx.get("source_docx_hash") or
            previous_qa.get("source_docx_hash") or "")
        if (previous_docx_hash and previous_docx_hash != source_docx_hash) or (
                isinstance(previous_docx, dict) and previous_docx and (
                    previous_qa.get("author_visual_review") == "CONFIRMED" or
                    previous_qa.get("word_final_review") == "CONFIRMED")):
            academic_writer.propagate_artifact_staleness(
                state, input_artifact_ids=["final_docx_validation"])
            _reset_final_qa(state, "DOCX bytes changed; render and human reviews reset")
        final_validation = final_docx.validate_final_docx(rendered, artifact)
        final_validation.update({
            "source_docx_hash": source_docx_hash,
            "report_content_hash": (state.get("academic_state") or {}).get(
                "artifacts", {}).get("report", {}).get("content_hash") or
                artifact.get("content_hash"),
            "layout_facts": compliance.inspect_docx_layout(rendered),
        })
        final_validation["content_hash"] = academic_evidence.stable_hash({
            key: value for key, value in final_validation.items()
            if key != "content_hash"
        })
        final_validation_dep = academic_evidence.stable_hash({
            "report": (state.get("academic_state") or {}).get("artifacts", {}).get(
                "report", {}).get("content_hash") or artifact.get("content_hash"),
            "template": template.get("contract", {}).get("template_identity") or
            template.get("contract", {}).get("template_hash"),
            "version": final_docx.SCHEMA_VERSION,
        })
        academic_writer._save_artifact(
            state, job_dir(job_id), "final_docx_validation", final_validation,
            final_validation_dep, final_docx.SCHEMA_VERSION,
            input_artifact_ids=["report"],
            status="valid" if final_validation.get("status") != "fail" else "failed")
        qa = _finalization.normalize_final_qa(state.get("final_qa"))
        qa.update({
            "structural_qa": "FAIL" if final_validation.get("status") == "fail"
            else "PASS",
            "source_docx_hash": source_docx_hash,
            "updated_at": _finalization.now_iso(),
        })
        state["final_qa"] = qa
        save_compliance_record(job_id, state)
        generate_report_qa(job_id, state, save_file=True)
        save_job_state(job_id, state)
        if final_validation.get("status") == "fail":
            return None
        return rendered
    if state.get("report_status") in {
            "incomplete", "failed_template_validation", "review_required"}:
        return None
    from folith import academic_writer
    if isinstance((state.get("academic_state") or {}).get("artifacts", {}).get(
            "report"), dict) and academic_writer.artifact_record(
                state, "report").get("status") != "valid":
        return None
    return _bytes(markdown_to_word(report, state.get("theory") or ""))



def _original_format_docx_notes(report):
    """Content the write-back kept but did not translate, in plain words.

    Preserved objects (text boxes, comments, formulas, ...) and units that had
    no translation are shown in the delivery manifest and freeze notice rather
    than left for the user to discover in Word.
    """
    notes = []
    for item in report.get("preserved") or []:
        if item.get("kind") in ("textbox", "comment", "formula"):
            notes.append(_delivery_notes.note(
                _delivery_notes.ORIGINAL_FORMAT_DOCX_PRESERVED,
                count=int(item.get("count") or 0),
                kind=str(item.get("kind") or "")))
    untranslated = report.get("untranslated_units") or []
    if untranslated:
        notes.append(_delivery_notes.note(
            _delivery_notes.ORIGINAL_FORMAT_DOCX_UNTRANSLATED,
            count=len(untranslated)))
    for item in report.get("rejected") or []:
        notes.append(_delivery_notes.note(
            _delivery_notes.ORIGINAL_FORMAT_DOCX_REJECTED,
            kind=str(item.get("kind") or "")))
    return notes


def _delivery_asset_bundle(job_id, state, target_lang, provider, model):
    """Build the configured delivery set used by both preview and snapshots."""
    from folith import assets as _assets, verbatim_blocks as _verbatim
    from folith import report_evidence as _report_evidence

    renderer_notes: list = []
    original_layout = None
    validation = validate_delivery_translation_state(state)
    _record_delivery_validation_findings(state, validation)
    blocking_issues = [
        issue for issue in validation.get("issues") or []
        if issue.get("severity") == "blocking"
        and not _delivery.is_untranslated_target_blocker(state, issue)
    ]
    blocking_findings = [
        finding for finding in validation.get("blocking_findings") or []
        if finding.get("severity") == "blocking"
        and not _delivery.is_untranslated_target_blocker(state, finding)
    ]
    if blocking_issues or blocking_findings:
        save_job_state(job_id, state)
        blockers = [issue.get("message", "目标文本未通过交付检查")
                    for issue in blocking_issues]
        blockers.extend(finding.get("summary") or finding.get("reason")
                        or "目标文本未通过交付检查"
                        for finding in blocking_findings)
        reasons = "；".join(dict.fromkeys(blockers))
        raise RuntimeError(
            "交付被 Translation Target Invariant 阻止"
            + (f"：{reasons}" if reasons else "")
        )

    source = load_source(job_id)
    snapshot_state = dict(state)
    if source is not None:
        snapshot_state["_source_bin"] = source
    filename = state.get("filename", "")
    configured = state.get("delivery_config")
    if isinstance(configured, dict) and configured:
        config = normalize_delivery_config(
            configured, enable_report=state.get("report_enabled", False),
            enable_annotate=state.get("enable_annotate", False))
        bundle = {}
        pairs = _verbatim.delivery_pairs(state)
        glossary = state.get("glossary") or []
        # Requested artifacts that cannot exist for this source.  Initialised
        # outside the translation branch because the delivery manifest is built
        # for a job without completed translations as well.
        skipped_assets: Dict[str, str] = {}
        if state.get("source_cleanup_done"):
            bundle["source_cleanup.json"] = (
                json.dumps(state.get("source_cleanup") or {},
                           ensure_ascii=False, indent=2) + "\n"
            ).encode("utf-8")
        if state.get("p2_done") and pairs:
            if config["deliver_plain_docx"]:
                from folith.engine.document_export import build_translation_docx
                docx_state = dict(state, target_lang=state.get("target_lang") or target_lang)
                roundtrip_requested = bool(
                    docx_state.get("docx_roundtrip")
                    or config.get("deliver_roundtrip_docx")
                    or config.get("roundtrip_docx")
                )
                docx_bytes, docx_report = build_translation_docx(
                    docx_state, source, roundtrip=roundtrip_requested
                )
                bundle["translation.docx"] = _bytes(docx_bytes)
                bundle["docx_export_report.json"] = (
                    json.dumps(docx_report, ensure_ascii=False, indent=2) + "\n"
                ).encode("utf-8")
            if config.get("deliver_original_docx"):
                # Original-format DOCX (Contract v1): the source package is the
                # write-back base.  Failure is surfaced with its reason, never
                # replaced by the rebuilt translation.docx.
                if not original_format_docx_applicable(filename, source):
                    skipped_assets["original_format.docx"] = (
                        "original-format DOCX requires a DOCX source")
                else:
                    from folith.docx_roundtrip import append_delivery_assets as _append_original_docx
                    _append_original_docx(
                        bundle, skipped_assets, renderer_notes, state, source,
                        _original_format_docx_notes)
            if config["deliver_bilingual_docx"]:
                bundle["bilingual.docx"] = _bytes(pairs_to_word(
                    pairs, source_lang=state.get("source_lang"),
                    target_lang=state.get("target_lang") or target_lang,
                    state=state))
            if config["deliver_pdf"]:
                bundle["translation.pdf"] = translations_to_pdf(
                    pairs, target_lang=state.get("target_lang") or target_lang)
            if config["deliver_original_pdf"]:
                # The original-layout PDF keeps the source document's page
                # geometry and carries the translated text in place.  It only
                # exists for a PDF source; a failure on a real PDF is surfaced,
                # never silently replaced by the reflow PDF.
                if not _is_pdf_source(filename, source):
                    skipped_assets["original_layout.pdf"] = (
                        "original-layout rendering requires a PDF source")
                else:
                    from folith import pdfrender as _pdfrender
                    cache_dir = job_dir(job_id) / "original_pdf_cache"
                    try:
                        rendered = _pdfrender.render_original_layout(
                            job_id, state, source, page_cache_dir=cache_dir)
                    except Exception as exc:
                        # Re-reading failed pages can change the paragraph map;
                        # keep the rest of the delivery and record the skipped
                        # asset instead of failing the whole freeze.
                        skipped_assets["original_layout.pdf"] = (
                            "original-layout PDF unavailable after the source "
                            f"mapping changed: {type(exc).__name__}: {exc}")
                    else:
                        original_layout = _pdfrender.delivery_summary(rendered.report)
                        renderer_notes.extend(original_layout["notes"])
                        if original_layout["deliverable"]:
                            bundle["original_layout.pdf"] = rendered.data
                            bundle["original_layout_report.json"] = (
                                json.dumps({k: v for k, v in rendered.report.items()
                                            if not str(k).startswith("_")},
                                           ensure_ascii=False, indent=2) + "\n"
                            ).encode("utf-8")
                        else:
                            skipped_assets["original_layout.pdf"] = \
                                original_layout["reason"]
            if config["deliver_epub"] or config["deliver_bilingual_epub"]:
                from folith.engine.document_export import append_epub_delivery_assets
                append_epub_delivery_assets(
                    bundle, skipped_assets, config, state, source, job_id=job_id)
            if config["enable_annotate"]:
                bundle["annotated_bilingual.docx"] = _bytes(pairs_to_word(
                    pairs, annotations=state.get("annotations"),
                    colors=ANNOTATION_COLORS, source_lang=state.get("source_lang"),
                    target_lang=state.get("target_lang") or target_lang,
                    state=state))
            if config["deliver_terms_xlsx"]:
                bundle["terms.xlsx"] = _bytes(glossary_to_excel(
                    glossary, state.get("auto_terms")))
            if config["deliver_tbx"]:
                bundle["terms.tbx"] = _assets.build_tbx(glossary, *_assets.asset_languages(state, target_lang))
            if config["deliver_tmx"]:
                bundle["memory.tmx"] = _assets.build_tmx(state, *_assets.asset_languages(state, target_lang), job_id=job_id)
            if config["deliver_jsonl"]:
                bundle["bilingual.jsonl"] = _assets.build_jsonl(
                    state, job_id=job_id).encode("utf-8")
            if config["deliver_evidence"]:
                bundle["segment_evidence.jsonl"] = \
                    _report_evidence.export_segment_evidence_jsonl(
                        state, job_id).encode("utf-8")
            if config["deliver_review_report"]:
                bundle["review_report.md"] = findings_report_md(state).encode("utf-8")
        # 被排除的内容不进译文文档，但必须在交付包里留下痕迹：否则"我排除了
        # 12 段"会变成一次静默删除，用户在交付物上再也看不到它。
        excluded_manifest = excluded_segments_manifest(state)
        if excluded_manifest["count"] or excluded_manifest.get("verbatim_blocks"):
            bundle["excluded_segments.md"] = _excluded_segments_md(
                excluded_manifest).encode("utf-8")
            bundle["excluded_segments.json"] = (
                json.dumps(excluded_manifest, ensure_ascii=False, indent=2)
                + "\n").encode("utf-8")
        if config["deliver_cases"]:
            selected_cases = load_academic_artifact(job_id, "selected_cases")
            if selected_cases:
                bundle["selected_cases.json"] = (
                    json.dumps(selected_cases, ensure_ascii=False, indent=2) + "\n"
                ).encode("utf-8")
        if config["deliver_academic_workspace"]:
            workspace = _academic_workspace_archive(job_id)
            if workspace:
                bundle["academic_workspace.zip"] = workspace
        if config["enable_report"] and state.get("p3_md"):
            report_docx = report_docx_bytes(job_id, state)
            if report_docx is not None:
                bundle["report.docx"] = report_docx
            bundle["report.md"] = state["p3_md"].encode("utf-8")
        generated_assets = sorted([*bundle, "delivery_manifest.json"])
        manifest = _assets.build_delivery_manifest(
            snapshot_state, job_id, target_lang, provider, model,
            generated_assets=generated_assets, source_filename=filename,
            translator_config=state.get("translator_config"),
            reviewer_config=state.get("reviewer_config"),
            skipped_assets=skipped_assets, renderer_notes=renderer_notes,
            original_layout=original_layout)
        bundle["delivery_manifest.json"] = (
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        return bundle

    # Existing jobs without a saved selection retain their historical bundle.
    bundle = {}
    if state.get("p1_done") and state.get("paras"):
        # ``paras`` is the sentence-sized CAT contract; the stage-1 source
        # artifact should retain the recovered paragraph layout when available.
        cleaned_source = state.get("source_paragraphs") or state.get("paras")
        bundle["stage1_cleaned.docx"] = _bytes(paragraphs_to_word(
            cleaned_source, source_lang=state.get("source_lang")))
    if state.get("source_cleanup_done"):
        bundle["source_cleanup.json"] = (
            json.dumps(state.get("source_cleanup") or {},
                       ensure_ascii=False, indent=2) + "\n"
        ).encode("utf-8")
    if state.get("auto_terms"):
        bundle["auto_terms.xlsx"] = _bytes(dict_to_excel(state["auto_terms"]))
    if state.get("p2_done") and state.get("pairs"):
        bundle["stage2_bilingual.docx"] = _bytes(pairs_to_word(
            _verbatim.delivery_pairs(state), annotations=state.get("annotations"), colors=ANNOTATION_COLORS,
            source_lang=state.get("source_lang"), target_lang=state.get("target_lang") or target_lang,
            state=state))
    if state.get("p3_md"):
        report_docx = report_docx_bytes(job_id, state)
        if report_docx is not None:
            bundle["stage3_report.docx"] = report_docx
    bundle.update(_assets.export_all(
        snapshot_state, job_id, target_lang, provider, model,
        source_filename=filename, source_bin=source))
    # 旧任务没有保存过 delivery_config，但排除段仍然必须在交付包中
    # 留下可追溯清单；否则历史任务会把排除误表现成静默删除。
    excluded_manifest = excluded_segments_manifest(state)
    if excluded_manifest["count"] or excluded_manifest.get("verbatim_blocks"):
        bundle["excluded_segments.md"] = _excluded_segments_md(
            excluded_manifest).encode("utf-8")
        bundle["excluded_segments.json"] = (
            json.dumps(excluded_manifest, ensure_ascii=False, indent=2)
            + "\n").encode("utf-8")
    if state.get("p2_done"):
        bundle["segment_evidence.jsonl"] = _report_evidence.export_segment_evidence_jsonl(
            state, job_id).encode("utf-8")
        if state.get("findings"):
            bundle["review_report.md"] = findings_report_md(state).encode("utf-8")
    manifest = _assets.build_delivery_manifest(
        snapshot_state, job_id, target_lang, provider, model,
        generated_assets=sorted(bundle), source_filename=filename,
        translator_config=state.get("translator_config"),
        reviewer_config=state.get("reviewer_config"))
    bundle["delivery_manifest.json"] = (
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    return bundle



@_serialized_job_mutation
def build_delivery_assets(job_id, state=None, target_lang="", provider="", model=""):
    state = state or load_job_state(job_id) or {}
    _check_snapshot_revision(job_id, state)
    with _delivery_timing(job_id, state, "delivery_assets"):
        return _delivery_asset_bundle(
            job_id, state, target_lang or state.get("target_lang") or "",
            provider or state.get("provider") or "",
            model or state.get("model") or "")


def _reset_source_dependent_state(state, *, job_id=None):
    """Invalidate artifacts derived from source paragraphs after cleanup.

    ``job_id`` also drops the persisted outline *mapping*: the source bytes did
    not change, so the parsed outline stays valid, but every cached node
    position describes the previous segmentation (#186/#204).  The in-state
    outline is stale for the same reason and is removed with it.
    """
    if job_id:
        from folith import outline_anchor as _outline_anchor
        _outline_anchor.invalidate_mapping(job_id)
    state.pop("source_outline", None)
    state.update({
        "profile_done": False,
        "document_profile": None,
        "profile_warnings": [],
        "semantic_units": [],
        "section_digests": [],
        "document_synopsis": None,
        "understanding_done": False,
        "understanding_warnings": [],
        "context_packet_log": [],
        "llm_usage": _usage.empty_usage(),
        "knowledge_feedback_policy": {},
        "targeted_final_review": {
            "status": "not_run", "segment_ids": [],
            "reviewed_segment_ids": [], "failed_segment_ids": [],
        },
        "knowledge_candidates": [],
        "translation_continuity": [],
        "knowledge_events": [],
        "confirmed_style_rules": [],
        "knowledge_feedback_failures": 0,
        "entity_registry": [],
        # Issue #95：术语变体聚类的人工决策；证据留在 entity_registry。
        "terminology_variant_decisions": {},
        # Issue #96：概念级术语决策卡（首选译名 + 上下文例外 + keep_variants）。
        "concept_decisions": {},
        "translation_failures": [],
        "review_evidence": [],
        "repair_overlays": [],
        "auto_term_entries": [],
        "auto_terms": {},
        "glossary": [],
        "glossary_draft": [],
        "glossary_frozen": None,
        "glossary_versions": [],
        "glossary_injection_log": [],
        "pairs": [],
        # Structural snapshots belong to the previous source, even if the
        # re-extraction happens to produce the same paragraph count.
        "segment_structure_history": [],
        "segment_structure_undo_log": [],
        "excluded_segments": [],
        "findings": [],
        "has_blocking": False,
        "review_stats": {
            "reviewed_segments": 0, "batches_reviewed": 0,
            "batches_skipped_low_risk": 0, "skipped_segments": 0,
            "blocking": 0, "actionable": 0,
            "informational": 0, "review_failed": 0,
        },
        "p2_done": False,
        "p3_done": False,
        "p3_md": "",
        "p3_sections": [],
        "annotations": {},
        "annotations_done": False,
        "annotations_done_offset": 0,
        "annotation_batches": {},
        "annotations_failed_batches": 0,
        "batch_plan": {},
        "delivery_status": "draft",
        "delivery_approved_by_human": False,
        "delivery_approval": None,
        "delivery_validation": {},
        "delivery_snapshots": [],
        "latest_delivery_snapshot_version": None,
        "exported_assets": [],
        "translation_truth": {
            "authority": "CURRENT_TRANSLATION",
            "version": 0,
            "last_changed_at": None,
            "last_change": None,
        },
        "source_quality_gate": {},
        "source_quality_auto_exclusions": [],
    })


def rescan_pdf_source(job_id, *, filename=None, provider, api_key, model,
                      base_url=None, on_status=None, max_batch_chars=None,
                      max_batch_items=None, parallelism=None, ocr_workers=None,
                      ocr_queue_size=None, confidence_threshold=None,
                      max_retries=None, request_interval_seconds=None,
                      segmentation_mode=None, ocr_language=None, ocr_dpi=None,
                      ocr_psm=None, ocr_quality=None, ocr_mode=None, ocr_backend=None,
                      ocr_paddle_model=None, ocr_online=None,
                      _allow_active=False):
    """Re-extract and LLM-clean a saved PDF without running later stages.

    This is the explicit "重新从 PDF 扫一遍" operation.  It deliberately
    invalidates every artifact derived from the previous source text, including
    partial translation pairs, so the next resume cannot pair old translations
    with newly merged or corrected source paragraphs.

    ``ocr_language`` may change the OCR language for the rescan.  Because the
    OCR checkpoint identity and the cleanup fingerprint both include the
    language, the old pages are never reused, and every source-derived artifact
    is reset below.
    """
    if not str(job_id or "").strip():
        raise ValueError("缺少任务 ID")
    if not _allow_active and (is_job_worker_alive(job_id)
                             or _job_execution_alive(job_id)
                             or job_is_active(job_id)):
        raise RuntimeError("任务正在运行，无法重新扫描原文")
    state = load_job_state(job_id)
    if state is None:
        raise ValueError(f"找不到任务 {job_id}")
    resolved_filename = str(filename or state.get("filename") or "")
    if not resolved_filename.lower().endswith(".pdf"):
        raise ValueError("原文重新扫描只支持 PDF 任务")
    source = load_source(job_id)
    if source is None:
        raise ValueError("任务没有已保存的 PDF 源文件，请重新上传后再试")

    previous_pairs = len(state.get("pairs") or [])
    previous_paragraphs = len(state.get("paras") or [])
    old_base_url = getattr(_LLM_CTX, "base_url", None)
    effective_cleanup_base_url = base_url if base_url is not None else old_base_url
    saved_config = state.get("pipeline_config") or {}
    effective_ocr_language, effective_ocr_dpi, effective_ocr_psm, \
        effective_ocr_quality, resolved_ocr = _effective_ocr_config(
            ocr_language, ocr_dpi, ocr_psm, saved_config, ocr_quality)
    previous_ocr_language = str(saved_config.get("ocr_language") or "")
    ocr_language_changed = (
        str(effective_ocr_language or "") != previous_ocr_language)
    effective_ocr_backend, effective_paddle_model, effective_online_descriptor, \
        effective_online_config = _effective_ocr_source(
            ocr_backend, saved_config, ocr_paddle_model=ocr_paddle_model,
            ocr_online=ocr_online)
    previous_ocr_backend = _ocr_backends.normalize_backend(
        saved_config.get("ocr_backend", "tesseract"))
    previous_paddle_model = str(saved_config.get("ocr_paddle_model") or "official")
    # A different online target/model/prompt/parameter set is a different OCR
    # configuration even though the source name ("online") is unchanged.
    previous_online_descriptor = saved_config.get("ocr_online") \
        if isinstance(saved_config.get("ocr_online"), dict) else {}
    previous_online_key = str(previous_online_descriptor.get("cache_options") or "")
    effective_online_key = str((effective_online_descriptor or {}).get("cache_options") or "")
    ocr_source_changed = (effective_ocr_backend != previous_ocr_backend
                          or effective_paddle_model != previous_paddle_model
                          or effective_online_key != previous_online_key)
    effective_ocr_mode = normalize_ocr_mode(
        ocr_mode if ocr_mode is not None else saved_config.get("ocr_mode"))
    previous_ocr_mode = normalize_ocr_mode(saved_config.get("ocr_mode"))
    ocr_mode_changed = effective_ocr_mode != previous_ocr_mode
    effective_parallelism = _runtime_int_option(
        parallelism, saved_config.get("source_cleanup_concurrency"),
        "FOLIOTHREAD_LLM_CLEANUP_CONCURRENCY",
        _source_cleanup.DEFAULT_PARALLELISM, maximum=16)
    effective_ocr_workers = _runtime_int_option(
        ocr_workers, saved_config.get("ocr_workers"), "FOLIOTHREAD_OCR_WORKERS",
        OCR_WORKERS_DEFAULT, maximum=8)
    effective_ocr_queue_size = _runtime_int_option(
        ocr_queue_size, saved_config.get("ocr_queue_size"),
        "FOLIOTHREAD_OCR_QUEUE_SIZE", effective_ocr_workers * 2, maximum=32)
    effective_confidence_threshold = _runtime_float_option(
        confidence_threshold, saved_config.get("source_cleanup_confidence_threshold"),
        "FOLIOTHREAD_OCR_CONFIDENCE_THRESHOLD",
        OCR_CONFIDENCE_THRESHOLD_DEFAULT, maximum=100.0)
    effective_max_retries = _runtime_int_option(
        max_retries, saved_config.get("source_cleanup_max_retries"),
        "FOLIOTHREAD_LLM_CLEANUP_MAX_RETRIES",
        _source_cleanup.DEFAULT_MAX_RETRIES, minimum=0, maximum=6)
    effective_request_interval = _runtime_float_option(
        request_interval_seconds, saved_config.get("source_cleanup_request_interval"),
        "FOLIOTHREAD_LLM_CLEANUP_REQUEST_INTERVAL", 0.0, maximum=60.0)
    active_run = trace.start_run_for_state(
        job_id, state, file_bytes=source, filename=filename or resolved_filename,
        output_dir=job_dir(job_id))
    profiler = PipelineProfiler(
        job_dir(job_id) / "performance.json", run_id=active_run.run_id
    )

    def report(label):
        if on_status:
            on_status(label)
        # A direct invocation has no worker thread, so mirror the same durable
        # progress surface that the normal worker provides.
        _runtime_status_callback(job_id, state, label)

    update_runtime_state(
        job_id, on_timeout="raise", status="running", phase="source_cleanup",
        stage="document_processing", stage_id="document_processing",
        operation="source_cleanup", operation_id="source_cleanup",
        operation_label="重新扫描 PDF 原文", phase_label="正在扫描并纠错原文",
        cancel_requested=False, error=None, progress=True,
        event="开始重新扫描 PDF 原文", event_name="source_rescan_started",
        event_visibility="user", event_category="progress")
    set_llm_base_url(effective_cleanup_base_url)
    try:
        report("【阶段一】重新从 PDF 提取原文…")
        raw_paragraphs, extraction_warnings, extraction_report = \
            extract_document_paragraphs_with_report(
                resolved_filename, source, ocr_max_pages=None, on_progress=report,
                profiler=profiler, checkpoint_dir=job_dir(job_id),
                ocr_workers=effective_ocr_workers,
                ocr_queue_size=effective_ocr_queue_size,
                cancel_check=lambda: _runtime_cancel_requested(job_id),
                profile_cache_dir=ocr_profile_cache_dir(source),
                ocr_language=effective_ocr_language,
                ocr_dpi=effective_ocr_dpi,
                ocr_psm=effective_ocr_psm,
                ocr_mode=effective_ocr_mode,
                ocr_backend=effective_ocr_backend,
                ocr_paddle_model=effective_paddle_model,
                ocr_online_config=effective_online_config,
                source_language=(state.get("source_lang")
                                 or (resolved_ocr.label if resolved_ocr else "")))
        if not raw_paragraphs:
            detail = (extraction_failure_detail(extraction_warnings)
                      if extraction_warnings else _NO_TEXT_REASON)
            raise ValueError(f"未提取到有效文本：{detail}")

        report("【阶段一】使用最新纠错功能整理 OCR 错字与断行…")
        inherited_job_id = getattr(_RUNTIME_CTX, "job_id", None)
        inherited_reasoning = getattr(_LLM_CTX, "reasoning_effort", None)

        def cleanup_call(provider_name, api_key_value, model_name,
                         system_prompt, user_prompt, **kwargs):
            if inherited_job_id:
                _RUNTIME_CTX.job_id = inherited_job_id
            inherited_kwargs = {}
            if effective_cleanup_base_url:
                inherited_kwargs["base_url"] = effective_cleanup_base_url
            if inherited_reasoning:
                inherited_kwargs["reasoning_effort"] = inherited_reasoning
            return call_llm(
                provider_name, api_key_value, model_name, system_prompt,
                user_prompt, **inherited_kwargs, **kwargs)
        if extraction_report.get("semantic_source") == "vlm":
            cleaned, cleanup_meta, cleanup_warnings = raw_paragraphs, {
                "status":"skipped", "reason":"vlm_semantics_no_ocr_repair"}, []
        else:
            cleaned, cleanup_meta, cleanup_warnings = cleanup_source_paragraphs(
                raw_paragraphs, provider, api_key, model, call_llm_fn=cleanup_call,
                **_cleanup_constraints(extraction_report, len(raw_paragraphs)),
                native_text_layer=extraction_report.get("semantic_source") in {"native_pdf", "mixed"},
                on_progress=report, max_batch_chars=max_batch_chars,
                max_batch_items=max_batch_items, parallelism=effective_parallelism,
                confidence_by_index=((extraction_report.get("ocr") or {}).get(
                    "paragraph_confidences") if isinstance(extraction_report, dict) else None),
                confidence_threshold=effective_confidence_threshold,
                checkpoint_dir=job_dir(job_id),
                cancel_check=lambda: _runtime_cancel_requested(job_id),
                max_retries=effective_max_retries,
                request_interval_seconds=effective_request_interval,
                profiler=profiler,
                ocr_language=effective_ocr_language or "",
                source_language=(resolved_ocr.label if resolved_ocr else ""),
                text_direction=(resolved_ocr.direction if resolved_ocr else ""),
                ocr_engine_code=(resolved_ocr.engine_code if resolved_ocr else ""),
                    ocr_backend=((extraction_report.get("ocr") or {}).get("actual_engine") or effective_ocr_backend))
        state["extraction_report"] = extraction_report
        cleanup_meta = dict(cleanup_meta or {})
        segments, segmentation_meta = _apply_source_segmentation(
            state, cleaned, mode=segmentation_mode, cleanup_meta=cleanup_meta)
        cleanup_meta.update({
            "forced_rescan": True,
            "previous_pair_count": previous_pairs,
            "previous_paragraph_count": previous_paragraphs,
            "extraction_warning_count": len(extraction_warnings),
            "parallelism": effective_parallelism,
            "confidence_threshold": effective_confidence_threshold,
            "ocr_workers": effective_ocr_workers,
            "ocr_queue_size": effective_ocr_queue_size,
            "ocr_language": effective_ocr_language or "",
            "ocr_language_engine_code": (
                resolved_ocr.engine_code if resolved_ocr else ""),
            "ocr_language_label": resolved_ocr.label if resolved_ocr else "",
            "ocr_text_direction": resolved_ocr.direction if resolved_ocr else "",
            "ocr_dpi": effective_ocr_dpi,
            "ocr_psm": effective_ocr_psm,
            "ocr_quality": effective_ocr_quality,
            "ocr_language_changed": ocr_language_changed,
            "previous_ocr_language": previous_ocr_language,
            "ocr_mode": effective_ocr_mode,
            "ocr_mode_changed": ocr_mode_changed,
            "previous_ocr_mode": previous_ocr_mode,
            "ocr_source": effective_ocr_backend,
            "ocr_source_changed": ocr_source_changed,
            "previous_ocr_source": previous_ocr_backend,
            "ocr_paddle_model": effective_paddle_model,
            "previous_ocr_paddle_model": previous_paddle_model,
            "ocr_online": effective_online_descriptor or {},
            "previous_ocr_online": previous_online_descriptor,
            "ocr_actual_engine": (extraction_report or {}).get("ocr", {}).get("actual_engine"),
            "ocr_actual_model": (extraction_report or {}).get("ocr", {}).get("model"),
            "ocr_trigger": (extraction_report or {}).get("ocr_trigger"),
            "pdf_text_layer_quality": (extraction_report or {}).get(
                "pdf_text_layer_quality"),
            "max_batch_chars": max_batch_chars,
            "max_batch_items": max_batch_items,
            "paragraph_count": len(cleaned),
            "segment_count": len(segments),
        })

        warnings = state.setdefault("warnings", [])
        for warning in extraction_warnings:
            if warning not in warnings:
                warnings.append(warning)
            _append_runtime_technical_log(job_id, f"document extraction: {warning}")
        for warning in cleanup_warnings:
            if warning not in warnings:
                warnings.append(warning)
            _append_runtime_technical_log(job_id, f"source cleanup: {warning}")

        _reset_source_dependent_state(state, job_id=job_id)
        # The rescan replaced the source bytes; a persisted outline belongs to
        # the previous source (see #186).
        from folith import outline_anchor as _outline_anchor
        _outline_anchor.delete_outline_sidecar(job_id)
        state.update({
            "filename": resolved_filename,
            "source_paras": list(raw_paragraphs),
            "paras": list(segments),
            "source_cleanup": cleanup_meta,
            "source_cleanup_done": True,
            "segmentation": segmentation_meta,
            "extraction_report": extraction_report,
            "p1_done": True,
            "source_page_count": 0,
        })
        active_run.set_dataset_info(**_dataset_info_from_state(state, file_bytes=source))
        # The rescan rebuilt the positional contract, so the deterministic
        # non-translatable admission runs here too (after the reset above).
        _auto_exclude_non_translatable_segments(job_id, state)
        apply_scope_exclusion_plan(job_id, state)
        state["source_quality_gate"] = _audit_source_quality_for_state(state)
        cleanup_meta["segment_count"] = len(state.get("paras") or [])
        try:
            with _lazy("fitz").open(stream=source, filetype="pdf") as source_pdf:
                state["source_page_count"] = source_pdf.page_count
        except Exception as exc:  # noqa: BLE001 - extraction already succeeded
            _append_runtime_technical_log(job_id, f"source page count: {exc}")
        pipeline_config = state.get("pipeline_config")
        if not isinstance(pipeline_config, dict):
            pipeline_config = {}
            state["pipeline_config"] = pipeline_config
        pipeline_config["enable_source_cleanup"] = True
        # The rescan is the moment the OCR language can legitimately change; the
        # new configuration is persisted so a later resume reuses it.
        pipeline_config["ocr_language"] = effective_ocr_language or ""
        pipeline_config["ocr_language_engine_code"] = (
            resolved_ocr.engine_code if resolved_ocr else "")
        pipeline_config["ocr_language_label"] = (
            resolved_ocr.label if resolved_ocr else "")
        pipeline_config["ocr_text_direction"] = (
            resolved_ocr.direction if resolved_ocr else "")
        pipeline_config["ocr_dpi"] = effective_ocr_dpi
        pipeline_config["ocr_psm"] = effective_ocr_psm
        pipeline_config["ocr_quality"] = effective_ocr_quality
        pipeline_config["ocr_backend"] = effective_ocr_backend
        pipeline_config["ocr_mode"] = effective_ocr_mode
        pipeline_config["ocr_paddle_model"] = effective_paddle_model
        if effective_online_descriptor:
            pipeline_config["ocr_online"] = dict(effective_online_descriptor)
        else:
            pipeline_config.pop("ocr_online", None)
        state["ocr_mode"] = effective_ocr_mode
        state["ocr_language"] = effective_ocr_language or ""
        state["ocr_config"] = {
            "ocr_language": effective_ocr_language or "",
            "ocr_language_engine_code": resolved_ocr.engine_code if resolved_ocr else "",
            "ocr_language_label": resolved_ocr.label if resolved_ocr else "",
            "ocr_text_direction": resolved_ocr.direction if resolved_ocr else "",
            "ocr_dpi": effective_ocr_dpi,
            "ocr_psm": effective_ocr_psm,
            "ocr_quality": effective_ocr_quality,
            "ocr_backend": effective_ocr_backend,
            "ocr_mode": effective_ocr_mode,
            "ocr_paddle_model": effective_paddle_model,
            "ocr_online": dict(effective_online_descriptor or {}),
        }
        save_source(job_id, source)
        state["performance"] = profiler.persist()
        trace.finish_run(job_id=job_id, status="checkpointed")
        save_job_state(job_id, state)
        _write_terminal_runtime_state(
            job_id, what="source_rescan_completed",
            status="idle_incomplete", phase="idle_incomplete",
            phase_label="原文纠错已完成，等待继续翻译", operation="source_cleanup",
            operation_id="source_cleanup", operation_label="原文纠错已完成",
            error=None, progress=True, heartbeat=True,
            event=(f"原文重新扫描完成：{len(raw_paragraphs)} 项提取为 "
                   f"{len(cleaned)} 段、{len(segments)} 个翻译单元，修复 "
                   f"{len(cleanup_meta.get('changed_segments') or [])} 项"),
            event_name="source_rescan_completed", event_visibility="user",
            event_category="progress",
            worker={"owner_pid": None, "worker_id": None,
                    "lease_expires_at": None})
        return state
    except BaseException as exc:
        rescan_secrets = (str(api_key or ""),)
        trace.finish_run(
            job_id=job_id, status="failed",
            failure_reason=redact_error_text(str(exc), known_secrets=rescan_secrets))
        _write_runtime_technical_log(job_id, exc, known_secrets=rescan_secrets)
        provider_status = provider_error_status(exc)
        user_error_message = (
            provider_error_message(exc, "原文重新扫描失败")
            if provider_status["status"] != "unknown"
            else redact_error_text(str(exc), known_secrets=rescan_secrets)[:500]
            or "原文重新扫描失败")
        _write_terminal_runtime_state(
            job_id, what="source_rescan_failed",
            status="failed", phase="failed", phase_label="原文重新扫描失败",
            error={"type": type(exc).__name__, "message": user_error_message,
                   "stage": "document_processing", "operation": "source_cleanup",
                   "timestamp": _utc_now_iso(),
                   "technical_log": RUNTIME_TECHNICAL_LOG},
            event=f"原文重新扫描失败：{user_error_message[:180]}",
            event_name="source_rescan_failed", event_visibility="user",
            event_category="error", progress=True, heartbeat=True,
            worker={"owner_pid": None, "worker_id": None,
                    "lease_expires_at": None})
        raise
    finally:
        profiler.persist()
        set_llm_base_url(old_base_url)



def delivery_snapshot_asset_path(job_id, version, name):
    """On-disk path of a delivered asset, for native open / reveal actions."""
    return _snapshots.asset_path(job_dir(job_id), version, name)



def workflow_outcomes(state):
    digests = state.get("section_digests") or []
    degraded = [item.get("unit_id") for item in digests if item.get("status") == "deterministic_fallback"]
    synopsis_degraded = (state.get("document_synopsis") or {}).get("status") == "deterministic_fallback"
    annotation_results = state.get("annotation_batches") or {}
    failed = [int(offset) for offset, result in annotation_results.items()
              if result.get("status") in {"request_failed", "parse_failed", "stale"}]
    legacy_failures = bool(state.get("annotations_failed_batches") and not annotation_results)
    return {
        "understanding": {"status": "degraded" if degraded or synopsis_degraded else
            "success" if state.get("understanding_done") else "not_run",
            "degraded_units": degraded, "synopsis_degraded": synopsis_degraded,
            "total_units": len(digests)},
        "annotation": {"status": "partial" if failed or legacy_failures else
            "success" if state.get("annotations_done") else "not_run",
            "failed_offsets": failed, "failed_batches": len(failed) if annotation_results else
            int(state.get("annotations_failed_batches") or 0),
            "legacy_unlocated": legacy_failures},
    }


@_serialized_job_mutation
def prepare_workflow_retry(job_id, part):
    if _job_execution_alive(job_id):
        raise RuntimeError("任务仍在执行，请等待后台处理结束")
    state = load_job_state(job_id)
    if state is None:
        raise ValueError("找不到任务")
    state.setdefault("workflow_retry_history", []).append({
        "part": part, "previous_outcomes": workflow_outcomes(state),
        "requested_at": _finalization.now_iso()})
    if part == "understanding":
        state["understanding_retry_requested"] = True
    elif part == "scan_pages":
        # 不需要额外标记：流水线继续时发现有未补读的失败页，就会重建识别流补读。
        pass
    elif part == "annotation":
        if workflow_outcomes(state)["annotation"]["legacy_unlocated"]:
            state["annotations_done_offset"] = 0
            state["annotations"] = {}
            state["annotation_batches"] = {}
            state["annotations_failed_batches"] = 0
        state["annotations_done"] = False
    else:
        raise ValueError("未知的补跑步骤")
    save_job_state(job_id, state)
    return state



# ================= 交付状态与人工处理记录 =================
def _translation_review_finding(state, finding_id):
    """Resolve either the Core finding ID or the existing review-card ID."""
    from folith import delivery as _delivery
    selector = str(finding_id or "")
    candidates = [item for item in state.get("findings") or []
                  if isinstance(item, dict) and (
                      str(item.get("finding_id") or "") == selector
                      or _delivery.finding_id(item) == selector)]
    return next((item for item in reversed(candidates)
                 if isinstance(item.get("segment_id"), int)
                 and (_translation_evidence.current_review_event(
                     state, item["segment_id"]) or {}).get(
                         "review_event_id") == item.get("review_event_id")),
                candidates[-1] if candidates else None)


@_serialized_job_mutation
def decide_translation_review_finding(
    job_id, finding_id, decision, actor, *, actor_type, note="",
):
    """Apply one fail-closed Translation Core HumanDecision to persisted state."""
    from folith import delivery as _delivery
    state = load_job_state(job_id)
    if state is None:
        raise ValueError(f"找不到任务 {job_id}")
    finding = _translation_review_finding(state, finding_id)
    if finding is None or not finding.get("finding_id"):
        raise ValueError("finding has no Translation Core identity")
    state, updated, record = _translation_evidence.record_runtime_human_decision(
        state, finding["finding_id"], decision, actor, actor_type=actor_type,
        note=note)
    segment_id = updated.get("segment_id")
    promotions = []
    if decision in {"accept_resolution", "dismiss"}:
        promotion = _tm_promotion.promote_human_reviewed_segment(
            state, segment_id, actor)
        if promotion:
            promotions.append(promotion)
    _recount_reviewed_segments(state)
    queue = _delivery.review_queue_findings(state)
    stats = state.setdefault("review_stats", {})
    for severity in ("blocking", "actionable", "informational"):
        stats[severity] = sum(item.get("severity") == severity for item in queue)
    state["has_blocking"] = bool(_delivery.unresolved_blocking(state))
    state["delivery_status"] = _delivery.compute_delivery_status(state)
    save_job_state(job_id, state)
    _tm_promotion.write_tm_promotions(promotions)
    return state, updated, record


def _blocked_source_indexes_for_final_review(state):
    return {
        item.get("segment_index")
        for item in _audit_source_quality_for_state(state).get("flags") or []
        if isinstance(item, dict) and isinstance(item.get("segment_index"), int)
    }


def _targeted_final_review_ids(state, limit=None):
    return _book_consistency.targeted_final_review_ids(
        state, blocked_source_indexes=_blocked_source_indexes_for_final_review(state),
        limit=limit)


#: Sentence-final punctuation, Latin, CJK and Arabic-script.  A segment whose
#: source ends in anything else (a letter, a comma, ``،``) stops mid-sentence.
_SENTENCE_FINAL = frozenset('.!?…:;。！？；：؟۔')
_SENTENCE_CLOSERS = '"\'”’»」』）)]】〕》'
#: Upper bound on one sentence-group review: unpunctuated text (OCR, headings
#: in a row) must not chain a whole chapter into a single request.
REVIEW_SENTENCE_GROUP_LIMIT = 6


def _source_ends_mid_sentence(text):
    """Whether a source segment stops before its sentence does.

    Text with no letters at all (``* * *``, page numbers) is never a sentence
    fragment, so a separator never joins its neighbours into one group.
    """
    value = str(text or "").strip()
    if not any(char.isalpha() for char in value):
        return False
    value = value.rstrip(_SENTENCE_CLOSERS).rstrip()
    return bool(value) and value[-1] not in _SENTENCE_FINAL


def _sentence_review_groups(pairs, segment_ids, blocked_source_indexes=(),
                            document_profile=None,
                            limit=REVIEW_SENTENCE_GROUP_LIMIT):
    """Group requested segments with the rest of the sentence they belong to.

    A source sentence split across segments is translated with its neighbours
    in view, so its content can legitimately move across the boundary.  Each
    requested segment is extended backwards and forwards over every segment of
    the same sentence -- including unrequested ones -- so the whole sentence is
    judged, and freshly re-judged, in one review call.  Groups stop at
    sentence-final punctuation, untranslated or unchecked sources, section
    boundaries and ``limit``.  Returns ascending lists of contiguous ids.
    """
    blocked = set(blocked_source_indexes or ())
    limit = max(1, int(limit or 1))

    def _section(index):
        section = _batch_section_profile(document_profile, index, 1) or {}
        return section.get("id", section.get("start_segment"))

    def _joinable(left, right):
        if left in blocked or right in blocked:
            return False
        left_pair, right_pair = pairs[left], pairs[right]
        if not isinstance(left_pair, dict) or not isinstance(right_pair, dict):
            return False
        if not str(left_pair.get("target") or "").strip() \
                or not str(right_pair.get("target") or "").strip():
            return False
        if not any(char.isalpha() for char in str(right_pair.get("source") or "")):
            return False
        return _source_ends_mid_sentence(left_pair.get("source")) \
            and _section(left) == _section(right)

    covered = set()
    groups = []
    for segment_id in sorted(set(segment_ids)):
        if segment_id in covered:
            continue
        start = end = segment_id
        while start > 0 and end - start + 1 < limit \
                and start - 1 not in covered and _joinable(start - 1, start):
            start -= 1
        while end + 1 < len(pairs) and end - start + 1 < limit \
                and _joinable(end, end + 1):
            end += 1
        group = list(range(start, end + 1))
        covered.update(group)
        groups.append(group)
    return groups


#: Manual / whole-book review: paragraphs per model request.  Each request
#: carries ~6.5k characters of fixed reviewer prompt and packet, so short
#: paragraphs reviewed one by one spend almost all of their time and tokens on
#: that overhead (and ~20 s of model latency each).
MANUAL_REVIEW_BATCH_SEGMENTS = 10
#: Source + target characters per request, so long paragraphs make smaller batches.
MANUAL_REVIEW_BATCH_CHARS = 6000
#: Requests in flight at once (the provider gate still applies its cooldowns).
MANUAL_REVIEW_IN_FLIGHT = 2


def _manual_review_groups(sentence_groups, pairs, limit, char_limit):
    """Pack sentence groups into consecutive request batches within both limits.

    A sentence group (:func:`_sentence_review_groups`) is never split across
    requests: the reviewer must read the whole sentence at once, so one group
    larger than the limits becomes its own batch.  Returns (ids, groups)
    pairs -- the batch's ids and the sentence groups it is made of.
    """
    batches, current, parts, size = [], [], [], 0
    for group in sentence_groups:
        chars = sum(len(str(pairs[i].get("source") or "")) + len(str(pairs[i].get("target") or ""))
                    for i in group)
        if current and (group[0] != current[-1] + 1
                        or len(current) + len(group) > limit
                        or size + chars > char_limit):
            batches.append((current, parts))
            current, parts, size = [], [], 0
        current = current + list(group)
        parts.append(list(group))
        size += chars
    if current:
        batches.append((current, parts))
    return batches


@_exclusive_job_execution(0)
def review_translation_segments(
    job_id, indexes, provider, api_key, model, target_lang, *, style_rules="",
    call_llm_fn=None, base_url=None, review_focus="", focus_findings=None,
    on_progress=None, batch_size=None, max_in_flight=None,
):
    """Run the existing independent reviewer on current persisted segments.

    ``review_focus`` and ``focus_findings`` are optional context for the
    post-translation whole-book pass.  They do not change the normal manual
    refresh path and keep the global conflict visible to the reviewer.

    Own the existing worker lifetime lock, not the state transaction lock,
    while waiting for the model. Competing operations fail immediately as busy.
    Consecutive paragraphs go out ``batch_size`` (default
    ``MANUAL_REVIEW_BATCH_SEGMENTS``) per request, ``max_in_flight`` requests at
    a time; each batch is checkpointed as soon as its result is applied.  A
    failed batch is retried one sentence group at a time; an access or balance
    failure stops the run instead.

    A requested segment whose sentence continues into its neighbours is
    reviewed together with them (:func:`_sentence_review_groups`), so the
    result may list segments that were not requested, and progress counts
    every segment actually reviewed.
    """
    from folith import delivery as _delivery
    from folith.terminology import (
        glossary_block as _glossary_block,
        select_glossary_for_segments as _select_glossary,
    )
    state = load_job_state(job_id)
    if state is None:
        raise ValueError(f"找不到任务 {job_id}")
    pairs = state.get("pairs") or []
    segment_ids = sorted({int(index) for index in indexes
                          if str(index).lstrip("-").isdigit()
                          and 0 <= int(index) < len(pairs)})
    if not segment_ids:
        return state, {"reviewed_segment_ids": [], "failed_segment_ids": []}
    blocked_source_indexes = {
        item.get("segment_index")
        for item in _audit_source_quality_for_state(state).get("flags") or []
        if isinstance(item, dict) and isinstance(item.get("segment_index"), int)
    }
    blocked_requested = [index for index in segment_ids
                         if index in blocked_source_indexes]
    if blocked_requested:
        numbers = "、".join(str(index + 1) for index in blocked_requested)
        raise ValueError(f"第 {numbers} 段原文尚未核对，不能发送给审校模型")
    if base_url is None:
        pipeline_config = state.get("pipeline_config") or {}
        saved_reviewer = (state.get("reviewer_config")
                          or pipeline_config.get("reviewer") or {})
        saved_translator = (state.get("translator_config")
                            or pipeline_config.get("translator") or {})
        if str(saved_reviewer.get("provider") or "") == str(provider or ""):
            base_url = saved_reviewer.get("base_url") or ""
        elif str(saved_translator.get("provider") or "") == str(provider or ""):
            base_url = saved_translator.get("base_url") or ""
    review_call = call_llm_fn or _model_roles.make_role_call(
        call_llm, {"provider": provider, "api_key": api_key,
                   "model": model, "base_url": base_url})
    glossary = normalize_glossary(
        state.get("glossary") or (state.get("glossary_frozen") or {}).get(
            "entries") or [])
    reviewed, failed_ids = [], []
    tm = load_tm(tm_project_id(state)) if state.get("use_tm", True) else {}
    done_count = 0

    def prepare(ids):
        """Everything one request needs, built from the state as it is now.

        Runs on this (the owning) thread.  The model call runs elsewhere, so it
        gets copies: applying an earlier batch keeps mutating ``state``.
        """
        group_pairs = [pairs[segment_id] for segment_id in ids]
        sources = [str(pair.get("source") or "") for pair in group_pairs]
        targets = [str(pair.get("target") or "") for pair in group_pairs]
        section_profile = _batch_section_profile(
            state.get("document_profile"), ids[0], len(ids))
        selected, _ = _select_glossary(
            sources, glossary + _knowledge.provisional_hints(
                state.get("knowledge_candidates") or [],
                authoritative_entries=glossary),
            state.get("document_profile"), section_profile, segment_ids=ids, concept_decisions=state.get("concept_decisions"))
        glossary_text = _glossary_block(selected)
        # Groups are consecutive runs, so batch-local index i is ids[0] + i.
        deterministic = _globalize_batch_findings(check_translation_batch(
            sources, targets, glossary, target_lang,
            section_profile=section_profile,
            document_profile=state.get("document_profile"),
            source_links=_link_integrity.source_links_from_state(state) or None,
            concept_decisions=state.get("concept_decisions"),
            segment_ids=ids), ids[0])
        deterministic.extend(_project_style.check_state_batch(
            sources, targets, state, ids[0]))
        review_context = _runtime_review_context(
            state, ids[0], len(ids), glossary_text, style_rules, target_lang)
        if review_focus:
            risk_items = []
            for segment_id in ids:
                risk_items.extend([
                    {
                        key: item.get(key)
                        for key in (
                            "segment_id", "type", "category", "severity", "reason",
                            "source", "preferred_target", "observed_target",
                            "observed_targets",
                        ) if item.get(key) is not None
                    } for item in (focus_findings or [])
                    if isinstance(item, dict)
                    and item.get("segment_id", item.get("segment_index")) == segment_id
                ][:4])
            review_context["review_focus"] = str(review_focus)
            review_context["whole_book_consistency_risks"] = risk_items
        packet = copy.deepcopy(_translation_evidence.build_runtime_review_packet(
            state, group_pairs, ids, glossary,
            deterministic_checks=deterministic, review_context=review_context))
        evidence_index = _translation_evidence.TranslationEvidenceIndex(
            list(state.get("paras") or [item.get("source") or "" for item in pairs]),
            [dict(item) for item in pairs], glossary, state.get("document_profile"),
            state.get("document_synopsis"), state.get("section_digests"),
            [dict(item) for item in state.get("findings") or [] if isinstance(item, dict)])
        return {"ids": list(ids), "sources": sources, "targets": targets,
                "glossary_text": glossary_text, "deterministic": deterministic,
                "packet": packet, "evidence_index": evidence_index}

    def request(prepared):
        """The model call (and its evidence round); touches no shared state."""
        return _translation_evidence.review_translation_batch_with_evidence(
            prepared["sources"], prepared["targets"], prepared["glossary_text"],
            style_rules, target_lang, provider, api_key, model,
            prepared["evidence_index"], call_llm=review_call,
            segment_ids=prepared["ids"],
            translation_core_packet=prepared["packet"])

    def apply(prepared, outcome):
        """Record one request's result, then checkpoint (save) before moving on."""
        nonlocal done_count
        ids = prepared["ids"]
        findings, failed, trace = outcome
        span = str(ids[0]) if len(ids) == 1 else f"{ids[0]}-{ids[-1]}"
        event_id = (
            f"translation-review-{job_id}-refresh-{span}-"
            f"{len(state.get('review_evidence') or [])}")
        records = [_review_finding_record(item, event_id) for item in findings]
        records.extend(_project_style.new_review_records(
            prepared["deterministic"], state.get("findings") or (),
            lambda item: _review_finding_record(item, event_id)))
        state.setdefault("findings", []).extend(records)
        _translation_evidence.register_runtime_review_event(
            state, trace, records, event_id, ids)
        tm_changed = False
        for segment_id, source, target in zip(ids, prepared["sources"],
                                              prepared["targets"]):
            pair = pairs[segment_id]
            if _line_break.status_guard(pair, source, target):
                continue
            # The reviewer only accepts findings that name a segment of this
            # batch, so attribution by segment_id is exact.
            own = [item for item in [*prepared["deterministic"], *records]
                   if item.get("segment_id", item.get("segment_index")) == segment_id]
            focus_risk_present = bool(review_focus and any(
                isinstance(item, dict)
                and item.get("segment_id", item.get("segment_index")) == segment_id
                and not item.get("resolved")
                for item in (focus_findings or [])))
            if failed:
                failed_ids.append(segment_id)
                pair["reviewed"] = False
                pair["review_status"] = "review_failed"
            elif not focus_risk_present and not any(
                    item.get("severity") in {"blocking", "actionable"} for item in own):
                reviewed.append(segment_id)
                pair["reviewed"] = True
                pair["review_status"] = "reviewed_clean"
                pair["accepted_target"] = target
                pair["target_provenance"] = "reviewed"
                if state.get("use_tm", True) and _tm_eligible(source, target) \
                        and not pair.get("tm_context_conflict"):
                    _prev = (pairs[segment_id - 1].get("source")
                             if segment_id > 0 and isinstance(pairs[segment_id - 1], dict)
                             else None)
                    _next = (pairs[segment_id + 1].get("source")
                             if segment_id + 1 < len(pairs)
                             and isinstance(pairs[segment_id + 1], dict) else None)
                    if tm_put(tm, source, target, state_target_lang(state),
                              **{**tm_context_fields(_prev, _next),
                                 **_tm_promotion.tm_provenance_fields(
                                     _tm_promotion.TM_PROVENANCE_REVIEWED_CLEAN)}):
                        tm_changed = True
            else:
                pair["reviewed"] = False
                pair["review_status"] = "reviewed_with_findings"
        _checkpoint.append_event(job_dir(job_id), {
            "phase": "semantic_review_done", "segment_ids": list(ids),
            "refresh": True, "failed": failed,
            **({"review_focus": str(review_focus)} if review_focus else {}),
        })
        if tm_changed:
            save_tm(tm, tm_project_id(state))
        _recount_reviewed_segments(state)
        queue = _delivery.review_queue_findings(state)
        stats = state.setdefault("review_stats", {})
        for severity in ("blocking", "actionable", "informational"):
            stats[severity] = sum(item.get("severity") == severity for item in queue)
        stats["review_failed"] = sum(
            item.get("decision") == "failed" and _translation_evidence._current_translation_review(
                item) for item in state.get("review_evidence") or [] if isinstance(item, dict))
        state["has_blocking"] = bool(_delivery.unresolved_blocking(state))
        state["delivery_status"] = _delivery.compute_delivery_status(state)
        save_job_state(job_id, state)
        done_count += len(ids)
        if on_progress is not None:
            # ``(done, total)`` after each checkpoint; the caller only displays it.
            on_progress(done_count, total_count)

    def fatal_failure(outcome):
        _findings, failed, trace = outcome
        if not failed:
            return None
        message = str((trace or {}).get("error") or "")
        reason = _workflow_errors.fatal_reason(RuntimeError(message))
        return _workflow_errors.WorkflowStopped(message, reason=reason) if reason else None

    sentence_groups = _sentence_review_groups(
        pairs, segment_ids, blocked_source_indexes, state.get("document_profile"))
    total_count = sum(len(group) for group in sentence_groups)
    groups = _manual_review_groups(
        sentence_groups, pairs, batch_size or MANUAL_REVIEW_BATCH_SEGMENTS,
        MANUAL_REVIEW_BATCH_CHARS)
    in_flight = max(1, int(max_in_flight or MANUAL_REVIEW_IN_FLIGHT))
    upcoming = iter(groups)
    pending = []
    pool = ThreadPoolExecutor(max_workers=in_flight,
                              thread_name_prefix="manual-review")

    def submit_next():
        batch = next(upcoming, None)
        if batch is None:
            return
        ids, parts = batch
        prepared = prepare(ids)
        prepared["parts"] = parts
        context = contextvars.copy_context()  # usage role and similar context vars
        pending.append((prepared, pool.submit(context.run, request, prepared)))

    try:
        for _ in range(in_flight):
            submit_next()
        # Results are applied (and saved) strictly in paragraph order; the next
        # batch is prepared after that, so it sees every result but the one
        # still in flight.
        while pending:
            prepared, future = pending.pop(0)
            outcome = future.result()
            stopped = fatal_failure(outcome)
            if stopped is None and outcome[1] and len(prepared["parts"]) > 1:
                # One bad sentence must not fail its neighbours: retry this
                # batch one sentence group at a time (a group is never split,
                # so its segments are still judged together).
                for part in prepared["parts"]:
                    single = prepare(part)
                    single_outcome = request(single)
                    apply(single, single_outcome)
                    stopped = fatal_failure(single_outcome)
                    if stopped is not None:
                        break
            else:
                apply(prepared, outcome)
            if stopped is not None:
                # Access or balance problems fail every later request too.
                raise stopped
            submit_next()
    finally:
        # A request still in flight only returns text; nothing it does touches
        # the task, so do not hold the task lock waiting for it.
        pool.shutdown(wait=False, cancel_futures=True)
    return state, {
        "reviewed_segment_ids": reviewed,
        "failed_segment_ids": failed_ids,
    }


def _run_targeted_final_review(
    job_id, state, reviewer_config, target_lang, style_rules, *,
    enable_review=True, on_status=None,
):
    """Run the bounded whole-book consistency pass once per translation.

    The existing segment reviewer is reused so evidence, review events and
    delivery gates remain on one path.  The usage ledger lives on the caller's
    state object; the review helper reloads state from disk, so it is merged
    back explicitly after the call to avoid losing the newly recorded usage.
    """
    record = state.get("targeted_final_review") or {}
    if record.get("status") in {"completed", "skipped"}:
        return state
    if not enable_review:
        state["targeted_final_review"] = {
            "status": "skipped", "reason": "review_disabled",
            "segment_ids": [], "reviewed_segment_ids": [],
            "failed_segment_ids": [],
        }
        save_job_state(job_id, state)
        return state
    selection = _book_consistency.select_targeted_final_review(
        state, blocked_source_indexes=_blocked_source_indexes_for_final_review(state))
    segment_ids = selection.segment_ids
    if not segment_ids:
        state["targeted_final_review"] = \
            _book_consistency.skipped_targeted_final_review_record(selection)
        warnings = state.setdefault("warnings", [])
        for message in selection.warnings:
            if message not in warnings:
                warnings.append(message)
        save_job_state(job_id, state)
        return state
    if on_status:
        on_status(
            f"【阶段二终检】全书一致性定向复核（模型复核 {len(segment_ids)} 段，"
            f"预算 {selection.budget} 段；确定性处理 "
            f"{len(selection.deterministic_segment_ids)} 段）...")
    focus_findings = []
    selected = set(segment_ids)
    for finding in state.get("findings") or []:
        if not isinstance(finding, dict) or finding.get("resolved"):
            continue
        raw_index = finding.get("segment_id", finding.get("segment_index"))
        try:
            segment_id = int(raw_index)
        except (TypeError, ValueError):
            continue
        if isinstance(raw_index, bool) or segment_id not in selected:
            continue
        item = {
            key: finding.get(key)
            for key in (
                "segment_id", "type", "category", "severity", "reason",
                "source", "preferred_target", "observed_target", "observed_targets",
            ) if finding.get(key) is not None
        }
        item["segment_id"] = segment_id
        focus_findings.append(item)
    state.setdefault("llm_usage", _usage.empty_usage())
    final_review_call = _model_roles.make_role_call(
        _usage.tracked_call(
            call_llm, state["llm_usage"], role="targeted_final_review"),
        reviewer_config)
    try:
        reviewed_state, result = review_translation_segments(
            job_id, segment_ids, reviewer_config["provider"],
            reviewer_config["api_key"], reviewer_config["model"], target_lang,
            style_rules=style_rules, call_llm_fn=final_review_call,
            base_url=reviewer_config.get("base_url"),
            review_focus="whole_book_consistency",
            focus_findings=focus_findings,
        )
        # review_translation_segments reloads and saves its own state.  Carry
        # over the in-memory ledger mutated by the tracked call wrapper.
        reviewed_state["llm_usage"] = state["llm_usage"]
        failed_ids = list(result.get("failed_segment_ids") or [])
        failed_set = set(failed_ids)
        reviewed_ids = sorted(
            (set(result.get("reviewed_segment_ids") or [])
             | (set(segment_ids) - failed_set)) - failed_set)
        final_status = "failed" if failed_ids else "completed"
        reviewed_state["targeted_final_review"] = \
            _book_consistency.targeted_final_review_record(
                selection, status=final_status, reviewed_segment_ids=reviewed_ids,
                failed_segment_ids=failed_ids)
        warnings = reviewed_state.setdefault("warnings", [])
        for message in selection.warnings:
            if message not in warnings:
                warnings.append(message)
        if failed_ids:
            warning = f"全书一致性定向复核有 {len(failed_ids)} 段未完成"
            if warning not in warnings:
                warnings.append(warning)
        save_job_state(job_id, reviewed_state)
        return reviewed_state
    except Exception as exc:
        state["targeted_final_review"] = \
            _book_consistency.targeted_final_review_record(
                selection, status="failed", failed_segment_ids=segment_ids,
                error=str(exc)[:240])
        warnings = state.setdefault("warnings", [])
        for message in selection.warnings:
            if message not in warnings:
                warnings.append(message)
        warning = f"全书一致性定向复核失败：{str(exc)[:200]}"
        if warning not in warnings:
            warnings.append(warning)
        save_job_state(job_id, state)
        return state


@_serialized_job_mutation
def mark_findings_resolved(job_id, finding_ids, action, note="", actor="user"):
    """Legacy action surface; Core findings route through HumanDecision.

    ``action`` 是三件不同的事，不能共用一个"已处理"：

    * ``human_fixed``  —— 人确认当前译文已经满足要求（问题已解决）；
    * ``preserved``   —— 人决定保留当前译文（问题被驳回/接受风险）；
    * ``confirmed_open`` —— 人确认问题是真的，但还没改（问题仍待处理）。

    前两种会结束问题；第三种只写一条人工记录，finding 保持 open，门禁照旧。
    """
    state = load_job_state(job_id)
    if state is None:
        return None
    legacy_ids = []
    legacy_confirmations = []
    promotions = []
    mapped = {"human_fixed": "accept_resolution", "preserved": "dismiss",
              "confirmed_open": "request_revision"}
    for selector in finding_ids or []:
        finding = _translation_review_finding(state, selector)
        if finding is not None and finding.get("finding_id") \
                and finding.get("input_fingerprint"):
            if action not in mapped:
                raise ValueError(f"Translation Core finding 不支持旧 action：{action}")
            state, updated, _record = \
                _translation_evidence.record_runtime_human_decision(
                    state, finding["finding_id"], mapped[action], actor,
                    actor_type="human", note=note)
            if mapped[action] in {"accept_resolution", "dismiss"}:
                promotion = _tm_promotion.promote_human_reviewed_segment(
                    state, updated.get("segment_id"), actor)
                if promotion:
                    promotions.append(promotion)
        elif action == "confirmed_open":
            legacy_confirmations.append(selector)
        else:
            legacy_ids.append(selector)
    if legacy_ids:
        state, _marked = _delivery.mark_findings(
            state, legacy_ids, action, note, actor)
    if legacy_confirmations:
        state, _confirmed = _delivery.record_finding_confirmation(
            state, legacy_confirmations, note, actor)
    _recount_reviewed_segments(state)
    _delivery.refresh_review_state(state)
    save_job_state(job_id, state)
    _tm_promotion.write_tm_promotions(promotions)
    return state



@_exclusive_job_execution(0)
def retranslate_segments(job_id, indexes, provider, api_key, model, target_lang,
                         style_rules="", glossary=None, on_status=None,
                         on_caption=None, actor="user", reviewer_provider=None,
                         reviewer_api_key=None, reviewer_model=None,
                         reviewer_base_url=None, translator_base_url=None,
                         instruction="", origin="", finding_ids=None, source=""):
    """定点重译为**候选**（抽取自 scripts/fix_segments.py 的能力）。

    生成不再改写当前译文：模型产出落成候选，由人预览、采用或丢弃；只有
    :func:`adopt_translation_candidate` 会改动 CURRENT_TRANSLATION。

    因为这里什么都没提交，原来紧随重译的那次审校也不再执行——否则一段用户
    根本还没选用的文字会先变成审校证据。采用候选与其它文本变更一样会让该段的
    审校证据失效，之后的审校仍走既有入口。

    ``reviewer_*`` 为仍传入的老调用方（CLI 与 worker 路径）保留，在候选被采用
    之前不会用到。``translator_base_url`` 与管线同名同义：自定义中转站必须显式
    传入，否则在非管线线程里调用会解析不到地址（此前会静默失败）。
    """
    from folith import delivery as _delivery
    old_base_url = getattr(_LLM_CTX, "base_url", None)
    if translator_base_url is not None:
        set_llm_base_url(translator_base_url)
    try:
        state, created = _delivery.retranslate_segments(
            job_id, indexes, provider, api_key, model, target_lang,
            style_rules, glossary, on_status, on_caption, actor,
            base_url=translator_base_url or "", instruction=instruction,
            origin=origin, finding_ids=finding_ids, source=source)
    finally:
        if translator_base_url is not None:
            set_llm_base_url(old_base_url)
    return state, created



@_serialized_job_mutation
def invalidate_academic_report(job_id, scope="all", section_id=None):
    """Invalidate academic artifacts only; translation stages remain intact."""
    from folith import academic_writer
    state = load_job_state(job_id)
    if state is None:
        raise ValueError(f"找不到任务 {job_id}")
    academic_writer.invalidate_academic_state(state, scope, section_id)
    save_job_state(job_id, state)
    return state


def load_academic_artifact(job_id, name):
    """Read a canonical academic JSON artifact for UI/CLI inspection."""
    from folith import academic_writer
    ARTIFACT_FILES = academic_writer.ARTIFACT_FILES
    if name not in ARTIFACT_FILES:
        raise ValueError(f"未知学术 artifact：{name}")
    path = job_dir(job_id) / ARTIFACT_FILES[name]
    if not path.is_file():
        return None
    try:
        return academic_writer._read_artifact(path)
    except Exception:
        return None


@_serialized_job_mutation
def record_human_evidence(job_id, question_id, answer, interface="academic_workspace"):
    """Record a human author answer for an open evidence question.

    The answer is stored verbatim with provenance; the question is marked
    answered; the case-analysis/section staleness is propagated through the
    existing dependency-hash architecture (only affected sections rewrite).
    """
    from folith import academic_writer, human_evidence
    state = load_job_state(job_id)
    if state is None:
        raise ValueError(f"找不到任务 {job_id}")
    questions = academic_writer._read_artifact(
        job_dir(job_id) / academic_writer.ARTIFACT_FILES["human_evidence_questions"])
    if not questions:
        raise ValueError("当前没有待回答的人类证据问题；请先生成学术报告。")
    evidence = academic_writer._read_artifact(
        job_dir(job_id) / academic_writer.ARTIFACT_FILES["evidence"])
    entry, updated_questions = human_evidence.record_human_answer(
        questions, question_id, answer, evidence or {}, interface,
        existing=state.get("human_evidence") or [])
    entries = list(state.get("human_evidence") or [])
    entries = [x for x in entries if x.get("question_id") != question_id]
    entries.append(entry)
    state["human_evidence"] = entries
    academic_writer._write_artifact(
        job_dir(job_id) / academic_writer.ARTIFACT_FILES["human_evidence_questions"],
        updated_questions)
    record = state.get("academic_state", {}).get("artifacts", {}).get(
        "human_evidence_questions")
    if record:
        record["content_hash"] = updated_questions["content_hash"]
        record["updated_at"] = academic_writer._now()
    save_job_state(job_id, state)
    return entry


# ================= 阶段三：证据约束型学术写作 =================
def generate_mti_report(bilingual_pairs, termbase_dict, theory, provider, api_key,
                        model, state, job_id, on_status=None,
                        research_settings=None, literature_sources=None):
    """Compatibility wrapper for the evidence-grounded academic pipeline.

    ``bilingual_pairs`` and ``termbase_dict`` remain in the signature for old
    callers; the canonical inputs are now the saved translation state and the
    durable academic artifacts beside ``state.json``.
    """
    from folith import academic_writer
    report_md = academic_writer.run_academic_pipeline(
        state, job_id, theory, provider, api_key, model,
        artifact_dir=job_dir(job_id), call_llm=call_llm,
        save_state=lambda current: save_job_state(job_id, current),
        research_settings=research_settings, literature_sources=literature_sources,
        on_status=on_status,
    )
    # Keep the pipeline's owned state current. Saving a separately loaded copy
    # here used to let the caller's next full save discard compliance records.
    save_compliance_record(job_id, state)
    return report_md


# ================= 主流程：单文档完整流水线 =================
# ---------------- 边识别边翻译（整本扫描书） ----------------
# 整本扫描书走视觉理解时，识别在后台线程里按页推进，每满一个窗口（20 页）就把
# 定稿的段落追加成翻译单元、先翻这一批；见 folith/streaming_ingest.py。已提交的
# 翻译单元只追加、不改动，所以已经产出的译文和用户的修改都不会被挪位。
STREAMING_SCAN_ENV = "FOLIOTHREAD_STREAMING_SCAN"


def _streaming_scan_eligible(filename, file_bytes, *, ocr_mode, ocr_backend,
                             strict_terminology_governance=False):
    """这份文档能不能边识别边翻译：整本走视觉理解的 PDF。

    严格术语治理要求先审核整本的候选术语再翻译，与边识别边翻译相冲突，保持原流程。
    """
    if str(os.environ.get(STREAMING_SCAN_ENV, "")).strip().lower() in {
            "0", "false", "off", "no"}:
        return False
    if not str(filename or "").lower().endswith(".pdf") or not file_bytes:
        return False
    if strict_terminology_governance:
        return False
    if _ocr_backends.normalize_backend(ocr_backend) != "online":
        return False
    mode = normalize_ocr_mode(ocr_mode)
    if mode == "off":
        return False
    if mode == "force":
        return True
    try:
        total, scanned = _pdf_scan_page_indices(file_bytes)
    except Exception:
        return False
    return total > 0 and len(scanned) == total


def _explicit_ocr_online(ocr_online, saved_runtime_config):
    """The visual connection a caller really chose, as opposed to one merely replayed.

    Resuming a task rebuilds its settings from the saved task config, so the
    connection the task was pinned to arrives here as if it were an explicit
    argument.  Treating it as explicit skipped the pinned-vs-current decision
    for good: the user's "use the current connection" choice never applied.  A
    descriptor identical to the pinned one is a replay and counts as no choice.
    """
    pinned = (saved_runtime_config or {}).get("ocr_online")
    if isinstance(ocr_online, dict) and ocr_online and ocr_online == pinned:
        return None
    return ocr_online


def _reconcile_vision_connection(job_id, state):
    """续跑时，任务钉住的视觉连接与当前视觉连接不同：决定用哪个，并留痕。

    * 原连接还在已保存的连接里：沿用用户记下的选择（``pipeline_config.ocr_online_choice``，
      由界面的询问写入）；没有记录就用当前连接——自动化 / 无界面的调用方也走这条。
    * 原连接已被删除：直接用当前连接，并在运行记录与最新状态里说明。
    选「当前」时把任务里钉住的连接换成当前的；已识别的页照常复用（页缓存不看模型）。
    """
    saved = state.get("pipeline_config")
    conflict = vision_connection_conflict(saved)
    if conflict is None:
        return None
    choice = conflict["choice"]
    if conflict["pinned_exists"] and choice == "pinned":
        return None
    if not conflict["pinned_exists"]:
        message = f"原识别连接已删除，改用当前连接『{conflict['current_label']}』继续"
    elif choice == "current":
        message = f"按你的选择，改用当前连接『{conflict['current_label']}』继续识别"
    else:
        message = (f"这个任务原来用『{conflict['pinned_label']}』识别，"
                   f"现在改用当前视觉连接『{conflict['current_label']}』继续")
    saved["ocr_online"] = conflict["current_descriptor"]
    saved["ocr_online_choice"] = {"choice": "current", "pinned": conflict["pinned_id"],
                                  "current": conflict["current_id"]}
    save_job_state(job_id, state)
    update_runtime_state(job_id, on_timeout="skip", event=message, event_name="vision_connection_switched",
                         event_visibility="user", event_category="orchestration",
                         phase_label=message)
    return message


def _vlm_label(provider):
    identity = getattr(provider, "cache_identity", None) or {}
    return " · ".join(str(identity.get(key)) for key in ("provider", "model")
                      if identity.get(key))


def _refresh_scan_provider(job_id, stream, state):
    """暂停后继续：视觉连接换了，没读的页改用新连接（已识别的页照常复用缓存）。"""
    refresh = getattr(stream, "refresh_provider", None)
    if refresh is None:
        return False
    try:
        provider = refresh(state)
    except Exception:  # noqa: BLE001 - 新连接配不出来就继续用原来的
        return False
    old = stream._provider.current
    old_identity = getattr(old, "cache_identity", None)
    new_identity = getattr(provider, "cache_identity", None)
    if provider is None or (provider is old if old_identity is None and new_identity is None
                            else new_identity == old_identity):
        return False
    label = _vlm_label(provider)
    stream.swap_provider(provider, label)
    message = f"视觉连接已更换，未识别的页改用『{label or '新连接'}』继续"
    update_runtime_state(job_id, on_timeout="skip", event=message, event_name="vision_connection_switched",
                         event_visibility="user", event_category="orchestration",
                         phase_label=message)
    return True


def _start_scan_stream(job_id, filename, file_bytes, *, online_config=None,
                       source_language=None, ocr_language=None, ocr_psm=None,
                       failed_pages=None, online_config_resolver=None,
                       committed_paragraphs=None):
    from folith.streaming_ingest import ScanStream
    cancel_check = lambda: _runtime_cancel_requested(job_id)  # noqa: E731
    # 读页是并发线程：用量先记在这本线程安全的小账本里，由主线程并入任务账本
    # （state 只允许主线程写）。见 folith.usage.merge_ledger 与 #231。
    vision_usage = _usage.empty_usage()

    def page_gate():
        # 读每一页之前：任务暂停时后台识别也停下，不在暂停期间继续花钱。
        while (not cancel_check()
               and (load_runtime_state(job_id) or {}).get("pause_requested")):
            time.sleep(1.0)
        return cancel_check()

    provider, spatial_engine = _vlm_runtime(
        ocr_online_config=online_config, cancel_check=cancel_check,
        source_language=source_language, ocr_language=ocr_language,
        ocr_psm=ocr_psm, trace_job_id=job_id, usage_ledger=vision_usage)
    label = _vlm_label(provider)
    # 上次没读成的页：这次读完全书后补读（文字接在末尾，已翻译的前文不动）。
    late = {int(row["page"]) - 1: row for row in failed_pages or []
            if isinstance(row, dict) and row.get("page")}
    stream = ScanStream(filename, file_bytes, provider, spatial_engine=spatial_engine,
                        checkpoint_dir=job_dir(job_id), cancel_check=cancel_check,
                        page_gate=page_gate, late_pages=late, provider_label=label,
                        known_paragraphs=committed_paragraphs)
    stream.facts = _pdf_extraction_facts(file_bytes)
    stream.vision_usage = vision_usage

    def refresh_provider(state):
        config = online_config_resolver(state) if online_config_resolver else online_config
        return _vlm_runtime(
            ocr_online_config=config, cancel_check=cancel_check,
            source_language=source_language, ocr_language=ocr_language,
            ocr_psm=ocr_psm, trace_job_id=job_id, usage_ledger=vision_usage)[0]

    stream.refresh_provider = refresh_provider
    return stream


def _merge_streaming_segmentation(previous, addition, *, paragraph_offset,
                                  segment_offset):
    """把新追加段落的分段元数据接到已有元数据后面（索引整体平移）。"""
    previous = dict(previous or {})
    merged = {**addition, **{key: value for key, value in previous.items()
                             if key in {"locked"}}}
    for key in ("input_paragraph_count", "split_paragraph_count",
                "preserved_paragraph_count"):
        merged[key] = int(previous.get(key) or 0) + int(addition.get(key) or 0)
    merged["output_segment_count"] = segment_offset + int(
        addition.get("output_segment_count") or 0)
    merged["paragraph_ranges"] = list(previous.get("paragraph_ranges") or []) + [
        {**row,
         "paragraph_index": int(row["paragraph_index"]) + paragraph_offset,
         "start": int(row["start"]) + segment_offset,
         "end": int(row["end"]) + segment_offset}
        for row in addition.get("paragraph_ranges") or []]
    old_gate = previous.get("gate") or {}
    new_gate = addition.get("gate") or {}
    if old_gate or new_gate:
        blocked = list(old_gate.get("blocked_paragraphs") or []) + [
            {**item, "paragraph_index": int(item["paragraph_index"]) + paragraph_offset}
            for item in new_gate.get("blocked_paragraphs") or []]
        merged["gate"] = {
            **old_gate, **new_gate,
            "status": "blocked" if blocked else (new_gate.get("status") or old_gate.get("status")),
            "checked_paragraph_count": int(old_gate.get("checked_paragraph_count") or 0)
            + int(new_gate.get("checked_paragraph_count") or 0),
            "blocked_paragraphs": blocked,
        }
    return merged


def _commit_scan_stream(state, snapshot, *, filename, facts, segmentation_mode,
                        ocr_mode, warnings):
    """把识别快照里新定稿的段落追加成翻译单元；返回新增翻译单元的区间。"""
    paragraphs = list(snapshot["paragraphs"])
    committed = list(state.get("source_paragraphs") or [])
    if paragraphs[:len(committed)] != committed:
        # 页缓存决定了识别结果，重跑不会变；真变了说明缓存或源文件被替换。
        raise RuntimeError(
            "边识别边翻译：已定稿的原文与重新识别的结果不一致，"
            "请删除该任务后重新导入。")
    document = snapshot["document"]
    failed_pages = list(snapshot.get("failed_pages") or [])
    warnings = list(warnings) + [
        "第 {page} 页识别失败（{reason}）{conn}，原文缺失；继续任务时会补读".format(
            page=row["page"],
            reason=row.get("reason") or row.get("code") or "请求失败",
            conn=(f"（连接：{row.get('connection')}）" if row.get("connection") else ""))
        for row in failed_pages]
    report = _build_extraction_report(filename, paragraphs, facts=facts,
                                      warnings=list(warnings))
    report.update({
        "semantic_source": "vlm", "document_ir": document, "ocr_used": False,
        "ocr_mode": ocr_mode, "ocr_trigger": "scanned_pdf_streaming",
        "page_diagnostics": (document.get("provenance") or {}).get("page_diagnostics") or [],
    })
    if not snapshot["finished"] or failed_pages:
        report["status"] = "partial"  # 缺页的书：原文不完整，交付门禁据此拦截
    state["extraction_report"] = report
    state["source_paras"] = list(paragraphs)
    paras = state.setdefault("paras", [])
    start = len(paras)
    added = paragraphs[len(committed):]
    if added:
        from folith.document_ir import segment_marks, segment_spans
        segments, metadata = segment_source_paragraphs(
            added, state=state, mode=segmentation_mode)
        # 投影原文锚点：段落索引按全书计，翻译单元索引按本批计。
        local = {**metadata, "paragraph_ranges": [
            {**row, "paragraph_index": int(row["paragraph_index"]) + len(committed)}
            for row in metadata.get("paragraph_ranges") or []]}
        spans = segment_spans(document, paragraphs, segments, local)
        state["segmentation"] = _merge_streaming_segmentation(
            state.get("segmentation"), metadata,
            paragraph_offset=len(committed), segment_offset=start)
        paras.extend(segments)
        state["source_paragraphs"] = committed + added
        state["segment_source_spans"] = list(state.get("segment_source_spans") or []) + spans
        state["segment_source_marks"] = list(state.get("segment_source_marks") or []) + \
            segment_marks(document, spans, segments)
    state["source_cleanup"] = {
        "status": "skipped", "reason": "vlm_semantics_no_ocr_repair",
        "input_count": len(paragraphs), "output_count": len(paragraphs),
        "paragraph_count": len(paragraphs), "segment_count": len(paras),
    }
    state["source_cleanup_done"] = True
    state["source_quality_gate"] = _audit_source_quality_for_state(state)
    if facts.get("pages"):
        state["source_page_count"] = facts["pages"]
    state["streaming_ingest"] = {
        "status": "complete" if snapshot["finished"] else "running",
        "pages_done": snapshot["pages_done"],
        "pages_total": snapshot["pages_total"],
        "paragraphs": len(paragraphs),
        "segments": len(paras),
        "failed_pages": failed_pages,
        "paragraph_pages": list(snapshot.get("paragraph_pages") or []),
    }
    return start, len(paras)


def _apply_scan_page_order(job_id, state):
    """补读到的页是追加在末尾翻译的：译完后把整本按原页序重排。

    选择「回插并重排」而不是在导出 / 阅读视图里按页序投影：``pairs`` / ``paras`` 是
    整条流水线（审校发现、交付快照、导出、编辑界面）共用的位置契约，只在某个出口投影，
    其余出口会各自读出错误的顺序。识别流内部保持只追加（已定稿的段落序号不动），
    重排只在这里发生一次：以段落自带的页码做稳定排序，段落与翻译单元的所有并行数组
    （译文、原文锚点、分段区间、DocumentIR 的翻译块）按同一个排列移动，译文随原文走，
    不丢、不错位；序号变了的段落，依赖旧序号的审校结论统一判过期。
    """
    ingest = state.get("streaming_ingest")
    pages = list((ingest or {}).get("paragraph_pages") or [])
    sources = list(state.get("source_paragraphs") or [])
    paras = list(state.get("paras") or [])
    ranges = list((state.get("segmentation") or {}).get("paragraph_ranges") or [])
    if not pages or len(pages) != len(sources):
        return False
    order = sorted(range(len(pages)), key=lambda i: (pages[i], i))  # 稳定排序
    if order == list(range(len(pages))):
        return False
    rows = {int(row["paragraph_index"]): row for row in ranges}
    cursor, contiguous = 0, len(rows) == len(sources)
    for index in range(len(sources)):
        row = rows.get(index)
        if not contiguous or row is None or int(row["start"]) != cursor:
            contiguous = False
            break
        cursor = int(row["end"])
    pairs = list(state.get("pairs") or [])
    # #233: name the drifted column instead of the old generic message.  A
    # positional list running ahead of the work list used to slip through here
    # (`permute` below silently keeps a wrong-length list unchanged).
    report = check_positional_invariants(state)
    if not contiguous or cursor != len(paras) or (pairs and len(pairs) != len(paras)):
        raise RuntimeError(
            "补读的页无法按原页序排回：分段区间与译文数量不一致，请重新导入任务。"
            f"（{report['summary']}）")
    if not report["ok"]:
        raise RuntimeError(
            "补读的页无法按原页序排回：段落位置数据已脱节，请重新导入任务。"
            f"（{report['summary']}）")

    segment_order, new_ranges, new_paragraph_of = [], [], {}
    for new_index, old_index in enumerate(order):
        row = rows[old_index]
        start = len(segment_order)
        segment_order.extend(range(int(row["start"]), int(row["end"])))
        new_ranges.append({**row, "paragraph_index": new_index, "start": start,
                           "end": len(segment_order)})
        new_paragraph_of[old_index] = new_index
    new_segment_of = {old: new for new, old in enumerate(segment_order)}

    def permute(values, mapping):
        return [values[i] for i in mapping] if len(values) == len(mapping) else values

    state["source_paragraphs"] = permute(sources, order)
    state["source_paras"] = permute(list(state.get("source_paras") or []), order)
    state["paras"] = permute(paras, segment_order)
    if pairs:
        state["pairs"] = permute(pairs, segment_order)
    for key in ("segment_source_spans", "segment_source_marks"):
        state[key] = permute(list(state.get(key) or []), segment_order)
    ingest["paragraph_pages"] = [pages[i] for i in order]
    segmentation = state["segmentation"]
    segmentation["paragraph_ranges"] = new_ranges
    gate = segmentation.get("gate") or {}
    for item in gate.get("blocked_paragraphs") or []:
        item["paragraph_index"] = new_paragraph_of.get(
            int(item["paragraph_index"]), item["paragraph_index"])
    for flag in (state.get("source_quality_gate") or {}).get("flags") or []:
        if isinstance(flag, dict) and flag.get("segment_index") is not None:
            flag["segment_index"] = new_segment_of.get(
                int(flag["segment_index"]), flag["segment_index"])
    document = (state.get("extraction_report") or {}).get("document_ir")
    if isinstance(document, dict):
        ids = list(document.get("translation_block_ids") or [])
        document["translation_block_ids"] = permute(ids, order)

        def block_page(block):
            match = re.match(r"p(\d+)-", str(block.get("block_id") or ""))
            return int(match.group(1)) if match else 0
        blocks = sorted(document.get("blocks") or [], key=block_page)  # 稳定：页内顺序不变
        for position, block in enumerate(blocks):
            block["reading_order"] = position
        document["blocks"] = blocks
    first = next(i for i, old in enumerate(segment_order) if old != i)
    _mark_translation_truth_changed(
        job_id, state, range(first, len(paras)),
        "补读的页按原页序排回正文，后续段落的序号发生变化", actor="system",
        action="scan_page_order")
    return True


def _reopen_scan_stream_for_failed_pages(state):
    """译完但有页没读成：把任务退回「识别中」，让流水线重建识别流去补读那些页。

    其余页的结果来自页缓存，不会重读；补读到的文字只追加（已译的段落不动），
    译完后整本按原页序重排。
    """
    from folith import delivery as _delivery
    ingest = state.get("streaming_ingest")
    if not (isinstance(ingest, dict) and state.get("p2_done")
            and _delivery.unrecovered_scan_pages(state)):
        return False
    ingest["status"] = "running"
    state["p2_done"] = False
    state["p3_done"] = False
    state["annotations_done"] = False
    if state.get("delivery_status") in ("approved", "final"):
        _invalidate_final_delivery_state(state)  # 补读会改变译稿：旧的确认作废
    return True


_SCAN_EVENT_EVERY_PAGES = 5  # 用户可见事件的最小间隔页数；进度条逐页更新


def _scan_page_failure_reason(status, code, message=""):
    if status in (408, 504, 524) or code in ("timeout", "service_error", "transient_error"):
        return f"服务商超时（HTTP {status}）" if status else "服务商超时"
    if status == 429 or code == "rate_limited":
        return "服务商限流（HTTP 429）"
    if status and int(status) >= 500:
        return f"服务商暂时不可用（HTTP {status}）"
    return str(message or code or "请求失败")[:60]


def _scan_page_event_text(event):
    """工作线程报告的页级事件 → 一句给用户看的话。"""
    from folith.document_understanding import FATAL_PAGE_ERROR_CODES
    page = event.get("page")
    code = str(event.get("code") or "")
    reason = _scan_page_failure_reason(event.get("http_status"), code, event.get("message"))
    if event.get("kind") == "retry":
        return (f"第 {page} 页：{reason}，正在重试 "
                f"{int(event.get('attempt') or 0) + 1}/{int(event.get('attempts') or 0)}")
    if code in FATAL_PAGE_ERROR_CODES:
        return f"第 {page} 页识别失败：{reason}"
    return f"第 {page} 页识别失败（{reason}），已跳过，可稍后重试"


def _merge_vision_usage(state, stream):
    """主线程把后台读页线程累计的视觉用量并入任务账本（#231）。

    Page-check threads cannot touch ``state``; they keep their own accumulator.
    Folding it in here (on the owner thread) keeps state single-threaded, and the
    accumulator is reset so a later window cannot double-count.
    """
    accumulator = getattr(stream, "vision_usage", None)
    if isinstance(accumulator, dict):
        _usage.merge_ledger(state.setdefault("llm_usage", _usage.empty_usage()),
                            accumulator)


def _scan_stream_tick(job_id, state, stream, tracker, done, total, retried):
    """等窗口期间主线程的逐页钩子：更新进度，并在暂停时到达暂停检查点。

    必须在 ScanStream 的锁外调用：暂停会阻塞在这里，识别线程要能继续把
    已在途的页存下来。工作线程里的重试 / 失败事件也在这里由主线程写进运行状态。
    """
    _merge_vision_usage(state, stream)
    if done != tracker["done"] or retried != tracker["retried"]:
        tracker["done"], tracker["retried"] = done, retried
        detail = f"视觉识别 {done}/{total} 页"
        if retried:
            detail += f"（其中 {retried} 页重试后读成）"
        emit = done >= total or done - tracker["event_at"] >= _SCAN_EVENT_EVERY_PAGES
        extra = {"last_event": detail}
        if emit:
            tracker["event_at"] = done
            extra = dict(event=f"【阶段一】{detail}", event_name="scan_progress",
                         event_visibility="user", event_category="progress")
        # 不传 status：暂停请求期间保持 pausing，不能被这里改回 running。
        update_runtime_state(
            job_id, on_timeout="skip", progress=True,
            stage_progress={"completed": done, "total": total, "unit": "页",
                            "in_flight": []},
            operation_label="视觉识别", phase_label=detail, **extra)
    page_events = stream.drain_page_events()
    if page_events:
        # 重试 / 失败不算进展（停滞提示照旧），但要让用户看到正在发生什么。
        failed = [item for item in page_events if item.get("kind") == "failed"]
        message = _scan_page_event_text((failed or page_events)[-1])
        # 记下这一页实际使用的视觉连接，否则切换连接后失败会被误当成新连接出错
        # （issue #222：日志里看不出这一页发往了哪个连接）。
        if stream.provider_label:
            message = f"{message}（连接：{stream.provider_label}）"
        update_runtime_state(
            job_id, on_timeout="skip", phase_label=message, event=message,
            event_name="scan_page_failed" if failed else "scan_page_retry",
            event_visibility="user", event_category="progress",
            event_metadata=({"connection": stream.provider_label}
                            if stream.provider_label else None))
    pause_message = None
    if stream.streak_tripped and not tracker.get("streak"):
        # 连续几页都超时：自动暂停（走同一条暂停路径，最终是「已暂停」），建议换模型。
        where = f"（{stream.provider_label}）" if stream.provider_label else ""
        streak_message = (
            f"视觉识别连续 {stream.timeout_streak_limit} 页超时：服务商{where}处理图片太慢或不稳定。"
            "建议在 设置 › 视觉与识别 换一个视觉模型，然后继续任务；已识别的页不会重读。")
        # 这一拍写不进去（锁被别的进程占着）不能就把自动暂停丢掉：只有请求真的
        # 落盘才算已宣告，否则下一拍重写，安全停在锁释放后仍然生效。
        if update_runtime_state(
                job_id, on_timeout="skip", pause_requested=True,
                status="pausing", phase_label=streak_message,
                event=streak_message, event_name="scan_timeout_streak",
                event_visibility="user", event_category="lifecycle") is not RUNTIME_WRITE_SKIPPED:
            tracker["streak"] = True
            tracker["streak_message"] = streak_message
    pause_message = tracker.get("streak_message")
    runtime = load_runtime_state(job_id) or {}
    if (runtime.get("pause_requested") and not runtime.get("cancel_requested")
            and not tracker.get("streak")):
        # 已在途的页让它们读完并存进检查点；不再提交新页（page_gate 拦着）。
        save_job_state(job_id, state)
        if runtime.get("status") != "paused" and not tracker.get("pausing"):
            tracker["pausing"] = True
            update_runtime_state(
                job_id, on_timeout="skip", event="正在暂停：等正在识别的页完成", event_name="scan_pausing",
                event_visibility="user", event_category="lifecycle")
    _runtime_pause_checkpoint(job_id, paused_message=pause_message)
    if tracker.pop("pausing", False) or tracker.get("streak"):
        # 继续之后：检查点恢复的是暂停前的旧标签，让下一个 tick 重写进度。
        tracker["done"] = -1
        # 暂停期间用户可能换了视觉模型：没读的页改用新连接。
        _refresh_scan_provider(job_id, stream, state)
    if tracker.pop("streak", False):
        tracker.pop("streak_message", None)
        stream.clear_halt()  # 用户可能已换了视觉模型：重新计数，识别继续
    if _runtime_cancel_requested(job_id):
        raise RuntimeError("任务已请求取消")


def _advance_scan_stream(job_id, state, stream, *, filename, segmentation_mode,
                         ocr_mode, on_status=None):
    """等下一个窗口识别完并提交；返回新增翻译单元的区间（可能为空）。

    第一个窗口（还没有任何可译段落时）只要 ``first_window_pages`` 页，让译文尽早
    出现；之后每个窗口 ``window_pages`` 页。

    窗口大小以**已提交的页数**为基准（``previous_pages + window``），不跟识别线程
    的当前位置走：识别比主线程快时 ``stream.pages_done`` 可能已经远超一个窗口，
    按它算等于承诺「再识别 5 页就开始翻译」却实际等 25 页——识别越快用户等得越久；
    而且只要识别侧有人在等翻译侧（测试里的门、将来的背压），就会和这个目标成环，
    谁都不动（见 ``.loop/reports/M-3.md``）。目标已经达成时 ``wait_for_pages`` 立即
    返回，提交的就是此刻能定稿的全部段落。
    """
    previous_pages = int((state.get("streaming_ingest") or {}).get("pages_done") or 0)
    window = stream.window_pages if state.get("paras") else stream.first_window_pages
    target = previous_pages + window
    if on_status:
        # 文案里的页数与实际等待的阈值是同一个数：首窗就是 first_window_pages 页。
        on_status(f"【阶段一】视觉识别：{stream.pages_done}/{stream.pages_total} 页"
                  f"（识别满 {min(target, stream.pages_total)} 页就交给翻译）…")
    tracker = {"done": stream.pages_done, "retried": stream.pages_retried,
               "event_at": stream.pages_done}
    stream.wait_for_pages(
        target, on_tick=lambda done, total, retried: _scan_stream_tick(
            job_id, state, stream, tracker, done, total, retried))
    # The last window's usage can land after the final tick; fold it in once more.
    _merge_vision_usage(state, stream)
    snapshot = stream.snapshot()
    start, end = _commit_scan_stream(
        state, snapshot, filename=filename, facts=stream.facts,
        segmentation_mode=segmentation_mode, ocr_mode=ocr_mode,
        warnings=state.get("warnings") or [])
    if on_status:
        on_status(f"【阶段一】视觉识别：{snapshot['pages_done']}/{snapshot['pages_total']} 页，"
                  f"新增 {end - start} 句进入翻译")
    save_job_state(job_id, state)
    return start, end


def _extend_streaming_knowledge(job_id, state, start, end, *, auxiliary_config,
                                auxiliary_call, target_lang, auto_term,
                                enable_understanding, glossary, warnings):
    """新追加的一批翻译单元：补语义单元摘要、滚动全文概要，抽取新术语。

    已有单元和已有术语保持不动（只追加），批次划分因此对已翻部分保持稳定。
    新术语以「暂定」状态加入，与非严格模式下的自动术语一致。
    """
    paras = state.get("paras") or []
    if end <= start:
        return
    window = paras[start:end]
    if enable_understanding and state.get("understanding_done"):
        units = _context.build_semantic_units(window, None)
        prefix = f"s{start}"
        for unit in units:
            unit["unit_id"] = f"{prefix}-{unit['unit_id']}"
            unit["start_segment"] = int(unit["start_segment"]) + start
            unit["end_segment"] = int(unit["end_segment"]) + start
        digests, digest_warnings = _context.generate_section_digests(
            units, auxiliary_config["provider"], auxiliary_config["api_key"],
            auxiliary_config["model"], target_lang, call_llm=auxiliary_call)
        state["semantic_units"] = list(state.get("semantic_units") or []) + units
        state["section_digests"] = list(state.get("section_digests") or []) + digests
        synopsis, synopsis_warnings = _context.generate_document_synopsis(
            state["section_digests"], auxiliary_config["provider"],
            auxiliary_config["api_key"], auxiliary_config["model"], target_lang,
            call_llm=auxiliary_call)
        if synopsis.get("summary"):
            state["document_synopsis"] = synopsis
        for warning in list(digest_warnings) + list(synopsis_warnings):
            if warning not in warnings:
                warnings.append(warning)
        _context.write_understanding_artifacts(
            job_dir(job_id), state["semantic_units"], state["section_digests"],
            state.get("document_synopsis") or {})
    if auto_term:
        from folith.terminology import extract_auto_terms_v2
        entries, extract_warnings = extract_auto_terms_v2(
            window, target_lang, auxiliary_config["provider"],
            auxiliary_config["api_key"], auxiliary_config["model"],
            document_profile=state.get("document_profile"),
            section_digests=state.get("section_digests") or [],
            reserved_sources=[
                str(item.get("source") or "") for item in glossary
                if isinstance(item, dict) and str(item.get("source") or "").strip()],
            call_llm=auxiliary_call,
            cancel_check=lambda: _runtime_cancel_requested(job_id))
        known = {str(e.get("source") or "").casefold() for e in glossary}
        fresh = []
        for entry in normalize_glossary(entries):
            if entry["source"].casefold() in known:
                continue
            if entry["status"] == "candidate":
                entry["status"] = "provisional"
            known.add(entry["source"].casefold())
            fresh.append(entry)
        # 就地追加：翻译阶段持有的是同一个术语表列表。
        glossary.extend(fresh)
        state["glossary"] = glossary
        state["auto_term_entries"] = list(state.get("auto_term_entries") or []) + fresh
        state["auto_terms"] = {**(state.get("auto_terms") or {}),
                               **{e["source"]: e["target"] for e in fresh
                                  if str(e.get("target") or "").strip() and e.get("source_status") != "unapproved"}}
        for warning in extract_warnings:
            if warning not in warnings:
                warnings.append(warning)
    save_job_state(job_id, state)


def _run_job_pipeline_impl(job_id, filename, file_bytes, *, provider, api_key, model,
                     target_lang, auto_term, enable_report, translation_theory,
                     user_glossary=None, style_rules="", enable_review=True,
                     enable_annotate=True, use_tm=True,
                     strict_terminology_governance=False, mode=None,
                     research_settings=None, literature_sources=None,
                     delivery_config=None, batch_size=None, max_batch_chars=None,
                     batch_strategy=None, annotation_scheduler=None,
                     enable_understanding=None, reviewer_provider=None,
                     reviewer_api_key=None, reviewer_model=None,
                     reviewer_base_url=None, translator_base_url=None,
                     auxiliary_provider=None, auxiliary_api_key=None,
                     auxiliary_model=None, auxiliary_base_url=None,
                     knowledge_feedback_interval=None,
                     knowledge_feedback=True,
                     enable_source_cleanup=None,
                     reasoning_effort=None, source_cleanup_concurrency=None,
                     reasoning_mode=None, auxiliary_reasoning_mode=None,
                     ocr_workers=None, ocr_queue_size=None,
                     source_cleanup_confidence_threshold=None,
                     source_cleanup_max_retries=None,
                     source_cleanup_request_interval=None,
                     segmentation_mode=None,
                     translation_concurrency=None,
                     review_mode=None,
                     ocr_language=None, ocr_dpi=None, ocr_psm=None,
                     ocr_quality=None, ocr_mode=None, ocr_backend=None,
                     ocr_paddle_model=None, ocr_online=None,
                     on_status=None, on_caption=None):
    """执行单个文档的完整流程；每个里程碑实时落盘，刷新/重启后均可继续。

    strict_terminology_governance=True：翻译前建立文档画像，并要求自动候选
    术语完成审核/冻结。导入的锁定术语视为已固定，不会阻塞翻译。
    ``mode`` 仅保留给旧调用方；quality 映射到严格术语治理，quick 映射到关闭。
    ``auxiliary_*`` 可把画像、摘要、术语抽取与连续性观察路由到较低成本模型；
    不提供时沿用正文模型。``knowledge_feedback_interval`` 仅控制普通模式的
    批后连续性观察频率，严格审校模式仍逐批观察。
    """
    _ensure_output_dir()
    if translator_base_url is not None:
        set_llm_base_url(translator_base_url)
    set_llm_reasoning_effort(reasoning_effort)
    base = new_job_state(filename)
    state = {**base, **(load_job_state_for_write(job_id) or base)}  # 兼容旧版本状态缺字段
    state = _state_migration.migrate_state(state)
    if (_blocked := _book_bible_approval_state.gate_pipeline_state(job_id, state)) is not None: return _blocked
    effective_segmentation_mode = _source_segmentation_mode(
        state, segmentation_mode)
    previous_performance = state.get("performance")
    saved_runtime_config = state.get("pipeline_config") or {}
    ocr_online = _explicit_ocr_online(ocr_online, saved_runtime_config)
    if ocr_online is None and saved_runtime_config:
        _reconcile_vision_connection(job_id, state)
        saved_runtime_config = state.get("pipeline_config") or {}
    # Text-path thinking control, default OFF (nothing sent).  Resolved once the
    # auxiliary role's own model is known, below.
    effective_ocr_language, effective_ocr_dpi, effective_ocr_psm, \
        effective_ocr_quality, resolved_ocr = _effective_ocr_config(
            ocr_language, ocr_dpi, ocr_psm, saved_runtime_config, ocr_quality)
    effective_ocr_backend, effective_paddle_model, effective_online_descriptor, \
        effective_online_config = _effective_ocr_source(
            ocr_backend, saved_runtime_config, ocr_paddle_model=ocr_paddle_model,
            ocr_online=ocr_online, prefer_saved=bool(saved_runtime_config))
    if (effective_ocr_backend == "online" and not effective_online_descriptor
            and not load_ocr_online_config()):
        try:
            visual_base = _resolve_online_ocr_base_url(
                provider, translator_base_url or getattr(_LLM_CTX, "base_url", None) or "")
            effective_online_config = _ocr_online.OnlineOCRConfig(
                provider=provider, model=model, api_key=api_key, base_url=visual_base,
                credential_source="translation_profile",
                credential_owner=f"{provider}|{visual_base.rstrip('/')}",
                reasoning_mode=_follow_connection_thinking(
                    "translation_profile", provider, model,
                    _default_vision_reasoning(provider, model)),
                reasoning_effort=_follow_connection_effort(
                    "translation_profile", provider, model,
                    _default_vision_effort(provider, model)))
            effective_online_descriptor = effective_online_config.describe()
        except ValueError:
            pass  # A native document does not require a valid visual endpoint.
    effective_ocr_mode = normalize_ocr_mode(
        ocr_mode if ocr_mode is not None else saved_runtime_config.get("ocr_mode"))
    effective_source_language = str(
        state.get("source_lang")
        or (resolved_ocr.label if resolved_ocr else "") or "")
    effective_cleanup_concurrency = _runtime_int_option(
        source_cleanup_concurrency,
        saved_runtime_config.get("source_cleanup_concurrency"),
        "FOLIOTHREAD_LLM_CLEANUP_CONCURRENCY",
        _source_cleanup.DEFAULT_PARALLELISM, maximum=16)
    effective_ocr_workers = _runtime_int_option(
        ocr_workers, saved_runtime_config.get("ocr_workers"),
        "FOLIOTHREAD_OCR_WORKERS", OCR_WORKERS_DEFAULT, maximum=8)
    effective_ocr_queue_size = _runtime_int_option(
        ocr_queue_size, saved_runtime_config.get("ocr_queue_size"),
        "FOLIOTHREAD_OCR_QUEUE_SIZE", effective_ocr_workers * 2, maximum=32)
    effective_cleanup_confidence_threshold = _runtime_float_option(
        source_cleanup_confidence_threshold,
        saved_runtime_config.get("source_cleanup_confidence_threshold"),
        "FOLIOTHREAD_OCR_CONFIDENCE_THRESHOLD",
        OCR_CONFIDENCE_THRESHOLD_DEFAULT, maximum=100.0)
    effective_cleanup_max_retries = _runtime_int_option(
        source_cleanup_max_retries,
        saved_runtime_config.get("source_cleanup_max_retries"),
        "FOLIOTHREAD_LLM_CLEANUP_MAX_RETRIES",
        _source_cleanup.DEFAULT_MAX_RETRIES, minimum=0, maximum=6)
    effective_cleanup_request_interval = _runtime_float_option(
        source_cleanup_request_interval,
        saved_runtime_config.get("source_cleanup_request_interval"),
        "FOLIOTHREAD_LLM_CLEANUP_REQUEST_INTERVAL", 0.0, maximum=60.0)
    active_run = trace.start_run_for_state(
        job_id, state, file_bytes=file_bytes, filename=filename,
        target_lang=target_lang, output_dir=job_dir(job_id))
    # #220 E1: a resumed task already knows its dataset; feed the real numbers
    # now instead of leaving the report at "0 bytes, 0 source chars, 0 segments".
    # A fresh run is updated again right after segmentation.
    active_run.set_dataset_info(**_dataset_info_from_state(state, file_bytes=file_bytes))
    profiler = PipelineProfiler(
        job_dir(job_id) / "performance.json", run_id=active_run.run_id
    )

    def persist_performance(final_status=None):
        # Resuming a task after ingestion must not replace a useful prior
        # timing artifact with an empty run merely because later translation
        # stages do not touch the PDF profiler.
        if (isinstance(previous_performance, dict)
                and previous_performance.get("stages")
                and not profiler.snapshot().get("stages")):
            return previous_performance
        prof_res = profiler.persist()
        if final_status:
            trace.finish_run(job_id=job_id, status=final_status)
        return prof_res

    # An explicit UI-triggered source rescan is a checkpoint-only operation:
    # it must not fall through into profiling, terminology, or translation in
    # the same worker turn.  The request is persisted before the worker starts
    # so a browser refresh cannot lose the intent.
    if state.get("source_rescan_requested"):
        options = state.pop("source_rescan_options", {})
        state.pop("source_rescan_requested", None)
        save_job_state(job_id, state)
        return rescan_pdf_source(
            job_id, filename=filename, provider=provider, api_key=api_key,
            model=model, base_url=translator_base_url, on_status=on_status,
            max_batch_chars=(options.get("max_batch_chars")
                             if isinstance(options, dict) else None),
            max_batch_items=(options.get("max_batch_items")
                             if isinstance(options, dict) else None),
            parallelism=(options.get("parallelism", effective_cleanup_concurrency)
                         if isinstance(options, dict) else effective_cleanup_concurrency),
            ocr_workers=(options.get("ocr_workers") if isinstance(options, dict) else None),
            ocr_queue_size=(options.get("ocr_queue_size") if isinstance(options, dict) else None),
            confidence_threshold=(options.get("confidence_threshold")
                                  if isinstance(options, dict) else None),
            max_retries=(options.get("max_retries") if isinstance(options, dict) else None),
            request_interval_seconds=(options.get("request_interval_seconds")
                                      if isinstance(options, dict) else None),
            segmentation_mode=(options.get("segmentation_mode", segmentation_mode)
                               if isinstance(options, dict) else segmentation_mode),
            ocr_language=(options.get("ocr_language") if isinstance(options, dict) else None),
            ocr_dpi=(options.get("ocr_dpi") if isinstance(options, dict) else None),
            ocr_psm=(options.get("ocr_psm") if isinstance(options, dict) else None),
            ocr_quality=(options.get("ocr_quality") if isinstance(options, dict) else None),
            ocr_mode=(options.get("ocr_mode") if isinstance(options, dict) else None),
            ocr_backend=(options.get("ocr_backend") if isinstance(options, dict) else None),
            ocr_paddle_model=(options.get("ocr_paddle_model")
                              if isinstance(options, dict) else None),
            ocr_online=(options.get("ocr_online") if isinstance(options, dict) else None),
            _allow_active=True)

    # ---- 项目记忆注入（蓝图 §3.2 的跨任务复用）----
    # 必须在 state/pipeline_config 定型之前完成，否则 state["style_rules"] 与
    # 运行时实际使用的风格会不一致（存储值与实际值分叉）。
    # 只对尚未开始工作的任务注入：进行中的任务不能因为项目记忆变化而改术语。
    project_entries: list = []; project_style = ""
    if not state.get("glossary") and not str(state.get("glossary_frozen") or ""):
        project_entries, project_style, project_meta = _project_memory_injection(
            state, target_lang=target_lang)
        if project_entries or project_style:
            known = {str(e.get("source") or "").casefold()
                     for e in normalize_glossary(list(user_glossary or []))}
            added = [e for e in project_entries
                     if str(e.get("source") or "").casefold() not in known]
            user_glossary = list(user_glossary or []) + added
            state["project_memory"] = {
                **project_meta,
                "injected_entry_ids": [e["id"] for e in added],
                "injected_at": _project_now_iso(),
            }

    # 文学作品沿用了产品默认（学术）风格时，恢复运行沿用此前的自动切换。
    from folith import privacy_mode as _privacy_mode, style_profile as _style_profile
    task_started = any(state.get(k) for k in ("pipeline_config", "p1_done", "p2_done"))
    def resolve_style(base_rules, **kwargs):
        if not project_style: return _resolve_auto_literary_style(state, base_rules, started=task_started, **kwargs)
        probe = _resolve_auto_literary_style(dict(state), base_rules, started=task_started)
        if _style_profile.LITERARY_ZH_BLOCK in probe:
            return _style_profile.merge_user_style_rules(_resolve_auto_literary_style(
                state, base_rules, started=task_started, **kwargs), project_style)
        return _resolve_auto_literary_style(state, _style_profile.merge_user_style_rules(
            base_rules, project_style), started=task_started, **kwargs)
    _privacy_mode.on_pipeline_start(job_id, state)
    base_style_rules = style_rules; style_rules = resolve_style(base_style_rules)
    previous_target_lang = str(state.get("target_lang") or "")
    previous_style_rules = str(state.get("style_rules") or "")
    review_required = bool(state.get("translation_core_review_required")) \
        if state.get("p2_done") else bool(enable_review)
    saved_understanding = (state.get("pipeline_config") or {}).get(
        "enable_understanding")
    saved_source_cleanup = (state.get("pipeline_config") or {}).get(
        "enable_source_cleanup")
    is_pdf_for_config = str(filename or state.get("filename") or "").lower().endswith(".pdf")
    if mode is not None:
        strict_terminology_governance = mode == "quality"
    primary_base_url = (translator_base_url
                        or getattr(_LLM_CTX, "base_url", None) or "")
    translator_config = _model_roles.normalize_role_config(
        None, fallback_provider=provider, fallback_model=model,
        fallback_api_key=api_key, fallback_base_url=primary_base_url)
    resolved_reviewer_provider = reviewer_provider or provider
    reviewer_config = _model_roles.normalize_role_config(
        {
            "provider": reviewer_provider,
            "model": reviewer_model,
            "api_key": reviewer_api_key,
            "base_url": reviewer_base_url,
        },
        fallback_provider=provider, fallback_model=model,
        # 另一个服务商的审校连接不借用正文模型的密钥（那把钥匙不属于它的地址）。
        fallback_api_key=(api_key if resolved_reviewer_provider == provider else ""),
        fallback_base_url=(primary_base_url
                           if resolved_reviewer_provider == provider else ""))
    saved_auxiliary = state.get("auxiliary_config") or {}
    if (saved_auxiliary and not auxiliary_api_key and saved_auxiliary.get("provider")
            and (saved_auxiliary.get("provider"), (saved_auxiliary.get("base_url") or "").rstrip("/"))
            != (provider, str(primary_base_url or "").rstrip("/"))):
        # 任务里记着一个辅助连接（只存了地址，没存密钥）：密钥必须取自拥有这个地址的
        # 已保存连接；找不到就放弃这个辅助连接、整体回到正文模型，绝不把正文模型的
        # 密钥发到另一个服务的地址。
        try:
            _aux_base = _resolve_online_ocr_base_url(
                saved_auxiliary["provider"], saved_auxiliary.get("base_url") or "")
            _aux_found = credential_for_endpoint(saved_auxiliary["provider"], _aux_base)
        except ValueError:
            _aux_found = None
        if _aux_found:
            auxiliary_api_key = _aux_found[0]
        else:
            saved_auxiliary = {}
    resolved_auxiliary_provider = (auxiliary_provider
                                   or saved_auxiliary.get("provider") or provider)
    auxiliary_config = _model_roles.normalize_role_config(
        {
            "provider": auxiliary_provider or saved_auxiliary.get("provider"),
            "model": auxiliary_model or saved_auxiliary.get("model"),
            "api_key": auxiliary_api_key,
            "base_url": auxiliary_base_url or saved_auxiliary.get("base_url"),
        },
        fallback_provider=provider, fallback_model=model,
        fallback_api_key=api_key,
        fallback_base_url=(primary_base_url
                           if resolved_auxiliary_provider == provider else ""))
    # Text-path thinking control, default OFF (nothing sent).  The connection's
    # switch feeds both roles: leaving auxiliary on its provider default just
    # moves the wall clock from the translator to the auxiliary calls.  It only
    # crosses over when the auxiliary model is the same kind, which is why this
    # waits for auxiliary_config above.
    effective_reasoning_mode, effective_aux_reasoning_mode = _job_reasoning_modes(
        reasoning_mode, auxiliary_reasoning_mode, _connection_thinking_mode(),
        saved_runtime_config,
        auxiliary_target=(auxiliary_config["provider"], auxiliary_config["model"]),
        translator_target=(provider, model))
    set_llm_reasoning_modes(effective_reasoning_mode, effective_aux_reasoning_mode)
    understanding_runtime_config = _model_roles.public_role_config(auxiliary_config)
    has_fallback_digests = any(
        isinstance(item, dict) and item.get("status") == "deterministic_fallback"
        for item in state.get("section_digests") or [])
    retry_failed_understanding = bool(
        state.get("understanding_retry_requested") or (state.get("understanding_done")
        and has_fallback_digests
        and state.get("understanding_runtime_config") != understanding_runtime_config))
    pipeline_config = {
        "target_lang": target_lang,
        "auto_term": bool(auto_term),
        "enable_report": bool(enable_report),
        "translation_theory": translation_theory,
        "style_rules": style_rules,
        "enable_review": bool(enable_review),
        "enable_annotate": bool(enable_annotate),
        "use_tm": bool(use_tm),
        "strict_terminology_governance": bool(strict_terminology_governance),
        # 每批知识反馈开关随任务保存：快速档关闭，恢复时沿用。
        "knowledge_feedback": bool(knowledge_feedback),
        # 批次参数随任务保存：恢复任务必须沿用原配置，否则同一任务的批次划分
        # 会在中途变化。
        "batch_size": int(batch_size or BATCH_SIZE),
        "max_batch_chars": int(max_batch_chars or TRANSLATION_MAX_BATCH_CHARS),
        "enable_understanding": enable_understanding,
        "reasoning_effort": (str(reasoning_effort or "").strip().lower()
                              if str(reasoning_effort or "").strip().lower()
                              in _REASONING_EFFORT_VALUES else ""),
        "translator": _model_roles.public_role_config(translator_config),
        "reviewer": _model_roles.public_role_config(reviewer_config),
    }
    _book_bible_proposal_producer.apply_pipeline_config(state, saved_runtime_config, pipeline_config)
    # Recorded only when opted in, so old task snapshots stay byte-compatible.
    if effective_reasoning_mode != "provider_default":
        pipeline_config["reasoning_mode"] = effective_reasoning_mode
    if effective_aux_reasoning_mode != "provider_default":
        pipeline_config["auxiliary_reasoning_mode"] = effective_aux_reasoning_mode
    # Auxiliary work (profile, synopsis, glossary observation) can use a
    # cheaper model without changing the authoritative translator/reviewer.
    # Keep this outside the historical pipeline_config shape unless explicitly
    # configured, so old task snapshots remain byte-for-byte compatible.
    auxiliary_explicit = any(
        value is not None and str(value).strip()
        for value in (auxiliary_provider, auxiliary_model, auxiliary_base_url)
    )
    if auxiliary_explicit or saved_auxiliary:
        state["auxiliary_config"] = _model_roles.public_role_config(auxiliary_config)
    if knowledge_feedback_interval is not None:
        try:
            normalized_feedback_interval = max(1, int(knowledge_feedback_interval))
        except (TypeError, ValueError):
            normalized_feedback_interval = 1
        pipeline_config["knowledge_feedback_interval"] = normalized_feedback_interval
    if translation_concurrency is not None or "translation_concurrency" in saved_runtime_config:
        pipeline_config["translation_concurrency"] = _runtime_int_option(
            translation_concurrency,
            saved_runtime_config.get("translation_concurrency"),
            "FOLIOTHREAD_TRANSLATION_CONCURRENCY",
            DEFAULT_TRANSLATION_CONCURRENCY,
            minimum=1,
            maximum=16,
        )
    if segmentation_mode is not None or "segmentation_mode" in saved_runtime_config:
        pipeline_config["segmentation_mode"] = effective_segmentation_mode
    # 组批方式随任务保存（Phase 3 显式合同）：已经开译、却没有记录过组批方式的
    # 老任务沿用每批 4 句，恢复时不换批次划分；桌面合同现在显式给出策略（与旧
    # 推断一致）；其余新任务用当前默认（按自然段）。
    pipeline_config["batch_strategy"] = _resolve_entry_batch_strategy(
        saved_runtime_config.get("batch_strategy"), batch_strategy,
        has_pairs=bool(state.get("pairs")),
        has_batch_args=bool(batch_size or max_batch_chars))
    # Runtime rollout control: an explicit per-run choice can roll a saved C4
    # task back to C2 or the ordered refill algorithm without losing its cursor.
    pipeline_config["annotation_scheduler"] = _normalize_annotation_scheduler(
        annotation_scheduler if annotation_scheduler is not None
        else saved_runtime_config.get("annotation_scheduler"))
    state["pipeline_config"] = pipeline_config
    state.setdefault("llm_usage", _usage.empty_usage())
    auxiliary_call = _model_roles.make_role_call(
        _usage.tracked_call(call_llm, state["llm_usage"], role="auxiliary"),
        auxiliary_config, job_id=job_id)
    state.update(
        target_lang=target_lang, auto_term_enabled=bool(auto_term),
        report_enabled=bool(enable_report), theory=translation_theory,
        style_rules=style_rules, enable_review=bool(enable_review),
        enable_annotate=bool(enable_annotate), use_tm=bool(use_tm),
        provider=provider, model=model,
        translation_core_review_required=review_required,
        translator_config=_model_roles.public_role_config(translator_config),
        reviewer_config=_model_roles.public_role_config(reviewer_config),
    )
    if state.get("p2_done") and review_required and (
            previous_target_lang != str(target_lang or "")
            or previous_style_rules != str(style_rules or "")):
        _invalidate_translation_reviews(
            state, list(range(len(state.get("pairs") or []))),
            "target language or style review context changed")
        _invalidate_final_delivery_state(state)
    if delivery_config is not None:
        state["delivery_config"] = normalize_delivery_config(
            delivery_config, enable_report=enable_report,
            enable_annotate=enable_annotate)
    elif state.get("delivery_config"):
        state["delivery_config"] = normalize_delivery_config(
            state["delivery_config"], enable_report=enable_report,
            enable_annotate=enable_annotate)
    if enable_understanding is None:
        if isinstance(saved_understanding, bool):
            # A resumed task keeps the decision it was created with.  This is
            # important for old Quick jobs whose legacy state has no new flag.
            enable_understanding = saved_understanding
        elif state.get("p1_done") or state.get("p2_done"):
            # Legacy in-progress jobs had no understanding pass outside strict
            # terminology governance; do not unexpectedly add API cost on resume.
            enable_understanding = bool(
                state.get("profile_done") or state.get("understanding_done")
                or state.get("quality_mode"))
        else:
            # New tasks: Quick skips it; Standard and Academic keep it enabled.
            enable_understanding = mode != "quick"
    retry_failed_understanding = bool(
        state.get("understanding_retry_requested") or (enable_understanding and state.get("understanding_done")
        and has_fallback_digests
        and state.get("understanding_runtime_config") != understanding_runtime_config))
    if enable_source_cleanup is None:
        if isinstance(saved_source_cleanup, bool):
            enable_source_cleanup = saved_source_cleanup
        else:
            enable_source_cleanup = str(filename or "").lower().endswith(".pdf")
    pipeline_config["enable_understanding"] = bool(enable_understanding)
    # Source cleanup is automatically enabled for PDF jobs.  Persist the key
    # only for PDF tasks (or an explicit opt-in) so legacy DOCX pipeline
    # configurations retain their stable shape.
    if is_pdf_for_config or enable_source_cleanup:
        pipeline_config["enable_source_cleanup"] = bool(enable_source_cleanup)
        pipeline_config.update({
            "source_cleanup_concurrency": effective_cleanup_concurrency,
            "ocr_workers": effective_ocr_workers,
            "ocr_queue_size": effective_ocr_queue_size,
            "source_cleanup_confidence_threshold": effective_cleanup_confidence_threshold,
            "source_cleanup_max_retries": effective_cleanup_max_retries,
            "source_cleanup_request_interval": effective_cleanup_request_interval,
            # The explicit OCR language contract travels with the task, so a
            # resume re-OCRs with the same language / direction / DPI / PSM.
            "ocr_language": effective_ocr_language or "",
            "ocr_language_engine_code": (
                resolved_ocr.engine_code if resolved_ocr else ""),
            "ocr_language_label": resolved_ocr.label if resolved_ocr else "",
            "ocr_text_direction": resolved_ocr.direction if resolved_ocr else "",
            "ocr_dpi": effective_ocr_dpi,
            "ocr_psm": effective_ocr_psm,
            "ocr_quality": effective_ocr_quality,
            "ocr_backend": effective_ocr_backend,
            "ocr_mode": effective_ocr_mode,
            "ocr_paddle_model": effective_paddle_model,
        })
        if effective_online_descriptor:
            pipeline_config["ocr_online"] = dict(effective_online_descriptor)
        else:
            pipeline_config.pop("ocr_online", None)
        if isinstance(saved_runtime_config.get("ocr_online_choice"), dict):
            # 用户对「原连接 / 当前连接」的选择随任务保存，下次续跑不再重复询问。
            pipeline_config["ocr_online_choice"] = dict(saved_runtime_config["ocr_online_choice"])
    else:
        pipeline_config.pop("enable_source_cleanup", None)
    state["pipeline_config"] = pipeline_config
    active_run.record_run_configuration({**pipeline_config, "auxiliary": auxiliary_config,
                                         "reasoning_mode": effective_reasoning_mode,
                                         "auxiliary_reasoning_mode": effective_aux_reasoning_mode},
                                        resume=bool(saved_runtime_config))
    state["quality_mode"] = bool(strict_terminology_governance)
    state["ocr_language"] = effective_ocr_language or ""
    state["ocr_mode"] = effective_ocr_mode
    state["ocr_config"] = {
        "ocr_language": effective_ocr_language or "",
        "ocr_language_engine_code": resolved_ocr.engine_code if resolved_ocr else "",
        "ocr_language_label": resolved_ocr.label if resolved_ocr else "",
        "ocr_text_direction": resolved_ocr.direction if resolved_ocr else "",
        "ocr_dpi": effective_ocr_dpi,
        "ocr_psm": effective_ocr_psm,
        "ocr_quality": effective_ocr_quality,
        "ocr_backend": effective_ocr_backend,
        "ocr_mode": effective_ocr_mode,
        "ocr_paddle_model": effective_paddle_model,
        "ocr_online": dict(effective_online_descriptor or {}),
    }
    # Persist the selected mode before extraction starts.  If the worker is
    # cancelled while rasterizing/OCRing, the resumed call keeps the same CAT
    # contract even when the process environment or UI defaults changed.
    if (not state.get("p1_done")
            or (not state.get("source_cleanup_done")
                and not (state.get("segmentation") or {}).get("mode"))):
        state.setdefault("segmentation", {})["mode"] = effective_segmentation_mode
        state.setdefault("segmentation", {})["locked"] = True
    warnings = state.setdefault("warnings", [])

    if enable_report:
        from folith import academic_writer
        academic_writer.prepare_academic_inputs(
            state, translation_theory, research_settings, literature_sources)
        academic_writer.sync_versions(state)
    save_job_state(job_id, state)

    # 术语依赖失效：必须在“全部完成”早退之前执行，
    # 否则冻结术语表变更后的旧译文会继续以 reviewed/final/TM 状态存在。
    state, stale_segs = _apply_glossary_staleness(state, job_id)
    if stale_segs:
        save_job_state(job_id, state)

    # Legacy PDF tasks created before the source-cleanup checkpoint may already
    # have partial translation pairs.  Re-run the source stage once before
    # continuing, then invalidate every artifact derived from the old text so
    # translations cannot be silently paired with corrected source segments.
    is_pdf = str(filename or state.get("filename") or "").lower().endswith(".pdf")
    if (state.get("p1_done") and not state.get("source_cleanup_done")
            and is_pdf and enable_source_cleanup and not state.get("p2_done")
            and (state.get("extraction_report") or {}).get("semantic_source") not in {"vlm", "mixed"}):
        legacy_source = list(state.get("source_paras") or state.get("paras") or [])
        legacy_segments = list(state.get("paras") or [])
        if legacy_source:
            if on_status:
                on_status("【阶段一】恢复 LLM 原文纠错与断行整理…")
            extraction = state.get("extraction_report") or {}
            cleaned, cleanup_meta, cleanup_warnings = cleanup_source_paragraphs(
                legacy_source, provider, api_key, model,
                native_text_layer=extraction.get("semantic_source") == "native_pdf",
                confidence_by_index=(extraction.get("ocr") or {}).get("paragraph_confidences"),
                on_progress=on_status,
                parallelism=effective_cleanup_concurrency,
                confidence_threshold=effective_cleanup_confidence_threshold,
                checkpoint_dir=job_dir(job_id),
                cancel_check=lambda: _runtime_cancel_requested(job_id),
                max_retries=effective_cleanup_max_retries,
                request_interval_seconds=effective_cleanup_request_interval,
                profiler=profiler,
                ocr_language=effective_ocr_language or "",
                source_language=(resolved_ocr.label if resolved_ocr else ""),
                text_direction=(resolved_ocr.direction if resolved_ocr else ""),
                ocr_engine_code=(resolved_ocr.engine_code if resolved_ocr else ""),
                ocr_backend=(((state.get("extraction_report") or {}).get("ocr") or {}).get("actual_engine") or effective_ocr_backend))
            segments, segmentation_meta = _apply_source_segmentation(
                state, cleaned, mode=effective_segmentation_mode, cleanup_meta=cleanup_meta)
            state["source_paras"] = legacy_source
            state["paras"] = segments
            state["segmentation"] = segmentation_meta
            state["source_cleanup"] = cleanup_meta
            state["source_cleanup_done"] = True
            for warning in cleanup_warnings:
                if warning not in warnings:
                    warnings.append(warning)
                _append_runtime_technical_log(job_id, f"source cleanup: {warning}")
            # A sentence split changes the positional source/pair contract even
            # when the OCR cleanup text itself is byte-for-byte unchanged.
            if cleaned != legacy_source or segments != legacy_segments:
                cleanup_meta["previous_pair_count"] = len(state.get("pairs") or [])
                _reset_source_dependent_state(state, job_id=job_id)
                state["paras"] = segments
                state["source_paras"] = legacy_source
                state["source_paragraphs"] = list(cleaned)
                state["segmentation"] = segmentation_meta
                state["source_cleanup"] = cleanup_meta
                state["source_cleanup_done"] = True
            # Deterministic non-translatable admission runs after any source
            # reset, so its exclusion ledger is never discarded with the old
            # translation contract.
            _auto_exclude_non_translatable_segments(job_id, state)
            # #28：译前选定的范围排除在翻译单元建好这一刻落账（无计划时为空操作）。
            apply_scope_exclusion_plan(job_id, state)
            state["source_quality_gate"] = _audit_source_quality_for_state(state)
            cleanup_meta.update({
                "paragraph_count": len(cleaned),
                "segment_count": len(state.get("paras") or []),
            })
            state["p1_done"] = True
            save_job_state(job_id, state)

    # 已完成但缺页的扫描书：继续 / 重跑时重新打开识别流，补读失败的页。
    _reopen_scan_stream_for_failed_pages(state)

    # Whole-book consistency review is a post-translation checkpoint.  Run it
    # before the completed-task fast path as well, so older jobs that already
    # have p2_done can receive the upgrade once without repeating it later.
    if state.get("p2_done"):
        state = _run_targeted_final_review(
            job_id, state, reviewer_config, target_lang, style_rules,
            enable_review=enable_review, on_status=on_status)

    # 全部完成 -> 直接返回
    if state["p1_done"] and state["p2_done"] and (not enable_report or state["p3_done"]) \
            and (not enable_annotate or state.get("annotations_done")) \
            and not retry_failed_understanding:
        state["stage"] = _state_migration.derive_stage(state)
        state["performance"] = persist_performance()
        save_job_state(job_id, state)
        return state

    # ---------------- 阶段一（整本扫描书）：边识别边翻译 ----------------
    scan_stream = None

    def _current_vision_config(current_state):
        """继续时当下应使用的视觉连接（任务钉住的连接若与当前不同，按用户的选择取舍）。"""
        if ocr_online is not None:
            return effective_online_config
        _reconcile_vision_connection(job_id, current_state)
        fresh = _effective_ocr_source(
            ocr_backend, current_state.get("pipeline_config") or {},
            ocr_paddle_model=ocr_paddle_model, ocr_online=ocr_online,
            prefer_saved=bool(current_state.get("pipeline_config")))[3]
        return fresh or effective_online_config

    streaming_status = (state.get("streaming_ingest") or {}).get("status")
    if not state.get("p2_done") and (
            streaming_status == "running"
            or (not state["p1_done"] and not state.get("source_paras"))):
        if file_bytes is None:
            file_bytes = load_source(job_id)
        if streaming_status == "running" or _streaming_scan_eligible(
                filename, file_bytes, ocr_mode=effective_ocr_mode,
                ocr_backend=effective_ocr_backend,
                strict_terminology_governance=strict_terminology_governance):
            if file_bytes is None:
                raise ValueError("缺少源文件，请重新上传后再继续")
            try:
                save_source(job_id, file_bytes)
            except Exception:
                pass
            if on_status:
                from folith import streaming_ingest as _streaming_ingest
                on_status(
                    f"【阶段一】视觉识别（边识别边翻译：先识别 {_streaming_ingest.FIRST_WINDOW_PAGES} 页"
                    f"即开始翻译，之后每 {_streaming_ingest.DEFAULT_WINDOW_PAGES} 页交给翻译一次）…")
            scan_stream = _start_scan_stream(
                job_id, filename, file_bytes, online_config=effective_online_config,
                source_language=effective_source_language,
                ocr_language=effective_ocr_language, ocr_psm=effective_ocr_psm,
                failed_pages=(state.get("streaming_ingest") or {}).get("failed_pages"),
                committed_paragraphs=state.get("source_paragraphs"),
                online_config_resolver=_current_vision_config)
            registry = _SCAN_STREAMS.get()
            if registry is not None:
                registry.append(scan_stream)
            _advance_scan_stream(
                job_id, state, scan_stream, filename=filename,
                segmentation_mode=effective_segmentation_mode,
                ocr_mode=effective_ocr_mode, on_status=on_status)
            # 开头几十页可能全是图（封面、插图）：一直等到有可译的文字。
            while not state.get("paras") and not scan_stream.finished:
                _advance_scan_stream(
                    job_id, state, scan_stream, filename=filename,
                    segmentation_mode=effective_segmentation_mode,
                    ocr_mode=effective_ocr_mode, on_status=on_status)
            if not state.get("paras"):
                raise ValueError(f"未提取到有效文本：{_NO_TEXT_REASON}")
            # 视觉识别流不走本地大纲坐标；万一存在译前计划，这里会把它记为
            # 未应用并告警，而不是让计划静默滞留。
            apply_scope_exclusion_plan(job_id, state)
            state["p1_done"] = True
            save_job_state(job_id, state)

    # ---------------- 阶段一：排版清洗 ----------------
    if not state["p1_done"]:
        if file_bytes is None:
            file_bytes = load_source(job_id)
        if file_bytes is not None:
            try:
                save_source(job_id, file_bytes)
            except Exception:
                pass

        if state.get("source_paras"):
            raw_paragraphs = list(state.get("source_paras") or [])
            paragraphs = list(raw_paragraphs)
            extraction_warnings = []
            extraction_report = state.get("extraction_report") or {}
        else:
            if file_bytes is None:
                raise ValueError("缺少源文件，请重新上传后再继续")
            if on_status:
                on_status("【阶段一】排版解析与段落重建（确定性提取）...")

            # One extraction path for every format: the same call that produces the
            # paragraphs also produces the import-scope report, so a DOCX table can
            # never be dropped silently just because the pipeline took a shortcut.
            paragraphs, extraction_warnings, extraction_report = \
                extract_document_paragraphs_with_report(
                    filename, file_bytes, ocr_max_pages=None, on_progress=on_status,
                    profiler=profiler, checkpoint_dir=job_dir(job_id),
                    ocr_workers=effective_ocr_workers,
                    ocr_queue_size=effective_ocr_queue_size,
                    cancel_check=lambda: _runtime_cancel_requested(job_id),
                    profile_cache_dir=ocr_profile_cache_dir(file_bytes),
                    ocr_language=effective_ocr_language,
                    ocr_dpi=effective_ocr_dpi,
                    ocr_psm=effective_ocr_psm,
                    ocr_mode=effective_ocr_mode,
                    ocr_backend=effective_ocr_backend,
                    ocr_paddle_model=effective_paddle_model,
                    ocr_online_config=effective_online_config,
                    source_language=effective_source_language)

            raw_paragraphs = list(paragraphs)
            # Persist the extraction boundary before remote cleanup starts.  If the
            # process is cancelled while waiting for a model, OCR pages and cleanup
            # batches can resume from their own checkpoints without losing the raw
            # source audit trail.
            state["source_paras"] = raw_paragraphs
            state["extraction_report"] = extraction_report
            save_job_state(job_id, state)
        cleanup_meta = {
            "status": "skipped",
            "input_count": len(raw_paragraphs),
            "output_count": len(raw_paragraphs),
        }
        cleanup_warnings = []
        # 只有整份由视觉模型读出（vlm）才跳过整理。混合 PDF 的文字层页面同样有断行
        # 和残片，必须整理；视觉模型读出的段由约束冻结（见 cleanup_constraints）。
        # 以前 mixed 也整体跳过，于是一本只有几页扫描页的书，正文每一行都成了一段。
        if extraction_report.get("semantic_source") == "vlm":
            cleanup_meta["reason"] = "vlm_semantics_no_ocr_repair"
        if (filename.lower().endswith(".pdf") and enable_source_cleanup and paragraphs
                and extraction_report.get("semantic_source") != "vlm"):
            if on_status:
                on_status("【阶段一】LLM 原文纠错与断行整理…")
            paragraphs, cleanup_meta, cleanup_warnings = cleanup_source_paragraphs(
                raw_paragraphs, provider, api_key, model,
                **_cleanup_constraints(extraction_report, len(raw_paragraphs)),
                native_text_layer=extraction_report.get("semantic_source") in {"native_pdf", "mixed"},
                on_progress=on_status,
                parallelism=effective_cleanup_concurrency,
                confidence_by_index=((extraction_report.get("ocr") or {}).get(
                    "paragraph_confidences") if isinstance(extraction_report, dict) else None),
                confidence_threshold=effective_cleanup_confidence_threshold,
                checkpoint_dir=job_dir(job_id),
                cancel_check=lambda: _runtime_cancel_requested(job_id),
                max_retries=effective_cleanup_max_retries,
                request_interval_seconds=effective_cleanup_request_interval,
                profiler=profiler,
                ocr_language=effective_ocr_language or "",
                source_language=(resolved_ocr.label if resolved_ocr else ""),
                text_direction=(resolved_ocr.direction if resolved_ocr else ""),
                ocr_engine_code=(resolved_ocr.engine_code if resolved_ocr else ""),
                ocr_backend=((extraction_report.get("ocr") or {}).get("actual_engine") or effective_ocr_backend))
        elif profiler is not None:
            reason = ("vlm_semantics_no_ocr_repair" if extraction_report.get("semantic_source")
                      == "vlm" else "source_cleanup_disabled")
            profiler.skipped("deterministic_cleanup", metadata={"reason": reason})
            profiler.skipped("llm_cleanup", metadata={"reason": reason})

        for warning in extraction_warnings:
            if warning not in warnings:
                warnings.append(warning)
            _append_runtime_technical_log(job_id, f"document extraction: {warning}")
        for warning in cleanup_warnings:
            if warning not in warnings:
                warnings.append(warning)
            _append_runtime_technical_log(job_id, f"source cleanup: {warning}")
        if not paragraphs:
            save_job_state(job_id, state)
            detail = (extraction_failure_detail(extraction_warnings)
                      if extraction_warnings else _NO_TEXT_REASON)
            raise ValueError(f"未提取到有效文本：{detail}")
        cleaned_paragraphs = list(paragraphs)
        segments, segmentation_meta = _apply_source_segmentation(
            state, cleaned_paragraphs, mode=effective_segmentation_mode,
            cleanup_meta=cleanup_meta)
        state["paras"] = segments
        # 清洗映射（output_input_indices）必须在任何排除/计划应用之前落位：
        # 译前范围计划要经"原始段落 → 清洗段落 → 翻译单元"映射定位，读的就是
        # 这份 cleanup 元数据。cleanup_meta 随后还会被原地补充计数，同一对象。
        state["source_cleanup"] = cleanup_meta
        state["source_cleanup_done"] = True
        # Segments the system can already prove are not translatable leave the
        # working set before the translation contract is built, so they never
        # become a translation request, a review obligation or a delivery
        # notice.
        _auto_exclude_non_translatable_segments(job_id, state)
        # #28：开始前选定的范围排除在这里落进排除账本——被排除的章节在第一次
        # 模型调用之前就移出工作列表，不产生付费调用。
        apply_scope_exclusion_plan(job_id, state)
        segments = state.get("paras") or []
        from folith.source_update.anchors import record_segment_source_anchors
        record_segment_source_anchors(state, filename, file_bytes, segments)
        state["source_cleanup"].update({
            "paragraph_count": len(cleaned_paragraphs),
            "segment_count": len(segments),
        })
        # #220 E1: this is the first point a fresh run knows the real volume;
        # update the recorder so the report is not left with placeholder zeros.
        active_run.set_dataset_info(**_dataset_info_from_state(state, file_bytes=file_bytes))
        if on_status:
            on_status(f"【阶段一】按句构建翻译单元（0/{len(segments)} 句）…")
        segment_stage = profiler.start_stage(
            "segment_build", concurrency=1, item_count=len(segments),
            metadata={
                "source": "document_ir" if extraction_report.get("semantic_source") in {"vlm", "mixed"} else "cleaned_paragraphs",
                "mode": segmentation_meta.get("mode"),
                "paragraph_count": len(cleaned_paragraphs),
            }
        ) if profiler is not None else None
        state["source_quality_gate"] = _audit_source_quality_for_state(state)
        if segment_stage is not None:
            for index in range(len(segments)):
                segment_stage.item(index, segment_stage.started_monotonic,
                                   metadata={"kind": "segment"})
            segment_stage.finish(status="completed")
        if on_status:
            on_status(f"【阶段一】按句构建翻译单元（{len(segments)}/{len(segments)} 句）…")
        if filename.lower().endswith(".pdf"):
            if file_bytes is not None:
                try:
                    with _lazy("fitz").open(stream=file_bytes, filetype="pdf") as source_pdf:
                        state["source_page_count"] = source_pdf.page_count
                except Exception:
                    pass
            elif not state.get("source_page_count"):
                pages = ((extraction_report or {}).get("extracted") or {}).get("pages")
                if pages:
                    state["source_page_count"] = pages
                elif "total_pages" in ((extraction_report or {}).get("ocr") or {}):
                    state["source_page_count"] = extraction_report["ocr"]["total_pages"]
        state["p1_done"] = True
        if file_bytes is not None:
            try:
                save_source(job_id, file_bytes)  # 留存源文件，刷新后无需重新上传
            except Exception:
                pass
        for required_stage in ("pdf_classify", "layout_recovery", "rasterize", "ocr",
                               "deterministic_cleanup", "llm_cleanup", "segment_build"):
            if profiler.get(required_stage) is None:
                profiler.skipped(required_stage, metadata={"reason": "not_applicable"})
        state["performance"] = profiler.persist()
        save_job_state(job_id, state)

    if _runtime_cancel_requested(job_id):
        raise RuntimeError("任务已请求取消")

    # 未能映射的排除意图仍由用户持有：不能只留警告便对该范围发起翻译。
    if (state.get("scope_exclusion_plan") or {}).get("entries"):
        raise RuntimeError("译前范围排除未能应用，已停止翻译。请打开翻译范围，"
                           "调整范围或撤下未应用的排除计划后再继续。")

    # ---------------- 阶段 1.2：文档画像（长文理解；失败仅警告，不阻断） ----------------
    if enable_understanding and not state.get("profile_done"):
        if _runtime_cancel_requested(job_id):
            raise RuntimeError("任务已请求取消")
        if on_status:
            on_status("【阶段1.2】文档画像（分布式采样 + 结构化校验）...")
        from folith.document_profile import profile_document
        # 用途标注（#167）：画像阶段的模型调用在事件里说清自己。
        with llm_call_purpose("文档画像", operation_id="understanding"):
            profile, profile_warnings = profile_document(
                state["paras"], auxiliary_config["provider"],
                auxiliary_config["api_key"], auxiliary_config["model"], target_lang,
                call_llm=auxiliary_call,
                cancel_check=lambda: _runtime_cancel_requested(job_id))
        state["document_profile"] = profile
        # 失败不把这一步标成"已完成"：连接/额度修好之后，用户重跑任务时这一步必须
        # 还有机会补上。此前失败也写 True，画像就永久停在"已跳过"（#49）。
        state["profile_done"] = bool(profile)
        state["profile_warnings"] = list(profile_warnings)
        for w in profile_warnings:
            if w not in warnings:
                warnings.append(w)
            if on_caption:
                on_caption(w)
        if on_caption and profile:
            on_caption(f"文档画像完成：领域「{profile.get('domain') or '未知'}」"
                       f"· 文本类型「{profile.get('genre') or '未知'}」")
        elif on_caption:
            on_caption("文档画像失败，已跳过（可在 UI 中人工填写）。")
        save_job_state(job_id, state)

    # 画像确认是文学作品、而风格仍是产品默认的学术规则时，在翻译开始前换成
    # 「文学表达」：默认规则要求专名保留原文、保持学术书面语，用在小说上会
    # 让品牌名/线索词留英文、反复括注原文。
    resolved_style_rules = resolve_style(base_style_rules, warnings=warnings, on_caption=on_caption)
    if resolved_style_rules != style_rules:
        style_rules = resolved_style_rules
        state["style_rules"] = style_rules
        state.setdefault("pipeline_config", {})["style_rules"] = style_rules
        save_job_state(job_id, state)

    if _runtime_cancel_requested(job_id):
        raise RuntimeError("任务已请求取消")

    # ---------------- 阶段 1.3：全文语义理解 ----------------
    if (enable_understanding or state.get("understanding_retry_requested")) and (
            not state.get("understanding_done") or retry_failed_understanding):
        if _runtime_cancel_requested(job_id):
            raise RuntimeError("任务已请求取消")
        if on_status:
            on_status("【阶段1.3】全文语义理解（语义单元摘要 + 全文概要）...")
        if on_caption:
            on_caption("正在建立全文概要与当前单元摘要...")
        understanding_call = auxiliary_call
        units, digests, synopsis, understanding_warnings = \
            _context.build_document_understanding(
                state["paras"], state.get("document_profile"),
                auxiliary_config["provider"], auxiliary_config["api_key"],
                auxiliary_config["model"], target_lang, call_llm=understanding_call,
                checkpoint_dir=job_dir(job_id))
        state["semantic_units"] = units
        state["section_digests"] = digests
        state["document_synopsis"] = synopsis
        old_understanding_warnings = set(state.get("understanding_warnings") or [])
        warnings[:] = [warning for warning in warnings if warning not in old_understanding_warnings]
        state["understanding_warnings"] = list(understanding_warnings)
        state["understanding_done"] = True
        state["understanding_retry_requested"] = False
        state["understanding_status"] = "degraded" if understanding_warnings or any(
            item.get("status") == "deterministic_fallback" for item in digests
        ) or synopsis.get("status") == "deterministic_fallback" else "success"
        state["understanding_runtime_config"] = understanding_runtime_config
        for warning in understanding_warnings:
            if warning not in warnings:
                warnings.append(warning)
        _context.write_understanding_artifacts(
            job_dir(job_id), units, digests, synopsis)
        if on_caption:
            # 概要状态（model / deterministic_fallback 之类）是内部取值，不进运行记录。
            on_caption(f"{'全文理解降级' if state['understanding_status'] == 'degraded' else '全文理解完成'}："
                       f"{len(digests)} 个语义单元")
        save_job_state(job_id, state)

    if _runtime_cancel_requested(job_id):
        raise RuntimeError("任务已请求取消")

    # ---------------- 阶段 1.5：智能抽取术语 ----------------
    if auto_term and not state["auto_terms"]:
        if _runtime_cancel_requested(job_id):
            raise RuntimeError("任务已请求取消")
        if on_status:
            on_status("【阶段1.5】正在 AI 智能抽取全文核心术语...")
        if on_caption:
            on_caption("正在从全文分布式样本中提取专业术语...")
        from folith.terminology import extract_auto_terms_v2
        # 用途标注（#167）：术语抽取的模型调用在事件里说清自己。
        with llm_call_purpose("抽取全文核心术语", operation_id="terminology"):
            entries, extract_warnings = extract_auto_terms_v2(
                state["paras"], target_lang, auxiliary_config["provider"],
                auxiliary_config["api_key"], auxiliary_config["model"],
                document_profile=state.get("document_profile"),
                section_digests=state.get("section_digests") or [],
                reserved_sources=[
                    str(item.get("source") or "") for item in
                    [*(user_glossary or []), *(state.get("glossary") or [])]
                    if isinstance(item, dict)
                    and str(item.get("source") or "").strip()],
                call_llm=auxiliary_call,
                cancel_check=lambda: _runtime_cancel_requested(job_id))
        state["auto_term_entries"] = entries
        state["auto_terms"] = {
            e["source"]: e["target"] for e in entries
            if str(e.get("target") or "").strip() and e.get("source_status") != "unapproved"}
        if entries and on_caption:
            on_caption(f"成功提取 {len(entries)} 个候选术语（全部出现位置已记录）")
        for w in extract_warnings:
            if w not in warnings:
                warnings.append(w)
        save_job_state(job_id, state)

    if _runtime_cancel_requested(job_id):
        raise RuntimeError("任务已请求取消")
    from folith.engine.glossary_ops import prepare_working_glossary
    proposal_gate = _book_bible_proposal_producer.produce_if_enabled(job_id, state)
    if proposal_gate is not None:
        return proposal_gate
    working = prepare_working_glossary(
        job_id, state, user_glossary,
        strict_terminology_governance=strict_terminology_governance)
    glossary = working
    final_termbase = glossary_to_terms(glossary)

    # ---------------- 严格术语治理门禁：候选术语需人工审核/冻结后才能翻译 ----------------
    if strict_terminology_governance:
        pending = [e for e in working
                   if (e.get("status") or "").lower() == "candidate"]
        if not state.get("glossary_frozen") and not state.get("quality_bypass") \
                and pending:
            if on_status:
                on_status(f"⏸ 严格术语治理：{len(pending)} 条候选术语等待人工审核与冻结...")
            msg = (f"严格术语治理：术语表尚未冻结（{len(pending)} 条自动抽取的"
                   "候选术语待审核），翻译未开始。请在“术语准备与审核”面板"
                   "完成审核并冻结后继续；导入术语库中的锁定术语已视为固定，"
                   "无需再次审核。")
            if msg not in warnings:
                warnings.append(msg)
            state["stage"] = _state_migration.derive_stage(state)
            save_job_state(job_id, state)
            return state

    # ---------------- 阶段二：双语翻译（批次 + 确定性检查 + 独立审校 + 翻译记忆）----------------
    if not state["p2_done"]:
        if state.get("source_update_pending"):
            raise ValueError("源文更新仍有待处理段落，请先完成增量翻译或人工确认。")
        if _runtime_cancel_requested(job_id):
            raise RuntimeError("任务已请求取消")
        if on_status:
            on_status("【阶段二】双语翻译与术语严格注入（批次翻译 + 确定性检查 + 独立审校）...")
        _batch_cfg = state.get("pipeline_config") or {}
        while True:
            translate_stage(state, job_id, glossary, provider, api_key, model, target_lang,
                            style_rules, enable_review, use_tm=use_tm,
                            document_profile=state.get("document_profile"),
                            translator_config=translator_config,
                            reviewer_config=reviewer_config,
                            auxiliary_config=auxiliary_config,
                            on_status=on_status, on_caption=on_caption,
                            batch_size=_batch_cfg.get("batch_size", batch_size),
                            max_batch_chars=_batch_cfg.get("max_batch_chars", max_batch_chars),
                            knowledge_feedback_interval=_batch_cfg.get(
                                "knowledge_feedback_interval", knowledge_feedback_interval),
                            knowledge_feedback=_batch_cfg.get(
                                "knowledge_feedback", knowledge_feedback),
                            translation_concurrency=_batch_cfg.get(
                                "translation_concurrency", translation_concurrency),
                            profiler=profiler,
                            review_mode=review_mode,
                            review_overlap=_batch_cfg.get("review_overlap"),
                            max_review_in_flight=_batch_cfg.get("max_review_in_flight"),
                            review_overlap_strategy=_batch_cfg.get("review_overlap_strategy"))
            # 边识别边翻译：已识别的部分翻完了，取下一窗口（识别一直在后台往前跑）。
            if scan_stream is None or (
                    (state.get("streaming_ingest") or {}).get("status") == "complete"):
                break
            if _runtime_cancel_requested(job_id):
                raise RuntimeError("任务已请求取消")
            window_start, window_end = _advance_scan_stream(
                job_id, state, scan_stream, filename=filename,
                segmentation_mode=effective_segmentation_mode,
                ocr_mode=effective_ocr_mode, on_status=on_status)
            _extend_streaming_knowledge(
                job_id, state, window_start, window_end,
                auxiliary_config=auxiliary_config, auxiliary_call=auxiliary_call,
                target_lang=target_lang, auto_term=auto_term,
                enable_understanding=enable_understanding, glossary=glossary,
                warnings=warnings)
        for _required_stage in ("translation_generation", "translation_deterministic_qa",
                                "translation_repair", "translation_semantic_review",
                                "knowledge_feedback", "state_commit", "tm_commit",
                                "runtime_telemetry"):
            if profiler.get(_required_stage) is None:
                profiler.skipped(_required_stage, metadata={"reason": "not_applicable"})
        if scan_stream is not None or (state.get("streaming_ingest") or {}).get("paragraph_pages"):
            _apply_scan_page_order(job_id, state)
        state["performance"] = profiler.persist()
        state["p2_done"] = True
        from folith.epub import bind_source_references
        bind_source_references(state)
        from folith.document_ir import attach_pair_spans
        attach_pair_spans(state)
        from folith import delivery as _delivery
        state["delivery_status"] = _delivery.compute_delivery_status(state)
        from folith import finding_triage as _finding_triage
        _finding_triage.apply_deterministic(state)
        from folith.readiness import record_readiness_milestone
        record_readiness_milestone(job_id, state, "draft_ready")
        save_job_state(job_id, state)

    if _runtime_cancel_requested(job_id):
        raise RuntimeError("任务已请求取消")

    if state.get("p2_done"):
        state = _run_targeted_final_review(
            job_id, state, reviewer_config, target_lang, style_rules,
            enable_review=enable_review, on_status=on_status)
        active_run.record_point("milestone", phase="translation_review_complete")
        from folith.readiness import record_readiness_milestone
        if record_readiness_milestone(job_id, state, "translation_ready"):
            save_job_state(job_id, state)

    if _runtime_cancel_requested(job_id):
        raise RuntimeError("任务已请求取消")

    # ---------------- 阶段 2.5：三色自动标注 ----------------
    if enable_annotate and state["p2_done"] and not state.get("annotations_done"):
        if _runtime_cancel_requested(job_id):
            raise RuntimeError("任务已请求取消")
        if on_status:
            on_status("【阶段 2.5】自动标注学习重点（红=生僻词 / 黄=专业名词 / 青绿=难点句）...")
        annotate_stage(state, job_id, glossary, provider, api_key, model, target_lang,
                       on_caption=on_caption, base_url=translator_config["base_url"] or None)

    if _runtime_cancel_requested(job_id):
        raise RuntimeError("任务已请求取消")

    # ---------------- 阶段三：报告生成 ----------------
    if enable_report and not state["p3_done"]:
        if _runtime_cancel_requested(job_id):
            raise RuntimeError("任务已请求取消")
        if on_status:
            on_status(f"【阶段三】基于《{translation_theory}》生成报告...")
        report_md = generate_mti_report(state["pairs"], final_termbase, translation_theory,
                                        provider, api_key, model, state, job_id,
                                        on_status=on_status,
                                        research_settings=research_settings,
                                        literature_sources=literature_sources)
        if not report_md.strip():
            if state.get("report_status") == "blocked_final_case_policy":
                state["stage"] = _state_migration.derive_stage(state)
                save_job_state(job_id, state)
                return state
            raise RuntimeError("报告内容为空，请点击“继续处理”重试")
        state["p3_md"] = report_md
        state["theory"] = translation_theory
        state["p3_done"] = True
        save_job_state(job_id, state)

    from folith.readiness import record_readiness_milestone
    record_readiness_milestone(job_id, state, "enhanced_delivery_ready")
    state["stage"] = _state_migration.derive_stage(state)
    state["performance"] = persist_performance()
    _privacy_mode.on_pipeline_complete(job_id, state)
    save_job_state(job_id, state)
    active_run.record_point("milestone", phase="automatic_pipeline_complete")
    trace.finish_run(job_id=job_id, status="completed")
    return state


#: 本次 run_job_pipeline 调用启动的后台识别；无论任务怎样结束都要停掉它们。
_SCAN_STREAMS = contextvars.ContextVar("folith_scan_streams", default=None)


def _resolve_auto_literary_style(state, style_rules, *, warnings=None, on_caption=None, started=None):
    """Style rules to use, adapting an untouched default to the detected genre.

    The switch is recorded in the task state so a resume (whose caller passes
    the default again) keeps the adapted rules, and it never happens once any
    segment has a translation: a book must not change style half way through.
    """
    from folith import style_profile as _style_profile
    from folith.application.settings import (DEFAULT_STYLE_RULES as _default_rules,
        LEGACY_ACADEMIC_STYLE_RULES as _legacy_rules)
    current = str(style_rules or "")
    record = state.get(_style_profile.AUTO_STYLE_STATE_KEY)
    if isinstance(record, dict) and record.get("to") and record.get("from") == current:
        return str(record["to"])
    if any(str((pair or {}).get("target") or "").strip()
           for pair in state.get("pairs") or [] if isinstance(pair, dict)):
        return style_rules
    profile = state.get("document_profile")
    started = any(state.get(k) for k in ("pipeline_config", "p1_done", "p2_done")) if started is None else started
    target_lang, source_lang = _style_profile.style_direction(state, started=started)
    switched = _style_profile.genre_rules_replacing_default(current, _default_rules, profile, legacy_defaults=(_legacy_rules,), target_lang=target_lang, source_lang=source_lang)
    if not switched:
        return style_rules if started else _style_profile.apply_literary_zh_rules(style_rules, target_lang=target_lang, source_lang=source_lang)
    profile_id, new_rules = switched
    profile_name = (_style_profile.STYLE_PROFILES.get(profile_id) or {}).get("name") or profile_id
    genre = str((profile or {}).get("genre") or (profile or {}).get("domain") or "")
    state[_style_profile.AUTO_STYLE_STATE_KEY] = {
        "from": current, "to": new_rules, "profile": profile_id, "genre": genre,
        "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    message = f"文档画像判断为「{genre or profile_name}」，默认风格已自动切换为「{profile_name}」。如需其他风格，请在任务设置里写明风格规则。"
    if warnings is not None and message not in warnings:
        warnings.append(message)
    if on_caption:
        on_caption(message)
    return new_rules


@_exclusive_job_execution(0)
@wraps(_run_job_pipeline_impl)
def run_job_pipeline(*args, **kwargs):
    streams = []
    token = _SCAN_STREAMS.set(streams)
    try:
        return _run_job_pipeline_impl(*args, **kwargs)
    finally:
        _SCAN_STREAMS.reset(token)
        for stream in streams:
            stream.close()
        # Early checkpoints and exceptions also release the live audit. Persist
        # their last counters without hiding the original pipeline failure.
        interrupted = sys.exc_info()[1] is not None
        job_id = _runtime_job_id()
        if (audit := _privacy_mode.end_pipeline_audit(
                job_id, interrupted=interrupted)) is not None:
            try:
                state = load_job_state(job_id)
                if state is not None:
                    state["privacy_audit"] = audit
                    state["privacy_mode_record"] = _privacy_mode.delivery_privacy_record(state)
                    save_job_state(job_id, state)
            except Exception:
                if not interrupted:
                    raise


# ================= 回溯一致性建议（#99） =================
#
# 这一层只积累证据、准备建议，从不修改正文/审校/交付。建议的“采用”必须先
# 物化为候选（既有候选事务），再由既有的显式采用入口写入译文——因此 worker
# 锁、基线核对、审校失效与 truth 版本全部沿用同一套事务，没有平行真值。


def retrospective_suggestions(job_id=None, state=None):
    """只读投影：待确认的回溯一致性建议（不加载任务以外的任何东西）。"""
    current = state if state is not None else (
        load_job_state(job_id) if job_id else None)
    return _retrospective.suggestion_view(current or {})


def retrospective_status(state=None):
    """任务卡投影：建议是否启用、待确认数量与证据数量。"""
    current = state or {}
    return {
        "enabled": _retrospective.enabled(current),
        "pending": len(_retrospective.pending_suggestions(current)),
        "evidence": len(current.get("retrospective_evidence") or []),
        "skipped": int((current.get("retrospective_stats") or {}).get("skipped") or 0),
    }


@_serialized_job_mutation
def dismiss_retrospective_suggestion(job_id, suggestion_id, *, actor="user", reason=""):
    """显式忽略一条建议；证据与已采用的译文原样保留（回滚不删数据）。"""
    state = load_job_state(job_id)
    if state is None:
        raise ValueError(f"找不到任务 {job_id}")
    record = _retrospective.find_suggestion(state, suggestion_id)
    if record is None:
        raise ValueError("找不到回溯建议")
    if str(record.get("status") or "") != _retrospective.STATUS_PENDING:
        raise ValueError("这条回溯建议已经处理过")
    record["status"] = _retrospective.STATUS_DISMISSED
    record["resolved_at"] = _retrospective._now_iso()
    record["resolved_by"] = str(actor)
    record["dismiss_reason"] = str(reason)
    save_job_state(job_id, state)
    return {"suggestion": dict(record), "changed": True}


@_serialized_job_mutation
def materialize_retrospective_suggestion(job_id, suggestion_id, *, actor="user"):
    """把一条建议物化为待采用候选；**不**写正文。

    物化后仍要显式 ``adopt_translation_candidate`` 才会改变历史译文；段落在这
    期间被编辑/重译时，既有候选基线检查会判为过期而不是写错。
    """
    state = load_job_state(job_id)
    if state is None:
        raise ValueError(f"找不到任务 {job_id}")
    record = _retrospective.find_suggestion(state, suggestion_id)
    if record is None:
        raise ValueError("找不到回溯建议")
    if str(record.get("status") or "") != _retrospective.STATUS_PENDING:
        raise ValueError("这条回溯建议已经处理过")
    draft = _retrospective.build_candidate_draft(state, record)
    if draft is None:
        record["status"] = _retrospective.STATUS_STALE
        record["resolved_at"] = _retrospective._now_iso()
        record["resolved_by"] = str(actor)
        save_job_state(job_id, state)
        return {"suggestion": dict(record), "candidate": None, "changed": False,
                "reason": "stale_or_protected"}
    from folith.application import operations as _operations  # noqa: PLC0415
    result = _operations.submit_candidates(job_id, [draft], actor=actor, source=_operations.SOURCE_GUI, operation="materialize_retrospective_suggestion", origin=str(draft.get("origin") or ""))
    created = list(result.get("created") or [])
    rejected = list(result.get("rejected") or [])
    state = load_job_state(job_id) or {}
    record = _retrospective.find_suggestion(state, suggestion_id)
    if record is not None:
        if created:
            record["status"] = _retrospective.STATUS_CANDIDATE
            record["candidate_id"] = str(created[0].get("candidate_id") or "")
            record["materialized_at"] = _retrospective._now_iso()
        elif rejected:
            record["status"] = _retrospective.STATUS_STALE
            record["resolved_at"] = _retrospective._now_iso()
            record["resolved_by"] = str(actor)
        save_job_state(job_id, state)
    return {
        "suggestion": dict(record or {}),
        "candidate": created[0] if created else None,
        "rejected": rejected,
        "changed": False,
    }


# ================= 确定性发现项分组（#101） =================


def deterministic_finding_groups(job_id=None, state=None, *, group_type=""):
    """只读投影：把数字/单位/标记/占位符发现项按 (类型, token) 分组。

    分组不修改 findings、译文、审校状态或交付门禁；关闭开关或未启用时调用方
    仍能拿到逐条发现项（本函数返回空列表，findings 原样保留）。
    """
    current = state if state is not None else (
        load_job_state(job_id) if job_id else None)
    current = current or {}
    if not _finding_groups.enabled(current):
        return []
    groups = _finding_groups.group_findings(
        current.get("findings") or [],
        exceptions=_finding_groups.normalize_exceptions(
            current.get(_finding_groups.EXCEPTIONS_KEY)))
    if group_type:
        groups = [group for group in groups if group.get("group_type") == group_type]
    return groups


def deterministic_finding_group_preview(job_id, group_id, *, state=None):
    """某一组的逐条预览（只读）：哪几条未处理、哪几条被排除、当前译文是什么。"""
    current = state if state is not None else load_job_state(job_id)
    if current is None:
        raise ValueError(f"找不到任务 {job_id}")
    group = next((item for item in deterministic_finding_groups(state=current)
                  if item.get("group_id") == str(group_id or "")), None)
    if group is None:
        raise ValueError("找不到这个确定性发现项分组")
    return _finding_groups.preview_group(group, current.get("pairs") or [])


@_serialized_job_mutation
def materialize_deterministic_group_fix(job_id, group_id, *, actor="user",
                                        segment_index=None):
    """把数字分组的确定性修正物化为候选；不写正文。

    只有"一段里恰好缺一个数字、多一个数字"时才生成候选；其余情形保持人工
    决定。候选仍要显式采用，基线检查保证段落被编辑后不会写错。
    """
    state = load_job_state(job_id)
    if state is None:
        raise ValueError(f"找不到任务 {job_id}")
    group = next((item for item in deterministic_finding_groups(state=state)
                  if item.get("group_id") == str(group_id or "")), None)
    if group is None:
        raise ValueError("找不到这个确定性发现项分组")
    draft = _finding_groups.build_number_fix_draft(
        state, group, segment_index=segment_index)
    if draft is None:
        return {"candidate": None, "rejected": [{"reason": "needs_human_judgement"}],
                "preview": deterministic_finding_group_preview(
                    job_id, group_id, state=state)}
    from folith.application import operations as _operations  # noqa: PLC0415
    result = _operations.submit_candidates(job_id, [draft], actor=actor, source=_operations.SOURCE_GUI, operation="materialize_deterministic_group_fix", origin=str(draft.get("origin") or "deterministic_repair"))
    created = list(result.get("created") or [])
    return {
        "candidate": created[0] if created else None,
        "rejected": list(result.get("rejected") or []),
        "preview": deterministic_finding_group_preview(
            job_id, group_id),
    }


# ================= 审校交接导出（#103） =================


def review_handoff_export(job_id, fmt="json", *, max_text_chars=None):
    """只读导出审校决定、正文改动与未解决发现项。

    ``fmt`` 支持 ``json`` / ``jsonl`` / ``markdown`` / ``view``。不新增报告真值，
    也不改写任务；导出之后删除文件对任务没有任何影响。
    """
    state = load_job_state(job_id)
    if state is None:
        raise ValueError(f"找不到任务 {job_id}")
    fmt = str(fmt or "json").lower()
    if fmt == "view":
        return _review_export.build_review_export(
            state, job_id, max_text_chars=max_text_chars)
    if fmt in {"md", "markdown"}:
        return _review_export.export_markdown(state, job_id)
    if fmt == "jsonl":
        return _review_export.export_jsonl(state, job_id)
    if fmt == "json":
        return _review_export.export_json(
            state, job_id, max_text_chars=max_text_chars)
    raise ValueError(f"不支持的审校导出格式：{fmt}")


def _xliff_dialect(filename, document):
    """Identify read-only dialects by both suffix and declared namespace."""
    suffix = Path(str(filename)).suffix.lower()
    if suffix not in {".xlf", ".xliff", ".sdlxliff", ".mqxliff"}:
        raise ValueError("请选择 XLIFF 1.2、SDLXLIFF 或 MQXLIFF 文件。")
    from folith.interop.xliff12_dialect import MQXLIFF, SDLXLIFF

    sdl_namespaces = set(SDLXLIFF.preserved_namespaces) - set(MQXLIFF.preserved_namespaces)
    mq_namespaces = set(MQXLIFF.preserved_namespaces) - set(SDLXLIFF.preserved_namespaces)
    dialects = set()
    if suffix == ".sdlxliff":
        dialects.add("sdlxliff")
    if suffix == ".mqxliff":
        dialects.add("mqxliff")
    for element in document.xml.elements:
        for attr in element.attrs:
            if attr.qname == "xmlns" or attr.qname.startswith("xmlns:"):
                if attr.value in sdl_namespaces:
                    dialects.add("sdlxliff")
                elif attr.value in mq_namespaces:
                    dialects.add("mqxliff")
    if len(dialects) > 1:
        raise ValueError("文件同时声明 SDLXLIFF 和 MQXLIFF，无法安全确定方言。")
    return next(iter(dialects), "xliff12")


def _xliff_parse_projection(filename, payload):
    from folith import interop

    document = interop.parse_xliff12(payload)
    dialect = _xliff_dialect(filename, document)
    if dialect != "xliff12":
        config = interop.SDLXLIFF if dialect == "sdlxliff" else interop.MQXLIFF
        document = interop.parse_xliff12(payload, policy=config.policy)
    ledger = interop.SegmentLedger()
    # One row per <trans-unit>: the kernel's subsegment rows reuse the whole unit
    # source for every subsegment, which would show a source/target pair that the
    # file does not contain. Partial subsegment locks are kept by making the whole
    # unit read-only instead of silently dropping the lock.
    # CX-03: match units to pairs by external id, never by position -- excluded
    # segments are filtered out of pairs, so positional zip mislabels later units.
    projection = interop.build_import(document, subsegments=False, ledger=ledger)
    pairs = [copy.deepcopy(row) for row in projection.pairs]
    partial_locked = []
    units_by_id = {unit.external_id: unit for unit in document.units}
    for pair in pairs:
        if (unit := units_by_id.get((pair.get("external_segment") or {}).get("external_id"))) is None:
            # A missing mapping is unsafe: lock the row rather than allowing edits.
            pair["readonly"] = True
            pair["readonly_reason"] = "unmapped_unit_lock"
            continue
        locks = [segment.locked for segment in unit.subsegments]
        if any(locks) and not all(locks):
            pair["readonly"] = True
            pair["readonly_reason"] = "partial_subsegment_lock"
            partial_locked.append(unit.external_id)
    if partial_locked:
        projection.report.warnings.append(
            f"有 {len(partial_locked)} 个单元只有部分子段被锁定；这些单元整体按只读导入，"
            "无法编辑其中未锁定的部分。")
    if dialect != "xliff12":
        for pair in pairs:
            if not pair.get("readonly"):
                pair["readonly"] = True
                pair["readonly_reason"] = "dialect_readonly"
    return dialect, document, projection, ledger, pairs


def _xliff_languages(document, target_lang=None):
    """Read one unambiguous language pair from all file elements, without guessing."""
    elements = {element.path: element for element in document.xml.elements}
    values = {"source-language": [], "target-language": []}
    for item in document.files:
        element = elements[item.path]
        for key in values:
            attr = element.attr(key)
            values[key].append(str(attr.value).strip() if attr else "")
    result = {}
    for key, languages in values.items():
        known = {normalize_language(value) for value in languages if value}
        if len(known) > 1 or (known and any(not value for value in languages)):
            raise ValueError(f"XLIFF 各 <file> 的 {key} 不一致或部分缺失，无法确定任务语言。")
        result[key] = next((value for value in languages if value), "")
    explicit = str(target_lang or "").strip()
    declared = result["target-language"]
    if explicit and declared:
        from folith.textual import language_tag
        requested_tag = language_tag(explicit)
        comparable = requested_tag if requested_tag != "und" else explicit
        if normalize_language(comparable) != normalize_language(declared):
            raise ValueError(f"目标语言 {explicit!r} 与文件声明 {declared!r} 不一致。")
    return result["source-language"], declared or explicit


def _xliff_refuse_stale_status(document, changed_ids):
    """Refuse target changes when untouched status attributes could become stale.

    The kernel's preservation verifier does not permit attribute patches. Until
    it can verify status changes, reject even unknown status values rather than
    guessing whether they still describe the changed translation.
    """
    wanted = set(changed_ids)
    if not wanted:
        return
    by_path = {element.path: element for element in document.xml.elements}
    status_attrs = {"approved", "state", "status", "state-qualifier"}
    for unit in document.units:
        ids = {unit.external_id, *(segment.external_id for segment in unit.subsegments)}
        affected = wanted & ids
        if not affected:
            continue
        unit_path = unit.source.element.path[:-1]
        candidates = [by_path[unit_path[:length]] for length in range(1, len(unit_path) + 1)
                      if unit_path[:length] in by_path]
        if unit.target is not None:
            pending = [unit.target.element]
            while pending:
                element = pending.pop()
                candidates.append(element)
                pending.extend(element.children)
        for element in candidates:
            for attr in element.attrs:
                if attr.local_name in status_attrs:
                    raise ValueError(
                        f"单元 {sorted(affected)[0]} 的 <{element.qname}> 含状态属性 "
                        f"{attr.qname}={attr.value!r}；修改译文后状态会过期，"
                        "当前不支持安全更新该状态，请原样导出或先在来源工具处理。")


def import_xliff_task(filename, file_bytes, *, project_id=None, target_lang=None, roundtrip=None):
    """Import XLIFF bytes into a task; delegates to :mod:`folith.interop.xliff_wireup`."""
    from folith.interop import xliff_wireup

    return xliff_wireup.import_xliff_task(
        filename, file_bytes, project_id=project_id,
        target_lang=target_lang, roundtrip=roundtrip,
    )


def export_xliff_task(job_id, destination, *, write_targets=False):
    """Atomically export original bytes or verified generic/roundtrip target changes."""
    from folith.interop import xliff_wireup

    return xliff_wireup.export_xliff_task(
        job_id, destination, write_targets=write_targets,
    )


def deliver_xliff(job_id, destination, *, write_targets=True):
    """Deliver a translated XLIFF task with round-trip structural verification."""
    return export_xliff_task(job_id, destination, write_targets=write_targets)


def apply_entity_repair_skipping_readonly(job_id, source_form, target, preview, *, actor="user", usage=None):
    """Apply the confirmed full entity preview, skipping currently read-only rows.

    The complete preview is re-created and compared under the state transaction
    lock before any changes. Returns ``(state, changed_indexes, skipped_count)``.
    The registry and review/delivery side effects match ``apply_entity_repair``;
    only the selected read-only rows are omitted from the translation changes.
    """
    from folith import consistency

    with job_state_mutation_lock(job_id):
        if _job_execution_alive(job_id):
            raise RuntimeError("任务仍在执行，请等待后台处理结束")
        state = load_job_state(job_id)
        if state is None:
            raise ValueError("找不到任务")
        from folith import terminology
        if usage is None and terminology.has_title_marks(target):
            usage = terminology.USAGE_WORK_TITLE
        current = preview_entity_repair(state, source_form, target, usage=usage)
        if current != preview:
            raise ValueError("译文已变化，请重新查看修改预览")
        registry = _entity_registry.EntityRegistry(state.get("entity_registry") or [])
        record = registry._find(source_form, usage=usage)
        reviewed = registry.reviewed_indexes(record, state.get("pairs") or [])
        record["accepted_variants"] = []
        registry.lock(source_form, consistency.spelling(target),
                      entity_type=record["entity_type"], usage=usage)
        state["entity_registry"] = registry.to_list()
        skipped_indexes = {change["index"] for change in current
                           if state["pairs"][change["index"]].get("readonly")}
        if skipped_indexes:
            # Skipped read-only rows must stay visible as conflicts (#522).
            simulated = copy.deepcopy(state)
            for change in current:
                if change["index"] not in skipped_indexes:
                    simulated["pairs"][change["index"]]["target"] = change["after"]
            canonical_source = record["source_form"]
            visible = {index for finding in entity_consistency_queue(simulated)
                       if finding.get("source") == canonical_source
                       for index in finding.get("segment_indexes") or []}
            if not skipped_indexes <= visible:
                raise ValueError("只读段的实体冲突无法保留在一致性队列中，请先检查概念决策。")
        indexes = []
        skipped = 0
        for change in current:
            index = change["index"]
            pair = state["pairs"][index]
            if is_excluded(pair):
                raise ValueError("预览包含已排除的段落，请重新查看预览")
            if pair.get("readonly"):
                skipped += 1
                continue
            pair.setdefault("_translation_edit_restore", {
                key: pair.get(key) for key in (
                    "target", "reviewed", "review_status", "target_provenance", "from_tm")})
            pair.update(target=change["after"], human_edited=True, reviewed=False,
                        review_status="not_reviewed", target_provenance="human_edit", from_tm=False)
            for key in ("accepted_target", "human_accepted", "accepted_by_human"):
                pair.pop(key, None)
            indexes.append(index)
        if indexes:
            _recount_reviewed_segments(state)
            _mark_translation_truth_changed(
                job_id, state, indexes, f"人工统一实体译名：{source_form} → {target}",
                actor=actor, action="entity_consistency_repair")
        else:
            _invalidate_final_delivery_state(state)
        _refresh_entity_consistency(state, actor=actor, unified=source_form,
                                    unified_reviewed=reviewed,
                                    unified_skipped=skipped_indexes,
                                    unified_usage=usage)
        _recheck_delivery_invariants_for_segments(state, indexes, actor=actor, job_id=job_id)
        save_job_state(job_id, state)
        return state, indexes, skipped
