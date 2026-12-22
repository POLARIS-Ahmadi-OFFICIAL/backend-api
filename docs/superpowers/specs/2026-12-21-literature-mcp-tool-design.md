# Literature evidence as a reusable MCP tool — design

Date: 2026-12-21
Branch: `feat/literature-mcp-tool` (from `fix/literature-agent-workflow`)
Source: *POLARIS MCP Tools and Skills* (team PDF), section "The first implementation exercise".

## Intent

Make the literature agent's evidence service something **other agents can discover and reuse**, and make
the code around it **readable for other teams**. Speed and answer quality are not the goal of this phase;
behavior should stay the same.

"Other agents" means both POLARIS's own agents and outside agent apps (Claude Desktop, Claude Code, CrewAI).
The first consumer is POLARIS's own **Hypothesis agent**.

This is phase one of the POLARIS tools-and-skills migration. The PDF's later steps (other agents' tools,
CrewAI deep review, plotting) are out of scope.

## Goals

1. One MCP tool, `literature_get_evidence(query, profile_id)`, served by one POLARIS MCP server that reuses
   the existing `LiteratureAgentService`.
2. A typed evidence response that the REST endpoint, the MCP tool and the Hypothesis agent all share.
3. The Hypothesis agent gets its evidence through that MCP tool.
4. An evidence-review skill (`SKILL.md`) that tells any agent when to call the tool and how to report results.
5. Named study profiles, with two profiles that differ only in retrieval limit, for the PDF's experiment.
6. Literature code that a newcomer can navigate: smaller files with one job each, clear names, MCP pieces in
   one place.
7. Tests on known cases: wrapper parity with the existing backend, citation checks, and the skill telling
   weak evidence, zero matches and an unavailable source apart.

## Non-goals

- Moving the "evidence is thin → search further" decision into an agent or skill. It **stays in code**
  (`PolarisOrchestrator.literature_evidence`) this phase. Revisit in phase two with CrewAI.
- Tools that start extraction or retrieval jobs. The MCP surface is **read-only**.
- Rewriting or restructuring the extraction controller
  (`literature_agent/controller/literature_agent_full_end_to_end_v21_3_english_sanitizer.py`) or its own
  embedded FastMCP server.
- Changing the ranking/relevance logic, the corpus, or the REST API contract in `shared-types`.
- Wrapping any other POLARIS agent (Experiment, Analysis, etc.).

## Anti-goals (would be failure even if it "works")

- Hypothesis answers change because of the refactor (different evidence, different citations).
- The MCP tool and the REST endpoint drift: for the same caller type, two code paths that can return
  different evidence for the same input. (Internal MCP calls must match the controller path Hypothesis uses
  today; external MCP calls must match the in-process `evidence_packet` path. External and internal answers
  may differ slightly, by design — see §3.)
- An outside agent can start subprocesses or see another user's jobs through MCP.
- The refactor makes the code harder to follow (more indirection, more layers) rather than easier.

## How it works today (relevant parts)

- `app/tools/literature_agent_service.py` (1,389 lines) holds `LiteratureAgentService`: job lifecycle,
  corpus search and ranking, ontology query plans, and evidence-packet assembly (`evidence_packet`,
  `write_evidence_packet`, `_enrich_evidence_packet`). The packet is an untyped dict that grows as it passes
  through enrichment.
- REST: `app/api/v1/literature.py` exposes the service (search, evidence jobs, deprecated blocking
  `evidence_packet`). Response models `EvidencePacketResponse`/`EvidenceClaim` are defined there and mirrored in
  `shared-types/openapi/polaris-v1.yaml`; a test fails on drift.
- Hypothesis path: `socratic.get_local_literature_context` → `PolarisOrchestrator.literature_evidence`
  → `dispatch(AgentTask("literature_agent", "evidence_packet", …))` → `service.write_evidence_packet`. The
  orchestrator then applies the thin-evidence retrieval loop (start `extract_batch` job, wait up to 30 min,
  up to 3 attempts) and stamps `grounding_status` etc. into `provenance`.
