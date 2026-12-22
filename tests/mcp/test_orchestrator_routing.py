"""The orchestrator's `evidence_packet` action goes through the POLARIS MCP tool."""
from __future__ import annotations

import logging
import os
import subprocess
import sys
from pathlib import Path

from app.literature.schemas import EvidencePacket
from app.mcp.client import McpToolError, McpTransportError
from app.tools.agent_contract import AgentResult, AgentTask
from app.tools.polaris_orchestrator import PolarisOrchestrator

MCP_CALL = "app.tools.polaris_orchestrator.get_evidence_in_memory"


def _evidence_task(**payload):
    return AgentTask("literature_agent", "evidence_packet", {"query": "q", "limit": 4, **payload})


def _direct_calls(svc, monkeypatch):
    calls = []

    def write_evidence_packet(query, limit=5, max_chars=16000):
        calls.append((query, limit, max_chars))
        return {"query": query, "papers": [], "relationships": [], "formatted_context": "direct", "provenance": {}}

    monkeypatch.setattr(svc, "write_evidence_packet", write_evidence_packet)
    return calls


def _raising(error):
    def call(query, **kwargs):
        raise error

    return call


def test_evidence_dispatch_goes_through_mcp(svc, monkeypatch):
    calls = []
    monkeypatch.setattr(
        MCP_CALL,
        lambda q, **kw: calls.append((q, kw)) or EvidencePacket.from_service_dict(
            {"query": q, "formatted_context": "x", "provenance": {}}, profile_id="hypothesis_support", corpus_ok=True
        ),
    )
    task = _evidence_task()
    r = PolarisOrchestrator().dispatch(task)
    assert r.status == "completed" and calls == [("q", {"profile_id": "hypothesis_support", "limit": 4})]
    assert (r.task_id, r.agent_id, r.action) == (task.task_id, "literature_agent", "evidence_packet")
    assert r.data["coverage"]["status"] == "none"


def test_real_mcp_session_calls_the_registered_service(svc, monkeypatch, caplog):
    calls = _direct_calls(svc, monkeypatch)
    with caplog.at_level(logging.WARNING):
        r = PolarisOrchestrator().dispatch(_evidence_task())
    assert r.status == "completed"
    assert calls == [("q", 4, 3000)]  # the profile's max_chars, so the call came through the tool
    assert r.data["profile_id"] == "hypothesis_support"
    assert not [record for record in caplog.records if record.levelno >= logging.WARNING]


def test_missing_limit_uses_the_profile_default(svc, monkeypatch):
    calls = _direct_calls(svc, monkeypatch)
    r = PolarisOrchestrator().dispatch(AgentTask("literature_agent", "evidence_packet", {"query": "q"}))
    assert r.status == "completed" and calls == [("q", 5, 3000)]


def test_transport_failure_falls_back_to_direct(svc, monkeypatch, caplog):
    calls = _direct_calls(svc, monkeypatch)
    monkeypatch.setattr(MCP_CALL, _raising(McpTransportError("session broke")))
    with caplog.at_level(logging.WARNING):
        r = PolarisOrchestrator().dispatch(_evidence_task(max_chars=1234))
    assert r.status == "completed" and r.data["formatted_context"] == "direct"
    assert calls == [("q", 4, 1234)]
    warnings = [record for record in caplog.records if record.levelno >= logging.WARNING]
    assert len(warnings) == 1 and "session broke" in warnings[0].getMessage()


def test_tool_error_fails_without_fallback(svc, monkeypatch):
    calls = _direct_calls(svc, monkeypatch)
    monkeypatch.setattr(MCP_CALL, _raising(McpToolError("query is required")))
    r = PolarisOrchestrator().dispatch(_evidence_task())
    assert r.status == "failed" and "query is required" in r.error
    assert calls == []


def _logged_warnings(caplog):
    return [record.getMessage() for record in caplog.records if record.levelno >= logging.WARNING]


def test_service_failure_fails_and_is_logged(svc, monkeypatch, caplog):
    def broken(query, limit=5, max_chars=16000):
        raise OSError("corpus broke")

    monkeypatch.setattr(svc, "write_evidence_packet", broken)
    with caplog.at_level(logging.WARNING):
        r = PolarisOrchestrator().dispatch(_evidence_task())
    assert r.status == "failed" and r.error == "OSError('corpus broke')"
    warnings = _logged_warnings(caplog)
    assert len(warnings) == 1 and "corpus broke" in warnings[0]


def test_missing_corpus_completes_and_is_logged(svc, monkeypatch, caplog):
    monkeypatch.setattr(svc, "corpus_available", lambda: False)
    with caplog.at_level(logging.WARNING):
        r = PolarisOrchestrator().dispatch(_evidence_task())
    assert r.status == "completed" and r.data["coverage"]["status"] == "source_unavailable"
    warnings = _logged_warnings(caplog)
    assert len(warnings) == 1 and "literature corpus not available" in warnings[0]


def test_other_actions_bypass_mcp(svc, monkeypatch):
    monkeypatch.setattr(MCP_CALL, _raising(AssertionError("MCP must not be called")))
    monkeypatch.setattr(svc, "job_status", lambda job_id: {"job_id": job_id, "status": "completed"})
    r = PolarisOrchestrator().dispatch(AgentTask("literature_agent", "job_status", {"job_id": "j1"}))
    assert r.status == "completed" and r.data == {"job_id": "j1", "status": "completed"}


def test_custom_literature_agent_keeps_the_direct_path(svc, monkeypatch):
    class CustomAgent:
        def execute_task(self, task):
            return AgentResult(task.task_id, task.agent_id, task.action, "completed", data="custom")

    monkeypatch.setattr(MCP_CALL, _raising(AssertionError("MCP must not be called")))
    orchestrator = PolarisOrchestrator()
    orchestrator.register("literature_agent", CustomAgent())
    assert orchestrator.dispatch(_evidence_task()).data == "custom"


def test_cli_script_still_starts():
    # Run as a script: a path entry that exposes app/mcp as `mcp` would break the import.
    # PYTHONPATH makes `app` resolve to this tree, not to a copy installed in the environment.
    root = Path(__file__).resolve().parents[2]
    completed = subprocess.run(
        [sys.executable, str(root / "app" / "tools" / "polaris_orchestrator_cli.py"), "no_such_agent", "health"],
        capture_output=True, text=True, timeout=60, check=False, env={**os.environ, "PYTHONPATH": str(root)},
    )
    assert completed.returncode == 0, completed.stderr
    assert "Unknown POLARIS agent: no_such_agent" in completed.stdout
