"""POLARIS Model Context Protocol (MCP) surface. This package owns the one FastMCP
server object (`app.mcp.server.polaris`), the tool groups registered on it
(`app.mcp.tools`), and the in-memory client POLARIS's own agents use to call it
(`app.mcp.client`). Outside apps reach the same server over HTTP.
`controller_client.py` and `controller_orchestrator.py` are separate: they talk to
the extraction controller's own MCP server, not the POLARIS server.
"""
