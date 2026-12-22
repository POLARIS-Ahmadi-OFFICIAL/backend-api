"""Job ownership, writable-path fallback, and API/contract alignment for LiteratureAgent."""
from __future__ import annotations

import os
import time
from pathlib import Path

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

import app.api.v1.literature as lit_module
import app.core.deps as deps_module
from app.api.v1.literature import router
from app.core.auth import AuthUser
from app.tools.literature_agent_service import LiteratureAgentConfig, LiteratureAgentService

SHARED_TYPES_DIR = Path(
    os.getenv("POLARIS_SHARED_TYPES_DIR") or Path(__file__).resolve().parents[2] / "shared-types"
)
SPEC_PATH = SHARED_TYPES_DIR / "openapi" / "polaris-v1.yaml"
# CI sets this so a missing spec fails the build instead of silently skipping the check.
REQUIRE_SPEC = os.getenv("POLARIS_REQUIRE_SHARED_TYPES") == "1"


def _service(tmp_path: Path, body: str = "import time\ntime.sleep(30)\n") -> LiteratureAgentService:
    controller = tmp_path / "controller.py"
    controller.write_text(body, encoding="utf-8")
    return LiteratureAgentService(LiteratureAgentConfig(
        controller=str(controller),
        job_dir=str(tmp_path / "jobs"),
        work_dir=str(tmp_path / "work"),
        knowledge_graph_out_dir=str(tmp_path / "kg"),
        ontology_path=str(tmp_path / "none.json"),
    ))


@pytest.fixture
def svc(tmp_path):
    service = _service(tmp_path)
    yield service
    for job in service.list_jobs():
        if job.status == "running":
            service.cancel_job(job.job_id)


def _client_as(svc: LiteratureAgentService, user_id: str, monkeypatch) -> TestClient:
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[deps_module.get_current_user] = lambda: AuthUser(id=user_id, email=None)
    monkeypatch.setattr(lit_module, "get_service", lambda: svc)
    return TestClient(app)


# ── Ownership: service ──────────────────────────────────────────────────────

def test_start_stage_records_owner(svc):
    job = svc.start_stage("knowledge_graph", {}, owner_id="alice")
    assert job["owner_id"] == "alice"
    assert svc.job_status(job["job_id"])["owner_id"] == "alice"


def test_list_jobs_filters_by_owner_and_includes_system_jobs(svc):
    a = svc.start_stage("knowledge_graph", {}, owner_id="alice")["job_id"]
    b = svc.start_stage("knowledge_graph", {}, owner_id="bob")["job_id"]
    system = svc.start_stage("knowledge_graph", {})["job_id"]
    visible = {j.job_id for j in svc.list_jobs(visible_to="alice")}
    assert visible == {a, system}
    assert {j.job_id for j in svc.list_jobs()} == {a, b, system}


# ── Ownership: API ──────────────────────────────────────────────────────────

def test_api_start_stage_owned_by_caller(svc, monkeypatch):
    client = _client_as(svc, "alice", monkeypatch)
    job_id = client.post("/literature/start_stage", json={"stage": "knowledge_graph"}).json()["job_id"]
    assert svc.job_status(job_id)["owner_id"] == "alice"


def test_api_other_users_job_is_invisible(svc, monkeypatch):
    job_id = svc.start_stage("knowledge_graph", {}, owner_id="alice")["job_id"]
    bob = _client_as(svc, "bob", monkeypatch)
    assert bob.get(f"/literature/jobs/{job_id}").status_code == 404
    assert bob.delete(f"/literature/jobs/{job_id}").status_code == 404
    assert job_id not in [j["job_id"] for j in bob.get("/literature/jobs").json()]
    assert job_id not in bob.get("/literature/health").json()["active_jobs"]
    assert svc.job_status(job_id)["status"] == "running"


def test_api_owner_can_read_and_cancel(svc, monkeypatch):
    job_id = svc.start_stage("knowledge_graph", {}, owner_id="alice")["job_id"]
    alice = _client_as(svc, "alice", monkeypatch)
    assert alice.get(f"/literature/jobs/{job_id}").status_code == 200
    assert job_id in alice.get("/literature/health").json()["active_jobs"]
    assert alice.delete(f"/literature/jobs/{job_id}").json()["status"] == "cancelled"


