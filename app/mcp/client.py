"""In-memory client for the POLARIS MCP server. This module owns how POLARIS's own
agents call MCP tools without a network hop: each call opens an in-memory session
to `app.mcp.server.polaris` in a fresh thread with its own event loop, so it works
from synchronous code and from code already running inside an event loop. It also
owns the two failure types callers tell apart: `McpToolError` (the tool ran and
reported an error) and `McpTransportError` (the session or protocol failed).
"""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any

from mcp import types
from mcp.shared.memory import create_connected_server_and_client_session

from app.literature.schemas import EvidencePacket
from app.mcp.server import polaris


class McpTransportError(RuntimeError):
    """The MCP session or protocol failed; the tool may not have run."""


class McpToolError(RuntimeError):
    """The tool ran and returned an error result."""


def _run_in_fresh_thread(coroutine_factory):
    # A new thread has no running loop, so asyncio.run works even when the caller has one.
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="polaris-mcp") as pool:
        return pool.submit(lambda: asyncio.run(coroutine_factory())).result()


def _session(timeout: float):
    return create_connected_server_and_client_session(
        polaris._mcp_server, read_timeout_seconds=timedelta(seconds=timeout)
    )


def _error_text(result: types.CallToolResult) -> str:
    text = " ".join(block.text for block in result.content if isinstance(block, types.TextContent))
    return text or "tool returned an error without a message"


async def _call_tool(tool: str, arguments: dict[str, Any], timeout: float) -> types.CallToolResult:
    try:
        async with _session(timeout) as session:
            return await session.call_tool(tool, arguments)
    except Exception as exc:
        raise McpTransportError(f"MCP call to {tool!r} failed: {exc!r}") from exc


def call_tool_in_memory(tool: str, arguments: dict[str, Any], *, timeout: float = 240.0) -> dict[str, Any]:
    """Call `tool` on the POLARIS server and return its structured result."""
    result = _run_in_fresh_thread(lambda: _call_tool(tool, arguments, timeout))
    if result.isError:
        raise McpToolError(_error_text(result))
    if result.structuredContent is None:
        raise McpTransportError(f"MCP tool {tool!r} returned no structured content")
    return result.structuredContent


def get_evidence_in_memory(
    query: str, *, profile_id: str = "hypothesis_support", limit: int | None = None
) -> EvidencePacket:
    """Call `literature_get_evidence` in memory and return the typed packet."""
    arguments: dict[str, Any] = {"query": query, "profile_id": profile_id}
    if limit is not None:
        arguments["limit"] = limit
    return EvidencePacket.model_validate(call_tool_in_memory("literature_get_evidence", arguments))


async def _list_tools() -> list[types.Tool]:
    try:
        async with _session(30.0) as session:
            return (await session.list_tools()).tools
    except Exception as exc:
        raise McpTransportError(f"MCP list_tools failed: {exc!r}") from exc


def list_tools_in_memory() -> list[types.Tool]:
    """List the tools the POLARIS server offers."""
    return _run_in_fresh_thread(_list_tools)
