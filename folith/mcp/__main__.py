"""``python -m folith.mcp`` entry point for the stdio MCP protocol core."""
from .server import main

raise SystemExit(main())
