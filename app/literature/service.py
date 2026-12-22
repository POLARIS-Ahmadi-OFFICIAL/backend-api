"""The `LiteratureAgentService` facade that POLARIS and other callers use. This
module owns building and launching controller stages, job status and
cancellation, local search and evidence packets, hypothesis-support retrieval,
agent task dispatch, and the artifact and paper-metadata views of the work folder.

It deliberately uses files and subprocesses rather than importing the large
embedded LiteratureAgent runtime into the long-lived server process.
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import signal
import subprocess
import time
import uuid
from dataclasses import asdict
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.literature.config import (
    _BACKEND_ROOT,
    EXTRACTION_PROFILES,
    STAGES,
    LiteratureAgentConfig,
    _ensure_writable_paths,
)
from app.literature.jobs import (
    _LIVE_PROCESSES,
    LiteratureJob,
    UnknownJobError,
    _log_tail,
    _pid_exists,
)
from app.literature.packet import _enrich_evidence_packet, _latest_evidence_packet
from app.literature.search import (
    _build_external_search_query,
    _evidence_terms,
    _excerpt,
    _mtime,
    _normalize_query,
    _normalized_phrase,
    _rank_evidence_documents,
    _read_summaries_cached,
    _title_from_summary,
    build_literature_query_plan,
    query_plan_matches_text,
)

try:
    from app.tools.agent_contract import AgentResult, AgentTask
except ImportError:
    from agent_contract import AgentResult, AgentTask


_METADATA_CACHE: dict[str, tuple[tuple, dict[str, dict[str, str]]]] = {}

_JOB_RUNNER = _BACKEND_ROOT / "app" / "tools" / "literature_agent_job_runner.py"


def _file_count(path: Path) -> int:
    if not path.exists():
        return 0
    if path.is_file():
        return 1
    return sum(1 for item in path.rglob("*") if item.is_file())


class LiteratureAgentService:
    def __init__(self, config: LiteratureAgentConfig | None = None):
        self.config = config or LiteratureAgentConfig.load()
        self.relocated_paths, self.errors = _ensure_writable_paths(self.config)
        self.job_dir = Path(self.config.job_dir)

    def health(self, visible_to: str | None = None) -> dict[str, Any]:
        paths = {
            "controller": self.config.controller,
            "base_csv": self.config.base_csv,
            "ontology_path": self.config.ontology_path,
            "work_dir": self.config.work_dir,
            "all_records": str(Path(self.config.work_dir) / "csv" / "all_records.csv"),
            "summaries": str(Path(self.config.work_dir) / "paper_summaries_text"),
            "knowledge_graph": self.config.knowledge_graph_out_dir,
        }
        checks = {name: Path(value).exists() for name, value in paths.items()}
        return {
            "ok": checks["controller"] and checks["work_dir"] and not self.errors,
            "errors": list(self.errors),
            "relocated_paths": dict(self.relocated_paths),
            "service": "LiteratureAgent",
            "stages": sorted(STAGES),
            "extraction_profiles": sorted(EXTRACTION_PROFILES),
            "paths": paths,
            "path_checks": checks,
            "active_jobs": [
                job.job_id for job in self.list_jobs(visible_to=visible_to) if job.status in {"running", "queued"}
            ],
        }

    def corpus_available(self) -> bool:
        """True if there is a readable summaries folder to search (working or seed)."""
        roots = [self.config.work_dir, self.config.seed_work_dir]
        summaries = [Path(root) / "paper_summaries_text" for root in roots if root]
        return any(path.is_dir() and os.access(path, os.R_OK | os.X_OK) for path in summaries)

    def build_command(self, stage: str, request: dict[str, Any] | None = None) -> list[str]:
        if stage not in STAGES:
            raise ValueError(f"Unsupported stage: {stage}")
        request = request or {}
        command = [
            self.config.python_executable,
            self.config.controller,
            "--pipeline_stage", stage,
            "--base_csv", self.config.base_csv,
            "--ontology_path", self.config.ontology_path,
            "--work_dir", self.config.work_dir,
            "--integration_out_dir", self.config.integration_out_dir,
            "--model_script", self.config.model_script,
            "--model_out_dir", self.config.model_out_dir,
            "--llm_api_url", self.config.llm_api_url,
            "--llm_model", self.config.llm_model,
            "--vision_model", self.config.vision_model,
            "--allow_embedded_reset", "0",
        ]
        profile = str(request.get("extraction_profile", "none") or "none")
        if profile not in EXTRACTION_PROFILES:
            raise ValueError(f"Unsupported extraction_profile: {profile}")
        if profile != "none":
            command += ["--extraction_profile", profile]
        if stage == "extract_batch":
            command += [
                "--run_mode", str(request.get("run_mode", "expand")),
                "--max_papers", str(int(request.get("max_papers", 100))),
                "--full_literature_run",
                "--family_gating", str(request.get("family_gating", "strict")),
                "--inline_vision", "0",
                "--vision_enable", "0",
                "--llm_cache_enable", "1",
                "--disable_google_drive", "1" if request.get("disable_google_drive", True) else "0",
                "--no_require_doi",
            ]
            if request.get("search_query"):
                command += ["--search_query", str(request["search_query"])]
            if request.get("search_plan_path"):
                command += ["--search_plan_path", str(request["search_plan_path"])]
        elif stage == "evidence_packet":
            query = str(request.get("query") or request.get("search_query") or "").strip()
            if not query:
                raise ValueError("Evidence packet requires a query")
            command += [
                "--evidence_query", query,
                "--evidence_limit", str(int(request.get("limit", 5))),
                "--evidence_max_chars", str(int(request.get("max_chars", 16000))),
                "--knowledge_graph_out_dir", self.config.knowledge_graph_out_dir,
            ]
            if request.get("evidence_out_dir"):
                command += ["--evidence_out_dir", str(request["evidence_out_dir"])]
        elif stage == "vision_pass":
            command += [
                "--vision_enable", "1",
                "--vision_only_max_papers", str(int(request.get("max_papers", 0))),
                "--vision_update_mode", str(request.get("vision_update_mode", "append")),
            ]
        elif stage == "integrate_and_model":
            command += ["--skip_literature_agent", "--no_require_doi"]
            if request.get("run_model"):
                command.append("--run_model")
        elif stage == "knowledge_graph":
            command += ["--skip_literature_agent", "--knowledge_graph_out_dir", self.config.knowledge_graph_out_dir]
        return command

    def start_stage(
        self,
        stage: str,
        request: dict[str, Any] | None = None,
        wait: bool = False,
        timeout: float | None = None,
        owner_id: str | None = None,
    ) -> dict[str, Any]:
        if self.errors:
            raise RuntimeError("LiteratureAgent storage unavailable: " + "; ".join(self.errors))
        request = request or {}
        job_id = f"{stage}_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}"
        log_path = self.job_dir / f"{job_id}.log"
        if stage == "evidence_packet" and not request.get("evidence_out_dir"):
            # Per-job output folder: the result can only ever be this job's packet.
            out_dir = Path(self.config.work_dir) / "evidence_packets" / job_id
            out_dir.mkdir(parents=True, exist_ok=True)
            request = {**request, "evidence_out_dir": str(out_dir)}
        command = self.build_command(stage, request)
        now = time.time()
        job = LiteratureJob(
            job_id, stage, "queued", command, now, now, log_path=str(log_path), request=request, owner_id=owner_id
        )
        self._write_job(job)
        with log_path.open("w", encoding="utf-8") as log:
            popen_kwargs: dict[str, Any] = {}
            if os.name == "nt":
                popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            else:
                # Own session/process group: cancel_job() signals the whole group, which
                # must never include the API server that launched the job.
                popen_kwargs["start_new_session"] = True
            process = subprocess.Popen(
                [self.config.python_executable, str(_JOB_RUNNER), str(self.job_dir / f"{job_id}.command.json")],
                cwd=str(Path(self.config.controller).parent),
                stdout=log,
                stderr=subprocess.STDOUT,
                text=True,
                **popen_kwargs,
            )
        _LIVE_PROCESSES[process.pid] = process
        job.pid = process.pid
        job.status = "running"
        job.updated_at = time.time()
        self._write_job(job)
        if wait:
            try:
                return_code = process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                self.cancel_job(job_id)
                job = self._read_job(job_id)
                job.status = "failed"
                job.updated_at = time.time()
                self._write_job(job)
                raise TimeoutError(f"LiteratureAgent stage {stage} exceeded {timeout} seconds")
            finally:
                if process.poll() is not None:
                    _LIVE_PROCESSES.pop(process.pid, None)
            job.return_code = return_code
            job.status = "completed" if return_code == 0 else "failed"
            job.updated_at = time.time()
            self._write_job(job)
        return asdict(job)

    def job_status(self, job_id: str) -> dict[str, Any]:
        job = self._refresh(self._read_job(job_id))
        payload = asdict(job)
        payload["log_tail"] = self._log_tail(job.log_path)
        return payload

    def _refresh(self, job: LiteratureJob) -> LiteratureJob:
        """Settle a 'running' job whose process has exited."""
        if job.status not in {"running", "queued"} or not job.pid or _pid_exists(job.pid):
            return job
        return_code_path = self.job_dir / f"{job.job_id}.returncode"
        try:
            job.return_code = int(return_code_path.read_text().strip())
        except (OSError, ValueError):
            job.return_code = None
        # No return code means the runner died before finishing: never report that as success.
        job.status = "completed" if job.return_code == 0 else "failed"
        job.updated_at = time.time()
        self._write_job(job)
        return job

    def cancel_job(self, job_id: str) -> dict[str, Any]:
        job = self._read_job(job_id)
        if job.status == "running" and job.pid and _pid_exists(job.pid):
            if os.name == "nt":
                # The durable runner launches the controller as a child process.
                # Terminating only the runner leaves extraction and Ollama calls
                # alive, so Windows cancellation must close the complete tree.
                subprocess.run(
                    ["taskkill", "/PID", str(job.pid), "/T", "/F"],
                    check=False,
                    capture_output=True,
                    text=True,
                )
            else:
                try:
                    pgid = os.getpgid(job.pid)
                    if pgid == os.getpgid(0):
                        # Legacy job launched in our own group: signal only the runner.
                        os.kill(job.pid, signal.SIGTERM)
                    else:
                        os.killpg(pgid, signal.SIGTERM)
                except (AttributeError, ProcessLookupError):
                    try:
                        os.kill(job.pid, signal.SIGTERM)
                    except ProcessLookupError:
                        pass
            process = _LIVE_PROCESSES.pop(job.pid, None)
            if process is not None:
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
            job.status = "cancelled"
            job.updated_at = time.time()
            self._write_job(job)
        return asdict(job)

    def list_jobs(self, limit: int | None = None, visible_to: str | None = None) -> list[LiteratureJob]:
        """All jobs, or with visible_to, that user's jobs plus system jobs."""
        jobs = []
        if not self.job_dir.is_dir():
            return jobs
        paths = [path for path in self.job_dir.glob("*.json") if not path.name.endswith(".command.json")]
        paths.sort(key=lambda path: path.stat().st_mtime, reverse=True)
        for path in paths:
            try:
                job = LiteratureJob(**json.loads(path.read_text(encoding="utf-8")))
            except Exception:
                continue
            if visible_to is not None and job.owner_id not in {None, visible_to}:
                continue
            jobs.append(self._refresh(job))
        jobs.sort(key=lambda job: job.created_at, reverse=True)
        return jobs[:limit] if limit else jobs

    def search(self, query: str, limit: int = 8) -> list[dict[str, Any]]:
        terms = _evidence_terms(query)
        summaries_dir = Path(self.config.work_dir) / "paper_summaries_text"
        metadata = self._record_metadata()
        documents: list[dict[str, Any]] = []
        corpus = _read_summaries_cached(summaries_dir)
        if self.config.seed_work_dir:
            seen = {path.name for path, _ in corpus}
            seed_dir = Path(self.config.seed_work_dir) / "paper_summaries_text"
            corpus += [item for item in _read_summaries_cached(seed_dir) if item[0].name not in seen]
        for path, text in corpus:
            slug = path.name.removesuffix("_summary.txt")
            row = metadata.get(slug, {})
            title = row.get("Ref_title") or row.get("title") or _title_from_summary(text) or slug
            documents.append({
                "search_text": f"{title}\n{text}",
                "title_text": title,
                "payload": {
                        "paper_slug": slug,
                        "title": title,
                        "doi": row.get("Ref_DOI_number") or row.get("doi"),
                        "summary_excerpt": _excerpt(text, terms),
                        "summary_path": str(path),
                        "structured_json_path": str(Path(self.config.work_dir) / "json" / f"{slug}.json"),
                    },
            })
        ranked, _ = _rank_evidence_documents(query, documents, limit)
        ranked_slugs = {str(item.get("paper_slug") or "") for item in ranked}
        plan = build_literature_query_plan(query, self.config.ontology_path)
        contextual = []
        for document in documents:
            payload = dict(document.get("payload") or {})
            slug = str(payload.get("paper_slug") or "")
            if slug in ranked_slugs:
                continue
            allowed, diagnostics = query_plan_matches_text(
                plan,
                document.get("title_text"),
                document.get("search_text"),
            )
            if not allowed:
                continue
            normalized_text = f" {_normalized_phrase(document.get('search_text') or '')} "
            support_matches = [
                term for term in plan.get("support_terms") or []
                if (normalized := _normalized_phrase(term)) and f" {normalized} " in normalized_text
            ]
            payload.update({
                "score": round(10.0 * len(diagnostics.get("matched_groups") or []) + len(support_matches), 4),
                "query_coverage": 0.0,
                "matched_query_terms": support_matches,
                "matched_distinctive_terms": [],
                "distinctive_query_coverage": 0.0,
                "matched_query_phrases": [],
                "matched_ontology_groups": diagnostics.get("matched_groups") or [],
                "matched_ontology_aliases": diagnostics.get("matched_aliases") or {},
                "relevance_passed": True,
                "strong_relevance_passed": False,
                "evidence_scope": "ontology_matched_context",
            })
            contextual.append(payload)
        contextual.sort(key=lambda item: item.get("score", 0), reverse=True)
        return [*ranked, *contextual][:limit]

    def search_relationships(self, query: str, limit: int = 8) -> list[dict[str, Any]]:
        path = Path(self.config.knowledge_graph_out_dir) / "derived_views" / "learned_scientific_relationships.csv"
        if not path.exists():
            return []
        documents = []
        with path.open("r", encoding="utf-8-sig", errors="ignore", newline="") as handle:
            for row in csv.DictReader(handle):
                text = " ".join(str(row.get(key, "")) for key in ("subject", "relationship", "object", "evidence", "evidence_text"))
                documents.append({
                    "search_text": text,
                    "title_text": " ".join(str(row.get(key, "")) for key in ("subject", "relationship", "object")),
                    "payload": {
                        "subject": row.get("subject"),
                        "relationship": row.get("relationship"),
                        "object": row.get("object"),
                        "paper_id": row.get("paper_id"),
                        "claim_id": row.get("claim_id"),
                        "evidence": row.get("evidence") or row.get("evidence_text"),
                    },
                })
        ranked, _ = _rank_evidence_documents(query, documents, limit)
        return ranked

    def evidence_packet(self, query: str, limit: int = 5) -> dict[str, Any]:
        papers = self.search(query, limit=limit)
        relationships = self.search_relationships(query, limit=limit)
        lines = ["Evidence-grounded LiteratureAgent packet:"]
        strong_evidence_count = sum(
            1 for item in papers + relationships if item.get("strong_relevance_passed")
        )
        if strong_evidence_count == 0:
            lines.append(
                "No strong direct local support matched the full query. The items below are related background only; "
                "do not present them as proof of the combined claim."
            )
        for index, paper in enumerate(papers, 1):
            lines.append(
                f"\nPaper {index}: {paper['title']}\n"
                f"DOI: {paper.get('doi') or 'not available'} | paper_slug: {paper['paper_slug']}\n"
                f"Summary evidence: {paper['summary_excerpt']}"
            )
        if relationships:
            lines.append("\nLearned scientific relationships:")
            for index, rel in enumerate(relationships, 1):
                lines.append(
                    f"{index}. {rel.get('subject')} -> {rel.get('relationship')} -> {rel.get('object')} "
                    f"[paper={rel.get('paper_id') or 'unknown'}, claim={rel.get('claim_id') or 'unknown'}]"
                )
        return _enrich_evidence_packet({
            "query": query,
            "papers": papers,
            "relationships": relationships,
            "formatted_context": "\n".join(lines)[:16000],
            "provenance": {
                "work_dir": self.config.work_dir,
                "knowledge_graph_dir": self.config.knowledge_graph_out_dir,
                "paper_count": len(papers),
                "relationship_count": len(relationships),
                "relevant_evidence_count": len(papers) + len(relationships),
                "strong_evidence_count": strong_evidence_count,
            },
        })

    def write_evidence_packet(self, query: str, limit: int = 5, max_chars: int = 16000) -> dict[str, Any]:
        """Create an auditable evidence packet with the controller, blocking until done.

        The in-process packet is still used as a fallback so hypothesis calls do
        not fail just because the standalone controller is unavailable. Clients
        should prefer start_evidence_job(), which does not hold a request open.
        """
        # Each request writes into its own directory so concurrent requests, or a
        # controller that exits without writing, can never surface another query's packet.
        run_id = f"{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}"
        out_dir = Path(self.config.work_dir) / "evidence_packets" / run_id
        try:
            if not Path(self.config.controller).exists():
                raise FileNotFoundError(f"controller not found: {self.config.controller}")
            out_dir.mkdir(parents=True, exist_ok=True)
            command = self.build_command("evidence_packet", self._evidence_request(query, limit, max_chars, out_dir))
            completed = subprocess.run(
                command,
                cwd=str(Path(self.config.controller).parent),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                timeout=self.config.evidence_timeout_seconds,
                check=False,
            )
            if completed.returncode != 0:
                raise RuntimeError(
                    f"evidence_packet controller returned {completed.returncode}: "
                    f"{(completed.stderr or '').strip()[-500:]}"
                )
        except Exception as exc:
            return self._local_evidence_fallback(query, limit, max_chars, repr(exc))
        return self.finalize_evidence_packet(query, limit, max_chars, out_dir)

    @staticmethod
    def _evidence_request(query: str, limit: int, max_chars: int, out_dir: Path | None = None) -> dict[str, Any]:
        request: dict[str, Any] = {
            "query": query,
            "limit": limit,
            "max_chars": max_chars,
            "extraction_profile": "hypothesis_support",
        }
        if out_dir is not None:
            request["evidence_out_dir"] = str(out_dir)
        return request

    def _local_evidence_fallback(self, query: str, limit: int, max_chars: int, reason: str) -> dict[str, Any]:
        packet = self.evidence_packet(query, limit=limit)
        packet.setdefault("provenance", {})["controller_fallback_reason"] = reason
        packet["formatted_context"] = packet["formatted_context"][:max_chars]
        return packet

    def finalize_evidence_packet(self, query: str, limit: int, max_chars: int, out_dir: Path) -> dict[str, Any]:
        """Turn the controller's packet in out_dir into the final, claim-enriched packet."""
        try:
            packet_path = _latest_evidence_packet(out_dir)
            if not packet_path:
                return self._local_evidence_fallback(query, limit, max_chars, "controller wrote no evidence packet")
            packet = json.loads(packet_path.read_text(encoding="utf-8"))
            packet_query = packet.get("query")
            if packet_query and _normalize_query(packet_query) != _normalize_query(query):
                raise RuntimeError("controller packet query does not match request")
            packet.setdefault("provenance", {})["controller_packet_path"] = str(packet_path)
            packet = _enrich_evidence_packet(packet, max_chars=max_chars)
            if not packet.get("claims"):
                local_packet = self.evidence_packet(query, limit=limit)
                if local_packet.get("claims"):
                    local_packet.setdefault("provenance", {})["controller_packet_path"] = str(packet_path)
                    local_packet["provenance"]["controller_packet_replaced_reason"] = (
                        "Controller literal-term retrieval returned no claims; used ontology-matched local summaries."
                    )
                    packet = local_packet
            packet_path.write_text(json.dumps(packet, indent=2, ensure_ascii=False), encoding="utf-8")
            packet_path.with_suffix(".txt").write_text(
                str(packet.get("formatted_context") or "").rstrip() + "\n", encoding="utf-8"
            )
            return packet
        except Exception as exc:
            return self._local_evidence_fallback(query, limit, max_chars, repr(exc))

    def start_evidence_job(
        self, query: str, limit: int = 5, max_chars: int = 16000, owner_id: str | None = None
    ) -> dict[str, Any]:
        """Build an evidence packet in the background; read it with evidence_job_result()."""
        return self.start_stage("evidence_packet", self._evidence_request(query, limit, max_chars), owner_id=owner_id)

    def evidence_job_result(self, job_id: str) -> dict[str, Any]:
        """Status of an evidence job, with its packet once it has finished.

        A failed controller run still yields a packet from local summaries, so a
        caller always gets usable evidence; provenance says why it fell back.
        """
        status = self.job_status(job_id)
        if status.get("stage") != "evidence_packet":
            raise UnknownJobError(f"Not an evidence job: {job_id}")
        request = status.get("request") or {}
        result = {key: status.get(key) for key in ("job_id", "status", "created_at", "owner_id")}
        result["packet"] = None
        if status["status"] not in {"completed", "failed"}:
            return result
        out_dir = Path(request.get("evidence_out_dir") or "")
        final_path = out_dir / "final_packet.json"
        if final_path.is_file():
            result["packet"] = json.loads(final_path.read_text(encoding="utf-8"))
            return result
        query = str(request.get("query") or "")
        limit = int(request.get("limit", 5))
        max_chars = int(request.get("max_chars", 16000))
        if status["status"] == "completed":
            packet = self.finalize_evidence_packet(query, limit, max_chars, out_dir)
        else:
            tail = str(status.get("log_tail") or "").strip()[-500:]
            reason = f"evidence_packet controller exited with code {status.get('return_code')}" + (
                f": {tail}" if tail else ""
            )
            packet = self._local_evidence_fallback(query, limit, max_chars, reason)
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
            final_path.write_text(json.dumps(packet, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass
        result["packet"] = packet
        return result

    def active_retrieval_job_for_query(self, query: str) -> dict[str, Any] | None:
        normalized = _normalize_query(query)
        for job in self.list_jobs():
            if job.stage != "extract_batch" or job.status not in {"queued", "running"}:
                continue
            if _normalize_query(str(job.request.get("search_query", ""))) == normalized:
                return asdict(job)
        return None

    def start_hypothesis_support_retrieval(
        self, query: str, max_papers: int = 3, attempt: int = 1
    ) -> dict[str, Any]:
        plan = build_literature_query_plan(query, self.config.ontology_path)
        variants = list(plan.get("search_variants") or [_build_external_search_query(query)])
        variant_index = min(max(1, int(attempt)) - 1, len(variants) - 1)
        search_query = variants[variant_index]
        plan_dir = Path(self.config.work_dir) / "search_plans"
        plan_dir.mkdir(parents=True, exist_ok=True)
        plan_hash = hashlib.sha256(query.encode("utf-8", errors="ignore")).hexdigest()[:16]
        plan_path = plan_dir / f"{plan_hash}_search_plan.json"
        plan["selected_attempt"] = int(attempt)
        plan["selected_query"] = search_query
        plan_path.write_text(json.dumps(plan, indent=2, ensure_ascii=False), encoding="utf-8")
        existing = self.active_retrieval_job_for_query(search_query)
        if existing:
            existing["already_running"] = True
            existing["search_plan_path"] = str(plan_path)
            return existing
        return self.start_stage(
            "extract_batch",
            {
                "search_query": search_query,
                "source_query": query,
                "search_plan_path": str(plan_path),
                "retrieval_attempt": int(attempt),
                "max_papers": max(1, min(int(max_papers), 10)),
                "extraction_profile": "hypothesis_support",
                "family_gating": "off",
                "disable_google_drive": True,
            },
            wait=False,
        )

    def evidence_context(self, query: str, limit: int = 5, max_chars: int = 12000) -> str:
        packet = self.evidence_packet(query, limit=limit)
        if not packet["papers"] and not packet["relationships"]:
            return "No matching locally mined LiteratureAgent evidence was found."
        return packet["formatted_context"][:max_chars]

    def execute_task(self, task: AgentTask) -> AgentResult:
        actions = {
            "health": lambda: self.health(),
            "artifacts": lambda: self.artifact_manifest(),
            "search": lambda: self.search(str(task.payload.get("query", "")), int(task.payload.get("limit", 8))),
            "evidence_packet": lambda: self.write_evidence_packet(
                str(task.payload.get("query", "")),
                int(task.payload.get("limit", 5)),
                int(task.payload.get("max_chars", 16000)),
            ),
            "retrieve_for_hypothesis": lambda: self.start_hypothesis_support_retrieval(
                str(task.payload.get("query", "")),
                int(task.payload.get("max_papers", 3)),
                int(task.payload.get("attempt", 1)),
            ),
            "job_status": lambda: self.job_status(str(task.payload["job_id"])),
            "cancel_job": lambda: self.cancel_job(str(task.payload["job_id"])),
            "start_stage": lambda: self.start_stage(
                str(task.payload["stage"]), dict(task.payload.get("request", {})), bool(task.payload.get("wait", False))
            ),
        }
        if task.action not in actions:
            return AgentResult(task.task_id, "literature_agent", task.action, "failed", error="Unsupported action")
        data = actions[task.action]()
        return AgentResult(
            task_id=task.task_id,
            agent_id="literature_agent",
            action=task.action,
            status="completed",
            data=data,
            artifacts=self.artifact_manifest() if task.action in {"evidence_packet", "start_stage"} else {},
        )

    def artifact_manifest(self) -> dict[str, Any]:
        work = Path(self.config.work_dir)
        paths = {
            "all_records_csv": work / "csv" / "all_records.csv",
            "paper_registry": work / "paper_registry.json",
            "paper_type_gate_report": work / "paper_type_gate_report.csv",
            "paper_summaries_text": work / "paper_summaries_text",
            "paper_summaries_json": work / "paper_summaries_json",
            "structured_json": work / "json",
            "figure_reports": work / "figure_reports",
            "integration": Path(self.config.integration_out_dir),
            "models": Path(self.config.model_out_dir),
            "knowledge_graph": Path(self.config.knowledge_graph_out_dir),
        }
        return {
            name: {"path": str(path), "exists": path.exists(), "files": _file_count(path)}
            for name, path in paths.items()
        }

    def _record_metadata(self) -> dict[str, dict[str, str]]:
        merged: dict[str, dict[str, str]] = {}
        if self.config.seed_work_dir:
            merged.update(self._metadata_for(Path(self.config.seed_work_dir)))
        merged.update(self._metadata_for(Path(self.config.work_dir)))
        return merged

    def _metadata_for(self, work: Path) -> dict[str, dict[str, str]]:
        key = (
            str(work),
            _mtime(work / "paper_registry.json"),
            _mtime(work / "csv" / "all_records.csv"),
        )
        cached = _METADATA_CACHE.get(key[0])
        if cached and cached[0] == key:
            return cached[1]
        result = self._load_record_metadata(work)
        _METADATA_CACHE[key[0]] = (key, result)
        return result

    @staticmethod
    def _load_record_metadata(work: Path) -> dict[str, dict[str, str]]:
        registry_path = work / "paper_registry.json"
        if registry_path.exists():
            try:
                payload = json.loads(registry_path.read_text(encoding="utf-8"))
                papers = payload.get("papers", {}) if isinstance(payload, dict) else {}
                if isinstance(papers, dict):
                    return {
                        str(record.get("slug") or key): record
                        for key, record in papers.items()
                        if isinstance(record, dict) and (record.get("slug") or key)
                    }
            except Exception:
                pass
        csv_path = work / "csv" / "all_records.csv"
        if not csv_path.exists():
            return {}
        result: dict[str, dict[str, str]] = {}
        with csv_path.open("r", encoding="utf-8-sig", errors="ignore", newline="") as handle:
            for row in csv.DictReader(handle):
                slug = row.get("paper_slug") or row.get("_paper_slug") or row.get("Ref_internal_sample_id")
                if slug:
                    result[str(slug)] = row
        return result

    def _write_job(self, job: LiteratureJob) -> None:
        (self.job_dir / f"{job.job_id}.json").write_text(json.dumps(asdict(job), indent=2), encoding="utf-8")
        (self.job_dir / f"{job.job_id}.command.json").write_text(
            json.dumps({"job_id": job.job_id, "command": job.command, "job_dir": str(self.job_dir)}, indent=2),
            encoding="utf-8",
        )

    def _read_job(self, job_id: str) -> LiteratureJob:
        path = self.job_dir / f"{job_id}.json"
        if not path.exists():
            raise UnknownJobError(f"Unknown LiteratureAgent job: {job_id}")
        return LiteratureJob(**json.loads(path.read_text(encoding="utf-8")))

    _log_tail = staticmethod(_log_tail)


@lru_cache(maxsize=1)
def _service_for_config(config_path: str | None) -> LiteratureAgentService:
    return LiteratureAgentService(LiteratureAgentConfig.load())


def get_literature_service() -> LiteratureAgentService:
    """The process-wide service, shared by the REST API and the MCP tools.

    It is rebuilt only when `POLARIS_LITERATURE_CONFIG` changes (tests and the
    desktop shell set it).
    """
    return _service_for_config(os.getenv("POLARIS_LITERATURE_CONFIG"))
