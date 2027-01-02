"""Versioned CLI contract: commands, arguments and result schemas.

``schema_version`` is part of every JSON result.  Any incompatible change to a
result shape must bump :data:`SCHEMA_VERSION`; ``tests/cli_contract_test.py``
snapshots this contract per command.
"""
from __future__ import annotations

from typing import Any, Dict, List

from folith.cli.project_query_schema import (
    PROJECT_QUERY_COMMANDS,
    PROJECT_QUERY_ERRORS,
)
from folith.cli.registry import command_schemas
from folith.cli import project_admin as _project_admin

SCHEMA_VERSION = 1

EVENT_TYPES = (
    "started", "stage", "progress", "waiting_human", "usage", "warning", "finished",
)

_STR = {"type": "string"}
_STR_NULL = {"type": ["string", "null"]}
_INT = {"type": "integer"}
_INT_NULL = {"type": ["integer", "null"]}
_NUM = {"type": "number"}
_BOOL = {"type": "boolean"}
_ANY = {}

PROGRESS_SCHEMA = {
    "type": "object",
    "required": ["done", "total", "percent"],
    "properties": {
        "done": _INT_NULL,
        "total": _INT_NULL,
        "percent": _INT_NULL,
    },
}

USAGE_CAPS_SCHEMA = {
    "type": "object",
    "description": "任务用量上限、已用计数、80% 提醒与是否超出；已用拆分沿用供应商上报/字符估算口径，缺失为 null",
    "required": [
        "configured", "max_calls", "max_tokens", "used", "warning",
        "warned", "exceeded", "corrupt",
    ],
    "properties": {
        "configured": _BOOL,
        "max_calls": _INT_NULL,
        "max_tokens": _INT_NULL,
        "used": {
            "type": "object",
            "required": ["calls", "tokens", "reported", "estimated"],
            "properties": {
                "calls": _INT,
                "tokens": _INT,
                "reported": {
                    "type": "object",
                    "required": ["calls", "tokens"],
                    "properties": {"calls": _INT, "tokens": _INT_NULL},
                },
                "estimated": {
                    "type": "object",
                    "required": ["calls", "tokens"],
                    "properties": {"calls": _INT, "tokens": _INT_NULL},
                },
            },
        },
        "warning": _BOOL,
        "warned": _BOOL,
        "exceeded": _BOOL,
        "corrupt": _BOOL,
    },
}

REVIEW_USAGE_SCHEMA = {
    "type": "object",
    "description": "审校批次统计与送审触发原因分布",
    "required": [
        "available", "batches_reviewed", "batches_skipped_low_risk",
        "reviewed_segments", "review_trigger_counts",
    ],
    "properties": {
        "available": _BOOL,
        "batches_reviewed": _INT,
        "batches_skipped_low_risk": _INT,
        "reviewed_segments": _INT,
        "review_trigger_counts": {
            "type": "object",
            "additionalProperties": _INT,
        },
    },
}

USAGE_SCHEMA = {
    "type": "object",
    "required": [
        "available", "calls", "failures", "latency_seconds",
        "reported", "estimated", "roles", "models", "caps",
    ],
    "properties": {
        "available": _BOOL,
        "calls": _INT,
        "failures": _INT,
        "latency_seconds": _NUM,
        "reported": {
            "type": "object",
            "required": [
                "calls", "prompt_tokens", "completion_tokens", "total_tokens",
                "cached_tokens", "reasoning_tokens",
            ],
            "properties": {
                "calls": _INT,
                "prompt_tokens": _INT_NULL,
                "completion_tokens": _INT_NULL,
                "total_tokens": _INT_NULL,
                "cached_tokens": _INT_NULL,
                "reasoning_tokens": _INT_NULL,
            },
        },
        "estimated": {
            "type": "object",
            "required": ["calls", "prompt_tokens", "completion_tokens", "total_tokens"],
            "properties": {
                "calls": _INT,
                "prompt_tokens": _INT_NULL,
                "completion_tokens": _INT_NULL,
                "total_tokens": _INT_NULL,
            },
        },
        "roles": {"type": "array", "items": {"type": "object"}},
        "models": {"type": "array", "items": {"type": "object"}},
        "caps": USAGE_CAPS_SCHEMA,
        "review": REVIEW_USAGE_SCHEMA,
    },
}

JOB_SUMMARY_SCHEMA = {
    "type": "object",
    "required": [
        "job_id", "filename", "project_id", "target_lang", "status",
        "status_label", "progress_label", "stage", "segment_count",
        "updated_at", "active", "available_actions", "primary_action",
        "snapshot_version", "diverged", "unreadable", "error",
        "progress_percent", "attention_count", "attention_tone",
    ],
    "properties": {
        "job_id": _STR,
        "filename": _STR,
        "project_id": _STR_NULL,
        "target_lang": _STR,
        "status": _STR,
        "status_label": _STR,
        "progress_label": _STR,
        "stage": _STR,
        "segment_count": _INT,
        "updated_at": _STR,
        "active": _BOOL,
        "available_actions": {"type": "array", "items": _STR},
        "primary_action": _STR_NULL,
        "snapshot_version": _INT_NULL,
        "diverged": _BOOL,
        "unreadable": _BOOL,
        "error": _STR,
        "progress_percent": _INT_NULL,
        "attention_count": _INT,
        "attention_tone": _STR,
    },
}

RUNTIME_SCHEMA = {
    "type": "object",
    "required": [
        "status", "status_label", "stage", "progress_done", "progress_total",
        "message", "detail", "available_actions", "primary_action", "error",
        "retryable", "updated_at",
    ],
    "properties": {
        "status": _STR,
        "status_label": _STR,
        "stage": _STR,
        "progress_done": _INT_NULL,
        "progress_total": _INT_NULL,
        "message": _STR,
        "detail": _STR,
        "available_actions": {"type": "array", "items": _STR},
        "primary_action": _STR_NULL,
        "error": _STR,
        "retryable": _BOOL,
        "updated_at": _STR_NULL,
    },
}

BLOCKER_SCHEMA = {
    "type": "object",
    "required": ["id", "type", "severity", "segment_index", "message", "source"],
    "properties": {
        "id": _STR,
        "type": _STR,
        "severity": _STR,
        "segment_index": _INT_NULL,
        "message": _STR,
        "source": _STR,
    },
}

PAGE_SCOPE_SCHEMA = {
    "type": "object",
    "properties": {
        "page_range": _STR,
        "source_total_pages": _INT_NULL,
        "selected_page_count": _INT,
        "omitted_page_count": _INT_NULL,
        "omitted_page_ranges": {"type": "array", "items": _STR},
        "omitted_pages": {"type": "array", "items": _INT},
        "partial": _BOOL,
        "note": _STR,
    },
}

DELIVERY_SCHEMA = {
    "type": "object",
    "required": [
        "status_label", "delivery_status", "blocking_count", "can_deliver",
        "validation_status", "review_required", "review_gate_required",
        "review_gate_ready", "issues", "reason_codes", "snapshot",
    ],
    "properties": {
        "status_label": _STR,
        "delivery_status": _STR,
        "blocking_count": _INT,
        "can_deliver": _BOOL,
        "validation_status": _STR,
        "review_required": _BOOL,
        "review_gate_required": _BOOL,
        "review_gate_ready": _BOOL,
        "issues": {"type": "array", "items": _STR},
        "warnings": {"type": "array", "items": _STR},
        "reason_codes": {"type": "array", "items": _STR},
        "page_range": _STR,
        "source_total_pages": _INT_NULL,
        "omitted_page_ranges": {"type": "array", "items": _STR},
        "partial_page_range": _BOOL,
        "page_scope": PAGE_SCOPE_SCHEMA,
        "snapshot": {
            "type": "object",
            "required": ["latest_version", "current", "diverged", "integrity"],
            "properties": {
                "latest_version": _INT_NULL,
                "current": _BOOL,
                "diverged": _BOOL,
                "integrity": _BOOL,
            },
        },
    },
}

#: Paragraphs a working draft carries as marked source text; absent when none.
UNTRANSLATED_SCHEMA = {
    "type": "object",
    "required": ["count", "segments", "summary"],
    "properties": {"count": _INT, "summary": _STR,
                   "segments": {"type": "array", "items": _INT}},
}

WORKING_EXPORT_SCHEMA = {
    "type": "object",
    "required": ["exportable", "reason_codes", "blockers", "validation_status"],
    "properties": {
        "exportable": _BOOL,
        "reason_codes": {"type": "array", "items": _STR},
        "blockers": {"type": "array", "items": {"type": "object"}},
        "validation_status": _STR,
        "untranslated": UNTRANSLATED_SCHEMA,
    },
}

_STATUS_BOOLEAN_FIELDS = (
    "translated", "reviewed", "deliverable", "working_exportable", "can_freeze",
    "review_required", "review_ready", "snapshot_current", "snapshot_diverged",
)
_STATUS_OBJECT_SCHEMAS = {
    "execution": {
        "type": "object",
        "required": ["status", "active", "terminal", "failed", "human_required"],
        "properties": {"status": _STR, "active": _BOOL, "terminal": _BOOL,
                       "failed": _BOOL, "human_required": _BOOL},
    },
    "translation": {
        "type": "object", "required": ["complete", "status"],
        "properties": {"complete": _BOOL, "status": _STR},
    },
    "review": {
        "type": "object",
        "required": ["required", "ready", "status", "complete"],
        "properties": {
            "required": _BOOL, "ready": _BOOL, "status": _STR,
            "complete": _BOOL, "batches_reviewed": _INT,
            "batches_skipped_low_risk": _INT,
            "review_trigger_counts": {
                "type": "object", "additionalProperties": _INT,
            },
        },
    },
    "working_export": WORKING_EXPORT_SCHEMA,
    "deliverable_status": {
        "type": "object",
        "required": ["ready", "can_freeze", "snapshot_current",
                     "snapshot_diverged", "reason_codes", "blockers"],
        "properties": {
            "ready": _BOOL, "can_freeze": _BOOL,
            "snapshot_current": _BOOL, "snapshot_diverged": _BOOL,
            "reason_codes": {"type": "array", "items": _STR},
            "blockers": {"type": "array", "items": {"type": "object"}},
        },
    },
}
_STATUS_BUSINESS_PROPS = {
    **{name: _BOOL for name in _STATUS_BOOLEAN_FIELDS},
    "review_status": _STR,
    "missing_review_segments": _INT,
    "review_hint": _STR,
    **{name: schema for name, schema in _STATUS_OBJECT_SCHEMAS.items()},
}


EFFECTIVE_SETTINGS_SCHEMA = {
    "type": "object",
    "additionalProperties": {
        "type": "object",
        "required": ["value", "source"],
        "properties": {
            "value": _ANY,
            "source": _STR,
        },
    },
}

_COMMON_ARGS: List[Dict[str, Any]] = [
    {"name": "--json", "type": "boolean", "required": False,
     "description": "输出单个 JSON 对象（stdout）；日志走 stderr"},
    {"name": "--data-dir", "type": "string", "required": False,
     "description": "覆盖数据目录（必须已存在且可用，不会悄悄换目录）"},
    {"name": "--events", "type": "string", "required": False,
     "description": "按 JSON Lines 向 stderr 写入进度事件（仅支持 jsonl；固定类型：started / stage / progress / waiting_human / usage / warning / finished）；stdout 仍只有单个最终 JSON 对象"},
]

_USAGE_CAP_ARGS: List[Dict[str, Any]] = [
    {"name": "--max-calls", "type": "integer", "required": False,
     "description": "本任务最多调用模型的次数（正整数；0、负数、非数字拒绝；到上限暂停并返回退出码 3 / usage_cap_reached）"},
    {"name": "--max-tokens", "type": "integer", "required": False,
     "description": "本任务最多使用的 token 数（正整数；0、负数、非数字拒绝；到上限暂停并返回退出码 3 / usage_cap_reached）"},
    {"name": "--max-usd", "type": "string", "required": False,
     "description": "暂不支持按金额设上限：传入即以退出码 2 拒绝，不会收下却不生效"},
]

