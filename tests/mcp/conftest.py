"""Fixture corpus for the POLARIS MCP tool tests, installed as the shared service.

Adapted from `_service()` in tests/test_literature_evidence_jobs.py. The corpus is
built so each coverage status has a query that produces it:
- strong: "MAPbI3 humidity stability" (p1 matches every term; p1 has a DOI and a
  knowledge-graph relationship, so claims cite both a DOI and a paper_id)
- weak:   "FAPbI3 annealing ligand passivation" (p2 matches only part of the query)
- none:   "zzqx unrelated borophene"
Papers p3-p8 also mention humidity and encapsulation, so "humidity encapsulation"
returns more papers than the default limit of 5.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import app.literature.service as service_module
from app.literature import LiteratureAgentConfig, LiteratureAgentService

# Stand-in controller: writes an empty packet for --evidence_query into
# --evidence_out_dir, so the service replaces it with the claim-bearing local packet.
FAKE_CONTROLLER = r'''
import json, sys
from pathlib import Path
args = sys.argv
def arg(name):
    return args[args.index(name) + 1] if name in args else None
out = Path(arg("--evidence_out_dir")); out.mkdir(parents=True, exist_ok=True)
(out / "q_evidence_packet.json").write_text(json.dumps({
    "query": arg("--evidence_query"), "papers": [], "relationships": [],
    "formatted_context": "controller packet", "provenance": {}}))
'''

SUMMARIES = {
    "p1": "MAPbI3 humidity stability\nMoisture degrades MAPbI3; T80 improved by encapsulation under humidity.",
    "p2": "FAPbI3 thermal annealing\nAnnealing FAPbI3 films at 150 C enlarges grains and improves crystallinity.",
    **{
        f"p{i}": f"Encapsulation study {i}\nHumidity exposure of perovskite device batch {i} under encapsulation."
        for i in range(3, 9)
    },
}


def build_fixture_service(tmp_path: Path) -> LiteratureAgentService:
    controller = tmp_path / "controller.py"
    controller.write_text(FAKE_CONTROLLER, encoding="utf-8")
    work = tmp_path / "work"
    (work / "paper_summaries_text").mkdir(parents=True)
    (work / "paper_summaries_json").mkdir()
    for slug, text in SUMMARIES.items():
        (work / "paper_summaries_text" / f"{slug}_summary.txt").write_text(text, encoding="utf-8")
        (work / "paper_summaries_json" / f"{slug}_summary.json").write_text(json.dumps({
            "paper_summary": {
                "direct_evidence": [f"{slug}: {text.splitlines()[1]}"],
                "author_interpretation": [f"{slug}: the authors attribute the effect to film quality."],
            }
        }), encoding="utf-8")
    (work / "csv").mkdir()
    (work / "csv" / "all_records.csv").write_text(
        "paper_slug,Ref_title,Ref_DOI_number\np1,MAPbI3 humidity stability,10.1000/p1\n", encoding="utf-8"
    )
    derived = tmp_path / "kg" / "derived_views"
    derived.mkdir(parents=True)
    (derived / "learned_scientific_relationships.csv").write_text(
        "subject,relationship,object,paper_id,claim_id,evidence\n"
        "humidity,degrades,MAPbI3 stability,p1,K1,MAPbI3 humidity stability drops without encapsulation\n",
        encoding="utf-8",
    )
    return LiteratureAgentService(LiteratureAgentConfig(
        controller=str(controller), job_dir=str(tmp_path / "jobs"), work_dir=str(work),
        knowledge_graph_out_dir=str(tmp_path / "kg"), integration_out_dir=str(tmp_path / "integration"),
        model_out_dir=str(tmp_path / "models"), ontology_path=str(tmp_path / "none.json"),
    ))


@pytest.fixture
def svc(tmp_path, monkeypatch):
    service = build_fixture_service(tmp_path)
    monkeypatch.setattr(service_module, "get_literature_service", lambda: service)
    return service
