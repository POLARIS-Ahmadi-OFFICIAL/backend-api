"""The `literature_get_evidence` MCP tool, called in memory and as a plain function."""
from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path

import pytest

import app.mcp.client as client_module
from app.literature.profiles import load_profile
from app.mcp.client import (
    McpToolError,
    McpTransportError,
    call_tool_in_memory,
    get_evidence_in_memory,
    list_tools_in_memory,
)
from app.mcp.tools.literature import get_evidence

STRONG_QUERY = "MAPbI3 humidity stability"
WEAK_QUERY = "FAPbI3 annealing ligand passivation"
NO_MATCH_QUERY = "zzqx unrelated borophene"
MANY_MATCHES_QUERY = "humidity encapsulation"


def _files_under(root: Path) -> set[Path]:
    return {path for path in root.rglob("*") if path.is_file()}


def test_tool_is_discoverable():
    tools = {tool.name: tool for tool in list_tools_in_memory()}
    assert "literature_get_evidence" in tools
    description = tools["literature_get_evidence"].description
    assert "read-only" in description.lower()
    assert "claim ID plus the DOI or paper_slug" in description
    assert tools["literature_get_evidence"].annotations.readOnlyHint is True
    for status in ("strong", "weak", "none", "source_unavailable"):
        assert status in description


def test_internal_parity_with_write_evidence_packet(svc):
    direct = svc.write_evidence_packet(STRONG_QUERY, limit=5, max_chars=3000)
    via = get_evidence_in_memory(STRONG_QUERY).to_service_dict()
    assert direct["claims"], "fixture should produce claims"
    for key in ("papers", "relationships", "claims", "formatted_context"):
        assert via[key] == direct[key]
    assert via["provenance"]["claim_ids"] == direct["provenance"]["claim_ids"]


def test_external_path_is_superset_of_evidence_packet(svc, tmp_path, monkeypatch):
    def no_subprocess(*args, **kwargs):
        raise AssertionError("external calls must not start a subprocess")

    monkeypatch.setattr(subprocess, "run", no_subprocess)
    monkeypatch.setattr(subprocess, "Popen", no_subprocess)
    max_chars = load_profile("hypothesis_support").max_chars

    direct = svc.evidence_packet(STRONG_QUERY, limit=5)
    files_before = _files_under(tmp_path)
    via = get_evidence(STRONG_QUERY, "hypothesis_support", None, external=True).to_service_dict()

    direct["formatted_context"] = direct["formatted_context"][:max_chars]
    for key, value in direct.items():
        assert via[key] == value, key
    assert direct["papers"][0]["matched_query_terms"]  # extra ranking fields survive the schema
    assert via["coverage"]["status"] == "strong"
    assert "in-process search used (no controller run)" in via["warnings"]
    assert _files_under(tmp_path) == files_before  # nothing written


def test_coverage_cases(svc, tmp_path, monkeypatch):
    assert get_evidence_in_memory(STRONG_QUERY).coverage.status == "strong"
    assert get_evidence_in_memory(NO_MATCH_QUERY).coverage.status == "none"

    # A query that matches only part of a paper is "weak". With the controller
    # missing, the fallback reason reaches the caller as a warning.
    monkeypatch.setattr(svc.config, "controller", str(tmp_path / "missing_controller.py"))
    weak = get_evidence_in_memory(WEAK_QUERY)
    assert weak.coverage.status == "weak"
    assert [paper.paper_slug for paper in weak.papers] == ["p2"]
    assert any("controller not found" in warning for warning in weak.warnings)

    # Point work_dir at a missing folder:
    monkeypatch.setattr(svc.config, "work_dir", str(tmp_path / "missing"))
    unavailable = get_evidence_in_memory("MAPbI3")
    assert unavailable.coverage.status == "source_unavailable"
    assert unavailable.papers == [] and unavailable.warnings
    assert unavailable.to_service_dict()["relationships"] == []


def test_service_error_is_source_unavailable(svc, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("index corrupt")

    monkeypatch.setattr(svc, "write_evidence_packet", boom)
    packet = get_evidence_in_memory(STRONG_QUERY)
    assert packet.coverage.status == "source_unavailable"
    assert "RuntimeError('index corrupt')" in packet.warnings
    assert packet.to_service_dict()["formatted_context"] == ""


def test_every_claim_cites_a_packet_source(svc):
    p = get_evidence_in_memory(STRONG_QUERY)
    sources = {x.doi or x.paper_slug for x in p.papers} | {r.get("paper_id") for r in p.relationships}
    assert p.claims
    assert all(c.source_id in sources for c in p.claims)
    assert {c.source_id for c in p.claims} == {"10.1000/p1", "p1"}  # a DOI and a slug


def test_unknown_profile_is_tool_error(svc):
    with pytest.raises(McpToolError, match="hypothesis_support"):
        call_tool_in_memory("literature_get_evidence", {"query": "x", "profile_id": "nope"})


def test_blank_query_is_tool_error(svc):
    with pytest.raises(McpToolError, match="query is required"):
        call_tool_in_memory("literature_get_evidence", {"query": "   "})


def test_session_failure_is_transport_error(svc, monkeypatch):
    def broken_session(*args, **kwargs):
        raise ConnectionError("stream closed")

    monkeypatch.setattr(client_module, "create_connected_server_and_client_session", broken_session)
    with pytest.raises(McpTransportError, match="stream closed"):
        get_evidence_in_memory(STRONG_QUERY)


@pytest.mark.parametrize("given,used", [(0, 1), (-3, 1), (100, 20), (2, 2), (None, 5)])
def test_limit_is_clamped(svc, monkeypatch, given, used):
    seen = []
    real = svc.write_evidence_packet

    def spy(query, limit, max_chars):
        seen.append(limit)
        return real(query, limit=limit, max_chars=max_chars)

    monkeypatch.setattr(svc, "write_evidence_packet", spy)
    arguments = {"query": STRONG_QUERY} if given is None else {"query": STRONG_QUERY, "limit": given}
    call_tool_in_memory("literature_get_evidence", arguments)
    assert seen == [used]


def test_wide_profile_returns_at_least_as_many(svc):
    baseline = get_evidence_in_memory(MANY_MATCHES_QUERY)
    wide = get_evidence_in_memory(MANY_MATCHES_QUERY, profile_id="hypothesis_support_wide")
    assert len(baseline.papers) == load_profile("hypothesis_support").limit
    assert len(wide.papers) > len(baseline.papers)
    assert {p.paper_slug for p in baseline.papers} <= {p.paper_slug for p in wide.papers}
    assert wide.profile_id == "hypothesis_support_wide"


def test_works_inside_running_event_loop(svc):
    async def inner():
        return get_evidence_in_memory(STRONG_QUERY)

    assert asyncio.run(inner()).query == STRONG_QUERY


def test_query_length_cap(svc):
    schema = {tool.name: tool for tool in list_tools_in_memory()}["literature_get_evidence"].inputSchema
    assert schema["properties"]["query"]["maxLength"] == 4000
    assert get_evidence_in_memory("q" * 4000).coverage.status == "none"
    with pytest.raises(McpToolError):
        get_evidence_in_memory("q" * 4001)
    with pytest.raises(ValueError, match="at most 4000 characters"):
        get_evidence("q" * 4001, external=True)
