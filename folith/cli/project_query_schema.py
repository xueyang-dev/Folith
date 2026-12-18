"""CLI contract fragments for read-only project asset queries (#1060).

Kept in its own module so adding ``glossary`` / ``tm`` / ``style`` commands does
not churn the central schema module beyond one ``update`` at the end.
"""
from __future__ import annotations

from typing import Any, Dict, List

SCHEMA_VERSION = 1

_STR = {"type": "string"}
_INT = {"type": "integer"}
_NUM = {"type": "number"}
_BOOL = {"type": "boolean"}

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
    "data_dir": _STR,
}

DIRECTION_SCHEMA = {
    "type": "object",
    "required": ["source_lang", "target_lang", "inferred"],
    "properties": {
        "source_lang": _STR,
        "target_lang": _STR,
        "inferred": _BOOL,
    },
}

_PROJECT_PROPS = {
    "project_id": _STR,
    "project_name": _STR,
    "is_system": _BOOL,
    "direction": DIRECTION_SCHEMA,
}

GLOSSARY_ROW_SCHEMA = {
    "type": "object",
    "required": [
        "id", "source", "source_aliases", "target", "preferred",
        "proposed_target", "forbidden", "behavior", "behavior_label",
        "status", "status_label", "approved", "locked", "domain", "scope",
        "note", "confidence", "occurrences", "evidence", "origin",
    ],
    "properties": {
        "id": _STR,
        "source": _STR,
        "source_aliases": {"type": "array", "items": _STR},
        "target": _STR,
        "preferred": _STR,
        "proposed_target": _STR,
        "forbidden": {"type": "array", "items": _STR},
        "behavior": _STR,
        "behavior_label": _STR,
        "status": _STR,
        "status_label": _STR,
        "approved": _BOOL,
        "locked": _BOOL,
        "domain": _STR,
        "scope": _STR,
        "note": _STR,
        "confidence": {"type": ["number", "null"]},
        "occurrences": {"type": "array", "items": _INT},
        "evidence": {"type": "array", "items": {"type": "object"}},
        "origin": {
            "type": "object",
            "required": ["how", "job_id", "job_name", "at"],
            "properties": {
                "how": _STR, "job_id": _STR, "job_name": _STR, "at": _STR,
            },
        },
    },
}

GLOSSARY_LIST_RESULT_SCHEMA = {
    "type": "object",
    "required": [
        "schema_version", "command", "data_dir", "action", "project_id",
        "project_name", "is_system", "direction", "query", "source_lang",
        "target_lang", "limit", "total", "count", "truncated", "entries",
        "terms",
    ],
    "properties": {
        **_COMMON_RESULT_PROPS,
        "command": {"type": "string", "const": "glossary"},
        "action": {"type": "string", "const": "list"},
        **_PROJECT_PROPS,
        "query": _STR,
        "source_lang": _STR,
        "target_lang": _STR,
        "limit": _INT,
        "total": _INT,
        "count": _INT,
        "truncated": _BOOL,
        "entries": {"type": "array", "items": GLOSSARY_ROW_SCHEMA},
        "terms": {"type": "array", "items": GLOSSARY_ROW_SCHEMA},
    },
}

TM_RESULT_ROW_SCHEMA = {
    "type": "object",
    "required": [
        "source", "target", "source_highlights", "target_highlights",
        "origin", "origin_type", "reviewed", "review_status", "updated_at",
        "job_id", "segment_index", "task_name", "direction", "score",
    ],
    "properties": {
        "source": _STR,
        "target": _STR,
        "source_highlights": {"type": "array", "items": {"type": "array"}},
        "target_highlights": {"type": "array", "items": {"type": "array"}},
        "origin": _STR,
        "origin_type": _STR,
        "reviewed": _BOOL,
        "review_status": _STR,
        "updated_at": _STR,
        "job_id": _STR,
        "segment_index": _INT,
        "task_name": _STR,
        "direction": _STR,
        "score": _NUM,
    },
}

TM_SEARCH_RESULT_SCHEMA = {
    "type": "object",
    "required": [
        "schema_version", "command", "data_dir", "action", "project_id",
        "project_name", "is_system", "direction", "query", "sort",
        "source_lang", "target_lang", "limit", "total", "count", "truncated",
        "results", "items", "warnings", "project_direction",
    ],
    "properties": {
        **_COMMON_RESULT_PROPS,
        "command": {"type": "string", "const": "tm"},
        "action": {"type": "string", "const": "search"},
        "project_id": _STR,
        "project_name": _STR,
        "is_system": _BOOL,
        "direction": {"type": "string", "enum": ["source", "target", "both"]},
        "query": _STR,
        "sort": {"type": "string", "enum": ["relevance", "time"]},
        "source_lang": _STR,
        "target_lang": _STR,
        "limit": _INT,
        "total": _INT,
        "count": _INT,
        "truncated": _BOOL,
        "results": {"type": "array", "items": TM_RESULT_ROW_SCHEMA},
        "items": {"type": "array", "items": TM_RESULT_ROW_SCHEMA},
        "warnings": {"type": "array", "items": _STR},
        "project_direction": DIRECTION_SCHEMA,
    },
}

