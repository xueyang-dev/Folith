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

_IMPORT_RESULT_PROPS = {
    "ok": _BOOL,
    "dry_run": _BOOL,
    "applied": _BOOL,
    "changed": _BOOL,
    "written": _INT,
    "kind": _STR,
    "asset": _STR,
    "format": _STR,
    "path": _STR,
    "output": _STR,
    "output_path": _STR,
    "name": _STR,
    "bytes": _INT,
    "sha256": _STR,
    "counts": {"type": "object"},
    "added": _INT,
    "conflicts": _INT,
    "skipped": _INT,
    "rejected": _INT,
    "has_issues": _BOOL,
    "added_entries": {"type": "array", "items": {"type": "object"}},
    "conflict_details": {"type": "array", "items": {"type": "object"}},
    "skipped_details": {"type": "array", "items": {"type": "object"}},
    "rejected_details": {"type": "array", "items": {"type": "object"}},
    "issues": {"type": "array", "items": {"type": "object"}},
    "warnings": {"type": "array",
                 "items": {"type": ["string", "object"]}},
    "error": _STR,
    "report_counts": {"type": "object"},
    "language_pair": {"type": "object"},
    "legacy_skipped": _INT,
    "equivalent_import": {"type": "object"},
    "backup_path": {"type": ["string", "null"]},
    "replaced": _BOOL,
    "replace_requested": _BOOL,
    "recorded_conflicts": _INT,
    "store": {"type": "object"},
    "exported": _BOOL,
    "unsupported_fields": {"type": "array", "items": _STR},
    "omitted_fields": {"type": "array", "items": _STR},
}

_IMPORT_ARGS = [
    {"name": "FILE", "type": "string", "required": False,
     "description": "import 输入文件路径（也可用 --file）或 export 输出文件路径"},
    {"name": "--file", "type": "string", "required": False,
     "description": "import：要导入的文件路径（位置参数 FILE 的别名）"},
    {"name": "--apply", "type": "boolean", "required": False,
     "description": "import：真正写入；省略时只预览，不修改任何文件"},
]

_EXPORT_ARGS = [
    {"name": "--output", "type": "string", "required": False,
     "description": "export：输出文件路径（也接受位置参数 FILE；已存在则拒绝覆盖）"},
    {"name": "--format", "type": "string", "required": False,
     "description": "export：glossary 为 xlsx / tbx，tm 为 tmx，style 为 markdown / md（省略按输出后缀）"},
]

GLOSSARY_LIST_RESULT_SCHEMA = {
    "type": "object",
    "required": [
        "schema_version", "command", "data_dir", "action", "project_id",
    ],
    "properties": {
        **_COMMON_RESULT_PROPS,
        "command": {"type": "string", "const": "glossary"},
        "action": {"type": "string"},
        **_PROJECT_PROPS,
        **_IMPORT_RESULT_PROPS,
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
    ],
    "properties": {
        **_COMMON_RESULT_PROPS,
        "command": {"type": "string", "const": "tm"},
        "action": {"type": "string"},
        "project_id": _STR,
        "project_name": _STR,
        "is_system": _BOOL,
        "direction": {"type": "string", "enum": ["source", "target", "both"]},
        **_IMPORT_RESULT_PROPS,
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
        "warnings": {"type": "array",
                     "items": {"type": ["string", "object"]}},
        "project_direction": DIRECTION_SCHEMA,
    },
}

STYLE_SHOW_RESULT_SCHEMA = {
    "type": "object",
    "required": [
        "schema_version", "command", "data_dir", "action", "project_id",
    ],
    "properties": {
        **_COMMON_RESULT_PROPS,
        "command": {"type": "string", "const": "style"},
        "action": {"type": "string"},
        **_PROJECT_PROPS,
        **_IMPORT_RESULT_PROPS,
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
    {"name": "--project", "type": "string", "required": False,
     "description": "项目 ID（也接受项目名称）；glossary/style import/export 必填，tm import/export 省略表示全局记忆"},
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
        "summary": "列出项目的术语库（可按关键词、语言方向过滤）；支持 import 预览/写入与 export 导出 XLSX/TBX",
        "arguments": [
            {"name": "ACTION", "type": "string", "required": False,
             "description": "可选动作：list（默认）、import（默认预览，--apply 写入）或 export（导出 xlsx/tbx）"},
            *_PROJECT_FILTER_ARGS,
            *_IMPORT_ARGS,
            *_EXPORT_ARGS,
            *_COMMON_ARGS,
        ],
        "result_schema": GLOSSARY_LIST_RESULT_SCHEMA,
    },
    "tm": {
        "summary": "检索项目翻译记忆（与桌面语料检索同一引擎）；支持 import 预览/写入与 export 导出 TMX",
        "arguments": [
            {"name": "ACTION", "type": "string", "required": False,
             "description": "可选动作：search（默认）、import（默认预览，--apply 写入）或 export（导出 tmx）"},
            *_PROJECT_FILTER_ARGS,
            {"name": "--direction", "type": "string", "required": False,
             "description": "检索原文/译文/两者：source / target / both（默认 source）"},
            {"name": "--sort", "type": "string", "required": False,
             "description": "排序方式：relevance / time（默认 relevance）"},
            *_IMPORT_ARGS,
            *_EXPORT_ARGS,
            *_COMMON_ARGS,
        ],
        "result_schema": TM_SEARCH_RESULT_SCHEMA,
    },
    "style": {
        "summary": "读取项目风格指南与已确认风格规则；支持 import 预览/写入与 export 导出 Markdown",
        "arguments": [
            {"name": "ACTION", "type": "string", "required": False,
             "description": "可选动作：show（默认）、import（默认预览，--apply 写入）或 export（导出 markdown）"},
            *_PROJECT_FILTER_ARGS,
            *_IMPORT_ARGS,
            *_EXPORT_ARGS,
            {"name": "--replace", "type": "boolean", "required": False,
             "description": "style import：项目已有内容时明确选择整份替换（先备份旧内容）"},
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
