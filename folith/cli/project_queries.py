"""CLI glue for read-only project asset queries (#1060)."""
from __future__ import annotations

from typing import Any, Dict

from folith.cli.project_query_schema import PROJECT_QUERY_COMMAND_NAMES

_ACTIONS = {"glossary": "list", "tm": "search", "style": "show"}


def add_arguments(command: str, child: Any) -> None:
    action = _ACTIONS.get(command, "")
    child.add_argument(
        "action", metavar="ACTION", nargs="?", choices=(action, "import", "export"),
        default=action, help=f"可选动作：{action}（默认）、import 或 export")
    child.add_argument("--project", required=False,
                       help="项目 ID（也接受项目名称；glossary/style import/export 必填，"
                            "tm import/export 可省略表示全局记忆）")
    child.add_argument("--query", "--keyword", "-q", dest="query", default=None,
                       help="关键词过滤")
    child.add_argument("--source-lang", "--source", dest="source_lang",
                       default=None, help="原文语言方向过滤（如 English）")
    child.add_argument("--target-lang", "--target", dest="target_lang",
                       default=None, help="目标语言方向过滤（如 简体中文）")
    child.add_argument("--limit", type=int, default=None,
                       help="最多返回条数")
    if command == "tm":
        child.add_argument("--direction", choices=("source", "target", "both"),
                           default="source",
                           help="检索原文/译文/两者（默认 source）")
        child.add_argument("--sort", "--sort-by", dest="sort",
                           choices=("relevance", "time"), default="relevance",
                           help="排序方式：relevance / time（默认 relevance）")
    from folith.cli import asset_commands  # noqa: PLC0415
    asset_commands.add_import_arguments(command, child)


def _render_glossary(result: Dict[str, Any]) -> str:
    lines = [
        f"项目：{result.get('project_id')} · {result.get('project_name')}",
        f"术语：{result.get('count', 0)} / {result.get('total', 0)}"
        + ("（已截断）" if result.get("truncated") else ""),
    ]
    for row in result.get("entries") or []:
        locked = "已锁定" if row.get("locked") else "未批准"
        lines.append(
            f"- {row.get('source')} -> {row.get('target')} "
            f"[{row.get('status')} / {locked}]")
    return "\n".join(lines)


def _render_tm(result: Dict[str, Any]) -> str:
    lines = [
        f"项目：{result.get('project_id')} · {result.get('project_name')}",
        f"检索：{result.get('query')!r}（{result.get('direction')}）",
        f"结果：{result.get('count', 0)} / {result.get('total', 0)}"
        + ("（已截断）" if result.get("truncated") else ""),
    ]
    for row in result.get("results") or []:
        lines.append(
            f"- [{row.get('origin_type')}] {row.get('source')} -> "
            f"{row.get('target')}（{row.get('review_status')}）")
    for warning in result.get("warnings") or []:
        lines.append(f"! {warning}")
    return "\n".join(lines)


def _render_style(result: Dict[str, Any]) -> str:
    from folith import project_style  # noqa: PLC0415 - lightweight pure module

    lines = [
        f"项目：{result.get('project_id')} · {result.get('project_name')}",
        f"适用当前语言方向：{'是' if result.get('applicable') else '否'}",
        project_style.export_markdown(result.get("style_guide") or {}).rstrip(),
    ]
    rules = result.get("style_rules") or []
    if rules:
        lines.append(f"已确认风格规则：{result.get('count', 0)} / {result.get('style_rule_count', 0)}")
        for rule in rules:
            lines.append(
                f"- {rule.get('rule') or rule.get('text') or ''}")
    return "\n".join(lines)


def render(command: str, result: Dict[str, Any]) -> str:
    if command == "glossary":
        return _render_glossary(result)
    if command == "tm":
        return _render_tm(result)
    if command == "style":
        return _render_style(result)
    return str(result)


__all__ = ["PROJECT_QUERY_COMMAND_NAMES", "add_arguments", "render"]
