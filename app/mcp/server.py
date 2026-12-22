"""The POLARIS MCP server. This module owns the single FastMCP object, `polaris`,
that every transport shares: POLARIS agents connect to it in memory through
`app.mcp.client`, and the FastAPI app serves it over streamable HTTP. Tool groups
from `app.mcp.tools` are registered here, once, at import time.
"""

from __future__ import annotations

from mcp.server.fastmcp import FastMCP

from app.mcp.tools import literature

# streamable_http_path="/" because the FastAPI app mounts the HTTP app at /mcp.
polaris = FastMCP("polaris", streamable_http_path="/")
literature.register(polaris)
