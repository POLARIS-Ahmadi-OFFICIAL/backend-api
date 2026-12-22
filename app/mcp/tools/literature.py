"""Literature tools for the POLARIS MCP server. This module owns
`literature_get_evidence`, the read-only tool that returns a cited evidence packet
for a query, and `get_evidence`, the plain function behind it. Which retrieval runs
is decided here, in code: POLARIS's own agents (in-memory sessions) get the
auditable controller run, and outside apps (HTTP sessions) get the in-process
search, which never starts a subprocess or writes files.
"""

from __future__ import annotations

import functools
import inspect
import json
from typing import Annotated

import anyio
from mcp.server.fastmcp import Context, FastMCP
from mcp.types import CallToolResult, TextContent, ToolAnnotations
from pydantic import Field

from app.literature import service as literature_service
from app.literature.profiles import load_profile
from app.literature.schemas import EvidencePacket

MAX_LIMIT = 20
MAX_QUERY_CHARS = 4000  # same cap as the REST API
EXTERNAL_SEARCH_WARNING = "in-process search used (no controller run)"
CORPUS_MISSING_WARNING = "literature corpus not available: no readable paper summaries folder"


def _source_unavailable(query: str, profile_id: str, warning: str) -> EvidencePacket:
    # Built through from_service_dict so to_service_dict() keeps every service key.
    empty = {"query": query, "papers": [], "relationships": [], "formatted_context": "", "provenance": {}}
    return EvidencePacket.from_service_dict(empty, profile_id=profile_id, corpus_ok=False, warnings=[warning])


def get_evidence(
    query: str, profile_id: str = "hypothesis_support", limit: int | None = None, *, external: bool
) -> EvidencePacket:
    """Retrieve an evidence packet. `external` is True for callers outside POLARIS."""
    if len(query or "") > MAX_QUERY_CHARS:
        raise ValueError(f"query must be at most {MAX_QUERY_CHARS} characters")
    query = (query or "").strip()
    if not query:
        raise ValueError("query is required")
    profile = load_profile(profile_id)  # UnknownProfileError lists the valid IDs
    limit = max(1, min(limit if limit is not None else profile.limit, MAX_LIMIT))
    svc = literature_service.get_literature_service()
    if not svc.corpus_available():
        return _source_unavailable(query, profile.profile_id, CORPUS_MISSING_WARNING)

    warnings: list[str] = []
    try:
        if external:
            packet = svc.evidence_packet(query, limit=limit)
            packet["formatted_context"] = packet["formatted_context"][:profile.max_chars]
            warnings.append(EXTERNAL_SEARCH_WARNING)
        else:
            packet = svc.write_evidence_packet(query, limit=limit, max_chars=profile.max_chars)
    except Exception as exc:  # noqa: BLE001  any service failure means the source is unavailable
        return _source_unavailable(query, profile.profile_id, repr(exc))
    return EvidencePacket.from_service_dict(packet, profile_id=profile.profile_id, corpus_ok=True, warnings=warnings)


def register(server: FastMCP) -> None:
    """Add the literature tools to `server`."""

    async def literature_get_evidence(
        query: Annotated[str, Field(max_length=MAX_QUERY_CHARS)],
        profile_id: str = "hypothesis_support",
        limit: int | None = None,
        *,
        ctx: Context,
    ) -> Annotated[CallToolResult, EvidencePacket]:
        """Return cited evidence from the POLARIS literature corpus for a query.

        Read-only: this tool searches papers that are already in the corpus. It
        never starts extraction jobs or changes the corpus.

        profile_id names a study profile (retrieval limit and context size);
        limit overrides the profile's paper count and is kept between 1 and 20.

        coverage.status says how well the corpus covers the query:
        - strong: at least one paper or relationship directly matches the full query.
        - weak: only related or partial matches; treat them as background, not proof.
        - none: the corpus was searched and nothing relevant was found.
        - source_unavailable: the corpus could not be read; see warnings. This is not
          evidence of absence.

        When you use a claim, cite its claim ID plus the DOI or paper_slug of its source.
        """
        # HTTP sessions carry the Starlette request; in-memory sessions carry none.
        external = ctx.request_context.request is not None
        packet = await anyio.to_thread.run_sync(
            functools.partial(get_evidence, query, profile_id, limit, external=external)
        )
        # to_service_dict() keeps exactly the keys the service produced.
        data = packet.to_service_dict()
        return CallToolResult(
            content=[TextContent(type="text", text=json.dumps(data, ensure_ascii=False))],
            structuredContent=data,
        )

    server.add_tool(
        literature_get_evidence,
        description=inspect.cleandoc(literature_get_evidence.__doc__ or ""),
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
    )
