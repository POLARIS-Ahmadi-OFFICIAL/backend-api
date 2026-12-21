"""Regression tests for LiteratureAgent job lifecycle, API contract and evidence packets."""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.v1.literature import router
from app.core.auth import AuthUser
from app.tools.literature_agent_service import LiteratureAgentConfig, LiteratureAgentService


def _service(tmp_path: Path, controller_body: str = 'print("ok")\n') -> LiteratureAgentService:
    controller = tmp_path / "controller.py"
    controller.write_text(controller_body, encoding="utf-8")
    cfg = LiteratureAgentConfig(
        controller=str(controller),
        job_dir=str(tmp_path / "jobs"),
        work_dir=str(tmp_path / "work"),
        knowledge_graph_out_dir=str(tmp_path / "kg"),
        ontology_path=str(tmp_path / "missing_ontology.json"),
    )
    return LiteratureAgentService(cfg)


def _wait_for_status(svc: LiteratureAgentService, job_id: str, timeout: float = 10.0) -> str:
    deadline = time.monotonic() + timeout
    status = "running"
    while time.monotonic() < deadline:
        status = svc.job_status(job_id)["status"]
        if status != "running":
            return status
        time.sleep(0.1)
    return status


# ── Job lifecycle ────────────────────────────────────────────────────────────

def test_finished_job_is_reported_completed(tmp_path):
    svc = _service(tmp_path)
    job = svc.start_stage("knowledge_graph", {})
    assert _wait_for_status(svc, job["job_id"]) == "completed"
    assert svc.job_status(job["job_id"])["return_code"] == 0


def test_failed_job_is_reported_failed(tmp_path):
    svc = _service(tmp_path, "raise SystemExit(3)\n")
    job = svc.start_stage("knowledge_graph", {})
    assert _wait_for_status(svc, job["job_id"]) == "failed"
    assert svc.job_status(job["job_id"])["return_code"] == 3


def test_list_jobs_refreshes_finished_jobs(tmp_path):
    svc = _service(tmp_path)
    job = svc.start_stage("knowledge_graph", {})
    _wait_for_status(svc, job["job_id"])
    statuses = {j.job_id: j.status for j in svc.list_jobs()}
    assert statuses == {job["job_id"]: "completed"}
    assert svc.health()["active_jobs"] == []


@pytest.mark.skipif(os.name == "nt", reason="POSIX process groups")
def test_job_runs_in_its_own_process_group(tmp_path):
    svc = _service(tmp_path, "import time\ntime.sleep(30)\n")
    job = svc.start_stage("knowledge_graph", {})
    try:
        assert os.getpgid(job["pid"]) != os.getpgid(0)
    finally:
        svc.cancel_job(job["job_id"])


def test_cancel_stops_job_without_touching_caller(tmp_path):
    svc = _service(tmp_path, "import time\ntime.sleep(30)\n")
    job = svc.start_stage("knowledge_graph", {})
    result = svc.cancel_job(job["job_id"])
    assert result["status"] == "cancelled"
    # Status stays cancelled after the process is gone (not flipped to completed/failed).
    time.sleep(0.5)
    assert svc.job_status(job["job_id"])["status"] == "cancelled"


def test_job_without_return_code_is_not_reported_as_success(tmp_path):
    svc = _service(tmp_path)
    job = svc.start_stage("knowledge_graph", {})
    _wait_for_status(svc, job["job_id"])
    # Simulate a runner killed before it wrote its return code.
    job_file = Path(svc.job_dir) / f"{job['job_id']}.json"
    payload = json.loads(job_file.read_text())
    payload.update({"status": "running", "return_code": None, "pid": 2**22 + 12345})
    job_file.write_text(json.dumps(payload))
    (Path(svc.job_dir) / f"{job['job_id']}.returncode").unlink()
    assert svc.job_status(job["job_id"])["status"] == "failed"


def test_unknown_job_raises_lookup_error(tmp_path):
    svc = _service(tmp_path)
    with pytest.raises(LookupError):
        svc.job_status("does_not_exist")


# ── Evidence packets ────────────────────────────────────────────────────────

def test_evidence_packet_never_returns_stale_packet_from_other_query(tmp_path):
    # Controller exits 0 without writing a packet; an older packet for a different query exists.
    svc = _service(tmp_path)
    out_dir = Path(svc.config.work_dir) / "evidence_packets"
    out_dir.mkdir(parents=True)
    stale = out_dir / "old_evidence_packet.json"
    stale.write_text(json.dumps({"query": "unrelated old query", "papers": [], "formatted_context": "STALE"}))
    packet = svc.write_evidence_packet("perovskite humidity stability", limit=3)
    assert packet["query"] == "perovskite humidity stability"
    assert "STALE" not in packet["formatted_context"]


def test_evidence_packet_does_not_leave_job_records(tmp_path):
    svc = _service(tmp_path)
    svc.write_evidence_packet("perovskite humidity stability", limit=3)
    assert svc.list_jobs() == []


# ── API contract ────────────────────────────────────────────────────────────

def _client(svc) -> TestClient:
    import app.api.v1.literature as lit_module
    import app.core.deps as deps_module

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[deps_module.get_current_user] = lambda: AuthUser(id="u", email="u@example.com")
    patcher = patch.object(lit_module, "get_service", return_value=svc)
    patcher.start()
    client = TestClient(app)
    client._patcher = patcher  # type: ignore[attr-defined]
    return client


def test_search_accepts_fractional_scores():
    svc = MagicMock()
    svc.search.return_value = [{
        "paper_slug": "s", "title": "T", "doi": None, "score": 12.3456, "summary_excerpt": "x",
        "strong_relevance_passed": True,
    }]
    client = _client(svc)
    resp = client.post("/literature/search", json={"query": "perovskite", "limit": 5})
    client._patcher.stop()
    assert resp.status_code == 200
    assert resp.json()[0]["score"] == pytest.approx(12.3456)


def test_unknown_job_returns_404():
    svc = MagicMock()
    svc.job_status.side_effect = LookupError("Unknown LiteratureAgent job: nope")
    client = _client(svc)
    resp = client.get("/literature/jobs/nope")
    client._patcher.stop()
    assert resp.status_code == 404


@pytest.mark.parametrize("body", [
    {"stage": "extract_batch", "max_papers": 0},
    {"stage": "extract_batch", "max_papers": 100000},
    {"stage": "extract_batch", "family_gating": "bogus"},
    {"stage": "extract_batch", "search_query": "   "},
])
def test_start_stage_rejects_bad_input(body):
    svc = MagicMock()
    client = _client(svc)
    resp = client.post("/literature/start_stage", json=body)
    client._patcher.stop()
    assert resp.status_code in {400, 422}
    svc.start_stage.assert_not_called()


def test_search_rejects_empty_query():
    svc = MagicMock()
    client = _client(svc)
    resp = client.post("/literature/search", json={"query": "  ", "limit": 5})
    client._patcher.stop()
    assert resp.status_code in {400, 422}