_COMMON_RESULT_PROPS = {
    "schema_version": {"type": "integer", "const": SCHEMA_VERSION},
    "command": _STR,
    "data_dir": _STR_NULL,
}

JOBS_RESULT_SCHEMA = {
    "type": "object",
    "required": ["schema_version", "command", "data_dir", "count", "total", "jobs"],
    "properties": {
        **_COMMON_RESULT_PROPS,
        "command": {"type": "string", "const": "jobs"},
        "count": _INT,
        "total": _INT,
        "jobs": {"type": "array", "items": JOB_SUMMARY_SCHEMA},
    },
}

CONNECTIONS_RESULT_SCHEMA = {
    "type": "object",
    "required": ["schema_version", "command", "data_dir", "count", "connections"],
    "properties": {
        **_COMMON_RESULT_PROPS,
        "command": {"type": "string", "const": "connections"},
        "action": {"type": "string", "enum": ["test"]},
        "count": _INT,
        "connections": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["id", "name", "model", "reasoning_effort"],
                "properties": {"id": _STR, "name": _STR, "model": _STR,
                               "reasoning_effort": _STR,
                               "may_forward": {
                                   **_BOOL,
                                   "description": "连接显式标记为可能经本机网关转发到云端；隐私模式会拦截",
                               }},
            },
        },
        "connection": {
            "type": "object",
            "required": ["id", "name", "provider", "model"],
            "properties": {
                "id": _STR, "name": _STR, "provider": _STR, "model": _STR,
            },
        },
        "ok": _BOOL,
        "status": _STR,
        "message": _STR,
        "latency_seconds": _NUM,
        "error": {
            "type": "object",
            "required": ["code", "message", "hint", "next_command"],
            "properties": {
                "code": _STR, "message": _STR, "hint": _STR, "next_command": _STR,
            },
        },
    },
}

STATUS_RESULT_SCHEMA = {
    "type": "object",
    "required": [
        "schema_version", "command", "data_dir", "job_id", "status",
        "status_label", "stage", "progress", "active", "blocking_count",
        "can_deliver", "reason_codes", "next_action", "error", "usage",
        "runtime", "summary", "delivery",
        *_STATUS_BOOLEAN_FIELDS, "review_status", *_STATUS_OBJECT_SCHEMAS,
    ],
    "properties": {
        **_COMMON_RESULT_PROPS,
        "command": {"type": "string", "const": "status"},
        "job_id": _STR,
        "status": _STR,
        "status_label": _STR,
        "stage": _STR,
        "progress": PROGRESS_SCHEMA,
        "active": _BOOL,
        "blocking_count": _INT,
        "can_deliver": _BOOL,
        "reason_codes": {"type": "array", "items": _STR},
        "next_action": _STR,
        "error": _STR,
        "last_model_error": _STR_NULL,
        "usage": USAGE_SCHEMA,
        "runtime": RUNTIME_SCHEMA,
        "summary": JOB_SUMMARY_SCHEMA,
        "delivery": DELIVERY_SCHEMA,
        **_STATUS_BUSINESS_PROPS,
        "worker_alive": _BOOL,
        "page_range": _STR,
        "source_total_pages": _INT_NULL,
        "omitted_page_ranges": {"type": "array", "items": _STR},
        "partial_page_range": _BOOL,
        "page_scope": PAGE_SCOPE_SCHEMA,
        "tabular_mapping": {"type": ["object", "null"]},
    },
}

SHOW_RESULT_SCHEMA = {
    "type": "object",
    "required": [
        "schema_version", "command", "data_dir", "job_id", "status",
        "status_label", "stage", "progress", "active", "blocking_count",
        "can_deliver", "reason_codes", "next_action", "summary", "runtime", "blockers",
        "delivery", "available_actions", "effective_settings", "usage", "error",
        *_STATUS_BOOLEAN_FIELDS, "review_status", *_STATUS_OBJECT_SCHEMAS,
    ],
    "properties": {
        **_COMMON_RESULT_PROPS,
        "command": {"type": "string", "const": "show"},
        "job_id": _STR,
        "status": _STR,
        "status_label": _STR,
        "stage": _STR,
        "progress": PROGRESS_SCHEMA,
        "active": _BOOL,
        "blocking_count": _INT,
        "can_deliver": _BOOL,
        "reason_codes": {"type": "array", "items": _STR},
        "next_action": _STR,
        "summary": JOB_SUMMARY_SCHEMA,
        "runtime": RUNTIME_SCHEMA,
        "blockers": {"type": "array", "items": BLOCKER_SCHEMA},
        "delivery": DELIVERY_SCHEMA,
        **_STATUS_BUSINESS_PROPS,
        "available_actions": {"type": "array", "items": _STR},
        "effective_settings": EFFECTIVE_SETTINGS_SCHEMA,
        "usage": USAGE_SCHEMA,
        "error": _STR,
        "last_model_error": _STR_NULL,
        "active_connection": _STR_NULL,
        "worker_alive": _BOOL,
        "page_range": _STR,
        "source_total_pages": _INT_NULL,
        "omitted_page_ranges": {"type": "array", "items": _STR},
        "partial_page_range": _BOOL,
        "page_scope": PAGE_SCOPE_SCHEMA,
        "tabular_mapping": {"type": ["object", "null"]},
    },
}

USAGE_RESULT_SCHEMA = {
    "type": "object",
    "required": [
        "schema_version", "command", "data_dir", "job_id", "available",
        "calls", "failures", "latency_seconds", "reported", "estimated",
        "roles", "models",
    ],
    "properties": {
        **_COMMON_RESULT_PROPS,
        "command": {"type": "string", "const": "usage"},
        "job_id": _STR,
        "available": _BOOL,
        "calls": _INT,
        "failures": _INT,
        "latency_seconds": _NUM,
        "reported": USAGE_SCHEMA["properties"]["reported"],
        "estimated": USAGE_SCHEMA["properties"]["estimated"],
        "roles": USAGE_SCHEMA["properties"]["roles"],
        "models": USAGE_SCHEMA["properties"]["models"],
        "review": REVIEW_USAGE_SCHEMA,
    },
}

SCHEMA_RESULT_SCHEMA = {
    "type": "object",
    "required": ["schema_version", "command", "data_dir", "cli_version", "commands", "errors"],
    "properties": {
        **_COMMON_RESULT_PROPS,
        "command": {"type": "string", "const": "schema"},
        "cli_version": {"type": "integer", "const": SCHEMA_VERSION},
        "commands": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["name", "summary", "arguments", "result_schema"],
                "properties": {
                    "name": _STR,
                    "summary": _STR,
                    "arguments": {"type": "array", "items": {"type": "object"}},
                    "result_schema": {"type": "object"},
                },
            },
        },
        "errors": {"type": "object"},
    },
}

_RUN_FIELDS = ("job_id", "status", "status_label", "stage", "progress", "active",
               "blocking_count", "can_deliver", "next_action", "error", "usage")
_DIFFERENCE_SCHEMA = {
    "type": "object",
    "required": ["field", "label", "history", "requested"],
    "properties": {"field": _STR, "label": _STR},
}
_RESOLUTION_SCHEMA = {
    "type": ["object", "null"],
    "description": "复用/继续/新翻译/配置冲突判定；列出历史与请求的有效差异及本次是否调用模型",
    "properties": {
        "action": {**_STR, "enum": ["new", "continue", "reuse", "conflict"]},
        "action_label": _STR,
        "requires_choice": _BOOL,
        "will_call_model": _BOOL,
        "target_job_id": _STR,
        "source_job_id": _STR_NULL,
        "existing_job_id": _STR_NULL,
        "preserved_job_id": _STR_NULL,
        "existing_complete": _BOOL,
        "existing_task": {"type": ["object", "null"]},
        "requested": {"type": "object"},
        "differences": {"type": "array", "items": _DIFFERENCE_SCHEMA},
        "conflict_fields": {"type": "array", "items": _STR},
        "choices": {"type": "array", "items": _STR},
    },
}
_PLAN_SCHEMA = {
    "type": ["object", "null"],
    "properties": {
        "source": _STR, "preset": _STR, "target_lang": _STR, "project_id": _STR_NULL,
        "source_lang": _STR, "style": _STR,
        "connection": _STR, "provider": _STR, "model": _STR, "base_url": _STR,
        "online": _BOOL, "privacy_mode": _BOOL, "privacy_blocked": _BOOL,
        "endpoint_local": {
            **_BOOL,
            "description": "解析后的地址是否为严格字面回环（127.0.0.0/8 / ::1 / localhost）；不做 DNS 解析，provider 名不使外部主机变成本机",
        },
        "may_forward": {
            **_BOOL,
            "description": "请求是否可能经本机端点转发到外部（本机端点未确认时也为真；不再用 online:false 表示不会外发）",
        },
        "forwards_to_cloud": {
            **_BOOL,
            "description": "连接是否被显式标记为转发到云端；为真时即使地址是回环也按联网处理并由隐私模式拦截",
        },
        "egress": {
            **_STR,
            "enum": ["external", "local_declared_forwarding",
                     "local_endpoint_unconfirmed", "unknown"],
            "description": "外发判断：external 外部地址 / local_declared_forwarding 已标记转发的本机网关 / local_endpoint_unconfirmed 本机端点但无法确认是否转发 / unknown 地址未知",
        },
        "egress_note": {
            **_STR,
            "description": "面向人与 Agent 的外发说明；local_endpoint_unconfirmed/local_declared_forwarding 不得解读为不会外发",
        },
        "roles": {
            "type": "object",
            "description": "按角色披露 translation/reviewer/auxiliary/vision 的启用条件、实际模型、脱敏目标、配置来源与联网/隐私状态（不含密钥或 URL 凭据）",
            "additionalProperties": {
                "type": "object",
                "properties": {
                    "role": _STR, "label": _STR, "enabled": _BOOL,
                    "required": _BOOL, "condition": _STR,
                    "configured": _BOOL, "connection": _STR,
                    "provider": _STR, "model": _STR, "base_url": _STR,
                    "source": _STR, "credential_configured": _BOOL,
                    "online": _BOOL, "network_required": _BOOL,
                    "endpoint_local": _BOOL, "may_forward": _BOOL,
                    "forwards_to_cloud": _BOOL, "egress": _STR,
                    "egress_note": _STR, "privacy_blocked": _BOOL,
                    "privacy_reason": _STR,
                },
            },
        },
        "enabled_roles": {"type": "array", "items": _STR},
        "blocked_roles": {
            "type": "array", "items": _STR,
            "description": "隐私模式下被阻止的必需启用角色（如 auxiliary / reviewer / vision）",
        },
        "privacy_blocked_roles": {"type": "array", "items": _STR},
        "online_roles": {
            "type": "array", "items": _STR,
            "description": "当前任务实际启用且可能需要联网的角色",
        },
        "privacy_reason": _STR,
        "ocr_mode": {**_STR, "description": "OCR 模式：auto / force / off"},
        "ocr_engine": {**_STR, "description": "OCR 引擎：auto / tesseract / paddle / online"},
        "ocr_language": {**_STR, "description": "OCR 识别语言代码（如 eng / chi_sim；由 --source 推导）"},
        "segment_count": _INT_NULL, "estimated_calls": _INT_NULL,
        "estimated_tokens": _INT_NULL, "conflict_fields": {"type": "array", "items": _STR},
        "resolution": _RESOLUTION_SCHEMA,
        "effective_config": {"type": "object"}, "page_range": _STR_NULL,
        "source_total_pages": _INT_NULL,
        "omitted_page_ranges": {"type": "array", "items": _STR},
        "partial_page_range": _BOOL,
        "page_scope": PAGE_SCOPE_SCHEMA,
        "tabular_mapping": {"type": ["object", "null"]},
        "tabular_locked_summary": {"type": ["object", "null"]},
    },
}


