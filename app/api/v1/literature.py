"""FastAPI router — Literature Agent endpoints."""
from __future__ import annotations

import os
import re
import threading
from functools import lru_cache
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field, field_validator

from app.core.auth import AuthUser
from app.core.deps import get_current_user
from app.tools.literature_agent_service import LiteratureAgentConfig, LiteratureAgentService

router = APIRouter()

_JOB_ID_RE = re.compile(r'^[a-zA-Z0-9_\-]{1,128}$')


def _validate_job_id(job_id: str) -> None:
    if not _JOB_ID_RE.match(job_id):
        raise HTTPException(status_code=400, detail="Invalid job_id format")

# Concurrent queued/running jobs one user may own. System jobs never count.
MAX_ACTIVE_JOBS_PER_USER = int(os.getenv("LITERATURE_AGENT_MAX_ACTIVE_JOBS_PER_USER", "3"))
_LAUNCH_LOCK = threading.Lock()

VALID_STAGES = {"extract_batch", "vision_pass", "sanitize_summaries", "integrate_and_model", "knowledge_graph", "evidence_packet"}
VALID_EXTRACTION_PROFILES = {"none", "hypothesis_support", "general_literature", "pce_stability_modeling"}


@lru_cache(maxsize=1)
def _cached_service(config_env: str | None) -> LiteratureAgentService:
    return LiteratureAgentService(LiteratureAgentConfig.load())


def get_service() -> LiteratureAgentService:
    # Rebuild only if the config pointer changes (tests and the desktop shell set it).
    return _cached_service(os.getenv("POLARIS_LITERATURE_CONFIG"))


def _launch_for(user: AuthUser, svc: LiteratureAgentService, launch):
    """Run launch() unless the user already has MAX_ACTIVE_JOBS_PER_USER active jobs."""
    with _LAUNCH_LOCK:
        active = [
            job for job in svc.list_jobs(visible_to=user.id)
            if job.owner_id == user.id and job.status in {"queued", "running"}
        ]
        if len(active) >= MAX_ACTIVE_JOBS_PER_USER:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=(
                    f"You already have {len(active)} active literature jobs "
                    f"(limit {MAX_ACTIVE_JOBS_PER_USER}). Wait for one to finish or cancel one."
                ),
                headers={"Retry-After": "30"},
            )
        return launch()


def _non_blank(value: str) -> str:
    value = value.strip()
    if not value:
        raise ValueError("must not be blank")
    return value


# ── Request / Response models ───────────────────────────────────────────────

class LiteratureSearchRequest(BaseModel):
    query: str = Field(max_length=2000)
    limit: int = Field(default=5, ge=1, le=50)

    _strip = field_validator("query")(_non_blank)


class PaperHit(BaseModel):
    paper_slug: str
    title: str
    doi: str | None = None
    score: float
    summary_excerpt: str
    strong_relevance_passed: bool | None = None
    evidence_scope: str | None = None


class JobSummary(BaseModel):
    job_id: str
    stage: str
    status: str
    created_at: float


class JobDetail(JobSummary):
    log_tail: str
    return_code: int | None = None
    owner: Literal["me", "system"]
    can_cancel: bool


class LiteratureHealth(BaseModel):
    ok: bool
    active_jobs: list[str]
    path_checks: dict[str, bool]
    errors: list[str] = []


class StartStageResponse(BaseModel):
    job_id: str
    status: str


class CancelJobResponse(BaseModel):
    job_id: str
    status: str


class EvidenceClaim(BaseModel, extra="allow"):
    claim_id: str
    claim: str
    evidence_type: str
    query_relevance: str
    source_id: str
    doi: str | None = None
    paper_slug: str | None = None
    title: str | None = None
    limitations: list[str] = []


class EvidencePacketResponse(BaseModel, extra="allow"):
    query: str
    papers: list[dict] = []
    relationships: list[dict] = []
    claims: list[EvidenceClaim] = []
    formatted_context: str
    provenance: dict = {}


class EvidenceJobResponse(BaseModel):
    job_id: str
    status: str
    created_at: float
    packet: EvidencePacketResponse | None = None


def _visible_job(svc: LiteratureAgentService, job_id: str, user: AuthUser) -> dict:
    """Job status for a job the caller may see; 404 otherwise (existence is not revealed)."""
    _validate_job_id(job_id)
    try:
        status = svc.job_status(job_id)
    except LookupError:
        raise HTTPException(status_code=404, detail="Unknown job")
    if status.get("owner_id") not in {None, user.id}:
        raise HTTPException(status_code=404, detail="Unknown job")
    return status


class StartStageRequest(BaseModel):
    stage: str
    search_query: str = Field(default="perovskite solar cell stability T80 retention", max_length=1000)
    max_papers: int = Field(default=100, ge=1, le=1000)
    extraction_profile: str = "pce_stability_modeling"
    family_gating: Literal["strict", "moderate", "off"] = "strict"

    _strip = field_validator("search_query")(_non_blank)


class EvidencePacketRequest(BaseModel):
    query: str = Field(max_length=4000)
    limit: int = 5
    max_chars: int = 16000


class EvidenceJobRequest(BaseModel):
    query: str = Field(max_length=4000)
    limit: int = Field(default=5, ge=1, le=20)
    max_chars: int = Field(default=16000, ge=1000, le=50000)

    _strip = field_validator("query")(_non_blank)


