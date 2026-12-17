"""Versioned CLI contract: commands, arguments and result schemas.

``schema_version`` is part of every JSON result.  Any incompatible change to a
result shape must bump :data:`SCHEMA_VERSION`; ``tests/cli_contract_test.py``
snapshots this contract per command.
"""
from __future__ import annotations

from typing import Any, Dict, List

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

USAGE_SCHEMA = {
    "type": "object",
    "required": [
        "available", "calls", "failures", "latency_seconds",
        "reported", "estimated", "roles", "models",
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

DELIVERY_SCHEMA = {
    "type": "object",
    "required": [
        "status_label", "delivery_status", "blocking_count", "can_deliver",
        "validation_status", "review_required", "review_gate_required",
        "review_gate_ready", "issues", "snapshot",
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

_COMMON_RESULT_PROPS = {
    "schema_version": {"type": "integer", "const": SCHEMA_VERSION},
    "command": _STR,
    "data_dir": _STR_NULL,
}

JOBS_RESULT_SCHEMA = {
    "type": "object",
    "required": ["schema_version", "command", "data_dir", "count", "jobs"],
    "properties": {
        **_COMMON_RESULT_PROPS,
        "command": {"type": "string", "const": "jobs"},
        "count": _INT,
        "jobs": {"type": "array", "items": JOB_SUMMARY_SCHEMA},
    },
}

CONNECTIONS_RESULT_SCHEMA = {
    "type": "object",
    "required": ["schema_version", "command", "data_dir", "count", "connections"],
    "properties": {
        **_COMMON_RESULT_PROPS,
        "command": {"type": "string", "const": "connections"},
        "count": _INT,
        "connections": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["id", "name", "model", "reasoning_effort"],
                "properties": {"id": _STR, "name": _STR, "model": _STR, "reasoning_effort": _STR},
            },
        },
    },
}

STATUS_RESULT_SCHEMA = {
    "type": "object",
    "required": [
        "schema_version", "command", "data_dir", "job_id", "status",
        "status_label", "stage", "progress", "active", "blocking_count",
        "can_deliver", "next_action", "error", "usage", "runtime", "summary",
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
        "next_action": _STR,
        "error": _STR,
        "last_model_error": _STR_NULL,
        "usage": USAGE_SCHEMA,
        "runtime": RUNTIME_SCHEMA,
        "summary": JOB_SUMMARY_SCHEMA,
    },
}

SHOW_RESULT_SCHEMA = {
    "type": "object",
    "required": [
        "schema_version", "command", "data_dir", "job_id", "status",
        "status_label", "stage", "progress", "active", "blocking_count",
        "can_deliver", "next_action", "summary", "runtime", "blockers",
        "delivery", "available_actions", "effective_settings", "usage", "error",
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
        "next_action": _STR,
        "summary": JOB_SUMMARY_SCHEMA,
        "runtime": RUNTIME_SCHEMA,
        "blockers": {"type": "array", "items": BLOCKER_SCHEMA},
        "delivery": DELIVERY_SCHEMA,
        "available_actions": {"type": "array", "items": _STR},
        "effective_settings": EFFECTIVE_SETTINGS_SCHEMA,
        "usage": USAGE_SCHEMA,
        "error": _STR,
        "last_model_error": _STR_NULL,
        "active_connection": _STR_NULL,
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
_PLAN_SCHEMA = {
    "type": ["object", "null"],
    "properties": {
        "source": _STR, "preset": _STR, "target_lang": _STR, "project_id": _STR_NULL,
        "connection": _STR, "provider": _STR, "model": _STR, "base_url": _STR,
        "online": _BOOL, "privacy_mode": _BOOL, "privacy_blocked": _BOOL,
        "segment_count": _INT_NULL, "estimated_calls": _INT_NULL,
        "estimated_tokens": _INT_NULL, "conflict_fields": {"type": "array", "items": _STR},
        "effective_config": {"type": "object"},
    },
}


def _job_run_schema(command: str) -> Dict[str, Any]:
    props = {**_COMMON_RESULT_PROPS, "command": {"type": "string", "const": command},
             **{name: STATUS_RESULT_SCHEMA["properties"][name] for name in _RUN_FIELDS},
             "last_model_error": _STR_NULL,
             "reused": _BOOL, "dry_run": _BOOL, "plan": _PLAN_SCHEMA}
    return {"type": "object",
            "required": ["schema_version", "command", "data_dir", *_RUN_FIELDS,
                         "reused", "dry_run", "plan"],
            "properties": props}


RUN_RESULT_SCHEMA = _job_run_schema("run")
RESUME_RESULT_SCHEMA = _job_run_schema("resume")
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
            "properties": {"name": _STR, "path": _STR, "size": _INT, "sha256": _STR}}},
        "conflicts": {"type": "array", "items": _STR}, "dry_run": _BOOL,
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
        "until": {"type": "string", "enum": ["done", "human", "any"]},
        "reached": {"type": "string", "enum": ["done", "human"]},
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

COMMANDS: Dict[str, Dict[str, Any]] = {
    "jobs": {
        "summary": "列出任务（可按状态、项目过滤），找回任务 ID",
        "arguments": [
            {"name": "--status", "type": "string", "required": False,
             "description": "只列出运行/任务状态等于该值的任务"},
            {"name": "--project", "type": "string", "required": False,
             "description": "只列出属于该项目 ID 的任务"},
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
            {"name": "--project", "type": "string", "required": False, "description": "项目 ID"},
            {"name": "--connection", "type": "string", "required": False, "description": "已保存连接的名称或 ID"},
            {"name": "--dry-run", "type": "boolean", "required": False, "description": "只输出计划，不调模型、不写任务"},
            *_COMMON_ARGS,
        ],
        "result_schema": RUN_RESULT_SCHEMA,
    },
    "resume": {
        "summary": "恢复未完成的翻译任务并前台等待",
        "arguments": [
            {"name": "JOB", "type": "string", "required": True, "description": "任务 ID"},
            {"name": "--connection", "type": "string", "required": False, "description": "已保存连接的名称或 ID"},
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
            {"name": "--output", "type": "string", "required": True, "description": "输出目录（绝对路径返回）"},
            {"name": "--dry-run", "type": "boolean", "required": False, "description": "只列计划文件，不写入"},
            *_COMMON_ARGS,
        ],
        "result_schema": EXPORT_RESULT_SCHEMA,
    },
})

COMMANDS.update({
    "bench": {
        "summary": "运行离线 Bench 小样套件（当前仅 smoke），使用独立隔离工作目录",
        "arguments": [
            {"name": "--suite", "type": "string", "required": False,
             "description": "套件名（默认 smoke；其他值返回 unknown_suite）"},
            {"name": "--repeat-runs", "type": "integer", "required": False,
             "description": "同一离线配置重复运行次数（>=2 时预热后测量本机耗时与 noise_range；默认 1）"},
            *_COMMON_ARGS,
        ],
        "result_schema": BENCH_RESULT_SCHEMA,
    },
    "connections": {
        "summary": "列出可供 --connection 选择的已保存连接，仅显示 ID、名称、模型和推理档位",
        "arguments": [*_COMMON_ARGS],
        "result_schema": CONNECTIONS_RESULT_SCHEMA,
    },
    "wait": {
        "summary": "只读等待 GUI 或另一进程里的任务达到完成或需人工确认状态",
        "arguments": [
            {"name": "JOB", "type": "string", "required": True, "description": "任务 ID"},
            {"name": "--until", "type": "string", "required": False,
             "description": "等待目标：done / human / any（默认 any）"},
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
        "next_command": "folith jobs --json",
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
    "config_conflict": {"exit_code": 2, "meaning": "同内容任务已存在且配置冲突",
                        "next_command": "folith show <job> --json"},
    "connection_missing": {"exit_code": 2, "meaning": "指定或已保存连接缺失/缺少密钥",
                           "next_command": "folith schema --json"},
    "privacy_blocked": {"exit_code": 3, "meaning": "隐私模式阻止非本机网络请求",
                        "next_command": "folith resume <job> --json"},
    "needs_human": {"exit_code": 3, "meaning": "需要人工决定或确认",
                    "next_command": "gui:<job>/workbench"},
    "job_busy": {"exit_code": 1, "meaning": "任务正由 GUI 或另一进程运行",
                 "next_command": "folith status <job> --json"},
    "lock_timeout": {"exit_code": 1, "meaning": "任务锁被占用，可重试",
                     "next_command": "folith status <job> --json"},
    "export_not_ready": {"exit_code": 5, "meaning": "不满足导出条件",
                         "next_command": "folith status <job> --json"},
    "interrupted": {"exit_code": 4, "meaning": "运行被中断或等待超时，进度已保存",
                    "next_command": "folith resume <job> --json"},
    "invalid_source": {"exit_code": 2, "meaning": "源文件缺失、格式不支持或无法读取",
                       "next_command": "folith schema --json"},
    "invalid_arguments": {"exit_code": 2, "meaning": "命令行参数组合无效",
                          "next_command": "folith schema --json"},
    "execution_failed": {"exit_code": 1, "meaning": "任务启动或执行失败",
                         "next_command": "folith status <job> --json"},
})

ERRORS["unknown_suite"] = {
    "exit_code": 2,
    "meaning": "未知的 Bench suite（当前只支持 smoke）",
    "next_command": "folith bench --suite smoke --json",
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