def _job_run_schema(command: str) -> Dict[str, Any]:
    props = {**_COMMON_RESULT_PROPS, "command": {"type": "string", "const": command},
             **{name: STATUS_RESULT_SCHEMA["properties"][name] for name in _RUN_FIELDS},
             "last_model_error": _STR_NULL,
             "reused": _BOOL, "dry_run": _BOOL, "plan": _PLAN_SCHEMA,
             "resolution": _RESOLUTION_SCHEMA,
             "tabular_mapping": {"type": ["object", "null"]},
             "tabular_locked_summary": {"type": ["object", "null"]},
             "worker_alive": _BOOL, "detached": _BOOL, "pid": _INT_NULL}
    for name in ("missing_review_segments", "review_hint", "page_range",
                 "source_total_pages", "omitted_page_ranges",
                 "partial_page_range", "page_scope"):
        props[name] = STATUS_RESULT_SCHEMA["properties"][name]
    return {"type": "object",
            "required": ["schema_version", "command", "data_dir", *_RUN_FIELDS,
                         "reused", "dry_run", "plan"],
            "properties": props}


RUN_RESULT_SCHEMA = _job_run_schema("run")
RESUME_RESULT_SCHEMA = _job_run_schema("resume")
RETRY_RESULT_SCHEMA = _job_run_schema("retry")
EXPORT_RESULT_SCHEMA = {
    "type": "object",
    "required": ["schema_version", "command", "data_dir", "job_id", "source",
                 "frozen", "snapshot_version", "output_dir", "files", "conflicts", "dry_run"],
    "properties": {
        **_COMMON_RESULT_PROPS,
        "command": {"type": "string", "const": "export"},
        "job_id": _STR, "source": _STR, "frozen": _BOOL,
        "snapshot_version": _INT_NULL, "output_dir": _STR,
        "files": {"type": "array", "items": {"type": "object", "required": [
            "name", "path", "size", "sha256"],
            "properties": {"raw_name": _STR, "name": _STR, "path": _STR,
                           "size": _INT_NULL, "sha256": _STR, "status": _STR,
                           "reason": _STR}}},
        "conflicts": {"type": "array", "items": _STR}, "dry_run": _BOOL,
        "formats": {"type": ["array", "null"], "items": _STR},
        "exportable": _BOOL,
        "validation_status": _STR,
        "blockers": {"type": "array", "items": {"type": "object"}},
        "reason_codes": {"type": "array", "items": _STR},
        "definite_files": {"type": "array", "items": _STR},
        "conditional_files": {"type": "array", "items": _STR},
        "impossible_files": {"type": "array", "items": _STR},
        "conditional_reasons": {"type": "object"},
        "impossible_reasons": {"type": "object"},
        "file_plan": {"type": "array", "items": {"type": "object"}},
        "skipped_files": {"type": "array", "items": {"type": "object"}},
        "skipped_assets": {"type": "object"},
        "untranslated": UNTRANSLATED_SCHEMA,
        "page_range": _STR,
        "source_total_pages": _INT_NULL,
        "omitted_page_ranges": {"type": "array", "items": _STR},
        "partial_page_range": _BOOL,
        "page_scope": PAGE_SCOPE_SCHEMA,
        "tabular_mapping": {"type": ["object", "null"]},
    },
}

SNAPSHOT_FILE_SCHEMA = {
    "type": "object",
    "required": ["name", "path", "size", "sha256", "exists", "intact"],
    "properties": {
        "name": _STR, "path": _STR,
        "size": _INT_NULL, "actual_size": _INT_NULL,
        "sha256": _STR, "exists": _BOOL, "intact": _BOOL,
    },
}

SNAPSHOT_ROW_SCHEMA = {
    "type": "object",
    "required": ["snapshot_version", "created_at", "delivery_status", "files",
                 "integrity", "matches_current", "current", "diverged", "latest"],
    "properties": {
        "snapshot_version": _INT,
        "created_at": _STR,
        "delivery_status": _STR,
        "files": {"type": "array", "items": SNAPSHOT_FILE_SCHEMA},
        "integrity": _BOOL,
        "matches_current": _BOOL,
        "current": _BOOL,
        "diverged": _BOOL,
        "latest": _BOOL,
        "approval": {"type": "object"},
        "source_identity": {"type": "object"},
        "skipped_assets": {"type": "object"},
        "renderer_notes": {"type": "array"},
        "privacy_mode": _STR,
        "active_terminology_version": {"type": "object"},
        "translation_state_identity": _STR,
        "translation_truth_hash": _STR,
    },
}

SNAPSHOTS_RESULT_SCHEMA = {
    "type": "object",
    "required": ["schema_version", "command", "data_dir", "job_id", "count",
                 "latest_version", "snapshots"],
    "properties": {
        **_COMMON_RESULT_PROPS,
        "command": {"type": "string", "const": "snapshots"},
        "job_id": _STR,
        "count": _INT,
        "latest_version": _INT_NULL,
        "snapshots": {"type": "array", "items": SNAPSHOT_ROW_SCHEMA},
        "snapshot": SNAPSHOT_ROW_SCHEMA,
        "snapshot_version": _INT,
        "created_at": _STR,
        "delivery_status": _STR,
        "files": {"type": "array", "items": SNAPSHOT_FILE_SCHEMA},
        "integrity": _BOOL,
        "matches_current": _BOOL,
        "current": _BOOL,
        "diverged": _BOOL,
        "latest": _BOOL,
        "approval": {"type": "object"},
        "source_identity": {"type": "object"},
        "skipped_assets": {"type": "object"},
        "renderer_notes": {"type": "array"},
        "privacy_mode": _STR,
        "active_terminology_version": {"type": "object"},
        "translation_state_identity": _STR,
        "translation_truth_hash": _STR,
    },
}

BENCH_RESULT_SCHEMA = {
    "type": "object",
    "required": [
        "schema_version", "command", "data_dir", "work_dir", "suite", "mode",
        "sample_id", "sample_sha256", "segment_count", "max_segments",
        "target_lang", "metrics",
    ],
    "properties": {
        **_COMMON_RESULT_PROPS,
        "command": {"type": "string", "const": "bench"},
        "data_dir": _STR, "work_dir": _STR, "suite": _STR, "mode": _STR,
        "sample_id": _STR, "sample_sha256": _STR, "segment_count": _INT,
        "max_segments": _INT, "target_lang": _STR, "metrics": {"type": "object"},
        "noise_range": {"type": "object"},
    },
}

WAIT_RESULT_SCHEMA = {
    "type": "object",
    "required": [*STATUS_RESULT_SCHEMA["required"], "until", "reached"],
    "properties": {
        **STATUS_RESULT_SCHEMA["properties"],
        "command": {"type": "string", "const": "wait"},
        "until": {"type": "string",
                  "enum": ["done", "human", "any", "translated", "reviewed", "deliverable"]},
        "reached": {"type": "string",
                    "enum": ["done", "human", "translated", "reviewed", "deliverable"]},
    },
}

WATCH_RESULT_SCHEMA = {
    "type": "object",
    "required": [*STATUS_RESULT_SCHEMA["required"], "until", "reached",
                 "interval", "worker_alive"],
    "properties": {
        **STATUS_RESULT_SCHEMA["properties"],
        "command": {"type": "string", "const": "watch"},
        "until": {"type": "string", "enum": ["done", "human", "any"]},
        "reached": {"type": "string", "enum": ["done", "human", ""]},
        "interval": _NUM,
        "worker_alive": _BOOL,
    },
}


def _control_result_schema(command: str) -> Dict[str, Any]:
    return {
        "type": "object",
        "required": [
            "schema_version", "command", "data_dir", "job_id", "status",
            "status_label", "stage", "progress", "active", "worker_alive",
            "available_actions", "next_action", "error", "requested", "message",
        ],
        "properties": {
            **_COMMON_RESULT_PROPS,
            "command": {"type": "string", "const": command},
            "job_id": _STR,
            "status": _STR,
            "status_label": _STR,
            "stage": _STR,
            "progress": PROGRESS_SCHEMA,
            "active": _BOOL,
            "worker_alive": _BOOL,
            "available_actions": {"type": "array", "items": _STR},
            "next_action": _STR,
            "error": _STR,
            "requested": _BOOL,
            "message": _STR,
        },
    }


PAUSE_RESULT_SCHEMA = _control_result_schema("pause")
CANCEL_RESULT_SCHEMA = _control_result_schema("cancel")

LOGS_RESULT_SCHEMA = {
    "type": "object",
    "required": [
        "schema_version", "command", "data_dir", "job_id", "available", "path",
        "message", "tail", "total", "truncated", "count", "entries",
    ],
    "properties": {
        **_COMMON_RESULT_PROPS,
        "command": {"type": "string", "const": "logs"},
        "job_id": _STR,
        "available": _BOOL,
        "path": _STR,
        "message": _STR,
        "tail": _INT,
        "total": _INT,
        "truncated": _BOOL,
        "count": _INT,
        "entries": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["line", "text"],
                "properties": {"line": _INT, "text": _STR},
            },
        },
    },
}

_DOCTOR_BACKEND_SCHEMA = {
    "type": "object",
    "required": ["backend", "available", "remote", "state", "reason"],
    "properties": {
        "backend": _STR,
        "available": _BOOL,
        "remote": _BOOL,
        "state": _STR,
        "reason": _STR,
    },
}

DOCTOR_RESULT_SCHEMA = {
    "type": "object",
    "required": ["schema_version", "command", "data_dir", "ok", "checks"],
    "properties": {
        **_COMMON_RESULT_PROPS,
        "command": {"type": "string", "const": "doctor"},
        "ok": _BOOL,
        "checks": {
            "type": "object",
            "required": ["data_dir", "connections", "privacy", "ocr"],
            "properties": {
                "data_dir": {
                    "type": "object",
                    "required": ["ok", "path", "readable", "writable"],
                    "properties": {
                        "ok": _BOOL, "path": _STR,
                        "readable": _BOOL, "writable": _BOOL,
                    },
                },
                "connections": {
                    "type": "object",
                    "required": ["ok", "configured", "default", "saved_count",
                                 "saved", "problem", "code"],
                    "properties": {
                        "ok": _BOOL,
                        "configured": _BOOL,
                        "default": {
                            "type": ["object", "null"],
                            "required": ["label", "provider", "model"],
                            "properties": {
                                "label": _STR, "provider": _STR, "model": _STR,
                            },
                        },
                        "saved_count": _INT,
                        "saved": {"type": "array", "items": {
                            "type": "object",
                            "required": ["id", "name", "model", "reasoning_effort"],
                            "properties": {
                                "id": _STR, "name": _STR, "model": _STR,
                                "reasoning_effort": _STR,
                                "may_forward": {
                                    **_BOOL,
                                    "description": "该连接显式标记为可能经本机网关转发到云端",
                                },
                            },
                        }},
                        "problem": _STR,
                        "code": _STR,
                    },
                },
                "privacy": {
                    "type": "object",
                    "required": ["ok", "enabled", "online_required",
                                 "blocked", "reason"],
                    "properties": {
                        "ok": _BOOL, "enabled": _BOOL, "online_required": _BOOL,
                        "blocked": _BOOL, "reason": _STR,
                        "endpoint_local": {
                            **_BOOL,
                            "description": "当前连接地址是否为严格字面回环（不做 DNS 解析）",
                        },
                        "may_forward": {
                            **_BOOL,
                            "description": "请求是否可能经本机端点转发到外部；不能据此宣称不会外发",
                        },
                        "forwards_to_cloud": {
                            **_BOOL,
                            "description": "当前连接是否被显式标记为转发到云端；为真时隐私模式拦截",
                        },
                        "egress": {
                            **_STR,
                            "enum": ["external", "local_declared_forwarding",
                                     "local_endpoint_unconfirmed", "unknown"],
                            "description": "外发判断（同 run --dry-run 的 plan.egress；本机端点不再等于不会外发）",
                        },
                        "egress_note": {
                            **_STR,
                            "description": "面向人与 Agent 的外发说明",
                        },
                        "roles": {
                            "type": "object",
                            "description": "按角色披露（同 run --dry-run 的 plan.roles）：启用条件、实际模型、脱敏目标、配置来源、联网与隐私状态",
                            "additionalProperties": {"type": "object"},
                        },
                        "enabled_roles": {"type": "array", "items": _STR},
                        "blocked_roles": {"type": "array", "items": _STR},
                        "online_roles": {"type": "array", "items": _STR},
                    },
                },
                "ocr": {
                    "type": "object",
                    "required": ["ok", "local_available", "remote_available", "backends"],
                    "properties": {
                        "ok": _BOOL,
                        "local_available": {"type": "array", "items": _STR},
                        "remote_available": _BOOL,
                        "backends": {"type": "array", "items": _DOCTOR_BACKEND_SCHEMA},
                    },
                },
            },
        },
    },
}

