"""Stdio MCP server core for both protocol eras.

Both 2026-07-28 (per-request ``_meta`` envelope, no handshake) and the
handshake era (2025-11-25 and earlier) are served over newline-delimited
JSON-RPC on stdin/stdout.  The one tool is a fake ``echo`` used by protocol
tests until the later read-tool slices are wired in.
"""
from __future__ import annotations

import json
import sys
from typing import Any, Dict, Iterable, Mapping, Optional, Union

from . import protocol as p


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

    def __init__(self) -> None:
        self.mode: Optional[str] = None  # "modern" | "legacy"
        self.legacy_version: Optional[str] = None
        self.legacy_initialized = False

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
        except (ValueError, TypeError):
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
        try:
            result = self._handle_request(method, dict(params) if isinstance(params, Mapping) else None)
        except p.ProtocolError as exc:
            return p.error_response(request_id, exc.code, exc.message, exc.data)
        except Exception:
            return p.error_response(request_id, p.INTERNAL_ERROR, "Internal error")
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
            "instructions": "Folith MCP stdio protocol core (fake echo tool).",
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
                "instructions": "Folith MCP stdio protocol core (fake echo tool).",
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

    def _call_tool(self, params: Optional[Dict[str, Any]], *, modern: bool) -> Dict[str, Any]:
        if not isinstance(params, Mapping):
            raise p.ProtocolError(p.INVALID_PARAMS, "Invalid params")
        name = params.get("name")
        if not isinstance(name, str) or not name.strip():
            raise p.ProtocolError(p.INVALID_PARAMS, "Invalid params: missing tool name")
        if name != "echo":
            raise p.ProtocolError(p.INVALID_PARAMS, f"Unknown tool: {name}")
        arguments = params.get("arguments")
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, Mapping):
            raise p.ProtocolError(p.INVALID_PARAMS, "Invalid params: arguments must be an object")
        unknown = sorted(set(arguments) - {"message", "text"})
        if unknown:
            raise p.ProtocolError(
                p.INVALID_PARAMS,
                "Invalid params: unexpected argument(s): " + ", ".join(unknown),
            )
        for key in ("message", "text"):
            if key in arguments and not isinstance(arguments[key], str):
                raise p.ProtocolError(
                    p.INVALID_PARAMS, f"Invalid params: argument {key} must be a string")
        try:
            text = self._execute_tool(name, arguments)
            is_error = False
        except Exception as exc:  # tool execution errors travel as isError results
            text = f"Error executing tool {name}: {exc}"
            is_error = True
        result: Dict[str, Any] = {
            "content": [{"type": "text", "text": text}],
            "isError": is_error,
        }
        if modern:
            result["resultType"] = "complete"
            result["_meta"] = p.server_meta()
        return result

    @staticmethod
    def _execute_tool(name: str, arguments: Mapping[str, Any]) -> str:
        # Deliberate stdout print: the server entry redirects sys.stdout to
        # stderr, so a noisy tool can never corrupt the protocol stream.
        value = arguments.get("message", arguments.get("text", ""))
        value = str(value) if value is not None else ""
        print(f"[folith.mcp] echo tool called with {value!r}", flush=True)
        return value if value else "ok"


# ----------------------------------------------------------------------
# stdio loop
# ----------------------------------------------------------------------
def _write_message(stream: Any, payload: Mapping[str, Any], error_stream: Any) -> None:
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
    try:
        buffer = getattr(stream, "buffer", None)
        if buffer is not None:
            buffer.write(text.encode("utf-8"))
            buffer.flush()
        else:
            stream.write(text)
            stream.flush()
    except (BrokenPipeError, OSError) as exc:
        _stderr_write(error_stream, f"folith.mcp: protocol write failed: {exc}")


def _iter_lines(instream: Any) -> Iterable[Union[str, bytes]]:
    buffer = getattr(instream, "buffer", None)
    if buffer is not None:
        for raw_line in buffer:
            yield raw_line
        return
    for raw_line in instream:
        yield raw_line


def serve(instream: Any = None, outstream: Any = None, errstream: Any = None) -> int:
    """Run the MCP stdio loop until input closes; returns the exit status."""
    input_stream = sys.stdin if instream is None else instream
    error_stream = sys.stderr if errstream is None else errstream
    real_stdout = sys.stdout if outstream is None else outstream
    saved_stdout = sys.stdout
    sys.stdout = error_stream
    server = MCPServer()
    try:
        try:
            for raw_line in _iter_lines(input_stream):
                response = server.handle_line(raw_line)
                if response is not None:
                    _write_message(real_stdout, response, error_stream)
        except (BrokenPipeError, KeyboardInterrupt):
            return 0
    finally:
        sys.stdout = saved_stdout
    return 0


serve_stdio = serve


def main(argv: Optional[Iterable[str]] = None, *,
         instream: Any = None, outstream: Any = None,
         errstream: Any = None) -> int:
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
    return serve(instream=instream, outstream=outstream, errstream=errstream)