# ── Endpoints ────────────────────────────────────────────────────────────────

@router.get("/literature/health", response_model=LiteratureHealth)
def get_literature_health(
    user: Annotated[AuthUser, Depends(get_current_user)],
) -> LiteratureHealth:
    try:
        health = get_service().health(visible_to=user.id)
        return LiteratureHealth(
            ok=health.get("ok", False),
            active_jobs=health.get("active_jobs", []),
            path_checks=health.get("path_checks", {}),
            errors=health.get("errors", []),
        )
    except Exception as exc:
        return LiteratureHealth(ok=False, active_jobs=[], path_checks={}, errors=[type(exc).__name__])


@router.post("/literature/search", response_model=list[PaperHit])
def search_literature(
    body: LiteratureSearchRequest,
    user: Annotated[AuthUser, Depends(get_current_user)],
) -> list[PaperHit]:
    svc = get_service()
    hits = svc.search(body.query, limit=body.limit)
    return [PaperHit.model_validate(h) for h in hits]


@router.post(
    "/literature/evidence_packet",
    response_model=EvidencePacketResponse,
    deprecated=True,
    description="Blocks for up to 3 minutes. Prefer POST /literature/evidence_jobs.",
)
def get_literature_evidence_packet(
    body: EvidencePacketRequest,
    user: Annotated[AuthUser, Depends(get_current_user)],
) -> dict:
    if not body.query.strip():
        raise HTTPException(status_code=400, detail="query is required")
    svc = get_service()
    return svc.write_evidence_packet(
        body.query.strip(),
        limit=max(1, min(body.limit, 20)),
        max_chars=max(1000, min(body.max_chars, 50000)),
    )


@router.post(
    "/literature/evidence_jobs",
    response_model=StartStageResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def start_literature_evidence_job(
    body: EvidenceJobRequest,
    user: Annotated[AuthUser, Depends(get_current_user)],
) -> dict:
    svc = get_service()
    job = _launch_for(
        user, svc,
        lambda: svc.start_evidence_job(body.query, body.limit, body.max_chars, owner_id=user.id),
    )
    return {"job_id": job["job_id"], "status": job["status"]}


@router.get("/literature/evidence_jobs/{job_id}", response_model=EvidenceJobResponse)
def get_literature_evidence_job(
    job_id: str,
    user: Annotated[AuthUser, Depends(get_current_user)],
) -> dict:
    svc = get_service()
    _visible_job(svc, job_id, user)
    try:
        return svc.evidence_job_result(job_id)
    except LookupError:
        raise HTTPException(status_code=404, detail="Unknown evidence job")


@router.get("/literature/jobs", response_model=list[JobSummary])
def list_literature_jobs(
    user: Annotated[AuthUser, Depends(get_current_user)],
) -> list[JobSummary]:
    svc = get_service()
    jobs = svc.list_jobs(limit=50, visible_to=user.id)
    return [
        JobSummary(
            job_id=j.job_id,
            stage=j.stage,
            status=j.status,
            created_at=j.created_at,
        )
        for j in jobs
    ]


@router.get("/literature/jobs/{job_id}", response_model=JobDetail)
def get_literature_job(
    job_id: str,
    user: Annotated[AuthUser, Depends(get_current_user)],
) -> JobDetail:
    status = _visible_job(get_service(), job_id, user)
    is_mine = status.get("owner_id") == user.id
    return JobDetail(
        job_id=status["job_id"],
        stage=status["stage"],
        status=status["status"],
        created_at=status["created_at"],
        log_tail=status.get("log_tail", ""),
        return_code=status.get("return_code"),
        owner="me" if is_mine else "system",
        can_cancel=is_mine and status["status"] in {"queued", "running"},
    )


@router.post("/literature/start_stage", response_model=StartStageResponse)
def start_literature_stage(
    body: StartStageRequest,
    user: Annotated[AuthUser, Depends(get_current_user)],
) -> dict:
    if body.stage not in VALID_STAGES:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid stage '{body.stage}'. Must be one of: {sorted(VALID_STAGES)}",
        )
    if body.extraction_profile not in VALID_EXTRACTION_PROFILES:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid extraction_profile '{body.extraction_profile}'. Must be one of: {sorted(VALID_EXTRACTION_PROFILES)}",
        )
    svc = get_service()
    job = _launch_for(user, svc, lambda: svc.start_stage(
        body.stage,
        request={
            "search_query": body.search_query,
            "max_papers": body.max_papers,
            "extraction_profile": body.extraction_profile,
            "family_gating": body.family_gating,
            "disable_google_drive": True,
        },
        owner_id=user.id,
    ))
    return {"job_id": job["job_id"], "status": job["status"]}


@router.delete("/literature/jobs/{job_id}", response_model=CancelJobResponse)
def cancel_literature_job(
    job_id: str,
    user: Annotated[AuthUser, Depends(get_current_user)],
) -> dict:
    svc = get_service()
    status = _visible_job(svc, job_id, user)
    if status.get("owner_id") != user.id:
        raise HTTPException(status_code=403, detail="System jobs cannot be cancelled from the API")
    result = svc.cancel_job(job_id)
    return {"job_id": result["job_id"], "status": result["status"]}