SEGMENT_ROW_SCHEMA = {
    "type": "object",
    # --fields selects any subset of these fields, so no property is required
    # in the reusable row schema; the default (no --fields) emits all of them.
    "properties": {
        "segment_id": _STR,
        "segment_index": _INT,
        "segment_number": _INT,
        "source": _STR,
        "target": _STR,
        "status": _STR,
        "review_status": _STR,
        "reviewed": _BOOL,
        "target_provenance": _STR,
        "provenance": _STR,
        "from_tm": _BOOL,
        "human_edited": _BOOL,
        "human_accepted": _BOOL,
        "locked": _BOOL,
        "lock_kind": _STR_NULL,
        "unlockable": _BOOL,
        "excluded": _BOOL,
        "readonly": _BOOL,
        "retranslation_required": _BOOL,
        "glossary_entry_ids": {"type": "array", "items": _STR},
        "initial_target": _STR,
        "target_hash": _STR,
    },
}

SEGMENTS_RESULT_SCHEMA = {
    "type": "object",
    "required": ["schema_version", "command", "data_dir", "job_id",
                 "segment_count", "total", "range", "fields", "count", "segments"],
    "properties": {
        "schema_version": _INT,
        "command": {"const": "segments", "type": "string"},
        "data_dir": _STR,
        "job_id": _STR,
        "segment_count": _INT,
        "total": _INT,
        "range": {
            "type": ["object", "null"],
            "required": ["start", "end"],
            "properties": {"start": _INT, "end": _INT},
        },
        "fields": {"type": ["array", "null"], "items": _STR},
        "count": _INT,
        "segments": {"type": "array", "items": SEGMENT_ROW_SCHEMA},
    },
}

FINDING_EVIDENCE_SCHEMA = {
    "type": "object",
    "required": ["evidence_refs", "evidence_ids", "review_evidence",
                 "source_span", "target_span", "detected_text",
                 "duplicate_count", "stale_reason", "review_event_id"],
    "properties": {
        "evidence_refs": {"type": "array", "items": _STR},
        "evidence_ids": {"type": "array", "items": _STR},
        "review_evidence": {"type": "array", "items": {"type": "object"}},
        "source_span": _STR,
        "target_span": _STR,
        "detected_text": _STR,
        "duplicate_count": _INT,
        "stale_reason": _STR_NULL,
        "review_event_id": _STR_NULL,
    },
}

FINDING_ROW_SCHEMA = {
    "type": "object",
    "required": ["id", "finding_id", "core_finding_id", "type", "category",
                 "severity", "status", "resolved", "segment_index",
                 "segment_number", "segment_id", "reason", "summary", "source",
                 "target", "source_span", "target_span", "detected_text",
                 "explanation", "recommendation", "confidence", "detector",
                 "preferred_target", "suggested_target",
                 "requires_human_confirmation", "stale_reason", "review_event_id",
                 "evidence_refs", "evidence_ids", "evidence"],
    "properties": {
        "id": _STR,
        "finding_id": _STR,
        "core_finding_id": _STR,
        "type": _STR,
        "category": _STR,
        "severity": _STR,
        "status": _STR,
        "resolved": _BOOL,
        "segment_index": _INT_NULL,
        "segment_number": {"type": ["integer", "string"]},
        "segment_id": _STR_NULL,
        "reason": _STR,
        "summary": _STR,
        "source": _STR,
        "target": _STR,
        "source_span": _STR,
        "target_span": _STR,
        "detected_text": _STR,
        "explanation": _STR,
        "recommendation": _STR,
        "confidence": _ANY,
        "detector": _STR,
        "preferred_target": _STR,
        "suggested_target": _STR,
        "requires_human_confirmation": _BOOL,
        "stale_reason": _ANY,
        "review_event_id": _ANY,
        "evidence_refs": {"type": "array", "items": _STR},
        "evidence_ids": {"type": "array", "items": _STR},
        "evidence": FINDING_EVIDENCE_SCHEMA,
    },
}

CONSISTENCY_REPAIR_CHANGE_SCHEMA = {
    "type": "object",
    "required": ["index", "uid", "source", "before", "after"],
    "properties": {
        "index": _INT,
        "uid": _STR,
        "source": _STR,
        "before": _STR,
        "after": _STR,
        "observed": {"type": "array", "items": _STR},
        "readonly": _BOOL,
    },
}

CONSISTENCY_REPAIR_PROTECTED_SCHEMA = {
    "type": "object",
    "required": ["index", "reason", "label", "before"],
    "properties": {
        "index": _INT,
        "reason": _STR,
        "label": _STR,
        "before": _STR,
    },
}

CONSISTENCY_REPAIR_MANUAL_SCHEMA = {
    "type": "object",
    "required": ["index", "source", "before", "reason"],
    "properties": {
        "index": _INT,
        "source": _STR,
        "before": _STR,
        "reason": _STR,
    },
}

CONSISTENCY_REPAIR_SUGGESTION_SCHEMA = {
    "type": "object",
    "required": [
        "repair_id", "kind", "source", "preferred_target", "observed_targets",
        "usage", "segment_indexes", "changes", "protected", "manual",
        "summary", "finding_ids",
    ],
    "properties": {
        "repair_id": _STR,
        "kind": _STR,
        "entry_id": _STR,
        "entity_id": _STR,
        "source": _STR,
        "preferred_target": _STR,
        "observed_targets": {"type": "array", "items": _STR},
        "usage": _STR,
        "segment_indexes": {"type": "array", "items": _INT},
        "manual_indexes": {"type": "array", "items": _INT},
        "changes": {"type": "array", "items": CONSISTENCY_REPAIR_CHANGE_SCHEMA},
        "protected": {"type": "array", "items": CONSISTENCY_REPAIR_PROTECTED_SCHEMA},
        "manual": {"type": "array", "items": CONSISTENCY_REPAIR_MANUAL_SCHEMA},
        "finding_ids": {"type": "array", "items": _STR},
        "summary": _STR,
    },
}

FINDINGS_RESULT_SCHEMA = {
    "type": "object",
    "required": ["schema_version", "command", "data_dir", "job_id",
                 "severity", "count", "findings", "suggestion_count",
                 "repair_suggestions"],
    "properties": {
        "schema_version": _INT,
        "command": {"const": "findings", "type": "string"},
        "data_dir": _STR,
        "job_id": _STR,
        "severity": {"type": ["array", "null"], "items": _STR},
        "count": _INT,
        "findings": {"type": "array", "items": FINDING_ROW_SCHEMA},
        "suggestion_count": _INT,
        "repair_suggestions": {
            "type": "array", "items": CONSISTENCY_REPAIR_SUGGESTION_SCHEMA},
    },
}

CONSISTENCY_REPORT_LOCATION_SCHEMA = {
    "type": "object",
    "required": [
        "segment_index", "segment_number", "segment_id", "section_id",
        "section_topic", "source", "target", "before", "after", "action",
        "reason", "reason_code", "variants", "finding_ids",
    ],
    "properties": {
        "segment_index": _INT,
        "segment_number": _INT,
        "segment_id": _STR,
        "section_id": _STR,
        "section_topic": _STR,
        "source": _STR,
        "target": _STR,
        "before": _STR,
        "after": _STR,
        "action": _STR,
        "reason": _STR,
        "reason_code": _STR,
        "variants": {"type": "array", "items": _STR},
        "finding_ids": {"type": "array", "items": _STR},
    },
}

CONSISTENCY_REPORT_CONFLICT_SCHEMA = {
    "type": "object",
    "required": [
        "conflict_id", "kind", "category", "severity", "source",
        "preferred_target", "observed_targets", "usage", "occurrence_count",
        "repair_available", "repair_id", "changes_count", "protected_count",
        "manual_count", "reason", "basis", "finding_ids", "locations",
    ],
    "properties": {
        "conflict_id": _STR,
        "kind": _STR,
        "category": _STR,
        "severity": _STR,
        "source": _STR,
        "preferred_target": _STR,
        "observed_targets": {"type": "array", "items": _STR},
        "usage": _STR,
        "occurrence_count": _INT,
        "repair_available": _BOOL,
        "repair_id": _STR,
        "changes_count": _INT,
        "protected_count": _INT,
        "manual_count": _INT,
        "reason": _STR,
        "basis": _STR,
        "finding_ids": {"type": "array", "items": _STR},
        "locations": {
            "type": "array", "items": CONSISTENCY_REPORT_LOCATION_SCHEMA},
    },
}

CONSISTENCY_REPORT_SUMMARY_SCHEMA = {
    "type": "object",
    "required": [
        "total_conflicts", "total_occurrences", "total_segments",
        "repairable_conflicts", "unrepairable_conflicts", "segment_count",
        "by_severity", "by_category", "by_kind",
    ],
    "properties": {
        "total_conflicts": _INT,
        "total_occurrences": _INT,
        "total_segments": _INT,
        "repairable_conflicts": _INT,
        "unrepairable_conflicts": _INT,
        "segment_count": _INT,
        "by_severity": {
            "type": "object",
            "required": ["blocking", "actionable", "informational"],
            "properties": {
                "blocking": _INT, "actionable": _INT, "informational": _INT,
            },
        },
        "by_category": {
            "type": "object",
            "required": ["terminology", "entity"],
            "properties": {"terminology": _INT, "entity": _INT},
        },
        "by_kind": {"type": "object"},
    },
}

CONSISTENCY_REPORT_DOCUMENT_SCHEMA = {
    "type": "object",
    "required": ["version", "document_type", "job_id", "summary", "conflicts"],
    "properties": {
        "version": _INT,
        "document_type": {"const": "consistency_report", "type": "string"},
        "job_id": _STR,
        "summary": CONSISTENCY_REPORT_SUMMARY_SCHEMA,
        "conflicts": {
            "type": "array", "items": CONSISTENCY_REPORT_CONFLICT_SCHEMA},
    },
}

CONSISTENCY_RESULT_SCHEMA = {
    "type": "object",
    "required": ["schema_version", "command", "data_dir", "job_id", "count",
                 "summary", "report", "exported_path", "export_format"],
    "properties": {
        "schema_version": _INT,
        "command": {"const": "consistency", "type": "string"},
        "data_dir": _STR,
        "job_id": _STR,
        "count": _INT,
        "summary": CONSISTENCY_REPORT_SUMMARY_SCHEMA,
        "report": CONSISTENCY_REPORT_DOCUMENT_SCHEMA,
        "exported_path": _STR,
        "export_format": _STR,
    },
}

