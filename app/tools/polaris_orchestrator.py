"""Small first-class agent registry/orchestrator for the current POLARIS codebase.

This module owns `PolarisOrchestrator`: it routes an `AgentTask` to a registered
agent and decides when thin literature evidence triggers more retrieval. The
literature agent's `evidence_packet` action goes through the POLARIS MCP tool;
every other action calls the agent directly.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Protocol

from app.literature import service as literature_service
from app.mcp.client import McpTransportError, get_evidence_in_memory
from app.tools.agent_contract import AgentResult, AgentTask

logger = logging.getLogger(__name__)


class PolarisAgent(Protocol):
    def execute_task(self, task: AgentTask) -> AgentResult: ...


class PolarisOrchestrator:
    def __init__(self):
        self.agents: dict[str, PolarisAgent] = {}
        self.register("literature_agent", literature_service.get_literature_service())

    def register(self, agent_id: str, agent: PolarisAgent) -> None:
        self.agents[agent_id] = agent

    def dispatch(self, task: AgentTask | dict[str, Any]) -> AgentResult:
        task = task if isinstance(task, AgentTask) else AgentTask(**task)
        agent = self.agents.get(task.agent_id)
        if not agent:
            return AgentResult(
                task_id=task.task_id,
                agent_id=task.agent_id,
                action=task.action,
                status="failed",
                error=f"Unknown POLARIS agent: {task.agent_id}",
            )
        try:
            # The MCP tool only reads the shared service, so a custom-registered agent is called directly.
            if (
                task.agent_id == "literature_agent"
                and task.action == "evidence_packet"
                and agent is literature_service.get_literature_service()
            ):
                return self._evidence_via_mcp(task)
            return agent.execute_task(task)
        except Exception as exc:
            return AgentResult(
                task_id=task.task_id,
                agent_id=task.agent_id,
                action=task.action,
                status="failed",
                error=repr(exc),
            )

    def _evidence_via_mcp(self, task: AgentTask) -> AgentResult:
        """Fetch evidence with `literature_get_evidence`, or directly if the MCP session fails.

        The tool sizes the context from its study profile, so the task's `max_chars`
        applies only to the direct fallback. `McpToolError` is left to `dispatch`,
        which reports it as a failed result.
        """
        try:
            packet = get_evidence_in_memory(
                str(task.payload.get("query", "")),
                profile_id="hypothesis_support",
                limit=task.payload.get("limit"),
            )
        except McpTransportError as exc:
            logger.warning("MCP evidence call failed; calling the literature agent directly: %s", exc)
            return self.agents[task.agent_id].execute_task(task)
        if packet.coverage.status == "source_unavailable":
            reason = "; ".join(packet.warnings) or "literature source unavailable"
            logger.warning("Literature source unavailable: %s", reason)
            # A readable corpus means the service raised. A missing one still completes with an empty packet.
            if self.agents[task.agent_id].corpus_available():
                return AgentResult(
                    task_id=task.task_id,
                    agent_id=task.agent_id,
                    action=task.action,
                    status="failed",
                    error=reason,
                )
        return AgentResult(
            task_id=task.task_id,
            agent_id=task.agent_id,
            action=task.action,
            status="completed",
            data=packet.to_service_dict(),
        )

    def literature_evidence(
        self,
        query: str,
        limit: int = 5,
        max_chars: int = 6000,
        auto_expand_on_miss: bool = True,
        min_items: int = 1,
        retrieval_max_papers: int = 3,
        wait_for_retrieval: bool = True,
        retrieval_timeout_seconds: int = 1800,
        retrieval_attempts: int = 3,
    ) -> dict[str, Any]:
        result = self.dispatch(
            AgentTask("literature_agent", "evidence_packet", {"query": query, "limit": limit, "max_chars": max_chars})
        )
        packet = result.data if result.status == "completed" else {"formatted_context": result.error or "Evidence unavailable."}
        if not isinstance(packet, dict):
            packet = {"formatted_context": "Evidence unavailable."}

        provenance = packet.setdefault("provenance", {})
        strong_count = int(provenance.get("strong_evidence_count") or 0)
        contextual_count = int(provenance.get("claim_count") or provenance.get("relevant_evidence_count") or 0)
        if contextual_count == 0:
            contextual_count = int(provenance.get("paper_count") or len(packet.get("papers") or []))
            contextual_count += int(provenance.get("relationship_count") or len(packet.get("relationships") or []))
        item_count = strong_count or contextual_count
        provenance["evidence_items_used_for_gate"] = item_count
        provenance["evidence_gate_level"] = "strong" if strong_count else "contextual" if contextual_count else "none"
        if item_count >= max(1, min_items) and not provenance.get("grounding_status"):
            provenance["grounding_status"] = "grounded" if strong_count else "partially_grounded"

        if auto_expand_on_miss and item_count < max(1, min_items):
            max_attempts = max(1, int(retrieval_attempts))
            retrieval_history: list[dict[str, Any]] = []
            per_attempt_timeout = max(30, int(retrieval_timeout_seconds) // max_attempts)

            for attempt in range(1, max_attempts + 1):
                papers_this_attempt = min(10, max(1, int(retrieval_max_papers)) * attempt)
                retrieval = self.dispatch(
                    AgentTask(
                        "literature_agent",
                        "retrieve_for_hypothesis",
                        {
                            "query": query,
                            "max_papers": papers_this_attempt,
                            "attempt": attempt,
                        },
                    )
                )
                if retrieval.status != "completed" or not isinstance(retrieval.data, dict):
                    retrieval_history.append({
                        "attempt": attempt,
                        "status": "failed_to_start",
                        "error": retrieval.error or "LiteratureAgent retrieval did not start.",
                        "max_papers": papers_this_attempt,
                    })
                    continue

                retrieval_info = {
                    "attempt": attempt,
                    "job_id": retrieval.data.get("job_id"),
                    "status": retrieval.data.get("status"),
                    "already_running": retrieval.data.get("already_running", False),
                    "max_papers": papers_this_attempt,
                }
                retrieval_history.append(retrieval_info)
                provenance["background_retrieval_job"] = retrieval_info
                job_id = retrieval_info.get("job_id")

                if not wait_for_retrieval or not job_id:
                    note = (
                        "\n\nLocal evidence was thin, so POLARIS started a small "
                        f"LiteratureAgent hypothesis-support retrieval job: {job_id}"
                    )
                    context = str(packet.get("formatted_context") or "Evidence unavailable.")
                    context_budget = max(0, max_chars - len(note))
                    packet["formatted_context"] = context[:context_budget] + note
                    break

                deadline = time.monotonic() + per_attempt_timeout
                while time.monotonic() < deadline:
                    status_result = self.dispatch(
                        AgentTask("literature_agent", "job_status", {"job_id": job_id})
                    )
                    if status_result.status != "completed" or not isinstance(status_result.data, dict):
                        retrieval_info["status"] = "status_unavailable"
                        retrieval_info["error"] = status_result.error or f"Could not read job {job_id}"
                        break
                    final_status = status_result.data
                    status = str(final_status.get("status") or "unknown")
                    retrieval_info["status"] = status
                    if status == "completed":
                        break
                    if status in {"failed", "cancelled"}:
                        retrieval_info["error"] = str(final_status.get("log_tail") or "").strip()
                        break
                    time.sleep(2)
                else:
                    retrieval_info["status"] = "timed_out"
                    retrieval_info["error"] = f"Attempt exceeded {per_attempt_timeout} seconds."
                    # Stop the abandoned job so the next attempt does not run alongside it.
                    self.dispatch(AgentTask("literature_agent", "cancel_job", {"job_id": job_id}))

                if retrieval_info.get("status") != "completed":
                    continue

                refreshed = self.dispatch(
                    AgentTask(
                        "literature_agent",
                        "evidence_packet",
                        {"query": query, "limit": limit, "max_chars": max_chars},
                    )
                )
                if refreshed.status != "completed" or not isinstance(refreshed.data, dict):
                    retrieval_info["error"] = refreshed.error or "No refreshed evidence packet returned."
                    continue

                packet = refreshed.data
                provenance = packet.setdefault("provenance", {})
                provenance["background_retrieval_job"] = retrieval_info
                refreshed_strong_count = int(provenance.get("strong_evidence_count") or 0)
                refreshed_contextual_count = int(
                    provenance.get("claim_count") or provenance.get("relevant_evidence_count") or 0
                )
                refreshed_count = refreshed_strong_count or refreshed_contextual_count
                provenance["evidence_items_used_for_gate"] = refreshed_count
                if refreshed_count >= max(1, min_items):
                    provenance["evidence_gate_level"] = "strong" if refreshed_strong_count else "contextual"
                    provenance["grounding_status"] = "grounded" if refreshed_strong_count else "partially_grounded"
                    break
            else:
                provenance = packet.setdefault("provenance", {})
                warning = (
                    f"No strongly relevant LiteratureAgent evidence was found after {max_attempts} targeted "
                    "retrieval attempts. Continue as an unverified scientific exploration: do not claim "
                    "literature support and do not invent citations."
                )
                provenance["grounding_status"] = "unavailable_after_retries"
                provenance["grounding_warning"] = warning
                provenance["background_retrieval_error"] = warning
                packet["formatted_context"] = f"No strong direct local support. {warning}"[:max_chars]

            provenance = packet.setdefault("provenance", {})
            provenance["retrieval_attempts"] = retrieval_history
            provenance["retrieval_attempt_count"] = len(retrieval_history)

        if packet.get("formatted_context"):
            packet["formatted_context"] = str(packet["formatted_context"])[:max_chars]
        return packet
