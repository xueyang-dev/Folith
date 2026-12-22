"""Folith MCP stdio protocol core.

Only the protocol layer lives here for now; later slices add tools, access
policy, call logging, and CLI registration.
"""
from .protocol import PROTOCOL_VERSION
from .server import MCPServer, main, serve, serve_stdio

__all__ = ["MCPServer", "PROTOCOL_VERSION", "main", "serve", "serve_stdio"]