NAME_ROW_SCHEMA = {
    "type": "object",
    "required": ["id", "source_form", "preferred_target", "observed_target",
                 "entity_type", "behavior", "status", "provenance", "confidence",
                 "scope", "aliases", "accepted_variants", "notes",
                 "first_seen_segment", "occurrences", "segment_ids", "evidence",
                 "source_evidence"],
    "properties": {
        "id": _STR,
        "source_form": _STR,
        "preferred_target": _STR,
        "observed_target": _STR,
        "entity_type": _STR,
        "behavior": _STR,
        "status": _STR,
        "provenance": _STR,
        "confidence": _ANY,
        "scope": _STR,
        "aliases": {"type": "array", "items": _STR},
        "accepted_variants": {"type": "array", "items": _STR},
        "notes": _STR,
        "first_seen_segment": _ANY,
        "occurrences": {"type": "array", "items": _INT},
        "segment_ids": {"type": "array", "items": _STR},
        "evidence": {"type": "array", "items": {"type": "object"}},
        "source_evidence": {"type": "array", "items": {"type": "object"}},
    },
}

NAME_CONFLICT_SCHEMA = {
    "type": "object",
    "required": ["id", "type", "severity", "source_form", "reason",
                 "preferred_target", "observed_targets", "segment_index",
                 "segment_indexes", "detector", "occurrences"],
    "properties": {
        "id": _STR,
        "type": {"const": "entity_conflict", "type": "string"},
        "severity": _STR,
        "source_form": _STR,
        "reason": _STR,
        "preferred_target": _STR,
        "observed_targets": {"type": "array", "items": _STR},
        "segment_index": _INT_NULL,
        "segment_indexes": {"type": "array", "items": _INT},
        "detector": _STR,
        "occurrences": {"type": "array", "items": {"type": "object"}},
    },
}

NAMES_RESULT_SCHEMA = {
    "type": "object",
    "required": ["schema_version", "command", "data_dir", "job_id",
                 "count", "names", "unresolved_count", "conflicts"],
    "properties": {
        "schema_version": _INT,
        "command": {"const": "names", "type": "string"},
        "data_dir": _STR,
        "job_id": _STR,
        "count": _INT,
        "names": {"type": "array", "items": NAME_ROW_SCHEMA},
        "unresolved_count": _INT,
        "conflicts": {"type": "array", "items": NAME_CONFLICT_SCHEMA},
    },
}

VALIDATE_FINDING_SCHEMA = {
    "type": "object",
    "required": ["source", "kind", "code", "severity", "type",
                 "segment_index", "message"],
    "properties": {
        "source": _STR,
        "kind": _STR,
        "code": _STR,
        "severity": _STR,
        "type": _STR,
        "category": _STR,
        "detector": _STR,
        "segment_index": _INT_NULL,
        "message": _STR,
        "id": _STR,
        "source_form": _STR,
        "preferred_target": _STR,
        "observed_targets": {"type": "array", "items": _STR},
    },
}

FIDELITY_ROW_SCHEMA = {
    "type": "object",
    "required": ["kind", "source_count", "exported_count", "delta", "status"],
    "properties": {
        "kind": _STR,
        "source_count": _INT,
        "exported_count": _INT,
        "delta": _INT,
        "status": _STR,
        "matched_count": _INT,
        "mismatched_count": _INT,
        "reported_count": _INT,
        "report_mismatch": _BOOL,
    },
}

PDF_PAGE_FIDELITY_SCHEMA = {
    "type": "object",
    "required": ["page", "status"],
    "properties": {
        "page": _INT,
        "status": _STR,
    },
}

PDF_PAGES_FIDELITY_SCHEMA = {
    "type": "object",
    "required": [
        "source_page_count", "exported_page_count", "page_count_match",
        "written_pages", "unwritten_pages", "no_text_layer_pages", "pages",
    ],
    "properties": {
        "source_page_count": _INT,
        "exported_page_count": _INT,
        "page_count_match": _BOOL,
        "written_pages": _INT,
        "unwritten_pages": _INT,
        "no_text_layer_pages": _INT,
        "pages": {"type": "array", "items": PDF_PAGE_FIDELITY_SCHEMA},
    },
}

TABULAR_FIDELITY_SCHEMA = {
    "type": "object",
    "required": [
        "source_unit_count",
        "exported_unit_count",
        "unit_order_match",
        "checked_target_units",
        "matched_target_units",
        "mismatched_target_units",
        "unwritten_target_units",
        "untranslated_count",
        "untranslated_unit_ids",
        "non_target_mismatch_count",
        "skipped_sheets_checked",
        "skipped_sheets_mismatch_count",
    ],
    "properties": {
        "source_unit_count": _INT,
        "exported_unit_count": _INT,
        "unit_order_match": _BOOL,
        "checked_target_units": _INT,
        "matched_target_units": _INT,
        "mismatched_target_units": _INT,
        "unwritten_target_units": _INT,
        "untranslated_count": _INT,
        "untranslated_unit_ids": {"type": "array", "items": _STR},
        "non_target_mismatch_count": _INT,
        "skipped_sheets_checked": _INT,
        "skipped_sheets_mismatch_count": _INT,
    },
}

FIDELITY_RESULT_SCHEMA = {
    "type": "object",
    "required": [
        "status", "checked", "ok", "source_format", "exported_format",
        "has_translated_content", "summary", "rows", "report_discrepancies",
    ],
    "properties": {
        "status": _STR,
        "reason": _STR,
        "checked": _BOOL,
        "ok": _BOOL,
        "source_format": _STR,
        "exported_format": _STR,
        "has_translated_content": _BOOL,
        "translated_sample_matched": _INT,
        "translated_sample_total": _INT,
        "summary": {"type": "object"},
        "rows": {"type": "array", "items": FIDELITY_ROW_SCHEMA},
        "report_discrepancies": {"type": "array", "items": {"type": "object"}},
        "pdf_pages": PDF_PAGES_FIDELITY_SCHEMA,
        "tabular": TABULAR_FIDELITY_SCHEMA,
    },
}

VALIDATE_RESULT_SCHEMA = {
    "type": "object",
    "required": ["schema_version", "command", "data_dir", "job_id", "status",
                 "validation_status", "blocking", "has_blockers", "blocking_count",
                 "can_deliver", "issues", "validation_issues", "review_issues",
                 "blockers", "findings", "entity_conflicts", "review_required",
                 "review_gate_required", "review_gate_ready", "delivery",
                 "next_action"],
    "properties": {
        "schema_version": _INT,
        "command": {"const": "validate", "type": "string"},
        "data_dir": _STR,
        "job_id": _STR,
        "status": _STR,
        "validation_status": _STR,
        "blocking": _BOOL,
        "has_blockers": _BOOL,
        "blocking_count": _INT,
        "can_deliver": _BOOL,
        "issues": {"type": "array", "items": _STR},
        "validation_issues": {"type": "array", "items": {"type": "object"}},
        "review_issues": {"type": "array", "items": _STR},
        "blockers": {"type": "array", "items": {"type": "object"}},
        "findings": {"type": "array", "items": VALIDATE_FINDING_SCHEMA},
        "entity_conflicts": _INT,
        "review_required": _BOOL,
        "review_gate_required": _BOOL,
        "review_gate_ready": _BOOL,
        "delivery": {"type": "object"},
        "next_action": _STR,
        "page_range": _STR,
        "source_total_pages": _INT_NULL,
        "omitted_page_ranges": {"type": "array", "items": _STR},
        "partial_page_range": _BOOL,
        "page_scope": PAGE_SCOPE_SCHEMA,
        "fidelity": FIDELITY_RESULT_SCHEMA,
    },
}

CANDIDATE_ROW_SCHEMA = {
    "type": "object",
    "required": [
        "candidate_id", "segment_uid", "segment_index", "segment_id", "source",
        "baseline_target", "target", "candidate_target", "current_target",
        "target_hash", "base_hash", "change_hash", "origin", "origin_label",
        "instruction", "author", "candidate_source", "change_source",
        "rationale", "provider", "model", "generated_at", "usage", "status",
        "status_label", "adoptable", "conflict", "conflict_reason",
        "protection", "protection_labels", "protected", "checks",
        "finding_ids", "diff", "resolved_at", "note", "adopted_revision", "line",
    ],
    "properties": {
        "candidate_id": _STR,
        "segment_uid": _STR,
        "segment_index": _INT_NULL,
        "segment_id": _STR,
        "source": _STR,
        "baseline_target": _STR,
        "target": _STR,
        "candidate_target": _STR,
        "current_target": _STR,
        "target_hash": _STR_NULL,
        "base_hash": _STR,
        "change_hash": _STR,
        "origin": _STR,
        "origin_label": _STR,
        "instruction": _STR,
        "author": _STR,
        "candidate_source": _STR,
        "change_source": _STR,
        "rationale": _STR,
        "provider": _STR,
        "model": _STR,
        "generated_at": _STR,
        "usage": {"type": "object"},
        "status": _STR,
        "status_label": _STR,
        "adoptable": _BOOL,
        "conflict": _STR_NULL,
        "conflict_reason": _STR,
        "protection": {"type": "array", "items": _STR},
        "protection_labels": {"type": "array", "items": _STR},
        "protected": _BOOL,
        "checks": {"type": "object"},
        "finding_ids": {"type": "array", "items": _STR},
        "diff": {"type": "object"},
        "resolved_at": {"type": ["string", "null"]},
        "note": _STR,
        "adopted_revision": _ANY,
        "line": _INT_NULL,
    },
}

PROPOSE_REJECTED_SCHEMA = {
    "type": "object",
    "required": ["line", "segment_id", "base_hash", "code", "stale", "reason"],
    "properties": {
        "line": _INT,
        "segment_id": _STR,
        "base_hash": _STR,
        "code": _STR,
        "stale": _BOOL,
        "reason": _STR,
    },
}

PROPOSE_DUPLICATE_SCHEMA = {
    "type": "object",
    "required": ["line", "segment_id", "candidate_id", "status", "reason"],
    "properties": {
        "line": _INT,
        "segment_id": _STR,
        "candidate_id": _STR,
        "status": _STR,
        "reason": _STR,
        "of_line": _INT,
    },
}

PROPOSE_RESULT_SCHEMA = {
    "type": "object",
    "required": [
        "schema_version", "command", "data_dir", "job_id", "dry_run",
        "needs_human", "status",
        "next_action", "gui_target", "created_count", "rejected_count",
        "accepted_count", "duplicate_count", "created", "accepted",
        "would_create", "rejected", "duplicates", "validation",
        "validation_status", "blocking_count", "can_deliver", "issues",
    ],
    "properties": {
        "schema_version": _INT,
        "command": {"const": "propose", "type": "string"},
        "data_dir": _STR,
        "job_id": _STR,
        "dry_run": _BOOL,
        "needs_human": _BOOL,
        "status": {"type": "string", "enum": ["dry_run", "needs_human"]},
        "next_action": _STR,
        "gui_target": _STR,
        "created_count": _INT,
        "accepted_count": _INT,
        "rejected_count": _INT,
        "duplicate_count": _INT,
        "created": {"type": "array", "items": CANDIDATE_ROW_SCHEMA},
        "accepted": {"type": "array", "items": CANDIDATE_ROW_SCHEMA},
        "would_create": {"type": "array", "items": CANDIDATE_ROW_SCHEMA},
        "rejected": {"type": "array", "items": PROPOSE_REJECTED_SCHEMA},
        "duplicates": {"type": "array", "items": PROPOSE_DUPLICATE_SCHEMA},
        "validation": VALIDATE_RESULT_SCHEMA,
        "validation_status": _STR,
        "blocking_count": _INT,
        "can_deliver": _BOOL,
        "issues": {"type": "array", "items": _STR},
        "mode": _STR,
        "repair_id": _STR,
        "kind": _STR,
        "source": _STR,
        "preferred_target": _STR,
        "preview": CONSISTENCY_REPAIR_SUGGESTION_SCHEMA,
        "selected": {"type": "array", "items": _INT},
        "would_change": {"type": "array", "items": CONSISTENCY_REPAIR_CHANGE_SCHEMA},
        "changed": _INT,
        "indexes": {"type": "array", "items": _INT},
        "skipped": _INT,
        "over_length_total": _INT,
        "eligible_count": _INT,
        "estimated_calls": _INT,
        "llm_calls": _INT,
        "skipped_by_reason": {"type": "object"},
        "rejected_by_reason": {"type": "object"},
        "still_over_length_count": _INT,
        "still_over_length_unit_ids": {"type": "array", "items": _STR},
    },
}