- Existing MCP pieces, unrelated to the evidence service:
  - the controller embeds its own FastMCP server (`search_candidates`, `process_paper`, …);
  - `app/tools/mcp_literature_client.py` is a client for that server;
  - `app/watcher/orchestrator_mcp.py` is a small FastAPI app that uses that client (it is not watcher code);
  - `app/api/v1/mcp.py` exposes `/mcp/orchestrate`, which calls the orchestrator app's logic.
- The `mcp` Python package is not installed in the backend environment.
- Auth: REST uses `HTTPBearer` + `get_current_user` (`app/core/deps.py`).

## Approaches considered

**A. MCP server mounted in the backend; Hypothesis calls it over HTTP.** One server at `/mcp`, used by
Hypothesis and outside apps alike. Rejected: the backend would call itself over the network and need a
service login for its own agent — added latency and new failure modes inside one process.

**B. One MCP server object, mounted at `/mcp` for outside apps; Hypothesis connects in memory. — CHOSEN.**
Hypothesis opens an in-memory MCP client session against the same server object, so it exercises the real
tool contract (discovery, typed input, typed output) with no network hop and no self-login. Cost: a small
sync↔async bridge, since the Hypothesis code is synchronous.

**C. A separate MCP server process** (like the controller's). Rejected: one more service to deploy on
Railway/Render, and contrary to the PDF's "one POLARIS server reusing backend services".

The user picked **B**.

## Design

### 1. Shared evidence schema

A single Pydantic module (proposed `app/literature/schemas.py`) defines the evidence packet:

- `EvidencePaper` — `paper_slug`, `doi`, `title`, `excerpt`, relevance fields.
- `EvidenceClaim` — `claim_id`, `claim`, `evidence_type`, `query_relevance`, `source_id`, `doi`,
  `paper_slug`, `title`, `limitations` (same fields as today).
- `EvidenceCoverage` — `status` ∈ {`strong`, `weak`, `none`, `source_unavailable`}, plus
  `strong_count`, `claim_count`, `paper_count`, `relationship_count`.
- `EvidencePacket` — `query`, `profile_id`, `papers`, `relationships`, `claims`, `coverage`, `warnings`
  (list of human-readable strings, e.g. "controller failed; used local summaries"), `formatted_context`,
  `provenance` (kept as a free dict for audit detail).

Coverage status rules (derived from data the service already produces):

| Status | When |
|---|---|
| `source_unavailable` | The corpus/summaries directory is missing or unreadable, or the service raised. |
| `none` | Corpus readable, zero papers and zero relationships matched. |
| `weak` | Something matched, but `strong_evidence_count == 0`. |
| `strong` | `strong_evidence_count >= 1`. |

A controller fallback to local summaries is **not** `source_unavailable`; it is recorded in `warnings`.
Today a missing summaries folder silently yields an empty list, so `source_unavailable` needs an explicit
check that the corpus folder(s) exist and are readable before searching. *(Designer's call.)*

Parity scope *(designer's call)*: the "no drift" rule covers the path the tool uses (`write_evidence_packet`,
which is also what the deprecated blocking REST endpoint and Hypothesis use today). The async evidence-job
REST flow (`start_evidence_job` → `evidence_job_result`) keeps its current behavior and response shape; its
packet is validated against the shared schema, but it is not rewired this phase.

REST keeps its current response shape. The REST response models in `literature.py` are re-pointed at (or
derived from) the shared schema **without changing the serialized fields**, so the `shared-types` contract
test keeps passing. New fields (`coverage`, `warnings`, `profile_id`) are MCP-only this phase; adding them
to REST is a later, coordinated `shared-types` change.

### 2. Profiles

Named profiles are small JSON files (proposed `config/literature_profiles/<profile_id>.json`), loaded and
validated by a `LiteratureProfile` model:

- `profile_id`, `description`
- `limit` (papers/relationships to retrieve)
- `max_chars` (formatted-context budget)
- `extraction_profile` (passed through to the controller; today always `hypothesis_support`)

Initial profiles:

- `hypothesis_support` — `limit=5`, `max_chars=3000`, the default for Hypothesis today. Note that
  `socratic.py` calls with `limit` 2, 4 or 5 depending on the step (always `max_chars=3000`); see the
  `limit` override on the tool below.
- `hypothesis_support_wide` — identical except a larger `limit` (proposed 10), for the PDF's
  two-retrieval-limits experiment on the same fixed corpus.

Unknown `profile_id` → tool error listing valid profile IDs.

### 3. The MCP server and tool

- One FastMCP server object, named `polaris`, defined in `app/mcp/server.py`. Tools are registered by group;
  this phase registers only the literature group (`app/mcp/tools/literature.py`).
- Tool: `literature_get_evidence(query: str, profile_id: str = "hypothesis_support", limit: int | None = None)
  -> EvidencePacket`. `limit` optionally overrides the profile's limit (bounded 1–20, as REST does), so
  Hypothesis's per-step limits of 2/4/5 are preserved exactly. *(Designer's call, to keep Hypothesis
  behavior unchanged.)* It loads the profile, then picks the service path **by caller** *(decided by the user)*:
  - **Internal callers** (the in-memory session used by Hypothesis) use the same method as today,
    `write_evidence_packet` (controller subprocess, with its existing local fallback).
  - **External callers** (the HTTP mount at `/mcp`) use the in-process `evidence_packet` path: same corpus,
    same ranking and enrichment, **no subprocess and no files written**. A `warnings` entry notes that the
    in-process path was used.

  The server knows which transport a session came from; the caller cannot choose the path through tool
  arguments. Either way the result is mapped to `EvidencePacket`.
  The tool description states that it is read-only and what each coverage status means.
- Read-only: no job-starting tools.
- **External access:** the server's streamable-HTTP app is mounted on the FastAPI app at `/mcp`, protected by
  the same bearer-token check as REST, i.e. a Supabase session JWT *(decided by the user)*. These expire
  within hours, which is acceptable for this phase; long-lived API keys are a later phase. The README
  section explains how to obtain a token and configure Claude Desktop / Claude Code against `/mcp`. (Path collides conceptually with the existing `/api/v1/mcp/orchestrate`
  REST route; the mount is at the app root, outside `api_prefix`. Builder confirms no route clash.)
- **Internal access:** `app/mcp/client.py` provides a small synchronous helper that opens an in-memory MCP
  client session against the server object, calls a tool, and returns the parsed `EvidencePacket`. It must
  work when called from synchronous code that may itself be running inside an event loop (FastAPI
  request threads, LangGraph nodes).
- Add `mcp` to `pyproject.toml` / `requirements.txt`.

### 4. Hypothesis agent rewiring

Inside `PolarisOrchestrator.literature_evidence`, the initial fetch
`dispatch(AgentTask("literature_agent", "evidence_packet", …))` (and the re-fetch after a retrieval job
finishes) is replaced with a call through the in-memory MCP helper to `literature_get_evidence`. Everything
around it — the thin-evidence decision, retrieval jobs, waits, attempts, `grounding_status` provenance, the
handoff bubble in `hypothesis_chat.py` — stays as is. The orchestrator converts the returned
`EvidencePacket` back to the dict shape its downstream code expects (or that code reads the model; builder's
choice as long as behavior is unchanged).

If the MCP call itself fails (not the service — the plumbing), the orchestrator falls back to the direct
service call and logs a warning, so a transport bug can't take Hypothesis down.

### 5. Evidence-review skill

`skills/evidence-review/SKILL.md` in `backend-api` (proposed location), short and tool-agnostic:

- **Trigger:** the agent needs published evidence for or against a scientific claim or hypothesis.
- **Tool sequence:** call `literature_get_evidence` once with the appropriate profile. (No retrieval tools
  this phase; if coverage is weak/none, say so and stop.)
- **Reading coverage:** what to do for `strong`, `weak`, `none`, `source_unavailable` — in particular,
  never present `weak` context as proof; for `none`, say no local evidence was found; for
  `source_unavailable`, say the literature source could not be reached (not "no evidence exists").
- **Reporting rules:** cite claim ID plus DOI or paper_slug; keep author interpretation separate from
  directly reported evidence; surface `warnings`; never invent citations.

Hypothesis's existing prompts already embed similar rules via `formatted_context`; this phase does **not**
rewrite Hypothesis prompts to load the skill. The skill is for outside agents and is the basis for phase two.

### 6. Readability refactor (behavior-preserving)

- Split `app/tools/literature_agent_service.py` into a package (proposed `app/literature/`):
  `config.py` (config + profiles), `jobs.py` (job lifecycle, pid helpers), `search.py` (corpus reading,
  ranking, ontology query plans), `packet.py` (packet assembly/enrichment, coverage), `schemas.py`,
  `service.py` (the `LiteratureAgentService` façade). Keep `app/tools/literature_agent_service.py` as a thin
  re-export so existing imports keep working; remove it later.
- Move MCP code into `app/mcp/`: the new server/tools/client, and the existing controller client
  (`mcp_literature_client.py` → `app/mcp/controller_client.py`) and orchestrator
  (`app/watcher/orchestrator_mcp.py` → `app/mcp/controller_orchestrator.py`), with re-export shims at the old
  paths. Names say which server each talks to.
- Each new module gets a one-paragraph docstring saying what it owns.
- Update `docs/literature-agent.md` with a short "MCP tool and skill" section and a module map.
- No logic changes in ranking, enrichment or jobs. Every existing test must pass unchanged (only import
  paths may change, and only if a shim can't cover it).

### 7. Tests

- **Parity:** for a fixed test corpus and fixed queries, an internal `literature_get_evidence` call returns
  the same papers, claims (IDs, text, sources) and provenance counts as calling `write_evidence_packet`
  directly, and an external call matches `evidence_packet` directly.
- **No subprocess from outside:** an external (HTTP) call never invokes the controller (assert
  `subprocess.run` is not called and no `evidence_packets/` folder is created).
- **Coverage cases:** one fixed query each for `strong`, `weak`, `none`, and `source_unavailable`
  (corpus dir missing), asserting the status and warnings.
- **Citations:** every `claim.source_id` in the response refers to a paper/relationship present in the
  packet.
- **Profiles:** both profiles load; `hypothesis_support_wide` returns ≥ as many items as
  `hypothesis_support` on the same corpus; unknown profile errors cleanly.
- **Transport:** in-memory client lists the tool and calls it; HTTP mount at `/mcp` rejects a missing
  token and accepts a valid one.
- **Hypothesis unchanged:** existing hypothesis/literature-gate tests pass; add one asserting that
  `literature_evidence` goes through the MCP helper and falls back to the direct call when the helper raises.
- **Skill behavior:** a small eval set (strong / weak / none / unavailable fixtures) with expected reporting
  behavior, documented next to the skill. Running it with an LLM is manual this phase.

## Constraints

- Python backend, FastAPI, LangGraph; deployment on Railway/Render as today.
- Existing 280 tests pass; `shared-types` contract unchanged.
- Job cap, ownership rules and evidence-job REST flow unchanged.
- All work on `feat/literature-mcp-tool`, merged via the normal branch-finishing flow.

## Left to the builder

- Exact module names within `app/literature/` and `app/mcp/`, and the order of the refactor vs. new code.
- The sync↔async bridging technique for the in-memory client.
- Exact FastMCP mounting mechanics and how bearer auth is applied to the mounted app.
- Fixture corpus construction for tests.