def test_api_system_job_is_readable_but_not_cancellable(svc, monkeypatch):
    job_id = svc.start_stage("knowledge_graph", {})["job_id"]
    bob = _client_as(svc, "bob", monkeypatch)
    detail = bob.get(f"/literature/jobs/{job_id}")
    assert detail.status_code == 200
    assert detail.json()["owner"] == "system"
    assert detail.json()["can_cancel"] is False
    assert bob.delete(f"/literature/jobs/{job_id}").status_code == 403
    assert svc.job_status(job_id)["status"] == "running"


# ── Writable-path fallback (packaged desktop installs) ───────────────────────

@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="needs POSIX permissions as non-root")
def test_unwritable_runtime_dirs_relocate_to_data_dir(tmp_path, monkeypatch):
    locked = tmp_path / "app_bundle"
    (locked / "outputs" / "paper_summaries_text").mkdir(parents=True)
    (locked / "outputs" / "paper_summaries_text" / "p_summary.txt").write_text("Bundled corpus")
    (locked / "outputs" / "paper_registry.json").write_text(
        '{"papers": {"p": {"slug": "p", "title": "Seed Paper", "doi": "10.1/seed"}}}'
    )
    locked.chmod(0o500)
    (locked / "outputs").chmod(0o500)
    data_dir = tmp_path / "user_data"
    monkeypatch.setenv("POLARIS_DATA_DIR", str(data_dir))
    try:
        cfg = LiteratureAgentConfig(
            controller=str(tmp_path / "missing.py"),
            job_dir=str(locked / "jobs"),
            work_dir=str(locked / "outputs"),
            ontology_path=str(tmp_path / "none.json"),
        )
        svc = LiteratureAgentService(cfg)
        assert Path(svc.config.job_dir).is_relative_to(data_dir)
        assert Path(svc.config.work_dir).is_relative_to(data_dir)
        # The bundled corpus stays readable as a seed.
        assert svc.config.seed_work_dir == str(locked / "outputs")
        hits = svc.search("Bundled corpus")
        assert [(h["paper_slug"], h["doi"], h["title"]) for h in hits] == [("p", "10.1/seed", "Seed Paper")]
        assert svc.health()["relocated_paths"]
    finally:
        (locked / "outputs").chmod(0o700)
        locked.chmod(0o700)


def test_service_init_does_not_crash_when_job_dir_unusable(tmp_path, monkeypatch):
    blocker = tmp_path / "blocker"
    blocker.write_text("a file where a directory should be")
    monkeypatch.setenv("POLARIS_DATA_DIR", str(blocker / "nested"))
    cfg = LiteratureAgentConfig(job_dir=str(blocker / "jobs"), work_dir=str(tmp_path / "w"))
    svc = LiteratureAgentService(cfg)
    health = svc.health()
    assert health["ok"] is False
    assert health["errors"]


# ── Contract alignment with shared-types ─────────────────────────────────────

@pytest.mark.skipif(not SPEC_PATH.exists() and not REQUIRE_SPEC, reason="shared-types checkout not present")
def test_literature_routes_match_shared_openapi_spec():
    assert SPEC_PATH.exists(), f"shared-types spec not found at {SPEC_PATH}"
    app = FastAPI()
    app.include_router(router)
    live = app.openapi()
    spec = yaml.safe_load(SPEC_PATH.read_text(encoding="utf-8"))

    def methods(paths: dict) -> dict[str, set[str]]:
        return {
            path: {m for m in ops if m in {"get", "post", "put", "patch", "delete"}}
            for path, ops in paths.items() if path.startswith("/literature")
        }

    assert methods(live["paths"]) == methods(spec["paths"])

    live_schemas = live["components"]["schemas"]
    spec_schemas = spec["components"]["schemas"]
    for name, spec_name in {
        "PaperHit": "LiteraturePaperHit",
        "JobSummary": "LiteratureJobSummary",
        "JobDetail": "LiteratureJobDetail",
        "LiteratureSearchRequest": "LiteratureSearchRequest",
        "StartStageRequest": "LiteratureStartStageRequest",
        "EvidencePacketRequest": "LiteratureEvidencePacketRequest",
        "EvidenceJobRequest": "LiteratureEvidenceJobRequest",
        "EvidenceJobResponse": "LiteratureEvidenceJob",
        "EvidencePacketResponse": "LiteratureEvidencePacket",
        "EvidenceClaim": "LiteratureEvidenceClaim",
        "LiteratureHealth": "LiteratureHealth",
        "StartStageResponse": "LiteratureJobRef",
        "CancelJobResponse": "LiteratureJobRef",
    }.items():
        assert set(live_schemas[name]["properties"]) == set(spec_schemas[spec_name]["properties"]), name