CANDIDATES_RESULT_SCHEMA = {
    "type": "object",
    "required": [
        "schema_version", "command", "data_dir", "job_id", "count",
        "pending_count", "candidates",
    ],
    "properties": {
        "schema_version": _INT,
        "command": {"const": "candidates", "type": "string"},
        "data_dir": _STR,
        "job_id": _STR,
        "count": _INT,
        "pending_count": _INT,
        "candidates": {"type": "array", "items": CANDIDATE_ROW_SCHEMA},
    },
}

BIBLE_ITEM_SCHEMA = {
    "type": "object",
    "required": ["category", "segment_uid", "reason", "detail"],
    "properties": {
        "category": _STR,
        "segment_uid": _STR,
        "segment_index": _INT_NULL,
        "start": _INT,
        "end": _INT,
        "surface": _STR,
        "old_decision": _STR_NULL,
        "new_decision": _STR_NULL,
        "reason": _STR,
        "detail": _STR,
        "old_rule_id": _STR_NULL,
        "new_rule_id": _STR_NULL,
        "old_rule_version": _ANY,
        "new_rule_version": _ANY,
        "speaker": _STR_NULL,
        "addressee": _STR_NULL,
        "usage": _STR_NULL,
        "baseline": {"type": ["object", "null"]},
        "finding_ids": {"type": "array", "items": _STR},
        "protection": {"type": "array", "items": _STR},
        "target_span": {"type": ["array", "null"]},
        "old_target_text": _STR,
        "new_target_text": _STR,
    },
}

BIBLE_RESULT_SCHEMA = {
    "type": "object",
    "required": [
        "schema_version", "command", "data_dir", "action", "job_id",
        "status", "preview_id", "tier", "read_only", "saved",
        "confirmation_required", "exit_code", "applicable", "protected",
        "exception", "changed", "needs_review", "already_ok", "categories",
        "rows", "counts", "applied", "skipped", "changed_indexes",
        "operation_id", "decision_log_ids", "warnings",
    ],
    "properties": {
        **_COMMON_RESULT_PROPS,
        "command": {"const": "bible", "type": "string"},
        "data_dir": _STR,
        "action": {"type": "string", "enum": ["preview", "apply"]},
        "job_id": _STR,
        "status": _STR,
        "preview_id": _STR,
        "tier": {"type": "string", "enum": ["segment", "chapter", "book"]},
        "read_only": _BOOL,
        "saved": _BOOL,
        "confirmation_required": _BOOL,
        "confirm_required": _BOOL,
        "needs_human": _BOOL,
        "confirmed": _BOOL,
        "actor": _STR,
        "exit_code": _INT,
        "applicable": {"type": "array", "items": BIBLE_ITEM_SCHEMA},
        "protected": {"type": "array", "items": BIBLE_ITEM_SCHEMA},
        "exception": {"type": "array", "items": BIBLE_ITEM_SCHEMA},
        "changed": {"type": "array", "items": BIBLE_ITEM_SCHEMA},
        "needs_review": {"type": "array", "items": BIBLE_ITEM_SCHEMA},
        "already_ok": {"type": "array", "items": BIBLE_ITEM_SCHEMA},
        "categories": {"type": "object"},
        "rows": {"type": "array", "items": {"type": "object"}},
        "diffs": {"type": "array", "items": {"type": "object"}},
        "counts": {"type": "object"},
        "finding_ids": {"type": "array", "items": _STR},
        "rules_fingerprint": _STR,
        "evidence_fingerprint": _STR,
        "approval_fingerprint": _STR,
        "old_rules_fingerprint": _STR,
        "new_rules_fingerprint": _STR,
        "baselines": {"type": "object"},
        "preview": {"type": "object"},
        "applied": {"type": "array", "items": {"type": "object"}},
        "skipped": {"type": "array", "items": {"type": "object"}},
        "changed_indexes": {"type": "array", "items": _INT},
        "operation_id": _STR,
        "decision_log_ids": {"type": "array", "items": _STR},
        "warnings": {"type": "array", "items": _STR},
        "settings_changed": _BOOL,
        "reason": _STR,
        "message": _STR,
        "hint": _STR,
    },
}

APPROVAL_RESULT_SCHEMA = {
    "type": "object",
    "required": [
        "schema_version", "command", "data_dir", "operation", "changed",
        "start_allowed", "reason", "ok", "warnings",
    ],
    "properties": {
        "schema_version": _INT,
        "command": {"const": "approval", "type": "string"},
        "data_dir": _STR,
        "operation": _STR,
        "job_id": _STR,
        "changed": _BOOL,
        "start_allowed": _BOOL,
        "reason": _STR,
        "ok": _BOOL,
        "order_id": _STR,
        "version": _INT_NULL,
        "approved_version": _INT_NULL,
        "started_version": _INT_NULL,
        "start_attempt_id": _STR,
        "proposal_hash": _STR,
        "source_signature": _STR,
        "proposal_ids": {"type": "array", "items": _STR},
        "strict_terms": {"type": "object"},
        "materialized": {"type": "object"},
        "frozen_glossary_version": _INT_NULL,
        "frozen_glossary_hash": _STR_NULL,
        "conflicts": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["entry_type", "source", "existing_target",
                             "proposed_target"],
                "properties": {
                    "entry_type": _STR,
                    "type": _STR,
                    "kind": _STR,
                    "source": _STR,
                    "existing_target": _STR,
                    "old_target": _STR,
                    "proposed_target": _STR,
                    "new_target": _STR,
                },
            },
        },
        "warnings": {"type": "array", "items": _STR},
        "message": _STR,
    },
}

_PROJECT_ROW_PROPS = {
    "project_id": _STR_NULL,
    "name": _STR,
    "description": _STR,
    "is_system": _BOOL,
    "status": _STR,
    "archived": _BOOL,
    "archived_at": _STR,
    "created_at": _STR,
    "updated_at": _STR,
    "glossary_count": _INT,
    "glossary_version": _ANY,
    "glossary_hash": _STR,
    "style_rule_count": _INT,
    "translation_memory_count": _INT,
    "human_decision_count": _INT,
    "promotion_count": _INT,
    "pending_conflict_count": _INT,
    "source_lang": _STR,
    "target_lang": _STR,
    "direction_inferred": _BOOL,
    "job_count": _INT,
    "job_ids": {"type": "array", "items": _STR},
    "jobs": {"type": "array", "items": JOB_SUMMARY_SCHEMA},
}

PROJECT_ROW_SCHEMA = {
    "type": "object",
    "required": [
        "project_id", "name", "description", "is_system", "status",
        "archived", "archived_at", "created_at", "updated_at",
        "glossary_count", "glossary_version", "glossary_hash",
        "style_rule_count", "translation_memory_count",
        "human_decision_count", "promotion_count",
        "pending_conflict_count", "job_count", "job_ids", "jobs",
    ],
    "properties": _PROJECT_ROW_PROPS,
}

PROJECTS_RESULT_SCHEMA = {
    "type": "object",
    "required": [
        "schema_version", "command", "data_dir", "action", "count",
        "projects",
    ],
    "properties": {
        **_COMMON_RESULT_PROPS,
        "command": {"const": "projects", "type": "string"},
        "action": _STR,
        "created": _BOOL,
        "dry_run": _BOOL,
        "count": _INT,
        "projects": {"type": "array", "items": PROJECT_ROW_SCHEMA},
        "project": PROJECT_ROW_SCHEMA,
        **_PROJECT_ROW_PROPS,
    },
}

COMMANDS: Dict[str, Dict[str, Any]] = {
    **command_schemas(),
    "jobs": {
        "summary": "列出任务（状态/项目/文件名或任务 ID 搜索、稳定排序、数量限制），找回任务 ID",
        "arguments": [
            {"name": "--status", "type": "string", "required": False,
             "description": "只列出运行/任务状态等于该值的任务"},
            {"name": "--project", "type": "string", "required": False,
             "description": "只列出属于该项目 ID 的任务"},
            {"name": "--search", "type": "string", "required": False,
             "description": "按文件名或任务 ID 不区分大小写搜索（可与筛选组合）"},
            {"name": "--sort", "type": "string", "required": False,
             "description": "排序字段：updated（默认）/ filename / job_id / status / project"},
            {"name": "--order", "type": "string", "required": False,
             "description": "排序方向：asc / desc（默认 updated 为 desc，其余 asc；同值按 job_id 稳定排序）"},
            {"name": "--limit", "type": "integer", "required": False,
             "description": "最多返回的任务数（非负整数；空结果返回 jobs: []）"},
            *_COMMON_ARGS,
        ],
        "result_schema": JOBS_RESULT_SCHEMA,
    },
    "show": {
        "summary": "单个任务的完整视图：摘要、运行状态、阻塞项、可执行操作与有效配置来源",
        "arguments": [
            {"name": "JOB", "type": "string", "required": True,
             "description": "任务 ID"},
            *_COMMON_ARGS,
        ],
        "result_schema": SHOW_RESULT_SCHEMA,
    },
    "status": {
        "summary": "读取任务运行视图、交付预检和用量摘要；被阻塞的任务也返回 0",
        "arguments": [
            {"name": "JOB", "type": "string", "required": True,
             "description": "任务 ID"},
            *_COMMON_ARGS,
        ],
        "result_schema": STATUS_RESULT_SCHEMA,
    },
    "usage": {
        "summary": "供应商上报用量与字符估算分开列出，未上报为 null",
        "arguments": [
            {"name": "JOB", "type": "string", "required": True,
             "description": "任务 ID"},
            *_COMMON_ARGS,
        ],
        "result_schema": USAGE_RESULT_SCHEMA,
    },
    "schema": {
        "summary": "列出命令、参数与结果 schema（版本化契约）",
        "arguments": [
            {"name": "COMMAND", "type": "string", "required": False,
             "description": "只返回指定命令的 schema"},
            *_COMMON_ARGS,
        ],
        "result_schema": SCHEMA_RESULT_SCHEMA,
    },
}

