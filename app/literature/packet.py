"""Evidence packet assembly. This module owns turning retrieved papers and
relationships into citable claims with a formatted context block, loading the
per-paper summary JSON those claims come from, rating how well a packet covers
its query, and locating the newest packet a controller run wrote to disk.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.literature.schemas import CoverageStatus, EvidenceCoverage


def _as_text_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    if value is None or not str(value).strip():
        return []
    return [str(value).strip()]


def _summary_payload_for_paper(paper: dict[str, Any]) -> dict[str, Any]:
    summary_path = Path(str(paper.get("summary_path") or ""))
    candidates = []
    if summary_path:
        candidates.append(
            summary_path.parent.parent / "paper_summaries_json" / f"{paper.get('paper_slug')}_summary.json"
        )
    structured = str(paper.get("structured_json_path") or "").strip()
    if structured:
        candidates.append(Path(structured))
    for path in candidates:
        try:
            if path.exists():
                return json.loads(path.read_text(encoding="utf-8-sig"))
        except Exception:
            continue
    return {}


def _enrich_evidence_packet(packet: dict[str, Any], max_chars: int = 16000) -> dict[str, Any]:
    papers = list(packet.get("papers") or [])
    relationships = list(packet.get("relationships") or [])
    claims: list[dict[str, Any]] = []
    for paper in papers:
        if not paper.get("relevance_passed") and not paper.get("strong_relevance_passed"):
            continue
        payload = _summary_payload_for_paper(paper)
        summary = payload.get("paper_summary") if isinstance(payload, dict) else {}
        summary = summary if isinstance(summary, dict) else {}
        strong_relevance = bool(paper.get("strong_relevance_passed"))
        relevance = str(summary.get("query_relevance") or "indirect_context")
        if not strong_relevance:
            relevance = "partial_context_only"
        source_id = str(paper.get("doi") or paper.get("paper_slug") or "unknown")
        limitations = _as_text_list(summary.get("limitations_and_uncertainties"))[:3]
        abstract_only = any("abstract" in item.lower() for item in limitations)
        for evidence in _as_text_list(summary.get("direct_evidence"))[:4]:
            claims.append({
                "claim_id": f"E{len(claims) + 1}",
                "claim": evidence,
                "evidence_type": (
                    "contextual_abstract_evidence" if abstract_only else
                    "direct_reported_evidence" if strong_relevance else
                    "contextual_reported_evidence"
                ),
                "query_relevance": relevance,
                "source_id": source_id,
                "doi": paper.get("doi"),
                "paper_slug": paper.get("paper_slug"),
                "title": paper.get("title"),
                "limitations": limitations,
            })
        for interpretation in _as_text_list(summary.get("author_interpretation"))[:2]:
            claims.append({
                "claim_id": f"E{len(claims) + 1}",
                "claim": interpretation,
                "evidence_type": "author_interpretation" if strong_relevance else "contextual_author_interpretation",
                "query_relevance": relevance,
                "source_id": source_id,
                "doi": paper.get("doi"),
                "paper_slug": paper.get("paper_slug"),
                "title": paper.get("title"),
                "limitations": limitations,
            })
    for relationship in relationships:
        if not relationship.get("strong_relevance_passed"):
            continue
        source_id = str(relationship.get("paper_id") or relationship.get("claim_id") or "unknown")
        claims.append({
            "claim_id": f"E{len(claims) + 1}",
            "claim": (
                f"{relationship.get('subject')} {relationship.get('relationship')} {relationship.get('object')}"
            ).strip(),
            "evidence_type": "knowledge_graph_relationship",
            "query_relevance": "direct_or_contextual",
            "source_id": source_id,
            "paper_slug": relationship.get("paper_id"),
            "limitations": [],
        })

    lines = ["Evidence-grounded LiteratureAgent packet:"]
    if claims:
        lines.append(
            "Use the evidence claims below when directly relevant. Cite the claim ID and DOI or paper_slug. "
            "Keep author interpretation separate from directly reported evidence. Claims labeled "
            "partial_context_only support only part of the question and must not be presented as proof of the "
            "full proposed mechanism."
        )
        for claim in claims:
            lines.append(
                f"\n[{claim['claim_id']}] {claim['evidence_type']} | relevance={claim['query_relevance']} | "
                f"source={claim['source_id']}\nClaim: {claim['claim']}"
            )
            if claim.get("limitations"):
                lines.append("Limitations: " + "; ".join(claim["limitations"]))
    else:
        lines.append(
            "No strong direct local support matched the full query. Do not present related background as proof "
            "and do not invent citations."
        )

    packet["claims"] = claims
    packet["formatted_context"] = "\n".join(lines)[:max_chars]
    provenance = packet.setdefault("provenance", {})
    provenance["claim_count"] = len(claims)
    provenance["claim_ids"] = [claim["claim_id"] for claim in claims]
    provenance["source_ids"] = list(dict.fromkeys(claim["source_id"] for claim in claims))
    return packet


def compute_coverage(packet: dict[str, Any], corpus_ok: bool) -> EvidenceCoverage:
    """Rate a packet. `corpus_ok` is False when the corpus could not be read."""
    provenance = packet.get("provenance") or {}

    def count(provenance_key: str, list_key: str) -> int:
        value = provenance.get(provenance_key)
        return int(value) if value is not None else len(packet.get(list_key) or [])

    strong_count = int(provenance.get("strong_evidence_count") or 0)
    paper_count = count("paper_count", "papers")
    relationship_count = count("relationship_count", "relationships")
    status: CoverageStatus
    if not corpus_ok:
        status = "source_unavailable"
    elif strong_count >= 1:
        status = "strong"
    elif paper_count or relationship_count:
        status = "weak"
    else:
        status = "none"
    return EvidenceCoverage(
        status=status,
        strong_count=strong_count,
        claim_count=count("claim_count", "claims"),
        paper_count=paper_count,
        relationship_count=relationship_count,
    )


def _latest_evidence_packet(out_dir: Path) -> Path | None:
    if not out_dir.exists():
        return None
    packets = sorted(out_dir.glob("*_evidence_packet.json"), key=lambda path: path.stat().st_mtime, reverse=True)
    return packets[0] if packets else None