STYLE_SHOW_RESULT_SCHEMA = {
    "type": "object",
    "required": [
        "schema_version", "command", "data_dir", "action", "project_id",
        "project_name", "is_system", "direction", "applicable", "query",
        "source_lang", "target_lang", "limit", "total", "count", "truncated",
        "style_guide", "guide", "style_rules", "rules",
        "style_rule_count", "effective_rules",
    ],
    "properties": {
        **_COMMON_RESULT_PROPS,
        "command": {"type": "string", "const": "style"},
        "action": {"type": "string", "const": "show"},
        **_PROJECT_PROPS,
        "applicable": _BOOL,
        "query": _STR,
        "source_lang": _STR,
        "target_lang": _STR,
        "limit": _INT,
        "total": _INT,
        "count": _INT,
        "truncated": _BOOL,
        "style_guide": {
            "type": "object",
            "required": [
                "schema_version", "register", "person", "punctuation",
                "numbers_units", "citation", "banned_words", "free_notes",
            ],
            "properties": {
                "schema_version": _STR,
                "register": _STR,
                "person": _STR,
                "punctuation": _STR,
                "numbers_units": _STR,
                "citation": _STR,
                "banned_words": {"type": "array", "items": _STR},
                "free_notes": _STR,
            },
        },
        "guide": {
            "type": "object",
            "required": [
                "schema_version", "register", "person", "punctuation",
                "numbers_units", "citation", "banned_words", "free_notes",
            ],
            "properties": {
                "schema_version": _STR,
                "register": _STR,
                "person": _STR,
                "punctuation": _STR,
                "numbers_units": _STR,
                "citation": _STR,
                "banned_words": {"type": "array", "items": _STR},
                "free_notes": _STR,
            },
        },
        "style_rules": {"type": "array", "items": {"type": "object"}},
        "rules": {"type": "array", "items": {"type": "object"}},
        "style_rule_count": _INT,
        "effective_rules": _STR,
    },
}

_PROJECT_FILTER_ARGS: List[Dict[str, Any]] = [
    {"name": "--project", "type": "string", "required": True,
     "description": "项目 ID（也接受项目名称）；缺失或不存在时返回稳定错误"},
    {"name": "--query", "type": "string", "required": False,
     "description": "关键词过滤"},
    {"name": "--source-lang", "type": "string", "required": False,
     "description": "原文语言方向过滤（如 English）"},
    {"name": "--target-lang", "type": "string", "required": False,
     "description": "目标语言方向过滤（如 简体中文）"},
    {"name": "--limit", "type": "integer", "required": False,
     "description": "最多返回条数"},
]

PROJECT_QUERY_COMMAND_NAMES = ("glossary", "tm", "style")

PROJECT_QUERY_COMMANDS: Dict[str, Dict[str, Any]] = {
    "glossary": {
        "summary": "只读列出项目的术语库（可按关键词、语言方向过滤），返回批准与锁定状态",
        "arguments": [
            {"name": "ACTION", "type": "string", "required": False,
             "description": "可选动作：list（默认）"},
            *_PROJECT_FILTER_ARGS,
            *_COMMON_ARGS,
        ],
        "result_schema": GLOSSARY_LIST_RESULT_SCHEMA,
    },
    "tm": {
        "summary": "只读检索项目翻译记忆（与桌面语料检索同一引擎），返回来源与匹配位置",
        "arguments": [
            {"name": "ACTION", "type": "string", "required": False,
             "description": "可选动作：search（默认）"},
            *_PROJECT_FILTER_ARGS,
            {"name": "--direction", "type": "string", "required": False,
             "description": "检索原文/译文/两者：source / target / both（默认 source）"},
            {"name": "--sort", "type": "string", "required": False,
             "description": "排序方式：relevance / time（默认 relevance）"},
            *_COMMON_ARGS,
        ],
        "result_schema": TM_SEARCH_RESULT_SCHEMA,
    },
    "style": {
        "summary": "只读读取项目风格指南与已确认风格规则",
        "arguments": [
            {"name": "ACTION", "type": "string", "required": False,
             "description": "可选动作：show（默认）"},
            *_PROJECT_FILTER_ARGS,
            *_COMMON_ARGS,
        ],
        "result_schema": STYLE_SHOW_RESULT_SCHEMA,
    },
}

PROJECT_QUERY_ERRORS: Dict[str, Dict[str, Any]] = {
    "project_not_found": {
        "exit_code": 2,
        "meaning": "项目 ID 不存在（与项目存在但查询结果为空不同）",
        "next_command": "folith projects list --json",
    },
}