COMMANDS.update({
    "run": {
        "summary": "从终端启动一本书的翻译任务；先打印任务 ID，再前台等待",
        "arguments": [
            {"name": "SOURCE", "type": "string", "required": True, "description": "源文件路径"},
            {"name": "--target", "type": "string", "required": False, "description": "目标语言"},
            {"name": "--preset", "type": "string", "required": False, "description": "fast / standard / precise"},
            {"name": "--source", "type": "string", "required": False,
             "description": "原文语言（如 English / 简体中文；省略时自动判断）"},
            {"name": "--style", "type": "string", "required": False,
             "description": "预设风格：academic / technical / professional / literary / legal / publicity / general"},
            {"name": "--project", "type": "string", "required": False, "description": "项目 ID"},
            {"name": "--connection", "type": "string", "required": False,
             "description": "覆盖翻译角色的已保存连接（名称或 ID）；不覆盖其他角色"},
            {"name": "--reviewer-connection", "type": "string", "required": False,
             "description": "覆盖审校角色的已保存连接（名称或 ID）"},
            {"name": "--auxiliary-connection", "type": "string", "required": False,
             "description": "覆盖辅助角色的已保存连接（名称或 ID）"},
            {"name": "--vision-connection", "type": "string", "required": False,
             "description": "覆盖视觉/OCR 角色的已保存连接（名称或 ID；--ocr-connection 为别名）"},
            {"name": "--pages", "type": "string", "required": False,
             "description": "仅 PDF：只导入指定页码范围（含首尾，如 69-163）"},
            {"name": "--mapping", "type": "string", "required": False,
             "description": "仅表格文件（CSV/TSV/XLSX）：指定列映射 JSON 文件路径"},
            {"name": "--dry-run", "type": "boolean", "required": False, "description": "只输出计划，不调模型、不写任务"},
            {"name": "--reuse-existing", "type": "boolean", "required": False,
             "description": "显式复用同内容任务已有结果（配置不同也不重译、不调用模型；披露实际来源与差异）"},
            {"name": "--new-task", "type": "boolean", "required": False,
             "description": "显式另建任务：保留旧任务及其人工译文、锁定、快照与项目归属，按当前请求配置运行"},
            {"name": "--detach", "type": "boolean", "required": False,
             "description": "后台运行：先返回可查任务 ID，关闭终端后任务继续；可用 wait/pause/resume/cancel 控制"},
            {"name": "--ocr-mode", "type": "string", "required": False,
             "description": "OCR 模式：auto 自动判断是否需要 OCR；force 强制 OCR；off 禁用 OCR 仅用文本层（可选 auto / force / off）"},
            {"name": "--ocr-engine", "type": "string", "required": False,
             "description": "OCR 引擎：auto 自动选择；tesseract / paddle 本机引擎；online 调用视觉模型（需配置 vision 连接）（可选 auto / tesseract / paddle / online）"},
            *_USAGE_CAP_ARGS,
            *_COMMON_ARGS,
        ],
        "result_schema": RUN_RESULT_SCHEMA,
    },
    "resume": {
        "summary": "恢复未完成的翻译任务并前台等待",
        "arguments": [
            {"name": "JOB", "type": "string", "required": True, "description": "任务 ID"},
            {"name": "--connection", "type": "string", "required": False,
             "description": "覆盖翻译角色的已保存连接（名称或 ID）；不覆盖其他角色"},
            {"name": "--reviewer-connection", "type": "string", "required": False,
             "description": "覆盖审校角色的已保存连接（名称或 ID）；恢复任务同样核对"},
            {"name": "--auxiliary-connection", "type": "string", "required": False,
             "description": "覆盖辅助角色的已保存连接（名称或 ID）；恢复任务同样核对"},
            {"name": "--vision-connection", "type": "string", "required": False,
             "description": "覆盖视觉/OCR 角色的已保存连接（名称或 ID；--ocr-connection 为别名）；恢复任务同样核对"},
            *_USAGE_CAP_ARGS,
            *_COMMON_ARGS,
        ],
        "result_schema": RESUME_RESULT_SCHEMA,
    },
    "export": {
        "summary": "导出工作稿（--working）或冻结交付快照（--snapshot N），不冻结新版本",
        "arguments": [
            {"name": "JOB", "type": "string", "required": True, "description": "任务 ID"},
            {"name": "--working", "type": "boolean", "required": False, "description": "导出当前工作稿（未冻结）"},
            {"name": "--snapshot", "type": "integer", "required": False, "description": "导出一个已冻结快照版本"},
            {"name": "--format", "type": "string", "required": False,
             "description": "按格式导出：docx / bilingual-docx / pdf / original-pdf / original-docx / epub / bilingual-epub / markdown / original-tabular / terms-xlsx / evidence / tbx / tmx / jsonl / annotated-docx / review-report / report / cases / academic-workspace（可重复或逗号分隔）"},
            {"name": "--output", "type": "string", "required": True, "description": "输出目录（绝对路径返回）"},
            {"name": "--dry-run", "type": "boolean", "required": False, "description": "只列计划文件，不写入"},
            *_COMMON_ARGS,
        ],
        "result_schema": EXPORT_RESULT_SCHEMA,
    },
    "snapshots": {
        "summary": "只读列出冻结交付快照的版本、时间、文件、完整性与当前稿差异；可查看指定版本详情",
        "arguments": [
            {"name": "JOB", "type": "string", "required": True, "description": "任务 ID"},
            {"name": "VERSION", "type": "integer", "required": False,
             "description": "可选：只查看该版本的详情"},
            {"name": "--version", "type": "integer", "required": False,
             "description": "只查看该版本的详情（与位置参数 VERSION 二选一）"},
            *_COMMON_ARGS,
        ],
        "result_schema": SNAPSHOTS_RESULT_SCHEMA,
    },
})

COMMANDS.update({
    "bench": {
        "summary": "运行离线 Bench 小样套件（smoke / entity_consistency），使用独立隔离工作目录",
        "arguments": [
            {"name": "--suite", "type": "string", "required": False,
             "description": "套件名（smoke / entity_consistency，默认 smoke；其他值返回 unknown_suite）"},
            {"name": "--repeat-runs", "type": "integer", "required": False,
             "description": "同一离线配置重复运行次数（>=2 时预热后测量本机耗时与 noise_range；默认 1）"},
            *_COMMON_ARGS,
        ],
        "result_schema": BENCH_RESULT_SCHEMA,
    },
    "connections": {
        "summary": "列出已保存连接、add 用 --api-key-env 新建连接、test 在线测试已保存连接（不传稿件、不输出密钥）",
        "arguments": [
            {"name": "ACTION", "type": "string", "required": False,
             "description": "可选 add（新建连接）或 test（在线测试已保存连接）；省略则列出连接"},
            {"name": "CONNECTION", "type": "string", "required": False,
             "description": "test 时可选：已保存连接名称或 ID（省略则测试当前默认翻译连接）"},
            {"name": "--connection", "type": "string", "required": False,
             "description": "test 时指定已保存连接名称或 ID"},
            {"name": "--timeout", "type": "number", "required": False,
             "description": "test 超时秒数（默认 10；必须大于 0）"},
            {"name": "--name", "type": "string", "required": False,
             "description": "连接名称（add 必填；test 时也可用作连接选择）"},
            {"name": "--provider", "type": "string", "required": False,
             "description": "提供商（add 必填，如 OpenAI / DeepSeek / Local Gateway）"},
            {"name": "--model", "type": "string", "required": False,
             "description": "默认模型（add 必填）"},
            {"name": "--api-key-env", "type": "string", "required": False,
             "description": "保存 API Key 的环境变量名（add 用；只传变量名，不传密钥值）"},
            {"name": "--base-url", "type": "string", "required": False,
             "description": "API 地址（自定义中转站 / Local Gateway 必填）"},
            {"name": "--may-forward", "type": "boolean", "required": False,
             "description": "本机网关连接标记为可能转发到云端；按联网处理，隐私模式会拦截"},
            *_COMMON_ARGS,
        ],
        "result_schema": CONNECTIONS_RESULT_SCHEMA,
    },
    "projects": {
        "summary": _project_admin.SUMMARY,
        "arguments": [*_project_admin.ARGUMENTS, *_COMMON_ARGS],
        "result_schema": PROJECTS_RESULT_SCHEMA,
    },
    "wait": {
        "summary": "只读等待 GUI 或另一进程里的任务达到完成或需人工确认状态",
        "arguments": [
            {"name": "JOB", "type": "string", "required": True, "description": "任务 ID"},
            {"name": "--until", "type": "string", "required": False,
             "enum": ["done", "human", "any", "translated", "reviewed", "deliverable"],
             "description": "等待目标：done / human / any / translated / reviewed / deliverable（默认 any）"},
            {"name": "--timeout", "type": "number", "required": False,
             "description": "超时秒数（默认一直等待；超时退出码 4）"},
            *_COMMON_ARGS,
        ],
        "result_schema": WAIT_RESULT_SCHEMA,
    },
    "doctor": {
        "summary": "自检数据目录、连接、隐私模式与 OCR 资源；不输出密钥、不联网",
        "arguments": [*_COMMON_ARGS],
        "result_schema": DOCTOR_RESULT_SCHEMA,
    },
    "segments": {
        "summary": "只读读取每段原文、译文、状态、锁定与来源，并带稳定 segment_id 和 target_hash",
        "arguments": [
            {"name": "JOB", "type": "string", "required": True, "description": "任务 ID"},
            {"name": "--range", "type": "string", "required": False,
             "description": "段落下标半开区间 A:B（0 起始，含 A 不含 B）"},
            {"name": "--fields", "type": "string", "required": False,
             "description": "逗号分隔的字段子集，例如 segment_id,target_hash"},
            {"name": "--jsonl", "type": "boolean", "required": False,
             "description": "每段输出一行 JSON（stdout），每行带 schema_version: 1"},
            *_COMMON_ARGS,
        ],
        "result_schema": SEGMENTS_RESULT_SCHEMA,
    },
    "findings": {
        "summary": "只读读取审校发现项、证据与定向一致性回修建议（可按严重度过滤）",
        "arguments": [
            {"name": "JOB", "type": "string", "required": True, "description": "任务 ID"},
            {"name": "--severity", "type": "string", "required": False,
             "description": "严重度过滤：blocking / actionable / informational（可重复或逗号分隔）"},
            {"name": "--jsonl", "type": "boolean", "required": False,
             "description": "每条发现项输出一行 JSON（stdout），每行带 schema_version: 1"},
            *_COMMON_ARGS,
        ],
        "result_schema": FINDINGS_RESULT_SCHEMA,
    },
    "consistency": {
        "summary": "只读生成全书一致性报告（术语/实体名冲突按严重度与出现次数排序，附段落定位与依据）；可回修冲突带 repair_id（用 propose --repair-id 预览并确认统一），可显式导出 Markdown/JSON",
        "arguments": [
            {"name": "JOB", "type": "string", "required": True, "description": "任务 ID"},
            {"name": "--output", "type": "string", "required": False,
             "description": "导出到指定路径（.json 默认 JSON，其余默认 Markdown）；只写该路径"},
            {"name": "--format", "type": "string", "required": False,
             "description": "导出格式：md / markdown / json（省略按 --output 后缀）"},
            *_COMMON_ARGS,
        ],
        "result_schema": CONSISTENCY_RESULT_SCHEMA,
    },
    "names": {
        "summary": "只读读取全书人名/实体检查结果、冲突与原文段落证据",
        "arguments": [
            {"name": "JOB", "type": "string", "required": True, "description": "任务 ID"},
            *_COMMON_ARGS,
        ],
        "result_schema": NAMES_RESULT_SCHEMA,
    },
    "validate": {
        "summary": "只读运行确定性检查与交付预检；返回发现项与 can_deliver（与 GUI 同一门禁），可选 --fidelity 核验产物保真度",
        "arguments": [
            {"name": "JOB", "type": "string", "required": True, "description": "任务 ID"},
            {"name": "--fidelity", "type": "boolean", "required": False,
             "description": "只读核验已导出产物的结构保真度（重新打开产物实数，不改任务状态）"},
            {"name": "--artifact", "type": "string", "required": False,
             "description": "配合 --fidelity 指定待核验的导出文件路径（省略时检查最新快照中的主产物）"},
            *_COMMON_ARGS,
        ],
        "result_schema": VALIDATE_RESULT_SCHEMA,
    },
})

