"""CLI argument routing and output contract.

Subcommand names are matched first in argv, before the desktop entry parses
anything: a file literally named ``run`` is therefore passed as ``./run``.
This module deliberately imports only the standard library at import time and
reaches ``folith.application`` lazily inside command handlers, so the desktop
entry can import it without adding the application/core import surface to a
normal GUI launch.
"""
from __future__ import annotations

import argparse
import codecs
import contextlib
import io
import json
import os
import re
import signal
import sys
from typing import Any, Dict, Mapping, Optional, Sequence

from folith.cli.project_query_schema import PROJECT_QUERY_COMMAND_NAMES
from folith.cli import registry
from folith.cli.schema import (
    COMMANDS, ERRORS, EVENT_TYPES, SCHEMA_VERSION, command_entries,
)
from folith.command_line import (
    connections_command, doctor_command, export_command, format_cli,
    jobs_command, propose_command, resume_command, schema_command,
    shell_token, status_command,
)
from folith.job_ids import is_valid_job_id

#: Implemented in this slice.
IMPLEMENTED_COMMANDS = tuple(COMMANDS)

#: Reserved command names whose prerequisite feature is not on main yet.
RESERVED_COMMANDS: tuple[str, ...] = ()

CLI_COMMAND_NAMES = IMPLEMENTED_COMMANDS + RESERVED_COMMANDS
_ROOT_CLI_FLAGS = frozenset({"-h", "--help", "--version", "-V"})


def is_cli_invocation(argv: Optional[Sequence[str]]) -> bool:
    """True for a CLI subcommand, a root CLI flag, or a mistyped command word.

    A bare word that names no existing/plausible document is treated as a
    mistyped subcommand so it reports a usage error instead of launching the
    desktop app.  Paths and file-like names still open in the desktop app.
    """
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        return False
    first = str(args[0])
    if first in CLI_COMMAND_NAMES or first in _ROOT_CLI_FLAGS:
        return True
    if first.startswith("-"):
        return False
    return not _looks_like_document_argument(first)


def _looks_like_document_argument(value: str) -> bool:
    text = str(value or "").strip()
    if not text:
        return False
    if os.path.exists(os.path.expanduser(text)):
        return True
    if text.startswith((".", "~")) or "/" in text or "\\" in text:
        return True
    return bool(os.path.splitext(text)[1])


def _cli_version() -> str:
    try:
        from folith.desktop.paths import app_version  # noqa: PLC0415
        return str(app_version() or "").strip()
    except Exception:  # noqa: BLE001 - help must still work without package metadata
        return ""


def build_parser() -> argparse.ArgumentParser:
    version = _cli_version() or "unknown"
    parser = argparse.ArgumentParser(
        prog="folith",
        description=(f"Folith CLI 版本 {version}（命令：{' / '.join(IMPLEMENTED_COMMANDS)}）"),
        epilog=("快速上手：\n"
                "  folith schema --json                     查看命令、参数与结果 schema\n"
                "  folith connections --json                查看已保存连接\n"
                "  folith connections test --connection 名称 --json  在线测试已保存连接\n"
                "  folith doctor --json                     离线自检（不联网）\n"
                "  folith run ./book.docx --target 中文 --connection 名称 --dry-run --json\n"
                "提示：子命令名在参数解析时最先匹配；文件真叫 run、jobs 等名字时，"
                "请写成 ./run、./jobs 让桌面端打开它。"),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False,
    )
    parser.add_argument("--version", "-V", action="version",
                        version=f"folith {version}", help="显示版本并退出")
    subparsers = parser.add_subparsers(dest="command")
    for name, meta in COMMANDS.items():
        child = subparsers.add_parser(name, help=meta["summary"],
                                      allow_abbrev=False)
        child.add_argument("--json", action="store_true",
                           help="stdout 输出单个 JSON 对象；日志走 stderr")
        child.add_argument("--data-dir", default=None,
                           help="覆盖数据目录（必须可用；不会悄悄换目录）")
        child.add_argument("--events", choices=("jsonl",), default=None,
                           help="按 JSON Lines 向 stderr 写入进度事件"
                                "（固定类型：started / stage / progress / waiting_human / "
                                "usage / warning / finished）；stdout 仍只有一个最终 JSON")
        if name == "jobs":
            child.add_argument("--status", default=None, help="按任务状态过滤")
            child.add_argument("--project", default=None, help="按项目 ID 过滤")
            child.add_argument("--search", "--query", "-q", dest="search", default=None,
                               help="按文件名或任务 ID 搜索（不区分大小写）")
            child.add_argument("--sort", default="updated",
                               help="排序字段：updated（默认）/ filename / job_id / status / project")
            child.add_argument("--order", default=None, help="排序方向：asc / desc")
            child.add_argument("--limit", type=int, default=None,
                               help="最多返回的任务数（非负整数）")
        elif name in ("show", "status", "usage"):
            child.add_argument("job", metavar="JOB", help="任务 ID")
        elif name == "schema":
            child.add_argument("command_name", metavar="COMMAND", nargs="?",
                               default=None, help="只返回指定命令的 schema")
        elif name == "run":
            child.add_argument("source", metavar="SOURCE", help="源文件路径")
            child.add_argument("--target", default=None, help="目标语言")
            child.add_argument("--preset", choices=("fast", "standard", "precise"),
                               default="standard", help="翻译预设（默认 standard）")
            child.add_argument("--source", dest="source_lang", default=None,
                               help="原文语言（如 English / 简体中文；省略时自动判断）")
            child.add_argument("--style", default=None,
                               help="预设风格：academic / technical / professional / "
                                    "literary / legal / publicity / general；省略用默认风格")
            child.add_argument("--project", default=None, help="项目 ID")
            child.add_argument("--connection", default=None,
                               help="覆盖翻译角色的已保存连接（名称或 ID）；其他角色用各自的参数/桌面角色设置")
            child.add_argument("--reviewer-connection", dest="reviewer_connection", default=None,
                               help="覆盖审校角色的已保存连接（名称或 ID）")
            child.add_argument("--auxiliary-connection", dest="auxiliary_connection", default=None,
                               help="覆盖辅助角色的已保存连接（名称或 ID）")
            child.add_argument("--vision-connection", "--ocr-connection",
                               dest="vision_connection", default=None,
                               help="覆盖视觉/OCR 角色的已保存连接（名称或 ID）")
            child.add_argument("--pages", default=None,
                               help="仅 PDF：只导入指定页码范围（含首尾，例如 69-163）")
            child.add_argument("--mapping", default=None,
                               help="仅表格文件（CSV/TSV/XLSX）：指定列映射 JSON 文件路径")
            child.add_argument("--dry-run", action="store_true", help="只输出计划，不调模型、不写任务")
            child.add_argument("--reuse-existing", action="store_true",
                               help="显式复用同内容任务已有结果（配置不同也不重译、不调用模型）")
            child.add_argument("--new-task", action="store_true",
                               help="显式另建任务：保留旧任务，按当前请求配置运行")
            child.add_argument("--detach", action="store_true",
                               help="后台运行：先返回可查任务 ID，关闭终端后任务继续")
            child.add_argument("--max-calls", dest="max_calls", default=None,
                               help="本任务最多调用模型的次数（正整数；到上限暂停，退出码 3）")
            child.add_argument("--max-tokens", dest="max_tokens", default=None,
                               help="本任务最多使用的 token 数（正整数；到上限暂停，退出码 3）")
            child.add_argument("--max-usd", dest="max_usd", default=None,
                               help="暂不支持按金额设上限（传入会以退出码 2 拒绝）")
            child.add_argument("--ocr-mode", dest="ocr_mode", default=None,
                               metavar="MODE",
                               help="OCR 模式：auto 自动判断；force 强制 OCR；"
                                    "off 仅用文本层（可选 auto / force / off）")
            child.add_argument("--ocr-engine", dest="ocr_engine", default=None,
                               metavar="ENGINE",
                               help="OCR 引擎：auto 自动选择；tesseract / paddle 本机引擎；"
                                    "online 视觉模型（可选 auto / tesseract / paddle / online）")
        elif name == "connections":
            child.add_argument("action", metavar="ACTION", nargs="?",
                               choices=("add", "test"), default=None,
                               help="可选操作：add 新建连接；test 在线测试已保存连接（省略则列出连接）")
            child.add_argument("selector", metavar="CONNECTION", nargs="?", default=None,
                               help="test 时可选：已保存连接名称或 ID（省略则测试当前默认翻译连接）")
            child.add_argument("--connection", dest="connection", default=None,
                               help="test 时指定已保存连接名称或 ID")
            child.add_argument("--timeout", type=float, default=None,
                               help="test 超时秒数（默认 10；必须大于 0）")
            child.add_argument("--name", default=None, help="连接名称（add 必填；test 时可用作连接名称）")
            child.add_argument("--provider", default=None, help="提供商（add 必填）")
            child.add_argument("--model", default=None, help="默认模型（add 必填）")
            child.add_argument("--api-key-env", dest="api_key_env", default=None,
                               help="保存 API Key 的环境变量名（add 用；不传密钥值）")
            child.add_argument("--base-url", dest="base_url", default=None,
                               help="API 地址（自定义中转站 / Local Gateway 必填）")
            child.add_argument("--may-forward", dest="may_forward", action="store_true",
                               help="将本机网关连接标记为可能转发到云端（隐私模式会拦截）")
        elif name == "resume":
            child.add_argument("job", metavar="JOB", help="任务 ID")
            child.add_argument("--connection", default=None,
                               help="覆盖翻译角色的已保存连接（名称或 ID）；其他角色用各自的参数/桌面角色设置")
            child.add_argument("--reviewer-connection", dest="reviewer_connection", default=None,
                               help="覆盖审校角色的已保存连接（名称或 ID）")
            child.add_argument("--auxiliary-connection", dest="auxiliary_connection", default=None,
                               help="覆盖辅助角色的已保存连接（名称或 ID）")
            child.add_argument("--vision-connection", "--ocr-connection",
                               dest="vision_connection", default=None,
                               help="覆盖视觉/OCR 角色的已保存连接（名称或 ID）")
            child.add_argument("--max-calls", dest="max_calls", default=None,
                               help="调高或设置本任务最多调用模型的次数（正整数）")
            child.add_argument("--max-tokens", dest="max_tokens", default=None,
                               help="调高或设置本任务最多使用的 token 数（正整数）")
            child.add_argument("--max-usd", dest="max_usd", default=None,
                               help="暂不支持按金额设上限（传入会以退出码 2 拒绝）")
        elif name == "export":
            child.add_argument("job", metavar="JOB", help="任务 ID")
            source_group = child.add_mutually_exclusive_group(required=True)
            source_group.add_argument("--working", action="store_true", help="导出当前工作稿（未冻结）")
            source_group.add_argument("--snapshot", type=int, default=None, help="导出一个已冻结快照版本")
            child.add_argument("--format", action="append", default=None,
                               help="按格式导出（可重复或逗号分隔）：docx / bilingual-docx / "
                                    "pdf / original-pdf / original-docx / epub / "
                                    "bilingual-epub / markdown / original-tabular / "
                                    "terms-xlsx / evidence / tbx / tmx / "
                                    "jsonl / annotated-docx / review-report / report / "
                                    "cases / academic-workspace")
            child.add_argument("--output", required=True, help="输出目录")
            child.add_argument("--dry-run", action="store_true", help="只列计划文件，不写入")
        elif name == "snapshots":
            child.add_argument("job", metavar="JOB", help="任务 ID")
            child.add_argument("version", metavar="VERSION", nargs="?", type=int,
                               default=None, help="可选：只查看该版本的详情")
            child.add_argument("--version", dest="version_option", type=int,
                               default=None, help="只查看该版本的详情")
        elif name == "wait":
            child.add_argument("job", metavar="JOB", help="任务 ID")
            child.add_argument("--until",
                               choices=("done", "human", "any", "translated",
                                        "reviewed", "deliverable"),
                               default="any",
                               help="等待目标：done / human / any / translated / reviewed / deliverable（默认 any）")
            child.add_argument("--timeout", type=float, default=None,
                               help="超时秒数（默认一直等待；超时退出码 4）")
        elif name == "bench":
            child.add_argument("--suite", default="smoke", help="Bench 套件（smoke / entity_consistency，默认 smoke）")
            child.add_argument("--repeat-runs", type=int, default=1,
                               help="同一离线配置重复运行次数（>=2 时预热后测量本机耗时与噪声范围）")
        elif name == "segments":
            child.add_argument("job", metavar="JOB", help="任务 ID")
            child.add_argument("--range", dest="range_spec", default=None,
                               help="段落下标半开区间 A:B（0 起始，含 A 不含 B）")
            child.add_argument("--fields", default=None,
                               help="逗号分隔的输出字段（例如 segment_id,target_hash）")
            child.add_argument("--jsonl", action="store_true",
                               help="每段输出一行 JSON（stdout）")
        elif name == "findings":
            child.add_argument("job", metavar="JOB", help="任务 ID")
            child.add_argument("--severity", action="append", default=None,
                               help="只保留给定严重度（blocking / actionable / informational，可重复或逗号分隔）")
            child.add_argument("--jsonl", action="store_true",
                               help="每条发现项输出一行 JSON（stdout）")
        elif name == "consistency":
            child.add_argument("job", metavar="JOB", help="任务 ID")
            child.add_argument("--output", default=None,
                               help="导出报告到指定路径（.json 默认 JSON，其余默认 Markdown）；只写该路径")
            child.add_argument("--format", dest="output_format", default=None,
                               help="导出格式：md / markdown / json（省略按 --output 后缀）")
        elif name == "names":
            child.add_argument("job", metavar="JOB", help="任务 ID")
        elif name == "validate":
            child.add_argument("job", metavar="JOB", help="任务 ID")
            child.add_argument("--fidelity", action="store_true",
                               help="只读核验已导出产物的结构保真度（重新打开产物实数，不改任务状态）")
            child.add_argument("--artifact", default=None,
                               help="配合 --fidelity 指定待核验的导出文件路径（省略时检查最新快照中的主产物）")
        elif name == "propose":
            child.add_argument("job", metavar="JOB", help="任务 ID")
            mode = child.add_mutually_exclusive_group()
            mode.add_argument("--changes", default=None,
                              help="变更集 JSONL 文件路径（每行一个变更对象）")
            mode.add_argument("--repair-id", dest="repair_id", default=None,
                              help="一致性回修建议 ID（先用 findings 或 consistency 查看）")
            mode.add_argument("--compress-overlong", dest="compress_overlong",
                              action="store_true",
                              help="为表格任务中超长译文生成压缩候选（不自动改译文）")
            child.add_argument("--segments", default=None,
                               help="只处理所选段（0 起始的逗号分隔段落下标；省略=全部符合条件段）")
            child.add_argument("--dry-run", action="store_true",
                               help="只预览，不写入任务状态")
        elif name == "approval":
            child.add_argument("action", metavar="ACTION",
                               choices=("submit", "approve", "reject"),
                               help="submit / approve / reject")
            child.add_argument("job", metavar="JOB", help="任务 ID")
            child.add_argument("--proposals", default=None,
                               help="submit：提议 JSON/JSONL 文件")
            child.add_argument("--strict-terms", dest="strict_terms",
                               default=None,
                               help="submit：严格术语确认 JSON 文件")
            child.add_argument("--order-id", dest="order_id", default=None,
                               help="工单 ID（校验/指定）")
            child.add_argument("--version", type=int, default=None,
                               help="submit 目标版本；approve/reject 期望版本")
            child.add_argument("--expected-version", dest="expected_version",
                               type=int, default=None,
                               help="submit 旧工单乐观版本")
            child.add_argument("--proposal-hash", dest="proposal_hash",
                               default=None, help="校验提议内容哈希")
            child.add_argument("--source-signature", dest="source_signature",
                               default=None, help="校验源文/切分签名")
            child.add_argument("--actor", default="user",
                               help="人工 actor（模型 actor 会被拒绝）")
            child.add_argument("--note", default="",
                               help="决定备注（不写入 human_actions）")
            child.add_argument("--confirm", action="store_true",
                               help="approve/reject 的显式人工确认")
        elif name == "candidates":
            child.add_argument("job", metavar="JOB", help="任务 ID")
        elif name == "bible":
            child.add_argument("action", metavar="ACTION",
                               choices=("preview", "apply"),
                               help="preview 只读预览；apply 需 --confirm 才写入")
            child.add_argument("job", metavar="JOB", help="任务 ID")
            child.add_argument("--preview", "--preview-file", "--preview-json",
                               "--from-preview", dest="preview", default=None,
                               help="apply：预览 JSON 文件/字面量（bible preview --json 输出或预览对象；省略则按当前状态重算）")
            child.add_argument("--rule-input", "--rules", "--rule-file",
                               "--rules-file", dest="rule_input", default=None,
                               help="预览：新规则 JSON 文件（或 --rule-input 字面量）")
            child.add_argument("--old-rules", dest="old_rules", default=None,
                               help="预览：旧规则 JSON 文件/字面量")
            child.add_argument("--new-rules", dest="new_rules", default=None,
                               help="预览：新规则 JSON 文件/字面量")
            child.add_argument("--occurrences", default=None,
                               help="预览：出现记录 JSON 文件/数组")
            child.add_argument("--findings", default=None,
                               help="预览：问题/发现项 JSON 文件/数组")
            child.add_argument("--segments", "--select", "--selected",
                               dest="selected", default=None,
                               help="apply：只应用所选段落下标或 UID（逗号分隔）")
            child.add_argument("--actor", default="user",
                               help="执行 actor（默认 user；模型 actor 被拒绝）")
            child.add_argument("--confirm", action="store_true",
                               help="apply：显式人工确认后才写入任务；未带只输出预览并返回非 0")
        elif name in PROJECT_QUERY_COMMAND_NAMES:
            from folith.cli import project_queries  # noqa: PLC0415
            project_queries.add_arguments(name, child)
        elif name in ("pause", "cancel"):
            child.add_argument("job", metavar="JOB", help="任务 ID")
        elif name == "retry":
            child.add_argument("job", metavar="JOB", help="任务 ID")
            child.add_argument("--connection", default=None, help="已保存连接的名称或 ID")
            child.add_argument("--max-calls", dest="max_calls", default=None,
                               help="调高或设置本任务最多调用模型的次数（正整数）")
            child.add_argument("--max-tokens", dest="max_tokens", default=None,
                               help="调高或设置本任务最多使用的 token 数（正整数）")
            child.add_argument("--max-usd", dest="max_usd", default=None,
                               help="暂不支持按金额设上限（传入会以退出码 2 拒绝）")
        elif name == "watch":
            child.add_argument("job", metavar="JOB", help="任务 ID")
            child.add_argument("--until", choices=("done", "human", "any"), default="any",
                               help="观察目标：done / human / any（默认 any）")
            child.add_argument("--interval", type=float, default=0.5,
                               help="轮询间隔秒数（默认 0.5）")
            child.add_argument("--timeout", type=float, default=None,
                               help="超时秒数（默认一直观察；超时退出码 4，不停止任务）")
            child.add_argument("--jsonl", action="store_true",
                               help="每次状态变化输出一行 JSON（stdout）")
        elif name == "logs":
            child.add_argument("job", metavar="JOB", help="任务 ID")
            child.add_argument("--tail", type=int, default=50,
                               help="只显示最后 N 行（默认 50）")
        registry.add_arguments(name, child)
    return parser


