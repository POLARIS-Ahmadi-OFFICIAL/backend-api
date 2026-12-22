"""Typed schema for literature evidence. This module owns the shared shapes of an
evidence packet (papers, claims, coverage status and warnings) that the REST API
and other callers use, and the conversion to and from the service's packet dicts.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Literal

from pydantic import BaseModel

CoverageStatus = Literal["strong", "weak", "none", "source_unavailable"]


class EvidencePaper(BaseModel, extra="allow"):
    paper_slug: str
    title: str | None = None
    doi: str | None = None
    summary_excerpt: str | None = None
    strong_relevance_passed: bool = False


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


class EvidenceCoverage(BaseModel):
    status: CoverageStatus
    strong_count: int = 0
    claim_count: int = 0
    paper_count: int = 0
    relationship_count: int = 0


class EvidencePacketFields(BaseModel, extra="allow"):
    # The fields the REST response and `EvidencePacket` have in common. No docstring:
    # REST models derive from this and their published OpenAPI schema must not change.
    query: str
    papers: list[dict] = []
    relationships: list[dict] = []
    claims: list[EvidenceClaim] = []
    formatted_context: str
    provenance: dict = {}


class EvidencePacket(EvidencePacketFields, extra="allow"):
    profile_id: str | None = None
    papers: list[EvidencePaper] = []
    coverage: EvidenceCoverage
    warnings: list[str] = []
    formatted_context: str = ""

    @classmethod
    def from_service_dict(
        cls,
        packet: dict[str, Any],
        *,
        profile_id: str | None,
        corpus_ok: bool,
        warnings: Sequence[str] = (),
    ) -> EvidencePacket:
        """Wrap a `LiteratureAgentService` packet dict, adding coverage and warnings."""
        # Imported here because packet.py imports EvidenceCoverage from this module.
        from app.literature.packet import compute_coverage

        all_warnings = list(warnings)
        reason = (packet.get("provenance") or {}).get("controller_fallback_reason")
        if reason:
            all_warnings.append(f"controller failed; used local summaries: {reason}")
        return cls.model_validate({
            **packet,
            "profile_id": profile_id,
            "coverage": compute_coverage(packet, corpus_ok),
            "warnings": all_warnings,
        })

    def to_service_dict(self) -> dict[str, Any]:
        """The original service dict plus `coverage`, `warnings` and `profile_id`."""
        # exclude_unset keeps schema defaults from adding keys the service never sent.
        return self.model_dump(mode="json", exclude_unset=True)