COMMANDS.update({
    "propose": {
        "summary": "把变更集 JSONL 导入为候选；或用 --repair-id 预览/回修一致性建议；或用 --compress-overlong 为超长表格译文生成压缩候选（不自动改译文）",
        "arguments": [
            {"name": "JOB", "type": "string", "required": True, "description": "任务 ID"},
            {"name": "--changes", "type": "string", "required": False,
             "description": "变更集 JSONL 文件：每行一个带 segment_id/base_hash/target/rationale/author 的对象"},
            {"name": "--repair-id", "type": "string", "required": False,
             "description": "一致性回修建议 ID（先用 findings 或 consistency 查看 repair_suggestions / repair_id）"},
            {"name": "--compress-overlong", "type": "boolean", "required": False,
             "description": "为表格任务中超长译文生成压缩候选（每批 15 条，不改译文）"},
            {"name": "--segments", "type": "string", "required": False,
             "description": "只处理所选段（0 起始的逗号分隔段落下标；省略=全部符合条件段）"},
            {"name": "--dry-run", "type": "boolean", "required": False,
             "description": "只预览/报告将创建的候选，不写入任务状态"},
            *_COMMON_ARGS,
        ],
        "result_schema": PROPOSE_RESULT_SCHEMA,
    },
    "candidates": {
        "summary": "只读列出一个任务的候选译文、作者/来源/理由、状态与采用保护信息",
        "arguments": [
            {"name": "JOB", "type": "string", "required": True, "description": "任务 ID"},
            *_COMMON_ARGS,
        ],
        "result_schema": CANDIDATES_RESULT_SCHEMA,
    },
    "pause": {
        "summary": "请求暂停正在运行的任务（当前请求结束后在批次边界暂停；无效状态返回 invalid_operation）",
        "arguments": [
            {"name": "JOB", "type": "string", "required": True, "description": "任务 ID"},
            *_COMMON_ARGS,
        ],
        "result_schema": PAUSE_RESULT_SCHEMA,
    },
    "cancel": {
        "summary": "请求取消运行中或已暂停的任务，保留已完成进度（无效状态返回 invalid_operation）",
        "arguments": [
            {"name": "JOB", "type": "string", "required": True, "description": "任务 ID"},
            *_COMMON_ARGS,
        ],
        "result_schema": CANCEL_RESULT_SCHEMA,
    },
    "retry": {
        "summary": "只重试失败步骤并前台继续运行，不重复已完成段（无效状态返回 invalid_operation）",
        "arguments": [
            {"name": "JOB", "type": "string", "required": True, "description": "任务 ID"},
            {"name": "--connection", "type": "string", "required": False, "description": "已保存连接的名称或 ID"},
            *_USAGE_CAP_ARGS,
            *_COMMON_ARGS,
        ],
        "result_schema": RETRY_RESULT_SCHEMA,
    },
    "watch": {
        "summary": "观察任务的阶段、进度与终态；状态未变化不重复输出，退出观察不停止翻译",
        "arguments": [
            {"name": "JOB", "type": "string", "required": True, "description": "任务 ID"},
            {"name": "--until", "type": "string", "required": False,
             "description": "观察目标：done / human / any（默认 any）"},
            {"name": "--interval", "type": "number", "required": False,
             "description": "轮询间隔秒数（默认 0.5）"},
            {"name": "--timeout", "type": "number", "required": False,
             "description": "超时秒数（默认一直观察；超时退出码 4，不停止任务）"},
            {"name": "--jsonl", "type": "boolean", "required": False,
             "description": "每次变化输出一行 JSON（stdout）；--json 输出最终单个 JSON"},
            *_COMMON_ARGS,
        ],
        "result_schema": WATCH_RESULT_SCHEMA,
    },
    "logs": {
        "summary": "读取任务的运行技术日志尾部（与 #487 操作审计分开），默认脱敏密钥、原文与译文",
        "arguments": [
            {"name": "JOB", "type": "string", "required": True, "description": "任务 ID"},
            {"name": "--tail", "type": "integer", "required": False,
             "description": "只显示最后 N 行（非负整数，默认 50；缺失日志给出明确说明）"},
            *_COMMON_ARGS,
        ],
        "result_schema": LOGS_RESULT_SCHEMA,
    },
    "bible": {
        "summary": "只读预览全书涟漪的 applicable/protected/exception/changed/needs_review/already_ok 分类与每行原因；apply 必须显式 --confirm 才提交，模型 actor 被拒",
        "arguments": [
            {"name": "ACTION", "type": "string", "required": True,
             "enum": ["preview", "apply"],
             "description": "preview（只读预览）或 apply（需 --confirm 才写入任务）"},
            {"name": "JOB", "type": "string", "required": True,
             "description": "任务 ID"},
            {"name": "--preview", "type": "string", "required": False,
             "description": "apply：预览 JSON 文件/字面量（bible preview --json 输出或预览对象；别名 --preview-file / --from-preview；省略则按当前状态重算）"},
            {"name": "--rule-input", "type": "string", "required": False,
             "description": "预览：新规则 JSON 文件/字面量（--rules / --rules-file 为别名）"},
            {"name": "--old-rules", "type": "string", "required": False,
             "description": "预览：旧规则 JSON 文件/字面量"},
            {"name": "--new-rules", "type": "string", "required": False,
             "description": "预览：新规则 JSON 文件/字面量"},
            {"name": "--occurrences", "type": "string", "required": False,
             "description": "预览：出现记录 JSON 文件/数组"},
            {"name": "--findings", "type": "string", "required": False,
             "description": "预览：问题/发现项 JSON 文件/数组"},
            {"name": "--segments", "type": "string", "required": False,
             "description": "apply：只应用所选段落下标或 UID（逗号分隔；--select / --selected 为别名）"},
            {"name": "--actor", "type": "string", "required": False,
             "description": "执行 actor（默认 user；模型 actor 被拒绝）"},
            {"name": "--confirm", "type": "boolean", "required": False,
             "description": "apply：显式人工确认后才写入；未带只输出预览且退出码非 0"},
            *_COMMON_ARGS,
        ],
        "result_schema": BIBLE_RESULT_SCHEMA,
    },
})

ERRORS: Dict[str, Dict[str, Any]] = {
    "job_not_found": {
        "exit_code": 2,
        "meaning": "任务 ID 不存在",
        "next_command": "folith jobs --json",
    },
    "data_dir_unusable": {
        "exit_code": 2,
        "meaning": "指定的数据目录不可用（不会悄悄换目录）",
        "next_command": "folith init --json",
    },
    "command_not_available": {
        "exit_code": 2,
        "meaning": "该子命令在本版本尚未实现",
        "next_command": "folith schema --json",
    },
    "internal_error": {
        "exit_code": 1,
        "meaning": "读取失败（仅返回异常类名，不包含原始异常文本）",
        "next_command": "folith jobs --json",
    },
}


ERRORS.update({
    "config_conflict": {"exit_code": 2,
                        "meaning": "同内容任务已存在且配置冲突；需 --reuse-existing 或 --new-task 显式选择",
                        "next_command": "folith jobs --json"},
    "connection_missing": {"exit_code": 2, "meaning": "指定或已保存连接缺失/缺少密钥",
                           "next_command": "folith connections --json"},
    "privacy_blocked": {"exit_code": 3, "meaning": "隐私模式阻止非本机网络请求",
                        "next_command": "folith doctor --json"},
    "needs_human": {"exit_code": 3, "meaning": "需要人工决定或确认",
                    "next_command": ""},
    "usage_cap_reached": {
        "exit_code": 3,
        "meaning": "本任务用量已达上限并暂停；调高上限后可续译，已完成译文不重做；"
                   "调高上限会增加费用，AI Agent 应先征得用户同意",
        "next_command": "folith resume JOB --json",
    },
    "job_busy": {"exit_code": 1, "meaning": "任务正由 GUI 或另一进程运行",
                 "next_command": "folith jobs --json"},
    "lock_timeout": {"exit_code": 1, "meaning": "任务锁被占用，可重试",
                     "next_command": "folith jobs --json"},
    "export_not_ready": {"exit_code": 5, "meaning": "不满足导出条件",
                         "next_command": "folith jobs --json"},
    "batch_not_found": {"exit_code": 2, "meaning": "批次编号不存在",
                        "next_command": "folith schema batch --json"},
    "batch_corrupt": {"exit_code": 2, "meaning": "批次记录无法读取或格式损坏",
                      "next_command": "folith schema batch --json"},
    "batch_busy": {"exit_code": 1, "meaning": "批次正由另一个进程执行；本次未改动记录",
                   "next_command": "folith batch status <编号> --json"},
    "interrupted": {"exit_code": 4, "meaning": "运行被中断或等待超时，进度已保存",
                    "next_command": "folith jobs --json"},
    "invalid_source": {"exit_code": 2, "meaning": "源文件缺失、格式不支持或无法读取",
                       "next_command": "folith schema --json"},
    "invalid_arguments": {"exit_code": 2, "meaning": "命令行参数组合无效",
                          "next_command": "folith schema --json"},
    "project_not_found": {"exit_code": 2, "meaning": "项目 ID 不存在或已删除",
                          "next_command": "folith projects list --json"},
    "execution_failed": {"exit_code": 1, "meaning": "任务启动或执行失败",
                         "next_command": "folith jobs --json"},
})

ERRORS["invalid_operation"] = {
    "exit_code": 2,
    "meaning": "当前任务状态不允许该操作（错误里附带当前状态与可执行操作）",
    "next_command": "folith jobs --json",
}

ERRORS["unknown_suite"] = {
    "exit_code": 2,
    "meaning": "未知的 Bench suite（当前支持 smoke / entity_consistency）",
    "next_command": "folith bench --suite smoke --json",
}

ERRORS["confirmation_required"] = {
    "exit_code": 3,
    "meaning": "folith bible apply 需要显式 --confirm 才会写入；未带只返回只读预览",
    "next_command": "folith schema bible --json",
}
ERRORS["project_exists"] = {
    "exit_code": 2,
    "meaning": "同名项目已存在（返回现有项目 ID，不覆盖、不新建）",
    "next_command": "folith projects list --json",
}

COMMANDS.update(PROJECT_QUERY_COMMANDS)
ERRORS.update(PROJECT_QUERY_ERRORS)

COMMANDS["approval"] = {
    "summary": "提交、批准或拒绝 Book Bible 审批开工单（审批/拒绝需人工 --confirm；一次保存）",
    "arguments": [
        {"name": "action", "type": "string", "required": True,
         "description": "submit / approve / reject"},
        {"name": "JOB", "type": "string", "required": True,
         "description": "任务 ID"},
        {"name": "--proposals", "type": "string", "required": False,
         "description": "submit：JSON 数组/对象或 JSON Lines 提议文件"},
        {"name": "--strict-terms", "type": "string", "required": False,
         "description": "submit：严格术语确认 JSON 对象文件"},
        {"name": "--order-id", "type": "string", "required": False,
         "description": "指定/校验工单 ID"},
        {"name": "--version", "type": "integer", "required": False,
         "description": "submit 的目标版本；approve/reject 的 expected_version"},
        {"name": "--expected-version", "type": "integer", "required": False,
         "description": "submit 的旧工单乐观版本"},
        {"name": "--proposal-hash", "type": "string", "required": False,
         "description": "校验工单提议内容哈希"},
        {"name": "--source-signature", "type": "string", "required": False,
         "description": "校验源文/切分签名"},
        {"name": "--actor", "type": "string", "required": False,
         "description": "人工 actor（模型 actor 会被拒绝）"},
        {"name": "--note", "type": "string", "required": False,
         "description": "决定备注（不写入 human_actions）"},
        {"name": "--confirm", "type": "boolean", "required": False,
         "description": "approve/reject 必须显式确认"},
        *_COMMON_ARGS,
    ],
    "result_schema": APPROVAL_RESULT_SCHEMA,
}


def command_entries(selected: str | None = None) -> List[Dict[str, Any]]:
    names = [selected] if selected else list(COMMANDS)
    return [
        {
            "name": name,
            "summary": COMMANDS[name]["summary"],
            "arguments": COMMANDS[name]["arguments"],
            "result_schema": COMMANDS[name]["result_schema"],
        }
        for name in names
    ]