def _is_windows() -> bool:
    return os.name == "nt"


def _console_output_codepage() -> int:
    """Windows console output code page, or 0 when unavailable/not Windows."""
    if not _is_windows():
        return 0
    try:
        import ctypes  # noqa: PLC0415

        windll = getattr(ctypes, "windll", None)
        if windll is None:
            return 0
        return int(windll.kernel32.GetConsoleOutputCP())
    except Exception:  # noqa: BLE001 - missing API/no console falls back to UTF-8
        return 0


def _encoding_for_codepage(codepage: int) -> str:
    """Map a Windows console output code page to a Python codec name."""
    try:
        cp = int(codepage)
    except (TypeError, ValueError):
        cp = 0
    if cp <= 0 or cp == 65001:
        return "utf-8"
    name = f"cp{cp}"
    try:
        codecs.lookup(name)
    except LookupError:
        return "utf-8"
    return name


def _user_set_stream_encoding() -> bool:
    return "PYTHONIOENCODING" in os.environ or "PYTHONUTF8" in os.environ


def _cli_stream_encoding(stream: Any) -> Optional[str]:
    """Encoding to apply to a Windows redirected CLI stream, else None."""
    if _user_set_stream_encoding() or not _is_windows():
        return None
    try:
        if bool(stream.isatty()):
            return None
    except Exception:  # noqa: BLE001 - treat an unknown redirect state as redirected
        pass
    try:
        codepage = _console_output_codepage()
    except Exception:  # noqa: BLE001
        codepage = 0
    return _encoding_for_codepage(codepage)


class _NullStream:
    """Sink for windowed frozen CLI invocations with no stdout/stderr (#898)."""

    encoding = "utf-8"
    errors = "backslashreplace"

    def write(self, text: str) -> int:
        return len(text)

    def flush(self) -> None:
        pass

    def isatty(self) -> bool:
        return False

    def writable(self) -> bool:
        return True

    def readable(self) -> bool:
        return False


def _configure_cli_streams() -> None:
    """Configure stdout/stderr for this CLI invocation only (entry-level)."""
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name, None)
        if stream is None:
            setattr(sys, name, _NullStream())
            continue
        if _stream_is_utf8(stream):
            # Already Unicode-safe (including pytest's UTF-8 capture streams):
            # leave the caller's stream object/policy untouched.
            continue
        kwargs: Dict[str, Any] = {"errors": "backslashreplace"}
        encoding = _cli_stream_encoding(stream)
        if encoding is not None:
            kwargs["encoding"] = encoding
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(**kwargs)
        except (AttributeError, ValueError, OSError):
            try:
                reconfigure(errors="backslashreplace")
            except (AttributeError, ValueError, OSError):
                pass


def _install_break_handler() -> None:
    """Treat Windows Ctrl-Break like Ctrl-C so foreground runs save progress."""
    sigbreak = getattr(signal, "SIGBREAK", None)
    if sigbreak is None:
        return
    try:
        if signal.getsignal(sigbreak) in (signal.SIG_DFL, None):
            signal.signal(sigbreak, signal.default_int_handler)
    except (ValueError, OSError, RuntimeError):
        pass


def _stream_is_utf8(stream: Any) -> bool:
    encoding = getattr(stream, "encoding", None)
    if not encoding:
        return False
    try:
        return codecs.lookup(str(encoding)).name == "utf-8"
    except (LookupError, TypeError):
        return False


def _json_text(payload: Any, *, stream: Any, **kwargs: Any) -> str:
    """Serialize JSON for ``stream``: ASCII escapes unless the stream is UTF-8."""
    return json.dumps(payload, ensure_ascii=not _stream_is_utf8(stream), **kwargs)


def _write_json(payload: Dict[str, Any]) -> None:
    text = _json_text(payload, stream=sys.stdout, sort_keys=True,
                      separators=(",", ":"))
    sys.stdout.write(text + "\n")
    sys.stdout.flush()


def _write_text(text: str) -> None:
    sys.stdout.write(text)
    if not text.endswith("\n"):
        sys.stdout.write("\n")
    sys.stdout.flush()


def _emit_error(
    code: str,
    message: str,
    *,
    json_mode: bool,
    command: Optional[str] = None,
    exit_code: Optional[int] = None,
    hint: Optional[str] = None,
    next_command: Optional[str] = None,
    details: Optional[Dict[str, Any]] = None,
    extra: Optional[Dict[str, Any]] = None,
) -> int:
    meta = ERRORS.get(code, {})
    code_exit = meta.get("exit_code", 2) if exit_code is None else exit_code
    error_obj: Dict[str, Any] = {
        "code": code,
        "message": message,
        "hint": hint or "",
        "next_command": next_command or meta.get("next_command") or "",
    }
    if extra:
        error_obj.update(extra)
    payload: Dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "error": error_obj,
    }
    if command:
        payload["command"] = command
    if details:
        payload["error"]["details"] = dict(details)
        for key, value in dict(details).items():
            if key != "error" and key not in payload:
                payload[key] = value
    if json_mode:
        _write_json(payload)
    else:
        sys.stderr.write(
            f"error[{code}]: {message}\n"
            f"hint: {payload['error']['hint']}\n"
            f"next: {payload['error']['next_command']}\n")
        if isinstance(details, Mapping) and details.get("suggested_mapping") is not None:
            sys.stderr.write(
                "suggested_mapping: "
                + json.dumps(details["suggested_mapping"], ensure_ascii=False)
                + "\n"
            )
        sys.stderr.flush()
    return int(code_exit)


_HINTS = {
    "job_not_found": "用 folith jobs --json 找回任务 ID；任务目录不存在或 ID 写错。",
    "project_not_found": "用 folith projects list --json 查看真实项目 ID；项目可能已在另一会话删除。",
    "data_dir_unusable": (
        "可运行 folith init 创建默认数据目录（或 folith init --data-dir <目录> 创建指定目录）；"
        "若路径被同名文件占用或不可写，请手动修复，或用 --data-dir 指定已有且可读写的目录；"
        "CLI 不会悄悄改用其他目录，也不会自动新建任务目录。"),
    "command_not_available": (
        f"本版本只提供 {' / '.join(IMPLEMENTED_COMMANDS)}；请用 folith schema --json 查看命令。"),
    "confirmation_required": (
        "folith bible apply 需要显式 --confirm 才会写入任务；未带 --confirm 只输出只读预览。"),
    "connection_missing": (
        "先用 folith connections --json 查看已保存连接，或按帮助保存连接后重试。"),
    "usage_cap_reached": (
        "用 folith resume <任务ID> --max-calls N 或 --max-tokens N 调高上限后继续；"
        "已有译文不会重做。调高上限会增加费用，AI Agent 应先征得用户同意。"),
}


