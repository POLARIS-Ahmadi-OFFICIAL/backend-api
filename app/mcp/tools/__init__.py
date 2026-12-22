"""MCP tool groups for the POLARIS server. Each submodule owns one group of
related tools and exposes `register(server)`, which adds its tools to a FastMCP
server; `app.mcp.server` calls every group's `register` once.
"""
