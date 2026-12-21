"""Evidence packets as background jobs, and the per-user active-job cap."""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import app.api.v1.literature as lit_module
import app.core.deps as deps_module
from app.api.v1.literature import router
from app.core.auth import AuthUser
from app.tools.literature_agent_service import LiteratureAgentConfig, LiteratureAgentService

# Stand-in controller: writes a packet for --evidence_query into --evidence_out_dir,
# exits 4 when the query contains "crash", and sleeps for other stages.
FAKE_CONTROLLER = r'''
import json, sys, time
from pathlib import Path
args = sys.argv
def arg(name):
    return args[args.index(name) + 1] if name in args else None
if arg("--pipeline_stage") == "evidence_packet":
    query = arg("--evidence_query")
    if "crash" in query:
        raise SystemExit(4)
    out = Path(arg("--evidence_out_dir")); out.mkdir(parents=True, exist_ok=True)
    (out / "q_evidence_packet.json").write_text(json.dumps({
        "query": query, "papers": [], "relationships": [],
        "formatted_context": "controller packet", "provenance": {}}))
else:
    time.sleep(30)
'''


def _service(tmp_path: Path) -> LiteratureAgentService:
    controller = tmp_path / "controller.py"
    controller.write_text(FAKE_CONTROLLER, encoding="utf-8")
    work = tmp_path / "work"
    (work / "paper_summaries_text").mkdir(parents=True)
    (work / "paper_summaries_text" / "p1_summary.txt").write_text(
        "MAPbI3 humidity stability\nMoisture degrades MAPbI3; T80 improved by encapsulation under humidity."
    )
    return LiteratureAgentService(LiteratureAgentConfig(
        controller=str(controller), job_dir=str(tmp_path / "jobs"), work_dir=str(work),
        knowledge_graph_out_dir=str(tmp_path / "kg"), ontology_path=str(tmp_path / "none.json"),
    ))


@pytest.fixture
def svc(tmp_path):
    service = _service(tmp_path)
    yield service
    for job in service.list_jobs():
        if job.status in {"running", "queued"}:
            service.cancel_job(job.job_id)


def _client_as(svc, user_id, monkeypatch) -> TestClient:
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[deps_module.get_current_user] = lambda: AuthUser(id=user_id, email=None)
    monkeypatch.setattr(lit_module, "get_service", lambda: svc)
    return TestClient(app)


def _wait_done(client: TestClient, job_id: str, timeout: float = 15.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        body = client.get(f"/literature/evidence_jobs/{job_id}").json()
        if body["status"] not in {"queued", "running"}:
            return body
        time.sleep(0.1)
    raise AssertionError("evidence job did not finish")


# ── Service ─────────────────────────────────────────────────────────────────

def test_evidence_job_uses_its_own_output_dir(svc):
    job = svc.start_evidence_job("MAPbI3 humidity T80", owner_id="alice")
    out_dir = Path(svc.job_status(job["job_id"])["request"]["evidence_out_dir"])
    assert out_dir.name == job["job_id"]


# ── API ─────────────────────────────────────────────────────────────────────

def test_evidence_job_returns_controller_packet(svc, monkeypatch):
    alice = _client_as(svc, "alice", monkeypatch)
    started = alice.post("/literature/evidence_jobs", json={"query": "MAPbI3 humidity T80"})
    assert started.status_code == 202
    body = _wait_done(alice, started.json()["job_id"])
    assert body["status"] == "completed"
    assert body["packet"]["query"] == "MAPbI3 humidity T80"
    assert "controller_packet_path" in body["packet"]["provenance"]


def test_running_evidence_job_has_no_packet_yet(svc, monkeypatch):
    alice = _client_as(svc, "alice", monkeypatch)
    job_id = alice.post("/literature/evidence_jobs", json={"query": "MAPbI3 humidity T80"}).json()["job_id"]
    body = alice.get(f"/literature/evidence_jobs/{job_id}").json()
    assert body["status"] in {"running", "completed"}
    if body["status"] == "running":
        assert body["packet"] is None


def test_failed_controller_falls_back_to_local_packet(svc, monkeypatch):
    alice = _client_as(svc, "alice", monkeypatch)
    job_id = alice.post("/literature/evidence_jobs", json={"query": "crash MAPbI3 humidity"}).json()["job_id"]
    body = _wait_done(alice, job_id)
    assert body["status"] == "failed"
    packet = body["packet"]
    assert packet["query"] == "crash MAPbI3 humidity"
    assert packet["provenance"]["controller_fallback_reason"]
    assert [p["paper_slug"] for p in packet["papers"]] == ["p1"]


def test_evidence_job_is_private_to_its_owner(svc, monkeypatch):
    job_id = _client_as(svc, "alice", monkeypatch).post(
        "/literature/evidence_jobs", json={"query": "MAPbI3 humidity T80"}
    ).json()["job_id"]
    bob = _client_as(svc, "bob", monkeypatch)
    assert bob.get(f"/literature/evidence_jobs/{job_id}").status_code == 404


def test_evidence_jobs_endpoint_rejects_non_evidence_job(svc, monkeypatch):
    alice = _client_as(svc, "alice", monkeypatch)
    job_id = alice.post("/literature/start_stage", json={"stage": "knowledge_graph"}).json()["job_id"]
    assert alice.get(f"/literature/evidence_jobs/{job_id}").status_code == 404


def test_evidence_job_rejects_blank_query(svc, monkeypatch):
    alice = _client_as(svc, "alice", monkeypatch)
    assert alice.post("/literature/evidence_jobs", json={"query": "  "}).status_code == 422


# ── Per-user cap ────────────────────────────────────────────────────────────

def test_active_job_cap_per_user(svc, monkeypatch):
    monkeypatch.setattr(lit_module, "MAX_ACTIVE_JOBS_PER_USER", 2)
    alice = _client_as(svc, "alice", monkeypatch)
    for _ in range(2):
        assert alice.post("/literature/start_stage", json={"stage": "knowledge_graph"}).status_code == 200
    blocked = alice.post("/literature/start_stage", json={"stage": "knowledge_graph"})
    assert blocked.status_code == 429
    assert blocked.headers.get("Retry-After")
    assert alice.post("/literature/evidence_jobs", json={"query": "MAPbI3"}).status_code == 429
    # Other users are unaffected, and system jobs do not count against anyone.
    svc.start_stage("knowledge_graph", {})
    assert _client_as(svc, "bob", monkeypatch).post(
        "/literature/start_stage", json={"stage": "knowledge_graph"}
    ).status_code == 200


def test_cap_frees_up_after_cancel(svc, monkeypatch):
    monkeypatch.setattr(lit_module, "MAX_ACTIVE_JOBS_PER_USER", 1)
    alice = _client_as(svc, "alice", monkeypatch)
    job_id = alice.post("/literature/start_stage", json={"stage": "knowledge_graph"}).json()["job_id"]
    assert alice.post("/literature/start_stage", json={"stage": "knowledge_graph"}).status_code == 429
    alice.delete(f"/literature/jobs/{job_id}")
    assert alice.post("/literature/start_stage", json={"stage": "knowledge_graph"}).status_code == 200


def test_sync_evidence_endpoint_still_works(svc, monkeypatch):
    alice = _client_as(svc, "alice", monkeypatch)
    body = alice.post("/literature/evidence_packet", json={"query": "MAPbI3 humidity T80"}).json()
    assert body["query"] == "MAPbI3 humidity T80"
    assert json.dumps(body)  # serialisable
