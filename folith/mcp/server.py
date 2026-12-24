"""Stdio MCP server core for both protocol eras.

Both 2026-07-28 (per-request ``_meta`` envelope, no handshake) and the
handshake era (2025-11-25 and earlier) are served over newline-delimited
JSON-RPC on stdin/stdout.  The service registration point below wraps every
registered tool call in ``access.guarded_tool_call``; tool handlers themselves
never write to the protocol stream or stderr.
"""
from __future__ import annotations

import json
import io
import os
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, Iterable, Mapping, Optional, Union

from . import call_log
from . import protocol as p
from . import tools_export
from . import tools_read
from . import tools_suggest
from folith.job_ids import is_valid_job_id

MAX_MESSAGE_BYTES = 16 * 1024 * 1024
_INSTRUCTIONS = (
    "Folith MCP stdio Agent access service. Access is off by default; "
    "available capabilities depend on settings."
)
MAX_LINE_BYTES = MAX_MESSAGE_BYTES
_READ_CHUNK = 64 * 1024


class _LineTooLong:
    """Sentinel yielded for one input line that exceeded the size limit."""


LINE_TOO_LONG = _LineTooLong()


class _ToolErrorResult(Exception):
    """An already-formatted tool error that must travel as ``isError``."""

    def __init__(self, text: str) -> None:
        super().__init__(text)
        self.text = str(text)


class _DeferredResult:
    """A slow tool result still running in the worker pool."""

    def __init__(self, future) -> None:
        self.future = future


class _PendingResponse:
    """A protocol response whose tool work is running in a worker thread."""

    def __init__(self, request_id: Any, future) -> None:
        self.request_id = request_id
        self.future = future


_ALL_TOOLS = (*tools_read.READ_TOOLS, *tools_export.EXPORT_TOOLS,
              *tools_suggest.SUGGEST_TOOLS)
_TOOL_REGISTRY = {tool.name: tool for tool in _ALL_TOOLS}


def _valid_request_id(value: Any) -> bool:
    return isinstance(value, (str, int)) and not isinstance(value, bool)


def _stderr_write(stream: Any, text: str) -> None:
    try:
        stream.write(text)
        if not text.endswith("\n"):
            stream.write("\n")
        stream.flush()
    except Exception:
        pass


