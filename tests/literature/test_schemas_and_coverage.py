"""Shared evidence schema, coverage status and corpus availability."""
from __future__ import annotations

import copy
import time
from pathlib import Path

import pytest

from app.literature import LiteratureAgentConfig, LiteratureAgentService
from app.literature.packet import compute_coverage
from app.literature.schemas import EvidencePacket

FAKE_CONTROLLER = r'''
import json, sys
from pathlib import Path
args = sys.argv
def arg(name):
    return args[args.index(name) + 1]
out = Path(arg("--evidence_out_dir")); out.mkdir(parents=True, exist_ok=True)
(out / "q_evidence_packet.json").write_text(json.dumps({
    "query": arg("--evidence_query"), "papers": [],
    "relationships": [{"subject": "moisture", "relationship": "degrades", "object": "MAPbI3",
                       "paper_id": "p1", "strong_relevance_passed": True}],
    "formatted_context": "controller packet", "provenance": {"strong_evidence_count": 1}}))
'''


def _service(tmp_path: Path, **overrides) -> LiteratureAgentService:
    controller = tmp_path / "controller.py"
    controller.write_text(FAKE_CONTROLLER, encoding="utf-8")
    config = dict(
        controller=str(controller), job_dir=str(tmp_path / "jobs"), work_dir=str(tmp_path / "work"),
        knowledge_graph_out_dir=str(tmp_path / "kg"), ontology_path=str(tmp_path / "none.json"),
    )
    config.update(overrides)
    return LiteratureAgentService(LiteratureAgentConfig(**config))


@pytest.fixture
def svc(tmp_path):
    service = _service(tmp_path)
    yield service
    for job in service.list_jobs():
        if job.status in {"running", "queued"}:
            service.cancel_job(job.job_id)


def _pkt(strong=0, papers=0, rels=0):
    return {"query": "q", "papers": [{"paper_slug": f"p{i}"} for i in range(papers)],
            "relationships": [{}] * rels, "formatted_context": "", "provenance": {"strong_evidence_count": strong}}


def test_coverage_rules():
    assert compute_coverage(_pkt(strong=1, papers=1), True).status == "strong"
    assert compute_coverage(_pkt(strong=0, papers=2), True).status == "weak"
    assert compute_coverage(_pkt(rels=1), True).status == "weak"
    assert compute_coverage(_pkt(), True).status == "none"
    assert compute_coverage(_pkt(strong=1, papers=1), False).status == "source_unavailable"


def test_coverage_counts_prefer_provenance_and_fall_back_to_lengths():
    packet = _pkt(papers=2, rels=1)
    packet["claims"] = [{}] * 3
    del packet["provenance"]["strong_evidence_count"]
    coverage = compute_coverage(packet, True)
    assert (coverage.strong_count, coverage.claim_count, coverage.paper_count, coverage.relationship_count) == (0, 3, 2, 1)
    packet["provenance"].update(claim_count=7, paper_count=5, relationship_count=4, strong_evidence_count=2)
    coverage = compute_coverage(packet, True)
    assert (coverage.strong_count, coverage.claim_count, coverage.paper_count, coverage.relationship_count) == (2, 7, 5, 4)


def test_fallback_reason_becomes_warning():
    d = _pkt(papers=1); d["provenance"]["controller_fallback_reason"] = "boom"
    p = EvidencePacket.from_service_dict(d, profile_id="hypothesis_support", corpus_ok=True)
    assert p.coverage.status == "weak" and any("boom" in w for w in p.warnings)


def test_round_trip_keeps_original_keys():
    original = _pkt(papers=1)
    original["papers"][0]["score"] = 3.2
    original["provenance"] = {"claim_ids": ["E1"]}
    original["claims"] = [{
        "claim_id": "E1", "claim": "c", "evidence_type": "knowledge_graph_relationship",
        "query_relevance": "direct_or_contextual", "source_id": "p0", "paper_slug": "p0", "limitations": [],
    }]
    before = copy.deepcopy(original)

    out = EvidencePacket.from_service_dict(
        original, profile_id=None, corpus_ok=True, warnings=["heads up"]
    ).to_service_dict()

    assert original == before
    assert out["papers"][0]["score"] == 3.2 and out["provenance"] == {"claim_ids": ["E1"]}
    # Exactly the three new keys: no defaults are injected into papers or claims.
    assert {key: out[key] for key in before} == before
    assert set(out) - set(before) == {"coverage", "warnings", "profile_id"}
    assert out["warnings"] == ["heads up"] and out["profile_id"] is None


def test_corpus_available_missing_dir(tmp_path):
    (tmp_path / "work").mkdir()
    assert _service(tmp_path).corpus_available() is False


def test_corpus_available_from_work_dir(tmp_path):
    (tmp_path / "work" / "paper_summaries_text").mkdir(parents=True)
    assert _service(tmp_path).corpus_available() is True


def test_corpus_available_from_seed_only(tmp_path):
    (tmp_path / "seed" / "paper_summaries_text").mkdir(parents=True)
    assert _service(tmp_path, seed_work_dir=str(tmp_path / "seed")).corpus_available() is True


def test_evidence_job_packet_fits_shared_schema(svc):
    job_id = svc.start_evidence_job("moisture degrades MAPbI3")["job_id"]
    deadline = time.monotonic() + 15.0
    while (result := svc.evidence_job_result(job_id))["status"] in {"queued", "running"}:
        assert time.monotonic() < deadline, "evidence job did not finish"
        time.sleep(0.1)
    assert result["status"] == "completed"

    packet = EvidencePacket.from_service_dict(result["packet"], profile_id="hypothesis_support", corpus_ok=True)

    assert packet.coverage.status == "strong"
    assert packet.claims[0].evidence_type == "knowledge_graph_relationship"
    out = packet.to_service_dict()
    assert {key: out[key] for key in result["packet"]} == result["packet"]
