"""MCP protocol constants, envelopes, and the mock tool definition.

The module is deliberately standard-library only: it must import in a process
without Qt, without the product core, and without the optional official SDK.
"""
from __future__ import annotations

from copy import deepcopy
from typing import Any, Dict, Mapping, Tuple

PROTOCOL_VERSION = "2026-07-28"
MODERN_PROTOCOL_VERSIONS: Tuple[str, ...] = ("2026-07-28",)
HANDSHAKE_PROTOCOL_VERSIONS: Tuple[str, ...] = (
    "2024-11-05",
    "2025-03-26",
    "2025-06-18",
    "2025-11-25",
)
LATEST_HANDSHAKE_VERSION = HANDSHAKE_PROTOCOL_VERSIONS[-1]

META_PREFIX = "io.modelcontextprotocol/"
META_PROTOCOL_VERSION = META_PREFIX + "protocolVersion"
META_CLIENT_INFO = META_PREFIX + "clientInfo"
META_CLIENT_CAPABILITIES = META_PREFIX + "clientCapabilities"
META_SERVER_INFO = META_PREFIX + "serverInfo"

SERVER_NAME = "Folith"
DISCOVER_TTL_MS = 3_600_000
TOOLS_LIST_TTL_MS = 300_000
CACHE_SCOPE = "private"

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603
UNSUPPORTED_PROTOCOL_VERSION = -32022

MISSING_ENVELOPE_MESSAGE = (
    "params._meta must be an object carrying the required "
    f"{META_PROTOCOL_VERSION!r} and {META_CLIENT_CAPABILITIES!r} envelope keys"
)

ECHO_TOOL: Dict[str, Any] = {
    "name": "echo",
    "title": "Echo",
    "description": (
        "Fake echo tool used by the MCP protocol core. Prints a diagnostic "
        "line and returns the supplied message."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "message": {
                "type": "string",
                "description": "Text to echo back.",
            },
            "text": {
                "type": "string",
                "description": "Alias for message.",
            },
        },
        "additionalProperties": False,
    },
}
TOOLS: Tuple[Dict[str, Any], ...] = (ECHO_TOOL,)


class ProtocolError(Exception):
    """A JSON-RPC error that should be written as a wire error response."""

    def __init__(self, code: int, message: str, data: Any = None) -> None:
        super().__init__(message)
        self.code = int(code)
        self.message = str(message)
        self.data = data


def server_version() -> str:
    """Version reported in serverInfo; never imports Qt or core."""
    try:
        from folith.desktop.paths import app_version

        value = str(app_version() or "").strip()
        if value:
            return value
    except Exception:
        pass
    return "unknown"


def server_info() -> Dict[str, str]:
    return {"name": SERVER_NAME, "version": server_version()}


def server_meta() -> Dict[str, Any]:
    return {META_SERVER_INFO: server_info()}


def tool_definitions() -> list[Dict[str, Any]]:
    """Return tool definitions in the fixed, deterministic list order."""
    return [deepcopy(tool) for tool in TOOLS]


def has_modern_envelope(params: Any) -> bool:
    if not isinstance(params, Mapping):
        return False
    meta = params.get("_meta")
    return isinstance(meta, Mapping) and META_PROTOCOL_VERSION in meta


def validate_modern_envelope(params: Any) -> Dict[str, Any]:
    """Validate a 2026-07-28 per-request envelope and return its metadata."""
    if not isinstance(params, Mapping):
        raise ProtocolError(INVALID_PARAMS, MISSING_ENVELOPE_MESSAGE)
    meta = params.get("_meta")
    if not isinstance(meta, Mapping):
        raise ProtocolError(INVALID_PARAMS, MISSING_ENVELOPE_MESSAGE)
    missing = [
        key for key in (META_PROTOCOL_VERSION, META_CLIENT_CAPABILITIES)
        if key not in meta
    ]
    if missing:
        raise ProtocolError(
            INVALID_PARAMS,
            "params._meta is missing the required envelope key(s): " + ", ".join(missing),
        )
    version = meta.get(META_PROTOCOL_VERSION)
    capabilities = meta.get(META_CLIENT_CAPABILITIES)
    if not isinstance(version, str):
        raise ProtocolError(
            INVALID_PARAMS, "the protocol-version envelope value must be a string")
    if not isinstance(capabilities, Mapping):
        raise ProtocolError(
            INVALID_PARAMS,
            f"params._meta[{META_CLIENT_CAPABILITIES!r}] must be an object",
        )
    if version not in MODERN_PROTOCOL_VERSIONS:
        raise ProtocolError(
            UNSUPPORTED_PROTOCOL_VERSION,
            "Unsupported protocol version",
            {
                "supported": list(MODERN_PROTOCOL_VERSIONS),
                "requested": version,
            },
        )
    return dict(meta)


def negotiate_legacy_version(requested: Any) -> str:
    """Pick the handshake-era version for an initialize request."""
    if isinstance(requested, str) and requested in HANDSHAKE_PROTOCOL_VERSIONS:
        return requested
    return LATEST_HANDSHAKE_VERSION


def error_response(request_id: Any, code: int, message: str,
                   data: Any = None) -> Dict[str, Any]:
    error: Dict[str, Any] = {"code": int(code), "message": str(message)}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": request_id, "error": error}


def result_response(request_id: Any, result: Dict[str, Any]) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "result": result}