def _argv_data_dir(args: Sequence[str]) -> Optional[str]:
    for index, arg in enumerate(args):
        if arg == "--data-dir" and index + 1 < len(args):
            return str(args[index + 1])
        if str(arg).startswith("--data-dir="):
            return str(arg).split("=", 1)[1]
    return None


def _default_next_command(code: str, command: str, ns: argparse.Namespace,
                          data_dir: Any) -> str:
    job_id = str(getattr(ns, "job", "") or "").strip()
    if code == "needs_human" and job_id:
        return f"gui:{job_id}/workbench"
    if code == "privacy_blocked":
        return (doctor_command(data_dir) if data_dir
                else format_cli("doctor", "--json"))
    if job_id:
        if code == "usage_cap_reached":
            return resume_command(job_id, data_dir,
                                  connection=getattr(ns, "connection", None))
        if code == "job_not_found":
            return jobs_command(data_dir)
        if code == "lock_timeout" and command == "export":
            return export_command(
                job_id, data_dir, working=bool(getattr(ns, "working", False)),
                snapshot=getattr(ns, "snapshot", None),
                output_dir=getattr(ns, "output", ""),
                dry_run=bool(getattr(ns, "dry_run", False)))
        if code == "lock_timeout" and command == "propose":
            return propose_command(job_id, data_dir,
                                   getattr(ns, "changes", ""),
                                   dry_run=bool(getattr(ns, "dry_run", False)))
        if code == "interrupted" and command in ("run", "resume", "retry"):
            return resume_command(job_id, data_dir,
                                  connection=getattr(ns, "connection", None))
        if code == "connection_missing":
            return (connections_command(data_dir) if data_dir
                    else format_cli("connections", "--json"))
        return status_command(job_id, data_dir)
    if code == "data_dir_unusable":
        return schema_command(command if command in COMMANDS else None)
    if code == "connection_missing":
        return (connections_command(data_dir) if data_dir
                else format_cli("connections", "--json"))
    if code == "invalid_source":
        return schema_command("run", data_dir if data_dir else None)
    if code == "invalid_arguments":
        return schema_command(command if command in COMMANDS else None,
                              data_dir if data_dir else None)
    if command in COMMANDS:
        return schema_command(command, data_dir if data_dir else None)
    return schema_command(None, data_dir if data_dir else None)

_EVENT_JOB_COMMANDS = frozenset({"run", "resume", "retry", "status", "show", "usage", "wait", "watch", "export", "pause", "cancel"})
_EVENT_HUMAN_STATUSES = frozenset({"paused", "waiting_manual", "idle_incomplete"})
_EVENT_PATH_RE = re.compile(
    r"(?<![\w.@/\\-])(?:"
    r"/(?=[^\s/])"
    r"|[A-Za-z]:[\\/]"
    r"|\\\\"
    r"|~/"
    r")"
)
_EVENT_SECRET_RE = re.compile(r"(?i)(sk-[A-Za-z0-9_\-]{8,}|bearer\s+[A-Za-z0-9._\-]+)")