class MCPServer:
    """Stateful stdio connection: one era is chosen by the opening request."""

    def __init__(self, data_dir: Union[str, Path, None] = None) -> None:
        self.mode: Optional[str] = None  # "modern" | "legacy"
        self.legacy_version: Optional[str] = None
        self.legacy_initialized = False
        self.data_dir = str(data_dir) if data_dir is not None else None
        self.client_info: tuple[str, str] = ("", "")
        self.errstream: Any = None
        self.executor: Any = None

    # ------------------------------------------------------------------
    # Wire handling
    # ------------------------------------------------------------------
    def handle_line(self, raw_line: Union[str, bytes]) -> Optional[Dict[str, Any]]:
        """Decode and handle one input line, returning the response or None."""
        if isinstance(raw_line, bytes):
            try:
                line = raw_line.decode("utf-8")
            except UnicodeDecodeError:
                return p.error_response(None, p.PARSE_ERROR, "Parse error")
        else:
            line = str(raw_line)
        line = line.strip()
        if not line:
            return None
        try:
            message = json.loads(line)
        except (ValueError, TypeError, RecursionError, MemoryError):
            return p.error_response(None, p.PARSE_ERROR, "Parse error")
        if not isinstance(message, Mapping):
            return p.error_response(None, p.INVALID_REQUEST, "Invalid Request")
        return self.handle_message(message)

    def handle_message(self, message: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
        if message.get("jsonrpc") != "2.0":
            return p.error_response(self._response_id(message), p.INVALID_REQUEST, "Invalid Request")
        method = message.get("method")
        if not isinstance(method, str) or not method:
            return p.error_response(self._response_id(message), p.INVALID_REQUEST, "Invalid Request")
        has_id = "id" in message
        request_id = message.get("id")
        if has_id and not _valid_request_id(request_id):
            return p.error_response(None, p.INVALID_REQUEST, "Invalid Request")
        params = message.get("params")
        if params is not None and not isinstance(params, Mapping):
            if not has_id:
                return None
            return p.error_response(request_id, p.INVALID_PARAMS, "Invalid params")
        if not has_id:
            self._handle_notification(method, params)
            return None
        info = call_log.client_info_from_message(message)
        if info[0] or info[1]:
            self.client_info = info
        try:
            result = self._handle_request(method, dict(params) if isinstance(params, Mapping) else None)
        except p.ProtocolError as exc:
            return p.error_response(request_id, exc.code, exc.message, exc.data)
        except Exception:
            return p.error_response(request_id, p.INTERNAL_ERROR, "Internal error")
        if isinstance(result, _DeferredResult):
            return _PendingResponse(request_id, result.future)
        return p.result_response(request_id, result)

    @staticmethod
    def _response_id(message: Mapping[str, Any]) -> Any:
        request_id = message.get("id")
        return request_id if _valid_request_id(request_id) else None

    # ------------------------------------------------------------------
    # Requests / notifications
    # ------------------------------------------------------------------
    def _handle_request(self, method: str, params: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        if method == "initialize":
            if self.mode == "modern":
                requested = None
                if isinstance(params, Mapping):
                    version = params.get("protocolVersion")
                    if isinstance(version, str):
                        requested = version
                data: Dict[str, Any] = {"supported": list(p.MODERN_PROTOCOL_VERSIONS)}
                if requested is not None:
                    data["requested"] = requested
                raise p.ProtocolError(
                    p.UNSUPPORTED_PROTOCOL_VERSION,
                    "Unsupported protocol version",
                    data,
                )
            return self._initialize(params)

        if self.mode == "modern":
            return self._modern_request(method, params)
        if self.mode == "legacy":
            if p.has_modern_envelope(params):
                raise p.ProtocolError(
                    p.INVALID_REQUEST,
                    "this connection serves the handshake protocol era; "
                    "requests carrying the 2026-07-28 envelope are not accepted on it",
                )
            return self._legacy_request(method, params)

        # First request on the connection chooses the era.
        if p.has_modern_envelope(params):
            # Validate before locking the connection into modern mode: a bad
            # envelope/unsupported version must not poison later legacy
            # initialize requests (#485 rework item 4).
            p.validate_modern_envelope(params)
            self.mode = "modern"
            return self._modern_request(method, params)
        if method == "ping":
            return {}
        if method == "server/discover":
            p.validate_modern_envelope(params)
        if method not in ("tools/list", "tools/call"):
            raise p.ProtocolError(p.METHOD_NOT_FOUND, "Method not found")
        raise p.ProtocolError(
            p.INVALID_PARAMS,
            "Received request before initialization was complete",
            "",
        )

    def _initialize(self, params: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        if not isinstance(params, Mapping):
            raise p.ProtocolError(p.INVALID_PARAMS, "Invalid params")
        requested = params.get("protocolVersion")
        if not isinstance(requested, str) or not requested:
            raise p.ProtocolError(
                p.INVALID_PARAMS, "initialize requires a protocolVersion string")
        capabilities = params.get("capabilities", {})
        client_info = params.get("clientInfo", {})
        if not isinstance(capabilities, Mapping):
            raise p.ProtocolError(
                p.INVALID_PARAMS, "initialize capabilities must be an object")
        if not isinstance(client_info, Mapping):
            raise p.ProtocolError(
                p.INVALID_PARAMS, "initialize clientInfo must be an object")
        negotiated = p.negotiate_legacy_version(requested)
        self.mode = "legacy"
        self.legacy_version = negotiated
        self.legacy_initialized = False
        return {
            "protocolVersion": negotiated,
            "capabilities": {"tools": {}},
            "serverInfo": p.server_info(),
            "instructions": _INSTRUCTIONS,
        }

    def _legacy_request(self, method: str, params: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        if method == "ping":
            return {}
        if method == "initialize":
            return self._initialize(params)
        if method == "tools/list":
            self._validate_list_params(params)
            return {"tools": p.tool_definitions()}
        if method == "tools/call":
            return self._call_tool(params, modern=False)
        raise p.ProtocolError(p.METHOD_NOT_FOUND, "Method not found")

    def _modern_request(self, method: str, params: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        p.validate_modern_envelope(params)
        if method == "server/discover":
            return {
                "resultType": "complete",
                "supportedVersions": list(p.MODERN_PROTOCOL_VERSIONS),
                "capabilities": {"tools": {}},
                "_meta": p.server_meta(),
                "instructions": _INSTRUCTIONS,
                "ttlMs": p.DISCOVER_TTL_MS,
                "cacheScope": p.CACHE_SCOPE,
            }
        if method == "tools/list":
            self._validate_list_params(params)
            return {
                "resultType": "complete",
                "tools": p.tool_definitions(),
                "_meta": p.server_meta(),
                "ttlMs": p.TOOLS_LIST_TTL_MS,
                "cacheScope": p.CACHE_SCOPE,
            }
        if method == "tools/call":
            return self._call_tool(params, modern=True)
        raise p.ProtocolError(p.METHOD_NOT_FOUND, "Method not found")

    def _handle_notification(self, method: str, params: Any) -> None:
        # Notifications never receive a response.  Malformed/unknown ones are
        # ignored, matching the cancellation and notification contracts.
        if method == "notifications/initialized":
            if self.mode == "legacy":
                self.legacy_initialized = True
            return
        if method == "notifications/cancelled":
            return

    # ------------------------------------------------------------------
    # Tools
    # ------------------------------------------------------------------
    @staticmethod
    def _validate_list_params(params: Optional[Dict[str, Any]]) -> None:
        if params is None:
            return
        if not isinstance(params, Mapping):
            raise p.ProtocolError(p.INVALID_PARAMS, "Invalid params")
        if "cursor" in params:
            cursor = params.get("cursor")
            if cursor is not None and not isinstance(cursor, str):
                raise p.ProtocolError(p.INVALID_PARAMS, "Invalid params: cursor must be a string")

    def _call_tool_result(self, name: str, arguments: Mapping[str, Any],
                          modern: bool) -> Dict[str, Any]:
        try:
            text = self._execute_tool(name, arguments)
            is_error = False
        except _ToolErrorResult as exc:
            text = exc.text
            is_error = True
        except Exception as exc:  # tool execution errors travel as isError results
            text = f"Error executing tool {name}: {type(exc).__name__}"
            is_error = True
        result: Dict[str, Any] = {
            "content": [{"type": "text", "text": text}],
            "isError": is_error,
        }
        if modern:
            result["resultType"] = "complete"
            result["_meta"] = p.server_meta()
        return result

    def _call_tool(self, params: Optional[Dict[str, Any]], *,
                   modern: bool) -> Any:
        if not isinstance(params, Mapping):
            raise p.ProtocolError(p.INVALID_PARAMS, "Invalid params")
        name = params.get("name")
        if not isinstance(name, str) or not name.strip():
            raise p.ProtocolError(p.INVALID_PARAMS, "Invalid params: missing tool name")
        if name not in _TOOL_REGISTRY:
            raise p.ProtocolError(p.INVALID_PARAMS, f"Unknown tool: {name}")
        arguments = params.get("arguments")
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, Mapping):
            raise p.ProtocolError(p.INVALID_PARAMS, "Invalid params: arguments must be an object")
        tool = _TOOL_REGISTRY[name]
        if self.executor is not None and getattr(tool, "slow", False):
            future = self.executor.submit(
                self._call_tool_result, name, dict(arguments), modern)
            return _DeferredResult(future)
        return self._call_tool_result(name, arguments, modern)

    def _data_directory(self) -> Path:
        if self.data_dir:
            return Path(self.data_dir).expanduser()
        from folith.application.inspection import resolve_data_dir  # noqa: PLC0415

        # Same directory as the CLI; raises instead of guessing another one.
        return resolve_data_dir(self.data_dir)

    @staticmethod
    def _tool_target(tool: Any,
                     arguments: Mapping[str, Any]) -> tuple[Optional[str], Optional[str]]:
        if tool.access_kind == "task":
            raw = arguments.get("task_id")
            if not isinstance(raw, str) or not raw.strip():
                raw = arguments.get("job_id")
            if isinstance(raw, str):
                return None, raw.strip()
            return None, None
        if tool.access_kind in ("project_optional", "project"):
            raw = arguments.get("project_id")
            if not isinstance(raw, str) or not raw.strip():
                raw = arguments.get("project")
            if isinstance(raw, str) and raw.strip():
                return raw.strip(), None
        return None, None

    def _execute_tool(self, name: str, arguments: Mapping[str, Any]) -> str:
        tool = _TOOL_REGISTRY[name]
        project_id, task_id = self._tool_target(tool, arguments)
        if task_id is not None and not is_valid_job_id(task_id):
            raise _ToolErrorResult(json.dumps(
                {"ok": False, "error": {
                    "code": "job_not_found",
                    "message": "任务不存在或任务 ID 无效。"}},
                ensure_ascii=False, separators=(",", ":")))
        from . import access  # noqa: PLC0415

        try:
            base = self._data_directory()
        except Exception as exc:  # noqa: BLE001 - no data directory, closed access
            raise _ToolErrorResult(json.dumps(
                {"ok": False, "error": {"code": access.ERROR_DISABLED,
                                        "message": access._DISABLED_MESSAGE}},
                ensure_ascii=False, separators=(",", ":"))) from exc
        client_name, client_version = self.client_info

        def handler(grant: Any) -> Dict[str, Any]:
            allowed: tuple[str, ...] = ()
            if tool.needs_visible_projects:
                if grant.project_id:
                    allowed = (str(grant.project_id),)
                else:
                    allowed = tuple(access.visible_project_ids(base))
            if getattr(tool, "needs_grant", False):
                return tool.handler(base, dict(arguments), allowed,
                                    str(grant.project_id or ""), grant)
            return tool.handler(base, dict(arguments), allowed,
                                str(grant.project_id or ""))

        outcome = call_log.logged_guarded_tool_call(
            base, handler, tool=name, project_id=project_id, task_id=task_id,
            client={"name": client_name, "version": client_version},
            require_export=bool(getattr(tool, "require_export", False)),
            require_suggestions=bool(getattr(tool, "require_suggestions", False)),
            errstream=self.errstream)
        if outcome.get("ok"):
            return json.dumps(outcome.get("result"), ensure_ascii=False,
                              separators=(",", ":"))
        error_payload = {"ok": False, "error": outcome.get("error")}
        raise _ToolErrorResult(json.dumps(
            error_payload, ensure_ascii=False, separators=(",", ":")))


# ----------------------------------------------------------------------
# stdio loop
# ----------------------------------------------------------------------
def _serialize_message(payload: Mapping[str, Any], *, ascii_only: bool) -> tuple[str, bytes]:
    text = json.dumps(payload, ensure_ascii=ascii_only, separators=(",", ":")) + "\n"
    encoding = "ascii" if ascii_only else "utf-8"
    return text, text.encode(encoding)


def _write_all_bytes(stream: Any, data: bytes) -> bool:
    """Write *data* until every byte is accepted by a raw/binary stream.

    Raw streams may return ``None`` (would block) or a partial byte count; both
    must continue instead of silently truncating a protocol line.
    """
    view = memoryview(data)
    offset = 0
    total = len(view)
    native_raw = isinstance(stream, (io.RawIOBase, io.BufferedIOBase))
    while offset < total:
        chunk = view[offset:] if native_raw else bytes(view[offset:])
        try:
            written = stream.write(chunk)
        except TypeError:
            written = stream.write(bytes(view[offset:]))
        if written is None:
            continue
        count = int(written)
        if count <= 0:
            return False
        offset += count
    return True


def _write_all_text(stream: Any, text: str) -> bool:
    offset = 0
    total = len(text)
    while offset < total:
        written = stream.write(text[offset:])
        if written is None:
            continue
        count = int(written)
        if count <= 0:
            return False
        offset += count
    return True


def _write_message(stream: Any, payload: Mapping[str, Any],
                   error_stream: Any = None) -> bool:
    """Write one protocol line; return False when the peer closed the pipe."""
    try:
        text, data = _serialize_message(payload, ascii_only=False)
    except (UnicodeEncodeError, UnicodeError):
        # Lone surrogate request ids/arguments cannot be encoded as UTF-8;
        # JSON escaping keeps the connection alive and valid.
        try:
            text, data = _serialize_message(payload, ascii_only=True)
        except (ValueError, TypeError, RecursionError, UnicodeError):
            fallback = p.error_response(
                None, p.INTERNAL_ERROR, "Internal error")
            text, data = _serialize_message(fallback, ascii_only=True)
    except (ValueError, TypeError, RecursionError):
        fallback = p.error_response(None, p.INTERNAL_ERROR, "Internal error")
        text, data = _serialize_message(fallback, ascii_only=True)
    try:
        buffer = getattr(stream, "buffer", None)
        if buffer is not None:
            if not _write_all_bytes(buffer, data):
                return False
            buffer.flush()
        elif isinstance(stream, io.TextIOBase):
            try:
                if not _write_all_text(stream, text):
                    return False
            except UnicodeEncodeError:
                text, _data = _serialize_message(payload, ascii_only=True)
                if not _write_all_text(stream, text):
                    return False
            stream.flush()
        else:
            try:
                if not _write_all_bytes(stream, data):
                    return False
            except TypeError:
                try:
                    if not _write_all_text(stream, text):
                        return False
                except UnicodeEncodeError:
                    text, _data = _serialize_message(payload, ascii_only=True)
                    if not _write_all_text(stream, text):
                        return False
            stream.flush()
        return True
    except (BrokenPipeError, OSError, ValueError):
        # A closed reader means the session is over; exit cleanly with no
        # traceback or diagnostic written to stderr (#485 rework item 3).
        return False


def _too_long(raw_line: Union[str, bytes]) -> bool:
    if isinstance(raw_line, bytes):
        return len(raw_line) > MAX_MESSAGE_BYTES
    return len(raw_line) > MAX_MESSAGE_BYTES


def _discard_line(source: Any, binary: bool) -> None:
    """Discard the remainder of an oversized line without buffering it."""
    readline = getattr(source, "readline", None)
    if not callable(readline):
        return
    while True:
        try:
            chunk = readline(_READ_CHUNK)
        except TypeError:
            return
        if not chunk:
            return
        if (binary and chunk.endswith(b"\n")) or (
                not binary and chunk.endswith("\n")):
            return


def _iter_lines(instream: Any, *, limit: int = MAX_MESSAGE_BYTES) -> Iterable[Union[str, bytes, _LineTooLong]]:
    buffer = getattr(instream, "buffer", None)
    source = buffer if buffer is not None else instream
    readline = getattr(source, "readline", None)
    if not callable(readline):
        for raw_line in source:
            if _too_long(raw_line):
                yield LINE_TOO_LONG
                continue
            yield raw_line
        return
    while True:
        try:
            raw_line = readline(limit + 1)
        except TypeError:
            raw_line = readline()
        if raw_line in (b"", ""):
            return
        binary = isinstance(raw_line, bytes)
        if (binary and len(raw_line) > limit) or (
                not binary and len(raw_line) > limit):
            # If readline hit the cap before the newline, drain the rest of
            # that one line so memory stays bounded and the next message works.
            if not ((binary and raw_line.endswith(b"\n"))
                    or (not binary and raw_line.endswith("\n"))):
                _discard_line(source, binary)
            yield LINE_TOO_LONG
            continue
        yield raw_line


def serve(instream: Any = None, outstream: Any = None, errstream: Any = None,
          data_dir: Union[str, Path, None] = None) -> int:
    """Run the MCP stdio loop until input closes; returns the exit status."""
    input_stream = sys.stdin if instream is None else instream
    error_stream = sys.stderr if errstream is None else errstream
    real_stdout = sys.stdout if outstream is None else outstream
    saved_stdout = sys.stdout
    sys.stdout = error_stream
    server = MCPServer(data_dir=data_dir)
    server.errstream = error_stream
    output_lock = threading.Lock()
    executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="mcp-tool")
    server.executor = executor

    def send(payload: Mapping[str, Any]) -> bool:
        with output_lock:
            return _write_message(real_stdout, payload, error_stream)

    def complete(future, request_id: Any) -> None:
        try:
            result = future.result()
            response = p.result_response(request_id, result)
        except Exception:  # noqa: BLE001 - worker failure becomes JSON-RPC error
            response = p.error_response(
                request_id, p.INTERNAL_ERROR, "Internal error")
        send(response)

    try:
        try:
            for raw_line in _iter_lines(input_stream):
                if isinstance(raw_line, _LineTooLong):
                    response = p.error_response(
                        None, p.PARSE_ERROR, "Parse error: message too long")
                else:
                    response = server.handle_line(raw_line)
                if isinstance(response, _PendingResponse):
                    request_id = response.request_id
                    response.future.add_done_callback(
                        lambda fut, rid=request_id: complete(fut, rid))
                    continue
                if response is not None:
                    if not send(response):
                        break
        except (BrokenPipeError, KeyboardInterrupt):
            pass
    finally:
        # On EOF (or a closed output pipe) finish in-flight workers before
        # exiting: a slow export must never be abandoned half-written.
        server.executor = None
        executor.shutdown(wait=True)
        sys.stdout = saved_stdout
    return 0


serve_stdio = serve


def _serve_real_stdio(errstream: Any = None,
                      data_dir: Union[str, Path, None] = None) -> int:
    """Run with fd 1/0 redirected for child-process isolation (#485 rework 2)."""
    saved_in = os.dup(0)
    saved_out = os.dup(1)
    if os.name != "nt" and hasattr(os, "set_blocking"):
        # A non-blocking stdout socket used to truncate large replies at the
        # first partial write; the protocol stream must block until flushed.
        os.set_blocking(saved_out, True)
    if os.name == "nt":  # keep the protocol stream binary (no CRLF conversion)
        try:
            import msvcrt  # noqa: PLC0415
            msvcrt.setmode(saved_in, os.O_BINARY)
            msvcrt.setmode(saved_out, os.O_BINARY)
        except Exception:  # noqa: BLE001 - best effort on unusual Windows hosts
            pass
    # Keep the real protocol stdout only in the private duplicate; anything a
    # tool/subprocess writes to fd 1 (or Python sys.stdout) goes to stderr.
    os.dup2(2, 1)
    devnull = os.open(os.devnull, os.O_RDONLY)
    try:
        os.dup2(devnull, 0)
    finally:
        os.close(devnull)
    input_stream = os.fdopen(saved_in, "rb")
    output_stream = os.fdopen(saved_out, "wb", buffering=0)
    return serve(instream=input_stream, outstream=output_stream,
                 errstream=sys.stderr if errstream is None else errstream,
                 data_dir=data_dir)


def main(argv: Optional[Iterable[str]] = None, *,
         instream: Any = None, outstream: Any = None,
         errstream: Any = None,
         data_dir: Union[str, Path, None] = None) -> int:
    """Entry point for ``python -m folith.mcp [serve]``."""
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] == "serve":
        args = args[1:]
    if args:
        if args[0] in ("-h", "--help"):
            _stderr_write(sys.stderr, "usage: python -m folith.mcp [serve]")
            return 0
        _stderr_write(sys.stderr, "usage: python -m folith.mcp [serve]")
        return 2
    if instream is None and outstream is None:
        return _serve_real_stdio(errstream, data_dir=data_dir)
    return serve(instream=instream, outstream=outstream, errstream=errstream,
                 data_dir=data_dir)