def _event_text(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    path_match = _EVENT_PATH_RE.search(text)
    if path_match is not None:
        # Event fields are short controlled values (job ids/statuses/stages).
        # Any absolute root is accepted; once one begins, redact through the
        # end so spaces, Chinese text, quotes and Windows separators cannot
        # leak a suffix.
        text = text[:path_match.start()] + "<path>"
    text = _EVENT_SECRET_RE.sub("<redacted>", text)
    return text[:240]


def _event_clean(value: Any) -> Any:
    if isinstance(value, str):
        return _event_text(value)
    if isinstance(value, dict):
        return {str(key): _event_clean(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_event_clean(item) for item in value]
    return value


def _event_progress(progress: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(progress, dict):
        return None
    def number(value: Any) -> Any:
        return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None
    return {"done": number(progress.get("done")), "total": number(progress.get("total")),
            "percent": number(progress.get("percent"))}


def _event_usage(usage: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(usage, dict):
        return None
    cleaned: Dict[str, Any] = {}
    for key in ("available", "calls", "failures", "latency_seconds"):
        if key in usage and (isinstance(usage[key], (int, float)) or usage[key] is None):
            cleaned[key] = usage[key]
    for key in ("reported", "estimated"):
        block = usage.get(key)
        if isinstance(block, dict):
            cleaned[key] = {
                str(name): item for name, item in block.items()
                if isinstance(item, (int, float)) or item is None
            }
    caps = usage.get("caps")
    if isinstance(caps, dict):
        cleaned["caps"] = _event_clean(caps)
    return cleaned


class _JsonlEvents:
    """Write the fixed-type CLI event stream to stderr, one JSON object per line."""

    def __init__(self, command: str, *, job_id: str = "") -> None:
        self.command = command
        self.job_id = str(job_id or "")
        self.started = False
        self.result_status = ""
        self.error_code = ""
        self._stage: Optional[tuple[str, str]] = None
        self._progress: Optional[str] = None
        self._usage: Optional[str] = None
        self._waiting: Optional[tuple[str, str]] = None
        self._warning = False
        self._cap_warning: Optional[tuple[bool, bool]] = None
        self._model_error = ""

    def _write(self, payload: Dict[str, Any]) -> None:
        event = _event_clean(payload)
        if event.get("type") not in EVENT_TYPES:
            return
        sys.stderr.write(_json_text(event, stream=sys.stderr, sort_keys=True,
                                    separators=(",", ":")) + "\n")
        sys.stderr.flush()

    def emit_event(self, payload: Dict[str, Any]) -> None:
        self._write(dict(payload))

    def emit_started(self, *, job_id: str = "", reused: bool = False) -> None:
        if self.started:
            return
        if job_id:
            self.job_id = str(job_id)
        self.started = True
        self._write({"type": "started", "job_id": self.job_id,
                     "reused": bool(reused)})

    def emit_result_snapshot(self, payload: Any, *, command: str = "",
                             final: bool = False, exit_code: int = 0) -> None:
        if not isinstance(payload, dict):
            return
        command = command or self.command
        if command not in _EVENT_JOB_COMMANDS:
            return
        if payload.get("job_id"):
            self.job_id = str(payload["job_id"])
        if command in ("run", "resume") and not self.started:
            self.emit_started(job_id=self.job_id, reused=bool(payload.get("reused")))
        status = _event_text(payload.get("status"))
        if final and status:
            self.result_status = status
        stage = _event_text(payload.get("stage"))
        if stage:
            marker = (stage, status)
            if marker != self._stage:
                self._stage = marker
                self._write({"type": "stage", "job_id": self.job_id,
                             "stage": stage, "status": status})
        progress = _event_progress(payload.get("progress"))
        if progress is not None:
            marker = repr(progress)
            if marker != self._progress:
                self._progress = marker
                self._write({"type": "progress", "job_id": self.job_id,
                             "progress": progress, **progress})
        waiting = self._waiting_human(status, payload, exit_code=exit_code if final else 0)
        if waiting is not None:
            marker = (waiting["status"], waiting["next_action"])
            if marker != self._waiting:
                self._waiting = marker
                self._write({"type": "waiting_human", "job_id": self.job_id, **waiting})
        usage_source = payload.get("usage") if isinstance(payload.get("usage"), dict) else (
            payload if command == "usage" else None)
        usage = _event_usage(usage_source)
        if usage is not None:
            marker = repr(sorted(usage.items()))
            if marker != self._usage:
                self._usage = marker
                flat = {key: usage[key] for key in
                        ("available", "calls", "failures", "latency_seconds")
                        if key in usage}
                if isinstance(usage.get("caps"), dict):
                    flat["caps"] = usage["caps"]
                self._write({"type": "usage", "job_id": self.job_id,
                             "usage": usage, **flat})
        caps = usage.get("caps") if isinstance(usage, dict) else None
        if isinstance(caps, dict) and (caps.get("warning") or caps.get("exceeded")):
            cap_marker = (bool(caps.get("warning")), bool(caps.get("exceeded")))
            if cap_marker != self._cap_warning:
                self._cap_warning = cap_marker
                exceeded = bool(caps.get("exceeded"))
                self._write({
                    "type": "warning", "job_id": self.job_id,
                    "code": "usage_cap_reached" if exceeded else "usage_cap_warning",
                    "message": ("本任务用量已到上限" if exceeded
                                else "本任务用量已达上限的 80%"),
                })
        model_error = _event_text(payload.get("last_model_error"))
        if model_error and model_error != self._model_error:
            self._write({"type": "warning", "job_id": self.job_id,
                         "code": "model_request_failed", "message": model_error})
        self._model_error = model_error
        warnings = payload.get("warnings")
        if isinstance(warnings, list) and warnings and not self._warning:
            self._warning = True
            self._write({"type": "warning", "job_id": self.job_id,
                         "code": "operation_warning", "message": "operation_warning"})

    @staticmethod
    def _waiting_human(status: str, payload: Dict[str, Any], *,
                       exit_code: int) -> Optional[Dict[str, str]]:
        reached = _event_text(payload.get("reached"))
        blocked = (status == "completed"
                   and int(payload.get("blocking_count") or 0) > 0)
        if status in _EVENT_HUMAN_STATUSES or reached == "human" or blocked or exit_code == 3:
            return {"status": status, "next_action": _event_text(payload.get("next_action"))}
        return None

    def emit_finished(self, *, status: str, exit_code: int) -> None:
        if not self.started:
            self.emit_started(job_id=self.job_id)
        payload = {"type": "finished", "job_id": self.job_id,
                   "status": _event_text(status), "exit_code": int(exit_code)}
        if self.error_code:
            payload["error_code"] = _event_text(self.error_code)
        self._write(payload)


def _events_requested(args: Sequence[str]) -> bool:
    for arg in args:
        if arg == "--":
            break
        if arg == "--events" or arg.startswith("--events="):
            return True
    return False


def _emit_argparse_error(args: Sequence[str]) -> int:
    command = args[0] if args and args[0] in COMMANDS else ""
    emitter = _JsonlEvents(command, job_id="")
    emitter.emit_started()
    emitter.error_code = "invalid_arguments"
    emitter.emit_finished(status="error", exit_code=2)
    return _emit_error(
        "invalid_arguments",
        "命令行参数无效或缺失；请检查子命令、必填参数和选项值。",
        json_mode=True,
        command=command or None,
        exit_code=2,
        hint="可用 folith schema --json 查看命令和参数说明。",
        next_command=schema_command(command or None, _argv_data_dir(args)),
    )


def _emit_unknown_command(args: Sequence[str]) -> int:
    command = str(args[0])
    message = f"未知子命令：{command}"
    hint = _HINTS["command_not_available"]
    json_mode = "--json" in args or "--jsonl" in args
    if not json_mode:
        build_parser().print_usage(sys.stderr)
    return _emit_error(
        "invalid_arguments", message, json_mode=json_mode,
        command=command, exit_code=2, hint=hint,
        next_command=schema_command(None, _argv_data_dir(args)),
    )


def _render_jobs(result: Dict[str, Any]) -> str:
    lines = [f"数据目录：{result['data_dir']}",
             f"任务数：{result['count']}"]
    for row in result.get("jobs") or []:
        lines.append(
            f"{row.get('job_id')}  {row.get('status')}  {row.get('status_label')}  "
            f"{row.get('filename')}  更新于 {row.get('updated_at') or '-'}")
    return "\n".join(lines)


def _render_control(result: Dict[str, Any]) -> str:
    progress = result.get("progress") or {}
    percent = progress.get("percent")
    pct = f"{percent}%" if percent is not None else "未知"
    lines = [
        f"任务：{result.get('job_id')}",
        f"状态：{result.get('status')}（{result.get('status_label')}）",
        f"阶段：{result.get('stage') or '-'}",
        (f"进度：{progress.get('done')}/{progress.get('total')}（{pct}）"
         if progress.get("total") is not None else "进度：未知"),
        f"工作进程：{'存活' if result.get('worker_alive') else '已退出'}",
        f"下一步：{result.get('next_action')}",
    ]
    actions = result.get("available_actions") or []
    lines.append(f"可执行操作：{', '.join(actions) or '-'}")
    if result.get("message"):
        lines.append(str(result["message"]))
    if result.get("error"):
        lines.append(f"错误：{result['error']}")
    return "\n".join(lines)


def _render_watch_line(row: Dict[str, Any]) -> str:
    progress = row.get("progress") or {}
    percent = progress.get("percent")
    pct = f"{percent}%" if percent is not None else "未知"
    line = (f"状态：{row.get('status')}（{row.get('status_label')}）"
            f" 阶段：{row.get('stage') or '-'}"
            f" 进度：{progress.get('done')}/{progress.get('total')}（{pct}）")
    if row.get("error"):
        line += f" 错误：{row.get('error')}"
    return line


def _render_logs(result: Dict[str, Any]) -> str:
    lines = [f"任务：{result.get('job_id')}"]
    if not result.get("available"):
        lines.append(str(result.get("message") or "没有运行日志。"))
        return "\n".join(lines)
    lines.append(
        f"运行日志：显示 {result.get('count', 0)} / {result.get('total', 0)} 行"
        f"（--tail {result.get('tail', 0)}）")
    for entry in result.get("entries") or []:
        lines.append(f"{entry.get('line')}: {entry.get('text')}")
    return "\n".join(lines)


def _render_scope_line(result: Dict[str, Any]) -> str:
    scope = result.get("page_scope") or {}
    page_range = str(scope.get("page_range") or result.get("page_range") or "")
    if not page_range:
        return ""
    note = str(scope.get("note") or "")
    partial = bool(scope.get("partial") or result.get("partial_page_range"))
    if partial:
        note = note or "仅导入所选页面，其余源页面未进入任务和交付。"
        return f"页码范围：{page_range}（部分范围：{note}）"
    return f"页码范围：{page_range}" + (f"（{note}）" if note else "")


def _delivery_block_reason(result: Dict[str, Any]) -> str:
    delivery = result.get("delivery") or {}
    issues = [str(item).strip() for item in delivery.get("issues") or [] if str(item).strip()]
    codes = [str(code) for code in (
        result.get("reason_codes") or delivery.get("reason_codes") or [])]
    review_needed = any(
        code in {"translation_target_validation", "entity_conflicts", "review_required"}
        or code.startswith("review_gate_") for code in codes)
    if issues:
        parts = issues[:3]
        if review_needed and not any("需要先审校" in part for part in parts):
            parts.append("需要先审校")
        return "；".join(parts)
    if review_needed:
        return "需要先审校"
    if "translation_incomplete" in codes:
        return "翻译尚未完成"
    if "snapshot_current" in codes:
        return "已有当前冻结版本"
    if "state_unavailable" in codes:
        return "任务状态不可读，无法判断交付条件"
    if any(code in {"validation_blocked", "validation_review_required",
                    "unresolved_blocking_findings"} for code in codes):
        return "需要先处理阻塞项"
    return "暂不满足交付条件"


def _render_resolution_value(field: str, value: Any) -> str:
    from folith.application import cli_reuse  # noqa: PLC0415
    return cli_reuse.format_value(field, value)


def _render_resolution_lines(resolution: Any, *, planned: bool) -> list[str]:
    if not isinstance(resolution, Mapping):
        return []
    action = str(resolution.get("action") or "")
    label = str(resolution.get("action_label") or action)
    target = str(resolution.get("target_job_id") or "")
    source = str(resolution.get("source_job_id") or "")
    existing_id = str(resolution.get("existing_job_id") or "")
    preserved = str(resolution.get("preserved_job_id") or "")
    prefix = "计划" if planned else "本次运行"
    lines: list[str] = []
    if action == "conflict":
        lines.append(f"{prefix}：{label}；正式运行会以退出码 2 停止，不调用模型、不改写任务。")
    elif action == "reuse":
        lines.append(
            f"{prefix}：{label}（来源任务 {source or existing_id or target}）；"
            "本次不调用模型，请求的配置不会执行，已有结果不会被重译或替换。")
    elif action == "continue":
        lines.append(
            f"{prefix}：{label}（任务 {source or target}）；本次会调用模型继续未完成部分。")
    elif action == "new":
        if preserved:
            lines.append(
                f"{prefix}：{label}（新任务 {target}）；本次会调用模型；"
                f"旧任务 {preserved} 保持不变。")
        else:
            lines.append(f"{prefix}：{label}（任务 {target}）；本次会调用模型。")
    else:
        lines.append(f"{prefix}：{label}（任务 {target}）。")
    lines.append(f"本次调用模型：{'是' if resolution.get('will_call_model') else '否'}")

    existing = resolution.get("existing_task")
    if isinstance(existing, Mapping):
        def known(field: str) -> str:
            if field not in existing:
                return "（未记录）"
            return _render_resolution_value(field, existing.get(field))
        model = str(existing.get("model") or "（未记录）")
        provider = str(existing.get("provider") or "（未记录）")
        status = str(existing.get("status") or "unknown")
        status_label = str(existing.get("status_label") or status)
        lines.append(
            f"历史任务：{existing.get('job_id') or existing_id}（{status} · {status_label}）；"
            f"历史模型：{provider} · {model}；历史预设：{known('preset')}；"
            f"历史风格：{known('style')}")
        requested = resolution.get("requested")
        if action == "reuse" and isinstance(requested, Mapping):
            requested_model = str(requested.get("model") or "（未记录）")
            if requested_model != model:
                lines.append(
                    f"结果来源：历史模型 {model} 的已有成果；"
                    f"请求模型 {requested_model} 未执行重译（0 次模型调用）。")
    diffs = resolution.get("differences") or []
    if isinstance(diffs, list) and diffs:
        lines.append("历史与请求的有效差异：")
        for item in diffs:
            if not isinstance(item, Mapping):
                continue
            field = str(item.get("field") or "")
            name = str(item.get("label") or field)
            old = _render_resolution_value(field, item.get("history"))
            new = _render_resolution_value(field, item.get("requested"))
            lines.append(f"  - {name}：历史 {old} → 请求 {new}")
    if resolution.get("requires_choice"):
        lines.append(
            "可选操作：--reuse-existing（显式复用旧结果，不调用模型）或 "
            "--new-task（保留旧任务，按请求另建任务）；未选择时正式运行返回 "
            "config_conflict（退出码 2）。")
    return lines


def _render_status(result: Dict[str, Any]) -> str:
    progress = result.get("progress") or {}
    percent = progress.get("percent")
    pct = f"{percent}%" if percent is not None else "未知"
    lines = [
        f"任务：{result['job_id']}",
        f"状态：{result.get('status')}（{result.get('status_label')}）",
        f"阶段：{result.get('stage') or '-'}",
        (f"进度：{progress.get('done')}/{progress.get('total')}（{pct}）"
         if progress.get("total") is not None else "进度：未知"),
        f"阻塞项：{result.get('blocking_count')}",
        f"可交付：{'是' if result.get('can_deliver') else '否'}",
        f"下一步：{result.get('next_action')}",
    ]
    if "translated" in result:
        working = result.get("working_export") or {}
        deliverable = result.get("deliverable_status") or {}
        lines.extend([
            f"翻译完成：{'是' if result.get('translated') else '否'}；"
            f"审校完成：{'是' if result.get('reviewed') else '否'}"
            f"（{result.get('review_status') or '-'}）",
            f"工作稿可导出：{'是' if result.get('working_exportable') else '否'}"
            + (f"（{'、'.join(working.get('reason_codes') or [])}）"
               if not result.get('working_exportable') and working.get('reason_codes') else ""),
            f"可冻结：{'是' if result.get('can_freeze') else '否'}；"
            f"可交付状态：{'是' if result.get('deliverable') else '否'}"
            f"（快照当前：{'是' if result.get('snapshot_current') else '否'}，"
            f"已分叉：{'是' if result.get('snapshot_diverged') else '否'}）",
        ])
        codes = deliverable.get("reason_codes") or []
        if not result.get("deliverable") and codes:
            lines.append("不可交付原因码：" + "、".join(str(code) for code in codes))
    if not result.get("can_deliver"):
        lines.append(f"不可交付原因：{_delivery_block_reason(result)}")
    if result.get("error"):
        lines.append(f"错误：{result['error']}")
    if result.get("resolution") is not None:
        lines.extend(_render_resolution_lines(result.get("resolution"), planned=False))
    scope_line = _render_scope_line(result)
    if scope_line:
        lines.append(scope_line)
    if result.get("last_model_error"):
        lines.append(f"最近一次模型请求失败：{result['last_model_error']}")
    if result.get("review_hint"):
        lines.append(result["review_hint"])
    return "\n".join(lines)


def _render_usage_payload(payload: Dict[str, Any]) -> str:
    reported = payload.get("reported") or {}
    estimated = payload.get("estimated") or {}

    def value_or_unknown(value: Any) -> str:
        return "未上报" if value is None else str(value)

    lines = [
        "供应商上报：",
        f"  调用 {reported.get('calls', 0)} 次；"
        f"输入 {value_or_unknown(reported.get('prompt_tokens'))}；"
        f"输出 {value_or_unknown(reported.get('completion_tokens'))}；"
        f"合计 {value_or_unknown(reported.get('total_tokens'))}；"
        f"缓存 {value_or_unknown(reported.get('cached_tokens'))}；"
        f"推理 {value_or_unknown(reported.get('reasoning_tokens'))}",
        "字符估算：",
        f"  调用 {estimated.get('calls', 0)} 次；"
        f"输入 {value_or_unknown(estimated.get('prompt_tokens'))}；"
        f"输出 {value_or_unknown(estimated.get('completion_tokens'))}；"
        f"合计 {value_or_unknown(estimated.get('total_tokens'))}",
    ]
    caps = payload.get("caps") or {}
    if isinstance(caps, dict) and caps.get("configured"):
        used = caps.get("used") or {}
        max_calls = caps.get("max_calls")
        max_tokens = caps.get("max_tokens")
        reported_used = used.get("reported") or {}
        estimated_used = used.get("estimated") or {}
        lines.extend([
            "用量上限：",
            f"  调用：已用 {used.get('calls', 0)} / "
            f"上限 {max_calls if max_calls is not None else '不限'}；"
            f"token：已用 {used.get('tokens', 0)} / "
            f"上限 {max_tokens if max_tokens is not None else '不限'}",
            f"  已用拆分：上报 调用 {reported_used.get('calls', 0)} / "
            f"token {value_or_unknown(reported_used.get('tokens'))}；"
            f"估算 调用 {estimated_used.get('calls', 0)} / "
            f"token {value_or_unknown(estimated_used.get('tokens'))}",
            f"  提醒（80%）：{'是' if caps.get('warning') else '否'}；"
            f"已提醒：{'是' if caps.get('warned') else '否'}；"
            f"超出：{'是' if caps.get('exceeded') else '否'}",
        ])
    return "\n".join(lines)


def _render_show(result: Dict[str, Any]) -> str:
    lines = [
        f"任务：{result['job_id']}（{result['summary'].get('filename')}）",
        f"状态：{result.get('status')}（{result.get('status_label')}）",
    ]
    scope_line = _render_scope_line(result)
    if scope_line:
        lines.append(scope_line)
    lines += [
        f"阶段：{result.get('stage') or '-'}",
        f"运行连接：{result.get('active_connection') or '未记录'}",
        f"阻塞项：{result.get('blocking_count')}，可交付："
        f"{'是' if result.get('can_deliver') else '否'}",
        f"可执行操作：{', '.join(result.get('available_actions') or []) or '-'}",
        f"下一步：{result.get('next_action')}",
    ]
    if not result.get("can_deliver"):
        lines.append(f"不可交付原因：{_delivery_block_reason(result)}")
    blockers = result.get("blockers") or []
    if blockers:
        lines.append("阻塞项：")
        for item in blockers:
            lines.append(f"  - [{item.get('severity')}] {item.get('message')}")
    if result.get("last_model_error"):
        lines.append(f"最近一次模型请求失败：{result['last_model_error']}")
    settings = result.get("effective_settings") or {}
    if settings:
        lines.append("有效配置（值 · 来源；连接类字段是桌面端当前默认，下次运行未指定 --connection 时才会用到）：")
        for name in sorted(settings):
            entry = settings[name] or {}
            lines.append(f"  {name} = {entry.get('value')!r} · {entry.get('source')}")
    lines.append(_render_usage_payload(result.get("usage") or {}))
    return "\n".join(lines)


def _render_usage(result: Dict[str, Any]) -> str:
    return f"任务：{result['job_id']}\n" + _render_usage_payload(result)


def _render_segments(result: Dict[str, Any]) -> str:
    lines = [
        f"任务：{result['job_id']}",
        f"段落：{result.get('count', 0)} / {result.get('segment_count', 0)}",
    ]
    for row in result.get("segments") or []:
        lines.append(
            f"#{row.get('segment_index')} {row.get('segment_id')} "
            f"[{row.get('status')}] locked={row.get('locked')} "
            f"({row.get('lock_kind') or '-'}) provenance={row.get('provenance')} "
            f"hash={str(row.get('target_hash') or '')[:12]}")
        if "source" in row or "target" in row:
            lines.append(f"  原文：{row.get('source', '')}")
            lines.append(f"  译文：{row.get('target', '')}")
    return "\n".join(lines)


def _render_findings(result: Dict[str, Any]) -> str:
    lines = [f"任务：{result['job_id']}",
             f"发现项：{result.get('count', 0)}"]
    for row in result.get("findings") or []:
        lines.append(
            f"- [{row.get('severity')}] 段 {row.get('segment_index')} "
            f"{row.get('finding_id')} {row.get('summary') or row.get('reason')}")
        evidence = row.get("evidence") or {}
        if evidence.get("evidence_refs") or evidence.get("review_event_id"):
            lines.append(
                f"  证据：{', '.join(evidence.get('evidence_refs') or []) or '-'}"
                f" · event={evidence.get('review_event_id') or '-'}")
    suggestions = result.get("repair_suggestions") or []
    if suggestions:
        lines.append(f"一致性回修建议：{len(suggestions)}")
    for item in suggestions:
        lines.append(
            f"~ {item.get('repair_id')} {item.get('source')} → "
            f"{item.get('preferred_target')}（{len(item.get('changes') or [])} 段可回修）")
        for change in item.get("changes") or []:
            lines.append(
                f"  段 {change.get('index')}: {change.get('before')} → {change.get('after')}")
    return "\n".join(lines)


def _render_names(result: Dict[str, Any]) -> str:
    lines = [f"任务：{result['job_id']}",
             f"人名/实体：{result.get('count', 0)}",
             f"未解决冲突：{result.get('unresolved_count', 0)}"]
    for row in result.get("names") or []:
        lines.append(
            f"- {row.get('source_form')} -> {row.get('preferred_target')} "
            f"[{row.get('status')}] evidence={len(row.get('evidence') or [])}")
    for row in result.get("conflicts") or []:
        lines.append(
            f"! {row.get('source_form')} 需确认：偏好 "
            f"{row.get('preferred_target')} / 观察到 "
            f"{', '.join(row.get('observed_targets') or [])}")
    return "\n".join(lines)


def _render_consistency(result: Dict[str, Any]) -> str:
    from folith import consistency_report  # noqa: PLC0415

    report = result.get("report") or {}
    text = consistency_report.render_markdown(report)
    exported = str(result.get("exported_path") or "")
    if exported:
        text = text.rstrip("\n") + f"\n\n已导出：{exported}\n"
    return text


def _render_validate(result: Dict[str, Any]) -> str:
    lines = [
        f"任务：{result['job_id']}",
        f"校验：{result.get('status')}（阻塞项 {result.get('blocking_count', 0)}）",
        f"可交付：{'是' if result.get('can_deliver') else '否'}",
        f"下一步：{result.get('next_action')}",
    ]
    scope_line = _render_scope_line(result)
    if scope_line:
        lines.append(scope_line)
    for row in result.get("findings") or []:
        lines.append(
            f"- [{row.get('severity')}] {row.get('source')}: "
            f"{row.get('message')}")
    if result.get("review_issues"):
        lines.append("交付问题：")
        for message in result.get("review_issues") or []:
            lines.append(f"  - {message}")
    fidelity = result.get("fidelity")
    if isinstance(fidelity, dict):
        lines.append(
            f"保真核验：status={fidelity.get('status')} ok={fidelity.get('ok')} "
            f"({fidelity.get('source_format')} -> {fidelity.get('exported_format')})"
        )
        for row in fidelity.get("rows") or []:
            if row.get("source_count") or row.get("exported_count") or row.get("report_mismatch"):
                lines.append(
                    f"  - {row.get('kind')}: {row.get('exported_count')}/{row.get('source_count')} "
                    f"[{row.get('status')}]"
                )
    return "\n".join(lines)


def _render_propose(result: Dict[str, Any]) -> str:
    lines = [
        f"任务：{result.get('job_id')}",
        f"状态：{result.get('status')}"
        + ("（预演，未写入）" if result.get("dry_run") else ""),
    ]
    if result.get("mode") == "consistency_repair":
        lines.append(
            f"一致性回修：{result.get('repair_id')} {result.get('source')} → "
            f"{result.get('preferred_target')}，已改写 {result.get('changed', 0)} 段")
        for row in result.get("would_change") or []:
            lines.append(
                f"- 段 {row.get('index')}: {row.get('before')} → {row.get('after')}")
    elif result.get("mode") == "compress_overlong":
        lines.append(
            f"超长压缩：超长 {result.get('over_length_total', 0)} 条，"
            f"待处理 {result.get('eligible_count', 0)} 条，"
            f"跳过 {result.get('skipped', 0)} 条，"
            f"预计调用 {result.get('estimated_calls', 0)} 次"
            + (f"，实际调用 {result.get('llm_calls', 0)} 次" if not result.get("dry_run") else ""))
        skipped_by = result.get("skipped_by_reason") or {}
        if skipped_by:
            lines.append("跳过原因：" + "、".join(f"{k}: {v}" for k, v in sorted(skipped_by.items())))
        if not result.get("dry_run"):
            lines.append(
                f"候选：新建 {result.get('created_count', 0)}，"
                f"丢弃 {result.get('rejected_count', 0)}")
            still_cnt = int(result.get("still_over_length_count") or 0)
            if still_cnt:
                ids = "、".join(str(x) for x in (result.get("still_over_length_unit_ids") or [])[:20])
                lines.append(f"压缩后仍超限（已丢弃，需人工精简）：{still_cnt} 条（{ids}）")
    else:
        lines.append(
            f"候选：新建 {result.get('created_count', 0)}，"
            f"拒绝 {result.get('rejected_count', 0)}，"
            f"重复 {result.get('duplicate_count', 0)}")
    lines.extend([
        f"校验：{result.get('validation_status')}"
        f"（阻塞项 {result.get('blocking_count', 0)}）",
        f"下一步：{result.get('next_action')}",
    ])
    for row in result.get("created") or []:
        lines.append(
            f"- 行 {row.get('line')}: {row.get('candidate_id')} "
            f"{row.get('segment_id')} [{row.get('status')}] "
            f"作者={row.get('author') or '-'} 来源={row.get('change_source') or '-'}")
    for row in result.get("rejected") or []:
        lines.append(
            f"- 行 {row.get('line')}: 拒绝 {row.get('code')} — {row.get('reason')}")
    for row in result.get("duplicates") or []:
        lines.append(
            f"- 行 {row.get('line')}: 重复 {row.get('candidate_id') or '(同批首行)'}")
    return "\n".join(lines)


def _render_candidates(result: Dict[str, Any]) -> str:
    lines = [
        f"任务：{result.get('job_id')}",
        f"候选：{result.get('count', 0)}（待采用 {result.get('pending_count', 0)}）",
    ]
    for row in result.get("candidates") or []:
        lines.append(
            f"- {row.get('candidate_id')} {row.get('segment_id')} "
            f"[{row.get('status')}] 作者={row.get('author') or '-'} "
            f"来源={row.get('change_source') or '-'} "
            f"new={str(row.get('candidate_target') or '')[:40]}")
    return "\n".join(lines)


def _render_connection_test(result: Dict[str, Any]) -> str:
    connection = result.get("connection") or {}
    label = connection.get("name") or connection.get("id") or "-"
    ok = bool(result.get("ok"))
    lines = [
        f"连接：{label}（{connection.get('provider') or '-'} · "
        f"{connection.get('model') or '-'}）",
        f"结果：{'正常' if ok else '失败'}（{result.get('status') or '-'}）",
        f"说明：{result.get('message') or '-'}",
        f"耗时：{float(result.get('latency_seconds') or 0.0):.2f}s",
    ]
    return "\n".join(lines)


def _render_schema(result: Dict[str, Any]) -> str:
    lines = []
    for entry in result.get("commands") or []:
        arg_names = ", ".join(str(arg.get("name")) for arg in entry.get("arguments") or [])
        lines.append(f"{entry.get('name')}: {entry.get('summary')}（参数：{arg_names}）")
    return "\n".join(lines)


def _render_run(result: Dict[str, Any]) -> str:
    if result.get("dry_run"):
        plan = result.get("plan") or {}
        lines = [
            f"任务 ID（计划）：{result.get('job_id')}",
            f"预设：{plan.get('preset')}，目标语言：{plan.get('target_lang')}",
            f"连接：{plan.get('connection')}（{plan.get('provider')} · {plan.get('model')}）",
        ]
        plan_scope_line = _render_scope_line(plan)
        if plan_scope_line:
            lines.append(plan_scope_line)
        egress_labels = {
            "external": "外部地址（会外发）",
            "local_declared_forwarding": "本机网关（已标记转发到云端，隐私模式会拦截）",
            "local_endpoint_unconfirmed": "本机端点（无法确认是否转发到外部服务，不能当作不会外发）",
            "unknown": "地址未知（无法确认是否外发）",
        }
        egress_label = egress_labels.get(
            str(plan.get("egress") or ""), str(plan.get("egress") or "未知"))
        egress_line = f"外发判断：{egress_label}"
        if plan.get("egress_note"):
            egress_line += f" · {plan.get('egress_note')}"
        lines.extend([
            egress_line,
            f"可能外发（兼容字段 online）：{'是' if plan.get('online') else '否'}，隐私模式："
            f"{'是' if plan.get('privacy_mode') else '否'}，被隐私模式阻止："
            f"{'是' if plan.get('privacy_blocked') else '否'}",
        ])
        for role in ("translation", "reviewer", "auxiliary", "vision"):
            info = (plan.get("roles") or {}).get(role) or {}
            if not isinstance(info, dict) or not info:
                continue
            lines.append(
                f"角色 {info.get('label') or role}："
                f"{'启用' if info.get('enabled') else '未启用'}"
                f"{'（受阻）' if info.get('privacy_blocked') else ''} · "
                f"{info.get('provider') or '-'} · {info.get('model') or '-'} · "
                f"目标 {info.get('base_url') or '-'} · 来源 {info.get('source') or '-'} · "
                f"外发 {info.get('egress') or '-'} · 条件 {info.get('condition') or '-'}")
        if plan.get("blocked_roles"):
            lines.append("受阻角色：" + "、".join(
                str((plan.get("roles") or {}).get(role, {}).get("label") or role)
                for role in plan.get("blocked_roles") or []))
        segment_count = plan.get("segment_count")
        calls = plan.get("estimated_calls")
        tokens = plan.get("estimated_tokens")
        segment_text = str(segment_count) if isinstance(segment_count, int) else "未知"
        calls_text = f"约 {calls} 次" if isinstance(calls, int) else "未知"
        tokens_text = f"约 {tokens} token" if isinstance(tokens, int) else "未知"
        lines.append(
            f"估算（非实际用量）：段数：{segment_text}；"
            f"预计调用次数：{calls_text}；预计输入 token：{tokens_text}")
        ocr_mode_val = plan.get("ocr_mode") or "auto"
        ocr_engine_val = plan.get("ocr_engine") or "auto"
        ocr_lang_val = plan.get("ocr_language") or ""
        ocr_line = f"OCR 模式：{ocr_mode_val}，引擎：{ocr_engine_val}"
        if ocr_lang_val:
            ocr_line += f"，语言：{ocr_lang_val}"
        lines.append(ocr_line)
        lines.extend(_render_resolution_lines(plan.get("resolution"), planned=True))
        tab_map = result.get("tabular_mapping") or plan.get("tabular_mapping")
        if isinstance(tab_map, Mapping):
            lines.append("表格列映射：" + json.dumps(tab_map, ensure_ascii=False))
        tab_lock = result.get("tabular_locked_summary") or plan.get("tabular_locked_summary")
        if isinstance(tab_lock, Mapping):
            from folith.application.cli_run import _format_tabular_locked_notices  # noqa: PLC0415

            lines.extend(_format_tabular_locked_notices(tab_lock))
        return "\n".join(lines)
    rendered = _render_status(result)
    tab_map = result.get("tabular_mapping")
    if isinstance(tab_map, Mapping):
        rendered += "\n表格列映射：" + json.dumps(tab_map, ensure_ascii=False)
    tab_lock = result.get("tabular_locked_summary")
    if isinstance(tab_lock, Mapping):
        from folith.application.cli_run import _format_tabular_locked_notices  # noqa: PLC0415

        lock_lines = _format_tabular_locked_notices(tab_lock)
        if lock_lines:
            rendered += "\n" + "\n".join(lock_lines)
    return rendered


def _render_export(result: Dict[str, Any]) -> str:
    lines = [f"任务：{result.get('job_id')}",
             f"来源：{result.get('source')}（{'已冻结' if result.get('frozen') else '工作稿，未冻结'}）",
             f"输出目录：{result.get('output_dir')}"]
    if result.get("formats"):
        lines.append("格式：" + ", ".join(str(item) for item in result["formats"]))
    scope_line = _render_scope_line(result)
    if scope_line:
        lines.append(scope_line)
    labels = {"definite": "确定", "conditional": "条件", "impossible": "不可生成"}
    for item in result.get("files") or []:
        if result.get("dry_run"):
            status = labels.get(str(item.get("status") or ""), "")
            reason = str(item.get("reason") or "")
            suffix = (f" · {status}" if status else "") + (f"：{reason}" if reason else "")
            lines.append(f"  {item.get('name')}  （预演，未生成）{suffix}")
        else:
            lines.append(f"  {item.get('name')}  {item.get('size')} bytes")
    if result.get("conflicts"):
        prefix = "冲突（预演，未写入）" if result.get("dry_run") else "冲突"
        lines.append(f"{prefix}：" + "、".join(str(name) for name in result.get("conflicts") or []))
    for item in result.get("skipped_files") or []:
        if isinstance(item, dict):
            lines.append(f"条件文件未生成：{item.get('name')} — {item.get('reason')}")
    if result.get("untranslated"):
        lines.append(f"未译：{result['untranslated'].get('summary')}")
    return "\n".join(lines)


def _render_snapshots(result: Dict[str, Any]) -> str:
    entry = result.get("snapshot")
    if isinstance(entry, dict):
        lines = [
            f"任务：{result.get('job_id')}",
            f"冻结版本：v{entry.get('snapshot_version')}（创建于 {entry.get('created_at') or '-'}）",
            f"完整性：{'完整' if entry.get('integrity') else '不完整'}"
            f"；与当前稿：{'一致' if entry.get('matches_current') else '已偏离'}"
            f"；交付状态：{entry.get('delivery_status') or '-'}",
        ]
        for item in entry.get("files") or []:
            lines.append(
                f"  {item.get('name')}  {item.get('size')} bytes  "
                f"{'完整' if item.get('intact') else '缺失或校验失败'}")
        return "\n".join(lines)
    lines = [
        f"任务：{result.get('job_id')}",
        f"冻结版本数：{result.get('count', 0)}"
        + (f"（最新 v{result.get('latest_version')}）"
           if result.get("latest_version") is not None else ""),
    ]
    for row in result.get("snapshots") or []:
        files = row.get("files") or []
        lines.append(
            f"- v{row.get('snapshot_version')}  {row.get('created_at') or '-'}  "
            f"文件 {len(files)} 个  {'完整' if row.get('integrity') else '不完整'}  "
            f"{'当前稿已偏离' if row.get('diverged') else '与当前稿一致'}"
            + ("  [最新]" if row.get("latest") else ""))
        for item in files:
            lines.append(
                f"    {item.get('name')}  {item.get('size')} bytes  "
                f"{'完整' if item.get('intact') else '缺失或校验失败'}")
    return "\n".join(lines)


def _render_bench(result: Dict[str, Any]) -> str:
    lines = [f"Bench suite：{result.get('suite')}（{result.get('mode')}）",
             f"样本：{result.get('sample_id')} · {result.get('segment_count')}/"
             f"{result.get('max_segments')} 段",
             f"工作目录：{result.get('work_dir')}",
             "指标：" + _json_text(result.get("metrics") or {}, stream=sys.stdout,
                                    sort_keys=True, separators=(",", ":"))]
    return "\n".join(lines)


def _render_doctor(result: Dict[str, Any]) -> str:
    checks = result.get("checks") or {}
    data = checks.get("data_dir") or {}
    connection = checks.get("connections") or {}
    privacy = checks.get("privacy") or {}
    ocr = checks.get("ocr") or {}
    default = connection.get("default") or {}
    lines = [
        f"数据目录：{data.get('path')}（{'可用' if data.get('ok') else '不可用'}）",
        f"整体：{'正常' if result.get('ok') else '需要处理'}",
        f"连接：{'可用' if connection.get('ok') else '不可用'}"
        + (f" · {default.get('label')}（{default.get('provider')} · {default.get('model')}）"
           if default else "")
        + (f" · {connection.get('problem')}" if connection.get("problem") else ""),
        f"隐私模式：{'开启' if privacy.get('enabled') else '关闭'}"
        f"，可能外发：{'是' if privacy.get('online_required') else '否'}"
        f"，外发判断：{privacy.get('egress') or '未知'}"
        f"，被阻止：{'是' if privacy.get('blocked') else '否'}"
        + (f" · {privacy.get('reason')}" if privacy.get("reason") else ""),
        f"已保存连接数：{connection.get('saved_count', 0)}",
        f"OCR 本地可用：{', '.join(ocr.get('local_available') or []) or '无'}"
        f"；线上可用：{'是' if ocr.get('remote_available') else '否'}",
    ]
    for role in ("translation", "reviewer", "auxiliary", "vision"):
        info = (privacy.get("roles") or {}).get(role) or {}
        if not isinstance(info, dict) or not info:
            continue
        lines.append(
            f"角色 {info.get('label') or role}："
            f"{'启用' if info.get('enabled') else '未启用'}"
            f"{'（受阻）' if info.get('privacy_blocked') else ''} · "
            f"{info.get('provider') or '-'} · {info.get('model') or '-'} · "
            f"目标 {info.get('base_url') or '-'} · 来源 {info.get('source') or '-'} · "
            f"外发 {info.get('egress') or '-'}")
    if privacy.get("blocked_roles"):
        lines.append("受阻角色：" + "、".join(
            str((privacy.get("roles") or {}).get(role, {}).get("label") or role)
            for role in privacy.get("blocked_roles") or []))
    for item in ocr.get("backends") or []:
        lines.append(f"  {item.get('backend')}：{'可用' if item.get('available') else '不可用'}"
                     + (f"（{item.get('reason')}）" if item.get("reason") else ""))
    if not data.get("ok"):
        lines.append("下一步：数据目录不可用时可运行 folith init 创建默认数据目录；"
                     "doctor 只读，不会创建目录。")
    return "\n".join(lines)


def _render_projects(result: Dict[str, Any]) -> str:
    if result.get("action") == "show":
        project = result.get("project") or {}
        state = "系统工作区" if project.get("is_system") else (
            "已归档" if project.get("archived") else "活动")
        lines = [
            f"项目：{project.get('project_id')}",
            f"名称：{project.get('name')}（{state}）",
            f"任务数：{project.get('job_count', 0)}",
            f"记忆：术语 {project.get('glossary_count', 0)} 条，"
            f"风格规则 {project.get('style_rule_count', 0)} 条，"
            f"翻译记忆 {project.get('translation_memory_count', 0)} 条",
        ]
        for job in project.get("jobs") or []:
            lines.append(f"  {job.get('job_id')}  {job.get('filename')}  "
                         f"{job.get('status_label')}")
        return "\n".join(lines)
    lines = [f"项目数：{result.get('count', 0)}"]
    for project in result.get("projects") or []:
        state = "系统工作区" if project.get("is_system") else (
            "已归档" if project.get("archived") else "活动")
        lines.append(f"{project.get('project_id')}  {project.get('name')}  "
                     f"[{state}]  任务数：{project.get('job_count', 0)}")
    return "\n".join(lines)


def _emit_result(command: str, result: Dict[str, Any], *, json_mode: bool) -> None:
    if json_mode:
        _write_json(result)
        return
    if command == "jobs":
        _write_text(_render_jobs(result))
    elif command == "projects":
        _write_text(_render_projects(result))
    elif command == "connections":
        if result.get("action") == "test":
            _write_text(_render_connection_test(result))
        else:
            lines = [f"已保存连接数：{result['count']}"]
            for row in result["connections"]:
                lines.append(f"{row['id']}  {row['name']}  {row['model']}  "
                             f"推理档位：{row['reasoning_effort'] or '服务默认'}"
                             + ("  · 本机网关 · 转发到云端"
                                if row.get("may_forward") else ""))
            _write_text("\n".join(lines))
    elif command == "status":
        _write_text(_render_status(result))
    elif command == "show":
        _write_text(_render_show(result))
    elif command == "usage":
        _write_text(_render_usage(result))
    elif command in ("run", "resume"):
        _write_text(_render_run(result))
    elif command == "wait":
        _write_text(_render_status(result))
    elif command == "export":
        _write_text(_render_export(result))
    elif command == "snapshots":
        _write_text(_render_snapshots(result))
    elif command == "bench":
        _write_text(_render_bench(result))
    elif command == "doctor":
        _write_text(_render_doctor(result))
    elif command == "schema":
        _write_text(_render_schema(result))
    elif command == "segments":
        _write_text(_render_segments(result))
    elif command == "findings":
        _write_text(_render_findings(result))
    elif command == "consistency":
        _write_text(_render_consistency(result))
    elif command == "names":
        _write_text(_render_names(result))
    elif command == "validate":
        _write_text(_render_validate(result))
    elif command == "propose":
        _write_text(_render_propose(result))
    elif command == "approval":
        lines = [
            f"审批操作：{result.get('operation')} 任务：{result.get('job_id')}\n"
            f"结果：changed={result.get('changed')} "
            f"start_allowed={result.get('start_allowed')} "
            f"reason={result.get('reason')}"
            + (f" 工单：{result.get('order_id')} v{result.get('version')}"
               if result.get("order_id") else "")
        ]
        for conflict in result.get("conflicts") or []:
            lines.append(
                f"冲突：{conflict.get('entry_type') or conflict.get('type')} "
                f"{conflict.get('source')} 保持 "
                f"{conflict.get('existing_target')}，未采用 "
                f"{conflict.get('proposed_target')}")
        _write_text("\n".join(lines))
    elif command == "candidates":
        _write_text(_render_candidates(result))
    elif command == "bible":
        from folith.application import cli_bible  # noqa: PLC0415
        _write_text(cli_bible.render_bible(result))
    elif command in PROJECT_QUERY_COMMAND_NAMES:
        from folith.cli import project_queries  # noqa: PLC0415
        _write_text(project_queries.render(command, result))
    elif command in ("pause", "cancel"):
        _write_text(_render_control(result))
    elif command == "logs":
        _write_text(_render_logs(result))
    elif command == "watch":
        _write_text(_render_status(result))
    else:  # pragma: no cover - parser restricts the commands
        _write_text(_json_text(result, stream=sys.stdout, indent=2))


def _handle_schema(ns: argparse.Namespace, json_mode: bool,
                   events: Optional[_JsonlEvents] = None) -> int:
    selected = getattr(ns, "command_name", None)
    if selected is not None and selected not in COMMANDS:
        if events is not None:
            events.error_code = "command_not_available"
        return _emit_error(
            "command_not_available",
            f"schema 没有命令 {selected!r}",
            json_mode=json_mode,
            command="schema",
            hint=_HINTS["command_not_available"],
        )
    data_dir_text: Optional[str] = None
    if ns.data_dir is not None:
        from folith.application import DataDirUnusableError, resolve_data_dir  # noqa: PLC0415

        try:
            data_dir = resolve_data_dir(ns.data_dir)
        except DataDirUnusableError as exc:
            if events is not None:
                events.error_code = "data_dir_unusable"
            return _emit_error(
                "data_dir_unusable", str(exc), json_mode=json_mode,
                command="schema", hint=_HINTS["data_dir_unusable"],
                next_command=schema_command())
        data_dir_text = str(data_dir)
    result = {
        "schema_version": SCHEMA_VERSION,
        "command": "schema",
        "data_dir": data_dir_text,
        "cli_version": SCHEMA_VERSION,
        "commands": command_entries(selected),
        "errors": ERRORS,
    }
    _emit_result("schema", result, json_mode=json_mode)
    return 0


def _dispatch_bench(ns: argparse.Namespace, json_mode: bool,
                    events: Optional[_JsonlEvents] = None) -> int:
    from folith.application import DataDirUnusableError, resolve_data_dir  # noqa: PLC0415
    from folith.application.cli_run import CliCommandError, bench_job  # noqa: PLC0415

    if getattr(ns, "data_dir", None) is not None:
        try:
            resolve_data_dir(ns.data_dir)
        except DataDirUnusableError as exc:
            if events is not None:
                events.error_code = "data_dir_unusable"
            return _emit_error("data_dir_unusable", str(exc), json_mode=json_mode,
                               command="bench", hint=_HINTS["data_dir_unusable"],
                               next_command=schema_command("bench"))
    try:
        with contextlib.redirect_stdout(io.StringIO() if events is not None else sys.stderr):
            payload = bench_job(getattr(ns, "suite", "smoke"),
                                repeat_runs=getattr(ns, "repeat_runs", 1))
    except CliCommandError as exc:
        if events is not None:
            events.error_code = exc.code
        next_command = (exc.next_command
                        or schema_command("bench", getattr(ns, "data_dir", None)))
        if getattr(ns, "data_dir", None) and "--data-dir" not in next_command:
            next_command += f" --data-dir {shell_token(ns.data_dir)}"
        return _emit_error(
            exc.code, str(exc), json_mode=json_mode, command="bench",
            exit_code=exc.exit_code,
            hint=exc.hint or _HINTS.get(exc.code, "请检查命令参数，详见 folith schema bench --json。"),
            next_command=next_command)
    except Exception as exc:  # noqa: BLE001
        if events is not None:
            events.error_code = "internal_error"
        return _emit_error("internal_error", type(exc).__name__, json_mode=json_mode,
                           command="bench", exit_code=1,
                           hint="Bench 执行失败；请检查临时目录与安装完整性。",
                           next_command=schema_command("bench"))
    result = {"schema_version": SCHEMA_VERSION, "command": "bench", **payload}
    _emit_result("bench", result, json_mode=json_mode)
    return 0


def _dispatch(ns: argparse.Namespace) -> int:
    command = str(ns.command or "")
    jsonl_mode = bool(getattr(ns, "jsonl", False))
    events_enabled = str(getattr(ns, "events", "") or "") == "jsonl"
    json_mode = (bool(getattr(ns, "json", False)) or events_enabled
                 or jsonl_mode)
    emitter = (_JsonlEvents(command, job_id=str(getattr(ns, "job", "") or ""))
               if events_enabled else None)
    if emitter is not None and command not in ("run", "resume", "retry"):
        emitter.emit_started()
    code = _dispatch_impl(ns, command, json_mode, emitter)
    if emitter is not None:
        if not emitter.started:
            emitter.emit_started()
        emitter.emit_finished(status=emitter.result_status or ("ok" if code == 0 else "error"),
                              exit_code=code)
    return code


def _dispatch_impl(ns: argparse.Namespace, command: str, json_mode: bool,
                   emitter: Optional[_JsonlEvents]) -> int:
    job_value = getattr(ns, "job", None)
    if job_value is not None and not is_valid_job_id(job_value):
        if emitter is not None:
            emitter.error_code = "job_not_found"
        data_dir_hint = str(getattr(ns, "data_dir", "") or "").strip() or None
        return _emit_error(
            "job_not_found", "任务不存在或任务 ID 无效。",
            json_mode=json_mode, command=command,
            hint=_HINTS["job_not_found"],
            next_command=jobs_command(data_dir_hint))
    if command == "schema":
        return _handle_schema(ns, json_mode, emitter)
    if command == "bench":
        return _dispatch_bench(ns, json_mode, emitter)
    if command in registry.REGISTERED_COMMANDS:
        action = str(getattr(ns, "action", "") or "")
        if not (command in PROJECT_QUERY_COMMAND_NAMES
                and action not in ("import", "export")):
            return registry.dispatch(command, ns, json_mode, emitter)
    from folith.application import (  # noqa: PLC0415
        DataDirUnusableError,
        JobNotFoundError,
        job_show_view,
        job_status_view,
        job_usage_view,
        resolve_data_dir,
    )
    from folith.application.cli_run import (  # noqa: PLC0415
        CliCommandError,
        add_connection,
        export_job,
        list_connections,
        resume_job,
        run_job,
    )
    from folith.application.cli_ops import doctor_report, wait_job  # noqa: PLC0415
    from folith.application import (  # noqa: PLC0415
        cli_background,
        cli_approval,
        cli_propose,
        cli_query,
        cli_review,
        cli_snapshots,
    )

    try:
        data_dir = resolve_data_dir(ns.data_dir)
    except DataDirUnusableError as exc:
        create_exc = exc
        if command == "doctor" and ns.data_dir is None and exc.reason == "目录不存在":
            # A fresh CLI-only install has no default data directory yet.
            # doctor is read-only: report it as unavailable without creating it
            # or silently switching to another directory.
            data_dir = exc.data_dir
            create_exc = None
        elif (command == "connections" and ns.data_dir is None
              and getattr(ns, "action", None) == "add"
              and exc.reason == "目录不存在"):
            # First `connections add` may initialize only the default data
            # directory; an explicit --data-dir keeps strict existing semantics
            # and never falls back or creates silently.
            from folith.application.init_data import initialize_data_dir  # noqa: PLC0415
            try:
                from pathlib import Path  # noqa: PLC0415
                data_dir = Path(initialize_data_dir(None)["data_dir"])
            except DataDirUnusableError as init_exc:
                create_exc = init_exc
            else:
                create_exc = None
        if create_exc is not None:
            if emitter is not None:
                emitter.error_code = "data_dir_unusable"
            return _emit_error(
                "data_dir_unusable", str(create_exc), json_mode=json_mode,
                command=command, hint=_HINTS["data_dir_unusable"],
                next_command=schema_command(command if command in COMMANDS else None))
    data_dir_text = str(data_dir)

    real_stdout = sys.stdout
    streamed_output = False

    def _on_started(job_id: str, reused: bool) -> None:
        if emitter is not None:
            emitter.emit_started(job_id=job_id, reused=reused)
            return
        event = {"type": "started", "job_id": job_id, "reused": bool(reused)}
        if json_mode:
            sys.stderr.write(_json_text(event, stream=sys.stderr, sort_keys=True,
                                        separators=(",", ":")) + "\n")
            sys.stderr.flush()
        else:
            real_stdout.write(f"任务 ID：{job_id}\n")
            real_stdout.flush()

    def _on_progress(payload: Dict[str, Any]) -> None:
        if emitter is not None:
            emitter.emit_result_snapshot(payload, command=command)

    _progress_kw = {"on_progress": _on_progress} if emitter is not None else {}

    result_exit = 0
    try:
        # Anything a core library prints must not pollute the single JSON
        # object on stdout: logs and diagnostics go to stderr.
        with contextlib.redirect_stdout(io.StringIO() if emitter is not None else sys.stderr):
            if command in PROJECT_QUERY_COMMAND_NAMES:
                from folith.application import cli_project_queries  # noqa: PLC0415
                result = {
                    "schema_version": SCHEMA_VERSION,
                    "command": command,
                    "data_dir": data_dir_text,
                    **cli_project_queries.query_view(command, data_dir, ns),
                }
            elif command == "jobs":
                listed = cli_query.list_jobs_query(
                    data_dir, status=getattr(ns, "status", None),
                    project=getattr(ns, "project", None),
                    search=getattr(ns, "search", None),
                    sort=getattr(ns, "sort", "updated"),
                    order=getattr(ns, "order", None),
                    limit=getattr(ns, "limit", None))
                result: Dict[str, Any] = {
                    "schema_version": SCHEMA_VERSION,
                    "command": "jobs",
                    "data_dir": data_dir_text,
                    **listed,
                }
            elif command == "connections":
                action = getattr(ns, "action", None)
                if action == "test":
                    if any(getattr(ns, name, None) is not None
                           for name in ("provider", "model", "api_key_env", "base_url")):
                        raise CliCommandError(
                            "invalid_arguments",
                            "connections test 只测试已保存连接，不接受新建连接参数。",
                            hint="先用 connections add 保存连接，再用 --connection 指定名称或 ID。",
                            next_command=schema_command("connections", data_dir_text),
                            exit_code=2)
                    selectors = [str(value) for value in (
                        getattr(ns, "connection", None),
                        getattr(ns, "selector", None),
                        getattr(ns, "name", None),
                    ) if value is not None and str(value).strip()]
                    if len(selectors) > 1:
                        raise CliCommandError(
                            "invalid_arguments",
                            "connections test 只能指定一个连接名称或 ID。",
                            hint="只传 --connection NAME，或只写位置参数 CONNECTION。",
                            next_command=schema_command("connections", data_dir_text),
                            exit_code=2)
                    from folith.application.cli_connections import test_connection  # noqa: PLC0415

                    result = test_connection(
                        data_dir,
                        connection=selectors[0] if selectors else None,
                        timeout=getattr(ns, "timeout", None))
                else:
                    if (getattr(ns, "selector", None) is not None
                            or getattr(ns, "connection", None) is not None
                            or getattr(ns, "timeout", None) is not None):
                        raise CliCommandError(
                            "invalid_arguments",
                            "connections 只有 test 操作接受连接选择与 --timeout。",
                            hint="列出连接：folith connections --json；新建：connections add；"
                                 "测试：connections test --connection NAME --json。",
                            next_command=schema_command("connections", data_dir_text),
                            exit_code=2)
                    if action == "add":
                        add_connection(
                            data_dir,
                            name=getattr(ns, "name", None),
                            provider=getattr(ns, "provider", None),
                            model=getattr(ns, "model", None),
                            api_key_env=getattr(ns, "api_key_env", None),
                            base_url=getattr(ns, "base_url", None),
                            may_forward=bool(getattr(ns, "may_forward", False)),
                        )
                    connections = list_connections(data_dir)
                    result = {
                        "schema_version": SCHEMA_VERSION,
                        "command": command,
                        "data_dir": data_dir_text,
                        "count": len(connections),
                        "connections": connections,
                    }
            elif command == "status":
                result = {
                    "schema_version": SCHEMA_VERSION,
                    "command": "status",
                    "data_dir": data_dir_text,
                    **job_status_view(ns.job, data_dir),
                }
            elif command == "show":
                result = {
                    "schema_version": SCHEMA_VERSION,
                    "command": "show",
                    "data_dir": data_dir_text,
                    **job_show_view(ns.job, data_dir),
                }
            elif command == "usage":
                result = {
                    "schema_version": SCHEMA_VERSION,
                    "command": "usage",
                    "data_dir": data_dir_text,
                    **job_usage_view(ns.job, data_dir),
                }
            elif command == "run":
                if getattr(ns, "detach", False) and not getattr(ns, "dry_run", False):
                    run_payload = cli_background.detached_run_job(
                        ns.source, data_dir, target_lang=getattr(ns, "target", None),
                        preset=getattr(ns, "preset", "standard"),
                        source_lang=getattr(ns, "source_lang", None),
                        style=getattr(ns, "style", None),
                        project_id=getattr(ns, "project", None),
                        connection=getattr(ns, "connection", None),
                        reviewer_connection=getattr(ns, "reviewer_connection", None),
                        auxiliary_connection=getattr(ns, "auxiliary_connection", None),
                        vision_connection=getattr(ns, "vision_connection", None),
                        pages=getattr(ns, "pages", None),
                        mapping=getattr(ns, "mapping", None),
                        reuse_existing=bool(getattr(ns, "reuse_existing", False)),
                        new_task=bool(getattr(ns, "new_task", False)),
                        max_calls=getattr(ns, "max_calls", None),
                        max_tokens=getattr(ns, "max_tokens", None),
                        max_usd=getattr(ns, "max_usd", None),
                        on_started=_on_started,
                        ocr_mode=getattr(ns, "ocr_mode", None),
                        ocr_engine=getattr(ns, "ocr_engine", None))
                else:
                    run_payload = run_job(
                        ns.source, data_dir, target_lang=getattr(ns, "target", None),
                        preset=getattr(ns, "preset", "standard"),
                        source_lang=getattr(ns, "source_lang", None),
                        style=getattr(ns, "style", None),
                        project_id=getattr(ns, "project", None),
                        connection=getattr(ns, "connection", None),
                        reviewer_connection=getattr(ns, "reviewer_connection", None),
                        auxiliary_connection=getattr(ns, "auxiliary_connection", None),
                        vision_connection=getattr(ns, "vision_connection", None),
                        dry_run=bool(getattr(ns, "dry_run", False)),
                        pages=getattr(ns, "pages", None),
                        mapping=getattr(ns, "mapping", None),
                        reuse_existing=bool(getattr(ns, "reuse_existing", False)),
                        new_task=bool(getattr(ns, "new_task", False)),
                        max_calls=getattr(ns, "max_calls", None),
                        max_tokens=getattr(ns, "max_tokens", None),
                        max_usd=getattr(ns, "max_usd", None),
                        on_started=_on_started,
                        ocr_mode=getattr(ns, "ocr_mode", None),
                        ocr_engine=getattr(ns, "ocr_engine", None),
                        **_progress_kw)
                result = {
                    "schema_version": SCHEMA_VERSION,
                    "command": "run",
                    "data_dir": data_dir_text,
                    **run_payload,
                }
            elif command == "resume":
                result = {
                    "schema_version": SCHEMA_VERSION,
                    "command": "resume",
                    "data_dir": data_dir_text,
                    **resume_job(ns.job, data_dir,
                                 connection=getattr(ns, "connection", None),
                                 reviewer_connection=getattr(ns, "reviewer_connection", None),
                                 auxiliary_connection=getattr(ns, "auxiliary_connection", None),
                                 vision_connection=getattr(ns, "vision_connection", None),
                                 max_calls=getattr(ns, "max_calls", None),
                                 max_tokens=getattr(ns, "max_tokens", None),
                                 max_usd=getattr(ns, "max_usd", None),
                                 on_started=_on_started, **_progress_kw),
                }
            elif command == "export":
                result = {
                    "schema_version": SCHEMA_VERSION,
                    "command": "export",
                    "data_dir": data_dir_text,
                    **export_job(ns.job, data_dir,
                                 working=bool(getattr(ns, "working", False)),
                                 snapshot=getattr(ns, "snapshot", None),
                                 output_dir=str(getattr(ns, "output", "") or ""),
                                 dry_run=bool(getattr(ns, "dry_run", False)),
                                 formats=getattr(ns, "format", None)),
                }
            elif command == "snapshots":
                positional = getattr(ns, "version", None)
                option = getattr(ns, "version_option", None)
                if positional is not None and option is not None and positional != option:
                    raise CliCommandError(
                        "invalid_arguments",
                        "VERSION 与 --version 指定了不同版本。",
                        hint="只传其中一个：folith snapshots <job> [VERSION] --json",
                        next_command=f"folith snapshots {ns.job} --json")
                version = positional if positional is not None else option
                result = {
                    "schema_version": SCHEMA_VERSION,
                    "command": "snapshots",
                    "data_dir": data_dir_text,
                    **cli_snapshots.snapshots_view(ns.job, data_dir, version=version),
                }
            elif command == "wait":
                result = {
                    "schema_version": SCHEMA_VERSION,
                    "command": "wait",
                    "data_dir": data_dir_text,
                    **wait_job(ns.job, data_dir,
                               until=str(getattr(ns, "until", "any") or "any"),
                               timeout=getattr(ns, "timeout", None), **_progress_kw),
                }
            elif command == "doctor":
                result = {
                    "schema_version": SCHEMA_VERSION,
                    "command": "doctor",
                    "data_dir": data_dir_text,
                    **doctor_report(data_dir),
                }
            elif command == "segments":
                result = {
                    "schema_version": SCHEMA_VERSION,
                    "command": "segments",
                    "data_dir": data_dir_text,
                    **cli_review.segments_view(
                        ns.job, data_dir,
                        range_spec=getattr(ns, "range_spec", None),
                        fields=getattr(ns, "fields", None)),
                }
            elif command == "findings":
                result = {
                    "schema_version": SCHEMA_VERSION,
                    "command": "findings",
                    "data_dir": data_dir_text,
                    **cli_review.findings_view(
                        ns.job, data_dir,
                        severities=getattr(ns, "severity", None)),
                }
            elif command == "consistency":
                result = {
                    "schema_version": SCHEMA_VERSION,
                    "command": "consistency",
                    "data_dir": data_dir_text,
                    **cli_review.consistency_view(
                        ns.job, data_dir,
                        output=getattr(ns, "output", None),
                        output_format=getattr(ns, "output_format", None)),
                }
            elif command == "names":
                result = {
                    "schema_version": SCHEMA_VERSION,
                    "command": "names",
                    "data_dir": data_dir_text,
                    **cli_review.names_view(ns.job, data_dir),
                }
            elif command == "validate":
                use_fidelity = bool(getattr(ns, "fidelity", False))
                artifact_path = getattr(ns, "artifact", None)
                if use_fidelity:
                    val_payload = cli_review.validate_view(
                        ns.job, data_dir, fidelity=True, artifact_path=artifact_path,
                    )
                else:
                    val_payload = cli_review.validate_view(ns.job, data_dir)
                result = {
                    "schema_version": SCHEMA_VERSION,
                    "command": "validate",
                    "data_dir": data_dir_text,
                    **val_payload,
                }
            elif command == "propose":
                repair_id = getattr(ns, "repair_id", None)
                if getattr(ns, "compress_overlong", False):
                    payload = cli_propose.propose_compress_overlong(
                        ns.job, data_dir,
                        selected=getattr(ns, "segments", None),
                        dry_run=bool(getattr(ns, "dry_run", False)))
                elif repair_id:
                    payload = cli_propose.propose_repair(
                        ns.job, data_dir, str(repair_id),
                        selected=getattr(ns, "segments", None),
                        dry_run=bool(getattr(ns, "dry_run", False)))
                else:
                    payload = cli_propose.propose_changes(
                        ns.job, data_dir, str(getattr(ns, "changes", "") or ""),
                        dry_run=bool(getattr(ns, "dry_run", False)))
                result = {"schema_version": SCHEMA_VERSION,
                          "command": "propose", "data_dir": data_dir_text,
                          **payload}
            elif command == "candidates":
                result = {
                    "schema_version": SCHEMA_VERSION,
                    "command": "candidates",
                    "data_dir": data_dir_text,
                    **cli_propose.candidates_view(ns.job, data_dir),
                }
            elif command == "bible":
                from folith.application import cli_bible  # noqa: PLC0415

                payload = cli_bible.bible_command(ns, data_dir)
                result = {
                    "schema_version": SCHEMA_VERSION,
                    "command": "bible",
                    "data_dir": data_dir_text,
                    **payload,
                }
                if result.get("confirmation_required"):
                    hint_line = cli_bible.stderr_hint(result)
                    if hint_line:
                        sys.stderr.write(hint_line + "\n")
                        sys.stderr.flush()
            elif command == "approval":
                result = {
                    "schema_version": SCHEMA_VERSION,
                    "command": "approval",
                    "data_dir": data_dir_text,
                    **cli_approval.approval_command(ns, data_dir),
                }
            elif command in ("pause", "cancel"):
                handler = (cli_background.pause_job_command
                           if command == "pause" else cli_background.cancel_job_command)
                result = {
                    "schema_version": SCHEMA_VERSION,
                    "command": command,
                    "data_dir": data_dir_text,
                    **handler(ns.job, data_dir),
                }
            elif command == "retry":
                result = {
                    "schema_version": SCHEMA_VERSION,
                    "command": "retry",
                    "data_dir": data_dir_text,
                    **cli_background.retry_job_command(
                        ns.job, data_dir,
                        connection=getattr(ns, "connection", None),
                        max_calls=getattr(ns, "max_calls", None),
                        max_tokens=getattr(ns, "max_tokens", None),
                        max_usd=getattr(ns, "max_usd", None),
                        on_started=_on_started, **_progress_kw),
                }
            elif command == "logs":
                result = {
                    "schema_version": SCHEMA_VERSION,
                    "command": "logs",
                    "data_dir": data_dir_text,
                    **cli_query.logs_view(
                        ns.job, data_dir, tail=getattr(ns, "tail", 50)),
                }
            elif command == "watch":
                jsonl_watch = bool(getattr(ns, "jsonl", False))

                def _on_watch_change(row: Dict[str, Any]) -> None:
                    if emitter is not None:
                        emitter.emit_result_snapshot(row, command="watch")
                    if json_mode and not jsonl_watch:
                        return
                    if jsonl_watch:
                        real_stdout.write(_json_text(
                            row, stream=real_stdout, sort_keys=True,
                            separators=(",", ":")) + "\n")
                    else:
                        real_stdout.write(_render_watch_line(row) + "\n")
                    real_stdout.flush()

                result = {
                    "schema_version": SCHEMA_VERSION,
                    "command": "watch",
                    "data_dir": data_dir_text,
                    **cli_query.watch_job(
                        ns.job, data_dir,
                        until=str(getattr(ns, "until", "any") or "any"),
                        interval=getattr(ns, "interval", 0.5),
                        timeout=getattr(ns, "timeout", None),
                        on_change=_on_watch_change),
                }
                streamed_output = bool(jsonl_watch or not json_mode)
            else:  # pragma: no cover - parser restricts the commands
                if emitter is not None:
                    emitter.error_code = "command_not_available"
                return _emit_error(
                    "command_not_available", f"未知命令：{command}",
                    json_mode=json_mode, command=command,
                    hint=_HINTS["command_not_available"])
    except CliCommandError as exc:
        if emitter is not None:
            emitter.error_code = exc.code
        return _emit_error(
            exc.code, str(exc), json_mode=json_mode, command=command,
            exit_code=exc.exit_code,
            hint=exc.hint or _HINTS.get(exc.code, "请检查命令参数或任务状态，详见 folith schema --json。"),
            next_command=(exc.next_command
                          or _default_next_command(exc.code, command, ns, data_dir_text)),
            details=getattr(exc, "details", None),
            extra=getattr(exc, "extra", None))
    except JobNotFoundError as exc:
        if emitter is not None:
            emitter.error_code = "job_not_found"
        return _emit_error(
            "job_not_found", str(exc), json_mode=json_mode,
            command=command, hint=_HINTS["job_not_found"],
            next_command=jobs_command(data_dir_text))
    except DataDirUnusableError as exc:
        if emitter is not None:
            emitter.error_code = "data_dir_unusable"
        return _emit_error(
            "data_dir_unusable", str(exc), json_mode=json_mode,
            command=command, hint=_HINTS["data_dir_unusable"],
            next_command=schema_command(command if command in COMMANDS else None))
    except Exception as exc:  # noqa: BLE001 - never leak a raw credential-bearing traceback
        if emitter is not None:
            emitter.error_code = "internal_error"
        return _emit_error(
            "internal_error", type(exc).__name__, json_mode=json_mode,
            command=command, exit_code=1,
            hint="读取失败；请检查任务目录是否完整。",
            next_command=jobs_command(data_dir_text))
    if command in {"status", "show", "wait", "run", "resume", "retry"}:
        jid = str(result.get("job_id") or getattr(ns, "job", "") or "")
        try:
            result["worker_alive"] = cli_background.worker_alive(jid)
        except Exception:  # noqa: BLE001 - liveness never breaks result output
            result["worker_alive"] = False
    if command == "connections" and getattr(ns, "action", None) == "test":
        test_status = str(result.get("status") or "")
        result_exit = 0 if result.get("ok") else (
            3 if test_status == "privacy_blocked" else 1)
    if command in ("wait", "watch"):
        status = str(result.get("status") or "")
        if result.get("reached") == "human" or status in {"paused", "waiting_manual", "idle_incomplete"}:
            result_exit = 3
        elif status == "failed":
            result_exit = 1
        elif status in {"interrupted", "cancelled", "stalled"}:
            result_exit = 4
    if command in ("run", "resume", "retry") and not result.get("dry_run"):
        status = str(result.get("status") or "")
        if status == "completed" and int(result.get("blocking_count") or 0) > 0:
            result_exit = 3
        elif status in {"paused", "waiting_manual", "idle_incomplete"}:
            result_exit = 3
    if command == "propose" and not result.get("dry_run"):
        result_exit = 3
    if command == "bible":
        result_exit = int(result.get("exit_code") or 0)
    if emitter is not None:
        emitter.emit_result_snapshot(result, command=command, final=True,
                                     exit_code=result_exit)
    if bool(getattr(ns, "jsonl", False)):
        if command != "watch":
            for row in result.get(command) or []:
                _write_json({"schema_version": SCHEMA_VERSION, **dict(row)})
        return result_exit
    if streamed_output:
        return result_exit
    _emit_result(command, result, json_mode=json_mode)
    return result_exit


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Run the CLI for one command invocation and return its exit code."""
    _configure_cli_streams()
    if os.environ.get("FOLITH_CLI_BACKGROUND") == "1":
        try:
            from folith.application.cli_background import background_worker_main  # noqa: PLC0415

            return background_worker_main()
        except Exception:  # noqa: BLE001 - detached child reports via ready file
            return 1
    _install_break_handler()
    args = [str(item) for item in (sys.argv[1:] if argv is None else argv)]
    if not args:
        build_parser().print_help(sys.stderr)
        return 2
    if args[0] in RESERVED_COMMANDS:
        return _emit_error(
            "command_not_available",
            f"子命令 {args[0]} 在本版本尚未实现",
            json_mode="--json" in args,
            command=args[0],
            hint=_HINTS["command_not_available"],
            next_command=schema_command(None, _argv_data_dir(args)),
        )
    if not args[0].startswith("-") and args[0] not in COMMANDS:
        return _emit_unknown_command(args)
    parser = build_parser()
    parse_stderr = io.StringIO()
    try:
        with contextlib.redirect_stderr(parse_stderr):
            ns = parser.parse_args(args)
    except SystemExit as stopped:
        code = stopped.code if isinstance(stopped.code, int) else 2
        if code == 2:
            # Never echo argparse's raw argv fragments: a mistyped flag such
            # as --api-key <secret> must not leak the supposed value to
            # stdout/stderr (or an event stream).
            if _events_requested(args):
                return _emit_argparse_error(args)
            command = args[0] if args and args[0] in COMMANDS else ""
            message = "命令行参数无效或缺失；请检查子命令、必填参数和选项值。"
            hint = "可用 folith schema --json 查看命令和参数说明。"
            next_command = schema_command(command or None, _argv_data_dir(args))
            if "--json" in args or "--jsonl" in args:
                return _emit_error(
                    "invalid_arguments", message, json_mode=True,
                    command=command or None, exit_code=2, hint=hint,
                    next_command=next_command)
            sys.stderr.write(
                f"error[invalid_arguments]: {message}\n"
                f"hint: {hint}\n"
                f"next: {next_command}\n")
            sys.stderr.flush()
            return 2
        captured = parse_stderr.getvalue()
        if captured:
            sys.stderr.write(captured)
            sys.stderr.flush()
        raise
    if not ns.command:
        parser.print_help(sys.stderr)
        return 2
    return _dispatch(ns)
